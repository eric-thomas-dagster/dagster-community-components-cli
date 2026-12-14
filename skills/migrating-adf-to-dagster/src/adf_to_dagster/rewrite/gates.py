"""The acceptance gates for a rewritten unit, shared by every platform (the spec says which: `spec["platform"]`).

All must pass; a gate that cannot run FAILS, it is never skipped silently.

  definitions_load    `dg check defs` in the project, then the definitions are loaded (where `dg` is missing they are loaded with dagster, and the gate says so).
  matches_spec        every step the header accounts for maps to an existing asset or sensor (a step may be dropped only when the source disabled it); every earlier-to-later pair of
                      the source's order is kept (downstream, or folded into one asset; a pair involving a sensor is counted, not compared); the unit's schedules equal the spec's (cron
                      and time zone, plus one schedule per element with no cron form); each event trigger became an existing sensor or asset; retries equal the source's; the header
                      says how it kept each behavior the spec lists under "must say how it kept".
  texts_preserved     each SQL batch, command, URL or path the spec lists is in the unit's code, YAML or SQL files (normalised: case, whitespace, quotes, parameter references), or the
                      header line of its step says `reimplemented`.
  completeness        every object in the spec's accounting list has a header line with what happened to it.
  generated_tests     writes and runs `tests/test_<unit>_rewrite.py`: keys, order, schedules and retries from the header, then the assets whose steps reach no external system are
                      materialized together, with every SQL connection pointed at one local SQLite or DuckDB database (`--sql-engine`, seeded with `--sql-seed`); the others are listed as not materialized.
  no_stub_left        no loud stub (`<PLATFORM>-CAVEAT`) in the unit's code: a stub means the step is not ported.
  no_secret_values    no credential-looking literal and no URL with credentials in the unit's files or its test (a pattern scan, not a proof).
  no_invented_apis    every import resolves and every component `type:` is a real class.

Passing means the structure, schedules, retries, texts and accounting match the source and the unit loads and (where safe) runs. It does not mean results match the source system's:
run both in parallel before cutover.
"""
from __future__ import annotations

import ast
import json
import pprint
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .introspect import corpus, dg_command, docstrings, env_for, introspect, package_of, parse_accounting, unit_files

SECRET_LITERAL = re.compile(r"""(?i)\b\w*(?:password|passwd|pwd|secret|token|api_?key|private_?key|credential|sas)\w*\s*[:=]\s*(['"])(?!<)([^'"\n]{6,})\1""")
URL_CREDS = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@'\"]+:[^/\s@'\"]{3,}@")
CONN_SECRET = re.compile(r"(?i)(?:password|pwd|accountkey|sharedaccesskey|sig)\s*=\s*[^;'\"\s{<$]{4,}")
ENV_OK = re.compile(r"(?i)env_var|EnvVar|environ|getenv|\{\{\s*env|<redacted>|\$\{?\w|not-a-real-secret")


def gate(name: str, ok: bool, detail: str, ran: bool = True) -> dict[str, Any]:
    return {"gate": name, "passed": bool(ok), "ran": ran, "detail": detail if ran else "not run: " + detail}


def _tail(text: str, n: int = 600) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip() and "Warning" not in ln and "warnings.warn" not in ln]
    return "\n".join(lines)[-n:]


