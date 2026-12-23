"""--catchup partitions: a catchup=True DAG on an hourly / daily / weekly / monthly cron becomes time partitions from its start_date, aligned to the cron, and each
schedule tick runs the partition Airflow's run for that tick covers. Checked by evaluating the schedule at a tick and materializing that partition."""
import datetime as dt
import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parent.parent

DAGS = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.python import PythonOperator

def show(ds, data_interval_start, data_interval_end):
    return f"{ds}|{data_interval_start.isoformat()}|{data_interval_end.isoformat()}"

with DAG("cu_daily6", start_date=datetime(2024, 1, 1), schedule="0 6 * * *", catchup=True) as d1:
    PythonOperator(task_id="show", python_callable=show)
with DAG("cu_hourly", start_date=datetime(2024, 1, 1, 3), schedule="15 * * * *", catchup=True) as d2:
    PythonOperator(task_id="show", python_callable=show)
with DAG("cu_weekly", start_date=datetime(2024, 1, 1), schedule="0 0 * * 1", catchup=True) as d3:
    PythonOperator(task_id="show", python_callable=show)
with DAG("cu_branch", start_date=datetime(2024, 1, 1), schedule="0 0 * * *", catchup=True) as d5:
    from airflow.operators.python import BranchPythonOperator
    BranchPythonOperator(task_id="pick", python_callable=lambda: "a") >> [PythonOperator(task_id="a", python_callable=show), PythonOperator(task_id="b", python_callable=show)]
with DAG("cu_odd", start_date=datetime(2024, 1, 1), schedule="*/20 * * * *", catchup=True) as d4:
    PythonOperator(task_id="show", python_callable=show)
'''


@pytest.fixture(scope="module")
def conv(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("cu")
    (tmp / "dags").mkdir()
    (tmp / "dags" / "cu.py").write_text(DAGS, encoding="utf-8")
    pkg = tmp / "proj" / "cupkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp / "dags"), "--out", str(tmp / "ir.json")], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp / "ir.json"), "--catchup", "partitions", "--return-all", "--out-dir", str(pkg / "defs"),
                        "--report", str(tmp / "r.json")], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    sys.path.insert(0, str(pkg.parent))
    yield pkg, json.loads((tmp / "r.json").read_text(encoding="utf-8"))
    sys.path.remove(str(pkg.parent))
    for m in [m for m in sys.modules if m == "cupkg" or m.startswith("cupkg.")]:
        del sys.modules[m]


@pytest.mark.parametrize("name,tick,key,want", [
    ("cu_daily6", "2024-01-03T06:00:00+00:00", "2024-01-02", "2024-01-02|2024-01-02T06:00:00+00:00|2024-01-03T06:00:00+00:00"),
    ("cu_hourly", "2024-01-03T10:15:00+00:00", "2024-01-03-09:15", "2024-01-03|2024-01-03T09:15:00+00:00|2024-01-03T10:15:00+00:00"),
    ("cu_weekly", "2024-01-15T00:00:00+00:00", "2024-01-08", "2024-01-08|2024-01-08T00:00:00+00:00|2024-01-15T00:00:00+00:00"),
])
def test_each_tick_runs_the_partition_airflow_covers(conv, name, tick, key, want):
    dg = pytest.importorskip("dagster")
    mod = importlib.import_module(f"cupkg.defs.{name}")
    sched = getattr(mod, f"{name}_schedule")
    assets = [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]
    with dg.instance_for_test() as inst:
        defs = dg.Definitions(assets=assets, jobs=[sched.job], schedules=[sched])
        ctx = dg.build_schedule_context(instance=inst, scheduled_execution_time=dt.datetime.fromisoformat(tick), repository_def=defs.get_repository_def())
        req = sched.evaluate_tick(ctx).run_requests[0]
        assert req.partition_key == key
        res = dg.materialize(assets, partition_key=req.partition_key, instance=inst)
        assert res.output_for_node(assets[0].node_def.name) == want            # Airflow 2's ds and data interval for the run at that tick


def test_partitions_start_at_start_date_aligned_to_the_cron_and_report_a_backfill(conv):
    pkg, rep = conv
    d6 = (pkg / "defs" / "cu_daily6.py").read_text(encoding="utf-8")
    assert "dg.DailyPartitionsDefinition(start_date='2024-01-01', timezone='UTC', hour_offset=6, end_offset=0)" in d6
    assert "minute_offset=15" in (pkg / "defs" / "cu_hourly.py").read_text(encoding="utf-8")
    bf = rep["dags"]["cu_daily6"]["backfill"]
    assert bf["job"] == "cu_daily6" and "daily from 2024-01-01" in bf["partitions"] and "Launch backfill" in bf["how"]
    assert not any(c["reason"].startswith("catchup=True") for c in rep["dags"]["cu_daily6"].get("caveats", []))


def test_any_other_cron_windows_with_a_cron_partitions_definition(conv):
    """Every 20 minutes is no hourly/daily grain: TimeWindowPartitionsDefinition(cron_schedule=...) windows it (was: a caveat, history not replayed)."""
    dg = pytest.importorskip("dagster")
    pkg, rep = conv
    assert "dg.TimeWindowPartitionsDefinition(cron_schedule='*/20 * * * *', start='2024-01-01-00:00'" in (pkg / "defs" / "cu_odd.py").read_text(encoding="utf-8")
    assert rep["dags"]["cu_odd"]["backfill"]
    mod = importlib.import_module("cupkg.defs.cu_odd")
    sched = mod.cu_odd_schedule
    assets = [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]
    with dg.instance_for_test() as inst:
        defs = dg.Definitions(assets=assets, jobs=[sched.job], schedules=[sched])
        ctx = dg.build_schedule_context(instance=inst, scheduled_execution_time=dt.datetime.fromisoformat("2024-01-03T10:40:00+00:00"), repository_def=defs.get_repository_def())
        req = sched.evaluate_tick(ctx).run_requests[0]
        assert req.partition_key == "2024-01-03-10:20"
        res = dg.materialize(assets, partition_key=req.partition_key, instance=inst)
        assert res.output_for_node(assets[0].node_def.name) == "2024-01-03|2024-01-03T10:20:00+00:00|2024-01-03T10:40:00+00:00"


def test_a_shape_partitions_do_not_cover_falls_back_to_the_plain_schedule(conv):
    """--catchup partitions never makes a DAG worse than the default: a branching DAG is converted with the plain schedule and the caveat, not deferred."""
    _pkg, rep = conv
    d = rep["dags"]["cu_branch"]
    assert d["status"] == "converted" and not d.get("backfill") and not d.get("partitions")
    assert any("--catchup partitions was not applied" in c["reason"] for c in d.get("caveats", []))
