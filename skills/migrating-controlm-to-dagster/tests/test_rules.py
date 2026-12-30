"""Rules of Control-M that decide whether a converted job runs on the right day, once, and after the right things."""

import json

import pytest

from conftest import convert_to, dg_check, run_in_project
from controlm_to_dagster.convert import Converter
from controlm_to_dagster.extract import load
from controlm_to_dagster.model import Calendar, When
from controlm_to_dagster.schedule import specs_for
from controlm_to_dagster.variables import render

WEEK = ["MON", "TUE", "WED", "THU", "FRI"]


def _run(tmp_path, data, **kw):
    src = tmp_path / "f.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    c = Converter(load([src]), **kw)
    c.run()
    return c


def _xml(tmp_path, body, **kw):
    src = tmp_path / "f.xml"
    src.write_text(f'<DEFTABLE><SMART_FOLDER DATACENTER="ctm" FOLDER_NAME="F" FOLDER_ORDER_METHOD="SYSTEM">{body}</SMART_FOLDER></DEFTABLE>', encoding="utf-8")
    c = Converter(load([src]), **kw)
    c.run()
    return c


def _docs(c, kind):
    return [d.attrs for docs in list(c.docs.values()) + [c.automations] for d in docs if d.typ.endswith("." + kind)]


def _scheds(c):
    return {a["schedule_name"]: a for a in _docs(c, "CronScheduleComponent")}


def _rules(c):
    return [r for a in _docs(c, "AutomationConditionApplicatorComponent") for r in a["rules"]]


def _notes(c, key):
    return " | ".join(c.items[key].notes)


def _cmd(command="echo hi", **kw):
    return {"Type": "Job:Command", "Command": command, **kw}


def _dates(w, year=2027, **kw):
    """The dates a schedule result runs on in a year, whatever mix of cron and date lists it uses."""
    r = specs_for(w, calendars=kw.get("calendars", {}), rbcs=kw.get("rbcs", {}))
    return r, sorted({d for s in r.specs for d in s.only_on_dates if d.startswith(str(year))})


# ------------------------------------------------------------------------------------------------ days

def test_working_days_of_a_calendar_are_counted_on_the_calendar():
    cal = Calendar(name="W", dates=["2027-01-05", "2027-01-06", "2027-01-20", "2027-01-28"])
    assert _dates(When(month_days=["D2"], month_days_calendar="W"), calendars={"W": cal})[1] == ["2027-01-06"]
    assert _dates(When(month_days=["L1"], month_days_calendar="W"), calendars={"W": cal})[1] == ["2027-01-28"]


def test_a_rule_that_cannot_be_worked_out_leaves_the_job_unscheduled():
    r, _ = _dates(When(month_days=["D1"], month_days_calendar="NOT_THERE"))
    assert r.manual and not r.specs
    r, _ = _dates(When(week_days=["D6PA"], week_days_calendar="NOT_THERE"))
    assert r.manual and not r.specs


def test_inactive_period_is_the_time_the_job_does_not_run(tmp_path):
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "0500", "StartDate": "20270201", "EndDate": "20270228", "ActivePeriod": False}, "A": _cmd()}})
    s = list(_scheds(c).values())
    assert len(s) == 2
    assert any(x.get("end_date") and not x.get("start_date") for x in s) and any(x.get("start_date") and not x.get("end_date") for x in s)


# ------------------------------------------------------------------------------------------------ names

def test_same_name_in_two_sub_folders_stays_two_jobs(tmp_path):
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK},
                              "S1": {"Type": "SubFolder", "Load": _cmd("echo one"), "Next": _cmd("echo n1"), "Flow": {"Type": "Flow", "Sequence": ["Load", "Next"]}},
                              "S2": {"Type": "SubFolder", "Load": _cmd("echo two"), "Next": _cmd("echo n2"), "Flow": {"Type": "Flow", "Sequence": ["Load", "Next"]}},
                              "Flow": {"Type": "Flow", "Sequence": ["S1", "S2"]}}})
    a = c.attrs_by_asset
    assert set(a) >= {"f_s1__load", "f_s2__load", "f_s1__next", "f_s2__next"}
    assert a["f_s1__next"]["deps"] == ["f_s1__load"] and a["f_s2__next"]["deps"] == ["f_s2__load"]
    assert a["f_s2__load"]["deps"] == ["f_s1__next"]                       # Flow over sub-folders: last job of S1 -> first of S2


