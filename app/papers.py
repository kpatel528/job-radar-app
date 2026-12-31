"""The papers a posting asks for next to the resume: a cover letter, a transcript, or all of them in one PDF.

The extension asks for these for a resume Resume Studio built. The transcript goes only to an extension whose owner switched
that on in Settings, is never sent to the AI, and is never stored in a second copy: a joined PDF is made when it is asked for.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import select

from . import bank, budget, chatgpt, db, documents, quick_tailor, tailor, tenancy, writer
from .models import Document, Job, Setting
from .settings_store import get_settings

router = APIRouter()
KEY = "extension"          # the extension's own row in the settings table; "transcript": True lets it fetch the transcript
PREFIX = "/api/ext/papers/"
PARTS = ("letter", "resume", "transcript")  # the order they are joined in, which is how postings list them

_WHAT = {"letter": re.compile(r"\bcover(ing)? letters?\b|lettre de (motivation|presentation|présentation)", re.I),
         "transcript": re.compile(r"\btranscripts?\b|relev[ée]s? de notes", re.I)}
_ASKS = re.compile(r"\b(submit|include|attach|provide|upload|send|require[ds]?|must|appl(y|ying|ication|ications)|considered|documents?|copy of|along with|together with|needed)\b|soumettre|joindre|fournir", re.I)
_NOT = re.compile(r"\boptional|if you (choose|want|wish|like|prefer|decide)\b[^.]{0,30}(submit|include|attach|add|send)|not (be )?(required|necessary|needed|mandatory)|\bno (need|cover)|upon request|on request|if (selected|successful|hired|requested|applicable|available)|"
                  r"(may|might|could|will) be (asked|required|requested)|encouraged|(selected|successful|shortlisted) (candidates?|applicants?)|(after|before|during|at) (the |an? )?(interview|offer|hiring)|facultati", re.I)
_ONE = re.compile(r"\b(one|1|single|combined|same)\s+(\(1\)\s+)?(\w+\s+){0,2}(pdf|document|file|attachment)\b|"
                  r"(merge|combine|paste)[^.]{0,60}\binto\b|un seul (document|fichier|pdf)", re.I)
_OPENS = re.compile(r"(document|submit|include|provide|require|application|apply)[^.]{0,80}:\W*$", re.I)


def asks(text: str | None) -> dict:
    """{letter, transcript, one}: what the posting says you must send with your resume, and whether it wants a single file."""
    out, listing = {"letter": False, "transcript": False, "one": False}, 0
    for line in (text or "").splitlines():
        plain = re.sub(r"[*_#`]+", "", line).strip()
        if not plain:
            continue
        listing = 8 if _OPENS.search(plain) else listing - 1
        for part in re.split(r"(?<=[.!?;])\s+", plain):
            found = [k for k, rx in _WHAT.items() if rx.search(part)]
            if not found or _NOT.search(part):
                continue
            short = len(part) < 90 and (listing > 0 or re.search(r"\b(resume|résumé|cv)\b", part, re.I))
            if not (_ASKS.search(part) or short):
                continue
            for k in found:
                out[k] = True
            out["one"] = out["one"] or bool(_ONE.search(part))
    return out


def _source(s, pdf: Document) -> tuple[Document, dict, Job | None]:
    tex = s.get(Document, (pdf.meta or {}).get("tex_doc_id") or 0)
    if tex is None:
        raise HTTPException(404)
    meta = tex.meta or {}
    return tex, meta, s.get(Job, meta["job_id"]) if meta.get("job_id") else None


def upload_names(s) -> dict[int, str]:
    """{.tex id: file name, without .pdf} for every built resume. Older ones were all called "..._SWE", so the name is made from
    the job each was built for, and two jobs with the same title at one company get a number. A resume keeps its name."""
    col = Document.meta
    rows = s.execute(select(Document.id, col["company"].as_string(), col["title"].as_string(), col["job_id"].as_string())
                     .where(Document.kind == "resume_tex").order_by(Document.id)).all()
    person, taken, out = bank.load().get("contact", {}).get("name", ""), {}, {}
    for i, company, title, job in rows:
        name = quick_tailor.short_name(person, company or "", title or "")
        jobs = taken.setdefault(name, [])
        who = str(job) if job else f"{company}|{title}"
        if who not in jobs:
            jobs.append(who)
        n = jobs.index(who)
        out[i] = f"{name[:29]}_{n + 1}" if n else name
    return out


def _letter_name(stem: str) -> str:
    return f"CoverLetter_{stem.partition('_')[2] or stem}.pdf"


_WORDY = {"excel", "go", "spring", "express", "react", "rest", "swift", "rust", "flask", "git", "bash"}  # also everyday words: only counted when written as a name


def _mentions(jd: str, skill: str) -> bool:
    core = re.sub(r"s$", "", skill) if len(skill) > 4 else skill
    exact = len(skill) <= 2 or skill.lower() in _WORDY
    return bool(re.search(rf"(?<![\w+#&]){re.escape(core)}s?(?![\w+#&])", jd, 0 if exact else re.I))


def skills(tex: str, jd: str = "") -> list[str]:
    """The skills printed on a resume, those the posting names first. Nothing is added from the posting."""
    m = re.search(r"\\section\*?\{[^}]*skills[^}]*\}(.*?)(?=\\section|\\end\{document\}|\Z)", tex, re.S | re.I)
    if not m:
        return []
    body = re.sub(r"(?<!\\)%.*", "", m[1])
    main, inner = [], []
    for part in re.split(r"\\textbf\{[^}]*:\s*\}\s*:?|\\textbf\{[^}]*\}\s*:", body)[1:]:
        line = re.split(r"\}\s*\}|\\end\{|\\\\|\n\s*\n", part)[0]
        line = re.sub(r"\\([&%#_$])", r"\1", re.sub(r"\\text(?:bf|it)\{([^}]*)\}", r"\1", line))
        for item in re.split(r"[,;](?![^(]*\))", " ".join(line.split())):
            name, _, extra = item.partition("(")  # "SQL (PostgreSQL, MS SQL Server)" is three skills
            main.append(name)
            inner += extra.rstrip(") ").split(",")
    out: dict[str, str] = {}
    for x in [*main, *inner]:
        x = x.strip(" .")
        if x and len(x) <= 40 and not re.search(r"[\\{}]", x):
            out.setdefault(x.lower(), x)
    return sorted(out.values(), key=lambda x: not _mentions(jd, x))


def _resume(s, doc_id: int) -> Document:
    d = s.get(Document, doc_id)
    if not d or d.kind != "resume" or not (d.meta or {}).get("tex_doc_id"):  # only resumes Resume Studio built
        raise HTTPException(404)
    return d


def allowed(s) -> bool:
    row = s.get(Setting, (tenancy.current(), KEY))
    return bool(row and (row.value or {}).get("transcript"))


def _transcript(s) -> Document | None:
    return next((d for d in s.execute(select(Document).where(Document.kind == "transcript").order_by(Document.id.desc())).scalars() if d.name.lower().endswith(".pdf")), None)


def _letter(s, tex: Document, job: Job | None) -> Document | None:
    """The newest letter for this job that is one clean page and says nothing your facts don't."""
    for d in s.execute(select(Document).where(Document.kind == "cover_letter").order_by(Document.id.desc()).limit(300)).scalars():
        m = d.meta or {}
        mine = m.get("tex_doc_id") == tex.id or (job is not None and m.get("job_id") == job.id)
        if mine and d.name.lower().endswith(".pdf") and not m.get("claim_problems") and (m.get("checks") or {}).get("pages") == 1:
            return d
    return None


