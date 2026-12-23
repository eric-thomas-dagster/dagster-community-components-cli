"""A registry resource key is a Python identifier even when the Airflow connection id is not (`api.example.com`, `databricks-connection`):
Dagster refuses any other key, and one bad key in defs/registry_resources/defs.yaml fails every DAG of the project."""
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

DAG = '''
from datetime import datetime
from airflow import DAG
from airflow.providers.http.operators.http import HttpOperator

with DAG("http_dotted", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    HttpOperator(task_id="get", http_conn_id="api.example.com", endpoint="/v1/items", method="GET")
'''


def test_registry_keys_are_identifiers(tmp_path):
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "http_dotted.py").write_text(DAG, encoding="utf-8")
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(tmp_path / "ir.json")], check=True, capture_output=True)
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(tmp_path / "src/pkg/defs"),
                    "--report", str(tmp_path / "report.json"), "--service-calls", "registry", "--no-smoke-import"], check=True, capture_output=True)
    keys = re.findall(r'resource_key: "([^"]+)"', (tmp_path / "src/pkg/defs/registry_resources/defs.yaml").read_text(encoding="utf-8"))
    assert keys and all(k.isidentifier() for k in keys), keys
    used = set(re.findall(r"getattr\(context\.resources, '([^']+)'\)", (tmp_path / "src/pkg/defs/http_dotted.py").read_text(encoding="utf-8")))
    assert used and used <= set(keys), (used, keys)
