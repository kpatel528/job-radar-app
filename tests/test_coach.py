"""Close the gaps: gap report, project ideas, fact writer and stronger wording. AI calls are faked (no network, no cost)."""
from fastapi.testclient import TestClient

from app import ai_models, coach, db, documents
from app.models import AIOutput, Company, Job
from tests.test_studio import _bank

H = {"X-JR": "1"}


def _client():
    from app.main import app
    return TestClient(app)


def _fake(monkeypatch, data, seen=None):
    def call(model_id, system, library, user, schema, max_tokens=16000):
        if seen is not None:
            seen.update(model=model_id, system=system, library=library, user=user, max_tokens=max_tokens)
        return data, 1000, 300, 1.0
    monkeypatch.setattr(ai_models, "call", call)


def _seed_gaps():
    with db.session_scope() as s:
        documents.store(s, "resume_tex", "a.tex", b"x", None, meta={"title": "DevOps Intern", "company": "Acme",
                                                                    "missing": ["Terraform", "CI/CD", "Python", "3+ years of experience"]})
        documents.store(s, "resume_tex", "b.tex", b"x", None, meta={"title": "Cloud Intern", "company": "Beta", "missing": ["Terraform"]})
        c = Company(name="Acme", norm_name="acme")
        s.add(c)
        s.flush()
        for i, (desc, elig) in enumerate([("We use Terraform and CI/CD daily.", "ok"), ("Terraform a plus.", None),
                                          ("Terraform required.", "no"), ("Kubernetes and Docker.", "ok")]):
            s.add(Job(company_id=c.id, title=f"Job {i}", norm_title=f"job {i}", canonical_key=f"k{i}", description=desc, eligibility=elig))


def test_gap_report_ranks_by_open_jobs_and_skips_covered(monkeypatch):
    _bank()
    _seed_gaps()
    with db.session_scope() as s:
        g = coach.gaps(s)
    terms = [r["term"] for r in g["gaps"]]
    assert terms[0] == "Terraform"
    top = g["gaps"][0]
    assert top["jobs"] == 2 and top["resumes"] == 2  # the ineligible job doesn't count
    assert "Python" not in terms  # covered by your facts
    assert not any("years" in t for t in terms)  # not a skill you can build
    assert "Docker" in terms  # a profile gap that an open job asks for
    assert "Java" not in terms  # a profile gap no job asks for


def test_project_ideas_saved_and_listed(monkeypatch):
    _bank()
    _seed_gaps()
    seen = {}
    _fake(monkeypatch, {"ideas": [{"title": "Add CI/CD to Dashboard Project", "gaps_covered": ["CI/CD", "Terraform"], "builds_on": "proj",
                                   "why": "Teams ship code this way.", "steps": ["Add GitHub Actions"], "effort": "one weekend",
                                   "proof": ["Built a pipeline that deploys in [X] minutes"]},
                                  {"title": "New thing", "gaps_covered": [], "builds_on": "nope", "why": "", "steps": [], "effort": "", "proof": []}]}, seen)
    c = _client()
    r = c.post("/api/coach/ideas", json={"terms": ["Terraform", "CI/CD"]}, headers=H).json()
    assert r["ideas"][0]["builds_on_title"] == "Dashboard Project"
    assert r["ideas"][1]["builds_on"] == ""  # unknown entry id is dropped
    assert "asked for by 2 open jobs" in seen["user"]
    assert "t@example.com" not in seen["library"] + seen["user"]  # contact info never goes to the AI
    assert c.get("/api/coach/ideas").json()[0]["id"] == r["id"]
    with db.session_scope() as s:
        assert s.query(AIOutput).filter_by(kind="project_ideas").count() == 1


