"""Model adapters (faked HTTP, no paid calls), plan normalising, and background task tracking."""
import json

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import ai_models, quick_tailor, tasks
from app.main import app

PLAN = {"company": "Acme", "job_title": "Data Intern", "headline_title": "Data", "headline_skills": ["SQL"],
        "experience_section_name": "Experience", "projects_section_name": "Projects", "skill_lines": [],
        "experience": [], "projects": [], "matched_keywords": ["SQL"], "missing_keywords": []}


class Resp:
    def __init__(self, status, body):
        self.status_code, self._b, self.text = status, body, json.dumps(body)

    def json(self):
        return self._b


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setattr("app.ai_models.secrets.get", lambda name: "test-key")


def test_catalog_prices_and_availability(monkeypatch):
    monkeypatch.setattr("app.ai_models.secrets.get", lambda n: "k" if n == "gemini_api_key" else None)
    cat = {m["id"]: m for m in ai_models.catalog()}
    assert cat["gemini:gemini-3.8-flash"]["available"] and not cat["anthropic:claude-opus-5-5"]["available"]
    assert cat["anthropic:claude-haiku-5-5"]["typical_cost"] < cat["anthropic:claude-sonnet-5-5"]["typical_cost"] < cat["anthropic:claude-opus-5-5"]["typical_cost"]
    assert abs(ai_models.cost("anthropic:claude-opus-5-5", 15393, 3846) - 0.138) < 0.001  # matches the real logged run
    with pytest.raises(ai_models.ModelError):
        ai_models.split("made-up:model")


def test_missing_key_is_a_clear_error(monkeypatch):
    monkeypatch.setattr("app.ai_models.secrets.get", lambda n: None)
    with pytest.raises(ai_models.ModelError, match="OpenRouter key"):
        ai_models.call("openrouter:deepseek/deepseek-v4-pro", "s", "lib", "u", quick_tailor.SCHEMA)


def test_openai_adapter(keys, monkeypatch):
    seen = {}

    def post(url, **kw):
        seen.update(url=url, body=kw["json"])
        return Resp(200, {"status": "completed", "usage": {"input_tokens": 100, "output_tokens": 50},
                          "output": [{"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": json.dumps(PLAN)}]}]})
    monkeypatch.setattr(httpx, "post", post)
    data, tin, tout, _ = ai_models.call("openai:gpt-6-luna", "sys", "LIB", "posting", quick_tailor.SCHEMA)
    assert data["company"] == "Acme" and (tin, tout) == (100, 50)
    assert seen["body"]["text"]["format"]["strict"] is True and "LIB" in seen["body"]["instructions"]
    assert seen["body"]["store"] is False


def test_gemini_adapter_falls_back_when_schema_rejected(keys, monkeypatch):
    calls = []

    def post(url, **kw):
        calls.append(kw["json"])
        if "responseJsonSchema" in kw["json"]["generationConfig"]:
            return Resp(400, {"error": {"message": "Unknown name responseJsonSchema"}})
        return Resp(200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "thinking", "thought": True},
                                                                                          {"text": "```json\n" + json.dumps(PLAN) + "\n```"}]}}],
                          "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 7}})
    monkeypatch.setattr(httpx, "post", post)
    data, tin, tout, _ = ai_models.call("gemini:gemini-3.8-flash", "s", "lib", "u", quick_tailor.SCHEMA)
    assert data["job_title"] == "Data Intern" and (tin, tout) == (10, 12) and len(calls) == 2


def test_openrouter_adapter_and_errors(keys, monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda url, **kw: Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(PLAN)}}],
                                                                   "usage": {"prompt_tokens": 3, "completion_tokens": 4}}))
    assert ai_models.call("openrouter:z-ai/glm-5.2", "s", "l", "u", quick_tailor.SCHEMA)[1:3] == (3, 4)
    monkeypatch.setattr(httpx, "post", lambda url, **kw: Resp(200, {"choices": [{"finish_reason": "length", "message": {"content": "{"}}]}))
    with pytest.raises(ai_models.ModelError, match="cut off"):
        ai_models.call("openrouter:z-ai/glm-5.2", "s", "l", "u", quick_tailor.SCHEMA)
    monkeypatch.setattr(httpx, "post", lambda url, **kw: Resp(402, {"error": {"message": "Insufficient credits"}}))
    with pytest.raises(ai_models.ModelError, match="OpenRouter balance is too low"):
        ai_models.call("openrouter:z-ai/glm-5.2", "s", "l", "u", quick_tailor.SCHEMA)


