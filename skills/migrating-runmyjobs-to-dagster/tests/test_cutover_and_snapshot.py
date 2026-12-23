import json
import re
from pathlib import Path

from click.testing import CliRunner

from runmyjobs_to_dagster import manifest as mf
from runmyjobs_to_dagster import snapshot
from runmyjobs_to_dagster.cli import main
from runmyjobs_to_dagster.convert import convert, write_project
from runmyjobs_to_dagster.cutover import env_names, render_cutover, render_env_example, render_resource_table
from runmyjobs_to_dagster.extract_car import load_car
from runmyjobs_to_dagster.loader import load_model

FIX = Path(__file__).parent / "fixtures"
SNAP = Path(__file__).parent.parent / "reference" / "verdict-snapshot.json"


def _project(tmp_path, model):
    r = convert(model, output="components", pkg="p")
    write_project(r, tmp_path, "p")
    m = mf.build_manifest(r)
    mf.save(m, tmp_path / "migration_manifest.json")
    return m


def test_env_example_has_names_and_no_values(tmp_path):
    model = load_model(FIX / "linear_chain.yaml")
    _project(tmp_path, model)
    names = env_names(tmp_path, model)
    assert any(n.startswith("RMJ_CONN_") for n in names)
    text = render_env_example(names)
    assert all(re.fullmatch(r"(#.*|[A-Z][A-Z0-9_]*=|)", ln) for ln in text.splitlines())   # names only, nothing after "="
    assert "RMJ_CONN_" in render_resource_table(names)
    assert not any(n.startswith(("SMTP_", "DBT_CLOUD_")) for n in names)     # the fixed helper library does not count as use


def test_cutover_one_checklist_per_chain_and_never_acts(tmp_path):
    model = load_model(FIX / "linear_chain.yaml")
    m = _project(tmp_path, model)
    files = render_cutover(model, m, env_names(tmp_path, model))
    assert "cutover-index.md" in files and "cutover-fin_nightly.md" in files
    text = files["cutover-fin_nightly.md"]
    assert "explicit approval" in text and "Rollback" in text
    assert "Dagster+" not in text and "dg plus" not in text


def test_cutover_lists_a_stub_as_a_blocker(tmp_path):
    model = load_model(FIX / "linear_chain.yaml")
    m = _project(tmp_path, model)
    m["units"][0]["caveat"] = "stub"
    text = render_cutover(model, m, [])["cutover-fin_nightly.md"]
    assert "RMJ-CAVEAT until ported" in text


def test_snapshot_matches_committed():
    text, ok = snapshot.check(FIX, SNAP)
    assert ok, text


def test_snapshot_check_flags_a_worse_result():
    old = {"x/chain/A": {"classification": "MECH", "caveat": "", "artifact": "a"}}
    worse = {"x/chain/A": {"classification": "MECH", "caveat": "stub", "artifact": "a"}}
    assert snapshot.compare(old, worse)["regressions"]
    assert snapshot.compare(old, {})["not measured"]
    assert not snapshot.compare(old, old)["regressions"]


def test_snapshot_check_command_exits_1_on_regression(tmp_path):
    snap = json.loads(SNAP.read_text(encoding="utf-8"))
    key = next(k for k, v in snap["units"].items() if v["caveat"] == "")
    snap["units"][key]["caveat"] = ""
    snap["units"][key]["classification"] = "MECH"
    # pretend the snapshot was better than reality by dropping a unit's stub state: make one real stub look clean
    stub = next((k for k, v in snap["units"].items() if v["caveat"] == "stub"), None)
    if stub:
        snap["units"][stub]["caveat"] = ""
        snap["units"][stub]["classification"] = "MECH"
    else:
        snap["units"][key]["classification"] = "MECH"
        snap["units"]["gone/chain/X"] = {"classification": "MECH", "caveat": "", "artifact": "x"}
    p = tmp_path / "s.json"
    p.write_text(json.dumps(snap), encoding="utf-8")
    res = CliRunner().invoke(main, ["snapshot", "check", "--snapshot", str(p)])
    assert res.exit_code == 1


def test_chain_and_process_units_carry_a_component_coverage_score():
    from runmyjobs_to_dagster.manifest import build_manifest, render_report
    man = build_manifest(convert(load_model(FIX / "linear_chain.yaml"), output="components"))
    scored = [u for u in man["units"] if u.get("coverage")]
    assert scored and all(u["kind"] in ("chain", "process_definition") for u in scored)
    for u in scored:
        c = u["coverage"]
        assert c["component"] + c["python"] + c["stub"] == c["calls"]
    assert "## Component coverage per chain" in render_report(man)
    py = build_manifest(convert(load_model(FIX / "linear_chain.yaml"), output="python"))
    py_comp = {u["source"]: u["coverage"]["component"] for u in py["units"] if u.get("coverage") and u["coverage"]["component"]}
    assert py_comp == {"FIN_MIXED_RETRY": 1}           # python output: only the call with a run_window is a registry component (so the window is enforced)
