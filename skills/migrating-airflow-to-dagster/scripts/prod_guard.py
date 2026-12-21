#!/usr/bin/env python3
"""Production guard: decide whether a validation run would touch production, and refuse it unless a person has confirmed that exact target.

Every tool in this skill that runs converted Dagster code or Airflow code against something real (`safe_validate.py --level staging`, `compare_outputs.py`, `exec_guard.py --allow-network`)
asks this module first. It classifies each TARGET (a host, a database URL, a Databricks workspace, a Snowflake account, a connection id, a Dagster deployment name) as

    inert       loopback, a unix socket, a reserved `.invalid` / `.test` / `.example` / `.localhost` name, or an obvious placeholder: nothing real can be reached
    nonprod     names a non-production environment (dev, test, qa, staging, sandbox, uat, ...) or is allowed by the policy file
    production  names production (prod, prd, production, live, ...) or is denied by the policy file
    unknown     none of the above

and DECIDES with the stricter rule for real runs: `production` and `unknown` are refused, so an unnamed host is treated as production until the policy file says otherwise. A refusal is
lifted only for the exact targets named with `--confirm-production TARGET` (repeatable), which the agent passes only after the user typed that approval in chat; the tool still prints a warning.

Values are never printed: an environment file is reported as variable NAME, the host part of its value (user, password, path and query stripped) and the class.

    python3 prod_guard.py check-host HOST [--policy migration_safety.json]
    python3 prod_guard.py check-env  .env.staging [--policy ...] [--only NAME ...]
    python3 prod_guard.py check-project <dagster project> --env-file .env.staging [--report report.json] [--policy ...]
    python3 prod_guard.py init-policy > migration_safety.json      # a starting policy to edit (allow-list your dev/staging hosts)

Exit codes: 0 every target is inert or nonprod (or confirmed); 3 a target is production or unknown and was not confirmed; 2 usage error.

Policy file (JSON; every key optional):

    {"nonprod_hosts": ["*.dev.acme.internal", "adb-1111.11.azuredatabricks.net"],     # glob patterns: these are nonprod whatever their names say
     "production_hosts": ["adb-9999.9.azuredatabricks.net", "*.prod.acme.internal"],   # always production (wins over everything but inert)
     "nonprod_connections": ["warehouse_dev"], "production_connections": ["warehouse"], # Airflow connection ids / Dagster resource keys
     "production_markers": ["prod", "prd", "production", "live"],                      # replace the default word lists
     "nonprod_markers": ["dev", "test", "qa", "stage", "staging", "sandbox", "uat"],
     "production_deployments": ["prod"]}                                              # Dagster+ deployment names that are production

What it does NOT do: it cannot know your naming scheme, so a production host named like `dev-db` passes as nonprod unless the policy lists it under `production_hosts`. Write the policy
from your real inventory (`connections_to_resources.py` lists the connection ids; MWAA / Composer / Astro list the hosts) before the first real run.
"""
from __future__ import annotations

import argparse
import fnmatch
import ipaddress
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

INERT_SUFFIXES = (".invalid", ".test", ".example", ".localhost")
RESERVED_DOMAINS = ("example.com", "example.net", "example.org")                 # reserved for documentation: the name and its subdomains never resolve to anything real
PLACEHOLDER = re.compile(r"^(placeholder|changeme|change-me|dummy|fake|example|xxx+|todo|none|null)$", re.I)
DEFAULT_PROD = ["prod", "prd", "production", "live", "prodn", "primary"]
DEFAULT_NONPROD = ["dev", "devel", "development", "test", "testing", "qa", "stage", "stg", "staging", "sandbox", "sbx", "uat", "nonprod", "non-prod", "preprod", "pre-prod", "demo", "local", "ci"]
PROD_ENV_NAMES = ("DAGSTER_CLOUD_DEPLOYMENT_NAME", "DAGSTER_DEPLOYMENT", "ENVIRONMENT", "ENV", "APP_ENV", "DEPLOY_ENV", "AIRFLOW_ENV")
VALUE_KEYS = ("HOST", "URL", "URI", "ENDPOINT", "ACCOUNT", "SERVER", "HOSTNAME", "DSN", "CONN", "WORKSPACE", "PROJECT", "DATABASE", "BUCKET")
SECRET_KEYS = ("TOKEN", "PASSWORD", "PASSWD", "SECRET", "KEY", "CREDENTIAL", "PRIVATE")


