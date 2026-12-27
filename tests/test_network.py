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


@pytest.fixture(autouse=True)
def no_guessing(monkeypatch, request):
    """Looking up a website by name would go out to the internet."""
    if "find_site" not in request.node.name:
        monkeypatch.setattr(network, "find_site", lambda company: None)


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
    assert [(p["name"], p["email"]) for p in r["people"]] == [("Tomas Reyes", ""), ("Mira Solberg", "mira@fernway.test"), ("", "info@fernway.test")]
    assert r["people"][1]["source_url"] == "https://fernway.test/contact" and r["desc"] == "Scheduling software for clinics"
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
    for name in ("_uoft", "_osm", "_wikidata"):
        monkeypatch.setattr(network, name, lambda: [])
    monkeypatch.setattr(network, "_yc", lambda: [{"name": "Tidewell", "mode": "near", "town": "Toronto", "website": "https://tidewell.test/", "what": "Software", "size": None, "source": "Y Combinator directory",
                                                  "source_url": "u", "at": (43.65, -79.38), "startup": "Y Combinator startup", "fresh": True}])
    monkeypatch.setattr(network, "_hacker_news", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    r = network.find_companies()
    assert r["new"] == 3 and list(r["errors"]) == ["Hacker News: Who is hiring?"]
    assert network.find_companies()["new"] == 0
    with db.session_scope() as s:
        a, t, b = s.execute(select(Lead).order_by(Lead.score.desc())).scalars()
        assert t.name == "Tidewell" and "Y Combinator startup" in t.reasons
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
    me, ceo, inbox = contacts()
    assert me["name"] == "Tomas Reyes" and me["picked"] == "2026-12-28" and ceo["name"] == "Mira Solberg" and not ceo["picked"] and not inbox["picked"]
    assert "Tomas" not in me["raw"] and '"READER": "team lead or manager"' in asked[0]
    assert not any(x in asked[0] for x in ("Tomas", "Reyes", "Mira", "Solberg", "fernway.test"))  # no name or address goes to the AI
    p = client.get("/api/network").json()["people"][0]
    assert p["message"]["email"].startswith("Dear Tomas,\n\nI applied")
    assert p["linkedin"].endswith("keywords=Tomas+Reyes+Fernway") and p["others"][0]["name"] == "Mira Solberg" and not p["rarely"]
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
        lead(f"Fernway {i} Labs", site=f"https://fernway{i}.test/")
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
                        else [{"name": "Mira Solberg", "kind": "person", "role": "Developer"}]})
    a, _ = lead("Inbox Co", site="https://inbox.test/"), lead("Person Co", site="https://person.test/")
    with db.session_scope() as s:
        s.get(Lead, a).score = 90
    network.prepare({"near": 1}, NOW)
    assert [c["kind"] for c in contacts() if c["picked"]] == ["person"]
    assert network.prepare({"near": 1}, NOW)["added"] == 1  # the inbox was kept, and isn't read again


def test_the_lists_that_cover_toronto(monkeypatch):
    answers = {
        "categories": [{"id": 7, "name": "Software"}, {"id": 8, "name": "Fashion"}],
        "startup": [{"title": {"rendered": "Tidewell"}, "date": f"{datetime.now().year}-01-05T00:00:00", "link": "https://uni.test/tidewell",
                     "content": {"rendered": '<a href="https://entrepreneurs.utoronto.ca/startup/">x</a><p>Mira Solberg is the founder of Tidewell, a booking platform for clinics.</p><a href="https://tidewell.test/a">Website</a>'}},
                    {"title": {"rendered": "Nosite"}, "date": "2021-01-05T00:00:00", "link": "u", "content": {"rendered": "<p>A company with no website at all, sadly.</p>"}}],
        "all.json": [{"name": "Kestrel", "all_locations": "Toronto, ON, Canada; Remote", "website": "https://kestrel.test", "status": "Active", "one_liner": "Maps", "team_size": 6, "isHiring": True, "url": "u"},
                     {"name": "Gone", "all_locations": "Toronto, ON, Canada", "website": "https://gone.test", "status": "Inactive"},
                     {"name": "Far", "all_locations": "Boston, MA, USA", "website": "https://far.test", "status": "Active"}],
        "sparql": {"results": {"bindings": [{"c": {"value": "http://wd.test/Q1"}, "cLabel": {"value": "Lowtide"}, "site": {"value": "https://lowtide.test/"}, "hq": {"value": "http://wd.test/Q44016"}},
                                            {"c": {"value": "http://wd.test/Q2"}, "cLabel": {"value": "Q2"}, "site": {"value": "https://noname.test/"}, "hq": {"value": "http://wd.test/Q172"}}]}}}
    monkeypatch.setattr(network, "_get_json", lambda url, params=None, timeout=0: answers[url.rsplit("/", 1)[1]] if (params or {}).get("page", 1) == 1 else [])
    [u] = network._uoft()
    assert (u["name"], u["website"], u["town"], u["fresh"]) == ("Tidewell", "https://tidewell.test/", None, True) and "Mira" not in u["what"]
    [y] = network._yc()
    assert (y["name"], y["town"], y["size"], y["startup"]) == ("Kestrel", "Toronto", "6", "Y Combinator startup, hiring now")
    [w] = network._wikidata()
    assert (w["name"], w["town"]) == ("Lowtide", "Markham")


