"""A skeleton row for each DAG file Airflow could not import (the IR's `import_errors`): the static operator list and the import error, routed to the spec-rewrite route.

The converter works from the runtime IR, so a file that fails to import has no IR and nothing is converted. This module reads such a file with the static scanner of inventory.py
(it parses the source, never imports it) and gives the report a row with what is known (DAG ids, task ids, operator classes, the error text) and the route to take:
fix the environment and re-extract, or write the DAG from its source with the rewrite route (`dag_spec.py` writes a skeleton spec from the row).

The idea (a static summary for DAGs that do not import) comes from Databricks flowx (Apache-2.0), where static parsing is the only path; this is our own implementation of the
narrow part we need and converts nothing by itself.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import inventory as INV

IR_EXTRACTION = re.compile(r"^(?P<dag>.+) \(IR extraction\)$")
ROUTE = "spec-rewrite"


def _find(rel: str, roots: list[str]) -> Path | None:
    for r in roots:
        p = (Path(r) / rel)
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def rows(ir: dict[str, Any], extra_roots: list[str] | None = None) -> list[dict[str, Any]]:
    """One row per entry of `ir["import_errors"]`, sorted by file."""
    out: list[dict[str, Any]] = []
    roots = [*(ir.get("source_roots") or []), *(extra_roots or [])]
    for key, err in sorted((ir.get("import_errors") or {}).items()):
        m = IR_EXTRACTION.match(key)
        if m:                                                    # the DAG imported but its IR could not be built: not a file
            out.append({"file": None, "dag_ids": [m.group("dag")], "kind": "ir_extraction", "error": str(err)[:300], "operators": {}, "task_ids": [], "route": ROUTE,
                        "static": None, "next": "the DAG imports in Airflow but its IR failed: fix the extraction error, or write it with the rewrite route from the source file"})
            continue
        row: dict[str, Any] = {"file": key, "kind": "import_error", "error": str(err)[:300], "dag_ids": [], "operators": {}, "task_ids": [], "route": ROUTE, "static": None}
        p = _find(key, roots)
        if p is None:
            row["next"] = "the file was not found under the IR's source roots: no static operator list; re-run inventory.py on the DAG folder, then fix the import (usually a provider or helper package missing from the extraction environment) and re-extract, or write the DAG with the rewrite route"
            out.append(row)
            continue
        try:
            units = INV.scan_python(p, key)
        except Exception as e:                                   # a scanner bug must not hide the row
            units = [{"kind": "unparsed", "file": key, "line": 0, "reason": f"static scan failed: {type(e).__name__}"}]
        dags = [u for u in units if u["kind"] in ("dag", "cosmos", "dag_factory", "blueprint_dag")]
        tasks = [u for u in units if u["kind"] == "task"]
        ops: dict[str, int] = {}
        for u in tasks:
            ops[u["operator"]] = ops.get(u["operator"], 0) + 1
        unparsed = [u for u in units if u["kind"] == "unparsed"]
        row.update(dag_ids=sorted({u["dag_id"] for u in dags}), operators=dict(sorted(ops.items())), task_ids=sorted({f"{u['dag_id']}.{u['task_id']}" for u in tasks}),
                   static={"source": "inventory.py (the file was parsed, never imported)", "sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "unparsed": [u["reason"] for u in unparsed]},
                   next=("the static scan found " + (f"{len(dags)} DAG(s) and {len(tasks)} task(s)" if dags or tasks else "no DAG") + " in the file (tasks built in loops or by factories are not all visible). Either fix the import error "
                         "(install what it names into the extraction environment and re-run airflow_ir.py) or write the DAG with the rewrite route: `dag_spec.py ir.json --report report.json` writes a skeleton spec "
                         "from this row and `rewrite_prompt.py` turns it into the worker prompt"))
        out.append(row)
    return out


def skeleton_spec(row: dict[str, Any], dag_id: str) -> dict[str, Any]:
    """A minimal spec (facts known statically only) that `rewrite_prompt.py` accepts: no resolved arguments, no callables' source, no schedule, and it says so."""
    prefix = dag_id + "."
    tids = [t[len(prefix):] for t in row["task_ids"] if t.startswith(prefix)]
    return {"dag_id": dag_id, "skeleton": True, "skeleton_reason": "Airflow could not import the file: " + row["error"], "source_file": row["file"], "tasks": [{"task_id": t, "type": "unknown (static scan)"} for t in tids],
            "operators_static": row["operators"], "converter": {"status": "import_failed", "reason": row["error"], "stubbed": []}, "static": row.get("static")}


def render_md(spec: dict[str, Any]) -> str:
    L = [f"# Skeleton specification: {spec['dag_id']}", "", "**No Airflow IR exists for this DAG.** " + spec["skeleton_reason"], "",
         f"Source file: `{spec['source_file']}` (read statically: nothing was imported or run). Everything below is what the static scan saw; arguments, schedule, callables' source, pools, callbacks and values are NOT known here: read the source file.", "",
         "## Operators seen (static)", ""]
    L += [f"- `{k}`: {v} task(s)" for k, v in spec["operators_static"].items()] or ["- none found"]
    L += ["", "## Task ids seen (static; loops and factories are not expanded)", ""] + ([f"- `{t['task_id']}`" for t in spec["tasks"]] or ["- none found"]) + [""]
    return "\n".join(L)
