select
    id          as entry_id,
    "at"          as spent_at,
    category,
    amount      as amount_usd
from {{ source('jobradar', 'budget_ledger') }}
