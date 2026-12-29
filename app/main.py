"""FastAPI app: JSON API + static single-page UI. Mac: 127.0.0.1 only (run.sh). Cloud: Vercel (api/index.py), password login."""
from __future__ import annotations

import contextvars
import csv
import hashlib
import io
import json
import mimetypes
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import and_, false, func, or_, select
from sqlalchemy.orm import defer, joinedload, object_session
from starlette.concurrency import run_in_threadpool

from . import (
    advance,
    analytics,
    assist,
    autopilot,
    bakeoff,
    budget,
    chatgpt,
    cron,
    db,
    documents,
    liveness,
    mail,
    memo,
    notify,
    observability,
    ops,
    papers,
    reminders,
    routes_bills,
    routes_extra,
    routes_mail,
    routes_network,
    routes_studio,
    runtime,
    scheduler,
    secrets,
    security,
    tailor,
    tasks,
    tenancy,
    writer,
)
from . import bank as B
from .config import TZ, WEB_DIR, load_profile
from .models import (
    AIOutput,
    Application,
    ApplicationEvent,
    Assessment,
    AuditLog,
    BankCandidate,
    Company,
    Document,
    Interview,
    Job,
    JobEmail,
    JobSource,
    Reminder,
    Run,
    Source,
    SourceRun,
)
from .pipeline import apply_score, run_pipeline, upsert
from .settings_store import get_settings, update_settings
from .sources.base import RawJob

STAGES = ["Saved", "Preparing", "Ready to apply", "Applied", "Assessment", "Interviewing", "Offer", "Closed"]
OUTCOMES = ["Rejected", "Withdrawn", "Position closed", "No response", "Offer declined"]

app = FastAPI(title="Job Radar", docs_url=None, redoc_url=None, openapi_url=None)
app.add_exception_handler(RequestValidationError, security.validation_error)
app.include_router(routes_extra.router)
app.include_router(routes_studio.router)
app.include_router(autopilot.router)
app.include_router(papers.router)
app.include_router(advance.router)
app.include_router(observability.router)
app.include_router(routes_mail.router)
app.include_router(routes_network.router)
app.include_router(routes_bills.router)
app.include_router(chatgpt.router)


@app.on_event("startup")
def _startup():
    db.init()
    if runtime.mac_writer():
        scheduler.start_writer()
    elif not runtime.CLOUD:
        scheduler.start()


@app.middleware("http")
async def guard(request: Request, call_next):
    """1) Login (cloud, or when JR_PASSWORD is set). 2) CSRF: state-changing API calls must carry X-JR: 1,
    which other websites can't add to a request to this app without a CORS preflight (never allowed)."""
    path = request.url.path
    if runtime.mac_writer() and request.url.hostname not in ("127.0.0.1", "localhost"):  # live data without a login: only this Mac may ask, never a site that points its name here
        return JSONResponse({"detail": "Open Job Radar at http://127.0.0.1:8765"}, status_code=403)
    if routes_extra.is_open(path):
        return await call_next(request)
    uid = tenancy.OWNER  # the Mac app (no login) is the owner
    if path.startswith(autopilot.PREFIX):  # the browser extension: its own key, and only for these addresses
        uid = await run_in_threadpool(autopilot.token_user, request.headers.get("authorization"))
        if uid is None:
            return JSONResponse({"detail": "The extension isn't connected. Make a new key in Job Radar → Settings → Extension."}, status_code=401)
    elif runtime.login_required():
        uid = await run_in_threadpool(routes_extra.session_user, routes_extra.session_cookie(request))
        if uid is None:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "login required"}, status_code=401)
            return RedirectResponse("/login?next=/widget" if path == "/widget" else "/login", status_code=303)
    if path.startswith("/api/") and request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-jr") != "1":
        return JSONResponse({"detail": "missing X-JR header"}, status_code=403)
    if not await run_in_threadpool(security.costly_ok, uid, request.method, path):
        return JSONResponse({"detail": "That's a lot in a short time. Wait a few minutes and try again."}, status_code=429, headers={"Retry-After": "300"})
    token = tenancy.set_current(uid)  # every query in this request is limited to this user's rows
    seen = memo.start() if request.method == "GET" else None  # a page view only: anything that writes reads afresh
    try:
        return await call_next(request)
    finally:
        if seen:
            memo.stop(seen)
        tenancy.reset(token)


# Registered after guard, so it runs first (outermost): it times and logs every request, including refused ones.
app.middleware("http")(observability.middleware)



class VercelPath:
    """vercel.json rewrites every request to /api/index?__path=/<original>. Put the original path back before routing,
    so pages, static files and the login check see /login, /static/…, not /api/index."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and b"__path=" in scope.get("query_string", b""):
            from urllib.parse import parse_qsl, urlencode
            q = parse_qsl(scope["query_string"].decode("latin-1"), keep_blank_values=True)
            orig = next((v for k, v in q if k == "__path"), "/")
            path = "/" + orig.lstrip("/")
            rest = urlencode([(k, v) for k, v in q if k != "__path"])
            scope = {**scope, "path": path, "raw_path": path.encode(), "query_string": rest.encode("latin-1")}
        await self.app(scope, receive, send)


app.add_middleware(VercelPath)
app.add_middleware(security.Shield)  # added last, so it runs first: size limit and headers on every reply


def _iso(d):
    if d is None:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).isoformat()


def _one(s, model, row_id: int):
    """This account's row, or 404 (also when it belongs to someone else, so ids reveal nothing)."""
    row = s.get(model, row_id)
    if row is None:
        raise HTTPException(404, "Not found. It may have been deleted.")
    return row


def _disposition(kind: str, name: str) -> str:
    """A Content-Disposition value that no file name can break out of (RFC 6266)."""
    plain = re.sub(r'[^\w. ()-]', "_", name, flags=re.ASCII)[:150] or "file"
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{quote(name[:150], safe='')}"


def _resume_pdf(j: Job) -> int | None:
    pdf = autopilot._built(object_session(j), j.id)[1] if j.auto_resume_id else None
    return pdf.id if pdf else None


# What a list never shows. A page of jobs used to fetch every full description only to leave it out.
HEAVY = [defer(getattr(Job, c)) for c in ("description", "breakdown", "explanation", "extraction")]


