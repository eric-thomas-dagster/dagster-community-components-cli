"""Registry 0.10.227 adoption (skills/REGISTRY-ADOPTION-PLAN.md, RunMyJobs rows): month-end and last-work-day preconditions, holiday-aware business
days, script interpreters, mixed task chains with per-step settings, mark completed and output patterns, System_Sleep, the SAP copy job, dbt Cloud
step metadata. Each test runs the installed components (generated projects or the component built from the generated YAML), not only reads them."""

import datetime
import importlib
import json
import shutil
import sys
from pathlib import Path

import dagster as dg
import pytest
import yaml

from runmyjobs_to_dagster.convert import CONVERTED, REVIEW, convert, write_project
from runmyjobs_to_dagster.extract_car import load_car
from runmyjobs_to_dagster.loader import ModelError, load_model
from runmyjobs_to_dagster.model import Call, Chain, Model, Param, ProcessDef, Schedule, Step

sys.path.insert(0, str(Path(__file__).parent))
from xbp_fake import FakeXbpSystem  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
CAR_P2P, CAR_TYPES = FIX / "car_plan_to_produce", FIX / "car_types"
SHELL_MOD = "dagster_community_components.assets.infrastructure.shell_command_asset.component"
CHAIN_MOD = "dagster_community_components.assets.infrastructure.task_chain_asset.component"
CRON_MOD = "dagster_community_components.schedules.cron_schedule.component"


def _docs(result, typ: str) -> list[dict]:
    return [yaml.safe_load(d) for k, v in result.files.items() if k.endswith("defs.yaml") for d in v.split("\n---\n") if d.split("\n", 1)[0].endswith(f".{typ}")]


def _closed(attrs: dict, day: str, hour: str = "12:00", zone: str = "Europe/Brussels") -> bool:
    """The component's own window check on the generated attributes, at `day` `hour` in `zone`."""
    import zoneinfo
    mod = importlib.import_module(SHELL_MOD)
    ts = datetime.datetime.fromisoformat(f"{day}T{hour}").replace(tzinfo=zoneinfo.ZoneInfo(zone)).timestamp()
    return mod._run_window_closed(ts, attrs.get("run_window"), exclude_dates=attrs.get("run_window_exclude_dates"), only_on=attrs.get("run_window_only_on"),
                                  holidays=attrs.get("run_window_holidays"), holiday_calendar=attrs.get("run_window_holiday_calendar"))


def _run_in_project(project, script, env=None, now=None):
    """Load a generated project in a subprocess and run `script` (it sees `defs` and `job`). `now` (ISO, UTC) is the time the registry components'
    window checks see: time.time() is faked only for calls made from a registry component module, so Dagster's own clock is untouched."""
    import os
    import subprocess
    pre = "import warnings, sys; warnings.filterwarnings('ignore'); sys.path.insert(0, 'src')\n"
    if now:
        pre += ("import time, datetime\n_real = time.time\n"
                f"_fake = datetime.datetime.fromisoformat({now!r}).replace(tzinfo=datetime.timezone.utc).timestamp()\n"
                "def _t():\n    f = sys._getframe(1)\n    return _fake if f.f_globals.get('__name__', '').startswith('dagster_community_components.') else _real()\n"
                "time.time = _t\n")
    pre += ("from pathlib import Path\nimport dagster as dg\n"
            # the catalogue of component types Dagster builds for its UI: 20 s per load, no part of the definitions
            "import dagster.components.core.load_defs as _ld\n_ld.get_library_json_enriched_defs = lambda tree: dg.Definitions(component_tree=tree)\n"
            "pkg = next(p for p in Path('src').iterdir() if (p / 'defs').is_dir())\n"
            "defs = dg.load_from_defs_folder(path_within_project=pkg)\njob = defs.get_implicit_global_asset_job_def()\n")
    e = {k: v for k, v in os.environ.items() if k != "RMJ_DRY_RUN"}
    e.update(env or {})
    r = subprocess.run([sys.executable, "-c", pre + script], cwd=project, capture_output=True, text=True, env=e, encoding="utf-8")
    assert r.returncode == 0, r.stderr[:3000] + r.stderr[-2500:]
    return [ln[4:] for ln in r.stdout.splitlines() if ln.startswith("OUT ")]


