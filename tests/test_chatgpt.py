"""Your own ChatGPT plan: the sign-in, the tokens, what is sent, and that nothing moves to the paid key by itself."""
import base64
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from app import advance, ai_models, budget, chatgpt, cron, db, llm, network, pipeline, quick_tailor, routes_studio, runtime, secrets, tenancy, writer
from app.main import app
from app.settings_store import get_settings, update_settings
from tests.conftest import ORIG_SECRETS_GET

SOL = "openai:gpt-6.2-sol"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
H = {"X-JR": "1"}


def b64(x):
    return base64.urlsafe_b64encode(x).rstrip(b"=").decode()


class OpenAI:
    """A stand-in for OpenAI's sign-in and Responses API."""

    def __init__(self):
        self.claims, self.scope, self.refresh, self.answers, self.asked, self.forms = {}, chatgpt.SCOPES, None, [], [], []
        self.nonce, self.n, self.kid = "", 0, "k1"

    def id_token(self):
        c = {"iss": chatgpt.ISSUER, "aud": "oaiapp_1", "sub": "user-1", "email": "sam@example.com", "exp": time.time() + 3600, "nonce": self.nonce} | self.claims
        body = f"{b64(json.dumps({'alg': 'RS256', 'kid': self.kid}).encode())}.{b64(json.dumps(c).encode())}"
        return f"{body}.{b64(KEY.sign(body.encode(), padding.PKCS1v15(), hashes.SHA256()))}"

    def __call__(self, req):
        path = req.url.path
        if path.endswith("jwks.json"):
            p = KEY.public_key().public_numbers()
            return httpx.Response(200, json={"keys": [{"kty": "RSA", "kid": "k1", "n": b64(p.n.to_bytes(256, "big")), "e": b64(p.e.to_bytes(3, "big"))}]})
        if path.endswith("/oauth/token"):
            f = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            self.forms.append(f)
            if f["grant_type"] == "refresh_token" and self.refresh is not None:
                return self.refresh
            self.n += 1
            out = {"access_token": f"at-{self.n}", "refresh_token": f"rt-{self.n}", "expires_in": 3600}
            return httpx.Response(200, json=out | ({"id_token": self.id_token(), "scope": self.scope} if f["grant_type"] == "authorization_code" else {}))
        if path.endswith("/oauth/revoke"):
            self.forms.append({k: v[0] for k, v in parse_qs(req.content.decode()).items()})
            return httpx.Response(200)
        if path.endswith("/models"):
            return httpx.Response(200, json={"models": [{"slug": "gpt-6.2-sol", "visibility": "list"}, {"slug": "old", "visibility": "hide"}]})
        self.asked.append((req.headers["authorization"], json.loads(req.content)))
        a = self.answers.pop(0) if self.answers else stream("{}")
        return a


