"""`@task` functions defined at module level and called inside the DAG (the common TaskFlow layout) are read statically, for a `with DAG` block and a
`@dag` function alike, mixed with tasks defined in the DAG body."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).parent.parent

WITH_BLOCK = '''
from datetime import datetime
from airflow import DAG
from airflow.decorators import task

@task
def one():
    return 1

@task(retries=2)
def two(x):
    return x + 1

with DAG("w", start_date=datetime(2024, 1, 1), schedule=None):
    two(one())
'''

DAG_FN = '''
from datetime import datetime
from airflow.decorators import dag, task

@task
def fetch(source: str = "api") -> dict:
    return {"source": source}

@task
def save(d: dict) -> str:
    return d["source"]

@dag(dag_id="flow", start_date=datetime(2024, 1, 1), schedule="0 9 * * *")
def flow():
    @task
    def tag(d: dict) -> dict:     # defined in the body, between two module-level tasks
        return {**d, "tagged": True}
    save(tag(fetch()))

flow()
'''


def _ir(tmp_path, src):
    d = tmp_path / "dags"
    d.mkdir()
    (d / "d.py").write_text(src, encoding="utf-8")
    out = tmp_path / "ir.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(d), "--out", str(out)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return json.loads(out.read_text(encoding="utf-8"))


def test_a_with_block_calls_module_level_tasks(tmp_path):
    ir = _ir(tmp_path, WITH_BLOCK)
    assert not ir.get("needs_execution")
    (dag,) = ir["dags"]
    tasks = {t["task_id"]: t for t in dag["tasks"]}
    assert set(tasks) == {"one", "two"} and tasks["two"]["upstream"] == ["one"] and tasks["two"]["retries"] == 2


def test_a_dag_function_calls_module_level_tasks_and_its_own(tmp_path):
    ir = _ir(tmp_path, DAG_FN)
    assert not ir.get("needs_execution")
    (dag,) = ir["dags"]
    tasks = {t["task_id"]: t for t in dag["tasks"]}
    assert set(tasks) == {"fetch", "tag", "save"} and tasks["tag"]["upstream"] == ["fetch"] and tasks["save"]["upstream"] == ["tag"]
    assert "def fetch(" in tasks["fetch"]["callable"]["source"]
