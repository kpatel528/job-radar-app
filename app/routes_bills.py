"""Using the owner's API keys: agreeing to it, what was used this month, and the monthly bills (rules in app/shared.py)."""
from __future__ import annotations

import hashlib
import html
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from . import ai_models, db, secrets, shared, tenancy
from .models import AuditLog, Bill, SharedUse, User
from .routes_extra import owner_only
from .settings_store import get_settings

router = APIRouter()
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _prices(t: dict) -> dict:
    """What a person is shown before they agree."""
    with db.session_scope() as s:
        model = get_settings(s)["tailor_model"]
    m = ai_models.BY_ID.get(model) or ai_models.BY_ID[ai_models.DEFAULT]
    return {"model": m["label"], "resume": round(sum(n / 1e6 * p for n, p in zip(ai_models.TYPICAL, m["price"], strict=True)), 3), "jobs": t["theirstack"], "credit": t["credit_price"]}


@router.get("/api/bill")
def my_bill():
    """This account's own use and bills."""
    uid = tenancy.current()
    if uid == tenancy.OWNER:
        raise HTTPException(400, "The owner's own use isn't billed.")
    shared.close_months()
    t, st = shared.terms(), shared.state()
    with db.session_scope() as s:
        bills = [shared.bill_out(b) for b in s.execute(select(Bill).order_by(Bill.month.desc())).scalars() if b.cents]
        now = shared.this_month(s)
    return {**{k: st[k] for k in ("on", "ready", "current", "late", "active", "cap")}, "agreed_at": (st["ok"] or {}).get("at"), "prices": _prices(t),
            "now": now, "bills": bills, "pay_note": t["pay_note"], "grace_days": shared.GRACE_DAYS, "jobs_part": shared.JOBS_PART}


class AgreeIn(BaseModel):
    cap: float
    jobs: bool
    credit: float


@router.post("/api/bill/agree")
def agree(body: AgreeIn):
    """The person accepts the limit and prices they were shown. Nothing is charged before this."""
    uid, t = tenancy.current(), shared.terms()
    with db.session_scope() as s:
        u = s.get(User, uid)
        if uid == tenancy.OWNER or not u or not u.share:
            raise HTTPException(403, "The site owner hasn't shared their keys with this account.")
        if (body.cap, body.jobs, body.credit) != (float(u.share_cap), t["theirstack"], t["credit_price"]):
            raise HTTPException(409, "The limit or a price has just changed. Read the new ones first.")
        u.share_ok = {"at": datetime.now(timezone.utc).isoformat(), "cap": body.cap, "most": max(body.cap, (u.share_ok or {}).get("most") or 0),
                      "jobs": body.jobs, "price": body.credit}
        s.add(AuditLog(kind="share_agreed", detail={"cap": body.cap, "jobs": body.jobs, "credit": body.credit}))
    return my_bill()


@router.post("/api/bill/stop")
def stop():
    """The person stops using the owner's keys. What they used so far is still billed."""
    with db.session_scope() as s:
        u = s.get(User, tenancy.current())
        if u and u.share_ok:
            u.share_ok = {**u.share_ok, "cap": 0}  # `most` stays: this month's bill still needs it
            s.add(AuditLog(kind="share_stopped", detail={}))
    return {"ok": True}


# ---------------- the owner ----------------
@router.get("/api/admin/bills")
def admin_bills():
    owner_only()
    shared.close_months()
    t, month, have = shared.terms(), shared.month_of(), secrets.own_status()
    with db.session_scope() as s:
        spent = dict(s.execute(select(SharedUse.user_id, func.sum(SharedUse.amount)).where(SharedUse.month == month)
                               .group_by(SharedUse.user_id).execution_options(all_users=True)).all())
        users = s.execute(select(User).where(User.id != tenancy.OWNER).order_by(User.id)).scalars().all()
        bills = s.execute(select(Bill).where(Bill.cents > 0).order_by(Bill.month.desc(), Bill.id).execution_options(all_users=True)).scalars().all()
        mail = {u.id: u.email for u in users}
        people = [{"id": u.id, "email": u.email, "disabled": u.disabled, "on": u.share, "cap": u.share_cap, "used": round(spent.get(u.id, 0), 4),
                   **{k: v for k, v in shared.state(u.id).items() if k in ("ready", "current", "late", "active")}} for u in users]
        out = [{**shared.bill_out(b), "email": mail.get(b.user_id, "?")} for b in bills]
    return {"month": month, "terms": t, "people": people, "bills": out, "keys": {p: have[k] for p, k in shared.KEYS.items()},
            "most": round(sum(p["cap"] for p in people if p["active"]), 2), "grace_days": shared.GRACE_DAYS}


