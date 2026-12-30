"""Run orchestration: fetch -> baseline/freshness -> dedup/merge -> score -> top picks -> notifications."""
from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from rapidfuzz import fuzz
from sqlalchemy import func, or_, select

from . import budget, llm, notify, prefs, scoring, shared, tenancy
from .config import TZ, load_profile
from .db import session_scope
from .geo import blocked, us_only
from .models import AuditLog, Company, Job, JobSource, Run, Source, SourceRun
from .normalize import canonical_key, norm_company, norm_title, norm_url, requisition_id, split_period, workday_host
from .settings_store import get_settings, lock_user
from .sources.base import RawJob, SourceError
from .sources.registry import build_adapters, sheet_adapters

WATCHLIST = ["rbc", "td", "bmo", "scotiabank", "cibc", "national bank", "desjardins", "manulife", "sun life", "canada life",
             "intact", "cpp investments", "otpp", "ontario teachers pension plan", "omers", "hoopp", "cdpq", "bci",
             "psp investments", "imco", "mackenzie investments", "ci", "wealthsimple", "questrade", "koho", "nuvei",
             "borrowell", "shopify", "wattpad", "cohere", "ada", "kinaxis", "opentext", "ceridian", "dayforce",
             "thoughtworks", "deloitte", "kpmg", "ey", "pwc", "accenture"]

_lock = threading.Lock()


