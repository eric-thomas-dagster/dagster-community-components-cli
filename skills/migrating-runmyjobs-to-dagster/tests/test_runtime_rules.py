"""How RunMyJobs behaves at run time, checked on generated projects: retries, tolerated failures, calls the chain does not wait for, start times, frames
together with events, events raised only on a real success, values passed between calls or given at launch, dates, and frames (interval, zone, no overlap).
XML fields that no real export showed (JobChainCallSchedulingParameter, JobDefinitionRaiseEvent, FinalStatusHandler) use the names of Redwood's data model."""
import pytest
import yaml
from test_registry_0_10_227 import _docs, _project, _run_in_project

from runmyjobs_to_dagster.convert import _date_template, convert
from runmyjobs_to_dagster.cron import element_to_cron
from runmyjobs_to_dagster.extract_car import load_car
from runmyjobs_to_dagster.model import Call, Chain, FileEvent, Model, Param, ProcessDef, Schedule, Step

BOTH = pytest.mark.parametrize("output", ["components", "python"])
RUN = ("r = job.execute_in_process(raise_on_error=False)\n"
       "print('OUT', r.success, sorted('/'.join(e.asset_key.path) for e in r.get_asset_materialization_events()))\n")


def _os(name, command="echo ok", **kw):
    return ProcessDef(name=name, type="os", command=command, **kw)


def _model(procs, steps, **kw):
    m = Model()
    for p in procs:
        m.processes[p.name] = p
    m.chains["C"] = Chain(name="C", steps=steps, **kw)
    return m


def _shell(r, asset):
    return next(d["attributes"] for d in _docs(r, "ShellCommandAssetComponent") if d["attributes"]["asset_name"] == asset)


def _notes(r):
    return [n for i in r.items for n in i.notes]


# ---- frames ------------------------------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("el, cron", [
    ({"unit": "hours", "every": 2}, "0 */2 * * *"),
    ({"unit": "hours", "every": 1}, "0 * * * *"),
    ({"unit": "hours", "every": 6, "start": "04:30"}, "30 4-23/6 * * *"),
    ({"unit": "minutes", "every": 15, "start": "00:05"}, "5-59/15 * * * *"),
    ({"unit": "minutes", "every": 120}, "0 */2 * * *"),
    ({"unit": "minutes", "every": 90}, None),
])
def test_an_interval_keeps_its_step_and_counts_from_its_start(el, cron):
    assert element_to_cron({"kind": "interval", **el})[0] == cron


def test_every_two_hours_inside_a_window_is_not_every_hour():
    cron, _ = element_to_cron({"kind": "interval", "unit": "hours", "every": 2, "window": {"start": "08:00", "end": "18:00"}})
    assert cron.split()[1].startswith("8-") and cron.split()[1].endswith("/2")


@BOTH
def test_a_schedule_never_overlaps_its_own_run_and_keeps_its_zone(tmp_path, output):
    m = _model([_os("A")], [Step("s", [Call("a", "A")])])
    m.schedules.append(Schedule(name="nightly", target="C", elements=[{"kind": "daily", "at": "22:00"}], time_zone="Europe/Brussels", end="2030-01-31T00:00:00"))
    r = convert(m, output=output, chains="assets")
    s = _docs(r, "CronScheduleComponent")[0]["attributes"]
    assert s["if_running"] == "skip" and s["execution_timezone"] == "Europe/Brussels" and s["end_date"].endswith("+01:00")
    proj = _project(tmp_path, m, output, chains="assets")
    assert _run_in_project(proj, "print('OUT', [(s.name, s.cron_schedule, s.execution_timezone) for s in defs.schedules or []])\n") == [
        "[('nightly', '0 22 * * *', 'Europe/Brussels')]"]


# ---- retries and tolerated failures --------------------------------------------------------------------------------------------------------------------------

def _handled(*handlers, **call):
    return _model([_os("A", "exit 3"), _os("B")], [Step("s1", [Call("a", "A", **call)], status_handlers=list(handlers)), Step("s2", [Call("b", "B")])])


