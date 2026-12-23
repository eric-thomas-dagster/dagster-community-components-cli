"""Operating a converted factory: activity timeouts, tumbling window dependencies, delay and concurrency, global parameters, linked services as resources, and
data flow Assert / Validation as asset checks."""
import json
import sqlite3
import threading

import dagster as dg
import pytest

from adf_to_dagster.convert import convert
from adf_to_dagster.loader import load
from adf_to_dagster.runtime import AdfTimeout, Ctx, Out, run_activities


def _ctx():
    return Ctx("p", {}, {}, {}, log=lambda m: None)


# ---- activity timeouts ----------------------------------------------------------------------------------------------------------------------------------

def test_an_activity_past_its_policy_timeout_fails_and_is_retried(monkeypatch):
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setattr("adf_to_dagster.runtime.time.sleep", lambda s: None)          # the retry interval, not the activity
    calls = []

    def slow(ctx, item):
        calls.append(1)
        threading.Event().wait(1.5)
        return Out()

    ctx = _ctx()
    with pytest.raises(AdfTimeout, match="timeout of 1 seconds"):
        run_activities(ctx, None, [("Slow", [], slow, {"timeout": 1, "retry": 1})])
    assert ctx.statuses["Slow"] == "Failed" and len(calls) == 2


def test_an_activity_within_its_timeout_succeeds_and_its_error_is_kept(monkeypatch):
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    ctx = _ctx()
    run_activities(ctx, None, [("Quick", [], lambda c, i: Out({"x": 1}), {"timeout": 5})])
    assert ctx.statuses["Quick"] == "Succeeded" and ctx.outputs["Quick"]["x"] == 1

    def bad(c, i):
        raise ValueError("nope")

    with pytest.raises(ValueError, match="nope"):
        run_activities(_ctx(), None, [("Bad", [], bad, {"timeout": 5})])


def _fx(tmp_path, acts, *, triggers=(), factory=None, linked=(), name="P", params=None, variables=None):
    fx = tmp_path / "f"
    for sub in ("pipeline", "trigger", "linkedService", "factory"):
        (fx / sub).mkdir(parents=True, exist_ok=True)
    (fx / "pipeline" / f"{name}.json").write_text(json.dumps({"name": name, "properties": {"activities": acts, "parameters": params or {}, "variables": variables or {}}}), encoding="utf-8")
    for t in triggers:
        (fx / "trigger" / f"{t['name']}.json").write_text(json.dumps(t), encoding="utf-8")
    for ls in linked:
        (fx / "linkedService" / f"{ls['name']}.json").write_text(json.dumps(ls), encoding="utf-8")
    if factory:
        (fx / "factory" / "fac.json").write_text(json.dumps(factory), encoding="utf-8")
    return convert(load(fx), pkg="p")


def test_the_policy_timeout_reaches_the_runner_only_under_12_hours(tmp_path):
    def wait(name, timeout):
        return {"name": name, "type": "Wait", "policy": {"timeout": timeout}, "typeProperties": {"waitTimeInSeconds": 1}}

    result = _fx(tmp_path, [wait("Short", "0.00:10:00"), {**wait("Default", "0.12:00:00"), "dependsOn": [{"activity": "Short", "dependencyConditions": ["Succeeded"]}]}])
    assert "'Short', [], " in result.code and "{'timeout': 600}" in result.code
    assert result.code.count("'timeout':") == 1


# ---- global parameters ----------------------------------------------------------------------------------------------------------------------------------

def _set_var(value):
    return {"name": "Note", "type": "SetVariable", "typeProperties": {"variableName": "v", "value": value}}


def _run(result, pipeline="P"):
    import types as _types
    mod = _types.ModuleType("gen")
    exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
    return getattr(mod, "run_" + pipeline.lower())({}, log=lambda m: None)


def test_global_parameters_come_from_the_factory_and_an_environment_variable_overrides_them(tmp_path, monkeypatch):
    factory = {"name": "fac", "properties": {"globalParameters": {"env": {"type": "String", "value": "prod"}, "batch": {"type": "Int", "value": 50},
                                                                  "regions": {"type": "Array", "value": ["eu", "us"]}}}}
    acts = [{**_set_var("@concat(pipeline().globalParameters.env, '-', string(add(pipeline().globalParameters.batch, 1)), '-', "
                        "string(length(pipeline().globalParameters.regions)))")}]
    result = _fx(tmp_path, acts, factory=factory, variables={"v": {"type": "String"}})
    assert "ADF_GLOBALS = {" in result.code and "'batch': 50" in result.code
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    assert _run(result).vars["v"] == "prod-51-2"
    monkeypatch.setenv("ADF_GLOBAL_BATCH", "9")
    monkeypatch.setenv("ADF_GLOBAL_REGIONS", '["eu"]')
    assert _run(result).vars["v"] == "prod-10-1"                       # read as the factory's types: a number and an array
    monkeypatch.setenv("ADF_GLOBAL_BATCH", "nine")
    with pytest.raises(Exception, match="ADF_GLOBAL_BATCH"):
        _run(result)
    assert "ADF_GLOBAL_BATCH" not in json.dumps(result.meta["cutover"])      # the factory defines it, so it is not a variable to set


def test_global_parameters_are_read_from_an_arm_template(tmp_path):
    arm = {"parameters": {"envName": {"type": "string", "defaultValue": "test"}}, "resources": [
        {"type": "Microsoft.DataFactory/factories", "name": "[parameters('factoryName')]", "properties": {"globalParameters": {
            "env": {"type": "String", "value": "[parameters('envName')]"}, "missing": {"type": "String", "value": "[parameters('nope')]"}}}}]}
    (tmp_path / "ARMTemplateForFactory.json").write_text(json.dumps(arm), encoding="utf-8")
    f = load(tmp_path)
    assert f.global_parameters == {"env": {"type": "String", "value": "test"}}
    assert any("missing" in w for w in f.warnings)


# ---- tumbling window delay, maxConcurrency and dependsOn ------------------------------------------------------------------------------------------------

def _tw(name, pipeline, **tp):
    return {"name": name, "properties": {"type": "TumblingWindowTrigger", "typeProperties": {"frequency": "Hour", "interval": 1, "startTime": "2025-01-01T00:00:00Z", **tp},
                                         "pipeline": {"pipelineReference": {"referenceName": pipeline, "type": "PipelineReference"}}}}


def _two_pipelines(tmp_path, t_props, t2_props=None):
    fx = tmp_path / "f"
    for d in ("pipeline", "trigger"):
        (fx / d).mkdir(parents=True, exist_ok=True)
    for p in ("P", "Q"):
        (fx / "pipeline" / f"{p}.json").write_text(json.dumps({"name": p, "properties": {"activities": [{"name": "A", "type": "Wait", "typeProperties": {"waitTimeInSeconds": 0}}]}}), encoding="utf-8")
    (fx / "trigger" / "T.json").write_text(json.dumps(_tw("T", "P", **t_props)), encoding="utf-8")
    if t2_props is not None:
        (fx / "trigger" / "T2.json").write_text(json.dumps(_tw("T2", "Q", **t2_props)), encoding="utf-8")
    result = convert(load(fx), pkg="p")
    import types as _types
    mod = _types.ModuleType("gen")
    exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
    return result, mod


def test_delay_shifts_the_schedule_and_max_concurrency_is_the_pool(tmp_path):
    result, mod = _two_pipelines(tmp_path, {"delay": "00:15:00", "maxConcurrency": 3})
    sched = mod.defs().get_schedule_def("t")
    assert sched.cron_schedule == "15 * * * *"                                  # each window runs 15 minutes after it ends
    import datetime as _dt
    req = sched(dg.build_schedule_context(scheduled_execution_time=_dt.datetime(2025, 1, 1, 3, 15, tzinfo=_dt.timezone.utc)))
    assert req.partition_key == "2025-01-01T02:00:00"                           # the window that ended at 03:00
    assert "pool='adf_p'" in result.code
    notes = " ".join(next(i for i in result.items if i.source == "P").notes)
    assert "maxConcurrency 3" in notes and "set its limit to 3" in notes
    tnotes = " ".join(next(i for i in result.items if i.source == "T").notes)
    assert "15 * * * *" in tnotes and "not enforced" not in tnotes


