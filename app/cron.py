"""Cloud scheduling. Vercel Cron (Hobby plan: each cron runs once a day, ±59 min) calls /api/cron/tick at many
hours of the day; each tick works out what is due, so a late or doubled call is harmless."""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from . import db, notify, tenancy
from .config import TZ
from .models import Run, Setting
from .settings_store import get_settings, lock_user

MARKS = "cron_marks"
CUT = timedelta(minutes=10)  # a search still "running" after this was stopped: a request on the site may take 5 minutes


def _marks(s, *, read_only=False) -> tuple[Setting, dict]:
    if not read_only:
        lock_user(s, 2)
    row = s.get(Setting, (tenancy.current(), MARKS), populate_existing=not read_only)
    if not row:
        row = Setting(user_id=tenancy.current(), key=MARKS, value={})
        if not read_only:
            s.add(row)
    return row, dict(row.value or {})


def _u(d):
    return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)


def _searches(s) -> list[Run]:
    return list(s.execute(select(Run).where(Run.kind.not_in(["sheets", "quick-add"])).order_by(Run.id.desc()).limit(256)).scalars())


def due_run_slot(s, settings, now: datetime) -> str | None:
    """A main-run slot that passed in the last 5 hours with no run started since it. A run that was cut off doesn't count, so it
    is done again."""
    local = now.astimezone(TZ)
    runs = _searches(s)
    for r in runs:
        if r.status == "running" and now - _u(r.started_at) > CUT:
            r.status, r.finished_at, r.stats = "failed", now, {**(r.stats or {}), "cut_off": True}
    starts = [_u(r.started_at) for r in runs if r.status != "failed" and not (r.stats or {}).get("cut_off")]
    for hm in settings["schedule"]["main_runs"]:
        h, m = map(int, hm.split(":"))
        slot = local.replace(hour=h, minute=m, second=0, microsecond=0)
        if slot <= local < slot + timedelta(hours=5):
            if not any(st >= slot.astimezone(timezone.utc) - timedelta(minutes=5) for st in starts):
                return hm
    return None


def search_seconds(s) -> float:
    """How long to allow for this account's next search: its slowest of the last few, and a bit more."""
    took = [(_u(r.finished_at) - _u(r.started_at)).total_seconds() for r in _searches(s) if r.status in ("success", "partial") and r.finished_at]
    return min(max([120, *took[:6]]) * 1.2, 270)  # the first account has 280, so it is never put off


def sheets_due(now: datetime | None = None, force: bool = False) -> dict | None:
    """Sync the job sheets if one of today's times passed in the last 5 hours and wasn't done yet. The slot is marked before
    the work starts, so the extension and the hourly timer never both do it; a failed sync is tried again."""
    from .pipeline import sync_sheets

    now = now or datetime.now(timezone.utc)
    local = now.astimezone(TZ)
    with db.session_scope() as s:
        settings = get_settings(s)
        if not settings.get("public_sheet", True):
            return None
        due = None
        for hm in settings["sheet_sync"]["times"]:
            h, m = map(int, hm.split(":"))
            slot = local.replace(hour=h, minute=m, second=0, microsecond=0)
            if slot <= local < slot + timedelta(hours=5):
                due = f"{local:%Y-%m-%d} {hm}"
        row, marks = _marks(s)
        if not force and (due is None or marks.get("sheets") == due):
            return None
        claim = {"slot": due, "at": now.timestamp()}
        running = marks.get("sheet_claim") or {}
        if running.get("at", 0) > now.timestamp() - CUT.total_seconds():
            return None
        row.value = {**marks, "sheet_claim": claim}
    success = False
    try:
        out = sync_sheets(now)
        success = out.get("status") == "ok" and not out.get("errors")
    finally:
        with db.session_scope() as s:
            row, marks = _marks(s)
            if marks.get("sheet_claim") == claim:
                marks.pop("sheet_claim")
                if success and due:
                    marks["sheets"] = due
                row.value = marks
    return out


def emails_due(now: datetime | None = None, force: bool = False) -> dict | None:
    """Read the new job emails if one of today's times passed in the last 5 hours and wasn't done yet. Marked before the work
    starts, like the sheets. A refused sign-in waits for the next day (or the button); any other failure is tried again."""
    from . import mail
    from .models import JobEmail

    if not mail.configured():
        return None
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(TZ)
    with db.session_scope() as s:
        conf = get_settings(s)["email_sync"]
        due = None
        for hm in conf["times"]:
            h, m = map(int, hm.split(":"))
            slot = local.replace(hour=h, minute=m, second=0, microsecond=0)
            if slot <= local < slot + timedelta(hours=5):
                due = f"{local:%Y-%m-%d} {hm}"
        row, marks = _marks(s)
        if not force and (due is None or marks.get("emails") == due):
            return None
        before = marks.get("emails")
        if due:
            row.value = {**marks, "emails": due}
        known = set(s.execute(select(JobEmail.message_id)).scalars())
        last = marks.get("emails_ok")
        if last:  # two days again, for mail that arrived late
            since = datetime.fromisoformat(last).astimezone(TZ).date() - timedelta(days=2)
        else:
            since = date.fromisoformat(conf["since"]) if conf.get("since") else local.date() - timedelta(days=7)
    try:
        messages = mail.fetch(since, known)
        with db.session_scope() as s:
            out = {"status": "ok", **mail.ingest(s, messages)}
            row, marks = _marks(s)
            full = len(messages) >= mail.MAX_PER_SYNC  # more is waiting: start from the same day next time
            row.value = {**marks, "emails_ok": last if full else now.isoformat(), "emails_error": None}
    except mail.MailError as e:
        out = {"status": "error", "message": str(e)}
        with db.session_scope() as s:
            row, marks = _marks(s)
            row.value = {**marks, "emails_error": str(e), "emails": marks.get("emails") if e.login else before}
    return out


