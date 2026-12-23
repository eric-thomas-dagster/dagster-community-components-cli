#!/usr/bin/env python3
"""The safe validation ladder for converted (or rewritten) Dagster code: each level runs only what it needs, and nothing touches a real system unless a person chose it.

    python3 safe_validate.py <dagster project> [--report report.json] [--manifest manifest.json]                      # level static (the default)
    python3 safe_validate.py <dagster project> --level mock                                                           # + the generated tests, network blocked
    python3 safe_validate.py <dagster project> --level staging --env-file .env.staging --job <job> [--partition P]     # PLAN only: prints what would run
    python3 safe_validate.py <dagster project> --level staging --env-file .env.staging --job <job> --run              # runs it, after prod_guard passes

Levels (each includes the ones above it; see reference/safe-validation.md):

  static   Loads the definitions WITHOUT materializing anything: `dg check defs` and `dg list defs --json`, in an environment with every credential variable of the parent removed
           and every variable the project reads set to an inert placeholder (`https://<name>.invalid`, `placeholder`): a placeholder cannot reach any host, so even code that
           connects at import time fails instead of touching data. With --manifest, also `validate_defs.py` (definitions match the plan). Writes `.env.validation` (names and
           placeholders only) for reuse.
  mock     Runs the converter's generated tests (`tests/test_<dag>.py`) with the same placeholders, under the execution guard (parity/exec_guard.py): non-loopback network is refused
           in Python processes and common network CLIs (curl, psql, aws, ...) are shadowed. Tests for DAGs with external systems only check load and shape (a visible SKIP),
           so this level executes only DAGs that have no external system.
  staging  A real run against DEV or STAGING connections. Refuses unless: --env-file is given (the parent environment's credentials are never used); prod_guard.py classifies
           every host, database URL, workspace and deployment the project reads from that file as inert or nonprod (production AND unknown are refused; `--confirm-production
           TARGET` lifts it for one exact target, only after the user approved it in chat); an explicit --job or --assets selection is given; DAGSTER_HOME is a fresh temporary
           instance (never a shared or Dagster+ deployment). Without --run it prints the plan and exits 0.
  compare  Not run here: compare_outputs.py compares the Airflow and Dagster outputs (row counts, column checksums, sampled rows) on non-prod data, read-only, and checks both
           sides with prod_guard first.

Exit codes: 0 passed (or plan printed); 1 a check failed; 3 refused by the production guard; 2 usage error.
This tool never pauses, unpauses, deploys or deletes anything, and never reads a secret value: it reports variable names only.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "parity"))
import exec_guard as EG  # noqa: E402
import prod_guard as PG  # noqa: E402

LEVELS = ("static", "mock", "staging")


def placeholder(name: str) -> str:
    """An inert value for a variable: a URL or host under the reserved `.invalid` TLD (never resolves), a number for a port or id, else the word `placeholder`."""
    u = name.upper()
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "x"
    if u.endswith(("_PORT",)):
        return "1"
    if u.endswith(("_ACCOUNT_ID", "_ID")) and "CLIENT" not in u:
        return "0"
    if u.endswith(("_URL", "_URI", "_DSN", "_CONN_STR", "_CONNECTION_STRING")) or u.startswith("AIRFLOW_CONN_"):
        if "SQL" in u or "DB" in u or "WAREHOUSE" in u or u.startswith("AIRFLOW_CONN_") or u.endswith("_URL") and "WEBHOOK" not in u and "BASE" not in u:
            return f"postgresql://placeholder:placeholder@{slug}.invalid:1/placeholder"
        return f"https://{slug}.invalid"
    if u.endswith(("_HOST", "_HOSTNAME", "_SERVER", "_ENDPOINT", "_WORKSPACE")):
        return f"https://{slug}.invalid" if "DATABRICKS" in u or u.endswith(("_ENDPOINT", "_WORKSPACE")) else f"{slug}.invalid"
    if u.endswith("_HTTP_PATH"):
        return "/sql/1.0/warehouses/placeholder"
    if u.endswith("_HEADERS"):
        return "{}"
    return "placeholder"


def validation_env(project: Path, report: Path | None, extra: dict[str, str] | None = None) -> tuple[dict[str, str], list[str], list[str]]:
    """The environment for static and mock levels: the parent's, minus every credential variable (exec_guard's list), plus a placeholder for each variable the project reads."""
    env = dict(os.environ)
    removed = EG.scrub_env(env)
    names = sorted(PG.project_env_names(project, report))
    ph = {n: placeholder(n) for n in names}
    env.update(ph)
    env.update(extra or {})
    return env, removed, names


def run(cmd: list[str], cwd: Path, env: dict[str, str], timeout: int = 900) -> subprocess.CompletedProcess:
    print(f"$ {' '.join(cmd)}", flush=True)
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, encoding="utf-8")


def dg_cmd(project: Path) -> list[str]:
    """The project's own `dg`, else `uv run --no-sync --offline dg` (the same rule as validate_defs.py: the static level never installs or syncs)."""
    return EG.dg_command(project) if shutil.which("uv") or (Path(project) / ".venv" / "bin" / "dg").exists() else ["dg"]


