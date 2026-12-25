from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app import budget, db, notify
from app.config import DEFAULT_SETTINGS
from app.models import Job, JobSource
from app.normalize import canonical_key, norm_company, requisition_id
from app.pipeline import run_pipeline
from app.scoring import pick_top, score_job
from app.sources.base import RawJob, SourceAdapter, SourceError

NOW = datetime(2026, 12, 15, 16, 0, tzinfo=timezone.utc)
PROFILE = {"education": {"gpa": 3.5}, "skills": {"strong": ["Python", "SQL (PostgreSQL)", "React"], "working": ["PyTorch"],
                                                  "exposure": [], "gaps": ["Java", "Docker"]}}


class Fake(SourceAdapter):
    kind = "fake"

    def __init__(self, key, jobs, fail=False):
        self.key, self.jobs, self.fail = key, jobs, fail

    def fetch(self, since, settings):
        if self.fail:
            raise SourceError("boom")
        return list(self.jobs)


def rj(src, sid, company="BMO", title="Software Developer (New Grad)", url=None, posted=None, locs=("Toronto, ON",)):
    return RawJob(source_key=src, source_job_id=sid, company=company, title=title, url=url, locations=list(locs),
                  posted_at=posted, employment_type="fulltime", verified_source=True)


def test_requisition_and_company_normalization():
    u = "https://bmo.wd3.myworkdayjobs.com/External/job/Toronto-ON-CAN/Software-Developer_R260028581"
    assert requisition_id(u) == "R260028581"
    assert norm_company("TD Bank") == norm_company("Toronto Dominion Bank") == "td"
    assert canonical_key("BMO", "x", u, []) == canonical_key("Bank of Montreal", "y", u + "?utm_source=li", [])


def test_only_last_24h_kept_and_cross_source_dedup():
    old = NOW - timedelta(days=10)
    u = "https://bmo.wd3.myworkdayjobs.com/External/job/Toronto-ON-CAN/Software-Developer_R1"
    a = Fake("a", [rj("a", "1", posted=old, url="https://x.com/old"),
                   rj("a", "2", title="Data Analyst New Grad", posted=NOW - timedelta(hours=3), url=u),
                   rj("a", "4", title="Undated New Grad", posted=None, url="https://x.com/undated")])
    r1 = run_pipeline("manual", adapters=[a], now=NOW, use_ai=False)
    assert r1["new"] == 1 and r1["sources"]["a"]["skipped_old"] == 2  # 10-day-old and undated postings are never kept
    # same requisition via another source, posted inside the window -> merged into the same job
    b = Fake("b", [rj("b", "zz", company="Bank of Montreal", title="Data Analyst New Grad", url=u + "?utm_source=x",
                      posted=NOW - timedelta(hours=2))])
    r2 = run_pipeline("manual", adapters=[a, b], now=NOW + timedelta(hours=7), use_ai=False)
    assert r2["new"] == 0
    with db.session_scope() as s:
        assert s.execute(select(func.count()).select_from(Job)).scalar() == 1
        assert s.execute(select(func.count()).select_from(JobSource)).scalar() == 2
    a.jobs.append(rj("a", "3", company="RBC", title="Quantitative Analyst Intern", url="https://rbc.com/j/3",
                     posted=NOW + timedelta(hours=13)))
    r3 = run_pipeline("manual", adapters=[a, b], now=NOW + timedelta(hours=14), use_ai=False)
    assert r3["new"] == 1


def test_fresh_enough_window():
    from app.pipeline import fresh_enough
    assert fresh_enough(NOW - timedelta(hours=23), NOW, 24)
    assert not fresh_enough(NOW - timedelta(hours=25), NOW, 24)
    assert not fresh_enough(None, NOW, 24)
    # date-only (midnight) postings count as the end of that day
    assert fresh_enough(datetime(2026, 12, 14, tzinfo=timezone.utc), NOW, 24)       # yesterday, NOW is 16:00 on the 15th
    assert not fresh_enough(datetime(2026, 12, 13, tzinfo=timezone.utc), NOW, 24)


def test_failed_source_does_not_block_others():
    good = Fake("g", [rj("g", "1", posted=NOW)])
    bad = Fake("bad", [], fail=True)
    r = run_pipeline("manual", adapters=[bad, good], now=NOW, use_ai=False)
    assert r["errors"] == 1 and r["sources"]["g"]["status"] == "success"


def _job(**kw):
    base = {"title": "Software Developer New Grad", "company": "Shopify", "locations": ["Toronto, ON"], "description": "Python and SQL, React.",
            "employment_type": "fulltime", "sponsorship": None, "posted_at": NOW, "deadline": None, "verified_source": True,
            "international": False, "watchlist": False, "extraction": {}}
    base.update(kw)
    return base


def test_eligibility_rules():
    s = DEFAULT_SETTINGS
    assert score_job(_job(description="Must be a Canadian citizen. Python."), PROFILE, s, NOW)["eligibility"] == "no"
    assert score_job(_job(description="Bilingual English and French required"), PROFILE, s, NOW)["eligibility"] == "no"
    assert score_job(_job(locations=["Remote in USA"]), PROFILE, s, NOW)["eligibility"] == "no"
    assert score_job(_job(locations=["Remote"]), PROFILE, s, NOW)["eligibility"] == "unclear"
    assert score_job(_job(sponsorship="Does Not Offer Sponsorship"), PROFILE, s, NOW)["eligibility"] == "unclear"
    assert score_job(_job(description="Minimum GPA of 3.7 required"), PROFILE, s, NOW)["eligibility"] == "no"
    assert score_job(_job(), PROFILE, s, NOW)["eligibility"] == "ok"
    assert score_job(_job(employment_type="parttime", locations=["Ottawa, ON"]), PROFILE, s, NOW)["eligibility"] == "no"


