-- Which sources are worth keeping: reliability, volume, and how many of their jobs were eligible or applied to.
with runs as (
    select
        source_sk,
        count(*)                                    as fetches,
        avg(case when is_failure then 1 else 0 end) as failure_rate,
        sum(items_seen)                             as items_seen,
        sum(items_new)                              as items_new,
        median(duration_seconds)                    as median_fetch_seconds
    from {{ ref('fct_source_runs') }}
    group by 1
),

jobs as (
    select
        first_source_sk                             as source_sk,
        count(*)                                    as jobs_first_found,
        count(*) filter (where not found_in_baseline) as new_jobs_found,
        count(*) filter (where is_eligible)         as eligible_jobs,
        count(*) filter (where is_applied)          as applied_jobs
    from {{ ref('fct_job_postings') }}
    where first_source_sk is not null
    group by 1
)

select
    s.source_key,
    s.source_kind,
    coalesce(r.fetches, 0)                          as fetches,
    r.failure_rate,
    coalesce(r.items_seen, 0)                       as items_seen,
    coalesce(r.items_new, 0)                        as items_new,
    r.median_fetch_seconds,
    coalesce(j.jobs_first_found, 0)                 as jobs_first_found,
    coalesce(j.new_jobs_found, 0)                   as new_jobs_found,
    coalesce(j.eligible_jobs, 0)                    as eligible_jobs,
    coalesce(j.applied_jobs, 0)                     as applied_jobs,
    j.eligible_jobs / nullif(j.jobs_first_found, 0) as eligible_rate,
    j.applied_jobs / nullif(j.eligible_jobs, 0)     as apply_rate
from {{ ref('dim_source') }} s
left join runs r using (source_sk)
left join jobs j using (source_sk)
order by eligible_jobs desc nulls last
