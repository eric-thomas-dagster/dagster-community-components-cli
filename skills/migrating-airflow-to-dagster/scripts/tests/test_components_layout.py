"""The default output is a Dagster components project: a folder per DAG under defs/ with components/defs.yaml (registry components) and, beside it, a small <dag>_steps.py for the
tasks no 0.10.227 component can express; a DAG with no component form at all is defs/<dag>/<dag>.py. `--scaffold` writes the files `create-dagster project` writes. The corpus is
examples/general_dags/airflow_src (the eight files, ten DAGs, 39 tasks users sent). Nothing here reaches a database, a cluster, dbt, SMTP or the network: services are stand-ins."""
import importlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
GENERAL = SCRIPTS.parent / "examples" / "general_dags" / "airflow_src"
sys.path.insert(0, str(SCRIPTS))
import convert_ir as C  # noqa: E402


def _convert(tmp, src, pkg="acme", extra=(), env_over=None):
    """static_ir.py then convert_ir.py with the DEFAULT output (the conftest's AIRFLOW_MIGRATION_OUTPUT pin is removed) into <tmp>/proj/src/<pkg>/defs."""
    ir, rep = tmp / "ir.json", tmp / "report.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(src), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    env = {k: v for k, v in os.environ.items() if k != "AIRFLOW_MIGRATION_OUTPUT"}
    env.update({"AIRFLOW_MIGRATION_SERVICE_CALLS": "registry", **(env_over or {})})
    proj = tmp / "proj"
    (proj / "src" / pkg).mkdir(parents=True, exist_ok=True)
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--scaffold", "--out-dir", str(proj / "src" / pkg / "defs"), "--report", str(rep), *extra],
                       capture_output=True, text=True, env=env, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    return proj, json.loads(rep.read_text(encoding="utf-8")), r.stdout


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    pytest.importorskip("dagster_community_components")
    proj, rep, out = _convert(tmp_path_factory.mktemp("layout"), GENERAL)
    sys.path.insert(0, str(proj / "src"))
    try:
        yield proj, rep, out
    finally:
        sys.path.remove(str(proj / "src"))
        for m in [m for m in sys.modules if m == "acme" or m.startswith("acme.")]:
            del sys.modules[m]


def test_the_default_output_is_a_folder_per_dag_with_components_beside_small_python(sample):
    proj, rep, _ = sample
    defs = proj / "src" / "acme" / "defs"
    dags = rep["dags"]
    assert len(dags) == 10 and all(v["status"] == "converted" and v["output"] in ("components", "python") for v in dags.values())
    assert not [p.name for p in defs.glob("*.py") if p.name not in ("__init__.py", "resources.py", "sources.py")]          # no flat defs/<dag>.py any more
    for d in dags:
        assert (defs / d / "__init__.py").exists(), d
    for d in ("dbt_nightly", "dataproc_etl", "warehouse_daily", "clickstream_hourly"):     # registry components and, beside them, the Python steps (or only the job and schedule)
        assert (defs / d / "components" / "defs.yaml").exists(), d
    assert (defs / "dataproc_etl" / "dataproc_etl_steps.py").exists() and not (defs / "dbt_nightly" / "dbt_nightly_steps.py").exists()      # 0.10.228: dbt_nightly is all components
    for d in ("crm_sync", "ingest_zendesk", "landing_zone", "ml_features"):                                           # no component form at all: the whole DAG, in its folder
        assert (defs / d / f"{d}.py").read_text(encoding="utf-8").count("from ...runtime import *") == 1, d
    for d in ("ingest_hubspot", "ingest_stripe"):             # 0.10.232: one Python step and a Python schedule (the step reads Airflow's dates): `<dag>_steps.py` holds both, and no components/ folder exists
        assert (defs / d / f"{d}_steps.py").read_text(encoding="utf-8").count("from ...runtime import *") == 1 and not (defs / d / "components").exists(), d
        assert "components/defs.yaml beside this file" not in (defs / d / f"{d}_steps.py").read_text(encoding="utf-8"), d
    assert (proj / "src" / "acme" / "scripts" / "export.sh").exists() and not (proj / "src" / "acme" / "scripts" / "scripts").exists()      # was scripts/scripts/export.sh
    assert dags["warehouse_daily"]["scripts_copied"] == {"export": "scripts/export.sh"}


