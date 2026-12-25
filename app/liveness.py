"""Free liveness checks for jobs in the pipeline. Never closes anything itself: it asks the owner."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from .models import Application, Job
from .reminders import _add, _u
from .security import fetch_public

CLOSED_RX = re.compile(r"(no longer (available|accepting|open)|position (has been )?(filled|closed)|job (is )?(not found|closed|expired)|"
                       r"this (job|posting|position) (has )?(expired|closed|been removed)|page (you('| a)re looking for )?(can('|no)t be|was not) found)", re.I)
UA = {"User-Agent": "JobRadar/1.0 (personal job tracker; checks saved postings only)"}


def auto_checkable(url: str) -> bool:
    """LinkedIn's terms don't allow automated access, so its pages are never opened by the checker."""
    host = (urlsplit(url).hostname or "").lower()
    return not (host == "linkedin.com" or host.endswith(".linkedin.com"))


def check_url(url: str) -> str:
    try:
        status, page = fetch_public(url, UA)
    except httpx.HTTPError:
        return "error"
    if status in (404, 410):
        return "maybe_closed"
    if status >= 400:
        return "error"  # 403/429 etc.: can't tell, don't guess
    if CLOSED_RX.search(page[:200000]):
        return "maybe_closed"
    return "live"


def run_checks(s, settings, now: datetime | None = None, checker=check_url) -> dict:
    now = now or datetime.now(timezone.utc)
    lv = settings["liveness"]
    res = {"checked": 0, "maybe_closed": 0, "stale": 0}
    for a in s.execute(select(Application).where(Application.archived.is_(False),
                                                 Application.stage.in_(["Saved", "Preparing", "Ready to apply", "Applied"]))).scalars():
        j = a.job
        every = timedelta(hours=lv["active_stages_every_hours"]) if a.stage != "Applied" else timedelta(days=lv["applied_every_days"])
        if not j.apply_url or not auto_checkable(j.apply_url) or (j.last_checked_at and now - _u(j.last_checked_at) < every):
            continue
        r = checker(j.apply_url)
        j.last_checked_at, j.check_result = now, r
        res["checked"] += 1
        if r == "maybe_closed":
            res["maybe_closed"] += 1
            _add(s, f"closed?:{a.id}", a.id, "closed_check", now,
                 f"🚪 The posting for **{j.title} — {j.company.name}** looks closed. Confirm in Job Radar to move it to Closed.\n<{j.apply_url}>",
                 needs_confirm=True)
    # jobs not seen in any source for N days go stale (never auto-closed)
    cutoff = now - timedelta(days=lv["stale_after_days"])
    for j in s.execute(select(Job).where(Job.status == "open", Job.last_seen_at < cutoff)).scalars():
        j.status = "stale"
        res["stale"] += 1
    return res
