"""Operating a converted factory: activity timeouts, tumbling window dependencies, delay and concurrency, global parameters, linked services as resources, and
data flow Assert / Validation as asset checks."""
import json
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
    (fx / "pipeline" / f"{name}.json").write_text(json.dumps({"name": name, "properties": {"activities": acts, "parameters": params or {}, "variables": variables or {}}}))
    for t in triggers:
        (fx / "trigger" / f"{t['name']}.json").write_text(json.dumps(t))
    for ls in linked:
        (fx / "linkedService" / f"{ls['name']}.json").write_text(json.dumps(ls))
    if factory:
        (fx / "factory" / "fac.json").write_text(json.dumps(factory))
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
    (tmp_path / "ARMTemplateForFactory.json").write_text(json.dumps(arm))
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
        (fx / "pipeline" / f"{p}.json").write_text(json.dumps({"name": p, "properties": {"activities": [{"name": "A", "type": "Wait", "typeProperties": {"waitTimeInSeconds": 0}}]}}))
    (fx / "trigger" / "T.json").write_text(json.dumps(_tw("T", "P", **t_props)))
    if t2_props is not None:
        (fx / "trigger" / "T2.json").write_text(json.dumps(_tw("T2", "Q", **t2_props)))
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
    (tmp_path / "in" / "sales.csv").write_text("id,region\n1,east\n2,west\n3,east\n")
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
    (tmp_path / "in" / "sales.csv").write_text("id,region\n1,east\n1,west\n")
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
                                                                                 "type": "AzureSqlTable", "typeProperties": {"schema": "dbo", "table": "t"}}}))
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
    (fx / "linkedService" / "Rest.json").write_text(json.dumps({"name": "Rest", "properties": {"type": "RestService", "typeProperties": {"url": f"http://127.0.0.1:{port}", **ls_props}}}))
    for ls in linked:
        (fx / "linkedService" / f"{ls['name']}.json").write_text(json.dumps(ls))
    (fx / "linkedService" / "Files.json").write_text(json.dumps({"name": "Files", "properties": {"type": "FileServer", "typeProperties": {"host": "/x"}}}))
    (fx / "dataset" / "Api.json").write_text(json.dumps({"name": "Api", "properties": {"linkedServiceName": ref("Rest"), "type": "RestResource", "typeProperties": {"relativeUrl": "/items"}}}))
    (fx / "dataset" / "Out.json").write_text(json.dumps({"name": "Out", "properties": {"linkedServiceName": ref("Files"), "type": "Json", "parameters": {"Folder": {"type": "String"}},
        "typeProperties": {"location": {"type": "FileServerLocation", "folderPath": E("@dataset().Folder"), "fileName": "items.json"}}}}))
    (fx / "pipeline" / "Pull.json").write_text(json.dumps({"name": "Pull", "properties": {"parameters": {"dst": {"type": "String"}}, "activities": [
        {"name": "Get", "type": "Copy", "inputs": [{"referenceName": "Api", "type": "DatasetReference"}],
         "outputs": [{"referenceName": "Out", "type": "DatasetReference", "parameters": {"Folder": E("@pipeline().parameters.dst")}}],
         "typeProperties": {"source": {"type": "RestSource", "requestMethod": "GET"}, "sink": {"type": "JsonSink"}}}]}}))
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
    assert res.success and (tmp_path / "got" / "items.json").read_text() == '{"a": 1}'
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
