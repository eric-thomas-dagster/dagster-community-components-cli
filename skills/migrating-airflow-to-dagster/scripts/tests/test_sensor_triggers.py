"""Sensors as triggers: a cron-scheduled DAG whose root tasks are all sensors gets a Dagster sensor that checks them for each tick and starts the run once they are met
(flowx's file_arrival / table_update move, for the scheduled case). The DAGs here wait on local files, so nothing reaches a cloud service."""
import importlib
import json
import os
import subprocess
import sys
import datetime as dt
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
GENERAL = SCRIPTS.parent / "examples" / "general_dags" / "airflow_src"

DAGS = '''
from datetime import datetime
from airflow import DAG
from airflow.sensors.filesystem import FileSensor
from airflow.operators.bash import BashOperator
from airflow.operators.python import PythonOperator
from airflow.sensors.python import PythonSensor
from airflow.sensors.bash import BashSensor
from airflow.sensors.date_time import DateTimeSensor
from airflow.sensors.base import PokeReturnValue

with DAG("gated_ok", start_date=datetime(2024, 1, 1), schedule="0 0 * * *", catchup=False) as d1:
    FileSensor(task_id="wait", filepath="INBOX/{{ ds }}_ok.csv", poke_interval=30, timeout=259200) >> BashOperator(task_id="load", bash_command="echo loaded {{ ds }}")
with DAG("gated_late", start_date=datetime(2024, 1, 1), schedule="0 0 * * *", catchup=False) as d2:
    FileSensor(task_id="wait", filepath="INBOX/{{ ds }}_late.csv", poke_interval=30, timeout=5) >> BashOperator(task_id="load", bash_command="echo loaded {{ ds }}")
with DAG("gated_soft", start_date=datetime(2024, 1, 1), schedule="0 0 * * *", catchup=False) as d3:
    FileSensor(task_id="wait", filepath="INBOX/{{ ds }}_soft.csv", poke_interval=30, timeout=5, soft_fail=True) >> BashOperator(task_id="load", bash_command="echo loaded")
with DAG("not_gated", start_date=datetime(2024, 1, 1), schedule="0 0 * * *", catchup=False) as d4:
    a = BashOperator(task_id="prep", bash_command="echo prep")
    a >> FileSensor(task_id="wait", filepath="INBOX/x.csv") >> BashOperator(task_id="load", bash_command="echo loaded")
with DAG("manual_gated", start_date=datetime(2024, 1, 1), schedule=None) as d5:
    FileSensor(task_id="wait", filepath="INBOX/m.csv") >> BashOperator(task_id="load", bash_command="echo loaded")
with DAG("manual_once", start_date=datetime(2024, 1, 1), schedule=None) as d6:
    DateTimeSensor(task_id="wait", target_time="2030-01-01T00:00:00") >> BashOperator(task_id="load", bash_command="echo loaded")

def _ready(path):
    import os
    return PokeReturnValue(is_done=os.path.exists(path), xcom_value=path)

def _use(ti):
    return "used " + ti.xcom_pull(task_ids="wait_py")

with DAG("py_gated", start_date=datetime(2024, 1, 1), schedule="0 0 * * *", catchup=False) as d7:
    PythonSensor(task_id="wait_py", python_callable=_ready, op_kwargs={"path": "INBOX/py.flag"}, timeout=259200) >> PythonOperator(task_id="use", python_callable=_use)
with DAG("bash_gated", start_date=datetime(2024, 1, 1), schedule="0 0 * * *", catchup=False) as d8:
    BashSensor(task_id="wait_sh", bash_command="exit 3", retry_exit_code=1, timeout=259200) >> BashOperator(task_id="load", bash_command="echo loaded")
'''