def level_static(project: Path, report: Path | None, manifest: Path | None, env: dict[str, str]) -> tuple[bool, dict]:
    out: dict = {}
    ok = True
    env = EG.child_env(env)                          # the placeholders are inert, and the guard also refuses any non-loopback connection the project's import attempts
    env["UV_NO_SYNC"] = "1"
    env["UV_OFFLINE"] = "1"
    project = Path(project).resolve()
    p = run([*dg_cmd(project), "check", "defs"], project, env)
    out["check_defs"] = p.returncode == 0
    if p.returncode != 0:
        ok = False
        print((p.stdout + p.stderr)[-4000:])
    p = run([*dg_cmd(project), "list", "defs", "--json"], project, env)
    if p.returncode == 0 and "{" in p.stdout:
        d = json.loads(p.stdout[p.stdout.find("{"):])
        out["defs"] = {k: len(v) for k, v in d.items() if isinstance(v, list)}
        print(f"  definitions load: {out['defs']}")
    else:
        ok = False
        out["defs"] = None
        print((p.stdout + p.stderr)[-2000:])
    if manifest:
        p = run([sys.executable, str(HERE / "validate_defs.py"), str(project), "--manifest", str(manifest), "--execute", "--sandbox-env", str(project / ".env.validation")], project, env)
        out["validate_defs"] = p.returncode == 0
        ok = ok and p.returncode == 0
        print(p.stdout[-3000:])
    return ok, out


def level_mock(project: Path, env: dict[str, str]) -> tuple[bool, dict]:
    tests = project / "tests"
    if not tests.exists() or not any(tests.glob("test_*.py")):
        print("  no generated tests under tests/: skipped (write them with convert_ir.py, or add your own)")
        return True, {"tests": "none"}
    EG._state["allow"] = set()                      # loopback only: the generated tests use stand-ins
    genv = EG.child_env(env)
    genv.pop("CONVERTED_TESTS_RUN_SHELL", None)     # shell tasks would execute arbitrary commands: never in this level
    cmd = ["uv", "run", "pytest", "-q", "tests"] if shutil.which("uv") else [sys.executable, "-m", "pytest", "-q", "tests"]
    p = run(cmd, project, genv, timeout=1800)
    if "Failed to spawn: `pytest`" in p.stderr or "No module named pytest" in p.stderr:
        print("  pytest is not installed in the project environment: `uv add --dev pytest` in the project, then run this level again")
        return False, {"tests": "pytest missing"}
    tail = (p.stdout + p.stderr).strip().splitlines()[-15:]
    print("\n".join("  " + x for x in tail))
    m = re.search(r"(\d+) passed", p.stdout)
    s = re.search(r"(\d+) skipped", p.stdout)
    f = re.search(r"(\d+) failed", p.stdout)
    return p.returncode in (0, 5), {"passed": int(m.group(1)) if m else 0, "skipped": int(s.group(1)) if s else 0, "failed": int(f.group(1)) if f else 0}


