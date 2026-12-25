"""M7 on-request AI helpers. Every output item is labelled 'verified' (from the posting or the bank) or 'recommendation'.
Inputs: job text + content-bank facts only (never transcript, permit dates or contacts)."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from . import bank as B
from . import notify, writer
from .config import TZ
from .models import AIOutput, Application, Job

ITEM = {"type": "object", "properties": {"text": {"type": "string"}, "label": {"type": "string", "enum": ["verified", "recommendation"]},
                                         "source": {"type": "string"}},
        "required": ["text", "label", "source"], "additionalProperties": False}
SECTIONS = {"type": "object", "properties": {"title": {"type": "string"}, "sections": {"type": "array", "items": {
    "type": "object", "properties": {"heading": {"type": "string"}, "items": {"type": "array", "items": ITEM}},
    "required": ["heading", "items"], "additionalProperties": False}}}, "required": ["title", "sections"], "additionalProperties": False}
RULES = ("Label every item: 'verified' ONLY if it is stated in the JOB POSTING or CANDIDATE FACTS (put which one in 'source'); "
         "anything you infer or suggest is 'recommendation' (source 'advice'). Never invent candidate experience, numbers or tools. "
         "Be concise and practical.")


def _facts(limit: int = 9000) -> str:
    bk = B.load()
    return "\n".join(f"[{e['title']}] " + B.entry_facts_text(e).replace("\n", " | ") for e in bk["entries"])[:limit]


def _job_text(j: Job) -> str:
    return f"{j.title} at {j.company.name} ({', '.join(j.locations or [])})\n{(j.description or '')[:7000]}"


def _save(s, kind, job_id, model, content):
    o = AIOutput(kind=kind, job_id=job_id, model=model, content=content)
    s.add(o)
    s.flush()
    return {"id": o.id, **content}


TASKS = {
    "technical_prep": ("Create a technical interview prep sheet: likely technical topics from the posting, concrete practice questions "
                       "(with short model-answer outlines), and which of the candidate's projects to cite for each topic."),
    "behavioral_prep": ("Create behavioral interview prep: likely behavioral questions for this role, and for each, the best STAR story "
                        "drawn ONLY from the candidate facts (Situation/Task/Action/Result, with real numbers only)."),
    "assessment_helper": ("Create an online-assessment practice plan: likely assessment formats for this role/company type, topics to "
                          "drill, 6-10 practice problems described in words (no solutions needed), and time-management tips. This is "
                          "practice before the assessment, not help during it."),
    "networking": ("Draft 2 short, polite LinkedIn connection/networking messages (under 300 characters each) and 1 longer follow-up "
                   "(under 120 words) the candidate could send to someone at this company. The candidate sends them manually. "
                   "Only reference real candidate facts."),
}


def run_task(s, settings, kind: str, job_id: int, extra: str = "") -> dict:
    j = s.get(Job, job_id)
    system = TASKS[kind] + " " + RULES
    user = f"JOB POSTING:\n{_job_text(j)}\n\nCANDIDATE FACTS:\n{_facts()}\n\nNOTES FROM CANDIDATE: {extra[:1500]}"
    data = writer.generate(s, settings, system, user, SECTIONS, kind, max_tokens=3500)
    return _save(s, kind, job_id, settings["writing"]["model"], data)


def star_bank(s, settings) -> dict:
    system = ("Build a STAR story bank: one story per experience/project in the CANDIDATE FACTS, each as sections with items "
              "Situation, Task, Action, Result, plus 'Good for' (question themes). Use only real facts and numbers. " + RULES)
    data = writer.generate(s, settings, system, f"CANDIDATE FACTS:\n{_facts(12000)}", SECTIONS, "star_bank", max_tokens=5000)
    return _save(s, "star_bank", None, settings["writing"]["model"], data)


# ---------------- weekly digest (Sunday evening) ----------------
DIGEST_SCHEMA = {"type": "object", "properties": {"suggestions": {"type": "array", "items": {"type": "string"}}},
                 "required": ["suggestions"], "additionalProperties": False}


def weekly_digest(s, settings, now: datetime | None = None, use_ai: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=7)
    jobs = s.execute(select(Job).where(Job.first_seen_at >= since, Job.relevance >= 55, Job.track.is_not(None))).scalars().all()
    gaps = Counter(m for j in jobs for m in ((j.breakdown or {}).get("missing_skills") or []))
    top_gaps = gaps.most_common(8)
    apps = s.execute(select(Application)).scalars().all()
    def _u(d):
        return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)
    applied_wk = sum(1 for a in apps if a.applied_at and _u(a.applied_at) >= since)
    stages = Counter(a.stage for a in apps if not a.archived)
    suggestions = []
    if use_ai and top_gaps:
        try:
            from . import llm
            if llm.available():
                r = llm._call(s, settings, settings["ai"]["explanation_model"],
                              "Give 2-3 short, concrete, low-cost suggestions (one sentence each) for which skill gaps a final-year "
                              "software engineering student targeting quant/risk then SWE/data roles should close first, and how.",
                              f"Skill gaps counted in this week's relevant postings: {top_gaps}", DIGEST_SCHEMA, "digest", 500)
                suggestions = (r or {}).get("suggestions", [])[:3]
        except Exception:  # noqa: BLE001, S110 - the digest is still sent, just without AI suggestions
            pass
    lines = [f"**Weekly digest — week ending {now.astimezone(TZ):%b %d}**",
             f"Relevant new jobs this week: {len(jobs)} · applied this week: {applied_wk}",
             "Pipeline: " + ", ".join(f"{k} {v}" for k, v in stages.items()) if stages else "Pipeline: empty",
             "Most-requested skills you're missing: " + (", ".join(f"{k} ({v})" for k, v in top_gaps) or "none")]
    if suggestions:
        lines.append("💡 Suggestions (recommendation):\n" + "\n".join(f"• {x}" for x in suggestions))
    content = {"gaps": top_gaps, "applied_this_week": applied_wk, "stages": dict(stages), "new_relevant": len(jobs), "suggestions": suggestions}
    notify.queue(s, settings, "weekly-digest", f"digest:{now.astimezone(TZ):%G-W%V}", "\n".join(lines))
    return _save(s, "weekly_digest", None, settings["ai"]["explanation_model"], content)
