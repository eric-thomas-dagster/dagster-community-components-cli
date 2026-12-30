"""Loader, converter and report, without Dagster: what each tool becomes, that every generated file parses, and that
nothing secret or machine-specific is written. Set ALTERYX_CORPUS to a folder of public workflows to also convert it
(docs/corpus.md lists the ones used during development)."""
import ast
import json
import os
import re
import textwrap
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from alteryx_to_dagster import plan as P
from alteryx_to_dagster.cli import main
from alteryx_to_dagster.convert import convert_paths
from alteryx_to_dagster.loader import WorkflowError, load

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def core(tmp_path_factory):
    out = tmp_path_factory.mktemp("conv") / "proj"
    return convert_paths([FIX / "synthetic_core.yxmd", FIX / "synthetic_indb.yxmd"], out, "conv_proj", []), out


def test_loader_graph_and_anchors():
    wf = load(FIX / "synthetic_core.yxmd")
    assert len(wf.tools) == 17
    anchors = {(c.origin, c.origin_anchor, c.dest, c.dest_anchor) for c in wf.connections}
    assert ("3", "True", "4", "Input") in anchors and ("3", "False", "8", "Input") in anchors
    assert ("4", "Output", "5", "Left") in anchors and ("2", "Output", "5", "Right") in anchors
    assert [c.name for c in wf.inputs_of("8")] == ["#1", "#2"]


def test_loader_rejects_non_workflow(tmp_path):
    bad = tmp_path / "x.yxmd"
    bad.write_text("<NotAlteryx/>", encoding="utf-8")
    with pytest.raises(WorkflowError):
        load(bad)


def test_statuses(core):
    results, _ = core
    plans = results[0].ctx.plans
    st = {k: p.status for k, p in plans.items()}
    assert st["1"] == st["2"] == st["3"] == st["4"] == P.COMPONENT       # TextInput, Filter, Formula
    assert st["5"].startswith("python")                                   # Join: Right_ naming, sort-merge order
    assert st["17"] == P.DROPPED                                          # Browse
    assert plans["3"].outputs == {"True": "synthetic_core__tn3_filter", "False": "synthetic_core__tn3_filter_false"}
    assert plans["9"].outputs == {"Unique": "synthetic_core__tn9_unique"}  # D anchor unused: no asset
    for p in plans.values():
        if p.status.startswith("python"):
            assert p.python_reason, f"tool {p.tool_id} is Python without a reason"


def test_generated_files_parse(core):
    _, out = core
    for y in out.rglob("defs.yaml"):
        docs = [d for d in yaml.safe_load_all(y.read_text(encoding="utf-8")) if d]
        assert docs and all(d["type"].startswith("dagster_community_components.") for d in docs)
    for py in out.rglob("*.py"):
        ast.parse(py.read_text(encoding="utf-8"), str(py))
    assert not re.search(r"^from __future__", (out / "src/conv_proj/alteryx_rt.py").read_text(encoding="utf-8"), re.M)


def test_registry_expressions_fail_loudly(core):
    """The formula/filter components swallow errors into NaN; the generated expressions run through alteryx_rt instead."""
    _, out = core
    docs = list(yaml.safe_load_all((out / "src/conv_proj/defs/synthetic_core/components/defs.yaml").read_text(encoding="utf-8")))
    f = next(d for d in docs if d["type"].endswith("FormulaComponent"))
    assert all("alteryx_rt" in e and ".formula(df, lambda df, rt:" in e for e in f["attributes"]["expressions"].values())
    flt = next(d for d in docs if d["type"].endswith("FilterComponent"))
    assert ".condition(df, lambda df, rt:" in flt["attributes"]["condition"]


def test_report_and_env(core):
    _, out = core
    cov = json.loads((out / "coverage.json").read_text(encoding="utf-8"))
    assert cov["workflows"] == 2 and cov["counts"].get("stub", 0) == 0
    md = (out / "MIGRATION.md").read_text(encoding="utf-8")
    assert "| 5 | Join |" in md and "why Python" in md
    env = (out / ".env.example").read_text(encoding="utf-8")
    assert "ALTERYX_CONN_LOCAL_ORDERS_DB=\n" in env and all(line.endswith("=") or line.startswith("#") for line in env.splitlines())


def test_indb_sql(core):
    results, _ = core
    p = results[1].ctx.plans["5"]
    q = p.docs[0].attributes["query"]
    assert 'WHERE "qty" > 2' in q and 'GROUP BY "region"' in q and 'qty * price AS "revenue"' in q
    assert p.docs[0].attributes["database_url_env_var"] == "ALTERYX_CONN_LOCAL_ORDERS_DB"


def _wf(tmp_path, body, conns=""):
    x = f'<?xml version="1.0"?><AlteryxDocument yxmdVer="2023.1"><Nodes>{body}</Nodes><Connections>{conns}</Connections><Properties /></AlteryxDocument>'
    f = tmp_path / "t.yxmd"
    f.write_text(x, encoding="utf-8")
    return f


