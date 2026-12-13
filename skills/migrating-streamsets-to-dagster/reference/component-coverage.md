# Component coverage: what becomes a registry component, what stays Python

Measured with `dagster-community-components` **0.10.206**. What the `--dataframe-route` now emits (`rename.name_expression`, `with_columns.bulk_python_expressions`, `route` without a null workaround, `dataframe_to_table` with `match_table_columns`) was RUN against 0.10.206 (`tests/test_dataframe_wiring.py`, `tests/test_dataframe_route.py`). Other field lists are `model_fields` read from the installed classes ("read"), as measured with 0.10.200. Two components could not be instantiated in that venv because optional packages are missing (`s3_to_database_asset` needs `boto3`, `salesforce_ingestion` needs `dlt`); their fields were not read and are marked so. Nothing was run against a Data Collector or the systems the stages name.

## What is measured, and on what

The only corpus in this repository is `tests/fixtures/sdc`: the six public sample pipelines (Apache 2.0), 37 stages. The 27 public exports and 14 trial exports mentioned in `corpus-results.md` are not in the repository and were not re-run, so their numbers are cited from that file, not re-measured. Six pipelines are a sample, not an estate.

A stage ends in one of three emissions: run by a registry component (a `defs.yaml` asset), a call into the generated record graph (`runtime.py`, plain Python, including hand-written overrides), or a loud stub (`SDC-CAVEAT`).

| Emission (default route, Data Collector pipelines) | Stages | Share |
|---|---|---|
| Registry component | 0 | 0.0% |
| Record-graph Python | 32 | 86.5% |
| Loud stub | 5 | 13.5% |
| **Total** | **37** | |

Before and after this change: identical, no emission changed (see "Why nothing was upgraded"). New: `migration_manifest.json` `pipelines.<title>.coverage` (`stages`, `component`, `python`, `stub`, `component_share`) and a "Component coverage per pipeline" table in `MIGRATION.md`. The share is components over stages: use of registry components, not how much was translated. Today a Data Collector pipeline scores above 0% only when its one destination is an HTTP Client or Kafka Producer with static settings (`_split_sink`: one stage is a component and the rest stay in the record graph, so a two-stage pipeline scores 50%), and a Transformer pipeline on `--dataframe-route` or the components route scores 100% when every stage maps to a `polars_pipeline` step (none of the six fixtures is one; the trial-export figures in `corpus-results.md`: 1 of 4 Transformer pipelines).

## Per-construct table

Counts are stages in the six fixtures. "Maps to ops" is `components_plan.stage_ops`, which plans only (nothing is generated from it).

