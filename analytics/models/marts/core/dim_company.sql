{{ config(contract={'enforced': true}) }}
select
    company_id      as company_key,
    company_name,
    industry,
    is_watchlist
from {{ ref('stg_companies') }}
