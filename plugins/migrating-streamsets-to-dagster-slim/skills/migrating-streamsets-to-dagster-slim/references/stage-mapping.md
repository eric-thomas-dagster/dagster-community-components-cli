# Stage mapping

What each stage does, what to build for it, and what was verified. "Verified" means checked by feeding the same records through the same configuration in a real Data Collector (3.18.1, REST preview; JDBC and S3 stages against real Postgres and MinIO; encryption and hashing against 6.4.1). Anything not marked verified comes from IBM's documentation or a real export's property names: mark the behaviour *inferred* in the spec until the customer's engine confirms it.

## Contents

- [Pipeline-level constructs](#pipeline-level-constructs)
- [Origins](#origins)
- [Processors](#processors)
- [Destinations and executors](#destinations-and-executors)
- [Registry components](#registry-components)
- [No translation](#no-translation)
- [Transformer pipelines](#transformer-pipelines)
- [Verified findings](#verified-findings)

## Pipeline-level constructs

| StreamSets | Dagster |
|---|---|
| Pipeline | Output asset `ss_<unit>` (group `streamsets`) in `defs/<unit>/`; more assets inside when that is clearer |
| Runtime parameters | A `dg.Config` class on the asset (one field per parameter that is a Python name) so a run can override it; then `SDC_PARAM_<NAME>`; then the exported default. Secret ones only from `SDC_SECRET_<NAME>` |
| Fixed source or destination (bucket and prefix, table, topic, index, collection, Salesforce object, directory) | An input no migrated pipeline writes: an external `dg.AssetSpec` (for example `["s3", <bucket>, <prefix>]`) and a dep. A location one pipeline writes and another reads: the reader depends on the writer's asset directly. A location built per record is not declared |
| Error records | Counted per stage; `no_error_records` check (WARN) and `error_records` metadata. DISCARD drops count as `discarded_records`, not errors (as Data Collector counts them) |
| Error destination (`badRecordsHandling`) | Discard (`ToErrorNullDTarget`): records are written nowhere. Another destination (Kafka, file, Elasticsearch, SDC RPC): port it as a write of the rejected records, or state the loss |
| Retry Pipeline on Error | `RetryPolicy(max_retries=retryAttempts)` for 1 to 10, else 3 with exponential backoff (forever is not possible). StreamSets commits offsets after a successful batch, so a retried run reads again from the last stored offset: at least once, as in StreamSets |
| Offsets | Materialization metadata read from the previous materialization, a sensor cursor, or the destination (`max(id)`) |
| Labels, description, creator | Tags `streamsets/pipeline_id`, `streamsets_label/<label>`; asset description; `owners` when the creator is an email |
| Run statistics | Metadata `dagster/row_count` (records that reached a destination), per-stage counts (in, out, error, discarded), `dagster/column_schema` when cheap |
| Expected cadence | Optional `FreshnessPolicy` (warn after one period, fail after two) for scheduled pipelines; none for sensor-driven ones (arrival is irregular) |
| Control Hub job (schedule, start, stop) | Not in a pipeline export. Tier 1 observes it; tier 2 replaces it with a STOPPED schedule or sensor |

## Origins

| Stage | StreamSets behaviour | Build |
|---|---|---|
| `AmazonS3DSource` | Objects under `commonPrefix` matching `prefixPattern`, in `LastModified` order, resuming after the stored offset. DELIMITED (CSV, TDF, custom delimiter, header line options) and JSON lines here; other formats need their own parser. Record header attributes: `Name` (full object key, verified), `ETag`, `Content-Length`, `Content-Type`, `Last-Modified` (verified). Events `new-file` and `finished-file` (verified) with `filepath`, `record-count`, `error-count`. Post-processing (archive, delete) when set | `aws_s3_resource` (or `dagster_aws.s3.S3Resource`); list, sort by `(LastModified, key)`, read objects after the stored `(LastModified, key)`; cursor in metadata; a STOPPED sensor probing for new objects. State post-processing if you do not do it |
| `TableJdbcDSource` (JDBC Multitable Consumer) | Every table matching each `tablePattern` (SQL LIKE, `%` = all) in `schema`, resuming per table from offset columns (primary key by default; `enableNonIncremental` reads tables without a key in full); sets header attribute `jdbc.tables`; `no-more-data` event when all tables are read; `numberOfThreads`, `batchTableStrategy` and partitioning are throughput settings. Verified against Postgres: same rows | `sql_url_resource` engine (or SQLAlchemy from env); `inspect(engine).get_table_names()` filtered by the pattern; per-table offset (max key) in metadata for incremental tables; full read for non-incremental ones |
| `JdbcDSource` (JDBC Query Consumer) | A query with `${OFFSET}` replaced by the stored offset of `offsetColumn` (incremental mode), repeated each poll; full mode runs the query as is | `database_query` (`query`, `offset_column`, `initial_offset`, `database_url_env_var`) when incremental with an unquoted `${OFFSET}` and a plain column; else Python |
| `SpoolDirDSource` (Directory) | Files matching a GLOB or regex in a directory, in last-modified or lexicographic order, resuming after the stored file; polls forever; archive or delete post-processing | One run reads files after the stored order key; STOPPED sensor or schedule at the polling interval. State "polls forever" and post-processing |
| `FileTailDSource` | Lines appended to files since the stored byte offset; rolled files followed by pattern | One run reads lines added since the last offset; a partial last line waits; state that rolled files are not followed unless you implement it |
| `ForceDSource` (Salesforce) | SOQL query mode: `${OFFSET}` replaced by the stored offset, repeated until no rows; the last `offsetColumn` value stored; `queryAll` when deleted records are included; Bulk API option; subscriptions (streaming, CDC, platform events) | `salesforce_resource` with `auth_mode: soap` (username, password, security token, as Data Collector logs in) or `simple_salesforce`; loop until empty; offset in metadata. Subscriptions are unbounded: tier 1 |
| `MultiKafkaDSource` (Kafka Multitopic Consumer) | Consumer group, topics; commits offsets | One run polls from the group's committed offsets until a poll returns nothing, commits after success; schedule, not a sensor. Records carry `topic`, `partition`, `offset` |
| `ElasticsearchDSource` | Incremental mode: `${OFFSET}` in the query body replaced by the stored offset, repeated until no hits; last hit's offset field stored | `elasticsearch_reader` (`index_name`, `query`, `query_mode: filter` for a `{"range": {<field>: {"gt": ${OFFSET}}}}` query or `substitute` for other shapes, `offset_field`, `offset_type`, `initial_offset`, `page_size`) as an upstream asset; else Python on `elasticsearch_resource` |
| `MongoDBDSource` | Documents with the offset field greater than the stored offset, in order; OBJECTID (initial offset given as a date), STRING, DATE | `mongodb_reader` (`connection_string_env_var`, `offset_field`, `offset_type: objectid / string / date`, `initial_offset`, `page_size`) as an upstream asset; else `pymongo` |
| `HttpClientDSource` | Polling mode: one request per interval; pagination modes; JSON or DELIMITED | One request per run (schedule at the interval); pagination is a stage to port or a stated loss |
| `MysqlDSource` (MySQL Binary Log) | Continuous binlog reading; records `/Type /Table /Database /BinLogFilename /BinLogPosition /Data` (and `/OldData` on update), header `sdc.operation.type` 1 insert, 2 delete, 3 update; Include/Ignore Tables, Initial Offset, Start from Beginning | Micro-batches: a STOPPED `mysql_cdc_monitor` sensor (binlog read per tick; `table_patterns`, `ignore_table_patterns`, `server_id`, `initial_offset`, `default_status`) launching a job with `cdc_events_to_dataframe` (`metadata_prefix: _sdc_`, `on_metadata_collision: fail`), then your apply step. The record shape is *inferred*; the before image of an update is not carried |
| `JythonDSource` | Script runs until the pipeline stops, creating batches | One run is one poll: the script's loop ends after one batch; offsets stored; schedule at the script's interval |
| `RawDataDSource`, `DevSimulatorDSource` | Dev stages | Fixtures in the test, or drop with the reason |
| Oracle / PostgreSQL / SQL Server CDC, HTTP Server, TCP, UDP, WebSocket, JMS, Kinesis, Pub/Sub, other servers and queues | Unbounded | Tier 1, or redesign with the owner |

## Processors

| Stage | StreamSets behaviour | Notes |
|---|---|---|
| `ExpressionDProcessor` (Expression Evaluator) | Field expressions (`expressionProcessorConfigs: [{fieldToSet, expression}]`) and header attribute expressions (`headerAttributeConfigs`), in order; each sees earlier results | Field attribute expressions: no record-level equivalent; port by hand |
| `SelectorDProcessor` (Stream Selector) | Each record to every lane whose predicate is true; `default` lane for the rest (verified) | Predicates often read header attributes (`record:attribute('sdc.event.type')`, `table`, `sdc.operation.type`) |
| `FieldFilterDProcessor` (Field Remover) | KEEP or REMOVE listed fields, nested paths (verified) | Other operations: check IBM's documentation for your version |
| `FieldRenamerDProcessor` | Literal or regex source paths; missing source TO_ERROR / CONTINUE; existing target TO_ERROR / REPLACE (verified for literal paths) | Regex sources: check the documentation |
| `FieldMapperDProcessor` | FIELD_NAMES (rename by expression) and FIELD_VALUES (new value by expression), with a conditional expression; `f:name()`, `f:value()`, `f:path()`; aggregation expressions | Rename by expression is computed once per field name; aggregation expressions and other modes: check the documentation |
| `FieldTypeConverterDProcessor` | By field; numbers, BOOLEAN, STRING, DECIMAL, date targets with a format (verified for numbers, boolean, long) | Locale, scale, rounding and date targets need care: state what you apply |
| `FieldFlattenerDProcessor` | SPECIFIC_FIELDS or ENTIRE_RECORD; list elements named with the separator (`l.0`, not `l[0]`, verified); `flattenInPlace` flattens inside the field (verified); name collisions TO_ERROR by default; a root target (`/`) drops the parent's name (*inferred*) | |
| `FieldOrderDProcessor` | LIST_MAP order; missing TO_ERROR or default; extra fields TO_ERROR / DISCARD (verified) | |
| `SplitterDProcessor` | Splits a string by a regex separator into fields; fewer parts than fields is a **record error** (verified); TO_LAST_FIELD keeps the rest; keep or remove the original | |
| `FieldMergerDProcessor` | Both fields maps or both lists, else a record error; the source is **moved**; lists append; clashing map keys are a record error unless Overwrite (verified) | |
| `ListPivotDProcessor` | One record per list element, other fields copied, pivoted field placed at the **end** (verified) | |
| `DeDupDProcessor` | All fields or listed fields; duplicates to the second output lane; record-count or time window; adds an `Info[...].hash` header (verified) | A window across runs needs state; within one run it is a set |
| `JsonParserDProcessor`, `DataParserDProcessor` | JSON string field to a map (first value only for Data Parser) (verified) | |
| `LogParserDProcessor` | Common / Combined Log Format with the **grok field names** (`clientip, ident, auth, timestamp, verb, request, httpversion, rawrequest, response, bytes`; combined adds `referrer`, `agent`, quotes included); parsing into `/` **replaces** the record; an unmatched group is null (verified) | |
| `XMLParserDProcessor` | Attributes as `attr|name`, text as `value`, children grouped by tag into lists of maps; a delimiter with FIRST_ONLY / ALL_AS_LIST / SPLIT_INTO_MULTIPLE_RECORDS (verified) | |
| `XMLFlatteningDProcessor` | Path names joined by the field delimiter, `#` for attributes, `name(0)` for repeated siblings, one record per record-delimiter element; namespace URIs dropped (as IBM documents, tested against its examples) | `xml_parser` (`flatten_style: xml_flattener`, `flatten_record_delimiter`, `flatten_ignore_attributes`, `flatten_on_error`) when it feeds a registry sink directly |
| `FieldValueReplacerDProcessor` / Field Replacer (6.x) | Older: replace if null with a literal. 6.x: `replacement` is an **expression evaluated per record** with a typed result; ADD_FIELD / CONTINUE / TO_ERROR for a missing field (verified) | |
| `LocalLookupDProcessor` (Static Lookup) | Key to value; a key with no entry leaves the field **unset**, not null (verified) | |
| `JdbcLookupDProcessor` | Per-record query with EL substituted into the SQL text; FIRST_ONLY / SPLIT_INTO_MULTIPLE_RECORDS / ALL_AS_LIST; no match PASS_RECORD_ON / SEND_TO_ERROR; column mappings `columnName` -> `field` (verified against Postgres); optional cache | A join or a per-key query; keep the SQL verbatim |
| `HttpDProcessor` (HTTP Client processor) | Request per record; EL in URL, headers, body; response parsed into the output field; pagination; error status to On Record Error | |
| `Base64EncodingDProcessor`, `Base64DecodingDProcessor` | Byte arrays only: a string field is a **record error** (verified); URL-safe option | |
| `FieldMaskDProcessor` | Variable length, fixed length (ten `x`), custom (`#` shows the character), regex with groups to show; a value that does not match the regex is **left as it is** (verified) | |
| `FieldHasherDProcessor` | Hash of the field's **native bytes**: integer 4 little-endian bytes (8 past 32 bits), double 8, string UTF-8 (verified); MD5, SHA1, SHA256, SHA512; in place, to a target field, to a header; whole-record and MURMUR3_128 | See el-and-scripting.md for the byte layout |
| `GeolocationDProcessor` | MaxMind GeoIP2 database lookups (`maxminddb`) | |
| `JythonDProcessor`, `JavaScriptDProcessor`, `GroovyDProcessor` | Scripting evaluators | el-and-scripting.md |
| Encrypt and Decrypt Fields | AWS Encryption SDK messages | el-and-scripting.md |

## Destinations and executors

| Stage | StreamSets behaviour | Build |
|---|---|---|
| `JdbcDTarget` (JDBC Producer) | INSERT by default; fields matched to columns by name, unmatched fields dropped (verified against Postgres); a missing table is a record error; UPDATE / DELETE / UPSERT by the table's primary key, per record `sdc.operation.type` (1 insert, 2 delete, 3 update, 4 upsert) when set; table name may be an EL | Literal table, only destination: `dataframe_to_table` (`table`, `database_url_env_var`, `if_exists: append`, `match_table_columns: true`; for CDC `operation`, `key_columns: [auto]`, `operation_column`). Note `dataframe_to_table` creates a missing table where the stage would fail. Table per record: Python with SQLAlchemy |
| `JdbcQueryDExecutor` | One query per record (usually an event), EL in the SQL; batch commit option (verified against Postgres) | SQLAlchemy `text()` per record, after the data it waits for. Keep the SQL verbatim; substitute values safely and say how |
| `DatabricksDeltaLakeDTarget` | Stages files in S3 / ADLS and runs COPY INTO (or MERGE in CDC mode by key columns); auto-creates the table; data drift adds columns; null, newline and trim settings; table may be an EL | Literal table, drift on, only destination: `dataframe_to_databricks` (`schema`, `table`, `catalog`, `mode: append`, `merge_schema: true`, `host_env_var`, `token_env_var`; CDC with key columns: `mode: upsert`, `upsert_key_columns`, `operation_column`, `strip_delete_column`). Otherwise Python through `databricks_sql_resource` or SQLAlchemy (`databricks-sqlalchemy`). Staging, COPY INTO atomicity, newline replacement and trimming are differences to state |
| `SnowflakeDTarget` | Stages and loads; data drift; CDC by key | Literal table: `dataframe_to_snowflake` (append, or upsert with `operation_column`; `merge_schema` for drift) |
| `HttpClientDTarget` | JSON per batch (`ARRAY_OBJECTS`) or per record; response ignored; error status sends the batch's records to error | Static URL and headers: `dataframe_to_http`; otherwise `requests` |
| `KafkaDTarget` | One message per record, topic from the stage or an expression | Static topic: `dataframe_to_kafka`; otherwise a producer in Python |
| `ElasticSearchDTarget` | Bulk index; index template, doc id, op type | `elasticsearch_asset` (`index_column`, `op_type_column`, `default_op_type`, `drop_routing_columns`) for a literal or template index and a simple doc id; note `SDC_ES_URL` must be the HTTP endpoint |
| `MongoDBDTarget` | Insert / upsert / delete by `sdc.operation.type` on a unique key | `mongodb_writer` |
| `AmazonS3DTarget` | Objects per batch under a partition template; JSON or CSV; compression | Literal bucket: `dataframe_to_s3` (`{row.<column>}` in the key, `compression`, `endpoint_url`) |
| `LocalFileSystemDTarget` | Files per directory, rolled by size or time, late-record handling | One file per directory per run; state rolling and late records |
| `HdfsDTarget`, `HiveMetastoreDTarget`, `HiveMetadataDProcessor`, `HiveQueryDExecutor` | Drift synchronization for Hive | One literal table: `hive_table_sync` -> `dataframe_to_parquet` (WebHDFS) -> `hive_query_asset` (`INVALIDATE METADATA`). Per-record tables or partition expressions: object storage or the warehouse, decided with the owner |
| `NullDTarget`, `TrashDTarget`, `ToErrorNullDTarget` | Discard | Nothing to build; account for it |
| `PipelineFinisherDExecutor` | Stops the pipeline (usually on `no-more-data`) | A run ends when the origin is exhausted; account as `folded into` |

## Registry components

Use a registry component only when its conditions hold; otherwise write Python and say why. Field names are from `dagster-community-components` 0.10.280; read the schema (`dagster-component schema <id>`) before writing YAML.

| Stage | Component | Conditions |
|---|---|---|
| JDBC Producer | `dataframe_to_table` | the pipeline's only destination; literal table; no explicit column mappings |
| Delta Lake destination | `dataframe_to_databricks` | only destination; one literal table; data drift on; CDC only when the table has key columns; not `hive_metastore` |
| Snowflake destination | `dataframe_to_snowflake` | only destination; literal table |
| HTTP Client destination | `dataframe_to_http` | only destination; static URL, headers and auth; no pagination; no event lanes |
| Kafka Producer | `dataframe_to_kafka` | only destination; static topic and settings |
| Elasticsearch destination | `elasticsearch_asset` | only destination; no security or BASIC; literal index or template; simple doc id |
| MongoDB destination | `mongodb_writer` | only destination; every record has `sdc.operation.type` |
| S3 destination | `dataframe_to_s3` | only destination; literal bucket; partition template of record fields; JSON or CSV with header |
| XML Flattener before such a sink | `xml_parser` (`flatten_style: xml_flattener`) | top-level source field, original fields kept, no output field |
| Elasticsearch origin | `elasticsearch_reader` | only origin; incremental; no security or BASIC; no event lanes; non-empty initial offset |
| MongoDB origin | `mongodb_reader` | only origin; connection string from the environment; no separate authentication; no event lanes |
| JDBC Query Consumer | `database_query` | only origin; incremental; unquoted `${OFFSET}`; plain offset column; no event lanes |
| MySQL Binary Log | `mysql_cdc_monitor` + `cdc_events_to_dataframe` | sensor STOPPED; a job the sensor launches |
| Hive drift sync | `hive_table_sync`, `dataframe_to_parquet`, `hive_query_asset` | one literal table |
| Transformer DataFrame pipelines | `polars_pipeline`, `dataframe_to_json` | see below |
| Service clients | `sql_url_resource` (`connection_url_env_var`; `get_engine()`), `aws_s3_resource` (`*_env_var`, `endpoint_url`, `addressing_style: path` for custom endpoints), `salesforce_resource` (`auth_mode: soap`), `http_resource`, `kafka_resource`, `elasticsearch_resource`, `mongodb_resource`, `snowflake_resource`, `databricks_sql_resource` | always preferable to a hand-built client |
| Scripting | `script_evaluator` (`language`, `mode`, `script`, `init_script`, `destroy_script`, `user_params`, `on_script_error`) | `language: groovy` shells out to a system `groovy`; adopting it is a decision |
| Continuous pipelines | `streamsets_workspace`, `streamsets_engine` | tier 1 |

A sink component takes a DataFrame from an upstream asset (`upstream_asset_key`), so the pipeline becomes two assets: the record processing (returns a DataFrame) and the sink. When a component is used with SQL, run statements through `sqlalchemy.text` on `get_engine()` rather than a no-parameter execute, so a literal `%` reaches the database as written.

## No translation

JDBC Tee, HBase and Redis lookups, the Spark evaluator, Aggregator, Delay, the Kafka single-topic consumer (old), custom Java stages, the Scala evaluator (Transformer), Slowly Changing Dimension (Transformer). Port by hand with a test, defer, or keep in StreamSets.

## Transformer pipelines

A Transformer pipeline is a Spark DataFrame job. For file sources and simple operations, the registry `polars_pipeline` (named steps with `source: {kind: file, path, format}`, `join` with `right: {ref}`, `with_columns`, `filter`, `group_by` with `aggregations`, `sort`, `sinks: [{kind: csv|parquet, path}]`) and `dataframe_to_json` express it, one asset per destination. SQL Evaluator expressions run in Polars SQL, whose functions differ from Spark's (`monotonically_increasing_id()` is Spark-only). Selector lanes become one `filter` each (`default` = NOT of the others). Repartition is dropped. Spark writes a directory of part files and this writes one file; APPEND mode, join column prefixes and streaming mode are differences. When Spark semantics matter, a PySpark asset is the faithful alternative.

## Verified findings

Running the real engine corrected these assumptions; build to the verified behaviour:

- Splitter: fewer parts than fields is a record error, not nulls.
- Field Flattener names list elements `l.0`; `flattenInPlace` flattens inside the field.
- Field Masker regex: a non-matching value is left as it is.
- Field Hasher hashes native bytes; 6.x property names are `hasherConfig.*`.
- Base64 works on byte arrays only.
- List Pivot puts the pivoted field at the end.
- Local Lookup: a missing key leaves the field unset.
- `str:matches` and `str:regExCapture` match the whole string.
- Jython `/` on two integers is integer division; JavaScript (Nashorn) record lists and maps are Java collections (`list.add`, `size`, `get`; `map.put`, `containsKey`; no `push`).
- The S3 origin's `Name` is the full object key and it emits `new-file` and `finished-file`.
- The multitable origin, JDBC Lookup, JDBC Producer and JDBC Query executor give the same rows as Data Collector on Postgres.

Still assumed: a batch origin's `no-more-data` arrives after its last batch, and event-lane records reach consumers after the origin's last batch of that file; the MySQL binlog record shape; the Delta Lake stage's null defaults, newline replacement and trimming.
