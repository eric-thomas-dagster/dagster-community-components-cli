# Rewrite RunMyJobs chain `ScriptingIntro_LoopOverTableParameter` as idiomatic Dagster

You are writing the Dagster code for one RunMyJobs unit from scratch. Do not transform the RunMyJobs objects one for one: understand what the unit does from the specification below, then build what
a Dagster engineer would build for that behavior. The converter's output is a reference draft and the fallback if your rewrite fails the gates; it is not the model to imitate.

## 1. Load the skills and follow them

1. Load the **`dagster-expert`** skill (by name) and follow its component hierarchy: a community registry component first, an official `dagster-<vendor>` integration next,
   hand-written code last. Create the project with `uvx create-dagster project <name> --uv-sync` if it does not exist (never by hand) and scaffold with `dg scaffold defs`. Check every Dagster
   name and signature with it, with `dg` (`dg list components --json`, `--help`) or with the installed source. Do not invent an API.
2. Load the **`dagster-community-components`** skill (by name; for agents that load skills from files: `skills/dagster-community-components/SKILL.md` in this repository, with `reference/cli.md`, `reference/catalog.md`,
   `reference/writing-yaml.md` and `reference/demo-workflow.md`). Its hard rules apply: never invent a component id, config field or CLI flag; search by capability and vendor before concluding
   nothing exists; read the real schema before writing any `defs.yaml`; registry component first, official integration second, hand-written code last.
3. Follow `reference/demo-workflow.md` of that skill for every stage of this unit: **search** (`dagster-component search "<stage keywords>" --json`), **verify** that stages chain (`produces` /
   `consumes`, the README's `Pairs with`), **read the schema** (`dagster-component info <id>`, `dagster-component schema <id> --format json`), **add and wire** (`dagster-component add <id>` or
   `type: dagster_community_components.<Class>` with `--as-package`, in a `defs.yaml` that uses only fields you read), **validate** (`dg check defs`, `dg list defs --json`).
   `dagster-component list --available` lists the registry (plain `list` shows what is installed).
4. For each registry component you use, say in the header docstring which id you used and which schema fields you set, and name its validation tier (`validation_level` in
   `dagster-component search --json`). A component that is not `live` carries a caveat sentence. If you use an official integration or hand-written code instead, say why no registry component fit.

## 2. The specification (facts; statements marked inferred are not facts)

# Specification: RunMyJobs chain `ScriptingIntro_LoopOverTableParameter`

Facts read from the extracted model (what RunMyJobs holds) and from the converter's report (what the converter does with this unit today). Statements marked *inferred* are not facts. No secret value is in this file: credential-like parameter values and credential-looking assignments in commands are replaced, and connections are names only.

- application: $2; description: Loop over Table parameter example chain; unit id `scriptingintro_loopovertableparameter`
- time zones named: none; run window (chain or process): none

## What it does (from the facts)

- a chain of 1 step(s) with 1 call(s) of type(s): redwoodscript
- its own description reads: 'Loop over Table parameter example chain'
- its final call(s) are ScriptingIntro_LoopOverTableParameter/loop process (calls nothing else waits for)
- no submit frame or file event in the export starts it (it may be started by a person, another chain or an event) *inferred*

## What the converter does with it today

- disposition: **stubbed** (report status `needs review`); collapsed to one asset: False; assets: scriptingintro_loopovertableparameter__loop_process
- stubbed (fails with RMJ-CAVEAT until ported): ScriptingIntro_LoopOverTableParameter/loop process (System_Internal_Chain22931048)
- degraded (translated with a stated difference): ScriptingIntro_LoopOverTableParameter
  - RedwoodScript is not auto-translated; port the source (kept in the asset body) by hand or with the planned LLM pass
  - kept as one asset per call: step 'Step 2' is a stub step (it stays its own asset so it keeps its own lineage)
  - partitioned by the rows of RunMyJobs table 'ScriptingIntro_LoopOverTable' (a loop over its column 'value'): parameter 'p1' is the run's partition key ({partition_key})
  - step 'Step 1' loops over the rows of table ScriptingIntro_LoopOverTable (3 rows) and runs step 'Step 2' once per row: converted to static partitions, one per row (the values of column 'value'); parameter p1 of step 'Step 2' is the partition key; the driver step is gone. A run materializes one row: backfill every partition to run all rows, as the RunMyJobs loop did (the other steps run once per row too)
