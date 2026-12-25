select
    id                          as call_id,
    "at"                          as called_at,
    provider,
    model,
    task,
    coalesce(tokens_in, 0)      as tokens_in,
    coalesce(tokens_out, 0)     as tokens_out,
    coalesce(cost, 0)           as cost_usd,
    lower(status)               as status,
    lower(status) <> 'ok'       as is_error
from {{ source('jobradar', 'llm_calls') }}
