#!/usr/bin/env python3
"""Run EVERY converted DAG of a converted project against local stand-ins (safe_eval.py, one DAG at a time) and total what happened.

    python3 run_converted.py --ir ir.json --report conversion_report.json --src <converted src dir> --out runs.json --execute [--timeout 120] [--jobs 4] [--budget-minutes 60]

runs.json is rewritten after every DAG, so a run that is stopped part way still leaves the totals so far (with "complete": false).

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
import concurrent.futures as CF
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


def run_one(dag: dict, rep: dict, src: Path, pkg: str, timeout: int, env: dict[str, str]) -> dict:
    conns: dict[str, str] = {}
    for p in (SE.plan_task(t) for t in dag["tasks"]):
        for c in p["connections"]:
            conns[c] = conn_uri(c, Path("{root}"))
    t0 = time.time()
    try:
        _, res = SE.run(src, pkg, dag["dag_id"], conns, {}, timeout, env)
    except Exception as e:                                   # noqa: BLE001  a hung run (subprocess timeout) or a crash of the runner itself
        res = {"error": f"{type(e).__name__}: {e}"[:300], "state": None, "assets": {}}
    ev = SE.evaluate(dag, rep, res)
    ev["seconds"] = round(time.time() - t0, 1)
    return ev


def write(out: Path, ids: list[str], runs: dict[str, dict], complete: bool) -> dict:
    v: collections.Counter = collections.Counter()
    for r in runs.values():
        v.update(r["counts"])
    total = {"dags_converted": len(ids), "dags_run": len(runs), "dags_skipped": len(ids) - len(runs),
             "dags_run_clean": sum(1 for r in runs.values() if r["run_state"] == "success"),
             "dags_run_clean_no_stub": sum(1 for r in runs.values() if r["run_state"] == "success" and not r["stub_tasks"]),
             "tasks": sum(v.values()), "tasks_ran": v["ran-local"] + v["ran-on-stand-in"], "tasks_ran_on_stand_in": v["ran-on-stand-in"],
             "tasks_failed": v["failed"], "tasks_no_stand_in": v["no-stand-in"], "tasks_not_run": v["not-run"]}
    errs: collections.Counter = collections.Counter()
    for r in runs.values():
        for t in r["tasks"]:
            if t["verdict"] == "failed" and t.get("error"):
                errs[t["error"].strip().splitlines()[-1][:120]] += 1
        if r["run_state"] != "success" and r.get("error"):
            errs["(run) " + str(r["error"]).strip().splitlines()[-1][:120]] += 1
    doc = {"fake_run": True, "banner": SE.FAKE_RUN_BANNER, "complete": complete, "total": total, "top_failures": errs.most_common(25), "dags": dict(sorted(runs.items()))}
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    tmp.replace(out)
    return total


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ir", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--src", type=Path, required=True)
    ap.add_argument("--pkg", default="pkg")
    ap.add_argument("--timeout", type=int, default=120, help="seconds per DAG")
    ap.add_argument("--jobs", type=int, default=4, help="DAGs run at once")
    ap.add_argument("--budget-minutes", type=float, default=0, help="stop starting new DAGs after this long (0: no limit)")
    ap.add_argument("--only", action="append", default=[], help="run only these DAG ids")
    ap.add_argument("--out", type=Path, required=True)
    EG.add_args(ap)
    a = ap.parse_args(argv)
    rc = EG.activate(a, "run_converted.py", "runs every converted DAG's code (in the stand-in sandbox)")
    if rc is not None:
        return rc
    ir = {d["dag_id"]: d for d in json.loads(a.ir.read_text(encoding="utf-8"))["dags"]}
    report = json.loads(a.report.read_text(encoding="utf-8"))
    reps = report["dags"]
    env = SE.placeholder_env(report.get("connections") or {}, a.src / a.pkg / "defs")      # the project's resources are shared by every DAG: build them all with placeholders
    ids = sorted(k for k, r in reps.items() if r.get("status") == "converted" and k in ir and (not a.only or k in a.only))
    runs: dict[str, dict] = {}
    deadline = time.time() + a.budget_minutes * 60 if a.budget_minutes else None

    def row(k: str, ev: dict) -> dict:
        return {"run_state": ev["run_state"], "error": ev.get("error"), "counts": ev["counts"], "seconds": ev["seconds"],
                "stub_tasks": sum(1 for c in reps[k].get("caveats", []) if c.get("kind") == "stub"),
                "tasks": [{"task": r["task"], "operator": r["operator"], "verdict": r["verdict"], **({"error": r["errors"][0][:300]} if r.get("errors") else {})}
                          for r in ev["tasks"]]}

    def job(k: str) -> tuple[str, dict | None]:
        if deadline and time.time() > deadline:              # out of time: leave it unrun, counted in dags_skipped
            return k, None
        return k, run_one(ir[k], reps[k], a.src, a.pkg, a.timeout, env)

    import migration_status as MS
    _st = MS.current().phase("run", total=len(ids), done=0, deferred=0)
    total: dict = {}
    with CF.ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:      # each DAG runs in its own subprocess, so threads are enough
        for i, fut in enumerate(CF.as_completed([ex.submit(job, k) for k in ids]), 1):
            k, ev = fut.result()
            if ev is None:
                _st.advance(current=k, deferred=1)          # out of time: not run
                continue
            _st.advance(current=k)
            runs[k] = row(k, ev)
            print(f"[{i}/{len(ids)}] {k}: {ev['run_state']} {ev['counts']} ({ev['seconds']} s)", flush=True)
            total = write(a.out, ids, runs, complete=False)
    total = write(a.out, ids, runs, complete=len(runs) == len(ids))
    print(json.dumps(total, indent=1))
    return 0


if __name__ == "__main__":
    import migration_status as MS                            # MIGRATION_STATUS lines on stderr; status.json when MIGRATION_STATUS_FILE is set
    raise SystemExit(MS.run_main("airflow", main))
