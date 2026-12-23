"""local_eval.py without Docker (read + convert): it writes a share summary that holds counts only, never a DAG id, task id or path."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

DAG = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator

with DAG("secret_pipeline_name", start_date=datetime(2024, 1, 1), schedule="@daily") as dag:
    BashOperator(task_id="confidential_task", bash_command="echo hi") >> BashOperator(task_id="other_private_step", bash_command="echo bye")
'''


def test_share_summary_is_counts_only(tmp_path):
    (tmp_path / "proj" / "dags").mkdir(parents=True)
    (tmp_path / "proj" / "dags" / "private_file.py").write_text(DAG, encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "local_eval.py"), str(tmp_path / "proj" / "dags"), "--out", str(tmp_path / "out")], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-2000:]
    s = json.loads((tmp_path / "out" / "share" / "summary.json").read_text(encoding="utf-8"))
    assert s["static_only"]["converted"] == 1 and s["static_only"]["runnable_tasks_in_converted"] == 2
    for f in ("summary.json", "summary.md"):
        text = (tmp_path / "out" / "share" / f).read_text(encoding="utf-8")
        for secret in ("secret_pipeline_name", "confidential_task", "other_private_step", "private_file", str(tmp_path)):
            assert secret not in text, (f, secret)
