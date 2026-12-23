"""A project's own operator class that adds nothing to a stock Airflow operator (`class MyPythonOperator(PythonOperator)` with only a pass-through
`__init__`) is read as that stock operator, so the task converts instead of becoming a stub. A class with behaviour of its own stays the project's class."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

DAG = '''
from datetime import datetime
from airflow import DAG
from include.ops import {cls}

def hello(x):
    return x

with DAG("d", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    {cls}(task_id="t", python_callable=hello, op_kwargs={{"x": "hi"}})
'''
OPS = '''
from airflow.operators.python import PythonOperator


class MyPythonOperator(PythonOperator):
    """Same as PythonOperator."""
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)


class Bare(MyPythonOperator):
    pass


class Loud(PythonOperator):
    def execute(self, context):
        print("extra")
        return super().execute(context)


class Renames(PythonOperator):
    def __init__(self, my_fn, **kwargs):
        super().__init__(python_callable=my_fn, **kwargs)
'''


def _task(tmp_path, cls):
    (tmp_path / "dags").mkdir(parents=True, exist_ok=True)
    (tmp_path / "include").mkdir(exist_ok=True)
    (tmp_path / "include" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "include" / "ops.py").write_text(OPS, encoding="utf-8")
    (tmp_path / "dags" / "d.py").write_text(DAG.format(cls=cls), encoding="utf-8")
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(tmp_path / "ir.json")], check=True, capture_output=True)
    ir = json.loads((tmp_path / "ir.json").read_text(encoding="utf-8"))
    return ir["dags"][0]["tasks"][0] if ir["dags"] else None


def test_passthrough_subclass_is_the_stock_operator(tmp_path):
    for cls in ("MyPythonOperator", "Bare"):
        t = _task(tmp_path, cls)
        assert t["type"] == "PythonOperator" and t["orig_type"] == cls and t["module"] == "airflow.operators.python", (cls, t)
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(tmp_path / "src/pkg/defs"), "--report", str(tmp_path / "r.json"), "--no-smoke-import"],
                   check=True, capture_output=True)
    code = (tmp_path / "src/pkg/defs/d.py").read_text(encoding="utf-8")
    assert "AIRFLOW-CAVEAT" not in code and "x='hi'" in code


def test_subclass_with_its_own_behaviour_is_not_rewritten(tmp_path):
    for cls in ("Loud", "Renames"):
        t = _task(tmp_path, cls)
        assert t is None or t["type"] == cls, (cls, t)
