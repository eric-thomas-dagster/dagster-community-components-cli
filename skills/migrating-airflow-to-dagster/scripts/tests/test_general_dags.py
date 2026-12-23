"""Non-Databricks DAGs (examples/general_dags/airflow_src): the families flowx converts to Lakeflow Jobs, converted here to Dagster with `--service-calls registry`
(the default). Each test names the bug or gap it guards. Nothing here reaches a database, a cluster or a cloud service."""
import ast
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
GENERAL = SCRIPTS.parent / "examples" / "general_dags" / "airflow_src"
sys.path.insert(0, str(SCRIPTS))
import prod_guard as PG  # noqa: E402
import registry_map as RM  # noqa: E402


@pytest.fixture(scope="module")
def general(tmp_path_factory):
    """The corpus read statically and converted with the registry default (the conftest pins shims for the older suites, so it is set here explicitly)."""
    d = tmp_path_factory.mktemp("general")
    ir = d / "ir.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(GENERAL), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    out, rep = d / "defs", d / "report.json"
    env = {**os.environ, "AIRFLOW_MIGRATION_SERVICE_CALLS": "registry"}
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(out), "--report", str(rep)], capture_output=True, text=True, env=env, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return {"ir": json.loads(ir.read_text(encoding="utf-8")), "out": out, "report": json.loads(rep.read_text(encoding="utf-8"))}


def _code(general, dag_id):
    return (general["out"] / f"{dag_id}.py").read_text(encoding="utf-8")


# ---- whole corpus -----------------------------------------------------------------------------------------------------------------------
def test_every_dag_is_read_statically_and_converted_without_stubs(general):
    assert not general["ir"].get("needs_execution")                    # was: dataproc_etl (tuple-unpacked constants), ml_features (lambda callable)
    rep = general["report"]["dags"]
    assert len(rep) == 10 and all(v["status"] == "converted" for v in rep.values())
    stubs = [(d, c["task"]) for d, v in rep.items() for c in v.get("caveats", []) if c["kind"] == "stub"]
    assert stubs == []                                                 # was: HiveOperator, SqlSensor, DateTimeSensor
    for f in general["out"].glob("*.py"):
        ast.parse(f.read_text(encoding="utf-8"))


def test_no_template_reaches_a_service_unrendered(general):
    """Regression (86b9d8d): the registry SQL plan and registry-only operators passed `'{{ ds }}'` to the database / Dataproc as literal text.
    Every string constant holding `{{` in the generated modules must be an argument of `render(...)`."""
    for f in general["out"].glob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        rendered = {id(a) for c in ast.walk(tree) if isinstance(c, ast.Call) and getattr(c.func, "id", None) == "render" for a in c.args}
        raw = [n.value[:60] for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and "{{" in n.value and id(n) not in rendered
               and not n.value.lstrip().startswith(("Airflow", "AIRFLOW"))]
        assert raw == [], f"{f.name}: unrendered template(s) {raw}"


# ---- static reader ----------------------------------------------------------------------------------------------------------------------
def test_tuple_unpacked_and_chained_constants_are_literals(tmp_path):
    import static_ir as S
    src = tmp_path / "d.py"
    src.write_text("from airflow import DAG\nfrom airflow.operators.bash import BashOperator\nfrom datetime import datetime\n"
                   "A, B = 'x', 'y'\nC = D = 'z'\nE: str = 'w'\n"
                   "with DAG('d', start_date=datetime(2024, 1, 1), schedule=None) as dag:\n    BashOperator(task_id='t', bash_command=A + B + C + D + E)\n", encoding="utf-8")
    out = tmp_path / "ir.json"
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path), "--out", str(out)], check=True, capture_output=True)
    ir = json.loads(out.read_text(encoding="utf-8"))
    assert not ir.get("needs_execution")
    assert ir["dags"][0]["tasks"][0]["args"]["bash_command"] == "xyzzw"
    assert S._simple_bindings(ast.parse("A, *B = 1, 2, 3").body[0]) == []


def test_a_lambda_callable_becomes_a_def(general):
    d = next(d for d in general["ir"]["dags"] if d["dag_id"] == "ml_features")
    t = next(t for t in d["tasks"] if t["task_id"] == "is_enabled")
    assert t["callable"]["from_lambda"] and t["callable"]["source"] == "def _lambda_is_enabled():\n    return True\n"
    assert "def _af_is_enabled():" in _code(general, "ml_features") or "_lambda_is_enabled" in _code(general, "ml_features")


