"""LinkedIn jobs come from TheirStack's data, never from linkedin.com."""
from datetime import datetime, timezone

from app import liveness
from app.sources import theirstack
from app.sources.registry import build_adapters

ST = {"theirstack": {}, "freshness": {"max_age_hours": 24}}


def _capture(monkeypatch, rows=()):
    sent = []

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": list(rows)}

    def fake_post(url, json, headers, timeout):
        assert url.startswith("https://api.theirstack.com/")
        sent.append(json)
        return R()
    monkeypatch.setattr(theirstack.httpx, "post", fake_post)
    monkeypatch.setattr("app.secrets.get", lambda name: "k")
    return sent


def test_same_filters_but_no_overlap(monkeypatch):
    sent = _capture(monkeypatch)
    theirstack.TheirStackLinkedIn().fetch(None, ST)
    theirstack.TheirStack().fetch(None, ST)
    li, other = sent
    assert li.pop("url_domain_or") == ["linkedin.com"] and other.pop("url_domain_not") == ["linkedin.com"]
    li.pop("limit"), other.pop("limit")
    assert li == other


def test_known_jobs_are_not_bought_again(monkeypatch):
    sent = _capture(monkeypatch)
    theirstack.TheirStackLinkedIn().fetch(None, {**ST, "_known_ids": ["12", "34", "not-a-number"]})
    assert sent[0]["job_id_not"] == [12, 34]


def test_zero_limit_spends_nothing(monkeypatch):
    sent = _capture(monkeypatch)
    assert theirstack.TheirStackLinkedIn().fetch(None, {**ST, "theirstack": {"linkedin_max_per_run": 0}}) == []
    assert sent == []


def test_company_link_is_used_to_apply_and_linkedin_link_is_kept(monkeypatch):
    li = "https://www.linkedin.com/jobs/view/1"
    _capture(monkeypatch, [{"id": 1, "job_title": "Data Intern", "company": "X", "final_url": "https://x.com/apply", "url": li,
                            "source_url": li, "date_posted": datetime.now(timezone.utc).date().isoformat()}])
    j = theirstack.TheirStackLinkedIn().fetch(None, ST)[0]
    assert j.source_key == "theirstack:linkedin" and j.url == "https://x.com/apply" and j.source_url == li


def test_registered_and_never_auto_opened():
    keys = [a.key for a in build_adapters({"employer_boards": []})]
    assert keys.index("theirstack:linkedin") < keys.index("theirstack:CA")
    assert not liveness.auto_checkable("https://ca.linkedin.com/jobs/view/1")
    assert liveness.auto_checkable("https://boards.greenhouse.io/x/1") and liveness.auto_checkable("https://notlinkedin.com/x")


def test_linkedin_tab_end_to_end():
    """A second run is told which jobs are already stored, and the tab shows only LinkedIn jobs."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.pipeline import run_pipeline
    from app.sources.base import RawJob, SourceAdapter
    now, asked = datetime.now(timezone.utc), []

    class Fake(SourceAdapter):
        kind = "theirstack"

        def __init__(self, key, jid, title, link):
            self.key, self.jid, self.title, self.link = key, jid, title, link

        def fetch(self, since, settings):
            asked.append((self.key, sorted(settings["_known_ids"])))
            return [RawJob(source_key=self.key, source_job_id=self.jid, company=f"Co{self.jid}", title=self.title, url=f"https://co{self.jid}.com/j",
                           locations=["Toronto, ON"], posted_at=now, employment_type="internship", source_url=self.link)]
    ads = [Fake("theirstack:linkedin", "1", "Data Analyst Intern", "https://www.linkedin.com/jobs/view/1"),
           Fake("theirstack:CA", "2", "Software Developer Intern", "https://co2.com/j")]
    run_pipeline("manual", adapters=ads, use_ai=False)
    run_pipeline("manual", adapters=ads, use_ai=False)
    assert asked[0][1] == [] and asked[2][1] == ["1", "2"]
    c = TestClient(app)
    got = c.get("/api/jobs?tab=linkedin&only_new=false").json()["jobs"]
    assert [j["title"] for j in got] == ["Data Analyst Intern"] and got[0]["linkedin"] is True
    every = c.get("/api/jobs?tab=all&only_new=false").json()["jobs"]
    assert {j["title"]: j["linkedin"] for j in every} == {"Data Analyst Intern": True, "Software Developer Intern": False}