def job_out(j: Job, full: bool = False) -> dict:
    d = {"id": j.id, "title": j.title, "company": j.company.name, "watchlist": j.company.watchlist, "locations": j.locations,
         "employment_type": j.employment_type, "term": j.term, "posted_at": _iso(j.posted_at), "first_seen_at": _iso(j.first_seen_at),
         "deadline": j.deadline, "salary": j.salary_text or "unknown", "apply_url": security.web_url(j.apply_url), "track": j.track,
         "relevance": j.relevance, "eligibility": j.eligibility, "eligibility_reasons": j.eligibility_reasons, "priority": j.priority,
         "flags": j.flags, "international": j.international, "reopened": j.reopened, "dismissed": j.dismissed,
         "top_pick_run_id": j.top_pick_run_id, "is_new": j.is_new, "status": j.status, "verified_source": j.verified_source,
         "sources": [x.source_key for x in j.sources], "resume_id": j.auto_resume_id,
         "linkedin": any(x.source_key == "theirstack:linkedin" or "linkedin.com/" in (x.source_url or "") for x in j.sources)}
    if full:
        d.update({"description": j.description, "breakdown": j.breakdown, "explanation": j.explanation, "extraction": j.extraction,
                  "sponsorship": j.sponsorship, "resume_pdf": _resume_pdf(j), "source_links": [{"source": x.source_key, "url": security.web_url(x.source_url)} for x in j.sources]})
    return d


# ---------------- status / runs ----------------
@app.get("/api/status")
def status():
    with db.session_scope() as s:
        memo.warm(s, settings=("app", cron.MARKS), keys=True)
        settings, uid = get_settings(s), tenancy.current()
        last = s.execute(select(Run).order_by(Run.id.desc()).limit(1)).scalars().first()
        srcs = s.execute(select(Source)).scalars().all()
        counts = dict(s.execute(select(Application.stage, func.count()).where(Application.archived.is_(False)).group_by(Application.stage)).all())
        latest_top, emails_todo = s.execute(select(select(func.max(Job.top_pick_run_id)).where(Job.user_id == uid).scalar_subquery(),
                                                   select(func.count(JobEmail.id)).where(JobEmail.user_id == uid, JobEmail.done.is_(False)).scalar_subquery())).one()
        return {
            "last_run": None if not last else {"id": last.id, "kind": last.kind, "status": last.status, "started_at": _iso(last.started_at),
                                               "finished_at": _iso(last.finished_at), "stats": last.stats},
            "missed_slots": [] if runtime.CLOUD or runtime.mac_writer() else scheduler.missed_slots(), "budget": budget.status(s, settings), "secrets": secrets.status(),
            "pipeline_counts": {st: counts.get(st, 0) for st in STAGES}, "latest_top_run": latest_top,
            "sources": [{"key": x.key, "enabled": x.enabled, "last_success_at": _iso(x.last_success_at),
                         "baseline_taken_at": _iso(x.baseline_taken_at)} for x in srcs],
            "schedule": settings["schedule"],
            "reminders_due": reminders.due_list(s, horizon_days=2),
            "emails_todo": emails_todo,
            "mode": "cloud" if runtime.CLOUD else ("shared" if runtime.database_url() else "local"),
            "keys_where": secrets.where(), "last_tick": cron.last_tick(s),
            "login": runtime.login_required(),
        }


@app.post("/api/run")
def run_now(task_id: str | None = None):
    def go():
        r = run_pipeline("manual")
        return {"status": r.get("status"), "new": r.get("new"), "top_picks": r.get("top_picks"), "message": r.get("message")}
    if runtime.CLOUD:  # serverless: background threads are frozen after the response, so run inline; the page polls the task
        return {"started": True, "finished": True, "result": tasks.run(task_id, "search", "Searching for jobs", go)}
    ctx = contextvars.copy_context()  # keep the signed-in account in the worker thread
    threading.Thread(target=lambda: ctx.run(tasks.run, task_id, "search", "Searching for jobs", go), daemon=True).start()
    return {"started": True}


@app.get("/api/tasks/{task_id}")
def task_status(task_id: str):
    return tasks.get(task_id)


@app.get("/api/runs")
def runs():
    with db.session_scope() as s:
        rs = s.execute(select(Run).order_by(Run.id.desc()).limit(20)).scalars().all()
        parts: dict[int, list] = {}
        for x in s.execute(select(SourceRun).where(SourceRun.run_id.in_([r.id for r in rs])).order_by(SourceRun.id)).scalars():
            parts.setdefault(x.run_id, []).append(x)
        out = []
        for r in rs:
            srs = parts.get(r.id, [])
            out.append({"id": r.id, "kind": r.kind, "status": r.status, "started_at": _iso(r.started_at), "finished_at": _iso(r.finished_at),
                        "stats": r.stats, "sources": [{"source": x.source_key, "status": x.status, "seen": x.items_seen,
                                                       "new": x.items_new, "error": x.error} for x in srs]})
        return out


# ---------------- jobs ----------------
JOB_TABS = ("top", "A", "B", "C", "linkedin", "sheet", "INTL", "all", "dismissed")


