# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.200** (earlier versions of this list were written against 0.10.194 and 0.10.196 and overlapped with the Wave C work). Each line below was either run or read in the 0.10.200 package; "run" means executed, "read" means checked in `component.py` or `schema.json`. Items the 0.10.195 to 0.10.197 releases closed are listed once at the end and are not asks.

## Open

| # | Where | What happens | Ask |
|---|---|---|---|
| 1 | `dagster-airlift` 0.29.31 | the REST client is hard-coded to `/api/v1`; Airflow 3 serves `/api/v2`, so peer and observe cannot read an Airflow 3 instance (read) | upstream `dagster-airlift` (not a component) |
| 2 | converter side (ours, not the components') | with 0.10.200 every component accepts `fixed`, so the converter can emit `retry_policy_*` for all of them | our follow-up, not an ask |

Everything else from the 0.10.197 list is closed in 0.10.200 (read in the installed package; the dbt row is read only, not re-run): `retry_policy_backoff` now defaults to `fixed` and no `Backoff[...upper()]` call is left (0 of 661 files); `bigquery_ddl_resource` falls back to Application Default Credentials; `sql_url_resource` has `get_records`, `get_first`, `get_pandas_df`, `insert_rows` and `return_last`; `enriched_dbt_project` `asset_overrides[...].depends_on` appends to the dbt deps; `emr_resource` adds several steps in one `add_job_flow_steps` call; `dagster-component add --yes` exists in the CLI source.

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
