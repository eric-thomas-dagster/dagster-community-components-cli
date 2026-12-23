"""Safety guard for every code path that imports or runs customer DAG or task code (airflow_ir.py --execute, airflow_truth.py --execute, the parity harness, the rewrite sandbox).

Executing a DAG file runs its top-level code, `Variable.get`, hooks and operators. A DAG may touch production data, so execution is OFF by default and, when switched on, runs inside this guard:

  (a) NETWORK: every non-loopback network connection is refused at the socket level (loopback and unix sockets stay open). The error names the host and the flag that would allow it (`--allow-network HOST`).
      DNS lookups (forward and reverse) of non-loopback names are refused the same way. `--allow-network NAME` also allows the addresses NAME resolves to. Python subprocesses started by the code inherit the guard
      (a `sitecustomize` on PYTHONPATH; it fails closed: a child where the guard cannot start exits 4 instead of running unguarded).
  (b) ENVIRONMENT: AIRFLOW_CONN_* / AIRFLOW_VAR_* / cloud and database credential variables (AWS_*, AZURE_*, GOOGLE_*, SNOWFLAKE_*, DATABASE_URL, ...) in the PARENT environment are removed before any DAG code runs
      (their names are listed in the banner, never their values; also PG*, SSH_AUTH_SOCK, DOCKER_HOST, NETRC, KUBECONFIG, SNOWSQL_*, remote *_PROXY). HOME, XDG_CONFIG_HOME and XDG_DATA_HOME point at an empty private temp dir, so ~/.aws, ~/.snowsql,
      ~/.config/gcloud, ~/.pgpass, ~/.kube are not found. A sandbox env file (`--sandbox-env FILE`, KEY=VALUE lines) is the only way to give the run variables.
  (c) CONNECTION URIs: a connection whose host is not loopback is refused unless `--allow-network HOST` names it. Hosts under the reserved `.test` / `.invalid` TLDs are inert stand-ins (they never resolve)
      and are accepted; connecting to one is still blocked by (a).
  (d) BANNER: one line says what the guard did, and a line at the end says what it actually blocked.

What it does NOT do: it stops network access from this Python process and its Python children. It guards connect, connect_ex, sendto, sendmsg and name lookups on AF_INET/AF_INET6 sockets; raw packet sockets and C extensions that call the OS directly are not covered. It does not stop local file writes, access to production through a mounted path or a local socket
(a unix socket to a database, a docker socket), or a subprocess that is not Python (`curl` from a BashOperator). A Python child is guarded only when it is started with the environment from `child_env()` (all of this skill's own launchers do that): `python -I` / `-S`, an `env=`
without PYTHONPATH, or a program that is not Python is not. The HOME redirect does not stop a program that reads an absolute path or looks the home up through the password database (pwd), and loopback tunnels and unix sockets are open by design.
For real use run it in a container with no network and no credentials.
"""

import atexit
import ipaddress
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

EXECUTE_ENV = "AF_MIGRATION_EXECUTE"           # =1 is the same as --execute
ALLOW_ENV = "AF_GUARD_ALLOW"                    # comma-separated hosts the guard lets through (set by the parent for its children)
LOG_ENV = "AF_GUARD_LOG"                        # a file the children append the connections they blocked to
ACTIVE_ENV = "AF_GUARD_ACTIVE"

CONN_PREFIXES = ("AIRFLOW_CONN_", "AIRFLOW_VAR_")
SENSITIVE_PREFIXES = ("AWS_", "AZURE_", "GOOGLE_", "GCP_", "GCLOUD_", "CLOUDSDK_", "SNOWFLAKE_", "DATABRICKS_", "GITHUB_TOKEN", "GH_TOKEN", "SLACK_", "OPENAI_", "ANTHROPIC_", "PG",
                      "MYSQL_", "POSTGRES_", "REDSHIFT_", "BIGQUERY_", "TERADATA_", "TD_", "KUBECONFIG", "KUBE_", "VAULT_", "SNOWSQL_", "DOCKER_", "ORACLE_", "MONGODB_", "MONGO_", "REDIS_", "SSH_", "DBT_ENV_SECRET", "ARM_", "TF_VAR_", "AIRFLOW__SECRETS__", "AIRFLOW__DATABASE__", "AIRFLOW__CORE__SQL_ALCHEMY_CONN", "AIRFLOW__CORE__FERNET_KEY")
