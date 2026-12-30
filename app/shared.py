"""Using the owner's API keys, and paying for it: who may, how much, what they used and what they owe.

Off for everyone until two people agree: the owner turns it on for an account with a monthly limit, and that person accepts the
prices. A person's own key always comes first and is never billed. Only services whose terms let an app serve its own users are
shared (OpenAI, Anthropic, TheirStack on a paid plan). The key itself never leaves the server.

Amounts are US dollars, as the providers charge. They come from each answer's token count and list prices, or credits returned.
A month is a calendar month in Toronto. Nothing here takes a payment: the owner is paid outside Job Radar and marks the bill paid.
"""
from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from . import db, memo, tenancy
from .config import TZ
from .models import Bill, SharedUse, User
from .settings_store import get_settings, update_settings

KEYS = {"anthropic": "anthropic_api_key", "openai": "openai_api_key", "theirstack": "theirstack_api_key"}
SERVICE = {v: k for k, v in KEYS.items()}
GRACE_DAYS = 14  # a bill unpaid for longer pauses the sharing
JOBS_PART = 0.5  # searches run by themselves twice a day, so they may use at most this part of the monthly limit
MAX_CAP = 200.0

LABELS = {"jobs": "Job postings found", "tailor": "Resumes", "cover_letter": "Cover letters", "network": "Networking letters",
          "read": "Reading and matching jobs", "other": "Other AI help"}
_TASK = {"tailor": "tailor", "tailor_rewrite": "tailor", "cover_letter": "cover_letter", "network": "network",
         "extract": "read", "explain": "read", "theirstack": "jobs"}


def month_of(now: datetime | None = None) -> str:
    return f"{(now or datetime.now(timezone.utc)).astimezone(TZ):%Y-%m}"


