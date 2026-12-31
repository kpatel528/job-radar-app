"""A description pasted in the extension, which talks to the website. Only the Mac can write with the ChatGPT plan, so the job is
handed over. Before, the website just refused, and nobody ever wrote that resume."""
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import advance, autopilot, budget, chatgpt, db, papers, quick_tailor, routes_studio, runtime, tenancy
from app.main import app
from app.models import Document, Job
from tests.test_autopilot import _job
from tests.test_chatgpt import ai, sign_in  # noqa: F401 - ai is a fixture

H = {"X-JR": "1"}
JD = "We need an intern who writes Python and SQL for our reporting team. " * 12


@pytest.fixture
def site(ai, monkeypatch):  # noqa: F811
    """The website's side, signed in with the extension's key. `site.mac()` switches to the Mac's side."""
    sign_in(ai)
    at = {"mac": False}
    monkeypatch.setattr(quick_tailor, "_fact_library", lambda bk: ("ENTRIES: made up", {"f1": {}}, []))
    monkeypatch.setattr(chatgpt, "here", lambda: at["mac"] and tenancy.is_owner())
    c = TestClient(app)
    c.headers.update({**H, "Authorization": f"Bearer {autopilot.new_key()['key']}"})
    c.mac = lambda on=True: at.update(mac=on)
    return c


@pytest.fixture
def writer(monkeypatch):
    """Stands in for the AI: notes what it was given and saves a one-page resume."""
    got = []

    def make(body):
        got.append(body)
        if isinstance(make.error, Exception):
            raise make.error
        with db.session_scope() as s:
            tex = Document(kind="resume_tex", name="r.tex", meta={"job_id": body.job_id})
            s.add(tex)
            s.flush()
            pdf = Document(kind="resume", name="r.pdf", meta={"tex_doc_id": tex.id, "checks": {"pages": 1}})
            s.add(pdf)
            s.flush()
            return {"tex_doc_id": tex.id, "pdf_doc_id": pdf.id, "checks": {"pages": 1}}
    make.error = None
    got_letters = []
    monkeypatch.setattr(papers, "wanted", lambda s, pdf: {"file": "r.pdf", "asks": {"letter": make.letter}, "letter": None})
    monkeypatch.setattr(papers, "make_letter", got_letters.append)
    make.letter, make.got, make.letters = False, got, got_letters
    make.use = lambda: monkeypatch.setattr(routes_studio, "tailor_new", make)
    return make


def paste(site, jid, jd=JD):
    return site.post("/api/ext/resume", json={"job_id": jid, "jd": jd})


def state(site, jid):
    return site.get(f"/api/ext/asked/{jid}").json()["state"]


def note(jid):
    with db.session_scope() as s:
        return s.get(Job, jid).ahead_note


def test_a_pasted_description_is_handed_to_the_mac_and_comes_back_as_a_resume(site, writer):
    jid = _job(description="Short.")
    r = paste(site, jid)
    assert r.status_code == 402 and r.json()["detail"]["waiting"] is True and "saved" in r.json()["detail"]["message"]
    assert state(site, jid) == "waiting" and not writer.got
    writer.use()
    assert advance.build_asked() is None and not writer.got  # the website itself never writes it
    site.mac()
    assert advance.build_asked() == {"built": 1, "failed": 0}
    assert writer.got[0].jd == JD.strip() and writer.got[0].fast is False
    site.mac(False)
    assert state(site, jid) == "ready"
    r = paste(site, jid).json()
    assert r["reused"] and r["pdf_doc_id"] and len(writer.got) == 1
    assert advance.build_asked() is None  # and it is made once


def test_what_you_asked_for_ignores_the_daily_number_and_age(site, writer):
    with db.session_scope() as s:
        from app.settings_store import update_settings
        update_settings(s, {"advance": {"on": False, "most": 1}})
    old = datetime.now(timezone.utc) - timedelta(days=20)
    ids = [_job(f"Intern {i}", f"https://x.example/{i}", posted_at=old, first_seen_at=old) for i in range(3)]
    for i in ids:
        paste(site, i)
    writer.use()
    site.mac()
    assert advance.build_asked()["built"] == 3 and [b.job_id for b in writer.got] == ids


def test_the_automatic_round_leaves_asked_jobs_alone_and_the_hourly_check_does_them_first(site, writer, monkeypatch):
    jid = _job(description=JD * 3)
    paste(site, jid)
    with db.session_scope() as s:
        assert advance.waiting(s, datetime.now(timezone.utc)) == []
    order = []
    monkeypatch.setattr(advance, "build_asked", lambda: order.append("asked"))
    monkeypatch.setattr("app.pipeline.match_waiting", lambda now: order.append("match"))
    monkeypatch.setattr(advance, "build", lambda *a: order.append("auto"))
    monkeypatch.setattr("app.network.finish_drafts", lambda: None)
    monkeypatch.setattr("app.network.morning", lambda now: None)
    site.mac()
    chatgpt.hourly()
    assert order == ["asked", "match", "auto"]


@pytest.mark.parametrize("jd,have", [("", None), ("Too short.", "Also short."), ("", "Almost enough, but not quite. " * 9)])
def test_nothing_is_handed_over_without_a_real_description(site, jd, have):
    jid = _job(description=have)
    assert paste(site, jid, jd).status_code in (400, 402, 422)
    assert note(jid) is None


def test_other_refusals_are_not_handed_over(site, writer):
    jid = _job()
    writer.use()
    writer.error = HTTPException(402, "Monthly limit")
    writer.error.__cause__ = budget.BudgetExceeded("Monthly limit")
    site.mac()  # the plan works here, so this is about something else
    assert paste(site, jid).json()["detail"] == "Monthly limit" and note(jid) is None


