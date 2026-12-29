"""Grow your resume honestly: find the gaps that matter, get project ideas that close them, turn what you actually did
into facts, and strengthen the wording of facts you already have.

Nothing here writes to Your facts by itself. Every AI suggestion comes back to the page, gets checked by code (no
number or skill that isn't in your own words), and is saved only when you confirm it.
"""
from __future__ import annotations

import re
from collections import Counter

from sqlalchemy import select

from . import ai_models, budget
from . import bank as bankmod
from .models import AIOutput, Document, Job, LLMCall
from .quick_tailor import _fact_library

# ---------------- 1. gap report (free: no AI) ----------------
_SKIP = re.compile(r"(?i)\b(years?|degree|bachelor|master|diploma|citizen|eligible|enrolled|student|clearance|license|"
                   r"driver|travel|onsite|on-site|hybrid|relocat|communication skills|team player|attention to detail)\b")


def _norm(term: str) -> str:
    return re.sub(r"\s+", " ", term.strip().strip(".,;:")).strip()


def _rx(term: str) -> re.Pattern:
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", re.I)


_GENERIC = re.compile(r"(?i)\s+(pipelines?|tooling|tools?|systems?|platforms?|frameworks?|software|experience|knowledge|"
                      r"skills?|terminal|data hygiene|hygiene|concepts?|practices?|basics)$")


def _core(term: str) -> str:
    k = term.lower()
    while True:
        k2 = _GENERIC.sub("", k)
        if k2 == k or not k2:
            return k
        k = k2


def _merge(names: dict, seen_in: dict) -> None:
    """Fold near-duplicates into the shortest name: 'Bloomberg Terminal' -> 'Bloomberg', 'CI/CD tooling' -> 'CI/CD pipelines'."""
    for k in sorted(names, key=len):
        if k not in names:
            continue
        for k2 in [x for x in names if x != k]:
            a, b = _core(k), _core(k2)
            if a == b or (len(a) > 2 and _rx(a).search(b)):
                seen_in[k] |= seen_in.pop(k2)
                names.pop(k2)
                if a == b and a != k and len(a) > 2:  # 'CI/CD tooling' + 'CI/CD pipelines' -> 'CI/CD'
                    names[k] = names[k][:len(a)]


def gaps(s, limit: int = 25) -> dict:
    """Requirements your facts don't cover, ranked by how many of your open jobs ask for them."""
    bk = bankmod.load()
    _, facts, allowed = _fact_library(bk)
    covered = " ".join(t for _, t in facts.values()).lower() + " " + " ".join(allowed).lower()
    seen_in: dict[str, set] = {}
    names: dict[str, str] = {}
    for d in s.scalars(select(Document).where(Document.kind == "resume_tex")):
        m = d.meta or {}
        label = " · ".join(x for x in (m.get("title", ""), m.get("company", "")) if x)
        for t in m.get("missing") or []:
            t = _norm(t)
            if not t or len(t) > 40 or _SKIP.search(t):
                continue
            k = t.lower()
            names.setdefault(k, t)
            seen_in.setdefault(k, set()).add(label or f"resume {d.id}")
    for g in bk.get("skills", {}).get("gaps", []):
        names.setdefault(g.lower(), g)
        seen_in.setdefault(g.lower(), set())
    _merge(names, seen_in)
    jobs = s.execute(select(Job.id, Job.title, Job.description).where(
        Job.dismissed.is_(False), Job.status == "open", Job.description.is_not(None),
        (Job.eligibility.is_(None)) | (Job.eligibility != "no"))).all()
    rows = []
    for k, name in names.items():
        if k in covered and _rx(name).search(covered):
            continue  # you've since added a fact or skill for it
        rx = _rx(_core(name) if len(_core(name)) > 2 else name)
        hits = [title for _, title, desc in jobs if rx.search(desc or "")]
        rows.append({"term": name, "jobs": len(hits), "resumes": len(seen_in[k]), "examples": sorted(seen_in[k])[:3],
                     "job_examples": [t for t, _ in Counter(hits).most_common(3)]})
    rows.sort(key=lambda r: (-(r["jobs"] + 2 * r["resumes"]), r["term"].lower()))
    rows = [r for r in rows if r["jobs"] or r["resumes"]][:limit]
    return {"gaps": rows, "open_jobs": len(jobs)}


