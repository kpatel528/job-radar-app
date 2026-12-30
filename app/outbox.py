"""Networking emails: the letter, sending it from your own Gmail, spotting the reply, and when to follow up.

Nothing here sends by itself. send() runs only from the Send button, one letter per click. The hourly pass (check_replies) opens
the mailbox read-only and looks only at mail to, from, or in a conversation with the people you wrote to.
"""
from __future__ import annotations

import email
import email.policy
import imaplib
import json
import logging
import re
import smtplib
from datetime import date, datetime, time, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, parseaddr, parsedate_to_datetime
from html import escape

from sqlalchemy import func, select

from . import mail, network, secrets
from .config import TZ
from .models import AuditLog, Contact, Lead, Reminder, utcnow

log = logging.getLogger("jobradar")
MAX_FOLLOW_UPS = 2
WAIT_DAYS = (5, 7)  # before the first follow-up, then before the second and last
WATCH_DAYS = 45  # how long a reply is looked for


class Refused(ValueError):
    """Why a letter isn't sent. Shown as it is."""


# ---------------- the letter ----------------
def _curly(text: str) -> str:
    """Typed apostrophes and quotes as a printed letter has them."""
    return re.sub(r'"([^"\n]*)"', r"“\1”", re.sub(r"(?<=\w)'(?=\w)", "’", text))


def letter(me: dict, *, name: str, role: str, company: str, subject: str, body: str, day: date | None = None) -> dict:
    """The email as a letter on a sheet, and the same words as plain text. Links are words (Portfolio, LinkedIn, GitHub), never bare
    addresses. Every style sits on the element itself, because mail programs drop style sheets. What the page shows is exactly what is sent."""
    serif, sans, navy = "font-family:Georgia,'Times New Roman',serif", "font-family:Helvetica,Arial,sans-serif", "#1b365d"
    day = day or datetime.now(TZ).date()
    address = lambda x: x if x.startswith("http") else f"https://{x}"  # noqa: E731
    links = "&nbsp;&nbsp;|&nbsp;&nbsp;".join(f'<a href="{escape(address(url))}" style="color:{navy};text-decoration:underline">{escape(label)}</a>' for label, url in me["links"])
    words = lambda t: escape(_curly(t), quote=False)  # noqa: E731
    paras = "".join(f'<p style="margin:0 0 16px;{serif};font-size:16px;line-height:26px;color:#222222">{words(t.strip()).replace(chr(10), "<br>")}</p>'
                    for t in re.split(r"\n\s*\n", body.strip()))
    to = "<br>".join(x for x in (f"<b>{escape(name)}</b>" if name else "", escape(role) if name and role else "", escape(company)) if x)
    small = f"{sans};font-size:13px;line-height:20px;color:#5a6472"
    line = f'<div style="{small};padding-top:4px">{escape(me["line"])}</div>' if me["line"] else ""
    mail_to = f'<a href="mailto:{escape(me["email"])}" style="color:#5a6472;text-decoration:none">{escape(me["email"])}</a>' if me.get("email") else ""
    contact = "".join(f'<div style="{small}">{x}</div>' for x in (mail_to, links) if x)
    place = f'{escape(me["place"])}<br>' if me["place"] else ""
    html = f"""<table class="nletter" role="presentation" width="640" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="width:100%;max-width:640px;background:#ffffff;border:1px solid #d9dde3;border-collapse:separate;border-radius:0;box-shadow:none">
<tr><td style="padding:36px 40px 0;border:0"><div style="border-bottom:2px solid {navy};padding-bottom:16px"><div style="{serif};font-size:26px;line-height:32px;color:{navy}">{escape(me["name"] or "Your name")}</div>{line}</div></td></tr>
<tr><td style="padding:24px 40px 0;border:0;{sans};font-size:13px;line-height:20px;color:#444c58">{day:%B} {day.day}, {day.year}<br><br>{to}</td></tr>
<tr><td style="padding:24px 40px 0;border:0;{sans};font-size:14px;line-height:20px;color:{navy}"><b>Re: {words(re.sub(r"^(?i:re:)[ ]*", "", subject))}</b></td></tr>
<tr><td style="padding:18px 40px 0;border:0">{paras}<p style="margin:0 0 6px;{serif};font-size:16px;line-height:26px;color:#222222">Kind regards,<br><br><b>{escape(me["name"])}</b></p>{contact}</td></tr>
<tr><td style="padding:28px 40px 30px;border:0;{sans};font-size:11px;line-height:17px;color:#6a7280">{place}{words(me["optout"])}</td></tr></table>"""
    plain = "\n".join([body.strip(), "", "Kind regards,", me["name"], *([me["email"]] if me.get("email") else []), *(f"{label}: {url}" for label, url in me["links"]), "", me["place"], me["optout"]])
    return {"letter": html, "plain": plain}


