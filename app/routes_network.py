"""The Network page: today's people, their drafts, and what you did with each. An email leaves only when you press Send."""
from __future__ import annotations

import json
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import NoResultFound

from . import cron, db, events, finder, mail, memo, network, outbox, secrets, tasks
from .models import Contact, Event, Lead, utcnow
from .normalize import norm_company
from .security import web_url
from .settings_store import get_settings

router = APIRouter()


def _out(c: Contact, lead: Lead, others: list, me: dict, done: dict) -> dict:
    w, m, due = network.who(c), network.draft(c, lead.name), outbox.follow_up_at(c)
    return {"id": c.id, "mode": c.mode, "kind": c.kind, "status": c.status, "name": w["name"], "role": c.role, "email": w["email"], "source_url": web_url(c.source_url),
            "company": lead.name, "company_linkedin": network.company_link(lead), "company_page": bool(lead.linkedin), "wrote": network.wrote(done, lead) if c.status == "new" else None, "rarely": network.reader(c.role, c.kind, c.source_url) == "top", "town": lead.town, "size": lead.size, "about": (lead.what or "").split("\n")[0], "website": web_url(lead.website), "from": lead.source, "reasons": lead.reasons or [],
            "refuses": lead.refuses, "profile": bool(w.get("linkedin")), "by_hand": bool(w.get("by_hand")), "via": w.get("via") or "", "verified": bool(w.get("verified")), "none": bool(w.get("none")),
            "linkedin": "https://www.linkedin.com/in/" + quote(w["linkedin"], safe="") if w.get("linkedin") else network.search_link(lead.name, w["name"], c.mode),
            "others": [{"name": x["name"], "role": r, "linkedin": network.search_link(lead.name, x["name"], c.mode)} for x, r in others if x["name"]],
            "message": m, **(outbox.render(c, lead, me, m["subject"], m["email"]) if c.status == "new" else {}),
            "follow_ups": c.follow_ups or 0, "due": due.isoformat() if due else None, "last_sent": outbox._last(c).isoformat() if outbox._last(c) else None,
            "reply": f"https://mail.google.com/mail/#all/{w['reply']}" if w.get("reply") else None, "maybe_no": bool(w.get("maybe_no")),
            "picked_on": c.picked_on, "contacted_at": c.contacted_at.isoformat() if c.contacted_at else None, "channel": c.channel}


@router.get("/api/network")
def network_page():
    now = utcnow()
    with db.session_scope() as s:
        memo.warm(s, settings=("app", cron.MARKS), files=("bank.yaml", "PROFILE.yaml"), keys=True)
        settings = get_settings(s)
        pairs = s.execute(select(Contact, Lead).outerjoin(Lead, Lead.id == Contact.lead_id).where(Contact.picked_on.is_not(None), Contact.status != "skipped").order_by(Contact.picked_on.desc(), Contact.id).limit(400)).all()
        rows, leads = [c for c, _ in pairs], {l.id: l for _, l in pairs if l}
        ids = {c.lead_id for c in rows}
        rest: dict[int, list] = {}
        for c in s.execute(select(Contact).where(Contact.lead_id.in_(ids), Contact.picked_on.is_(None))).scalars():
            rest.setdefault(c.lead_id, []).append((network.who(c), c.role))
        history = network.history(s)
        done = network.written_to(s, history)  # once you wrote to someone, the others Job Radar suggested there are left out
        rows = [c for c in rows if c.lead_id in leads and (c.status != "new" or (not network.executive(c.role) and not network.wrote(done, leads[c.lead_id]) and not leads[c.lead_id].refuses and leads[c.lead_id].status != "no"))]
        _, marks = cron._marks(s, read_only=True)
        me = network.sender(settings)
        picked, sent = network.today(s, now)
        return {"people": [_out(c, leads[c.lead_id], rest.get(c.lead_id, []), me, done) for c in rows],
                "companies": {m: n for m, n in s.execute(select(Lead.mode, func.count()).where(Lead.status == "new").group_by(Lead.mode)).all()},
                "found_at": marks.get("network_found"), "left_today": max(0, network.MAX_PER_DAY - picked), "limit": network.MAX_PER_DAY,
                "hunter": bool(secrets.get("hunter_api_key")), "firecrawl": bool(secrets.get("firecrawl_api_key")), "address": settings["network"].get("address", ""),
                "gmail": outbox.me_address() if mail.configured() else "", "replies_at": marks.get("network_replies"), "replies_error": marks.get("network_error"),
                "sends_left": max(0, network.MAX_PER_DAY - sent), **events.listed(s, now, marks), "results": events.results(s, now, history)}


