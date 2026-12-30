import sys
from pathlib import Path

import pytest
import yaml

from runmyjobs_to_dagster.convert import CONVERTED, REVIEW, UNMAPPED, convert, render_report
from runmyjobs_to_dagster.cron import element_to_cron
from runmyjobs_to_dagster.loader import ModelError, load_model
from runmyjobs_to_dagster.model import Call, Chain, Model, Param, ProcessDef, Step


def _touch(path) -> str:
    """A command that creates `path`, on any OS (the shell component runs commands through the platform's shell)."""
    return f'"{sys.executable}" -c "open(r\'{path}\', \'w\').close()"'


def real_steps(model, where):
    """The CAR fixtures' calls are mostly System_DoNothing placeholders, which the converter now removes as no-ops: give the calls a test is about
    (where(step, call) is true) a real shell process, keeping everything else the export says about them (preconditions, handlers, waits)."""
    model.processes.setdefault("RMJ_TEST_STEP", ProcessDef(name="RMJ_TEST_STEP", type="os", command="echo step"))
    for ch in model.chains.values():
        for st in ch.steps:
            for c in st.calls:
                if c.process == "System_DoNothing" and where(st, c):
                    c.process = "RMJ_TEST_STEP"
    return model


SAMPLE = Path(__file__).parent.parent / "src/runmyjobs_to_dagster/samples/sample_model.yaml"


def test_cron_basic():
    assert element_to_cron({"kind": "daily", "at": "02:30"})[0] == "30 2 * * *"
    assert element_to_cron({"kind": "weekly", "days": ["Mon", "Fri"], "at": "06:00"})[0] == "0 6 * * 1,5"
    assert element_to_cron({"kind": "monthly", "day": 1, "at": "00:15"})[0] == "15 0 1 * *"


def test_cron_window_and_unsupported():
    cron, notes = element_to_cron({"kind": "interval", "every": 15, "unit": "minutes",
                                   "window": {"start": "08:00", "end": "18:00", "days": ["mon", "tue"]}})
    assert cron == "*/15 8-17 * * 1,2" and notes
    assert element_to_cron({"kind": "monthly", "day": "last", "at": "23:00"})[0] == "0 23 28-31 * *"     # + calendar_condition (see the schedule tests)
    assert element_to_cron({"kind": "unsupported_kind"})[0] is None


def test_sample_statuses_and_syntax():
    result = convert(load_model(SAMPLE))
    by_source = {i.source: i for i in result.items}
    assert by_source["LEGACY_SAP_EXTRACT"].status == UNMAPPED
    assert by_source["NIGHTLY_SALES_LOAD/margin (CALC_MARGIN)"].status == REVIEW
    assert by_source["NIGHTLY_SALES_LOAD/sales (EXTRACT_SALES)"].status == CONVERTED
    compile(result.code, "runmyjobs.py", "exec")


def test_chain_step_order_becomes_deps():
    code = convert(load_model(SAMPLE)).code
    assert "deps=['nightly_sales_load__sales', 'nightly_sales_load__inventory']" in code


def test_call_to_a_definition_missing_from_the_export_is_a_loud_stub(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("process_definitions: []\nchains:\n  - name: C\n    steps:\n      - name: s\n        calls: [{name: x, process: NOPE}]\n", encoding="utf-8")
    r = convert(load_model(bad))
    row = next(i for i in r.items if i.artifact == "c__x")
    assert row.caveat == "stub" and "not in this export" in row.notes[0] and "rmj_caveat(" in r.code


def test_manifest_and_status_gate():
    from runmyjobs_to_dagster import manifest as mf

    m = mf.build_manifest(convert(load_model(SAMPLE)))
    assert all(u["status"] == "pending" for u in m["units"])
    _, ok = mf.summary(m)
    assert not ok
    for u in m["units"]:
        if u["classification"] == "NONE":
            mf.defer(m, u["id"], "needs connector")
        else:
            mf.advance(m, u["id"], "test")
    assert mf.summary(m)[1]
    with pytest.raises(ValueError):
        mf.advance(m, m["units"][0]["id"], "  ")


CAR = Path(__file__).parent / "fixtures/car"


def test_extract_real_job_definition_sample():
    from runmyjobs_to_dagster.extract_car import load_car

    model, warnings = load_car(CAR)
    p = model.processes["My_Job_Definition"]
    assert (p.type, p.application, p.queue) == ("redwoodscript", "My_Application", "System")
    assert p.description == "My Definition"       # MadCap variable tag stripped
    assert [(x.name, x.direction, x.default) for x in p.parameters] == [("Match", "in", "System%")]
    assert "RedwoodScript source code" in p.command
    assert any("submit frames" in w for w in warnings)


def test_extracted_model_converts_and_flags_redwoodscript(tmp_path):
    from runmyjobs_to_dagster.cli import _dump_model
    from runmyjobs_to_dagster.extract_car import load_car

    model, _ = load_car(CAR)
    f = tmp_path / "m.yaml"
    f.write_text(_dump_model(model), encoding="utf-8")
    items = convert(load_model(f)).items
    unit = next(i for i in items if i.kind == "process_definition")
    assert unit.status == REVIEW


def test_python_job_type_runs(tmp_path):
    f = tmp_path / "m.yaml"
    f.write_text("process_definitions:\n  - name: PY\n    type: python\n    command: \"print('hi')\"\n", encoding="utf-8")
    result = convert(load_model(f))
    assert result.items[0].status == CONVERTED
    assert "run_python(" in result.code
    compile(result.code, "x.py", "exec")


def test_report_lists_pool_limit_commands():
    report = render_report(convert(load_model(SAMPLE)))
    assert "dagster instance concurrency set batch_queue 4" in report
    assert "dagster instance concurrency set db_queue 2" in report
    assert "free_slots_after_run_end_seconds" in report


def _model_with_nested_chain():
    from runmyjobs_to_dagster.model import Call, Chain, Model, ProcessDef, Step
    m = Model()
    m.processes["A"] = ProcessDef(name="A", type="os", command="echo a")
    m.processes["B"] = ProcessDef(name="B", type="os", command="echo b")
    m.chains["INNER"] = Chain(name="INNER", steps=[Step(name="s", calls=[Call(name="b", process="B")])])
    m.chains["OUTER"] = Chain(name="OUTER", steps=[
        Step(name="one", calls=[Call(name="a", process="A")]),
        Step(name="two", calls=[Call(name="inner", process="INNER")]),
        Step(name="three", calls=[Call(name="b", process="B")]),
    ])
    return m


def test_nested_chain_call_is_inlined_and_keeps_the_order():
    result = convert(_model_with_nested_chain())
    by = {i.artifact: i for i in result.items if i.kind == "process_definition" and i.artifact.startswith("outer")}
    assert by["outer__inner__b"].expected["deps"] == ["outer__a"]           # the inlined step waits for the step before the call
    assert by["outer__b"].expected["deps"] == ["outer__inner__b"]           # the step after the call waits for the end of the nested chain
    assert not any(i.caveat == "stub" for i in by.values())
    chain = next(i for i in result.items if i.kind == "chain" and i.source == "OUTER")
    assert any("inlined" in n for n in chain.notes) and chain.expected["assets"] == ["outer__a", "outer__inner__b", "outer__b"]


def test_recursive_chain_is_a_stub_not_an_infinite_loop():
    from runmyjobs_to_dagster.model import Call, Chain, Model, ProcessDef, Step
    m = Model()
    m.processes["A"] = ProcessDef(name="A", type="os", command="echo a")
    m.chains["LOOP"] = Chain(name="LOOP", steps=[Step(name="s", calls=[Call(name="a", process="A"), Call(name="again", process="LOOP")])])
    r = convert(m)
    assert any(i.caveat == "stub" and "calls itself" in "".join(i.notes) for i in r.items)


def test_redwoodscript_stub_is_loud_and_counted_in_the_report():
    result = convert(load_model(SAMPLE))
    stubs = [i for i in result.items if i.caveat == "stub"]
    assert stubs and all(i.status in (REVIEW, UNMAPPED) for i in stubs)
    assert "rmj_caveat(" in result.code
    assert f"**{len(stubs)} stub(s)**" in render_report(result)


def test_components_output_uses_registry_components():
    result = convert(load_model(SAMPLE), output="components", pkg="demo")
    yaml_text = "\n".join(v for k, v in result.files.items() if k.endswith("defs.yaml"))
    assert "type: dagster_community_components.ShellCommandAssetComponent" in yaml_text   # the registry component itself, no project subclass
    assert "Rmj" not in yaml_text and "dry_run: \"{{ env.RMJ_DRY_RUN == '1' }}\"" in yaml_text
    assert "dagster_community_components.CronScheduleComponent" in yaml_text
    assert 'pool: "batch_queue"' in yaml_text and "retry_policy_max_retries" in yaml_text
    assert "rmj_caveat(" in result.code                                  # stubs stay Python so they can fail loudly
    assert not any("RunMyJobs/" in line for line in yaml_text.splitlines() if "asset_tags" in line)   # tag values stay valid


def test_components_schedule_end_date_is_enforced_by_the_component():
    m = load_model(SAMPLE)
    m.schedules[0].end = "2027-01-31"
    yaml_text = "\n".join(convert(m, output="components").files.values())
    assert 'end_date: "2027-01-31T00:00:00-' in yaml_text                 # with the frame's zone: the component reads a date without one as UTC
    py = convert(m)                                                       # python output: the same component, on the generated job, so the end date is enforced
    py_yaml = "\n".join(py.files.values())
    assert 'end_date: "2027-01-31T00:00:00-' in py_yaml and "existing_job_name" in py_yaml and "asset_keys" not in py_yaml
    assert not any("not enforced" in n for i in py.items if i.kind == "schedule" for n in i.notes)


def test_dry_run_renders_and_does_not_execute(tmp_path, monkeypatch):
    from runmyjobs_to_dagster.runtime import RUNTIME_SOURCE
    ns: dict = {}
    exec(RUNTIME_SOURCE, ns)
    logged: list[str] = []

    class Ctx:
        log = type("L", (), {"info": staticmethod(logged.append)})
        has_partition_key = False          # the run metadata records the partition key when there is one

    marker = tmp_path / "ran"
    monkeypatch.setenv("RMJ_DRY_RUN", "1")
    ns["run_shell"](Ctx, f"touch {marker} $who", {"who": "me"})
    assert not marker.exists() and any("touch" in x and "me" in x for x in logged)
    ns["run_sql"](Ctx, "select 1", {}, "RMJ_CONN_NOPE")                   # no connection needed in a dry run
    monkeypatch.delenv("RMJ_DRY_RUN")
    ns["run_shell"](Ctx, f"touch {marker}", {})
    assert marker.exists()


def test_components_project_uses_registry_components_directly_with_a_dry_run_switch(tmp_path):
    from runmyjobs_to_dagster.convert import MIN_REGISTRY, write_project
    result = convert(load_model(SAMPLE), output="components", pkg="demo")
    write_project(result, tmp_path / "out", "demo")
    assert not (tmp_path / "out/src/demo/components.py").exists()                 # the Rmj* dry-run subclasses are gone (registry dry_run field)
    toml = (tmp_path / "out/pyproject.toml").read_text(encoding="utf-8")
    assert "registry_modules" not in toml and f"dagster-community-components>={MIN_REGISTRY}" in toml
    yaml_text = "\n".join(v for k, v in result.files.items() if k.endswith("defs.yaml"))
    assert "type: dagster_community_components.ShellCommandAssetComponent" in yaml_text and "components.Rmj" not in yaml_text


def test_datamodel_objects_extract_and_convert(tmp_path):
    from pathlib import Path
    from runmyjobs_to_dagster.extract_car import load_car
    from runmyjobs_to_dagster.cli import _dump_model
    from runmyjobs_to_dagster.loader import load_model
    m, w = load_car(Path(__file__).parent / "fixtures" / "car_dm")
    assert m.queues["Q1"].max_concurrency == 3
    assert m.chains["NIGHTLY"].steps[0].status_handlers == [{"status": "Error", "action": "restart_step", "max": 1}]      # a step's RestartCount includes the first run
    assert m.schedules[0].elements == [{"kind": "daily", "at": "02:30"}]
    assert any("unverified" in x for x in w)
    f = tmp_path / "m.yaml"
    f.write_text(_dump_model(m), encoding="utf-8")
    assert convert(load_model(f))


def test_fetch_lists_then_gets(tmp_path):
    import urllib.error
    from runmyjobs_to_dagster.fetch import fetch
    calls = []

    class R:
        def __init__(s, b): s.b = b
        def read(s): return s.b
        def __enter__(s): return s
        def __exit__(s, *a): pass

    def opener(req, timeout=0):
        calls.append(req.full_url)
        assert req.get_header("Authorization").startswith("Basic ")
        if "/list/JobDefinition" in req.full_url:
            return R(b'<list><item partition="GLOBAL" name="EXTRACT"/></list>')
        if "/object/JobDefinition/GLOBAL.EXTRACT" in req.full_url:
            return R(b"<JobDefinition><Name>EXTRACT</Name></JobDefinition>")
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)

    w = fetch("http://h/redwood", "u", "p", tmp_path, types=("JobDefinition", "Queue"), opener=opener)
    assert (tmp_path / "JobDefinition__GLOBAL.EXTRACT.xml").exists()
    assert w == ["Queue: list failed with HTTP 404"]


