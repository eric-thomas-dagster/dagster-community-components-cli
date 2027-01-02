# Control flow and behaviour patterns

Dagster shapes for the Airflow constructs that need more than a table row. **Native Dagster form first; plain Python inside one asset is the stated fallback** (then `fallback to plain Python: <reason>` in the decision record). Each section gives the shape, the header line, the decision-record line and what is lost. Check names with `dagster-expert` before relying on them; the shapes below were run on Dagster 1.13 in the full edition's tests.

## Contents

- What Dagster can and cannot express
- Branching
- Short circuit
- A task that skips itself
- Trigger rules
- Dynamic mapping
- Sensors
- depends_on_past
- Callbacks
- Pools and concurrency
- Timeouts and SLAs
- Templates, params, Variables, Connections
- XCom and TaskGroups
- Virtualenv, external Python, containers
- LatestOnly and cross-DAG

## What Dagster can and cannot express

Dagster fixes the shape of a run before it starts. A step whose required upstream output was skipped is skipped; between separate assets the only trigger rule is `all_success`. A step below a *failed* step never runs in the same run.

| Airflow state or scenario | Dagster form | Same behaviour? |
|---|---|---|
| `success`, `failed` | asset materializes / step fails, run fails | exact |
| `up_for_retry` | `RetryPolicy` | policy exact; no per-attempt history per task |
| `upstream_failed` | downstream step not run | exact for separate assets |
| branch not taken, own asset | optional output not yielded: not materialized, steps below skipped, run succeeds | exact |
| branch not taken, folded into one asset | not executed, no state | state lost: declare it |
| join with `none_failed_min_one_success` / `one_success` | `graph_asset` with a fan-in `list` input | exact, same run |
| `all_done` after an upstream **failure** | a cleanup job started by a run-status sensor on `FAILURE` (Trigger rules) | same effect and timing; it is a run of its own, and the sensor must be on |
| mapped task with 0 items | `DynamicOut(is_required=False)`: everything below skipped | exact |
| `deferred`, `queued`, `scheduled`, `removed` | none | not expressible |
| sensor `mode="reschedule"` | a Dagster sensor that requests the run | closest |
| `depends_on_past` waiting | a guard that fails | closest (fails instead of waiting) |

**What folding loses** (say it in the decision record): per-step retries (one policy for the whole asset), per-step visibility, partial restart, and Airflow's `skipped` state. If any matters, use a `@dg.graph_asset` with one op per step and a `RetryPolicy` on each op.

Do not add `can_subset=True` to model a runtime decision: it is launch-time selection.

## Branching

`BranchPythonOperator`, `@task.branch`.

**(a) Branches lead to different assets.** A `graph_multi_asset`: the branch task is an op with one optional output per branch, and **each branch task is its own op**. The op of the branch not taken ends `STEP_SKIPPED`, which is Airflow's `skipped`; its asset is not materialized. Do not yield the branch assets from one `multi_asset` step: the branch tasks then have no step, and their `skipped` state is lost.

```python
def pick() -> str:                       # the original branch callable
    return "path_a"

@dg.op(out={"path_a": dg.Out(is_required=False), "path_b": dg.Out(is_required=False)})
def choose_path(context):
    chosen = pick()
    context.add_output_metadata({"followed": [chosen]}, output_name=chosen)
    yield dg.Output([chosen], output_name=chosen)

@dg.op
def path_a(_go) -> None: ...             # Airflow task: STEP_SKIPPED when not chosen

@dg.op
def path_b(_go) -> None: ...

@dg.graph_multi_asset(outs={"path_a": dg.AssetOut(is_required=False), "path_b": dg.AssetOut(is_required=False)})
def branch_assets():
    a, b = choose_path()
    return {"path_a": path_a(a), "path_b": path_b(b)}
```