def _project(tmp_path, model, output, pkg="demo", **kw):
    out = tmp_path / output
    write_project(convert(model, output=output, pkg=pkg, **kw), out, pkg)
    return out


MATERIALIZED = ("r = job.execute_in_process(raise_on_error=False)\n"
                "print('OUT', r.success, sorted('/'.join(e.asset_key.path) for e in r.get_asset_materialization_events()))\n")
# the assets that did their work: a closed window still materializes, marked skipped (on_window_closed: continue, 0.10.230)
RAN = ("r = job.execute_in_process(raise_on_error=False)\n"
       "md = lambda e: e.event_specific_data.materialization.metadata\n"
       "print('OUT', r.success, sorted('/'.join(e.asset_key.path) for e in r.get_asset_materialization_events() if not getattr(md(e).get('skipped'), 'value', False)))\n")


# ---- row 1: System_Month_End / System_Month_LastWorkDay preconditions ----------------------------------------------------------------------------------

def test_the_three_month_preconditions_in_the_fixture_are_enforced_with_only_on():
    from test_convert import real_steps          # the fixture's month-gated calls are System_DoNothing (no-ops, removed): give them a real step
    for output in ("components", "python"):
        r = convert(real_steps(load_car(CAR_P2P)[0], lambda st, c: bool(c.precondition)), output=output)
        month = [i for i in r.items if any("System_Month_" in n for n in i.notes)]
        assert len(month) == 3 and all(i.status == CONVERTED and i.caveat == "" for i in month), [(i.source, i.status) for i in month]
        docs = [d["attributes"] for d in _docs(r, "ShellCommandAssetComponent") if d["attributes"].get("run_window_only_on")]
        assert sorted(a["run_window_only_on"][0] for a in docs) == ["last_business_day", "last_business_day", "month_end"]
        assert all(a["run_window"] == "00:00-24:00 Europe/Brussels" for a in docs)          # always with the window's zone, never the implied UTC
        for a in docs:                                    # Oct 31 2026 is a Saturday: the last business day is Friday the 30th
            want = {"2026-10-29": True, "2026-10-30": a["run_window_only_on"] != ["last_business_day"], "2026-10-31": a["run_window_only_on"] != ["month_end"]}
            assert {d: _closed(a, d) for d in want} == want, a


def test_is_closed_month_windows_become_excluded_dates():
    from runmyjobs_to_dagster.convert import _precondition_window
    w, n = _precondition_window({"time_window": "System_Month_End", "status": "IsClosed", "time_zone": "UTC"}, "x")
    assert (w.run_window, w.only_on, w.exclude) == ("00:00-24:00 UTC", (), ("month_end",)) and "run_window_exclude_dates [month_end]" in n


def test_a_month_window_and_a_weekday_window_combine_into_only_on_plus_the_weekdays():
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="os", command="echo p")
    m.chains["C"] = Chain(name="C", steps=[Step(name="s", precondition={"time_window": "System_Week_WorkDays", "status": "IsOpen", "time_zone": "UTC"},
                                                calls=[Call(name="p", process="P", precondition={"time_window": "System_Month_End", "status": "IsOpen", "time_zone": "UTC"})])])
    a = _docs(convert(m, output="components", chains="assets"), "ShellCommandAssetComponent")[0]["attributes"]
    assert a["run_window"] == "00:00-24:00 UTC mon,tue,wed,thu,fri" and a["run_window_only_on"] == ["month_end"]