def test_the_scaffold_has_the_shape_create_dagster_writes(sample):
    proj, _, _ = sample
    py = (proj / "pyproject.toml").read_text(encoding="utf-8")
    for needle in ('[tool.dg]\ndirectory_type = "project"', 'root_module = "acme"', '"dagster-community-components>=0.10.237"', '"dagster-dg-cli"', 'requires = ["hatchling"]'):
        assert needle in py, needle
    assert "load_from_defs_folder(path_within_project=Path(__file__).parent)" in (proj / "src" / "acme" / "definitions.py").read_text(encoding="utf-8")
    assert (proj / "tests" / "__init__.py").exists() and (proj / "tests" / "test_crm_sync.py").exists()        # the generated tests import defs/<dag>/<dag>.py
    assert "acme.defs.crm_sync.crm_sync" in (proj / "tests" / "test_crm_sync.py").read_text(encoding="utf-8")


def test_the_scaffold_never_overwrites(tmp_path):
    out = tmp_path / "p" / "src" / "k" / "defs"
    out.mkdir(parents=True)
    (tmp_path / "p" / "pyproject.toml").write_text("mine\n", encoding="utf-8")
    made = C.scaffold_project(out)
    assert (tmp_path / "p" / "pyproject.toml").read_text(encoding="utf-8") == "mine\n" and "pyproject.toml" not in made and "src/k/definitions.py" in made
    assert C.scaffold_project(out) == []


def proj_of(sample):
    return sample[0]


def test_the_report_says_per_task_what_is_a_component_and_why_the_rest_is_python(sample):
    _, rep, stdout = sample
    dags = rep["dags"]
    assert {d for d, v in dags.items() if v["converted_with_component"]} == {"dbt_nightly", "dataproc_etl", "warehouse_daily", "clickstream_hourly"}     # true only where a component was written
    s = rep["components_summary"]
    assert (s["tasks_as_components"], s["tasks_as_python"], s["tasks_elided"]) == (12, 23, 4) and sum((s["tasks_as_components"], s["tasks_as_python"], s["tasks_elided"])) == 39   # 0.10.226: 1, 34, 4; 0.10.227: 9, 26, 4
    assert s["schedules_as_components"] == 3 and s["dags_with_components"] == 4
    assert dags["dbt_nightly"]["component_tasks"] == ["dbt_deps", "dbt_run", "dbt_test", "trigger_reports", "mail"] and dags["dbt_nightly"]["python_tasks"] == {}
    assert set(dags["dbt_nightly"]["component_types"]) == {"DbtCommandAssetComponent", "TriggerJobAssetComponent", "EmailSendAssetComponent", "CronScheduleComponent"}   # 0.10.228: the email has the daily partition
    assert dags["warehouse_daily"]["component_tasks"] == ["load_daily_orders", "vacuum", "export", "notify"] and dags["warehouse_daily"]["python_tasks"] == {}
    assert set(dags["warehouse_daily"]["component_types"]) == {"SqlAssetComponent", "ShellCommandAssetComponent"}
    assert dags["clickstream_hourly"]["component_tasks"] == ["add_partition", "sessionize", "publish_counts"] and dags["clickstream_hourly"]["python_tasks"] == {}     # 0.10.228 template_vars on hive / spark
    for d, v in dags.items():
        assert all(isinstance(r, str) and len(r) > 20 for r in v["python_tasks"].values()), d          # every Python task carries its reason
    assert "{logical_date:%H}" in (rep_yaml := (proj_of(sample) / "src" / "acme" / "defs" / "clickstream_hourly" / "components" / "defs.yaml").read_text(encoding="utf-8")) and "{{ logical_date" not in rep_yaml
    assert "a Dataproc call on dataproc_resource, as a step" in dags["dataproc_etl"]["python_tasks"]["pyspark_transform"] and "folded into" in dags["dataproc_etl"]["python_tasks"]["create_cluster"]
    assert dags["dbt_nightly"]["ds_partition"]["partition_type"] == "daily" and dags["warehouse_daily"]["ds_partition"]["partition_type"] == "daily"       # a daily UTC DAG whose only templates are ds / ds_nodash is one daily partition (conversion.md, "Time partitions without catchup")
    assert "12 as components, 23 as Python, 4 elided" in stdout and "dbt_nightly: 5 component(s)" in stdout
    wcav = [c["reason"] for c in dags["warehouse_daily"]["caveats"]]
    assert any("template_vars: true" in c and "daily partition" in c and "Airflow's data interval" in c for c in wcav)          # what ds means for this DAG, said per DAG
    assert any("`{{ ds }}` and `{{ ds_nodash }}` become the key of a daily partition" in c and "must name a partition" in c for c in wcav)          # and that a run started by hand names a partition


