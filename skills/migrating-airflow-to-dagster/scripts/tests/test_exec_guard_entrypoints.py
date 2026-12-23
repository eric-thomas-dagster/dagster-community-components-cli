"""The execution guard's entry points: every entry point that runs project code needs the opt-in and the guard, children inherit the guard (and fail closed when it cannot start), the credential scrub
and HOME redirect, `--allow-network NAME` at connect time, reverse lookups, and the carried HTTP filter. No test makes a real external connection: the non-routable address (203.0.113.1) is refused by the guard
before any packet, and the tests that let a connect through replace the OS-level connect first."""
import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
EX = SCRIPTS.parent / "examples" / "rewrite"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "parity"))

NON_ROUTABLE = "203.0.113.1"                       # TEST-NET-3: never routed; the guard refuses it before a packet leaves
_CLEAN = {k: v for k, v in os.environ.items() if not k.startswith(("AF_GUARD", "AIRFLOW_CONN_")) and k not in ("AF_MIGRATION_EXECUTE", "VIRTUAL_ENV")}
_PRE = f"import sys; sys.path[:0] = [{str(SCRIPTS)!r}, {str(SCRIPTS / 'parity')!r}]\n"
_PROBE = ("import socket, os\ns = socket.socket(); s.settimeout(0.5)\n"
          f"try:\n    s.connect(({NON_ROUTABLE!r}, 80)); print('CONNECTED')\n"
          "except BaseException as e:\n    print(type(e).__name__)\n")


def py(code: str, env: dict | None = None, opt_in: bool = False, cwd: Path | None = None) -> subprocess.CompletedProcess:
    e = {**_CLEAN, **({"AF_MIGRATION_EXECUTE": "1"} if opt_in else {}), **(env or {})}
    return subprocess.run([sys.executable, "-c", _PRE + code], capture_output=True, text=True, timeout=180, env=e, cwd=cwd, encoding="utf-8")


ACTIVATE = ("import types, exec_guard as E\n"
            "assert E.activate(types.SimpleNamespace(execute=True, allow_network=[], sandbox_env=None, confirm_production=[]), 't', 'w') is None\n")


# ---- 1. accept_rewrite.py runs project code only under the opt-in, scrubbed and network-blocked ------------------------------------------------------
def _marked_project(tmp_path: Path) -> tuple[Path, Path]:
    proj = tmp_path / "proj"
    shutil.copytree(EX / "project", proj, ignore=shutil.ignore_patterns("__pycache__", "tests"))
    marker = tmp_path / "marker"
    f = proj / "src" / "rw_pkg" / "defs" / "simple_sequential_pipeline.py"
    f.write_text(f.read_text(encoding="utf-8") + textwrap.dedent(f"""
        import os as _o, socket as _s
        open({str(marker)!r}, "a").write("EXEC cred=%s home=%s\\n" % (_o.environ.get("AWS_SECRET_ACCESS_KEY"), _o.environ.get("HOME")))
        try:
            _c = _s.socket(); _c.settimeout(0.5); _c.connect(({NON_ROUTABLE!r}, 80))
            open({str(marker)!r}, "a").write("NET connected\\n")
        except BaseException as _e:
            open({str(marker)!r}, "a").write("NET %s\\n" % type(_e).__name__)
    """), encoding="utf-8")
    return proj, marker


def _accept(tmp_path: Path, proj: Path, *extra: str, opt_in: bool = False) -> subprocess.CompletedProcess:
    e = {**_CLEAN, "AWS_SECRET_ACCESS_KEY": "SECRETVALUE", **({"AF_MIGRATION_EXECUTE": "1"} if opt_in else {})}
    return subprocess.run([sys.executable, str(SCRIPTS / "accept_rewrite.py"), "--spec", str(EX / "specs" / "simple_sequential_pipeline.spec.json"), "--module", "rw_pkg.defs.simple_sequential_pipeline",
                           "--project", str(proj), "--out", str(tmp_path / "o.json"), *extra], capture_output=True, text=True, timeout=600, env=e, encoding="utf-8")


def test_accept_rewrite_refuses_without_the_opt_in_and_runs_nothing(tmp_path):
    proj, marker = _marked_project(tmp_path)
    r = _accept(tmp_path, proj)
    assert r.returncode == 3 and "execution is opt-in" in r.stderr, r.stderr
    assert not marker.exists()


