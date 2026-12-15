"""Registry 0.10.232 asks adopted by the converter: G (mark completed on a SQL, mail, SAP or dbt Cloud component: continue_on_failure +
failure_check: warn, templates #197) and F (a windowed System_Sleep is wait_until_asset with the run-window fields, templates #198)."""
from __future__ import annotations

import dagster as dg
import yaml

from runmyjobs_to_dagster.convert import convert, write_project
from runmyjobs_to_dagster.model import Call, Chain, Model, ProcessDef, Step


def _docs(result, typ: str) -> list[dict]:
    return [yaml.safe_load(d) for v in result.files.values() for d in v.split("\n---\n") if d.startswith(f"type: dagster_community_components.{typ}")]


def _sql_chain(mark_completed: bool) -> Model:
    m = Model()
    m.processes["LOAD"] = ProcessDef(name="LOAD", type="sql", command="select 1", connection="warehouse")
    m.processes["AFTER"] = ProcessDef(name="AFTER", type="os", command="echo after")
    st = Step(name="a", calls=[Call(name="load", process="LOAD")])
    if mark_completed:
        st.status_handlers.append({"status": "Error", "action": "mark_completed"})
    m.chains["CH"] = Chain(name="CH", steps=[st, Step(name="b", calls=[Call(name="after", process="AFTER")])])
    return m


def test_mark_completed_on_a_sql_component_tolerates_the_failure():
    r = convert(_sql_chain(True), output="components", chains="assets")
    sql = _docs(r, "SqlAssetComponent")[0]["attributes"]
    assert sql["continue_on_failure"] is True and sql["failure_check"] == "warn"
    notes = " ".join(n for i in r.items for n in (i.notes if isinstance(i.notes, list) else [i.notes]) if n)
    assert "not applied to a sql step" not in notes


def test_without_mark_completed_nothing_changes():
    sql = _docs(convert(_sql_chain(False), output="components", chains="assets"), "SqlAssetComponent")[0]["attributes"]
    assert "continue_on_failure" not in sql and "failure_check" not in sql


def test_python_output_says_the_generated_sql_step_still_fails():
    r = convert(_sql_chain(True), output="python", chains="assets")
    notes = " ".join(str(i.notes) for i in r.items)
    assert "this generated sql step still fails on error" in notes


def test_a_failing_sql_component_with_mark_completed_materializes_and_warns(tmp_path, monkeypatch):
    import dagster_community_components as dcc
    cls = dcc._load_real_class("SqlAssetComponent")
    attrs = _docs(convert(_sql_chain(True), output="components", chains="assets"), "SqlAssetComponent")[0]["attributes"]
    monkeypatch.setenv(attrs["connection_string_env_var"], f"sqlite:///{(tmp_path / 'w.db').as_posix()}")
    attrs = {**{k: v for k, v in attrs.items() if not (isinstance(v, str) and "{{" in v)}, "sql": "select * from no_such_table", "dry_run": False}
    defs = cls(**{k: v for k, v in attrs.items() if k in cls.model_fields}).build_defs(None)
    result = dg.materialize(list(defs.assets), raise_on_error=False)
    assert result.success
    md = result.asset_materializations_for_node(list(defs.assets)[0].node_def.name)[0].metadata
    assert md["failed"].value is True


def test_windowed_system_sleep_is_wait_until_asset_with_the_window():
    m = Model()
    m.processes["Before"] = ProcessDef(name="Before", type="os", command="echo before")
    m.chains["CH"] = Chain(name="CH", steps=[
        Step(name="a", calls=[Call(name="before", process="Before")]),
        Step(name="b", precondition={"time_window": "System_Week_Monday", "status": "IsOpen", "time_zone": "UTC"},
             calls=[Call(name="pause", process="System_Sleep", params={"Milliseconds": "600000"})]),
    ])
    r = convert(m, output="components", chains="assets")
    (w,) = _docs(r, "WaitUntilAssetComponent")
    a = w["attributes"]
    assert a["condition"] == "delay" and a["delay_seconds"] == 600
    assert a["run_window"].endswith("mon") and a["on_window_closed"] == "continue"
    assert not [d for d in _docs(r, "ShellCommandAssetComponent") if "sleep" in str(d["attributes"].get("command", ""))]


def test_the_windowed_wait_project_loads(tmp_path):
    m = Model()
    m.chains["CH"] = Chain(name="CH", steps=[
        Step(name="b", precondition={"time_window": "System_Week_Monday", "status": "IsOpen", "time_zone": "UTC"},
             calls=[Call(name="pause", process="System_Sleep", params={"Milliseconds": "1000"})]),
    ])
    r = convert(m, output="components", chains="assets")
    proj = tmp_path / "p"
    write_project(r, proj, "demo")
    from runmyjobs_to_dagster.validate import gate4_refusal_reason
    assert gate4_refusal_reason(proj) is None