def test_normalize_survives_sloppy_models():
    p = quick_tailor._normalize({"company": None, "headline_skills": "SQL", "skill_lines": [{"label": "Lang", "items": ["Python", 3]}, "junk"],
                                 "experience": [{"entry_id": "e1", "bullets": [{"text": "Did X"}, "bad", {"text": 5}]}, {"no": "id"}]})
    assert p["company"] == "" and p["headline_skills"] == [] and p["projects"] == []
    assert p["skill_lines"] == [{"label": "Lang", "items": ["Python"]}]
    assert p["experience"] == [{"entry_id": "e1", "bullets": [{"text": "Did X", "fact_ids": []}]}]


def test_task_records_result_and_error():
    assert tasks.run("task-ok-0001", "tailor", "T", lambda: {"a": 1}) == {"a": 1}
    assert tasks.get("task-ok-0001")["status"] == "done" and tasks.get("task-ok-0001")["result"] == {"a": 1}

    def boom():
        raise HTTPException(400, "Paste the full job description")
    with pytest.raises(HTTPException):
        tasks.run("task-err-0001", "tailor", "T", boom)
    g = tasks.get("task-err-0001")
    assert g["status"] == "error" and "job description" in g["error"]
    with pytest.raises(HTTPException):  # same id can't start twice
        tasks.run("task-ok-0001", "tailor", "T", lambda: 1)
    with pytest.raises(HTTPException):
        tasks.run("bad id!", "tailor", "T", lambda: 1)


def test_task_api_and_models_api():
    c = TestClient(app, base_url="https://testserver", headers={"X-JR": "1"})
    r = c.post("/api/tailor", json={"jd": "too short", "task_id": "task-api-0001"})
    assert r.status_code == 400
    t = c.get("/api/tasks/task-api-0001").json()
    assert t["status"] == "error" and t["kind"] == "tailor"
    assert c.get("/api/tasks/nope-nope-0001").status_code == 404
    m = c.get("/api/tailor/models").json()
    assert m["default"] == "openai:gpt-6.2-sol" and len(m["models"]) >= 10
    assert c.put("/api/tailor/models/default", json={"model": "gemini:gemini-3.8-flash"}).json()["default"] == "gemini:gemini-3.8-flash"
    assert c.get("/api/tailor/models").json()["default"] == "gemini:gemini-3.8-flash"
    assert c.put("/api/tailor/models/default", json={"model": "x:y"}).status_code == 400


def test_skills_listed_once_and_text_plain():
    from app import latex
    lines = [{"label": "A", "items": ["Python", "Bash/Linux", "Bash", "Linux"]},
             {"label": "B", "items": ["Python (Pandas, NumPy)", "Tableau", "tableau", "Git/GitHub", "GitHub"]}]
    gone = quick_tailor._dedupe_skills(lines)
    assert set(gone) == {"Python", "Bash", "Linux", "tableau", "GitHub"}
    assert [i for sl in lines for i in sl["items"]] == ["Bash/Linux", "Python (Pandas, NumPy)", "Tableau", "Git/GitHub"]
    assert latex.esc("privacy\u2011by\u2011design") == "privacy-by-design"


def test_header_uses_short_link_labels():
    from app import latex
    h = latex.header({"name": "A B", "location": "Toronto, ON", "linkedin": "linkedin.com/in/a-b-0123", "github": "github.com/ab"}, "")
    assert r"\href{https://www.linkedin.com/in/a-b-0123}{LinkedIn}" in h and r"\href{https://github.com/ab}{GitHub}" in h
    assert "hidelinks" in h and "0123}{" not in h.replace("a-b-0123}{LinkedIn", "")