def wanted(s, pdf: Document) -> dict:
    """What this resume's posting asks for, and which of it is ready."""
    tex, meta, job = _source(s, pdf)
    jd = max([meta.get("jd") or "", (job.description or "") if job else ""], key=len)
    a = asks(jd)
    letter = _letter(s, tex, job)
    has = _transcript(s) is not None
    stem = upload_names(s).get(tex.id) or Path(pdf.name).stem
    return {"asks": a, "letter": {"id": letter.id, "name": _letter_name(stem)} if letter else None,
            "transcript": "none" if not has else "ready" if allowed(s) else "off", "name": f"{stem}_Application.pdf", "file": f"{stem}.pdf",
            "skills": skills(documents.read(tex).decode("utf-8", "replace"), jd)}


@router.get(PREFIX + "{doc_id}")
def papers(doc_id: int):
    with db.session_scope() as s:
        return wanted(s, _resume(s, doc_id))


@router.post(PREFIX + "{doc_id}/cover-letter")
def make_letter(doc_id: int):
    """The cover letter for this resume's job: the one already written, else a new one from your saved facts (this uses your AI budget)."""
    with db.session_scope() as s:
        tex, meta, job = _source(s, _resume(s, doc_id))
        d, name = _letter(s, tex, job), _letter_name(upload_names(s).get(tex.id) or "Resume")
        if d:
            return {"id": d.id, "name": name, "reused": True}
        try:
            d = tailor.build_cover_letter(s, get_settings(s), job.id if job else None, source=meta, tex_doc_id=tex.id)
        except (budget.BudgetExceeded, budget.NeedsConfirmation) as e:
            if not job or chatgpt.here() or not chatgpt.refuses():
                raise HTTPException(402, str(e)) from e
            from . import advance
            jid = job.id
            s.rollback()
            advance.ask(jid, advance.LETTER)  # only your Mac can write it: hand it over
            raise HTTPException(402, {"waiting": True, "job": jid, "message": "Your Mac writes this cover letter, as soon as Job Radar is running there. Then try again."}) from e
        except writer.WriterUnavailable as e:
            raise HTTPException(400, str(e)) from e
        m = d.meta or {}
        out = {"id": d.id, "name": name, "reused": False}
        bad = m.get("claim_problems") or ([] if (m.get("checks") or {}).get("pages") == 1 else ["it isn't one clean page"])
    if bad:  # kept in Job Radar for you to read, never handed to a form
        raise HTTPException(422, f"The cover letter needs you to look at it first ({'; '.join(bad)[:160]}). It is with this job in Job Radar.")
    return out


