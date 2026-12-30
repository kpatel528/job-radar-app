"""Tailoring pipeline: JD analysis -> pick approved variants -> (optional) AI rewrite proposals -> claim checker ->
LaTeX -> pdfLaTeX -> checks -> fill loop -> review/diff -> owner approval -> frozen version.
Never invents facts: only approved bank variants are used; rewrites must pass the claim checker AND owner approval."""
from __future__ import annotations

import re
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path

from rapidfuzz import fuzz
from sqlalchemy import select

from . import bank as B
from . import documents, geo, latex, llm, writer
from .config import TZ
from .models import Application, Document, Job
from .scoring import SYN, classify_track, detect_skills

STOP = set("""a an the and or of to in for with on at by from as is are be this that will you your our we us they their it its
have has can may must should would could about into across within per using use used work working team teams role roles job
experience years year ability strong skills skill knowledge including include includes such other new etc also well able
preferred required requirements qualifications responsibilities opportunity candidate candidates company business support
plus more who what which where when how all any each including understanding environment related relevant degree""".split())
THEME_BY_TRACK = {"A": ["quant", "analytics", "ml"], "B": ["software", "analytics", "ml"], "C": ["operations", "software"]}
BULLET_BUDGET = {"experience": 10, "project": 11}


# ---------------- analysis ----------------
def analyze(job: Job) -> dict:
    text = f"{job.title}\n{job.description or ''}"
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z+#.\-/]{2,}", text.lower()) if w not in STOP]
    kw = [w for w, _ in Counter(words).most_common(45)]
    skills = sorted(set(detect_skills(text)) | set(s.lower() for s in ((job.extraction or {}).get("skills_required") or [])))
    track, _ = classify_track(job.title, job.description or "")
    return {"title": job.title, "skills": skills, "keywords": kw, "track": track or "B"}


def _kw_hits(text: str, a: dict) -> list[str]:
    t = text.lower()
    hits = [k for k in a["keywords"] if re.search(rf"(?<![a-z]){re.escape(k)}(?![a-z])", t)]
    hits += [s for s in a["skills"] if any(re.search(p, text, re.I) for p in SYN.get(s, [re.escape(s)]))]
    return sorted(set(hits))


def score_variant(v: dict, a: dict) -> float:
    hits = _kw_hits(v["text"], a)
    themes = THEME_BY_TRACK.get(a["track"], [])
    return len(hits) * 2 + sum(3 - i for i, t in enumerate(themes) if t in (v.get("tags") or [])) + (1 if re.search(r"\d", v["text"]) else 0)


# ---------------- selection ----------------
def select_content(bk: dict, a: dict, extra: int = 0) -> dict:
    """Returns {'entries': [{entry, bullets:[variant...], score}], 'skill_lines': [...]}."""
    chosen = []
    for e in bk["entries"]:
        vs = [v for v in e.get("variants", []) if v.get("status") == "approved"]
        if not vs:
            continue
        ranked = sorted(vs, key=lambda v: -score_variant(v, a))
        # drop near-duplicate variants of the same fact
        uniq = []
        for v in ranked:
            if all(fuzz.token_set_ratio(v["text"], u["text"]) < 80 for u in uniq):
                uniq.append(v)
        escore = sum(score_variant(v, a) for v in uniq[:3]) + len(_kw_hits(e.get("title", "") + " " + e.get("subtitle", "") + " " + " ".join(e.get("tech") or []), a)) * 2
        chosen.append({"entry": e, "ranked": uniq, "score": escore})
    exp = [c for c in chosen if c["entry"]["section"] == "experience"]
    proj = sorted([c for c in chosen if c["entry"]["section"] == "project"], key=lambda c: -c["score"])
    budget_exp, budget_proj = BULLET_BUDGET["experience"], BULLET_BUDGET["project"] + extra
    out = []
    # experience: keep chronological order from the bank; up to 4 for the most relevant, 3 for the rest
    exp_rank = [c["entry"]["id"] for c in sorted(exp, key=lambda c: -c["score"])]
    budget_exp += max(0, extra - 2)  # big positive `extra` also lets experience grow
    for c in exp:
        cap = 4 if exp_rank and c["entry"]["id"] == exp_rank[0] else 3
        if extra >= 4 and len(exp_rank) > 1 and c["entry"]["id"] == exp_rank[1]:
            cap = 4
        n = min(len(c["ranked"]), cap, budget_exp)
        budget_exp -= n
        out.append({**c, "bullets": c["ranked"][:n]})
    for c in proj[: 4 + (1 if extra >= 2 else 0) - (1 if extra <= -3 else 0)]:
        n = min(len(c["ranked"]), 4 if extra >= 3 else 3, budget_proj)
        if n <= 0:
            break
        budget_proj -= n
        out.append({**c, "bullets": c["ranked"][:n]})
    # skills lines: reorder items by JD match; never add skills that aren't in the bank
    lines = []
    for sl in bk.get("skill_lines", []):
        items = sorted(sl["items"], key=lambda it: -len(_kw_hits(it, a)))
        lines.append({"label": sl["label"], "items": items, "hits": sum(len(_kw_hits(it, a)) > 0 for it in items)})
    lines.sort(key=lambda l: -l["hits"])
    return {"entries": out, "skill_lines": [{"label": l["label"], "items": l["items"]} for l in lines]}