class Task(BaseModel):
    task_id: str | None = None


@router.get("/api/network/companies")
def company_names(q: str = Query("", max_length=80)):
    """Names to suggest while you type a company."""
    q = norm_company(q)
    with db.session_scope() as s:
        rows = s.execute(select(Lead.name).where(Lead.norm_name.contains(q, autoescape=True), Lead.status != "no").order_by(Lead.norm_name.startswith(q, autoescape=True).desc(), func.length(Lead.name)).limit(8)).scalars().all() if len(q) > 1 else []
        return {"names": rows}


class Search(BaseModel):
    company: str = Field(max_length=160)
    website: str = Field("", max_length=300)
    mode: str = Field("near", pattern="^(near|remote)$")


@router.post("/api/network/search")
def search_company(body: Search):
    try:
        return network.search_company(body.company, body.website, body.mode)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/network/companies/{lead_id}/hunter")
def ask_hunter(lead_id: int):
    try:
        return network.ask_hunter(lead_id)
    except NoResultFound as e:
        raise HTTPException(404) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


class Finder(BaseModel):
    company: str = Field("", max_length=160)
    position: str = Field("", max_length=120)
    city: str = Field("", max_length=80)
    seniority: str = Field("", pattern="^(|" + "|".join(finder.SENIORITY) + ")$")
    limit: int = Field(10, ge=1, le=25)
    mode: str = Field("near", pattern="^(near|remote)$")
    cursor: str = Field("", max_length=4000)


@router.get("/api/network/finder")
def finder_saved():
    return {"people": finder.saved()}


@router.post("/api/network/finder")
def finder_search(body: Finder):
    try:
        return finder.search(body.company, body.position, body.city, body.seniority, body.limit, body.mode, body.cursor)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/network/{cid}/find-email")