def test_a_restart_uses_the_exports_own_delay_and_never_invents_a_count():
    a = _shell(convert(_handled({"status": "Error", "action": "restart_step", "max": 2, "delay_seconds": 300}), output="components", chains="assets"), "c__a")
    assert (a["retry_policy_max_retries"], a["retry_policy_delay_seconds"]) == (2, 300)
    r = convert(_handled({"status": "Error", "action": "restart_step", "max": None}), output="components", chains="assets")
    assert "retry_policy_max_retries" not in _shell(r, "c__a") and any("no RestartCount" in n for n in _notes(r))


@pytest.mark.parametrize("handlers, call", [
    ([{"status": "Error", "action": "continue"}], {}), ([{"status": "Otherwise", "action": "mark_completed"}], {}),
    ([], {"ignore_status": True}), ([], {"step_waits": False})])
def test_a_tolerated_failure_lets_the_chain_go_on(tmp_path, handlers, call):
    proj = _project(tmp_path, _handled(*handlers, **call), "components", chains="assets")
    assert _run_in_project(proj, RUN) == ["True ['c__a', 'c__b']"]


def test_an_error_handler_wins_over_otherwise(tmp_path):
    m = _handled({"status": "Error", "action": "raise_error"}, {"status": "Otherwise", "action": "continue"})
    assert _run_in_project(_project(tmp_path, m, "components", chains="assets"), RUN) == ["False []"]


def test_the_next_step_does_not_wait_for_a_call_the_step_does_not_wait_for():
    r = convert(_handled(step_waits=False), output="components", chains="assets")
    assert not _shell(r, "c__b").get("deps")


# ---- start times -----------------------------------------------------------------------------------------------------------------------------------------------

@BOTH
def test_a_start_time_after_the_chains_start_puts_a_wait_in_front(tmp_path, output):
    m = _model([_os("A"), _os("B")], [Step("s1", [Call("a", "A")]), Step("s2", [Call("b", "B", start_time="+00:10")])])
    m.schedules.append(Schedule(name="n", target="C", elements=[{"kind": "daily", "at": "01:00"}], time_zone="UTC"))
    r = convert(m, output=output, chains="assets")
    w = _docs(r, "WaitUntilAssetComponent")[0]["attributes"]
    assert (w["asset_name"], w["condition"], w["delay_seconds"], w["deps"]) == ("c__b_start", "delay", 600, ["c__a"])
    assert _docs(r, "CronScheduleComponent")[0]["attributes"]["add_logical_date_tag"] is True
    proj = _project(tmp_path, m, output, chains="assets")
    deps = "g = defs.resolve_asset_graph()\nprint('OUT', sorted(k.to_user_string() for k in g.get(dg.AssetKey('c__b')).parent_keys))\n"
    assert _run_in_project(proj, deps) == ["['c__b_start']"]


def test_a_time_of_day_start_waits_for_that_time():
    m = _model([_os("A")], [Step("s1", [Call("a", "A", start_time="6:30")])])
    w = _docs(convert(m, output="components", chains="assets"), "WaitUntilAssetComponent")[0]["attributes"]
    assert (w["condition"], w["time_of_day"], w["timezone"]) == ("time_of_day", "06:30", "UTC")


# ---- events ----------------------------------------------------------------------------------------------------------------------------------------------------

def _event_model(raiser):
    m = _model([raiser, _os("B")], [Step("s1", [Call("b", "B")])], wait_events=[{"event": "READY", "clears": True, "auto_submit": "Never"}])
    raiser.raise_events = [{"event": "READY", "on": "Completed"}]
    m.schedules.append(Schedule(name="nightly", target="C", elements=[{"kind": "daily", "at": "02:00"}], time_zone="Europe/Brussels"))
    return m


