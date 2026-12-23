"""The acceptance gates for a REWRITTEN pipeline (the rewrite route), and the record of which route produced each manifest unit.

Gates (all must pass; a gate that cannot run FAILS, it is never skipped silently; a gate that does not apply says `not run: <why>` and is recorded that way):

  definitions_load    the project's definitions load (through `src/<pkg>/definitions.py` when it exists, as `dg` does; else `defs/`).
  matches_spec        the loaded definitions against the spec. The rewrite picks its own asset boundaries, so this is behavioral: the output asset key the converter used
                      exists (downstream pipelines and lineage depend on it); every stage the header maps to an asset or sensor names one that exists; every earlier-to-later
                      stage pair is kept (the later stage's asset is the earlier one's, or downstream of it); the output asset's ancestors include every declared input
                      (external lineage and upstream pipeline assets); the trigger is kept (an automation condition after upstream pipelines, a sensor on the origin, or a
                      schedule); retries match Retry Pipeline on Error.
  texts_preserved     each query and script in the spec appears in the unit's code, YAML or a .sql/.groovy/.js file next to it (whitespace and parameter references
                      normalised), or the stage's header line says `reimplemented`.
  completeness        every stage and every pipeline-level object in the spec's accounting list (error handling, trigger, retry, event stages) has a header line.
  behavior_test       `tests/test_<unit>_behavior.py`, written by the author of the rewrite, exists, names the output asset, and passes: it feeds sample records through the
                      pipeline with local stand-ins (SQLite, a fake S3, files) and asserts what each destination receives, including records sent to error. It is the
                      author's own test: it proves the rewrite does what the test says, not that the test is complete.
  no_stub_left        no loud stub (SDC-CAVEAT) left in the unit's code.
  no_secret_values    no credential-looking literal in the unit's code, YAML or tests.
  no_invented_apis    every import resolves and every component `type:` is a real class.

With a manifest, every unit of the pipeline gets `route: rewrite` and the gate result. All gates passed: pending or deferred units are advanced with the evidence. Any gate
failed: units not already complete become `deferred` with the failure, and the converter's output remains the fallback. A unit the converter already completed keeps
`route: converter` and gets a `rewrite_attempt` note. Nothing is marked complete without the gates.
"""

import ast
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .. import manifest as mf
from .introspect import corpus, default_python, docstrings, env_for, introspect, package_of, parse_accounting, unit_files
from .spec import norm_text

SECRET_LITERAL = re.compile(r"""(?i)\b\w*(?:password|passwd|secret|token|api_?key|private_?key|credential)\w*\s*[:=]\s*(['"])(?!<)([^'"\n]{6,})\1""")
URL_CREDS = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@'\"]+:([^/\s@'\"]{3,})@")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")                       # an environment variable NAME, e.g. "SDC_SECRET_JDBC_01_PASSWORD"
NOT_A_VALUE = re.compile(r"[{}$<>]|^\*+$")                         # an interpolation ({token}, ${X}), a placeholder (<redacted>) or a mask
TEST_SET = re.compile(r"setenv|environ\[|EnvVar|monkeypatch")       # a test setting a stand-in value for a local fake
MAPPED = ("replaced by", "folded into", "merged into")


def gate(name: str, ok: bool, detail: str, ran: bool = True) -> dict[str, Any]:
    return {"gate": name, "passed": bool(ok), "ran": ran, "detail": detail if ran else "not run: " + detail}


def _tail(text: str, n: int = 800) -> str:
    lines = [ln for ln in (text or "").splitlines() if ln.strip() and "Warning" not in ln and "warnings.warn" not in ln]
    return "\n".join(lines)[-n:]


class Ctx:
    def __init__(self, spec: dict, project: Path, python: str | None, pkg: str | None, unit_dir: Path | None = None):
        self.spec, self.project = spec, Path(project).resolve()
        self.python = python or default_python(self.project)
        self.pkg = pkg or package_of(self.project)
        self.uid = spec["unit_id"]
        self.files = sorted(p for p in Path(unit_dir).rglob("*") if p.is_file() and "__pycache__" not in p.parts) if unit_dir else unit_files(self.project, self.pkg, self.uid)
        self._snap: tuple | None = None
        self.doc = docstrings(self.files)
        self.accounting = parse_accounting(self.doc, spec["accounting"])

    def _load(self) -> tuple:
        if self._snap is None:                       # loading the definitions is the slow part: only the gates that read them pay for it
            self._snap = introspect(self.project, self.python, self.pkg)
        return self._snap

    @property
    def snapshot(self) -> dict | None:
        return self._load()[0]

    @property
    def load_error(self) -> str:
        return self._load()[1]

    def assets(self) -> dict[str, dict]:
        return {a["key"]: a for a in (self.snapshot or {}).get("assets", [])}

    def sensors(self) -> dict[str, dict]:
        return {s["name"]: s for s in (self.snapshot or {}).get("sensors", [])}

    def unit_assets(self) -> set[str]:
        """Asset keys the header maps a stage to, and the output asset."""
        out = {self.spec["expected"]["asset"]}
        for a in self.accounting.values():
            if a["verb"] in MAPPED:
                out |= {n for n in a["names"] if n in self.assets()}
        return out