SENSITIVE_NAMES = {"DATABASE_URL", "DB_URL", "DB_PASSWORD", "REDIS_URL", "MONGODB_URI", "MONGO_URL", "SQLALCHEMY_DATABASE_URI", "SENTRY_DSN",
                   "SSH_AUTH_SOCK", "SSH_AGENT_PID", "DOCKER_HOST", "NETRC", "KUBECONFIG", "BOTO_CONFIG", "TNS_ADMIN", "AWS_PROFILE", "GOOGLE_APPLICATION_CREDENTIALS", "GIT_ASKPASS", "SSH_ASKPASS", "DBT_PROFILES_DIR"}
PROXY_SUFFIXES = ("_PROXY",)                                       # HTTP_PROXY, https_proxy, ALL_PROXY ...: dropped unless the proxy is on loopback (NO_PROXY is only a bypass list and stays)
SENSITIVE_SUFFIXES = ("_TOKEN", "_SECRET", "_PASSWORD", "_PASSWD", "_API_KEY", "_ACCESS_KEY", "_SECRET_KEY", "_CREDENTIALS", "_CONN_STR", "_CONNECTION_STRING", "_PWD", "_DSN")
INERT_TLDS = (".test", ".invalid", ".example", ".localhost")

GUARD_FLAG_HELP = "--allow-network HOST"


class GuardError(Exception):
    """A refusal by the guard (a connection URI that is not loopback, a bad sandbox env file)."""


class GuardBlocked(ConnectionError):
    """Raised inside DAG or task code that tries a network connection the guard does not allow (an OSError, so code that handles network failures sees a network failure)."""


# ---- what is loopback ----------------------------------------------------------------------------------------------------------------------------------
def is_loopback(host: str | None) -> bool:
    if not host:
        return True                                         # no host: a local file or an in-process URI
    h = host.strip("[]").lower()
    if h in ("localhost", "ip6-localhost") or h.endswith(".localhost"):
        return True
    if h.startswith("/") or h.startswith("@"):               # a unix socket path (or an abstract socket)
        return True
    try:
        return ipaddress.ip_address(h.split("%")[0]).is_loopback
    except ValueError:
        return False


def is_inert(host: str | None) -> bool:
    return bool(host) and host.lower().rstrip(".").endswith(INERT_TLDS)


def _allowed(host: str | None, allow: set[str]) -> bool:
    if is_loopback(host):
        return True
    h = (host or "").strip("[]").lower()
    return h in allow or any(a.startswith("*.") and h.endswith(a[1:]) for a in allow)


# ---- environment ---------------------------------------------------------------------------------------------------------------------------------------
def _proxy_is_remote(value: str) -> bool:
    v = value.strip()
    if not v:
        return False
    host = uri_host(v if "://" in v else "//" + v)
    return not is_loopback(host)


def sensitive_env_names(env: dict[str, str] | None = None, keep_conn: bool = False) -> list[str]:
    """The names (never the values) of the variables that could point DAG code at real services (connection strings, cloud and database credentials, agent sockets, remote proxies)."""
    out = []
    e = os.environ if env is None else env
    for k in e:
        u = k.upper()
        if u.startswith(CONN_PREFIXES):
            if not keep_conn:
                out.append(k)
        elif u.startswith(SENSITIVE_PREFIXES) or u in SENSITIVE_NAMES or u.endswith(SENSITIVE_SUFFIXES):
            out.append(k)
        elif u.endswith(PROXY_SUFFIXES) and u != "NO_PROXY" and _proxy_is_remote(e[k]):
            out.append(k)
    return sorted(out)


def scrub_env(env: dict[str, str] | None = None, keep_conn: bool = False) -> list[str]:
    """Remove the sensitive variables from `env` (default os.environ) in place; returns the names removed."""
    e = os.environ if env is None else env
    names = sensitive_env_names(e, keep_conn)
    for k in names:
        del e[k]
    return names


def parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" not in s:
            raise GuardError(f"{path}:{n}: expected KEY=VALUE")
        k, v = s.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        out[k] = v.strip().strip("'\"")
    return out


