---
name: migrating-adf-to-dagster
description: Guide for migrating Azure Data Factory (ADF) pipelines, triggers, linked services and datasets to Dagster. Use when the user mentions migrating, porting, converting or moving off Azure Data Factory (or ADF pipelines, Synapse pipelines, Fabric Data Factory) to Dagster, wants to assess such a migration, or asks what an ADF construct (Copy, ForEach, Lookup, tumbling window trigger, data flow, SSIS package) maps to in Dagster. Load dagster-expert alongside this skill for Dagster specifics.
---

# Azure Data Factory to Dagster migration

## Install first

Install before anything else (the package is `adf-to-dagster` in this skill's directory; Python 3.10 or newer):

```
uv sync --extra dev          # click, pyyaml, plus Dagster and the registry components for the gates and tests
```

Add extras by what the factory uses; the generated project's own `pyproject.toml` lists the ones it needs (`uv sync` in the output folder installs them):

| Feature in the factory | Install |
|---|---|
| any generated project, `validate` gates | `dagster`, `dagster-dg-cli` |
| registry components and resources (SSIS, Synapse, Fabric, semantic model refresh, SQL copy, blob/ADLS file copy, same-format blob / ADLS / S3 copy, format conversions (delimited text / Parquet to Parquet, delimited text or JSON), JSON and Excel to SQL, REST to a file-server JSON file, SQL to Parquet, Delete, Validation, Script, HDInsight Spark over Livy, stored procedures, `warehouse_pipeline`, the BlobEventsTrigger sensor; `http_resource` for Web and Azure Function calls, `databricks_jobs_resource` for Databricks runs, `dynamics_crm_resource` for Dynamics sinks) | `dagster-community-components>=0.10.229` (the converter's emitted fields and resource calls were run against 0.10.229; `tests/test_registry_adoption.py`, `tests/test_convert.py`, `tests/test_copy_conformance.py`) |
| SQL activities and SQL Copy | `sqlalchemy` and the driver your connection URL names (for example `pyodbc`, `psycopg2`) |
| blob or ADLS storage, S3 | `fsspec` with `adlfs` or `s3fs` |
| Parquet, Excel | `pyarrow`, `openpyxl`; delimited text and JSON need `pandas` |
| Databricks notebook, Spark JAR and Spark Python runs | `databricks-sdk` (unified auth when the linked service has no token) and the registry's `databricks_jobs_resource` |
| managed identity, Synapse, Fabric | `azure-identity`, plus `azure-synapse-artifacts` and `azure-mgmt-synapse` for Synapse |

Secrets and credentials are supplied through your deployment's environment configuration or secret store, never from the export.

Migrate honestly and incrementally: ADF stays authoritative until parity is shown, every source object gets an explicit disposition, and semantic differences are documented, never papered over.

A deterministic CLI enumerates and converts (so completeness does not depend on you); you handle the judgment calls the converter flags.

## Pick a tier first

| Tier | What it is | Use when |
|---|---|---|
| 1. Observe and orchestrate | The registry `AzureDataFactoryComponent` (`dagster-community-components`) imports ADF pipelines as assets that start a run and poll it, triggers as observable assets, plus a polling sensor. ADF still does the work. | You want ADF in Dagster's graph, alerting and run history now, with no change to ADF. This is the first phase; nothing to convert. |
| 2. Native | This skill's converter: pipelines become Dagster assets, triggers become schedules and partitions | You want Dagster to own execution and to retire the ADF pipeline |

A project often uses both: tier 1 for the whole factory, tier 2 pipeline by pipeline. Tier 1 is a `defs.yaml` (see `reference/mapping.md`); everything below is tier 2. The component's README marks pipelines and triggers "validated" and linked services, datasets, data flows and integration runtimes "untested"; none of it has been run by this skill.

## Hard rules

1. **Stubs must be loud, never quiet.** Every activity is translated, translated with a stated caveat, or a stub that fails with `ADF-CAVEAT: <reason>`. A stub keeps its place in the pipeline (dependencies, order), so the project loads and the gap shows in the report and in the run. A body that just returns success is never acceptable.
2. **No silent omissions.** Every manifest unit (pipeline, trigger, linked service, data flow) ends `complete` or `deferred (reason)`. `status summary` exits nonzero otherwise. Run it before claiming done.
3. **Never copy a secret.** The loader drops SecureString values, Key Vault values and credential-looking keys; generated code reads environment variables (`ADF_CONN_<LINKED_SERVICE>` holds a SQLAlchemy URL, `ADF_GLOBAL_<NAME>` a global parameter). If a secret appears in output, that is a bug in the loader: fix the class.
4. **Do not invent ADF semantics.** `reference/mapping.md` lists what is verified and what is not. Anything outside it gets checked against Microsoft's documentation or a real export first, and the finding is recorded.
5. **Fix classes, not instances.** If the same conversion pattern fails repeatedly, fix the converter, regenerate, re-validate. Do not hand-patch each unit.
6. **State losses plainly.** Timeouts, window dependencies, parallel branches and every other difference are listed in the report as behavior changes.
7. **Prefer registry components, resources first.** An ADF construct that calls a service (linked service, Web, SQL, storage, Databricks) becomes a resource (registry `*_resource` or an integration library) and plain Python in the asset; check names and fields against the installed package, not memory. When the same gap recurs (Copy, SSIS, Synapse, storage steps), add it to `reference/component-wishlist-open.md` (gaps only; `component-wishlist.md` is the evidence) instead of growing generated code.

## Workflow

### Phase 0: Input

`adf-to-dagster convert|inventory <dir>` reads a folder holding either layout (mixed is fine):

- **Git-integrated factory**: `pipeline/`, `trigger/`, `dataset/`, `linkedService/`, `dataflow/`, one JSON per object. Preferred; needs no Azure access.
- **ARM export** (`ARMTemplateForFactory.json`): `[parameters('x')]` values are resolved from the template's own defaults; the rest are left as written, warned about, and any activity depending on one becomes a stub.
- **Synapse workspace**: the workspace git repo (the folders above plus `notebook/`, `sparkJobDefinition/`, `sqlscript/`, `publish_config.json`) or its `TemplateForWorkspace.json`. SqlPoolStoredProcedure becomes a stored procedure on `ADF_CONN_SQLPOOL_<POOL>`; notebooks and Spark job definitions run through `azure_synapse` (or inline for a notebook whose name has spaces).
- **Fabric Data Factory**: the git-integration item folders (`<name>.DataPipeline/pipeline-content.json` with `.platform` and `.schedules`, plus the workspace's other item folders). Connections become env vars, Lakehouse files OneLake paths, `.schedules` triggers; notebooks, Dataflow Gen2 refreshes, Spark job definitions and invoked pipelines run through the registry's Fabric client, semantic model refreshes on `semantic_model_refresh_asset`, Teams messages through an incoming webhook. `reference/mapping.md` (Synapse pipelines and Fabric Data Factory pipelines) lists what is reported instead.

`docs/migration-intake.md` says how to ask the customer for it.

### Phase 1: Inventory (read-only)

```
adf-to-dagster inventory path/to/factory --out migration_manifest.json
```

One unit per pipeline, trigger, linked service and data flow, classified MECH (expected correct), JUDG (needs a person) or NONE (no automatic translation).

### Phase 1.5: Go/no-go

MIGRATION.md ends with a per-pipeline **Needs your input** checklist (kept in the manifest, so `report` reproduces it). Put those questions to the customer. Then review the JUDG and NONE units against what the team depends on (Mapping Data Flows, SSIS, Copy-heavy estates, event triggers, self-hosted integration runtimes). Record the outcome: migrate, migrate with conditions (the common case), or not yet with the gaps named. Copy decides this most often: check which of the estate's Copy pairs are in the translated list in `reference/mapping.md`.

### Phase 2: Convert

```
adf-to-dagster convert path/to/factory --out-dir out --pkg my_migrated
cd out && uv sync
```

One asset per pipeline, each pipeline in its own folder: `defs/<pipeline>/pipeline.py` holds its run config, run function, asset, jobs and schedules, over a copied `runtime.py`; `defs/adf_project.py` holds what pipelines share (the source and terminal datasets as external assets, the linked services as resources). A pipeline holding an SSIS, Synapse, SQL-copy, blob-file-to-SQL copy or stored-procedure activity is split into Python segments and registry-component assets: a component that belongs to one pipeline is in that pipeline's folder (`defs/<pipeline>/adf_*/defs.yaml`), and one shared across pipelines (an SSIS catalog, a Synapse or Fabric workspace, the stored procedures of a linked service, a blob trigger's sensor) is in `defs/adf_*/defs.yaml`; no project `components.py`: every registry component has its own `dry_run`. A pipeline that runs another (Execute Pipeline) imports the other's run function when the activity runs. Each pipeline asset records its run (activity statuses and seconds, rows copied) on the materialization, checks each Copy activity, and, when a time-based trigger runs it, has a freshness policy; an untriggered pipeline that reads another's output runs on `eager()` through an automation sensor that starts stopped. Data flow Asserts and Validation activities are checks too; tumbling window `delay`, `maxConcurrency` and `dependsOn` carry over; activity timeouts under 12 hours are enforced; global parameters take the factory's values; Function keys, Databricks tokens, REST credentials (Basic, service principal, managed identity) and SQL connection strings are resources, read from Key Vault through the registry's `key_vault_resource` when ADF kept them there; a custom event trigger runs as `event_grid_sensor` (see reference/mapping.md, "What a pipeline asset records, checks and expects"). Pipeline parameters are run config (defaults from ADF; ones with no default are blank and listed as questions). A tumbling window trigger makes the pipeline's asset time-partitioned, with the trigger's window passed in; schedule triggers become schedules that start **stopped**, so ADF and Dagster can run in parallel.

### Phase 3: Validate (gates)

```
adf-to-dagster validate out --execute --advance
```

- Gate 1: generated Python compiles. Gate 2: `dg list defs --json` loads. Gate 3: assets, jobs and schedule crons match the manifest.
- Gate 4 (`--execute`): runs every asset once with `ADF_DRY_RUN=1`: web calls and SQL are logged not sent, waits do not sleep, loops run once at most. A stub must fail with `ADF-CAVEAT`; a pipeline whose `Fail` activity always runs fails as in ADF and is counted separately; nothing else may fail.

A MECH unit passing means the structure matches and the dry run executed, not that behavior matches ADF.

### Phase 4: Resolve flagged units

For each pending JUDG or NONE unit: read its notes, port or fix it, re-run `validate`, then `status advance <manifest> U005 --evidence "..."` or `status defer <manifest> U009 --reason "..."`. Run `status summary` until it exits zero. Regenerate the report with `report`.

### Phase 5: Connections, parallel run and cutover

`convert` (and `adf-to-dagster cutover migration_manifest.json`, which regenerates them after `status` changes) writes four files next to the project:

- `CONNECTIONS.md`: each linked service, its Dagster resource (a registry `*_resource` or an integration library; the call itself is plain Python in the asset), the environment names it needs, and which pipelines use it. A linked service type with no resource says so; write a small shim or keep the loud stub.
- `.env.example`: environment variable **names only**, never values. Set values in your deployment's environment configuration or secret store.
- `CUTOVER.md`: one checklist per pipeline: disposition, environment set, network path (self-hosted integration runtime), parallel run, stopping the ADF trigger, rollback. Every step that starts a schedule or stops an ADF trigger needs the owner's explicit approval, one pipeline (or ADF folder) at a time.
- `DEFERRED.md`: every unit not complete, with its reason.

Start the Dagster schedules (they begin stopped) while ADF's triggers are still on, compare outputs and run times for a full cycle (include a month end if any pipeline is monthly), then stop the ADF trigger, one pipeline at a time. Keep the ADF trigger, do not delete it, until the Dagster schedule has run cleanly. Nothing in this tool does the comparison.

## Two routes: convert (default) and rewrite

| | `convert` (default) | `rewrite` (opt-in, per pipeline) |
|---|---|---|
| What it does | transforms the factory one activity at a time, deterministically | analyzes the pipeline into a facts-only spec, generates a prompt, you write the Dagster code from scratch (with `dagster-expert` and `dagster-community-components`), gates accept or reject it |
| Use it for | everything it translates, and as the first pass over the whole factory | pipelines the converter **stubs or degrades**: Synapse Spark jobs with overrides, Fabric Lakehouse or Warehouse copies, a Copy whose dataset names no file, an outcome path that is not plain success; pilots where idiomatic output matters |
| Cost | none per pipeline (no model) | model effort per pipeline (a 13 to 17 KB prompt for the samples here; output tokens and iterations not measured) and about 3 minutes per `accept` run on Windows. Details: `reference/rewrite-route.md` |
| Fallback | | the converter's output stays the reference draft and the fallback; a rewrite that fails a gate stays deferred |

The same commands serve Azure Data Factory, Azure Synapse and Microsoft Fabric Data Factory inputs (the spec names the platform). Both routes share the manifest: `route: converter | rewrite` is recorded per pipeline with the rewrite's gate result, and nothing is complete without its gates.

```
adf-to-dagster convert <factory> --out-dir out --pkg my_migrated                                  # the default route, and the reference draft
adf-to-dagster analyze <factory> --out-dir rewrite --manifest out/migration_manifest.json         # <pipeline>.spec.md/.json, deterministic, read-only
adf-to-dagster prompt rewrite --package my_rewrite --converter-dir out                            # <pipeline>.prompt.md
# ... load dagster-expert and dagster-community-components, follow rewrite/<pipeline>.prompt.md, write src/my_rewrite/defs/<pipeline>/ ...
adf-to-dagster accept rewrite/<pipeline>.spec.json --project my_rewrite --manifest out/migration_manifest.json   # the gates; exit 0 only when all pass
adf-to-dagster equivalence rewrite --converter-project out --rewrite-project my_rewrite           # the two routes compared against the spec
```

The spec holds only facts: every activity with its type properties verbatim (nested activities named, datasets resolved to their definitions), the dependency graph with its conditions, the SQL, procedure, URL, notebook and item texts that must survive, parameters (secure defaults left out), variables, linked services by name and the environment variable the converter would use (never a value), triggers as cron and time zone (a tumbling window's window must be kept), event triggers, concurrency, which activities call an external system and why, and what the converter does with the pipeline today. `accept` writes and runs a test per pipeline that materializes every asset with no external system, with SQL connections pointed at a local SQLite or DuckDB database (`--sql-engine`, `--sql-seed`; `--no-sql` for T-SQL that neither runs). The loud-stub rule applies: a rewrite that still contains an `ADF-CAVEAT` stub fails. A worked example over the Synapse, Fabric and Microsoft-sample fixtures is in `examples/rewrite/` (`run_all.py` regenerates it).

## Progress reporting

Every step reports progress two ways, so whatever runs the skill (a Dagster job, CI, a person) sees it in either place:
- **stderr**: one line per update, `MIGRATION_STATUS {"skill": "adf", "state": "running", "phase": "convert", "units_done": 5, "units_total": 10, "percent": 50.0, "message": "convert: 5/10 complete", ...}`. This line always appears, even when no file is set.
- **a file**: set `MIGRATION_STATUS_FILE=/path/status.json`. The same JSON is rewritten atomically on each update.

`convert`, `inventory`, `validate` and every `status` command report on their own. A long step is re-sent every 30 s (`MIGRATION_STATUS_INTERVAL`). The last line says `state` `done`, or `failed` with the error. Fields: `skill`, `state` (running/done/failed), `phase` (inventory/convert/validate/run/report), `phase_index`/`phase_total`, `units_total`, `units_done`, `units_deferred`, `units_stubbed`, `percent`, `current`, `message`, `started_at`, `updated_at`. `MIGRATION_STATUS=off` turns off the stderr lines; the file is still written.

**Report your own steps too.** Between the commands, when you are working through units by hand (writing judgment code, reviewing stubs, running a unit's tests), call:

    python src/adf_to_dagster/migration_status.py set --skill adf --phase <phase> --done <n> --total <m> [--current "<unit>"] [--message "<text>"]

At the end, call it with `--state done`, or with `--state failed --message "<why>"`. The command merges into the current file and prints the stderr line. Use the same unit count as the manifest (`status summary` reports it) so the numbers stay consistent.

## What is verified, and what is not

The converter has been run over 584 pipelines from 10 public repos (`reference/corpus-results.md`): no crashes, no unexpected dry-run failures, 433 clean dry runs. That finds converter bugs; it does not show behavior matches ADF, and the corpus is training data (no held-out set; see `reference/corpus-results.md`, which also defines what each outcome does not observe). `tools/verdict_snapshot.py check` guards against a worse result over `tests/fixtures`. Behavior is checked a second way: every expression example, all 26 schedule recurrences, the pipeline-outcome rule, the Copy format and mapping defaults, the storage-filter and REST-pagination examples and tumbling-window anchoring in Microsoft's own documentation run as tests (`reference/mapping.md`), which is the only ground truth available without an Azure subscription.

See `reference/mapping.md`. In short: control flow, variables, expressions, SQL (Lookup, Script with bound parameters, stored procedure), web calls (through the registry's `http_resource`: anonymous, Basic, service-principal secret, client certificate and managed-identity auth, and 202 polling), Azure Function calls, Office 365 mail, Delete, GetMetadata, Validation and file Lookups are translated and covered by tests and dry runs; DatabricksNotebook, DatabricksSparkJar and DatabricksSparkPython run as one-off runs through the registry's `databricks_jobs_resource` (`submit_run_and_wait`); a SQL-source Copy into Dynamics 365 / Dataverse upserts by its alternate key through the registry's `dynamics_crm_resource`; a same-format blob, ADLS Gen2 or S3 copy with literal paths (wildcards, flatten, header-aware merge, modified-time windows, delete after copy) and one delimited file to Parquet become `cloud_storage_copy_asset` assets, a literal SQL-to-Parquet copy a `sql_to_file_asset` asset, a top-level Delete a `fsspec_delete_asset`, Validation a `wait_until_asset`, a Script whose output nothing reads a `sql_asset`, and an HDInsight Spark activity a `spark_livy_batch_asset` when the pipeline can be split; SSIS packages, Synapse notebooks and Spark jobs, Fabric notebooks (also callable inline through the registry's Fabric client), stored procedures, SQL-to-SQL Copy and a single blob or ADLS Gen2 delimited-text file into a SQL table become registry-component assets when the pipeline can be split (`reference/mapping.md`, Splitting), which loads offline and is dry-run by the gates but has never run against a live service; Copy is translated for the common pairs (file copies and conversions between delimited text, JSON, Parquet and Excel; REST to file; files into SQL; SQL to files; SQL to SQL) and is a stub for application connectors other than the Dynamics sink and for warehouse or Lakehouse sinks; Mapping Data Flows are translated in-process when their script uses only source, sink, select, filter, derive, sort, aggregate, join, union, exists, lookup, conditional split, surrogate key, rank, alter row, window, pivot, unpivot and flatten (parse, call, assert, column patterns and `byName` make the flow a stub), exact but not Spark-fast; HDInsight Spark on an on-demand cluster is a loud stub (as are component-backed ones in a pipeline that cannot be split); a BlobEventsTrigger becomes a polling `adls_monitor` sensor; custom event triggers are not generated. Synapse and Fabric inputs (`tests/test_platforms.py`) pass all four gates on the samples in `tests/fixtures/synapse` and `tests/fixtures/fabric` and were materialized with stand-ins (DuckDB, a local folder as OneLake, a recording SQLite, faked Synapse and Fabric clients, a local HTTP server). Nothing has run against a live Azure factory. Nor against a Synapse workspace or Fabric. The rewrite route was followed on 4 of the 7 fixture pipelines (one Synapse Spark pipeline, one Synapse ingest pipeline, one Fabric pipeline, one of Microsoft's ADF samples) and all 4 pass its 8 gates; the gate materialized 1 of their 16 assets (the others reach Azure), see `reference/rewrite-route.md`.
