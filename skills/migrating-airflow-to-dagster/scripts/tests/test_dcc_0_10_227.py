"""Adoption of dagster-community-components 0.10.227 (REGISTRY-ADOPTION-PLAN.md, `## Airflow`, rows 1-5). One section per row:

1. `teradata_resource`: a BTEQ script with `.IF ERRORCODE` / `.IF ACTIVITYCOUNT` control flow runs on `execute` -> (ERRORCODE, ACTIVITYCOUNT) instead of staying a stub.
2. `dataproc_resource.ephemeral_cluster(keep_preexisting=False)`: a create -> one job -> delete lifecycle folds into one `with` block; the cluster is deleted on success, on a failed job and
   after a failed create.
3. `soda_check` `fail_on_warn`: written instead of `severity_override: ERROR` for a checks file with `warn:`.
4. `template_vars`: Airflow `{{ ds }}`-style templates are written as single-brace `{ds}` tokens for sql_asset, shell_command_asset, email_send_asset and trigger_job_asset; nothing with `{{`
   (other than Dagster's own `{{ env.X }}`) is ever written to YAML, and a template with no exact token keeps the task a Python step. The sample corpus is in test_components_layout.py.
5. `dbt_command_asset`, `spark_submit_asset`, `hive_query_asset`.

Everything runs against the installed 0.10.227 wheel with stand-ins for the services (a fake teradatasql driver, recording google-cloud clients, a fake HiveServer2 cursor, a fake
spark-submit / dbt process). Nothing reaches a Teradata system, a cluster or the network."""
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import bteq as BQ  # noqa: E402
import convert_ir as C  # noqa: E402
import registry_map as RM  # noqa: E402
import template_vars as TV  # noqa: E402
from test_provider_ops import op, ir_of  # noqa: E402
from test_registry_resources import _convert, _load, _run, fake_google_api_core  # noqa: E402
from test_registry_resources_194 import _fake_module, _mod, _reason, _steps  # noqa: E402
from test_elision import lifecycle, _fakes  # noqa: E402

dg = pytest.importorskip("dagster")


@pytest.fixture(autouse=True)
def reg227(monkeypatch):
    """The installed registry must be 0.10.227 or later (the fields these tests write were read from that wheel); conversions use registry service calls."""
    import importlib.metadata as md
    try:
        v = tuple(int(x) for x in md.version("dagster-community-components").split(".")[:3])
    except Exception:  # noqa: BLE001
        pytest.skip("dagster-community-components is not installed")
    if v < (0, 10, 227):
        pytest.skip(f"dagster-community-components {v} is older than 0.10.227")
    monkeypatch.setenv("AIRFLOW_MIGRATION_SERVICE_CALLS", "registry")


def _yaml(tmp_path, pkg, dag="d1"):
    return (tmp_path / pkg / "defs" / dag / "components" / "defs.yaml").read_text(encoding="utf-8")


def _comp(mod_path):
    return importlib.import_module(f"dagster_community_components.assets.{mod_path}.component")


def test_the_pin_and_the_verified_release_are_0_10_229():
    assert RM.VERIFIED_IN == "0.10.328"
    assert '"dagster-community-components>=0.10.328"' in Path(C.__file__).read_text(encoding="utf-8")


# ---- row 4: template_vars ---------------------------------------------------------------------------------------------------------------------------------------
def test_rewrite_turns_each_allowed_name_into_a_single_brace_token_and_refuses_everything_else():
    assert TV.rewrite("WHERE d = '{{ ds }}' AND h = '{{ts_nodash}}'", TV.ALL_NAMES) == ("WHERE d = '{ds}' AND h = '{ts_nodash}'", {"ds", "ts_nodash"})
    assert TV.rewrite({"a": ["x {{ ds }}"], "b": 1}, TV.ALL_NAMES) == ({"a": ["x {ds}"], "b": 1}, {"ds"})
    assert TV.rewrite("no template", TV.ALL_NAMES) == ("no template", set())
    for refused in ('{{ ds.strftime("%H") }}', "{{ ds | upper }}",            # ds is a string in Airflow (0.10.228's `{logical_date:%H}`: test_dcc_0_10_228.py) "{% if x %}y{% endif %}", "{# c #} {{ ds }}", "{{ macros.ds_add(ds, 1) }}", "{{ params.x }}",
                    "{ds} and {{ ds }}",             # a single-brace registry token already in the text would be substituted too
                    "{run_id}"):
        assert TV.rewrite(refused, TV.ALL_NAMES) is None, refused
    assert TV.rewrite({"{{ ds }}": 1}, TV.ALL_NAMES) is None                                   # a templated key
    assert TV.rewrite("{{ prev_ds }}", {"ds", "ds_nodash"}) is None                              # partitioned: only the partition's day
    assert TV.rewrite("${HOME} {{ ds }}", TV.ALL_NAMES) == ("${HOME} {ds}", {"ds"})                # `${name}` is never touched by the registry


