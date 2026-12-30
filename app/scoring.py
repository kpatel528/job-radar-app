"""Deterministic eligibility + relevance scoring (no learning). AI extraction, when present, only adds facts."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from rapidfuzz import fuzz

from .geo import in_gta, is_canada, remote_scope

# ---------- skills ----------
SYN = {
    "python": [r"\bpython\b"], "sql": [r"\bsql\b", r"postgres", r"mysql"], "postgresql": [r"postgres"],
    "pandas": [r"\bpandas\b"], "numpy": [r"\bnumpy\b"], "scikit-learn": [r"scikit|sklearn"],
    "javascript": [r"javascript|\bjs\b"], "node.js": [r"node\.?js|\bnode\b"], "express": [r"\bexpress(?:\.?js| framework|\b(?=\s*[,/+)]))"],
    "react": [r"\breact(?:\.?js)?\b(?!\s+(?:to|quickly|promptly|fast|appropriately|in|under)\b)"], "flask": [r"\bflask\b"], "rest apis": [r"\brest(ful)?\b|\bapis?\b"], "git": [r"\bgit\b|github"],
    "embedded c": [r"embedded"], "c": [r"\bc\b(?!\+|#)"], "arm assembly": [r"assembly"], "pytorch": [r"pytorch"],
    "html/css": [r"\bhtml\b|\bcss\b"], "tailwind": [r"tailwind"], "websockets": [r"websocket"], "bash/linux": [r"\blinux\b|\bbash\b|\bunix\b"],
    "freertos": [r"rtos"], "yolov8": [r"\byolo"], "aws ec2": [r"\baws\b|amazon web services"], "azure data pipelines": [r"\bazure\b"],
    "power bi": [r"power ?bi"], "tableau": [r"tableau"], "excel": [r"\bexcel\b"], "langgraph": [r"langgraph|langchain"],
    "supabase": [r"supabase"], "java": [r"\bjava\b(?!script)"], "spring boot": [r"\bspring\s*(?:boot|framework|mvc|security|cloud)\b"], "c#": [r"c#|\.net\b"],
    "c++": [r"c\+\+"], "angular": [r"angular"], "docker": [r"docker|container"], "kubernetes": [r"kubernetes|\bk8s\b"],
    "ci/cd tooling": [r"ci/cd|jenkins|github actions"], "r": [r"\br\b(?: programming| language|,|/)"], "bloomberg terminal": [r"bloomberg"],
    "machine learning": [r"machine learning|\bml\b"], "statistics": [r"statistic"], "typescript": [r"typescript"], "go": [r"\bgolang\b"],
    "spark": [r"\bspark\b|pyspark"], "vba": [r"\bvba\b"], "matlab": [r"matlab"],
}
LEVEL_W = {"strong": 1.0, "working": 0.6, "exposure": 0.25, "gap": 0.0}

TRACK_A = r"quant|risk|actuar|trading|trader|investment|portfolio|credit|market risk|valuation|treasury|capital markets|financial (data )?analyst|wealth|asset management|derivatives|pricing analyst"
TRACK_C = r"(technical|tech|it|desktop|customer|application) support|help ?desk|service desk|it technician|it analyst|support (analyst|engineer|specialist)|field technician"
TRACK_B = r"\bresearch (assistant|intern)|software|developer|engineer|data|machine learning|\bml\b|\bai\b|analytics|business intelligence|\bbi\b|backend|front ?end|full ?stack|cloud|devops|security|cyber|qa|test|automation|computer vision|platform|sre|programmer|web"
NON_TECH = r"hardware|electrical|mechanical|civil|chemical|nurse|sales|accountant|accounting|marketing|recruit|product manager|designer|lab |manufactur|procurement|\btax\b|audit|supply chain|logistics|human resources|\bhr\b|legal|automotive|mechanic|construction|facilities|communications|events?\b|physical design|asic|fpga|rf |silicon|verification engineer"
SENIOR = r"\b(senior|sr\.?|staff|principal|lead|manager|director|head of|architect|vp)\b"
JUNIOR = r"research (assistant|intern)|new ?grad|graduate|entry|junior|\bjr\b|intern|co-?op|associate|early career|campus|university|\b(i|1)\b$|level 1|apprentice|trainee|analyst program|rotational"

# ---- level gate: ONLY internships, co-ops and new-grad roles get through (no junior / level 1 / entry-level) ----
STRONG_ENTRY = (r"\bintern(ship)?s?\b|\bco-?op\b|\bnew[- ]?grad(uate)?s?\b|\brecent (college |university )?grad(uate)?s?\b|"
                r"\buniversity grad(uate)?s?\b|\bgraduate (program|programme|scheme)\b|\bclass of 20\d\d\b|\bstudent\b|"
                r"\b(summer|fall|winter|spring) 20\d\d\b|"
                # "Software Engineer Graduate (Search) - 2027 Start", "Graduate Data Analyst"
                r"\b(engineer|developer|analyst|scientist|researcher|consultant) graduate\b|"
                r"\bgraduate ((software|data|quantitative|quant|business|systems|research|machine learning|risk|trading|technology) )?"
                r"(engineer|developer|analyst|scientist|researcher|consultant|trader)\b|\bgraduate\b.{0,80}\b20\d\d start\b")
# Level words that are NOT new grad / intern. Any of these in the title fails the job, even from a new-grad list.
WEAK_ENTRY = (r"\bentry[- ]level\b|\bjunior\b|\bjr\.?(?=\s|$)|\bearly[- ]career\b|\bassociate\b|\bapprentice(ship)?\b|"
              r"\btrainee\b|\b(i|1)\s*$|\b(i|1)\s*[,(\-–|/]|\blevel (i|1)\b|\bl1\b|\bp1\b|\bie?1\b")
NOT_ENTRY = (r"\b(senior|sr\.?|staff|principal|lead|leader|manager|director|head|architect|vp|vice president|chief|president|"
             r"cto|cio|ceo|expert|experienced|mid[- ]level|intermediate|ii|iii|iv|v|[2-9])\b")
# Research assistant / research intern roles are kept too (asked for 2026-12-20), but only without a senior / level word.
RESEARCH_ENTRY = r"\bresearch (assistant|intern|internship|trainee)s?\b|\bundergraduate research\b|\bsummer research (student|award)\b"
DESC_ENTRY = (r"new[- ]?grad|recent(ly)? (graduate|grad)|graduating (in|between|by)|class of 20\d\d|"
              r"campus (hire|recruit)|university (graduate|grad) (program|role|position)")


# "(4 months)" and "8-16 month" are how long a job lasts, not its level.
LENGTH = re.compile(r"\b\d+(\s*(-|–|to|/|or)\s*\d+)?[\s-]*(months?|mos?|weeks?|wks?)\b", re.I)


def _not_entry(title: str) -> bool:
    return _has(NOT_ENTRY, LENGTH.sub(" ", title))


def maybe_entry(title: str) -> bool:
    """False when the title alone rules a job out (senior, junior, level II...), so its description needn't be fetched."""
    return _has(STRONG_ENTRY, title) or not (_not_entry(title) or _has(WEAK_ENTRY, title))


