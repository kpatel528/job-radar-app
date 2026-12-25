-- Funnel by role family: eligible postings -> applied -> response -> screen -> interview -> offer.
with postings as (
    select role_family, count(*) filter (where is_eligible) as eligible_postings
    from {{ ref('fct_job_postings') }}
    group by 1
),

apps as (
    select
        role_family,
        count(*) filter (where is_applied)                          as applied,
        count(*) filter (where is_applied and got_response)         as responded,
        count(*) filter (where is_applied and reached_screen)       as screened,
        count(*) filter (where is_applied and reached_interview)    as interviewed,
        count(*) filter (where is_applied and got_offer)            as offers,
        median(days_to_first_response)                              as median_days_to_response,
        avg(case when got_response then 1 else 0 end) filter (where used_tailored_resume)     as response_rate_tailored,
        avg(case when got_response then 1 else 0 end) filter (where not used_tailored_resume) as response_rate_untailored
    from {{ ref('fct_applications') }}
    group by 1
)

select
    p.role_family,
    p.eligible_postings,
    coalesce(a.applied, 0)                          as applied,
    coalesce(a.responded, 0)                        as responded,
    coalesce(a.screened, 0)                         as screened,
    coalesce(a.interviewed, 0)                      as interviewed,
    coalesce(a.offers, 0)                           as offers,
    a.responded / nullif(a.applied, 0)              as response_rate,
    a.interviewed / nullif(a.applied, 0)            as interview_rate,
    a.median_days_to_response,
    a.response_rate_tailored,
    a.response_rate_untailored
from postings p
left join apps a using (role_family)
order by applied desc
