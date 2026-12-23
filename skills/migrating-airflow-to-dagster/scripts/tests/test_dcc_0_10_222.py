"""dagster-community-components 0.10.222: the Databricks SQL plan calls databricks_sql_resource.execute() (rows as the step's value, a workspace URL accepted) and the
run-now plan carries every run-now field. Run against the released resources with fake databricks clients: nothing reaches a workspace."""
import importlib
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parent.parent
sys.path.insert(0, str(SCRIPTS))
import registry_map as RM  # noqa: E402

DAGS = '''
from datetime import datetime
from airflow import DAG
from airflow.providers.databricks.operators.databricks_sql import DatabricksSqlOperator
from airflow.providers.databricks.operators.databricks import DatabricksRunNowOperator
from airflow.operators.python import PythonOperator


def use(ti):
    return ti.xcom_pull(task_ids="q")

with DAG("dbx222", start_date=datetime(2024, 1, 1), schedule=None) as d:
    q = DatabricksSqlOperator(task_id="q", databricks_conn_id="dbx_dev", http_path="/sql/1.0/warehouses/w1", sql=["CREATE TABLE IF NOT EXISTS t (x INT)", "SELECT 1, 2"])
    r = DatabricksRunNowOperator(task_id="r", databricks_conn_id="dbx_dev", job_id=7, python_named_params={"run_date": "2024-01-01"}, dbt_commands=["dbt run"])
    q >> r
    q >> PythonOperator(task_id="use", python_callable=use)
'''


def test_the_pin_is_the_release_the_plans_were_run_on():
    assert RM.VERIFIED_IN == "0.10.232" and RM.DCC_REQUIREMENT == "dagster-community-components>=0.10.232"


@pytest.fixture(scope="module")
def conv(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("dcc222")
    src, pkg = tmp / "dags", tmp / "proj" / "d222"
    for d in (src, pkg):
        d.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (src / "d.py").write_text(DAGS, encoding="utf-8")
    ir, rep = tmp / "ir.json", tmp / "report.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(src), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--service-calls", "registry", "--out-dir", str(pkg / "defs"), "--report", str(rep)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    sys.path.insert(0, str(pkg.parent))
    try:
        yield pkg, json.loads(rep.read_text(encoding="utf-8"))
    finally:
        sys.path.remove(str(pkg.parent))
        for m in [m for m in sys.modules if m == "d222" or m.startswith("d222.")]:
            del sys.modules[m]


def test_the_generated_calls(conv):
    pkg, rep = conv
    code = (pkg / "defs" / "dbx222.py").read_text(encoding="utf-8")
    assert "'dbx_dev__sql').execute(['CREATE TABLE IF NOT EXISTS t (x INT)', 'SELECT 1, 2'], return_last=True)" in code and "get_connection()" not in code
    assert "python_named_params={'run_date': '2024-01-01'}" in code and "dbt_commands=['dbt run']" in code
    assert "dagster-community-components>=0.10.232" in rep["dags"]["dbx222"]["requirements"]


class _Cursor:
    def __init__(self, log):
        self.log, self.description = log, None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, stmt):
        self.log.append(stmt)
        self.description = [("a",), ("b",)] if stmt.startswith("SELECT") else None

    def fetchall(self):
        return [(1, 2)]


def test_the_sql_step_returns_the_rows_on_the_released_resource(conv, monkeypatch):
    dg = pytest.importorskip("dagster")
    comp = pytest.importorskip("dagster_community_components.resources.databricks_sql_resource.component")
    seen, stmts = {}, []

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def cursor(self):
            return _Cursor(stmts)

    def connect(**kw):
        seen.update(kw)
        return _Conn()
    fake = types.ModuleType("databricks")
    fake.sql = types.SimpleNamespace(connect=connect)
    monkeypatch.setitem(sys.modules, "databricks", fake)
    monkeypatch.setitem(sys.modules, "databricks.sql", fake.sql)
    mod = importlib.import_module("d222.defs.dbx222")
    asset = next(v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition) and v.key.path[-1] == "q")
    res = comp.DatabricksSqlResource(server_hostname="https://dbc-x.cloud.databricks.com/", http_path="/sql/1.0/warehouses/w1", access_token="not-a-real-token")
    with dg.instance_for_test() as inst:
        out = dg.materialize([asset], instance=inst, resources={"dbx_dev__sql": res})
    assert out.success and out.asset_value(asset.key) == [(1, 2)]                                  # the last statement's rows, as Airflow's XCom
    assert stmts == ["CREATE TABLE IF NOT EXISTS t (x INT)", "SELECT 1, 2"] and seen["server_hostname"] == "dbc-x.cloud.databricks.com"


def test_every_run_now_field_is_an_argument_of_the_released_resource(conv):
    import ast
    import inspect
    jobs = pytest.importorskip("dagster_community_components.resources.databricks_jobs_resource.component")
    params = set(inspect.signature(jobs.DatabricksJobsResource.run_now_and_wait).parameters)
    assert set(RM.RUN_NOW_KEYS) <= params                                                       # the plan never writes an argument the resource lacks
    pkg, _rep = conv
    calls = [n for n in ast.walk(ast.parse((pkg / "defs" / "dbx222.py").read_text(encoding="utf-8"))) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "run_now_and_wait"]
    assert calls and {k.arg for k in calls[0].keywords} <= params