def test_openstreetmap_keeps_software_offices_here(monkeypatch):
    def tag(name, office="company", lat=43.856, **kw):
        return {"type": "node", "id": 1, "lat": lat, "lon": -79.337, "tags": {"name": name, "office": office, "website": "https://a.test", **kw}}

    class R:
        def raise_for_status(self): ...
        def json(self):
            return {"elements": [tag("Lowtide", "it"), tag("Lowtide Farms"), tag("Pine", description="Scheduling software"), tag("Away", "it", lat=44.09 + 1)]}
    monkeypatch.setattr(network.httpx, "post", lambda *a, **k: R())
    assert [(x["name"], x["town"]) for x in network._osm()] == [("Lowtide", "Markham"), ("Pine", "Markham")]


def test_their_website_feeds_the_letter_but_no_names_do(web, monkeypatch, client):
    pages, _ = web
    pages["/"] = (200, HOME.replace("<a href=\"/our-team\">", "<p>Fernway fills cancelled appointments from a waiting list within minutes.</p><p>Mira Solberg started Fernway after ten years at a clinic front desk.</p>"
                                    "<p>We use cookies to improve your experience on this website.</p><p>12 Test Road, Markham, ON L3R 0A1</p><a href=\"/our-team\">"))
    asked = ai(monkeypatch)
    i = lead(what="Software")
    with db.session_scope() as s:
        s.get(Lead, i).town = None
    network.prepare({"near": 1}, NOW)
    assert "waiting list within minutes" in asked[0] and "front desk" not in asked[0] and "cookies" not in asked[0] and '"place": "Markham"' in asked[0]
    p = client.get("/api/network").json()["people"][0]
    assert p["about"] == "Software" and p["town"] == "Markham"


@pytest.mark.parametrize("email,why", [("Hi [name],\n\nI'm a student. " + "word " * 90, "opening with the student"), ("Hi [name],\n\nYour tool caught my eye. " + "word " * 90, "stock phrase"),
                                       ("Hi [name],\n\nClinics run on time. " + "word " * 20, "too thin"), ("Hi [name],\n\nClinics run on time. " + "word " * 90, "")])
def test_dull_drafts_are_named(email, why):
    found = "; ".join(network.dull({"email": email, "linkedin": "Hi"}))
    assert why in found if why else not found


def test_a_dull_draft_is_kept_when_the_second_try_is_worse(web, monkeypatch):
    asked, call = ai(monkeypatch), network.ai_models.call
    answers = iter([GOOD, GOOD + " I could build a demo for you."])

    def twice(*a):
        data, *rest = call(*a)
        text = next(answers)
        return {"messages": [{**m, "email": text} for m in data["messages"]]}, *rest
    monkeypatch.setattr(network.ai_models, "call", twice)
    lead()
    network.prepare({"near": 1}, NOW)
    m = contacts()[0]["message"]
    assert len(asked) == 2 and not m.get("plain") and "demo" not in m["email"]


