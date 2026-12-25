"""Find the employer's own posting for a job, and check that it is still open.

Many jobs reach Job Radar through a job board (Jobright, LinkedIn, Indeed, csjobs.ca ...) whose terms do not allow
automated use, so nothing here ever opens those sites. Instead the same job is looked up on the public job-board APIs
that hiring systems publish for employers' career pages. A posting is only accepted when the company, the title and the
place all agree; otherwise the owner opens the board's page themselves.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import httpx
from rapidfuzz import fuzz

from .geo import is_canada
from .normalize import norm_company, norm_title
from .sources.employer_boards import _strip

# Job boards and link lists. Opened only by the owner's own click, never by the app or the extension.
# LinkedIn, Indeed, Jobright and csjobs.ca ban automated use in their terms; the rest are treated the same way.
BOARDS = ("linkedin.com", "indeed.com", "jobright.ai", "csjobs.ca", "glassdoor.com", "glassdoor.ca", "ziprecruiter.com", "simplify.jobs",
          "zapply.jobs", "builtin.com", "builtintoronto.com", "careerbeacon.com", "workopolis.com", "jobillico.com", "jobleads.com",
          "jobs.ca", "iagora.com", "interninsider.me", "monster.ca", "monster.com", "wellfound.com", "joinhandshake.com", "talent.com",
          "eluta.ca", "jooble.org", "adzuna.ca", "adzuna.com", "jobs.anitab.org", "ripplematch.com", "dice.com", "google.com")
UA = {"User-Agent": "JobRadar/1.0 (personal job tracker)"}
_TAIL = re.compile(r"\b(inc|incorporated|ltd|limited|llc|lp|llp|corp|corporation|co|company|plc|group|holdings|technologies|technology|"
                   r"solutions|software|systems|labs|canada|international|global|the)\b\.?", re.I)


def host(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def is_board(url: str | None) -> bool:
    h = host(url)
    return any(h == b or h.endswith("." + b) for b in BOARDS)


def slugs(company: str) -> list[str]:
    """Likely board names for a company: "Themis Solutions Inc. (Clio)" -> clio, themissolutions, themis ..."""
    names = [*re.findall(r"\(([^)]+)\)", company), re.sub(r"\([^)]*\)", " ", company)]
    out = []
    for n in names:
        n = re.sub(r"\.(com|ai|io|ca)\b", "", n.lower().replace("&", " and ").replace("'", "").replace("’", ""))
        full = re.findall(r"[a-z0-9]+", n)
        core = re.findall(r"[a-z0-9]+", _TAIL.sub(" ", n)) or full
        out += ["".join(core), "-".join(core), "".join(full), "-".join(full)]
    return [x for x in dict.fromkeys(out) if len(x) > 1][:6]


def _greenhouse(c, t):
    r = c.get(f"https://boards-api.greenhouse.io/v1/boards/{t}/jobs")
    if r.status_code != 200:
        return []
    rows = r.json().get("jobs", [])
    return [{"ats": "greenhouse", "token": t, "id": str(j["id"]), "title": j["title"], "url": j.get("absolute_url"),
             "locations": [(j.get("location") or {}).get("name") or ""], "company": j.get("company_name") or ""} for j in rows]


def _lever(c, t):
    r = c.get(f"https://api.lever.co/v0/postings/{t}", params={"mode": "json"})
    if r.status_code != 200 or not isinstance(r.json(), list):
        return []
    return [{"ats": "lever", "token": t, "id": j["id"], "title": j["text"], "url": j.get("hostedUrl"),
             "locations": (j.get("categories") or {}).get("allLocations") or [(j.get("categories") or {}).get("location") or ""],
             "jd": _lever_jd(j)} for j in r.json()]


def _lever_jd(j):
    return "\n".join([j.get("descriptionPlain") or _strip(j.get("description")), *(f"{x.get('text', '')}: {_strip(x.get('content'))}" for x in j.get("lists") or []),
                      j.get("additionalPlain") or ""]).strip()


def _ashby(c, t):
    r = c.get(f"https://api.ashbyhq.com/posting-api/job-board/{t}")
    if r.status_code != 200:
        return []
    return [{"ats": "ashby", "token": t, "id": j["id"], "title": j["title"], "url": j.get("jobUrl"),
             "locations": [j.get("location") or "", *((x.get("location") or "") for x in j.get("secondaryLocations") or [])],
             "jd": j.get("descriptionPlain") or _strip(j.get("descriptionHtml"))} for j in r.json().get("jobs", []) if j.get("isListed", True)]


def _smart(c, t):
    r = c.get(f"https://api.smartrecruiters.com/v1/companies/{t}/postings", params={"limit": 100})
    if r.status_code != 200:
        return []
    return [{"ats": "smartrecruiters", "token": t, "id": j["id"], "title": j["name"], "url": f"https://jobs.smartrecruiters.com/{(j.get('company') or {}).get('identifier') or t}/{j['id']}",
             "locations": [", ".join(x for x in [(j.get("location") or {}).get("city"), (j.get("location") or {}).get("region")] if x)],
             "company": (j.get("company") or {}).get("name") or ""} for j in r.json().get("content", [])]


FINDERS = (_greenhouse, _lever, _ashby, _smart)


def _place(a: list[str], b: list[str]) -> bool:
    """At least one shared city, or both in Canada / both unknown."""
    ca, cb = ({re.split(r"[,(;/-]", x)[0].strip().lower() for x in xs if x} for xs in (a, b))
    if not ca or not cb or ca & cb:
        return True
    remote = [any("remote" in x.lower() for x in xs) for xs in (a, b)]
    return any(is_canada(x) for x in a) and any(is_canada(x) for x in b) and any(remote)


def match(company: str, title: str, locations: list[str], rows: list[dict]) -> dict | None:
    """The one posting that is clearly this job, or None. Two equally good ones are not a match."""
    nt, nc, good = norm_title(title), norm_company(company), []
    for r in rows:
        if r.get("company") and fuzz.token_set_ratio(nc, norm_company(r["company"])) < 80:
            continue
        a, b = nt, norm_title(r["title"])
        if set(re.findall(r"\d+", a)) != set(re.findall(r"\d+", b)):  # "Summer 2027" is not "Fall 2027", nor "8 months" "4 months"
            continue
        terms = r"\b(summer|fall|winter|spring|intern|internship|co op|coop|new grad)\b"
        if {x.replace("internship", "intern").replace("coop", "co op") for x in re.findall(terms, a)} != {x.replace("internship", "intern").replace("coop", "co op") for x in re.findall(terms, b)}:
            continue
        score = fuzz.token_sort_ratio(a, b)
        if score >= 92 and _place(locations, r["locations"]):
            good.append((score, r))
    good.sort(key=lambda x: -x[0])
    if not good or (len(good) > 1 and good[0][0] == good[1][0] and good[0][1]["url"] != good[1][1]["url"]):
        return None
    return good[0][1]


def find(company: str, title: str, locations: list[str], client: httpx.Client | None = None) -> dict | None:
    """Search the public boards for this job. Returns {ats, token, id, url, jd?} or None."""
    c = client or httpx.Client(timeout=8, headers=UA, follow_redirects=True)
    try:
        def one(args):
            fn, t = args
            try:
                return fn(c, t)
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                return []
        with ThreadPoolExecutor(8) as ex:
            rows = [r for rs in ex.map(one, [(f, t) for t in slugs(company) for f in FINDERS]) for r in rs]
        hit = match(company, title, locations, list({r["url"]: r for r in rows}.values()))
        if hit and not hit.get("jd"):
            hit["jd"] = describe(c, hit)
        return hit
    finally:
        if client is None:
            c.close()


def describe(c, hit: dict) -> str:
    try:
        if hit["ats"] == "greenhouse":
            return _strip(c.get(f"https://boards-api.greenhouse.io/v1/boards/{hit['token']}/jobs/{hit['id']}").json().get("content"))
        if hit["ats"] == "smartrecruiters":
            secs = (c.get(f"https://api.smartrecruiters.com/v1/companies/{hit['token']}/postings/{hit['id']}").json().get("jobAd") or {}).get("sections") or {}
            return "\n".join(f"{x.get('title', '')}: {_strip(x.get('text'))}" for x in secs.values() if isinstance(x, dict))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        pass
    return ""
