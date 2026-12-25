"""Public job-board APIs published by ATS vendors for employer career pages (read-only, no auth):
Greenhouse  https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true
Lever       https://api.lever.co/v0/postings/{company}?mode=json
Ashby       https://api.ashbyhq.com/posting-api/job-board/{name}?includeCompensation=true
Configured per employer in Settings -> employer_boards."""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone

import httpx

from ..geo import is_canada, remote_scope
from .base import RawJob, SourceAdapter, SourceError


def _strip(h: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(h or ""))).strip()


class EmployerBoard(SourceAdapter):
    kind = "employer_board"

    def __init__(self, ats: str, token: str, company: str):
        self.ats, self.token, self.company = ats, token, company
        self.key = f"board:{ats}:{token}"

    def fetch(self, since, settings) -> list[RawJob]:
        try:
            if self.ats == "greenhouse":
                r = httpx.get(f"https://boards-api.greenhouse.io/v1/boards/{self.token}/jobs", params={"content": "true"}, timeout=30)
                r.raise_for_status()
                rows = [(str(j["id"]), j["title"], j.get("absolute_url"), [j.get("location", {}).get("name", "")],
                         j.get("first_published") or j.get("updated_at"), _strip(j.get("content"))) for j in r.json().get("jobs", [])]
            elif self.ats == "lever":
                r = httpx.get(f"https://api.lever.co/v0/postings/{self.token}", params={"mode": "json"}, timeout=30)
                r.raise_for_status()
                rows = [(j["id"], j["text"], j.get("hostedUrl"), j.get("categories", {}).get("allLocations") or [j.get("categories", {}).get("location", "")],
                         datetime.fromtimestamp(j["createdAt"] / 1000, timezone.utc).isoformat() if j.get("createdAt") else None,
                         _strip(j.get("descriptionPlain") or j.get("description")) + " " + " ".join(_strip(x.get("content")) for x in j.get("lists", [])))
                        for j in r.json()]
            elif self.ats == "ashby":
                r = httpx.get(f"https://api.ashbyhq.com/posting-api/job-board/{self.token}", params={"includeCompensation": "true"}, timeout=30)
                r.raise_for_status()
                rows = [(j["id"], j["title"], j.get("jobUrl"), [j.get("location", "")] + [x.get("location", "") for x in j.get("secondaryLocations", [])],
                         j.get("publishedAt"), j.get("descriptionPlain") or _strip(j.get("descriptionHtml")))
                        for j in r.json().get("jobs", []) if j.get("isListed", True)]
            else:
                raise SourceError(f"unknown ATS {self.ats}")
        except httpx.HTTPError as e:
            raise SourceError(f"{self.key}: {e}") from e
        out = []
        for jid, title, url, locs, posted, desc in rows:
            locs = [l for l in locs if l]
            scope = remote_scope(locs, desc[:3000])
            if not (any(is_canada(l) for l in locs) or scope in ("canada", "worldwide", "north_america")):
                continue
            try:
                p = datetime.fromisoformat(str(posted).replace("Z", "+00:00")) if posted else None
            except ValueError:
                p = None
            et = "internship" if re.search(r"intern|co-?op", title, re.I) else ("parttime" if re.search(r"part[- ]time", title, re.I) else "fulltime")
            out.append(RawJob(source_key=self.key, source_job_id=str(jid), company=self.company, title=title, url=url, locations=locs,
                              posted_at=p, description=desc[:20000], employment_type=et, verified_source=True))
        return out
