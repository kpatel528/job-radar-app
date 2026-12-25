with src as (
    select * from {{ source('jobradar', 'jobs') }}
),

typed as (
    select
        id                                                  as job_id,
        company_id,
        trim(title)                                         as title,
        coalesce(from_json(locations, '["VARCHAR"]'), [])   as locations,
        coalesce(from_json(skills_required, '["VARCHAR"]'), []) as skills_required,
        lower(coalesce(employment_type, ''))                as employment_type_raw,
        term,
        posted_at,
        first_seen_at,
        last_seen_at,
        lower(status)                                       as status,
        track,
        relevance,
        coalesce(eligibility, 'unclear')                    as eligibility,
        priority,
        coalesce(sponsorship, 'unknown')                    as sponsorship,
        coalesce(international, false)                      as is_international,
        coalesce(is_new, false)                             as is_new,
        coalesce(dismissed, false)                          as is_dismissed,
        coalesce(has_description, false)                    as has_description
    from src
)

select
    job_id,
    company_id,
    title,
    {{ role_family('title') }}                              as role_family,
    case
        when employment_type_raw like 'intern%' or regexp_matches(lower(title), 'intern|co-?op') then 'internship'
        when employment_type_raw in ('fulltime', 'full-time', 'full time') then 'fulltime'
        when employment_type_raw = '' then 'unknown'
        else employment_type_raw
    end                                                     as employment_type,
    locations,
    coalesce(locations[1], 'Unknown')                       as primary_location,
    regexp_matches(lower(array_to_string(locations, ' ')), 'remote') as is_remote,
    skills_required,
    len(skills_required)                                    as n_skills_required,
    term,
    posted_at,
    first_seen_at,
    last_seen_at,
    greatest(0, date_diff('day', coalesce(posted_at, first_seen_at), first_seen_at)) as discovery_lag_days,
    status,
    track,
    relevance,
    eligibility,
    eligibility <> 'no'                                     as is_eligible,
    priority,
    sponsorship,
    is_international,
    is_new,
    is_dismissed,
    has_description
from typed
