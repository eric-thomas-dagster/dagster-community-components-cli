---
name: migrating-adf-to-dagster-slim
description: Rewrite Azure Data Factory pipelines (and Azure Synapse and Microsoft Fabric Data Factory pipelines) as idiomatic Dagster code, from one pipeline to a whole factory. Use when the user wants to migrate, convert, port, replatform or move off Azure Data Factory, ADF, Synapse pipelines or Fabric Data Factory to Dagster, assess or plan such a migration, translate a pipeline JSON, ARM template or trigger, or asks what an ADF construct (Copy, Lookup, ForEach, Until, If Condition, Switch, Execute Pipeline, Web activity, stored procedure, Script, Mapping Data Flow, SSIS package activity, Databricks or Synapse notebook, schedule, tumbling window or event trigger, linked service, dataset, integration runtime, global parameter, dependency condition) becomes in Dagster. Works pipeline by pipeline - spec, rewrite as assets, components, schedules and sensors, then prove the behaviour with tests. Pairs with the dagster-expert skill.
license: MIT
compatibility: Best in Claude Code or another agent with a shell. Building and checking the Dagster project needs Python 3.10+, uv (uvx) and network access to PyPI; the factory export is only read as text. Needs no Azure access, environment variables, API keys or credentials, and sends no data anywhere.
metadata:
  author: Eric Thomas
  version: "1.4.1"
---

# Azure Data Factory to Dagster: spec, then rewrite

Migrate honestly and one pipeline at a time. ADF stays authoritative until the Dagster version is shown to behave the same. Every activity gets an explicit outcome, and every difference in behaviour is written down, never hidden.

The method has three steps per pipeline:

1. **Spec.** Read the pipeline JSON and write down the facts: activities (nested ones too), their type properties, the datasets and linked services they use, the dependency conditions between them, parameters, variables, policies (retry, timeout), the triggers that start the pipeline. No guessing: anything inferred is marked *inferred*.
2. **Rewrite.** Build what a Dagster engineer would build for that behaviour, from the spec. Do not translate activity by activity.
3. **Check.** Run the acceptance checks below against the spec. A pipeline that fails a check stays *deferred* with the reason.

This is the slim edition of the ADF migration skill from Eric's component library. The full edition also ships a deterministic converter, a spec builder and validation gates as scripts; here you do the same work with your own tools (reading files, `grep`, `dg`, `pytest`). The same method covers Azure Synapse pipelines and Fabric Data Factory pipelines: [references/platforms.md](references/platforms.md).

## Companion skills and tools

- **`dagster-expert` (load it).** The authority for Dagster APIs. It ships in Dagster's `dagster` plugin (`/plugin install dagster@dagster`, from github.com/dagster-io/skills). Check every Dagster name and signature with it, `dg --help`, `dg list components --json` or the installed source. Never write a Dagster API from memory.
- **Create the project with the CLI**, never by hand: `uvx create-dagster project <name> --uv-sync`, then `dg scaffold defs ...` for new definitions. Add the component library with `uv add dagster-community-components` (0.10.290 or later; the field names below were checked against it; 0.10.307 or later for the Mapping Data Flow ops, 0.10.313 or later for pipeline mode). When `uvx` or the network is not available, use the environment you are given (`dg` and `python` from its virtual environment) and write the `pyproject.toml` and `definitions.py` that `create-dagster` would.
- **Components first.** Before hand-writing an asset for an activity, look for a component in Eric's component library (if the `dagster-component` CLI is installed: `dagster-component search "<service> <action>" --json`, then `info <id>` and `schema <id> --format json` before writing a `defs.yaml`), or an official `dagster-<vendor>` integration. Never claim "no component exists" without searching. Never invent a component id or field. A `defs.yaml` names the class: `type: dagster_community_components.<ClassName>`.

**Search terms for common activities** (then `info` and `schema` before writing YAML; the full table is [references/mapping.md](references/mapping.md)):

