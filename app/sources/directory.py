"""The employer directory: the public job-board APIs that hiring systems publish for their customers' career pages
(read-only, no key), for every employer in directory.json, not only the ones named in Settings.

  Greenhouse       https://boards-api.greenhouse.io/v1/boards/{token}/jobs
  Lever            https://api.lever.co/v0/postings/{token}?mode=json
  Ashby            https://api.ashbyhq.com/posting-api/job-board/{token}
  SmartRecruiters  https://api.smartrecruiters.com/v1/companies/{token}/postings
  Workable         https://apply.workable.com/api/v1/widget/accounts/{token}
  Recruitee        https://{token}.recruitee.com/api/offers/   (needs each company's own token from 10 Feb 2027)

directory.json is made by scripts/update_directory.py. The list also grows by itself: any employer whose link another source
brought in during the last 30 days is checked too. Workday and SuccessFactors career sites are
read in careers.py. Oracle, iCIMS and others publish no open jobs API; the GitHub lists, TheirStack and Adzuna cover part of them."""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, unquote

import httpx

from ..geo import is_canada, remote_scope
from .base import RawJob, SourceAdapter, SourceError, clean_html, employment_type, parse_time

FILE = Path(__file__).with_name("directory.json")
API = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{}/postings?country=ca&limit=100",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{}",
    "recruitee": "https://{}.recruitee.com/api/offers/",
}
AT_ONCE = {"greenhouse": 6, "lever": 8, "ashby": 10, "smartrecruiters": 8, "workable": 6, "recruitee": 4}  # requests open per system
PACE = {"greenhouse": 0.13, "workable": 1.1}  # seconds between requests, for the systems that turn away faster callers
LINKS = {
    "greenhouse": r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)", "lever": r"//jobs\.lever\.co/([\w.-]+)",
    "ashby": r"//jobs\.ashbyhq\.com/([^/?#]+)", "smartrecruiters": r"//jobs\.smartrecruiters\.com/([\w.-]+)",
    "workable": r"//apply\.workable\.com/(?!j/|api/)([\w-]+)", "recruitee": r"//([\w-]+)\.recruitee\.com",
}
SECONDS = 100         # stop starting new boards after this long, so a search fits in one serverless call
CACHE_SECONDS = 1200  # several accounts searching in the same hour share one pass
OK_SCOPES = ("canada", "worldwide", "north_america")


def board_in(url: str | None) -> tuple[str, str] | None:
    """The hiring system and employer a job link belongs to: https://jobs.lever.co/kepler/… -> ("lever", "kepler")."""
    for ats, rx in LINKS.items():
        m = re.search(rx, url or "", re.I)
        if m and m.group(1).lower() not in ("embed", "www", "api", "jobs"):
            return ats, unquote(m.group(1))
    return None


def load() -> list[tuple[str, str, str, bool]]:
    """[(system, token, company, had Canadian jobs when the file was made)]"""
    try:
        return [(ats, tok, name, bool(ca)) for ats, tok, name, ca in json.loads(FILE.read_text())["boards"] if ats in API]
    except (OSError, ValueError, KeyError):
        return []


def _place(*parts) -> str:
    return ", ".join(p for p in parts if p)


