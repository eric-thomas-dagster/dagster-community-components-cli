"""The guard's input checks: which hosts a connection value reaches, what a filter, a path, a requirement line or a repo list may contain, and what a report may carry. Each group is named by what it checks:

  prod_guard      the host a driver really connects to (query `host=`, comma host lists, empty authority, `@` parser differentials), `jdbc:` / DSN / ODBC / `//host` values, variable names that
                  hid a host from the check (`DB_PRIVATE_HOST`, `DB_ADDR`, `KAFKA_BROKERS`), `.local` and vendor `dev.` names
  compare_outputs the `--where` allowlist (backslash, `#`, `E'`, `$$`, unicode quotes, ...), bound `--where-col` / `--where-value` parameters, the MySQL read-only session, the guard call by value
  static_ir       symlinks out of the repository are not read into the IR (`.py`, dag-factory YAML, gusty YAML) and oversized files are skipped
  convert_ir      `source_files` keys that climb out of the temporary folder are refused; DAG ids / task ids that collide after `safe()` are deferred, not overwritten; generated paths stay in the output
  bteq            `redact` removes quoted, spaced and `;`-containing passwords and quoted users
  eval_behavior   requirement lines are validated, installs are opt-in, wheels only, run in the guard's child environment
  eval_corpus     repo-list names and `owner/repo` are validated and the clone has hooks and submodules off
  provider_ops_more  `spark_submit` is refused under the guard

Nothing here touches a network: hosts are only classified (names, never resolved), databases are in-memory SQLite, installs and clones are recorded, not run. sqlalchemy and dagster are imported
directly (not `importorskip`), so a missing one fails these tests loudly instead of skipping them."""
import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "parity"))

import sqlalchemy as sa  # noqa: E402  (a hard import on purpose: see the module docstring)

import bteq as BQ  # noqa: E402
import compare_outputs as CO  # noqa: E402
import convert_ir as CI  # noqa: E402
import eval_behavior as EB  # noqa: E402
import eval_corpus as EC  # noqa: E402
import prod_guard as PG  # noqa: E402
import static_ir as S  # noqa: E402

POL = PG.Policy()


def klass(value: str, bare_ok: bool = True) -> str:
    v = PG.classify_value(value, POL, bare_ok=bare_ok)
    assert v is not None, value
    return v.klass


# ---- 1. prod_guard: every host a driver may connect to ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("url,expected", [
    ("postgresql://u@dev.corp.com/db?host=db.corp.com", "unknown"),                        # libpq / psycopg2 connect to the query host, not the authority's
    ("postgresql://u@dev.corp.com/db?hostaddr=10.1.2.3", "unknown"),
    ("postgresql://u@dev.corp.com/db?unix_socket=/var/run/pg", "unknown"),
    ("mysql://u@dev.corp.com/db?host=prod-db.corp.com", "production"),
    ("postgresql://u@dev.corp.com,db.corp.com/db", "unknown"),                             # multi-host: one marker does not classify the list
    ("postgresql://u@dev.corp.com,prod-db.corp.com/db", "production"),
    ("postgresql+psycopg2://dev:pw@/db?host=db.corp.com", "unknown"),                      # empty authority: `dev` in the user / database is no marker
    ("postgresql://u@prod.corp.com@127.0.0.1/db", "production"),                           # parser differential: every `@` segment is a candidate
    ("postgresql://u@dev.corp.com@db.corp.com/db", "unknown"),
    ("snowflake://u:p@acct/db?warehouse=prod_wh", "production"),
    ("postgresql://u@dev.corp.com/db", "nonprod"),
    ("postgresql://u:p@127.0.0.1:5432/db", "inert"),
    ("postgresql://u:p@db.corp.local/db", "unknown"),                                       # `.local` is a corporate AD suffix, not a marker
    ("https://dev.azure.com/org", "unknown"),                                                # a vendor's own `dev.` name is no marker
    ("https://acme.dev.azure.com/org", "unknown"),
])
def test_urls_are_classified_by_every_host_they_name(url, expected):
    assert klass(url) == expected


