# dbt-cloud-to-dagster

Moves a dbt Cloud account to **dbt Core orchestrated by Dagster**. It reads an Admin API export, Terraform (`dbtcloud_*`) or dbt-jobs-as-code YAML. The dbt project and its SQL stay unchanged and dbt Core runs them. Dagster takes over what dbt Cloud did around the project:

- jobs, schedules and job-completion triggers;
- environments, credentials and environment variables;
- source freshness;
- run history.

Every dbt model, seed and snapshot becomes an asset and every test an asset check, through the official `dagster_dbt.DbtProjectComponent`.

```
uv sync --extra dev
dbt-cloud-to-dagster fetch --account-id 12345 --out export/        # token in DBT_CLOUD_API_TOKEN (read-only)
dbt-cloud-to-dagster inventory export/ --dbt-project 101=../analytics-dbt
dbt-cloud-to-dagster convert export/ --dbt-project 101=../analytics-dbt --out-dir migrated/ --local-duckdb
cd migrated && uv sync && DBT_TARGET=local_duckdb dbt-cloud-to-dagster validate . --execute
```

The generated project contains:

- one `DbtCloudProjectComponent` per dbt Cloud project, a thin subclass of `DbtProjectComponent` that applies per-job flags and environment overrides (projects with exposures, metrics or semantic models fall back to `DbtCloudEnrichedProjectComponent`, the same subclass on the registry's `EnrichedDbtProjectComponent`);
- one `profiles.yml` per project, with one output per deployment environment and credentials as `env_var()` names only;
- per job, from the registry: an `asset_job` that keeps the job's dbt selection (`dbt_selection`, evaluated by dbt's selector when definitions load), or lists the nodes its steps selected when they are not one selection, a `cron_schedule` for its schedule, an `event_automation` run-status sensor for each job-completion trigger, a `dbt_command_asset` for each `run-operation` step and `freshness_check`s for source freshness. Every schedule and sensor is created STOPPED;
- `MIGRATION.md`: per job, every semantic difference from dbt Cloud. CI jobs, deferral and state selection, the Semantic Layer, Explorer, the IDE and docs hosting have no direct equivalent, and the report says so;
- `migration_manifest.json`, `.env.example`, and `ci/dbt-slim-ci.yml` when the account has CI jobs.

See `SKILL.md` for the workflow and rules, and `reference/` for the mapping, the difference codes, component coverage and provenance. This skill builds on [dbt-cloud-migration-assistant](https://github.com/eric-thomas-dagster/dbt-cloud-migration-assistant); `reference/skill-notes.md` says what was kept and what changed.

Tests: `uv run --extra dev pytest -q` (the `e2e` tests convert the fixtures, run `dg check defs` and materialize jaffle_shop on DuckDB).