def test_a_delay_as_long_as_the_window_is_reported_not_applied(tmp_path):
    result, mod = _two_pipelines(tmp_path, {"delay": "01:00:00"})
    assert mod.defs().get_schedule_def("t").cron_schedule == "0 * * * *"
    assert "is not applied" in " ".join(next(i for i in result.items if i.source == "T").notes)


def test_window_dependencies_become_partition_mapped_deps_and_a_window_waits_for_them(tmp_path, monkeypatch):
    self_dep = {"type": "SelfDependencyTumblingWindowTriggerReference", "offset": "-02:00:00", "size": "01:00:00"}
    on_t = {"type": "TumblingWindowTriggerDependencyReference", "referenceTrigger": {"referenceName": "T", "type": "TriggerReference"}}
    result, mod = _two_pipelines(tmp_path, {"dependsOn": [self_dep]}, {"dependsOn": [on_t]})
    assert "dg.AssetDep('p', partition_mapping=dg.TimeWindowPartitionMapping(start_offset=-2, end_offset=-2))" in result.code
    assert "dg.AssetDep('p', partition_mapping=dg.TimeWindowPartitionMapping(start_offset=0, end_offset=0))" in result.code
    defs = mod.defs()
    g = defs.resolve_asset_graph()
    assert {k.to_user_string() for k in g.get(dg.AssetKey("q")).parent_keys} == {"p"}
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    inst = dg.DagsterInstance.ephemeral()

    def run(asset, key):
        return dg.materialize([getattr(mod, asset)], partition_key=key, instance=inst, raise_on_error=False, selection=[asset]).success

    assert run("p", "2025-01-01T01:00:00")                                    # two windows back is before the first window: nothing to wait for
    assert not run("p", "2025-01-01T02:00:00")                                # needs 00:00, not run yet
    assert not run("q", "2025-01-01T00:00:00")                                # Q's window needs P's same window
    assert run("p", "2025-01-01T00:00:00") and run("p", "2025-01-01T02:00:00") and run("q", "2025-01-01T00:00:00")


def test_a_window_dependency_that_is_not_whole_windows_is_reported(tmp_path):
    result, _ = _two_pipelines(tmp_path, {"dependsOn": [{"type": "SelfDependencyTumblingWindowTriggerReference", "offset": "-00:30:00"}]})
    assert "is not enforced" in " ".join(next(i for i in result.items if i.source == "T").notes)
    assert "AssetDep" not in result.code


# ---- data flow Assert and Validation as asset checks ----------------------------------------------------------------------------------------------------

ASSERTING = """parameters{ minimum as integer (0), label as string ('') }
source(output(id as integer, region as string), allowSchemaDrift: true) ~> sales
sales assert(expectTrue(id > 0, false, 'positive'), expectUnique(id, false, 'unique')) ~> chk
chk sink(allowSchemaDrift: true, insertable: true, truncate: true) ~> toTable"""


def test_a_data_flow_with_asserts_gets_a_check_that_records_the_rows_checked(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, text
    import adf_to_dagster.runtime as rt
    from test_dataflow_script import _factory as flow_factory
    result = flow_factory(tmp_path, ASSERTING)
    assert "dg.AssetCheckSpec('dataflow_run_asserts', asset='p'" in result.code
    assert "adf_activity_checks(ctx, 'p', {'dataflow_run_asserts': ('assert', 'Run', ['chk: positive', 'chk: unique'])})" in result.code
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "sales.csv").write_text("id,region\n1,east\n2,west\n3,east\n", encoding="utf-8")
    db = tmp_path / "t.db"
    with create_engine(f"sqlite:///{db}").begin() as c:
        c.execute(text("create table totals (id integer, region text)"))
    monkeypatch.setenv("ADF_CONN_DB", f"sqlite:///{db}")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    spec_in = {"kind": "file", "url": str(tmp_path / "in"), "env": "", "fmt": "DelimitedText", "opts": {"header": True, "delimiter": ",", "quote": '"', "null_value": ""}, "file": "sales.csv"}
    ctx = _ctx()
    run_activities(ctx, None, [("Run", [], lambda c, i: rt.adf_dataflow(c, "Run", "Flow", ASSERTING, {"sales": spec_in}, {"toTable": {"kind": "sql", "env": "ADF_CONN_DB", "table": "totals"}}), {})])
    [res] = rt.adf_activity_checks(ctx, "p", {"dataflow_run_asserts": ("assert", "Run", ["chk: positive", "chk: unique"])})
    assert res.passed and res.metadata["rows_checked"].value == {"chk": 3} and res.metadata["expectations"].value == ["chk: positive", "chk: unique"]
    (tmp_path / "in" / "sales.csv").write_text("id,region\n1,east\n1,west\n", encoding="utf-8")
    with pytest.raises(Exception, match="unique failed on row 2"):                 # a failing row still fails the run, as in ADF
        run_activities(_ctx(), None, [("Run", [], lambda c, i: rt.adf_dataflow(c, "Run", "Flow", ASSERTING, {"sales": spec_in}, {"toTable": {"kind": "sql", "env": "ADF_CONN_DB", "table": "totals"}}), {})])


def test_a_validation_activity_gets_a_check_that_records_how_long_it_waited(tmp_path):
    import adf_to_dagster.runtime as rt
    ctx = _ctx()
    ctx.statuses["Wait"], ctx.seconds["Wait"] = "Succeeded", 12.5
    [res] = rt.adf_activity_checks(ctx, "p", {"validation_wait_found": ("validation", "Wait", [])})
    assert res.passed and res.metadata["seconds_waited"].value == 12.5
    [skipped] = rt.adf_activity_checks(_ctx(), "p", {"validation_wait_found": ("validation", "Wait", [])})
    assert skipped.passed and "did not run" in skipped.metadata["note"].value


# ---- linked services as resources: Azure Function keys, Databricks tokens, Key Vault ---------------------------------------------------------------------

def _function_factory(tmp_path, key):
    kv = {"name": "KV", "properties": {"type": "AzureKeyVault", "typeProperties": {"baseUrl": "https://v.vault.azure.net/"}}}
    fn = {"name": "Fn", "properties": {"type": "AzureFunction", "typeProperties": {"functionAppUrl": "https://f.azurewebsites.net", "functionKey": key}}}
    act = {"name": "Call", "type": "AzureFunctionActivity", "linkedServiceName": {"referenceName": "Fn", "type": "LinkedServiceReference"},
           "typeProperties": {"functionName": "hello", "method": "GET"}}
    result = _fx(tmp_path, [act], linked=[kv, fn])
    import types as _types
    mod = _types.ModuleType("gen")
    exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
    return result, mod


def test_a_function_key_kept_in_key_vault_is_read_from_the_vault_resource(tmp_path, monkeypatch):
    ref = {"type": "AzureKeyVaultSecret", "store": {"referenceName": "KV", "type": "LinkedServiceReference"}, "secretName": "fnkey"}
    result, mod = _function_factory(tmp_path, ref)
    assert "'adf_kv': adf_key_vault('https://v.vault.azure.net/', '')" in result.code
    assert "use_key_vault({'ADF_FUNCTIONKEY_FN': (context.resources.adf_kv, 'fnkey')})" in result.code
    assert "required_resource_keys={'adf_kv'}" in result.code
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    assert dg.materialize([mod.p], resources=mod.ADF_RESOURCES).success          # the vault is a resource of the asset; nothing is read in a dry run


