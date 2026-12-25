-- Jobs found, eligible jobs found, applications and responses per week.
with found as (
    select d.week_start, count(*) as jobs_found, count(*) filter (where f.is_eligible) as eligible_found
    from {{ ref('fct_job_postings') }} f
    join {{ ref('dim_date') }} d on d.date_key = f.first_seen_date_key
    group by 1
),

applied as (
    select d.week_start, count(*) as applications, count(*) filter (where a.got_response) as responses
    from {{ ref('fct_applications') }} a
    join {{ ref('dim_date') }} d on d.date_key = a.applied_date_key
    group by 1
)

select
    coalesce(f.week_start, a.week_start)    as week_start,
    coalesce(f.jobs_found, 0)               as jobs_found,
    coalesce(f.eligible_found, 0)           as eligible_found,
    coalesce(a.applications, 0)             as applications,
    coalesce(a.responses, 0)                as responses,
    sum(coalesce(a.applications, 0)) over (order by coalesce(f.week_start, a.week_start)) as applications_to_date
from found f
full outer join applied a on a.week_start = f.week_start
order by 1
