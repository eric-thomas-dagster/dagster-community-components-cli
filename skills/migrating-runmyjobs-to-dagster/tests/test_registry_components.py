"""More constructs on registry components: the SAP ABAP variant, time-window preconditions as run_window, last-day / business-day schedules
through cron_schedule's calendar_condition, registry components inside python output, and the script types the extractor now maps."""

import datetime
import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from runmyjobs_to_dagster.convert import CONVERTED, REVIEW, UNMAPPED, _precondition_window, convert, write_project
from runmyjobs_to_dagster.cron import calendar_condition, element_to_cron
from runmyjobs_to_dagster.extract_car import load_car
from runmyjobs_to_dagster.extract_rest import load_rest
from runmyjobs_to_dagster.loader import load_model
from runmyjobs_to_dagster.model import Call, Chain, Model, Param, ProcessDef, Schedule, Step


def _touch(path) -> str:
    """A command that creates `path`, on any OS (the shell component runs commands through the platform's shell)."""
    return f'"{sys.executable}" -c "open(r\'{path}\', \'w\').close()"'

FIX = Path(__file__).parent / "fixtures"
CAR_P2P, CAR_ISU, CAR_TYPES = FIX / "car_plan_to_produce", FIX / "car_isu", FIX / "car_types"
SAMPLE = Path(__file__).parent.parent / "src/runmyjobs_to_dagster/samples/sample_model.yaml"
LINEAR = FIX / "linear_chain.yaml"


def _docs(result, typ: str) -> list[dict]:
    return [yaml.safe_load(d) for k, v in result.files.items() if k.endswith("defs.yaml") for d in v.split("\n---\n") if f".{typ}\n" in d.split("\n", 1)[0] + "\n"]


def _run_in_project(project, script, env=None):
    import os
    import subprocess
    pre = ("import warnings, sys; warnings.filterwarnings('ignore'); sys.path.insert(0, 'src')\n"
           "from pathlib import Path\nimport dagster as dg\n"
           "import dagster.components.core.load_defs as _ld\n_ld.get_library_json_enriched_defs = lambda tree: dg.Definitions(component_tree=tree)\n"   # not the UI catalogue
           "pkg = next(p for p in Path('src').iterdir() if (p / 'defs').is_dir())\n"
           "defs = dg.load_from_defs_folder(path_within_project=pkg)\njob = defs.get_implicit_global_asset_job_def()\n")
    e = {k: v for k, v in os.environ.items() if k != "RMJ_DRY_RUN"}
    e.update(env or {})
    r = subprocess.run([sys.executable, "-c", pre + script], cwd=project, capture_output=True, text=True, env=e, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-2500:]
    return [ln[4:] for ln in r.stdout.splitlines() if ln.startswith("OUT ")]


def _project(tmp_path, model, output, pkg="demo"):
    out = tmp_path / output
    write_project(convert(model, output=output, pkg=pkg), out, pkg)
    return out


# ---- 1. SAP_AbapRun: the ABAP variant reaches the component -----------------------------------------------------------------------------------------

def test_every_abap_variant_in_the_fixture_reaches_the_sap_component_in_both_outputs():
    model, _ = load_car(CAR_P2P)
    want = sorted(c.params["ABAP_VARIANT_NAME"] for ch in model.chains.values() for st in ch.steps for c in st.calls
                  if c.process == "SAP_AbapRun" and c.params.get("ABAP_VARIANT_NAME"))
    assert want == ["DEMO", "DEMO1", "DEMO2"]                                     # 3 of the 7 SAP_AbapRun calls set a variant
    for output in ("components", "python"):
        r = convert(model, output=output)
        abap = [d["attributes"] for d in _docs(r, "SapJobTriggerAssetComponent") if d["attributes"]["target_type"] == "background_job"]
        assert len(abap) == 7
        assert sorted(a["variant_name"] for a in abap if "variant_name" in a) == want
        assert all(a["program_name"] for a in abap)
        assert any("ABAP variant 'DEMO1' is passed as variant_name" in n for i in r.items for n in i.notes)


def test_sap_parameters_the_component_cannot_take_are_named_not_dropped():
    m = Model()
    m.chains["C"] = Chain(name="C", steps=[Step(name="s", calls=[Call(name="c", process="SAP_AbapRun",
                                                                       params={"JOBNAME": "J", "ABAP_PROGRAM_NAME": "P", "PRINTER": "LP01"})])])
    r = convert(m, output="components")
    assert any("PRINTER are not passed" in n for i in r.items for n in i.notes)


