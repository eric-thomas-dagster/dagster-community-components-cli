"""Load a Dagster project's definitions in a subprocess (the interpreter given, which needs dagster) and report them as JSON: assets (key, parents), asset checks,
jobs, schedules, sensors. Also: where a unit's files are, their header docstrings, and the header-line grammar that accounts for each snap.
Ported from the RunMyJobs skill's rewrite route (same grammar, so the routes stay aligned)."""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MARK = "SL_INTROSPECT="
SCRIPT = r'''
import json, sys, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
import dagster as dg
pkg = sys.argv[1]
defs = dg.load_from_defs_folder(path_within_project=Path("src") / pkg)
g = defs.resolve_asset_graph()
assets = []
for k in sorted(g.get_all_asset_keys(), key=lambda x: x.to_user_string()):
    n = g.get(k)
    assets.append({"key": k.to_user_string(), "parents": sorted(p.to_user_string() for p in n.parent_keys), "executable": bool(n.is_executable)})
jobs = []
for j in defs.jobs or []:
    jobs.append({"name": j.name})
scheds = [{"name": s.name, "cron": getattr(s, "cron_schedule", None), "timezone": getattr(s, "execution_timezone", None)} for s in defs.schedules or []]
sens = [{"name": s.name} for s in defs.sensors or []]
checks = []
for c in defs.asset_checks or []:
    for ck in getattr(c, "check_keys", []):
        checks.append({"asset": ck.asset_key.to_user_string(), "name": ck.name})
for a in defs.assets or []:
    for ck in getattr(a, "check_keys", []) or []:
        checks.append({"asset": ck.asset_key.to_user_string(), "name": ck.name})
print("SL_INTROSPECT=" + json.dumps({"assets": assets, "jobs": jobs, "schedules": scheds, "sensors": sens, "checks": checks}))
'''


def package_of(project: Path) -> str:
    src = project / "src"
    for p in sorted(src.iterdir()) if src.is_dir() else []:
        if (p / "defs").is_dir():
            return p.name
    raise FileNotFoundError(f"no src/<package>/defs in {project}")


def env_for(project: Path) -> dict:
    project = Path(project).resolve()
    e = dict(os.environ)
    e["PYTHONPATH"] = os.pathsep.join([str(project / "src"), str(project), e.get("PYTHONPATH", "")]).strip(os.pathsep)
    e.setdefault("PYTHONIOENCODING", "utf-8")
    return e


def introspect(project: Path, python: str = sys.executable, pkg: str | None = None) -> tuple[dict | None, str]:
    project = Path(project).resolve()
    pkg = pkg or package_of(project)
    p = subprocess.run([python, "-c", SCRIPT, pkg], cwd=project, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_for(project), timeout=600)
    line = next((ln for ln in (p.stdout or "").splitlines() if ln.startswith(MARK)), None)
    if p.returncode != 0 or line is None:
        err = [ln for ln in (p.stderr or p.stdout or "").splitlines() if ln.strip() and "Warning" not in ln and "warnings.warn" not in ln]
        return None, "\n".join(err[-12:])[-1500:]
    return json.loads(line[len(MARK):]), ""


def dg_command(python: str) -> list[str] | None:
    """`dg` next to the interpreter (a venv's bin/ or Scripts/), else on PATH."""
    d = Path(python).parent
    for name in ("dg", "dg.exe"):
        if (d / name).exists():
            return [str(d / name)]
    w = shutil.which("dg")
    return [w] if w else None


def unit_files(project: Path, pkg: str, unit_id: str) -> list[Path]:
    root = project / "src" / pkg / "defs"
    files: list[Path] = []
    d = root / unit_id
    if d.is_dir():
        files += [p for p in sorted(d.rglob("*")) if p.is_file() and p.suffix in (".py", ".yaml", ".yml") and "__pycache__" not in p.parts]
    f = root / f"{unit_id}.py"
    if f.exists():
        files.append(f)
    return files


VERBS = r"(replaced by|folded into|merged into|dropped|reimplemented)"


def docstrings(files: list[Path]) -> str:
    out = []
    for f in files:
        if f.suffix == ".py":
            try:
                d = ast.get_docstring(ast.parse(f.read_text(encoding="utf-8-sig")))
            except SyntaxError:
                d = None
            if d:
                out.append(d)
    return "\n".join(out)


def parse_accounting(doc: str, ids: list[str]) -> dict[str, dict]:
    """For each object id: the verb and the asset keys (backticked, right after the verb) on the header line that accounts for it. A missing id is absent."""
    res: dict[str, dict] = {}
    lines = doc.splitlines()
    for oid in ids:
        pat = re.compile(r"^\s*[-*]?\s*`?" + re.escape(oid) + r"`?\s*(?:\([^)]*\))?\s*[:\-]\s*(.*)$")
        for i, ln in enumerate(lines):
            m = pat.match(ln)
            if not m:
                continue
            rest = m.group(1)
            j = i + 1
            while j < len(lines) and lines[j].startswith((" ", "\t")) and lines[j].strip() and not pat.match(lines[j]):      # a wrapped continuation line
                rest += " " + lines[j].strip()
                j += 1
            v = re.search(VERBS, rest)
            if not v:
                continue
            clause = re.split(r"\(|;| - | depends | after | using | with ", rest[v.end():])[0]     # only what follows the verb; details come after a parenthesis
            res[oid] = {"verb": v.group(1), "assets": re.findall(r"`([^`]+)`", clause), "text": rest}
            break
    return res
