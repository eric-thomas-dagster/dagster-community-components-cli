"""Load a Dagster project's definitions in a subprocess and report them as JSON: assets (key, parents, retries, automation), asset checks, schedules and sensors
(with the assets each one targets). The acceptance gates read the converter's project and a rewrite the same way.

A project with `src/<pkg>/definitions.py` is loaded through it (so `defs_with_automation_rules` and other wrappers apply); otherwise `defs/` is loaded with
`load_from_defs_folder`.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from .spec import norm_text

SCRIPT = r'''
import importlib, json, sys, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
import dagster as dg
pkg = sys.argv[1]
try:
    mod = importlib.import_module(pkg + ".definitions")
    d = getattr(mod, "defs")
    defs = d if isinstance(d, dg.Definitions) else d()
except ModuleNotFoundError:
    defs = dg.load_from_defs_folder(path_within_project=Path("src") / pkg)
g = defs.resolve_asset_graph()
repo = defs.get_repository_def()
retries, pools = {}, {}
for a in defs.assets or []:
    if isinstance(a, dg.AssetsDefinition):
        ops = list(a.node_def.iterate_op_defs()) if hasattr(a.node_def, "iterate_op_defs") else [a.node_def]
        rp = [o.retry_policy for o in ops if getattr(o, "retry_policy", None)]
        pl = sorted({o.pool for o in ops if getattr(o, "pool", None)})
        for k in a.keys:
            retries[k.to_user_string()] = max((r.max_retries for r in rp), default=0)
            pools[k.to_user_string()] = pl[0] if pl else ""
def job_assets(name):
    try:
        return sorted(k.to_user_string() for k in repo.get_job(name).asset_layer.selected_asset_keys)
    except Exception:
        return []
assets = []
for k in sorted(g.get_all_asset_keys(), key=lambda x: x.to_user_string()):
    n = g.get(k)
    s = k.to_user_string()
    assets.append({"key": s, "parents": sorted(p.to_user_string() for p in n.parent_keys), "retries": retries.get(s, 0), "pool": pools.get(s, ""), "executable": bool(n.is_executable),
                   "automation": str(n.automation_condition) if n.automation_condition is not None else None, "kinds": sorted(n.kinds or [])})
def jn(s):
    try:
        return s.job_name
    except Exception:
        return None
scheds = [{"name": s.name, "cron": getattr(s, "cron_schedule", None), "timezone": getattr(s, "execution_timezone", None), "assets": job_assets(jn(s)) if jn(s) else [],
           "status": str(getattr(s, "default_status", ""))} for s in defs.schedules or []]
sens = [{"name": s.name, "assets": job_assets(jn(s)) if jn(s) else [], "status": str(getattr(s, "default_status", ""))} for s in defs.sensors or []]
checks = []
for c in [*(defs.asset_checks or []), *(defs.assets or [])]:
    for ck in getattr(c, "check_keys", []) or []:
        checks.append({"asset": ck.asset_key.to_user_string(), "name": ck.name})
print("SS_INTROSPECT=" + json.dumps({"assets": assets, "schedules": scheds, "sensors": sens, "checks": checks}))
'''


def package_of(project: Path) -> str:
    src = Path(project) / "src"
    for p in sorted(src.iterdir()) if src.is_dir() else []:
        if (p / "defs").is_dir():
            return p.name
    raise FileNotFoundError(f"no src/<package>/defs in {project}")


def default_python(project: Path) -> str:
    for c in (Path(project) / ".venv" / "Scripts" / "python.exe", Path(project) / ".venv" / "bin" / "python"):
        if c.exists():
            return str(c)
    return sys.executable


def env_for(project: Path, extra: dict | None = None) -> dict:
    project = Path(project).resolve()
    e = dict(os.environ)
    e["PYTHONPATH"] = os.pathsep.join([str(project / "src"), str(project), e.get("PYTHONPATH", "")]).strip(os.pathsep)
    e.update(extra or {})
    return e


def introspect(project: Path, python: str | None = None, pkg: str | None = None) -> tuple[dict | None, str]:
    project = Path(project).resolve()
    pkg = pkg or package_of(project)
    p = subprocess.run([python or default_python(project), "-c", SCRIPT, pkg], cwd=project, capture_output=True, text=True, env=env_for(project))
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("SS_INTROSPECT=")), None)
    if p.returncode != 0 or line is None:
        err = [ln for ln in (p.stderr or p.stdout).splitlines() if ln.strip() and "Warning" not in ln and "warnings.warn" not in ln]
        return None, "\n".join(err[-12:])[-1500:]
    return json.loads(line[len("SS_INTROSPECT="):]), ""


# ---------------------------------------------------------------- source corpus


def _str_of(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "{?}" for v in node.values)
    return None


def _yaml_strings(x: Any):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _yaml_strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from _yaml_strings(v)


def corpus(files: list[Path]) -> list[str]:
    """Normalised text of a set of source files: each file's raw text, every Python string literal, every YAML string value (and any .sql/.groovy/.js file)."""
    out: list[str] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        out.append(norm_text(text))
        if f.suffix == ".py":
            try:
                out += [norm_text(s) for n in ast.walk(ast.parse(text)) if (s := _str_of(n))]
            except SyntaxError:
                pass
        elif f.suffix in (".yaml", ".yml"):
            try:
                for doc in yaml.safe_load_all(text):
                    out += [norm_text(s) for s in _yaml_strings(doc)]
            except yaml.YAMLError:
                pass
    return [c for c in out if c]


SOURCE_SUFFIXES = (".py", ".yaml", ".yml", ".sql", ".groovy", ".js", ".hql")


def unit_files(project: Path, pkg: str, unit_id: str) -> list[Path]:
    root = Path(project) / "src" / pkg / "defs"
    files: list[Path] = []
    d = root / unit_id
    if d.is_dir():
        files += [p for p in sorted(d.rglob("*")) if p.is_file() and p.suffix in SOURCE_SUFFIXES and "__pycache__" not in p.parts]
    f = root / f"{unit_id}.py"
    if f.exists():
        files.append(f)
    return files


# ---------------------------------------------------------------- header docstring accounting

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
    """For each object id: the verb and the backticked names right after it on the header line that accounts for it. A missing id is absent from the result."""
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
            while j < len(lines) and lines[j].startswith((" ", "\t")) and lines[j].strip() and not pat.match(lines[j]):
                rest += " " + lines[j].strip()
                j += 1
            v = re.search(VERBS, rest)
            if not v:
                continue
            clause = re.split(r"\(|;| - ", rest[v.end():])[0]
            res[oid] = {"verb": v.group(1), "names": re.findall(r"`([^`]+)`", clause), "text": rest, "reimplemented": "reimplemented" in rest}
            break
    return res
