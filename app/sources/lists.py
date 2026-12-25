"""Job lists that other people publish openly on GitHub, read as they publish them: a markdown table in the README, or a JSON
file beside it. Each job keeps a link to the list it came from.

  coawp-com/Canadian-Internships-2027            listings.json, CC BY 4.0 (credit: coawp.com)
  krishi-shah/Toronto-AI-ML-internship-radar     feed.json, MIT
  negarprh, Bobwillrule, zapplyjobs, speedyapply README tables (zapplyjobs asks to be credited as Zapply)"""
from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime, timedelta, timezone

import httpx

from .. import scoring, secrets
from ..geo import is_canada
from .base import RawJob, SourceAdapter, SourceError, employment_type, parse_time
from .jobright_github import parse_date

# (repo, file, type when the whole list is one type)
TABLES = [
    ("negarprh/Canadian-Tech-Internships-2027", "README.md", "internship"),
    ("Bobwillrule/Canadian-Internship-List", "README.md", "internship"),
    ("zapplyjobs/Canada-Internships-2027", "README.md", "internship"),
    ("zapplyjobs/Canada-Jobs-2027", "README.md", None),
    ("speedyapply/2027-AI-College-Jobs", "INTERN_INTL.md", "internship"),
    ("speedyapply/2027-AI-College-Jobs", "NEW_GRAD_INTL.md", None),
]
COLUMNS = {"company": ("company",), "title": ("role", "position", "job title", "title"), "location": ("location",),
           "link": ("apply", "posting", "link"), "posted": ("date posted", "posted", "age", "date")}
_AGE = re.compile(r"(?:first seen\s+)?(\d+)\s*(m|min|mins|minutes?|h|hrs?|hours?|d|days?|w|weeks?|mo|months?)\b", re.I)


def get(repo: str, path: str) -> httpx.Response:
    headers = {"User-Agent": "job-radar"}
    tok = secrets.get("github_token")
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    try:
        r = httpx.get(f"https://raw.githubusercontent.com/{repo}/HEAD/{path}", headers=headers, timeout=40, follow_redirects=True)
        r.raise_for_status()
        return r
    except httpx.HTTPError as e:
        raise SourceError(f"{repo}: {e}") from e


def text_of(cell: str) -> str:
    cell = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", cell)
    cell = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cell)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^<>]{0,2000}>", " ", cell)).replace("**", "").replace("\\|", "|")).strip()


def link_of(cell: str) -> str | None:
    m = re.search(r'href="(https?://[^"\s]+)"', cell) or re.search(r"\]\((https?://[^)\s]+)\)\s*$", cell.strip()) or re.search(r"\]\((https?://[^)\s]+)\)", cell)
    return re.sub(r"[?&]utm_[a-z]+=[^&]*", "", html.unescape(m.group(1))) if m else None


