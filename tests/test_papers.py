"""The cover letter and transcript a posting asks for, handed to the browser extension."""
from __future__ import annotations

import io

import pytest
from pypdf import PdfReader, PdfWriter
from sqlalchemy import func, select

from app import db, documents, geo, papers, tailor
from app.models import Application, Document, Job
from tests.test_autopilot import _job, client, ext  # noqa: F401

ONE_PDF = "**To be considered, you must submit your cover letter, resume and unofficial transcript in ONE PDF document**"


def _pdf(width: int) -> bytes:
    w, b = PdfWriter(), io.BytesIO()
    w.add_blank_page(width=width, height=100)
    w.write(b)
    return b.getvalue()


@pytest.mark.parametrize(("text", "want"), [
    (ONE_PDF, "LT1"),
    ("Please submit your Resume & Transcript in **ONE** PDF file attached in the resume attachment section", "T1"),
    ("Required Documents:\nResume and Academic Transcripts (unofficial transcripts are acceptable) in one PDF document", "T1"),
    ("Please add (copy and paste) your transcript into your resume document and submit as a PDF", "T1"),
    ("To apply for this opportunity, please submit your cover letter, resume and an unofficial copy of your academic transcript", "LT"),
    ("Please provide a copy of your transcript with your application", "T"),
    ("How to apply, please include:\n- Resume\n- Cover letter\n- Transcript", "LT"),
    ("A cover letter is optional. Tell us about yourself.", ""),
    ("Successful candidates must provide official transcripts before their first day.", ""),
    ("Transcripts may be requested during the interview.", ""),
    ("Phantom may use AI tools for transcription and note-taking. Perform transcription of recorded interviews.", ""),
    ("Predict single-cell transcriptomic responses. Submit one document per experiment.", ""),
    ("Resume required. No cover letter needed.", ""),
    ("If you choose to submit a cover letter, we would love to learn more about you.", ""),
    ("", ""),
])
def test_what_a_posting_asks_for(text, want):
    a = papers.asks(text)
    assert ("L" if a["letter"] else "") + ("T" if a["transcript"] else "") + ("1" if a["one"] else "") == want


@pytest.fixture()
def built(ext):  # noqa: F811
    jid = _job()
    with db.session_scope() as s:
        meta = {"company": "Acme", "title": "Data Analyst Intern", "job_id": jid, "jd": ONE_PDF}
        tex = documents.store(s, "resume_tex", "a.tex", b"tex", meta=meta)
        pdf = documents.store(s, "resume", "PriyaMehta_Acme.pdf", _pdf(200), meta={"tex_doc_id": tex.id, "checks": {"pages": 1}})
        documents.store(s, "transcript", "t.pdf", _pdf(300))
        return ext, jid, tex.id, pdf.id


def _letter(tex_id, **meta):
    with db.session_scope() as s:
        return documents.store(s, "cover_letter", "Cover_Letter_Acme.pdf", _pdf(100), meta={"tex_doc_id": tex_id, "checks": {"pages": 1}, **meta}).id


def test_the_transcript_stays_private_until_you_allow_it(built):
    c, _, _, pdf = built
    assert c.get(f"/api/ext/papers/{pdf}").json()["transcript"] == "off"
    assert c.get(f"/api/ext/papers/{pdf}/file?parts=resume,transcript").status_code == 403
    assert c.get(f"/api/ext/papers/{pdf}/file?parts=transcript").status_code == 403


def test_joined_in_the_order_the_posting_lists_them_and_never_stored_twice(built):
    c, _, tex, pdf = built
    papers.allow(papers.AllowIn(transcript=True))
    got = c.get(f"/api/ext/papers/{pdf}").json()
    assert got == {"asks": {"letter": True, "transcript": True, "one": True}, "letter": None, "transcript": "ready", "name": "Acme_DataAnalyst_Application.pdf", "file": "Acme_DataAnalyst.pdf", "skills": []}
    assert c.get(f"/api/ext/papers/{pdf}/file?parts=letter,resume").status_code == 404
    _letter(tex)
    with db.session_scope() as s:
        before = s.scalar(select(func.count(Document.id)))
    r = c.get(f"/api/ext/papers/{pdf}/file?parts=transcript,resume,letter")
    assert [int(p.mediabox.width) for p in PdfReader(io.BytesIO(r.content)).pages] == [100, 200, 300] and r.headers["cache-control"] == "no-store"
    with db.session_scope() as s:
        assert s.scalar(select(func.count(Document.id))) == before


def test_only_these_papers_for_studio_resumes(built):
    c, _, tex, pdf = built
    papers.allow(papers.AllowIn(transcript=True))
    with db.session_scope() as s:
        other = documents.store(s, "certificate", "c.pdf", _pdf(9)).id
        t = s.execute(select(Document.id).where(Document.kind == "transcript")).scalar_one()
    for i in (other, t, tex, 99999):
        assert c.get(f"/api/ext/papers/{i}").status_code == 404 and c.get(f"/api/ext/papers/{i}/file?parts=resume").status_code == 404
    assert c.get(f"/api/ext/papers/{pdf}/file?parts=certificate").status_code == 400


def test_a_new_key_keeps_the_choice_and_disconnecting_ends_it(built):
    from app import autopilot
    papers.allow(papers.AllowIn(transcript=True))
    autopilot.new_key()
    assert autopilot.status()["transcript"] is True
    autopilot.drop_key()
    assert autopilot.status()["transcript"] is False