def stream(text="{}", *extra, done=True):
    ev = [{"type": "response.created"}, {"type": "response.output_text.delta", "delta": text}, *extra]
    if done:
        ev.append({"type": "response.completed", "response": {"output": [], "usage": {"input_tokens": 100, "output_tokens": 20}}})
    return httpx.Response(200, text="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in ev))


def failed(code):
    return httpx.Response(200, text="data: " + json.dumps({"type": "response.failed", "response": {"error": {"code": code}}}) + "\n\n")


@pytest.fixture()
def ai(tmp_path, monkeypatch):
    o = OpenAI()
    monkeypatch.setenv("JR_CHATGPT_DIR", str(tmp_path / "cg"))
    monkeypatch.setattr(chatgpt, "_client", lambda timeout=30: httpx.Client(transport=httpx.MockTransport(o)))
    monkeypatch.setattr(chatgpt.time, "sleep", lambda n: None)
    chatgpt._pause.update(until=0.0, why="")
    chatgpt._pending.clear()
    paid = []
    monkeypatch.setattr(httpx, "post", lambda url, **kw: paid.append(url) or pytest.fail("the paid API was used"))
    o.paid = paid
    yield o
    chatgpt._pause.update(until=0.0, why="")


def sign_in(ai, another=False, **back):
    q = {k: v[0] for k, v in parse_qs(urlsplit(chatgpt.begin(8765, another)).query).items()}
    ai.nonce = q["nonce"]
    chatgpt.finish({"state": q["state"], "code": "c", "client_id": "oaiapp_1", "iss": chatgpt.ISSUER, **back})
    return q


def settings(**new):
    with db.session_scope() as s:
        return update_settings(s, {"chatgpt": new}) if new else get_settings(s)


# ---------------- signing in ----------------
def test_sign_in_follows_openais_flow_and_keeps_the_tokens_in_a_private_file(ai):
    q = sign_in(ai)
    assert q["client_id"] == "dynamic_agent_client" and q["redirect_uri"] == "http://127.0.0.1:8765/chatgpt/callback" and chatgpt.PLAN in q["scope"]
    assert q["ext_agent_host_id"].startswith("urn:uuid:") and q["agent_name_hint"] == "Job Radar" and q["resource"] == chatgpt.API
    f = ai.forms[0]
    assert f["client_id"] == "oaiapp_1" and b64(hashlib.sha256(f["code_verifier"].encode()).digest()) == q["code_challenge"]
    assert chatgpt._path().stat().st_mode & 0o777 == 0o600
    assert chatgpt.covers(SOL) and not chatgpt.covers("anthropic:claude-opus-5-5") and settings()["chatgpt"]["on"]
    again = sign_in(ai)  # the same registration, host and account, without asking for a new name
    assert again["client_id"] == "oaiapp_1" and again["ext_agent_host_id"] == q["ext_agent_host_id"] and again["id_token_hint"] and "agent_name_hint" not in again


@pytest.mark.parametrize("claims", [{"aud": "someone-else"}, {"iss": "https://evil.example"}, {"nonce": "old"}, {"exp": 1}, {"sub": ""}, {"aud": ["oaiapp_1", "x"]}])
def test_an_id_token_made_for_something_else_is_refused(ai, claims):
    ai.claims = claims
    with pytest.raises(chatgpt.SignInError):
        sign_in(ai)
    assert not chatgpt.connected() and not settings()["chatgpt"]["on"]


def test_forged_signatures_wrong_states_and_other_accounts_are_refused(ai, monkeypatch):
    good = ai.id_token
    monkeypatch.setattr(ai, "id_token", lambda: good().rsplit(".", 1)[0] + "." + b64(b"x" * 256))
    with pytest.raises(chatgpt.SignInError):
        sign_in(ai)
    monkeypatch.setattr(ai, "id_token", good)
    with pytest.raises(chatgpt.SignInError):
        chatgpt.finish({"state": "made-up", "code": "c", "client_id": "oaiapp_1"})
    for back in ({"iss": "https://evil.example"}, {"error": "access_denied"}, {"client_id": "dynamic_agent_client"}, {"code": ""}):
        with pytest.raises(chatgpt.SignInError):
            sign_in(ai, **back)
    q = sign_in(ai)
    with pytest.raises(chatgpt.SignInError):  # each answer works once
        chatgpt.finish({"state": q["state"], "code": "c", "client_id": "oaiapp_1"})
    ai.claims = {"sub": "user-2"}
    with pytest.raises(chatgpt.SignInError):
        sign_in(ai)
    assert chatgpt._load()["account"]["subject"] == "user-1"


def test_declining_the_plan_leaves_the_key_in_use_and_asks_again_next_time(ai):
    ai.scope = "openid profile email"
    with pytest.raises(chatgpt.SignInError, match="allow"):
        sign_in(ai)
    assert not chatgpt.covers() and not settings()["chatgpt"]["on"]
    ai.scope = chatgpt.SCOPES
    q = sign_in(ai)
    assert q["prompt"] == "consent" and q["client_id"] == "oaiapp_1" and chatgpt.covers()


def test_signing_out_ends_it_at_openai_too(ai):
    sign_in(ai)
    assert chatgpt.sign_out() is True
    a = chatgpt._load()["account"]
    assert ai.forms[-1]["token"] == "rt-1" and a["client_id"] == "oaiapp_1" and not {"access_token", "refresh_token", "id_token"} & set(a)
    assert not chatgpt.covers() and not settings()["chatgpt"]["on"]


# ---------------- asking ----------------
def test_only_allowed_fields_are_sent_and_it_costs_nothing(ai):
    sign_in(ai)
    data, tin, tout, _ = ai_models.call(SOL, "sys", "facts", "user", {"type": "object"}, quick=True, fast=True)
    auth, body = ai.asked[0]
    assert auth == "Bearer at-1" and data == {} and (tin, tout) == (100, 20)
    assert set(body) == {"model", "instructions", "input", "store", "stream", "text", "reasoning"} and body["store"] is False and body["stream"] is True
    assert isinstance(body["input"], list) and ai_models.cost(SOL, 10**6, 10**6) == 0 and ai_models.price(SOL) == (0, 0)
    m = {x["id"]: x for x in ai_models.catalog()}
    assert m[SOL]["available"] and m[SOL]["plan"] and not m["anthropic:claude-opus-5-5"]["plan"] and m["anthropic:claude-opus-5-5"]["typical_cost"] > 0


def test_tokens_are_renewed_before_they_run_out_and_after_a_refusal(ai):
    sign_in(ai)
    f = chatgpt._load()
    f["account"]["expires_at"] = time.time() + 30
    chatgpt._save(f)
    ai_models.call(SOL, "s", "l", "u", {})
    assert ai.asked[-1][0] == "Bearer at-2" and ai.forms[-1]["refresh_token"] == "rt-1" and chatgpt._load()["account"]["refresh_token"] == "rt-2"
    ai.answers = [httpx.Response(401, json={"detail": "no"}), stream()]
    ai_models.call(SOL, "s", "l", "u", {})
    assert ai.asked[-1][0] == "Bearer at-3" and chatgpt.PLAN in chatgpt._load()["account"]["scopes"]


def test_a_sign_in_that_ended_stops_the_work_but_a_bad_connection_does_not_sign_you_out(ai):
    sign_in(ai)
    ai.answers, ai.refresh = [httpx.Response(401, json={})] * 2, httpx.Response(503, json={})
    with pytest.raises(ai_models.ModelError):
        ai_models.call(SOL, "s", "l", "u", {})
    assert chatgpt.connected()
    ai.refresh = httpx.Response(400, json={"error": "invalid_grant"})
    with pytest.raises(chatgpt.PlanLimit, match="Sign in again"):
        ai_models.call(SOL, "s", "l", "u", {})
    assert not chatgpt.connected()
    with pytest.raises(chatgpt.PlanLimit, match="signed out"):  # and it doesn't move to the key
        ai_models.call(SOL, "s", "l", "u", {})


def test_busy_is_retried_and_unfinished_answers_are_not_used(ai):
    sign_in(ai)
    ai.answers = [httpx.Response(503, json={"error": {"code": "subscription_sharing_usage_unavailable"}}), failed("server_error"), stream('{"a": 1}')]
    assert ai_models.call(SOL, "s", "l", "u", {})[0] == {"a": 1}
    for bad in (stream('{"a": 1}', done=False), stream("{}", {"type": "response.incomplete"}, done=False)):
        ai.answers = [bad]
        with pytest.raises(ai_models.ModelError):
            ai_models.call(SOL, "s", "l", "u", {})


# ---------------- never the paid key by itself ----------------
def test_a_usage_limit_pauses_everything_unless_you_allowed_the_key(ai, monkeypatch):
    sign_in(ai)
    monkeypatch.setattr("app.ai_models.secrets.get", lambda n: "k")
    ai.answers = [failed(chatgpt.LIMIT)]
    with pytest.raises(budget.BudgetExceeded, match="limit"):
        ai_models.call(SOL, "s", "l", "u", {})
    n = len(ai.asked)
    with pytest.raises(chatgpt.PlanLimit):
        ai_models.call(SOL, "s", "l", "u", {})
    assert len(ai.asked) == n and not ai.paid  # no more requests, and no money
    monkeypatch.setattr("app.ai_models.secrets.get", lambda n: None if n == "openai_api_key" else "k")
    assert ai_models.usable(settings()) == SOL  # it waits, and doesn't become another company's paid model
    monkeypatch.setattr("app.ai_models.secrets.get", lambda n: "k")
    settings(fallback=True)
    with pytest.raises(chatgpt.PlanLimit):  # it was counted as free: refuse, so the next try is counted and checked
        ai_models.call(SOL, "s", "l", "u", {}, plan=True)
    monkeypatch.setattr("app.ai_models._openai", lambda *a, **kw: ("{}", 10**6, 0))
    assert ai_models.call(SOL, "s", "l", "u", {})[1] == 10**6 and ai_models.cost(SOL, 10**6, 0) == 2.0


def test_the_live_site_leaves_resumes_and_letters_to_the_mac(ai, monkeypatch):
    settings(on=True)
    monkeypatch.setattr(runtime, "CLOUD", True)
    monkeypatch.setattr("app.secrets.get", lambda n: "k")
    with db.session_scope() as s:
        st = get_settings(s)
        with pytest.raises(chatgpt.PlanLimit, match="on your Mac"):
            quick_tailor._call_model(s, st, SOL, "lib", "jd", "", "")
        with pytest.raises(chatgpt.PlanLimit, match="on your Mac"):
            writer.generate(s, st, "s", "u", {}, "cover_letter")
        monkeypatch.setattr(writer, "_anthropic", lambda *a: ({}, 1, 1))
        with pytest.raises(chatgpt.PlanLimit, match="on your Mac"):
            writer.generate(s, st, "s", "u", {}, "star_bank")
        update_settings(s, {"chatgpt": {"fallback": True}})
        assert writer.generate(s, get_settings(s), "s", "u", {}, "star_bank") == {}  # you allowed the keys
    with tenancy.acting_as(2):
        assert chatgpt.refuses() is None and not chatgpt.covers()  # other people's accounts are not touched


def test_letters_use_the_resume_model_on_the_plan(ai):
    sign_in(ai)
    ai.answers = [stream('{"paragraphs": ["Hi"], "facts_used": []}')]
    with db.session_scope() as s:
        assert writer.generate(s, get_settings(s), "s", "u", {}, "cover_letter")["paragraphs"] == ["Hi"]
        assert budget.spent(s)["month_total"] == 0
    assert ai.asked[0][1]["model"] == "gpt-6.2-sol"


# ---------------- only the plan ----------------
@pytest.mark.parametrize("cloud", [True, False])
def test_no_paid_ai_key_can_be_read_until_you_allow_it(ai, monkeypatch, cloud):
    monkeypatch.setattr("app.secrets.get", ORIG_SECRETS_GET)
    monkeypatch.setattr(runtime, "CLOUD", cloud)
    for n in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "THEIRSTACK_API_KEY"):
        monkeypatch.setenv(n, "k")
    names = ("anthropic_api_key", "openai_api_key", "gemini_api_key", "openrouter_api_key")
    assert all(secrets.get(n) == "k" for n in names) and llm.available()
    settings(on=True)
    assert not any(secrets.get(n) for n in names) and not llm.available()
    assert secrets.get("theirstack_api_key") == "k"  # not AI
    assert secrets.stored("openai_api_key") == "k" and secrets.own_status()["openai_api_key"]  # still saved, and shown as saved
    with pytest.raises(ai_models.ModelError, match="only your ChatGPT plan"):
        ai_models.call("anthropic:claude-opus-5-5", "s", "l", "u", {})
    settings(fallback=True)
    assert all(secrets.get(n) == "k" for n in names)