def money(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}${abs(cents) // 100}.{abs(cents) % 100:02d}"


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ---------------- who may use them ----------------
def terms() -> dict:
    """The owner's choices: is TheirStack included, the price of one credit, and how to pay."""
    with tenancy.acting_as(tenancy.OWNER), db.session_scope() as s:
        t = dict(get_settings(s)["share"])
    return {**t, "credit_price": max(float(t["credit_price"]), 0.0001)}


def set_terms(**new) -> None:
    with tenancy.acting_as(tenancy.OWNER), db.session_scope() as s:
        update_settings(s, {"share": new})


def state(uid: int | None = None) -> dict:
    """on: the owner allows it. ready: the person accepted this limit. late: an old bill is unpaid. active: all three are fine.
    current: they also accepted today's TheirStack price (else only the AI is shared)."""
    uid = tenancy.current() if uid is None else uid
    seen = memo.get("share", str(uid))
    if seen is not memo.MISSING:
        return seen
    out = {"on": False, "cap": 0.0, "ok": None, "ready": False, "jobs": False, "current": False, "late": False, "active": False, "owes": False}
    if uid != tenancy.OWNER:
        t = terms()
        with tenancy.acting_as(uid), db.session_scope() as s:
            u = s.get(User, uid)
            unpaid = [_aware(d) for d in s.execute(select(Bill.closed_at).where(Bill.paid_at.is_(None))).scalars()]
            out["owes"] = bool(unpaid)
            if ALLOW_LENDING and u and u.share and not u.disabled:
                ok, cap = u.share_ok or None, float(u.share_cap or 0)
                ready = bool(ok) and ok["cap"] >= cap > 0
                jobs = ready and t["theirstack"] and ok["jobs"] and ok["price"] >= t["credit_price"]
                old = datetime.now(timezone.utc) - timedelta(days=GRACE_DAYS)
                late = any(d < old for d in unpaid)
                out |= {"on": True, "cap": cap, "ok": ok, "ready": ready, "jobs": jobs, "late": late, "active": ready and not late,
                       "current": ready and (jobs or not t["theirstack"])}
    memo.put("share", str(uid), out)
    return out


# Private installation. A prior billing agreement never grants use of owner credentials.
ALLOW_LENDING = False


def lends(name: str) -> bool:
    """May this account use the owner's key called `name` right now? Its own key is looked for first (secrets.get)."""
    if not ALLOW_LENDING or tenancy.is_owner() or name not in SERVICE:
        return False
    st = state()
    return st["active"] and (st["jobs"] if name == KEYS["theirstack"] else True)


def _borrowed(provider: str | None) -> bool:
    """A call by this account with this provider is on the owner's key: the account has none of its own."""
    from . import secrets
    return not tenancy.is_owner() and provider in KEYS and not secrets.own(KEYS[provider])


# ---------------- counting and limits ----------------
def used(s, now: datetime | None = None) -> float:
    return float(s.scalar(select(func.sum(SharedUse.amount)).where(SharedUse.month == month_of(now))) or 0)


def check(s, provider: str | None, est: float) -> None:
    """Before a paid call: is there enough left of this person's monthly limit?"""
    from .budget import BudgetExceeded
    if not _borrowed(provider):
        return
    cap = state()["cap"]
    if used(s) + est > cap:
        raise BudgetExceeded(f"This would pass your ${cap:.2f} monthly limit on this site's keys. Ask the site owner to raise it, or add your own key in Settings.")


def record(s, provider: str | None, task: str, units: int, amount: float) -> None:
    if amount > 0 and _borrowed(provider):
        now = datetime.now(timezone.utc)
        s.add(SharedUse(at=now, month=month_of(now), what=_TASK.get(task, "other"), provider=provider, units=units, amount=amount))


def credits(s, now: datetime | None = None) -> int | None:
    """TheirStack credits this account may still use today, or None when the search is on its own key. The searches' part of the
    monthly limit is spread over the days that are left, so automatic searches can't use it all in the first week."""
    if not _borrowed("theirstack"):
        return None
    st, now = state(), now or datetime.now(timezone.utc)
    if not (st["active"] and st["jobs"]):
        return None  # no key at all: the source says so itself
    local = now.astimezone(TZ)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    total = func.sum(SharedUse.amount)
    month, today = (float(v or 0) for v in s.execute(select(total, total.filter(SharedUse.at >= day)).where(
        SharedUse.month == month_of(now), SharedUse.what == "jobs")).one())
    days = calendar.monthrange(local.year, local.month)[1] - local.day + 1
    left = min((st["cap"] * JOBS_PART - (month - today)) / days - today, st["cap"] - used(s, now))
    return max(0, int(left / terms()["credit_price"] + 1e-9))


def record_jobs(s, n: int) -> None:
    if n:
        record(s, "theirstack", "theirstack", n, n * terms()["credit_price"])


# ---------------- bills ----------------
def _lines(rows, cap: float) -> tuple[list[dict], int]:
    """(what, units, amount) rows as bill lines in whole cents, never adding up to more than the person agreed to."""
    lines = [{"what": w, "label": LABELS[w], "count": int(n or 0), "cents": round(float(a or 0) * 100)} for w, n, a in rows]
    lines.sort(key=lambda x: (-x["cents"], x["label"]))
    total, most = sum(x["cents"] for x in lines), round(cap * 100)
    if total > most:  # requests that were already running when the limit was reached
        lines.append({"what": "over", "label": "Over your limit, not charged", "count": 0, "cents": most - total})
        total = most
    return lines, total


def _sums(s, month: str) -> list:
    return s.execute(select(SharedUse.what, func.sum(SharedUse.units), func.sum(SharedUse.amount)).where(SharedUse.month == month).group_by(SharedUse.what)).all()


def _agreed_cap(u: User | None) -> float:
    return float(((u.share_ok if u else None) or {}).get("most") or 0)


def close_months(now: datetime | None = None) -> int:
    """Make the bill of every finished month that has none yet. An hour's wait lets requests that ran over midnight finish."""
    now = now or datetime.now(timezone.utc)
    this = month_of(now - timedelta(hours=1))
    with db.session_scope() as s:
        used_ = set(s.execute(select(SharedUse.user_id, SharedUse.month).where(SharedUse.month < this).distinct().execution_options(all_users=True)).all())
        have = set(s.execute(select(Bill.user_id, Bill.month).execution_options(all_users=True)).all())
    made = 0
    for uid, month in sorted({tuple(r) for r in used_} - {tuple(r) for r in have}):
        with tenancy.acting_as(uid):
            try:
                with db.session_scope() as s:
                    lines, cents = _lines(_sums(s, month), _agreed_cap(s.get(User, uid)))
                    # under half a cent: kept as a settled bill, so it isn't looked at again
                    s.add(Bill(month=month, lines=lines, cents=cents, closed_at=now, paid_at=None if cents else now))
                made += 1
            except IntegrityError:  # another request made it a moment ago
                pass
    return made


def bill_out(b: Bill) -> dict:
    due = _aware(b.closed_at) + timedelta(days=GRACE_DAYS)
    return {"id": b.id, "user_id": b.user_id, "month": b.month, "lines": b.lines, "cents": b.cents, "closed_at": _aware(b.closed_at).isoformat(),
            "due": due.astimezone(TZ).date().isoformat(), "late": b.paid_at is None and due < datetime.now(timezone.utc),
            "paid_at": _aware(b.paid_at).isoformat() if b.paid_at else None}


def this_month(s) -> dict:
    u = s.get(User, tenancy.current())
    lines, cents = _lines(_sums(s, month_of()), max(_agreed_cap(u), float(u.share_cap or 0)) if u else 0)
    return {"month": month_of(), "lines": lines, "cents": cents}


def leaving() -> None:
    """Before an account is deleted: what it still owes is kept for the owner (email, amount, months), and nothing else."""
    uid = tenancy.current()
    close_months()
    with db.session_scope() as s:
        u = s.get(User, uid)
        rows = [(b.month, b.cents) for b in s.execute(select(Bill).where(Bill.paid_at.is_(None)).order_by(Bill.month)).scalars()]
        now = this_month(s)
        if now["cents"] and now["month"] not in {m for m, _ in rows}:
            rows.append((now["month"], now["cents"]))
        email = u.email if u else "?"
    if rows:
        left = [*(terms().get("left") or []), {"id": uid, "email": email, "cents": sum(c for _, c in rows), "months": [m for m, _ in rows]}]
        set_terms(left=left)