def test_allowed_names_follow_the_partition_and_the_schedule():
    assert TV.allowed_names("0 6 * * *", "cron_data_interval", True) == {"ds", "ds_nodash"}
    daily = TV.allowed_names("0 6 * * *", "cron_data_interval", False)
    assert {"prev_ds", "next_ds", "ts", "data_interval_start"} <= daily
    hourly = TV.allowed_names("0 * * * *", "cron_data_interval", False)
    assert "prev_ds" not in hourly and "next_ds" not in hourly and "ts" in hourly                  # the registry's prev/next are calendar days, Airflow's are the previous/next run


def test_the_semantic_difference_is_reported():
    c = TV.unpartitioned_caveat({"ds"}, "0 6 * * *", "cron_data_interval")
    assert "schedule tick" in c and "NOT Airflow 2's data interval" in c
    assert "data_interval_start equal to data_interval_end" in TV.unpartitioned_caveat({"data_interval_start"}, "0 6 * * *", "cron_trigger")


def test_the_yaml_check_finds_every_template_dagster_would_render_but_env():
    assert TV.yaml_jinja_leaks('a: "{{ env.X }}"\nb: "{ds}"\nc: "${Y}"\n') == []
    for bad in ('a: "{{ ds }}"', 'a: "{% if x %}"', 'a: "{# c #}"', 'a: "{{ env.X }} {{ ds }}"', 'a: "{{env.X | default(1)}}"'):
        assert TV.yaml_jinja_leaks(bad), bad
    C.check_yaml_templates("ok.yaml", 'a: "{{ env.X }}"')
    with pytest.raises(C.TemplateLeak, match="Dagster would render"):
        C.check_yaml_templates("d1/components/defs.yaml", 'command: "echo {{ ds }}"')


def _ds_shell(cmd="echo {{ ds }}"):
    return op("sh", "BashOperator", tf={"bash_command": cmd})


def test_a_templated_shell_command_is_a_template_vars_component_and_a_leak_keeps_the_dag_python(tmp_path, monkeypatch):
    rep = _convert(tmp_path, ir_of(_ds_shell("echo {{ ds }} {{ ts }}"), kind="cron_data_interval"), "pkgtv1")["dags"]["d1"]
    assert rep["output"] == "components" and rep["component_tasks"] == ["sh"]
    y = _yaml(tmp_path, "pkgtv1")
    assert 'command: "echo {ds} {ts}"' in y and "template_vars: true" in y and "{{" not in y
    assert _reason(rep, "template_vars: true")
    # The check is the last line of defence: with the rewrite disabled the document would hold `{{ ds }}`, and the DAG stays Python instead of being written.
    monkeypatch.setattr(TV, "rewrite", lambda value, allowed: (value, set()))
    monkeypatch.setattr(C, "TV", TV)
    out = tmp_path / "leak"
    (out / "pkgtv2" / "defs").mkdir(parents=True)
    (out / "ir.json").write_text(json.dumps(ir_of(_ds_shell(), kind="cron_data_interval")), encoding="utf-8")
    assert C.main([str(out / "ir.json"), "--output", "components", "--out-dir", str(out / "pkgtv2" / "defs"), "--report", str(out / "r.json")]) == 0
    r2 = json.loads((out / "r.json").read_text(encoding="utf-8"))["dags"]["d1"]
    assert r2["output"] == "python" and "Dagster would render" in r2["output_reason"]
    assert not list((out / "pkgtv2" / "defs").rglob("*.yaml")) or all(not TV.yaml_jinja_leaks(p.read_text(encoding="utf-8")) for p in (out / "pkgtv2" / "defs").rglob("*.yaml"))


