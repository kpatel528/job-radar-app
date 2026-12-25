"""Resume Studio API: tailor from a job description, edit + recompile LaTeX, record "I applied", and edit Your facts."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from . import ai_models, budget, coach, db, documents, quick_tailor, tasks
from . import bank as B
from .models import Application, ApplicationEvent, Document, Job, Run
from .settings_store import get_settings

router = APIRouter()


def _err(e: Exception):
    raise HTTPException(400, str(e)) from e


# ---------------- tailoring ----------------
class TailorIn(BaseModel):
    jd: str
    company: str = ""
    title: str = ""
    url: str = ""
    job_id: int | None = None
    task_id: str | None = None
    model: str = ""


@router.post("/api/tailor")
def tailor_new(body: TailorIn):
    label = f"Tailoring: {(body.title or 'resume')[:60]}{' — ' + body.company[:40] if body.company else ''}"
    return tasks.run(body.task_id, "tailor", label, lambda: _tailor(body))


def _tailor(body: TailorIn):
    jd, company, title, url = body.jd, body.company, body.title, body.url
    with db.session_scope() as s:
        if body.job_id:
            j = s.get(Job, body.job_id)
            if j:
                jd = jd or j.description or ""
                company, title, url = company or j.company.name, title or j.title, url or (j.apply_url or "")
        try:
            out = quick_tailor.tailor(s, get_settings(s), jd, company, title, url, model=body.model)
        except (ValueError, budget.BudgetExceeded, budget.NeedsConfirmation) as e:
            _err(e)
        if body.job_id:
            d = s.get(Document, out["tex_doc_id"])
            d.meta = {**d.meta, "job_id": body.job_id}
        return out


@router.get("/api/tailor/models")
def tailor_models():
    with db.session_scope() as s:
        return {"models": ai_models.catalog(), "default": get_settings(s).get("tailor_model") or ai_models.DEFAULT}


class ModelIn(BaseModel):
    model: str


@router.put("/api/tailor/models/default")
def tailor_default_model(body: ModelIn):
    if body.model not in ai_models.BY_ID:
        raise HTTPException(400, "Unknown model")
    from .settings_store import update_settings
    with db.session_scope() as s:
        update_settings(s, {"tailor_model": body.model})
    return {"default": body.model}


@router.get("/api/tailor")
def tailor_history():
    with db.session_scope() as s:
        docs = s.execute(select(Document).where(Document.kind == "resume_tex").order_by(Document.id.desc()).limit(200)).scalars().all()
        replaced = {d.meta.get("previous") for d in docs if d.meta and d.meta.get("previous")}
        out = []
        for d in docs:
            if d.id in replaced:
                continue
            m = d.meta or {}
            a = s.get(Application, d.application_id) if d.application_id else None
            out.append({"tex_doc_id": d.id, "company": m.get("company", ""), "title": m.get("title", ""), "created": m.get("created") or d.created_at.isoformat(),
                        "pages": (m.get("checks") or {}).get("pages"), "compiled": (m.get("checks") or {}).get("compiled", False),
                        "status": d.status, "application_id": d.application_id, "stage": a.stage if a else None,
                        "applied_at": a.applied_at.isoformat() if a and a.applied_at else None,
                        "model": (m.get("run") or {}).get("model_label"), "cost": (m.get("run") or {}).get("cost")})
        return out


@router.get("/api/tailor/{tex_doc_id}")
def tailor_get(tex_doc_id: int):
    with db.session_scope() as s:
        d = s.get(Document, tex_doc_id)
        if not d or d.kind != "resume_tex":
            raise HTTPException(404)
        pdf = s.execute(select(Document).where(Document.kind == "resume").order_by(Document.id.desc())).scalars()
        pdf = next((p for p in pdf if (p.meta or {}).get("tex_doc_id") == d.id), None)
        out = quick_tailor.result(d, pdf)
        out["jd"] = (d.meta or {}).get("jd", "")
        return out


class TexIn(BaseModel):
    tex: str


@router.post("/api/tailor/{tex_doc_id}/compile")
def tailor_compile(tex_doc_id: int, body: TexIn):
    with db.session_scope() as s:
        try:
            return quick_tailor.recompile(s, get_settings(s), tex_doc_id, body.tex)
        except ValueError as e:
            _err(e)


class AppliedIn(BaseModel):
    url: str = ""
    company: str = ""
    title: str = ""


@router.post("/api/tailor/{tex_doc_id}/applied")
def tailor_applied(tex_doc_id: int, body: AppliedIn):
    """Record the application: the job (created from the pasted posting if it isn't in Job Radar yet), stage Applied,
    and this exact resume locked to it with its SHA-256 (it can't be edited afterwards)."""
    from .config import load_profile
    from .pipeline import apply_score, upsert
    from .sources.base import RawJob

    now = datetime.now(timezone.utc)
    with db.session_scope() as s:
        tex_doc = s.get(Document, tex_doc_id)
        if not tex_doc or tex_doc.kind != "resume_tex":
            raise HTTPException(404)
        m = dict(tex_doc.meta or {})
        company = (body.company or m.get("company") or "").strip()
        title = (body.title or m.get("title") or "").strip()
        url = (body.url or m.get("url") or "").strip() or None
        if not company or not title:
            raise HTTPException(400, "Add the company and job title first.")
        job = s.get(Job, m["job_id"]) if m.get("job_id") else None
        if job is None:
            run = Run(kind="quick-add", started_at=now, status="success", finished_at=now)
            s.add(run)
            s.flush()
            raw = RawJob(source_key="quick-add", source_job_id=url or f"{company}|{title}", company=company, title=title, url=url,
                         description=m.get("jd") or None, posted_at=now)
            job, _ = upsert(s, raw, run, False, None, now)
            apply_score(job, load_profile(), get_settings(s))
        a = s.execute(select(Application).where(Application.job_id == job.id)).scalar_one_or_none()
        if a is None:
            a = Application(job_id=job.id, stage="Applied")
            s.add(a)
            s.flush()
            s.add(ApplicationEvent(application_id=a.id, kind="created", detail={"stage": "Applied"}))
        elif a.stage != "Applied":
            a.stage = "Applied"
            s.add(ApplicationEvent(application_id=a.id, kind="stage", detail={"stage": "Applied"}))
        a.applied_at = a.applied_at or now
        a.jd_snapshot = a.jd_snapshot or m.get("jd")
        a.updated_at = now
        pdf = next((p for p in s.execute(select(Document).where(Document.kind == "resume")).scalars()
                    if (p.meta or {}).get("tex_doc_id") == tex_doc.id), None)
        locked = []
        for d in (tex_doc, pdf):
            if d is None:
                continue
            d.application_id, d.status = a.id, "submitted"
            locked.append({"id": d.id, "name": d.name, "sha256": d.sha256})
        if pdf:
            a.resume_version_id = pdf.id
        tex_doc.meta = {**m, "job_id": job.id}
        s.add(ApplicationEvent(application_id=a.id, kind="submitted_packet", detail={"documents": locked, "via": "resume studio"}))
        return {"application_id": a.id, "job_id": job.id, "stage": a.stage, "applied_at": a.applied_at.isoformat()}


@router.delete("/api/tailor/{tex_doc_id}")
def tailor_delete(tex_doc_id: int):
    with db.session_scope() as s:
        d = s.get(Document, tex_doc_id)
        if not d or d.kind != "resume_tex":
            raise HTTPException(404)
        if d.status == "submitted":
            raise HTTPException(400, "This resume was submitted with an application; it's kept as a record.")
        for p in list(s.execute(select(Document).where(Document.kind == "resume")).scalars()):
            if (p.meta or {}).get("tex_doc_id") == d.id:
                documents.remove(p)
                s.delete(p)
        documents.remove(d)
        s.delete(d)
        return {"ok": True}


# ---------------- Your facts ----------------
@router.get("/api/facts")
def facts_list():
    bk = B.load()
    out = []
    for e in bk["entries"]:
        vs = e.get("variants", [])
        out.append({"id": e["id"], "section": e["section"], "title": e["title"], "org": e.get("org", ""), "dates": e.get("dates", ""),
                    "subtitle": e.get("subtitle", ""), "note": e.get("note", ""),
                    "facts": [{"id": v["id"], "text": v["text"], "on": v.get("status") == "approved", "source": v.get("source", ""),
                               "note": v.get("note", "")} for v in vs]})
    return {"entries": out, "skills": bk.get("skills", {}), "website": bk["contact"].get("website", "")}


class WebsiteIn(BaseModel):
    website: str = ""


@router.put("/api/contact/website")
def website_save(body: WebsiteIn):
    """Your site, shown as a "Portfolio" link in the header of every new resume. Blank removes it."""
    url = body.website.strip()
    if url and not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    # the address goes straight into LaTeX, so only ordinary web-address characters are allowed
    if url and not re.fullmatch(r"https?://[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(/[A-Za-z0-9._~/-]*)?", url, re.I):
        raise HTTPException(400, "That doesn't look like a website address. Example: https://yourname.com/portfolio")
    bk = B.load()
    bk["contact"]["website"] = url
    B.save(bk)
    return {"website": url}


class FactIn(BaseModel):
    text: str | None = None
    on: bool | None = None
    source: str = ""  # "ai" when you confirmed a fact the AI wrote from your description


def _find(bk, entry_id, fact_id=None):
    e = next((e for e in bk["entries"] if e["id"] == entry_id), None)
    if e is None:
        raise HTTPException(404, "entry not found")
    if fact_id is None:
        return e, None
    v = next((v for v in e.get("variants", []) if v["id"] == fact_id), None)
    if v is None:
        raise HTTPException(404, "fact not found")
    return e, v


@router.patch("/api/facts/{entry_id}/{fact_id}")
def fact_patch(entry_id: str, fact_id: str, body: FactIn):
    bk = B.load()
    _, v = _find(bk, entry_id, fact_id)
    if body.text is not None and body.text.strip():
        v["text"] = body.text.strip()
        tag = " · AI wording, confirmed by you" if body.source == "ai" else " · edited by you"
        v["source"] = (v.get("source") or "").replace(" · edited by you", "").replace(" · AI wording, confirmed by you", "") + tag
    if body.on is not None:
        v["status"] = "approved" if body.on else "off"
    B.save(bk)
    return {"ok": True}


@router.post("/api/facts/{entry_id}")
def fact_add(entry_id: str, body: FactIn):
    if not (body.text or "").strip():
        raise HTTPException(400, "Write the fact first.")
    bk = B.load()
    e, _ = _find(bk, entry_id)
    vid = f"{e['id']}-u{len(e.get('variants', [])) + 1}"
    e.setdefault("variants", []).insert(0, {"id": vid, "text": body.text.strip(), "tags": B.tags_for(body.text), "status": "approved",
                                            "source": "written with AI from your description, confirmed by you" if body.source == "ai" else "added by you"})
    B.save(bk)
    return {"id": vid}


@router.delete("/api/facts/{entry_id}/{fact_id}")
def fact_delete(entry_id: str, fact_id: str):
    bk = B.load()
    e, v = _find(bk, entry_id, fact_id)
    e["variants"].remove(v)
    B.save(bk)
    return {"ok": True}


class EntryIn(BaseModel):
    section: str = "project"
    title: str
    org: str = ""
    dates: str = ""
    subtitle: str = ""


@router.post("/api/facts")
def entry_add(body: EntryIn):
    if body.section not in ("experience", "project"):
        raise HTTPException(400, "section must be experience or project")
    bk = B.load()
    eid = B.slug(body.title)
    if any(e["id"] == eid for e in bk["entries"]):
        raise HTTPException(400, "An entry with that title exists")
    bk["entries"].append({"id": eid, "section": body.section, "title": body.title.strip(), "location": body.org, "org": body.org,
                          "subtitle": body.subtitle, "dates": body.dates, "facts": [], "tech": [], "variants": []})
    B.save(bk)
    return {"id": eid}


# ---------------- grow your resume: gaps, project ideas, fact writer, stronger wording ----------------
class CoachIn(BaseModel):
    task_id: str | None = None
    model: str = ""
    terms: list[str] = []
    entry_id: str = ""
    description: str = ""
    jd: str = ""


def _coach(fn):
    with db.session_scope() as s:
        try:
            return fn(s, get_settings(s))
        except (ValueError, budget.BudgetExceeded, budget.NeedsConfirmation) as e:
            _err(e)


@router.get("/api/coach/gaps")
def coach_gaps():
    with db.session_scope() as s:
        return coach.gaps(s)


@router.get("/api/coach/ideas")
def coach_saved_ideas():
    with db.session_scope() as s:
        return coach.saved_ideas(s)


@router.post("/api/coach/ideas")
def coach_ideas(body: CoachIn):
    return tasks.run(body.task_id, "ideas", "Project ideas for your gaps",
                     lambda: _coach(lambda s, st: coach.ideas(s, st, body.terms, body.model)))


@router.post("/api/coach/write-facts")
def coach_write(body: CoachIn):
    return tasks.run(body.task_id, "facts_write", "Writing facts from your description",
                     lambda: _coach(lambda s, st: coach.write_facts(s, st, body.entry_id, body.description, body.model)))


@router.post("/api/coach/rewrite")
def coach_rewrite(body: CoachIn):
    return tasks.run(body.task_id, "facts_rewrite", "Suggesting stronger wording",
                     lambda: _coach(lambda s, st: coach.rewrite_facts(s, st, body.entry_id, body.jd, body.model)))