def test_reference_path_copies_the_folder_with_its_own_variables(tmp_path):
    c = _run(tmp_path, {
        "TPL": {"Type": "Folder", "OrderMethod": "Manual", "Variables": [{"R": "none"}, {"X": "keep"}],
                "Load": _cmd("load %%R %%X"), "Done": _cmd("done %%R"), "Flow": {"Type": "Flow", "Sequence": ["Load", "Done"]}},
        "MAIN": {"Type": "Folder", "When": {"WeekDays": WEEK},
                 "EU": {"Type": "SubFolder", "ReferencePath": "TPL", "Variables": [{"R": "eu"}]},
                 "US": {"Type": "SubFolder", "ReferencePath": "TPL", "Variables": [{"R": "us"}]}}})
    a = c.attrs_by_asset
    assert a["main_eu__load"]["command"] == "load eu keep" and a["main_us__load"]["command"] == "load us keep"
    assert a["main_us__done"]["deps"] == ["main_us__load"]
    assert not [k for k in a if k.startswith("tpl__")]                     # only a template: not converted a third time


# ------------------------------------------------------------------------------------------------ retries, On statements

def test_retries_need_a_rerun_action_and_a_limit(tmp_path):
    rerun = {"Type": "If", "CompletionStatus": "NOTOK", "R": {"Type": "Action:Rerun"}}
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK},
                              "Both": _cmd(RerunLimit={"Times": "3", "Units": "Minutes", "Every": "5"}, If1=rerun),
                              "Limit": _cmd(RerunLimit={"Times": "3"}), "Action": _cmd(If1=rerun)}})
    a = c.attrs_by_asset
    assert (a["f__both"]["retry_policy_max_retries"], a["f__both"]["retry_policy_delay_seconds"]) == (3, 300)
    assert "retry_policy_max_retries" not in a["f__limit"] and "retry_policy_max_retries" not in a["f__action"]


def test_on_statements_become_the_matching_event(tmp_path):
    mail = {"Type": "Mail", "To": "a@example.com", "Subject": "%%JOBNAME %%$ODATE", "Message": "m"}
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "0100"},
                              "Any": _cmd(I={"Type": "If", "CompletionStatus": "ANY", "M": mail}),
                              "Code": _cmd(I={"Type": "If", "CompletionStatus": "8", "M": {**mail, "Subject": "eight"}}),
                              "Out": _cmd(I={"Type": "If:Output", "Code": "*WARN*", "M": {**mail, "Subject": "warned"}}),
                              "Ok": _cmd(I={"Type": "If", "CompletionStatus": "NOTOK", "K": {"Type": "Action:SetToOK"}, "M": {**mail, "Subject": "was bad"}})}})
    by = {a["then"][0]["subject_template"]: a for a in _docs(c, "EventAutomationComponent")}
    any_ = next(a for s, a in by.items() if "{timestamp@" in s)
    assert [t["type"] for t in any_["when"]] == ["asset_materialized", "step_error"]
    assert "8" in by["eight"]["when"][0]["exception_pattern"] and by["eight"]["when"][0]["asset_keys"] == ["f__code"]
    assert by["warned"]["when"][0]["type"] == "log_pattern"
    assert by["was bad"]["when"][0]["type"] == "asset_check_failed"


def test_exit_code_sets(tmp_path):
    c = _xml(tmp_path, '<JOB JOBNAME="a" TASKTYPE="Command" CMDLINE="x" WEEKDAYS="ALL"><ON STMT="*" CODE="COMPSTAT&lt;5"><DOACTION ACTION="OK"/></ON></JOB>')
    assert c.attrs_by_asset["f__a"]["success_exit_codes"] == [1, 2, 3, 4] or c.attrs_by_asset["f__a"]["success_exit_codes"] == [0, 1, 2, 3, 4]


# ------------------------------------------------------------------------------------------------ conditions

def test_waiting_jobs_run_after_their_time_and_their_dependencies_in_either_order(tmp_path):
    c = _run(tmp_path, {
        "A": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "0100"}, "Up": _cmd(E={"Type": "AddEvents", "Events": [{"Event": "GO"}]})},
        "B": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "0600"}, "Down": _cmd(W={"Type": "WaitForEvents", "Events": [{"Event": "GO"}]})},
        "L": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "2300"}, "Late": _cmd(W={"Type": "WaitForEvents", "Events": [{"Event": "GO"}]})}})
    r = {x["selection"]: x for x in _rules(c)}
    down = next(v for k, v in r.items() if "b__down" in k)
    late = next(v for k, v in r.items() if "l__late" in k)
    assert down["cron_and_all_deps_updated"] == "0 6 * * 1,2,3,4,5" and down["updates_reset_cron"] == "0 0 * * *"
    assert "updates_reset_cron" not in late and "New Day" in _notes(c, "L/Late")


