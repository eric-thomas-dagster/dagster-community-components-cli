# Open asks for the components repo (gaps only)

Re-checked against `dagster-community-components` **0.10.232** for the open items and the adoption sections; the older sections below were checked against **0.10.216** (released wheel, `~/airflow-eval-scratch/venvs/reg216`; the field diff 0.10.210 to 0.10.216 shows no change to any class the converter emits and the suite passes on it (211 passed, 41 skipped); field diff only, the behaviours were not re-run). Every line says **read** (checked in that package's `component.py`) or **run** (executed). Nothing below was run against a real Data Collector with 0.10.207: the engine-verified evidence is in `component-wishlist.md`. Components share no helpers, so each ask is per component.

## Re-checked against 0.10.210

Nothing open to re-check. **Run** (field diff of every exported class, 0.10.209 against 0.10.210; the 0.10.207 to 0.10.209 diff was the same): no change to `PolarsPipelineComponent`, `DataframeToTableComponent`, `StreamSetsEngineComponent` or any other class the converter emits for StreamSets, so the closed items below are unaffected (field-level only; the behaviours were not re-run). No converter workaround for StreamSets becomes removable from this release. The diff shows no change to `PolarsPipelineComponent`, `DataframeToTableComponent`, `StreamSetsEngineComponent` or `StreamSetsWorkspaceComponent`.

## Adopted from 0.10.230 (templates PR #167)

- `automation_condition_applicator` `preset` rules with `allow_selection`: ADOPTED. A downstream pipeline (it reads what another converted pipeline writes) was `automation_condition=dg.AutomationCondition.eager()` in the generated Python; it is now a rule `{selection: 'key:"<asset>"', preset: eager, allow_selection: 'key:"<upstream>" or ...'}` in `defs/streamsets_automation/defs.yaml`, and `definitions.py` uses `defs_with_automation_rules`. This fixes a real gap, not only a style point: a downstream pipeline that also reads an external input (a lineage spec nothing materializes) was never requested by bare `eager()`. **Run** (`tests/test_dagster_automation.py`, a generated two-pipeline project where the downstream also reads an external table): one materialization of the upstream requests the downstream once with the rule, and zero times with the old bare `eager()` on the same graph. Generated projects with such a rule pin `dagster-community-components>=0.10.230`; the skill's dev extra pins `>=0.10.230`. The multi-document `defs.yaml` fix (same PR) is not needed here: the converter writes the rules in their own `defs.yaml`.

## Adopted from 0.10.232 (templates PRs #196, #204: the C and H asks filed 2026-12-14)

All seven asks below were answered in 0.10.232. The converter now emits them; generated projects that use them pin `dagster-community-components>=0.10.232`, and so does the skill's dev extra.

- **C1 to C4, MySQL Binary Log origin: ADOPTED.** `MysqlDSource` is no longer a stub. It becomes two components in one `defs.yaml`: `cdc_events_to_dataframe` (the changes asset, metadata columns `table`, `schema`, `log_file`, `log_pos`), and `mysql_cdc_monitor`, which is generated STOPPED with `op_name` set to that asset and `job_name` set to a generated job that selects the changes asset and the pipeline. The stage's settings cross over as follows: Include Tables becomes `databases` + `table_patterns`; Ignore Tables becomes `ignore_table_patterns` (C3); Initial Offset becomes `initial_offset` (C2); Start from Beginning becomes `on_first_run: from_beginning`; max batch size becomes `max_events_per_tick`. With no Include Tables, an env-backed `database` is used. The record graph receives each change in the stage's record shape: `/Type`, `/Table`, `/Database`, `/BinLogFilename`, `/BinLogPosition`, `/Data` or `/OldData`, and `sdc.operation.type` 1/2/3 (`rt.cdc_frame_origin`). The parquet transport (C4) is offered in the caveat, not set: it needs a `batch_path` that both the sensor and the run can read. The cutover checklist tells the user to set `initial_offset` to the Data Collector's last committed offset. **Run** (`tests/test_registry_0_10_232_routes.py`): a monitor-shaped batch (2 inserts, an update, a delete) run through the generated job leaves `orders` = `[(1, 'paid')]`. The generated sensor is STOPPED and targets that job. **Not run**: against a real MySQL binlog; `mysql_cdc_monitor` is `unverified` in the manifest.
- **H1 to H3, Hive drift synchronization: ADOPTED for a literal table.** When Hive Metadata names one table (a literal, or a lone `${PARAM}`), and its partitions take their values from same-named record fields, three components replace Hive Metadata + Hadoop FS + Hive Metastore (+ a Hive Query executor running `INVALIDATE METADATA`):
  - `hive_table_sync` (H2) receives the typed frame. It creates the EXTERNAL Parquet table, adds new columns and registers new partitions.
  - `dataframe_to_parquet` (H1) writes `${SDC_WEBHDFS_URL_<STAGE>}<table location>/<col>={row.<col>}/sdc.parquet`.
  - `hive_query_asset` (H3, impyla) runs `INVALIDATE METADATA <db>.<table>` after the write.

  **Run**: the drift sample with a literal table and a `dt` partition, SQLite in and a local directory standing in for WebHDFS, with a faked HiveServer2. The DDL is `CREATE EXTERNAL TABLE ... (id BIGINT, city STRING) PARTITIONED BY (dt STRING) STORED AS PARQUET` plus one `ADD IF NOT EXISTS PARTITION` per value, and one file is written per `dt` directory. The committed sample names its table per record (`${record:attribute('jdbc.tables')}`), so it keeps its four stubs, and each stub now gives that reason. **Not run**: against Hive, Impala or HDFS.

## Open

Nothing open on the registry side. R1 to R4 below are answered on templates main, after 0.10.233 and in no release yet (next: 0.10.234). The converter has not adopted them yet: writing `{run_id}` into the Hadoop FS parquet path (R4) and `api_version` straight in YAML (R1) both need a gate on 0.10.234.

## Done on templates main (found adopting 0.10.232 and by the rewrite-route trials)

| # | Component | Answer | Released? | Converter change once released |
|---|---|---|---|---|
| R1 | `salesforce_ingestion`, `salesforce_resource`, `salesforce_record_sensor` | A before-validator turns a numeric `api_version` (what `"43.0"` becomes after Dagster's YAML rendering) back into `"43.0"` / `"v43.0"`. `salesforce_ingestion` in templates #229, the resource and the sensor in #239 | unreleased | YAML `api_version` on the `auth_mode: soap` route needs no workaround (gate on 0.10.234) |
| R2 | `cdc_events_to_dataframe` | (a) integer columns with NULLs stay nullable `Int64` (#229). (b) `metadata_prefix` (default `""`) and `on_metadata_collision: warn \| fail \| keep_source` (default `warn`, which logs and keeps the old overwrite) (#239). A per-table output is not built: filter on the `table` column downstream | unreleased | Write `metadata_prefix: _sdc_` (or `on_metadata_collision: fail`) when the source table has a column named like a metadata column |
| R3 | registry manifest | `VALIDATION.md` documents every level in use, including `infra` and `unverified` (#228) | docs only (no release needed) | none |
| R4 | `dataframe_to_parquet` | `{run_id}` in `file_path` is filled with the run id on every run, partitioned or not (#239; it was a bug) | unreleased | Hadoop FS destinations write `.../sdc-{run_id}.parquet` instead of a fixed `sdc.parquet`, so each run adds a file as the Data Collector did; the "each run replaces it" warning goes |

The original ask rows, kept for the history:

| # | Component | Ask | Evidence |
|---|---|---|---|
| R4 | `dataframe_to_parquet` | Fill `{run_id}` in `file_path`. The placeholder check accepts it, but the path is never formatted with it outside a partitioned run, so a file named literally `sdc-{run_id}.parquet` is written and overwritten every run. | **Run** while adopting H1. The converter writes a fixed `sdc.parquet` and warns that each run replaces it, where the Hadoop FS destination added a file per batch. This is a real loss for an incremental source until the placeholder is filled. |

### Found by the rewrite-route trials (2026-12-14, against 0.10.231 and 0.10.232)

Five rewrites written blind from their generated prompts used these components and hit these problems (`reference/rewrite-route.md`, "Five more pipelines").

| # | Component | Ask | Evidence |
|---|---|---|---|
| R1 | `salesforce_resource` (and every component with a version-like string field) | Accept `api_version: "43.0"` in YAML. Today the dg template resolver renders the quoted string through Jinja's native types, so it arrives as the float 43.0 and validation fails. The component's own docstring example (`"58.0"`) fails the same way. A `field_validator(mode="before")` that turns a number into a string would fix it. | The Salesforce rewrite had to construct the resource class in Python instead of YAML. The converter's `auth_mode: soap` YAML route is exposed to the same failure (not yet reproduced on the converter side). |
| R2 | `cdc_events_to_dataframe` | (a) A per-table output, or nullable dtypes (`Int64`). Today it unions every table in a batch into one frame, so an integer column that is NULL in one row, or missing from another table, becomes float; a column that is null in all of one table's rows is dropped for that table. (b) Prefix metadata columns, or fail on a collision: a metadata column named `table` overwrites a source column of the same name. | Confirmed with a probe in the MySQL CDC rewrite. A CDC apply then auto-creates FLOAT columns for integer keys. |
| R3 | registry manifest | Use only the documented tier names. `mysql_cdc_monitor` carries `unverified` and `http_file_download_asset` carries `infra`; neither is in the tier table. | Two trials could not say what tier they were adopting. |

## Closed: the 0.10.228 asks (resolved in 0.10.229, templates #162)

Both asks filed after 0.10.228 were resolved in 0.10.229 (templates #162) and are adopted:

- `dataframe_to_snowflake` `merge_schema`: **read** (installed 0.10.229): the column lookup, and the upsert's table-exists check, now filter `TABLE_SCHEMA = CURRENT_SCHEMA() AND TABLE_CATALOG = CURRENT_DATABASE()`; **run**: `tests/test_registry_0_10_228_routes.py` asserts the filter in the statement the component sends. Nothing to change in the converter beyond the pin. Still true and not an ask: added columns are typed from the pandas dtype, where StreamSets uses the field type.
- `xml_parser` `flatten_on_error: keep | drop | fail`: ADOPTED. The converter maps the XML Flattener's On Record Error: Stop Pipeline to `fail`, To Error and Discard to `drop` (the record leaves the flow, as in StreamSets; xml_parser logs it rather than counting it in the run's error stats). **Run**: with `drop`, rows equal the record runtime's on documents that do not parse or lack the record delimiter; with `fail` the run fails. The "bad document becomes an empty row" caveat is gone.


## Adopted from 0.10.228 (templates PR #155; the five asks filed after 0.10.227)

Every item **run** in `tests/test_registry_0_10_228_routes.py` against sqlite or fakes (none against the real service or a Data Collector). Generated projects that use any registry route pin `dagster-community-components>=0.10.228`.

- `dataframe_to_table` `key_columns: auto` + `operation_column` (the 0.10.227 hand edit): ADOPTED. A JDBC Producer with default operation UPDATE / DELETE / UPSERT writes `key_columns: auto` (the table's primary key, read at run time as the JDBC Producer does), `operation_column: __sdc_operation_type` with the stage's default code for records without the header, and `strip_delete_column`; no `SET_PRIMARY_KEY` edit. `match_table_columns` now filters updates too. Default operation INSERT keeps the plain insert path (it creates a missing table and needs no primary key), so a record's own header is not applied there; the caveat says so.
- `dataframe_to_snowflake` `merge_schema`: ADOPTED. A Snowflake destination with data drift on runs as the component with `merge_schema: true` (the lookup became schema-filtered in 0.10.229, above).
- `dataframe_to_s3` `compression` and `endpoint_url`: ADOPTED (gzip, the key gets `.gz`; a literal http(s) endpoint). `drop_routing_columns`: NOT ADOPTED, and the 0.10.227 ask was a mistake: StreamSets writes each record whole, partition fields included, so leaving them in the rows is the matching output.
- `elasticsearch_asset` `username_env_var` / `password_env_var`: ADOPTED for BASIC security (`SDC_SECRET_<STAGE>_USERNAME/_PASSWORD`); AWS SigV4 stays in the record graph.
- `xml_parser` `flatten_style: xml_flattener`, `flatten_record_delimiter`, `flatten_ignore_attributes`: ADOPTED where the flattener feeds the split destination directly, with a top-level source field, original fields kept and no output field: an `xml_parser` asset between the record graph and the sink. Names and values equal `rt.xml_flatten` on plain, namespaced, attribute-free and record-delimited documents. A flattener elsewhere in the pipeline, or before a sink whose frame columns read the record (an Elasticsearch index template), stays in the record graph.


## Adopted from 0.10.227 (templates PRs #135, #138, #141, #144, #146, #147, #148)

The skill's dev extra pins `dagster-community-components>=0.10.227`; the "skip if the field is missing" guards (`tests/registry_features.py`) are gone. Every item **run** in `tests/test_registry_0_10_227_routes.py` or `tests/test_registry_pr135_routes.py` against fakes (none against the real service or a Data Collector).

- `dataframe_to_databricks` CDC (#138): ADOPTED. A CDC Delta Lake destination with a key bean per table runs as `mode: upsert`, `upsert_key_columns`, `operation_column: __sdc_operation_type` (the record header, default 1), `strip_delete_column: true`. A table without keys or with placeholder keys stays on `rt.delta_target`.
- `elasticsearch_reader` basic auth, `query_mode: substitute`, `offset_type` (#141) and raw `initial_offset` (#148): ADOPTED. BASIC security uses `SDC_SECRET_<STAGE>_USERNAME/_PASSWORD`; a query that is not a `range`/`gt` filter uses substitute mode (an unquoted `${OFFSET}` becomes a JSON string the reader replaces); the leading-space workaround is gone. AWS SigV4 and full mode stay on the record graph.
- `mongodb_reader` `objectid` with an ISO date (#141) and raw `initial_offset` (#148): ADOPTED. OBJECTID now passes the ISO date instead of a hex; STRING offsets that look like numbers (`1e3`) are routed and reach the reader as written.
- `aws_s3_resource` loads without dagster-aws (#141): ADOPTED (the `addressing_style` guard is gone; the project loads with dagster_aws hidden).
- `sql_url_resource` `no_parameters` (#144): ADOPTED. JDBC Query executor and JDBC Lookup run on `execute()`; a `LIKE 'a%'` reaches the driver as written.
- `database_query` `offset_column` + `initial_offset` (#144): ADOPTED. A JDBC Query Consumer (was a stub) in incremental mode with an unquoted `${OFFSET}` and a plain offset column runs as the component; full mode and other shapes keep a stub with the reason.
- `dataframe_to_table` `operation` + `key_columns` (#138): PARTLY ADOPTED in 0.10.227 (key set by hand); completed with 0.10.228, see above.
- `dataframe_to_snowflake` CDC (#138): PARTLY ADOPTED in 0.10.227 (drift off only); drift added with 0.10.228, see above. `mongodb_writer` CDC (#138): ADOPTED (`upsert_key` from the unique key field; a record without the operation header fails the asset).
- `elasticsearch_asset` `index_column`, `op_type_column`, `default_op_type`, `drop_routing_columns` (#147): ADOPTED for an index template or a literal index and a doc id that is a simple `${record:value('/x')}`; security, parent/routing templates and computed ids stay on the record graph.
- `dataframe_to_s3` literal `bucket` and `{row.<column>}` keys (#146): PARTLY ADOPTED: only partition templates made of record fields, no compression, no custom endpoint. The S3 destination property names were taken from the StreamSets documentation, not from an exported pipeline. Compression and a custom endpoint were added with 0.10.228, see above.
- `salesforce_resource` `auth_mode: soap` (#141): ADOPTED. The Salesforce origin logs in with username + password + security token through SOAP (domain from the auth endpoint) and queries with the session id as Bearer; `simple-salesforce` is no longer a dependency.
- `xml_parser` `streamsets_flatten` (#147): LEFT in 0.10.227 (different names); adopted with 0.10.228's `flatten_style: xml_flattener`, see above.


## Resolved in templates PR #135 (released as 0.10.227; generated projects using these routes pin `dagster-community-components>=0.10.227`)

Checked against templates main (commit 8c24f09, installed from git into the skill's venv); Now released; the skill's tests install 0.10.227 and run these routes without skips.

- `dataframe_to_databricks`: **run** (fake `databricks.sql` answering information_schema): rows are inserted by column name; `merge_schema` (default true) adds the DataFrame's missing columns with `ALTER TABLE ... ADD COLUMNS` on append and upsert (false raises); `append` creates the table on its first write. ADOPTED: a Delta Lake destination that is the only destination, writes one literal table, has data drift on and CDC off runs as the component (`mode: append`, `merge_schema: true`, `tests/test_registry_pr135_routes.py`). Still on `rt.delta_target`, each with its reason in the caveat: CDC (no `sdc.operation.type` mapping; `delete_column` is still written into the target, so it fails against a table StreamSets created), a table expression (one table per instance), drift off (`merge_schema: false` fails where the stage path drops the field), `hive_metastore` (the component looks tables up in information_schema). **Done on main, unreleased (templates PR #138)**: `operation_column` + `operation_codes` (defaults 1=insert, 2=delete, 3=update, 4=upsert, as StreamSets `sdc.operation.type`) and `strip_delete_column` (read; not adopted: the CDC route needs the op code as a frame column and a per-table key, so CDC stays on `rt.delta_target` in this PR); the 3 fixture stages use table expressions, so they stay Python.
- `aws_s3_resource` `addressing_style` (auto, path, virtual): **run** (fake boto3 session: endpoint and `Config(s3={"addressing_style": "path"})` reach boto3). ADOPTED: the S3 origin's client comes from the resource (`rt.s3_client`), path-style for a custom endpoint or `usePathAddressModel`; generated projects depend on `dagster-aws` and `boto3` instead of `fsspec`/`s3fs`. The MinIO parity case predates the move and still lists objects through fsspec on the host side.
- `mongodb_reader` `offset_type` (auto, number, string, objectid, date; ObjectId stored as hex, dates as ISO 8601): **run** (mongomock). ADOPTED: a MongoDB origin that is the only origin, with no separate authentication, a connection string from the environment and no event lane, runs as the reader; OBJECTID's initial date becomes the ObjectId hex StreamSets builds, DATE becomes ISO 8601 UTC. The registry-stages snapshot moved MongoDB origin from 0 to 1 registry component.
- `mongodb_reader`, `elasticsearch_reader` numeric `initial_offset`: **run**: partly. A quoted numeric string now works, so the converter dropped the `" 1"` workaround for every offset that survives Dagster's templating; see the open item above for the ones that do not.

Not asks (checked): sinks do not need a way to drop `__attr_*` columns, an explicit `drop` op before the sink does it; `route` and `with_columns.python_expressions` exist. `python_expressions` is evaluated with only `pl`, `datetime`, `timezone`, `date`, `timedelta` in scope and no builtins, so the converter inlines runtime parameters as literals (a `SDC_PARAM_*` override at run time does not reach those literals). `pandas_pipeline` has no `route` (read); not asked for, because `polars_pipeline` covers it.

See `component-coverage.md` for the per-stage table (what is a component, what stays Python, and why).

## Closed in 0.10.206 (re-verified; ADOPTED where marked)

- Old #1 JDBC Multitable table patterns: ANSWERED by documentation, not by a new field. **Read**: `sling_replication_asset` README documents Sling's native wildcard streams (`public.*`, `'!public.scratch_tmp'` exclusion, per-stream `update_key`, one Dagster asset per matched table, and each table's own `incremental_watermark` metadata with `emit_incremental_watermarks`), and `sql_to_database_asset` README states it is one table per instance and points to that route. Not run (needs the Sling binary and a database), so whether it matches the StreamSets offset-per-table semantics is unproven.
- Old #2 `dataframe_to_table`: **read**: `match_table_columns: true` reflects the destination table's columns and writes only DataFrame columns that exist there, logging the dropped ones (like a JDBC Producer). ADOPTED and RUN on sqlite: a JDBC Producer destination in `--dataframe-route` is `dataframe_to_table` with `match_table_columns: true` (`tests/test_dataframe_route.py`). Not run against a real database server.
- Old #3 `polars_pipeline` Field Mapper: ADOPTED in `components_plan._mapper_ops` for FIELD_NAMES (`name_expression`) and string FIELD_VALUES (`bulk_python_expressions`), RUN in `tests/test_dataframe_wiring.py`; conditions and aggregations stay record-wise. Evidence: **run** (polars 2.2.0, `_apply_op`): `with_columns` with `bulk_python_expressions: ["pl.col(pl.String).str.to_uppercase()"]` uppercased every string column keeping each name, and `rename` with `name_expression: "name.lower()"` renamed every column (`['name', 'v', 'tag']`). The namespace has `pl`, `cs` (`polars.selectors`), `datetime`, `timezone`, `date`, `timedelta`.
- Old #4 `polars_pipeline` `route`: **run** (`_apply_op`): a row whose predicate is NULL (`V > 2` with `V` null) now lands in the `default` lane (the default is built as `NOT COALESCE((p), FALSE)`), not in no lane. ADOPTED: the converter's `.fill_null(False)` wrapper is removed (RUN: NULL rows land in the default lane, in one and in two lanes); the `__lane_<i>` boolean columns stay because route predicates are polars-SQL.

Still NOT CHECKABLE here: nothing above was run against a real Data Collector with 0.10.206; the engine-verified evidence stays in `component-wishlist.md`. The `data_masking` hash xfail note below is unchanged and not re-checked.

## Closed in 0.10.200 (read, listed once; not re-run in 0.10.206)

- `data_masking` `method: hash`: `streamsets_field_bytes` hashes native little-endian widths (the old 1.1 ask). Reading it is not the same as comparing against the engine: re-run `tests/test_sdc_registry_crypto_parity.py::test_field_hasher_hashes_native_bytes_and_the_registry_masker_does_not` against a Data Collector before dropping the xfail.
- `dataframe_to_kafka`: `partition_strategy` and `partition_column` exist.
- `polars_pipeline` sinks: `ndjson` is accepted.
- `script_evaluator`: `language: groovy` shells out to a system `groovy`. The skill still runs Groovy through its own JVM runner; adopting the component is a separate decision.
- `streamsets_engine` and `streamsets_workspace` import from `dagster_community_components` (both read, not run against a live engine).

## Generic option names (templates PR #256, unreleased: next is 0.10.234)

Three options were named after StreamSets and now have generic names; the old names stay as deprecated aliases: `xml_parser` `streamsets_tree_column` -> `tree_column`, `streamsets_flatten` -> `flatten_leaves`; `dataframe_flatten_nested_columns` `streamsets_list_index_naming: true` -> `list_index_style: l_prefix`. The converter writes `flatten_leaves` once `REGISTRY_RELEASED` in `convert.py` is raised to 0.10.234 (and then pins that release); until then it writes the released `streamsets_flatten`. **Run**: `tests/test_registry_0_10_228_routes.py::test_xml_parser_option_name_follows_the_released_registry`. The converter does not write the other two options.
