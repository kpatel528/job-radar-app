-- AI spend per month, model and task, with unit costs - for picking the cheapest model that is good enough.
select
    month_start,
    provider,
    model,
    task,
    count(*)                                        as calls,
    sum(tokens_in)                                  as tokens_in,
    sum(tokens_out)                                 as tokens_out,
    round(sum(cost_usd), 4)                         as cost_usd,
    round(sum(cost_usd) / count(*), 5)              as cost_per_call,
    round(sum(cost_usd) / nullif(sum(tokens_total), 0) * 1e6, 3) as cost_per_million_tokens,
    avg(case when is_error then 1 else 0 end)       as error_rate
from {{ ref('fct_llm_calls') }}
group by all
order by month_start desc, cost_usd desc