def render(c: Contact, lead: Lead, me: dict, subject: str, body: str) -> dict:
    return letter(me, name=network.who(c)["name"], role=c.role or "", company=lead.name, subject=subject, body=body)


# ---------------- follow-ups ----------------
def _last(c: Contact) -> datetime | None:
    d = c.last_sent_at or c.contacted_at
    return mail._utc(d) if d else None


def follow_up_at(c: Contact) -> datetime | None:
    """When the next follow-up is due: 9:00 on a weekday. None once they answered, or after the second one."""
    last, n = _last(c), c.follow_ups or 0
    if c.status != "sent" or not last or n >= MAX_FOLLOW_UPS:
        return None
    day = last.astimezone(TZ).date() + timedelta(days=WAIT_DAYS[n])
    day += timedelta(days=max(0, 7 - day.weekday()) if day.weekday() > 4 else 0)
    return datetime.combine(day, time(9), tzinfo=TZ).astimezone(timezone.utc)


def follow_up(c: Contact, company: str) -> dict:
    """The wording of the next follow-up: short, says nothing new about you, and easy to say no to."""
    first = (network.who(c)["name"].split() or [""])[0]
    when, first_mail = mail._utc(c.contacted_at).astimezone(TZ), network.draft(c, company)
    meet, call = "coffee" in first_mail["email"].lower(), bool(re.search(r"15[- ]minute", first_mail["email"]))  # ask again only for what the first letter asked
    if (c.follow_ups or 0) == 0:
        ask = "I'd still be glad to meet for 15 minutes near your office whenever suits you." if meet else "I'd still be glad to talk for 15 minutes whenever suits you." if call else "Mine was a short question, and a two-line answer would be plenty."
        body = f"I wrote to you on {when:%B} {when.day} and wanted to check that it reached you.\n\n{ask} If someone else is the better person to ask, a name would help me a lot."
        note = f"I wrote to you on {when:%B} {when.day}. {'Would you still have 15 minutes for a coffee?' if meet else 'Would you still have 15 minutes for a call?' if call else 'A two-line answer would be plenty.'} If someone else is better to ask, a name would help."
    else:
        body = "This is my last note, so I won't take more of your time.\n\nIf it is ever useful to talk, you have my details here. Thank you for reading."
        note = "This is my last note, so I won't take more of your time. If it is ever useful to talk, I'd be glad to. Thank you for reading."
    return {"subject": first_mail["subject"], "email": f"Dear {first or network.LEGAL.sub('', company) + ' team'},\n\n{body}", "note": f"Hi{' ' + first if first else ''}, {note}"}


def remind(s, now: datetime) -> None:
    """One reminder per follow-up. It names the company, never the person."""
    from .reminders import _add
    for c, company in s.execute(select(Contact, Lead.name).join(Lead, Lead.id == Contact.lead_id).where(Contact.status == "sent")).all():
        due = follow_up_at(c)
        if due:
            sent = _last(c).astimezone(TZ)
            _add(s, f"net:{c.id}:{c.follow_ups or 0}:{sent:%Y%m%d%H%M}", None, "network", due,
                 f"✉️ No reply from your contact at **{company}** since {sent:%b} {sent.day}. {'A short follow-up is ready' if not c.follow_ups else 'One last follow-up is ready'} on the Network page.")