def _descendants(assets: dict[str, dict], key: str) -> set[str]:
    kids: dict[str, set[str]] = {}
    for k, a in assets.items():
        for p in a["parents"]:
            kids.setdefault(p, set()).add(k)
    seen, todo = set(), [key]
    while todo:
        for c in kids.get(todo.pop(), ()):
            if c not in seen:
                seen.add(c)
                todo.append(c)
    return seen


def _ancestors(assets: dict[str, dict], key: str) -> set[str]:
    seen, todo = set(), [key]
    while todo:
        for p in assets.get(todo.pop(), {}).get("parents", []):
            if p not in seen:
                seen.add(p)
                todo.append(p)
    return seen


def g_load(ctx: Ctx) -> dict:
    if ctx.snapshot is None:
        return gate("definitions_load", False, "the definitions did not load: " + _tail(ctx.load_error, 1200))
    n = sum(a["executable"] for a in ctx.snapshot["assets"])
    return gate("definitions_load", True, f"loaded {n} materializable asset(s), {len(ctx.snapshot['schedules'])} schedule(s), {len(ctx.snapshot['sensors'])} sensor(s)")


def g_matches(ctx: Ctx) -> dict:
    if ctx.snapshot is None:
        return gate("matches_spec", False, "the definitions did not load")
    ex, assets, sensors = ctx.spec["expected"], ctx.assets(), ctx.sensors()
    problems, notes = [], []
    out = ex["asset"]
    if out not in assets or not assets[out]["executable"]:
        problems.append(f"the output asset `{out}` is missing (downstream pipelines and lineage depend on this key)")
    scheds = {s["name"]: s for s in ctx.snapshot["schedules"]}
    checks = {f"{c['asset']}:{c['name']}" for c in ctx.snapshot.get("checks", [])} | {c["name"] for c in ctx.snapshot.get("checks", [])}
    known = set(assets) | set(sensors) | set(scheds) | checks
    stage_assets: dict[str, list[str]] = {}
    stages = {st["instance"] for st in ctx.spec["stages"]}
    for oid in ctx.spec["accounting"]:
        a = ctx.accounting.get(oid)
        if not a or a["verb"] not in MAPPED:
            continue
        missing = [n for n in a["names"] if n not in known]
        if not a["names"]:
            problems.append(f"`{oid}` says `{a['verb']}` but names nothing in backticks")
        if missing:
            problems.append(f"`{oid}` maps to {', '.join(f'`{m}`' for m in missing)}, which is not an asset, sensor, schedule or asset check in the project")
        if oid in stages:
            stage_assets[oid] = [n for n in a["names"] if n in assets]
    kept = skipped = 0
    for a, b in ex["order_pairs"]:
        A, B = stage_assets.get(a), stage_assets.get(b)
        if not A or not B:
            skipped += 1
            continue
        reach = set(A).union(*(_descendants(assets, x) for x in A))
        if all(x in reach for x in B):
            kept += 1
        else:
            problems.append(f"order {a} -> {b} is lost: {', '.join(B)} is not downstream of {', '.join(A)}")
    notes.append(f"{kept} of {len(ex['order_pairs'])} stage pair(s) kept" + (f", {skipped} not compared (a stage dropped, or mapped only to a sensor)" if skipped else "")
                 + " (two stages in one asset are compared at asset level only: their order inside it is the behavior test's to show)")
    if out in assets:
        anc = _ancestors(assets, out)
        lost = [k for k in [*ex["lineage_sources"], *ex["upstream_assets"]] if k not in anc]
        if lost:
            problems.append(f"input(s) {', '.join(f'`{k}`' for k in lost)} are no longer upstream of `{out}`")
        unit = ctx.unit_assets()
        trig = ex["trigger"]
        if trig == "automation" and not assets[out]["automation"]:
            problems.append(f"`{out}` has no automation condition, so it no longer runs after its upstream pipeline(s)")
        elif trig == "sensor" and not any(set(s["assets"]) & unit for s in sensors.values()):
            problems.append("no sensor targets the pipeline's assets (the converter starts it when the origin has new input)")
        elif trig == "schedule":
            sch = [s for s in ctx.snapshot["schedules"] if set(s["assets"]) & unit]
            if not sch:
                problems.append("no schedule targets the pipeline's assets")
            else:
                notes.append("schedule(s): " + ", ".join(f"{s['name']} `{s['cron']}` ({s['status'].rsplit('.', 1)[-1].lower()})" for s in sch))
        if not trig:
            loud = [s["name"] for s in [*sensors.values(), *ctx.snapshot["schedules"]] if set(s["assets"]) & unit and "STOPPED" not in s["status"].upper()]
            if loud:
                problems.append(f"the source has no trigger, but {', '.join(f'`{x}`' for x in loud)} would start the pipeline by default: make it default to STOPPED")
        if ex.get("pool") and assets[out].get("pool", "") != ex["pool"]:
            problems.append(f"`{out}` runs in pool `{assets[out].get('pool') or 'none'}`, the converter's pool is `{ex['pool']}` (it keeps runs from overloading that connection)")
        want = ex["retries"]
        got = assets[out]["retries"]
        if want is None and got < 1:
            problems.append(f"Retry Pipeline on Error retries forever, but `{out}` has no retry policy")
        elif want and got != want:
            problems.append(f"Retry Pipeline on Error retries {want} time(s), `{out}` retries {got}")
    return gate("matches_spec", not problems, "; ".join(problems + notes) if problems else "; ".join(notes))


