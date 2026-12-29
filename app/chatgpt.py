"""Use the owner's own ChatGPT plan for the AI, through OpenAI's "Sign in with ChatGPT" (no API key).

OpenAI offers this to open-source apps that run on the person's own computer:
https://developers.openai.com/siwc/token-sharing-open-source
So it works only in the Mac app and only for the owner. The sign-in must stay in a local file under that person's control
(OpenAI's terms), so the hosted website never has it, and nobody else's requests ever use it.

`only()` is the owner's switch "never use my API keys for AI". It is an ordinary setting, so in shared mode the website obeys
it too: there the AI is then off, instead of being paid for.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import secrets as rnd
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

import httpx
import jwt

from . import db, memo, runtime, tenancy
from .settings_store import get_settings, update_settings

ISSUER = "https://auth.openai.com"
AUTHORIZE = f"{ISSUER}/api/accounts/authorize"
TOKEN = f"{ISSUER}/api/accounts/oauth/token"
DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"
API = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
NEW_CLIENT = "dynamic_agent_client"  # only starts a first registration; never saved as our own id
CALLBACK = "/auth/chatgpt/callback"
USAGE = "https://chatgpt.com/settings/usage"
FILE = Path(os.environ.get("JR_CHATGPT_FILE") or "~/.config/job-radar/chatgpt.json").expanduser()
WAIT = 900  # seconds a started sign-in stays valid
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384", "EdDSA"]  # public-key signatures only
# The saved sign-in can't be used any more: forget the tokens and ask again.
DEAD = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"}
_TOKENS = ("id_token", "access_token", "refresh_token", "expires_at", "scopes")

_lock = threading.RLock()  # one refresh at a time: every refresh replaces the refresh token
_pending: dict[str, dict] = {}
_models: dict = {}


class SignInError(ValueError):
    """`code` is a short word the page turns into a sentence."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


class PlanError(ValueError):
    """The plan can't answer right now. `pause`: more requests would fail the same way, so stop instead of trying the next job."""

    def __init__(self, message: str, pause: bool = True):
        super().__init__(message)
        self.pause = pause


# ---------------- the saved sign-in ----------------
def allowed() -> bool:
    return not runtime.CLOUD and tenancy.is_owner()


def _read() -> dict:
    try:
        return json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {}


def _write(d: dict) -> None:
    """Replace the file in one step. Only this Mac account can read it."""
    FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=FILE.parent, prefix=".chatgpt-")  # mkstemp makes it 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(d, f)
        os.replace(tmp, FILE)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def _alone():
    """Also keeps a second copy of the app from refreshing at the same moment."""
    with _lock:
        FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(FILE.with_suffix(".lock"), "w") as f:
            with contextlib.suppress(ImportError):  # Windows has no fcntl
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX)
            yield


def signed_in() -> bool:
    if not allowed():
        return False
    d = _read()
    return bool(d.get("refresh_token")) and PLAN_SCOPE in (d.get("scopes") or [])


def only() -> bool:
    """The owner said: never use my API keys for AI."""
    if not tenancy.is_owner():
        return False
    seen = memo.get("chatgpt", "only")
    if seen is memo.MISSING:
        with db.session_scope() as s:
            seen = bool(get_settings(s)["chatgpt_only"])
        memo.put("chatgpt", "only", seen)
    return seen


def set_only(on: bool) -> None:
    memo.drop("chatgpt", "only")
    with db.session_scope() as s:
        update_settings(s, {"chatgpt_only": bool(on)})


def status() -> dict:
    d = _read() if allowed() else {}
    return {"allowed": allowed(), "signed_in": signed_in(), "email": d.get("email") if signed_in() else None, "only": only(), "usage": USAGE}


