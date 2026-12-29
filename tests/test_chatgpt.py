"""Using the owner's ChatGPT plan instead of API keys. OpenAI is faked: a real signing key, no network."""
import json
import stat
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import advance, ai_models, budget, chatgpt, db, llm, runtime, scheduler, secrets, tenancy, writer
from app.config import DEFAULT_SETTINGS
from app.main import app
from app.models import BudgetEntry, LLMCall

from .conftest import ORIG_SECRETS_GET

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
H = {"X-JR": "1"}
SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}


class Resp:
    def __init__(self, status, body):
        self.status_code, self._b = status, body

    def json(self):
        return self._b

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("bad", request=None, response=None)
        return self


class OpenAI:
    """Just enough of auth.openai.com and api.openai.com."""

    def __init__(self):
        self.posts, self.sent, self.streams = [], [], []
        self.nonce, self.sub, self.aud, self.key = None, "user-1", "oaiapp_1", KEY
        self.scope, self.refresh, self.slugs = chatgpt.SCOPES, None, ["gpt-6.2-sol", "gpt-6-luna"]

    def id_token(self):
        return jwt.encode({"iss": chatgpt.ISSUER, "aud": self.aud, "sub": self.sub, "email": "me@example.com", "nonce": self.nonce, "exp": time.time() + 600},
                          self.key, algorithm="RS256", headers={"kid": "k1"})

    def get(self, url, **kw):
        if url == chatgpt.DISCOVERY:
            return Resp(200, {"issuer": chatgpt.ISSUER, "jwks_uri": "https://auth.openai.com/jwks", "revocation_endpoint": "https://auth.openai.com/revoke"})
        if url.endswith("/jwks"):
            return Resp(200, {"keys": [{**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())), "kid": "k1", "alg": "RS256", "use": "sig"}]})
        assert url == f"{chatgpt.API}/models"
        return Resp(200, {"models": [{"slug": x, "visibility": "list"} for x in self.slugs]})

    def post(self, url, **kw):
        self.posts.append((url, kw.get("data")))
        if url.endswith("/revoke"):
            return Resp(200, {})
        assert url == chatgpt.TOKEN, f"paid call to {url}"
        if kw["data"]["grant_type"] == "refresh_token":
            return self.refresh or Resp(200, {"access_token": "at-2", "refresh_token": "rt-2", "expires_in": 3600})
        return Resp(200, {"id_token": self.id_token(), "access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600, "scope": self.scope})

    @contextmanager
    def stream(self, method, url, json=None, headers=None, timeout=None):
        self.sent.append((url, json, headers))
        status, body = self.streams.pop(0) if self.streams else (200, done('{"a": "b"}'))

        class R:
            status_code = status

            def read(self):
                return body.encode()

            def iter_lines(self):
                return iter(body.splitlines())
        yield R()


def sse(*events):
    return "\n\n".join(f"event: {e['type']}\ndata: {json.dumps(e)}" for e in events)


def done(text):
    return sse({"type": "response.output_text.delta", "delta": text},
               {"type": "response.completed", "response": {"usage": {"input_tokens": 7, "output_tokens": 3}, "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}})


@pytest.fixture
def ai(monkeypatch):
    fake = OpenAI()
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "post", fake.post)
    monkeypatch.setattr(httpx, "stream", fake.stream)
    monkeypatch.setattr(chatgpt.time, "sleep", lambda s: None)
    chatgpt._models.clear()
    chatgpt._pending.clear()
    yield fake
    chatgpt._models.clear()


def begin(ai, **kw):
    q = {k: v[0] for k, v in parse_qs(urlsplit(chatgpt.start(8765, **kw)).query).items()}
    ai.nonce = q["nonce"]
    return q


def sign_in(ai):
    q = begin(ai)
    chatgpt.finish({"state": q["state"], "code": "c", "client_id": "oaiapp_1"})
    return q


def test_first_sign_in_registers_this_mac_and_saves_privately(ai):
    q = sign_in(ai)
    assert q["client_id"] == "dynamic_agent_client" and q["agent_name_hint"] == "Job Radar" and q["code_challenge_method"] == "S256"
    assert q["redirect_uri"] == "http://127.0.0.1:8765/auth/chatgpt/callback" and chatgpt.PLAN_SCOPE in q["scope"].split()
    sent = ai.posts[0][1]
    assert sent["client_id"] == "oaiapp_1" and sent["code_verifier"] and "client_secret" not in sent
    assert chatgpt.signed_in() and stat.S_IMODE(chatgpt.FILE.stat().st_mode) == 0o600
    assert "at-1" not in json.dumps(chatgpt.status()) and chatgpt.status()["email"] == "me@example.com"
    again = begin(ai)  # later sign-ins keep the registration and this Mac's id
    assert again["client_id"] == "oaiapp_1" and "agent_name_hint" not in again and again["ext_agent_host_id"] == q["ext_agent_host_id"]


@pytest.mark.parametrize("break_it, code", [
    (lambda ai, p: p.update(state="forged"), "expired"),
    (lambda ai, p: p.update(error="access_denied"), "declined"),
    (lambda ai, p: p.pop("client_id"), "failed"),
    (lambda ai, p: setattr(ai, "nonce", "another"), "failed"),
    (lambda ai, p: setattr(ai, "aud", "someone-else"), "failed"),
    (lambda ai, p: setattr(ai, "key", OTHER), "failed"),
])
def test_a_sign_in_that_fails_a_check_saves_nothing(ai, break_it, code):
    p = {"state": begin(ai)["state"], "code": "c", "client_id": "oaiapp_1"}
    break_it(ai, p)
    with pytest.raises(chatgpt.SignInError) as e:
        chatgpt.finish(p)
    assert e.value.code == code and not chatgpt.signed_in() and "access_token" not in chatgpt._read()


def test_a_callback_works_once_and_another_account_must_be_chosen(ai):
    q = sign_in(ai)
    with pytest.raises(chatgpt.SignInError, match="expired"):
        chatgpt.finish({"state": q["state"], "code": "c", "client_id": "oaiapp_1"})
    ai.sub = "user-2"
    with pytest.raises(chatgpt.SignInError, match="other_account"):
        chatgpt.finish({"state": begin(ai)["state"], "code": "c"})
    assert chatgpt._read()["subject"] == "user-1"
    chatgpt.finish({"state": begin(ai, other=True)["state"], "code": "c", "client_id": "oaiapp_1"})
    assert chatgpt._read()["subject"] == "user-2"


def test_without_the_plan_permission_it_is_not_signed_in(ai):
    ai.scope = "openid profile email"
    with pytest.raises(chatgpt.SignInError, match="no_plan"):
        sign_in(ai)
    assert not chatgpt.signed_in()


def test_request_follows_openais_rules(ai):
    sign_in(ai)
    assert chatgpt.respond("gpt-6.2-sol", "sys", "hi", SCHEMA, effort="low") == ('{"a": "b"}', 7, 3)
    url, body, headers = ai.sent[0]
    assert url == "https://api.openai.com/v1/responses" and headers["Authorization"] == "Bearer at-1"
    assert body["store"] is False and body["stream"] is True and isinstance(body["input"], list) and body["reasoning"] == {"effort": "low"}
    assert not {"max_output_tokens", "temperature", "service_tier", "metadata", "user"} & set(body)


def test_tokens_are_renewed_and_replaced(ai):
    sign_in(ai)
    chatgpt._write({**chatgpt._read(), "expires_at": time.time() + 60})
    chatgpt.respond("gpt-6.2-sol", "s", "u", SCHEMA)
    assert ai.sent[-1][2]["Authorization"] == "Bearer at-2" and chatgpt._read()["refresh_token"] == "rt-2"
    ai.streams = [(401, "{}")]  # refused early: renewed once, then used
    ai.refresh = Resp(200, {"access_token": "at-3", "refresh_token": "rt-3"})
    assert chatgpt.respond("gpt-6.2-sol", "s", "u", SCHEMA)[0] == '{"a": "b"}' and ai.sent[-1][2]["Authorization"] == "Bearer at-3"


def test_only_a_dead_sign_in_is_forgotten(ai):
    sign_in(ai)
    chatgpt._write({**chatgpt._read(), "expires_at": 0})
    ai.refresh = Resp(503, {})
    with pytest.raises(chatgpt.PlanError):
        chatgpt.respond("gpt-6.2-sol", "s", "u", SCHEMA)
    assert chatgpt.signed_in()
    ai.refresh = Resp(400, {"error": "invalid_grant"})
    with pytest.raises(chatgpt.PlanError, match="Sign in again"):
        chatgpt.respond("gpt-6.2-sol", "s", "u", SCHEMA)
    assert not chatgpt.signed_in() and chatgpt._read()["client_id"] == "oaiapp_1"


LIMIT = {"code": "subscription_sharing_usage_limit_exceeded", "message": "x"}


@pytest.mark.parametrize("answer, says, pause", [
    ((429, json.dumps({"error": LIMIT})), "limit reached", True),
    ((200, sse({"type": "response.failed", "response": {"error": LIMIT}})), "limit reached", True),
    ((403, json.dumps({"error": {"code": "subscription_sharing_user_not_eligible"}})), "Plus or Pro", True),
    ((200, sse({"type": "response.output_text.delta", "delta": '{"a":'})), "lost", False),
    ((200, sse({"type": "response.incomplete", "response": {}})), "finished", False),
])
def test_errors_are_plain_and_never_half_an_answer(ai, answer, says, pause):
    sign_in(ai)
    ai.streams = [answer]
    with pytest.raises(chatgpt.PlanError, match=says) as e:
        chatgpt.respond("gpt-6.2-sol", "s", "u", SCHEMA)
    assert e.value.pause is pause


def test_plan_only_never_touches_a_key(ai, monkeypatch):
    monkeypatch.setattr("app.secrets.get", ORIG_SECRETS_GET)
    monkeypatch.setattr("app.secrets.own", lambda n: "sk-paid")
    sign_in(ai)
    chatgpt.set_only(True)
    assert all(secrets.get(k) is None for k in secrets.AI_KEYS) and secrets.get("theirstack_api_key") == "sk-paid"
    with db.session_scope() as s:
        s.add(BudgetEntry(category="ai", amount=999, note="old"))  # a used-up budget doesn't matter: this costs nothing
        s.flush()
        st = {**DEFAULT_SETTINGS, "chatgpt_only": True}
        assert ai_models.usable(st) == "chatgpt:gpt-6.2-sol"
        budget.check(s, st, "ai", 0.0)
        assert writer.generate(s, st, "s", "u", SCHEMA, "cover_letter") == {"a": "b"}
        assert llm.available() and llm._call(s, st, "claude-haiku-5-5", "s", "u", SCHEMA, "extract") == {"a": "b"}
    assert ai_models.call("chatgpt:gpt-6.2-sol", "s", "lib", "u", SCHEMA)[0] == {"a": "b"}
    assert [x[1]["model"] for x in ai.sent] == ["gpt-6.2-sol", "gpt-6-luna", "gpt-6.2-sol"]
    with pytest.raises(ai_models.ModelError, match="switched off"):
        ai_models.call("openai:gpt-6.2-sol", "s", "lib", "u", SCHEMA)
    with db.session_scope() as s:
        assert {c.provider for c in s.query(LLMCall)} == {"chatgpt"} and s.query(BudgetEntry).count() == 1


def test_plan_is_only_for_the_owner_on_their_own_computer(ai, monkeypatch):
    monkeypatch.setattr("app.secrets.get", ORIG_SECRETS_GET)
    monkeypatch.setattr("app.secrets.own", lambda n: "sk-theirs")
    sign_in(ai)
    chatgpt.set_only(True)
    with tenancy.acting_as(7):
        assert not chatgpt.signed_in() and not chatgpt.only() and secrets.get("anthropic_api_key") == "sk-theirs"
        with pytest.raises(chatgpt.PlanError):
            chatgpt.respond("gpt-6.2-sol", "s", "u", SCHEMA)
    monkeypatch.setattr(runtime, "CLOUD", True)  # the website: no sign-in and, with the switch on, no paid AI either
    assert not chatgpt.signed_in() and not llm.available() and advance.build(time.monotonic() + 900) is None
    with pytest.raises(chatgpt.SignInError):
        chatgpt.start(443)
    with pytest.raises(ai_models.PlanPaused):
        ai_models.call(ai_models.usable(DEFAULT_SETTINGS), "s", "lib", "u", SCHEMA)


def test_website_uses_the_same_model_with_a_key_when_the_switch_is_off(monkeypatch):
    monkeypatch.setattr("app.secrets.get", lambda n: "k" if n in ("openai_api_key", "anthropic_api_key") else None)
    assert ai_models.usable({"tailor_model": "chatgpt:gpt-6.2-sol"}) == "openai:gpt-6.2-sol"


def test_model_list_follows_the_plan(ai):
    sign_in(ai)
    cat = {m["id"]: m for m in ai_models.catalog()}
    assert cat["chatgpt:gpt-6.2-sol"]["available"] and cat["chatgpt:gpt-6.2-sol"]["typical_cost"] == 0 and not cat["chatgpt:gpt-6.3-astra"]["available"]
    assert ai_models.plan_model("openai:gpt-6.3-astra") == "chatgpt:gpt-6.2-sol"


def test_mac_makes_resumes_in_advance_only_on_the_plan(ai, monkeypatch):
    runs = []
    monkeypatch.setattr(advance, "build", lambda stop_at: runs.append(stop_at))
    scheduler._advance()
    sign_in(ai)
    scheduler._advance()
    assert not runs
    chatgpt.set_only(True)
    scheduler._advance()
    assert len(runs) == 1


def test_routes(ai):
    c = TestClient(app, base_url="http://127.0.0.1:8765", follow_redirects=False)
    assert c.post("/api/chatgpt/start", json={}).status_code == 403  # needs the X-JR header
    q = parse_qs(urlsplit(c.post("/api/chatgpt/start", json={}, headers=H).json()["url"]).query)
    ai.nonce = q["nonce"][0]
    r = c.get("/auth/chatgpt/callback", params={"state": q["state"][0], "code": "c", "client_id": "oaiapp_1"})
    assert r.status_code == 303 and r.headers["location"] == "/?chatgpt=ok#settings"
    st = c.get("/api/chatgpt").json()
    assert st["signed_in"] and st["only"] and "at-1" not in json.dumps(st)
    assert c.get("/api/status").json()["chatgpt"] == {"only": True, "signed_in": True}
    m = c.get("/api/tailor/models").json()
    assert m["default"] == "chatgpt:gpt-6.2-sol" and m["plan"]["signed_in"]
    out = c.post("/api/chatgpt/signout", headers=H).json()
    assert out["ended"] and not out["signed_in"] and out["only"]  # signing out never switches the keys back on by itself
    assert ai.posts[-1] == ("https://auth.openai.com/revoke", {"token": "rt-1", "token_type_hint": "refresh_token", "client_id": "oaiapp_1"})
    assert not c.put("/api/chatgpt/only", json={"on": False}, headers=H).json()["only"]
    assert c.get("/auth/chatgpt/callback", params={"state": "<script>", "error": "x"}).headers["location"] == "/?chatgpt=expired#settings"
