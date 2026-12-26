"""Events around Toronto where you can meet people, and which of your messages get answers.

Events come from calendars published for subscribing (Luma's own iCal feeds, for the city and for single groups) and from the
City's open data (library career workshops). Each is read once a day. No page is searched and nobody is signed up: you open the
event and register yourself. Kept: the title, time, place, host and link."""
from __future__ import annotations

import html
import json
import logging
import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from math import comb
from urllib.parse import quote, urlsplit

from sqlalchemy import select

from . import db, network
from .config import TZ
from .mail import _utc
from .models import Application, Company, Contact, Event, Job, Lead, Reminder, utcnow
from .normalize import norm_company
from .security import fetch_public
from .settings_store import get_settings, update_settings

log = logging.getLogger("jobradar.events")
UA = {"User-Agent": "JobRadar/1.0 (personal job tracker)"}
ICS = "https://api2.luma.com/ics/get?entity={}&id={}"
# (id, name, every event of this group is worth showing)
FEEDS = [("discplace-Cx3JMS6vXKAbhV5", "Luma Toronto", False), ("cal-NFIKWffXs4kAUi3", "TechTO", True), ("cal-05jPeXeBQT1g9n3", "TorontoAI", True),
         ("cal-eEsb5IHwuJEW9eV", "Machine Learning Toronto", True), ("cal-ELYFzbQsh8zyeYK", "Toronto Tech", True), ("cal-DdUEFsYsDVh7osG", "Toronto Tech Week", True),
         ("cal-xWZicKgREF0HL2k", "PRAKTIKAI", False), ("cal-3FQS2i7UGOkrPzw", "Shut Up and Code", True), ("cal-wYZCgwOcJN8kiNH", "1RG", False),
         ("cal-GDsXqhRIS4Q3hN0", "Build Canada", False)]
LIBRARY = "https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action/datastore_search?resource_id=c73bbe54-3a48-4ada-8eef-a1a2864021e4&limit=300&q=%7B%22EventTypes%22%3A%22Career%22%7D"
AHEAD_DAYS, MAX_FEEDS, KM = 100, 12, 75

CAREER = re.compile(r"\b(careers?|hiring|recruit\w*|job (?:search|fair)|r[eé]sum[eé]s?|interview\w*|internships?|co-?op|new grads?|talent|mentor\w*)\b", re.I)
TECH = re.compile(r"\b(tech|software|develop(?:er|ers|ment)|engineer\w*|(?-i:\w*AI)|agents?|agentic|machine learning|(?-i:ML)|LLMs?|GPT|data|analytics|hack\w*|cod(?:e|ing)|coders?|cloud|devops|cyber\w*|security|"
                  r"python|javascript|react|robot\w*|open[- ]source|start-?ups?|founders?|builders?|product manage\w*|fintech|side projects?|demo (?:day|night)|SaaS|quantum)\b", re.I)
AWAY = re.compile(r"\b(Vancouver|Montr[eé]al|Calgary|Ottawa|Edmonton|New York|NYC|San Francisco|Seattle|Boston|Austin|London, UK|Los Angeles|Chicago|Miami)\b", re.I)


# ---------------- reading the calendars ----------------
def _plain(v: str) -> str:
    return re.sub(r"\\([,;\\])", r"\1", re.sub(r"\\[nN]", "\n", v))