def test_a_frame_and_an_event_become_one_rule_and_no_schedule(tmp_path):
    m = _event_model(_os("RAISER"))
    r = convert(m, output="components", chains="assets")
    assert not _docs(r, "CronScheduleComponent")
    rules = _docs(r, "AutomationConditionApplicatorComponent")[0]["attributes"]["rules"]
    assert [(x["cron_and_all_deps_updated"], x["cron_timezone"], x["selection"]) for x in rules if "cron_and_all_deps_updated" in x] == [
        ("0 2 * * *", "Europe/Brussels", 'key:"c__b"')]
    proj = _project(tmp_path, m, "components", chains="assets")
    script = ("inst = dg.DagsterInstance.ephemeral()\nimport datetime as dt\nZ = dt.timezone.utc\n"
              "t = [dt.datetime(2030, 1, 10, 0, 30, tzinfo=Z), dt.datetime(2030, 1, 10, 1, 30, tzinfo=Z)]\n"
              "r = dg.evaluate_automation_conditions(defs=defs, instance=inst, evaluation_time=t[0])\n"
              "r2 = dg.evaluate_automation_conditions(defs=defs, instance=inst, cursor=r.cursor, evaluation_time=t[1])\n"
              "print('OUT', r.get_num_requested(dg.AssetKey('c__b')), r2.get_num_requested(dg.AssetKey('c__b')))\n")
    assert _run_in_project(proj, script) == ["0 0"]                       # the frame passed, the event was not raised: nothing starts


@pytest.mark.parametrize("command, raised", [("echo fine", True), ("exit 4", False)])
def test_a_tolerated_step_raises_its_event_only_when_it_really_succeeded(tmp_path, command, raised):
    m = _model([_os("LOAD", command, raise_events=[{"event": "READY", "on": "Completed"}]), _os("AFTER")],
               [Step("s1", [Call("load", "LOAD", ignore_status=True)]), Step("s2", [Call("after", "AFTER")])])
    m.processes["W"] = _os("W", wait_events=[{"event": "READY", "clears": True, "auto_submit": "Always"}])
    r = convert(m, output="components", chains="assets")
    ev = _shell(r, "c__load")["on_success_asset_keys"][0]
    out = _run_in_project(_project(tmp_path, m, "components", chains="assets"), RUN)[0]
    assert (ev in out) is raised and "c__after" in out


# ---- values ----------------------------------------------------------------------------------------------------------------------------------------------------

@BOTH
def test_a_value_of_an_earlier_call_reaches_the_later_one(tmp_path, output):
    out = tmp_path / "got.txt"
    m = _model([_os("COUNT", "echo counting\nP_ROWS=42", parameters=[Param("P_ROWS", direction="out")]),
                _os("USE", f'echo "rows=$P_ROWS" > {out.as_posix()}', parameters=[Param("P_ROWS")])],
               [Step("s1", [Call("count", "COUNT")]), Step("s2", [Call("use", "USE", output_refs={"P_ROWS": {"process": "COUNT", "param": "P_ROWS"}})])])
    assert _run_in_project(_project(tmp_path, m, output, chains="assets"), RUN) == ["True ['c__count', 'c__use']"]
    assert out.read_text(encoding="utf-8") == "rows=42\n"


def test_a_failing_step_still_fails_when_its_value_is_returned(tmp_path):
    m = _model([_os("COUNT", "P_ROWS=42\nfalse", parameters=[Param("P_ROWS", direction="out")]), _os("USE", "echo $P_ROWS", parameters=[Param("P_ROWS")])],
               [Step("s1", [Call("count", "COUNT")]), Step("s2", [Call("use", "USE", output_refs={"P_ROWS": {"process": "COUNT", "param": "P_ROWS"}})])])
    assert _run_in_project(_project(tmp_path, m, "components", chains="assets"), RUN) == ["False []"]


def test_a_mandatory_value_with_none_in_the_export_is_asked_for_at_launch(tmp_path):
    out = tmp_path / "got.txt"
    m = _model([_os("A", f'echo "r=$REGION" > {out.as_posix()}', parameters=[Param("REGION", mandatory=True)])],
               [Step("s1", [Call("a", "A", param_refs={"REGION": "P_REGION"})])], parameters=[Param("P_REGION", mandatory=True)])
    assert _shell(convert(m, output="components", chains="assets"), "c__a")["env_from_config"] == {"REGION": None}
    script = ("try:\n    job.execute_in_process(raise_on_error=False); print('OUT ran')\nexcept Exception as e:\n    print('OUT', type(e).__name__)\n"
              "r = job.execute_in_process(run_config={'ops': {'c__a': {'config': {'REGION': 'EMEA'}}}})\nprint('OUT', r.success)\n")
    assert _run_in_project(_project(tmp_path, m, "components", chains="assets"), script)[1] == "True"
    assert out.read_text(encoding="utf-8") == "r=EMEA\n"


