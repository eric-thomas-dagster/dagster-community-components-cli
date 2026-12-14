"""Compare the two routes on one unit, each measured against the source facts in the spec: steps mapped, order, schedules, texts kept, stubs left, retries.

The converter side's step -> asset map comes from the spec (`converter.call_assets`, written when the spec was built); the rewrite side's from its header docstring. Both projects are
read with the same introspection, so the verdict says which side matches the source on each dimension, not which one is "better"."""
from __future__ import annotations

import sys
from pathlib import Path

from .gates import order_report, schedules_report
from .introspect import corpus, docstrings, introspect, package_of, parse_accounting


def _stubs(files: list[Path], mark: str) -> int:
    return sum(f.read_text(encoding="utf-8-sig").count(mark) for f in files if f.suffix in (".py", ".yaml", ".yml"))


def side(spec: dict, project: Path, python: str, step_assets: dict[str, list[str]] | None, files: list[Path]) -> dict:
    snap, err = introspect(project, python)
    if snap is None:
        return {"error": err}
    assets = {a["key"]: a for a in snap["assets"]}
    sensors = {s["name"] for s in snap["sensors"]}
    reimpl: set[str] = set()
    if step_assets is None:
        acc = parse_accounting(docstrings(files), [s["id"] for s in spec["steps"]])
        step_assets = {k: [n for n in v["names"] if n not in sensors] for k, v in acc.items() if v["verb"] != "dropped"}
        step_sensors = {k: [n for n in v["names"] if n in sensors] for k, v in acc.items() if v["verb"] != "dropped"}
        reimpl = {k for k, v in acc.items() if v["reimplemented"]}
    else:
        step_sensors = {}
    unit_assets = {k for ks in step_assets.values() for k in ks if k in assets}
    order = order_report(spec["order_pairs"], step_assets, step_sensors, {k: a["parents"] for k, a in assets.items()})
    got, want, sp = schedules_report(spec, snap, unit_assets)
    texts = corpus(files)
    kept = [t["id"] for t in spec["texts"] if t["normalized"] and any(t["normalized"] in c for c in texts)]
    retries_ok = all(assets[k]["retries"] >= (s.get("retries") or 0) for s in spec["steps"] for k in step_assets.get(s["id"], []) if k in assets)
    return {"assets": len(unit_assets), "steps_mapped": sum(1 for s in spec["steps"] if step_assets.get(s["id"]) or step_sensors.get(s["id"])), "order": order,
            "schedules": got, "schedules_ok": not sp, "texts_kept": len(kept), "texts_reimplemented": sum(1 for t in spec["texts"] if t["id"] not in kept and t["step"] in reimpl),
            "stubs": _stubs(files, spec["platform"]["caveat"]), "retries_ok": retries_ok}


def project_files(project: Path) -> list[Path]:
    root = Path(project) / "src"
    return [p for p in sorted(root.rglob("*")) if p.is_file() and p.suffix in (".py", ".yaml", ".yml", ".sql") and "__pycache__" not in p.parts]


def compare(spec: dict, converter_project: Path, rewrite_project: Path, python: str = sys.executable, rewrite_files: list[Path] | None = None) -> dict:
    from .introspect import unit_files
    conv = side(spec, converter_project, python, spec["converter"]["call_assets"], project_files(converter_project))
    rf = rewrite_files or unit_files(rewrite_project, package_of(rewrite_project), spec["unit_id"])
    rew = side(spec, rewrite_project, python, None, rf)
    return {"unit": spec["unit"], "converter": conv, "rewrite": rew}


def _cell(v) -> str:
    if isinstance(v, dict):
        return f"{v['kept']} kept, {v['folded']} folded, {v['not_compared']} not compared, {len(v['lost'])} lost"
    return str(v)


def render_md(results: list[dict]) -> str:
    L = ["# Equivalence: converter route vs rewrite route", "",
         "Each side is measured against the source facts in the spec. \"lost\" order pairs, a schedule that differs, a text not kept (and not marked reimplemented) and a stub are where a side "
         "does not match the source.", ""]
    dims = [("assets", "assets"), ("steps mapped", "steps_mapped"), ("order", "order"), ("schedules equal the source", "schedules_ok"), ("texts kept verbatim", "texts_kept"),
            ("texts marked reimplemented", "texts_reimplemented"), ("stubs left", "stubs"), ("retries at least the source's", "retries_ok")]
    for r in results:
        L += [f"## `{r['unit']}`", "", "| Dimension | Converter | Rewrite |", "|---|---|---|"]
        if "error" in r["converter"] or "error" in r["rewrite"]:
            L += [f"| load | {r['converter'].get('error', 'ok')[:200]} | {r['rewrite'].get('error', 'ok')[:200]} |", ""]
            continue
        L += [f"| {name} | {_cell(r['converter'][k])} | {_cell(r['rewrite'][k])} |" for name, k in dims] + [""]
    return "\n".join(L)
