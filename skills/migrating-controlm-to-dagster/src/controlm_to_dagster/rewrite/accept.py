"""`accept`: the gates a rewritten folder must pass before its manifest units advance.

A gate that cannot run fails. Passing means the structure, schedules, pools, retries, texts and accounting match the source
model and the folder loads and (where safe) materializes. It does not mean run results match Control-M: run both in parallel
before cutover.
"""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from .spec import norm_command

SECRET_LITERAL = re.compile(r"(?i)(password|passwd|pwd|secret|token|api[_-]?key)\s*[:=]\s*['\"][^'\"\s{}$<]{4,}['\"]")
URL_CREDS = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@'\"]+:[^/\s@'\"]+@")
ENV_OK = re.compile(r"(?i)env_var|EnvVar|environ|getenv|\{\{\s*env|<redacted>|\$\{?\w")
SAFE_LINE = re.compile(r"^\s*(echo\b|printf\b|true\b|sleep\b|exit 0\b|set -e\b|#|:\s*$|$)", re.I)
VERBS = ("replaced by", "folded into", "merged into", "dropped")


def gate(name, ok, detail, ran=True):
    return {"gate": name, "passed": bool(ok), "ran": ran, "detail": detail if ran else "not run: " + detail}


def _tail(text, n=700):
    lines = [ln for ln in str(text).splitlines() if ln.strip() and "Warning" not in ln and "warnings.warn" not in ln]
    return "\n".join(lines)[-n:]


# ---------------------------------------------------------------- project reading

INTROSPECT = r'''
import json, sys, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
import dagster as dg
pkg = sys.argv[1]
import importlib, importlib.util
# the project's own definitions.py (defs_with_automation_rules) is what deploys; plain folder loading is the fallback
defs = (importlib.import_module(pkg + ".definitions").defs if importlib.util.find_spec(pkg + ".definitions")
        else dg.load_from_defs_folder(path_within_project=Path("src") / pkg))
g = defs.resolve_asset_graph()
pools, retries, parts = {}, {}, {}
for a in defs.assets or []:
    if not isinstance(a, dg.AssetsDefinition):
        continue
    ops = list(a.node_def.iterate_op_defs()) if hasattr(a.node_def, "iterate_op_defs") else [a.node_def]
    pool = sorted({o.pool for o in ops if getattr(o, "pool", None)})
    rp = [o.retry_policy for o in ops if getattr(o, "retry_policy", None)]
    for k in a.keys:
        s = k.to_user_string()
        pools[s] = pool
        retries[s] = max((r.max_retries for r in rp), default=0)
        parts[s] = bool(a.partitions_def)
assets = []
for k in sorted(g.get_all_asset_keys(), key=lambda x: x.to_user_string()):
    n = g.get(k)
    s = k.to_user_string()
    assets.append({"key": s, "parents": sorted(p.to_user_string() for p in n.parent_keys), "pool": pools.get(s, []),
                   "retries": retries.get(s, 0), "partitioned": parts.get(s, False), "executable": bool(n.is_executable)})
scheds = [{"name": s.name, "cron": getattr(s, "cron_schedule", None), "timezone": getattr(s, "execution_timezone", None)} for s in defs.schedules or []]
sens = [{"name": s.name} for s in defs.sensors or []]
print("CTM_INTROSPECT=" + json.dumps({"assets": assets, "schedules": scheds, "sensors": sens}, default=str))
'''

MATERIALIZE = r'''
import json, sys, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
import dagster as dg
pkg, keys = sys.argv[1], json.loads(sys.argv[2])
import importlib, importlib.util
# the project's own definitions.py (defs_with_automation_rules) is what deploys; plain folder loading is the fallback
defs = (importlib.import_module(pkg + ".definitions").defs if importlib.util.find_spec(pkg + ".definitions")
        else dg.load_from_defs_folder(path_within_project=Path("src") / pkg))
job = defs.resolve_implicit_global_asset_job_def()
out = {}
for k in keys:
    ak = dg.AssetKey.from_user_string(k)
    try:
        pk = None
        a = next((x for x in defs.assets or [] if isinstance(x, dg.AssetsDefinition) and ak in x.keys), None)
        if a is not None and a.partitions_def is not None:
            pk = a.partitions_def.get_last_partition_key()
        r = job.execute_in_process(asset_selection=[ak], partition_key=pk, instance=dg.DagsterInstance.ephemeral(), raise_on_error=False)
        out[k] = "ok" if r.success else "failed: " + "; ".join(str(e.message)[:200] for e in r.all_events if e.is_failure)[:400]
    except Exception as e:
        out[k] = f"error: {type(e).__name__}: {str(e)[:300]}"
print("CTM_MATERIALIZE=" + json.dumps(out))
'''

