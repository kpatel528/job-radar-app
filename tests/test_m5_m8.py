from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import bank as B
from app import db, documents, latex, liveness, ops, reminders, tailor
from app.config import DEFAULT_SETTINGS
from app.models import Application, Assessment, BankCandidate, Company, Interview, Job, Reminder

NOW = datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)
TEX = r"""\documentclass{article}
\begin{document}
\section{Experience}
\resumeSubheading
  {Data Intern}{Toronto, ON}
  {Acme Corp}{May 2025 -- Sep 2025}
\begin{bullets}
    \resumeItem{Raised completion by 30\% by analyzing 10,000+ records in Python and SQL for the operations team.}
    \resumeItem{Built Power BI dashboards that tracked weekly KPIs for leadership and cut reporting time by 5 hours.}
\end{bullets}
\section{Projects}
\resumeSubheading
  {Market Anomaly Pipeline}{School}
  {Developer --- Python, Pandas}{2025}
\begin{bullets}
    \resumeItem{Engineered a Python ETL pipeline over 250,000+ rows with 98.6\% data integrity.}
\end{bullets}
\end{document}
"""


def _app(s, stage="Saved", **kw):
    c = Company(name="Acme", norm_name="acme")
    s.add(c)
    s.flush()
    j = Job(company_id=c.id, title="Data Analyst", norm_title="data analyst", canonical_key=f"k{stage}", locations=["Toronto, ON"],
            description="SQL, Python, Power BI, KPI dashboards, ETL.", apply_url="https://acme.example/jobs/1")
    s.add(j)
    s.flush()
    a = Application(job_id=j.id, stage=stage, **kw)
    s.add(a)
    s.flush()
    return a


def test_reminders_deadline_interview_noresponse_and_snooze():
    with db.session_scope() as s:
        a = _app(s, "Saved", deadline="2026-12-19")
        s.add(Interview(application_id=a.id, round="Round 1", at=NOW + timedelta(days=4)))
        s.add(Assessment(application_id=a.id, due_at=NOW + timedelta(days=3)))
        s.flush()
        reminders.generate(s, DEFAULT_SETTINGS, NOW)
        kinds = {r.kind for r in s.execute(select(Reminder)).scalars()}
        assert {"deadline", "interview", "prep", "thank_you", "assessment"} <= kinds
        n_before = len(s.execute(select(Reminder)).all())
        reminders.generate(s, DEFAULT_SETTINGS, NOW)  # idempotent
        assert len(s.execute(select(Reminder)).all()) == n_before
        iv = s.execute(select(Reminder).where(Reminder.kind == "interview")).scalars().first()
        assert iv.ping and iv.ignore_quiet
        # deliver: only due ones
        sent = reminders.deliver(s, DEFAULT_SETTINGS, NOW + timedelta(days=1, hours=1))
        assert sent >= 1
        rm = s.execute(select(Reminder).where(Reminder.sent_at.is_not(None))).scalars().first()
        reminders.snooze(s, DEFAULT_SETTINGS, rm.id, 5)
        assert rm.sent_at is None and rm.snoozed_until is not None


def test_no_response_needs_confirmation_and_follow_up_only_with_contact():
    with db.session_scope() as s:
        a = _app(s, "Applied", applied_at=NOW - timedelta(days=40))
        reminders.generate(s, DEFAULT_SETTINGS, NOW)
        kinds = {r.kind: r for r in s.execute(select(Reminder)).scalars()}
        assert kinds["no_response"].needs_confirm
        assert "follow_up" not in kinds  # no contact recorded
        assert a.stage == "Applied"  # never auto-closed


def test_liveness_asks_but_never_closes():
    with db.session_scope() as s:
        a = _app(s, "Saved")
        res = liveness.run_checks(s, DEFAULT_SETTINGS, NOW, checker=lambda url: "maybe_closed")
        assert res["maybe_closed"] == 1
        assert a.stage == "Saved" and a.job.status == "open"
        r = s.execute(select(Reminder).where(Reminder.kind == "closed_check")).scalar_one()
        assert r.needs_confirm
        # not re-checked within the interval
        assert liveness.run_checks(s, DEFAULT_SETTINGS, NOW + timedelta(hours=2), checker=lambda u: "live")["checked"] == 0


