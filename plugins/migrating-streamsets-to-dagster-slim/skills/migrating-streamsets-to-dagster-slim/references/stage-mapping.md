# Stage mapping

What each stage does, what to build for it, and what was verified. "Verified" means checked by feeding the same records through the same configuration in a real Data Collector (3.18.1, REST preview; JDBC and S3 stages against real Postgres and MinIO; encryption and hashing against 6.4.1). Anything not marked verified comes from IBM's documentation or a real export's property names: mark the behaviour *inferred* in the spec until the customer's engine confirms it. The rules that change results in edge cases (null, missing, empty, number parsing, file formats, error routing) are in [stage-details.md](stage-details.md): read its entry for every stage the pipeline uses.

## Contents

- [Pipeline-level constructs](#pipeline-level-constructs)
- [Origins](#origins)
- [Processors](#processors)
- [Destinations and executors](#destinations-and-executors)
- [Registry components](#registry-components)
- [Options that need their own port](#options-that-need-their-own-port)
- [Checking an assumption on a real engine](#checking-an-assumption-on-a-real-engine)
- [No translation](#no-translation)
- [Transformer pipelines](#transformer-pipelines)
- [Verified findings](#verified-findings)

## Pipeline-level constructs

| StreamSets | Dagster |
|---|---|
| Pipeline | Output asset `ss_<unit>` (group `streamsets`) in `defs/<unit>/`; more assets inside when that is clearer |
| Runtime parameters | A `dg.Config` class on the asset (one field per parameter that is a Python name) so a run can override it; then `SDC_PARAM_<NAME>`; then the exported default. Secret ones only from `SDC_SECRET_<NAME>` |
| Fixed source or destination (bucket and prefix, table, topic, index, collection, Salesforce object, directory) | An input no migrated pipeline writes: an external `dg.AssetSpec` (keys in [Lineage keys](#lineage-keys)) and a dep. A terminal output needs no asset of its own: put `dagster/row_count` and `dagster/uri` or `dagster/table_name` on the pipeline's asset, as the examples do. Add an external asset with reported materializations only when something else in Dagster must depend on that location. A location one pipeline writes and another reads is **not** an asset: the reader depends on the writer's asset directly, so automation sees the real upstream. A location built per record, or one whose read would make the graph cyclic, is not declared |
| Error records | Counted per stage; `no_error_records` check (WARN) and `error_records` metadata. DISCARD drops count as `discarded_records`, not errors (as Data Collector counts them) |
| Error destination (`badRecordsHandling`) | Discard (`ToErrorNullDTarget`): records are written nowhere. Another destination (Kafka, file, Elasticsearch, SDC RPC): port it as a write of the rejected records, or state the loss |
| Retry Pipeline on Error | `RetryPolicy(max_retries=retryAttempts, delay=30, backoff=dg.Backoff.EXPONENTIAL)` for 1 to 10, else 3 (forever is not possible). StreamSets commits offsets after a successful batch, so a retried run reads again from the last stored offset: at least once, as in StreamSets. Store your offset only after the run's writes succeed |
| Offsets | Materialization metadata read from the previous materialization, a sensor cursor, or the destination (`max(id)`) |
| Labels, description, creator | Tags `streamsets/pipeline_id`, `streamsets/execution_mode`, `streamsets_label/<label>` (tag values: characters outside `[A-Za-z0-9_.-]` become `_`, at most 63); asset description (pipeline description first); `owners` when the creator is an email |
| Run statistics | Metadata `dagster/row_count` (records that reached a destination), a `stages` table (in, out, error, discarded per stage), `error_records`, `dagster/column_schema` when cheap |
| Expected cadence | Optional `FreshnessPolicy.time_window(warn_window=<period>, fail_window=<2 x period>)`, the period being the schedule's interval; a downstream pipeline takes its slowest upstream's period; none for sensor-driven pipelines and their downstream (arrival is irregular). Before cutover a scheduled pipeline shows stale until its schedule is on |
| Connections and pools | One resource per distinct connection (JDBC URL + user; S3 access key), shared by every stage and pipeline on it, keyed `<kind>_<database>` (`postgres_sales`). The asset's pool is its destination's connection key (else its first connection) |
| Execution mode | `STANDALONE`, `CLUSTER_BATCH` and Transformer `BATCH` fit a run; any other mode (cluster streaming, edge, Transformer `STREAMING` over unbounded sources) is a stated difference |
| Start / stop event stage | A real (non-Null) one is a step: run it first or last in the asset, or state it is not run |
| Control Hub job (schedule, start, stop) | Not in a pipeline export. Tier 1 observes it; tier 2 replaces it with a STOPPED schedule or sensor. Ask for the cron and its time zone (`execution_timezone`) |
| Control Hub job template (one pipeline, several parameter sets) | One asset with static partitions, one per parameter set, each partition mapping to `SDC_PARAM_*` values; or separate assets when the outputs differ. Not in the export: ask for the parameter sets (*inferred*) |
| Control Hub topology | Documentation of the job graph: it becomes the asset lineage (readers depend on writers); nothing to port |
| Orchestration pipeline (Start Jobs / Wait for Jobs stages), job sequences | Asset dependencies between the rewritten pipelines; for jobs that stay in StreamSets, `streamsets_workspace` `action: start` assets in the graph; across code locations `event_automation` (`run_status` -> `launch_job`). Not verified by the full edition: mark *inferred* |
| Notifications (`notifyOnStates`, `emailIDs`, `webhookConfigs`) | `event_automation` (`run_status` FAILURE -> `email` / `slack` / `webhook`) or a Dagster+ alert policy |

### Lineage keys

Resolve `${param}` to its exported default first; anything still dynamic (record EL, `%` or `*` patterns) is not declared. Path parts split on `/` and `.`.

| Stage | Asset key | Kind |
|---|---|---|
| S3 origin / destination | `["s3", <bucket>, *<commonPrefix parts>]`, metadata `dagster/uri: s3://...` | `s3` |
| JDBC multitable origin (each literal pattern), JDBC Producer | `[<db kind>, <schema>, <table>]`, metadata `dagster/table_name` | from the JDBC scheme (`mysql`, `mariadb`, `postgresql` -> `postgres`, `sqlserver`, `oracle`, `db2`, `snowflake`, `redshift`, `hive2` -> `hive`, `impala`, `databricks`); when the URL was removed from the export, from `driverClassName` |
| Snowflake / Delta Lake destination | `["snowflake", <schema>, <table>]` / `["delta", *<table parts>]` | `snowflake` / `delta` |
| Kafka origin (each topic), Kafka Producer (static topic) | `["kafka", <topic>]` | `kafka` |
| Elasticsearch origin / destination | `["elasticsearch", <index>]` | `elasticsearch` |
| MongoDB origin / destination | `["mongodb", <database>, <collection>]` | `mongodb` |
| Salesforce origin | `["salesforce", <object after FROM in the SOQL>]` | `salesforce` |
| Directory origin, Local FS destination | `["file", *<directory parts>]`, metadata `dagster/uri: file:///...` | `file` |

Asset kinds: `streamsets` plus at most three of the above (origin first; `http` for HTTP stages, `hive` for Hadoop and Hive stages).

### Polling interval to cron

The interval is in milliseconds in the origin's `pollingInterval`, `pollInterval` or `conf.pollingInterval` (the JDBC Query Consumer's query interval is EL such as `${10 * SECONDS}`: evaluate it). Minutes `m` that divide 60: `*/m * * * *`; whole hours `h` that divide 24: `0 */h * * *`; otherwise ask. No interval: hourly (`0 * * * *`) for a polling pipeline, daily (`0 0 * * *`) for a batch pipeline, both as placeholders the owner replaces. A Directory origin has no such property: `conf.spoolingPeriod` (seconds between scans) is too short for runs, and `conf.poolingTimeoutSecs` is only the wait before `no-more-data`. Use a sensor every 60 seconds or more.

### New-input sensor

For an S3 or Directory origin the sensor lists what arrived after the stored offset without reading it and requests **one** run, run key = the count and the last new object (so a tick with nothing new requests nothing and a repeated tick is deduplicated). The asset reads every new object itself. Two cases to handle: **skip the tick while a run of the job is queued or running**, or an object that arrives meanwhile starts a second run that reads the same objects before the first stored its offset. And the same run key is never requested twice, so **after a failed run** nothing starts until another object arrives (that run then reads everything since the stored offset, so nothing is lost): rely on the `RetryPolicy`, and re-run the failed run by hand. Not `s3_monitor` / `filesystem_monitor`: they request one run per object, and each run would re-read the batch.

## Origins

| Stage | StreamSets behaviour | Build |
|---|---|---|
| `AmazonS3DSource` | Objects under `commonPrefix` matching `prefixPattern`, in `LastModified` order, resuming after the stored offset. DELIMITED (CSV, TDF, custom delimiter, header line options) and JSON lines here; other formats need their own parser. Record header attributes: `Name` (full object key, verified), `ETag`, `Content-Length`, `Content-Type`, `Last-Modified` (verified). Events `new-file` and `finished-file` (verified) with `filepath`, `record-count`, `error-count`. Post-processing (archive, delete) when set | `aws_s3_resource` (or `dagster_aws.s3.S3Resource`; a custom endpoint or the stage's path-style option: `endpoint_url`, `addressing_style: path`); list, sort by `(LastModified, key)`, read objects after the stored `(LastModified, key)`; cursor in metadata; a STOPPED sensor probing for new objects. State post-processing if you do not do it. Files moved to a table or another store with no record processing: `object_store_copy_asset` ([registry-components.md](registry-components.md#file-movers-and-loaders)), whose `after_transfer` does the archive or delete |
| `TableJdbcDSource` (JDBC Multitable Consumer) | Every table matching each `tablePattern` (SQL LIKE, `%` = all) in `schema`, resuming per table from offset columns (primary key by default; `enableNonIncremental` reads tables without a key in full); sets header attribute `jdbc.tables`; `no-more-data` event when all tables are read; `numberOfThreads`, `batchTableStrategy` and partitioning are throughput settings. Verified against Postgres: same rows | `sql_url_resource` engine (or SQLAlchemy from env); `inspect(engine).get_table_names()` filtered by the pattern; per-table offset (max key) in metadata for incremental tables; full read for non-incremental ones. Apply table exclusion patterns too. The full edition reads every table in full on each run and refuses offset columns and partitioning: per-table offsets here are your own code, so test a second run. A pure table-to-warehouse replication (no processors) can be `sling_replication_asset` with your own replication YAML |
| `JdbcDSource` (JDBC Query Consumer) | A query with `${OFFSET}` replaced by the stored offset of `offsetColumn` (incremental mode), repeated each poll; full mode runs the query as is | `database_query` (`query`, `offset_column`, `initial_offset`, `database_url_env_var`) when incremental with an unquoted `${OFFSET}` and a plain column, no other EL in the query and no event lanes ([conditions](registry-components.md#origins-the-pipelines-only-origin)); else Python that binds the offset as a parameter |
| `SpoolDirDSource` (Directory) | Files matching a GLOB or regex in a directory, in last-modified or lexicographic order, resuming after the stored file; polls forever; archive or delete post-processing | One run reads files after the stored order key; STOPPED sensor or schedule at the polling interval. State "polls forever" and post-processing |
| `FileTailDSource` | Lines appended to files since the stored byte offset; rolled files followed by pattern | One run reads lines added since the last offset; a partial last line waits; state that rolled files are not followed unless you implement it |
| `ForceDSource` (Salesforce) | SOQL query mode: `${OFFSET}` replaced by the stored offset, repeated until no rows; the last `offsetColumn` value stored; `queryAll` when deleted records are included; Bulk API option; subscriptions (streaming, CDC, platform events) | `salesforce_resource` with `auth_mode: soap` (username, password, security token, as Data Collector logs in; domain from the auth endpoint) or `simple_salesforce`; loop until empty; offset in metadata; `queryAll` when deleted records are included. Only repeat mode `NO_REPEAT` is a batch (`INCREMENTAL` / `FULL` repeat forever: polling at the stage's interval). The Bulk API setting is a stated difference if you use the REST query API. Subscriptions are unbounded: tier 1. Whole-object replication with no processors: `salesforce_ingestion` |
| `MultiKafkaDSource` (Kafka Multitopic Consumer), `KafkaDSource` (the older single-topic consumer, `kafkaConfigBean.topic`, `.consumerGroup`) | Consumer group, topics; commits offsets | One run polls from the group's committed offsets until a poll returns nothing, commits after success; schedule, not a sensor. Records carry `topic`, `partition`, `offset`. A value that is not valid JSON is a record error; message keys are not captured unless you add it; JSON values only in the full edition; SDC_JSON is StreamSets' own envelope: the data is under `value`, typed. The older consumer reads one topic with the same group logic |
| `ElasticsearchDSource` | Incremental mode: `${OFFSET}` in the query body replaced by the stored offset, repeated until no hits; last hit's offset field stored | `elasticsearch_reader` (`index_name`, `query`, `query_mode: filter` for a `{"range": {<field>: {"gt": ${OFFSET}}}}` query or `substitute` for other shapes, `offset_field`, `offset_type`, `initial_offset`, `page_size`) as an upstream asset; else Python on `elasticsearch_resource` |
| `MongoDBDSource` | Documents with the offset field greater than the stored offset, in order; OBJECTID (initial offset given as a date), STRING, DATE | `mongodb_reader` (`connection_string_env_var`, `offset_field`, `offset_type: objectid / string / date`, `initial_offset`, `page_size`) as an upstream asset; else `pymongo` |
| `HttpClientDSource` | Polling mode: one request per interval; pagination modes; JSON or DELIMITED | One request per run (schedule at the interval); pagination is a stage to port or a stated loss. NONE and BASIC auth (password `SDC_SECRET_<STAGE>_PASSWORD`); other auth types, retry/backoff, TLS and proxy settings are your own code or stated differences (proxy: `HTTPS_PROXY`) |
| `MysqlDSource` (MySQL Binary Log) | Continuous binlog reading; records `/Type /Table /Database /BinLogFilename /BinLogPosition /Data` (and `/OldData` on update), header `sdc.operation.type` 1 insert, 2 delete, 3 update; Include/Ignore Tables, Initial Offset, Start from Beginning | Micro-batches: a STOPPED `mysql_cdc_monitor` sensor (binlog read per tick; `table_patterns`, `ignore_table_patterns`, `server_id`, `initial_offset`, `default_status`) launching a job with `cdc_events_to_dataframe` (`metadata_prefix: _sdc_`, `on_metadata_collision: fail`), then your apply step (`dataframe_to_table` with `operation_column: _cdc_op`, `key_columns: auto`). Set `initial_offset` to Data Collector's last committed `file:position` at cutover: the default `on_first_run: start_now` skips history. The frame has `_cdc_op` (insert / update / delete) instead of `/Type` and `sdc.operation.type`: rewrite stages that read the StreamSets shape. The StreamSets record shape is *inferred*; the before image of an update is not carried. Details: [registry-components.md](registry-components.md#cdc-origins) |
| `JythonDSource` | Script runs until the pipeline stops, creating batches (`sdc.userParams`, `sdc.lastOffsets`, `sdc.createBatch()`, `sdc.createRecord()`, `batch.add`, `batch.process(entity, offset)`, `sdc.isStopped()`) | One run is one poll: the script's loop ends after one processed batch; the offsets it passed to `batch.process` stored in metadata; schedule at the script's interval. NATIVE_OBJECTS record type only (SDC_RECORDS needs its own port) |
| `RawDataDSource`, `DevSimulatorDSource`, `RandomDataGeneratorSource`, `RandomSource` | Dev stages: made-up records | Fixtures in the test, or drop with the reason |
| Oracle CDC, PostgreSQL CDC, SQL Server CDC | Unbounded change streams | Tier 1 by default. With the owner's decision on lag, micro-batches: a STOPPED `oracle_cdc_monitor` / `postgres_cdc_monitor` / `sqlserver_cdc_monitor` plus `cdc_events_to_dataframe`, as for MySQL ([registry-components.md](registry-components.md#cdc-origins)). Not exercised by the full edition: *inferred* until run against the customer's database |
| HTTP Server, REST Service, TCP, UDP, WebSocket, CoAP, JMS, MQTT, RabbitMQ, Pulsar, Kinesis, Pub/Sub, MongoDB oplog, Data Collector Edge sensors | Unbounded (push or queue) | Tier 1, or redesign with the owner (`ToOriginResponseDTarget` answers the caller of a REST service: only a service can do that) |

## Processors

| Stage | StreamSets behaviour | Notes |
|---|---|---|
| `ExpressionDProcessor` (Expression Evaluator) | Field expressions (`expressionProcessorConfigs: [{fieldToSet, expression}]`) and header attribute expressions (`headerAttributeConfigs`), in order; each sees earlier results | Field attribute expressions: no record-level equivalent; port by hand |
| `SelectorDProcessor` (Stream Selector) | Each record to every lane whose predicate is true; `default` lane for the rest (verified) | Predicates often read header attributes (`record:attribute('sdc.event.type')`, `table`, `sdc.operation.type`) |
| `FieldFilterDProcessor` (Field Remover) | KEEP or REMOVE listed fields, nested paths (verified) | REMOVE_NULL, REMOVE_EMPTY, REMOVE_NULL_EMPTY, REMOVE_CONSTANT: [stage-details.md](stage-details.md#field-processors) |
| `FieldRenamerDProcessor` | Literal or regex source paths; missing source TO_ERROR / CONTINUE; existing target TO_ERROR / REPLACE (verified for literal paths) | Regex sources with groups, CONTINUE and APPEND_NUMBERS: [stage-details.md](stage-details.md#field-processors) |
| `FieldMapperDProcessor` | FIELD_NAMES (rename by expression) and FIELD_VALUES (new value by expression), with a conditional expression; `f:name()`, `f:value()`, `f:path()`; aggregation expressions | Rename by expression is computed once per field name; aggregation expressions and other modes: check the documentation |
| `FieldTypeConverterDProcessor` | By field; numbers, BOOLEAN, STRING, DECIMAL, date targets with a format (verified for numbers, boolean, long) | `12abc` becomes 12, `1.9` becomes 1, an empty text is an error unless the stage says otherwise: [the table](stage-details.md#field-processors) |
| `FieldFlattenerDProcessor` | SPECIFIC_FIELDS or ENTIRE_RECORD; list elements named with the separator (`l.0`, not `l[0]`, verified); `flattenInPlace` flattens inside the field (verified); name collisions TO_ERROR by default; a root target (`/`) drops the parent's name (*inferred*) | |
| `FieldOrderDProcessor` | LIST_MAP order; missing TO_ERROR or default; extra fields TO_ERROR / DISCARD (verified) | |
| `SplitterDProcessor` | Splits a string by a regex separator into fields; fewer parts than fields is a **record error** (verified); TO_LAST_FIELD keeps the rest; keep or remove the original | |
| `FieldMergerDProcessor` | Both fields maps or both lists, else a record error; the source is **moved**; lists append; clashing map keys are a record error unless Overwrite (verified) | |
| `ListPivotDProcessor` | One record per list element, other fields copied, pivoted field placed at the **end** (verified) | |
| `DeDupDProcessor` | All fields or listed fields; duplicates to the second output lane; record-count or time window; adds an `Info[...].hash` header (verified) | A window across runs needs state; within one run it is a set |
| `JsonParserDProcessor`, `DataParserDProcessor` | JSON string field to a map (first value only for Data Parser) (verified) | |
| `LogParserDProcessor` | Common / Combined Log Format with the **grok field names** (`clientip, ident, auth, timestamp, verb, request, httpversion, rawrequest, response, bytes`; combined adds `referrer`, `agent`, quotes included); parsing into `/` **replaces** the record; an unmatched group is null (verified) | |
| `XmlParserDProcessor` | Attributes as `attr|name`, text as `value`, children grouped by tag into lists of maps; a delimiter with FIRST_ONLY / ALL_AS_LIST / SPLIT_INTO_MULTIPLE_RECORDS (verified) | |
| `XMLFlatteningDProcessor` | Path names joined by the field delimiter, `#` for attributes, `name(0)` for repeated siblings, one record per record-delimiter element; namespace URIs dropped (as IBM documents, tested against its examples) | `xml_parser` (`flatten_style: xml_flattener`, `flatten_record_delimiter`, `flatten_ignore_attributes`, `flatten_on_error`) when it feeds a registry sink directly |
| `FieldValueReplacerDProcessor` / Field Replacer (6.x) | Older: replace if null with a literal. 6.x: `replacement` is an **expression evaluated per record** with a typed result; ADD_FIELD / CONTINUE / TO_ERROR for a missing field (verified) | |
| `LocalLookupDProcessor` (Static Lookup) | Key to value; a key with no entry leaves the field **unset**, not null (verified); when the output is the input field, the original value stays | |
| `MongoDBDProcessor` (MongoDB Lookup), `RedisLookupDProcessor` | One lookup per record into a field | `mongodb_resource`, `redis_resource`; [stage-details.md](stage-details.md#lookups) |
| `JdbcTeeDProcessor` (JDBC Tee) | Writes the record to a table and passes it on, with the generated key | Python with SQLAlchemy `RETURNING` or `lastrowid`, in the pipeline asset |
| `HttpRouterDProcessor`, `StartPipelineDProcessor`, `StartJobDProcessor` | Routing by HTTP path; starting other pipelines | [stage-details.md](stage-details.md#scripts-commands-and-events); a started pipeline becomes a dependency between assets |
| `RandomErrorProcessor`, `RecordCreatorProcessor`, `IdentityProcessor`, `SampleDProcessor` | Dev stages (random errors, copies, no change); a sample stage from the developer tutorial | Drop with the reason; ask before dropping a custom one |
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
| `KafkaDTarget` | One message per record, topic from the stage or an expression (`conf.runtimeTopicResolution`) | `dataframe_to_kafka` (`topic`, or `topic_column` holding the per-record topic; `key_column` for a key); partitioner and serializer settings are not ported (librdkafka defaults); JSON values |
| `ElasticSearchDTarget` | Bulk index; index template, doc id, op type | `elasticsearch_asset` (`index_column`, `op_type_column`, `default_op_type`, `drop_routing_columns`) for a literal or template index and a simple doc id; note `SDC_ES_URL` must be the HTTP endpoint |
| `CassandraDTarget` | One INSERT per record by explicit field mapping (`conf.columnNames`: `{field, columnName}`); null and missing fields left out | Only destination: `cassandra_writer` with `null_values: keep` (conditions in [registry-components.md](registry-components.md#sinks-the-pipelines-only-destination)). Otherwise `cassandra_resource` in Python: [stage-details.md](stage-details.md#databases-and-stores) |
| `RedisDTarget` | A key and value per mapping | `redis_writer` (whole rows as hash, text or list), else `redis_resource` |
| `KuduDTarget`, `SolrDTarget`, `HBaseDTarget`, `InfluxDTarget`, MapR stages, `FlumeDTarget` | Vendor stores | Search the registry first (`dagster-component search "<vendor>"`), else the vendor's Python client in a resource; MapR and Flume are retired products: ask where the data goes now |
| `ShellDExecutor`, `DockerDExecutor` | A shell script, or a container, per event record | After the data it waits for: `shell_command_asset`, or `subprocess.run` / `PipesSubprocessClient` in the asset when it needs the record's values; `dagster-docker` for a container |
| `EmailDExecutor` | One email per event record and condition | `email_send_asset`, or `event_automation` when it only reports the end of the pipeline |
| `MongoDBDTarget` | Insert / upsert / delete by `sdc.operation.type` on a unique key; an upsert option | `mongodb_writer` (`if_exists: upsert`, `upsert_key`, `operation_column`; codes in registry-components.md) |
| `AmazonS3DTarget` | Objects per batch under a partition template; JSON or CSV; compression | Literal bucket: `dataframe_to_s3` (`{row.<column>}` in the key, `compression`, `endpoint_url`) |
| `LocalFileSystemDTarget` | Files per directory, rolled by size or time, late-record handling; DELIMITED, JSON, TEXT, SDC_JSON | One file per directory per run (`<uniquePrefix>_<uuid>`); state rolling, compression and late records. SDC_JSON is StreamSets' own record format: a file only another StreamSets pipeline reads; write JSON lines with `{value, attributes}` and say it is not byte-compatible |
| `HdfsDTarget`, `HiveMetastoreDTarget`, `HiveMetadataDProcessor`, `HiveQueryDExecutor` | Drift synchronization for Hive | One literal table: `hive_table_sync` -> `dataframe_to_parquet` (WebHDFS) -> `hive_query_asset` (`INVALIDATE METADATA`). Per-record tables or partition expressions: object storage or the warehouse, decided with the owner |
| `NullDTarget`, `TrashDTarget`, `ToErrorNullDTarget` | Discard | Nothing to build; account for it |
| `PipelineFinisherDExecutor` | Stops the pipeline (usually on `no-more-data`) | A run ends when the origin is exhausted; account as `folded into` |

## Registry components

Use a registry component only when its conditions hold; otherwise write Python and say why. Field names are from `dagster-community-components` 0.10.321; read the schema (`dagster-component schema <id>`) before writing YAML. The full conditions, the field each stage property fills, operation codes and environment names are in [registry-components.md](registry-components.md). Always set a sink's write mode: `dataframe_to_table`, `dataframe_to_snowflake` and `mongodb_writer` default to `replace`, `dataframe_to_databricks` to `overwrite`.

| Stage | Component | Conditions |
|---|---|---|
| JDBC Producer | `dataframe_to_table` | the pipeline's only destination; literal table; explicit column mappings only with `paramValue: ?` (rename the frame's columns first) |
| Delta Lake destination | `dataframe_to_databricks` | only destination; one literal table; data drift on; CDC only when the table has key columns; not `hive_metastore` |
| Snowflake destination | `dataframe_to_snowflake` | only destination; literal table |
| HTTP Client destination | `dataframe_to_http` | only destination; static URL, headers and auth; no pagination; no event lanes |
| Kafka Producer | `dataframe_to_kafka` | only destination; static brokers; `topic`, or `topic_column` for a topic expression evaluated per record |
| Elasticsearch destination | `elasticsearch_asset` | only destination; no security or BASIC; literal index or template; simple doc id |
| MongoDB destination | `mongodb_writer` | only destination; every record has `sdc.operation.type` |
| Cassandra destination | `cassandra_writer` | only destination; literal table; rows without a key taken out first |
| S3 destination | `dataframe_to_s3` | only destination; literal bucket; partition template of record fields; JSON or CSV with header (set `format`: it defaults to parquet) |
| S3 / Directory / SFTP origin straight to a table or another store, no record processing | `object_store_copy_asset` (`dest_table` + `table_load_method`, or `dest_url`; `after_transfer` for archive or delete) | no per-record error routing or events; no `(LastModified, key)` offset |
| XML Flattener before such a sink | `xml_parser` (`flatten_style: xml_flattener`) | top-level source field, original fields kept, no output field |
| Elasticsearch origin | `elasticsearch_reader` | only origin; incremental; no security or BASIC; no event lanes; non-empty initial offset |
| MongoDB origin | `mongodb_reader` | only origin; connection string from the environment; no separate authentication; no event lanes |
| JDBC Query Consumer | `database_query` | only origin; incremental; unquoted `${OFFSET}`; plain offset column; no event lanes |
| MySQL Binary Log | `mysql_cdc_monitor` + `cdc_events_to_dataframe` | sensor STOPPED; a job the sensor launches; start position set at cutover |
| Oracle / PostgreSQL / SQL Server CDC | `oracle_cdc_monitor` / `postgres_cdc_monitor` / `sqlserver_cdc_monitor` + `cdc_events_to_dataframe` | only with the owner's decision on lag; *inferred* (not exercised by the full edition) |
| Multitable origin to a warehouse, no processors | `sling_replication_asset` (your replication YAML) | table patterns and per-table offsets written in Sling's terms |
| Hive drift sync | `hive_table_sync`, `dataframe_to_parquet`, `hive_query_asset` | one literal table |
| Transformer DataFrame pipelines; Data Collector processors on flat records | `polars_pipeline`, `dataframe_to_json` | see [Transformer pipelines](#transformer-pipelines) and [the step table](registry-components.md#record-processing-as-pipeline-steps) |
| Service clients | `sql_url_resource` (`connection_url_env_var`; `get_engine()`), `aws_s3_resource` (`*_env_var`, `endpoint_url`, `addressing_style: path` for custom endpoints), `salesforce_resource` (`auth_mode: soap`), `http_resource`, `kafka_resource`, `elasticsearch_resource`, `mongodb_resource`, `snowflake_resource`, `databricks_sql_resource` | always preferable to a hand-built client |
| Scripting | `script_evaluator` (`language`, `mode`, `script`, `init_script`, `destroy_script`, `user_params`, `on_script_error`) | `language: groovy` shells out to a system `groovy`; adopting it is a decision |
| Continuous pipelines | `streamsets_workspace`, `streamsets_engine` | tier 1 |
| Notifications, job sequences | `event_automation` | see [Pipeline-level constructs](#pipeline-level-constructs) |

A sink component takes a DataFrame from an upstream asset (`upstream_asset_key`), so the pipeline becomes two assets: the record processing (returns a DataFrame) and the sink. When a component is used with SQL, run statements through `sqlalchemy.text` on `get_engine()` rather than a no-parameter execute, so a literal `%` reaches the database as written.

## Options that need their own port

The full edition translates the common mode of each stage and refuses the rest with a stub. When the spec shows one of these, the behaviour is not covered by the tables above: port it from IBM's documentation with a test and mark it *inferred*, or defer.

| Stage | Options outside the verified path |
|---|---|
| S3 origin, Directory | data formats other than DELIMITED and JSON; CSV file formats other than CSV/TDF/custom; Directory path matcher REGEX (GLOB is covered) |
| JDBC Producer | a change-log format (CDC formats: MySQL binlog, Oracle CDC, ...); explicit field-to-column mappings whose `paramValue` is not `?` (it is SQL) |
| JDBC Query executor | batch commit (each query commits separately unless you batch it) |
| JDBC Lookup | multiple-match or missing-row behaviours other than FIRST_ONLY / SPLIT_INTO_MULTIPLE_RECORDS / ALL_AS_LIST and PASS_RECORD_ON / SEND_TO_ERROR; the cache. Record values are pasted into the SQL text, as StreamSets does: bind them as parameters and say so |
| Expression Evaluator | field attribute expressions (`attributeToSet` on a field) |
| Field Mapper | operating on paths other than FIELD_NAMES / FIELD_VALUES; aggregation expressions |
| Field Type Converter | converting by data type (not by field); field patterns other than exact paths and `/*`; date formats other than the common patterns. DATE and DATETIME both give a datetime with no time zone unless the pattern has one |
| Splitter | too-many-splits action other than TO_LAST_FIELD |
| Data Parser | formats other than JSON first-value-only |
| XML Parser | field attributes, XPath attributes, namespaces, an XPath delimiter |
| Field Replacer (6.x) | wildcard or indexed field paths; several comma-separated paths in one rule are not verified |
| Field Hasher | MURMUR3_128; whole-record hashing; a field separator |
| Dedup | the time window (the record-count window within one run is covered) |
| Geolocation | databases other than one GeoIP2 **City** `.mmdb`; fields other than latitude, longitude, country name and ISO code, city, postal code; a missing-address action other than TO_ERROR. The MaxMind database needs a license key and is not fetched or refreshed by the rewrite |
| HTTP Client processor | data formats other than JSON; pagination; auth other than NONE / BASIC; an expression as the method. Retry/backoff, timeout, TLS, proxy and response-header capture are differences |
| File Tail | data formats other than LOG; following rolled files |
| Kafka Multitopic Consumer / Producer | values other than JSON; key capture (consumer) |
| Local FS destination | compressed output, sequence files |
| Delta Lake, Snowflake | CDC without key columns |
| Encrypt and Decrypt Fields | AWS KMS without a key ARN; the `cipher` setting |
| Jython, JavaScript, Groovy | SDC_RECORDS record type (NATIVE_OBJECTS is covered); JavaScript in RECORD mode in the full edition (BATCH only) |
| Salesforce | subscriptions; repeat modes other than NO_REPEAT; the Bulk API |
| Anodot destination (vendor) | the HTTP POST it sends is portable; its agent offset callback (`conf.agentOffsetUrl`) is not |

## Checking an assumption on a real engine

When a behaviour matters and is *inferred*, check it rather than guess:

- `streamsets/datacollector:3.18.1` runs without activation (admin / admin); later images need an IBM activation (a Control Hub self-managed deployment of 6.4.1 works with a free trial). Feed the stage the spec's records with the REST **preview** and compare its output, field order, header attributes and error counts with your asset's.
- `/rest/v1/definitions` (readable without activation) lists every installed stage's property names, defaults and enumerations and the full EL function catalog: use it to confirm a property name or an enum value for the customer's version.
- Report each comparison with one verdict: *equivalent*; *equivalent with differences* (written down); *fails the same way* (both reject with the same count and reason); *source could not run* (skipped, not a pass); *not comparable* (no engine-side check: Directory, File Tail, CDC, Kafka, Elasticsearch, MongoDB, Groovy).

## No translation

HBase lookup, the Spark and TensorFlow evaluators, Aggregator, Delay, custom Java stages, the Scala evaluator (Transformer), Slowly Changing Dimension (Transformer). Port by hand with a test, defer, or keep in StreamSets.

## Transformer pipelines

A Transformer pipeline is a Spark DataFrame job. For file sources and simple operations, the registry `polars_pipeline` (named steps with `source: {kind: file, path, format}`, `join` with `right: {ref}`, `with_columns`, `filter`, `group_by` with `aggregations`, `sort`, `sinks: [{kind: csv|parquet, path}]`) and `dataframe_to_json` express it, one asset per destination. SQL Evaluator expressions run in Polars SQL, whose functions differ from Spark's (`monotonically_increasing_id()` is Spark-only: use the `surrogate_key` step). Ranks, running totals, arrays, JSON columns and data rules have steps too (`window`, `flatten`, `parse`, `assert`; library 0.10.307): see [registry-components.md](registry-components.md#record-processing-as-pipeline-steps). Selector lanes become one `filter` each (`default` = NOT of the others). Join: column-list joins only, INNER / LEFT_OUTER / RIGHT_OUTER / FULL_OUTER. Aggregate: AVG, SUM, COUNT, MIN, MAX. A JSON file origin is read as JSON Lines (Spark's default). Repartition is dropped. Not expressible (port in PySpark or by hand): Slowly Changing Dimension, the Scala evaluator, raw-data origins, other file formats, join conditions that are not column lists. Spark writes a directory of part files and this writes one file; APPEND mode, join column prefixes and streaming mode are differences. When Spark semantics matter, `pyspark_pipeline` (or a PySpark asset) is the faithful alternative. A Transformer pipeline in STREAMING mode whose origins are all files or tables is still a batch.

## Verified findings

Running the real engine corrected these assumptions; build to the verified behaviour:

- Splitter: fewer parts than fields is a record error, not nulls.
- Field Flattener names list elements `l.0`; `flattenInPlace` flattens inside the field.
- Field Masker regex: a non-matching value is left as it is.
- Field Hasher hashes native bytes; 6.x property names are `hasherConfig.*`.
- Base64 works on byte arrays only.
- List Pivot puts the pivoted field at the end.
- Local Lookup: a missing key leaves the field unset.
- `str:matches` matches the whole string. `str:regExCapture` does not: it finds the first match (read in the source).
- Jython `/` on two integers is integer division; JavaScript (Nashorn) record lists and maps are Java collections (`list.add`, `size`, `get`; `map.put`, `containsKey`; no `push`).
- The S3 origin's `Name` is the full object key and it emits `new-file` and `finished-file`.
- The multitable origin, JDBC Lookup, JDBC Producer and JDBC Query executor give the same rows as Data Collector on Postgres.

Still assumed: a batch origin's `no-more-data` arrives after its last batch, and event-lane records reach consumers after the origin's last batch of that file; the MySQL binlog record shape; the Delta Lake stage's null defaults, newline replacement and trimming.
