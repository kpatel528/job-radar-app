from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import db
from app.models import Company, Job


def test_posted_within_filter():
    now = datetime.now(timezone.utc)
    with db.session_scope() as s:
        c = Company(name="Acme", norm_name="acme")
        s.add(c)
        s.flush()
        for i, age in enumerate([0.3, 2, 10, None]):
            s.add(Job(company_id=c.id, title=f"Job {i}", norm_title=f"job {i}", canonical_key=f"k{i}", locations=[],
                      posted_at=now - timedelta(days=age) if age is not None else None))
    from app.main import app
    c = TestClient(app, base_url="https://testserver", headers={"X-JR": "1"})
    def titles(d):
        return sorted(j["title"] for j in c.get(f"/api/jobs?tab=all&only_new=false&posted_days={d}").json()["jobs"])
    assert titles(1) == ["Job 0"]
    assert titles(3) == ["Job 0", "Job 1"]
    assert titles(0) == ["Job 0", "Job 1", "Job 2", "Job 3"]

    def hours(h):
        return sorted(j["title"] for j in c.get(f"/api/jobs?tab=all&only_new=false&posted_hours={h}").json()["jobs"])
    assert hours(5) == []
    assert hours(8) == ["Job 0"]
    assert hours(49) == ["Job 0", "Job 1"]
    assert hours(241) == ["Job 0", "Job 1", "Job 2"]
    assert c.get("/api/jobs?posted_hours=-1").status_code == 422


def test_date_only_uses_midnight_without_an_extra_day():
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    with db.session_scope() as s:
        c = Company(name="Acme", norm_name="acme")
        s.add(c)
        s.flush()
        for back in range(6):
            s.add(Job(company_id=c.id, title=f"Day {back}", norm_title=f"day {back}", canonical_key=f"d{back}", locations=[], posted_at=today - timedelta(days=back)))
        s.add(Job(company_id=c.id, title="Timed", norm_title="timed", canonical_key="t", locations=[], posted_at=datetime.now(timezone.utc) - timedelta(hours=24, minutes=5)))
    from app.main import app
    c = TestClient(app, base_url="https://testserver", headers={"X-JR": "1"})
    def titles(d):
        return sorted(j["title"] for j in c.get(f"/api/jobs?tab=all&only_new=false&posted_days={d}").json()["jobs"])
    assert titles(1) == ["Day 0"]
    assert titles(3) == ["Day 0", "Day 1", "Day 2", "Timed"]


def test_filters_and_theme_are_kept_with_the_account():
    from app.main import app
    c = TestClient(app, base_url="https://testserver", headers={"X-JR": "1"})
    assert c.get("/api/me").json()["view"] is None
    v = {"tab": "all", "kind": "", "onlyNew": False, "showInelig": True, "hideApplied": True, "posted": "36h", "sort": "newest", "theme": "dark"}
    assert c.post("/api/view", json=v).status_code == 200 and c.get("/api/me").json()["view"] == v
    c.post("/api/view", json={**v, "posted": ""})
    assert c.get("/api/me").json()["view"]["posted"] == ""
    assert c.post("/api/view", json={**v, "posted": "<b>"}).status_code == 422


def test_the_to_apply_tab_and_the_extension_show_the_same_jobs():
    """Both said "last 64 hours" and still differed: skipped, closed and foreign jobs counted in one and not the other."""
    from app import autopilot
    from app.main import app
    from app.models import Application
    from tests.test_autopilot import _job
    now = datetime.now(timezone.utc)
    kinds = {"plain": {}, "unclear": {"eligibility": "unclear"}, "at 63h": {"posted_at": now - timedelta(hours=63)}, "waiting for you": {"auto_state": "needs"},
             "saved": {}, "not fitting": {"eligibility": "no"}, "at 65h": {"posted_at": now - timedelta(hours=65)}, "no date": {"posted_at": None},
             "skipped": {"auto_state": "skipped"}, "expired": {"auto_state": "closed"}, "abroad": {"international": True}, "dismissed": {"dismissed": True}, "closed": {"status": "closed"},
             "deadline over": {"deadline": "2020-01-01"}, "applied": {}, "seen before": {"is_new": False}}
    ids = {k: _job(title=k, url=f"https://job-boards.greenhouse.io/acme/jobs/{700 + i}", company=f"Company {i}", **kw) for i, (k, kw) in enumerate(kinds.items())}
    with db.session_scope() as s:
        s.add_all([Application(job_id=ids["applied"], stage="Applied", applied_at=now), Application(job_id=ids["saved"], stage="Saved")])
    c = TestClient(app)

    def tab(more=""):
        r = c.get(f"/api/jobs?tab=apply{more}").json()
        assert r["counts"]["apply"] == len(r["jobs"])
        return {j["title"] for j in r["jobs"]}
    ext = autopilot.queue(limit=1000, order="newest")["jobs"]
    recent = {j["title"] for j in ext if j["posted_at"] and datetime.fromisoformat(j["posted_at"]) >= now - timedelta(hours=64)}
    assert tab("&posted_hours=64") == recent == {"plain", "unclear", "at 63h", "waiting for you", "saved", "seen before"}
    assert tab() == {j["title"] for j in ext} == recent | {"at 65h", "no date"}
    # ticking the page's other boxes neither adds nor hides anything here
    assert tab("&show_ineligible=true&hide_applied=true&only_new=true") == tab()
    assert "skipped" in {j["title"] for j in c.get("/api/jobs?tab=all&only_new=false").json()["jobs"]}  # still there under Everything


def test_a_long_list_is_not_cut_short_for_the_extension():
    from app import autopilot
    with db.session_scope() as s:
        c = Company(name="Acme", norm_name="acme")
        s.add(c)
        s.flush()
        s.add_all([Job(company_id=c.id, title=f"Job {i}", norm_title=f"job {i}", canonical_key=f"k{i}", locations=[], eligibility="ok", apply_url=f"https://example.com/{i}") for i in range(1005)])
    assert len(autopilot.queue(limit=5000, order="newest")["jobs"]) == 1005
    assert len(autopilot.queue(limit=-1)["jobs"]) == 1
