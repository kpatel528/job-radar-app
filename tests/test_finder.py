# ruff: noqa: F811 - the shared fixtures are imported by name
"""The people and email finder. Every person, company and address is made up, and Firecrawl is never really asked."""
import json

import httpx
import pytest
from sqlalchemy import select

from app import db, finder, network
from app.models import Lead

from .test_network import ai, client, contacts, lead, no_guessing, web  # noqa: F401

ROW = {"name": "Joel Hart", "title": "Engineering Manager", "company": "Fernway", "company_domain": "fernway.test", "location": "Toronto, Canada", "linkedin_url": "https://www.linkedin.com/in/joel-hart-1"}


@pytest.fixture
def fire(monkeypatch):
    asked, say = [], {"people_company_search": {"results": [ROW], "credits": 1, "next_cursor": "more"},
                      "people_company_enrich": {"people": [{"fields": {"work_email": {"value": "Joel@fernway.test", "verified": True, "domain_match": True}}}], "credits_used": 9}}

    def call(tool, args):
        asked.append((tool, args))
        return say[tool]
    monkeypatch.setattr(finder, "_call", call)
    return asked, say


def find(client, **kw):
    return client.post("/api/network/finder", json={"company": "Fernway", "position": "Engineering manager", **kw})


def test_people_first_then_an_email_on_request(web, client, fire):
    asked, say = fire
    i = lead()
    say["people_company_search"]["results"] = [{**ROW, "name": "Mira Solberg", "title": "CEO", "linkedin_url": ""}, ROW, {**ROW, "name": "Joel"}]
    r = find(client, city="Toronto", limit=5).json()
    assert [p["name"] for p in r["people"]] == ["Joel Hart", "Mira Solberg"] and r["cursor"] == "more" and not r["people"][0]["email"]
    assert asked[0][1]["filters"] == {"company_domains": ["fernway.test"], "titles": ["Engineering manager"], "locations": ["Toronto"]} and asked[0][1]["max_credits"] == 20
    assert len(asked) == 1 and not any(c["picked"] for c in contacts())  # nothing looked up, nobody listed
    cid = r["people"][0]["id"]
    m = client.post(f"/api/network/{cid}/find-email").json()
    assert m == {"found": True, "elsewhere": False, "verified": True, "credits": 9, "email": "joel@fernway.test"}
    assert asked[1][1]["people"] == [{"name": "Joel Hart", "domain": "fernway.test", "linkedin_url": ROW["linkedin_url"]}] and asked[1][1]["max_credits"] == 25
    assert client.post(f"/api/network/{cid}/find-email").json()["credits"] == 0 and len(asked) == 2  # never paid for twice
    assert find(client).json()["people"][0]["email"] == "joel@fernway.test" and len(contacts()) == 2
    assert "Joel" not in contacts()[0]["raw"] and [p["name"] for p in client.get("/api/network/finder").json()["people"]] == ["Joel Hart", "Mira Solberg"]
    with db.session_scope() as s:
        assert [x.id for x in s.execute(select(Lead)).scalars()] == [i]


def test_a_company_that_wants_no_messages_costs_nothing(web, client, fire):
    web[0]["/contact"] = (200, "<p>We do not accept unsolicited emails.</p>")
    lead()
    cid = find(client).json()["people"][0]["id"]
    r = client.post(f"/api/network/{cid}/find-email")
    assert r.status_code == 400 and "no unsolicited" in r.json()["detail"] and len(fire[0]) == 1


def test_an_address_at_another_company_is_not_saved(web, client, fire):
    lead()
    cid = find(client).json()["people"][0]["id"]
    fire[1]["people_company_enrich"]["people"][0]["fields"]["work_email"]["domain_match"] = False
    r = client.post(f"/api/network/{cid}/find-email").json()
    assert not r["found"] and r["elsewhere"] and not contacts()[0]["email"]
    fire[1]["people_company_enrich"] = {"people": [{"fields": {}}], "credits_used": 0}
    assert not client.post(f"/api/network/{cid}/find-email").json()["found"]
    assert client.get("/api/network/finder").json()["people"][0]["none"]