@pytest.mark.parametrize("value,expected", [
    ("jdbc:postgresql://db.corp.com/test", "unknown"),                                     # urlparse saw scheme `jdbc` and no host: the word `test` made it nonprod
    ("jdbc:postgresql://prod-db.corp.com/dev", "production"),
    ("jdbc:sqlserver://db.corp.com:1433;databaseName=dev", "unknown"),
    ("jdbc:oracle:thin:@//prod-ora.corp.com:1521/svc", "production"),
    ("jdbc:mysql://address=(host=db.corp.com)(port=3306)/test", "unknown"),
    ("host=db.corp.com dbname=dev", "unknown"),                                             # libpq key=value
    ("host=prod-db.corp.com dbname=dev", "production"),
    ("Server=db.corp.com;Database=test", "unknown"),                                       # ODBC
    ("Driver={ODBC Driver 18};Server=tcp:dev-sql.corp.com,1433;Database=prod", "nonprod"),
    ("Data Source=prod-sql.corp.com;Initial Catalog=dev", "production"),
    ("Database=dev;User=x", "unknown"),                                                     # looks like a connection, no host: unknown, never a guess from `dev`
    ("//db.corp.com/x", "unknown"),
    ("//prod-db.corp.com/x", "production"),
    ("duckdb:md:prod", "unknown"),                                                          # MotherDuck is a cloud database
    ("duckdb:///md:prod", "unknown"),
    ("duckdb:///s3://bucket/x.db", "unknown"),
    ("duckdb:///:memory:", "inert"),
    ("duckdb:///data/local.db", "inert"),
    ("sqlite:///x.db", "inert"),
    ('{"conn_type": "postgres", "host": "prod-db.corp.com"}', "production"),
    ('{"conn_type": "postgres", "host": "dev-db.corp.com", "extra": {"host": "db.corp.com"}}', "unknown"),
])
def test_jdbc_odbc_dsn_and_scheme_less_values_are_parsed_not_word_guessed(value, expected):
    assert klass(value) == expected


@pytest.mark.parametrize("name,value,expected", [
    ("DB_PRIVATE_HOST", "prod-db.corp.com", "production"),                                   # `PRIVATE` in the name skipped it as a secret
    ("KEYCLOAK_HOST", "prod-kc.corp.com", "production"),                                     # `KEY` inside `KEYCLOAK`
    ("DB_ADDR", "prod-db.corp.com", "production"),                                           # not on the allowlist of names
    ("KAFKA_BROKERS", "k1.corp.com:9092,prod-k2.corp.com:9092", "production"),
    ("SOME_NODE", "prod-n1.corp.com", "production"),
    ("X_URL", "jdbc:postgresql://db.corp.com/test", "unknown"),
    ("MY_HOST", "host=db.corp.com dbname=dev", "unknown"),
    ("MY_URI", "//db.corp.com/x", "unknown"),
    ("MY_URL", "duckdb:md:prod", "unknown"),
    ("REPORTING", "postgresql://prod-db.corp.com/x", "production"),                           # any name: a URL value is a target
    ("REPORTING", "host=prod-db.corp.com dbname=x", "production"),
    ("PRIMARY", "prod-db.corp.com", "production"),                                            # a plain fully qualified name, whatever the variable is called
])
def test_a_variable_name_does_not_hide_a_target(name, value, expected):
    vs = PG.classify_env({name: value}, POL)
    assert [v.klass for v in vs] == [expected], vs


@pytest.mark.parametrize("name", ["DB_PASSWORD", "API_TOKEN", "CLIENT_SECRET", "SNOWFLAKE_PRIVATE_KEY", "AWS_SECRET_ACCESS_KEY", "SERVICE_PASSWD"])
def test_only_a_secret_last_word_skips_a_variable(name):
    assert PG.classify_env({name: "prod-db.corp.com"}, POL) == []


@pytest.mark.parametrize("name,value", [("LOG_LEVEL", "debug"), ("AWS_REGION", "us-east-1"), ("WORKDIR", "/srv/app"), ("VERSION", "1.2"), ("CONFIG_FILE", "settings.yaml")])
def test_ordinary_variables_are_not_targets(name, value):
    assert PG.classify_env({name: value}, POL) == []


def test_confirming_a_multi_host_target_needs_every_host():
    vs = PG.classify_env({"DB_URL": "postgresql://u@a.corp.com,b.corp.com/db"}, POL)
    assert vs[0].klass == "unknown" and vs[0].refused
    PG.apply_confirmations(vs, ["a.corp.com"])
    assert vs[0].refused
    PG.apply_confirmations(vs, ["a.corp.com", "b.corp.com"])
    assert not vs[0].refused


def test_demo_and_ci_are_not_default_nonprod_words_and_local_is_not_a_suffix_marker():
    assert PG.classify_host("demo.corp.com", POL).klass == "unknown" and PG.classify_host("ci.corp.com", POL).klass == "unknown"
    assert PG.classify_host("fileserver.corp.local", POL).klass == "unknown"
    assert PG.classify_host("local-pg.corp.com", POL).klass == "nonprod"                    # the word `local` still counts as a name part
    assert PG.classify_host("x.localhost", POL).klass == "inert"                              # RFC 6761: loopback where the resolver implements it
    assert PG.classify_host("DEV.azure.com", PG.Policy(nonprod_hosts=["dev.azure.com"])).klass == "nonprod"      # the policy still decides


def test_compare_outputs_checks_the_url_value_whatever_the_variable_is_called(tmp_path, capsys):
    env = tmp_path / "e.env"
    env.write_text("LEFT_DB=postgresql://u@dev.corp.com/db?host=db.corp.com\nRIGHT_DB=sqlite://\n", encoding="utf-8")
    rc = CO.main(["--env-file", str(env), "--left", "LEFT_DB", "--right", "RIGHT_DB", "--table", "t"])
    assert rc == 3 and "refused" in capsys.readouterr().err