API_CHECK = r'''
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
    else:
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
print("CTM_APIS=" + json.dumps(bad))
'''


def env_for(project: Path, extra=None) -> dict:
    e = dict(os.environ)
    e["PYTHONPATH"] = os.pathsep.join([str(project / "src"), str(project), e.get("PYTHONPATH", "")]).strip(os.pathsep)
    e.update(extra or {})
    return e


def _run_py(python, script, args, project, extra_env=None, timeout=900):
    return subprocess.run([python, "-c", script, *args], cwd=project, capture_output=True, text=True, env=env_for(project, extra_env), timeout=timeout, encoding="utf-8")


def _marker(out: str, tag: str):
    line = next((ln for ln in out.splitlines() if ln.startswith(tag + "=")), None)
    return json.loads(line[len(tag) + 1:]) if line else None


def dg_command(python: str):
    exe = Path(python).parent
    for name in ("dg", "dg.exe"):
        if (exe / name).exists():
            return [str(exe / name), "check", "defs", "--use-active-venv"]
    w = shutil.which("dg")
    return [w, "check", "defs"] if w else None


def unit_files(project: Path, pkg: str, uid: str) -> list:
    d = project / "src" / pkg / "defs" / uid
    files = []
    if d.is_dir():
        files = [p for p in sorted(d.rglob("*")) if p.is_file() and p.suffix in (".py", ".yaml", ".yml") and "__pycache__" not in p.parts]
    single = project / "src" / pkg / "defs" / f"{uid}.py"
    if single.exists():
        files.append(single)
    return files


def docstrings(files) -> str:
    out = []
    for f in files:
        text = f.read_text(encoding="utf-8-sig")
        if f.suffix == ".py":
            try:
                d = ast.get_docstring(ast.parse(text))
            except SyntaxError:
                d = None
            if d:
                out.append(d)
        else:
            out.append("\n".join(ln.lstrip("# ").rstrip() for ln in text.splitlines() if ln.lstrip().startswith("#")))
    return "\n".join(out)


def parse_accounting(doc: str, ids) -> dict:
    """id -> {verb, assets, reimplemented, line} from header lines `<id>: <verb> `<asset>` ...`."""
    acc = {}
    for raw in doc.splitlines():
        ln = raw.strip().lstrip("-* ").strip()
        for i in sorted(ids, key=len, reverse=True):
            if ln.startswith(i + ":") or ln.startswith(f"`{i}`:"):
                rest = ln[len(i) + 1:] if ln.startswith(i + ":") else ln[len(i) + 3:]
                rest = rest.strip()
                verb = next((v for v in VERBS if rest.lower().startswith(v)), "")
                head = re.split(r"[(;]", rest[len(verb):], 1)[0] if verb else ""
                acc[i] = {"verb": verb, "assets": re.findall(r"`([^`]+)`", head), "reimplemented": "reimplemented" in rest.lower(), "line": ln}
                break
    return acc


def corpus(files) -> list:
    texts = []

    def walk(x):
        if isinstance(x, str):
            texts.append(x)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for f in files:
        text = f.read_text(encoding="utf-8-sig")
        if f.suffix == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    texts.append(node.value)
                elif isinstance(node, ast.JoinedStr):
                    texts.append("".join(v.value if isinstance(v, ast.Constant) else "{x}" for v in node.values))
        else:
            try:
                for d in yaml.safe_load_all(text):
                    walk(d)
            except yaml.YAMLError:
                texts.append(text)
    return [norm_command(t) for t in texts]