def test_searching_everywhere_and_what_is_refused(web, client, fire, monkeypatch):
    lead(name="Closed Door", site="https://closed.test/", status="no")
    fire[1]["people_company_search"]["results"] = [ROW, {**ROW, "name": "Ann Lee", "company": "Closed Door", "company_domain": "closed.test"}, {**ROW, "name": "Bo Ray", "company": "Fernway", "company_domain": "other.test"}]
    r = find(client, company="").json()
    assert {(p["name"], p["company"]) for p in r["people"]} == {("Joel Hart", "Fernway"), ("Bo Ray", "Fernway")}
    with db.session_scope() as s:  # the same name with another website is another company, and neither joins the morning's picks
        assert {(x.website, x.status) for x in s.execute(select(Lead)).scalars()} == {("https://closed.test/", "no"), ("https://fernway.test/", "skipped"), ("https://other.test/", "skipped")}
    n = len(fire[0])
    assert find(client, company="", position="").status_code == 400 and find(client, company="Closed Door").status_code == 400 and find(client, company="Nobody Here").status_code == 400
    assert find(client, seniority="c_suite").status_code == 422 and find(client, limit=26).status_code == 422 and len(fire[0]) == n
    assert client.post("/api/network/9999/find-email").status_code == 404


def test_write_to_someone_it_found(web, client, fire, monkeypatch):
    ai(monkeypatch)
    lead()
    cid = find(client).json()["people"][0]["id"]
    client.post(f"/api/network/{cid}/find-email")
    assert client.post(f"/api/network/{cid}/choose", json={"mode": "near"}).status_code == 200
    p = next(p for p in client.get("/api/network").json()["people"] if p["id"] == cid)
    assert p["email"] == "joel@fernway.test" and p["via"] == "firecrawl" and p["verified"] and p["linkedin"].endswith("/in/joel-hart-1")


def test_reading_firecrawls_answer(monkeypatch):
    said = {}

    def post(url, json, headers, timeout):  # noqa: A002
        said.update(url=url, body=json, auth=headers["Authorization"])
        return httpx.Response(said["code"], text=said["text"])
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr("app.secrets.get", lambda n: None)
    with pytest.raises(ValueError, match="your own Firecrawl key"):
        finder._call("t", {})
    monkeypatch.setattr("app.secrets.get", lambda n: "fc-test")

    def answer(text, error=False):
        said.update(code=200, text="event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": text}], "isError": error}}) + "\n\n")
    answer('{"results": []}')
    assert finder._call("t", {"a": 1}) == {"results": []} and said["auth"] == "Bearer fc-test" and said["body"]["params"] == {"name": "t", "arguments": {"a": 1}}
    for text, error, words in (("The Firecrawl API key is invalid or revoked.", True, "refused the key"), ("Insufficient credits", True, "used up"), ("Odd", True, "Firecrawl says: Odd"), ("not json", False, "can't read")):
        answer(text, error)
        with pytest.raises(ValueError, match=words):
            finder._call("t", {})
    said.update(code=500, text="oops")
    with pytest.raises(ValueError, match="error 500"):
        finder._call("t", {})


SITE_PEOPLE = {"state": "ok", "people": [{"name": "Mira Solberg", "kind": "person", "role": "CEO", "email": "", "source_url": "https://fernway.test/team"}], "desc": "Clinic software", "refuses": False}


