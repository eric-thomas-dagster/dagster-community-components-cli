"""The default output is a Dagster components project: a folder per DAG under defs/ with components/defs.yaml (registry components) and, beside it, a small <dag>_steps.py for the
tasks no 0.10.226 component can express; a DAG with no component form at all is defs/<dag>/<dag>.py. `--scaffold` writes the files `create-dagster project` writes. The corpus is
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
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(src), "--out", str(ir)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    env = {k: v for k, v in os.environ.items() if k != "AIRFLOW_MIGRATION_OUTPUT"}
    env.update({"AIRFLOW_MIGRATION_SERVICE_CALLS": "registry", **(env_over or {})})
    proj = tmp / "proj"
    (proj / "src" / pkg).mkdir(parents=True, exist_ok=True)
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--scaffold", "--out-dir", str(proj / "src" / pkg / "defs"), "--report", str(rep), *extra],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return proj, json.loads(rep.read_text()), r.stdout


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
    for d in ("dbt_nightly", "dataproc_etl"):                                    # registry components (and the Python steps beside them)
        assert (defs / d / "components" / "defs.yaml").exists() and (defs / d / f"{d}_steps.py").exists(), d
    for d in ("warehouse_daily", "clickstream_hourly"):                           # every task is a service call or a templated command: Python steps only, no empty YAML
        assert not (defs / d / "components").exists() and (defs / d / f"{d}_steps.py").exists(), d
    for d in ("crm_sync", "ingest_hubspot", "ingest_stripe", "ingest_zendesk", "landing_zone", "ml_features"):         # no component form at all: the whole DAG, in its folder
        assert (defs / d / f"{d}.py").read_text().count("from ...runtime import *") == 1, d
    assert (proj / "src" / "acme" / "scripts" / "export.sh").exists() and not (proj / "src" / "acme" / "scripts" / "scripts").exists()      # was scripts/scripts/export.sh
    assert dags["warehouse_daily"]["scripts_copied"] == {"export": "scripts/export.sh"}


def test_the_scaffold_has_the_shape_create_dagster_writes(sample):
    proj, _, _ = sample
    py = (proj / "pyproject.toml").read_text()
    for needle in ('[tool.dg]\ndirectory_type = "project"', 'root_module = "acme"', '"dagster-community-components>=0.10.226"', '"dagster-dg-cli"', 'requires = ["hatchling"]'):
        assert needle in py, needle
    assert "load_from_defs_folder(path_within_project=Path(__file__).parent)" in (proj / "src" / "acme" / "definitions.py").read_text()
    assert (proj / "tests" / "__init__.py").exists() and (proj / "tests" / "test_crm_sync.py").exists()        # the generated tests import defs/<dag>/<dag>.py
    assert "acme.defs.crm_sync.crm_sync" in (proj / "tests" / "test_crm_sync.py").read_text()


def test_the_scaffold_never_overwrites(tmp_path):
    out = tmp_path / "p" / "src" / "k" / "defs"
    out.mkdir(parents=True)
    (tmp_path / "p" / "pyproject.toml").write_text("mine\n")
    made = C.scaffold_project(out)
    assert (tmp_path / "p" / "pyproject.toml").read_text() == "mine\n" and "pyproject.toml" not in made and "src/k/definitions.py" in made
    assert C.scaffold_project(out) == []


def test_the_report_says_per_task_what_is_a_component_and_why_the_rest_is_python(sample):
    _, rep, stdout = sample
    dags = rep["dags"]
    assert {d for d, v in dags.items() if v["converted_with_component"]} == {"dbt_nightly", "dataproc_etl"}     # true only where a component was written
    s = rep["components_summary"]
    assert (s["tasks_as_components"], s["tasks_as_python"], s["tasks_elided"]) == (1, 34, 4) and sum((s["tasks_as_components"], s["tasks_as_python"], s["tasks_elided"])) == 39
    assert s["schedules_as_components"] == 2 and s["dags_with_components"] == 2
    assert dags["dbt_nightly"]["component_tasks"] == ["trigger_reports"]
    assert set(dags["dbt_nightly"]["component_types"]) == {"TriggerJobAssetComponent", "CronScheduleComponent"}
    for d, v in dags.items():
        assert all(isinstance(r, str) and len(r) > 20 for r in v["python_tasks"].values()), d          # every Python task carries its reason
    wd = dags["warehouse_daily"]["python_tasks"]
    assert "no partition-key or run-context substitution" in wd["load_daily_orders"] and "autocommit" in wd["vacuum"]
    assert "TriggerDagRunOperator" in wd["notify"] and "ds_nodash" in wd["export"]
    assert "no asset component for one dbt command" in dags["dbt_nightly"]["python_tasks"]["dbt_run"]
    assert "Dataproc" in dags["dataproc_etl"]["python_tasks"]["pyspark_transform"] and "folded into" in dags["dataproc_etl"]["python_tasks"]["create_cluster"]
    assert dags["dbt_nightly"]["ds_partition"]["partition_type"] == "daily" and dags["warehouse_daily"]["ds_partition"] is None
    assert "1 as components, 34 as Python, 4 elided" in stdout and "dbt_nightly: 1 component(s) + schedule component" in stdout


def test_python_output_is_still_the_opt_out(tmp_path):
    ir = tmp_path / "ir.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(GENERAL), "--out", str(ir)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    env = {k: v for k, v in os.environ.items() if k != "AIRFLOW_MIGRATION_OUTPUT"}
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--output", "python", "--out-dir", str(tmp_path / "p" / "defs"), "--report", str(tmp_path / "r.json")],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert sorted(p.stem for p in (tmp_path / "p" / "defs").glob("*.py") if p.stem not in ("__init__", "resources")) == sorted(json.loads((tmp_path / "r.json").read_text())["dags"])


def test_dbt_nightly_is_a_trigger_component_and_a_partitioned_schedule_component(sample):
    proj, _, _ = sample
    text = (proj / "src" / "acme" / "defs" / "dbt_nightly" / "components" / "defs.yaml").read_text()
    for needle in ("type: dagster_community_components.TriggerJobAssetComponent", 'definitions_module: "acme.definitions:defs"', 'job_name: "warehouse_daily"', "wait: false",
                   "type: dagster_community_components.CronScheduleComponent", 'cron_expression: "0 2 * * *"', 'partition_type: "daily"', "partition_end_offset: 0"):
        assert needle in text, needle
    steps = (proj / "src" / "acme" / "defs" / "dbt_nightly" / "dbt_nightly_steps.py").read_text()
    assert "# Why each task is Python here" in steps and steps.count("@dg.asset(partitions_def=dbt_nightly_partitions,") == 4
    assert "dbt_nightly_job" not in steps                                            # the job and schedule are the component's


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
    (tmp_path / "r.json").write_text(json.dumps(rep))
    env = _placeholder_env(proj, tmp_path / "r.json")
    r = subprocess.run([_dg(), "check", "defs"], cwd=proj, env=env, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    r = subprocess.run([_dg(), "list", "defs", "--json"], cwd=proj, env=env, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    d = json.loads(r.stdout[r.stdout.find("{"):])
    assert {j["name"] for j in d["jobs"]} == set(rep["dags"])
    assert {"dbt_nightly_schedule", "dataproc_etl_schedule", "warehouse_daily_schedule"} <= {s["name"] for s in d["schedules"]}
    assert "dbt_nightly__trigger_reports" in {a["asset_key"] for a in d["assets"]}


class _RecordingSql:
    """The registry SQL resource's `.execute`, run on SQLite with the Postgres schemas `mart` and `raw` attached; statements SQLite has no form for (VACUUM ANALYZE) are recorded only."""
    def __init__(self, db_dir):
        self.db_dir, self.seen = db_dir, []

    def execute(self, sql, parameters=None):
        self.seen.append(sql)
        if sql.lstrip().upper().startswith("VACUUM"):
            return None
        con = sqlite3.connect(self.db_dir / "main.db")
        for schema in ("mart", "raw"):
            con.execute(f"ATTACH DATABASE '{(self.db_dir / (schema + '.db')).as_posix()}' AS {schema}")
        con.execute(sql)
        con.commit()
        con.close()


