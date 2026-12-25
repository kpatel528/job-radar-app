"""Normalization helpers used for dedup."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_CO_SUFFIX = re.compile(r"\b(inc|incorporated|ltd|limited|llc|corp|corporation|co|plc|group|the|canada|financial group)\b\.?", re.I)
_TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "refer", "source", "src", "gh_src", "lever-source", "s"}
_REQ = [
    re.compile(r"_(R[_-]?\d{5,})", re.I),          # Workday ..._R260028581 / _R_1511144
    re.compile(r"_(JR\d{4,})", re.I),
    re.compile(r"/jobs?/(\d{5,})"),                  # greenhouse / generic numeric ids
    re.compile(r"/j/([A-Z0-9]{8,})", re.I),          # workable
    re.compile(r"lever\.co/[^/]+/([0-9a-f-]{36})", re.I),
    re.compile(r"ashbyhq\.com/[^/]+/([0-9a-f-]{36})", re.I),
]


def norm_company(name: str) -> str:
    n = (name or "").lower().replace("&", " and ")
    n = _CO_SUFFIX.sub(" ", n)
    n = re.sub(r"[^a-z0-9 ]+", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    aliases = {"td bank": "td", "toronto dominion bank": "td", "td securities": "td", "bank of montreal": "bmo",
               "royal bank of": "rbc", "royal bank": "rbc", "scotiabank": "scotiabank", "bank of nova scotia": "scotiabank",
               "canadian imperial bank of commerce": "cibc"}
    return aliases.get(n, n)


def norm_title(title: str) -> str:
    t = (title or "").lower()
    t = re.sub(r"\((new grad|new or recent graduate|recent graduate)\)", " new grad ", t)
    t = re.sub(r"[^a-z0-9+# ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


_PERIOD = re.compile(r"\(([^()]*(?:\b20\d\d\b|\bmonths?\b)[^()]*)\)", re.I)


def split_period(title: str) -> tuple[str, str]:
    """("Developer Intern (May 2027, 12 months)") -> the normalized title without the period, and the period."""
    return norm_title(_PERIOD.sub(" ", title or "")), norm_title(" ".join(_PERIOD.findall(title or "")))


def workday_host(url: str | None) -> str | None:
    host = urlsplit(url).netloc.lower() if url and "myworkdayjobs.com" in url else ""
    return host if host.endswith(".myworkdayjobs.com") else None


def norm_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    if not p.netloc:
        return None
    q = [(k, v) for k, v in parse_qsl(p.query) if k.lower() not in _TRACKING]
    path = re.sub(r"/(en-us|en-ca|en)/", "/", p.path.rstrip("/"), flags=re.I)
    path = re.sub(r"/apply$", "", path)
    return urlunsplit(("https", p.netloc.lower().removeprefix("www."), path, urlencode(sorted(q)), ""))


def requisition_id(url: str | None) -> str | None:
    if not url:
        return None
    for rx in _REQ:
        m = rx.search(url)
        if m:
            return re.sub(r"[^A-Za-z0-9]", "", m.group(1)).upper()
    return None


def canonical_key(company: str, title: str, url: str | None, locations: list[str]) -> str:
    rid = requisition_id(url)
    c = norm_company(company)
    if rid:
        return f"req:{c}:{rid}"
    nu = norm_url(url)
    if nu:
        return f"url:{nu}"
    loc = norm_title(locations[0]) if locations else ""
    return f"ctl:{c}:{norm_title(title)}:{loc}"