def _month_model() -> Model:
    m = Model()
    m.processes["MonthEnd"] = ProcessDef(name="MonthEnd", type="os", command="echo month end")
    m.processes["LastWorkDay"] = ProcessDef(name="LastWorkDay", type="os", command="echo last work day")
    pre = lambda tw: {"time_window": tw, "status": "IsOpen", "time_zone": "CET"}   # noqa: E731
    m.chains["CH"] = Chain(name="CH", steps=[Step(name="a", calls=[Call(name="month_end", process="MonthEnd", precondition=pre("System_Month_End"))])])
    m.chains["LW"] = Chain(name="LW", steps=[Step(name="b", calls=[Call(name="last_work_day", process="LastWorkDay", precondition=pre("System_Month_LastWorkDay"))])])
    return m


@pytest.mark.parametrize("output", ["components", "python"])
def test_a_month_end_call_skips_on_other_days_and_runs_on_its_day_in_a_generated_project(tmp_path, output):
    proj = _project(tmp_path, _month_model(), output)
    runs = {day: _run_in_project(proj, RAN, {"RMJ_DRY_RUN": "1"}, now=f"{day}T10:00:00")[0] for day in ("2026-10-29", "2026-10-30", "2026-10-31")}
    lw, ch = ("lw", "ch") if output == "components" else ("lw__last_work_day", "ch__month_end")   # components: a one-call chain's asset is named after the chain
    assert runs == {"2026-10-29": "True []", "2026-10-30": f"True ['{lw}']", "2026-10-31": f"True ['{ch}']"}


def test_the_snapshot_counts_the_month_units_as_mechanical():
    snap = json.loads((Path(__file__).parent.parent / "reference/verdict-snapshot.json").read_text(encoding="utf-8"))["units"]
    month = {k: v for k, v in snap.items() if k.startswith("car_plan_to_produce/process_definition/") and ("month" in k.lower() or "pick lists daily" in k)}
    assert len(month) == 3 and all(v["classification"] == "MECH" and v["caveat"] == "" for v in month.values()), month


# ---- row 2: business days with holidays --------------------------------------------------------------------------------------------------------------

def test_a_holiday_moves_the_last_business_day_in_a_run_window():
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="os", command="echo p", run_window="00:00-24:00 UTC", run_window_only_on=["last_business_day"],
                                  run_window_holidays=["2026-12-31"])
    r = convert(m, output="components")
    a = _docs(r, "ShellCommandAssetComponent")[0]["attributes"]
    assert a["run_window_holidays"] == ["2026-12-31"]
    assert {d: _closed(a, d, zone="UTC") for d in ("2026-12-30", "2026-12-31")} == {"2026-12-30": False, "2026-12-31": True}


@pytest.mark.parametrize("output", ["components", "python"])
def test_a_holiday_moves_the_last_business_day_of_a_submit_frame(tmp_path, output):
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="os", command="echo p")
    m.schedules.append(Schedule(name="close", target="P", elements=[{"kind": "monthly", "day": "last_business_day", "at": "18:00"}], time_zone="UTC",
                                holidays=["2026-12-31"]))
    r = convert(m, output=output)
    s = next(i for i in r.items if i.kind == "schedule")
    assert s.status == CONVERTED and not any("holidays are not skipped" in n for n in s.notes)
    a = _docs(r, "CronScheduleComponent")[0]["attributes"]
    assert a["cron_expression"] == "0 18 24-31 * *" and a["calendar_condition"] == "last_business_day_of_month" and a["holidays"] == ["2026-12-31"]
    proj = tmp_path / output
    write_project(r, proj, "demo")
    script = ("import datetime\ns = defs.get_schedule_def('close')\n"
              "for d in ('2026-12-30', '2026-12-31'):\n"
              "    t = datetime.datetime.fromisoformat(d + 'T18:00:00+00:00')\n"
              "    res = s.evaluate_tick(dg.build_schedule_context(scheduled_execution_time=t))\n"
              "    print('OUT', d, bool(res.run_requests))\n")
    assert _run_in_project(proj, script) == ["2026-12-30 True", "2026-12-31 False"]