def job_level(job: dict, yrs: int | None) -> tuple[bool, str]:
    """(is_entry, reason). Watertight by design: a role passes only as an internship / co-op / new-grad role."""
    title = (job.get("title") or "").strip()
    desc = job.get("description") or ""
    strong = _has(STRONG_ENTRY, title)
    if _has(r"^(?:senior|sr\.?|principal|staff|director|lead)\s", title) or (_not_entry(title) and not strong):
        return False, "Senior / lead / manager or level II+ title"
    if job.get("employment_type") == "internship" or strong:
        return True, "Internship / co-op / new-grad title"
    if _has(WEAK_ENTRY, title):
        return False, "Junior / level 1 / entry-level title (only intern and new-grad roles are kept)"
    if yrs is not None and yrs >= 2:
        return False, f"Asks {yrs}+ years of experience"
    if _has(RESEARCH_ENTRY, title):
        return True, "Research assistant / research intern"
    if job.get("curated_entry"):
        return True, "From a new-grad / internship list"
    if _has(DESC_ENTRY, desc):
        return True, "Description says new grad"
    return False, "Not marked as an internship, co-op or new-grad role"

SCAM = [r"telegram|whatsapp|signal app", r"(purchase|buy) (your own )?(equipment|laptop|check)", r"send (us )?(your )?(bank|ssn|sin number)",
        r"pay (a )?(fee|deposit) to", r"wire transfer", r"crypto(currency)? payment"]
AGENCY = r"staffing|recruitment agency|on behalf of (our|a) client|our client is|confidential company|talent solutions"
CITIZEN = r"(canadian|u\.?s\.?) citizen(ship)? (is )?(required|only)|must be a (canadian |u\.?s\.? )?citizen|citizens? or permanent residents? only|permanent resident(s)? (only|required)|security clearance|secret clearance|clearance (is )?required|enhanced reliability"
FRENCH = (r"\bbilingual\b(?![^\n.;]{0,35}\b(?:spanish|mandarin|german)\b)|(?:french|français)\s+(?:is )?(?:required|essential|mandatory|obligatoire)|"
          r"(?:must (?:speak|know|understand|be fluent in)|fluent in|fluency in|proficiency in|maîtrise du) (?:english and )?(?:french|français)")


