# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.200** (earlier versions of this list were written against 0.10.194 and 0.10.196 and overlapped with the Wave C work). Each line below was either run or read in the 0.10.200 package; "run" means executed, "read" means checked in `component.py` or `schema.json`. Items the 0.10.195 to 0.10.197 releases closed are listed once at the end and are not asks.

## Open

| # | Where | What happens | Ask |
|---|---|---|---|
| 1 | `soda_check` (`SodaCheckComponent`) | **run** against soda-core 3.5.6 (the only line with `soda scan`; soda-core 4 has `soda contract ...` and no `scan`) on a DuckDB file with three SodaCL checks (one pass, two fail): every check is reported `no result returned by Soda scan`, including the passing one. The component reads outcomes with `scan.get_checks_pass()`, which soda-core 3.5.6 does not have (`get_checks_fail` and `get_checks_warn` exist) | read results from `scan.get_scan_results()["checks"]` (a list of dicts with `name`, `outcome` of `pass` / `warn` / `fail`, `table`, `dataSource`, `definition`, `identity`) |
| 2 | `soda_check` | **run**: when the pre-parse falls back to the one aggregate check, it calls `scan.has_errors()`, which does not exist in soda-core 3.5.6 (`'Scan' object has no attribute 'has_errors'`) | use `get_scan_results()["hasErrors"]`, `has_error_logs()` or `has_check_fails()` |
| 3 | `soda_check.checks_yaml_paths` | **run**: `soda scan -d wh -c configuration.yml checks_dir` scans every file in the directory (what `BashOperator` commands usually pass); a directory in `checks_yaml_paths` is not expanded, so the pre-parse enumerates nothing and the component falls back to the aggregate check | expand a directory to its `*.yml` and `*.yaml` files, as `soda scan` does |
| 4 | `soda_check` | **run**: no field for scan variables. `soda scan ... -v MIN_ROWS=1` resolves `${MIN_ROWS}` in the checks; without it the check errors (`could not convert string to float: ''`). `Scan.add_variables({"MIN_ROWS": "1"})` works (run) | a `variables: dict[str, str]` field passed to `scan.add_variables` |
| 5 | `soda_check.soda_configuration_path` | **run**: relative paths inside the configuration (a DuckDB `path: wh.duckdb`) resolve against the process working directory, and the component has no working directory field; a DAG's `cd /soda && soda scan -c configuration.yml ...` relies on the working directory, and from another directory the scan fails (`Table with name orders does not exist`) | a `working_directory` field the scan runs in (the configuration and checks paths resolved against it) |
| 6 | `soda_check` | **run**: the command's exit code fails the Airflow task when a check fails (2 for a failed check, 3 for an error; run). The component's asset checks are not blocking, so a run in which every check failed ended `success` | a `blocking: bool` field (`AssetCheckSpec(blocking=True)`) so a failed check fails the step as the command did |

Evidence on the official package, not a registry component: `dagster-soda` 0.29.31 (`SodaScanComponent`; it pins `soda-core<4`) has the same result-reading problem with soda-core 3.5.6 (it calls `getattr(results, "checks")` on a dict, so every check reports `No matching Soda result for check ...`, run), raises `IsADirectoryError` at load for a directory in `checks_paths` (run), and has no variables or working directory field. `soda scan` stays a shell command in the converter (a note says so) until one of the two reads soda-core 3's results.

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

`dagster-airlift` supports Airflow 2.x only (its REST client uses `/api/v1`); it does not support Airflow 3 and that is outside this project, so the skill routes Airflow 3 sources to the converter (see `airlift.md`).

Human-in-the-loop operators (pause, wait for a person's choice, continue) are not something Dagster can do today; the converter stubs them with a caveat. Per-step dbt retries and running dbt in a container image are better handled by `dbt retry`, Dagster's run retries and the code location's own environment.
