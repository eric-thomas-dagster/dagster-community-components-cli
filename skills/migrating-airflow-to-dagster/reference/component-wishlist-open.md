# Open gaps for the components (handoff, gaps only)

Only what is still unresolved, checked against `dagster-community-components` 0.10.194 and `dagster` 1.13.x. Everything the earlier lists asked for that now exists is left out; the evidence and the closed items are in `component-wishlist.md` and `registry-resources-0.10.194.md`. Each line says what happens today and the smallest change that closes it. "Run" means executed against a local fake or server; "read" means checked in the code and schema only.

## A. Defects (something in the registry is wrong today)

| # | Component | What happens | Ask |
|---|---|---|---|
| A1 | `shell_command_asset` | **A fixed retry delay cannot be set, and Airflow's default is a fixed delay.** `retry_policy_backoff` is documented as `'linear'` or `'exponential'`, default `exponential`; the code does `Backoff[value.upper()]`, and `dagster.Backoff` has only `LINEAR` and `EXPONENTIAL`, so `fixed` raises `KeyError` (read, then confirmed in the installed 0.10.194 and `dagster.Backoff`). The exponential default also changes the wait the original had. A rewrite worker patched its local copy to get past it | accept `fixed` or `null` and build `RetryPolicy(max_retries, delay)` with no backoff; make that the default |
| A2 | `shell_command_asset` | `cron_schedule` with a slash-delimited `asset_name` and no `schedule_job_name` raises `"sh/a_schedule" is not a valid name` (run) | derive the schedule and job name from the last path segment |
| A3 | `dbt_cloud_resource` | builds `DbtCloudResource` with the default `disable_schedule_on_trigger=True` and no field to change it, so triggering a job that has a cron schedule switches that schedule off; the Airflow operator never does (read, by building the resource) | a field, default `false` |
| A4 | `conditional_asset` | two branch-mode instances whose branches sit under the same parent path both derive `<parent>/decision` and fail with `Duplicate asset key` (run) | derive the key from the instance's own key, and list `decision_asset_key` in `schema.json` and the README (it is not there) |
| A5 | `enhanced_data_quality_checks` | detects polars with `hasattr(df, 'select')`; pandas 3.1 has `DataFrame.select`, so 40 of 144 shipped tests fail and pandas frames are routed down the polars path (run on pandas 3.1; passes on 2.3.3) | detect by type (`isinstance`) instead |
| A6 | `fivetran_sync_trigger_job` | calls `POST /v1/connectors/{id}/force`; Fivetran's current docs describe `POST /v1/connections/{id}/sync`, and `force: true` stops a running sync (not "sync even if unchanged"). **Not confirmed against the live API** | check the live API and use the documented endpoint; until then the converter will not map `FivetranOperator` to it |
| A7 | schemas and tests | stale `schema.json` / README: `ssh_asset` `environment` is not listed; `job_name` is still required in the three `*_trigger_job` schemas though the asset form works without it; `sql_asset` `split_statements` needs `sqlparse`, which `requirements.txt` does not list. `smtp_resource/tests` has no `__init__.py` (collection fails on its relative import), and `conditional_asset/tests` needs the package root on the path | regenerate the schemas, add the requirement and the `__init__.py` |

## B. Missing fields or methods the converter needs (it works around each today in plain Python)

| # | Component | Missing | Why it matters |
|---|---|---|---|
| B1 | `slack_resource.post_message` | `channel` is ignored on the webhook path | `SlackWebhookOperator(channel=...)` loses its channel override (run) |
| B2 | `smtp_resource` | `html_body` only (the message is multipart with required text), `custom_headers`, `mime_subtype` | an HTML-only Airflow mail goes out with an empty text part |
| B3 | `sql_url_resource.execute` | goes through SQLAlchemy `text()`, so a `:name` inside a string literal (`select ':ab'`) is read as a bind parameter and raises; one statement per call; no `return_last` or `autocommit` choice | those tasks stay on generated code. An `exec_driver_sql` option would let such SQL through (run) |
| B4 | `dataproc_resource.ensure_cluster` | takes a flat set of arguments, not the Dataproc `ClusterConfig` dict that Airflow's `cluster_config` is | autoscaling, initialization actions, lifecycle, secondary workers and encryption stay in the DAG Python. Accepting the dict (`dataproc_v1.ClusterConfig(**cluster_config)`, as `create_batch_and_wait` does for `Batch`) closes it |
| B5 | `emr_resource.submit_step_and_wait` | adds one step per call (`EmrAddStepsOperator` adds a list in one request); no `execution_role_arn` | the converter calls it per step |
| B6 | `ssh_resource` | the private key file loads as RSA only (Ed25519 and ECDSA work as key content); host and username are environment variable names only; `working_dir` is not quoted; only mocked paramiko was run | keys and hosts from connections cannot be used directly |
| B7 | `lambda_resource.invoke` | `payload` is a dict only | a list or string payload stays on the boto3 shim |
| B8 | `spark_submit_resource` | `keytab`, `principal`, `proxy_user` (use `extra_args`); the master is not read from the Airflow connection | the converter reads `<CONN>_MASTER` itself |
| B9 | `databricks_jobs_resource` | no poll interval (only `poll_timeout_seconds`); not run against a workspace | |
| B10 | `http_resource` | the unset-variable check runs when definitions load, so a variable set only in a run worker reads as unset; `timeout_seconds=0` falls back to the default | |
| B11 | `pubsub_resource` | every method is idempotent, so `fail_if_exists` and `fail_if_not_exists` keep the DAG Python; the publisher is built without message ordering enabled | |
| B12 | `bigquery_ddl_resource` | takes the service-account JSON as an inline dict or a path, not an environment variable, and no other Application Default Credentials | |
| B13 | `gcs_resource` | only registers a `GCSResource`: there is no GCS object resource (upload, download, list, delete, exists), so those operators stay on `dagster-gcp` | `GCSToGCSOperator` and `GCSSynchronizeBucketsOperator` have no component either (`gcs_copy_asset`) |
| B14 | `enhanced_data_quality_checks` | an Airflow `equal_to` / `geq_to` / `leq_to` with `tolerance` has no counterpart (the converter would fold it into min and max); a tolerance exists only on `uniqueness_check` (`max_duplicates`, `max_duplicate_pct`) | needed before the converter can write the component YAML for `SQLColumnCheckOperator` |
| B15 | `sql_asset` | `fetch_last_statement_rows` puts the rows (first 1000) into the asset's metadata, not into a value a downstream step can read | `SQLExecuteQueryOperator` results used as XCom |