@dataclass
class Policy:
    nonprod_hosts: list[str] = field(default_factory=list)
    production_hosts: list[str] = field(default_factory=list)
    nonprod_connections: list[str] = field(default_factory=list)
    production_connections: list[str] = field(default_factory=list)
    production_markers: list[str] = field(default_factory=lambda: list(DEFAULT_PROD))
    nonprod_markers: list[str] = field(default_factory=lambda: list(DEFAULT_NONPROD))
    production_deployments: list[str] = field(default_factory=lambda: ["prod", "production"])

    @classmethod
    def load(cls, path: str | Path | None) -> "Policy":
        if not path:
            env = os.environ.get("AIRFLOW_MIGRATION_SAFETY_POLICY")
            path = env if env else (Path("migration_safety.json") if Path("migration_safety.json").exists() else None)
        if not path:
            return cls()
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        known = set(cls.__dataclass_fields__)
        unknown = set(data) - known
        if unknown:
            raise SystemExit(f"prod_guard: unknown policy keys {sorted(unknown)} in {path} (known: {sorted(known)})")
        return cls(**data)


@dataclass
class Verdict:
    target: str
    klass: str          # inert | nonprod | production | unknown
    why: str
    confirmed: bool = False

    @property
    def refused(self) -> bool:
        return self.klass in ("production", "unknown") and not self.confirmed


