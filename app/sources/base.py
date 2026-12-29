from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class RawJob:
    source_key: str
    source_job_id: str
    company: str
    title: str
    url: str | None = None
    locations: list[str] = field(default_factory=list)
    posted_at: datetime | None = None
    description: str | None = None
    employment_type: str | None = None  # internship|fulltime|parttime|contract
    term: str | None = None
    sponsorship: str | None = None
    deadline: str | None = None
    salary_text: str | None = None
    verified_source: bool = False
    international: bool = False
    source_url: str | None = None  # where the source found it, when that differs from the apply link
    row_id: str | None = None  # a sheet row's id from before its link was known


class SourceError(Exception):
    pass


def clean_html(h: str | None) -> str:
    """Plain text that keeps its paragraphs and bullets, so a description stays readable."""
    t = re.sub(r"\s+", " ", html.unescape(h or ""))
    t = re.sub(r"<li\b[^<>]{0,500}>", "\n• ", t, flags=re.I)
    t = re.sub(r"<br\b[^<>]{0,50}>|</(?:p|div|h[1-6]|ul|ol|tr)>", "\n", t, flags=re.I)
    t = html.unescape(re.sub(r"<[^<>]{0,5000}>", " ", t)).replace("\xa0", " ")
    return re.sub(r"\s*\n\s*(?:\n\s*)*", "\n", re.sub(r"[ \t]+", " ", t)).strip()


def employment_type(title: str) -> str:
    """From the title. Whole words, so "Internal Auditor" and "International Sales" aren't internships."""
    if re.search(r"\bintern(ship)?s?\b|\bco-?op\b", title, re.I):
        return "internship"
    return "parttime" if re.search(r"\bpart[- ]time\b", title, re.I) else "fulltime"


def parse_time(v) -> datetime | None:
    """ISO text, or a unix time in seconds or milliseconds. No zone means UTC."""
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc)
        d = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


class SourceAdapter:
    """Each adapter: fetch(since) -> list[RawJob]. Must only use legitimate, documented/public access."""
    key: str
    kind: str
    international_only = False
    parallel = False  # True: fetch() needs only the settings and can run beside the others
    note = ""  # a few words for the Runs page

    def fetch(self, since: datetime | None, settings: dict) -> list[RawJob]:  # pragma: no cover
        raise NotImplementedError

    def stored(self, s) -> None:
        """Called once what fetch() returned is saved, with the open session, for a source that keeps notes of its own."""