def test_warehouse_daily_materializes_with_airflows_ds_against_sqlite(sample, tmp_path, monkeypatch):
    dg = pytest.importorskip("dagster")
    for schema, ddl in (("raw", "create table orders(order_date text, amount real);insert into orders values ('2024-01-04', 10), ('2024-01-04', 5), ('2024-01-05', 99);"),
                        ("mart", "create table daily_orders(order_date text, n integer, revenue real);")):
        sqlite3.connect(tmp_path / f"{schema}.db").executescript(ddl)
    mod = importlib.import_module("acme.defs.warehouse_daily.warehouse_daily_steps")
    shell = []
    monkeypatch.setattr(mod, "run_shell", lambda context, command, **kw: shell.append(command))       # the export script and the curl call are recorded, not run
    sql = _RecordingSql(tmp_path)
    assets = [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]
    assert len(assets) == 4
    tags = {"airflow/logical_date": "2024-01-04T06:00:00+00:00", "airflow/data_interval_end": "2024-01-05T06:00:00+00:00"}        # what airflow_schedule tags the 2024-01-05 06:00 tick with
    res = dg.materialize(assets, resources={"warehouse__sql": sql}, tags=tags, instance=dg.DagsterInstance.ephemeral())
    assert res.success
    assert "WHERE order_date = '2024-01-04'" in sql.seen[0] and sql.seen[1] == "VACUUM ANALYZE mart.daily_orders;"
    assert sqlite3.connect(tmp_path / "mart.db").execute("select * from daily_orders").fetchall() == [("2024-01-04", 2, 15.0)]
    assert shell == ["scripts/export.sh 20240104", 'curl -s -X POST "$SLACK_URL" -d "{"text": "done 2024-01-04"}"']


