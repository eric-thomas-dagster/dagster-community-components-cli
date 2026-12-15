"""The rewrite route for SSIS packages: the spec builder (facts only, no secrets), the CLI commands, and the shared gates on the example rewrites."""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from adf_to_dagster.rewrite import gates as gt
from adf_to_dagster.rewrite.prompt import render_unit
from adf_to_dagster.rewrite.spec import dump, render_md
from ssis_to_dagster.cli import main
from ssis_to_dagster.parser import load
from ssis_to_dagster.rewrite.ssis_spec import IDIOMS, build_specs

HERE = Path(__file__).parent
COOKBOOK = HERE / "fixtures/cookbook"
WWI = HERE / "fixtures/wwi_daily_etl"
EXAMPLE = HERE.parent / "examples/rewrite"


@pytest.fixture(scope="module")
def cookbook():
    return {s["unit_id"]: s for s in build_specs(load(COOKBOOK))}


def test_one_spec_per_package_and_deterministic():
    a = [dump(s) for s in build_specs(load(COOKBOOK))]
    b = [dump(s) for s in build_specs(load(COOKBOOK))]
    assert a == b and len(a) == len(load(COOKBOOK).packages)
    assert len(build_specs(load(WWI))) == 1


def test_data_flow_components_are_steps_with_path_ids(cookbook):
    s = cookbook["exportsales"]
    ids = [x["id"] for x in s["steps"]]
    assert ids == ["Export Category Summary", "Export Category Summary/Summary", "Export Category Summary/Summary Sheet",
                   "Pivot Monthly Sales", "Pivot Monthly Sales/Monthly", "Pivot Monthly Sales/Pivot"]
    assert ["Export Category Summary", "Pivot Monthly Sales", "Success"] in s["order_pairs"]
    st = {x["id"]: x for x in s["steps"]}
    assert st["Export Category Summary"]["external"] and "EXCEL" in st["Export Category Summary"]["why_external"]
    assert not st["Pivot Monthly Sales"]["external"]                      # an OLE DB source and a Pivot: the gate may run it on SQLite
    texts = {t["id"]: t["text"] for t in s["texts"]}
    assert texts["Pivot Monthly Sales/Monthly#sql"] == "SELECT CategoryName, SalesMonth, Amount FROM MonthlySales"
    assert s["converter"]["disposition"] == "converted" and not s["converter"]["stubbed"]      # the Pivot runs on the pivot component (registry 0.10.234)


def test_handlers_failure_constraints_and_scripts(cookbook):
    s = cookbook["validatefiles"]
    assert ["Check File Header", "Mail Operator", "Failure"] in s["order_pairs"]
    acc = {a["id"]: a["kind"] for a in s["accounting"]}
    assert acc["OnError"] == "event handler" and acc["OnError/Log Error"] == "task" and acc["SMTP"] == "connection manager"
    whats = " ".join(m["what"] for m in s["must_mention"])
    assert "Failure" in whats and "OnError" in whats
    st = {x["id"]: x for x in s["steps"]}
    assert "File.ReadLines(path)" in st["Check File Header"]["facts"]["script"]["source"]
    assert st["OnError/Log Error"]["facts"]["properties"]["params"][0]["variable"] == "System::SourceName"


def test_no_secret_value_reaches_the_spec(cookbook):
    text = "".join(dump(s) + render_md(s) for s in cookbook.values())
    for sec in load(COOKBOOK).secrets:
        assert str(sec) not in text or len(str(sec)) < 4
    sp = [p for p in cookbook["exportsales"]["parameters"] if p["name"] == "$Project::SmtpPassword"][0]
    assert sp.get("sensitive") and "default" not in sp
    assert "(sensitive)" in " ".join(cookbook["exportsales"]["must_preserve"])


def test_prompt_uses_the_ssis_idioms(cookbook):
    s = cookbook["exportsales"]
    p = render_unit(s, render_md(s), "ssis_rewrite", "conv", IDIOMS)
    assert "SSIS-CAVEAT" in p and "Execute SQL Task" in p and "SSIS package" in p


def test_cli_analyze_and_prompt(tmp_path):
    r = CliRunner().invoke(main, ["analyze", str(COOKBOOK), "--out-dir", str(tmp_path), "--unit", "ExportSales"])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "exportsales.spec.json").exists() and not (tmp_path / "master.spec.json").exists()
    r = CliRunner().invoke(main, ["prompt", str(tmp_path), "--package", "ssis_rewrite"])
    assert r.exit_code == 0, r.output
    assert "Execute SQL Task" in (tmp_path / "exportsales.prompt.md").read_text(encoding="utf-8")


def test_example_specs_are_current():
    for name, src in (("cookbook", COOKBOOK), ("wwi", WWI)):
        for s in build_specs(load(src)):
            f = EXAMPLE / "specs" / name / f"{s['unit_id']}.spec.json"
            assert f.exists(), f
            assert json.loads(f.read_text(encoding="utf-8")) == json.loads(dump(s)), f"{f} is stale: run examples/rewrite/run_all.py"


def test_example_gate_results_were_all_accepted():
    found = list((EXAMPLE / "specs").rglob("*.gates.json"))
    assert len(found) == 2
    for f in found:
        d = json.loads(f.read_text(encoding="utf-8"))
        assert d["passed"], (f, [g for g in d["gates"] if not g["passed"]])


def test_static_gates_on_the_example_project(cookbook):
    for uid in ("exportsales", "validatefiles"):
        ctx = gt.Ctx(cookbook[uid], EXAMPLE / "rewrite_project", sys.executable, "ssis_rewrite")
        for g in (gt.g_texts, gt.g_complete, gt.g_stubs, gt.g_secrets):
            res = g(ctx)
            assert res["passed"], (uid, res)


def test_a_missing_component_line_fails_completeness(cookbook, tmp_path):
    proj = tmp_path / "p"
    shutil.copytree(EXAMPLE / "rewrite_project", proj, ignore=shutil.ignore_patterns(".venv", "__pycache__", "tests"))
    init = proj / "src/ssis_rewrite/defs/exportsales/__init__.py"
    init.write_text(init.read_text(encoding="utf-8").replace("- `Pivot Monthly Sales/Pivot`:", "- Pivot:"), encoding="utf-8")
    res = gt.g_complete(gt.Ctx(cookbook["exportsales"], proj, sys.executable, "ssis_rewrite"))
    assert not res["passed"] and "Pivot Monthly Sales/Pivot" in res["detail"]


@pytest.mark.skipif(os.environ.get("SSIS_REWRITE_GATES") != "1", reason="runs dg check and pytest in subprocesses (~3 min): set SSIS_REWRITE_GATES=1")
def test_all_gates_on_exportsales(cookbook):
    res = gt.run_gates(cookbook["exportsales"], EXAMPLE / "rewrite_project", sys.executable, "ssis_rewrite", sql_seed=EXAMPLE / "exportsales_seed.sql")
    assert all(g["passed"] for g in res), [g for g in res if not g["passed"]]