# ---- SQL, Hive --------------------------------------------------------------------------------------------------------------------------
def test_sql_from_a_template_file_is_rendered_and_counted_as_read(general):
    code = _code(general, "warehouse_daily")
    assert "for _stmt in [render(ctx, \"INSERT INTO mart.daily_orders" in code
    cav = general["report"]["dags"]["warehouse_daily"]["caveats"]
    assert not [c for c in cav if c["task"] == "load_daily_orders" and "does not read them" in c["reason"]]


def test_hive_runs_on_the_sql_resource_through_hiveserver2(general):
    code = _code(general, "clickstream_hourly")
    assert "render(ctx, 'ALTER TABLE web.clicks ADD IF NOT EXISTS PARTITION" in code and "hive_cli__sql" in code
    t = {"task_id": "h", "type": "HiveOperator", "args": {"hql": "SET x=1; SELECT ${hiveconf:x}"}, "template_fields": {}}
    plan, why = RM.plan_or_reason(t, repr)
    assert plan is None and "hiveconf" in why
    t = {"task_id": "h", "type": "HiveOperator", "args": {"hql": "CREATE TABLE a (x int); INSERT INTO a VALUES (1)", "mapred_queue": "etl"}, "template_fields": {}}
    assert "mapred_queue" in RM.plan_or_reason(t, repr)[1]
    t["args"].pop("mapred_queue")
    plan, _ = RM.plan_or_reason(t, repr)
    assert plan.body.count("CREATE TABLE") == 1 and "pyhive[hive_pure_sasl]" in plan.requirements and plan.attrs == {"connection_url_env_var": "HIVE_CLI_DEFAULT_URL"}


# ---- sensors ----------------------------------------------------------------------------------------------------------------------------
def test_sql_sensor_poke_has_airflows_default_semantics(tmp_path, monkeypatch):
    ns: dict = {}
    import provider_ops as P
    exec("import os\nimport dagster as dg\n" + P.PROVIDER_RUNTIME, ns)
    assert ns["sql_sensor_result"](None) is False and ns["sql_sensor_result"]((0,)) is False and ns["sql_sensor_result"](("x",)) is True
    with pytest.raises(Exception, match="fail_on_empty"):
        ns["sql_sensor_result"](None, True)
    db = tmp_path / "s.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE etl_status (ds TEXT, done INT)")
        c.execute("INSERT INTO etl_status VALUES ('2024-01-01', 1)")
    monkeypatch.setenv("WAREHOUSE_URL", f"sqlite:///{db.as_posix()}")
    assert ns["sql_sensor_poke"]("warehouse", "SELECT count(*) FROM etl_status WHERE ds='2024-01-01' AND done") is True
    assert ns["sql_sensor_poke"]("warehouse", "SELECT count(*) FROM etl_status WHERE ds='2024-01-02' AND done") is False


def test_sensors_render_and_use_the_dags_own_connections(general):
    code = _code(general, "landing_zone")
    assert "sql_sensor_result(getattr(context.resources, 'warehouse__sql').get_first(render(ctx, \"SELECT count(*) FROM etl_status" in code
    assert "af_utcnow() > af_parse_target(render(ctx, '{{ data_interval_end.replace(hour=7) }}'))" in code
    assert "gcs_exists(getattr(context.resources, 'gcp_dev')" in code       # was google_cloud_default: the legacy google_cloud_conn_id was ignored


def test_datetime_target_parsing():
    import datetime as dt
    import convert_ir as C
    ns: dict = {}
    src = C.RUNTIME[C.RUNTIME.index("def af_parse_target"):]
    exec(src[:src.index("\ndef af_poke")], ns)
    assert ns["af_parse_target"]("2024-01-02 07:00:00+00:00") == dt.datetime(2024, 1, 2, 7, tzinfo=dt.timezone.utc)
    assert ns["af_parse_target"]("2024-01-02T07:00:00").tzinfo == dt.timezone.utc


