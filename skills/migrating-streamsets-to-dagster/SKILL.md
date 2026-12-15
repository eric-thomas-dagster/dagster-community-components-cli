---
name: migrating-streamsets-to-dagster
description: Guide for migrating StreamSets Data Collector (and Control Hub) pipelines to Dagster. Use when the user mentions migrating, porting, converting or moving off StreamSets (Data Collector, Transformer, IBM StreamSets, Control Hub jobs) to Dagster, wants to assess such a migration, or asks what a StreamSets construct (origin, processor, Stream Selector, Expression Evaluator, event lane, offset, CDC origin, job) maps to in Dagster. Load dagster-expert alongside this skill for Dagster specifics.
---

# StreamSets to Dagster migration

Migrate honestly and incrementally: StreamSets stays authoritative until parity is shown, every source object gets an explicit disposition, and semantic differences are documented, never papered over.

A deterministic CLI enumerates and converts (so completeness does not depend on you); you handle the judgment calls the converter flags.

## Install first

Before anything else, in the skill directory:

```
uv sync --extra dev          # the converter CLI `streamsets-to-dagster`, plus what its tests need
```

| You use | Also install (in the generated project; `convert` writes its `pyproject.toml`) |
|---|---|
| any generated project | `dagster`, `sqlalchemy`; `uv sync` in the output directory |
| registry components (tier 1b, HTTP/Kafka sink assets, `--dataframe-route`, Transformer route) | `dagster-community-components>=0.10.206` (the converter's `--dataframe-route` output was run against 0.10.206), plus `polars`, `pandas`, `pyarrow` |
| Routes that need registry **0.10.227 to 0.10.229** (generated projects using any of them pin `dagster-community-components>=0.10.229`) | the S3 origin (`aws_s3_resource`, plus `dagster-aws` and `boto3`), a Delta Lake destination on `dataframe_to_databricks` (plus `databricks-sql-connector`), the MongoDB origin on `mongodb_reader` and destination on `mongodb_writer` (plus `pymongo`), the Elasticsearch origin and destination (plus `elasticsearch`), the JDBC Query Consumer on `database_query`, JDBC Producer UPDATE/DELETE/UPSERT, Snowflake destination (plus `snowflake-connector-python[pandas]`), S3 destination (plus `boto3`, `s3fs`), the Salesforce origin (`salesforce_resource`, SOAP login) |
| S3, JDBC, Salesforce, Delta Lake origins and destinations | the database driver (`pymysql`, `psycopg2-binary`, ...), `databricks-sqlalchemy`; JDBC, Delta Lake and Snowflake stages also need `dagster-community-components` (their engine comes from its `SQLUrlResource`) |
| JavaScript evaluators | `quickjs` (only to compare against the transpiled Python) |
| Kafka, Elasticsearch, MongoDB | `confluent-kafka` / `kafka-python`, `elasticsearch`, `pymongo` |
| Encrypt/Decrypt Fields, Geolocation | `aws-encryption-sdk`, `maxminddb` |
| parity tests against a real engine | a running Data Collector and `SDC_PARITY_URL` (`docs/PARITY.md`); without it those tests skip |

Check names and signatures of registry components against the installed package, never from memory.

## The fact that shapes everything

StreamSets pipelines are *record streams*: a pipeline is usually a continuously running job, and its origins resume from stored offsets. A Dagster run is a *batch*. So a pipeline is one of:

| Pipeline shape | Dagster |
|---|---|
| Batch ingest/ETL (S3 or files, JDBC tables, Salesforce query) that ends with `no-more-data` | Tier 2: an asset that runs the stage graph once per materialization, on a schedule or sensor |
| Continuous (CDC, Kafka, HTTP server, directory spooling, file tail) | Tier 1: keep it running in StreamSets and observe it. Or redesign as micro-batch (a decision for the customer, not the converter). The MySQL Binary Log origin already converts to micro-batches: a STOPPED `mysql_cdc_monitor` sensor plus `cdc_events_to_dataframe` (registry 0.10.232) |

## Pick a tier first

| Tier | What it is | Use when |
|---|---|---|
| 1. Observe and orchestrate | The registry `StreamSetsWorkspaceComponent` (`dagster-community-components`) wraps Control Hub jobs as assets: `action: start` ensures the job is running, a sensor observes status changes, an asset check asserts it is `ACTIVE`. StreamSets still does the work. | You want StreamSets jobs in Dagster's graph and alerting now, with nothing converted. First phase for every estate, and the end state for continuous pipelines. Jobs are declared by id (`jobs:`), because no list-jobs call is verified. |
| 1b. Engine direct (no Control Hub) | `convert --engine-tier1 noop|start` also writes `defs/streamsets_engine/defs.yaml`: the registry `StreamSetsEngineComponent` (0.10.187) with one asset per Data Collector pipeline (`pipeline_id` from the export), a status sensor and a running check. `noop` observes, `start` makes materializing start the pipeline. Fill `STREAMSETS_ENGINE_URL` / `_USERNAME` / `_PASSWORD`. Data Collector only (not Transformer). | The engine runs with no Control Hub in front of it. Loading and asset listing are tested in the component's demo mode; start/stop against a live engine is not run by this skill's tests. |
| 2. Native | This skill's converter: batch pipelines become Dagster assets | You want Dagster to own execution and to retire the StreamSets pipeline |

When a Data Collector pipeline's only destination is an HTTP Client or Kafka Producer with static settings, a JDBC Producer writing a literal table, or a Delta Lake destination writing one literal table with data drift on (CDC too, when the table has key columns), tier 2 emits **two assets**: the converted record graph (returns a DataFrame) and the registry `DataframeToHttpComponent` / `DataframeToKafkaComponent` / `DataframeToTableComponent` (`if_exists: append`, `match_table_columns: true`, URL from `SDC_SQLALCHEMY_URL_<STAGE>`) / `DataframeToDatabricksComponent` (`mode: append`, `merge_schema: true`; host, warehouse id and token from `SDC_DATABRICKS_HOST_<STAGE>`, `SDC_DATABRICKS_WAREHOUSE_<STAGE>`, `SDC_SECRET_<STAGE>_TOKEN`; needs registry 0.10.227) that writes it. Registry 0.10.227 adds more such sinks: JDBC Producer UPDATE/DELETE/UPSERT (`dataframe_to_table` `operation`, `key_columns: auto`, each record's `sdc.operation.type`; 0.10.228), Delta Lake CDC (`mode: upsert`, `operation_column` from `sdc.operation.type`), Snowflake (data drift as `merge_schema`, 0.10.228), MongoDB (`mongodb_writer` upsert), Elasticsearch (`elasticsearch_asset`, per-row index and op type, basic auth) and S3 with a literal bucket (`dataframe_to_s3`, `{row.<column>}` keys, gzip, custom endpoint); an XML Flattener feeding such a sink runs as `xml_parser` (`flatten_style: xml_flattener`) between the two; `reference/component-coverage.md` lists the conditions. A Delta Lake destination in CDC mode without key columns, with a table expression, with drift off or in `hive_metastore` stays on `rt.delta_target`, and its caveat says which. Gate 4 does not run that sink asset in dry mode (it would really send); `sink_components.json` lists it.

