"""The rewrite route for ADF, Synapse and Fabric: spec (facts only, no secrets), prompt, header accounting, gates on the example project, manifest record, equivalence."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

from adf_to_dagster.cli import main
from adf_to_dagster.loader import load
from adf_to_dagster.rewrite import gates as gt
from adf_to_dagster.rewrite.adf_spec import build_specs
from adf_to_dagster.rewrite.introspect import norm_text, parse_accounting
from adf_to_dagster.rewrite.prompt import IDIOMS, render_unit
from adf_to_dagster.rewrite.spec import dump, render_md

HERE = Path(__file__).parent
FIX = HERE / "fixtures"
EXAMPLE = HERE.parent / "examples/rewrite"


def _specs(platform: str) -> dict:
    return {s["unit_id"]: s for s in build_specs(load(FIX / platform))}


def test_spec_is_deterministic():
    for p in ("synapse", "fabric", "native"):
        a = [dump(s) for s in build_specs(load(FIX / p))]
        b = [dump(s) for s in build_specs(load(FIX / p))]
        assert a == b


def test_synapse_spec_has_the_facts():
    s = _specs("synapse")["ingest_sales"]
    assert s["platform"]["name"] == "Azure Synapse"
    assert [x["id"] for x in s["steps"]] == ["Copy orders to lake", "Transform sales", "Load fact sales", "Update statistics"]
    assert ["Copy orders to lake", "Transform sales", "Succeeded"] in s["order_pairs"]
    texts = {t["id"]: t["text"] for t in s["texts"]}
    assert texts["Copy orders to lake#sql"].startswith("SELECT SalesOrderID")
    assert texts["Load fact sales#procedure"] == "[dbo].[usp_load_fact_sales]"
    assert "SalesLT.SalesOrderHeader" in texts.values() and "dbo" not in texts.values()   # schema and table are one text
    assert s["schedules"][0]["cron"] == "30 5 * * *" and s["schedules"][0]["time_zone"] == "Europe/Berlin"
    ids = {x["id"] for x in s["accounting"]}
    assert {"AdventureWorksLT", "Daily ingest", "Copy orders to lake"} <= ids
    assert s["converter"]["disposition"] == "degraded"


def test_external_steps_are_named():
    s = _specs("synapse")["score_sales"]
    assert s["converter"]["disposition"] == "stubbed"
    assert {e["id"] for e in s["events"]} == {"New scoring file"}
    f = _specs("fabric")["load_sales"]
    st = {x["id"]: x for x in f["steps"]}
    assert st["Load fact sales"]["external"] and "stored procedure" in st["Load fact sales"]["why_external"]
    assert not st["Count loaded rows"]["external"]
    assert any("Mail on failure" in m["what"] and "Failed" in m["what"] for m in f["must_mention"])


def test_no_secret_value_reaches_the_spec(tmp_path):
    src = tmp_path / "f"
    shutil.copytree(FIX / "native", src)
    ls = src / "linkedService/LS-AzureSQL.json"
    d = json.loads(ls.read_text(encoding="utf-8"))
    d["properties"]["typeProperties"]["connectionString"] = "Server=tcp:x.database.windows.net;Password=hunter22xyz;"
    ls.write_text(json.dumps(d), encoding="utf-8")
    text = "".join(dump(s) + render_md(s) for s in build_specs(load(src)))
    assert "hunter22xyz" not in text


def test_prompt_names_the_gates_and_idioms():
    s = _specs("fabric")["load_sales"]
    p = render_unit(s, render_md(s), "adf_rewrite", "converter_out")
    assert "no_secret_values" in p and "ADF-CAVEAT" in p and "Microsoft Fabric Data Factory" in p
    assert any(i.split(":")[0][:20] in p for i in IDIOMS)


def test_header_accounting_grammar():
    doc = """x
