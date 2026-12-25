"""Employers' own career sites that invite automated readers: the sitemap a site publishes for search engines, then the
job page's own structured data (title, place, date posted), the same way a search engine reads them.

  Workday         https://{employer}.wd5.myworkdayjobs.com/{site}/siteMap.xml   only when robots.txt itself names that sitemap
  SuccessFactors  https://{careers site}/sitemap.xml                            only when robots.txt allows it

Every search reads robots.txt first, and a site that refuses, or gives no clear answer, is left alone (RBC and Oracle's do).
careers.json is made by scripts/update_directory.py. A page is opened only when its address names an internship, co-op,
student or new-grad role that isn't clearly outside Canada, and what it said is remembered, so it isn't opened again."""
from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .. import storage
from ..geo import PROVINCES, is_canada
from .base import RawJob, SourceAdapter, SourceError, clean_html, employment_type

FILE = Path(__file__).with_name("careers.json")
AGENT = "JobRadar"
HEADERS = {"User-Agent": "JobRadar/1.0 (personal job tracker)"}
AT_ONCE = 14         # sites read side by side; each site only ever gets one request at a time
SECONDS = 75         # then what's left waits for the next search
CACHE_SECONDS = 1200
KEEP = 20000         # pages remembered
MEMORY = "career_pages.json"
_CA = re.compile(r"(?:^|[-, ])(CAN|CDN|" + "|".join(PROVINCES) + r")(?=[-, ]|$)")
_ELSEWHERE = re.compile(r"\b(usa?|united states|india|china|singapore|malaysia|japan|korea|taiwan|vietnam|thailand|philippines|indonesia|australia|"
                        r"new zealand|united kingdom|uk|ireland|germany|france|spain|italy|portugal|netherlands|belgium|switzerland|austria|poland|"
                        r"czech\w*|hungary|romania|serbia|bulgaria|greece|turkey|israel|sweden|norway|denmark|finland|mexico|brazil|argentina|chile|"
                        r"colombia|costa rica|egypt|south africa|uae|saudi arabia|hong kong)\b", re.I)
_US_STATE = re.compile(r"[-, ](AL|AK|AZ|AR|CO|CT|DE|FL|GA|ID|IL|IA|KS|KY|LA|MA|MD|ME|MI|MN|MO|MS|MT|NC|ND|NE|NH|NJ|NM|NV|NY|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VA|VT|WA|WI|WV|WY)(?=[-, ]|$)")


def site_in(url: str | None) -> tuple[str, str, str] | None:
    """("workday", host, site) or ("sf", host, "") for a job link on one of these systems, else None."""
    s = urlsplit(url or "")
    h = (s.hostname or "").lower()
    if s.scheme != "https":
        return None
    if h.endswith(".myworkdayjobs.com"):
        m = re.match(r"/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)/", s.path)
        return ("workday", h, m.group(1)) if m else None
    return ("sf", h, "") if re.fullmatch(r"/(?:[^/]+/)?job/[^/]+/\d{6,}/?", s.path) else None


def load() -> list[tuple[str, str, str, str]]:
    try:
        return [tuple(x) for x in json.loads(FILE.read_text())["sites"]]
    except (OSError, ValueError, KeyError):
        return []


def sitemap(c: httpx.Client, kind: str, host: str, site: str) -> tuple[str | None, RobotFileParser]:
    """The sitemap this site invites readers to, or None when it refuses or doesn't answer clearly."""
    p = RobotFileParser()
    r = c.get(f"https://{host}/robots.txt")
    if r.status_code != 200 or "user-agent" not in r.text.lower():
        return None, p
    p.parse(r.text.splitlines())
    url = f"https://{host}/{site}/siteMap.xml" if kind == "workday" else f"https://{host}/sitemap.xml"
    if kind == "workday" and url.lower() not in [x.lower() for x in p.site_maps() or []]:
        return None, p
    return (url if p.can_fetch(AGENT, url) else None), p


def words(url: str) -> tuple[str, str]:
    """(title, place) as far as the address tells: /job/Toronto-ON/Data-Intern_R12 or /job/Toronto-Data-Intern-ON-M5V/123/"""
    path = unquote(urlsplit(url).path.split("/job/", 1)[-1]).strip("/")
    first, _, second = path.partition("/")
    place, slug = (first, second.rsplit("_", 1)[0]) if second and not second.isdigit() else (first, first)
    title = re.sub(r"\bco op\b", "co-op", re.sub(r"[-\s]+", " ", slug), flags=re.I)
    return title.strip(), place


def worth_opening(url: str) -> int:
    """2: an entry-level title in Canada. 1: the place isn't clear. 0: leave it."""
    from .. import scoring
    title, place = words(url)
    if not scoring._has(scoring.STRONG_ENTRY, title):
        return 0
    text = place.replace("-", " ")
    if _CA.search(place) or is_canada(text):
        return 2
    return 0 if _ELSEWHERE.search(text) or _US_STATE.search(place) else 1


