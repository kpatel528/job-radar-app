"""Reminder engine: derives reminders from applications, interviews and assessments; delivers due ones to Discord."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import notify
from .config import TZ
from .models import Application, Assessment, Interview, Reminder

ACTIVE_PRE_APPLY = ("Saved", "Preparing", "Ready to apply")
OPEN_STAGES = ("Applied", "Assessment", "Interviewing")


def _u(d):
    return None if d is None else (d if d.tzinfo else d.replace(tzinfo=timezone.utc))


def _add(s, key, app_id, kind, due, msg, ping=False, ignore_quiet=False, needs_confirm=False):
    have = s.info.get("reminder_keys")  # filled by generate(), so a long list of applications isn't one query each
    if key in have if have is not None else s.execute(select(Reminder.id).where(Reminder.dedup_key == key)).first():
        return
    try:
        with s.begin_nested():
            s.add(Reminder(dedup_key=key, application_id=app_id, kind=kind, due_at=due, message=msg, ping=ping,
                           ignore_quiet=ignore_quiet, needs_confirm=needs_confirm))
            s.flush()
    except IntegrityError:
        pass
    if have is not None:
        have.add(key)


def _deadline_dt(d: str | None):
    if not d:
        return None
    try:
        day = datetime.fromisoformat(str(d)[:10]).date()
    except ValueError:
        return None
    return datetime.combine(day, time(23, 59), tzinfo=TZ).astimezone(timezone.utc)


def generate(s, settings, now: datetime | None = None) -> int:
    s.info["reminder_keys"] = set(s.execute(select(Reminder.dedup_key)).scalars())
    try:
        return _generate(s, settings, now)
    finally:
        s.info.pop("reminder_keys", None)


def _generate(s, settings, now: datetime | None) -> int:
    now = now or datetime.now(timezone.utc)
    r = settings["reminders"]
    before = s.execute(select(Reminder.id)).all()
    apps = {a.id: a for a in s.execute(select(Application).where(Application.archived.is_(False))).scalars()}
    for a in apps.values():
        j = a.job
        label = f"{j.title} — {j.company.name}"
        link = f"\n<{j.apply_url}>" if j.apply_url else ""
        dl = _deadline_dt(a.deadline or j.deadline)
        if dl and a.stage in ACTIVE_PRE_APPLY:
            for d in r["deadline_days_before"]:
                due = dl - timedelta(days=d)
                if due > now - timedelta(hours=12):
                    _add(s, f"deadline:{a.id}:{d}", a.id, "deadline", max(due, now),
                         f"📅 Deadline in {d} day{'s' if d != 1 else ''}: **{label}** ({dl.astimezone(TZ):%b %d}){link}",
                         ping=(dl - max(due, now)) < timedelta(hours=24))
        if a.stage == "Preparing":
            moved = _u(a.updated_at)
            due = _u(moved) + timedelta(days=r["stalled_preparing_days"])
            _add(s, f"stalled:{a.id}:{_u(moved):%Y%m%d}", a.id, "stalled", due, f"⏳ **{label}** has been in Preparing for {r['stalled_preparing_days']}+ days.{link}")
        if a.applied_at and a.stage in OPEN_STAGES:
            ap = _u(a.applied_at)
            contact = bool(a.contact_enc)
            if contact:
                _add(s, f"followup:{a.id}", a.id, "follow_up", ap + timedelta(days=r["follow_up_days_after_applied"]),
                     f"✉️ Follow up with your contact about **{label}** (applied {ap.astimezone(TZ):%b %d}).{link}")
            if a.stage == "Applied" and not a.first_response_at:
                _add(s, f"noresponse:{a.id}", a.id, "no_response", ap + timedelta(days=r["no_response_days"]),
                     f"🤷 No response for {r['no_response_days']} days: **{label}**. Close it as 'No response'? (confirm in the app)",
                     needs_confirm=True)
    for i in s.execute(select(Interview)).scalars():
        a = apps.get(i.application_id)
        if not a:  # archived
            continue
        label = f"{a.job.title} — {a.job.company.name}"
        at = _u(i.at)
        for h in r["interview_hours_before"]:
            due = at - timedelta(hours=h)
            if at > now:
                _add(s, f"interview:{i.id}:{at:%Y%m%d%H%M}:{h}", a.id, "interview", max(due, now),
                     f"🎤 Interview ({i.round}{', ' + i.kind if i.kind else ''}) in {h}h: **{label}** at {at.astimezone(TZ):%a %b %d %H:%M}",
                     ping=True, ignore_quiet=True)
        prep = at - timedelta(days=r["interview_prep_days_before"])
        if at > now:
            _add(s, f"prep:{i.id}:{at:%Y%m%d}", a.id, "prep", max(prep, now),
                 f"📚 Start preparing for the {i.round} interview with {a.job.company.name} on {at.astimezone(TZ):%b %d}. Open Prep in Job Radar.")
            evening = datetime.combine(at.astimezone(TZ).date(), time(r["thank_you_hour"], 0), tzinfo=TZ).astimezone(timezone.utc)
            _add(s, f"thanks:{i.id}:{at:%Y%m%d}", a.id, "thank_you", max(evening, at + timedelta(hours=1)),
                 f"🙏 Send a thank-you note after today's interview with {a.job.company.name}.")
    for t in s.execute(select(Assessment).where(Assessment.done.is_(False), Assessment.due_at.is_not(None))).scalars():
        a = apps.get(t.application_id)
        if not a:
            continue
        due_at = _u(t.due_at)
        for d in r["assessment_days_before"]:
            due = due_at - timedelta(days=d)
            if due_at > now:
                _add(s, f"assess:{t.id}:{due_at:%Y%m%d}:{d}", a.id, "assessment", max(due, now),
                     f"🧪 {t.kind} for **{a.job.title} — {a.job.company.name}** due {'today' if d == 0 else f'in {d} days'} ({due_at.astimezone(TZ):%b %d %H:%M})",
                     ping=(due_at - max(due, now)) < timedelta(hours=24))
    from . import events, outbox
    outbox.remind(s, now)
    events.remind(s, now)
    s.flush()
    return len(s.execute(select(Reminder.id)).all()) - len(before)


def deliver(s, settings, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    n = 0
    for rm in s.execute(select(Reminder).where(Reminder.sent_at.is_(None), Reminder.done.is_(False))).scalars():
        due = _u(rm.snoozed_until) or _u(rm.due_at)
        if due > now:
            continue
        key = f"rem:{rm.id}:{(_u(rm.snoozed_until) or _u(rm.due_at)):%Y%m%d%H%M}"
        from .discord_bot import reminder_buttons
        notify.queue(s, settings, "reminders", key, rm.message, ping=rm.ping, ignore_quiet=rm.ignore_quiet,
                     buttons=reminder_buttons(rm, settings.get("public_url", "")))
        rm.sent_at = now
        n += 1
    return n


def snooze(s, settings, rid: int, hours: float | None = None):
    rm = s.get(Reminder, rid)
    rm.snoozed_until = datetime.now(timezone.utc) + timedelta(hours=hours or settings["reminders"]["snooze_hours"])
    rm.sent_at = None


def due_list(s, now: datetime | None = None, horizon_days: int = 7) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    out = []
    for rm in s.execute(select(Reminder).where(Reminder.done.is_(False)).order_by(Reminder.due_at)).scalars():
        due = _u(rm.snoozed_until) or _u(rm.due_at)
        if due <= now + timedelta(days=horizon_days):
            out.append({"id": rm.id, "kind": rm.kind, "due_at": due.isoformat(), "message": rm.message, "overdue": due <= now,
                        "needs_confirm": rm.needs_confirm, "application_id": rm.application_id, "sent": bool(rm.sent_at)})
    return out