def test_a_plain_function_key_is_a_secret_resource_bound_to_its_variable(tmp_path):
    result, _ = _function_factory(tmp_path, {"type": "SecureString", "value": "x"})
    assert "'adf_fn': adf_resource(AdfSecretConnection, 'ADF_FUNCTIONKEY_FN')" in result.code
    assert "use_connections({'ADF_FUNCTIONKEY_FN': context.resources.adf_fn.value})" in result.code


def test_a_secret_is_read_from_key_vault_only_when_its_variable_is_unset(monkeypatch):
    import adf_to_dagster.runtime as rt
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setattr(rt, "_CONN_VALUES", {})
    monkeypatch.setattr(rt, "_KV_SECRETS", {})
    reads = []

    class Vault:
        def get(self, name):
            reads.append(name)
            return "from-vault"

    rt.use_key_vault({"ADF_FUNCTIONKEY_FN": (Vault(), "fnkey")})
    monkeypatch.setenv("ADF_FUNCTIONKEY_FN", "from-env")
    assert rt._conn_url("ADF_FUNCTIONKEY_FN") == "from-env" and not reads
    monkeypatch.delenv("ADF_FUNCTIONKEY_FN")
    assert rt._conn_url("ADF_FUNCTIONKEY_FN") == "from-vault" and rt._conn_url("ADF_FUNCTIONKEY_FN") == "from-vault" and reads == ["fnkey"]   # read once


# ---- connection strings kept in Key Vault ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,kind,want", [
    ("Server=tcp:db.example.net,1433;Initial Catalog=sales;User ID=etl;Password=p@ss;Encrypt=True;TrustServerCertificate=False;Connection Timeout=30",
     "sqlserver", "mssql+pyodbc:///?odbc_connect=Driver%3D%7BODBC+Driver+18+for+SQL+Server%7D%3BServer%3Dtcp%3Adb.example.net%2C1433%3BDatabase%3Dsales%3BUID%3Detl"
                  "%3BPWD%3Dp%40ss%3BEncrypt%3Dyes%3BTrustServerCertificate%3Dno%3BConnection+Timeout%3D30"),
    ("Host=pg.example.net;Port=5432;Database=app;Username=etl;Password=p@ss;SSL Mode=Require", "postgres",
     "postgresql+psycopg2://etl:p%40ss@pg.example.net:5432/app?sslmode=require"),
    ("Server=my.example.net;Port=3306;Database=app;Uid=etl;Pwd=secret", "mysql", "mysql+pymysql://etl:secret@my.example.net:3306/app"),
    ("postgresql+psycopg2://u:p@h/db", "postgres", "postgresql+psycopg2://u:p@h/db"),          # already a URL
])
def test_a_connection_string_from_key_vault_becomes_a_sqlalchemy_url(raw, kind, want):
    from adf_to_dagster.runtime import sqlalchemy_url
    assert sqlalchemy_url(raw, kind) == want


def test_an_unknown_connection_string_keyword_is_refused_with_the_way_out():
    from adf_to_dagster.runtime import sqlalchemy_url
    with pytest.raises(Exception, match="column encryption setting.*SQLAlchemy URL"):
        sqlalchemy_url("Server=x;Column Encryption Setting=Enabled", "sqlserver")


class _FakeVault(dg.ConfigurableResource):
    secrets: dict = {}

    def get(self, name, version=None):
        return self.secrets[name]


def test_a_sql_connection_string_kept_in_key_vault_is_read_from_the_vault(tmp_path, monkeypatch):
    import adf_to_dagster.runtime as rt
    from sqlalchemy import create_engine, text
    kv = {"name": "KV", "properties": {"type": "AzureKeyVault", "typeProperties": {"baseUrl": "https://v.vault.azure.net/"}}}
    db = {"name": "sqldb", "properties": {"type": "AzureSqlDatabase", "typeProperties": {"connectionString": {
        "type": "AzureKeyVaultSecret", "store": {"referenceName": "KV", "type": "LinkedServiceReference"}, "secretName": "sql-conn"}}}}
    look = {"name": "Read", "type": "Lookup", "typeProperties": {"source": {"type": "AzureSqlSource", "sqlReaderQuery": "select 7 as x"},
                                                               "dataset": {"referenceName": "T", "type": "DatasetReference"}, "firstRowOnly": True}}
    fx = tmp_path / "f"
    (fx / "dataset").mkdir(parents=True)
    (fx / "dataset" / "T.json").write_text(json.dumps({"name": "T", "properties": {"linkedServiceName": {"referenceName": "sqldb", "type": "LinkedServiceReference"},
                                                                                 "type": "AzureSqlTable", "typeProperties": {"schema": "dbo", "table": "t"}}}), encoding="utf-8")
    result = _fx(tmp_path, [look, {**_set_var("@string(activity('Read').output.firstRow.x)"), "dependsOn": [{"activity": "Read", "dependencyConditions": ["Succeeded"]}]}],
                 linked=[kv, db], variables={"v": {"type": "String"}})
    assert "use_key_vault({'ADF_CONN_SQLDB': (context.resources.adf_kv, 'sql-conn', 'sqlserver')})" in result.code
    assert "adf_resource(AdfSqlConnection, 'ADF_CONN_SQLDB', optional=True)" in result.code
    import types as _types
    mod = _types.ModuleType("gen")
    exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
    url = f"sqlite:///{tmp_path / 'k.db'}"
    create_engine(url).dispose()
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.delenv("ADF_CONN_SQLDB", raising=False)
    monkeypatch.setattr(rt, "_CONN_VALUES", {})
    monkeypatch.setattr(rt, "_KV_SECRETS", {})
    res = dg.materialize([mod.p], resources={**mod.ADF_RESOURCES, "adf_kv": _FakeVault(secrets={"sql-conn": url})})
    assert res.success and rt._CONN_VALUES["ADF_CONN_SQLDB"] == url                       # the lookup ran against the database the vault named


# ---- REST linked services that authenticate ------------------------------------------------------------------------------------------------------------

def _rest_factory(tmp_path, port, ls_props, linked=()):
    fx = tmp_path / "f"
    for d in ("pipeline", "dataset", "linkedService"):
        (fx / d).mkdir(parents=True, exist_ok=True)
    ref = lambda n: {"referenceName": n, "type": "LinkedServiceReference"}
    E = lambda v: {"value": v, "type": "Expression"}
    (fx / "linkedService" / "Rest.json").write_text(json.dumps({"name": "Rest", "properties": {"type": "RestService", "typeProperties": {"url": f"http://127.0.0.1:{port}", **ls_props}}}), encoding="utf-8")
    for ls in linked:
        (fx / "linkedService" / f"{ls['name']}.json").write_text(json.dumps(ls), encoding="utf-8")
    (fx / "linkedService" / "Files.json").write_text(json.dumps({"name": "Files", "properties": {"type": "FileServer", "typeProperties": {"host": "/x"}}}), encoding="utf-8")
    (fx / "dataset" / "Api.json").write_text(json.dumps({"name": "Api", "properties": {"linkedServiceName": ref("Rest"), "type": "RestResource", "typeProperties": {"relativeUrl": "/items"}}}), encoding="utf-8")
    (fx / "dataset" / "Out.json").write_text(json.dumps({"name": "Out", "properties": {"linkedServiceName": ref("Files"), "type": "Json", "parameters": {"Folder": {"type": "String"}},
        "typeProperties": {"location": {"type": "FileServerLocation", "folderPath": E("@dataset().Folder"), "fileName": "items.json"}}}}), encoding="utf-8")
    (fx / "pipeline" / "Pull.json").write_text(json.dumps({"name": "Pull", "properties": {"parameters": {"dst": {"type": "String"}}, "activities": [
        {"name": "Get", "type": "Copy", "inputs": [{"referenceName": "Api", "type": "DatasetReference"}],
         "outputs": [{"referenceName": "Out", "type": "DatasetReference", "parameters": {"Folder": E("@pipeline().parameters.dst")}}],
         "typeProperties": {"source": {"type": "RestSource", "requestMethod": "GET"}, "sink": {"type": "JsonSink"}}}]}}), encoding="utf-8")
    return convert(load(fx), pkg="p")


