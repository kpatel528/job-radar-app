"""Sending networking letters, finding replies and following up. Gmail is always a stand-in: these tests can't send or read anything real."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import bank, cron, db, mail, network, outbox, reminders, secrets
from app.models import Contact, Lead, Reminder
from app.settings_store import get_settings

H = {"X-JR": "1"}
NOW = datetime(2026, 12, 28, 15, tzinfo=timezone.utc)  # a Monday morning in Toronto
WORDS = "Dear Mira,\n\nI built a study planner and would like to show you one idea for it.\n\nWould you have 15 minutes?"
ME = {"name": "Sam Ito", "line": "", "email": "sam@me.test", "links": [("Portfolio", "https://sam.test/work"), ("LinkedIn", "linkedin.com/in/sam-ito")], "place": "1 Test St", "optout": network.OPT_OUT}


class Smtp:
    sent, fail = [], None

    def __init__(self, host, port, timeout):
        assert (host, port) == ("smtp.gmail.com", 465)

    def login(self, user, password):
        if password != "abcdefghijklmnop":
            raise outbox.smtplib.SMTPAuthenticationError(535, b"secret detail")

    def send_message(self, m):
        if Smtp.fail:
            raise Smtp.fail
        Smtp.sent.append(m)

    def quit(self):
        pass

    close = quit


class Imap:
    """Gmail with a few messages: (thread, headers, body). Refuses anything but reading."""
    box = []

    def __init__(self, *a, **k):
        pass

    def login(self, u, p):
        pass

    def list(self):
        return "OK", [b'(\\HasNoChildren \\All) "/" "[Gmail]/All Mail"']

    def select(self, folder, readonly=False):
        assert readonly
        return "OK", [b"1"]

    def uid(self, cmd, *a):
        if cmd == "SEARCH":
            kind, q = a
            def hit(m):
                mine = "From: me@gmail.example" in m[1]
                if kind == "X-GM-THRID":
                    return str(m[0]) == q
                return any(f"To: {w[3:].rstrip('}')}" in m[1] for w in q.replace("{", "").replace('"', "").split() if w.startswith("to:")) if " in:sent " in q and "-in:sent" not in q else \
                    not mine and any(f"From: {w[5:].rstrip('}')}" in m[1] for w in q.replace("{", "").replace('"', "").split() if w.startswith("from:"))
            return "OK", [" ".join(str(n) for n, m in enumerate(self.box, 1) if hit(m)).encode()]
        assert cmd == "FETCH" and "PEEK" in a[1]
        out = []
        for n in a[0].split(","):
            t, head, body = self.box[int(n) - 1]
            raw = f"{head}\r\n\r\n{'' if 'HEADER' in a[1] else body}".encode()
            out += [(f"{n} (UID {n} X-GM-MSGID {100 + int(n)} X-GM-THRID {t} BODY[] {{9}}".encode(), raw), b")"]
        return "OK", out

    def logout(self):
        pass


def mailed(frm, days=1.0, thread=7, to="me@gmail.example", body="Sure, call me.", extra=""):
    when = (NOW + timedelta(days=days)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    Imap.box.append((thread, f"From: {frm}\r\nTo: {to}\r\nDate: {when}\r\nMessage-ID: <m{len(Imap.box)}@x.test>\r\nSubject: Re: Idea{extra}", body))


@pytest.fixture(autouse=True)
def gmail(monkeypatch):
    real, keys = secrets.get, {"gmail_address": "me@gmail.example", "gmail_app_password": "abcd efgh ijkl mnop"}
    monkeypatch.setattr(secrets, "get", lambda n: keys[n] if n in keys else real(n))
    monkeypatch.setattr(outbox.smtplib, "SMTP_SSL", Smtp)
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", Imap)
    monkeypatch.setattr(bank, "load", lambda: {"contact": {"name": "Sam Ito", "email": "sam@me.test"}})
    Smtp.sent, Smtp.fail, Imap.box = [], None, []
    return keys


@pytest.fixture
def client():
    from app.main import app
    return TestClient(app, base_url="https://testserver", headers=H)


def person(name="Mira Solberg", email="mira@fernway.test", company="Fernway", **kw):
    with db.session_scope() as s:
        l = Lead(name=company, norm_name=company.lower(), mode="near", reasons=[], refuses=kw.pop("refuses", False))
        s.add(l)
        s.flush()
        c = Contact(lead_id=l.id, mode="near", role=kw.pop("role", "Engineer"), picked_on="2026-12-28", message={"subject": "Idea", "email": "Hi [name],\n\nHello."},
                    who_enc=secrets.encrypt(json.dumps({"name": name, "email": email})), **kw)
        s.add(c)
        s.flush()
        return c.id


def get(cid):
    with db.session_scope() as s:
        c = s.get(Contact, cid)
        s.expunge(c)
        return c


def due_reminders(now):
    with db.session_scope() as s:
        reminders.generate(s, get_settings(s), now)
        return [r["message"] for r in reminders.due_list(s, now, 0)]


def test_send_goes_out_once_as_the_letter_you_saw(client):
    cid = person()
    payload = {"what": "first", "subject": "Idea", "email": WORDS}
    assert client.post(f"/api/network/{cid}/send", json=payload).status_code == 409
    assert client.post(f"/api/network/{cid}/send", json={**payload, "recipient": "changed@example.test"}).status_code == 400
    assert not Smtp.sent
    shown = client.post(f"/api/network/{cid}/letter", json={"subject": "Idea", "email": WORDS}).json()["letter"]
    r = client.post(f"/api/network/{cid}/send", json={"what": "first", "subject": "Idea", "email": WORDS, "recipient": "mira@fernway.test"})
    assert r.json() == {"ok": True, "sure": True}
    m = Smtp.sent[0]
    assert (m["To"], m["From"], m["Subject"]) == ("mira@fernway.test", "Sam Ito <me@gmail.example>", "Idea")
    html, plain = m.get_body(("html",)).get_content(), m.get_body(("plain",)).get_content()
    assert "".join(shown.split()) in "".join(html.split()) and "study planner" in plain and "won't write again" in plain
    c = get(cid)
    assert (c.status, c.channel) == ("sent", "gmail") and "study planner" not in c.who_enc
    assert "already wrote" in client.post(f"/api/network/{cid}/send", json={"what": "first", "subject": "Idea", "email": WORDS, "recipient": "mira@fernway.test"}).json()["detail"]
    assert client.post(f"/api/network/{cid}/status", json={"status": "new"}).status_code == 409  # it really was sent
    assert len(Smtp.sent) == 1


def test_a_test_letter_goes_only_to_you(client):
    cid = person()
    assert client.post(f"/api/network/{cid}/send", json={"what": "test", "subject": "Idea", "email": WORDS}).status_code == 200
    assert Smtp.sent[0]["To"] == "me@gmail.example" and get(cid).status == "new"


def test_what_is_never_sent():
    for cid, text, why in ((person(), WORDS + " [Add one line about you.]", "note to yourself"), (person(company="Quill", refuses=True), WORDS, "doesn't want"), (person(company="Nib", email=""), WORDS, "no email")):
        with pytest.raises(outbox.Refused, match=why):
            outbox.send_first(cid, ME, "Idea", text, NOW)
    outbox.send_first(person(company="Ovo", email="same@ovo.test"), ME, "Idea", WORDS, NOW)
    with pytest.raises(outbox.Refused, match="already wrote to this address"):
        outbox.send_first(person(company="Ovo Labs", email="Same@ovo.test"), ME, "Idea", WORDS, NOW)
    for n in range(9):
        outbox.send_first(person(company=f"Co{n}", email=f"a@co{n}.test"), ME, "Idea", WORDS, NOW)
    last = person(company="Late", email="a@late.test")
    with pytest.raises(outbox.Refused, match="daily limit"):
        outbox.send_first(last, ME, "Idea", WORDS, NOW)
    outbox.send_first(last, ME, "Idea", WORDS, NOW + timedelta(days=1))
    assert len(Smtp.sent) == 11


def test_a_failed_send_can_be_tried_again_and_an_unsure_one_is_said(gmail):
    cid = person()
    Smtp.fail = outbox.smtplib.SMTPRecipientsRefused({})
    with pytest.raises(outbox.Refused, match="nothing was sent"):
        outbox.send_first(cid, ME, "Idea", WORDS, NOW)
    assert get(cid).status == "new"
    gmail["gmail_app_password"] = "wrong"
    with pytest.raises(outbox.Refused, match="app password") as e:
        outbox.send_first(cid, ME, "Idea", WORDS, NOW)
    assert "secret" not in str(e.value) and get(cid).status == "new"
    gmail["gmail_app_password"], Smtp.fail = "abcdefghijklmnop", TimeoutError()
    assert outbox.send_first(cid, ME, "Idea", WORDS, NOW)["sure"] is False
    assert (get(cid).status, get(cid).channel) == ("sent", "email")


def test_reminds_twice_then_stops():
    cid = person()
    outbox.send_first(cid, ME, "Idea", WORDS, NOW)
    mailed("me@gmail.example", 0, to="mira@fernway.test")
    assert outbox.follow_up_at(get(cid)).isoformat() == "2027-01-04T14:00:00+00:00"  # five days on is a Saturday: Monday at 9
    assert due_reminders(NOW + timedelta(days=4)) == []
    with pytest.raises(outbox.Refused, match="too soon"):
        outbox.send_follow_up(cid, ME, "Idea", WORDS, NOW + timedelta(days=4))
    later = NOW + timedelta(days=8)
    assert len(due_reminders(later)) == 1 and "Fernway" in due_reminders(later)[0] and "Mira" not in due_reminders(later)[0]
    outbox.send_follow_up(cid, ME, "Idea", WORDS, later)
    m = Smtp.sent[1]
    assert (m["Subject"], m["In-Reply-To"]) == ("Re: Idea", "<m0@x.test>") and due_reminders(later) == []
    outbox.send_follow_up(cid, ME, "Idea", WORDS, later + timedelta(days=8))
    assert outbox.follow_up_at(get(cid)) is None and due_reminders(later + timedelta(days=30)) == []
    with pytest.raises(outbox.Refused, match="limit"):
        outbox.send_follow_up(cid, ME, "Idea", WORDS, later + timedelta(days=20))


def test_a_reply_stops_the_follow_up_even_from_a_colleague():
    cid = person()
    outbox.send_first(cid, ME, "Idea", WORDS, NOW)
    mailed("me@gmail.example", 0, to="mira@fernway.test")
    mailed("mira@fernway.test", 1, extra="\r\nAuto-Submitted: auto-replied", body="I'm away")
    assert outbox.check_replies(NOW + timedelta(days=2))["replied"] == 0  # out of office is not an answer
    due_reminders(NOW + timedelta(days=8))
    mailed("joel@fernway.test", 7, body=f"Happy to talk.\r\n\r\nOn Mon, Sam Ito wrote:\r\n> {network.OPT_OUT}")
    with pytest.raises(outbox.Refused, match="already replied"):
        outbox.send_follow_up(cid, ME, "Idea", WORDS, NOW + timedelta(days=8))
    c = get(cid)
    assert len(Smtp.sent) == 1 and c.status == "replied" and network.who(c)["maybe_no"] is False  # your own quoted line isn't a no
    assert due_reminders(NOW + timedelta(days=8)) == ["💬 Your contact at **Fernway** replied. Open the Network page to read it."]
    assert "Happy" not in c.who_enc and "Happy" not in json.dumps(network.who(c))


def test_new_conversations_newsletters_and_possible_nos():
    a, b = person(), person(company="Quill", email="info@quill.test")
    for cid in (a, b):
        outbox.send_first(cid, ME, "Idea", WORDS, NOW)
    mailed("mira@fernway.test", 1, thread=50, body="Please don't contact us again.")
    mailed("info@quill.test", 1, thread=51, extra="\r\nList-Unsubscribe: <https://quill.test/u>", body="Our news")
    mailed("info@quill.test", -3, thread=52, body="Older mail")
    assert outbox.check_replies(NOW + timedelta(days=2)) == {"checked": 2, "replied": 1, "bounced": 0}
    assert network.who(get(a))["maybe_no"] is True and get(a).status == "replied" and get(b).status == "sent"


def test_a_letter_that_did_not_arrive(client):
    cid = person()
    outbox.send_first(cid, ME, "Idea", WORDS, NOW)
    mailed("me@gmail.example", 0, to="mira@fernway.test")
    mailed("mailer-daemon@googlemail.com", 0.01, body="Action: delayed", extra="\r\nAuto-Submitted: auto-replied")
    assert outbox.check_replies(NOW + timedelta(days=1))["bounced"] == 0
    mailed("mailer-daemon@googlemail.com", 0.02, body="Action: failed\r\nStatus: 5.1.1", extra="\r\nAuto-Submitted: auto-replied")
    assert outbox.check_replies(NOW + timedelta(days=1))["bounced"] == 1 and get(cid).status == "bounced"
    assert client.post(f"/api/network/{cid}/status", json={"status": "new"}).status_code == 200
    p = client.get("/api/network").json()["people"][0]
    assert (p["status"], p["email"], p["contacted_at"]) == ("new", "", None)


def test_the_hourly_pass_only_looks(monkeypatch, client):
    monkeypatch.setattr(network, "morning", lambda now: None)
    monkeypatch.setattr(cron, "emails_due", lambda now: None)
    monkeypatch.setattr(cron, "due_run_slot", lambda *a: None)
    monkeypatch.setattr(cron, "sheets_due", lambda now: None)
    assert outbox.replies_due(NOW) is None  # nobody to look for: Gmail isn't opened
    cid = person()
    outbox.send_first(cid, ME, "Idea", WORDS, NOW)
    mailed("mira@fernway.test", 1)
    out = cron.tick(NOW + timedelta(days=9))
    assert out["replies"]["replied"] == 1 and len(Smtp.sent) == 1 and get(cid).status == "replied"
    p = client.get("/api/network").json()
    assert p["people"][0]["reply"].startswith("https://mail.google.com/mail/#all/") and p["gmail"] == "me@gmail.example" and p["replies_at"]


def test_a_refused_mailbox_is_not_hammered(monkeypatch):
    outbox.send_first(person(), ME, "Idea", WORDS, NOW)
    tries = []

    def no():
        tries.append(1)
        raise mail.MailError("Gmail refused the sign-in.", login=True)
    monkeypatch.setattr(mail, "connect", no)
    assert outbox.replies_due(NOW)["error"] and outbox.replies_due(NOW + timedelta(hours=1)) is None and len(tries) == 1
    with pytest.raises(mail.MailError):  # no look, no follow-up
        outbox.send_follow_up(1, ME, "Idea", WORDS, NOW + timedelta(days=9))
    assert len(Smtp.sent) == 1


def test_following_up_by_hand(client):
    cid = person(email="")
    client.post(f"/api/network/{cid}/status", json={"status": "sent", "channel": "linkedin"})
    f = client.get(f"/api/network/{cid}/follow-up").json()
    assert f["note"].startswith("Hi Mira, I wrote to you on") and len(f["note"]) < 300
    first = get(cid).contacted_at
    client.post(f"/api/network/{cid}/status", json={"status": "replied"})
    client.post(f"/api/network/{cid}/status", json={"status": "sent", "channel": "linkedin"})
    assert get(cid).contacted_at == first  # Undo keeps the real date
    assert client.post(f"/api/network/{cid}/follow-up", json={"action": "sent"}).status_code == 200 and get(cid).follow_ups == 1
    assert client.post(f"/api/network/{cid}/follow-up", json={"action": "stop"}).status_code == 200
    assert client.get(f"/api/network/{cid}/follow-up").status_code == 409
    with db.session_scope() as s:
        assert all(r.done for r in s.execute(select(Reminder)).scalars())


def test_the_letter_escapes_what_it_is_given():
    out = outbox.letter(ME, name="<b>x", role="", company="A&B", subject="Re: Hi", body="<script>1</script>")["letter"]
    assert "<script>" not in out and "A&amp;B" in out and "Re: Re:" not in out


def test_links_are_words_not_addresses():
    import re
    out = outbox.letter(ME, name="Mira Solberg", role="CEO", company="Fernway", subject="Idea", body="Dear Mira,\n\nI'd like to ask about \"Atlas\".")
    seen = re.sub(r"<[^>]+>", " ", out["letter"])
    assert "Portfolio" in seen and "LinkedIn" in seen and "sam.test" not in seen and "linkedin.com" not in seen and "https" not in seen
    assert 'href="https://sam.test/work"' in out["letter"] and 'href="https://linkedin.com/in/sam-ito"' in out["letter"]
    assert "I’d like to ask about “Atlas”." in seen and "Portfolio: https://sam.test/work" in out["plain"]


@pytest.mark.parametrize("ask,meets", [("Would you have 15 minutes for a coffee?", True), ("Could you point me to the right person?", False)])
def test_a_follow_up_asks_only_for_what_the_letter_asked(ask, meets):
    cid = person(contacted_at=NOW, status="sent", channel="gmail")
    with db.session_scope() as s:
        s.get(Contact, cid).message = {"subject": "Idea", "email": f"Hi [name],\n\n{ask}"}
    f = outbox.follow_up(get(cid), "Fernway")
    assert ("glad to meet" in f["email"]) is meets and ("coffee" in f["note"]) is meets
