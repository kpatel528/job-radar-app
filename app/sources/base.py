from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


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


class SourceError(Exception):
    pass


class SourceAdapter:
    """Each adapter: fetch(since) -> list[RawJob]. Must only use legitimate, documented/public access."""
    key: str
    kind: str
    international_only = False

    def fetch(self, since: datetime | None, settings: dict) -> list[RawJob]:  # pragma: no cover
        raise NotImplementedError
