"""Making a resume quickly: less thinking for the model it was compared on, Fast mode only when chosen, and few page builds."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import advance, ai_models, autopilot, db, latex, quick_tailor, routes_studio
from app.settings_store import get_settings

SOL, LUNA = "openai:gpt-6.2-sol", "openai:gpt-6-luna"


@pytest.fixture()
def sent(monkeypatch):
    out = []

    class R:
        status_code = 200

        def json(self):
            return {"status": "completed", "usage": {"input_tokens": 1000, "output_tokens": 100},
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}]}
    monkeypatch.setattr("app.ai_models.secrets.get", lambda n: "k")
    monkeypatch.setattr(httpx, "post", lambda url, **kw: out.append(kw["json"]) or R())
    return out


def test_only_the_compared_model_thinks_less_or_runs_fast(sent):
    ai_models.call(SOL, "s", "l", "u", {}, quick=True, fast=True)
    ai_models.call(LUNA, "s", "l", "u", {}, quick=True, fast=True)
    ai_models.call(SOL, "s", "l", "u", {})
    assert sent[0]["reasoning"] == {"effort": "low"} and sent[0]["service_tier"] == "fast"
    assert all("reasoning" not in b and "service_tier" not in b for b in sent[1:])
    assert ai_models.cost(SOL, 1000, 100, True) == 2 * ai_models.cost(SOL, 1000, 100)
    assert ai_models.cost(LUNA, 1000, 100, True) == ai_models.cost(LUNA, 1000, 100)


def test_corrections_get_the_longer_thinking_and_fast_is_paid_for(sent):
    with db.session_scope() as s:
        _, normal = quick_tailor._call_model(s, get_settings(s), SOL, "lib", "jd", "", "")
        _, fast = quick_tailor._call_model(s, get_settings(s), SOL, "lib", "jd", "", "", "fix these", True)
    assert "reasoning" in sent[0] and "service_tier" not in sent[0]
    assert "reasoning" not in sent[1] and sent[1]["service_tier"] == "fast"
    assert fast["cost"] == pytest.approx(2 * normal["cost"])


def test_the_switch_starts_off_and_resumes_made_ahead_never_use_it(monkeypatch):
    from app.main import app
    from tests.test_autopilot import _job
    c, asked = TestClient(app), []
    assert c.get("/api/tailor/models").json()["fast"] is False
    assert c.put("/api/tailor/models/fast", json={"on": True}, headers={"X-JR": "1"}).json() == {"fast": True}
    assert c.get("/api/tailor/models").json()["fast"] is True

    def tailor_new(body):
        asked.append(body.fast)
        return {}
    monkeypatch.setattr(routes_studio, "tailor_new", tailor_new)
    jid = _job("Intern", "https://x.example/1", description="Build data pipelines. " * 60)
    for ahead in (False, True):
        with pytest.raises(Exception, match="one clean page"):
            autopilot.resume(autopilot.ResumeIn(job_id=jid, ahead=ahead))
    assert asked == [None, False]  # None: whatever the switch says
    monkeypatch.setattr(autopilot, "resume", lambda b: asked.append(b.ahead) or {"cost": 0})
    advance._one(jid, advance.utcnow())
    assert asked[-1] is True


@pytest.mark.parametrize(("fills", "want", "most"), [
    ([97], "3.8pt", 1),
    ([94, 95, 96, 97, 98], "5.0pt", 4),
    ([94, 97, 98, 99, 100], "4.2pt", 4),
    ([94, 94.5, 95, 95.5, 96], "5.6pt", 4),
    ([94, 95, 0, 0, 0], "4.2pt", 4),       # 0: spills onto a second page
    ([94, 0, 0, 0, 0], "3.8pt", 4)])
def test_the_smallest_gap_that_fills_the_page_is_found_in_few_builds(monkeypatch, tmp_path, fills, want, most):
    gaps, built = ["3.8pt", "4.2pt", "4.6pt", "5.0pt", "5.6pt"], []
    monkeypatch.setattr(quick_tailor, "_doc", lambda *a: {})
    monkeypatch.setattr(quick_tailor, "_glued", lambda p: False)
    monkeypatch.setattr(latex, "render_resume", lambda doc, knobs, tpl: knobs["itemgap"])
    monkeypatch.setattr(latex, "compile_tex", lambda tex, out: (built.append(tex) or out.write_bytes(tex.encode()) > 0, "ok"))

    def look(pdf, name=""):
        f = fills[gaps.index(pdf.read_text())]
        return {"pages": 1 if f else 2, "fill_pct": f or 101}
    monkeypatch.setattr(latex, "check_pdf", look)
    out = tmp_path / "r.pdf"
    tex, ch = quick_tailor.fit({"contact": {}}, {"experience": [], "projects": []}, {"latex": {}}, out)
    assert tex == want == out.read_text() and ch["pages"] == 1 and len(built) <= most
    assert json.dumps(ch)