def _as_utc(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def get_company(s, name: str) -> Company:
    nn = norm_company(name) or name.lower()
    c = s.execute(select(Company).where(Company.norm_name == nn)).scalar_one_or_none()
    if not c:
        c = Company(name=name, norm_name=nn, watchlist=nn in WATCHLIST)
        s.add(c)
        s.flush()
    return c


_MONTHS = re.compile(r"(\d+(?:\s*[-–]\s*\d+)?)[\s-]*months?\b", re.I)


def find_existing(s, raw: RawJob, company: Company) -> Job | None:
    js = s.execute(select(JobSource).where(JobSource.source_key == raw.source_key,
                                           JobSource.source_job_id == raw.source_job_id)).scalar_one_or_none()
    if js:
        return js.job
    sheet = raw.source_key.startswith("sheet:")

    def own_row(cand: Job) -> bool:
        """Each row of a sheet is a job of its own, unless it is the same employer's same link and title again.
        Sheets also put one search page's link on several employers' jobs."""
        if not sheet:
            return False
        alike = fuzz.token_sort_ratio(norm_title(raw.title), cand.norm_title)
        if cand.company_id != company.id and alike < 70:
            return True
        same = cand.company_id == company.id and alike >= 90 and norm_url(raw.url) and norm_url(raw.url) == cand.norm_url
        return not same and s.execute(select(JobSource.id).where(JobSource.job_id == cand.id, JobSource.source_key == raw.source_key)).first() is not None
    key = canonical_key(raw.company, raw.title, raw.url, raw.locations)
    j = s.execute(select(Job).where(Job.canonical_key == key)).scalar_one_or_none()
    if j and not own_row(j):
        return j
    nu = norm_url(raw.url)
    if nu:
        for j in s.execute(select(Job).where(Job.norm_url == nu).order_by(Job.id)).scalars():
            if not own_row(j):
                return j
    # One Workday posting can sit on several of an employer's sites (its public one, a referral one), and feeds then
    # name the employer after the site. The host and the requisition number are the same on all of them.
    host, rid = workday_host(raw.url), requisition_id(raw.url)
    if host and rid:
        for cand in s.execute(select(Job).where(Job.requisition_id == rid)).scalars():
            if workday_host(cand.apply_url) == host and not own_row(cand):
                return cand
    nt = norm_title(raw.title)
    bare, period = split_period(raw.title)
    months = _MONTHS.findall(raw.title)

    def other_opening(cand: Job) -> bool:
        """Two requisition numbers on one Workday site are two openings, however alike the titles ("4 Months", "8 Months")."""
        a, b = urlsplit(raw.url or ""), urlsplit(cand.apply_url or "")
        if a.hostname and a.hostname == b.hostname:
            def number(u):
                return re.search(r"(?:/|[?&](?:job_?id|gh_jid|reqid)=)(\d{5,})(?:/)?(?:$|[?&#])", u, re.I)
            x, y = number(raw.url), number(cand.apply_url)
            if x and y and x[1] != y[1]:
                return True
        crid = requisition_id(cand.apply_url)
        return bool(host and rid and crid and crid != rid and workday_host(cand.apply_url) == host)
    for cand in s.execute(select(Job).where(Job.company_id == company.id)).scalars():
        cmonths = _MONTHS.findall(cand.title)
        if other_opening(cand) or (months and cmonths and months != cmonths):  # "4 Months" and "8 Months" are two openings
            continue
        cbare, cperiod = split_period(cand.title)
        # "Developer Intern" and "Developer Intern (May 2027)" are one job; (Summer 2027) and (Fall 2027) are two.
        one_period = bool(period) != bool(cperiod) and fuzz.token_sort_ratio(bare, cbare) >= 97
        if one_period or fuzz.token_sort_ratio(nt, cand.norm_title) >= 93:
            rl = {norm_title(l) for l in raw.locations}
            cl = {norm_title(l) for l in (cand.locations or [])}
            if (not rl or not cl or rl & cl or any(fuzz.partial_ratio(a, b) > 85 for a in rl for b in cl)) and not own_row(cand):
                return cand
    return None


def fresh_enough(posted: datetime | None, now: datetime, max_age_hours: int) -> bool:
    """Date-only sources provide midnight UTC. Never extend the window by guessing a later time."""
    if posted is None:
        return False
    return now - timedelta(hours=max_age_hours) <= _as_utc(posted) <= now + timedelta(seconds=60)


def upsert(s, raw: RawJob, run: Run, is_baseline: bool, window_start: datetime | None, now: datetime) -> tuple[Job, bool]:
    """Returns (job, created_as_new). New = first seen since last success and not baseline."""
    company = get_company(s, raw.company)
    job = find_existing(s, raw, company)
    created = False
    if job is None:
        key = canonical_key(raw.company, raw.title, raw.url, raw.locations)
        if s.execute(select(Job.id).where(Job.canonical_key == key)).first():  # a sheet's second row for a like-named job
            key = f"{key}|{raw.source_job_id}"
        job = Job(company_id=company.id, title=raw.title, norm_title=norm_title(raw.title), locations=raw.locations,
                  employment_type=raw.employment_type, term=raw.term, posted_at=raw.posted_at, first_seen_at=now,
                  last_seen_at=now, deadline=raw.deadline, salary_text=raw.salary_text, description=raw.description,
                  apply_url=raw.url, norm_url=norm_url(raw.url), requisition_id=requisition_id(raw.url),
                  canonical_key=key,
                  sponsorship=raw.sponsorship, verified_source=raw.verified_source, international=raw.international,
                  first_run_id=run.id)
        if is_baseline:
            # Baseline: record as seen; only jobs posted inside the first-run window are shown as new.
            # (same rule as intake: a date with no time counts as the end of that day)
            job.is_new = bool(window_start and fresh_enough(raw.posted_at, now, max(1, round((now - window_start).total_seconds() / 3600))))
        else:
            job.is_new = True
        s.add(job)
        s.flush()
        created = job.is_new
    else:
        job.last_seen_at = now
        if raw.international and not job.international and us_only(job.locations or []):
            job.international = True
        if job.status == "closed" and not raw.source_key.startswith("sheet:"):  # an old row in a sheet isn't news
            job.status, job.reopened, job.is_new, job.first_run_id = "open", True, True, run.id
            created = True
        # enrich with better data from other sources
        if raw.description and len(raw.description or "") > len(job.description or ""):
            job.description = raw.description
        if raw.verified_source and not job.verified_source:
            job.verified_source = True
            if raw.url:
                job.apply_url = raw.url
                job.norm_url, job.requisition_id = norm_url(raw.url), requisition_id(raw.url)
        job.deadline = job.deadline or raw.deadline
        job.salary_text = job.salary_text or raw.salary_text
        job.posted_at = job.posted_at or raw.posted_at
        if raw.sponsorship and not job.sponsorship:
            job.sponsorship = raw.sponsorship
    exists = s.execute(select(JobSource).where(JobSource.source_key == raw.source_key,
                                               JobSource.source_job_id == raw.source_job_id)).scalar_one_or_none()
    if not exists:
        s.add(JobSource(job_id=job.id, source_key=raw.source_key, source_job_id=raw.source_job_id,
                        source_url=raw.source_url or raw.url, baseline=is_baseline))
    return job, created


def add_links(s, key: str, raws: list[RawJob]) -> None:
    """Rows copied while their link wasn't known get it now, on the job that is already here."""
    rows = {x.source_job_id: x for x in s.execute(select(JobSource).where(JobSource.source_key == key, JobSource.source_url.is_(None))).scalars()}
    for raw in raws if rows else []:
        row = rows.get(raw.source_job_id) or rows.get(raw.row_id)
        if not raw.url or row is None or row.source_url:
            continue
        taken = raw.source_job_id != row.source_job_id and s.execute(
            select(JobSource.id).where(JobSource.source_key == key, JobSource.source_job_id == raw.source_job_id)).first()
        if taken:
            continue
        row.source_job_id, row.source_url = raw.source_job_id, raw.url
        if not row.job.apply_url:
            row.job.apply_url, row.job.norm_url, row.job.requisition_id = raw.url, norm_url(raw.url), requisition_id(raw.url)
    s.flush()


def job_dict(j: Job) -> dict:
    return {"title": j.title, "company": j.company.name if j.company else "", "locations": j.locations or [],
            "description": j.description, "employment_type": j.employment_type, "sponsorship": j.sponsorship,
            "posted_at": _as_utc(j.posted_at), "deadline": j.deadline, "verified_source": j.verified_source,
            "international": j.international, "watchlist": bool(j.company and j.company.watchlist),
            "extraction": j.extraction or {}, **_lists(j)}


def _lists(j: Job) -> dict:
    """curated_entry: a curated new-grad / internship list (the GitHub Simplify-format lists) published this job.
    sheet: it is a row of a shared job sheet, which is always shown."""
    from sqlalchemy.orm import object_session
    s = object_session(j)
    if s is None or j.id is None:
        return {}
    keys = s.execute(select(JobSource.source_key).where(JobSource.job_id == j.id)).scalars().all()
    return {"curated_entry": any(k.startswith("github:") for k in keys),  # not jobright: its "new grad" means 0-2 years
            "sheet": any(k.startswith("sheet:") for k in keys)}


def apply_score(j: Job, profile: dict, settings: dict) -> None:
    r = scoring.score_job(job_dict(j), profile, settings)
    j.track, j.relevance, j.eligibility = r["track"], r["relevance"], r["eligibility"]
    j.eligibility_reasons, j.priority, j.flags, j.breakdown = r["eligibility_reasons"], r["priority"], r["flags"], r["breakdown"]


def run_pipeline(kind: str = "manual", adapters=None, now: datetime | None = None, use_ai: bool = True) -> dict:
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "message": "A run is already in progress"}
    try:
        return _run(kind, adapters or build_adapters(), now or datetime.now(timezone.utc), use_ai)
    finally:
        _lock.release()


