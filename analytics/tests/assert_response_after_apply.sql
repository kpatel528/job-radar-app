-- A response can't arrive before the application was sent.
select application_id from {{ ref('stg_applications') }}
where first_response_at < applied_at