# ---- 2. time-window preconditions ---------------------------------------------------------------------------------------------------------------------

def test_precondition_windows_map_only_what_run_window_expresses_exactly():
    w, n = _precondition_window({"time_window": "System_Week_Friday", "status": "IsOpen", "time_zone": "Europe/London"}, "x")
    assert w.run_window == "00:00-24:00 Europe/London fri" and "enforced as run_window" in n
    w, n = _precondition_window({"time_window": "System_Week_WorkDays", "status": "IsOpen", "time_zone": "CET"}, "x")
    assert w.run_window == "00:00-24:00 Europe/Brussels mon,tue,wed,thu,fri" and "CET is written as Europe/Brussels" in n
    assert _precondition_window({"time_window": "System_Week_WorkDays", "status": "IsClosed", "time_zone": "UTC"}, "x")[0].run_window == "00:00-24:00 UTC sat,sun"
    w, n = _precondition_window({"time_window": "System_Month_LastWorkDay", "status": "IsOpen", "time_zone": "CET"}, "x")        # 0.10.227: run_window_only_on
    assert (w.run_window, w.only_on) == ("00:00-24:00 Europe/Brussels", ("last_business_day",)) and "not enforced" not in n
    for pre, why in (({"time_window": "System_Month_End", "status": "IsOpen"}, "time zone"),
                     ({"time_window": "BIZ"}, "custom time window"),
                     ({"time_window": "System_Week_Friday", "status": "IsOpen", "time_zone": "Mars/Olympus_Mons_Standard"}, "not an IANA name"),
                     ({"time_window": "System_Week_Friday", "status": "IsOpen"}, "time zone"),
                     ({"expression": "false"}, "expression 'false'")):
        w, n = _precondition_window(pre, "the call")
        assert w is None and "not enforced" in n and why in n, (pre, n)
    assert _precondition_window(None, "x")[0].run_window == "" and _precondition_window(None, "x")[1] == ""


def test_fixture_week_and_month_preconditions_are_enforced():
    from test_convert import real_steps          # the gated calls are System_DoNothing placeholders (no-ops, removed): give them a real step
    gated = lambda st, c: bool(c.precondition or st.precondition)
    for output in ("components", "python"):
        isu = convert(real_steps(load_car(CAR_ISU)[0], gated), output=output)
        fri = [d["attributes"] for typ in ("ShellCommandAssetComponent", "TaskChainAssetComponent") for d in _docs(isu, typ) if d["attributes"].get("run_window")]
        # (in components output IS_5_DMS_Template is one task chain now: with its System_DoNothing steps removed, its steps share the Friday window)
        assert len(fri) == 4 and {a["run_window"] for a in fri} == {"00:00-24:00 Europe/London fri"}
        p2p = convert(real_steps(load_car(CAR_P2P)[0], gated), output=output)
        wd = [d["attributes"] for d in _docs(p2p, "ShellCommandAssetComponent") if d["attributes"].get("run_window") and not d["attributes"].get("run_window_only_on")]
        assert [a["run_window"] for a in wd] == ["00:00-24:00 Europe/Brussels mon,tue,wed,thu,fri"]
        month = [i for i in p2p.items if any("System_Month_" in n for n in i.notes)]
        assert len(month) == 3 and all(i.status == CONVERTED and i.caveat == "" for i in month)        # 0.10.227: run_window_only_on (was a named caveat)
        enforced = [i for i in isu.items + p2p.items if any("enforced as run_window" in n for n in i.notes)]
        assert len(enforced) == 8 and all(i.status == CONVERTED for i in enforced)


def _friday_chain(all_steps: bool) -> Model:
    m = Model()
    m.processes["A"] = ProcessDef(name="A", type="os", command="echo a")
    m.processes["B"] = ProcessDef(name="B", type="os", command="echo b")
    pre = {"time_window": "System_Week_Friday", "status": "IsOpen", "time_zone": "Europe/London"}
    m.chains["CH"] = Chain(name="CH", steps=[Step(name="a", calls=[Call(name="a", process="A")], precondition=pre if all_steps else None),
                                             Step(name="b", calls=[Call(name="b", process="B")], precondition=pre)])
    return m