def level_staging(project: Path, report: Path | None, a: argparse.Namespace) -> int:
    if not a.env_file:
        print("safe_validate: --level staging needs --env-file with DEV or STAGING values; the parent environment's credentials are never used for a real run.", file=sys.stderr)
        return 2
    if not (a.job or a.assets):
        print("safe_validate: --level staging needs an explicit --job or --assets selection (never 'everything').", file=sys.stderr)
        return 2
    pol = PG.Policy.load(a.policy)
    file_env = PG.parse_env_file(Path(a.env_file))
    names = PG.project_env_names(project, report)
    missing = sorted(n for n in names if n not in file_env)
    verdicts = PG.classify_env({n: file_env[n] for n in names if n in file_env}, pol)
    verdicts += PG.classify_env({k: v for k, v in {**os.environ, **file_env}.items() if k.upper() in PG.PROD_ENV_NAMES}, pol)
    verdicts += PG.classify_dbt_targets(PG.project_dbt_targets(project), file_env, pol)      # dbt steps: the target in the code (`--target prod`) or the profile's default
    if any(k.startswith("DAGSTER_CLOUD_") for k in file_env) or os.environ.get("DAGSTER_CLOUD_API_TOKEN"):
        verdicts.append(PG.Verdict("DAGSTER_CLOUD_*", "production", "a Dagster+ deployment would run this; staging validation uses a local, temporary instance only"))
    PG.apply_confirmations(verdicts, a.confirm_production)
    print(f"production guard over {len(names)} variable(s) the project reads ({len(missing)} not in {a.env_file}" + (f": {', '.join(missing)}" if missing else "") + "):")
    PG.print_verdicts(verdicts)
    rc = PG.decide(verdicts, "staging run")
    if rc:
        return rc
    if missing:
        print(f"safe_validate: {len(missing)} variable(s) the project reads are not in {a.env_file}; a real run would fail or fall back to a default. Add them (dev/staging values).",
              file=sys.stderr)
        return 1
    sel = ["--job", a.job] if a.job else ["--assets", a.assets]
    if a.partition:
        sel += ["--partition", a.partition]
    cmd = [*dg_cmd(project), "launch", *sel]
    print("\nPLAN (staging level): " + " ".join(cmd))
    print(f"  with: the values of {a.env_file} only (parent credentials removed), DAGSTER_HOME = a new temporary directory (a local, throwaway instance)")
    if not a.run:
        print("  not run: add --run to execute this plan. Confirm with the user first that these connections are dev or staging.")
        return 0
    env = dict(os.environ)
    EG.scrub_env(env)
    env.update(file_env)
    env["DAGSTER_HOME"] = tempfile.mkdtemp(prefix="dagster_home_validation_")
    (Path(env["DAGSTER_HOME"]) / "dagster.yaml").write_text("telemetry:\n  enabled: false\n", encoding="utf-8")
    p = run(cmd, project, env, timeout=a.timeout)
    print((p.stdout + p.stderr)[-6000:])
    print(f"staging run {'succeeded' if p.returncode == 0 else 'FAILED'}; run history is in {env['DAGSTER_HOME']} (delete it when done). "
          "Next: compare_outputs.py against the Airflow run of the same logical date on the same non-prod data.")
    return 0 if p.returncode == 0 else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help="the Dagster project root (the folder with pyproject.toml)")
    ap.add_argument("--level", choices=LEVELS, default="static")
    ap.add_argument("--report", help="the converter's report.json (adds the connection variable names it lists)")
    ap.add_argument("--manifest", help="manifest.json: also run validate_defs.py (definitions match the plan)")
    ap.add_argument("--env-file", help="staging: KEY=VALUE lines with DEV/STAGING values (required for staging)")
    ap.add_argument("--job")
    ap.add_argument("--assets", help="comma-separated asset selection (staging)")
    ap.add_argument("--partition")
    ap.add_argument("--run", action="store_true", help="staging: execute the plan (default: print it)")
    ap.add_argument("--policy", help="prod_guard policy JSON (default: ./migration_safety.json)")
    ap.add_argument("--confirm-production", action="append", default=[], metavar="TARGET",
                    help="lift the production refusal for this exact target. ONLY after the user explicitly approved it in chat")
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("--out", help="write the results as JSON here")
    a = ap.parse_args(argv)
    project = Path(a.project).resolve()
    report = Path(a.report).resolve() if a.report else None
    if a.level == "staging":
        print("== level static (always first) ==")
    env, removed, names = validation_env(project, report)
    print(f"validation environment: {len(removed)} credential variable(s) of the parent removed; {len(names)} variable(s) the project reads set to inert placeholders")
    (project / ".env.validation").write_text("# inert placeholders written by safe_validate.py: no value here reaches a real system\n" +
                                             "".join(f"{n}={placeholder(n)}\n" for n in names), encoding="utf-8")
    results: dict = {"level": a.level}
    ok, results["static"] = level_static(project, report, Path(a.manifest) if a.manifest else None, env)
    print(f"static: {'PASS' if ok else 'FAIL'}")
    if ok and a.level in ("mock", "staging"):
        print("== level mock ==")
        ok_m, results["mock"] = level_mock(project, env)
        ok = ok and ok_m
        print(f"mock: {'PASS' if ok_m else 'FAIL'}")
    rc = 0 if ok else 1
    if ok and a.level == "staging":
        print("== level staging ==")
        rc = level_staging(project, report, a)
        results["staging"] = {"exit": rc, "ran": bool(a.run and rc == 0)}
    if a.out:
        Path(a.out).write_text(json.dumps(results, indent=2), encoding="utf-8")
    return rc


if __name__ == "__main__":
    sys.exit(main())