def _server():
    import http.server
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"a": 1}')

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def test_rest_basic_authentication_reads_the_password_from_key_vault(tmp_path, monkeypatch):
    import base64
    import adf_to_dagster.runtime as rt
    srv, seen = _server()
    kv = {"name": "KV", "properties": {"type": "AzureKeyVault", "typeProperties": {"baseUrl": "https://v.vault.azure.net/"}}}
    pwd = {"type": "AzureKeyVaultSecret", "store": {"referenceName": "KV", "type": "LinkedServiceReference"}, "secretName": "api-pass"}
    try:
        result = _rest_factory(tmp_path, srv.server_port, {"authenticationType": "Basic", "userName": "etl", "password": pwd}, linked=[kv])
        assert "auth={'type': 'Basic', 'user': 'etl', 'password_env': 'ADF_REST_REST_PASSWORD'}" in result.code
        assert "use_key_vault({'ADF_REST_REST_PASSWORD': (context.resources.adf_kv, 'api-pass')})" in result.code
        import types as _types
        mod = _types.ModuleType("gen")
        exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
        monkeypatch.delenv("ADF_DRY_RUN", raising=False)
        monkeypatch.delenv("ADF_REST_REST_PASSWORD", raising=False)
        monkeypatch.setattr(rt, "_CONN_VALUES", {})
        monkeypatch.setattr(rt, "_KV_SECRETS", {})
        res = dg.materialize([mod.pull], resources={**mod.ADF_RESOURCES, "adf_kv": _FakeVault(secrets={"api-pass": "s3cret"})},
                             run_config={"ops": {"pull": {"config": {"dst": str(tmp_path / "got")}}}})
    finally:
        srv.shutdown()
    assert res.success and (tmp_path / "got" / "items.json").read_text(encoding="utf-8") == '{"a": 1}'
    assert seen == ["Basic " + base64.b64encode(b"etl:s3cret").decode()]


def test_rest_service_principal_gets_a_token_and_sends_it(monkeypatch):
    import io
    import adf_to_dagster.runtime as rt
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_REST_API_CLIENT_SECRET", "sec")
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append((req.full_url, req.data.decode()))
        return io.BytesIO(b'{"access_token": "tok"}')

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    h = rt.rest_auth_headers({"type": "ServicePrincipal", "tenant": "t1", "resource": "https://api.example.com/", "client_id": "app", "secret_env": "ADF_REST_API_CLIENT_SECRET"})
    assert h == {"Authorization": "Bearer tok"}
    assert calls[0][0] == "https://login.microsoftonline.com/t1/oauth2/v2.0/token" and "scope=https%3A%2F%2Fapi.example.com%2F.default" in calls[0][1]


def test_rest_authentication_that_is_not_translated_stays_a_stub_with_the_reason(tmp_path):
    result = _rest_factory(tmp_path, 1, {"authenticationType": "ClientCertificate"})
    item = next(i for i in result.items if i.source == "Pull")
    assert item.status == "unmapped" and "ClientCertificate is not carried over" in " ".join(item.notes)


def test_rest_service_principal_with_a_certificate_gets_a_token_from_azure_identity(monkeypatch):
    import base64
    import sys
    import types
    import adf_to_dagster.runtime as rt
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_REST_API_CERT", base64.b64encode(b"PKCS12-BYTES").decode())
    monkeypatch.setenv("ADF_REST_API_CERT_PASSWORD", "pw")
    seen = {}

    class CertificateCredential:
        def __init__(self, tenant, client_id, certificate_data=None, password=None):
            seen.update(tenant=tenant, client_id=client_id, data=certificate_data, password=password)

        def get_token(self, scope):
            seen["scope"] = scope
            return types.SimpleNamespace(token="tok")

    monkeypatch.setitem(sys.modules, "azure.identity", types.SimpleNamespace(CertificateCredential=CertificateCredential))
    h = rt.rest_auth_headers({"type": "ServicePrincipalCert", "tenant": "t1", "resource": "https://api.example.com/", "client_id": "app",
                              "cert_env": "ADF_REST_API_CERT", "password_env": "ADF_REST_API_CERT_PASSWORD"})
    assert h == {"Authorization": "Bearer tok"}
    assert seen == {"tenant": "t1", "client_id": "app", "data": b"PKCS12-BYTES", "password": "pw", "scope": "https://api.example.com/.default"}


def test_rest_service_principal_certificate_is_emitted_with_both_secrets_as_their_own_resources(tmp_path):
    sec = lambda v: {"type": "SecureString", "value": v}
    result = _rest_factory(tmp_path, 1, {"authenticationType": "AadServicePrincipal", "servicePrincipalCredentialType": "ServicePrincipalCert", "tenant": "t1",
                                         "servicePrincipalId": "app", "aadResourceId": "https://api.example.com", "servicePrincipalEmbeddedCert": sec("x"),
                                         "servicePrincipalEmbeddedCertPassword": sec("y")})
    item = next(i for i in result.items if i.source == "Pull")
    assert item.status != "unmapped", item.notes
    assert ("auth={'type': 'ServicePrincipalCert', 'tenant': 't1', 'resource': 'https://api.example.com', 'client_id': 'app', "
            "'cert_env': 'ADF_REST_REST_CERT', 'password_env': 'ADF_REST_REST_CERT_PASSWORD'}") in result.code
    # two secrets of one linked service: each is a resource of its own, bound to its own variable
    assert "'ADF_REST_REST_CERT': context.resources.adf_rest.value" in result.code
    assert "'ADF_REST_REST_CERT_PASSWORD': context.resources.adf_rest_serviceprincipalembeddedcertpassword.value" in result.code


# ---- HTTP file copies (HttpServer linked services) ------------------------------------------------------------------------------------------------------

def _http_factory(tmp_path, port, ls_props, *, read=None, sink="file", fmt="DelimitedText"):
    fx = tmp_path / "f"
    for d in ("pipeline", "dataset", "linkedService"):
        (fx / d).mkdir(parents=True, exist_ok=True)
    ref = lambda n: {"referenceName": n, "type": "LinkedServiceReference"}
    E = lambda v: {"value": v, "type": "Expression"}
    (fx / "linkedService" / "Web.json").write_text(json.dumps({"name": "Web", "properties": {"type": "HttpServer", "typeProperties": {"url": f"http://127.0.0.1:{port}/", **ls_props}}}), encoding="utf-8")
    (fx / "linkedService" / "Files.json").write_text(json.dumps({"name": "Files", "properties": {"type": "FileServer", "typeProperties": {"host": "/x"}}}), encoding="utf-8")
    (fx / "linkedService" / "sqldb.json").write_text(json.dumps({"name": "sqldb", "properties": {"type": "AzureSqlDatabase", "typeProperties": {}}}), encoding="utf-8")
    fmt_props = {"columnDelimiter": ",", "firstRowAsHeader": True} if fmt == "DelimitedText" else {}
    (fx / "dataset" / "Remote.json").write_text(json.dumps({"name": "Remote", "properties": {"linkedServiceName": ref("Web"), "type": fmt,
        "typeProperties": {"location": {"type": "HttpServerLocation", "relativeUrl": "files/people.csv"}, **fmt_props}}}), encoding="utf-8")
    if sink == "file":
        (fx / "dataset" / "Out.json").write_text(json.dumps({"name": "Out", "properties": {"linkedServiceName": ref("Files"), "type": fmt, "parameters": {"Folder": {"type": "String"}},
            "typeProperties": {"location": {"type": "FileServerLocation", "folderPath": E("@dataset().Folder"), "fileName": "people.csv"}, **fmt_props}}}), encoding="utf-8")
        out_ref = {"referenceName": "Out", "type": "DatasetReference", "parameters": {"Folder": E("@pipeline().parameters.dst")}}
        snk = {"type": f"{fmt}Sink", "storeSettings": {"type": "FileServerWriteSettings"}}
    else:
        (fx / "dataset" / "Tbl.json").write_text(json.dumps({"name": "Tbl", "properties": {"linkedServiceName": ref("sqldb"), "type": "AzureSqlTable",
            "typeProperties": {"schema": "main", "table": "people"}}}), encoding="utf-8")
        out_ref = {"referenceName": "Tbl", "type": "DatasetReference"}
        snk = {"type": "AzureSqlSink"}
    (fx / "pipeline" / "Pull.json").write_text(json.dumps({"name": "Pull", "properties": {"parameters": {"dst": {"type": "String"}}, "activities": [
        {"name": "Get", "type": "Copy", "inputs": [{"referenceName": "Remote", "type": "DatasetReference"}], "outputs": [out_ref],
         "typeProperties": {"source": {"type": f"{fmt}Source", "storeSettings": {"type": "HttpReadSettings", **(read or {})}}, "sink": snk}}]}}), encoding="utf-8")
    return convert(load(fx), pkg="p")