def sync_sheets(now: datetime | None = None) -> dict:
    """Copy the rows Job Radar doesn't have yet from the shared job sheets."""
    with session_scope() as s:
        ads = sheet_adapters(get_settings(s))
    return run_pipeline("sheets", ads, now) if ads else {"status": "off", "new": 0}


def _run(kind, adapters, now, use_ai) -> dict:
    profile = load_profile()
    with session_scope() as s:
        settings = get_settings(s)
        lock_user(s, 4)
        active = s.scalar(select(Run.id).where(Run.status == "running", Run.started_at > now - timedelta(minutes=10)).limit(1))
        if active:
            return {"status": "busy", "message": "A run is already in progress"}
        run = Run(kind=kind, started_at=now)
        s.add(run)
        s.flush()
        run_id = run.id
        off = set(s.execute(select(Source.key).where(Source.enabled.is_(False))).scalars())
    stats = {"sources": {}, "new": 0, "seen": 0, "errors": 0}
    # Free sources need only the settings, so they are fetched side by side; storing what they found stays one at a time.
    pool = tenancy.Pool(max_workers=8, thread_name_prefix="source")
    ready = {ad.key: pool.submit(ad.fetch, None, settings) for ad in adapters if ad.parallel and ad.key not in off}
    pool.shutdown(wait=False)
    for ad in adapters:
        with session_scope() as s:
            settings = get_settings(s)
            run = s.get(Run, run_id)
            src = s.execute(select(Source).where(Source.key == ad.key)).scalar_one_or_none()
            if not src:
                src = Source(key=ad.key, kind=ad.kind)
                s.add(src)
                s.flush()
            if not src.enabled:
                continue
            sheet = ad.kind == "public_sheet"  # copied whole: every row that isn't here yet, whatever its posting date
            is_baseline = src.baseline_taken_at is None and not sheet
            last = _as_utc(src.last_success_at)
            overlap = timedelta(hours=settings["freshness"]["overlap_hours"])
            since = (now - timedelta(hours=settings["freshness"]["first_run_hours"])) if is_baseline or last is None else (last - overlap)
            most = shared.credits(s, now) if ad.kind == "theirstack" else None  # on the owner's key: what is left for today
            if most == 0:  # not counted as a visit, so the next search still looks back to the last real one
                stats["sources"][ad.key] = {"status": "success", "seen": 0, "new": 0, "note": "Today's share of your job search credits is used. It continues tomorrow."}
                continue
            sr = SourceRun(run_id=run_id, source_key=ad.key, started_at=now)
            s.add(sr)
            s.flush()
            if most:  # half now: there are two TheirStack searches, twice a day
                settings = {**settings, "_max_credits": (most + 1) // 2}
            if ad.kind == "theirstack":  # paid per job returned: don't buy the ones already stored
                known = s.execute(select(JobSource.source_job_id).where(
                    JobSource.source_key.like("theirstack:%"), JobSource.seen_at >= now - timedelta(days=4))).scalars().all()
                settings = {**settings, "_known_ids": known}
            try:
                raws = ready[ad.key].result() if ad.key in ready else ad.fetch(since, settings)
            except SourceError as e:
                sr.status, sr.error, sr.finished_at = "failed", str(e)[:500], datetime.now(timezone.utc)
                stats["errors"] += 1
                stats["sources"][ad.key] = {"status": "failed", "error": str(e)[:200]}
                notify.queue(s, settings, "system", f"srcfail:{ad.key}:{now.date()}:{now.hour}",
                             f"⚠️ Source **{ad.key}** failed: {str(e)[:300]}", ping=True)
                continue
            if ad.kind == "theirstack" and raws:  # every job returned was paid for, also those left out below
                budget.record(s, "data", 0.0, f"theirstack {len(raws)} credits")
                shared.record_jobs(s, len(raws))
                s.commit()  # kept even if storing the jobs fails
            new = 0
            seen_keys = set()
            max_age = min(24, int(settings["freshness"].get("max_age_hours") or 24))
            wants = prefs.wants(settings)
            if sheet:
                add_links(s, ad.key, raws)
                have = set(s.execute(select(JobSource.source_job_id).where(JobSource.source_key == ad.key)).scalars())
                raws = [r for r in raws if r.source_job_id not in have]
            too_old = 0 if sheet else sum(1 for r in raws if not fresh_enough(r.posted_at, now, max_age))
            if not sheet:  # a sheet is copied as it is: no filter of any kind
                raws = [r for r in raws if fresh_enough(r.posted_at, now, max_age) and prefs.matches(r, wants)
                        and not blocked(r.locations, ["US", "QC"] if tenancy.is_owner() else settings["blocked_places"], r.company)]
            for raw in raws:
                k = (raw.source_key, raw.source_job_id)
                if k in seen_keys:
                    continue
                seen_keys.add(k)
                if not sheet and ad.kind != "theirstack" and us_only(raw.locations):  # that search is already Canada only
                    raw.international = True
                job, created = upsert(s, raw, run, is_baseline, since if is_baseline else None, now)
                if sheet:  # also one that was here already, but hidden or put away by an earlier clean start
                    job.dismissed = False
                    s.flush()
                    apply_score(job, profile, settings)
                new += int(created)
            ad.stored(s)
            sr.status, sr.items_seen, sr.items_new, sr.finished_at = "success", len(raws), new, datetime.now(timezone.utc)
            if src.baseline_taken_at is None:
                src.baseline_taken_at = now
            src.last_success_at = now
            stats["sources"][ad.key] = {"status": "success", "seen": len(raws), "new": new, "baseline": is_baseline,
                                        "skipped_old": too_old, **({"note": ad.note} if ad.note else {})}
            stats["new"] += new
            stats["seen"] += len(raws)
    # ---- score + AI + top picks + notify ----
    with session_scope() as s:
        settings = get_settings(s)
        run = s.get(Run, run_id)
        new_jobs = s.execute(select(Job).where(Job.first_run_id == run_id, Job.is_new.is_(True))).scalars().all()
        unscored = s.execute(select(Job).where(Job.relevance.is_(None))).scalars().all()
        for j in {*new_jobs, *unscored}:
            apply_score(j, profile, settings)
        ai_note = None
        if use_ai and llm.available():
            # extraction only for new, eligible-looking jobs with real descriptions, best first
            cand = sorted([j for j in new_jobs if j.track and j.eligibility != "no" and (j.description or "") and len(j.description) > 200
                           and not j.extraction], key=lambda j: -(j.relevance or 0))[:60]
            try:
                for j in cand:
                    ex = llm.extract(s, settings, j.title, j.company.name, j.description)
                    if ex:
                        j.extraction = ex
                        apply_score(j, profile, settings)
            except (budget.BudgetExceeded, budget.NeedsConfirmation) as e:
                ai_note = f"AI skipped: {e}"
        tops = scoring.pick_top([{"id": j.id, "track": j.track, "relevance": j.relevance or 0, "eligibility": j.eligibility,
                                  "flags": j.flags or []} for j in new_jobs if not j.dismissed and not j.international],
                                settings) if kind != "sheets" else []  # a sheet sync doesn't replace the search's top picks
        top_jobs = [s.get(Job, i) for i in tops]
        for j in top_jobs:
            j.top_pick_run_id = run_id
        if use_ai and llm.available() and not ai_note:
            prof = llm.public_profile(profile)
            try:
                for j in top_jobs[: settings["ai"]["explanations_per_run"]]:
                    if not j.explanation:
                        ex = llm.explain(s, settings, prof, f"{j.title} at {j.company.name}\nLocations: {j.locations}\n{j.description or ''}")
                        if ex:
                            j.explanation = ex
            except (budget.BudgetExceeded, budget.NeedsConfirmation) as e:
                ai_note = f"AI skipped: {e}"
        _queue_run_notifications(s, settings, run_id, kind, now, top_jobs, new_jobs)
        _budget_alerts(s, settings, now)
        run.finished_at = datetime.now(timezone.utc)
        run.status = "success" if stats["errors"] == 0 else ("partial" if stats["seen"] else "failed")
        stats["top_picks"] = len(top_jobs)
        stats["ai_note"] = ai_note
        run.stats = stats
        s.add(AuditLog(kind=f"run:{kind}", detail={"run_id": run_id, **{k: v for k, v in stats.items() if k != "sources"}}))
    with session_scope() as s:
        notify.deliver_due(s)
    return {"run_id": run_id, "status": "ok", **stats}


def match_waiting(now: datetime) -> dict:
    """What a search on the site leaves out while only your ChatGPT plan may be used: read the new jobs' requirements, score them
    again, and explain the top picks. Best match first; each is saved as it is done, so a stop loses nothing."""
    out = {"read": 0, "explained": 0}
    if not llm.available():
        return out
    profile, since = load_profile(), now - timedelta(hours=26)
    with session_scope() as s:
        settings = get_settings(s)
        # Missing extraction is a durable queue. Fresh work comes first, then older
        # sheet entries or still-open jobs the Mac missed while it was asleep.
        pending = select(Job).where(Job.status == "open", Job.dismissed.is_(False), Job.track.is_not(None),
                                    Job.eligibility != "no", func.length(Job.description) > 200,
                                    or_(Job.deadline.is_(None), Job.deadline >= now.date().isoformat()),
                                    ~Job.auto_state.in_(["applied", "skipped", "closed"]) | Job.auto_state.is_(None))
        rows = s.scalars(pending.where(Job.first_seen_at >= since)).all()
        read = [j.id for j in sorted(rows, key=lambda j: -(j.relevance or 0)) if not j.extraction][:60]
        if len(read) < 60 and tenancy.is_owner():
            from . import chatgpt
            if chatgpt.keys_off(settings):
                from sqlalchemy import String, cast
                backlog = pending.where(Job.first_seen_at < since, cast(Job.extraction, String).in_(("{}", "null"))).order_by(Job.first_seen_at.desc())
                read += list(s.scalars(backlog.with_only_columns(Job.id).limit(60 - len(read))))
        last = s.scalar(select(func.max(Job.top_pick_run_id)).where(Job.first_seen_at >= since))
        tops = [j.id for j in sorted(rows, key=lambda j: -(j.relevance or 0)) if last and j.top_pick_run_id == last and not j.explanation]
        tops = tops[: settings["ai"]["explanations_per_run"]]
    prof, misses = llm.public_profile(profile), 0
    try:
        for i in read:
            if misses == 3:  # something is wrong, not these jobs: they are tried again next hour
                out["note"] = "AI gave no answer"
                break
            with session_scope() as s:
                j = s.get(Job, i)
                ex = llm.extract(s, settings, j.title, j.company.name, j.description)
                misses = 0 if ex else misses + 1
                if ex:
                    j.extraction = ex
                    apply_score(j, profile, settings)
                    out["read"] += 1
        for i in tops:
            with session_scope() as s:
                j = s.get(Job, i)
                ex = llm.explain(s, settings, prof, f"{j.title} at {j.company.name}\nLocations: {j.locations}\n{j.description or ''}")
                if ex:
                    j.explanation = ex
                    out["explained"] += 1
    except (budget.BudgetExceeded, budget.NeedsConfirmation) as e:
        out["note"] = f"AI waits: {e}"
    return out


def _queue_run_notifications(s, settings, run_id, kind, now, top_jobs, new_jobs):
    local = now.astimezone(TZ)
    by = {"A": 0, "B": 0, "C": 0}
    for j in top_jobs:
        by[j.track] = by.get(j.track, 0) + 1
    high = sum(1 for j in top_jobs if j.priority == "High")
    lines = [f"**{local:%a %b %d %H:%M} run** — {len(new_jobs)} new jobs, **{len(top_jobs)} top picks** "
             f"({by['A']} quant · {by['B']} SWE/data · {by['C']} IT), {high} high priority"]
    for j in top_jobs[:20]:
        lines.append(f"• [{j.relevance:.0f}] {j.title} — {j.company.name} ({', '.join(j.locations[:1])}) <{j.apply_url}>")
    if top_jobs or new_jobs:
        from .discord_bot import top_picks_selects
        notify.queue(s, settings, "top-picks", f"run:{run_id}", "\n".join(lines), selects=top_picks_selects(top_jobs))
    urgent = [j for j in new_jobs if j.eligibility == "ok" and not ({"Suspicious", "Likely scam"} & set(j.flags or []))
              and not j.international and ((j.relevance or 0) >= settings["cutoffs"]["urgent"] or j.priority == "High")]
    if len(urgent) > 5:
        notify.queue(s, settings, "urgent", f"urgent-group:{run_id}",
                     "🔥 " + f"{len(urgent)} high-priority jobs:\n" + "\n".join(
                         f"• [{j.relevance:.0f}] {j.title} — {j.company.name} <{j.apply_url}>" for j in urgent[:15]), ping=True)
    else:
        for j in urgent:
            from .discord_bot import job_buttons
            notify.queue(s, settings, "urgent", f"urgent:{j.id}",
                         f"🔥 [{j.relevance:.0f}] **{j.title}** — {j.company.name} ({', '.join(j.locations[:2])})\n<{j.apply_url}>", ping=True,
                         buttons=job_buttons(j, settings.get("public_url", "")))
    for j in urgent:
        j.notified_at = now


def _budget_alerts(s, settings, now):
    st = budget.status(s, settings)
    for pct_key, label in (("pct_total", "total"), ("pct_ai", "AI"), ("pct_data", "data")):
        for level in (50, 80, 100):
            if st[pct_key] >= level:
                notify.queue(s, settings, "system", f"budget:{label}:{level}:{now:%Y-%m}",
                             f"💸 Budget: {label} spending at {st[pct_key]}% of the monthly cap", ping=level >= 80)
