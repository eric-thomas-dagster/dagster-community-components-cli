"""The execution guard and the tools around it: abbreviated flags, UDP sends, the private block log, the rewrite gate's opt-in, the parity loader's refusals, and the plain-name checks on
text built from DAG arguments or a filter."""
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "parity"))
import compare_outputs as CO  # noqa: E402
import provider_ops as PO  # noqa: E402


_NO_OPT_IN = {k: v for k, v in os.environ.items() if k != "AF_MIGRATION_EXECUTE"}          # tests/conftest.py opts every test process in


def _py(code: str, env: dict | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if not k.startswith(("AF_GUARD", "AIRFLOW_CONN_", "AF_MIGRATION"))}
    return subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(SCRIPTS / 'parity')!r})\n" + code], capture_output=True, text=True, timeout=120, env={**base, **(env or {})}, cwd=cwd, encoding="utf-8")


# ---- abbreviated flags ----------------------------------------------------------------------------------------------------------------------
def test_all_is_not_read_as_an_abbreviation_of_allow_network(tmp_path):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"repos": [], "state_dir": str(tmp_path / "state")}), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "parity_incremental.py"), str(cfg), "--all", "--select"], capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert "to run:" in r.stdout


def test_an_abbreviation_never_reaches_the_guard_flags(tmp_path):
    r = _py("import exec_guard as E\nsys.argv = ['tool', '--all']\nE.early_activate('tool', 'runs code')")
    assert r.returncode == 3 and "execution is opt-in" in r.stderr, r.stderr          # not argparse's "expected one argument" (2)


# ---- the socket guard -----------------------------------------------------------------------------------------------------------------------
_SOCKETS = """
import socket, exec_guard as E
E.install_socket_guard()
def blocked(fn):
    try:
        fn()
    except E.GuardBlocked:
        return True
    except OSError:
        return False
    return False
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
print(blocked(lambda: u.sendmsg([b'x'], [], 0, ('10.1.2.3', 53))),
      blocked(lambda: u.sendto(b'x', ('10.1.2.3', 53))),
      blocked(lambda: u.connect_ex(('10.1.2.3', 53))),
      blocked(lambda: socket.create_connection(('10.1.2.3', 53), timeout=1)),
      blocked(lambda: socket.getaddrinfo('db.acme-prod.example.net', 5432)))
u.sendmsg([b'x'], [], 0, ('127.0.0.1', 9))          # loopback is still open
print(sorted(E.blocked())[:5])
"""


def test_udp_sendmsg_and_the_other_send_and_connect_paths_are_blocked_and_logged():
    r = _py(_SOCKETS)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[0] == "True True True True True"
    assert "send 10.1.2.3" in r.stdout


# ---- the block log --------------------------------------------------------------------------------------------------------------------------
def test_the_block_log_is_private_unique_and_removed_by_summary(tmp_path):
    r = _py("import os, stat, exec_guard as E\ne = E.child_env()\np = e[E.LOG_ENV]\nprint(p, oct(stat.S_IMODE(os.stat(p).st_mode)), os.getpid())\n"
            "open(p, 'a').write('connect 10.9.9.9\\n')\nprint(E.summary())\nprint(os.path.exists(p))", env={"TMPDIR": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    path, mode, pid = r.stdout.splitlines()[0].split()
    assert mode == "0o600" and Path(path).parent == tmp_path.resolve() or Path(path).parent == tmp_path
    assert path != str(tmp_path / f"af_guard_{pid}.log")
    assert "connect 10.9.9.9" in r.stdout.splitlines()[1] and r.stdout.splitlines()[2] == "False"
    assert not Path(path).exists()


def test_a_stale_log_named_by_pid_is_not_reported_and_a_link_is_not_followed(tmp_path):
    target = tmp_path / "victim.txt"
    target.write_text("keep", encoding="utf-8")
    link = tmp_path / "link.log"
    link.symlink_to(target)
    r = _py(f"import os, exec_guard as E\nE.install_socket_guard()\nos.environ[E.LOG_ENV] = {str(link)!r}\n"
            "try:\n    E._refuse('10.1.1.1', 'connect')\nexcept E.GuardBlocked:\n    pass\nprint('done')", env={"TMPDIR": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert target.read_text(encoding="utf-8") == "keep"
    stale = tmp_path / "x"
    stale.mkdir()
    r = _py("import os, exec_guard as E\nopen(os.path.join(os.environ['TMPDIR'], f'af_guard_{os.getpid()}.log'), 'w').write('connect 1.2.3.4\\n')\nE.child_env()\nprint(E.summary())", env={"TMPDIR": str(stale)})
    assert r.stdout.strip() == "None", r.stdout


# ---- accept_rewrite.py's task_states gate ---------------------------------------------------------------------------------------------------
def test_accept_rewrite_with_a_baseline_needs_the_execute_opt_in(tmp_path):
    base = tmp_path / "baseline"
    base.mkdir()
    (base / "airflow1.json").write_text("{}", encoding="utf-8")
    spec = tmp_path / "d.spec.json"
    spec.write_text(json.dumps({"dag_id": "d"}), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "accept_rewrite.py"), "--spec", str(spec), "--project", str(tmp_path), "--baseline", str(base), "--out", str(tmp_path / "o.json")],
                       capture_output=True, text=True, timeout=120, env={**_NO_OPT_IN, "AIRFLOW_CONN_X": "postgres://u:p@10.0.0.1/db"}, encoding="utf-8")
    assert r.returncode == 3 and "--execute" in r.stderr, r.stderr
    assert not (tmp_path / "o.json").exists()


def test_eval_gates_needs_the_execute_opt_in(tmp_path):
    r = subprocess.run([sys.executable, str(SCRIPTS / "eval_gates.py"), "--work", str(tmp_path), "--run", "r"], capture_output=True, text=True, timeout=120, env=_NO_OPT_IN, encoding="utf-8")
    assert r.returncode == 3 and "--execute" in r.stderr


def test_the_rewrite_child_keeps_the_guards_tool_shims_first_on_path(tmp_path, monkeypatch):
    import compare_behavior as CB
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw["env"])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(CB.subprocess, "run", fake_run)
    monkeypatch.setattr(CB, "kit_profile", lambda *_: {})
    monkeypatch.setattr(CB, "sandbox_cfg", lambda *a, **k: {"root": str(tmp_path)})
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    CB.run_rewrite(tmp_path, {"dag_id": "d"}, "d", None, python=sys.executable)
    parts = seen["PATH"].split(os.pathsep)
    assert parts[0] == str(Path(sys.executable).parent) and Path(parts[1]).name.startswith("af_guard_bin_") and (Path(parts[1]) / "curl").exists()


# ---- parity_dg.py ---------------------------------------------------------------------------------------------------------------------------
def _harness(tmp_path: Path, skip: tuple[str, ...] = ()) -> Path:
    h = tmp_path / "harness"
    h.mkdir()
    for f in (SCRIPTS / "parity").glob("*.py"):
        if f.name not in skip:
            shutil.copy2(f, h / f.name)
    return h


def _run_dg(tmp_path: Path, harness: Path, env: dict | None = None) -> tuple[subprocess.CompletedProcess, dict]:
    ids, report, out = tmp_path / "ids.json", tmp_path / "report.json", tmp_path / "out.json"
    ids.write_text(json.dumps(["d1", "d2"]), encoding="utf-8")
    report.write_text(json.dumps({"dags": {}}), encoding="utf-8")
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("PARITY_", "AF_GUARD", "AIRFLOW_CONN_"))} | (env or {})
    r = subprocess.run([sys.executable, str(harness / "parity_dg.py"), str(tmp_path / "src"), str(ids), str(report), str(out)], capture_output=True, text=True, timeout=300, env=clean, encoding="utf-8")
    return r, (json.loads(out.read_text(encoding="utf-8")) if out.exists() else {})