# ---------------------------------------------------------------- the gates


class Ctx:
    def __init__(self, spec, project: Path, python: str, pkg: str):
        self.spec, self.project, self.python, self.pkg = spec, project.resolve(), python, pkg
        self.uid = spec["unit_id"]
        self.files = unit_files(self.project, pkg, self.uid)
        self.ids = [a["id"] for a in spec["accounting"]]
        self.acc = parse_accounting(docstrings(self.files), self.ids)
        self.snap = None
        self.jobs = {j["id"]: j for j in spec["jobs"]}

    def names(self):
        s = self.snap or {}
        return {a["key"] for a in s.get("assets", [])}, {x["name"] for x in s.get("sensors", [])} | {x["name"] for x in s.get("schedules", [])}


def g_load(ctx):
    cmd = dg_command(ctx.python)
    how = "dg check defs"
    if cmd:
        r = subprocess.run(cmd, cwd=ctx.project, capture_output=True, text=True, env=env_for(ctx.project), timeout=900, encoding="utf-8")
        if r.returncode != 0:
            return gate("definitions_load", False, "dg check defs: " + _tail(r.stdout + r.stderr))
    else:
        how = "`dg` is not installed: loaded with dagster instead"
    r = _run_py(ctx.python, INTROSPECT, [ctx.pkg], ctx.project)
    ctx.snap = _marker(r.stdout, "CTM_INTROSPECT")
    if ctx.snap is None:
        return gate("definitions_load", False, f"{how}; the definitions could not be read: {_tail(r.stderr)}")
    return gate("definitions_load", True, f"{how}; {len(ctx.snap['assets'])} asset(s), {len(ctx.snap['schedules'])} schedule(s), {len(ctx.snap['sensors'])} sensor(s)")


def _closure(parents, key):
    seen, stack = set(), list(parents.get(key, []))
    while stack:
        k = stack.pop()
        if k not in seen:
            seen.add(k)
            stack.extend(parents.get(k, []))
    return seen


def g_matches(ctx):
    if ctx.snap is None:
        return gate("matches_spec", False, "the definitions did not load")
    ex = ctx.spec["expected"]
    assets = {a["key"]: a for a in ctx.snap["assets"]}
    parents = {k: a["parents"] for k, a in assets.items()}
    asset_names, other_names = ctx.names()
    problems, job_assets, sensor_jobs, dropped = [], {}, set(), set()
    for jid, j in ctx.jobs.items():
        e = ctx.acc.get(jid)
        if not e:
            problems.append(f"{jid} has no header line")
            continue
        if e["verb"] == "dropped":
            dropped.add(jid)
            if not j["dummy"]:
                problems.append(f"{jid} is dropped but it is not a Dummy job ({e['line'][:120]})")
            continue
        if not e["assets"]:
            problems.append(f"{jid}: the header names no asset after the verb ({e['line'][:120]})")
            continue
        missing = [k for k in e["assets"] if k not in asset_names and k not in other_names]
        if missing:
            problems.append(f"{jid} -> {missing} do not exist in the project")
        job_assets[jid] = [k for k in e["assets"] if k in asset_names]
        if not job_assets[jid] and any(k in other_names for k in e["assets"]):
            sensor_jobs.add(jid)
    kept = skipped = 0
    for a, b in ex["order_pairs"]:
        ja, jb = f"job:{a}", f"job:{b}"
        if ja in dropped or jb in dropped or ja in sensor_jobs or jb in sensor_jobs or ja not in job_assets or jb not in job_assets:
            skipped += 1
            continue
        ok = all(any(x == y or x in _closure(parents, y) for x in job_assets[ja]) for y in job_assets[jb])
        if ok:
            kept += 1
        else:
            problems.append(f"order {a} -> {b} is lost ({job_assets[jb]} is not downstream of {job_assets[ja]})")
    norm = lambda c: " ".join(str(c or "").split())
    have = {(norm(s["cron"]), s["timezone"] or "UTC") for s in ctx.snap["schedules"]}
    for s in ex["schedules"]:
        if (norm(s["cron"]), s["time_zone"]) not in have:
            problems.append(f"schedule `{s['cron']}` {s['time_zone']} is missing (have {sorted(have)})")
    pools = {p for a in assets.values() for p in a["pool"]}
    for p in ex["pools"]:
        if p not in pools:
            problems.append(f"pool `{p}` is not set on any asset")
    for job, n in ex["retries"].items():
        for k in job_assets.get(f"job:{job}", []):
            if assets[k]["retries"] != n:
                problems.append(f"{k} retries {assets[k]['retries']}, the job's rerun limit is {n}")
    detail = (f"{len(job_assets)} job(s) mapped, {len(dropped)} dropped, {len(sensor_jobs)} replaced by a sensor/schedule; order pairs kept {kept}, not compared {skipped}; "
              f"{len(ex['schedules'])} schedule(s), {len(ex['pools'])} pool(s), {len(ex['retries'])} retry setting(s) checked")
    return gate("matches_spec", not problems, detail if not problems else "; ".join(problems[:8]))


