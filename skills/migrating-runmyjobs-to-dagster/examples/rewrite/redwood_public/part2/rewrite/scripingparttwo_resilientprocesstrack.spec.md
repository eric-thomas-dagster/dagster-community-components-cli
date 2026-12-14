# Specification: RunMyJobs process definition `ScripingPartTwo_ResilientProcessTrack`

Facts read from the extracted model (what RunMyJobs holds) and from the converter's report (what the converter does with this unit today). Statements marked *inferred* are not facts. No secret value is in this file: credential-like parameter values and credential-looking assignments in commands are replaced, and connections are names only.

- application: $2; description: Do a loop with child processes and wait for them using Resilient Completion Strategy , track progress for restart; unit id `scripingparttwo_resilientprocesstrack`
- time zones named: none; run window (chain or process): none

## What it does (from the facts)

- a standalone redwoodscript process definition in application $2
- its own description reads: 'Do a loop with child processes and wait for them using Resilient Completion Strategy , track progress for restart'
- no submit frame or file event in the export starts it (it may be started by a person, another chain or an event) *inferred*

## What the converter does with it today

- disposition: **stubbed** (report status `needs review`); collapsed to one asset: False; assets: scripingparttwo_resilientprocesstrack
- stubbed (fails with RMJ-CAVEAT until ported): ScripingPartTwo_ResilientProcessTrack
- degraded (translated with a stated difference): none
  - RedwoodScript is not auto-translated; port the source (kept in the asset body) by hand or with the planned LLM pass
- manifest units: U006

## Parameters

- `Iterations` (in, Number): default `10`
- `SleepTime` (in, Number): default `60`
- `RanIterations` (out, Number): default none

## Graph

- edges (earlier -> later): none

## Calls

### `ScripingPartTwo_ResilientProcessTrack` (redwoodscript, definition `ScripingPartTwo_ResilientProcessTrack`)

- step: (standalone); upstream: none; application $2
- queue: System (the converter makes it pool `system`); Maximum Starts: 1 (retries here = 0, the meaning of Maximum Starts is unconfirmed); timeout: None s; run as: default (not enforceable in Dagster)
- connection (name): none; success exit codes besides 0: none; run window: none; declared outputs: none
- resolved parameters: `{"Iterations": "10", "SleepTime": "60"}`
- RedwoodScript patterns (read the catalog entry before porting; port the logic, do not stub it unless the entry says the construct has no Dagster counterpart):
  - **submit_and_wait**: submits another definition and waits for it (the submitted job is upstream work of this one); evidence `waitForJob`; see `reference/rewrite-patterns/submit-and-wait.md`
  - **wait_for_children**: waits for the jobs it submitted (children) and may kill them when it fails; evidence `waitForAllChildren`; see `reference/rewrite-patterns/wait-for-children.md`
  - **output_parameters**: passes values between jobs through job parameters (an output parameter, or a submitted job's parameter read back); evidence `getOutValueNumber`, `setJobOutputParameter`, `setOutValueNumber`; see `reference/rewrite-patterns/output-parameters.md`
  - looks up definition `System_Sleep` by name: a RunMyJobs built-in the converter maps
- converter: U006 -> scripingparttwo_resilientprocesstrack [needs review/stub]; RedwoodScript is not auto-translated; port the source (kept in the asset body) by hand or with the planned LLM pass
- command / SQL / script (verbatim):

```
{
  BigDecimal it = jcsJob.getJobParameterByName("RanIterations").getOutValueNumber();
  int prevIterations = (it == null ? 0 : it.intValue());
  if (prevIterations > 0)
  {
    jcsSession.waitForAllChildren(jcsJob);
  }
  for (int i = prevIterations; i < Iterations.intValue(); i++)
  {
    jcsOutLog.info("Submitting a sleep, iteration " + i);
    JobDefinition jobDefinition = jcsSession.getJobDefinitionByName("System_Sleep");
    Job aJob = jobDefinition.prepare();
    aJob.setDescription("Running Sleep iteration " + i);
    JobParameter jp = aJob.getJobParameterByName("MilliSeconds");
    jp.setInValueNumber(new BigDecimal(SleepTime.intValue() * 1000));
    storeOutputParameter(i + 1);
    jcsSession.persist();
    jcsSession.waitForJob(aJob);
    jcsJob.refreshObject();
  }
}
private void storeOutputParameter(int iterations)
{
  jcsJob.getJobParameterByName("RanIterations").setOutValueNumber(new BigDecimal(iterations));
  jcsJobContext.setJobOutputParameter("RanIterations", new BigDecimal(iterations));
}
```

## Schedules and calendars

- none in the export (the extractor warns when a CAR export holds no submit frames; named calendars are not parsed)

## Queues

- queue `System` -> pool `system`: limit not declared (caps steps running at once across all runs; the limit is set on the Dagster instance); declared in export: True; used by ScripingPartTwo_ResilientProcessTrack; shared with units: Audit_UserLastLoginTimes, ScripingPartTwo_ResilientProcess, ScripingPartTwo_ResilientProcessAutodiscover, ScripingPartTwo_ResilientProcessAutodiscoverWait, ScripingPartTwo_ResilientProcessAutodiscoverWaitKillChildren, ScripingPartTwo_TemporaryCountedLock, ScripingPartTwo_TemporaryLock

## Partitions, owners, run-window rules

- none

## Preconditions, status handlers, events, notifications

- none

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

- `ScripingPartTwo_ResilientProcessTrack` (call): ScripingPartTwo_ResilientProcessTrack (redwoodscript)
- `System` (queue): queue (pool system)
