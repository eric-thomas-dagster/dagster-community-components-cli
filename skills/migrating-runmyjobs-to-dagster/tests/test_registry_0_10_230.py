"""Registry 0.10.230, adopted and proved by runs in generated projects:
A  on_window_closed: continue -- a closed run window does no work but materializes (marked skipped), so the steps after it run, as in RunMyJobs;
   the hand-written model can ask for skip_downstream.
C  freshness_max_lag_minutes on the SQL, email, SAP, wait and dbt Cloud components: a scheduled chain ending in a SQL step gets the policy.
D  failure_check: warn -- the component's own `tolerated_failure` check (tests/test_operations.py runs it in both chain forms).
B  the automation applicator in a multi-document defs.yaml (tests/test_idiomatic.py runs the event-wait project with it beside the catalog)."""
import pytest
from test_registry_0_10_227 import _docs, _project, _run_in_project

from runmyjobs_to_dagster.convert import convert
from runmyjobs_to_dagster.loader import ModelError, load_model
from runmyjobs_to_dagster.model import Call, Chain, Model, ProcessDef, Schedule, Step

# what each asset recorded in the run: "skipped" (a closed window), "ran", and nothing for an asset that was not materialized at all
OUTCOME = ("r = job.execute_in_process(raise_on_error=False)\n"
           "md = {'/'.join(e.asset_key.path): e.event_specific_data.materialization.metadata for e in r.get_asset_materialization_events()}\n"
           "print('OUT', r.success, {k: ('skipped' if getattr(v.get('skipped'), 'value', False) else 'ran') for k, v in sorted(md.items())})\n")
MONDAY, TUESDAY = "2026-12-14T10:00:00", "2026-12-15T10:00:00"


def _window_model(on_window_closed: str = "") -> Model:
    """Chain C: `monday_only` (a Monday time window) then `after`. RunMyJobs skips the windowed call on other days and runs `after` anyway."""
    m = Model()
    m.processes["MON"] = ProcessDef(name="MON", type="os", command="echo monday", run_window="00:00-24:00 UTC mon", on_window_closed=on_window_closed)
    m.processes["AFTER"] = ProcessDef(name="AFTER", type="os", command="echo after")
    m.chains["C"] = Chain(name="C", steps=[Step("s1", [Call("monday_only", "MON")]), Step("s2", [Call("after", "AFTER")])])
    return m


# ---- A: a closed window lets the chain go on ---------------------------------------------------------------------------------------------------------------

def test_every_windowed_component_continues_past_a_closed_window():
    r = convert(_window_model(), output="components", chains="assets")
    shell = next(d["attributes"] for d in _docs(r, "ShellCommandAssetComponent") if d["attributes"]["asset_name"] == "c__monday_only")
    assert shell["on_window_closed"] == "continue"
    assert all("on_window_closed" not in d["attributes"] for d in _docs(r, "ShellCommandAssetComponent") if d["attributes"]["asset_name"] == "c__after")
    assert not any("skips the assets that depend on it" in n for i in r.items for n in i.notes)


@pytest.mark.parametrize("output", ["components", "python"])
def test_on_a_closed_day_the_windowed_step_is_skipped_and_the_next_step_still_runs(tmp_path, output):
    proj = _project(tmp_path, _window_model(), output, chains="assets")
    assert _run_in_project(proj, OUTCOME, now=TUESDAY) == ["True {'c__after': 'ran', 'c__monday_only': 'skipped'}"]
    assert _run_in_project(proj, OUTCOME, now=MONDAY) == ["True {'c__after': 'ran', 'c__monday_only': 'ran'}"]


def test_the_model_can_ask_for_skip_downstream(tmp_path):
    proj = _project(tmp_path, _window_model("skip_downstream"), "components", chains="assets")
    assert _run_in_project(proj, OUTCOME, now=TUESDAY) == ["True {}"]          # nothing materialized: the step after it is skipped too


def test_a_windowed_task_chain_continues_too(tmp_path):
    m = _window_model()
    m.processes["MON"].run_window = ""
    m.chains["C"].run_window = "00:00-24:00 UTC mon"                          # a whole-chain window: one task chain asset
    r = convert(m, output="components", chains="task")
    assert _docs(r, "TaskChainAssetComponent")[0]["attributes"]["on_window_closed"] == "continue"
    proj = _project(tmp_path, m, "components", chains="task")
    assert _run_in_project(proj, OUTCOME, now=TUESDAY) == ["True {'c': 'skipped'}"]


def test_on_window_closed_is_checked_when_the_model_loads(tmp_path):
    (tmp_path / "m.yaml").write_text("process_definitions:\n- {name: P, type: os, command: echo, run_window: '00:00-24:00 UTC', on_window_closed: skip}\n", encoding="utf-8")
    with pytest.raises(ModelError, match="on_window_closed"):
        load_model(tmp_path / "m.yaml")


# ---- C: freshness on any terminal component ----------------------------------------------------------------------------------------------------------------

def _sql_tail_model() -> Model:
    m = Model()
    m.processes["A"] = ProcessDef(name="A", type="os", command="echo a")
    m.processes["LOAD"] = ProcessDef(name="LOAD", type="sql", command="select 1", connection="warehouse")
    m.chains["C"] = Chain(name="C", steps=[Step("s1", [Call("a", "A")]), Step("s2", [Call("load", "LOAD")])])
    m.schedules.append(Schedule(name="nightly", target="C", elements=[{"kind": "daily", "at": "22:00"}], time_zone="UTC"))
    return m


def test_a_scheduled_chain_ending_in_a_sql_step_gets_a_freshness_policy(tmp_path):
    r = convert(_sql_tail_model(), output="components", chains="assets")
    sql = _docs(r, "SqlAssetComponent")[0]["attributes"]
    assert sql["freshness_max_lag_minutes"] == 1440 + 360
    assert not any("no freshness policy" in n for i in r.items for n in i.notes)
    proj = _project(tmp_path, _sql_tail_model(), "components", chains="assets")
    out = _run_in_project(proj, "s = {'/'.join(x.key.path): x for x in defs.resolve_all_asset_specs()}\n"
                                "print('OUT', s['c__load'].freshness_policy.fail_window.to_timedelta().total_seconds() / 60, s['c__a'].freshness_policy)\n",
                          {"RMJ_CONN_WAREHOUSE": "sqlite://"})
    assert out == ["1800.0 None"]