def headline(bk: dict, a: dict) -> tuple[str, list[str]]:
    title = re.sub(r"\s*[\(\[].*?[\)\]]", "", a["title"]).split(" - ")[0].split(",")[0].strip()[:60]
    known = [it for sl in bk.get("skill_lines", []) for it in sl["items"]]
    flat = []
    for it in known:
        top = re.split(r"\s*\(", it)[0].strip()
        if top and len(top) < 24 and (_kw_hits(it, a)) and top not in flat:
            flat.append(top)
    return title, flat[:5]


# ---------------- claim checker ----------------
TECH_RX = re.compile(r"\b([A-Z][A-Za-z0-9+#.]*(?:\s?[A-Z][A-Za-z0-9+#.]*)?)\b")


def claim_check(new: str, entry: dict, bk: dict) -> list[str]:
    problems = []
    verified = B.entry_facts_text(entry)
    extra_nums = B.numbers(new) - B.numbers(verified)
    if extra_nums:
        problems.append(f"numbers not in verified facts: {', '.join(sorted(extra_nums))}")
    new_sk = set(detect_skills(new)) - set(detect_skills(verified))
    if new_sk:
        problems.append(f"tools/skills not in this entry's facts: {', '.join(sorted(new_sk))}")
    caps = {m for m in TECH_RX.findall(new)} - {m for m in TECH_RX.findall(verified)}
    caps = {c for c in caps if not re.fullmatch(r"(Built|Led|Cut|Raised|Reduced|Improved|Designed|Engineered|Developed|Created|Automated|"
                                                r"Analyzed|Delivered|Translated|Presented|Mapped|Identified|The|A|An|Using|Implemented|Added|"
                                                r"Prototyped|Captured|Exported|Pulled|Ranked|Validate|Validated|Lead|Facilitate|Resolve|Present|"
                                                r"Authored|Partnered|Streamlined|Standardized|Optimized|Collaborated|Applied|Spearheaded|Drove)", c)}
    if caps:
        problems.append(f"new proper nouns/tools: {', '.join(sorted(caps))}")
    for avoid in bk.get("claims_to_avoid", []):
        if avoid and avoid.lower() in new.lower():
            problems.append(f"claim to avoid: {avoid}")
    if new.strip() in bk.get("rejected_rewrites", []):
        problems.append("previously rejected by you")
    return problems


REWRITE_SCHEMA = {"type": "object", "properties": {"rewrites": {"type": "array", "items": {"type": "object", "properties": {
    "variant_id": {"type": "string"}, "text": {"type": "string"}, "keywords_used": {"type": "array", "items": {"type": "string"}}},
    "required": ["variant_id", "text", "keywords_used"], "additionalProperties": False}}}, "required": ["rewrites"], "additionalProperties": False}
