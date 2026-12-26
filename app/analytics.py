"""Insights computed from the local database (no AI)."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timezone

from sqlalchemy import select

from .models import Application, ApplicationEvent, Document, Interview, Job

RESPONDED = {"Assessment", "Interviewing", "Offer"}


def _u(d):
    return None if d is None else (d if d.tzinfo else d.replace(tzinfo=timezone.utc))


def compute(s) -> dict:
    apps = s.execute(select(Application)).scalars().all()
    applied = [a for a in apps if a.applied_at]
    stages_reached = defaultdict(set)
    for e in s.execute(select(ApplicationEvent).where(ApplicationEvent.kind == "stage")).scalars():
        stages_reached[e.application_id].add((e.detail or {}).get("stage"))
    for a in apps:
        stages_reached[a.id].add(a.stage)
    has_interview = {i.application_id for i in s.execute(select(Interview)).scalars()}

    def responded(a):
        return bool(a.first_response_at) or bool(stages_reached[a.id] & RESPONDED) or a.id in has_interview or (a.outcome == "Rejected")

    def rate(n, d):
        return round(100 * n / d, 1) if d else None

    n = len(applied)
    rejected = sum(1 for a in applied if a.outcome == "Rejected")
    interviewed = sum(1 for a in applied if a.id in has_interview or "Interviewing" in stages_reached[a.id])
    offers = sum(1 for a in applied if "Offer" in stages_reached[a.id])
    per_week, per_month = Counter(), Counter()
    for a in applied:
        d = _u(a.applied_at)
        per_week[f"{d.isocalendar().year}-W{d.isocalendar().week:02d}"] += 1
        per_month[f"{d:%Y-%m}"] += 1
    funnel = defaultdict(lambda: Counter())
    for a in apps:
        t = {"A": "Quant", "B": "SWE/Data", "C": "IT"}.get(a.job.track, "Other")
        funnel[t]["saved"] += 1
        if a.applied_at:
            funnel[t]["applied"] += 1
        if responded(a):
            funnel[t]["responded"] += 1
        if a.id in has_interview or "Interviewing" in stages_reached[a.id]:
            funnel[t]["interview"] += 1
        if "Offer" in stages_reached[a.id]:
            funnel[t]["offer"] += 1
    by_source = Counter()
    for a in applied:
        for src in {x.source_key.split(":")[0] for x in a.job.sources}:
            by_source[src] += 1
    ttr = []
    for a in applied:
        if a.first_response_at:
            ttr.append((_u(a.first_response_at) - _u(a.applied_at)).days)
    versions = defaultdict(lambda: {"uses": 0, "responses": 0})
    used = {a.resume_version_id for a in applied if a.resume_version_id}
    labels = {i: (meta or {}).get("base_label", name) for i, name, meta in s.execute(select(Document.id, Document.name, Document.meta).where(Document.id.in_(used)))}
    for a in applied:
        if a.resume_version_id:
            key = labels.get(a.resume_version_id, str(a.resume_version_id))
            versions[key]["uses"] += 1
            versions[key]["responses"] += int(responded(a))
    vcomp = [{"version": k, **v, "rate": rate(v["responses"], v["uses"]),
              "note": "small sample, not conclusive" if v["uses"] < 20 else ""} for k, v in versions.items()]
    by_cat = Counter(a.job.employment_type or "unknown" for a in applied)
    jobs_by_band = Counter()
    for (rel,) in s.execute(select(Job.relevance).where(Job.relevance.is_not(None))).all():
        jobs_by_band[f"{int(rel // 10) * 10}s"] += 1
    return {
        "totals": {"saved": len(apps), "applied": n, "rejected": rejected, "interviews": interviewed, "offers": offers},
        "rates": {"response": rate(sum(1 for a in applied if responded(a)), n), "rejection": rate(rejected, n),
                  "interview": rate(interviewed, n), "offer": rate(offers, n)},
        "per_week": dict(sorted(per_week.items())[-12:]), "per_month": dict(sorted(per_month.items())),
        "funnel": {k: dict(v) for k, v in funnel.items()}, "by_source": dict(by_source), "by_category": dict(by_cat),
        "time_to_response_days": {"median": sorted(ttr)[len(ttr) // 2] if ttr else None, "n": len(ttr)},
        "resume_versions": vcomp, "relevance_bands": dict(sorted(jobs_by_band.items())),
    }