@pytest.mark.parametrize("expr, tmpl", [("=Time.now('yyyyMMdd')", "{ts:%Y%m%d}"), ("=Time.format(Time.now(), 'yyyy-MM-dd HH:mm')", "{ts:%Y-%m-%d %H:%M}"),
                                        ("=Time.now('EEE')", None), ("=Table.x('a')", None)])
def test_now_in_a_format_becomes_a_run_time_template(expr, tmpl):
    assert _date_template(expr) == tmpl


def test_a_date_parameter_is_the_runs_date(tmp_path):
    out = tmp_path / "got.txt"
    m = _model([_os("A", f'echo "$DAY" > {out.as_posix()}', parameters=[Param("DAY")])], [Step("s1", [Call("a", "A", params={"DAY": "=Time.now('yyyyMMdd')"})])])
    assert _run_in_project(_project(tmp_path, m, "components", chains="assets"), RUN)[0].startswith("True")
    assert len(out.read_text(encoding="utf-8").strip()) == 8 and out.read_text(encoding="utf-8").strip().isdigit()


def test_the_file_that_raised_the_event_is_handed_to_the_step(tmp_path):
    m = _model([_os("A", 'echo "$P"', parameters=[Param("P")])], [Step("s1", [Call("a", "A", params={"P": "=waitEvents.FILE_IN.finalPath"})])])
    m.file_events.append(FileEvent(name="FILE_IN", target="C", directory="/in", pattern="*.csv"))
    r = convert(m, output="components", chains="assets")
    assert _shell(r, "c__a")["env_from_config"] == {"P": None}
    assert _docs(r, "FilesystemMonitorSensorComponent")[0]["attributes"]["run_config_template"] == {"ops": {"c__a": {"config": {"P": "{file_path}"}}}}
    _run_in_project(_project(tmp_path, m, "components", chains="assets"), "print('OUT loaded')\n")


def test_redwood_agent_commands_are_reported():
    r = convert(_model([_os("A", "jftp put x\nmajftp=1")], [Step("s", [Call("a", "A")])]), output="components", chains="assets")
    assert any("jftp" in n and "not converted" in n for n in _notes(r))


@pytest.mark.parametrize("spelling", ["MilliSeconds", "Milliseconds"])
def test_a_sleep_is_kept_however_its_parameter_is_spelled(spelling):
    m = _model([_os("A")], [Step("s1", [Call("a", "A")]), Step("s2", [Call("nap", "System_Sleep", params={spelling: "5000"})])])
    r = convert(m, output="components", chains="assets")
    assert _docs(r, "WaitUntilAssetComponent")[0]["attributes"]["delay_seconds"] == 5


# ---- what the export reader takes from the XML -------------------------------------------------------------------------------------------------------------------

def _car(tmp_path, chain_body="", frame="", definition=""):
    d = tmp_path / "car"
    d.mkdir()
    script = "<Script><Source>echo hi</Source></Script>"
    t = '<JobDefinitionType type="JobDefinitionType" path="GLOBAL.BASH" />'
    (d / "a.xml").write_text(f"<JobDefinition><Name>A</Name>{t}{definition}{script}</JobDefinition>", encoding="utf-8")
    (d / "b.xml").write_text(f"<JobDefinition><Name>B</Name>{t}{script}</JobDefinition>", encoding="utf-8")
    (d / "c.xml").write_text(f'<JobDefinition><Name>C</Name><JobDefinitionType type="JobDefinitionType" path="GLOBAL.JobChain" /><JobChain>{chain_body}</JobChain></JobDefinition>', encoding="utf-8")
    if frame:
        (d / "f.xml").write_text(frame, encoding="utf-8")
    return load_car(d)[0]


def _step(seq, call, extra=""):
    return f"<JobChainStep><Name>s{seq}</Name><SequenceNumber>{seq}</SequenceNumber>{extra}<JobChainCall><SequenceNumber>1</SequenceNumber>{call}</JobChainCall></JobChainStep>"


A, B = '<JobDefinition type="JobDefinition" path="GLOBAL.A" />', '<JobDefinition type="JobDefinition" path="GLOBAL.B" />'