def test_a_template_with_no_token_keeps_the_task_a_python_step_with_the_reason(tmp_path):
    t = _ds_shell('echo {{ macros.ds_add(ds, 1) }}')
    rep = _convert(tmp_path, ir_of(t, op("b", "BashOperator", up=["sh"], tf={"bash_command": "echo plain"}), kind="cron_data_interval"), "pkgtv3")["dags"]["d1"]
    assert rep["component_tasks"] == ["b"] and "sh" in rep["python_tasks"]
    assert "macros.ds_add" in rep["python_tasks"]["sh"]
    assert "{{" not in _yaml(tmp_path, "pkgtv3")


def test_a_templated_sql_query_is_a_sql_asset_that_renders_ds_at_run_time(tmp_path, monkeypatch):
    sql = "insert into t select '{{ ds }}', '{{ ds_nodash }}';"
    t = op("q", "SQLExecuteQueryOperator", args={"conn_id": "wh", "sql": sql}, tf={"sql": sql})
    rep = _convert(tmp_path, ir_of(t, kind="cron_data_interval"), "pkgtv4")["dags"]["d1"]
    assert rep["component_tasks"] == ["q"] and "SqlAssetComponent" in rep["component_types"], rep
    y = _yaml(tmp_path, "pkgtv4")
    assert "'{ds}', '{ds_nodash}'" in y and "template_vars: true" in y and 'connection_string_env_var: "WH_URL"' in y
    import sqlite3
    db = tmp_path / "w.db"
    sqlite3.connect(db).executescript("create table t(a text, b text);")
    monkeypatch.setenv("WH_URL", f"sqlite:///{db.as_posix()}")
    defs = _load(tmp_path, "pkgtv4")
    res = dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources, tags={"dagster/scheduled_execution_time": "2024-03-02T06:00:00+00:00"})
    assert res.success and sqlite3.connect(db).execute("select * from t").fetchall() == [("2024-03-02", "20240302")]


def test_a_templated_trigger_conf_is_written_as_template_vars_tags(tmp_path):
    t = op("go", "TriggerDagRunOperator", args={"trigger_dag_id": "d1", "conf": {"day": "{{ ds }}"}, "wait_for_completion": False})
    ir = ir_of(t, kind="cron_data_interval")
    (tmp_path / "pkgtv5").mkdir()
    (tmp_path / "pkgtv5" / "definitions.py").write_text("", encoding="utf-8")
    _convert(tmp_path, ir, "pkgtv5")
    y = _yaml(tmp_path, "pkgtv5")
    assert "TriggerJobAssetComponent" in y and "template_vars: true" in y and '\\"day\\": \\"{ds}\\"' in y and "{{" not in y


# ---- row 5: dbt_command_asset, spark_submit_asset, hive_query_asset ----------------------------------------------------------------------------------------------
def test_dbt_shell_commands_are_dbt_command_assets_and_a_templated_one_too(tmp_path, monkeypatch):
    run = op("dbt_run", "BashOperator", tf={"bash_command": "dbt run --project-dir /opt/dbt/p --select tag:x --target prod"})
    var = op("dbt_var", "BashOperator", up=["dbt_run"], tf={"bash_command": "dbt run --project-dir /opt/dbt/p --vars '{\"day\": \"{{ ds }}\"}'"})
    rep = _convert(tmp_path, ir_of(run, var, kind="cron_data_interval"), "pkgdbt")["dags"]["d1"]
    assert rep["component_tasks"] == ["dbt_run", "dbt_var"]                              # the templated --vars: template_vars from 0.10.228 (test_dcc_0_10_228.py)
    y = _yaml(tmp_path, "pkgdbt")
    assert "DbtCommandAssetComponent" in y and 'command: "run"' in y and 'select: "tag:x"' in y and 'target: "prod"' in y
    mod = _comp("infrastructure.dbt_command_asset")
    seen = []
    monkeypatch.setattr(mod, "run_dbt_process", lambda cmd, **kw: seen.append(cmd) or {"exit_code": 0, "stdout": "", "lines": [], "stderr": "", "timed_out": False})
    defs = _load(tmp_path, "pkgdbt")
    a = [x for x in defs.assets if hasattr(x, "keys") and dg.AssetKey("d1__dbt_run") in x.keys]
    assert dg.materialize(a, resources=defs.resources).success
    assert seen == [["dbt", "run", "--project-dir", "/opt/dbt/p", "--target", "prod", "--select", "tag:x"]]


