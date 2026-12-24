# Provider operators and DAG factories

## Contents

- [Provider operators: use the registry first](#provider-operators-use-the-registry-first)
- [Hooks used inside `@task` code](#hooks-used-inside-task-code)
- [Custom operators](#custom-operators)
- [DAG factories](#dag-factories)

## Provider operators: use the registry first

Eric's component library has a component or resource for most provider operators. The pairings below were run against real (or faithfully faked) services by the full edition's converter (verified at `dagster-community-components` 0.10.232). Always read the component's schema before writing YAML (`dagster-component info <id>`, `schema <id> --format json`): fields change between releases.

Two shapes:

- **asset component**: a `defs.yaml` that produces the asset (the operator's work is the asset).
- **resource + plain Python**: a `defs.yaml` for the resource, and a small `@dg.asset` that calls the resource's method. The method named is the one that does the operator's work.

| Airflow operator | Registry id | Shape, method |
|---|---|---|
| `BashOperator`, `@task.bash` | `shell_command_asset` | asset component |
| `BashOperator` running `dbt run/build/test/seed/snapshot/ls` | `dbt_command_resource` | resource; or `dagster_dbt.DbtProjectComponent` for a whole project |
| `BashOperator` running `soda scan` | `soda_check` | asset check component |
| `DockerOperator`, `@task.docker` | `docker_container_asset` | asset component |
| `KubernetesPodOperator` | `k8s_job_asset` | asset component |
| `SQLExecuteQueryOperator`, `PostgresOperator`, `MySqlOperator`, other database SQL operators (not Snowflake) | `sql_url_resource` | resource: `execute`, one statement per call, URL from `<CONN>_URL` |
| `SnowflakeOperator`, `SQLExecuteQueryOperator` on Snowflake | `sql_asset` with `resource_key` pointing at a `snowflake_resource` | asset component (`sql`, `parameters` in `%(name)s` style; `warehouse` / `database` / `schema` / `role` become `pre_sql` `USE ...` statements; `num_statements: 0` for multi-statement `sql`) |
| `CopyFromExternalStageToSnowflakeOperator` | `snowflake_copy_into_asset` | asset component |
| `HttpOperator`, `SimpleHttpOperator` | `http_resource` | resource: `request` (GET `data` becomes `params`) |
| `HttpSensor` | `http_resource` | resource inside a sensor or poll loop |
| `EmailOperator` | `smtp_resource` | resource: `send_email` |
| `SlackWebhookOperator`, `SlackAPIPostOperator` | `slack_resource` | resource: `post_message` (webhook URL or bot token) |
| `SSHOperator` | `ssh_resource` | resource: `run_command` (non-zero exit fails the step) |
| `LambdaInvokeFunctionOperator` | `lambda_resource` | resource: `invoke` |
| `AthenaOperator` | `athena_resource` | resource: `run_query_and_wait` |
| `RedshiftDataOperator` | `redshift_data_api_resource` | resource: `execute_and_wait` |
| `S3ToRedshiftOperator` | `object_store_copy_asset` | asset component: `dest_table`, `table_schema`, `table_load_method: redshift_copy`, `redshift_iam_role`, `redshift_copy_options` (`copy_options`); `method` APPEND / REPLACE / UPSERT is `table_if_exists` append / replace / upsert (+ `table_upsert_keys`). Partial: check `column_list` |
| `S3ListOperator` | `file_lister` | asset component (`path`, `prefix`, `include_folders`) |
| `LocalFilesystemToS3Operator`, `S3CopyObjectOperator` | `object_store_copy_asset` | asset component (`source_url`, `dest_url`, `overwrite`; ACL and server-side encryption via `dest_write_options`) |
| `S3DeleteObjectsOperator` | `fsspec_delete_asset` | asset component (`paths`, or `paths_asset_key` for keys an upstream asset produced) |
| `S3CreateBucketOperator`, `S3DeleteBucketOperator` | `aws_s3_resource` | resource: `create_bucket` / `ensure_bucket`, `delete_bucket` |
| `EmrCreateJobFlowOperator`, `EmrAddStepsOperator`, `EmrTerminateJobFlowOperator` | `emr_resource` | resource: `create_cluster_and_wait`, `submit_step_and_wait`, `terminate_cluster` (terminate in `finally`) |
| `SparkSubmitOperator` | `spark_submit_resource` | resource (all flags; keytab and principal as `extra_args`) |
| `DatabricksRunNowOperator`, `DatabricksSubmitRunOperator` | `databricks_resource` | resource: `run_now_and_wait`, `submit_run_and_wait` |
| `DatabricksSqlOperator` | `databricks_sql_resource` | resource: `execute` |
| `BigQueryCreateEmptyDatasetOperator`, `...DeleteDatasetOperator`, `...CreateEmptyTableOperator`, `...DeleteTableOperator`, `BigQueryValueCheckOperator` | `bigquery_ddl_resource` | resource |
| `BigQueryInsertJobOperator` | `bigquery_resource` | resource, the job config run in an asset |
| `GCSCreateBucketOperator`, `GCSDeleteBucketOperator` | `gcs_object_resource` | resource: `create_bucket` / `ensure_bucket`, `delete_bucket` |
| `GCSToGCSOperator`, `GCSSynchronizeBucketsOperator` | `object_store_copy_asset` | asset component (`gs://` `source_url` / `dest_url`, `wildcard`; synchronize: `mode: sync`, `delete_extra`, `recursive`) |
| `DataprocCreateClusterOperator`, `...SubmitJobOperator`, `...DeleteClusterOperator`, `...CreateBatchOperator` | `dataproc_resource` | resource: `ensure_cluster`, `submit_job_and_wait`, `delete_cluster`, `create_batch_and_wait` |
| `PubSubCreateTopicOperator`, `...PublishMessageOperator`, subscription operators | `pubsub_resource` | resource: `ensure_topic`, `publish`, `ensure_subscription` |
| `TeradataOperator`, `BteqOperator` | `sql_url_resource` (plain SQL) or `teradata_resource` (BTEQ control flow) | resource |
| `SQLColumnCheckOperator`, `SQLTableCheckOperator` | `enhanced_data_quality_checks` | asset check component (partial) |
| `GreatExpectationsOperator` | `great_expectations_check` | asset check component (partial) |
| `CensusOperator` | `census_sync_asset` | asset component |
| `deltalake.write_deltalake` in a `@task` | `dataframe_to_delta_table` | asset component (`mode: error / ignore / append / overwrite / merge`, creates the table when missing) |
| Delta delete, vacuum, optimize in a `@task` | `delta_table_maintenance` | maintenance component; an action, recorded as an observation on the table's asset |
| `DayOfWeekSensor` | `cron_schedule` | a schedule on those weekdays |
| `DbtCloudRunJobOperator`, `FivetranOperator`, `AirbyteTriggerSyncOperator` | official `dagster-dbt` (Cloud), `dagster-fivetran`, `dagster-airbyte` | integration |

Rules that hold for all of them:

- **Credentials.** The Airflow `conn_id` becomes a resource whose fields come from environment variables named after it (`<CONN>_URL`, `<CONN>_HOST`, ...). AWS resources use boto3's default credential chain and GCP resources Application Default Credentials unless you set the key fields; say which in the report. Never copy a value from an Airflow connection.
- **Arguments.** Map every argument the operator sets. An argument the component has no field for is either handled in the asset's code or declared `not preserved` in the decision record. "partial" above means some arguments have no field.
- **Not listed?** Search (`dagster-component search "<vendor> <action>" --json`). For a provider with no component, use the official `dagster-<vendor>` resource or the vendor SDK in an asset, and name the gap in the report.

## Hooks used inside `@task` code

A `@task` that builds a hook (`SnowflakeHook(conn_id).get_conn()`, `S3Hook().load_file(...)`) keeps its body, with the hook replaced by the matching resource: `snowflake_resource`, `postgres_resource`, `mysql_resource`, `gcs_resource`, `bigquery_resource`, `databricks_resource`, `sftp_resource`, `duckdb_resource`, `slack_resource`, `dbt_cloud_resource`, `openai_resource`, `kafka_resource`. These give the client; the method calls stay in your code. What `context.resources` hands you can be the derived client, not the resource object (for example a live connection): test with a fake that returns the same kind of object.

## Custom operators

A `BaseOperator` subclass in `plugins/` or `dags/`:

- Its `execute(self, context)` body becomes a plain function; `self.<arg>` become parameters (or a `dg.Config`); `template_fields` are rendered from the partition key or config, never left as Jinja.
- Hooks inside it become resources as above.
- If several DAGs use it with different arguments, make it a component (`dg scaffold component <Name>`): the operator's constructor arguments become the component's fields, and each use becomes a `defs.yaml`.
- `on_kill`, `pre_execute` and `post_execute` need a decision-record line: they have no direct counterpart (use `try/finally` in the step, or hooks).

## DAG factories

Factories produce DAGs from code or config, so a text read sees the factory, not every DAG. Treat the factory as the unit of migration: **one Dagster component class for the factory, one `defs.yaml` instance per DAG it produces.**

| Airflow pattern | Dagster answer |
|---|---|
| A function that returns a DAG (`build_x_dag(config)`), called once per config | One component; its fields are the function's parameters; one instance per call |
| A loop over a config dict (`for name, cfg in CONFIGS.items(): globals()[dag_id] = DAG(...)`) | One instance per entry; read the merged config and evaluated `dag_id` from the source |
| A reusable TaskGroup builder | The same component, or a shared function that emits the same assets |
| dag-factory YAML (`load_yaml_dags`) | Component instances when the shape repeats; plain assets otherwise |
| DAGs that differ only in one value (one DAG per country, per customer) | One asset partitioned by that value (`StaticPartitionsDefinition`), with one schedule requesting every partition |

Steps:

1. **Inventory the outputs, not just the factory.** List every DAG the factory produces with its evaluated config. If the user can run `airflow dags list` on the real instance, compare counts; a difference is a finding (a factory call that fails is often only logged).
2. **Design the component.** `dg scaffold component <Name>`; the factory's parameters (often a dataclass) become fields (`dg.Model`, `dg.Resolvable`). Model data products, not steps: list, log and wait steps fold into the asset, with what they found recorded as metadata.
3. **One instance per produced DAG.** `dg scaffold defs <Name> <instance>` and fill the `defs.yaml` from that DAG's config. Quote dates in YAML (`start_date: "2026-07-01"`).
4. **Refuse what you cannot map.** If the factory renders templates, support only what you can render (`{{ ds }}`, `{{ ds_nodash }}`) and raise at load time for anything else, rather than passing Jinja through: Dagster renders `defs.yaml` through Jinja and an Airflow macro silently becomes `''`.
5. **One producer per asset.** When several produced DAGs load the same table, keep one producer, make the others depend on it, and defer the duplicates with the evidence (identical SQL). Do not invent per-DAG keys for one physical table.
6. **Check collisions.** Asset keys and job names are global across the deployment.
7. **Test each instance.** Load the project, assert one job per produced DAG with the right cron, and run each instance with fake resources and retries off (a `RetryPolicy` delay makes a failing test look hung).

dag-factory details:

- When `tasks` is a mapping, the task id is the mapping key, not an inner `task_id`.
- Values in the `default` block (schedule, catchup, tags, `default_args`) apply to every DAG in the file; `default.tasks` is not merged by id.
- `defaults.yml` / `defaults.yaml` are never DAG definitions.
- A YAML file that fails to build is skipped with only a log line: Airflow shows no import error.

Schedule semantics depend on the Airflow version: Airflow 3 turns a cron string into a trigger timetable (a run at tick T has logical date T); Airflow 2's default covered the interval that ended at T. Write which one the rewrite follows on the schedule's equivalence row.
