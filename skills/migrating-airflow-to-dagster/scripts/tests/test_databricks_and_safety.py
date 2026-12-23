"""Databricks coverage, registry resources in Python output, and the safe-validation tools (prod_guard.py, exec_guard --allow-network, safe_validate.py
placeholders, compare_outputs.py). The sample DAGs are examples/sample_dags/airflow_src; nothing here reaches a real Databricks workspace or database."""
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
SAMPLES = SCRIPTS.parent / "examples" / "sample_dags" / "airflow_src"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "parity"))
import prod_guard as PG  # noqa: E402
import provider_ops as P  # noqa: E402
import registry_map as RM  # noqa: E402
import safe_validate as SV  # noqa: E402


@pytest.fixture(scope="module")
def sample_ir(tmp_path_factory):
    out = tmp_path_factory.mktemp("ir") / "ir.json"
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(SAMPLES), "--out", str(out)], check=True, capture_output=True)
    return json.loads(out.read_text(encoding="utf-8"))


def _task(ir, dag_id, tid):
    d = next(d for d in ir["dags"] if d["dag_id"] == dag_id)
    return next(t for t in d["tasks"] if t["task_id"] == tid)


# ---- static reader ----------------------------------------------------------------------------------------------------------------------
def test_default_args_conn_id_reaches_the_provider_operators(sample_ir):
    for tid in ("ingest_raw_orders", "transform_silver", "publish_gold", "check_gold_rowcount"):
        assert _task(sample_ir, "databricks_lakehouse", tid)["args"]["databricks_conn_id"] == "databricks_dev"


def test_conn_defaults_only_for_the_operators_provider():
    da = {"databricks_conn_id": "dbx", "aws_conn_id": "aws_dev", "owner": "x"}
    import static_ir as S
    assert S.conn_defaults(da, {}, "airflow.providers.databricks.operators.databricks", {}) == {"databricks_conn_id": "dbx"}
    assert S.conn_defaults(da, {}, "airflow.providers.amazon.aws.sensors.s3", {}) == {"aws_conn_id": "aws_dev"}
    assert S.conn_defaults(da, {}, "airflow.operators.bash", {}) == {}
    assert S.conn_defaults(da, {}, "airflow.providers.databricks.operators.databricks", {"databricks_conn_id": "own"}) == {}


def test_a_mapped_task_passed_as_an_argument_is_read_statically(sample_ir):
    ids = {d["dag_id"] for d in sample_ir["dags"]}
    assert "regional_sales_producer" in ids
    combine = _task(sample_ir, "regional_sales_producer", "combine")
    assert combine["upstream"] == ["fetch_region"]
    assert _task(sample_ir, "regional_sales_producer", "fetch_region")["expand"]["args"]["region"]["value"] == ["us", "eu", "apac"]


# ---- Databricks bodies ------------------------------------------------------------------------------------------------------------------
def test_named_arguments_are_merged_into_the_body_as_airflow_does(sample_ir):
    submit = P.dbx_body(_task(sample_ir, "databricks_lakehouse", "ingest_raw_orders"))
    assert submit["run_name"] == "ingest_raw_orders"
    assert submit["tasks"][0]["spark_python_task"]["python_file"] == "dbfs:/jobs/ingest_orders.py"
    assert submit["tasks"][0]["new_cluster"]["num_workers"] == 2
    run_now = P.dbx_body(_task(sample_ir, "databricks_lakehouse", "transform_silver"))
    assert run_now == {"job_id": 4242, "notebook_params": {"run_date": "{{ ds }}"}}


def test_named_argument_wins_over_json():
    t = {"task_id": "t", "type": "DatabricksRunNowOperator", "args": {"json": {"job_id": 1, "notebook_params": {"a": "1"}}, "job_id": 2}}
    assert P.dbx_body(t)["job_id"] == 2


def test_notebook_operator_becomes_a_one_task_submit(sample_ir):
    body = P.dbx_body(_task(sample_ir, "databricks_lakehouse", "publish_gold"))
    nb = body["tasks"][0]
    assert nb["notebook_task"] == {"notebook_path": "/Repos/data/lakehouse/publish_gold", "source": "WORKSPACE", "base_parameters": {"run_date": "{{ ds }}"}}
    assert nb["existing_cluster_id"] == "0101-123456-abcd123"


