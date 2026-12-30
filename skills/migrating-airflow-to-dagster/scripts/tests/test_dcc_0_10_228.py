"""Adoption of dagster-community-components 0.10.228 (REGISTRY-ADOPTION-PLAN.md, `## Airflow`, rows 7-10):

7. `template_vars` on spark_submit_asset, hive_query_asset and dbt_command_asset: their templated tasks are components instead of Python steps.
8. `{name:FORMAT}` tokens and `{logical_date}`: Airflow's `{{ logical_date.strftime("%H") }}` (and `execution_date.strftime`) is `{logical_date:%H}`.
9. The partition fields on email_send_asset, dbt_command_asset, trigger_job_asset, spark_submit_asset and hive_query_asset: in a ds-partitioned DAG they share the daily partition.
10. `teradata_resource.session()`: a BTEQ script runs on one session, so volatile tables, BT / ET and SET SESSION convert.

The run tests need 0.10.228's classes and are skipped on an older registry. Services are stand-ins (a fake spark-submit / dbt process, a fake HiveServer2 cursor, a fake
teradatasql driver, a recording SMTP resource); nothing reaches a cluster, a warehouse, a mail server or the network."""
import importlib
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import bteq as BQ  # noqa: E402
import template_vars as TV  # noqa: E402
from test_provider_ops import op, ir_of  # noqa: E402
from test_registry_resources import _convert, _load, _run  # noqa: E402
from test_registry_resources_194 import _fake_module, _reason, smtp  # noqa: E402,F401  (smtp: a local SMTP server fixture)
from test_dcc_0_10_227 import _comp, _fake_teradatasql, _yaml  # noqa: E402

dg = pytest.importorskip("dagster")


def _has_228():
    try:
        return "template_vars" in importlib.import_module("dagster_community_components").SparkSubmitAssetComponent.model_fields
    except Exception:  # noqa: BLE001
        return False


needs_228 = pytest.mark.skipif(not _has_228(), reason="the installed dagster-community-components is older than 0.10.228 (spark_submit_asset has no template_vars)")


@pytest.fixture(autouse=True)
def registry_calls(monkeypatch):
    monkeypatch.setenv("AIRFLOW_MIGRATION_SERVICE_CALLS", "registry")


def ir(*tasks, kind="cron_trigger", cron="0 6 * * *", tz="UTC"):
    out = ir_of(*tasks, kind=kind)
    out["dags"][0]["timetable"].update(cron=cron, timezone=tz)
    out["dags"][0]["start_date"] = "2024-01-01 00:00:00+00:00"
    return out


def _assets(defs, key=None):
    return [a for a in defs.assets if hasattr(a, "keys") and (key is None or dg.AssetKey(key) in a.keys)]


# ---- row 8: strftime formats --------------------------------------------------------------------------------------------------------------------------------------
def test_strftime_on_a_datetime_name_is_a_format_token_and_everything_else_is_still_refused():
    assert TV.rewrite('hr={{ logical_date.strftime("%H") }}/d={{ ds }}', TV.ALL_NAMES) == ("hr={logical_date:%H}/d={ds}", {"logical_date", "ds"})
    assert TV.rewrite("{{ execution_date.strftime('%Y/%m/%d') }}", TV.ALL_NAMES) == ("{logical_date:%Y/%m/%d}", {"logical_date"})     # Airflow 2's deprecated alias
    assert TV.rewrite("{{ data_interval_end.strftime('%Y%m%d%H') }} {{ logical_date }}", TV.ALL_NAMES) == ("{data_interval_end:%Y%m%d%H} {logical_date}", {"data_interval_end", "logical_date"})
    for refused in ('{{ ds.strftime("%H") }}', '{{ logical_date.strftime("%H") | upper }}', '{{ logical_date.in_timezone("UTC").strftime("%H") }}', "{{ macros.ds_add(ds, 1) }}"):
        assert TV.rewrite(refused, TV.ALL_NAMES) is None, refused
    assert TV.rewrite('{{ logical_date.strftime("%H") }}', TV.allowed_names("0 6 * * *", "cron_data_interval", True)) is None        # partitioned: the window starts at midnight
    assert TV.rewrite("{ts:%H} {{ ds }}", TV.ALL_NAMES) is None                                   # a format token already in the text would be rendered too


