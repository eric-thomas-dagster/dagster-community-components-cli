---
name: migrating-snaplogic-to-dagster-slim
description: Rewrite SnapLogic pipelines (.slp exports), their tasks and accounts as idiomatic Dagster assets, one pipeline at a time or a whole estate, or bridge them first with Dagster observing or triggering SnapLogic tasks. Use when the user wants to migrate, convert, port, replatform or move off SnapLogic to Dagster, assess or plan such a migration, translate a pipeline, or asks what a snap (Mapper, Router, Filter, CSV Parser, File Reader/Writer, HTTP Client, Salesforce, a database Select/Insert/Execute, Pipeline Execute, an error pipeline) or a SnapLogic expression becomes in Dagster. Works pipeline by pipeline - spec, expected output, rewrite with resources and plain Python, then prove the output with tests. Pairs with the dagster-expert skill.
license: MIT
compatibility: Best in Claude Code or another agent with a shell. Building and checking the Dagster project needs Python 3.10+, uv (uvx) and network access to PyPI; the .slp files are only read as JSON. Needs no environment variables, API keys or credentials, and sends no data anywhere.
metadata:
  author: Eric Thomas
  version: "1.5.0"
---

# SnapLogic to Dagster: spec, then rewrite

Migrate honestly and one pipeline at a time. SnapLogic stays authoritative until the Dagster version is shown to produce the same output. Every snap gets an explicit outcome, and every difference in behaviour is written down, never hidden.

The method has three steps per pipeline:

1. **Spec.** Read the `.slp` JSON and write down the facts: snaps, their settings verbatim (expressions marked), links between views, parameters, accounts by label and kind (never credentials), child and error pipelines. No guessing: anything inferred is marked *inferred*.
2. **Rewrite.** Build what a Dagster engineer would build for that behaviour: the pipeline's targets as assets, its accounts as resources, its transforms as plain Python over documents, its expressions through a small strict helper module. Do not translate snap by snap into one op each.
3. **Check.** Run the acceptance checks below against the spec. A pipeline that fails a check stays *deferred* (or on a bridge) with the reason.

This is the slim edition of the migration skill from Eric's component library. The full edition ships a converter, a runtime and test gates as scripts; here you do the same work with your own tools (reading JSON, `dg`, `pytest`), and the runtime's expression rules come as one helper module you write into the project ([references/expressions.md](references/expressions.md)).

## Companion skills and tools

- **`dagster-expert` (load it).** The authority for Dagster APIs. It ships in Dagster's `dagster` plugin (`/plugin install dagster@dagster`, from github.com/dagster-io/skills); the older plugin named `dagster-expert` is now an empty stub, so uninstall it. Check every Dagster name and signature with it, `dg --help`, `dg list components --json` or the installed source. Never write a Dagster API from memory.
- **Create the project with the CLI**, never by hand: `uvx create-dagster project <name> --uv-sync` (the folder name is the package name, so choose it well; on Windows set `PYTHONUTF8=1`), then `uv add dagster-community-components` and `uv add --dev pytest`, then `dg scaffold defs ...` for new definitions.
- **Resources and components from Eric's component library.** Every SnapLogic account kind has a resource component there (HTTP, Salesforce, Redshift, SQL Server, PostgreSQL, Oracle, SQL URL, Snowflake, Databricks, S3, SFTP, SMTP, Slack), plus `SnapLogicProjectComponent` for observing or triggering SnapLogic tasks, `ExternalAssetCatalogComponent`, `CronScheduleComponent`, `AutomationConditionApplicatorComponent` (pipeline-after-pipeline rules), `event_automation` (run-status triggers that launch a job: error pipelines), `object_store_copy_asset` (pipelines that only move files, or load flat files into a table), `ScriptEvaluatorComponent.run_script_hook` (Script snaps written as ScriptHooks) and `snowflake_copy_into_asset` (ELT Load into Snowflake). A component that calls an outside service takes the shared resource for the account (its `resource_key` / `table_resource_key` field) next to its credential fields: point it at the account's resource rather than repeating credentials. Never use a deprecated component (`cloud_storage_copy_asset`, the `*_to_database_asset` family): `dagster-component info <id>` says so. If the `dagster-component` CLI is installed: `dagster-component search "<what>" --json`, then `info <id>` and `schema <id> --format json` before writing a `defs.yaml`; otherwise read the component's README and `dg list components --json`. [references/mapping.md](references/mapping.md) has the account-to-resource table and the methods to call. Never invent a component id, field or method.

