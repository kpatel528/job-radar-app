"""Login, API-key input boxes, Discord bot, cron and upload routes (shared by the Mac and the Vercel versions)."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets as secrets_mod
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import bank as B
from . import cron, db, discord_bot, runtime, secrets, security, shared, tenancy
from .models import AuditLog, Setting, User
from .settings_store import get_settings, lock_user, update_settings

router = APIRouter()
COOKIE = "jr_session"
VIEW = "web_view"  # the row in settings
SECURE_COOKIE = "__Host-jr_session"  # over HTTPS: browsers then refuse a copy set by another subdomain or over plain HTTP
OLD_COOKIE_ENDS = 1801440000  # 2027-02-01: sign-ins made before the rename have all expired by then
SESSION_DAYS = 30
OPEN_PATHS = ("/login", "/api/login", "/api/discord/interactions", "/api/cron/", "/static/", "/favicon",
              "/metrics", "/healthz", "/readyz", "/privacy", "/guide")  # /metrics checks its own bearer token in the cloud


# ---------------- sessions and accounts ----------------
OPEN_PATHS = OPEN_PATHS + ("/api/signup", "/api/signup/info", "/api/reset")


def _session_key() -> bytes:
    base = (runtime.master_key() or "") + "|" + (runtime.password() or "")
    return hashlib.sha256(("jr-session|" + base).encode()).digest()


def make_session(uid: int = tenancy.OWNER, start: int = 0) -> str:
    exp = str(max(int(time.time()), start) + SESSION_DAYS * 86400)
    sig = hmac.new(_session_key(), f"{uid}.{exp}".encode(), hashlib.sha256).hexdigest()
    return f"{uid}.{exp}.{sig}"


def session_user(tok: str | None) -> int | None:
    """The user id a session cookie belongs to, or None. Old two-part cookies (owner, before accounts) still work."""
    if not tok or "." not in tok:
        return None
    parts = tok.split(".")
    if len(parts) == 2:
        uid, (exp, sig), msg = tenancy.OWNER, parts, parts[0]
    elif len(parts) == 3 and parts[0].isdigit():
        uid, exp, sig = int(parts[0]), parts[1], parts[2]
        msg = f"{uid}.{exp}"
    else:
        return None
    good = hmac.new(_session_key(), msg.encode(), hashlib.sha256).hexdigest()
    if not (hmac.compare_digest(sig, good) and exp.isdigit() and int(exp) > time.time()):
        return None
    with db.session_scope() as s:
        u = s.get(User, uid)
        if u is None or u.disabled or int(exp) - SESSION_DAYS * 86400 < (u.sessions_from or 0):  # signed out everywhere since
            return None
    return uid


def session_cookie(request: Request) -> str | None:
    tok = request.cookies.get(SECURE_COOKIE)
    if tok is None and not (runtime.CLOUD and time.time() > OLD_COOKIE_ENDS):
        tok = request.cookies.get(COOKIE)
    return tok


def _end_sessions(u: User) -> None:
    """Every sign-in made until now stops working. The caller then gives this browser a new one."""
    u.sessions_from = int(time.time()) + 1


def valid_session(tok: str | None) -> bool:
    return session_user(tok) is not None


def is_open(path: str) -> bool:
    return path == "/login" or any(path.startswith(p) for p in OPEN_PATHS if p != "/login")


def _hash_pw(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def _check_pw(pw: str, stored: str | None) -> bool:
    try:
        _, salt, h = (stored or "").split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(got.hex(), h)
    except ValueError:
        return False


def _set_cookie(r: JSONResponse, request: Request, uid: int, start: int = 0) -> JSONResponse:
    https = request.url.scheme == "https" or runtime.CLOUD
    r.set_cookie(SECURE_COOKIE if https else COOKIE, make_session(uid, start), max_age=SESSION_DAYS * 86400, httponly=True,
                 samesite="lax", secure=https, path="/")
    if https:
        r.delete_cookie(COOKIE, path="/")
    return r


def _client(request: Request) -> str:
    return (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "") or "?").split(",")[0].strip()


def _too_many(s, kind: str, limit: int, minutes: int, who: str | None = None) -> bool:
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    q = select(AuditLog).where(AuditLog.kind == kind, AuditLog.at >= since).execution_options(all_users=True)
    rows = s.execute(q).scalars().all()
    if who is not None:
        rows = [r for r in rows if (r.detail or {}).get("who") == who]
    return len(rows) >= limit


def _digest(v: str) -> str:
    return hmac.new(_session_key(), v.encode(), hashlib.sha256).hexdigest()[:24]


def _who(request: Request) -> str:
    """The caller's network address, scrambled with the site's key: enough to count attempts, not to look anyone up."""
    return _digest(_client(request))


_DECOY = _hash_pw(secrets_mod.token_hex(8))


class LoginIn(BaseModel):
    password: str = Field(max_length=200)
    email: str = Field(default="", max_length=260)


EMAIL_RX = r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,24}$"


@router.post("/api/login")
def login(body: LoginIn, request: Request):
    email = body.email.strip().lower()
    # per address, and per account so many addresses can't share the guessing; counted before the password is checked
    if not (security.hit(f"login:{_who(request)}", 20, 900) and security.hit(f"login-acct:{_digest(email or 'owner')}", 60, 900)):
        raise HTTPException(429, "Too many attempts. Wait 15 minutes.")
    with db.session_scope() as s:
        if _too_many(s, "login_failed", 8, 15, _who(request)):
            raise HTTPException(429, "Too many attempts. Wait 15 minutes.")
        uid = None
        if email and email != "owner":
            u = s.execute(select(User).where(User.email == email)).scalar_one_or_none()
            ok = _check_pw(body.password, u.pw_hash if u else _DECOY)  # same work either way, so timing doesn't reveal accounts
            if u and ok and not u.disabled:
                uid = u.id
                u.last_login_at = datetime.now(timezone.utc)
        else:
            pw = runtime.password()
            if not pw:
                raise HTTPException(503, "JR_PASSWORD is not set on the server. Add it in Vercel → Settings → Environment Variables, then redeploy.")
            if hmac.compare_digest(body.password.encode(), pw.encode()):
                uid = tenancy.OWNER
        with tenancy.acting_as(uid or tenancy.OWNER):
            s.add(AuditLog(kind="login" if uid else "login_failed", detail={"who": _who(request)}))
    if not uid:
        raise HTTPException(401, "Wrong email or password")
    return _set_cookie(JSONResponse({"ok": True}), request, uid)


def signup_config() -> dict:
    """The owner's choice: who may create an account. Kept in the owner's settings."""
    with tenancy.acting_as(tenancy.OWNER), db.session_scope() as s:
        cfg = get_settings(s).get("signup") or {}
        if not cfg.get("code"):
            cfg = {"mode": cfg.get("mode", "invite"), "code": secrets_mod.token_urlsafe(9)}
            update_settings(s, {"signup": cfg})
        return {"mode": cfg.get("mode", "invite"), "code": cfg["code"]}


@router.get("/api/signup/info")
def signup_info():
    return {"mode": signup_config()["mode"]}  # never the code


class SignupIn(BaseModel):
    email: str = Field(max_length=260)
    password: str = Field(max_length=200)
    invite: str = Field(default="", max_length=100)


@router.post("/api/signup")
def signup(body: SignupIn, request: Request):
    import re
    if not runtime.CLOUD and not runtime.password():
        raise HTTPException(400, "Accounts are only used on the hosted version.")
    if not security.hit(f"signup:{_who(request)}", 15, 3600):  # invite guesses count too
        raise HTTPException(429, "Too many tries from this network. Try again in an hour.")
    cfg = signup_config()
    if cfg["mode"] == "off":
        raise HTTPException(403, "Sign-ups are closed.")
    if cfg["mode"] == "invite" and not hmac.compare_digest(body.invite.strip().encode(), cfg["code"].encode()):
        raise HTTPException(403, "That invite code isn't right. Ask the person who runs this site for one.")
    email = body.email.strip().lower()
    if not re.match(EMAIL_RX, email) or email == "owner":
        raise HTTPException(400, "Enter a valid email address.")
    if len(body.password) < 10 or len(body.password) > 200:
        raise HTTPException(400, "Use a password of at least 10 characters.")
    with db.session_scope() as s:
        if _too_many(s, "signup", 3, 60, _who(request)):
            raise HTTPException(429, "Too many sign-ups from this network. Try again in an hour.")
        if s.execute(select(User).where(User.email == email)).scalar_one_or_none():
            raise HTTPException(409, "An account with that email already exists. Sign in instead.")
        code, hashed = _new_code()
        u = User(email=email, recovery_hash=hashed, pw_hash=_hash_pw(body.password), sessions_from=int(time.time()))  # an older sign-in can never fit a new account
        s.add(u)
        s.flush()
        uid = u.id
        with tenancy.acting_as(uid):
            s.add(AuditLog(kind="signup", detail={"who": _who(request)}))
    return _set_cookie(JSONResponse({"ok": True, "recovery_code": code}), request, uid)


# ---------------- a forgotten password ----------------
# No email is sent: this site has no mail service of its own. Each account has a recovery code, shown once, and the owner can
# make a link for someone who lost theirs. Both work once. Only their hashes are stored; they are random, so a plain hash is enough.
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I to mix up
LINK_HOURS = 24


def _hash_code(code: str) -> str:
    import re
    return hashlib.sha256(re.sub(r"[^A-Z0-9]", "", code.upper()).encode()).hexdigest()


def _new_code() -> tuple[str, str]:
    code = "-".join("".join(secrets_mod.choice(CODE_LETTERS) for _ in range(5)) for _ in range(4))
    return code, _hash_code(code)


class ResetIn(BaseModel):
    new: str = Field(max_length=200)
    email: str = Field(default="", max_length=260)
    code: str = Field(default="", max_length=60)
    link: str = Field(default="", max_length=120)  # "<user id>.<random>", from the owner's link


@router.post("/api/reset")
def reset_password(body: ResetIn, request: Request):
    """A new password, for someone who can't sign in. Ends every sign-in, and gives a new recovery code."""
    uid, _, token = body.link.partition(".")
    email = body.email.strip().lower()
    if not (security.hit(f"reset:{_who(request)}", 10, 900) and security.hit(f"reset-acct:{_digest(uid if body.link else email)}", 10, 900)):
        raise HTTPException(429, "Too many tries. Wait 15 minutes.")
    if len(body.new) < 10:
        raise HTTPException(400, "Use a password of at least 10 characters.")
    with db.session_scope() as s:
        if body.link:
            u = s.get(User, int(uid)) if uid.isascii() and uid.isdigit() and len(uid) < 10 else None
            stored = u.reset_hash if u and (u.reset_until or 0) > time.time() else None
            given, wrong = hashlib.sha256(token.encode()).hexdigest(), "This link has been used or is too old. Ask the person who runs this site for a new one."
        else:
            u = s.execute(select(User).where(User.email == email)).scalar_one_or_none()
            stored, given, wrong = u.recovery_hash if u else None, _hash_code(body.code), "That email and recovery code don't match."
        if not hmac.compare_digest(stored or "none", given) or u.disabled or u.id == tenancy.OWNER:
            raise HTTPException(403, wrong)
        code, u.recovery_hash = _new_code()
        u.pw_hash, u.reset_hash, u.reset_until = _hash_pw(body.new), None, None
        _end_sessions(u)
        u.last_login_at = datetime.now(timezone.utc)
        uid, start = u.id, u.sessions_from
        with tenancy.acting_as(uid):
            s.add(AuditLog(kind="password_reset", detail={"by": "link" if body.link else "code"}))
            s.flush()
    return _set_cookie(JSONResponse({"ok": True, "recovery_code": code}), request, uid, start)


