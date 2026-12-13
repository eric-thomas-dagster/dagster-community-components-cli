"""Regression guard: a committed snapshot of per-unit conversion results, and a check that a new run is not worse.

Scope, stated plainly: this snapshot records what the CONVERTER produces for the committed fixtures (classification, stubs, translated-stage counts). It is not a parity verdict:
it never runs StreamSets, so it cannot say a result is equivalent. Parity cases against a real engine are the tests in `tests/test_sdc_parity*.py` (see docs/PARITY.md).
"""
from __future__ import annotations

import json
from pathlib import Path

from .convert import convert
from .loader import load
from .manifest import build_manifest

RANK = {"MECH": 3, "JUDG": 2, "NONE": 1}


def measure(path: str | Path) -> dict:
    m = build_manifest(convert(load(path)))
    units = {f"{u['kind']}|{u['source']}": {"class": u["classification"], "caveat": u.get("caveat") or ""} for u in m["units"]}
    pipes = {t: {"shape": p.get("shape"), "stubs": sorted(i for i, _ in p.get("stubs") or []), "components": (p.get("coverage") or {}).get("component", 0)}
             for t, p in m["pipelines"].items()}
    return {"version": 1, "units": units, "pipelines": pipes}


def save(path: str | Path, out: Path) -> dict:
    snap = measure(path)
    out.write_text(json.dumps(snap, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return snap


def compare(old: dict, new: dict) -> dict[str, list[str]]:
    """regressions (a class got worse, a stub appeared, a unit vanished, fewer stages on registry components), improvements, new (units not in the snapshot), unchanged count."""
    reg, imp, added = [], [], []
    for k, o in old["units"].items():
        n = new["units"].get(k)
        if n is None:
            reg.append(f"{k}: in the snapshot, not in this run (a unit disappeared)")
        elif RANK[n["class"]] < RANK[o["class"]]:
            reg.append(f"{k}: {o['class']} -> {n['class']}")
        elif RANK[n["class"]] > RANK[o["class"]]:
            imp.append(f"{k}: {o['class']} -> {n['class']}")
    added = [k for k in new["units"] if k not in old["units"]]
    for t, o in old["pipelines"].items():
        n = new["pipelines"].get(t)
        if n is None:
            continue
        reg += [f"{t}: new stub {s}" for s in n["stubs"] if s not in o["stubs"]]
        if n.get("components", 0) < o.get("components", 0):              # a stage that ran on a registry component went back to generated code
            reg.append(f"{t}: registry components {o.get('components', 0)} -> {n.get('components', 0)}")
        elif n.get("components", 0) > o.get("components", 0):
            imp.append(f"{t}: registry components {o.get('components', 0)} -> {n.get('components', 0)}")
        imp += [f"{t}: stub {s} gone" for s in o["stubs"] if s not in n["stubs"]]
    return {"regressions": reg, "improvements": imp, "new": added}


def check(path: str | Path, snapshot: Path) -> tuple[str, bool]:
    old = json.loads(snapshot.read_text(encoding="utf-8-sig"))
    res = compare(old, measure(path))
    lines = [f"{len(old['units'])} units in the snapshot; {len(res['regressions'])} regression(s), {len(res['improvements'])} improvement(s), {len(res['new'])} new unit(s)"]
    for key in ("regressions", "improvements", "new"):
        lines += [f"  {key[:-1] if key != 'new' else 'new'}: {x}" for x in res[key]]
    return "\n".join(lines), not res["regressions"]