def test_suggests_people_in_positions_that_answer(monkeypatch, client, fire):
    asked, say = fire
    wrote = ai(monkeypatch)
    monkeypatch.setattr(network.secrets, "get", lambda k: "fc-test" if k == "firecrawl_api_key" else None)
    monkeypatch.setattr(network, "look_at", lambda name, *a: {**SITE_PEOPLE, "refuses": name == "Quill"})
    a, b = lead(size="12"), lead("Oakline", site="https://oakline.test/", size="4,000")
    lead("Quill", site="https://quill.test/")  # says no unsolicited messages: never suggested or paid for
    say["people_company_search"]["results"] = [ROW, {**ROW, "name": "Ana Brook", "title": "Software Developer", "linkedin_url": ""}, {**ROW, "name": "Lee Marsh", "title": "Chief Executive Officer", "linkedin_url": ""}]

    def call(tool, args):
        asked.append((tool, args))
        out = say[tool]
        return {**out, "results": [{**r, "company_domain": args["filters"]["company_domains"][0]} for r in out["results"]]} if tool.endswith("search") else out
    monkeypatch.setattr(finder, "_call", call)
    assert client.post("/api/network/suggest", json={"mode": "near"}).json() == {"companies": 2, "credits": 2, "note": ""}
    by = {x[1]["filters"]["company_domains"][0]: x[1] for x in asked}
    assert set(by) == {"fernway.test", "oakline.test"} and by["fernway.test"]["max_credits"] == 18 and by["fernway.test"]["filters"]["locations"] == ["Canada"]
    assert "Head of engineering" in by["fernway.test"]["filters"]["titles"] and "Campus recruiter" in by["oakline.test"]["filters"]["titles"]
    got = client.get("/api/network/suggested").json()["companies"]
    assert [[p["name"] for p in c["people"]] for c in got] == [["Joel Hart", "Ana Brook"]] * 2  # no CEO
    assert not wrote and client.get("/api/network").json()["people"] == []
    assert client.post("/api/network/suggest", json={"mode": "near"}).json()["companies"] == 0 and len(asked) == 2  # never paid for twice

    one, two = ([p["id"] for p in c["people"]] for c in got)
    assert "one person" in client.post("/api/network/choose", json={"ids": one, "mode": "near"}).json()["detail"]
    assert client.get("/api/network").json()["people"] == []
    assert client.post("/api/network/choose", json={"ids": [one[0], two[1]], "mode": "near"}).status_code == 200
    assert wrote[0].count("\"id\": ") == 2 and not any(n in w for w in wrote for n in ("Joel", "Ana"))  # both in one request, no names
    assert {p["name"] for p in client.get("/api/network").json()["people"]} == {"Joel Hart", "Ana Brook"} and client.get("/api/network/suggested").json()["companies"] == []
    assert a != b and all(p["status"] == "new" for p in client.get("/api/network").json()["people"])  # nothing sent


def test_a_company_search_includes_its_staff(monkeypatch, client, fire):
    asked, say = fire
    i = lead()
    monkeypatch.setattr(network, "look_at", lambda *a: SITE_PEOPLE)
    r = client.post("/api/network/search", json={"company": "Fernway"}).json()
    assert [p["name"] for p in r["people"]] == ["Mira Solberg"] and not asked  # no key, no search
    monkeypatch.setattr(network.secrets, "get", lambda k: "fc-test" if k == "firecrawl_api_key" else None)
    r = client.post("/api/network/search", json={"company": "Fernway"}).json()
    assert [p["name"] for p in r["people"]] == ["Joel Hart", "Mira Solberg"] and r["credits"] == 1 and r["people"][0]["linkedin"].endswith("/joel-hart-1")
    assert client.post("/api/network/search", json={"company": "Fernway"}).json()["credits"] == 0 and len(asked) == 1
    assert client.post(f"/api/network/leads/{i}/skip").status_code == 200 and client.post("/api/network/leads/999/skip").status_code == 404


def test_a_failed_staff_search_keeps_the_website_people(monkeypatch, client):
    lead()
    monkeypatch.setattr(network, "look_at", lambda *a: SITE_PEOPLE)
    monkeypatch.setattr(network.secrets, "get", lambda k: "fc-test" if k == "firecrawl_api_key" else None)

    def call(*a):
        raise ValueError("Your Firecrawl credits are used up.")
    monkeypatch.setattr(finder, "_call", call)
    r = client.post("/api/network/search", json={"company": "Fernway"}).json()
    assert r["people"] and r["staff_note"] == "Your Firecrawl credits are used up."