def test_without_holidays_a_business_day_frame_still_says_how_to_add_them():
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="os", command="echo p")
    m.schedules.append(Schedule(name="close", target="P", elements=[{"kind": "monthly", "day": "last_business_day", "at": "18:00"}], time_zone="UTC"))
    s = next(i for i in convert(m, output="components").items if i.kind == "schedule")
    assert s.status == REVIEW and any("add holidays or holiday_calendar to the schedule" in n for n in s.notes)


def test_a_named_holiday_calendar_is_written_and_an_unknown_one_fails_at_load(tmp_path):
    good = tmp_path / "good.yaml"
    good.write_text("process_definitions:\n  - {name: P, type: os, command: x, run_window: '00:00-24:00 Europe/Berlin', run_window_only_on: [first_business_day], "
                    "run_window_holiday_calendar: DE-BY}\n", encoding="utf-8")
    m = load_model(good)
    r = convert(m, output="components")
    assert _docs(r, "ShellCommandAssetComponent")[0]["attributes"]["run_window_holiday_calendar"] == "DE-BY"
    write_project(r, tmp_path / "out", "demo")
    assert '"holidays"' in (tmp_path / "out/pyproject.toml").read_text(encoding="utf-8")             # the optional package the component loads the calendar with
    bad = tmp_path / "bad.yaml"
    bad.write_text("process_definitions:\n  - {name: P, type: os, command: x, run_window: '00:00-24:00 UTC', run_window_holiday_calendar: ZZ}\n"
                   "schedules:\n  - {name: s, target: P, holiday_calendar: Atlantis, elements: [{kind: monthly, day: last_business_day, at: '18:00'}]}\n", encoding="utf-8")
    with pytest.raises(ModelError) as e:
        load_model(bad)
    assert "unknown country or market code 'ZZ'" in str(e.value) and "'Atlantis'" in str(e.value)
    cls = importlib.import_module(SHELL_MOD).ShellCommandAssetComponent                 # the component rejects it at load too
    with pytest.raises(Exception, match="ZZ"):
        cls(asset_name="a", command="x", run_window="00:00-24:00 UTC", run_window_holiday_calendar="ZZ")


def test_the_loader_takes_the_wider_calendar_vocabulary():
    from runmyjobs_to_dagster.model import is_calendar_rule
    assert all(is_calendar_rule(r) for r in ("business_day", "holiday", "Sat", "monday", "day_of_month:-2", "day_of_month:15", "2026-12-25", "month_end", "Month_End"))   # the component normalizes case, so does the loader
    assert not any(is_calendar_rule(r) for r in ("holiday:us", "day_of_month:0", "day_of_month:32", "25/12/2026"))


# ---- row 3: Perl / CSH / KSH / PowerShell / CMD through interpreter + script --------------------------------------------------------------------------

def test_script_definitions_are_interpreter_and_script_in_both_outputs():
    for output in ("components", "python"):
        r = convert(load_car(CAR_TYPES)[0], output=output)
        shell = {d["attributes"]["asset_name"]: d["attributes"] for d in _docs(r, "ShellCommandAssetComponent")}
        assert {k: shell[k]["interpreter"] for k in ("perl_report", "csh_cleanup", "powershell_export", "cmd_copy")} == {
            "perl_report": "perl", "csh_cleanup": "csh", "powershell_export": "pwsh", "cmd_copy": "cmd"}
        assert all("command" not in shell[k] and "rmj_script" not in shell[k]["script"] for k in ("perl_report", "csh_cleanup", "powershell_export", "cmd_copy"))
        assert shell["cmd_copy"]["script"].endswith("copy C:\\in\\*.csv C:\\out\\")
        cmd = next(i for i in r.items if i.source == "Cmd_Copy")
        assert cmd.caveat != "stub" and cmd.status == REVIEW and any("interpreter 'cmd'" in n for n in cmd.notes)
        assert "rmj_caveat('CMD" not in r.code