def settle(s, cid: int) -> None:
    """The reminders about this person are done: they answered, you wrote again, or you let it go."""
    for r in s.execute(select(Reminder).where(Reminder.dedup_key.like(f"net:{cid}:%"), Reminder.done.is_(False))).scalars():
        r.done = True


# ---------------- sending ----------------
def me_address() -> str:
    return (secrets.get("gmail_address") or "").strip()


def sent_today(s, now: datetime) -> int:
    return s.execute(select(func.count()).select_from(Contact).where(Contact.contacted_at >= network._today_start(now))).scalar()


def _smtp():
    if not mail.configured():
        raise Refused("Connect Gmail first: Settings → API keys → Email.")
    try:
        box = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=25)
    except (OSError, smtplib.SMTPException) as e:
        raise Refused("Gmail couldn't be reached, so nothing was sent. Try again in a minute.") from e
    try:
        box.login(me_address(), re.sub(r"\s", "", secrets.get("gmail_app_password")))
    except (OSError, smtplib.SMTPException) as e:
        box.close()
        raise Refused("Gmail refused the sign-in, so nothing was sent. Check the address, and paste a new app password in Settings.") from e
    return box


def can_send() -> None:
    """Signs in to Gmail's sending server and leaves again. Sends nothing."""
    _quit(_smtp())


def _quit(box) -> None:
    try:
        box.quit()
    except (OSError, smtplib.SMTPException):  # already gone
        pass


def _deliver(to: str, subject: str, parts: dict, me: dict, answer_to: list[str] | None = None) -> bool:
    """Hand one email to Gmail. True: accepted. False: the line dropped at the last moment, so nobody knows. Raises Refused when it surely wasn't sent."""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = formataddr((me["name"], me_address())), to, subject
    m["Date"] = formatdate()  # Gmail adds the message ID; check_replies reads it from the sent copy
    if answer_to:
        m["In-Reply-To"], m["References"] = answer_to[-1], " ".join(answer_to)
    m.set_content(parts["plain"])
    m.add_alternative(f'<!DOCTYPE html><html><body style="margin:0;padding:16px 8px;background:#ffffff">{parts["letter"]}</body></html>', subtype="html")
    box = _smtp()
    try:
        box.send_message(m)
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError, smtplib.SMTPNotSupportedError) as e:
        code = getattr(e, "smtp_code", None)
        raise Refused("Gmail's daily sending limit is reached. Try again tomorrow." if code == 550 and b"limit" in (getattr(e, "smtp_error", b"") or b"")
                      else "Gmail didn't accept this address, so nothing was sent.") from e
    except (OSError, smtplib.SMTPException) as e:
        log.warning("network: sending was cut off (%s)", type(e).__name__)
        return False
    finally:
        _quit(box)
    return True


def _words(subject: str, body: str) -> tuple[str, str]:
    subject, body = " ".join(subject.split()), body.strip()
    if not subject or len(body.split()) < 8:
        raise Refused("The subject or the letter is empty.")
    if re.search(r"\[[^\]\n]{3,}\]", f"{subject} {body}"):
        raise Refused("There is still a [note to yourself] in the letter. Replace it with your own words first.")
    return subject, body


def _get(s, cid: int, lock: bool = False) -> tuple[Contact, Lead]:
    if lock:
        from .settings_store import lock_user
        lock_user(s, 3)
    q = select(Contact).where(Contact.id == cid)
    c = s.execute(q.with_for_update() if lock else q).scalar_one()
    return c, s.get(Lead, c.lead_id, with_for_update=lock)