def test_a_window_on_every_step_collapses_into_the_task_chain_and_a_window_on_some_steps_does_not():
    r = convert(_friday_chain(True), output="components")
    chain = _docs(r, "TaskChainAssetComponent")
    assert len(chain) == 1 and chain[0]["attributes"]["run_window"] == "00:00-24:00 Europe/London fri"
    r = convert(_friday_chain(False), output="components")
    assert not _docs(r, "TaskChainAssetComponent")                                # one window for the whole chain would gate step a too
    assert any("different run windows" in n for i in r.items if i.kind == "chain" for n in i.notes)
    shells = {d["attributes"]["asset_name"]: d["attributes"].get("run_window") for d in _docs(r, "ShellCommandAssetComponent")}
    assert shells == {"ch__a": None, "ch__b": "00:00-24:00 Europe/London fri"}


@pytest.mark.parametrize("output", ["components", "python"])
def test_a_mapped_precondition_runs_on_its_day_and_skips_on_another(tmp_path, output):
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%A")
    other = "Monday" if today != "Monday" else "Tuesday"
    marks = {d: tmp_path / f"ran_{d}" for d in (today, other)}
    m = Model()
    steps = []
    for d, mark in marks.items():
        m.processes[d] = ProcessDef(name=d, type="os", command=_touch(mark))
        steps.append(Step(name=d, calls=[Call(name=d.lower(), process=d)], precondition={"time_window": f"System_Week_{d}", "status": "IsOpen", "time_zone": "UTC"}))
    m.chains["CH"] = Chain(name="CH", steps=steps)
    proj = _project(tmp_path, m, output)
    assert _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n") == ["True"]
    assert marks[today].exists() and not marks[other].exists()                    # skipped, not failed, on the other day


# ---- 3. last-day-of-month and business-day schedules ---------------------------------------------------------------------------------------------------

def test_monthly_calendar_days_are_a_candidate_cron_plus_a_calendar_condition():
    for day, cron, cond in (("last", "0 23 28-31 * *", "last_day_of_month"), ("last_business_day", "0 23 26-31 * *", "last_business_day_of_month"),
                            ("first_workday", "0 23 1-3 * *", "first_business_day_of_month")):
        el = {"kind": "monthly", "day": day, "at": "23:00"}
        assert element_to_cron(el)[0] == cron and calendar_condition(el) == cond
    assert calendar_condition({"kind": "monthly", "day": 5, "at": "23:00"}) is None


def test_last_day_schedule_becomes_cron_schedule_with_calendar_condition_in_both_outputs():
    m = load_model(SAMPLE)
    comp = convert(m, output="components")
    last = [d["attributes"] for d in _docs(comp, "CronScheduleComponent") if d["attributes"].get("calendar_condition")]
    assert len(last) == 1 and last[0]["cron_expression"] == "0 23 28-31 * *" and last[0]["calendar_condition"] == "last_day_of_month"
    py = convert(m, output="python")
    py_last = [d["attributes"] for d in _docs(py, "CronScheduleComponent")]
    assert py_last and all(a.get("existing_job_name") and "asset_keys" not in a and "job_name" not in a for a in py_last)
    assert any(a.get("calendar_condition") == "last_day_of_month" for a in py_last)
    assert "28-31" not in py.code                                                   # not also a plain ScheduleDefinition in the module
    sched = next(i for i in py.items if i.kind == "schedule" and "28-31" in json.dumps(i.expected))
    assert sched.artifact != "(none)" and sched.caveat != "stub"


def test_business_day_schedule_without_holidays_needs_review():
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="os", command="echo p")
    m.schedules.append(Schedule(name="month_close", target="P", elements=[{"kind": "monthly", "day": "last_business_day", "at": "18:00"}], time_zone="Europe/Paris"))
    r = convert(m, output="components")
    s = next(i for i in r.items if i.kind == "schedule")
    assert s.status == REVIEW and any("no holidays are known for this frame" in n for n in s.notes)
    assert _docs(r, "CronScheduleComponent")[0]["attributes"]["calendar_condition"] == "last_business_day_of_month"


# ---- 4. python output: registry components where generated Python would lose behaviour ------------------------------------------------------------------