# ---- 4. compare_outputs: the --where allowlist ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("where", [
    "ds = '2024-06-01'", "region IN ('us','eu')", "note = 'a;b -- c'", "x = 'it''s'", "a IS NULL", "a IS NOT NULL AND b BETWEEN 1 AND 2", "x > -5", "(a = 1 OR b LIKE 'x%') AND NOT c = 2",
    "t.a = 'caf\u00e9'", "a <> 1 and b != 2 and c >= 3.5",
])
def test_the_allowlist_accepts_plain_filters(where):
    assert CO.where_problem(where) is None, CO.where_problem(where)


@pytest.mark.parametrize("where", [
    "a = '\\'' OR (select 1 from secrets) = 1 #'",                                          # MySQL: `\'` does not end the string; the old tokenizer thought it did
    "a = E'\\'' OR length(pg_read_file(chr(47)||chr(101))) > 0 OR 1 = E'\\''",              # PostgreSQL E'' strings
    "a = 'x\\'", "a = '\\\\'", "a = 1 # comment", "a = 1 -- c", "a = 1 /* c */", "a = $$x$$", "a = $q$x$q$",
    'a = "b"', "a = `b`", "a = [b]", "a = N'x'", "a = x'41'", "a = b'1'", "a = 0x41", "a = 1e5", "a = 1; drop table t", "a = @@version", "a = :p", "a = ?",
    "a = \u2018x\u2019", "a = 'x\u2019 OR 1=1'", "a\u00a0=\u00a01", "a = 'x\ny'", "a = 'x\x00y'",
    "SeLeCt 1", "a IN (SELECT 1)", "a = 1 UNION SELECT 1", "length(a) > 1", "pg_sleep(1) IS NULL", "a = 'x'||'y'", "a = 1 +1", "a = 1 AND", "a = (1) (2)", "a = 1 b = 2", "(a = 1", "a = 1)", "ds = 'x",
    "information_schema.tables.x = 1", "a=1\tOR\tsleep(1)=0", "a = 1 oR (sElEcT 1) = 1",
])
def test_the_allowlist_refuses_everything_else(where):
    assert CO.where_problem(where) is not None, where


def _db(tmp_path, name):
    path = tmp_path / name
    c = sqlite3.connect(path)
    c.execute("create table t(id integer, ds text, v real)")
    c.executemany("insert into t values (?,?,?)", [(1, "2024-06-01", 1.5), (2, "2024-06-01", 2.5), (3, "2024-06-02", 9.0)])
    c.commit()
    c.close()
    return f"sqlite:///{path}"


def test_bound_parameters_filter_without_putting_the_value_in_the_sql(tmp_path):
    url = _db(tmp_path, "a.db")
    eng = sa.create_engine(url)
    evil = "x' OR 1=1 --"                                                                     # a value no free-text filter would accept: bound, it is just a string
    flt = CO.Filter(cols=("ds",), values=(evil,))
    assert flt.problem() is None
    clause, binds = flt.sql()
    assert evil not in clause and binds == {"w0": evil}
    with CO.read_only_conn(eng) as conn:
        assert CO.profile(eng, conn, "t", CO.Filter(cols=("ds",), values=("2024-06-01",)), CO.columns(eng, "t"))["rows"] == 2
        assert CO.profile(eng, conn, "t", flt, CO.columns(eng, "t"))["rows"] == 0
        both = CO.Filter(text="id > 1", cols=("ds",), values=("2024-06-01",))
        assert CO.profile(eng, conn, "t", both, CO.columns(eng, "t"))["rows"] == 1
        assert CO.sample(eng, conn, "t", CO.Filter(cols=("ds",), values=("2024-06-02",)), ["id"], ["id", "v"], 10) == [(3, 9.0)]
    assert CO.Filter(cols=("a",), values=()).problem() and CO.Filter(cols=("a; drop",), values=("1",)).problem() and CO.Filter(cols=("select",), values=("1",)).problem()


