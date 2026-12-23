"""The safety guard (parity/exec_guard.py): execution is opt-in, non-loopback network is blocked at the socket level in an extraction run and in a parity task run (loopback still works),
credential and connection variables are removed, and non-loopback connection URIs are refused."""
import json
import os
import socket
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS / "parity"))
sys.path.insert(0, str(HERE))
import exec_guard as EG  # noqa: E402
from test_converter_stage2a_v8 import af_python  # noqa: E402

NO_OPT_IN = {k: v for k, v in os.environ.items() if k != "AF_MIGRATION_EXECUTE"}


class Listener:
    """A loopback server: proves a connection the guard must allow."""

    def __init__(self):
        self.s = socket.socket()
        self.s.bind(("127.0.0.1", 0))
        self.s.listen(5)
        self.port = self.s.getsockname()[1]
        self.hits = 0
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            self.hits += 1
            c.close()

    def close(self):
        self.s.close()


# ---- unit -----------------------------------------------------------------------------------------------------------------------------------------------
def test_loopback_and_inert_hosts():
    assert EG.is_loopback("127.0.0.1") and EG.is_loopback("localhost") and EG.is_loopback("::1") and EG.is_loopback("[::1]") and EG.is_loopback(None)
    assert not EG.is_loopback("10.0.0.5") and not EG.is_loopback("db.prod.example.com") and not EG.is_loopback("8.8.8.8")
    assert EG.is_inert("eval-host.test") and not EG.is_inert("prod.example.com")


def test_scrub_removes_credentials_and_connections_but_not_ordinary_names():
    env = {"AWS_ACCESS_KEY_ID": "x", "AIRFLOW_CONN_PROD": "postgres://u:p@prod/db", "AIRFLOW_VAR_X": "1", "SNOWFLAKE_PASSWORD": "p", "DATABASE_URL": "u", "GOOGLE_APPLICATION_CREDENTIALS": "f",
           "AZURE_CLIENT_SECRET": "s", "MY_SERVICE_TOKEN": "t", "PATH": "/bin", "HOME": "/h", "EVAL_X": "1", "AIRFLOW_HOME": "/af", "AIRFLOW__CORE__LOAD_EXAMPLES": "False"}
    removed = EG.scrub_env(env)
    assert set(removed) == {"AWS_ACCESS_KEY_ID", "AIRFLOW_CONN_PROD", "AIRFLOW_VAR_X", "SNOWFLAKE_PASSWORD", "DATABASE_URL", "GOOGLE_APPLICATION_CREDENTIALS", "AZURE_CLIENT_SECRET", "MY_SERVICE_TOKEN"}
    assert set(env) == {"PATH", "HOME", "EVAL_X", "AIRFLOW_HOME", "AIRFLOW__CORE__LOAD_EXAMPLES"}


def test_connection_uri_check():
    EG.check_conn_uri("X", "postgres://u:p@127.0.0.1/db")
    EG.check_conn_uri("X", "sqlite:////tmp/a.db")
    EG.check_conn_uri("X", "http://eval-http.test")
    EG.check_conn_uri("X", json.dumps({"conn_type": "postgres", "host": "localhost"}))
    with pytest.raises(EG.GuardError, match=r"db.prod.example.com.*--allow-network HOST"):
        EG.check_conn_uri("AIRFLOW_CONN_PROD", "postgres://u:p@db.prod.example.com:5432/x")
    with pytest.raises(EG.GuardError):
        EG.check_conn_uri("X", json.dumps({"conn_type": "postgres", "host": "10.1.2.3"}))
    EG.check_conn_uri("X", "postgres://u:p@db.prod.example.com/x", {"db.prod.example.com"})        # explicitly allowed


def test_sandbox_env_file_is_parsed_and_checked(tmp_path):
    f = tmp_path / "sb.env"
    f.write_text("# fakes\nAIRFLOW_CONN_DB=postgres://u:p@127.0.0.1/d\nexport AIRFLOW_VAR_REGION='eu'\n", encoding="utf-8")
    assert EG.parse_env_file(f) == {"AIRFLOW_CONN_DB": "postgres://u:p@127.0.0.1/d", "AIRFLOW_VAR_REGION": "eu"}


def run(cmd, env=None, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=300, env=env if env is not None else None, **kw)


# ---- the opt-in gate -------------------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("tool", ["airflow_ir.py", "airflow_truth.py"])
def test_execution_is_opt_in(tmp_path, tool):
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "d.py").write_text("raise SystemExit('the DAG file was executed')\n", encoding="utf-8")
    r = run([sys.executable, str(SCRIPTS / tool), str(tmp_path / "dags"), "--out", str(tmp_path / "o.json")], env=NO_OPT_IN)
    assert r.returncode == 3, r.stderr
    assert "--execute" in r.stderr and "static_ir.py" in r.stderr and "production" in r.stderr
    assert not (tmp_path / "o.json").exists() and "executed" not in r.stderr.split("execution is opt-in")[0]


