"""Regenerate the SSIS rewrite-route example: specs and prompts for every package of the cookbook and WWI fixtures, the converter's output (in a temporary folder), the
gates on each rewritten package (rewrite_project), and the equivalence of the two routes.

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

from adf_to_dagster.rewrite import equivalence as eq  # noqa: E402
from adf_to_dagster.rewrite.gates import format_results, run_gates  # noqa: E402
from adf_to_dagster.rewrite.prompt import render_unit  # noqa: E402
from adf_to_dagster.rewrite.spec import dump, render_md  # noqa: E402
from ssis_to_dagster import convert as C  # noqa: E402
from ssis_to_dagster.parser import load  # noqa: E402
from ssis_to_dagster.rewrite.ssis_spec import IDIOMS, build_specs  # noqa: E402

FIXTURES = {"cookbook": SKILL / "tests/fixtures/cookbook", "wwi": SKILL / "tests/fixtures/wwi_daily_etl"}
REWRITTEN = {
    ("cookbook", "exportsales"): {"sql_seed": HERE / "exportsales_seed.sql"},
    ("cookbook", "validatefiles"): {},
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--only", default="", help="fixture/unit_id to gate (default: all)")
    a = ap.parse_args()
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, src in FIXTURES.items():
            proj = load(src)
            conv_results = C.convert(proj)
            conv = Path(tmp) / f"conv_{name}"
            C.write_project(proj, conv_results, conv, f"conv_{name}")
            out = HERE / "specs" / name
            out.mkdir(parents=True, exist_ok=True)
            for s in build_specs(proj, results=conv_results):
                (out / f"{s['unit_id']}.spec.json").write_text(dump(s), encoding="utf-8")
                md = render_md(s)
                (out / f"{s['unit_id']}.spec.md").write_text(md, encoding="utf-8")
                (out / f"{s['unit_id']}.prompt.md").write_text(render_unit(s, md, "ssis_rewrite", "converter output (ssis-to-dagster convert)", IDIOMS), encoding="utf-8")
                opts = REWRITTEN.get((name, s["unit_id"]))
                if opts is None or (a.only and a.only != f"{name}/{s['unit_id']}"):
                    continue
                gates = run_gates(s, HERE / "rewrite_project", a.python, "ssis_rewrite", **opts)
                text = format_results(s, gates)
                (out / f"{s['unit_id']}.gates.json").write_text(json.dumps({"unit": s["unit"], "passed": all(g["passed"] for g in gates), "gates": gates}, indent=1) + "\n", encoding="utf-8")
                print(text)
                results.append(eq.compare(s, conv, HERE / "rewrite_project", a.python))
    if results:
        (HERE / "equivalence.md").write_text(eq.render_md(results), encoding="utf-8")
        (HERE / "equivalence.json").write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
        print(eq.render_md(results))


if __name__ == "__main__":
    main()