def g_commands(ctx):
    texts = corpus(ctx.files)
    missing = []
    for c in ctx.spec["expected"]["commands"]:
        e = ctx.acc.get(f"job:{c['job']}", {})
        if e.get("reimplemented") or e.get("verb") == "dropped":
            continue
        n = norm_command(c["text"])
        if not any(n in t for t in texts):
            missing.append(f"{c['job']} ({c['kind']}: {c['text'][:60]!r})")
    total = len(ctx.spec["expected"]["commands"])
    return gate("commands_preserved", not missing, f"{total - len(missing)} of {total} text(s) kept verbatim or marked reimplemented" if not missing else "not found and not marked reimplemented: " + "; ".join(missing[:6]))


def g_complete(ctx):
    missing = [i for i in ctx.ids if i not in ctx.acc]
    return gate("completeness", not missing, f"all {len(ctx.ids)} object(s) accounted for in a header" if not missing else f"{len(missing)} not accounted for: " + ", ".join(missing[:10]))


def _safe(job):
    if job["dummy"]:
        return True, ""
    if job["type"] in ("command", "embedded") and job["commands"]:
        lines = [ln for t in job["commands"] for ln in t.splitlines()]
        if all(SAFE_LINE.match(ln) for ln in lines):
            return True, ""
        return False, "its command does more than echo/sleep (it needs the real agent); materialized only with --run-commands"
    return False, f"{job['raw_type']} talks to an external system"


def g_materialize(ctx, run_commands=False):
    if ctx.snap is None:
        return gate("materialize", False, "the definitions did not load")
    keys, reasons = [], {}
    for jid, j in ctx.jobs.items():
        e = ctx.acc.get(jid)
        if not e or e["verb"] == "dropped":
            continue
        ok, why = _safe(j)
        for k in e["assets"]:
            if k not in {a["key"] for a in ctx.snap["assets"]}:
                continue
            if ok or run_commands:
                if k not in keys:
                    keys.append(k)
            else:
                reasons[k] = why
    if not keys:
        return gate("materialize", True, "no asset is safe to materialize without external systems: " + "; ".join(f"{k}: {w}" for k, w in list(reasons.items())[:5]), ran=False)
    with tempfile.TemporaryDirectory() as tmp:
        extra = {"DAGSTER_HOME": tmp, "CTM_DRY_RUN": os.environ.get("CTM_DRY_RUN", "")}
        Path(tmp, "dagster.yaml").write_text("", encoding="utf-8")
        r = _run_py(ctx.python, MATERIALIZE, [ctx.pkg, json.dumps(keys)], ctx.project, extra)
    res = _marker(r.stdout, "CTM_MATERIALIZE")
    if res is None:
        return gate("materialize", False, "could not run: " + _tail(r.stderr))
    bad = {k: v for k, v in res.items() if v != "ok"}
    detail = f"materialized {len(res) - len(bad)} of {len(res)} " + ("asset(s) (--run-commands: external commands ran, or their dry-run path if CTM_DRY_RUN=1)" if run_commands else "safe asset(s)") + (f"; not materialized: " + "; ".join(f"{k} ({w})" for k, w in list(reasons.items())[:6]) if reasons else "")
    if bad:
        detail += "; FAILED: " + "; ".join(f"{k}: {v}" for k, v in bad.items())
    return gate("materialize", not bad, detail)