def g_texts(ctx: Ctx) -> dict:
    texts = ctx.spec["texts"]
    if not texts:
        return gate("texts_preserved", True, "the pipeline has no query or script", ran=False)
    corp = corpus(ctx.files)
    missing, re_impl = [], []
    for t in texts:
        if any(norm_text(t["text"]) in c for c in corp):
            continue
        acc = ctx.accounting.get(t["stage"])
        if acc and acc["reimplemented"]:
            re_impl.append(t["id"])
        else:
            missing.append(t["id"])
    detail = f"{len(texts) - len(missing) - len(re_impl)} of {len(texts)} kept verbatim" + (f"; reimplemented (per the header): {', '.join(re_impl)}" if re_impl else "")
    return gate("texts_preserved", not missing, detail + (f"; missing and not marked reimplemented: {', '.join(missing)}" if missing else ""))


def g_complete(ctx: Ctx) -> dict:
    missing = [a for a in ctx.spec["accounting"] if a not in ctx.accounting]
    dropped = [a for a, v in ctx.accounting.items() if v["verb"] == "dropped"]
    return gate("completeness", not missing, (f"all {len(ctx.spec['accounting'])} object(s) accounted for" if not missing else
                                             f"not accounted for in a header docstring: {', '.join(missing)}") + (f"; dropped: {', '.join(dropped)}" if dropped else ""))


def g_behavior(ctx: Ctx) -> dict:
    t = ctx.project / "tests" / f"test_{ctx.uid}_behavior.py"
    if not t.exists():
        return gate("behavior_test", False, f"{t.relative_to(ctx.project)} does not exist: write a test that feeds sample records through the pipeline with local stand-ins and asserts what each destination receives")
    src = t.read_text(encoding="utf-8-sig")
    if ctx.spec["expected"]["asset"] not in src:
        return gate("behavior_test", False, f"{t.name} does not name the output asset `{ctx.spec['expected']['asset']}`: it must materialize it")
    r = subprocess.run([ctx.python, "-m", "pytest", str(t), "-q", "-p", "no:cacheprovider"], cwd=ctx.project, capture_output=True, text=True, env=env_for(ctx.project), encoding="utf-8")
    last = (r.stdout.strip().splitlines() or [""])[-1]
    if r.returncode != 0:
        return gate("behavior_test", False, f"{t.name} failed: {_tail(r.stdout + r.stderr, 1200)}")
    return gate("behavior_test", True, f"{t.name}: {last} (the author's own test: it proves what it asserts, not that it asserts everything)")


def g_stubs(ctx: Ctx) -> dict:
    hits = []
    for f in ctx.files:
        if f.suffix == ".py":
            try:
                tree = ast.parse(f.read_text(encoding="utf-8-sig"))
            except SyntaxError as e:
                return gate("no_stub_left", False, f"{f.name} does not parse: {e.msg}")
            docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and n.body
                    and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
            hits += [f"{f.name}:{n.lineno}" for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and "SDC-CAVEAT" in n.value and id(n) not in docs]
        elif f.suffix in (".yaml", ".yml") and "SDC-CAVEAT" in f.read_text(encoding="utf-8-sig"):
            hits.append(f.name)
    return gate("no_stub_left", not hits, "no loud stub (SDC-CAVEAT) in the unit's code" if not hits else f"a loud stub remains at {', '.join(hits[:5])}: that stage is not ported")


