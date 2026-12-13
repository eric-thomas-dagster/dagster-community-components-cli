"""Regression guard: a committed snapshot of every unit's converter result over the skill's fixtures, and a check that a new run is not worse.

A result is structural (what the converter produced for each source object: classification and caveat). It is NOT a behavior verdict: it does not say a
unit behaves like the RunMyJobs original, because no source run is compared here. `check` exits 1 on any worse result.
"""
from __future__ import annotations

import json
from pathlib import Path

from .convert import convert
from .extract_car import load_car
from .extract_rest import load_rest
from .loader import load_model
from .manifest import build_manifest

FIXTURES = ["car", "car_chains", "car_dm", "car_isu", "car_plan_to_produce", "car_types", "rest_json", "linear_chain.yaml"]
CAVEAT_RANK = {"": 2, "degraded": 1, "stub": 0}
CLASS_RANK = {"MECH": 2, "JUDG": 1, "NONE": 0}


def measure(fixture_dir: Path) -> dict[str, dict]:
    """key -> {classification, caveat, artifact} for every unit of every fixture (key: fixture/kind/source)."""
    out: dict[str, dict] = {}
    for name in FIXTURES:
        p = fixture_dir / name
        model = load_model(p) if p.suffix == ".yaml" else load_rest(p)[0] if name == "rest_json" else load_car(p)[0]
        for u in build_manifest(convert(model, output="components"))["units"]:
            out[f"{name}/{u['kind']}/{u['source']}"] = {"classification": u["classification"], "caveat": u["caveat"], "artifact": u["artifact"]}
    return out


def save(fixture_dir: Path, path: Path) -> int:
    snap = measure(fixture_dir)
    path.write_text(json.dumps({"note": "structural converter result per unit; not a behavior verdict", "units": snap}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return len(snap)


def compare(old: dict[str, dict], new: dict[str, dict]) -> dict[str, list[str]]:
    res: dict[str, list[str]] = {"regressions": [], "improvements": [], "changed": [], "not measured": [], "new": []}
    for k, o in old.items():
        n = new.get(k)
        if n is None:
            res["not measured"].append(k)
            continue
        ro = (CLASS_RANK[o["classification"]], CAVEAT_RANK[o["caveat"]])
        rn = (CLASS_RANK[n["classification"]], CAVEAT_RANK[n["caveat"]])
        if rn < ro:
            res["regressions"].append(f"{k}: {o['classification']}/{o['caveat'] or '-'} -> {n['classification']}/{n['caveat'] or '-'}")
        elif rn > ro:
            res["improvements"].append(f"{k}: {o['classification']}/{o['caveat'] or '-'} -> {n['classification']}/{n['caveat'] or '-'}")
        elif o["artifact"] != n["artifact"]:
            res["changed"].append(f"{k}: artifact {o['artifact']!r} -> {n['artifact']!r}")
    res["new"] = sorted(set(new) - set(old))
    return res


def check(fixture_dir: Path, path: Path) -> tuple[str, bool]:
    res = compare(json.loads(path.read_text(encoding="utf-8-sig"))["units"], measure(fixture_dir))
    lines = [f"{k}: {len(v)}" for k, v in res.items()]
    for k in ("regressions", "improvements", "changed", "not measured"):
        lines += [f"  {k.upper()} {x}" for x in res[k]]
    return "\n".join(lines), not res["regressions"] and not res["not measured"]
