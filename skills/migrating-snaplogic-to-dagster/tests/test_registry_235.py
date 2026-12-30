"""Registry 0.10.235 adoption (templates PR #267): insert_rows(quote_identifiers=True) for PostgreSQL Insert (mixed-case names keep their case) and for
Snowflake / Oracle / SQL URL with Preserve case sensitivity; createTable on every family; execute(fetch_dicts=True, none_if_no_result_set=True) in
sl.sql_run, so Execute tells "no result set" from "no rows". Run on the released 0.10.235 with a fake psycopg2 connection and a real SQLite database."""
import json
import sqlite3

from snaplogic_to_dagster import runtime as sl
from test_convert import _lit, _snap, needs_dagster
from test_more_snaps import _gen
from test_more_snaps_3 import _expr_account
from test_registry_adoption import _with_account
from test_registry_resources import _convert, _fmt, _read, _run, _writer

PG = ("PG", "com-snaplogic-snap-api-sql-accounts-postgresdatabaseaccount")


def test_sql_run_tells_no_result_set_from_no_rows():
    class Res:
        def __init__(self, out):
            self.out, self.calls = out, []

        def execute(self, sql, **kw):
            self.calls.append(kw)
            return self.out
    for how in ("sqlurl", "dbapi", "ctx"):
        r = Res(None)
        assert sl.sql_run(r, how, "CREATE TABLE t (a int)") == ([], False)
        assert r.calls == [{"fetch_dicts": True, "none_if_no_result_set": True}]
        assert sl.sql_run(Res([]), how, "SELECT 1 WHERE false") == ([], True)
        assert sl.sql_run(Res([{"a": 1}]), how, "SELECT 1 AS a") == ([{"a": 1}], True)


def test_insert_quoting_per_family(tmp_path):
    def ins(cls, acct, extra=None):
        return _with_account(_snap("i", f"{cls}-insert", "Ins", {"schemaName": _lit("s"), "tableName": _lit("T"), "createTable": _lit(True), **(extra or {})},
                                   ins=("input0",), outs=()), *acct)
    cases = {"postgres": (PG, {}, "quote_identifiers=True)"),
             "snowflake": (("SF", "com-snaplogic-snap-api-sql-accounts-snowflakeazuredatabaseaccount"), {"preserveCaseSensistiveness": _lit(True)},
                           "quote_identifiers=True)"),
             "oracle": (("ORA", "com-snaplogic-snap-api-sql-accounts-oraclethindatabaseaccount"), {"preserveCaseSensistiveness": _lit(False)},
                        "quote_identifiers=False)"),
             "databricks": (("DBX", "com-snaplogic-snap-api-sql-accounts-databricks-databricksdatabaseaccount"), {}, "create_table=True)")}
    for fam, (acct, extra, want) in cases.items():
        out, proj = _convert(tmp_path / fam, {"g": _gen("g", [{"a": 1}]), "i": ins(fam, acct, extra)}, [("g", "output0", "i", "input0")])
        src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
        assert "sl.bound_insert(" in src and want in src and "sl.insert_sql(" not in src, (fam, src)
        todos = " ".join(t for o in proj.pipelines[0].outcomes for t in o.todos)
        assert "createTable: CREATE TABLE IF NOT EXISTS first" in todos and "here the table must already exist" not in todos, fam


_FAKE_PG = '''
import json, atexit
from dagster_community_components.resources.postgres_resource.component import PostgresResource
LOG = []
class Cur:
    def __init__(self): self.description = None
    def execute(self, sql, params=None):
        LOG.append([sql, params])
        self.description = [("id",)] if sql.lstrip().upper().startswith("SELECT") else None
    def executemany(self, sql, values): LOG.append([sql, [list(v) for v in values]])
    def fetchall(self): return []
    def __enter__(self): return self
    def __exit__(self, *a): return False
class Conn:
    def cursor(self): return Cur()
    def commit(self): pass
    def close(self): pass
PostgresResource.get_connection = lambda self: Conn()
atexit.register(lambda: print("SQL" + json.dumps(LOG)))
'''
PG_ENV = {"SL_POSTGRES_PG_HOST": "h", "SL_POSTGRES_PG_DATABASE": "d", "SL_POSTGRES_PG_USER": "u", "SL_POSTGRES_PG_PASSWORD": "p"}


@needs_dagster
def test_postgres_insert_keeps_mixed_case_names_through_insert_rows(tmp_path):
    snaps = {"g": _gen("g", [{"CustomerId": 1, "name": "a", "tags": ["x"]}]),
             "i": _with_account(_snap("i", "postgres-insert", "PgIns", {"schemaName": _lit('"public"'), "tableName": _lit('"public"."Orders"'),
                                                                        "createTable": _lit(True)}, ins=("input0",), outs=()), *PG)}
    out, _ = _convert(tmp_path, snaps, [("g", "output0", "i", "input0")])
    stdout = _run(tmp_path, out, "p1", _FAKE_PG, PG_ENV)
    log = json.loads(stdout.split("SQL", 1)[1].splitlines()[0])
    assert log[0][0].startswith('CREATE TABLE IF NOT EXISTS "public"."Orders" ("CustomerId" ')
    assert log[1] == ['INSERT INTO "public"."Orders" ("CustomerId", "name", "tags") VALUES (%s, %s, %s)', [[1, "a", '["x"]']]]


@needs_dagster
def test_postgres_execute_query_with_no_rows_runs_and_ddl_with_linked_output_gives_one_document(tmp_path):
    def ex(iid, sql):
        return _with_account(_snap(iid, "postgres-execute", "Ex" + iid, {"sqlStatement": _lit(sql), "passThrough": _lit(False)}), *PG)
    ok = {"q": ex("q", "SELECT id FROM t WHERE false"), "f": _fmt("f"), "w": _writer("w", "none.json")}
    out, _ = _convert(tmp_path / "ok", ok, [("q", "output0", "f", "input0"), ("f", "output0", "w", "input0")])
    _run(tmp_path / "ok", out, "p1", _FAKE_PG, PG_ENV)                     # a query that matched nothing runs: no caveat
    assert _read(tmp_path / "ok", "none.json") == [{}]                       # the empty-result document (Ignore empty result is off), as on Select
    ddl = {"q": ex("q", "CREATE TABLE t (id int)"), "f": _fmt("f"), "w": _writer("w", "ddl.json")}
    out, _ = _convert(tmp_path / "ddl", ddl, [("q", "output0", "f", "input0"), ("f", "output0", "w", "input0")])
    _run(tmp_path / "ddl", out, "p1", _FAKE_PG, PG_ENV)
    assert _read(tmp_path / "ddl", "ddl.json") == [{}]                       # no result set: the input under original, and here there is no input


@needs_dagster
def test_jdbc_insert_creates_the_table_on_sqlite(tmp_path):
    db = (tmp_path / "db.sqlite").as_posix()
    snaps = {"g": _gen("g", [{"id": 1, "Name": "a"}, {"id": 2, "Name": None}]),
             "i": _expr_account(_snap("i", "jdbc-insert", "Insert", {"schemaName": _lit(None), "tableName": _lit("NewT"), "createTable": _lit(True)},
                                      ins=("input0",), outs=()), "_db_acct")}
    out, _ = _convert(tmp_path, snaps, [("g", "output0", "i", "input0")])
    _run(tmp_path, out, "p1", "", {"SL_SQL_DB_ACCT_URL": f"sqlite:///{db}"})
    con = sqlite3.connect(db)
    assert con.execute('SELECT id, "Name" FROM "NewT" ORDER BY id').fetchall() == [(1, "a"), (2, None)]
