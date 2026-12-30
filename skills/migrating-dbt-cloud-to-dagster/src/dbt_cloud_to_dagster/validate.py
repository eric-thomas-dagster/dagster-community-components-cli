"""Validation gates for a converted project.

1. files: every defs.yaml and profiles.yml parses; profiles.yml holds no literal credential (only env_var() references).
2. defs: `dg check defs` passes in the project (the dbt project is parsed with placeholder credentials).
3. selection drift: for the jobs that list resolved keys (SELECTION_RESOLVED), the dbt selection re-evaluated against the dbt project
   as it is now still gives exactly the assets and checks in the job's defs.yaml. Jobs written with `asset_job` `dbt_selection` are
   skipped: the registry evaluates their selection whenever definitions load, so they cannot drift.
4. execute (only with --execute): launch every converted job with `dg launch --job`. Refused unless the profiles.yml output that
   DBT_TARGET selects is DuckDB, or --allow-target names it: never run against a production warehouse without explicit approval.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

from .convert import loom_config, parse_manifest, ref, restore_upstream
from .selection import Resolver
from .steps import parse_steps

LITERAL_SECRET = re.compile(r"^\s*(password|token|private_key|private_key_passphrase|client_secret|keyfile_json|api_key)\s*:\s*(?!.*env_var\()\S", re.I | re.M)


def _dg() -> str:
    cand = Path(sys.executable).parent / ("dg.exe" if os.name == "nt" else "dg")
    return str(cand) if cand.exists() else (shutil.which("dg") or "dg")


def _env() -> dict[str, str]:
    """os.environ with this interpreter's scripts dir first on PATH (dagster-dbt looks for `dbt` there)."""
    env = dict(os.environ)
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    return env


def _pkg(root: Path) -> str:
    m = re.search(r'root_module\s*=\s*"([^"]+)"', (root / "pyproject.toml").read_text(encoding="utf-8"))
    if not m:
        raise ValueError(f"{root}/pyproject.toml has no [tool.dg.project] root_module")
    return m.group(1)


def gate_files(root: Path) -> list[str]:
    errs = []
    for f in sorted(root.rglob("*.yaml")) + sorted(root.rglob("profiles.yml")):
        if "dbt_projects" in f.parts or ".local_defs_state" in f.parts:
            continue
        try:
            list(yaml.safe_load_all(f.read_text(encoding="utf-8")))
        except yaml.YAMLError as exc:
            errs.append(f"{f.relative_to(root)}: {exc}")
        if f.name == "profiles.yml" and LITERAL_SECRET.search(f.read_text(encoding="utf-8")):
            errs.append(f"{f.relative_to(root)}: a credential field holds a literal value; use env_var()")
    return errs


def placeholder_env(root: Path) -> dict[str, str]:
    """Credential env vars the profiles read, with placeholders when unset (enough for dbt parse / dg check)."""
    env = _env()
    for f in root.rglob("profiles.yml"):
        if "dbt_projects" in f.parts:
            continue
        for name in re.findall(r"env_var\('([A-Z0-9_]+)'\)", f.read_text(encoding="utf-8")):
            env.setdefault(name, "parse-placeholder")
    return env


def gate_defs(root: Path) -> tuple[bool, str]:
    r = subprocess.run([_dg(), "check", "defs"], cwd=str(root), env=placeholder_env(root), capture_output=True, text=True, encoding="utf-8")
    return r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def _manifest(root: Path, pkg: str, report: dict[str, Any], proj: dict[str, Any], target: str | None, done: dict[str, str]) -> Path:
    """The project's manifest as it is now, with the projects it refers to parsed first."""
    base = root / "src" / pkg
    work = Path(tempfile.mkdtemp(prefix="dbtc2d_drift_"))
    names = proj.get("upstream") or []
    for n in names:
        if n not in done:
            up = next((p for p in report["projects"] if p.get("dbt_name") == n and (base / "dbt_projects" / p["slug"]).is_dir()), None)
            done[n] = str(_manifest(root, pkg, report, up, target, done) if up else base / "dbt_manifests" / f"{n}.json")
    pdir = base / "dbt_profiles" / proj["slug"]
    creds = re.findall(r"env_var\('([A-Z0-9_]+)'\)", (pdir / "profiles.yml").read_text(encoding="utf-8"))
    loom = loom_config(names, done, work / "upstream")
    mf = parse_manifest(base / "dbt_projects" / proj["slug"], pdir, proj["profile"], target or proj.get("parse_target") or proj["default_target"], creds, work, loom)
    if names:
        restore_upstream(mf, names, work / "upstream")
    return mf