def test_scoring_orders_sensibly():
    s = DEFAULT_SETTINGS
    good = score_job(_job(), PROFILE, s, NOW)["relevance"]
    senior = score_job(_job(title="Senior Software Engineer", description="8+ years of experience. Java, Docker."), PROFILE, s, NOW)["relevance"]
    nontech = score_job(_job(title="Procurement Analyst Intern", description="Category: AI/ML/Data."), PROFILE, s, NOW)
    quant = score_job(_job(title="Quantitative Analyst", company="TD", description="Python SQL statistics"), PROFILE, s, NOW)
    assert good > senior + 20
    assert nontech["track"] is None and nontech["relevance"] <= 35
    assert quant["track"] == "A" and quant["relevance"] >= good - 5


def test_scam_flag_and_top_picks_exclusion():
    s = DEFAULT_SETTINGS
    r = score_job(_job(description="Interview on Telegram. You must purchase equipment with our check."), PROFILE, s, NOW)
    assert "Likely scam" in r["flags"]
    cands = [{"id": 1, "track": "B", "relevance": 90, "eligibility": "ok", "flags": ["Likely scam"]},
             {"id": 2, "track": "B", "relevance": 80, "eligibility": "ok", "flags": []},
             {"id": 3, "track": "A", "relevance": 70, "eligibility": "unclear", "flags": []},
             {"id": 4, "track": "C", "relevance": 99, "eligibility": "no", "flags": []},
             {"id": 5, "track": "B", "relevance": 50, "eligibility": "ok", "flags": []}]
    assert pick_top(cands, s) == [2, 3]


def test_budget_caps():
    with db.session_scope() as s:
        st = dict(DEFAULT_SETTINGS)
        with pytest.raises(budget.NeedsConfirmation):
            budget.check(s, st, "ai", 1.0)
        budget.record(s, "ai", 2.95, "x")
    with db.session_scope() as s:
        with pytest.raises(budget.BudgetExceeded):
            budget.check(s, DEFAULT_SETTINGS, "ai", 0.10)  # daily cap $3
        budget.check(s, DEFAULT_SETTINGS, "ai", 0.04)


def test_quiet_hours_and_notification_dedup():
    late = datetime(2026, 12, 16, 4, 30, tzinfo=timezone.utc)  # 23:30 Toronto
    q = notify.quiet_until(DEFAULT_SETTINGS, late)
    assert q is not None and q.astimezone(timezone.utc).hour == 13  # 08:00 Toronto
    assert notify.quiet_until(DEFAULT_SETTINGS, datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)) is None
    with db.session_scope() as s:
        assert notify.queue(s, DEFAULT_SETTINGS, "urgent", "k1", "hi", ping=True)
        assert not notify.queue(s, DEFAULT_SETTINGS, "urgent", "k1", "hi again", ping=True)


def test_remote_inside_the_us_is_not_a_canadian_job():
    from app.geo import us_only
    assert us_only(["United States", "Remote"]) and us_only(["Columbia, South Carolina, United States", "Remote"])
    assert us_only(["Remote in USA"]) and us_only(["New York, NY"])
    assert not us_only(["Toronto, Ontario, CA"]) and not us_only(["Saint-Aubert, Québec, CA"]) and us_only(["Ontario, CA"])
    for home in (["Remote"], [], ["Remote, Canada (LATAM, Canada, USA)"], ["New York, NY", "Toronto, ON"], ["Edmonton, AB, CA"],
                 ["Toronto, ON, CA, M5H 0A9"], ["Remote, worldwide"]):
        assert not us_only(home), home


def test_one_posting_found_three_ways_is_one_job():
    from app.db import session_scope
    from app.models import Run
    from app.pipeline import upsert
    now = datetime.now(timezone.utc)
    site = "https://zorp.wd3.myworkdayjobs.com/"
    dated = "Software Developer Intern (DevOps) (May 2027 12 Months)"
    with session_scope() as s:
        run = Run(kind="manual", status="running", started_at=now)
        s.add(run)
        s.flush()

        def add(src, title, company, url, loc):
            raw = RawJob(source_key=src, source_job_id=src, company=company, title=title, url=url, locations=[loc],
                         posted_at=now, employment_type="internship", verified_source="workday" in url)
            return upsert(s, raw, run, False, None, now)[0].id
        first = add("zg", "Software Developer Intern - Devops", "Zorp", "https://jobright.ai/jobs/info/zorp1", "Mississauga, ON, Canada")
        assert add("zc", dated, "Zorp", site + "Next-Gen/job/x/Dev_R10826-1", "Mississauga, Canada – Meadowvale Office") == first
        assert add("zt", dated, "Zorp Referral Job Posting Site", site + "Referral/job/x/Dev_R10826", "Mississauga, Canada") == first
        assert add("zo", dated, "Quux", "https://quux.wd3.myworkdayjobs.com/a/job/x/Dev_R10826", "Mississauga, Canada") != first
        summer = add("z1", "Data Intern (Summer 2027)", "Zorp", "https://a.test/1", "Toronto, ON")
        assert add("z2", "Data Intern (Fall 2028)", "Zorp", "https://a.test/2", "Toronto, ON") != summer
        s.rollback()