def test_a_steps_restart_count_includes_the_first_run_and_a_definitions_does_not(tmp_path):
    handler = "<JobChainStepStatusHandler><Status>Error</Status><Action>RestartStep</Action></JobChainStepStatusHandler>"
    m = _car(tmp_path, _step(1, A, "<RestartCount>3</RestartCount>" + handler),
             definition="<RestartCount>3</RestartCount><FinalStatusHandler><Status>Error</Status><Action>Restart</Action></FinalStatusHandler>")
    assert m.chains["C"].steps[0].status_handlers[0]["max"] == 2
    assert (m.processes["A"].max_starts, m.processes["A"].retry_delay_seconds) == (4, 15)


def test_a_definitions_restart_count_alone_is_only_a_limit(tmp_path):
    m = _car(tmp_path, _step(1, A), definition="<RestartCount>3</RestartCount>")
    assert m.processes["A"].max_starts == 1 and any("only a limit" in n for n in m.processes["A"].extraction_notes)


def test_the_flags_and_values_of_a_call_are_read(tmp_path):
    ref = ('<JobChainCallInReferenceParameter><LocalJobDefinitionParameter type="JobDefinitionParameter" path="GLOBAL.B.P" />'
           '<SourceJobDefinitionParameter type="JobDefinitionParameter" path="GLOBAL.{}.Q" /></JobChainCallInReferenceParameter>')
    m = _car(tmp_path, _step(1, A + "<IgnoreStatus>true</IgnoreStatus>")
             + _step(2, B + "<StepWaitingOnJob>false</StepWaitingOnJob><JobChainCallSchedulingParameter><Name>StartTime</Name><Expression>+01:00</Expression>"
                     "</JobChainCallSchedulingParameter>" + ref.format("A")) + _step(3, B + ref.format("C")))
    one, two, three = (s.calls[0] for s in m.chains["C"].steps)
    assert one.ignore_status and one.step_waits and not two.step_waits and two.start_time == "+01:00"
    assert two.output_refs == {"P": {"process": "A", "param": "Q"}} and not two.param_refs
    assert three.param_refs == {"P": "Q"} and not three.output_refs


def test_a_raised_event_is_read(tmp_path):
    m = _car(tmp_path, _step(1, A), definition='<JobDefinitionRaiseEvent><StatusToRaiseOn>C</StatusToRaiseOn><EventDefinition type="EventDefinition" path="GLOBAL.READY" /></JobDefinitionRaiseEvent>')
    assert m.processes["A"].raise_events == [{"event": "READY", "on": "Completed"}]


def test_a_frame_keeps_its_zone_and_start(tmp_path):
    frame = ('<SubmitFrame><Name>F</Name><SubmitFrameElement><Unit>Hours</Unit><EveryNumberOf>6</EveryNumberOf><StartTime>7200000</StartTime>'
             '<StartTimeZone type="TimeZone" path="GLOBAL.Europe/Brussels" /></SubmitFrameElement></SubmitFrame>')
    d = _car(tmp_path, _step(1, A), frame)
    assert d.schedules == []                                     # not bound to anything yet
    (tmp_path / "car" / "g.xml").write_text('<JobGroup><Name>G</Name><JobDefinition type="JobDefinition" path="GLOBAL.C" /><SubmitFrame type="SubmitFrame" path="GLOBAL.F" /></JobGroup>', encoding="utf-8")
    s = load_car(tmp_path / "car")[0].schedules[0]
    assert s.time_zone == "Europe/Brussels" and s.elements[0]["start"] == "02:00"


def test_a_time_window_on_a_definition_makes_the_job_wait(tmp_path):
    m = _car(tmp_path, _step(1, A), definition='<TimeWindow type="TimeWindow" path="GLOBAL.Workdays" />')
    assert any("WAIT" in n and "Workdays" in n for n in m.processes["A"].extraction_notes) and not m.processes["A"].run_window


def test_the_generated_yaml_is_valid():
    r = convert(_event_model(_os("RAISER")), output="components")
    assert all(yaml.safe_load(d) for k, v in r.files.items() if k.endswith("defs.yaml") for d in v.split("\n---\n"))