def _fake_letter(monkeypatch, *drafts):
    seen = []

    def generate(s, settings, system, user, schema, task, **kw):
        seen.append(user)
        return {"paragraphs": [drafts[min(len(seen), len(drafts)) - 1]], "facts_used": []}

    def compile_tex(tex, out):
        out.write_bytes(_pdf(100))
        return True, "ok"
    monkeypatch.setattr(tailor.writer, "generate", generate)
    monkeypatch.setattr(tailor.latex, "compile_tex", compile_tex)
    return seen


def test_a_letter_is_written_once_and_never_sees_the_transcript(built, monkeypatch):
    c, jid, _, pdf = built
    seen = _fake_letter(monkeypatch, "I would like to join your team.")
    a = c.post(f"/api/ext/papers/{pdf}/cover-letter").json()
    b = c.post(f"/api/ext/papers/{pdf}/cover-letter").json()
    assert a["id"] == b["id"] and b["reused"] and len(seen) == 1 and "%PDF" not in seen[0]
    with db.session_scope() as s:
        assert s.get(Document, a["id"]).application_id == s.execute(select(Application.id).where(Application.job_id == jid)).scalar_one()


def test_a_letter_with_a_made_up_claim_is_rewritten_or_held_back(built, monkeypatch):
    c, _, _, pdf = built
    seen = _fake_letter(monkeypatch, "I raised sales by 987%.", "I would like to join your team.")
    assert c.post(f"/api/ext/papers/{pdf}/cover-letter").status_code == 200 and len(seen) == 2 and "987" in seen[1]


def test_a_letter_that_still_claims_too_much_is_never_attached(built, monkeypatch):
    c, _, _, pdf = built
    _fake_letter(monkeypatch, "I raised sales by 987%.")
    r = c.post(f"/api/ext/papers/{pdf}/cover-letter")
    assert r.status_code == 422 and "look at it first" in r.json()["detail"]
    assert c.get(f"/api/ext/papers/{pdf}").json()["letter"] is None


@pytest.mark.parametrize("listed,town", [
    ("YNG, Canada", ""), ("FCP, Canada", ""), ("Remote, Canada", ""), ("Remote in USA", ""), ("Cottage Grove, WI 53527, United States", ""), ("", ""),
    ("Toronto, ON, CAN", "Toronto, ON"), ("Toronto, ON (100 King St W)", "Toronto, ON"), ("Saint-Hubert, QC J3Y 8Z8", "Saint-Hubert, QC"),
    ("CAN, Ontario, Toronto, 200 Bloor Street East", "Toronto, ON"), ("RBC CENTRE, 155 WELLINGTON ST W:TORONTO", "Toronto"), ("Toronto or Winnipeg, MB", "Toronto")])
def test_a_letter_is_addressed_to_a_town_never_an_office_code(listed, town):
    assert geo.letter_place(listed) == town


def test_an_office_code_reaches_neither_the_letter_nor_the_writer(built, monkeypatch):
    c, jid, _, pdf = built
    with db.session_scope() as s:
        s.get(Job, jid).locations = ["YNG, Canada"]
    seen, made = _fake_letter(monkeypatch, "I would like to join your team."), []
    real = tailor.latex.render_letter
    monkeypatch.setattr(tailor.latex, "render_letter", lambda *a: made.append(a[2]) or real(*a))
    assert c.post(f"/api/ext/papers/{pdf}/cover-letter").status_code == 200
    assert made == [["Acme"]] and "YNG" not in seen[0]


TEX = r"""\section{Education} \textbf{School:} Python
\section{Technical Skills}
\begin{itemize}
    \footnotesize{\item{
    \textbf{Reporting \& Databases:} Excel (XLOOKUP, Pivot Tables), SQL (PostgreSQL), Power BI, C, C\#
    }}
    \footnotesize{\item{
    \textbf{Data:} Python, R\&D tools, sql
    }}
\end{itemize}
\section{Experience} \textbf{Built:} Haskell \end{document}"""


def test_skills_come_off_the_resume_with_the_postings_first():
    assert papers.skills(TEX) == ["Excel", "SQL", "Power BI", "C", "C#", "Python", "R&D tools", "XLOOKUP", "Pivot Tables", "PostgreSQL"]
    got = papers.skills(TEX, "You excel in teams. Python and postgresql, C++ and Kubernetes needed.")
    assert got[:2] == ["Python", "PostgreSQL"] and "Kubernetes" not in got and got[2] == "Excel"  # never copied from the posting
    assert papers.skills("no such section") == [] and papers.skills(r"\section{Technical Skills} plain \end{document}") == []


def test_a_resumes_skills_reach_the_extension(built):
    c, _, tex_id, pdf = built
    with db.session_scope() as s:
        pdf2 = documents.store(s, "resume", "b.pdf", _pdf(200), meta={"tex_doc_id": documents.store(s, "resume_tex", "b.tex", TEX.encode(), meta={"jd": "Power BI"}).id}).id
    assert c.get(f"/api/ext/papers/{pdf2}").json()["skills"][0] == "Power BI" and c.get(f"/api/ext/papers/{pdf}").json()["skills"] == []
