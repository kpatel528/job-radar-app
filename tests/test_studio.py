"""Resume Studio: AI plan -> integrity checks -> LaTeX/PDF -> "I applied" record. The AI call is faked (no network, no cost)."""

import pytest
from fastapi.testclient import TestClient

from app import bank as B
from app import db, quick_tailor
from app.models import Application, ApplicationEvent, Document

JD = "We are hiring a Data Analyst to build SQL reporting and Python dashboards for our operations team. " * 5


def _bank():
    bk = B.empty_bank()
    bk["contact"].update({"name": "Test Person", "email": "t@example.com"})
    bk["education"] = [{"school": "Example Polytechnic", "degree": "BSD", "dates": "2027", "location": "Toronto"}]
    bk["skills"] = {"strong": ["Python", "SQL"], "working": ["Pandas"], "exposure": [], "gaps": ["Docker", "Java"]}
    bk["entries"] = [
        {"id": "acme", "section": "experience", "title": "Data Intern", "org": "Acme", "location": "Toronto, ON", "dates": "May 2025 – Aug 2025",
         "facts": [], "tech": ["Python"], "variants": [
             {"id": "acme-1", "text": "Built SQL reports for 12 store managers, cutting weekly prep time by 30%.", "status": "approved", "tags": []},
             {"id": "acme-2", "text": "Automated data cleaning in Python and Pandas.", "status": "approved", "tags": []},
             {"id": "acme-3", "text": "Deployed services with Docker.", "status": "off", "tags": []}]},
        {"id": "proj", "section": "project", "title": "Dashboard Project", "org": "Example", "subtitle": "Python, SQL", "dates": "2026",
         "facts": [], "tech": ["SQL"], "variants": [
             {"id": "proj-1", "text": "Designed a KPI dashboard over 40,000 rows of sales data.", "status": "approved", "tags": []}]},
    ]
    B.save(bk)
    return bk


PLAN = {
    "company": "Northwind", "job_title": "Data Analyst", "headline_title": "Data Analyst", "headline_skills": ["Python", "SQL", "Kubernetes"],
    "experience_section_name": "Experience", "projects_section_name": "Projects",
    "skill_lines": [{"label": "Languages", "items": ["Python", "SQL", "Rust"]}],
    "experience": [{"entry_id": "acme", "bullets": [
        {"text": "Built SQL reporting for 12 store managers, cutting weekly prep time by 30%.", "fact_ids": ["acme-1"]},
        {"text": "Automated Python data cleaning, saving 50 hours a month.", "fact_ids": ["acme-2"]},  # invented number
        {"text": "Containerised pipelines with Docker.", "fact_ids": ["acme-2"]},  # gap skill
        {"text": "Deployed with Docker.", "fact_ids": ["acme-3"]},  # fact is OFF -> not in library
    ]}, {"entry_id": "made-up", "bullets": [{"text": "x", "fact_ids": []}]}],
    "projects": [{"entry_id": "proj", "bullets": [{"text": "Designed a KPI dashboard over 40,000 rows of sales data.", "fact_ids": ["proj-1"]}]}],
    "matched_keywords": ["SQL"], "missing_keywords": ["Tableau"],
}


def test_library_only_has_ticked_facts():
    lib, facts, allowed = quick_tailor._fact_library(_bank())
    assert "acme-1" in facts and "acme-3" not in facts and "Deployed services with Docker" not in lib
    assert "Docker" not in allowed


def test_check_blocks_invented_claims():
    bk = _bank()
    _, facts, allowed = quick_tailor._fact_library(bk)
    import copy
    plan, fixes = quick_tailor.check(copy.deepcopy(PLAN), bk, facts, allowed)
    exp = plan["experience"]
    assert [c["entry"]["id"] for c in exp] == ["acme"]  # unknown entry dropped
    texts = exp[0]["bullets"]
    assert texts[0] == facts["acme-1"][1]  # automated builds retain approved wording
    assert texts[1] == "Automated data cleaning in Python and Pandas."  # invented "50 hours" -> original wording
    assert all("Docker" not in t for t in texts)
    assert len(texts) == 3  # the bullet citing an OFF fact was dropped
    assert plan["skill_lines"][0]["items"] == ["Python", "SQL"] and "Kubernetes" not in plan["headline_skills"]
    assert any("50" in f for f in fixes) and any("Rust" in f for f in fixes)


