#!/usr/bin/env python3
"""Run EVERY converted DAG of a converted project against local stand-ins (safe_eval.py, one DAG at a time) and total what happened.

    python3 run_converted.py --ir ir.json --report conversion_report.json --src <converted src dir> --out runs.json --execute [--timeout 120]

Each DAG runs in its own process, in the parity sandbox, inside the execution guard (non-loopback network blocked, credentials removed):
see safe_eval.py for what each task verdict means. The totals answer "does the converted code actually run?":
  dags_run_clean     the whole Dagster run succeeded
  tasks_ran          tasks that ran (locally, or against a stand-in) and succeeded
  tasks_failed       tasks that had what they needed and failed: a real signal (the per-DAG rows carry the first error)
  tasks_no_stand_in  tasks that need a system the sandbox cannot fake (a warehouse, Spark, ...): not verified either way
  tasks_not_run      tasks downstream of a failure, or folded into another step
A clean run is a FAKE RUN: stand-ins answer instead of your systems. It shows the converted code loads, wires up and runs; not that it matches production.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "parity"))
import exec_guard as EG  # noqa: E402
import safe_eval as SE  # noqa: E402
from harness_cfg import conn_uri  # noqa: E402


def run_one(dag: dict, rep: dict, src: Path, pkg: str, timeout: int) -> dict:
    conns: dict[str, str] = {}
    for p in (SE.plan_task(t) for t in dag["tasks"]):
        for c in p["connections"]:
            conns[c] = conn_uri(c, Path("{root}"))
    t0 = time.time()
    try:
        _, res = SE.run(src, pkg, dag["dag_id"], conns, {}, timeout)
    except Exception as e:                                   # noqa: BLE001  a hung run (subprocess timeout) or a crash of the runner itself
        res = {"error": f"{type(e).__name__}: {e}"[:300], "state": None, "assets": {}}
    ev = SE.evaluate(dag, rep, res)
    ev["seconds"] = round(time.time() - t0, 1)
    return ev


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ir", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--src", type=Path, required=True)
    ap.add_argument("--pkg", default="pkg")
    ap.add_argument("--timeout", type=int, default=120, help="seconds per DAG")
    ap.add_argument("--only", action="append", default=[], help="run only these DAG ids")
    ap.add_argument("--out", type=Path, required=True)
    EG.add_args(ap)
    a = ap.parse_args(argv)
    rc = EG.activate(a, "run_converted.py", "runs every converted DAG's code (in the stand-in sandbox)")
    if rc is not None:
        return rc
    ir = {d["dag_id"]: d for d in json.loads(a.ir.read_text(encoding="utf-8"))["dags"]}
    reps = json.loads(a.report.read_text(encoding="utf-8"))["dags"]
    ids = sorted(k for k, r in reps.items() if r.get("status") == "converted" and k in ir and (not a.only or k in a.only))
    runs: dict[str, dict] = {}
    for i, k in enumerate(ids, 1):
        ev = run_one(ir[k], reps[k], a.src, a.pkg, a.timeout)
        runs[k] = {"run_state": ev["run_state"], "error": ev.get("error"), "counts": ev["counts"], "seconds": ev["seconds"],
                   "stub_tasks": sum(1 for c in reps[k].get("caveats", []) if c.get("kind") == "stub"),
                   "tasks": [{"task": r["task"], "operator": r["operator"], "verdict": r["verdict"], **({"error": r["errors"][0][:300]} if r.get("errors") else {})}
                             for r in ev["tasks"]]}
        print(f"[{i}/{len(ids)}] {k}: {ev['run_state']} {ev['counts']} ({ev['seconds']} s)", flush=True)
    v = collections.Counter()
    for r in runs.values():
        v.update(r["counts"])
    total = {"dags_converted": len(ids), "dags_run_clean": sum(1 for r in runs.values() if r["run_state"] == "success"),
             "dags_run_clean_no_stub": sum(1 for r in runs.values() if r["run_state"] == "success" and not r["stub_tasks"]),
             "tasks": sum(v.values()), "tasks_ran": v["ran-local"] + v["ran-on-stand-in"], "tasks_ran_on_stand_in": v["ran-on-stand-in"],
             "tasks_failed": v["failed"], "tasks_no_stand_in": v["no-stand-in"], "tasks_not_run": v["not-run"]}
    errs = collections.Counter()
    for r in runs.values():
        for t in r["tasks"]:
            if t["verdict"] == "failed" and t.get("error"):
                errs[t["error"].strip().splitlines()[-1][:120]] += 1
        if r["run_state"] != "success" and r.get("error"):
            errs["(run) " + str(r["error"]).strip().splitlines()[-1][:120]] += 1
    out = {"fake_run": True, "banner": SE.FAKE_RUN_BANNER, "total": total, "top_failures": errs.most_common(25), "dags": runs}
    a.out.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(total, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
