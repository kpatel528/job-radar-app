-- Grain: one row per AI call. Incremental: each build only adds calls newer than what is already loaded.
{{ config(materialized='incremental', unique_key='call_id', on_schema_change='append_new_columns') }}
select
    call_id,
    called_at,
    cast(strftime(called_at, '%Y%m%d') as integer)  as date_key,
    date_trunc('month', called_at)::date            as month_start,
    provider,
    model,
    task,
    tokens_in,
    tokens_out,
    tokens_in + tokens_out                          as tokens_total,
    cost_usd,
    is_error
from {{ ref('stg_llm_calls') }}
{% if is_incremental() %}
where called_at > (select coalesce(max(called_at), timestamptz '1970-01-01') from {{ this }})
{% endif %}
