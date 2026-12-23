"""Dagster idioms on converted output (dagster_idioms.py): kinds that name systems, code versions, freshness from the schedule and `sla`, backfill policy, output metadata,
DAG params as launchpad config, `email_on_failure` as a stopped run-failure sensor, external lineage from literal arguments, and SQL check operators reporting an asset check.
None changes what a run does; the end-to-end test converts a DAG file read statically (no Airflow), loads it in Dagster and materializes it."""
import importlib
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
import dagster_idioms as DI  # noqa: E402


# ---- unit ------------------------------------------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("op,base,want", [
    ("MySqlOperator", {"sql"}, ["mysql"]),
    ("S3ToSnowflakeOperator", {"python"}, ["s3", "snowflake", "python"]),
    ("BigQueryInsertJobOperator", set(), ["bigquery"]),
    ("S3KeySensor", {"sensor"}, ["s3"]),
    ("KubernetesPodOperator", {"python"}, ["kubernetes", "python"]),
    ("DynamoDBToS3Operator", {"python"}, ["dynamodb", "s3", "python"]),
    ("PythonOperator", {"python"}, ["python"]),
    ("SqlSensor", {"sensor"}, ["sensor"]),
    ("SQLExecuteQueryOperator", {"sql"}, ["sql"]),
])
def test_kinds_name_the_systems_first_then_how_the_task_runs(op, base, want):
    assert DI.kinds_for(op, base) == want


def test_rewrite_kinds_replaces_the_decorator_entry():
    out = DI.rewrite_kinds(["key=['a']", "kinds={'sensor'}", "metadata={}"], "GCSObjectExistenceSensor")
    assert out == ["key=['a']", "metadata={}", "kinds={'gcs'}"]


def test_schedule_period_and_freshness_windows():
    assert DI.schedule_period_s({"cron": "0 6 * * *"}) == 86400
    assert DI.schedule_period_s({"cron": "@hourly"}) == 3600
    assert DI.schedule_period_s({"cron": "30 4 * * 1-5"}) == 3 * 86400          # the weekend gap: never overdue on a Monday morning
    assert DI.schedule_period_s({"interval_seconds": 21600.0}) == 21600
    assert DI.schedule_period_s({"kind": "dataset"}) is None and DI.schedule_period_s(None) is None
    assert DI.freshness_windows({"cron": "0 6 * * *"}, None) == (2 * 86400.0, 86400.0)        # one missed run
    assert DI.freshness_windows({"cron": "0 6 * * *"}, 3600) == (86400.0 + 3600, None)        # the SLA
    assert DI.freshness_minutes({"cron": "0 * * * *"}, None) == 120
    assert DI.freshness_expr({"kind": "once"}, None) is None


def test_code_version_is_stable_and_follows_the_code():
    t = {"type": "PythonOperator", "callable": {"source": "def f():\n    return 1\n", "file": "/a/b.py", "name": "f"}, "op_kwargs": {"x": 1}}
    t2 = {**t, "callable": {**t["callable"], "file": "/elsewhere/b.py"}}
    t3 = {**t, "op_kwargs": {"x": 2}}
    assert DI.code_version(t) == DI.code_version(t2) and len(DI.code_version(t)) == 12
    assert DI.code_version(t) != DI.code_version(t3)


def test_params_config_has_optional_typed_fields_and_skips_what_cannot_be_one():
    name, src = DI.params_config("crm_sync", {"limit": 500, "dry": False, "tags": ["a"], "bad-name": 1, "__macros__": {}, "obj": {"repr": "<x>"}, "rate": 0.5})
    assert name == "CrmSyncParams"
    assert "limit: Optional[int] = Field(default=None" in src and "dry: Optional[bool]" in src and "tags: Optional[list]" in src and "rate: Optional[float]" in src
    assert "bad" not in src and "__macros__" not in src and "obj" not in src
    assert DI.params_config("d", {"__schedule__": {}}) is None


def test_failure_email_sensor_only_when_airflow_would_send_one():
    src = DI.failure_email_sensor("wh", "wh", {"email": ["a@x.io"], "email_on_failure": True})
    assert "run_failure_sensor" in src and "DefaultSensorStatus.STOPPED" in src and "context.dagster_run.job_name == 'wh'" in src and "['a@x.io']" in src
    assert DI.failure_email_sensor("wh", "wh", {"email": "a@x.io; b@x.io"}) is not None             # Airflow's default email_on_failure is True
    assert DI.failure_email_sensor("wh", "wh", {"email": ["a@x.io"], "email_on_failure": False}) is None
    assert DI.failure_email_sensor("wh", "wh", {}) is None


