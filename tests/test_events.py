"""Events and results on the Network page. Calendars are invented here; nothing is fetched."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, events, network, outbox, reminders, secrets
from app.models import Contact, Event, Lead, Reminder
from app.settings_store import get_settings

NOW = datetime(2027, 1, 4, 13, tzinfo=timezone.utc)  # Monday, 8:00 in Toronto


def item(uid, title, start="20270112T230000Z", about="", extra="", place="1 Test St, Toronto, ON"):
    return f"BEGIN:VEVENT\r\nDTSTART:{start}\r\nUID:{uid}@events.lu.ma\r\nORGANIZER;CN=\"Quill, Labs\":MAILTO:x@y.test\r\nSUMMARY:{title}\r\nDESCRIPTION:Info at: https://luma.com/{uid}\\n\\n{about}\r\nLOCATION:{place}\r\n{extra}END:VEVENT\r\n"


def cal(*items, name="Group"):
    return f"BEGIN:VCALENDAR\r\nX-WR-CALNAME:{name}\r\n{''.join(items)}END:VCALENDAR\r\n"


@pytest.fixture
def web(monkeypatch):
    pages = {"discover": cal(), "calendar": cal(), "library": []}

    def get(url, headers, timeout=20, max_bytes=0, **k):
        if "opendata" in url:
            return 200, json.dumps({"result": {"records": pages["library"]}})
        if "/ics/" in url:
            v = pages["discover" if "entity=discover" in url else "calendar"]
            return (200, v) if v else (503, "")
        return pages.get(url, (404, ""))
    monkeypatch.setattr(events, "fetch_public", get)
    return pages


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app, base_url="https://testserver", headers={"X-JR": "1"})


def shown(now=NOW):
    with db.session_scope() as s:
        return events.listed(s, now, {})["events"]


def test_reads_a_calendar_with_folded_lines_and_escapes():
    name, got = events.read_ics(cal(item("evt-1", "Data\\, coffee and a very lo\r\n ng title", about="Hosted by Quill & Fernway")))
    e = got[0]
    assert (name, e["title"], e["url"], e["host"]) == ("Group", "Data, coffee and a very long title", "https://luma.com/evt-1", "Quill, Labs")
    assert e["starts"] == datetime(2027, 1, 12, 23, tzinfo=timezone.utc) and e["hosts"] == "Quill & Fernway"


@pytest.mark.parametrize("title,about,extra,why", [
    ("Toronto AI Hackathon", "", "", "Tech"), ("An Evening with EliseAI", "", "", "Tech"), ("Resume clinic and hiring mixer", "", "", "Careers"),
    ("Christmas Potluck", "a tech friend may come", "", None), ("Thai cooking night", "", "", None), ("Coding for kids", "", "", None),
    ("Launch Night", "software engineers, founders and AI builders share data tools", "", "Tech"),
    ("AI Night", "", "GEO:49.28;-123.12\r\n", None), ("AI Tinkerers Seattle", "", "", None)])
def test_only_tech_and_career_events_near_toronto(web, title, about, extra, why):
    web["discover"] = cal(item("evt-1", title, about=about, extra=extra))
    events.refresh(NOW)
    assert [e["why"] for e in shown()] == ([why] if why else [])


def test_the_library_adds_career_workshops_for_adults_only(web):
    row = {"EventID": "a1", "Title": "Interview skills", "StartTime": "2027-01-20T14:00:00", "EndTime": "2027-01-20T15:00:00", "LocationName": "Malvern", "Audiences": "Adults (18+)", "Status": "ACTIVE", "IsFull": "False"}
    web["library"] = [row, {**row, "EventID": "a2", "Audiences": "Teens (13-17)"}, {**row, "EventID": "a3", "LocationName": "Malvern - Closed"}, {**row, "EventID": "a4", "IsFull": "True"}, {**row, "EventID": "a5", "Title": "DO NOT USE - Testing"}]
    events.refresh(NOW)
    e, = shown()
    assert (e["starts"], e["place"], e["url"]) == ("2027-01-20T19:00:00+00:00", "Malvern library, Toronto", "https://tpl.bibliocommons.com/events/a1")


def test_going_reminds_before_and_after_and_follows_a_new_date(web, client):
    web["discover"] = cal(item("evt-1", "AI Night"))
    events.refresh(NOW)
    eid = shown()[0]["id"]

    def open_ones():
        with db.session_scope() as s:
            reminders.generate(s, get_settings(s), NOW)
            return sorted((r.due_at.replace(tzinfo=timezone.utc).isoformat(), r.message[:1]) for r in s.execute(select(Reminder).where(Reminder.done.is_(False))).scalars())
    assert open_ones() == []
    events.mark(eid, "going")
    assert [d for d, _ in open_ones()] == ["2027-01-11T14:00:00+00:00", "2027-01-13T15:00:00+00:00"]
    web["discover"] = cal(item("evt-1", "AI Night", start="20270119T230000Z"))
    events.refresh(NOW)
    assert [d for d, _ in open_ones()] == ["2027-01-18T14:00:00+00:00", "2027-01-20T15:00:00+00:00"]
    web["discover"] = cal()
    events.refresh(NOW)
    assert open_ones() == [] and shown()[0]["gone"] is True  # it was taken down: said on the page, no reminder
    assert client.post(f"/api/network/events/{eid}", json={"status": "new"}).status_code == 200 and shown() == []
    assert client.post("/api/network/events/999", json={"status": "going"}).status_code == 404


def test_a_calendar_that_is_down_keeps_its_events(web):
    web["discover"] = cal(item("evt-1", "AI Night"))
    events.refresh(NOW)
    web["discover"] = None
    assert events.refresh(NOW)["errors"] == {"Luma Toronto": "ValueError"} and len(shown()) == 1


def test_read_once_a_morning_and_only_for_people_who_use_the_page(web):
    assert events.daily(NOW) is None
    with db.session_scope() as s:
        s.add(Lead(name="Quill", norm_name="quill", reasons=[]))
    assert events.daily(NOW)["found"] == 0 and events.daily(NOW + timedelta(hours=1)) is None
    assert events.daily(NOW + timedelta(hours=9)) is None and events.daily(NOW + timedelta(days=1)) is not None


def test_follow_a_group(web, client):
    web["https://luma.com/quill"] = (200, '<script>{"calendar":{"access":"x","api_id":"cal-Quill1234567"}}</script>')
    web["calendar"] = cal(item("evt-9", "Monthly social"), name="Quill &amp; Co")
    assert client.post("/api/network/feeds", json={"url": "luma.com/quill"}).json() == {"id": "cal-Quill1234567", "name": "Quill & Co"}
    assert "already" in client.post("/api/network/feeds", json={"url": "https://lu.ma/quill"}).json()["detail"]
    for bad in ("https://evil.test/quill", "https://luma.com.evil.test/quill", "luma.com", "file:///etc/passwd"):
        assert client.post("/api/network/feeds", json={"url": bad}).status_code == 400
    client.post("/api/network/address", json={"address": "1 Test St"})
    assert [f["id"] for f in client.get("/api/network").json()["own"]] == ["cal-Quill1234567"]  # saving the address keeps it
    client.delete("/api/network/feeds/cal-Quill1234567")
    assert client.get("/api/network").json()["own"] == []


def test_points_out_a_company_you_wrote_to(web):
    person("Quill", "sent", 3)
    web["discover"] = cal(item("evt-1", "AI Night", about="Hosted by Quill & Sam"))
    events.refresh(NOW)
    assert shown()[0]["link"] == "You wrote to them"


def test_someone_you_met_gets_a_note_you_finish_yourself(web, client, monkeypatch):
    monkeypatch.setattr(network, "write_messages", lambda ids: pytest.fail("no AI for someone you met"))
    web["discover"] = cal(item("evt-1", "AI Night"))
    events.refresh(NOW)
    r = client.post("/api/network/linkedin", json={"linkedin": "linkedin.com/in/mira-s", "name": "Mira Solberg", "company": "Fernway", "email": "mira@fernway.test", "event": shown()[0]["id"]})
    p, = client.get("/api/network").json()["people"]
    assert p["id"] == r.json()["id"] and "good to meet you at AI Night" in p["message"]["email"] and "Dear Mira" in p["letter"] and not p["by_hand"]
    with pytest.raises(outbox.Refused, match="note to yourself"):
        outbox.send_first(p["id"], {}, p["message"]["subject"], p["message"]["email"], NOW)


def person(company, status, days, mode="near", **kw):
    with db.session_scope() as s:
        l = Lead(name=company, norm_name=company.lower(), mode=mode, reasons=[])
        s.add(l)
        s.flush()
        s.add(Contact(lead_id=l.id, mode=mode, status=status, channel="gmail", contacted_at=NOW - timedelta(days=days), message={"subject": "Idea", "email": "Hi [name],\n\nHello."},
                      who_enc=secrets.encrypt(json.dumps({"name": "Mira Solberg", "email": "m@x.test", **kw.pop("who", {})})), **kw))


def res():
    with db.session_scope() as s:
        return events.results(s, NOW)


def test_results_say_when_it_is_too_early_and_when_it_is_clear():
    assert res()["written"] == 0
    person("New Co", "sent", 2)
    person("Gone Co", "bounced", 20)
    assert (res()["written"], res()["settled"], res()["bounced"], res()["splits"]) == (2, 0, 1, [])
    for n in range(8):
        person(f"Near {n}", "replied" if n < 6 else "sent", 20)
    person("Far 0", "no", 20, mode="remote")
    split = next(x for x in res()["splits"] if x["split"] == "Where they are")
    assert split["verdict"].startswith("Too early")
    for n in range(1, 12):
        person(f"Far {n}", "sent", 20, mode="remote")
    r = res()
    split = next(x for x in r["splits"] if x["split"] == "Where they are")
    assert split["parts"] == [{"name": "Near me", "replies": 6, "of": 8}, {"name": "Remote", "replies": 1, "of": 12}] and split["verdict"] == "Near me gets more replies."
    assert (r["replied"], r["no"], r["settled"], r["settled_replies"]) == (7, 1, 20, 7)
    assert "Mira" not in json.dumps(r)


def test_edits_and_follow_ups_are_counted():
    person("A", "replied", 20, follow_ups=1, last_sent_at=NOW - timedelta(days=12), replied_at=NOW - timedelta(days=10))
    person("B", "sent", 20, who={"draft": {"subject": "Idea", "email": "Dear Mira,\n\nMy own words.", "note": ""}})
    person("C", "sent", 20, who={"draft": {"subject": "Idea", "email": "Dear Mira,\n\nHello.", "note": ""}})  # sent as it was
    r = res()
    words = next(x for x in r["splits"] if x["split"] == "Wording")["parts"]
    assert {p["name"]: p["of"] for p in words} == {"The draft as it was": 2, "Your own edits": 1} and r["after_follow_up"] == 1 and r["days"] == 10


def test_chance_matches_known_values():
    assert round(events._chance(3, 4, 1, 4), 4) == 0.4857 and events._chance(10, 10, 0, 10) < 0.0001


def test_events_stay_with_their_account(web):
    web["discover"] = cal(item("evt-1", "AI Night"))
    events.refresh(NOW)
    with db.session_scope() as s:
        assert {e.user_id for e in s.execute(select(Event)).scalars()} == {1}
