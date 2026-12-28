# ADF to Dagster mapping

Class: **MECH** = mechanical; **JUDG** = needs a judgment call or the user's confirmation; **REDESIGN** = needs a design decision. Component ids are from Eric's component library (`dagster-community-components` 0.10.290); a `defs.yaml` names the class (`type: dagster_community_components.<ClassName>`). Read each component's schema before writing YAML (`dagster-component schema <id> --format json`): fields change between releases. Check every Dagster name with `dagster-expert`.

ADF behaviour marked *documented* is from Microsoft's ADF documentation (the full edition runs each documented example as a test); *unverified* means the documentation does not say and the rewrite must declare its choice.

## Contents

- [Activities](#activities)
- [Copy](#copy)
- [Mapping Data Flows](#mapping-data-flows)
- [Triggers](#triggers)
- [Linked services and datasets](#linked-services-and-datasets)
- [Components that differ from ADF](#components-that-differ-from-adf)
- [Known differences that apply to every pipeline](#known-differences-that-apply-to-every-pipeline)

## Activities

| ADF activity | Dagster | Class | Notes |
|---|---|---|---|
| SetVariable, AppendVariable | Local Python values inside the asset | MECH | `SetVariable` on `pipelineReturnValue` is the pipeline's return value: return it (or put it in metadata) so a caller can read it |
| IfCondition, Switch | `if` / a `match` or dict lookup inside the asset | MECH | Switch: `on` is evaluated once, the first case whose `value` equals it runs, else `defaultActivities`. Branches producing different data products: optional outputs (`@dg.multi_asset` with `is_required=False`) |
| ForEach | A loop inside the asset; parallel: `ThreadPoolExecutor(max_workers=batchCount)` | MECH | *Documented*: parallel by default (`isSequential` false), `batchCount` 20, at most 50. When each item is a data product: a fan-out (`dynamic_fanout_asset`, or `DynamicOut` ops) or dynamic partitions. What ADF does to other iterations after one fails is *unverified*: run them all and fail after, and say so |
| Until | A `while` loop with the expression checked after the body (do-until) and the timeout | MECH | *Documented*: default timeout 7 days; the loop keeps going when an inner activity fails |
| Wait | `time.sleep(waitTimeInSeconds)`; or drop it when it only paced a poll you now do differently | MECH | Declare a dropped Wait |
| Fail | `raise dg.Failure(description=message, metadata={"errorCode": errorCode})` | MECH | It always fails its scope; whether the pipeline then fails follows the leaf rule (control-flow.md) |
| Filter | A list comprehension | MECH | Output shape: `{"ItemsCount", "FilteredItemsCount", "Value"}` (*documented*) |
| ExecutePipeline | The child pipeline's assets upstream (separate unit), or a plain function call when the parent passes parameters or reads its return value | JUDG | `waitOnCompletion` true by default (*documented*). `false`: a separate run (a `dg.RunRequest` from a sensor, or `event_automation` `launch_job`), and the parent does not see the child's failure. See control-flow.md |
| Lookup (SQL) | SQLAlchemy `text()` over `ADF_CONN_<LS>` inside the consuming asset; or `sql_asset` with `return_rows` when its rows are the data product | MECH | `firstRowOnly` true by default: output `firstRow`; else `value` (list) and `count`. *Documented*: at most 5,000 rows and 4 MB; enforce or declare it. A `sqlReaderStoredProcedureName` source: `EXEC` with bound parameters (SQL Server family), inside the asset |
| Lookup (file) | Read the file (pandas or `csv`) through fsspec or the local path | MECH | Header row or `Prop_<n>` names; wildcards as in Copy |
| Script | `sql_asset` (`sql_statements`, one per script block; `named_parameters: true` binds ADF's `@name` as `:name`) when nothing reads its output; else SQL inside the consuming asset | MECH | Output shape: `resultSetCount`, `resultSets` (`rowCount`, `rows`), `recordsAffected` (*documented*); read only the first result set of a query block. Output parameters: JUDG |
| SqlServerStoredProcedure | `sql_asset` with `sql: "EXEC [schema].[proc] @p = :p"` and `named_parameters: true`, or `sql_server_stored_procedure_workspace` for several procedures on one connection | MECH | Keep the procedure name verbatim. Integer and Boolean parameters keep their declared type; text stays text |
| Copy | See [Copy](#copy) | MECH / JUDG | |
| Delete | `fsspec_delete_asset` (`path`, `wildcard`, `recursive`, `fail_if_missing`, `remove_empty_folders`, storage `*_env_var` fields) at the top level; else `fsspec` in the asset | MECH | *Documented*: not recursive by default; a folder with no file name loses its files (and the folder too when recursive: `remove_empty_folders` + `remove_root_folder_if_empty`). `modifiedDatetimeStart` / `End` are `modified_after` / `modified_before`. A missing path: *unverified* (the full edition fails; `fail_if_missing` for a single file). A whole container or bucket: Python |
| GetMetadata | `fsspec` `info` / `ls` inside the consuming asset | MECH | Fields: `exists` (reports a missing path instead of failing, *documented*), `itemName`, `itemType`, `size`, `lastModified`, `childItems`, `columnCount`, `structure`; the output shape is in [expressions.md](expressions.md#activity-output-shapes). `contentMD5`, a modified-time filter on `childItems`: JUDG |
| Validation | `wait_until_asset` (`condition: adls_path_exists`, `azure_account_name`, `azure_container`, `azure_path`, `minimum_size`, `child_items`, `timeout_seconds: 43200`, `poll_seconds`, credential `azure_*_env_var` fields) at the top level over a literal blob or ADLS Gen2 path; else a poll loop | MECH | ADF's default timeout is 12 hours. *Documented*: `childItems: false` waits for an empty folder. It still fails the run at the timeout, as in ADF; also add an asset check recording how long it waited |
| WebActivity | `http_resource` (`HTTPResourceComponent`: `base_url`, `auth_type`, `timeout_seconds`, `poll_async_location`) called from the asset | MECH | *Documented*: times out after 1 minute unless `httpRequestTimeout`; follows a 202's `Location` header unless `turnOffAsync`; the response must be a JSON object; a status of 400 or more fails. Auth: Basic, service principal (`oauth2_client_credentials`), MSI (`azure_managed_identity`), client certificate. A user-assigned identity's client id is not in the export: ask. Field-by-field auth: [connections.md](connections.md#rest-http-and-web-activity-authentication) |
| AzureFunctionActivity | `http_resource` call to `<function app>/api/<function>` with the key in `x-functions-key` from an env var | MECH | Methods GET, POST, PUT (*documented*). Output as WebActivity. The Fabric function activity (`functionSetId`): JUDG |
| WebHook | `webhook_callback_asset` (`url`, `method`, `body`, `headers`, `callback_mode`, `callback_base_url`, `timeout`) | JUDG | The callback needs a route reachable from the caller: a question |
| ExecuteDataFlow | See [Mapping Data Flows](#mapping-data-flows) | JUDG / REDESIGN | |
| ExecuteWranglingDataflow (Power Query) | Rewrite the M script as pandas or SQL by hand | REDESIGN | |
| ExecuteSSISPackage | `ssis_workspace` (`workspace` with `connection_string_env_var`, `packages: [{folder_name, project_name, package_name}]`, `package_overrides` for literal `packageParameters`, `action: execute`) | JUDG | Only SSISDB-deployed packages. Project parameters, property overrides, connection managers and environments: declare what is not carried over. To retire SSIS too, use the SSIS migration skill |
| SynapseNotebook, SparkJob | `azure_synapse` (`notebooks: [{name, parameters, asset_key}]`, `spark_jobs: [{name, args, file, class_name, conf, ...}]`, `asset_overrides` for deps) | JUDG | A notebook or job name that is not `[A-Za-z0-9_]+` needs an explicit `asset_key`. Expression parameters: call the Synapse API from an asset instead |
| DatabricksNotebook, DatabricksSparkJar, DatabricksSparkPython | `databricks_resource` (`host`, `token_env_var`, or `auth_profile` / `client_id_env_var` + `client_secret_env_var`) and `submit_run_and_wait(run_json)` from an asset | MECH | The run methods are `run_now_and_wait`, `submit_run_and_wait` and `repair_run_and_wait`. Map the notebook path and base parameters, JAR class and parameters, Python file, libraries, the existing cluster id or new-cluster spec. `runOutput` is the run's notebook output. Instance pools: JUDG |
| HDInsightSpark (existing cluster) | `spark_livy_batch_asset` (`livy_url` `<clusterUri>/livy`, `file`, `class_name`, `args`, `spark_conf`, `auth_username_env_var`, `proxy_user`) | JUDG | On-demand clusters: REDESIGN |
| Custom (Azure Batch) | `azure_batch_task_asset` (`batch_account_url`, `pool_id`, `command_line`, `resource_files`, `reference_files`, `extended_properties`) | JUDG | |
| AzureMLExecutePipeline | `azure_ml_pipeline_job_asset` | JUDG | The REST endpoint's region is not in the export: ask |
| AzureDataExplorerCommand | `kusto_command_asset` (`cluster_url`, `database`, `command`, `command_timeout`) | MECH | A query (not a `.` command): plain SDK call in an asset |
| Office365Outlook (send mail) | `email_send_asset` with an `smtp_resource` when it is a step; when it is a failure alert, `event_automation` (`when: run_status FAILURE`, `then: email`) or `failure_alert_sensor` (`email`) | JUDG | Only the `/v2/Mail` send operation. The Microsoft connection is not copied; SMTP settings from env vars |
| Anything else | Search; else hand-written, or `NotImplementedError("ADF-CAVEAT: ...")` and defer | REDESIGN | |

Activity `policy`: `retry` and `retryIntervalInSeconds` become a `RetryPolicy`; `timeout` (default 12 hours, `d.hh:mm:ss`) becomes the `dagster/max_runtime` tag (enforced only with run monitoring) or a timer in the code: declare which. `secureInput` / `secureOutput`: never log those values. An activity with `"state": "Inactive"` does not run: its status is `onInactiveMarkAs` (Succeeded by default, or Failed or Skipped), which its dependents and the leaf rule use; drop it with that reason. Activity type names match ignoring case. An inactive activity is never a component; it reads and writes no dataset.

## Copy

Pick by the source and sink dataset types. The component applies only when the conditions in SKILL.md (top level, literal settings, `Succeeded` edges) hold; otherwise the same work is plain Python in the asset. **The one copy component is `object_store_copy_asset`** (`ObjectStoreCopyAssetComponent`): any two fsspec URLs (blob `az://`, ADLS Gen2 `abfs://`, S3, GCS, SFTP, HTTP(S) sources, local paths). Do not reach for older per-store copy or `*_to_database` components: they are deprecated in its favour. It also creates a folder (`operation: create_directory` on `dest_url`, `fail_if_directory_exists`) when a pipeline needs one made before a later step.

| Pair | Dagster | Notes |
|---|---|---|
| File to file, bytes unchanged (Binary, or the same format on both sides), between blob, ADLS Gen2, S3, GCS, SFTP, a file share, or from an anonymous HTTP(S) URL | `object_store_copy_asset` (`source_url`, `dest_url`, `source_storage_options_env_vars` / `dest_storage_options_env_vars`, `wildcard`, `recursive`, `overwrite`, `after_transfer`, `archive_url`, `compression`, `dest_write_options`) | `wildcardFileName` is `wildcard` (source and destination URLs are then folders, and relative paths are kept: ADF's `PreserveHierarchy`); `recursive` as in ADF. `deleteFilesAfterCompletion` is `after_transfer: delete`. Sink compression gzip or bzip2: `compression: gzip` / `bz2` with the extension in `dest_url`. *Documented* ADF wildcards: `*` matches zero or more characters and `?` **zero or one**: set `wildcard_question_mark: zero_or_one` when a pattern uses `?` (the default is glob's exactly one). `FlattenHierarchy` is `copy_behavior: flatten` (ADF autogenerates names on a clash: `flatten_name_conflict: rename`, and declare the naming), `MergeFiles` is `copy_behavior: merge` (delimited text with a header: `merge_skip_header_rows: true`, so the header appears once as in ADF), `modifiedDatetimeStart` / `End` are `modified_after` / `modified_before`, `wildcardFolderPath` is `wildcard_folder`. `fileListPath`, `prefix`, `enablePartitionDiscovery` (`key=value` folders become text columns), `skipLineCount`, other compression codecs: Python. *Documented*: `modifiedDatetimeStart` is inclusive, `End` exclusive; `deleteFilesAfterCompletion` applies to binary copies only and runs after every file is copied |
| File to file with a format change (delimited text, JSON or Parquet to another of them) | `object_store_copy_asset` with `dest_format` (`csv`, `json`, `jsonl`, `parquet`, ...), the read options (`source_format`, `csv_*`, `header_row`, `null_value`, `read_as_text`, `encoding`) and the write options (`dest_csv_*`, `dest_null_value`, `dest_encoding`) | *Documented*: delimited text writes `\r\n` row delimiters by default; an empty field is null (`nullValue` is the empty string); headerless columns are `Prop_0`, `Prop_1`, ... Each input file becomes one output named like it with the new extension (`dest_file_naming`), or all inputs merge into the sink's file name when it has one. Nested JSON flattens with dots. Avro, ORC, XML, Excel ranges: JUDG |
| A delimited text, JSON, Parquet or Excel file into a SQL table | `object_store_copy_asset` with `dest_table`: see [File-to-table copies](#file-to-table-copies) | `preCopyScript` is `table_pre_sql`; `writeBehavior: upsert` is `table_if_exists: upsert` + `table_upsert_keys` |
| SQL table or query to a SQL table in another database (SQL Server family, Postgres, MySQL, Oracle, Snowflake through a SQLAlchemy URL) | `sql_to_database_asset` (`source_url_env_var`, `source_query` or `source_table` + `source_schema`, `source_parameters`, `destination_url_env_var`, `destination_table`, `destination_schema`, `if_exists`, `pre_copy_script`, `column_mapping` + `column_mapping_mode: mapped_only`, `upsert_key_columns`, `destination_options`) | The database-to-database copy component (not an object-store copy). `writeBehavior: upsert` with literal `upsertSettings.keys` is `if_exists: upsert` + `upsert_key_columns`. A `TabularTranslator` mapping by name is `column_mapping` with `mapped_only` (ADF copies only mapped columns); an ordinal or path mapping: JUDG. Source and sink in the **same** database: one `INSERT ... SELECT` in `sql_asset` instead. [examples.md](examples.md) has the tested shape |
| SQL table or query to one Parquet or delimited text file in blob / ADLS | `sql_to_file_asset` (`database_url_env_var`, `query`, `query_params`, `sink_path`, `sink_format`, `sink_compression`, `csv_delimiter`, `csv_quotechar`, `csv_header`, `csv_encoding`, `csv_line_terminator`, `csv_null_value`, `csv_datetime_format`, `nullable_integers`, `preserve_decimals`, credentials) | Set the CSV fields from the sink dataset so the bytes match. JSON sinks: Python (number and date formatting differ; one object per line, or an array when the sink says `arrayOfObjects`). A sink with no file name: ADF generates one; pick `data_<guid>.<ext>` and declare it. Source `isolationLevel`: set it on the read connection; `partitionOption`: not applied, declare it. A stored-procedure source: `EXEC name @p = :p` (SQL Server family) |
| HTTP file (`HttpServer` linked service, any format, same settings on both datasets) into storage | `http_file_download_asset` (`url`, `method`, `headers`, `body`, `timeout_seconds` (default 100), `verify_ssl`, `dest_url`, `resource_key` for auth) | A format change or a SQL sink after the download: download to a local folder, then copy from there. Auth: [connections.md](connections.md#rest-http-and-web-activity-authentication) |
| REST to a JSON or delimited file | `rest_api_ingestion` (`api_url`, `method`, `headers`, `pagination`, `request_interval_seconds`, `sinks`, `dry_run`) for an anonymous service with a literal url | Pagination rules: `AbsoluteUrl`, `QueryParameters.x`, `Headers.x`, `RANGE:start:end:step`, `EndCondition`, `MaxRequestNumber`; *documented* default pause 1 s and timeout 100 s. Authenticated REST or HTTP sources: `requests` with the linked service's auth from env vars |
| SQL to Dynamics 365 / Dataverse (upsert by `alternateKeyName`) | `dynamics_crm_record_upsert` with a `dynamics_crm_resource` (`org_url`, `auth_type`, `client_id_env_var`, `client_secret_env_var`, `bypass_business_logic`) | `ignoreNullValues` false (the default) clears a field on a null: `send_nulls: true`. A by-name mapping renames and drops columns. A null key value or a failed row fails the copy (earlier rows stay written: `fail_on_row_error`). Auth: service principal with a secret or certificate (`auth_type: certificate`) or managed identity; `bypassBusinessLogicExecution` / `bypassPowerAutomateFlows` are the resource's `bypass_business_logic` / `bypass_power_automate_flows`. File sources, no alternate key, `@EntityReference` lookup columns, Office 365 auth, on-premises: JUDG |
| Salesforce SOQL to one delimited file | `salesforce_to_file_asset` with a `salesforce_resource` | `queryAll` / `includeDeletedObjects` is `include_deleted`. Legacy linked service (user, password, security token): `auth_mode: soap`; SalesforceV2 (OAuth2ClientCredential): `auth_mode: client_credentials` on the org's My Domain. No SOQL query, or V2 on a non-My-Domain host: JUDG |
| Fabric Lakehouse table to or from a Warehouse / SQL table | `fabric_lakehouse_warehouse_copy` | |
| SQL Server stored-procedure sink, SAP, Jira, Office 365 and other application connectors | REDESIGN | Name the gap; search the registry for the vendor first |

*Documented* Copy rules to keep: the default column mapping is by case-sensitive name; an explicit mapping copies only the listed columns; ordinals start at 1; a translator with only `typeConversion` settings is the default mapping. Settings such as `enableSkipIncompatibleRow`, `validateDataConsistency`, `parallelCopies` and DIUs have no counterpart: declare them. ADF's default `escapeChar` is a backslash; pandas doubles quotes: declare it when quoted values can contain quotes. When writing pandas for a delimited-text source, read every column as text (`dtype=str, keep_default_na=False`) and turn only the dataset's `nullValue` into NULL, as ADF does; otherwise `'001'` becomes 1.

### File-to-table copies

`object_store_copy_asset` loads files into a SQL table when `dest_table` is set instead of `dest_url`: the files are read with the read options below, and in wildcard mode every matched file's rows go into the table in one load. The component applies under the same conditions as any Copy (top level, literal settings, `Succeeded` edges); otherwise write the read and the insert in Python.

| ADF setting | `object_store_copy_asset` field |
|---|---|
| Sink linked service (SQL) | `table_url_env_var` naming `ADF_CONN_<NAME>` (a SQLAlchemy URL), or `table_resource_key` for a registered database resource (`postgres_resource`, `sql_url_resource`, `duckdb_resource`, ...) |
| Sink table and schema | `dest_table`, `table_schema` (default: the connection's default schema) |
| `writeBehavior` insert / upsert, `upsertSettings.keys` | `table_if_exists: append` (the default) / `upsert` + `table_upsert_keys` (deletes the matching rows, then inserts, in one transaction). `replace` drops and recreates the table; `fail` fails when it exists |
| `preCopyScript` | `table_pre_sql` (run right before the load) |
| `tableOption: autoCreate` | `table_if_exists: append` creates the table when missing; without `autoCreate`, ADF fails on a missing table: declare the difference |
| `TabularTranslator` mapping by name | `table_column_mapping` (`{file column: table column}`). It renames and keeps the unmapped columns, while ADF copies only the mapped ones: JUDG when the file has columns the mapping leaves out. JSON sources: `json_path_mappings` reads only the mapped columns |
| Source format | `source_format` (`auto` from the extension, or `csv`, `tsv`, `json`, `jsonl`, `parquet`, `excel`, ...); delimiter `csv_delimiter`, quote `csv_quotechar`, escape `csv_escapechar` (ADF's default is a backslash: set it), `header_row` (`null` for no header, with `headerless_column_prefix: Prop_` for ADF's `Prop_<n>` names), `encoding`, `row_delimiter`, compression `source_compression` (detected from `.gz` / `.bz2` / `.xz` otherwise), `nullValue` `null_value` with `read_as_text: true` (values kept as text, only the null value becomes NULL), Excel `sheet_name` |
| JSON `collectionReference` and path mappings | `collection_reference`, `json_path_mappings` (`[{path, column}, ...]`) |
| Source URL, wildcard, credentials | `source_url`, `wildcard`, `recursive`, `source_storage_options_env_vars` |

```yaml
type: dagster_community_components.ObjectStoreCopyAssetComponent
attributes:
  asset_name: stg_orders
  source_url: "abfs://landing/orders"
  wildcard: "*.csv"
  source_storage_options_env_vars: {account_name: ADF_LAKELS_ACCOUNT_NAME, account_key: ADF_LAKELS_ACCOUNT_KEY}
  dest_table: orders
  table_schema: stg
  table_url_env_var: ADF_CONN_SQLDW
  table_if_exists: upsert
  table_upsert_keys: [order_id]
  read_as_text: true
```

## Mapping Data Flows

A data flow's logic is its script (`typeProperties.script` or `scriptLines` in `dataflow/<name>.json`). Rewrite it; nothing runs on Spark.

| Shape | Dagster |
|---|---|
| Every source and sink is a SQL table or query in **one** database, every sink `truncate`s, every column is declared in the sources' `output(...)`, and parameters are literals | SQL: `warehouse_pipeline` (`database_url_env_var` or `resource_key`, `dialect`, `steps`, `sinks`), one step per transformation, one asset per sink, or plain SQL in `sql_asset`. Sinks are rebuilt: grants, indexes and columns the flow never wrote do not survive `CREATE OR REPLACE`; declare it. A sink that does not truncate, or a parameter from a pipeline expression: pandas |
| Files, or several databases | pandas inside one asset per sink (or one asset with several outputs) |

Transformations to pandas: `select` (`mapColumn`) → rename and select; `filter` → boolean mask; `derive` → new columns (each sees the incoming row, not siblings derived in the same step: *unverified*, declare); `sort` → `sort_values` (null ordering as the script says); `aggregate` (`groupBy`) → `groupby().agg()`; `join` (inner, left, right, outer, cross) → `merge`; `union` (by name or position) → `concat`; `exists` (`negate`) → semi / anti join; lookup (`multiple`, `pickup` first / last / any) → left merge with de-duplication; `split` (conditional split, `disjoint`) → masks with a default stream; `keyGenerate` (surrogate key, `startAt`) → a range column; `rank` / `window` (`rank`, `denseRank`, `rowNumber`, `lag`, `lead`, `nTile`, `cumeDist`) → `groupby().rank()` / `shift()`; `pivot` / `unpivot` → `pivot_table` / `melt` (`pivot`, `unpivot` components exist when the shape fits); `flatten` (`unroll`) → `explode` + `json_normalize`; `alterRow` (insert / update / delete / upsert policies on a SQL sink) → a merge statement; `assert` (`expectTrue`, `expectUnique`, `expectExists`) → an asset check recording each expectation, and fail the asset on a failing row as the sink's default error handling does; `parse` / `stringify` (JSON) → `json.loads` / `json.dumps` (undeclared fields dropped, text that is not JSON becomes null; compact output); `cast` (`output(col as type)`) → a conversion where a value that does not convert is null (fail instead when the assert type check `errors: true` is set).

Sources: SQL table or query (or a stored procedure with no inputs), delimited text (read as text, then cast to the types the script declares; headerless columns named from the projection by position), Parquet, JSON, Excel (sheet, no range). `wildcardPaths`, file lists and partition options: JUDG. Sinks: SQL tables (`truncate`, `preSQLs`, key columns for updates, deletes and upserts; write only columns the table has), delimited text, Parquet or JSON files (`partitionFileNames` with one name, else Spark's `part-00000-<guid>-c000` naming: declare it; `truncate` clears the folder first). Lake databases, Cosmos DB, Dynamics and cache sinks: REDESIGN. Data flow `parameters{...}` defaults are overridden by the activity's values. Output: `runStatus.metrics.<sink>.rowsWritten`.

REDESIGN: external `call`, flowlets, cached sinks and lookups, column patterns (`each(match(...))`, `$$`), `byName()`, fuzzy joins, bounded window frames (`startRowOffset`), parse of delimited text or XML, cast with a format string or to a complex type, `isError()` / `hasError()` downstream of an assert, rule-based flatten mappings, a pivot with no `columnNaming`, `#lookup`, `#outputs`, `===` (undefined in the reference). The data flow expression language (`iif`, `case`, `toString`, `toDate` with a format, ...) is rewritten in Python; refuse a function with a locale or time-zone argument rather than guess it. Compute, staging and logging settings have no counterpart: declare them. Spark's output row order and part-file names are not reproduced.

## Triggers

| ADF trigger | Dagster | Class | Notes |
|---|---|---|---|
| ScheduleTrigger | `dg.ScheduleDefinition(cron_schedule=..., execution_timezone=..., default_status=STOPPED)` or `cron_schedule` (`CronScheduleComponent`: `schedule_name`, `cron_expression`, `execution_timezone`, `job_name`, `asset_keys`, `run_config`, `default_status`) | MECH | Recurrence to cron: [triggers.md](triggers.md). The trigger's `parameters` become the schedule's `run_config`. `@trigger().scheduledTime` is the tick time: read the `dagster/scheduled_execution_time` run tag |
| TumblingWindowTrigger | Time-window partitions (`dg.TimeWindowPartitionsDefinition(cron_schedule=..., start=..., fmt=..., timezone="UTC")`) on the pipeline's assets, and `dg.build_schedule_from_partitioned_job(..., default_status=STOPPED)` | JUDG | Windows are anchored to `startTime` (*documented*: an hourly trigger starting 10:10 has windows at :10; a 6-hour one starting 03:00 at 03, 09, 15, 21), so build the cron from the start minute and hour. `windowStartTime` / `windowEndTime` are the partition's time window. `retryPolicy` → `RetryPolicy` (delay at least 30 s). `maxConcurrency` → a pool. `delay` → a schedule that runs each window that long after it ends. `dependsOn` (self or another trigger) → a `TimeWindowPartitionMapping` dependency. ADF backfills every window since `startTime`; a Dagster schedule creates only new windows: launch a backfill for the history, and say so. Windows that drift against the calendar (every 5 hours, every 7 minutes, a monthly start on day 29 to 31): REDESIGN |
| BlobEventsTrigger | `adls_monitor` (`storage_account_name`, `container_name`, `directory_path`, `file_pattern`, `ignore_empty_files`, `job_name`, `run_config_template` with `{file_name}` / `{container}/{directory}`, `event_mode`, `start_from: now`, `default_status`) | JUDG | ADF is pushed Event Grid events; the sensor polls (every 30 s by default): declare it. `@triggerBody().fileName` / `.folderPath` become run config. `start_from: now` keeps files already there from re-running |
| CustomEventsTrigger | `event_grid_sensor` (`source: storage_queue`, `queue_name`, `event_types`, `subject_begins_with`, `subject_ends_with`, `run_config_template`) | JUDG | Needs an Event Grid subscription that delivers to the queue (a question). `@triggerBody().event.subject`, `.data.<path>` become run config |
| Trigger `runtimeState: Stopped` | The schedule or sensor, stopped | MECH | Every rewritten trigger starts stopped anyway; ask whether a stopped trigger is meant to be |
| A job of ops started when another job ends (ADF chained them with triggers, or a tumbling window `dependsOn` across pipelines with no shared assets) | `event_automation` (`when: [{type: run_status, status: SUCCESS, job_name: <upstream>}]`, `then: [{type: launch_job, job_name: <downstream>}]`) | JUDG | Prefer an asset dependency when both persist data (repo-migration.md, the dataset map) |

**Exact rules** (recurrence to cron, tumbling-window crons and settings, the blob and custom event field mappings, the full Windows time-zone table, freshness): [triggers.md](triggers.md). A trigger with no `timeZone` is UTC; tumbling windows are always UTC.

## Linked services and datasets

| ADF | Dagster | Notes |
|---|---|---|
| SQL linked service (AzureSqlDatabase, SqlServer, AzureSqlDW, AzureSqlMI, AzureSynapseAnalytics, AzurePostgreSql, MySql, Oracle, Snowflake) | `ADF_CONN_<NAME>`: a SQLAlchemy URL (`mssql+pyodbc://...` with the ODBC driver named; Windows or Entra ID authentication goes in the URL) | Components read it through their `*_url_env_var` / `connection_string_env_var` / `database_url_env_var` field; hand-written code through `dg.EnvVar("ADF_CONN_<NAME>").get_value()` or a `ConfigurableResource` |
| AzureBlobStorage, AzureBlobFS (ADLS Gen2), AmazonS3, Sftp | fsspec storage options from env vars: `object_store_copy_asset`'s `source_storage_options_env_vars` / `dest_storage_options_env_vars` (option name to env var name, such as `account_name`, `account_key`, `sas_token`), or the same options in hand-written code | Account key, SAS, connection string, service principal: one env var each. Managed identity: `DefaultAzureCredential` (state it) |
| FileServer (through a self-hosted IR) | A local or UNC path on the machine running Dagster | The share must be mounted there: a network question |
| HttpServer, RestService | `http_resource` (`base_url`, `auth_type`, `auth_username_env_var`, `auth_password_env_var`, `oauth2_*`, `azure_*`) | |
| AzureDatabricks | `databricks_resource` (`host` from the linked service's `domain`, `token_env_var`) | No token: leave `token_env_var` unset for the SDK's unified auth (managed identity, Entra service principal, `auth_profile`, or `client_id_env_var` + `client_secret_env_var`) |
| AzureFunction | `http_resource` with the function key from an env var | |
| AzureKeyVault | `key_vault_resource` (`vault_url`) | Secrets referenced by name; record the names |
| Parameterised linked service (`@{linkedService().x}`) | The values each dataset passes, resolved at the call site | |
| Dataset | Folded into the activities that use it: table and schema, or container, folder, file and format settings | A parameterised dataset is resolved at the call site |
| Dataset written by one pipeline and read by another | An asset dependency between the two pipelines' assets | See repo-migration.md, the dataset map |
| Dataset read but written by no pipeline | An external `dg.AssetSpec` upstream of its readers, keyed `<linked service>/<dataset>` (plus the literal parameter value, lowercased: `sqldb/generic/customers` for `tableName: Customers`; a reference with expression parameters keeps the plain key and its metadata says it stands for every table it reaches), kinds from the linked service (`sqlserver`, `postgres`, `snowflake`, `azure`, `s3`, ...) and the format (`csv`, `parquet`, `json`, `excel`) | |
| Dataset written but read by no pipeline (a terminal output) | An `AssetSpec` downstream of its writer, reported only when the writing activity succeeded (in a ForEach, the last iteration), with `dagster/row_count` from the rows copied | A SQL table output: a non-blocking `has_rows` check (`SELECT COUNT(*)`, warn when empty) |
| Linked service credentials, Key Vault, REST and HTTP auth, ARM deploy-time linked services | [connections.md](connections.md) | |

## Components that differ from ADF

Using these is fine; write the matching decision-record line.

| Component | Difference from ADF | What to do |
|---|---|---|
| `sql_to_database_asset` | Writes with pandas in chunks; `column_mapping_mode` defaults to `rename_and_keep_all` | Set `column_mapping_mode: mapped_only` when the Copy has a mapping (ADF copies only mapped columns) |
| `object_store_copy_asset` | Streams bytes; no DIU or parallelism settings; glob rules for `wildcard` unless `wildcard_question_mark: zero_or_one`; a flatten clash fails unless `flatten_name_conflict: rename` | Declare `validateDataConsistency` (or add `verify_manifest` when the sender writes a hash manifest) |
| `http_file_download_asset` | One request, no pagination; writes exactly the `dest_url` you give | Set `dest_url` to the sink dataset's file name, else the URL's last path segment, as ADF names it |
| `event_automation`, `failure_alert_sensor` | React after the run (or asset) ended, in a sensor tick | Fine for a do-if-else whose handler is an alert; not for a try-catch (control-flow.md) |
| `task_graph_job` | Airflow trigger rules, not ADF dependency conditions or the leaf rule | Use only as SKILL.md's job-of-ops rule allows |
| `sql_to_file_asset` | pandas formats decimals and datetimes unless told | Set `preserve_decimals`, `nullable_integers` and `csv_datetime_format` to match the sink dataset |
| `wait_until_asset` | Polls; Validation's default timeout is 12 hours | Set `timeout_seconds: 43200` unless the activity says otherwise |
| `adls_monitor`, `event_grid_sensor` | Poll instead of push; one run per tick's batch of matches | Declare it on the trigger's equivalence row |
| `ssis_workspace` | Runs the deployed package in SSISDB; property overrides and connection-manager overrides are not passed | Declare what the activity set that is not carried over |
| `azure_synapse` | Runs the notebook or Spark job definition as saved, with declared parameters and overrides | Expression parameters: hand-written call instead |
| `warehouse_pipeline` | Rebuilds each sink table | Declare lost grants and indexes |
| any asset sensor or automation condition | One run per upstream update | Declare it where ADF chained pipelines with triggers |

## Known differences that apply to every pipeline

Independent activities in one asset run one after another unless you add a thread pool (ADF runs them in parallel); schedules start stopped; activity timeouts are enforced only where you enforce them; trigger times are UTC in ADF's system variables (`@trigger().scheduledTime`, `@pipeline().TriggerTime`) and in the rewrite; the Web activity's output follows JSON-object responses; ADF's run history does not migrate.