def test_a_powershell_param_block_gets_the_parameters_as_arguments():
    from runmyjobs_to_dagster.convert import _script_body
    script, env = _script_body("powershell", "param($OUTFILE)\nWrite-Output $OUTFILE", {"OUTFILE": "/o", "N": "5"})
    assert script.startswith("& {\nparam($OUTFILE)") and script.rstrip().endswith("-OUTFILE $env:RMJ_PARAM_OUTFILE -N '5'")
    assert env == {"RMJ_PARAM_OUTFILE": "/o"}                                         # '5' would be coerced to a number in env_vars: written as a literal


@pytest.mark.skipif(not (shutil.which("ksh") or shutil.which("sh")), reason="needs ksh or sh")
@pytest.mark.parametrize("output", ["components", "python"])
def test_a_ksh_definition_runs_through_the_component_with_its_parameter(tmp_path, output):
    """Runs as ksh where ksh is installed, else as sh (the prelude and body are plain POSIX shell)."""
    target = tmp_path / "out.txt"
    m = Model()
    m.processes["Ksh_Job"] = ProcessDef(name="Ksh_Job", type="ksh", parameters=[Param("OUTFILE", default=str(target))], command='echo "ksh ran" > "$OUTFILE"')
    m.schedules.append(Schedule(name="s", target="Ksh_Job", elements=[{"kind": "daily", "at": "01:00"}]))
    proj = _project(tmp_path, m, output)
    if not shutil.which("ksh"):
        for p in proj.rglob("defs.yaml"):
            p.write_text(p.read_text(encoding="utf-8").replace('interpreter: "ksh"', 'interpreter: "sh"'), encoding="utf-8")
    assert _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n") == ["True"]
    assert target.read_text(encoding="utf-8") == "ksh ran\n"


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe")
@pytest.mark.parametrize("output", ["components", "python"])
def test_a_cmd_definition_runs_through_the_component_on_windows(tmp_path, output):
    target = tmp_path / "out.txt"
    m = Model()
    m.processes["Cmd_Job"] = ProcessDef(name="Cmd_Job", type="cmd", parameters=[Param("OUTFILE", default=str(target))], command="@echo off\necho cmd ran> \"%OUTFILE%\"")
    m.schedules.append(Schedule(name="s", target="Cmd_Job", elements=[{"kind": "daily", "at": "01:00"}]))
    proj = _project(tmp_path, m, output)
    assert _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False)\nprint('OUT', r.success)\n") == ["True"]
    assert target.read_text(encoding="utf-8").strip() == "cmd ran"


# ---- row 4: mixed task chains with per-step settings --------------------------------------------------------------------------------------------------

def _mixed_chain() -> Model:
    m = Model()
    m.processes["Extract"] = ProcessDef(name="Extract", type="os", command="echo extracted", timeout_seconds=30, max_starts=3)
    m.processes["System_Mail_Send"] = ProcessDef(name="System_Mail_Send", type="mail")
    m.chains["CH"] = Chain(name="CH", steps=[
        Step(name="extract", calls=[Call(name="extract", process="Extract")]),
        Step(name="notify", calls=[Call(name="notify", process="System_Mail_Send", params={"To": "ops@example.com", "Subject": "extract done", "Text": "ok"})]),
        Step(name="sap", calls=[Call(name="abap", process="SAP_AbapRun", params={"JOBNAME": "ZJOB", "ABAP_PROGRAM_NAME": "RSUSR000"})],
             status_handlers=[{"status": "Error", "action": "restart_step", "max": 2}])])
    return m


def test_a_chain_with_shell_mail_and_sap_steps_collapses_and_each_step_keeps_its_settings():
    r = convert(_mixed_chain(), output="components")
    chain = _docs(r, "TaskChainAssetComponent")
    assert len(chain) == 1, [i.notes for i in r.items if i.kind == "chain"]
    attrs = chain[0]["attributes"]
    steps = {s["id"]: s for s in attrs["steps"]}
    assert [s["type"] for s in attrs["steps"]] == ["command", "email", "sap_job"]
    assert steps["extract"]["timeout_seconds"] == 30 and steps["extract"]["retries"] == 2 and steps["abap"]["retries"] == 2 and "retries" not in steps["notify"]
    assert "timeout_seconds" not in attrs and "retry_policy_max_retries" not in attrs                 # no chain-wide sum or whole-chain retry
    assert steps["notify"]["to"] == ["ops@example.com"] and steps["notify"]["smtp_host_env_var"] == "SMTP_HOST"
    assert steps["abap"]["job_name"] == "ZJOB" and steps["abap"]["resource_key"] == "sap_rfc"
    assert _docs(r, "SapRFCResourceComponent")                                          # the sap_job step's resource is defined