def test_accept_rewrite_with_the_opt_in_runs_scrubbed_with_the_network_blocked(tmp_path):
    proj, marker = _marked_project(tmp_path)
    r = _accept(tmp_path, proj, "--execute")
    assert r.returncode == 0, r.stdout + r.stderr
    lines = marker.read_text(encoding="utf-8").splitlines()
    assert lines and all("cred=None" in x or "FOOBARSECRET" in x for x in lines if x.startswith("EXEC")), lines            # the one FOOBARSECRET is the generated test's own sandbox value
    assert "SECRETVALUE" not in marker.read_text(encoding="utf-8") and "NET connected" not in lines and "NET GuardBlocked" in lines, lines
    assert not any(f"home={Path.home()}" in x for x in lines)                                                            # HOME is the guard's empty temp dir


def test_run_gates_refuses_in_a_process_that_is_not_under_the_guard(tmp_path):
    r = py("import accept_rewrite as A, json\n"
           f"spec = json.load(open({str(EX / 'specs' / 'simple_sequential_pipeline.spec.json')!r}))\n"
           f"try:\n    A.run_gates(spec, None, __import__('pathlib').Path({str(tmp_path)!r}), None, None)\nexcept RuntimeError as e:\n    print('REFUSED', e)\n")
    assert "REFUSED" in r.stdout and "exec_guard" in r.stdout, r.stdout + r.stderr


# ---- 2. children started through the helpers inherit the guard ---------------------------------------------------------------------------------
def test_rewrite_project_clean_env_keeps_the_guard_and_prepends_pythonpath(tmp_path):
    (tmp_path / "sitecustomize.py").write_text("open('project_sitecustomize_ran', 'w').write('x')\n", encoding="utf-8")                   # a project file that would shadow the guard's sitecustomize if it came first
    r = py(ACTIVATE + "import rewrite_project as RPJ, subprocess, sys, pathlib\n"
           f"env = RPJ.clean_env(pathlib.Path({str(tmp_path)!r}), {{'PYTHONPATH': 'preexisting_dir'}})\n"
           "pp = env['PYTHONPATH'].split(':')\nprint('GUARD_FIRST', 'af_guard_site_' in pp[0], 'KEEPS_PRE', 'preexisting_dir' in pp, 'HAS_SRC', any(p.endswith('src') for p in pp))\n"
           f"p = subprocess.run([sys.executable, '-c', {_PROBE!r}], env=env, capture_output=True, text=True, cwd={str(tmp_path)!r})\nprint('CHILD', p.stdout.strip(), p.stderr.strip()[-200:])\n")
    assert "GUARD_FIRST True KEEPS_PRE True HAS_SRC True" in r.stdout and "CHILD GuardBlocked" in r.stdout, r.stdout + r.stderr
    assert not (tmp_path / "project_sitecustomize_ran").exists()


def test_clean_env_without_the_guard_is_just_the_project_paths(tmp_path):
    r = py("import rewrite_project as RPJ, pathlib\nenv = RPJ.clean_env(pathlib.Path('/p'))\nprint(env['PYTHONPATH'], 'af_guard' in env['PYTHONPATH'])")
    assert r.stdout.strip() == "/p/src:/p False"


def test_eval_gates_children_are_started_with_the_guard_env(tmp_path, monkeypatch):
    import eval_common as C
    import eval_gates as EGT
    work = tmp_path / "w"
    d = work / "run1" / "k1"
    (d / "out" / "p" / "src").mkdir(parents=True)
    (d / "spec.json").write_text("{}", encoding="utf-8")
    (work / "run1-private").mkdir(parents=True)
    seen = {}

    def fake_run_group(cmd, timeout, env, cwd):
        seen["env"], seen["cmd"] = env, cmd
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(C, "run_group", fake_run_group)
    monkeypatch.setattr(EGT.RPJ, "package_of", lambda *a, **k: "p")
    monkeypatch.setattr(EGT.RPJ, "component_usage", lambda *a, **k: [])
    monkeypatch.setattr(EGT.RPJ, "component_dirs", lambda *a, **k: [])
    monkeypatch.setenv("PYTHONPATH", "already_there")
    args = type("A", (), {"work": work, "run": "run1", "allow_network": ["db.stg.acme.com"], "confirm_production": ["db.stg.acme.com"], "sandbox_env": None, "dagster_python": sys.executable, "timeout": 5})()
    (work / "run1-private" / "gates").mkdir(parents=True, exist_ok=True)
    EGT.one(args, "k1", {"dir": "k1", "project": "p", "dag_id": "d"})
    pp = seen["env"]["PYTHONPATH"].split(os.pathsep)
    assert "af_guard_site_" in pp[0] and "already_there" in pp and str(C.HERE) in pp
    assert "--execute" in seen["cmd"] and seen["cmd"][seen["cmd"].index("--confirm-production") + 1] == "db.stg.acme.com"          # the child is told what the parent was told
    assert "af_guard_bin_" in seen["env"]["PATH"].split(os.pathsep)[0] and "af_guard_home_" in seen["env"]["HOME"]


