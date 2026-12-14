"""Compare the two routes' BEHAVIOR for one pipeline: materialize the converter's assets and the rewrite's assets on the same input documents and compare what each wrote.

Each side runs in its own subprocess (the interpreter given, which needs dagster and the registry) with its own copy of the input folder as SNAPLOGIC_FILE_ROOT (the converter's
stand-in for SnapLogic's file store: paths without a scheme, sldb:/// and plexfs:/ resolve under it) and its own DAGSTER_HOME. The observable result is the set of files each side
creates or changes under its file root: JSON files are compared parsed, CSV and other text with line endings normalised, anything else byte for byte.

Verdicts (SKILL.md hard rule 6):
  equivalent             both runs succeeded and wrote the same files with the same content
  differs                both runs succeeded and the files differ (the report names each file and how)
  fails the same way     both runs failed
  one side failed        only one run succeeded (the report says which, with its error)
  not comparable         the pipeline calls an external system (an account, a child pipeline not in the export) or writes no file: nothing is run, and the report says why
Nothing here ran SnapLogic: "equivalent" means the two Dagster routes agree with each other on these inputs, not that either matches SnapLogic.
"""
from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .introspect import docstrings, env_for, package_of, parse_accounting, unit_files

MARK = "SL_EQUIV="
FILE_WRITERS = {"binary-write"}      # File Writer: the snap whose effect lands under SNAPLOGIC_FILE_ROOT (an S3 or SFTP writer needs its account, so it is external)
RUN = r'''
import importlib, json, sys, traceback, warnings
warnings.filterwarnings("ignore")
import dagster as dg
pkg, keys = sys.argv[1], json.loads(sys.argv[2])
try:
    mod = importlib.import_module(pkg + ".definitions")
    d = getattr(mod, "defs")
    d = d() if callable(d) and not isinstance(d, dg.Definitions) else d
    if not isinstance(d, dg.Definitions):
        d = dg.Definitions.merge(*[v for v in vars(mod).values() if isinstance(v, dg.Definitions)])
    assets = [a for a in d.assets or [] if isinstance(a, dg.AssetsDefinition)]
    have = {k.to_user_string() for a in assets for k in a.keys}
    missing = [k for k in keys if k not in have]
    if missing:
        raise KeyError("assets not in the project: %s" % missing)
    want = set(keys)
    full = {dg.AssetKey.from_user_string(k) for k in keys}
    for a in assets:
        if not a.can_subset and {x.to_user_string() for x in a.keys} & want:
            full |= set(a.keys)                                   # a multi-asset that cannot subset runs whole
    sel = dg.AssetSelection.assets(*full)
    res = dg.materialize(assets + list(d.asset_checks or []), selection=sel, resources=d.resources or {}, raise_on_error=False)
    def root(err):
        while getattr(err, "cause", None) is not None:
            err = err.cause                                   # the user code's own exception, not dagster's step wrapper
        return str(err.message).strip()[-400:]
    errs = [root(e.event_specific_data.error) for e in res.get_step_failure_events()]
    print("SL_EQUIV=" + json.dumps({"success": bool(res.success), "errors": errs}))
except Exception as e:
    print("SL_EQUIV=" + json.dumps({"success": False, "errors": ["%s: %s" % (type(e).__name__, str(e)[-800:])]}))
'''


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _norm(name: str, data: bytes) -> Any:
    text = data.decode("utf-8-sig", errors="replace")
    low = name.lower()
    if low.endswith((".json", ".jsonl")):
        try:
            return ("json", json.loads(text))
        except ValueError:
            try:
                return ("jsonl", [json.loads(ln) for ln in text.splitlines() if ln.strip()])
            except ValueError:
                pass
    if low.endswith((".csv", ".tsv")):
        return ("csv", [row for row in csv.reader(io.StringIO(text), delimiter="\t" if low.endswith(".tsv") else ",")])
    try:
        data.decode("utf-8")
        return ("text", text.replace("\r\n", "\n").rstrip("\n"))
    except UnicodeDecodeError:
        return ("bytes", data)


def _written(before: dict[str, bytes], after: dict[str, bytes]) -> dict[str, bytes]:
    return {k: v for k, v in after.items() if before.get(k) != v}


def _run(project: Path, pkg: str, keys: list[str], python: str, inputs: Path | None, work: Path) -> dict:
    root, home = work / "files", work / "home"
    if inputs:
        shutil.copytree(inputs, root)
    root.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    before = _snapshot(root)
    env = env_for(project)
    env.update({"SNAPLOGIC_FILE_ROOT": str(root), "DAGSTER_HOME": str(home)})
    p = subprocess.run([python, "-c", RUN, pkg, json.dumps(keys)], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=900)
    line = next((ln for ln in (p.stdout or "").splitlines() if ln.startswith(MARK)), None)
    out = json.loads(line[len(MARK):]) if line else {"success": False, "errors": [(p.stderr or p.stdout or "no output")[-600:]]}
    out["written"] = _written(before, _snapshot(root))
    return out


