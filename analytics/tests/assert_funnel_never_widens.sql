-- A funnel can only narrow: applied >= responded >= screened >= interviewed >= offers.
select * from {{ ref('rpt_application_funnel') }}
where not (applied >= responded and responded >= screened and screened >= interviewed and interviewed >= offers)
