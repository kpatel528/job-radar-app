with days as (
    select unnest(generate_series(date '2025-01-01', date '2028-12-31', interval 1 day))::date as date_day
)
select
    cast(strftime(date_day, '%Y%m%d') as integer)   as date_key,
    date_day,
    year(date_day)                                  as year,
    quarter(date_day)                               as quarter,
    month(date_day)                                 as month,
    strftime(date_day, '%b')                        as month_name,
    date_trunc('week', date_day)::date              as week_start,
    isodow(date_day)                                as iso_day_of_week,
    isodow(date_day) in (6, 7)                      as is_weekend
from days