@app.get("/api/jobs")
def jobs(tab: str = "top", kind: str = "", elig: str = "", q: str = "", only_new: bool = True, show_ineligible: bool = False,
         limit: int = Query(300, ge=1, le=500), after: int = Query(0, ge=0), posted_days: int = Query(0, ge=0, le=3650), sort: str = "best",
         hide_applied: bool = False):
    with db.session_scope() as s:
        cut = get_settings(s)["cutoffs"]
        latest = s.execute(select(func.max(Job.top_pick_run_id))).scalar()

        done = select(Application.job_id).where(Application.stage.not_in(reminders.ACTIVE_PRE_APPLY))  # applied, or further along

        def scope(t: str, ineligible: bool, hide: bool = hide_applied) -> list:
            """The conditions behind one tab, with the filters the person has set."""
            w = [Job.dismissed.is_(t == "dismissed")]
            if t == "top":
                w.append(Job.top_pick_run_id == latest if latest else false())
            elif t == "INTL":
                w.append(Job.international.is_(True))
            elif t in ("A", "B", "C"):
                w += [Job.track == t, Job.international.is_(False), Job.relevance >= cut[f"tab_{t}"]]
            elif t == "linkedin":
                w.append(Job.sources.any(or_(JobSource.source_key == "theirstack:linkedin", JobSource.source_url.ilike("%linkedin.com/%"))))
            elif t == "sheet":
                w.append(Job.sources.any(JobSource.source_key.like("sheet:%")))
            if only_new and t not in ("top", "all", "dismissed"):
                w.append(Job.is_new.is_(True))
            if hide and t != "dismissed":
                w.append(Job.id.not_in(done))
            if kind:
                w.append(Job.employment_type == kind)
            if posted_days > 0:  # "posted in the last N days" (jobs without a posted date are left out)
                since = datetime.now(timezone.utc) - timedelta(days=posted_days)
                # A date with no time is stored as midnight UTC and counts as the end of that day, as in pipeline.fresh_enough.
                # So one earlier moment also passes: the midnight that starts the day the window opens in.
                w.append(or_(Job.posted_at >= since, Job.posted_at == since.replace(hour=0, minute=0, second=0, microsecond=0)))
            if elig:
                w.append(Job.eligibility == elig)
            elif not ineligible and t not in ("top", "dismissed"):
                w.append(or_(Job.eligibility != "no", Job.eligibility.is_(None)))
            if q:
                like = "%" + re.sub(r"([\\%_])", r"\\\1", q[:100]) + "%"  # what was typed, literally
                w.append(or_(Job.title.ilike(like, escape="\\"), Job.description.ilike(like, escape="\\"),
                             Job.company_id.in_(select(Company.id).where(Company.name.ilike(like, escape="\\")))))
            return w

        def beyond(c: Job):
            """Everything that sorts after job `c`. The database starts there instead of counting past the earlier rows, and
            dismissing a job in between can't make the next page skip one."""
            keys = [Job.posted_at, Job.id] if sort == "newest" else [Job.relevance, Job.first_seen_at, Job.id]
            rule = None
            for col in reversed(keys):
                v = getattr(c, col.key)
                low, same = (false(), col.is_(None)) if v is None else (or_(col < v, col.is_(None)), col == v)  # empty values come last
                rule = low if rule is None else or_(low, and_(same, rule))
            return rule

        where = scope(tab, show_ineligible)
        if after:
            c = s.get(Job, after)
            if not c:
                raise HTTPException(404, "This list has changed. Reload the page.")
            where = [*where, beyond(c)]
        by = [Job.posted_at.desc().nulls_last()] if sort == "newest" else [Job.relevance.desc().nulls_last(), Job.first_seen_at.desc()]
        rows = s.execute(select(Job).options(joinedload(Job.company), *HEAVY).where(*where).order_by(*by, Job.id.desc()).limit(limit + 1)).scalars().all()
        more, rows = len(rows) > limit, rows[:limit]
        tallies = [func.count().filter(and_(*scope(t, show_ineligible))) for t in JOB_TABS]
        *counts, wide, unhidden = s.execute(select(*tallies, func.count().filter(and_(*scope(tab, True))),
                                               func.count().filter(and_(*scope(tab, show_ineligible, False)))).select_from(Job)).one()
        counts = dict(zip(JOB_TABS, counts, strict=True))
        saved = dict(s.execute(select(Application.job_id, Application.stage).where(Application.job_id.in_([j.id for j in rows]))).all())
        out = [dict(job_out(j), stage=saved.get(j.id)) for j in rows]
        return {"jobs": out, "hidden_ineligible": max(0, wide - counts[tab]) if tab in counts else 0,
                "hidden_applied": max(0, unhidden - counts[tab]) if tab in counts else 0, "more": more, "counts": counts}


@app.get("/api/jobs/{job_id}")
def job_detail(job_id: int):
    with db.session_scope() as s:
        j = s.get(Job, job_id)
        if not j:
            raise HTTPException(404)
        a = s.execute(select(Application).where(Application.job_id == job_id)).scalar_one_or_none()
        return dict(job_out(j, full=True), stage=a.stage if a else None, application_id=a.id if a else None)


def _app_for(s, job_id: int, stage: str = "Saved") -> Application:
    a = s.execute(select(Application).where(Application.job_id == job_id)).scalar_one_or_none()
    if not a:
        a = Application(job_id=job_id, stage=stage)
        s.add(a)
        s.flush()
        s.add(ApplicationEvent(application_id=a.id, kind="created", detail={"stage": stage}))
    return a


@app.post("/api/jobs/{job_id}/save")
def save_job(job_id: int):
    with db.session_scope() as s:
        if not s.get(Job, job_id):
            raise HTTPException(404)
        a = _app_for(s, job_id)
        return {"application_id": a.id, "stage": a.stage}


@app.post("/api/jobs/{job_id}/already-applied")
def already_applied(job_id: int):
    with db.session_scope() as s:
        a = _app_for(s, job_id, "Applied")
        a.stage, a.applied_at = "Applied", a.applied_at or datetime.now(timezone.utc)
        s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Applied"}))
        return {"application_id": a.id, "stage": a.stage}


@app.post("/api/jobs/{job_id}/dismiss")
def dismiss(job_id: int):
    with db.session_scope() as s:
        j = s.get(Job, job_id)
        if not j:
            raise HTTPException(404)
        j.dismissed = True
        return {"ok": True}


@app.post("/api/jobs/{job_id}/restore")
def restore(job_id: int):
    """Undo a dismissal."""
    with db.session_scope() as s:
        j = s.get(Job, job_id)
        if not j:
            raise HTTPException(404)
        j.dismissed = False
        return {"ok": True}


