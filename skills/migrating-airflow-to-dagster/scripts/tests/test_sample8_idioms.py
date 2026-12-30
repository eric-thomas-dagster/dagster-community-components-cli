"""What a run of the converter on a user's 8-DAG sample showed, fixed:

* an hourly DAG whose templates read only the run's dates becomes hourly partitions (ts / logical_date are exact), not ds read from the schedule tick
* a template_vars component never reads ds from the tick under Airflow 2's data interval: without an exact partition the task is a Python step (Airflow's logical date as run tags)
* a DAG another DAG triggers keeps its daily partitions when the triggering DAG is itself daily-partitioned (the trigger starts the same day's partition)
* a chain of `dbt` shell tasks over a project the converter can read becomes ONE DbtProjectComponent (`--dbt-project`)
* depends_on_past on a catchup partition is a self-dependency on the previous partition, checked when the step runs
* a virtualenv task runs in its own uv environment through Pipes; its requirements no longer join the whole project
* per-task "not run against your systems" notes are one note per DAG; a branch DAG is not called "mapped tasks"
"""
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))


def convert(tmp: Path, dags: dict[str, str], *extra: str, output: str = "components") -> tuple[dict, Path]:
    (tmp / "dags").mkdir(parents=True, exist_ok=True)
    for name, src in dags.items():
        (tmp / "dags" / name).write_text(textwrap.dedent(src), encoding="utf-8")
    ir = tmp / "ir.json"
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(tmp / "dags"), "--out", str(ir)], check=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = tmp / "pkg" / "defs"
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--output", output, "--out-dir", str(out), "--report", str(tmp / "report.json"),
                        "--no-smoke-import", *extra], capture_output=True, text=True, env={**__import__("os").environ, "MIGRATION_STATUS": "off"}, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads((tmp / "report.json").read_text(encoding="utf-8")), out


HOURLY = '''
from datetime import datetime
from airflow import DAG
from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
with DAG("hourly_dag", start_date=datetime(2024, 1, 1), schedule="@hourly", catchup=False) as dag:
    a = SQLExecuteQueryOperator(task_id="load", conn_id="wh", sql="INSERT INTO t SELECT '{{ ts }}', '{{ ds }}'")
    b = SQLExecuteQueryOperator(task_id="hour", conn_id="wh", sql="SELECT '{{ logical_date.strftime(\\"%H\\") }}'")
    a >> b
'''


