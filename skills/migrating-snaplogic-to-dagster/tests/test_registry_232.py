"""Registry 0.10.232 adoption (templates PR #201; reference/component-wishlist-open.md, "Open asks found 2026-12-14"): Snowflake and Databricks Insert
through the resource's insert_rows() (driver binding, createTable applied), and a project with a Snowflake account that loads without dagster-snowflake.
Run against the released package with dagster_snowflake blocked and a fake Snowflake connection; no Snowflake or Databricks."""
import json

from snaplogic_to_dagster import runtime as sl
from test_convert import _ex, _lit, _snap, needs_dagster
from test_more_snaps import _gen
from test_more_snaps_3 import _expr_account
from test_registry_adoption import _with_account
from test_registry_resources import _convert, _run

SF = ("SF", "com-snaplogic-snap-api-sql-accounts-snowflakeazuredatabaseaccount")
DBX = ("DBX", "com-snaplogic-snap-api-sql-accounts-databricks-databricksdatabaseaccount")


class _Cur:
    def __init__(self, log):
        self.log, self.description = log, None

    def execute(self, sql, params=None):
        self.log.append(("execute", sql, params))

    def executemany(self, sql, values):
        self.log.append(("executemany", sql, [list(v) for v in values]))

    def fetchall(self):
        return []

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Conn:
    def __init__(self, log):
        self.log = log

    def cursor(self):
        return _Cur(self.log)

    def commit(self):
        self.log.append(("commit",))

    def close(self):
        pass


def test_bound_insert_uses_insert_rows_and_a_dotted_schema_the_literal_insert():
    calls, log = [], []

    class Res:
        def insert_rows(self, schema, table, rows, create_table=False):
            calls.append((schema, table, rows, create_table))
            return len(rows)

        def execute(self, sql, **kw):                     # sl.sql_run (registry 0.10.235: none_if_no_result_set)
            log.append(("execute", sql, None))
            return None

    rows = [{"a": 1, "b": {"x": 1}}]
    assert sl.bound_insert(Res(), "dbapi", "ops", "stg", rows, "`", create_table=True) == 1
    assert calls == [("ops", "stg", rows, True)]
    assert sl.bound_insert(Res(), "dbapi", "hive_metastore.ops", "stg", rows, "`", create_table=True) == 1           # insert_rows would quote it as one name
    assert calls == [("ops", "stg", rows, True)]
    assert log[0] == ("execute", "INSERT INTO `hive_metastore`.`ops`.`stg` (`a`, `b`) VALUES\n(1, '{\"x\": 1}')", None)
    assert sl.bound_insert(Res(), "dbapi", "ops", "stg", [], "`") == 0 and len(calls) == 1


def test_snowflake_and_databricks_insert_emit_insert_rows(tmp_path):
    snaps = {"g": _gen("g", [{"id": 1}]),
             "i": _expr_account(_snap("i", "snowflake-insert", "SfIns", {"schemaName": _ex("_schema_name"), "tableName": _ex("_table_name"), "createTable": _lit(True),
                                                                        "isIcebergTable": _lit(False)}, ins=("input0",), outs=()), "_snowflake_acct"),
             "d": _with_account(_snap("d", "databricks-insert", "DbxIns", {"databaseName": _lit("ops"), "tableName": _lit("stg"), "catalogName": _lit("hive_metastore"),
                                                                           "useUnityCatalog": _lit(False)}, ins=("input0",), outs=()), *DBX)}
    out, proj = _convert(tmp_path, snaps, [("g", "output0", "i", "input0"), ("g", "output0", "d", "input0")], params=[("schema_name", "S"), ("table_name", "T")])
    src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    assert "'ctx', schema, table, rows, None, create_table=True, quote_identifiers=False)" in src
    assert "sl.bound_insert(context.resources.sl_databricks_dbx, 'dbapi', schema, table, rows, '`', create_table=False)" in src
    todos = " ".join(t for o in proj.pipelines[0].outcomes for t in o.todos)
    assert "createTable: CREATE TABLE IF NOT EXISTS first" in todos and "here the table must already exist" not in todos
    assert '"dagster-community-components>=0.10.235"' in (out / "pyproject.toml").read_text(encoding="utf-8")


# The generated project, with dagster_snowflake blocked (the stand-in loads) and the stand-in's connection replaced by a recording fake.
_FAKE_SF = '''
import sys, json, contextlib
sys.modules["dagster_snowflake"] = None
from dagster_community_components.resources.snowflake_resource import component as sfc
LOG = []
class Cur:
    description = None
    def execute(self, sql, params=None): LOG.append([sql, params])
    def executemany(self, sql, values): LOG.append([sql, [list(v) for v in values]])
    def close(self): pass
class Conn:
    def cursor(self): return Cur()
@contextlib.contextmanager
def fake(self, raw_conn=True):
    yield Conn()
sfc._DeferredSnowflakeResource.get_connection = fake
import atexit
atexit.register(lambda: print("SQL" + json.dumps(LOG)))
'''


