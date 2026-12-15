"""The rewrite route: analyze (specs), prompt, accept (gates), manifest record."""

import json
import shutil
import sys
from pathlib import Path

from click.testing import CliRunner
from conftest import FIX, JSON, convert_to

from controlm_to_dagster.cli import main
from controlm_to_dagster.extract import load
from controlm_to_dagster.rewrite import accept as acc
from controlm_to_dagster.rewrite.prompt import render_prompt
from controlm_to_dagster.rewrite.spec import build_specs, norm_command, render_spec_md

REWRITE = FIX / "rewrite" / "fin_reporting"


def _specs(tz="America/New_York"):
    return build_specs(load([str(JSON)]), timezone=tz)


def test_spec_holds_the_facts_the_gates_check():
    specs, estate = _specs()
    assert set(specs) == {"fin_eod", "fin_reporting", "fin_recovery", "fin_sap"}
    eod = specs["fin_eod"]["expected"]
    assert ["FIN_EOD/LoadGL", "FIN_EOD/AggregateDaily"] in eod["order_pairs"]
    assert {"cron": "0 18 * * 1,2,3,4,5", "time_zone": "America/New_York"} in eod["schedules"]
    assert eod["pools"] == ["glslots", "ledgerlock"] and eod["retries"] == {"FIN_EOD/LoadGL": 2}
    assert any(c["text"].startswith("%%DATA_ROOT/bin/load_gl.sh") for c in eod["commands"])
    rep = specs["fin_reporting"]
    ids = [a["id"] for a in rep["accounting"]]
    assert "job:FIN_REPORTING/PublishReport" in ids and "cond:FIN_EOD_COMPLETE" in ids and "on:FIN_REPORTING/PublishReport#3" in ids
    assert [w["condition"] for w in rep["external_waits"]] == ["FIN_EOD_COMPLETE", "MARKET_DATA_READY"]
    pub = next(j for j in rep["jobs"] if j["name"] == "PublishReport")
    assert pub["converter"]["status"] == "stub" and "%%RUNCOUNT" in pub["commands"][0]
    md = render_spec_md(rep)
    assert "## Objects the header docstring must account for" in md and "/apps/risk/publish.sh" in md
    assert estate["units"]["fin_reporting"]["jobs"] == 3


def test_spec_never_carries_secret_values(tmp_path):
    src = {"F": {"Type": "Folder", "J": {"Type": "Job:Database:EmbeddedQuery", "ConnectionProfile": "DB1", "Query": "select 1"}},
           "DB1": {"Type": "ConnectionProfile:Database:PostgreSQL", "Host": "db", "User": "u", "Password": "s3cr3t-value"}}
    p = tmp_path / "x.json"
    p.write_text(json.dumps(src), encoding="utf-8")
    specs, _ = build_specs(load([str(p)]))
    text = json.dumps(specs) + render_spec_md(specs["f"])
    assert "s3cr3t-value" not in text


def test_variable_references_normalise_equal():
    assert norm_command("/apps/publish.sh %%\\REPORT_BUCKET   %%RUNCOUNT") == norm_command("/apps/publish.sh {x} {runcount}")
    assert norm_command("load.sh --date %%$ODATE") == norm_command("load.sh --date {ds_nodash}")


def test_header_parser_reads_ids_with_colons():
    doc = "job:F/J: replaced by `f__j` (see `other`); detail\non:F/J#1: dropped: no mail here\njob:F/K: merged into `f__j` reimplemented"
    a = acc.parse_accounting(doc, ["job:F/J", "on:F/J#1", "job:F/K"])
    assert a["job:F/J"]["verb"] == "replaced by" and a["job:F/J"]["assets"] == ["f__j"]
    assert a["on:F/J#1"]["verb"] == "dropped"
    assert a["job:F/K"]["reimplemented"]