def tick(now: datetime | None = None, run_searches: bool = True) -> dict:
    """One tick for every active account (the owner first). One account's failure never stops the others.
    Whatever is left of the 300 seconds a request may take goes to making resumes in advance."""
    from . import advance
    from .models import User

    stop_at = time.monotonic() + 280

    with db.session_scope() as s:
        uids = [tenancy.OWNER] + [u for u in s.execute(select(User.id).where(User.id != tenancy.OWNER,
                                                                         User.disabled.is_(False)).order_by(User.id)).scalars()]
        from . import security
        security.prune(s)
    out: dict = {}
    for uid in uids:
        if uid != tenancy.OWNER and stop_at - time.monotonic() < 45:  # it would be cut off halfway: the next hour does it
            out[str(uid)] = {"waiting": True}
            continue
        with tenancy.acting_as(uid):
            try:
                out[str(uid)] = _tick_one(now, run_searches, stop_at)
            except Exception as e:  # noqa: BLE001
                out[str(uid)] = {"error": str(e)[:200]}
    from . import shared
    try:
        shared.close_months(now)  # last month's bills, for people who use the owner's keys
    except Exception as e:  # noqa: BLE001
        out[str(tenancy.OWNER)]["bills"] = {"error": type(e).__name__}
    for uid in uids if run_searches else []:
        with tenancy.acting_as(uid):
            try:
                made = advance.build(stop_at, now)
            except Exception as e:  # noqa: BLE001
                made = {"error": type(e).__name__}
            if made:
                out[str(uid)]["resumes"] = made
    return out if len(uids) > 1 else out[str(tenancy.OWNER)]


def _tick_one(now: datetime | None = None, run_searches: bool = True, stop_at: float | None = None) -> dict:
    from . import assist, liveness, reminders
    from .pipeline import run_pipeline

    now = now or datetime.now(timezone.utc)
    local = now.astimezone(TZ)
    out: dict = {"at": local.isoformat()}
    with db.session_scope() as s:
        settings = get_settings(s)
        slot = due_run_slot(s, settings, now) if run_searches else None
        if slot and stop_at and stop_at - time.monotonic() < search_seconds(s):
            slot, out["search"] = None, "waiting"  # another account's search took the time: the next hour does it
    if slot:
        out["search"] = run_pipeline("scheduled").get("status")
        out["slot"] = slot
    if run_searches:
        sheets = sheets_due(now)
        if sheets:
            out["sheets"] = {"status": sheets.get("status"), "new": sheets.get("new")}
        emails = emails_due(now)
        if emails:
            out["emails"] = {"status": emails["status"], "new": emails.get("new")}
        from . import network
        try:
            people = network.morning(now)
        except Exception as e:  # noqa: BLE001 - never stops the reminders below
            people = {"error": type(e).__name__}
        if people:
            out["network"] = people
        from . import events, outbox
        try:
            seen = events.daily(now)
        except Exception as e:  # noqa: BLE001
            seen = {"error": type(e).__name__}
        if seen:
            out["events"] = seen
        try:
            replies = outbox.replies_due(now)
        except Exception as e:  # noqa: BLE001
            replies = {"error": type(e).__name__}
        if replies:
            out["replies"] = {k: v for k, v in replies.items() if k != "login"}
    with db.session_scope() as s:
        settings = get_settings(s)
        row, marks = _marks(s)
        today = local.date().isoformat()
        if local.hour >= 9 and marks.get("liveness") != today:
            out["liveness"] = liveness.run_checks(s, settings)
            marks["liveness"] = today
        dg = settings["digest"]
        week = f"{local:%G-W%V}"
        if local.strftime("%a").lower()[:3] == dg["day"] and local.hour >= int(dg["time"][:2]) and marks.get("digest") != week:
            try:
                assist.weekly_digest(s, settings)
            except Exception as e:  # noqa: BLE001
                out["digest_error"] = str(e)[:200]
            marks["digest"] = week
        month = f"{local:%Y-%m}"
        if settings["export"].get("monthly_reminder") and local.day == 1 and local.hour >= 10 and marks.get("export") != month:
            notify.queue(s, settings, "reminders", f"export:{month}",
                         "🗄️ Monthly reminder: Settings → Export everything (there are no automatic backups).")
            marks["export"] = month
        out["reminders_new"] = reminders.generate(s, settings)
        out["reminders_sent"] = reminders.deliver(s, settings)
        marks["last_tick"] = now.isoformat()
        row.value = marks
    with db.session_scope() as s:
        out["delivered"] = notify.deliver_due(s)
    return out


def last_tick(s) -> str | None:
    row = s.get(Setting, (tenancy.current(), MARKS))
    return (row.value or {}).get("last_tick") if row else None