def test_waiting_jobs_are_matched_with_the_light_model(ai, monkeypatch):
    from app.models import Job
    from tests.test_autopilot import _job
    now = datetime.now(timezone.utc)
    jid = _job("Software Intern", "https://x.example/1", description="Build data pipelines in Python. " * 60, first_seen_at=now)
    with db.session_scope() as s:
        j = s.get(Job, jid)
        j.track, j.eligibility, j.top_pick_run_id = "A", "yes", 7
    assert pipeline.match_waiting(now) == {"read": 0, "explained": 0}  # not signed in, no key: nothing happens
    sign_in(ai)
    settings(on=True)
    got = dict.fromkeys(llm.EXTRACT_SCHEMA["required"]) | {"skills_required": ["python"], "skills_preferred": [], "graduation_years": [], "remote_scope": "none", "employment_type": "internship"}
    ai.answers = [failed("invalid_json_schema"), stream(json.dumps({"why_it_matches": "Python"})), stream(json.dumps(got))]
    monkeypatch.setattr(chatgpt.time, "sleep", lambda n: None)
    for _ in range(2):  # a job with no answer is tried again
        pipeline.match_waiting(now)
    with db.session_scope() as s:
        j = s.get(Job, jid)
        assert j.extraction["skills_required"] == ["python"] and j.explanation["why_it_matches"] == "Python"
        assert budget.spent(s)["month_total"] == 0
    assert {a[1]["model"] for a in ai.asked} == {"gpt-6-luna"}
    n = len(ai.asked)
    assert pipeline.match_waiting(now) == {"read": 0, "explained": 0} and len(ai.asked) == n  # each job once


