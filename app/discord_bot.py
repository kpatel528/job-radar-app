"""Discord bot with buttons.

Sending: REST (POST /channels/{id}/messages) with the bot token, to channel IDs set in Settings.
Receiving clicks:
- On Vercel: Discord POSTs to /api/discord/interactions (Ed25519-verified with the app's public key).
- On the Mac: a gateway connection (discord.py, app/discord_gateway.py) receives the same events; no public URL needed.
Both call handle_interaction(), which only acts for the owner's Discord user ID.
Closing an application always needs a second "Yes, close it" click (owner confirmation).
"""
from __future__ import annotations

import secrets as pysecrets
import time
from datetime import datetime, timezone

import httpx

from . import secrets
from .models import Application, ApplicationEvent, AuditLog, Job, Reminder

API = "https://discord.com/api/v10"
PING, COMPONENT = 1, 3
R_PONG, R_MESSAGE, R_UPDATE = 1, 4, 7
EPHEMERAL = 64
STYLE = {"primary": 1, "secondary": 2, "success": 3, "danger": 4, "link": 5}


# ---------------- sending ----------------
def token() -> str | None:
    return secrets.get("discord_bot_token")


def configured(settings: dict, channel: str) -> bool:
    return bool(token() and (settings.get("discord", {}).get("channel_ids", {}) or {}).get(channel))


def _headers() -> dict:
    return {"Authorization": f"Bot {token()}", "User-Agent": "DiscordBot (job-radar, 1.0)"}


def rest(method: str, path: str, json: dict | None = None, timeout: float = 20) -> httpx.Response:
    return httpx.request(method, API + path, headers=_headers(), json=json, timeout=timeout)


def components(buttons: list[dict] | None, selects: list[dict] | None = None) -> list[dict]:
    rows: list[dict] = []
    for sel in selects or []:
        rows.append({"type": 1, "components": [{
            "type": 3, "custom_id": sel["custom_id"], "placeholder": sel["placeholder"][:150],
            "min_values": 1, "max_values": min(len(sel["options"]), 25),
            "options": [{"label": o["label"][:100], "value": str(o["value"])[:100],
                         **({"description": o["description"][:100]} if o.get("description") else {})} for o in sel["options"][:25]],
        }]})
    row: list[dict] = []
    for b in buttons or []:
        c = {"type": 2, "label": b["label"][:80], "style": STYLE.get(b.get("style", "secondary"), 2)}
        if b.get("url"):
            c["style"], c["url"] = 5, b["url"]
        else:
            c["custom_id"] = b["custom_id"][:100]
        if b.get("disabled"):
            c["disabled"] = True
        row.append(c)
        if len(row) == 5:
            rows.append({"type": 1, "components": row})
            row = []
    if row:
        rows.append({"type": 1, "components": row})
    return rows[:5]


def send(settings: dict, channel: str, content: str, ping: bool = False, buttons=None, selects=None) -> dict:
    cid = settings["discord"]["channel_ids"][channel]
    body = {"content": ("@here " if ping else "") + content[:1950],
            "allowed_mentions": {"parse": ["everyone"] if ping else []},
            "components": components(buttons, selects)}
    if not ping:
        body["flags"] = 4096  # silent
    r = rest("POST", f"/channels/{cid}/messages", body)
    if r.status_code == 429:
        raise RateLimited(r.json().get("retry_after", 5))
    r.raise_for_status()
    return r.json()


class RateLimited(Exception):
    pass


def me() -> dict:
    r = rest("GET", "/users/@me")
    r.raise_for_status()
    return r.json()


def text_channels() -> list[dict]:
    out = []
    gs = rest("GET", "/users/@me/guilds")
    gs.raise_for_status()
    for g in gs.json():
        cs = rest("GET", f"/guilds/{g['id']}/channels")
        if cs.status_code != 200:
            continue
        for c in cs.json():
            if c.get("type") in (0, 5):  # text, announcement
                out.append({"id": c["id"], "name": c["name"], "guild": g["name"]})
    return out


def invite_url(application_id: str) -> str:
    # View Channels + Send Messages + Embed Links + Read Message History
    perms = 1024 + 2048 + 16384 + 65536
    return f"https://discord.com/oauth2/authorize?client_id={application_id}&scope=bot&permissions={perms}"


