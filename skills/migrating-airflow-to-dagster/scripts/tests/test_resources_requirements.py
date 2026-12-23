"""Every library defs/resources.py imports is in converted_requirements.txt: resources.py is shared by every DAG, so its libraries belong to the project."""
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

DAG = '''
from datetime import datetime
from airflow import DAG
from airflow.providers.amazon.aws.sensors.s3 import S3KeySensor
from airflow.providers.snowflake.operators.snowflake import SnowflakeOperator

with DAG("res_reqs", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    wait = S3KeySensor(task_id="wait", bucket_name="b", bucket_key="k", aws_conn_id="aws_default")
    load = SnowflakeOperator(task_id="load", sql="select 1", snowflake_conn_id="snowflake_default")
    wait >> load
'''


def test_resources_libraries_are_required(tmp_path):
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "res_reqs.py").write_text(DAG, encoding="utf-8")
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(tmp_path / "ir.json")], check=True, capture_output=True)
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(tmp_path / "src/pkg/defs"),
                    "--report", str(tmp_path / "report.json"), "--no-smoke-import"], check=True, capture_output=True)
    res = tmp_path / "src/pkg/defs/resources.py"
    assert res.exists()
    libs = {m.replace("_", "-") for m in re.findall(r"^from (dagster_\w+)", res.read_text(encoding="utf-8"), re.M)}
    assert libs
    reqs = {re.split(r"[<>=!~\[ ]", ln)[0].lower() for ln in (tmp_path / "src/pkg/converted_requirements.txt").read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")}
    assert libs <= reqs, libs - reqs