def send_test(s, cid: int, me: dict, subject: str, body: str) -> None:
    """The same letter, to your own Gmail address. Changes nothing else."""
    subject = " ".join(subject.split()) or "Test"
    c, lead = _get(s, cid)
    if not _deliver(me_address(), f"[Test] {subject}", render(c, lead, me, subject, body), me):
        raise Refused("Gmail didn't confirm the test. Look in your inbox before you try again.")


def send_first(cid: int, me: dict, subject: str, body: str, now: datetime | None = None, *, recipient: str | None = None) -> dict:
    from . import db
    now = now or utcnow()
    subject, body = _words(subject, body)
    with db.session_scope() as s:  # claimed before sending, so a second click or tab can't send it twice
        c, lead = _get(s, cid, lock=True)
        if recipient is not None and recipient != network.who(c)["email"]:
            raise Refused("The address changed. Reload and review the new recipient.")
        w = network.who(c)
        if c.status != "new":
            raise Refused("You already wrote to this person.")
        if lead.refuses or lead.status == "no":
            raise Refused("This company doesn't want these messages.")
        if network.executive(c.role):
            raise Refused("Choose a team member instead of a CEO.")
        if network.wrote(network.written_to(s), lead):
            raise Refused("You already contacted this company.")
        if not w["email"]:
            raise Refused("There is no email address for this person yet.")
        if sent_today(s, now) >= network.MAX_PER_DAY:
            raise Refused(f"That's {network.MAX_PER_DAY} new people today, the daily limit. This one can go tomorrow.")
        for other in s.execute(select(Contact).where(Contact.id != cid, Contact.status.in_(("sent", "replied", "no")))).scalars():
            if network.who(other)["email"].lower() == w["email"].lower():
                raise Refused("You already wrote to this address, for someone else on your list.")
        parts = render(c, lead, me, subject, body)
        note = network.draft(c, lead.name)["note"]
        c.who_enc = secrets.encrypt(json.dumps({**w, "draft": {"subject": subject, "email": body, "note": note}}))
        c.status, c.channel, c.contacted_at, c.last_sent_at, c.follow_ups = "sent", "gmail", now, None, 0
    try:
        sure = _deliver(w["email"], subject, parts, me)
    except Refused:
        with db.session_scope() as s:
            c, _ = _get(s, cid)
            c.status, c.channel, c.contacted_at = "new", None, None
        raise
    with db.session_scope() as s:
        c, _ = _get(s, cid)
        if not sure:
            c.channel = "email"  # leaves "Not sent yet" open
        s.add(AuditLog(kind="network_sent", detail={"contact": cid, "sure": sure}))
    return {"ok": True, "sure": sure}


def send_follow_up(cid: int, me: dict, subject: str, body: str, now: datetime | None = None, *, recipient: str | None = None) -> dict:
    """In the same conversation as the first letter. Looks for a reply first: nobody who answered gets a reminder."""
    from . import db
    now = now or utcnow()
    subject, body = _words(subject, body)
    check_replies(now, only=cid)
    with db.session_scope() as s:
        c, lead = _get(s, cid, lock=True)
        if recipient is not None and recipient != network.who(c)["email"]:
            raise Refused("The address changed. Reload and review the new recipient.")
        w, due = network.who(c), follow_up_at(c)
        if c.status != "sent":
            raise Refused({"replied": "They already replied, so this wasn't sent.", "bounced": "The first letter didn't arrive, so this wasn't sent."}.get(c.status, "This person isn't waiting for a follow-up."))
        if not due:
            raise Refused("Two follow-ups is the limit. Leave it here.")
        if due > now:
            raise Refused(f"It's too soon. This one is due on {due.astimezone(TZ):%B %d}.")
        if lead.refuses or lead.status == "no" or network.executive(c.role) or not w["email"]:
            raise Refused("There is no address you can write to here.")
        was = (c.last_sent_at, c.follow_ups or 0)
        c.last_sent_at, c.follow_ups = now, was[1] + 1
        parts, ids = render(c, lead, me, subject, body), w.get("sent_ids") or []
    title = re.sub(r"^(?i:re:)\s*", "", subject)
    try:
        sure = _deliver(w["email"], f"Re: {title}" if ids else f"Following up: {title}", parts, me, ids)
    except Refused:
        with db.session_scope() as s:
            c, _ = _get(s, cid)
            c.last_sent_at, c.follow_ups = was
        raise
    with db.session_scope() as s:
        settle(s, cid)
        s.add(AuditLog(kind="network_sent", detail={"contact": cid, "follow_up": was[1] + 1, "sure": sure}))
    return {"ok": True, "sure": sure}