def test_one_condition_added_by_two_jobs_needs_only_one_of_them(tmp_path):
    add = {"Type": "AddEvents", "Events": [{"Event": "GO"}]}
    c = _run(tmp_path, {"A": {"Type": "Folder", "When": {"WeekDays": WEEK}, "U1": _cmd(E=add), "U2": _cmd(E=add)},
                        "B": {"Type": "Folder", "When": {"WeekDays": WEEK}, "D": _cmd(W={"Type": "WaitForEvents", "Events": [{"Event": "GO"}]})}})
    rule = next(r for r in _rules(c) if "b__d" in r["selection"])
    assert "any_deps_updated_since_cron" in rule


def test_a_loop_of_conditions_is_opened_and_reported(tmp_path):
    w = lambda n: {"Type": "WaitForEvents", "Events": [{"Event": n}]}
    e = lambda n: {"Type": "AddEvents", "Events": [{"Event": n}]}
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK}, "A": _cmd(W=w("C"), E=e("A")), "B": _cmd(W=w("A"), E=e("B")), "C": _cmd(W=w("B"), E=e("C"))}})
    a = c.attrs_by_asset
    assert sum(len(a[k].get("deps") or []) for k in ("f__a", "f__b", "f__c")) == 2
    assert any("loop" in _notes(c, f"F/{n}") for n in "ABC")


# ------------------------------------------------------------------------------------------------ cyclic

@pytest.mark.parametrize("every,frm,to,crons", [
    ("10", "0800", "1759", ["*/10 8-17 * * 1,2,3,4,5"]),
    ("45", "0800", "1000", ["0,45 8 * * 1,2,3,4,5", "30 9 * * 1,2,3,4,5"]),
    ("90", "0600", "1200", ["0 6,9,12 * * 1,2,3,4,5", "30 7,10 * * 1,2,3,4,5"]),
])
def test_cyclic_intervals_start_at_the_from_time(tmp_path, every, frm, to, crons):
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": frm, "ToTime": to}, "P": _cmd(Rerun={"Every": every, "Units": "Minutes", "Times": "0"})}})
    s = _scheds(c)
    assert sorted(x["cron_expression"] for x in s.values()) == sorted(crons)
    assert all(x["if_running"] == "skip" for x in s.values())


def test_cyclic_specific_times_do_not_multiply(tmp_path):
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK}, "P": _cmd(RerunSpecificTimes={"At": ["0815", "1230"]})}})
    assert sorted(x["cron_expression"] for x in _scheds(c).values()) == ["15 8 * * 1,2,3,4,5", "30 12 * * 1,2,3,4,5"]


def test_cyclic_until_its_output_says_done(tmp_path):
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "0800", "ToTime": "1000"},
                              "P": _cmd(Rerun={"Every": "10", "Units": "Minutes", "Times": "0"},
                                        I={"Type": "If:Output", "Code": "*READY*", "S": {"Type": "Action:StopCyclicRun"}})}})
    a = c.attrs_by_asset["f__p"]
    assert a["retry_policy_max_retries"] == 12 and a["retry_policy_delay_seconds"] == 600 and "READY" in a["fail_on_output_pattern"]
    assert len(_scheds(c)) == 1 and "_cyclic" not in "".join(_scheds(c))


# ------------------------------------------------------------------------------------------------ transfers, variables

def test_every_transfer_entry_is_copied_in_order(tmp_path):
    c = _run(tmp_path, {
        "L": {"Type": "ConnectionProfile:FileTransfer:Local"},
        "S": {"Type": "ConnectionProfile:FileTransfer:SFTP", "HostName": "h.example.com", "Port": "2222", "User": "u"},
        "F": {"Type": "Folder", "When": {"WeekDays": WEEK},
              "Ship": {"Type": "Job:FileTransfer", "ConnectionProfileSrc": "S", "ConnectionProfileDest": "L", "FileTransfers": [
                  {"Src": "/a.csv", "Dest": "/in/a.csv", "TransferOption": "SrcToDestFileWatcher"}, {"Src": "/b/*.csv", "Dest": "/in/"},
                  {"Src": "/c.csv", "Dest": "/in/c.csv", "PostCommandSrc": "rm /c.csv"}]}}})
    a = c.attrs_by_asset
    assert a["f__ship__1"]["deps"] == ["f__ship__1__file"] and a["f__ship__2"]["deps"] == ["f__ship__1"] and a["f__ship"]["deps"] == ["f__ship__2"]
    assert a["f__ship__1__file"]["condition"] == "sftp_file_exists" and a["f__ship__2"]["wildcard"] == "*.csv"
    assert a["f__ship"]["after_transfer"] == "delete" and a["f__ship"]["sftp_known_hosts"] == "system"
    assert set(next(iter(_scheds(c).values()))["asset_keys"]) >= {"f__ship__1__file", "f__ship__1", "f__ship__2", "f__ship"}