_PEOPLE = b"id,name\n1,ann\n2,bob\n"


def _http_server(require=None):
    import http.server
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def _serve(self):
            n = int(self.headers.get("Content-Length") or 0)
            seen.append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"), "tag": self.headers.get("X-Tag"),
                         "key": self.headers.get("X-Api-Key"), "body": self.rfile.read(n).decode() if n else None})
            got = self.headers.get("Authorization") or ""
            if require and not got.startswith(require):
                self.send_response(401)
                if require == "Digest":
                    self.send_header("WWW-Authenticate", 'Digest realm="r", nonce="abc123", qop="auth", algorithm=MD5')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path != "/files/people.csv":
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Length", str(len(_PEOPLE)))
            self.end_headers()
            self.wfile.write(_PEOPLE)

        do_GET = do_POST = _serve

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def _materialize(result, tmp_path, monkeypatch, run_config=None, resources=None):
    import types as _types
    import adf_to_dagster.runtime as rt
    mod = _types.ModuleType("gen")
    exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
    monkeypatch.setattr(rt, "_CONN_VALUES", {})
    monkeypatch.setattr(rt, "_KV_SECRETS", {})
    return dg.materialize([mod.pull], resources={**getattr(mod, "ADF_RESOURCES", {}), **(resources or {})}, run_config=run_config or {"ops": {"pull": {"config": {"dst": str(tmp_path / "got")}}}})


def test_an_http_file_copy_downloads_with_basic_auth_and_the_read_settings_and_copies_the_bytes(tmp_path, monkeypatch):
    import base64
    srv, seen = _http_server(require="Basic")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_HTTP_WEB_PASSWORD", "s3cret")
    try:
        result = _http_factory(tmp_path, srv.server_port, {"authenticationType": "Basic", "userName": "etl", "password": {"type": "SecureString", "value": "x"},
                                                           "authHeaders": {"X-Api-Key": "k1"}},
                               read={"requestMethod": "POST", "additionalHeaders": "X-Tag: nightly", "requestBody": "q=1", "httpRequestTimeout": "00:00:30"})
        item = next(i for i in result.items if i.source == "Pull")
        assert item.status != "unmapped", item.notes
        assert "adf_http_source(ctx, 'Get', fx.concat('http://127.0.0.1:" in result.code and "timeout_s=30" in result.code
        res = _materialize(result, tmp_path, monkeypatch)
    finally:
        srv.shutdown()
    assert res.success and (tmp_path / "got" / "people.csv").read_bytes() == _PEOPLE
    assert seen[-1] == {"method": "POST", "path": "/files/people.csv", "auth": "Basic " + base64.b64encode(b"etl:s3cret").decode(), "tag": "nightly", "key": "k1", "body": "q=1"}


def test_an_http_file_lands_in_a_sql_table(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, text
    db = tmp_path / "t.db"
    with create_engine(f"sqlite:///{db}").begin() as c:
        c.execute(text("CREATE TABLE people (id TEXT, name TEXT)"))
    srv, seen = _http_server()
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_CONN_SQLDB", f"sqlite:///{db}")
    try:
        result = _http_factory(tmp_path, srv.server_port, {"authenticationType": "Anonymous"}, sink="sql")
        item = next(i for i in result.items if i.source == "Pull")
        assert item.status != "unmapped", item.notes
        res = _materialize(result, tmp_path, monkeypatch, run_config={"ops": {"pull": {"config": {"dst": ""}}}})
    finally:
        srv.shutdown()
    with create_engine(f"sqlite:///{db}").begin() as c:
        rows = c.execute(text("SELECT id, name FROM people ORDER BY id")).fetchall()
    assert res.success and [tuple(r) for r in rows] == [("1", "ann"), ("2", "bob")] and seen[0]["method"] == "GET"


def test_an_http_file_copy_with_digest_auth_answers_the_challenge(tmp_path, monkeypatch):
    srv, seen = _http_server(require="Digest")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_HTTP_WEB_PASSWORD", "s3cret")
    try:
        result = _http_factory(tmp_path, srv.server_port, {"authenticationType": "Digest", "userName": "etl", "password": {"type": "SecureString", "value": "x"}})
        res = _materialize(result, tmp_path, monkeypatch)
    finally:
        srv.shutdown()
    assert res.success and (tmp_path / "got" / "people.csv").read_bytes() == _PEOPLE
    assert seen[0]["auth"] is None and seen[-1]["auth"].startswith('Digest username="etl", realm="r", nonce="abc123"')


def test_an_http_client_certificate_reaches_the_registry_http_resource(tmp_path, monkeypatch):
    import dagster_community_components.resources.http_resource.component as hr
    srv, seen = _http_server()
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_HTTP_WEB_PFX", "UEZY")
    monkeypatch.setenv("ADF_HTTP_WEB_PFX_PASSWORD", "pw")
    got = []
    (tmp_path / "c.pem").write_text("cert", encoding="utf-8"); (tmp_path / "k.pem").write_text("key", encoding="utf-8")       # only read for https: the request here is plain http
    monkeypatch.setattr(hr, "_client_cert_pem_files", lambda pfx, password: got.append((pfx, password)) or (str(tmp_path / "c.pem"), str(tmp_path / "k.pem")))
    try:
        result = _http_factory(tmp_path, srv.server_port, {"authenticationType": "ClientCertificate", "embeddedCertData": {"type": "SecureString", "value": "x"},
                                                           "password": {"type": "SecureString", "value": "y"}, "enableServerCertificateValidation": False})
        assert "verify=False" in result.code
        assert "'ADF_HTTP_WEB_PFX': context.resources.adf_web.value" in result.code and "'ADF_HTTP_WEB_PFX_PASSWORD': context.resources.adf_web_password.value" in result.code
        res = _materialize(result, tmp_path, monkeypatch)
    finally:
        srv.shutdown()
    assert res.success and got == [("UEZY", "pw")] and (tmp_path / "got" / "people.csv").read_bytes() == _PEOPLE


def test_an_http_file_copy_dry_run_requests_nothing(tmp_path, monkeypatch):
    srv, seen = _http_server()
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    monkeypatch.delenv("ADF_HTTP_WEB_PASSWORD", raising=False)
    try:
        result = _http_factory(tmp_path, srv.server_port, {"authenticationType": "Basic", "userName": "etl", "password": {"type": "SecureString", "value": "x"}})
        res = _materialize(result, tmp_path, monkeypatch)
    finally:
        srv.shutdown()
    assert res.success and seen == [] and not (tmp_path / "got").exists()


@pytest.mark.parametrize("props, reason", [
    ({"authenticationType": "Windows", "userName": "d\\u"}, "HTTP authentication Windows is not carried over"),
    ({"authenticationType": "ClientCertificate", "certThumbprint": "AB12"}, "certThumbprint"),
    ({"authenticationType": "Anonymous", "authHeaders": {"X-Key": {"type": "SecureString", "value": "x"}}}, "authHeaders hold secure or dynamic values"),
], ids=["windows", "cert store", "secure auth header"])
def test_http_authentication_that_is_not_translated_stays_a_stub_with_the_reason(tmp_path, props, reason):
    result = _http_factory(tmp_path, 1, props)
    item = next(i for i in result.items if i.source == "Pull")
    assert item.status == "unmapped" and reason in " ".join(item.notes)



def test_rest_oauth2_client_credentials_posts_to_the_token_endpoint(tmp_path, monkeypatch):
    import io
    import adf_to_dagster.runtime as rt
    result = _rest_factory(tmp_path, 1, {"authenticationType": "OAuth2ClientCredential", "tokenEndpoint": "https://id.example.com/token", "clientId": "app",
                                         "clientSecret": {"type": "SecureString", "value": "x"}, "scope": "api.read"})
    assert ("auth={'type': 'OAuth2ClientCredential', 'token_url': 'https://id.example.com/token', 'client_id': 'app', "
            "'secret_env': 'ADF_REST_REST_CLIENT_SECRET', 'scope': 'api.read'}") in result.code
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_REST_REST_CLIENT_SECRET", "sec")
    calls = []
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=None: calls.append((req.full_url, req.data.decode())) or io.BytesIO(b'{"access_token": "tok"}'))
    h = rt.rest_auth_headers({"type": "OAuth2ClientCredential", "token_url": "https://id.example.com/token", "client_id": "app", "secret_env": "ADF_REST_REST_CLIENT_SECRET", "scope": "api.read"})
    assert h == {"Authorization": "Bearer tok"}
    assert calls == [("https://id.example.com/token", "grant_type=client_credentials&client_id=app&client_secret=sec&scope=api.read")]


