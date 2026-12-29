"""Protections that apply to every request, whatever the route: response headers, a request-size limit, error replies that
never repeat what was sent, a shared rate limit, and a web fetcher that can't be pointed at private networks."""
from __future__ import annotations

import ipaddress
import json
import socket
import time
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text

from . import db, runtime, tenancy
from .config import DEFAULT_SETTINGS

MAX_BODY = 12_000_000  # bytes; uploads are at most 8 MB each

# Scripts only ever come from our own files: no inline script or handler runs, so text that slips into a page can't act.
# Inline styles stay allowed (the pages use style attributes); they can't run code.
CSP_PAGE = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; "
            "connect-src 'self'; frame-src 'self' blob:; form-action 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'self'")
CSP_DATA = "default-src 'none'; frame-ancestors 'none'"
HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
    "x-frame-options": "SAMEORIGIN",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}


class TooLarge(Exception):
    pass


class Shield:
    """Outermost layer: refuses oversized bodies and puts the headers on every reply, the login page and errors included."""

    def __init__(self, app, max_body: int = MAX_BODY):
        self.app, self.max_body = app, max_body

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = over = False

        async def out(msg):
            nonlocal started
            if over and not started:  # the framework turned our refusal into its own error: send the right one below
                return
            if msg["type"] == "http.response.start":
                started = True
                have = {k.lower() for k, _ in msg["headers"]}
                kind = next((v for k, v in msg["headers"] if k.lower() == b"content-type"), b"").decode("latin-1")
                extra = dict(HEADERS)
                if kind.startswith("text/html"):
                    extra["content-security-policy"] = CSP_PAGE
                elif kind.startswith("application/json"):
                    extra["content-security-policy"] = CSP_DATA
                    extra["cache-control"] = "no-store"  # personal data: never kept by a browser or proxy
                if runtime.CLOUD:
                    extra["strict-transport-security"] = "max-age=63072000; includeSubDomains"
                msg = {**msg, "headers": [*msg["headers"], *((k.encode(), v.encode()) for k, v in extra.items() if k.encode() not in have)]}
            await send(msg)

        async def refuse():
            await JSONResponse({"detail": "That's too large to send."}, status_code=413)(scope, receive, out)

        size = next((v for k, v in scope["headers"] if k == b"content-length"), b"0")
        if not size.isdigit() or int(size) > self.max_body:
            return await refuse()
        seen = 0

        async def counted():  # a body sent without a length is counted as it arrives
            nonlocal seen, over
            msg = await receive()
            seen += len(msg.get("body", b"")) if msg["type"] == "http.request" else 0
            if seen > self.max_body:
                over = True
                raise TooLarge
            return msg
        try:
            await self.app(scope, counted, out)
        except TooLarge:
            pass
        if over and not started:
            over = False
            await refuse()


async def validation_error(_: Request, exc: RequestValidationError):
    """Say which field is wrong. The default reply repeats the value that was sent, which could be a password or a key."""
    parts = []
    for e in exc.errors()[:5]:
        where = ".".join(str(x) for x in e.get("loc", ()) if x not in ("body", "query", "path"))
        parts.append(f"{where}: {e.get('msg', 'not valid')}" if where else str(e.get("msg", "not valid")))
    return JSONResponse({"detail": "; ".join(parts)[:500] or "That request isn't valid."}, status_code=422)


# ---------------- rate limits ----------------
def hit(key: str, limit: int, seconds: int) -> bool:
    """Count one use of key in the current window; False once over the limit. Kept in the database, so every server instance
    shares it. The count is a single atomic statement, so parallel requests can't slip past."""
    window = int(time.time()) // seconds
    with db.session_scope() as s:
        n = s.execute(text("INSERT INTO rate_limits (key, window_no, n, expires) VALUES (:k, :w, 1, :e) "
                           "ON CONFLICT (key, window_no) DO UPDATE SET n = rate_limits.n + 1 RETURNING n"),
                      {"k": key[:200], "w": window, "e": (window + 1) * seconds}).scalar()
    return n <= limit


def prune(s) -> None:
    s.execute(text("DELETE FROM rate_limits WHERE expires < :t"), {"t": int(time.time()) - 60})


# Costly actions, per account: (path start, or path end when it starts with *), uses, seconds
COSTLY = [("/api/tailor", 40, 600), ("/api/ext/resume", 60, 600), ("/api/assist/", 40, 600), ("/api/bakeoff/run", 5, 600), ("/api/run", 10, 600),
          ("/api/liveness/run", 10, 600), ("*/tailor", 40, 600), ("*/cover-letter", 30, 600), ("/api/export", 10, 600), ("/api/rescore", 20, 600),
          ("/api/ext/resolve", 200, 600), ("/api/ext/sync-sheets", 30, 600), ("/api/emails/sync", 10, 600), ("/api/network/companies", 6, 600), ("/api/network/people", 10, 600), ("/api/network/suggest", 6, 600), ("/api/network/search", 30, 600), ("/api/network/choose", 20, 600), ("*/hunter", 20, 600), ("/api/network/finder", 20, 600), ("*/find-email", 40, 600), ("/api/network/linkedin", 20, 600), ("*/send", 30, 600), ("/api/network/replies", 10, 600), ("/api/network/events", 40, 600), ("/api/network/feeds", 20, 600), ("/api/prefs", 30, 600), ("/api/secrets/", 60, 600),
          ("/api/bank/upload", 30, 600), ("/api/documents/upload", 60, 600)]


