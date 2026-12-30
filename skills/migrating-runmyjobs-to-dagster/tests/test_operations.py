"""What an operator sees after cut-over: WARN checks for tolerated failures, freshness policies from the schedule, run metadata on every
materialization, owners and code versions."""
import pytest
import yaml
from test_idiomatic import _docs, _project, _run

from runmyjobs_to_dagster.convert import convert
from runmyjobs_to_dagster.cron import max_gap_minutes
from runmyjobs_to_dagster.loader import ModelError, load_model
from runmyjobs_to_dagster.model import Call, Chain, Model, ProcessDef, Schedule, Step


def _ops_model(*, tolerate: bool = True, owners=("team:finance",)) -> Model:
    """Chain OPS: `flaky` (exits 1; RunMyJobs marks it completed on error) then `report`; scheduled daily at 22:00."""
    m = Model()
    m.processes["FLAKY"] = ProcessDef(name="FLAKY", type="os", command="exit 1")
    m.processes["REPORT"] = ProcessDef(name="REPORT", type="os", command="echo done", owners=["ops@example.com"])
    st = Step("s1", [Call("flaky", "FLAKY")])
    if tolerate:
        st.status_handlers.append({"status": "Error", "action": "mark_completed"})
    m.chains["OPS"] = Chain(name="OPS", steps=[st, Step("s2", [Call("report", "REPORT")])], owners=list(owners))
    m.schedules.append(Schedule(name="ops_nightly", target="OPS", elements=[{"kind": "daily", "at": "22:00"}], time_zone="Europe/London"))
    return m


# ---- cron gaps ---------------------------------------------------------------------------------------------------------------------------------------

def test_the_longest_gap_between_ticks():
    assert max_gap_minutes([("30 22 * * *", None)]) == 1440
    assert max_gap_minutes([("0 6 * * 1-5", None)]) == 3 * 1440                     # Friday to Monday
    assert max_gap_minutes([("0 23 28-31 * *", "last_day_of_month")]) == 31 * 1440  # once a month on the last day
    assert max_gap_minutes([("0 6 * * 1-5", "business_day")], holidays=True) == 4 * 1440
    assert max_gap_minutes([("0 6 * * MON", None)]) is None                          # not a form the converter writes: no policy


# ---- freshness ---------------------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("chains", ["task", "assets"])
def test_the_scheduled_pipelines_terminal_asset_gets_a_freshness_policy(chains):
    r = convert(_ops_model(), output="components", chains=chains)
    shells = {d["attributes"].get("asset_name") or d["attributes"].get("asset_key"): d["attributes"]
              for t in ("ShellCommandAssetComponent", "TaskChainAssetComponent") for d in _docs(r, t)}
    terminal = "ops" if chains == "task" else "ops__report"
    assert shells[terminal]["freshness_max_lag_minutes"] == 1440 + 360               # a day plus a quarter of it
    assert all("freshness_max_lag_minutes" not in a for k, a in shells.items() if k != terminal)
    assert any("freshness policy" in n for i in r.items for n in i.notes)


def test_python_output_writes_a_time_window_policy(tmp_path):
    proj = _project(tmp_path, _ops_model(), "python")
    out = _run(proj, "s = {'/'.join(x.key.path): x for x in defs.resolve_all_asset_specs()}\n"
                     "print('OUT', s['ops__report'].freshness_policy.fail_window.to_timedelta().total_seconds() / 60, s['ops__flaky'].freshness_policy)\n")
    assert out == ["1800.0 None"]


def test_an_unscheduled_or_end_dated_pipeline_gets_no_policy():
    m = _ops_model()
    m.schedules[0].end = "2099-12-31"
    assert "freshness" not in "".join(convert(m, output="components").files.values())
    m.schedules.clear()
    assert "freshness" not in "".join(convert(m, output="components").files.values())