def test_an_hourly_dag_reading_the_run_dates_is_hourly_partitions(tmp_path):
    rep, out = convert(tmp_path, {"h.py": HOURLY})
    d = rep["dags"]["hourly_dag"]
    assert d["ds_partition"]["partition_cron_schedule"] == "0 * * * *" and d["ds_partition"]["partition_cron_fmt"] == "%Y-%m-%d-%H:%M", d.get("ds_partition_reason")
    assert set(d["component_tasks"]) == {"load", "hour"}, d["python_tasks"]
    y = (out / "hourly_dag" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert "'{ts}'" in y and "{logical_date:%H}" in y and 'partition_type: "cron"' in y


WEEKDAYS = '''
from datetime import datetime
import pendulum
from airflow import DAG
from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
with DAG("ny_dag", start_date=pendulum.datetime(2024, 1, 1), schedule="30 4 * * 1-5", catchup=False) as dag:
    SQLExecuteQueryOperator(task_id="load", conn_id="wh", sql="DELETE FROM t WHERE d = '{{ ds }}'")
'''


def test_an_unpartitioned_template_component_reads_airflow_2s_interval_from_the_schedule_tags(tmp_path):
    rep, out = convert(tmp_path, {"n.py": WEEKDAYS})
    d = rep["dags"]["ny_dag"]
    assert not d.get("ds_partition") and "load" in d["component_tasks"], d["python_tasks"]
    y = (out / "ny_dag" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert 'tags: {"template_vars/interval_cron": "30 4 * * 1-5", "template_vars/interval_timezone": "UTC"}' in y      # 0.10.232: ds = the previous tick
    assert any("interval_cron" in c["reason"] and "Airflow 2's data interval" in c["reason"] for c in d["caveats"])


DOP_SQL = '''
from datetime import datetime
from airflow import DAG
from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
with DAG("dop_sql", start_date=datetime(2024, 1, 1), schedule="0 6 * * *", catchup=False, default_args={"depends_on_past": True}) as dag:
    SQLExecuteQueryOperator(task_id="load", conn_id="wh", sql="INSERT INTO t SELECT * FROM s WHERE d = '{{ ds }}'")
'''


def test_depends_on_past_on_a_partitioned_component_is_its_depends_on_past_field(tmp_path):
    rep, out = convert(tmp_path, {"d.py": DOP_SQL})
    d = rep["dags"]["dop_sql"]
    assert d["component_tasks"] == ["load"], d["python_tasks"]
    y = (out / "dop_sql" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert "depends_on_past: true" in y and 'partition_type: "daily"' in y
    assert any("Report materialization" in c["reason"] for c in d["caveats"])


DOP_MORE = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.email import EmailOperator
from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
with DAG("dop_more", start_date=datetime(2024, 1, 1), schedule="0 6 * * *", catchup=False, default_args={"depends_on_past": True}) as dag:
    load = SQLExecuteQueryOperator(task_id="load", conn_id="wh", sql="INSERT INTO t SELECT * FROM s WHERE d = '{{ ds }}'")
    mail = EmailOperator(task_id="mail", to="ops@example.com", subject="loaded {{ ds }}", html_content="done")
    load >> mail
'''


def test_depends_on_past_reaches_the_components_registry_0_10_233_added(tmp_path):
    """0.10.233: email / spark-submit / Hive / trigger components carry depends_on_past too."""
    rep, out = convert(tmp_path, {"d.py": DOP_MORE})
    d = rep["dags"]["dop_more"]
    assert set(d["component_tasks"]) == {"load", "mail"}, d["python_tasks"]
    y = (out / "dop_more" / "components" / "defs.yaml").read_text(encoding="utf-8")
    mail_doc = next(doc for doc in y.split("---") if "EmailSendAssetComponent" in doc)
    assert "depends_on_past: true" in mail_doc


UV_COMP = '''
from datetime import datetime
from airflow.decorators import dag, task

@dag(schedule="@daily", start_date=datetime(2024, 1, 1), catchup=False)
def uv_dag():
    @task.virtualenv(requirements=["six==1.16.0"], system_site_packages=False)
    def make(n: int) -> list:
        return list(range(n))

    @task.virtualenv(requirements=["six==1.16.0"], system_site_packages=False)
    def size(rows: list, scale: int = 1) -> dict:
        import six
        return {"n": len(rows) * scale, "six": six.__version__}
    size(make(3), scale=2)

uv_dag()
'''


def test_virtualenv_tasks_are_pipes_python_asset_components_passing_whole_values(tmp_path):
    rep, out = convert(tmp_path, {"u.py": UV_COMP})
    d = rep["dags"]["uv_dag"]
    assert set(d["component_tasks"]) == {"make", "size"}, d.get("output_reason")
    y = (out / "uv_dag" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert "PipesPythonAssetComponent" in y and 'upstream_asset_keys: ["uv_dag__make"]' in y and '{"input": "uv_dag__make"}' in y and '"scale": {"literal": 2}' in y
    script = (out.parent / "uv_scripts" / "uv_dag__size.py").read_text(encoding="utf-8")
    assert "pipes.report_custom_message(result)" in script and "def size(" in script
    compile(script, "s.py", "exec")
    assert "mode: \"uv\"" in y and "value_from_custom_message: true" in y


def test_a_virtualenv_task_keeps_its_retries_and_timeout(tmp_path):
    src = UV_COMP.replace('@task.virtualenv(', '@task.virtualenv(retries=2, execution_timeout=timedelta(minutes=5), ').replace("from datetime import datetime", "from datetime import datetime, timedelta")
    rep, out = convert(tmp_path, {"u.py": src})
    assert set(rep["dags"]["uv_dag"]["component_tasks"]) == {"make", "size"}, rep["dags"]["uv_dag"].get("output_reason")
    y = (out / "uv_dag" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert "timeout_seconds: 300" in y and "retry_policy_max_retries: 2" in y


TRIGGER = {
    "src.py": '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator
with DAG("src_dag", start_date=datetime(2024, 1, 1), schedule="0 2 * * *", catchup=False) as dag:
    BashOperator(task_id="work", bash_command="echo {{ ds }}") >> TriggerDagRunOperator(task_id="go", trigger_dag_id="tgt_dag")
''',
    "tgt.py": '''
from datetime import datetime
from airflow import DAG
from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
with DAG("tgt_dag", start_date=datetime(2024, 1, 1), schedule="0 6 * * *", catchup=False) as dag:
    SQLExecuteQueryOperator(task_id="load", conn_id="wh", sql="INSERT INTO t SELECT * FROM s WHERE d = '{{ ds }}'")
'''}


def test_a_trigger_target_keeps_daily_partitions_when_its_trigger_is_partitioned(tmp_path):
    rep, out = convert(tmp_path, TRIGGER, "--scaffold")
    assert rep["dags"]["tgt_dag"]["ds_partition"] is not None, rep["dags"]["tgt_dag"].get("ds_partition_reason")
    assert rep["dags"]["src_dag"]["ds_partition"] is not None
    y = (out / "src_dag" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert "TriggerJobAssetComponent" in y and 'partition_key: "{ds}"' in y


DBT = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator
with DAG("dbt_dag", start_date=datetime(2024, 1, 1), schedule="0 2 * * *", catchup=False) as dag:
    d = BashOperator(task_id="deps", bash_command="cd /opt/dbt/acme && dbt deps")
    r = BashOperator(task_id="run", bash_command="cd /opt/dbt/acme && dbt run --select tag:nightly --target prod")
    t = BashOperator(task_id="test", bash_command="cd /opt/dbt/acme && dbt test --select tag:nightly")
    after = BashOperator(task_id="after", bash_command="echo done")
    d >> r >> t >> after
'''


def _fake_dbt_project(root: Path) -> Path:
    p = root / "acme"
    (p / "target").mkdir(parents=True)
    (p / "dbt_project.yml").write_text("name: acme\nversion: '1.0'\nprofile: acme\n", encoding="utf-8")
    node = lambda n, tags, deps: {"resource_type": "model", "name": n, "tags": tags, "original_file_path": f"models/{n}.sql", "depends_on": {"nodes": deps}}
    (p / "target" / "manifest.json").write_text(json.dumps({"nodes": {
        "model.acme.stg": node("stg", ["nightly"], []), "model.acme.fct": node("fct", ["nightly"], ["model.acme.stg"]), "model.acme.other": node("other", [], [])}}), encoding="utf-8")
    return p


def test_dbt_shell_tasks_fold_into_one_dbt_project_component(tmp_path):
    proj = _fake_dbt_project(tmp_path)
    rep, out = convert(tmp_path, {"d.py": DBT}, "--dbt-project", f"/opt/dbt/acme={proj}")
    d = rep["dags"]["dbt_dag"]
    assert d["dbt_fold"]["members"] == ["deps", "run", "test"] and d["dbt_fold"]["cli"] == ["build"], d.get("dbt_fold_reason")
    y = (out / "dbt_dag_dbt" / "defs.yaml").read_text(encoding="utf-8")
    assert "type: dagster_dbt.DbtProjectComponent" in y and 'select: "tag:nightly"' in y and 'target: "prod"' in y
    comp = (out / "dbt_dag" / "components" / "defs.yaml").read_text(encoding="utf-8")
    assert 'deps: ["fct"]' in comp                                  # the task after the dbt chain depends on the leaf model
    assert set(d["folded"]) == {"deps", "run", "test"}


def test_without_the_project_the_dbt_tasks_stay_commands_and_say_how_to_fold(tmp_path):
    rep, _ = convert(tmp_path, {"d.py": DBT})
    d = rep["dags"]["dbt_dag"]
    assert "dbt_fold" not in d and "--dbt-project /opt/dbt/acme=" in d["dbt_fold_reason"]


DOP = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.python import PythonOperator

def pull():
    return 1

with DAG("inc_dag", start_date=datetime(2024, 1, 1), schedule="@daily", catchup=True, default_args={"depends_on_past": True}) as dag:
    PythonOperator(task_id="pull", python_callable=pull)
'''


def test_depends_on_past_on_catchup_partitions_is_a_dependency_on_the_previous_partition(tmp_path):
    dg = pytest.importorskip("dagster")
    pytest.importorskip("croniter")
    rep, out = convert(tmp_path, {"i.py": DOP}, "--catchup", "partitions", output="python")
    text = (out / "inc_dag.py").read_text(encoding="utf-8")
    assert "TimeWindowPartitionMapping(start_offset=-1, end_offset=-1)" in text and "af_depends_on_past_partition(context)" in text
    (tmp_path / "pkg" / "__init__.py").touch()
    sys.path.insert(0, str(tmp_path))
    import importlib
    mod = importlib.import_module("pkg.defs.inc_dag")
    assets = [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]
    inst = dg.DagsterInstance.ephemeral()
    assert not dg.materialize(assets, instance=inst, partition_key="2024-01-03", raise_on_error=False).success     # 2024-01-02 is not materialized
    assert dg.materialize(assets, instance=inst, partition_key="2024-01-01").success                              # the first partition goes ahead
    assert dg.materialize(assets, instance=inst, partition_key="2024-01-02").success


def test_catchup_ignore_suggests_partitions_for_an_incremental_dag(tmp_path):
    rep, _ = convert(tmp_path, {"i.py": DOP}, "--catchup", "ignore", output="python")
    d = rep["dags"]["inc_dag"]
    assert any("--catchup partitions" in x for x in [c["reason"] for c in d["caveats"]] + list(d.get("notes") or []))


VENV = '''
from datetime import datetime
from airflow.decorators import dag, task

@dag(schedule="@daily", start_date=datetime(2024, 1, 1), catchup=False)
def venv_dag():
    @task.virtualenv(requirements=["six==1.16.0"], system_site_packages=False)
    def size(n: int) -> dict:
        import six
        return {"n": n, "six": six.__version__}
    size(3)

venv_dag()
'''


def test_a_virtualenv_task_runs_in_its_own_uv_environment(tmp_path):
    rep, out = convert(tmp_path, {"v.py": VENV}, output="python")
    text = (out / "venv_dag.py").read_text(encoding="utf-8")
    assert "'kind': 'uv'" in text and "'six==1.16.0'" in text and "af_pipes_run(" in text
    reqs = (out.parent.parent / "converted_requirements.txt")
    assert not reqs.exists() or "six" not in reqs.read_text(encoding="utf-8")
    assert not any("NO DYNAMIC PER-STEP VIRTUALENV" in c["reason"] for c in rep["dags"]["venv_dag"]["caveats"])


def test_unverified_notes_merge_into_one_per_dag():
    import convert_ir as C
    cav = [{"task": "a", "kind": "degraded", "reason": "registry component sql_asset was run on SQLite, not your database: check it against yours"},
           {"task": "b", "kind": "degraded", "reason": "S3KeySensor: UNVERIFIED against a live S3 bucket (a recording fake client was used): ..."},
           {"task": "b", "kind": "degraded", "reason": "keep me"},
           {"task": "c", "kind": "degraded", "reason": "the resource uses ADC"},
           {"task": "c", "kind": "degraded", "reason": "registry resource x: the resource uses ADC"}]
    out = C.merge_unverified(cav)
    assert [c["reason"] for c in out if not c.get("unverified")] == ["keep me", "registry resource x: the resource uses ADC"]
    merged = [c for c in out if c.get("unverified")]
    assert len(merged) == 1 and "a (sql_asset: SQLite)" in merged[0]["reason"] and "b (S3KeySensor: S3 bucket)" in merged[0]["reason"]


BRANCH = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.python import BranchPythonOperator
from airflow.operators.bash import BashOperator
with DAG("br_dag", start_date=datetime(2024, 1, 1), schedule="@daily", catchup=False) as dag:
    b = BranchPythonOperator(task_id="pick", python_callable=lambda: "x")
    b >> [BashOperator(task_id="x", bash_command="echo x"), BashOperator(task_id="y", bash_command="echo y")]
'''


def test_a_branch_dag_is_not_reported_as_mapped_tasks(tmp_path):
    rep, _ = convert(tmp_path, {"b.py": BRANCH})
    reasons = " ".join(rep["dags"]["br_dag"]["python_tasks"].values())
    assert "mapped tasks" not in reasons and "branch" in reasons