def test_rest_json_extract_and_convert(tmp_path):
    from runmyjobs_to_dagster.extract_rest import load_rest
    from runmyjobs_to_dagster.cli import _dump_model
    m, w = load_rest(Path(__file__).parent / "fixtures" / "rest_json")
    assert m.processes["EXTRACT"].command == "echo extract" and m.processes["EXTRACT"].queue == "Q1"
    assert m.processes["EXTRACT"].parameters[0].mandatory
    ch = m.chains["NIGHTLY"]
    assert [s.name for s in ch.steps] == ["Step 1", "Step 2"] and ch.steps[0].calls[0].process == "EXTRACT"
    assert ch.steps[0].status_handlers == [{"status": "Error", "action": "restart_step", "max": 3}]
    assert m.queues["Q1"].max_concurrency == 4
    assert any("submit frames" in x for x in w)
    f = tmp_path / "m.yaml"
    f.write_text(_dump_model(m), encoding="utf-8")
    assert convert(load_model(f))


def test_fetch_ext_uses_api_key(tmp_path):
    from runmyjobs_to_dagster.fetch import fetch_ext
    seen = []

    class R:
        def read(s): return b'{"results":[]}'
        def __enter__(s): return s
        def __exit__(s, *a): pass

    def opener(req, timeout=0):
        seen.append((req.full_url, req.get_header("X-api-key")))
        return R()

    assert fetch_ext("http://h/rest/v1", tmp_path, api_key="K", types=("Queue",), opener=opener) == []
    assert seen == [("http://h/rest/v1/Queue?limit=500", "K")] and (tmp_path / "Queue.json").exists()


def test_inventory_classifies_listing():
    from runmyjobs_to_dagster.inventory import parse_listing, summarize
    html = ("<table><tr><th>JobDefinition</th><th>Description</th><th>Application</th><th>Parent1</th><th>LastModified</th></tr>"
            "<tr><td>JC_Snowflake_X_dbt_cloud</td><td>x</td><td>x</td><td>ETL</td><td>d</td></tr>"
            "<tr><td>System_Internal_Chain1</td><td>JC_A 1</td><td>x</td><td>ETL</td><td>d</td></tr>"
            "<tr><td>JD_LDP_Refresh_CMD</td><td>This will run the LDP (HVR6.x) Refresh command</td><td></td><td>ETL</td><td>d</td></tr>"
            "<tr><td>JC_Legacy_Feed_Decommissioned</td><td>x</td><td></td><td>ETL</td><td>d</td></tr></table>")
    s = summarize(parse_listing(html))
    assert s["total"] == 4 and s["by_role"]["dbt Cloud"] == 1 and s["by_role"]["HVR refresh"] == 1
    assert s["retired_or_copy"] == 1 and s["by_role"]["wrapper chain (system generated, folds into its parent)"] == 1


def test_named_dbt_cloud_and_hvr_steps_are_recognised():
    from runmyjobs_to_dagster.model import Call, Chain, Model, Param, ProcessDef, Step
    m = Model()
    m.processes["JD_dbt_Cloud_Job_Trigger"] = ProcessDef(name="JD_dbt_Cloud_Job_Trigger", type="os", command="python trigger.py",
                                                               parameters=[Param("job_id")])
    m.processes["JD_LDP_Refresh_CMD"] = ProcessDef(name="JD_LDP_Refresh_CMD", type="os", command="hvr refresh $channel",
                                                          parameters=[Param("channel")])
    m.chains["C"] = Chain(name="C", steps=[Step("s1", [Call("hvr", "JD_LDP_Refresh_CMD", {"channel": "fi"})]),
                                           Step("s2", [Call("dbt", "JD_dbt_Cloud_Job_Trigger", {"job_id": "12345"})])])
    r = convert(m)
    assert "run_dbt_cloud(context, 12345" in r.code
    assert any("HVR refresh of channel 'fi'" in n for i in r.items for n in i.notes)
    compile(r.code, "x", "exec")


