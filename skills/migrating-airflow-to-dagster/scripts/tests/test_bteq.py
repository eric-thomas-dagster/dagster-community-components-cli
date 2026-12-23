"""bteq.py and the Teradata plans: BTEQ dot-commands read, plain SQL run on the SQL resource (SQLite stand-in; no Teradata system), credentials never copied, blocking constructs named."""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import bteq as BQ  # noqa: E402
import convert_ir as C  # noqa: E402
import registry_map as RM  # noqa: E402
from test_convert_ir import dag, task  # noqa: E402
from test_provider_ops import op, ir_of  # noqa: E402
from test_registry_resources import _convert, _load, _run, reg207  # noqa: E402,F401
from test_registry_resources_194 import _reason, _steps  # noqa: E402,F401

PLAIN = """.LOGON tdhost/etl_user,S3cretPw!
.SET WIDTH 200
create table t (id integer, name text);
.IF ERRORCODE <> 0 THEN .QUIT 8
insert into t values (1, 'a;b');
.IF ERRORCODE <> 0 THEN .QUIT 8
/* a block comment; with a semicolon */
insert into t values (2, 'z');
.LOGOFF
.QUIT 0
"""


def test_parse_reads_logon_without_keeping_the_password_and_splits_sql():
    b = BQ.parse_bteq(PLAIN)
    assert b.logon == {"host": "tdhost", "user": "etl_user", "password_present": True} and "S3cretPw" not in json.dumps(b.__dict__)
    assert b.statements == ["create table t (id integer, name text)", "insert into t values (1, 'a;b')", "/* a block comment; with a semicolon */\ninsert into t values (2, 'z')"]
    assert b.error_checks == 2 and b.unchecked == 1 and b.ignored == [".SET WIDTH 200"] and not b.blocking
    parsed, why = BQ.bteq_plan(PLAIN)
    assert parsed is not None and why is None


@pytest.mark.parametrize("script,needle", [
    ("select 1;\n.IF ERRORCODE = 3807 THEN .GOTO done\ndrop table x;\n.LABEL done\n", "`.IF` with a condition other than"),
    ("select 1;\n.GOTO end\n.LABEL end\n", "`.GOTO` / `.LABEL`"),
    (".EXPORT REPORT FILE=out.txt\nselect * from t;\n.EXPORT RESET\n", "`.EXPORT`"),
    (".IMPORT DATA FILE=in.dat\nUSING (a INT)\ninsert into t values (:a);\n", "`.IMPORT`"),
    ("select 1;\n.IF ACTIVITYCOUNT = 0 THEN .QUIT 4\n", "`.IF` with a condition other than"),
    (".OS rm x\nselect 1;\n", "`.OS`"),
    ("USING (a INT) insert into t values (:a);\n", "USING clause"),
    ("insert into t values (?);\n", "`?` parameter marker"),
    (".SET RETLIMIT 5\nselect 1;\n", "`.SET RETLIMIT`"),
    ("select * from {{ params.t }};\n", "Jinja or shell variable"),
    (".REPEAT 3\nselect 1;\n", "`.REPEAT`"),
])
def test_each_blocking_construct_is_named_with_its_line(script, needle):
    parsed, why = BQ.bteq_plan(script)
    assert parsed is None and needle in why and "line " in why


def test_tpt_is_never_converted_and_its_constructs_are_named():
    tpt = """DEFINE JOB load_orders
DESCRIPTION 'x'
(
  DEFINE OPERATOR src TYPE DATACONNECTOR PRODUCER ATTRIBUTES (VARCHAR FileName = 'o.csv');
  DEFINE OPERATOR ld TYPE LOAD ATTRIBUTES (VARCHAR TargetTable = 'db.orders');
  APPLY ('INSERT INTO db.orders VALUES (:a);') TO OPERATOR (ld) SELECT * FROM OPERATOR (src);
);"""
    r = BQ.parse_tpt(tpt)
    assert r["job"] == "load_orders" and r["convertible"] is False and r["apply_blocks"] == 1
    assert [o["type"] for o in r["operators"]] == ["DATACONNECTOR PRODUCER", "LOAD"] and "DataConnector producer" in r["blocked_by"]


def test_redact_removes_passwords_from_logon_and_using_clauses():
    assert "S3cretPw" not in BQ.redact(PLAIN) and ".LOGON tdhost/etl_user,<redacted>" in BQ.redact(PLAIN)
    assert BQ.redact("CREATE USER u AS PASSWORD = 'abc';") == "CREATE USER u AS PASSWORD = <redacted>;"