def _convert(tmp, flag=None):
    src, inbox, pkg = tmp / "dags", tmp / "inbox", tmp / "proj" / "gpkg"
    for d in (src, inbox, pkg):
        d.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (src / "gated.py").write_text(DAGS.replace("INBOX", inbox.as_posix()), encoding="utf-8")
    ir = tmp / "ir.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(src), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    rep = tmp / "report.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(pkg / "defs"), "--report", str(rep)] + (["--sensor-triggers", flag] if flag else []),
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return inbox, pkg, json.loads(rep.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def conv(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("trig")
    inbox, pkg, rep = _convert(tmp)
    sys.path.insert(0, str(pkg.parent))
    try:
        yield inbox, pkg, rep
    finally:
        sys.path.remove(str(pkg.parent))
        for m in [m for m in sys.modules if m == "gpkg" or m.startswith("gpkg.")]:
            del sys.modules[m]


def _mod(name):
    return importlib.import_module(f"gpkg.defs.{name}")


def _run(dg, mod, sensor, inst, tags):
    assets = [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]
    res = dg.Definitions(assets=assets, jobs=[sensor.job]).get_job_def(sensor.job.name).execute_in_process(instance=inst, tags=tags, raise_on_error=False)
    return res, {e.step_key: e.event_type_value for e in res.all_events if e.event_type_value in ("STEP_SUCCESS", "STEP_FAILURE")}


def test_only_root_sensor_dags_on_a_cron_schedule_get_a_trigger(conv):
    _inbox, pkg, rep = conv
    gated = {p.stem for p in (pkg / "defs").glob("*.py") if "airflow_gated_schedule(" in p.read_text(encoding="utf-8")}
    assert gated == {"gated_ok", "gated_late", "gated_soft", "py_gated", "bash_gated"}      # not_gated: the sensor is not a root
    arrival = {p.stem for p in (pkg / "defs").glob("*.py") if "airflow_arrival_sensor(" in p.read_text(encoding="utf-8")}
    assert arrival == {"manual_gated"}                                 # manual_once: a date-time wait with no schedule is not an arrival
    cav = [c["reason"] for c in rep["dags"]["gated_ok"]["caveats"]]
    assert any(c.startswith("sensor trigger:") for c in cav)
    assert "af_sensor_gate(context, 'wait'" in (pkg / "defs" / "gated_ok.py").read_text(encoding="utf-8")
    assert "af_poke(" in (pkg / "defs" / "not_gated.py").read_text(encoding="utf-8") and "af_sensor_gate(" not in (pkg / "defs" / "not_gated.py").read_text(encoding="utf-8")


def test_trigger_waits_then_requests_the_tick_with_its_logical_date(conv):
    dg = pytest.importorskip("dagster")
    pytest.importorskip("croniter")
    inbox, _pkg, _rep = conv
    mod = _mod("gated_ok")
    sensor = mod.gated_ok_schedule
    with dg.instance_for_test() as inst:
        r = sensor.evaluate_tick(dg.build_sensor_context(instance=inst))
        assert not r.run_requests and "waiting for wait" in r.skip_message
        tick = json.loads(r.cursor)["pending"][0]
        logical = (dt.datetime.fromisoformat(tick) - dt.timedelta(days=1)).strftime("%Y-%m-%d")      # Airflow 2 data interval: the run for a tick covers the day before
        (inbox / f"{logical}_ok.csv").write_text("x", encoding="utf-8")
        r2 = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, cursor=r.cursor))
        assert [q.run_key for q in r2.run_requests] == [tick]
        tags = r2.run_requests[0].tags
        assert tags["airflow/logical_date"].startswith(logical) and tags["airflow/gates_met"] == "1"
        r3 = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, cursor=r2.cursor))
        assert not r3.run_requests                                   # the tick is done: no second run for it
        res, steps = _run(dg, mod, sensor, inst, tags)
        assert res.success and steps == {"gated_ok__wait": "STEP_SUCCESS", "gated_ok__load": "STEP_SUCCESS"}


def test_a_gate_past_its_timeout_starts_a_run_whose_sensor_step_fails(conv):
    dg = pytest.importorskip("dagster")
    pytest.importorskip("croniter")
    mod = _mod("gated_late")
    sensor = mod.gated_late_schedule
    with dg.instance_for_test() as inst:
        r = sensor.evaluate_tick(dg.build_sensor_context(instance=inst))
        assert len(r.run_requests) == 1 and r.run_requests[0].tags["airflow/gate_timed_out"] == "wait"
        res, steps = _run(dg, mod, sensor, inst, r.run_requests[0].tags)
        assert not res.success and steps == {"gated_late__wait": "STEP_FAILURE"}       # as Airflow: AirflowSensorTimeout, downstream upstream_failed


def test_soft_fail_timeout_requests_no_run(conv):
    dg = pytest.importorskip("dagster")
    pytest.importorskip("croniter")
    sensor = _mod("gated_soft").gated_soft_schedule
    with dg.instance_for_test() as inst:
        r = sensor.evaluate_tick(dg.build_sensor_context(instance=inst))
        assert not r.run_requests and json.loads(r.cursor)["pending"] == []


def test_a_manual_run_still_polls_in_the_run(conv):
    dg = pytest.importorskip("dagster")
    inbox, _pkg, _rep = conv
    mod = _mod("gated_ok")
    (inbox / "manual.csv").write_text("x", encoding="utf-8")
    with dg.instance_for_test() as inst:
        today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        (inbox / f"{today}_ok.csv").write_text("x", encoding="utf-8")
        res, steps = _run(dg, mod, mod.gated_ok_schedule, inst, {})       # no gate tags: af_sensor_gate falls back to af_poke, which finds the file at once
        assert res.success and steps["gated_ok__wait"] == "STEP_SUCCESS"


def test_off_keeps_the_schedule_and_the_in_run_poll(tmp_path):
    _inbox, pkg, _rep = _convert(tmp_path, "off")
    code = (pkg / "defs" / "gated_ok.py").read_text(encoding="utf-8")
    assert "airflow_gated_schedule(" not in code and "af_sensor_gate(" not in code and "af_poke(" in code


