# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.196** (released 2026-11-30; the previous version of this list was written against 0.10.194 and overlapped heavily with the Wave C1–C4 work). Each line below was either run or read in the 0.10.196 package; "run" means executed, "read" means checked in `component.py` or `schema.json`. Items the 0.10.195 and 0.10.196 releases closed are listed once at the end and are not asks.

## Open

| # | Where | What happens in 0.10.196 | Ask |
|---|---|---|---|
| 1 | **Every component with `retry_policy_backoff`: 663 of 723 `component.py` files** (`shell_command_asset`, `abinitio_run_asset`, `arm_template_asset`, ...) | **A fixed retry delay cannot be set, and it is Airflow's default** (`retries=3, retry_delay=5min` waits a fixed 5 minutes). The field is documented as `'linear'` or `'exponential'` with default `exponential`; the code does `Backoff[self.retry_policy_backoff.upper()]` and `dagster.Backoff` has only `LINEAR` and `EXPONENTIAL`. **Run:** `retry_policy_backoff="fixed"` raises `KeyError 'FIXED'`; `linear` builds. The exponential default also changes the wait the original had. A rewrite worker patched its local copy of `shell_command_asset` to get past it | accept `fixed` (or `null`) and build `RetryPolicy(max_retries, delay)` with no backoff; make `fixed` the default. One shared helper would fix all 663 |
| 2 | `emr_resource.submit_step_and_wait` | adds one step per call, `Steps=[{...}]` with a single name; no `execution_role_arn` (read) | accept a list of steps in one `add_job_flow_steps` request and `execution_role_arn`, as `EmrAddStepsOperator` does |
| 3 | `bigquery_ddl_resource` | credentials come from an inline dict, a path or an environment variable (the variable form is new); no Application Default Credentials (read) | fall back to ADC when none is given |
| 4 | `sql_url_resource.execute` | `autocommit` and `max_rows` exist now; there is no `return_last` for a multi-statement string (read) | only if multi-statement text should go in one call; the converter splits today |
| 5 | `smtp_resource.send_email` | `html_body` (HTML-only now works) and custom headers are there; there is no `mime_subtype` for the main body (read) | low priority |
| 6 | `pubsub_resource` | every method is idempotent, so Airflow's `fail_if_exists` and `fail_if_not_exists` have no counterpart; no message ordering option on the publisher (read) | optional flags |
| 7 | `enhanced_data_quality_checks` | `distinct_check` exists; a column check with `equal_to` / `geq_to` / `leq_to` plus `tolerance` has no direct field (only `cross_table_tolerance` and the uniqueness tolerances were found). **Not re-run** | confirm, then add a tolerance to the column checks so the converter can write the component YAML for `SQLColumnCheckOperator` |
| 8 | GCS-to-GCS copy | `gcs_object_resource` has upload, download, list, delete and exists, but no copy or sync; no `gcs_copy_asset` (read) | a `copy` method (and `sync_buckets`) for `GCSToGCSOperator` and `GCSSynchronizeBucketsOperator` |
| 9 | Discord webhook, `BeamRunPythonPipelineOperator` | no component found (searched the package for `discord` and `beam`) | a Discord resource; a Beam runner |
| 10 | `BigQueryInsertJobOperator` | `bigquery_query_asset` returns a DataFrame and takes no job configuration | a component or resource method that takes the BigQuery job configuration |
| 11 | dbt: `enriched_dbt_project` and `post_processing` | `attributes.deps` replaces an asset's dependencies instead of adding to them (checked on 0.10.194: a root dbt model lost its dbt parent when an upstream task was added); no `extra_deps` / append mode found in 0.10.196 (read). **Not re-run** | an append mode for `deps` (upstream Dagster and `enriched_dbt_project`) |
| 12 | dbt: Cosmos `profile_mapping` | no profile-mapping table or component found (read) | a connection type to dbt profile fields table, read from the environment |
| 13 | `dagster-airlift` 0.29.31 | the REST client is hard-coded to `/api/v1`; Airflow 3 serves `/api/v2`, so peer and observe cannot read an Airflow 3 instance | upstream `dagster-airlift` |
| 14 | `dagster-component add <id>` | asks `Continue? [Y/n]` and has no `--yes`, so a non-interactive worker gets `Aborted!` (carried from 0.10.194; not re-run) | a `--yes` flag |

## Not run against the real system (treat as unproven)

`k8s_job_asset` (new fields), `databricks_jobs_resource`, the Slack token path and `ssh_resource` were run only mocked. `airbyte_sync_trigger_job` supports the self-hosted `/api/v1/` basic-auth API only.

## Closed by 0.10.195 and 0.10.196 (re-verified; not asks)

- `shell_command_asset` `cron_schedule` with a slash asset name: **run**, builds `sh__a_schedule`.
- `dbt_cloud_resource`: `disable_schedule_on_trigger` is now a field.
- `conditional_asset`: two branch instances under one parent derive `decision_<leaves>`; `decision_asset_key` is in `schema.json` and the README.
- `enhanced_data_quality_checks`: `_is_polars` no longer matches pandas 3.1 (reads `hasattr(df, 'select')` only as a last fallback).
- `fivetran_sync_trigger_job`: calls `POST /v1/connections/{id}/sync` with `force` in the body. **Not run against the live API**; the converter can map `FivetranOperator` to it.
- `sql_asset`: `sqlparse` is in `requirements.txt`; `ssh_asset` lists `environment`; `job_name` is no longer required in the trigger-job schemas; `smtp_resource/tests` has an `__init__.py`.
- `slack_resource.post_message`: `channel` on the webhook path now raises instead of being ignored (modern webhooks have no channel override), so the converter must omit it and say so.
- `smtp_resource`: HTML-only message and custom headers. `sql_url_resource`: `exec_driver_sql` and `autocommit`. `dataproc_resource.ensure_cluster`: `cluster_config_overrides` takes the real `ClusterConfig` shape. `ssh_resource`: RSA, Ed25519 and ECDSA keys, `working_dir` quoted, host and username literal or environment variable. `lambda_resource.invoke`: dict, list, string or bytes payload. `spark_submit_resource`: `keytab`, `principal`, `proxy_user`. `databricks_jobs_resource`: `poll_interval_seconds`. `http_resource`: `timeout_seconds` falls back only when `None`. GCS object operations: `gcs_object_resource`.

## Not asked for

Human-in-the-loop operators (pause, wait for a person's choice, continue) are not something Dagster can do today; the converter stubs them with a caveat. Per-step dbt retries and running dbt in a container image are better handled by `dbt retry`, Dagster's run retries and the code location's own environment.