def test_python_output_uses_the_registry_only_for_the_schedule(tmp_path):
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="os", command="echo p")
    m.schedules.append(Schedule(name="daily", target="P", elements=[{"kind": "daily", "at": "02:00"}]))
    r = convert(m, output="python")
    docs = [k for k in r.files if k.endswith("defs.yaml")]                                         # the application's own folder (no application: unnamed)
    assert docs == ["defs/unnamed/components/defs.yaml"] and "CronScheduleComponent" in r.files[docs[0]] and "ScheduleDefinition" not in r.code
    assert "ShellCommandAssetComponent" not in r.files[docs[0]]                                     # a schedule never overlaps its own run: only the component does that
    write_project(r, tmp_path / "out", "demo")
    assert "dagster-community-components" in (tmp_path / "out/pyproject.toml").read_text(encoding="utf-8")


def test_python_output_project_loads_and_dry_runs_with_its_registry_components(tmp_path):
    m = load_model(LINEAR)
    m.schedules[0].end = "2099-12-31"
    m.schedules.append(Schedule(name="fin_month_end", target="FIN_NIGHTLY", elements=[{"kind": "monthly", "day": "last", "at": "23:00"}], time_zone="America/New_York"))
    r = convert(m, output="python", pkg="demo")
    write_project(r, tmp_path / "out", "demo")
    assert "dagster-community-components>=" in (tmp_path / "out/pyproject.toml").read_text(encoding="utf-8")
    script = ("print('OUT', sorted(s.name for s in defs.schedules))\n"
              "print('OUT', sorted((s.name, s.job_name) for s in defs.sensors))\n"
              "print('OUT', {s.name: (s.job_name, s.cron_schedule) for s in defs.schedules})\n")
    scheds, sensors, targets = _run_in_project(tmp_path / "out", script)
    assert "fin_month_end" in scheds and "fin_sched" in scheds
    assert "('fin_file_arrived', 'fin_nightly')" in sensors
    assert "'fin_month_end': ('fin_nightly', '0 23 28-31 * *')" in targets and "'fin_sched': ('fin_nightly', '30 22 * * *')" in targets
    ran = _run_in_project(tmp_path / "out", "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n",
                          {"RMJ_DRY_RUN": "1", "RMJ_CONN_WAREHOUSE": "sqlite://"})       # the SQL step's database is a dg.EnvVar resource, resolved at run start
    assert ran == ["True"]


def test_python_output_sap_project_loads_and_dry_runs(tmp_path):
    proj = _project(tmp_path, load_car(CAR_P2P)[0], "python")
    assert (proj / "src/demo/defs/plan_to_produce_template/components/defs.yaml").exists() and (proj / "src/demo/defs/integrations/defs.yaml").exists()
    script = ("keys = {'/'.join(s.key.path) for s in defs.resolve_all_asset_specs()}\nprint('OUT', 'plan_to_produce_template__material_requirement_planning__rmplsc00' in keys)\n"
              "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n")
    assert _run_in_project(proj, script, {"RMJ_DRY_RUN": "1"}) == ["True", "True"]


def test_python_output_keeps_generated_python_when_the_component_cannot_take_run_config():
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="os", command="echo $X", parameters=[Param("X")], run_window="08:00-18:00 UTC")
    m.chains["C"] = Chain(name="C", parameters=[], steps=[Step(name="s", calls=[Call(name="p", process="P", param_refs={"X": "NOPE"})])])
    r = convert(m, output="python")
    assert "run_shell(" in r.code and not any(k.endswith("defs.yaml") for k in r.files)
    assert any("not enforced in python output (its run config parameters" in n for i in r.items for n in i.notes)


# ---- 5. script definition types ----------------------------------------------------------------------------------------------------------------------

def test_extractors_map_the_script_types():
    model, _ = load_car(CAR_TYPES)
    assert {p.name: p.type for p in model.processes.values()} == {
        "Perl_Report": "perl", "Csh_Cleanup": "csh", "PowerShell_Export": "powershell", "Cmd_Copy": "cmd", "Jdbc_Purge": "jdbc", "SqlPlus_Stats": "sqlplus"}