# ---------------- shared AI call ----------------
def _ai(s, settings: dict, model_id: str, task: str, system: str, library: str, user: str, schema: dict, out_est: int = 3000):
    model_id = model_id or ai_models.usable(settings)
    if model_id not in ai_models.BY_ID:
        raise ValueError("Unknown model")
    provider, model = ai_models.split(model_id)
    pi, po = ai_models.price(model_id)
    est = ((len(system) + len(library) + len(user)) // 3) / 1e6 * pi + out_est / 1e6 * po
    budget.check(s, settings, "ai", est, confirmed=True, provider=provider)
    s.commit()  # free the DB connection while the AI works
    try:
        data, tin, tout, secs = ai_models.call(model_id, system, library, user, schema, max_tokens=8000)
    except ai_models.ModelError as e:
        s.add(LLMCall(provider=provider, model=model, task=task, est_cost=est, status=f"error: {str(e)[:120]}"))
        s.commit()
        raise ValueError(str(e)) from e
    cost = ai_models.cost(model_id, tin, tout)
    s.add(LLMCall(provider=provider, model=model, task=task, tokens_in=tin, tokens_out=tout, est_cost=est, cost=cost, status="ok"))
    budget.record(s, "ai", cost, f"{task}:{model}", provider)
    return data, {"model": model_id, "model_label": ai_models.BY_ID[model_id]["label"], "cost": round(cost, 5), "seconds": round(secs, 1)}


def _problems(text: str, source: str, vocab: list[str], gap_list: list[str]) -> list[str]:
    """What a suggestion says that its source doesn't: numbers, or skills/tools named nowhere in the source."""
    out = []
    extra = bankmod.numbers(text) - bankmod.numbers(source)
    if extra:
        out.append(f"number {', '.join(sorted(extra))} isn't in what you wrote")
    named = [v for v in dict.fromkeys(vocab + gap_list) if len(v) > 1 and _rx(v).search(text) and not _rx(v).search(source)]
    if named:
        out.append(f"mentions {', '.join(named[:4])}, which isn't in what you wrote")
    return out


def _vocab(bk: dict) -> tuple[list[str], list[str]]:
    _, _, allowed = _fact_library(bk)
    sk = bk.get("skills", {})
    return [a for a in allowed if a.lower() not in {"c", "r"}], list(sk.get("gaps", []))


# ---------------- 2. project ideas ----------------
IDEAS_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["ideas"],
    "properties": {"ideas": {"type": "array", "items": {"type": "object", "additionalProperties": False,
        "required": ["title", "gaps_covered", "builds_on", "why", "steps", "effort", "proof"],
        "properties": {
            "title": {"type": "string"},
            "gaps_covered": {"type": "array", "items": {"type": "string"}},
            "builds_on": {"type": "string", "description": "entry_id of an existing project to extend, or '' for a new project"},
            "why": {"type": "string"},
            "steps": {"type": "array", "items": {"type": "string"}},
            "effort": {"type": "string", "description": "e.g. 'one weekend', '1-2 weeks of evenings'"},
            "proof": {"type": "array", "items": {"type": "string"}}}}}},
}
IDEAS_SYSTEM = """You are a career coach for a student or new graduate looking for internships and entry-level tech jobs.
You get the candidate's real experience and skills, and a list of requirements that keep showing up in jobs they want but
that their experience doesn't cover yet. Suggest 3-5 small, real projects the candidate could BUILD to close those gaps.

- Prefer extending a project they already have (set builds_on to its entry id) over starting from scratch: it is faster
  and makes a stronger story. Use '' only when no existing project fits.
- Each idea covers 2-4 of the gaps, ideally the most common ones first, and fits their current skills.
- Keep each one achievable by one person in a weekend to two weeks of evenings, with free tools or free tiers.
- steps: 4-7 concrete steps, specific enough to start today (name the tools and what to build).
- why: one sentence on why employers care, tied to the gaps.
- proof: 2-3 resume bullets the candidate could honestly write AFTER finishing. Put anything they must measure
  themselves in square brackets, e.g. "cutting deploy time from [X] to [Y] minutes". Never present the project as done.
- Plain language, no buzzwords, plain punctuation."""