def _has(rx: str, text: str) -> bool:
    return bool(re.search(rx, text, re.I))


def _required(pattern: str, text: str) -> bool:
    # Negation and preference apply only to the local requirement.
    text = re.sub(r"\bu\.s\.?", "US", text, flags=re.I)
    for clause in re.split(r"[;\n.!?]|,(?!\s*(?:not required|optional|preferred|an? asset|a plus)\b)|\b(?:but|however|whereas)\b", text, flags=re.I):
        if not _has(pattern, clause):
            continue
        if _has(r"\b(?:no|without)\s+(?:prior |active |current |existing |canadian )?(?:french|bilingual|security clearance|secret clearance|clearance|citizenship)|\bnot (?:a )?(?:require[ds]?|necessary|mandatory|needed|essential|prerequisite)|\b(?:optional|preferred|asset|bonus|nice to have|plus|desirable)\b", clause):
            continue
        return True
    return False


def classify_track(title: str, text: str) -> tuple[str | None, bool]:
    """Returns (track, decided_from_title)."""
    t = title.lower()
    if "category: hardware" in text.lower()[:200]:
        return None, True
    if _has(NON_TECH, t) and not _has(r"software|data|developer|machine learning|quant|risk|\bai\b|analytics", t):
        return None, True
    if _has(TRACK_A, t):
        return "A", True
    if _has(TRACK_C, t):
        return "C", True
    if _has(TRACK_B, t):
        return "B", True
    body = re.sub(r"^Category:[^\n]*", "", text[:3000])
    if _has(TRACK_A, body):
        return "A", False
    if _has(TRACK_B, body):
        return "B", False
    return None, False


def skill_levels(profile: dict) -> dict[str, str]:
    out = {}
    for lvl in ("strong", "working", "exposure", "gaps"):
        for s in (profile.get("skills", {}) or {}).get(lvl, []) or []:
            out[str(s).lower().replace(" (postgresql)", "").replace(" (tda)", "")] = "gap" if lvl == "gaps" else lvl
    out.setdefault("machine learning", "strong")
    out.setdefault("statistics", "strong")
    return out


def detect_skills(text: str) -> list[str]:
    return sorted(k for k, pats in SYN.items() if any(re.search(p, text, re.I) for p in pats))


def years_required(text: str) -> int | None:
    m = re.findall(r"(\d{1,2})\s*\+?\s*(?:-|to)?\s*\d{0,2}\s*\+?\s*years?(?:'|’)?\s*(?:of\s+)?(?:professional\s+|relevant\s+|industry\s+|work\s+)?experience", text, re.I)
    vals = [int(x) for x in m if 0 < int(x) < 20]
    return min(vals) if vals else None


def _graduation_years(profile: dict) -> set[int]:
    """Every graduation year the profile allows for (education.graduation_year, or each of graduation_scenarios)."""
    said = [(profile.get("education") or {}).get("graduation_year")]
    said += [v.get("graduation") for v in (profile.get("graduation_scenarios") or {}).values() if isinstance(v, dict)]
    return {int(y) for x in said for y in re.findall(r"20\d\d", str(x or ""))}