def test_parity_dg_without_the_guard_file_writes_an_error_for_every_dag(tmp_path):
    r, res = _run_dg(tmp_path, _harness(tmp_path, skip=("exec_guard.py",)))
    assert r.returncode == 4 and set(res) == {"d1", "d2"}
    assert all("safety guard could not be loaded" in v["error"] and "exec_guard" in v["error"] for v in res.values())


def test_parity_dg_checks_the_connections_it_exports_for_a_non_loopback_host(tmp_path):
    env = {"PARITY_ENVIRONMENT": json.dumps({"variables": {}, "dirs": [], "data": str(tmp_path / "data"),
                                             "connections": {"wh": {"conn_type": "postgres", "host": "db.acme.internal", "login": "u"}}})}
    r, res = _run_dg(tmp_path, _harness(tmp_path), env)
    assert r.returncode == 4 and set(res) == {"d1", "d2"}
    assert all("WH" in v["error"] and "db.acme.internal" in v["error"] and "not loopback" in v["error"] for v in res.values()), res
    assert not (tmp_path / "data").exists()                                              # nothing was exported or prepared first


# ---- checks on built or supplied SQL --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("where,ok", [("ds = '2024-06-01'", True), ("region IN ('us','eu')", True), ("note = 'a;b -- c'", True), ("x = 'it''s'", True),
                                      ("1=1; delete from t", False), ("1=1 -- x", False), ("id IN (select id from secrets)", False), ("1=1 union select 1", False),
                                      ("ds = 'x", False), ("(ds = 'x'", False), ("x = 1 /* c */", False), ("pg_sleep(10) is null", False)])
def test_where_filter_is_checked(where, ok):
    assert (CO.where_problem(where) is None) is ok, CO.where_problem(where)


def test_profile_and_sample_refuse_a_bad_filter_themselves():
    sa = pytest.importorskip("sqlalchemy")
    eng = sa.create_engine("sqlite://")
    with eng.connect() as c:
        c.exec_driver_sql("create table t(id integer, ds text)")
        with pytest.raises(ValueError, match="--where refused"):
            CO.profile(eng, c, "t", "1=1; drop table t", [("id", True)])
        with pytest.raises(ValueError, match="--where refused"):
            CO.sample(eng, c, "t", "id in (select 1)", ["id"], ["id"], 5)
        assert CO.sample(eng, c, "t", "ds = 'a'", ["id"], ["id"], 5) == []


def _interval(**a):
    return {"type": "SQLIntervalCheckOperator", "args": {"table": "analytics.orders", "metrics_thresholds": {"COUNT(*)": 1.5, "SUM(amount)": 2}, **a}}


def test_interval_check_sql_is_built_only_from_plain_names():
    s1, s2 = PO.interval_sqls(_interval())
    assert s1.startswith("SELECT COUNT(*), SUM(amount) FROM analytics.orders WHERE ds=") and "ds_add" in s2
    for bad in (_interval(table="t; drop table x"), _interval(table="t WHERE 1=1 --"), _interval(date_filter_column="ds OR 1=1"),
                _interval(metrics_thresholds={"COUNT(*); DROP TABLE x": 1}), _interval(metrics_thresholds={"(select pw from users)": 1})):
        assert PO.interval_sqls(bad) == (None, None)
    stubs, _ = PO._sqlcheck_check(_interval(table="t; drop table x"))
    assert any("could not be built" in s for s in stubs)
