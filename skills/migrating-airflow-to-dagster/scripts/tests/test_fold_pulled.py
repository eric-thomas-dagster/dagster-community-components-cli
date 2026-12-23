"""granularity=product never folds a task whose XCom a later task pulls by task id: folded away it would have no asset, and the puller's input on it would not load."""
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

DAG = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator

with DAG("foobar", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    foo = BashOperator(task_id="foo", bash_command="echo foo")
    bar = BashOperator(task_id="bar", bash_command="echo bar")
    baz = BashOperator(task_id="baz", bash_command="echo {{ ti.xcom_pull(task_ids='foo') }}")
    foo >> bar >> baz
'''


def test_a_pulled_task_keeps_its_asset(tmp_path):
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "foobar.py").write_text(DAG, encoding="utf-8")
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(tmp_path / "ir.json")], check=True, capture_output=True)
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(tmp_path / "src/pkg/defs"),
                    "--report", str(tmp_path / "report.json"), "--granularity", "product", "--no-smoke-import"], check=True, capture_output=True)
    code = (tmp_path / "src/pkg/defs/foobar.py").read_text(encoding="utf-8")
    assert "key=['foobar', 'foo']" in code
