"""Employers' own career sites: only the ones that invite readers, only entry-level pages in Canada, each page once."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.sources import careers as C

W = "https://soti.wd3.myworkdayjobs.com"
INVITES = f"Sitemap: {W}/Next/siteMap.xml\n\nUser-agent: *\nAllow: /Next/\nDisallow: /refreshFacet/"
TODAY = datetime.now(timezone.utc)
REAL = httpx.Client  # one test swaps httpx.Client for a fake


def workday(title="Data Intern", city="Toronto", country="Canada", posted=TODAY):
    d = {"jobLocation": {"address": {"addressCountry": country, "addressLocality": city}}, "datePosted": str(posted.date()), "title": title,
         "description": "Write SQL &amp; Python."}
    return f'<script type="application/ld+json">{json.dumps(d)}</script>'


def client(pages):
    calls = []

    def answer(req):
        calls.append(str(req.url))
        code, text = pages.get(str(req.url), (404, ""))
        return httpx.Response(code, text=text)
    return REAL(transport=httpx.MockTransport(answer)), calls


@pytest.mark.parametrize("code,robots,ok", [
    (200, INVITES, True),
    (200, "User-agent: *\nDisallow: /Next/", False),                                         # refuses
    (200, "User-agent: *\nAllow: /", False),                                                  # names no sitemap
    (200, f"Sitemap: {W}/Next/siteMap.xml\nUser-agent: *\nDisallow: /Next/", False),         # names it, but refuses
    (422, "", False), (404, "", False), (500, "", False), (200, "<html>hi</html>", False)])    # no clear answer
def test_a_site_is_read_only_when_it_says_so(code, robots, ok):
    c, _ = client({f"{W}/robots.txt": (code, robots)})
    assert bool(C.sitemap(c, "workday", W[8:], "Next")[0]) is ok


@pytest.mark.parametrize("path,want", [
    ("/Next/job/Toronto-Ontario-CAN/Data-Analyst-Co-Op_R1", 2), ("/Next/job/CAN---Burlington-ON/QA-Intern_R1", 2), ("/Next/job/Head-Office/Student-Analyst_R1", 1),
    ("/Next/job/Chicago-IL/Data-Intern_R1", 0), ("/Next/job/Suzhou-Jiangsu-China/Intern_R1", 0), ("/Next/job/Toronto-Ontario/Senior-Developer_R1", 0),
    ("/job/Whitby-IT-INTERN-ON-L1N/123456/", 2)])
def test_which_pages_are_worth_opening(path, want):
    assert C.worth_opening("https://x.com" + path) == want


def test_pages_are_read_from_their_structured_data():
    j = C.read_page(workday())
    assert (j["title"], j["locs"], j["desc"]) == ("Data Intern", ["Toronto, Canada"], "Write SQL & Python.") and j["posted"].date() == TODAY.date()
    assert C.read_page(workday(city="NL - AMSTERDAM", country="Netherlands"))["locs"] == []  # NL here isn't Newfoundland
    sf = ('<meta itemprop="addressLocality" content="Whitby"><meta itemprop="addressRegion" content="Onta"><meta itemprop="addressCountry" content="CA">'
          '<meta itemprop="datePosted" content="Tue Dec 08 00:00:00 UTC 2026"><span itemprop="title" class="x">IT Intern</span>'
          '<span itemprop="description" class="y"><p>Fix laptops</p></span><p>Job Segment: x</p>')
    j = C.read_page(sf)
    assert (j["title"], j["locs"], j["desc"], j["posted"].day) == ("IT Intern", ["Whitby, ON, Canada"], "Fix laptops", 8)
    assert C.read_page("<html></html>") is None


def test_one_site_from_start_to_finish(monkeypatch):
    a, old, us, other = (f"{W}/Next/job/{x}" for x in ("Toronto-ON/Data-Intern_1", "Toronto-ON/Old-Intern_2", "Chicago-IL/Data-Intern_3", "Toronto-ON/Chef_4"))
    evil = "https://evil.example/Next/job/Toronto-ON/Data-Intern_9"
    pages = {f"{W}/robots.txt": (200, INVITES), f"{W}/Next/siteMap.xml": (200, "".join(f"<url><loc>{u}</loc></url>" for u in (a, old, us, other, evil))),
             a: (200, workday()), old: (200, workday("Old Intern", posted=TODAY - timedelta(days=40)))}
    c, calls = client(pages)
    monkeypatch.setattr(C.httpx, "Client", lambda **k: c)
    p = C._Pass(True, timedelta(hours=24), {})
    p.site("workday", W[8:], "Next", "SOTI")
    assert [(j.title, j.company, j.employment_type) for j in p.jobs] == [("Data Intern", "SOTI", "internship")]
    assert not {us, other, evil} & set(calls)  # never opened, and never another site
    c, calls = client(pages)
    monkeypatch.setattr(C.httpx, "Client", lambda **k: c)
    C._Pass(True, timedelta(hours=24), p.learned).site("workday", W[8:], "Next", "SOTI")
    assert old not in calls  # remembered


def test_the_list_holds_no_site_twice():
    sites = [x[:3] for x in C.load()]
    assert len(sites) > 200 and len(sites) == len(set(sites)) and all("/" not in h for _, h, _ in sites)