class Ctx:
    def __init__(self, spec: dict, project: Path, python: str, pkg: str | None = None, unit_dir: Path | None = None, sql_seed: Path | None = None, sql_materialize: bool = True,
                 sql_engine: str = "sqlite"):
        self.spec, self.project, self.python = spec, Path(project).resolve(), str(Path(python).absolute())
        self.pkg = pkg or package_of(self.project)
        self.uid = spec["unit_id"]
        self.plat = spec["platform"]
        self.sql_seed, self.sql_materialize, self.sql_engine = sql_seed, sql_materialize, sql_engine
        self.files = unit_files(self.project, self.pkg, self.uid)
        if unit_dir:
            self.files = [p for p in sorted(Path(unit_dir).rglob("*")) if p.is_file() and p.suffix in (".py", ".yaml", ".yml", ".sql") and "__pycache__" not in p.parts]
        self.doc = docstrings(self.files)
        self.ids = [a["id"] for a in spec["accounting"]]
        self.acc = parse_accounting(self.doc, self.ids)
        self.snapshot: dict | None = None
        self.steps = {s["id"]: s for s in spec["steps"]}

    def sensors(self) -> set[str]:
        return {x["name"] for x in (self.snapshot or {}).get("sensors", [])}

    def assets(self) -> set[str]:
        return {x["key"] for x in (self.snapshot or {}).get("assets", [])}

    def step_assets(self) -> dict[str, list[str]]:
        s = self.sensors()
        return {sid: [k for k in self.acc[sid]["names"] if k not in s] for sid in self.steps if sid in self.acc and self.acc[sid]["verb"] != "dropped"}

    def step_sensors(self) -> dict[str, list[str]]:
        s = self.sensors()
        return {sid: [k for k in self.acc[sid]["names"] if k in s] for sid in self.steps if sid in self.acc and self.acc[sid]["verb"] != "dropped"}


def _closure(parents: dict[str, list[str]], key: str) -> set[str]:
    seen: set[str] = set()
    stack = list(parents.get(key, []))
    while stack:
        k = stack.pop()
        if k not in seen:
            seen.add(k)
            stack.extend(parents.get(k, []))
    return seen


def order_report(pairs: list, step_assets: dict[str, list[str]], step_sensors: dict[str, list[str]], parents: dict[str, list[str]]) -> dict:
    """How a project keeps the source's order: pairs kept by a dependency, folded into one asset, not compared (a sensor or a step with no asset), or lost."""
    out = {"kept": 0, "folded": 0, "not_compared": 0, "lost": []}
    for a, b, _c in pairs:
        ka, kb = step_assets.get(a, []), step_assets.get(b, [])
        if step_sensors.get(a) or step_sensors.get(b) or not ka or not kb:
            out["not_compared"] += 1
        elif set(ka) & set(kb):
            out["folded"] += 1
        elif any(x in _closure(parents, y) for x in ka for y in kb):
            out["kept"] += 1
        else:
            out["lost"].append(f"{b} (asset {kb}) is not downstream of {a} (asset {ka})")
    return out


def schedules_report(spec: dict, snapshot: dict, unit_assets: set[str]) -> tuple[list, list, list[str]]:
    want = sorted((s["cron"], s["time_zone"]) for s in spec["schedules"] if s.get("cron"))
    job_assets = {j["name"]: set(j["assets"]) for j in snapshot["jobs"]}
    mine = [s for s in snapshot["schedules"] if (set(s.get("assets") or []) | job_assets.get(s["job"], set())) & unit_assets] if unit_assets else []
    got = sorted((s["cron"], s["timezone"] or "UTC") for s in mine)
    problems = []
    extra = sum(len(s.get("untranslatable") or []) for s in spec["schedules"]) + sum(1 for s in spec["schedules"] if not s.get("cron"))
    rest = list(got)
    for w in want:
        if w in rest:
            rest.remove(w)
        else:
            problems.append(f"schedule {w} of the source is missing" + (" (a schedule must target a job that selects this unit's assets)" if not got else ""))
    if len(rest) > extra:
        problems.append(f"schedules {rest} have no counterpart in the source")
    problems += [f"schedule {s['name']} has no explicit execution_timezone" for s in mine if not s["timezone"]]
    return got, want, problems


# ---------------------------------------------------------------- gates


