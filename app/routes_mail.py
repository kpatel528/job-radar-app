"""The Emails page: job emails sorted by app/mail.py, and what the owner decides about them."""
from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from . import cron, db, mail, memo
from .config import TZ, load_profile
from .models import Application, ApplicationEvent, Assessment, Company, Job, JobEmail, Run
from .pipeline import apply_score, upsert
from .settings_store import get_settings
from .sources.base import RawJob

router = APIRouter()


def _get(s, eid: int) -> JobEmail:
    e = s.execute(select(JobEmail).where(JobEmail.id == eid)).scalar_one_or_none()
    if not e:
        raise HTTPException(404)
    return e


@router.get("/api/emails")
def list_emails():
    with db.session_scope() as s:
        memo.warm(s, settings=("app", cron.MARKS), keys=True)
        connected = mail.configured()
        rows = s.execute(select(JobEmail).order_by(JobEmail.done, JobEmail.at.desc()).limit(500)).scalars().all()
        apps = {a.id: a for a in s.execute(select(Application.id, Application.stage, Application.outcome).where(Application.id.in_([e.application_id for e in rows if e.application_id])))}
        ids = {i for e in rows for i in [*(e.likely or []), e.job_id] if i}
        jobs = {i: {"id": i, "title": title, "company": company} for i, title, company in s.execute(select(Job.id, Job.title, Company.name).join(Company, Company.id == Job.company_id).where(Job.id.in_(ids)))}
        today = datetime.now(TZ).date()
        out = []
        for e in rows:
            a = apps.get(e.application_id)
            likely = list(dict.fromkeys([i for i in [e.job_id, *(e.likely or [])] if i in jobs]))
            out.append({"id": e.id, "at": mail._utc(e.at).isoformat(), "sender": e.sender, "sender_name": e.sender_name, "subject": e.subject, "category": e.category,
                        "confirms": e.confirms, "company": e.company, "title": e.title, "why": e.why, "due": e.due, "days_left": (date.fromisoformat(e.due) - today).days if e.due else None,
                        "job_id": e.job_id, "application_id": a.id if a else None, "stage": a.stage if a else None, "outcome": a.outcome if a else None, "done": e.done,
                        "likely": [jobs[i] for i in likely], "link": f"https://mail.google.com/mail/#all/{e.message_id}"})
        _, marks = cron._marks(s, read_only=True)
        first = get_settings(s)["email_sync"]["times"][:1] or ["07:00"]
        hour = int(first[0][:2])
        return {"emails": out, "connected": connected, "last_ok": marks.get("emails_ok"), "error": marks.get("emails_error") if connected else None,
                "window": f"{hour}:00 and {hour + 1}:00"}


@router.post("/api/emails/sync")
def sync_now():
    r = cron.emails_due(force=True)
    if r is None:
        raise HTTPException(400, "Connect Gmail first: Settings → API keys → Email.")
    if r["status"] != "ok":
        raise HTTPException(502, r["message"])
    return r


@router.post("/api/emails/{eid}/done")
def mark_done(eid: int):
    with db.session_scope() as s:
        e = _get(s, eid)
        e.done = True
        t = s.get(Assessment, e.assessment_id) if e.assessment_id else None
        if t:
            t.done = True
        return {"ok": True}


@router.post("/api/emails/{eid}/reject")
def reject(eid: int):
    """The owner confirms a rejection: only now is the application closed."""
    with db.session_scope() as s:
        e = _get(s, eid)
        a = s.get(Application, e.application_id) if e.application_id else None
        if e.category != "rejection" or not a:
            raise HTTPException(400, "Link this email to a job first")
        a.stage, a.outcome, a.updated_at = "Closed", "Rejected", datetime.now(timezone.utc)
        s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Closed", "outcome": "Rejected", "confirmed": True, "by": "email"}))
        e.done = True
        return {"ok": True}


class LinkIn(BaseModel):
    job_id: int | None = None
    company: str | None = None
    title: str | None = None


@router.post("/api/emails/{eid}/link")
def link(eid: int, body: LinkIn):
    now = datetime.now(timezone.utc)
    with db.session_scope() as s:
        e = _get(s, eid)
        if body.job_id:
            job = s.get(Job, body.job_id)
            if not job:
                raise HTTPException(404)
        else:
            company, title = (body.company or "").strip()[:120], (body.title or "").strip()[:200]
            if not company or not title:
                raise HTTPException(400, "Fill in the company and the job title")
            run = Run(kind="quick-add", started_at=now, status="success", finished_at=now)
            s.add(run)
            s.flush()
            job, _ = upsert(s, RawJob(source_key="quick-add", source_job_id=f"email:{e.message_id}", company=company, title=title, url=None, locations=[],
                                      description=None, employment_type=None, deadline=None, posted_at=e.at), run, False, None, now)
            apply_score(job, load_profile(), get_settings(s))
            s.flush()
        if e.assessment_id:  # it was filed under the wrong job
            t = s.get(Assessment, e.assessment_id)
            if t:
                s.delete(t)
            e.assessment_id = None
        old = s.get(Application, e.application_id) if e.application_id and e.job_id != job.id else None
        others = s.execute(select(JobEmail.id).where(JobEmail.application_id == e.application_id, JobEmail.id != e.id)).first() if old else None
        if old and not others:  # an application that exists only because of this email goes away with the wrong match
            made = s.execute(select(ApplicationEvent).where(ApplicationEvent.application_id == old.id, ApplicationEvent.kind == "created")).scalars().first()
            old.archived = old.archived or bool(made and (made.detail or {}).get("by") == "email")
        e.job_id, e.application_id, e.company, e.title = job.id, None, job.company.name, job.title
        mail.apply(s, e)
        return {"ok": True, "job_id": job.id, "application_id": e.application_id}