def test_a_dot_joins_a_variable_to_the_text_after_it(tmp_path):
    c = _run(tmp_path, {"F": {"Type": "Folder", "Variables": [{"A": "x"}, {"B": "%%A..csv"}], "J": _cmd()}})
    j = c.m.jobs[0]
    t = lambda s: render(s, j, shell=False).text
    assert (t("%%A.txt"), t("%%A..txt"), t("%%A.%%A"), t("%%B"), t("d_%%$ODATE..csv"), t("a.txt")) == ("xtxt", "x.txt", "xx", "x.csv", "d_{ds_nodash}.csv", "a.txt")


def test_substr_cuts_text_and_dates(tmp_path):
    c = _run(tmp_path, {"F": {"Type": "Folder", "Variables": [{"X": "abcdef"}], "Job1": _cmd()}})
    t = lambda s: render(s, c.m.jobs[0], shell=False)
    assert [t(f"%%SUBSTR {a}").text for a in ("%%X 2 3", "%%JOBNAME 2 63", "%%ODATE 3 4", "%%$ODATE 1 6", "%%$ODATE 3 4")] == ["bcd", "ob1", "{ds:%m%d}", "{ds:%Y%m}", "{ds:%y%m}"]
    assert t("%%SUBSTR %%ODATE 2 2").unresolved == ["%%SUBSTR"]


def test_run_of_a_whole_folder_starts_with_its_first_jobs(tmp_path):
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK}, "A": _cmd(I={"Type": "If", "CompletionStatus": "NOTOK", "R": {"Type": "Run", "Folder": "FIX"}})},
                        "FIX": {"Type": "Folder", "OrderMethod": "Manual", "One": _cmd(), "Two": _cmd(), "Flow": {"Type": "Flow", "Sequence": ["One", "Two"]}}})
    auto = next(a for a in _docs(c, "EventAutomationComponent") if a["then"][0]["type"] == "materialize")
    assert auto["then"][0]["asset_keys"] == ["fix__one", "fix__two"]


# ------------------------------------------------------------------------------------------------ DEFTABLE plug-ins

def test_xml_file_transfer_and_database_jobs_are_read(tmp_path):
    v = lambda n, x: f'<VARIABLE NAME="%%{n}" VALUE="{x}"/>'
    c = _xml(tmp_path, '<JOB JOBNAME="ft" TASKTYPE="Job" APPL_TYPE="FILE_TRANS" WEEKDAYS="ALL">'
             + v("FTP-ACCOUNT", "ACC") + v("FTP-LHOST", "&lt;Local&gt;") + v("FTP-RHOST", "sftp.example.com") + v("FTP-LPATH1", "/out/a.csv") + v("FTP-RPATH1", "/in/a.csv") + v("FTP-UPLOAD1", "1")
             + '</JOB><JOB JOBNAME="q" TASKTYPE="Job" APPL_TYPE="DATABASE" WEEKDAYS="ALL">'
             + v("DB-ACCOUNT", "DW") + v("DB-EXEC_TYPE", "Open Query") + v("DB-QTXT-N001-SUBQ", "0008select 1") + '</JOB>')
    a = c.attrs_by_asset
    assert (a["f__ft"]["source_url"], a["f__ft"]["dest_url"]) == ("/out/a.csv", "sftp://sftp.example.com/in/a.csv")
    assert "select 1" in json.dumps(a["f__q"]) and "0008" not in json.dumps(a["f__q"])


# ------------------------------------------------------------------------------------------------ whole folder, and it runs

def test_folder_end_actions_watch_the_folders_run(tmp_path):
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "0100"}, "A": _cmd(),
                              "I": {"Type": "If", "CompletionStatus": "NOTOK", "M": {"Type": "Mail", "To": "a@example.com", "Subject": "bad", "Message": "m"}}}})
    auto = _docs(c, "EventAutomationComponent")[0]
    assert auto["when"] == [{"type": "run_status", "status": "FAILURE", "job_name": "f_job"}]
    assert next(iter(_scheds(c).values()))["job_name"] == "f_job"