def test_notebook_on_a_workflow_job_cluster_is_a_loud_stub():
    t = {"task_id": "n", "type": "DatabricksNotebookOperator", "args": {"notebook_path": "/x", "job_cluster_key": "shared"}}
    stubs, _ = P.handler_for(t).check(t)
    assert any("DatabricksWorkflowTaskGroup" in s for s in stubs)


def test_submit_without_any_task_is_a_stub_not_an_empty_post():
    t = {"task_id": "s", "type": "DatabricksSubmitRunOperator", "args": {}}
    assert any("no task to submit" in s for s in P.handler_for(t).check(t)[0])


def test_sql_operator_refuses_file_output():
    t = {"task_id": "q", "type": "DatabricksSqlOperator", "args": {"sql": "select 1", "output_path": "/tmp/x.csv"}}
    assert P.handler_for(t).check(t)[0]


def test_registry_plans_for_notebook_and_sql(sample_ir):
    ex = repr
    plan, why = RM.plan_or_reason(_task(sample_ir, "databricks_lakehouse", "publish_gold"), ex)
    assert why is None and plan.resource_type == "DatabricksJobsResourceComponent" and "submit_run_and_wait" in plan.body
    plan, why = RM.plan_or_reason(_task(sample_ir, "databricks_lakehouse", "check_gold_rowcount"), ex)
    assert why is None and plan.resource_type == "DatabricksSqlResourceComponent"
    assert plan.attrs["http_path"] == "{{ env.DATABRICKS_DEV_HTTP_PATH }}" and plan.attrs["access_token_env_var"] == "DATABRICKS_DEV_TOKEN"


# ---- Python output calls registry resources ---------------------------------------------------------------------------------------------
def _convert(ir_path, out, mode):
    env = {**os.environ, "AIRFLOW_MIGRATION_SERVICE_CALLS": mode}
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir_path), "--out-dir", str(out / "pkg" / "defs"), "--report", str(out / "report.json"), "--no-smoke-import"],
                   check=True, capture_output=True, env=env)
    return json.loads((out / "report.json").read_text(encoding="utf-8"))


def test_service_calls_registry_uses_registry_resources(sample_ir, tmp_path):
    ir = tmp_path / "ir.json"
    ir.write_text(json.dumps(sample_ir), encoding="utf-8")
    report = _convert(ir, tmp_path / "reg", "registry")
    assert report["dags"]["databricks_lakehouse"]["status"] == "converted"
    yaml = (tmp_path / "reg" / "pkg" / "defs" / "registry_resources" / "defs.yaml").read_text(encoding="utf-8")
    assert "DatabricksJobsResourceComponent" in yaml and "DatabricksSqlResourceComponent" in yaml and "SQLUrlResourceComponent" in yaml
    mod = (tmp_path / "reg" / "pkg" / "defs" / "databricks_lakehouse.py").read_text(encoding="utf-8")
    assert "'databricks_dev__jobs'" in mod and "'databricks_dev__sql'" in mod and "databricks_run(" not in mod
    assert report["connections"]["databricks_dev__jobs"]["environment"] == ["DATABRICKS_DEV_HOST", "DATABRICKS_DEV_TOKEN"]


def test_service_calls_shims_keeps_the_plain_python_and_one_resource_per_connection(sample_ir, tmp_path):
    ir = tmp_path / "ir.json"
    ir.write_text(json.dumps(sample_ir), encoding="utf-8")
    _convert(ir, tmp_path / "shim", "shims")
    mod = (tmp_path / "shim" / "pkg" / "defs" / "databricks_lakehouse.py").read_text(encoding="utf-8")
    assert "databricks_run(" in mod and "databricks_sql(" in mod
    res = (tmp_path / "shim" / "pkg" / "defs" / "resources.py").read_text(encoding="utf-8")
    assert "'databricks_dev': DatabricksClientResource" in res          # the jobs resource survives a SQL task on the same connection


