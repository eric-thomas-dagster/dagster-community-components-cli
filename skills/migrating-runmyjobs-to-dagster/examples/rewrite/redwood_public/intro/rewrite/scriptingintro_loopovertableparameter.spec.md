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