def ideas(s, settings: dict, terms: list[str], model: str = "") -> dict:
    bk = bankmod.load()
    library, facts, _ = _fact_library(bk)
    if not facts:
        raise ValueError("Your facts are empty. Add some in Your facts first.")
    if not terms:
        terms = [g["term"] for g in gaps(s, 10)["gaps"]]
    if not terms:
        raise ValueError("No gaps found yet. Tailor a resume or two first, so the app learns what jobs ask for.")
    report = {g["term"].lower(): g for g in gaps(s, 60)["gaps"]}
    lines = [f"- {t}" + (f" (asked for by {report[t.lower()]['jobs']} open jobs)" if t.lower() in report else "") for t in terms[:12]]
    user = "GAPS TO CLOSE (most common first):\n" + "\n".join(lines)
    data, run = _ai(s, settings, model, "project_ideas", IDEAS_SYSTEM, library, user, IDEAS_SCHEMA)
    titles = {e["id"]: e["title"] for e in bk["entries"]}
    out = []
    for i in data.get("ideas") or []:
        if not isinstance(i, dict) or not i.get("title"):
            continue
        b = i.get("builds_on") if i.get("builds_on") in titles else ""
        out.append({"title": str(i["title"]), "gaps_covered": [str(x) for x in i.get("gaps_covered") or []], "builds_on": b,
                    "builds_on_title": titles.get(b, ""), "why": str(i.get("why", "")), "steps": [str(x) for x in i.get("steps") or []],
                    "effort": str(i.get("effort", "")), "proof": [str(x) for x in i.get("proof") or []]})
    content = {"gaps": terms[:12], "ideas": out, "run": run}
    row = AIOutput(kind="project_ideas", model=run["model"], content=content)
    s.add(row)
    s.flush()
    return {"id": row.id, **content, "created_at": row.created_at.isoformat() if row.created_at else None}


