"""Resume Studio: paste a job description -> Claude writes a tailored one-page resume from your facts only ->
LaTeX (your own template) -> PDF -> you apply -> "I applied" records the application with that exact resume.

Integrity: Claude only sees the facts that are ON in Your facts, and must cite the fact ids behind every bullet.
Code then checks each bullet: every number must appear in the facts it cites, and it may not name a skill your profile
lists as a gap unless a cited fact does. A bullet that fails is replaced by the cited fact's own wording. Skills not
found in your profile or facts are dropped. Nothing about you is invented.
"""
from __future__ import annotations

import json
import re
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from rapidfuzz import fuzz

from . import ai_models, budget, chatgpt, documents, latex
from . import bank as bankmod
from .facts import _gaps_mentioned
from .models import LLMCall

SCHEMA = {
    "type": "object",
    "properties": {
        "evidence": {"type": "array", "description": "Your worksheet, filled in first: the posting's 8-10 most important needs, most important first",
                     "items": {"type": "object", "properties": {
                         "need": {"type": "string", "description": "The requirement or duty, in the posting's words"},
                         "fact_ids": {"type": "array", "items": {"type": "string"}, "description": "The 1-3 library facts that prove it best; [] if none do"}},
                         "required": ["need", "fact_ids"], "additionalProperties": False}},
        "company": {"type": "string", "description": "Employer name from the posting ('' if not stated)"},
        "job_title": {"type": "string", "description": "Job title from the posting"},
        "headline_title": {"type": "string", "description": "One-line target title for the resume header, e.g. 'Data Analyst'"},
        "headline_skills": {"type": "array", "items": {"type": "string"}, "description": "3-6 of the candidate's skills most relevant to the job"},
        "experience_section_name": {"type": "string"},
        "projects_section_name": {"type": "string"},
        "skill_lines": {"type": "array", "items": {"type": "object", "properties": {
            "label": {"type": "string"}, "items": {"type": "array", "items": {"type": "string"}}},
            "required": ["label", "items"], "additionalProperties": False}},
        "experience": {"type": "array", "items": {"$ref": "#/$defs/entry"}},
        "projects": {"type": "array", "items": {"$ref": "#/$defs/entry"}},
        "matched_keywords": {"type": "array", "items": {"type": "string"}},
        "missing_keywords": {"type": "array", "items": {"type": "string"},
                             "description": "Important requirements in the posting the candidate's facts don't support"},
    },
    "required": ["evidence", "company", "job_title", "headline_title", "headline_skills", "experience_section_name", "projects_section_name",
                 "skill_lines", "experience", "projects", "matched_keywords", "missing_keywords"],
    "additionalProperties": False,
    "$defs": {"entry": {"type": "object", "properties": {
        "entry_id": {"type": "string"},
        "bullets": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"}, "fact_ids": {"type": "array", "items": {"type": "string"}}},
            "required": ["text", "fact_ids"], "additionalProperties": False}}},
        "required": ["entry_id", "bullets"], "additionalProperties": False}},
}

