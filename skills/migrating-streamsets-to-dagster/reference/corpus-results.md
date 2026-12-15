# Corpus results

The only public StreamSets pipelines found are six Data Collector samples (`tests/fixtures/sdc`, Apache 2.0, from the `pipeline-library` repository).
There is no larger corpus and no Transformer export, so these numbers describe the converter on six pipelines, not on an estate.

| Pipeline | Stages | Translated automatically | By hand | Runs end to end (`tests/`) |
|---|---|---|---|---|
| AWS Marketplace Data - Disbursed | 7 | 7 | 0 | yes: in-memory S3, SQLite; event-driven executor retires older rows; a second run reads nothing new |
| AWS Marketplace Data | 11 | 10 | 1 Groovy evaluator (`tests/overrides/forward_fill.py`) | yes, with the override |
| MySQL Schema replication to Delta Lake | 5 | 5 | 0 | yes: every table copied, pipeline ends on the `no-more-data` event |
| Salesforce Accounts to Databricks Delta Lake | 2 | 2 | 0 | yes, against a fake Salesforce client; a second run reads only new accounts (stored offset) |
| MySQL CDC to Delta Lake | 7 | 7 (registry 0.10.232: the origin runs as `mysql_cdc_monitor` + `cdc_events_to_dataframe`) | 0 | yes: a monitor-shaped batch through the generated job applies inserts, an update and a delete by key (`tests/test_registry_0_10_232_routes.py`). Not run against a MySQL binlog |
| Drift Synchronization for Hive | 5 | 1 (with a literal table name, all 5: `hive_table_sync` + `dataframe_to_parquet` + `hive_query_asset`, 0.10.232) | 4 Hive/HDFS stages retired by hand (`tests/overrides/`): the sample names its table per record, which the registry route does not cover | yes, with the Hadoop half replaced by a local file; and with a literal table, the registry route against SQLite, a local directory for WebHDFS and a faked HiveServer2 |

Every Delta Lake run writes to SQLite, standing in for Databricks: the generated SQL is tested, the Databricks dialect and COPY INTO semantics are not.
"Runs end to end" means the converted stage graph moves the data the way the tests describe; it has not been compared with a real StreamSets run.

## Training and held-out data, and what the numbers are

Every corpus below was read while the converter was being built, so **all of it is training data**: the six samples (`tests/fixtures/sdc`, also the regression fixtures), the 27 public exports (read to learn property names and shapes; their stage counts rose as fixes were made against them), the 17 default-config pipelines, and the 14 trial exports. There is **no held-out set**, so there is no held-out headline number: the 99% above is coverage of training data, not a prediction for a new estate. A held-out measurement needs exports nobody read while fixing; set some aside before the next round and report that number first.

Cap units per source. The vendor's 14 pipelines are 14 of the 27 public exports and dominate the JavaScript and HTTP stage counts; any percentage over that sample should be reported per source or with at most a few pipelines from one source. The 27 are not redistributed, so a capped figure cannot be recomputed from this repository.

Report comparisons with the five verdicts in `docs/PARITY.md` (equivalent, equivalent-with-differences, fails-the-same-way-as-the-source, source-could-not-run, not-comparable). The rows above marked "Runs end to end" are runs of the converted graph against fakes and local services, not comparisons with a real Data Collector: they are `not-comparable`, not `equivalent`. The regression snapshot (`reference/regression-snapshot.json`) covers only the six committed samples and records converter output, not parity.

## A second sample: 27 other public exports