def uri_host(uri: str) -> str | None:
    try:
        return urlparse(uri).hostname
    except ValueError:
        return None


def check_conn_uri(name: str, value: Any, allow: set[str] | None = None) -> None:
    """Refuse a connection (URI string, or the JSON object Airflow also accepts) whose host is not loopback, not an inert `.test` stand-in and not named by `--allow-network`."""
    import json
    allow = allow or set()
    host: str | None
    if isinstance(value, dict):
        host = value.get("host")
    else:
        text = str(value).strip()
        if text.startswith("{"):
            try:
                host = (json.loads(text) or {}).get("host")
            except ValueError:
                host = None
        else:
            host = uri_host(text)
    if host and not is_inert(host) and not _allowed(host, allow) and "/" not in host and "{" not in host:
        raise GuardError(f"connection {name} points at {host}, which is not loopback; refused. Pass {GUARD_FLAG_HELP} to allow that host (only if it is NOT production).")


def check_connection_env(env: dict[str, str] | None = None, allow: set[str] | None = None) -> None:
    for k, v in (os.environ if env is None else env).items():
        if k.upper().startswith("AIRFLOW_CONN_"):
            check_conn_uri(k, v, allow)


# ---- the socket guard ----------------------------------------------------------------------------------------------------------------------------------
_state: dict[str, Any] = {"installed": False, "allow": set(), "allow_ips": set(), "blocked": [], "log_made": None}


def _addr_host(address: Any) -> str | None:
    if isinstance(address, (tuple, list)) and address:
        return str(address[0])
    if isinstance(address, (str, bytes)):
        return None                                           # a unix socket path
    return None


def _refuse(host: str, what: str) -> None:
    _state["blocked"].append(f"{what} {host}")
    log = os.environ.get(LOG_ENV)
    if log:
        try:
            fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)         # never follows a link; the default log is already a private mkstemp file
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(f"{what} {host}\n")
        except OSError:
            pass
    raise GuardBlocked(f"network access to {host} blocked by the migration safety guard ({what}); only loopback is allowed while DAG code runs. "
                       f"If this host is NOT production and the run needs it, pass {GUARD_FLAG_HELP}.")


def ensure_log() -> str:
    """The block log of this run: a private file (mkstemp: unique name, created exclusively, mode 0600) made once, named to children by LOG_ENV, removed when the run ends."""
    log = os.environ.get(LOG_ENV)
    if log:
        return log
    fd, path = tempfile.mkstemp(prefix="af_guard_", suffix=".log")
    os.close(fd)
    os.environ[LOG_ENV] = path
    _state["log_made"] = path
    atexit.register(_remove_log)
    return path


def _remove_log() -> None:
    path = _state.get("log_made")
    if path and os.environ.get(LOG_ENV) == path:
        os.environ.pop(LOG_ENV, None)
    if path:
        _state["log_made"] = None
        try:
            os.unlink(path)
        except OSError:
            pass


