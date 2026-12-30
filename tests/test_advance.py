"""Resumes made in advance: which jobs, whose description, how much money, and never twice. No network, no AI."""
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import advance, budget, cron, db, direct
from app.config import DEFAULT_SETTINGS
from app.models import Application, Job
from app.settings_store import get_settings, update_settings

from .test_autopilot import _job

NOW = datetime(2026, 12, 24, 17, 10, tzinfo=timezone.utc)
FULL = "Build data pipelines with Python and SQL. " * 40
FRESH = {"posted_at": NOW - timedelta(hours=5), "description": FULL}


@pytest.fixture
def made(monkeypatch):
    calls = []

    def resume(body):
        calls.append(body.job_id)
        with db.session_scope() as s:
            s.get(Job, body.job_id).auto_resume_id = 1000 + body.job_id
        return {"tex_doc_id": 1000 + body.job_id, "cost": 0.05}
    monkeypatch.setattr("app.autopilot.resume", resume)
    monkeypatch.setattr(advance, "WORKERS", 1)  # SQLite has one writer
    monkeypatch.setattr(direct, "find", lambda *a: None)
    monkeypatch.setattr(advance, "fetch_public", lambda *a, **k: pytest.fail("no page should be opened"))
    return calls


def go(now=NOW, seconds=280):
    return advance.build(time.monotonic() + seconds, now)


def test_only_fresh_jobs_from_the_apply_list_best_match_first(made):
    low = _job("Low Intern", "https://x.example/1", relevance=50, **FRESH)
    top = _job("Top Intern", "https://x.example/2", relevance=90, **FRESH)
    _job("Date Only Intern", "https://x.example/3", relevance=40, posted_at=datetime(2026, 12, 23, tzinfo=timezone.utc), description=FULL)
    for i, kw in enumerate(({"posted_at": NOW - timedelta(hours=25)}, {"posted_at": None}, {"international": True}, {"dismissed": True}, {"eligibility": "no"},
                            {"auto_state": "applied"}, {"auto_resume_id": 7})):
        _job(f"Out {i}", f"https://x.example/out{i}", **{**FRESH, **kw})
    sent = _job("Sent Intern", "https://x.example/9", **FRESH)
    with db.session_scope() as s:
        s.add(Application(job_id=sent, stage="Applied", applied_at=NOW))
    assert go() == {"built": 2, "no_text": 0, "failed": 0}
    assert made == [top, low]  # a midnight stamp 41 hours ago is outside the window
    assert go() is None  # nothing is made twice


def test_on_the_plan_a_job_found_lately_gets_one_whatever_its_date_says(monkeypatch):
    late = _job("Date Only Intern", "https://x.example/1", relevance=90, posted_at=datetime(2026, 12, 23, tzinfo=timezone.utc), description=FULL)
    undated = _job("Undated Intern", "https://x.example/2", relevance=80, posted_at=None, description=FULL)
    old = _job("Old Intern", "https://x.example/3", relevance=99, **FRESH)
    with db.session_scope() as s:
        s.get(Job, late).first_seen_at = s.get(Job, undated).first_seen_at = NOW - timedelta(hours=20)
        s.get(Job, old).first_seen_at = NOW - timedelta(days=4)
    with db.session_scope() as s:
        assert [j.id for j in advance.waiting(s, NOW)] == [old]  # each costs money: only what was posted in the last 24 hours
        monkeypatch.setattr(advance.chatgpt, "keys_off", lambda settings=None: True)
        assert [j.id for j in advance.waiting(s, NOW)] == [late, undated]


def test_a_job_without_its_whole_description_is_tried_again_later(made):
    board = _job("Board Intern", "https://www.linkedin.com/jobs/view/1", posted_at=NOW - timedelta(hours=2), description="Category: Engineering.")
    cut = _job("Cut Intern", "https://ca.indeed.com/viewjob?jk=1", posted_at=NOW - timedelta(hours=2), description=FULL + " Show more")
    assert go() == {"built": 0, "no_text": 2, "failed": 0} and not made
    assert go(NOW + timedelta(hours=1)) is None
    with db.session_scope() as s:
        s.get(Job, board).description = s.get(Job, cut).description = FULL
    assert go(NOW + timedelta(hours=9))["built"] == 2


def test_the_employers_own_posting_replaces_a_summary(made, monkeypatch):
    jid = _job("Board Intern", "https://www.linkedin.com/jobs/view/1", posted_at=NOW - timedelta(hours=2), description="Short.")
    monkeypatch.setattr(direct, "find", lambda *a: {"url": "https://jobs.lever.co/acme/1", "jd": FULL})
    assert go()["built"] == 1
    with db.session_scope() as s:
        j = s.get(Job, jid)
        assert j.direct_url == "https://jobs.lever.co/acme/1" and j.description == FULL


def test_money_and_count_limits(made, monkeypatch):
    for i in range(6):
        _job(f"Intern {i}", f"https://x.example/{i}", **FRESH)
    with db.session_scope() as s:
        update_settings(s, {"advance": {"most": 2}})
    assert go()["built"] == 2 and go() is None
    with db.session_scope() as s:  # little is left of the month: 8 days share 80% of it
        update_settings(s, {"advance": {"most": 40}, "budget": {"ai_monthly": 1.5}})
        assert advance.share(s, get_settings(s), NOW, 0) == pytest.approx(0.15)
    assert go()["built"] == 1  # 2 x $0.05 already used
    with db.session_scope() as s:
        update_settings(s, {"advance": {"on": False}, "budget": {"ai_monthly": 21.0}})
    assert go() is None