27 more pipeline exports from public GitHub repositories (tutorials, demos and one vendor's agent pipelines, 14 of the 27) were used to learn real property
names and to test shapes the six samples lack. They are not redistributed. Their stages were converted, not run against the sources they name.

| After | Stages translated | Pipelines with a stub |
|---|---|---|
| First pass (six samples' stages only) | 100 of 196 (51%) | 19 of 27 |
| JavaScript, HTTP and vendor HTTP destination, Jython origin, Local Lookup, date conversion, `time:` functions | 174 of 196 (89%) | 19 of 27 |
| File Tail, LOG format, SDC_JSON, Geolocation, Field Mask, Kafka consumer and producer, raw data | 187 of 196 (95%) | 4 of 27 |
| Elasticsearch, MongoDB (through the registry's resources), HTTP origin, older Geolocation schema | 192 of 196 (98%) | 1 of 27 |
| JDBC lookup, Groovy (JVM), Dev Simulator, Base64, Field Value Replacer, pivot, dedup, parsers, XML flattener | 194 of 196 (99%) | 0 of 27 (all 27 have no stubs; 2 JDBC lookups are templates with no query configured and are refused) |

Translated is not correct: a script stage that translates still has to be reviewed (the 25 JavaScript scripts run in QuickJS; 19 ran on a trivial record, 6 raised).
What is left (2 stages): two JDBC lookups whose query is empty, i.e. template stages nobody configured; they stay stubs on purpose.

Correction: the Elasticsearch origin and destination, MongoDB origin and HTTP Client origin translations (the fourth row) were deleted by a later commit (`7447661`) and those stages stubbed with "has no translation yet" until they were restored; the 192 and 194 counts above hold again only from that restore on. No test caught it because none of the six samples has those stages: `tests/fixtures/registry_stages` (synthetic, one pipeline per stage kind) and `reference/regression-snapshot-registry-stages.json` now guard them, and the snapshot also fails when a stage that ran on a registry component goes back to generated code. The 27 exports were not re-converted for this note (they are not in the repository); the counts are as recorded before the deletion.

Since the restore, an Elasticsearch origin in incremental mode with a numeric initial offset and a `range`/`gt` offset clause runs as the registry's `elasticsearch_reader` (an upstream asset) instead of the runtime's `es_origin`; how many of the 27 exports' Elasticsearch origins have that shape was not re-measured. MongoDB origins stay on the runtime (`mongodb_reader` compares numeric offsets only; the stage's offset types are ObjectId, string and date).
The vendor's 14 pipelines inflate the JavaScript and HTTP counts: a different customer's mix will differ.
The 99% counts stages the converter produces code for. Kafka, Geolocation, Elasticsearch, MongoDB, HTTP, Groovy and the scripting stages were run only against fakes, in-memory databases, local servers
and trivial records, never against the real systems (the Groovy evaluator not yet against a JVM); the Encrypt/Decrypt stage did not appear in any sample (it is translated since, and checked against Data Collector 6.4.1, see `mapping.md`).

JavaScript evaluators in the 27-pipeline sample: **25 of 25 transpile to Python** (`jstopy.py`) and match QuickJS on random inputs (see *Scripting* in mapping.md); the stages that used to be QuickJS-only are now plain Python modules.

A further 17 pipelines are Data Collector's own default-config test pipelines (versions 1.1 to 2.2, every stage with its defaults). Converting them is a robustness check, not a coverage number:
all 17 convert without error and every unconfigured or untranslatable stage becomes a stub with its reason.

Gates on the six samples' generated project: 1 (compiles), 2 (loads), 3 (units match) pass; gate 4 dry run: 1 ok, 5 fail on a stub as designed, 0 unexpected.

## Could registry pipeline components run these pipelines?

`components_plan.py` maps each pipeline's stages onto the ops of `polars_pipeline` / `warehouse_pipeline` and says what has no op yet (it plans; nothing is generated from it).
**1 of 6** sample pipelines (Salesforce to Delta Lake: a select) and **1 of 27** public ones are fully covered. Ops that map today: select, drop, rename, cast (46 uses on the public pipelines).
Biggest gaps on the public pipelines: Expression Evaluator needs EL translated to SQL (32 stages), script evaluators (31), vendor/HTTP destinations (20), lookups (8), Field Order (6), geolocation (2).

## Real exports from an IBM StreamSets trial (14 pipelines)

Fourteen sample pipelines exported from a trial Control Hub (10 Data Collector, 4 Transformer; not redistributed). With the first version of the Transformer route: **30 of 81 stages translate** as record-graph stages;
the Data Collector ones are stopped by CDC origins (Oracle, PostgreSQL, Salesforce subscription), Snowflake and ADLS Gen2 destinations, Avro output, TensorFlow and HDFS; **all four Transformer pipelines had 0 translatable stages** as record graphs
because their stages are Spark DataFrame operations. With the components route, **Retail Inventory (join, aggregate, repartition) now converts to registry components**; the two Slowly Changing Dimension pipelines and the Scala UDF pipeline do not
(no `scd` op, raw-data origins, Scala).