def test_a_project_with_all_of_it_loads_and_runs(tmp_path):
    out = (tmp_path / "out").as_posix()
    mail = {"Type": "Mail", "To": "a@example.com", "Subject": "%%JOBNAME %%$ODATE", "Message": "m"}
    data = {
        "L": {"Type": "ConnectionProfile:FileTransfer:Local"},
        "TPL": {"Type": "Folder", "OrderMethod": "Manual", "Load": _cmd(f"mkdir -p {out} && echo %%R > {out}/%%R..txt"), "Done": _cmd("echo done %%R"),
                "Flow": {"Type": "Flow", "Sequence": ["Load", "Done"]}},
        "MAIN": {"Type": "Folder", "When": {"MonthDays": ["-3"], "FromTime": "0500"},
                 "EU": {"Type": "SubFolder", "ReferencePath": "TPL", "Variables": [{"R": "eu"}]},
                 "US": {"Type": "SubFolder", "ReferencePath": "TPL", "Variables": [{"R": "us"}]},
                 "Ship": {"Type": "Job:FileTransfer", "ConnectionProfileSrc": "L", "ConnectionProfileDest": "L",
                          "FileTransfers": [{"Src": f"{out}/eu.txt", "Dest": f"{out}/sent/eu.txt"}, {"Src": f"{out}/us.txt", "Dest": f"{out}/sent/us.txt", "PostCommandSrc": f"rm {out}/us.txt"}],
                          "E": {"Type": "AddEvents", "Events": [{"Event": "SENT"}]}, "I": {"Type": "If", "CompletionStatus": "ANY", "M": mail}},
                 "Slow": {"Type": "Job:Command", "Command": "exit 8", "I": {"Type": "If", "CompletionStatus": "8", "M": {**mail, "Subject": "eight"}}},
                 "I": {"Type": "If", "CompletionStatus": "NOTOK", "M": {**mail, "Subject": "folder"}},
                 "Flow": {"Type": "Flow", "Sequence": ["EU", "US", "Ship", "Slow"]}},
        "NEXT": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "0700"},
                 "Tell": _cmd("echo told", W={"Type": "WaitForEvents", "Events": [{"Event": "SENT"}]})},
        "POLL": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "0800", "ToTime": "1000"}, "P": _cmd(Rerun={"Every": "45", "Units": "Minutes", "Times": "0"})}}
    src = tmp_path / "all.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    p = convert_to(tmp_path / "proj", src)
    rc, log = dg_check(p)
    assert rc == 0, log[-4000:]
    log = run_in_project(p, (
        "import datetime\n"
        "s = defs.get_schedule_def('main_schedule_1')\n"
        "def tick(day):\n"
        "    ctx = dg.build_schedule_context(instance=dg.DagsterInstance.ephemeral(), repository_def=defs.get_repository_def(), scheduled_execution_time=datetime.datetime(2027, 1, day, 5, tzinfo=datetime.timezone.utc))\n"
        "    return len(s.evaluate_tick(ctx).run_requests)\n"
        "print('TICKS', tick(2), tick(3), tick(4))\n"
        "print('JOB', s.job_name)\n"
        "r = defs.get_job_def(s.job_name).execute_in_process(raise_on_error=False)\n"
        "print('FAILED', sorted(e.step_key for e in r.all_events if e.event_type_value == 'STEP_FAILURE'))\n"
        "import re\n"
        "msg = [e.event_specific_data.error.to_string() for e in r.all_events if e.event_type_value == 'STEP_FAILURE'][0]\n"
        "print('CODE', bool(re.search(r'exited (?:8)\\b', msg)))\n"))
    assert "TICKS 1 0 1" in log and "JOB main_job" in log, log
    assert "FAILED ['main__slow']" in log and "CODE True" in log, log
    sent = tmp_path / "out" / "sent"
    assert (sent / "eu.txt").read_text(encoding="utf-8").strip() == "eu" and (sent / "us.txt").exists()
    assert not (tmp_path / "out" / "us.txt").exists() and (tmp_path / "out" / "eu.txt").exists()


def test_a_bridged_job_starts_like_any_other(tmp_path):
    plug = {"Type": "Job:ApplicationIntegrator:AI Thing", "ConnectionProfile": "X"}
    c = _run(tmp_path, {"F": {"Type": "Folder", "When": {"WeekDays": WEEK, "FromTime": "0400"}, "A": plug, "B": _cmd(), "Flow": {"Type": "Flow", "Sequence": ["A", "B"]}},
                        "M": {"Type": "Folder", "OrderMethod": "Manual", "C": plug}})
    assert next(iter(_scheds(c).values()))["asset_keys"] == ["f__a", "f__b"]
    assert not _rules(c) and len(_scheds(c)) == 1            # the manual folder's job has no rule and no schedule