def test_prompt_names_the_gates_and_the_objects():
    specs, _ = _specs()
    text = render_prompt(specs["fin_eod"], "rw", "rw", converter_dir="conv")
    for s in ("dagster-expert", "dagster-community-components", "component-wishlist-open.md", "CTM-CAVEAT", "`0 18 * * 1,2,3,4,5` America/New_York",
              "`glslots`", "job:FIN_EOD/LoadGL", "reference draft"):
        assert s in text, s


def test_cheap_gates_reject_the_converters_stub(tmp_path):
    specs, _ = _specs()
    proj = convert_to(tmp_path / "conv", JSON, extra=("--timezone", "America/New_York"))
    ctx = acc.Ctx(specs["fin_reporting"], proj, sys.executable, "ctm_migrated")
    assert not acc.g_stubs(ctx)["passed"]
    comp = acc.g_complete(ctx)
    assert not comp["passed"] and "job:FIN_REPORTING/PublishReport" in comp["detail"]


def test_record_advances_on_pass_and_keeps_converter_work_on_fail():
    spec = {"manifest_units": ["job:F/A", "job:F/B", "folder:F"]}
    m = {"units": [{"id": "job:F/A", "state": "complete"}, {"id": "job:F/B", "state": "pending"}, {"id": "folder:F", "state": "complete"}, {"id": "job:G/X", "state": "pending"}]}
    bad = [acc.gate("no_stub_left", False, "stub")]
    assert acc.record(m, spec, bad) == {"advanced": 0, "deferred": 1, "kept_converter": 2}
    assert m["units"][0]["state"] == "complete" and "rewrite_attempt" in m["units"][0] and m["units"][1]["state"] == "deferred"
    good = [acc.gate("definitions_load", True, "ok")]
    assert acc.record(m, spec, good)["advanced"] == 3
    assert all(u["state"] == "complete" and u["route"] == "rewrite" for u in m["units"][:3]) and m["units"][3]["state"] == "pending"


def test_accept_end_to_end_on_a_rewritten_folder(tmp_path, monkeypatch):
    """The CLI route: convert, analyze, prompt, replace FIN_REPORTING with the hand-written rewrite, accept with --manifest."""
    monkeypatch.chdir(tmp_path)
    r = CliRunner()
    proj = convert_to(tmp_path / "proj", JSON, extra=("--timezone", "America/New_York"))
    res = r.invoke(main, ["analyze", str(JSON), "--timezone", "America/New_York", "--manifest", str(proj / "migration_manifest.json")])
    assert res.exit_code == 0, res.output
    res = r.invoke(main, ["prompt", "rewrite", "--project", "proj", "--package", "ctm_migrated", "--converter-dir", "proj"])
    assert res.exit_code == 0 and Path("rewrite/fin_reporting.prompt.md").exists()
    shutil.rmtree(proj / "src" / "ctm_migrated" / "defs" / "fin_reporting")
    shutil.copytree(REWRITE, proj / "src" / "ctm_migrated" / "defs" / "fin_reporting")
    monkeypatch.setenv("CTM_DRY_RUN", "1")
    monkeypatch.setenv("CTM_SPARK_MASTER", "local[1]")
    res = r.invoke(main, ["accept", "rewrite/fin_reporting.spec.json", "--project", str(proj), "--manifest", str(proj / "migration_manifest.json"), "--run-commands"])
    assert res.exit_code == 0, res.output
    gates = json.loads(Path("rewrite/fin_reporting.gates.json").read_text(encoding="utf-8"))
    assert {g["gate"]: g["passed"] for g in gates} == dict.fromkeys(
        ["definitions_load", "matches_spec", "commands_preserved", "completeness", "materialize", "no_stub_left", "no_secret_values", "no_invented_apis"], True)
    assert "materialized 3 of 3" in next(g["detail"] for g in gates if g["gate"] == "materialize")
    units = {u["id"]: u for u in json.loads((proj / "migration_manifest.json").read_text(encoding="utf-8"))["units"]}
    assert units["job:FIN_REPORTING/PublishReport"]["state"] == "complete" and units["job:FIN_REPORTING/PublishReport"]["route"] == "rewrite"
    assert units["job:FIN_EOD/LoadGL"].get("route", "converter") == "converter"