When a pipeline's only origin is a MongoDB origin (offset type OBJECTID, STRING or DATE; no separate authentication; connection string from the environment; no event lane), it runs as the registry `MongodbReaderComponent` with `offset_type` (registry 0.10.227): an OBJECTID initial date becomes the ObjectId StreamSets builds from it, a DATE becomes ISO 8601. When a pipeline's only origin is an Elasticsearch origin in incremental mode with a numeric initial offset and a query of the shape `{"query": {"range": {<offset field>: {"gt": ${OFFSET}}}}}` (alone or one clause of a bool), the origin runs as the registry `ElasticsearchReaderComponent`, an upstream asset that keeps its own offset; the record graph reads its DataFrame (`rt.frame_origin`). Gate 4 does not run the reader (it would query the cluster) and runs the pipeline asset with an empty input; `origin_components.json` lists it. With registry 0.10.227 that also covers basic auth, date and string offsets and other query shapes (`query_mode: substitute`), and a JDBC Query Consumer in incremental mode runs as `database_query` (`offset_column`). Anything else (AWS SigV4, full mode, event lanes) stays on the record-graph origin.

`convert --dataframe-route` (opt-in) emits one registry `polars_pipeline` for linear pipelines whose every stage it can express (see the wishlist, section 1b); anything else stays a record graph. It is not compared with a real Data Collector.

## Hard rules