def test_components_output_adds_dbt_cloud_workspace_component():
    from runmyjobs_to_dagster.model import Call, Chain, Model, Param, ProcessDef, Step
    m = Model()
    m.processes["JD_dbt_Cloud_Job_Trigger"] = ProcessDef(name="JD_dbt_Cloud_Job_Trigger", type="os", command="x", parameters=[Param("job_id")])
    m.chains["C"] = Chain(name="C", steps=[Step("s", [Call("d", "JD_dbt_Cloud_Job_Trigger", {"job_id": "7"})])])
    r = convert(m, output="components")
    doc = r.files["defs/dbt_cloud/defs.yaml"]
    assert "EnrichedDbtCloudWorkspaceComponent" in doc and "id:7" in doc and '"mirror_jobs": "both"' not in doc and "mirror_jobs: " in doc


LINEAR = Path(__file__).parent / "fixtures/linear_chain.yaml"


def _doc(result, group):
    return result.files[f"defs/{group}/defs.yaml"]


def test_linear_chain_becomes_one_task_chain_component():
    r = convert(load_model(LINEAR), output="components")
    doc = _doc(r, "fin_nightly")
    assert "dagster_community_components.TaskChainAssetComponent" in doc and doc.count("type: ") == 3          # the chain, its schedule and its file event sensor
    assert '"success_exit_codes": [3]' in doc and "run_window" in doc and "pool: \"batch_queue\"" in doc
    attrs = next(yaml.safe_load(d)["attributes"] for d in doc.split("\n---\n") if "TaskChainAssetComponent" in d.split("\n", 1)[0])
    steps = {s_["id"]: s_ for s_ in attrs["steps"]}                                   # 0.10.227: each step keeps its own timeout and retries
    assert (steps["pull"]["timeout_seconds"], steps["publish"]["timeout_seconds"]) == (600, 300) and "timeout_seconds" not in steps["transform"]
    assert all(s_["retries"] == 1 and s_["retry_delay_seconds"] == 60 for s_ in attrs["steps"])      # Maximum Starts 2 -> 1 retry of that step
    assert "timeout_seconds" not in attrs and "retry_policy_max_retries" not in attrs
    chain = next(i for i in r.items if i.kind == "chain" and i.source == "FIN_NIGHTLY")
    assert chain.expected["asset"] == "fin_nightly" and chain.expected["job"] == "fin_nightly_job"
    assert any("each step keeps its own timeout and retries" in n for n in chain.notes) and not any("summed" in n or "the sum" in n for n in chain.notes)
    assert 'job_name: "fin_nightly_job"' in doc                                       # the job name differs from the asset's op name


def test_chain_whose_steps_have_different_windows_stays_separate_assets():
    r = convert(load_model(LINEAR), output="components")
    chain = next(i for i in r.items if i.kind == "chain" and i.source == "FIN_MIXED_RETRY")
    assert any("different run windows" in n for n in chain.notes) and not any("retry counts" in n for n in chain.notes)   # retries are per step since 0.10.227
    doc = _doc(r, "fin_mixed_retry")
    assert "dagster_community_components.SqlAssetComponent" in doc and 'pool: "batch_queue"' in doc and "timeout_seconds: 120" in doc     # the SQL component takes pool/retry/timeout
    assert "run_window" in doc


def test_chains_assets_option_disables_collapse():
    r = convert(load_model(LINEAR), output="components", chains="assets")
    assert "TaskChain" not in "".join(r.files.values())


def test_sql_steps_read_their_connection_from_an_env_var_so_no_resource_is_generated():
    r = convert(load_model(LINEAR), output="components", chains="assets")
    text = "".join(r.files.values())
    assert 'connection_string_env_var: "RMJ_CONN_WAREHOUSE"' in text and "resource_key" not in text and "defs/resources.py" not in r.files


def test_return_code_parsing():
    from runmyjobs_to_dagster.model import parse_return_codes
    assert parse_return_codes("0,3") == [3] and parse_return_codes("2-4") == [2, 3, 4] and parse_return_codes([0, 7]) == [7]
    assert parse_return_codes("") == [] and parse_return_codes("OK") is None


def test_bad_run_window_is_rejected(tmp_path):
    p = tmp_path / "m.yaml"
    p.write_text("process_definitions:\n  - {name: A, type: os, command: x, run_window: 'whenever'}\n", encoding="utf-8")
    with pytest.raises(ModelError):
        load_model(p)


def test_python_output_passes_exit_codes_and_notes_run_window():
    r = convert(load_model(LINEAR), output="python")
    assert "ok_codes=(3,)" in r.code
    assert any("run_window" in n for i in r.items for n in i.notes)


def _dbt_model():
    from runmyjobs_to_dagster.model import Call, Chain, Model, Param, ProcessDef, Step
    m = Model()
    m.processes["EXTRACT"] = ProcessDef(name="EXTRACT", type="os", command="echo extract")
    m.processes["JD_dbt_Cloud_Job_Trigger"] = ProcessDef(name="JD_dbt_Cloud_Job_Trigger", type="os", command="x", parameters=[Param("job_id")])
    m.chains["C"] = Chain(name="C", steps=[Step("s1", [Call("extract", "EXTRACT")]),
                                           Step("s2", [Call("dbt", "JD_dbt_Cloud_Job_Trigger", {"job_id": "7"})])])
    return m


def test_dbt_job_in_job_list_becomes_the_mirrored_executable_asset():
    r = convert(_dbt_model(), output="components", dbt_jobs={7: "Nightly Prod - FI"})
    doc = r.files["defs/dbt_cloud/defs.yaml"]
    assert "mirror_jobs: \"executable\"" in doc and "job_selection_include: \"id:7\"" in doc
    assert 'target: "key:Nightly_Prod_FI"' in doc and 'deps: ["c__extract"]' in doc     # the earlier step is attached with post_processing
    assert "run_dbt_cloud" not in r.code                                                # no generated Python trigger
    row = next(i for i in r.items if i.artifact == "Nightly_Prod_FI")
    assert row.expected == {"asset": "Nightly_Prod_FI", "deps": ["c__extract"]}
    assert any(i.kind == "chain" and i.expected["assets"] == ["c__extract", "Nightly_Prod_FI"] for i in r.items)
    assert 'dagster-dbt' not in "".join(r.files.values())


def test_dbt_job_not_in_job_list_becomes_the_trigger_job_asset_not_generated_python():
    r = convert(_dbt_model(), output="components", dbt_jobs={99: "Other"})
    ws = r.files["defs/dbt_cloud/defs.yaml"]
    assert '"mirror_jobs": "executable"' not in ws and "mirror_jobs: \"both\"" in ws
    assert "run_dbt_cloud" not in r.code                                                    # 0.10.207: the registry's asset form replaces the generated trigger step
    doc = next(d for v in r.files.values() for d in v.split("\n---\n") if "DbtCloudTriggerJobComponent" in d)
    assert 'asset_name: "c__dbt"' in doc and "dbt_cloud_job_id: 7" in doc and 'dry_run: "{{ env.RMJ_DRY_RUN == \'1\' }}"' in doc and 'deps: ["c__extract"]' in doc
    assert "DbtCloudResourceComponent" in r.files["defs/integrations/defs.yaml"]


def test_mirrored_key_matches_the_components_sanitiser_and_job_list_loads(tmp_path):
    from runmyjobs_to_dagster.integrations import load_dbt_jobs, mirrored_asset_key
    assert mirrored_asset_key("Nightly Prod - FI") == "Nightly_Prod_FI" and mirrored_asset_key("12 jobs") == "job_12_jobs" and mirrored_asset_key("") == "job"
    p = tmp_path / "j.json"
    p.write_text('[{"id": 7, "name": "A b"}, {"id": "8", "name": null}]', encoding="utf-8")
    assert load_dbt_jobs(p) == {7: "A b", 8: "job_8"}


