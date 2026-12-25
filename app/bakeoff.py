"""Writing-model bake-off: same tailoring task on ~10 real JDs x each candidate model.
Scores: claim-check failures, JD keyword coverage, and the owner's blind preference."""
from __future__ import annotations

import random
from collections import defaultdict

from sqlalchemy import select

from . import bank as B
from . import tailor, writer
from .models import AIOutput, Job


def run(s, settings, job_ids: list[int], confirmed: bool = False) -> dict:
    bk = B.load()
    cands = [c for c in settings["writing"]["candidates"] if writer.available(c["provider"])]
    if not cands:
        raise writer.WriterUnavailable("No writing-model keys set (anthropic/openai/gemini)")
    results = []
    for jid in job_ids[:10]:
        j = s.get(Job, jid)
        a = tailor.analyze(j)
        sel = tailor.select_content(bk, a)
        outs = []
        for c in cands:
            local = {**settings, "writing": {**settings["writing"], "provider": c["provider"], "model": c["model"]}}
            try:
                props = tailor.propose_rewrites(s, local, sel, a, bk)
            except Exception as e:  # noqa: BLE001
                outs.append({"model": c["model"], "provider": c["provider"], "error": str(e)[:200]})
                continue
            text = " ".join(p["proposed"] for p in props)
            kw = len(set(tailor._kw_hits(text, a)))
            outs.append({"model": c["model"], "provider": c["provider"], "proposals": props,
                         "claim_failures": sum(1 for p in props if p["problems"]), "n": len(props), "keyword_hits": kw})
        random.shuffle(outs)
        for i, o in enumerate(outs):
            o["blind"] = "ABC"[i]
        results.append({"job_id": jid, "title": j.title, "company": j.company.name, "outputs": outs, "vote": None})
    o = AIOutput(kind="bakeoff", content={"results": results})
    s.add(o)
    s.flush()
    return {"id": o.id, **o.content}


def vote(s, run_id: int, job_id: int, blind: str) -> None:
    o = s.get(AIOutput, run_id)
    c = dict(o.content)
    for r in c["results"]:
        if r["job_id"] == job_id:
            r["vote"] = blind
    o.content = c


def summary(s, run_id: int | None = None) -> dict:
    q = select(AIOutput).where(AIOutput.kind == "bakeoff").order_by(AIOutput.id.desc())
    o = s.get(AIOutput, run_id) if run_id else s.execute(q).scalars().first()
    if not o:
        return {}
    agg = defaultdict(lambda: {"claim_failures": 0, "proposals": 0, "keyword_hits": 0, "votes": 0, "errors": 0, "jobs": 0})
    for r in o.content["results"]:
        for out in r["outputs"]:
            m = agg[out["model"]]
            m["jobs"] += 1
            if out.get("error"):
                m["errors"] += 1
                continue
            m["claim_failures"] += out["claim_failures"]
            m["proposals"] += out["n"]
            m["keyword_hits"] += out["keyword_hits"]
            if r["vote"] == out["blind"]:
                m["votes"] += 1
    table = []
    for model, m in agg.items():
        fail_rate = m["claim_failures"] / m["proposals"] if m["proposals"] else 1
        score = 40 * (1 - fail_rate) + 30 * min(1, m["keyword_hits"] / max(1, m["jobs"] * 8)) + 30 * (m["votes"] / max(1, len(o.content["results"])))
        table.append({"model": model, **m, "claim_fail_rate": round(fail_rate, 2), "score": round(score, 1)})
    table.sort(key=lambda t: -t["score"])
    return {"id": o.id, "table": table, "results": o.content["results"]}
