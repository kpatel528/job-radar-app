-- Grain: one row per job posting.
with first_source as (
    -- the earliest listing credits the source; baseline = it was already listed when the source was first added
    select job_id, source_key, is_baseline,
           row_number() over (partition by job_id order by seen_at, job_source_id) as rn,
           count(*) over (partition by job_id) as n_sources
    from {{ ref('stg_job_sources') }}
),

apps as (
    select job_id, application_id, applied_at from {{ ref('stg_applications') }}
)

select
    j.job_id,
    j.company_id                                        as company_key,
    md5(fs.source_key)                                  as first_source_sk,
    coalesce(fs.n_sources, 0)                           as n_sources,
    coalesce(fs.is_baseline, false)                     as found_in_baseline,
    cast(strftime(j.first_seen_at, '%Y%m%d') as integer) as first_seen_date_key,
    cast(strftime(j.posted_at, '%Y%m%d') as integer)    as posted_date_key,
    j.title,
    j.role_family,
    j.employment_type,
    j.primary_location,
    j.is_remote,
    j.status,
    j.eligibility,
    j.is_eligible,
    j.priority,
    j.relevance,
    j.discovery_lag_days,
    j.n_skills_required,
    j.has_description,
    j.is_dismissed,
    a.application_id is not null                        as is_applied,
    date_diff('hour', j.first_seen_at, a.applied_at) / 24.0 as days_seen_to_applied
from {{ ref('stg_jobs') }} j
left join first_source fs on fs.job_id = j.job_id and fs.rn = 1
left join apps a on a.job_id = j.job_id