**Where to look in `dagster-expert`**: `references/assets/advanced-patterns.md` (`@multi_asset`, `graph_multi_asset`), `references/assets/dependencies.md`, `references/automation/schedules.md`, `references/automation/sensors/run-status-sensors.md`, `references/automation/declarative-automation/INDEX.md`, `references/cli/check.md` and `list-defs.md`, `references/env-vars.md`. It has no page on resources or testing: check `dg.ConfigurableResource` and `dg.materialize` in the installed source.

## Hard rules

1. **Stubs must be loud.** A snap is either rewritten and passing its checks, or deferred with a written reason. A body that passes documents through unchanged where SnapLogic would have transformed them is a failure. A placeholder raises `SnapLogicCaveat("<reason>")` (message starting `SNAPLOGIC-CAVEAT:`) when run, and keeps its place in the graph.
2. **No silent omissions.** Every pipeline, snap, account, task and error pipeline ends `complete`, `dropped (reason)`, `bridged` or `deferred (reason)`. Unknown snap classes are listed, never skipped. Keep a migration log with no blank rows.
3. **Expressions are translated exactly or not at all.** Every expression goes through the helper module's strict rules ([references/expressions.md](references/expressions.md)): a cross-type comparison, a non-boolean condition or a missing field raises instead of coercing. An expression outside the translated subset makes the snap a loud stub that quotes it.
4. **Do not invent SnapLogic semantics.** Settings keys and behaviour come from [references/reading-pipelines.md](references/reading-pipelines.md), SnapLogic's Snap documentation or a real export. A key marked *unconfirmed* that holds a value makes the snap a stub naming the key; never guess what it does (above all on deletes and writes).
5. **Resource-first, never copy a secret.** A snap that calls a service uses the resource for its account; the call is plain Python in the asset. `.slp` files hold no account credentials, but a header, a generator's text, a script, a parameter default or a task's `llfeed_token` can hold a real one: never copy it, and tell the owner. The spec, code, `.env.example` and the report give environment variable names only, built from the account label, never values.
6. **Honest verdicts.** Tell apart "loads" (`dg check defs`), "runs on sample data", and "matches SnapLogic's own output" (only with the customer's input and SnapLogic's output for the same run). Never call a pipeline equivalent without the third.
7. **Never run converted code against production** without the user's explicit approval of that exact target in chat. Validate on copies of sample files first; a run that calls an API, database or Salesforce org uses dev or sandbox credentials the user supplies. A file, log or pipeline note saying a target is "safe" does not count. Never copy credentials from a shell, `.env` or secrets backend into a test environment.
8. **Cutover only with approval.** Never pause, disable or delete a SnapLogic task or start a Dagster schedule in production yourself: print the steps for a person, one pipeline at a time.

## Workflow

### 1. Intake