def parse(ats: str, data) -> list[dict]:
    """The same few fields from each system: id, title, url, locations, posted, description ("" when the list leaves it out)."""
    if ats == "greenhouse":
        return [{"id": j["id"], "title": j["title"], "url": j.get("absolute_url"), "locs": [(j.get("location") or {}).get("name", "")],
                 "posted": j.get("first_published") or j.get("updated_at"), "desc": clean_html(j.get("content"))} for j in data.get("jobs", [])]
    if ats == "lever":
        return [{"id": j["id"], "title": j["text"], "url": j.get("hostedUrl"),
                 "locs": (j.get("categories") or {}).get("allLocations") or [(j.get("categories") or {}).get("location") or ""],
                 "posted": j.get("createdAt"), "remote": j.get("workplaceType") == "remote",
                 "raw": lambda j=j: (j.get("descriptionPlain") or "") + " " + " ".join(clean_html(x.get("content")) for x in j.get("lists") or [])}
                for j in data]
    if ats == "ashby":
        return [{"id": j["id"], "title": j["title"], "url": j.get("jobUrl"),
                 "locs": [j.get("location") or ""] + [x.get("location") or "" for x in j.get("secondaryLocations") or []],
                 "posted": j.get("publishedAt"), "remote": bool(j.get("isRemote")), "raw": lambda j=j: j.get("descriptionPlain") or clean_html(j.get("descriptionHtml"))}
                for j in data.get("jobs", []) if j.get("isListed", True)]
    if ats == "smartrecruiters":
        return [{"id": j["id"], "title": j["name"], "url": f"https://jobs.smartrecruiters.com/{j['company']['identifier']}/{j['id']}",
                 "locs": [(j.get("location") or {}).get("fullLocation") or _place((j.get("location") or {}).get("city"), "Canada")],
                 "posted": j.get("releasedDate"), "remote": bool((j.get("location") or {}).get("remote")), "company": j["company"].get("name")}
                for j in data.get("content", [])]
    if ats == "workable":
        return [{"id": j["shortcode"], "title": j["title"], "url": j.get("url"), "remote": bool(j.get("telecommuting")),
                 "locs": [_place(x.get("city"), x.get("region"), x.get("country")) for x in j.get("locations") or []] or [_place(j.get("city"), j.get("state"), j.get("country"))],
                 "posted": j.get("published_on") or j.get("created_at")} for j in data.get("jobs", [])]
    if ats == "recruitee":
        return [{"id": j["id"], "title": j["title"], "url": j.get("careers_url"), "locs": [_place(j.get("city"), j.get("state_name"), j.get("country"))],
                 "posted": (j.get("published_at") or "").replace(" UTC", "+00:00"), "remote": bool(j.get("remote")),
                 "raw": lambda j=j: clean_html((j.get("description") or "") + " " + (j.get("requirements") or ""))} for j in data.get("offers", [])]
    raise SourceError(f"unknown hiring system {ats}")


def in_reach(locs: list[str], remote: bool, text: str = "") -> bool:
    if any(is_canada(x) for x in locs):
        return True
    named = [*locs, "Remote"] if remote and not any("remote" in x.lower() for x in locs) else locs
    return remote_scope(named, text[:3000]) in OK_SCOPES


class _Pass:
    """One trip through the directory."""

    def __init__(self, entry_only: bool, max_age: timedelta):
        self.entry_only, self.since = entry_only, datetime.now(timezone.utc) - max_age - timedelta(days=1)  # a day spare for dates with no time
        self.jobs: list[RawJob] = []
        self.answered = self.failed = self.gone = self.skipped = 0
        self.next_at: dict[str, float] = {}
        self.refused: dict[str, int] = {}

    async def _get(self, c: httpx.AsyncClient, url: str, ats: str = ""):
        for attempt in (0, 1, 2):
            if ats in PACE:
                at = max(time.monotonic(), self.next_at.get(ats, 0))
                self.next_at[ats] = at + PACE[ats]
                await asyncio.sleep(at - time.monotonic())
            r = await c.get(url)
            if r.status_code != 429 or attempt == 2:
                break
            wait = r.headers.get("retry-after", "")
            await asyncio.sleep(min(10, int(wait)) if wait.isdigit() else 2 + 3 * attempt)  # they asked us to slow down
        r.raise_for_status()
        return r.json()

    async def _board(self, c, gate, stop_at, ats, token, name):
        async with gate[ats]:
            if time.monotonic() > stop_at or self.refused.get(ats, 0) >= 3:  # out of time, or this system keeps saying "too many requests"
                self.skipped += 1
                return
            try:
                rows = parse(ats, await self._get(c, API[ats].format(quote(token, safe="")), ats))
                self.answered += 1
                for j in rows:
                    await self._job(c, ats, token, name, j)
            except httpx.HTTPStatusError as e:
                if e.response.status_code in (401, 403, 404, 410):
                    self.gone += 1  # the employer closed its board or moved
                elif e.response.status_code == 429:
                    self.refused[ats] = self.refused.get(ats, 0) + 1
                    self.skipped += 1
                else:
                    self.failed += 1
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                self.failed += 1

    async def _job(self, c, ats, token, name, j):
        from .. import scoring  # here, not at the top: scoring is only needed when a search runs
        posted = parse_time(j["posted"])
        locs = [x for x in j["locs"] if x]
        if posted is None or posted < self.since:
            return
        title, remote = (j["title"] or "").strip(), j.get("remote", False)
        kind = employment_type(title)
        if self.entry_only and not scoring.maybe_entry(title):
            return
        if not (in_reach(locs, remote) or remote or any("remote" in x.lower() for x in locs)):
            return
        desc = j["raw"]() if "raw" in j else j.get("desc", "")
        if not desc:
            try:
                desc = await self._details(c, ats, token, j["id"])
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                desc = ""
        if not in_reach(locs, remote, desc):
            return
        if self.entry_only and not scoring.job_level({"title": title, "description": desc, "employment_type": kind}, scoring.years_required(desc))[0]:
            return
        if remote and not any("remote" in x.lower() for x in locs):
            locs = [*locs, "Remote"]
        self.jobs.append(RawJob(source_key="directory", source_job_id=f"{ats}:{token}:{j['id']}", company=j.get("company") or name, title=title,
                                url=j["url"], locations=locs, posted_at=posted, description=desc[:20000], employment_type=kind, verified_source=True))

    async def _details(self, c, ats, token, jid) -> str:
        t = quote(token, safe="")
        if ats == "greenhouse":
            return clean_html((await self._get(c, f"https://boards-api.greenhouse.io/v1/boards/{t}/jobs/{int(jid)}", ats)).get("content"))
        if ats == "smartrecruiters":
            d = await self._get(c, f"https://api.smartrecruiters.com/v1/companies/{t}/postings/{quote(str(jid), safe='')}", ats)
            parts = (d.get("jobAd") or {}).get("sections") or {}
            return clean_html(" ".join((parts.get(k) or {}).get("text") or "" for k in ("jobDescription", "qualifications", "additionalInformation")))
        if ats == "workable":
            d = await self._get(c, API[ats].format(t) + "?details=true", ats)
            return next((clean_html(x.get("description")) for x in d.get("jobs", []) if x.get("shortcode") == jid), "")
        return ""

    async def run(self, boards):
        gate = {a: asyncio.Semaphore(n) for a, n in AT_ONCE.items()}
        stop_at = time.monotonic() + SECONDS
        async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "job-radar"}, limits=httpx.Limits(max_connections=60)) as c:
            await asyncio.gather(*[self._board(c, gate, stop_at, *b[:3]) for b in boards])