def test_what_you_spend_yourself_comes_first():
    with db.session_scope() as s:
        budget.record(s, "ai", 2.5, "tailor:x")
        s.flush()
        assert advance.share(s, DEFAULT_SETTINGS, datetime.now(timezone.utc), 0) == 0


def test_it_stops_when_time_or_money_runs_out(made, monkeypatch):
    ids = [_job(f"Intern {i}", f"https://x.example/{i}", **FRESH) for i in range(3)]
    assert go(seconds=60) is None and not made

    def broke(body):
        made.append(body.job_id)
        raise HTTPException(402, "Monthly ai cap reached")
    monkeypatch.setattr("app.autopilot.resume", broke)
    go()
    assert made == ids[:1]
    with db.session_scope() as s:
        assert s.get(Job, ids[0]).ahead_at is None  # tried again when there is money

    def bad(body):
        raise HTTPException(422, "not one page")
    monkeypatch.setattr("app.autopilot.resume", bad)
    assert go()["failed"] == 3 and go(NOW + timedelta(hours=9)) is None  # never paid for again


def test_a_mac_that_slept_starts_what_is_due_soon_after_waking():
    from app import scheduler
    looks = []

    class Clock:
        running = True

        def wakeup(self):
            looks.append(1)
            self.running = len(looks) < 3
    scheduler._look_again(Clock(), every=0)
    assert len(looks) == 3


def test_two_ticks_never_make_the_same_resume(made):
    jid = _job("Intern", "https://x.example/1", **FRESH)
    assert advance._claim(jid, NOW)
    with db.session_scope() as s:
        assert not advance.waiting(s, NOW + timedelta(minutes=5))
        assert len(advance.waiting(s, NOW + timedelta(hours=2))) == 1  # the first one was cut off
        s.get(Job, jid).auto_resume_id = 5
    assert not advance._claim(jid, NOW + timedelta(hours=2))  # made by the other one in the meantime


LD = '<script type="application/ld+json">%s</script>'


def _site(monkeypatch, pages):
    seen = []

    def fetch(url, headers, check=None, **k):
        seen.append(url)
        while True:
            if check and not check(url):
                raise advance.BlockedAddress("left alone")
            got = pages.get(url, (404, ""))
            if got[0] != 302:
                return got
            url = got[1]
    monkeypatch.setattr(advance, "fetch_public", fetch)
    return seen


def test_reading_an_employers_page(monkeypatch):
    page = LD % json.dumps({"@graph": [{"@type": "Organization"}, {"@type": "JobPosting", "title": "Data Intern, Toronto", "description": f"<p>{FULL}</p><ul><li>Hidden part</li></ul>"}]})
    u = "https://careers.acme.example/job/1"
    _site(monkeypatch, {u: (200, page)})
    assert "Hidden part" in advance.read_employer(u, "Data Intern")
    assert advance.read_employer(u, "Chef de cuisine") == ""  # another job's page
    _site(monkeypatch, {u: (200, page), "https://careers.acme.example/robots.txt": (200, "User-agent: *\nDisallow: /job/")})
    assert advance.read_employer(u, "Data Intern") == ""
    _site(monkeypatch, {u: (200, page), "https://careers.acme.example/robots.txt": (403, "")})
    assert advance.read_employer(u, "Data Intern") == ""
    seen = _site(monkeypatch, {u: (302, "https://www.linkedin.com/jobs/view/1"), "https://www.linkedin.com/jobs/view/1": (200, page)})
    assert advance.read_employer(u, "Data Intern") == "" and not any("linkedin" in x for x in seen)


def test_a_description_marked_in_parts_is_put_together():
    page = (f'<h1 itemprop="title">Data Intern</h1><span itemprop="description" class="a"><p>{FULL}<br>R&amp;D</p></span><p>Cookies</p>'
            '<span itemprop="description"><ul><li>Second part</li></ul></span><footer>Footer</footer>')
    got = advance.posting(page)
    assert got["title"] == "Data Intern" and "R&D" in got["desc"] and "Second part" in got["desc"]
    assert "Cookies" not in got["desc"] and "Footer" not in got["desc"]
    assert advance.posting("<p>Careers</p>") is None


def test_a_refused_address_is_never_connected_to(monkeypatch):
    from app import security
    monkeypatch.setattr(security, "_public_ip", lambda *a: pytest.fail("connected"))
    with pytest.raises(security.BlockedAddress):
        security.fetch_public("https://x.example/a", {}, check=lambda u: False)


def test_the_tick_makes_them_and_settings_show_it(made, monkeypatch):
    monkeypatch.setattr(cron, "_tick_one", lambda *a, **k: {})  # by the real clock this would start a real job search at lunchtime
    _job("Intern", "https://x.example/1", **{**FRESH, "posted_at": datetime.now(timezone.utc) - timedelta(hours=1)})
    assert cron.tick()["resumes"]["built"] == 1
    from app.main import app
    c = TestClient(app)
    d = c.get("/api/advance").json()
    assert d["today"]["built"] == 1 and d["ready"] == 1 and d["waiting"] == 0
    assert c.put("/api/advance", json={"on": False, "most": 5}, headers={"X-JR": "1"}).json()["on"] is False
    assert c.put("/api/advance", json={"on": True, "most": 500}, headers={"X-JR": "1"}).status_code == 422
    assert c.get("/api/jobs").status_code == 200
