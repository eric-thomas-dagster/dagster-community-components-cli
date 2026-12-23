"""Shapes a sample of 500 public DAG files from GitHub showed deferring or stubbing: `start_date=datetime.now() - timedelta(...)`, a time zone
bound to a name (`LOCAL_TZ = pendulum.timezone(...)`), and HTTP `response_filter` / `response_check` given as a lambda or a function of the
file. The filter and check run on the response in the generated step; the registry http_resource (which returns only the body) is not used
for them, so a sensor's check is no longer dropped."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).parent.parent

DAGS = '''
from datetime import datetime, timedelta
import pendulum
from airflow import DAG
from airflow.providers.http.operators.http import HttpOperator
from airflow.providers.http.sensors.http import HttpSensor
from airflow.operators.empty import EmptyOperator

LOCAL_TZ = pendulum.timezone("Europe/Istanbul")

def ready(response):
    return response.status_code == 200 and "ok" in response.text

with DAG("now_dag", start_date=datetime.now() - timedelta(days=1), schedule="@daily", catchup=False):
    EmptyOperator(task_id="a")

with DAG("tz_dag", start_date=pendulum.datetime(2026, 5, 1, tz=LOCAL_TZ), schedule="@daily", catchup=False):
    EmptyOperator(task_id="b")

with DAG("http_dag", start_date=datetime(2024, 1, 1), schedule=None, default_args={"start_date": datetime.now()}):
    s = HttpSensor(task_id="wait", http_conn_id="api", endpoint="health", response_check=ready)
    g = HttpOperator(task_id="get", http_conn_id="api", endpoint="items", method="GET", response_filter=lambda response: response.json())
    s >> g
'''


def _convert(tmp_path):
    d = tmp_path / "dags"
    d.mkdir()
    (d / "x.py").write_text(DAGS, encoding="utf-8")
    ir, rep = tmp_path / "ir.json", tmp_path / "report.json"
    pkg = tmp_path / "p" / "pkg"
    for args in ([str(SCRIPTS / "static_ir.py"), str(d), "--out", str(ir)],
                 [str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(pkg / "defs"), "--report", str(rep)]):
        r = subprocess.run([sys.executable, *args], capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, r.stderr
    return json.loads(ir.read_text(encoding="utf-8")), json.loads(rep.read_text(encoding="utf-8")), pkg


def test_now_timezone_and_http_callables_read_and_convert(tmp_path):
    ir, rep, pkg = _convert(tmp_path)
    assert not ir.get("needs_execution")
    dags = {d["dag_id"]: d for d in ir["dags"]}
    assert dags["now_dag"]["start_date"] is None and "datetime.now() - timedelta(days=1)" in " ".join(dags["now_dag"]["static"]["notes"])
    assert dags["tz_dag"]["start_date"].endswith("+03:00")
    t = {x["task_id"]: x for x in dags["http_dag"]["tasks"]}
    assert t["wait"]["callable_args"] == {"response_check": "ready"}
    assert t["get"]["callable_args"]["response_filter"].startswith("_lambda_")
    assert all(v["status"] == "converted" for v in rep["dags"].values())
    assert not [c for c in rep["dags"]["http_dag"].get("caveats", []) if c["kind"] == "stub"]
    src = (pkg / "defs" / "http_dag.py").read_text(encoding="utf-8")
    assert "response_check_name='ready'" in src and "response_filter_name='_lambda_get_response_filter'" in src
    assert ".poke('GET'" not in src                                  # not the registry poke, which would drop the check


def test_the_carried_filter_and_check_run_on_the_response(tmp_path):
    _, _, pkg = _convert(tmp_path)
    spec = importlib.util.spec_from_file_location("rt", pkg / "runtime.py")
    rt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rt)

    class Resp:
        status_code, text = 200, '{"items": [1, 2], "state": "ok"}'

        def json(self):
            return json.loads(self.text)

    rt._http_send = lambda *a, **k: Resp()
    src = "def f(response):\n    return response.json()\n"
    assert rt.http_run(None, "api", "GET", "items", response_filter_src=src, response_filter_name="f") == {"items": [1, 2], "state": "ok"}
    assert rt.http_run(None, "api", "GET", "items") == Resp.text
    chk = "def ready(response):\n    return response.status_code == 200 and 'nope' in response.text\n"
    assert rt.http_poke("api", "GET", "health", None, None, {}, [], response_check_src=chk, response_check_name="ready") is False
