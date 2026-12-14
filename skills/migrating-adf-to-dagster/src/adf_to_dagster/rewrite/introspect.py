"""Read a Dagster project the same way for both routes: its loaded definitions (in a subprocess, as JSON), the text of a unit's files, and the header docstring that accounts for
every source object. Shared by the gates and the equivalence check."""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

MARK = "REWRITE_INTROSPECT="

SCRIPT = r'''
import json, sys, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
import dagster as dg
pkg = sys.argv[1]
defs = dg.load_from_defs_folder(path_within_project=Path("src") / pkg)
g = defs.resolve_asset_graph()
pools, retries = {}, {}
for a in defs.assets or []:
    if not isinstance(a, dg.AssetsDefinition):
        continue
    ops = list(a.node_def.iterate_op_defs()) if hasattr(a.node_def, "iterate_op_defs") else [a.node_def]
    pool = sorted({o.pool for o in ops if getattr(o, "pool", None)})
    rp = [o.retry_policy for o in ops if getattr(o, "retry_policy", None)]
    for k in a.keys:
        pools[k.to_user_string()] = pool
        retries[k.to_user_string()] = max((r.max_retries for r in rp), default=0)
assets = []
for k in sorted(g.get_all_asset_keys(), key=lambda x: x.to_user_string()):
    n = g.get(k)
    s = k.to_user_string()
    assets.append({"key": s, "parents": sorted(p.to_user_string() for p in n.parent_keys), "pool": pools.get(s, []), "retries": retries.get(s, 0),
                   "kinds": sorted(n.kinds or []), "group": n.group_name, "executable": bool(n.is_executable)})
jobs = []
for j in defs.jobs or []:
    try:
        keys = sorted(x.to_user_string() for x in defs.resolve_job_def(j.name).asset_layer.selected_asset_keys)
    except Exception as e:
        keys = ["<could not resolve: %s>" % type(e).__name__]
    jobs.append({"name": j.name, "assets": keys})
repo = defs.get_repository_def()
def _sched_assets(s):
    """The assets a schedule runs, also when it targets assets directly (an anonymous asset job not in defs.jobs)."""
    try:
        return sorted(x.to_user_string() for x in repo.get_job(s.job_name).asset_layer.selected_asset_keys)
    except Exception:
        return []
scheds = [{"name": s.name, "cron": getattr(s, "cron_schedule", None), "timezone": getattr(s, "execution_timezone", None), "job": getattr(s, "job_name", None),
           "assets": _sched_assets(s), "status": str(getattr(s, "default_status", ""))} for s in repo.schedule_defs]   # resolved: a partitioned job's schedule has its cron here
def _jn(s):
    try:
        return s.job_name
    except Exception:
        return None
sens = [{"name": s.name, "status": str(getattr(s, "default_status", "")), "job": _jn(s)} for s in defs.sensors or []]
checks = []
for c in defs.asset_checks or []:
    for ck in getattr(c, "check_keys", []):
        checks.append({"asset": ck.asset_key.to_user_string(), "name": ck.name})
for a in defs.assets or []:
    for ck in getattr(a, "check_keys", []) or []:
        checks.append({"asset": ck.asset_key.to_user_string(), "name": ck.name})
print("REWRITE_INTROSPECT=" + json.dumps({"assets": assets, "jobs": jobs, "schedules": scheds, "sensors": sens, "checks": checks}))
'''


def package_of(project: Path) -> str:
    src = Path(project) / "src"
    for p in sorted(src.iterdir()) if src.is_dir() else []:
        if (p / "defs").is_dir():
            return p.name
    raise FileNotFoundError(f"no src/<package>/defs in {project}")


def env_for(project: Path, extra: dict | None = None) -> dict:
    project = Path(project).resolve()
    e = dict(os.environ)
    e["PYTHONPATH"] = os.pathsep.join([str(project / "src"), str(project), e.get("PYTHONPATH", "")]).strip(os.pathsep)
    e.setdefault("PYTHONIOENCODING", "utf-8")
    e.update(extra or {})
    return e


