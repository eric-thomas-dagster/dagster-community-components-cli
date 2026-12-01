# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.197** (released 2026-11-30; earlier versions of this list were written against 0.10.194 and 0.10.196 and overlapped with the Wave C work). Each line below was either run or read in the 0.10.197 package; "run" means executed, "read" means checked in `component.py` or `schema.json`. Items the 0.10.195 to 0.10.197 releases closed are listed once at the end and are not asks.

## Open

| # | Where | What happens in 0.10.197 | Ask |
|---|---|---|---|
| 1 | **660 components with `retry_policy_backoff`** (everything except `shell_command_asset`, which is fixed) | `shell_command_asset` now takes `fixed` (the default, `RetryPolicy(max_retries, delay)` with no backoff): **run**, `fixed`, `null` and the default all build with `backoff=None`. The other **661** `component.py` files still do `Backoff[self.retry_policy_backoff.upper()]` with default `exponential`, so `fixed` raises `KeyError 'FIXED'` there and the default waits exponentially, not Airflow's fixed delay (read, counted in the installed package) | each component adds the same `fixed` handling in its own `component.py` (components do not share helpers, so this is per-component; start with the ones the converter emits `retry_policy_*` for: the SQL, HTTP, SSH, Spark, Databricks and dbt components); the converter emits `retry_policy_*` only for the components that accept `fixed` until then |
| 2 | `bigquery_ddl_resource` | credentials come from an inline dict, a path or an environment variable; no Application Default Credentials (read) | fall back to ADC when none is given |
| 3 | `sql_url_resource` (SQLite and other DB-API hooks) | no `return_last` for a multi-statement string; `execute` returns `list[dict]` only, so code written for `SqliteHook`/`PostgresHook` (`get_records`/`get_first` tuples, `get_pandas_df`, `insert_rows`, `run` with several statements) has no matching call (read; `autocommit`, `max_rows` and `execute_many` exist). `sqlite:///path` works as the URL, so a separate sqlite component is not needed | `return_last` or a multi-statement call, plus tuple-row and DataFrame return options and an `insert_rows(table, rows)` helper; until then the converter keeps a `SqliteHook` shim for hook calls inside Python tasks |
| 4 | dbt: `enriched_dbt_project` and `post_processing` | `attributes.deps` replaces an asset's dependencies instead of adding to them (checked on 0.10.194: a root dbt model lost its dbt parent when an upstream task was added); no `extra_deps` or append mode found in 0.10.197 (read). **Not re-run** | an append mode for `deps` (upstream Dagster and `enriched_dbt_project`) |
| 5 | `dagster-airlift` 0.29.31 | the REST client is hard-coded to `/api/v1`; Airflow 3 serves `/api/v2`, so peer and observe cannot read an Airflow 3 instance | upstream `dagster-airlift` |
| 6 | `dagster-component add <id>` | asks `Continue? [Y/n]` and has no `--yes` (carried from 0.10.194; the CLI is not in the component package, **not re-checked**) | a `--yes` flag |
| 7 | `emr_resource` | `execution_role_arn` is there now; whether one request can add several steps was not confirmed (`submit_step_and_wait` takes `step_name`, a helper takes `steps: List`) | confirm a list-of-steps call for `EmrAddStepsOperator` |

## Not run against the real system (treat as unproven)

`k8s_job_asset` (new fields), `databricks_jobs_resource`, the Slack token path, `ssh_resource`, `discord_resource` and `beam_pipeline_resource` were run only mocked or not run at all. `airbyte_sync_trigger_job` supports the self-hosted `/api/v1/` basic-auth API only. `fivetran_sync_trigger_job` calls the documented endpoint, not run against the live API.

## Closed by 0.10.195 to 0.10.197 (re-verified; not asks)

- `shell_command_asset`: fixed retry delay (**run**), and a slash asset name with `cron_schedule` (**run**).
- `emr_resource.execution_role_arn`; `smtp_resource` `mime_subtype`, HTML-only and custom headers; `pubsub_resource` message ordering and `fail_if_exists`; `discord_resource` and `beam_pipeline_resource` exist; `gcs_copy_asset` exists and `gcs_object_resource.copy`; `bigquery_ddl_resource.run_job_configuration` (a raw job configuration passthrough, for `BigQueryInsertJobOperator`); `dbt_command_resource` has `profile_mapping_for_connection` (a Cosmos-style connection to dbt profile table); `enhanced_data_quality_checks` has a range check with `target_value` and `tolerance_check_type` (`equal_to`, and the one-sided forms).
- `dbt_cloud_resource` `disable_schedule_on_trigger`; `conditional_asset` decision keys and `decision_asset_key` in the schema; `enhanced_data_quality_checks` no longer routes pandas 3.1 frames down the polars path; `fivetran_sync_trigger_job` endpoint; the `sql_asset` `sqlparse` requirement, `ssh_asset` `environment` and the trigger-job `job_name` schemas; `smtp_resource/tests`.
- `slack_resource.post_message`: `channel` on the webhook path now raises instead of being ignored (modern webhooks have no channel override), so the converter omits it and says so.
- Resource gaps closed earlier: `sql_url_resource` `exec_driver_sql` and `autocommit`; `dataproc_resource` real `ClusterConfig` via `cluster_config_overrides`; `ssh_resource` key types and quoting; `lambda_resource` payloads; `spark_submit_resource` `keytab`, `principal`, `proxy_user`; `databricks_jobs_resource` `poll_interval_seconds`; `http_resource` `timeout_seconds`; `gcs_object_resource` upload, download, list, delete, exists.

## Not asked for

Human-in-the-loop operators (pause, wait for a person's choice, continue) are not something Dagster can do today; the converter stubs them with a caveat. Per-step dbt retries and running dbt in a container image are better handled by `dbt retry`, Dagster's run retries and the code location's own environment.