def g_load(ctx: Ctx) -> dict:
    dg = dg_command(ctx.python)
    if dg:
        r = subprocess.run(dg + ["check", "defs"], cwd=ctx.project, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_for(ctx.project), timeout=900)
        if r.returncode != 0:
            return gate("definitions_load", False, "dg check defs: " + _tail(r.stdout + r.stderr))
        how = "dg check defs"
    else:
        how = "`dg` is not installed: the definitions were loaded with dagster instead"
    snap, err = introspect(ctx.project, ctx.python, ctx.pkg)
    ctx.snapshot = snap
    if snap is None:
        return gate("definitions_load", False, f"{how}; the definitions could not be loaded: {err}")
    return gate("definitions_load", True, f"{how}; {len(snap['assets'])} asset(s), {len(snap['schedules'])} schedule(s), {len(snap['sensors'])} sensor(s), {len(snap['jobs'])} job(s)")


def g_matches(ctx: Ctx) -> dict:
    if ctx.snapshot is None:
        return gate("matches_spec", False, "the definitions did not load, so nothing can be compared")
    spec, snap = ctx.spec, ctx.snapshot
    assets = {a["key"]: a for a in snap["assets"]}
    sensors = ctx.sensors()
    problems: list[str] = []
    for sid, s in ctx.steps.items():
        e = ctx.acc.get(sid)
        if not e:
            problems.append(f"{sid} has no header line (see completeness)")
        elif e["verb"] == "dropped":
            if not s.get("inactive"):
                problems.append(f"{sid} is dropped in the header, but the source runs it: a step can be replaced, folded or merged, and dropped only when the source disabled it")
        elif not e["names"]:
            problems.append(f"{sid}: the header line names no asset or sensor in backticks right after the verb")
        elif missing := [k for k in e["names"] if k not in assets and k not in sensors]:
            problems.append(f"{sid}: header names {missing}, which are neither assets nor sensors in the loaded definitions")
    sa, ss = ctx.step_assets(), ctx.step_sensors()
    unit_assets = {k for ks in sa.values() for k in ks if k in assets}
    order = order_report(spec["order_pairs"], sa, ss, {k: a["parents"] for k, a in assets.items()})
    problems += ["order lost: " + x for x in order["lost"]]
    got, want, sp = schedules_report(spec, snap, unit_assets)
    problems += sp
    for ev in spec["events"]:
        e = ctx.acc.get(ev["id"])
        if e and e["verb"] != "dropped" and not any(n in sensors or n in assets for n in e["names"]):
            problems.append(f"event trigger {ev['id']}: the header must name the sensor (or asset) that replaced it, and it must exist")
    for sid, keys in sa.items():
        want_r = ctx.steps[sid].get("retries") or 0
        for k in keys:
            if want_r and k in assets and assets[k]["retries"] < want_r:
                problems.append(f"asset {k} retries {assets[k]['retries']} < {want_r} (the retry count of {sid} in the source)")
    for m in spec["must_mention"]:
        if not re.search(m["pattern"], ctx.doc, re.I):
            problems.append(f"the header does not say how it kept: {m['what']}")
    return gate("matches_spec", not problems, "; ".join(problems[:8]) if problems else
                f"{len(sa)} step(s) mapped to {len(unit_assets)} asset(s)" + (f" and {sum(1 for v in ss.values() if v)} to a sensor" if any(ss.values()) else "") +
                f"; order: {order['kept']} pair(s) kept, {order['folded']} folded into one asset" + (f", {order['not_compared']} not compared" if order["not_compared"] else "") +
                f"; schedules {got or 'none'} equal the source's")


def g_texts(ctx: Ctx) -> dict:
    texts = corpus(ctx.files)
    missing = [t["id"] for t in ctx.spec["texts"] if not (t["normalized"] and any(t["normalized"] in c for c in texts)) and not ctx.acc.get(t["step"], {}).get("reimplemented")]
    n = len(ctx.spec["texts"])
    return gate("texts_preserved", not missing, f"{n} text(s) present or marked reimplemented" if not missing else
                f"{len(missing)} of {n} text(s) are neither in the code, YAML or SQL files nor marked `reimplemented` on their step's header line: {missing[:6]}")