def install_socket_guard(allow: set[str] | None = None) -> None:
    """Patch the socket module in this process: connect, connect_ex, sendto, sendmsg and name resolution (getaddrinfo, gethostbyname, gethostbyname_ex and the reverse lookups gethostbyaddr, getnameinfo; `create_connection` and asyncio use these) refuse a non-loopback host. A name allowed with --allow-network also allows the addresses it resolves to. A connected socket is checked when it connects; sendmsg_afalg is Linux crypto, not network. Idempotent; can be widened but not removed."""
    _state["allow"] |= {a.lower() for a in (allow or set())}
    try:
        own = socket.gethostname().lower()                      # resolving this machine's own name is not network access (Airflow does it for its hostname)
        _state["allow"] |= {own, own.split(".")[0]}
        _state["own_names"] = {own, own.split(".")[0]}          # names allowed only to resolve: the addresses they return (the LAN IP) are NOT remembered as reachable
    except OSError:
        pass
    if _state["installed"]:
        return
    _state["installed"] = True
    orig_connect, orig_connect_ex, orig_sendto = socket.socket.connect, socket.socket.connect_ex, socket.socket.sendto
    orig_sendmsg = getattr(socket.socket, "sendmsg", None)           # absent on Windows and some other builds
    orig_gai, orig_gbn = socket.getaddrinfo, socket.gethostbyname
    orig_gbn_ex = socket.gethostbyname_ex
    orig_gba, orig_gni = socket.gethostbyaddr, socket.getnameinfo

    def permitted(host: str) -> bool:
        return _allowed(host, _state["allow"]) or host.split("%")[0].strip("[]").lower() in _state["allow_ips"]

    def remember(host: str, addrs: Any) -> None:
        """`--allow-network NAME` means the addresses NAME resolves to: connect() sees an IP, not the name."""
        if is_loopback(host) or host.lower() in _state.get("own_names", ()):
            return
        for a in addrs:
            if a:
                _state["allow_ips"].add(str(a).split("%")[0].lower())

    def check(address: Any, what: str) -> None:
        if getattr(socket, "AF_UNIX", None) is not None and isinstance(address, (str, bytes)):
            return
        host = _addr_host(address)
        if host is not None and not permitted(host):
            _refuse(host, what)

    def connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            check(address, "connect")
        return orig_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            check(address, "connect")
        return orig_connect_ex(self, address)

    def sendto(self: socket.socket, data: Any, *args: Any) -> Any:
        if args and self.family in (socket.AF_INET, socket.AF_INET6):
            check(args[-1], "send")
        return orig_sendto(self, data, *args)

    def sendmsg(self: socket.socket, buffers: Any, *args: Any) -> Any:
        if len(args) >= 3 and args[2] is not None and self.family in (socket.AF_INET, socket.AF_INET6):
            check(args[2], "send")
        return orig_sendmsg(self, buffers, *args)

    def gai(host: Any, *a: Any, **k: Any) -> Any:
        if isinstance(host, bytes):
            host = host.decode("idna", "ignore")
        if isinstance(host, str) and host and not permitted(host):
            _refuse(host, "resolve")
        res = orig_gai(host, *a, **k)
        if isinstance(host, str) and host:
            remember(host, (r[4][0] for r in res if r[4]))
        return res

    def gbn(host: str) -> Any:
        if not permitted(host):
            _refuse(host, "resolve")
        ip = orig_gbn(host)
        remember(host, [ip])
        return ip

    def gbn_ex(host: str) -> Any:
        if not permitted(host):
            _refuse(host, "resolve")
        res = orig_gbn_ex(host)
        remember(host, res[2])
        return res

    def gba(host: str) -> Any:
        if not permitted(host):
            _refuse(host, "reverse-resolve")
        return orig_gba(host)

    def gni(sockaddr: Any, flags: int) -> Any:
        host = _addr_host(sockaddr)
        if host is not None and not permitted(host):
            _refuse(host, "reverse-resolve")
        return orig_gni(sockaddr, flags)

    socket.socket.connect = connect                                  # type: ignore[method-assign,assignment]
    socket.socket.connect_ex = connect_ex                            # type: ignore[method-assign,assignment]
    socket.socket.sendto = sendto                                    # type: ignore[method-assign,assignment]
    if orig_sendmsg is not None:
        socket.socket.sendmsg = sendmsg                              # type: ignore[method-assign,assignment]
    socket.getaddrinfo = gai                                         # type: ignore[assignment]
    socket.gethostbyname = gbn                                       # type: ignore[assignment]
    socket.gethostbyname_ex = gbn_ex                                 # type: ignore[assignment]
    socket.gethostbyaddr = gba                                       # type: ignore[assignment]
    socket.getnameinfo = gni                                         # type: ignore[assignment]
    os.environ[ACTIVE_ENV] = "1"


def blocked() -> list[str]:
    return list(_state["blocked"])


# ---- children ------------------------------------------------------------------------------------------------------------------------------------------
_SITE_DIR: Path | None = None
_SHIM_DIR: Path | None = None
NETWORK_TOOLS = ("curl", "wget", "ssh", "scp", "sftp", "ftp", "nc", "ncat", "telnet", "psql", "mysql", "aws", "gsutil", "gcloud", "az", "bq", "snowsql", "sqlcmd", "kubectl", "docker", "git",
                 "spark-submit", "spark-sql", "spark-shell", "pyspark", "beeline", "hive", "hdfs", "yarn", "sqoop", "kinit", "rsync", "terraform", "helm")