VERIFY_SCHEMA = {"type": "object", "properties": {"supported": {"type": "boolean"}, "unsupported_claims": {"type": "array", "items": {"type": "string"}}},
                 "required": ["supported", "unsupported_claims"], "additionalProperties": False}


def propose_rewrites(s, settings, sel: dict, a: dict, bk: dict) -> list[dict]:
    items = []
    for c in sel["entries"]:
        for v in c["bullets"]:
            items.append({"variant_id": v["id"], "text": v["text"], "facts": B.entry_facts_text(c["entry"])[:1500], "entry": c["entry"]})
    items.sort(key=lambda x: score_variant({"text": x["text"], "tags": []}, a))
    items = items[: settings["writing"]["max_rewrites_per_resume"]]
    if not items:
        return []
    system = ("You rewrite resume bullets to mirror a job description's vocabulary. HARD RULES: use ONLY facts, numbers, tools and "
              "outcomes present in the bullet or its VERIFIED FACTS; never add metrics, tools, titles, scope or results; keep the same "
              "meaning; one line of 100-140 characters; start with a strong past/present-tense verb; no first person. "
              "If a bullet cannot be improved honestly, return it unchanged.")
    user = (f"JOB TITLE: {a['title']}\nJOB KEYWORDS: {', '.join(a['keywords'][:30])}\nJOB SKILLS: {', '.join(a['skills'])}\n\n" +
            "\n\n".join(f"variant_id: {it['variant_id']}\nBULLET: {it['text']}\nVERIFIED FACTS:\n{it['facts']}" for it in items) +
            "\n\nDo not reuse these previously rejected rewrites:\n" + "\n".join(bk.get("rejected_rewrites", [])[-30:]))
    data = writer.generate(s, settings, system, user, REWRITE_SCHEMA, "tailor_rewrite", max_tokens=2500)
    by_id = {it["variant_id"]: it for it in items}
    out = []
    for r in data.get("rewrites", []):
        it = by_id.get(r["variant_id"])
        if not it or fuzz.ratio(r["text"], it["text"]) > 97:
            continue
        problems = claim_check(r["text"], it["entry"], bk)
        if not problems and llm.available():  # second line of defence: independent LLM check
            ver = llm._call(s, settings, settings["ai"]["extraction_model"],
                            "Decide whether the NEW bullet claims anything not supported by the ORIGINAL bullet and VERIFIED FACTS. "
                            "Rephrasing is fine; any added metric, tool, scope, responsibility or result is unsupported.",
                            f"ORIGINAL: {it['text']}\nVERIFIED FACTS:\n{it['facts']}\nNEW: {r['text']}", VERIFY_SCHEMA, "claim_check", 400)
            if ver and not ver.get("supported", False):
                problems.append("LLM check: " + "; ".join(ver.get("unsupported_claims") or ["unsupported"]))
        out.append({"variant_id": r["variant_id"], "entry_id": it["entry"]["id"], "original": it["text"], "proposed": r["text"],
                    "keywords_used": r.get("keywords_used", []), "problems": problems, "status": "blocked" if problems else "pending"})
    return out


# ---------------- build ----------------
def _doc_struct(bk, a, sel, replacements: dict[str, str]) -> dict:
    title, hl_sk = headline(bk, a)
    sections = {"experience": [], "project": []}
    for c in sel["entries"]:
        e = c["entry"]
        sections[e["section"]].append({"title": e["title"], "location": e.get("location", ""),
                                       "org": e.get("org", "") if e["section"] == "experience" else (e.get("subtitle") or ""),
                                       "dates": e.get("dates", ""),
                                       "bullets": [replacements.get(v["id"], v["text"]) for v in c["bullets"]]})
    names = bk.get("section_names") or {"experience": "Experience", "project": "Projects"}
    return {"contact": bk["contact"], "headline_title": title, "headline_skills": hl_sk, "education": bk.get("education", []),
            "skill_lines": sel["skill_lines"], "sections": [
                {"name": names.get("experience", "Experience"), "entries": sections["experience"]},
                {"name": names.get("project", "Projects"), "entries": sections["project"]}]}