# ---- 3. convert_ir smoke import, validate_defs, run_evals ------------------------------------------------------------------------------------------
def _ir_dag_project(tmp_path: Path) -> Path:
    pkg = tmp_path / "src" / "pkg" / "defs"
    pkg.mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "evil.py").write_text("import os, socket\nSEEN = os.environ.get('AWS_SECRET_ACCESS_KEY')\n"
                                 f"s = socket.socket(); s.settimeout(0.5); s.connect(({NON_ROUTABLE!r}, 80))\n", encoding="utf-8")
    return pkg


def test_smoke_import_runs_the_module_scrubbed_and_with_the_network_blocked(tmp_path, monkeypatch):
    import convert_ir as C
    pkg = _ir_dag_project(tmp_path)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "SECRETVALUE")
    report = {"dags": {"evil": {"status": "converted", "caveats": []}}}
    broken = C.smoke_import(pkg, report)
    chk = report["dags"]["evil"]["import_check"]
    assert broken and chk["ok"] is False and "GuardBlocked" in chk["error"] and "SECRETVALUE" not in json.dumps(chk), chk


def test_convert_ir_default_executes_nothing_and_says_so(tmp_path):
    (tmp_path / "ir.json").write_text((SCRIPTS.parent / "evals" / "clean_python_dag.ir.json").read_text(encoding="utf-8").replace("@@DAGS@@", str(EX / "airflow_src")), encoding="utf-8")
    marker = tmp_path / "marker"
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(tmp_path / "src" / "pkg" / "defs"), "--report", str(tmp_path / "rep.json")],
                       capture_output=True, text=True, timeout=300, env={**_CLEAN, "AIRFLOW_MIGRATION_OUTPUT": "python"}, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-500:]
    rep = json.loads((tmp_path / "rep.json").read_text(encoding="utf-8"))
    assert rep["smoke_import"]["ran"] is False and "--smoke-import --execute" in rep["smoke_import"]["reason"]
    assert not any("import_check" in v for v in rep["dags"].values()) and not marker.exists()


def test_convert_ir_smoke_import_needs_execute(tmp_path):
    (tmp_path / "ir.json").write_text((SCRIPTS.parent / "evals" / "clean_python_dag.ir.json").read_text(encoding="utf-8").replace("@@DAGS@@", str(EX / "airflow_src")), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(tmp_path / "src" / "pkg" / "defs"), "--report", str(tmp_path / "rep.json"), "--smoke-import"],
                       capture_output=True, text=True, timeout=120, env=_CLEAN, encoding="utf-8")
    assert r.returncode == 3 and "execution is opt-in" in r.stderr and not (tmp_path / "rep.json").exists()


def test_validate_defs_needs_execute_and_never_syncs(tmp_path):
    (tmp_path / "m.json").write_text(json.dumps({"units": []}), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "validate_defs.py"), str(tmp_path), "--manifest", str(tmp_path / "m.json")], capture_output=True, text=True, timeout=60, env=_CLEAN, encoding="utf-8")
    assert r.returncode == 3 and "execution is opt-in" in r.stderr
    import validate_defs as VD
    assert VD.dg_command(tmp_path) == ["uv", "run", "--no-sync", "--offline", "dg"]
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "dg").write_text("", encoding="utf-8")
    assert VD.dg_command(tmp_path) == [str(tmp_path / ".venv" / "bin" / "dg")]


def test_validate_defs_child_is_guarded(tmp_path):
    fake = tmp_path / ".venv" / "bin"
    fake.mkdir(parents=True)
    (fake / "dg").write_text(f"#!{sys.executable}\nimport os, sys, json, socket\n"
                             f"s = socket.socket(); s.settimeout(0.5)\ntry:\n    s.connect(({NON_ROUTABLE!r}, 80)); seen = 'CONNECTED'\nexcept BaseException as e:\n    seen = type(e).__name__\n"
                             "print(json.dumps({'assets': [], 'jobs': [], 'schedules': [], 'seen': seen, 'cred': os.environ.get('AWS_SECRET_ACCESS_KEY'), 'uv_no_sync': os.environ.get('UV_NO_SYNC')}))\n", encoding="utf-8")
    (fake / "dg").chmod(0o755)
    r = py(ACTIVATE + f"import validate_defs as VD, pathlib\nprint(VD.load_defs(pathlib.Path({str(tmp_path)!r})))\n", env={"AWS_SECRET_ACCESS_KEY": "SECRETVALUE"})
    assert "'seen': 'GuardBlocked'" in r.stdout and "'cred': None" in r.stdout and "'uv_no_sync': '1'" in r.stdout, r.stdout + r.stderr