class ViewIn(BaseModel):
    tab: str = Field("top", max_length=20, pattern=r"^\w+$")
    kind: str = Field("", max_length=30, pattern=r"^[\w-]*$")
    onlyNew: bool = True
    showInelig: bool = False
    hideApplied: bool = False
    posted: str = Field("", pattern=r"^(\d{1,4}[hd]?)?$")
    sort: Literal["best", "newest"] = "best"
    theme: Literal["light", "dark"] | None = None


@router.post("/api/view")
def save_view(body: ViewIn):
    """The Jobs filters and the theme, kept with the account so the Mac and the website open the same way."""
    with db.session_scope() as s:
        lock_user(s, 5)
        row = s.get(Setting, (tenancy.current(), VIEW))
        if row:
            row.value = body.model_dump()
        else:
            s.add(Setting(user_id=tenancy.current(), key=VIEW, value=body.model_dump()))
    return {"ok": True}


@router.get("/api/me")
def me():
    uid = tenancy.current()
    if uid == tenancy.OWNER:
        with db.session_scope() as s:
            row = s.get(Setting, (uid, VIEW))
            view = row.value if row else None
            site = "" if runtime.CLOUD else get_settings(s).get("public_url") or ""
        # live: this is your website, or your Mac working on the website's data. Both show the same pages.
        return {"id": uid, "email": None, "owner": True, "cloud": runtime.CLOUD, "live": runtime.CLOUD or runtime.mac_writer(), "site": site, "sign_in": runtime.login_required(), "view": view}
    with db.session_scope() as s:
        row = s.get(Setting, (uid, VIEW))
        u = s.get(User, uid)
        st = shared.state()
        return {"id": uid, "email": u.email if u else None, "recovery": bool(u and u.recovery_hash), "owner": False, "cloud": runtime.CLOUD, "sign_in": True,
                "view": row.value if row else None,
                "share": {k: st[k] for k in ("on", "active", "current", "late", "owes")}}