def test_parity_entry_points_refuse_without_execute(tmp_path):
    for cmd in ([str(SCRIPTS / "parity" / "run_in_sandbox.py"), "--project", str(tmp_path), "--dag-id", "x"],
                [str(SCRIPTS / "parity" / "compare_behavior.py"), "--project", str(tmp_path), "--spec", str(tmp_path / "s.json")],
                [str(SCRIPTS / "eval_behavior.py"), "one", "--work", str(tmp_path), "--run", "r", "--manifest", str(tmp_path / "m"), "--venv-2", "x", "--venv-3", "y", "--key", "k"]):
        r = run([sys.executable, *cmd], env=NO_OPT_IN)
        assert r.returncode == 3 and "--execute" in r.stderr, (cmd[0], r.stderr[-300:])


# ---- an extraction run ---------------------------------------------------------------------------------------------------------------------------------
DAG_TOUCHES_NETWORK = """
    import socket, sys
    from datetime import datetime
    from airflow import DAG
    from airflow.operators.empty import EmptyOperator
    PORT = {port}
    socket.create_connection(("127.0.0.1", PORT), timeout=3).close()          # loopback: allowed
    try:
        socket.create_connection(("203.0.113.9", 80), timeout=3)              # a non-loopback address: blocked before any packet leaves
        LEAK = "connected"
    except OSError as e:
        LEAK = None
        open({marker!r}, "w").write(str(e))
    with DAG("net_dag", start_date=datetime(2024, 1, 1), schedule=None):
        EmptyOperator(task_id="t")
"""


def test_extraction_blocks_non_loopback_socket_and_allows_loopback(tmp_path):
    ls = Listener()
    marker = tmp_path / "blocked.txt"
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "d.py").write_text(textwrap.dedent(DAG_TOUCHES_NETWORK.format(port=ls.port, marker=str(marker))), encoding="utf-8")
    env = {**os.environ, "AWS_ACCESS_KEY_ID": "AKIAREALLOOKING", "AIRFLOW_CONN_PROD": "postgres://u:p@db.prod.example.com/x"}
    r = run([af_python(2), "-W", "ignore", str(SCRIPTS / "airflow_ir.py"), str(tmp_path / "dags"), "--out", str(tmp_path / "ir.json"), "--execute"], env=env)
    ls.close()
    assert r.returncode == 0, r.stderr[-800:]
    assert ls.hits >= 1                                                         # loopback still works
    assert marker.exists() and "203.0.113.9" in marker.read_text(encoding="utf-8") and "--allow-network HOST" in marker.read_text(encoding="utf-8")
    assert [d["dag_id"] for d in json.loads((tmp_path / "ir.json").read_text(encoding="utf-8"))["dags"]] == ["net_dag"]
    assert "[safety guard]" in r.stderr and "AWS_ACCESS_KEY_ID" in r.stderr and "AKIAREALLOOKING" not in r.stderr + r.stdout      # banner names the variable, never the value
    assert "blocked 1 network attempt" in r.stderr and "203.0.113.9" in r.stderr


def test_extraction_cannot_read_parent_credentials(tmp_path):
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "d.py").write_text(textwrap.dedent("""
        import os
        from datetime import datetime
        from airflow import DAG
        from airflow.operators.empty import EmptyOperator
        with DAG("leak_dag", start_date=datetime(2024, 1, 1), schedule=None, description=repr([os.environ.get("AWS_SECRET_ACCESS_KEY"), os.environ.get("AIRFLOW_CONN_PROD")])):
            EmptyOperator(task_id="t")
    """), encoding="utf-8")
    env = {**os.environ, "AWS_SECRET_ACCESS_KEY": "shh-secret", "AIRFLOW_CONN_PROD": "postgres://u:p@db.prod.example.com/x"}
    r = run([af_python(2), "-W", "ignore", str(SCRIPTS / "airflow_ir.py"), str(tmp_path / "dags"), "--out", str(tmp_path / "ir.json"), "--execute"], env=env)
    assert r.returncode == 0, r.stderr[-500:]
    assert json.loads((tmp_path / "ir.json").read_text(encoding="utf-8"))["dags"][0]["description"] == "[None, None]"


def test_sandbox_env_with_non_loopback_connection_is_refused(tmp_path):
    (tmp_path / "dags").mkdir()
    f = tmp_path / "sb.env"
    f.write_text("AIRFLOW_CONN_DB=postgres://u:p@db.prod.example.com/x\n", encoding="utf-8")
    r = run([sys.executable, str(SCRIPTS / "airflow_ir.py"), str(tmp_path / "dags"), "--out", str(tmp_path / "o.json"), "--execute", "--sandbox-env", str(f)])
    assert r.returncode == 4 and "db.prod.example.com" in r.stderr and "--allow-network HOST" in r.stderr
    f.write_text("AIRFLOW_CONN_DB=postgres://u:p@127.0.0.1/x\n", encoding="utf-8")
    r = run([af_python(2), str(SCRIPTS / "airflow_ir.py"), str(tmp_path / "dags"), "--out", str(tmp_path / "o.json"), "--execute", "--sandbox-env", str(f)])
    assert r.returncode == 0 and "sandbox env file loaded" in r.stderr


