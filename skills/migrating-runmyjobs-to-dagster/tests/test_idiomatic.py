"""The output reads like a Dagster project written by hand: no no-op assets, events as external assets with declarative automation, one folder
per pipeline, Pipes for scripts, EnvVar resources for SQL, opt-in run-date partitions and key paths, and the full source in asset metadata."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from runmyjobs_to_dagster.convert import CONVERTED, REVIEW, convert, write_project
from runmyjobs_to_dagster.extract_car import load_car
from runmyjobs_to_dagster.loader import ModelError, load_model
from runmyjobs_to_dagster.model import Call, Chain, Model, ProcessDef, Schedule, Step

FIX = Path(__file__).parent / "fixtures"


def _docs(result, typ: str) -> list[dict]:
    return [yaml.safe_load(d) for k, v in result.files.items() if k.endswith("defs.yaml") for d in v.split("\n---\n") if d.split("\n", 1)[0].endswith(f".{typ}")]


def _run(project: Path, script: str, env: dict | None = None) -> list[str]:
    """Load the generated project through its own definitions.py (so the automation rules apply) and run `script` (it sees `defs` and `job`)."""
    pre = ("import warnings, sys, importlib; warnings.filterwarnings('ignore'); sys.path.insert(0, 'src')\n"
           "import dagster as dg\nfrom pathlib import Path\n"
           "pkg = next(p for p in Path('src').iterdir() if (p / 'defs').is_dir())\n"
           "d = importlib.import_module(pkg.name + '.definitions').defs\n"
           "defs = d() if callable(d) else d\njob = defs.get_implicit_global_asset_job_def()\n")
    e = {k: v for k, v in os.environ.items() if k != "RMJ_DRY_RUN"}
    e.update(env or {})
    r = subprocess.run([sys.executable, "-c", pre + script], cwd=project, capture_output=True, text=True, env=e, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-2500:]
    return [ln[4:] for ln in r.stdout.splitlines() if ln.startswith("OUT ")]


# the run's log lines (context.log), read back from an ephemeral instance: execute_in_process results hold events, not log messages
LOGS = ("inst = dg.DagsterInstance.ephemeral()\n"
        "logs = lambda r: [e.user_message for e in inst.all_logs(r.run_id)]\n")


def _project(tmp_path, model, output, **kw) -> Path:
    out = tmp_path / output
    write_project(convert(model, output=output, pkg="demo", **kw), out, "demo")
    return out


def _chain_model(**chain_kw) -> Model:
    m = Model()
    m.processes["A"] = ProcessDef(name="A", type="os", command="echo a")
    m.processes["B"] = ProcessDef(name="B", type="os", command="echo b")
    m.chains["C"] = Chain(name="C", steps=[Step("s1", [Call("a", "A")]), Step("s2", [Call("join", "System_DoNothing")]), Step("s3", [Call("b", "B")])], **chain_kw)
    return m


# ---- 1. System_DoNothing is not an asset -----------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("output", ["components", "python"])
def test_a_do_nothing_step_writes_no_asset_and_the_next_step_depends_on_the_one_before(output):
    r = convert(_chain_model(), output=output, chains="assets")
    rows = {i.artifact: i for i in r.items if i.kind == "process_definition"}
    assert rows["c__b"].expected["deps"] == ["c__a"] and "c__join" not in rows
    noop = next(i for i in r.items if i.source == "C/join (System_DoNothing)")
    assert noop.status == CONVERTED and noop.artifact == "(none: no-op removed)" and "c__join" not in (r.code + "".join(r.files.values()))


def test_a_zero_sleep_is_a_no_op_a_real_sleep_is_not_and_a_chain_of_no_ops_keeps_one_asset():
    m = Model()
    m.processes["A"] = ProcessDef(name="A", type="os", command="echo a")
    m.chains["C"] = Chain(name="C", steps=[Step("s1", [Call("a", "A")]), Step("s2", [Call("zero", "System_Sleep", params={"Milliseconds": "0"})]),
                                           Step("s3", [Call("nap", "System_Sleep", params={"Milliseconds": "5000"})])])
    m.chains["Only"] = Chain(name="Only", steps=[Step("s", [Call("noop", "System_DoNothing")])])
    r = convert(m, output="components", chains="assets")
    rows = {i.artifact: i for i in r.items if i.kind == "process_definition"}
    assert "c__zero" not in rows and rows["c__nap"].expected["deps"] == ["c__a"]
    assert "only__noop" in rows                                     # a chain made only of no-ops keeps its one step, so the chain still exists
    assert not any(i.source in ("System_DoNothing", "System_Sleep") for i in r.items)       # the built-ins are not standalone processes


def test_a_do_nothing_that_waits_for_an_event_is_kept():
    m = _chain_model()
    m.chains["C"].steps[1].calls[0].wait_events = [{"event": "Go", "clears": True}]
    rows = {i.artifact: i for i in convert(m, output="components", chains="assets").items if i.kind == "process_definition"}
    assert rows["c__join"].expected["deps"] == ["c__a", "rmj_event/go"] and rows["c__b"].expected["deps"] == ["c__join"]


# ---- 3. Event waits: an external asset plus declarative automation ---------------------------------------------------------------------------------------

def _event_model() -> Model:
    m = _chain_model()
    m.chains["C"].steps[2].calls[0].wait_events = [{"event": "Truck_Arrived", "clears": True}]
    m.schedules.append(Schedule(name="nightly", target="C", elements=[{"kind": "daily", "at": "22:00"}], time_zone="UTC"))
    return m


@pytest.mark.parametrize("output", ["components", "python"])
def test_an_event_wait_is_an_external_asset_with_an_automation_rule(output):
    r = convert(_event_model(), output=output, chains="assets")
    ev = next(i for i in r.items if i.kind == "event")
    assert ev.status == REVIEW and ev.expected == {"asset": "rmj_event/truck_arrived", "deps": []}
    assert any("POST /report_asset_materialization/rmj_event/truck_arrived" in n for n in ev.notes)
    cat = _docs(r, "ExternalAssetCatalogComponent")[0]["attributes"]["assets"]
    assert [a["key"] for a in cat] == ["rmj_event/truck_arrived"]
    rule = _docs(r, "AutomationConditionApplicatorComponent")[0]["attributes"]["rules"][0]
    assert rule["preset"] == "all_of_updated_since_last_run" and rule["selection"] == 'key:"c__b"'
    assert "defs/rmj_event_automation/defs.yaml" not in r.files             # beside the catalog: the applicator helper reads multi-document defs.yaml (0.10.230)
    ev_yaml = next(v for k, v in r.files.items() if k.startswith("defs/rmj_event/") and k.endswith("defs.yaml"))
    assert "ExternalAssetCatalogComponent" in ev_yaml and "AutomationConditionApplicatorComponent" in ev_yaml
    rows = {i.artifact: i for i in r.items if i.kind == "process_definition"}
    assert rows["c__b"].expected["deps"] == ["c__a", "rmj_event/truck_arrived"] and rows["c__b"].status == REVIEW
    if output == "components":                                                # the chain's job (and its schedule) runs up to the wait; automation does the rest
        assert _docs(r, "CronScheduleComponent")[0]["attributes"]["asset_keys"] == ["c__a"]
    else:
        assert "c_job = dg.define_asset_job('c', selection=dg.AssetSelection.assets('c__a'))" in r.files["defs/c/c.py"]


@pytest.mark.parametrize("output", ["components", "python"])
def test_the_generated_project_applies_the_automation_and_the_schedule_stops_before_the_wait(tmp_path, output):
    proj = _project(tmp_path, _event_model(), output, chains="assets")
    assert "defs_with_automation_rules" in (proj / "src/demo/definitions.py").read_text(encoding="utf-8")
    out = _run(proj, "s = {'/'.join(x.key.path): x for x in defs.resolve_all_asset_specs()}\n"
                     "print('OUT', s['c__b'].automation_condition is not None, s['c__a'].automation_condition is None)\n"
                     "print('OUT', sorted('/'.join(k.path) for k in s['c__b'].deps and [d.asset_key for d in s['c__b'].deps]))\n"
                     "print('OUT', defs.get_assets_def(dg.AssetKey(['rmj_event', 'truck_arrived'])).is_executable)\n"
                     "j = defs.resolve_job_def('c')\n"
                     "print('OUT', sorted('/'.join(k.path) for k in j.asset_layer.executable_asset_keys))\n")
    assert out == ["True True", "['c__a', 'rmj_event/truck_arrived']", "False", "['c__a']"]


# ---- 4. One folder per pipeline ---------------------------------------------------------------------------------------------------------------------------

def test_python_output_writes_one_module_per_chain_beside_its_components():
    m = load_model(FIX / "linear_chain.yaml")
    r = convert(m, output="python", pkg="demo")
    assert "defs/runmyjobs.py" not in r.files and not any(k.startswith("defs/components/") for k in r.files)
    assert {"defs/fin_nightly/fin_nightly.py", "defs/fin_nightly/__init__.py", "defs/fin_mixed_retry/fin_mixed_retry.py"} <= set(r.files)
    assert "def fin_nightly__pull(" in r.files["defs/fin_nightly/fin_nightly.py"] and "fin_mixed_retry__pull" not in r.files["defs/fin_nightly/fin_nightly.py"]
    assert "fin_nightly_job = dg.define_asset_job" in r.files["defs/fin_nightly/fin_nightly.py"]          # the chain's job and schedule live with it
    assert "FilesystemMonitorSensorComponent" in r.files["defs/fin_nightly/components/defs.yaml"]
    assert "from ...runtime import" in r.files["defs/fin_nightly/fin_nightly.py"]


def test_components_output_keeps_a_chain_folder_flat_unless_it_has_generated_python():
    m = load_model(FIX / "linear_chain.yaml")
    m.processes["STUB"] = ProcessDef(name="STUB", type="redwoodscript", command="x")
    m.chains["FIN_NIGHTLY"].steps.append(Step("s4", [Call("stub", "STUB")]))
    r = convert(m, output="components", pkg="demo")
    assert "defs/fin_mixed_retry/defs.yaml" in r.files                                      # components only
    assert {"defs/fin_nightly/components/defs.yaml", "defs/fin_nightly/fin_nightly_steps.py"} <= set(r.files)
    assert "def fin_nightly__stub(" in r.files["defs/fin_nightly/fin_nightly_steps.py"] and "defs/python_assets/__init__.py" not in r.files


@pytest.mark.parametrize("output", ["components", "python"])
def test_the_per_chain_layout_loads(tmp_path, output):
    proj = _project(tmp_path, load_model(FIX / "linear_chain.yaml"), output)
    out = _run(proj, "print('OUT', len(list(defs.resolve_all_asset_specs())) > 0, sorted(s.name for s in defs.schedules or []))\n",
               env={"RMJ_CONN_WAREHOUSE": "sqlite://"})
    assert out == ["True ['fin_sched']"]


# ---- 5. Pipes for scripts, an EnvVar resource for SQL ----------------------------------------------------------------------------------------------------

def test_a_python_script_runs_in_a_pipes_session_and_what_it_reports_lands_on_the_asset(tmp_path):
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="python", command=(
        "print('legacy output')\n"
        "from dagster_pipes import open_dagster_pipes\n"
        "with open_dagster_pipes() as pipes:\n    pipes.report_asset_materialization(metadata={'rows': 42})\n"))
    m.processes["Q"] = ProcessDef(name="Q", type="python", command="print('no pipes here')\n")
    proj = _project(tmp_path, m, "python")
    out = _run(proj, "for k in ('p', 'q'):\n"
                     "    r = job.execute_in_process(asset_selection=[dg.AssetKey(k)], raise_on_error=False)\n"
                     "    md = r.get_asset_materialization_events()[0].materialization.metadata\n"
                     "    print('OUT', k, r.success, md['rows'].value if 'rows' in md else None)\n")
    assert out == ["p True 42", "q True None"]                     # a script that never opens Pipes runs as before


def test_a_generated_sql_step_takes_its_database_as_an_env_var_resource(tmp_path):
    m = load_model(FIX / "linear_chain.yaml")
    r = convert(m, output="python", pkg="demo")
    conn = r.files["defs/rmj_connections.py"]
    assert "RmjSqlConnection(url=dg.EnvVar('RMJ_CONN_WAREHOUSE'))" in conn and "'rmj_conn_warehouse'" in conn
    mod = r.files["defs/fin_nightly/fin_nightly.py"]
    assert "rmj_conn_warehouse: RmjSqlConnection" in mod and "run_sql(context, 'select 1', {}, rmj_conn_warehouse)" in mod
    proj = tmp_path / "p"
    write_project(r, proj, "demo")
    out = _run(proj, "r = job.execute_in_process(asset_selection=[dg.AssetKey('fin_nightly__publish')], raise_on_error=False)\n"
                     "print('OUT', r.success)\n", env={"RMJ_DRY_RUN": "1", "RMJ_CONN_WAREHOUSE": "sqlite://"})
    assert out == ["True"]


# ---- 6. Run-date partitions (opt-in, hand-written) -------------------------------------------------------------------------------------------------------

def _partitioned(output_cmd: str = "echo pull ${run_date} env=$RMJ_PARAM_RUN_DATE") -> Model:
    m = load_model(FIX / "linear_chain.yaml")
    m.processes["PULL"].command = output_cmd
    for c in m.chains.values():
        c.partitions = {"type": "daily", "start": "2025-01-01", "param": "run_date"}
    return m


def test_partitions_need_a_type_and_a_start(tmp_path):
    bad = tmp_path / "m.yaml"
    d = yaml.safe_load((FIX / "linear_chain.yaml").read_text(encoding="utf-8"))
    d["chains"][0]["partitions"] = {"type": "yearly"}
    bad.write_text(yaml.safe_dump(d), encoding="utf-8")
    with pytest.raises(ModelError, match="partitions needs type"):
        load_model(bad)


def test_partitioned_chains_set_the_component_partition_fields_and_the_schedule_targets_partitions():
    r = convert(_partitioned(), output="components")
    chain = _docs(r, "TaskChainAssetComponent")[0]["attributes"]
    assert chain["partition_type"] == "daily" and chain["partition_start"] == "2025-01-01" and chain["template_vars"] is True
    pull = next(s for s in chain["steps"] if s["id"] == "pull")
    assert "{partition_key}" in pull["command"] and pull["env_vars"]["RMJ_PARAM_RUN_DATE"] == "{partition_key}"
    sched = _docs(r, "CronScheduleComponent")[0]["attributes"]
    assert sched["partition_type"] == "daily" and sched["partition_start"] == "2025-01-01"
    py = convert(_partitioned(), output="python")
    assert "partitions_def=dg.DailyPartitionsDefinition(start_date='2025-01-01')" in py.code and "{'run_date': '{partition_key}'}" in py.code
    assert _docs(py, "CronScheduleComponent")[0]["attributes"]["partition_type"] == "daily"        # a partitioned schedule needs the component


@pytest.mark.parametrize("output", ["components", "python"])
def test_a_partitioned_run_passes_its_date_to_the_step(tmp_path, output):
    proj = _project(tmp_path, _partitioned("echo pull=${run_date} env=$RMJ_PARAM_RUN_DATE"), output)
    out = _run(proj, LOGS + "r = job.execute_in_process(partition_key='2025-03-04', raise_on_error=False, instance=inst,\n"
                     "    asset_selection=[dg.AssetKey('fin_mixed_retry__pull')])\n"
                     "print('OUT', r.success, any('pull=2025-03-04' in m for m in logs(r)))\n",
               env={"RMJ_DRY_RUN": "1", "RMJ_CONN_WAREHOUSE": "sqlite://"})
    assert out == ["True True"]


def test_the_env_var_carries_the_partition_key_too(tmp_path):
    # the task chain writes a step's stdout to the process, not to the run log: the step writes its env var to a file instead
    seen = tmp_path / "env.txt"
    code = f"import os; open(r'{seen}', 'w').write('env=' + os.environ['RMJ_PARAM_RUN_DATE'])"
    proj = _project(tmp_path, _partitioned(f'"{sys.executable}" -c "{code}"'), "components")
    out = _run(proj, "r = job.execute_in_process(partition_key='2025-03-04', raise_on_error=False,\n"
                     "    asset_selection=[dg.AssetKey('fin_mixed_retry__pull')])\n"
                     "print('OUT', r.success)\n")
    assert out == ["True"] and seen.read_text(encoding="utf-8").strip() == "env=2025-03-04"


# ---- 7. Key paths (opt-in) and the full source in metadata -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("output", ["components", "python"])
def test_asset_keys_path_makes_each_chain_a_key_prefix(tmp_path, output):
    m = load_car(FIX / "car_chains")[0]
    r = convert(m, output=output, asset_keys="path")
    rows = {i.artifact: i for i in r.items if i.kind == "process_definition"}
    assert rows["full_fr_run/replenish_shop_1/calculate_replenishment"].expected["deps"] == ["full_fr_run/replenish_shop_1/wait_for_truck"]
    proj = tmp_path / "p"
    write_project(r, proj, "demo")
    out = _run(proj, "s = {x.key: x for x in defs.resolve_all_asset_specs()}\n"
                     "k = dg.AssetKey(['full_fr_run', 'replenish_shop_1', 'calculate_replenishment'])\n"
                     "print('OUT', [d.asset_key.path for d in s[k].deps], s[k].metadata.get('runmyjobs_source'))\n")
    assert out == ["[['full_fr_run', 'replenish_shop_1', 'wait_for_truck']] chain:Full_FR_Run/step:Calculate Replenishment/call:calculate replenishment"]


def test_asset_keys_rejects_an_unknown_value():
    with pytest.raises(ValueError, match="asset_keys"):
        convert(Model(), asset_keys="nested")


def test_a_component_asset_carries_the_full_source_as_metadata_beyond_the_63_character_tag(tmp_path):
    m = load_car(FIX / "car_chains")[0]
    r = convert(m, output="components")
    doc = next(d for v in r.files.values() for d in v.split("\n---\n") if "replenish_shop_1__wait_for_truck" in d and "forecast" in d)
    parsed = yaml.safe_load(doc)
    assert len(parsed["attributes"]["asset_tags"]["runmyjobs_source"]) <= 63
    md = parsed["post_processing"]["assets"][0]["attributes"]["metadata"]["runmyjobs_source"]
    assert len(md) > 63 and md.startswith("chain:Forecast_Replenishment_Template/")
    proj = tmp_path / "p"
    write_project(r, proj, "demo")
    key = next(i.artifact for i in r.items if i.kind == "process_definition" and "forecast" in i.artifact and "shop_1__wait_for_truck" in i.artifact)
    out = _run(proj, f"s = {{'/'.join(x.key.path): x for x in defs.resolve_all_asset_specs()}}\nprint('OUT', s[{key!r}].metadata['runmyjobs_source'] == {md!r})\n")
    assert out == ["True"]


# ---- 8. A pipeline that waits for another pipeline depends on its terminal assets -----------------------------------------------------------------------

def _two_pipelines(link: str) -> Model:
    """Upstream chain UP (a -> b, b is terminal; c runs in parallel with b and is terminal too) and downstream chain DOWN (d -> e), linked by an event
    UP raises when it completes, or by a file UP writes and DOWN's file event watches."""
    from runmyjobs_to_dagster.model import FileEvent
    m = Model()
    for n in "ABCDE":
        m.processes[n] = ProcessDef(name=n, type="os", command=f"echo {n.lower()}")
    m.chains["UP"] = Chain(name="UP", steps=[Step("s1", [Call("a", "A")]), Step("s2", [Call("b", "B"), Call("c", "C")])])
    m.chains["DOWN"] = Chain(name="DOWN", steps=[Step("s1", [Call("d", "D")]), Step("s2", [Call("e", "E")])])
    m.schedules.append(Schedule(name="up_nightly", target="UP", elements=[{"kind": "daily", "at": "22:00"}], time_zone="UTC"))
    if link == "event":
        m.chains["UP"].raise_events = [{"event": "Up_Done"}]
        m.chains["DOWN"].wait_events = [{"event": "Up_Done", "clears": True, "auto_submit": "Always"}]
    else:
        m.processes["B"].outputs = ["/data/out/sales_2025.csv"]
        m.file_events.append(FileEvent(name="SALES_FILE", target="DOWN", directory="/data/out", pattern="sales_*.csv", stable=True))
    return m