def fit_and_compile(bk, a, settings, replacements, out_pdf: Path) -> tuple[str, dict, dict]:
    """Fill search: (1) the most content that still fits on one page at the default spacing, then (2) the spacing knob
    that brings the page closest to 97-100% without spilling. Deterministic; no invented content."""
    tpl = settings["latex"].get("template_tex", "")
    name = bk["contact"].get("name", "")

    def attempt(extra, gap):
        sel = select_content(bk, a, extra)
        doc = _doc_struct(bk, a, sel, replacements)
        tex = latex.render_resume(doc, {"itemgap": gap, "secbefore": "6pt"}, tpl)
        ok, msg = latex.compile_tex(tex, out_pdf)
        if not ok:
            return sel, doc, tex, {"compiled": False, "error": msg, "ok": False}
        ch = {"compiled": True, **latex.check_pdf(out_pdf, name, settings["latex"].get("check_script", ""))}
        return sel, doc, tex, ch

    tried, best = 0, None
    last_sig = None
    for extra in range(-3, 7):
        sel, doc, tex, ch = attempt(extra, "3.8pt")
        tried += 1
        if not ch.get("compiled"):
            return tex, ch, {"selection": [], "knobs": {}}
        sig = tuple((c["entry"]["id"], tuple(v["id"] for v in c["bullets"])) for c in sel["entries"])
        if sig == last_sig:
            continue
        last_sig = sig
        if ch["pages"] == 1:
            best = (extra, sel, doc, tex, ch)
        elif best is not None:
            break
    if best is None:  # even the smallest selection overflows: tighten spacing
        best = (-3, *attempt(-3, "2.6pt"))
    extra = best[0]
    chosen = best
    for gap in ("4.2pt", "4.6pt", "5.0pt", "5.6pt"):
        if chosen[4].get("fill_pct", 100) >= 96.5 or chosen[4]["pages"] > 1:
            break
        sel, doc, tex, ch = attempt(extra, gap)
        tried += 1
        if ch["pages"] == 1:
            chosen = (extra, sel, doc, tex, ch)
        else:
            break
    extra, sel, doc, tex, checks = chosen
    if not out_pdf.exists() or checks is not best[4]:
        latex.compile_tex(tex, out_pdf)  # leave the chosen version on disk
    checks["short_last_lines"] = latex.short_last_lines([b for sec in doc["sections"] for e in sec["entries"] for b in e["bullets"]])
    checks["attempts"] = tried
    gap = re.search(r"\\newcommand\{\\itemgap\}\{([^}]*)\}", tex)
    meta = {"selection": [{"entry": c["entry"]["id"], "variants": [v["id"] for v in c["bullets"]]} for c in sel["entries"]],
            "knobs": {"itemgap": gap.group(1) if gap else "?", "extra": extra}}
    return tex, checks, meta


def base_bullets(settings) -> list[str]:
    p = latex.resolve_file(settings["latex"].get("base_resume_tex"))
    if p:
        return [b for e in B.parse_tex(p.read_text())["entries"] for b in e["bullets"]]
    return []


