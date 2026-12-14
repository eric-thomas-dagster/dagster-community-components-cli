"""Rewrite route, spec version 2: the facts the converter learned since the route was written reach the spec, the prompt and the gates (partitions, owners,
events, tolerated failures, expression parameters, reports, RedwoodScript patterns), and analyze --unit still writes the estate view."""
from pathlib import Path

from click.testing import CliRunner

from runmyjobs_to_dagster.cli import main
from runmyjobs_to_dagster.extract_car import load_car
from runmyjobs_to_dagster.loader import load_model
from runmyjobs_to_dagster.model import Call, Chain, Model, Param, ProcessDef, Step
from runmyjobs_to_dagster.rewrite.accept import _cron_kind, _partition_problems
from runmyjobs_to_dagster.rewrite.prompt import render_unit
from runmyjobs_to_dagster.rewrite.spec import SPEC_VERSION, build_specs, render_spec_md

PUB = Path(__file__).parent / "fixtures" / "redwood_public"


def _model() -> Model:
    m = Model()
    m.processes["PULL"] = ProcessDef(name="PULL", type="os", command="echo pull", parameters=[Param("RUN_DATE", default="=Time.now('yyyyMMdd')")],
                                     owners=["team:finance"], raise_events=[{"event": "PULL_DONE", "on": "Completed"}])
    m.processes["LOAD"] = ProcessDef(name="LOAD", type="os", command="echo load", report_query="")
    m.chains["CH"] = Chain(name="CH", owners=["data@example.com"], steps=[
        Step("s1", [Call("pull", "PULL")]),
        Step("s2", [Call("load", "LOAD")], status_handlers=[{"status": "Error", "action": "mark_completed"}])],
        partitions={"type": "daily", "start": "2025-01-01", "param": "run_date"}, run_window="01:00-05:00 UTC",
        run_window_exclude_dates=["2025-12-25"], on_window_closed="skip_downstream")
    return m


def test_spec_carries_the_new_facts_and_accounts_for_them():
    specs, _, _ = build_specs(_model())
    s = specs["CH"]
    assert s["version"] == SPEC_VERSION == 2
    assert s["partitions"] == {"type": "daily", "start": "2025-01-01", "param": "run_date"}
    assert s["expected"]["partitions"] == {"type": "daily", "values": [], "start": "2025-01-01"}
    assert s["owners"] == ["data@example.com", "team:finance"] == s["expected"]["owners"]
    assert s["raise_events"] == [{"where": "CH/pull", "event": "PULL_DONE", "on": "Completed"}]
    assert s["tolerated_failures"] == ["CH/load"]
    assert s["expression_parameters"] == [{"call": "CH/pull", "parameters": ["RUN_DATE"]}]
    assert s["window_rules"] == {"run_window_exclude_dates": ["2025-12-25"], "on_window_closed": "skip_downstream"}
    kinds = {a["kind"] for a in s["accounting"]}
    assert {"partitions", "owners", "raise_event", "tolerated_failure", "expression_parameter", "run_window"} <= kinds
    md = render_spec_md(s)
    assert "## Partitions, owners, run-window rules" in md and "raises event `PULL_DONE`" in md and "WARN asset check named `tolerated_failure`" in md
    assert "hold RunMyJobs expressions evaluated at run time" in md


def test_redwoodscript_calls_list_their_patterns_and_the_definitions_they_look_up():
    m, _ = load_car(PUB / "howto-webinar-scripting-part2")
    specs, _, _ = build_specs(m)
    rs = specs["ScripingPartTwo_TemporaryCountedLock"]["redwoodscript"][0]
    assert [p["pattern"] for p in rs["patterns"]] == ["submit", "wait_for_children", "lock"]
    assert rs["looks_up_definitions"] == [{"name": "System_Sleep", "in_export": False, "builtin": True}]
    md = render_spec_md(specs["ScripingPartTwo_TemporaryCountedLock"])
    assert "reference/rewrite-patterns/locks.md" in md and "a RunMyJobs built-in the converter maps" in md


def test_report_definitions_reach_the_spec():
    m, _ = load_car(PUB / "useful-reports")
    specs, _, _ = build_specs(m)
    s = specs["Audit_UserLastLoginTimes"]
    assert s["reports"] and s["reports"][0]["query"] and any(a["kind"] == "report" for a in s["accounting"])
    assert "job-history.md" in render_spec_md(s)


def test_prompt_ports_redwoodscript_and_names_partitions_and_owners():
    specs, _, _ = build_specs(_model())
    s = specs["CH"]
    p = render_unit(s, render_spec_md(s))
    assert "RedwoodScript is ported, not stubbed" in p and "Partitions stay partitions" in p and "A tolerated failure stays visible" in p
    assert "carries the spec's partitions\n   (daily)" in p and "owners\n   (data@example.com, team:finance)" in p


def test_partition_gate_compares_type_start_and_static_keys():
    assert [_cron_kind(c) for c in ("0 0 * * *", "0 * * * *", "0 0 * * 0", "0 0 1 * *")] == ["daily", "hourly", "weekly", "monthly"]
    assets = {"a": {"partitions": {"class": "DailyPartitionsDefinition", "cron": "0 0 * * *", "start": "2025-01-01", "keys": []}},
              "b": {"partitions": None},
              "c": {"partitions": {"class": "StaticPartitionsDefinition", "cron": None, "start": "", "keys": ["x", "y"]}}}
    assert _partition_problems({"type": "daily", "start": "2025-01-01", "values": []}, ["a"], assets) == []
    assert "not partitioned" in _partition_problems({"type": "daily", "start": "2025-01-01", "values": []}, ["b"], assets)[0]
    assert "start" in _partition_problems({"type": "daily", "start": "2024-06-01", "values": []}, ["a"], assets)[0]
    assert "hourly" in _partition_problems({"type": "hourly", "start": "", "values": []}, ["a"], assets)[0]
    assert _partition_problems({"type": "static", "start": "", "values": ["y", "x"]}, ["c"], assets) == []
    assert "static keys" in _partition_problems({"type": "static", "start": "", "values": ["x"]}, ["c"], assets)[0]
    assert _partition_problems(None, ["b"], assets) == []


def test_analyze_one_unit_still_writes_the_estate_and_its_prompt(tmp_path):
    (tmp_path / "m.yaml").write_text(Path(__file__).parent.joinpath("fixtures", "linear_chain.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    units = sorted(build_specs(load_model(tmp_path / "m.yaml"))[0])
    assert len(units) > 1                                        # one unit chosen of several: the estate still names the others
    r = CliRunner().invoke(main, ["analyze", str(tmp_path / "m.yaml"), "--out-dir", str(tmp_path / "rw"), "--unit", units[0]])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "rw" / "ESTATE.md").exists()
    r = CliRunner().invoke(main, ["prompt", str(tmp_path / "rw")])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "rw" / "ESTATE.prompt.md").exists()