def test_fetch_dbt_jobs_pages(tmp_path):
    import io, json
    from runmyjobs_to_dagster.fetch import fetch_dbt_jobs
    pages = [{"data": [{"id": i, "name": f"j{i}", "extra": 1} for i in range(100)], "extra": {"pagination": {"total_count": 130}}},
             {"data": [{"id": i, "name": f"j{i}"} for i in range(100, 130)], "extra": {"pagination": {"total_count": 130}}}]
    seen = []

    class R(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def opener(req, timeout=0):
        seen.append(req.full_url)
        assert req.headers["Authorization"] == "Token T"
        return R(json.dumps(pages[len(seen) - 1]).encode())
    out = tmp_path / "d.json"
    assert fetch_dbt_jobs("1", "T", out, opener=opener) == 130 and len(seen) == 2 and "offset=100" in seen[1]
    assert json.loads(out.read_text(encoding="utf-8"))[0] == {"id": 0, "name": "j0"}


def test_file_events_become_sensors_with_their_own_jobs():
    r = convert(load_model(LINEAR), output="components")
    doc = _doc(r, "fin_nightly")
    assert "FilesystemMonitorSensorComponent" in doc and '"^fin_.*\\\\.csv$"' in doc.replace("file_pattern: ", "")
    assert "min_age_seconds: 120" in doc and "min_size_bytes: 1" in doc and "require_stable_size: true" in doc and 'default_status: "stopped"' in doc
    assert "fin_nightly_job_on_fin_file_arrived" in r.files["defs/jobs.py"] and "'fin_nightly'" in r.files["defs/jobs.py"]
    ev = next(i for i in r.items if i.kind == "file_event" and i.source == "FIN_FILE_ARRIVED")
    assert ev.status == CONVERTED and ev.expected == {"sensor": "fin_file_arrived", "job": "fin_nightly_job_on_fin_file_arrived"}
    bare = next(i for i in r.items if i.kind == "file_event" and i.source == "FIN_FILE_NO_CHECKS")
    assert bare.status == REVIEW and any("still being written" in n for n in bare.notes)
    assert "batch_into_one_run: true" in _doc(r, "fin_mixed_retry")


def test_file_events_in_python_output_are_sensors_on_the_generated_job():
    r = convert(load_model(LINEAR), output="python")
    ev = {i.source: i for i in r.items if i.kind == "file_event"}
    assert ev["FIN_FILE_ARRIVED"].status == CONVERTED and ev["FIN_FILE_ARRIVED"].expected == {"sensor": "fin_file_arrived", "job": "fin_nightly"}
    doc = r.files["defs/fin_nightly/components/defs.yaml"]
    assert "FilesystemMonitorSensorComponent" in doc and 'job_name: "fin_nightly"' in doc and "defs/jobs.py" not in r.files
    assert "fin_nightly_job = dg.define_asset_job('fin_nightly'" in r.code


def test_file_event_validation(tmp_path):
    p = tmp_path / "m.yaml"
    p.write_text("process_definitions:\n  - {name: A, type: os, command: x}\nfile_events:\n  - {name: E, target: NOPE, directory: ''}\n", encoding="utf-8")
    with pytest.raises(ModelError) as e:
        load_model(p)
    assert "unknown target" in str(e.value) and "directory is required" in str(e.value)


def test_dbt_jobs_are_one_asset_each_unless_models_are_asked_for():
    off = convert(_dbt_model(), output="components", dbt_jobs={7: "Nightly"}).files["defs/dbt_cloud/defs.yaml"]
    assert 'select: "tag:__never_exists__"' in off and off.count("type: ") == 1
    on = convert(_dbt_model(), output="components", dbt_jobs={7: "Nightly"}, dbt_model_jobs={7}).files["defs/dbt_cloud/defs.yaml"]
    assert "\n  select:" not in on and "post_processing" in on                              # per-model assets stay on, deps still attached


def test_dbt_jobs_split_into_two_components_when_only_some_keep_models():
    from runmyjobs_to_dagster.model import Call, Step
    m = _dbt_model()
    m.chains["C"].steps.append(Step("s3", [Call("dbt2", "JD_dbt_Cloud_Job_Trigger", {"job_id": "8"})]))
    doc = convert(m, output="components", dbt_jobs={7: "A", 8: "B"}, dbt_model_jobs={8}).files["defs/dbt_cloud/defs.yaml"]
    one, two = doc.split("\n---\n")
    assert "id:7" in one and "__never_exists__" in one and "key:A" in one and "key:B" not in one
    assert "id:8" in two and "\n  select:" not in two and "key:B" in two and 'deps: ["A"]' in two


def test_dbt_model_jobs_read_from_job_list(tmp_path):
    from runmyjobs_to_dagster.integrations import load_dbt_model_jobs
    p = tmp_path / "j.json"
    p.write_text('[{"id": 7, "name": "A", "models": true}, {"id": 8, "name": "B"}]', encoding="utf-8")
    assert load_dbt_model_jobs(p) == {7}


CAR_CHAINS = Path(__file__).parent / "fixtures/car_chains"      # a real export: four chains calling each other, built-in no-op steps, wait events


def test_real_chain_export_is_extracted_with_params_events_and_nesting():
    from runmyjobs_to_dagster.extract_car import load_car
    model, warnings = load_car(CAR_CHAINS)
    assert sorted(model.chains) == ["Forecast_Replenishment_Template", "Full_FR_Run", "Process_Negative_Stock_Template", "ReplenishShop"]
    assert set(model.events) == {"WaitForShop1", "WaitForShop2"} and not model.processes
    shops = [c for st in model.chains["Full_FR_Run"].steps for c in st.calls if c.process == "ReplenishShop"]
    assert [c.params for c in shops] == [{"P_AREA": "North"}, {"P_AREA": "South"}]                  # literals set on the call
    assert all(c.param_refs == {"P_REGION": "P_REGION"} for c in shops)                             # taken from the chain's own parameter
    assert [c.wait_events for c in shops] == [[{"event": "WaitForShop1", "clears": True}], [{"event": "WaitForShop2", "clears": True}]]
    assert [p.name for p in model.chains["ReplenishShop"].parameters] == ["P_REGION", "P_AREA"]
    assert not any("not parsed" in w and "EventDefinition" in w for w in warnings)


def test_real_chain_export_converts_with_nested_chains_inlined_and_builtins_as_noops():
    from runmyjobs_to_dagster.extract_car import load_car
    model, _ = load_car(CAR_CHAINS)
    r = convert(model, output="components")
    assert not any(i.caveat == "stub" for i in r.items) and all(i.status != UNMAPPED for i in r.items)
    top = next(i for i in r.items if i.kind == "chain" and i.source == "Forecast_Replenishment_Template")
    assert top.status == REVIEW and any("WaitForShop1" in n and "rmj_event/waitforshop1" in n for n in top.notes)   # the event wait is an external asset
    pre = "forecast_replenishment_template__full_forecast_and_replenishment_run__"
    rows = {i.artifact: i for i in r.items if i.kind == "process_definition"}
    # the steps before the shops are all System_DoNothing (removed): each shop waits only for its own event, and the two run in parallel
    assert rows[pre + "replenish_shop_1__wait_for_truck"].expected["deps"] == ["rmj_event/waitforshop1"]
    assert rows[pre + "replenish_shop_2__wait_for_truck"].expected["deps"] == ["rmj_event/waitforshop2"]
    assert rows["forecast_replenishment_template__process_negative_stock__count_negative_stock"].expected["deps"] == []
    assert rows["forecast_replenishment_template__process_negative_stock__create_pids"].expected["deps"] == ["forecast_replenishment_template__process_negative_stock__count_negative_stock"]
    leaf = next(i for i in r.items if i.source == "Forecast_Replenishment_Template/initialize (System_DoNothing)")
    assert leaf.status == CONVERTED and leaf.artifact == "(none: no-op removed)"
    assert "forecast_replenishment_template__initialize" not in rows and "forecast_replenishment_template__post_pids" not in rows
    # with real steps in place of the placeholders, the order through the chain is kept: both "Nightly Processing" calls follow "Post PIDs"
    full = {i.artifact: i for i in convert(real_steps(load_car(CAR_CHAINS)[0], lambda st, c: True), output="components").items if i.kind == "process_definition"}
    assert full["forecast_replenishment_template__process_negative_stock__count_negative_stock"].expected["deps"] == ["forecast_replenishment_template__post_pids"]
    assert full[pre + "replenish_shop_1__wait_for_truck"].expected["deps"] == [pre + "promotion_forecast", "rmj_event/waitforshop1"]
    standalone = next(i for i in r.items if i.kind == "chain" and i.source == "ReplenishShop")
    assert "TaskChainAssetComponent" in standalone.artifact                                        # the plain linear chain still collapses


CAR_P2P = Path(__file__).parent / "fixtures/car_plan_to_produce"    # real export: inline System_Internal_Chain wrappers, SAP/mail/sleep built-ins, call preconditions
CAR_ISU = Path(__file__).parent / "fixtures/car_isu"                # real export: status handlers (restart, mark completed, raise error), chain waits for an event


def test_inline_chain_definitions_are_their_own_chains_not_flattened_into_the_parent():
    from runmyjobs_to_dagster.extract_car import load_car
    model, _ = load_car(CAR_P2P)
    top = model.chains["Plan_to_Produce_Template"]
    assert [s.name for s in top.steps] == ["Demand Forecasting", "Capacity Planning", "Material Requirements Planning", "Production Scheduling",
                                           "Shop Floor Control", "Update Stakeholders"]
    assert [c.process for c in top.steps[0].calls] == ["System_DoNothing", "System_Internal_Chain164355952"]
    inline = model.chains["System_Internal_Chain164355952"]
    assert inline.inline and [s.name for s in inline.steps][:2] == ["Reset Month", "Export Sales Data"] and not model.chains["Plan_to_Produce_Template"].inline
    assert any(p.name == "To" for p in inline.parameters)
    assert top.notes and any("JobFileSearch" in n for n in top.notes)                       # an output file search is reported, not dropped


def test_inline_chains_run_inlined_and_are_not_converted_on_their_own():
    from runmyjobs_to_dagster.extract_car import load_car
    r = convert(real_steps(load_car(CAR_P2P)[0], lambda st, c: True), output="components")
    assert not any(i.kind == "chain" and i.source.startswith("System_Internal_Chain") for i in r.items)
    rows = {i.artifact: i for i in r.items if i.kind == "process_definition"}
    pre = "plan_to_produce_template__forecast_review__"
    assert rows[pre + "reset_month_to_date_counters"].expected["deps"] == []                       # same first step as "Data Collection": they run in parallel
    assert rows[pre + "export_erp_data"].expected["deps"] == [pre + "reset_month_to_date_counters"]   # order inside the inline chain
    last = pre + "mail_notification"
    assert rows["plan_to_produce_template__capacity_calculation"].expected["deps"] == sorted(
        ["plan_to_produce_template__data_collection_analysis", last])                              # the next step waits for the whole first step, inline chain included
    assert any(a.startswith(pre) for a in rows)


def test_sap_is_a_loud_stub_mail_is_a_real_step_and_sleep_is_a_real_wait():
    from runmyjobs_to_dagster.extract_car import load_car
    r = convert(load_car(CAR_P2P)[0], output="components")
    sap = next(i for i in r.items if i.kind == "process_definition" and "SAP_AbapRun" in i.source)
    assert sap.caveat == "degraded" and sap.status == REVIEW                                      # a real component, but never run against SAP
    sap_yaml = next(v for k, v in r.files.items() if k.endswith("defs.yaml") and "SapJobTriggerAssetComponent" in v)
    assert "RSUSR000" in sap_yaml and "target_type" in sap_yaml and "sap_rfc_resource_key" in sap_yaml
    assert "SapRFCResourceComponent" in r.files["defs/integrations/defs.yaml"]
    py = convert(load_car(CAR_P2P)[0], output="python")
    assert not any(i.caveat == "stub" and "SAP" in i.source for i in py.items)                        # python output writes the same component (no Python form)
    assert "RSUSR000" in "".join(v for k, v in py.files.items() if k.endswith("/components/defs.yaml")) and "SapRFCResourceComponent" in py.files["defs/integrations/defs.yaml"]
    mail_yaml = next(d for v in r.files.values() for d in v.split("\n---\n") if "EmailSendAssetComponent" in d and "F&R Data Incomplete" in d)
    assert 'to_env_var: "RMJ_MAIL_' in mail_yaml and "\n  to:" not in mail_yaml                 # the caller supplied the recipient: env var or run config, no run_mail step
    assert "run_mail(" not in r.code and "SMTP_HOST" in " ".join(n for i in r.items for n in i.notes)
    assert any("run config ops." in n for i in r.items for n in i.notes if "System_Mail_Send" in i.source)
    assert not any("System_Mail_Send" in i.source and i.caveat == "stub" for i in r.items)
    assert "run_mail(context" in py.code and "F&R Data Incomplete" in py.code                      # python output keeps the generated step
    waits = [d for v in r.files.values() for d in v.split("\n---\n") if d.startswith("type: dagster_community_components.WaitUntilAssetComponent")]
    assert waits and all('delay_seconds: 5' in d for d in waits)                                      # the export writes MilliSeconds 5000: real waits
    assert not any(i.artifact == "(none: no-op removed)" for i in r.items if i.source.endswith("(System_Sleep)"))


def test_run_mail_sends_html_over_smtp_and_fails_loudly_without_recipient_or_host(monkeypatch):
    import smtplib
    from runmyjobs_to_dagster.runtime import RUNTIME_SOURCE
    ns: dict = {}
    exec(RUNTIME_SOURCE, ns)
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=0): sent["conn"] = (host, port)
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self): sent["tls"] = True
        def login(self, u, p): sent["login"] = (u, p)
        def send_message(self, m): sent["msg"] = m

    class Ctx:
        log = type("L", (), {"info": staticmethod(lambda *a: None)})

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.delenv("RMJ_DRY_RUN", raising=False)
    for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_STARTTLS"):
        monkeypatch.delenv(k, raising=False)
    import dagster as dg
    with pytest.raises(dg.Failure, match="no recipient"):
        ns["run_mail"](Ctx, {"Subject": "x"})
    with pytest.raises(dg.Failure, match="SMTP_HOST"):
        ns["run_mail"](Ctx, {"To": "a@x.com", "Subject": "x"})
    monkeypatch.setenv("SMTP_HOST", "mail.example")
    monkeypatch.setenv("SMTP_USER", "u")
    monkeypatch.setenv("SMTP_PASSWORD", "pw")
    ns["run_mail"](Ctx, {"To": "a@x.com; b@x.com", "Subject": "F&R Data Incomplete", "Text": "<html>Dear user,<br></html>"})
    m = sent["msg"]
    assert sent["conn"] == ("mail.example", 587) and sent["tls"] and sent["login"] == ("u", "pw")
    assert m["To"] == "a@x.com, b@x.com" and m["Subject"] == "F&R Data Incomplete" and m.get_body(("html",)).get_content().strip().startswith("<html>")
    monkeypatch.setenv("RMJ_DRY_RUN", "1")
    sent.clear()
    ns["run_mail"](Ctx, {"To": "a@x.com"})                          # a dry run sends nothing
    assert "msg" not in sent