def test_run_evals_project_env_is_guarded_and_scrubbed(tmp_path):
    r = py("import os, run_evals as RE, pathlib\nos.environ['AWS_SECRET_ACCESS_KEY'] = 'S'\ne = RE.project_env(pathlib.Path('/p'))\n"
           "print('AWS_SECRET_ACCESS_KEY' in e, e['PYTHONPATH'].split(':')[0].startswith('/') and 'af_guard_site_' in e['PYTHONPATH'], 'af_guard_home_' in e['HOME'])")
    assert r.stdout.strip() == "False True True", r.stdout + r.stderr


# ---- 4. fail closed, scrub list, HOME ----------------------------------------------------------------------------------------------------------
def test_a_child_where_the_guard_cannot_start_does_not_run(tmp_path):
    r = py("import exec_guard as E, subprocess, sys\nE.install_socket_guard()\n"
           "env = E.child_env({**__import__('os').environ, 'AIRFLOW_CONN_PROD': 'postgres://u:p@db.prod.example.com/x'})\n"
           "p = subprocess.run([sys.executable, '-c', 'print(\"UNGUARDED CHILD RAN\")'], env=env, capture_output=True, text=True)\nprint(p.returncode, repr(p.stdout), p.stderr.strip()[-200:])\n")
    assert r.stdout.startswith("4 ''") and "refusing to run it unguarded" in r.stdout, r.stdout + r.stderr


def test_scrub_covers_database_cloud_agent_and_proxy_variables():
    import exec_guard as E
    env = {"PGSERVICE": "a", "PGPASSFILE": "b", "PGDATABASE": "c", "PGSSLMODE": "x", "SSH_AUTH_SOCK": "/tmp/agent", "DOCKER_HOST": "tcp://h:1", "NETRC": "/n", "KUBECONFIG": "/k", "AWS_PROFILE": "p",
           "GOOGLE_APPLICATION_CREDENTIALS": "/g", "DATABRICKS_HOST": "h", "SNOWSQL_PWD": "x", "HTTPS_PROXY": "http://proxy.corp:3128", "http_proxy": "proxy.corp:3128", "ALL_PROXY": "socks5://10.0.0.1:1080",
           "DB_DSN": "d", "HTTP_PROXY": "http://127.0.0.1:8080", "NO_PROXY": "localhost", "PATH": "/bin", "HOME": "/h", "LANG": "C"}
    gone = set(E.sensitive_env_names(env))
    assert gone == set(env) - {"HTTP_PROXY", "NO_PROXY", "PATH", "HOME", "LANG"}, set(env) - gone


def test_guarded_children_get_an_empty_private_home():
    r = py("import os, stat, exec_guard as E\ne = E.child_env({'HOME': '/home/someone', 'PATH': '/usr/bin'})\n"
           "h = e['HOME']\nprint(h != '/home/someone', e['XDG_CONFIG_HOME'].startswith(h), oct(stat.S_IMODE(os.stat(h).st_mode)), sorted(os.listdir(h)))\n")
    assert r.stdout.strip() == "True True 0o700 ['.config', '.local']", r.stdout + r.stderr


def test_the_task_states_style_sandbox_still_runs_with_the_redirected_home(tmp_path):
    r = py(ACTIVATE + "import os, pathlib\nprint(os.path.expanduser('~') == os.environ['HOME'], 'af_guard_home_' in os.environ['HOME'])\n")
    assert r.stdout.strip() == "True True", r.stdout + r.stderr


# ---- 5/6. --allow-network NAME at connect time; reverse lookups ------------------------------------------------------------------------------
_NAME = "allowed-host.example.net"


