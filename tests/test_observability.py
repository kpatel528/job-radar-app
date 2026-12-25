"""Metrics, health probes and structured request logs."""
import json
import re

from fastapi.testclient import TestClient

from app import db, runtime
from app.models import BudgetEntry, Company, Job, LLMCall, Run


def _client():
    from app.main import app
    return TestClient(app)


def _seed():
    with db.session_scope() as s:
        c = Company(name="Acme", norm_name="acme")
        s.add(c)
        s.flush()
        s.add_all([Job(company_id=c.id, title="A", norm_title="a", canonical_key="a", eligibility="ok"),
                   Job(company_id=c.id, title="B", norm_title="b", canonical_key="b", eligibility="no"),
                   Run(kind="manual", status="success"),
                   BudgetEntry(category="ai", amount=0.25),
                   LLMCall(provider="anthropic", model="claude-sonnet-5-5", task="tailor", cost=0.06)])


def _value(body, name, **labels):
    for line in body.splitlines():
        if line.startswith(name + "{") or line.startswith(name + " "):
            if all(f'{k}="{v}"' in line for k, v in labels.items()):
                return float(line.rsplit(" ", 1)[1])
    return None


def test_metrics_exposes_business_and_http_numbers():
    _seed()
    c = _client()
    c.get("/healthz")
    c.get("/api/jobs/123456")  # a route with an id: must be labelled by its template
    body = c.get("/metrics").text
    assert _value(body, "jobradar_jobs", eligibility="ok") == 1
    assert _value(body, "jobradar_spend_month_usd", category="ai") == 0.25
    assert _value(body, "jobradar_ai_cost_month_usd", task="tailor") == 0.06
    assert _value(body, "jobradar_runs_7d", status="success") == 1
    assert _value(body, "jobradar_database_up") == 1
    assert _value(body, "jobradar_http_requests_total", route="/healthz", status="200") >= 1
    assert "123456" not in body and 'route="/api/jobs/{job_id}"' in body
    assert re.search(r'jobradar_http_request_duration_seconds_bucket\{method="GET",route="/healthz",le="\+Inf"\} \d+', body)
    for line in body.splitlines():  # valid exposition format: comments or `name{labels} number`
        assert line.startswith("#") or re.match(r'^[a-z0-9_]+(\{.*\})? -?[0-9.e+-]+$', line), line


def test_metrics_need_a_token_in_the_cloud(monkeypatch):
    monkeypatch.setattr(runtime, "CLOUD", True)
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    c = _client()
    assert c.get("/metrics").status_code == 401
    assert c.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/metrics", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert c.get("/healthz").status_code == 200  # probes stay open


def test_readyz_reports_database_trouble(monkeypatch):
    c = _client()
    assert c.get("/readyz").json() == {"ok": True}

    def broken():
        raise RuntimeError("db down")
    monkeypatch.setattr(db, "session_scope", broken)
    assert c.get("/readyz").status_code == 503
    assert _value(c.get("/metrics").text, "jobradar_database_up") == 0


def test_request_logs_are_json_with_request_id(capsys):
    c = _client()
    r = c.get("/api/status", headers={"X-Request-ID": "abc-123"})
    assert r.headers["X-Request-ID"] == "abc-123"
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    ev = next(x for x in lines if x.get("event") == "request" and x["route"] == "/api/status")
    assert ev["request_id"] == "abc-123" and ev["status"] == 200 and ev["duration_ms"] >= 0


def test_health_answers_head_for_uptime_monitors():
    from fastapi.testclient import TestClient

    from app.main import app
    c = TestClient(app)
    assert c.head("/healthz").status_code == 200
    assert c.head("/readyz").status_code == 200
