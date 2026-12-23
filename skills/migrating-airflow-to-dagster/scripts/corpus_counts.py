#!/usr/bin/env python3
"""Counts-only measurement of DAG folders: what the static reader and the converter do with them, safe to share.

    python3 corpus_counts.py <dag folder> [<dag folder> ...] [--out counts.json] [--reasons N]

Nothing is executed: each folder is read with `static_ir.py` (an `ast` walk) and converted with `convert_ir.py` twice, to Python and to
`--output components`, into a temporary directory that is deleted afterwards. The output holds only numbers and the reader's normalized
reasons for deferring (names, string literals and line numbers stripped): no DAG ids, file names, task ids, SQL or code. Use it to compare
releases of the skill, or this skill with another converter, on DAGs that cannot be shared.

Counts, per folder and in total:
  dags_read               DAGs the static reader read
  needs_execution         files or DAGs the static reader left to the guarded execution path (airflow_ir.py --execute)
  tasks                   tasks in the DAGs read
  converted               DAGs the converter converted (Python output)
  dags_without_stub       converted DAGs with no stub task
  stub_tasks              tasks written as a loud stub
  degraded_caveats        caveats that name a degraded setting
  as_components           DAGs written fully as YAML components (--output components)
"""

import argparse
import collections
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
KEYS = ("dags_read", "needs_execution", "tasks", "converted", "dags_without_stub", "stub_tasks", "degraded_caveats", "as_components")


PUBLIC_CALLS = ("airflow.", "pendulum.", "datetime.", "os.", "json.", "cosmos.", "chain", "chain_linear", "cross_downstream", "globals", "Label",
                "TaskGroup", "DAG", "timedelta", "Variable.get", "Param")


def normalize_reason(r: str) -> str:
    """A deferral reason with project names, literals and line numbers stripped, so reasons from private DAGs can be shared and tallied.
    Names of public APIs (Airflow, pendulum, the standard library, Cosmos) stay: they say which construct deferred."""
    x = "<name>"
    r = re.sub(r"\bline \d+", "line N", r)
    r = re.sub(r"'[^']*'|\"[^\"]*\"", "'<text>'", r)
    r = re.sub(r"\[[^\]]*\]", "[<key>]", r)
    r = re.sub(r"\btask\s+[A-Za-z_][\w.]*:", f"task {x}:", r)
    r = re.sub(r"(?<!\w)(name|DAG factory|factory|@dag function|callable|group function|DAG argument|attribute)\s+(?!is\b|not\b)[A-Za-z_][\w.]*", rf"\1 {x}", r)
    r = re.sub(r"^[A-Za-z_][\w.]*(?= is not)", x, r)
    r = re.sub(r"\b([A-Za-z_][\w.]*)\(", lambda m: m.group(0) if m.group(1).startswith(PUBLIC_CALLS) else f"{x}(", r)
    r = re.sub(r"\b\d+\b", "N", r)
    return re.sub(r"\s+", " ", r).strip()[:160]


def _run(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, env=env, timeout=3600, encoding="utf-8")


def measure(folder: Path, env: dict[str, str], runtime: Path | None = None) -> tuple[dict[str, int], collections.Counter]:
    out = dict.fromkeys(KEYS, 0)
    reasons: collections.Counter = collections.Counter()
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        ir = tdp / "ir.json"
        _run([str(HERE / "static_ir.py"), str(folder), "--out", str(ir), *(["--merge-runtime", str(runtime)] if runtime else [])], env)
        data = json.loads(ir.read_text(encoding="utf-8")) if ir.exists() else {"dags": []}
        out["dags_read"] = len(data.get("dags", []))
        out["tasks"] = sum(len(d.get("tasks", [])) for d in data.get("dags", []))
        out["needs_execution"] = len(data.get("needs_execution", []))
        for e in data.get("needs_execution", []):
            rs = e.get("reasons") or ["(no reason given)"]
            reasons[normalize_reason(rs[0])] += 1
        if not data.get("dags"):
            return out, reasons
        for mode, extra in (("python", []), ("components", ["--output", "components"])):
            rep = tdp / f"report_{mode}.json"
            _run([str(HERE / "convert_ir.py"), str(ir), "--out-dir", str(tdp / mode / "pkg" / "defs"), "--report", str(rep), *extra], env)
            if not rep.exists():
                continue
            dags = json.loads(rep.read_text(encoding="utf-8")).get("dags", {})
            if mode == "components":
                out["as_components"] = sum(1 for d in dags.values() if d.get("output") == "components" or d.get("converted_with_component"))
                continue
            for d in dags.values():
                cav = d.get("caveats") or []
                stubs = {c.get("task") for c in cav if c.get("kind") == "stub"}
                out["stub_tasks"] += len(stubs)
                out["degraded_caveats"] += sum(1 for c in cav if c.get("kind") == "degraded")
                if d.get("status") == "converted":
                    out["converted"] += 1
                    out["dags_without_stub"] += not stubs
    return out, reasons


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, help="write the counts as JSON here (default: print)")
    ap.add_argument("--reasons", type=int, default=15, help="how many of the most common deferral reasons to list (0: none)")
    ap.add_argument("--merge-runtime", type=Path, help="an IR written by `airflow_ir.py --execute` for the needs_execution DAGs (one folder only): counted together with the static reading")
    a = ap.parse_args(argv)
    env = {k: v for k, v in os.environ.items() if k != "AIRFLOW_MIGRATION_SERVICE_CALLS"}
    env["PYTHONUTF8"] = "1"                                  # DAG files are UTF-8; Windows' default code page is not
    total = dict.fromkeys(KEYS, 0)
    reasons: collections.Counter = collections.Counter()
    per_folder = []
    for i, f in enumerate(a.folders, 1):
        if not f.is_dir():
            print(f"skipped folder {i}: not a directory", file=sys.stderr)
            continue
        c, r = measure(f, env, a.merge_runtime)
        per_folder.append({"folder": i, **c})                    # folders are numbered, not named: a path can be private too
        reasons.update(r)
        for k in KEYS:
            total[k] += c[k]
    result: dict[str, Any] = {"folders": len(per_folder), "total": total, "per_folder": per_folder}
    if a.reasons:
        result["top_deferral_reasons"] = [{"count": n, "reason": k} for k, n in reasons.most_common(a.reasons)]
    text = json.dumps(result, indent=2)
    if a.out:
        a.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    t = total
    print(f"{t['dags_read']} DAGs read statically, {t['converted']} converted ({t['dags_without_stub']} with no stub), {t['stub_tasks']} stub tasks of {t['tasks']}, "
          f"{t['needs_execution']} left to the execution path, {t['as_components']} as YAML components", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