def test_no_generated_yaml_holds_a_template_dagster_would_render(sample):
    import template_vars as TV
    proj, _, _ = sample
    files = list((proj / "src" / "acme" / "defs").rglob("*.yaml"))
    assert len(files) >= 5 and all(not TV.yaml_jinja_leaks(f.read_text(encoding="utf-8")) for f in files)
    assert sum(f.read_text(encoding="utf-8").count("template_vars: true") for f in files) == 7          # load_daily_orders, export, notify, publish_counts; 0.10.228: add_partition, sessionize, mail


def test_python_output_is_still_the_opt_out(tmp_path):
    ir = tmp_path / "ir.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(GENERAL), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    env = {k: v for k, v in os.environ.items() if k != "AIRFLOW_MIGRATION_OUTPUT"}
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--output", "python", "--out-dir", str(tmp_path / "p" / "defs"), "--report", str(tmp_path / "r.json")],
                       capture_output=True, text=True, env=env, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert sorted(p.stem for p in (tmp_path / "p" / "defs").glob("*.py") if p.stem not in ("__init__", "resources")) == sorted(json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["dags"])


def test_dbt_nightly_is_dbt_trigger_and_email_components_on_one_daily_partition_with_a_partitioned_schedule_component(sample):
    proj, _, _ = sample
    text = (proj / "src" / "acme" / "defs" / "dbt_nightly" / "components" / "defs.yaml").read_text(encoding="utf-8")
    for needle in ("type: dagster_community_components.TriggerJobAssetComponent", 'definitions_module: "acme.definitions:defs"', 'job_name: "warehouse_daily"', "wait: false",
                   "type: dagster_community_components.CronScheduleComponent", 'cron_expression: "0 2 * * *"', 'partition_type: "daily"', "partition_end_offset: 0",
                   "type: dagster_community_components.DbtCommandAssetComponent", 'command: "run"', 'select: "tag:nightly"', 'target: "prod"', 'project_dir: "/opt/dbt/acme"',
                   ):
        assert needle in text, needle
    assert text.count("DbtCommandAssetComponent") == 3 and text.count("EmailSendAssetComponent") == 1
    assert text.count('partition_type: "daily"') == 6                                    # 0.10.228: the 3 dbt, trigger and email assets and the schedule share the daily partition


def _placeholder_env(proj, rep_path):
    import safe_validate as SV
    env, _removed, _names = SV.validation_env(proj, rep_path)
    return {**env, "PYTHONPATH": str(proj / "src"), "PYTHONUTF8": "1"}


def _dg():
    exe = Path(sys.executable).parent / ("dg.exe" if os.name == "nt" else "dg")
    return str(exe) if exe.exists() else shutil.which("dg")


