from datetime import datetime, timezone

from app.sources.jobright_github import parse_date, parse_readme

MD = """# 2026 New Grad Jobs
| Company | Job Title | Location | Work Model | Date Posted |
| ----- | --------- |  --------- | ---- | ------- |
| **[Shopify](https://shopify.com)** | **[Software Engineer, New Grad](https://jobright.ai/jobs/info/6a96788e26613756de6d836b?utm_source=1103)** | Toronto, ON, Canada | Hybrid | Dec 20 |
| ↳ | **[Data Intern](https://jobright.ai/jobs/info/6b243da84f423626a864d81b?utm_source=1103)** | Remote | Remote | Dec 19 |
| **[Acme](https://acme.com)** | **[Analyst](https://jobright.ai/jobs/info/abc123)** | Austin, TX, United States | On Site | Jan 03 |
"""
TODAY = datetime(2026, 12, 20, 10, tzinfo=timezone.utc)


def test_parse_readme_rows_and_carry_over_company():
    rows = parse_readme(MD, TODAY)
    assert [r["company"] for r in rows] == ["Shopify", "Shopify", "Acme"]
    assert rows[0]["title"] == "Software Engineer, New Grad" and rows[0]["id"] == "6a96788e26613756de6d836b"
    assert rows[0]["posted"] == datetime(2026, 12, 20, tzinfo=timezone.utc)
    assert rows[1]["work_model"] == "Remote"


def test_dates_without_year():
    assert parse_date("Dec 19", TODAY).year == 2026
    assert parse_date("Jan 03", TODAY) == datetime(2026, 1, 3, tzinfo=timezone.utc)
    assert parse_date("Dec 21", datetime(2027, 1, 2, tzinfo=timezone.utc)).year == 2026  # last year's December
    assert parse_date("yesterday", TODAY) is None


def test_adapter_marks_us_only_as_international(monkeypatch):
    from app.sources import jobright_github as J

    class R:
        status_code, text = 200, MD

        def raise_for_status(self):
            pass
    monkeypatch.setattr(J.httpx, "get", lambda *a, **k: R())
    jobs = J.JobrightList("jobright-ai/x", "fulltime", "Software Engineering").fetch(None, {"entry_level_only": False})
    by = {j.title: j for j in jobs}
    assert not by["Software Engineer, New Grad"].international
    assert not by["Data Intern"].international and "Remote" in by["Data Intern"].locations
    assert by["Analyst"].international
    assert all(j.source_key == "jobright:x" for j in jobs)
    kept = {j.title for j in J.JobrightList("jobright-ai/x", "fulltime", "Software Engineering").fetch(None, {})}
    assert "Software Engineer, New Grad" in kept and "Analyst" not in kept  # a title that says no is not stored