def g_stubs(ctx):
    hits = []
    for f in ctx.files:
        text = f.read_text(encoding="utf-8-sig")
        if f.suffix == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError as e:
                return gate("no_stub_left", False, f"{f.name} does not parse: {e.msg}")
            docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                    and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
            hits += [f"{f.name}:{n.lineno}" for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and "CTM-CAVEAT" in n.value and id(n) not in docs]
        elif "CTM-CAVEAT" in "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#")):
            hits.append(f.name)
    return gate("no_stub_left", not hits, "no CTM-CAVEAT stub in the folder's code" if not hits else f"a loud stub remains at {', '.join(hits[:5])}: the job is not ported")


def g_secrets(ctx):
    hits = []
    for f in ctx.files:
        for n, ln in enumerate(f.read_text(encoding="utf-8-sig").splitlines(), 1):
            if (SECRET_LITERAL.search(ln) or URL_CREDS.search(ln)) and not ENV_OK.search(ln):
                hits.append(f"{f.name}:{n}")
    return gate("no_secret_values", not hits, f"none found in {len(ctx.files)} file(s) (pattern scan, not a proof)" if not hits else "credential-looking literal at " + ", ".join(hits[:5]))


def g_apis(ctx):
    r = _run_py(ctx.python, API_CHECK, [str(f) for f in ctx.files], ctx.project)
    bad = _marker(r.stdout, "CTM_APIS")
    if bad is None:
        return gate("no_invented_apis", False, "could not check: " + _tail(r.stderr, 300))
    return gate("no_invented_apis", not bad, "every import resolves and every component type is a real class" if not bad else "; ".join(bad[:6]))


def package_of(project: Path) -> str:
    for p in sorted((project / "src").iterdir()) if (project / "src").is_dir() else []:
        if (p / "defs").is_dir():
            return p.name
    raise FileNotFoundError(f"no src/<package>/defs in {project}")


def run_gates(spec, project, python=sys.executable, pkg=None, run_commands=False) -> list:
    project = Path(project).resolve()
    ctx = Ctx(spec, project, str(Path(python).absolute()), pkg or package_of(project))
    if not ctx.files:
        return [gate("definitions_load", False, f"no code for unit {ctx.uid}: expected src/{ctx.pkg}/defs/{ctx.uid}/")]
    return [g_load(ctx), g_matches(ctx), g_commands(ctx), g_complete(ctx), g_materialize(ctx, run_commands), g_stubs(ctx), g_secrets(ctx), g_apis(ctx)]


def record(manifest: dict, spec: dict, results: list) -> dict:
    """All gates passed: the folder's manifest units advance (route rewrite). Any failure: they are deferred, unless the converter
    already completed them, in which case they keep route converter and the attempt is recorded."""
    ok = all(r["passed"] for r in results)
    summary = {"passed": ok, "gates": {r["gate"]: ("pass" if r["passed"] and r["ran"] else "not run" if r["passed"] else "FAIL") for r in results}}
    fails = [f"{r['gate']}: {r['detail']}" for r in results if not r["passed"]]
    stats = {"advanced": 0, "deferred": 0, "kept_converter": 0}
    wanted = set(spec["manifest_units"])
    for u in manifest["units"]:
        if u["id"] not in wanted:
            continue
        if not ok and u.get("state") == "complete" and u.get("route", "converter") == "converter":
            u["rewrite_attempt"] = {**summary, "failures": fails}
            stats["kept_converter"] += 1
            continue
        u["route"] = "rewrite"
        u["gates"] = summary
        if ok:
            u["state"] = "complete"
            u.setdefault("review", []).append("rewrite route: all gates passed")
            stats["advanced"] += 1
        else:
            u["state"] = "deferred"
            u.setdefault("review", []).append("rewrite failed its gates (the converter output remains the fallback): " + "; ".join(fails)[:800])
            stats["deferred"] += 1
    return stats
