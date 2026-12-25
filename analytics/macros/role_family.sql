{# One place that decides a posting's role family from its title, so every model agrees. Order matters: first match wins. #}
{% macro role_family(title) -%}
case
    when regexp_matches(lower({{ title }}), 'cyber|security|incident response|\bsoc\b') then 'security'
    when regexp_matches(lower({{ title }}), 'devops|cloud|\bsre\b|site reliability|platform eng|infrastructure') then 'devops_cloud'
    when regexp_matches(lower({{ title }}), 'machine learning|\bml\b|\bai\b|\bllm\b|artificial intelligence|data scien|applied scien|research|computer vision|robotics|modeling') then 'ml_ai'
    when regexp_matches(lower({{ title }}), 'data|analyst|analytics|\bbi\b|business intelligence') then 'data'
    when regexp_matches(lower({{ title }}), 'asic|\bic\b|integrated circuit|hardware|fpga|firmware|embedded|\brf\b|radio frequency|verification') then 'hardware'
    when regexp_matches(lower({{ title }}), 'product manag|associate product|\bapm\b') then 'product'
    when regexp_matches(lower({{ title }}), 'software|developer|engineer|programmer|full.?stack|front.?end|back.?end|web dev|\bqa\b|quality assurance|\btest') then 'software'
    when regexp_matches(lower({{ title }}), '\bit\b|help ?desk|desktop support|tech(nical)? support|service desk|technician|technology|\btech\b') then 'it_support'
    else 'other'
end
{%- endmacro %}