def _words(s: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", s.lower()) if w]


def _multi_part(marker: str) -> re.Pattern[str]:
    """`pre-prod` as a pattern: its parts joined by `-` or `_`, not embedded in a longer word."""
    parts = [re.escape(p) for p in _words(marker)]
    return re.compile(r"(?<![a-z0-9])" + r"[-_]".join(parts) + r"(?![a-z0-9])")


def _marker(s: str, markers: list[str]) -> str | None:
    """A marker as a whole word or a whole dash/underscore/dot-separated part (`dev` in `acme-dev-db`, not in `device`); multi-part markers (`pre-prod`) match their parts joined by `-` or `_`."""
    low = s.lower()
    ws = set(_words(s))
    for m in markers:
        m_ = m.lower()
        if re.fullmatch(r"[a-z0-9]+", m_):
            if m_ in ws:
                return m
            if any(w.startswith(m_) and w[len(m_):].isdigit() for w in ws) or any(w.endswith(m_) and w[: -len(m_)] in ("", "x") for w in ws):
                return m                          # `prod2`, `dev01`
        elif _words(m_) and _multi_part(m_).search(low):
            return m
    return None


def _markers(s: str, policy: Policy) -> tuple[str | None, str | None]:
    """(production marker, non-production marker) of a name. The production marker is looked for outside the spans of the multi-part non-production markers, so
    `pre-prod` and `non-prod` are not also production; `prod-pre` and `prod-db.pre-prod` still match both and stay ambiguous."""
    low = s.lower()
    nm = _marker(low, policy.nonprod_markers)
    rest = low
    for m in policy.nonprod_markers:
        if not re.fullmatch(r"[A-Za-z0-9]+", m) and _words(m):
            rest = _multi_part(m.lower()).sub(" ", rest)
    return _marker(rest, policy.production_markers), nm


def host_of(value: str) -> str:
    """The host a value points at: the hostname of a URL or SQLAlchemy URL, the value itself when it already looks like a host, `''` when there is none (a file path, a plain word)."""
    v = value.strip().strip('"').strip("'")
    if "://" in v:
        p = urlparse(v)
        if p.hostname:
            return p.hostname
        return ""                                  # sqlite:///file.db, file:///x
    if re.fullmatch(r"[A-Za-z0-9.\-]+(:\d+)?", v) and ("." in v or v.lower() == "localhost"):
        return v.split(":")[0]
    return ""


def _is_inert_host(h: str) -> bool:
    if not h:
        return False
    h = h.strip("[]").lower()
    if h in ("localhost", "ip6-localhost") or h.endswith(INERT_SUFFIXES) or any(h == d or h.endswith("." + d) for d in RESERVED_DOMAINS) or PLACEHOLDER.match(h):
        return True                               # a placeholder counts only as the whole name: `example.prod-db.acme.com` is a real host
    try:
        return ipaddress.ip_address(h.split("%")[0]).is_loopback
    except ValueError:
        return False


def classify_host(host: str, policy: Policy) -> Verdict:
    h = host.strip().lower()
    if not h:
        return Verdict(host, "inert", "no host (a local file or an in-process value)")
    if _is_inert_host(h):
        return Verdict(host, "inert", "loopback, a reserved test name or a placeholder")
    if any(fnmatch.fnmatch(h, p.lower()) for p in policy.production_hosts):
        return Verdict(host, "production", "listed under production_hosts in the policy")
    if any(fnmatch.fnmatch(h, p.lower()) for p in policy.nonprod_hosts):
        return Verdict(host, "nonprod", "listed under nonprod_hosts in the policy")
    pm, nm = _markers(h, policy)
    if pm and not nm:
        return Verdict(host, "production", f"the name contains the production marker {pm!r}")
    if pm and nm:
        return Verdict(host, "unknown", f"the name has both {pm!r} and {nm!r}; list it in the policy")
    if nm:
        return Verdict(host, "nonprod", f"the name contains the non-production marker {nm!r}")
    return Verdict(host, "unknown", "the name says nothing about its environment; add it to nonprod_hosts in the policy if it is not production")


def classify_connection(conn_id: str, policy: Policy) -> Verdict:
    if conn_id in policy.production_connections:
        return Verdict(conn_id, "production", "listed under production_connections in the policy")
    if conn_id in policy.nonprod_connections:
        return Verdict(conn_id, "nonprod", "listed under nonprod_connections in the policy")
    pm, nm = _markers(conn_id, policy)
    if pm and not nm:
        return Verdict(conn_id, "production", f"the connection id contains {pm!r}")
    if nm and not pm:
        return Verdict(conn_id, "nonprod", f"the connection id contains {nm!r}")
    if conn_id.endswith("_default") or conn_id in ("default",):
        return Verdict(conn_id, "unknown", "a provider's default connection id is usually the production one; use a named dev/staging connection")
    return Verdict(conn_id, "unknown", "the connection id says nothing about its environment")


def classify_env(env: dict[str, str], policy: Policy, only: list[str] | None = None) -> list[Verdict]:
    """One verdict per variable that names a target. Secret-only variables (tokens, passwords) are not targets and are skipped; their values are never read beyond that test."""
    out: list[Verdict] = []
    for name, value in sorted(env.items()):
        if only and name not in only:
            continue
        up = name.upper()
        if up in PROD_ENV_NAMES:
            v = value.strip().lower()
            if v in [d.lower() for d in policy.production_deployments] or _markers(v, policy)[0]:
                out.append(Verdict(f"{name}={value.strip()}", "production", "the deployment or environment name is production"))
            elif _marker(v, policy.nonprod_markers):
                out.append(Verdict(f"{name}={value.strip()}", "nonprod", "the deployment or environment name is non-production"))
            continue
        if any(k in up for k in SECRET_KEYS) and not any(k in up for k in ("URL", "URI", "DSN", "CONN")):
            continue
        if not any(k in up for k in VALUE_KEYS) and not up.startswith(("AIRFLOW_CONN_",)):
            continue
        h = host_of(value)
        if not h:
            v = value.strip()
            if not v or PLACEHOLDER.match(v) or v.startswith(("sqlite:", "duckdb:", "file:", "/", "./")) or re.match(r"^[A-Za-z]:[\\/]", v):
                out.append(Verdict(name, "inert", "a local file, an empty value or a placeholder"))
                continue
            pm, nm = _markers(v, policy)
            klass = "production" if pm and not nm else "nonprod" if nm and not pm else "unknown"
            out.append(Verdict(name, klass, f"value names {pm or nm or 'no environment'} (not a host)"))
            continue
        v_ = classify_host(h, policy)
        out.append(Verdict(f"{name} -> {h}", v_.klass, v_.why))
    return out


def apply_confirmations(verdicts: list[Verdict], confirmed: list[str]) -> None:
    for v in verdicts:
        tgt = v.target.split(" -> ")[-1]
        if tgt in confirmed or v.target in confirmed:
            v.confirmed = True


# ---- what a Dagster project reads -----------------------------------------------------------------------------------------------------------------
ENV_REFS = [re.compile(r"""EnvVar(?:\.int)?\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]"""), re.compile(r"""\{\{\s*env\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}"""),
            re.compile(r"""os\.environ(?:\.get)?\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]"""), re.compile(r"""os\.environ\[\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]\s*\]"""),
            re.compile(r"""os\.getenv\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]"""), re.compile(r"""_env_var:\s*['"]?([A-Za-z_][A-Za-z0-9_]*)""")]


RUNTIME_INTERNAL = {"AIRFLOW_ASSET_STATE_DIR", "AIRFLOW_TASK_STATE_DIR", "CONVERTED_TESTS_RUN_SHELL", "AIRFLOW_MIGRATION_PROVIDED_TOOLS"}     # the converted runtime's own switches, not targets


def project_env_names(project: Path, report: Path | None = None) -> set[str]:
    """Environment variable names the project reads: `dg.EnvVar('X')`, `{{ env.X }}`, `*_env_var: X` in YAML, `os.environ['X']`, plus the names the converter's report lists per connection."""
    names: set[str] = set()
    for f in list(project.rglob("*.py")) + list(project.rglob("*.yaml")) + list(project.rglob("*.yml")):
        if any(part in (".venv", "venv", "node_modules", "__pycache__", ".git") for part in f.parts):
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for rx in ENV_REFS:
            names.update(rx.findall(text))
    if report and report.exists():
        conns = (json.loads(report.read_text(encoding="utf-8")).get("connections") or {})
        for c in conns.values():
            for e in c.get("environment") or []:
                names.add(str(e).split(" ")[0])
    return {n for n in names if (n.isupper() or "_" in n) and not n.endswith("_") and n not in RUNTIME_INTERNAL and not n.startswith("AIRFLOW__")}


DBT_TARGET_ENV = "AIRFLOW_MIGRATION_DBT_TARGET"           # set in the env file of a staging run: every converted dbt step uses this target instead of the one in the code
_DBT_CALL = re.compile(r"af_dbt_command\((?P<args>[^\n]*)\)")
_DBT_TARGET_KW = re.compile(r"""\btarget=(['"])(?P<t>[^'"]+)\1""")
_DBT_TARGET_FLAG = re.compile(r"""dbt\b[^'"\n]*?(?:--target[ =]|\s-t\s*)(?P<t>[\w.-]+)""")


def project_dbt_targets(project: Path) -> list[tuple[str, str]]:
    """The dbt targets converted steps run against: (target, file). A dbt step with no target runs the profile's default target, recorded as `<profile default>`."""
    out: list[tuple[str, str]] = []
    for f in list(project.rglob("*.py")) + list(project.rglob("*.yaml")) + list(project.rglob("*.yml")):
        if any(part in (".venv", "venv", "node_modules", "__pycache__", ".git") for part in f.parts) or f.name == "runtime.py":
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in _DBT_CALL.finditer(text):
            k = _DBT_TARGET_KW.search(m.group("args"))
            out.append((k.group("t") if k else "<profile default>", f.name))
        out += [(m.group("t"), f.name) for m in _DBT_TARGET_FLAG.finditer(text)]
    return sorted(set(out))


def classify_dbt_targets(targets: list[tuple[str, str]], env: dict[str, str], policy: Policy) -> list[Verdict]:
    """One verdict per dbt target a staging run would use. With AIRFLOW_MIGRATION_DBT_TARGET in the env file, that target replaces the code's (the runtime applies it to every dbt step)."""
    if not targets:
        return []
    override = env.get(DBT_TARGET_ENV)
    if override:
        v = classify_connection(override, policy)
        return [Verdict(f"dbt target {override}", v.klass, f"{DBT_TARGET_ENV} in the env file: {v.why}")]
    out = []
    for tgt, where in targets:
        if tgt == "<profile default>":
            out.append(Verdict(f"dbt target <profile default> ({where})", "unknown", f"the step names no target, so dbt uses the profile's default target, often production; set {DBT_TARGET_ENV}=<dev target> in the env file"))
            continue
        v = classify_connection(tgt, policy)
        why = v.why.replace("the connection id", "the target name")
        if v.klass != "nonprod":
            why += f"; set {DBT_TARGET_ENV}=<dev target> in the env file to run every dbt step against it"
        out.append(Verdict(f"dbt target {tgt} ({where})", v.klass, why))
    return out


def parse_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for ln in path.read_text(encoding="utf-8").splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        env[k.strip().removeprefix("export ").strip()] = v.strip()
    return env


def print_verdicts(verdicts: list[Verdict], out=sys.stdout) -> None:
    for v in verdicts:
        flag = "REFUSED" if v.refused else ("CONFIRMED" if v.confirmed and v.klass in ("production", "unknown") else "ok")
        print(f"  {flag:9} {v.klass:10} {v.target}: {v.why}", file=out)


def decide(verdicts: list[Verdict], what: str) -> int:
    refused = [v for v in verdicts if v.refused]
    confirmed = [v for v in verdicts if v.confirmed and v.klass in ("production", "unknown")]
    if confirmed:
        print(f"WARNING: {len(confirmed)} production or unknown target(s) were confirmed by --confirm-production: {', '.join(v.target for v in confirmed)}. "
              "This run may read or WRITE production data.", file=sys.stderr)
    if refused:
        print(f"prod_guard: {what} refused: {len(refused)} target(s) are production or unknown ({', '.join(v.target for v in refused)}). Point the run at dev or staging "
              "connections, or list a non-production host in the policy (nonprod_hosts). Only if the user has explicitly approved this exact production target in chat: "
              "--confirm-production <target>.", file=sys.stderr)
        return 3
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--policy", help="policy JSON (default: $AIRFLOW_MIGRATION_SAFETY_POLICY, else ./migration_safety.json if present)")
    ap.add_argument("--confirm-production", action="append", default=[], metavar="TARGET",
                    help="lift the refusal for this exact host / variable (repeatable). ONLY after the user explicitly approved running against it")
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("check-host")
    h.add_argument("host", nargs="+")
    c = sub.add_parser("check-connection")
    c.add_argument("conn_id", nargs="+")
    e = sub.add_parser("check-env")
    e.add_argument("env_file")
    e.add_argument("--only", nargs="*")
    p = sub.add_parser("check-project")
    p.add_argument("project")
    p.add_argument("--env-file", help="the values the run will use (KEY=VALUE lines); without it, the current environment is read")
    p.add_argument("--report", help="the converter's report.json (adds the connection variable names it lists)")
    sub.add_parser("init-policy")
    a = ap.parse_args(argv)
    if a.cmd == "init-policy":
        print(json.dumps({"nonprod_hosts": ["*.dev.example.internal"], "production_hosts": [], "nonprod_connections": [], "production_connections": [],
                          "production_deployments": ["prod", "production"]}, indent=2))
        return 0
    pol = Policy.load(a.policy)
    if a.cmd == "check-host":
        vs = [classify_host(host_of(x) or x, pol) for x in a.host]
    elif a.cmd == "check-connection":
        vs = [classify_connection(x, pol) for x in a.conn_id]
    elif a.cmd == "check-env":
        vs = classify_env(parse_env_file(Path(a.env_file)), pol, a.only)
    else:
        names = project_env_names(Path(a.project), Path(a.report) if a.report else None)
        env = parse_env_file(Path(a.env_file)) if a.env_file else dict(os.environ)
        missing = sorted(n for n in names if n not in env)
        vs = classify_env({n: env[n] for n in names if n in env}, pol)
        vs += classify_env({k: v for k, v in env.items() if k.upper() in PROD_ENV_NAMES}, pol)
        vs += classify_dbt_targets(project_dbt_targets(Path(a.project)), env, pol)
        print(f"project reads {len(names)} environment variable(s); {len(missing)} not set in the run's environment" + (f": {', '.join(missing)}" if missing else ""))
    apply_confirmations(vs, a.confirm_production)
    print_verdicts(vs)
    return decide(vs, a.cmd)


if __name__ == "__main__":
    sys.exit(main())
