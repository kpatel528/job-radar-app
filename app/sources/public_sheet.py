"""Read-only public Google Sheets (other people's job trackers). Their personal columns are ignored. Never written to.

Unlike the other sources these are copied whole, not only the last 24 hours: every row Job Radar doesn't have yet,
except rows whose deadline has passed. The usual level and fit rules still decide what is shown."""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone

import httpx

from ..config import TZ
from ..normalize import norm_url
from .base import RawJob, SourceAdapter, SourceError

# One entry per known sheet layout: the exact header expected, and which column holds what. Columns not named here
# (status, date applied, notes, fit) are another person's own data and are never read.
LAYOUTS = {
    "tracker": {"tab": "Tracker",
                "header": ["Date Found", "Company", "Role", "Track", "Location", "Type", "Posted", "Deadline", "Link", "Status",
                           "Date Applied", "Notes", "Job ID", "Source"],
                "cols": {"company": "Company", "title": "Role", "url": "Link", "location": "Location", "type": "Type", "posted": "Posted",
                         "deadline": "Deadline", "id": "Job ID", "source": "Source"}},
    "gta": {"tab": "Jobs",
            "header": ["I am", "Company", "Role", "Apply link", "Deadline", "Fit", "Why it fits / flags", "Location / mode", "Term", "Posted",
                       "Found", "Legit check", "Source", "Apply URL"],
            "cols": {"company": "Company", "title": "Role", "url": "Apply URL", "location": "Location / mode", "type": "Term", "posted": "Posted",
                     "deadline": "Deadline", "term": "Term", "source": "Source"}},
}


# These sheets put the employer's job number after the title: "Data Intern (R-0000195589)", "Intern (Req 1591)".
_NUMBER = re.compile(r"\s*\((?:(?:req|job id)\.?\s*#?\s*)?(?:JR|R)?[-_ ]?\d{4,}\)\s*$", re.I)


def _date(s: str):
    try:
        return datetime.strptime(s.strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class PublicSheet(SourceAdapter):
    kind = "public_sheet"

    def __init__(self, sheet_id: str, layout: str = "tracker"):
        self.sheet_id, self.layout = sheet_id, LAYOUTS[layout]
        self.key = f"sheet:{sheet_id}"

    def fetch(self, since, settings):
        url = f"https://docs.google.com/spreadsheets/d/{self.sheet_id}/gviz/tq"
        try:
            r = httpx.get(url, params={"tqx": "out:csv", "sheet": self.layout["tab"], "headers": "1"}, timeout=60, follow_redirects=True)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise SourceError(f"sheet fetch failed: {e}") from e
        return self.parse(r.text)

    def parse(self, text: str, today: str | None = None) -> list[RawJob]:
        rows, want, cols = list(csv.reader(io.StringIO(text))), self.layout["header"], self.layout["cols"]
        if not rows:
            raise SourceError("sheet empty")
        header = [h.strip() for h in rows[0]]
        if header[: len(want)] != want:
            raise SourceError(f"sheet header changed: {header[:14]} — refusing to import")
        idx = {h: i for i, h in enumerate(header)}
        today = today or f"{datetime.now(TZ):%Y-%m-%d}"
        out = []
        for row in rows[1:]:
            def g(k, row=row):
                i = idx.get(cols.get(k, ""), 10**6)
                return row[i].strip() if i < len(row) else ""
            company, title, link = g("company"), g("title"), g("url")
            if not company or not title:
                continue
            link = link if re.match(r"https?://", link) else ""
            closes = re.search(r"\d{4}-\d{2}-\d{2}", g("deadline"))
            if closes and closes[0] < today:
                continue  # already closed
            about = f"{g('type')} {title}"
            intern = re.search(r"intern|co-?op|summer|student", about, re.I) or (
                re.search(r"\bmonth|\bmo\b", about, re.I) and not re.search(r"contract", about, re.I))
            out.append(RawJob(
                source_key=self.key, source_job_id=(g("id") or norm_url(link) or f"{company}|{title}|{g('location')}")[:400],
                company=company, title=_NUMBER.sub("", title) or title, url=link or None,
                locations=[g("location")] if g("location") else [], posted_at=_date(g("posted")),
                employment_type="internship" if intern else "fulltime", deadline=closes[0] if closes else None, term=g("term") or None,
                verified_source=bool(re.search(r"workday|greenhouse|company site", g("source"), re.I)),
            ))
        return out