The branch op's value is Airflow's branch XCom: the list of followed task ids. Downstream work depends on the branch asset (`deps=["path_a"]`) and is skipped with it. Map the branch task to the `choose_path` op, never to a branch asset. Tested in [examples.md](examples.md#5-branch-tasks-as-assets).

**(b) Branch then rejoin into one product** (`none_failed_min_one_success`): a `graph_asset` whose branch op has an optional output per branch and whose join takes a **list**:

```python
@dg.op(out={"a": dg.Out(is_required=False), "b": dg.Out(is_required=False)})
def decide():
    if pick() == "a": yield dg.Output("x", output_name="a")
    else:             yield dg.Output("y", output_name="b")

@dg.op
def join(results: list) -> list:          # holds only the branches that ran
    return results

@dg.graph_asset
def rejoined() -> list:
    d = decide()
    return join([do_a(d.a), do_b(d.b)])   # the list is the fan-in; join(do_a(..), do_b(..)) would be all_success
```

**Join as a separate top-level asset below skippable branches** is skipped if *any* upstream is skipped (`deps` and `Nothing` inputs do not help). For a `none_failed` / `all_done` join across separate assets, use a join `graph_asset` that takes the branch assets as inputs, wraps each in a pass-through op, and fans in over a list; or yield an always-present marker next to the optional outputs and have the join depend on the marker. `AutomationCondition.any_deps_updated()` on a separate join runs it in a *later* run: an approximation, say so.

**Fallback:** the branch callable and the chosen work inside one asset (`if/else`), the join as code after it.

Header (native): `<branch_task>: replaced by op `choose_path` in `branch_assets``, `<task_a>: replaced by op `path_a` (asset `path_a`): skipped when not chosen`.
Header (fallback): `<not_taken>: folded into `<asset>`: branch not taken (Airflow marks it skipped; here it has no state)`.
Record: `- skip/branch: preserved` or `- skip/branch: fallback to plain Python: <reason>`.

## Short circuit

`ShortCircuitOperator`, `@task.short_circuit`. Airflow ends the short-circuit task `success` and skips what is below (only the direct downstream with `ignore_downstream_trigger_rules=False`).

```python
@dg.multi_asset(specs=[dg.AssetSpec("check_ready"), dg.AssetSpec("check_ready_go", skippable=True, deps=["check_ready"])])
def check_ready_gate():
    yield dg.MaterializeResult(asset_key="check_ready")         # always: the task succeeded
    if is_ready():                                               # the original callable, called once
        yield dg.MaterializeResult(asset_key="check_ready_go")

@dg.asset(deps=["check_ready_go"])
def guarded_work() -> None: ...                                  # skipped when the condition is false

@dg.asset(deps=["check_ready"])
def always_after() -> None: ...                                  # all_done / none_failed: still runs
```

Several short-circuit tasks sharing one callable: one gate per task from a factory that **calls** the callable; never replace the call with a hard-coded `True`/`False`.

An optional-output asset (a generator with `output_required=False` that `return`s before yielding) also skips what is below, but then the short-circuit task itself reads skipped. A non-generator `return None` does not skip: the `None` counts as output.

Header: `<sc_task>: replaced by asset `check_ready``; `<guarded>: replaced by asset `guarded_work` (skipped when the condition is false)`.
Fallback: an early `return` in the asset holding the guarded work. Never mark the short-circuit task itself skipped.

## A task that skips itself

`AirflowSkipException`, Bash exit code 99 (`skip_on_exit_code`), `@task.skip_if`.

- Native: its own optional-output asset (not yielded when skipping).
- When the skip must stay visible and downstream must still run: materialize with metadata `{"airflow/state": "skipped"}` and return a sentinel; an `all_success` consumer checks the sentinel and propagates it, an `all_done` consumer ignores it. Header: `<task>: replaced by asset `<key>`; Airflow's skipped state is recorded as metadata airflow/state=skipped`. (`task_graph_job` writes the same state under both `task/state` and `airflow/state`; write both if other readers use the neutral name.)
- Fallback: `if <condition>: return` before the work inside the asset.
- Bash: exit 99 skips, any other non-zero exit fails. Reproduce both.
- In a job of ops: the op yields none of its outputs, so steps below it end `STEP_SKIPPED`, and it logs `airflow/state: skipped` (log line or output metadata). Its own step ends success: declare that. `task_graph_job` does this for `skip_exit_code` and for a callable raising `SkipStep` / `AirflowSkipException`, writing the state as both `task/state` and `airflow/state`.

Never yield nothing from an ordinary (required-output) asset: that is a failure.

## Trigger rules

**In a job of bash / Python tasks, or of pods, containers, SQL and waits (`component` steps), use `task_graph_job` first.** Its `trigger_rule` field implements `all_success`, `all_done`, `none_failed`, `none_failed_min_one_success` and `one_success`, and records each step's Airflow state in metadata under both the neutral `task/state` and `airflow/state` (both are emitted; the step id likewise as `task/id` and `airflow/task_id`). Hand-write the patterns below only when its fields cannot express the task. Under the default `all_success`, a hand-written join takes one input per upstream, never one fan-in list: a list input runs as soon as any upstream has produced, so a skipped upstream no longer stops it.

| Rule | Folded into one asset | Separate assets |
|---|---|---|
| `all_success` | call order; an exception stops the rest | automatic |
| `none_failed`, `none_failed_min_one_success`, `one_success` | the join runs after the branches | `graph_asset` fan-in `list` join (see Branching) |
| `all_done` | native: `@dg.success_hook` + `@dg.failure_hook` on the asset; fallback: `try/finally` | last op with a `list` input + a run-status sensor for failed runs (below). The run is still failed; in Airflow a successful `all_done` leaf makes the DAG run a success: say so |
| `one_failed`, `all_failed` | `except` around the work, then the handler | a `run_failure_sensor` launching a handler job (after the run; sensor must be running) |
| setup / teardown | teardown op plus a `failure_hook` on the workers (Setup and teardown below) | `try/finally` in one op |

**`all_done` tail below a task that may skip:** keep its edge. Make the tail a `graph_asset` taking every upstream asset as an input, each through a pass-through op, into a fan-in list: it runs with whichever upstreams materialized.

**`all_done` step at the end of a job whose steps may fail or be skipped (preferred):** two parts, tested in [examples.md](examples.md#8-a-cleanup-that-always-runs-last).
1. *Runs that succeed:* the cleanup is an ordinary op with one `list` input, given the output of the job's **first** op (it always runs) and of the last op: `cleanup([items, report(...)])`. It waits for both, and still runs when the last op was skipped (an empty `.expand`, a branch not taken). With the last op alone as its input, it would be skipped too.
2. *Runs that fail:* `@dg.run_status_sensor(run_status=dg.DagsterRunStatus.FAILURE, monitored_jobs=[job], request_job=cleanup_job)` starts a one-op job with the same function, the same `RetryPolicy` and the run's partition or id. A failed run has ended completely, so no other step is still using what the cleanup removes. Skip it when the cleanup step itself was what failed. Add `CANCELED` if a stopped run must be cleaned up too.
Header: `<task>: replaced by op `cleanup` in job `<job>`; after a failed run, by job `<job>_cleanup``. Record: `- trigger rules: preserved: all_done as a last op, and as a job started by a run-status sensor after a failure (the sensor must be on)`.

**Do not use the executor setting `require_upstream_step_success: false` for this.** With it a step starts as soon as its inputs exist, **not** when its upstream steps have ended (checked on Dagster 1.13.35):
- under the multiprocess executor (the default) a cleanup fed by a `done` signal yielded before the work runs **while the work is still going on**, and can delete files in use;
- a `list` input with a skipped upstream never becomes complete: the run **hangs** instead of ending;
- when something further up fails, the steps between never start, never send `done`, and the cleanup does not run at all.

**Do not delete shared files from a `failure_hook` when steps run side by side** (mapped steps, parallel branches): the hook runs as soon as one step fails, while its siblings are still working.

**`all_done` tail below a task that may fail, without the executor setting:** the failing upstream catches its own error after its last retry and returns `dg.Output(None, metadata={"airflow/state": "failed", "error": str(e)})`; the tail is an ordinary asset below it. Raise while `context.retry_number` is below the retry count so retries still apply. Declare that the Dagster step succeeds and a failure hook will not fire (write the `on_failure_callback` effect in the asset).

Header: `<task>: folded into `<asset>`: trigger_rule all_done becomes try/finally`. Record: `- trigger rules: preserved` or `not preserved: <why>`.

## Setup and teardown

Airflow runs a teardown once its setup succeeded, **even when a worker in its scope failed**, and the teardown's own result does not decide the run. Dagster never runs a step below a failed step, so a teardown op downstream of the workers does not run after a failure. Pattern: the teardown is an op on the success path (its own step, as in Airflow) **and** a `failure_hook` on every worker in its scope that runs the same teardown function. Give the resource a name the hook can rebuild (from the run id), or record it where the hook can read it.

```python
def cluster_name(run_id: str) -> str:    # deterministic, so the hook can find it
    return f"etl-{run_id[:8]}"

@dg.failure_hook
def teardown_on_failure(context: dg.HookContext):
    delete_cluster(cluster_name(context.run_id))   # Airflow's teardown after a failed worker

@dg.op
def setup(context) -> str:
    return create_cluster(cluster_name(context.run_id))

@dg.op
def work(cluster: str) -> str:
    run_job(cluster)
    return cluster

@dg.op
def teardown(cluster: str) -> None:      # success path: its own step
    delete_cluster(cluster)

@dg.graph_asset
def job_result():
    return teardown(work.with_hooks({teardown_on_failure})(setup()))
```

Never make the teardown wait in code for another step (polling the event log): it races and hides the edge. Use `try/finally` inside one op only when setup, work and teardown can share one step. The registry's `scoped_setup_teardown` runs them as resource hooks: setup and teardown then have no step state (see Resource cleanup below). Tested in [examples.md](examples.md#6-teardown-that-runs-after-a-failure).

**Resource cleanup.** Many Airflow setup/teardown pairs only open and close something a task uses: a connection, a client, a session, a lock, a temp directory. That is a Dagster resource with `setup_for_execution` / `teardown_after_execution` (or `yield_for_execution`: set up, `yield self`, clean up in `finally`); its teardown runs even when the step fails. Rules: (1) under the default multiprocess executor a resource is set up and torn down **in every step's process that uses it**, not once per run, so use a resource for per-step plumbing, never for a setup that must happen once per run (creating a cluster, a schema, a lease shared by several workers): that stays an op with the patterns here, or the job uses `in_process_executor` (then once per run). (2) Resource setup and teardown have no step state; when Airflow shows the teardown task's result and it matters, use ops. (3) Prefer a registry resource that already closes its client; when you write one, release what it holds in `teardown_after_execution` and never raise from it. Header: `<setup>, <teardown>: replaced by resource `<name>` (setup_for_execution / teardown_after_execution, per step; no step state)`.

Hooks reference: [Dagster hooks](https://dagster.io/docs/api/dagster/hooks) (`@failure_hook`, `@success_hook`, `HookContext`).

**Nested scopes on the in-process executor.** Only on `in_process_executor`, where one step runs at a time: on the multiprocess executor the teardown would start while the worker is still working (Trigger rules above), and no op in such a job may have a `list` input with an upstream that can be skipped. Configure it with `step_dependency_config: {require_upstream_step_success: false}`. Each worker yields a `Nothing` output `done` **before** its work, and the teardown takes that `done` (plus the setup's value) as inputs. A failed worker then still lets its teardown run as its own step, and work below the teardown (an outer worker after an inner teardown) runs too, as in Airflow. Every other step still needs its inputs, so nothing else runs after a failure: only ops fed a `done` signal do. Prefer this when teardowns are ops in a job (a DAG that persists nothing) or when work sits below a teardown. Limit in a **chain** of workers (`w1 >> w2 >> teardown`): if `w1` fails, `w2` never starts, so its `done` never arrives and the teardown step does not run (a fan-in list of `done` signals does not help; verified on Dagster 1.13.35). Keep the `failure_hook` on the earlier workers for that case, and declare that the teardown then runs inside the hook and its step shows as not run.

```python
def maybe_fail(name: str) -> None:       # stands in for the task's real work
    if os.environ.get("FAIL_TASK") == name:
        raise RuntimeError(f"{name} failed")

@dg.op
def outer_setup() -> str:
    return "cluster"

@dg.op(out={"done": dg.Out(dg.Nothing), "result": dg.Out(is_required=False)})
def inner_worker(context, cluster: str):
    yield dg.Output(None, "done")        # signal first: the teardown may run even if the work fails
    maybe_fail("inner_worker")
    yield dg.Output("ok", "result")

@dg.op(ins={"worker_done": dg.In(dg.Nothing)})
def inner_teardown(cluster: str) -> str:  # runs after inner_worker, success or failure
    return cluster

@dg.op(out={"done": dg.Out(dg.Nothing)})
def outer_worker(cluster: str):           # below inner_teardown: runs after an inner failure, as in Airflow
    yield dg.Output(None, "done")
    maybe_fail("outer_worker")

@dg.op(ins={"worker_done": dg.In(dg.Nothing)})
def outer_teardown(cluster: str) -> None:
    pass

# A step starts once its inputs exist, even if the upstream step failed afterwards. In-process
# only: elsewhere it would start while that step is still running. A step never runs without its inputs, so only ops fed a "done" signal (the teardowns) run after a failure.
teardown_executor = dg.in_process_executor.configured(
    {"step_dependency_config": {"require_upstream_step_success": False}}
)

@dg.job(executor_def=teardown_executor)
def nested_setup_teardown():
    cluster = outer_setup()
    done, _result = inner_worker(cluster)
    after_inner = inner_teardown(cluster, worker_done=done)
    outer_teardown(cluster, worker_done=outer_worker(after_inner))
```

Limits: `execute_in_process` and `dg.materialize` replace the job's executor and ignore this config, so test with `dg.execute_job(dg.reconstructable(...))` (examples.md, 7) and say in the decision record that in-process runs stop at the first failure. The setting applies to the whole job: give every op its real inputs. A teardown that fails fails the run (Airflow ignores teardown results): declare it if a teardown can fail. Record: `- setup/teardown: preserved (executor require_upstream_step_success=false; teardowns run after failed workers as their own steps)`.

If you cannot use it (the steps are assets in a `graph_asset` launched by automation, or the team runs jobs in process), use the failure-hook pattern above and, for nested scopes, declare that work below an inner teardown does not run after an inner failure.

Header: `<teardown>: replaced by op `teardown`; after a failed worker it runs in failure hook `teardown_on_failure` (no step state)`. Record: `- setup/teardown: preserved (teardown after failure runs in a hook; its step shows not run)`.

## Dynamic mapping

**First decide: mapping or partitions.** When `.expand` iterates over a **literal list of independent business keys** (countries, customers, regions) known when the code is written, prefer one asset with a `StaticPartitionsDefinition` of those keys: each key gets its own materialization history, re-runs and backfills, which is what teams move to Dagster for. This changes the run model (one run per key or one backfill, not one run for all keys), so declare it: `- mapped tasks: redesigned as static partitions <keys> (Airflow ran all keys in one run)`. A downstream task that reads one map index depends on that partition (`dg.AssetIn(partition_mapping=dg.SpecificPartitionsPartitionMapping(["CH"]))`). When the list is **computed at run time** (an API, a query, a file listing), use `DynamicOut` as below.

`.expand`, `.expand_kwargs`, `.partial().expand`, mapped task groups.

```python
@dg.op(out=dg.DynamicOut(is_required=False))
def fan_out(context):
    for i, item in enumerate(list_items()):               # the expand() argument
        yield dg.DynamicOutput(item, mapping_key=str(i))
    # zero items: nothing yielded, everything below is skipped (Airflow's empty expand)

@dg.op(retry_policy=dg.RetryPolicy(max_retries=2))         # per-item retries
def process_item(item):                                    # leave the return UNANNOTATED, never "-> None"
    return process(item)                                   # the original function, called once per item

@dg.op
def collect(results: list) -> list:
    return results

@dg.graph_asset
def processed() -> list:
    return collect(fan_out().map(process_item).collect())
```

- Call the user's function once per item with the arguments Airflow passed (`process(**item)` for `expand_kwargs`; `process(letter=l, num=42)` for `partial(num=42).expand(letter=...)`). Do not fold the fan-out into one call over the whole list.
- The plain `DynamicOut()` collects `[]` and runs the next step on zero items: use it only when downstream should run on an empty list.
- A mapped op annotated `-> None` cannot be collected: the run fails where Airflow succeeds.
- Mapped instance that skips: give the mapped op `out=dg.Out(is_required=False)` and yield nothing for a skipped item, so the collected list holds only successful items (Airflow drops skipped instances; never keep a `None`). Key values by item index and sort in the collector.
- Mapped task group: map a `@dg.graph` (the group body) over the items: `fan_out().map(group_body).collect()`. Collected in item order, so a pull with `map_indexes=1` is `collected[1]`. Do not unroll into one asset per item.
- One failed item fails the run; the others ran; the step after `.collect()` does not run: the same as Airflow.
- Items that are tracked units across runs: `DynamicPartitionsDefinition`, one partitioned asset.
- `.map(f)`, `.zip(a, b)` and `.concat(...)` on an upstream result: the fan-out op builds the list as Airflow does (`[f(x) for x in src]`, `list(zip(a, b))` or `itertools.zip_longest` with `fillvalue`, `[*a, *b]`), with `f` copied unchanged. An item for which `f` raises `AirflowSkipException` is left out, as Airflow skips that instance.
- Mapped operator classes (`MyOp.partial(...).expand(...)`): one instance per item, the `partial` arguments fixed and each item's values merged over them.
- Fallback: a loop in the asset (`[process(i) for i in items]`); lost: per-item retries, visibility, partial restart.

Header: `<mapped_task>: replaced by op `process_item` in asset `processed``. Record: `- mapped tasks: preserved` or `fallback to plain Python: <reason>`.

## Sensors

Airflow: poke every `poke_interval` until true; after `timeout` fail (skip with `soft_fail=True`); `mode="reschedule"` frees the worker.

**Native (anything but a short wait): never `time.sleep` in an asset.** A Dagster sensor evaluates the condition and requests the run:

```python
@dg.sensor(job=downstream_job, minimum_interval_seconds=60)
def file_arrived(context: dg.SensorEvaluationContext):
    if object_exists(bucket, key):                    # the poke
        return dg.RunRequest(run_key=key)             # run_key dedupes
    return dg.SkipReason("not there yet")
```

For an async external job mid-pipeline: asset A submits and returns the job id; a sensor polls completion and requests the run holding asset B. Pipes is the other route for a job that reports back. The wait is outside every run, so there is no timeout state: say so (`sensor modes`).

**Fallback (short wait, follow-on work in the same run):** a poll loop in the asset: check, `time.sleep(poke_interval)`, raise `dg.Failure` after `timeout` (with `soft_fail`, record `airflow/state: skipped` and return). Holds the worker like `mode="poke"`.

Header: `<sensor>: replaced by sensor `file_arrived`` or `folded into `<asset>`: poke loop`.

## depends_on_past

Dagster has no per-task previous-run dependency. Guard in the asset:

```python
@dg.asset(partitions_def=daily)
def loaded(context: dg.AssetExecutionContext):
    keys = context.assets_def.partitions_def.get_partition_keys()
    i = keys.index(context.partition_key)
    if i > 0 and keys[i - 1] not in context.instance.get_materialized_partitions(context.asset_key):
        raise dg.Failure(f"depends_on_past: partition {keys[i - 1]} has not been materialized")
    ...
```

Unpartitioned: fail when this step's latest failure is newer than the asset's latest materialization (read with `context.instance.get_event_records(...)`). A self-dependency with `TimeWindowPartitionMapping(start_offset=-1, end_offset=-1)` is lineage only: it does not block a run. Record: `- depends_on_past: preserved as a guard that fails when the previous partition is missing (Airflow waits, not fails)`.

## Callbacks

The callback body often does the real work of an alert. **Keep the body as written; build the context dict it reads** (`ti` / `task_instance` with `task_id`, `dag_id`, `run_id`, `state`, `try_number`; `dag`, `dag_run`, `run_id`, `ds`, `exception`).

```python
def make_failure_hook(task_id, fns):
    @dg.failure_hook(name=f"on_failure_{task_id}")
    def hook(context: dg.HookContext):
        ctx = airflow_context(DAG_ID, task_id, context.run_id, "failed", exception=context.op_exception)
        for fn in fns:                         # a list of callbacks: each in order
            try: fn(ctx)
            except Exception: context.log.exception("callback failed")   # as Airflow: state unchanged
    return hook

@dg.asset(hooks={make_failure_hook("load", [alert_oncall])})
def load(): ...
```

`airflow_context(...)` is a small helper you write that returns that dict (`ti` can be a `types.SimpleNamespace`). A failure hook fires once, after the last attempt. `on_retry_callback`: inside the step, on a failed attempt with retries left, call it, then raise `dg.RetryRequested` (hooks do not fire on retries). DAG-level callbacks: `@dg.run_status_sensor(run_status=dg.DagsterRunStatus.FAILURE, monitored_jobs=[job])`, after the run, no task context. `sla_miss_callback`: no run-level form; use freshness alerts and say so.

Record: `- callbacks: preserved` when every kind the spec lists is wired.

## Pools and concurrency

`pool="<name>"` on the asset or op (on the ops of a `graph_asset`, not the graph asset). The limit is instance configuration: `dagster instance concurrency set <pool> <n>`. Airflow's slot count lives in its database, so ask for it and write who must set it in the header and report. `op_tags={"dagster/concurrency_key": ...}` is an older, different mechanism. `max_active_runs` is a run-level tag limit (`tag_concurrency_limits` in the run queue configuration). `pool_slots > 1` and per-run limits have no one-to-one form.

Header: `<task>: replaced by asset `<key>`; pool `<name>``. Record: `- pools: preserved (limit configured outside the code)`.

## Timeouts and SLAs

- `dagrun_timeout`: run tag `dagster/max_runtime` (seconds) in `tags=` of the job (not `op_tags`). Enforced only with run monitoring enabled in the deployment: say so.
- `execution_timeout` of a task: `timeout_seconds` on a component that has it, `execution_timeout_seconds` on a `task_graph_job` step (Python steps too from library 0.10.353). In your own code: a deadline (a subprocess `timeout=`, a client timeout, `signal.alarm`).
- `sla`: `freshness_policy=dg.FreshnessPolicy.time_window(fail_window=...)`. SLA measures from the scheduled start, freshness from the data's age: not the same.

Record: `- timeouts/sla: preserved` or `not preserved: <why>`.

## Templates, params, Variables, Connections

- `{{ ds }}`, `{{ ds_nodash }}`, `{{ data_interval_start }}` / `_end`, `{{ logical_date }}`, `macros.ds_add`: a time-partitioned asset's `context.partition_key` / `context.partition_time_window`. An unpartitioned asset only has the run time, which is not Airflow 2's data interval: record `not preserved: ds is the run time`, or partition the asset.
- An expression with no direct counterpart (`{{ logical_date.strftime('%H') }}`, a filter, `{% if %}`): compute it in Python. A Jinja construct you cannot translate is `not preserved`, not guessed.
- `{{ params.x }}`: a `dg.Config` field. `{{ var.value.x }}` / `{{ var.json.x }}`: an environment variable read by name (`AIRFLOW_VAR_<KEY>`; `json.loads` for `var.json`). `macros.json`, `macros.uuid`, `macros.random`, `macros.time`, `macros.dateutil`: the same Python modules in the render context. `{{ conn.x }}` and other `macros.*`: compute in Python or declare `not preserved`.
- `templates_dict` and `templates_exts` (`.sql` / `.sh` file arguments): read the file and render it at run time with the same context; a missing template file fails the task, as in Airflow. Connections: a `ConfigurableResource` with `dg.EnvVar` fields, injected as an argument (mockable in tests).
- **In a `defs.yaml` never write `{{ ds }}`**: Dagster renders component YAML through Jinja at load time and it silently becomes `''`. Use the component's own run-time template feature if its schema has one (some registry components take `template_vars: true` with single-brace tokens like `{ds}`), else compute the value in Python.
- Partitioned assets change how the job is launched (one partition per run unless `BackfillPolicy.single_run()`, in which case read `context.partition_time_window`, not `context.partition_key`).

Record: `- templating / connections: preserved` or `not preserved: <why>`.

## XCom and TaskGroups

- A value the next asset needs: return it and take it as an asset argument. A value only for observability: `context.add_output_metadata(...)`. Tasks folded into one asset use local variables. Keyed pulls or pulls from several tasks: return a dict keyed by those names. Keep large or sensitive values out of metadata.
- TaskGroup in a job of ops: a nested `@dg.graph` named after the group, so step keys equal the Airflow task ids (`group1.task1`; nested groups nest graphs). Do not flatten ids to `group1__task1`. `task_graph_job` builds this from dotted step ids. Hand-written, define the ops and graphs as `<dag>__<task>` and call them under an alias (`.alias("task1")`), because op and graph names are unique in the whole project.
- TaskGroup in assets: tasks that persist distinct outputs become separate assets with `group_name` and `key_prefix` (`group.task` becomes key `group/task`; consumers name it with `dg.AssetIn(key=["group", "task"])`). A group used as a template becomes a factory function returning asset definitions.

## Virtualenv, external Python, containers

Dagster isolates dependencies per code location (own virtualenv or image) or through Pipes; it does not build a virtualenv per step at run time.

- `PythonVirtualenvOperator`, `@task.virtualenv`: first choice `pipes_python_asset` (`mode: uv` or `virtualenv`, the task's `requirements`): the callable keeps its own environment, record `- virtualenv: preserved (pipes_python_asset mode uv)`. When the callable reads the Airflow context or its values are not JSON: run in the project environment and add the `requirements` to the project; on a conflict, a separate code location or a pre-built interpreter via Pipes. Record `- virtualenv: not preserved: runs in the project environment; added <reqs>`.
- `ExternalPythonOperator`: `PipesSubprocessClient` on that interpreter (path from an env var, failing loudly when missing; never fall back to the current interpreter). The script uses `dagster_pipes.open_dagster_pipes()`, reads arguments with `pipes.get_extra(...)`, returns the value with `pipes.report_custom_message(...)`. JSON only; no Airflow context in the script.
- `@task.docker`, `@task.kubernetes`: `PipesDockerClient` / `PipesK8sClient` / `PipesECSClient`, or executor step tags with an image. The image needs Python and `dagster-pipes`.

## LatestOnly and cross-DAG

- `LatestOnlyOperator`: no equivalent skip. A schedule does not catch up missed ticks, but a launched backfill runs everything. Record `- latest only: not preserved: <why>` unless the DAG is never backfilled. Notifications it guarded move to a sensor.
- `ExternalTaskSensor` in the middle of a DAG: `wait_until_asset` with `condition: asset_updated` or `job_succeeded` (see mapping.md), also as a `component` step of a `task_graph_job`.
- `TriggerDagRunOperator`, `ExternalTaskSensor` at the start, dataset-triggered DAGs: the other DAG's asset is a dependency (a `dg.AssetSpec` when another code location owns it) and the downstream asset has `AutomationCondition.eager()` (or `on_cron(...)`). With `conf`: a `run_status_sensor` on the triggering job's success yielding `RunRequest(run_config=...)`. `wait_for_completion=True` is not reproduced (separate run). Record under `cross-DAG triggers`.
