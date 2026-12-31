"""The browser extension's side of Job Radar: a narrow API it reaches with its own key.

The key only opens /api/ext/*. It can read the apply queue, build and download tailored resumes, note what happened to
a job, and sync the job sheets. It can also fetch the cover letter and transcript a posting asks for (app/papers.py), the
transcript only if you switched that on. It can't read settings, API keys, facts or other documents. Only its SHA-256 is
stored; making a new key or disconnecting ends the old one at once.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets as pysecrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from . import advance, budget, chatgpt, cron, db, direct, documents, notify, papers, tenancy
from .models import Application, ApplicationEvent, Document, Job, Setting
from .settings_store import get_settings

router = APIRouter()
KEY = "extension"
PREFIX = "/api/ext/"
OUTCOMES = ("closed", "needs", "ready", "applied", "skipped", "error")


# ---------------- the key ----------------
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def token_user(header: str | None) -> int | None:
    """The account an "Authorization: Bearer jrx_<uid>_<random>" header belongs to, or None."""
    m = re.fullmatch(r"Bearer (jrx_(\d{1,9})_[A-Za-z0-9_-]{40,60})", header or "")
    if not m:
        return None
    uid = int(m[2])
    with tenancy.acting_as(uid), db.session_scope() as s:
        row = s.get(Setting, (uid, KEY))
        good = (row.value or {}).get("hash") if row else None
        if not good or not hmac.compare_digest(good, _hash(m[1])):
            return None
        if uid != tenancy.OWNER:
            from .models import User
            u = s.get(User, uid)
            if u is None or u.disabled:
                return None
    return uid


@router.get("/api/extension")
def status():
    with db.session_scope() as s:
        row = s.get(Setting, (tenancy.current(), KEY))
        return {"connected": bool(row and row.value.get("hash")), "since": row.value.get("since") if row else None,
                "transcript": papers.allowed(s), "has_transcript": papers._transcript(s) is not None}


@router.post("/api/extension/key")
def new_key():
    """Shown once. Replaces any earlier key."""
    uid = tenancy.current()
    token = f"jrx_{uid}_{pysecrets.token_urlsafe(32)}"
    with db.session_scope() as s:
        row = s.get(Setting, (uid, KEY))
        value = {"hash": _hash(token), "since": datetime.now(timezone.utc).isoformat()}
        if row:
            value["scope"] = _scope(row.value)
            row.value = {**value, "transcript": bool((row.value or {}).get("transcript"))}
        else:
            s.add(Setting(user_id=uid, key=KEY, value=value))
    return {"key": token}


@router.delete("/api/extension/key")
def drop_key():
    with db.session_scope() as s:
        row = s.get(Setting, (tenancy.current(), KEY))
        if row:
            row.value = {"scope": _scope(row.value)}  # revoke access and transcript consent
    return {"connected": False}


# ---------------- the queue ----------------
def _scope(value):
    # A non-secret account identifier remains stable across extension key rotations.
    return value.get("scope") or _hash("scope:" + value.get("hash", pysecrets.token_hex(32)))


def _iso(d):
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).isoformat() if d else None


def _row(j: Job) -> dict:
    url = j.direct_url or j.apply_url
    first = min(j.sources, key=lambda src: src.id, default=None)
    key = first.source_key if first else ""
    source = "GitHub" if key.startswith("github:") else "LinkedIn" if key == "theirstack:linkedin" else None
    return {"source": source, "id": j.id, "title": j.title, "company": j.company.name, "locations": j.locations or [], "url": url, "board": direct.is_board(url),
            "site": direct.host(url).removeprefix("www."), "relevance": j.relevance, "eligibility": j.eligibility, "deadline": j.deadline,
            "posted_at": _iso(j.posted_at), "international": j.international, "state": j.auto_state, "note": j.auto_note, "at": _iso(j.auto_at),
            "resume_id": j.auto_resume_id}


@router.get(PREFIX + "me")
def me():
    from . import runtime
    with db.session_scope() as s:
        row = s.get(Setting, (tenancy.current(), KEY))
        if not row or not row.value.get("hash"):
            raise HTTPException(401, "Reconnect Job Radar")
        fingerprint = _hash("pair:" + row.value["hash"])
        scope = _scope(row.value)
    return {"ok": True, "sheet_times": _sheet_times(), "pair": fingerprint, "scope": scope, "writer": runtime.mac_writer()}


def _sheet_times() -> list[str]:
    with db.session_scope() as s:
        st = get_settings(s)
        return st["sheet_sync"]["times"] if st.get("public_sheet", True) else []


def to_apply(now: datetime) -> list:
    """The one rule for what is still to apply to: the extension's list and Job Radar's "To apply" tab both use it."""
    busy = select(Application.job_id).where(or_(Application.applied_at.is_not(None), Application.archived.is_(True),
                                                Application.stage.not_in(["Saved", "Preparing", "Ready to apply"])))
    # No age limit here: a job stays until the person acts on it, and the extension's own filter picks the period.
    return [Job.dismissed.is_(False), Job.status == "open", Job.eligibility.in_(["ok", "unclear"]), Job.apply_url.is_not(None),
            Job.id.not_in(busy), or_(Job.auto_state.is_(None), Job.auto_state.in_(["needs", "ready", "error"])),
            or_(Job.deadline.is_(None), Job.deadline >= now.date().isoformat())]


def listed(now: datetime):
    return select(Job).where(*to_apply(now))


@router.get(PREFIX + "queue")
def queue(limit: int = 60, abroad: bool = False, order: str = "best"):
    """Open jobs that fit, aren't applied to, and weren't already finished or set aside. Canada first, best match first;
    order=newest puts the latest posted first (by when it was found, if no date is given), so a long list never leaves out a fresh job."""
    with db.session_scope() as s:
        stmt = listed(datetime.now(timezone.utc))
        if not abroad:
            stmt = stmt.where(Job.international.is_(False))
        newest = [func.coalesce(Job.posted_at, Job.first_seen_at).desc()] if order == "newest" else []
        rows = s.execute(stmt.order_by(*newest, Job.international, (Job.eligibility == "ok").desc(), Job.relevance.desc().nulls_last(),
                                       Job.first_seen_at.desc()).limit(max(1, min(limit, 5000)))).scalars().all()
        by_job, texs = _with_resume(s, [j.id for j in rows], [j.auto_resume_id for j in rows if j.auto_resume_id])
        return {"jobs": [dict(_row(j), built=j.id in by_job or j.auto_resume_id in texs) for j in rows]}


@router.get(PREFIX + "report")
def report(days: int = 7):
    """What the extension did lately: links that were closed or broken, forms waiting, applications sent."""
    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 60)))
    with db.session_scope() as s:
        rows = s.execute(select(Job).where(Job.auto_state.is_not(None), Job.auto_at >= since).order_by(Job.auto_at.desc()).limit(300)).scalars().all()
        return {"jobs": [_row(j) for j in rows]}


def _job(s, job_id: int) -> Job:
    j = s.get(Job, job_id)
    if not j:
        raise HTTPException(404, "That job isn't in Job Radar any more.")
    return j


class JobIn(BaseModel):
    job_id: int


@router.post(PREFIX + "resolve")
def resolve(body: JobIn):
    """Where to go for this job. For a job board's link, look for the employer's own posting first."""
    with db.session_scope() as s:
        j = _job(s, body.job_id)
        url, company, title, locs, jd = j.direct_url or j.apply_url, j.company.name, j.title, list(j.locations or []), j.description or ""
    if direct.is_board(url):
        hit = direct.find(company, title, locs)
        if hit and hit.get("url") and not direct.is_board(hit["url"]):
            url, jd = hit["url"], hit.get("jd") or jd
            with db.session_scope() as s:
                j = _job(s, body.job_id)
                j.direct_url = url
                if len(jd) > len(j.description or ""):
                    j.description = jd[:20000]
    return {"url": url, "board": direct.is_board(url), "site": direct.host(url).removeprefix("www."), "jd": jd if len(jd) >= 600 else ""}


# ---------------- resumes ----------------
class ResumeIn(BaseModel):
    job_id: int
    jd: str = Field(default="", max_length=60000)
    task_id: str | None = None
    fresh: bool = False
    ahead: bool = False  # nobody is waiting for it: never pay for the faster mode


def _built(s, job_id: int) -> tuple[Document | None, Document | None]:
    """The newest one-page resume made for this job in Resume Studio, your hand edits included: (tex, pdf)."""
    from sqlalchemy.orm import aliased
    tex = aliased(Document)
    stmt = select(tex, Document).join(tex, tex.id == Document.meta["tex_doc_id"].as_integer()).where(
        Document.kind == "resume", tex.kind == "resume_tex", tex.meta["job_id"].as_integer() == job_id,
        Document.meta["checks"]["pages"].as_integer() == 1).order_by(Document.id.desc()).limit(1)
    row = s.execute(stmt).first()
    if row:
        return row
    j = s.get(Job, job_id)
    source = s.get(Document, j.auto_resume_id) if j and j.auto_resume_id else None
    if not source or source.kind != "resume_tex" or (source.meta or {}).get("job_id") not in (None, job_id):
        return None, None
    pdf = s.scalar(select(Document).where(Document.kind == "resume", Document.meta["tex_doc_id"].as_integer() == source.id,
                                         Document.meta["checks"]["pages"].as_integer() == 1).order_by(Document.id.desc()))
    return (source, pdf) if pdf else (None, None)


def _with_resume(s, ids=None, legacy=()) -> tuple[set[int], set[int]]:
    from sqlalchemy.orm import aliased
    tex = aliased(Document)
    job = tex.meta["job_id"].as_integer()
    stmt = select(job, tex.id).join_from(Document, tex, tex.id == Document.meta["tex_doc_id"].as_integer()).where(
        Document.kind == "resume", tex.kind == "resume_tex", Document.meta["checks"]["pages"].as_integer() == 1)
    if ids is not None:
        stmt = stmt.where(or_(job.in_(ids), job.is_(None) & tex.id.in_(legacy)))
    rows = s.execute(stmt).all()
    return {j for j, _ in rows if j}, {t for _, t in rows}


@router.post(PREFIX + "resume")
def resume(body: ResumeIn):
    """The tailored resume for this job: the one already built for it, else a new one (this uses your AI budget)."""
    from .routes_studio import TailorIn, tailor_new

    with db.session_scope() as s:
        j = _job(s, body.job_id)
        company, title, url = j.company.name, j.title, j.direct_url or j.apply_url or ""
        if not body.fresh:
            tex, pdf = _built(s, j.id)
            if pdf:
                tex.meta = {**tex.meta, "job_id": j.id}
                j.auto_resume_id = tex.id
                return {"tex_doc_id": tex.id, "pdf_doc_id": pdf.id, "name": (asked := papers.wanted(s, pdf))["file"], "reused": True, "papers": asked}
        jd = body.jd.strip() if len(body.jd.strip()) >= 300 else (j.description or "").strip()
        if len(jd) > len(j.description or ""):
            j.description = jd[:20000]
    try:
        out = tailor_new(TailorIn(jd=jd, company=company, title=title, url=url, job_id=body.job_id, task_id=body.task_id, fast=False if body.ahead else None))
    except HTTPException as e:
        if isinstance(e.__cause__, (budget.BudgetExceeded, budget.NeedsConfirmation)):  # tells the extension to stop the whole run
            if not body.ahead and not body.fresh and len(jd) >= 300 and chatgpt.refuses():  # only your Mac can write it: hand it over
                advance.ask(body.job_id)
                raise HTTPException(402, {"waiting": True, "message": "Your description is saved. Your Mac writes this resume, as soon as Job Radar is running there."}) from e
            raise HTTPException(402, str(e.__cause__)) from e
        raise
    if not out.get("pdf_doc_id") or (out.get("checks") or {}).get("pages") != 1:
        raise HTTPException(422, "The resume didn't come out as one clean page. Open it in Resume Studio.")
    with db.session_scope() as s:
        _job(s, body.job_id).auto_resume_id = out["tex_doc_id"]
        pdf = s.get(Document, out["pdf_doc_id"])
        asked = papers.wanted(s, pdf)
        name = asked["file"]
    return {"tex_doc_id": out["tex_doc_id"], "pdf_doc_id": out["pdf_doc_id"], "name": name, "reused": False, "papers": asked,
            "cost": (out.get("run") or {}).get("cost"), "missing": out.get("missing", [])[:8]}


@router.get(PREFIX + "asked/{job_id}")
def asked(job_id: int):
    """How a resume that was handed to your Mac is doing: waiting, building, ready or failed."""
    with db.session_scope() as s:
        j = _job(s, job_id)
        state = {advance.ASKED: "waiting", advance.LETTER: "waiting", advance.MAKING: "building", advance.BUILDING: "building"}.get(j.ahead_note or "")
        return {"state": state or ("ready" if _built(s, j.id)[1] else "failed")}


_REF = re.compile(r"(?:^|[_/=])((?:JR|REQ|R)[-_]?\d{5,})(?!\d)", re.I)


def _refs(s, texs) -> dict[int, str]:
    """{job id: the employer's own number for the posting}, which tells apart two jobs with the same title."""
    ids = {t.meta.get("job_id") for t in texs if (t.meta or {}).get("job_id")}
    rows = s.execute(select(Job.id, Job.direct_url, Job.apply_url).where(Job.id.in_(ids))) if ids else []
    return {i: m[1] for i, *urls in rows if (m := next((m for u in urls if (m := _REF.search(u or ""))), None))}


@router.get(PREFIX + "resumes")
def resumes():
    """Every one-page resume Resume Studio has built, newest version per job. Names only; the files come one at a time."""
    with db.session_scope() as s:
        texs = {d.id: d for d in s.execute(select(Document).where(Document.kind == "resume_tex")).scalars()}
        out, seen, names, refs = [], set(), papers.upload_names(s), _refs(s, texs.values())
        for pdf in s.execute(select(Document).where(Document.kind == "resume").order_by(Document.id.desc()).limit(600)).scalars():
            m = pdf.meta or {}
            tex = texs.get(m.get("tex_doc_id"))
            if not tex or (m.get("checks") or {}).get("pages") != 1:
                continue
            t = tex.meta or {}
            company, title = t.get("company") or "", t.get("title") or ""
            key = (company.lower().strip(), title.lower().strip(), t.get("job_id") or "") if company or title else pdf.name.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append({"id": pdf.id, "name": f"{names.get(tex.id) or tex.name.removesuffix('.tex')}.pdf", "ref": refs.get(t.get("job_id")) or "", "company": company, "title": title, "job_id": t.get("job_id"), "at": _iso(pdf.created_at)})
        return {"resumes": out}


@router.get(PREFIX + "resume/{doc_id}")
def resume_file(doc_id: int):
    with db.session_scope() as s:
        d = s.get(Document, doc_id)
        if not d or d.kind != "resume" or not (d.meta or {}).get("tex_doc_id"):  # only resumes Resume Studio built
            raise HTTPException(404)
        return Response(documents.read(d), media_type="application/pdf", headers={"Cache-Control": "no-store"})


# ---------------- what happened ----------------
class OutcomeIn(BaseModel):
    job_id: int
    outcome: str
    note: str = Field(default="", max_length=300)
    pdf_doc_id: int | None = Field(default=None, gt=0)


@router.post(PREFIX + "outcome")
def outcome(body: OutcomeIn):
    """Note how a job went. "closed" only marks it for the report: the posting itself stays until you decide.
    "applied" is sent after you submitted the form yourself; it records the application with the exact resume used.
    "not_sent" takes that back, when a job was marked as applied by mistake, and puts it on the list again."""
    if body.outcome == "not_sent":
        return _not_sent(body.job_id)
    if body.outcome not in OUTCOMES:
        raise HTTPException(400, "Unknown outcome")
    now = datetime.now(timezone.utc)
    with db.session_scope() as s:
        j = s.get(Job, body.job_id, with_for_update=True)
        if j is None:
            raise HTTPException(404)
        if j.auto_state == "applied" and body.outcome != "applied":
            raise HTTPException(409, "Already applied. Use the explicit undo action.")
        if body.outcome == "applied":
            from .main import _app_for
            a = _app_for(s, j.id, "Applied")
            if a.applied_at or a.stage not in ("Saved", "Preparing", "Ready to apply", "Applied"):
                j.auto_state = "applied"
                return {"ok": True}
            pdf = s.get(Document, body.pdf_doc_id) if body.pdf_doc_id else None
            if body.pdf_doc_id and (not pdf or pdf.kind != "resume"):
                raise HTTPException(409, "Resume unavailable.")
            if pdf is None and "pdf_doc_id" not in body.model_fields_set and j.auto_resume_id:
                pdf = s.scalar(select(Document).where(Document.kind == "resume", Document.meta["tex_doc_id"].as_integer() == j.auto_resume_id).order_by(Document.id.desc()))
            if pdf:
                tid = (pdf.meta or {}).get("tex_doc_id")
                tex = s.get(Document, tid) if tid else None
                if not tex or tex.kind != "resume_tex" or (tex.meta or {}).get("job_id") != j.id or any(d.application_id not in (None, a.id) for d in (pdf, tex)):
                    raise HTTPException(409, "The attached resume belongs to another job.")
                a.resume_version_id, a.jd_snapshot = pdf.id, a.jd_snapshot or tex.meta.get("jd")
                for d in (tex, pdf):
                    d.application_id, d.status = a.id, "submitted"
                packet = [{"id": d.id, "name": d.name, "sha256": d.sha256} for d in (tex, pdf)]
                s.add(ApplicationEvent(application_id=a.id, kind="submitted_packet", detail={"documents": packet, "via": "extension"}))
            a.stage, a.applied_at, a.updated_at = "Applied", now, now
            s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Applied"}))
        j.auto_state, j.auto_note, j.auto_at = body.outcome, body.note or None, now
        if body.outcome == "closed":
            j.last_checked_at, j.check_result = now, "maybe_closed"
    return {"ok": True}


def _not_sent(job_id: int):
    with db.session_scope() as s:
        j = _job(s, job_id)
        a = s.execute(select(Application).where(Application.job_id == job_id)).scalar_one_or_none()
        if a is not None:
            if a.stage not in ("Saved", "Preparing", "Ready to apply", "Applied"):
                raise HTTPException(409, f"Job Radar has this application under {a.stage}. Change it on the Pipeline page first.")
            a.resume_version_id = None
            a.stage, a.applied_at, a.updated_at = "Saved", None, datetime.now(timezone.utc)
            for d in s.execute(select(Document).where(Document.application_id == a.id, Document.status == "submitted")).scalars():
                d.status = "draft"  # it was never sent, so it isn't a record of anything
            s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Saved", "by": "extension"}))
        j.auto_state = j.auto_note = j.auto_at = None
    return {"ok": True}


class SummaryIn(BaseModel):
    run: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")


@router.post(PREFIX + "summary")
def summary(body: SummaryIn):
    """End of a run: one Discord message with the closed or broken links and what is waiting."""
    since = datetime.now(timezone.utc) - timedelta(hours=12)
    with db.session_scope() as s:
        rows = s.execute(select(Job).where(Job.auto_at >= since, Job.auto_state.is_not(None)).order_by(Job.auto_at.desc())).scalars().all()
        by = {o: [j for j in rows if j.auto_state == o] for o in OUTCOMES}
        lines = [f"**Apply run** — {len(by['ready'])} ready to submit, {len(by['needs'])} need you, {len(by['applied'])} applied, "
                 f"{len(by['closed'])} closed, {len(by['error'])} not working"]
        lines += [f"🚪 Closed: {j.title} — {j.company.name}" for j in by["closed"][:12]]
        lines += [f"⚠️ Not working: {j.title} — {j.company.name} ({j.auto_note or 'no details'})" for j in by["error"][:8]]
        if rows:
            notify.queue(s, get_settings(s), "system", f"apply-run:{body.run}", "\n".join(lines))
    with db.session_scope() as s:
        notify.deliver_due(s)
    return {k: len(v) for k, v in by.items()}


@router.post(PREFIX + "sync-sheets")
def sync_sheets(force: bool = False):
    """Called at the sync times while the browser is open; the hourly cloud timer covers the times it isn't."""
    r = cron.sheets_due(force=force)
    return {"ran": bool(r), "new": (r or {}).get("new", 0), "status": (r or {}).get("status", "not due")}