def test_rest_extractor_maps_the_script_types(tmp_path):
    objs = [{"Name": f"J_{t}", "JobDefinitionType": f"JobDefinitionType:System.{t}", "Script": {"Source": "x"}} for t in ("PS1", "PERL", "CSH", "CMD", "JDBC", "SQLPLUS")]
    (tmp_path / "JobDefinition.json").write_text(json.dumps({"results": objs}), encoding="utf-8")
    model, _ = load_rest(tmp_path)
    assert [model.processes[f"J_{t}"].type for t in ("PS1", "PERL", "CSH", "CMD", "JDBC", "SQLPLUS")] == ["powershell", "perl", "csh", "cmd", "jdbc", "sqlplus"]


def test_script_types_become_components_with_their_interpreter():
    model, _ = load_car(CAR_TYPES)
    r = convert(model, output="components")
    shell = {d["attributes"]["asset_name"]: d["attributes"].get("script") or d["attributes"]["command"] for d in _docs(r, "ShellCommandAssetComponent")}
    assert "our $OUTFILE = $ENV{'RMJ_PARAM_OUTFILE'};" in shell["perl_report"]
    assert "set OUTFILE = $RMJ_PARAM_OUTFILE:q" in shell["csh_cleanup"]
    assert "$OUTFILE = $env:RMJ_PARAM_OUTFILE" in shell["powershell_export"]
    assert "| sqlplus -s -L /nolog" in shell["sqlplus_stats"] and "WHENEVER SQLERROR EXIT FAILURE" in shell["sqlplus_stats"] and "RMJ_SQLPLUS_SYSTEM" in shell["sqlplus_stats"]
    sql = _docs(r, "SqlAssetComponent")
    assert len(sql) == 1 and sql[0]["attributes"]["sql"] == "delete from staging_orders where loaded = 1"
    assert sql[0]["attributes"]["connection_string_env_var"] == "RMJ_CONN_SYSTEM"
    rows = {i.source: i for i in r.items if i.kind == "process_definition"}
    assert all(rows[n].status == REVIEW and rows[n].caveat == "degraded" for n in ("Perl_Report", "Csh_Cleanup", "PowerShell_Export", "Cmd_Copy", "SqlPlus_Stats", "Jdbc_Purge"))
    py = convert(model, output="python")
    assert py.code.count("run_shell(context") == 1 and "run_sql(context, 'delete from staging_orders" in py.code and "rmj_caveat(" not in py.code   # sqlplus; scripts are components


def test_script_text_is_not_rewritten_by_parameter_rendering():
    model, _ = load_car(CAR_TYPES)
    model.processes["Perl_Report"].command = 'my $total = $OUTFILE . "$x";'
    model.processes["Perl_Report"].parameters.append(Param("x", default="1"))
    a = next(d["attributes"] for d in _docs(convert(model, output="components"), "ShellCommandAssetComponent") if d["attributes"]["asset_name"] == "perl_report")
    assert a["script"].endswith('my $total = $OUTFILE . "$x";') and "our $x = '1';" in a["script"]     # '1' would be coerced in env_vars: a literal


@pytest.mark.skipif(not shutil.which("perl"), reason="needs perl")
@pytest.mark.parametrize("output", ["components", "python"])
def test_perl_definition_runs_with_its_parameter(tmp_path, output):
    target = tmp_path / "out.txt"
    m = Model()
    m.processes["Perl_Report"] = ProcessDef(name="Perl_Report", type="perl", parameters=[Param("OUTFILE", default=str(target))],
                                            command='use strict;\nopen(my $fh, ">", $OUTFILE) or die "no $OUTFILE";\nprint $fh "perl ran\\n";\nclose($fh);')
    m.schedules.append(Schedule(name="s", target="Perl_Report", elements=[{"kind": "daily", "at": "01:00"}]))
    proj = _project(tmp_path, m, output)
    assert _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n") == ["True"]
    assert target.read_text(encoding="utf-8") == "perl ran\n"


@pytest.mark.parametrize("output", ["components", "python"])
def test_env_example_names_the_sqlplus_and_jdbc_connections(tmp_path, output):
    from runmyjobs_to_dagster.cutover import describe, env_names
    model, _ = load_car(CAR_TYPES)
    proj = _project(tmp_path, model, output)
    names = env_names(proj, model)
    assert "RMJ_SQLPLUS_SYSTEM" in names and "RMJ_CONN_SYSTEM" in names
    assert "SQL*Plus connect string" in describe("RMJ_SQLPLUS_SYSTEM")[0]