- manifest units: U006, U007

## Parameters

- none

## Graph

Steps run in order; calls in one step run in parallel, and every call waits for all calls of the step before.

1. step `Step 2`: `ScriptingIntro_LoopOverTableParameter/loop process`
- edges (earlier -> later): none

## Calls

### `ScriptingIntro_LoopOverTableParameter/loop process` (redwoodscript, definition `System_Internal_Chain22931048`)

- step: Step 2; upstream: none; application $2
- queue: none; Maximum Starts: 1 (retries here = 0, the meaning of Maximum Starts is unconfirmed); timeout: None s; run as: default (not enforceable in Dagster)
- connection (name): none; success exit codes besides 0: none; run window: none; declared outputs: none
- resolved parameters: `{"p1": ""}`
- RedwoodScript patterns (read the catalog entry before porting; port the logic, do not stub it unless the entry says the construct has no Dagster counterpart):
  - **plain**: no RunMyJobs API beyond output and parameters: plain logic, ported as Python; evidence `jcsOut`; see `reference/rewrite-patterns/README.md`
- converter: U006 -> scriptingintro_loopovertableparameter__loop_process [needs review/stub]; partitioned by the rows of RunMyJobs table 'ScriptingIntro_LoopOverTable' (a loop over its column 'value'): parameter 'p1' is the run's partition key ({partition_key}); RedwoodScript is not auto-translated; port the source (kept in the asset body) by hand or with the planned LLM pass
- command / SQL / script (verbatim):

```
{
  jcsOut.println("Output from parameter: " + p1);
}
```

## Schedules and calendars

- none in the export (the extractor warns when a CAR export holds no submit frames; named calendars are not parsed)

## Queues

- none

## Partitions, owners, run-window rules

- partitions: `{"param": "p1", "type": "static", "values": ["entry 1", "entry 2", "entry 3"]}` (the rows of RunMyJobs table `ScriptingIntro_LoopOverTable`, column `value`, that a loop step ran the next step over; the loop driver is not a step any more)

## Preconditions, status handlers, events, notifications

- extractor note on the chain: step 'Step 1' loops over the rows of table ScriptingIntro_LoopOverTable (3 rows) and runs step 'Step 2' once per row: converted to static partitions, one per row (the values of column 'value'); parameter p1 of step 'Step 2' is the partition key; the driver step is gone. A run materializes one row: backfill every partition to run all rows, as the RunMyJobs loop did (the other steps run once per row too)

## Connections and endpoints (names only)

- none. The converter reads a SQLAlchemy URL from `RMJ_CONN_<NAME>`; SAP and SMTP settings come from `SAP_*` / `SMTP_*` environment variables. Never write a value.

## Behaviours that must be preserved

- the order of steps and which calls may run in parallel (calls in one step run together; every call waits for all calls of the step before)
- every command, SQL statement and script exactly as given (the spec lists them verbatim), and the parameters passed to them
- the schedule: cron meaning, time zone, and any end date (a submit frame with several elements is a union of cycles)
- the concurrency each queue enforces (queue limits are shared across units, see ESTATE.md)
- retries from restart handlers and from Maximum Starts, timeouts, and which exit codes count as success
- what stops the run (a failing step stops the chain) and what continues (a status handler that marks a step completed on error: the failure is still visible, e.g. a WARN asset check, never silently swallowed)
- partitions (the run date, or the rows of a Table a loop ran over): one partition per key, each key passed to the step as its parameter
- run windows, including excluded dates, only-on dates and holidays: outside the window the step is skipped, not failed, and whether the steps after it still run
- events: what this unit waits for and what it raises for others (another unit may start on it)
- owners, where the model gives them
- notification targets (who is emailed) and connection names; secrets and credentials come from the environment, never from code