def g_complete(ctx: Ctx) -> dict:
    if not ctx.doc.strip():
        return gate("completeness", False, f"no header docstring in src/{ctx.pkg}/defs/{ctx.uid}: it must account for {len(ctx.ids)} object(s)")
    absent = [i for i in ctx.ids if i not in ctx.acc]
    return gate("completeness", not absent, f"every {ctx.plat['name']} object is accounted for in the header ({len(ctx.ids)})" if not absent else
                f"{len(absent)} of {len(ctx.ids)} object(s) have no `<id>: replaced by / folded into / merged into / dropped / reimplemented` line: {absent[:8]}")


def contract(ctx: Ctx) -> dict:
    sa, ss = ctx.step_assets(), ctx.step_sensors()
    by_asset: dict[str, list[str]] = {}
    for sid, keys in sa.items():
        for k in keys:
            by_asset.setdefault(k, []).append(sid)
    mat = {}
    for k, sids in sorted(by_asset.items()):
        why = sorted({ctx.steps[s]["why_external"] for s in sids if ctx.steps[s].get("external")})
        if not ctx.sql_materialize and any(ctx.steps[s].get("connection") for s in sids):
            why.append("SQL materialization switched off (--no-sql)")
        mat[k] = {"steps": sids, "run": not why, "why_not": "; ".join(why)}
    dropped = {sid for sid in ctx.steps if ctx.acc.get(sid, {}).get("verb") == "dropped"}
    return {"unit": ctx.spec["unit"], "unit_id": ctx.uid, "pkg": ctx.pkg, "step_assets": sa, "step_sensors": ss,
            "order_pairs": [p[:2] for p in ctx.spec["order_pairs"] if p[0] not in dropped and p[1] not in dropped],
            "schedules": [{"cron": s["cron"], "time_zone": s["time_zone"]} for s in ctx.spec["schedules"] if s.get("cron")],
            "extra_schedules": sum(len(s.get("untranslatable") or []) for s in ctx.spec["schedules"]) + sum(1 for s in ctx.spec["schedules"] if not s.get("cron")),
            "retries": {sid: ctx.steps[sid].get("retries") or 0 for sid in sa}, "materialize": mat,
            "sql_env": sorted({c["env"] for c in ctx.spec["connections"] if c.get("sql")}), "test_env": ctx.spec.get("test_env", {}),
            "seed": f"{ctx.uid}_seed.sql" if ctx.sql_seed else "", "sql_engine": ctx.sql_engine}