def when(text: str, now: datetime) -> datetime | None:
    """"Dec 24, 2026", "Dec 24", "2026-12-24", "17h", "First seen 17h", "2 days ago", "today"."""
    t = text.strip()
    m = _AGE.match(t)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        if unit.startswith("mo"):
            return now - timedelta(days=30 * n)
        return now - timedelta(**{{"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}[unit[0]]: n})
    if t.lower() in ("today", "just now", "new"):
        return now
    if t.lower() == "yesterday":
        return now - timedelta(days=1)
    m = re.match(r"([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})$", t)
    if m:
        try:
            return datetime.strptime(" ".join(m.groups()), "%b %d %Y").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return parse_time(t) if re.match(r"\d{4}-\d\d-\d\d", t) else parse_date(t, now)


def parse_table(md: str, now: datetime) -> list[dict]:
    """Rows of every table that has a company, a role and a link column, in whatever order."""
    rows, cols, company = [], None, ""
    for line in md.splitlines():
        if not line.startswith("|"):
            cols = None
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip()[1:].removesuffix("|"))]
        if cols is None:
            heads = [text_of(c).lower() for c in cells]
            cols = {k: next((heads.index(n) for n in names if n in heads), None) for k, names in COLUMNS.items()}
            continue
        if set(line) <= set("|-: ") or any(cols[k] is None or cols[k] >= len(cells) for k in ("company", "title", "link", "posted")):
            continue
        name = text_of(cells[cols["company"]])
        company = company if name in ("↳", "") else name
        title, url = text_of(cells[cols["title"]]), link_of(cells[cols["link"]]) or link_of(cells[cols["title"]])
        if company and title and url:
            rows.append({"company": company, "title": title, "url": url, "posted": when(text_of(cells[cols["posted"]]), now),
                         "location": text_of(cells[cols["location"]]) if cols["location"] is not None and cols["location"] < len(cells) else ""})
    return rows


class TableList(SourceAdapter):
    kind = "github_md"
    parallel = True

    def __init__(self, repo: str, path: str = "README.md", kind_of_job: str | None = None):
        self.repo, self.path, self.job_type = repo, path, kind_of_job
        self.key = f"list:{repo}" + ("" if path == "README.md" else f":{path.removesuffix('.md').lower()}")

    def fetch(self, since, settings):
        rows = parse_table(get(self.repo, self.path).text, datetime.now(timezone.utc))
        if not rows:
            raise SourceError(f"{self.repo}: no table of jobs found (the format may have changed)")
        out = []
        for x in rows:
            # No descriptions here, so a title that says no can never pass later: don't store it.
            if settings.get("entry_level_only", True) and not scoring.job_level({"title": x["title"], "employment_type": kind_from(x["title"], self.job_type)}, None)[0]:
                continue
            canada = "canad" in self.repo.lower() or is_canada(x["location"])
            if not canada and "remote" not in x["location"].lower():
                continue
            out.append(RawJob(source_key=self.key, source_job_id=hashlib.sha256(x["url"].encode()).hexdigest()[:24], company=x["company"], title=x["title"],
                              url=x["url"], locations=[x["location"] if is_canada(x["location"]) or not canada else _place(x["location"])], posted_at=x["posted"],
                              employment_type=kind_from(x["title"], self.job_type), source_url=f"https://github.com/{self.repo}"))
        return out


def kind_from(title: str, listed: str | None) -> str:
    """These lists let a few other roles in, so a title that says junior, senior or level II is not taken for an internship."""
    return listed if listed and scoring.maybe_entry(title) else employment_type(title)


def _place(loc: str) -> str:
    return f"{loc}, Canada" if loc else "Canada"


class Coawp(SourceAdapter):
    kind = "github_json"
    parallel = True
    repo = "coawp-com/Canadian-Internships-2027"
    key = f"list:{repo}"

    def fetch(self, since, settings):
        try:
            data = get(self.repo, "listings.json").json()
            return [RawJob(source_key=self.key, source_job_id=str(x["id"]), company=x["company"], title=x["title"], url=x.get("apply_url"),
                           locations=[p if is_canada(p) else _place(p) for p in x.get("locations") or ["Canada"]] + (["Remote"] if x.get("work_mode") == "remote" else []),
                           posted_at=parse_time(x.get("posted")), employment_type=kind_from(x["title"], "internship"), term=", ".join(x.get("terms") or []) or None,
                           source_url="https://coawp.com") for x in data if x.get("apply_url")]
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise SourceError(f"{self.repo}: unexpected format ({type(e).__name__})") from e


class TorontoRadar(SourceAdapter):
    kind = "github_json"
    parallel = True
    repo = "krishi-shah/Toronto-AI-ML-internship-radar"
    key = f"list:{repo}"

    def fetch(self, since, settings):
        try:
            return [RawJob(source_key=self.key, source_job_id=str(x["id"]), company=x["company"], title=x["title"], url=x["url"],
                           locations=[x.get("location") or "Canada"], posted_at=parse_time(x.get("date")) if x.get("date_known", True) else None,
                           employment_type=kind_from(x["title"], "internship"), term=x.get("term") or None, source_url=f"https://github.com/{self.repo}")
                    for x in get(self.repo, "feed.json").json()["jobs"]]
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise SourceError(f"{self.repo}: unexpected format ({type(e).__name__})") from e