class TermsIn(BaseModel):
    theirstack: bool
    credit_price: float = Field(ge=0.001, le=1, allow_inf_nan=False)
    pay_note: str = Field(default="", max_length=300)


@router.post("/api/admin/share")
def admin_terms(body: TermsIn):
    owner_only()
    shared.set_terms(theirstack=body.theirstack, credit_price=round(body.credit_price, 5), pay_note=body.pay_note.strip())
    return {"ok": True}


class ShareIn(BaseModel):
    on: bool
    cap: float = Field(default=5, ge=1, le=shared.MAX_CAP, allow_inf_nan=False)


@router.post("/api/admin/users/{uid}/share")
def admin_share(uid: int, body: ShareIn):
    owner_only()
    if uid == tenancy.OWNER:
        raise HTTPException(400, "These are already your keys.")
    with db.session_scope() as s:
        u = s.get(User, uid)
        if not u:
            raise HTTPException(404, "No such account.")
        if body.on and not shared.ALLOW_LENDING:
            raise HTTPException(403, "Each account must use its own keys.")
        u.share, u.share_cap = body.on, round(body.cap, 2)
        s.add(AuditLog(kind="share_set", detail={"for": uid, "on": body.on, "cap": u.share_cap}))
    return {"ok": True}


@router.post("/api/admin/bills/{bill_id}/paid")
def admin_paid(bill_id: int, paid: bool = True):
    """The owner says the money arrived. Job Radar never sees the payment."""
    owner_only()
    with db.session_scope() as s:
        b = s.execute(select(Bill).where(Bill.id == bill_id).execution_options(all_users=True)).scalar_one_or_none()
        if not b:
            raise HTTPException(404, "No such bill.")
        b.paid_at = datetime.now(timezone.utc) if paid else None
        s.add(AuditLog(kind="bill_paid" if paid else "bill_unpaid", detail={"bill": bill_id, "for": b.user_id}))
    return {"ok": True}


@router.post("/api/admin/bills/left/{uid}/clear")
def admin_left_clear(uid: int):
    """Forget what a deleted account owed."""
    owner_only()
    shared.set_terms(left=[x for x in shared.terms()["left"] if x["id"] != uid])
    return {"ok": True}


@router.get("/bill/{bill_id}")
def bill_page(bill_id: int):
    """One bill on a page of its own, to print or save as a PDF. For the person it belongs to, and the owner."""
    with db.session_scope() as s:
        q = select(Bill).where(Bill.id == bill_id)
        b = s.execute(q.execution_options(all_users=True) if tenancy.is_owner() else q).scalar_one_or_none()
        if not b:
            raise HTTPException(404, "No such bill.")
        u = s.get(User, b.user_id)
        email, b = u.email if u else "?", shared.bill_out(b)
    css = hashlib.sha256((WEB_DIR / "style.css").read_bytes()).hexdigest()[:10]  # static files are cached for good, by this number
    e, note = html.escape, shared.terms()["pay_note"]
    name = f"{datetime.strptime(b['month'], '%Y-%m'):%B %Y}"
    rows = "".join(f"<tr><td>{e(x['label'])}</td><td class='num'>{x['count'] or ''}{' credits' if x['what'] == 'jobs' else ''}</td><td class='num'>{shared.money(x['cents'])}</td></tr>" for x in b["lines"])
    state = f"Paid on {b['paid_at'][:10]}" if b["paid_at"] else f"Please pay by {b['due']}"
    return Response(f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Job Radar bill, {name}</title><link rel="stylesheet" href="/static/style.css?v={css}"></head><body><main class="billpage">
<h1>Job Radar, {name}</h1><p>For {e(email)}<br>Bill {b['id']}, made {b['closed_at'][:10]}</p>
<table class="tbl"><thead><tr><th>What was used</th><th class="num">Count</th><th class="num">Amount (USD)</th></tr></thead><tbody>{rows}</tbody>
<tfoot><tr><th>Total</th><th></th><th class="num">{shared.money(b['cents'])}</th></tr></tfoot></table>
<p><b>{state}</b></p>{f'<p>How to pay: {e(note)}</p>' if note and not b['paid_at'] else ''}
<p class="muted">This is your share of what the AI and job data services charge, worked out from their list prices. Nothing is added to it.</p>
</main></body></html>""", media_type="text/html", headers={"Cache-Control": "no-store"})