1. **Stubs must be loud, never quiet.** Every stage is translated, translated with a stated caveat, or a stub. A stub keeps its place in the graph, and a pipeline that holds one **fails before it reads any data** with `SDC-CAVEAT: <stage>: <reason>`. A body that succeeds while skipping a stage is never acceptable.
2. **No silent omissions.** Every manifest unit (each pipeline, and each untranslated stage) ends `complete` or `deferred (reason)`. `status summary` exits nonzero otherwise. Run it before claiming done.
3. **Never copy a secret.** The loader drops credential-named runtime parameters and literal credential values in stage properties (an export's `constants` often hold real passwords). Generated code reads `SDC_SECRET_<NAME>`. If a secret appears in output, that is a loader bug: fix the class.
4. **Do not invent StreamSets semantics.** `reference/mapping.md` lists what is verified and what is assumed. Anything outside it is checked against IBM's documentation or a real export first, and the finding is recorded.
5. **Fix classes, not instances.** If the same pattern fails repeatedly, fix the converter, regenerate, re-validate.
6. **Hand-written code is labelled.** A stage replaced with `--override` is a REVIEW unit, not a translation. Write it with a test; the original script or stage config stays in the manifest.
6a. **State losses plainly.** Offsets, error destinations, event handlers, batch sizes and execution mode are listed as behavior changes in the report.
7. **Prefer registry components.** When a stage recurs and the registry has a component for it (Salesforce, Kafka, Delta, Sling replication, S3 to database), use it instead of growing generated code (`reference/mapping.md`, `reference/component-wishlist.md`).
8. **Resource first.** A stage that calls a service (database, HTTP, cloud storage, SaaS API, broker) uses a Dagster resource: a `*_resource` component from the registry (`sql_url_resource`, `aws_s3_resource`, `http_resource`, `kafka_resource`, `elasticsearch_resource`, `mongodb_resource`, `salesforce_resource`, `snowflake_resource`, `databricks_sql_resource`), or an integration-library resource. The call itself is plain Python inside the asset. A small shim or a loud stub is the last resort. Today: JDBC stages (origin, lookup, producer, query executor) and the SQL path of the Delta Lake and Snowflake destinations get their engine from the registry `SQLUrlResource` (`get_engine()`; statements go through `sqlalchemy.text`, not `execute()`, so a literal `%` reaches the database as written); Elasticsearch and MongoDB stages use `ElasticsearchResource` / `MongoDBResource`, an Elasticsearch origin with a numeric offset runs as the `elasticsearch_reader` component and a MongoDB origin as `mongodb_reader`; the S3 origin's client comes from the registry `aws_s3_resource` (path-style through `addressing_style`); the MySQL Binary Log origin runs as `mysql_cdc_monitor` + `cdc_events_to_dataframe`, and Hive drift sync for a literal table as `hive_table_sync` + `dataframe_to_parquet` (WebHDFS) + `hive_query_asset` (registry 0.10.232); the HTTP Client, Kafka Producer, literal-table JDBC Producer and literal-table Delta Lake (drift on, no CDC) destinations run as sink components when they are the only destination. Still calling a library directly inside the runtime: Salesforce (simple-salesforce), the HTTP Client origin and processor and the record-graph HTTP destination (requests), Kafka in the record graph (confluent-kafka), and the Databricks dialect of the Delta Lake destination when it stays on the record graph (CDC, table expressions, drift off). `convert` writes the stage-to-resource table (`cutover/cutover-index.md`) with the environment names each one reads.
9. **Harness artifacts before converter bugs.** Before blaming the converter for a difference or a failure, check: `SDC_DRY_RUN` left on, a missing `SDC_SECRET_*`, `SDC_SQLALCHEMY_URL_*` or `SDC_PARAM_*`, a parity test that skipped for want of an engine (a skip is not a pass), the engine started without `--ulimit nofile`, a stage library not installed, an input that read nothing because a stored offset had already consumed it.

## Workflow

### Phase 0: Input

`streamsets-to-dagster convert|inventory <path>` reads Data Collector or Control Hub pipeline JSON: a file, a folder, or a `.zip` (Control Hub's export archive). `docs/migration-intake.md` says how to ask the customer for it. The export contains the full stage configuration, including any credentials in runtime parameters: ask the customer to send it through their approved channel, and know that the loader drops them.

### Phase 1: Inventory (read-only)

```
streamsets-to-dagster inventory path/to/export --out migration_manifest.json
```

One unit per pipeline and one per untranslated stage, classified MECH (expected correct), JUDG (translated with caveats, a person confirms) or NONE (no automatic translation).

### Phase 1.5: Go/no-go

MIGRATION.md ends with a per-pipeline **Needs your input** checklist (kept in the manifest, so `report` reproduces it). Put those questions to the customer, above all: which pipelines are continuous, what triggers each batch pipeline, which stages are retired. Then review the NONE units against what the team depends on (CDC, scripting stages, Hadoop/Hive). Record the outcome: migrate, migrate with conditions (the common case), or not yet with the gaps named.

### Phase 2: Convert

```
streamsets-to-dagster convert path/to/export --out-dir out --pkg my_migrated
cd out && uv sync
```

Add `--override "PIPELINE/STAGE=file.py"` (repeatable) for stages you rewrote by hand (`reference/mapping.md`). Generated: `src/<pkg>/defs/<pipeline>/pipeline.py` (one asset per pipeline, with a launchpad `dg.Config` for its runtime parameters, asset checks `no_error_records` (and `records_written` for whole-source pipelines), kinds, tags, pool, retry policy, a freshness policy, run metadata (`dagster/row_count`, column schema, a per-stage table), and a trigger: a **stopped** sensor for an S3 or Directory origin, a **stopped** schedule for other roots, `AutomationCondition.eager().allow(<upstream pipelines>)` for a pipeline that reads another pipeline's output, as an applicator rule in `defs/streamsets_automation/defs.yaml`), `defs/resources.py` (one shared `SqlConnection` per JDBC URL and user, one `S3Connection` per S3 access-key parameter), `defs/streamsets_lineage.py` (external assets for the fixed sources and destinations the pipelines name), `runtime.py`, `MIGRATION.md`, `migration_manifest.json`. No schedule is turned on: Control Hub job schedules are not in the export, so set each cron and enable it after the owner confirms the trigger. See `reference/mapping.md` (The model) for each mapping.

### Phase 3: Validate

```
streamsets-to-dagster validate out --advance --execute
```

Gate 1: generated Python compiles. Gate 2: definitions load. Gate 3: assets match the manifest. Gate 4 (`--execute`): every asset runs once with `SDC_DRY_RUN=1` (reads and writes are logged, not performed); stubbed pipelines must fail with `SDC-CAVEAT` and nothing else may fail. Dry run proves wiring, not data.

### Phase 4: Resolve units, then prove parity

For each JUDG and NONE unit: fix it, or `status defer <unit> --reason "..."`. Then run both systems on the same input and compare destination rows before cutover; the converter has never seen the customer's data. Offsets differ between the systems (see the report), so compare on a bounded input.

```
streamsets-to-dagster status summary out/migration_manifest.json
```

### Phase 4b (opt-in, per pipeline): the rewrite route

The converter translates each stage one by one; where that leaves a stub, a heavy caveat, or code nobody would write by hand, rewrite the pipeline from a spec instead. `analyze` writes a facts-only spec per pipeline (stages, record graph, event lanes, error handling, queries and scripts verbatim, parameters with secrets redacted, connection variable names, trigger, lineage, and what the converter does today); `prompt` turns each spec into instructions for Claude (with `dagster-expert` and `dagster-community-components`, the converter's project as a read-only reference draft); `accept` runs 8 gates and records the result in the manifest (`route: rewrite`). A pipeline that fails the gates is deferred and the converter's output ships.

```
streamsets-to-dagster analyze <export> --out-dir rewrite [--pipeline TITLE] [--manifest out/migration_manifest.json]
streamsets-to-dagster prompt rewrite --package <pkg> --converter-project out
# write the pipeline under src/<pkg>/defs/<unit_id>/ and tests/test_<unit_id>_behavior.py, following rewrite/<unit_id>.prompt.md
streamsets-to-dagster accept rewrite/<unit_id>.spec.json --project <project> --manifest out/migration_manifest.json
```

Gates: definitions load; the output asset keeps the converter's key, every stage-to-stage order and every declared input is kept, the trigger and retries match; queries and scripts verbatim or marked `reimplemented`; every stage, error handling, trigger and retry accounted for in a header docstring; the author's behavior test passes; no `SDC-CAVEAT` left; no secret literal; no invented import or component type. Use it for stubbed or heavily caveated pipelines and pilots; the converter stays the default. All 6 samples were rewritten once and accepted (5 by fresh agents from their prompt alone, including the 2 pipelines the converter stubs); none against a real system. What was measured is in `reference/rewrite-route.md`.

### Phase 5: Cutover

`convert` also writes `.env.example` (variable names only, never values) and `cutover/`: one checklist per pipeline and `cutover-index.md` with the connection-to-resource table. Regenerate after status changes with `streamsets-to-dagster cutover migration_manifest.json`. The tool only writes markdown. Stopping a StreamSets pipeline or job, enabling a Dagster schedule, and decommissioning are steps for a person, one pipeline at a time, each with the owner's explicit approval; the checklist lists blockers (stubs, pending and deferred units) first. Set the names in your deployment's environment configuration or secret store.

Regression guard: `streamsets-to-dagster snapshot check tests/fixtures/sdc` compares converter results with `reference/regression-snapshot.json` and exits 1 on a worse result: a class got worse, a new stub, or fewer stages on registry components (`snapshot save` re-seeds it after a deliberate change). It covers the six committed samples and says nothing about parity. `snapshot check tests/fixtures/registry_stages --snapshot reference/regression-snapshot-registry-stages.json` does the same for synthetic pipelines holding the Elasticsearch, MongoDB and HTTP origins and the Elasticsearch destination (none is in the six samples; their translations were once deleted unnoticed); the suite runs both. The registry-stages snapshot was re-seeded once for the MongoDB origin moving onto `mongodb_reader` (registry components 0 to 1). The six-sample snapshot was unchanged by the PR #135 routes (its Delta Lake stages use table expressions or CDC) and was re-seeded once for the MySQL Binary Log origin moving onto `cdc_events_to_dataframe` (its stub unit is gone and registry components went from 0 to 1, 0.10.232).

## Do not

- Do not say a pipeline is migrated because the project loads. Gates 1-4 prove structure; only a parallel run proves behavior.
- JavaScript evaluators are transpiled to Python automatically (`scripts/<stage>.py`); read the generated module before trusting it. Do not translate a Groovy evaluator by guessing: it runs on a JVM, or you read the script (in the manifest notes), rewrite it in Python with a test, and pass it with `--override`. A Jython evaluator runs as written under CPython: still read it.
- Do not assume encrypted data cannot be read after the move: Encrypt and Decrypt Fields ciphertext is compatible in both directions (user-supplied keys checked against Data Collector 6.4.1; AWS KMS not exercised). Get the key (the export drops it) and say which date or time fields are encrypted: those are not supported yet.
- Do not run a continuous pipeline as a scheduled batch without the customer's decision on lag and ordering.

## Progress reporting

Every step reports progress two ways, so whatever runs the skill (a Dagster job, CI, a person) sees it in either place:
- **stderr**: one line per update, `MIGRATION_STATUS {"skill": "streamsets", "state": "running", "phase": "convert", "units_done": 5, "units_total": 10, "percent": 50.0, "message": "convert: 5/10 complete", ...}`. This line always appears, even when no file is set.
- **a file**: set `MIGRATION_STATUS_FILE=/path/status.json`. The same JSON is rewritten atomically on each update.

`convert`, `inventory`, `validate` and every `status` command report on their own. A long step is re-sent every 30 s (`MIGRATION_STATUS_INTERVAL`). The last line says `state` `done`, or `failed` with the error. Fields: `skill`, `state` (running/done/failed), `phase` (inventory/convert/validate/run/report), `phase_index`/`phase_total`, `units_total`, `units_done`, `units_deferred`, `units_stubbed`, `percent`, `current`, `message`, `started_at`, `updated_at`. `MIGRATION_STATUS=off` turns off the stderr lines; the file is still written.

**Report your own steps too.** Between the commands, when you are working through units by hand (writing judgment code, reviewing stubs, running a unit's tests), call:

    python src/streamsets_to_dagster/migration_status.py set --skill streamsets --phase <phase> --done <n> --total <m> [--current "<unit>"] [--message "<text>"]

At the end, call it with `--state done`, or with `--state failed --message "<why>"`. The command merges into the current file and prints the stderr line. Use the same unit count as the manifest (`status summary` reports it) so the numbers stay consistent.

## Reference

- `reference/mapping.md`: stage and EL catalog, verified versus assumed.
- `reference/corpus-results.md`: what the converter does to the public sample pipelines.
- `reference/component-wishlist.md`: registry components that would remove generated code.
- `reference/component-wishlist-open.md`: open asks only (R1 to R4), with what this skill adopted from 0.10.227 to 0.10.232, including the MySQL CDC and Hive drift asks (`component-wishlist.md` is the evidence).
- `reference/rewrite-route.md`: the rewrite route's gates, what was measured, and its limits.
- `docs/PARITY.md`: how to run the real-engine tests, and the five verdicts for reporting them.
- `docs/migration-intake.md`: what to ask the customer for.
