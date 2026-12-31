"""Writing with your own ChatGPT plan instead of a paid API key ("Sign in with ChatGPT", developers.openai.com/siwc).

OpenAI opens this to open-source apps that run on your own computer. So the sign-in, the tokens and every request that uses
the plan stay on this Mac, for the owner only. The tokens are in one file only you can read: never in the database, a page,
a log or an export. A hosted copy (Vercel) can't use the plan. It only knows that you chose it, so it doesn't spend API money
on resumes and cover letters behind your back.

Nothing moves to the paid key by itself: when the plan can't be used, the work stops and says why, unless you allowed the key.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets as rnd
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from . import ai_models, budget, db, memo, runtime, secrets, tenancy
from .settings_store import get_settings, update_settings

router = APIRouter()
log = logging.getLogger(__name__)
ISSUER = "https://auth.openai.com"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"  # noqa: S105 - an address, not a secret
REVOKE = ISSUER + "/api/accounts/oauth/revoke"
JWKS = ISSUER + "/.well-known/jwks.json"
API = "https://api.openai.com/v1"
NEW_CLIENT = "dynamic_agent_client"
PLAN = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN}"
CALLBACK = "/chatgpt/callback"
USAGE = "https://chatgpt.com/settings/usage"
APP_NAME = "Job Radar"
SIGNED_OUT = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"}
BUSY = {"subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"}
LIMIT = "subscription_sharing_usage_limit_exceeded"
LIGHT = "openai:gpt-6-luna"  # matching jobs: small, frequent requests, so they use little of the plan
PAUSE = 30 * 60      # seconds without new requests after a usage limit
AWAY = timedelta(hours=2)  # no sign of the Mac for this long: it is off
SECONDS = 280        # one answer never takes longer

_lock = threading.RLock()
_pending: dict[str, dict] = {}  # sign-ins under way, by state
_pause: dict = {"until": 0.0, "why": ""}
_backup: ContextVar[bool] = ContextVar("jr_backup", default=False)  # making advance resumes with your OpenAI key, within its daily limit
_note: dict = {"text": ""}      # why the last sign-in didn't work, shown once


class PlanLimit(ai_models.ModelError, budget.BudgetExceeded):
    """The plan can't be used now. Also a budget error, so whatever stops when money runs out stops for this too."""


class SignInError(ValueError):
    pass


def _client(timeout: float = 30) -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(timeout, connect=15))


# ---------------- the file ----------------
def _path() -> Path:
    return Path(os.environ.get("JR_CHATGPT_DIR") or Path.home() / ".config" / "job-radar") / "chatgpt.json"


def _load() -> dict:
    try:
        d = json.loads(_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    """Written whole or not at all, and readable by this Mac user only."""
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=p.parent)  # mkstemp makes the file 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(d, f)
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _host_id() -> str:
    with _lock:
        d = _load()
        if not d.get("host_id"):
            d["host_id"] = f"urn:uuid:{uuid.uuid4()}"
            _save(d)
        return d["host_id"]


# ---------------- may it be used? ----------------
def here() -> bool:
    return not runtime.CLOUD and tenancy.is_owner()


def connected() -> bool:
    a = _load().get("account") or {}
    return bool(here() and a.get("refresh_token") and PLAN in a.get("scopes", []))


def covers(model_id: str | None = None) -> bool:
    """Will a request to this model be paid by the plan right now?"""
    return (model_id or "openai:").startswith("openai:") and here() and time.time() >= _pause["until"] and connected()


def keys_off(settings: dict | None = None) -> bool:
    """You chose your ChatGPT plan and didn't allow your paid AI keys. Then no AI key of yours can be read at all (secrets.own),
    on the Mac or on the site. People with their own accounts are not affected."""
    if not tenancy.is_owner() or _backup.get():
        return False
    if settings is None:
        off = memo.get("chatgpt", "keys_off")
        if off is not memo.MISSING:
            return off
        with db.session_scope() as s:
            settings = get_settings(s)
        off = _off(settings)
        memo.put("chatgpt", "keys_off", off)
        return off
    return _off(settings)


def _off(settings: dict) -> bool:
    c = settings.get("chatgpt") or {}
    return bool(c.get("on")) and not c.get("fallback")


def refuses(settings: dict | None = None) -> str | None:
    """Why this work must not go to a paid key instead: you chose the plan, and didn't allow the keys."""
    if not tenancy.is_owner() or covers() or not keys_off(settings):
        return None
    if not here():
        return ("Job Radar's AI uses your ChatGPT plan, which only works in the Job Radar on your Mac. Open it there "
                "(http://127.0.0.1:8765), or allow your API keys in Settings → ChatGPT plan.")
    return _pause["why"] if connected() else "You're signed out of ChatGPT. Sign in again in Settings → ChatGPT plan."