def costly_ok(uid: int, method: str, path: str) -> bool:
    if method in ("GET", "HEAD", "OPTIONS") or not runtime.login_required():  # the Mac app is one person: no limit
        return True
    for pat, limit, secs in COSTLY:
        if path.endswith(pat[1:]) if pat.startswith("*") else path.startswith(pat):
            return hit(f"use:{uid}:{pat}", limit, secs)
    return True


# ---------------- fetching addresses people typed in ----------------
class BlockedAddress(httpx.RequestError):
    """The address isn't a public web page (a private network, this server itself, or a cloud metadata service)."""


def _public_ip(host: str, port: int) -> str:
    try:
        found = {a[4][0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError) as e:
        raise httpx.ConnectError("name not found") from e
    for ip in found:
        a = ipaddress.ip_address(ip.split("%")[0])
        a = getattr(a, "ipv4_mapped", None) or a
        if not a.is_global or a.is_multicast:
            raise BlockedAddress("not a public address")
    if not found:
        raise httpx.ConnectError("name not found")
    return sorted(found, key=lambda x: ":" in x)[0]  # prefer IPv4


def fetch_public(url: str, headers: dict, timeout: float = 20, max_bytes: int = 1_000_000, hops: int = 5, client: httpx.Client | None = None,
                 check=None) -> tuple[int, str]:
    """GET a public web page: (status, text). Every redirect is checked again, and the connection goes to the exact address that
    was checked, so a name can't change its answer in between. `check(url)` may refuse any address on the way."""
    own = client or httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)
    try:
        for _ in range(hops + 1):
            u = urlsplit(url)
            if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
                raise BlockedAddress("not a web address")
            port = u.port or (443 if u.scheme == "https" else 80)
            if port not in (80, 443):
                raise BlockedAddress("unusual port")
            if check and not check(url):
                raise BlockedAddress("this page is left alone")
            ip = _public_ip(u.hostname, port)
            pinned = httpx.URL(url).copy_with(host=ip)
            with own.stream("GET", pinned, headers={**headers, "Host": u.hostname}, extensions={"sni_hostname": u.hostname}) as r:
                if r.is_redirect and r.headers.get("location"):
                    url = urljoin(url, r.headers["location"])
                    continue
                got = b""
                for chunk in r.iter_bytes():
                    got += chunk
                    if len(got) >= max_bytes:
                        break
                return r.status_code, got[:max_bytes].decode(r.charset_encoding or "utf-8", "replace")
        raise httpx.TooManyRedirects("too many redirects")
    except (ValueError, httpx.InvalidURL, LookupError) as e:
        raise BlockedAddress("not a web address") from e
    finally:
        if client is None:
            own.close()


def web_url(u: str | None) -> str | None:
    """Only real web links are ever shown as links (never javascript:, data: or file:)."""
    return u if u and urlsplit(u.strip()).scheme.lower() in ("http", "https") else None


# ---------------- server files ----------------
def own_mac_only() -> None:
    """For actions that read a path on this computer: only the owner, and only in the app on their own Mac."""
    if runtime.CLOUD or not tenancy.is_owner():
        raise HTTPException(403, "That only works in the app on your own Mac. Upload the file instead.")


KNOWN_SETTINGS = set(DEFAULT_SETTINGS) | {"public_sheet"}


def check_settings(patch: dict, current: dict) -> None:
    """Settings a page may change: known names, the right shape, a sensible size, and never a program for the server to run."""
    if len(json.dumps(patch)) > 60_000:
        raise HTTPException(413, "Those settings are too large.")
    extra = sorted(str(k) for k in set(patch) - KNOWN_SETTINGS)
    if extra:
        raise HTTPException(400, f"Unknown setting: {', '.join(extra)[:200]}")
    for k, v in patch.items():
        want = DEFAULT_SETTINGS.get(k)
        if isinstance(want, (dict, list)) and not isinstance(v, type(want)):
            raise HTTPException(400, f"{k} has the wrong shape")
    script = patch.get("latex", {}).get("check_script")
    if script and script != current["latex"].get("check_script") and (runtime.CLOUD or not tenancy.is_owner()):
        raise HTTPException(403, "A checker script can only be set in the app on your own Mac.")