def test_a_plain_spark_submit_is_a_spark_submit_asset_and_a_templated_one_too(tmp_path, monkeypatch):
    plain = op("sp", "SparkSubmitOperator", args={"application": "/jobs/app.py", "conn_id": "spark_main", "application_args": ["--n", "3"], "conf": {"spark.x": "1"}})
    templ = op("st", "SparkSubmitOperator", up=["sp"], args={"application": "/jobs/app.py", "conn_id": "spark_main", "application_args": ["{{ ds }}"]},
               tf={"application_args": ["{{ ds }}"]})
    rep = _convert(tmp_path, ir_of(plain, templ, kind="cron_data_interval"), "pkgsp")["dags"]["d1"]
    assert rep["component_tasks"] == ["sp", "st"]                                          # the templated one: template_vars from 0.10.228 (test_dcc_0_10_228.py)
    y = _yaml(tmp_path, "pkgsp")
    assert "SparkSubmitAssetComponent" in y and 'master_env_var: "SPARK_MAIN_MASTER"' in y and 'application: "/jobs/app.py"' in y
    mod = _comp("infrastructure.spark_submit_asset")
    seen = []
    monkeypatch.setattr(mod, "_run_subprocess", lambda cmd, cwd, env, timeout, log: seen.append(cmd) or {"exit_code": 0, "lines": [], "timed_out": False})
    monkeypatch.setenv("SPARK_MAIN_MASTER", "yarn")
    defs = _load(tmp_path, "pkgsp")
    a = [x for x in defs.assets if hasattr(x, "keys") and dg.AssetKey("d1__sp") in x.keys]
    assert dg.materialize(a, resources=defs.resources).success
    cmd = seen[0]
    assert cmd[0] == "spark-submit" and cmd[cmd.index("--master") + 1] == "yarn" and "spark.x=1" in cmd and cmd[-3:] == ["/jobs/app.py", "--n", "3"]


def test_a_plain_hive_query_is_a_hive_query_asset_run_on_a_fake_hiveserver2(tmp_path, monkeypatch):
    hql = "insert into t select 1; insert into t select 2;"
    t = op("h", "HiveOperator", args={"hql": hql, "hive_cli_conn_id": "hive_main"}, tf={"hql": hql})
    rep = _convert(tmp_path, ir_of(t), "pkghv")["dags"]["d1"]
    assert rep["component_tasks"] == ["h"]
    y = _yaml(tmp_path, "pkghv")
    assert "HiveQueryAssetComponent" in y and 'host: "{{ env.HIVE_MAIN_HOST }}"' in y
    ran, conns = [], []

    class Cur:
        description = None

        def execute(self, s):
            ran.append(s.strip())

        def close(self):
            pass

    class Conn:
        def __init__(self, **kw):
            conns.append(kw)

        def cursor(self):
            return Cur()

        def close(self):
            pass
    _fake_module(monkeypatch, "pyhive.hive", Connection=Conn)
    sys.modules["pyhive"].hive = sys.modules["pyhive.hive"]
    monkeypatch.setenv("HIVE_MAIN_HOST", "hs2.local")
    defs = _load(tmp_path, "pkghv")
    assert dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources).success
    assert conns[0]["host"] == "hs2.local" and conns[0]["port"] == 10000 and ran == ["insert into t select 1", "insert into t select 2"]
    templ = op("h2", "HiveOperator", args={"hql": "select '{{ ds }}'", "hive_cli_conn_id": "hive_main"}, tf={"hql": "select '{{ ds }}'"})
    (tmp_path / "b").mkdir()
    r2 = _convert(tmp_path / "b", ir_of(templ, kind="cron_data_interval"), "pkghv2")["dags"]["d1"]
    assert r2["component_tasks"] == ["h2"] and "template_vars: true" in _yaml(tmp_path / "b", "pkghv2")     # template_vars from 0.10.228


# ---- row 3: soda_check fail_on_warn ----------------------------------------------------------------------------------------------------------------------------
def test_soda_fail_on_warn_turns_a_warn_outcome_into_error_and_an_attributes_severity_warn_does_not():
    mod = importlib.import_module("dagster_community_components.asset_checks.soda_check.component")
    err, warn = dg.AssetCheckSeverity.ERROR, dg.AssetCheckSeverity.WARN
    assert mod._resolve_severity(override=None, meta_severity=None, outcome="warn", fail_on_warn=True) == err
    assert mod._resolve_severity(override=None, meta_severity=None, outcome="warn", fail_on_warn=False) == warn
    # `attributes: severity: warn` on a failing check: the outcome is "fail" with a WARN severity, which fail_on_warn does not touch, so the converter keeps that scan a shell command
    assert mod._resolve_severity(override=None, meta_severity="warn", outcome="fail", fail_on_warn=True) == warn
    assert "fail_on_warn" in mod.SodaCheckComponent.model_fields