def test_registry_sensors_gate_through_their_check(tmp_path):
    """The corpus DAG landing_zone (S3, GCS, file, SQL and date-time sensors before one task): every sensor is a gate, the trigger reads the resources the checks use,
    and the registry SqlSensor plan gives its check alone (not its own poke loop)."""
    ir = tmp_path / "ir.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(GENERAL), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    env = {**os.environ, "AIRFLOW_MIGRATION_SERVICE_CALLS": "registry"}
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(tmp_path / "defs"), "--report", str(tmp_path / "r.json")], capture_output=True, text=True, env=env, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    code = (tmp_path / "defs" / "landing_zone.py").read_text(encoding="utf-8")
    compile(code, "landing_zone.py", "exec")
    line = next(ln for ln in code.splitlines() if "airflow_gated_schedule(" in ln)
    for g in ("wait_s3", "wait_gcs", "wait_file", "wait_upstream_table", "wait_until_7"):
        assert f"'{g}': (_af_gate_{g}," in line
    assert "['aws_dev', 'gcp_dev', 'warehouse__sql']" in line
    assert "sql_sensor_result(getattr(context.resources, 'warehouse__sql').get_first(render(ctx," in code
    assert code.count("af_sensor_gate(context, ") == 5
    assert code.count("af_poke(") == 1 and "ctx['data_interval_end'] + af_timedelta(seconds=900.0)" in code      # wait_buffer, a TimeDeltaSensor after the gates: still a poll in the run


def test_unscheduled_dag_runs_once_per_arrival_and_is_created_stopped(conv):
    dg = pytest.importorskip("dagster")
    inbox, _pkg, rep = conv
    mod = _mod("manual_gated")
    sensor = mod.manual_gated_arrival
    assert sensor.default_status == dg.DefaultSensorStatus.STOPPED
    assert any("sensor trigger (unscheduled DAG)" in c["reason"] for c in rep["dags"]["manual_gated"]["caveats"])
    with dg.instance_for_test() as inst:
        r = sensor.evaluate_tick(dg.build_sensor_context(instance=inst))
        assert not r.run_requests and "waiting for wait" in r.skip_message
        (inbox / "m.csv").write_text("x", encoding="utf-8")
        r2 = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, cursor=r.cursor))
        assert len(r2.run_requests) == 1 and r2.run_requests[0].tags["airflow/gates_met"] == "1"
        r3 = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, cursor=r2.cursor))
        assert not r3.run_requests                                     # the file stayed: no second run
        (inbox / "m.csv").unlink()
        r4 = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, cursor=r3.cursor))
        (inbox / "m.csv").write_text("y", encoding="utf-8")
        r5 = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, cursor=r4.cursor))
        assert len(r5.run_requests) == 1                                # it came back: a new arrival
        res, steps = _run(dg, mod, sensor, inst, r5.run_requests[0].tags)
        assert res.success and steps == {"manual_gated__wait": "STEP_SUCCESS", "manual_gated__load": "STEP_SUCCESS"}


def test_python_sensor_gates_and_its_xcom_value_reaches_the_next_task(conv):
    dg = pytest.importorskip("dagster")
    pytest.importorskip("croniter")
    inbox, _pkg, _rep = conv
    mod = _mod("py_gated")
    sensor = mod.py_gated_schedule
    with dg.instance_for_test() as inst:
        r = sensor.evaluate_tick(dg.build_sensor_context(instance=inst))
        assert not r.run_requests and "waiting for wait_py" in r.skip_message
        (inbox / "py.flag").write_text("x", encoding="utf-8")
        r2 = sensor.evaluate_tick(dg.build_sensor_context(instance=inst, cursor=r.cursor))
        assert len(r2.run_requests) == 1
        res, steps = _run(dg, mod, sensor, inst, r2.run_requests[0].tags)
        assert res.success and steps["py_gated__wait_py"] == steps["py_gated__use"] == "STEP_SUCCESS"      # `use` concatenates the pulled value: it would raise on None
        assert steps.get("py_gated__wait_py_returned_value_present") == "STEP_SUCCESS"                       # the sensor step returned PokeReturnValue.xcom_value


def test_bash_sensor_failure_in_the_trigger_fails_the_run_step(conv):
    dg = pytest.importorskip("dagster")
    pytest.importorskip("croniter")
    if not __import__("shutil").which("bash"):
        pytest.skip("no bash")
    mod = _mod("bash_gated")
    sensor = mod.bash_gated_schedule
    with dg.instance_for_test() as inst:
        r = sensor.evaluate_tick(dg.build_sensor_context(instance=inst))
        assert len(r.run_requests) == 1 and "wait_sh" in json.loads(r.run_requests[0].tags["airflow/gate_failed"])
        res, steps = _run(dg, mod, sensor, inst, r.run_requests[0].tags)
        assert not res.success and steps == {"bash_gated__wait_sh": "STEP_FAILURE"}
