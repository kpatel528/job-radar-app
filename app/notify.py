"""Discord delivery. Queue -> deliver (respecting quiet hours). Never posts the same dedup_key twice.
Uses the bot (with buttons) when a bot token + channel ID are set, else the channel webhook (text only)."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import secrets
from .config import TZ
from .models import Notification


def _parse(hm: str) -> time:
    h, m = hm.split(":")
    return time(int(h), int(m))


def quiet_until(settings: dict, now: datetime | None = None) -> datetime | None:
    now = (now or datetime.now(timezone.utc)).astimezone(TZ)
    start, end = _parse(settings["quiet_hours"]["start"]), _parse(settings["quiet_hours"]["end"])
    t = now.time()
    in_quiet = (t >= start or t < end) if start > end else (start <= t < end)
    if not in_quiet:
        return None
    day = now.date() if t < end else now.date() + timedelta(days=1)
    return datetime.combine(day, end, tzinfo=TZ).astimezone(timezone.utc)


def queue(s, settings, channel: str, dedup_key: str, content: str, ping: bool = False, ignore_quiet: bool = False,
          buttons: list | None = None, selects: list | None = None) -> bool:
    deliver_after = None if (ignore_quiet or not ping) else quiet_until(settings)
    payload = {"content": content[:1950], "ping": ping}
    if buttons:
        payload["buttons"] = buttons
    if selects:
        payload["selects"] = selects
    n = Notification(channel=channel, dedup_key=dedup_key, payload=payload, deliver_after=deliver_after)
    try:
        with s.begin_nested():
            s.add(n)
            s.flush()
        return True
    except IntegrityError:
        return False


def deliver_due(s) -> dict:
    from . import discord_bot
    from .settings_store import get_settings

    settings = get_settings(s)
    now = datetime.now(timezone.utc)
    rows = s.execute(select(Notification).where(Notification.sent_at.is_(None)).order_by(Notification.id)).scalars().all()
    sent = skipped = 0
    for n in rows:
        if n.deliver_after and n.deliver_after.replace(tzinfo=n.deliver_after.tzinfo or timezone.utc) > now:
            continue
        p = n.payload
        try:
            if discord_bot.configured(settings, n.channel):
                discord_bot.send(settings, n.channel, p["content"], p.get("ping", False), p.get("buttons"), p.get("selects"))
            else:
                url = secrets.get(f"discord_webhook_{n.channel}") or secrets.get("discord_webhook")
                if not url:
                    skipped += 1
                    continue
                body = {"content": ("@here " if p.get("ping") else "") + p["content"],
                        "allowed_mentions": {"parse": ["everyone"] if p.get("ping") else []}}
                if not p.get("ping"):
                    body["flags"] = 4096  # SUPPRESS_NOTIFICATIONS (silent message)
                r = httpx.post(url, json=body, timeout=20)
                if r.status_code == 429:
                    break
                r.raise_for_status()
            n.sent_at = now
            n.error = None
            sent += 1
        except discord_bot.RateLimited:
            break
        except Exception as e:  # noqa: BLE001
            n.error = str(e)[:300]
    return {"sent": sent, "no_destination": skipped}
