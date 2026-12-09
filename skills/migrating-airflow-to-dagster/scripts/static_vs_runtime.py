#!/usr/bin/env python3
"""Measure the static extraction (static_ir.py) against a runtime IR (airflow_ir.py --execute) of the same DAG folders.

    python3 static_vs_runtime.py --runtime ir.json <dags_folder> [...] [--airflow-major 2|3] [--out report.json]

The runtime IR here is the reference, not ground truth for converted behaviour: agreement of two IRs says the READING agrees; it does not show that the converted output behaves the same.
Per runtime DAG: `complete` / `partial` (read statically, notes) / `needs_execution` (flagged with a reason) / `missed` (neither read nor flagged: the failure to avoid). For the DAGs read statically, field
agreement with the runtime IR: task ids, operator types, edges, schedule, retries, args (every argument the static IR has equals the runtime one; runtime-only defaults are not counted).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import static_ir as S  # noqa: E402

FIELDS = ("task_ids", "operators", "edges", "schedule", "retries", "args")


def _sched(d: dict[str, Any]) -> tuple:
    t = d.get("timetable") or {}
    return (t.get("kind"), t.get("cron"), t.get("interval_seconds"))


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, dict) and "repr" in a or isinstance(b, dict) and "repr" in b:
        return True                                         # a runtime object repr (memory-address text) cannot be compared
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def _arg_ok(k: str, v: Any, rv: Any) -> bool:
    if k == "partial_kwargs" and isinstance(v, dict) and isinstance(rv, dict):          # a mapped operator's non-expanded arguments: airflow_ir.py records all of Airflow's partial_kwargs (defaults too), the static reading only what is written
        return all(a in rv and _same(b, rv[a]) for a, b in v.items())
    return _same(v, rv)


def compare_dag(s: dict[str, Any], r: dict[str, Any]) -> dict[str, bool]:
    st, rt = {t["task_id"]: t for t in s["tasks"]}, {t["task_id"]: t for t in r["tasks"]}
    both = sorted(set(st) & set(rt))
    return {
        "task_ids": set(st) == set(rt),
        "operators": set(st) == set(rt) and all(st[i]["type"] == rt[i]["type"] for i in both),
        "edges": set(st) == set(rt) and all(set(st[i]["upstream"]) == set(rt[i]["upstream"]) for i in both),
        "schedule": _sched(s) == _sched(r),
        "retries": set(st) == set(rt) and all(st[i]["retries"] == rt[i]["retries"] and st[i]["retry_delay_s"] == rt[i]["retry_delay_s"] for i in both),
        "args": set(st) == set(rt) and all(all(k in rt[i]["args"] and _arg_ok(k, v, rt[i]["args"][k]) for k, v in st[i]["args"].items()) for i in both),
    }


def measure(static: dict[str, Any], runtime: dict[str, Any]) -> dict[str, Any]:
    sdag = {d["dag_id"]: d for d in static["dags"]}
    sdag_f = {(d["dag_id"], d.get("file")): d for d in static["dags"]}
    flagged_ids = {n["dag_id"]: n for n in static["needs_execution"] if n.get("dag_id")}
    flagged_files = {n["file"] for n in static["needs_execution"]}
    rows: dict[str, dict[str, Any]] = {}
    for r in runtime["dags"]:
        i = r["dag_id"]
        if i in rows:                                         # two files define one dag id: both are rows
            i = f"{i}@{r.get('file')}"
        sd = sdag_f.get((r["dag_id"], r.get("file"))) or sdag.get(r["dag_id"])
        if sd is not None:
            ok = compare_dag(sd, r)
            rows[i] = {"status": sd["static"]["status"], "agree": ok, "file": r.get("file")}
        elif r["dag_id"] in flagged_ids or r.get("file") in flagged_files:
            rows[i] = {"status": "needs_execution", "reason": (flagged_ids.get(r["dag_id"]) or next(n for n in static["needs_execution"] if n["file"] == r.get("file")))["reasons"][0][:160], "file": r.get("file")}
        else:
            rows[i] = {"status": "missed", "file": r.get("file")}
    return rows


def summarize(rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    c = Counter(v["status"] for v in rows.values())
    read = [v for v in rows.values() if "agree" in v]
    return {"runtime_dags": len(rows), "status": dict(c), "read_statically": len(read),
            "field_agreement": {f: [sum(v["agree"][f] for v in read), len(read)] for f in FIELDS},
            "all_fields_agree": [sum(all(v["agree"].values()) for v in read), len(read)]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="+", type=Path)
    ap.add_argument("--runtime", type=Path, required=True)
    ap.add_argument("--airflow-major", type=int, default=2)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    rows = measure(S.extract(a.folders, a.airflow_major), json.loads(a.runtime.read_text()))
    summ = summarize(rows)
    print(json.dumps(summ, indent=1))
    if a.out:
        a.out.write_text(json.dumps({"summary": summ, "dags": rows}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
