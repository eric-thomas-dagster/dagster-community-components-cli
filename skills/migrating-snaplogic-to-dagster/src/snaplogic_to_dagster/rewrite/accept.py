"""Acceptance gates for a REWRITTEN SnapLogic pipeline (the rewrite route), and the record of which route produced each pipeline in the converter's manifest.

Gates (all must pass; a gate that cannot run FAILS, except `dg_check_defs`, which says `not run` when `dg` is not installed and leaves loading to `project_loads`):

  dg_check_defs      `dg check defs` in the project (when `dg` is next to the interpreter or on PATH).
  project_loads      the project's definitions load with dagster (`load_from_defs_folder`) in the interpreter given, and are introspected.
  matches_spec       every asset or sensor the header names exists in the loaded definitions, and every link of the pipeline between two snaps mapped to different
                     assets is kept (the later asset is downstream of the earlier one). Goto links and dropped snaps are not compared, and the detail says how many.
  completeness       every snap of the spec (and its error pipeline, when it has one) is named in a header docstring with what happened to it.
  no_stub_left       no loud stub (`SNAPLOGIC-CAVEAT` outside a docstring, or a call to `caveat(...)`) in the unit's code or YAML: a stub means the pipeline is not ported.
  no_secret_values   no credential-looking literal or URL with credentials in the unit's code or YAML.
  no_invented_apis   every import resolves and every component `type:` is a real class, in the interpreter given.

With a manifest (the converter's `coverage.json`), the pipeline gets the gate result: all gates passed sets `route: rewrite` and `rewrite_gates`; any gate failed
keeps (or puts back) `route: converter` with a `rewrite_attempt` holding the failures, so the converter's output stays the fallback. Nothing else is changed.
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .introspect import dg_command, docstrings, env_for, introspect, package_of, parse_accounting, unit_files

CAVEAT = "SNAPLOGIC-CAVEAT"
SECRET_LITERAL = re.compile(r"""(?i)\b\w*(?:password|passwd|secret|token|api_?key|private_?key|credential)\w*['"]?\s*[:=]\s*(['"])(?!<)([^'"\n]{6,})\1""")
URL_CREDS = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@'\"]+:[^/\s@'\"]{3,}@")
ENV_OK = re.compile(r"(?i)env_var|EnvVar|environ|getenv|\{\{\s*env|<redacted>|\$\{?\w")


def gate(name: str, ok: bool, detail: str, ran: bool = True) -> dict[str, Any]:
    return {"gate": name, "passed": bool(ok), "ran": ran, "detail": detail if ran else "not run: " + detail}


def _tail(text: str, n: int = 600) -> str:
    """The error lines of a tool's output (dg prints warnings and a component tree first), else its last lines."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip() and "Warning" not in ln and "warnings.warn" not in ln and not ln.lstrip().startswith("class ")]
    errs = [ln for ln in lines if re.search(r"Error|ERROR|error:|failed|Traceback", ln) and "Stack Trace" not in ln]
    return ("\n".join(errs) if errs else "\n".join(lines))[-n:]


class Ctx:
    def __init__(self, spec: dict, project: Path, python: str, pkg: str | None, unit_dir: Path | None = None):
        self.spec, self.project, self.python = spec, Path(project).resolve(), str(Path(python).absolute())
        self.pkg = pkg or package_of(self.project)
        self.uid = spec["unit_id"]
        self.files = unit_files(self.project, self.pkg, self.uid)
        if unit_dir:
            self.files = [p for p in sorted(Path(unit_dir).rglob("*")) if p.is_file() and p.suffix in (".py", ".yaml", ".yml") and "__pycache__" not in p.parts]
        self.doc = docstrings(self.files)
        self.ids = [a["id"] for a in spec["accounting"]]
        self.acc = parse_accounting(self.doc, self.ids)
        self.snapshot: dict | None = None


def g_dg(ctx: Ctx) -> dict:
    dg = dg_command(ctx.python)
    if not dg:
        return gate("dg_check_defs", True, "`dg` is not installed next to the interpreter or on PATH; project_loads loads the definitions with dagster instead", ran=False)
    r = subprocess.run(dg + ["check", "defs"], cwd=ctx.project, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_for(ctx.project), timeout=600)
    return gate("dg_check_defs", r.returncode == 0, "dg check defs passed" if r.returncode == 0 else "dg check defs: " + _tail(r.stdout + r.stderr))