TEST_TEMPLATE = '''"""Generated by `{cli} accept` for the rewrite of {platform} {kind} `{unit}`. A behavioral contract, not a key-for-key one: the rewrite chose its own asset keys and its header
docstring says which asset replaced which step. Nothing here is a fake pass: an asset whose steps reach an external system is reported as not materialized, with the reason."""
import sqlite3
import sys
from pathlib import Path

import dagster as dg
import pytest

CONTRACT = {contract}
HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"
sys.path.insert(0, str(SRC))


@pytest.fixture(scope="module")
def defs():
    return dg.load_from_defs_folder(path_within_project=SRC / CONTRACT["pkg"])


@pytest.fixture(scope="module")
def graph(defs):
    return defs.resolve_asset_graph()


def _key(s):
    return dg.AssetKey.from_user_string(s)


def _unit_keys():
    return sorted({{k for ks in CONTRACT["step_assets"].values() for k in ks}})


def _up(graph, key):
    seen, stack = set(), list(graph.get(_key(key)).parent_keys)
    while stack:
        k = stack.pop()
        if k not in seen:
            seen.add(k)
            stack.extend(graph.get(k).parent_keys)
    return {{k.to_user_string() for k in seen}}


def test_every_step_maps_to_an_existing_asset_or_sensor(graph, defs):
    have = {{k.to_user_string() for k in graph.get_all_asset_keys()}}
    sensors = {{s.name for s in defs.sensors or []}}
    for sid, keys in CONTRACT["step_assets"].items():
        assert keys or CONTRACT["step_sensors"].get(sid), sid
        assert set(keys) <= have, (sid, sorted(set(keys) - have))
        assert set(CONTRACT["step_sensors"].get(sid, [])) <= sensors, sid


def test_the_source_order_is_kept(graph):
    for a, b in CONTRACT["order_pairs"]:
        ka, kb = CONTRACT["step_assets"].get(a, []), CONTRACT["step_assets"].get(b, [])
        if CONTRACT["step_sensors"].get(a) or CONTRACT["step_sensors"].get(b) or not ka or not kb or set(ka) & set(kb):
            continue
        assert any(x in _up(graph, y) for x in ka for y in kb), f"{{b}} must run after {{a}}"


def test_schedules_match_the_source(defs):
    unit = set(_unit_keys())
    covered = {{j.name: {{k.to_user_string() for k in defs.resolve_job_def(j.name).asset_layer.selected_asset_keys}} for j in defs.jobs or []}}
    got = sorted((s.cron_schedule, s.execution_timezone or "UTC") for s in defs.schedules or [] if covered.get(s.job_name, set()) & unit)
    rest = list(got)
    for w in sorted((s["cron"], s["time_zone"]) for s in CONTRACT["schedules"]):
        assert w in rest, (w, got)
        rest.remove(w)
    assert len(rest) <= CONTRACT["extra_schedules"], rest


def test_retries_match_the_source(defs):
    held = {{}}
    for sid, keys in CONTRACT["step_assets"].items():
        for k in keys:
            held[k] = max(held.get(k, 0), CONTRACT["retries"].get(sid, 0))
    for a in defs.assets or []:
        if isinstance(a, dg.AssetsDefinition):
            for k in a.keys:
                want = held.get(k.to_user_string())
                if want:
                    got = max((o.retry_policy.max_retries for o in a.node_def.iterate_op_defs() if o.retry_policy), default=0)
                    assert got >= want, (k.to_user_string(), got, want)


def test_materialize_the_assets_without_external_systems(defs, tmp_path, monkeypatch):
    run = sorted(k for k, m in CONTRACT["materialize"].items() if m["run"])
    if not run:
        pytest.skip("not materialized: " + "; ".join(sorted({{m["why_not"] for m in CONTRACT["materialize"].values()}})))
    db = tmp_path / "gate.db"
    seed = (HERE / CONTRACT["seed"]).read_text(encoding="utf-8") if CONTRACT["seed"] else ""
    if CONTRACT["sql_engine"] == "duckdb":
        import duckdb
        con = duckdb.connect(str(db))
        if seed:
            con.execute(seed)
        con.close()
    else:
        con = sqlite3.connect(db)
        con.executescript(seed)
        con.commit()
        con.close()
    for env in CONTRACT["sql_env"]:
        monkeypatch.setenv(env, CONTRACT["sql_engine"] + ":///" + db.as_posix())
    for env, value in CONTRACT["test_env"].items():
        monkeypatch.setenv(env, value.replace("{{tmp}}", tmp_path.as_posix()))
    assets = [a for a in defs.assets or [] if isinstance(a, dg.AssetsDefinition)]
    keys = [_key(k) for k in run]
    sel = dg.AssetSelection.assets(*keys) | dg.AssetSelection.checks_for_assets(*keys)
    res = dg.materialize(assets + list(defs.asset_checks or []), selection=sel, resources=defs.resources or {{}}, raise_on_error=False)
    errs = [str(e.event_specific_data.error)[-400:] for e in res.get_step_failure_events()]
    assert res.success, errs
    evals = [e.event_specific_data for e in res.all_events if e.event_type_value == "ASSET_CHECK_EVALUATION"]
    assert all(ev.passed for ev in evals), [(ev.check_name, ev.metadata) for ev in evals if not ev.passed]
'''


