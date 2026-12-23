"""Third batch: Oracle / generic JDBC / MySQL / PostgreSQL / Databricks SQL snaps (accounts named by an expression mapped from the snap's family), S3 snaps,
XML Parser / Formatter and REST Post. The JDBC snaps run for real on Dagster against SQLite through the registry SQLUrlResourceComponent."""
import json
import os
import subprocess

import yaml

from snaplogic_to_dagster.convert import STUB, UNSUPPORTED, convert_files
from snaplogic_to_dagster import runtime as sl
from test_convert import REG_PY, _ex, _lit, _slp, _snap, needs_dagster
from test_more_snaps import _RUN, _gen, _writer
from test_registry_adoption import _with_account
from test_registry_resources import _fmt


def _expr_account(snap: dict, expr: str) -> dict:
    snap["property_map"]["account"] = {"account_ref": {"value": expr, "expression": True}}       # as exported when a parameter names the account
    return snap


def _jdbc_project(tmp_path):
    p = {
        "g": _gen("g", [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]),
        "mk": _expr_account(_snap("mk", "jdbc-execute", "Create", {"sqlStatement": _lit("CREATE TABLE IF NOT EXISTS t3 (id INTEGER)"),
                                                                   "passThrough": _lit(False)}, outs=()), "_db_acct"),
        "ins": _expr_account(_snap("ins", "jdbc-insert", "Insert", {"schemaName": _lit(None), "tableName": _lit("t2")}, ins=("input0",), outs=()), "_db_acct"),
    }
    q = {
        "sel": _expr_account(_snap("sel", "jdbc-select", "Select", {"tableName": _lit("t"), "whereClause": _lit("id > 1"), "passThrough": _lit(False)}), "_db_acct"),
        "f": _fmt("f"), "w": _writer("w", "out/rows.json"),
        "g2": _gen("g2", [{"n": 5}]),
        "ex": _expr_account(_snap("ex", "jdbc-execute", "Count", {"sqlStatement": _ex("'SELECT COUNT(*) AS c, ' + $n + ' AS n FROM t'"), "passThrough": _lit(False)},
                                  ins=("input0",)), "_db_acct"),
        "f2": _fmt("f2"), "w2": _writer("w2", "out/count.json"),
    }
    (tmp_path / "load.slp").write_text(json.dumps(_slp(p, [("g", "output0", "ins", "input0")])), encoding="utf-8")
    (tmp_path / "read.slp").write_text(json.dumps(_slp(q, [("sel", "output0", "f", "input0"), ("f", "output0", "w", "input0"), ("g2", "output0", "ex", "input0"),
                                                           ("ex", "output0", "f2", "input0"), ("f2", "output0", "w2", "input0")])), encoding="utf-8")
    out = tmp_path / "out"
    return out, convert_files([tmp_path / "load.slp", tmp_path / "read.slp"], out)