def test_the_mixed_chain_runs_against_a_fake_smtp_server_and_a_fake_xbp_system(monkeypatch):
    import dagster_community_components as dcc
    attrs = _docs(convert(_mixed_chain(), output="components"), "TaskChainAssetComponent")[0]["attributes"]
    attrs.pop("dry_run")
    comp = dcc._load_real_class("TaskChainAssetComponent")(**attrs)
    for s in comp.steps:
        if s["type"] == "sap_job":
            s.update(poll_interval_seconds=0.001)
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, *a, **kw):
            sent.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, *a, **kw):
            pass

        def login(self, *a):
            pass

        def send_message(self, msg, *a, **kw):
            sent.append(("send", msg["To"], msg["Subject"]))

        def sendmail(self, frm, to, msg):
            sent.append(("send", ",".join(to), msg))

        def quit(self):
            pass

    import smtplib
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_USER", "rmj@example.com")                                 # the sender: the export names none
    system = FakeXbpSystem(statuses=["F"])
    mod = importlib.import_module(CHAIN_MOD)
    monkeypatch.setattr(mod.time if hasattr(mod, "time") else importlib.import_module("time"), "sleep", lambda s: None, raising=False)
    asset = comp.build_defs(context=None).assets[0]
    res = dg.materialize([asset], resources={"sap_rfc": system}, raise_on_error=False)
    assert res.success
    assert any(s[0] == "send" and "ops@example.com" in s[1] for s in sent)
    assert "BAPI_XBP_JOB_OPEN" in system.names() and system.names()[-1] == "BAPI_XMI_CLOSE"


def test_a_mail_step_with_a_run_time_recipient_keeps_the_chain_apart():
    m = _mixed_chain()
    m.chains["CH"].steps[1].calls[0].params.pop("To")
    r = convert(m, output="components")
    assert not _docs(r, "TaskChainAssetComponent")
    assert any("supplied at run time" in n for i in r.items if i.kind == "chain" for n in i.notes)


# ---- row 5: MarkCompleted and output patterns ---------------------------------------------------------------------------------------------------------

def _failing_model(pattern: str = "", mark_completed: bool = True) -> Model:
    m = Model()
    m.processes["Fails"] = ProcessDef(name="Fails", type="os", command="echo failing; exit 1")
    m.processes["Prints"] = ProcessDef(name="Prints", type="os", command="echo ERROR: disk full", fail_on_output_pattern=pattern)
    handlers = [{"status": "Error", "action": "mark_completed"}] if mark_completed else []
    m.chains["CH"] = Chain(name="CH", steps=[Step(name="a", calls=[Call(name="fails", process="Fails")], status_handlers=handlers)])
    m.chains["OUT"] = Chain(name="OUT", steps=[Step(name="b", calls=[Call(name="prints", process="Prints")])])
    return m


@pytest.mark.parametrize("chains", ["task", "assets"])
def test_a_step_that_exits_1_with_mark_completed_materializes(tmp_path, chains):
    proj = tmp_path / chains
    r = convert(_failing_model(), output="components", pkg="demo", chains=chains)
    text = "".join(r.files.values())
    assert "continue_on_failure" in text and "RunMyJobs marks this step completed on error" not in text           # no bash wrapper any more
    row = next(i for i in r.items if i.source.startswith("CH/fails"))
    assert row.status == CONVERTED and any("continue_on_failure" in n for n in row.notes)
    write_project(r, proj, "demo")
    out = _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False, asset_selection=[dg.AssetKey(k) for k in ('ch', 'ch__fails') "
                                "if dg.AssetKey(k) in defs.resolve_asset_graph().get_all_asset_keys()])\nprint('OUT', r.success, len(r.get_asset_materialization_events()))\n")
    assert out == ["True 1"]