# ---------------- replies ----------------
_HEAD = "(UID X-GM-MSGID X-GM-THRID BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT DATE MESSAGE-ID AUTO-SUBMITTED PRECEDENCE X-AUTOREPLY LIST-UNSUBSCRIBE)])"
_ROBOT = re.compile(r"^(mailer-daemon|postmaster)@", re.I)
# Only a hint: you read the reply and decide.
_NO = re.compile(r"not interested|no,? thank|(?:do not|don['’]t|stop|please no) (?:contact|email|e-mail|writ|messag)|unsubscribe|remove me|rather not|take me off", re.I)
_QUOTE = re.compile(r"^\s*(?:On .{5,200}wrote:|-{2,} ?Original Message|From: .+|_{10,}|>.*)", re.M | re.S)


def _heads(box, query: str, thread: str | None = None) -> list[dict]:
    ok, found = box.uid("SEARCH", "X-GM-THRID", thread) if thread else box.uid("SEARCH", "X-GM-RAW", f'"{query}"')
    if ok != "OK":
        raise mail.MailError("Gmail's search didn't answer. It is tried again within the hour.")
    uids, out = (found[0] or b"").split()[-200:], []
    if not uids:
        return out
    for row in box.uid("FETCH", b",".join(uids).decode(), _HEAD)[1] or []:
        if not isinstance(row, tuple):
            continue
        uid, gid, thr = (re.search(p, row[0]) for p in (rb"UID (\d+)", rb"X-GM-MSGID (\d+)", rb"X-GM-THRID (\d+)"))
        h = email.message_from_bytes(row[1], policy=email.policy.default)
        try:
            at = mail._utc(parsedate_to_datetime(str(h["Date"]))).astimezone(timezone.utc)
        except (TypeError, ValueError):
            continue
        if uid and gid and thr:
            out.append({"uid": uid.group(1).decode(), "id": f"{int(gid.group(1)):x}", "thread": thr.group(1).decode(), "at": at, "mid": str(h.get("Message-ID", "")).strip(),
                        "from": parseaddr(str(h.get("From", "")))[1].lower(), "to": {a.lower() for _, a in getaddresses([str(h.get("To", "")), str(h.get("Cc", ""))])},
                        "auto": str(h.get("Auto-Submitted", "no")).lower() != "no" or bool(h.get("X-Autoreply")) or str(h.get("Precedence", "")).lower() in ("auto_reply", "bulk", "junk", "list"),
                        "list": bool(h.get("List-Unsubscribe"))})
    return out


def _body(box, uid: str) -> bytes:
    _, rows = box.uid("FETCH", uid, "(BODY.PEEK[]<0.60000>)")
    return next((r[1] for r in rows or [] if isinstance(r, tuple)), b"")


def _own_words(raw: bytes) -> str:
    """What they wrote, without your letter quoted below it (which itself says "I'd rather not")."""
    return _QUOTE.split(mail.clean(mail.parse(raw, "")["text"]), maxsplit=1)[0]