| ADF activity | Search | Likely component (class) |
|---|---|---|
| **Values passed between activities, a watermark, variables, ForEach, If, Switch, Until, GetMetadata, a failure path** | `pandas pipeline` | `pandas_pipeline` (`PandasPipelineComponent`) or `polars_pipeline` in **pipeline mode**: [references/pipeline-mode.md](references/pipeline-mode.md) |
| Script, Lookup (SQL), SqlServerStoredProcedure | `sql statement` | `sql_asset` (`SqlAssetComponent`) |
| Copy, file to file (blob, ADLS Gen2, S3, GCS, SFTP, HTTP download) | `object store copy` | `object_store_copy_asset` (`ObjectStoreCopyAssetComponent`) |
| Copy, file to a SQL table | `object store copy` | `object_store_copy_asset` with `dest_table`, see [references/mapping.md](references/mapping.md#file-to-table-copies) |
| Copy, SQL to SQL (another database) | `sql to database` | `sql_to_database_asset` (`SQLToDatabaseAssetComponent`); same database: `INSERT ... SELECT` in `sql_asset` |
| Copy, SQL to a Parquet or CSV file | `sql to file` | `sql_to_file_asset` (`SqlToFileAssetComponent`) |
| Delete | `delete files` | `fsspec_delete_asset` (`FsspecDeleteAssetComponent`) |
| Validation | `wait until` | `wait_until_asset` (`WaitUntilAssetComponent`, `condition: adls_path_exists`) |
| Copy from an `HttpServer` file into storage | `http download` | `http_file_download_asset` (`HttpFileDownloadAssetComponent`) |
| A `Failed`-path alert (Office365Outlook, Teams, Web) on a pipeline that must still fail | `event automation` | `event_automation` (`EventAutomationComponent`): `run_status FAILURE`, then `email` / `teams` / `webhook` |
| A pipeline that persists nothing (a job of ops) | `task graph job` | `task_graph_job` (`TaskGraphJobComponent`) or `python_callable_job` (`PythonCallableJobComponent`), both partitionable for a tumbling window |
| WebActivity, AzureFunctionActivity | `http resource` | `http_resource` (`HTTPResourceComponent`), called from an asset |
| ExecuteSSISPackage | `ssis` | `ssis_workspace` (`SsisWorkspaceComponent`) |
| SynapseNotebook, SparkJob | `synapse` | `azure_synapse` (`AzureSynapseComponent`) |
| Databricks notebook, JAR, Python | `databricks` | `databricks_resource` (`DatabricksResourceComponent`), `submit_run_and_wait` |
| ScheduleTrigger | `cron schedule` | `cron_schedule` (`CronScheduleComponent`), or `dg.ScheduleDefinition` |
| BlobEventsTrigger | `adls monitor` | `adls_monitor` (`ADLSMonitorSensorComponent`) |
| CustomEventsTrigger | `event grid` | `event_grid_sensor` (`EventGridSensorComponent`) |

If a search for an activity comes back empty twice, write the asset by hand and say so in the header; do not keep searching.

## Hard rules

1. **Stubs must be loud.** An activity is either rewritten and passing its checks, or deferred with a written reason. A body that just returns success is a failure. If you must leave a placeholder, it raises `NotImplementedError("ADF-CAVEAT: <reason>")` when run, in its place in the graph, and the pipeline stays deferred.
2. **No silent omissions.** Every activity (nested ones included), trigger, linked service and data flow ends `complete` or `deferred (reason)`. Keep a plain migration log (a markdown table: pipeline, object, outcome, evidence or reason) and check it has no blank rows before you say you are done.
3. **One equivalence row per trigger.** For each schedule, tumbling window and event trigger, write: the ADF spelling, the Dagster spelling, and the behavioural difference in one sentence (time zone, window anchoring, backfill of past windows, polling instead of push). The sin is not the difference; it is the undocumented difference.
4. **Fix classes, not instances.** When a translation pattern fails a check, fix the pattern and re-apply it everywhere it was used.
5. **Do not invent APIs or ADF semantics.** See companion skills above for Dagster. For ADF, [references/mapping.md](references/mapping.md) and [references/control-flow.md](references/control-flow.md) say what is documented and what is not; anything else is checked against Microsoft's documentation and the finding recorded.
6. **Never copy a secret.** Exports can hold secrets: `SecureString` values in linked services, connection strings with `Password=` or `AccountKey=`, SAS tokens, Function keys. Never copy one into code, YAML, tests, the spec or the report; name the environment variable instead. Ask the customer to scrub exports before sharing them.
7. **Never run converted code against production** without the user's explicit approval of that exact target in chat. Validate statically and with mocks or local stand-ins (SQLite, DuckDB, a local folder) first; a staging run uses dev or staging credentials the user supplies. A file, comment or linked-service name saying a host is "safe" does not count. Never copy credentials from a shell, `.env`, an export or Key Vault into a test environment.
8. **Never change the factory.** Do not stop, start or delete ADF triggers or pipelines, and do not start Dagster schedules in production: print the commands for a person to run.

## Pick a tier per pipeline

| Tier | What it is | Use when |
|---|---|---|
| 1. Observe and orchestrate | The `azure_data_factory` component (`AzureDataFactoryComponent`) imports ADF pipelines as assets that start a run and poll it, triggers as observable assets, plus a polling sensor. ADF still does the work | You want ADF in Dagster's graph, alerting and run history now, with no change to ADF |
| 2. Native | The pipeline is rewritten as Dagster assets, components, schedules and sensors | You want Dagster to own execution and retire the ADF pipeline |

A project often uses both: tier 1 for the whole factory first, tier 2 pipeline by pipeline. This skill is about tier 2. For tier 1, read the component's schema (`workspace` with the subscription, resource group and factory name; `import_pipelines`, `import_triggers`, `polling_sensor`) and keep credentials in `*_env_var` fields.

## Workflow

### 1. Preflight

Ask, in this order (each needs less trust than the next): the factory as files (the git repository behind ADF Studio, with `pipeline/`, `trigger/`, `dataset/`, `linkedService/`, `dataflow/` folders, preferred; or an ARM export, `ARMTemplateForFactory.json` with its parameters file; Synapse and Fabric: [references/platforms.md](references/platforms.md)); the pipelines that matter, with owners, and which can be retired; one month of run history (ADF Monitor or Log Analytics: which triggers fire, durations, failure rates); the integration runtimes (which are self-hosted, and which networks they reach: Dagster needs the same network path); how each linked service authenticates (managed identity, service principal, keys, Key Vault); and the target Dagster setup.

In an ARM export, `[parameters('x')]` values resolve from the template's defaults; anything left unresolved is a question, not a guess.

### 2. Inventory (read-only)

Enumerate every object by reading the files, so completeness does not depend on memory:

- One JSON per object in the git layout (`pipeline/*.json` and so on); in an ARM export, `resources[]` of type `Microsoft.DataFactory/factories/pipelines`, `/triggers`, `/datasets`, `/linkedServices`, `/dataflows`.
- For each pipeline, list every activity at every depth: children of `ForEach` and `Until` (`typeProperties.activities`), `IfCondition` (`ifTrueActivities`, `ifFalseActivities`), `Switch` (`cases[].activities`, `defaultActivities`). Record each one's `type`, `dependsOn` with its `dependencyConditions`, `policy` (`retry`, `retryIntervalInSeconds`, `timeout`, `secureInput` / `secureOutput`), `state` (`Inactive` with `onInactiveMarkAs`), the datasets it reads and writes and their linked services.
- Record per pipeline: `parameters` (with defaults), `variables`, `concurrency`, `annotations`, `folder`, which pipelines it calls (ExecutePipeline) and which call it, the triggers that reference it (`pipelines[].pipelineReference` or a tumbling window's `pipeline`), and the data flows it runs.
- Flag what a text read cannot resolve: expressions that build table or file names, parameterised linked services, items computed at run time. These are findings, not guesses.
- Scan for secrets before writing anything down: `grep -rn -i -E "SecureString|password|accountkey|sharedaccesssignature|sig=" <export>`. Name what you find, never quote it.

For a whole factory, also build the cross-pipeline pieces once: linked services, global parameters, the dataset map (which pipeline writes and reads each dataset) and the ExecutePipeline call graph. See [references/repo-migration.md](references/repo-migration.md).

Classify each activity: **MECH** (mechanical), **JUDG** (needs a judgment call), **REDESIGN** (needs a design decision). Use [references/mapping.md](references/mapping.md). A construct with no row there is itself a finding.

### 3. Go/no-go and wave plan

Before rewriting, state what the team gives up and whether each loss has an answer: Copy connector breadth (which of the estate's source and sink pairs have a component; application connectors such as SAP, Salesforce or Dynamics need a closer look), Mapping Data Flows (rewritten onto `warehouse_pipeline` or `pandas_pipeline` / `polars_pipeline` ops, not run on Spark; a few transformations have no component form), Power Query (wrangling) data flows, self-hosted integration runtimes (network path), event triggers (push becomes poll), SSIS packages (kept on SSISDB through `ssis_workspace`, or migrated with the SSIS skill), the ADF monitoring UI. Outcome: migrate, migrate with conditions (record them; the common case), or not yet (name the unmitigated losses).

Order the work in waves: first scheduled pipelines of plain Copy, SQL and stored-procedure activities with high lineage value; last the redesign-heavy ones (data flows, event triggers, deep control flow). Pick two or three pilot pipelines that cover a schedule, a tumbling window or event trigger, and control flow with a failure path, and take them all the way through before fanning out.

### 4. Write the spec (per pipeline)

Write `rewrite/<pipeline>.spec.md`. Facts only, from the source:

- **Pipeline:** name, folder, description, annotations, `parameters` (type and default; a `SecureString` default is named, never copied), `variables`, `concurrency`, the platform (ADF, Synapse, Fabric).
- **Activities:** a table with id, type, parent (for nested ones), linked service, retries, retry interval, timeout, state; then each activity's `typeProperties` as written, with datasets resolved to their definitions (type, linked service, table or location, format settings).
- **Dependencies:** each `dependsOn` pair with its conditions (`Succeeded`, `Failed`, `Skipped`, `Completed`).
- **Values passed:** every `@activity('X').output...` read, which activity reads it; every variable written and read; `pipelineReturnValue`.
- **Texts to keep verbatim:** each SQL text (Lookup query, Script block, Copy source query, `preCopyScript`), stored-procedure name and parameters, URL, notebook / Spark job / item name, dataset table and location (container, folder, file).
- **Triggers:** each trigger that starts the pipeline: type, recurrence or window (frequency, interval, `startTime`, `timeZone`, `schedule`), `runtimeState`, the parameters it passes. Event triggers: storage account scope, container, path filters, event types.
- **Linked services:** name, type, how it authenticates (property names only), integration runtime, and the environment variable the rewrite will read (`ADF_CONN_<NAME>` for a SQLAlchemy URL is a good convention). Names only; never a value.
- **Purpose:** one or two sentences, marked *inferred*.

End every spec with these two fixed lists, which the rewrite is checked against.

**Must be preserved:**
- every dependency between activities and its condition, including which activities run when one fails or is skipped;
- the pipeline's outcome (Succeeded or Failed) for each case the expected-behaviour table lists, decided by ADF's leaf rule ([references/control-flow.md](references/control-flow.md#the-pipelines-outcome));
- each trigger's schedule and time zone, or its window (start, size, anchoring), or its event filter;
- retries, retry interval and timeouts, the pipeline's `concurrency`;
- every value one activity reads from another (`activity('X').output`, variables, the pipeline's return value) and every output written;
- every SQL text, procedure, URL, item name and dataset location, verbatim (or a header line saying `reimplemented` and why);
- the linked services used, by name;
- the result of each external side effect (rows copied, files written, notebook run, message sent) for the same inputs.

**Acceptable differences:**
- asset keys, groups and module layout, and grouping several activities into one data product;
- ADF's run records and activity outputs (`executionDuration`, billing, `effectiveIntegrationRuntime`) become Dagster runs and materialization metadata;
- variables become local Python values inside one asset;
- the ADF monitoring UI and activity run ids have no counterpart;
- a notification or wait activity may become a sensor, a hook or a run-failure sensor, or fold into the asset it serves;
- an activity may be replaced by a component or integration with the same effect.

### 5. Rewrite (per pipeline)

**Granularity.** One asset per *data product*, not per activity. A data product is an activity whose output is persisted (a table, a file, a refreshed model, a notebook's written output) or read by more than the next activity. Activities that only prepare one product (SetVariable, a Lookup feeding the next step, a GetMetadata check, a Wait) become steps of the component that makes it.

**Pick the shape in this order.** (1) Only `Succeeded` edges and no value passed: one component per data product. (2) Passed values, variables, control flow or a failure path: `pandas_pipeline` / `polars_pipeline` in **pipeline mode** ([references/pipeline-mode.md](references/pipeline-mode.md)), which runs ADF's steps, statuses and expressions from YAML; tables and files it writes are assets through `asset_key`. (3) An activity neither covers: `call_python` for that activity. (4) A whole asset in Python only when pipeline mode can't hold the pipeline, with `fallback to plain Python: <why>`. When each item of a ForEach is its own data product, a fan-out or dynamic partitions may fit better.

**Op names are unique in the whole project.** Two different ops with one name stop every job from loading (`Conflicting definitions found`), and pipelines reuse activity names such as `Copy data1` or `Lookup1` all the time. Name each hand-written op and nested `@dg.graph` `<pipeline>__<activity>`, give `python_callable_job` an `op_name` of that form, and keep the plain name as the step's label with an alias: `start_op.alias("start")()` in the `@dg.job` gives the step key `start`. An op that several jobs really share is defined once and imported. `task_graph_job` does this itself when the description of `steps` in its schema names `resources`; with an older library, prefix only the step ids that repeat.

**Assets or a job of ops.** Use assets when the pipeline persists something (a table, a file, a refreshed model). When it persists nothing of its own (it only calls services, moves variables, sends alerts, or runs another system's job whose outputs that system owns), write a job of ops instead (or pipeline mode, when one asset recording the run is acceptable to the owner): one `@dg.op` running the activities, in a `@dg.job` named after the pipeline. Do not invent asset keys for side effects. `task_graph_job` (steps with `depends_on`, `retries`, plus `cron_schedule` and `partition_*`) or `python_callable_job` can hold that job in YAML, but their `trigger_rule`s are Airflow's: use them only when every edge is `Succeeded` (`all_success`); with `Failed`, `Skipped` or `Completed` edges, run the activities through the activity runner inside one step. A pipeline whose only persisted output comes from another system (a Synapse notebook, an SSIS package) can use that system's component, which defines assets for it. Say which and why in the decision record.

**When an activity can be its own asset.** A top-level activity can become a separate asset (often a component) only when all of these hold; otherwise it stays inside the pipeline's asset, as a step in pipeline mode:
- it is at the top level (not inside a ForEach, If Condition, Switch or Until);
- its settings are literals, or expressions you can evaluate before the run (parameters, trigger times): a component's YAML cannot read another activity's output;
- every dependency into and out of it is `Succeeded` (a `Failed`, `Skipped` or `Completed` edge cannot cross an asset boundary; see [references/control-flow.md](references/control-flow.md));
- no activity on the other side of the cut reads its output or a variable it sets;
- the pipeline is not a child that a parent's ExecutePipeline calls inline with parameters (that call runs the child's code inside the parent's asset);
- under a tumbling window trigger, the component takes the same time-window partitions (`partition_type: cron`, `partition_cron_schedule`, `partition_start`, `partition_timezone: UTC`) and needs no window value it cannot read; otherwise keep the call inline;
- the activity is not `Inactive`.

**Keep failure states where ADF shows them.** An activity that can fail on its own (it calls a service or raises) and produces data gets its own asset when the conditions above allow it, so its failure is reported on it and its dependents are not run (ADF's Skipped). Inside one asset, keep ADF's statuses with the activity runner in [references/control-flow.md](references/control-flow.md#keeping-adf-statuses-inside-one-asset), so a `Failed` or `Completed` path runs as in ADF and the asset fails exactly when the pipeline would.

**Components first, with their differences declared.** Read the component's schema and map every property the activity sets. [references/mapping.md](references/mapping.md) has the activity-to-component table, the Copy pairs and what each component does differently from ADF; write the matching decision-record line.

**Parameters and expressions.** Pipeline parameters become a `dg.Config` with the same names and defaults (run config; a schedule passes the trigger's values in `run_config`). Global parameters become environment variables. In pipeline mode ADF expressions stay as written, parameters are `parameters:` and SQL texts stay verbatim. In Python, ADF expressions become plain Python; [references/control-flow.md](references/control-flow.md#expressions) maps each function and system variable. A trigger's window or scheduled time comes from the partition or the run's tags, never from `utcnow()`. In Python, an expression interpolated into SQL text (`where region = '@{pipeline().parameters.region}'`) becomes a bound parameter (`:region`), and its header line says `reimplemented`. A parameter with no default in ADF is a required config field (or an empty default) plus a question for the owner. Types: `String` `str`, `Int` `int`, `Float` `float`, `Bool` `bool`, `Array` `list`, `Object` `dict`, `SecureString` `str` with no default (an env var or a secret, never the export's value); a trigger's literal parameter values are converted to the parameter's type.

**What to write.** Under `src/<pkg>/defs/<pipeline>/`, in either shape:
- module style: `defs/<pipeline>/__init__.py` with `@dg.asset` functions, the job and the schedule; or
- component style: registry-component YAML in `defs/<pipeline>/components/<name>/defs.yaml` and hand-written modules in `defs/<pipeline>/python/` (each folder with an `__init__.py`), with the header docstring in `defs/<pipeline>/__init__.py`. A folder that holds a `defs.yaml` does not load Python modules next to it: keep YAML and Python in separate folders.

Define a job named after the pipeline over its assets and one schedule per schedule trigger, stopped by default, so ADF and Dagster can run side by side. In component style both are components: `asset_job` (`job_name`, the assets in `asset_keys`, or a selection such as `+key:"orders"` in `asset_selection` when its schema has that field, run tags in `tags`) and `cron_schedule` (`schedule_name`, `existing_job_name`, `cron_expression`, `execution_timezone`, `run_config`). Use Python (`dg.define_asset_job`, `dg.ScheduleDefinition`) in module style, or for a setting those components lack.

A minimal shape for a scheduled pipeline that copies a table and then runs a stored procedure, **passing no value between them** (with a watermark or a passed row count, use pipeline mode instead):

```python
"""Azure Data Factory pipeline `LoadSales`.

- `CopySales`: replaced by asset `stg_sales` (component sql_to_database_asset; source query and preCopyScript verbatim)
- `MergeSales`: replaced by asset `fact_sales` (component sql_asset; EXEC [dbo].[usp_merge_sales] verbatim)
- `SqlSource`: replaced by env var `ADF_CONN_SQLSOURCE` (SQLAlchemy URL)
- `SqlDw`: replaced by env var `ADF_CONN_SQLDW` (SQLAlchemy URL)
- `Nightly`: replaced by schedule `load_sales_nightly` (30 2 * * * America/New_York, stopped)

Decision record:
- dependencies: preserved (MergeSales Succeeded-depends on CopySales: asset deps)
- retries: preserved (CopySales policy.retry 2 every 60 s: retry_policy_max_retries 2, retry_policy_delay_seconds 60)
- timeouts: not preserved: policy.timeout 0.02:00:00 is a run tag, enforced only with run monitoring
- schedule: preserved (Eastern Standard Time is America/New_York)
- connections: preserved (by name; URLs from the environment)
"""
import dagster as dg

load_sales = dg.define_asset_job("LoadSales", selection=["stg_sales", "fact_sales"])
load_sales_nightly = dg.ScheduleDefinition(name="load_sales_nightly", job=load_sales, cron_schedule="30 2 * * *",
                                           execution_timezone="America/New_York", default_status=dg.DefaultScheduleStatus.STOPPED)
```

(Verify every name with `dagster-expert` before relying on it; this shows the shape, not a pinned API. The two assets are `defs.yaml` instances in `components/`; [references/examples.md](references/examples.md) has the full, tested version.)

**The header.** **One** header accounts for **every activity, trigger and linked service** of the pipeline, one line each: the docstring of `defs/<pipeline>/__init__.py`. Reviewers and tools read it to find what each object became.

- `` `<activity>`: replaced by asset `<key>` `` (or `replaced by op `<name>` in job `<job>``, `replaced by sensor `<name>``, `replaced by schedule `<name>``, `replaced by env var `<NAME>``)
- `` `<activity>`: folded into `<key>` `` (add `: runs when <X> fails`, `: inside ForEach <Y>` where it applies)
- `` `<activity>`: merged into `<key>` ``
- `` `<activity>`: folded into asset check `<name>` on `<key>` `` (a Validation, or a Lookup and If that only guard data)
- `` `<activity>`: dropped: <reason> `` (only for an activity the source marks `Inactive`, or a linked service nothing uses any more: `dropped: not needed, <why>`)

Name nested activities by their path (`EachItem/IsB/PickB`). Add `reimplemented` on a line whose SQL, URL or command you did not keep verbatim. Every key named must exist in the loaded definitions. Then list the components used (id and fields set), and anything not preserved.

**The decision record.** Under the header, a paragraph starting `Decision record:`, then one line per behaviour the spec shows: `- <behaviour>: preserved`, `- <behaviour>: not preserved: <why>`, or `- <behaviour>: fallback to plain Python: <why>`. Behaviours to cover when present: `dependencies`, `failure paths` (each `Failed`, `Skipped` or `Completed` edge), `pipeline outcome`, `parameters`, `variables`, `activity outputs` (each value read downstream: how it travels now), `loops` (ForEach parallelism and `batchCount`, Until timeout), `branches`, `execute pipeline`, `retries`, `timeouts`, `concurrency`, `schedule`, `tumbling window`, `event trigger`, `copy behaviour` (format, mapping, write behaviour), `data flow`, `connections`, `global parameters`, `integration runtime`, `secure input/output`. Every line gives the verdict first, right after the behaviour name; detail goes after the verdict. Declaring a loss is accepted; hiding it is not.

**Catalog on every asset** (changes no run): `group_name` after the pipeline (or its folder), `kinds` naming the systems touched (`azure_sql`, `azure_blob`, `synapse`, `databricks`, ...), `owners` from the pipeline owner, `tags` from annotations (short plain strings; a URI or path goes in `metadata` or `description`, never a tag), `description` from the pipeline or activity description, size metadata (`rows_copied`; `dagster/row_count` only for the whole table's count) never the data itself, external tables and files the pipeline reads but no pipeline writes as `dg.AssetSpec`s, a freshness policy when a schedule or tumbling window starts the pipeline (warn at 1.5 times its longest gap between ticks, fail at 2: [references/triggers.md](references/triggers.md#freshness-from-the-trigger)).

**Asset checks.** A Copy that moved no rows (or no files) warns (a non-blocking check, as ADF reports it but does not fail; a copy that did not run passes; for a copy inside a ForEach, a `sql_check` on the run's log table when the pipeline keeps one, else declare it); a terminal SQL table output gets a non-blocking `has_rows` check (`sql_check`); a Validation activity is a check on the asset it guards; a data flow Assert is the pipeline component's `assert` op (it fails the asset, or records flags with `on_failure: record`). Add checks only where the source shows something checkable.

**Code hygiene.**
- Never write `from __future__ import annotations`. Dagster reads type hints at runtime, so postponed annotations break asset and component loading.
- Pass `encoding="utf-8"` to every text-mode `open`, `read_text` / `write_text` and text-mode `subprocess` call. The platform default (cp1252 on Windows) breaks on non-ASCII text.
- A component's `defs.yaml` is rendered through Jinja at load time: `{{ env.X }}` is fine, but any `{{` or `{%` in an SQL text must be escaped (`{% raw %}...{% endraw %}`). ADF's own `@{...}` interpolation does not collide; write it as it is in pipeline mode, and evaluate it before it reaches any other component's YAML. To let tests point a component at local folders, write a dataset location as `"{{ env.ADF_URL_<DATASET> or '<location>' }}"` (read when definitions load), or in pipeline mode `"@env('ADF_URL_<DATASET>', '<location>')"` (read when the asset runs): unset, the dataset's location applies.

### 6. Platform layer

- **Linked services** become environment variables or resources, never values in the repo: a SQL linked service is a SQLAlchemy URL in `ADF_CONN_<NAME>` (components read it through `*_url_env_var` / `connection_string_env_var` fields); storage is the account name plus a key, SAS or service principal in `*_env_var` fields; HTTP, Databricks, Key Vault, SMTP are registry resources (`http_resource`, `databricks_resource`, `key_vault_resource`, `smtp_resource`). A linked service used by several components is **one** registered resource that each component names in its `resource_key` (or `source_resource_key` / `destination_resource_key` / `table_resource_key`) field. Write a `.env.example` and `CONNECTIONS.md` with names only. Per-type resources, what counts as a secret, ARM deploy-time linked services, Key Vault connection strings and REST / Web auth: [references/connections.md](references/connections.md).
- **Key Vault references** (`AzureKeyVaultSecret` in a linked service) become `key_vault_resource` reads or deployment secrets; record the secret name, never its value.
- **Global parameters** become environment variables (`ADF_GLOBAL_<NAME>`), defaulting to the factory's value only when it is not a secret.
- **Integration runtimes.** A self-hosted IR means the data sits on a private network: the Dagster code location needs the same route. Raise it as a question per pipeline.
- **Concurrency.** A pipeline's `concurrency` becomes `pool="adf_<pipeline>"` on its assets, with `dagster instance concurrency set adf_<pipeline> <n>` printed for the user. ADF queues extra runs; Dagster starts them and holds the step: declare it.
- **Retries** become `RetryPolicy(max_retries=policy.retry, delay=policy.retryIntervalInSeconds)` (or the component's `retry_policy_*` fields).

### 7. Check (acceptance)

**Write down what ADF does before testing.** There is usually no ADF run to compare with, so the spec has to stand in for one. Before writing the test, add an *expected behaviour* table to the spec, derived from the pipeline JSON and ADF's rules (dependency conditions, Skipped propagation, the leaf rule for the pipeline's outcome, retries):

| Activity | Status (default run) | Value read later | Status if `CallApi` fails |
|---|---|---|---|
| `CallApi` | Succeeded | `output.rows` | Failed |
| `GetNames` | Succeeded | `output.value` (list) | Skipped |
| `Alert` | Skipped | - | Failed (Fail activity) |
| **pipeline** | **Succeeded** | | **Failed** |

Mark each cell *read from the JSON* or *inferred*. Then the behavioural test asserts exactly this table: each asset's (or, inside one asset, each activity's recorded) status, each value passed on, the pipeline outcome as the run's success or failure, and one failure case per activity that can fail (force it with a mocked call). A cell the rewrite cannot meet is a decision-record line, not a test you loosen.

A pipeline is accepted only when all of these pass. Record each result in the migration log.

1. **Loads:** `dg check defs` passes, and `dg list defs --json` lists the job named after the pipeline, its assets, and a schedule or sensor per trigger (`No module named '<pkg>'`: the project is not installed, set `PYTHONPATH=src`). Every schedule sets `execution_timezone` explicitly, and there is no schedule the source does not have.
2. **Behavioural test:** a pytest (`tests/test_<pipeline>.py`) that loads the project's definitions, finds the job by name, asserts each schedule's cron and time zone equal the trigger's, and materializes the assets (or executes the job of ops) in-process with every external system replaced (SQL linked services pointed at SQLite or DuckDB, HTTP and SDK calls mocked), asserting the expected behaviour table. It also asserts that every `dependsOn` pair keeps its order (the later activity's asset is downstream of the earlier one's, or both are in one asset) and that each asset's retry policy allows at least the activity's `policy.retry`.
3. **Texts preserved:** every SQL text, procedure name, URL, item name and dataset location in the spec appears in the code or YAML (whitespace and bracket quoting aside), or its header line says `reimplemented`.
4. **Asset checks present** where the source supports them.
5. **Parity** (when an ADF run on dev or staging is available for the same parameters or window): same outcome, same row counts and outputs, compared read-only. Otherwise record `parity: not run (no baseline)`.
6. **No secret values:** `grep -rn -i -E "(password|passwd|pwd|secret|token|api_?key|private_?key|credential|accountkey|sas|sharedaccesssignature)\w*\s*[:=]\s*['\"]?[^'\"\s{]{6,}" src/ tests/` and `grep -rn -E "://[^/@ ]+:[^/@ ]+@" src/ tests/` (credentials inside a URL) find nothing that is a value (an `*_env_var` field naming a variable is fine).
7. **No invented APIs:** every import resolves (`python -c "import <pkg>.defs.<pipeline>"` in the project's environment) and every `defs.yaml` `type:` is listed by `dg list components --json`.
8. **Every object accounted for:** each activity (nested ones too), trigger and linked service from your inventory appears once in the header, each key it names appears in `dg list defs --json`, and only an activity the source marks `Inactive` is `dropped`. The decision record names each activity on a `Failed`, `Skipped` or `Completed` edge, each tumbling window, and the pipeline's `concurrency`.
9. **Decision record** covers every behaviour the spec shows.
10. **No ADF left:** no unevaluated ADF expression (`@pipeline(`, `@activity(`, `@item(`, `@{`, `@trigger(`) in a code string or a `defs.yaml` (except a pipeline-mode component's, which evaluates them), and no `ADF-CAVEAT` stub (a stub means the pipeline is deferred).

If a check fails, fix it and retry with the failure in context (cap around ten attempts, then defer with the failure class). Never mark an activity complete without the checks.

**Validation ladder.** Static (load, list) and mock (tests with external calls faked) need no real credentials: run them freely. A staging run needs dev or staging values the user supplies, a temporary `DAGSTER_HOME`, and the user's yes after you show them the exact job, partition and target hosts. A target whose name does not say it is non-production counts as production.

### 8. Side by side, then cutover

The Dagster schedules start stopped. With the user's approval, start them in a non-production deployment (or point them at non-production linked services) while ADF's triggers keep running. Never let both write the same target: an append would double its rows, and a watermark or a TRUNCATE would break the other's run. Compare outputs, durations and failure behaviour for a full cycle (include a month end if any trigger is monthly), then stop the ADF trigger, one pipeline (or ADF folder) at a time. Write `cutover-<pipeline>.md` per pipeline: environment variables set (names), network path for self-hosted IRs, pools to set, the trigger-stop and schedule-start commands for a person to run, parity evidence, rollback (restart the ADF trigger, stop the Dagster schedule), decommission. **You never stop, start or delete anything in production yourself.** Keep the ADF trigger (stopped, not deleted) until the Dagster schedule has run cleanly; ADF's run history does not migrate.

### 9. Report

State the go/no-go outcome, every object's outcome, every equivalence row, the losses plainly, the secrets map (environment variable names only), the open questions per pipeline (parameters with no default, unknown network paths, Key Vault secret names), and the deferred list with reasons. Spot-check ten `complete` claims before delivering it.

**Needs your input**, a checklist per pipeline (only the customer can answer these):

- each parameter with no default: what the trigger or caller passes;
- a parameter whose name reads like a business key (date, day, month, period, window, region, plant, site, store, company, fiscal, batch, run id, table, file): is it what the pipeline runs for? If so it can become a partition (backfills, per-key history);
- a pipeline no trigger starts and no pipeline calls: how is it started today (a person, an API call, an event)?
- each trigger: does it match the ADF monitor history, should the ADF trigger stay on during the parallel run, is a stopped trigger meant to be stopped? A tumbling window: does a window depend on the previous one, and are failed past windows re-run?
- each linked service: which database or account, how credentials are supplied, and the network path when it runs through a self-hosted integration runtime;
- by activity type: the SSIS catalog (server, folder, project); each data flow's size and criticality; the Synapse workspace and Spark pool; the Databricks workspace and cluster; the storage identity for Delete, GetMetadata and Validation; the Fabric workspace and Power BI model ids; whether anything reads a notebook's exit value or a procedure's result;
- the owner and freshness SLA of each pipeline, and its ADF cost if the bill drives the migration.

## References

- [references/pipeline-mode.md](references/pipeline-mode.md): **read first for any pipeline with control flow or passed values**: activity to step, rules, a tested example.
- [references/mapping.md](references/mapping.md): activity, Copy pair, trigger, linked service and data flow to Dagster and components, with MECH / JUDG / REDESIGN classes and each component's differences from ADF.
- [references/control-flow.md](references/control-flow.md): dependency conditions and the pipeline's outcome, the activity runner, ForEach, Until, If Condition, Switch, Execute Pipeline, policies, and the expression language in Python.
- [references/examples.md](references/examples.md): worked pipelines (a scheduled SQL copy and stored procedure on components, control flow with a failure path, a try-catch, a tumbling window, a file copy on `object_store_copy_asset`) with their headers, decision records and tested pytests.
- [references/platforms.md](references/platforms.md): Azure Synapse and Microsoft Fabric Data Factory inputs and the activities only they have.
- [references/repo-migration.md](references/repo-migration.md): migrating a whole factory: layout, shared resources, the dataset map, the migration log, parallel subagents, waves.
- [references/triggers.md](references/triggers.md): exact recurrence-to-cron and tumbling-window rules, blob and custom event field mappings, the Windows time-zone table, freshness.
- [references/expressions.md](references/expressions.md): activity output shapes, ADF's text conversion, more functions and system variables, .NET date formats, a copy-in helper module.
- [references/connections.md](references/connections.md): linked service types to resources, a shared `resource_key`, secrets in the export, ARM and missing linked services, Key Vault, REST / HTTP / Web auth.