def test_call_preconditions_are_reported_not_dropped():
    from runmyjobs_to_dagster.extract_car import load_car
    model, _ = load_car(CAR_P2P)
    calls = [c for ch in model.chains.values() for st in ch.steps for c in st.calls if c.precondition]
    assert calls and calls[0].precondition["time_window"] and calls[0].precondition["status"] == "IsOpen"
    r = convert(real_steps(model, lambda st, c: bool(c.precondition or st.precondition)), output="components")
    said = [n for i in r.items for n in i.notes if "time window System_" in n]
    assert len(said) == 4 and all("enforced as run_window" in n and "not enforced" not in n for n in said)     # month windows too, since 0.10.227


def test_numeric_looking_values_never_reach_string_fields_as_numbers():
    from runmyjobs_to_dagster.convert import _coerces, _tag_value
    assert all(_coerces(v) for v in ("5000", "False", "1.5", "0x10", "1e3", " 7", "[1]")) and not any(_coerces(v) for v in ("007", "true", "null", "yes", "today", "12:30"))
    assert _tag_value("2025") == "v2025" and _tag_value("a b") == "a.b"
    from runmyjobs_to_dagster.model import Call, Chain, Model, Param, ProcessDef, Step
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="os", command="run $n", application="2025", parameters=[Param("n", default="5000"), Param("who", default="me")])
    m.chains["C"] = Chain(name="C", steps=[Step("s", [Call("p", "P")])])
    doc = convert(m, output="components", chains="assets").files["defs/c/defs.yaml"]
    assert 'env_vars: {"RMJ_PARAM_WHO": "me"}' in doc                      # the numeric parameter is exported in the command instead
    assert "export RMJ_PARAM_N=5000" in doc and 'runmyjobs_application": "v2025"' in doc


def test_status_handlers_from_a_real_export():
    from runmyjobs_to_dagster.extract_car import load_car
    model, _ = load_car(CAR_ISU)
    h = lambda chain, step: next(s for s in model.chains[chain].steps if s.name == step).status_handlers
    assert h("IS_2_Meter_Template", "Load Files from External Readers") == [{"status": "Error", "action": "mark_completed"}]
    assert h("IS_3_DailyBilling_Template", "Mass Activity Update")[0] == {"status": "Error", "action": "raise_error", "message": "Mass Activity Update failed", "return_code": "10"}
    assert h("IS_4_BankInclearing_Template", "FICA Clearing Locks") == [{"status": "Error", "action": "restart_step", "max": None}]      # no RestartCount in the export
    assert model.chains["IS_1A_Read_Bill_Template"].wait_events == [{"event": "Start_ISU_Processing", "clears": False, "auto_submit": "Never"}]   # the chain waits for an event before it starts


