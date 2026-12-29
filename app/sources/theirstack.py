"""TheirStack job search API (POST /v1/jobs/search, Bearer auth). 1 credit per job returned.

Two searches with the same keywords and dates: jobs posted on LinkedIn, and jobs from every other site. They never
overlap (url_domain_or / url_domain_not), and jobs already stored are excluded, so no job is paid for twice.
LinkedIn itself is never contacted: its terms don't allow automated access."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from .. import prefs, secrets
from .base import RawJob, SourceAdapter, SourceError

URL = "https://api.theirstack.com/v1/jobs/search"
# Only internship / co-op / new-grad titles are requested (the scoring gate re-checks every job anyway).
# job_title_or matches titles containing ALL words of any entry, case-insensitive. No commas allowed in a value.
TITLES = ["intern", "internship", "co-op", "coop", "student", "new grad", "new graduate", "recent graduate", "graduate program",
          "research assistant", "research intern"]
TITLES_NOT = ["senior", "sr", "staff", "principal", "lead", "manager", "director", "head", "architect", "vp", "chief",
              "president", "ii", "iii", "iv", "junior", "jr", "associate", "level 1", "entry level", "early career"]


LINKEDIN = "linkedin.com"


class TheirStack(SourceAdapter):
    """Every site except LinkedIn."""
    kind = "theirstack"
    key = "theirstack:CA"
    limit_key, limit_default = "max_jobs_per_run", 12
    site = {"url_domain_not": [LINKEDIN]}

    def fetch(self, since, settings):
        key = secrets.get("theirstack_api_key")
        if not key:
            raise SourceError("theirstack_api_key not set (run scripts/set_secret.py theirstack_api_key)")
        cfg = settings.get("theirstack", {})
        if not cfg.get("enabled", True):
            return []
        limit = min(int(cfg.get(self.limit_key, self.limit_default)), settings.get("_max_credits", 1000))
        if limit <= 0:
            return []
        hours = int(settings.get("freshness", {}).get("max_age_hours") or 24)
        # posted_at_gte takes a date (UTC); the exact 24h cut is applied again after fetching.
        floor = datetime.now(timezone.utc) - timedelta(hours=hours)
        since = max(since or floor, floor)
        wants = prefs.wants(settings)
        body = {
            "job_title_or": wants.get("theirstack_titles") or cfg.get("titles") or TITLES,
            "job_title_not": TITLES_NOT + [w for w in wants.get("exclude", []) if "," not in w][:20],
            "posted_at_gte": since.date().isoformat(),
            "limit": limit,
            "page": 0,
            **self.site,
        }
        known = [int(i) for i in settings.get("_known_ids", []) if str(i).isdigit()]
        if known:
            body["job_id_not"] = known
        countries = wants.get("countries") or ["CA"]
        if countries != ["ANY"]:
            body["job_country_code_or"] = countries
        if wants.get("keywords"):
            body["job_description_contains_or"] = [k for k in wants["keywords"] if "," not in k][:20]
        if wants.get("title_terms"):  # regex, case-insensitive; AND-ed with the intern / new-grad titles above
            body["job_title_pattern_or"] = [prefs.title_rx(x) for x in wants["title_terms"]]
        if wants.get("remote_only"):
            body["workplace_types_or"] = ["remote"]
        try:
            r = httpx.post(URL, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=60)
            r.raise_for_status()
            data = r.json().get("data", [])
        except Exception as e:  # noqa: BLE001
            raise SourceError(f"theirstack: {e}") from e
        out = []
        for x in data:
            posted = None
            if x.get("date_posted"):
                try:
                    posted = datetime.fromisoformat(str(x["date_posted"])).replace(tzinfo=timezone.utc)
                except ValueError:
                    pass
            locs = [x.get("location") or x.get("short_location") or ""]
            if x.get("remote"):
                locs.append("Remote")
            statuses = x.get("employment_statuses") or []
            et = "internship" if "internship" in statuses else ("parttime" if "part_time" in statuses else
                                                                ("contract" if "contract" in statuses else "fulltime"))
            out.append(RawJob(
                source_key=self.key, source_job_id=str(x.get("id")), company=x.get("company") or "?",
                title=x.get("job_title") or "?", url=x.get("final_url") or x.get("url"),
                locations=[l for l in locs if l], posted_at=posted, description=x.get("description"),
                employment_type=et, salary_text=x.get("salary_string"),
                verified_source=bool(x.get("final_url")),
                source_url=x.get("source_url") or x.get("url"),
            ))
        return out


class TheirStackLinkedIn(TheirStack):
    """Jobs posted on LinkedIn."""
    key = "theirstack:linkedin"
    limit_key, limit_default = "linkedin_max_per_run", 20
    site = {"url_domain_or": [LINKEDIN]}
