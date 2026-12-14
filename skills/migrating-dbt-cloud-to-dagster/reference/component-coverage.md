# Component coverage

The converter writes only official `dagster-dbt` components and `dagster-community-components` (registry) components, plus one thin documented subclass. Searched on **0.10.231** with `dagster-component search "<words>" --json` before deciding:

| Construct | Component | Package | Why this one |
|---|---|---|---|
| dbt project: models / seeds / snapshots as assets, tests as checks | `DbtProjectComponent` → `DbtCloudProjectComponent` (subclass, copied into the project as `components/dbt_cloud_project.py`) | `dagster-dbt` (official) | The official component. The subclass only overrides `get_cli_args` (appends the job's `dbt_cloud/cli_args` tag, with an allowlist) and `execute` (applies the `dbt_cloud/env` tag around the dbt call). Both are documented extension points. `cli_args` on the component itself has no run-tag scope (`resolve_cli_args` resolves only `context.partition_key` and friends), so per-job flags need the subclass. |
| dbt Cloud job (a selection) | `asset_job` (`AssetJobComponent`) | registry | Selects asset keys plus `asset_check_keys` (`<asset>:<check>`) and carries run tags. dagster-dbt turns the job's selection into `dbt build --select <those nodes>`. |
| Schedule | `cron_schedule` (`CronScheduleComponent`, `existing_job_name`) | registry | Targets the job by name, with time zone and default status. |
| Job completion trigger | `event_automation` (`EventAutomationComponent`, `run_status` → `launch_job`) | registry | A run-status sensor on a named job with several statuses: exactly the dbt Cloud condition. Considered and rejected: `asset_to_job_trigger_sensor` (fires on asset materialization, not run status) and `dbt_cloud_job_sensor` (watches dbt Cloud itself). |
| Job completion trigger, `--chaining eager` | `automation_condition_applicator` (preset `eager`, `allow_selection`) via `defs_with_automation_rules` | registry | Declarative alternative to the sensor. |
| `dbt source freshness` | `freshness_check` (`FreshnessCheckComponent`) + `sql_url_resource` | registry | `max(timestamp_column)` with a lag in minutes and a severity, as an asset check on any key (the dbt source key). Considered: dagster's `build_last_update_freshness_checks` (needs observations of the source asset, which dbt Core doesn't emit for sources). |
| `dbt run-operation` | `dbt_command_asset` (`DbtCommandAssetComponent`, `command: run-operation`, `macro`, `macro_args`) | registry | Runs one dbt command as an asset, with the project's profiles dir. |
| Merge job → rebuild changed models | `automation_condition_applicator` preset `on_deploy_if_code_changed` | registry | Shown as a snippet in MIGRATION.md (not written, because a merge job is a deploy concern). |

Also looked at and not used:

- `dbt_run_job` and `enriched_dbt_project`: these wrap their own dbt invocation. The official component is the better base.
- `dbt_cloud_trigger_job` / `dbt_cloud_job_sensor`: they keep dbt Cloud. This skill moves off dbt Cloud. For a transition period you could trigger the dbt Cloud jobs from Dagster with them, which is the RunMyJobs skill's route.