def test_status_handlers_are_applied_in_both_outputs():
    from runmyjobs_to_dagster.extract_car import load_car
    model, _ = load_car(CAR_ISU)
    real_steps(model, lambda st, c: bool(st.status_handlers))
    comp = convert(model, output="components", chains="assets")
    docs = "\n".join(comp.files[k] for k in comp.files if k.endswith("defs.yaml"))
    assert "continue_on_failure: true" in docs and "RunMyJobs marks this step completed on error" not in docs      # mark completed: 0.10.227 field, no bash wrapper
    assert 'asset_name: "is_4_bankinclearing_template__fica_clearing_locks"' in docs and "retry_policy_max_retries" not in docs      # no count in the export: none invented
    py = convert(model, output="python")
    assert "ignore_failure=True" in py.code
    rows = {i.artifact: i for i in py.items if i.kind == "process_definition"}
    assert any("raises 'Mass Activity Update failed'" in n for i in py.items for n in i.notes)
    assert any(any("on Error RunMyJobs marks this step completed" in n for n in i.notes) for i in rows.values())


def test_every_real_export_converts_with_no_hard_error_and_valid_python():
    from runmyjobs_to_dagster.extract_car import load_car
    for path in (CAR_CHAINS, CAR_P2P, CAR_ISU):
        model, _ = load_car(path)
        for mode in ("python", "components"):
            r = convert(model, output=mode)
            compile(r.code, "x", "exec")
            assert r.items and all(i.status in (CONVERTED, REVIEW, UNMAPPED) for i in r.items)


def test_unresolved_chain_parameters_become_run_config_in_python_output():
    from runmyjobs_to_dagster.extract_car import load_car
    from runmyjobs_to_dagster.runtime import RUNTIME_SOURCE
    r = convert(load_car(CAR_P2P)[0], output="python")
    compile(r.code, "<generated>", "exec")
    assert "(dg.Config)" in r.code and "rmj_config(" in r.code and "config: " in r.code
    ns: dict = {}
    exec(RUNTIME_SOURCE, ns)

    class C:
        def model_dump(self): return {"P_REGION": "WEST", "P_X": ""}
    assert ns["rmj_config"]({"P_REGION": "EAST", "P_X": "d"}, C()) == {"P_REGION": "WEST", "P_X": "d"}


def test_mail_with_a_fixed_recipient_becomes_the_email_component_and_without_one_stays_a_run_config_step():
    from runmyjobs_to_dagster.extract_car import load_car
    model, _ = load_car(CAR_P2P)
    for ch in model.chains.values():
        for st in ch.steps:
            for c in st.calls:
                if c.process == "System_Mail_Send":
                    c.params["To"] = "ops@example.com; data@example.com"
                    c.param_refs.pop("To", None)
    r = convert(model, output="components")
    text = "\n".join(v for k, v in r.files.items() if k.endswith("defs.yaml"))
    assert "EmailSendAssetComponent" in text and "to_env_var" not in text and "ops@example.com" in text and "data@example.com" in text and "SMTPResourceComponent" in text
    assert "run_mail(" not in r.code


def test_report_ends_with_per_chain_questions_the_export_cannot_answer():
    from runmyjobs_to_dagster.extract_car import load_car
    r = convert(load_car(CAR_P2P)[0], output="components")
    md = render_report(r)
    assert "## Needs your input" in md and "### Plan_to_Produce_Template" in md
    qs = " ".join(r.questions["Plan_to_Produce_Template"])
    assert "SAP system and client" in qs and "Who receives the emails" in qs and "Who owns this chain" in qs
    assert "When does this chain run?" in qs                      # the export holds no submit frame for it


def test_manifest_keeps_the_questions_so_the_report_command_reproduces_them():
    from runmyjobs_to_dagster import manifest as mf
    from runmyjobs_to_dagster.extract_car import load_car
    m = mf.build_manifest(convert(load_car(CAR_P2P)[0], output="components"))
    assert "## Needs your input" in mf.render_report(m)


# ---- registry 0.10.206 and 0.10.207 adoption: run on Dagster, not only read -------------------------------------------------------------------------

def _run_in_project(project, script, env=None):
    """Load a generated project with dagster in a subprocess (this interpreter) and run `script`, which sees `defs`; returns stdout."""
    import os, subprocess, sys
    pre = ("import warnings, sys; warnings.filterwarnings('ignore'); sys.path.insert(0, 'src')\n"
           "from pathlib import Path\nimport dagster as dg\n"
           "import dagster.components.core.load_defs as _ld\n_ld.get_library_json_enriched_defs = lambda tree: dg.Definitions(component_tree=tree)\n"   # not the UI catalogue
           "pkg = next(p for p in Path('src').iterdir() if (p / 'defs').is_dir())\n"
           "defs = dg.load_from_defs_folder(path_within_project=pkg)\njob = defs.get_implicit_global_asset_job_def()\n")
    e = {k: v for k, v in os.environ.items() if k != "RMJ_DRY_RUN"}
    e.update(env or {})
    r = subprocess.run([sys.executable, "-c", pre + script], cwd=project, capture_output=True, text=True, env=e, encoding="utf-8")
    assert r.returncode == 0, r.stderr[:3000] + r.stderr[-1500:]
    return "\n".join(ln for ln in r.stdout.splitlines() if ln.startswith("OUT "))


def _project(tmp_path, model, pkg="demo"):
    from runmyjobs_to_dagster.convert import write_project
    write_project(convert(model, output="components", pkg=pkg), tmp_path / "out", pkg)
    return tmp_path / "out"


def test_dry_run_switch_is_the_registry_field_and_toggles_with_the_environment(tmp_path):
    m = Model()
    m.processes["Q"] = ProcessDef(name="Q", type="sql", command="select 1", connection="nope")
    proj = _project(tmp_path, m)
    script = "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n"
    assert _run_in_project(proj, script, {"RMJ_DRY_RUN": "1"}) == "OUT True"        # rendered, not executed: no connection needed
    assert _run_in_project(proj, script) == "OUT False"                               # unset: the SQL really runs and fails on the missing RMJ_CONN_NOPE


def test_excluded_dates_skip_instead_of_failing_and_other_dates_run(tmp_path):
    import datetime
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    ma, mb = tmp_path / "a", tmp_path / "b"
    m = Model()
    m.processes["A"] = ProcessDef(name="A", type="os", command=_touch(ma), run_window="00:00-24:00 UTC", run_window_exclude_dates=[today])
    m.processes["B"] = ProcessDef(name="B", type="os", command=_touch(mb), run_window="00:00-24:00 UTC", run_window_exclude_dates=["2000-01-01"])
    proj = _project(tmp_path, m)
    assert "run_window_exclude_dates" in "".join(p.read_text(encoding="utf-8") for p in proj.rglob("defs.yaml"))
    assert _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n") == "OUT True"
    assert not ma.exists() and mb.exists()


def test_task_chain_takes_the_excluded_dates_and_loader_validates_them(tmp_path):
    import datetime
    from runmyjobs_to_dagster.loader import ModelError
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    mk = tmp_path / "step"
    m = Model()
    m.processes["S"] = ProcessDef(name="S", type="os", command=f"touch {mk}")
    m.chains["CH"] = Chain(name="CH", run_window="00:00-24:00 UTC", run_window_exclude_dates=[today], steps=[Step(name="s", calls=[Call(name="c", process="S")])])
    proj = _project(tmp_path, m)
    assert "TaskChainAssetComponent" in "".join(p.read_text(encoding="utf-8") for p in proj.rglob("defs.yaml"))
    assert _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n") == "OUT True"
    assert not mk.exists()
    bad = tmp_path / "bad.yaml"
    bad.write_text("process_definitions:\n  - {name: P, type: os, command: x, run_window_exclude_dates: ['25/12/2026']}\n"
                   "  - {name: Q, type: os, command: x, run_window_exclude_dates: [2026-12-25]}\n", encoding="utf-8")
    with pytest.raises(ModelError) as e:
        load_model(bad)
    assert "ISO dates" in str(e.value) and "needs a run_window" in str(e.value)


