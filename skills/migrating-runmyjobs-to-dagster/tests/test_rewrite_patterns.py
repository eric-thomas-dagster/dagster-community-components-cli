"""Every runnable example in reference/rewrite-patterns/ loads and runs on the installed Dagster, and does what its .md says (the RedwoodScript patterns, read from
Redwood Software's public exports in tests/fixtures/redwood_public)."""
import json
import runpy
from pathlib import Path

import dagster as dg
import pytest

from runmyjobs_to_dagster.extract_car import load_car
from runmyjobs_to_dagster.rewrite import redwoodscript

PAT = Path(__file__).parents[1] / "reference" / "rewrite-patterns"
PUB = Path(__file__).parent / "fixtures" / "redwood_public"


def _defs(name: str) -> dg.Definitions:
    return runpy.run_path(str(PAT / f"{name}.py"))["defs"]


def _assets(defs):
    return [a for a in defs.assets if isinstance(a, dg.AssetsDefinition)]


def test_every_pattern_has_a_page_and_every_page_is_in_the_index():
    idx = json.loads((PAT / "index.json").read_text(encoding="utf-8"))
    ids = {p[0] for p in redwoodscript.PATTERNS} | {"plain"}
    assert {e["pattern"] for e in idx["patterns"]} == ids
    for e in idx["patterns"]:
        assert (PAT / e["page"]).exists(), e
        if e.get("example"):
            assert (PAT / e["example"]).exists(), e


def test_every_redwoodscript_in_the_public_exports_matches_a_pattern():
    seen = set()
    for repo in sorted(p for p in PUB.iterdir() if p.is_dir()):
        m, _ = load_car(repo)
        for p in m.processes.values():
            if p.type.lower() == "redwoodscript":
                found = redwoodscript.detect(p.command)
                assert found, p.name
                seen |= {f["pattern"] for f in found}
    assert seen == {p[0] for p in redwoodscript.PATTERNS} | {"plain"}       # the samples exercise every pattern


def test_submit_and_wait_is_lineage_and_the_parameter_is_config():
    defs = _defs("submit_and_wait")
    job = defs.resolve_job_def("scriptingintro_submitjobandwait")
    g = defs.resolve_asset_graph()
    assert dg.AssetKey("system_sleep") in g.get(dg.AssetKey("submit_job_and_wait")).parent_keys
    r = job.execute_in_process(run_config={"ops": {"system_sleep": {"config": {"milliseconds": 1}}}})
    assert r.success


def test_submit_without_waiting_runs_in_its_own_run_on_the_queue_pool():
    defs = _defs("submit")
    g = defs.resolve_asset_graph()
    node = g.get(dg.AssetKey("system_sleep"))
    assert node.automation_condition is not None and dg.AssetKey("submit_job") in node.parent_keys
    assert dg.materialize([a for a in _assets(defs) if dg.AssetKey("submit_job") in a.keys]).success
    s = defs.resolve_sensor_def("an_hour_after_submit_job")
    with dg.instance_for_test() as inst:
        assert isinstance(s.evaluate_tick(dg.build_sensor_context(instance=inst)).skip_message, str)       # nothing submitted yet
        dg.materialize([a for a in _assets(defs) if dg.AssetKey("submit_job") in a.keys], instance=inst)
        res = s.evaluate_tick(dg.build_sensor_context(instance=inst))
        assert not res.run_requests and "due at" in res.skip_message                                        # not before the hour


def test_wait_for_children_fans_out_and_collects():
    defs = _defs("wait_for_children")
    r = dg.materialize(_assets(defs), run_config={"ops": {"resilient_process": {"ops": {"iterations": {"config": {"iterations": 4}}}}}})
    assert r.success
    assert r.output_for_node("resilient_process.all_children_done") == 4
    assert len([e for e in r.all_events if e.is_step_success and "sleep_once" in (e.step_key or "")]) == 4


def test_output_parameter_is_metadata_read_back_by_the_next_run_and_a_value_for_downstream():
    defs = _defs("output_parameters")
    with dg.instance_for_test() as inst:
        for _ in range(2):
            assert dg.materialize(_assets(defs), instance=inst).success
        ev = inst.get_latest_materialization_event(dg.AssetKey("resilient_process_track"))
        assert ev.asset_materialization.metadata["RanIterations"].value == 3


def test_locks_are_a_pool_and_a_per_run_executor_limit():
    defs = _defs("locks")
    job = defs.resolve_job_def("scriptingparttwo_temporarycountedlock")
    assert job.executor_def.name == "multiprocess"
    pools = {o.pool for a in _assets(defs) for o in a.node_def.iterate_op_defs() if o.pool}
    assert pools == {"sleep_lock"}
    assert dg.materialize(_assets(defs)).success


def test_table_loop_runs_one_partition_per_row_with_that_rows_columns():
    defs = _defs("table_loop")
    a = _assets(defs)
    r = dg.materialize(a, partition_key="3")
    mat = r.asset_materializations_for_node("sap_abaprun")[0]
    assert mat.partition == "3" and mat.metadata["jobname"].value == "demo2" and mat.metadata["abap"].value == "RSUSR000"
    assert rows_in_export() == runpy.run_path(str(PAT / "table_loop.py"))["SAP_JOBS"]          # the example holds the export's rows, not invented ones


def rows_in_export():
    m, _ = load_car(PUB / "howto-webinar-scripting-introduction")
    return {r["key"]: {k: v for k, v in r.items() if k != "key"} for r in m.tables["ScriptingIntro_LoopOverSAPJobs"]}


def test_job_history_reads_the_instance_run_records():
    defs = _defs("job_history")
    with dg.instance_for_test() as inst:
        dg.materialize(_assets(defs), instance=inst, selection="some_work")
        r = dg.materialize(_assets(defs), instance=inst, selection="run_history_report")
        md = r.asset_materializations_for_node("run_history_report")[0].metadata
        assert md["runs"].value >= 2 and md["status_success"].value >= 1


@pytest.mark.parametrize("pattern", ["submit_and_wait", "submit", "wait_for_children", "output_parameters", "locks", "table_loop", "job_history"])
def test_each_example_loads_as_definitions(pattern):
    defs = _defs(pattern)
    defs.resolve_asset_graph()
    assert defs.resolve_all_job_defs()