def test_attached_source_for_a_stub_is_redacted_and_names_what_blocks():
    script = ".LOGON h/u,topsecret\nselect 1;\n.GOTO x\n.LABEL x\n"
    t = task("bt", "BteqOperator", args={"bteq": script, "ttu_conn_id": "ttu_default"}, template_fields={"bteq": script})
    att = C.attached_source(t)
    assert "topsecret" not in att["text"] and att["credentials_redacted"] is True
    assert att["bteq"]["plain_sql"] is False and "`.GOTO` / `.LABEL`" in att["bteq"]["blocked_by"]
    t2 = task("tp", "BteqOperator", args={"bteq": "DEFINE JOB j (DEFINE OPERATOR o TYPE EXPORT;);"}, template_fields={"bteq": "DEFINE JOB j (DEFINE OPERATOR o TYPE EXPORT;);"})
    assert C.attached_source(t2)["tpt"]["convertible"] is False


# ---- the converter -----------------------------------------------------------------------------------------------------------------------
def test_a_plain_bteq_script_runs_on_the_sql_resource_with_the_connection_by_name_only(tmp_path, monkeypatch, reg207):
    db = tmp_path / "td.db"
    t = op("bt", "BteqOperator", args={"bteq": PLAIN, "ttu_conn_id": "td_main", "remote_password": "RemotePw1"}, tf={"bteq": PLAIN})
    rep = _convert(tmp_path, ir_of(t), "pkgbq1")["dags"]["d1"]
    assert rep["output"] == "components" and rep["registry_resources"] == ["td_main__sql"] and "teradatasqlalchemy" in rep["requirements"]
    blob = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "pkgbq1").rglob("*") if p.is_file() and p.suffix in (".py", ".yaml", ".txt")) + json.dumps(rep)
    assert "S3cretPw" not in blob and "RemotePw1" not in blob                      # no credential from the script or the operator anywhere in the output
    assert 'connection_url_env_var: "TD_MAIN_URL"' in (tmp_path / "pkgbq1" / "defs" / "registry_resources" / "defs.yaml").read_text(encoding="utf-8")
    assert _reason(rep, "NOT copied") and _reason(rep, "no `.IF ERRORCODE` check") and _reason(rep, "formatting `.SET`") and _reason(rep, "remote host")
    monkeypatch.setenv("TD_MAIN_URL", f"sqlite:///{db}")
    _run(_load(tmp_path, "pkgbq1"))
    assert sorted(sqlite3.connect(db).execute("select id, name from t").fetchall()) == [(1, "a;b"), (2, "z")]


def test_a_blocked_bteq_script_keeps_the_stub_and_the_report_names_the_construct(tmp_path, reg207):
    script = ".LOGON h/u,pw\n.LABEL top\nselect 1;\n.IF ERRORCODE = 3807 THEN .GOTO top\n"          # a backward .GOTO (a loop): no conversion (a forward one runs on teradata_resource, 0.10.227)
    t = op("bt", "BteqOperator", args={"bteq": script, "ttu_conn_id": "td"}, tf={"bteq": script})
    rep = _convert(tmp_path, ir_of(t), "pkgbq2")["dags"]["d1"]
    assert rep["output"] == "python"
    stub = next(c for c in rep["caveats"] if c["kind"] == "stub")
    assert stub["attached_source"]["bteq"]["plain_sql"] is False and "pw" not in json.dumps(stub).replace("pwd", "")
    assert RM.plan_or_reason(t, repr)[1].startswith("BTEQ constructs with no conversion")


def test_teradata_operator_sql_and_the_ignored_argument_caveat(tmp_path, monkeypatch, reg207):
    db = tmp_path / "td2.db"
    sql = "create table u (k integer); insert into u values (7);"
    t = op("q", "TeradataOperator", args={"teradata_conn_id": "td_q", "sql": sql, "conn_id": "ignored_extra"}, tf={"sql": sql})
    rep = _convert(tmp_path, ir_of(t), "pkgbq3")["dags"]["d1"]
    assert rep["registry_resources"] == ["td_q__sql"] and _reason(rep, "`conn_id`")
    monkeypatch.setenv("TD_Q_URL", f"sqlite:///{db}")
    _run(_load(tmp_path, "pkgbq3"))
    assert sqlite3.connect(db).execute("select k from u").fetchall() == [(7,)]
    jinja = op("j", "TeradataOperator", args={"teradata_conn_id": "td_q", "sql": "select {{ ds }}"}, tf={"sql": "select {{ ds }}"})
    assert "Jinja" in RM.plan_or_reason(jinja, repr)[1]
    xc = op("x", "BteqOperator", args={"bteq": "select 1;", "xcom_push_flag": True}, tf={"bteq": "select 1;"})
    assert "xcom_push_flag" in RM.plan_or_reason(xc, repr)[1]