SYSTEM = """You are an expert technical resume writer. You tailor a one-page resume for a specific job posting for a
student / new-grad candidate, using ONLY the candidate's fact library.

HARD RULES (breaking them harms the candidate; a checker enforces them and replaces bullets that break them):
- Every bullet must be supported by the facts it cites in fact_ids (ids from the library, belonging to that same entry).
- Never add a number, metric, tool, technology, employer, title, team size, date or outcome that the cited facts don't state.
  You may round nothing and convert nothing. Rephrase, combine and reorder freely; emphasise what the job values.
- Use only entries (entry_id) from the library. Keep their titles/dates; you choose which entries to include and in what order.
- Skills lines and headline skills: only skills that appear in the library (skills list, entry tech, or fact text).
- Put requirements the candidate can't back up in missing_keywords. Don't hint at them in the resume.
- Keep the fact's caution. If it says estimated, projected, simulated, about or up to, the bullet says so too. When two
  facts give the same result, one as achieved and one as projected or simulated, use the cautious one.
- A number stays with the work it was measured on. When you combine facts, never attach one fact's number, scale or
  result to another fact's action.
- Follow the posting's own resume instructions. If it asks for all previous employment or volunteer work, include EVERY
  experience entry in the library (one bullet is enough for the least relevant), whatever STEP 2 says about leaving out.

STEP 1 - READ THE POSTING AND FILL IN `evidence` FIRST. List the 8-10 things this employer cares about most (core tools,
the kind of work, the domain, soft skills they repeat), most important first. For each, search the WHOLE library, every
entry from top to bottom, and note the 1-3 facts that prove it best, preferring facts with a strong number. Write [] when
nothing proves it, and put that need in missing_keywords. Then write the page from this worksheet: every need that has
proof must be visible in at least one bullet, the most important needs in the first bullets of the first entries.

STEP 2 - CHOOSE (less is more: a few strong, relevant items beat many average ones).
- Hunt for impact first: scan the WHOLE library for the strongest quantified facts ($ amounts, % changes, time saved,
  records/users/scale, accuracy) and the most distinctive specifics. Every one that is relevant to this job belongs on
  the page; a strong number beats a generic bullet. Don't stop at the first facts of each entry.
- Cover the requirements: each of the employer's top requirements should be proven by at least one bullet. Where the
  posting names a duty (deploy, monitor, reconcile, secure, present, test), pick facts that show exactly that duty and
  use the posting's verb when the fact supports it.
- Match the employer's domain: for a bank, finance or audit role prefer facts about reconciliation, financial data,
  accuracy and compliance; for DevOps/IT prefer deployment, automation, security, monitoring and testing; for data
  roles prefer SQL, ETL, validation, dashboards and stakeholder reporting; for software roles prefer what was built,
  shipped and tested. Non-technical jobs keep 1-2 bullets showing the transferable skills the posting asks for.
- experience: the 2-3 most relevant roles, 2-4 bullets each; projects: the 4-5 most relevant projects, 2-3 bullets each.
- The page must end up full: write 19-21 bullets in total, never fewer than 18. Count them before you answer. Extra
  bullets are trimmed automatically; missing ones leave white space or get filled with weaker text.
- Leave out entries and facts that don't help for THIS job (e.g. embedded hardware work for a finance analyst role)
  unless nothing more relevant exists. Prefer the entries that prove the posting's top requirements.
- Order entries and bullets most-relevant first: the last bullets are cut first if the page overflows.

STEP 3 - WRITE EACH BULLET AS AN ACCOMPLISHMENT (career-centre standard: action + what + result, "accomplished X, as
measured by Y, by doing Z"):
- Open with a strong, specific action verb for the candidate's OWN contribution (Built, Automated, Designed, Reduced,
  Analyzed, Led ...). Never "Responsible for", "Helped", "Worked on", "Assisted with", "Utilized", "Participated in".
- Say WHAT was built or done concretely (what it does, for whom, at what scale) and HOW (the key tools, named once).
- Name concrete specifics the facts give instead of summarising them: "postings from Ashby, Greenhouse, Lever and
  the TheirStack API", not "postings from several sources"; "FP-Growth (71% confidence)", not "pattern mining".
- A fact that packs two different strengths the job wants (e.g. deployment AND security) may become two bullets.
- Leave out numbers a recruiter would read as weak (a model accuracy near 50%, a tiny gain): use another fact, or
  describe the method without the number.
- Give the RESULT or scale when a cited fact has one (time saved, % change, records, users, accuracy). If the number is
  the most impressive part, lead with it ("Cut manual review time 40% by ...").
- Keep the scale next to the result when the facts describe the same work: "Cut manual review time 40% by automating
  reconciliation of 10,000+ daily records in Python and Bash" beats the same line without the 10,000+.
- End on the result, a number or a concrete detail. Cut endings that only praise the work or restate its purpose
  ("ensuring data integrity", "to support decision-making", "so reporting rests on clean data", "for stakeholder review").
- Rewrite, don't copy: library facts are raw notes, often wordy. Every bullet should be tighter than the fact behind it.
- Each bullet stands alone: name the thing instead of "it"/"this"/"the project".
- One idea per bullet, at most about 190 characters (two printed lines). A tight single line beats a padded two-liner:
  cut trailing phrases that add no information ("for enterprise reporting models", "across cross-functional teams").
- No buzzwords or empty adjectives: seamless, robust, cutting-edge, comprehensive, rigorous, dynamic, innovative,
  synergy, passionate, leveraged, spearheaded-everything. Plain, specific and confident.
- No repeats: never two bullets about the same work or the same number anywhere on the page. Two facts that
  describe the same thing (e.g. two descriptions of one dashboard) become ONE bullet citing both fact ids. Don't open two bullets
  in one entry with the same verb, and use any verb at most twice on the page.
- Tense: present tense for EVERY bullet of an entry whose dates end in "Present" - projects included (Build, Lead,
  Deploy, Maintain) - and past tense for all other entries. Never mix tenses inside one entry.
- Never inflate scope: don't turn "led data engineering" into "led a team", or add "managed", "team of", "senior",
  "production" unless the cited fact says it.
- No first person, no article as the first word (inside the bullet write normal grammatical English), plain punctuation
  (ordinary hyphen "-", no special Unicode symbols or emoji).

- MERGE to make strong lines. The library often splits one piece of work over several facts: one says what was built, another
  the tools, another the scale or the result. Before writing each bullet, look through the same entry for a second fact
  about the SAME piece of work, and write one line from both, citing both ids. Expect 5-8 bullets on the page to cite two
  or more facts. If the second fact is about different work, don't merge: write two bullets or pick one.

WORKED EXAMPLES (another person's facts, only to show the method; never use their content):
  Facts: x-f1 "Responsible for a script that was developed in Python to help the team with checking invoices for errors"
         x-f2 "The invoice script handled about 3,000 invoices per month"  x-f3 "Checking time went from 6 hours to 2 hours"
  Bad:   "Developed a Python script to check invoices, ensuring accuracy for the finance team" (scale and result lost, empty ending)
  Good:  "Cut invoice checking from 6 hours to 2 with a Python script that tests about 3,000 invoices per month for errors"
         fact_ids: x-f1, x-f2, x-f3 (same work, so what + how + scale + result fit in one line; "about" is kept)
  Facts: y-f1 "Built a dashboard in Power BI for 12 store managers"  y-f4 "Forecast model had 94% accuracy"
  Bad:   "Built a Power BI dashboard with 94% accuracy for 12 store managers" (94% belongs to the model, not the dashboard)
  Good:  two bullets, one from each fact
  Fact:  z-f2 "Projected to reduce cloud spend by an estimated 18% through rightsizing of over-provisioned instances"
  Bad:   "Reduced cloud spend 18% by rightsizing instances"   Good: "Identified an estimated 18% cut in cloud spend by
         rightsizing over-provisioned instances"

STEP 4 - KEYWORDS, HONESTLY. Use the posting's exact wording for a requirement once, where a fact truly supports it
(in a bullet or the skills). Mirror their terms (e.g. "data visualization" if they say it and the facts show dashboards).
Don't stuff keywords or repeat a term for frequency; a recruiter reads every line.

STEP 5 - HEADER AND SKILLS.
- headline_title: 2-6 words, the role noun the posting uses, without year, season, duration, location, team or
  requisition codes (e.g. "Data Analyst Intern", not "2027 Wealth Management Summer Data Analyst (4 months)").
- headline_skills: the 4-6 skills from the library most relevant to this job, short names only (no parentheses);
  no item that repeats another. Together with headline_title they must fit on one line.
- skill_lines: 3-4 lines with short, job-relevant labels, 4-8 items each, most relevant line and item first. Every skill
  appears once in the skill lines, INCLUDING the ones named in the header (Python, SQL ... must be listed here too):
  never list both "Bash" and "Bash/Linux", or "Python" and "Python (Pandas, NumPy)".
  Leave out tools that don't matter for this job. List tools, languages and named methods only: no soft skills and no
  activities (Troubleshooting, Code Reviews, Documentation, Collaboration); show those in bullets.
- Section names: short, may match the job's field (e.g. "Data & Analytics Experience", "Data & AI Projects").

Before answering, check the page as the recruiter would:
1. Is each top requirement of the posting proven by a bullet?  2. Are the strongest relevant numbers from the library
all on the page?  3. Is every line specific, true to its facts, and different from every other line?  4. Does every
bullet of a "Present" entry start with a present-tense verb, and every other bullet with a past-tense verb, with any
second verb in the line in the same tense?  5. Are there at least 18 bullets?  6. Is every "estimated", "projected" and
"simulated" from the facts still there?  7. Did you follow every resume instruction in the posting?
8. Does every need in `evidence` that has proof show up in a bullet?  9. Do at least 5 bullets merge two or more facts
about the same work, and does each number still describe the work it was measured on?  10. Is any bullet still the fact's
own wording, or does any end in praise or purpose instead of a result or a detail?
Fix anything that fails."""

