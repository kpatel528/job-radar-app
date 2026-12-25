"""Job boards that offer their listings to programs, each used the way its own documentation asks: the link goes to the
board's page and the board is named as the source.

  Job Bank (Government of Canada)  search feed   https://www.jobbank.gc.ca  (robots.txt: 5 seconds between requests)
  Himalayas                        jobs API      https://himalayas.app/api
  Jobicy                           jobs API      https://jobi.cy/apidocs
  Remote OK                        jobs API      https://remoteok.com/api
  Adzuna                           search API    https://developer.adzuna.com  (free key, Settings -> API keys)"""
from __future__ import annotations

import html
import re
import time

import httpx

from .. import secrets
from ..geo import is_canada
from .base import RawJob, SourceAdapter, SourceError, clean_html, employment_type, parse_time

UA = {"User-Agent": "job-radar"}


def _json(name: str, url: str, params: dict | None = None):
    try:
        r = httpx.get(url, params=params, headers=UA, timeout=30, follow_redirects=True)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPStatusError as e:
        raise SourceError(f"{name} answered {e.response.status_code}") from None  # never the address: it can carry a key
    except (httpx.HTTPError, ValueError) as e:
        raise SourceError(f"{name}: {type(e).__name__}") from None


class _Board(SourceAdapter):
    kind = "open_board"
    parallel = True
    name = ""

    def fetch(self, since, settings):
        try:
            return self.read()
        except (KeyError, TypeError, AttributeError, IndexError) as e:
            raise SourceError(f"{self.name}: unexpected format ({type(e).__name__})") from None


def _reach(places: str) -> list[str] | None:
    """Locations for a remote job someone in Canada could take, or None."""
    p = places.strip()
    if not p or re.search(r"worldwide|anywhere|global", p, re.I):
        return ["Remote, worldwide"]
    if is_canada(p):
        return [f"Remote, Canada ({p})" if p.lower() != "canada" else "Remote, Canada"]
    return ["Remote, North America"] if re.search(r"north america|americas", p, re.I) else None


class JobBank(_Board):
    key, name = "jobbank", "Job Bank"
    SEARCHES = ("software intern", "student", "software developer", "data analyst", "programmer")
    ENTRY = re.compile(r"<entry>(.*?)</entry>", re.S)

    def read(self):
        out, seen = [], set()
        for i, q in enumerate(self.SEARCHES):
            if i:
                time.sleep(5)
            try:
                r = httpx.get("https://www.jobbank.gc.ca/jobsearch/feed/jobSearchRSSfeed", params={"searchstring": q}, headers=UA, timeout=30)
                r.raise_for_status()
            except httpx.HTTPError as e:
                if out:
                    break  # keep what the earlier searches found
                raise SourceError(f"Job Bank: {type(e).__name__}") from None
            if "<feed" not in r.text:
                raise SourceError("Job Bank: the feed format changed")
            for e in self.ENTRY.findall(r.text):
                url = re.search(r'href="(https://www\.jobbank\.gc\.ca/[^"]+)"', e)
                title, about = re.search(r"<title[^>]*><!\[CDATA\[(.*?)\]\]>", e, re.S), re.search(r"<summary[^>]*><!\[CDATA\[(.*?)\]\]>", e, re.S)
                if not (url and title and about) or url.group(1) in seen:
                    continue
                seen.add(url.group(1))
                facts = {k.strip().lower(): clean_html(v) for k, v in re.findall(r"<strong>([^<:]+):</strong>([^<]*)", about.group(1))}
                posted = re.search(r"<updated>([^<]+)</updated>", e)
                place = re.sub(r"\s*\((\w\w)\)", r", \1", facts.get("location", ""))
                name = html.unescape(title.group(1)).strip()
                out.append(RawJob(source_key=self.key, source_job_id=url.group(1).rsplit("/", 1)[-1], company=facts.get("employer") or "See posting",
                                  title=name[:1].upper() + name[1:], url=url.group(1), locations=[place or "Canada"], posted_at=parse_time(posted.group(1)) if posted else None,
                                  salary_text=facts.get("salary"), employment_type=employment_type(name)))
        return out


