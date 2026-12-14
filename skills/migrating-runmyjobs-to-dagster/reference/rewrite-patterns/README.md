# Rewrite patterns: RedwoodScript to Dagster

What the rewrite route (`reference/rewrite-route.md`) builds for each RedwoodScript pattern. `analyze` detects the patterns in every RedwoodScript call
(`src/runmyjobs_to_dagster/rewrite/redwoodscript.py`, by the RunMyJobs API calls in the source) and lists them in the spec with the evidence; the prompt sends
the rewrite here. The patterns were read from Redwood Software's public exports (`tests/fixtures/redwood_public`, Apache-2.0): 25 RedwoodScript sources (22
definitions and 3 inline chain scripts), each of which matches at least one pattern below, and together they use every pattern.

Each pattern has a page (`<pattern>.md`: when it applies, the Dagster shape, the header line, what is lost) and, where there is runtime behavior to show, a
`.py` with working code. **Every `.py` is run by `tests/test_rewrite_patterns.py` on the installed Dagster, and the behavior its page claims is asserted**
(lineage, partitions, pools, the sensor's delay, the value read back). `index.json` lists them for tools.

| Pattern | The script... | Dagster shape | Page | Example |
|---|---|---|---|---|
| `submit_and_wait` | submits a definition and waits for it (`waitForJob`) | the submitted definition is an upstream asset; its parameters are run config | [submit-and-wait.md](submit-and-wait.md) | `submit_and_wait.py` |
| `submit` | submits without waiting; standalone, on a queue, or later (`setQueue`, `setRequestedStartTime`) | a downstream asset in its own run (`AutomationCondition.eager()`), a pool for the queue, a sensor for "later" | [submit.md](submit.md) | `submit.py` |
| `wait_for_children` | waits for all its child jobs, resumes after a restart, kills children on failure | a fan-out (`DynamicOut` + `.map().collect()`) inside a `graph_asset`; re-execution from failure; terminating the run | [wait-for-children.md](wait-for-children.md) | `wait_for_children.py` |
| `output_parameters` | writes an output parameter, or reads one back | the asset's value (input of downstream assets) and its materialization metadata | [output-parameters.md](output-parameters.md) | `output_parameters.py` |
| `lock` | holds a job lock, one or N at a time, maybe temporary | a pool limited on the instance; a per-run executor limit for a temporary lock | [locks.md](locks.md) | `locks.py` |
| `table_loop` | loops the next chain step over a Table's rows | static partitions keyed by the row key; the row's columns looked up from the key | [table-loop.md](table-loop.md) | `table_loop.py` |
| `job_history` | reads RunMyJobs's job history or schedule (reports, forecasts) | Dagster's run history (instance run records, `RunHistoryToWarehouseJobComponent`, GraphQL) | [job-history.md](job-history.md) | `job_history.py` |
| `repository_admin` | creates or edits definitions, chains, queues, process servers | nothing to port: Dagster definitions are code; retire the script | [repository-admin.md](repository-admin.md) | none |
| `plain` | calls no RunMyJobs API beyond output and its parameters | plain Python in the asset | this page, below | none |

## The RunMyJobs API, call by call

| RedwoodScript | Dagster |
|---|---|
| `jcsOut.println(x)`, `jcsOutLog.info(x)`, `jcsErr.println(x)` | `context.log.info(x)` / `context.log.error(x)` |
| a definition parameter (`Iterations`, `SleepTime`, ...) | a field of a `dg.Config` class on the asset, or the partition key when it varies per run |
| `jcsSession.getJobDefinitionByName("X").prepare()` + `jcsSession.persist()` | X is an asset; the dependency (or automation condition) starts it: see `submit` / `submit_and_wait` |
| `aJob.getJobParameterByName("P").setInValue...(v)` | run config for X (`run_config={"ops": {"x": {"config": {"p": v}}}}`), or a constant in X when it never changes |
| `jcsSession.waitForJob(aJob)` | X upstream of this asset |
| `jcsSession.waitForAllChildren(jcsJob)`, `setCompletionStrategy(ExternalWaitForChildJobs)` | the fan-in of a fan-out |
| `jcsJobContext.killJobWithParent(jcsJob)` | nothing: a failed step stops what depends on it, and terminating the run stops every step |
| `aJob.setQueue(jcsSession.getQueueByName("Q"))` | `pool="q"` on X |
| `aJob.setRequestedStartTime(...)` | a schedule, or a sensor that requests the run when due |
| `aJob.setParentJob(null)` (standalone) | X in its own run, not a step of this one |
| `jcsJobContext.setJobOutputParameter("P", v)` | return v, or put it in `MaterializeResult(metadata=...)` |
| `jcsSession.createJobLock()` / `JobJobLock` | a pool, or the executor's `max_concurrent` |
| `jcsJobContext.loopOverNextJobChainStep(...)` | static partitions |
| `jcsSession.executeObjectQuery(Job.TYPE, ...)`, `getJobByJobId`, `getChildJobs` | `context.instance.get_run_records(...)` or the GraphQL API |
| `createJobDefinition`, `createJobChain`, `duplicate()`, `setDefaultExpression`, `Queue.hold()/release()` | not ported: definitions are code (see `repository-admin.md`) |
| `DateTimeZone.expressionNow("add 1 hour")`, the `Custom_Date` library | `datetime` (and the partition key's date for run-date logic) |

## Plain logic

A script that only computes and prints (the inline chain step `System_Internal_Chain22931048`: `jcsOut.println("Output from parameter: " + p1)`) is ported
as Python in the asset: `context.log.info(f"Output from parameter: {p1}")`. Its header line says `reimplemented` because the text is not kept verbatim.

## The header line

A ported script's text is not kept, so the call's line in the unit's header docstring reads, for example:

```
ScripingIntro_SubmitJobAndWait/ScripingIntro_SubmitJobAndWait: replaced by `submit_job_and_wait` (reimplemented: submit_and_wait; System_Sleep is the upstream asset `system_sleep`)
```

and it names anything dropped (`dropped: jcsSession.persist has no counterpart`, only where it matters).
