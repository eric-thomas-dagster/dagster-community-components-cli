"""--output components with a task that has no component form: that task alone becomes a plain Python step (its asset lifted from the Python output, re-keyed),
and the rest of the DAG stays registry components. Python tasks that write local files: nothing reaches a service."""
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
from airflow.operators.trigger_dagrun import TriggerDagRunOperator


def write(name, text):
    with open("OUT/" + name, "w") as f:
        f.write(text)

with DAG("reports", start_date=datetime(2024, 1, 1), schedule="0 5 * * *", catchup=False) as d1:
    PythonOperator(task_id="build", python_callable=write, op_args=["reports.txt", "built"])

with DAG("nightly", start_date=datetime(2024, 1, 1), schedule="0 2 * * *", catchup=False) as d2:
    first = PythonOperator(task_id="first", python_callable=write, op_args=["first.txt", "first"])
    kick = TriggerDagRunOperator(task_id="kick", trigger_dag_id="reports", wait_for_completion=True, poke_interval=1)
    last = PythonOperator(task_id="last", python_callable=write, op_args=["last.txt", "last"])
    first >> kick >> last

with DAG("only_trigger", start_date=datetime(2024, 1, 1), schedule=None) as d3:
    TriggerDagRunOperator(task_id="kick", trigger_dag_id="reports")
'''


@pytest.fixture(scope="module")
def conv(tmp_path_factory):
    pytest.importorskip("dagster_community_components")
    tmp = tmp_path_factory.mktemp("partial")
    src, out, pkg = tmp / "dags", tmp / "out", tmp / "proj" / "ppkg"
    for d in (src, out, pkg):
        d.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg.parent / "pyproject.toml").write_text('[project]\nname = "ppkg"\nversion = "0"\n\n[tool.dg]\ndirectory_type = "project"\n\n[tool.dg.project]\nroot_module = "ppkg"\n', encoding="utf-8")
    (src / "p.py").write_text(DAGS.replace("OUT", out.as_posix()), encoding="utf-8")
    ir, rep = tmp / "ir.json", tmp / "report.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(src), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--output", "components", "--out-dir", str(pkg / "defs"), "--report", str(rep)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    sys.path.insert(0, str(pkg.parent))
    try:
        yield out, pkg, json.loads(rep.read_text(encoding="utf-8"))
    finally:
        sys.path.remove(str(pkg.parent))
        for m in [m for m in sys.modules if m == "ppkg" or m.startswith("ppkg.")]:
            del sys.modules[m]


def test_only_the_blocking_task_is_python(conv):
    _out, pkg, rep = conv
    d = rep["dags"]["nightly"]
    assert d["output"] == "components", d.get("output_reason")
    steps = (pkg / "defs" / "nightly" / "nightly_steps.py").read_text(encoding="utf-8")
    assert "def py_nightly__kick(" in steps and "dg.AssetKey('nightly__kick')" in steps and "deps=[dg.AssetKey('nightly__first')]" in steps
    yaml_ = (pkg / "defs" / "nightly" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert yaml_.count("PythonCallableAssetComponent") == 2 and 'nightly__kick"\n' not in yaml_.split("CronScheduleComponent")[0]
    assert any("`kick` is a plain Python step" in c["reason"] and "TriggerDagRunOperator" in c["reason"] for c in d["caveats"])


def test_a_dag_whose_only_task_blocks_stays_python(conv):
    _out, _pkg, rep = conv
    assert rep["dags"]["only_trigger"]["output"] == "python"


def test_the_hybrid_dag_runs_and_triggers_a_components_dag(conv):
    dg = pytest.importorskip("dagster")
    out, pkg, _rep = conv
    from dagster.components import load_defs
    defs = load_defs(importlib.import_module("ppkg.defs"))
    job = (getattr(defs, "resolve_job_def", None) or defs.get_job_def)("nightly")
    res = job.execute_in_process(instance=dg.DagsterInstance.ephemeral(), tags={"dagster/scheduled_execution_time": "2024-01-05T02:00:00+00:00"})
    assert res.success
    assert (out / "first.txt").exists() and (out / "last.txt").exists()
    assert (out / "reports.txt").read_text(encoding="utf-8").strip() == "built"             # the triggered DAG is components: found through the defs folder, and it ran
