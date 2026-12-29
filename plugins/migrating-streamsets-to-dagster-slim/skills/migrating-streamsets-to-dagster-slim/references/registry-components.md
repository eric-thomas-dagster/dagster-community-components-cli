# Registry components: when a stage fits one, and how to fill it

The rules the full edition's converter applies before it hands a stage to a component from Eric's component library, written out so you can apply them by hand. Field names were checked against `dagster-community-components` 0.10.290 schemas; still run `dagster-component schema <id> --format json` before writing YAML. When a condition fails, write Python for that stage and say why in the header.

## Contents

- [Rules for every component](#rules-for-every-component)
- [Sinks (the pipeline's only destination)](#sinks-the-pipelines-only-destination)
- [Origins (the pipeline's only origin)](#origins-the-pipelines-only-origin)
- [CDC origins](#cdc-origins)
- [File movers and loaders](#file-movers-and-loaders)
- [Record processing as pipeline steps](#record-processing-as-pipeline-steps)
- [Hive drift sync and XML](#hive-drift-sync-and-xml)
- [Orchestration around pipelines](#orchestration-around-pipelines)
- [Deprecated, do not use](#deprecated-do-not-use)

## Rules for every component

- **Set the write mode explicitly.** Several sinks default to destroying the table: `dataframe_to_table` and `dataframe_to_snowflake` default `if_exists: replace`, `mongodb_writer` `if_exists: replace`, `dataframe_to_databricks` `mode: overwrite`. A StreamSets destination appends or applies per-record operations; write `append` (or the CDC mode below) every time.
- **One sink seam.** A sink takes a DataFrame from an upstream asset (`upstream_asset_key`), so the pipeline becomes a Python asset (the record processing, returns a DataFrame) plus the sink asset. Use the seam only when the destination is the pipeline's **only** destination or executor, reads exactly one input lane, and has **no** event lanes, output lanes or preconditions.
- **The sink's own failure handling replaces the stage's.** A row a sink rejects fails the sink asset; it is not an error record. Retries, batching and commits are the component's. State it.
- **A missing record key becomes a null column**, not an omitted key (a DataFrame has every column on every row).
- **Shared connection.** Components that call a service take `resource_key` (a registered `sql_url_resource`, `databricks_sql_resource`, `snowflake_resource`, `kafka_resource`, `mongodb_resource`, `aws_s3_resource`, `http_resource`, ...) next to their `*_env_var` credential fields. Prefer one resource per connection, shared by every stage on it (and name the pool after it). Secrets only through `*_env_var` fields or `'{{ env.VAR }}'`, never literals.
- **Reader then pipeline.** A reader component is a second asset upstream of the pipeline asset and stores its own offset in its materialization. If the pipeline asset fails after the reader materialized, re-run only the pipeline asset (it reloads the stored DataFrame); re-running the reader moves past those rows.
- **DataFrame typing.** Rows cross as a DataFrame: an integer column with a null arrives as a float, a field some records lack is null, dates arrive as pandas Timestamps, ObjectIds as hex strings, and JDBC header attributes (`jdbc.<column>.type`, ...) are not set. Say so when a later stage reads types or headers.

## Sinks (the pipeline's only destination)

Stage data format must be JSON or the destination's own format below; a destination with a dynamic (EL) setting not listed as supported stays Python.

| Stage | Component and fields | Conditions and behaviour |
|---|---|---|
| JDBC Producer, INSERT | `dataframe_to_table`: `table`, `schema`, `database_url_env_var: SDC_SQLALCHEMY_URL_<STAGE>` (or `resource_key`), `if_exists: append`, `match_table_columns: true` | literal table (no EL); no change-log format. Explicit column mappings (`columnNames` / `fieldToColumnMapping`) with `paramValue: ?` are a rename: name the frame's columns after `columnName` before the sink; any other `paramValue` is SQL and stays Python. A frame column with no table column is dropped and logged (as the stage drops the field). A missing table is **created** where the stage fails: state it. The URL is not derived from the JDBC URL: set the variable. A record's own `sdc.operation.type` is **not** applied with default INSERT: a CDC-fed pipeline needs the next row |
| JDBC Producer, UPDATE / DELETE / UPSERT (or a CDC feed) | add `operation: update/delete/upsert`, `key_columns: auto`, `operation_column: <column holding sdc.operation.type>`, `strip_delete_column: true` | `auto` reads the table's primary key at run time (the table must exist and have one). Fill the operation column from each record's header, defaulting to the stage's default code. Codes: 1 insert, 2 delete by key, 3 update a matching row only (never inserts), 4 update or insert; names and I/D/U also work (`operation_codes` remaps). Any other code **fails the run** where StreamSets applies its unsupported-operation handling |
| Databricks Delta Lake | `dataframe_to_databricks`: `catalog`, `schema`, `table`, `host_env_var: SDC_DATABRICKS_HOST_<STAGE>`, `token_env_var: SDC_SECRET_<STAGE>_TOKEN`, `cluster_id: "{{ env.SDC_DATABRICKS_WAREHOUSE_<STAGE> }}"`, `mode: append`, `merge_schema: true` | literal table of at most three parts (a two-part name assumes catalog `main`: check the connection's default catalog); data drift **on** (with drift off the component fails on a new field where the stage drops it); not `hive_metastore` (no information_schema). Warehouse id from the JDBC URL's `httpPath=/sql/1.0/warehouses/<id>`; an all-purpose cluster (`httpPath=sql/protocolv1/...`) needs `resource_key` to a `databricks_sql_resource`. Inserts in batches (no file staging or COPY INTO); a column first seen holding null is created STRING; auto-create off in the stage still creates the table. Null defaults, newline replacement and trimming are not applied |
| Databricks Delta Lake, CDC | `mode: upsert`, `upsert_key_columns: [...]`, `operation_column`, `strip_delete_column: true` | key columns from `config.data.tableKeyBeans` for this table (matched without case, with or without catalog/schema; one bean without a table applies to all). A bean still holding the template placeholders `table_name` / `key_column_name` means no keys: stays Python, say why. Codes as for JDBC (2 delete, 3 update matching only, 1 and 4 merge); 5 to 8 fail the asset where StreamSets sends the record to error |
| Snowflake | `dataframe_to_snowflake`: `table`, `database`, `schema`, `warehouse`, `account_env_var: SDC_SNOWFLAKE_ACCOUNT_<STAGE>`, `user_env_var: SDC_SNOWFLAKE_USER_<STAGE>`, `password_env_var: SDC_SECRET_<STAGE>_PASSWORD` (or key-pair / token fields), `if_exists: append`, `merge_schema: true` when data drift is on | literal table without a dot and literal database, schema, warehouse. Rows go in with `write_pandas` (no Snowpipe or COPY); new columns typed from the pandas dtype, not the field type. CDC: `if_exists: upsert`, `upsert_key_columns`, `operation_column`, `strip_delete_column` (codes as above) |
| HTTP Client destination | `dataframe_to_http`: `url`, `method`, `headers`, `batch_mode`, `auth_type` | literal URL and headers; method POST or PUT; no pagination; auth NONE or BASIC (`auth_type: basic`, `auth_username_env_var` / `auth_password_env_var: SDC_SECRET_<STAGE>_USERNAME/_PASSWORD`). `batch_mode`: `per_record` unless "one request per batch" is on, then `batch_array` for `ARRAY_OBJECTS` and `ndjson` otherwise. The stage's proxy is not applied: set `HTTPS_PROXY` where the code runs. Bearer and OAuth2 exist on the component but their stage property names were never seen in an export |
| Kafka Producer | `dataframe_to_kafka`: `bootstrap_servers` (or `bootstrap_servers_env_var`), `topic` **or** `topic_column`, `key_column`, `security_protocol`, `sasl_*` | one JSON message per row. A topic expression becomes a frame column named by `topic_column` (evaluate the EL per record). No key unless you set `key_column`; PLAINTEXT unless you set the security fields. Needs `kafka-python`. Partitioner and serializer settings are not ported |
| Elasticsearch destination | `elasticsearch_asset`: `mode: index`, `elasticsearch_url_env_var: SDC_ES_URL`, `index_name`, `id_field`, `index_column`, `op_type_column`, `default_op_type`, `drop_routing_columns: true` | no security or BASIC (`username_env_var` / `password_env_var`); no parent or routing template; doc id empty or exactly `${record:value('/x')}` (`id_field: x`). A templated index is evaluated per record into a column named by `index_column` (`index_name` takes the rest). Default operation INDEX/CREATE/UPDATE/DELETE/UPDATE_WITH_DOC_AS_UPSERT -> index/create/update/delete/upsert; update, delete and upsert need a doc id. Codes: 1 create, 2 delete, 3 update, 4 upsert. `SDC_ES_URL` is the HTTP endpoint (the stage used transport port 9300); no document type |
| MongoDB destination | `mongodb_writer`: `connection_string_env_var: SDC_SECRET_<STAGE>_CONNECTION_STRING`, `database`, `collection`, `if_exists: upsert`, `upsert_key`, `operation_column`, `strip_delete_column: true`; `operation_codes: {"3": "upsert"}` when the stage's upsert option is on | no separate authentication; literal database and collection; top-level unique key. 1 and 4 upsert (`$set`), 2 delete, 3 update a match only (or upsert with the option). A record without the header, or with code 7 (replace), fails the asset where StreamSets sends it to error |
| Amazon S3 destination | `dataframe_to_s3`: `bucket`, `key: "<commonPrefix>/<partition>/<fileNamePrefix>-{run_id}[.<suffix>][.gz]"`, `format: json` or `csv`, `compression: gzip`, `endpoint_url`, `aws_region`, `aws_access_key_env_var` / `aws_secret_key_env_var` | literal bucket, prefix, file name prefix and suffix; partition template made only of `${record:value('/col')}` parts (written `{row.col}`); JSON `MULTIPLE_OBJECTS` (one object per line) or DELIMITED CSV with a header; literal http(s) endpoint. StreamSets names objects `<prefix>-<uuid>`: the run id stands in. Partition fields stay in the rows (leave `drop_routing_columns` off). Set `format` explicitly: it defaults to parquet |
| Local FS / Hadoop FS to Parquet | `dataframe_to_parquet` (`file_path` with `{run_id}`, `partition_cols`, `storage_options_env_vars`) | when Parquet output is acceptable; rolling, compression codecs and late-record handling are differences |

## Origins (the pipeline's only origin)

| Stage | Component and fields | Conditions and behaviour |
|---|---|---|
| JDBC Query Consumer | `database_query`: `query` (verbatim), `database_url_env_var: SDC_SQLALCHEMY_URL_<STAGE>` (or `resource_key`), `offset_column`, `initial_offset` | incremental mode with `${OFFSET}` **unquoted** (the component binds it as a parameter, so it cannot sit inside a quoted literal), a plain column name, a non-empty initial offset, no other EL (`${...}` or `#{...}`) in the query, record type LIST_MAP or MAP, no event lanes. `max(offset_column)` of the rows read is stored. Full mode without `${OFFSET}`: the query as is, no offset fields. Full mode **with** `${OFFSET}` has no meaning: Python. One run is one query: schedule at the stage's query interval |
| Elasticsearch origin | `elasticsearch_reader`: `index_name`, `host`, `query`, `query_mode`, `offset_field`, `offset_type`, `initial_offset`, `page_size` (`username_env_var` / `password_env_var` for BASIC) | incremental; no security or BASIC (not AWS SigV4); top-level offset field; non-empty initial offset; no event lanes. `query_mode: filter` when `${OFFSET}` appears once, in `{"range": {<field>: {"gt": ${OFFSET}}}}` that is the whole query or one clause of a bool `must` / `filter` (pass the query without that clause). `substitute` for other shapes whose top-level keys are only `query` and `sort` and whose sort is ascending on the offset field. `offset_type` number, date or string from the initial offset. `_id` / `_score` columns come back: drop them. Only the first URI |
| MongoDB origin | `mongodb_reader`: `connection_string_env_var: SDC_SECRET_<STAGE>_CONNECTION_STRING`, `database`, `collection`, `offset_field`, `offset_type: objectid / string / date`, `initial_offset`, `page_size` (the stage's batch size) | no separate authentication; connection string from the environment (not a pipeline parameter); literal database, collection and field; no event lanes. OBJECTID and DATE: pass the stage's initial date (`yyyy-MM-dd HH:mm:ss`, UTC) as ISO 8601 `YYYY-MM-DDTHH:MM:SSZ`; the reader builds the same ObjectId StreamSets does (epoch seconds as 4 bytes, then 8 zero bytes). STRING: as written, compared as strings. Capped-collection tailing and read preference are not ported |

## CDC origins

Every CDC monitor is a sensor (start it `default_status: STOPPED`) that reads the change log from a stored position each tick and launches a job whose first asset is `cdc_events_to_dataframe`. Shape becomes **polling** (micro-batches), so the owner still decides lag and ordering.

| Stage | Sensor | Carry over |
|---|---|---|
| MySQL Binary Log (`MysqlDSource`) | `mysql_cdc_monitor` | `table_patterns` (Include Tables), `ignore_table_patterns`, `server_id`, `databases`, `max_events_per_tick` (max batch size), `position_mode: binlog` or `gtid`, `initial_offset` (`file:position` or a GTID set) or `on_first_run`, `batch_transport: parquet` to keep Decimal and datetime types, `job_name` |
| PostgreSQL CDC | `postgres_cdc_monitor` (pgoutput) | `slot_name`, `publication_name` (created if missing; needs REPLICATION and table ownership), `schema` / `schema_names`, `table_patterns` |
| Oracle CDC | `oracle_cdc_monitor` (LogMiner) | `service_name` or `sid`, `schema_name`, `table_patterns`, `on_first_run` |
| SQL Server CDC | `sqlserver_cdc_monitor` (native CDC tables) | `database` / `databases`, `table_patterns` (`schema.table`), `on_first_run` |

- **First run.** `on_first_run` defaults to `start_now`: history is skipped. At cutover set the start position to where Data Collector stopped (MySQL `initial_offset: <binlog file>:<position>` from its last committed offset), or run a one-time full load first. Never leave the default silently.
- **Row shape changes.** `cdc_events_to_dataframe` emits one row per change: the row image (after; before for a delete), then `_cdc_op` (`insert` / `update` / `delete`), then the `metadata_columns` you ask for (`table`, `schema`, `log_file`, `log_pos`, `lsn`, `scn`). Set `metadata_prefix: _sdc_` and `on_metadata_collision: fail` so a source column named `table` keeps its value. StreamSets' record (`/Type /Table /Data /OldData`, header `sdc.operation.type` 1/2/3) is not reproduced: rewrite the processors that read it, and say an update's before image is gone.
- **Applying changes.** Straight to a table: `dataframe_to_table` with `operation_column: _cdc_op`, `key_columns: auto` (names are accepted codes). Use `tables:` to give each target table its own `cdc_events_to_dataframe` asset when columns differ.
- The full edition adopted only the MySQL route (tested with a monitor-shaped batch, not a live server). PostgreSQL, Oracle and SQL Server monitors are newer than its tests: mark their use *inferred* until run against the customer's database.

## File movers and loaders

`object_store_copy_asset` is the general file mover and file-to-table loader (S3, ADLS, GCS, SFTP, FTP, local, HTTP source). It fits a pipeline that moves files without touching their records:

| Pipeline | Fields |
|---|---|
| S3 / Directory / SFTP origin -> a destination of the same files (whole-file transfer, or format conversion only) | `source_url`, `dest_url`, `wildcard` (the origin's glob), `recursive`, `source_format` / `dest_format`, `mode: sync` to skip files already copied |
| S3 / Directory origin -> JDBC Producer, no processors (or only column renames) | `dest_table`, `table_url_env_var` or `table_resource_key`, `table_if_exists: append` (or `upsert` with `table_upsert_keys` for an idempotent reload), `table_load_method: insert` (`redshift_copy` for Redshift from `s3://`), `source_format`, `header_row`, `csv_delimiter`, `json_lines`, `table_column_mapping` |
| Post-processing (archive or delete after reading) | `after_transfer: archive` with `archive_url`, or `delete` (runs once every file was copied) |
| Create a directory (an executor that only prepares a folder) | `operation: create_directory`, `dest_url` |

Differences to state: it has no per-record error routing (a bad file fails the run), no `(LastModified, key)` offset (use `after_transfer`, `mode: sync`, or `modified_after` with a run-time value), and events (`new-file`, `finished-file`) are not emitted. A pipeline with record processing between origin and destination keeps the Python asset plus a sink.

## Record processing as pipeline steps

Flat records with the same fields, processors that work column by column, and no error lane or header attribute read later: the processors can be steps of `polars_pipeline` or `pandas_pipeline` instead of Python. `warehouse_pipeline` takes the same steps and runs them as SQL when every origin and destination is a table in one SQL database. The steps marked * need `dagster-community-components` 0.10.307 or later; read the README for the exact fields. A DataFrame has every column on every row, so a pipeline that depends on a field being absent stays Python.

**Every step visible.** `step_previews: true` shows, per step, the rows after every operation, the columns added and removed, and a few sample rows, in the asset's `<engine>/step_previews` metadata. The rows are stored in Dagster: set `step_preview_rows: 0` when the data is personal or confidential, and tell the user which you chose. `step_execution: op_per_step` gives every top-level step its own box, log and retries, and re-execution from the one that failed. `step_execution: asset_per_step` goes further: every top-level step is an asset of its own, `<asset_name>_steps/<step>`, so the asset graph shows the whole flow and one step can be materialized again from what the others stored; select it all with `+key:"<asset_name>"`. Leave both out unless the user wants that. Name each step after the stage it comes from, and use `label:` on an operation for the same reason. Both options need `dagster-community-components` 0.10.316 in `pandas_pipeline` and `polars_pipeline`, and 0.10.319 in the others. There the data stays in the warehouse or Spark: a step hands on its query, not its rows.

| Stage | Step | Differences to state |
|---|---|---|
| Expression Evaluator, Field Renamer, Field Remover, Field Type Converter | `with_columns`, `rename`, `select` / `drop`, `cast` | expressions are SQL, not StreamSets EL |
| Stream Selector | one step with `filter` per lane, one sink each; `default` = every other predicate `coalesce(<predicate>, false)` is false | a record goes to every lane it matches, so do not exclude the earlier lanes |
| List Pivot (Data Collector), Pivot on an array (Transformer) | `flatten`* (`column`, `fields: {out: path}`, `keep_empty`) | an empty or null list keeps one null row unless `keep_empty: false`: compare with the stage; the column stays in place instead of moving to the end |
| JSON Parser, Data Parser (JSON) | `parse`* (`column`, `fields: {out: path}`) | text that is not JSON gives null, where the stage sends the record to error: add an `assert` when that matters |
| JSON Generator | `stringify`* | key order and number format |
| Preconditions, Required Fields | `assert`* with `on_failure: record`, then one sink filtered on `_is_error` for the error records and one on NOT `_is_error`; `on_failure: fail` for On Record Error = Stop Pipeline | a null condition fails the check unless `ignore_nulls: true` |
| Record numbering, rank, previous or next record, running totals (Transformer, or a script that does this) | `window`*, `surrogate_key`* | `order_by` makes the numbers repeatable, where Spark's `monotonically_increasing_id()` leaves gaps; an aggregate covers the whole partition unless `rows_between` is set |
| Insert, update and delete by a condition on the row, into one table | `alter_row`*, then a `table` sink with `match: [<keys>]` and `row_action_column: _row_action` | an update or delete with no match, or an insert of an existing key, is skipped and not an error. For `sdc.operation.type` codes keep `dataframe_to_table` with `operation_column` ([Sinks](#sinks-the-pipelines-only-destination)) |

## Hive drift sync and XML

- **Hive Metadata + Hadoop FS + Hive Metastore (+ Hive Query executor), one literal table:** `hive_table_sync` (creates the EXTERNAL Parquet table, adds columns and partitions from the typed frame) -> `dataframe_to_parquet` (WebHDFS, `{row.<col>}` partition directories, `file_path` ending `sdc-{run_id}.parquet`) -> `hive_query_asset` (`hql: INVALIDATE METADATA ...`). Files become Parquet. A table named per record, partitions from expressions, or another executor query: object storage or the warehouse, decided with the owner.
- **XML Flattener feeding a sink:** `xml_parser` with `flatten_leaves: true` (the old name `streamsets_flatten` is a deprecated alias), `flatten_style: xml_flattener`, `flatten_record_delimiter`, `flatten_ignore_attributes`, `flatten_on_error` from On Record Error (STOP_PIPELINE -> `fail`, TO_ERROR / DISCARD -> `drop`; a dropped document is not counted as an error record). Only for a top-level source field with the original fields kept and no output field; a flattener mid-pipeline stays Python.

## Orchestration around pipelines

| StreamSets | Component |
|---|---|
| Notifications (`notifyOnStates`, email, webhooks) | `event_automation`: `when: [{type: run_status, status: FAILURE, job_name: ...}]`, `then:` an email, Slack or webhook action; or Dagster+ alert policies |
| A job started when another finishes (sequence, orchestration pipeline) | asset dependencies between the rewritten pipelines first; across code locations or for jobs, `event_automation` `run_status` (SUCCESS) with a launch-job action |
| A Control Hub job left in StreamSets | `streamsets_workspace` (`action: noop / start`, `require_active`, `polling_sensor`); without Control Hub `streamsets_engine` (`action: noop / start / stop`, `require_running`, `expose_metrics`) |
| A job template run with several parameter sets | static partitions (one per parameter set) on the asset, or `task_graph_job` / `python_callable_job` with `partition_type` and `partition_values` when the work is a job, not an asset |
| Expression evaluation in a DataFrame (Transformer, or a linear Data Collector pipeline of column-wise stages) | `polars_pipeline`: see [Record processing as pipeline steps](#record-processing-as-pipeline-steps); `pyspark_pipeline` when Spark semantics matter |
| A scripting evaluator kept as a script | `script_evaluator` (`language`, `mode`, `script`, `init_script`, `destroy_script`, `user_params`, `state_path`, `on_script_error`); `language: groovy` shells out to a system `groovy` |

## Deprecated, do not use

`s3_to_database_asset`, `adls_to_database_asset` and the other `*_to_database_asset` file loaders, and `cloud_storage_copy_asset`: use `object_store_copy_asset`. The full edition's older notes point S3-to-table pipelines at `S3ToDatabaseAssetComponent` with `s3_monitor`; that advice is superseded.