def test_dbt_nightly_materializes_a_partition_and_its_schedule_targets_airflows_ds(sample, monkeypatch, tmp_path):
    dg = pytest.importorskip("dagster")
    proj, rep, _ = sample
    mod = importlib.import_module("acme.defs.dbt_nightly.dbt_nightly_steps")

    class Dbt:
        def __init__(self):
            self.calls = []

        def run(self, **kw):
            self.calls.append(kw)
            return {"returncode": 0}

    class Smtp:
        def __init__(self):
            self.sent = []

        def send_email(self, **kw):
            self.sent.append(kw)

    dbt, smtp = Dbt(), Smtp()
    assets = [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]
    res = dg.materialize(assets, partition_key="2024-01-04", resources={"acme_1bfe21__dbt": dbt, "smtp_default__smtp": smtp}, instance=dg.DagsterInstance.ephemeral())
    assert res.success
    assert [c["command"] for c in dbt.calls] == ["deps", "run", "test"] and dbt.calls[1] == {"command": "run", "select": "tag:nightly", "target": "prod"}
    assert smtp.sent[0]["subject"] == "dbt nightly 2024-01-04"                         # `{{ ds }}` is the partition key
    # the schedule component (whole code location, placeholders for every variable it reads): the 2024-01-05 02:00 tick runs partition 2024-01-04, Airflow 2's ds for that tick
    (tmp_path / "r.json").write_text(json.dumps(rep))
    import safe_validate as SV
    for k in SV.validation_env(proj, tmp_path / "r.json")[2]:
        monkeypatch.setenv(k, SV.placeholder(k))
    for lib in ("dagster_aws", "dagster_gcp", "dagster_k8s"):
        pytest.importorskip(lib)
    defs = importlib.import_module("acme.definitions").defs()
    import datetime as dt
    sched = defs.resolve_schedule_def("dbt_nightly_schedule")
    with dg.build_schedule_context(scheduled_execution_time=dt.datetime(2024, 1, 5, 2, 0, tzinfo=dt.timezone.utc)) as ctx:
        reqs = sched.evaluate_tick(ctx).run_requests
    assert [r.partition_key for r in reqs] == ["2024-01-04"]


