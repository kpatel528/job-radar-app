-- Grain: one row per application. Funnel flags come from the stage and from the event history.
with ev as (
    select
        application_id,
        bool_or(event_kind in ('oa', 'assessment'))                 as had_oa_event,
        bool_or(event_kind in ('interview', 'onsite', 'phone'))     as had_interview_event,
        bool_or(event_kind = 'offer')                               as had_offer_event
    from {{ ref('stg_application_events') }}
    group by 1
)

select
    a.application_id,
    a.job_id,
    j.company_id                                            as company_key,
    j.role_family,
    j.employment_type,
    cast(strftime(a.applied_at, '%Y%m%d') as integer)       as applied_date_key,
    a.applied_at,
    a.stage,
    a.used_tailored_resume,
    a.applied_at is not null                                as is_applied,
    a.first_response_at is not null or a.stage not in ('Saved', 'Applied')  as got_response,
    a.stage in ('OA', 'Interview', 'Offer') or coalesce(ev.had_oa_event, false)
        or coalesce(ev.had_interview_event, false)          as reached_screen,
    a.stage in ('Interview', 'Offer') or coalesce(ev.had_interview_event, false) as reached_interview,
    a.stage = 'Offer' or coalesce(ev.had_offer_event, false) as got_offer,
    a.stage = 'Rejected' or a.outcome = 'rejected'          as was_rejected,
    date_diff('hour', a.applied_at, a.first_response_at) / 24.0 as days_to_first_response
from {{ ref('stg_applications') }} a
join {{ ref('stg_jobs') }} j using (job_id)
left join ev using (application_id)