def finder_email(cid: int):
    with db.session_scope() as s:
        _get(s, cid)
    try:
        return finder.email(cid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


class Choose(BaseModel):
    mode: str = Field(pattern="^(near|remote)$")


@router.post("/api/network/{cid}/choose")
def choose(cid: int, body: Choose):
    try:
        return {"id": cid, **network.choose([cid], body.mode)}
    except NoResultFound as e:
        raise HTTPException(404) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


class ChooseMany(Choose):
    ids: list[int] = Field(min_length=1, max_length=network.SUGGEST)


@router.post("/api/network/choose")
def choose_many(body: ChooseMany):
    try:
        return network.choose(body.ids, body.mode)
    except NoResultFound as e:
        raise HTTPException(404) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


class Suggest(Task):
    mode: str = Field(pattern="^(near|remote)$")


@router.post("/api/network/suggest")
def suggest(body: Suggest):
    return tasks.run(body.task_id, "network", "Suggesting people", lambda: network.suggest(body.mode))


@router.get("/api/network/suggested")
def suggested():
    return {"companies": network.suggested()}


@router.post("/api/network/leads/{lead_id}/skip")
def skip_company(lead_id: int):
    """Not this company: it isn't suggested again."""
    with db.session_scope() as s:
        lead = s.execute(select(Lead).where(Lead.id == lead_id)).scalar_one_or_none()
        if not lead:
            raise HTTPException(404)
        if lead.status == "new":
            lead.status, lead.note = "skipped", "Skipped by you"
    return {"ok": True}


@router.post("/api/network/companies")
def find_companies(body: Task):
    def go():
        r = network.find_companies()
        network.mark_found()
        return r
    return tasks.run(body.task_id, "network", "Finding companies", go)


class More(Task):
    mode: str = Field(pattern="^(near|remote)$")


@router.post("/api/network/people")
def find_people(body: More):
    with db.session_scope() as s:
        if network.used_today(s, utcnow()) >= network.MAX_PER_DAY:
            raise HTTPException(429, f"That's {network.MAX_PER_DAY} new people today, the daily limit. Write to these first; more tomorrow.")
        if not s.execute(select(Lead.id).limit(1)).first():
            raise HTTPException(400, "Find companies first.")
    return tasks.run(body.task_id, "network", "Finding people", lambda: network.prepare({body.mode: 5}))


def _get(s, cid: int) -> Contact:
    c = s.execute(select(Contact).where(Contact.id == cid)).scalar_one_or_none()
    if not c:
        raise HTTPException(404)
    return c


class Status(BaseModel):
    status: str = Field(pattern="^(new|sent|replied|no|skipped)$")
    channel: str | None = Field(None, pattern="^(email|linkedin)$")


@router.post("/api/network/{cid}/status")
def set_status(cid: int, body: Status):
    with db.session_scope() as s:
        c = _get(s, cid)
        if c.status == "no" and body.status != "no":
            raise HTTPException(409, "This person asked not to be contacted, so they stay off your list.")
        if body.status == "new" and c.channel == "gmail" and c.status != "bounced":
            raise HTTPException(409, "This letter was sent from Job Radar, so it can't be marked as not sent.")
        fresh = c.status in ("new", "skipped")
        if c.status == "bounced" and body.status == "new":  # that address doesn't exist
            c.who_enc = secrets.encrypt(json.dumps({**network.who(c), "email": "", "by_hand": False, "sent_ids": []}))
        c.status = body.status
        if body.status != "sent" or fresh:
            outbox.settle(s, cid)
        if body.status == "sent" and fresh:
            c.contacted_at, c.channel, c.last_sent_at, c.follow_ups = utcnow(), body.channel, None, 0
        elif body.status == "new":
            c.contacted_at = c.channel = c.last_sent_at = c.follow_ups = None
        elif body.status == "replied" and not c.replied_at:
            c.replied_at = utcnow()
        elif body.status == "no":
            s.get(Lead, c.lead_id).status = "no"
    return {"ok": True}


class Draft(BaseModel):
    subject: str = Field(max_length=200)
    email: str = Field(max_length=4000)
    note: str = Field(max_length=600)


@router.put("/api/network/{cid}/draft")
def save_draft(cid: int, body: Draft):
    """Your edits, encrypted with the name and address because they can contain them."""
    with db.session_scope() as s:
        c = _get(s, cid)
        c.who_enc = secrets.encrypt(json.dumps({**network.who(c), "draft": body.model_dump()}))
        return {"ok": True, **outbox.render(c, s.get(Lead, c.lead_id), network.sender(get_settings(s)), body.subject, body.email)}


class Letter(BaseModel):
    subject: str = Field(max_length=200)
    email: str = Field(max_length=4000)


@router.post("/api/network/{cid}/letter")
def show_letter(cid: int, body: Letter):
    """How these words look as a letter. Saves nothing."""
    with db.session_scope() as s:
        c = _get(s, cid)
        return outbox.render(c, s.get(Lead, c.lead_id), network.sender(get_settings(s)), body.subject, body.email)


@router.get("/api/network/{cid}/follow-up")
def next_follow_up(cid: int):
    with db.session_scope() as s:
        c = _get(s, cid)
        if not outbox.follow_up_at(c):
            raise HTTPException(409, "No follow-up is waiting for this person.")
        lead = s.get(Lead, c.lead_id)
        f = outbox.follow_up(c, lead.name)
        return {**f, **outbox.render(c, lead, network.sender(get_settings(s)), f["subject"], f["email"])}


class FollowUp(BaseModel):
    action: str = Field(pattern="^(sent|stop)$")


@router.post("/api/network/{cid}/follow-up")
def follow_up_done(cid: int, body: FollowUp):
    """You sent the follow-up yourself, or you'd rather let it go."""
    with db.session_scope() as s:
        c = _get(s, cid)
        if not outbox.follow_up_at(c):
            raise HTTPException(409, "No follow-up is waiting for this person.")
        if body.action == "sent":
            c.last_sent_at, c.follow_ups = utcnow(), (c.follow_ups or 0) + 1
        else:
            c.follow_ups = outbox.MAX_FOLLOW_UPS
        outbox.settle(s, cid)
    return {"ok": True}


class Send(Letter):
    recipient: str | None = Field(None, max_length=320)
    what: str = Field(pattern="^(first|follow-up|test)$")


@router.post("/api/network/{cid}/send")
def send(cid: int, body: Send):
    """One letter to one person from your own Gmail, because you pressed Send. A test goes only to you."""
    with db.session_scope() as s:
        _get(s, cid)
        me = network.sender(get_settings(s))
    try:
        if body.what == "test":
            with db.session_scope() as s:
                outbox.send_test(s, cid, me, body.subject, body.email)
            return {"ok": True, "sure": True}
        if not body.recipient:
            raise HTTPException(409, "Refresh and confirm the recipient before sending.")
        return (outbox.send_first if body.what == "first" else outbox.send_follow_up)(cid, me, body.subject, body.email, recipient=body.recipient)
    except (outbox.Refused, mail.MailError) as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/network/replies")
def look_for_replies():
    r = outbox.replies_due(force=True)
    if r is None:
        raise HTTPException(400, "Connect Gmail first: Settings → API keys → Email.")
    if r.get("error"):
        raise HTTPException(502, r["error"])
    return r


class NewPerson(Task):
    linkedin: str = Field("", max_length=400)
    role: str = Field("", max_length=120)
    website: str = Field("", max_length=300)
    name: str = Field("", max_length=120)
    company: str = Field("", max_length=160)
    mode: str = Field("near", pattern="^(near|remote)$")
    email: str = Field("", max_length=254)
    event: int | None = None  # you met them there


@router.post("/api/network/linkedin")
def add_from_linkedin(body: NewPerson):
    """Someone you found. A LinkedIn link you paste can go to Hunter (your key), never to LinkedIn."""
    met = ""
    if body.event:
        with db.session_scope() as s:
            met = s.execute(select(Event.title).where(Event.id == body.event)).scalar_one_or_none() or ""
    try:
        return network.add_person(body.linkedin, body.name, body.company, body.mode, body.email, met=met, role=body.role, site=body.website)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/network/events")
def read_events():
    return events.refresh()


class Mark(BaseModel):
    status: str = Field(pattern="^(new|going|hidden)$")


@router.post("/api/network/events/{eid}")
def mark_event(eid: int, body: Mark):
    try:
        events.mark(eid, body.status)
    except NoResultFound as e:
        raise HTTPException(404, "That event is no longer listed.") from e
    return {"ok": True}


class Feed(BaseModel):
    url: str = Field(max_length=400)


@router.post("/api/network/feeds")
def follow(body: Feed):
    try:
        return events.add_feed(body.url)
    except (ValueError, httpx.HTTPError) as e:
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "Luma didn't answer. Try again in a minute.") from e


@router.delete("/api/network/feeds/{fid}")
def unfollow(fid: str):
    events.drop_feed(fid)
    return {"ok": True}


class Link(BaseModel):
    linkedin: str = Field("", max_length=400)


@router.post("/api/network/{cid}/hunter")
def look_up(cid: int, body: Link):
    with db.session_scope() as s:
        _get(s, cid)
    try:
        return network.look_up(cid, body.linkedin)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


class Found(Link):
    email: str = Field("", max_length=254)


@router.put("/api/network/{cid}/email")
def save_email(cid: int, body: Found):
    with db.session_scope() as s:
        _get(s, cid)
    try:
        network.save_email(cid, body.email, body.linkedin)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


class Address(BaseModel):
    address: str = Field(max_length=200)


@router.post("/api/network/address")
def set_address(body: Address):
    from .settings_store import update_settings
    with db.session_scope() as s:
        update_settings(s, {"network": {"address": " ".join(body.address.split())}})
    return {"ok": True}