def g_tests(ctx: Ctx) -> dict:
    if ctx.snapshot is None:
        return gate("generated_tests", False, "the definitions did not load")
    con = contract(ctx)
    tdir = ctx.project / "tests"
    tdir.mkdir(exist_ok=True)
    if ctx.sql_seed:
        shutil.copyfile(ctx.sql_seed, tdir / con["seed"])
    f = tdir / f"test_{ctx.uid}_rewrite.py"
    f.write_text(TEST_TEMPLATE.format(cli=ctx.plat["cli"], platform=ctx.plat["name"], kind=ctx.spec["kind"], unit=ctx.spec["unit"],
                                      contract=pprint.pformat(con, width=150, sort_dicts=True)), encoding="utf-8")
    r = subprocess.run([ctx.python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-W", "ignore", "-rs", str(f)], cwd=ctx.project, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env_for(ctx.project), timeout=900)
    out = r.stdout
    summ = [ln for ln in out.strip().splitlines() if re.search(r"\d+ (passed|failed|skipped|error)", ln)][-1:] or [_tail(r.stderr, 300)]
    ran = [k for k, m in con["materialize"].items() if m["run"]]
    detail = f"{f.name}: {summ[0].strip('= ')}; materialized {len(ran)} of {len(con['materialize'])} asset(s)"
    nots = sorted({f"{k} ({m['why_not']})" for k, m in con["materialize"].items() if not m["run"]})
    if nots:
        detail += "; not materialized: " + "; ".join(nots)
    if r.returncode != 0:
        fails = re.findall(r"^FAILED (\S+)(?: - (.*))?$", out, re.M)
        detail += "; " + "; ".join(f"{n.split('::')[-1]}{(': ' + m[:300]) if m else ''}" for n, m in fails[:4])
    return gate("generated_tests", r.returncode == 0, detail)


def g_stubs(ctx: Ctx) -> dict:
    mark, fn = ctx.plat["caveat"], ctx.plat["caveat_fn"]
    hits = []
    for f in ctx.files:
        if f.suffix == ".py":
            try:
                tree = ast.parse(f.read_text(encoding="utf-8-sig"))
            except SyntaxError as e:
                return gate("no_stub_left", False, f"{f.name} does not parse: {e.msg}")
            docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and n.body
                    and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and mark in node.value and id(node) not in docs:
                    hits.append(f"{f.name}:{node.lineno}")
                elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == fn:
                    hits.append(f"{f.name}:{node.lineno}")
        elif f.suffix in (".yaml", ".yml") and mark in f.read_text(encoding="utf-8-sig"):
            hits.append(f.name)
    return gate("no_stub_left", not hits, f"no loud stub ({mark}) in the unit's code" if not hits else f"a loud stub remains at {', '.join(hits[:5])}: the step is not ported")


def g_secrets(ctx: Ctx) -> dict:
    files = list(ctx.files)
    t = ctx.project / "tests" / f"test_{ctx.uid}_rewrite.py"
    if t.exists():
        files.append(t)
    hits = []
    for f in files:
        for n, ln in enumerate(f.read_text(encoding="utf-8-sig").splitlines(), 1):
            if (SECRET_LITERAL.search(ln) or URL_CREDS.search(ln) or CONN_SECRET.search(ln)) and not ENV_OK.search(ln):
                hits.append(f"{f.name}:{n}")
    return gate("no_secret_values", not hits, f"none found in {len(files)} file(s)" if not hits else "a credential-looking literal at " + ", ".join(hits[:5]))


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
                obj = getattr(mod, cls, None)
                if obj is None and hasattr(mod, "_load_real_class"):
                    obj = mod._load_real_class(cls)
                if obj is None:
                    bad.append(f"component type {m.group(1)} does not exist")
                elif hasattr(mod, "_load_real_class") and mod_name == "dagster_community_components":
                    mod._load_real_class(cls)
            except Exception as e:
                bad.append(f"component type {m.group(1)} ({type(e).__name__}: {str(e)[:80]})")
print("REWRITE_APIS=" + json.dumps(bad))
'''


def g_apis(ctx: Ctx) -> dict:
    r = subprocess.run([ctx.python, "-c", _API_SCRIPT, *map(str, ctx.files)], cwd=ctx.project, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_for(ctx.project))
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("REWRITE_APIS=")), None)
    if line is None:
        return gate("no_invented_apis", False, "could not check: " + _tail(r.stderr, 300))
    bad = json.loads(line[len("REWRITE_APIS="):])
    return gate("no_invented_apis", not bad, "every import resolves and every component type is a real class" if not bad else "; ".join(bad[:6]))


def run_gates(spec: dict, project: Path, python: str = sys.executable, pkg: str | None = None, unit_dir: Path | None = None,
              sql_seed: Path | None = None, sql_materialize: bool = True, sql_engine: str = "sqlite") -> list[dict]:
    ctx = Ctx(spec, project, python, pkg, unit_dir, sql_seed, sql_materialize, sql_engine)
    if not ctx.files:
        return [gate("definitions_load", False, f"no source found for unit {ctx.uid}: expected src/{ctx.pkg}/defs/{ctx.uid}/ or src/{ctx.pkg}/defs/{ctx.uid}.py (or pass --unit-dir)")]
    return [g_load(ctx), g_matches(ctx), g_texts(ctx), g_complete(ctx), g_tests(ctx), g_stubs(ctx), g_secrets(ctx), g_apis(ctx)]


# ---------------------------------------------------------------- the manifest record


def record(manifest: dict, spec: dict, results: list[dict]) -> dict[str, int]:
    """Stamp the manifest units this spec covers. All gates passed: `route: rewrite`, complete with the evidence. A gate failed: deferred with the failures (the converter's
    output remains the fallback). A unit the converter already completed keeps `route: converter` and gets a `rewrite_attempt` note either way."""
    ok = all(r["passed"] for r in results)
    summary = {"passed": ok, "gates": {r["gate"]: ("pass" if r["passed"] and r["ran"] else "not run" if r["passed"] else "FAIL") for r in results}}
    fails = "; ".join(f"{r['gate']}: {r['detail']}" for r in results if not r["passed"])
    stats = {"advanced": 0, "deferred": 0, "kept_converter": 0}
    for u in manifest["units"]:
        if u["id"] not in spec["manifest_units"]:
            continue
        if u["status"] == "complete" and u.get("route", "converter") == "converter":
            u["rewrite_attempt"] = {**summary, "failures": fails[:800]}
            stats["kept_converter"] += 1
            continue
        u["route"], u["gates"] = "rewrite", summary
        if ok:
            u.update(status="complete", evidence="rewrite route: all gates passed (" + ", ".join(r["gate"] for r in results) + ")", reason="")
            stats["advanced"] += 1
        else:
            u.update(status="deferred", reason="rewrite failed its gates (the converter output remains the fallback): " + fails[:800])
            stats["deferred"] += 1
    return stats


def annotate_manifest(manifest: dict, specs: list[dict]) -> None:
    for u in manifest["units"]:
        u.setdefault("route", "converter")
        owner = next((s["unit"] for s in specs if u["id"] in s["manifest_units"]), None)
        if owner:
            u["rewrite_unit"] = owner


def format_results(spec: dict, results: list[dict]) -> str:
    ok = all(r["passed"] for r in results)
    lines = [f"{'PASS' if r['passed'] and r['ran'] else 'n/a ' if r['passed'] else 'FAIL'}  {r['gate']}: {r['detail']}" for r in results]
    lines.append(f"unit {spec['unit']}: " + ("ACCEPTED (route: rewrite)" if ok else "NOT accepted: the converter's output remains the fallback"))
    return "\n".join(lines)