- `Score`: replaced by `score_sales_job` (runs it)
- `Old step`: dropped: inactive in the source
- `Copy to warehouse`: replaced by `p` (reimplemented: INSERT ... SELECT)
- `a`: folded into `c`
"""
    acc = parse_accounting(doc, ["Score", "Old step", "Copy to warehouse", "a", "b", "missing"])
    assert acc["Score"]["verb"] == "replaced by" and acc["Score"]["names"] == ["score_sales_job"]
    assert acc["Old step"]["verb"] == "dropped"
    assert acc["Copy to warehouse"]["reimplemented"]
    assert acc["a"]["verb"] == "folded into" and acc["a"]["names"] == ["c"]
    assert "b" not in acc and "missing" not in acc      # one object per line: an unlisted id stays unaccounted


def test_norm_text():
    assert norm_text('SELECT  [a] FROM "dbo".t;') == norm_text("select a from dbo.t")
    assert norm_text("x ${q}") == norm_text("x {q}") == "x <q>"


def test_cli_analyze_and_prompt(tmp_path):
    r = CliRunner().invoke(main, ["analyze", str(FIX / "fabric"), "--out-dir", str(tmp_path)])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "load_sales.spec.json").exists() and (tmp_path / "load_sales.spec.md").exists()
    r = CliRunner().invoke(main, ["prompt", str(tmp_path), "--package", "adf_rewrite"])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "load_sales.prompt.md").exists()


def test_example_specs_are_current():
    """The committed example specs are what analyze writes today (regenerate with examples/rewrite/run_all.py)."""
    for p in ("synapse", "fabric", "native"):
        for s in build_specs(load(FIX / p)):
            f = EXAMPLE / "specs" / p / f"{s['unit_id']}.spec.json"
            assert f.exists(), f
            assert json.loads(f.read_text(encoding="utf-8")) == json.loads(dump(s)), f"{f} is stale"


def test_example_gate_results_were_all_accepted():
    """Every rewritten example unit passed every gate when run_all.py last ran (the gates themselves run below when ADF_REWRITE_GATES=1)."""
    found = list((EXAMPLE / "specs").rglob("*.gates.json"))
    assert len(found) == 4
    for f in found:
        d = json.loads(f.read_text(encoding="utf-8"))
        assert d["passed"], (f, [g for g in d["gates"] if not g["passed"]])


def test_static_gates_on_the_example_project():
    """The gates that need no subprocess (texts, completeness, stubs, secrets) on the example rewrite of every unit."""
    proj = EXAMPLE / "rewrite_project"
    for plat, uid in (("synapse", "score_sales"), ("synapse", "ingest_sales"), ("fabric", "load_sales"), ("native", "adf_first_pipeline")):
        s = _specs(plat)[uid]
        ctx = gt.Ctx(s, proj, "python", "adf_rewrite")
        for g in (gt.g_texts, gt.g_complete, gt.g_stubs, gt.g_secrets):
            res = g(ctx)
            assert res["passed"], (uid, res)


def test_completeness_fails_when_an_object_is_unaccounted(tmp_path):
    proj = tmp_path / "p"
    shutil.copytree(EXAMPLE / "rewrite_project", proj, ignore=shutil.ignore_patterns(".venv", "__pycache__", "tests"))
    init = proj / "src/adf_rewrite/defs/score_sales/__init__.py"
    init.write_text(init.read_text(encoding="utf-8").replace("- `New scoring file`:", "- New scoring file -"), encoding="utf-8")
    res = gt.g_complete(gt.Ctx(_specs("synapse")["score_sales"], proj, "python", "adf_rewrite"))
    assert not res["passed"] and "New scoring file" in res["detail"]


def test_secret_gate_catches_a_literal(tmp_path):
    proj = tmp_path / "p"
    shutil.copytree(EXAMPLE / "rewrite_project", proj, ignore=shutil.ignore_patterns(".venv", "__pycache__", "tests"))
    y = proj / "src/adf_rewrite/defs/score_sales/components/new_scoring_file/defs.yaml"
    y.write_text(y.read_text(encoding="utf-8") + "  # DefaultEndpointsProtocol=https;AccountName=x;AccountKey=abcdEFGHijklMNOPqrstUVWXyz0123456789abcd==\n", encoding="utf-8")
    res = gt.g_secrets(gt.Ctx(_specs("synapse")["score_sales"], proj, "python", "adf_rewrite"))
    assert not res["passed"]


@pytest.mark.skipif(os.environ.get("ADF_REWRITE_GATES") != "1", reason="runs dg check and pytest in subprocesses (~3 min a unit): set ADF_REWRITE_GATES=1")
def test_all_gates_on_score_sales(tmp_path):
    import sys
    res = gt.run_gates(_specs("synapse")["score_sales"], EXAMPLE / "rewrite_project", sys.executable, "adf_rewrite")
    assert all(g["passed"] for g in res), [g for g in res if not g["passed"]]


def test_a_schedule_that_targets_assets_directly_counts():
    """A schedule built with `target=` assets runs an anonymous asset job that is not in defs.jobs: its own asset list must be used (the converter's schedules are like that)."""
    spec = _specs("synapse")["ingest_sales"]
    snap = {"jobs": [], "schedules": [{"name": "daily_ingest", "cron": "30 5 * * *", "timezone": "Europe/Berlin", "job": "__anonymous_asset_job_daily_ingest",
                                       "assets": ["ingest_sales"]}]}
    got, want, problems = gt.schedules_report(spec, snap, {"ingest_sales"})
    assert got == want == [("30 5 * * *", "Europe/Berlin")] and not problems