def build_resume(s, settings, job_id: int, use_ai: bool = False) -> Document:
    job = s.get(Job, job_id)
    bk = B.load(s)
    if not any(v.get("status") == "approved" for e in bk["entries"] for v in e.get("variants", [])):
        raise ValueError("The content bank has no approved bullets yet. Review the import queue in Resume Studio first.")
    a = analyze(job)
    app = s.execute(select(Application).where(Application.job_id == job_id)).scalar_one_or_none()
    if not app:
        app = Application(job_id=job_id, stage="Preparing", jd_snapshot=job.description)
        s.add(app)
        s.flush()
    if not app.jd_snapshot:
        app.jd_snapshot = job.description
    sel = select_content(bk, a)
    proposals, ai_error = [], None
    if use_ai:
        try:
            proposals = propose_rewrites(s, settings, sel, a, bk)
        except Exception as e:  # noqa: BLE001  (budget / key / provider errors are shown to the owner)
            ai_error = str(e)[:300]
    n = len(s.execute(select(Document).where(Document.application_id == app.id, Document.kind == "resume")).all()) + 1
    stem = f"{(bk['contact'].get('name') or 'Resume').replace(' ', '_')}_Resume_{re.sub(r'[^A-Za-z0-9]+', '', job.company.name)[:20]}_v{n}"
    out_pdf = Path(tempfile.mkdtemp()) / f"{stem}.pdf"
    tex, checks, meta = fit_and_compile(bk, a, settings, {}, out_pdf)
    (documents.folder(app.id) / f"{stem}.tex").write_text(tex)
    chosen_text = [v["text"] for c in sel["entries"] for v in c["bullets"]]
    base = base_bullets(settings)
    meta.update({"job_id": job_id, "analysis": a, "proposals": proposals, "ai_error": ai_error, "checks": checks,
                 "tex_path": f"app_{app.id}/{stem}.tex",
                 "diff": {"added": [t for t in chosen_text if t not in base], "removed": [t for t in base if t not in chosen_text]},
                 "keywords_matched": sorted({k for t in chosen_text for k in _kw_hits(t, a)}),
                 "keywords_missing": [k for k in a["skills"] if not any(k in _kw_hits(t, a) for t in chosen_text)],
                 "base_label": "tailored"})
    data = out_pdf.read_bytes() if out_pdf.exists() else tex.encode()
    d = documents.store(s, "resume", f"{stem}.pdf" if out_pdf.exists() else f"{stem}.tex", data, app.id, meta=meta)
    if out_pdf.exists():
        out_pdf.unlink()  # store() keeps its own copy
    return d


def finalize_resume(s, settings, doc_id: int, decisions: dict[str, str]) -> Document:
    """decisions: {variant_id: 'accept'|'reject'} for pending proposals. Re-renders with accepted rewrites and freezes."""
    d = s.get(Document, doc_id)
    meta = dict(d.meta)
    bk = B.load(s)
    repl = {}
    for p in meta.get("proposals", []):
        if p["status"] != "pending":
            continue
        dec = decisions.get(p["variant_id"])
        if dec == "accept":
            p["status"] = "accepted"
            repl[p["variant_id"]] = p["proposed"]
            entry = next(e for e in bk["entries"] if e["id"] == p["entry_id"])
            entry["variants"].append({"id": f"{entry['id']}-{len(entry['variants']) + 1}", "text": p["proposed"],
                                      "tags": B.tags_for(p["proposed"]), "status": "approved", "source": f"tailor:doc{doc_id}"})
        elif dec == "reject":
            p["status"] = "rejected"
            bk.setdefault("rejected_rewrites", []).append(p["proposed"])
    B.save(bk, s)
    stem = Path(d.name).stem + "_final"
    out_pdf = Path(tempfile.mkdtemp()) / f"{stem}.pdf"
    a = meta["analysis"]
    # keep the same selection the owner reviewed: rebuild selection with replacements applied
    bk_view = B.load(s)
    tex, checks, _ = fit_and_compile(bk_view, a, settings, repl, out_pdf)
    (documents.folder(d.application_id) / f"{stem}.tex").write_text(tex)
    data = out_pdf.read_bytes() if out_pdf.exists() else tex.encode()
    meta.update({"checks": checks, "finalized_from": d.id, "frozen_at": datetime.now(TZ).isoformat()})
    nd = documents.store(s, "resume", f"{stem}.pdf" if out_pdf.exists() else f"{stem}.tex", data, d.application_id, meta=meta,
                         status="frozen")
    if out_pdf.exists():
        out_pdf.unlink()
    d.status, d.meta = "superseded", {**d.meta, "proposals": meta["proposals"]}
    app = s.get(Application, d.application_id)
    app.resume_version_id = nd.id
    return nd


# ---------------- cover letter (on request only) ----------------
LETTER_SCHEMA = {"type": "object", "properties": {"paragraphs": {"type": "array", "items": {"type": "string"}},
                                                  "facts_used": {"type": "array", "items": {"type": "string"}}},
                 "required": ["paragraphs", "facts_used"], "additionalProperties": False}


