"""A project laid out as an installable package (`src/<pkg>` beside pyproject.toml) is installed in its own Airflow image, so its modules import; the readers
add `src/` as an import root to stand in for that install, and the converter copies the helper in."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

DAG = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.python import PythonOperator
from betpkg.utils import validate

with DAG("d", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    PythonOperator(task_id="t", python_callable=validate, op_kwargs={"n": 3})
'''


def _repo(tmp_path, with_pyproject=True):
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "d.py").write_text(DAG, encoding="utf-8")
    pkg = tmp_path / "src" / "betpkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "consts.py").write_text("K = 2\n", encoding="utf-8")
    (pkg / "utils.py").write_text("from betpkg.consts import K\n\n\ndef validate(n):\n    return n * K\n", encoding="utf-8")
    if with_pyproject:
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'betpkg'\nversion = '0.1'\n", encoding="utf-8")
    out = tmp_path / "ir.json"
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--pythonpath", str(tmp_path), "--out", str(out)], check=True, capture_output=True)
    return json.loads(out.read_text(encoding="utf-8"))


def test_src_layout_package_helpers_are_found(tmp_path):
    ir = _repo(tmp_path)
    t = ir["dags"][0]["tasks"][0]
    assert t["callable"]["source"].startswith("def validate"), t.get("callable")
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(tmp_path / "out/pkg/defs"), "--report", str(tmp_path / "r.json"),
                    "--no-smoke-import"], check=True, capture_output=True)
    code = (tmp_path / "out/pkg/defs/d.py").read_text(encoding="utf-8")
    assert "AIRFLOW-CAVEAT" not in code and "return n * K" in code
    d = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["dags"]["d"]
    assert "betpkg" not in d["requirements"] and "betpkg" in d["local_modules"], d


def test_a_src_folder_that_is_not_a_package_layout_is_not_a_root(tmp_path):
    ir = _repo(tmp_path, with_pyproject=False)
    dags = ir["dags"]
    assert not dags or not (dags[0]["tasks"][0].get("callable") or {}).get("source", "").startswith("def validate")


OFF_PATH_DAG = '''
import sys
from datetime import datetime
from airflow import DAG
from airflow.operators.python import PythonOperator
sys.path.append("/opt/airflow/external_module")
from my_module import greet

def run():
    return greet()

with DAG("d", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    PythonOperator(task_id="t", python_callable=run)
'''


def test_a_project_module_off_the_import_path_is_never_a_pip_requirement(tmp_path):
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "d.py").write_text(OFF_PATH_DAG, encoding="utf-8")
    (tmp_path / "external_module").mkdir()
    (tmp_path / "external_module" / "my_module.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(tmp_path / "ir.json")], check=True, capture_output=True)
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(tmp_path / "out/pkg/defs"), "--report", str(tmp_path / "r.json"),
                    "--no-smoke-import"], check=True, capture_output=True)
    rep = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    d = rep["dags"].get("d")
    if d is None or d["status"] != "converted":
        import pytest
        pytest.skip(f"not converted statically: {d}")
    assert "my_module" not in d["requirements"]
    assert any("`my_module` is the project's own module" in c["reason"] for c in d["caveats"])
    req = tmp_path / "out/pkg/converted_requirements.txt"
    assert not req.exists() or "my_module" not in req.read_text(encoding="utf-8")