@router.get(PREFIX + "{doc_id}/file")
def paper_file(doc_id: int, parts: str = "resume"):
    """The papers named in `parts`, joined into one PDF. One part comes as it is."""
    from pypdf import PdfReader, PdfWriter

    names = [p for p in PARTS if p in parts.split(",")]
    if not names or set(parts.split(",")) - set(PARTS):
        raise HTTPException(400, "Unknown document")
    with db.session_scope() as s:
        pdf = _resume(s, doc_id)
        tex, _, job = _source(s, pdf)
        if "transcript" in names and not allowed(s):
            raise HTTPException(403, "Switch on \"Let the extension attach my transcript\" in Job Radar, Settings, Extension.")
        docs = {"resume": pdf, "letter": _letter(s, tex, job) if "letter" in names else None, "transcript": _transcript(s) if "transcript" in names else None}
        for n in names:
            if docs[n] is None:
                raise HTTPException(404, "There is no cover letter for this job yet." if n == "letter" else "Add your transcript as a PDF on the Documents page in Job Radar.")
        files = [documents.read(docs[n]) for n in names]
    if len(files) > 1:
        w = PdfWriter()
        try:
            for b in files:
                for page in PdfReader(io.BytesIO(b)).pages:
                    w.add_page(page)
        except Exception as e:  # noqa: BLE001 - a locked or damaged PDF
            raise HTTPException(422, "One of these PDFs can't be joined. If your transcript is password-protected, upload an open copy.") from e
        buf = io.BytesIO()
        w.write(buf)
        files = [buf.getvalue()]
    return Response(files[0], media_type="application/pdf", headers={"Cache-Control": "no-store"})


class AllowIn(BaseModel):
    transcript: bool


@router.put("/api/extension/papers")
def allow(body: AllowIn):
    uid = tenancy.current()
    with db.session_scope() as s:
        row = s.get(Setting, (uid, KEY))
        if row:
            row.value = {**(row.value or {}), "transcript": body.transcript}
        else:
            s.add(Setting(user_id=uid, key=KEY, value={"transcript": body.transcript}))
    return {"transcript": body.transcript}