@pytest.mark.skipif(not __import__("app.latex", fromlist=["x"]).pdflatex_path(), reason="needs pdflatex")
def test_tailor_compile_and_record_application(monkeypatch):
    import copy
    _bank()
    monkeypatch.setattr(quick_tailor, "_call_model", lambda *a, **k: (copy.deepcopy(PLAN), {"model": "anthropic:claude-haiku-5-5", "cost": 0.004, "seconds": 9.0}))
    from app.main import app
    c = TestClient(app, base_url="https://testserver", headers={"X-JR": "1"})
    r = c.post("/api/tailor", json={"jd": JD, "url": "https://example.com/job/1"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["company"] == "Northwind" and out["checks"]["compiled"] and out["checks"]["pages"] == 1 and out["pdf_doc_id"]
    assert "50 hours" not in out["tex"] and "Docker" not in out["tex"]
    tid = out["tex_doc_id"]

    # hand edit + recompile makes a new version; history shows only the latest
    r2 = c.post(f"/api/tailor/{tid}/compile", json={"tex": out["tex"].replace("Data Analyst", "Data Analyst Intern", 1)}).json()
    assert r2["tex_doc_id"] != tid and r2["checks"]["compiled"]
    hist = c.get("/api/tailor").json()
    assert [h["tex_doc_id"] for h in hist] == [r2["tex_doc_id"]]

    a = c.post(f"/api/tailor/{r2['tex_doc_id']}/applied", json={}).json()
    assert a["stage"] == "Applied"
    with db.session_scope() as s:
        app_row = s.get(Application, a["application_id"])
        assert app_row.applied_at and app_row.jd_snapshot and app_row.job.apply_url == "https://example.com/job/1"
        pdf = s.get(Document, app_row.resume_version_id)
        assert pdf.kind == "resume" and pdf.status == "submitted" and pdf.application_id == app_row.id
        ev = [e for e in s.query(ApplicationEvent).filter_by(application_id=app_row.id) if e.kind == "submitted_packet"]
        assert ev and ev[0].detail["documents"][0]["sha256"]
    # locked: no edits, no delete
    assert c.post(f"/api/tailor/{r2['tex_doc_id']}/compile", json={"tex": "x"}).status_code == 400
    assert c.delete(f"/api/tailor/{r2['tex_doc_id']}").status_code == 400
    assert c.get("/api/tailor").json()[0]["stage"] == "Applied"


def test_facts_api_toggle_edit_add():
    _bank()
    from app.main import app
    c = TestClient(app, base_url="https://testserver", headers={"X-JR": "1"})
    f = c.get("/api/facts").json()
    assert f["entries"][0]["facts"][2]["on"] is False
    assert c.patch("/api/facts/acme/acme-3", json={"on": True}).status_code == 200
    assert c.patch("/api/facts/acme/acme-1", json={"text": "Built SQL reports for 12 managers."}).status_code == 200
    new = c.post("/api/facts/proj", json={"text": "Presented results to faculty."}).json()["id"]
    e = c.post("/api/facts", json={"section": "project", "title": "Job Radar", "dates": "2026"}).json()["id"]
    bk = B.load()
    acme = bk["entries"][0]
    assert acme["variants"][2]["status"] == "approved" and acme["variants"][0]["text"] == "Built SQL reports for 12 managers."
    assert bk["entries"][1]["variants"][0]["id"] == new and any(x["id"] == e for x in bk["entries"])


def test_short_jd_rejected():
    _bank()
    from app.main import app
    c = TestClient(app, base_url="https://testserver", headers={"X-JR": "1"})
    assert c.post("/api/tailor", json={"jd": "too short"}).status_code == 400


@pytest.mark.skipif(not __import__("app.latex", fromlist=["x"])._tectonic(), reason="needs vendored Tectonic")
def test_tectonic_compiles_same_template(monkeypatch, tmp_path):
    from app import latex
    monkeypatch.setattr(latex, "pdflatex_path", lambda: None)
    doc = {"contact": {"name": "Test Person"}, "headline_title": "Analyst", "headline_skills": ["SQL"], "education": [],
           "skill_lines": [{"label": "Languages", "items": ["Python"]}],
           "sections": [{"name": "Experience", "entries": [{"title": "T", "location": "", "org": "O", "dates": "2025", "bullets": ["Cut costs 30% & more."]}]}]}
    ok, msg = latex.compile_tex(latex.render_resume(doc), tmp_path / "r.pdf")
    assert ok, msg
    r = latex.check_pdf(tmp_path / "r.pdf", "Test Person")
    assert r["pages"] == 1 and "text layer has unmapped glyphs" not in r["issues"]


def test_website_goes_in_the_resume_header(fresh_db):
    from app import latex
    from app.main import app
    _bank()
    c = TestClient(app, headers={"X-JR": "1"})
    assert c.get("/api/facts").json()["website"] == ""
    assert "Portfolio" not in latex.header(B.load()["contact"], "")
    assert c.put("/api/contact/website", json={"website": "example.github.io/portfolio/"}).json()["website"] == "https://example.github.io/portfolio/"
    h = latex.header(B.load()["contact"], "")
    assert r"\href{https://example.github.io/portfolio/}{Portfolio}" in h
    assert B.parse_header(h)["website"] == "https://example.github.io/portfolio/"
    for bad in ("not a site", "javascript:alert(1)", r"https://x.com/}\input{/etc/passwd}", "https://x.com/%0"):
        assert c.put("/api/contact/website", json={"website": bad}).status_code == 400
    assert B.load()["contact"]["website"] == "https://example.github.io/portfolio/"
    assert c.put("/api/contact/website", json={"website": ""}).json()["website"] == ""


def test_unusual_characters_never_stop_the_pdf(tmp_path):
    from app import latex
    text = latex.esc("values above τ = 0.5, Δ in µs, eﬃcient, Zoë Dvořák, ✅ 90% of C_1 \u2013 done")
    assert text == (r"values above \ensuremath{\tau} = 0.5, \ensuremath{\Delta} in µs, efficient, Zoë Dvořák,  90\% of C\_1 -- done")
    if not latex.pdflatex_path():
        pytest.skip("no pdfLaTeX here")
    c = {"name": "Sam Lee", "itemgap": "1pt", "secbefore": "4pt", "doc": "Resume"}
    ok, err = latex.compile_tex(latex.PREAMBLE % c + "\\begin{document}\\footnotesize " + text + "\\end{document}", tmp_path / "x.pdf")
    assert ok, err
    from pypdf import PdfReader
    assert "τ = 0.5" in PdfReader(str(tmp_path / "x.pdf")).pages[0].extract_text()