def g_load(ctx: Ctx) -> dict:
    snap, err = introspect(ctx.project, ctx.python, ctx.pkg)
    ctx.snapshot = snap
    if snap is None:
        return gate("project_loads", False, f"the definitions of src/{ctx.pkg} did not load with {ctx.python}: {err}")
    return gate("project_loads", True, f"{len(snap['assets'])} asset(s), {len(snap['checks'])} check(s), {len(snap['schedules'])} schedule(s), {len(snap['sensors'])} sensor(s) in the project")


def _closure(parents: dict[str, list[str]], key: str) -> set[str]:
    seen: set[str] = set()
    stack = list(parents.get(key, []))
    while stack:
        k = stack.pop()
        if k not in seen:
            seen.add(k)
            stack.extend(parents.get(k, []))
    return seen


def g_matches(ctx: Ctx) -> dict:
    if ctx.snapshot is None:
        return gate("matches_spec", False, "the definitions did not load, so nothing can be compared")
    assets = {a["key"]: a for a in ctx.snapshot["assets"]}
    parents = {k: a["parents"] for k, a in assets.items()}
    sensors = {s["name"] for s in ctx.snapshot["sensors"]}
    problems: list[str] = []
    mapped: dict[str, list[str]] = {}
    for sn in ctx.spec["snaps"]:
        e = ctx.acc.get(sn["id"])
        if not e or e["verb"] == "dropped":
            continue
        if not e["assets"]:
            problems.append(f"snap {sn['id']}: its header line names no asset or sensor in backticks right after the verb")
            continue
        missing = [k for k in e["assets"] if k not in assets and k not in sensors]
        if missing:
            problems.append(f"snap {sn['id']}: header names {missing}, which are neither assets nor sensors in the loaded definitions")
        mapped[sn["id"]] = [k for k in e["assets"] if k in assets]
    kept = skipped = 0
    for l in ctx.spec["links"]:
        ka, kb = mapped.get(l["src"], []), mapped.get(l["dst"], [])
        if l["goto"] or not ka or not kb:
            skipped += 1
            continue
        if set(ka) & set(kb) or any(x in _closure(parents, y) for x in ka for y in kb):
            kept += 1
            continue
        problems.append(f"order lost: link {l['src']}.{l['src_view']} -> {l['dst']}.{l['dst_view']}: asset(s) {kb} are not downstream of {ka}")
    return gate("matches_spec", not problems, "; ".join(problems[:8]) if problems else
                f"{len(mapped)} snap(s) mapped to {len({k for v in mapped.values() for k in v})} asset(s); {kept} link(s) kept" +
                (f", {skipped} not compared (goto, dropped, or mapped to a sensor only)" if skipped else ""))


def g_complete(ctx: Ctx) -> dict:
    if not ctx.doc.strip():
        return gate("completeness", False, f"no header docstring found in src/{ctx.pkg}/defs/{ctx.uid}/ (or {ctx.uid}.py): it must account for {len(ctx.ids)} object(s)")
    absent = [i for i in ctx.ids if i not in ctx.acc]
    return gate("completeness", not absent, f"every snap is accounted for in the header ({len(ctx.ids)} object(s))" if not absent else
                f"{len(absent)} of {len(ctx.ids)} object(s) are not accounted for (one `<id>: replaced by/folded into/merged into/dropped/reimplemented` line each): {absent[:8]}")


def g_stubs(ctx: Ctx) -> dict:
    hits = []
    for f in ctx.files:
        text = f.read_text(encoding="utf-8-sig")
        if f.suffix == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError as e:
                return gate("no_stub_left", False, f"{f.name} does not parse: {e.msg}")
            doc_nodes = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and n.body
                         and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and CAVEAT in node.value and id(node) not in doc_nodes:
                    hits.append(f"{f.name}:{node.lineno}")
                elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "caveat":
                    hits.append(f"{f.name}:{node.lineno}")
        elif CAVEAT in text:
            hits.append(f.name)
    return gate("no_stub_left", not hits, f"no loud stub ({CAVEAT}) in the unit's code" if not hits else
                f"a loud stub remains at {', '.join(sorted(set(hits))[:5])}: that snap is not ported, so the pipeline cannot be complete")


def g_secrets(ctx: Ctx) -> dict:
    hits = []
    for f in ctx.files:
        for n, ln in enumerate(f.read_text(encoding="utf-8-sig").splitlines(), 1):
            if (SECRET_LITERAL.search(ln) or URL_CREDS.search(ln)) and not ENV_OK.search(ln):
                hits.append(f"{f.name}:{n} a credential-looking literal")
    return gate("no_secret_values", not hits, f"none found in {len(ctx.files)} file(s)" if not hits else "; ".join(hits[:5]))