# ---------------- applications ----------------
@app.get("/api/applications")
def applications(include_archived: bool = False):
    with db.session_scope() as s:
        memo.warm(s, keys=True)
        a_job = joinedload(Application.job)
        stmt = select(Application).options(a_job.joinedload(Job.company), *[a_job.defer(getattr(Job, c)) for c in ("description", "breakdown", "explanation", "extraction")], defer(Application.jd_snapshot))
        if not include_archived:
            stmt = stmt.where(Application.archived.is_(False))
        out = []
        # What needs attention: the next open deadline or interview, and the last email that changed something.
        now, coming, news = datetime.now(timezone.utc), {}, {}
        for t in s.execute(select(Assessment).where(Assessment.done.is_(False), Assessment.due_at.is_not(None)).order_by(Assessment.due_at)).scalars():
            coming.setdefault(t.application_id, []).append((_iso(t.due_at), "due"))
        for i in s.execute(select(Interview).where(Interview.at >= now - timedelta(hours=3)).order_by(Interview.at)).scalars():
            coming.setdefault(i.application_id, []).append((_iso(i.at), "interview"))
        for e in s.execute(select(JobEmail).where(JobEmail.application_id.is_not(None), JobEmail.category.in_(["interview", "assessment", "offer", "rejection"]))
                           .order_by(JobEmail.at)).scalars():
            news[e.application_id] = {"id": e.id, "category": e.category, "at": _iso(e.at), "done": e.done}
        for a in s.execute(stmt.order_by(Application.updated_at.desc())).scalars():
            contact = json.loads(secrets.decrypt(a.contact_enc)) if a.contact_enc else {}
            out.append({"id": a.id, "job": job_out(a.job), "stage": a.stage, "outcome": a.outcome, "applied_at": _iso(a.applied_at),
                        "notes": a.notes, "contact": contact, "archived": a.archived, "updated_at": _iso(a.updated_at),
                        "interested": a.interested, "mail": news.get(a.id), "next": (lambda c: {"at": c[0], "kind": c[1]} if c else None)(min(coming.get(a.id, []), default=None))})
        return {"applications": out, "stages": STAGES, "outcomes": OUTCOMES, "gmail": mail.configured()}


def _freeze_submitted(s, a: Application):
    """📌 Submitted packet: latest approved/frozen resume, cover letter and packet are locked with their hashes."""
    docs = s.execute(select(Document).where(Document.application_id == a.id, Document.status.in_(["frozen", "approved", "draft"]),
                                            Document.kind.in_(["resume", "cover_letter", "packet"])).order_by(Document.id.desc())).scalars().all()
    picked = {}
    for d in docs:
        if d.kind not in picked and (d.status == "frozen" or d.kind != "resume"):
            picked[d.kind] = d
    for d in picked.values():
        d.status = "submitted"
    s.add(ApplicationEvent(application_id=a.id, kind="submitted_packet",
                           detail={"documents": [{"id": d.id, "name": d.name, "sha256": d.sha256} for d in picked.values()]}))


class AppPatch(BaseModel):
    stage: str | None = None
    deadline: str | None = None
    outcome_details: str | None = None
    first_response: bool | None = None
    outcome: str | None = None
    notes: str | None = None
    contact: dict | None = None
    archived: bool | None = None
    interested: bool | None = None


@app.patch("/api/applications/{app_id}")
def patch_application(app_id: int, p: AppPatch):
    with db.session_scope() as s:
        a = s.get(Application, app_id)
        if not a:
            raise HTTPException(404)
        if p.stage:
            if p.stage not in STAGES:
                raise HTTPException(400, "bad stage")
            if p.stage == "Closed" and not (p.outcome or a.outcome):
                raise HTTPException(400, "Closed requires an outcome")
            prev = a.stage
            a.stage = p.stage
            if p.stage == "Applied" and not a.applied_at:
                a.applied_at = datetime.now(timezone.utc)
            if p.stage == "Applied" and prev != "Applied":
                _freeze_submitted(s, a)
            if p.stage in ("Assessment", "Interviewing", "Offer") and not a.first_response_at:
                a.first_response_at = datetime.now(timezone.utc)
            s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": p.stage}))
        if p.outcome is not None:
            if p.outcome and p.outcome not in OUTCOMES:
                raise HTTPException(400, "bad outcome")
            a.outcome = p.outcome or None
        if p.notes is not None:
            a.notes = p.notes
        if p.contact is not None:
            a.contact_enc = secrets.encrypt(json.dumps(p.contact)) if any(p.contact.values()) else None
        if p.archived is not None:
            a.archived = p.archived
        if p.interested is not None:
            a.interested = p.interested
        if p.deadline is not None:
            a.deadline = p.deadline or None
        if p.outcome_details is not None:
            a.outcome_details = p.outcome_details
        if p.first_response and not a.first_response_at:
            a.first_response_at = datetime.now(timezone.utc)
        a.updated_at = datetime.now(timezone.utc)
        return {"ok": True}


# ---------------- quick add / CSV import ----------------
class QuickAdd(BaseModel):
    company: str
    title: str
    url: str | None = None
    location: str | None = None
    description: str | None = None
    employment_type: str | None = "fulltime"
    deadline: str | None = None
    save: bool = True


@app.post("/api/quick-add")
def quick_add(q: QuickAdd):
    now = datetime.now(timezone.utc)
    with db.session_scope() as s:
        run = Run(kind="quick-add", started_at=now, status="success", finished_at=now)
        s.add(run)
        s.flush()
        raw = RawJob(source_key="quick-add", source_job_id=q.url or f"{q.company}|{q.title}|{now.timestamp()}", company=q.company,
                     title=q.title, url=q.url, locations=[q.location] if q.location else [], description=q.description,
                     employment_type=q.employment_type, deadline=q.deadline, posted_at=now)
        job, _ = upsert(s, raw, run, False, None, now)
        apply_score(job, load_profile(), get_settings(s))
        if q.save:
            _app_for(s, job.id)
        return {"job_id": job.id, "relevance": job.relevance, "eligibility": job.eligibility}


class CsvImport(BaseModel):
    csv_text: str
    mapping: dict  # field -> column header (company,title,url,location,posted,deadline,employment_type,id)
    source_name: str = "friend-sheet"