# ---------------- buttons for each kind of message ----------------
def job_buttons(j: Job, public_url: str = "", state: str = "") -> list[dict]:
    if state:
        btns = [{"label": state, "custom_id": f"jr:noop:{j.id}", "style": "success", "disabled": True}]
    else:
        btns = [{"label": "Save", "custom_id": f"jr:job:save:{j.id}", "style": "primary"},
                {"label": "Already applied", "custom_id": f"jr:job:applied:{j.id}", "style": "secondary"},
                {"label": "Dismiss", "custom_id": f"jr:job:dismiss:{j.id}", "style": "danger"}]
    if j.apply_url:
        btns.append({"label": "Posting", "url": j.apply_url})
    if public_url:
        btns.append({"label": "Open in Job Radar", "url": f"{public_url.rstrip('/')}/#job/{j.id}"})
    return btns


def top_picks_selects(jobs: list[Job]) -> list[dict]:
    if not jobs:
        return []
    opts = [{"label": f"[{(j.relevance or 0):.0f}] {j.title} — {j.company.name}", "value": j.id,
             "description": ", ".join((j.locations or [])[:1])} for j in jobs[:25]]
    return [{"custom_id": "jr:jobs:save", "placeholder": "Save jobs to my pipeline…", "options": opts},
            {"custom_id": "jr:jobs:dismiss", "placeholder": "Dismiss jobs…", "options": opts}]


def reminder_buttons(rm: Reminder, public_url: str = "") -> list[dict]:
    btns = []
    if rm.needs_confirm:
        btns.append({"label": "Close it…", "custom_id": f"jr:rem:confirm:{rm.id}", "style": "danger"})
    btns += [{"label": "Done", "custom_id": f"jr:rem:done:{rm.id}", "style": "success"},
             {"label": "Snooze 1 day", "custom_id": f"jr:rem:snooze:{rm.id}", "style": "secondary"}]
    if public_url and rm.application_id:
        btns.append({"label": "Open", "url": f"{public_url.rstrip('/')}/#app/{rm.application_id}"})
    return btns


# ---------------- receiving ----------------
def verify(public_key_hex: str, signature_hex: str, timestamp: str, body: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        if abs(time.time() - int(timestamp)) > 300:
            return False
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex)).verify(bytes.fromhex(signature_hex), timestamp.encode() + body)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _ephemeral(text: str, buttons=None) -> dict:
    d = {"content": text[:1950], "flags": EPHEMERAL}
    if buttons:
        d["components"] = components(buttons)
    return {"type": R_MESSAGE, "data": d}


def _update(content: str, buttons=None) -> dict:
    return {"type": R_UPDATE, "data": {"content": content[:1950], "components": components(buttons) if buttons else []}}


def _user_id(payload: dict) -> str | None:
    return ((payload.get("member") or {}).get("user") or payload.get("user") or {}).get("id")