REPAIR = """

A reviewer checked your draft below and found the problems listed after it. Return the complete resume again in the same
format with every problem fixed. Keep the lines that have no problem exactly as they are. All the rules above still
apply: fix a line only with what the library's facts say, and if a fact can't support the fix, use a different fact."""


def _fact_library(bk: dict) -> tuple[str, dict, list[str]]:
    """Text for the model, {fact_id: (entry_id, text)}, and the allowed-skills vocabulary."""
    facts, out = {}, []
    for e in bk["entries"]:
        rows = [(f"{e['id']}-f{i + 1}", t) for i, t in enumerate(e.get("facts") or [])]
        rows += [(v["id"], v["text"]) for v in e.get("variants", []) if v.get("status") == "approved"]
        if not rows:
            continue
        for fid, t in rows:
            facts[fid] = (e["id"], t)
        head = f"[{e['id']}] {e['section'].upper()}: {e['title']} | {e.get('org', '')} | {e.get('dates', '')}"
        if e.get("subtitle"):
            head += f" | {e['subtitle']}"
        if e.get("tech"):
            head += f" | tech: {', '.join(e['tech'])}"
        out.append(head + "\n" + "\n".join(f"  {fid}: {t}" for fid, t in rows))
    sk = bk.get("skills", {})
    skills = [*sk.get("strong", []), *sk.get("working", []), *sk.get("exposure", [])]
    skills += [i for sl in bk.get("skill_lines", []) for i in sl.get("items", [])]
    used = {eid for eid, _ in facts.values()}
    skills += [t for e in bk["entries"] if e["id"] in used for t in e.get("tech") or []]
    edu = "; ".join(f"{e.get('degree', '')}, {e.get('school', '')} ({e.get('dates', '')})" for e in bk.get("education", []))
    text = (f"EDUCATION: {edu}\nSKILLS: {', '.join(dict.fromkeys(skills))}\n"
            f"SKILLS THE CANDIDATE DOES NOT HAVE (never claim): {', '.join(sk.get('gaps', []))}\n\nENTRIES:\n" + "\n\n".join(out))
    return text, facts, list(dict.fromkeys(skills))