def test_named_calendar_rules_in_the_exclude_dates_are_passed_through_and_evaluated_by_the_component_since_0_10_210(tmp_path):
    """Open in 0.10.209 (the components rejected them at validation, so the loader demanded explicit dates), closed in 0.10.210. RUN: the project built from named rules loads
    and runs on the installed registry, and the component's own window check (called on fixed dates, so the test does not depend on today) excludes exactly the dates each rule names.
    Anything outside the 0.10.227 vocabulary (a holiday calendar written as a rule) is still rejected by the loader with a message."""
    import datetime
    import importlib
    from runmyjobs_to_dagster.loader import ModelError
    rules = ["month_end", "month_start", "first_business_day", "last_business_day", "weekend"]
    mk = tmp_path / "ran"
    m = Model()
    m.processes["A"] = ProcessDef(name="A", type="os", command=f"touch {mk}", run_window="00:00-24:00 UTC", run_window_exclude_dates=rules)
    proj = _project(tmp_path, m)
    text = "".join(p.read_text(encoding="utf-8") for p in proj.rglob("defs.yaml"))
    assert all(r in text for r in rules)
    out = _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n")
    assert out == "OUT True"                                                                          # loads and succeeds (skips on a month-end, weekend... day, runs otherwise)
    comp = importlib.import_module("dagster_community_components.assets.infrastructure.shell_command_asset.component")
    expected = {"2026-12-31": {"month_end", "last_business_day"}, "2026-12-26": {"weekend"}, "2027-01-01": {"month_start", "first_business_day"}, "2026-10-30": {"last_business_day"}, "2026-12-09": set()}
    for day, hits in expected.items():
        ts = datetime.datetime.fromisoformat(day + "T12:00:00+00:00").timestamp()
        assert {r for r in rules if comp._is_in_run_window(ts, "00:00-24:00 UTC", [r]) is False} == hits, day
    bad = tmp_path / "bad.yaml"
    bad.write_text("process_definitions:\n  - {name: P, type: os, command: x, run_window: '00:00-24:00 UTC', run_window_exclude_dates: [Saturdays]}\n"
                   "  - {name: Q, type: os, command: x, run_window: '00:00-24:00 UTC', run_window_exclude_dates: ['holiday:us']}\n", encoding="utf-8")
    with pytest.raises(ModelError) as e:
        load_model(bad)
    assert "'Saturdays'" in str(e.value) and "holiday:us" in str(e.value)        # 'Sat' is a rule since 0.10.227; a calendar by name goes in run_window_holiday_calendar
    ok = tmp_path / "ok.yaml"
    ok.write_text("process_definitions:\n  - {name: P, type: os, command: x, run_window: '00:00-24:00 UTC', run_window_exclude_dates: [month_end, 2026-12-25]}\n", encoding="utf-8")
    assert load_model(ok).processes["P"].run_window_exclude_dates == ["month_end", "2026-12-25"]


def test_runtime_mail_recipient_resolves_from_run_config_or_env_and_fails_loudly_with_neither(tmp_path):
    m = Model()
    m.processes["System_Mail_Send"] = ProcessDef(name="System_Mail_Send", type="mail")
    m.chains["CH"] = Chain(name="CH", parameters=[Param("To")], steps=[Step(name="s", calls=[
        Call(name="note", process="System_Mail_Send", param_refs={"To": "To"}, params={"Subject": "done", "Text": "ok"})])])
    proj = _project(tmp_path, m)
    text = "".join(p.read_text(encoding="utf-8") for p in proj.rglob("defs.yaml"))
    assert 'to_env_var: "RMJ_MAIL_CH__NOTE_TO"'.replace("CH__NOTE", "CH_NOTE") in text and "run_mail" not in "".join(p.read_text(encoding="utf-8") for p in proj.rglob("*.py") if p.name != "runtime.py")
    script = ("k = dg.AssetKey('ch__note')\n"
              "def go(**kw):\n    return job.execute_in_process(asset_selection=[k], raise_on_error=False, **kw).success\n"
              "print('OUT', go(), go(run_config={'ops': {k.to_python_identifier(): {'config': {'to': ['a@x.com']}}}}))\n")
    assert _run_in_project(proj, script, {"RMJ_DRY_RUN": "1"}) == "OUT False True"          # neither: clear failure; run config: sends (dry run)
    assert _run_in_project(proj, script.replace("print('OUT', go(), ", "print('OUT', "), {"RMJ_DRY_RUN": "1", "RMJ_MAIL_CH_NOTE_TO": "a@x.com, b@x.com"}).startswith("OUT True")


def test_mail_whose_body_is_supplied_at_run_time_is_the_component_with_no_static_body():
    m = Model()
    m.processes["System_Mail_Send"] = ProcessDef(name="System_Mail_Send", type="mail")
    m.chains["CH"] = Chain(name="CH", parameters=[Param("Text")], steps=[Step(name="s", calls=[
        Call(name="note", process="System_Mail_Send", param_refs={"Text": "Text"}, params={"To": "a@x.com", "Subject": "s"})])])
    r = convert(m, output="components")
    assert "run_mail(" not in r.code                                # 0.10.207: the component takes body / html_body from run config
    doc = next(d for v in r.files.values() for d in v.split("\n---\n") if "EmailSendAssetComponent" in d)
    assert "body:" not in doc and "html_body:" not in doc and "ops.ch__note.config.body" in " ".join(n for i in r.items for n in i.notes) + str(r.items)
    ph = Model()
    ph.processes["System_Mail_Send"] = ProcessDef(name="System_Mail_Send", type="mail")
    ph.chains["CH"] = Chain(name="CH", steps=[Step(name="s", calls=[Call(name="note", process="System_Mail_Send", params={"To": "a@x.com", "Subject": "s", "Text": "Job $JobId done"})])])
    assert "run_mail(" in convert(ph, output="components").code      # a body with a $placeholder only a run-time value could fill still needs the generated step


def test_gate4_refuses_a_registry_component_without_the_dry_run_switch(tmp_path):
    from runmyjobs_to_dagster.validate import execute
    d = tmp_path / "src/p/defs/x"
    d.mkdir(parents=True)
    (d / "defs.yaml").write_text("type: dagster_community_components.ShellCommandAssetComponent\nattributes:\n  asset_name: a\n  command: echo hi\n", encoding="utf-8")
    res = execute(tmp_path)
    assert "no dry_run switch" in res.problem and not res.ran


def test_env_names_find_the_mail_env_vars_and_the_dry_run_switch(tmp_path):
    from runmyjobs_to_dagster.cutover import describe, env_names
    proj = _project(tmp_path, Model(processes={"S": ProcessDef(name="S", type="os", command="echo")}))
    (proj / "src/demo/defs/m").mkdir()
    (proj / "src/demo/defs/m/defs.yaml").write_text('type: dagster_community_components.EmailSendAssetComponent\nattributes:\n  to_env_var: "RMJ_MAIL_X_TO"\n  subject_env_var: "RMJ_MAIL_X_SUBJECT"\n', encoding="utf-8")
    names = env_names(proj)
    assert "RMJ_MAIL_X_TO" in names and "RMJ_MAIL_X_SUBJECT" in names and "RMJ_DRY_RUN" in names
    assert "email_send_asset" in describe("RMJ_MAIL_X_TO")[1]


def test_unparsed_object_types_become_manifest_units_instead_of_stderr_warnings(tmp_path):
    from runmyjobs_to_dagster import manifest as mf
    src = tmp_path / "car/TimeWindow"
    src.mkdir(parents=True)
    (src / "GLOBAL.Month_End.xml").write_text("<TimeWindow><Name>Month_End</Name></TimeWindow>", encoding="utf-8")
    (tmp_path / "car/Whatever").mkdir()
    (tmp_path / "car/Whatever/a.xml").write_text("<Whatever><Name>W1</Name></Whatever>", encoding="utf-8")
    from runmyjobs_to_dagster.extract_car import load_car
    model, warns = load_car(tmp_path / "car")
    assert model.unparsed == {"TimeWindow": ["Month_End"], "Whatever": ["W1"]}
    r = convert(model, output="components")
    units = [i for i in r.items if i.kind == "unparsed_object"]
    assert len(units) == 2 and all(i.status == UNMAPPED and i.caveat == "stub" for i in units)
    assert any("run_window_exclude_dates" in " ".join(i.notes) for i in units)
    done, ok = mf.summary(mf.build_manifest(r))
    assert not ok and "unparsed_object" in done                      # pending until a person ports or defers it


# ---- registry 0.10.207: dbt Cloud trigger asset and run-time mail body, run on Dagster with mocked HTTP and a fake SMTP --------------------------------------------------