@app.post("/api/import-csv")
def import_csv(body: CsvImport):
    rows = list(csv.DictReader(io.StringIO(body.csv_text)))
    m = body.mapping
    if not m.get("company") or not m.get("title"):
        raise HTTPException(400, "mapping needs company and title columns")
    now = datetime.now(timezone.utc)
    new = 0
    with db.session_scope() as s:
        run = Run(kind="csv-import", started_at=now)
        s.add(run)
        s.flush()
        key = f"csv:{body.source_name}"
        src = s.execute(select(Source).where(Source.key == key)).scalar_one_or_none()
        first_import = src is None
        if first_import:
            s.add(Source(key=key, kind="csv", baseline_taken_at=now, last_success_at=now))
        for r in rows:
            g = lambda f, r=r: (r.get(m.get(f, ""), "") or "").strip()  # noqa: E731
            if not g("company") or not g("title"):
                continue
            posted = None
            try:
                posted = datetime.fromisoformat(g("posted")[:10]).replace(tzinfo=timezone.utc) if g("posted") else None
            except ValueError:
                pass
            url = g("url")
            if url.startswith("[") and "](" in url:  # markdown link
                url = url.split("](", 1)[1].rstrip(")")
            et = g("employment_type").lower()
            raw = RawJob(source_key=key, source_job_id=g("id") or url or f"{g('company')}|{g('title')}", company=g("company"),
                         title=g("title"), url=url or None, locations=[g("location")] if g("location") else [], posted_at=posted,
                         deadline=g("deadline") or None, employment_type="internship" if ("intern" in et or "mo" in et or "co-op" in et) else "fulltime")
            _, created = upsert(s, raw, run, first_import, now - timedelta(hours=24) if first_import else None, now)
            new += int(created)
        profile, settings = load_profile(), get_settings(s)
        for j in s.execute(select(Job).where(Job.first_run_id == run.id)).scalars():
            apply_score(j, profile, settings)
        run.status, run.finished_at, run.stats = "success", datetime.now(timezone.utc), {"rows": len(rows), "new": new}
        return {"rows": len(rows), "new": new, "first_import_baseline": first_import}


# ---------------- settings ----------------
@app.get("/api/settings")
def read_settings():
    with db.session_scope() as s:
        return {"settings": get_settings(s), "secrets": secrets.status()}


@app.patch("/api/settings")
def write_settings(patch: dict):
    with db.session_scope() as s:
        security.check_settings(patch, get_settings(s))
        new = update_settings(s, patch)
        s.add(AuditLog(kind="settings", detail={"keys": list(patch)}))
        return {"settings": new}


@app.post("/api/rescore")
def rescore():
    with db.session_scope() as s:
        profile, settings = load_profile(), get_settings(s)
        n = 0
        for j in s.execute(select(Job)).scalars():
            apply_score(j, profile, settings)
            if j.eligibility == "no":
                j.top_pick_run_id = None  # a job that no longer qualifies leaves Top picks too
            n += 1
        return {"rescored": n}


@app.post("/api/notifications/test")
def test_notification():
    with db.session_scope() as s:
        notify.queue(s, get_settings(s), "system", f"test:{datetime.now().timestamp()}", "✅ Job Radar test message")
        return notify.deliver_due(s)


# ======================= M5: application detail, interviews, assessments, reminders =======================
def _u(d):
    return None if d is None else (d if d.tzinfo else d.replace(tzinfo=timezone.utc))


def doc_out(d: Document) -> dict:
    return {"id": d.id, "kind": d.kind, "name": d.name, "status": d.status, "sha256": d.sha256, "encrypted": d.encrypted,
            "created_at": _iso(d.created_at), "application_id": d.application_id,
            "checks": (d.meta or {}).get("checks"), "is_pdf": d.name.lower().endswith(".pdf")}


@app.get("/api/applications/{app_id}")
def application_detail(app_id: int):
    with db.session_scope() as s:
        a = s.get(Application, app_id)
        if not a:
            raise HTTPException(404)
        ev = s.execute(select(ApplicationEvent).where(ApplicationEvent.application_id == a.id).order_by(ApplicationEvent.at)).scalars().all()
        return {"id": a.id, "job": job_out(a.job, full=True), "stage": a.stage, "outcome": a.outcome, "outcome_details": a.outcome_details,
                "applied_at": _iso(a.applied_at), "deadline": a.deadline or a.job.deadline, "notes": a.notes, "archived": a.archived,
                "contact": json.loads(secrets.decrypt(a.contact_enc)) if a.contact_enc else {}, "jd_snapshot": a.jd_snapshot,
                "first_response_at": _iso(a.first_response_at),
                "timeline": [{"at": _iso(e.at), "kind": e.kind, "detail": e.detail} for e in ev],
                "interviews": [{"id": i.id, "round": i.round, "kind": i.kind, "at": _iso(i.at), "location": i.location, "notes": i.notes,
                                "outcome": i.outcome, "calendar_reminder_dismissed": i.calendar_reminder_dismissed}
                               for i in s.execute(select(Interview).where(Interview.application_id == a.id).order_by(Interview.at)).scalars()],
                "assessments": [{"id": t.id, "kind": t.kind, "due_at": _iso(t.due_at), "done": t.done, "notes": t.notes}
                                for t in s.execute(select(Assessment).where(Assessment.application_id == a.id)).scalars()],
                "reminders": [r for r in reminders.due_list(s, horizon_days=3650) if r["application_id"] == a.id],
                "documents": [doc_out(d) for d in s.execute(select(Document).where(Document.application_id == a.id).order_by(Document.id.desc())).scalars()],
                "stages": STAGES, "outcomes": OUTCOMES}


class InterviewIn(BaseModel):
    round: str = "Round 1"
    kind: str | None = None
    at: str
    location: str | None = None
    notes: str | None = None
    outcome: str | None = None
    calendar_reminder_dismissed: bool | None = None


def _parse_local(dt: str) -> datetime:
    d = datetime.fromisoformat(dt)
    return (d.replace(tzinfo=TZ) if d.tzinfo is None else d).astimezone(timezone.utc)


@app.post("/api/applications/{app_id}/interviews")
def add_interview(app_id: int, body: InterviewIn):
    with db.session_scope() as s:
        a = _one(s, Application, app_id)
        i = Interview(application_id=app_id, round=body.round, kind=body.kind, at=_parse_local(body.at), location=body.location, notes=body.notes)
        s.add(i)
        if a.stage in ("Saved", "Preparing", "Ready to apply", "Applied", "Assessment"):
            a.stage = "Interviewing"
            s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Interviewing"}))
        a.first_response_at = a.first_response_at or datetime.now(timezone.utc)
        s.add(ApplicationEvent(application_id=a.id, kind="interview", detail={"round": body.round, "at": body.at}))
        s.flush()
        reminders.generate(s, get_settings(s))
        return {"id": i.id, "calendar_note": "Also add this interview to your phone calendar."}