def test_bank_import_conflicts_and_approval(tmp_path):
    p = tmp_path / "base.tex"
    p.write_text(TEX)
    bk = B.bootstrap_from_tex(p)
    assert [e["section"] for e in bk["entries"]] == ["experience", "project"]
    with db.session_scope() as s:
        assert B.import_candidates(s, "base.tex", B.parse_tex(TEX)["entries"], 2) == 3
        old = [{"title": "Data Intern", "org": "Acme Corp", "bullets": [
            "Raised completion by 45% by analyzing 10,000+ records in Python and SQL for the operations team.",  # wrong number
            "Containerized services with Docker and Kubernetes for the analytics platform at Acme."]}]
        B.import_candidates(s, "old.pdf", old, 3)
        cands = {c.id: c for c in s.execute(select(BankCandidate)).scalars()}
        wrong = next(c for c in cands.values() if "45%" in c.text)
        assert any("45" in x for x in wrong.conflicts)
        # near-duplicate of a trusted bullet shares its group
        right = next(c for c in cands.values() if "30%" in c.text)
        assert wrong.group_key == right.group_key
        B.approve(s, right.id)
        assert s.get(BankCandidate, wrong.id).status == "rejected"
    assert sum(len(e["variants"]) for e in B.load()["entries"]) == 1


def test_claim_checker_blocks_invented_facts():
    entry = {"id": "x", "title": "Data Intern", "facts": ["Analyzed 10,000+ records in Python and SQL", "raised completion 30%"],
             "variants": [], "tech": ["Python", "SQL"]}
    bk = {"claims_to_avoid": ["led a team"], "rejected_rewrites": ["Old rejected text"]}
    assert tailor.claim_check("Analyzed 10,000+ records in Python and SQL, raising completion 30%.", entry, bk) == []
    assert tailor.claim_check("Analyzed 50,000 records in Python and SQL.", entry, bk)
    assert tailor.claim_check("Analyzed 10,000+ records with Spark and Snowflake.", entry, bk)
    assert tailor.claim_check("Led a team analyzing 10,000+ records in Python.", entry, bk)
    assert tailor.claim_check("Old rejected text", entry, bk)


@pytest.mark.skipif(not latex.pdflatex_path(), reason="pdflatex not installed")
def test_tailor_builds_one_page_pdf_from_approved_bullets_only(tmp_path):
    p = tmp_path / "base.tex"
    p.write_text(TEX)
    B.bootstrap_from_tex(p)
    st = {**DEFAULT_SETTINGS, "latex": {"template_tex": "", "base_resume_tex": str(p), "check_script": ""}}
    with db.session_scope() as s:
        a = _app(s, "Saved")
        with pytest.raises(ValueError):
            tailor.build_resume(s, st, a.job_id)  # nothing approved yet
        B.import_candidates(s, "base.tex", B.parse_tex(TEX)["entries"], 2)
        for c in s.execute(select(BankCandidate)).scalars().all():
            B.approve(s, c.id)
        d = tailor.build_resume(s, st, a.job_id)
        assert d.name.endswith(".pdf") and d.meta["checks"]["pages"] == 1
        text = latex.check_pdf  # noqa: F841
        nd = tailor.finalize_resume(s, st, d.id, {})
        assert nd.status == "frozen" and s.get(Application, a.id).resume_version_id == nd.id


def test_documents_encrypt_transcript_and_export_roundtrip(tmp_path):
    with db.session_scope() as s:
        d = documents.store(s, "transcript", "t.pdf", b"%PDF-secret")
        assert d.encrypted and b"secret" not in (documents.DOC_DIR / d.path).read_bytes()
        assert documents.read(d) == b"%PDF-secret"
    with pytest.raises(ValueError):
        ops.export_all("short")
    out = ops.export_all("a long passphrase")
    z = tmp_path / "out.zip"
    ops.decrypt_export(out, "a long passphrase", z)
    import zipfile
    names = zipfile.ZipFile(z).namelist()
    assert ("data/jobradar.db" in names or "data/tables.json" in names) and any(n.startswith("documents/") for n in names)
    with pytest.raises(Exception):
        ops.decrypt_export(out, "wrong passphrase!!", tmp_path / "bad.zip")


def test_delete_everything_requires_exact_phrase():
    with pytest.raises(ValueError):
        ops.delete_everything("yes")
    with db.session_scope() as s:
        _app(s)
    ops.delete_everything("DELETE EVERYTHING")
    with db.session_scope() as s:
        assert s.execute(select(Job)).first() is None