# ---- production guard ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("host,klass", [("localhost", "inert"), ("127.0.0.1", "inert"), ("x.invalid", "inert"), ("adb-1.dev.acme.cloud", "nonprod"),
                                        ("warehouse-staging.acme.internal", "nonprod"), ("prod-db.acme.com", "production"), ("db-prod2.acme.com", "production"),
                                        ("db1.acme.internal", "unknown"), ("device-01.acme.com", "unknown"), ("preprod-db.acme.com", "nonprod")])
def test_host_classes(host, klass):
    assert PG.classify_host(host, PG.Policy()).klass == klass


@pytest.mark.parametrize("host,klass", [("db.pre-prod.acme.com", "nonprod"), ("db.non-prod.acme.com", "nonprod"), ("db-pre_prod.acme.com", "nonprod"), ("db.preprod.acme.com", "nonprod"),
                                        ("prod.staging.acme.com", "unknown"), ("prod-db.pre-prod.acme.com", "unknown"), ("db.prod-pre.acme.com", "production"), ("db.pre.prod.acme.com", "production"),
                                        ("db.pre-product.acme.com", "unknown"), ("db.prod.acme.com", "production")])
def test_multi_part_nonprod_markers_are_not_also_production(host, klass):
    assert PG.classify_host(host, PG.Policy()).klass == klass


@pytest.mark.parametrize("host,klass", [("example.prod-db.acme.com", "production"), ("none.snowflakecomputing.com", "unknown"), ("fake.acme.com", "unknown"), ("todo.prod.acme.com", "production"),
                                        ("example", "inert"), ("none", "inert"), ("db.prod.example", "inert"), ("db.test", "inert"), ("x.invalid", "inert"), ("example.com", "inert"), ("www.example.org", "inert")])
def test_a_placeholder_is_inert_only_as_the_whole_name(host, klass):
    assert PG.classify_host(host, PG.Policy()).klass == klass


def test_connection_and_environment_names_use_the_same_marker_rule():
    assert PG.classify_connection("warehouse_pre-prod", PG.Policy()).klass == "nonprod"
    assert [v.klass for v in PG.classify_env({"ENVIRONMENT": "pre-prod"}, PG.Policy())] == ["nonprod"]


def test_policy_overrides_names():
    pol = PG.Policy(nonprod_hosts=["db1.acme.internal"], production_hosts=["dev-but-really-prod.acme.com"])
    assert PG.classify_host("db1.acme.internal", pol).klass == "nonprod"
    assert PG.classify_host("dev-but-really-prod.acme.com", pol).klass == "production"


def test_unknown_and_production_are_refused_unless_that_target_is_confirmed():
    vs = PG.classify_env({"WH_URL": "postgresql://u:p@db1.acme.internal/a", "DBX_HOST": "https://acme-prod.cloud.databricks.com", "DBX_TOKEN": "secret"}, PG.Policy())
    assert {v.klass for v in vs} == {"unknown", "production"} and all(v.refused for v in vs)
    assert not any("secret" in v.target for v in vs)                     # a token is not a target and its value is never shown
    PG.apply_confirmations(vs, ["acme-prod.cloud.databricks.com"])
    assert [v.refused for v in vs if "acme-prod" in v.target] == [False]
    assert PG.decide(vs, "test") == 3


def test_a_production_deployment_name_is_refused():
    vs = PG.classify_env({"DAGSTER_CLOUD_DEPLOYMENT_NAME": "prod"}, PG.Policy())
    assert vs[0].klass == "production"


def test_exec_guard_refuses_allow_network_to_a_production_host(capsys):
    import exec_guard as EG
    args = SimpleNamespace(execute=True, allow_network=["warehouse.prod.acme.com"], sandbox_env=None, confirm_production=[])
    assert EG.production_hosts({"warehouse.prod.acme.com"}, set()) == ["warehouse.prod.acme.com"]
    assert EG.production_hosts({"warehouse.prod.acme.com"}, {"warehouse.prod.acme.com"}) == []
    assert EG.production_hosts({"minio", "db.staging.acme.com"}, set()) == []        # unknown and nonprod pass here (stand-ins); real runs use prod_guard's stricter rule
    saved = dict(EG._state)
    try:
        EG._state.pop("activated", None)
        assert EG.activate(args, "tool", "runs DAG code") == 4
        assert "production host" in capsys.readouterr().err
    finally:
        EG._state.clear()
        EG._state.update(saved)


