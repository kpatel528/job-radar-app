select
    id                         as company_id,
    trim(name)                 as company_name,
    coalesce(industry, 'Unknown') as industry,
    coalesce(watchlist, false) as is_watchlist
from {{ source('jobradar', 'companies') }}
