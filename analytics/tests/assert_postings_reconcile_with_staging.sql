-- Nothing is lost or duplicated between staging and the fact table.
select 'count mismatch' as problem
where (select count(*) from {{ ref('stg_jobs') }}) <> (select count(*) from {{ ref('fct_job_postings') }})