## Differences that are acceptable

- asset boundaries and names: one asset per data product or job outcome is fine; steps that only prepare an output may fold into the asset that uses it
- a chain may become asset dependencies, a task-chain component, or one asset; it must keep the order above
- queues become Dagster pools (the limit is configured on the instance, not in code); schedules become Dagster schedules with an explicit time zone
- status handlers, preconditions and notifications may become hooks, sensors, asset checks, automation conditions or alerts instead of steps
- RunMyJobs-only constructs with no Dagster counterpart (run_as user, process server, priority) may be dropped if the header docstring says so
- 'last day of month' and first/last business day are a candidate-day cron plus cron_schedule's calendar_condition; minute-level time windows have no exact cron form: a schedule function or an in-asset window check is acceptable, a silent change is not

## Objects the header docstring must account for

One line per object in the form `<id>: replaced by `<asset key>`` / `folded into `<asset key>`` / `merged into `<asset key>`` / `dropped: <reason>` (a call whose text is not kept verbatim says `reimplemented`).

- `ScriptingIntro_LoopOverTableParameter/loop process` (call): System_Internal_Chain22931048 (redwoodscript)
- `ScriptingIntro_LoopOverTableParameter#partitions` (partitions): partitioned by the rows of table ScriptingIntro_LoopOverTable (column value): ['entry 1', 'entry 2', 'entry 3']
- `ScriptingIntro_LoopOverTableParameter#note1` (extractor_note): the extractor saw but did not convert: step 'Step 1' loops over the rows of table ScriptingIntro_LoopOverTable (3 rows) and runs step 'Step 2' once per row: converted to static partitions, one per row (the values of column 'value'); parameter p1 of step 'Step 2' is the partition key; the driver step is gone. A run materializes one row: backfill every partition to run all rows, as the RunMyJobs loop did (the other steps run once per row too)


## 3. What to build: the target idioms

- **One asset per data product or job outcome.** A data product is a step whose output is persisted (a table, a file, a loaded fact) or consumed by more than the next step. Steps that only prepare
  or help produce one output may be part of the asset that needs them (one command or function), and the header says so.
- **A chain becomes asset dependencies, or a task-chain component.** A linear chain of command, SQL and script steps whose queue, retries and window agree may be ONE `TaskChainAssetComponent`
  (read its schema first); parallel calls in a step become assets that share the same upstream dependencies. Keep the order in the spec: every call waits for all calls of the step before it.