TI = ('<Node ToolID="1"><GuiSettings Plugin="AlteryxBasePluginsGui.TextInput.TextInput" /><Properties><Configuration><NumRows value="1" />'
      '<Fields><Field name="a" type="V_String" size="9" /></Fields><Data><r><c>x</c></r></Data></Configuration></Properties></Node>')


def _conn(o, d, oa="Output", da="Input"):
    return f'<Connection><Origin ToolID="{o}" Connection="{oa}" /><Destination ToolID="{d}" Connection="{da}" /></Connection>'


def test_untranslated_formula_is_stub_with_reason(tmp_path):
    f = _wf(tmp_path, TI + '<Node ToolID="2"><GuiSettings Plugin="AlteryxBasePluginsGui.Formula.Formula" /><Properties><Configuration><FormulaFields>'
            '<FormulaField field="b" type="Double" expression="NoSuchFunction([a])" /></FormulaFields></Configuration></Properties></Node>', _conn(1, 2))
    r = convert_paths([f], tmp_path / "o", "p", [])[0]
    p = r.ctx.plans["2"]
    assert p.status == P.STUB and "NoSuchFunction" in " ".join(p.notes)
    src = (tmp_path / "o/src/p/defs/t/python_assets.py").read_text(encoding="utf-8")
    assert "ALTERYX-CAVEAT" in src and "AlteryxCaveat" in src


def test_unknown_tool_is_unsupported_and_downstream_still_converted(tmp_path):
    """An unsupported tool becomes a failing stub asset; tools after it are converted against that asset, so the
    rest of the logic is kept and runs once the stub is replaced."""
    f = _wf(tmp_path, TI + '<Node ToolID="2"><GuiSettings Plugin="SpatialGui.MakeGrid.MakeGrid" /><Properties><Configuration /></Properties></Node>'
            '<Node ToolID="3"><GuiSettings Plugin="AlteryxBasePluginsGui.Sort.Sort" /><Properties><Configuration><SortInfo><Field field="a" order="Ascending" />'
            '</SortInfo></Configuration></Properties></Node>', _conn(1, 2) + _conn(2, 3))
    r = convert_paths([f], tmp_path / "o", "p", [])[0]
    assert r.ctx.plans["2"].status == P.UNSUPPORTED and r.ctx.plans["2"].outputs
    assert r.ctx.plans["3"].status == P.PYTHON


def test_run_command_arguments_never_copied(tmp_path):
    f = _wf(tmp_path, TI + '<Node ToolID="2"><GuiSettings Plugin="AlteryxBasePluginsGui.RunCommand.RunCommand" /><Properties><Configuration>'
            '<ProgramName>curl.exe</ProgramName><Arguments>-u admin:hunter2 https://example.invalid</Arguments><WorkingDir /></Configuration></Properties></Node>',
            _conn(1, 2))
    convert_paths([f], tmp_path / "o", "p", [])
    for fp in (tmp_path / "o").rglob("*"):
        if fp.is_file():
            assert "hunter2" not in fp.read_text(encoding="utf-8", errors="ignore"), fp


def test_odbc_password_redacted(tmp_path):
    f = _wf(tmp_path, '<Node ToolID="1"><GuiSettings Plugin="AlteryxBasePluginsGui.DbFileInput.DbFileInput" /><Properties><Configuration>'
            '<File>odbc:DSN=sales;UID=me;PWD=s3cret|||select * from t</File></Configuration></Properties></Node>')
    convert_paths([f], tmp_path / "o", "p", [])
    for fp in (tmp_path / "o").rglob("*"):
        if fp.is_file():
            assert "s3cret" not in fp.read_text(encoding="utf-8", errors="ignore"), fp


def test_no_windows_paths_in_yaml(core):
    _, out = core
    for y in out.rglob("defs.yaml"):
        assert not re.search(r"[A-Za-z]:\\\\", y.read_text(encoding="utf-8"))


def test_cli(tmp_path):
    r = CliRunner().invoke(main, ["show", str(FIX / "synthetic_core.yxmd")])
    assert r.exit_code == 0 and "Join" in r.output
    r = CliRunner().invoke(main, ["inventory", str(FIX)])
    assert r.exit_code == 0 and "| Formula |" in r.output
    r = CliRunner().invoke(main, ["convert", str(FIX / "synthetic_core.yxmd"), "--out", str(tmp_path / "o"), "--pkg", "cli_proj"])
    assert r.exit_code == 0 and "synthetic_core:" in r.output and "100.0% converted" in r.output


@pytest.mark.skipif(not os.environ.get("ALTERYX_CORPUS"), reason="set ALTERYX_CORPUS to a folder of public Alteryx workflows")
def test_public_corpus_converts_without_converter_errors(tmp_path):
    results = convert_paths([Path(os.environ["ALTERYX_CORPUS"])], tmp_path / "o", "corpus", [])
    errors = [(r.name, p.tool_id, p.notes[-1]) for r in results if r.wslug for p in r.ctx.plans.values() if any("converter error" in n for n in p.notes)]
    assert not errors, textwrap.shorten(str(errors), 2000)
