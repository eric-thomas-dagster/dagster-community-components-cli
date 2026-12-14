"""Regenerate the rewrite-route example: specs and prompts for every pipeline of the Synapse, Fabric and native fixtures, the converter's output for each (in a temporary
folder), the gates on each rewritten unit (rewrite_project), and the equivalence of the two routes.

    uv run --extra dev python examples/rewrite/run_all.py [--python <interpreter with dagster and the registry>]
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[1]
sys.path.insert(0, str(SKILL / "src"))

from adf_to_dagster.convert import convert, write_project  # noqa: E402
from adf_to_dagster.loader import load  # noqa: E402
from adf_to_dagster.rewrite import equivalence as eq  # noqa: E402
from adf_to_dagster.rewrite.adf_spec import build_specs  # noqa: E402
from adf_to_dagster.rewrite.gates import format_results, run_gates  # noqa: E402
from adf_to_dagster.rewrite.prompt import render_unit  # noqa: E402
from adf_to_dagster.rewrite.spec import dump, render_md  # noqa: E402

FIXTURES = {"synapse": SKILL / "tests/fixtures/synapse", "fabric": SKILL / "tests/fixtures/fabric", "native": SKILL / "tests/fixtures/native"}
# the units rewritten in rewrite_project, with the gate options each needs
REWRITTEN = {
    ("synapse", "score_sales"): {},
    ("synapse", "ingest_sales"): {"sql_materialize": False},          # T-SQL (EXEC, UPDATE STATISTICS): not run on a local database
    ("fabric", "load_sales"): {"sql_engine": "duckdb", "sql_seed": HERE / "load_sales_seed.sql"},
    ("native", "adf_first_pipeline"): {},
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--only", default="", help="platform/unit_id to gate (default: all)")
    a = ap.parse_args()
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for plat, src in FIXTURES.items():
            f = load(src)
            res = convert(f, pkg=f"conv_{plat}")
            conv = Path(tmp) / f"conv_{plat}"
            write_project(res, conv, f"conv_{plat}")
            specs = build_specs(f, result=res)
            out = HERE / "specs" / plat
            out.mkdir(parents=True, exist_ok=True)
            for s in specs:
                (out / f"{s['unit_id']}.spec.json").write_text(dump(s), encoding="utf-8")
                md = render_md(s)
                (out / f"{s['unit_id']}.spec.md").write_text(md, encoding="utf-8")
                (out / f"{s['unit_id']}.prompt.md").write_text(render_unit(s, md, "adf_rewrite", "converter output (adf-to-dagster convert)"), encoding="utf-8")
                opts = REWRITTEN.get((plat, s["unit_id"]))
                if opts is None or (a.only and a.only != f"{plat}/{s['unit_id']}"):
                    continue
                gates = run_gates(s, HERE / "rewrite_project", a.python, "adf_rewrite", **opts)
                text = format_results(s, gates)
                (out / f"{s['unit_id']}.gates.json").write_text(json.dumps({"unit": s["unit"], "passed": all(g["passed"] for g in gates), "gates": gates}, indent=1) + "\n", encoding="utf-8")
                (out / f"{s['unit_id']}.accept.txt").write_text(text + "\n", encoding="utf-8")
                print(text)
                results.append(eq.compare(s, conv, HERE / "rewrite_project", a.python))
    if results:
        (HERE / "equivalence.md").write_text(eq.render_md(results), encoding="utf-8")
        (HERE / "equivalence.json").write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
        print(eq.render_md(results))


if __name__ == "__main__":
    main()