_FAKE_DBT = """
import requests, json
calls = []
state = {"polls": 0, "status": 10}
class R:
    def __init__(s, data): s._d = data; s.status_code = 200; s.text = json.dumps(data)
    def json(s): return s._d
    def raise_for_status(s): pass
def fake(method, url, **kw):
    calls.append((method, url, kw.get('headers', {}).get('Authorization'), kw.get('json')))
    if '/run/' in url:
        return R({'data': {'id': 99, 'status': 1, 'href': 'https://cloud.getdbt.com/run/99'}})
    if '/runs/99/artifacts' in url:
        return R({'results': [], 'metadata': {}, 'elapsed_time': 0, 'args': {}})
    if '/runs/99' in url:
        state['polls'] += 1
        return R({'data': {'id': 99, 'status': state['status'], 'status_humanized': 'Success' if state['status'] == 10 else 'Running', 'href': 'https://cloud.getdbt.com/run/99', 'is_complete': state['status'] == 10,
                       'job': {'id': 7, 'name': 'nightly'}, 'trigger': {}, 'run_steps': [], 'job_id': 7}})
    return R({'data': {}})
requests.request = fake
requests.sessions.Session.request = lambda self, method, url, **kw: fake(method, url, **kw)
"""


def _dbt_project(tmp_path, timeout=None, queue="", retries=None):
    m = Model()
    m.processes["EXTRACT"] = ProcessDef(name="EXTRACT", type="os", command="echo extract")
    m.processes["JD_dbt_Cloud_Job_Trigger"] = ProcessDef(name="JD_dbt_Cloud_Job_Trigger", type="os", command="x", parameters=[Param("job_id")], timeout_seconds=timeout, queue=queue,
                                                         max_starts=(retries or 0) + 1)
    m.chains["C"] = Chain(name="C", steps=[Step("s1", [Call("extract", "EXTRACT")]), Step("s2", [Call("dbt", "JD_dbt_Cloud_Job_Trigger", {"job_id": "7"})])])
    proj = _project(tmp_path, m)
    (proj / "src/demo/defs/dbt_cloud/defs.yaml").unlink()          # the workspace component lists the account's jobs over the API at load: out of this test, which runs the trigger asset
    return proj


def test_dbt_cloud_step_runs_through_the_trigger_job_asset_with_the_resource_and_the_runmyjobs_semantics(tmp_path):
    proj = _dbt_project(tmp_path, timeout=3600, queue="Batch", retries=2)
    yml = "\n".join(p.read_text(encoding="utf-8") for p in proj.rglob("defs.yaml"))
    assert "dbt_cloud_job_id: 7" in yml and 'pool: "batch"' in yml and "retry_policy_max_retries: 2" in yml and "step_timeout_seconds: 3600" in yml and "poll_timeout_seconds: 3600" in yml
    env = {"DBT_CLOUD_TOKEN": "tok", "DBT_CLOUD_ACCOUNT_ID": "12"}
    script = (_FAKE_DBT + "k = dg.AssetKey('c__dbt')\n"
              "ad = defs.get_assets_def(k)\nop = ad.op\n"
              "print('OUT', op.pool, op.retry_policy.max_retries, op.tags.get('dagster/max_runtime'), sorted(x.to_user_string() for x in ad.asset_deps[k]))\n"
              "r = job.execute_in_process(asset_selection=[k], raise_on_error=False)\n"
              "print('OUT', r.success, [c[:3] for c in calls][:2], state['polls'] > 0)\n")
    out = _run_in_project(proj, script, {**env}).splitlines()
    assert out[0] == "OUT batch 2 3600 ['c__extract']"
    assert out[1].startswith("OUT True") and "POST" in out[1] and "/jobs/7/run/" in out[1] and "Bearer tok" in out[1] and out[1].endswith("True")
    dry = _run_in_project(proj, script, {**env, "RMJ_DRY_RUN": "1"}).splitlines()
    assert dry[1].startswith("OUT True []")                                                # a dry run makes no HTTP call


def test_dbt_cloud_host_comes_from_dbt_cloud_host_and_the_token_is_not_needed_at_load_since_0_10_209(tmp_path):
    proj = _dbt_project(tmp_path)
    yml = "\n".join(p.read_text(encoding="utf-8") for p in proj.rglob("defs.yaml"))
    assert "dbt_cloud_host:" in yml and "env.DBT_CLOUD_HOST" in yml
    script = (_FAKE_DBT + "k = dg.AssetKey('c__dbt')\n"
              "r = job.execute_in_process(asset_selection=[k], raise_on_error=False)\n"
              "print('OUT', r.success, [c[1] for c in calls][:1])\n")
    out = _run_in_project(proj, script, {"DBT_CLOUD_TOKEN": "tok", "DBT_CLOUD_ACCOUNT_ID": "12", "DBT_CLOUD_HOST": "https://emea.example.com/"})
    assert out.startswith("OUT True") and "https://emea.example.com/" in out                 # the host reaches the request URL (mocked HTTP; the generated Python step honoured DBT_CLOUD_HOST too)
    out = _run_in_project(proj, script, {"DBT_CLOUD_ACCOUNT_ID": "12", "RMJ_DRY_RUN": "1"})   # no DBT_CLOUD_TOKEN at all: the project loads and a dry run succeeds (0.10.207: KeyError at load)
    assert out.startswith("OUT True []")


def test_dbt_cloud_poll_timeout_is_enforced_by_the_component_and_the_run_fails_loudly(tmp_path):
    proj = _dbt_project(tmp_path, timeout=1)
    script = (_FAKE_DBT.replace("state = {\"polls\": 0, \"status\": 10}", "state = {\"polls\": 0, \"status\": 3}") + "k = dg.AssetKey('c__dbt')\n"
              "r = job.execute_in_process(asset_selection=[k], raise_on_error=False)\n"
              "errs = [str(getattr(e.event_specific_data, 'error', '') or '') for e in r.all_events if e.is_failure]\n"
              "print('OUT', r.success, any('imeout' in x or 'timed out' in x.lower() for x in errs), state['polls'] > 0)\n")
    assert _run_in_project(proj, script, {"DBT_CLOUD_TOKEN": "tok", "DBT_CLOUD_ACCOUNT_ID": "12"}) == "OUT False True True"


def _fake_smtp_script(extra=""):
    return ("import smtplib\nsent = []\n"
            "class S:\n    def __init__(s, *a, **k): s.a = a\n    def __enter__(s): return s\n    def __exit__(s, *e): return False\n"
            "    def starttls(s, *a, **k): pass\n    def login(s, *a): pass\n    def ehlo(s, *a): pass\n    def quit(s): pass\n"
            "    def send_message(s, m, *a, **k): sent.append(m)\n    def sendmail(s, f, t, msg, *a, **k): sent.append(msg)\n"
            "smtplib.SMTP = S\nsmtplib.SMTP_SSL = S\n" + extra)


def test_mail_with_a_run_time_body_sends_what_run_config_supplies_and_fails_without_one(tmp_path):
    m = Model()
    m.processes["System_Mail_Send"] = ProcessDef(name="System_Mail_Send", type="mail")
    m.chains["CH"] = Chain(name="CH", parameters=[Param("Text")], steps=[Step(name="s", calls=[
        Call(name="note", process="System_Mail_Send", param_refs={"Text": "Text"}, params={"To": "a@x.com", "Subject": "done"})])])
    proj = _project(tmp_path, m)
    script = (_fake_smtp_script() + "k = dg.AssetKey('ch__note')\n"
              "def go(cfg=None):\n    n = len(sent)\n"
              "    rc = {'ops': {k.to_python_identifier(): {'config': cfg}}} if cfg else None\n"
              "    ok = job.execute_in_process(asset_selection=[k], raise_on_error=False, run_config=rc).success\n"
              "    return ok, len(sent) - n, (str(sent[-1].get_body(('plain',)).get_content()).strip() if ok and len(sent) > n and hasattr(sent[-1], 'get_body') and sent[-1].get_body(('plain',)) else None)\n"
              "print('OUT', go(), go({'body': 'hello from caller'}))\n")
    env = {"SMTP_HOST": "mail.example", "SMTP_USER": "u", "SMTP_PASSWORD": "pw"}
    assert _run_in_project(proj, script, env) == "OUT (False, 0, None) (True, 1, 'hello from caller')"      # no body anywhere: a clear failure and no mail; run config: sent
    assert _run_in_project(proj, script, {**env, "RMJ_DRY_RUN": "1"}).startswith("OUT (False, 0, None) (True, 0, None)")      # a dry run resolves the body and sends nothing