- **Queues become pools** (`pool="<queue name in lower_snake>"` on the asset, or the component's `pool` field). A pool has no limit until one is set on the instance: list the
  `dagster instance concurrency set <pool> <n>` commands in the header, using the limits in the spec. Several units may share one queue: use the same pool name.
- **Schedules become schedules or automation with an explicit time zone** (`dg.ScheduleDefinition(..., execution_timezone=...)`, or `CronScheduleComponent`). Use the cron and zone in the spec; a submit
  frame element with no cron form needs a schedule function or an in-asset check (a last day or first/last business day of the month is `cron_schedule`'s `calendar_condition`), stated in the header. Keep schedules stopped by default (`default_status`).
- **Status handlers, notifications, preconditions and events are not steps.** A restart handler becomes a retry policy; "mark completed on error" becomes an explicit, logged continue; a failure
  alert or an email becomes a run-failure or run-status sensor, a hook or an alert (the notification targets in the spec are kept by name); a precondition becomes an asset check, a run window or an
  automation condition; a wait for an event becomes a sensor or an upstream asset. Say in the header which one, for each.
- **Connections and endpoints by name only.** SQL connections read a SQLAlchemy URL from the environment variable `RMJ_CONN_<CONNECTION NAME IN UPPER CASE>` (the converter's convention; the gate points it at a local SQLite database to materialize the unit); SAP and SMTP settings come from the environment. Never copy a
  secret, a password, a token or a URL with credentials into code, YAML, tests or the header.
- **Keep commands and SQL exactly as given** (they are verbatim in the spec) unless you reimplement the step, in which case the header line for that call says `reimplemented` and why.
- **Structural checks only where the facts show something checkable** (the output is non-empty, the command exited with an allowed code). Do not invent business rules or thresholds.
- **Partitions stay partitions.** A unit with partitions in the spec gets the same partitions on every asset that holds a call: a run date becomes a daily (hourly, weekly, monthly)
  partitions definition with the spec's start; the rows of a Table a loop ran over become static partitions with exactly those keys, and the step reads its value from the partition key
  (`context.partition_key`, or `{partition_key}` in a component's command). The loop driver is not a step.
- **A tolerated failure stays visible.** A step RunMyJobs marks completed on Error records the failure and lets the chain carry on: `continue_on_failure: true` with
  `failure_check: warn` on the shell or task-chain component, or in Python catch the error, put it in the materialization's metadata and add a WARN asset check named
  `tolerated_failure`. Never swallow it.
- **Run windows skip, they do not fail.** Use the components' `run_window` fields (with `run_window_exclude_dates`, `run_window_only_on`, holidays and `on_window_closed` as the spec's
  rules say), or the same check at the top of a Python asset. A closed window with `on_window_closed: skip_downstream` skips what follows; the default lets it run.
- **Events between units are asset lineage.** An event this unit raises becomes an asset (or the materialization of an existing one) that the waiting unit depends on or watches with
  an automation condition or sensor; an event it waits for is the other way round. Name the event in the header.
- **Owners** in the spec go on every asset of the unit (`owners=[...]`, or the component's `owners` field).
- **Expression parameters** (`=...`, `${...}`) were evaluated by RunMyJobs at run time: translate each one to Python (a date expression becomes the partition key or `datetime`; a
  `Loop.getString(...)` becomes the partition key). Never pass the expression text through as a literal.
- **RedwoodScript is ported, not stubbed.** For each pattern the spec lists under a call (submit, submit and wait, wait for children, output parameters, locks, table loops, job history,
  plain logic), read its entry in `reference/rewrite-patterns/` of the RunMyJobs skill and build that Dagster shape: a submitted definition becomes an asset this one depends on (or
  that depends on it), waiting is lineage, locks are pools, output parameters are asset values or metadata. The script's text is not kept verbatim, so its header line says
  `reimplemented` and names what was dropped (a RunMyJobs API call with no counterpart). A script that administers RunMyJobs itself (`repository_admin`: creates or edits
  definitions, queues or process servers) has nothing to port: leave the converter's stub, say so, and the unit stays deferred for a person to retire it.
- **A loud stub is the only acceptable placeholder.** A step you cannot port (an SAP connector with no component, a missing definition, a repository-admin script) fails with
  `RMJ-CAVEAT: <reason>` in the right place in the graph, with its source kept in a comment. A body that returns success is never acceptable, and neither is silently leaving the step out.
- Preserve every behavior under "must be preserved" in the spec; the "acceptable differences" are yours to use.

## 4. Where to write it

- The unit's definitions go under `src/rmj_rewrite_redwood/defs/scriptingintro_loopovertableparameter/` or in `src/rmj_rewrite_redwood/defs/scriptingintro_loopovertableparameter.py`. A folder that holds a `defs.yaml` does not load Python modules next to it: put registry-component YAML in `scriptingintro_loopovertableparameter/components/defs.yaml` and hand-written modules in `scriptingintro_loopovertableparameter/python/` (with an `__init__.py` in each), and the header docstring in `scriptingintro_loopovertableparameter/__init__.py`. Define a job named
  `scriptingintro_loopovertableparameter` over the unit's assets (components output defines jobs through the schedule component; a hand-written module defines it with `dg.define_asset_job`) and the schedule(s) from the spec.
- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_slug>/__init__.py` when the unit is components-only YAML) are a docstring that accounts for every object under
  "Objects the header docstring must account for" in the spec: one line per object, `<id>: replaced by `<asset key>`` / `folded into `<asset key>`` / `merged into `<asset key>`` /
  `dropped: <reason>`; name only the replacing asset(s) or sensor(s) in backticks right after the verb and put details after a parenthesis or a semicolon (a later backticked name is read as another replacement); add `reimplemented` on a call whose command you did not keep verbatim. After that list: the registry components and tiers used, the pool commands, and every behavior you
  could not preserve or verify (stated, not hidden). A RunMyJobs object that is not accounted for fails the gate.
- Secrets: environment variables and resources only.

## 5. The acceptance gates

Your rewrite is accepted only when `runmyjobs-to-dagster accept rewrite/scriptingintro_loopovertableparameter.spec.json --project <project root> --pkg <package> [--manifest migration_manifest.json]`
passes every gate (a gate that cannot run fails; it is never skipped silently):

1. **definitions load**: `dg check defs` passes in the project.
2. **definitions match the spec**: `dg list defs --json` and the loaded definitions show, for this unit: every RunMyJobs call accounted for in the header maps to an existing asset; each earlier-to-later
   pair in the spec's graph (0 here) is kept (the later asset is downstream of the earlier one, or both are folded into one asset); schedules equal the spec's
   (cron and time zone: none); pools equal none; retries match
   the spec's per-call retries on the asset that holds the call; every asset that holds a call carries the spec's partitions
   (static: entry 1, entry 2, entry 3) and owners
   (none).
3. **commands preserved**: each command or SQL text in the spec (1 here) appears in your code or YAML after normalising whitespace and parameter references, or its header line
   says `reimplemented`.
4. **completeness**: every object in the spec's accounting list (3 here) is named in a header docstring with what happened to it.
5. **generated pytest**: `tests/test_scriptingintro_loopovertableparameter_rewrite.py` is written for you and run: the definitions load, the asset keys, dependencies, schedule and pools from the header are present, and, when the
   unit has no external system, the unit materializes with fake or local resources (a command that only echoes runs for real; SQL runs against a local SQLite URL). A unit with an external system
   (SAP, SMTP, a missing definition, a stub) is checked for shape only and the gate says why; there is no fake pass.
6. **structural asset checks** exist where the spec's facts support them (an output the converter derived a check for), and pass when materialized.
7. **no secrets**: a scan of your code, YAML and tests finds no credential-looking literal.
8. **no invented APIs**: every import resolves and every component `type:` is an importable class.

A rewrite that fails a gate stays **deferred** with the failure recorded; fix the cause and run the gates again. The manifest records `route: rewrite` and the gate result for every unit this spec
covers (U006, U007). Never mark a unit complete yourself and never edit the gate results.

## 6. The converter's output (reference and fallback)

No converter output path is given (disposition `stubbed`; stubbed: ScriptingIntro_LoopOverTableParameter/loop process (System_Internal_Chain22931048); degraded: ScriptingIntro_LoopOverTableParameter). Work from the spec.

If the rewrite cannot pass the gates, the converter's output is what ships (a stubbed call stays pending or deferred as the converter left it). Say plainly in your final message what you could not
preserve or verify.

## 7. Cost

This route spends model effort on every unit (reading the spec, searching the registry, writing and iterating until the gates pass). Use it where idiomatic output matters or the converter stubs or
degrades the unit; the converter stays the default for what it translates cleanly.