def test_a_job_you_skipped_or_removed_meanwhile_is_not_written(site, writer):
    a, b = _job("One", "https://x.example/1"), _job("Two", "https://x.example/2")
    paste(site, a)
    paste(site, b)
    with db.session_scope() as s:
        s.get(Job, a).auto_state, s.get(Job, b).dismissed = "skipped", True
    writer.use()
    site.mac()
    assert advance.build_asked() is None and not writer.got


def test_a_failure_is_told_and_a_plan_that_ran_out_keeps_it_waiting(site, writer):
    a = _job("One", "https://x.example/1")
    paste(site, a)
    writer.use()
    site.mac()
    writer.error = HTTPException(402, "Plan limit reached")
    assert advance.build_asked() is None and state(site, a) == "waiting" and len(writer.got) == 1  # one try, not a loop
    writer.error = HTTPException(422, "not one page")
    assert advance.build_asked() == {"built": 0, "failed": 1} and state(site, a) == "failed"
    assert advance.build_asked() is None
    site.mac(False)
    writer.error = HTTPException(402, "x")
    writer.error.__cause__ = budget.NeedsConfirmation("x")
    paste(site, a)  # asking again starts again
    assert state(site, a) == "waiting"


def test_two_at_once_make_it_once_and_a_cut_off_one_is_taken_up_again(site, writer):
    jid, now = _job(), datetime.now(timezone.utc)
    paste(site, jid)
    assert advance._claim(jid, now, asked=True) and not advance._claim(jid, now, asked=True)
    assert state(site, jid) == "building"
    paste(site, jid)  # pressing again while it is being written changes nothing
    assert state(site, jid) == "building"
    writer.use()
    site.mac()
    assert advance.build_asked() is None
    with db.session_scope() as s:
        s.get(Job, jid).ahead_at = now - timedelta(hours=2)
    assert advance.build_asked()["built"] == 1


def test_the_letter_is_written_there_too_when_the_posting_asks(site, writer):
    a, b = _job("One", "https://x.example/1"), _job("Two", "https://x.example/2")
    writer.use()
    for jid, letter in ((a, True), (b, False)):
        site.mac(False)
        with db.session_scope() as s:
            s.get(Job, jid).description = JD
        advance.ask(jid)
        writer.letter = letter
        site.mac()
        advance.build_asked()
    assert len(writer.letters) == 1


def _resume_for(jid):
    with db.session_scope() as s:
        tex = Document(kind="resume_tex", name="r.tex", meta={"job_id": jid, "jd": JD})
        s.add(tex)
        s.flush()
        pdf = Document(kind="resume", name="r.pdf", meta={"tex_doc_id": tex.id, "checks": {"pages": 1}})
        s.add(pdf)
        s.flush()
        return pdf.id


def test_a_letter_for_a_resume_you_already_have_is_handed_over_too(site, monkeypatch):
    """The OMERS form: the resume was ready, the website refused the letter, and nobody ever wrote it."""
    jid = _job(description=JD)
    pdf, plain = _resume_for(jid), _resume_for(None)

    def refused(*a, **k):
        raise budget.NeedsConfirmation("Only on your Mac")
    monkeypatch.setattr(papers.tailor, "build_cover_letter", refused)
    monkeypatch.setattr(papers, "wanted", lambda s, p: {"file": "r.pdf", "asks": {"letter": False}, "letter": None})
    r = site.post(f"/api/ext/papers/{pdf}/cover-letter")
    assert r.status_code == 402 and r.json()["detail"]["waiting"] is True and r.json()["detail"]["job"] == jid
    assert state(site, jid) == "waiting" and note(jid) == advance.LETTER
    assert site.post(f"/api/ext/papers/{plain}/cover-letter").json()["detail"] == "Only on your Mac"  # no job to hand over
    site.mac()
    assert advance.build_asked() is None and note(jid) == advance.LETTER  # the plan ran out there: it keeps waiting, for the letter
    written = []
    monkeypatch.setattr(papers, "make_letter", written.append)
    assert advance.build_asked()["built"] == 1 and written == [pdf]  # even if the posting didn't ask, because you did
    assert state(site, jid) == "ready"


def test_the_tap_works_on_the_mac_only(site, monkeypatch):
    rang = threading.Event()
    monkeypatch.setattr(advance, "build_asked", rang.set)
    monkeypatch.setattr(runtime, "mac_writer", lambda: False)
    assert site.post("/api/advance/now").status_code == 404
    monkeypatch.setattr(runtime, "mac_writer", lambda: True)
    mac = TestClient(app, base_url="http://127.0.0.1:8765")
    assert mac.post("/api/advance/now", headers=H).status_code == 404 and not rang.is_set()  # not signed in to the plan's side
    site.mac()
    monkeypatch.setattr(runtime, "mac_writer", lambda: False)  # a private copy with its own data has nothing to do with the website
    assert mac.post("/api/advance/now", headers=H).status_code == 404 and not rang.is_set()
    monkeypatch.setattr(runtime, "mac_writer", lambda: True)
    assert mac.post("/api/advance/now").status_code == 403 and not rang.is_set()  # another website can't do this
    assert mac.post("/api/advance/now", headers=H).json() == {"ok": True} and rang.wait(2)


def test_another_account_sees_and_starts_nothing(site):
    jid = _job()
    paste(site, jid)
    with tenancy.acting_as(2):
        with pytest.raises(HTTPException) as e:
            autopilot.asked(jid)
        assert e.value.status_code == 404
        assert chatgpt.refuses() is None
    assert TestClient(app).get(f"/api/ext/asked/{jid}").status_code == 401
