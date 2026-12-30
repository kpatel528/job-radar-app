"""Spending caps. Checked BEFORE every paid call using an estimate; actual cost recorded afterwards."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select

from . import shared
from .config import TZ
from .models import BudgetEntry

PRICES = {  # USD per 1M tokens (input, output) — Anthropic published prices, Nov 2026
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-opus-5-6": (4.0, 20.0),
    "claude-opus-5-5": (4.0, 20.0),
    "gpt-6.2-sol": (2.0, 10.0),      # third-party listings; verify on OpenAI's pricing page
    "gemini-4-neon": (3.6, 18.0),    # model id + price unconfirmed; highest snapshot used to stay safe
}


class BudgetExceeded(Exception):
    pass


class NeedsConfirmation(Exception):
    pass


def estimate(model: str, tokens_in: int, tokens_out: int) -> float:
    pi, po = PRICES.get(model, (5.0, 25.0))
    return tokens_in / 1e6 * pi + tokens_out / 1e6 * po


def spent(s) -> dict:
    now = datetime.now(TZ)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    total = func.sum(BudgetEntry.amount)
    row = s.execute(select(total, total.filter(BudgetEntry.category == "ai"), total.filter(BudgetEntry.category == "data"),
                           total.filter(BudgetEntry.at >= day_start)).where(BudgetEntry.at >= month_start)).one()
    return dict(zip(("month_total", "month_ai", "month_data", "today"), (float(v or 0) for v in row), strict=True))


def check(s, settings: dict, category: str, est: float, confirmed: bool = False, provider: str | None = None) -> None:
    if est <= 0:  # on your ChatGPT plan: no money is spent
        return
    shared.check(s, provider, est)  # on the owner's key: also the monthly limit the owner set for this person
    b = settings["budget"]
    sp = spent(s)
    from . import chatgpt
    if chatgpt.on_backup() and sp["today"] + est > settings["chatgpt"]["backup_daily"]:
        raise BudgetExceeded("Today's limit for resumes made while your Mac is away is reached")
    if est > b["confirm_single_request_over"] and not confirmed:
        raise NeedsConfirmation(f"Estimated ${est:.2f} exceeds the single-request limit ${b['confirm_single_request_over']:.2f}")
    cat_cap = b["ai_monthly"] if category == "ai" else b["data_monthly"]
    cat_spent = sp["month_ai"] if category == "ai" else sp["month_data"]
    if sp["month_total"] + est > b["total_monthly"]:
        raise BudgetExceeded("Monthly total cap reached")
    if cat_spent + est > cat_cap:
        raise BudgetExceeded(f"Monthly {category} cap reached")
    if sp["today"] + est > b["daily"]:
        raise BudgetExceeded("Daily cap reached")


def record(s, category: str, amount: float, note: str, provider: str | None = None) -> None:
    """`note` starts with the task, then a colon. `provider`: whose key was used, so a shared one goes on the person's bill."""
    if amount > 0:
        s.add(BudgetEntry(category=category, amount=amount, note=note))
        shared.record(s, provider, note.split(":")[0], 1, amount)


def status(s, settings: dict) -> dict:
    b = settings["budget"]
    sp = spent(s)
    pct = lambda a, c: round(100 * a / c, 1) if c else 0  # noqa: E731
    return {**{k: round(v, 4) for k, v in sp.items()}, "caps": b,
            "pct_total": pct(sp["month_total"], b["total_monthly"]), "pct_ai": pct(sp["month_ai"], b["ai_monthly"]),
            "pct_data": pct(sp["month_data"], b["data_monthly"]), "pct_today": pct(sp["today"], b["daily"])}
