-- Grain: one row per (job, skill) - resolves the many-to-many between postings and the skills they ask for.
select distinct
    job_id,
    lower(trim(skill))  as skill
from {{ ref('stg_jobs') }}, unnest(skills_required) as t(skill)
where trim(skill) <> ''