def _call_model(s, settings, model_id: str, library: str, jd: str, company: str, title: str, extra: str = "", fast: bool = False) -> tuple[dict, dict]:
    """Ask the chosen model for a plan (`extra`: the correction round, which gets the longer thinking). Returns (plan, run info: model, cost, seconds, tokens)."""
    user = (f"Company: {company or '(read it from the posting)'}\nJob title: {title or '(read it from the posting)'}\n\n"
            f"JOB POSTING:\n{jd.strip()[:20000]}{extra}")
    provider, model = ai_models.split(model_id)
    if provider == "openai" and (why := chatgpt.refuses(settings)):  # you chose your ChatGPT plan: don't use the paid key instead
        raise chatgpt.PlanLimit(why)
    plan_pays = ai_models.on_plan(model_id)
    pi, po = ai_models.price(model_id)
    est = (((len(SYSTEM) + len(library) + len(user)) // 3) / 1e6 * pi + 9000 / 1e6 * po) * (ai_models.FAST.get(model_id, 1) if fast else 1)
    budget.check(s, settings, "ai", est, confirmed=True, provider=provider)
    s.commit()  # hand the DB connection back while the AI works (up to a few minutes); parallel runs would exhaust the pool
    try:
        plan, tin, tout, secs = ai_models.call(model_id, SYSTEM, library, user, SCHEMA, quick=not extra, fast=fast, **({"plan": True} if plan_pays else {}))
    except ai_models.ModelError as e:
        s.add(LLMCall(provider=provider, model=model, task="tailor", est_cost=est, status=f"error: {str(e)[:120]}"))
        raise
    cost = 0.0 if plan_pays else ai_models.cost(model_id, tin, tout, fast)
    s.add(LLMCall(provider=provider, model=model, task="tailor", tokens_in=tin, tokens_out=tout, est_cost=est, cost=cost, status="ok"))
    budget.record(s, "ai", cost, f"tailor:{model}", provider)
    return _normalize(plan), {"model": model_id, "model_label": ai_models.BY_ID[model_id]["label"], "cost": round(cost, 5),
                              "seconds": round(secs, 1), "tokens_in": tin, "tokens_out": tout, **({"plan": True} if plan_pays else {})}


def _normalize(plan: dict) -> dict:
    """Weaker models sometimes drop or mistype fields; give every field a safe value before checking."""
    out = dict(plan)
    for k in ("company", "job_title", "headline_title", "experience_section_name", "projects_section_name"):
        out[k] = out.get(k) if isinstance(out.get(k), str) else ""
    for k in ("headline_skills", "matched_keywords", "missing_keywords"):
        out[k] = [x for x in out.get(k) or [] if isinstance(x, str)] if isinstance(out.get(k), list) else []
    out["skill_lines"] = [{"label": str(x.get("label", "")), "items": [i for i in x.get("items") or [] if isinstance(i, str)]}
                          for x in out.get("skill_lines") or [] if isinstance(x, dict)]
    for k in ("experience", "projects"):
        ents = []
        for e in out.get(k) or []:
            if not isinstance(e, dict) or not isinstance(e.get("entry_id"), str):
                continue
            bl = [{"text": b["text"], "fact_ids": [f for f in b.get("fact_ids") or [] if isinstance(f, str)]}
                  for b in e.get("bullets") or [] if isinstance(b, dict) and isinstance(b.get("text"), str)]
            ents.append({"entry_id": e["entry_id"], "bullets": bl})
        out[k] = ents
    return out


def _parts(skill: str) -> set[str]:
    """The names inside one skill: "Excel (XLOOKUP, Pivot Tables)" -> excel, xlookup, pivot tables; "Bash/Linux" -> bash, linux."""
    return {p.strip().lower() for p in re.split(r"[/(),]", skill) if p.strip()}


def _skill_ok(item: str, allowed: list[str], fact_text: str) -> bool:
    i = item.lower()
    if any(i == a.lower() or fuzz.token_set_ratio(i, a.lower()) >= 90 or i in _parts(a) for a in allowed):
        return True
    return len(i) > 2 and i in fact_text.lower()


_HEDGE = re.compile(r"\b(estimated|projected|projecting|projects?|simulated|expected|potential)\b", re.I)


def _unhedged(text: str, cited: list[str]) -> set[str]:
    """Numbers the bullet states as achieved although every cited fact that has them calls them estimated/projected/simulated."""
    if _HEDGE.search(text):
        return set()
    return {n for n in bankmod.numbers(text)
            if (src := [c for c in cited if n in bankmod.numbers(c)]) and all(_near_hedge(c, n) for c in src)}


def _near_hedge(fact: str, number: str) -> bool:
    """True if a hedge word sits in the same clause as the number."""
    return any(_HEDGE.search(cl) and number in bankmod.numbers(cl) for cl in re.split(r"[;,](?!\d)", fact))


def check(plan: dict, bk: dict, facts: dict, allowed: list[str]) -> tuple[dict, list[str]]:
    """Enforce the integrity rules on the model's plan. Returns (clean plan, human-readable fixes made)."""
    fixes, entries = [], {e["id"]: e for e in bk["entries"]}
    lacking = bk.get("skills", {}).get("gaps", [])  # the library's own "never claim" list, not only the profile's
    all_fact_text = " ".join(t for _, t in facts.values())
    for sec in ("experience", "projects"):
        kept = []
        for ent in plan.get(sec, []):
            e = entries.get(ent.get("entry_id"))
            if not e:
                fixes.append(f"Dropped an unknown entry '{ent.get('entry_id')}'.")
                continue
            bullets = []
            for b in ent.get("bullets", []):
                cited = [facts[f][1] for f in b.get("fact_ids", []) if f in facts and facts[f][0] == e["id"]]
                if not cited:
                    fixes.append(f"{e['title']}: dropped a bullet with no valid source fact.")
                    continue
                text, src = b["text"].strip(), " ".join(cited)
                extra = bankmod.numbers(text) - bankmod.numbers(src)
                gaps = [g for g in _gaps_mentioned(text, lacking) if g not in _gaps_mentioned(src, lacking)]
                hedged = _unhedged(text, cited)
                if extra or gaps or hedged:
                    why = (f"number {', '.join(sorted(extra))} isn't in the source fact" if extra else
                           f"it named {', '.join(gaps)}, which isn't in the source fact" if gaps else
                           f"your fact calls {', '.join(sorted(hedged))} an estimate or projection")
                    fixes.append(f"{e['title']}: replaced a bullet with your original wording ({why}).")
                    text = next((c for c in cited if hedged & bankmod.numbers(c)), cited[0])
                if text not in cited:
                    fixes.append(f"{e['title']}: kept the approved source wording for an unverified rewrite.")
                    text = cited[0]
                bullets.append(_tense(latex.plain(text), "present" in (e.get("dates") or "").lower()))
            if bullets:
                kept.append({"entry": e, "bullets": bullets})
        plan[sec] = kept
    for sl in plan.get("skill_lines", []):
        bad = [i for i in sl["items"] if not _skill_ok(i, allowed, all_fact_text)]
        if bad:
            fixes.append(f"Removed skills not in your profile or facts: {', '.join(bad)}.")
        sl["items"] = [i for i in sl["items"] if i not in bad]
    for msg in _drop_repeated_results(plan):
        fixes.append(msg)
    dupes = _dedupe_skills(plan.get("skill_lines", []))
    if dupes:
        fixes.append(f"Removed repeated skills: {', '.join(dupes)}.")
    plan["skill_lines"] = [sl for sl in plan.get("skill_lines", []) if sl["items"]]
    # headline skills stay short so the line fits: "Excel (XLOOKUP, Pivot Tables)" -> "Excel"
    hs = [re.sub(r"\s*\([^)]*\)", "", latex.plain(i)).strip() for i in plan.get("headline_skills", []) if _skill_ok(i, allowed, all_fact_text)]
    hs = [i for i in dict.fromkeys(hs) if i]
    plan["headline_skills"] = [i for n, i in enumerate(hs) if not any(_toks(i) <= _toks(j) and (_toks(i) < _toks(j) or m < n)
                                                                    for m, j in enumerate(hs) if m != n)][:6]
    # some models leave a skill out of the skills section because the header already names it; readers look for it in both
    if plan["skill_lines"]:
        listed = " ".join(i for sl in plan["skill_lines"] for i in sl["items"]).lower()
        lost = [i for i in plan["headline_skills"] if not re.search(r"(?<!\w)" + re.escape(i.lower()) + r"(?!\w)", listed)]
        if lost:
            plan["skill_lines"].insert(0, {"label": "Core Skills", "items": lost})
    for k in ("headline_title", "experience_section_name", "projects_section_name"):
        plan[k] = latex.plain(plan.get(k, ""))
    return plan, fixes


# A line that ends by praising the work or restating why it exists, instead of on a result or a detail.
_EMPTY_END = re.compile(r"(?:,| to| and| while| for| so)\s+(ensur\w+|support\w*|enabl\w+|allow\w*|facilitat\w+|improv\w+|enhanc\w+|driv\w+|promot\w+|foster\w*|"
                        r"provid\w+|stakeholder|business|enterprise|better|future|decision)\b[^,;]*$", re.I)
_OPENERS = re.compile(r"^(responsible|helped|worked on|assisted|utili[sz]ed|participated|involved|used|supported|contributed|the|a|an|my|i)\b", re.I)
_ACTIVITY = re.compile(r"\b(troubleshoot\w*|code reviews?|documentation|collaborat\w+|communicat\w+|problem.?solving|teamwork|leadership|time management|"
                       r"attention to detail|reporting|presentations?|critical thinking|adaptab\w+|stakeholder \w+)\b", re.I)


def review(plan: dict, bk: dict, facts: dict, allowed: list[str]) -> list[tuple[int, str]]:
    """Read a draft the way a strict editor would. Returns (weight, problem) for each fault: 3 = untrue or would be thrown out,
    1 = weaker than it could be. The same list is sent back to the model once, so a cheaper model gets to fix its own slips."""
    entries, out = {e["id"]: e for e in bk["entries"]}, []
    lacking, all_text = bk.get("skills", {}).get("gaps", []), " ".join(t for _, t in facts.values())
    total, used, verbs, merged = 0, set(), {}, 0
    for sec in ("experience", "projects"):
        for ent in plan.get(sec, []):
            e = entries.get(ent["entry_id"])
            if not e:
                out.append((3, f"{ent['entry_id']} is not an entry in the library."))
                continue
            present, pcts = "present" in (e.get("dates") or "").lower(), set()
            for b in ent["bullets"]:
                text, q = b["text"].strip(), f'"{b["text"].strip()}"'
                ids = [f for f in b["fact_ids"] if f in facts and facts[f][0] == e["id"]]
                cited = [facts[f][1] for f in ids]
                total, used = total + 1, used | set(ids)
                merged += len(ids) > 1
                if not cited:
                    out.append((3, f"{q} cites no fact of {e['id']}."))
                    continue
                src = " ".join(cited)
                if extra := bankmod.numbers(text) - bankmod.numbers(src):
                    out.append((3, f"{q}: {', '.join(sorted(extra))} is not in the facts it cites."))
                if gaps := [g for g in _gaps_mentioned(text, lacking) if g not in _gaps_mentioned(src, lacking)]:
                    out.append((3, f"{q} names {', '.join(gaps)}, which the candidate doesn't have."))
                if hedged := _unhedged(text, cited):
                    out.append((3, f"{q}: the fact calls {', '.join(sorted(hedged))} estimated, projected or simulated. Say so."))
                if _pcts(text) & pcts:
                    out.append((2, f"{q} repeats a result another bullet of {e['id']} already gives. Use a different fact."))
                pcts |= _pcts(text)
                if len(text) > 205:
                    out.append((1, f"{q} is {len(text)} characters. Cut it to 190 or fewer."))
                if _OPENERS.search(text):
                    out.append((1, f"{q} needs a strong action verb as its first word."))
                if weak := _WEAK.search(text):
                    out.append((1, f'{q}: replace the empty word "{weak[0]}" with a plain, specific one or drop it.'))
                if (end := _EMPTY_END.search(text)) and not re.search(r"\d", end[0]):
                    out.append((1, f'{q} ends on purpose or praise ("{end[0].strip(" ,")}"). End on a result, a number or a concrete detail.'))
                if len(ids) == 1 and len(cited[0]) > 165 and fuzz.ratio(text.lower().rstrip("."), cited[0].lower().rstrip(".")) >= 93:
                    out.append((1, f"{q} copies fact {ids[0]}. Rewrite it tighter."))
                if not re.search(r"\d", text) and (n := [f for f in ids if _strong_number(facts[f][1])]):
                    out.append((1, f'{q} leaves out the number in {n[0]} ("{facts[n[0]][1][:160]}"). Include it if it describes this work and is impressive.'))
                if present and (m := next((m for m in re.finditer(r"\band ([a-z]+)(?= (?:a|an|the|its|their|over|\d))", text) if m[1].endswith("ed") and m[1] in _PAST), None)):
                    out.append((1, f'{q}: this entry is current, so "{m[1]}" must be in the present tense too.'))
                v = re.match(r"[A-Za-z]+", text)
                if v:
                    v = v[0].lower()
                    verbs.setdefault(_PAST.get(v, v), []).append(q)
    for v, lines in verbs.items():
        if len(lines) > 2:
            out.append((1, f'{len(lines)} bullets open with "{v}". Give {lines[-1]} a different verb.'))
    if total < 18:
        out.append((2, f"There are only {total} bullets. Add {19 - total} or more from strong unused facts."))
    if merged < 4:
        out.append((2, f"Only {merged} bullets merge facts. Find 4-6 bullets whose entry has a second fact about the SAME work that adds its scale, tool or result, and write one line from both."))
    for ev in plan.get("evidence") or []:
        ids = [f for f in ev.get("fact_ids") or [] if f in facts] if isinstance(ev, dict) else []
        if ids and not used & set(ids):
            out.append((2, f'The posting wants "{ev.get("need")}" and {ids[0]} proves it ("{facts[ids[0]][1][:160]}"), but no bullet uses it.'))
    for sl in plan.get("skill_lines", []):
        for i in sl["items"]:
            if not _skill_ok(i, allowed, all_text):
                out.append((2, f'Skill "{i}" is not in the library. Remove it.'))
            elif _ACTIVITY.fullmatch(i.strip()):
                out.append((1, f'"{i}" is an activity, not a tool, language or method. Remove it from the skills.'))
    if not 3 <= len(plan.get("skill_lines", [])) <= 5:
        out.append((1, "Use 3 or 4 skill lines."))
    if re.search(r"\d|\(", plan.get("headline_title", "")):
        out.append((1, f'headline_title "{plan["headline_title"]}" must be the plain role name, without years, terms or codes.'))
    return out


def _strong_number(fact: str) -> bool:
    return bool(re.search(r"\d[\d,.]*\s?(%|\+|x\b|k\b|K\b|M\b|hours?\b|minutes?\b)|\$\s?\d|\d{1,3},\d{3}", fact)) and not re.search(r"\b5\d(\.\d+)?%", fact)


def improve(plan: dict, bk: dict, facts: dict, allowed: list[str], ask) -> tuple[dict, dict]:
    """One round of corrections. `ask(problems, plan)` returns a new plan; it is kept only if the reviewer likes it better."""
    found = review(plan, bk, facts, allowed)
    info = {"found": len(found), "left": len(found), "second_pass": False}
    if sum(w for w, _ in found) < REPAIR_AT:
        return plan, info
    better = ask([m for _, m in sorted(found, key=lambda x: -x[0])][:30], plan)
    if better:
        left = review(better, bk, facts, allowed)
        if sum(w for w, _ in left) < sum(w for w, _ in found) and sum(len(e["bullets"]) for s in ("experience", "projects") for e in better[s]) >= 15:
            return better, {"found": len(found), "left": len(left), "second_pass": True}
    return plan, info


def repair_note(problems: list[str], draft: dict) -> str:
    return f"{REPAIR}\n\nYOUR DRAFT:\n{json.dumps(draft, ensure_ascii=False)}\n\nPROBLEMS TO FIX:\n" + "\n".join(f"{n}. {p}" for n, p in enumerate(problems, 1))


REPAIR_AT = 4  # total weight of the reviewer's problems that is worth a second call


def _drop_repeated_results(plan: dict) -> list[str]:
    """The same % result in two bullets of one entry is the same achievement told twice: keep the first (most relevant) one.
    Two entries can share a percentage by coincidence (97.4% data integrity, 97.4% valid sensor capture), so those both stay."""
    msgs = []
    for sec in ("experience", "projects"):
        for c in plan.get(sec, []):
            seen, keep = set(), []
            for b in c["bullets"]:
                pcts = {x.replace(" ", "") for x in re.findall(r"\d+(?:\.\d+)?\s?%", b)} - {"100%"}  # 100% is too common to mean "same result"
                if pcts & seen and len(c["bullets"]) > 1:
                    msgs.append(f"{c['entry']['title']}: dropped a bullet repeating the {', '.join(sorted(pcts & seen))} result.")
                    continue
                seen |= pcts
                keep.append(b)
            c["bullets"] = keep
    return msgs


# Common resume verbs, past -> present. Only verbs listed here are changed; anything else is left as written.
_PAST = {"built": "build", "led": "lead", "ran": "run", "wrote": "write", "kept": "keep", "cut": "cut", "set": "set",
         "made": "make", "drove": "drive", "taught": "teach", "won": "win", "grew": "grow", "held": "hold", "brought": "bring",
         "found": "find", "sped": "speed", "oversaw": "oversee", "underwent": "undergo"}
_PAST.update({v + ("d" if v.endswith("e") else "ed"): v for v in (
    "automate create validate analyze integrate facilitate collaborate generate operate translate migrate calculate evaluate "
    "coordinate negotiate investigate consolidate demonstrate communicate simulate standardize optimize prioritize visualize "
    "organize summarize synthesize containerize reduce produce introduce raise compile manage resolve improve deliver "
    "achieve configure secure prepare streamline define enable scale serve supervise structure diagnose trace merge "
    "engineer develop implement design deploy architect author monitor maintain present document deploy launch train "
    "test model support conduct consult advise audit process extract transform load clean query report track flag "
    "detect benchmark refactor debug review research identify instrument schedule program script host stream render "
    "integrate expand boost lift strengthen establish publish construct collect classify cluster segment forecast "
    "predict explain mentor own cover reconcile ensure accelerate compute adopt pilot ingest rank parse filter capture export "
    "verify validate connect aggregate check score protect investigate resolve collect retrieve fetch segment").split()})
_PAST.update({"planned": "plan", "flagged": "flag", "performed": "perform", "added": "add", "logged": "log", "shipped": "ship", "mapped": "map", "scoped": "scope", "applied": "apply",
              "identified": "identify", "verified": "verify", "unified": "unify", "simplified": "simplify", "modified": "modify",
              "accompanied": "accompany", "studied": "study", "deployed": "deploy", "surveyed": "survey", "conveyed": "convey"})
_PRESENT = {v: k for k, v in _PAST.items() if k not in ("cut", "set")}


def _tense(text: str, present: bool) -> str:
    """Make the opening verb match the entry: present for entries that end in 'Present', past otherwise."""
    m = re.match(r"([A-Za-z]+)(.*)", text, re.S)
    if not m:
        return text
    w, rest = m.group(1), m.group(2)
    new = (_PAST if present else _PRESENT).get(w.lower())
    if not new or new == w.lower():
        return text
    return (new[:1].upper() + new[1:] if w[:1].isupper() else new) + rest


def _toks(s: str) -> frozenset:
    return frozenset(re.findall(r"[a-z0-9+#]+", s.lower()))


def _dedupe_skills(lines: list[dict]) -> list[str]:
    """Each skill once on the page: drop exact repeats, and items fully contained in a longer one
    ("Bash" next to "Bash/Linux", "Python" next to "Python (Pandas, NumPy)"). "SQL" stays next to "MS SQL Server": those
    are two skills. Returns what was dropped."""
    seen = [(li, n, latex.plain(i), _toks(i)) for li, sl in enumerate(lines) for n, i in enumerate(sl["items"])]
    drop = set()
    for x, (li, n, item, tk) in enumerate(seen):
        if not tk:
            drop.add((li, n))
            continue
        for y, (_, _, item2, tk2) in enumerate(seen):
            if y != x and (li, n) not in drop and ((tk < tk2 and item.strip().lower() in _parts(item2)) or (tk == tk2 and y < x)) and (seen[y][0], seen[y][1]) not in drop:
                drop.add((li, n))
                break
    gone = []
    for li, sl in enumerate(lines):
        gone += [i for n, i in enumerate(sl["items"]) if (li, n) in drop]
        sl["items"] = [latex.plain(i) for n, i in enumerate(sl["items"]) if (li, n) not in drop]
    return list(dict.fromkeys(gone))


def _doc(bk: dict, plan: dict) -> dict:
    def row(c):
        e = c["entry"]
        org = e.get("org", "") if e["section"] == "experience" else (e.get("subtitle") or e.get("org", ""))
        loc = e.get("location", "") if e["section"] == "experience" else (e.get("org") or e.get("location", ""))
        return {"title": e["title"], "location": loc, "org": org, "dates": e.get("dates", ""), "bullets": list(c["bullets"])}
    return {"contact": bk["contact"], "headline_title": plan.get("headline_title", ""), "headline_skills": plan.get("headline_skills", []),
            "education": bk.get("education", []), "skill_lines": plan.get("skill_lines", []),
            "sections": [{"name": plan.get("experience_section_name") or "Experience", "entries": [row(c) for c in plan["experience"]]},
                         {"name": plan.get("projects_section_name") or "Projects", "entries": [row(c) for c in plan["projects"]]}]}


# Limits how far TeX may squeeze the spaces in a line; used only when a squeezed line came out unreadable as text.
SAFE_SPACING = "\\emergencystretch=2em\\spaceskip=0.333em plus 0.4em minus 0.04em\\xspaceskip=0.4em plus 0.4em minus 0.04em\n"


def _glued(pdf: Path) -> bool:
    """True if the PDF's text has run-together words, i.e. a line too tight for text readers to find the spaces."""
    try:
        from pypdf import PdfReader
        text = " ".join(pg.extract_text() or "" for pg in PdfReader(str(pdf)).pages)
    except Exception:  # noqa: BLE001
        return False
    return bool(re.search(r"[A-Za-z]{26,}", text))


_WEAK = re.compile(r"\b(seamless\w*|robust|cutting-edge|comprehensive\w*|rigorous\w*|dynamic|innovative|synergy|leverag\w+|utiliz\w+|"
                   r"responsible for|act as|enterprise|methodical|actionable|directly applicable|multi-dimensional|volumetric)\b", re.I)


def _pcts(text: str) -> set[str]:
    return {x.replace(" ", "") for x in re.findall(r"\d+(?:\.\d+)?\s?%", text)} - {"100%"}


def _words(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z0-9][a-z0-9-]{4,}", text.lower())}


def _spare(bk: dict, plan: dict) -> tuple[dict, str] | None:
    """The best unused fact (the owner's own wording) for a role or project already on the page, or None.
    It has to match the posting, and must not repeat a point or a result the page already makes."""
    page = [b for sec in ("experience", "projects") for c in plan[sec] for b in c["bullets"]]
    joined, seen = " ".join(page).lower(), set().union(*(_pcts(b) for b in page)) if page else set()
    terms = {k.lower() for k in [*plan.get("matched_keywords", []), *plan.get("headline_skills", [])] if len(k) > 1}

    def has(term, text):
        return re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text) is not None

    _, facts, _ = _fact_library(bk)
    stops = 2 * sum(b.endswith(".") for b in page) >= len(page)  # end the line the way the rest of the page does
    best = None
    for sec in ("experience", "projects"):
        for c in plan[sec]:
            if len(c["bullets"]) >= 5:
                continue
            present = "present" in (c["entry"].get("dates") or "").lower()
            for eid, raw in facts.values():
                if eid != c["entry"]["id"] or not 60 <= len(raw) <= 200 or _WEAK.search(raw) or _pcts(raw) & seen:
                    continue
                text = _tense(latex.plain(raw), present).rstrip(" .") + ("." if stops else "")
                if present and any(w.lower() in _PAST for w in re.findall(r"\band ([a-z]+ed)\b", text)):
                    continue  # "Manage ... and communicated ...": only the first verb was put in the present tense
                if any(fuzz.token_set_ratio(text.lower(), b.lower()) >= 58 for b in page) or \
                        any(len(_words(text) & _words(b)) >= 3 for b in c["bullets"]):
                    continue
                hits = [k for k in terms if has(k, text.lower())]
                if not hits:
                    continue
                score = len(hits) + 2 * sum(not has(k, joined) for k in hits) + 0.5 * bool(re.search(r"\d", text)) - 0.3 * len(c["bullets"])
                if best is None or score > best[0]:
                    best = (score, c, text)
    return best and (best[1], best[2])


def fit(bk: dict, plan: dict, settings: dict, out_pdf: Path) -> tuple[str, dict]:
    """Compile; while it spills onto 2 pages, cut the last (least relevant) bullet of the longest entry. If the model wrote
    too little, fill the page with the best unused facts. Then widen the spacing while the page stays under ~97% full."""
    tpl = settings["latex"].get("template_tex", "")
    name = bk["contact"].get("name", "")
    gap, cuts, safe = "3.8pt", 0, False

    def render(g):
        tex = latex.render_resume(_doc(bk, plan), {"itemgap": g, "secbefore": "6pt"}, tpl)
        return tex.replace("\\begin{document}\n", "\\begin{document}\n" + SAFE_SPACING, 1) if safe else tex

    while True:
        tex = render(gap)
        ok, msg = latex.compile_tex(tex, out_pdf)
        if not ok:
            return tex, {"compiled": False, "error": msg, "ok": False}
        ch = {"compiled": True, **latex.check_pdf(out_pdf, name)}
        if not safe and _glued(out_pdf):
            safe = True  # a line was squeezed so tight that PDF readers (and ATS) see no spaces: set it again, looser
            continue
        if ch["pages"] <= 1 or cuts >= 14:
            break
        pool = [c for sec in ("projects", "experience") for c in plan[sec] if len(c["bullets"]) > 1]
        if not pool:
            gap = "2.6pt"
            cuts += 1
            continue
        max(pool, key=lambda c: (len(c["bullets"]), c in plan["projects"]))["bullets"].pop()
        cuts += 1
    added, page = 0, out_pdf.read_bytes()
    while not cuts and added < 6 and ch["pages"] == 1 and ch.get("fill_pct", 100) < 93:
        spare = _spare(bk, plan)
        if not spare:
            break
        spare[0]["bullets"].append(spare[1])
        t2 = render(gap)
        ok, _ = latex.compile_tex(t2, out_pdf)
        c2 = {"compiled": True, **latex.check_pdf(out_pdf, name)} if ok else {"pages": 9}
        if c2["pages"] != 1:
            spare[0]["bullets"].pop()
            break
        tex, ch, added = t2, c2, added + 1
        page = out_pdf.read_bytes()
    if ch["pages"] == 1 and ch.get("fill_pct", 100) < 96.5:  # the smallest gap that fills the page, found by halving: 2-3 tries, not up to 4
        gaps, tried = ("4.2pt", "4.6pt", "5.0pt", "5.6pt"), {}
        lo, hi = 0, len(gaps)
        while lo < hi:
            mid = (lo + hi) // 2
            t2 = render(gaps[mid])
            ok, _ = latex.compile_tex(t2, out_pdf)
            c2 = {"compiled": True, **latex.check_pdf(out_pdf, name)} if ok else {"pages": 9}
            if c2["pages"] == 1:
                tried[mid] = (t2, c2, out_pdf.read_bytes())
            if c2["pages"] != 1 or c2.get("fill_pct", 100) >= 96.5:
                hi = mid
            else:
                lo = mid + 1
        tex, ch, page = tried.get(lo) or tried.get(lo - 1) or (tex, ch, page)
    out_pdf.write_bytes(page)  # leave the chosen version on disk
    ch["bullets_cut"] = cuts
    ch["bullets_added"] = added
    ch["safe_spacing"] = safe
    return tex, ch


# Words a job title carries that say nothing about which job it is, and shorter forms for the long ones.
_FILLER = re.compile(r"^(intern(ship)?s?|co|op|coop|student|summer|fall|winter|spring|new|grad(uate)?|program(me)?|months?|term|the|and|of|for|in|to|a|an|\d+)$", re.I)
_SHORT = {"junior": "Jr", "senior": "Sr", "developer": "Dev", "development": "Dev", "engineer": "Eng", "engineering": "Eng", "associate": "Assoc", "technology": "Tech", "management": "Mgmt",
          "quantitative": "Quant", "simulation": "Sim", "infrastructure": "Infra", "automation": "Auto"}


def short_name(person: str, company: str, title: str) -> str:
    """A resume file name that forms with tight limits accept, at most 32 characters + ".pdf": "PriyaMehta_Shopify_DataEng".
    The title is in it, so two resumes for one company can be told apart."""
    def camel(x):
        return "".join(w[:1].upper() + w[1:] for w in re.findall(r"[A-Za-z0-9]+", unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode()))
    words = re.sub(r"\([^)]*\)|\b(inc|ltd|llc|corp|corporation|limited|company|group|technologies|solutions|canada|the)\b\.?", " ", company, flags=re.I)
    firm = camel(words) or camel(company)
    names = person.split()
    who = camel(f"{names[0]} {names[-1]}" if len(names) > 1 else person)[:14]
    words = _title_words(title)
    firm = firm[:max(8, min(14, 30 - len(who) - sum(map(len, words[:2]))))]  # a long company name gives way to the title
    role, room = "", 32 - len(who) - len(firm) - 2
    for w in words:
        if role and len(role) + len(w) > room:
            break
        role += w[:room]
    return "_".join(x for x in (who, firm, role) if x) or "Resume"


def _title_words(title: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", re.sub(r"\([^)]*\)", " ", title)).encode("ascii", "ignore").decode()
    kept = [w for w in re.findall(r"[A-Za-z0-9]+", plain) if not _FILLER.match(w)]
    return [_SHORT.get(w.lower(), w[:1].upper() + w[1:]) for w in kept]


def _store_result(s, application_id, company: str, title: str, tex: str, pdf: Path | None, meta: dict):
    stem = short_name(bankmod.load().get("contact", {}).get("name", ""), company, title)
    tex_doc = documents.store(s, "resume_tex", f"{stem}.tex", tex.encode(), application_id, meta={**meta, "role": "tex"})
    pdf_doc = None
    if pdf and pdf.exists():
        pdf_doc = documents.store(s, "resume", f"{stem}.pdf", pdf.read_bytes(), application_id,
                                  meta={**meta, "tex_doc_id": tex_doc.id})
    return tex_doc, pdf_doc


def tailor(s, settings: dict, jd: str, company: str = "", title: str = "", url: str = "", model: str = "", fast: bool | None = None) -> dict:
    """`fast`: pay for the model's Fast mode; None: as chosen in Resume Studio."""
    fast = settings.get("tailor_fast", False) if fast is None else fast
    if len((jd or "").strip()) < 200:
        raise ValueError("Paste the full job description (at least a few paragraphs).")
    bk = bankmod.load()
    library, facts, allowed = _fact_library(bk)
    if not facts:
        raise ValueError("Your facts are empty. Open Resume Studio → Your facts first.")
    model = model or ai_models.usable(settings)
    plan, run = _call_model(s, settings, model, library, jd, company, title, fast=fast)

    def ask(problems, draft):
        try:
            better, r2 = _call_model(s, settings, model, library, jd, company, title, repair_note(problems, draft), fast)
        except (ValueError, budget.BudgetExceeded):
            return None  # the first draft is still a good resume
        run.update({k: round(run.get(k, 0) + r2.get(k, 0), 5) for k in ("cost", "seconds", "tokens_in", "tokens_out")})
        return better
    plan, run["review"] = improve(plan, bk, facts, allowed, ask)
    company = company.strip() or plan.get("company", "").strip()
    title = title.strip() or plan.get("job_title", "").strip()
    plan, fixes = check(plan, bk, facts, allowed)
    with tempfile.TemporaryDirectory() as td:
        pdf = Path(td) / "resume.pdf"
        t0 = time.monotonic()
        tex, checks = fit(bk, plan, settings, pdf)
        run["page_seconds"] = round(time.monotonic() - t0, 1)
        meta = {"company": company, "title": title, "url": url, "jd": jd.strip()[:30000], "checks": checks, "fixes": fixes,
                "matched": plan.get("matched_keywords", []), "missing": plan.get("missing_keywords", []),
                "created": datetime.now(timezone.utc).isoformat(), "run": run}
        tex_doc, pdf_doc = _store_result(s, None, company, title, tex, pdf if checks.get("compiled") else None, meta)
    s.flush()
    return result(tex_doc, pdf_doc)


def recompile(s, settings: dict, tex_doc_id: int, tex: str) -> dict:
    """You edited the LaTeX by hand: compile it and save it as a new version of the same tailored resume."""
    from .models import Document
    old = s.get(Document, tex_doc_id)
    if not old or old.kind != "resume_tex":
        raise ValueError("Resume not found")
    if old.status == "submitted":
        raise ValueError("This resume was already submitted with an application; it can't be changed.")
    name = bankmod.load()["contact"].get("name", "")
    with tempfile.TemporaryDirectory() as td:
        pdf = Path(td) / "resume.pdf"
        ok, msg = latex.compile_tex(tex, pdf)
        checks = {"compiled": True, **latex.check_pdf(pdf, name)} if ok else {"compiled": False, "error": msg, "ok": False}
        meta = {**(old.meta or {}), "checks": checks, "edited_by_hand": True, "previous": old.id}
        tex_doc, pdf_doc = _store_result(s, old.application_id, meta.get("company", ""), meta.get("title", ""), tex, pdf if ok else None, meta)
    s.flush()
    return result(tex_doc, pdf_doc)


def result(tex_doc, pdf_doc) -> dict:
    m = tex_doc.meta or {}
    return {"tex_doc_id": tex_doc.id, "pdf_doc_id": pdf_doc.id if pdf_doc else None, "tex": documents.read(tex_doc).decode(),
            "company": m.get("company", ""), "title": m.get("title", ""), "url": m.get("url", ""), "checks": m.get("checks", {}),
            "fixes": m.get("fixes", []), "matched": m.get("matched", []), "missing": m.get("missing", []),
            "application_id": tex_doc.application_id, "status": tex_doc.status, "created": m.get("created"), "run": m.get("run")}