def test_rest_user_assigned_managed_identity_reads_its_client_id(tmp_path, monkeypatch):
    import sys
    import types
    import adf_to_dagster.runtime as rt
    result = _rest_factory(tmp_path, 1, {"authenticationType": "ManagedServiceIdentity", "aadResourceId": "https://api.example.com",
                                         "credential": {"referenceName": "uami", "type": "CredentialReference"}})
    assert "auth={'type': 'MSI', 'resource': 'https://api.example.com', 'client_id_env': 'ADF_REST_REST_MI_CLIENT_ID'}" in result.code
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    seen = {}

    class DefaultAzureCredential:
        def __init__(self, **kw):
            seen.update(kw)

        def get_token(self, scope):
            seen["scope"] = scope
            return types.SimpleNamespace(token="tok")

    monkeypatch.setitem(sys.modules, "azure.identity", types.SimpleNamespace(DefaultAzureCredential=DefaultAzureCredential))
    auth = {"type": "MSI", "resource": "https://api.example.com", "client_id_env": "ADF_REST_REST_MI_CLIENT_ID"}
    monkeypatch.delenv("ADF_REST_REST_MI_CLIENT_ID", raising=False)
    with pytest.raises(Exception, match="ADF_REST_REST_MI_CLIENT_ID"):
        rt.rest_auth_headers(auth)
    monkeypatch.setenv("ADF_REST_REST_MI_CLIENT_ID", "uami-client")
    assert rt.rest_auth_headers(auth) == {"Authorization": "Bearer tok"}
    assert seen == {"managed_identity_client_id": "uami-client", "scope": "https://api.example.com/.default"}


def test_web_activity_user_assigned_identity_is_the_http_resource_s_managed_identity_with_its_client_id(tmp_path, monkeypatch):
    import adf_to_dagster.runtime as rt
    act = {"name": "Call", "type": "WebActivity", "typeProperties": {"url": "https://api.example.com/x", "method": "GET", "authentication": {
        "type": "UserAssignedManagedIdentity", "resource": "https://api.example.com", "credential": {"referenceName": "uami", "type": "CredentialReference"}}}}
    result = _fx(tmp_path, [act])
    assert "auth={'type': 'MSI', 'resource': 'https://api.example.com', 'client_id_env': 'ADF_WEB_P_CALL_MI_CLIENT_ID'}" in result.code
    monkeypatch.setenv("ADF_WEB_P_CALL_MI_CLIENT_ID", "uami-client")
    res = rt._http_resource({"type": "MSI", "resource": "https://api.example.com", "client_id_env": "ADF_WEB_P_CALL_MI_CLIENT_ID"}, 30)
    assert res.auth_type == "azure_managed_identity" and res.azure_managed_identity_client_id == "uami-client"


# ---- bugs a held-out public corpus exposed (2026-12-14: 158 GitHub repos never read before) ---------------------------------------------------------

def test_the_generated_project_ships_tzmap_so_time_zone_functions_load(tmp_path, monkeypatch):
    import sys
    from adf_to_dagster.convert import write_project
    act = {"name": "SetLocal", "type": "SetVariable", "typeProperties": {"variableName": "v", "value": {"type": "Expression",
           "value": "@convertFromUtc('2024-01-01T12:00:00Z', 'W. Europe Standard Time')"}}}
    result = _fx(tmp_path, [act], variables={"v": {"type": "String"}})
    write_project(result, tmp_path / "o", "p")
    assert (tmp_path / "o" / "src" / "p" / "tzmap.py").is_file()
    monkeypatch.syspath_prepend(str(tmp_path / "o" / "src"))
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    for k in [m for m in sys.modules if m == "p" or m.startswith("p.")]:
        monkeypatch.delitem(sys.modules, k)
    import importlib
    rt = importlib.import_module("p.runtime")
    assert rt.fx.convertfromutc("2024-01-01T12:00:00Z", "W. Europe Standard Time").startswith("2024-01-01T13:00:00")


def test_a_pipeline_name_ending_in_an_underscore_generates_valid_code(tmp_path):
    result = _fx(tmp_path, [{"name": "W", "type": "Wait", "typeProperties": {"waitTimeInSeconds": 1}}], name="test pipeline ")
    compile(result.code, "gen.py", "exec")
    assert "]_," not in result.code and "None_" not in result.code


@pytest.mark.parametrize("act, missing", [
    ({"name": "F", "type": "Filter", "typeProperties": {"condition": {"type": "Expression", "value": "@true"}}}, "items"),
    ({"name": "I", "type": "IfCondition", "typeProperties": {"ifTrueActivities": []}}, "expression"),
], ids=["filter without items", "if without expression"])
def test_an_unfinished_control_activity_is_a_stub_not_a_crash(tmp_path, act, missing):
    result = _fx(tmp_path, [act])
    stubs = result.meta["pipelines"]["P"]["stubs"]
    assert len(stubs) == 1 and f"has no {missing}" in stubs[0][2]


def test_replace_and_max_take_a_dry_run_stand_in(monkeypatch):
    import adf_to_dagster.runtime as rt
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    assert rt.fx.replace("a-b", "-", rt.DRY) == "a<dry>b"
    assert isinstance(rt.fx.max_([]), rt.Dry) and isinstance(rt.fx.min_([]), rt.Dry)
    monkeypatch.delenv("ADF_DRY_RUN")
    assert rt.fx.max_([3, 7]) == 7
    with pytest.raises(ValueError):
        rt.fx.max_([])                            # a real run fails, as ADF does on an empty array


def test_the_editor_s_lower_case_supportrfc5988_pagination_key_is_accepted(tmp_path):
    fx = tmp_path / "f"
    _rest_factory(tmp_path, 1, {"authenticationType": "Anonymous"})
    p = json.loads((fx / "pipeline" / "Pull.json").read_text(encoding="utf-8"))
    p["properties"]["activities"][0]["typeProperties"]["source"]["paginationRules"] = {"supportRFC5988": "true"}
    (fx / "pipeline" / "Pull.json").write_text(json.dumps(p), encoding="utf-8")
    result = convert(load(fx), pkg="p")
    assert not result.meta["pipelines"]["Pull"]["stubs"] and "pagination={'SupportRFC5988': 'true'}" in result.code


