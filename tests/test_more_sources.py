import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import scoring
from app.sources import directory as D
from app.sources import lists as L
from app.sources import open_boards as O
from app.sources.base import SourceError, employment_type, parse_time
from app.sources.registry import build_adapters

NOW = datetime(2026, 12, 24, 20, tzinfo=timezone.utc)


# ---------- shared helpers ----------
def test_internal_and_international_are_not_internships():
    assert employment_type("Internal Auditor") == employment_type("International Sales Manager") == "fulltime"
    assert employment_type("Software Developer Intern - DevOps") == employment_type("Data Co-op") == "internship"
    assert employment_type("Barista, part-time") == "parttime"


def test_descriptions_keep_their_paragraphs_and_bullets():
    from app.sources.base import clean_html
    assert clean_html("&lt;p&gt;Hi&amp;nbsp;there&lt;/p&gt;&lt;ul&gt;&lt;li&gt;SQL&lt;/li&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;") == "Hi there\n• SQL\n• Python"
    assert clean_html(None) == "" and clean_html("a  b") == "a b"


def test_parse_time_forms():
    assert parse_time(1798148290) == parse_time(1798148290000)
    assert parse_time("2026-12-18T14:54:19-05:00") == parse_time("2026-12-18T19:54:19Z")
    assert parse_time("2026-12-23") == datetime(2026, 12, 23, tzinfo=timezone.utc)
    assert parse_time(None) is None and parse_time("soon") is None


# ---------- lists on GitHub ----------
MD = """intro
| Company | Role | Location | Posted | Visa | **Apply** |
| --- | --- | --- | --- | --- | --- |
| **Acme** | Data Intern | Ottawa | First seen 17h |  | [<img src="images/apply.png" alt="Apply">](https://acme.com/j/1?utm_source=zapply) |
| ↳ | Junior Developer | Toronto, ON | 3d |  | [<img src="x.png">](https://acme.com/j/2?gh_jid=7&utm_source=zapply) |
| Bad row with no link | Role | Here | 1d | | soon |

| Company | Position | Location | Posting | Age |
|---|---|---|---|---|
| <a href="https://b.com"><strong>B &amp; Co</strong></a> | ML Intern \\| 2027 | Zürich, Switzerland | <a href="https://b.com/j"><img src="i.png"/></a> | 2d |
"""


def test_table_reader_finds_columns_by_name():
    rows = L.parse_table(MD, NOW)
    assert [(r["company"], r["title"], r["url"]) for r in rows] == [
        ("Acme", "Data Intern", "https://acme.com/j/1"), ("Acme", "Junior Developer", "https://acme.com/j/2?gh_jid=7"), ("B & Co", "ML Intern | 2027", "https://b.com/j")]
    assert rows[0]["posted"] == NOW - timedelta(hours=17) and rows[1]["posted"] == NOW - timedelta(days=3)


@pytest.mark.parametrize("text,want", [("Dec 24, 2026", datetime(2026, 12, 24, tzinfo=timezone.utc)), ("2 days ago", NOW - timedelta(days=2)), ("45m", NOW - timedelta(minutes=45)),
                                       ("1mo", NOW - timedelta(days=30)), ("today", NOW), ("Dec 23", datetime(2026, 12, 23, tzinfo=timezone.utc)), ("—", None)])
def test_posted_words(text, want):
    assert L.when(text, NOW) == want


def test_a_junior_role_in_an_internship_list_still_fails_the_gate(monkeypatch):
    monkeypatch.setattr(L, "get", lambda repo, path: httpx.Response(200, text=MD))
    jobs = L.TableList("x/Canada-Internships", "README.md", "internship").fetch(None, {"entry_level_only": False})
    gate = {j.title: scoring.job_level({"title": j.title, "description": "", "employment_type": j.employment_type}, None)[0] for j in jobs}
    assert gate["Data Intern"] and not gate["Junior Developer"]
    kept = {j.title for j in L.TableList("x/Canada-Internships", "README.md", "internship").fetch(None, {})}
    assert "Data Intern" in kept and "Junior Developer" not in kept  # and it isn't stored in the first place


def test_a_list_that_changed_its_format_is_an_error_not_silence(monkeypatch):
    monkeypatch.setattr(L, "get", lambda repo, path: httpx.Response(200, text="# moved"))
    with pytest.raises(SourceError):
        L.TableList("x/y").fetch(None, {})
    monkeypatch.setattr(L, "get", lambda repo, path: httpx.Response(200, text='{"jobs": 3}'))
    for a in (L.Coawp(), L.TorontoRadar()):
        with pytest.raises(SourceError):
            a.fetch(None, {})


