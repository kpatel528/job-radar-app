"""The Network page: today's people, their drafts, and what you did with each. Nothing is sent from here."""
from __future__ import annotations

import json
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from . import cron, db, network, secrets, tasks
from .models import Contact, Lead, utcnow
from .security import web_url
from .settings_store import get_settings

router = APIRouter()


def _out(c: Contact, lead: Lead, others: list) -> dict:
    w = network.who(c)
    return {"id": c.id, "mode": c.mode, "kind": c.kind, "status": c.status, "name": w["name"], "role": c.role, "email": w["email"], "source_url": web_url(c.source_url),
            "company": lead.name, "town": lead.town, "size": lead.size, "about": lead.what, "website": web_url(lead.website), "from": lead.source, "reasons": lead.reasons or [],
            "refuses": lead.refuses, "profile": bool(w.get("linkedin")), "by_hand": bool(w.get("by_hand")),
            "linkedin": "https://www.linkedin.com/in/" + quote(w["linkedin"], safe="") if w.get("linkedin") else network.search_link(lead.name, w["name"], c.mode),
            "others": [{"name": x["name"], "role": r, "linkedin": network.search_link(lead.name, x["name"], c.mode)} for x, r in others if x["name"]],
            "message": network.draft(c, lead.name),
            "picked_on": c.picked_on, "contacted_at": c.contacted_at.isoformat() if c.contacted_at else None, "channel": c.channel}


@router.get("/api/network")
def network_page():
    now = utcnow()
    with db.session_scope() as s:
        settings = get_settings(s)
        rows = s.execute(select(Contact).where(Contact.picked_on.is_not(None), Contact.status != "skipped").order_by(Contact.picked_on.desc(), Contact.id).limit(400)).scalars().all()
        ids = {c.lead_id for c in rows}
        leads = {l.id: l for l in s.execute(select(Lead).where(Lead.id.in_(ids))).scalars()}
        rest: dict[int, list] = {}
        for c in s.execute(select(Contact).where(Contact.lead_id.in_(ids), Contact.picked_on.is_(None))).scalars():
            rest.setdefault(c.lead_id, []).append((network.who(c), c.role))
        _, marks = cron._marks(s)
        return {"people": [_out(c, leads[c.lead_id], rest.get(c.lead_id, [])) for c in rows if c.lead_id in leads],
                "companies": {m: n for m, n in s.execute(select(Lead.mode, func.count()).where(Lead.status == "new").group_by(Lead.mode)).all()},
                "found_at": marks.get("network_found"), "left_today": max(0, network.MAX_PER_DAY - network.used_today(s, now)), "limit": network.MAX_PER_DAY,
                "hunter": bool(secrets.get("hunter_api_key")), "address": settings["network"].get("address", ""), "sender": network.sender(settings)}


class Task(BaseModel):
    task_id: str | None = None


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
        c.status = body.status
        if body.status == "sent":
            c.contacted_at, c.channel = utcnow(), body.channel
        elif body.status == "new":
            c.contacted_at = c.channel = None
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
    return {"ok": True}


class NewPerson(Task):
    linkedin: str = Field(max_length=400)
    name: str = Field("", max_length=120)
    company: str = Field("", max_length=160)
    mode: str = Field("near", pattern="^(near|remote)$")
    email: str = Field("", max_length=254)


@router.post("/api/network/linkedin")
def add_from_linkedin(body: NewPerson):
    """A LinkedIn link you paste can go to Hunter (your key), never to LinkedIn."""
    try:
        return network.add_person(body.linkedin, body.name, body.company, body.mode, body.email)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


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
