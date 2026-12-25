select
    id              as event_id,
    application_id,
    "at"              as event_at,
    lower(kind)     as event_kind
from {{ source('jobradar', 'application_events') }}
