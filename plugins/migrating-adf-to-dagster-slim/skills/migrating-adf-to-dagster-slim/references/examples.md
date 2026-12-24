# Worked examples

Five pipelines, rewritten by following this skill and tested with `dg check defs` and pytest (Dagster 1.13, `dagster-community-components` 0.10.280). The inputs are short synthetic exports; the shapes carry over to real factories. Verify every Dagster name with `dagster-expert` for your version.

## Contents

- [Project and test helpers](#project-and-test-helpers)
- [1. Scheduled copy and stored procedure](#1-scheduled-copy-and-stored-procedure)
- [2. Control flow with a failure path (a job of ops)](#2-control-flow-with-a-failure-path-a-job-of-ops)
- [3. Try-catch](#3-try-catch)
- [4. Tumbling window and a child pipeline](#4-tumbling-window-and-a-child-pipeline)
- [5. File copy on object_store_copy_asset](#5-file-copy-on-object_store_copy_asset)
- [Testing notes](#testing-notes)

## Project and test helpers

Layout (`dg` loads every folder under `defs/`):

```
src/<pkg>/definitions.py            load_from_defs_folder
src/<pkg>/defs/shared/adf_flow.py   the activity runner from control-flow.md
src/<pkg>/defs/load_sales/          __init__.py (header, job, schedule), python/stg_sales.py, components/fact_sales/defs.yaml
src/<pkg>/defs/orchestrator/        __init__.py
src/<pkg>/defs/try_catch/           __init__.py
src/<pkg>/defs/child/               __init__.py
src/<pkg>/defs/archive_inbound/     __init__.py, components/raw_sales_files/defs.yaml
tests/conftest.py, tests/test_<pipeline>.py
```

`tests/conftest.py`: SQLite stands in for SQL linked services; small helpers read the metadata a run recorded.

```python
import sqlite3

import pytest
import sqlalchemy as sa


@pytest.fixture
def sqlite_url(tmp_path):
    """A SQLite file standing in for a SQL linked service. T-SQL that SQLite cannot run is handled per test."""
    return f"sqlite:///{tmp_path / 'db.sqlite'}"


def attach_dbo(path: str):
    """Make `dbo.<table>` resolve on SQLite: attach the same file as schema `dbo` on every new connection."""
    def on_connect(dbapi_con, _):
        if isinstance(dbapi_con, sqlite3.Connection):
            dbapi_con.execute(f"ATTACH DATABASE '{path}' AS dbo")
    sa.event.listen(sa.engine.Engine, "connect", on_connect)
    return lambda: sa.event.remove(sa.engine.Engine, "connect", on_connect)


def step_failure_metadata(result) -> dict:
    """The metadata a dg.Failure carried (the activity statuses on a failed run)."""
    ev = result.get_step_failure_events()[0]
    return {k: v.value for k, v in ev.step_failure_data.user_failure_data.metadata.items()}


def output_metadata(result, step: str) -> dict:
    for ev in result.all_events:
        if ev.is_successful_output and ev.step_key == step:
            return {k: v.value for k, v in ev.event_specific_data.metadata.items()}
    return {}
```

## 1. Scheduled copy and stored procedure

ADF: `CopySales` (Copy, `AzureSqlSource` query to `AzureSqlSink` with `preCopyScript` and a `TabularTranslator` renaming `amount` to `amount_usd`, retry 2 every 60 s, timeout 2 h) then `MergeSales` (`SqlServerStoredProcedure` `[dbo].[usp_merge_sales]`, `batch_size` Int32 500) on `Succeeded`; trigger `Nightly`, daily at 02:30 Eastern Standard Time. Both activities meet the conditions for their own asset. A SQL-to-SQL Copy has no component, so `stg_sales` is a short hand-written asset; the stored procedure is a component.

Expected behaviour: CopySales Succeeded, MergeSales Succeeded, pipeline Succeeded; if CopySales fails, MergeSales Skipped and the pipeline Failed (the run fails and `fact_sales` does not run).

`defs/load_sales/python/stg_sales.py` (with an empty `python/__init__.py`):

```python
"""ADF pipeline LoadSales, activity CopySales (Copy, AzureSqlSource query to AzureSqlSink): see load_sales/__init__.py for the header."""
import dagster as dg
import pandas as pd
import sqlalchemy as sa

SOURCE_QUERY = "SELECT order_id, region, amount FROM dbo.orders WHERE status = 'closed'"   # sqlReaderQuery, verbatim
PRE_COPY_SCRIPT = "DELETE FROM stg_sales"                                                  # sink.preCopyScript, verbatim
COLUMN_MAPPING = {"order_id": "order_id", "region": "region", "amount": "amount_usd"}       # TabularTranslator: only mapped columns are copied


def _engine(env_var: str) -> sa.Engine:
    url = dg.EnvVar(env_var).get_value()
    if not url:
        raise dg.Failure(f"set {env_var} to a SQLAlchemy URL")
    return sa.create_engine(url)


@dg.asset(key="stg_sales", group_name="load_sales", kinds={"azure_sql"}, retry_policy=dg.RetryPolicy(max_retries=2, delay=60),
          description="Closed orders copied from SqlSource dbo.orders into SqlDw stg_sales (ADF activity CopySales).")
def stg_sales(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    with _engine("ADF_CONN_SQLSOURCE").connect() as src:
        df = pd.read_sql(sa.text(SOURCE_QUERY), src)
    df = df[list(COLUMN_MAPPING)].rename(columns=COLUMN_MAPPING)
    with _engine("ADF_CONN_SQLDW").begin() as dst:              # preCopyScript and the insert in one transaction
        dst.execute(sa.text(PRE_COPY_SCRIPT))
        df.to_sql("stg_sales", dst, if_exists="append", index=False, chunksize=10_000)
    context.log.info(f"rowsCopied: {len(df)}")
    return dg.MaterializeResult(metadata={"dagster/row_count": len(df), "rowsCopied": len(df)})
```

`defs/load_sales/components/fact_sales/defs.yaml`:

```yaml
# ADF pipeline LoadSales, activity MergeSales: see load_sales/__init__.py for the header.
type: dagster_community_components.SqlAssetComponent
attributes:
  asset_key: fact_sales
  connection_string_env_var: ADF_CONN_SQLDW
  sql: "EXEC [dbo].[usp_merge_sales] @batch_size = :batch_size"
  named_parameters: true
  parameters:
    batch_size: 500
  deps: [stg_sales]
  group_name: load_sales
  kinds: [azure_sql]
```

`defs/load_sales/__init__.py` (the header, the job and the schedule):

```python
"""Azure Data Factory pipeline `LoadSales` (folder Sales).

- `CopySales`: replaced by asset `stg_sales` (pandas + SQLAlchemy in python/stg_sales.py; source query and preCopyScript verbatim)
- `MergeSales`: replaced by asset `fact_sales` (component sql_asset; EXEC [dbo].[usp_merge_sales] verbatim, batch_size bound as an integer)
- `SqlSource`: replaced by env var `ADF_CONN_SQLSOURCE` (SQLAlchemy URL)
- `SqlDw`: replaced by env var `ADF_CONN_SQLDW` (SQLAlchemy URL)
- `Nightly`: replaced by schedule `load_sales_nightly` (30 2 * * * America/New_York, stopped)

Components: sql_asset (asset_key, connection_string_env_var, sql, named_parameters, parameters, deps). The copy is hand-written: a SQL-to-SQL
Copy has no component (the file-to-table destination of object_store_copy_asset does not cover SQL sources).

Decision record:
- dependencies: preserved (MergeSales Succeeded-depends on CopySales: fact_sales deps stg_sales)
- pipeline outcome: preserved (a failed copy fails the run and fact_sales is not run, as ADF skips MergeSales)
- copy behaviour: preserved (insert after the preCopyScript, in one transaction (ADF's own transaction boundary is not documented); only the mapped columns, amount renamed to amount_usd)
- retries: preserved (CopySales policy.retry 2 every 60 s: RetryPolicy(max_retries=2, delay=60))
- timeouts: not preserved: CopySales policy.timeout 0.02:00:00 is not enforced (no run monitoring assumed)
- schedule: preserved (Eastern Standard Time is America/New_York; ADF's trigger was Started, the schedule starts stopped for the parallel run)
- connections: preserved (by name; URLs from the environment)
"""
import dagster as dg

load_sales = dg.define_asset_job("LoadSales", selection=dg.AssetSelection.assets("stg_sales", "fact_sales"))
load_sales_nightly = dg.ScheduleDefinition(name="load_sales_nightly", job=load_sales, cron_schedule="30 2 * * *",
                                           execution_timezone="America/New_York", default_status=dg.DefaultScheduleStatus.STOPPED)
```

`tests/test_load_sales.py` (the source query names `dbo.orders`, so the test attaches the SQLite file as schema `dbo`):

```python
import sqlalchemy as sa

import dagster as dg
from adf_dry.definitions import defs

from .conftest import attach_dbo


def test_job_schedule_and_dependencies():
    d = defs()
    assert d.get_job_def("LoadSales")
    sched = d.get_schedule_def("load_sales_nightly")
    assert (sched.cron_schedule, sched.execution_timezone) == ("30 2 * * *", "America/New_York")
    assert sched.default_status == dg.DefaultScheduleStatus.STOPPED
    graph = d.resolve_asset_graph()
    assert dg.AssetKey("stg_sales") in graph.get(dg.AssetKey("fact_sales")).parent_keys


def test_copy_runs_precopy_script_and_maps_columns(tmp_path, monkeypatch):
    src, dw = tmp_path / "src.sqlite", tmp_path / "dw.sqlite"
    with sa.create_engine(f"sqlite:///{src}").begin() as c:
        c.execute(sa.text("create table orders (order_id int, region text, amount real, status text)"))
        c.execute(sa.text("insert into orders values (1, 'us', 10.5, 'closed'), (2, 'eu', 3, 'open'), (3, 'eu', 7, 'closed')"))
    with sa.create_engine(f"sqlite:///{dw}").begin() as c:
        c.execute(sa.text("create table stg_sales (order_id int, region text, amount_usd real)"))
        c.execute(sa.text("insert into stg_sales values (99, 'old', 0)"))
    monkeypatch.setenv("ADF_CONN_SQLSOURCE", f"sqlite:///{src}")
    monkeypatch.setenv("ADF_CONN_SQLDW", f"sqlite:///{dw}")
    detach = attach_dbo(str(src))                       # the source query reads dbo.orders
    try:
        d = defs()
        result = dg.materialize([d.get_assets_def(dg.AssetKey("stg_sales"))], raise_on_error=False)
    finally:
        detach()
    assert result.success
    with sa.create_engine(f"sqlite:///{dw}").connect() as c:
        rows = c.execute(sa.text("select order_id, region, amount_usd from stg_sales order by order_id")).all()
    assert rows == [(1, "us", 10.5), (3, "eu", 7.0)]      # preCopyScript removed row 99; only closed orders; amount -> amount_usd
```

## 2. Control flow with a failure path (a job of ops)

ADF `Orchestrator`: `CallApi` (WebActivity, retry 2) then `GetNames` (Lookup) then `EachItem` (sequential ForEach with AppendVariable and an If Condition); independent `NotA` (Filter), `ByRegion` (Switch), `RunChild` (ExecutePipeline `Child`, waits), `Poll` (Until, 5 s timeout), `Tidy` (Script) then `Mark` (stored procedure); `Alert` (Fail) on `CallApi` **Failed**. Trigger `DailyEast` (06:30 Eastern, parameter `region: eu`).

It persists no data product, so it is a job of ops, and the `Failed` edge keeps it in one op run through the activity runner.

Expected behaviour (default run): every activity Succeeded except `Alert` Skipped; variables `log = [a, b, c]`, `done = yes`, `picked = us-case` (sequential order; in ADF the parallel branches race); pipeline Succeeded. If `CallApi` fails (after 3 tries): `GetNames`, `EachItem` Skipped, `Alert` Failed, the independent branches still run; pipeline **Failed** (the leaf `Alert` failed; the leaf `EachItem` is skipped and judged by `CallApi`, which failed).

`defs/orchestrator/__init__.py`:

```python
"""Azure Data Factory pipeline `Orchestrator` (folder Nightly). It persists no data product of its own (variables, a web call, a log cleanup and
a stored procedure), so it is a job of ops: one op runs its activities through the activity runner, which keeps ADF's statuses and outcome.

- `CallApi`: replaced by op `orchestrator` in job `Orchestrator` (GET https://example.invalid/api?region=<region>, 2 retries every 1 s inside the runner)
- `GetNames`: folded into `orchestrator` (Lookup over ADF_CONN_SQLLS, firstRowOnly false: rows as `value`; reimplemented: region bound as a parameter instead of interpolated into the text)
- `EachItem`: folded into `orchestrator` (sequential ForEach over the items parameter)
- `EachItem/Log`: folded into `orchestrator` (appends item() to the log variable)
- `EachItem/IsB`: folded into `orchestrator` (if item() == 'b')
- `EachItem/IsB/PickB`: folded into `orchestrator` (picked = item(), when true)
- `EachItem/IsB/Short`: folded into `orchestrator` (Wait 0 s, when false)
- `NotA`: folded into `orchestrator` (Filter: items that are not 'a')
- `ByRegion`: folded into `orchestrator` (Switch on region)
- `ByRegion/UsOnly`: folded into `orchestrator` (picked = 'us-case' when region is 'us')
- `ByRegion/Other`: folded into `orchestrator` (picked = 'default-case' otherwise)
- `RunChild`: folded into `orchestrator` (ExecutePipeline Child with msg = region: calls run_child inline, waits)
- `Poll`: folded into `orchestrator` (Until done == 'yes', timeout 5 s)
- `Poll/MarkDone`: folded into `orchestrator` (done = 'yes')
- `Tidy`: folded into `orchestrator` (Script: delete from log where region = '<region>', region bound as a parameter; reimplemented: bound instead of concatenated)
- `Mark`: folded into `orchestrator` (EXEC dbo.mark_done with region bound)
- `Alert`: folded into `orchestrator` (Fail 'api failed', errorCode E1: runs when CallApi fails)
- `SqlLS`: replaced by env var `ADF_CONN_SQLLS` (SQLAlchemy URL)
- `DailyEast`: replaced by schedule `orchestrator_daily_east` (30 6 * * * America/New_York, run config region 'eu', stopped)

Decision record:
- dependencies: preserved (activity runner: AND across upstreams, Skipped propagates)
- failure paths: preserved (Alert runs only when CallApi failed)
- pipeline outcome: preserved (leaf rule: default run Succeeded; CallApi failing fails the run through Alert)
- parameters: preserved (region 'us', items [a, b, c] as OrchestratorConfig; batch has no default in ADF: empty string, a question for the owner)
- variables: preserved (log, done 'no', picked as a local dict; recorded as metadata)
- activity outputs: preserved (GetNames rows and NotA's ItemsCount / FilteredItemsCount / Value are recorded as metadata)
- loops: preserved (EachItem is sequential; Poll checks after the body and fails after its 5 s timeout)
- branches: preserved (IsB and ByRegion)
- execute pipeline: preserved (inline call of run_child with msg = region; waitOnCompletion true)
- retries: preserved (CallApi policy.retry 2, retryIntervalInSeconds 1, inside the runner)
- independent activities: not preserved: ADF runs CallApi, NotA, ByRegion, RunChild, Poll and Tidy in parallel; here they run one after another, so the final value of picked is ByRegion's, where ADF's is a race
- schedule: preserved (Eastern Standard Time is America/New_York; trigger parameter region 'eu' is the schedule's run config)
- connections: preserved (by name; URL from the environment)
"""
import time

import dagster as dg
import requests
import sqlalchemy as sa

from ..shared.adf_flow import run_activities
from ..child import run_child


class OrchestratorConfig(dg.Config):
    region: str = "us"
    items: list[str] = ["a", "b", "c"]
    batch: str = ""


def _engine():
    url = dg.EnvVar("ADF_CONN_SQLLS").get_value()
    if not url:
        raise dg.Failure("set ADF_CONN_SQLLS to a SQLAlchemy URL")
    return sa.create_engine(url)


def call_api(url: str) -> dict:
    resp = requests.get(url, timeout=60)                  # ADF's Web activity times out after 1 minute
    if resp.status_code >= 400:
        raise dg.Failure(f"CallApi: HTTP {resp.status_code}")
    return resp.json()


def with_retries(fn, retries: int, interval: int):
    def run(outputs):
        for attempt in range(retries + 1):
            try:
                return fn(outputs)
            except Exception:
                if attempt == retries:
                    raise
                time.sleep(interval)
    return run


def orchestrator_activities(cfg: OrchestratorConfig, v: dict) -> list:
    def get_names(_):
        with _engine().connect() as con:
            rows = [dict(r._mapping) for r in con.execute(sa.text("select name from t where region = :region"), {"region": cfg.region})]
        return {"count": len(rows), "value": rows}

    def each_item(_):
        for item in cfg.items:                             # isSequential: true
            v["log"].append(item)                          # Log
            if item == "b":                                # IsB
                v["picked"] = item                         # PickB
            else:
                time.sleep(0)                              # Short
        return {}

    def not_a(_):
        value = [i for i in cfg.items if not i == "a"]
        return {"ItemsCount": len(cfg.items), "FilteredItemsCount": len(value), "Value": value}

    def by_region(_):
        v["picked"] = "us-case" if cfg.region == "us" else "default-case"
        return {}

    def poll(_):
        deadline = time.monotonic() + 5
        while True:
            v["done"] = "yes"                              # MarkDone
            if v["done"] == "yes":
                return {}
            if time.monotonic() > deadline:
                raise dg.Failure("Poll: Until timed out after 0.00:00:05")

    def tidy(_):
        with _engine().begin() as con:
            res = con.execute(sa.text("delete from log where region = :region"), {"region": cfg.region})
        return {"resultSetCount": 0, "recordsAffected": res.rowcount}

    def mark(_):
        with _engine().begin() as con:
            con.execute(sa.text("EXEC dbo.mark_done @region = :region"), {"region": cfg.region})
        return {}

    def alert(_):
        raise dg.Failure(description="api failed", metadata={"errorCode": "E1"})

    return [
        ("CallApi", with_retries(lambda _: call_api(f"https://example.invalid/api?region={cfg.region}"), 2, 1), {}),
        ("GetNames", get_names, {"CallApi": ["Succeeded"]}),
        ("EachItem", each_item, {"GetNames": ["Succeeded"]}),
        ("NotA", not_a, {}),
        ("ByRegion", by_region, {}),
        ("RunChild", lambda _: run_child(cfg.region), {}),
        ("Poll", poll, {}),
        ("Tidy", tidy, {}),
        ("Mark", mark, {"Tidy": ["Succeeded"]}),
        ("Alert", alert, {"CallApi": ["Failed"]}),
    ]


@dg.op
def orchestrator(context: dg.OpExecutionContext, config: OrchestratorConfig) -> dict:
    v = {"log": [], "done": "no", "picked": None}
    status, outputs, errors, failed = run_activities(orchestrator_activities(config, v), log=context.log.info)
    meta = {"activities": dg.MetadataValue.json(status), "variables": dg.MetadataValue.json(v),
            "NotA": dg.MetadataValue.json(outputs.get("NotA", {}))}
    if failed:
        first = next(iter(errors.values()), None)
        raise dg.Failure(description=f"pipeline failed (leaf rule): {first}", metadata=meta)
    context.add_output_metadata(meta)
    return {"status": status, "variables": v}


@dg.job(name="Orchestrator")
def orchestrator_job():
    orchestrator()


orchestrator_daily_east = dg.ScheduleDefinition(
    name="orchestrator_daily_east", job=orchestrator_job, cron_schedule="30 6 * * *", execution_timezone="America/New_York",
    run_config={"ops": {"orchestrator": {"config": {"region": "eu"}}}}, default_status=dg.DefaultScheduleStatus.STOPPED)
```

`tests/test_orchestrator.py` (the stored-procedure call is rewritten to an insert on SQLite so the test can see it ran):

```python
import sqlalchemy as sa

from adf_dry.definitions import defs

from .conftest import output_metadata, step_failure_metadata


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def _seed(url):
    eng = sa.create_engine(url)
    with eng.begin() as c:
        c.execute(sa.text("create table t (name text, region text)"))
        c.execute(sa.text("insert into t values ('x', 'us'), ('y', 'eu')"))
        c.execute(sa.text("create table log (region text)"))
        c.execute(sa.text("insert into log values ('us'), ('eu')"))
        c.execute(sa.text("create table marks (region text)"))


def _recording_engine(url):
    """SQLite stand-in for the SQL linked service: the stored procedure call is recorded in `marks`."""
    eng = sa.create_engine(url)

    @sa.event.listens_for(eng, "before_cursor_execute", retval=True)
    def rewrite(conn, cursor, statement, params, context, executemany):
        if statement.startswith("EXEC dbo.mark_done"):
            return "insert into marks (region) values (?)", params
        return statement, params
    return eng


def _run(monkeypatch, sqlite_url, status):
    import adf_dry.defs.orchestrator as orch
    _seed(sqlite_url)
    calls = []
    monkeypatch.setenv("ADF_CONN_SQLLS", sqlite_url)
    monkeypatch.setattr(orch, "_engine", lambda: _recording_engine(sqlite_url))
    monkeypatch.setattr(orch.requests, "get", lambda url, timeout: calls.append(url) or FakeResponse(status, {"ok": True}))
    monkeypatch.setattr(orch.time, "sleep", lambda s: None)
    result = defs().get_job_def("Orchestrator").execute_in_process(raise_on_error=False)
    return result, calls


def test_schedule_matches_trigger():
    s = defs().get_schedule_def("orchestrator_daily_east")
    assert (s.cron_schedule, s.execution_timezone) == ("30 6 * * *", "America/New_York")
    import dagster as dg
    req = s.evaluate_tick(dg.build_schedule_context()).run_requests[0]
    assert req.run_config == {"ops": {"orchestrator": {"config": {"region": "eu"}}}}


def test_default_run_follows_the_expected_behaviour_table(monkeypatch, sqlite_url):
    result, calls = _run(monkeypatch, sqlite_url, 200)
    assert result.success
    meta = output_metadata(result, "orchestrator")
    assert meta["activities"] == {"CallApi": "Succeeded", "GetNames": "Succeeded", "EachItem": "Succeeded", "NotA": "Succeeded",
                                  "ByRegion": "Succeeded", "RunChild": "Succeeded", "Poll": "Succeeded", "Tidy": "Succeeded",
                                  "Mark": "Succeeded", "Alert": "Skipped"}
    assert meta["variables"] == {"log": ["a", "b", "c"], "done": "yes", "picked": "us-case"}
    assert meta["NotA"] == {"ItemsCount": 3, "FilteredItemsCount": 2, "Value": ["b", "c"]}
    assert calls == ["https://example.invalid/api?region=us"]
    with sa.create_engine(sqlite_url).connect() as c:
        assert c.execute(sa.text("select region from log")).scalars().all() == ["eu"]     # Tidy
        assert c.execute(sa.text("select region from marks")).scalars().all() == ["us"]   # Mark


def test_callapi_failure_skips_its_chain_runs_alert_and_fails_the_pipeline(monkeypatch, sqlite_url):
    result, calls = _run(monkeypatch, sqlite_url, 500)
    assert not result.success
    assert len(calls) == 3                                                  # 1 try + 2 retries
    status = step_failure_metadata(result)["activities"]
    assert status["CallApi"] == "Failed" and status["Alert"] == "Failed"
    assert status["GetNames"] == "Skipped" and status["EachItem"] == "Skipped"
    assert status["Mark"] == "Succeeded"                                    # independent branch still runs
```

## 3. Try-catch

ADF `TryCatch`: `A` (If Condition: when `mode` is `fail`, a Fail activity `Boom`) and `Catch` (SetVariable) on `A` **Failed**. ADF reports the pipeline Succeeded in both cases: the only leaf, `Catch`, either succeeded or was skipped behind a succeeded `A`.

`defs/try_catch/__init__.py`:

```python
"""Azure Data Factory pipeline `TryCatch` (a try-catch: the pipeline succeeds when A fails, because its only leaf, Catch, succeeds).

- `A`: replaced by op `try_catch` in job `TryCatch` (If Condition on mode == 'fail')
- `A/Boom`: folded into `try_catch` (Fail 'boom', errorCode X, when mode is 'fail')
- `Catch`: folded into `try_catch` (v = 'caught': runs when A fails)

Decision record:
- failure paths: preserved (Catch runs only when A failed)
- pipeline outcome: preserved (leaf rule: Succeeded in both cases; the error is recorded as metadata)
- parameters: preserved (mode, default 'ok')
- variables: preserved (v recorded as metadata)
- branches: preserved (ifFalseActivities is empty: A succeeds)
"""
import dagster as dg

from ..shared.adf_flow import run_activities


class TryCatchConfig(dg.Config):
    mode: str = "ok"


@dg.op
def try_catch(context: dg.OpExecutionContext, config: TryCatchConfig) -> dict:
    v = {"v": None}

    def a(_):
        if config.mode == "fail":                          # @equals(pipeline().parameters.mode, 'fail')
            raise dg.Failure(description="boom", metadata={"errorCode": "X"})   # Boom
        return {}

    def catch(_):
        v["v"] = "caught"
        return {}

    status, _, errors, failed = run_activities([("A", a, {}), ("Catch", catch, {"A": ["Failed"]})], log=context.log.info)
    meta = {"activities": dg.MetadataValue.json(status), "variables": dg.MetadataValue.json(v),
            "errors": dg.MetadataValue.json({k: str(e) for k, e in errors.items()})}
    if failed:
        raise dg.Failure(description="pipeline failed (leaf rule)", metadata=meta)
    context.add_output_metadata(meta)
    return {"status": status, "variables": v}


@dg.job(name="TryCatch")
def try_catch_job():
    try_catch()
```

`tests/test_try_catch.py`:

```python
from adf_dry.definitions import defs

from .conftest import output_metadata


def _run(mode):
    return defs().get_job_def("TryCatch").execute_in_process(run_config={"ops": {"try_catch": {"config": {"mode": mode}}}}, raise_on_error=False)


def test_ok_mode_catch_is_skipped_and_pipeline_succeeds():
    r = _run("ok")
    assert r.success
    assert output_metadata(r, "try_catch")["activities"] == {"A": "Succeeded", "Catch": "Skipped"}


def test_fail_mode_is_caught_and_pipeline_still_succeeds():
    r = _run("fail")
    assert r.success                                                        # the leaf Catch succeeded
    meta = output_metadata(r, "try_catch")
    assert meta["activities"] == {"A": "Failed", "Catch": "Succeeded"}
    assert meta["variables"] == {"v": "caught"}
```

## 4. Tumbling window and a child pipeline

ADF `Child` sets `out = concat('child:', msg)`. `Orchestrator` calls it with `msg = region` and waits, and trigger `HourlyWindow` (TumblingWindowTrigger, hourly from 2025-06-01T00:00Z, `maxConcurrency` 2) runs it with `msg = @trigger().outputs.windowStartTime`. The child's logic is one function (`run_child`) that the parent calls inline; the job runs it per hourly partition.

`defs/child/__init__.py`:

```python
"""Azure Data Factory pipeline `Child`.

- `SetOut`: replaced by op `set_out` in job `Child` (the variable `out` is the op's output)
- `HourlyWindow`: replaced by schedule `child_hourly` (hourly time-window partitions from 2025-06-01T00:00Z, stopped)

Decision record:
- parameters: preserved (msg, default 'hi': ChildConfig.msg; the tumbling window passes windowStartTime)
- variables: preserved (out = concat('child:', msg) is returned)
- tumbling window: preserved (hourly windows anchored at :00 from 2025-06-01T00:00Z, UTC); not preserved: ADF backfills every window since startTime, the schedule creates only new windows (launch a backfill for the history)
- concurrency: preserved (maxConcurrency 2: pool adf_child; run `dagster instance concurrency set adf_child 2`)
- pipeline outcome: preserved (one activity; its failure fails the run)
"""
import dagster as dg

hourly = dg.TimeWindowPartitionsDefinition(cron_schedule="0 * * * *", start="2025-06-01-00:00", fmt="%Y-%m-%d-%H:%M", timezone="UTC")


def run_child(msg: str = "hi") -> dict:
    """The Child pipeline's activities; called inline by pipelines that run it with parameters (ExecutePipeline)."""
    out = "child:" + msg                                   # SetOut: @concat('child:', pipeline().parameters.msg)
    return {"variables": {"out": out}}


class ChildConfig(dg.Config):
    msg: str = "hi"


@dg.op(pool="adf_child")
def set_out(context: dg.OpExecutionContext, config: ChildConfig) -> str:
    msg = config.msg
    if context.has_partition_key:                          # started by the tumbling window: msg = @trigger().outputs.windowStartTime
        msg = context.partition_time_window.start.strftime("%Y-%m-%dT%H:%M:%SZ")
    result = run_child(msg)
    context.log.info(f"out = {result['variables']['out']}")
    return result["variables"]["out"]


@dg.job(name="Child", partitions_def=hourly)
def child_job():
    set_out()


child_hourly = dg.build_schedule_from_partitioned_job(child_job, name="child_hourly", default_status=dg.DefaultScheduleStatus.STOPPED)
```

`tests/test_child.py`:

```python
import dagster as dg
from adf_dry.definitions import defs


def test_tumbling_window_passes_window_start():
    job = defs().get_job_def("Child")
    r = job.execute_in_process(partition_key="2025-06-01-03:00")
    assert r.success
    assert r.output_for_node("set_out") == "child:2025-06-01T03:00:00Z"


def test_schedule_is_hourly_and_stopped():
    s = defs().get_schedule_def("child_hourly")
    assert s.cron_schedule == "0 * * * *" and s.default_status == dg.DefaultScheduleStatus.STOPPED
```

## 5. File copy on object_store_copy_asset

ADF `ArchiveInbound`: one Copy activity, `BinarySource` from blob (`inbound/sales`, `wildcardFileName: *.csv`, not recursive, `deleteFilesAfterCompletion: true`) to `BinarySink` on ADLS Gen2 (`raw/sales`, `PreserveHierarchy`). Account-key linked services `BlobLS` and `LakeLS`.

`defs/archive_inbound/components/raw_sales_files/defs.yaml`:

```yaml
# ADF pipeline ArchiveInbound, activity CopyCsvToLake: see archive_inbound/__init__.py for the header.
# The URL env vars let a test point the copy at local folders; unset, the dataset locations apply.
type: dagster_community_components.ObjectStoreCopyAssetComponent
attributes:
  asset_name: raw_sales_files
  source_url: "{{ env.ADF_URL_INBOUNDBIN or 'az://inbound/sales' }}"
  dest_url: "{{ env.ADF_URL_RAWBIN or 'abfs://raw/sales' }}"
  wildcard: "*.csv"
  recursive: false
  after_transfer: delete
  source_storage_options_env_vars:
    account_name: ADF_BLOBLS_ACCOUNT_NAME
    account_key: ADF_BLOBLS_ACCOUNT_KEY
  dest_storage_options_env_vars:
    account_name: ADF_LAKELS_ACCOUNT_NAME
    account_key: ADF_LAKELS_ACCOUNT_KEY
  group_name: archive_inbound
  kinds: [azure_blob, adls]
```

`defs/archive_inbound/__init__.py`:

```python
"""Azure Data Factory pipeline `ArchiveInbound`.

- `CopyCsvToLake`: replaced by asset `raw_sales_files` (component object_store_copy_asset; Binary copy of inbound/sales/*.csv to raw/sales, sources deleted after the copy)
- `InboundBin`: folded into `raw_sales_files` (blob container inbound, folder sales: source_url az://inbound/sales)
- `RawBin`: folded into `raw_sales_files` (ADLS Gen2 file system raw, folder sales: dest_url abfs://raw/sales)
- `BlobLS`: replaced by env var `ADF_BLOBLS_ACCOUNT_NAME` (and `ADF_BLOBLS_ACCOUNT_KEY`)
- `LakeLS`: replaced by env var `ADF_LAKELS_ACCOUNT_NAME` (and `ADF_LAKELS_ACCOUNT_KEY`)

Components: object_store_copy_asset (asset_name, source_url, dest_url, wildcard, recursive, after_transfer delete, source_storage_options_env_vars,
dest_storage_options_env_vars).

Decision record:
- copy behaviour: preserved (Binary bytes unchanged; wildcardFileName *.csv; not recursive; PreserveHierarchy keeps relative names; deleteFilesAfterCompletion: after_transfer delete, once every file was copied)
- connections: preserved (account key auth by env var names; managed identity would need DefaultAzureCredential instead)
"""
import dagster as dg

archive_inbound = dg.define_asset_job("ArchiveInbound", selection=dg.AssetSelection.assets("raw_sales_files"))
```

`tests/test_archive_inbound.py` (local folders stand in for the containers):

```python
import dagster as dg
from adf_dry.definitions import defs


def test_copies_matching_files_and_deletes_the_sources(tmp_path, monkeypatch):
    inbound, raw = tmp_path / "inbound", tmp_path / "raw"
    inbound.mkdir()
    raw.mkdir()
    (inbound / "a.csv").write_text("x\n1\n", encoding="utf-8")
    (inbound / "b.csv").write_text("x\n2\n", encoding="utf-8")
    (inbound / "notes.txt").write_text("keep", encoding="utf-8")
    monkeypatch.setenv("ADF_URL_INBOUNDBIN", str(inbound))
    monkeypatch.setenv("ADF_URL_RAWBIN", str(raw))
    for name in ("ADF_BLOBLS_ACCOUNT_NAME", "ADF_BLOBLS_ACCOUNT_KEY", "ADF_LAKELS_ACCOUNT_NAME", "ADF_LAKELS_ACCOUNT_KEY"):
        monkeypatch.setenv(name, "test")                      # local stand-ins ignore them
    d = defs()
    result = dg.materialize([d.get_assets_def(dg.AssetKey("raw_sales_files"))])
    assert result.success
    assert sorted(p.name for p in raw.iterdir()) == ["a.csv", "b.csv"]
    assert (raw / "b.csv").read_text(encoding="utf-8") == "x\n2\n"
    assert sorted(p.name for p in inbound.iterdir()) == ["notes.txt"]   # deleteFilesAfterCompletion, only the copied files
```

## Testing notes

- Run tests with a throwaway `DAGSTER_HOME` (`DAGSTER_HOME=tmp/<pipeline>/dagster_home`) and `PYTHONPATH=src` (or the project installed in the environment).
- A schedule's run config: `sched.evaluate_tick(dg.build_schedule_context()).run_requests[0].run_config`.
- An asset (component or hand-written) is materialized with `dg.materialize([defs().get_assets_def(dg.AssetKey("..."))])`; set its `*_env_var` variables with `monkeypatch.setenv` to SQLite URLs first.
- The metadata a `dg.Failure` carried is on the step failure event (`step_failure_data.user_failure_data.metadata`), which is how a test asserts the activity statuses of a failed run.
- Patch `time.sleep` and HTTP calls in the module under test (`monkeypatch.setattr(module.requests, "get", ...)`), never globally in the project.
- T-SQL that SQLite cannot run (`EXEC`, `MERGE`, bracket quoting in DDL): intercept it in the test (as `_recording_engine` does), or run that test against a dev SQL Server the user supplies; say which in the migration log.