## C. Dbt, Cosmos and Airlift

| # | Gap | Where it belongs |
|---|---|---|
| C1 | `post_processing` `attributes.deps` **replaces** an asset's dependencies instead of adding to them (checked: a root dbt model lost its dbt parent when an upstream task was added). A Cosmos group that follows an Airflow task needs the upstream asset as an extra dependency; the converter re-lists each root's dbt parents, which assumes the default dbt asset keys | `DbtProjectComponent` (upstream Dagster) and `enriched_dbt_project`: an append mode for `deps`, or `extra_deps` per selection |
| C2 | no asset-with-`deps` form of "run one dbt command" (`run`, `seed`, `snapshot`, `test` with `select`, `exclude`, `vars`, `full_refresh`) that streams logs and fails the step on a non-zero exit. `dbt_run_job` is a job | a registry component |
| C3 | Cosmos `profile_mapping` classes as profile generators (connection type to dbt profile fields, read from the environment) | a small library or component; it removes the "check the field names" caveat |
| C4 | `dagster-airlift` 0.29.31's REST client is hard-coded to `/api/v1`; Airflow 3 serves `/api/v2`, so peer and observe cannot read an Airflow 3 instance | upstream `dagster-airlift` |

## D. Operators with no component at all

| Airflow operator | Today | Ask |
|---|---|---|
| `GCSToGCSOperator`, `GCSSynchronizeBucketsOperator` | stub | `gcs_copy_asset` (or a GCS object resource, B13) |
| Discord webhook | stub | a resource or asset |
| `BeamRunPythonPipelineOperator` | stub | a Beam runner component; `google_dataflow` (tier `code`) not tried against `DataflowTemplatedJobStartOperator` |
| `BigQueryInsertJobOperator` | `dagster-gcp` `BigQueryResource` with the job configuration | a component that takes the job configuration; `bigquery_query_asset` returns a DataFrame |
| `GlueJobOperator`, `SageMakerTrainingOperator`, `RedshiftSQLOperator`, `AzureDataFactoryRunPipelineOperator`, `DataflowTemplatedJobStartOperator` | not converted yet | `aws_glue`, `aws_sagemaker`, `aws_redshift`, `azure_data_factory`, `google_dataflow` exist (tier `code`); none has been tried against these operators' arguments |
| Compute Engine, GKE, EKS, RDS, Cloud SQL lifecycle operators | stub | out of scope; convert by hand with the cloud SDK or Terraform |

## E. Not run yet (claims to treat as unproven)

`k8s_job_asset` (0.10.194's new fields) was read and mocked, not run on a cluster. `databricks_jobs_resource`, the Slack token path and `ssh_resource` were run only mocked. `airbyte_sync_trigger_job` uses the self-hosted `/api/v1/` basic-auth API only.

## F. Small and low priority

- `dagster-component add <id>` asks `Continue? [Y/n]` and has no `--yes` (`--auto-install` covers only the pip requirements), so a non-interactive worker gets `Aborted!`.
- Timeouts abandon the thread at the deadline and the work continues; say so in each README that offers one.
- `automation_condition` presets on `shell_command_asset` and `snowflake_stored_procedure_call_asset`.

## Not asked for

Human-in-the-loop operators (pause, wait for a person's choice, continue) are not something Dagster can do today; the converter stubs them with a caveat. Per-step dbt retries and running dbt in a container image are better handled by `dbt retry`, Dagster's run retries and the code location's own environment.
