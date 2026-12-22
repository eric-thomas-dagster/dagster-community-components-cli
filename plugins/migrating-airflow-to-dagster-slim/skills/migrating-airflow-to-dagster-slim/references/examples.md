# Worked examples

Four Airflow DAGs and their Dagster rewrites, each with the module header, the decision record and the test that proves the behaviour. Every example below was run on Dagster 1.13 (`pytest`, real `dg.materialize()` runs): copy the shapes, then check names with `dagster-expert` for your version.

## Contents

- [Test helper: step states](#test-helper-step-states)
- [1. Branch with a join (`@task.branch`, `none_failed_min_one_success`)](#1-branch-with-a-join)
- [2. Short circuit (`ShortCircuitOperator`)](#2-short-circuit)
- [3. Dynamic mapping (`.expand`) with an upstream that can fail](#3-dynamic-mapping)
- [4. Dataset trigger (`schedule=[Dataset(...)]`)](#4-dataset-trigger)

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
