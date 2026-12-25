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


def test_a_date_with_no_time_counts_as_the_end_of_that_day():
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
    assert titles(1) == ["Day 0", "Day 1"]
    assert titles(3) == ["Day 0", "Day 1", "Day 2", "Day 3", "Timed"]