@needs_dagster
def test_snowflake_insert_runs_through_insert_rows_with_create_table(tmp_path):
    snaps = {"g": _gen("g", [{"ID": 1, "NAME": "a", "TAGS": ["x"]}, {"ID": 2, "NAME": None, "TAGS": []}]),
             "i": _with_account(_snap("i", "snowflake-insert", "SfIns", {"schemaName": _lit("STAGE"), "tableName": _lit("ORDERS"), "createTable": _lit(True),
                                                                       "isIcebergTable": _lit(False)}, ins=("input0",), outs=()), *SF)}
    out, _ = _convert(tmp_path, snaps, [("g", "output0", "i", "input0")])
    env = {"SL_SNOWFLAKE_SF_ACCOUNT": "acct", "SL_SNOWFLAKE_SF_USER": "u", "SL_SNOWFLAKE_SF_PASSWORD": "p"}
    stdout = _run(tmp_path, out, "p1", _FAKE_SF, env)
    log = json.loads(stdout.split("SQL", 1)[1].splitlines()[0])
    assert log[0][0].startswith("CREATE TABLE IF NOT EXISTS STAGE.ORDERS (ID ") and "NAME " in log[0][0] and "TAGS " in log[0][0]
    assert log[1] == ["INSERT INTO STAGE.ORDERS (ID, NAME, TAGS) VALUES (%s, %s, %s)", [[1, "a", '["x"]'], [2, None, "[]"]]]


@needs_dagster
def test_snowflake_project_loads_without_dagster_snowflake_and_a_call_names_the_install(tmp_path):
    snaps = {"e": _with_account(_snap("e", "snowflake-execute", "SfExec", {"sqlStatement": _lit("select 1"), "passThrough": _lit(False)}, outs=()), *SF)}
    out, _ = _convert(tmp_path, snaps, [])
    env = {"SL_SNOWFLAKE_SF_ACCOUNT": "acct", "SL_SNOWFLAKE_SF_USER": "u", "SL_SNOWFLAKE_SF_PASSWORD": "p"}
    stdout = _run(tmp_path, out, "p1", "import sys\nsys.modules['dagster_snowflake'] = None\n", env, expect_ok=False)          # loads, then the call fails
    assert "pip install dagster-snowflake" in stdout, stdout[-2000:]


# ---- 2026-12-12 ask (released in 0.10.227): Salesforce "Include deleted records" -> soql / bulk_query include_deleted (the key read from corpus exports) --
_FAKE_SF_GET = '''
import json
from dagster_community_components.resources.salesforce_resource.component import SalesforceResource
PATHS = []
def _get(self, path, **params):
    PATHS.append(path)
    return {"records": [{"Id": "001A", "IsDeleted": True}], "done": True}
SalesforceResource._get = _get
SalesforceResource._login = lambda self: {"access_token": "AT", "instance_url": "http://sf.invalid"}
import atexit
atexit.register(lambda: print("PATHS" + json.dumps(PATHS)))
'''


@needs_dagster
def test_salesforce_include_deleted_queries_query_all(tmp_path):
    from test_registry_resources import SF_ENV, _fmt, _read
    from test_more_snaps import _writer
    acct = ("SF Prod", "com-snaplogic-snaps-salesforce-salesforceoauth2account")
    snaps = {"q": _with_account(_snap("q", "salesforce-query", "SOQL", {"soqlQuery": _lit("SELECT Id, IsDeleted FROM Account"), "includeDeleted": _lit(True)}), *acct),
             "f": _fmt("f"), "w": _writer("w", "deleted.json")}
    out, proj = _convert(tmp_path, snaps, [("q", "output0", "f", "input0"), ("f", "output0", "w", "input0")])
    src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    assert "include_deleted=True))" in src
    assert {o.label: o.status for o in proj.pipelines[0].outcomes}["SOQL"] != "stub"
    stdout = _run(tmp_path, out, "p1", _FAKE_SF_GET, SF_ENV)
    assert json.loads(stdout.split("PATHS", 1)[1].splitlines()[0]) == ["/queryAll"]
    assert _read(tmp_path, "deleted.json") == [{"Id": "001A", "IsDeleted": True}]


def test_salesforce_include_deleted_false_keeps_query(tmp_path):
    acct = ("SF Prod", "com-snaplogic-snaps-salesforce-salesforceoauth2account")
    snaps = {"r": _with_account(_snap("r", "salesforce-read", "Read", {"objectType": _lit("Account"), "includeDeleted": _lit(False), "salesforceApi": _lit("Bulk API")}),
                                *acct)}
    out, proj = _convert(tmp_path, snaps, [])
    src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    assert ".bulk_query(sl.soql_all_fields(" in src and "include_deleted" not in src
    assert {o.label: o.status for o in proj.pipelines[0].outcomes}["Read"] != "stub"