# ---- row 7: template_vars on spark / hive / dbt -----------------------------------------------------------------------------------------------------------------
@needs_228
def test_a_templated_spark_submit_is_a_spark_submit_asset_that_renders_ds_at_run_time(tmp_path, monkeypatch):
    t = op("st", "SparkSubmitOperator", args={"application": "/jobs/app.py", "conn_id": "spark_main", "application_args": ["--day", "{{ ds }}", "--hour", "{{ logical_date.strftime('%H') }}"],
                                              "name": "sess_{{ ds_nodash }}"}, tf={"application_args": ["--day", "{{ ds }}"], "name": "sess_{{ ds_nodash }}"})
    rep = _convert(tmp_path, ir(t, kind="cron_trigger", cron="0 * * * *"), "pkgsp8")["dags"]["d1"]
    assert rep["component_tasks"] == ["st"], rep["python_tasks"]
    y = _yaml(tmp_path, "pkgsp8")
    assert "SparkSubmitAssetComponent" in y and "template_vars: true" in y and '"{logical_date:%H}"' in y and "{{ ds" not in y
    mod = _comp("infrastructure.spark_submit_asset")
    seen = []
    monkeypatch.setattr(mod, "_run_subprocess", lambda cmd, cwd, env, timeout, log: seen.append(cmd) or {"exit_code": 0, "lines": [], "timed_out": False})
    monkeypatch.setenv("SPARK_MAIN_MASTER", "local[1]")
    defs = _load(tmp_path, "pkgsp8")
    assert dg.materialize(_assets(defs), resources=defs.resources, tags={"dagster/scheduled_execution_time": "2024-03-02T07:00:00+00:00"}).success
    assert seen[0][-5:] == ["/jobs/app.py", "--day", "2024-03-02", "--hour", "07"] and seen[0][seen[0].index("--name") + 1] == "sess_20240302"


@needs_228
def test_a_templated_hive_query_renders_ds_before_hives_own_variables(tmp_path, monkeypatch):
    hql = "insert overwrite table t partition (dt='{{ ds }}', hr='{{ execution_date.strftime(\"%H\") }}') select 1;"
    t = op("h", "HiveOperator", args={"hql": hql, "hive_cli_conn_id": "hive_main"}, tf={"hql": hql})
    rep = _convert(tmp_path, ir(t, kind="cron_trigger", cron="0 * * * *"), "pkghv8")["dags"]["d1"]
    assert rep["component_tasks"] == ["h"], rep["python_tasks"]
    y = _yaml(tmp_path, "pkghv8")
    assert "HiveQueryAssetComponent" in y and "template_vars: true" in y and "{logical_date:%H}" in y
    ran = []

    class Cur:
        description = None

        def execute(self, s):
            ran.append(s.strip())

        def close(self):
            pass

    class Conn:
        def __init__(self, **kw):
            pass

        def cursor(self):
            return Cur()

        def close(self):
            pass
    _fake_module(monkeypatch, "pyhive.hive", Connection=Conn)
    sys.modules["pyhive"].hive = sys.modules["pyhive.hive"]
    monkeypatch.setenv("HIVE_MAIN_HOST", "hs2.local")
    defs = _load(tmp_path, "pkghv8")
    assert dg.materialize(_assets(defs), resources=defs.resources, tags={"dagster/scheduled_execution_time": "2024-03-02T07:00:00+00:00"}).success
    assert ran == ["insert overwrite table t partition (dt='2024-03-02', hr='07') select 1"], ran


@needs_228
def test_a_dbt_command_with_templated_vars_is_a_dbt_command_asset(tmp_path, monkeypatch):
    var = op("dbt_var", "BashOperator", tf={"bash_command": "dbt run --project-dir /opt/dbt/p --vars '{\"day\": \"{{ ds }}\"}' --select tag:daily"})
    rep = _convert(tmp_path, ir(var, kind="cron_trigger", cron="0 * * * *"), "pkgdbt8")["dags"]["d1"]
    assert rep["component_tasks"] == ["dbt_var"], rep["python_tasks"]
    y = _yaml(tmp_path, "pkgdbt8")
    assert "DbtCommandAssetComponent" in y and "template_vars: true" in y and "{ds}" in y
    mod = _comp("infrastructure.dbt_command_asset")
    seen = []
    monkeypatch.setattr(mod, "run_dbt_process", lambda cmd, **kw: seen.append(cmd) or {"exit_code": 0, "stdout": "", "lines": [], "stderr": "", "timed_out": False})
    defs = _load(tmp_path, "pkgdbt8")
    assert dg.materialize(_assets(defs), resources=defs.resources, tags={"dagster/scheduled_execution_time": "2024-03-02T06:00:00+00:00"}).success
    cmd = seen[0]
    assert json.loads(cmd[cmd.index("--vars") + 1]) == {"day": "2024-03-02"}


def test_a_dbt_command_with_a_templated_project_dir_is_not_a_dbt_command_asset(tmp_path):
    t = op("dbt_p", "BashOperator", tf={"bash_command": "dbt run --project-dir /opt/{{ ds }}/p"})
    _convert(tmp_path, ir(t, kind="cron_trigger", cron="0 * * * *"), "pkgdbt9")
    y = _yaml(tmp_path, "pkgdbt9")
    assert "DbtCommandAssetComponent" not in y and "{{ ds" not in y                    # the shell command runs it, with template_vars