def introspect(project: Path, python: str = sys.executable, pkg: str | None = None) -> tuple[dict | None, str]:
    project = Path(project).resolve()
    pkg = pkg or package_of(project)
    p = subprocess.run([python, "-c", SCRIPT, pkg], cwd=project, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_for(project))
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith(MARK)), None)
    if p.returncode != 0 or line is None:
        err = [ln for ln in (p.stderr or p.stdout).splitlines() if ln.strip() and "Warning" not in ln and "warnings.warn" not in ln]
        return None, "\n".join(err[-12:])[-1500:]
    return json.loads(line[len(MARK):]), ""


def dg_command(python: str) -> list[str] | None:
    d = Path(python).parent
    for name in ("dg", "dg.exe"):
        if (d / name).exists():
            return [str(d / name)]
    w = shutil.which("dg")
    return [w] if w else None


# ---------------------------------------------------------------- text of the unit


def norm_text(s: str) -> str:
    """How a preserved text is compared: case-folded, whitespace collapsed, quotes and trailing semicolons ignored, parameter references (`${x}`, `$x`, `{x}`, `@{x}`) reduced to `<x>`."""
    s = re.sub(r"@\{([^}]*)\}|\$\{(\w+)\}|\{(\w+)\}|\$(\w+)", lambda m: "<" + next(g for g in m.groups() if g is not None) + ">", s or "")
    s = s.replace('"', "").replace("[", "").replace("]", "")
    s = re.sub(r"\s+", " ", s).strip().rstrip(";").strip()
    return s.casefold()


def _str_of(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        out = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                out.append(str(v.value))
            elif isinstance(v, ast.FormattedValue) and isinstance(v.value, ast.Name):
                out.append("{" + v.value.id + "}")
            else:
                out.append("{?}")
        return "".join(out)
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
    """Normalised text of everything a set of files says: each file's raw text (comments included: a stub keeps its source there), every Python string literal, every YAML string."""
    out: list[str] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        out.append(norm_text(re.sub(r"(?m)^\s*#\s?", "", text)))
        if f.suffix == ".py":
            try:
                out.extend(norm_text(s) for n in ast.walk(ast.parse(text)) if (s := _str_of(n)))
            except SyntaxError:
                pass
        elif f.suffix in (".yaml", ".yml"):
            try:
                for doc in yaml.safe_load_all(text):
                    out.extend(norm_text(s) for s in _yaml_strings(doc))
            except yaml.YAMLError:
                pass
        elif f.suffix == ".sql":
            out.append(norm_text(text))
    return [c for c in out if c]


def unit_files(project: Path, pkg: str, unit_id: str) -> list[Path]:
    root = Path(project) / "src" / pkg / "defs"
    files: list[Path] = []
    d = root / unit_id
    if d.is_dir():
        files += [p for p in sorted(d.rglob("*")) if p.is_file() and p.suffix in (".py", ".yaml", ".yml", ".sql") and "__pycache__" not in p.parts]
    f = root / f"{unit_id}.py"
    if f.exists():
        files.append(f)
    return files


# ---------------------------------------------------------------- the header docstring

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
    """For each object id: the verb and the names (backticked) right after it on the header line that accounts for it. A missing id is absent from the result.

    A line is `<id>: <verb> `<name>`[, `<name>`] (details)`; the id may be backticked. Only what follows the verb up to a parenthesis or semicolon names replacements."""
    res: dict[str, dict] = {}
    lines = doc.splitlines()
    for oid in sorted(ids, key=len, reverse=True):
        pat = re.compile(r"^\s*[-*]?\s*`?" + re.escape(oid) + r"`?\s*(?:\([^)]*\))?\s*:\s*(.*)$")
        for i, ln in enumerate(lines):
            m = pat.match(ln)
            if not m:
                continue
            rest = m.group(1)
            j = i + 1
            while j < len(lines) and lines[j].startswith((" ", "\t")) and lines[j].strip() and not re.match(r"^\s*[-*]\s", lines[j]):
                rest += " " + lines[j].strip()
                j += 1
            v = re.search(VERBS, rest)
            if not v:
                continue
            clause = re.split(r"\(|;| - | depends | after | using | with | on job | on schedule ", rest[v.end():])[0]
            res[oid] = {"verb": v.group(1), "names": re.findall(r"`([^`]+)`", clause), "text": rest, "reimplemented": "reimplemented" in rest}
            break
    return res