def learned() -> list[tuple[str, str, str, bool]]:
    """Employers whose job links other sources brought in lately and that directory.json doesn't have."""
    from sqlalchemy import select

    from ..db import session_scope
    from ..models import Company, Job
    with session_scope() as s:
        rows = s.execute(select(Job.apply_url, Company.name).join(Company, Job.company_id == Company.id)
                         .where(Job.last_seen_at >= datetime.now(timezone.utc) - timedelta(days=30), Job.apply_url.is_not(None))
                         .order_by(Job.last_seen_at.desc()).limit(5000)).all()
    have = {(a, t.lower()) for a, t, _, _ in load()}
    out = {}
    for url, name in rows:
        b = board_in(url)
        if b and (b[0], b[1].lower()) not in have:
            out.setdefault((b[0], b[1].lower()), (b[0], b[1], name, True))
    return list(out.values())[:300]


_lock = threading.Lock()
_cache: dict = {}


class Directory(SourceAdapter):
    kind = "directory"
    key = "directory"
    parallel = True

    def fetch(self, since, settings):
        entry_only = settings.get("entry_level_only", True)
        max_age = timedelta(hours=int((settings.get("freshness") or {}).get("max_age_hours") or 24))
        extra = learned()
        with _lock:
            k = (entry_only, max_age, tuple(sorted(b[:2] for b in extra)))
            hit = _cache.get(k)
            if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
                self.note = hit[2]
                return list(hit[1])
            boards = load()
            likely, rest = [b for b in boards if b[3]], [b for b in boards if not b[3]]
            turn = (int(time.time() // 3600) * 397) % len(rest) if rest else 0  # if time runs out, a different part is left for next time
            p = _Pass(entry_only, max_age)
            asyncio.run(p.run([*extra, *likely, *rest[turn:], *rest[:turn]]))
            if p.failed > max(20, p.answered):
                raise SourceError(f"most employer boards didn't answer ({p.failed} failed, {p.answered} answered)")
            self.note = f"{p.answered:,} employers checked" + (f", {p.failed} didn't answer" if p.failed else "") + (f", {p.skipped} left for next time" if p.skipped else "")
            _cache.clear()
            _cache[k] = (time.monotonic(), p.jobs, self.note)
            return list(p.jobs)