def test_the_site_leaves_the_networking_drafts_to_the_mac(ai, monkeypatch):
    from app.models import Lead
    with db.session_scope() as s:
        s.add(Lead(name="Fernway", mode="near", norm_name="fernway"))
    made = []
    monkeypatch.setattr(network, "find_companies", lambda: None)
    monkeypatch.setattr(network, "prepare", lambda want, now: made.append(now) or {"added": 1})
    afternoon = datetime(2026, 12, 28, 20, 0, tzinfo=timezone.utc)  # 15:00 in Toronto
    settings(on=True)
    assert network.morning(afternoon.replace(hour=14)) is None
    sign_in(ai)
    settings(on=True)
    assert network.morning(afternoon) == {"added": 1} and network.morning(afternoon) is None and len(made) == 1


# ---------------- resumes in advance ----------------
def test_one_side_makes_the_resumes_in_advance(ai, monkeypatch):
    now, built = datetime.now(timezone.utc), []
    from tests.test_autopilot import _job
    _job("Intern", "https://x.example/1", description="Build data pipelines. " * 60)
    monkeypatch.setattr(advance, "waiting", lambda s, n: [type("J", (), {"id": 1})()])
    monkeypatch.setattr(advance, "_one", lambda i, n: built.append(i) or {"state": "built", "cost": 0.0, "name": "x"})
    settings(on=True, seen=now.isoformat())
    monkeypatch.setattr(runtime, "CLOUD", True)
    late = time.monotonic() + 1000
    assert advance.build(late) is None and not built
    settings(fallback=True)
    assert advance.build(late) is None  # the Mac is on
    settings(seen=(now - timedelta(hours=3)).isoformat())
    assert advance.build(late)["built"] == 1
    monkeypatch.setattr(runtime, "CLOUD", False)
    settings(on=False, fallback=False)
    assert chatgpt.hourly() is None
    sign_in(ai)
    with db.session_scope() as s:
        update_settings(s, {"budget": {"ai_monthly": 0.0}})  # no money left, and none needed
    assert chatgpt.hourly()["resumes"]["built"] == 1 and len(built) == 2