def test_database_family_snaps_are_converted(tmp_path):
    out, proj = _jdbc_project(tmp_path)
    st = {o.label: o.status for r in proj.pipelines for o in r.outcomes}
    assert all(st[k] == "native-with-todo" for k in ("Create", "Insert", "Select", "Count")), st
    doc = yaml.safe_load((out / "src/snaplogic_project/defs/resources/sl_sql_db_acct/defs.yaml").read_text(encoding="utf-8"))
    assert doc["type"] == "dagster_community_components.SQLUrlResourceComponent" and doc["attributes"]["connection_url_env_var"] == "SL_SQL_DB_ACCT_URL"
    # Oracle / Postgres / Databricks / MySQL map to their registry resources the same way
    snaps = {"o": _expr_account(_snap("o", "oracle-execute", "Ora", {"sqlStatement": _lit("SELECT 1 FROM dual")}, outs=()), "_ORACLE_ACCT"),
             "p": _with_account(_snap("p", "postgres-select", "Pg", {"schemaName": _lit('"public"'), "tableName": _lit('"public"."e"')}, outs=()),
                                "PG", "com-snaplogic-snap-api-sql-accounts-postgresdatabaseaccount"),
             "d": _with_account(_snap("d", "databricks-multiexecute", "Dbx", {"sqlStatements": {"value": [{"sqlStatement": _lit("DELETE FROM x")},
                                                                                                          {"sqlStatement": _lit("SELECT 1")}]}}, outs=()),
                                "DBX", "com-snaplogic-snap-api-sql-accounts-databricks-databricksdatabaseaccount"),
             "m": _expr_account(_snap("m", "mysql-select", "My", {"schemaName": _lit("s"), "tableName": _lit("t")}, outs=()), "_Mysql_Acct")}
    (tmp_path / "db.slp").write_text(json.dumps(_slp(snaps, [])), encoding="utf-8")
    out2 = tmp_path / "o2"
    p2 = convert_files([tmp_path / "db.slp"], out2)
    assert {o.label: o.status for o in p2.pipelines[0].outcomes} == {"Ora": "native-with-todo", "Pg": "native-with-todo", "Dbx": "native-with-todo", "My": "native-with-todo"}
    kinds = {d.name: yaml.safe_load((d / "defs.yaml").read_text(encoding="utf-8"))["type"].rsplit(".", 1)[-1]
             for d in (out2 / "src/snaplogic_project/defs/resources").iterdir()}
    assert kinds == {"sl_oracle_oracle_acct": "OracleResourceComponent", "sl_postgres_pg": "PostgresResourceComponent",
                     "sl_databricks_dbx": "DatabricksSqlResourceComponent", "sl_sql_mysql_acct": "SQLUrlResourceComponent"}