# ---- row 2: dataproc_resource.ephemeral_cluster ---------------------------------------------------------------------------------------------------------------
def test_a_single_job_lifecycle_is_one_ephemeral_cluster_block_that_deletes_a_preexisting_cluster(tmp_path, monkeypatch):
    rep = _convert(tmp_path, ir_of(*lifecycle()), "pkgeph1")["dags"]["d1"]
    assert [k[0] for k in rep["keys"]] == ["d1__j1"]
    steps = _steps(tmp_path, "pkgeph1")
    assert ".ephemeral_cluster('proj', 'us-central1', 'cl', cluster_config=" in steps and "keep_preexisting=False" in steps
    assert "ensure_cluster" not in steps and "delete_cluster" not in steps and "finally:" not in steps
    assert _reason(rep, "ephemeral_cluster")
    seen = _fakes(monkeypatch)
    defs = _load(tmp_path, "pkgeph1")
    assert dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources).success
    assert seen["events"] == ["create", "job", "delete"]


def test_the_ephemeral_cluster_is_deleted_when_the_job_fails_and_after_a_failed_create(tmp_path, monkeypatch):
    _convert(tmp_path, ir_of(*lifecycle()), "pkgeph2")
    seen = _fakes(monkeypatch, fail_job=True)
    defs = _load(tmp_path, "pkgeph2")
    res = dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources, raise_on_error=False)
    assert not res.success and seen["events"] == ["create", "job", "delete"]
    DR = _mod("dataproc_resource").DataprocResource
    events = []
    NotFound = sys.modules["google.api_core.exceptions"].NotFound

    left = {"cl": False}

    class Broken:                                    # the create fails part-way and leaves the cluster in ERROR state
        def get_cluster(self, project_id, region, cluster_name):
            if not left[cluster_name]:
                raise NotFound("no")
            return types.SimpleNamespace(status=types.SimpleNamespace(state=types.SimpleNamespace(name="ERROR")))

        def create_cluster(self, project_id, region, cluster):
            events.append("create")
            left[cluster["cluster_name"]] = True
            raise RuntimeError("quota")

        def delete_cluster(self, project_id, region, cluster_name):
            events.append("delete")
            return types.SimpleNamespace(result=lambda timeout=None: None)
    monkeypatch.setattr(DR, "_cluster_client", lambda self, region: Broken())
    res = dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources, raise_on_error=False)
    assert not res.success and events == ["create", "delete"]


def test_two_jobs_keep_the_ensure_and_finally_form(tmp_path):
    _convert(tmp_path, ir_of(*lifecycle(job2=True)), "pkgeph3")
    steps = _steps(tmp_path, "pkgeph3")
    assert "ephemeral_cluster" not in steps and steps.count("ensure_cluster") == 1 and "finally:" in steps


# ---- row 1: teradata_resource -----------------------------------------------------------------------------------------------------------------------------------
PROGRAM = """.LOGON tdhost/etl_user,S3cretPw!
DROP TABLE stage_t;
.IF ERRORCODE = 3807 THEN .GOTO CREATE
.IF ERRORCODE <> 0 THEN .QUIT 8
.LABEL CREATE
CREATE TABLE stage_t (id INTEGER);
INSERT INTO stage_t SELECT id FROM src_t;
.IF ACTIVITYCOUNT = 0 THEN .QUIT 4
.LOGOFF
.QUIT 0
"""


