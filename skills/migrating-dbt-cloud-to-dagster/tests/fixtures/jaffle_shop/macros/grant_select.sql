{# Added for the migration tests: stands in for a grants macro a dbt Cloud job calls with run-operation. #}
{% macro grant_select(role) %}
  {% do log("grant select to " ~ role ~ " (no-op in the test project)", info=True) %}
{% endmacro %}