def _shim_dir() -> Path:
    """Best-effort: scripts named like the common network command-line tools that refuse to run, first on PATH, so a BashOperator that calls `curl` or `psql` fails here instead of reaching a host.
    A command run by absolute path (/usr/bin/curl) or a tool that is not on this list is NOT stopped; the socket guard covers only Python."""
    global _SHIM_DIR
    if _SHIM_DIR is None or not _SHIM_DIR.exists():
        d = Path(tempfile.mkdtemp(prefix="af_guard_bin_"))
        for t in NETWORK_TOOLS:
            f = d / t
            f.write_text(f"#!/bin/sh\necho 'the migration safety guard blocked `{t}`: network tools do not run while DAG code is executed (see exec_guard.py)' >&2\necho {t} >> \"${{AF_GUARD_LOG:-/dev/null}}\"\nexit 126\n", encoding="utf-8")
            f.chmod(0o755)
        _SHIM_DIR = d
    return _SHIM_DIR


def _site_dir() -> Path:
    """A directory with a `sitecustomize.py` that installs the guard in any Python process started with it on PYTHONPATH."""
    global _SITE_DIR
    if _SITE_DIR is None or not (_SITE_DIR / "sitecustomize.py").exists():
        d = Path(tempfile.mkdtemp(prefix="af_guard_site_"))
        (d / "sitecustomize.py").write_text(
            "import os, sys\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
            "try:\n    import exec_guard\n    exec_guard.install_from_env(scrub=False)\n"
            "except BaseException as _e:                       # fail closed: a child the guard could not cover must not run\n"
            "    sys.stderr.write('the migration safety guard could not start in this Python child (%s: %s); refusing to run it unguarded\\n' % (type(_e).__name__, _e))\n"
            "    os._exit(4)\n"
            "finally:\n    sys.path.pop(0)\n", encoding="utf-8")
        _SITE_DIR = d
    return _SITE_DIR


_REAL_HOME: list[str | None] = [None]            # the user's own HOME, seen before the first redirect: the package caches are looked up there
_KEEP_CACHES = {"UV_CACHE_DIR": ("Library/Caches/uv", ".cache/uv"), "PIP_CACHE_DIR": ("Library/Caches/pip", ".cache/pip"),
                "UV_PYTHON_INSTALL_DIR": ("Library/Application Support/uv/python", ".local/share/uv/python")}      # a uv-managed Python is found where it was installed, not re-downloaded into the empty HOME


def _sandbox_home() -> Path:
    """A NEW empty 0700 directory for each guarded child, used as HOME / XDG_CONFIG_HOME / XDG_DATA_HOME, so ~/.aws, ~/.snowsql, ~/.config/gcloud, ~/.pgpass, ~/.kube, ~/.netrc, ~/.ssh and ~/.dbt are not found by
    the usual lookups (`~` expansion, boto, gcloud, libpq, kubectl, dbt), and one child's files (`~/.dbt/profiles.yml`, caches) are never seen by the next. Removed when the run ends."""
    h = Path(tempfile.mkdtemp(prefix="af_guard_home_"))                     # mkdtemp: mode 0700
    (h / ".config").mkdir(mode=0o700)
    (h / ".local" / "share").mkdir(parents=True, mode=0o700)
    atexit.register(shutil.rmtree, str(h), True)
    return h


def redirect_home(e: dict[str, str]) -> None:
    """Point HOME and the XDG dirs of `e` at the sandbox home. Package caches (uv, pip) keep their real location, so a guarded run does not re-download (and fail on the blocked network)."""
    if _REAL_HOME[0] is None and "af_guard_home_" not in str(e.get("HOME") or ""):
        _REAL_HOME[0] = e.get("HOME") or os.path.expanduser("~")
    real = Path(_REAL_HOME[0] or e.get("HOME") or os.path.expanduser("~"))
    for var, rels in _KEEP_CACHES.items():
        if var not in e:
            for rel in rels:
                if (real / rel).is_dir():
                    e[var] = str(real / rel)
                    break
    h = _sandbox_home()
    e["HOME"] = str(h)
    e["USERPROFILE"] = str(h)
    e["XDG_CONFIG_HOME"] = str(h / ".config")
    e["XDG_DATA_HOME"] = str(h / ".local" / "share")