@pytest.mark.parametrize("link", ["event", "file"])
@pytest.mark.parametrize("output", ["components", "python"])
def test_the_downstream_pipeline_depends_on_the_upstream_terminal_assets_not_an_event_or_sensor(output, link):
    r = convert(_two_pipelines(link), output=output, chains="assets")
    rows = {i.artifact: i for i in r.items if i.kind == "process_definition"}
    # an event the chain raises when it completes: the chain's terminal assets. A file: the step that writes it (the file event fires when the
    # file appears, as in RunMyJobs, not when the whole upstream chain ends)
    assert rows["down__d"].expected["deps"] == (["up__b", "up__c"] if link == "event" else ["up__b"]) and rows["down__e"].expected["deps"] == ["down__d"]
    text = r.code + "".join(r.files.values())
    assert "rmj_event/" not in text and "ExternalAssetCatalogComponent" not in text and "FilesystemMonitorSensorComponent" not in text
    rule = _docs(r, "AutomationConditionApplicatorComponent")[0]["attributes"]["rules"][0]
    assert rule["selection"] == 'key:"down__d" or key:"down__e"' and rule["preset"] == "all_of_updated_since_last_run"
    assert not any(i.kind == "event" for i in r.items)
    if link == "file":
        fe = next(i for i in r.items if i.kind == "file_event")
        assert fe.status == CONVERTED and "written by B" in fe.notes[0]