_API_SCRIPT = r'''
import ast, importlib, json, re, sys
from pathlib import Path
bad = []
for f in [Path(p) for p in sys.argv[1:]]:
    text = f.read_text(encoding="utf-8-sig")
    if f.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError as e:
            bad.append(f"{f.name}: syntax error {e.msg}"); continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                try:
                    mod = importlib.import_module(node.module)
                except Exception as e:
                    bad.append(f"import {node.module} ({type(e).__name__})"); continue
                for a in node.names:
                    if a.name != "*" and not hasattr(mod, a.name):
                        try:
                            importlib.import_module(f"{node.module}.{a.name}")
                        except Exception:
                            bad.append(f"{node.module}.{a.name} does not exist")
            elif isinstance(node, ast.Import):
                for a in node.names:
                    try:
                        importlib.import_module(a.name)
                    except Exception as e:
                        bad.append(f"import {a.name} ({type(e).__name__})")
    elif f.suffix in (".yaml", ".yml"):
        for m in re.finditer(r"^type:\s*([\w.]+)\s*$", text, re.M):
            mod_name, _, cls = m.group(1).rpartition(".")
            try:
                mod = importlib.import_module(mod_name)
                if not hasattr(mod, cls):
                    bad.append(f"component type {m.group(1)} does not exist")
                elif mod_name == "dagster_community_components" and hasattr(mod, "_load_real_class"):
                    mod._load_real_class(cls)
            except Exception as e:
                bad.append(f"component type {m.group(1)} ({type(e).__name__}: {str(e)[:80]})")
print("SL_APIS=" + json.dumps(bad))
'''


def g_apis(ctx: Ctx) -> dict:
    r = subprocess.run([ctx.python, "-c", _API_SCRIPT, *map(str, ctx.files)], cwd=ctx.project, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=env_for(ctx.project), timeout=600)
    line = next((ln for ln in (r.stdout or "").splitlines() if ln.startswith("SL_APIS=")), None)
    if line is None:
        return gate("no_invented_apis", False, "could not check: " + _tail(r.stderr, 300))
    bad = json.loads(line[len("SL_APIS="):])
    return gate("no_invented_apis", not bad, "every import resolves and every component type is a real class" if not bad else "; ".join(bad[:6]))


def run_gates(spec: dict, project: Path, python: str = sys.executable, pkg: str | None = None, unit_dir: Path | None = None) -> list[dict]:
    ctx = Ctx(spec, project, python, pkg, unit_dir)
    if not ctx.files:
        return [gate("project_loads", False, f"no source found for unit {ctx.uid}: expected src/{ctx.pkg}/defs/{ctx.uid}/ or src/{ctx.pkg}/defs/{ctx.uid}.py (or pass --unit-dir)")]
    return [g_dg(ctx), g_load(ctx), g_matches(ctx), g_complete(ctx), g_stubs(ctx), g_secrets(ctx), g_apis(ctx)]


def summary(results: list[dict]) -> dict:
    return {"passed": all(r["passed"] for r in results),
            "gates": {r["gate"]: ("pass" if r["passed"] and r["ran"] else "not run" if r["passed"] else "FAIL") for r in results}}


def record(manifest: dict, unit_id: str, results: list[dict]) -> str:
    """Write the gate result into the converter's manifest (`coverage.json`). Returns what happened: `rewrite`, `converter (rewrite failed)` or `added`."""
    s = summary(results)
    fails = [f"{r['gate']}: {r['detail']}" for r in results if not r["passed"]]
    pipes = manifest.setdefault("pipelines", {})
    added = unit_id not in pipes
    p = pipes.setdefault(unit_id, {"note": "not in the converter's manifest: recorded by `accept`"})
    passed = set(manifest.get("rewrite_passed", []))
    if s["passed"]:
        p["route"] = "rewrite"
        p["rewrite_gates"] = s
        p.pop("rewrite_attempt", None)
        passed.add(unit_id)
    else:
        p["route"] = "converter"
        p.pop("rewrite_gates", None)
        p["rewrite_attempt"] = {**s, "failures": fails}
        passed.discard(unit_id)
    manifest["rewrite_passed"] = sorted(passed)
    return ("added, " if added else "") + ("rewrite" if s["passed"] else "converter (rewrite failed its gates)")
