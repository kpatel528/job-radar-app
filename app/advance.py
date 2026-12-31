"""Resumes made in advance, on the server, so they are ready even when your computer is off.

After each hourly tick: the new jobs in your apply list that have no resume yet (see `waiting` for how new), best match
first. The whole description is needed. It comes from what the search stored, the employer's public job-board API, or the
employer's own page when its robots.txt allows it. Job boards (LinkedIn, Indeed, Jobright ...) are never opened, so those
jobs wait for you. Money: today's share of what is left of the month's AI budget, so it can't run out early.
"""
from __future__ import annotations

import calendar
import contextlib
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from rapidfuzz import fuzz
from sqlalchemy import func, or_, select, update

from . import ai_models, budget, chatgpt, cron, db, direct, network, notify, papers, runtime, tenancy
from .config import TZ
from .models import Job, utcnow
from .normalize import norm_title
from .pipeline import fresh_enough
from .security import BlockedAddress, fetch_public
from .settings_store import get_settings, update_settings
from .sources.base import clean_html

router = APIRouter()
MARK = "advance"
WORKERS = 3
NEEDS_SECONDS = 110     # a resume takes 30-50 seconds, up to twice that when it is corrected
ON_PLAN = timedelta(days=3)
GUESS = 0.07            # dollars, until today's first one tells us the real price
NO_TEXT, BUILDING, FAILED = "no full description", "building", "didn't work"
ASKED, LETTER, MAKING = "you asked for it", "you asked for its letter", "making what you asked for"  # yours to decide: not part of the daily number, and always first
_desk = threading.Semaphore(WORKERS)
_CUT = re.compile(r"(\.\.\.|…|\b(show|read|see|view) more)\W*$", re.I)


# ---------------- the whole description ----------------
def whole(text: str | None, least: int = 1000) -> bool:
    """Long enough, and not cut off with "..." or "Show more"."""
    t = (text or "").strip()
    return len(t) >= least and not _CUT.search(t)


class _Marked(HTMLParser):
    """What a page marks as itemprop="title" and itemprop="description". A description can come in several parts."""
    VOID = {"br", "img", "hr", "meta", "input", "link", "wbr", "source", "area", "col", "embed"}

    def __init__(self, page: str):
        super().__init__(convert_charrefs=False)
        self.found: dict[str, list[str]] = {"title": [], "description": []}
        self._in, self._deep = "", 0
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if not self._in and a.get("itemprop") in self.found and tag not in self.VOID:
            self._in, self._deep = a["itemprop"], 1
            self.found[self._in].append("")
        elif self._in:
            self._deep += tag not in self.VOID
            self.found[self._in][-1] += f"<{tag}>"

    def handle_endtag(self, tag):
        if self._in and tag not in self.VOID:
            self._deep -= 1
            self.found[self._in][-1] += f"</{tag}>"
            if self._deep <= 0:
                self._in = ""

    def handle_data(self, data):
        if self._in:
            self.found[self._in][-1] += data

    def handle_entityref(self, name):
        self.handle_data(f"&{name};")

    def handle_charref(self, name):
        self.handle_data(f"&#{name};")