def read_page(text: str) -> dict | None:
    """The job a page describes for search engines, with its places in Canada: schema.org JobPosting, as JSON-LD (Workday) or microdata (SuccessFactors)."""
    m = re.search(r'<script type="application/ld\+json">(.*?)</script>', text, re.S)
    if m:
        try:
            d = json.loads(m.group(1), strict=False)
        except ValueError:
            return None
        if not isinstance(d, dict) or "datePosted" not in d:
            return None
        places = d.get("jobLocation") or []
        out = []  # only the Canadian places; the page's own country decides, so "NL - Amsterdam" isn't Newfoundland
        for p in places if isinstance(places, list) else [places]:
            a = p.get("address") or {}
            city, country = str(a.get("addressLocality") or ""), str(a.get("addressCountry") or "")
            if country.lower() in ("canada", "ca", "can") or (not country and is_canada(city)):
                out.append(city if "canada" in city.lower() else ", ".join(x for x in (city, "Canada") if x))
        try:
            posted = datetime.strptime(str(d["datePosted"])[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
        return {"title": html.unescape(d.get("title") or ""), "locs": out, "posted": posted, "desc": clean_html(d.get("description"))}
    f = {k: html.unescape(v) for k, v in re.findall(r'itemprop="(\w+)" content="([^"]*)"', text)}
    title = re.search(r'itemprop="title"[^>]*>(.*?)</', text, re.S)
    try:
        posted = datetime.strptime(re.sub(r" [A-Z]{3,4} ", " ", f.get("datePosted", "")), "%a %b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    region = f.get("addressRegion", "")  # some sites cut it to four letters ("Onta")
    full = next((k for k, v in PROVINCES.items() if len(region) > 2 and v.startswith(region.lower())), region if region in PROVINCES else "")
    here = [", ".join(x for x in (f.get("addressLocality"), full, "Canada") if x)] if f.get("addressCountry", "").upper() in ("CA", "CAN", "CANADA") else []
    desc = re.split(r"Job Segment|<footer|id=\"footer", text.split('itemprop="description"', 1)[-1].split(">", 1)[-1])[0] if 'itemprop="description"' in text else ""
    return {"title": clean_html(title.group(1)) if title else "", "posted": posted, "desc": clean_html(desc), "locs": here}


def _id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:12]


class _Pass:
    def __init__(self, entry_only: bool, max_age: timedelta, known: dict[str, int]):
        self.entry_only, self.known, self.learned = entry_only, known, {}
        self.since = datetime.now(timezone.utc) - max_age - timedelta(days=1)  # a day spare, because these dates have no time
        self.jobs: list[RawJob] = []
        self.read = self.refused = self.failed = self.left = 0
        self.stop_at = time.monotonic() + SECONDS

    def site(self, kind: str, host: str, site: str, name: str) -> None:
        if time.monotonic() > self.stop_at:
            self.left += 1
            return
        try:
            with httpx.Client(timeout=12, headers=HEADERS, follow_redirects=False) as c:
                url, rules = sitemap(c, kind, host, site)
                if not url:
                    self.refused += 1
                    return
                r = c.get(url)
                r.raise_for_status()
                found = {html.unescape(u) for u in re.findall(r"<loc>\s*(https://[^<\s]+)", r.text)}
                found = [(w, u) for u in found if urlsplit(u).hostname == host and (w := worth_opening(u)) and rules.can_fetch(AGENT, u)]
                self.read += 1
                for _, u in sorted(found, reverse=True):
                    day = self.known.get(_id(u))
                    if day is not None and day < self.since.toordinal():
                        continue  # opened before: not in Canada, or posted too long ago
                    if time.monotonic() > self.stop_at:
                        self.left += 1
                        return
                    self._page(c, u, name)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            self.failed += 1

    def _page(self, c, url, name):
        from .. import scoring
        r = c.get(url)
        if r.status_code in (429, 503):
            raise httpx.HTTPError("asked to slow down")
        j = read_page(r.text) if r.status_code == 200 else None
        good = j and j["title"] and j["locs"]
        self.learned[_id(url)] = j["posted"].toordinal() if good else 0
        if not good or j["posted"] < self.since:
            return
        kind = employment_type(j["title"])
        if self.entry_only and not scoring.job_level({"title": j["title"], "description": j["desc"], "employment_type": kind}, scoring.years_required(j["desc"]))[0]:
            return
        self.jobs.append(RawJob(source_key="careers", source_job_id=_id(url), company=name, title=j["title"], url=url, locations=j["locs"], posted_at=j["posted"],
                                description=j["desc"][:20000], employment_type=kind, verified_source=True))


_lock = threading.Lock()
_cache: dict = {}


class Careers(SourceAdapter):
    kind = "careers"
    key = "careers"
    parallel = True

    def fetch(self, since, settings):
        entry_only = settings.get("entry_level_only", True)
        max_age = timedelta(hours=int((settings.get("freshness") or {}).get("max_age_hours") or 24))
        with _lock:
            hit = _cache.get((entry_only, max_age))
            if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
                self.note, self.pages = hit[2], hit[3]
                return list(hit[1])
            try:
                known = json.loads(storage.get(MEMORY) or b"{}")
            except ValueError:
                known = {}
            sites = load()
            turn = (int(time.time() // 3600) * 61) % len(sites) if sites else 0  # whatever is left out is first in line another time
            p = _Pass(entry_only, max_age, known)
            with ThreadPoolExecutor(AT_ONCE, thread_name_prefix="careers") as pool:
                list(pool.map(lambda x: p.site(*x), sites[turn:] + sites[:turn]))
            if sites and p.failed > max(20, p.read):
                raise SourceError(f"most career sites didn't answer ({p.failed} failed, {p.read} answered)")
            self.note = f"{p.read} career sites checked" + (f", {p.failed} didn't answer" if p.failed else "") + (f", {p.left} left for next time" if p.left else "")
            self.pages = dict([*known.items(), *p.learned.items()][-KEEP:])
            _cache.clear()
            _cache[(entry_only, max_age)] = (time.monotonic(), p.jobs, self.note, self.pages)
            return list(p.jobs)

    def stored(self, s) -> None:
        """Called once the jobs are saved, in the same transaction."""
        storage.put(MEMORY, json.dumps(self.pages, separators=(",", ":")).encode(), s)