def dg_command(project: Path) -> list[str]:
    """`dg` for a project: its own `.venv`'s (an absolute path, so a relative `project` is not resolved twice when the child runs with `cwd=project`), else `uv run --no-sync --offline dg`
    (never syncs and never installs: `uv run` alone would install the project's dependencies, over a network the socket guard cannot see)."""
    own = Path(project).resolve() / ".venv" / "bin" / "dg"
    return [str(own)] if own.exists() else ["uv", "run", "--no-sync", "--offline", "dg"]


def is_active() -> bool:
    """True when this process runs under the guard: it opted in (`activate`) or it is a guarded child (socket guard installed)."""
    return bool(_state.get("activated") or _state.get("installed"))


def child_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """`env` (default os.environ) for a child process: the allow list, the block log, HOME and the XDG dirs moved to an empty private directory, the network-tool shims first on PATH and the guard's `sitecustomize` first on PYTHONPATH, so a Python child is guarded too.
    Every child that may run project or DAG code must be started with this (an `env=` built some other way, `python -I` / `-S`, or a non-Python program is not guarded)."""
    e = dict(os.environ if env is None else env)
    redirect_home(e)
    e[ALLOW_ENV] = ",".join(sorted(_state["allow"]))
    if LOG_ENV not in e:
        e[LOG_ENV] = ensure_log()
    e["PATH"] = os.pathsep.join([str(_shim_dir())] + [x for x in e.get("PATH", os.defpath).split(os.pathsep) if x])
    e["PYTHONPATH"] = os.pathsep.join([str(_site_dir())] + [p for p in e.get("PYTHONPATH", "").split(os.pathsep) if p])
    return e


def install_from_env(scrub: bool = True) -> None:
    """Leaf entry (a process that runs DAG or task code: run_airflow.py, run_dagster.py, ...): socket guard from the allow list the parent set, URI check of the connections it exported,
    and removal of the credential variables the parent's own scrub did not cover. Safe to call twice."""
    allow = {a for a in os.environ.get(ALLOW_ENV, "").split(",") if a}
    install_socket_guard(allow)
    if scrub:
        scrub_env(keep_conn=True)
    check_connection_env(None, allow)


# ---- the CLI -------------------------------------------------------------------------------------------------------------------------------------------
def add_args(ap: Any) -> None:
    g = ap.add_argument_group("safety guard (see exec_guard.py)")
    g.add_argument("--execute", action="store_true", help="REQUIRED to run: this imports and executes the DAG / task code. Without it nothing runs (the default is static extraction, static_ir.py)")
    g.add_argument("--allow-network", action="append", default=[], metavar="HOST", help="let the run reach HOST (repeatable; '*.suffix' allowed). Default: loopback only. Use only for hosts that are NOT production")
    g.add_argument("--sandbox-env", type=Path, metavar="FILE", help="KEY=VALUE lines (AIRFLOW_CONN_*, AIRFLOW_VAR_*, fake credentials) the run may see. The parent environment's credentials are always removed")
    g.add_argument("--confirm-production", action="append", default=[], metavar="HOST",
                   help="let --allow-network name this production-looking HOST (repeatable; prod_guard.py classifies hosts). ONLY after the user explicitly approved it in chat")