@pytest.mark.parametrize("role,want", [
    ("Engineering Manager", "lead"), ("Manager, Software Development", "lead"), ("Lead Software Engineer", "lead"), ("Team Lead", "lead"), ("Data Science Manager", "lead"),
    ("Senior Developer", "engineer"), ("Technical Product Manager", "engineer"), ("VP and India Country Lead", "other"), ("Principal Engineer", "engineer"), ("Data Analyst", "engineer"), ("Campus Recruiter", "recruiter"), ("Talent Acquisition Manager", "recruiter"),
    ("CTO", "senior"), ("VP Engineering", "senior"), ("Director of Data", "senior"), ("Director Project Delivery", "senior"), ("Vice President, Product", "senior"), ("CEO", "top"), ("Co-founder and CTO", "top"), ("President", "top"), ("Owner", "top"),
    ("Managing Partner", "top"), ("Chief Financial Officer", "top"), ("Product Owner", "other"), ("Business Development Manager", "other"), ("Sales Manager", "other"), ("Office Manager", "other"), ("", "unknown")])
def test_who_is_likely_to_answer(role, want):
    assert network.reader(role) == want


def test_a_ceo_is_never_picked_for_you(web, monkeypatch):
    ai(monkeypatch)
    only = [{"name": "Mira Solberg", "kind": "person", "role": "CEO"}]
    monkeypatch.setattr(network, "look_at", lambda name, site, mode: {"state": "ok", "people": only})
    i = lead()
    assert network.prepare({"near": 1}, NOW)["added"] == 0
    with db.session_scope() as s:
        assert s.get(Lead, i).note == "Only names its CEO or owner"
    assert contacts()[0]["picked"] is None  # still there when you search the company
    assert network.reader("founder", source="https://news.ycombinator.com/item?id=1") == "poster"  # asked people to write


def test_search_a_company_and_choose(web, monkeypatch, client):
    asked = ai(monkeypatch)
    lead(name="Fernway Inc.")
    assert client.get("/api/network/companies?q=fern").json()["names"] == ["Fernway Inc."] and client.get("/api/network/companies?q=%25").json()["names"] == []
    r = client.post("/api/network/search", json={"company": "fernway"}).json()
    assert [(p["name"], p["reader"]) for p in r["people"]] == [("Tomas Reyes", "lead"), ("", "inbox"), ("Mira Solberg", "top")]
    assert r["state"] == "ok" and r["titles"][0]["url"].endswith("keywords=Engineering+manager+Fernway+Inc.") and not asked  # nothing written, nothing spent
    assert client.get("/api/network").json()["people"] == []
    assert len(client.post("/api/network/search", json={"company": "Fernway"}).json()["people"]) == 3  # nobody twice
    i = r["people"][0]["id"]
    assert client.post(f"/api/network/{i}/choose", json={"mode": "remote"}).status_code == 200 and asked
    p = client.get("/api/network").json()["people"]
    assert [(x["name"], x["mode"]) for x in p] == [("Tomas Reyes", "remote")]
    client.post(f"/api/network/{i}/status", json={"status": "sent", "channel": "linkedin"})
    assert client.post(f"/api/network/{i}/choose", json={"mode": "near"}).status_code == 400
    client.post(f"/api/network/{i}/status", json={"status": "no"})
    assert "said no" in client.post("/api/network/search", json={"company": "Fernway"}).json()["detail"]
    assert client.post("/api/network/99999/choose", json={"mode": "near"}).status_code == 404


def test_searching_never_fills_the_morning_list(web, monkeypatch, client):
    ai(monkeypatch)
    r = client.post("/api/network/search", json={"company": "Quill"}).json()
    assert r["state"] == "nosite" and r["people"] == [] and len(r["titles"]) == 5
    assert client.post("/api/network/search", json={"company": "Quill", "website": "facebook.com/quill"}).status_code == 400
    r = client.post("/api/network/search", json={"company": "Quill", "website": "fernway.test"}).json()
    assert len(r["people"]) == 3 and network.prepare({"near": 5}, NOW)["added"] == 0
    web[0].update({"/our-team": (200, ""), "/contact": (200, "")})
    assert client.post("/api/network/search", json={"company": "Quill", "website": "other.test"}).json()["people"] == []  # the first website was someone else's