# ---------- employer directory ----------
@pytest.mark.parametrize("url,want", [
    ("https://jobs.lever.co/kepler/0cfe3ce0/apply", ("lever", "kepler")), ("https://job-boards.greenhouse.io/kensingtontours/jobs/53", ("greenhouse", "kensingtontours")),
    ("https://jobs.ashbyhq.com/Jerry.ai/bf4f", ("ashby", "Jerry.ai")), ("https://jobs.smartrecruiters.com/Ubisoft2/7440", ("smartrecruiters", "Ubisoft2")),
    ("https://apply.workable.com/huggingface/j/81B", ("workable", "huggingface")), ("https://apply.workable.com/j/81B", None), ("https://acme.com/careers", None), (None, None)])
def test_employer_from_a_job_link(url, want):
    assert D.board_in(url) == want


def test_directory_file_is_sound():
    boards = D.load()
    assert len(boards) > 1500 and sum(b[3] for b in boards) > 200
    assert len({(a, t.lower()) for a, t, _, _ in boards}) == len(boards)


def _api(handler, monkeypatch):
    real = httpx.AsyncClient
    monkeypatch.setattr(D.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(handler), **{x: v for x, v in k.items() if x != "limits"}))
    monkeypatch.setattr(D, "PACE", {})
    monkeypatch.setattr(D, "learned", lambda: [])
    D._cache.clear()


def _gh(title, loc, jid=1, posted=None):
    return {"id": jid, "title": title, "absolute_url": f"https://boards.greenhouse.io/a/jobs/{jid}", "location": {"name": loc},
            "first_published": (posted or datetime.now(timezone.utc)).isoformat()}


def test_directory_keeps_only_fresh_entry_level_canadian_roles(monkeypatch):
    old = datetime.now(timezone.utc) - timedelta(days=9)
    rows = [_gh("Software Intern", "Toronto, ON", 1), _gh("Senior Developer", "Toronto, ON", 2), _gh("Software Intern", "Austin, TX", 3), _gh("Data Intern", "Montreal, Canada", 4, old),
            _gh("Analyst", "Vancouver, BC, Canada", 5), _gh("Analyst II", "Toronto, ON", 6)]
    asked = []

    def handler(req):
        asked.append(req.url.path)
        if req.url.path.endswith("/jobs"):
            return httpx.Response(200, json={"jobs": rows})
        return httpx.Response(200, json={"content": "&lt;p&gt;For recent graduates&lt;/p&gt;" if req.url.path.endswith("/5") else "Hello"})
    _api(handler, monkeypatch)
    monkeypatch.setattr(D, "load", lambda: [("greenhouse", "a", "Acme", True)])
    d = D.Directory()
    jobs = d.fetch(None, {"entry_level_only": True, "freshness": {"max_age_hours": 24}})
    assert sorted(j.title for j in jobs) == ["Analyst", "Software Intern"] and jobs[0].verified_source
    assert not any(p.endswith(("/2", "/3", "/4", "/6")) for p in asked)  # details are fetched only for roles that can pass
    assert d.note == "1 employers checked"
    n = len(asked)
    D.Directory().fetch(None, {"entry_level_only": True, "freshness": {"max_age_hours": 24}})
    assert len(asked) == n  # a second account in the same hour reuses the answers


def test_directory_backs_off_and_survives_broken_boards(monkeypatch):
    calls = {}

    async def no_wait(_):
        return None

    def handler(req):
        t = req.url.path.split("/")[3]
        calls[t] = calls.get(t, 0) + 1
        return {"gone": httpx.Response(404), "odd": httpx.Response(200, json={"jobs": [{"id": 1}]})}.get(t) or httpx.Response(429)
    _api(handler, monkeypatch)
    monkeypatch.setattr(D.asyncio, "sleep", no_wait)
    monkeypatch.setitem(D.AT_ONCE, "greenhouse", 1)
    monkeypatch.setattr(D, "load", lambda: [("greenhouse", t, t, True) for t in ("gone", "odd", *(f"busy{i}" for i in range(9)))])
    d = D.Directory()
    assert d.fetch(None, {}) == []
    assert calls["busy0"] == 3 and "busy5" not in calls  # three refusals and this system is left alone
    assert "1 didn't answer" in d.note and "9 left for next time" in d.note


