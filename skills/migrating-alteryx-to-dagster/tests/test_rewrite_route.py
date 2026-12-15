"""Rewrite route: the spec and prompt hold the workflow's facts, and the acceptance gates accept a faithful hand-written
rewrite of the prior-art sample workflow and reject a broken one (missing header line, lost order, stub left)."""
import json
import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("dagster")
pytest.importorskip("dagster_community_components")

from alteryx_to_dagster.convert import convert_paths  # noqa: E402
from alteryx_to_dagster.rewrite.accept import accept, parse_header  # noqa: E402
from alteryx_to_dagster.rewrite.compare import compare  # noqa: E402
from alteryx_to_dagster.rewrite.prompt import render_unit  # noqa: E402
from alteryx_to_dagster.rewrite.spec import build_spec, render_md, write_specs  # noqa: E402

SAMPLE = Path(__file__).parent / "fixtures" / "prior_art" / "sample_workflow.yxmd"
HAS_DG = (Path(sys.executable).parent / ("dg.exe" if sys.platform == "win32" else "dg")).exists() or shutil.which("dg")

GOOD = '''"""sample_workflow rewritten.

1 (TextInput): replaced by `sales`
2 (Filter): folded into `region_summary`; quantity > 5
3 (Formula): folded into `region_summary`; revenue = quantity * unit_price (bulk_tier is not read by any output)
4 (Summarize): replaced by `region_summary`
5 (DbFileOutput): replaced by `region_summary_csv`; writes region_summary.csv under ALTERYX_DATA_DIR
"""
import os

import dagster as dg
import pandas as pd


@dg.asset(group_name="sample_workflow")
def sales() -> pd.DataFrame:
    return pd.DataFrame([("North", "Widget", 10, 5.5), ("North", "Gadget", 3, 12.0), ("South", "Widget", 7, 5.5), ("South", "Gadget", 15, 12.0)],
                        columns=["region", "product", "quantity", "unit_price"])


@dg.asset(group_name="sample_workflow")
def region_summary(sales: pd.DataFrame) -> pd.DataFrame:
    df = sales[sales["quantity"] > 5].assign(revenue=lambda d: d["quantity"] * d["unit_price"])
    out = df.groupby("region", sort=True).agg(total_revenue=("revenue", "sum"), total_quantity=("quantity", "sum")).reset_index()
    return out


@dg.asset(group_name="sample_workflow")
def region_summary_csv(region_summary: pd.DataFrame) -> None:
    region_summary.to_csv(os.path.join(os.environ["ALTERYX_DATA_DIR"], "region_summary.csv"), index=False)
'''

BROKEN = GOOD.replace("3 (Formula): folded into `region_summary`; revenue = quantity * unit_price (bulk_tier is not read by any output)\n", "") \
    .replace("def region_summary_csv(region_summary: pd.DataFrame) -> None:\n    region_summary.to_csv(",
             "def region_summary_csv(sales: pd.DataFrame) -> None:\n    raise Exception('ALTERYX-CAVEAT: not ported')\n    sales.to_csv(")


@pytest.fixture(scope="module")
def spec_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("rw")
    results = convert_paths([SAMPLE], d / "conv", "conv_pkg", [])
    write_specs(results, d / "rewrite")
    return d


def test_spec_holds_the_facts(spec_dir):
    s = json.loads((spec_dir / "rewrite" / "sample_workflow.spec.json").read_text(encoding="utf-8"))
    assert s["accounting"] == ["1", "2", "3", "4", "5"]
    assert s["order_pairs"] == [["1", "2"], ["2", "3"], ["3", "4"], ["4", "5"]]
    assert [o["tool_id"] for o in s["outputs"]] == ["5"] and s["outputs"][0]["target"].endswith("region_summary.csv")
    assert s["inputs"][0]["source"] == "inline data (4 rows)"
    md = (spec_dir / "rewrite" / "sample_workflow.spec.md").read_text(encoding="utf-8")
    assert "`[quantity] > 5`" in md and 'SummarizeField field="revenue" action="Sum"' in md
    p = render_unit(s, md, "my_pkg", "conv")
    for gate in ("definitions_load", "completeness", "matches_spec", "no_stub_left", "no_secret_values", "materializes", "outputs_match_alteryx"):
        assert gate in p
    assert "src/my_pkg/defs/sample_workflow/" in p


def test_spec_redacts_secrets(spec_dir):
    results = convert_paths([SAMPLE], spec_dir / "conv2", "conv_pkg", [])
    r = results[0]
    t = next(iter(r.ctx.by_id.values()))
    import xml.etree.ElementTree as ET
    ET.SubElement(t.config, "Connection").text = "odbc:DSN=x;UID=u;PWD=hunter2secret"
    md = render_md(build_spec(r))
    assert "hunter2secret" not in md and "PWD=***" in md


def test_header_parser():
    f = Path(__file__).parent / "_hdr_tmp.py"
    f.write_text(GOOD, encoding="utf-8")
    try:
        h = parse_header([f])
    finally:
        f.unlink()
    assert h["2"]["verb"] == "folded into" and h["2"]["assets"] == ["region_summary"]
    assert h["5"]["assets"] == ["region_summary_csv"]