def posting(page: str) -> dict | None:
    """{title, desc} of the job a page describes for search engines. It holds the whole text, "Show more" parts included."""
    for raw in re.findall(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", page, re.S | re.I):
        try:
            d = json.loads(raw, strict=False)
        except ValueError:
            continue
        for x in d if isinstance(d, list) else [d]:
            for y in (x.get("@graph") or [x]) if isinstance(x, dict) else []:
                kind = y.get("@type") if isinstance(y, dict) else None
                if "JobPosting" in (kind if isinstance(kind, list) else [kind]) and y.get("description"):
                    return {"title": clean_html(str(y.get("title") or "")), "desc": clean_html(str(y["description"]))}
    m = _Marked(page).found if "itemprop" in page else {}
    return {"title": clean_html(m["title"][0]), "desc": clean_html("<br>".join(m["description"]))} if m and m["title"] and m["description"] else None


def read_employer(url: str, title: str) -> str:
    """The description on the employer's own page, or "". Every address on the way is checked: no job boards, robots.txt respected."""
    known: dict[str, list | None] = {}

    def rules(origin: str):
        if origin not in known:
            code, text = fetch_public(origin + "/robots.txt", direct.UA, timeout=8, max_bytes=300_000)
            known[origin] = None if code in (401, 403, 429) or code >= 500 else network._rules(text) if code == 200 and "<html" not in text[:500].lower() else []
        return known[origin]

    def allowed(u: str) -> bool:
        s = urlsplit(u)
        if direct.is_board(u):
            return False
        r = rules(f"{s.scheme}://{s.netloc}")
        return r is not None and network._allowed(r, (s.path or "/") + (f"?{s.query}" if s.query else ""))
    try:
        code, page = fetch_public(url, direct.UA, timeout=15, max_bytes=1_500_000, check=allowed)
    except (httpx.HTTPError, BlockedAddress):
        return ""
    got = posting(page) if code == 200 else None
    # the page must be about this job, not the careers page a closed posting leads to
    if not got or fuzz.token_set_ratio(norm_title(title), norm_title(got["title"])) < 70 or not whole(got["desc"], 600):
        return ""
    return got["desc"]


def describe(job_id: int) -> str:
    """The job's whole description, looked up and saved if the search only brought a summary."""
    with db.session_scope() as s:
        j = s.get(Job, job_id)
        url, company, title, locs, have = j.direct_url or j.apply_url or "", j.company.name, j.title, list(j.locations or []), j.description or ""
    if whole(have):
        return have
    found, text = "", ""
    if direct.is_board(url):
        hit = direct.find(company, title, locs) or {}
        if hit.get("url") and not direct.is_board(hit["url"]):
            found, text = hit["url"], hit.get("jd") or ""
        if found and not whole(text, 600):
            text = read_employer(found, title)
    elif url:
        text = read_employer(url, title)
    text = text if whole(text, 600) else ""
    if found or text:
        with db.session_scope() as s:
            j = s.get(Job, job_id)
            j.direct_url = found or j.direct_url
            if len(text) > len(j.description or ""):
                j.description = text[:20000]
    return text


# ---------------- which jobs, and how much money ----------------
def _due(now):
    n = func.coalesce(Job.ahead_failures, 0)
    return or_(Job.ahead_at.is_(None),
               (Job.ahead_note == BUILDING) & (Job.ahead_at < now - timedelta(hours=1)),
               (Job.ahead_note == NO_TEXT) & (Job.ahead_at < now - timedelta(hours=8)),
               (Job.ahead_note == FAILED) & or_(*[
                   (n == i) & (Job.ahead_at <= now - timedelta(hours=delay))
                   for i, delay in enumerate((1, 1, 2, 4))]))


def waiting(s, now: datetime) -> list[Job]:
    """Jobs on the apply list with no resume and not tried just now, best match first. With only your ChatGPT plan: found in the
    last three days, whatever the posting date says, because the Mac that makes them sleeps at times and a posting that gives
    only a date can be almost a day old when it is found. Where each resume costs money: posted in the last 24 hours, and while
    the site stands in for the Mac also what was found in that time with only a date, or none."""
    from .autopilot import listed

    plan = chatgpt.keys_off(get_settings(s))
    two_days, found = now - timedelta(hours=48), chatgpt.on_backup()
    period = Job.first_seen_at >= now - ON_PLAN if plan else Job.posted_at >= two_days
    if found:
        period = or_(period, Job.posted_at.is_(None) & (Job.first_seen_at >= now - timedelta(hours=24)))
    rows = s.execute(listed(now).where(Job.international.is_(False), Job.auto_resume_id.is_(None), period, _due(now))
                     .order_by((Job.eligibility == "ok").desc(), Job.relevance.desc().nulls_last(), Job.id)).scalars()
    return [j for j in rows if plan or fresh_enough(j.posted_at, now, 24) or (found and fresh_enough(j.first_seen_at, now, 24))]


def share(s, settings: dict, now: datetime, used: float) -> float:
    """What advance resumes may cost today: an even share of 80% of what is left of the month's AI money."""
    b, sp, local = settings["budget"], budget.spent(s), now.astimezone(TZ)
    left = min(b["ai_monthly"] - sp["month_ai"], b["total_monthly"] - sp["month_total"]) + used
    days = calendar.monthrange(local.year, local.month)[1] - local.day + 1
    # the last 30% of the daily limit is kept for resumes you ask for yourself
    return max(0.0, min(left * 0.8 / days, used + b["daily"] * 0.7 - sp["today"]))


def _today(marks: dict, now: datetime) -> dict:
    d = marks.get(MARK) or {}
    day = now.astimezone(TZ).date().isoformat()
    return d if d.get("day") == day else {"day": day, "built": 0, "cost": 0.0, "no_text": 0, "failed": 0}


def _open(now):
    return or_(Job.ahead_note.in_([ASKED, LETTER]), (Job.ahead_note == MAKING) & (Job.ahead_at < now - timedelta(hours=1)))  # or it was cut off


def ask(job_id: int, what: str = ASKED) -> None:
    """You asked for this resume (or for LETTER, its cover letter) where it can't be written, on the website: your Mac makes it next."""
    now = datetime.now(timezone.utc)
    with db.session_scope() as s:  # one being made right now is left alone
        s.execute(update(Job).where(Job.id == job_id, or_(Job.ahead_note.is_(None), Job.ahead_note.not_in([BUILDING, MAKING]), Job.ahead_at < now - timedelta(hours=1)))
                  .values(ahead_note=what, ahead_at=now, ahead_failures=0).execution_options(synchronize_session=False))


def build_asked() -> dict | None:
    """The resumes you asked for, first asked first. Several of these can run at once: each job is claimed by one."""
    done = {"built": 0, "failed": 0}
    while chatgpt.covers():
        now = datetime.now(timezone.utc)
        with db.session_scope() as s:
            i, what = s.execute(select(Job.id, Job.ahead_note).where(_open(now), Job.dismissed.is_(False), or_(Job.auto_state.is_(None), Job.auto_state.not_in(["applied", "skipped"])))
                         .order_by(Job.ahead_at, Job.id).limit(1)).first() or (None, None)
        if i is None:
            break
        with _desk:
            state = _one(i, now, asked=LETTER if what == LETTER else ASKED)["state"]
        if state == "stop":
            break
        if state in done:
            done[state] += 1
    return done if any(done.values()) else None


def _claim(job_id: int, now: datetime, asked: str = "") -> bool:
    """Two ticks can overlap: only one of them gets a job."""
    with db.session_scope() as s:
        return s.execute(update(Job).where(Job.id == job_id, _open(now) if asked else _due(now) & Job.auto_resume_id.is_(None)).values(ahead_at=now, ahead_note=MAKING if asked else BUILDING)
                         .execution_options(synchronize_session=False)).rowcount == 1


def _one(job_id: int, now: datetime, asked: str = "") -> dict:
    """{state: built|no_text|failed|stop, cost, name}"""
    from .autopilot import ResumeIn, resume

    if not _claim(job_id, now, asked):
        return {"state": "taken"}
    transient = True
    out: dict = {"state": "failed"}
    try:
        if not asked and not describe(job_id):
            out = {"state": "no_text"}
        else:
            r = resume(ResumeIn(job_id=job_id, ahead=True))
            out = {"state": "built", "cost": r.get("cost") or 0.0}
            if asked and (asked == LETTER or r["papers"]["asks"].get("letter")) and not r["papers"]["letter"]:  # the website can't write that either
                try:
                    papers.make_letter(r["pdf_doc_id"])
                except Exception as e:  # noqa: BLE001 - the resume is there all the same
                    if getattr(e, "status_code", 0) == 402:
                        raise
    except HTTPException as e:
        transient = e.status_code in (408, 425, 429) or e.status_code >= 500 or isinstance(e.__cause__, ai_models.ModelError)
        if e.status_code == 402:  # no money left: not this job's fault
            out = {"state": "stop"}
    except Exception:  # noqa: BLE001, S110 - one job never stops the others
        pass
    with db.session_scope() as s:
        j = s.get(Job, job_id)
        if out["state"] == "failed":
            j.ahead_failures = (j.ahead_failures or 0) + 1 if transient else 4
        elif out["state"] == "built":
            j.ahead_failures = 0
        j.ahead_note = {"built": None, "no_text": NO_TEXT, "failed": FAILED, "stop": asked or None}[out["state"]]
        if out["state"] == "stop" and not asked:
            j.ahead_at = None
        out["name"] = f"{j.title}, {j.company.name}"
    return out


def build(stop_at: float, now: datetime | None = None) -> dict | None:
    """Make what fits before `stop_at` (time.monotonic). What is left waits for the next hour."""
    now = now or datetime.now(timezone.utc)
    with db.session_scope() as s:
        away = chatgpt.backup_due(get_settings(s), now)
    with chatgpt.backup() if away else contextlib.nullcontext():
        return _build(stop_at, now)


def _build(stop_at: float, now: datetime) -> dict | None:
    with db.session_scope() as s:
        settings = get_settings(s)
        conf = settings["advance"]
        if not conf["on"] or stop_at - time.monotonic() < NEEDS_SECONDS:
            return None
        model = ai_models.usable(settings)
        if model.startswith("openai:") and not ai_models.on_plan(model) and not (chatgpt.on_backup() or chatgpt.stands_in(settings, now)):
            return None  # your Mac makes them, with your ChatGPT plan
        ids = [j.id for j in waiting(s, now)]
        day = _today(cron._marks(s)[1], now)
    if not ids:
        return None
    done: list[dict] = []
    while ids and stop_at - time.monotonic() >= NEEDS_SECONDS:
        with db.session_scope() as s:
            room = share(s, settings, now, day["cost"])
        each = day["cost"] / day["built"] if day["built"] and day["cost"] else GUESS
        if chatgpt.on_backup():  # some of today's may have been free, made on the Mac
            room, each = min(room, settings["chatgpt"]["backup_daily"]), max(each, GUESS)
        n = min(WORKERS, conf["most"] - day["built"], WORKERS if ai_models.on_plan(model) else int((room - day["cost"]) / each))
        if n < 1:
            break
        now_ids, ids = ids[:n], ids[n:]
        with tenancy.Pool(WORKERS) as ex:
            got = list(ex.map(lambda i: _one(i, now), now_ids))
        done += got
        for r in got:
            if r["state"] in ("built", "no_text", "failed"):
                day[r["state"]] += 1
                day["cost"] = round(day["cost"] + r.get("cost", 0.0), 5)
        with db.session_scope() as s:
            row, marks = cron._marks(s)
            row.value = {**marks, MARK: day}
        if any(r["state"] == "stop" for r in got):
            break
    built = [r["name"] for r in done if r["state"] == "built"]
    if built:
        with db.session_scope() as s:
            more = f"\n… and {len(built) - 10} more" if len(built) > 10 else ""
            notify.queue(s, settings, "system", f"advance:{now:%Y-%m-%dT%H:%M}",
                         f"📄 {len(built)} {'resume is' if len(built) == 1 else 'resumes are'} ready:\n" + "\n".join(f"• {n}" for n in built[:10]) + more)
            notify.deliver_due(s)
    return {k: sum(r["state"] == k for r in done) for k in ("built", "no_text", "failed")} if done else None


# ---------------- Settings ----------------
class Conf(BaseModel):
    on: bool
    most: int = Field(ge=1, le=60)


@router.get("/api/advance")
def show():
    now = utcnow()
    with db.session_scope() as s:
        settings, marks = get_settings(s), cron._marks(s, read_only=True)[1]
        day = _today(marks, now)
        ready = s.execute(select(func.count()).select_from(Job).where(Job.auto_resume_id.is_not(None), Job.posted_at >= now - timedelta(hours=48))).scalar()
        return {**settings["advance"], "today": day, "share": round(share(s, settings, now, day["cost"]), 2), "waiting": len(waiting(s, now)), "ready": ready,
                "last_tick": marks.get("last_tick"), "searches": settings["schedule"]["main_runs"],
                "sheets": settings["sheet_sync"]["times"] if settings.get("public_sheet", True) else []}


@router.post("/api/advance/now")
def start_now():
    """The extension's tap on the shoulder: something was asked for on the website. It says nothing else, so no key is needed."""
    if not (chatgpt.here() and runtime.mac_writer()):
        raise HTTPException(404)
    threading.Thread(target=build_asked, daemon=True, name="asked").start()
    return {"ok": True}


@router.put("/api/advance")
def save(body: Conf):
    with db.session_scope() as s:
        update_settings(s, {"advance": body.model_dump()})
    return show()