def test_same_percent_result_kept_once():
    e1, e2 = {"title": "Birch"}, {"title": "Capstone"}
    plan = {"experience": [{"entry": e1, "bullets": ["Cut review time 40% by automating checks", "Audited 10,000+ records, saving 40% of review time"]},
                           {"entry": e2, "bullets": ["Kept 97.4% data integrity"]}], "projects": []}
    msgs = quick_tailor._drop_repeated_results(plan)
    assert plan["experience"][0]["bullets"] == ["Cut review time 40% by automating checks"] and len(msgs) == 1


def test_same_percent_in_two_entries_is_kept():
    plan = {"experience": [{"entry": {"title": "Capstone"}, "bullets": ["Validate feeds", "Keep 97.4% data integrity"]}],
            "projects": [{"entry": {"title": "Rehab"}, "bullets": ["Capture sensor data with 97.4% valid readings", "Export to CSV"]}]}
    assert quick_tailor._drop_repeated_results(plan) == [] and len(plan["projects"][0]["bullets"]) == 2


def test_skill_names_inside_a_grouped_skill():
    allowed = ["Excel (XLOOKUP, Pivot Tables)", "MS SQL Server", "SQL"]
    assert quick_tailor._skill_ok("Pivot Tables", allowed, "") and quick_tailor._skill_ok("XLOOKUP", allowed, "")
    assert not quick_tailor._skill_ok("Kubernetes", allowed, "")
    lines = [{"label": "A", "items": ["SQL", "MS SQL Server", "SQL (PostgreSQL)"]}]
    quick_tailor._dedupe_skills(lines)
    assert lines[0]["items"] == ["MS SQL Server", "SQL (PostgreSQL)"]
    lines = [{"label": "A", "items": ["SQL", "MS SQL Server"]}]
    assert quick_tailor._dedupe_skills(lines) == [] and lines[0]["items"] == ["SQL", "MS SQL Server"]


def test_estimates_stay_estimates():
    fact = "Designed secure transmission in Node.js, which cut estimated breach risk by 95%."
    bk = {"entries": [{"id": "a", "title": "Intern", "section": "experience", "dates": "2025"}], "skills": {}}

    def run(text, facts):
        plan = {"experience": [{"entry_id": "a", "bullets": [{"text": text, "fact_ids": list(facts)}]}]}
        out, fixes = quick_tailor.check(plan, bk, {k: ("a", v) for k, v in facts.items()}, [])
        return out["experience"][0]["bullets"][0], fixes
    text, fixes = run("Cut breach risk by 95% with Node.js", {"f1": fact})
    assert "estimated" in text and len(fixes) == 1
    assert run("Cut estimated breach risk by 95%", {"f1": fact})[0] == fact
    assert run("Cut breach risk by 95%", {"f1": fact, "f2": "Cut breach risk by 95% in an audit"})[0] == fact  # partial quotations can omit context


def test_hundred_percent_is_not_a_repeat():
    plan = {"experience": [{"entry": {"title": "A"}, "bullets": ["Validate 100% of records", "Kept 100% reconciliation accuracy"]}], "projects": []}
    assert quick_tailor._drop_repeated_results(plan) == [] and len(plan["experience"][0]["bullets"]) == 2


def test_busy_provider_is_retried(keys, monkeypatch):
    replies = [Resp(503, {"error": {"message": "high demand"}}),
               Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(PLAN)}}], "usage": {}})]
    monkeypatch.setattr(httpx, "post", lambda url, **kw: replies.pop(0))
    monkeypatch.setattr(ai_models.time, "sleep", lambda s: None)
    assert ai_models.call("openrouter:z-ai/glm-5.2", "s", "l", "u", quick_tailor.SCHEMA)[0]["company"] == "Acme"
    monkeypatch.setattr(httpx, "post", lambda url, **kw: Resp(503, {"error": {"message": "high demand"}}))
    with pytest.raises(ai_models.ModelError, match="busy right now"):
        ai_models.call("openrouter:z-ai/glm-5.2", "s", "l", "u", quick_tailor.SCHEMA)


