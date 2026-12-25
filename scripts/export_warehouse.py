"""Extract Job Radar's operational data into a DuckDB file for the dbt warehouse in analytics/ (the "EL" of ELT).

    .venv/bin/python scripts/export_warehouse.py                  # from the app's database (SQLite or DATABASE_URL)
    .venv/bin/python scripts/export_warehouse.py --demo 400       # synthetic data (CI, demos) - no real data involved

Only analytics columns are copied. Application notes and contacts, resume text, job descriptions and API keys are never
exported. Read-only: the app's database is only SELECTed from. Output: analytics/jr_raw.duckdb (git-ignored); dbt builds analytics/warehouse.duckdb from it.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "analytics" / "jr_raw.duckdb"

# table -> [(column, duckdb type)]. The column list is the allow-list of what leaves the app.
TABLES: dict[str, list[tuple[str, str]]] = {
    "companies": [("id", "INTEGER"), ("name", "VARCHAR"), ("industry", "VARCHAR"), ("watchlist", "BOOLEAN")],
    "jobs": [("id", "INTEGER"), ("company_id", "INTEGER"), ("title", "VARCHAR"), ("locations", "JSON"),
             ("remote_scope", "VARCHAR"), ("employment_type", "VARCHAR"), ("term", "VARCHAR"),
             ("posted_at", "TIMESTAMPTZ"), ("first_seen_at", "TIMESTAMPTZ"), ("last_seen_at", "TIMESTAMPTZ"),
             ("status", "VARCHAR"), ("track", "VARCHAR"), ("relevance", "DOUBLE"), ("eligibility", "VARCHAR"),
             ("priority", "VARCHAR"), ("sponsorship", "VARCHAR"), ("international", "BOOLEAN"), ("is_new", "BOOLEAN"),
             ("dismissed", "BOOLEAN"), ("skills_required", "JSON"), ("has_description", "BOOLEAN")],
    "job_sources": [("id", "INTEGER"), ("job_id", "INTEGER"), ("source_key", "VARCHAR"), ("seen_at", "TIMESTAMPTZ"),
                    ("baseline", "BOOLEAN")],
    "runs": [("id", "INTEGER"), ("kind", "VARCHAR"), ("started_at", "TIMESTAMPTZ"), ("finished_at", "TIMESTAMPTZ"),
             ("status", "VARCHAR")],
    "source_runs": [("id", "INTEGER"), ("run_id", "INTEGER"), ("source_key", "VARCHAR"), ("status", "VARCHAR"),
                    ("items_seen", "INTEGER"), ("items_new", "INTEGER"), ("cost_usd", "DOUBLE"),
                    ("started_at", "TIMESTAMPTZ"), ("finished_at", "TIMESTAMPTZ"), ("had_error", "BOOLEAN")],
    "applications": [("id", "INTEGER"), ("job_id", "INTEGER"), ("stage", "VARCHAR"), ("outcome", "VARCHAR"),
                     ("applied_at", "TIMESTAMPTZ"), ("first_response_at", "TIMESTAMPTZ"), ("created_at", "TIMESTAMPTZ"),
                     ("archived", "BOOLEAN"), ("tailored_resume", "BOOLEAN")],
    "application_events": [("id", "INTEGER"), ("application_id", "INTEGER"), ("at", "TIMESTAMPTZ"), ("kind", "VARCHAR")],
    "llm_calls": [("id", "INTEGER"), ("at", "TIMESTAMPTZ"), ("provider", "VARCHAR"), ("model", "VARCHAR"),
                  ("task", "VARCHAR"), ("tokens_in", "INTEGER"), ("tokens_out", "INTEGER"), ("cost", "DOUBLE"),
                  ("status", "VARCHAR")],
    "budget_ledger": [("id", "INTEGER"), ("at", "TIMESTAMPTZ"), ("category", "VARCHAR"), ("amount", "DOUBLE")],
}


def _from_app() -> dict[str, list[tuple]]:
    from sqlalchemy import event, select
    from sqlalchemy.orm import Session

    from app import db
    from app.models import Application, ApplicationEvent, BudgetEntry, Company, Job, JobSource, LLMCall, Run, SourceRun

    # Reuse an engine the app already opened (tests); otherwise a fresh one. Not db.init(): that creates tables and adds
    # columns, and this script only reads.
    engine = db.engine or db.make_engine()
    if engine.dialect.name == "postgresql" and engine is not db.engine:
        @event.listens_for(engine, "begin")
        def _read_only(conn):  # the database itself refuses any write in these transactions
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
    out: dict[str, list[tuple]] = {}
    with Session(engine) as s:
        out["companies"] = [(c.id, c.name, c.industry, c.watchlist) for c in s.execute(select(Company)).scalars()]
        out["jobs"] = [(j.id, j.company_id, j.title, json.dumps(j.locations or []), j.remote_scope, j.employment_type, j.term,
                        j.posted_at, j.first_seen_at, j.last_seen_at, j.status, j.track, j.relevance, j.eligibility, j.priority,
                        j.sponsorship, j.international, j.is_new, j.dismissed,
                        json.dumps((j.extraction or {}).get("skills_required") or []), bool(j.description))
                       for j in s.execute(select(Job)).scalars()]
        out["job_sources"] = [(x.id, x.job_id, x.source_key, x.seen_at, x.baseline) for x in s.execute(select(JobSource)).scalars()]
        out["runs"] = [(r.id, r.kind, r.started_at, r.finished_at, r.status) for r in s.execute(select(Run)).scalars()]
        out["source_runs"] = [(r.id, r.run_id, r.source_key, r.status, r.items_seen, r.items_new, r.cost_usd, r.started_at,
                               r.finished_at, bool(r.error)) for r in s.execute(select(SourceRun)).scalars()]
        out["applications"] = [(a.id, a.job_id, a.stage, a.outcome, a.applied_at, a.first_response_at, a.created_at, a.archived,
                                a.resume_version_id is not None) for a in s.execute(select(Application)).scalars()]
        out["application_events"] = [(e.id, e.application_id, e.at, e.kind) for e in s.execute(select(ApplicationEvent)).scalars()]
        out["llm_calls"] = [(c.id, c.at, c.provider, c.model, c.task, c.tokens_in, c.tokens_out, c.cost, c.status)
                            for c in s.execute(select(LLMCall)).scalars()]
        out["budget_ledger"] = [(b.id, b.at, b.category, b.amount) for b in s.execute(select(BudgetEntry)).scalars()]
        s.rollback()
    return out


def _demo(n_jobs: int, seed: int = 7) -> dict[str, list[tuple]]:
    """Synthetic, clearly fake data with realistic shapes (for CI and screenshots)."""
    rnd = random.Random(seed)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    industries = ["Software", "Finance", "Health", "Retail", "Government", None]
    companies = [(i, f"Demo Company {i}", rnd.choice(industries), rnd.random() < 0.15) for i in range(1, 61)]
    sources = ["github:new-grad-list", "github:intern-list", "greenhouse:boards", "lever:postings", "ashby:boards", "csv:import"]
    skills = ["python", "sql", "java", "aws", "docker", "react", "typescript", "kubernetes", "excel", "power bi", "c++", "git"]
    titles = ["Software Engineer Intern", "New Grad Software Engineer", "Data Analyst Intern", "Junior DevOps Engineer",
              "Machine Learning Intern", "Associate Data Engineer", "Software Developer (New Grad)", "Business Analyst Co-op"]
    runs, source_runs, jobs, job_sources, apps, events, calls, ledger = [], [], [], [], [], [], [], []
    for r in range(1, 121):  # ~ every 6 hours for a month
        start = now - timedelta(hours=6 * (120 - r))
        status = rnd.choices(["success", "partial", "failed"], [85, 12, 3])[0]
        runs.append((r, rnd.choice(["scheduled", "scheduled", "manual"]), start, start + timedelta(seconds=rnd.randint(20, 300)), status))
        for sk in sources:
            ok = rnd.random() > 0.06
            seen = rnd.randint(20, 400)
            source_runs.append((len(source_runs) + 1, r, sk, "success" if ok else "failed", seen if ok else 0,
                                rnd.randint(0, 6) if ok else 0, 0.0, start, start + timedelta(seconds=rnd.randint(1, 40)), not ok))
    for j in range(1, n_jobs + 1):
        seen = now - timedelta(hours=rnd.randint(0, 24 * 30))
        elig = rnd.choices(["ok", "unclear", "no"], [55, 25, 20])[0]
        jobs.append((j, rnd.randint(1, 60), rnd.choice(titles), json.dumps([rnd.choice(["Toronto, ON", "Ottawa, ON", "Remote - Canada", "Vancouver, BC"])]),
                     rnd.choice([None, "canada", "us"]), rnd.choice(["internship", "fulltime"]), rnd.choice([None, "Summer 2027", "Fall 2027"]),
                     seen - timedelta(days=rnd.randint(0, 5)) if rnd.random() < 0.7 else None, seen, seen + timedelta(days=rnd.randint(0, 20)),
                     rnd.choices(["open", "closed", "stale"], [70, 20, 10])[0], rnd.choice(["A", "B", "C"]), round(rnd.uniform(30, 100), 1), elig,
                     rnd.choice(["High", "Medium", "Low"]), rnd.choice([None, "yes", "no"]), rnd.random() < 0.1, rnd.random() < 0.8,
                     rnd.random() < 0.1, json.dumps(rnd.sample(skills, rnd.randint(1, 5))), rnd.random() < 0.6))
        for sk in rnd.sample(sources, rnd.randint(1, 2)):
            job_sources.append((len(job_sources) + 1, j, sk, seen, rnd.random() < 0.05))
        if elig != "no" and rnd.random() < 0.12:
            applied = seen + timedelta(days=rnd.randint(0, 6))
            stage = rnd.choices(["Applied", "OA", "Interview", "Offer", "Rejected"], [55, 15, 12, 3, 15])[0]
            resp = applied + timedelta(days=rnd.randint(3, 30)) if stage != "Applied" else None
            a = len(apps) + 1
            apps.append((a, j, stage, "rejected" if stage == "Rejected" else None, applied, resp, applied, False, rnd.random() < 0.7))
            events.append((len(events) + 1, a, applied, "applied"))
            if resp:
                events.append((len(events) + 1, a, resp, stage.lower()))
    models = [("anthropic", "claude-sonnet-5-5", 0.06), ("openrouter", "deepseek-v4.1-flash", 0.004), ("google", "gemini-flash", 0.008)]
    for c in range(1, 301):
        prov, model, unit = rnd.choice(models)
        at = now - timedelta(hours=rnd.randint(0, 24 * 60))
        cost = round(unit * rnd.uniform(0.5, 1.5), 5)
        calls.append((c, at, prov, model, rnd.choice(["quick_tailor", "extract", "project_ideas", "facts_write", "digest"]),
                      rnd.randint(2000, 12000), rnd.randint(300, 4000), cost, rnd.choices(["ok", "error"], [96, 4])[0]))
        ledger.append((c, at, "ai", cost))
    return {"companies": companies, "jobs": jobs, "job_sources": job_sources, "runs": runs, "source_runs": source_runs,
            "applications": apps, "application_events": events, "llm_calls": calls, "budget_ledger": ledger}


def write(rows: dict[str, list[tuple]], out: Path = OUT) -> dict[str, int]:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp.duckdb")
    tmp.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp))
    cat = con.execute("select current_database()").fetchone()[0]
    raw = f'"{cat}".raw'  # fully qualified: the file name (= catalog name) may itself be "raw"
    con.execute(f"CREATE SCHEMA {raw}")
    counts = {}
    for name, cols in TABLES.items():
        con.execute(f"CREATE TABLE {raw}.{name} ({', '.join(f'"{c}" {t}' for c, t in cols)})")
        data = rows.get(name, [])
        if data:
            con.executemany(f"INSERT INTO {raw}.{name} VALUES ({', '.join('?' * len(cols))})", data)
        counts[name] = len(data)
    con.execute(f"CREATE TABLE {raw}._extract AS SELECT now() AS extracted_at")
    con.close()
    tmp.replace(out)  # atomic: dbt never sees a half-written file
    return counts


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--demo", type=int, metavar="N_JOBS", help="write synthetic data instead of reading the app's database")
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args()
    counts = write(_demo(a.demo) if a.demo else _from_app(), a.out)
    print(json.dumps({"out": str(a.out.relative_to(ROOT)) if a.out.is_relative_to(ROOT) else str(a.out), "rows": counts}))


if __name__ == "__main__":
    main()