def score_job(job: dict, profile: dict, settings: dict, now: datetime | None = None) -> dict:
    """job: dict with title, company, locations, description, employment_type, sponsorship, posted_at, deadline,
    verified_source, international, watchlist, extraction. Returns scoring dict."""
    now = now or datetime.now(timezone.utc)
    title = job.get("title") or ""
    desc = job.get("description") or ""
    text = f"{title}\n{desc}"
    locs = job.get("locations") or []
    ext = job.get("extraction") or {}
    w = settings["weights"]
    reasons_no, reasons_unclear, flags, notes = [], [], [], []

    track, from_title = classify_track(title, desc)
    # ---- eligibility ----
    canada = any(is_canada(l) for l in locs)
    rscope = remote_scope(locs, desc)
    sponsor = (job.get("sponsorship") or "").lower()
    if _required(CITIZEN, text) or "citizenship is required" in sponsor or ext.get("citizenship_or_pr_required"):
        if _has(r"(?:able|eligible|ability) to (?:obtain|get) (?:a )?(?:security|secret) clearance", text) and not ext.get("citizenship_or_pr_required") and not _has(r"citizenship required|must be a (?:canadian )?citizen|must (?:have|hold)", text):
            reasons_unclear.append("Check eligibility to obtain clearance")
        else:
            reasons_no.append("Requires citizenship / PR or security clearance")
    if _required(FRENCH, text) or ext.get("french_required"):
        reasons_no.append("French / bilingual required (French is on hold)")
    if job.get("international"):
        if "offers sponsorship" not in sponsor and not ext.get("sponsorship_offered"):
            reasons_unclear.append("International role: sponsorship not explicit")
    elif not canada:
        if rscope in ("canada", "worldwide", "north_america"):
            pass
        elif rscope == "us_only":
            reasons_no.append("Remote limited to the US")
        elif rscope == "other_only":
            reasons_no.append("Remote limited to another country")
        elif rscope == "unclear":
            reasons_unclear.append("Remote, but Canada eligibility not stated")
        elif locs:
            reasons_no.append("Location outside Canada without sponsorship")
        else:
            reasons_unclear.append("Location not stated")
    if canada and ("does not offer sponsorship" in sponsor or _has(r"(no|not|unable to) (provide )?(visa )?sponsor", text)):
        reasons_unclear.append("'No sponsorship' on a Canadian role — a PGWP usually needs none (verify)")
    if job.get("employment_type") == "parttime" and not (in_gta(locs) or rscope in ("canada", "worldwide", "north_america")):
        reasons_no.append("Part-time outside 60 km of Toronto and not remote")
    if job.get("employment_type") == "parttime":
        reasons_unclear.append("Part-time: check weekly hours vs study-permit limit")
    grad_years = sorted({int(y) for y in re.findall(r"graduat\w*[^.\n]{0,60}?(20\d\d)", text, re.I)})
    mine = _graduation_years(profile)
    if grad_years and mine and not mine & set(grad_years):
        reasons_unclear.append(f"Graduation window mentions {', '.join(map(str, grad_years))} (you: {', '.join(map(str, sorted(mine)))})")
    gpa = re.search(r"(?:gpa|grade point average)[^.\n]{0,25}?([234]\.\d{1,2})", text, re.I)
    if gpa and float(gpa.group(1)) > float((profile.get("education") or {}).get("gpa", 3.5)):
        reasons_no.append(f"GPA cutoff {gpa.group(1)} above yours")
    yrs = ext.get("years_min") if ext.get("years_min") is not None else years_required(text)
    entry, level_reason = job_level(job, yrs)
    if not track and _has(r"\b(?:marketing|student (?:services|housing|support|advisor)|campus (?:advisor|ambassador)|retail sales|social media|human resources)\b", title) and not _has(RESEARCH_ENTRY, title):
        reasons_no.append("Outside the selected technical and research roles")
    if settings.get("entry_level_only", True) and not entry:
        reasons_no.insert(0, level_reason)
    if job.get("sheet"):  # a shared sheet's row is always shown; what would have hidden it becomes something to check
        reasons_no, reasons_unclear = [], reasons_no + reasons_unclear
    eligibility = "no" if reasons_no else ("unclear" if reasons_unclear else "ok")

    # ---- skills (35) ----
    levels = skill_levels(profile)
    req = ext.get("skills_required") or detect_skills(text)
    req = [s.lower() for s in req]
    if req:
        got = [levels.get(s, "gap" if s in levels else None) for s in req]
        known = [(s, g) for s, g in zip(req, got, strict=True) if g is not None]
        unknown = [s for s, g in zip(req, got, strict=True) if g is None]
        denom = len(known) + 0.5 * len(unknown)
        val = sum(LEVEL_W[g] for _, g in known) / denom if denom else 0.5
        matched = [s for s, g in known if g in ("strong", "working")]
        missing = [s for s, g in known if g in ("gap", "exposure")] + unknown
        skills_pts = w["skills"] * min(1.0, val)
    else:
        matched, missing = [], []
        skills_pts = w["skills"] * 0.55
        notes.append("Description not captured — skills estimated")

    # ---- role fit (20) ----
    targets = {"A": ["quantitative analyst", "risk analyst", "quant developer", "financial data analyst", "quant research"],
               "B": ["software engineer new grad", "software developer", "data analyst", "data scientist", "machine learning engineer",
                     "backend developer", "full stack developer", "business intelligence analyst", "qa automation engineer", "cloud engineer"],
               "C": ["it support analyst", "technical support specialist", "help desk analyst"]}
    if track:
        best = max(fuzz.token_set_ratio(title.lower(), t) for t in targets[track]) / 100
        role_pts = w["role_fit"] * ((0.5 + 0.5 * best) if from_title else 0.35 * best)
        if not from_title:
            notes.append("Role inferred from description, not title")
    else:
        role_pts = w["role_fit"] * 0.15

    # ---- experience (15) ----
    if _has(SENIOR, title) and not _has(JUNIOR, title):
        exp_pts = w["experience"] * 0.1
        notes.append("Senior-level title")
    elif yrs is None or yrs <= 2:
        exp_pts = w["experience"] * (1.0 if (yrs is not None or _has(JUNIOR, title) or job.get("employment_type") == "internship") else 0.8)
    else:
        exp_pts = w["experience"] * max(0.0, 1 - 0.3 * (yrs - 2))
        notes.append(f"Asks {yrs}+ years")

    # ---- education (10) ----
    edu = 1.0
    if _has(r"(phd|ph\.d|doctoral)( degree)? (is )?required|master'?s (degree )?(is )?required", text):
        edu = 0.3
    elif "Degrees:" in desc and "Bachelor" not in desc and ("Master" in desc or "PhD" in desc):
        edu = 0.4
    if any("GPA cutoff" in r for r in reasons_no):
        edu = 0.2
    edu_pts = w["education"] * edu

    # ---- company (10) ----
    comp = (job.get("company") or "").lower()
    if job.get("watchlist"):
        comp_pts = w["company"]
    elif _has(r"bank|capital|financ|invest|asset|insur|pension|securities|wealth|trading|fund|credit", comp + " " + desc[:500]):
        comp_pts = w["company"] * 0.8
    else:
        comp_pts = w["company"] * 0.5
    if _has(AGENCY, text):
        flags.append("Agency")
        comp_pts *= 0.5

    boost = settings["track_boost"].get(track or "", 0) * (w["track_boost"] / 10)
    relevance = round(min(100.0, skills_pts + role_pts + exp_pts + edu_pts + comp_pts + boost), 1)
    if track is None:
        relevance = min(relevance, 35.0)

    # ---- flags ----
    scam_hits = [p for p in SCAM if _has(p, text)]
    if len(scam_hits) >= 1 and _has(r"payment|fee|bank|equipment|wire|crypto", text) or len(scam_hits) >= 2:
        flags.append("Likely scam")
    elif scam_hits:
        flags.append("Suspicious")
    if not job.get("verified_source"):
        flags.append("Unverified")

    # ---- priority ----
    urgent = False
    dl = job.get("deadline")
    if dl:
        try:
            d = datetime.fromisoformat(str(dl)[:10]).replace(tzinfo=timezone.utc)
            urgent = timedelta(0) <= d - now <= timedelta(days=7)
        except ValueError:
            pass
    p = job.get("posted_at")
    fresh = bool(p and now - p <= timedelta(hours=24))
    if relevance >= 85 or (relevance >= 72 and (urgent or fresh)):
        priority = "High"
    elif relevance >= 60:
        priority = "Medium"
    else:
        priority = "Low"

    return {
        "track": track, "relevance": relevance, "eligibility": eligibility,
        "eligibility_reasons": reasons_no + reasons_unclear, "priority": priority, "flags": flags,
        "breakdown": {"skills": round(skills_pts, 1), "role_fit": round(role_pts, 1), "experience": round(exp_pts, 1),
                      "education": round(edu_pts, 1), "company": round(comp_pts, 1), "track_boost": round(boost, 1),
                      "matched_skills": matched, "missing_skills": missing, "years_required": yrs, "level": level_reason, "notes": notes,
                      "remote_scope": rscope},
    }


def pick_top(candidates: list[dict], settings: dict) -> list[int]:
    """candidates: dicts with id, track, relevance, eligibility, flags. Returns ids in display order."""
    cut = settings["cutoffs"]["top_picks"]
    pool = [c for c in candidates if c["track"] and c["relevance"] >= cut and c["eligibility"] != "no"
            and not ({"Suspicious", "Likely scam"} & set(c["flags"]))]
    pool.sort(key=lambda c: -c["relevance"])
    quota = settings["top_picks_quota"]
    chosen, used = [], {"A": 0, "B": 0, "C": 0}
    for c in pool:
        if used[c["track"]] < quota.get(c["track"], 0):
            chosen.append(c)
            used[c["track"]] += 1
    for c in pool:  # fill remaining slots up to max with best leftovers (A/B only)
        if len(chosen) >= settings["top_picks_max"]:
            break
        if c not in chosen and c["track"] in ("A", "B"):
            chosen.append(c)
    chosen = chosen[: settings["top_picks_max"]]
    chosen.sort(key=lambda c: -c["relevance"])
    return [c["id"] for c in chosen]
