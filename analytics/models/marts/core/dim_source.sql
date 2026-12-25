with keys as (
    select source_key from {{ ref('stg_job_sources') }}
    union
    select source_key from {{ ref('stg_source_runs') }}
)
select
    md5(source_key)                  as source_sk,
    source_key,
    split_part(source_key, ':', 1)   as source_kind,
    nullif(split_part(source_key, ':', 2), '') as source_detail
from keys
