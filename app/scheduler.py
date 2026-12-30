"""APScheduler inside the backend: 11:00 and 18:00 main runs, daily international pass, notification delivery,
missed-run detection (never auto-runs a missed slot; it raises a prompt instead)."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select

from . import notify
from .config import TZ
from .db import session_scope
from .models import Run
from .pipeline import run_pipeline
from .settings_store import get_settings

sched: BackgroundScheduler | None = None


def _scheduled_run():
    with session_scope() as s:
        settings = get_settings(s)
        last = s.execute(select(Run).where(Run.kind == "manual", Run.status != "running").order_by(Run.id.desc())).scalars().first()
    skip = settings["schedule"]["skip_if_manual_within_min"]
    if last and last.finished_at:
        fin = last.finished_at if last.finished_at.tzinfo else last.finished_at.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - fin < timedelta(minutes=skip):
            return
    run_pipeline("scheduled")


def _sheets():
    from . import cron
    cron.sheets_due()


def _emails():
    from . import cron
    cron.emails_due()


def _deliver():
    with session_scope() as s:
        notify.deliver_due(s)


def _reminders():
    from . import reminders
    with session_scope() as s:
        st = get_settings(s)
        reminders.generate(s, st)
        reminders.deliver(s, st)


def _liveness():
    from . import liveness
    with session_scope() as s:
        liveness.run_checks(s, get_settings(s))
    _reminders()


def _digest():
    from . import assist
    with session_scope() as s:
        assist.weekly_digest(s, get_settings(s))


def _export_reminder():
    with session_scope() as s:
        st = get_settings(s)
        if st["export"].get("monthly_reminder"):
            notify.queue(s, st, "reminders", f"export:{datetime.now(TZ):%Y-%m}",
                         "🗄️ Monthly reminder: Settings → Export everything (there are no automatic backups).")


def missed_slots(now: datetime | None = None) -> list[str]:
    """Scheduled slots today (Toronto) that passed with no successful run started after them."""
    now = (now or datetime.now(timezone.utc)).astimezone(TZ)
    with session_scope() as s:
        settings = get_settings(s)
        runs = s.execute(select(Run).where(Run.status.in_(["success", "partial"]), Run.kind.not_in(["sheets", "quick-add"]))).scalars().all()
    starts = [(r.started_at if r.started_at.tzinfo else r.started_at.replace(tzinfo=timezone.utc)) for r in runs]
    missed = []
    for hm in settings["schedule"]["main_runs"]:
        h, m = map(int, hm.split(":"))
        slot = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if slot <= now - timedelta(minutes=20) and not any(st >= slot.astimezone(timezone.utc) - timedelta(minutes=5) for st in starts):
            missed.append(hm)
    return missed


def _awake(seconds: float = 20) -> bool:
    """Really in use? A sleeping Mac wakes for a few seconds many times a night, too short to make anything. The program's own
    clock stands still while the Mac sleeps and the real one doesn't, so a gap between them means it went back to sleep."""
    began = time.time()
    time.sleep(seconds)
    return time.time() - began < seconds + 10


def _write():
    from . import chatgpt
    while not _awake():
        pass
    chatgpt.hourly()


def _look_again(s, every: float = 30) -> None:
    """The scheduler waits by a clock that stands still while a Mac sleeps, so after a night it would go on waiting for the
    minutes that were left. Looking at the real time twice a minute starts what is due soon after waking."""
    while s.running:
        s.wakeup()
        time.sleep(every)


def start_writer():
    """`./run.sh --live`: only the resumes made in advance, a few minutes after the site's own hourly check (when the database is
    awake anyway). The site does everything else, so nothing runs twice. A Mac that slept through it catches up when it wakes."""
    global sched
    if not sched:
        sched = BackgroundScheduler(timezone=str(TZ))
        sched.add_job(_write, "cron", minute=12, id="writer", misfire_grace_time=3600, coalesce=True, max_instances=1,
                      next_run_time=datetime.now(TZ) + timedelta(seconds=30))  # once now, for what waited while this was off
        sched.start()
        threading.Thread(target=_look_again, args=(sched,), daemon=True, name="writer-clock").start()
    return sched


def start():
    global sched
    if sched:
        return sched
    with session_scope() as s:
        settings = get_settings(s)
    sched = BackgroundScheduler(timezone=str(TZ))
    for hm in settings["schedule"]["main_runs"]:
        h, m = map(int, hm.split(":"))
        sched.add_job(_scheduled_run, "cron", hour=h, minute=m, id=f"main-{hm}", misfire_grace_time=900, coalesce=True)
    for hm in settings["sheet_sync"]["times"]:
        h, m = map(int, hm.split(":"))
        sched.add_job(_sheets, "cron", hour=h, minute=m, id=f"sheets-{hm}", misfire_grace_time=3600, coalesce=True)
    for hm in settings["email_sync"]["times"]:
        h, m = map(int, hm.split(":"))
        sched.add_job(_emails, "cron", hour=h, minute=m, id=f"emails-{hm}", misfire_grace_time=3600 * 5, coalesce=True)
    sched.add_job(_deliver, "interval", minutes=1, id="deliver")
    sched.add_job(_reminders, "interval", minutes=10, id="reminders", next_run_time=datetime.now(TZ) + timedelta(seconds=30))
    sched.add_job(_liveness, "cron", hour=9, minute=15, id="liveness", misfire_grace_time=3600 * 6, coalesce=True)
    dg = settings["digest"]
    sched.add_job(_digest, "cron", day_of_week=dg["day"], hour=int(dg["time"][:2]), minute=int(dg["time"][3:]), id="digest",
                  misfire_grace_time=3600 * 12, coalesce=True)
    sched.add_job(_export_reminder, "cron", day=1, hour=10, id="export-reminder", misfire_grace_time=3600 * 24, coalesce=True)
    sched.start()
    try:
        from . import discord_gateway
        discord_gateway.start(settings)
    except Exception:  # noqa: BLE001, S110 - Discord is optional; the app runs without it
        pass
    missed = missed_slots()
    if missed:
        with session_scope() as s:
            notify.queue(s, get_settings(s), "system", f"missed:{datetime.now(TZ):%Y-%m-%d}:{','.join(missed)}",
                         f"⏰ Missed the {', '.join(missed)} search. Open Job Radar and click **Run now**.", ping=True)
    return sched