# ---------------- signing in ----------------
def start(port: int, other: bool = False) -> str:
    """The address at OpenAI to open. It sends the browser back to this app on 127.0.0.1. `other`: use a different ChatGPT account."""
    if not allowed():
        raise SignInError("not_here")
    with _alone():
        d = _read()
        if not d.get("host_id"):  # names this Mac, never the person; kept for good
            d["host_id"] = f"urn:uuid:{uuid.uuid4()}"
            _write(d)
    now = time.time()
    for k in [k for k, v in _pending.items() if v["at"] < now - WAIT]:
        _pending.pop(k, None)
    state, nonce, verifier = rnd.token_urlsafe(32), rnd.token_urlsafe(32), rnd.token_urlsafe(64)
    p = {"at": now, "nonce": nonce, "verifier": verifier, "client_id": None if other else d.get("client_id"), "subject": None if other else d.get("subject"),
         "redirect_uri": f"http://127.0.0.1:{int(port)}{CALLBACK}"}
    _pending[state] = p
    q = {"client_id": p["client_id"] or NEW_CLIENT, "ext_agent_host_id": d["host_id"], "response_type": "code", "redirect_uri": p["redirect_uri"],
         "scope": SCOPES, "resource": API, "state": state, "nonce": nonce, "code_challenge_method": "S256",
         "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()}
    if not p["client_id"]:
        q["agent_name_hint"] = "Job Radar"
    elif d.get("email"):
        q["login_hint"] = d["email"]
    return f"{AUTHORIZE}?{urlencode(q)}"


def finish(params: dict) -> None:
    """The browser came back. Nothing is saved unless every check passes."""
    if not allowed():
        raise SignInError("not_here")
    p = _pending.pop(params.get("state") or "", None)  # each one works once
    if not p or p["at"] < time.time() - WAIT:
        raise SignInError("expired")
    if params.get("error"):
        raise SignInError("declined" if params["error"] == "access_denied" else "failed")
    client, code = params.get("client_id") or p["client_id"], params.get("code")
    if not code or not client or client == NEW_CLIENT or (p["client_id"] and client != p["client_id"]):
        raise SignInError("failed")
    try:
        r = httpx.post(TOKEN, timeout=30, data={"grant_type": "authorization_code", "client_id": client, "code": code,
                                                "code_verifier": p["verifier"], "redirect_uri": p["redirect_uri"], "resource": API})
        t = r.json() if r.status_code == 200 else {}
        if not t.get("id_token") or not t.get("access_token"):
            raise SignInError("failed")
        who = _check_id(t["id_token"], client, p["nonce"])
    except (httpx.HTTPError, jwt.PyJWTError, ValueError, KeyError) as e:
        raise e if isinstance(e, SignInError) else SignInError("failed", type(e).__name__) from e
    if p["subject"] and who["sub"] != p["subject"]:
        raise SignInError("other_account")
    scopes = (t.get("scope") or "").split()
    with _alone():
        _write({"host_id": _read().get("host_id"), "issuer": ISSUER, "subject": who["sub"], "email": who.get("email"), "client_id": client, **_fresh(t), "scopes": scopes})
    _models.clear()
    if PLAN_SCOPE not in scopes or not t.get("refresh_token"):
        raise SignInError("no_plan")


def _check_id(token: str, client: str, nonce: str) -> dict:
    """The ID token is really from OpenAI, for this app and for this sign-in."""
    conf = httpx.get(DISCOVERY, timeout=15).raise_for_status().json()
    uri = conf["jwks_uri"]
    if not uri.startswith("https://"):
        raise ValueError("jwks_uri")
    keys = jwt.PyJWKSet.from_dict(httpx.get(uri, timeout=15).raise_for_status().json())
    key = keys[jwt.get_unverified_header(token)["kid"]]
    who = jwt.decode(token, key, algorithms=ALGORITHMS, audience=client, issuer=conf.get("issuer") or ISSUER, leeway=60,
                     options={"require": ["exp", "iss", "aud", "sub"]})
    if not rnd.compare_digest(str(who.get("nonce") or ""), nonce):
        raise ValueError("nonce")
    return who


def _fresh(t: dict) -> dict:
    out = {"access_token": t["access_token"], "expires_at": time.time() + float(t.get("expires_in") or 3600)}
    return out | {k: t[k] for k in ("refresh_token", "id_token") if t.get(k)}


def _forget(d: dict) -> None:
    _write({k: v for k, v in d.items() if k not in _TOKENS})  # the registration and this Mac's id stay for the next sign-in
    _models.clear()


def sign_out() -> bool:
    """True when OpenAI confirmed that the sign-in was ended there too."""
    with _alone():
        d, done = _read(), False
        if d.get("refresh_token"):
            for wait in (1, 3, None):
                try:
                    end = httpx.get(DISCOVERY, timeout=15).raise_for_status().json()["revocation_endpoint"]
                    r = httpx.post(end, timeout=15, data={"token": d["refresh_token"], "token_type_hint": "refresh_token", "client_id": d["client_id"]})
                    done = r.status_code == 200
                    if done or r.status_code < 500:
                        break
                except (httpx.HTTPError, ValueError, KeyError):
                    pass
                if wait:
                    time.sleep(wait)
        _forget(d)
    return done


def _access(force: str = "") -> str:
    """An access token with at least five minutes left. `force`: the one that was just refused."""
    with _alone():
        d = _read()
        if not allowed() or not d.get("refresh_token"):
            raise PlanError("Sign in with ChatGPT first: Settings → API keys, in Job Radar on your Mac.")
        if d.get("access_token") and d["access_token"] != force and d.get("expires_at", 0) > time.time() + 300:
            return d["access_token"]
        try:
            r = httpx.post(TOKEN, timeout=30, data={"grant_type": "refresh_token", "client_id": d["client_id"], "refresh_token": d["refresh_token"], "resource": API})
            t = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PlanError("Couldn't reach OpenAI to renew your ChatGPT sign-in. Try again in a minute.") from e
        if r.status_code == 200 and t.get("access_token"):
            _write({**d, **_fresh(t), **({"scopes": t["scope"].split()} if t.get("scope") else {})})
            return t["access_token"]
        if _code(t)[0] in DEAD:
            _forget(d)
            raise PlanError("Your ChatGPT sign-in has ended. Sign in again under Settings → API keys.")
        raise PlanError(f"OpenAI couldn't renew your ChatGPT sign-in (error {r.status_code}). Try again in a minute.")


# ---------------- using the plan ----------------
def _code(body) -> tuple[str, str]:
    """(error code, text) from any of the shapes OpenAI uses: {"error": {...}}, {"error": "..."} and {"detail": "..."}."""
    if not isinstance(body, dict):
        return "", ""
    e = body.get("error")
    if isinstance(e, dict):
        return str(e.get("code") or ""), str(e.get("message") or "")
    return str(e or ""), str(body.get("error_description") or body.get("detail") or "")


def _refused(status: int, body) -> PlanError:
    code, text = _code(body)
    if code == "subscription_sharing_usage_limit_exceeded" or (status == 429 and not code):
        return PlanError(f"ChatGPT usage limit reached. Review your plan or Job Radar's limit at {USAGE}. Nothing was charged to an API key.")
    if code == "subscription_sharing_user_not_eligible":
        return PlanError("This ChatGPT account can't be used by apps. It needs a personal Plus or Pro plan.")
    if code == "subscription_sharing_unsupported_capability":
        return PlanError(f"Your ChatGPT plan can't run this request ({text[:120] or 'unsupported'}). Pick another ChatGPT model.")
    if status == 401 or code == "subscription_sharing_invalid_user":
        return PlanError("OpenAI didn't accept your ChatGPT sign-in. Sign in again under Settings → API keys.")
    if status in (429, 500, 502, 503, 504):
        return PlanError("ChatGPT is busy right now. Try again in a few minutes.")
    return PlanError(f"ChatGPT refused the request (error {status or code}): {(text or code)[:200]}", pause=status == 403)


def models() -> list[str]:
    """The models this plan may use, best first. [] when OpenAI can't be asked right now."""
    if not signed_in():
        return []
    if _models.get("at", 0) > time.time() - 3600:
        return _models["slugs"]
    try:
        r = httpx.get(f"{API}/models", headers={"Authorization": f"Bearer {_access()}"}, timeout=10)
        slugs = [m["slug"] for m in r.json().get("models", []) if m.get("visibility") == "list"] if r.status_code == 200 else []
    except (httpx.HTTPError, PlanError, ValueError, KeyError, AttributeError):
        slugs = []
    _models.update(at=time.time() if slugs else time.time() - 3540, slugs=slugs)  # after a failure, ask again in a minute
    return slugs


def respond(model: str, instructions: str, user: str, schema: dict, name: str = "out", effort: str | None = None) -> tuple[str, int, int]:
    """One answer from the plan: (text, tokens in, tokens out). There is no fallback to an API key."""
    body = {"model": model, "instructions": instructions, "input": [{"role": "user", "content": user}], "store": False, "stream": True,
            "text": {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
            **({"reasoning": {"effort": effort}} if effort else {})}  # max_output_tokens and service_tier aren't accepted here
    token, renewed = _access(), False
    for wait in (3, 10, None):
        try:
            with httpx.stream("POST", f"{API}/responses", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=httpx.Timeout(240, connect=20)) as r:
                if r.status_code == 200:
                    return _read_stream(r.iter_lines())
                status, raw = r.status_code, r.read()
        except httpx.HTTPError as e:
            raise PlanError("The connection to ChatGPT was lost. Try again.", pause=False) from e
        try:
            err = json.loads(raw)
        except ValueError:
            err = {}
        if status == 401 and not renewed:
            token, renewed = _access(force=token), True
            continue
        if status not in (500, 502, 503, 504) or wait is None:
            raise _refused(status, err)
        time.sleep(wait)
    raise PlanError("ChatGPT is busy right now. Try again in a few minutes.")


def _read_stream(lines) -> tuple[str, int, int]:
    """Only response.completed counts as an answer. A stream that ends without it is a failure."""
    text = []
    for line in lines:
        if not line.startswith("data:") or line[5:].strip() in ("", "[DONE]"):
            continue
        try:
            ev = json.loads(line[5:])
        except ValueError:
            continue
        kind = ev.get("type")
        if kind == "response.output_text.delta":
            text.append(ev.get("delta") or "")
        elif kind == "response.completed":
            d = ev.get("response") or {}
            parts = [c for o in d.get("output") or [] if o.get("type") == "message" for c in o.get("content") or []]
            if any(c.get("type") == "refusal" for c in parts):
                raise PlanError("The AI declined this request. Try a different job description.", pause=False)
            u = d.get("usage") or {}
            return "".join(c.get("text") or "" for c in parts) or "".join(text), u.get("input_tokens") or 0, u.get("output_tokens") or 0
        elif kind == "response.incomplete":
            raise PlanError("ChatGPT stopped before the answer was finished. Try again.", pause=False)
        elif kind in ("response.failed", "error"):
            raise _refused(0, ev.get("response") or {"error": ev.get("error") or {"code": ev.get("code"), "message": ev.get("message")}})
    raise PlanError("The connection to ChatGPT was lost. Try again.", pause=False)
