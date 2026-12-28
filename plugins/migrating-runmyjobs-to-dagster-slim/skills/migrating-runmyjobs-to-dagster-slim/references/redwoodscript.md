# RedwoodScript to Dagster

RedwoodScript is Java-like code that runs inside RunMyJobs. Most scripts either compute something (port to Python) or drive RunMyJobs itself: submit other definitions, wait for them, loop over tables, hold locks, read job history, edit the repository. Those become Dagster structure (lineage, partitions, pools, run history), not Python that imitates RunMyJobs.

Classify each script by the RunMyJobs API calls it makes (a script can match several patterns), port it, and write a header line that says `reimplemented: <pattern>`. The script text is not kept, so the spec must hold it verbatim.

Python for a ported script goes in a sibling folder of the unit's `defs.yaml` (`defs/<unit_id>_py/<module>.py`), never next to the `defs.yaml`. Keep the asset key the YAML side expects (`<unit_id>__<call>`), so YAML assets can depend on it.

## Contents

- [Patterns](#patterns)
- [Plain logic](#plain-logic)
- [Submit and wait](#submit-and-wait)
- [Submit without waiting](#submit-without-waiting)
- [Wait for children](#wait-for-children)
- [Output parameters](#output-parameters)
- [Locks](#locks)
- [Table loops](#table-loops)
- [Job history and reports](#job-history-and-reports)
- [Repository administration](#repository-administration)
- [The RunMyJobs API, call by call](#the-runmyjobs-api-call-by-call)

## Patterns

| Pattern | Detected by | Dagster shape |
|---|---|---|
| plain | only `jcsOut`, `jcsErr`, parameters | Python in one asset |
| submit and wait | `getJobDefinitionByName(...).prepare()` then `waitForJob` | the submitted definition is an upstream asset; its parameters are config |
| submit | `prepare()` with no `waitForJob`; `setQueue`, `setRequestedStartTime`, `setParentJob(null)` | a downstream asset in its own run (automation condition), a pool for the queue, a sensor for "later" |
| wait for children | `waitForAllChildren`, `setCompletionStrategy`, `getNumChildJobs`, `killJobWithParent` | a fan-out (`DynamicOut` + `.map().collect()`) inside a `graph_asset` |
| output parameters | `setJobOutputParameter`, `setOutValue...`, `getOutValue...` | the asset's return value and its materialization metadata |
| lock | `createJobLock`, `getJobLockByName`, `JobLock` | a pool limited on the instance, or the run's executor limit |
| table loop | `loopOverNextJobChainStep`, `getTableByName` | static partitions (`partition_rows` on the looped component) |
| job history | `executeObjectQuery(Job.TYPE, ...)`, `getJobByJobId`, `getChildJobs`; every Report | Dagster's run history |
| repository admin | `createJobDefinition`, `createJobChain`, `duplicate()`, `setDefaultExpression`, `Queue.hold()/release()` | nothing to port: retire |

## Plain logic

```python
# jcsOut.println("Output from parameter: " + p1);
@dg.asset(key="<unit_id>__<call>", group_name="<unit_id>", kinds={"python", "runmyjobs"})
def print_param(context: dg.AssetExecutionContext, config: PrintParamConfig) -> None:
    context.log.info(f"Output from parameter: {config.p1}")
```

Header: `<CHAIN>/<call>: replaced by `<key>` (reimplemented: plain)`.

## Submit and wait

The script prepares definition X, sets its parameters, persists (submits) and waits; it fails if X fails. In Dagster, X is an asset upstream of the script's asset; waiting is the dependency; X's parameters are a `dg.Config` with the script's values as defaults. When X is already a unit of the migration, depend on that unit's asset instead of writing a new one.

```python
class SleepConfig(dg.Config):
    milliseconds: int = 60000          # jp.setInValueNumber(new BigDecimal(60000))

@dg.asset(group_name="<unit_id>")
def system_sleep(context: dg.AssetExecutionContext, config: SleepConfig) -> None:
    time.sleep(config.milliseconds / 1000)

@dg.asset(deps=[system_sleep], group_name="<unit_id>")
def submit_job_and_wait(context: dg.AssetExecutionContext) -> None:
    context.log.info("the submitted job finished")   # what the script did after waitForJob
```

A `System_Sleep` X can be a `wait_until_asset` (`condition: delay`) in YAML instead. Lost: the child's RunMyJobs job id and parent link.

## Submit without waiting

X runs after the script in its own run, and the script does not wait. X gets `automation_condition=dg.AutomationCondition.eager()` (or an `automation_condition_applicator` rule `preset: eager` on X) and depends on the script's asset; the automation condition sensor must be on. `setQueue(Q)` is `pool="<q>"` on X. `setRequestedStartTime(now + 1 hour)` is a sensor that reads the script asset's latest materialization and requests X's run once the hour has passed (cursor = the materialization's storage id, so one run per materialization). Lost: the exact start time (approximated by the sensor interval).

## Wait for children

The script submits N children (often N of one definition), waits for all of them, resumes after a restart without resubmitting finished ones, and kills children when it is killed.

```python
@dg.op(out=dg.DynamicOut(int))
def submit_iterations(context: dg.OpExecutionContext):
    for i in range(3):                                 # Iterations parameter
        yield dg.DynamicOutput(i, mapping_key=f"iteration_{i}")

@dg.op(retry_policy=dg.RetryPolicy(max_retries=1))
def sleep_once(context: dg.OpExecutionContext, i: int) -> int:
    return i

@dg.op
def all_done(context: dg.OpExecutionContext, results: list[int]) -> int:
    return len(results)

@dg.graph_asset(group_name="<unit_id>")
def resilient_process():
    return all_done(submit_iterations().map(sleep_once).collect())
```

Resume after a restart: re-execute the run from failure (succeeded children do not rerun). Kill with the parent: terminating the run stops every step. When the children are different definitions, make each an upstream asset instead of a fan-out. Lost: a child running on after its parent died.

## Output parameters

A value a later call needs is the asset's return value; the downstream asset takes it as an input (use a persistent IO manager when runs are not in one process). A value to show, or to read back on the next run, is materialization metadata:

```python
@dg.asset(group_name="<unit_id>")
def resilient_process_track(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    prev = context.instance.get_latest_materialization_event(context.asset_key)
    md = prev.asset_materialization.metadata if prev and prev.asset_materialization else {}
    ran = int(md["RanIterations"].value) if "RanIterations" in md else 0
    for i in range(ran, 3):
        context.log.info(f"Running iteration {i}")
    return dg.MaterializeResult(metadata={"RanIterations": 3})
```

For a shell call whose Out parameter is printed last on stdout: `return_last_stdout_line: true` on the producing `shell_command_asset` makes that line the asset's value.

## Locks

- A **temporary lock** over one script's children (one at a time, or a counted lock of N): the job's executor limit, `dg.multiprocess_executor.configured({"max_concurrent": N})` on the job that runs the unit. Other runs are unaffected.
- A **named lock** shared by several definitions or chains: `pool: <lock_slug>` on every asset that took it, limit `dagster instance concurrency set <lock_slug> 1` (or N). List the command in the header and the report: a pool has no limit until it is set.
- A lock some jobs take **shared** and others **exclusive**, or a counted resource where jobs take different amounts: `resource_gate` on the components ([edge-cases.md](edge-cases.md#locks-and-resources)).

Lost: a lock held across unrelated jobs and released mid-step (pools are per step).

## Table loops

A RedwoodScript step loops the next step over a Table's rows; the looped step reads columns with `=Loop.getString('<column>')`. Put the rows on the looped call's component with `partition_rows`, and use `{partition.<column>}` where the script used the column:

```yaml
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: sap_reports__abap_run
  command: "run_report.sh {partition.abap} {partition.variant}"
  env_vars: {JOBNAME: "{partition.jobname}"}
  partition_rows:
    - {key: "1", jobname: JOB_A, abap: ZREP_A, variant: V1}
    - {key: "2", jobname: JOB_B, abap: ZREP_B, variant: V2}
```

The rows come from the export's `Table/` file (`TableValue` `Key`, `ColumnName`, `ColumnValue`), copied verbatim; a test checks they match. A row filter in the driver (`row -> row.jobname == P`) becomes the set of keys (one asset per filtered set). The driver step is dropped (header line). A run materializes one row; backfill every partition to run them all, as the loop did. Lost: editing the Table in RunMyJobs at run time (a change is now a code change). `sql_asset`, `sap_job_trigger_asset` and `email_send_asset` take `partition_rows` too; a Python asset reads its row from `context.partition_key` with a `dg.StaticPartitionsDefinition`.

- **Keys must be distinct.** Two rows with the same key value: add a column to the key, or use the row number.
- **A loop inside a scheduled chain** ran every row each night; a schedule tick runs one partition. Keep it unpartitioned instead (one asset that loops over the rows in Python, or one asset per row when there are few), or write a schedule that requests every key per tick. Never leave a scheduled loop as one partition per tick without saying so.
- **A filter that uses a column inside an expression**, or a loop over several tables: port it as Python, not `partition_rows`.

## Job history and reports

That data leaves with RunMyJobs. Rebuild the report on Dagster's run history (an asset reading `context.instance.get_run_records(limit=...)` and writing counts as metadata), or retire it. A forecast of scheduled jobs is the schedules' future ticks (UI, GraphQL). Lost: history from before the cutover (export it first if it matters).

## Repository administration

Scripts that create, duplicate or edit definitions and chains, mass-update defaults, hold or release queues, or maintain process servers have nothing to port: Dagster definitions are code changed by commits. Leave a loud stub (`RMJ-CAVEAT: administers RunMyJobs; retired`), mark the unit `retired (administers RunMyJobs)` in the log, and ask a person to confirm nothing depended on it. Holding a queue becomes stopping the schedules and sensors that start its work, or setting its pool limit.

## The RunMyJobs API, call by call

| RedwoodScript | Dagster |
|---|---|
| `jcsOut.println(x)`, `jcsOutLog.info(x)`, `jcsErr.println(x)` | `context.log.info(x)` / `context.log.error(x)` |
| a definition parameter | a `dg.Config` field, or the partition key when it varies per run |
| `jcsSession.getJobDefinitionByName("X").prepare()` + `jcsSession.persist()` | X is an asset; a dependency or automation condition starts it |
| `aJob.getJobParameterByName("P").setInValue...(v)` | config for X, or a constant in X |
| `jcsSession.waitForJob(aJob)` | X upstream of this asset |
| `waitForAllChildren`, `setCompletionStrategy(ExternalWaitForChildJobs)` | the fan-in of a fan-out |
| `jcsJobContext.killJobWithParent(jcsJob)` | nothing: terminating the run stops every step |
| `aJob.setQueue(jcsSession.getQueueByName("Q"))` | `pool="q"` on X |
| `aJob.setRequestedStartTime(...)` | a schedule, or a sensor that requests the run when due |
| `aJob.setParentJob(null)` | X in its own run |
| `jcsJobContext.setJobOutputParameter("P", v)` | return v, or `MaterializeResult(metadata={"P": v})` |
| `jcsSession.createJobLock()`, `JobJobLock` | a pool, or the executor's `max_concurrent` |
| `jcsJobContext.loopOverNextJobChainStep(...)` | static partitions (`partition_rows`) |
| `jcsSession.executeObjectQuery(Job.TYPE, ...)`, `getJobByJobId`, `getChildJobs` | `context.instance.get_run_records(...)` or the GraphQL API |
| `createJobDefinition`, `createJobChain`, `duplicate()`, `setDefaultExpression`, `Queue.hold()/release()` | not ported (repository administration) |
| `DateTimeZone.expressionNow("add 1 hour")`, date libraries | `datetime`, and the partition key's or schedule tick's date for run-date logic |

Check every Dagster name above with the `dagster-expert` skill before writing it; these are shapes, not pinned signatures.