def test_dg_check_defs_and_list_defs_pass(sample, tmp_path):
    proj, rep, _ = sample
    if _dg() is None:
        pytest.skip("dagster-dg-cli is not installed")
    for lib in ("dagster_aws", "dagster_gcp", "dagster_k8s"):
        pytest.importorskip(lib)
    (tmp_path / "r.json").write_text(json.dumps(rep), encoding="utf-8")
    env = {**_placeholder_env(proj, tmp_path / "r.json"), "VIRTUAL_ENV": sys.prefix}          # this interpreter's registry release, not whatever dg resolves for the project
    r = subprocess.run([_dg(), "check", "defs", "--use-active-venv", "--no-check-yaml"], cwd=proj, env=env, capture_output=True, text=True, timeout=900, encoding="utf-8")
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    # gap (0.10.227): dg's YAML schema step reads the wheel's stale library_snapshot.json, which lacks the fields 0.10.227 added; every error it reports is one of those (the report says so)
    import re
    import registry_map as RM
    r = subprocess.run([_dg(), "check", "yaml"], cwd=proj, env=env, capture_output=True, text=True, timeout=900, encoding="utf-8")
    if r.returncode != 0:                                                                                              # the 0.10.227 wheel; the release after it passes
        found = set(re.findall(r"Additional properties are not allowed \('(\w+)' was unexpected\)", r.stdout + r.stderr))
        assert found and found <= set().union(*RM.SNAPSHOT_STALE_227.values()), (r.stdout + r.stderr)[-3000:]
        marks = [ln for ln in (r.stdout + r.stderr).splitlines() if ln.lstrip(" |").startswith("^ ")]
        assert marks and all("Additional properties are not allowed" in ln for ln in marks), marks                   # no other kind of error
    assert any("stale library_snapshot.json" in c["reason"] for c in rep["dags"]["warehouse_daily"]["caveats"])
    r = subprocess.run([_dg(), "list", "defs", "--json"], cwd=proj, env=env, capture_output=True, text=True, timeout=900, encoding="utf-8")
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    d = json.loads(r.stdout[r.stdout.find("{"):])
    assert {j["name"] for j in d["jobs"]} == set(rep["dags"])
    assert {"dbt_nightly_schedule", "dataproc_etl_schedule", "warehouse_daily_schedule"} <= {s["name"] for s in d["schedules"]}
    assert "dbt_nightly__trigger_reports" in {a["asset_key"] for a in d["assets"]}


NO_RETRIES = {"execution": {"config": {"retries": {"disabled": {}}}}}          # a failure fails the test now, not after the components' 300 s retry delay


class _FakePopen:
    """subprocess.Popen as the registry shell and dbt components call it: the command is recorded, not run, and exits 0."""
    seen = []

    def __init__(self, args, **kw):
        _FakePopen.seen.append(args if isinstance(args, str) else list(args))
        self.stdout, self.returncode, self.pid = [], 0, 1
        self.stderr = None

    def wait(self, timeout=None):
        return 0


def _sqlite_warehouse(tmp_path, monkeypatch):
    """WAREHOUSE_URL is a SQLite file with the Postgres schemas `raw` and `mart` attached. sql_asset opens `create_engine(url).raw_connection()`, so the stand-in is a DBAPI connection
    given to that one engine (Dagster's own SQLite storage is untouched): each statement is recorded, and VACUUM ANALYZE (no SQLite form) is recorded and skipped."""
    import sqlalchemy as sa
    for schema, ddl in (("raw", "create table orders(order_date text, amount real);insert into orders values ('2024-01-04', 10), ('2024-01-04', 5), ('2024-01-05', 99), ('2024-01-05', 1);"),
                        ("mart", "create table daily_orders(order_date text, n integer, revenue real);")):
        sqlite3.connect(tmp_path / f"{schema}.db").executescript(ddl)
    seen = []
    url = f"sqlite:///{(tmp_path / 'main.db').as_posix()}"

    class Cur:
        def __init__(self, cur):
            object.__setattr__(self, "_c", cur)

        def execute(self, sql, *params):
            seen.append(sql)
            return self if sql.lstrip().upper().startswith("VACUUM") else self._c.execute(sql, *params)

        def __getattr__(self, n):
            return getattr(self._c, n)

    class Con:
        def __init__(self):
            con = sqlite3.connect(tmp_path / "main.db", check_same_thread=False)
            for schema in ("mart", "raw"):
                con.execute(f"ATTACH DATABASE '{(tmp_path / (schema + '.db')).as_posix()}' AS {schema}")
            object.__setattr__(self, "_c", con)

        def cursor(self, *a):
            return Cur(self._c.cursor(*a))

        def __getattr__(self, n):
            return getattr(self._c, n)

        def __setattr__(self, n, v):
            setattr(self._c, n, v)

    real = sa.create_engine
    monkeypatch.setattr(sa, "create_engine", lambda u, *a, **k: real("sqlite://", creator=Con) if str(u) == url else real(u, *a, **k))
    monkeypatch.setenv("WAREHOUSE_URL", url)
    return seen


def _code_location(proj, rep, tmp_path, monkeypatch):
    (tmp_path / "r.json").write_text(json.dumps(rep), encoding="utf-8")
    import safe_validate as SV
    for k in SV.validation_env(proj, tmp_path / "r.json")[2]:
        if k not in os.environ:
            monkeypatch.setenv(k, SV.placeholder(k))
    for lib in ("dagster_aws", "dagster_gcp", "dagster_k8s"):
        pytest.importorskip(lib)
    return importlib.import_module("acme.definitions").defs()