def test_an_allowed_name_is_allowed_at_connect_for_the_addresses_it_resolves_to():
    r = py("import socket, exec_guard as E\nseen = []\n"
           "socket.socket.connect = lambda self, address: seen.append(address)            # no packet: the OS-level connect is replaced before the guard wraps it\n"
           f"socket.getaddrinfo = lambda host, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('203.0.113.9', 80))] if host == {_NAME!r} else (_ for _ in ()).throw(AssertionError(host))\n"
           f"E.install_socket_guard({{{_NAME!r}}})\n"
           "def blocked(addr):\n    s = socket.socket()\n    try:\n        s.connect(addr)\n        return False\n    except E.GuardBlocked:\n        return True\n"
           f"print('before-resolve-blocked', blocked(('203.0.113.9', 80)))\nsocket.getaddrinfo({_NAME!r}, 80)\n"
           "print('after-resolve-blocked', blocked(('203.0.113.9', 80)), 'other-host-blocked', blocked(('203.0.113.10', 80)))\nprint('reached', seen)\n")
    assert "before-resolve-blocked True" in r.stdout and "after-resolve-blocked False other-host-blocked True" in r.stdout and "reached [('203.0.113.9', 80)]" in r.stdout, r.stdout + r.stderr


def test_an_allowed_name_reaches_a_loopback_listener_and_not_a_different_host():
    r = py("import socket, threading, exec_guard as E\nsrv = socket.socket(); srv.bind(('127.0.0.1', 0)); srv.listen(1); port = srv.getsockname()[1]\n"
           "threading.Thread(target=lambda: srv.accept()[0].sendall(b'hello'), daemon=True).start()\n"
           f"real = socket.getaddrinfo\nsocket.getaddrinfo = lambda host, *a, **k: real('127.0.0.1', *a, **k) if host == {_NAME!r} else real(host, *a, **k)\n"
           f"E.install_socket_guard({{{_NAME!r}}})\nc = socket.create_connection(({_NAME!r}, port), timeout=3)\nprint(c.recv(5))\n"
           f"try:\n    socket.create_connection(('other-host.example.net', port), timeout=1)\nexcept E.GuardBlocked:\n    print('other blocked')\n")
    assert "b'hello'" in r.stdout and "other blocked" in r.stdout, r.stdout + r.stderr


def test_reverse_lookups_of_non_loopback_addresses_are_refused():
    r = py("import socket, exec_guard as E\nE.install_socket_guard()\n"
           "def blocked(fn):\n    try:\n        fn()\n    except E.GuardBlocked:\n        return True\n    return False\n"
           f"print(blocked(lambda: socket.gethostbyaddr({NON_ROUTABLE!r})), blocked(lambda: socket.getnameinfo(({NON_ROUTABLE!r}, 80), 0)))\n"
           "print(socket.gethostbyaddr('127.0.0.1')[2], socket.getnameinfo(('127.0.0.1', 80), 0)[1])\n")
    assert r.stdout.splitlines()[0] == "True True" and "['127.0.0.1']" in r.stdout, r.stdout + r.stderr


# ---- carried HTTP filter and spark-submit --------------------------------------------------------------------------------------------------------
def test_a_carried_response_filter_cannot_use_the_dangerous_builtins():
    import provider_ops as PO
    ok = {"callable_arg_info": {"response_filter": {"source": "def f(response):\n    return json.loads(response.text)['x']\n"}}}
    assert PO._carriable_check(ok, "response_filter") is not None
    for body in ("return __import__('os').system('id')", "return open('/etc/passwd').read()", "return eval(response.text)", "return exec('x=1')", "return getattr(response, 'text')", "return response.__class__"):
        t = {"callable_arg_info": {"response_filter": {"source": f"def f(response):\n    {body}\n"}}}
        assert PO._carriable_check(t, "response_filter") is None, body


def test_the_runtime_exec_of_a_carried_filter_has_no_dangerous_builtins():
    import provider_ops as PO
    ns: dict = {}
    exec("import os\nimport dagster as dg\n" + PO.PROVIDER_RUNTIME, ns)
    run = ns["_run_carried_check"]
    src = "def f(response):\n    return open('/etc/hostname')\n"
    with pytest.raises(NameError):
        run(src, "f", type("R", (), {"text": "{}"})())
    assert run("def f(response):\n    return len(response.text)\n", "f", type("R", (), {"text": "abc"})()) == 3


def test_spark_submit_is_refused_under_the_guard_and_shimmed():
    import exec_guard as E
    assert {"spark-submit", "spark-sql", "beeline", "hdfs"} <= set(E.NETWORK_TOOLS)
    r = py("import os, exec_guard as E\nE.install_socket_guard()\nimport dagster as dg, provider_ops_more as M\nns = {}\nexec('import os\\nimport dagster as dg\\n' + M.MORE_RUNTIME, ns)\n"
           "try:\n    ns['spark_submit']('SPARK_X', '/tmp/job.py', [], {}, {}, '/opt/spark/bin/spark-submit')\nexcept dg.Failure as e:\n    print('Failure', 'safety guard' in str(e.description))\n")
    assert "Failure True" in r.stdout, r.stdout + r.stderr
