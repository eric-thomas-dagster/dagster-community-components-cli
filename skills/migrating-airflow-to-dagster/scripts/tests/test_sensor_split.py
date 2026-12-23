"""--sensor-triggers split: a DAG whose sensor comes after other tasks becomes two jobs. The second starts from a Dagster sensor once a run of the first succeeded and the
sensor is met, with the first run's Airflow dates, so no worker waits. Local files only: nothing reaches a service."""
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
from airflow.sensors.filesystem import FileSensor


def write(name, ds):
    with open("OUT/" + name + "_" + ds, "w") as f:
        f.write(ds)


with DAG("split_me", start_date=datetime(2024, 1, 1), schedule="0 1 * * *", catchup=False) as d1:
    extract = PythonOperator(task_id="extract", python_callable=write, op_args=["extract", "{{ ds }}"])
    wait = FileSensor(task_id="wait", filepath="INBOX/{{ ds }}.ok", poke_interval=30, timeout=3600)
    load = PythonOperator(task_id="load", python_callable=write, op_args=["load", "{{ ds }}"])
    extract >> wait >> load

with DAG("split_late", start_date=datetime(2024, 1, 1), schedule="0 1 * * *", catchup=False) as d3:
    PythonOperator(task_id="extract", python_callable=write, op_args=["late_extract", "{{ ds }}"]) >> FileSensor(task_id="wait", filepath="INBOX/never.ok", poke_interval=30, timeout=1) \\
        >> PythonOperator(task_id="load", python_callable=write, op_args=["late_load", "{{ ds }}"])

with DAG("side_branch", start_date=datetime(2024, 1, 1), schedule="0 1 * * *", catchup=False) as d2:
    a = PythonOperator(task_id="a", python_callable=write, op_args=["a", "{{ ds }}"])
    w = FileSensor(task_id="w", filepath="INBOX/x.ok")
    b = PythonOperator(task_id="b", python_callable=write, op_args=["b", "{{ ds }}"])
    c = PythonOperator(task_id="c", python_callable=write, op_args=["c", "{{ ds }}"])
    a >> w >> b
    c                                        # runs alongside the sensor: no clean cut
'''


@pytest.fixture(scope="module")
def conv(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("split")
    src, out, inbox, pkg = tmp / "dags", tmp / "out", tmp / "inbox", tmp / "proj" / "spkg"
    for d in (src, out, inbox, pkg):
        d.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (src / "s.py").write_text(DAGS.replace("OUT", out.as_posix()).replace("INBOX", inbox.as_posix()), encoding="utf-8")
    ir, rep = tmp / "ir.json", tmp / "report.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(src), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--sensor-triggers", "split", "--out-dir", str(pkg / "defs"), "--report", str(rep)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    sys.path.insert(0, str(pkg.parent))
    try:
        yield out, inbox, pkg, json.loads(rep.read_text(encoding="utf-8"))
    finally:
        sys.path.remove(str(pkg.parent))
        for m in [m for m in sys.modules if m == "spkg" or m.startswith("spkg.")]:
            del sys.modules[m]


def test_only_a_clean_cut_is_split(conv):
    _out, _inbox, pkg, rep = conv
    assert "airflow_split_sensor(" in (pkg / "defs" / "split_me.py").read_text(encoding="utf-8")
    assert "airflow_split_sensor(" not in (pkg / "defs" / "side_branch.py").read_text(encoding="utf-8")
    assert any(c["reason"].startswith("sensor split: the DAG is two jobs") for c in rep["dags"]["split_me"]["caveats"])


def _assets(dg, mod):
    return [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]


def test_the_second_job_starts_when_the_first_run_succeeded_and_the_file_arrived(conv):
    dg = pytest.importorskip("dagster")
    out, inbox, _pkg, _rep = conv
    mod = importlib.import_module("spkg.defs.split_me")
    defs = dg.Definitions(assets=_assets(dg, mod), jobs=[mod.split_me_job, mod.split_me_after_job], sensors=[mod.split_me_continue])
    tags = {"airflow/logical_date": "2024-01-04T01:00:00+00:00", "airflow/data_interval_end": "2024-01-05T01:00:00+00:00"}
    with dg.instance_for_test() as inst:
        sensor = defs.get_sensor_def("split_me_continue")
        first = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, definitions=defs))       # the first evaluation sets the cursor: runs before it are not continued
        cursor = first.cursor
        r1 = defs.get_job_def("split_me").execute_in_process(instance=inst, tags=tags)
        assert r1.success and (out / "extract_2024-01-04").exists() and not (out / "load_2024-01-04").exists()
        ev = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, definitions=defs, cursor=cursor))
        assert not ev.run_requests and "waiting for wait" in (ev.skip_message or "")
        (inbox / "2024-01-04.ok").write_text("", encoding="utf-8")
        ev = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, definitions=defs, cursor=ev.cursor))
        assert len(ev.run_requests) == 1
        req = ev.run_requests[0]
        assert req.run_key == r1.run_id and req.tags["airflow/logical_date"] == tags["airflow/logical_date"] and req.tags["airflow/gates_met"] == "1"
        r2 = defs.get_job_def("split_me_after_sensors").execute_in_process(instance=inst, tags=req.tags)
        assert r2.success and (out / "load_2024-01-04").read_text(encoding="utf-8") == "2024-01-04"      # the second half has the first run's ds
        again = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, definitions=defs, cursor=ev.cursor))
        assert not again.run_requests                                                     # one continuation per first run


def test_a_sensor_unmet_past_its_timeout_fails_its_step_in_the_second_job(conv):
    import time
    dg = pytest.importorskip("dagster")
    out, _inbox, _pkg, _rep = conv
    mod = importlib.import_module("spkg.defs.split_late")
    defs = dg.Definitions(assets=_assets(dg, mod), jobs=[mod.split_late_job, mod.split_late_after_job], sensors=[mod.split_late_continue])
    with dg.instance_for_test() as inst:
        sensor = defs.get_sensor_def("split_late_continue")
        cursor = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, definitions=defs)).cursor
        assert defs.get_job_def("split_late").execute_in_process(instance=inst, tags={"airflow/logical_date": "2024-01-04T01:00:00+00:00"}).success
        time.sleep(2)                                                          # past the sensor's 1 s timeout, counted from the end of the first run
        ev = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, definitions=defs, cursor=cursor))
        assert len(ev.run_requests) == 1 and ev.run_requests[0].tags["airflow/gate_timed_out"] == "wait"
        r2 = defs.get_job_def("split_late_after_sensors").execute_in_process(instance=inst, tags=ev.run_requests[0].tags, raise_on_error=False)
        assert not r2.success and not (out / "late_load_2024-01-04").exists()
