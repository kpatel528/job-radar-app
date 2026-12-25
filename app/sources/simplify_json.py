"""Public GitHub listing repos that publish a structured listings.json (Simplify format)."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx

from .. import secrets
from ..geo import is_canada
from .base import RawJob, SourceAdapter, SourceError

ATS_HOSTS = ("myworkdayjobs.com", "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com",
             "icims.com", "taleo.net", "successfactors", "oraclecloud.com", "bamboohr.com", "jobvite.com", "careers.")


class SimplifyListings(SourceAdapter):
    kind = "github_json"
    parallel = True

    def __init__(self, repo: str, branch: str, employment_type: str):
        self.repo, self.branch, self.employment_type = repo, branch, employment_type
        self.key = f"github:{repo}"

    def fetch(self, since, settings):
        url = f"https://raw.githubusercontent.com/{self.repo}/{self.branch}/.github/scripts/listings.json"
        headers = {"User-Agent": "job-radar-personal"}
        tok = secrets.get("github_token")
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        try:
            r = httpx.get(url, headers=headers, timeout=60, follow_redirects=True)
            r.raise_for_status()
            data = r.json()
        except Exception as e:  # noqa: BLE001
            raise SourceError(f"{self.repo}: {e}") from e
        if not isinstance(data, list):
            raise SourceError(f"{self.repo}: unexpected format")
        out = []
        for x in data:
            if not x.get("active") or not x.get("is_visible", True):
                continue
            locs = x.get("locations") or []
            canada = any(is_canada(l) for l in locs)
            remote = any("remote" in (l or "").lower() for l in locs)
            sponsor = (x.get("sponsorship") or "")
            intl = (not canada) and sponsor == "Offers Sponsorship"
            if not (canada or remote or intl):
                continue
            ts = x.get("date_posted")
            posted = datetime.fromtimestamp(ts, tz=timezone.utc) if isinstance(ts, (int, float)) else None
            u = x.get("url")
            terms = x.get("terms") or []
            out.append(RawJob(
                source_key=self.key, source_job_id=str(x.get("id")), company=x.get("company_name") or "?",
                title=x.get("title") or "?", url=u, locations=locs, posted_at=posted,
                employment_type=self.employment_type, term=", ".join(terms) if terms else None,
                sponsorship=sponsor or None, international=intl,
                verified_source=bool(u and any(h in u for h in ATS_HOSTS)),
                description=f"Category: {x.get('category') or ''}. Degrees: {', '.join(x.get('degrees') or [])}.",
            ))
        return out