def _secret_values(line: str) -> list[str]:
    """The literal values on a line that look like a credential: the value itself is judged, not the rest of the line."""
    vals = [m.group(2) for m in SECRET_LITERAL.finditer(line)] + [m.group(1) for m in URL_CREDS.finditer(line)]
    return [v for v in vals if not ENV_NAME.match(v) and not NOT_A_VALUE.search(v)]


def g_secrets(ctx: Ctx) -> dict:
    tests = sorted((ctx.project / "tests").glob(f"test_{ctx.uid}_*.py"))
    files = list(ctx.files) + tests
    hits = []
    for f in files:
        for n, ln in enumerate(f.read_text(encoding="utf-8-sig").splitlines(), 1):
            if _secret_values(ln) and not (f in tests and TEST_SET.search(ln)):
                hits.append(f"{f.name}:{n}")
    return gate("no_secret_values", not hits, f"none found in {len(files)} file(s)" if not hits else "credential-looking literal at " + ", ".join(hits[:5]))


_API_SCRIPT = r'''
import ast, importlib, json, re, sys
from pathlib import Path
bad = []
for f in map(Path, sys.argv[1:]):
    if f.suffix == ".py":
        try:
            tree = ast.parse(f.read_text(encoding="utf-8-sig"))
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
        for m in re.finditer(r"^type:\s*([\w.]+)\s*$", f.read_text(encoding="utf-8-sig"), re.M):
            mod_name, _, cls = m.group(1).rpartition(".")
            try:
                mod = importlib.import_module(mod_name)
                if not hasattr(mod, cls):
                    bad.append(f"component type {m.group(1)} does not exist")
                elif mod_name == "dagster_community_components" and hasattr(mod, "_load_real_class"):
                    mod._load_real_class(cls)
            except Exception as e:
                bad.append(f"component type {m.group(1)} ({type(e).__name__}: {str(e)[:80]})")
print("SS_APIS=" + json.dumps(bad))
'''


def g_apis(ctx: Ctx) -> dict:
    r = subprocess.run([ctx.python, "-c", _API_SCRIPT, *map(str, ctx.files)], cwd=ctx.project, capture_output=True, text=True, env=env_for(ctx.project), encoding="utf-8")
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("SS_APIS=")), None)
    if line is None:
        return gate("no_invented_apis", False, "could not check: " + _tail(r.stderr, 300))
    bad = json.loads(line[len("SS_APIS="):])
    return gate("no_invented_apis", not bad, "every import resolves and every component type is a real class" if not bad else "; ".join(bad[:6]))


def run_gates(spec: dict, project: Path, python: str | None = None, pkg: str | None = None, unit_dir: Path | None = None) -> list[dict]:
    ctx = Ctx(spec, project, python, pkg, unit_dir)
    if not ctx.files:
        return [gate("definitions_load", False, f"no source found for unit {ctx.uid}: expected src/{ctx.pkg}/defs/{ctx.uid}/ or src/{ctx.pkg}/defs/{ctx.uid}.py (or pass --unit-dir)")]
    return [g_load(ctx), g_matches(ctx), g_texts(ctx), g_complete(ctx), g_behavior(ctx), g_stubs(ctx), g_secrets(ctx), g_apis(ctx)]


# ---------------------------------------------------------------- manifest record


def record(manifest: dict, spec: dict, results: list[dict]) -> dict[str, int]:
    ok = all(r["passed"] for r in results)
    summary = {"passed": ok, "gates": {r["gate"]: ("pass" if r["passed"] and r["ran"] else "not run" if r["passed"] else "FAIL") for r in results}}
    fails = [f"{r['gate']}: {r['detail']}" for r in results if not r["passed"]]
    stats = {"advanced": 0, "deferred": 0, "kept_converter": 0}
    for u in manifest["units"]:
        if u["id"] not in spec["manifest_units"]:
            continue
        u.setdefault("route", "converter")
        if u["status"] == "complete" and u["route"] == "converter":
            u["rewrite_attempt"] = {**summary, "failures": fails}
            stats["kept_converter"] += 1
            continue
        u["route"], u["gates"] = "rewrite", summary
        if ok:
            mf.advance(manifest, u["id"], "rewrite route: all gates passed (" + ", ".join(r["gate"] for r in results) + ")")
            stats["advanced"] += 1
        else:
            mf.defer(manifest, u["id"], "rewrite failed its gates (the converter's output remains the fallback): " + "; ".join(fails)[:800])
            stats["deferred"] += 1
    return stats