@app.patch("/api/interviews/{iid}")
def patch_interview(iid: int, body: InterviewIn):
    with db.session_scope() as s:
        i = _one(s, Interview, iid)
        for f in ("round", "kind", "location", "notes", "outcome", "calendar_reminder_dismissed"):
            v = getattr(body, f)
            if v is not None:
                setattr(i, f, v)
        if body.at:
            i.at = _parse_local(body.at)
        return {"ok": True}


@app.delete("/api/interviews/{iid}")
def delete_interview(iid: int):
    with db.session_scope() as s:
        s.delete(_one(s, Interview, iid))
        return {"ok": True}


class AssessmentIn(BaseModel):
    kind: str = "Online assessment"
    due_at: str | None = None
    done: bool | None = None
    notes: str | None = None


@app.post("/api/applications/{app_id}/assessments")
def add_assessment(app_id: int, body: AssessmentIn):
    with db.session_scope() as s:
        a = _one(s, Application, app_id)
        t = Assessment(application_id=app_id, kind=body.kind, due_at=_parse_local(body.due_at) if body.due_at else None, notes=body.notes)
        s.add(t)
        if a.stage in ("Saved", "Preparing", "Ready to apply", "Applied"):
            a.stage = "Assessment"
            s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Assessment"}))
        a.first_response_at = a.first_response_at or datetime.now(timezone.utc)
        s.flush()
        reminders.generate(s, get_settings(s))
        return {"id": t.id}


@app.patch("/api/assessments/{tid}")
def patch_assessment(tid: int, body: AssessmentIn):
    with db.session_scope() as s:
        t = _one(s, Assessment, tid)
        if body.done is not None:
            t.done = body.done
        if body.notes is not None:
            t.notes = body.notes
        if body.due_at:
            t.due_at = _parse_local(body.due_at)
        return {"ok": True}


@app.get("/api/reminders")
def list_reminders(days: int = 14):
    with db.session_scope() as s:
        reminders.generate(s, get_settings(s))
        return reminders.due_list(s, horizon_days=days)


@app.post("/api/reminders/{rid}/{action}")
def reminder_action(rid: int, action: str, hours: float | None = None):
    with db.session_scope() as s:
        rm = s.get(Reminder, rid)
        if not rm:
            raise HTTPException(404)
        if action == "snooze":
            reminders.snooze(s, get_settings(s), rid, hours)
        elif action == "done":
            rm.done = True
        elif action == "confirm":  # owner confirms a closure / no-response
            a = s.get(Application, rm.application_id)
            a.stage, a.outcome = "Closed", ("Position closed" if rm.kind == "closed_check" else "No response")
            s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Closed", "outcome": a.outcome, "confirmed": True}))
            if rm.kind == "closed_check":
                a.job.status = "closed"
            rm.done = True
        else:
            raise HTTPException(400)
        return {"ok": True}


@app.post("/api/liveness/run")
def liveness_now():
    with db.session_scope() as s:
        return liveness.run_checks(s, get_settings(s))


@app.get("/api/insights")
def insights():
    with db.session_scope() as s:
        return analytics.compute(s)


@app.get("/api/calendar")
def calendar_events():
    with db.session_scope() as s:
        ev = []
        apps = {a.id: a for a in s.execute(select(Application)).scalars()}
        for a in apps.values():
            if a.archived:
                continue
            dl = a.deadline or a.job.deadline
            if dl and a.stage in ("Saved", "Preparing", "Ready to apply"):
                ev.append({"date": str(dl)[:10], "kind": "deadline", "label": f"Deadline: {a.job.title} — {a.job.company.name}", "app_id": a.id})
            if a.applied_at:
                ev.append({"date": _u(a.applied_at).astimezone(TZ).date().isoformat(), "kind": "applied", "label": f"Applied: {a.job.company.name}", "app_id": a.id})
        for i in s.execute(select(Interview)).scalars():
            a = apps[i.application_id]
            ev.append({"date": _u(i.at).astimezone(TZ).date().isoformat(), "time": _u(i.at).astimezone(TZ).strftime("%H:%M"), "kind": "interview",
                       "label": f"{i.round}: {a.job.company.name}", "app_id": a.id})
        for t in s.execute(select(Assessment).where(Assessment.due_at.is_not(None))).scalars():
            a = apps[t.application_id]
            ev.append({"date": _u(t.due_at).astimezone(TZ).date().isoformat(), "kind": "assessment", "label": f"{t.kind}: {a.job.company.name}", "app_id": a.id, "done": t.done})
        return sorted(ev, key=lambda e: (e["date"], e.get("time", "")))


# ======================= M6: content bank, tailoring, documents =======================
@app.get("/api/bank")
def get_bank():
    bk = B.load()
    with db.session_scope() as s:
        counts = dict(s.execute(select(BankCandidate.status, func.count()).group_by(BankCandidate.status)).all())
        sources = [r[0] for r in s.execute(select(BankCandidate.source).distinct()).all()]
    return {"bank": bk, "exists": B.BANK_PATH.exists(), "candidate_counts": counts, "sources": sources,
            "approved_variants": sum(1 for e in bk["entries"] for v in e.get("variants", []) if v.get("status") == "approved"),
            "pdflatex": bool(__import__("app.latex", fromlist=["x"]).compiler_name())}


@app.get("/api/bank/yaml")
def get_bank_yaml():
    import yaml
    return {"yaml": yaml.safe_dump(B.load(), sort_keys=False, allow_unicode=True, width=140)}


class YamlIn(BaseModel):
    yaml: str


@app.put("/api/bank/yaml")
def put_bank_yaml(body: YamlIn):
    import yaml
    try:
        data = yaml.safe_load(body.yaml)
        assert isinstance(data, dict) and isinstance(data.get("entries"), list)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Invalid bank YAML: {e}") from e
    B.save(data)
    return {"ok": True}


class PathIn(BaseModel):
    path: str
    trust: int | None = None