def test_a_chain_that_collapses_takes_its_event_as_a_dependency_of_the_chain_asset():
    m = _two_pipelines("event")
    r = convert(m, output="components")                    # DOWN is linear: one task chain asset
    down = next(i for i in r.items if i.kind == "chain" and i.source == "DOWN")
    assert "TaskChainAssetComponent" in down.artifact and down.expected["deps"] == ["up__b", "up__c"]
    assert _docs(r, "TaskChainAssetComponent")[0]["attributes"]["deps"] == ["up__b", "up__c"]
    assert 'key:"down"' in _docs(r, "AutomationConditionApplicatorComponent")[0]["attributes"]["rules"][0]["selection"]


def test_an_event_raised_on_error_or_by_nothing_in_the_export_stays_an_external_asset():
    m = _two_pipelines("event")
    m.chains["UP"].raise_events = [{"event": "Up_Done", "on": "Error"}]
    r = convert(m, output="components", chains="assets")
    rows = {i.artifact: i for i in r.items if i.kind == "process_definition"}
    assert rows["down__d"].expected["deps"] == ["rmj_event/up_done"]
    assert any("not as a plain 'completed' dependency" in n for n in rows["down__d"].notes)


@pytest.mark.parametrize("output", ["components", "python"])
def test_the_linked_pipelines_load_with_automation_on_the_downstream(tmp_path, output):
    proj = _project(tmp_path, _two_pipelines("event"), output, chains="assets")
    out = _run(proj, "s = {'/'.join(x.key.path): x for x in defs.resolve_all_asset_specs()}\n"
                     "print('OUT', sorted('/'.join(d.asset_key.path) for d in s['down__d'].deps), s['down__d'].automation_condition is not None,"
                     " s['up__a'].automation_condition is None)\n")
    assert out == ["['up__b', 'up__c'] True True"]