def saved_ideas(s, limit: int = 5) -> list[dict]:
    rows = s.scalars(select(AIOutput).where(AIOutput.kind == "project_ideas").order_by(AIOutput.id.desc()).limit(limit))
    return [{"id": r.id, **(r.content or {}), "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]


# ---------------- 3. fact writer ----------------
WRITE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["facts", "questions"],
    "properties": {"facts": {"type": "array", "items": {"type": "string"}}, "questions": {"type": "array", "items": {"type": "string"}}},
}
WRITE_SYSTEM = """You turn a candidate's plain description of their own work into resume facts (strong bullets).
Use ONLY what the description says. Never add a number, tool, skill, result, team size or scope that isn't in it.

- Write 1-5 facts, one idea each, 100-190 characters: action verb + what was built or done + how (tools) + result.
- Lead with the result when the description gives a measurable one ("Cut deploy time 60% by ...").
- Present tense if the work is ongoing (the entry dates end in "Present"), past tense otherwise.
- No buzzwords (robust, seamless, cutting-edge, leveraged, spearheaded), no first person, plain punctuation.
- questions: 0-4 short questions whose answers would make the facts stronger, mainly missing numbers (how many users,
  records, hours saved, % faster) or missing tools. Ask instead of guessing."""


def write_facts(s, settings: dict, entry_id: str, description: str, model: str = "") -> dict:
    description = (description or "").strip()
    if len(description) < 20:
        raise ValueError("Describe what you did in a sentence or two first.")
    bk = bankmod.load()
    e = next((x for x in bk["entries"] if x["id"] == entry_id), None)
    if not e:
        raise ValueError("Entry not found")
    existing = [v["text"] for v in e.get("variants", []) if v.get("status") == "approved"]
    user = (f"ENTRY: {e['title']} | {e.get('org', '')} | {e.get('dates', '')} | {e.get('subtitle', '')}\n"
            f"FACTS IT ALREADY HAS (don't repeat these):\n" + "\n".join(f"- {t}" for t in existing[:20]) +
            f"\n\nTHE CANDIDATE'S DESCRIPTION OF WHAT THEY DID:\n{description[:4000]}")
    data, run = _ai(s, settings, model, "write_facts", WRITE_SYSTEM, "", user, WRITE_SCHEMA, 1200)
    vocab, gap_list = _vocab(bk)
    src = description + " " + e.get("subtitle", "") + " " + e["title"]
    out = [{"text": t.strip(), "problems": _problems(t, src, vocab, gap_list)} for t in data.get("facts") or [] if isinstance(t, str) and t.strip()]
    return {"entry_id": entry_id, "facts": out, "questions": [q for q in data.get("questions") or [] if isinstance(q, str)][:4], "run": run}


# ---------------- 4. stronger wording ----------------
REWRITE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["rewrites"],
    "properties": {"rewrites": {"type": "array", "items": {"type": "object", "additionalProperties": False,
        "required": ["fact_id", "text", "why"],
        "properties": {"fact_id": {"type": "string"}, "text": {"type": "string"}, "why": {"type": "string"}}}}},
}
REWRITE_SYSTEM = """You improve the wording of a candidate's existing resume facts. Each rewrite must say exactly what
the original says, only better: never add a number, tool, skill, result, team size or scope that isn't in the original.

Make a fact stronger by: a specific action verb instead of a weak one (helped, worked on, responsible for, utilized);
putting a measurable result first when the original has one; naming the tools the original names; cutting filler and
buzzwords; one idea per fact, 100-190 characters; plain punctuation. If a TARGET JOB is given, use its exact wording for
things the original truly shows (e.g. "data visualization" for dashboards), but don't force it.

Only return facts you can clearly improve; skip ones that are already strong. why: a few words on what got better."""


def rewrite_facts(s, settings: dict, entry_id: str, jd: str = "", model: str = "") -> dict:
    bk = bankmod.load()
    e = next((x for x in bk["entries"] if x["id"] == entry_id), None)
    if not e:
        raise ValueError("Entry not found")
    vs = {v["id"]: v["text"] for v in e.get("variants", []) if v.get("status") == "approved"}
    if not vs:
        raise ValueError("This entry has no ticked facts to improve.")
    user = (f"ENTRY: {e['title']} | {e.get('org', '')} | {e.get('dates', '')}\nFACTS:\n" + "\n".join(f"{k}: {t}" for k, t in vs.items())
            + (f"\n\nTARGET JOB:\n{jd.strip()[:8000]}" if jd.strip() else ""))
    data, run = _ai(s, settings, model, "rewrite_facts", REWRITE_SYSTEM, "", user, REWRITE_SCHEMA, 2500)
    vocab, gap_list = _vocab(bk)
    out = []
    for r in data.get("rewrites") or []:
        if not isinstance(r, dict) or r.get("fact_id") not in vs or not str(r.get("text", "")).strip():
            continue
        orig, new = vs[r["fact_id"]], str(r["text"]).strip()
        if new == orig:
            continue
        out.append({"fact_id": r["fact_id"], "original": orig, "text": new, "why": str(r.get("why", "")),
                    "problems": _problems(new, orig, vocab, gap_list)})
    return {"entry_id": entry_id, "rewrites": out, "run": run}
