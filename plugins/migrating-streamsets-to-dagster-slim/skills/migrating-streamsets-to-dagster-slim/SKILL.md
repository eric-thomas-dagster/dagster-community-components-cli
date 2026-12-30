---
name: migrating-streamsets-to-dagster-slim
description: Rewrite StreamSets Data Collector and Transformer pipelines (including IBM StreamSets and Control Hub jobs) as idiomatic Dagster code, from one pipeline export to a whole estate. Use when the user wants to migrate, convert, port or move off StreamSets to Dagster, assess or plan such a migration, translate a pipeline JSON, or asks what a StreamSets construct (origin, processor, destination, executor, Stream Selector, Expression Evaluator, Field Mapper, event lane, offset, runtime parameter, On Record Error, CDC origin, scripting evaluator, Control Hub job) becomes in Dagster. Works pipeline by pipeline - spec, rewrite as assets, components, schedules and sensors, then prove the behaviour with tests. Pairs with the dagster-expert skill.
license: MIT
compatibility: Best in Claude Code or another agent with a shell. Building and checking the Dagster project needs Python 3.10+, uv (uvx) and network access to PyPI; the pipeline exports are only read as JSON. Needs no environment variables, API keys or credentials, and sends no data anywhere.
metadata:
  author: Eric Thomas
  version: "1.5.2"
---

# StreamSets to Dagster: spec, then rewrite

Migrate honestly and one pipeline at a time. StreamSets stays authoritative until the Dagster version is shown to move the same records to the same places. Every stage gets an explicit outcome, and every difference in behaviour is written down, never hidden.

The method has three steps per pipeline:

1. **Spec.** Read the pipeline export (JSON) and write down the facts: stages, lanes, event lanes, configuration, error handling, runtime parameters, queries and scripts verbatim, connections by name. No guessing: anything inferred is marked *inferred*.
2. **Rewrite.** Build what a Dagster engineer would build for that behaviour, from the spec. Do not translate stage by stage.
3. **Check.** Run the acceptance checks below against the spec. A pipeline that fails a check stays *deferred* with the reason.

This is the slim edition of the migration skill from Eric's component library. The full edition also ships a deterministic converter, a spec generator, gates and parity harnesses as scripts; here you do the same work with your own tools (reading JSON, `grep`, `dg`, `pytest`).

## The fact that shapes everything

A StreamSets pipeline is a *record stream*: usually a continuously running job whose origins resume from stored offsets. A Dagster run is a *batch*. Classify every pipeline first:

| Shape | Origins | Dagster |
|---|---|---|
| **batch** | bounded: files or objects present now, JDBC tables, a Salesforce query; the pipeline ends on `no-more-data` (often a Pipeline Finisher) | an asset that runs the stage graph once per materialization, on a schedule or a sensor |
| **polling** | continuous in StreamSets but readable as micro-batches: Directory, File Tail, Kafka consumers (Multitopic and the older single-topic one), Elasticsearch, MongoDB, HTTP Client polling, JDBC Query Consumer incremental, MySQL Binary Log, Jython origin | an asset that reads what is new since its stored offset and stops; scheduled or sensor-driven at the polling interval |
| **unbounded** | a stream with no micro-batch reader: HTTP/REST/TCP/UDP/WebSocket servers, JMS, MQTT, RabbitMQ, Kinesis, Pub/Sub, Salesforce subscriptions, Oracle, PostgreSQL and SQL Server CDC | stays in StreamSets and is observed (tier 1), or is redesigned with the owner's decision on lag and ordering. The three CDC origins can be redesigned as micro-batches on the registry CDC monitors (`oracle_cdc_monitor`, `postgres_cdc_monitor`, `sqlserver_cdc_monitor`, as MySQL is): [references/registry-components.md](references/registry-components.md#cdc-origins) |

## Companion skills and tools