def rewrite_assets(spec: dict, project: Path, pkg: str) -> list[str]:
    """The asset keys the rewrite's header says replaced this pipeline's snaps (dropped snaps and sensors name none)."""
    acc = parse_accounting(docstrings(unit_files(project, pkg, spec["unit_id"])), [a["id"] for a in spec["accounting"]])
    return sorted({k for sid, e in acc.items() if sid != "error_pipeline" and e["verb"] != "dropped" for k in e["assets"]})


def comparable(spec: dict) -> str | None:
    """Why the pipeline cannot be run hermetically on both sides, or None."""
    why = []
    if spec["accounts"]:
        why.append("it uses account(s) " + ", ".join(repr(a["label"]) for a in spec["accounts"]) + " (an external system)")
    ext = [c["resolved"] or c["raw"] for c in spec["children"] if not c["in_export"]]
    if ext:
        why.append(f"it runs child pipeline(s) not in the export: {ext}")
    if not any(s["short"] in FILE_WRITERS for s in spec["snaps"]):
        why.append("it writes no file (no File Writer snap): its documents stay in the asset values or go to a parent, so there is nothing observable to compare")
    return "; ".join(why) or None


def compare(spec: dict, converter_project: Path, rewrite_project: Path, python: str = sys.executable, inputs: Path | None = None,
            converter_pkg: str | None = None, rewrite_pkg: str | None = None, force: bool = False) -> dict:
    converter_project, rewrite_project = Path(converter_project).resolve(), Path(rewrite_project).resolve()
    cpkg = converter_pkg or package_of(converter_project)
    rpkg = rewrite_pkg or package_of(rewrite_project)
    ckeys = [spec["unit_id"]]                                  # the converter's graph_multi_asset is named after the pipeline; selecting it runs the whole graph
    rkeys = rewrite_assets(spec, rewrite_project, rpkg)
    report: dict[str, Any] = {"unit_id": spec["unit_id"], "converter_assets": ckeys, "rewrite_assets": rkeys, "inputs": str(inputs) if inputs else None}
    why = None if force else comparable(spec)
    if why:
        return {**report, "verdict": "not comparable", "detail": why}
    if not rkeys:
        return {**report, "verdict": "not comparable", "detail": "the rewrite's header names no asset for this pipeline (run `accept` first)"}
    with tempfile.TemporaryDirectory(prefix="sl-equiv-") as tmp:
        c = _run(converter_project, cpkg, ckeys, python, inputs, Path(tmp) / "converter")
        r = _run(rewrite_project, rpkg, rkeys, python, inputs, Path(tmp) / "rewrite")
    report["converter"] = {"success": c["success"], "errors": c["errors"], "files": sorted(c["written"])}
    report["rewrite"] = {"success": r["success"], "errors": r["errors"], "files": sorted(r["written"])}
    if not c["success"] and not r["success"]:
        return {**report, "verdict": "fails the same way", "detail": f"converter: {c['errors'][:2]}; rewrite: {r['errors'][:2]}"}
    if c["success"] != r["success"]:
        bad, err = ("converter", c["errors"]) if not c["success"] else ("rewrite", r["errors"])
        return {**report, "verdict": "one side failed", "detail": f"the {bad} run failed: {err[:2]}"}
    diffs = []
    for name in sorted(set(c["written"]) | set(r["written"])):
        if name not in r["written"]:
            diffs.append(f"{name}: written by the converter only")
        elif name not in c["written"]:
            diffs.append(f"{name}: written by the rewrite only")
        else:
            a, b = _norm(name, c["written"][name]), _norm(name, r["written"][name])
            if a != b:
                diffs.append(f"{name}: content differs ({a[0]}: converter {str(a[1])[:160]!r} vs rewrite {str(b[1])[:160]!r})")
    report["differences"] = diffs
    if not c["written"] and not r["written"]:
        return {**report, "verdict": "not comparable", "detail": "both runs succeeded and neither wrote a file under SNAPLOGIC_FILE_ROOT"}
    if diffs:
        return {**report, "verdict": "differs", "detail": "; ".join(diffs[:6])}
    return {**report, "verdict": "equivalent", "detail": f"both runs succeeded and wrote the same {len(c['written'])} file(s): {sorted(c['written'])}"}