def _project(root: Path, code: str) -> Path:
    pkg = root / "src" / "rw_pkg"
    (pkg / "defs" / "sample_workflow" / "python").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "rw_pkg"\nversion = "0.1.0"\n\n[tool.dg]\ndirectory_type = "project"\n\n'
                                         '[tool.dg.project]\nroot_module = "rw_pkg"\n', encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "definitions.py").write_text("from pathlib import Path\n\nfrom dagster import definitions, load_from_defs_folder\n\n\n@definitions\n"
                                        "def defs():\n    return load_from_defs_folder(path_within_project=Path(__file__).parent)\n", encoding="utf-8")
    (pkg / "defs" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "defs" / "sample_workflow" / "__init__.py").write_text(code.split("import os")[0], encoding="utf-8")
    (pkg / "defs" / "sample_workflow" / "python" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "defs" / "sample_workflow" / "python" / "assets.py").write_text(code, encoding="utf-8")
    return root


def test_accept_good_rewrite(spec_dir, tmp_path):
    proj = _project(tmp_path / "good", GOOD)
    data, expected = tmp_path / "data", tmp_path / "expected"
    data.mkdir()
    expected.mkdir()
    (expected / "region_summary.csv").write_text("region,total_revenue,total_quantity\nNorth,55.0,10\nSouth,218.5,22\n", encoding="utf-8")
    r = accept(spec_dir / "rewrite" / "sample_workflow.spec.json", proj, "rw_pkg", data, expected)
    g = r["gates"]
    for k in ("completeness", "matches_spec", "no_stub_left", "no_secret_values", "materializes", "outputs_match_alteryx"):
        assert g[k]["result"] == "pass", (k, g[k])
    assert "4 order pairs kept" in g["matches_spec"]["detail"]
    if HAS_DG:
        assert g["definitions_load"]["result"] == "pass" and r["accepted"]
    assert (spec_dir / "rewrite" / "sample_workflow.gates.json").exists()


def test_accept_rejects_broken_rewrite(spec_dir, tmp_path):
    proj = _project(tmp_path / "bad", BROKEN)
    data = tmp_path / "data"
    data.mkdir()
    r = accept(spec_dir / "rewrite" / "sample_workflow.spec.json", proj, "rw_pkg", data, None)
    g = r["gates"]
    assert not r["accepted"]
    assert g["completeness"]["result"] == "FAIL" and "missing: 3" in g["completeness"]["detail"]
    assert g["matches_spec"]["result"] == "FAIL" and "order 4->5" in g["matches_spec"]["detail"]
    assert g["no_stub_left"]["result"] == "FAIL"
    assert g["materializes"]["result"] == "FAIL"
    assert g["outputs_match_alteryx"]["result"] == "not run"


ANSWER_NODE = """    <Node ToolID="9">
      <GuiSettings Plugin="AlteryxBasePluginsGui.TextInput.TextInput"><Position x="54" y="200"/></GuiSettings>
      <Properties><Configuration><NumRows value="2"/>
        <Fields><Field name="region" type="V_String" size="50"/><Field name="total_revenue" type="Double"/><Field name="total_quantity" type="Int64"/></Fields>
        <Data><r><c>North</c><c>{n}</c><c>10</c></r><r><c>South</c><c>218.5</c><c>22</c></r></Data>
      </Configuration></Properties>
      <Annotation DefaultAnnotationText="answer"/>
    </Node>
  </Nodes>"""


@pytest.mark.parametrize("north,ok", [("55", True), ("56", False)])
def test_saved_answer_gate(tmp_path, north, ok):
    wf = tmp_path / "sample_workflow.yxmd"
    wf.write_text(SAMPLE.read_text(encoding="utf-8").replace("  </Nodes>", ANSWER_NODE.format(n=north), 1), encoding="utf-8")
    write_specs(convert_paths([wf], tmp_path / "conv", "conv_pkg", []), tmp_path / "rewrite")
    spec = json.loads((tmp_path / "rewrite" / "sample_workflow.spec.json").read_text(encoding="utf-8"))
    assert [a["tool_id"] for a in spec["saved_answers"]] == ["9"] and "9" in spec["accounting"]
    code = GOOD.replace('5 (DbFileOutput)', '9 (TextInput): dropped: the saved answer, checked by the gate\n5 (DbFileOutput)', 1)
    proj = _project(tmp_path / "p", code)
    (tmp_path / "data").mkdir()
    g = accept(tmp_path / "rewrite" / "sample_workflow.spec.json", proj, "rw_pkg", tmp_path / "data", None)["gates"]
    assert g["completeness"]["result"] == "pass"
    assert g["matches_saved_answer"]["result"] == ("pass" if ok else "FAIL"), g["matches_saved_answer"]
    assert ("equals `region_summary`" in g["matches_saved_answer"]["detail"]) == ok


def test_compare_normalises():
    import pandas as pd
    a = pd.DataFrame({"x": ["1", None], "y": ["2024-01-02 00:00:00", "b"]})
    b = pd.DataFrame({"y": ["b", "2024-01-02"], "x": ["", "1.0"]})
    assert compare(a, b)["verdict"] == "equal-unordered"
    assert compare(a, b.assign(x=["", "2"]))["verdict"] == "differs"