def test_ds_partition_plan_rules():
    def dag(tasks, cron="0 6 * * *", kind="cron_data_interval", tz="UTC", dag_id="d"):
        return {"dag_id": dag_id, "start_date": "2024-02-01 00:00:00+00:00", "tasks": tasks}, {"schedule": cron, "schedule_kind": kind, "timezone": tz}

    def bash(tid, cmd):
        return {"task_id": tid, "type": "BashOperator", "template_fields": {"bash_command": cmd}}
    p, why = C.ds_partition_plan(*dag([bash("a", "echo {{ ds }}"), bash("b", "echo {{ ds_nodash }}")]))
    assert p["var"] == "ds" and p["attrs"] == {"partition_type": "daily", "partition_start": "2024-02-01", "partition_end_offset": 0, "partition_timezone": "UTC"} and (p["hour"], p["minute"]) == (6, 0)
    p, _ = C.ds_partition_plan(*dag([bash("a", "x {{ ds_nodash }}")], kind="cron_trigger"))
    assert p["var"] == "ds_nodash" and p["attrs"]["partition_cron_fmt"] == "%Y%m%d" and p["attrs"]["partition_start"] == "20240201" and p["end_offset"] == 1     # Airflow 3: the day of the tick
    for args, needle in (((dag([bash("a", "echo {{ ts }}")])), "not ds or ds_nodash"), (dag([bash("a", "echo {{ ds }}")], cron="0 * * * *"), "once a day"),
                         (dag([bash("a", "echo {{ ds }}")], tz="America/New_York"), "timezone"), (dag([bash("a", "echo 1")]), "no task uses ds"),
                         (dag([bash("a", "{% if x %}{{ ds }}{% endif %}")]), "not ds or ds_nodash")):
        p, why = C.ds_partition_plan(*args)
        assert p is None and needle in why, (needle, why)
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
    (tmp / "dags" / "d.py").write_text(DS_DAGS.replace("OUT", out.as_posix()))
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
    text = (proj / "src" / "dspkg" / "defs" / "daily_export" / "components" / "defs.yaml").read_text()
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
    assert res.success and (out / "dump.txt").read_text().strip() == "2024-03-01"


def test_trigger_dag_run_is_a_trigger_job_component_that_runs_the_target(ds_proj):
    dg = pytest.importorskip("dagster")
    proj, rep, out = ds_proj
    assert rep["dags"]["kick"]["component_tasks"] == ["go"] and "TriggerJobAssetComponent" in rep["dags"]["kick"]["component_types"]
    assert rep["dags"]["target"]["ds_partition"] is None                      # nothing templated; and a trigger target is never partitioned
    if os.name == "nt" or not Path("/bin/bash").exists():
        pytest.skip("the target's ShellCommandAssetComponent runs /bin/bash")
    defs = importlib.import_module("dspkg.definitions").defs()
    res = defs.resolve_job_def("kick").execute_in_process(instance=dg.DagsterInstance.ephemeral())
    assert res.success and (out / "target.txt").read_text().strip() == "target"


def test_a_trigger_without_a_definitions_module_stays_a_python_step(tmp_path):
    pytest.importorskip("dagster_community_components")
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "d.py").write_text(DS_DAGS.replace("OUT", tmp_path.as_posix()))
    ir = tmp_path / "ir.json"
    assert subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(ir)], capture_output=True, text=True).returncode == 0
    out = tmp_path / "p" / "k" / "defs"
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--output", "components", "--out-dir", str(out), "--report", str(tmp_path / "r.json")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    kick = json.loads((tmp_path / "r.json").read_text())["dags"]["kick"]
    assert kick["output"] == "python" and "definitions.py does not exist" in kick["output_reason"]
    assert (out / "kick" / "kick.py").exists()


def test_nest_relative_imports():
    assert C.nest_relative_imports("from ..runtime import *\nfrom .x import y\n    from ..a.b import c\nimport os\n") == "from ...runtime import *\nfrom ..x import y\n    from ...a.b import c\nimport os\n"
