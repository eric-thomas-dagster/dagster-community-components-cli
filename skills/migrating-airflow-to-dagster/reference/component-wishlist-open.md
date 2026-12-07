# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.207** (the released wheel, venv `~/airflow-eval-scratch/venvs/reg207`; Python 3.12, soda-core 3.5.6 + soda-core-duckdb with `setuptools`, dbt-core 1.12.8 + dbt-duckdb, dagster-dbt 0.29.32, Dagster 1.13.32). Every verdict below was **run** (executed) unless it says **read**. A run-time field diff of every exported class between 0.10.206 and 0.10.207 shows additions only (plus one type loosening and one required-to-optional change, listed in the closed table); nothing removed or renamed. 0.10.207 ships no changelog. The earlier "unreleased main" check (`e1f50166e`) is superseded: everything it found fixed is now released and re-verified below.

## Open

| # | Where | What happens (0.10.207, run) | Ask |
|---|---|---|---|
| 1 | `sql_url_resource` (`SQLUrlResourceComponent`) `run` / `execute` / `get_records` | **STILL OPEN (run on SQLite)**: `execute("CREATE TABLE ...")`, `run("CREATE ...")`, `execute("INSERT ...")`, `get_records` of a DDL, and `execute`/`get_records`/`run` of `SELECT a FROM t WHERE 0` all return `[]`, so a caller cannot tell a statement without a result set from a SELECT that finds nothing (Airflow's `fetch_all_handler` gives None vs `[]`). A dict `params` binds `:name` only: `SELECT %(x)s` with `{"x": 1}` fails with `OperationalError ... near "%": syntax error`; a list with `?` works and `:name` works. Resource fields are unchanged (`resource_key`, `connection_url`, `connection_url_env_var`, `connection_uri_env_var`). | return `None` (or a result object with `returns_rows` and column names) for a statement without a result set, and accept the driver's own parameter style for dict `params` |
| 2 | `soda_check`, `warn:` / schema-type checks | **NEW, run on 0.10.206 and 0.10.207 (so not a regression)**: a `checks for orders:` block with `- warn: when required column missing: [nope]` reports `no result returned by Soda scan` (FAILED) for the schema check, while the plain `row_count > 0` beside it passes. Named and unnamed row/aggregate checks are fine (see closed table). | map results for schema (`when required column missing`) and `warn:`-wrapped checks, or report their real outcome |

## Closed in 0.10.207, verified by run (released wheel)

| Old # | Item | Verdict | How verified in 0.10.207 |
|---|---|---|---|
| 1 | `soda_check` named checks (`name:` attribute) | CLOSED | **run** (soda-core 3.5.6, DuckDB, `~/airflow-eval-scratch/soda_probe/probe_lib.py reg`): `customer present` and `amount below 15` report `FAILED` with `outcome: fail`, `row_count > 0` passes; directory scan of two files enumerates four per-check specs with real outcomes |
| 2 (old, variables) | `soda_check.variables` unquoted number | CLOSED | **run**: `variables: {MIN_ROWS: 1}` (bare int), `'1'`, `'1.0'` and bare float `1.5` all load and `row_count > ${MIN_ROWS}` passes. The field type changed `Dict[str, str]` to `Dict[str, Any]` (field diff) |
| 3 (old, working_directory) | `soda_check.working_directory` pre-parse | CLOSED | **run**: `working_directory: <abs soda dir>` with `soda_configuration_path: configuration.yml` (relative DuckDB path) and `checks_yaml_paths: checks_orders.yml` enumerated the three per-check specs (not the aggregate fallback) and ran: 1 pass, 2 fail |
| 2 (consolidated) | `soda_check` `asset_key_map` over two datasets | CLOSED | **run**: two files (`checks_orders.yml`, `checks_customers.yml`) and one file with both `checks for orders:` and `checks for customers:` run to success; each `AssetCheckResult` carries its own asset key (`customers` / `customers__row_count`). No `AssetCheckResult didn't specify an asset key` |
| 3 (consolidated) | `dbt_command_resource` relative `profiles_dir` | CLOSED | **run** (real dbt-core 1.12.8 + dbt-duckdb): `project_dir="dbt_shell_proj", profiles_dir="dbt_shell_proj"` from the parent directory ran `dbt run` (exit 0, `dbt_node_count: 1`). **read**: `os.path.abspath` is applied to both before the subprocess starts (commented in `component.py`) |
| 4 (old) | `dbt_command_resource` counts for `deps`, `ls`, `parse`, `docs generate`, `compile` | CLOSED | **run**: after a `run` with `dbt_node_count: 1`, each of those commands returns no `dbt_*` keys; a later `run` returns its own fresh counts and elapsed time |

Behavior that changed with the same release (not asks): `EmailSendAssetComponent.body` went from required to optional (see the RunMyJobs list); `DorisQueryAssetComponent` gained `connection_string_by_partition` and `partition_static_dimension`; `RagGroundingCheckComponent` and `VectorStoreQueryComponent` gained `review_margin` and `review_output_path`; three new classes (`EmbeddingMergeCalibrationCheckComponent`, `GroundingCalibrationCheckComponent`, `RetrievalRelevanceCalibrationCheckComponent`). `EnrichedDbtCloudWorkspaceComponent` differs in the field diff only because `reg206` has no `dagster-dbt` installed (a stub there); not a release change.

Evidence on the official package, not a registry component: `dagster-soda` 0.29.31 (`SodaScanComponent`; it pins `soda-core<4`) had the same result-reading problem with soda-core 3.5.6 (it calls `getattr(results, "checks")` on a dict, so every check reports `No matching Soda result for check ...`), raised `IsADirectoryError` at load for a directory in `checks_paths`, and has no variables or working directory field. **Not re-checked** (it is not part of that package). The registry `soda_check` now covers the cases the shell `soda scan` was kept for (except open row 2), so the converter can move to the component; that is converter work.

## Not run against the real system (treat as unproven)

Re-checked against 0.10.207: NOT CHECKABLE here (each needs a real external system), so nothing below is claimed either way.

`k8s_job_asset` (new fields), `databricks_jobs_resource`, the Slack token path, `ssh_resource`, `discord_resource` and `beam_pipeline_resource` were run only mocked or not run at all. `airbyte_sync_trigger_job` supports the self-hosted `/api/v1/` basic-auth API only. `fivetran_sync_trigger_job` calls the documented endpoint, not run against the live API.

## Closed in 0.10.206 (re-verified by running the old probe; not asks; "open row N" below refers to the 0.10.206 list, since closed in 0.10.207)

| Old # | Item | Verdict | How verified in 0.10.206 |
|---|---|---|---|
| 1 (part) | `soda_check` reads results from `scan.get_scan_results()["checks"]` | CLOSED for unnamed checks; named checks remain as open row 1 | **run**: three checks (one pass, two fail) now report `row_count > 0` as `passed` with `outcome: pass`; component source reads `get_scan_results()` (no `get_checks_pass`) |
| 2 | `soda_check` aggregate fallback called `scan.has_errors()` | CLOSED | **run**: a nonexistent checks file forces the aggregate path, which ran without `AttributeError` and reported counts; **read**: the fallback uses `get_scan_results()["hasErrors"]` and `has_check_fails()` |
| 3 | directory in `checks_yaml_paths` | CLOSED | **run**: `checks_yaml_paths: checks_dir` (two files) enumerated four per-check specs; **read**: `_expand_sodacl_paths` globs `*.yml` and `*.yaml` |
| 4 (part) | no `variables` field | CLOSED as a field, see open row 2 for numeric values | **run**: `variables` is passed to `scan.add_variables`; `"01"` resolved `${MIN_ROWS}` |
| 5 (part) | no `working_directory` field | CLOSED as a field, see open row 3 for the pre-parse | **run**: scan ran from `working_directory` with relative configuration and DuckDB paths |
| 6 | no `blocking` field | CLOSED | **run**: `blocking: true` on the three-check file gave a failed run (`run success: False`) where the 0.10.200 run ended `success`; `blocking_by_asset_key` also exists (read) |
| 7 | `dbt_command_resource` relative `project_dir` | CLOSED | **run** (real dbt-core 1.12.8 + dbt-duckdb): `project_dir="dbt_shell_proj"` from the parent directory ran `dbt run` (exit 0, `dbt_node_count: 1`); **read**: `os.path.abspath` before building the command |
| 8 | `dbt_command_resource` commands | CLOSED | **run**: `deps`, `compile`, `ls`, `parse`, `docs generate` and `run-operation` with `extra_args=["hello", "--args", "{name: x}"]` (stdout `hello x`) all exit 0; `command` is a `Literal` of run, build, test, snapshot, seed, source, deps, compile, ls, parse, run-operation, docs generate, and `--project-dir` is placed after the full subcommand path (`dbt docs generate --project-dir P`) |
| 9 | `dbt_command_resource` `cwd` and `run_results.json` | CLOSED | **run**: with `cwd="/tmp"` the run returned `dbt_node_count: 1` and `dbt_status_counts` (counts are read from the project directory) |
| 10 | `dbt_command_resource` `project_dir` / `profiles_dir` per call | CLOSED | **run**: a resource built with a nonexistent `project_dir` and `profiles_dir` ran a real project when `run(project_dir=..., profiles_dir=...)` overrode both (exit 0). The converter still writes one resource per pair; adoption is converter work |

## Closed by 0.10.195 to 0.10.197 (carried forward from the 0.10.200 re-check; not re-run in 0.10.206, except where noted above)

- `shell_command_asset`: fixed retry delay (**run**), and a slash asset name with `cron_schedule` (**run**).
- `emr_resource.execution_role_arn`; `smtp_resource` `mime_subtype`, HTML-only and custom headers; `pubsub_resource` message ordering and `fail_if_exists`; `discord_resource` and `beam_pipeline_resource` exist; `gcs_copy_asset` exists and `gcs_object_resource.copy`; `bigquery_ddl_resource.run_job_configuration` (a raw job configuration passthrough, for `BigQueryInsertJobOperator`); `dbt_command_resource` has `profile_mapping_for_connection` (a Cosmos-style connection to dbt profile table); `enhanced_data_quality_checks` has a range check with `target_value` and `tolerance_check_type` (`equal_to`, and the one-sided forms).
- `dbt_cloud_resource` `disable_schedule_on_trigger`; `conditional_asset` decision keys and `decision_asset_key` in the schema; `enhanced_data_quality_checks` no longer routes pandas 3.1 frames down the polars path; `fivetran_sync_trigger_job` endpoint; the `sql_asset` `sqlparse` requirement, `ssh_asset` `environment` and the trigger-job `job_name` schemas; `smtp_resource/tests`.
- `slack_resource.post_message`: `channel` on the webhook path now raises instead of being ignored (modern webhooks have no channel override), so the converter omits it and says so.
- Resource gaps closed earlier: `sql_url_resource` `exec_driver_sql` and `autocommit`; `dataproc_resource` real `ClusterConfig` via `cluster_config_overrides`; `ssh_resource` key types and quoting; `lambda_resource` payloads; `spark_submit_resource` `keytab`, `principal`, `proxy_user`; `databricks_jobs_resource` `poll_interval_seconds`; `http_resource` `timeout_seconds`; `gcs_object_resource` upload, download, list, delete, exists.
- Closed in 0.10.200 (read in the installed package at that time; not re-run in 0.10.206): `retry_policy_backoff` defaults to `fixed` with no `Backoff[...upper()]` call; `bigquery_ddl_resource` falls back to Application Default Credentials; `sql_url_resource` has `get_records`, `get_first`, `get_pandas_df`, `insert_rows` and `return_last`; `enriched_dbt_project` `asset_overrides[...].depends_on` appends to the dbt deps; `emr_resource` adds several steps in one `add_job_flow_steps` call; `dagster-component add --yes` exists in the CLI source.

## Not asked for

`dagster-airlift` supports Airflow 2.x only (its REST client uses `/api/v1`); it does not support Airflow 3 and that is outside this project, so the skill routes Airflow 3 sources to the converter (see `airlift.md`).

Human-in-the-loop operators (pause, wait for a person's choice, continue) are not something Dagster can do today; the converter stubs them with a caveat. Per-step dbt retries and running dbt in a container image are better handled by `dbt retry`, Dagster's run retries and the code location's own environment.
