# Provider operators and DAG factories

## Contents

- [Provider operators: use the registry first](#provider-operators-use-the-registry-first)
- [Hooks used inside `@task` code](#hooks-used-inside-task-code)
- [Databricks](#databricks)
- [Cosmos and dbt](#cosmos-and-dbt)
- [Custom operators](#custom-operators)
- [DAG factories](#dag-factories)

## Provider operators: use the registry first

Eric's component library has a component or resource for most provider operators. The pairings below were run against real (or faithfully faked) services by the full edition's converter (verified at `dagster-community-components` 0.10.232; ids re-checked against 0.10.290, deprecated ones replaced). Always read the component's schema before writing YAML (`dagster-component info <id>`, `schema <id> --format json`): fields change between releases.

Two shapes:

- **asset component**: a `defs.yaml` that produces the asset (the operator's work is the asset).
- **resource + plain Python**: a `defs.yaml` for the resource, and a small `@dg.asset` that calls the resource's method. The method named is the one that does the operator's work.

| Airflow operator | Registry id | Shape, method |
|---|---|---|
| `BashOperator`, `@task.bash` | `shell_command_asset` | asset component |
| `BashOperator` running `dbt run/build/test/seed/snapshot/ls` | `dbt_command_resource` | resource; or `dagster_dbt.DbtProjectComponent` for a whole project |
| `BashOperator` running `soda scan` | official `dagster-soda` | asset checks per SodaCL check (the registry's `soda_check` is deprecated: do not use it); or keep the command in `shell_command_asset` |
| `DockerOperator`, `@task.docker` | `docker_container_asset` | asset component; `template_vars: true` and `{ds}` for templated fields, `network_mode` and `mem_limit` in `container_kwargs`, `pool` |
| `KubernetesPodOperator` | `k8s_job_asset` | asset component; `template_vars: true` and `{ds}` for templated arguments and env; `Secret(deploy_type="env", key=...)` is `env_from_secret_keys`; GPUs are `resource_limits`; `annotations`, `pool`; anything without a field goes in `pod_spec_config` or `container_config`. Set `image_pull_policy: IfNotPresent` when the source sets none and the image has a tag other than `latest`: Dagster's own default is `Always`. `do_xcom_push` is `return_last_log_line: true`. `startup_timeout_seconds` and `execution_timeout` are `startup_timeout_seconds` and `timeout_seconds`; Airflow fails a pod that hasn't started after 120 seconds even when the source says nothing, so set 120 then (library 0.10.354+). Between branches, joins or trigger rules: a `component` step of a `task_graph_job`. A custom subclass of the operator (`GKEPodOperator`) is the same component with that class's defaults written out. Plain Python with `execute_k8s_job` only when the installed version lacks a field you need |
| `GKEStartPodOperator` | `k8s_job_asset` | as `KubernetesPodOperator`, with `kubeconfig_file` for the cluster (`gcloud container clusters get-credentials` writes it) |
| `GKECreateClusterOperator`, `GKEDeleteClusterOperator` | `shell_command_asset` | asset component with `gcloud container clusters create` / `delete --quiet`. A cluster made for one DAG is usually better left out: run its pods in the cluster Dagster already uses, and say so in the log. Kept: the delete step needs the DAG's own `trigger_rule`; with the default one a failed pod leaves the cluster running, as in Airflow |
| `SQLExecuteQueryOperator`, `PostgresOperator`, `MySqlOperator`, other database SQL operators (not Snowflake) | `sql_url_resource` | resource: `execute`, one statement per call, URL from `<CONN>_URL` |
| `SnowflakeOperator`, `SQLExecuteQueryOperator` on Snowflake | `sql_asset` with `resource_key` pointing at a `snowflake_resource` | asset component (`sql`, `parameters` in `%(name)s` style; `warehouse` / `database` / `schema` / `role` become `pre_sql` `USE ...` statements; `num_statements: 0` for multi-statement `sql`) |
| `CopyFromExternalStageToSnowflakeOperator` | `snowflake_copy_into_asset` | asset component |
| `HttpOperator`, `SimpleHttpOperator` | `http_resource` | resource: `request` (GET `data` becomes `params`) |
| `HttpSensor` | `http_resource` | resource inside a sensor or poll loop; mid-DAG with only a status check, `wait_until_asset` `condition: http_ok`. Copy `response_check` / `response_filter` as plain functions |
| `SqlSensor` | `sql_url_resource` | its first cell's truth value in a poll loop (no row: not yet; with `fail_on_empty`, fail); `success` / `failure` callables copied. At the start of a DAG on new rows: `sql_monitor` |
| `S3KeySensor`, `GCSObjectExistenceSensor`, `FileSensor` | `wait_until_asset` | asset component (`condition: s3_key_exists` / `gcs_object_exists` / `file_exists`; `wildcard_match` is `s3_match_mode`); at the start of a DAG, `s3_monitor` / `gcs_monitor` / `filesystem_monitor`. `check_fn`, `use_regex`, `metadata_keys`: `condition: callable` |
| `PythonSensor`, `@task.sensor`, `BashSensor`, `TimeSensor`, `TimeDeltaSensor`, `DateTimeSensor` | `wait_until_asset` | asset component (`callable`, `shell_exit_zero`, `time_of_day`, `delay`; a `DateTimeSensor` target other than a time today: `callable`). Exit-code and timeout differences: SKILL.md, components that change behaviour |
| `EmailOperator` | `smtp_resource` | resource: `send_email` |
| `SlackWebhookOperator`, `SlackAPIPostOperator` | `slack_resource` | resource: `post_message` (webhook URL or bot token) |
| `SSHOperator` | `ssh_resource` | resource: `run_command` (non-zero exit fails the step) |
| `LambdaInvokeFunctionOperator` | `lambda_resource` | resource: `invoke`; or the asset component `lambda_invoke_asset` (`function_name`, `payload`, `invocation_type`, `qualifier`; fails on a Lambda `FunctionError` like the operator) |
| `SnsPublishOperator` | `sns_publish_asset` | asset component, partial: publishes the rows of an upstream asset, one message per row (`message_column`, `subject`, FIFO group / dedup columns). A single fixed message: boto3 `sns.publish` in an asset |
| `EcsRunTaskOperator` | `ecs_pipes_asset` | asset component (Pipes; the image needs `dagster-pipes` for metadata) |
| `StepFunctionStartExecutionOperator` | `step_functions_asset` | partial: one asset per state machine it discovers (`assets_by_state_machine_name`), starts and polls an execution. The operator's `input` and `name`: check the schema; else boto3 `start_execution` in an asset |
| `GlueJobOperator`, `SageMaker*Operator`, `BatchOperator` | `aws_glue`, `aws_sagemaker`, `aws_batch_workspace` | partial: workspace components that import the existing jobs as assets and run them on materialization (`aws_glue`: `assets_by_job_name`, `arguments`). Per-run overrides the component has no field for need boto3 in an asset. Read the schema first |
| `AthenaOperator` | `athena_resource` | resource: `run_query_and_wait` |
| `RedshiftDataOperator` | `redshift_data_api_resource` | resource: `execute_and_wait` |
| `S3ToRedshiftOperator` | `object_store_copy_asset` | asset component: `dest_table`, `table_schema`, `table_load_method: redshift_copy`, `redshift_iam_role`, `redshift_copy_options` (`copy_options`); `method` APPEND / REPLACE / UPSERT is `table_if_exists` append / replace / upsert (+ `table_upsert_keys`). Partial: check `column_list` |
| `S3ListOperator`, `GCSListObjectsOperator`, `S3ListPrefixesOperator` | `file_lister` | asset component (`path`, `prefix`, `include_folders`; prefixes: `include_folders: true`) |
| `S3CreateObjectOperator` | `s3_create_object_asset` | asset component (`data` or `data_asset_key`, `bucket` / `key` or `dest_s3_url`, `replace`); `encrypt`, `acl_policy`, `compression`: declare |
| `LocalFilesystemToS3Operator`, `S3CopyObjectOperator`, `LocalFilesystemToGCSOperator`, `GCSToLocalFilesystemOperator`, `FileTransferOperator` (common-io), `SFTPOperator` | `object_store_copy_asset` | asset component (`source_url`, `dest_url`, `overwrite`; ACL and server-side encryption via `dest_write_options`) |
| `S3DeleteObjectsOperator`, `GCSDeleteObjectsOperator` | `fsspec_delete_asset` | asset component (`paths`, or `paths_asset_key` for keys an upstream asset produced) |
| `S3CreateBucketOperator`, `S3DeleteBucketOperator` | `aws_s3_resource` | resource: `create_bucket` / `ensure_bucket`, `delete_bucket` |
| `EmrCreateJobFlowOperator`, `EmrAddStepsOperator`, `EmrTerminateJobFlowOperator` | `emr_resource` | resource: `create_cluster_and_wait`, `submit_step_and_wait`, `terminate_cluster` (terminate in `finally`) |
| `SparkSubmitOperator` | `spark_submit_resource` | resource (all flags; keytab and principal as `extra_args`) |
| `LivyOperator` | `spark_livy_batch_asset` | asset component (`file`, `class_name`, `args`, `jars`, `py_files`, `spark_conf`, `proxy_user`, `queue`, ...) |
| `HiveOperator` | `hive_query_asset` | asset component (`hql` or `hql_file`, `hiveconf`, `params` for `${...}` substitution). The Hive CLI ran on the worker; this connects to HiveServer2: say so |
| `PapermillOperator` | `jupyter_notebook_asset` | asset component (`notebook_path`, `output_path`, `parameters`, `kernel_name`) |
| `AzureDataFactoryRunPipelineOperator` | `azure_data_factory` | partial: one asset per ADF pipeline, run on materialization (`pipeline_parameters`, `wait_for_completion`, `max_wait_seconds`) |
| `DatabricksRunNowOperator`, `DatabricksSubmitRunOperator`, `DatabricksNotebookOperator`, `DatabricksTaskOperator` | `databricks_resource` | resource: `run_now_and_wait`, `submit_run_and_wait` (`repair_run_and_wait` for `repair_run`). Details: [Databricks](#databricks) |
| `DatabricksSqlOperator` | `databricks_sql_resource` | resource: `execute` |
| `BigQueryCreateEmptyDatasetOperator`, `...DeleteDatasetOperator`, `...CreateEmptyTableOperator`, `...DeleteTableOperator`, `BigQueryValueCheckOperator` | `bigquery_ddl_resource` | resource |
| `BigQueryInsertJobOperator` | `bigquery_resource` | resource, the job config run in an asset. A plain query job (`configuration.query`): `bigquery_query_asset` (`query`, `query_params`, `location`, `destination_table`, `write_disposition`); set `use_legacy_sql` from `configuration.query.useLegacySql`: the BigQuery API treats an unset value as legacy SQL, the component as standard SQL |
| `GCSToBigQueryOperator`, `GoogleCloudStorageToBigQueryOperator` | `bigquery_load_from_gcs_asset` | asset component (`source_uris`, `destination_table_id`, `format`, `write_disposition`, `location`, `cluster_fields`). `schema_fields`: copy them whole into `table_schema`, with `description`, `mode` and nested `fields`, and set `autodetect: false`. CSV: `skip_leading_rows`, `csv_field_delimiter`, `csv_quote`, `csv_allow_quoted_newlines`, `csv_allow_jagged_rows`, `csv_null_marker`, `csv_encoding`; also `ignore_unknown_values`, `max_bad_records`, `schema_update_options`. `{{ ds }}` in `source_objects` or the table: daily partitions and `{partition_key}`; `table${{ ds_nodash }}` is `table${partition_id}`. Library before 0.10.354: a load with `table_schema` fails, and there are no partitions. `time_partitioning` is `table_partition_field` and `table_partition_type` |
| `BigQueryCreateExternalTableOperator`, `GCSToBigQueryOperator(external_table=True)`, `BigQueryCreateTableOperator` with `externalDataConfiguration` | `bigquery_load_from_gcs_asset` | asset component with `external_table: true` (library 0.10.354+; check the schema). Hive options are `hive_partition_mode`, `hive_partition_prefix` and `require_partition_filter`; a dataset made first is `create_dataset`; a query run afterwards is `post_sql` |
| `BigQueryTableExistenceSensor` | `bigquery_resource` | resource inside a poll loop or `wait_until_asset` `callable` |
| `DataflowTemplatedJobStartOperator`, `DataflowStartFlexTemplateOperator` | `dataflow_resource` | resource: launch the template and poll to completion |
| `GCSCreateBucketOperator`, `GCSDeleteBucketOperator` | `gcs_object_resource` | resource: `create_bucket` / `ensure_bucket`, `delete_bucket` |
| `GCSToGCSOperator`, `GCSSynchronizeBucketsOperator` | `object_store_copy_asset` | asset component (`gs://` `source_url` / `dest_url`, `wildcard`; synchronize: `mode: sync`, `delete_extra`, `recursive`) |
| `DataprocCreateClusterOperator`, `...SubmitJobOperator`, `...DeleteClusterOperator`, `...CreateBatchOperator` | `dataproc_resource` | resource: `ensure_cluster`, `submit_job_and_wait`, `delete_cluster`, `create_batch_and_wait` |
| `PubSubCreateTopicOperator`, `...PublishMessageOperator`, subscription operators | `pubsub_resource` | resource: `ensure_topic`, `publish`, `ensure_subscription` |
| `TeradataOperator`, `BteqOperator` | `sql_url_resource` (plain SQL) or `teradata_resource` (BTEQ control flow) | resource |
| `SQLColumnCheckOperator`, `SQLTableCheckOperator` | `enhanced_data_quality_checks` | asset check component (partial) |
| `SQLCheckOperator` (first row all truthy) | `sql_check` | asset check component (`sql`, `resource_key`, `blocking: true` so a failed check stops the run as in Airflow). When the task guards no asset, keep it a step that raises |
| `AnomaloRunCheckOperator`, `AnomaloPassFailOperator`, `AnomaloJobCompleteSensor` | `anomalo_check` | asset check component (`table_name`, `check_ids`, `must_pass`) |
| `SimpleCircuitBreakerOperator` (Monte Carlo) | `monte_carlo_check` | asset check component, partial (`rule_uuid`) |
| `GreatExpectationsOperator`, `GXValidateBatchOperator`, `GXValidateCheckpointOperator`, `GXValidateDataFrameOperator` | `great_expectations_check` | asset check component (partial) |
| `ApprovalOperator`, `HITLOperator`, `HITLEntryOperator`, `HITLBranchOperator` | `email_approval_gate`, `slack_approval_gate`, `teams_approval_gate`, `human_approval_gate` | partial: a gate asset polls for the answer; Dagster cannot pause a run for a person. `HITLBranchOperator`: branch on the recorded answer. `response_timeout` is the gate's timeout |
| `LLMOperator` (common-ai) | `litellm_agent` | partial (`model_id` is `model`; `prompt`, `system_prompt`) |
| `ProduceToTopicOperator` | `kafka_resource` | resource: its producer; `producer_function` copied as a plain function |
| `ConsumeFromTopicOperator` | `kafka_resource` | resource: its consumer in an asset; `apply_function` copied |
| `CensusOperator` | `census_sync_asset` | asset component |
| `deltalake.write_deltalake` in a `@task` | `dataframe_to_delta_table` | asset component (`mode: error / ignore / append / overwrite / merge`, creates the table when missing) |
| Delta delete, vacuum, optimize in a `@task` | `delta_table_maintenance` | maintenance component; an action, recorded as an observation on the table's asset |
| `DayOfWeekSensor` | `cron_schedule` | a schedule on those weekdays |
| `DbtCloudRunJobOperator` when the user is also leaving dbt Cloud | the dbt project run by dbt Core | see the `migrating-dbt-cloud-to-dagster-slim` skill: the job's steps, flags and schedule are in dbt Cloud, not in the DAG |
| `DbtCloudRunJobOperator`, `FivetranOperator`, `AirbyteTriggerSyncOperator` | official `dagster-dbt` (Cloud), `dagster-fivetran`, `dagster-airbyte` | integration. dbt Cloud through the registry: `dbt_cloud_resource` with `disable_schedule_on_trigger: false` (its default; dagster-dbt's own resource defaults to `true` and switches the dbt Cloud job's schedule off on every trigger, which Airflow never did) |
| `DbtCloudJobRunSensor` | `dbt_cloud_job_sensor` | sensor that launches a job when the dbt Cloud run completes |

Rules that hold for all of them:

- **Credentials.** The Airflow `conn_id` becomes a resource whose fields come from environment variables named after it (`<CONN>_URL`, `<CONN>_HOST`, ...). Define it once and reference it from every component that used the connection through the component's shared-connection field (`resource_key`, `table_resource_key`, ...; `resources: {argument: resource_key}` for a Python function), not with credential env vars repeated per component. A `conn_id` set in `default_args` applies to every operator of the DAG that takes it. AWS resources use boto3's default credential chain and GCP resources Application Default Credentials unless you set the key fields; say which in the report. Never copy a value from an Airflow connection.
- **Arguments.** Map every argument the operator sets. An argument the component has no field for is either handled in the asset's code or declared `not preserved` in the decision record. "partial" above means some arguments have no field.
- **Not listed?** Search (`dagster-component search "<vendor> <action>" --json`). For a provider with no component, use the official `dagster-<vendor>` resource or the vendor SDK in an asset, and name the gap in the report.

## Hooks used inside `@task` code

A `@task` that builds a hook (`SnowflakeHook(conn_id).get_conn()`, `S3Hook().load_file(...)`) keeps its body, with the hook replaced by the matching resource: `snowflake_resource`, `postgres_resource`, `mysql_resource`, `gcs_resource`, `bigquery_resource`, `databricks_resource`, `sftp_resource`, `duckdb_resource`, `slack_resource`, `dbt_cloud_resource` (keep `disable_schedule_on_trigger: false`), `openai_resource`, `kafka_resource`, `aws_s3_resource` (`S3Hook`), `gcs_object_resource` (`GCSHook` object calls), `http_resource` (`HttpHook`), `ssh_resource` (`SSHHook`). These give the client; the method calls stay in your code. What `context.resources` hands you can be the derived client, not the resource object (for example a live connection): test with a fake that returns the same kind of object. For `databricks_resource` and `aws_s3_resource` it is always the client, which lacks the resource's own methods (`run_now_and_wait`, `submit_run_and_wait`, `ensure_bucket`, ...). To call those, take the resource as a function parameter named after its `resource_key`: `def nightly(databricks_resource: dg.ResourceParam[object])`.

## Database to database

One `sql_to_database_asset` per transfer task replaces the operator and its hook code. It needs library 0.10.348+: check that the installed schema lists `template_vars`; without it, hand-write the copy and say why.

```yaml
type: dagster_community_components.SQLToDatabaseAssetComponent
attributes:
  asset_name: staging/orders
  source_resource_key: shop_db          # one resource per conn_id, as usual
  destination_resource_key: warehouse
  source_query: |
    SELECT order_id, customer_id, :audit_id AS audit_id, :ds AS partition_dtm
    FROM orders WHERE created >= :ds AND created < :next_ds
  source_parameters:
    audit_id: {upstream: staging/audit_run, field: audit_id}   # ti.xcom_pull; also orders this asset after it
    ds: "{ds}"
    next_ds: "{next_ds}"
  template_vars: true                   # single braces, filled in when the run starts
  pre_copy_script: DELETE FROM staging.orders WHERE partition_dtm >= '{ds}' AND partition_dtm < '{next_ds}'
  destination_schema: staging
  destination_table: orders
  if_exists: append
  add_partition_key_column: false       # the table already exists, without a _partition_key column
  partition_type: daily
  partition_start: "2026-01-01"
  pool: warehouse                       # the task's Airflow pool
```

- **Placeholders**: `%(name)s` in the query becomes `:name`, with its value under `source_parameters`. The SQL goes inline (or `source_query` stays a copy of the `.sql` file: name the file in the header).
- **Columns go in by name, not position.** Airflow's `insert_rows` without `target_fields` is positional, so give every computed or renamed column the name it has in the destination table (read its DDL). When the DDL is not in the export, say so as an open point.
- **`preoperator`** or a "clear this day first" delete is `pre_copy_script`. It is committed before the insert, in its own transaction: declare that if the operator did both in one.
- **An upstream value** comes from an asset that returns it, such as a `sql_asset` with `return_rows: single`.
- A transfer that changes rows in Python (not in SQL) stays a function: `python_callable_asset`.

## Databricks

All on `databricks_resource` (`databricks_sql_resource` for SQL). The job keeps running in Databricks; only the orchestration moves. Take the resource as a function parameter: `context.resources.databricks_resource` is the plain client and has none of these calls.

| Airflow | Call | Notes |
|---|---|---|
| `DatabricksRunNowOperator` (`job_id` or `job_name`, `notebook_params`, `python_params`, `jar_params`, `spark_submit_params`, `job_parameters`, `python_named_params`, `sql_params`, `dbt_commands`) | `run_now_and_wait` | Declare the job's tables as `AssetSpec`s, one asset per data product it writes |
| `DatabricksSubmitRunOperator` (`json=` or named `notebook_task`, `spark_python_task`, `spark_jar_task`, `new_cluster`, `existing_cluster_id`, `libraries`, `tasks`) | `submit_run_and_wait(body)` | Build the body as Airflow does: the named arguments are merged into `json` and **win** over the same key; a single task becomes one entry of `tasks` (Jobs API 2.1). An empty body is the usual bug |
| `DatabricksNotebookOperator` (`notebook_path`, `source`, `notebook_params`, `notebook_packages`, cluster) / `DatabricksTaskOperator` (`task_config`) | `submit_run_and_wait` with a one-task body | What the operator itself sends |
| `DatabricksWorkflowTaskGroup` | One step, one `submit_run_and_wait` with a `tasks` entry per group task (`depends_on` from the edges in the group; each `job_cluster_key` cluster inlined as `new_cluster`) | The group's tasks are not separate Dagster steps: a retry resubmits the whole run (Airflow repairs the failed task); `repair_run_and_wait` gets closer. Declare it |
| `DatabricksSqlOperator` (`sql`, `http_path` / `sql_endpoint_name`, `catalog`, `schema`) | `databricks_sql_resource.execute(statements, return_last=...)` | The rows are the step's value (Airflow's default handler XCom). `sql_endpoint_name` is a lookup by name: set the warehouse's HTTP path instead. `output_path`, `handler`: plain Python |
| `DatabricksCopyIntoOperator` | `COPY INTO` through `databricks_sql_resource` | |
| `DatabricksSqlSensor`, `DatabricksPartitionSensor` | Poll loop on `databricks_sql_resource`, or `databricks_table_observation_sensor` | |
| `DatabricksRepos*Operator` | Usually moves to CI (Asset Bundles: `databricks_asset_bundle`) | Record it as dropped with the reason |

- `deferrable=True` becomes a step that polls; `wait_for_termination=False` is not reproduced (the resource waits): declare it.
- `run_now_and_wait` runs the job **as configured in the workspace**: if it writes production tables, a "staging" test writes production. Validate against a copy of the job, with a token that can write only a dev catalog. A workspace host name rarely says prod or dev: treat it as production until the user says otherwise.

## Cosmos and dbt

`DbtDag` / `DbtTaskGroup` (any execution mode) become one `dagster_dbt.DbtProjectComponent`: every model, seed and snapshot an asset, every test an asset check. The dbt project itself is copied unchanged.

- **Asset keys.** A model with a `+schema` is `<schema>/<name>`, a versioned model uses its alias, any other is `<name>`. Read them from `dg list defs --json` before another DAG's assets depend on them.
- **Several dbt projects.** Two projects with a model of the same name need the same `translation: {key: "{{ (node.source_name ~ '/' ~ node.name) if node.resource_type == 'source' else (node.package_name ~ '/' ~ node.alias) }}"}` in each component (a source has no alias, so the condition keeps its own `source/table` key). When one reads another with `ref('other_project', 'model')`, use the library's `enriched_dbt_project` with `upstream_projects` (needs `dbt-loom`; library 0.10.327+).
- **Unit tests** run in the build but have no asset check.

| Cosmos | Dagster | Difference to declare |
|---|---|---|
| `RenderConfig.select` / `exclude` / `selector` | the component's `select` / `exclude` / `selector` | Check `dg list defs` shows the same node count as the Cosmos DAG |
| `test_behavior` `after_each` (default) or `build` | `cli_args: [build]` | none |
| `test_behavior=after_all` | `cli_args: [build]` | a failing test now stops the models below it |
| `test_behavior=none` | `build` with `resource_type:test` in `exclude` | none |
| `ProjectConfig.dbt_vars`, operator `vars`, `full_refresh`, other dbt flags | the same flags in `cli_args` (`--vars {...}`) | |
| `ProfileConfig(profile_mapping=...)` | a `profiles.yml` whose connection fields are `{{ env_var('<CONN>_<FIELD>') }}` | names only; never copy a profiles file with values |
| `ProjectConfig.env_vars`, operator `env` | variable names in the deployment | values never copied |
| operator `retries` | run tag `dagster/max_retries=<N>` (run retries must be enabled in the deployment) | one `dbt build` is the unit, not one task per model; `dbt retry` reruns only failures |
| operator `pool` (one for all tasks) | the component's `op.pool` | several pools: not preserved |
| `emit_datasets` | the dbt assets' own keys; a DAG scheduled on those datasets depends on them with an automation condition | |

## Custom operators

A `BaseOperator` subclass in `plugins/` or `dags/`. First read what `execute` does, without the class around it: many house operators are a thin wrapper round one provider call (create an external table, copy files, run a query, start a pod, post a message). **When a registry component does the same, use the component** and turn the operator's own defaults into its fields; the class then disappears. One wrapper can stand for hundreds of tasks, so check the most used operators first. Say per operator in the log which component replaced it, or what it does that none can.

Only an operator with logic of its own (parsing, a house API) is copied:

- Its `execute(self, context)` body becomes a plain function; `self.<arg>` become parameters (or a `dg.Config`); `template_fields` are rendered from the partition key or config, never left as Jinja.
- Hooks inside it become resources as above.
- Name the real function in `callable_path`, one per kind of work. No general `run_operator(class_name, settings)` with a stand-in for Airflow behind it: every step then looks the same on the graph, and Airflow's runtime lives on in the project.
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
| Blueprint (`class X(Blueprint[Config])`, `*.dag.yaml` with `steps`) | One component (it is already a config-driven template); each YAML is an instance |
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
