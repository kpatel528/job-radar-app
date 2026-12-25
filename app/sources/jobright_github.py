"""Jobright's public GitHub job lists: the same listings as newgrad-jobs.com / intern-list.com, published as a
markdown table in each repo's README (github.com/jobright-ai, updated several times a day).

newgrad-jobs.com itself only shows them inside locked Airtable embeds (no CSV export, no public view), so this
reads the lists Jobright publishes openly instead. Table columns: Company | Job Title | Location | Work Model |
Date Posted ("Dec 19": day only, no year). A "↳" company means "same company as the row above".
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import httpx

from .. import scoring, secrets
from ..geo import is_canada
from .base import RawJob, SourceAdapter, SourceError

# (repo, employment type, label). k=swe and k=da on newgrad-jobs.com, plus the matching internship lists.
LISTS = [
    ("jobright-ai/2026-Software-Engineer-New-Grad", "fulltime", "Software Engineering"),
    ("jobright-ai/2026-Data-Analysis-New-Grad", "fulltime", "Data Analyst"),
    ("jobright-ai/2026-Software-Engineer-Internship", "internship", "Software Engineering"),
    ("jobright-ai/2026-Data-Analysis-Internship", "internship", "Data Analyst"),
    ("jobright-ai/2026-Engineering-New-Grad", "fulltime", "Engineering"),
    ("jobright-ai/2026-Engineer-Internship", "internship", "Engineering"),
    ("jobright-ai/2026-Business-Analyst-New-Grad", "fulltime", "Business Analyst"),
    ("jobright-ai/2026-Business-Analyst-Internship", "internship", "Business Analyst"),
    ("jobright-ai/2026-Consultant-New-Grad", "fulltime", "Consulting"),
    ("jobright-ai/2026-Consultant-Internship", "internship", "Consulting"),
    ("jobright-ai/2026-Product-Management-New-Grad", "fulltime", "Product Management"),
    ("jobright-ai/2026-Product-Management-Internship", "internship", "Product Management"),
]
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def _cell_text(cell: str) -> tuple[str, str | None]:
    """'**[Name](url)**' -> ('Name', url); plain text -> (text, None)."""
    cell = cell.strip().strip("*").strip()
    m = LINK.search(cell)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return cell, None


def parse_date(text: str, today: datetime) -> datetime | None:
    """'Dec 19' -> 2026-12-19 00:00 UTC (date only). A date later than tomorrow belongs to last year."""
    m = re.match(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})$", text.strip())
    if not m or m.group(1).lower() not in MONTHS:
        return None
    try:
        d = datetime(today.year, MONTHS[m.group(1).lower()], int(m.group(2)), tzinfo=timezone.utc)
    except ValueError:
        return None
    if d > today + timedelta(days=1):
        d = d.replace(year=d.year - 1)
    return d


def parse_readme(md: str, today: datetime) -> list[dict]:
    rows, company, company_url = [], None, None
    for line in md.splitlines():
        if not line.startswith("|") or line.startswith("| Company") or set(line) <= set("|- "):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5:
            continue
        if cells[0] in ("↳", "&#8627;"):
            name = company
        else:
            name, company_url = _cell_text(cells[0])
            company = name
        title, url = _cell_text(cells[1])
        if not name or not title or not url:
            continue
        m = re.search(r"/jobs/info/([0-9a-f]+)", url)
        rows.append({"company": name, "company_url": company_url, "title": title, "url": url,
                     "id": m.group(1) if m else url, "location": cells[2], "work_model": cells[3],
                     "posted": parse_date(cells[4], today)})
    return rows


class JobrightList(SourceAdapter):
    kind = "github_md"
    parallel = True

    def __init__(self, repo: str, employment_type: str, label: str):
        self.repo, self.employment_type, self.label = repo, employment_type, label
        self.key = f"jobright:{repo.split('/')[-1]}"

    def fetch(self, since, settings):
        headers = {"User-Agent": "job-radar-personal", "Accept": "application/vnd.github.raw"}
        tok = secrets.get("github_token")
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        try:
            r = httpx.get(f"https://api.github.com/repos/{self.repo}/contents/README.md", headers=headers,
                          timeout=60, follow_redirects=True)
            r.raise_for_status()
            rows = parse_readme(r.text, datetime.now(timezone.utc))
        except Exception as e:  # noqa: BLE001
            raise SourceError(f"{self.repo}: {e}") from e
        if not rows and "| Company" not in r.text:
            raise SourceError(f"{self.repo}: table not found (the README format may have changed)")
        out = []
        for x in rows:
            # These lists give a title and no description, so one whose title says no can never pass: don't store it.
            if settings.get("entry_level_only", True) and not scoring.job_level({"title": x["title"], "employment_type": self.employment_type}, None)[0]:
                continue
            loc = x["location"]
            remote = x["work_model"].lower() == "remote"
            canada = is_canada(loc)
            locs = [loc] + (["Remote"] if remote else [])
            out.append(RawJob(
                source_key=self.key, source_job_id=x["id"], company=x["company"], title=x["title"], url=x["url"],
                locations=locs, posted_at=x["posted"], employment_type=self.employment_type,
                international=not (canada or remote),  # US-only roles go to the International tab
                verified_source=False,  # links go to jobright.ai, which links on to the employer
                # No level words here on purpose: Jobright's "new grad" lists mean 0-2 years of experience, so a
                # full-time role only passes the level gate when its own title says new grad / recent grad.
                description=f"Category: {self.label}. Work model: {x['work_model']}.",
            ))
        return out