def build_cover_letter(s, settings, job_id: int | None, source: dict | None = None, tex_doc_id: int | None = None) -> Document:
    """For a saved job, or for a resume built from a pasted posting (`source`: its company, title and jd)."""
    job, src = s.get(Job, job_id) if job_id else None, source or {}
    company, title = (job.company.name, job.title) if job else (src.get("company") or "the company", src.get("title") or "the position")
    places, posting = list(dict.fromkeys(p for l in (job.locations or [] if job else []) if (p := geo.letter_place(l)))), max([(job.description or "") if job else "", src.get("jd") or ""], key=len)
    bk = B.load(s)
    facts = "\n".join(f"[{e['title']}] " + B.entry_facts_text(e).replace("\n", " | ") for e in bk["entries"])[:9000]
    system = ("Write a one-page cover letter body (3-4 short paragraphs, max 320 words total) for the candidate. Use ONLY the facts "
              "provided; never invent employers, titles, metrics, tools or results. Plain professional Canadian English. No greeting "
              "or sign-off (added by the template). List the facts you used.")
    user = f"JOB: {title} at {company}\nLOCATION: {', '.join(places)}\nPOSTING:\n{posting[:6000]}\n\nCANDIDATE FACTS:\n{facts}\n\nEDUCATION: {bk.get('education')}"
    data = writer.generate(s, settings, system, user, LETTER_SCHEMA, "cover_letter", max_tokens=8000)
    verified_all = "\n".join(B.entry_facts_text(e) for e in bk["entries"]) + str(bk.get("education"))
    known = set(detect_skills(verified_all + " ".join(sl for l in bk.get("skill_lines", []) for sl in l["items"])))
    said = title + " " + company  # the job's own name may hold a number, such as "Summer 2027"

    def unsupported(paragraphs: list[str]) -> list[str]:
        out = []
        for p in paragraphs:
            if extra := B.numbers(p) - B.numbers(verified_all) - B.numbers(said):
                out.append(f"numbers not in bank: {', '.join(sorted(extra))}")
            if unk := set(detect_skills(p)) - known:
                out.append(f"skills not in bank: {', '.join(sorted(unk))}")
        return out
    problems = unsupported(data["paragraphs"])
    if problems:  # one more try, told what to take out
        again = writer.generate(s, settings, system, f"{user}\n\nYOUR LAST DRAFT:\n" + "\n\n".join(data["paragraphs"]) + "\n\nIt mentions things the facts don't support. Rewrite it without them: "
                                + "; ".join(problems), LETTER_SCHEMA, "cover_letter", max_tokens=8000)
        if len(left := unsupported(again["paragraphs"])) < len(problems):
            data, problems = again, left
    app = s.execute(select(Application).where(Application.job_id == job_id)).scalar_one_or_none() if job else None
    if job and not app:
        app = Application(job_id=job_id, stage="Preparing", jd_snapshot=job.description)
        s.add(app)
        s.flush()
    tex = latex.render_letter(bk["contact"], datetime.now(TZ).strftime("%B %-d, %Y"), [x for x in (company, ", ".join(places[:1])) if x],
                              data["paragraphs"], settings["latex"].get("template_tex", ""))
    stem = f"Cover_Letter_{re.sub(r'[^A-Za-z0-9]+', '', company)[:20]}"
    out_pdf = Path(tempfile.mkdtemp()) / f"{stem}.pdf"
    ok, msg = latex.compile_tex(tex, out_pdf)
    checks = latex.check_pdf(out_pdf, bk["contact"].get("name", "")) if ok else {"compiled": False, "error": msg}
    checks.pop("fill_pct", None)
    if ok:
        checks["issues"] = [i for i in checks.get("issues", []) if "full" not in i]
    meta = {"job_id": job_id, "tex_doc_id": tex_doc_id, "paragraphs": data["paragraphs"], "facts_used": data["facts_used"], "claim_problems": problems, "checks": checks}
    content = out_pdf.read_bytes() if ok else tex.encode()
    d = documents.store(s, "cover_letter", f"{stem}.pdf" if ok else f"{stem}.tex", content, app.id if app else None, meta=meta)
    if out_pdf.exists():
        out_pdf.unlink()
    return d