def test_warehouse_daily_is_sql_and_shell_components_that_run_with_the_partitions_ds_against_sqlite(sample, tmp_path, monkeypatch):
    """0.10.227 template_vars: `{{ ds }}` is written `{ds}` and the component renders it at run time. warehouse_daily is a daily UTC DAG with only ds / ds_nodash templates, so each run is one daily
    partition and ds is the partition's day (Airflow 2's ds, the day that ended at the tick); `{{ ds }}` in the Slack text is `{partition_key}`. (An unpartitioned DAG reads the tick's day instead.)"""
    dg = pytest.importorskip("dagster")
    import subprocess as sp
    proj, rep, _ = sample
    text = (proj / "src" / "acme" / "defs" / "warehouse_daily" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert "WHERE order_date = '{ds}'" in text and 'command: "scripts/export.sh {ds_nodash}"' in text and "autocommit: true" in text and text.count("template_vars: true") == 2 and "done {partition_key}" in text and 'partition_type: "daily"' in text
    seen = _sqlite_warehouse(tmp_path, monkeypatch)
    defs = _code_location(proj, rep, tmp_path, monkeypatch)
    _FakePopen.seen = []
    monkeypatch.setattr(sp, "Popen", _FakePopen)
    res = defs.resolve_job_def("warehouse_daily").execute_in_process(partition_key="2024-01-05", instance=dg.DagsterInstance.ephemeral(),
                                                                       run_config=NO_RETRIES, raise_on_error=False)
    assert res.success, [str(e.event_specific_data.error)[:500] for e in res.get_step_failure_events()]
    assert any("WHERE order_date = '2024-01-05'" in q for q in seen) and any(q.startswith("VACUUM ANALYZE mart.daily_orders") for q in seen)
    assert sqlite3.connect(tmp_path / "mart.db").execute("select * from daily_orders").fetchall() == [("2024-01-05", 2, 100.0)]
    cmds = [c if isinstance(c, str) else c[-1] for c in _FakePopen.seen]
    assert cmds == ["scripts/export.sh 20240105", 'curl -s -X POST "$SLACK_URL" -d "{"text": "done 2024-01-05"}"']


def test_dbt_nightly_materializes_a_partition_and_its_schedule_targets_airflows_ds(sample, monkeypatch, tmp_path):
    dg = pytest.importorskip("dagster")
    proj, rep, _ = sample
    import smtplib
    sent = []

    class SMTP:
        def __init__(self, host=None, port=None, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, *a, **k):
            pass

        def ehlo(self, *a, **k):
            pass

        def login(self, *a, **k):
            pass

        def send_message(self, msg, *a, **k):
            sent.append(msg)

        def sendmail(self, frm, to, msg, *a, **k):
            sent.append(msg)

        def quit(self):
            pass
    monkeypatch.setattr(smtplib, "SMTP", SMTP)
    defs = _code_location(proj, rep, tmp_path, monkeypatch)
    dbt_mod = importlib.import_module("dagster_community_components.assets.infrastructure.dbt_command_asset.component")
    calls = []
    monkeypatch.setattr(dbt_mod, "_run_subprocess", lambda cmd, cwd, env, timeout, log: calls.append((cmd, cwd)) or {"exit_code": 0, "lines": [], "timed_out": False})
    keys = [dg.AssetKey(k) for k in ("dbt_nightly__dbt_deps", "dbt_nightly__dbt_run", "dbt_nightly__dbt_test", "dbt_nightly__mail")]      # trigger_reports would start warehouse_daily
    res = defs.resolve_job_def("dbt_nightly").execute_in_process(partition_key="2024-01-04", asset_selection=keys, instance=dg.DagsterInstance.ephemeral(), run_config=NO_RETRIES,
                                                                 raise_on_error=False)
    assert res.success, [str(e.event_specific_data.error)[:500] for e in res.get_step_failure_events()]
    assert [c[0][1:] for c in calls] == [["deps", "--project-dir", "/opt/dbt/acme"], ["run", "--project-dir", "/opt/dbt/acme", "--target", "prod", "--select", "tag:nightly"],
                                         ["test", "--project-dir", "/opt/dbt/acme", "--select", "tag:nightly"]]
    assert len(sent) == 1 and "dbt nightly 2024-01-04" in str(sent[0])                  # `{{ ds }}` is the partition's day
    import datetime as dt
    sched = defs.resolve_schedule_def("dbt_nightly_schedule")
    with dg.build_schedule_context(scheduled_execution_time=dt.datetime(2024, 1, 5, 2, 0, tzinfo=dt.timezone.utc)) as ctx:
        reqs = sched.evaluate_tick(ctx).run_requests
    assert [r.partition_key for r in reqs] == ["2024-01-04"]                              # the 2024-01-05 02:00 tick runs Airflow 2's ds


def test_ds_partition_plan_rules():
    def dag(tasks, cron="0 6 * * *", kind="cron_data_interval", tz="UTC", dag_id="d"):
        return {"dag_id": dag_id, "start_date": "2024-02-01 00:00:00+00:00", "tasks": tasks}, {"schedule": cron, "schedule_kind": kind, "timezone": tz}

    def bash(tid, cmd):
        return {"task_id": tid, "type": "BashOperator", "template_fields": {"bash_command": cmd}}
    p, why = C.ds_partition_plan(*dag([bash("a", "echo {{ ds }}"), bash("b", "echo {{ ds_nodash }}")]))
    assert p["var"] == "ds" and p["attrs"] == {"partition_type": "daily", "partition_start": "2024-02-01", "partition_end_offset": 0, "partition_timezone": "UTC"} and (p["hour"], p["minute"]) == (6, 0)
    p, _ = C.ds_partition_plan(*dag([bash("a", "x {{ ds_nodash }}")], kind="cron_trigger"))
    assert p["var"] == "ds_nodash" and p["attrs"]["partition_cron_fmt"] == "%Y%m%d" and p["attrs"]["partition_start"] == "20240201" and p["end_offset"] == 1     # Airflow 3: the day of the tick
    for args, needle in (((dag([bash("a", "echo {{ ts }}")])), "not ds or ds_nodash"), (dag([bash("a", "echo {{ ds }}")], cron="0 */2 * * *"), "once a day"),
                         (dag([bash("a", "echo {{ ds }}")], tz="America/New_York"), "timezone"), (dag([bash("a", "echo 1")]), "no task uses ds"),
                         (dag([bash("a", "{% if x %}{{ ds }}{% endif %}")]), "not ds or ds_nodash")):
        p, why = C.ds_partition_plan(*args)
        assert p is None and needle in why, (needle, why)
    p, _ = C.ds_partition_plan(*dag([bash("a", "echo {{ ds }} {{ ts }}")], cron="0 * * * *"))           # hourly: the run's dates are the partition window
    assert p["period"] == "hour" and p["attrs"]["partition_cron_schedule"] == "0 * * * *" and p["attrs"]["partition_start"] == "2024-02-01-00:00"
    C.TRIGGER_TARGETS.add("tgt")
    try:
        assert "TriggerDagRunOperator" in C.ds_partition_plan(*dag([bash("a", "echo {{ ds }}")], dag_id="tgt"))[1]
    finally:
        C.TRIGGER_TARGETS.discard("tgt")


DS_DAGS = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator

with DAG("daily_export", start_date=datetime(2024, 1, 1), schedule="30 4 * * *", catchup=False) as d1:
    a = BashOperator(task_id="dump", bash_command="echo {{ ds }} >> OUT/dump.txt")
    b = BashOperator(task_id="mark", bash_command="echo marked >> OUT/mark.txt")
    a >> b

with DAG("kick", start_date=datetime(2024, 1, 1), schedule="0 1 * * *", catchup=False) as d2:
    TriggerDagRunOperator(task_id="go", trigger_dag_id="target", wait_for_completion=True)

with DAG("target", start_date=datetime(2024, 1, 1), schedule="0 3 * * *", catchup=False) as d3:
    BashOperator(task_id="t", bash_command="echo target >> OUT/target.txt")
'''


@pytest.fixture(scope="module")
def ds_proj(tmp_path_factory):
    pytest.importorskip("dagster_community_components")
    tmp = tmp_path_factory.mktemp("dsproj")
    (tmp / "dags").mkdir()
    out = tmp / "out"
    out.mkdir()
    (tmp / "dags" / "d.py").write_text(DS_DAGS.replace("OUT", out.as_posix()), encoding="utf-8")
    proj, rep, _ = _convert(tmp, tmp / "dags", pkg="dspkg")
    sys.path.insert(0, str(proj / "src"))
    try:
        yield proj, rep, out
    finally:
        sys.path.remove(str(proj / "src"))
        for m in [m for m in sys.modules if m == "dspkg" or m.startswith("dspkg.")]:
            del sys.modules[m]


def test_a_ds_shell_command_is_a_partitioned_shell_component(ds_proj):
    proj, rep, _ = ds_proj
    text = (proj / "src" / "dspkg" / "defs" / "daily_export" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert text.count("ShellCommandAssetComponent") == 2 and "echo {partition_key} >>" in text and text.count('partition_type: "daily"') == 3       # both assets (the plain one shares the partitions) and the schedule
    assert rep["dags"]["daily_export"]["component_tasks"] == ["dump", "mark"] and rep["dags"]["daily_export"]["python_tasks"] == {}
    assert not (proj / "src" / "dspkg" / "defs" / "daily_export" / "daily_export_steps.py").exists()
    assert any("become the key of a daily partition" in c["reason"] for c in rep["dags"]["daily_export"]["caveats"])


def test_the_partitioned_components_load_and_their_schedule_picks_airflows_ds(ds_proj):
    dg = pytest.importorskip("dagster")
    proj, _, out = ds_proj
    defs = importlib.import_module("dspkg.definitions").defs()
    import datetime as dt
    with dg.build_schedule_context(scheduled_execution_time=dt.datetime(2024, 3, 2, 4, 30, tzinfo=dt.timezone.utc)) as ctx:
        reqs = defs.resolve_schedule_def("daily_export_schedule").evaluate_tick(ctx).run_requests
    assert [r.partition_key for r in reqs] == ["2024-03-01"]
    if os.name == "nt" or not Path("/bin/bash").exists():
        pytest.skip("ShellCommandAssetComponent runs /bin/bash")
    res = defs.resolve_job_def("daily_export").execute_in_process(partition_key="2024-03-01", instance=dg.DagsterInstance.ephemeral())
    assert res.success and (out / "dump.txt").read_text(encoding="utf-8").strip() == "2024-03-01"


def test_trigger_dag_run_is_a_trigger_job_component_that_runs_the_target(ds_proj):
    dg = pytest.importorskip("dagster")
    proj, rep, out = ds_proj
    assert rep["dags"]["kick"]["component_tasks"] == ["go"] and "TriggerJobAssetComponent" in rep["dags"]["kick"]["component_types"]
    assert rep["dags"]["target"]["ds_partition"] is None                      # nothing templated; and a trigger target is never partitioned
    if os.name == "nt" or not Path("/bin/bash").exists():
        pytest.skip("the target's ShellCommandAssetComponent runs /bin/bash")
    defs = importlib.import_module("dspkg.definitions").defs()
    with dg.instance_for_test() as inst:                     # the component runs the target job on the run's instance; a registry release that uses the multiprocess executor needs a non-ephemeral one
        res = defs.resolve_job_def("kick").execute_in_process(instance=inst)
    assert res.success and (out / "target.txt").read_text(encoding="utf-8").strip() == "target"


def test_a_trigger_without_a_definitions_module_stays_a_python_step(tmp_path):
    pytest.importorskip("dagster_community_components")
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "d.py").write_text(DS_DAGS.replace("OUT", tmp_path.as_posix()), encoding="utf-8")
    ir = tmp_path / "ir.json"
    assert subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8").returncode == 0
    out = tmp_path / "p" / "k" / "defs"
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--output", "components", "--out-dir", str(out), "--report", str(tmp_path / "r.json")], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    kick = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["dags"]["kick"]
    assert kick["output"] == "python" and "definitions.py does not exist" in kick["output_reason"]
    assert (out / "kick" / "kick.py").exists()


def test_nest_relative_imports():
    assert C.nest_relative_imports("from ..runtime import *\nfrom .x import y\n    from ..a.b import c\nimport os\n") == "from ...runtime import *\nfrom ..x import y\n    from ...a.b import c\nimport os\n"