| Construct (stage class) | Count | Emission today | Registry component (fields read) | Gap |
|---|---|---|---|---|
| `ExpressionDProcessor` | 6 | Python | `polars_pipeline`: `source`, `operations`, `steps`, `sinks` (ops `with_columns`, `filter`, `sql` ...) | Column-wise field expressions and constant/same-segment header attributes map to `with_columns.python_expressions` (planned, and emitted by `--dataframe-route` for linear pipelines); expressions reading origin/event attributes or with preconditions do not |
| `FieldMapperDProcessor` | 4 | Python | `polars_pipeline` (`with_columns`, `rename`) | No op applies an expression to every column or renames by an expression (open ask #3) |
| `SelectorDProcessor` (Stream Selector) | 3 | Python | `polars_pipeline` (one `filter` step per lane) | `route` exists; maps only when predicates are column-wise (all 3 fixture Selectors read origin/event attributes, so none maps). Planned, not emitted |
| `FieldFilterDProcessor` (Field Remover) | 2 | Python | `polars_pipeline` `select` / `drop` (the plan maps both of these) | Maps to ops for top-level fields, but the pipeline that holds it is not a DataFrame pipeline (record graph), so it is not emitted |
| `FieldFlattenerDProcessor` | 2 | Python | none found | flatten ops with the StreamSets naming |
| `GroovyDProcessor`, `JavaScriptDProcessor`, `JythonDProcessor` | 1 Groovy | Python (JVM Groovy; JS transpiled to Python; Jython under CPython) | `script_evaluator`: `language`, `mode`, `script`, `init_script`, `destroy_script`, `user_params`, `state_path`, `on_script_error`, `timeout_seconds` | `language: groovy` shells out to a system `groovy` (as the converter's own runner does); adopting it is a separate decision. Record-level scripts have no DataFrame form |
| `AmazonS3DSource` | 2 | Python (offset-tracked, `LastModified` order); its client comes from the registry `aws_s3_resource` (`endpoint_url`, `addressing_style: path` for custom endpoints, key env vars; 0.10.227) | `s3_to_database_asset` (fields not read: needs `boto3`) with `s3_monitor`; lands in a database rather than feeding a pipeline | An origin of a record graph, not an asset that lands data |
| `TableJdbcDSource` | 2 | Python (full-table reads, no offsets) | `sql_to_database_asset` (single table, one `watermark_column`), `sling_replication_asset` (`replication_config_path`, `emit_incremental_watermarks`) | Table patterns with an offset column per table, found at run time; no table pattern in either component (open ask #1) |
| `ForceDSource` (Salesforce) | 1 | Python (SOQL, stored offset) | `salesforce_ingestion` (fields not read: needs `dlt`) | An origin of a record graph |
| `MysqlDSource` (CDC) | 1 | stub | none | binlog reader |
| `JdbcDTarget` | 2 | Python (INSERT, fields matched to columns by name, unmatched dropped) in the record graph; `dataframe_to_table` with `match_table_columns: true` in a `--dataframe-route` pipeline (0.10.206, run on sqlite), and in the default route too when it is the only destination with a literal table (`_split_sink`, run on sqlite in `tests/test_registry_stage_routes.py`; the two fixture stages use a table expression, so they stay Python) | `dataframe_to_table`: `table`, `database_url_env_var`, `if_exists`, `schema_name`, `chunksize`, `upstream_asset_key`, `match_table_columns` | In the record graph the destination still takes records, not a DataFrame asset; in the DataFrame route it is adopted for INSERT with a literal table (a missing table is created where the JDBC Producer would fail) |
| `DatabricksDeltaLakeDTarget` | 3 | component when it is the only destination with a literal table, drift on and CDC off (`dataframe_to_databricks`, `mode: append`, `merge_schema: true`, 0.10.227; run against a fake `databricks.sql`); otherwise Python (generated SQL; tested against SQLite). The 3 fixture stages use table expressions (and one is CDC), so they stay Python | `dataframe_to_databricks`: `catalog`, `schema_name`, `table`, `host_env_var`, `token_env_var`, `mode`, `upsert_key_columns`, `delete_column`, `merge_schema`, `cluster_id` | CDC: no `sdc.operation.type` mapping and `delete_column` is written into the target; one table per instance; drift off would fail where the stage path drops the field; `hive_metastore` has no information_schema. COPY INTO is not reproduced |
| `ElasticsearchDSource` | 0 (synthetic fixture) | component when eligible (numeric offset, `range`/`gt` clause): an upstream asset read by `rt.frame_origin`; otherwise Python on `ElasticsearchResource` | `elasticsearch_reader`: `index_name`, `host`, `query`, `offset_field`, `initial_offset`, `page_size` | Credentials (the reader takes only an API key env var), date or date-math offsets, `${OFFSET}` elsewhere in the query, event lanes |
| `MongoDBDSource` | 0 (synthetic fixture) | component when it is the only origin with the connection string from the environment (`mongodb_reader` with `offset_type`, 0.10.227; run against mongomock); otherwise Python on `MongoDBResource` | `mongodb_reader` (`connection_string_env_var`, `offset_field`, `offset_type`, `initial_offset`, `page_size`) | separate authentication settings, a connection string parameter, event lanes, capped-collection tailing |
| `JdbcQueryDExecutor` | 2 | Python (one query per record; engine from `SQLUrlResource.get_engine()`) | none (`sql_asset` is one statement per run, not per record) | per-record execution |
| `NullDTarget`, `PipelineFinisherDExecutor` | 1, 1 | Python (discard; end of run) | none needed | n/a |
| `HttpClientDTarget`, `KafkaDTarget` (single, static destination) | 0 | component when eligible: `dataframe_to_http` (`url`, `method`, `batch_mode`, `auth_type`, `headers`, `max_retries`, `retry_on_status_codes` ...), `dataframe_to_kafka` (`topic`, `bootstrap_servers`, `security_protocol`, `key_column`, `batch_size`) | used | Dynamic URL, headers, topic or pagination, other auth types, event lanes stay in the record graph. `dataframe_to_http` now also takes bearer and OAuth2 client credentials; the stage's property names for those were not seen in an export, so they are not mapped |
| `HiveMetadataDProcessor`, `HiveMetastoreDTarget`, `HiveQueryDExecutor`, `HdfsDTarget` | 4 | stubs (retired by hand in the tests) | none | Hadoop half of Drift Synchronization |

## Why nothing was upgraded

No Python stage in the fixtures could move to a component without changing behavior:

1. A record-graph pipeline passes records (maps with lanes, events and per-stage error policies), while every registry transform and sink takes a DataFrame asset. The only seam that exists today is the single trailing destination (`_split_sink`), and the fixtures' destinations (Delta Lake, JDBC, Null) are not HTTP or Kafka.
2. Where a component has the right fields, the semantics differ (`JdbcDTarget` drops unmatched fields; `dataframe_to_table` would fail), or are unchecked against a Data Collector (`dataframe_to_databricks` merge and COPY INTO).
3. The expression stages (13 of 37 are Expression, Field Mapper or Selector) are not blocked by el.py (every expression in them already translates to Python for the record graph). `el.translate_polars` now exists for the column-wise subset and is wired into `components_plan.stage_ops`: 2 of the 13 (AWS Marketplace Data `ExpressionEvaluator_03` and `_04`) map to `with_columns` ops, the other 11 stay record-wise (origin/event attributes, event-type preconditions, Field Mappers with no every-column op). No stage is emitted as a component: the pipelines that hold those two also hold stages only the record graph runs, so the table above is unchanged. See `el-coverage.md` for the column-wise vs record-wise split (stages: 17 column-wise, 20 record-wise) and the decision on an EL component.

## Asks that came out of this (per component, also in `component-wishlist-open.md`)

- `sql_to_database_asset` / `sling_replication_asset`: table patterns with a watermark per table (open ask #1).