@app.post("/api/bank/bootstrap")
def bank_bootstrap(body: PathIn):
    security.own_mac_only()
    p = Path(body.path).expanduser()
    if not p.exists() or p.suffix != ".tex":
        raise HTTPException(400, "Give the path of a finished .tex resume")
    bk = B.bootstrap_from_tex(p)
    with db.session_scope() as s:
        st = get_settings(s)
        patch = {"latex": {"template_tex": st["latex"].get("template_tex") or str(p), "base_resume_tex": st["latex"].get("base_resume_tex") or str(p)}}
        update_settings(s, patch)
        n = B.import_candidates(s, p.name, B.parse_tex(p.read_text())["entries"], 2)
    return {"entries": len(bk["entries"]), "candidates": n}


@app.post("/api/bank/import")
def bank_import(body: PathIn):
    """Import a .tex, a .pdf, or every .pdf/.tex in a folder as candidates (trust 2 for .tex, 3 for PDFs unless given)."""
    security.own_mac_only()
    p = Path(body.path).expanduser()
    files = sorted([f for f in p.iterdir() if f.suffix.lower() in (".pdf", ".tex")]) if p.is_dir() else [p]
    total, done = 0, []
    with db.session_scope() as s:
        for f in files:
            if not f.exists():
                continue
            if f.suffix == ".tex":
                entries, trust = B.parse_tex(f.read_text())["entries"], body.trust or 2
            else:
                try:
                    entries, trust = B.parse_pdf_text(B.pdf_text(f)), body.trust or 3
                except Exception:  # noqa: BLE001, S112 - skip files that aren't readable resumes
                    continue
            n = B.import_candidates(s, f.name, entries, trust)
            total += n
            done.append({"file": f.name, "new": n})
    return {"files": done, "candidates": total}


@app.get("/api/bank/candidates")
def bank_candidates(status: str = "pending"):
    with db.session_scope() as s:
        rows = s.execute(select(BankCandidate).where(BankCandidate.status == status).order_by(BankCandidate.entry_title, BankCandidate.group_key, BankCandidate.trust)).scalars().all()
        groups = {}
        for c in rows:
            g = groups.setdefault(c.group_key, {"group": c.group_key, "entry_title": c.entry_title, "entry_id": c.entry_id, "items": []})
            g["items"].append({"id": c.id, "text": c.text, "source": c.source, "trust": c.trust, "conflicts": c.conflicts, "tags": c.tags})
        return {"groups": list(groups.values()), "entries": [{"id": e["id"], "title": e["title"]} for e in B.load()["entries"]]}


class ApproveIn(BaseModel):
    text: str | None = None
    entry_id: str | None = None


@app.post("/api/bank/candidates/{cid}/approve")
def bank_approve(cid: int, body: ApproveIn):
    with db.session_scope() as s:
        try:
            B.approve(s, cid, body.text, body.entry_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True}


@app.post("/api/bank/candidates/{cid}/reject")
def bank_reject(cid: int):
    with db.session_scope() as s:
        B.reject(s, cid)
        return {"ok": True}


@app.post("/api/bank/approve-source")
def bank_approve_source(body: PathIn):
    """Bulk-approve conflict-free candidates from one *trusted* source (finished .tex, trust <= 2)."""
    with db.session_scope() as s:
        rows = s.execute(select(BankCandidate).where(BankCandidate.source == body.path, BankCandidate.status == "pending")).scalars().all()
        if any(c.trust > 2 for c in rows):
            raise HTTPException(400, "Bulk approval is only for finished .tex resumes; review older resumes one by one")
        n = 0
        for c in rows:
            if not c.conflicts and c.entry_id:
                B.approve(s, c.id)
                n += 1
        return {"approved": n}


class TailorIn(BaseModel):
    use_ai: bool = False


@app.post("/api/jobs/{job_id}/tailor")
def tailor_resume(job_id: int, body: TailorIn):
    with db.session_scope() as s:
        try:
            d = tailor.build_resume(s, get_settings(s), job_id, body.use_ai)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"document_id": d.id, "application_id": d.application_id}


@app.post("/api/jobs/{job_id}/cover-letter")
def cover_letter(job_id: int):
    with db.session_scope() as s:
        try:
            d = tailor.build_cover_letter(s, get_settings(s), job_id)
        except (writer.WriterUnavailable, budget.BudgetExceeded, budget.NeedsConfirmation) as e:
            raise HTTPException(400, str(e)) from e
        return {"document_id": d.id, "application_id": d.application_id}


@app.get("/api/documents/{doc_id}")
def document_detail(doc_id: int):
    with db.session_scope() as s:
        d = s.get(Document, doc_id)
        if not d:
            raise HTTPException(404)
        return {**doc_out(d), "meta": d.meta}


@app.get("/api/documents/{doc_id}/file")
def document_file(doc_id: int, download: bool = False):
    from fastapi.responses import Response
    with db.session_scope() as s:
        d = _one(s, Document, doc_id)
        data = documents.read(d)
        mt = "application/pdf" if d.name.lower().endswith(".pdf") else "text/plain; charset=utf-8"
        disp = "attachment" if download else "inline"
        return Response(data, media_type=mt, headers={"Content-Disposition": _disposition(disp, d.name), "Cache-Control": "no-store"})


class FinalizeIn(BaseModel):
    decisions: dict = {}


@app.post("/api/documents/{doc_id}/finalize")
def finalize(doc_id: int, body: FinalizeIn):
    with db.session_scope() as s:
        d = _one(s, Document, doc_id)
        if d.kind == "resume":
            nd = tailor.finalize_resume(s, get_settings(s), doc_id, body.decisions)
            return {"document_id": nd.id}
        d.status = "approved"
        return {"document_id": d.id}


@app.get("/api/documents")
def list_documents(application_id: int | None = None, library: bool = False, limit: int = Query(500, ge=1, le=500)):
    with db.session_scope() as s:
        q = select(Document).order_by(Document.id.desc())
        if library:
            q = q.where(Document.application_id.is_(None))
        elif application_id:
            q = q.where(Document.application_id == application_id)
        return [doc_out(d) for d in s.execute(q.limit(limit)).scalars()]