def test_allow_network_lets_the_named_host_through(tmp_path):
    ls = Listener()
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "d.py").write_text(textwrap.dedent(f"""
        import socket
        from datetime import datetime
        from airflow import DAG
        from airflow.operators.empty import EmptyOperator
        try:
            socket.getaddrinfo("fake-allowed-host.example.org", 80)
            ok = "resolve-attempted"
        except socket.gaierror:
            ok = "resolve-attempted"                                           # the guard let the lookup go through (it then fails: no such host)
        except OSError as e:
            ok = "blocked: " + str(e)[:40]
        with DAG("allow_dag", start_date=datetime(2024, 1, 1), schedule=None, description=ok):
            EmptyOperator(task_id="t")
    """), encoding="utf-8")
    out = tmp_path / "ir.json"
    r = run([af_python(2), "-W", "ignore", str(SCRIPTS / "airflow_ir.py"), str(tmp_path / "dags"), "--out", str(out), "--execute", "--allow-network", "fake-allowed-host.example.org"])
    ls.close()
    assert json.loads(out.read_text(encoding="utf-8"))["dags"][0]["description"] == "resolve-attempted", r.stderr[-400:]
    r = run([af_python(2), "-W", "ignore", str(SCRIPTS / "airflow_ir.py"), str(tmp_path / "dags"), "--out", str(out), "--execute"])
    assert json.loads(out.read_text(encoding="utf-8"))["dags"][0]["description"].startswith("blocked"), r.stderr[-400:]


# ---- a parity task run ---------------------------------------------------------------------------------------------------------------------------------
PARITY_DAG = """
    import socket
    from datetime import datetime
    from airflow import DAG
    from airflow.operators.python import PythonOperator

    def loop():
        socket.create_connection(("127.0.0.1", {port}), timeout=3).close()
        return "loopback ok"

    def out():
        socket.create_connection(("203.0.113.9", 80), timeout=3).close()
        return "LEAKED"

    with DAG("parity_net", start_date=datetime(2024, 1, 1), schedule=None):
        a = PythonOperator(task_id="loopback_task", python_callable=loop)
        b = PythonOperator(task_id="outbound_task", python_callable=out)
"""


def test_parity_task_run_blocks_non_loopback_and_allows_loopback(tmp_path):
    ls = Listener()
    dag = tmp_path / "d.py"
    dag.write_text(textwrap.dedent(PARITY_DAG.format(port=ls.port)), encoding="utf-8")
    root = tmp_path / "sb"
    cfg = {"kind": "airflow", "dag_file": str(dag), "dag_id": "parity_net", "repo_root": str(tmp_path), "out": str(tmp_path / "res.json"), "timeout_s": 120, "sandbox": {"root": str(root), "connections": {}, "variables": {}}}
    (tmp_path / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    log = tmp_path / "guard.log"
    env = {**os.environ, "AF_GUARD_LOG": str(log)}
    r = run([af_python(2), "-W", "ignore", str(SCRIPTS / "parity" / "run_airflow.py"), str(tmp_path / "cfg.json")], env=env)
    ls.close()
    res = json.loads((tmp_path / "res.json").read_text(encoding="utf-8"))
    assert ls.hits >= 1, r.stderr[-500:]                                      # the loopback task reached the listener
    assert res["tasks"]["loopback_task"]["state"] == "success", res
    assert res["tasks"]["outbound_task"]["state"] == "failed", res            # the non-loopback task could not connect
    assert "203.0.113.9" in log.read_text(encoding="utf-8")
    assert "LEAKED" not in json.dumps(res)


def test_parity_connection_to_a_real_looking_host_is_refused(tmp_path):
    dag = tmp_path / "d.py"
    dag.write_text("x = 1\n", encoding="utf-8")
    cfg = {"kind": "airflow", "dag_file": str(dag), "dag_id": "x", "repo_root": str(tmp_path), "out": str(tmp_path / "res.json"), "timeout_s": 60,
           "sandbox": {"root": str(tmp_path / "sb"), "connections": {"prod_db": "postgres://u:p@db.prod.example.com/x"}, "variables": {}}}
    (tmp_path / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
    r = run([sys.executable, str(SCRIPTS / "parity" / "run_dagster.py"), str(tmp_path / "cfg.json")])
    assert r.returncode != 0 and "db.prod.example.com" in r.stderr + r.stdout and "--allow-network HOST" in r.stderr + r.stdout