# ---- held-out stubs: the editor's service principal shape, activity('x') whole, unfinished activities ----------------------------------------------

def _web_sp(tmp_path, auth):
    fx = tmp_path / "w"
    (fx / "pipeline").mkdir(parents=True)
    acts = [{"name": "S", "type": "WebActivity", "typeProperties": {"url": "https://x.invalid/s", "method": "GET", "authentication": auth}}]
    (fx / "pipeline" / "Calls.json").write_text(json.dumps({"name": "Calls", "properties": {"activities": acts}}), encoding="utf-8")
    return convert(load(fx), pkg="p")


def test_web_service_principal_in_the_editor_s_shape_converts(tmp_path):
    r = _web_sp(tmp_path, {"type": "ServicePrincipal", "userTenant": "tid", "username": "app-id", "password": {"type": "SecureString", "value": "**********"},
                           "resource": "https://management.azure.com/"})
    assert r.meta["pipelines"]["Calls"]["stubs"] == []
    assert "'type': 'ServicePrincipal', 'tenant': 'tid', 'resource': 'https://management.azure.com/', 'client_id': 'app-id', 'secret_env': 'ADF_WEB_CALLS_S_CLIENT_SECRET'" in r.code
    assert "**********" not in r.code


def test_web_service_principal_certificate_converts_and_sends_a_bearer_token(tmp_path, monkeypatch):
    r = _web_sp(tmp_path, {"type": "ServicePrincipal", "userTenant": "tid", "username": "app-id", "resource": "https://management.azure.com/",
                           "pfx": {"type": "AzureKeyVaultSecret", "store": {"referenceName": "KV", "type": "LinkedServiceReference"}, "secretName": "cert"}})
    assert r.meta["pipelines"]["Calls"]["stubs"] == []
    assert ("'type': 'ServicePrincipalCert', 'tenant': 'tid', 'resource': 'https://management.azure.com/', 'client_id': 'app-id', "
            "'cert_env': 'ADF_WEB_CALLS_S_PFX', 'password_env': 'ADF_WEB_CALLS_S_PFX_PASSWORD'") in r.code
    assert r.meta["pipelines"]["Calls"]["uses_identity"]          # puts azure-identity in the generated pyproject
    import adf_to_dagster.runtime as rt
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    # registry 0.10.232: the resource's own azure_client_certificate auth (the token request itself runs in tests/test_registry_adoption_0_10_234.py, row 3)
    monkeypatch.setenv("X", "/certs/sp.pfx")
    monkeypatch.setenv("Y", "pw")
    res = rt._http_resource({"type": "ServicePrincipalCert", "tenant": "tid", "resource": "https://r/", "client_id": "app-id", "cert_env": "X", "password_env": "Y"}, 30)
    assert (res.auth_type, res.azure_tenant_id, res.azure_client_id, res.azure_client_certificate, res.azure_scope) == (
        "azure_client_certificate", "tid", "app-id", "/certs/sp.pfx", "https://r/.default")


def test_a_whole_activity_reference_is_its_name_status_output_and_error():
    import adf_to_dagster.runtime as rt
    from adf_to_dagster.expr import translate
    assert translate("@{activity('copy-CSV')}") == "fx.interp([ctx.activity_obj('copy-CSV')])"
    ctx = rt.Ctx.__new__(rt.Ctx)
    ctx.outputs, ctx.statuses, ctx.errors = {"Copy-CSV": {"rowsCopied": 3}}, {"Copy-CSV": "Succeeded"}, {}
    assert ctx.activity_obj("copy-csv") == {"activityName": "Copy-CSV", "status": "Succeeded", "output": {"rowsCopied": 3}}
    ctx.statuses["F"], ctx.errors["F"] = "Failed", "boom"
    assert ctx.activity_obj("F")["error"] == {"message": "boom", "errorCode": "ActivityFailed"}


@pytest.mark.parametrize("act, missing", [
    ({"name": "E", "type": "ExecutePipeline", "typeProperties": {"waitOnCompletion": True}}, "pipeline"),
    ({"name": "L", "type": "Lookup", "typeProperties": {"source": {"type": "AzureSqlSource", "sqlReaderQuery": "select 1"}}}, "dataset"),
], ids=["execute pipeline without a pipeline", "lookup without a dataset"])
def test_an_unfinished_activity_says_so(tmp_path, act, missing):
    result = _fx(tmp_path, [act])
    stubs = result.meta["pipelines"]["P"]["stubs"]
    assert len(stubs) == 1 and f"has no {missing} (an unfinished activity" in stubs[0][2]


def test_an_http_linked_service_url_over_its_own_parameters_takes_the_dataset_s_values(tmp_path, monkeypatch):
    """The course pattern: url "@{linkedService().sourceBaseURL}", the dataset passing it @dataset().baseURL, the Copy passing the dataset both parts."""
    srv, seen = _http_server()
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    E = lambda v: {"value": v, "type": "Expression"}
    try:
        _http_factory(tmp_path, srv.server_port, {"authenticationType": "Anonymous"})
        fx = tmp_path / "f"
        (fx / "linkedService" / "Web.json").write_text(json.dumps({"name": "Web", "properties": {"type": "HttpServer", "parameters": {"sourceBaseURL": {"type": "string"}},
            "typeProperties": {"url": "@{linkedService().sourceBaseURL}", "authenticationType": "Anonymous"}}}), encoding="utf-8")
        (fx / "dataset" / "Remote.json").write_text(json.dumps({"name": "Remote", "properties": {
            "linkedServiceName": {"referenceName": "Web", "type": "LinkedServiceReference", "parameters": {"sourceBaseURL": E("@dataset().baseURL")}},
            "parameters": {"relativeURL": {"type": "string"}, "baseURL": {"type": "string"}}, "type": "DelimitedText",
            "typeProperties": {"location": {"type": "HttpServerLocation", "relativeUrl": E("@dataset().relativeURL")}, "columnDelimiter": ",", "firstRowAsHeader": True}}}), encoding="utf-8")
        p = json.loads((fx / "pipeline" / "Pull.json").read_text(encoding="utf-8"))
        p["properties"]["activities"][0]["inputs"][0]["parameters"] = {"baseURL": f"http://127.0.0.1:{srv.server_port}/", "relativeURL": "files/people.csv"}
        (fx / "pipeline" / "Pull.json").write_text(json.dumps(p), encoding="utf-8")
        result = convert(load(fx), pkg="p")
        assert result.meta["pipelines"]["Pull"]["stubs"] == [], result.meta["pipelines"]["Pull"]["stubs"]
        res = _materialize(result, tmp_path, monkeypatch)
    finally:
        srv.shutdown()
    assert res.success and (tmp_path / "got" / "people.csv").read_bytes() == _PEOPLE and seen[-1]["path"] == "/files/people.csv"


def test_a_linked_service_parameter_default_is_used_when_the_dataset_passes_none(tmp_path):
    from adf_to_dagster.convert import PipeGen
    from adf_to_dagster.model import Dataset, Factory, LinkedService
    ls = LinkedService("Web", "HttpServer", {"url": "@{linkedService().base}api/"}, parameters={"base": {"type": "String", "defaultValue": "https://h/"}})
    g = PipeGen.__new__(PipeGen)
    assert eval(g._ls_value(ls, Dataset("D", "Json"), "dsv", ls.props["url"]), {"fx": __import__("adf_to_dagster.runtime", fromlist=["fx"]).fx}) == "https://h/api/"
    assert g._ls_value(ls, Dataset("D", "Json"), "dsv", "[parameters('u')]") is None


