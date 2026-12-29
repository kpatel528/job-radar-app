"""Cloud mode, login/CSRF, API-key input boxes, Discord bot buttons, cron tick."""
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import bank as B
from app import cron, db, discord_bot, documents, notify, secrets, tenancy
from app.models import Application, Company, Job, Reminder, Run, SecretValue, User
from app.settings_store import get_settings, update_settings

from .conftest import ORIG_SECRETS_GET

H = {"X-JR": "1"}


def _job(s, title="Data Analyst Intern"):
    k = f"{title}-{time.time_ns()}"
    c = Company(name="Acme", norm_name="acme-" + k)
    s.add(c)
    s.flush()
    j = Job(company_id=c.id, title=title, norm_title=title.lower(), canonical_key=k, apply_url="https://example.com/j",
            locations=["Toronto, ON"], relevance=81, track="B", eligibility="ok")
    s.add(j)
    s.flush()
    return j


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app)  # no `with`: startup (real DB + scheduler) does not run


@pytest.fixture
def db_keys(monkeypatch):
    monkeypatch.setenv("JR_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr("app.secrets.get", ORIG_SECRETS_GET)
    for k in list(secrets.CATALOG):
        monkeypatch.delenv(k.upper().replace("-", "_"), raising=False)


def test_api_keys_input_boxes_store_encrypted_and_never_return_values(client, db_keys):
    r = client.post("/api/secrets/anthropic_api_key", json={"value": "sk-ant-secret-123"}, headers=H)
    assert r.status_code == 200
    with db.session_scope() as s:
        row = s.get(SecretValue, "anthropic_api_key")
        assert "sk-ant-secret-123" not in row.value_enc
    assert secrets.get("anthropic_api_key") == "sk-ant-secret-123"
    listing = client.get("/api/secrets").text
    assert "sk-ant-secret-123" not in listing and '"set":true' in listing.replace(" ", "")
    assert client.post("/api/secrets/not_a_key", json={"value": "x"}, headers=H).status_code == 404
    assert client.post("/api/secrets/discord_webhook_system", json={"value": "https://evil.example/x"}, headers=H).status_code == 400
    assert client.delete("/api/secrets/anthropic_api_key", headers=H).status_code == 200
    assert secrets.get("anthropic_api_key") is None


def test_csrf_header_required_for_changes(client):
    assert client.post("/api/run").status_code == 403
    assert client.get("/api/secrets").status_code == 200


def test_login_required_when_password_set(client, monkeypatch):
    monkeypatch.setenv("JR_PASSWORD", "correct horse battery")
    monkeypatch.setenv("JR_MASTER_KEY", Fernet.generate_key().decode())
    assert client.get("/api/status").status_code == 401
    assert client.get("/", follow_redirects=False).status_code == 303
    assert client.post("/api/login", json={"password": "nope"}).status_code == 401
    r = client.post("/api/login", json={"password": "correct horse battery"})
    assert r.status_code == 200 and "jr_session" in r.cookies
    assert client.get("/api/secrets").status_code == 200
    client.cookies.clear()
    client.cookies.set("jr_session", "9999999999.forged")
    assert client.get("/api/secrets").status_code == 401


def test_login_lockout_after_repeated_failures(client, monkeypatch):
    monkeypatch.setenv("JR_PASSWORD", "pw-pw-pw-pw")
    for _ in range(8):
        client.post("/api/login", json={"password": "bad"})
    assert client.post("/api/login", json={"password": "pw-pw-pw-pw"}).status_code == 429


def test_db_storage_bank_and_documents(monkeypatch):
    monkeypatch.setenv("JR_DB_STORAGE", "1")
    bk = B.empty_bank()
    bk["contact"]["name"] = "Test Person"
    B.save(bk)
    assert B.load()["contact"]["name"] == "Test Person"
    with db.session_scope() as s:
        d = documents.store(s, "transcript", "t.pdf", b"%PDF-secret")
        assert d.path.startswith("db:") and d.encrypted
        assert documents.read(d) == b"%PDF-secret"
        documents.remove(d)
        with pytest.raises(FileNotFoundError):
            documents.read(d)


def _signed(client, key, payload):
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    sig = key.sign(ts.encode() + body).hex()
    return client.post("/api/discord/interactions", content=body,
                       headers={"X-Signature-Ed25519": sig, "X-Signature-Timestamp": ts, "Content-Type": "application/json"})


def test_discord_interactions_endpoint_verifies_and_acts_only_for_owner(client, monkeypatch):
    key = Ed25519PrivateKey.generate()
    from cryptography.hazmat.primitives import serialization
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    monkeypatch.setattr("app.secrets.get", lambda n: pub if n == "discord_public_key" else None)
    # bad signature -> 401
    bad = client.post("/api/discord/interactions", content=b'{"type":1}',
                      headers={"X-Signature-Ed25519": "00" * 64, "X-Signature-Timestamp": str(int(time.time()))})
    assert bad.status_code == 401
    assert _signed(client, key, {"type": 1}).json() == {"type": 1}
    with db.session_scope() as s:
        jid = _job(s).id
        update_settings(s, {"discord": {"owner_user_id": "111"}})
    click = {"type": 3, "data": {"custom_id": f"jr:job:save:{jid}"}, "member": {"user": {"id": "222"}}, "message": {"content": "🔥 job"}}
    r = _signed(client, key, click).json()
    assert r["type"] == 4 and "Only the owner" in r["data"]["content"]
    click["member"]["user"]["id"] = "111"
    r = _signed(client, key, click).json()
    assert r["type"] == 7 and "Saved" in json.dumps(r["data"]["components"])
    with db.session_scope() as s:
        assert s.query(Application).filter_by(job_id=jid).count() == 1


def test_discord_closing_needs_second_confirmation():
    with db.session_scope() as s:
        j = _job(s)
        a = Application(job_id=j.id, stage="Applied")
        s.add(a)
        s.flush()
        rm = Reminder(application_id=a.id, kind="closed_check", dedup_key="cc1", due_at=datetime.now(timezone.utc),
                      message="Closed?", needs_confirm=True)
        s.add(rm)
        s.flush()
        update_settings(s, {"discord": {"owner_user_id": "111"}})
        st = get_settings(s)
        who = {"user": {"id": "111"}}
        r1 = discord_bot.handle_interaction(s, st, {"type": 3, "data": {"custom_id": f"jr:rem:confirm:{rm.id}"}, **who})
        assert r1["type"] == 4 and a.stage == "Applied"  # only asked
        assert "confirm2" in json.dumps(r1)
        discord_bot.handle_interaction(s, st, {"type": 3, "data": {"custom_id": f"jr:rem:confirm2:{rm.id}"}, **who})
        assert a.stage == "Closed" and a.outcome == "Position closed" and rm.done


def test_discord_owner_claim_is_one_time_and_expires():
    with db.session_scope() as s:
        update_settings(s, {"discord": {"claim": {"nonce": "abc", "expires": time.time() + 60}}})
        st = get_settings(s)
        r = discord_bot.handle_interaction(s, st, {"type": 3, "data": {"custom_id": "jr:claim:wrong"}, "user": {"id": "5"}})
        assert "expired" in r["data"]["content"]
        discord_bot.handle_interaction(s, st, {"type": 3, "data": {"custom_id": "jr:claim:abc"}, "user": {"id": "5"}})
        st = get_settings(s)
        assert st["discord"]["owner_user_id"] == "5"
        r = discord_bot.handle_interaction(s, st, {"type": 3, "data": {"custom_id": "jr:claim:abc"}, "user": {"id": "6"}})
        assert get_settings(s)["discord"]["owner_user_id"] == "5"


def test_select_menu_saves_several_jobs():
    with db.session_scope() as s:
        ids = [_job(s, f"Role {i}").id for i in range(3)]
        update_settings(s, {"discord": {"owner_user_id": "1"}})
        r = discord_bot.handle_interaction(s, get_settings(s), {"type": 3, "user": {"id": "1"},
                                                                 "data": {"custom_id": "jr:jobs:save", "values": [str(i) for i in ids[:2]]}})
        assert r["data"]["flags"] == 64 and s.query(Application).count() == 2


def test_delivery_uses_bot_with_buttons_when_configured(monkeypatch):
    sent = []
    monkeypatch.setattr("app.secrets.get", lambda n: "tok" if n == "discord_bot_token" else None)
    monkeypatch.setattr(discord_bot, "send", lambda st, ch, content, ping=False, buttons=None, selects=None: sent.append((ch, buttons, selects)))
    with db.session_scope() as s:
        update_settings(s, {"discord": {"channel_ids": {"urgent": "123"}}})
        j = _job(s)
        notify.queue(s, get_settings(s), "urgent", "u1", "hi", buttons=discord_bot.job_buttons(j))
        notify.queue(s, get_settings(s), "reminders", "r1", "no channel id, no webhook")
    with db.session_scope() as s:
        out = notify.deliver_due(s)
        assert out["sent"] == 1 and out["no_destination"] == 1
        assert sent[0][0] == "urgent" and any(b.get("custom_id", "").startswith("jr:job:save") for b in sent[0][1])
        comps = discord_bot.components(sent[0][1])
        assert comps[0]["components"][-1]["style"] == 5  # link button last


def test_cron_tick_runs_due_slot_once(monkeypatch):
    calls = []
    monkeypatch.setattr("app.pipeline.run_pipeline", lambda kind: calls.append(kind) or {"status": "ok"})
    from app.config import TZ
    eleven_ten = datetime.now(TZ).replace(hour=11, minute=10, second=0, microsecond=0).astimezone(timezone.utc)
    out = cron.tick(now=eleven_ten)
    assert calls == ["scheduled"] and out["slot"] == "11:00"


def test_cron_endpoint_needs_secret(client, monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    monkeypatch.setattr("app.pipeline.run_pipeline", lambda kind: {"status": "ok"})
    assert client.get("/api/cron/tick/05").status_code == 401
    assert client.get("/api/cron/tick/05", headers={"Authorization": "Bearer s3cret"}).status_code == 200


# ---------------- a search that was cut off, and accounts that share the 5 minutes ----------------
def _run(started, status="success", secs=120, uid=1, **stats):
    with tenancy.acting_as(uid), db.session_scope() as s:
        s.add(Run(kind="scheduled", started_at=started, finished_at=None if status == "running" else started + timedelta(seconds=secs), status=status, stats=stats))


def test_a_search_that_was_cut_off_is_done_again():
    at = datetime(2026, 7, 6, 15, 5, tzinfo=timezone.utc)  # 11:05 in Toronto
    _run(at, "running")
    with db.session_scope() as s:
        assert cron.due_run_slot(s, get_settings(s), at + timedelta(minutes=4)) is None  # still going
        assert cron.due_run_slot(s, get_settings(s), at + timedelta(hours=1)) == "11:00"
    _run(at + timedelta(hours=1))
    with db.session_scope() as s:
        assert cron.due_run_slot(s, get_settings(s), at + timedelta(hours=2)) is None
        first = s.execute(select(Run).order_by(Run.id)).scalars().first()
        assert first.status == "failed" and first.finished_at and first.stats["cut_off"]


def test_a_second_account_waits_for_the_next_hour_when_the_first_used_up_the_time(monkeypatch):
    at, clock, ran = datetime(2026, 7, 6, 15, 5, tzinfo=timezone.utc), [0.0], []
    with db.session_scope() as s:
        s.add(User(id=2, email="sam@example.com", pw_hash="x"))
    for uid in (1, 2):
        _run(at - timedelta(days=1), secs=200, uid=uid)

    def search(kind):
        ran.append(tenancy.current())
        _run(now[0], uid=tenancy.current())
        clock[0] += 196
        return {"status": "success"}
    now = [at]
    monkeypatch.setattr(cron.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr("app.pipeline.run_pipeline", search)
    for f in ("sheets_due", "emails_due"):
        monkeypatch.setattr(cron, f, lambda n: None)
    monkeypatch.setattr("app.network.morning", lambda n: None)
    monkeypatch.setattr("app.events.daily", lambda n: None)
    monkeypatch.setattr("app.outbox.replies_due", lambda n: None)
    monkeypatch.setattr("app.liveness.run_checks", lambda s, st: {})
    monkeypatch.setattr("app.advance.build", lambda *a: None)
    out = cron.tick(now[0])
    assert ran == [1] and out["2"]["search"] == "waiting"
    now[0] += timedelta(hours=1)
    clock[0] = 5000
    cron.tick(now[0])
    assert ran == [1, 2]
    clock[0] = 9000
    now[0] += timedelta(hours=1)
    cron.tick(now[0])
    assert ran == [1, 2]