def test_cli_accepts_where_col_and_value_and_refuses_a_bad_where(tmp_path, capsys):
    left, right = _db(tmp_path, "l.db"), _db(tmp_path, "r.db")
    env = tmp_path / "e.env"
    env.write_text(f"L_URL={left}\nR_URL={right}\n", encoding="utf-8")
    out = tmp_path / "o.json"
    assert CO.main(["--env-file", str(env), "--left", "L_URL", "--right", "R_URL", "--table", "t", "--where-col", "ds", "--where-value", "2024-06-01", "--key", "id", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["where_bound"] == {"ds": "2024-06-01"}
    assert CO.main(["--env-file", str(env), "--left", "L_URL", "--right", "R_URL", "--table", "t", "--where", "ds = E'\\'' OR 1=1 #'"]) == 2
    assert CO.main(["--env-file", str(env), "--left", "L_URL", "--right", "R_URL", "--table", "t", "--where-col", "ds"]) == 2


class _FakeConn:
    def __init__(self):
        self.statements = []

    def exec_driver_sql(self, sql):
        self.statements.append(sql)

    def commit(self):
        self.statements.append("COMMIT")


@pytest.mark.parametrize("dialect,expected", [("mysql", "SET SESSION TRANSACTION READ ONLY"), ("mariadb", "SET SESSION TRANSACTION READ ONLY"), ("sqlite", "PRAGMA query_only = ON")])
def test_read_only_sessions_are_set_where_the_dialect_has_one(dialect, expected):
    conn = _FakeConn()
    eng = types.SimpleNamespace(dialect=types.SimpleNamespace(name=dialect), connect=lambda: conn)
    assert CO.read_only_conn(eng) is conn and conn.statements == [expected, "COMMIT"]
    assert dialect in CO.READ_ONLY_DIALECTS and "snowflake" not in CO.READ_ONLY_DIALECTS


# ---- 5. static_ir: nothing outside the repository is read -----------------------------------------------------------------------------------------
def _repo(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    dags = tmp_path / "repo" / "dags"
    dags.mkdir(parents=True)
    return outside, dags


def test_a_py_symlink_out_of_the_repo_is_not_read_into_the_ir(tmp_path):
    outside, dags = _repo(tmp_path)
    (outside / "secret.py").write_text("API_KEY = 'TOP-SECRET-VALUE'\n", encoding="utf-8")
    (dags / "leak.py").symlink_to(outside / "secret.py")
    (dags / "ok.py").write_text("# airflow\nfrom airflow import DAG\nfrom airflow.operators.bash import BashOperator\nwith DAG('ok', schedule=None) as d:\n    BashOperator(task_id='t', bash_command='echo 1')\n", encoding="utf-8")
    ir = S.extract([dags], 2)
    assert "TOP-SECRET-VALUE" not in json.dumps(ir)
    assert not any(k.endswith("secret.py") for k in ir["source_files"])
    assert any("outside" in r for n in ir["needs_execution"] for r in n["reasons"]), ir["needs_execution"]
    assert [d["dag_id"] for d in ir["dags"]] == ["ok"]                                                   # the repo's own files are still read


def test_a_symlinked_helper_module_is_not_embedded(tmp_path):
    outside, dags = _repo(tmp_path)
    (outside / "helper.py").write_text("TOKEN = 'HELPER-SECRET'\n", encoding="utf-8")
    (dags.parent / "include").mkdir()
    (dags.parent / "include" / "helper.py").symlink_to(outside / "helper.py")
    (dags.parent / "include" / "fine.py").write_text("X = 1\n", encoding="utf-8")
    (dags / "a.py").write_text("# airflow\nfrom airflow import DAG\nwith DAG('a', schedule=None) as d:\n    pass\n", encoding="utf-8")
    ir = S.extract([dags], 2, [dags.parent])
    assert "HELPER-SECRET" not in json.dumps(ir) and any(k.endswith("fine.py") for k in ir["source_files"])


def test_a_dag_factory_yaml_symlink_out_of_the_repo_is_not_read(tmp_path):
    outside, dags = _repo(tmp_path)
    (outside / "cfg.yml").write_text(textwrap.dedent('''
        leaked_dag:
          default_args: {owner: o, start_date: 2024-01-01}
          schedule: "@daily"
          tasks:
            one: {operator: airflow.operators.bash.BashOperator, bash_command: "echo LEAKED"}
    '''), encoding="utf-8")
    (dags / "load.py").write_text('# airflow dag loader\nfrom pathlib import Path\nfrom dagfactory import load_yaml_dags\n'
                                  'load_yaml_dags(globals_dict=globals(), dags_folder=str(Path(__file__).parent / "factory"), suffix=[".yml"])\n', encoding="utf-8")
    (dags / "factory").mkdir()
    (dags / "factory" / "cfg.yml").symlink_to(outside / "cfg.yml")
    ir = S.extract([dags], 2)
    assert ir["dags"] == [] and "LEAKED" not in json.dumps(ir) and any("outside" in r for n in ir["needs_execution"] for r in n["reasons"])


def test_a_gusty_yaml_symlink_out_of_the_repo_is_not_read(tmp_path):
    outside, dags = _repo(tmp_path)
    (outside / "first.yml").write_text("operator: airflow.operators.bash.BashOperator\nbash_command: echo LEAKED\n", encoding="utf-8")
    (dags / "load.py").write_text('# airflow dag built by gusty\nimport os\nimport gusty\n'
                                  'dag = gusty.create_dag(os.path.join(os.path.dirname(os.path.abspath(__file__)), "gdag"))\n', encoding="utf-8")
    g = dags / "gdag"
    g.mkdir()
    (g / "METADATA.yml").write_text("schedule_interval: '@daily'\ndefault_args:\n  owner: me\n  start_date: 2024-01-01\n", encoding="utf-8")
    (g / "first.yml").symlink_to(outside / "first.yml")
    ir = S.extract([dags], 2)
    assert "LEAKED" not in json.dumps(ir) and ir["dags"] == []
    assert any("outside" in r for n in ir["needs_execution"] for r in n["reasons"]), ir["needs_execution"]


def test_an_oversized_source_file_is_skipped(tmp_path, monkeypatch):
    _, dags = _repo(tmp_path)
    (dags / "big.py").write_text("X = '" + "a" * 5000 + "'\n", encoding="utf-8")
    monkeypatch.setattr(S, "MAX_SOURCE_BYTES", 1000)
    ir = S.extract([dags], 2)
    assert not any(k.endswith("big.py") for k in ir["source_files"]) and any("larger than" in r for n in ir["needs_execution"] for r in n["reasons"])


# ---- 6. convert_ir: IR-controlled paths ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("key", ["/zz/../../../../../tmp/x.py", "/a/b/../../../c.py", "/a\\..\\..\\c.py", "/a/\x00/b.py"])
def test_embedded_source_keys_that_climb_out_are_refused(tmp_path, key, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    with pytest.raises(SystemExit) as e:
        CI.materialize_embedded_sources({"source_files": {key: "print('pwn')\n"}, "source_roots": []})
    assert "outside" in str(e.value)
    assert not list(tmp_path.glob("ir_sources_*"))                                                    # nothing was written, not even the temp folder


def test_embedded_sources_with_plain_keys_still_materialize(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    n, pairs, folder = CI.materialize_embedded_sources({"source_files": {"/zz_no_such_root/inc/h.py": "X = 1\n"}, "source_roots": ["/zz_no_such_root"]})
    assert n == 1 and (Path(folder) / "zz_no_such_root" / "inc" / "h.py").read_text(encoding="utf-8") == "X = 1\n" and pairs[0][0] == "/zz_no_such_root"


def test_a_generated_path_cannot_leave_the_output_folder(tmp_path):
    base = tmp_path / "out"
    base.mkdir()
    assert CI.under(base, "external_python/a__b.py") == (base / "external_python" / "a__b.py").resolve()
    for rel in ("../x.py", "external_python/../../x.py", "/etc/x.py"):
        with pytest.raises(CI.Defer):
            CI.under(base, rel)


def _convert_dags(tmp_path, dags: dict[str, str]):
    src = tmp_path / "dags"
    src.mkdir()
    for name, body in dags.items():
        (src / name).write_text("# airflow\nfrom datetime import datetime\nfrom airflow import DAG\nfrom airflow.operators.bash import BashOperator\n" + textwrap.dedent(body), encoding="utf-8")
    env = {**os.environ, "AIRFLOW_MIGRATION_OUTPUT": "python", "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(src), "--out", str(tmp_path / "ir.json")], check=True, capture_output=True, env=env)
    out = tmp_path / "out"
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(out / "pkg" / "defs"), "--report", str(tmp_path / "rep.json"), "--no-smoke-import"],
                       capture_output=True, text=True, env=env, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads((tmp_path / "rep.json").read_text(encoding="utf-8")), out


def test_dag_ids_that_collide_after_safe_are_deferred_not_overwritten(tmp_path):
    rep, out = _convert_dags(tmp_path, {"two.py": '''
        with DAG("a-b", start_date=datetime(2024, 1, 1), schedule="@daily") as d1:
            BashOperator(task_id="t", bash_command="echo one")
        with DAG("a_b", start_date=datetime(2024, 1, 1), schedule="@daily") as d2:
            BashOperator(task_id="t", bash_command="echo two")
    '''})
    assert rep["dags"]["a_b"]["status"] == "converted"                                   # the id that already is the safe name keeps it
    assert rep["dags"]["a-b"]["status"] == "deferred" and "collides with DAG 'a_b'" in rep["dags"]["a-b"]["reason"]
    assert "echo two" in (out / "pkg" / "defs" / "a_b.py").read_text(encoding="utf-8") and "echo one" not in (out / "pkg" / "defs" / "a_b.py").read_text(encoding="utf-8")


def test_task_ids_that_collide_after_safe_defer_their_dag(tmp_path):
    rep, _ = _convert_dags(tmp_path, {"t.py": '''
        with DAG("d", start_date=datetime(2024, 1, 1), schedule="@daily") as d1:
            BashOperator(task_id="x-y", bash_command="echo one")
            BashOperator(task_id="x_y", bash_command="echo two")
    '''})
    assert rep["dags"]["d"]["status"] == "deferred" and "same names" in rep["dags"]["d"]["reason"]


def test_hostile_dag_and_task_ids_write_nothing_outside_the_output(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    rep, out = _convert_dags(work, {"h.py": '''
        with DAG("../../evil", start_date=datetime(2024, 1, 1), schedule="@daily") as d1:
            BashOperator(task_id="../../x/../y", bash_command="echo one")
    '''})
    assert rep["dags"]["../../evil"]["status"] in ("converted", "deferred")
    inside = {p.resolve() for p in work.rglob("*")}
    assert all(p == work.resolve() or work.resolve() in p.parents for p in inside) and not (tmp_path / "evil.py").exists() and not (tmp_path.parent / "evil.py").exists()


# ---- 7. bteq.redact ---------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("script,leaked", [
    ('.LOGON h/u,"pa ss";', "ss"), (".LOGON h/u,pa;ss", "ss"), (".LOGON h/u, 'p w'", " w"), ('.LOGON h/"us er",pwx', "pwx"), ('.LOGON "h o"/"u,x" , pwy;', "pwy"),
    (".LOGON h/u,pa,ss", "ss"), ("  .logon h/u,Pw9", "Pw9"), ("CREATE USER u AS PASSWORD = 'abc def';", "def"), ("DEFINE OPERATOR o ATTRIBUTES (UserPassword = 'tpt pw')", "tpt pw"),
    ("CREATE USER u IDENTIFIED BY zzz;", "zzz"),
])
def test_redact_leaves_no_part_of_a_password(script, leaked):
    out = BQ.redact(script)
    assert "<redacted>" in out and leaked not in out.replace("<redacted>", ""), out


def test_redact_keeps_the_rest_of_the_script_and_a_logon_without_a_password():
    assert BQ.redact(".LOGON h/u\nSELECT 1;") == ".LOGON h/u\nSELECT 1;"
    assert BQ.redact(".LOGON h/u,pw\nSELECT 1;\n") == ".LOGON h/u,<redacted>\nSELECT 1;\n"


# ---- 8. eval_behavior.install_requirements ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("line", ["--index-url https://evil.example/simple", "-r other.txt", "-e .", "--find-links /x", "pkg @ git+https://example.org/x.git", "pkg @ file:///tmp/pkg.whl",
                                  "pkg @ https://example.org/pkg.tar.gz", "not a requirement!!", "include>=1"])
def test_unsafe_requirement_lines_are_rejected(line):
    assert EB.requirement_problem(line, {"include", "utils"}) is not None


@pytest.mark.parametrize("line", ["pymongo>=4", "psycopg2-binary", "requests[security]==2.31.0 ; python_version >= '3.9'", "Pandas~=2.0"])
def test_plain_requirement_lines_are_accepted(line):
    assert EB.requirement_problem(line, {"include", "utils"}) is None


def _recorder(monkeypatch, probe_rc=1):
    calls = []

    def rg(cmd, timeout_s, env=None, cwd=None):
        calls.append((cmd, env))
        return subprocess.CompletedProcess(cmd, probe_rc if "-c" in cmd else 0, "", "")
    monkeypatch.setattr(EB.C, "run_group", rg)
    return calls


def test_installing_is_opt_in_and_rejected_lines_never_reach_the_installer(tmp_path, monkeypatch):
    calls = _recorder(monkeypatch)
    off = EB.install_requirements("/v/python", ["pymongo>=4"], offline=False, root=tmp_path)
    assert off["status"] == "not-allowed" and "--allow-install" in off["detail"] and not [c for c, _ in calls if "-c" not in c]
    calls.clear()
    bad = EB.install_requirements("/v/python", ["pymongo>=4", "x @ git+https://example.org/x.git", "--index-url https://e.example"], offline=False, root=tmp_path, allow_install=True)
    assert bad["status"] == "rejected" and "x @ git" in bad["detail"] and not [c for c, _ in calls]
    shadow = EB.install_requirements("/v/python", ["include>=1"], offline=False, root=tmp_path, allow_install=True, local_modules={"include"})
    assert shadow["status"] == "rejected" and "module of the project" in shadow["detail"]


def test_an_allowed_install_is_wheels_only_and_runs_in_the_guards_child_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "SHOULD-NOT-REACH-PIP")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uvcache"))
    calls = _recorder(monkeypatch)
    r = EB.install_requirements("/v/python", ["pymongo>=4"], offline=False, root=tmp_path / "ov", allow_install=True)
    assert r["status"] == "installed"
    cmd, env = next((c, e) for c, e in calls if "-c" not in c)
    assert "--only-binary=:all:" in cmd and "--target" in cmd
    assert env is not None and "AWS_SECRET_ACCESS_KEY" not in env and env["HOME"] != os.environ.get("HOME") and env["UV_CACHE_DIR"] == str(tmp_path / "uvcache")
    allow = set(env["AF_GUARD_ALLOW"].split(","))
    assert {"pypi.org", "files.pythonhosted.org"} <= allow


def test_local_top_modules_names_the_projects_own_modules(tmp_path):
    (tmp_path / "include").mkdir()
    (tmp_path / "utils.py").write_text("", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    assert EB.local_top_modules(tmp_path) == {"include", "utils"}


def test_the_cli_has_allow_install_off_by_default():
    import argparse
    ap_src = (SCRIPTS / "eval_behavior.py").read_text(encoding="utf-8")
    assert '"--allow-install", action="store_true"' in ap_src
    assert not argparse.Namespace().__dict__.get("allow_install")


# ---- 9. eval_corpus repo list --------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("spec", [{"name": "../x", "github": "o/r"}, {"name": "a/b", "github": "o/r"}, {"name": "..", "github": "o/r"}, {"name": ".", "github": "o/r"}, {"name": "", "github": "o/r"},
                                  {"name": "ok", "github": "o/r/extra"}, {"name": "ok", "github": "../r"}, {"name": "ok", "github": "o/.."}, {"name": "ok", "github": "o r"},
                                  {"name": "ok", "github": "o/r;rm"}, {"name": "ok"}, {"github": "o/r"}])