- **`dagster-expert` (load it).** The authority for Dagster APIs. It ships in Dagster's `dagster` plugin (`/plugin install dagster@dagster`, from github.com/dagster-io/skills); the older plugin named `dagster-expert` is now an empty stub, so uninstall it. Check every Dagster name and signature with it, `dg --help`, `dg list components --json` or the installed source. Never write a Dagster API from memory.
- **Create the project with the CLI**, never by hand: `uvx create-dagster project <name> --uv-sync`, then `uv add "dagster-community-components>=0.10.321"` and the drivers the pipeline needs. The Python package takes the folder's name, so name the folder after the package you want.
- **Components first.** Before hand-writing a source or sink, look for a registry component (if the `dagster-component` CLI from Eric's component library is installed: `dagster-component search "<vendor> <action>" --json`, then `info <id>` and `schema <id> --format json` before writing a `defs.yaml`). Never claim "no component exists" without searching. Never invent a component id or field. A `defs.yaml` needs the class, not the id (`type: dagster_community_components.SQLUrlResourceComponent`): without the CLI, find it with `python -c "import dagster_community_components as d; print([n for n in dir(d) if 'sqlurl' in n.lower()])"`. The stage-to-component table, with the conditions under which each component behaves like the stage, is in [references/stage-mapping.md](references/stage-mapping.md#registry-components).

**Where to look in `dagster-expert`**: `references/assets/dependencies.md`, `references/assets/advanced-patterns.md`, `references/automation/schedules.md`, `references/automation/sensors/` (cursors, run keys), `references/automation/declarative-automation/INDEX.md`, `references/asset-checks.md`, `references/components/` (for `defs.yaml`), `references/cli/check.md`, `list-defs.md`, `launch.md`, `references/env-vars.md`. Pools and `RetryPolicy` have no page: check them in the installed source.

## Hard rules

1. **Spec before code.** No Dagster code for a pipeline until its spec exists. The rewrite is checked against the spec, not against your memory of the JSON.
2. **Every stage has an outcome.** In the module's header docstring, one line per stage instance and per pipeline-level object (`error_handling`; `trigger` when you add one; `retry` when Retry Pipeline on Error is on; `start_event` / `stop_event` when they are real stages): `replaced by`, `folded into`, `merged into`, or `dropped: <reason>`. Nothing is silently left out.
3. **Stubs fail loudly.** A stage you cannot port keeps its place and raises `dg.Failure("SDC-CAVEAT: <stage>: <reason>")` before any data is read, its configuration kept in a comment. A body that succeeds while skipping a stage is never acceptable.
4. **Record errors are behaviour.** On Record Error (TO_ERROR, the default; DISCARD; STOP_PIPELINE), preconditions and required fields route records. Keep that routing, count the records sent to error per stage, and never pass one on from the stage that rejected it. Another branch that reads the same lane still gets its own copy.
5. **State every difference.** Offsets, error destinations, event handlers, batch sizes, retry forever, execution mode, post-processing (archive or delete) and anything StreamSets does that the rewrite does not: list them in the header and the report, plainly.
6. **Never copy a secret.** Exports carry credentials in runtime parameters (`constants`) and stage properties. Read connection values from environment variables by name only ([references/export-format.md](references/export-format.md#secrets-and-parameters)). A secret in code, YAML, tests or a report is a defect; fix the class of mistake.
7. **Everything starts STOPPED.** Control Hub schedules are not in the export. Schedules and sensors get `default_status=STOPPED` and are turned on at cutover by a person, once the StreamSets job is stopped. Never run both against the same destination.
8. **Never run against production** without the user's explicit approval of that exact target in chat. Test with local stand-ins (SQLite, a fake client, temp files). A file, comment or profile saying a target is "safe" does not count. Never copy credentials from a shell, `.env` or a secrets store into a test environment.
9. **Do not invent StreamSets semantics.** [references/stage-mapping.md](references/stage-mapping.md) says what was verified against a real Data Collector and what is assumed. Anything outside it is checked against IBM's documentation or the customer's engine first, and marked *inferred* until then.
10. **Fix classes, not instances.** When one translation pattern is wrong for several pipelines, fix the pattern and apply it to every pipeline that used it.

## Pick a tier per pipeline

| Tier | What it is | Use when |
|---|---|---|
| 1. Observe (Control Hub) | The registry `StreamSetsWorkspaceComponent` wraps Control Hub jobs as assets, declared by job id: `action: noop` observes, `action: start` makes materializing start the job; `polling_sensor: true` adds a status sensor, `require_active: true` a check that the job is active. StreamSets still does the work. | The first phase for every estate, and the end state for unbounded pipelines. |
| 1b. Observe (engine, no Control Hub) | The registry `StreamSetsEngineComponent`: one asset per Data Collector pipeline id, actions `noop` / `start` / `stop`; `require_running: true` adds a running check, `polling_sensor: true` a status sensor. Data Collector only (not Transformer). | The engine runs without Control Hub. |
| 2. Native | The pipeline rewritten as Dagster assets (this workflow). | Batch and polling pipelines Dagster should own. |

Tier 1 YAML: [references/examples.md](references/examples.md#tier-1-observe-streamsets-from-dagster).

## Workflow

### 1. Preflight

Ask for, or find out: the exports (Data Collector: select pipelines, Export, a JSON each or a `.zip`; Control Hub: Pipelines, Export, a `.zip`), the Data Collector or Transformer version, which pipelines are continuous and whether lag matters, what starts each batch pipeline (a Control Hub schedule, an external scheduler, manual), which are retired or duplicated, which databases the JDBC stages point at, and any pipeline that encrypts, hashes or masks fields. Tell the user the export may hold credentials: they send it through their approved channel. Full list: [references/estate-and-cutover.md](references/estate-and-cutover.md#intake).

### 2. Inventory (read-only)

For each export: title, pipeline id, Data Collector or Transformer (`executionMode`; Transformer stage libraries), stage count by class, shape (batch, polling, unbounded), event lanes, scripting stages, encryption stages, secret-looking parameter names (never values), and the fixed sources and destinations it names. Classify each pipeline **MECH** (every stage is in the verified catalog with no caveat), **JUDG** (a person confirms a stated difference: a caveat, a scripting stage, an assumed behaviour), **REDESIGN** (unbounded, or a stage with no translation). Note pipelines that read what another pipeline writes (same table, bucket prefix, topic): they become downstream assets.

### 3. Go/no-go

Put the open questions to the owner (continuous or not, trigger, retired stages, encryption keys). Record per pipeline: tier 1, tier 2, or not yet with the gap named. Pick two or three pilots: one plain batch pipeline, one with event lanes or error routing.

### 4. Write the spec (per pipeline)

Write `rewrite/<unit>.spec.md` (`<unit>` = the pipeline title as a slug). Read the export as [references/export-format.md](references/export-format.md) describes. Facts only:

- **Pipeline:** title, id, description, labels, `executionMode`, shape, the error destination (`badRecordsHandling` class and meaning), start and stop event stages (real or Null), `shouldRetry` / `retryAttempts`.
- **Runtime parameters:** each `constants` key with its default; secret-looking ones by name only.
- **Stages,** in graph order: instance name, class (last `_` segment of `stageName`), role (origin, processor, destination, executor), input lanes, output lanes, event lanes, On Record Error, preconditions, required fields, and the configuration that matters for that class (the selected data format's settings only). Queries, scripts and expressions **verbatim**.
- **Lanes:** a table of lane, predicate (Stream Selector) and the stages that read it; event lanes and what consumes them.
- **Connections:** each service the stages call, the environment variable names you will read (naming in export-format.md), and the pool name (one per connection).
- **Incremental state:** what the origin resumes from (last object and modified time, offset column, binlog position, Kafka group) and where you will keep it.
- **Trigger:** none in the export; what the owner said, or a STOPPED schedule at the polling interval, a STOPPED sensor for new-input origins (S3, Directory), or eager automation when it reads another pipeline's output.
- **Lineage:** the fixed inputs (external assets) and outputs; upstream pipelines.

End the spec with two fixed lists. **Must be preserved:** every record's path (which processors, which destination, what on error); the rows each destination receives; queries and scripts (or `reimplemented` with a reason); event-driven steps after the data they wait for; incremental reads (a second run reads only what is new); the error-record count; retries. **Acceptable differences:** records may become DataFrames; batch sizes, threads and rate limits are not reproduced; StreamSets' own metrics and UI have no counterpart; a polling pipeline runs per schedule or sensor tick instead of continuously.

### 5. Expected-behaviour table

Before writing code, list in the spec the cases the test must cover, from this pipeline's facts (not a generic list): every output lane of every Stream Selector; at least one record sent to error by a stage that can reject one, and that it goes no further on that branch; a DISCARD and a STOP_PIPELINE record where a stage has those; a precondition or required-field failure; each event lane and what its consumers do; a second run that reads only what is new (and a third that reads nothing) for an incremental origin; two consecutive micro-batches for a polling pipeline. For each case: the input, the expected destination rows, the expected error counts.

### 6. Rewrite (per pipeline)

Build the pipeline in its own folder, `src/<pkg>/defs/<unit>/`. Use a plain Python module (`<unit>.py` or `__init__.py` plus modules) for the asset and its trigger; when registry components are used, put them in `src/<pkg>/defs/<unit>/components/defs.yaml` (a folder with a `defs.yaml` does not load Python next to it). If a module defines `defs = dg.Definitions(...)`, every asset, check and sensor of that module must be inside it: `load_from_defs_folder` then ignores the module's other top-level objects.

**Asset boundaries.** The pipeline's output asset is `ss_<unit>` in group `streamsets`. Inside the pipeline choose your own boundaries: one asset, or one per data product (a table or file a destination writes), or a registry source asset, the pipeline asset, and a registry sink asset. Kinds: `streamsets` plus the services it talks to. Tags `streamsets/pipeline_id`; owners when the creator is an email.

**Runtime parameters.** A `dg.Config` class on the asset with one field per non-secret parameter, its default read from `SDC_PARAM_<NAME>` and falling back to the exported default (`os.environ.get("SDC_PARAM_<NAME>", "<default>")`), so a run can override it from the launchpad. Secret parameters are never fields: read `SDC_SECRET_<NAME>` where the client is built.

**Records.** Records may become DataFrames (pandas or polars) as long as every record keeps its path. Stage semantics that differ from intuition are in [references/stage-mapping.md](references/stage-mapping.md), [references/stage-details.md](references/stage-details.md) and [references/el-and-scripting.md](references/el-and-scripting.md): read the entries for every stage and EL function the pipeline uses.

**Errors.** For each stage, apply its On Record Error: TO_ERROR counts the record against the stage and drops it (the usual error destinations `ToErrorNullDTarget` / Discard write it nowhere; another error destination is a stage to port); DISCARD drops it uncounted (`discarded_records`); STOP_PIPELINE raises. Report error counts in materialization metadata (`error_records` per stage) and an asset check `no_error_records` with severity WARN (the run still succeeds, as a StreamSets pipeline keeps running). A whole-source pipeline (no stored offset) also gets a `records_written` check that warns when a run wrote nothing.

**Event lanes.** An origin's events (`new-file`, `finished-file`, `no-more-data`) feed their consumers after the data they describe: an executor triggered by `finished-file` runs after that file's rows are written (same asset, or a downstream asset). A Pipeline Finisher on `no-more-data` means the run ends when the source is exhausted: nothing to port beyond "read until empty".

**Incremental state.** Where the origin keeps an offset, a second run continues after the first: keep the offset in materialization metadata (one key, such as `sdc_offset`; read it from the previous materialization), a sensor cursor, or the destination itself, and say which. An S3 offset is `(LastModified, key)`, never LastModified alone (objects can share a timestamp).

**Connections.** Build each client in a resource or a small module-level function and read its URL or credentials from environment variables, so the behaviour test can swap in a stand-in. A stage that calls a service uses a Dagster resource: a registry `*_resource` (`sql_url_resource`, `aws_s3_resource`, `http_resource`, `kafka_resource`, `elasticsearch_resource`, `mongodb_resource`, `salesforce_resource`, `snowflake_resource`, `databricks_sql_resource`), an official integration resource, or `dg.EnvVar` / environment names read in the asset. Environment variable names follow [references/export-format.md](references/export-format.md#environment-variable-names). Registry components take the same shared resource through `resource_key`, next to their `*_env_var` credential fields: one resource per connection serves the Python asset and the components. Set `pool=` on the asset, one pool per connection (the destination's, else the first), so pipelines writing one database can be capped (`dagster instance concurrency set <pool> <n>`).

**Retries.** Retry Pipeline on Error becomes `retry_policy=dg.RetryPolicy(max_retries=<retryAttempts>, delay=30, backoff=dg.Backoff.EXPONENTIAL)` when 1 to 10; StreamSets' default `-1` retries forever, which Dagster cannot: use 3 and state it. A retried run repeats its side effects: make writes idempotent (key-based upsert, a fixed file name per run) and raise `dg.Failure(allow_retries=False)` for errors a retry cannot fix.

**Trigger.** A STOPPED schedule (cron from the owner, else the origin's polling interval converted as in [stage-mapping.md](references/stage-mapping.md#polling-interval-to-cron), hourly for other polling origins, daily for batch); a STOPPED sensor with a cursor for an S3 or Directory origin that requests one run per new batch of objects, run key = count and last new object (the asset reads every new object itself, so do not use a monitor that requests one run per object); a STOPPED CDC monitor sensor for a CDC origin; `AutomationCondition.eager().allow(dg.AssetSelection.assets(<upstream>))` for a pipeline that reads another pipeline's output (the `allow` matters when the asset also has external inputs nothing materializes). A Kafka origin keeps a schedule: a sensor would have to consume the topic in its own group. A pipeline that a person or a program starts, often with runtime parameters, gets only a job: the parameters are its `dg.Config`, and the caller launches it through Dagster's GraphQL API or `dg launch`. When the caller always sends a parameter, leave out the default, so a run without it fails instead of acting on the exported value.

**Queries and scripts** are kept verbatim (a module constant or a `.sql` / `.groovy` / `.js` file next to the code) unless you reimplement the stage; then its header line says `reimplemented` and why. JavaScript and Groovy evaluators are usually reimplemented in Python with the original kept beside it; a Jython evaluator often runs under CPython with small changes. Read [references/el-and-scripting.md](references/el-and-scripting.md#scripting-evaluators) first.

**The header docstring** is the first thing in the unit's main module:

```
"""StreamSets pipeline "<title>" (<pipeline id>), rewritten as Dagster.

Accounting:
- <StageInstance>: replaced by `<asset or sensor>`; <details>
- <StageInstance>: folded into `<asset>`; <details> [reimplemented: <why>]
- error_handling: replaced by `<asset>:no_error_records`; <details>
- trigger: replaced by `<schedule or sensor>`; STOPPED, <why this cadence>
- retry: replaced by `<asset>`; RetryPolicy(max_retries=3): StreamSets retries forever

Components: <registry ids and the fields you set, or why none fit>.
Not preserved or not verified: <every difference, plainly>.
"""
```

Name only real definitions in backticks right after the verb. Worked example with its test: [references/examples.md](references/examples.md#worked-example-s3-csv-to-per-file-tables).

### 7. Check (acceptance)

A pipeline is accepted only when all ten pass. Record each result in the migration log.

1. **Loads:** `dg check defs` passes and `dg list defs` shows the output asset `ss_<unit>`, its checks, and its schedule or sensor.
2. **Every stage accounted for:** each stage instance and pipeline-level object in the spec has a header line naming definitions that exist.
3. **Order kept:** for every stage pair connected by a data or event lane, the later stage is in the same asset or downstream of it; the output asset's upstream includes every declared input (external sources, upstream pipelines).
4. **Behaviour test passes:** `tests/test_<unit>_behavior.py` materializes the output asset with local stand-ins at the client boundary (SQLite for a database, a fake client for S3 and SaaS APIs, temp files; environment variables set with `monkeypatch`) and asserts every row of the expected-behaviour table: destination rows, error counts, events, a second incremental run. Patterns: [references/examples.md](references/examples.md#test-patterns).
5. **Errors routed:** a record sent to error goes no further on that branch and is counted per stage; the `no_error_records` check fails (WARN) when there are any.
6. **Queries and scripts preserved:** each query and script from the spec appears verbatim, or its stage says `reimplemented`.
7. **Trigger and retries:** the schedule or sensor exists and defaults to STOPPED (a pipeline a person or program starts has only its job); eager automation names the upstream pipeline assets; `RetryPolicy` matches (3 where StreamSets retries forever); the pool is set.
8. **No stub left:** no `SDC-CAVEAT` outside docstrings and comments, unless the pipeline is deferred.
9. **No secret:** no credential-looking literal or URL with credentials in code, YAML, tests or the header (`grep -rniE "password|secret|token|://[^/]*:[^@]*@" src tests`); only environment variable names.
10. **No invented API:** every import resolves, every component `type:` is a real class, and every component field exists in its schema.

### 8. Side by side, then cutover

Before cutover, run both systems on the same bounded input into scratch destinations the owner names and compare the destination rows (offsets differ between the systems, so bound the input). Then write `cutover/<unit>.md` per pipeline; the steps are in [references/estate-and-cutover.md](references/estate-and-cutover.md#cutover). **You never stop a StreamSets job or turn on a Dagster schedule yourself**: print the steps for a person, one pipeline at a time.

### 9. Report

`rewrite/migration-log.md`, one entry per pipeline: tier, shape, MECH / JUDG / REDESIGN, status (accepted, deferred with the failing check, tier 1), stages and their outcomes, the differences, the environment variable names (never values), open questions for the owner.

## Gotchas

- **The error and event stages are classes, not stage instances.** `badRecordsHandling`, `startEventStage` and `stopEventStage` hold a stage class (`...ToErrorNullDTarget::1`); account for them as `error_handling`, `start_event`, `stop_event`, and only when they are not Null.
- **6.x moved property names** (JDBC connection under `hikariConfigBean.connection.*`, S3 under `s3ConfigBean.s3Config.connection.awsConfig.*`, Databricks under `config.destinationConfig.connection.*`). Read both generations: [references/export-format.md](references/export-format.md#property-names-by-generation).
- **`str:matches` needs the whole string, `str:regExCapture` finds the first match**; Java `Math.round` is half-up; Jython `/` on two integers is integer division; `+` never joins text. More in el-and-scripting.md.
- **Missing, null and empty are different**, and pandas makes them one. Read delimited files as text, keep records as dictionaries where a later stage tells them apart, and write numbers as Java does when the file must match: [references/stage-details.md](references/stage-details.md).
- **A JDBC full-mode query with a Pipeline Finisher and `resetOffset`** is a full read per run: no stored offset, no `max(id)`.
- **A table name from a record** (`${record:attribute('jdbc.tables')}`) means one destination per source table: a registry sink that writes one literal table does not fit; write the loop in Python.
- **Post-processing is not free**: the S3 and Directory origins can archive or delete processed files; a rewrite that does not must say so.
- **A Data Collector's batch size, threads and rate limits** have no Dagster meaning; do not port them as behaviour.
- **Credential-named parameters can hold placeholder text** in sample exports and real passwords in customer exports. Treat both as secrets.
- **Registry sinks default to replacing the table**: `dataframe_to_table`, `dataframe_to_snowflake` and `mongodb_writer` default `if_exists: replace`, `dataframe_to_databricks` `mode: overwrite`. Always write `append` or the CDC mode; [references/registry-components.md](references/registry-components.md) has each component's conditions and fields.
- **Deprecated components**: never use `s3_to_database_asset`, `adls_to_database_asset` or other `*_to_database_asset` file loaders, or `cloud_storage_copy_asset`. `object_store_copy_asset` moves files and loads them into tables (`dest_table`, `table_load_method`; `after_transfer` for archive or delete post-processing).
- **CDC monitors skip history by default** (`on_first_run: start_now`): set the start position to Data Collector's last committed offset at cutover, or load a snapshot first. The change frame carries `_cdc_op`, not StreamSets' `/Type` and `sdc.operation.type`.
- **Before blaming the rewrite for a failing test or comparison**, check the harness: an unset `SDC_SECRET_*` / `SDC_SQLALCHEMY_URL_*` / `SDC_PARAM_*`, an input already consumed by a stored offset from an earlier run (use a fresh instance), a comparison that skipped for want of an engine (a skip is not a pass), a stage library missing from the engine.
- **A Control Hub job template, topology, orchestration pipeline or notification** is not in a pipeline export: partitions, lineage, asset dependencies and `event_automation` respectively ([stage-mapping.md](references/stage-mapping.md#pipeline-level-constructs)); ask for the facts.

## References

- [references/export-format.md](references/export-format.md): reading a pipeline export: the envelope, stages and lanes, property names by generation, secrets and parameters, environment variable names.
- [references/stage-mapping.md](references/stage-mapping.md): what each stage does (verified against a real Data Collector where stated), pipeline-level and Control Hub constructs, lineage keys, polling interval to cron, options outside the verified path, checking an assumption on a real engine, stages with no translation, Transformer pipelines.
- [references/stage-details.md](references/stage-details.md): the rules that change results: missing, null and empty, reading and writing delimited files, numbers as text, error routing, each field processor, lookups, databases, scripts.
- [references/registry-components.md](references/registry-components.md): when a stage fits a component from Eric's component library and how each field is filled: sinks and their operation codes, readers, CDC monitors, `object_store_copy_asset`, Hive and XML, orchestration, deprecated components.
- [references/el-and-scripting.md](references/el-and-scripting.md): the expression language, function by function, the refused functions, scripting evaluators, encryption and hashing.
- [references/examples.md](references/examples.md): a worked pipeline with its rewrite and test, a registry-sink pipeline, tier 1 YAML.
- [references/estate-and-cutover.md](references/estate-and-cutover.md): intake questions, migrating a whole estate with subagents, cutover.