def _when(v: str) -> datetime | None:
    m = re.fullmatch(r"(\d{8})(?:T(\d{6})(Z?))?", v.strip())
    if not m:
        return None
    try:
        d = datetime.strptime(m[1] + (m[2] or "090000"), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    return d.replace(tzinfo=timezone.utc if m[3] else TZ).astimezone(timezone.utc)


def read_ics(text: str) -> tuple[str, list[dict]]:
    """The calendar's name and its events."""
    text = re.sub(r"\r?\n[ \t]", "", text)
    name = re.search(r"^X-WR-CALNAME[^:\n]*:(.*)$", text, re.M)
    out = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        f = {m[1]: (m[2], m[3].strip()) for m in re.finditer(r"^([A-Z-]+)((?:;(?:\"[^\"]*\"|[^:\"\n])*)?):(.*)$", block, re.M)}
        val = lambda k, f=f: _plain(f.get(k, ("", ""))[1])  # noqa: E731
        start, about = _when(val("DTSTART")), val("DESCRIPTION")
        if not start or not val("UID") or not val("SUMMARY") or val("STATUS") == "CANCELLED":
            continue
        link = re.search(r"https://(?:luma\.com|lu\.ma)/[\w./-]+", about) or re.search(r"https://(?:luma\.com|lu\.ma)/[\w./-]+", val("LOCATION"))
        host = re.search(r'CN="?([^";:]+)', f.get("ORGANIZER", ("", ""))[0])
        hosted = re.search(r"Hosted by (.+)", about)
        geo = re.fullmatch(r"(-?[\d.]+);(-?[\d.]+)", val("GEO"))
        out.append({"uid": val("UID").split("@")[0][:120], "title": " ".join(val("SUMMARY").split())[:200], "starts": start, "ends": _when(val("DTEND")),
                    "place": "" if val("LOCATION").startswith("http") else " ".join(val("LOCATION").split())[:200], "url": link[0] if link else None,
                    "host": (host[1].strip() if host and host[1].strip() != "Luma Event" else "")[:120], "hosts": hosted[1][:300] if hosted else "", "about": about[:6000],
                    "geo": (float(geo[1]), float(geo[2])) if geo else None})
    return name[1].strip() if name else "", out


def _far(e: dict) -> bool:
    if e["geo"]:
        (a, b), (c, d) = (map(math.radians, e["geo"]), map(math.radians, (43.6532, -79.3832)))
        h = math.sin((c - a) / 2) ** 2 + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
        return 12742 * math.asin(math.sqrt(h)) > KM
    return bool(AWAY.search(f"{e['title']} {e['place']}"))


def worth(e: dict, trusted: bool) -> str | None:
    """Why this event is on the list: careers or tech, said in the title or clearly in its text. None: a social, a class, or another city."""
    if _far(e) or re.search(r"\b(teens?|kids|children)\b", e["title"], re.I):
        return None
    if CAREER.search(e["title"]):
        return "Careers"
    if TECH.search(e["title"]):
        return "Tech"
    words = Counter(w.lower() for w in TECH.findall(e["about"]))
    return "Tech" if trusted or (len(words) >= 3 and sum(words.values()) >= 4) else None


def _feed(fid: str) -> tuple[str, list[dict]]:
    status, text = fetch_public(ICS.format("discover" if fid.startswith("discplace-") else "calendar", quote(fid, safe="")), UA, timeout=20, max_bytes=4_000_000)
    if status != 200 or "BEGIN:VCALENDAR" not in text:
        raise ValueError(f"calendar answered {status}")
    return read_ics(text)


def _library() -> list[dict]:
    status, text = fetch_public(LIBRARY, UA, timeout=20, max_bytes=2_000_000)
    if status != 200:
        raise ValueError(f"library data answered {status}")
    out = []
    for r in json.loads(text)["result"]["records"]:
        title, place = " ".join((r.get("Title") or "").split()), r.get("LocationName") or ""
        if not r.get("EventID") or not r.get("StartTime") or "Adults (18" not in (r.get("Audiences") or "") or re.search(r"do not use|testing only|seniors", title, re.I) \
                or place.endswith("- Closed") or r.get("Status") == "CANCELLED" or str(r.get("IsFull")).lower() == "true":
            continue
        start, end = (datetime.fromisoformat(r[k]).replace(tzinfo=TZ).astimezone(timezone.utc) if r.get(k) else None for k in ("StartTime", "EndTime"))
        where = place if "Library" in place else f"{place} library" if place else ""
        out.append({"uid": f"tpl-{r['EventID']}"[:120], "title": title[:200], "starts": start, "ends": end, "place": f"{where}, Toronto"[:200] if where else "", "why": "Careers",
                    "url": f"https://tpl.bibliocommons.com/events/{quote(r['EventID'], safe='')}", "host": "Toronto Public Library", "hosts": ""})
    return out


def _known(s) -> dict[str, str]:
    """Companies you have applied to or written to, to point out the events they host."""
    out = {norm_company(n): "You applied here" for n in s.execute(select(Company.name).join(Job, Job.company_id == Company.id).join(Application, Application.job_id == Job.id).where(Application.applied_at.is_not(None))).scalars()}
    out |= {norm_company(n): "You wrote to them" for n in s.execute(select(Lead.name).join(Contact, Contact.lead_id == Lead.id).where(Contact.contacted_at.is_not(None))).scalars()}
    out.pop("", None)
    return out


def refresh(now: datetime | None = None) -> dict:
    """Read every calendar again. One that doesn't answer keeps its events as they were."""
    now = now or utcnow()
    with db.session_scope() as s:
        own = [(f["id"], f["name"], True) for f in get_settings(s)["network"].get("feeds") or []]
    feeds = FEEDS + [f for f in own if f[0] not in {x[0] for x in FEEDS}]
    found, answered, errors = {}, set(), {}
    with ThreadPoolExecutor(5) as ex:
        jobs = [(name, trusted, ex.submit(_feed, fid)) for fid, name, trusted in feeds] + [("Toronto Public Library", True, ex.submit(_library))]
        for name, trusted, job in jobs:
            try:
                got = job.result()
            except Exception as e:  # noqa: BLE001 - one calendar being down never stops the others
                errors[name] = type(e).__name__
                continue
            answered.add(name)
            for e in got if isinstance(got, list) else got[1]:
                why = e.get("why") or worth(e, trusted)
                if why and now - timedelta(hours=2) < e["starts"] < now + timedelta(days=AHEAD_DAYS) and e["uid"] not in found:
                    found[e["uid"]] = {**e, "why": why, "source": name}
    with db.session_scope() as s:
        known, old = _known(s), {e.uid: e for e in s.execute(select(Event)).scalars()}
        new = 0
        for uid, f in found.items():
            e = old.get(uid)
            if not e:
                e = Event(uid=uid)
                s.add(e)
                new += 1
            hosts = {norm_company(x) for x in re.split(r"\s*(?:,|&|\band\b)\s*", f"{f['hosts']},{f['host']}")} | {norm_company(f["host"])}
            e.title, e.starts_at, e.ends_at, e.place, e.url, e.host, e.why, e.source, e.gone = f["title"], f["starts"], f["ends"], f["place"], f["url"], f["host"], f["why"], f["source"], False
            e.link = next((known[h] for h in hosts if h in known), None)
        for uid, e in old.items():
            if uid not in found and _utc(e.starts_at) > now and e.source in answered:
                e.gone = True
            elif _utc(e.starts_at) < now - timedelta(days=120):
                s.delete(e)
        from .cron import _marks
        row, marks = _marks(s)
        row.value = {**marks, "events_at": now.isoformat(), "events_down": sorted(errors)}
    if errors:
        log.info("events: %s", errors)
    return {"found": len(found), "new": new, "errors": errors}


def daily(now: datetime | None = None) -> dict | None:
    """Once a morning, for accounts that use the Network page."""
    from .cron import _marks
    now = now or utcnow()
    local = now.astimezone(TZ)
    if not 6 <= local.hour < 12:
        return None
    with db.session_scope() as s:
        at = _marks(s)[1].get("events_at")
        if at and datetime.fromisoformat(at).astimezone(TZ).date() == local.date() or not (at or s.execute(select(Lead.id).limit(1)).first()):
            return None
    return refresh(now)


# ---------------- your own calendars ----------------
def add_feed(url: str) -> dict:
    """Follow a group's Luma calendar from its page link."""
    u = urlsplit(url.strip() if "://" in url else f"https://{url.strip()}")
    if (u.hostname or "").removeprefix("www.") not in ("luma.com", "lu.ma") or len(u.path) < 2:
        raise ValueError("Paste the link of a group's page on Luma, like luma.com/techto-events.")
    status, page = fetch_public(f"https://luma.com{quote(u.path, safe='/-_.')}", UA, timeout=15, max_bytes=2_000_000)
    hit = re.search(r'"calendar":\{[^{}]*?"api_id":"(cal-[A-Za-z0-9]+)"', page) if status == 200 else None
    if not hit:
        raise ValueError("There is no calendar behind that link. Open the group's own page on Luma and copy that link.")
    try:
        name = html.unescape(_feed(hit[1])[0])[:80] or "Luma group"
    except Exception as e:  # noqa: BLE001
        raise ValueError("Luma didn't answer. Try again in a minute.") from e
    with db.session_scope() as s:
        n = get_settings(s)["network"]
        own = [f for f in n.get("feeds") or [] if f["id"] != hit[1]]
        if hit[1] in {f[0] for f in FEEDS} or len(own) < len(n.get("feeds") or []):
            raise ValueError(f"{name} is already on your list.")
        if len(own) >= MAX_FEEDS:
            raise ValueError(f"{MAX_FEEDS} groups is the limit. Remove one first.")
        update_settings(s, {"network": {**n, "feeds": [*own, {"id": hit[1], "name": name}]}})
    return {"id": hit[1], "name": name}


def drop_feed(fid: str) -> None:
    with db.session_scope() as s:
        n = get_settings(s)["network"]
        gone = {f["name"] for f in n.get("feeds") or [] if f["id"] == fid}
        update_settings(s, {"network": {**n, "feeds": [f for f in n.get("feeds") or [] if f["id"] != fid]}})
        for e in s.execute(select(Event).where(Event.source.in_(gone), Event.status != "going")).scalars():
            s.delete(e)


# ---------------- events you're going to ----------------
def _ends(e: Event) -> datetime:
    return _utc(e.ends_at or e.starts_at + timedelta(hours=2))


def remind(s, now: datetime) -> None:
    """The day before at 9:00, and the morning after: write to the people you met while they remember you."""
    from .reminders import _add
    for e in s.execute(select(Event).where(Event.status == "going", Event.starts_at > now - timedelta(days=5))).scalars():
        start, stamp = _utc(e.starts_at).astimezone(TZ), f"{_utc(e.starts_at):%Y%m%d%H%M}"
        keys = {}
        if not e.gone:
            if start > now:
                keys[f"evt:{e.id}:before:{stamp}"] = (datetime.combine(start.date() - timedelta(days=1), time(9), tzinfo=TZ),
                                                      f"📅 **{e.title}** is on {start:%A} at {start:%H:%M}{', ' + e.place.split(',')[0] if e.place else ''}. Pick two people or companies to look for.")
            keys[f"evt:{e.id}:after:{stamp}"] = (datetime.combine(_ends(e).astimezone(TZ).date() + timedelta(days=1), time(10), tzinfo=TZ),
                                                 f"🤝 Who did you meet at **{e.title}**? Add them on the Network page and send a short note today.")
        for r in s.execute(select(Reminder).where(Reminder.dedup_key.like(f"evt:{e.id}:%"), Reminder.done.is_(False))).scalars():
            r.done = r.dedup_key not in keys
        for key, (due, msg) in keys.items():
            _add(s, key, None, "network", due.astimezone(timezone.utc), msg)


def mark(eid: int, status: str) -> None:
    with db.session_scope() as s:
        e = s.execute(select(Event).where(Event.id == eid)).scalar_one()
        e.status = status
        if status != "going":
            for r in s.execute(select(Reminder).where(Reminder.dedup_key.like(f"evt:{eid}:%"))).scalars():
                s.delete(r)  # so that choosing it again reminds you again
        else:
            s.flush()
            remind(s, utcnow())


def listed(s, now: datetime) -> dict:
    from .cron import _marks
    marks = _marks(s)[1]
    rows = s.execute(select(Event).where(Event.status != "hidden", Event.starts_at > now - timedelta(days=30)).order_by(Event.starts_at)).scalars().all()
    out = [{"id": e.id, "title": e.title, "starts": _utc(e.starts_at).isoformat(), "ends": _ends(e).isoformat(), "place": e.place, "url": e.url, "host": e.host, "why": e.why, "link": e.link,
            "going": e.status == "going", "gone": bool(e.gone), "past": _ends(e) < now} for e in rows if e.status == "going" or (_ends(e) > now and not e.gone)]
    return {"events": out, "at": marks.get("events_at"), "down": marks.get("events_down") or [], "own": get_settings(s)["network"].get("feeds") or [],
            "groups": [n for _, n, _ in FEEDS] + ["Toronto Public Library"]}


# ---------------- which messages get answers ----------------
SETTLE_DAYS, ENOUGH = 7, 8


def _chance(a: int, n: int, b: int, m: int) -> float:
    """Fisher's exact test, two-sided: how easily luck alone gives a gap this big between a of n and b of m."""
    k, total = a + b, comb(n + m, a + b)
    p = [comb(n, i) * comb(m, k - i) / total for i in range(max(0, k - m), min(k, n) + 1)]
    mine = comb(n, a) * comb(m, b) / total
    return sum(x for x in p if x <= mine * (1 + 1e-9))


def results(s, now: datetime) -> dict:
    """Counts of what happened to your messages. Only people who had a week to answer are compared, so new ones don't drag a group down."""
    rows = s.execute(select(Contact, Lead.name).join(Lead, Lead.id == Contact.lead_id).where(Contact.contacted_at.is_not(None), Contact.status.in_(("sent", "replied", "no", "bounced")))).all()
    seen, splits = [], {}
    for c, company in rows:
        if c.status == "bounced" or _utc(c.contacted_at) > now - timedelta(days=SETTLE_DAYS):
            continue
        w, yes = network.who(c), c.status in ("replied", "no")
        seen.append((c, yes))
        tags = [("Where they are", "Near me" if c.mode == "near" else "Remote"), ("How you wrote", "LinkedIn" if c.channel == "linkedin" else "Email"),
                ("Who you wrote to", "Someone you met" if w.get("met") else "A company inbox" if c.kind == "inbox" else "A person")]
        d = network.draft(c, company)
        text = d["note"] if c.channel == "linkedin" else d["email"]
        if c.channel != "linkedin":
            tags.append(("Length", "Under 90 words" if len(text.split()) < 90 else "90 words or more"))
        if not w.get("met"):
            asis = network.draft(c, company, own=False)
            tags.append(("Wording", "The draft as it was" if " ".join(text.split()) == " ".join(asis["note" if c.channel == "linkedin" else "email"].split()) else "Your own edits"))
        tags.append(("Day you wrote", "Monday to Wednesday" if _utc(c.contacted_at).astimezone(TZ).weekday() < 3 else "Thursday to Sunday"))
        for split, side in tags:
            t = splits.setdefault(split, {}).setdefault(side, [0, 0])
            t[0], t[1] = t[0] + yes, t[1] + 1
    out = []
    for split, sides in splits.items():
        parts = sorted(({"name": k, "replies": a, "of": n} for k, (a, n) in sides.items()), key=lambda x: -x["replies"] / x["of"])
        verdict = "Only one kind so far."
        if len(parts) > 1:
            a, b = parts[0], min(parts[1:], key=lambda x: (x["of"] < ENOUGH, x["replies"] / x["of"]))
            if min(a["of"], b["of"]) < ENOUGH:
                verdict = f"Too early to tell. Each side needs {ENOUGH} messages that are a week old."
            elif a["replies"] / a["of"] > b["replies"] / b["of"] and _chance(a["replies"], a["of"], b["replies"], b["of"]) < 0.1:
                verdict = f"{a['name']} gets more replies."
            else:
                verdict = "No clear difference yet."
        out.append({"split": split, "parts": parts, "verdict": verdict})
    count = Counter(c.status for c, _ in rows)
    late = [c for c, yes in seen if yes and (c.follow_ups or 0) > 0 and c.replied_at and c.last_sent_at and c.replied_at > c.last_sent_at]
    days = sorted((_utc(c.replied_at) - _utc(c.contacted_at)).days for c, _ in rows if c.replied_at and c.status in ("replied", "no"))
    return {"written": len(rows), "replied": count["replied"] + count["no"], "no": count["no"], "bounced": count["bounced"], "settled": len(seen), "settled_replies": sum(y for _, y in seen),
            "after_follow_up": len(late), "days": days[len(days) // 2] if days else None, "splits": out, "wait": SETTLE_DAYS}