@needs_dagster
def test_jdbc_snaps_run_against_sqlite(tmp_path):
    out, _ = _jdbc_project(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    db = (tmp_path / "db.sqlite").as_posix()
    import sqlite3
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE t (id INTEGER, name TEXT); INSERT INTO t VALUES (1, 'a'), (2, 'b'); CREATE TABLE t2 (id INTEGER, name TEXT);")
    con.commit()
    con.close()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home),
         "SL_SQL_DB_ACCT_URL": f"sqlite:///{db}"}
    p = subprocess.run([str(REG_PY), "-c", _RUN], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert r["success"], r["fail"]
    f = tmp_path / "files/out"
    assert json.loads((f / "rows.json").read_text(encoding="utf-8")) == [{"id": 2, "name": "b"}]
    assert json.loads((f / "count.json").read_text(encoding="utf-8")) == [{"c": 2, "n": 5}]
    con = sqlite3.connect(db)
    assert sorted(con.execute("SELECT id, name FROM t2").fetchall()) == [(1, "a"), (2, "b")]                   # Insert
    assert con.execute("SELECT name FROM sqlite_master WHERE name = 't3'").fetchall() == [("t3",)]            # Execute (DDL)
    con.close()


def test_xml_s3_and_rest_post(tmp_path):
    b = sl.Blob(b'<r><CustomerService id="1"><n>a</n><n>b</n></CustomerService><x>t</x></r>')
    assert sl.xml_parse([b], None) == [{"r": {"CustomerService": {"@id": "1", "n": ["a", "b"]}, "x": "t"}}]
    assert sl.xml_parse([b], "CustomerService") == [{"CustomerService": {"@id": "1", "n": ["a", "b"]}}]
    assert sl.xml_parse([b], "/r/x") == [{"x": "t"}]
    back = sl.xml_format([{"r": {"@a": 1, "n": ["a", "b"], "m": {"$": "x", "@k": "v"}}}], None)[0].data
    assert back == b'<?xml version="1.0" encoding="UTF-8"?><r a="1"><n>a</n><n>b</n><m k="v">x</m></r>'
    assert sl.xml_parse([sl.Blob(back)], None) == [{"r": {"@a": "1", "n": ["a", "b"], "m": {"@k": "v", "$": "x"}}}]
    assert sl.s3_parts("s3:///bkt@s3.us-east-2.amazonaws.com/a/b.csv") == ("bkt", "a/b.csv")
    assert sl.s3_parts("s3://bkt/a.csv") == ("bkt", "a.csv") and sl.s3_parts("s3:///bkt/k") == ("bkt", "k")
    s3 = ("_s3Acct", "com-snaplogic-snaps-binary-binarys3account")
    snaps = {"g": _gen("g", [{"a": 1}]), "f": _fmt("f"),
             "w": _with_account(_snap("w", "binary-s3filewriter", "S3W", {"filename": _lit("s3:///bkt@s3.us-east-2.amazonaws.com/x.json"), "fileAction": _lit("OVERWRITE"),
                                                                           "acl": {"value": []}}, ins=("input0",), outs=()), *s3),
             "r": _with_account(_snap("r", "binary-s3filereader", "S3R", {"filePath": _lit("s3:///bkt/x.json")}), *s3),
             "u": _expr_account(_snap("u", "s3-s3upload", "Up", {"bucket": _lit("bkt"), "objectKey": _lit("k"), "acl": {"value": []}, "cannedACL": _lit("None")},
                                      ins=("input0",)), "_AWS_CONN_ACCOUNT"),
             "dl": _snap("dl", "s3-s3download", "Down", {"bucket": _lit("bkt"), "objectKey": _lit("k")}),
             "xp": _snap("xp", "transform-xmlparser", "XP", {"SplitterExpression": _lit("CustomerService"), "namespaceContext": {"value": []}}, ins=("input0",)),
             "xf": _snap("xf", "transform-xmlformatter", "XF", {"root": _lit(None)}, ins=("input0",)),
             "rp": _snap("rp", "rest-post", "Post", {"serviceUrl": _lit("https://api.example.test/pets"), "entity": _ex("$"), "header": {"value": []},
                                                     "uploadFiles": {"value": [{"uploadFile": {"value": None}}]}}, ins=("input0",))}
    links = [("g", "output0", "f", "input0"), ("f", "output0", "w", "input0"), ("r", "output0", "xp", "input0"), ("g", "output0", "xf", "input0"),
             ("xf", "output0", "u", "input0"), ("g", "output0", "rp", "input0")]
    (tmp_path / "p.slp").write_text(json.dumps(_slp(snaps, links)), encoding="utf-8")
    out = tmp_path / "out"
    proj = convert_files([tmp_path / "p.slp"], out)
    st = {o.label: o.status for o in proj.pipelines[0].outcomes}
    assert all(st[k] not in (STUB, UNSUPPORTED) for k in ("S3W", "S3R", "Up", "Down", "XP", "XF", "Post")), st
    res = {d.name for d in (out / "src/snaplogic_project/defs/resources").iterdir()}
    assert "sl_s3_aws_conn_account" in res and "sl_s3_s3acct" in res


def test_snowflake_elt_and_quoted_inserts(tmp_path):
    assert sl.insert_sql("cat.db", "t", [{"a": 1, "b": "x'y"}], "`") == "INSERT INTO `cat`.`db`.`t` (`a`, `b`) VALUES\n(1, 'x''y')"
    assert sl.insert_sql("S", "my t", [{"A": None}], None) == 'INSERT INTO S."my t" (A) VALUES\n(NULL)'
    sf = ("SF", "com-snaplogic-snap-api-sql-accounts-snowflakeazuredatabaseaccount")
    snaps = {"e": _with_account(_snap("e", "snowflake-execute", "SfExec", {"sqlStatement": _lit("show databases;"), "passThrough": _lit(False)}), *sf),
             "s": _with_account(_snap("s", "snowflake-select", "SfSel", {"schemaName": _lit("TPCH"), "tableName": _lit("CUSTOMER"), "whereClause": _lit("C_CUSTKEY<=100")}), *sf),
             "i": _expr_account(_snap("i", "snowflake-insert", "SfIns", {"schemaName": _ex("_schema_name"), "tableName": _ex("_table_name"), "createTable": _lit(True),
                                                                        "isIcebergTable": _lit(False)}, ins=("input0",), outs=()), "_snowflake_acct"),
             "di": _with_account(_snap("di", "databricks-insert", "DbxIns", {"databaseName": _lit("ops"), "tableName": _lit("stg"), "catalogName": _lit("hive_metastore"),
                                                                            "useUnityCatalog": _lit(False)}, ins=("input0",), outs=()),
                                 "DBX", "com-snaplogic-snap-api-sql-accounts-databricks-databricksdatabaseaccount"),
             "es": _snap("es", "elt-eltselect", "EltSel", {"databaseName": _lit(None), "schemaName": _lit('"M"'), "tableName": _lit('"M"."T"'), "enableSqlQuery": _lit(False),
                                                         "viewTableMapping": {"value": []}}),
             "et": _snap("et", "elt-elttransform", "EltT", {"mappingTable": {"value": [{"sourceSqlExpression": _lit('LOWER("city")'), "targetSqlExpression": _lit("lcity")}]},
                                                          "passThrough": _lit(True)}, ins=("input0",)),
             "f": _fmt("f"), "w": _writer("w", "out/elt.json")}
    links = [("s", "output0", "i", "input0"), ("s", "output0", "di", "input0"), ("es", "output0", "et", "input0"), ("et", "output0", "f", "input0"), ("f", "output0", "w", "input0")]
    (tmp_path / "p.slp").write_text(json.dumps(_slp(snaps, links, params=[("schema_name", "S"), ("table_name", "T")])), encoding="utf-8")
    out = tmp_path / "out"
    proj = convert_files([tmp_path / "p.slp"], out)
    st = {o.label: o.status for o in proj.pipelines[0].outcomes}
    assert all(st[k] == "native-with-todo" for k in ("SfExec", "SfSel", "SfIns", "DbxIns", "EltSel", "EltT")), st
    src = (out / "src/snaplogic_project/defs/p/p.py").read_text(encoding="utf-8")
    assert "sl.sql_run(context.resources.sl_snowflake_sf, 'ctx'," in src and "rows, '`', create_table=False)" in src and "create_table=True, quote_identifiers=False)" in src
    assert "'*, LOWER(\"city\") AS lcity'" in src


@needs_dagster
def test_elt_select_and_transform_compose_sql_on_dagster(tmp_path):
    snaps = {"es": _snap("es", "elt-eltselect", "EltSel", {"databaseName": _lit(None), "schemaName": _lit('"M"'), "tableName": _lit('"M"."T"'),
                                                          "enableSqlQuery": _lit(False), "viewTableMapping": {"value": []}}),
             "et": _snap("et", "elt-elttransform", "EltT", {"mappingTable": {"value": [{"sourceSqlExpression": _lit('LOWER("city")'), "targetSqlExpression": _lit("lcity")}]},
                                                          "passThrough": _lit(True)}, ins=("input0",)),
             "f": _fmt("f"), "w": _writer("w", "out/elt.json")}
    (tmp_path / "p.slp").write_text(json.dumps(_slp(snaps, [("es", "output0", "et", "input0"), ("et", "output0", "f", "input0"), ("f", "output0", "w", "input0")])),
                                    encoding="utf-8")
    out = tmp_path / "out"
    convert_files([tmp_path / "p.slp"], out)
    home = tmp_path / "home"
    home.mkdir()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home)}
    p = subprocess.run([str(REG_PY), "-c", _RUN], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert r["success"], r["fail"]
    assert json.loads((tmp_path / "files/out/elt.json").read_text(encoding="utf-8")) == [{"SQL": 'SELECT *, LOWER("city") AS lcity FROM (SELECT * FROM "M"."T")'}]


def test_snowflake_project_declares_its_client_package(tmp_path):
    """A real Snowflake call needs dagster_snowflake (the component imports it on first use since 0.10.232): the project lists it, and CONNECTIONS.md says so."""
    snaps = {"e": _with_account(_snap("e", "snowflake-execute", "SfExec", {"sqlStatement": _lit("select 1"), "passThrough": _lit(False)}, outs=()),
                                "SF", "com-snaplogic-snap-api-sql-accounts-snowflakeazuredatabaseaccount")}
    (tmp_path / "p.slp").write_text(json.dumps(_slp(snaps, [])), encoding="utf-8")
    out = tmp_path / "out"
    convert_files([tmp_path / "p.slp"], out)
    assert '"dagster-snowflake"' in (out / "pyproject.toml").read_text(encoding="utf-8")
    conn = (out / "CONNECTIONS.md").read_text(encoding="utf-8")
    assert "needs the dagster-snowflake package" in conn and "the project loads without it" in conn and "pip install -e ." in conn and "no converted snap uses it yet" not in conn
    assert "stops the whole project" not in conn and "the project loads without them" in conn          # header: lazy imports since 0.10.232