# ---- row 9: partition fields --------------------------------------------------------------------------------------------------------------------------------------
@needs_228
def test_a_templated_email_in_a_ds_partitioned_dag_is_a_partitioned_email_send_asset(tmp_path, monkeypatch, smtp):
    sh = op("sh", "BashOperator", tf={"bash_command": "echo {{ ds }}"})
    mail = op("m", "EmailOperator", up=["sh"], args={"to": "ops@example.com", "subject": "loaded {{ ds }}", "html_content": "<p>{{ ds_nodash }}</p>", "conn_id": "smtp_main"},
              tf={"subject": "loaded {{ ds }}", "html_content": "<p>{{ ds_nodash }}</p>"})
    rep = _convert(tmp_path, ir(sh, mail, kind="cron_data_interval", cron="0 6 * * *"), "pkgem8")["dags"]["d1"]
    assert rep["ds_partition"]["partition_type"] == "daily" and set(rep["component_tasks"]) == {"sh", "m"}, rep["python_tasks"]
    y = _yaml(tmp_path, "pkgem8")
    em = next(d for d in y.split("---") if "EmailSendAssetComponent" in d)
    assert "template_vars: true" in em and 'partition_type: "daily"' in em and "{ds}" in em
    for k, v in (("SMTP_MAIN_HOST", "127.0.0.1"), ("SMTP_MAIN_PORT", str(smtp.port)), ("SMTP_MAIN_FROM", "etl@example.com")):
        monkeypatch.setenv(k, v)
    res_yaml = tmp_path / "pkgem8" / "defs" / "registry_resources" / "defs.yaml"
    res_yaml.write_text(res_yaml.read_text(encoding="utf-8") + "  use_tls: false\n", encoding="utf-8")                  # a plain local relay, no login
    defs = _load(tmp_path, "pkgem8")
    assert defs.resolve_job_def("d1").partitions_def is not None                          # one partitioned job: every asset, the email included, has the daily partitions
    assert dg.materialize(_assets(defs, "d1__m"), resources=defs.resources, partition_key="2024-03-02").success
    msg = smtp.got[-1]["data"]
    assert "Subject: loaded 2024-03-02" in msg and "20240302" in msg


# ---- row 10: one Teradata session ---------------------------------------------------------------------------------------------------------------------------------
SESSION_SCRIPT = """.LOGON td/etl,S3cretPw
DATABASE edw_stage;
CREATE VOLATILE TABLE v AS (SELECT id FROM src_t) WITH DATA ON COMMIT PRESERVE ROWS;
.IF ERRORCODE <> 0 THEN .QUIT 8
INSERT INTO stage_t SELECT id FROM v;
.IF ACTIVITYCOUNT = 0 THEN .QUIT 4
.LOGOFF
.QUIT 0
"""


def test_bteq_program_accepts_a_script_that_needs_one_session_and_says_so():
    prog, why = BQ.bteq_program(SESSION_SCRIPT)
    assert why is None and prog["session"] is True and prog["statements"] == 3
    assert BQ.bteq_program("select 1;\n.IF ERRORCODE <> 0 THEN .QUIT 8\n")[0]["session"] is False


@needs_228
def test_a_bteq_script_with_a_volatile_table_runs_on_one_teradata_session(tmp_path, monkeypatch):
    t = op("bt", "BteqOperator", args={"bteq": SESSION_SCRIPT, "ttu_conn_id": "td_main"}, tf={"bteq": SESSION_SCRIPT})
    rep = _convert(tmp_path, ir(t), "pkgtd8")["dags"]["d1"]
    assert rep["output"] == "components" and rep["registry_resources"] == ["td_main__teradata"]
    assert _reason(rep, "one Teradata session") and _reason(rep, "volatile tables")
    assert "S3cretPw" not in "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "pkgtd8").rglob("*") if p.is_file() and p.suffix in (".py", ".yaml")) + json.dumps(rep)
    for k, v in (("TD_MAIN_HOST", "td.local"), ("TD_MAIN_USER", "etl"), ("TD_MAIN_PASSWORD", "pw-from-env")):
        monkeypatch.setenv(k, v)
    seen = _fake_teradatasql(monkeypatch, rows=3)
    _run(_load(tmp_path, "pkgtd8"))
    assert len(seen["connect"]) == 1                                   # one session for the whole script, as BTEQ
    assert [s.rstrip(";").split()[0].upper() for s in seen["sql"]] == ["DATABASE", "CREATE", "INSERT"]