@router.post("/api/logout")
def logout():
    r = JSONResponse({"ok": True})
    r.delete_cookie(COOKIE, path="/")
    r.delete_cookie(SECURE_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return r


class PasswordIn(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


@router.post("/api/account/password")
def change_password(body: PasswordIn, request: Request):
    """Needs the current password, and ends every other sign-in: if someone else had the old one, they're out."""
    uid = tenancy.current()
    if uid == tenancy.OWNER:
        raise HTTPException(400, "The owner's password is JR_PASSWORD on the server. Change it there and redeploy; that signs everyone out too.")
    if not security.hit(f"password:{uid}", 10, 900):
        raise HTTPException(429, "Too many attempts. Wait 15 minutes.")
    if len(body.new) < 10:
        raise HTTPException(400, "Use a password of at least 10 characters.")
    with db.session_scope() as s:
        u = s.get(User, uid)
        if not _check_pw(body.current, u.pw_hash):
            raise HTTPException(403, "That isn't your current password.")
        u.pw_hash = _hash_pw(body.new)
        _end_sessions(u)
        start = u.sessions_from
        s.add(AuditLog(kind="password_changed", detail={}))
    return _set_cookie(JSONResponse({"ok": True}), request, uid, start)


@router.post("/api/account/sign-out-everywhere")
def sign_out_everywhere(request: Request):
    if not runtime.login_required():
        raise HTTPException(400, "This copy has no sign-in.")
    with db.session_scope() as s:
        u = s.get(User, tenancy.current())
        _end_sessions(u)
        start = u.sessions_from
        s.add(AuditLog(kind="signed_out_everywhere", detail={}))
    return _set_cookie(JSONResponse({"ok": True}), request, tenancy.current(), start)


class DeleteIn(BaseModel):
    password: str = Field(max_length=200)


@router.post("/api/account/recovery-code")
def new_recovery_code(body: DeleteIn):
    """Shown once. Replaces the earlier code."""
    uid = tenancy.current()
    if uid == tenancy.OWNER:
        raise HTTPException(400, "The owner's password is JR_PASSWORD on the server, so it needs no code.")
    if not security.hit(f"password:{uid}", 10, 900):
        raise HTTPException(429, "Too many attempts. Wait 15 minutes.")
    with db.session_scope() as s:
        u = s.get(User, uid)
        if not _check_pw(body.password, u.pw_hash):
            raise HTTPException(403, "That isn't your current password.")
        code, u.recovery_hash = _new_code()
        s.add(AuditLog(kind="recovery_code_made", detail={}))
    return {"recovery_code": code}


@router.post("/api/account/delete")
def delete_account(body: DeleteIn):
    """The account, its data, files and API keys. Needs the password, so an unlocked computer isn't enough."""
    uid = tenancy.current()
    if uid == tenancy.OWNER:
        raise HTTPException(400, "The owner account can't be deleted here.")
    if not security.hit(f"password:{uid}", 10, 900):
        raise HTTPException(429, "Too many attempts. Wait 15 minutes.")
    with db.session_scope() as s:
        u = s.get(User, uid)
        if not _check_pw(body.password, u.pw_hash):
            raise HTTPException(403, "That isn't your current password.")
    from . import ops
    ops.delete_account()
    return logout()


class SignupCfgIn(BaseModel):
    mode: str
    new_code: bool = False


@router.get("/api/admin/signup")
def admin_signup():
    owner_only()
    cfg = signup_config()
    with db.session_scope() as s:
        users = s.execute(select(User).where(User.id != tenancy.OWNER).order_by(User.id)).scalars().all()
        return {**cfg, "users": [{"id": u.id, "email": u.email, "created_at": u.created_at.isoformat(),
                                  "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
                                  "disabled": u.disabled} for u in users]}


@router.post("/api/admin/signup")
def admin_signup_set(body: SignupCfgIn):
    owner_only()
    if body.mode not in ("off", "invite", "open"):
        raise HTTPException(400, "mode must be off, invite or open")
    cfg = signup_config()
    patch = {"mode": body.mode, "code": secrets_mod.token_urlsafe(9) if body.new_code else cfg["code"]}
    with db.session_scope() as s:
        update_settings(s, {"signup": patch})
    return admin_signup()


@router.post("/api/admin/users/{uid}/disable")
def admin_disable(uid: int, disabled: bool = True):
    owner_only()
    if uid == tenancy.OWNER:
        raise HTTPException(400, "The owner account can't be disabled.")
    with db.session_scope() as s:
        u = s.get(User, uid)
        if not u:
            raise HTTPException(404)
        u.disabled = disabled
    return {"ok": True}


@router.post("/api/admin/users/{uid}/reset-link")
def admin_reset_link(uid: int):
    """For someone who lost their recovery code. The owner sends it to them; it works once, for a day."""
    owner_only()
    if uid == tenancy.OWNER:
        raise HTTPException(400, "The owner's password is JR_PASSWORD on the server.")
    token = secrets_mod.token_urlsafe(32)
    with db.session_scope() as s:
        u = s.get(User, uid)
        if not u:
            raise HTTPException(404)
        u.reset_hash, u.reset_until = hashlib.sha256(token.encode()).hexdigest(), int(time.time()) + LINK_HOURS * 3600
        s.add(AuditLog(kind="reset_link_made", detail={"for": uid}))
    return {"path": f"/login#reset={uid}.{token}", "hours": LINK_HOURS}  # after the #, so it never reaches a server log


def owner_only() -> None:
    if not tenancy.is_owner():
        raise HTTPException(403, "Only the site owner can do that.")


# ---------------- API keys (input boxes) ----------------
ESSENTIAL_KEYS = ("anthropic_api_key", "theirstack_api_key", "discord_webhook", "gmail_address", "gmail_app_password", "hunter_api_key", "firecrawl_api_key")


@router.get("/api/secrets")
def list_secrets():
    st, works = secrets.own_status(), secrets.status()
    names = list(secrets.CATALOG) if tenancy.is_owner() else list(ESSENTIAL_KEYS)
    return {"where": secrets.where(), "keys": [{"name": k, **secrets.CATALOG[k], "set": st[k], "unreadable": st[k] and not bool(secrets.stored(k)), "shared": works[k] and not st[k]} for k in names]}


class SecretIn(BaseModel):
    value: str


@router.post("/api/secrets/{name}")
def set_secret(name: str, body: SecretIn):
    if name not in secrets.CATALOG or (not tenancy.is_owner() and name not in ESSENTIAL_KEYS):
        raise HTTPException(404, "Unknown key")
    v = body.value.strip()
    if not v or len(v) > 4000 or any(c in v for c in "\r\n"):
        raise HTTPException(400, "Paste the key on one line")
    if name.startswith("discord_webhook") and not v.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        raise HTTPException(400, "That doesn't look like a Discord webhook URL")
    try:
        secrets.set(name, v)
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from e
    with db.session_scope() as s:
        s.add(AuditLog(kind="secret_set", detail={"name": name}))  # never the value
    return {"ok": True, "set": True}


@router.delete("/api/secrets/{name}")
def delete_secret(name: str):
    if name not in secrets.CATALOG:
        raise HTTPException(404)
    secrets.delete(name)
    with db.session_scope() as s:
        s.add(AuditLog(kind="secret_deleted", detail={"name": name}))
    return {"ok": True}


@router.post("/api/secrets/{name}/test")
def test_secret(name: str):
    """Free checks only (list models / who-am-I). Never spends budget."""
    v = secrets.stored(name)  # never the site owner's
    if not v:
        if secrets.own_status().get(name):
            raise HTTPException(400, "This saved key cannot be read. Add it again.")
        raise HTTPException(400, "Not set")
    if name.startswith("gmail_"):
        from . import mail, outbox
        try:
            mail.close(mail.connect())
            outbox.can_send()
            return {"ok": True, "detail": "works: Gmail can be read, and letters can be sent when you press Send"}
        except (mail.MailError, outbox.Refused) as e:
            return {"ok": False, "detail": str(e)}
    try:
        if name == "anthropic_api_key":
            r = httpx.get("https://api.anthropic.com/v1/models", headers={"x-api-key": v, "anthropic-version": "2023-06-01"}, timeout=15)
        elif name == "openai_api_key":
            r = httpx.get("https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {v}"}, timeout=15)
        elif name == "gemini_api_key":
            r = httpx.get("https://generativelanguage.googleapis.com/v1beta/models", headers={"x-goog-api-key": v}, timeout=15)
        elif name == "hunter_api_key":
            r = httpx.get("https://api.hunter.io/v2/account", headers={"X-API-KEY": v}, timeout=15)
        elif name == "firecrawl_api_key":
            r = httpx.get("https://api.firecrawl.dev/v2/team/credit-usage", headers={"Authorization": f"Bearer {v}"}, timeout=15)
            if r.status_code == 200:
                left = (r.json().get("data") or {}).get("remainingCredits")
                return {"ok": True, "detail": f"works, {left:,} credits left" if isinstance(left, (int, float)) else "works"}
        elif name == "github_token":
            r = httpx.get("https://api.github.com/user", headers={"Authorization": f"Bearer {v}"}, timeout=15)
        elif name == "discord_bot_token":
            r = discord_bot.rest("GET", "/users/@me")
        elif name.startswith("discord_webhook"):
            r = httpx.get(v, timeout=15)  # GET on a webhook URL returns its info, posts nothing
        elif name == "discord_public_key":
            ok = len(v) == 64 and all(c in "0123456789abcdefABCDEF" for c in v)
            return {"ok": ok, "detail": "looks right" if ok else "should be 64 hex characters"}
        else:
            return {"ok": None, "detail": "No free test for this key; it is checked on the next run."}
    except httpx.HTTPError as e:
        return {"ok": False, "detail": f"network error: {type(e).__name__}"}
    ok = r.status_code == 200
    return {"ok": ok, "detail": "works" if ok else f"rejected (HTTP {r.status_code})"}


# ---------------- Discord bot ----------------
@router.get("/api/discord/status")
def discord_status():
    owner_only()
    with db.session_scope() as s:
        st = get_settings(s)
    dc = st["discord"]
    gw = {"status": "n/a (cloud uses the interactions URL)"} if runtime.CLOUD else __import__("app.discord_gateway", fromlist=["state"]).state
    return {"bot_token": bool(discord_bot.token()), "public_key": bool(secrets.get("discord_public_key")),
            "application_id": dc.get("application_id", ""), "owner_set": bool(dc.get("owner_user_id")),
            "channel_ids": dc.get("channel_ids", {}), "gateway": gw, "cloud": runtime.CLOUD,
            "public_url": st.get("public_url", ""),
            "invite_url": discord_bot.invite_url(dc["application_id"]) if dc.get("application_id") else ""}


@router.get("/api/discord/channels")
def discord_channels():
    owner_only()
    if not discord_bot.token():
        raise HTTPException(400, "Paste the bot token first")
    try:
        return {"channels": discord_bot.text_channels()}
    except httpx.HTTPStatusError as e:
        raise HTTPException(400, f"Discord said HTTP {e.response.status_code}. Check the token and that the bot is in your server.") from e


@router.post("/api/discord/test")
def discord_test():
    owner_only()
    with db.session_scope() as s:
        st = get_settings(s)
        if not discord_bot.configured(st, "system"):
            raise HTTPException(400, "Set the bot token and the #system channel first")
        buttons = [{"label": "Test a button", "custom_id": "jr:noop:test", "style": "primary"}]
        if not st["discord"].get("owner_user_id"):
            claim = discord_bot.new_claim_nonce()
            update_settings(s, {"discord": {"claim": claim}})
            buttons.insert(0, {"label": "I'm the owner", "custom_id": f"jr:claim:{claim['nonce']}", "style": "success"})
        try:
            discord_bot.send(st, "system", "✅ Job Radar bot is connected." + ("" if st["discord"].get("owner_user_id")
                             else " Click **I'm the owner** within 10 minutes so only you can use the buttons."), buttons=buttons)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, f"Could not post: {e}") from e
    return {"ok": True}


