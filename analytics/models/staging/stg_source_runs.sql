select
    id                                              as source_run_id,
    run_id,
    source_key,
    split_part(source_key, ':', 1)                  as source_kind,
    lower(status)                                   as status,
    coalesce(items_seen, 0)                         as items_seen,
    coalesce(items_new, 0)                          as items_new,
    coalesce(cost_usd, 0)                           as cost_usd,
    started_at,
    finished_at,
    date_diff('millisecond', started_at, finished_at) / 1000.0 as duration_seconds,
    coalesce(had_error, false) or lower(status) = 'failed'    as is_failure
from {{ source('jobradar', 'source_runs') }}
