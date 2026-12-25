-- Grain: one row per source fetched in a search run.
select
    sr.source_run_id,
    sr.run_id,
    md5(sr.source_key)                                  as source_sk,
    cast(strftime(sr.started_at, '%Y%m%d') as integer)  as date_key,
    r.run_kind,
    sr.status,
    sr.is_failure,
    sr.items_seen,
    sr.items_new,
    sr.duration_seconds,
    sr.cost_usd
from {{ ref('stg_source_runs') }} sr
join {{ ref('stg_runs') }} r using (run_id)
