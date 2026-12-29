"""Sign-up, per-user data isolation, owner-only controls and the job-preferences inbox."""
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import db, prefs, secrets, storage, tenancy
from app.models import Job, SecretValue, User
from app.pipeline import run_pipeline
from app.settings_store import get_settings, update_settings
from app.sources.base import RawJob, SourceAdapter

from .conftest import ORIG_SECRETS_GET

H = {"X-JR": "1"}
NOW = datetime.now(timezone.utc)


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setenv("JR_PASSWORD", "owner-password-123")
    monkeypatch.setenv("JR_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr("app.secrets.get", ORIG_SECRETS_GET)
    for k in list(secrets.CATALOG):
        monkeypatch.delenv(k.upper().replace("-", "_"), raising=False)
    from app.main import app
    return app


def _client(app):
    return TestClient(app)


def _invite():
    from app.routes_extra import signup_config
    return signup_config()["code"]


def _signup(app, email, invite=None, pw="a-good-password"):
    c = _client(app)
    r = c.post("/api/signup", json={"email": email, "password": pw, "invite": invite if invite is not None else _invite()}, headers=H)
    return c, r


class Fake(SourceAdapter):
    kind = "fake"
    key = "fake:1"

    def fetch(self, since, settings):
        return [RawJob(source_key=self.key, source_job_id="1", company="Shopify", title="Software Engineer Intern",
                       url="https://shopify.com/j/1", locations=["Toronto, ON"], posted_at=NOW - timedelta(hours=2),
                       employment_type="internship", verified_source=True)]


def test_signup_needs_invite_by_default_and_makes_a_session(site):
    _, r = _signup(site, "a@example.com", invite="wrong")
    assert r.status_code == 403
    c, r = _signup(site, "a@example.com")
    assert r.status_code == 200 and "jr_session" in r.cookies
    me = c.get("/api/me").json()
    assert me["email"] == "a@example.com" and me["owner"] is False
    _, r = _signup(site, "a@example.com")
    assert r.status_code == 409
    _, r = _signup(site, "short@example.com", pw="short")
    assert r.status_code == 400
    with db.session_scope() as s:
        u = s.execute(select(User).where(User.email == "a@example.com")).scalar_one()
        assert u.id != tenancy.OWNER and u.pw_hash.startswith("scrypt$") and "a-good-password" not in u.pw_hash


def test_email_login_and_owner_login(site):
    _signup(site, "b@example.com")
    c = _client(site)
    assert c.post("/api/login", json={"email": "b@example.com", "password": "nope"}).status_code == 401
    assert c.post("/api/login", json={"email": "b@example.com", "password": "a-good-password"}).status_code == 200
    assert c.get("/api/me").json()["owner"] is False
    o = _client(site)
    assert o.post("/api/login", json={"password": "owner-password-123"}).status_code == 200
    assert o.get("/api/me").json()["owner"] is True


def test_users_never_see_each_others_jobs_keys_files_or_settings(site):
    a, _ = _signup(site, "a@example.com")
    b, _ = _signup(site, "b@example.com")
    with db.session_scope() as s:
        uid_a = s.execute(select(User.id).where(User.email == "a@example.com")).scalar_one()
        uid_b = s.execute(select(User.id).where(User.email == "b@example.com")).scalar_one()
    # A gets a job; B does not
    with tenancy.acting_as(uid_a):
        run_pipeline("manual", adapters=[Fake()], use_ai=False)
    assert len(a.get("/api/jobs?tab=all&only_new=false").json()["jobs"]) == 1
    assert b.get("/api/jobs?tab=all&only_new=false").json()["jobs"] == []
    # the same posting can still be tracked by B (per-user unique keys)
    with tenancy.acting_as(uid_b):
        run_pipeline("manual", adapters=[Fake()], use_ai=False)
    with db.session_scope() as s:
        assert s.execute(select(func.count()).select_from(Job).execution_options(all_users=True)).scalar() == 2
    jid_a = a.get("/api/jobs?tab=all&only_new=false").json()["jobs"][0]["id"]
    assert b.get(f"/api/jobs/{jid_a}").status_code == 404
    # keys
    assert a.post("/api/secrets/anthropic_api_key", json={"value": "sk-ant-A"}, headers=H).status_code == 200
    with tenancy.acting_as(uid_b):
        assert secrets.get("anthropic_api_key") is None
    with tenancy.acting_as(uid_a):
        assert secrets.get("anthropic_api_key") == "sk-ant-A"
    with tenancy.acting_as(tenancy.OWNER):
        assert secrets.get("anthropic_api_key") is None
    with db.session_scope() as s:
        assert s.get(SecretValue, f"u{uid_a}/anthropic_api_key") is not None
    # files
    with tenancy.acting_as(uid_a):
        storage.put("bank.yaml", b"A's facts")
    with tenancy.acting_as(uid_b):
        assert storage.get("bank.yaml") is None
    # settings
    with tenancy.acting_as(uid_a), db.session_scope() as s:
        update_settings(s, {"public_url": "https://a.example"})
    with tenancy.acting_as(uid_b), db.session_scope() as s:
        assert get_settings(s)["public_url"] == ""


def test_server_env_keys_belong_to_the_owner_only(site, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-owner-env")
    assert secrets.get("anthropic_api_key") == "sk-owner-env"
    with tenancy.acting_as(42):
        assert secrets.get("anthropic_api_key") is None


def test_other_accounts_see_only_their_own_keys_and_no_admin(site):
    c, _ = _signup(site, "c@example.com")
    names = [k["name"] for k in c.get("/api/secrets").json()["keys"]]
    assert names == ["anthropic_api_key", "theirstack_api_key", "discord_webhook", "gmail_address", "gmail_app_password", "hunter_api_key", "firecrawl_api_key"]
    assert c.post("/api/secrets/github_token", json={"value": "x"}, headers=H).status_code == 404
    assert c.get("/api/admin/signup").status_code == 403
    assert c.get("/api/discord/status").status_code == 403


def test_delete_everything_only_touches_your_own_data(site):
    a, _ = _signup(site, "a@example.com")
    with db.session_scope() as s:
        uid_a = s.execute(select(User.id).where(User.email == "a@example.com")).scalar_one()
    with tenancy.acting_as(uid_a):
        run_pipeline("manual", adapters=[Fake()], use_ai=False)
    run_pipeline("manual", adapters=[Fake()], use_ai=False)  # owner
    assert a.post("/api/delete-everything", json={"confirm": "DELETE EVERYTHING"}, headers=H).status_code == 200
    with db.session_scope() as s:
        assert s.execute(select(func.count()).select_from(Job)).scalar() == 1  # the owner's job is still there


def test_owner_controls_signup_mode(site):
    o = _client(site)
    o.post("/api/login", json={"password": "owner-password-123"})
    assert o.post("/api/admin/signup", json={"mode": "off"}, headers=H).status_code == 200
    _, r = _signup(site, "d@example.com")
    assert r.status_code == 403
    o.post("/api/admin/signup", json={"mode": "open"}, headers=H)
    _, r = _signup(site, "d@example.com", invite="")
    assert r.status_code == 200
    users = o.get("/api/admin/signup").json()["users"]
    assert [u["email"] for u in users] == ["d@example.com"]


def test_simple_prefs_parser_and_matching():
    w = prefs.parse_simple("Software or data internships in Canada, remote is fine, no sales")
    assert w["levels"] == ["intern"] and "software" in w["title_terms"] and "data" in w["title_terms"]
    assert w["countries"] == ["CA"] and "remote" in w["workplace"] and not w["remote_only"] and "sales" in w["exclude"]
    full = prefs.wants({"job_prefs": {"filters": w}})

    def raw(title, locs=("Toronto, ON",), et="internship"):
        return RawJob(source_key="x", source_job_id=title, company="X", title=title, url=None, locations=list(locs),
                      posted_at=NOW, employment_type=et)
    assert prefs.matches(raw("Software Engineering Intern"), full)
    assert not prefs.matches(raw("Sales Intern"), full)
    assert not prefs.matches(raw("Marketing Intern"), full)                          # no title term
    assert not prefs.matches(raw("Software Engineer, New Grad", et="fulltime"), full)  # interns only
    assert not prefs.matches(raw("Software Intern", locs=("Seattle, WA",)), full)    # not Canada
    assert prefs.matches(raw("Data Intern", locs=("Remote",)), full)
    assert prefs.matches(raw("Anything at all"), {})                                 # no preferences: no extra filter


def test_prefs_shape_the_theirstack_query(monkeypatch):
    from app.sources import theirstack
    sent = {}

    class R:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"data": []}

    def fake_post(url, json, headers, timeout):
        sent.update(json)
        return R()
    monkeypatch.setattr(theirstack.httpx, "post", fake_post)
    monkeypatch.setattr("app.secrets.get", lambda name: "k" if name == "theirstack_api_key" else None)
    w = prefs.parse_simple("New grad data roles in the United States, remote only, no sales")
    st = {"theirstack": {}, "freshness": {"max_age_hours": 24}, "job_prefs": {"filters": w}}
    theirstack.TheirStack().fetch(None, st)
    assert sent["job_country_code_or"] == ["US"] and sent["workplace_types_or"] == ["remote"]
    assert "intern" not in sent["job_title_or"] and "new grad" in sent["job_title_or"]
    assert "sales" in sent["job_title_not"] and "junior" in sent["job_title_not"]
    assert sent["job_title_pattern_or"] == [r"\bdata", r"\bresearch\ assistant", r"\bresearch\ intern"]
    assert sent["posted_at_gte"] >= (NOW - timedelta(hours=24)).date().isoformat()
    # no preferences: Canada, intern + new-grad titles
    theirstack.TheirStack().fetch(None, {"theirstack": {}, "freshness": {"max_age_hours": 24}})
    assert sent["job_country_code_or"] == ["CA"] and "intern" in sent["job_title_or"] and "junior" not in sent["job_title_or"]


def test_short_title_words_match_whole_words_and_research_is_kept():
    w = prefs.wants({"job_prefs": {"filters": {"title_terms": ["ai", "it", "statistic"]}}})

    def ok(title):
        return prefs.matches(RawJob(source_key="x", source_job_id="1", company="C", title=title, locations=["Toronto, ON"]), w)
    assert ok("AI Intern") and ok("IT Support Co-op") and ok("Statistical Modelling Intern") and ok("Research Assistant")
    assert not ok("Aircraft Maintenance Intern") and not ok("Italian Kitchen Intern") and not ok("Civil Engineering Intern")


def test_job_counts_undo_and_company_search_stay_within_an_account(site):
    c, _ = _signup(site, "counts@example.com")
    me = c.get("/api/me").json()
    with db.session_scope() as s:
        uid = s.execute(select(User.id).where(User.email == "counts@example.com")).scalar()
    assert me and uid != 1
    run_pipeline("manual", adapters=[Fake()], use_ai=False)  # the owner's job
    assert c.get("/api/jobs?tab=all").json()["counts"]["all"] == 0  # another account's jobs aren't even counted
    token = tenancy.set_current(uid)
    try:
        run_pipeline("manual", adapters=[Fake()], use_ai=False)
    finally:
        tenancy.reset(token)
    r = c.get("/api/jobs?tab=all&q=shopif&sort=newest").json()
    assert len(r["jobs"]) == 1 and r["counts"]["all"] == 1  # found by the company's name
    jid = r["jobs"][0]["id"]
    assert c.post(f"/api/jobs/{jid}/dismiss", headers=H).status_code == 200
    r = c.get("/api/jobs?tab=dismissed").json()
    assert [j["id"] for j in r["jobs"]] == [jid] and r["counts"]["all"] == 0
    assert c.post(f"/api/jobs/{jid}/restore", headers=H).status_code == 200
    assert c.get("/api/jobs?tab=all").json()["counts"]["dismissed"] == 0
    hide = "/api/jobs?tab=all&hide_applied=true"
    assert c.post(f"/api/jobs/{jid}/save", headers=H).status_code == 200
    assert len(c.get(hide).json()["jobs"]) == 1  # saved, not applied yet
    assert c.post(f"/api/jobs/{jid}/already-applied", headers=H).status_code == 200
    r = c.get(hide).json()
    assert r["jobs"] == [] and r["counts"]["all"] == 0 and r["hidden_applied"] == 1
    r = c.get("/api/jobs?tab=all").json()
    assert len(r["jobs"]) == 1 and r["hidden_applied"] == 0  # off: nothing is hidden
    with db.session_scope() as s:
        theirs = s.execute(select(Job.id)).scalar()
    assert theirs != jid and c.post(f"/api/jobs/{theirs}/restore", headers=H).status_code == 404


def test_no_address_shows_another_account_the_owners_keys_or_profile(site, monkeypatch, tmp_path):
    """Every GET address, asked by someone else's account. New addresses are covered by themselves."""
    import re
    monkeypatch.setattr("app.runtime.db_storage", lambda: True)
    monkeypatch.setenv("JR_MASTER_KEY", MASTER := Fernet.generate_key().decode())
    (tmp_path / "PROFILE.yaml").write_text("name: MARKprofile\nskills: {strong: [MARKskill]}\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "MARKenv")
    for k in secrets.CATALOG:
        secrets.set(k, f"MARK{k}")
    c, r = _signup(site, "a@example.com")
    assert r.status_code == 200
    asked = 0
    for path, ops in site.openapi()["paths"].items():
        if "get" not in ops or path.startswith("/api/cron"):
            continue
        r = c.get(re.sub(r"\{[^}]+\}", "1", path), follow_redirects=False)
        asked += r.status_code != 401
        assert "MARK" not in r.text and MASTER not in r.text and "owner-password-123" not in r.text, path
    assert asked > 40  # it really was signed in


def test_the_owner_never_gets_a_key_back_either(site):
    secrets.set("anthropic_api_key", "MARKkey")
    c = _client(site)
    c.post("/api/login", json={"password": "owner-password-123"}, headers=H)
    r = c.get("/api/secrets")
    assert r.status_code == 200 and "MARK" not in r.text


def test_worker_threads_act_for_the_account_that_started_them(site):
    from pathlib import Path
    secrets.set("anthropic_api_key", "sk-owner")
    with tenancy.acting_as(42), tenancy.Pool(2) as pool:
        assert list(pool.map(lambda _: (tenancy.current(), secrets.get("anthropic_api_key")), range(4))) == [(42, None)] * 4
    plain = [p.name for p in Path(tenancy.__file__).parent.rglob("*.py") if "ThreadPoolExecutor" in p.read_text()]
    assert plain == ["tenancy.py"]


def test_deleting_an_account_removes_all_of_it_and_nobody_elses(site):
    from app.models import Blob
    a, _ = _signup(site, "a@example.com")
    b, _ = _signup(site, "b@example.com")
    for c in (a, b):
        assert c.post("/api/secrets/anthropic_api_key", json={"value": "sk-x"}, headers=H).status_code == 200
    with db.session_scope() as s:
        ids = {u.email: u.id for u in s.execute(select(User)).scalars()}
    for uid in ids.values():
        with tenancy.acting_as(uid):
            storage.put("PROFILE.yaml", b"x")
    assert a.post("/api/account/delete", json={"password": "wrong"}, headers=H).status_code == 403
    assert a.post("/api/account/delete", json={"password": "a-good-password"}, headers=H).status_code == 200
    gone, kept = f"u{ids['a@example.com']}/", f"u{ids['b@example.com']}/"
    with db.engine.connect() as c:
        names = [*c.execute(select(SecretValue.name)).scalars(), *c.execute(select(Blob.key)).scalars()]
        left = [t.name for t in db.Base.metadata.sorted_tables if "user_id" in t.c and c.execute(select(t).where(t.c.user_id == ids["a@example.com"])).first()]
    assert not [n for n in names if n.startswith(gone)] and [n for n in names if n.startswith(kept)] and "PROFILE.yaml" in names
    assert left == []
    assert a.get("/api/me").status_code == 401 and b.get("/api/me").status_code == 200
    assert a.post("/api/login", json={"email": "a@example.com", "password": "a-good-password"}, headers=H).status_code == 401
    assert _signup(site, "a@example.com")[1].status_code == 200  # the address is free again


def test_the_owner_account_cannot_be_deleted(site):
    c = _client(site)
    c.post("/api/login", json={"password": "owner-password-123"}, headers=H)
    assert c.post("/api/account/delete", json={"password": "owner-password-123"}, headers=H).status_code == 400


def test_privacy_page_is_open_to_everyone(site):
    r = _client(site).get("/privacy", follow_redirects=False)
    assert r.status_code == 200 and "not end-to-end encryption" in r.text


# ---------------- a forgotten password ----------------
def _reset(app, **body):
    c = _client(app)
    return c, c.post("/api/reset", json={"new": "a-brand-new-password", **body}, headers=H)


def test_recovery_code_sets_a_new_password_once(site):
    a, r = _signup(site, "a@example.com")
    code = r.json()["recovery_code"]
    with db.session_scope() as s:
        u = s.execute(select(User).where(User.email == "a@example.com")).scalar_one()
        assert code not in (u.recovery_hash or "") and len(u.recovery_hash) == 64
    assert _reset(site, email="a@example.com", code="AAAAA-AAAAA-AAAAA-AAAAA")[1].status_code == 403
    assert _reset(site, email="a@example.com", code="")[1].status_code == 403
    c, r = _reset(site, email="A@Example.com ", code=code.lower().replace("-", " "))  # typed by hand
    assert r.status_code == 200 and r.json()["recovery_code"] != code
    assert c.get("/api/me").json()["email"] == "a@example.com"
    assert a.get("/api/me").status_code == 401  # whoever was signed in is out
    assert _reset(site, email="a@example.com", code=code)[1].status_code == 403  # used
    for pw, want in (("a-good-password", 401), ("a-brand-new-password", 200)):
        assert _client(site).post("/api/login", json={"email": "a@example.com", "password": pw}, headers=H).status_code == want


def test_reset_says_the_same_with_or_without_an_account(site):
    _signup(site, "a@example.com")
    known, unknown = (_reset(site, email=e, code="X")[1] for e in ("a@example.com", "nobody@example.com"))
    assert (known.status_code, known.text) == (unknown.status_code, unknown.text) == (403, known.text)
    assert _reset(site, email="owner", code="none")[1].status_code == 403


def test_reset_guessing_is_stopped(site):
    codes = [_client(site).post("/api/reset", json={"email": "a@b.co", "code": "x", "new": "a-brand-new-password"}, headers={**H, "x-forwarded-for": f"9.9.9.{i}"}).status_code for i in range(12)]
    assert 429 in codes and codes[0] == 403


def test_owner_can_make_a_reset_link_that_works_once(site, monkeypatch):
    import time
    a, _ = _signup(site, "a@example.com")
    o = _client(site)
    o.post("/api/login", json={"password": "owner-password-123"}, headers=H)
    uid = o.get("/api/admin/signup").json()["users"][0]["id"]
    make = lambda: o.post(f"/api/admin/users/{uid}/reset-link", headers=H).json()["path"].split("#reset=")[1]  # noqa: E731
    assert a.post(f"/api/admin/users/{uid}/reset-link", headers=H).status_code == 403
    assert o.post("/api/admin/users/1/reset-link", headers=H).status_code == 400
    link = make()
    assert _reset(site, link=f"{uid}.wrong")[1].status_code == 403 and _reset(site, link="1.none")[1].status_code == 403
    assert _reset(site, link=link)[1].status_code == 200 and _reset(site, link=link)[1].status_code == 403
    old = make()
    with db.session_scope() as s:
        s.get(User, uid).reset_until = int(time.time()) - 1
    assert _reset(site, link=old)[1].status_code == 403


def test_disabled_accounts_cannot_reset(site):
    _, r = _signup(site, "a@example.com")
    with db.session_scope() as s:
        s.execute(select(User).where(User.email == "a@example.com")).scalar_one().disabled = True
    assert _reset(site, email="a@example.com", code=r.json()["recovery_code"])[1].status_code == 403


def test_a_new_code_from_settings_replaces_the_old_one(site):
    a, r = _signup(site, "a@example.com")
    assert a.post("/api/account/recovery-code", json={"password": "wrong"}, headers=H).status_code == 403
    new = a.post("/api/account/recovery-code", json={"password": "a-good-password"}, headers=H).json()["recovery_code"]
    assert a.get("/api/me").json()["recovery"] is True
    assert _reset(site, email="a@example.com", code=r.json()["recovery_code"])[1].status_code == 403
    assert _reset(site, email="a@example.com", code=new)[1].status_code == 200


def test_every_account_can_connect_its_own_gmail(site):
    from app import mail, outbox
    a, _ = _signup(site, "a@example.com")
    for k, v in (("gmail_address", "a@gmail.test"), ("gmail_app_password", "abcd efgh ijkl mnop")):
        assert a.post(f"/api/secrets/{k}", json={"value": v}, headers=H).status_code == 200
    uid = a.get("/api/me").json()["id"]
    with tenancy.acting_as(uid):
        assert mail.configured() and outbox.me_address() == "a@gmail.test"
    assert not mail.configured()  # the owner's own Gmail is a separate matter
    assert "abcd" not in a.get("/api/secrets").text
    from app.config import WEB_DIR
    assert '["setup", "Get started"], ["keys", "Gmail & API keys"]' in (WEB_DIR / "app.js").read_text()  # where "Connect Gmail" leads


# ---------------- what a new person needs before their first resume ----------------
def test_new_person_can_fill_in_their_details(site, monkeypatch):
    monkeypatch.setenv("JR_DB_STORAGE", "1")
    from app import bank, latex
    from app.config import load_profile
    a, _ = _signup(site, "a@example.com")
    uid = a.get("/api/me").json()["id"]
    body = {"name": "Test Person", "email": "a@example.com", "phone": "416 555 0100", "location": "Ottawa, ON", "linkedin": "linkedin.com/in/test-person",
            "website": "example.com", "education": [{"school": "Test College", "degree": "Diploma, Testing", "dates": "2025 – 2027", "location": "Ottawa, ON", "coursework": "Databases, Statistics"}, {"school": ""}],
            "skills": ["Python", " SQL ", "Python", ""]}
    put = lambda **kw: a.put("/api/details", json={**body, **kw}, headers=H)  # noqa: E731
    assert put().status_code == 200
    f = a.get("/api/facts").json()
    assert f["contact"]["name"] == "Test Person" and f["contact"]["website"] == "https://example.com" and f["skill_list"] == ["Python", "SQL"]
    assert len(f["education"]) == 1 and f["education"][0]["coursework"] == "Databases, Statistics"
    with tenancy.acting_as(uid):
        head = latex.header(bank.load()["contact"], "")
        assert "Test Person" in head and "416 555 0100" in head
        assert load_profile()["skills"]["working"] == ["Python", "SQL"]  # jobs are matched to these
    for bad in ({"name": " "}, {"email": "x}{y@example.com"}, {"phone": "\\input"}, {"linkedin": "linkedin.com/in/a}{b"}, {"website": "javascript:alert(1)"}):
        assert put(**bad).status_code == 400, bad
    assert put(skills=["SQL"]).status_code == 200 and a.get("/api/facts").json()["skill_list"] == ["SQL"]
    assert bank.load()["contact"]["name"] != "Test Person"  # the owner's own details are untouched


def test_details_keep_skill_levels_and_gaps(site, monkeypatch):
    monkeypatch.setenv("JR_DB_STORAGE", "1")
    from app import bank
    a, _ = _signup(site, "a@example.com")
    with tenancy.acting_as(a.get("/api/me").json()["id"]):
        bank.save({**bank.empty_bank(), "skills": {"strong": ["Python"], "exposure": ["Go"], "gaps": ["Rust", "Java"]}})
    assert a.put("/api/details", json={"name": "T", "skills": ["Python", "Go", "Java"]}, headers=H).status_code == 200
    with tenancy.acting_as(a.get("/api/me").json()["id"]):
        assert bank.load()["skills"] == {"strong": ["Python"], "exposure": ["Go"], "gaps": ["Rust"], "working": ["Java"]}


def test_ai_uses_a_model_you_have_a_key_for(site):
    from app import ai_models
    a, _ = _signup(site, "a@example.com")
    assert a.post("/api/secrets/anthropic_api_key", json={"value": "sk-ant-test-0000000000000000"}, headers=H).status_code == 200
    m = a.get("/api/tailor/models").json()
    assert m["default"].startswith("anthropic:") and {x["provider"] for x in m["models"]} == {"anthropic"}
    assert ai_models.usable({"tailor_model": "openai:gpt-6.2-sol"}) == "openai:gpt-6.2-sol"  # no key at all: the message names the chosen one


def test_guide_is_open_and_its_links_lead_somewhere(site):
    import re

    from app.config import WEB_DIR
    r = _client(site).get("/guide")
    assert r.status_code == 200
    ids = set(re.findall(r'id="([\w-]+)"', r.text))
    assert not [x for x in re.findall(r'href="#([\w-]+)"', r.text) if x not in ids]
    js = (WEB_DIR / "app.js").read_text()
    used = set(re.findall(r'"([a-z-]+)"', re.search(r"const HELP = \{(.*?)\};", js)[1])) | set(re.findall(r"/guide#([a-z-]+)", js))
    assert used <= ids, used - ids
    pics = re.findall(r'<img[^>]*src="/static/(guide/[\w.-]+)\?v=[0-9a-f]{10}"[^>]*alt="([^"]+)"', r.text)
    assert pics and len(pics) == r.text.count("<img ") and all((WEB_DIR / p).is_file() for p, _ in pics)