@app.post("/api/documents/upload")
async def upload_document(request: Request):
    form = await request.form()
    f = form["file"]
    kind = form.get("kind", "other")
    app_id = int(form["application_id"]) if form.get("application_id") else None
    data = await f.read()
    with db.session_scope() as s:
        d = documents.store(s, kind, f.filename, data, app_id, encrypt=(kind in documents.SENSITIVE_KINDS or form.get("encrypt") == "1"),
                            status="approved")
        return doc_out(d)


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int):
    with db.session_scope() as s:
        d = _one(s, Document, doc_id)
        if d.status == "submitted":
            raise HTTPException(400, "Submitted packets are frozen")
        documents.remove(d)
        s.delete(d)
        return {"ok": True}


class PacketIn(BaseModel):
    application_id: int
    document_ids: list[int]
    name: str = "Application_Packet.pdf"


@app.post("/api/packets")
def build_packet(body: PacketIn):
    with db.session_scope() as s:
        docs = [_one(s, Document, i) for i in body.document_ids]
        try:
            d = documents.merge_pdfs(s, docs, body.application_id, body.name)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return doc_out(d)


# ======================= M7: AI assistant =======================
class AssistIn(BaseModel):
    job_id: int | None = None
    notes: str = ""


@app.post("/api/assist/{kind}")
def assist_run(kind: str, body: AssistIn):
    with db.session_scope() as s:
        st = get_settings(s)
        try:
            if kind == "star_bank":
                return assist.star_bank(s, st)
            if kind == "weekly_digest":
                return assist.weekly_digest(s, st)
            if kind not in assist.TASKS or not body.job_id:
                raise HTTPException(400, "unknown task or missing job")
            return assist.run_task(s, st, kind, body.job_id, body.notes)
        except (writer.WriterUnavailable, budget.BudgetExceeded, budget.NeedsConfirmation) as e:
            raise HTTPException(400, str(e)) from e


@app.get("/api/assist")
def assist_list(job_id: int | None = None, kind: str | None = None):
    with db.session_scope() as s:
        q = select(AIOutput).where(AIOutput.kind != "bakeoff").order_by(AIOutput.id.desc()).limit(50)
        if job_id:
            q = q.where(AIOutput.job_id == job_id)
        if kind:
            q = q.where(AIOutput.kind == kind)
        return [{"id": o.id, "kind": o.kind, "job_id": o.job_id, "model": o.model, "created_at": _iso(o.created_at), "content": o.content}
                for o in s.execute(q).scalars()]


class BakeIn(BaseModel):
    job_ids: list[int] = []
    run_id: int | None = None
    job_id: int | None = None
    choice: str | None = None
    provider: str | None = None
    model: str | None = None


@app.post("/api/bakeoff/run")
def bakeoff_run(body: BakeIn):
    with db.session_scope() as s:
        ids = body.job_ids or [a.job_id for a in s.execute(select(Application).order_by(Application.id.desc()).limit(10)).scalars()]
        try:
            return bakeoff.run(s, get_settings(s), ids)
        except (writer.WriterUnavailable, budget.BudgetExceeded, budget.NeedsConfirmation) as e:
            raise HTTPException(400, str(e)) from e


@app.get("/api/bakeoff")
def bakeoff_get():
    with db.session_scope() as s:
        return bakeoff.summary(s)


@app.post("/api/bakeoff/vote")
def bakeoff_vote(body: BakeIn):
    with db.session_scope() as s:
        bakeoff.vote(s, body.run_id, body.job_id, body.choice)
        return {"ok": True}


@app.post("/api/bakeoff/choose")
def bakeoff_choose(body: BakeIn):
    with db.session_scope() as s:
        update_settings(s, {"writing": {"provider": body.provider, "model": body.model}})
        s.add(AuditLog(kind="writing_model", detail={"provider": body.provider, "model": body.model}))
        return {"ok": True}


# ======================= M8: ops =======================
class ExportIn(BaseModel):
    passphrase: str


@app.post("/api/export")
def export_everything(body: ExportIn):
    try:
        p = ops.export_all(body.passphrase)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    with db.session_scope() as s:
        update_settings(s, {"export": {"last_export": datetime.now(timezone.utc).isoformat()}})
    if runtime.CLOUD:  # no disk to keep it on: hand the encrypted file straight to the browser
        data = p.read_bytes()
        p.unlink(missing_ok=True)
        return Response(data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{p.name}"', "Cache-Control": "no-store"})
    return {"path": str(p), "bytes": p.stat().st_size}


class ConfirmIn(BaseModel):
    confirm: str


@app.post("/api/delete-everything")
def delete_everything(body: ConfirmIn):
    try:
        return ops.delete_everything(body.confirm)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/inventory")
def data_inventory():
    with db.session_scope() as s:
        return ops.inventory(s)


mimetypes.add_type("image/webp", ".webp")  # Python before 3.13 doesn't know it, and the browser is told not to guess


class CachedStatic(StaticFiles):
    """Scripts/styles are versioned (?v=<hash of the file>, added by _page), so browsers and Vercel's edge can keep them for a year."""
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        if r.status_code == 200:
            r.headers["Cache-Control"] = "public, max-age=31536000, s-maxage=31536000, immutable"
        return r


app.mount("/static", CachedStatic(directory=WEB_DIR), name="static")


def _page(name: str) -> Response:
    """A page whose script and style links carry a hash of each file, so a changed file is always fetched again."""
    def link(m):
        return f"/static/{m[1]}?v={hashlib.sha256((WEB_DIR / m[1]).read_bytes()).hexdigest()[:10]}"
    html = re.sub(r"/static/((?:guide/)?[\w.-]+)\?v=\w+", link, (WEB_DIR / name).read_text(encoding="utf-8"))
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/")
def index():
    return _page("index.html")


@app.get("/widget")
def widget():
    """A small page for the Mac desktop widget (macos/build_widget.sh). Needs a login like every other page."""
    return _page("widget.html")


@app.get("/login")
def login_page():
    if not runtime.login_required():
        return RedirectResponse("/", status_code=303)
    return _page("login.html")


@app.get("/guide")
def guide_page():
    return _page("guide.html")


@app.get("/privacy")
def privacy_page():
    return _page("privacy.html")


@app.get("/favicon.ico")
def favicon():
    return FileResponse(WEB_DIR / "favicon.svg", media_type="image/svg+xml")
