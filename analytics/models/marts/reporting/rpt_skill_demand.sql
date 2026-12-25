-- Skill demand in eligible postings, by role family: what share of postings ask for each skill.
with eligible as (
    select job_id, role_family from {{ ref('fct_job_postings') }} where is_eligible
),

family_size as (
    select role_family, count(*) as postings from eligible group by 1
)

select
    e.role_family,
    b.skill,
    count(distinct e.job_id)                                    as postings_asking,
    fs.postings                                                 as postings_in_family,
    round(count(distinct e.job_id) / fs.postings, 4)            as share_of_postings,
    rank() over (partition by e.role_family order by count(distinct e.job_id) desc) as rank_in_family
from eligible e
join {{ ref('bridge_job_skill') }} b using (job_id)
join family_size fs using (role_family)
group by e.role_family, b.skill, fs.postings
order by e.role_family, rank_in_family
