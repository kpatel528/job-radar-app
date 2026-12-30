"""People who use the owner's API keys: only after both agree, within a limit, each billed for their own use only."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import ai_models, budget, coach, db, ops, secrets, shared, tenancy
from app.models import Bill, SharedUse, User
from app.pipeline import run_pipeline
from app.settings_store import get_settings
from app.sources.base import RawJob, SourceAdapter

from .test_accounts import H, _client, _signup, site  # noqa: F401

NOW = datetime.now(timezone.utc)


def _owner(app):
    c = _client(app)
    assert c.post("/api/login", json={"password": "owner-password-123"}, headers=H).status_code == 200
    return c


def _uid(email):
    with db.session_scope() as s:
        return s.execute(select(User.id).where(User.email == email)).scalar()


@pytest.fixture
def two(site, monkeypatch):  # noqa: F811
    """The owner with three keys, and two made-up people."""
    # Exercise legacy billing behavior separately from the private installation policy.
    monkeypatch.setattr(shared, "ALLOW_LENDING", True)
    for k in ("anthropic_api_key", "openai_api_key", "theirstack_api_key", "gemini_api_key", "firecrawl_api_key", "hunter_api_key", "gmail_address", "github_token"):
        secrets.set(k, f"OWNER-{k}")
    o = _owner(site)
    a, b = _signup(site, "ana@example.com")[0], _signup(site, "bo@example.com")[0]
    return o, a, b, _uid("ana@example.com"), _uid("bo@example.com")


def _share(o, c, uid, cap=5.0, jobs=True):
    assert o.post("/api/admin/share", json={"theirstack": jobs, "credit_price": 0.0127, "pay_note": "e-Transfer"}, headers=H).status_code == 200
    assert o.post(f"/api/admin/users/{uid}/share", json={"on": True, "cap": cap}, headers=H).status_code == 200
    assert c.post("/api/bill/agree", json={"cap": cap, "jobs": jobs, "credit": 0.0127}, headers=H).status_code == 200


def _ask(uid, tokens=(10_000, 1_000), model="anthropic:claude-sonnet-5-6"):
    with tenancy.acting_as(uid), db.session_scope() as s:
        return coach._ai(s, get_settings(s), model, "tailor", "sys", "lib", "user", {})


def _use(uid, month, what, amount, units=1):
    with tenancy.acting_as(uid), db.session_scope() as s:
        s.add(SharedUse(month=month, what=what, provider="anthropic", units=units, amount=amount, at=NOW))


@pytest.fixture
def ai(monkeypatch):
    keys = []

    def fake(key, *a, **k):
        keys.append(key)
        return "{}", 10_000, 1_000
    monkeypatch.setattr(ai_models, "_anthropic", fake)
    return keys


def test_nothing_is_shared_until_both_agree_and_only_the_allowed_keys(two):
    o, a, b, ua, ub = two

    def seen(uid):
        with tenancy.acting_as(uid):
            return {k for k in secrets.CATALOG if secrets.get(k)}
    assert seen(ua) == set()
    o.post("/api/admin/share", json={"theirstack": False, "credit_price": 0.0127}, headers=H)
    o.post(f"/api/admin/users/{ua}/share", json={"on": True, "cap": 5}, headers=H)
    assert seen(ua) == set()  # they haven't accepted the prices
    assert a.post("/api/bill/agree", json={"cap": 50, "jobs": False, "credit": 0.0127}, headers=H).status_code == 409
    assert a.post("/api/bill/agree", json={"cap": 5, "jobs": False, "credit": 0.0127}, headers=H).status_code == 200
    assert seen(ua) == {"anthropic_api_key", "openai_api_key"} and seen(ub) == set()
    # TheirStack is added later: only after they accept its price
    o.post("/api/admin/share", json={"theirstack": True, "credit_price": 0.0127}, headers=H)
    assert "theirstack_api_key" not in seen(ua)
    a.post("/api/bill/agree", json={"cap": 5, "jobs": True, "credit": 0.0127}, headers=H)
    assert "theirstack_api_key" in seen(ua)
    o.post("/api/admin/share", json={"theirstack": True, "credit_price": 0.02}, headers=H)
    assert "theirstack_api_key" not in seen(ua) and "openai_api_key" in seen(ua)
    # a higher limit needs a new yes, a lower one doesn't
    o.post(f"/api/admin/users/{ua}/share", json={"on": True, "cap": 9}, headers=H)
    assert seen(ua) == set()
    o.post(f"/api/admin/users/{ua}/share", json={"on": True, "cap": 3}, headers=H)
    assert "openai_api_key" in seen(ua)
    a.post("/api/bill/stop", headers=H)
    assert seen(ua) == set()
    assert b.post("/api/bill/agree", json={"cap": 5, "jobs": True, "credit": 0.02}, headers=H).status_code == 403


def test_the_owners_key_is_never_shown_or_tested_for_them(two, site):  # noqa: F811
    import re
    o, a, _, ua, _ = two
    _share(o, a, ua)
    _use(ua, "2026-01", "tailor", 1.0)
    for path, ops_ in site.openapi()["paths"].items():
        if "get" in ops_ and not path.startswith("/api/cron"):
            r = a.get(re.sub(r"\{[^}]+\}", "1", path), follow_redirects=False)
            assert "OWNER-" not in r.text, path
    assert a.post("/api/secrets/openai_api_key/test", headers=H).status_code == 400
    keys = {k["name"]: k for k in a.get("/api/secrets").json()["keys"]}
    assert keys["anthropic_api_key"]["shared"] and not keys["anthropic_api_key"]["set"] and not keys["firecrawl_api_key"]["shared"]
    assert a.get("/api/status").json()["secrets"]["anthropic_api_key"] is True


def test_a_refused_key_isnt_quoted():
    import httpx
    e = ai_models._http_error("openai", httpx.Response(401, json={"error": {"message": "Incorrect API key provided: sk-abc***wxyz"}}))
    assert "sk-" not in str(e)


def test_each_person_is_counted_apart_and_an_own_key_is_never_billed(two, ai):
    o, a, b, ua, ub = two
    _share(o, a, ua)
    _share(o, b, ub)
    _ask(ua)
    _ask(ua)
    _ask(ub)
    one = budget.estimate("claude-sonnet-5-6", 10_000, 1_000)
    now = a.get("/api/bill").json()["now"]
    assert now["lines"] == [{"what": "tailor", "label": "Resumes", "count": 2, "cents": round(2 * one * 100)}] and now["cents"] == round(2 * one * 100)
    assert b.get("/api/bill").json()["now"]["cents"] == round(one * 100)
    a.post("/api/secrets/anthropic_api_key", json={"value": "ANA-key"}, headers=H)
    _ask(ua)
    assert ai == ["OWNER-anthropic_api_key"] * 3 + ["ANA-key"]
    assert a.get("/api/bill").json()["now"]["cents"] == now["cents"]
    _ask(tenancy.OWNER)
    with db.session_scope() as s:
        assert {r.user_id for r in s.execute(select(SharedUse).execution_options(all_users=True)).scalars()} == {ua, ub}


def test_the_limit_stops_the_next_request(two, ai):
    o, a, _, ua, _ = two
    _share(o, a, ua, cap=1)
    _use(ua, shared.month_of(), "tailor", 0.99)
    with pytest.raises(budget.BudgetExceeded, match="monthly limit"):
        _ask(ua)
    assert ai == []
    _use(ua, shared.month_of(), "tailor", 0.05)  # was already running when the limit was reached
    now = a.get("/api/bill").json()["now"]
    assert now["cents"] == 100 and now["lines"][-1]["cents"] == -4
    assert sum(x["cents"] for x in now["lines"]) == 100


class Paid(SourceAdapter):
    kind = "theirstack"
    key = "theirstack:CA"
    asked: list = []

    def fetch(self, since, settings):
        self.asked.append(settings.get("_max_credits"))
        n = min(settings.get("_max_credits", 12), 12)
        base = len(self.asked) * 100
        return [RawJob(source_key=self.key, source_job_id=str(base + i), company=f"Co {base + i}", title="Software Engineer Intern", url=f"https://x.test/{base + i}",
                       locations=["Toronto, ON"], posted_at=NOW - timedelta(hours=2 if i else 90), employment_type="internship") for i in range(n)]


def test_job_credits_are_billed_as_bought_and_spread_over_the_month(two):
    o, a, _, ua, _ = two
    _share(o, a, ua, cap=20)
    Paid.asked = []
    now = datetime(2027, 1, 22, 17, tzinfo=timezone.utc)  # 10 days left: 20 * half / 10 = $1 a day = 78 credits
    with tenancy.acting_as(ua), db.session_scope() as s:
        assert shared.credits(s, now) == 78
    run_pipeline("manual", adapters=[Paid()], use_ai=False)
    with tenancy.acting_as(ua):
        run_pipeline("manual", adapters=[Paid()], use_ai=False)
        with db.session_scope() as s:
            u = s.execute(select(SharedUse)).scalars().one()
            assert Paid.asked[0] is None and u.units == min(12, Paid.asked[1]) and u.what == "jobs"  # the too-old one was paid for too
            assert u.amount == pytest.approx(u.units * 0.0127)
    _use(ua, shared.month_of(), "jobs", 9.99)
    with tenancy.acting_as(ua):
        r = run_pipeline("manual", adapters=[Paid()], use_ai=False)
        assert len(Paid.asked) == 2 and "continues tomorrow" in r["sources"]["theirstack:CA"]["note"]


def test_the_month_ends_in_toronto_and_the_bill_is_made_once(two, site):  # noqa: F811
    o, a, b, ua, ub = two
    assert shared.month_of(datetime(2027, 2, 1, 4, 30, tzinfo=timezone.utc)) == "2027-01"
    assert shared.month_of(datetime(2027, 2, 1, 5, 30, tzinfo=timezone.utc)) == "2027-02"
    _share(o, a, ua)
    _use(ua, "2027-01", "tailor", 1.204)
    _use(ua, "2027-01", "jobs", 0.127, 10)
    assert shared.close_months(datetime(2027, 2, 1, 5, 30, tzinfo=timezone.utc)) == 0  # half an hour into February: wait
    assert shared.close_months(datetime(2027, 2, 1, 6, 30, tzinfo=timezone.utc)) == 1
    assert shared.close_months(datetime(2027, 2, 1, 6, 30, tzinfo=timezone.utc)) == 0
    bill = a.get("/api/bill").json()["bills"][0]
    assert bill["cents"] == 133 and [(x["label"], x["count"], x["cents"]) for x in bill["lines"]] == [("Resumes", 1, 120), ("Job postings found", 10, 13)]
    page = a.get(f"/bill/{bill['id']}")
    assert "$1.33" in page.text and "10 credits" in page.text and "e-Transfer" in page.text
    assert b.get(f"/bill/{bill['id']}").status_code == 404 and b.get("/api/bill").json()["bills"] == []
    assert b.get("/api/admin/bills").status_code == 403 and a.post(f"/api/admin/bills/{bill['id']}/paid", headers=H).status_code == 403
    for path in (f"/api/admin/users/{ua}/share", "/api/admin/share"):
        assert a.post(path, json={"on": True, "cap": 100, "theirstack": True, "credit_price": 0.001}, headers=H).status_code == 403
    assert o.post(f"/api/admin/bills/{bill['id']}/paid", headers=H).status_code == 200
    assert "Paid on" in o.get(f"/bill/{bill['id']}").text and a.get("/api/bill").json()["bills"][0]["paid_at"]


def test_an_old_unpaid_bill_pauses_the_sharing(two):
    o, a, _, ua, _ = two
    _share(o, a, ua)
    with tenancy.acting_as(ua), db.session_scope() as s:
        s.add(Bill(month="2026-01", lines=[], cents=200, closed_at=NOW - timedelta(days=15)))
    with tenancy.acting_as(ua):
        assert secrets.get("openai_api_key") is None
    assert a.get("/api/bill").json()["late"]
    bill = o.get("/api/admin/bills").json()["bills"][0]
    o.post(f"/api/admin/bills/{bill['id']}/paid", headers=H)
    with tenancy.acting_as(ua):
        assert secrets.get("openai_api_key")


def test_wiping_or_deleting_doesnt_erase_what_is_owed(two):
    o, a, _, ua, _ = two
    _share(o, a, ua)
    _use(ua, "2026-01", "tailor", 1.5)
    _use(ua, shared.month_of(), "tailor", 0.5)
    with tenancy.acting_as(ua):
        ops.delete_everything("DELETE EVERYTHING")
    assert a.get("/api/bill").json()["now"]["cents"] == 50
    assert a.post("/api/account/delete", json={"password": "a-good-password"}, headers=H).status_code == 200
    d = o.get("/api/admin/bills").json()
    assert d["bills"] == [] and d["terms"]["left"] == [{"id": ua, "email": "ana@example.com", "cents": 200, "months": ["2026-01", shared.month_of()]}]
    o.post(f"/api/admin/bills/left/{ua}/clear", headers=H)
    assert o.get("/api/admin/bills").json()["terms"]["left"] == []
