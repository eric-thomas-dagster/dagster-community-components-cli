# Worked examples

Eight Airflow patterns and their Dagster rewrites, each with the module header, the decision record and the test that proves the behaviour. Every example below was run on Dagster 1.13 (`pytest`, real `dg.materialize()` runs): copy the shapes, then check names with `dagster-expert` for your version.

## Contents

- [Test helper: step states](#test-helper-step-states)
- [1. Branch with a join (`@task.branch`, `none_failed_min_one_success`)](#1-branch-with-a-join)
- [2. Short circuit (`ShortCircuitOperator`)](#2-short-circuit)
- [3. Dynamic mapping (`.expand`) with an upstream that can fail](#3-dynamic-mapping)
- [4. Dataset trigger (`schedule=[Dataset(...)]`)](#4-dataset-trigger)
- [5. Branch tasks as assets](#5-branch-tasks-as-assets)
- [6. Teardown that runs after a failure](#6-teardown-that-runs-after-a-failure)
- [7. Nested setup and teardown, full Airflow semantics](#7-nested-setup-and-teardown-full-airflow-semantics)
- [8. A cleanup that always runs last](#8-a-cleanup-that-always-runs-last)

## Test helper: step states

Assert Airflow's task states through Dagster's step events. A step that never started (Airflow's `upstream_failed`) has no event, so it is absent.

```python
import dagster as dg

def step_states(result) -> dict:
    """Map each step key to success / skipped / failed. A step that never started is absent ("not run")."""
    states = {}
    for e in result.all_events:
        if e.is_step_success:
            states[e.step_key] = "success"
        elif e.is_step_skipped:
            states[e.step_key] = "skipped"
        elif e.is_step_failure:
            states[e.step_key] = "failed"
    return states
```

Step keys: an asset's step is its name (`refresh_report`); an op inside a graph asset is `<asset>.<op>` (`orders_published.load_full`); a mapped op is `<asset>.<op>[<mapping_key>]`.

## 1. Branch with a join

Airflow:

```python
@task.branch
def pick_load():
    return "load_full" if is_full_load_day() else "load_delta"

@task
def load_full(): return 1000

@task
def load_delta(): return 10

@task(trigger_rule="none_failed_min_one_success")
def publish(): ...

pick_load() >> [load_full(), load_delta()] >> publish()
```

Dagster: the branch is an op with optional outputs; each branch task keeps its own step (so its `skipped` state is visible); the join takes both as a fan-in list and runs with whichever branch ran.

```python
"""Airflow DAG `orders_branching`.

pick_load: replaced by op `pick_load` in asset `orders_published`
load_full: replaced by op `load_full` in asset `orders_published`: skipped when not chosen
load_delta: replaced by op `load_delta` in asset `orders_published`: skipped when not chosen
publish: replaced by op `publish` in asset `orders_published`: trigger_rule none_failed_min_one_success becomes a fan-in

Decision record:
- skip/branch: preserved (optional outputs; the branch not taken is STEP_SKIPPED)
- trigger rules: preserved (fan-in runs when at least one input arrived)
- xcom: preserved (each branch's return value is the input of publish)
"""
import dagster as dg

def is_full_load_day() -> bool:          # was the branch callable's condition
    import datetime
    return datetime.date.today().weekday() == 0

@dg.op(out={"load_full": dg.Out(is_required=False), "load_delta": dg.Out(is_required=False)})
def pick_load():
    if is_full_load_day():
        yield dg.Output("full", output_name="load_full")
    else:
        yield dg.Output("delta", output_name="load_delta")

@dg.op
def load_full(_go) -> int:
    return 1000

@dg.op
def load_delta(_go) -> int:
    return 10

@dg.op
def publish(loaded: list) -> int:        # fan-in: runs with whichever branch ran
    return sum(loaded)

@dg.graph_asset
def orders_published():
    full, delta = pick_load()
    return publish([load_full(full), load_delta(delta)])

orders_job = dg.define_asset_job("orders_branching", selection=[orders_published])
defs = dg.Definitions(assets=[orders_published], jobs=[orders_job])
```

Test:

```python
import dagster as dg
import ex_branch
from helpers import step_states

def run(monkeypatch, full: bool):
    monkeypatch.setattr(ex_branch, "is_full_load_day", lambda: full)
    return dg.materialize([ex_branch.orders_published])

def test_delta_day(monkeypatch):
    r = run(monkeypatch, False)
    assert r.success
    s = step_states(r)
    assert s["orders_published.load_full"] == "skipped"
    assert s["orders_published.load_delta"] == "success"
    assert s["orders_published.publish"] == "success"
    assert r.output_for_node("orders_published") == 10

def test_full_day(monkeypatch):
    r = run(monkeypatch, True)
    s = step_states(r)
    assert s["orders_published.load_delta"] == "skipped"
    assert r.output_for_node("orders_published") == 1000
```

## 2. Short circuit

Airflow:

```python
check_new_rows = ShortCircuitOperator(task_id="check_new_rows", python_callable=has_new_rows)
check_new_rows >> refresh_report
```

Dagster: the Airflow task is an always-materialized asset holding the callable's value (Airflow's XCom, and the task always ends `success`); a marker asset is yielded only when the value is truthy, and downstream depends on the marker. The registry's `conditional_asset` builds the same shape from YAML (set `decision_value: result` to keep the value).

```python
"""Airflow DAG `report_refresh`.

check_new_rows: replaced by asset `check_new_rows` (plus marker `check_new_rows_passed`)
refresh_report: replaced by asset `refresh_report`: skipped when check_new_rows is falsy

Decision record:
- skip/branch: preserved (marker not yielded -> refresh_report STEP_SKIPPED)
- xcom: preserved (check_new_rows stores the callable's return value)
"""
import dagster as dg

def has_new_rows() -> int:               # the ShortCircuitOperator's python_callable, unchanged
    return 3

@dg.multi_asset(outs={
    "check_new_rows": dg.AssetOut(),                       # the Airflow task: always succeeds, keeps its value
    "check_new_rows_passed": dg.AssetOut(is_required=False),  # marker: yielded only when the value is truthy
})
def check_new_rows():
    value = has_new_rows()
    yield dg.Output(value, output_name="check_new_rows")   # same value as Airflow's XCom
    if value:
        yield dg.Output(True, output_name="check_new_rows_passed")

@dg.asset(deps=["check_new_rows", "check_new_rows_passed"])
def refresh_report() -> None:            # skipped when the marker is not yielded
    pass

defs = dg.Definitions(assets=[check_new_rows, refresh_report])
```

Test:

```python
import dagster as dg
import ex_short_circuit as m
from helpers import step_states

def test_truthy_runs_downstream():
    r = dg.materialize([m.check_new_rows, m.refresh_report])
    assert r.success and step_states(r)["refresh_report"] == "success"
    assert r.asset_value("check_new_rows") == 3

def test_falsy_skips_downstream(monkeypatch):
    monkeypatch.setattr(m, "has_new_rows", lambda: 0)
    r = dg.materialize([m.check_new_rows, m.refresh_report])
    assert r.success
    s = step_states(r)
    assert s["check_new_rows"] == "success" and s["refresh_report"] == "skipped"
    assert r.asset_value("check_new_rows") == 0
```

## 3. Dynamic mapping

This is the hand-written shape. Try the registry's `dynamic_fanout_asset` first (control-flow.md, Dynamic mapping); write this only when the component cannot express the DAG, and say why in the decision record.

Airflow:

```python
@task
def get_fruits(): return requests.get(URL).json()

@task
def map_fruits(fruit): return f"{fruit['name']}!"

map_fruits.expand(fruit=get_fruits())
```

Dagster: `get_fruits` calls an API and can fail on its own, so it is its own asset; the fan-out is a graph asset over it. When `get_fruits` fails, the failure is reported on `fruits` and no mapped step runs (Airflow's `upstream_failed`).

```python
"""Airflow DAG `fruits`.

get_fruits: replaced by asset `fruits`
map_fruits: replaced by op `map_fruit` in asset `fruit_labels` (one mapped step per item)

Decision record:
- mapped tasks: preserved (DynamicOut + map + collect; mapping key `<index>_<name>`, Airflow showed index only)
- failure semantics: preserved (get_fruits fails -> fruit_labels not run)
- xcom: preserved (the list is the input of the fan-out; each label is collected)
"""
import dagster as dg

def fetch_fruits() -> list[dict]:        # was get_fruits: calls an API, can fail on its own
    return [{"name": "apple"}, {"name": "kiwi"}]

def describe(fruit: dict) -> str:        # was map_fruits, called once per item
    return f"{fruit['name']}!"

@dg.asset
def fruits() -> list[dict]:              # own asset: its failure is reported here
    return fetch_fruits()

@dg.op(out=dg.DynamicOut())
def each_fruit(items: list):
    for i, item in enumerate(items):
        yield dg.DynamicOutput(item, mapping_key=f"{i}_{item['name']}")

@dg.op
def map_fruit(fruit: dict) -> str:
    return describe(fruit)

@dg.op
def collect_labels(labels: list) -> list:
    return labels

@dg.graph_asset(ins={"fruits": dg.AssetIn()})
def fruit_labels(fruits):
    return collect_labels(each_fruit(fruits).map(map_fruit).collect())

defs = dg.Definitions(assets=[fruits, fruit_labels])
```

Test:

```python
import dagster as dg
import ex_fanout as m
from helpers import step_states

def test_one_step_per_item():
    r = dg.materialize([m.fruits, m.fruit_labels])
    assert r.success
    s = step_states(r)
    assert s["fruit_labels.map_fruit[0_apple]"] == "success"
    assert sorted(r.asset_value("fruit_labels")) == ["apple!", "kiwi!"]

def test_upstream_failure_is_reported_on_the_upstream(monkeypatch):
    def boom(): raise RuntimeError("API down")
    monkeypatch.setattr(m, "fetch_fruits", boom)
    r = dg.materialize([m.fruits, m.fruit_labels], raise_on_error=False)
    assert not r.success
    s = step_states(r)
    assert s["fruits"] == "failed"
    assert not any(k.startswith("fruit_labels") for k in s)   # Airflow: upstream_failed -> here: not run
```

## 4. Dataset trigger

Airflow (two DAGs):

```python
orders = Dataset("s3://warehouse/orders.csv")

with DAG("producer", schedule="@daily"):
    write_orders = BashOperator(task_id="write_orders", bash_command="...", outlets=[orders])

with DAG("consumer", schedule=[orders]):
    summarize = PythonOperator(task_id="summarize", python_callable=summarize_orders)
```

Dagster: the dataset is an asset key; the consumer depends on it with an eager automation condition. Equivalence row: *Airflow `schedule=[orders]` -> `deps=[orders]` + `AutomationCondition.eager()`; difference: Airflow queues one run per dataset event (merging events that arrive while a run is queued), eager requests a run when the upstream updated and the consumer is not already in progress.*

```python
import dagster as dg

ORDERS = dg.AssetKey(["s3", "warehouse", "orders.csv"])     # Dataset("s3://warehouse/orders.csv")

@dg.asset(key=ORDERS)
def orders_file() -> None:               # producer DAG's task with outlets=[orders]
    pass

@dg.asset(deps=[ORDERS], automation_condition=dg.AutomationCondition.eager())
def orders_summary() -> None:            # consumer DAG with schedule=[orders]
    pass

defs = dg.Definitions(assets=[orders_file, orders_summary])
```

Test (no daemon needed: evaluate the condition directly):

```python
import dagster as dg
import ex_dataset as m

def test_consumer_runs_after_producer_update():
    instance = dg.DagsterInstance.ephemeral()
    assets = [m.orders_file, m.orders_summary]
    first = dg.evaluate_automation_conditions(defs=assets, instance=instance)
    assert first.total_requested == 0
    dg.materialize([m.orders_file], instance=instance)
    after = dg.evaluate_automation_conditions(defs=assets, instance=instance, cursor=first.cursor)
    assert after.get_num_requested(m.orders_summary.key) == 1
```

An asset sensor (`@dg.asset_sensor`) is the alternative when the consumer must be a separate job; create it stopped and say so in the cutover notes.

## 5. Branch tasks as assets

Airflow: `choose_path` (`@task.branch`) returns `"path_a"` or `"path_b"`; `path_a` and `path_b` are tasks (often `EmptyOperator`s) whose state matters. Each gets its own op, so the one not chosen is `STEP_SKIPPED`.

```python
import dagster as dg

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

defs = dg.Definitions(assets=[branch_assets])
```

Test:

```python
import dagster as dg
import ex_branch_assets as m
from helpers import step_states

def test_not_taken_branch_is_step_skipped():
    r = dg.materialize([m.branch_assets])
    assert r.success
    s = step_states(r)
    assert s["branch_assets.choose_path"] == "success"
    assert s["branch_assets.path_a"] == "success"
    assert s["branch_assets.path_b"] == "skipped"
    keys = {e.asset_key.to_user_string() for e in r.get_asset_materialization_events() for e in [e.event_specific_data.materialization]}
    assert keys == {"path_a"}
```

## 6. Teardown that runs after a failure

Airflow: `setup >> work >> teardown` with `teardown.as_teardown(setups=setup)`. The teardown runs even when `work` fails.

```python
import dagster as dg

CALLS = []

def create_cluster(name: str) -> str: CALLS.append("setup"); return name
def run_job(cluster: str) -> int: CALLS.append("work"); return 1
def delete_cluster(name: str) -> None: CALLS.append("teardown")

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

defs = dg.Definitions(assets=[job_result])
```

Test:

```python
import dagster as dg
import ex_teardown as m
from helpers import step_states

def test_success_path_runs_teardown_step():
    m.CALLS.clear()
    r = dg.materialize([m.job_result])
    assert r.success and m.CALLS == ["setup", "work", "teardown"]
    assert step_states(r)["job_result.teardown"] == "success"

def test_teardown_still_runs_when_work_fails(monkeypatch):
    m.CALLS.clear()
    def boom(c): m.CALLS.append("work"); raise RuntimeError("job failed")
    monkeypatch.setattr(m, "run_job", boom)
    r = dg.materialize([m.job_result], raise_on_error=False)
    assert not r.success
    assert m.CALLS == ["setup", "work", "teardown"]          # teardown ran, from the hook
    assert "job_result.teardown" not in step_states(r)        # its step did not run: declare it
```

## 7. Nested setup and teardown, full Airflow semantics

Airflow: an inner setup/teardown scope inside an outer one; `outer_worker` runs after `inner_teardown`. When `inner_worker` fails, Airflow still runs `inner_teardown`, `outer_worker` and `outer_teardown`, and the run fails.

```python
import os
import dagster as dg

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

Test (on the real executor; `execute_in_process` ignores the executor config):

```python
import dagster as dg
import pytest

def run(fail=None, monkeypatch=None):
    if fail: monkeypatch.setenv("FAIL_TASK", fail)
    # execute_in_process and dg.materialize replace the job's executor and ignore this config:
    # test with execute_job on the real executor.
    with dg.instance_for_test() as inst:
        r = dg.execute_job(dg.reconstructable(_job_def), instance=inst, raise_on_error=False)
        states = {}
        for e in r.all_events:
            if e.is_step_success: states[e.step_key] = "success"
            elif e.is_step_failure: states[e.step_key] = "failed"
            elif e.is_step_skipped: states[e.step_key] = "skipped"
        return r.success, states

def _job_def():
    import ex_teardown_nested
    return ex_teardown_nested.nested_setup_teardown

def test_all_success(monkeypatch):
    ok, s = run(monkeypatch=monkeypatch)
    assert ok and set(s.values()) == {"success"} and len(s) == 5

def test_inner_failure_still_runs_teardowns_and_outer_work(monkeypatch):
    ok, s = run("inner_worker", monkeypatch)
    assert not ok
    assert s["inner_worker"] == "failed"
    assert s["inner_teardown"] == "success"
    assert s["outer_worker"] == "success"       # Airflow runs it: inner_teardown succeeded
    assert s["outer_teardown"] == "success"

def test_outer_failure_still_runs_outer_teardown(monkeypatch):
    ok, s = run("outer_worker", monkeypatch)
    assert not ok and s["outer_worker"] == "failed" and s["outer_teardown"] == "success"
```

## 8. A cleanup that always runs last

Airflow: `regions() >> clean.expand(...) >> report >> cleanup`, with `trigger_rule="all_done"` on `cleanup`. It runs after a success, after an empty `.expand` (everything between is skipped) and after a failure anywhere, once the other mapped tasks have ended.

```python
import os
import dagster as dg

CALLS = os.environ.get("CALLS_FILE", "calls.txt")

def record(name):
    with open(CALLS, "a", encoding="utf-8") as f:
        f.write(name + "\n")
    if os.environ.get("FAIL") == name:
        raise RuntimeError(f"{name} failed")

def list_regions(): record("regions"); return [] if os.environ.get("EMPTY") else ["a", "b"]
def clean_region(region): record(f"clean {region}"); return region
def print_report(): record("report")
def remove_files(run_key): record("cleanup")

@dg.op
def regions(): return list_regions()

@dg.op(out=dg.DynamicOut(is_required=False))
def each_region(items):
    for i, item in enumerate(items):
        yield dg.DynamicOutput(item, mapping_key=str(i))

@dg.op
def clean(region): return clean_region(region)

@dg.op
def report(cleaned): print_report()

@dg.op
def cleanup(context, finished: list):        # a list: runs even when `report` was skipped
    remove_files(context.run_id)

@dg.job
def shop():
    items = regions()                        # always runs, so the list below is never empty
    cleanup([items, report(each_region(items).map(clean).collect())])

class CleanupConfig(dg.Config):
    run_key: str

@dg.op(name="cleanup")
def cleanup_after_failure(config: CleanupConfig):
    remove_files(config.run_key)

@dg.job
def shop_cleanup():
    cleanup_after_failure()

@dg.run_status_sensor(run_status=dg.DagsterRunStatus.FAILURE, monitored_jobs=[shop], request_job=shop_cleanup)
def shop_cleanup_after_failure(context):
    run_id = context.dagster_run.run_id
    if any(e.step_key == "cleanup" for e in context.instance.all_logs(run_id, of_type=dg.DagsterEventType.STEP_START)):
        return dg.SkipReason("cleanup itself ran and failed: Airflow would not run it again")
    return dg.RunRequest(run_key=run_id, run_config={"ops": {"cleanup": {"config": {"run_key": run_id}}}})
```

With daily partitions, pass the partition instead of the run id: `context.dagster_run.tags["dagster/partition"]`. In a converted project leave the sensor stopped, as every trigger, and list it in the cutover steps: until it is on, a failed run is not cleaned up.

Decision record: `- trigger rules: preserved: all_done as a last op, and as job shop_cleanup started by a run-status sensor after a failure` and `- failure semantics: not preserved: the run stays failed after the cleanup; Airflow marks it a success when its only leaf succeeded`.

```python
import dagster as dg
import pytest
import ex_always_cleanup as m

def run(tmp_path, monkeypatch, fail=None, empty=False):
    monkeypatch.setenv("CALLS_FILE", str(tmp_path / "calls.txt")); monkeypatch.setattr(m, "CALLS", str(tmp_path / "calls.txt"))
    if fail: monkeypatch.setenv("FAIL", fail)
    if empty: monkeypatch.setenv("EMPTY", "1")
    with dg.instance_for_test() as instance:
        result = dg.execute_job(dg.reconstructable(m.shop), instance=instance)      # a real run, each step in its own process
        if not result.success:
            event = next(e for e in result.all_events if e.event_type == dg.DagsterEventType.PIPELINE_FAILURE)
            context = dg.build_run_status_sensor_context("s", event, instance, instance.get_run_by_id(result.run_id))
            asked = m.shop_cleanup_after_failure(context)
            if isinstance(asked, dg.RunRequest):
                assert m.shop_cleanup.execute_in_process(run_config=asked.run_config).success
    return result.success, (tmp_path / "calls.txt").read_text(encoding="utf-8").split("\n")[:-1]

def test_runs_last_after_success(tmp_path, monkeypatch):
    ok, calls = run(tmp_path, monkeypatch)
    assert ok and calls[-1] == "cleanup" and calls.count("cleanup") == 1

def test_runs_when_there_is_nothing_to_map(tmp_path, monkeypatch):
    assert run(tmp_path, monkeypatch, empty=True) == (True, ["regions", "cleanup"])

@pytest.mark.parametrize("step", ["regions", "clean a", "report", "cleanup"])
def test_runs_once_after_any_failure(tmp_path, monkeypatch, step):
    ok, calls = run(tmp_path, monkeypatch, fail=step)
    assert not ok and calls[-1] == "cleanup" and calls.count("cleanup") == 1
    if step == "clean a":
        assert "clean b" in calls            # the other mapped step finished first
```
