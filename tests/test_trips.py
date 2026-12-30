"""How many database trips a page makes, and that remembering what was read never shows old or someone else's data."""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import event

from app import db, memo, secrets, storage, tenancy
from app.models import Application, Contact, Job, JobEmail, Lead, Reminder, utcnow
from app.settings_store import update_settings
from tests.conftest import ORIG_SECRETS_GET
from tests.test_autopilot import _job

H = {"X-JR": "1"}


@pytest.fixture()
def cloudlike(monkeypatch):
    """Keys and files in the database, as on the live site."""
    monkeypatch.setenv("JR_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("JR_DB_STORAGE", "1")
    monkeypatch.setattr(secrets, "get", ORIG_SECRETS_GET)
    from app.main import app
    return TestClient(app)


def _fill(n: int):
    for i in range(n):
        jid = _job(title=f"Data Intern {i}", url=f"https://job-boards.greenhouse.io/acme/jobs/{900 + i}", company=f"Company {i}", description="x" * 500)
        with db.session_scope() as s:
            a = Application(job_id=jid, stage="Applied")
            s.add(a)
            s.flush()
            s.add(JobEmail(message_id=f"m{i}", at=utcnow(), sender="a@example.com", subject="s", category="applied", application_id=a.id, job_id=jid))


def _trips(client, path: str) -> tuple[int, int]:
    n = [0, 0]

    def asked(*_):
        n[0] += 1

    def opened(*_):
        n[1] += 1
    event.listen(db.engine, "after_cursor_execute", asked)
    event.listen(db.engine, "begin", opened)
    try:
        assert client.get(path).status_code == 200
    finally:
        event.remove(db.engine, "after_cursor_execute", asked)
        event.remove(db.engine, "begin", opened)
    return n[0], n[1]


@pytest.mark.parametrize(("path", "most"), [("/api/jobs?tab=all&only_new=false", 6), ("/api/applications", 6), ("/api/emails", 6), ("/api/network", 10)])
def test_a_page_opens_one_connection_and_more_rows_cost_no_more_trips(cloudlike, path, most):
    _fill(2)
    with db.session_scope() as s:
        update_settings(s, {"network": {"address": "1 Example Street"}})  # an account that has saved something
    cloudlike.get(path)  # the first visit writes its own marks
    few = _trips(cloudlike, path)
    with db.session_scope() as s:
        for m in (JobEmail, Application, Job):
            s.query(m).delete()
    _fill(9)
    many = _trips(cloudlike, path)
    assert few[1] == many[1] == 1
    assert many[0] <= few[0] <= most


@pytest.mark.parametrize("path", ["/api/jobs?tab=all", "/api/applications", "/api/emails", "/api/network", "/api/advance", "/api/status"])
def test_a_page_that_only_shows_things_waits_for_no_lock(cloudlike, monkeypatch, path):
    monkeypatch.setattr("app.cron.lock_user", lambda s, area: pytest.fail("a lock costs a trip, and waits behind a running job"))
    assert cloudlike.get(path).status_code == 200


def test_a_new_key_or_file_shows_on_the_very_next_page(cloudlike):
    assert cloudlike.get("/api/applications").json()["gmail"] is False
    secrets.set("gmail_address", "asha@example.com")
    secrets.set("gmail_app_password", "abcdabcdabcdabcd")
    assert cloudlike.get("/api/applications").json()["gmail"] is True
    assert cloudlike.get("/api/status").json()["secrets"]["gmail_address"] is True
    secrets.delete("gmail_app_password")
    assert cloudlike.get("/api/applications").json()["gmail"] is False


def test_a_change_during_a_request_is_not_hidden(cloudlike):
    tok = memo.start()
    try:
        storage.put("bank.yaml", b"old")
        assert storage.get("bank.yaml") == b"old"
        storage.put("bank.yaml", b"new")
        assert storage.get("bank.yaml") == b"new"
        secrets.set("hunter_api_key", "one")
        assert secrets.get("hunter_api_key") == "one"
        secrets.set("hunter_api_key", "two")
        assert secrets.get("hunter_api_key") == "two"
    finally:
        memo.stop(tok)
    assert memo.get("key", "hunter_api_key") is memo.MISSING


def test_what_is_remembered_belongs_to_one_account(cloudlike):
    secrets.set("hunter_api_key", "owners")
    storage.put("bank.yaml", b"owners")
    _fill(1)
    with db.session_scope() as s:
        s.query(Job).update({"top_pick_run_id": 7})
        s.add(Reminder(kind="x", due_at=utcnow(), message="m", dedup_key="k"))
    tok = memo.start()
    try:
        with db.session_scope() as s:
            memo.warm(s, settings=("app",), files=("bank.yaml",), keys=True)
        assert secrets.get("hunter_api_key") == "owners"
        with tenancy.acting_as(2):
            assert secrets.get("hunter_api_key") is None and storage.get("bank.yaml") is None
            from app.main import status
            st = status()
            assert st["emails_todo"] == 0 and st["latest_top_run"] is None and not st["secrets"]["hunter_api_key"] and not st["reminders_due"]
        assert status()["emails_todo"] == 1 and status()["latest_top_run"] == 7
    finally:
        memo.stop(tok)


def test_keys_stay_encrypted_in_memory(cloudlike):
    secrets.set("hunter_api_key", "plain-text-key")
    tok = memo.start()
    try:
        with db.session_scope() as s:
            memo.warm(s, keys=True)
        assert "plain-text-key" not in str(memo._mem.get())
    finally:
        memo.stop(tok)


def test_letters_and_picks_are_counted_together(cloudlike):
    from app import network, outbox
    now = utcnow()
    with db.session_scope() as s:
        lead = Lead(name="Example", norm_name="example", mode="near", website="https://example.com")
        s.add(lead)
        s.flush()
        s.add(Contact(lead_id=lead.id, mode="near", kind="inbox", status="sent", contacted_at=now, picked_on=now.astimezone(network.TZ).date().isoformat()))
        s.add(Contact(lead_id=lead.id, mode="near", kind="inbox", status="bounced", contacted_at=now))
        s.flush()
        assert network.today(s, now) == (network.used_today(s, now), outbox.sent_today(s, now)) == (1, 2)
        assert network.written_to(s) == network.written_to(s, network.history(s)) != {}


def test_only_a_connection_that_lay_idle_is_checked(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.pool import QueuePool
    eng = create_engine("sqlite://", poolclass=QueuePool, pool_size=1)
    db._ping_when_idle(eng)
    pings, now, alive = [], [1000.0], [True]
    monkeypatch.setattr(eng.dialect, "do_ping", lambda c: pings.append(1) or alive[0])
    monkeypatch.setattr(db.time, "time", lambda: now[0])
    with eng.connect() as c:
        first = c.connection.dbapi_connection
    with eng.connect():
        assert not pings  # just used
    now[0] += 60
    with eng.connect() as c:
        assert len(pings) == 1 and c.connection.dbapi_connection is first
    now[0] += 60
    alive[0] = False
    monkeypatch.setattr(eng.dialect, "do_ping", lambda c: pings.append(1) or False)
    with eng.connect() as c:
        assert c.connection.dbapi_connection is not first and c.exec_driver_sql("SELECT 1").scalar() == 1
