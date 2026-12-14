# jaffle_shop (test fixture)

A copy of [dbt-labs/jaffle_shop](https://github.com/dbt-labs/jaffle_shop) (Apache-2.0, `LICENSE`), the public dbt
example project, used to run converted projects on DuckDB. Changes from upstream, all for the migration tests:

- `models/sources.yml`: a `jaffle_raw.raw_orders` source with `loaded_at_field` and freshness thresholds.
- `macros/grant_select.sql`: a no-op macro that a fixture job calls with `dbt run-operation`.
- `dbt_project.yml`: tags `weekly` on `customers` and `finance` on `orders`.
- `etc/` (diagrams) and the upstream README are not copied.