def production_hosts(allow: set[str], confirmed: set[str]) -> list[str]:
    """The --allow-network hosts that prod_guard.py classifies as production (a production marker in the name, or the policy's production_hosts), minus the confirmed ones.
    Unknown hosts pass here (this guard's run uses stand-ins and sandbox credentials); real runs against warehouses go through prod_guard's stricter rule (unknown is refused)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    try:
        import prod_guard as PG                                         # scripts/prod_guard.py
    except ImportError:                                                 # the guard copied alone into a sandbox: no classification there
        return []
    pol = PG.Policy.load(None)
    return sorted(h for h in allow if h not in confirmed and PG.classify_host(h.lstrip("*."), pol).klass == "production")


def refuse_message(tool: str, why: str) -> str:
    return (f"{tool}: not running. This tool {why}, and DAG code may touch production data, so execution is opt-in.\n"
            f"  The default pipeline never executes DAG code: inventory.py -> static_ir.py -> convert_ir.py.\n"
            f"  To run anyway, in a container with no network and no credentials:  {tool} ... --execute  (or {EXECUTE_ENV}=1)\n"
            f"  Network is limited to loopback; add {GUARD_FLAG_HELP} only for a host that is not production; give connections and variables with --sandbox-env FILE.")


def activate(args: Any, tool: str, why: str) -> int | None:
    """Entry-point gate. Returns an exit code (3: not opted in, 4: refused by the guard) when the tool must not run, else installs the guard (scrub, sandbox env, socket guard) and returns None."""
    if _state.get("activated"):
        return None
    if not (getattr(args, "execute", False) or os.environ.get(EXECUTE_ENV) == "1"):
        print(refuse_message(tool, why), file=sys.stderr)
        return 3
    allow = {a.lower() for a in (getattr(args, "allow_network", None) or [])}
    prod = production_hosts(allow, {c.lower() for c in (getattr(args, "confirm_production", None) or [])})
    if prod:
        print(f"{tool}: refused by the safety guard: --allow-network names production host(s) {', '.join(prod)} (scripts/prod_guard.py). Use a dev or staging host, list it under "
              "nonprod_hosts in migration_safety.json, or, only if the user explicitly approved this exact host in chat, add --confirm-production HOST.", file=sys.stderr)
        return 4
    try:
        removed = scrub_env()
        loaded: dict[str, str] = {}
        if getattr(args, "sandbox_env", None):
            loaded = parse_env_file(args.sandbox_env)
            for k, v in loaded.items():
                if k.upper().startswith("AIRFLOW_CONN_"):
                    check_conn_uri(k, v, allow)
            os.environ.update(loaded)
        install_socket_guard(allow)
        check_connection_env(None, allow)
        redirect_home(os.environ)
        os.environ["PATH"] = os.pathsep.join([str(_shim_dir())] + [x for x in os.environ.get("PATH", os.defpath).split(os.pathsep) if x])
    except GuardError as e:
        print(f"{tool}: refused by the safety guard: {e}", file=sys.stderr)
        return 4
    _state["activated"] = True
    os.environ[ALLOW_ENV] = ",".join(sorted(_state["allow"]))
    ensure_log()
    print(banner(removed, sorted(allow), bool(loaded)), file=sys.stderr)
    return None


def early_activate(tool: str, why: str) -> None:
    """For a script that imports Airflow at module level: call this BEFORE that import when run as __main__, so the opt-in check, the environment scrub and the socket guard come first
    (and the guidance is printed even by an interpreter that has no Airflow). Exits with the refusal code when the tool must not run."""
    import argparse
    ap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)          # `--all` must not read as `--allow-network`
    add_args(ap)
    ns, _ = ap.parse_known_args(sys.argv[1:])
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        return
    rc = activate(ns, tool, why)
    if rc is not None:
        raise SystemExit(rc)


def banner(removed: list[str], allow: list[str], sandbox_env: bool) -> str:
    return (f"[safety guard] executing DAG code: non-loopback network blocked" + (f" (allowed: {', '.join(allow)})" if allow else "")
            + f"; removed {len(removed)} credential/connection env var(s)" + (f" ({', '.join(removed[:6])}{', ...' if len(removed) > 6 else ''})" if removed else "")
            + ("; sandbox env file loaded" if sandbox_env else "") + "; HOME moved to an empty temp dir (no ~/.aws, ~/.pgpass, ~/.kube, ...); network CLI tools (curl, ssh, psql, aws, ...) shimmed on PATH; local file writes and other non-Python subprocesses are NOT blocked")


def summary() -> str | None:
    """The end-of-run line: what the guard refused (this process, plus the children that logged to the shared file)."""
    seen = blocked()
    log = os.environ.get(LOG_ENV)
    if log and Path(log).exists():
        seen += [x for x in Path(log).read_text(encoding="utf-8").splitlines() if x]
    seen = sorted(set(seen) | _state.get("summary_seen", set()))
    _state["summary_seen"] = set(seen)                           # a caller may ask twice (`if summary(): print(summary())`): the second answer is the first's, though the log is gone
    if _state.get("log_made"):
        _remove_log()                                              # this run's own log: read once, then gone
    seen = sorted(set(seen))
    return f"[safety guard] blocked {len(seen)} network attempt(s): {', '.join(seen[:8])}" if seen else None
