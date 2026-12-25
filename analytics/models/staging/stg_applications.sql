select
    id                                  as application_id,
    job_id,
    stage,
    lower(coalesce(outcome, ''))        as outcome,
    applied_at,
    first_response_at,
    created_at,
    coalesce(archived, false)           as is_archived,
    coalesce(tailored_resume, false)    as used_tailored_resume
from {{ source('jobradar', 'applications') }}