def test_get_metadata_column_count_and_structure_of_delimited_text_and_parquet(tmp_path, monkeypatch):
    import pandas as pd
    import adf_to_dagster.runtime as rt
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_FS_X", "{}")
    (tmp_path / "a.csv").write_text("id;name;amount\n1;ann;2.5\n", encoding="utf-8")
    pd.DataFrame({"id": [1], "amt": [2.5], "ok": [True], "name": ["x"]}).to_parquet(tmp_path / "b.parquet")
    ctx = rt.Ctx("P", {}, {}, {}, log=lambda m: None)
    o = rt.adf_get_metadata(ctx, "M", str(tmp_path / "a.csv"), "", ["columnCount", "structure", "exists"], fmt="DelimitedText", opts={"delimiter": ";", "header": True})
    assert o["columnCount"] == 3 and o["structure"] == [{"name": n, "type": "String"} for n in ("id", "name", "amount")] and o["exists"]
    o = rt.adf_get_metadata(ctx, "M", str(tmp_path / "b.parquet"), "", ["structure"], fmt="Parquet")
    assert o["structure"] == [{"name": "id", "type": "Int64"}, {"name": "amt", "type": "Double"}, {"name": "ok", "type": "Boolean"}, {"name": "name", "type": "String"}]


def test_get_metadata_structure_converts_over_a_file_dataset_and_stays_a_stub_over_json(tmp_path):
    fx = tmp_path / "g"
    for d in ("pipeline", "dataset", "linkedService"):
        (fx / d).mkdir(parents=True)
    (fx / "linkedService" / "Files.json").write_text(json.dumps({"name": "Files", "properties": {"type": "FileServer", "typeProperties": {"host": "/x"}}}), encoding="utf-8")
    for n, t in (("Csv", "DelimitedText"), ("Js", "Json")):
        (fx / "dataset" / f"{n}.json").write_text(json.dumps({"name": n, "properties": {"linkedServiceName": {"referenceName": "Files", "type": "LinkedServiceReference"},
            "type": t, "typeProperties": {"location": {"type": "FileServerLocation", "folderPath": "in", "fileName": "f"}, "firstRowAsHeader": True}}}), encoding="utf-8")
    acts = [{"name": f"M{n}", "type": "GetMetadata", "typeProperties": {"dataset": {"referenceName": n, "type": "DatasetReference"}, "fieldList": ["columnCount", "structure"]}}
            for n in ("Csv", "Js")]
    (fx / "pipeline" / "P.json").write_text(json.dumps({"name": "P", "properties": {"activities": acts}}), encoding="utf-8")
    result = convert(load(fx), pkg="p")
    stubs = result.meta["pipelines"]["P"]["stubs"]
    assert [s[1] for s in stubs] == ["MJs"] and "fmt='DelimitedText', opts={" in result.code


def _json_copy_factory(tmp_path, sink, *, coll=None):
    fx = tmp_path / "j"
    for d in ("pipeline", "dataset", "linkedService"):
        (fx / d).mkdir(parents=True, exist_ok=True)
    ref = lambda n: {"referenceName": n, "type": "LinkedServiceReference"}
    (fx / "linkedService" / "Files.json").write_text(json.dumps({"name": "Files", "properties": {"type": "FileServer", "typeProperties": {"host": "/x"}}}), encoding="utf-8")
    (fx / "linkedService" / "sqldb.json").write_text(json.dumps({"name": "sqldb", "properties": {"type": "AzureSqlDatabase", "typeProperties": {}}}), encoding="utf-8")
    (fx / "dataset" / "In.json").write_text(json.dumps({"name": "In", "properties": {"linkedServiceName": ref("Files"), "type": "Json",
        "typeProperties": {"location": {"type": "FileServerLocation", "folderPath": str(tmp_path / "src").replace("\\", "/"), "fileName": "emp.json"}}}}), encoding="utf-8")
    if sink == "csv":
        (fx / "dataset" / "Out.json").write_text(json.dumps({"name": "Out", "properties": {"linkedServiceName": ref("Files"), "type": "DelimitedText",
            "typeProperties": {"location": {"type": "FileServerLocation", "folderPath": str(tmp_path / "got").replace("\\", "/"), "fileName": "emp.csv"},
                               "columnDelimiter": ",", "firstRowAsHeader": True}}}), encoding="utf-8")
        snk = {"type": "DelimitedTextSink", "storeSettings": {"type": "FileServerWriteSettings"}, "formatSettings": {"type": "DelimitedTextWriteSettings", "fileExtension": ".csv"}}
    else:
        (fx / "dataset" / "Out.json").write_text(json.dumps({"name": "Out", "properties": {"linkedServiceName": ref("sqldb"), "type": "AzureSqlTable",
            "typeProperties": {"schema": "main", "table": "emp"}}}), encoding="utf-8")
        snk = {"type": "AzureSqlSink"}
    maps = [{"source": {"path": "$['EmployeeKey']"}, "sink": {"name": "EMPID", "type": "Int32"}},
            {"source": {"path": "$['Contact']['Email']"}, "sink": {"name": "EMPEMAIL", "type": "String"}}]
    if coll:
        maps.append({"source": {"path": "['sku']"}, "sink": {"name": "SKU"}})
    tr = {"type": "TabularTranslator", "mappings": maps, **({"collectionReference": coll} if coll else {})}
    (fx / "pipeline" / "P.json").write_text(json.dumps({"name": "P", "properties": {"activities": [{"name": "Cp", "type": "Copy",
        "inputs": [{"referenceName": "In", "type": "DatasetReference"}], "outputs": [{"referenceName": "Out", "type": "DatasetReference"}],
        "typeProperties": {"source": {"type": "JsonSource", "storeSettings": {"type": "FileServerReadSettings", "recursive": True}}, "sink": snk, "translator": tr}}]}}), encoding="utf-8")
    return convert(load(fx), pkg="p")


def test_a_json_file_with_path_mappings_copies_to_delimited_text(tmp_path, monkeypatch):
    import types as _types
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "emp.json").write_text(json.dumps([{"EmployeeKey": 1, "Contact": {"Email": "a@x"}}, {"EmployeeKey": 2, "Contact": {"Email": "b@x"}}], indent=2), encoding="utf-8")
    result = _json_copy_factory(tmp_path, "csv")
    assert result.meta["pipelines"]["P"]["stubs"] == []
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    mod = _types.ModuleType("gen")
    exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
    assert dg.materialize([mod.p], resources=getattr(mod, "ADF_RESOURCES", {})).success
    assert (tmp_path / "got" / "emp.csv").read_text(encoding="utf-8").splitlines() == ["EMPID,EMPEMAIL", "1,a@x", "2,b@x"]


def test_a_json_document_with_a_collection_reference_inserts_one_row_per_element(tmp_path, monkeypatch):
    import types as _types
    import adf_to_dagster.runtime as rt
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "emp.json").write_text(json.dumps({"EmployeeKey": 7, "Contact": {"Email": "c@x"}, "items": [{"sku": "A"}, {"sku": "B"}]}, indent=2), encoding="utf-8")
    result = _json_copy_factory(tmp_path, "sql", coll="$['items']")
    assert result.meta["pipelines"]["P"]["stubs"] == []
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE emp (EMPID INTEGER, EMPEMAIL TEXT, SKU TEXT)")
    con.commit(); con.close()
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setattr(rt, "_CONN_VALUES", {})
    monkeypatch.setenv("ADF_CONN_SQLDB", f"sqlite:///{db.as_posix()}")
    mod = _types.ModuleType("gen")
    exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
    assert dg.materialize([mod.p], resources=getattr(mod, "ADF_RESOURCES", {})).success
    assert sqlite3.connect(db).execute("SELECT * FROM emp ORDER BY SKU").fetchall() == [(7, "c@x", "A"), (7, "c@x", "B")]
