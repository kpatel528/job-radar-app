"""Content bank (content_bank/bank.yaml, gitignored): the single source of truth for resume facts.
Old resumes are imported as *candidates*; only owner-approved variants enter the bank."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import yaml
from rapidfuzz import fuzz
from sqlalchemy import select

from .config import ROOT, load_profile
from .models import BankCandidate
from .scoring import detect_skills

BANK_DIR = ROOT / "content_bank"
BANK_PATH = BANK_DIR / "bank.yaml"
NUM_RX = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?\s*(?:%|\+|k\b|K\b|ms\b|x\b)?")
THEMES = {
    "quant": r"quant|portfolio|volatil|risk|stock|market|financ|trading|cluster|anomal|statistic|regression|walk-forward",
    "analytics": r"analy|sql|dashboard|kpi|insight|report|data|etl|visuali|power bi|tableau|excel|pandas",
    "software": r"react|flask|node|express|api|websocket|full-stack|backend|frontend|deploy|app|javascript|python|embedded|firmware|c\b",
    "ml": r"machine learning|model|yolo|pytorch|scikit|classif|predict|vision|neural|ai\b|gemini|llm",
    "operations": r"process|workflow|stakeholder|customer|escalat|procedur|operation|team|lead|present|document",
}


# ---------------- bank file ----------------
def empty_bank() -> dict:
    p = load_profile()
    return {"version": 1, "contact": {"name": "", "location": "Toronto, ON", "email": "", "linkedin": "", "github": "", "website": ""},
            "education": [], "skill_lines": [], "skills": p.get("skills", {}), "claims_to_avoid": [],
            "rejected_rewrites": [], "entries": []}


def _read_raw(s=None) -> str | None:
    from . import runtime, storage
    if runtime.db_storage():
        raw = storage.get("bank.yaml", s)
        return raw.decode() if raw else None
    return BANK_PATH.read_text() if BANK_PATH.exists() else None


def load(s=None) -> dict:
    raw = _read_raw(s)
    if raw is None:
        return empty_bank()
    b = yaml.safe_load(raw) or {}
    base = empty_bank()
    base.update(b)
    return base


def save(bank: dict, s=None) -> None:
    from . import runtime, storage
    text = yaml.safe_dump(bank, sort_keys=False, allow_unicode=True, width=140)
    if runtime.db_storage():
        storage.put("bank.yaml", text.encode(), s)
        return
    BANK_DIR.mkdir(exist_ok=True)
    tmp = BANK_PATH.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(BANK_PATH)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "entry"


def tags_for(text: str) -> list[str]:
    return [t for t, rx in THEMES.items() if re.search(rx, text, re.I)]


def numbers(text: str) -> set[str]:
    out = set()
    for m in NUM_RX.findall(text):
        v = re.sub(r"[\s,+]", "", m).lower()
        v = v.rstrip("%kx").replace("ms", "")
        if v and v not in {"1", "2", "3", "4", "0"}:  # tiny counts are too common to police
            out.add(v)
    return out


def find_entry(bank: dict, title: str, org: str = "") -> dict | None:
    best, score = None, 0
    for e in bank["entries"]:
        sc = max(fuzz.token_set_ratio(title, e["title"]), fuzz.partial_ratio(title.lower(), e["title"].lower()) - 5)
        if org and e.get("org"):
            sc = (sc + fuzz.token_set_ratio(org, e["org"])) / 2 if sc < 90 else sc
        if sc > score:
            best, score = e, sc
    return best if score >= 80 else None


def entry_facts_text(e: dict) -> str:
    approved = [v["text"] for v in e.get("variants", []) if v.get("status") == "approved"]
    return "\n".join([*(e.get("facts") or []), *approved, e.get("subtitle", ""), " ".join(e.get("tech") or [])])


# ---------------- LaTeX parsing (finished resumes, trust 2) ----------------
def _detex(s: str) -> str:
    s = re.sub(r"\\textsubscript\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\(textbf|textit|emph|small|footnotesize)\{([^}]*)\}", r"\2", s)
    s = s.replace("\\%", "%").replace("\\&", "&").replace("\\$", "$").replace("\\#", "#").replace("\\_", "_")
    s = s.replace("---", "—").replace("--", "–").replace("~", " ")
    return re.sub(r"\s+", " ", s).strip()


def parse_tex(tex: str) -> dict:
    """Returns {header, education, skill_lines, coursework, entries:[{section,title,location,org/subtitle,dates,bullets}]}"""
    out = {"entries": [], "skill_lines": [], "coursework": [], "education": []}
    section = None
    lines = tex.splitlines()
    i = 0
    cur = None
    while i < len(lines):
        ln = lines[i].strip()
        m = re.match(r"\\section\{(.+)\}", ln)
        if m:
            section = _detex(m.group(1)).lower()
        if ln.startswith("\\resumeSubheading"):
            args, j = [], i + 1
            while len(args) < 4 and j < len(lines):
                args += re.findall(r"\{((?:[^{}]|\{[^{}]*\})*)\}", lines[j])
                j += 1
            a = [_detex(x) for x in args[:4]] + [""] * (4 - len(args[:4]))
            kind = "education" if section and "education" in section else ("project" if section and "project" in section else "experience")
            cur = {"section": kind, "title": a[0], "location": a[1], "org": a[2], "dates": a[3], "bullets": []}
            if kind == "education":
                out["education"].append({"school": a[0], "location": a[1], "degree": a[2], "dates": a[3]})
            else:
                out["entries"].append(cur)
            i = j
            continue
        m = re.match(r"\\resumeItem\{(.+)\}\s*$", ln)
        if m and cur is not None:
            cur["bullets"].append(_detex(m.group(1)))
        m = re.search(r"\\textbf\{([^}]+):\}\s*(.+)", ln) or (re.search(r"\\textbf\{([^}]+):\}", ln) and None)
        if m is None and re.search(r"\\textbf\{([^}]+):\}", ln):
            label = _detex(re.search(r"\\textbf\{([^}]+):\}", ln).group(1))
            body = _detex(lines[i].split("}", 1)[1]) if "}" in lines[i] else ""
            if not body and i + 1 < len(lines):
                body = ""
            _skill_or_course(out, section, label, re.sub(r"\\textbf\{[^}]+:\}", "", ln))
        elif m:
            _skill_or_course(out, section, _detex(m.group(1)), m.group(2))
        i += 1
    # skills lines where the label and items are on the line after "\footnotesize{\item{"
    return out


def _skill_or_course(out, section, label, rest):
    rest = _detex(rest.rstrip("}").strip())
    if not rest:
        return
    items = [x.strip() for x in re.split(r",(?![^()]*\))", rest) if x.strip()]
    if "course" in label.lower():
        out["coursework"] = items
    elif section and "skill" in section:
        out["skill_lines"].append({"label": label, "items": items})


def parse_header(tex: str) -> dict:
    h = {}
    m = re.search(r"\{\\Large \\textbf\{([^}]+)\}\}", tex)
    h["name"] = m.group(1) if m else ""
    m = re.search(r"mailto:([^}]+)\}", tex)
    h["email"] = m.group(1) if m else ""
    m = re.search(r"href\{https?://(?:www\.)?(linkedin\.com/[^}]+)\}", tex)
    h["linkedin"] = m.group(1) if m else ""
    m = re.search(r"href\{https?://(github\.com/[^}]+)\}", tex)
    h["github"] = m.group(1) if m else ""
    m = re.search(r"href\{(https?://[^}]+)\}\{(?:Portfolio|Website)\}", tex)
    h["website"] = m.group(1) if m else ""
    m = re.search(r"\\footnotesize\{([A-Za-z .]+, [A-Z]{2})", tex)
    h["location"] = m.group(1) if m else "Toronto, ON"
    return h


# ---------------- PDF parsing (older resumes, trust 3) ----------------
BULLET_RX = re.compile(r"^\s*[•●▪◦\-–\u2022\uf0b7]\s*")


def parse_pdf_text(text: str) -> list[dict]:
    """Heuristic: bullets start with a bullet glyph; the nearest preceding non-bullet line(s) name the entry."""
    entries, cur, last_heading, buf, prev = [], None, "Unsorted", None, ""
    lines = [l.rstrip() for l in text.splitlines() if l.strip()]
    for ln in lines:
        if BULLET_RX.match(ln):
            if buf is not None and cur is not None:
                cur["bullets"].append(buf)
            if cur is None or cur["title"] != last_heading:
                cur = {"section": "unknown", "title": last_heading, "org": "", "dates": "", "bullets": []}
                entries.append(cur)
            buf = BULLET_RX.sub("", ln).strip()
        elif buf is not None and ln[:1].islower():
            buf += " " + ln.strip()
        else:
            if buf is not None and cur is not None:
                cur["bullets"].append(buf)
                buf = None
            if len(ln) < 120 and not ln.isupper():
                line = re.sub(r"\s{2,}.*$", "", ln).strip()
                last_heading = f"{prev} | {line}" if prev else line
                prev = line
    if buf is not None and cur is not None:
        cur["bullets"].append(buf)
    return [e for e in entries if e["bullets"]]


def pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    return "\n".join(p.extract_text() or "" for p in PdfReader(str(path)).pages)


# ---------------- import + review ----------------
def bootstrap_from_tex(tex_path: Path) -> dict:
    """Create bank skeleton (contact, education, skill lines, entries without approved bullets) from a finished resume."""
    tex = tex_path.read_text()
    parsed, header = parse_tex(tex), parse_header(tex)
    bank = load()
    bank["contact"] = {**bank.get("contact", {}), **{k: v for k, v in header.items() if v}}
    if not bank["education"] and parsed["education"]:
        p = load_profile().get("education", {})
        bank["education"] = [{**e, "coursework": parsed["coursework"], "gpa": p.get("gpa"),
                              "note": "coursework/GPA: verify against transcript"} for e in parsed["education"]]
    if not bank["skill_lines"]:
        bank["skill_lines"] = parsed["skill_lines"]
    profile_projects = {slug(p["name"]): p for p in load_profile().get("projects", [])}
    for e in parsed["entries"]:
        if find_entry(bank, e["title"], e["org"]):
            continue
        facts = []
        for pp in profile_projects.values():
            if fuzz.token_set_ratio(pp["name"], e["title"]) >= 70:
                facts = list(pp.get("facts", []))
        stack = e["org"].split("—", 1)[1] if e["section"] == "project" and "—" in e["org"] else ""
        bank["entries"].append({
            "id": slug(e["title"]), "section": e["section"], "title": e["title"], "location": e["location"],
            "org": e["org"] if e["section"] == "experience" else e["location"],
            "subtitle": e["org"] if e["section"] == "project" else "", "dates": e["dates"],
            "facts": facts, "tech": [t.strip() for t in stack.split(",") if t.strip()], "variants": []})
    save(bank)
    return bank


def import_candidates(s, source: str, entries: list[dict], trust: int) -> int:
    bank = load()
    existing = {(c.text.strip().lower()) for c in s.execute(select(BankCandidate)).scalars()}
    n = 0
    for e in entries:
        target = find_entry(bank, e["title"], e.get("org", ""))
        for b in e["bullets"]:
            t = re.sub(r"\s+", " ", b).strip()
            if len(t) < 25 or t.lower() in existing:
                continue
            existing.add(t.lower())
            s.add(BankCandidate(source=source, trust=trust, entry_title=target["title"] if target else e["title"],
                                entry_id=target["id"] if target else None, text=t, group_key="", tags=tags_for(t)))
            n += 1
    s.flush()
    regroup(s)
    return n


def regroup(s) -> None:
    """Group near-duplicate pending candidates and compute conflicts against verified facts."""
    bank = load()
    cands = s.execute(select(BankCandidate).where(BankCandidate.status == "pending").order_by(BankCandidate.trust, BankCandidate.id)).scalars().all()
    groups: list[tuple[str, str]] = []  # (key, representative text)
    trusted_text: dict[str, str] = {}
    for c in cands:
        if c.trust <= 2:
            trusted_text[c.entry_title] = trusted_text.get(c.entry_title, "") + "\n" + c.text
    known_skills = {x.lower() for lvl in ("strong", "working", "exposure") for x in (bank.get("skills", {}).get(lvl) or [])}
    avoid = [a.lower() for a in bank.get("claims_to_avoid", [])]
    for c in cands:
        key = None
        for k, rep in groups:
            if fuzz.token_sort_ratio(c.text, rep) >= 82:
                key = k
                break
        if key is None:
            key = hashlib.sha1(c.text.encode(), usedforsecurity=False).hexdigest()[:10]
            groups.append((key, c.text))
        c.group_key = key
        conflicts = []
        entry = next((e for e in bank["entries"] if e["id"] == c.entry_id), None)
        verified = (entry_facts_text(entry) if entry else "") + "\n" + trusted_text.get(c.entry_title, "")
        if c.trust >= 3:
            missing = numbers(c.text) - numbers(verified)
            if missing:
                conflicts.append(f"Numbers not in verified sources: {', '.join(sorted(missing))}")
        if c.entry_id is None:
            conflicts.append("No matching experience/project in the bank — assign it or reject")
        unknown = [sk for sk in detect_skills(c.text) if sk not in known_skills and sk not in {"rest apis", "machine learning", "statistics"}]
        gaps = {x.lower() for x in (bank.get("skills", {}).get("gaps") or [])}
        if [u for u in unknown if u in gaps]:
            conflicts.append(f"Mentions skills listed as gaps: {', '.join(u for u in unknown if u in gaps)}")
        if any(a and a in c.text.lower() for a in avoid):
            conflicts.append("Matches a claim to avoid")
        c.conflicts = conflicts


def approve(s, cand_id: int, text: str | None = None, entry_id: str | None = None) -> None:
    c = s.get(BankCandidate, cand_id)
    bank = load(s)
    entry = next((e for e in bank["entries"] if e["id"] == (entry_id if entry_id is not None else c.entry_id)), None)
    if entry is None:
        raise ValueError("Pick which experience/project this bullet belongs to")
    final = (text or c.text).strip()
    if any(a.lower() in final.lower() for a in bank.get("claims_to_avoid", []) if a):
        raise ValueError("Text matches a claim to avoid")
    vid = f"{entry['id']}-{len(entry.get('variants', [])) + 1}"
    entry.setdefault("variants", []).append({"id": vid, "text": final, "tags": tags_for(final), "status": "approved",
                                             "source": c.source})
    save(bank, s)
    c.status, c.entry_id = "approved", entry["id"]
    # siblings in the same near-duplicate group are resolved by this choice
    for sib in s.execute(select(BankCandidate).where(BankCandidate.group_key == c.group_key, BankCandidate.status == "pending",
                                                     BankCandidate.id != c.id)).scalars():
        sib.status = "rejected"


def reject(s, cand_id: int) -> None:
    s.get(BankCandidate, cand_id).status = "rejected"