def test_the_daily_limit_never_blocks_your_own_choice(web, monkeypatch, client):
    ai(monkeypatch)
    monkeypatch.setattr(network, "MAX_PER_DAY", 1)
    lead()
    for p in client.post("/api/network/search", json={"company": "Fernway"}).json()["people"][:2]:
        assert client.post(f"/api/network/{p['id']}/choose", json={"mode": "near"}).status_code == 200
    assert client.post("/api/network/linkedin", json={"name": "Joel Hart", "company": "Quill", "role": "Developer"}).status_code == 200
    assert client.post("/api/network/people", json={"mode": "near"}).status_code == 429  # what Job Radar picks is still limited


def test_someone_you_found_with_name_and_position(web, monkeypatch, client):
    asked = ai(monkeypatch)
    lead()
    new = {"name": "Joel Hart", "role": "Engineering Manager, Payments", "company": "Fernway"}
    r = client.post("/api/network/linkedin", json=new).json()
    assert r["found"] is False and "Payments" in asked[0] and '"READER": "team lead or manager"' in asked[0] and "Joel" not in asked[0]
    p = client.get("/api/network").json()["people"][0]
    assert (p["name"], p["role"]) == ("Joel Hart", "Engineering Manager, Payments")
    # an address their own website publishes is found, and says where
    r = client.post("/api/network/linkedin", json={"name": "Mira Solberg", "role": "Recruiter", "company": "Fernway"}).json()
    c = next(c for c in contacts() if c["id"] == r["id"])
    assert r["found"] and c["email"] == "mira@fernway.test" and not c["by_hand"] and c["role"] == "Recruiter" and '"READER": "recruiter"' in asked[-1]
    client.post("/api/network/linkedin", json={**new, "email": "joel@fernway.test"})
    client.post("/api/network/linkedin", json=new)  # adding them again keeps the address
    joel = [c for c in contacts() if c["name"] == "Joel Hart"]
    assert len(joel) == 1 and joel[0]["email"] == "joel@fernway.test" and joel[0]["by_hand"]
    assert client.post("/api/network/linkedin", json={"name": "Joel Hart"}).status_code == 400


def test_a_plain_letter_fits_the_reader():
    ask = {k: network._plain("near", "person", "Fernway", None, k)["email"] for k in ("lead", "recruiter", "senior")}
    assert "coffee" in ask["lead"] and "resume" in ask["recruiter"] and "Which manager" in ask["senior"]


def test_hunter_lists_people_with_a_published_address(web, monkeypatch, client):
    row = {"last_name": "Hart", "sources": [{"uri": "https://blog.test/a"}]}
    seen = []

    def ask(path, params):
        seen.append(params)
        return {"emails": [{**row, "first_name": "Joel", "value": "Joel@fernway.test", "position": "Engineering Manager"}, {**row, "first_name": "Ann", "value": "ann@fernway.test", "position": "Sales Manager"},
                           {"first_name": "Guess", "value": "guess@fernway.test", "position": "Developer", "sources": []}]}
    monkeypatch.setattr(network, "_hunter", ask)
    i = lead()
    r = client.post(f"/api/network/companies/{i}/hunter").json()
    assert [(p["name"], p["email"]) for p in r["people"]] == [("Joel Hart", "joel@fernway.test")] and r["new"] == 1
    assert seen[0]["domain"] == "fernway.test" and "seniority" not in seen[0]  # that filter costs a credit a person from January 2027
    assert client.post("/api/network/companies/9999/hunter").status_code == 404