def handle_interaction(s, settings: dict, payload: dict) -> dict:
    """Returns the interaction response body. Every action is logged."""
    from .settings_store import update_settings

    if payload.get("type") == PING:
        return {"type": R_PONG}
    if payload.get("type") != COMPONENT:
        return _ephemeral("Job Radar only handles its own buttons.")
    data = payload.get("data") or {}
    cid = data.get("custom_id", "")
    parts = cid.split(":")
    uid = _user_id(payload)
    dc = settings.get("discord", {})
    owner = str(dc.get("owner_user_id") or "")
    msg = (payload.get("message") or {}).get("content", "")
    public_url = settings.get("public_url", "")

    # one-time owner claim from the "Send test message" button in Settings
    if parts[:2] == ["jr", "claim"]:
        claim = dc.get("claim") or {}
        if owner:
            return _ephemeral("Owner is already set." + (" (That's you ✅)" if uid == owner else ""))
        if len(parts) == 3 and claim.get("nonce") == parts[2] and time.time() < claim.get("expires", 0) and uid:
            update_settings(s, {"discord": {"owner_user_id": uid, "claim": {}}})
            s.add(AuditLog(kind="discord_owner_claimed", detail={"user_id": uid}))
            return _update("✅ Owner set. Only you can use Job Radar buttons now.")
        return _ephemeral("This claim link expired. Send a new test message from Job Radar → Settings.")

    if not owner:
        return _ephemeral("Set the owner first: Job Radar → Settings → Discord → Send test message → I'm the owner.")
    if uid != owner:
        return _ephemeral("Only the owner of this Job Radar can use these buttons.")
    if parts[:2] == ["jr", "noop"]:
        return _ephemeral("Buttons work ✅" if parts[2:] == ["test"] else "Nothing to do.")

    s.add(AuditLog(kind="discord_action", detail={"custom_id": cid, "values": data.get("values")}))

    if parts[:2] == ["jr", "jobs"] and len(parts) == 3:  # select menus on the top-picks message
        ids = [int(v) for v in data.get("values", []) if str(v).isdigit()]
        done = []
        for jid in ids:
            j = s.get(Job, jid)
            if not j:
                continue
            if parts[2] == "save":
                _save(s, j)
            elif parts[2] == "dismiss":
                j.dismissed = True
            done.append(f"{j.title} — {j.company.name}")
        verb = "Saved to pipeline" if parts[2] == "save" else "Dismissed"
        return _ephemeral(f"{verb}: " + ("; ".join(done) or "nothing"))

    if parts[:2] == ["jr", "job"] and len(parts) == 4:
        j = s.get(Job, int(parts[3]))
        if not j:
            return _ephemeral("That job no longer exists.")
        if parts[2] == "save":
            _save(s, j)
            state = "Saved ✓"
        elif parts[2] == "applied":
            a = _save(s, j, "Applied")
            a.stage, a.applied_at = "Applied", a.applied_at or datetime.now(timezone.utc)
            s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Applied", "via": "discord"}))
            state = "Marked applied ✓"
        elif parts[2] == "dismiss":
            j.dismissed = True
            state = "Dismissed"
        else:
            return _ephemeral("Unknown action.")
        return _update(msg, job_buttons(j, public_url, state))

    if parts[:2] == ["jr", "rem"] and len(parts) == 4:
        rm = s.get(Reminder, int(parts[3]))
        if not rm:
            return _ephemeral("That reminder no longer exists.")
        act = parts[2]
        if act == "done":
            rm.done = True
            return _update(msg + "\n> ✅ Done", None)
        if act == "snooze":
            from . import reminders
            reminders.snooze(s, settings, rm.id)
            return _update(msg + "\n> 💤 Snoozed 1 day", None)
        if act == "confirm":  # step 1 of 2: ask
            a = s.get(Application, rm.application_id) if rm.application_id else None
            if not a:
                return _ephemeral("No application linked to this reminder.")
            outcome = "Position closed" if rm.kind == "closed_check" else "No response"
            return _ephemeral(f"Move **{a.job.title} — {a.job.company.name}** to Closed ({outcome})?",
                              [{"label": "Yes, close it", "custom_id": f"jr:rem:confirm2:{rm.id}", "style": "danger"},
                               {"label": "Keep it open", "custom_id": "jr:noop:keep", "style": "secondary"}])
        if act == "confirm2":  # step 2: owner confirmed
            a = s.get(Application, rm.application_id)
            a.stage, a.outcome = "Closed", ("Position closed" if rm.kind == "closed_check" else "No response")
            s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Closed", "outcome": a.outcome, "confirmed": True, "via": "discord"}))
            if rm.kind == "closed_check":
                a.job.status = "closed"
            rm.done = True
            return _update(f"Closed ✅ {a.job.title} — {a.job.company.name} ({a.outcome})", None)
    return _ephemeral("Unknown button.")


def _save(s, j: Job, stage: str = "Saved") -> Application:
    from sqlalchemy import select
    a = s.execute(select(Application).where(Application.job_id == j.id)).scalar_one_or_none()
    if not a:
        a = Application(job_id=j.id, stage=stage)
        s.add(a)
        s.flush()
        s.add(ApplicationEvent(application_id=a.id, kind="created", detail={"stage": stage, "via": "discord"}))
    return a


def new_claim_nonce() -> dict:
    return {"nonce": pysecrets.token_urlsafe(12), "expires": time.time() + 600}