def stands_in(settings: dict, now: datetime) -> bool:
    """May this copy make resumes in advance with the paid key? Only if you allowed it and the Mac has been away for a while."""
    c = settings["chatgpt"]
    if not c["on"]:
        return True
    seen = datetime.fromisoformat(c["seen"]) if c["seen"] else None
    return c["fallback"] and (here() or seen is None or now - seen > AWAY)


def backup_due(settings: dict, now: datetime) -> bool:
    """May the site make advance resumes with your OpenAI key? Only if you switched that on, and your Mac has been away for a while."""
    c = settings["chatgpt"]
    seen = datetime.fromisoformat(c["seen"]) if c["seen"] else None
    return bool(runtime.CLOUD and tenancy.is_owner() and _off(settings) and c["backup"] and (seen is None or now - seen > AWAY)
                and secrets.stored("openai_api_key"))


@contextmanager
def backup():
    """Inside, your OpenAI key can be used, and only that one. budget.check keeps the day's paid AI under `backup_daily`."""
    token = _backup.set(True)
    try:
        yield
    finally:
        _backup.reset(token)


def on_backup() -> bool:
    return _backup.get()


def model(settings: dict) -> str:
    """For work with no model of its own (cover letters): the one chosen for resumes, when it is OpenAI's."""
    want = settings.get("tailor_model") or ""
    return want if want.startswith("openai:") and want in ai_models.BY_ID else ai_models.DEFAULT