def test_http_sensor_on_the_registry_resource_compiles(tmp_path):
    """Regression (86b9d8d): the registry HttpSensor body was wrapped in a second af_poke (`lambda: return ...`) and every DAG with an HttpSensor was deferred."""
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "h.py").write_text(
        "from datetime import datetime\nfrom airflow import DAG\nfrom airflow.providers.http.sensors.http import HttpSensor\n"
        "with DAG('http_wait', start_date=datetime(2024, 1, 1), schedule='@daily', catchup=False) as dag:\n"
        "    HttpSensor(task_id='wait_api', http_conn_id='api_dev', endpoint='health', poke_interval=30, timeout=600)\n", encoding="utf-8")
    ir, out, rep = tmp_path / "ir.json", tmp_path / "out", tmp_path / "rep.json"
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(ir)], check=True, capture_output=True)
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(out), "--report", str(rep)], check=True, capture_output=True,
                   env={**os.environ, "AIRFLOW_MIGRATION_SERVICE_CALLS": "registry"})
    assert json.loads(rep.read_text(encoding="utf-8"))["dags"]["http_wait"]["status"] == "converted"
    code = (out / "http_wait.py").read_text(encoding="utf-8")
    assert code.count("af_poke(") == 1 and ".poke('GET'" in code


# ---- registry-only operators in generated Python ----------------------------------------------------------------------------------------
def test_dataproc_converts_in_python_output_and_renders_the_cluster_name(general):
    code = _code(general, "dataproc_etl")
    # the create -> job -> delete lifecycle is folded into the job step (was: three steps, the delete gated by af_gate(context, 'all_done')): since 0.10.227 it is one
    # `with dataproc_resource.ephemeral_cluster(..., keep_preexisting=False)` block, which deletes the cluster on success, on a failed job and after a failed create, as Airflow's
    # all_done delete does (also for a cluster that existed before the create)
    i = code.index(".ephemeral_cluster('acme-analytics-dev', 'us-central1', render(ctx, 'etl-{{ ds_nodash }}'), cluster_config=")
    j = code.index("getattr(context.resources, 'google_cloud_default__dataproc').submit_job_and_wait(", i)
    assert i < j and "keep_preexisting=False, log=context.log):" in code and ".ensure_cluster(" not in code and ".delete_cluster(" not in code and "af_gate(context, 'all_done'" not in code
    rep = general["report"]["dags"]["dataproc_etl"]
    assert any("Dataproc cluster lifecycle collapsed into this step" in c["reason"] for c in rep["caveats"])


def test_registry_only_operators_stay_stubs_with_shims(tmp_path, general):
    ir = tmp_path / "ir.json"
    ir.write_text(json.dumps(general["ir"]), encoding="utf-8")
    out, rep = tmp_path / "out", tmp_path / "rep.json"
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--service-calls", "shims", "--out-dir", str(out), "--report", str(rep)], check=True, capture_output=True)
    cav = json.loads(rep.read_text(encoding="utf-8"))["dags"]["dataproc_etl"]
    assert cav["status"] == "deferred" or any(c["kind"] == "stub" for c in cav.get("caveats", []))


# ---- safety: dbt targets ----------------------------------------------------------------------------------------------------------------
def test_dbt_prod_target_is_refused_for_staging_until_overridden(general, tmp_path):
    pol = PG.Policy.load(None)
    targets = PG.project_dbt_targets(general["out"])
    assert ("prod", "dbt_nightly.py") in targets and ("<profile default>", "dbt_nightly.py") in targets
    v = PG.classify_dbt_targets(targets, {}, pol)
    assert any(x.klass == "production" and "dbt target prod" in x.target for x in v) and all(x.refused for x in v)
    v = PG.classify_dbt_targets(targets, {PG.DBT_TARGET_ENV: "dev"}, pol)
    assert len(v) == 1 and v[0].klass == "nonprod" and not v[0].refused
    import convert_ir as C
    assert 'run_kwargs["target"] = os.environ["AIRFLOW_MIGRATION_DBT_TARGET"]' in C.RUNTIME


def test_other_registry_only_operators_convert_in_python_output(tmp_path):
    """Athena and Pub/Sub had registry plans that only `--output components` used; generated Python stubbed them."""
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "a.py").write_text(
        "from datetime import datetime\nfrom airflow import DAG\nfrom airflow.providers.amazon.aws.operators.athena import AthenaOperator\n"
        "from airflow.providers.google.cloud.operators.pubsub import PubSubPublishMessageOperator\n"
        "with DAG('athena_pubsub', start_date=datetime(2024, 1, 1), schedule='@daily', catchup=False) as dag:\n"
        "    q = AthenaOperator(task_id='q', query=\"SELECT * FROM t WHERE ds = '{{ ds }}'\", database='db', output_location='s3://acme-dev-athena/out/', aws_conn_id='aws_dev')\n"
        "    p = PubSubPublishMessageOperator(task_id='p', project_id='acme-dev', topic='done', messages=[{'data': b'ok'}], gcp_conn_id='gcp_dev')\n"
        "    q >> p\n", encoding="utf-8")
    ir, out, rep = tmp_path / "ir.json", tmp_path / "out", tmp_path / "rep.json"
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(ir)], check=True, capture_output=True)
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(out), "--report", str(rep)], check=True, capture_output=True,
                   env={**os.environ, "AIRFLOW_MIGRATION_SERVICE_CALLS": "registry"})
    r = json.loads(rep.read_text(encoding="utf-8"))["dags"]["athena_pubsub"]
    assert r["status"] == "converted", r.get("reason")
    stubs = [c for c in r.get("caveats", []) if c["kind"] == "stub"]
    code = (out / "athena_pubsub.py").read_text(encoding="utf-8")
    ast.parse(code)
    assert stubs == [] and ".run_query_and_wait(" in code and ".publish(" in code, stubs
    assert "render(ctx, \"SELECT * FROM t WHERE ds = '{{ ds }}'\")" in code