def gate_drift(root: Path, report: dict[str, Any], target: str | None = None) -> list[str]:
    pkg = _pkg(root)
    problems: list[str] = []
    done: dict[str, str] = {}
    for proj in report["projects"]:
        if proj["status"] == "defer":
            continue
        dbt_dir = root / "src" / pkg / "dbt_projects" / proj["slug"]
        if not any(j["status"] == "convert" and j["project_id"] == proj["id"] and not j.get("dbt_selection") for j in report["jobs"]):
            continue                            # every job keeps its dbt selection: nothing to drift
        if not (dbt_dir / "dbt_project.yml").is_file():
            if not any(j["status"] == "convert" and j["project_id"] == proj["id"] for j in report["jobs"]):
                continue                        # inventoried only (not cloned yet): no converted job to drift
            problems.append(f"{proj['name']}: {dbt_dir} is missing (clone it first)")
            continue
        mf = _manifest(root, pkg, report, proj, target, done)
        res = Resolver(mf, dbt_dir, upstream=proj.get("upstream"), key_rule=bool(report.get("key_rule")))
        for j in report["jobs"]:
            if j["status"] != "convert" or j["project_id"] != proj["id"] or j.get("dbt_selection"):
                continue
            assets: list[str] = []
            checks: list[str] = []
            for s in parse_steps(j["steps"]):
                if s.selects_nodes and not s.error:
                    r = res.resolve_step(s)
                    assets += [a for a in r["assets"] if a not in assets]
                    checks += [c for c in r["checks"] if c not in checks]
            if set(assets) != set(j["assets"]) or set(checks) != set(j["checks"]):
                problems.append(f"job {ref(j)} ({j['name']}): selection now gives +{sorted(set(assets) - set(j['assets']))} "
                                f"-{sorted(set(j['assets']) - set(assets))} assets, +{len(set(checks) - set(j['checks']))} "
                                f"-{len(set(j['checks']) - set(checks))} checks; convert again")
    return problems


def target_type(root: Path, proj: dict[str, Any], target: str) -> str | None:
    pkg = _pkg(root)
    d = yaml.safe_load((root / "src" / pkg / "dbt_profiles" / proj["slug"] / "profiles.yml").read_text(encoding="utf-8"))
    out = (d.get(proj["profile"]) or {}).get("outputs", {}).get(target) or {}
    return out.get("type")


def gate_execute(root: Path, report: dict[str, Any], allow_target: str | None = None, jobs: list[int] | None = None) -> list[dict[str, Any]]:
    target = os.environ.get("DBT_TARGET")
    results = []
    all_duckdb = True
    for proj in report["projects"]:
        if proj["status"] == "defer":
            continue
        t = target or proj["default_target"]
        ty = target_type(root, proj, t)
        all_duckdb = all_duckdb and ty == "duckdb"
        if ty != "duckdb" and t != allow_target:
            raise PermissionError(f"refusing to run {proj['name']} against target {t!r} ({ty}): set DBT_TARGET to a DuckDB output "
                                  f"(convert with --local-duckdb) or pass --allow-target {t} after the owner approves running there")
    env = _env()
    order = [j for j in report["jobs"] if j["status"] == "convert" and (jobs is None or j["id"] in jobs)]
    for j in order:
        cmd = [_dg(), "launch", "--job", j["dagster_job"]]
        if all_duckdb:
            # DuckDB allows one writer process: run the steps one after another (freshness checks open the file too)
            cmd += ["--config-json", json.dumps({"execution": {"config": {"in_process": {}}}})]
        r = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True, text=True, encoding="utf-8")
        out = r.stdout + r.stderr
        results.append({"job": j["dagster_job"], "id": j["id"], "ok": r.returncode == 0 and "RUN_FAILURE" not in out, "tail": out[-3000:]})
    return results


def run(root: str | Path, *, execute: bool = False, allow_target: str | None = None, skip_defs: bool = False) -> dict[str, Any]:
    root = Path(root).resolve()
    report = json.loads((root / "migration_report.json").read_text(encoding="utf-8"))
    out: dict[str, Any] = {"files": gate_files(root)}
    if not skip_defs:
        ok, tail = gate_defs(root)
        out["defs"] = {"ok": ok, "tail": tail}
    out["drift"] = gate_drift(root, report)
    if execute:
        out["execute"] = gate_execute(root, report, allow_target)
    out["ok"] = (not out["files"] and out.get("defs", {"ok": True})["ok"] and not out["drift"]
                 and all(r["ok"] for r in out.get("execute", [])))
    return out