class Himalayas(_Board):
    key, name = "himalayas", "Himalayas"

    def read(self):
        out = []
        for page in (1, 2, 3):
            rows = _json(self.name, "https://himalayas.app/jobs/api/search",
                         {"country": "Canada", "seniority": "Entry-level", "sort": "recent", "page": page})["jobs"]
            for j in rows:
                locs = _reach(", ".join(x if isinstance(x, str) else x.get("name", "") for x in j.get("locationRestrictions") or []))
                if locs:
                    out.append(RawJob(source_key=self.key, source_job_id=j["guid"], company=j["companyName"], title=j["title"], url=j["applicationLink"], locations=locs,
                                      posted_at=parse_time(int(j["pubDate"])), description=clean_html(j.get("description"))[:20000], employment_type=employment_type(j["title"])))
            if len(rows) < 20:
                break
        return out


class Jobicy(_Board):
    key, name = "jobicy", "Jobicy"

    def read(self):
        return [RawJob(source_key=self.key, source_job_id=str(j["id"]), company=html.unescape(j["companyName"]), title=html.unescape(j["jobTitle"]), url=j["url"],
                       locations=_reach(j.get("jobGeo") or "") or ["Remote"], posted_at=parse_time(j.get("pubDate")),
                       description=clean_html(j.get("jobDescription") or j.get("jobExcerpt"))[:20000], employment_type=employment_type(j["jobTitle"]))
                for j in _json(self.name, "https://jobicy.com/api/jobs", {"count": 50, "geo": "canada"})["jobs"]]


class RemoteOK(_Board):
    key, name = "remoteok", "Remote OK"

    def read(self):
        out = []
        for j in _json(self.name, "https://remoteok.com/api"):
            locs = _reach(j.get("location") or "") if "position" in j else None
            if locs:
                out.append(RawJob(source_key=self.key, source_job_id=str(j["id"]), company=j.get("company") or "See posting", title=j["position"], url=j["url"], locations=locs,
                                  posted_at=parse_time(j.get("date")), description=clean_html(j.get("description"))[:20000], employment_type=employment_type(j["position"])))
        return out


class Adzuna(_Board):
    key, name = "adzuna", "Adzuna"
    SEARCHES = ("intern", "internship", "co-op", "new grad", "student")

    def read(self):
        app_id, app_key = secrets.get("adzuna_app_id"), secrets.get("adzuna_app_key")
        if not (app_id and app_key):
            self.note = "off: add the free Adzuna keys in Settings"
            return []
        out = {}
        for q in self.SEARCHES:
            for j in _json(self.name, "https://api.adzuna.com/v1/api/jobs/ca/search/1", {"app_id": app_id, "app_key": app_key, "results_per_page": 50, "title_only": q,
                                                                                         "max_days_old": 2, "sort_by": "date"})["results"]:
                place = (j.get("location") or {}).get("display_name") or ""
                lo, hi = j.get("salary_min"), j.get("salary_max")
                out[str(j["id"])] = RawJob(source_key=self.key, source_job_id=str(j["id"]), company=(j.get("company") or {}).get("display_name") or "See posting",
                                           title=clean_html(j["title"]), url=j["redirect_url"], locations=[place if is_canada(place) else f"{place}, Canada".lstrip(", ")],
                                           posted_at=parse_time(j.get("created")), description=clean_html(j.get("description")), employment_type=employment_type(j["title"]),
                                           salary_text=f"${lo:,.0f} to ${hi:,.0f}" if lo and hi and str(j.get("salary_is_predicted", "0")) == "0" else None)
        return list(out.values())


OPEN_BOARDS = [JobBank, Himalayas, Jobicy, RemoteOK, Adzuna]
