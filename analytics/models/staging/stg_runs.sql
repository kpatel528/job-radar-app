select
    id                                              as run_id,
    kind                                            as run_kind,
    started_at,
    finished_at,
    lower(status)                                   as status,
    date_diff('second', started_at, finished_at)    as duration_seconds
from {{ source('jobradar', 'runs') }}