def test_openrouter_reserves_at_most_8000_tokens(keys, monkeypatch):
    seen = {}

    def post(url, **kw):
        seen.update(kw["json"])
        return Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(PLAN)}}], "usage": {}})
    monkeypatch.setattr(httpx, "post", post)
    ai_models.call("openrouter:z-ai/glm-5.2", "s", "l", "u", quick_tailor.SCHEMA)
    assert seen["max_tokens"] == 8000


@pytest.mark.parametrize("text,present,want", [
    ("Built a dashboard", True, "Build a dashboard"), ("Deployed the app", True, "Deploy the app"),
    ("Engineer a pipeline", False, "Engineered a pipeline"), ("Lead data work", False, "Led data work"),
    ("Cut time 40%", True, "Cut time 40%"), ("Spearheaded X", True, "Spearheaded X"), ("Analyzed data", True, "Analyze data")])
def test_tense_matches_entry(text, present, want):
    assert quick_tailor._tense(text, present) == want


def _lib(facts):
    return {"entries": [{"id": "e", "section": "projects", "title": "T", "org": "", "dates": "2026 - Present", "facts": facts, "variants": []}],
            "skills": {}, "skill_lines": [], "education": []}


def test_spare_fact_fills_without_repeating():
    facts = ["Built SQL validation checks for sensor telemetry records, reaching 99% accuracy across all tables.",
             "Performed SQL validation of sensor telemetry records and kept accuracy at 99% in every table.",  # same result: skip
             "Leveraged Python to deliver a robust and seamless reporting platform for many different users.",  # buzzwords: skip
             "Painted the office walls blue and arranged new furniture over one long summer weekend.",  # nothing the job asks for: skip
             "Performed weekly Python backups of customer orders and wrote the recovery guide for new staff."]
    bk = _lib(facts)
    c = {"entry": bk["entries"][0], "bullets": ["Build SQL validation checks for sensor telemetry records, reaching 99% accuracy across all tables."]}
    plan = {"experience": [], "projects": [c], "matched_keywords": ["Python", "SQL"], "headline_skills": []}
    got = quick_tailor._spare(bk, plan)
    assert got[0] is c and got[1] == "Perform weekly Python backups of customer orders and wrote the recovery guide for new staff."
    c["bullets"][0] = c["bullets"][0].rstrip(".")
    assert not quick_tailor._spare(bk, plan)[1].endswith(".")  # follows the page's own style
    c["bullets"].append(got[1])
    assert quick_tailor._spare(bk, plan) is None


def test_new_claude_models_listed_and_incomplete_answer_is_an_error(monkeypatch):
    import types

    import anthropic
    assert {"anthropic:claude-sonnet-5-6", "anthropic:claude-opus-5-6"} <= set(ai_models.BY_ID)
    sent = {}

    def create(**kw):
        sent.update(kw)
        return types.SimpleNamespace(stop_reason="schema_enforcement_failed", content=[], usage=None)
    client = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(create=create)))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **k: client)
    with pytest.raises(ai_models.ModelError, match="incomplete"):
        ai_models._anthropic("k", "claude-sonnet-5-6", "s", "l", "u", {}, 100)
    assert sent["model"] == "claude-sonnet-5-6" and "thinking" not in sent and sent["fallbacks"] == "default"


def test_header_skills_are_always_in_the_skills_section():
    bk = _lib(["Built Python checks for sensor records in PostgreSQL."])
    bk["skills"] = {"strong": ["Python", "SQL", "Pandas", "PostgreSQL"]}
    _, facts, allowed = quick_tailor._fact_library(bk)
    plan = {"experience": [], "projects": [], "headline_skills": ["Python", "SQL", "Pandas"],
            "skill_lines": [{"label": "Data", "items": ["Pandas", "PostgreSQL"]}]}
    got, _ = quick_tailor.check(plan, bk, facts, allowed)
    assert got["skill_lines"] == [{"label": "Core Skills", "items": ["Python", "SQL"]}, {"label": "Data", "items": ["Pandas", "PostgreSQL"]}]
