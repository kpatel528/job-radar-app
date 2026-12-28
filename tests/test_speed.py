"""Pages must not get slower query by query as the lists grow, and long lists come in parts."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from app import db, reminders, secrets
from app.models import (
    Application,
    Assessment,
    Company,
    Contact,
    Document,
    Interview,
    Job,
    JobEmail,
    JobSource,
    Lead,
    Reminder,
    Run,
    SourceRun,
)
from app.settings_store import get_settings

NOW = datetime.now(timezone.utc)
PAGES = ["/api/status", "/api/jobs?tab=all&only_new=false", "/api/applications", "/api/runs", "/api/reminders", "/api/insights", "/api/calendar", "/api/documents",
         "/api/tailor", "/api/emails", "/api/network", "/api/inventory"]


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app, base_url="https://testserver", headers={"X-JR": "1"})


def _fill(n: int, start: int = 0):
    with db.session_scope() as s:
        for i in range(start, start + n):
            c = Company(name=f"Co {i}", norm_name=f"co {i}")
            run, lead = Run(kind="manual", status="success"), Lead(name=f"Lead {i}", norm_name=f"lead {i}", mode="near", source="Test")
            s.add_all([c, run, lead])
            s.flush()
            j = Job(company_id=c.id, title=f"Job {i}", norm_title=f"job {i}", canonical_key=f"k{i}", locations=[], relevance=float(i % 7) if i % 5 else None,
                    first_seen_at=NOW - timedelta(minutes=i % 3), posted_at=NOW - timedelta(days=i % 4) if i % 6 else None,
                    deadline=(NOW + timedelta(days=5)).date().isoformat())
            s.add(j)
            s.flush()
            d = Document(name=f"r{i}.tex", kind="resume_tex", path=f"r{i}.tex", sha256="0", meta={"company": c.name})
            s.add_all([JobSource(job_id=j.id, source_key="x:y", source_job_id=str(i)), SourceRun(run_id=run.id, source_key="x:y"), d])
            s.flush()
            a = Application(job_id=j.id, stage="Applied" if i % 2 else "Saved", applied_at=NOW - timedelta(days=30) if i % 2 else None, resume_version_id=d.id)
            s.add(a)
            s.flush()
            d.application_id = a.id
            s.add_all([Interview(application_id=a.id, at=NOW + timedelta(days=3)), Assessment(application_id=a.id, due_at=NOW + timedelta(days=4)),
                       JobEmail(message_id=f"m{i}", at=NOW, sender="a@b.co", subject="Hi", category="action", application_id=a.id, job_id=j.id),
                       Contact(lead_id=lead.id, mode="near", kind="person", status="new", picked_on="2026-01-01", who_enc=secrets.encrypt('{"name": "Ann Lee", "email": "a@b.co"}'))])


def _count(fn) -> int:
    n = []
    def seen(*a):
        n.append(1)
    event.listen(db.engine, "before_cursor_execute", seen)
    try:
        fn()
    finally:
        event.remove(db.engine, "before_cursor_execute", seen)
    return len(n)


def test_the_number_of_queries_does_not_grow_with_the_rows(client):
    def measure():
        out = {}
        for p in PAGES:
            client.get(p)  # the first call of a page may write its own marks, which other pages read
        for p in PAGES:
            out[p] = _count(lambda p=p: client.get(p).raise_for_status())
        return out
    _fill(10)
    few = measure()
    _fill(90, start=10)
    many = measure()
    assert many == few


def test_reminders_already_made_are_looked_up_once_and_never_doubled():
    _fill(40)
    def go():
        with db.session_scope() as s:
            reminders.generate(s, get_settings(s))
    go()
    with db.session_scope() as s:
        keys = s.execute(select(Reminder.dedup_key)).scalars().all()
    assert len(keys) > 100
    assert _count(go) < 20
    with db.session_scope() as s:
        assert sorted(s.execute(select(Reminder.dedup_key)).scalars()) == sorted(keys)


@pytest.mark.parametrize("sort", ["best", "newest"])
def test_show_more_gives_every_job_once_in_the_same_order(client, sort):
    _fill(60)
    q = f"/api/jobs?tab=all&only_new=false&show_ineligible=true&sort={sort}"
    whole = [j["id"] for j in client.get(q + "&limit=500").json()["jobs"]]
    got, after = [], 0
    while True:
        r = client.get(f"{q}&limit=7&after={after}").json()
        got += [j["id"] for j in r["jobs"]]
        if not r["more"]:
            break
        after = got[-1]
        client.post(f"/api/jobs/{after}/dismiss").raise_for_status()  # removing a job between two pages must not skip the next one
    assert got == whole and len(whole) == 60
    assert client.get(q + "&after=999999").status_code == 404


def test_no_list_hands_over_ten_thousand_rows(client):
    assert client.get("/api/jobs?limit=10000").status_code == 422
    assert client.get("/api/documents?limit=10000").status_code == 422


def test_pictures_are_webp_and_keep_their_place(client):
    import re

    from app.main import WEB_DIR
    html = (WEB_DIR / "guide.html").read_text()
    pics = re.findall(r"<img [^>]*>", html)
    assert pics and all('loading="lazy"' in p and re.search(r'width="\d+" height="\d+"', p) and ".webp" in p for p in pics)
    r = client.get("/static/guide/jobs.webp")
    assert r.headers["content-type"] == "image/webp" and r.content[8:12] == b"WEBP"