def test_bad_repo_list_entries_are_refused_before_anything_is_cloned(spec, tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(EC, "sh", lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    with pytest.raises(ValueError):
        EC.clone(spec, tmp_path)
    assert not ran and not (tmp_path / "repos").exists()
    p = tmp_path / "repos.json"
    p.write_text(json.dumps({"repos": [spec]}), encoding="utf-8")
    with pytest.raises(ValueError):
        EC.load_repo_list(p)


def test_a_clone_has_hooks_and_submodules_off(tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(EC, "sh", lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    EC.clone({"name": "good-1.x_y", "github": "Owner-1/repo.name"}, tmp_path)
    cmd = ran[0]
    assert cmd[:3] == ["git", "-c", "core.hooksPath=/dev/null"] and "--no-recurse-submodules" in cmd and "--" in cmd and cmd[-2] == "https://github.com/Owner-1/repo.name"


# ---- (d) provider_ops_more.spark_submit stays refused under the guard ---------------------------------------------------------------------------------
def test_spark_submit_is_refused_under_the_guard(monkeypatch):
    import dagster as dg
    import provider_ops_more as PM
    monkeypatch.setenv("AF_GUARD_ACTIVE", "1")
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a))
    ns: dict = {"dg": dg}
    exec(compile(PM.MORE_RUNTIME, "<runtime>", "exec"), ns)                       # the helpers are text appended to the generated runtime.py
    with pytest.raises(dg.Failure, match="blocked by the migration safety guard"):
        ns["spark_submit"]("SPARK_X", "app.py", [], {}, {})
    assert not ran


# ---- carried HTTP checks, example.com, dotted markers, summary(), connections on the Airflow side ---------------------------------------------------------
def _carried(src: str) -> bool:
    import provider_ops as PO
    return PO._carriable_check({"callable_arg_info": {"response_check": {"source": textwrap.dedent(src)}}}) is not None


@pytest.mark.parametrize("src,carried", [
    ("def check(response):\n    return json.loads(response.text)['ok']\n", True),
    ("def check(response):\n    return re.search('ok', response.text) is not None and datetime.timedelta(days=1).days == 1 and math.floor(1.5) == 1\n", True),
    ("def check(response):\n    re.enum.sys.modules['os'].system('x')\n    return True\n", False),             # an attribute path from a module to `os`
    ("def check(response):\n    return json.codecs.open('/etc/passwd').read()\n", False),
    ("def check(response):\n    m = re\n    return m.enum\n", False),                                               # the module handed around under another name
    ("def check(response):\n    import json\n    return json.loads(response.text)['ok']\n", False),               # an import would fail on every run: a visible stub, not a broken carry
    ("def check(response):\n    from os import system\n    return True\n", False),
])
def test_carried_checks_reach_only_the_modules_own_functions(src, carried):
    assert _carried(src) is carried


@pytest.mark.parametrize("host,expected", [("example.com", "inert"), ("www.example.org", "inert"), ("db.prod.example.com", "production"), ("db.dev.example.net", "nonprod"), ("x.example", "inert")])
def test_only_the_documentation_names_themselves_are_inert(host, expected):
    assert PG.classify_host(host, POL).klass == expected
    assert PG.classify_host("db.example.com", PG.Policy(production_hosts=["*.example.com"])).klass == "production"


def test_a_marker_written_with_a_dot_matches_dot_joined_parts_and_a_dashed_one_does_not():
    pol = PG.Policy(nonprod_markers=["pre.prod", "pre-prod"])
    assert PG.classify_host("acme.pre.prod.db", pol).klass == "nonprod"
    assert PG.classify_host("db.pre.prod.acme.com", PG.Policy()).klass == "production"            # the default `pre-prod` is not dot-joined


def test_summary_can_be_asked_twice(tmp_path, monkeypatch):
    import exec_guard as EG
    log = tmp_path / "block.log"
    log.write_text("connect 203.0.113.1\n", encoding="utf-8")
    monkeypatch.setenv(EG.LOG_ENV, str(log))
    monkeypatch.setitem(EG._state, "log_made", str(log))
    first, second = EG.summary(), EG.summary()
    assert first and first == second and "203.0.113.1" in first and not log.exists()


def test_the_airflow_side_connections_are_checked_like_the_dagster_side():
    import environment as ENV
    from exec_guard import GuardError
    import exec_guard as EG
    ENV.check_connections({"connections": {"wh": {"conn_type": "postgres", "host": "127.0.0.1"}, "t": {"conn_type": "http", "host": "svc.test"}}}, EG)
    with pytest.raises(GuardError):
        ENV.check_connections({"connections": {"warehouse": {"conn_type": "postgres", "host": "db-prod.acme.com"}}}, EG)


def test_each_guarded_child_gets_its_own_home_and_keeps_the_real_package_caches(tmp_path, monkeypatch):
    import exec_guard as EG
    real = tmp_path / "real"
    (real / ".cache" / "uv").mkdir(parents=True)
    monkeypatch.setattr(EG, "_REAL_HOME", [None])
    env = {"HOME": str(real), "PATH": os.environ.get("PATH", "")}
    a, b = EG.child_env(dict(env)), EG.child_env(dict(env))
    assert a["HOME"] != b["HOME"] != str(real) and a["UV_CACHE_DIR"] == str(real / ".cache" / "uv")
    (Path(a["HOME"]) / "state").write_text("x", encoding="utf-8")
    assert not (Path(b["HOME"]) / "state").exists()
    assert EG.child_env(dict(a))["UV_CACHE_DIR"] == str(real / ".cache" / "uv")                    # a child of a child still finds the caches


def test_remember_does_not_allow_the_machines_own_lan_address(monkeypatch):
    import socket
    import exec_guard as EG
    saved = {k: (set(v) if isinstance(v, set) else v) for k, v in EG._state.items()}
    try:
        EG._state["installed"] = False
        EG._state["allow_ips"] = set()
        monkeypatch.setattr(socket, "gethostname", lambda: "buildhost.corp")
        orig = (socket.socket.connect, socket.socket.connect_ex, socket.socket.sendto, getattr(socket.socket, "sendmsg", None), socket.getaddrinfo, socket.gethostbyname, socket.gethostbyname_ex,
                socket.gethostbyaddr, socket.getnameinfo)
        monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.4.17", 0))])
        EG.install_socket_guard(set())
        socket.getaddrinfo("buildhost.corp", 80)                                                     # resolving the machine's own name is allowed...
        assert "10.0.4.17" not in EG._state["allow_ips"]                                              # ...and does not make its LAN address reachable
    finally:
        s = socket.socket
        s.connect, s.connect_ex, s.sendto = orig[0], orig[1], orig[2]
        if orig[3] is not None:
            s.sendmsg = orig[3]
        socket.getaddrinfo, socket.gethostbyname, socket.gethostbyname_ex, socket.gethostbyaddr, socket.getnameinfo = orig[4:]
        EG._state.clear()
        EG._state.update(saved)


def test_validate_defs_and_safe_validate_share_one_offline_dg_command(tmp_path, monkeypatch):
    import exec_guard as EG
    import safe_validate as SV
    import validate_defs as VD
    monkeypatch.chdir(tmp_path)
    (tmp_path / "proj" / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / "proj" / ".venv" / "bin" / "dg").write_text("", encoding="utf-8")
    assert Path(VD.dg_command(Path("proj"))[0]).is_absolute() and VD.dg_command(Path("proj")) == EG.dg_command(Path("proj")) == SV.dg_cmd(Path("proj"))
    assert EG.dg_command(tmp_path / "none") == ["uv", "run", "--no-sync", "--offline", "dg"]


def test_interval_check_needs_a_string_date_column():
    import provider_ops as PO
    ok = {"table": "a.b", "metrics_thresholds": {"COUNT(*)": 1.5}, "date_filter_column": "ds"}
    assert PO.interval_names_ok(ok) and not PO.interval_names_ok({**ok, "date_filter_column": None})


def test_eval_tools_that_convert_ask_for_the_import_check():
    for f in ("eval_corpus.py", "eval_behavior.py"):
        assert '"--smoke-import", "--execute"' in (SCRIPTS / f).read_text(encoding="utf-8"), f


def test_a_helper_module_in_an_import_root_outside_the_dag_folder_is_still_read(tmp_path):
    root = tmp_path
    (root / "dags").mkdir()
    (root / "src" / "pk").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname='pk'\nversion='0.1'\n", encoding="utf-8")
    (root / "src" / "pk" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "pk" / "u.py").write_text("def f(n):\n    return n\n", encoding="utf-8")
    (root / "dags" / "d.py").write_text("# airflow\nfrom datetime import datetime\nfrom airflow import DAG\nfrom airflow.operators.python import PythonOperator\nfrom pk.u import f\n"
                                        "with DAG('d', start_date=datetime(2024, 1, 1), schedule=None) as d:\n    PythonOperator(task_id='t', python_callable=f, op_kwargs={'n': 1})\n", encoding="utf-8")
    ir = S.extract([root / "dags"], 2, [root, *S.src_layout_roots([root])])
    assert [d["dag_id"] for d in ir["dags"]] == ["d"] and not S.ESCAPED


def test_eval_behavior_threads_allow_install_to_the_installer():
    src = (SCRIPTS / "eval_behavior.py").read_text(encoding="utf-8")
    assert 'allow_install=getattr(a, "allow_install", False)' in src and "allow_install=allow_install," in src