def test_external_lineage_from_literal_arguments_only():
    r, w = DI.external_lineage({"args": {"bucket_name": "landing", "bucket_key": "orders/_SUCCESS"}})
    assert r == [["s3", "landing", "orders", "SUCCESS"]] and w == []
    r, w = DI.external_lineage({"args": {"destination_project_dataset_table": "proj.ds.tbl", "source_bucket": "b", "source_objects": "x.csv"}})
    assert ["bigquery", "proj", "ds", "tbl"] in w and ["gcs", "b", "x", "csv"] in r
    assert DI.external_lineage({"args": {"bucket_name": "b", "bucket_key": "orders/{{ ds }}/_SUCCESS"}}) == ([], [])      # templated: never guessed


def test_sql_check_operator_names():
    assert DI.is_sql_check("SQLCheckOperator") and DI.is_sql_check("SQLValueCheckOperator") and DI.is_sql_check("BigQueryCheckOperator")
    assert not DI.is_sql_check("SQLExecuteQueryOperator") and not DI.is_sql_check("SqlSensor")


# ---- end to end: static read -> convert (Python output) -> load -> materialize ----------------------------------------------------------------------------------------------
DAG_SRC = '''
    from datetime import datetime, timedelta
    from airflow import DAG
    from airflow.decorators import task

    with DAG("idioms_dag", start_date=datetime(2024, 1, 1), schedule="0 6 * * *", catchup=False, params={"limit": 3},
             default_args={"owner": "data@acme.io", "email": ["data@acme.io"], "retries": 1, "retry_delay": timedelta(seconds=1)}, tags=["finance"]) as dag:

        @task(sla=timedelta(hours=1))
        def extract(**context):
            """Pull rows."""
            return [{"id": i} for i in range(context["params"]["limit"])]

        @task
        def count(rows):
            return len(rows)

        count(extract())
'''


@pytest.fixture(scope="module")
def converted(tmp_path_factory):
    dg = pytest.importorskip("dagster")
    pytest.importorskip("croniter")
    root = tmp_path_factory.mktemp("idioms")
    (root / "dags").mkdir()
    (root / "dags" / "idioms_dag.py").write_text(textwrap.dedent(DAG_SRC), encoding="utf-8")
    ir = root / "ir.json"
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(root / "dags"), "--out", str(ir)], check=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    pkg = "pkg_idioms"
    out = root / "src" / pkg / "defs"
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--output", "python", "--out-dir", str(out), "--report", str(root / "report.json")],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-2000:]
    (root / "src" / pkg / "__init__.py").touch()
    sys.path.insert(0, str(root / "src"))
    mod = importlib.import_module(f"{pkg}.defs.idioms_dag")
    return dg, mod, (out / "idioms_dag.py").read_text(encoding="utf-8")


def _assets(dg, mod):
    return [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]


def test_converted_assets_carry_the_catalog_idioms(converted):
    dg, mod, text = converted
    specs = {s.key.path[-1]: s for a in _assets(dg, mod) for s in a.specs}
    ex = specs["extract"]
    assert ex.owners == ["data@acme.io"] and "finance" in ex.tags and ex.description == "Pull rows."
    assert ex.code_version and len(ex.code_version) == 12
    assert ex.freshness_policy is not None                       # the sla (1 h) on a daily schedule
    assert "fail_window=" in text or "af_freshness(" in text
    assert "class IdiomsDagParams(dg.Config)" in text and "config: IdiomsDagParams" in text
    sens = [v for v in vars(mod).values() if isinstance(v, dg.SensorDefinition)]
    fail = [s for s in sens if s.name == "idioms_dag_failure_email"]
    assert fail and fail[0].default_status == dg.DefaultSensorStatus.STOPPED


def test_materialize_records_row_count_and_the_launchpad_overrides_a_param(converted):
    dg, mod, _ = converted
    assets = _assets(dg, mod)
    res = dg.materialize(assets, instance=dg.DagsterInstance.ephemeral())
    assert res.success
    mats = {m.asset_key.path[-1]: m for m in res.get_asset_materialization_events() for m in [m.event_specific_data.materialization]}
    assert mats["extract"].metadata["dagster/row_count"].value == 3
    ex_node = next(a for a in assets if a.key.path[-1] == "extract").node_def.name
    assert len(res.output_for_node(ex_node)) == 3
    res2 = dg.materialize(assets, instance=dg.DagsterInstance.ephemeral(), run_config={"ops": {ex_node: {"config": {"limit": 5}}}})
    assert res2.success
    assert len(res2.output_for_node(ex_node)) == 5                # the launchpad's limit, not the DAG's default