@pytest.mark.parametrize("chains", ["task", "assets"])
def test_an_output_line_matching_the_pattern_fails_a_step_that_exits_0(tmp_path, chains):
    proj = tmp_path / chains
    write_project(convert(_failing_model(pattern="ERROR", mark_completed=False), output="components", pkg="demo", chains=chains), proj, "demo")
    keys = "('out', 'out__prints')"
    script = (f"sel = [dg.AssetKey(k) for k in {keys} if dg.AssetKey(k) in defs.resolve_asset_graph().get_all_asset_keys()]\n"
              "print('OUT', job.execute_in_process(raise_on_error=False, asset_selection=sel).success)\n")
    assert _run_in_project(proj, script) == ["False"]
    write_project(convert(_failing_model(pattern="NOT_THERE", mark_completed=False), output="components", pkg="demo", chains=chains), proj, "demo")
    assert _run_in_project(proj, script) == ["True"]


def test_a_job_file_search_on_the_job_output_becomes_the_pattern_and_others_stay_notes(tmp_path):
    src = tmp_path / "car" / "JobDefinition"
    src.mkdir(parents=True)

    def jd(name: str, filename: str, status: str = "Error") -> str:
        return (f"<JobDefinition><Name>{name}</Name><Partition type=\"Partition\" path=\"GLOBAL\" /><JobDefinitionType type=\"JobDefinitionType\" path=\"System.BASH\" />"
                f"<Script><Source>echo x</Source></Script><JobFileSearch><Filename>{filename}</Filename><SearchPattern><![CDATA[*ORA-*]]></SearchPattern>"
                f"<BeginLine>1</BeginLine><EndLine>-1</EndLine><EntireLine>false</EntireLine><WildCard>true</WildCard><IgnoreCase>true</IgnoreCase>"
                f"<Reverse>false</Reverse><NewJobStatus>{status}</NewJobStatus></JobFileSearch></JobDefinition>")
    (src / "GLOBAL.A.xml").write_text(jd("A", "stdout.log"), encoding="utf-8")
    (src / "GLOBAL.B.xml").write_text(jd("B", "report.txt"), encoding="utf-8")
    model, _ = load_car(tmp_path / "car")
    assert model.processes["A"].fail_on_output_pattern == "(?i).*ORA\\-.*" and model.processes["B"].fail_on_output_pattern == ""
    assert any("'report.txt'" in n and "not converted" in n for n in model.processes["B"].extraction_notes)
    p2p = load_car(CAR_P2P)[0]                                                          # the real export's search is on a chain: still a named note
    assert any("JobFileSearch" in n for n in p2p.chains["Plan_to_Produce_Template"].notes)


# ---- row 8: System_Sleep ---------------------------------------------------------------------------------------------------------------------------

def test_system_sleep_is_wait_until_asset_and_a_dry_run_returns_at_once(tmp_path):
    import time
    m = Model()
    m.processes["Before"] = ProcessDef(name="Before", type="os", command="echo before")
    m.chains["CH"] = Chain(name="CH", steps=[Step(name="a", calls=[Call(name="before", process="Before")]),
                                             Step(name="b", calls=[Call(name="pause", process="System_Sleep", params={"Milliseconds": "600000"})])])
    r = convert(m, output="components", chains="assets")
    w = _docs(r, "WaitUntilAssetComponent")
    assert len(w) == 1 and w[0]["attributes"]["condition"] == "delay" and w[0]["attributes"]["delay_seconds"] == 600 and w[0]["attributes"]["dry_run"]
    proj = tmp_path / "p"
    write_project(r, proj, "demo")
    from runmyjobs_to_dagster.validate import gate4_refusal_reason
    assert gate4_refusal_reason(proj) is None
    t = time.time()
    assert _run_in_project(proj, MATERIALIZED, {"RMJ_DRY_RUN": "1"})[0].startswith("True")
    assert time.time() - t < 120