def test_a_limit_in_the_middle_stops_the_run_and_keeps_the_job_waiting(ai, monkeypatch):
    from app.models import Job
    from tests.test_autopilot import _job
    sign_in(ai)
    jid = _job("Intern", "https://x.example/1", description="Build data pipelines. " * 60)
    monkeypatch.setattr(routes_studio.quick_tailor, "tailor", lambda *a, **k: chatgpt._fail(chatgpt.LIMIT))
    assert advance._one(jid, datetime.now(timezone.utc))["state"] == "stop"
    with db.session_scope() as s:
        assert s.get(Job, jid).ahead_at is None


# ---------------- pages ----------------
def test_the_page_shows_no_tokens_and_the_browser_flow_works(ai, monkeypatch):
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    url = c.post("/api/chatgpt/start", json={}, headers=H).json()["url"]
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    ai.nonce = q["nonce"]
    r = c.get("/chatgpt/callback", params={"state": q["state"], "code": "c", "client_id": "oaiapp_1"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#settings/chatgpt"
    r = c.get("/api/chatgpt")
    d = r.json()
    assert d["connected"] and d["welcome"] and d["email"] == "sam@example.com" and not any(x in r.text for x in ("at-1", "rt-1", "oaiapp_1", "eyJ"))
    c.post("/api/chatgpt/got-it", headers=H)
    assert not c.get("/api/chatgpt").json()["welcome"] and c.get("/api/chatgpt/check").json()["ok"]
    c.get("/chatgpt/callback", params={"state": "x", "code": "c"}, follow_redirects=False)
    assert "didn't start here" in c.get("/api/chatgpt").json()["note"] and not c.get("/api/chatgpt").json()["note"]
    assert "at-1" not in c.get("/api/settings").text
    monkeypatch.setattr(chatgpt, "here", lambda: False)
    assert c.post("/api/chatgpt/start", json={}, headers=H).status_code == 400 and c.get("/chatgpt/callback").status_code == 400


def test_the_mac_writer_answers_this_mac_only_and_starts_no_searches(monkeypatch):
    from app import scheduler
    monkeypatch.setenv("JR_MAC_WRITER", "1")
    assert TestClient(app, base_url="http://127.0.0.1:8765").get("/api/me").status_code == 200
    assert TestClient(app, base_url="http://radar.evil.example").get("/api/me").status_code == 403
    monkeypatch.setattr(scheduler, "sched", None)
    s = scheduler.start_writer()
    try:
        assert [j.id for j in s.get_jobs()] == ["writer"]
        assert s.get_jobs()[0].next_run_time - datetime.now(timezone.utc) < timedelta(minutes=1)  # what waited is done now
    finally:
        s.shutdown(wait=False)


def test_the_sites_hourly_check_still_does_everything_else(monkeypatch):
    settings(on=True)
    monkeypatch.setattr(runtime, "CLOUD", True)
    monkeypatch.setattr(cron, "_tick_one", lambda *a: {"search": "ok"})
    assert cron.tick() == {"search": "ok"}


# ---------------- the site stands in while the Mac is away ----------------
@pytest.fixture
def away(ai, monkeypatch):
    """The website, with your plan chosen, a saved OpenAI key, and a Mac last seen three hours ago."""
    now = datetime.now(timezone.utc)
    monkeypatch.setattr("app.secrets.get", ORIG_SECRETS_GET)
    monkeypatch.setattr(runtime, "CLOUD", True)
    for n in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(n, "k")
    settings(on=True, seen=(now - timedelta(hours=3)).isoformat())
    return now


def test_the_site_makes_resumes_only_when_switched_on_and_the_mac_is_away(away, monkeypatch):
    seen = []

    def one(i, n):
        seen.append((secrets.get("openai_api_key"), secrets.get("anthropic_api_key"), ai_models.usable({"tailor_model": SOL, "chatgpt": {"on": True}})))
        return {"state": "built", "cost": 0.05, "name": "x"}
    monkeypatch.setattr(advance, "waiting", lambda s, n: [type("J", (), {"id": 1})()])
    monkeypatch.setattr(advance, "_one", one)

    def go():
        return advance.build(time.monotonic() + 1000, away)
    assert go() is None  # off unless you switch it on
    settings(backup=True)
    assert go()["built"] == 1 and seen == [("k", None, SOL)]  # your OpenAI key and the same model, no other company's key
    assert not secrets.get("openai_api_key") and chatgpt.refuses()  # and locked again for everything else
    settings(seen=(away - timedelta(minutes=50)).isoformat())
    assert go() is None  # the Mac is back
    settings(seen=(away - timedelta(hours=3)).isoformat())
    monkeypatch.delenv("OPENAI_API_KEY")
    assert go() is None  # no key saved
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setattr(runtime, "CLOUD", False)
    assert go() is None  # the Mac itself never pays
    monkeypatch.setattr(runtime, "CLOUD", True)
    with tenancy.acting_as(2):
        assert not chatgpt.backup_due({"chatgpt": {"on": True, "backup": True, "seen": None, "fallback": False}}, away)


def test_the_days_limit_holds_for_the_stand_in(away, monkeypatch):
    made = []
    settings(backup=True, backup_daily=0.2)
    monkeypatch.setattr(advance, "WORKERS", 1)
    monkeypatch.setattr(advance, "waiting", lambda s, n: [type("J", (), {"id": i})() for i in range(20)])
    monkeypatch.setattr(advance, "_one", lambda i, n: made.append(i) or {"state": "built", "cost": 0.05, "name": "x"})
    advance.build(time.monotonic() + 1000, away)
    assert len(made) == 3  # 15 cents spent, and a fourth could pass 20
    with db.session_scope() as s:
        budget.record(s, "ai", 0.18, "tailor:x", "openai")
    with db.session_scope() as s:
        st = get_settings(s)
        budget.check(s, st, "ai", 0.05)  # the usual budget has room
        with chatgpt.backup(), pytest.raises(budget.BudgetExceeded, match="Mac is away"):
            budget.check(s, st, "ai", 0.05)


def test_the_stand_in_takes_the_last_day_only(away):
    from tests.test_autopilot import _job
    text, h = "Build data pipelines. " * 60, lambda n: away - timedelta(hours=n)
    fresh = _job("Fresh Intern", "https://x.example/1", description=text, relevance=90, posted_at=h(3))
    undated = _job("Undated Intern", "https://x.example/2", description=text, relevance=80, posted_at=None, first_seen_at=h(5))
    _job("Old Undated Intern", "https://x.example/3", description=text, posted_at=None, first_seen_at=h(30))
    _job("Old Intern", "https://x.example/4", description=text, posted_at=h(80), first_seen_at=h(5))
    with chatgpt.backup(), db.session_scope() as s:
        assert [j.id for j in advance.waiting(s, away)] == [fresh, undated]


def test_a_mac_that_wakes_for_a_moment_is_not_awake(monkeypatch):
    from app import scheduler
    clock = [1000.0]
    jumps = iter([900, 0])  # it slept in between the first time
    monkeypatch.setattr(scheduler.time, "time", lambda: clock[0])
    monkeypatch.setattr(scheduler.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n + next(jumps)))
    ran = []
    monkeypatch.setattr(chatgpt, "hourly", lambda: ran.append(clock[0]))
    scheduler._write()
    assert ran == [1940.0]