# ---- owners and code versions -------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("output", ["components", "python"])
def test_owners_and_code_versions_land_on_the_assets(tmp_path, output):
    proj = _project(tmp_path, _ops_model(), output, chains="assets")
    out = _run(proj, "s = {'/'.join(x.key.path): x for x in defs.resolve_all_asset_specs()}\n"
                     "print('OUT', s['ops__flaky'].owners, s['ops__report'].owners, len(s['ops__flaky'].code_version or ''),"
                     " s['ops__flaky'].code_version != s['ops__report'].code_version)\n")
    assert out == ["['team:finance'] ['ops@example.com'] 13 True"]              # a process's own owners win over its chain's


def test_the_code_version_changes_with_the_command():
    def version(cmd):
        m = _ops_model()
        m.processes["REPORT"].command = cmd
        r = convert(m, output="components", chains="assets")
        doc = next(d for d in _docs(r, "ShellCommandAssetComponent") if d["attributes"]["asset_name"] == "ops__report")
        return doc["post_processing"]["assets"][0]["attributes"]["code_version"]
    assert version("echo done") == version("echo done") != version("echo changed")
    # never number-like: Dagster reads YAML text such as 786217057122 or 78621705e122 as a number, and the asset then does not load
    assert all(version(f"echo {i}")[0].isalpha() for i in range(60))


def test_owners_must_be_a_team_or_an_email(tmp_path):
    from pathlib import Path
    d = yaml.safe_load((Path(__file__).parent / "fixtures" / "linear_chain.yaml").read_text(encoding="utf-8"))
    d["chains"][0]["owners"] = ["finance"]
    bad = tmp_path / "m.yaml"
    bad.write_text(yaml.safe_dump(d), encoding="utf-8")
    with pytest.raises(ModelError, match="owners entries"):
        load_model(bad)


# ---- tolerated failures and run metadata --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("output,chains", [("components", "task"), ("components", "assets"), ("python", "assets")])
def test_a_failure_runmyjobs_marks_completed_carries_on_and_fails_a_warn_check(tmp_path, output, chains):
    proj = _project(tmp_path, _ops_model(), output, chains=chains)
    asset = "ops" if chains == "task" else "ops__flaky"
    out = _run(proj, "r = job.execute_in_process(raise_on_error=False)\n"
                     "ev = [e.event_specific_data for e in r.all_events if e.event_type_value == 'ASSET_CHECK_EVALUATION']\n"
                     "print('OUT', r.success, [('/'.join(e.asset_check_key.asset_key.path), e.asset_check_key.name, e.passed, e.severity.value) for e in ev])\n")
    assert out == [f"True [('{asset}', 'tolerated_failure', False, 'WARN')]"]


def test_no_check_without_a_tolerated_failure():
    r = convert(_ops_model(tolerate=False), output="components", chains="assets")
    assert "rmj_tolerated_failure_check(" not in "".join(r.files.values()) + r.code
    assert "failure_check" not in "".join(r.files.values())


@pytest.mark.parametrize("chains", ["task", "assets"])
def test_components_output_needs_no_python_for_the_check(chains):
    """failure_check: warn on the component (0.10.230) replaces the generated check, so the chain's defs.yaml is back out of components/."""
    r = convert(_ops_model(), output="components", chains=chains)
    assert "rmj_tolerated_failure_check(" not in "".join(r.files.values())
    assert "defs/ops/defs.yaml" in r.files and not any(k.endswith(".py") and k.startswith("defs/ops/") for k in r.files)
    docs = [d["attributes"] for t in ("ShellCommandAssetComponent", "TaskChainAssetComponent") for d in _docs(r, t)]
    assert [a.get("failure_check") for a in docs if a.get("continue_on_failure") or any(s.get("continue_on_failure") for s in a.get("steps", []))] == ["warn"]


def test_python_output_records_the_run_on_every_materialization(tmp_path):
    proj = _project(tmp_path, _ops_model(), "python")
    out = _run(proj, "r = job.execute_in_process(raise_on_error=False)\n"
                     "md = {'/'.join(e.asset_key.path): e.materialization.metadata for e in r.get_asset_materialization_events()}\n"
                     "print('OUT', sorted(md['ops__report']), md['ops__report']['exit_code'].value, md['ops__flaky']['failed'].value)\n")
    assert out == ["['command', 'duration_seconds', 'exit_code', 'stdout_tail'] 0 True"]