def test_fact_writer_flags_invented_numbers_and_tools(monkeypatch):
    _bank()
    _fake(monkeypatch, {"facts": ["Automated deploys with GitHub Actions, cutting deploy time from 10 to 2 minutes.",
                                  "Cut deploy time 80% for 500 users.", "Deployed it with Docker on every push."],
                        "questions": ["How many tests run?"]})
    c = _client()
    r = c.post("/api/coach/write-facts", json={"entry_id": "proj", "description": "I set up GitHub Actions so deploys went from 10 to 2 minutes."},
               headers=H).json()
    assert r["facts"][0]["problems"] == []
    assert "500" in r["facts"][1]["problems"][0]  # 80% and 500 aren't in the description
    assert "Docker" in r["facts"][2]["problems"][0]  # a tool the description never names
    assert r["questions"] == ["How many tests run?"]
    # nothing is saved until you confirm; confirming marks the source
    assert c.post("/api/facts/proj", json={"text": r["facts"][0]["text"], "source": "ai"}, headers=H).status_code == 200
    f = next(e for e in c.get("/api/facts").json()["entries"] if e["id"] == "proj")
    assert f["facts"][0]["source"].startswith("written with AI")
    assert c.post("/api/coach/write-facts", json={"entry_id": "proj", "description": "short"}, headers=H).status_code == 400


def test_rewrites_only_ticked_facts_and_flag_new_claims(monkeypatch):
    _bank()
    seen = {}
    _fake(monkeypatch, {"rewrites": [
        {"fact_id": "acme-1", "text": "Cut weekly prep time 30% by building SQL reports for 12 store managers.", "why": "result first"},
        {"fact_id": "acme-2", "text": "Automated data cleaning in Python, Pandas and Tableau.", "why": "x"},
        {"fact_id": "acme-3", "text": "Deployed with Docker.", "why": "unticked fact"},
        {"fact_id": "acme-1", "text": "Built SQL reports for 12 store managers, cutting weekly prep time by 30%.", "why": "unchanged"}]}, seen)
    c = _client()
    r = c.post("/api/coach/rewrite", json={"entry_id": "acme", "jd": "We need SQL reporting."}, headers=H).json()
    ids = [x["fact_id"] for x in r["rewrites"]]
    assert ids == ["acme-1", "acme-2"]  # unticked and unchanged ones are dropped
    assert "acme-3" not in seen["user"] and "TARGET JOB" in seen["user"]
    assert r["rewrites"][0]["problems"] == []
    assert r["rewrites"][1]["problems"] == [] or "Tableau" not in r["rewrites"][1]["problems"][0]  # Tableau isn't in this profile's skills
    assert c.patch("/api/facts/acme/acme-1", json={"text": r["rewrites"][0]["text"], "source": "ai"}, headers=H).status_code == 200
    f = next(e for e in c.get("/api/facts").json()["entries"] if e["id"] == "acme")
    v = next(x for x in f["facts"] if x["id"] == "acme-1")
    assert v["text"].startswith("Cut weekly") and "AI wording, confirmed by you" in v["source"]


def test_rewrite_flags_a_known_skill_the_fact_never_used(monkeypatch):
    _bank()
    _fake(monkeypatch, {"rewrites": [{"fact_id": "proj-1", "text": "Designed a KPI dashboard in Python over 40,000 rows of sales data.", "why": "x"}]})
    r = _client().post("/api/coach/rewrite", json={"entry_id": "proj"}, headers=H).json()
    assert "Python" in r["rewrites"][0]["problems"][0]


def test_coach_runs_as_background_task(monkeypatch):
    _bank()
    _fake(monkeypatch, {"facts": ["Built a thing."], "questions": []})
    c = _client()
    c.post("/api/coach/write-facts", json={"entry_id": "proj", "description": "I built a thing for my class.", "task_id": "task-abc-12345"}, headers=H)
    t = c.get("/api/tasks/task-abc-12345").json()
    assert t["status"] == "done" and t["kind"] == "facts_write" and t["result"]["entry_id"] == "proj"


def test_gap_report_merges_near_duplicates():
    _bank()
    with db.session_scope() as s:
        documents.store(s, "resume_tex", "a.tex", b"x", None, meta={"missing": ["Bloomberg Terminal", "CI/CD tooling"]})
        documents.store(s, "resume_tex", "b.tex", b"x", None, meta={"missing": ["Bloomberg", "CI/CD pipelines"]})
        g = coach.gaps(s)
    rows = {r["term"]: r for r in g["gaps"]}
    assert rows["Bloomberg"]["resumes"] == 2 and "Bloomberg Terminal" not in rows
    assert "CI/CD" in rows and len([t for t in rows if t.startswith("CI/CD")]) == 1