def test_find_site_checks_that_the_page_names_the_company(monkeypatch):
    pages = {"fernway.com": "<title>fernway.com is for sale</title> Buy this domain", "fernway.ca": "<title>Fernway | Scheduling</title>", "fernway.io": "<title>Something else</title>"}
    monkeypatch.setattr(network, "_get_json", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(network, "fetch_public", lambda url, h, **_: (404, "") if url.endswith("robots.txt") else (200, pages[network.urlsplit(url).netloc]) if network.urlsplit(url).netloc in pages else (404, ""))
    assert network.find_site("Fernway Inc.") == "https://fernway.ca/" and network.find_site("Nobody Here") is None
    monkeypatch.setattr(network, "_get_json", lambda *a: {"results": {"bindings": [{"site": {"value": "http://fernway.io/en"}}]}})
    pages["fernway.io"] = "<title>Fernway</title>"
    assert network.find_site("Fernway") == "https://fernway.io/"


def test_one_person_per_company_once_you_wrote(web, monkeypatch, client):
    ai(monkeypatch)
    lead()
    network.prepare({"near": 1}, NOW)  # suggests Tomas
    r = client.post("/api/network/linkedin", json={"name": "Joel Hart", "role": "Engineering Manager", "company": "Fernway"}).json()

    def names():
        return [p["name"] for p in client.get("/api/network").json()["people"] if p["status"] == "new"]
    assert names() == ["Joel Hart", "Tomas Reyes"] or names() == ["Tomas Reyes", "Joel Hart"]
    client.post(f"/api/network/{r['id']}/status", json={"status": "sent", "channel": "email"})
    assert names() == []
    lead(name="Fernway Technologies Group")  # the same website under another name
    assert network.prepare({"near": 5}, NOW)["added"] == 0
    found = client.post("/api/network/search", json={"company": "Fernway"}).json()
    assert found["wrote"]["name"] == "Joel Hart"
    assert not next(p for p in found["people"] if p["name"] == "Tomas Reyes")["listed"]  # hidden, so it can be chosen again
    ceo = next(p for p in found["people"] if p["reader"] == "top")
    client.post(f"/api/network/{ceo['id']}/choose", json={"mode": "near"})  # your own choice is kept, with a reminder
    p = [p for p in client.get("/api/network").json()["people"] if p["status"] == "new"]
    assert [x["name"] for x in p] == ["Mira Solberg"] and p[0]["wrote"]["name"] == "Joel Hart"
    client.post(f"/api/network/{ceo['id']}/status", json={"status": "skipped"})
    client.post(f"/api/network/{r['id']}/status", json={"status": "new"})  # undo: the suggestion comes back
    assert "Tomas Reyes" in names()


def test_a_bounced_letter_does_not_close_the_company(web, monkeypatch, client):
    ai(monkeypatch)
    lead()
    network.prepare({"near": 1}, NOW)
    with db.session_scope() as s:
        s.execute(select(Contact).where(Contact.picked_on.is_(None))).scalars().first().status = "bounced"
    assert len([p for p in client.get("/api/network").json()["people"] if p["status"] == "new"]) == 1


def test_two_names_for_one_company_are_suggested_once(web, monkeypatch):
    ai(monkeypatch)
    lead()
    lead(name="Fernway Technologies Group")
    assert network.prepare({"near": 5}, NOW)["added"] == 1


LI = "https://www.linkedin.com/"


@pytest.mark.parametrize("links,want", [
    ([LI + "company/fernway-labs/"], "company/fernway-labs"), (["https://ca.linkedin.com/company/Fernway?trk=x"], "company/fernway"), ([LI + "company/12345"], "company/12345"),
    ([LI + "company/partner", LI + "company/partner", LI + "company/fernwayhq/about"], "company/fernwayhq"), ([LI + "company/partner", LI + "company/other"], ""),
    ([LI + "in/mira-s", "https://evil.test/linkedin.com/company/fernway"], ""), ([], "")])
def test_the_linkedin_page_comes_from_their_own_site(links, want):
    page = network._Page("".join(f'<a href="{x}">in</a>' for x in links))
    assert network.linkedin_page([page], "Fernway Inc.") == want


def test_structured_data_can_name_the_linkedin_page():
    page = network._Page('<script type="application/ld+json">{"sameAs":["https:\\/\\/www.linkedin.com\\/company\\/fernway"]}</script>')
    assert network.linkedin_page([page], "Fernway") == "company/fernway"


def test_every_suggestion_links_to_the_company_on_linkedin(web, monkeypatch, client):
    ai(monkeypatch)
    web[0]["/"] = (200, HOME.replace("</body>", f'<a href="{LI}company/fernway/">LinkedIn</a></body>'))
    lead()
    network.prepare({"near": 1}, NOW)
    p = client.get("/api/network").json()["people"][0]
    assert p["company_linkedin"] == LI + "company/fernway/" and p["company_page"]
    r = client.post("/api/network/search", json={"company": "Quill & Co"}).json()
    assert r["linkedin"] == LI + "search/results/companies/?keywords=Quill+%26" + r["linkedin"].split("%26")[1] and not r["linkedin_page"]
    assert not any("linkedin.com" in x for x in web[1])
