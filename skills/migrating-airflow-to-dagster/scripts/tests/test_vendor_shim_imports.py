"""--copy-local-modules: a project helper that imports from Airflow only names the generated runtime provides (`Variable`, `BaseHook`, ...) is copied with
those imports taken from the runtime, so the converted code that imports it loads. A helper that uses Airflow in any other way stays out."""
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

DAG = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.python import PythonOperator
from helpers.cfg import get_setting

def run():
    return get_setting("x")

with DAG("uses_helper", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    PythonOperator(task_id="run", python_callable=run)
'''
CFG = '''
from airflow.models import Variable

def get_setting(name):
    return Variable.get(name, default_var="fallback")
'''
OPS = '''
from airflow.operators.bash import BashOperator

def make(task_id):
    return BashOperator(task_id=task_id, bash_command="true")
'''


def test_shim_only_helper_is_copied_with_runtime_imports(tmp_path):
    dags = tmp_path / "dags"
    (dags / "helpers").mkdir(parents=True)
    (dags / "uses_helper.py").write_text(DAG, encoding="utf-8")
    (dags / "helpers" / "__init__.py").write_text("", encoding="utf-8")
    (dags / "helpers" / "cfg.py").write_text(CFG, encoding="utf-8")
    (dags / "helpers" / "ops.py").write_text(OPS, encoding="utf-8")
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(dags), "--out", str(tmp_path / "ir.json")], check=True, capture_output=True)
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(tmp_path / "src/pkg/defs"),
                    "--report", str(tmp_path / "report.json"), "--copy-local-modules", "--no-smoke-import"], check=True, capture_output=True)
    vend = tmp_path / "src/pkg/project_modules/helpers"
    code = (tmp_path / "src/pkg/defs/uses_helper.py").read_text(encoding="utf-8")
    if "from helpers" not in code and "import helpers" not in code:
        raise AssertionError("helper inlined, not imported")  # the converter inlined the helper instead of importing it: nothing to copy
    cfg = (vend / "cfg.py").read_text(encoding="utf-8")
    assert "from pkg.runtime import Variable" in cfg and "airflow.models" not in cfg.replace("# was: from airflow.models", "")
    assert not (vend / "ops.py").exists()                         # uses an operator: still left out
    env = {**os.environ, "PYTHONPATH": str(tmp_path / "src")}
    r = subprocess.run([sys.executable, "-c", "import pkg.defs.uses_helper"], env=env, capture_output=True, text=True, cwd=tmp_path, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-2000:]
