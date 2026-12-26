"""Network: company sources, reading team pages, drafts, limits. Every company, person and address here is made up."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import bank, db, network
from app.models import Application, Company, Contact, Job, Lead
from app.normalize import norm_company

H = {"X-JR": "1"}
NOW = datetime(2026, 12, 28, 13, 0, tzinfo=timezone.utc)  # 8:00 in Toronto

HOME = """<html><head><title>Fernway</title><meta name="description" content="Scheduling software for clinics"></head><body>
<a href="/our-team">Our team</a><a href="/contact">Contact</a><a href="/practice-management">Practice management</a><a href="/private/people">x</a>
<a href="https://elsewhere.test/about">About</a></body></html>"""
TEAM = """<h3>Our Team</h3><div><h4>Mira Solberg</h4><p>Co-founder &amp; CEO</p></div><div><h4>Tomas Reyes</h4><p>Lead Software Engineer</p></div>
<div><h4>Dana Whitlock</h4><p>VP, Sales</p></div><blockquote>They saved us weeks.</blockquote><h4>Lena Marsh</h4><p>CEO, Bright Harbour Clinics</p>
<h4>Customer Support</h4><p>Team lead</p>"""
CONTACT = '<a href="mailto:mira@fernway.test?subject=hi">Write to Mira</a> <p>info@fernway.test, support@fernway.test, joe@other.test</p>'
SITE = {"/robots.txt": (200, "User-agent: *\nDisallow: /private/"), "/": (200, HOME), "/our-team": (200, TEAM), "/contact": (200, CONTACT)}


@pytest.fixture
def web(monkeypatch):
    seen, pages = [], dict(SITE)

    def fetch(url, headers, **_):
        path = network.urlsplit(url).path
        seen.append(path)
        return pages.get(path, (404, ""))
    monkeypatch.setattr(network, "fetch_public", fetch)
    return pages, seen


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app, base_url="https://testserver", headers=H)


def lead(name="Fernway", mode="near", site="https://fernway.test/", **kw):
    with db.session_scope() as s:
        l = Lead(name=name, norm_name=norm_company(name), mode=mode, town="Markham", website=site, score=50, reasons=["In Markham"], **kw)
        s.add(l)
        s.flush()
        return l.id


def contacts():
    with db.session_scope() as s:
        return [{**network.who(c), "id": c.id, "kind": c.kind, "role": c.role, "picked": c.picked_on, "status": c.status, "message": c.message, "raw": c.who_enc}
                for c in s.execute(select(Contact).order_by(Contact.id)).scalars()]


def test_reads_the_team_page(web):
    r = network.look_at("Fernway", "https://fernway.test/", "near")
    assert [(p["name"], p["email"]) for p in r["people"]] == [("Mira Solberg", "mira@fernway.test"), ("Tomas Reyes", "")]
    assert r["people"][0]["source_url"] == "https://fernway.test/contact" and r["desc"] == "Scheduling software for clinics"
    assert "/team" not in web[1] and "/private/people" not in web[1] and "/practice-management" not in web[1]
    assert network.look_at("Fernway", "https://fernway.test/", "remote")["people"][0]["name"] == "Tomas Reyes"


def test_a_site_that_says_no_is_left_alone(web):
    web[0]["/robots.txt"] = (200, "User-agent: *\nDisallow: /")
    assert network.look_at("Fernway", "https://fernway.test/", "near")["state"] == "closed" and web[1] == ["/robots.txt"]
    web[0]["/robots.txt"] = (404, "")
    web[0]["/"] = (403, "")
    assert network.look_at("Fernway", "https://fernway.test/", "near")["state"] == "closed"


def test_no_unsolicited_messages_means_no_address(web):
    web[0]["/contact"] = (200, CONTACT + "<p>We do not accept unsolicited emails.</p>")
    r = network.look_at("Fernway", "https://fernway.test/", "near")
    assert r["refuses"] and not any(p["email"] for p in r["people"])


@pytest.mark.parametrize("robots,path,ok", [
    ("User-agent: *\nDisallow: /*?*", "/about", True), ("User-agent: *\nDisallow: /team", "/team/x", False),
    ("User-agent: *\nDisallow: /\nAllow: /about", "/about", True), ("User-agent: JobRadar\nDisallow: /\n\nUser-agent: *\nDisallow:", "/", False),
    ("User-agent: a\nUser-agent: *\nDisallow: /x$", "/xy", True)])
def test_robots(robots, path, ok):
    assert network._allowed(network._rules(robots), path) is ok


def test_hiring_posts():
    p = network.parse_post("Lumenfold | Backend Engineer | REMOTE (Canada) | Full-time<p>I&#x27;m Priya Lindqvist, founder of Lumenfold. We build data tools. "
                           "Write to priya@lumenfold.test or see https:&#x2F;&#x2F;lumenfold.test&#x2F;jobs", "https://news.test/1")
    assert p["person"] == {"name": "Priya Lindqvist", "email": "priya@lumenfold.test", "role": "founder"}
    assert p["website"] == "https://lumenfold.test/" and p["mode"] == "remote"
    assert "Priya" not in p["what"] and "@" not in p["what"]
    for skip in ("Foo | Engineer | REMOTE (US only)", "Foo | Engineer | REMOTE (India)", "Foo | Engineer | Berlin | ONSITE", "CLOSED Foo | Engineer | REMOTE", "I need a job"):
        assert network.parse_post(skip, "u") is None
    assert network.parse_post("Foo | Engineer | Toronto | Hybrid", "u")["mode"] == "near"


@pytest.mark.parametrize("raw,want", [("WWW.ACME.TEST", "https://www.acme.test/"), ("http://acme.test/a?b", "https://acme.test/"), ("n/a", None),
                                      ("https://www.facebook.com/acme", None), ("a@acme.test", None), ("", None)])
def test_website(raw, want):
    assert network.website(raw) == want


def test_find_companies_merges_and_ranks(monkeypatch):
    with db.session_scope() as s:
        c = Company(name="Fernway Inc.", norm_name=norm_company("Fernway Inc."))
        us = Company(name="Farco", norm_name="farco")
        s.add_all([c, us])
        s.flush()
        j = Job(company_id=c.id, title="Data Intern", norm_title="data intern", locations=["Markham, ON"], apply_url="https://boards.greenhouse.io/f/1", canonical_key="a")
        s.add_all([j, Job(company_id=us.id, title="Intern", norm_title="intern", locations=["Austin, TX"], canonical_key="b")])
        s.flush()
        s.add(Application(job_id=j.id, stage="Applied", applied_at=datetime.now(timezone.utc) - timedelta(days=2)))
    big = {"name": "Oldco", "mode": "near", "town": "Aurora", "website": "https://oldco.test/", "what": "", "size": "500+", "source": "x", "source_url": "u", "at": (44, -79.4)}
    monkeypatch.setattr(network, "_directory", lambda d: [{**big, "name": "FERNWAY", "size": "5-9", "website": "https://fernway.test/", "what": "Software"}, big])
    monkeypatch.setattr(network, "_hacker_news", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    r = network.find_companies()
    assert r["new"] == 2 and list(r["errors"]) == ["Hacker News: Who is hiring?"]
    assert network.find_companies()["new"] == 0
    with db.session_scope() as s:
        a, b = s.execute(select(Lead).order_by(Lead.score.desc())).scalars()
        assert a.name == "Fernway Inc." and a.website == "https://fernway.test/" and a.score > b.score
        assert a.reasons[0].startswith("You applied") and a.reasons[1] == "Hiring now: Data Intern"


GOOD = "Hi [name],\n\nI applied to your data role this week and wanted to write to a person as well. Your team builds scheduling software for clinics. I built a study planner in Python that people in my class use. " \
       "I'd be glad to show you how it plans a week.\n\nWould you have 15 minutes for a coffee near your office?"


def ai(monkeypatch, email=GOOD):
    asked = []
    monkeypatch.setattr(network, "_facts", lambda: ("study planner in Python", {"skills": {"gaps": ["Kubernetes"]}}))

    def call(model, system, library, user, schema, max_tokens):
        asked.append(user)
        ids = [int(x) for x in network.re.findall(r'"id": (\d+)', user)]
        return {"messages": [{"id": i, "subject": "A slow report", "email": email, "linkedin": "Hi [name], could we talk?", "next": "Show it."} for i in ids]}, 100, 50, 1.0
    monkeypatch.setattr(network.ai_models, "call", call)
    return asked


def test_people_and_drafts(web, monkeypatch, client):
    asked = ai(monkeypatch)
    lead(hiring="Data Intern")
    r = network.prepare({"near": 5}, NOW)
    assert r["added"] == 1 and r["cost"] > 0
    me, other = contacts()
    assert me["name"] == "Mira Solberg" and me["picked"] == "2026-12-28" and other["picked"] is None
    assert "Mira" not in me["raw"]
    assert not any(x in asked[0] for x in ("Mira", "Solberg", "fernway.test"))  # no name or address goes to the AI
    p = client.get("/api/network").json()["people"][0]
    assert p["message"]["email"].startswith("Dear Mira,\n\nI applied")
    assert p["linkedin"].endswith("keywords=Mira+Solberg+Fernway") and p["others"][0]["name"] == "Tomas Reyes"
    # your edits are kept, and kept encrypted
    assert client.put(f"/api/network/{p['id']}/draft", json={"subject": "s", "email": "Dear Ms. Solberg", "note": "n"}).status_code == 200
    assert client.get("/api/network").json()["people"][0]["message"]["email"] == "Dear Ms. Solberg"
    assert "Solberg" not in contacts()[0]["raw"] + str(contacts()[0]["message"])


@pytest.mark.parametrize("email", [GOOD.replace("a study planner", "a study planner with 500 users"), GOOD.replace("in Python", "in Kubernetes"), "Hi [name], coffee?"])
def test_a_draft_that_makes_things_up_is_replaced(web, monkeypatch, email):
    ai(monkeypatch, email)
    lead()
    network.prepare({"near": 1}, NOW)
    m = contacts()[0]["message"]
    assert m["plain"] and "500" not in m["email"] and "[Add one line" in m["email"]


def test_daily_limit_and_no_means_no(web, monkeypatch, client):
    ai(monkeypatch)
    for i in range(14):
        lead(f"Fernway {i} Labs")
    assert network.prepare({"near": 8}, NOW)["added"] == 8
    assert network.prepare({"near": 8}, NOW)["added"] == 2
    monkeypatch.setattr("app.routes_network.utcnow", lambda: NOW)
    assert client.post("/api/network/people", json={"mode": "near"}).status_code == 429
    cid = client.get("/api/network").json()["people"][0]["id"]
    assert client.post(f"/api/network/{cid}/status", json={"status": "sent", "channel": "email"}).status_code == 200
    assert client.post(f"/api/network/{cid}/status", json={"status": "no"}).status_code == 200
    assert client.post(f"/api/network/{cid}/status", json={"status": "new"}).status_code == 409


def test_an_employer_without_a_website_gets_a_search_link(monkeypatch):
    ai(monkeypatch)
    for n in ("Aldertree", "Birchline"):
        lead(n, site=None, hiring="Data Intern")
    network.prepare({"near": 3}, NOW)
    assert [c["kind"] for c in contacts()] == ["search"]  # one at most


def test_morning(web, monkeypatch):
    ai(monkeypatch)
    monkeypatch.setattr(network, "find_companies", lambda: {})
    assert network.morning(NOW) is None  # never used the page
    lead()
    assert network.morning(NOW - timedelta(hours=3)) is None
    assert network.morning(NOW)["added"] == 1
    assert network.morning(NOW) is None


def hunter(monkeypatch, answer):
    """A pretend Hunter: answers with `answer` and notes what was asked."""
    monkeypatch.setattr("app.secrets.get", lambda n: "k" if n == "hunter_api_key" else None)
    asked = []

    def get(url, params, headers, timeout):
        assert headers["X-API-KEY"] == "k" and "k" not in params.values()
        asked.append((url.split("/v2/")[1], params))
        return network.httpx.Response(answer[0], json={"data": answer[1]})
    monkeypatch.setattr(network.httpx, "get", get)
    return asked


MIRA = {"email": "mira@fernway.test", "first_name": "Mira", "last_name": "Solberg", "position": "CEO", "company": "Fernway", "domain": "fernway.test",
        "sources": [{"uri": "https://fernway.test/news"}]}


def test_look_up_someone_on_the_list(monkeypatch, client):
    lid = lead()
    with db.session_scope() as s:
        c = network._contact(s.get(Lead, lid), {"name": "Mira Solberg", "kind": "person", "role": "CEO"}, "near")
        c.picked_on = "2026-12-28"
        s.add(c)
        s.flush()
        cid = c.id
    url = f"/api/network/{cid}/hunter"
    assert client.post(url, json={}).status_code == 400  # no key
    answer = [200, {**MIRA, "sources": []}]
    asked = hunter(monkeypatch, answer)
    assert client.post(url, json={"linkedin": "https://evil.test/in/x"}).status_code == 400 and not asked
    assert client.post(url, json={}).json() == {"found": False}  # seen on no public page: not used
    answer[1] = MIRA
    assert client.post(url, json={"linkedin": "https://ca.linkedin.com/in/mira-s?x=1"}).json() == {"found": True}
    assert asked[-1] == ("email-finder/found", {"linkedin_handle": "mira-s", "full_name": "Mira Solberg", "domain": "fernway.test"})
    p = client.get("/api/network").json()["people"][0]
    assert p["email"] == "mira@fernway.test" and p["linkedin"] == "https://www.linkedin.com/in/mira-s"


def test_add_someone_from_linkedin(web, monkeypatch, client):
    ai(monkeypatch)
    answer = [200, MIRA]
    hunter(monkeypatch, answer)
    r = client.post("/api/network/linkedin", json={"linkedin": "linkedin.com/in/mira-s", "mode": "remote"}).json()
    assert r["found"] and r["mode"] == "remote"
    p = client.get("/api/network").json()["people"][0]
    assert (p["name"], p["company"], p["about"]) == ("Mira Solberg", "Fernway", "Scheduling software for clinics") and p["message"]["email"].startswith("Dear Mira,")
    assert "mira" not in contacts()[0]["raw"]
    client.post("/api/network/linkedin", json={"linkedin": "linkedin.com/in/mira-s"})
    assert len(contacts()) == 1  # the same person isn't added twice
    answer[1] = {}
    assert client.post("/api/network/linkedin", json={"linkedin": "linkedin.com/in/joel"}).status_code == 400
    r = client.post("/api/network/linkedin", json={"linkedin": "linkedin.com/in/joel", "name": "Joel Hart", "company": "Quill"})
    assert r.json()["found"] is False and contacts()[1]["email"] == ""
    answer[0] = 451
    assert "asked Hunter" in client.post("/api/network/linkedin", json={"linkedin": "linkedin.com/in/z"}).json()["detail"]


def test_an_email_you_found_yourself(web, monkeypatch, client):
    ai(monkeypatch)
    monkeypatch.setattr(network, "_hunter", lambda *a: pytest.fail("Hunter must not be asked"))
    new = {"linkedin": "linkedin.com/in/joel", "email": "Joel@Quill.test"}
    assert client.post("/api/network/linkedin", json=new).status_code == 400  # no name or company
    assert client.post("/api/network/linkedin", json={**new, "name": "Joel Hart", "company": "Quill"}).json()["found"] is True

    def person():
        return client.get("/api/network").json()["people"][0]
    p, url = person(), f"/api/network/{person()['id']}/email"
    assert (p["email"], p["by_hand"], p["source_url"]) == ("joel@quill.test", True, None)
    assert client.put(url, json={}).status_code == 200 and (person()["email"], person()["by_hand"]) == ("", False)
    assert client.put(url, json={"email": "not an email"}).status_code == 400
    assert client.put(url, json={"email": "j@quill.test", "linkedin": "linkedin.com/in/joel-h"}).status_code == 200
    assert person()["email"] == "j@quill.test" and person()["linkedin"].endswith("/joel-h")
    with db.session_scope() as s:
        s.execute(select(Lead)).scalar_one().refuses = True
    assert client.put(url, json={"email": "j@quill.test"}).status_code == 400


def test_one_block_becomes_short_paragraphs():
    text = "Hi Mira, I study software. Fernway Inc. Canada makes booking tools. I built a dashboard. I could sketch one report. Would you have 15 minutes?"
    out = network._paragraphs(text)
    assert out.split("\n\n") == ["Hi Mira,", "I study software. Fernway Inc. Canada makes booking tools.", "I built a dashboard. I could sketch one report.", "Would you have 15 minutes?"]
    assert " ".join(out.split()) == text and network._paragraphs(out) == out  # same words, and a split message stays as it is
    assert network._paragraphs("Hi, I study software. Who hires?") == "Hi,\n\nI study software. Who hires?"


def test_letterhead_says_who_you_are(monkeypatch):
    monkeypatch.setattr(bank, "load", lambda: {"contact": {"name": "Sam Ito", "email": "sam@me.test", "location": "Toronto, ON", "website": "https://sam.test", "github": "github.com/sam"}, "education": [{"degree": "Bachelor's Degree, Software Engineering — Specialization: Data", "school": "Test College"}]})
    s = network.sender({"network": {"address": "1 Test St"}})
    assert (s["name"], s["line"], s["links"], s["place"]) == ("Sam Ito", "Software Engineering, Test College", [("Portfolio", "https://sam.test"), ("GitHub", "github.com/sam")], "1 Test St") and "won't write again" in s["optout"]
    assert network.sender({"network": {}})["place"] == "Toronto, ON"


@pytest.mark.parametrize("line,bad", [
    ("I could put together a small example that flags gaps.", True), ("I'd be happy to sketch a status view.", True), ("I’ll build you a demo.", True),
    ("I built a dashboard and I'd be glad to show you how it works.", False), ("If there is a small task your team never gets to, I'd be glad to help with it.", False)])
def test_no_promise_to_make_something_new(line, bad):
    found = network.problems({"subject": "Hello", "email": "word " * 30 + line, "linkedin": "Hi"}, "", "", [])
    assert ("a promise to make something new for them" in found) is bad


def test_a_refused_draft_is_asked_for_once_more(web, monkeypatch):
    asked = ai(monkeypatch)
    good, call = GOOD, network.ai_models.call
    answers = iter([good + " I could build a demo for you.", good])

    def twice(*a):
        data, *rest = call(*a)
        text = next(answers)
        return {"messages": [{**m, "email": text} for m in data["messages"]]}, *rest
    monkeypatch.setattr(network.ai_models, "call", twice)
    lead(hiring="Data Intern")
    network.prepare({"near": 5}, NOW)
    assert len(asked) == 2 and "refused because of: a promise" in asked[1] and "Mira" not in asked[1]
    with db.session_scope() as s:
        assert not any((c.message or {}).get("plain") for c in s.execute(select(Contact)).scalars())


def test_company_teams_are_greeted_without_inc():
    from types import SimpleNamespace as N
    c = N(who_enc=None, message={"subject": "x", "email": "Hi,\n\nHello."})
    assert network.draft(c, "Quill Creations Inc.")["email"].startswith("Dear Quill Creations team,")


def test_page_headings_are_not_people(web):
    web[0]["/our-team"] = (200, "<h2>Fernway’s Core Values</h2><p>Designed to Lead and Grow</p><h2>Harbour’s Bright Future</h2><p>Director of growth</p>")
    web[0]["/contact"] = (200, "")
    assert network.look_at("Fernway", "https://fernway.test/", "near")["people"] == []


def test_someone_with_a_name_comes_before_an_inbox(web, monkeypatch):
    ai(monkeypatch)
    monkeypatch.setattr(network, "look_at", lambda name, site, mode: {"state": "ok", "people": [{"name": "", "kind": "inbox", "email": "info@a.test"}] if name == "Inbox Co"
                        else [{"name": "Mira Solberg", "kind": "person", "role": "CEO"}]})
    a, _ = lead("Inbox Co"), lead("Person Co")
    with db.session_scope() as s:
        s.get(Lead, a).score = 90
    network.prepare({"near": 1}, NOW)
    assert [c["kind"] for c in contacts() if c["picked"]] == ["person"]
    assert network.prepare({"near": 1}, NOW)["added"] == 1  # the inbox was kept, and isn't read again