def test_every_system_is_understood():
    iso = "2026-12-23T01:00:00Z"
    got = {
        "lever": [{"id": "1", "text": "Dev Intern", "hostedUrl": "https://jobs.lever.co/a/1", "createdAt": 1798148290000, "categories": {"location": "Toronto"}, "descriptionPlain": "Hi"}],
        "ashby": {"jobs": [{"id": "1", "title": "Dev Intern", "jobUrl": "https://jobs.ashbyhq.com/a/1", "location": "Toronto", "publishedAt": iso, "descriptionPlain": "Hi"},
                           {"id": "2", "title": "Hidden", "isListed": False}]},
        "smartrecruiters": {"content": [{"id": "1", "name": "Dev Intern", "company": {"identifier": "A", "name": "Acme"}, "releasedDate": iso, "location": {"fullLocation": "Montreal, QC, Canada"}}]},
        "workable": {"jobs": [{"shortcode": "1", "title": "Dev Intern", "url": "https://apply.workable.com/j/1", "published_on": "2026-12-23", "locations": [{"city": "Toronto", "region": "Ontario", "country": "Canada"}]}]},
        "recruitee": {"offers": [{"id": 1, "title": "Dev Intern", "careers_url": "https://a.recruitee.com/o/x", "city": "Toronto", "country": "Canada", "published_at": "2026-12-23 01:28:44 UTC", "description": "<p>Hi</p>"}]},
    }
    for ats, data in got.items():
        rows = D.parse(ats, json.loads(json.dumps(data)))
        assert len(rows) == 1 and rows[0]["title"] == "Dev Intern" and parse_time(rows[0]["posted"]) and D.in_reach(rows[0]["locs"], False), ats


def test_employers_are_learned_from_links(monkeypatch):
    from app.db import session_scope
    from app.models import Company, Job
    with session_scope() as s:
        c = Company(name="Newco", norm_name="newco")
        s.add(c)
        s.flush()
        s.add(Job(company_id=c.id, title="Intern", norm_title="intern", apply_url="https://jobs.lever.co/newco-xyz/1", canonical_key="k", last_seen_at=datetime.now(timezone.utc)))
    assert D.learned() == [("lever", "newco-xyz", "Newco", True)]


# ---------- open boards ----------
FEED = """<feed><entry><title type="html"><![CDATA[software developer]]></title><link rel="alternate" href="https://www.jobbank.gc.ca/jobsearch/jobposting/50988065"/>
<updated>2026-12-24T12:00:00Z</updated><summary type="html"><![CDATA[<strong>Job number:</strong> 6<br /><strong>Location:</strong> Halifax (NS)  <br /><strong>Employer:</strong> Kettle &amp; Co<br /><strong>Salary:</strong> $40.00 hourly]]></summary></entry></feed>"""


def test_job_bank_feed(monkeypatch):
    monkeypatch.setattr(O.time, "sleep", lambda _: None)
    monkeypatch.setattr(O.httpx, "get", lambda *a, **k: httpx.Response(200, text=FEED, request=httpx.Request("GET", "https://x")))
    jobs = O.JobBank().fetch(None, {})
    assert len(jobs) == 1  # the same posting from five searches
    assert (jobs[0].title, jobs[0].company, jobs[0].locations, jobs[0].salary_text) == ("Software developer", "Kettle & Co", ["Halifax, NS"], "$40.00 hourly")


def test_adzuna_is_off_without_keys_and_never_shows_them(monkeypatch):
    a = O.Adzuna()
    assert a.fetch(None, {}) == [] and "off" in a.note
    monkeypatch.setattr(O.secrets, "get", lambda n: "s3cret")
    monkeypatch.setattr(O.httpx, "get", lambda url, **k: httpx.Response(401, request=httpx.Request("GET", url, params=k["params"])))
    with pytest.raises(SourceError) as e:
        a.fetch(None, {})
    assert "s3cret" not in str(e.value) and "401" in str(e.value)


def test_remote_jobs_only_where_canada_is_allowed():
    assert O._reach("Worldwide") and O._reach("USA, Canada, Brazil") and O._reach("North America")
    assert O._reach("USA") is None and O._reach("Germany") is None


def test_registry_has_no_duplicate_keys():
    keys = [a.key for a in build_adapters({"employer_boards": []})]
    assert len(keys) == len(set(keys)) and "directory" in keys and "jobbank" in keys


def test_free_sources_run_side_by_side_and_one_failure_stays_alone():
    import threading

    from app import pipeline
    from app.sources.base import RawJob, SourceAdapter
    meet = threading.Barrier(2, timeout=5)

    class A(SourceAdapter):
        kind, parallel, note = "test", True, "hello"

        def __init__(self, key, bad=False):
            self.key, self.bad = key, bad

        def fetch(self, since, settings):
            meet.wait()  # passes only if both are being fetched at once
            if self.bad:
                raise SourceError("down")
            return [RawJob(source_key=self.key, source_job_id="1", company="Acme", title="Data Intern", url="https://a.co/1", locations=["Toronto, ON"],
                           posted_at=datetime.now(timezone.utc), employment_type="internship")]
    r = pipeline.run_pipeline("manual", adapters=[A("t:a"), A("t:b", True)], use_ai=False)
    src = r["stats"]["sources"] if "stats" in r else r["sources"]
    assert src["t:a"]["new"] == 1 and src["t:a"]["note"] == "hello" and src["t:b"]["status"] == "failed"
