"""People and work emails from Firecrawl's data providers, with your own key. Each paid call starts with your click and has a credit limit.
What it finds joins the Network page as options: nobody is put on a list or written to until you choose them."""
from __future__ import annotations

import json
from urllib.parse import quote

import httpx
from sqlalchemy import select

from . import db, network, secrets
from .models import Contact, Lead, utcnow
from .normalize import norm_company

URL = "https://mcp.firecrawl.dev/v2/mcp"  # Firecrawl's hosted tools: the same two its Claude connector uses
MAIL_CAP = 25  # credits one email lookup may use
SENIORITY = ("manager", "senior", "head", "director", "vp", "entry")


def search_cap(limit: int) -> int:
    return limit * 2 + 10


def _call(tool: str, args: dict) -> dict:
    key = secrets.get("firecrawl_api_key")
    if not key:
        raise ValueError("This needs your own Firecrawl key: Settings → API keys → Networking.")
    try:
        r = httpx.post(URL, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}},
                       headers={"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}, timeout=150)
    except httpx.HTTPError as e:
        raise ValueError("Firecrawl didn't answer in time. Try again in a moment.") from e
    if r.status_code in (401, 403):
        raise ValueError("Firecrawl refused the key. Check it in Settings.")
    if r.status_code == 429:
        raise ValueError("Firecrawl is busy. Try again in a minute.")
    answer = None
    for line in r.text.splitlines() if r.status_code == 200 else []:  # an event stream, or plain JSON
        try:
            m = json.loads(line.removeprefix("data:").strip())
        except ValueError:
            continue
        if isinstance(m, dict) and m.get("id") == 1:
            answer = m
    if not answer or not isinstance(answer.get("result"), dict):
        raise ValueError(f"Firecrawl couldn't do this (error {r.status_code}). Try again later.")
    result = answer["result"]
    text = next((c["text"] for c in result.get("content") or [] if c.get("text")), "")
    if result.get("isError"):
        low = text.lower()
        raise ValueError("Firecrawl refused the key. Check it in Settings." if "key is invalid" in low or "revoked" in low
                         else "Your Firecrawl credits are used up." if "insufficient" in low or "credits ran out" in low else f"Firecrawl says: {text[:200]}")
    try:
        out = result.get("structuredContent") or json.loads(text)
    except ValueError as e:
        raise ValueError("Firecrawl sent an answer Job Radar can't read.") from e
    if not isinstance(out, dict):
        raise ValueError("Firecrawl sent an answer Job Radar can't read.")
    return out


def _handle(url: str | None) -> str:
    try:
        return network.profile(url or "")
    except ValueError:
        return ""


def _lead(s, name: str, dom: str, mode: str) -> Lead | None:
    """The company in your list, by name or website, else a new one that the morning's own picks leave alone."""
    site = network.website(dom) if dom else None
    norm = norm_company(name or dom)
    if not norm:
        return None
    lead = s.execute(select(Lead).where(Lead.norm_name == norm)).scalar_one_or_none()
    if lead and site and lead.website and network.domain(lead.website) != network.domain(site):
        lead = None  # another company with the same name
        norm = norm_company(dom)
        lead = s.execute(select(Lead).where(Lead.norm_name == norm)).scalar_one_or_none()
    if not lead and site:
        near = s.execute(select(Lead).where(Lead.website.contains(network.domain(site), autoescape=True))).scalars()
        lead = next((x for x in near if network.domain(x.website) == network.domain(site)), None)
    if not lead:
        lead = Lead(norm_name=norm, name=(name or dom)[:200], mode=mode, website=site, source="Added by you", reasons=[], status="skipped", note="Found with Firecrawl")
        s.add(lead)
        s.flush()
    lead.website = lead.website or site
    return lead


def _row(c: Contact, lead: Lead, done: dict) -> dict:
    w, k = network.who(c), network.reader(c.role, c.kind, c.source_url)
    label, why = network.READERS.get(k, ("Other work", "Works in another part of the company."))
    before = network.wrote(done, lead)
    return {"id": c.id, "name": w["name"], "role": c.role or "", "company": lead.name, "place": w.get("place") or "", "reader": k, "label": label, "why": why,
            "email": "" if lead.refuses else w["email"], "verified": bool(w.get("verified")), "via": w.get("via") or "", "none": bool(w.get("none")), "refuses": lead.refuses,
            "linkedin": "https://www.linkedin.com/in/" + quote(w["linkedin"], safe="") if w.get("linkedin") else "", "status": c.status,
            "listed": bool(c.picked_on) and c.status != "skipped", "wrote": before, "rank": network._seniority(c.role or "", lead.mode, c.kind, c.source_url)}


def search(company: str, position: str, city: str, seniority: str, limit: int, mode: str, cursor: str = "") -> dict:
    """People by company, position, city and level. Without a company it looks across all of them."""
    company, position, city = (" ".join(x.split()) for x in (company, position, city))
    if not company and not position:
        raise ValueError("Type a company or a position first.")
    filters: dict = {}
    home = None
    if company:
        with db.session_scope() as s:
            known = s.execute(select(Lead).where(Lead.norm_name == norm_company(company))).scalar_one_or_none()
            if known and known.status == "no":
                raise ValueError(f"Someone at {known.name} said no, so that company stays off your list.")
            home, site = (known.id, known.website) if known else (None, None)
        if not site:
            site = network.website(company) if "." in company and " " not in company else None
            site = site or network.find_site(company)
        if not site:
            raise ValueError(f"Job Radar couldn't find {company}'s website. Type the website instead, like company.com.")
        filters["company_domains"] = [network.domain(site)]
    if position:
        filters["titles"] = [t.strip() for t in position.split(",") if t.strip()][:5]
    if city:
        filters["locations"] = [city]
    if seniority:
        filters["seniority"] = [seniority]
    return _find(filters, limit, mode, home, cursor)


def at_company(lead_id: int, limit: int = 4) -> int:
    """People at one company in the positions most likely to answer. Returns the credits used: none when it was searched before."""
    with db.session_scope() as s:
        lead = s.get(Lead, lead_id)
        if lead.refuses or lead.status == "no" or not lead.website:
            return 0
        if any(network.who(c).get("finder") for c in s.execute(select(Contact).where(Contact.lead_id == lead_id)).scalars()):
            return 0
        filters, mode = {"company_domains": [network.domain(lead.website)], "titles": list(network.best_titles(lead.size))}, lead.mode
    if mode == "remote":
        return _find(filters, limit, mode, lead_id)["credits"]
    r = _find({**filters, "locations": ["Canada"]}, limit, mode, lead_id)  # someone here first
    return r["credits"] + (0 if r["people"] else _find(filters, limit, mode, lead_id)["credits"])


def _find(filters: dict, limit: int, mode: str, home: int | None, cursor: str = "") -> dict:
    r = _call("people_company_search", {"entity": "person", "filters": filters, "limit": limit, "max_credits": search_cap(limit), "objective": "Find professional contacts for a job search",
                                        **({"cursor": cursor} if cursor else {})})
    ids: list[int] = []
    with db.session_scope() as s:
        done = network.written_to(s)
        for p in r.get("results") or []:
            name = " ".join(str(p.get("name") or "").split())
            if " " not in name:
                continue
            dom = network.domain(network.website(p.get("company_domain") or "") or "") or (filters.get("company_domains") or [""])[0]
            lead = s.get(Lead, home) if home and dom == filters["company_domains"][0] else _lead(s, str(p.get("company") or ""), dom, mode)
            if not lead or lead.status == "no":
                continue
            handle = _handle(p.get("linkedin_url"))
            c = next((x for x in s.execute(select(Contact).where(Contact.lead_id == lead.id)).scalars()
                      if (w := network.who(x)) and (w["name"].lower() == name.lower() or handle and w.get("linkedin") == handle)), None)
            if not c:
                c = network._contact(lead, {"name": name, "kind": "person", "role": str(p.get("title") or "")}, mode)
                s.add(c)
            w = network.who(c)
            c.role = c.role or str(p.get("title") or "")[:120]
            c.who_enc = secrets.encrypt(json.dumps({**w, "linkedin": w.get("linkedin") or handle, "place": str(p.get("location") or "")[:80], "finder": True}))
            s.flush()
            if c.id not in ids:
                ids.append(c.id)
        rows = [_row(c, s.get(Lead, c.lead_id), done) for c in s.execute(select(Contact).where(Contact.id.in_(ids))).scalars()]
    rows.sort(key=lambda p: (bool(p["wrote"]), p["rank"], p["name"]))
    return {"people": rows, "credits": r.get("credits") or 0, "cursor": r.get("next_cursor") or ""}


def saved(limit: int = 100) -> list[dict]:
    """Everyone the finder brought in, newest first, so nothing you paid for is lost."""
    with db.session_scope() as s:
        done = network.written_to(s)
        pairs = s.execute(select(Contact, Lead).join(Lead, Lead.id == Contact.lead_id).where(Contact.kind == "person").order_by(Contact.id.desc()).limit(600)).all()
        return [_row(c, lead, done) for c, lead in pairs if network.who(c).get("finder")][:limit]


def email(contact_id: int) -> dict:
    """One person's work email. Their company's website is read first: if it says no unsolicited messages, nothing is looked up or paid for."""
    with db.session_scope() as s:
        c = s.get(Contact, contact_id)
        lead, w = s.get(Lead, c.lead_id), network.who(c)
        if network.executive(c.role) or c.status == "no" or lead.status == "no" or lead.refuses:
            raise ValueError("This contact is excluded from outreach.")
        if w["email"]:
            return {"found": True, "credits": 0, "email": w["email"]}
        if " " not in w["name"]:
            raise ValueError("This needs their full name.")
        lid, name, site, mode, unread, no = lead.id, lead.name, lead.website, lead.mode, not lead.checked_at, lead.status == "no"
        refuses = lead.refuses
    if no:
        raise ValueError(f"Someone at {name} said no, so that company stays off your list.")
    if site and unread and not refuses:
        seen = network._safe_look(name, site, mode, True)
        with db.session_scope() as s:
            lead = s.get(Lead, lid)
            if seen["state"] == "ok":
                network._learn(lead, seen)
                refuses = lead.refuses = bool(seen["refuses"])
            if lead.status != "new":  # one still waiting for the morning keeps its turn
                lead.checked_at = utcnow()
    if refuses:
        raise ValueError(f"{name}'s website says no unsolicited messages, so no email was looked up.")
    who_at = {"name": w["name"], **({"domain": network.domain(site)} if site else {"company": name})}
    if w.get("linkedin"):
        who_at["linkedin_url"] = "https://www.linkedin.com/in/" + quote(w["linkedin"], safe="")
    r = _call("people_company_enrich", {"people": [who_at], "contact_fields": ["work_email"], "profile": False, "max_credits": MAIL_CAP, "objective": "Find a work email for a job search"})
    hit = (((r.get("people") or [{}])[0].get("fields") or {}).get("work_email")) or {}
    elsewhere = bool(hit.get("value")) and hit.get("domain_match") is False
    try:
        address = "" if elsewhere else network.typed_email(str(hit.get("value") or ""))
    except ValueError:
        address = ""
    with db.session_scope() as s:
        c = s.get(Contact, contact_id)
        now = network.who(c)
        c.who_enc = secrets.encrypt(json.dumps({**now, "email": address, "by_hand": True, "via": "firecrawl", "verified": hit.get("verified") is True, "none": False} if address else {**now, "none": True}))
    return {"found": bool(address), "elsewhere": elsewhere, "verified": bool(address) and hit.get("verified") is True, "credits": r.get("credits_used") or 0, "email": address}
