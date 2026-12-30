"""Regression checks for the private installation. No network or paid clients."""
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import advance, autopilot, cron, db, mail, network, outbox, pipeline, quick_tailor, scoring, shared, tenancy
from app.config import DEFAULT_SETTINGS
from app.models import Application, ApplicationEvent, Contact, Job

from .test_advance import FRESH, NOW
from .test_autopilot import _job, _resume
from .test_outbox import ME, WORDS, person


@pytest.mark.parametrize("text, expected", [
    ("Bilingual (French) is an asset, not required", "ok"),
    ("English only. Français available on request.", "ok"),
    ("No security clearance required", "ok"),
    ("No French required", "ok"),
    ("French preferred. Must hold security clearance.", "no"),
    ("Must speak French", "no"),
    ("French required, Spanish preferred.", "no"),
    ("U.S. citizenship is required.", "no"),
    ("French is an asset, security clearance required.", "no"),
    ("Must be able to obtain security clearance", "unclear"),
])
def test_requirements(text, expected):
    job = {"title": "Developer Intern", "description": text, "locations": ["Toronto, ON"]}
    assert scoring.score_job(job, {}, DEFAULT_SETTINGS)["eligibility"] == expected


def test_plain_words_and_roles():
    assert not scoring.detect_skills("Spring 2027. Express your interest. React quickly.")
    assert {"express", "spring boot", "react"} <= set(scoring.detect_skills("Express.js, Spring Boot and React.js"))
    for title in ("Marketing Intern", "Student Services Coordinator", "Student Housing Manager"):
        job = {"title": title, "locations": ["Toronto, ON"]}
        assert scoring.score_job(job, {}, DEFAULT_SETTINGS)["eligibility"] == "no"
        assert scoring.score_job({**job, "sheet": True}, {}, DEFAULT_SETTINGS)["eligibility"] != "no"
    assert not pipeline.fresh_enough(NOW + timedelta(days=5), NOW, 24)


def test_busy_claims_back_off(monkeypatch):
    jid = _job(**FRESH)
    monkeypatch.setattr(advance, "describe", lambda _: "synthetic")

    def busy(_):
        raise HTTPException(503, "busy")
    monkeypatch.setattr(autopilot, "resume", busy)
    assert advance._one(jid, NOW)["state"] == "failed"
    assert not advance._claim(jid, NOW)
    assert advance._one(jid, NOW + timedelta(hours=1))["state"] == "failed"
    assert not advance._claim(jid, NOW + timedelta(hours=2))
    assert advance._claim(jid, NOW + timedelta(hours=3))
    assert not advance._claim(jid, NOW + timedelta(hours=3))


def test_failed_sheet_can_retry(monkeypatch):
    def broke(_):
        raise RuntimeError("fixture")
    monkeypatch.setattr(pipeline, "sync_sheets", broke)
    with pytest.raises(RuntimeError):
        cron.sheets_due(NOW)
    monkeypatch.setattr(pipeline, "sync_sheets", lambda _: {"status": "ok"})
    assert cron.sheets_due(NOW + timedelta(hours=1)) == {"status": "ok"}
    assert cron.sheets_due(NOW + timedelta(hours=2)) is None


def test_packet_is_exact_and_replay_is_idempotent():
    a, b = _job(), _job("Second intern", "https://jobs.example.test/11111")
    _, pdf = _resume(a)
    tex2, wrong = _resume(b)
    with db.session_scope() as s:
        s.get(Job, a).auto_resume_id = tex2
    with pytest.raises(HTTPException):
        autopilot.outcome(autopilot.OutcomeIn(job_id=a, outcome="applied", pdf_doc_id=wrong))
    with db.session_scope() as s:
        assert s.get(Job, a).auto_state is None and not s.scalar(select(Application))
    for _ in range(2):
        autopilot.outcome(autopilot.OutcomeIn(job_id=a, outcome="applied", pdf_doc_id=pdf))
    with db.session_scope() as s:
        assert s.scalars(select(Application)).one().resume_version_id == pdf
        assert len(s.scalars(select(ApplicationEvent).where(ApplicationEvent.kind == "submitted_packet")).all()) == 1


def test_outreach_guards(monkeypatch):
    delivered = []
    monkeypatch.setattr(outbox, "_deliver", lambda *a: delivered.append(True) or True)
    cid = person(role="Co-Founder & CEO")
    with pytest.raises(outbox.Refused):
        outbox.send_first(cid, ME, "Idea", WORDS, NOW)
    with db.session_scope() as s:
        c = s.get(Contact, cid)
        c.role = "Manager"
        c2 = network._contact(s.get(network.Lead, c.lead_id), {"name": "Second Example", "kind": "person", "role": "Engineer", "email": "two@example.test"}, "near")
        s.add(c2)
        s.flush()
        second = c2.id
    with pytest.raises(outbox.Refused):
        outbox.send_first(cid, ME, "Idea", WORDS, NOW, recipient="changed@example.test")
    outbox.send_first(cid, ME, "Idea", WORDS, NOW)
    with pytest.raises(outbox.Refused):
        outbox.send_first(second, ME, "Idea", WORDS, NOW)
    assert delivered == [True]


def test_private_keys_never_lent(monkeypatch):
    monkeypatch.setattr(shared, "state", lambda: {"active": True, "jobs": True})
    with tenancy.acting_as(2):
        assert not any(shared.lends(k) for k in shared.SERVICE)


def test_citation_cannot_invent_responsibilities():
    fact = "Wrote unit tests in Python."
    plan = {"experience": [{"entry_id": "e", "bullets": [{"text": "Led a global engineering team.", "fact_ids": ["a"]}]}]}
    result, _ = quick_tailor.check(plan, {"entries": [{"id": "e", "title": "Intern"}]}, {"a": ("e", fact)}, [])
    assert result["experience"][0]["bullets"] == [fact]


def test_distinct_openings_and_mail_ambiguity():
    title = "Software Developer Intern"
    _job(title, "https://jobs.example.test/11111")
    with db.session_scope() as s:
        raw = pipeline.RawJob("example", "22222", "Acme", title, "https://jobs.example.test/22222", ["Toronto, ON"])
        assert pipeline.find_existing(s, raw, pipeline.get_company(s, "Acme")) is None
    jobs = [dict(co="acme", title=title, nt=title.lower(), app=None, dismissed=False, ids={str(i)}, id=i) for i in (11111, 22222)]
    assert mail.match(jobs, company="Acme", title=title, name="", sender="", subject="", text="", at=NOW)[0] is None


def test_extension_key_rotation_preserves_scope_and_changes_pair():
    from app import autopilot
    autopilot.new_key()
    before = autopilot.me()
    autopilot.drop_key()
    autopilot.new_key()
    after = autopilot.me()
    assert before["scope"] == after["scope"]
    assert before["pair"] != after["pair"]
