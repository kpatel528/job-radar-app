"""The reviewer behind the correction round: it finds real faults, leaves good lines alone, and never makes a draft worse."""
import copy

from app import quick_tailor as q

BK = {"contact": {"name": "Asha Rao"}, "skills": {"strong": ["Python", "SQL"], "gaps": ["Kubernetes"]}, "entries": [
    {"id": "e", "section": "experience", "title": "Intern", "org": "Birch", "dates": "May 2025 - Aug 2025", "facts": [
        "Automated invoice checks in Python", "The invoice checks cover 3,000 invoices per month", "Projected to save an estimated 18% in cloud spend"]},
    {"id": "p", "section": "projects", "title": "Radar", "dates": "2026 - Present", "facts": ["Built a dashboard in SQL with 94% accuracy", "Tested the hosted site and wrote docs"]}]}
LIB, FACTS, OK = q._fact_library(BK)


def plan(*bullets, entry="e", **k):
    return {"evidence": [], "headline_title": "Data Analyst", "skill_lines": [{"label": x, "items": ["Python"]} for x in "abc"],
            "experience": [{"entry_id": entry, "bullets": [{"text": t, "fact_ids": ids} for t, ids in bullets]}] if entry == "e" else [],
            "projects": [{"entry_id": entry, "bullets": [{"text": t, "fact_ids": ids} for t, ids in bullets]}] if entry == "p" else [], **k}


def said(p):
    return " | ".join(m for _, m in q.review(p, BK, FACTS, OK))


def test_untrue_lines_are_named():
    assert "is not in the facts" in said(plan(("Checked 5,000 invoices in Python", ["e-f1", "e-f2"])))
    assert "Kubernetes" in said(plan(("Automated checks on Kubernetes", ["e-f1"])))
    assert "estimated" in said(plan(("Cut cloud spend 18%", ["e-f3"])))
    assert "cites no fact" in said(plan(("Built a dashboard in SQL", ["p-f1"])))  # a fact of another entry


def test_weak_lines_are_named_and_good_ones_are_not():
    assert "ends on purpose or praise" in said(plan(("Automated invoice checks in Python, ensuring accuracy", ["e-f1"])))
    assert "strong action verb" in said(plan(("Responsible for invoice checks in Python", ["e-f1"])))
    assert "leaves out the number" in said(plan(("Automated monthly invoice checks", ["e-f2"])))
    assert "present tense" in said(plan(("Test the site and documented the API", ["p-f2"]), entry="p"))
    good = said(plan(("Automated Python checks on 3,000 invoices per month", ["e-f1", "e-f2"])))
    assert "Automated" not in good
    assert "present tense" not in said(plan(("Test the local app and hosted site", ["p-f2"]), entry="p"))


def test_unused_proof_is_named():
    p = plan(("Automated invoice checks in Python", ["e-f1"]), evidence=[{"need": "SQL dashboards", "fact_ids": ["p-f1"]}, {"need": "Go", "fact_ids": []}])
    assert 'wants "SQL dashboards" and p-f1' in said(p) and '"Go"' not in said(p)


def test_correction_round_keeps_the_better_draft():
    good = plan(*[("Automated Python checks on 3,000 invoices per month", ["e-f1", "e-f2"])] * 18)
    bad = copy.deepcopy(good)
    for b in bad["experience"][0]["bullets"][:4]:
        b["text"] = "Automated 9,999 checks"
    seen = []
    out, info = q.improve(bad, BK, FACTS, OK, lambda problems, d: seen.append(problems) or good)
    assert out is good and info["second_pass"] and "9,999" in seen[0][0]  # the worst faults come first
    worse = plan(("Responsible for 7,777 things", ["e-f1"]))
    assert q.improve(bad, BK, FACTS, OK, lambda *_: worse)[0] is bad
    assert q.improve(bad, BK, FACTS, OK, lambda *_: None)[0] is bad
