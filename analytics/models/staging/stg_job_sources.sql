select
    id                               as job_source_id,
    job_id,
    source_key,
    split_part(source_key, ':', 1)   as source_kind,
    seen_at,
    coalesce(baseline, false)        as is_baseline
from {{ source('jobradar', 'job_sources') }}