def check_replies(now: datetime | None = None, only: int | None = None) -> dict:
    """Look in Gmail for answers from the people you wrote to. Keeps that they answered and which email it is, never what it says."""
    from . import db
    now = now or utcnow()
    with db.session_scope() as s:
        q = select(Contact).where(Contact.status == "sent", Contact.contacted_at >= now - timedelta(days=WATCH_DAYS))
        waiting = {c.id: {"email": network.who(c)["email"].lower(), "since": mail._utc(c.contacted_at) - timedelta(minutes=10)}
                   for c in s.execute(q.where(Contact.id == only) if only else q.order_by(Contact.contacted_at.desc())).scalars()}
    waiting = {k: v for k, v in waiting.items() if v["email"]}
    out = {"checked": len(waiting), "replied": 0, "bounced": 0}
    if not waiting:
        return out
    found: dict[int, dict] = {}
    box = mail.connect()
    try:
        rows = list(waiting.items())
        for n in range(0, len(rows), 30):
            some = rows[n:n + 30]
            after = f"after:{min(w['since'] for _, w in some).astimezone(TZ).date() - timedelta(days=1):%Y/%m/%d}"
            sent = _heads(box, f"{after} in:sent {{{' '.join('to:' + w['email'] for _, w in some)}}}")
            direct = _heads(box, f"{after} -in:sent -in:drafts {{{' '.join('from:' + w['email'] for _, w in some)}}}")
            for cid, w in some:
                mine = sorted((h for h in sent if w["email"] in h["to"] and h["at"] >= w["since"]), key=lambda h: h["at"])
                own = {h["from"] for h in mine} | {me_address().lower()}
                hit = {h["uid"]: h for h in direct if h["from"] == w["email"] and h["at"] >= w["since"] and not h["list"]}
                for t in {h["thread"] for h in mine}:
                    hit |= {h["uid"]: h for h in _heads(box, "", thread=t) if h["from"] not in own and h["at"] >= w["since"]}
                r = found[cid] = {"sent_ids": [h["mid"] for h in mine if h["mid"]]}
                for h in sorted(hit.values(), key=lambda h: h["at"]):
                    if _ROBOT.match(h["from"]):
                        if re.search(rb"^Action:\s*failed", _body(box, h["uid"]), re.I | re.M):
                            r["bounced"] = True
                    elif not h["auto"]:  # an out-of-office message is not an answer
                        r |= {"reply": h["id"], "at": h["at"], "maybe_no": bool(_NO.search(_own_words(_body(box, h["uid"]))))}
    except (imaplib.IMAP4.error, OSError) as e:
        raise mail.MailError("Gmail stopped answering. It is tried again within the hour.") from e
    finally:
        mail.close(box)
    from .reminders import _add
    with db.session_scope() as s:
        for cid, r in found.items():
            c, lead = _get(s, cid, lock=True)
            if c.status != "sent":  # you settled it yourself meanwhile
                continue
            w = {**network.who(c), "sent_ids": r["sent_ids"]}
            if r.get("reply"):
                c.status, c.replied_at = "replied", r["at"]
                w |= {"reply": r["reply"], "maybe_no": r["maybe_no"]}
                out["replied"] += 1
                _add(s, f"netreply:{cid}:{r['reply']}", None, "network", now, f"💬 Your contact at **{lead.name}** replied. Open the Network page to read it.")
            elif r.get("bounced"):
                c.status = "bounced"
                out["bounced"] += 1
            if c.status != "sent":
                settle(s, cid)
            c.who_enc = secrets.encrypt(json.dumps(w))
    return out


def replies_due(now: datetime | None = None, force: bool = False) -> dict | None:
    """The hourly look, for accounts that wrote to someone. After a refused sign-in it waits for the next day."""
    from . import db
    from .cron import _marks
    now = now or utcnow()
    today = now.astimezone(TZ).date().isoformat()
    if not mail.configured():
        return None
    with db.session_scope() as s:
        if not force and _marks(s, read_only=True)[1].get("network_refused") == today:
            return None
    try:
        out, error = check_replies(now), None
    except mail.MailError as e:
        out, error = {"error": str(e), "login": e.login}, str(e)
    if out.get("checked") == 0:
        return None if not force else out
    with db.session_scope() as s:
        row, marks = _marks(s)
        row.value = {**marks, "network_replies": marks.get("network_replies") if error else now.isoformat(), "network_error": error,
                     "network_refused": today if out.get("login") else None}
    return out