# ---------------- signing in ----------------
def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def begin(port: int, another: bool = False) -> str:
    """The OpenAI address to open. `another`: register a different account instead of the saved one."""
    saved = {} if another else _load().get("account") or {}
    state, nonce, verifier = rnd.token_urlsafe(32), rnd.token_urlsafe(32), rnd.token_urlsafe(64)
    redirect = f"http://127.0.0.1:{port}{CALLBACK}"
    q = {"client_id": saved.get("client_id") or NEW_CLIENT, "ext_agent_host_id": _host_id(), "response_type": "code", "redirect_uri": redirect,
         "scope": SCOPES, "resource": API, "state": state, "nonce": nonce, "code_challenge_method": "S256",
         "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest())}
    if saved:
        q |= {k: v for k, v in (("id_token_hint", saved.get("id_token")), ("login_hint", saved.get("email"))) if v}
        if PLAN not in saved.get("scopes", []):
            q["prompt"] = "consent"  # the plan was declined last time: ask again
    else:
        q["agent_name_hint"] = APP_NAME
    with _lock:
        for k in [k for k, v in _pending.items() if time.time() - v["at"] > 900]:
            del _pending[k]
        _pending[state] = {"nonce": nonce, "verifier": verifier, "redirect": redirect, "client_id": saved.get("client_id"), "sub": saved.get("subject"), "at": time.time()}
    return f"{AUTHORIZE}?{urlencode(q)}"


def _identity(token: str, client_id: str, nonce: str) -> dict:
    """The claims of an ID token, after checking who signed it and that it was made for this sign-in."""
    try:
        head, body, sig = token.split(".")
        h, claims = json.loads(_unb64(head)), json.loads(_unb64(body))
        if h.get("alg") != "RS256":
            raise SignInError("unexpected signature type")
        with _client() as c:
            keys = c.get(JWKS).raise_for_status().json()["keys"]
        jwk = next(k for k in keys if k.get("kid") == h.get("kid") and k.get("kty") == "RSA")
        n, e = (int.from_bytes(_unb64(jwk[x]), "big") for x in ("n", "e"))
        rsa.RSAPublicNumbers(e, n).public_key().verify(_unb64(sig), f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    except (ValueError, KeyError, TypeError, StopIteration, InvalidSignature, httpx.HTTPError) as x:
        raise SignInError("OpenAI's answer couldn't be verified. Try again.") from x
    aud = claims.get("aud")
    aud = aud if isinstance(aud, list) else [aud]
    ok = (claims.get("iss") == ISSUER and client_id in aud and (len(aud) == 1 or claims.get("azp") == client_id)
          and claims.get("exp", 0) > time.time() - 60 and rnd.compare_digest(str(claims.get("nonce", "")), nonce) and claims.get("sub"))
    if not ok:
        raise SignInError("OpenAI's answer wasn't meant for this sign-in. Try again.")
    return claims


def _tokens(a: dict, d: dict) -> dict:
    """The account with a new set of tokens: they always change together."""
    return {**a, "access_token": d["access_token"], "refresh_token": d.get("refresh_token") or a.get("refresh_token"),
            "expires_at": time.time() + float(d.get("expires_in") or 3600),
            "scopes": sorted(d["scope"].split()) if d.get("scope") else a.get("scopes", []), "saved_at": datetime.now(timezone.utc).isoformat()}


def finish(q: dict) -> None:
    """OpenAI sent the browser back: check it, swap the code for tokens and keep them."""
    with _lock:
        p = _pending.pop(q.get("state") or "", None)
    if not p or time.time() - p["at"] > 900:
        raise SignInError("That sign-in is too old or didn't start here. Press Continue with ChatGPT again.")
    if q.get("iss", ISSUER) != ISSUER:
        raise SignInError("The answer didn't come from OpenAI. Try again.")
    if q.get("error"):
        raise SignInError("You didn't allow it in ChatGPT, so nothing changed." if q["error"] == "access_denied" else "OpenAI couldn't finish the sign-in. Try again.")
    client_id = p["client_id"] or q.get("client_id")
    if not client_id or client_id == NEW_CLIENT or not q.get("code") or q.get("client_id", client_id) != client_id:
        raise SignInError("OpenAI's answer was incomplete. Try again.")
    try:
        with _client() as c:
            r = c.post(TOKEN, data={"grant_type": "authorization_code", "client_id": client_id, "code": q["code"], "code_verifier": p["verifier"],
                                    "redirect_uri": p["redirect"], "resource": API})
        d = r.json() if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError) as x:
        raise SignInError("Couldn't reach OpenAI. Try again.") from x
    if not d.get("access_token") or not d.get("id_token"):
        raise SignInError("OpenAI didn't accept the sign-in. Try again.")
    who = _identity(d["id_token"], client_id, p["nonce"])
    if p["sub"] and who["sub"] != p["sub"]:
        raise SignInError("That is a different ChatGPT account. Use \"Use another account\" to switch.")
    with _lock:
        f = _load()
        a = _tokens({"client_id": client_id, "subject": who["sub"], "issuer": ISSUER, "email": who.get("email") or "", "id_token": d["id_token"]}, d)
        f |= {"account": a, "welcome": not p["client_id"] and PLAN in a["scopes"]}
        _save(f)
        _pause.update(until=0.0, why="")
    if PLAN not in a["scopes"]:
        raise SignInError("You're signed in, but didn't allow Job Radar to use your plan. Press Continue with ChatGPT and allow it.")
    with db.session_scope() as s:
        update_settings(s, {"chatgpt": {"on": True, "seen": datetime.now(timezone.utc).isoformat()}})


def sign_out() -> bool:
    """End the session at OpenAI and forget the tokens. False: OpenAI couldn't be reached to confirm it."""
    with _lock:
        f = _load()
        a, sure = f.get("account") or {}, True
        if a.get("refresh_token"):
            sure = False
            for wait in (0, 1, 3):
                time.sleep(wait)
                try:
                    with _client() as c:
                        code = c.post(REVOKE, data={"token": a["refresh_token"], "token_type_hint": "refresh_token", "client_id": a["client_id"]}).status_code
                except httpx.HTTPError:
                    continue
                sure = code == 200
                if code < 500:
                    break
        if a:
            f["account"] = {k: a[k] for k in ("client_id", "subject", "issuer", "email", "scopes") if k in a}  # which registration to reuse next time
            _save(f)
        _pause.update(until=0.0, why="")
    with db.session_scope() as s:
        update_settings(s, {"chatgpt": {"on": False}})
    return sure


def _access(used: str = "") -> str:
    """A working access token. `used`: one OpenAI just refused, so get another unless that has happened already.
    One refresh at a time: the refresh token changes with each."""
    with _lock:
        f = _load()
        a = f.get("account") or {}
        if not a.get("refresh_token"):
            raise PlanLimit("You're signed out of ChatGPT. Sign in again in Settings → ChatGPT plan.")
        if a.get("access_token") != used and a.get("expires_at", 0) - time.time() > 120:
            return a["access_token"]
        try:
            with _client() as c:
                r = c.post(TOKEN, data={"grant_type": "refresh_token", "client_id": a["client_id"], "refresh_token": a["refresh_token"], "resource": API})
            d = r.json()
        except (httpx.HTTPError, ValueError) as x:
            raise ai_models.ModelError("Couldn't reach OpenAI to renew your ChatGPT sign-in. Try again in a minute.") from x
        if r.status_code == 200 and d.get("access_token"):
            f["account"] = _tokens(a, d)
            _save(f)
            return d["access_token"]
        if _code(d) in SIGNED_OUT:
            f["account"] = {k: v for k, v in a.items() if k not in ("access_token", "refresh_token", "expires_at")}
            _save(f)
            raise PlanLimit("Your ChatGPT sign-in has ended. Sign in again in Settings → ChatGPT plan.")
        raise ai_models.ModelError("OpenAI couldn't renew your ChatGPT sign-in. Try again in a minute.")


# ---------------- asking ----------------
def _code(d) -> str:
    e = d.get("error") if isinstance(d, dict) else None
    return str((e.get("code") or e.get("type") if isinstance(e, dict) else e) or "")


class _Busy(Exception):
    pass


def _fail(code: str, status: int = 0):
    """Turn OpenAI's error into what to do about it. Its own wording is not repeated."""
    if code == LIMIT:
        why = f"You've reached your ChatGPT usage limit, or the limit you set for Job Radar. See {USAGE}. Nothing was charged to your API key."
        _pause.update(until=time.time() + PAUSE, why=why)
        raise PlanLimit(why)
    if code == "subscription_sharing_user_not_eligible":
        why = "OpenAI says this ChatGPT account can't use its plan in other apps. Nothing was charged to your API key."
        _pause.update(until=time.time() + PAUSE, why=why)
        raise PlanLimit(why)
    if code in BUSY or status in (429, 500, 502, 503, 504) or code in ("server_error", "rate_limit_exceeded"):
        raise _Busy
    raise ai_models.ModelError(f"ChatGPT couldn't do this ({code or status or 'no reason given'}).")


def _read(lines) -> tuple[str, int, int]:
    """The answer from the event stream. Only `response.completed` counts as an answer."""
    parts, stop_at = [], time.monotonic() + SECONDS
    for line in lines:
        if time.monotonic() > stop_at:
            break
        if not line.startswith("data:") or line[5:].strip() in ("", "[DONE]"):
            continue
        try:
            ev = json.loads(line[5:])
        except ValueError:
            continue
        kind, r = ev.get("type"), ev.get("response") or {}
        if kind == "response.output_text.delta":
            parts.append(ev.get("delta") or "")
        elif kind == "response.completed":
            said = [c for o in r.get("output") or [] if o.get("type") == "message" for c in o.get("content") or []]
            if any(c.get("type") == "refusal" for c in said):
                raise ai_models.ModelError("The AI declined this request. Try a different job description.")
            u = r.get("usage") or {}
            return "".join(parts) or "".join(c.get("text") or "" for c in said), u.get("input_tokens") or 0, u.get("output_tokens") or 0
        elif kind == "response.incomplete":
            raise ai_models.ModelError("ChatGPT stopped before it was finished. Try again.")
        elif kind == "response.failed":
            _fail(_code(r))
        elif kind == "error":
            _fail(_code(ev) or str(ev.get("code") or ""))
    raise ai_models.ModelError("ChatGPT's answer was cut off. Try again.")


def ask(model_name: str, instructions: str, user: str, schema: dict, reasoning: dict | None = None) -> tuple[str, int, int]:
    """One request on the plan: (text, tokens in, tokens out). Only fields this kind of access takes are sent; never Fast mode."""
    body = {"model": model_name, "instructions": instructions, "input": [{"role": "user", "content": user}], "store": False, "stream": True,
            "text": {"format": {"type": "json_schema", "name": "answer", "schema": schema, "strict": True}}, **({"reasoning": reasoning} if reasoning else {})}
    token, renewed = _access(), False
    for wait in (2, 6, None, None):
        try:
            with _client(120) as c, c.stream("POST", f"{API}/responses", headers={"Authorization": f"Bearer {token}"}, json=body) as r:
                if r.status_code == 200:
                    return _read(r.iter_lines())
                r.read()
                try:
                    code = _code(r.json())
                except ValueError:
                    code = ""
            if r.status_code == 401 and not renewed:
                token, renewed = _access(token), True
                continue
            _fail(code, r.status_code)
        except _Busy:
            if wait is None:
                break
            time.sleep(wait)
        except httpx.HTTPError as x:
            raise ai_models.ModelError("The connection to ChatGPT was lost. Try again.") from x
    raise ai_models.ModelError("ChatGPT is busy right now. Try again in a minute.")


def offered() -> list[str]:
    """The models this account may use here."""
    try:
        with _client() as c:
            r = c.get(f"{API}/models", headers={"Authorization": f"Bearer {_access()}"})
        return [m["slug"] for m in r.json()["models"] if m.get("visibility") == "list"] if r.status_code == 200 else []
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return []


# ---------------- the Mac's hourly turn ----------------
def hourly(now: datetime | None = None) -> dict | None:
    """The AI work that waited for this Mac: match the new jobs, make the resumes, then the day's networking drafts. Leaves a note
    that the Mac is on. Runs just after the site's own hourly check."""
    from . import advance, network, pipeline
    if not covers():
        return None
    now = now or datetime.now(timezone.utc)
    with db.session_scope() as s:
        settings = get_settings(s)
        if not settings["chatgpt"]["on"]:
            return None
        update_settings(s, {"chatgpt": {"seen": now.isoformat()}})
    out, steps = {}, [("asked", advance.build_asked), ("matched", lambda: pipeline.match_waiting(now)), ("resumes", lambda: advance.build(time.monotonic() + 45 * 60, now))]
    if keys_off(settings):
        steps.append(("drafts", network.finish_drafts))
        steps.append(("network", lambda: network.morning(now)))  # the site left it to this Mac
    for name, step in steps:
        try:
            out[name] = step()
        except Exception as e:  # noqa: BLE001 - one part never stops the others
            log.warning("chatgpt: %s stopped (%s)", name, type(e).__name__)
            out[name] = {"error": type(e).__name__}
    return out


# ---------------- Settings page ----------------
def _only_here() -> None:
    if not here():
        raise HTTPException(400, "This only works in the Job Radar on your own Mac.")


@router.get("/api/chatgpt")
def show():
    if not tenancy.is_owner():
        raise HTTPException(404)
    with db.session_scope() as s:
        settings = get_settings(s)
    f = _load() if here() else {}
    a, on = f.get("account") or {}, connected()
    note, _note["text"] = _note["text"], ""
    return {**settings["chatgpt"], "here": here(), "live": here() and runtime.mac_writer(), "connected": on, "email": a.get("email", "") if on else "",
            "known": bool(a), "backup_key": bool(secrets.stored("openai_api_key")), "paused": _pause["why"] if on and time.time() < _pause["until"] else "", "welcome": bool(on and f.get("welcome")),
            "model": ai_models.BY_ID[model(settings)]["label"], "light": ai_models.BY_ID[LIGHT]["label"], "note": note, "usage": USAGE}


@router.get("/api/chatgpt/check")
def check():
    """Free: asks which models the account may use. Writes nothing and uses none of the plan."""
    _only_here()
    with db.session_scope() as s:
        m = model(get_settings(s))
    try:
        have = offered()
    except ai_models.ModelError as e:
        return {"ok": False, "detail": str(e)}
    label = ai_models.BY_ID[m]["label"]
    if not have:
        return {"ok": False, "detail": "OpenAI didn't say which models you can use. Try again in a minute."}
    return {"ok": True, "detail": f"{label} is included."} if m.split(":")[1] in have else {"ok": False, "detail": f"Your plan doesn't offer {label} here. Pick another OpenAI model in Resume Studio."}


class StartIn(BaseModel):
    another: bool = False


@router.post("/api/chatgpt/start")
def start(body: StartIn, request: Request):
    _only_here()
    return {"url": begin(request.url.port or 80, body.another)}


@router.get(CALLBACK)
def callback(request: Request):
    _only_here()
    try:
        finish(dict(request.query_params))
    except SignInError as e:
        _note["text"] = str(e)
    return RedirectResponse("/#settings/chatgpt", status_code=303, headers={"Cache-Control": "no-store"})


@router.post("/api/chatgpt/got-it")
def got_it():
    _only_here()
    with _lock:
        _save({**_load(), "welcome": False})
    return {}


@router.post("/api/chatgpt/sign-out")
def leave():
    _only_here()
    return {"confirmed": sign_out()}


class FallbackIn(BaseModel):
    fallback: bool | None = None
    backup: bool | None = None
    backup_daily: float | None = Field(default=None, ge=0.1, le=5)


@router.put("/api/chatgpt")
def save_choices(body: FallbackIn):
    if not tenancy.is_owner():
        raise HTTPException(404)
    with db.session_scope() as s:
        update_settings(s, {"chatgpt": body.model_dump(exclude_none=True)})
    return show()