def test_components_output_says_why_each_dag_stays_python_and_carries_context_and_limits(tmp_path, general):
    """--output components used to keep a DAG as Python with no reason; each kept DAG now carries `output_reason` in the report."""
    ir = tmp_path / "ir.json"
    ir.write_text(json.dumps(general["ir"]), encoding="utf-8")
    env = {**os.environ, "AIRFLOW_MIGRATION_SERVICE_CALLS": "registry"}
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--output", "components", "--out-dir", str(tmp_path / "p" / "defs"), "--report", str(tmp_path / "r.json")],
                       capture_output=True, text=True, env=env, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    rep = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["dags"]
    kept = {d: v["output_reason"] for d, v in rep.items() if v.get("output") == "python"}
    assert kept and all(kept.values())
    assert "kept as Python" in r.stdout
    assert "branch" in kept["ml_features"]           # a branch DAG (no mapped task) is one graph asset
    # a task with no component form keeps only itself as Python (was: the whole DAG): dbt_nightly's TriggerDagRunOperator is a Python step, the dbt and mail tasks stay components
    assert "dbt_nightly" not in kept
    dn = (tmp_path / "p" / "defs" / "dbt_nightly" / "dbt_nightly_steps.py").read_text(encoding="utf-8")       # no definitions.py here (no --scaffold): the trigger stays a step
    assert "def py_dbt_nightly__trigger_reports(" in dn and "deps=[dg.AssetKey('dbt_nightly__dbt_test')]" in dn
    assert any("`trigger_reports` is a plain Python step" in c["reason"] for c in rep["dbt_nightly"]["caveats"])
    # run context, max_active_runs and dagrun_timeout no longer keep a DAG as Python: the job and schedule go into <dag>_steps.py (Airflow's dates as run tags, limits as job tags)
    # converted_with_component is true where a component was written: since 0.10.227 warehouse_daily (sql_asset, shell with template_vars) and clickstream_hourly (sql_asset) have components too
    comp = {d for d, v in rep.items() if v.get("converted_with_component")}
    assert comp == {"dataproc_etl", "dbt_nightly", "warehouse_daily", "clickstream_hourly"}
    assert {d for d, v in rep.items() if v.get("output") == "components"} >= {"warehouse_daily", "clickstream_hourly", "dataproc_etl", "dbt_nightly"}
    defs = tmp_path / "p" / "defs"
    for f in defs.glob("*/*_steps.py"):
        compile(f.read_text(encoding="utf-8"), f.name, "exec")
    assert not (defs / "clickstream_hourly" / "clickstream_hourly_steps.py").exists()          # 0.10.228: hive / spark template_vars, so the DAG is all components
    ch = (defs / "clickstream_hourly" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert "CronScheduleComponent" in ch and "{logical_date:%H}" in ch
    assert rep["clickstream_hourly"]["ds_partition"]["partition_cron_schedule"] == "0 * * * *"          # hourly partitions: ds / the hour are the run's interval, as Airflow's
    assert 'partition_type: "cron"' in ch and not any("NOT Airflow 2's data interval" in c["reason"] for c in rep["clickstream_hourly"]["caveats"])
    wd = (defs / "warehouse_daily" / "warehouse_daily_steps.py").read_text(encoding="utf-8")
    assert "'airflow/dag_id': 'warehouse_daily'" in wd and "'dagster/max_runtime'" in wd
    dp = (defs / "dataproc_etl" / "dataproc_etl_steps.py").read_text(encoding="utf-8")
    assert dp.index("ctx = af_context(") < dp.index(".ephemeral_cluster(")           # the context comes before the folded cluster lifecycle that renders the cluster name