@router.post("/api/discord/interactions")
async def discord_interactions(request: Request):
    body = await request.body()
    pk = secrets.get("discord_public_key")
    sig, ts = request.headers.get("X-Signature-Ed25519", ""), request.headers.get("X-Signature-Timestamp", "")
    if not pk or not discord_bot.verify(pk, sig, ts, body):
        return Response("invalid request signature", status_code=401)
    import json
    payload = json.loads(body)
    with db.session_scope() as s:
        return JSONResponse(discord_bot.handle_interaction(s, get_settings(s), payload))


# ---------------- cron (Vercel) ----------------
@router.get("/api/cron/tick")
@router.get("/api/cron/tick/{slot}")
def cron_tick(request: Request, slot: str = ""):
    secret = runtime.cron_secret()
    auth = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(auth.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401)
    return cron.tick()



@router.get("/api/cron/latex-check")
def latex_check(request: Request):
    """Health check (cron secret): compiles a small resume with your template, so you know PDFs work on this deployment."""
    secret = runtime.cron_secret()
    auth = request.headers.get("authorization", "")
    if not secret or not hmac.compare_digest(auth.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401)
    from . import latex
    with db.session_scope() as s:
        tpl = get_settings(s)["latex"].get("template_tex", "")
    doc = {"contact": {"name": "Check"}, "headline_title": "Check", "headline_skills": ["SQL"], "education": [],
           "skill_lines": [{"label": "Skills", "items": ["Python"]}],
           "sections": [{"name": "Experience", "entries": [{"title": "T", "location": "", "org": "O", "dates": "2025", "bullets": ["Did 30% & more."]}]}]}
    t = time.time()
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "c.pdf"
        ok, msg = latex.compile_tex(latex.render_resume(doc, None, tpl), out)
        pages = latex.check_pdf(out)["pages"] if ok else None
    return {"ok": ok, "compiler": latex.compiler_name(), "own_template": bool(latex.resolve_file(tpl)) if tpl else False,
            "seconds": round(time.time() - t, 1), "pages": pages, "message": msg[:500]}