# ---- row 9: SAP copy job (the component; no export sample of the copy built-in yet) -------------------------------------------------------------------

def test_the_sap_copy_job_copies_the_template_and_starts_the_copy(monkeypatch):
    import dagster_community_components as dcc
    cls = dcc._load_real_class("SapJobTriggerAssetComponent")
    comp = cls(asset_key="copy", sap_rfc_resource_key="sap_rfc", target_type="background_job", job_name="ZTEMPLATE", job_count="00000001",
               copy_job=True, copy_target_job_name="ZRUN", poll_interval_seconds=0.001, timeout_seconds=1, success_statuses=["F"], failure_statuses=["A"])
    monkeypatch.setattr(importlib.import_module(cls.__module__).time, "sleep", lambda s: None)
    system = FakeXbpSystem(statuses=["F"], jobs=[("ZTEMPLATE", "00000001")])
    assert dg.materialize([comp.build_defs(context=None).assets[0]], resources={"sap_rfc": system}, raise_on_error=False).success
    names = system.names()
    copy = next(kw for n, kw in system.calls if n == "BAPI_XBP_JOB_COPY")
    start = next(kw for n, kw in system.calls if n == "BAPI_XBP_JOB_START_IMMEDIATELY")
    assert names.index("BAPI_XBP_JOB_COPY") < names.index("BAPI_XBP_JOB_START_IMMEDIATELY")
    assert copy["SOURCE_JOBNAME"] == "ZTEMPLATE" and start == {"JOBNAME": "ZRUN", "JOBCOUNT": "00000002", "EXTERNAL_USER_NAME": start["EXTERNAL_USER_NAME"]}


# ---- row 10: dbt Cloud step metadata and run window ---------------------------------------------------------------------------------------------------

def test_the_dbt_cloud_step_carries_description_tags_and_its_run_window_without_post_processing(tmp_path, monkeypatch):
    m = Model()
    m.processes["JD_dbt_Cloud_Job_Trigger"] = ProcessDef(name="JD_dbt_Cloud_Job_Trigger", type="os", command="x", parameters=[Param("job_id")], description="Nightly models",
                                                         run_window="22:00-23:59 America/New_York mon,tue")
    m.chains["C"] = Chain(name="C", steps=[Step(name="s", calls=[Call(name="dbt", process="JD_dbt_Cloud_Job_Trigger", params={"job_id": "7"})])])
    r = convert(m, output="components")
    text = "".join(v for k, v in r.files.items() if k.endswith("defs.yaml"))
    pp = [d.split("post_processing:", 1)[1] for d in text.split("\n---\n") if "post_processing:" in d]
    assert pp and all("metadata" in x and "description" not in x and "tags" not in x for x in pp)    # only the full-source metadata, no description or tags
    attrs = _docs(r, "DbtCloudTriggerJobComponent")[0]["attributes"]
    assert attrs["run_window"] == "22:00-23:59 America/New_York mon,tue" and attrs["description"].startswith("Nightly models")
    row = next(i for i in r.items if i.source.startswith("C/dbt"))
    assert not any("run_window is not enforced" in n for n in row.notes)
    write_project(r, tmp_path / "p", "demo")
    (tmp_path / "p/src/demo/defs/dbt_cloud/defs.yaml").unlink()     # the workspace component lists the account's jobs over the API at load (as in test_convert)
    script = ("spec = next(s for s in defs.resolve_all_asset_specs() if s.key == dg.AssetKey('c__dbt'))\n"
              "print('OUT', spec.description.startswith('Nightly models'), spec.tags.get('runmyjobs_source'))\n")
    out = _run_in_project(tmp_path / "p", script, {"DBT_CLOUD_ACCOUNT_ID": "1"})
    assert out == ["True chain.C.step.s.call.dbt"]