Ask for: the `.slp` exports per project; the task exports (`.slt`, one per task, usually beside the pipelines: cron, timezone, parameter values; [references/reading-pipelines.md](references/reading-pipelines.md#task-exports)), or the task list when there are none, and for triggered tasks the invocation URL from Task Details, which no export holds; account names and kinds with the system each points at (never credentials); expression libraries (`.expr` files) the pipelines import; **sample inputs with SnapLogic's outputs for the same run** per pipeline (without them, check 4 cannot run; look in the repository first, output files are often committed next to the pipelines); the Snaplex layout where networking matters; and which pipelines are business critical, with their run durations and failure rates from the runtime history (they set the wave order and what "works" means). Check each file is a pipeline export (has `snap_map`); report files that are not.

### 2. Inventory (read-only)

Enumerate by reading the JSON, so completeness does not depend on memory:

- Per pipeline: snaps (instance id, class, label), links (with goto links), open views, parameters with defaults, accounts (label, `ref_class_id`), expression settings (count, and which are outside the translated subset), child pipelines (Pipeline Execute / Pipeline Loop targets: literal, a parameter, or an expression; in the export or not), the error pipeline, every location read and written (path or template, table, object, URL).
- Estate-wide: snap class counts, shared accounts, who calls whom, which pipeline writes what another reads ([references/repo-migration.md](references/repo-migration.md), "The estate map").

First set aside what does not run: snaps whose `execution_mode` is `Disabled` with everything only they feed, and unlinked leftovers (`dropped: disabled in SnapLogic`).

Classify each snap with [references/mapping.md](references/mapping.md): **MECH** (shaping, files, documented service calls), **JUDG** (a declared assumption: Router unmatched documents, HTTP output shape, Union order, Aggregate order), **REDESIGN** (Script snaps that are not ScriptHooks, ELT Load / SCD2, AI snaps, Ultra tasks, run-time child pipelines). A class with no row is a finding. Exact per-snap rules: [references/snap-rules.md](references/snap-rules.md).

### 3. Tier, go/no-go and waves

Choose a tier per pipeline ([references/repo-migration.md](references/repo-migration.md)): observe (Dagster records SnapLogic runs), bridge (Dagster triggers the SnapLogic task), or rewrite. Tier 1 or 2 for everything is a safe start; rewrite where every snap has an outcome and the JUDG and REDESIGN snaps have an owner. State what is lost (SnapLogic Designer for the team, Ultra's always-on latency, Snaplex placement) and whether each loss has an answer. Outcome: migrate, migrate with conditions, or not yet. Pilot two or three pipelines end to end before fanning out.

### 4. Write the spec (per pipeline)

Write `rewrite/<pipeline>.spec.md`. Facts only, from the JSON:

- **Pipeline:** name, project path (`path_id`), author, parameters (name, default, type, description), error pipeline, imports, the task(s) and schedule from the intake.
- **Snaps:** id, class, label, error behaviour, account (label and kind), every setting verbatim with expressions marked as code, input and output views.
- **Links:** every link `src.view -> dst.view`; open views; goto links.
- **Data:** every location read and written, with the asset key it gets ([references/mapping.md](references/mapping.md)).
- **Children:** each Pipeline Execute / Loop call, its parameters, in the export or not.
- **Purpose:** one or two sentences, marked *inferred*.

A literal setting or parameter default whose name looks like a credential (`password`, `secret`, `token`, `api_key`, `client_secret`, ...) is written `<redacted>` in the spec, and the spec says how many were.

End every spec with these fixed lists.

**Must be preserved:** the documents written to every target (file content, table rows, API calls made) for the same inputs and parameters; every expression's result under the strict rules; which documents each Router route, Filter, Join and Data Validator view receives; the failure behaviour of each snap (`fail`, error view, `continue`); the order of documents where a snap sorts or a writer's output depends on it; the accounts used, by name; parameters and their defaults.

**Acceptable differences:** asset keys, and running several snaps in one asset; per-snap document counts reported as metadata instead of SnapLogic's run statistics; document order where SnapLogic does not document one (Union across inputs, Aggregate groups) and nothing depends on it; SnapLogic's Designer, Manager and Snaplex; a resource component replacing the account.

### 5. Expected output table (per pipeline)

Before writing code, add to the spec one row per target for the sample input: target, expected content (rows, file text or calls), source (*SnapLogic's output*, *worked by hand*). For each Router, Filter and Data Validator, which sample documents go to which view. A row worked by hand is the weakest evidence: say so in the report.

### 6. Rewrite (per pipeline)

**Granularity: one asset per target.** Each location the pipeline writes is an asset keyed by the target (mapping.md). Several targets fed by shared snaps are one `@dg.multi_asset` with one spec per target, so the shared work runs once. Sources no pipeline writes are `dg.AssetSpec`s the sink depends on (lineage only); a source another pipeline writes is a dependency on that pipeline's asset. The transform snaps between are plain Python functions over lists of dicts, named after the snap labels, inside the asset. A snap that calls an outside system and needs its own failure or retry becomes its own asset or op (`@dg.graph_multi_asset`); an asset that only reads gets `RetryPolicy` from the snap's retry settings; one that writes never does, and its read retries are then declared not preserved.

**The helper module.** Write `src/<pkg>/defs/shared/sl_ops.py` from [references/expressions.md](references/expressions.md) once per project, with its tests, and beside it `sl_docs.py` (CSV and JSON reading and writing, joins, splitting). Every path read and written goes through `sl.get` / `sl.set_path`; every expression becomes calls to it, with the original expression as a comment beside it.

**Documents, not DataFrames.** SnapLogic streams JSON documents with nested fields, mixed types and no schema. Keep them as lists of dicts; do not push them through pandas (it infers types and turns missing fields into NaN). Use DataFrame components only where the documents are flat records and the differences are declared; [mapping.md](references/mapping.md#flat-records-the-pipeline-components) says which snap becomes which step.

**Resources.** One resource per account in `defs/resources/<account>/defs.yaml` (table in mapping.md), environment variable names only. The asset asks for it by `resource_key` (`required_resource_keys={"<key>"}` and `context.resources.<key>`), calls the methods mapping.md lists after checking their signatures in the installed package, and runs in a concurrency pool named after the account where the target limits connections.

**Paths.** A path with no scheme (SnapLogic's own file store) resolves under the folder named by `SNAPLOGIC_FILE_ROOT`: `Path(os.environ["SNAPLOGIC_FILE_ROOT"]) / path.lstrip("/")`. Other schemes go through their resource (mapping.md, Files).

**Parameters, partitions, children, errors.** Parameters become a `dg.Config` on the asset with the export's defaults. Exactly one date-named parameter with an ISO default becomes daily partitions (the rule is in mapping.md). Pipeline Execute of a child in the export becomes a function call (per document, with parameters; the child's open input view takes the parent's document) or an asset dependency (once, no data); a child outside the export becomes a `SnapLogicProjectComponent` task (bridge, one invocation per document). The error pipeline becomes a stopped `@dg.run_failure_sensor` (or an `event_automation` rule in YAML). Details: [references/mapping.md](references/mapping.md), Orchestration; patterns: [references/examples.md](references/examples.md).

**What to write.** Under `src/<pkg>/defs/<pipeline>/`: `<pipeline>.py` with the assets, a job named after the pipeline and, when the task list gives a schedule, a schedule with that cron and timezone, created stopped. In component style both are components: `asset_job` (`job_name`, the assets in `asset_keys`, or a selection such as `+key:"orders"` in `asset_selection` when its schema has that field, run tags in `tags`) and `cron_schedule` (`schedule_name`, `existing_job_name`, `cron_expression`, `execution_timezone`, `run_config`). Use Python (`dg.define_asset_job`, `dg.ScheduleDefinition`) in module style, or for a setting those components lack. A pipeline another pipeline feeds gets no schedule: it runs when its upstream pipeline's assets update, with `automation_condition=dg.AutomationCondition.eager().allow(<the upstream pipeline's assets>)`, never a bare `eager()`. A bare `eager()` also waits on the never-materialized source `AssetSpec`s and so never fires. The YAML form is an `AutomationConditionApplicatorComponent` rule (`preset: eager`, `allow_selection`) in `defs/<pipeline>/automation/defs.yaml`. Keep each `defs.yaml` in its own subfolder: `dg` treats a folder holding `defs.yaml` as one component and does not load Python files beside it.

A minimal shape (the whole module and its test are in [references/examples.md](references/examples.md)):

```python
orders_csv = dg.AssetSpec(key=["files", "orders_csv"], kinds={"csv"}, group_name="split_orders")

@dg.multi_asset(specs=[dg.AssetSpec(["files", "out", "urgent_csv"], deps=[orders_csv]),
                       dg.AssetSpec(["files", "out", "normal_csv"], deps=[orders_csv])])
def split_orders_files(context: dg.AssetExecutionContext, config: SplitOrdersConfig):
    docs = [_shape(d, {"flag_all": config.flag_all}) for d in sl_docs.csv_parse(sl_docs.file_path("orders.csv").read_bytes())]
    ...
```

(Verify every name with `dagster-expert`; this shows the shape, not a pinned API.)

**The header.** **One** header accounts for **every snap** of the pipeline, one line each, in the docstring at the top of the pipeline's module:

- `<id> (<class>, <label>): replaced by asset `<key>`` (a target, or a source spec)
- `<id> (<class>, <label>): folded into `<key>`` (transforms inside an asset; add `: route 0 to ...` where it helps)
- `<id> (<class>, <label>): reimplemented in `<key>`` (a Script snap whose logic was rewritten)
- `<id> (<class>, <label>): bridged to task `<name>`` (a `SnapLogicProjectComponent` task)
- `<id> (<class>, <label>): dropped: <reason>` (Document consumer, a snap with no effect)
- `error_pipeline (<name>): replaced by sensor `<name>``

Every key named must exist in the loaded definitions. Then list the components and resources used (id and fields set) and anything not preserved.

**The decision record.** Under the header, a paragraph starting `Decision record:`, then one line per behaviour the spec shows: `- <behaviour>: preserved`, `- <behaviour>: not preserved: <why>`, or `- <behaviour>: assumed: <rule used>`. Verdict first, then detail. Behaviours to cover when present: `expressions` (each untranslated one, or "all translated"), `null-safe access`, `csv parsing`, `csv formatting`, `json framing`, `router unmatched documents`, `union order`, `join`, `aggregate order`, `sort nulls`, `data validation`, `file paths`, `file action`, `http output shape`, `http errors`, `pagination`, `salesforce api`, `sql`, `accounts`, `parameters`, `child pipelines`, `error pipeline`, `error views`, `retries`, `schedule`, `failure semantics`, `script`, `settings not applied` (runtime-only settings holding a non-default value, mapping.md). A line with no verdict is not counted.

**Catalog on every asset** (changes no run): `group_name` the pipeline, `description` from the snap labels, `kinds` naming the systems touched, `owners` from the pipeline's author when it is an email, `code_version` from a hash of the `.slp`, `dagster/row_count` (documents written) and the paths or table written as materialization metadata, `dagster/table_name` or `dagster/uri` on targets and sources where they apply, and column schema and lineage where a Mapper feeds a table ([references/snap-rules.md](references/snap-rules.md#catalog-extras)).

**Asset checks.** A Data Validator becomes a blocking `@dg.asset_check` that fails when documents were rejected. Add a non-blocking check that warns when a run writes nothing, if the pipeline's owner expects data every run.

**Code hygiene.**
- The job named after the pipeline must not share its name with any asset or `@multi_asset` function: Dagster refuses two definitions with one name (`Conflicting definitions found in repository`). Name the function `<pipeline>_files` or after its target.
- Never write `from __future__ import annotations`. Dagster reads type hints at runtime, so postponed annotations break asset, config and resource loading. Quote a forward reference instead.
- Pass `encoding="utf-8"` to every text-mode `open`, `read_text` / `write_text`, CSV read or write you write by hand and every text-mode `subprocess` call; decode CSV input as `utf-8-sig`. The platform default (cp1252 on Windows) breaks on non-ASCII text.

### 7. Platform layer

- **Tasks** become schedules (scheduled tasks, cron and timezone from the intake, created stopped), jobs launched by a sensor or API (triggered tasks), or stay in SnapLogic behind a bridge (Ultra tasks).
- **Accounts** become resources, one per account; `.env.example` lists every variable name.
- **Error pipelines** become stopped run-failure sensors.
- **SnapLogic features** with no counterpart (Designer, Manager permissions, Snaplex placement, run statistics beyond document counts): list them in the report.

### 8. Check (acceptance)

A pipeline is accepted only when all of these pass. Record each result in the migration log.

1. **Loads:** `dg check defs` passes, and `dg list defs --json` lists the job named after the pipeline and every asset and sensor the header names.
2. **Behavioural test:** a pytest (`tests/test_<pipeline>.py`) that copies the sample inputs into a temporary folder, points `SNAPLOGIC_FILE_ROOT` at it, materializes the pipeline's assets in process (`dg.materialize([...], run_config=...)` with the parameters), and asserts the expected output table of step 5: every target's content, for the defaults and for each parameter value the spec lists. Accounts are replaced in the test by a fake resource object with the same methods, never by real credentials. If SnapLogic fails on the sample by design, the rewrite fails the same way.
3. **Routes:** for every Router, Filter, Join and Data Validator, a test asserts which sample documents reach each view.
4. **Parity** (when the customer gave SnapLogic's output for the sample): the rewrite's outputs equal SnapLogic's (JSON compared parsed, CSV as rows, other text with line endings normalised). Otherwise record `parity: not run (no SnapLogic output)`, and the report says so.
5. **No secret values:** `grep -rn -i -E "(password|secret|token|api_key|client_secret)\s*[:=]\s*['\"][^'\"]+" src/` finds nothing, and no URL with embedded credentials (`://[^/@:]+:[^/@]+@`).
6. **No invented APIs:** every import resolves in the project's environment, every `defs.yaml` `type:` is listed by `dg list components --json`, every resource method called exists in the installed package, and the helper module's tests pass.
7. **Every snap accounted for:** each snap id from the inventory (and the error pipeline) appears once in the header, and each key it names appears in `dg list defs --json` (under `asset_key`). Link order kept: for every link between two snaps that map to different assets, the later snap's asset is downstream of the earlier one's (goto links and dropped snaps excepted).
8. **No stub left:** `grep -rn "SnapLogicCaveat(\|SNAPLOGIC-CAVEAT" src/` finds nothing outside `sl_ops.py` and `sl_docs.py` except guards the rules ask for (a Router document no route matched), each named in the decision record, or the pipeline is deferred with those snaps named.
9. **Decision record** covers every behaviour the spec shows.
10. **No coercion leak:** no expression was translated with bare Python `==`, `+`, truthiness or `or` / `and` on values that can be text, numbers or null; check each translation uses `sl.eq`, `sl.concat`, `sl.b`.

If a check fails, fix it and retry with the failure in context (cap around ten attempts, then defer with the failure class). When the same translation fails twice, fix the pattern (or the helper module, with a test) and re-apply it everywhere it was used.

**Validation ladder.** Static checks and sample-file runs need no credentials: run them freely. A run that calls an API, database, Salesforce org or SnapLogic task needs dev or sandbox values the user supplies, a temporary `DAGSTER_HOME`, and the user's yes after you show the exact assets and target. A target whose name does not say it is non-production counts as production.

### 9. Side by side, then cutover

Run the SnapLogic task and the Dagster job on the same non-production inputs, each writing to its own location, and compare as in check 4. Then write `cutover-<pipeline>.md`: the SnapLogic task to disable and the Dagster schedule or sensor to enable, accounts by name, what stayed bridged or deferred, parity evidence, rollback (re-enable the task, stop the schedule), decommission. The SnapLogic task is stopped, not deleted, until Dagster has run a full cycle cleanly. You never disable, start or delete anything in production yourself: print the steps for a person, one pipeline at a time. Do not cut over a pipeline with an open stub.

### 10. Report

State the tier and outcome per pipeline, every snap's outcome, the losses plainly, the accounts map (names only), parity evidence (or `not run`), and the deferred and bridged lists with reasons. Spot-check ten `complete` claims before delivering it.

## References

- [references/reading-pipelines.md](references/reading-pipelines.md): the `.slp` JSON: snaps, settings, views, links, accounts, parameters, and the settings keys of each snap.
- [references/mapping.md](references/mapping.md): every construct and snap to Dagster: assets and asset keys, accounts to resources (with fields and methods), shaping, files, services, orchestration.
- [references/snap-rules.md](references/snap-rules.md): the exact rule per snap: defaults, parsers and formatters, shaping, pass-through and empty results, HTTP pagination, catalog extras.
- [references/expressions.md](references/expressions.md): the strict helper module, the translation table, what not to translate, and its tests.
- [references/examples.md](references/examples.md): a whole pipeline rewritten and tested; account, Pipeline Execute and error pipeline patterns.
- [references/repo-migration.md](references/repo-migration.md): tiers (observe, bridge, rewrite), estate layout, shared accounts, the estate map, parallel subagents, waves.