# ---------------- uploads that replace "type a path on this Mac" ----------------
@router.post("/api/bank/upload")
async def bank_upload(request: Request):
    """mode=setup: a finished .tex becomes the template + bank. mode=import: .tex/.pdf files become candidates."""
    form = await request.form()
    mode = form.get("mode", "import")
    files = form.getlist("files")
    if not files or len(files) > 20:
        raise HTTPException(400, "Choose between 1 and 20 files")
    tmpdir = Path(tempfile.mkdtemp())
    done, total = [], 0
    for f in files:
        name = Path(f.filename or "upload").name
        data = await f.read()
        if len(data) > 8_000_000:
            raise HTTPException(400, f"{name} is too large")
        p = tmpdir / name
        p.write_bytes(data)
        if mode == "setup":
            if p.suffix != ".tex":
                raise HTTPException(400, "Setup needs a finished .tex resume")
            bk = B.bootstrap_from_tex(p)
            if runtime.db_storage():
                from . import storage
                storage.put("file:" + name, data)
                tpl = name
            else:
                keep = B.BANK_DIR / "templates"
                keep.mkdir(parents=True, exist_ok=True)
                (keep / name).write_bytes(data)
                tpl = str(keep / name)
            with db.session_scope() as s:
                update_settings(s, {"latex": {"template_tex": tpl, "base_resume_tex": tpl}})
                n = B.import_candidates(s, name, B.parse_tex(p.read_text())["entries"], 2)
            return {"entries": len(bk["entries"]), "candidates": n}
        with db.session_scope() as s:
            if p.suffix == ".tex":
                entries, trust = B.parse_tex(p.read_text())["entries"], 2
            elif p.suffix.lower() == ".pdf":
                try:
                    entries, trust = B.parse_pdf_text(B.pdf_text(p)), 3
                except Exception:  # noqa: BLE001
                    done.append({"file": name, "new": 0, "error": "could not read this PDF"})
                    continue
            else:
                done.append({"file": name, "new": 0, "error": "only .tex and .pdf"})
                continue
            n = B.import_candidates(s, name, entries, trust)
            total += n
            done.append({"file": name, "new": n})
    return {"files": done, "candidates": total}


# ---------------- job preferences inbox ----------------
class PrefsIn(BaseModel):
    text: str


@router.get("/api/prefs")
def get_prefs():
    with db.session_scope() as s:
        return get_settings(s).get("job_prefs") or {"text": "", "filters": None}


@router.put("/api/prefs")
def put_prefs(body: PrefsIn):
    from . import prefs
    text = body.text.strip()[:2000]
    with db.session_scope() as s:
        st = get_settings(s)
        filters, how = prefs.parse(s, st, text) if text else (None, "cleared")
        saved = {"text": text, "filters": filters, "how": how, "saved_at": datetime.now(timezone.utc).isoformat()}
        update_settings(s, {"job_prefs": None})  # replace, don't merge old lists
        update_settings(s, {"job_prefs": saved})
    return saved
