# StreamSets to Dagster mapping

What is translated, what is a stub, and what is *verified* versus *assumed*. Rule: nothing outside the translated list is guessed at; it becomes
a loud stub (`SDC-CAVEAT: ...`) that fails the run before any data is read.

## The model

| StreamSets | Dagster |
|---|---|
| Pipeline (Data Collector, one JSON) | One asset `ss_<pipeline>` (group `streamsets`) in its own module, `defs/<pipeline>/pipeline.py`, next to any registry component folders of that pipeline. Stages run as a record graph inside the asset (`runtime.py`). Kinds: `streamsets` plus up to three services its stages talk to (for example `s3`, `mysql`, `delta`); a JDBC stage whose URL was removed from the export is named from its driver class. |
| Origin / processor / destination / executor | A call into the runtime, or a stub that keeps its place in the graph |
| Lane (`outputLanes`, `inputLanes`) | Wiring between stage calls; a Stream Selector fans a record out to the lanes whose predicate is true |
| Event lane (`eventLanes`) | Event records. The S3 origin emits `finished-file`; a batch origin emits `no-more-data` when it is exhausted |
| Runtime parameters (`constants`) | `C[...]` in the generated code. Each parameter that can be a Python name is also a field of the asset's `dg.Config` class (`Ss<Pipeline>Config`), so a run can override it from the launchpad. Order: launchpad, then `SDC_PARAM_<NAME>`, then the exported default. Credential-named parameters are removed and read from `SDC_SECRET_<NAME>` |
| Source or destination with a fixed location (S3 bucket and prefix, table, Kafka topic, Elasticsearch index, MongoDB collection, Salesforce object, directory) | An input no converted pipeline writes is an external `AssetSpec` in `defs/streamsets_lineage.py` (group `streamsets_lineage`) and a dep of each pipeline that reads it. An output no other converted pipeline reads (a terminal output) is an external asset that depends on its pipeline; after a run that wrote records to it, the pipeline reports a materialization for it (records written, stage). A location one pipeline writes and another reads is **not** an asset: the reader depends on the writing pipeline asset directly, so automation conditions (eager, on cron) see the real upstream. A location built from a record or a function (`${record:attribute('table')}`) is not listed. Parameters resolve to their exported defaults. A read that would make the asset graph cyclic (pipelines reading each other's output) is left out of the deps |
| JDBC connection (URL + user); S3 credentials | One `rt.SqlConnection` resource per distinct URL and user across all pipelines, in `defs/resources.py`, passed to every pipeline asset that uses it. `SDC_CONN_<KEY>_URL` (a full SQLAlchemy URL) points every stage on it elsewhere; unset, each stage builds the URL from the parameters as before, and `SDC_SQLALCHEMY_URL_<STAGE>` still overrides one stage. One `rt.S3Connection` per S3 access-key parameter (record-graph S3 origins and their sensors): `SDC_CONN_<KEY>_ACCESS_KEY`, `_SECRET_KEY`, `_ENDPOINT_URL` replace the pipeline's own values. Snowflake, Delta Lake, Elasticsearch, MongoDB and Salesforce keep their per-stage environment names |
| Error records (error lane) | Counted per stage and reported by the asset check `no_error_records` (severity WARN, counts per stage in its metadata). The run still succeeds, as a StreamSets pipeline keeps running. A record dropped by a stage whose On Record Error is Discard (including a failed precondition) is counted as `discarded_records`, not as an error, as Data Collector counts it. A pipeline that reads its whole source on every run (no origin that stores an offset) also gets `records_written`, which warns when a run wrote nothing |
| Retry Pipeline on Error (`shouldRetry`, `retryAttempts`) | `RetryPolicy` on the asset: `retryAttempts` when it is 1 to 10, otherwise (StreamSets' default -1 retries forever) 3, exponential backoff from 30 s. Offsets are stored only by a successful run, so a retried run reads again from the last stored offset (at least once, as in StreamSets) |
| Pool | The asset runs in a pool named after its destination's connection resource (or its first connection), so pipelines that write one database can be capped with `dagster instance concurrency set <key> <n>` |
| Description, labels, creator | Asset description (pipeline description first), tags `streamsets/pipeline_id`, `streamsets/execution_mode` and `streamsets_label/<label>`, and `owners` when the creator is an email address |
| Offset (incremental state) | Asset metadata `sdc_offsets`, read from the previous materialization (S3 origin only so far) |
| Job in Control Hub (schedule, start/stop) | Not in a pipeline export, so every generated trigger is **stopped** (or needs the automation sensor). A pipeline that reads what another converted pipeline writes gets `AutomationCondition.eager().allow(<its upstream pipeline assets>)` and no trigger of its own: it runs when its upstream pipeline materializes (turn on the automation condition sensor). The condition is a rule of the registry's `AutomationConditionApplicatorComponent` (`preset: eager` + `allow_selection`, `defs/streamsets_automation/defs.yaml`, applied by `defs_with_automation_rules` in `definitions.py`; `dagster-community-components>=0.10.230`). The `allow` matters: a pipeline that also reads an external input (a lineage asset nothing materializes) is never requested by bare `eager()`, because that input counts as missing. A root pipeline whose only origin is S3 or Directory (record graph) gets `<asset>_sensor`: each tick re-runs the origin in probe mode (lists what arrived after the stored offset, reads nothing) and requests ONE run, whose run key is the count and last new object. Not the registry's `s3_monitor` / `filesystem_monitor`: they request one run per object, and the converted pipeline reads every new object itself, so those runs would read the same objects twice. Other root pipelines get `<asset>_schedule`: every N minutes or hours from the origin's polling interval, hourly for other polling origins, daily for bounded pipelines. Targets also select the pipeline's registry reader, XML parser and sink assets. Kafka origins keep a schedule: a sensor would have to consume the topic in its own group |
| Expected cadence | `FreshnessPolicy.time_window`: warn after one period without a materialization, fail after two. The period is the root's schedule interval; a downstream pipeline takes its slowest upstream's. Sensor-triggered pipelines (and their downstream) get none: input arrival is irregular. Before cutover, scheduled pipelines show as stale until their schedule is on |
| Run statistics | Materialization metadata: `dagster/row_count` (records that reached a destination stage), `stages` (a table of records in, out, error and discarded per stage), `dagster/column_schema` (fields and types the destinations received), `error_records`, `duration_seconds`, plus `stats` and `sdc_offsets`. A terminal output's reported materialization carries `dagster/row_count` and `dagster/uri` or `dagster/table_name`; lineage assets carry the same location metadata |
| Continuous job | Tier 1: the registry `StreamSetsWorkspaceComponent` observes and starts jobs. Tier 2 cannot run it: a Dagster run is a batch |

## Stage catalog (tier 2)

Translated (stage class = last `_` segment of `stageName`):

| Stage | Notes |
|---|---|
| `AmazonS3DSource` | DELIMITED (CSV/TDF/custom delimiter) and JSON lines. Emits `Name` and `finished-file` events. Objects are read in `LastModified` order and each run continues after the last one of the previous run. Post-processing (archive/delete) is **not** performed. Other data formats are stubs. The S3 client comes from the registry's `aws_s3_resource` (a dagster-aws `S3Resource`); a custom endpoint or the stage's path-style setting uses its `addressing_style: path` (registry 0.10.227, templates PR #135). Keys from the pipeline go to the resource through this process's environment (`SDC_S3_KEY_<STAGE>`). Tested against a fake boto3 session (the MinIO parity case predates the move to the resource). |
| `TableJdbcDSource` | Full-table reads of each matching table pattern, `jdbc.tables` attribute set. **Offsets are not tracked**: every run reads every row (StreamSets resumes). Offset columns and partitioning make it a stub. |
| `ExpressionDProcessor` | Field and header expressions: fields first, in order, then headers, which see the changed record. Field attribute expressions are a stub. |
| `FieldFilterDProcessor` (Field Remover) | KEEP and REMOVE. Other operations are stubs. |
| `FieldFlattenerDProcessor` | SPECIFIC_FIELDS. ENTIRE_RECORD is a stub. |
| `SelectorDProcessor` (Stream Selector) | Predicates and `default`. A condition that cannot be evaluated sends the record to error; lanes before it keep their copy. |
| `FieldMapperDProcessor` | FIELD_NAMES and FIELD_VALUES with conditional and mapping expressions. Aggregation expressions and other modes are stubs. |
| `JdbcQueryDExecutor` | One query per record. Each query commits separately (batch commit is not applied). Like every JDBC stage, the engine comes from the registry's `SQLUrlResource.get_engine()`; the SQL goes through `sqlalchemy.text` (not `SQLUrlResource.execute()`, whose no-parameter path would let a pyformat driver read a literal `%` as a placeholder). |
| `JdbcDTarget` | INSERT; fields are matched to columns by name and unmatched fields are dropped. CDC change-log formats are stubs. UPDATE / DELETE / UPSERT, when it is the only destination with a literal table, run as `dataframe_to_table` `operation` (registry 0.10.228) with `key_columns: auto` (the table's primary key, read at run time as StreamSets does; the table must have one) and `operation_column`: each record's `sdc.operation.type` is applied per row (1 insert, 2 delete, 3 update, 4 upsert), the stage's default when a record has none. With default INSERT the header is not applied. When it is the pipeline's only destination and the table is a literal (no explicit column mappings), it runs as the registry's `dataframe_to_table` on the pipeline's DataFrame (`if_exists: append`, `match_table_columns: true`, URL from `SDC_SQLALCHEMY_URL_<STAGE>`); a missing table is then created where the stage fails. |
| `NullDTarget`, `ToErrorNullDTarget`, `TrashDTarget` | Discard. |
| `PipelineFinisherDExecutor` | A batch run ends when origins are exhausted. |
| `SpoolDirDSource` (Directory) | GLOB, DELIMITED/JSON. **Polls forever in StreamSets**; one run reads the files present at the start. Last file's order key is stored as an offset. Archive/delete post-processing is not performed. |
| `ForceDSource` (Salesforce) | Query mode (`queryExistingData`, NO_REPEAT). `${OFFSET}` in the SOQL is replaced by the stored offset and the query repeats until it returns nothing; the last `offsetColumn` value is stored. REST query API through the registry's `salesforce_resource` with `auth_mode: soap` (registry 0.10.227: SOAP login with username, password and security token, as Data Collector does, so no Connected App; domain from the auth endpoint; `queryAll` when the stage includes deleted records); Bulk API setting not applied. Subscriptions are stubs. |
| `FieldTypeConverterDProcessor` | By field; BOOLEAN, BYTE, SHORT, INTEGER, LONG, FLOAT, DOUBLE, DECIMAL, STRING, DATE, DATETIME; exact paths and `/*`. Text is read as Java's English NumberFormat reads it: the leading number (`12abc` is 12, `1,234` is 1234, `1e3` is 1), and text without one is a record error. A fraction is cut and a number too large for the type wraps. BOOLEAN is true only for `true` in any case. FLOAT keeps 32 bits (0.1 is written 0.1). Numbers become text as Java writes them. The empty-text setting (error, null, delete, ignore) is applied. Locale, scale and rounding are not. |
| `FieldRenamerDProcessor` | Literal paths; TO_ERROR/CONTINUE for a missing source, TO_ERROR/REPLACE for an existing target. Regular-expression sources are stubs. |
| `FieldOrderDProcessor` | LIST_MAP, TO_ERROR for missing, TO_ERROR/DISCARD for extra fields. |
| `SplitterDProcessor` | Separator is a regular expression; TO_LAST_FIELD; keep or remove the original. |
| `DataParserDProcessor` | JSON string field, first value only. |
| `JythonDProcessor` | BATCH and RECORD modes, NATIVE_OBJECTS, init/destroy scripts. **Runs unchanged under CPython**, with `sdc.records`, `sdc.output.write(record[, lane])`, `sdc.error.write`, `sdc.state`, `sdc.log` and the globals `records output error log state record`. Python 2 syntax, Java imports and Jython-only calls fail at run time with the interpreter's error. An exception the script does not catch sends that one record to error in RECORD mode and **fails the run** in BATCH mode, whatever the On Record Error setting. |
| `JavaScriptDProcessor` | BATCH mode, NATIVE_OBJECTS. **Transpiled to Python** (see *Scripting*); if the transpiler refuses, runs in **QuickJS (ES2020), not Nashorn**: `records`, `output.write`, `error.write`, `state`, `log`, `sdcFunctions.createRecord/createMap`, `sdc.createEvent/toEvent` (events go to the stage's event lane). Records cross as JSON (dates, decimals become strings); Java objects (`Java.type`, `new java.*`) do not exist and fail at run time. Init script runs once. |
| `JythonDSource` | Runs under CPython with `sdc.userParams`, `sdc.lastOffsets`, `sdc.createBatch/createRecord`, `batch.add/process`, `sdc.isStopped`. **StreamSets runs the script until the pipeline stops; here one run is one poll** (the loop ends after the first processed batch); offsets are stored. Schedule the asset at the script's interval. |
| `LocalLookupDProcessor` | Static key/value table; RECORD and BATCH give the same result. A key without an entry leaves the field as it was. |
| `HttpDProcessor` (HTTP Client processor) | JSON; GET/POST/PUT/PATCH/DELETE/HEAD; EL in URL, headers and body; NONE and BASIC auth; response parsed into the output field. No pagination (stub). Retry/backoff, TLS, proxy and response-header capture are not applied. HTTP error status sends the record to the error policy. |
| `HttpClientDTarget`, `AnodotDTarget` (vendor) | JSON POST/PUT etc.; one request per batch (ARRAY_OBJECTS: a JSON array; otherwise one object per line) or per record. The response is ignored; an error status sends the batch's records to the error policy. The Anodot stage is translated as the HTTP POST it sends; its agent-offset callback is not performed. |
| `FileTailDSource` | LOG data format only. One run reads the lines added since the last run (byte offset stored); a partial last line waits for the next run; rolled files are not followed. Attributes `offset`, `filename`, `file`, `mtime`. |
| `RawDataDSource` (dev) | JSON objects or delimited text, emitted once. |
| `GeolocationDProcessor` | One GeoIP2 **City** `.mmdb` (path from the stage, or `SDC_GEOIP_DB`); LATITUDE, LONGITUDE, COUNTRY_NAME, COUNTRY_ISO_CODE, CITY_NAME, POSTAL_CODE; an unknown address is a record error. Needs `maxminddb`. |
| `FieldMaskDProcessor` | VARIABLE_LENGTH, FIXED_LENGTH (ten `x`), REGEX with groups to show. Mask character `x`; a value that does not match a regex is masked entirely (assumed, fail-closed). CUSTOM is a stub. |
| `FieldHasherDProcessor` | Hash **in place** with MD5, SHA1, SHA256, SHA512 (lower-case hex of the UTF-8 string form; maps and lists element by element). Hash to target / header / whole record, and MURMUR3_128, are stubs. Property names come from one real (old-schema) export. |
| `MultiKafkaDSource`, `KafkaDSource` (single topic) | JSON values, no key capture. One run reads from the group's committed offsets until a poll returns nothing, and commits only after the run succeeds. Records carry `topic`, `partition`, `offset`. Tested against a fake client only. |
| `KafkaDTarget` | JSON, one message per record, topic from the stage (or the topic expression when runtime resolution is on). Partitioner and serializer settings are not applied. Tested against a fake client only. |
| `ElasticsearchDSource` | Micro-batch: `${OFFSET}` in the query body is replaced by the stored offset (raw text), the query repeats until no hits, and the last hit's offset field is stored. Connection through the registry's `ElasticsearchResource` (credentials `SDC_SECRET_<STAGE>_API_KEY` or `_USERNAME`/`_PASSWORD`); first URI only. When it is the only origin, incremental, with no security or BASIC security (`SDC_SECRET_<STAGE>_USERNAME/_PASSWORD`), no event lanes, a non-empty initial offset and a top-level offset field, it runs as the registry's `elasticsearch_reader` (registry 0.10.227): a `{"range": {<field>: {"gt": ${OFFSET}}}}` query (alone or one clause of a bool's must/filter) becomes the reader's filter; any other query with only `query`/`sort` keys and an ascending sort on the field uses `query_mode: substitute`; `offset_type` number, date or string from the initial offset, written raw (its `_id`/`_score` columns are dropped) and the record graph reads its DataFrame. Tested against a fake client only. |
| `ElasticSearchDTarget` (transport-protocol stage) | Bulk index over HTTP through the registry resource, **so `SDC_ES_URL` must point at the HTTP endpoint** (the stage used port 9300); no document type. When it is the only destination, without security or with BASIC security (`SDC_SECRET_<STAGE>_USERNAME/_PASSWORD`, registry 0.10.228), with a literal index or index template, no parent/routing template and a doc id that is empty or a simple `${record:value('/x')}`, it runs as the registry's `elasticsearch_asset` (registry 0.10.227: per-row index from `__sdc_es_index`, op type from `sdc.operation.type`, `default_op_type` from the stage, routing columns dropped). Tested against a captured bulk call. |
| `MongoDBDSource` | Documents with the offset field greater than the stored offset, in order; OBJECTID (initial offset date becomes an ObjectId), STRING and DATE offsets. The connection string is removed from the export: `SDC_SECRET_<STAGE>_CONNECTION_STRING`. Connection through the registry's `MongoDBResource`. When it is the only origin, with no separate authentication, a connection string from the environment and no event lane, it runs as the registry's `mongodb_reader` (upstream asset; `offset_type: objectid / string / date`, registry 0.10.227; OBJECTID and DATE pass the initial date as ISO 8601 (the reader builds the ObjectId), STRING passes it as written; `page_size` from the batch size) and the record graph reads its DataFrame (ObjectIds as hex strings). Tested against mongomock. |
| `HttpClientDSource` | Polling mode, no pagination, JSON or DELIMITED; one request per run (schedule at the polling interval). |
| `GroovyDProcessor` | Runs on the **real Groovy (JVM)**: the `groovy` command (JDK + Apache Groovy) on PATH or in `SDC_GROOVY`; one process per batch; records cross as JSON; `sdc.records/output/error/log/state/createRecord/createEvent/toEvent` and the globals `records output error log state` (`record` in RECORD mode). **Not yet run against a JVM**: the tests use a stand-in executable for the wiring, and `test_the_real_groovy_script_from_the_aws_sample_matches_the_hand_ported_one` runs the export's own script and compares it with the Python port as soon as `groovy` is available. |
| `JdbcLookupDProcessor` | Per-record query (EL substituted into the SQL text, as StreamSets does); FIRST_ONLY / SPLIT_INTO_MULTIPLE_RECORDS / ALL_AS_LIST; PASS_RECORD_ON / SEND_TO_ERROR; column mappings `columnName` -> `field`; a column without a mapping goes to a same-named field, **over one the record already has**. A mapping with a data type gives its default value when no row is found, in place of the missing-row setting. No cache. |
| `DevSimulatorDSource` | Delimited files replayed once, unpaced, routed to lanes by discriminator value, event timestamp = run start + relative delay. Dev stage. |
| `Base64EncodingDProcessor`, `Base64DecodingDProcessor` | Bytes in, bytes out (a string input is UTF-8); URL-safe option. |
| `FieldValueReplacerDProcessor` | Replace-if-null only (`fieldsToReplaceIfNull`); the value is set as written. Replace-with-null and conditional replacement are stubs. |
| `ListPivotDProcessor` | One record per list element; copy other fields; target path. "Save original field name" is not handled. |
| `DeDupDProcessor` | All fields or specified fields; duplicates to the second output; record-count window **for one run** (nothing carried across runs); time window not applied. |
| `JsonParserDProcessor`, `LogParserDProcessor` | JSON string field to a map; Apache Common/Combined/grok log line to a map (`/` merges into the record). |
| `XMLFlatteningDProcessor` | As IBM documents it, including its examples (tested against them): path names joined by the field delimiter, `#` for attributes, `name(0)` for repeated siblings, one record per delimiter element. Namespace URIs are dropped. When it feeds the pipeline's only destination directly and that destination runs as a registry sink (top-level source field, original fields kept, no output field), it runs as the registry's `xml_parser` (`flatten_style: xml_flattener`, record delimiter and ignore-attributes passed through; registry 0.10.228) between the pipeline asset and the sink; names and values equal this runtime's in tests. A bad document (not parseable, no record-delimiter element, missing field) follows the stage's On Record Error through `flatten_on_error` (registry 0.10.229): Stop Pipeline fails the run, To Error / Discard drop it (logged, not counted as an error record). |
| `FieldFlattenerDProcessor` (ENTIRE_RECORD) | Every leaf to a top-level field named by its path (`a.b`, `c[0]`); naming not verified against a Data Collector. |
| `CassandraDTarget` | When it is the pipeline's only destination, with a literal `keyspace.table`, top-level field mappings, no TLS and no or plain-text login: the registry's `cassandra_writer` with **`null_values: keep`** (registry 0.10.321), so null and missing fields are left out of each INSERT and stored values stay, as in the stage. A value that does not fit its column fails the sink asset (a record error in StreamSets). Other shapes are stubs that say to leave nulls out. Not run against a Cassandra server. |
| `LocalFileSystemDTarget` | DELIMITED, JSON (one object per line), TEXT. One file per directory per run (`<prefix>_<uuid>.<suffix>`). Delimited lines end in CRLF and are quoted as Apache Commons CSV does; the header line comes from the file's first record and later records are written in their own field order, unchecked; no rolling, compression or late-record handling. |
| `DatabricksDeltaLakeDTarget` | SQL writes through SQLAlchemy (`databricks-sqlalchemy`; the URL is derived from the JDBC URL, or set `SDC_SQLALCHEMY_URL_<STAGE>`). Auto-creates the table from the first record, adds columns when drift is on, and in CDC mode applies `sdc.operation.type` by key as delete-then-insert (when it is the only destination with a literal table, CDC with key columns runs as the component instead: `mode: upsert`, `operation_column`, `strip_delete_column`). **StreamSets stages files and runs COPY INTO / MERGE**; this is slow for bulk loads. A CDC stage with no key columns is a stub. When it is the only destination, writes one literal table, has data drift on and CDC off, it runs as the registry's `dataframe_to_databricks` instead (`mode: append`, `merge_schema: true`; registry 0.10.227: insert by column name, missing columns added, the table created on its first write; host, warehouse id and token from `SDC_DATABRICKS_HOST_<STAGE>`, `SDC_DATABRICKS_WAREHOUSE_<STAGE>`, `SDC_SECRET_<STAGE>_TOKEN`). CDC without key columns for the table, table expressions, drift off and `hive_metastore` stay on this path, with the reason in the caveat. Tested against a fake `databricks.sql`. |

Stubs with a pointer to the registry (check `dagster-community-components` before hand-building):

| StreamSets | Instead |
|---|---|
| `ForceDSource` (Salesforce) | `SalesforceIngestionComponent` (dlt's verified Salesforce source) |
| Other streaming origins | Keep running in StreamSets (tier 1) or `KafkaToDatabaseAssetComponent` with `kafka_monitor` for a micro-batch |
| `DatabricksDeltaLakeDTarget` | `DataframeToDatabricksComponent` (adopted for literal tables with drift on, CDC included when the table has key columns, see above) |
| Table-to-table replication (multitable origin to a warehouse) | `SlingReplicationAssetComponent` (bring a Sling replication YAML) |
| `AmazonS3DSource` to a table | `ObjectStoreCopyAssetComponent` (`source_url: s3://...`, `dest_table`) with `s3_monitor` |
| `MysqlDSource` (MySQL Binary Log) | `CdcEventsToDataframeComponent` + a STOPPED `MySQLCDCMonitorSensorComponent` (registry 0.10.232): the sensor reads the binlog each tick and starts a generated job (changes asset + pipeline); Include/Ignore Tables, Initial Offset, Start from Beginning and max batch size carry over; each change reaches the record graph in the stage's shape (`/Type /Table /Database /BinLogFilename /BinLogPosition /Data` or `/OldData`, `sdc.operation.type` 1/2/3). An update's before image is not carried. Metadata columns are prefixed `_sdc_` (`metadata_prefix`, `on_metadata_collision: fail`, registry 0.10.234), so a source column named `table` or `schema` keeps its value; integer columns with nulls stay integers (nullable `Int64`). Run with a monitor-shaped batch, not against a MySQL server |
| `HiveMetadataDProcessor` + `HdfsDTarget` + `HiveMetastoreDTarget` (+ `HiveQueryDExecutor`) | For one literal table: `HiveTableSyncComponent` (create the EXTERNAL Parquet table, add columns and partitions from the typed frame) -> `DataframeToParquetComponent` (WebHDFS, `{row.<col>}` partition directories) -> `HiveQueryAssetComponent` (`INVALIDATE METADATA`, impyla); registry 0.10.232. A table named per record, partitions from expressions, or another executor query keep the stubs, with the reason. Files are Parquet; each run adds `sdc-<run id>.parquet` (`{run_id}` in `file_path`, registry 0.10.234), as the Hadoop FS destination added files |
| `HdfsDTarget`, Hive stages (other shapes) | Object storage or the warehouse; no Hadoop in the target |
| Encrypt / decrypt fields | `runtime.crypto_fields` / `encrypt_value` / `decrypt_value` via `--override`; see *Encryption* below |
| Groovy / JavaScript evaluators | Rewrite as Python and pass it with `--override`. The script text is kept in the manifest notes |
| Jython evaluator | Translated (runs under CPython); see the catalog |

Other stage types not translated: JDBC Tee, HBase and Redis lookups, the Spark processor, Aggregator, Delay, the Encrypt and Decrypt Fields stage (see Encryption). Also not translated: Transformer/Spark stages
, MongoDB, REST client, Kafka producer, ...) have no translation yet and are reported as stubs.

## Delimited text

Read as Data Collector reads it (`runtime._parse`): every value is text and an empty one is `""`, not null (unless Parse NULLs is on). A row **shorter** than the header leaves its last fields missing; a **longer** one is an error record, or gives `_extra_01`, `_extra_02` when extra columns are allowed. A record of more characters than Max Record Length (1024 by default) is an error record. A byte-order mark stays in the first field's name. Without a header the fields are `0`, `1`, `2`; a blank header name becomes `empty-<position>`. Lines to Skip are left out before the header is read. Error records of an origin are counted in `error_records` and the run goes on.
The `--dataframe-route` reads and writes delimited files with polars, which differs in these cases; `MIGRATION.md` says so.

## Expression language (EL)

Translated: `${...}` with `record:value/valueOrDefault/attribute/attributeOrDefault/exists/eventType`, `str:` (`toLower toUpper trim length substring
concat replace replaceAll contains startsWith endsWith matches regExCapture indexOf truncate isNullOrEmpty`), `math:` (`abs ceil floor round max min`),
`time:now`, `file:` (`fileName parentPath pathElement removeExtension`), `f:` (Field Mapper context), `uuid`, `YYYY() MM() DD() hh() mm() ss()`,
runtime parameters by name, `SECONDS MINUTES HOURS DAYS`, the operators `== != < > <= >= && || ! ? : + - * / %` and `eq ne lt gt le ge and or not empty div mod`.
Any other function raises Untranslatable and the stage becomes a stub.

## Scripting: JavaScript, Jython and Groovy

Order of preference: **transpile to Python**, then a native component, then run the script in an engine.

| Evaluator | What the converter does | Fallback |
|---|---|---|
| JavaScript | **Transpiled to a Python module** (`scripts/<stage>.py`, via `jstopy.py`; JavaScript semantics such as truthiness, `+`, `==` versus `===`, `undefined` versus `null`, string and array methods come from `jsrt.py`). No JavaScript engine at run time. A construct the transpiler does not handle (`this`, getters, destructuring, labels, `new Date`, `x++` inside an expression, ...) raises *Unsupported* and the stage runs in QuickJS instead, with the reason in the report. | QuickJS (in process). StreamSets uses Nashorn (ES5.1); records cross as JSON, so dates, decimals and bytes arrive as strings; Java objects do not exist. |
| Jython | Runs under CPython (Python 2 syntax and Java imports fail). | none |
| Groovy | Runs on the real Groovy (JVM): `groovy` on PATH or `SDC_GROOVY`. There is no Groovy transpiler: it could not be validated without a JVM. | the script-evaluator component (ask #15) |
| Custom Java stages | Not translatable. | rebuild by hand |

How the JavaScript transpiler is checked: `tests/test_js_transpile.py` runs 33 snippets in QuickJS and as transpiled Python and compares output records, error counts, events and state; 40 tests in all.
With `SDC_JS_CORPUS=<folder of exports>` it also compares every real script that transpiles on random inputs: **all 25 scripts in the 27-pipeline sample transpile, and all 25 match QuickJS** (on random inputs only 11 produced output records and 9 produced error records, so this is
evidence, not proof). The generated Python is meant to be read and kept: review it like inherited code.

All evaluators get the scripting objects (`records`, `output.write`, `error.write`, `state`, `log`, `sdcFunctions` / `sdc.createRecord`, `sdc.createEvent/toEvent`) and keep `state` across batches within a run.

## Encryption, decryption and hashing

**Encrypt and Decrypt Fields is translated, and its ciphertext is compatible in both directions** (checked against Data Collector 6.4.1: `tests/test_sdc_crypto_parity.py`).
What the real stage does, as observed:

- Ciphertext is a standard **AWS Encryption SDK message** (default suite `AES_256_GCM_IV12_TAG16_HKDF_SHA384_ECDSA_P384`, which is a *non-committing* suite).
- With the **User Supplied Key** provider, the key provider id is `JceMasterKeyProvider`, the key id is the stage's *Key ID*, and the key is the Base64 AES key (16, 24 or 32 bytes).
- The **plaintext is the value's text in UTF-8** (`42`, `2.5`, `true`), and the **field type is in the encryption context** as `SDC_FIELD_TYPE` (STRING, INTEGER, LONG, DOUBLE, BOOLEAN, DECIMAL, BYTE_ARRAY), next to your own context entries and the SDK's signing key. Decryption restores the type from there.
- The Python SDK refuses non-committing suites by default; reading and writing StreamSets-compatible data needs `CommitmentPolicy.FORBID_ENCRYPT_ALLOW_DECRYPT`. `runtime.py` sets that and says why. It is a deliberate weakening of the SDK's key-commitment default, for compatibility only; a project that
  only ever writes new data can use the SDK default and a committing suite.

So **data StreamSets encrypted can be read after the move, and data the converted code encrypts can be read by StreamSets**, given the same key, key id and context. `runtime.encrypt_value`, `decrypt_value` and the stage `crypto_fields` implement this; the translated stage
reads the Base64 key from `SDC_SECRET_<STAGE>_KEY` (the export drops it).

Not covered: the **AWS KMS** provider is translated (the SDK's KMS provider is interoperable by design) but was not exercised, since there was no AWS account in the tests; **date and time fields** are not supported yet (their plaintext form was not checked); the `cipher` setting is not applied
(the SDK's default suite is used; decryption reads any suite); data-key caching and frame size have no effect.

Other stages in this family: **Field Hasher** is translated for in-place and target-field/header hashing with MD5, SHA1, SHA256, SHA512 (hash of the field's **native bytes**: integers as 4 little-endian bytes, 8 past 32 bits; doubles as 8; strings as UTF-8; checked against 3.18.1 and 6.4.1);
whole-record hashing and MURMUR3_128 are stubs. **Field Masker** is translated for variable length, fixed length (ten `x`), custom (`#` shows the character) and regex (groups to show; a value that does not match is left as it is).

## Verified against a real Data Collector (3.18.1)

`tests/test_sdc_parity.py` feeds the same records through the same stage configuration in a running Data Collector (REST preview) and in the converted runtime. 14 cases pass.
The first run found **six real differences, all fixed**, and confirmed a number of assumptions:

| Found by running the real engine | Fixed |
|---|---|
| Splitter: a value with fewer parts than split fields is a **record error** (not nulls) | yes |
| Field Flattener names list elements with the separator (`l.0`), not `l[0]`; `flattenInPlace` flattens inside the field (`o = {k, "d.deep"}`) | yes |
| Field Masker REGEX: a value that does not match is **left as it is** (not masked) | yes |
| Field Hasher hashes a field's **native bytes**: an integer as 4 little-endian bytes (8 past 32 bits), a double as 8, a string as UTF-8; the property names are the `hasherConfig.*` schema | yes (in place and to a target field/header) |
| Base64 works on **byte arrays only**: a string field is a record error | yes |
| List Pivot puts the pivoted field at the **end** of the record | yes |
| Dedup adds its own `Info[...].hash` header attribute (ignored by the comparison) | noted |
| Field Merger: both fields must be maps or both lists (else a record error); the source field is **moved**; lists append after the target's items; maps merge and a clashing key is a record error unless Overwrite is on | yes (new stage translation) |
| XML Parser output shape: attributes as `attr|name`, text as `value`, children grouped by tag into **lists of maps**; no delimiter gives the document's content; a delimiter with FIRST_ONLY, ALL_AS_LIST or SPLIT_INTO_MULTIPLE_RECORDS | yes (new stage translation) |
| Field Replacer (6.x, replaces Field Value Replacer): `replacement` is an **expression evaluated per record** with a typed result; ADD_FIELD / CONTINUE / TO_ERROR for a missing field | yes (new stage translation) |
| Local Lookup: a key with no entry leaves the field **unset** (not null) | yes |
| Log formats: Common and Combined Log Format use the **grok field names** (`clientip, ident, auth, timestamp, verb, request, httpversion, rawrequest, response, bytes`; combined adds `referrer`, `agent`, quotes included); parsing into `/` **replaces** the record; a group that did not match is null. The 6.x service property names are `logParserServiceConfig.*` (grok patterns in `grokPatternList`) | yes |
| Scripting stages: `userParams` (script parameters, `sdc.userParams`) exists on Jython, JavaScript and Groovy; in JavaScript (Nashorn) **record lists and maps are Java collections** (`list.add`, `size`, `get`; `map.put`, `get`, `containsKey`) and `list.push` does not exist; in Jython `/` on two integers is **integer division** | yes (all three supported; the Jython division is emulated by rewriting `/`) |
| **JDBC and S3 stages against real Postgres and MinIO** (5 cases): the multitable origin, JDBC Lookup (mappings `columnName`/`field`, FIRST_ONLY / SPLIT_INTO_MULTIPLE_RECORDS / ALL_AS_LIST, SEND_TO_ERROR / PASS_RECORD_ON), the JDBC destination (columns matched by name, extra fields dropped) and the JDBC Query executor give the same rows and side effects; the S3 origin reports `Name` as the full object key, sets the object's metadata as record attributes (`ETag`, `Content-Length`, `Content-Type`, `Last-Modified`) and emits `new-file` and `finished-file` events | yes (attributes and events aligned; custom endpoints and path-style addressing added) |
| **6.x property names moved**: JDBC connection settings are `hikariConfigBean.connection.connectionString / .username / .password` (older: `hikariConfigBean.connectionString`); JDBC destination, lookup and executor settings sit under `jdbcTargetConfigBean.*`, `jdbcLookupProcessorConfigBean.*` and `config.*`; S3 credentials and endpoint under `s3ConfigBean.s3Config.connection.awsConfig.*` / `awsRegionConfig.nonRegionalEndpoint`; Databricks under `config.destinationConfig.connection.*`; Base64 `fieldsToEncode` / `fieldsToDecode`; Field Hasher `hasherConfig.*`; Field Replacer `conf.rules`. The translators read both generations | yes (the first IBM trial export showed a 6.x JDBC stage being refused for exactly this) |
| Confirmed: Expression Evaluator arithmetic, `/` versus `div`, string concatenation with null, ternary, `substring`, `record:exists`, missing fields, header attributes; Field Remover (KEEP/REMOVE, nested paths), Field Renamer, Field Type Converter (numbers, boolean, long), Stream Selector with a default lane, Field Order, Dedup, JSON Parser, Masker (variable, fixed, custom) | n/a |

Data Collector also publishes its own **stage definitions** (`/rest/v1/definitions`, readable without activation): every property name, default and enumeration of every installed stage and the full
EL function catalog (299 functions). Property names in the translators were checked against it for the stages installed in the 6.4.1 image, which found the Field Hasher schema change. `docs/PARITY.md` has the setup.

## Which pipelines can run in Dagster at all

Each pipeline is classified in the report (`workload:` line, and `shape` in the manifest):

| Shape | Meaning | What happens |
|---|---|---|
| **batch** | bounded origins (files, tables, queries); a Transformer pipeline in STREAMING mode over file origins counts | converts and runs as a Dagster run |
| **polling** | continuous in StreamSets but readable as micro-batches: Directory, File Tail, Kafka consumer, Elasticsearch, MongoDB, HTTP polling, Jython origin | converts; schedule the asset at the polling interval |
| **unbounded** | a stream that never ends with no micro-batch reader here: CDC (Oracle, PostgreSQL, SQL Server; MySQL binlog is now micro-batches on `mysql_cdc_monitor`, shape polling), HTTP/TCP/UDP/WebSocket servers, queues | stays in StreamSets (tier 1, observe it) or is redesigned; a Dagster run is a batch |

On the 14 IBM trial pipelines: 10 batch, 1 polling, 2 unbounded (both CDC); three of the four Transformer pipelines are in BATCH mode and the fourth reads files. Most "streaming" estates are mostly batch or polling.

## Transformer (Spark) pipelines: registry components

A Transformer pipeline is a DataFrame job, so the converter emits it as `defs.yaml` for the registry's **`polars_pipeline`** (named steps with file sources, `ref` joins, csv/parquet sinks) and **`dataframe_to_json`** (JSON output), one asset per destination carrying only the steps that feed it
(`components_emit.py`; tested end to end in `tests/test_transformer_components.py`: the generated project is loaded by Dagster, run, and its CSV and JSON output compared).

| Transformer stage | Component op |
|---|---|
| File origin (JSON, CSV, Parquet) | `source: {kind: file, path, format}` (JSON is read as JSON Lines, Spark's default) |
| Join (column list) | `join` with `right: {ref}` (INNER/LEFT_OUTER/RIGHT_OUTER/FULL_OUTER) |
| SQL Evaluator | `with_columns` expressions (Spark SQL run by Polars' SQL: functions can differ, e.g. `monotonically_increasing_id()` is Spark-only) |
| Selector | one `filter` step per lane; `default` becomes NOT of the other predicates |
| Aggregate | `group_by` with `aggregations` (AVG, SUM, COUNT, MIN, MAX) |
| Sort | `sort` |
| Repartition | dropped |
| File destination CSV / Parquet | `sinks: [{kind: csv|parquet, path}]` |
| File destination JSON | `dataframe_to_json` (JSON Lines) |

Not covered, so the pipeline falls back to the record graph and its Spark stages become stubs: **Slowly Changing Dimension** (no `scd` op), **Scala** evaluator, raw-data origins (no inline source), other file formats, join conditions that are not column lists.
Differences stated in the report: Spark writes a directory of part files, this writes one file; write mode APPEND is not applied; join column prefixes are not applied; a streaming-mode pipeline runs as a batch.
`pyspark_pipeline` is the Spark-faithful alternative when Spark semantics matter more than a lightweight run.

## Verified and not verified

Property names for Base64, Field Value Replacer, List Pivot, Dedup, JSON/Log/XML parsers, Field Merger and Jdbc Lookup (`query`) come from Data Collector's own default-config test pipelines (versions 1.1 to 2.2); defaults prove names, not behaviour, so each behaviour comes from IBM's documentation or is flagged above.

Verified against the six real Data Collector exports in `tests/fixtures/sdc` (schemaVersion 6): the envelope (`pipelineConfig`, `stages`,
`inputLanes/outputLanes/eventLanes`, `configuration` as name/value pairs, `services[].configuration` for data formats, `constants`, `badRecordsHandling`),
and the configuration property names of every translated stage above.

Not verified, so check on a real run before trusting parity:

- The expression rules in `el-coverage.md` were read in the open-source Data Collector code, not run. `str:matches` is a whole-string match; `str:regExCapture` finds the first match anywhere and gives null without one. An earlier claim here that both were confirmed as whole-string matches on 3.18.1 came from a case in which every record went to error, so it compared nothing.
- The S3 origin's `Name` header is taken to be the object key including the prefix (the sample pipelines' regexes only work if it is).
- That a batch origin's `no-more-data` event arrives after the last batch; and that event-lane records reach a stage only after the origin's last batch of that file.
- Error handling: `TO_ERROR` records are counted (asset metadata `error_records`) but not written anywhere; `STOP_PIPELINE` raises.
- Field Flattener with a root target (`/`) names the flattened fields without the parent's name (`/Data/id` becomes `/id`); with another target it prefixes the parent. The CDC-to-Delta sample only makes sense that way, but it is inferred from the pipeline, not from documentation.
- The MySQL binary-log origin's record shape (`/Table /Type /Data /OldData`, header `sdc.operation.type`) in `tests/overrides/cdc_feed.py` is assumed from the sample pipeline's field names; `rt.cdc_frame_origin` builds the same shape from the registry's `cdc_events_to_dataframe` frame (adds `/Database`, `/BinLogFilename`, `/BinLogPosition`), so it is also assumed.
- The Delta Lake stage's behaviour beyond the SQL-write translation (null defaults, newline replacement, trimming, COPY INTO atomicity) is not reproduced.
- Jython and JavaScript scripts run under CPython / QuickJS; whether a given script behaves the same is a per-script review. 19 of the 25 JavaScript scripts in the 27-pipeline sample run on a trivial record; the other 6 raise on missing input fields or an unsupported API, so they were not shown to be correct.
- HTTP: `ARRAY_OBJECTS` is taken from a destination's own `jsonMode`; the `MULTIPLE_OBJECTS` form (one object per line) and the response handling are assumed.
- Transformer (Spark) pipelines load, but none of their stages is translated, and no real Transformer export was available.
- Control Hub export archives are read (`.zip` of pipeline JSON); the Control Hub job and schedule objects are not parsed.
- Kafka and Geolocation are tested against a fake client and a generated `.mmdb`, not a broker or MaxMind's database.