def _fake_teradatasql(monkeypatch, rows):
    """teradatasql as teradata_resource uses it: connect(**kw) -> connection -> cursor.execute; DatabaseError carries "[Error NNNN]". DROP of a missing table is 3807."""
    seen = {"sql": [], "connect": []}
    tables = set()

    class DatabaseError(Exception):
        pass

    class Cur:
        rowcount = -1

        def execute(self, sql, params=None):
            seen["sql"].append(sql.strip())
            s = sql.strip().upper()
            if s.startswith("DROP TABLE"):
                if "STAGE_T" not in tables:
                    raise DatabaseError("[Version 20.0] [Session 1] [Teradata Database] [Error 3807] Object 'stage_t' does not exist.")
                tables.discard("STAGE_T")
                self.rowcount = 0
            elif s.startswith("CREATE TABLE"):
                tables.add("STAGE_T")
                self.rowcount = 0
            elif s.startswith("INSERT"):
                self.rowcount = rows

        def close(self):
            pass

    class Con:
        autocommit = True

        def cursor(self):
            return Cur()

        def close(self):
            pass

    def connect(**kw):
        seen["connect"].append(kw)
        return Con()
    _fake_module(monkeypatch, "teradatasql", connect=connect, DatabaseError=DatabaseError)
    return seen


def test_bteq_program_reads_the_control_flow_and_run_program_takes_bteqs_branches():
    prog, why = BQ.bteq_program(PROGRAM)
    assert why is None and prog["statements"] == 3
    codes = iter([(3807, 0), (0, 0), (0, 5)])
    assert BQ.run_program(lambda sql: next(codes), prog["ops"]) == 0
    codes = iter([(0, 0), (0, 0), (0, 0)])
    assert BQ.run_program(lambda sql: next(codes), prog["ops"]) == 4                      # ACTIVITYCOUNT = 0: .QUIT 4
    codes = iter([(5612, 0)])
    assert BQ.run_program(lambda sql: next(codes), prog["ops"]) == 8                      # any other DROP error: .QUIT 8
    for script, needle in ((".LABEL A\nselect 1;\n.GOTO A\n", "backward"),                 # a volatile table converts from 0.10.228 (one session): test_dcc_0_10_228.py
                           ("select 1;\n.IF ERRORCODE <> 0 THEN .GOTO NOWHERE\n", "NOWHERE"), ("select '{{ ds }}';\n.IF ERRORCODE <> 0 THEN .QUIT 8\n", "jinja")):
        prog, why = BQ.bteq_program(script)
        assert prog is None and needle.lower() in why.lower(), (needle, why)


def test_a_bteq_script_with_errorcode_branches_runs_on_teradata_resource_with_a_fake_driver(tmp_path, monkeypatch):
    t = op("bt", "BteqOperator", args={"bteq": PROGRAM, "ttu_conn_id": "td_main"}, tf={"bteq": PROGRAM})
    rep = _convert(tmp_path, ir_of(t), "pkgtd")["dags"]["d1"]
    assert rep["output"] == "components" and rep["registry_resources"] == ["td_main__teradata"] and "teradatasql" in rep["requirements"]
    blob = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "pkgtd").rglob("*") if p.is_file() and p.suffix in (".py", ".yaml", ".txt")) + json.dumps(rep)
    assert "S3cretPw" not in blob
    res_yaml = (tmp_path / "pkgtd" / "defs" / "registry_resources" / "defs.yaml").read_text(encoding="utf-8")
    assert "TeradataResourceComponent" in res_yaml and 'password_env_var: "TD_MAIN_PASSWORD"' in res_yaml and 'host: "{{ env.TD_MAIN_HOST }}"' in res_yaml
    assert _reason(rep, "teradata_resource (0.10.227)") and _reason(rep, "one Teradata session")
    for k, v in (("TD_MAIN_HOST", "td.local"), ("TD_MAIN_USER", "etl"), ("TD_MAIN_PASSWORD", "pw-from-env")):
        monkeypatch.setenv(k, v)
    seen = _fake_teradatasql(monkeypatch, rows=3)
    _run(_load(tmp_path, "pkgtd"))
    assert seen["sql"] == ["DROP TABLE stage_t;", "CREATE TABLE stage_t (id INTEGER);", "INSERT INTO stage_t SELECT id FROM src_t;"] or \
        [s.rstrip(";") for s in seen["sql"]] == ["DROP TABLE stage_t", "CREATE TABLE stage_t (id INTEGER)", "INSERT INTO stage_t SELECT id FROM src_t"]
    assert seen["connect"][0]["host"] == "td.local" and seen["connect"][0]["user"] == "etl"
    # ACTIVITYCOUNT 0 is `.QUIT 4`: the step fails, as the BteqOperator did on a non-zero return code
    _fake_teradatasql(monkeypatch, rows=0)
    defs = _load(tmp_path, "pkgtd")
    res = dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources, raise_on_error=False)
    assert not res.success and "return code 4" in str(res.get_step_failure_events()[0].event_specific_data.error)
