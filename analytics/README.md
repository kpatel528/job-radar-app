# Job Radar warehouse (dbt + DuckDB)

ELT over Job Radar's own data: `scripts/export_warehouse.py` extracts analytics columns into `jr_raw.duckdb`
(never notes, contacts, resume text or descriptions), and dbt models it into a star schema in `warehouse.duckdb`.

```
cd job-radar
.venv/bin/python scripts/export_warehouse.py          # or: --demo 400 for synthetic data
cd analytics
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/dbt build --profiles-dir .                  # models + snapshots + tests
.venv/bin/dbt docs generate --profiles-dir .          # lineage graph and column docs in target/
```

| Layer | Models |
|---|---|
| staging (views) | `stg_jobs`, `stg_companies`, `stg_job_sources`, `stg_runs`, `stg_source_runs`, `stg_applications`, `stg_application_events`, `stg_llm_calls`, `stg_budget_ledger` |
| core (tables) | `dim_date`, `dim_company` (contract-enforced), `dim_source`, `fct_job_postings`, `bridge_job_skill`, `fct_source_runs`, `fct_applications`, `fct_llm_calls` (incremental) |
| reporting | `rpt_weekly_pipeline`, `rpt_source_yield`, `rpt_application_funnel`, `rpt_ai_cost_monthly`, `rpt_skill_demand` |
| snapshots | `jobs_status_history` (SCD type 2 on status / eligibility / priority) |

Tests: unique / not-null / relationships / accepted values on keys, custom generic tests (`non_negative`,
`between_0_and_1`, `unique_combination`) and singular tests (funnel never widens, responses never precede
applications, staging and fact row counts reconcile). Source freshness: `dbt source freshness --profiles-dir .`