# ---- safe_validate placeholders --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["DATABRICKS_DEV_HOST", "WAREHOUSE_DEV_URL", "SNOWFLAKE_ACCOUNT", "API_BASE_URL", "SMTP_HOST", "AIRFLOW_CONN_X", "DBX_HTTP_PATH", "SVC_PORT"])
def test_placeholders_are_inert(name):
    vs = PG.classify_env({name: SV.placeholder(name)}, PG.Policy())
    assert all(v.klass == "inert" for v in vs), (name, SV.placeholder(name), vs)


def test_project_env_names_reads_envvar_yaml_and_report(tmp_path):
    (tmp_path / "a.py").write_text("import dagster as dg\nx = dg.EnvVar('DBX_HOST')\ny = os.environ.get('SVC_URL')\n", encoding="utf-8")
    (tmp_path / "defs.yaml").write_text("attributes:\n  host: '{{ env.WH_HOST }}'\n  token_env_var: WH_TOKEN\n", encoding="utf-8")
    rep = tmp_path / "report.json"
    rep.write_text(json.dumps({"connections": {"c": {"environment": ["C_URL (a SQLAlchemy URL)"]}}}), encoding="utf-8")
    assert PG.project_env_names(tmp_path, rep) == {"DBX_HOST", "SVC_URL", "WH_HOST", "WH_TOKEN", "C_URL"}


# ---- compare_outputs --------------------------------------------------------------------------------------------------------------------
def _db(path, bump=0.0):
    c = sqlite3.connect(path)
    c.execute("create table t(id integer, ds text, amount real)")
    c.executemany("insert into t values (?,?,?)", [(i, "d1" if i < 5 else "d2", i * 1.5 + (bump if i == 2 else 0)) for i in range(8)])
    c.commit()
    c.close()


def test_compare_outputs_match_diff_and_read_only(tmp_path):
    pytest.importorskip("sqlalchemy")
    import compare_outputs as CO
    _db(tmp_path / "a.db")
    _db(tmp_path / "b.db")
    _db(tmp_path / "c.db", bump=1.0)
    env = tmp_path / ".env"
    env.write_text(f"A_URL=sqlite:///{(tmp_path / 'a.db').as_posix()}\nB_URL=sqlite:///{(tmp_path / 'b.db').as_posix()}\nC_URL=sqlite:///{(tmp_path / 'c.db').as_posix()}\n", encoding="utf-8")
    base = ["--env-file", str(env), "--left", "A_URL", "--table", "t", "--where", "ds = 'd1'", "--key", "id"]
    assert CO.main([*base, "--right", "B_URL"]) == 0
    out = tmp_path / "o.json"
    assert CO.main([*base, "--right", "C_URL", "--out", str(out)]) == 1
    diffs = json.loads(out.read_text(encoding="utf-8"))["results"][0]["diffs"]
    assert any(d.startswith("amount.sum") for d in diffs) and any("sample row 2" in d for d in diffs)
    assert CO.main(["--env-file", str(env), "--left", "A_URL", "--right", "B_URL", "--table", "t", "--where", "1=1; delete from t"]) == 2
    assert sqlite3.connect(tmp_path / "a.db").execute("select count(*) from t").fetchone()[0] == 8


def test_compare_outputs_refuses_a_production_database(tmp_path):
    pytest.importorskip("sqlalchemy")
    import compare_outputs as CO
    env = tmp_path / ".env"
    env.write_text("A_URL=postgresql://u:p@analytics.prod.acme.com/a\nB_URL=postgresql://u:p@analytics.dev.acme.com/a\n", encoding="utf-8")
    assert CO.main(["--env-file", str(env), "--left", "A_URL", "--right", "B_URL", "--table", "t"]) == 3
