"""Map a RunMyJobs Model onto a Dagster project and a migration report."""

import json
import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from .cron import calendar_condition, element_to_cron, max_gap_minutes
from .integrations import detect, mirrored_asset_key
from .model import Call, Chain, Model, Param, ProcessDef, Step
from .questions import chain_questions, render_questions
from .runtime import RUNTIME_SOURCE

CONVERTED, REVIEW, UNMAPPED = "converted", "needs review", "unmapped"

# Registry release this converter was last verified against (generated components were loaded and run on Dagster with it) and the oldest
# release a generated project may pin: `to_env_var`/`subject_env_var` on email_send_asset, `run_window_exclude_dates` and `dry_run` on every
# chain component first appear in 0.10.206; 0.10.207 adds `pool`, `retry_policy_*`, `dry_run` and `step_timeout_seconds` to the asset form of
# dbt_cloud_trigger_job (with a working dbt_cloud_resource) and run-config `body`/`html_body` on email_send_asset (read from the installed classes
# and run: tests/test_convert.py, "registry 0.10.207 adoption"); 0.10.210 adds the named recurring rules of `run_window_exclude_dates` (last_business_day,
# first_business_day, month_end, month_start, weekend), which the loader now passes through.
# 0.10.226: the SAP `variant_name`, cron_schedule's `calendar_condition` and `existing_job_name`, and registry components inside python output (run in
# generated projects: tests/test_registry_components.py). All three fields are older than 0.10.217.
# 0.10.227 (templates PRs #137-#151): `run_window_only_on`, `run_window_holidays`, `run_window_holiday_calendar` and the wider calendar vocabulary on every
# chain component, `holidays` / `holiday_calendar` on cron_schedule, `interpreter` + `script` on shell_command_asset and task_chain_asset command steps,
# per-step `timeout_seconds` / `retries` / `continue_on_failure` and the `email` / `sap_job` step types on task_chain_asset, `continue_on_failure` and
# `fail_on_output_pattern` on shell_command_asset, `dry_run` / `pool` on wait_until_asset, and `description` / `owners` / `asset_tags` / `run_window*` on
# dbt_cloud_trigger_job. A generated project uses them, so it pins 0.10.227.
# 0.10.230 (templates PRs #167, #169): `on_window_closed: continue` on every windowed component (a closed window materializes marked skipped, so the
# steps after it run, as in RunMyJobs), `freshness_max_lag_minutes` on the SQL, email, SAP, wait and dbt Cloud components, `failure_check: warn` on
# the shell and task chain components, and the automation applicator read from a multi-document defs.yaml. Run: tests/test_registry_0_10_230.py.
# 0.10.232 (templates #215): runmyjobs_integration `api_style: inbound_rest` (POST /rest/v1/Job/<definition>/submit, X-API-KEY), `verify_ssl`; the
# opt-in `convert --bridge` writes it for definitions the converter cannot translate. Its other changed defaults (wait_until_asset op name,
# controlm_integration demo_mode/verify_ssl, sort stable, cross_tab concat) touch nothing the converter writes. Run: tests/test_bridge.py.
# 0.10.234 / 0.10.235 (templates #234, #248, #265): the Control-M SAP asks on sap_job_trigger_asset (job_count_selector, steps, variant_parameters,
# events, monitor, restart, job log / spool, wait_for_child_jobs), the full SAP schema (job_class and target_server listed; SAP ids kept as text) and the
# opt-in resource_gate on shell_command_asset, sql_asset and wait_until_asset. The converter now passes SAP_AbapRun's JOBCLASS as `job_class` (the field
# is older; 0.10.235 lists it in the schema); the rest is not adopted (component-wishlist-open.md says why). Run: tests/test_registry_0_10_235.py.
# 0.10.328: `if_running: skip` on every schedule, `cron_and_all_deps_updated` rules, `env_from_upstream`, `env_from_config`, `return_last_stdout_line` and
# `on_success_asset_keys` on shell_command_asset; text fields keep text that looks like a number. Run: tests/test_runtime_rules.py.
VERIFIED_REGISTRY = "0.10.328"
MIN_REGISTRY = "0.10.328"

# Every generated registry component takes its dry-run switch from the environment when the definitions load: gate 4 sets RMJ_DRY_RUN=1,
# production leaves it unset (the expression is then false). Verified on 0.10.206 and 0.10.207: loads with the variable unset, set, and runs for real when unset.
DRY_RUN_EXPR = "{{ env.RMJ_DRY_RUN == '1' }}"


def slug(name: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z]+", "_", name).strip("_").lower()
    return f"_{s}" if s[:1].isdigit() else (s or "unnamed")


@dataclass
class Item:
    kind: str       # process_definition | chain | schedule | queue
    source: str
    artifact: str
    status: str
    notes: list[str] = field(default_factory=list)
    expected: dict = field(default_factory=dict)   # what the generated project should contain (checked by `validate`)
    caveat: str = ""                               # "stub" (fails loudly with RMJ-CAVEAT) | "degraded" (translated with a known difference) | ""


@dataclass
class Result:
    code: str                       # all generated Python joined (python output: the per-group modules in `files`; components output: the fallback steps)
    items: list[Item]
    pools: dict[str, int | None]
    output: str = "python"          # python | components
    files: dict[str, str] = field(default_factory=dict)   # components output: path under src/<pkg>/ -> content
    questions: dict[str, list[str]] = field(default_factory=dict)   # per chain: what only the customer can answer (see questions.py)
    coverage: dict[str, dict] = field(default_factory=dict)         # per chain (or standalone process): how its calls are emitted (see `coverage_of`)


def coverage_of(counts: dict) -> dict:
    """Emission mix of one chain's (or standalone process's) calls: registry-component assets (a step collapsed into a TaskChainAssetComponent counts as a
    component), generated Python, loud stubs. `component_share` is components over calls: use of registry components, not how much was translated."""
    c, p, s = counts.get("component", 0), counts.get("python", 0), counts.get("stub", 0)
    total = c + p + s
    return {"calls": total, "component": c, "python": p, "stub": s, "component_share": round(c / total, 3) if total else 0.0}


def _literal(value) -> str:
    return repr(value)


def _on_error(step: Step) -> list[dict]:
    """The handlers that react to a call ending in Error: the Error ones, else the Otherwise ones (RunMyJobs looks at Otherwise last)."""
    named = [h for h in step.status_handlers if str(h.get("status", "")).lower() in ("error", "failed")]
    return named or [h for h in step.status_handlers if str(h.get("status", "")).lower() == "otherwise"]


_GOES_ON = ("mark_completed", "continue")


def _retries_from_handlers(step: Step, items_notes: list[str]) -> tuple[int | None, int | None]:
    """(retries, delay in seconds) from a restart handler; the other handler actions are reported (mark_completed and continue are applied by the caller)."""
    retries = delay = None
    applies = _on_error(step)
    for h in step.status_handlers:
        act = h.get("action")
        if act == "restart_step" and h in applies:
            retries = h.get("max", 1)
            if retries is None:
                items_notes.append("the step restarts on Error but the export has no RestartCount: no automatic retry is written; set retry_policy_max_retries to the "
                                   "limit shown in the RunMyJobs editor minus one")
                continue
            retries = int(retries)
            delay = int(h["delay_seconds"]) if h.get("delay_seconds") else None
        elif act == "raise_error" and h in applies:
            items_notes.append(f"on Error the step raises {h.get('message', '')!r}" + (f" with return code {h['return_code']}" if h.get("return_code") else "")
                               + ": a failing step already fails this way; the text is only in the log")
        elif act in _GOES_ON and h in applies:
            pass            # applied by the caller (ignore_failure)
        else:
            items_notes.append(f"status handler {h!r} has no automatic mapping (see MIGRATION.md notes)")
    return retries, delay


def _ignores_failure(step: Step, call: Call) -> bool:
    return call.ignore_status or not call.step_waits or any(h.get("action") in _GOES_ON for h in _on_error(step))


def _why_ignored(step: Step, call: Call) -> str:
    if call.ignore_status:
        return "IgnoreStatus is set on the call"
    if not call.step_waits:
        return "StepWaitingOnJob is off on the call (the next steps neither wait for it nor count its status)"
    return ("on Error RunMyJobs goes on to the next step (Continue)" if any(h.get("action") == "continue" for h in _on_error(step))
            else "on Error RunMyJobs marks this step completed")


_REVIEW_MARKERS = ("not enforced", "not converted", "no automatic", "mandatory", "not set here", "is ignored", "not applied", "not evaluated")
_MARK_COMPLETED_NOTE = (": here the step's failure is recorded on the materialization (continue_on_failure: "
                        "metadata failed, exit_code, failure_reason; python output: logged by the runtime) and the chain continues; the asset check "
                        "tolerated_failure (WARN) fails when the latest materialization recorded a failure, so it stays visible (failure_check: warn, "
                        "0.10.230; generated Python: the runtime's rmj_tolerated_failure_check)")


def _apply_mark_completed(step: Step, call: Call, plan: "Plan", notes: list[str], comp: bool = False) -> None:
    """RunMyJobs 'mark completed' on Error: shell, script and Python steps record the failure and carry on (`continue_on_failure` on the shell component,
    0.10.227; the runtime's ignore_failure in python output). SQL, mail, SAP and dbt Cloud steps do the same when written as a registry component
    (`continue_on_failure` + `failure_check: warn` on those components since 0.10.232, templates #197); their generated Python has no such switch, so
    there a failure still fails the step (reported). Inside a task chain every step type takes `continue_on_failure` (see _collapse_chain)."""
    if not _ignores_failure(step, call):
        return
    why = _why_ignored(step, call)
    if plan.kind in ("os", "python", "hvr_refresh", "script"):
        plan.ignore_failure = True
        notes.append(why + _MARK_COMPLETED_NOTE)
    elif plan.kind in ("sql", "mail", "sap", "dbt_cloud"):
        plan.mark_completed = True
        as_component = comp or plan.kind == "sap" or (plan.run_window and plan.kind in ("sql", "mail") and not plan.config_params)
        notes.append(why + _MARK_COMPLETED_NOTE if as_component else
                     f"{why}; applied only where the step is a registry component (--output components: "
                     f"continue_on_failure + failure_check: warn); this generated {plan.kind} step still fails on error")
    else:
        notes.append(f"{why}; not applied to a {plan.kind} step (a failure still fails it)")


_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# RunMyJobs built-in time windows whose open days the registry `run_window` (`HH:MM-HH:MM tz days`) expresses exactly: a whole day on fixed weekdays.
# Read from the window's built-in name (System_Week_Friday and System_Week_WorkDays are in the fixtures); the built-in TimeWindow objects are never
# in an export, so their definitions are not read. Work days = Monday to Friday.
_WEEK_WINDOWS = {**{f"System_Week_{d}": (d[:3].lower(),) for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")},
                 "System_Week_WorkDays": _DAYS[:5]}
# Built-in windows open on one day of the month: since 0.10.227 (templates PR #143) `run_window_only_on` opens a window only on a calendar rule, so IsOpen
# becomes that rule in run_window_only_on and IsClosed the same rule in run_window_exclude_dates, judged on the date in run_window's zone.
_ONLY_ON_WINDOWS = {"System_Month_End": ("month_end", "the last day of the month"),
                    "System_Month_LastWorkDay": ("last_business_day", "the last working day of the month")}
# tzdata 2024b made these legacy names links to a city zone with the same rules; the registry resolves the zone with zoneinfo and falls back to UTC
# when it cannot, so a city name (present in every tzdata) is the safe spelling.
_TZ_LINKS = {"CET": "Europe/Brussels", "MET": "Europe/Brussels", "EET": "Europe/Athens", "WET": "Europe/Lisbon"}


def _known_zone(zone: str) -> bool:
    """False only when this machine has a time zone database and the zone is not in it (the registry would fall back to UTC without a word)."""
    import zoneinfo
    try:
        zoneinfo.ZoneInfo(zone)
        return True
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return not zoneinfo.available_timezones()


@dataclass(frozen=True)
class Window:
    """What a precondition (or a process's own window) becomes on a registry component: `run_window` plus its calendar rules."""
    run_window: str = ""
    only_on: tuple = ()
    exclude: tuple = ()


def _zone(tz: str) -> str | None:
    zone = _TZ_LINKS.get(tz.upper(), tz) if tz else ""
    return zone if zone and (zone == "UTC" or (re.fullmatch(r"[A-Za-z_]+/[A-Za-z_]+", zone) and _known_zone(zone))) else None


def _precondition_window(pre: dict | None, what: str) -> tuple[Window | None, str]:
    """(window, note) for a precondition. The window enforces it exactly on a registry component; Window() when there is no precondition, None when it
    cannot be enforced (the note then says why and contains 'not enforced')."""
    if not pre:
        return Window(), ""
    tw, status, tz, expr = pre.get("time_window", ""), str(pre.get("status") or "IsOpen"), pre.get("time_zone", ""), pre.get("expression", "")
    said = (f"{what} runs only if time window {tw} is {status.replace('Is', '').lower()}" + (f" ({tz})" if tz else "")) if tw else f"{what} has a precondition"
    if expr:
        return None, ((said + " and" if tw else f"{what} runs only if") + f" expression {expr!r} holds: not enforced (an expression precondition has no registry equivalent; "
                      "a constant false means the call never runs in RunMyJobs: disable or remove it here)")
    if tw not in _WEEK_WINDOWS and tw not in _ONLY_ON_WINDOWS:
        return None, said + ": not enforced (a custom time window: its hours and days are not in the converted objects; write them into run_window by hand)"
    zone = _zone(tz)
    if not zone:
        return None, said + f": not enforced (time zone {tz or '(none)'!r} is not an IANA name the run_window can use)"
    if status not in ("IsOpen", "IsClosed"):
        return None, said + f": not enforced (time window status {status!r} is not IsOpen or IsClosed)"
    renamed = f"; {tz} is written as {zone} (the same rules)" if zone != tz else ""
    if tw in _ONLY_ON_WINDOWS:
        rule, desc = _ONLY_ON_WINDOWS[tw]
        whole = f"00:00-24:00 {zone}"
        win = Window(whole, only_on=(rule,)) if status == "IsOpen" else Window(whole, exclude=(rule,))
        field_ = "run_window_only_on" if status == "IsOpen" else "run_window_exclude_dates"
        return win, (said + f": enforced as run_window {whole!r} with {field_} [{rule}] ({'open only on' if status == 'IsOpen' else 'closed on'} {desc}, "
                     f"judged on the date in {zone}; on other days the asset skips instead of running, as RunMyJobs marks the call Skipped)"
                     + ("; business days are Monday to Friday: if the RunMyJobs window also skips holidays, add run_window_holidays or run_window_holiday_calendar "
                        "to the definition in the model" if rule == "last_business_day" else "") + _SKIP_DOWNSTREAM + renamed)
    days = _WEEK_WINDOWS[tw]
    if status == "IsClosed":
        days = tuple(d for d in _DAYS if d not in days)
    window = f"00:00-24:00 {zone} {','.join(days)}"
    return Window(window), (said + f": enforced as run_window {window!r} (on other days the asset skips instead of running; RunMyJobs marks the call Skipped)" + _SKIP_DOWNSTREAM + renamed)


_SKIP_DOWNSTREAM = ("; on those days the asset does no work and is materialized marked skipped (on_window_closed: continue, 0.10.230: metadata "
                    "skipped: true, skip_reason: window_closed), so the steps after it still run, as RunMyJobs goes on to the next step "
                    "(python output does not enforce the window unless the call is a registry component)")


def _parse_rw(rw: str) -> tuple[str, str, frozenset]:
    """(hours, zone, open days) of a run_window string; no day list means every day, no zone means UTC."""
    parts = rw.split()
    zone, days = "UTC", frozenset(_DAYS)
    for p in parts[1:]:
        if re.fullmatch(r"[a-z]{3}(,[a-z]{3})*", p):
            days = frozenset(p.split(","))
        else:
            zone = p
    return parts[0], zone, days


def _combine(wins: list[Window]) -> tuple[Window | None, str]:
    """One Window holding all of `wins` (they all apply in RunMyJobs), or (None, why) when one registry run_window cannot hold them."""
    rws = sorted({w.run_window for w in wins})
    rw = rws[0]
    if len(rws) > 1:
        parsed = {r: _parse_rw(r) for r in rws}
        zones = {z for _, z, _ in parsed.values()}
        partial = [r for r, (h, _, d) in parsed.items() if h != "00:00-24:00" or d != frozenset(_DAYS)]    # whole day, every day: adds nothing in its zone
        if len(zones) > 1:
            return None, f"windows {rws} all apply in RunMyJobs; one run_window cannot hold them"
        if all(parsed[r][0] == "00:00-24:00" for r in rws):
            days = frozenset.intersection(*(d for _, _, d in parsed.values()))
            if not days:
                return None, f"windows {rws} are never open on the same day"
            rw = f"00:00-24:00 {zones.pop()}" + ("" if days == frozenset(_DAYS) else " " + ",".join(d for d in _DAYS if d in days))
        elif len(partial) == 1:
            rw = partial[0]
        else:
            return None, f"windows {rws} all apply in RunMyJobs; one run_window cannot hold them"
    only = sorted({w.only_on for w in wins if w.only_on})
    if len(only) > 1:
        return None, f"the windows open only on {' and only on '.join(str(list(o)) for o in only)}; one run_window_only_on cannot hold both (it opens on any one entry)"
    exclude = tuple(dict.fromkeys(e for w in wins for e in w.exclude))
    return Window(rw, only[0] if only else (), exclude), ""


def _own_window(proc: ProcessDef) -> Window:
    return Window(proc.run_window, tuple(proc.run_window_only_on)) if proc.run_window else Window()


def _call_window(step: Step, call: Call, own: Window | str = Window()) -> tuple[Window | None, list[str]]:
    """The window for a call from its step's and its own preconditions, combined with the process's own window `own`. None when any of them
    cannot be enforced (the notes say which)."""
    if isinstance(own, str):
        own = Window(own)
    notes: list[str] = []
    wins: list[Window] = []
    ok = True
    for pre, what in ((step.precondition, f"step {step.name!r}"), (call.precondition, "the call")):
        w, note = _precondition_window(pre, what)
        if note:
            notes.append(note)
        if w is None:
            ok = False
        elif w.run_window:
            wins.append(w)
    if not ok:
        return None, notes
    if own.run_window:
        wins.append(own)
    if not wins:
        return Window(), notes
    combined, why = _combine(wins)
    if combined is None:
        return None, notes + [why + ": not enforced"]
    if len({w.run_window for w in wins}) > 1:
        notes.append("the windows are combined: open only on the days all of them are open")
    return combined, notes


def _apply_window(plan: "Plan", w: Window) -> None:
    plan.run_window = w.run_window
    plan.only_on = list(w.only_on)
    plan.exclude_dates = list(dict.fromkeys(list(plan.exclude_dates) + list(w.exclude)))


def _window_attrs(plan: "Plan") -> dict:
    """The run-window fields of a registry component (0.10.227 vocabulary). Holidays only matter with a window, so they are written only with one.
    A closed window does no work but still materializes (on_window_closed: continue, 0.10.230), so the steps after it run as in RunMyJobs; the
    hand-written model can ask for skip_downstream on a process or chain instead."""
    if not plan.run_window:
        return {}
    return {"run_window": plan.run_window, "on_window_closed": plan.on_window_closed or "continue", "run_window_exclude_dates": plan.exclude_dates or None, "run_window_only_on": plan.only_on or None,
            "run_window_holidays": plan.holidays or None, "run_window_holiday_calendar": plan.holiday_calendar or None}


@dataclass
class Plan:
    """What one call (or standalone process) becomes, independent of the output form."""
    asset: str
    kind: str                       # os | python | sql | dbt_cloud | hvr_refresh | stub
    group: str
    command: str = ""
    params: dict = field(default_factory=dict)
    timeout: int | None = None
    run_as: str = ""
    conn_env: str = ""
    retries: int | None = None
    retry_delay: int | None = None  # seconds between tries (default 60)
    env_upstream: dict = field(default_factory=dict)     # parameter -> asset whose value it takes (an Out parameter of an earlier call): env_from_upstream
    env_config: dict = field(default_factory=dict)       # parameter -> default (None = must be given): env_from_config
    returns: str = ""               # an Out parameter a later call reads: printed last and returned (return_last_stdout_line)
    templates: bool = False         # a parameter holds a run-time date template ({ts:%Y%m%d}): template_vars
    pool: str = ""
    deps: list = field(default_factory=list)
    description: str = ""
    meta: dict = field(default_factory=dict)
    status: str = CONVERTED
    stub_reason: str = ""
    stub_source: str = ""           # source kept with the stub (RedwoodScript, a CMD script)
    stub_lang: str = "RedwoodScript"
    source: str = ""
    integ: dict = field(default_factory=dict)   # recognised integration details (dbt Cloud job id, HVR channel)
    exit_codes: list = field(default_factory=list)   # extra exit codes counted as success
    run_window: str = ""            # skip, not fail, outside this window (components output only)
    exclude_dates: list = field(default_factory=list)   # ISO dates or calendar rules the run_window excludes: run_window_exclude_dates
    only_on: list = field(default_factory=list)          # the window opens only on these: run_window_only_on (0.10.227)
    holidays: list = field(default_factory=list)         # run_window_holidays
    holiday_calendar: str = ""                           # run_window_holiday_calendar (needs the `holidays` package on the code location)
    on_window_closed: str = ""                           # hand-written override skip_downstream (default continue: RunMyJobs goes on past a closed window)
    interpreter: str = ""                                # kind "script": the interpreter (perl, csh, ksh, pwsh, cmd) that runs `command` as a script file
    script_kind: str = ""                                # kind "script": the definition type (perl, csh, ksh, powershell, cmd)
    fail_pattern: str = ""                               # fail_on_output_pattern (a JobFileSearch that sets Error)
    ignore_failure: bool = False    # RunMyJobs 'mark completed' on error: log the failure and carry on
    mark_completed: bool = False    # the same on a sql / mail / sap / dbt_cloud step: applied on its registry component only (continue_on_failure, 0.10.232)
    config_params: list = field(default_factory=list)   # parameters with no value in the export: python output takes them as run config
    partitions: dict = field(default_factory=dict)      # the chain's hand-written run-date partitions (Chain.partitions)
    owners: list = field(default_factory=list)          # hand-written owners (the process's, else its chain's)


_UNPARSED_HINTS = {      # candidates only: what each object type would have to become; none of these is converted today
    "TimeWindow": "a time window or calendar: copy its hours, days and closed dates into `run_window` / `run_window_exclude_dates` on the process or chain in the model YAML",
    "AlertSource": "alerting: candidates are a run-failure sensor or an `EventAutomationComponent` notification action",
    "Library": "library code that RedwoodScript or other definitions call: it travels with the RedwoodScript that uses it (port together)",
    "ProcessServer": "a process server (where processes run): Dagster runs code in the code location; note which jobs depend on a server's host or OS user",
    "Resource": "a resource lock: candidates are a Dagster pool (limit) per resource",
    "Calendar": "a calendar: see TimeWindow",
    "Trigger": ("a system-wide RedwoodScript hook that runs on changes to RunMyJobs objects (for example before a definition changes): governance of "
                "the scheduler itself, not data work; in Dagster that is review and CI checks on the project's repository, so it is usually retired"),
    "Table": ("key/value rows that definitions read (lookups, loop drivers): a loop over a Table is converted to static partitions where it can be "
              "(see the chain); otherwise put the rows in a config file or resource that the converted steps read"),
    "Report": "the query a Report definition renders: see that definition's unit",
}
# Container objects: what they hold is converted through the objects inside them, so they are not gaps.
_FOLDER_OBJECTS = {
    "Application": "an application (a folder of definitions): each converted definition carries its name as the runmyjobs_application tag",
    "Partition": ("a partition (a namespace of objects): names are used without it, so check that no two converted objects share a name across "
                  "partitions"),
}

# Call parameters of the SAP built-ins that reach SapJobTriggerAssetComponent (CLIENT belongs in the SAP connection, see the SAP note).
_SAP_PASSED = {"background_job": {"JOBNAME", "ABAP_PROGRAM_NAME", "ABAP_VARIANT_NAME", "JOBCLASS"}, "process_chain": {"NAME", "CLIENT"}}

_UNMAPPED_REASONS = {
    "sap": "SAP connector job (a RunMyJobs SAP built-in): it needs an SAP integration, in Dagster or through the RunMyJobs connector",
}


def _part_attrs(pt: dict) -> dict:
    """A chain's hand-written run-date partitions as the registry components' partition fields (shell, task chain, SQL and cron schedule share them)."""
    if not pt:
        return {}
    if pt["type"] == "static":                     # the rows of a RunMyJobs Table a loop ran over (extract_car._loops)
        return {"partition_type": "static", "partition_values": [str(v) for v in pt["values"]]}
    return {"partition_type": pt["type"], "partition_start": str(pt["start"]), "partition_timezone": pt.get("timezone") or None,
            "partition_end_offset": int(pt["end_offset"]) if pt.get("end_offset") else None}


_PART_DEF = {"daily": "DailyPartitionsDefinition", "hourly": "HourlyPartitionsDefinition", "weekly": "WeeklyPartitionsDefinition", "monthly": "MonthlyPartitionsDefinition"}


def _part_def_expr(pt: dict) -> str:
    """The same partitions as a Dagster partitions definition, for python output (keys and windows match the components' default formats)."""
    if pt["type"] == "static":
        return f"dg.StaticPartitionsDefinition({[str(v) for v in pt['values']]!r})"
    args = [f"start_date={str(pt['start'])!r}"] + ([f"timezone={pt['timezone']!r}"] if pt.get("timezone") else []) + ([f"end_offset={int(pt['end_offset'])}"] if pt.get("end_offset") else [])
    return f"dg.{_PART_DEF[pt['type']]}({', '.join(args)})"


_DATE_TOKENS = (("yyyy", "%Y"), ("yy", "%y"), ("MM", "%m"), ("dd", "%d"), ("HH", "%H"), ("mm", "%M"), ("ss", "%S"))
_TIME_NOW = re.compile(r"""^=\s*(?:Time\.now\(\s*'(?P<a>[^']+)'\s*\)|Time\.format\(\s*Time\.now\(\s*\)\s*,\s*'(?P<b>[^']+)'\s*\))\s*$""")
_FINAL_PATH = re.compile(r"^=\s*waitEvents\.([\w$]+)\.finalPath\s*$")
_CHAIN_PARAM = re.compile(r"""^=\s*JobChainParameters\.getInValue(?:String|Number|Date)?\(\s*'([^']+)'\s*\)\s*$""")


def _date_template(expr: str) -> str | None:
    """The run-time template (shell_command_asset `template_vars`) for a RunMyJobs 'now, in this format' expression, else None."""
    m = _TIME_NOW.match(expr)
    if not m:
        return None
    fmt = m.group("a") or m.group("b")
    for tok, code in _DATE_TOKENS:
        fmt = fmt.replace(tok, code)
    return "{ts:" + fmt + "}" if not re.search(r"(?<!%)[A-Za-z]|[{}]", fmt) else None


def _plan_call(*, asset: str, proc: ProcessDef, call_params: dict, group: str,
               deps: list[str], retries: int | None, notes: list[str], source: str, partitions: dict | None = None, retry_delay: int | None = None) -> Plan:
    names = {p.name.lower(): p.name for p in proc.parameters}            # an export can spell a parameter in another case than the definition
    call_params = {names.get(k.lower(), k): v for k, v in call_params.items()}
    params = {p.name: p.default for p in proc.parameters if p.direction in ("in", "in_out")}
    params.update(call_params)
    for p in proc.parameters:
        if p.direction in ("in", "in_out") and p.mandatory and params.get(p.name) is None:
            notes.append(f"mandatory parameter {p.name!r} has no value; it is passed as an empty string")
    params = {k: ("" if v is None else v) for k, v in params.items()}
    templates = False
    if proc.type.lower() in ("os", *_INTERPRETERS) and not detect(proc.command, proc.name, params):
        for k, v in list(params.items()):
            if isinstance(v, str) and (t := _date_template(v)):
                params[k], templates = t, True
                notes.append(f"parameter {k!r} is {v!r} in RunMyJobs: here {t!r}, the time the schedule fired (a run started by hand: the time it started)")
    exprs = {k: v for k, v in params.items() if isinstance(v, str) and (v.startswith("=") or "${" in v)}
    for k, v in exprs.items():          # a RunMyJobs expression (REL) is evaluated when the job starts: here it would arrive as its own text
        notes.append(f"parameter {k!r} is set by the RunMyJobs expression {v!r}, evaluated at run time there: not evaluated here, so it is passed as an "
                     "empty string; give it a literal value, or compute it in the step")
        params[k] = ""
    if partitions:
        rd = partitions.get("param")
        hit = next((k for k in params if rd and k.lower() == str(rd).lower()), None)
        notes.append((f"partitioned by the rows of RunMyJobs table {partitions['loop']['table']!r} (a loop over its column {partitions['loop']['column']!r})"
                      if partitions.get("loop") else f"static partitions {partitions['values']}" if partitions["type"] == "static" else
                      f"partitioned by run date ({partitions['type']} from {partitions['start']}, from the hand-written model)")
                     + (f": parameter {hit!r} is the run's partition key ({{partition_key}})" if hit else
                        (f"; parameter {rd!r} is not a parameter of this step" if rd else "; no run-date parameter named (partitions.param), so the key is not passed to the step")))
        if hit:
            params[hit] = "{partition_key}"
    plan = Plan(asset=asset, kind="stub", group=group, params=params, deps=list(deps), description=proc.description,
                timeout=proc.timeout_seconds, run_as=proc.run_as, pool=slug(proc.queue) if proc.queue else "", source=source,
                partitions=dict(partitions or {}), templates=templates)
    kind = proc.type.lower()
    tools = sorted(set(re.findall(r"(?<![\w./-])(j(?:tool|ftp|scp|secret|ftps|sftp))\b", proc.command))) if kind in ("os", "python", *_INTERPRETERS) else []
    if tools:
        notes.append(f"the script calls {', '.join(tools)}, part of Redwood's agent, which does not exist on a Dagster host: not converted, the step fails there until the call "
                     "is replaced (a file transfer: object_store_copy_asset; a raised event: on_success_asset_keys; a stored password: an environment variable)")
    if kind in ("os", "python", "sql"):
        plan.kind, plan.command = kind, proc.command
        hit = detect(proc.command, proc.name, params) if kind in ("os", "python") else None
        if hit and hit["kind"] == "dbt_cloud" and hit["job_id"]:
            plan.kind, plan.integ, plan.status = "dbt_cloud", hit, REVIEW
            notes.append(f"recognised as dbt Cloud job {hit['job_id']} from the command text (heuristic, unverified); "
                         "set DBT_CLOUD_ACCOUNT_ID and DBT_CLOUD_TOKEN")
        elif hit:
            plan.integ = hit
            plan.status = REVIEW
            what = f"HVR refresh of channel {hit.get('channel')!r}" if hit["kind"] == "hvr_refresh" else "dbt Cloud (job id not found)"
            if hit["kind"] == "hvr_refresh":
                plan.kind = "hvr_refresh"
            notes.append(f"recognised as {what} from the command text (heuristic, unverified); converted as the original command")
        if kind == "sql":
            plan.conn_env = "RMJ_CONN_" + (slug(proc.connection or proc.queue or "default")).upper()
            notes.append(f"SQL step: set env var {plan.conn_env} to a SQLAlchemy URL for the target database "
                         f"(components output: define a resource named {slug(proc.connection or proc.queue or 'default')!r})")
    elif kind in _INTERPRETERS:
        plan.kind, plan.status, plan.command, plan.interpreter = "script", REVIEW, proc.command, _INTERPRETERS[kind]
        plan.script_kind = kind
        tool = _INTERPRETERS[kind]
        notes.append(f"{kind} definition: the shell component runs the script as a file with interpreter {tool!r} (registry `interpreter` + `script`, 0.10.227), "
                     f"so the code location needs {tool}"
                     + (" (cmd.exe: a Windows code location)" if kind == "cmd" else "; Windows-only cmdlets and paths fail on a Linux code location" if kind == "powershell" else "")
                     + f"; each parameter is set as a {kind} variable of the same name from RMJ_PARAM_<NAME> (check how the source reads its parameters)")
    elif kind == "sqlplus":
        plan.kind, plan.status = "os", REVIEW
        env = "RMJ_SQLPLUS_" + slug(proc.connection or proc.queue or "default").upper()
        plan.command = _sqlplus_command(proc.command, env)
        notes.append(f"SQLPLUS definition: piped to `sqlplus -s -L /nolog` after a CONNECT read from env var {env} (user/password@service; never on the command line); "
                     "WHENEVER SQLERROR/OSERROR EXIT FAILURE is added so a SQL error fails the step (remove it if the source relied on carrying on); "
                     "parameters are exported as RMJ_PARAM_<NAME> only (add DEFINE lines if the script uses &NAME substitution); needs sqlplus on the code location")
    elif kind == "jdbc":
        plan.kind, plan.status, plan.command = "sql", REVIEW, proc.command
        plan.conn_env = "RMJ_CONN_" + (slug(proc.connection or proc.queue or "default")).upper()
        notes.append(f"JDBC definition: the statements run as a SQL asset; set env var {plan.conn_env} to a SQLAlchemy URL for the database the JDBC URL points to "
                     "(components output: SqlAssetComponent connection_string_env_var; python output: run_sql); a result set RunMyJobs wrote to a job file is not written "
                     "(sql_to_file_asset would, if the output is used)")
    elif kind == "mail":
        plan.kind, plan.status = "mail", REVIEW
        notes.append("email step: sent over SMTP (set SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM); attachments (JobFile, RelativeJob) are not sent; "
                     "check the recipients, which the export may leave to the caller")
    elif kind == "report":
        plan.status = REVIEW
        plan.stub_reason = ("RunMyJobs Report definition: it renders a query over RunMyJobs' own repository (jobs, users, audit records), so its data goes "
                            "away with RunMyJobs; rebuild it on Dagster's run history (the GraphQL API, Insights, or RunHistoryToWarehouseJobComponent, which "
                            "copies the run history into a warehouse table the query can be rewritten against) or on the database it audits, or retire it"
                            + ("; the query is kept in the asset body" if proc.report_query else "; the export has no Report object for it, so the query is unknown"))
        plan.stub_source = proc.report_query
        notes.append(plan.stub_reason)
    elif kind == "redwoodscript":
        plan.status = REVIEW
        plan.stub_reason = ("RedwoodScript is not auto-translated; port the source (kept in the asset body) with the rewrite route "
                            "(runmyjobs-to-dagster analyze / prompt / accept; its patterns are in reference/rewrite-patterns/) or by hand")
        plan.stub_source = proc.command
        notes.append(plan.stub_reason)
        if not any(p["pattern"] == "repository_admin" for p in _rws_detect(proc.command)):      # a script that edits RunMyJobs itself is not run from Dagster
            plan.integ["bridge"] = _bridge_spec(proc, params)
    else:
        plan.status = UNMAPPED
        plan.stub_reason = _UNMAPPED_REASONS.get(proc.type, f"process type {proc.type!r} has no mapping (needs a dedicated integration)")
        pv = {k.upper(): str(v) for k, v in params.items() if v not in ("", None)}
        if proc.name == "SAP_AbapRun" and pv.get("JOBNAME"):
            plan.integ = {"sap": {"target_type": "background_job", "job_name": pv["JOBNAME"], "program_name": pv.get("ABAP_PROGRAM_NAME"),
                                  "variant_name": pv.get("ABAP_VARIANT_NAME"), **({"job_class": pv["JOBCLASS"]} if pv.get("JOBCLASS") else {})}}
        elif proc.name == "SAP_BW_ProcessChain" and pv.get("NAME"):
            plan.integ = {"sap": {"target_type": "process_chain", "process_chain_id": pv["NAME"]}}
        if plan.integ.get("sap"):
            used = _SAP_PASSED[plan.integ["sap"]["target_type"]]
            dropped = sorted(k for k in pv if k not in used)
            if dropped:
                plan.integ["sap_dropped"] = dropped
        shown = {k: (str(v)[:60] + ("..." if len(str(v)) > 60 else "")) for k, v in params.items() if v not in ("", None)}
        if shown:
            plan.stub_reason += "; call parameters: " + ", ".join(f"{k}={v!r}" for k, v in shown.items())
        notes.append(plan.stub_reason)
        if not plan.integ.get("sap"):
            plan.integ["bridge"] = _bridge_spec(proc, params)
    review_notes = [n for n in proc.extraction_notes if not n.startswith("source: ")]
    if review_notes:
        notes.extend(review_notes)
        if plan.status == CONVERTED:
            plan.status = REVIEW
    if proc.max_starts > 1 and retries is None:
        retries, retry_delay = proc.max_starts - 1, proc.retry_delay_seconds
        notes.append("'Maximum Starts' interpreted as total attempts; verify against how the source team uses it")
    plan.retries, plan.retry_delay = retries, retry_delay
    plan.exit_codes = list(proc.success_exit_codes)
    plan.run_window = proc.run_window
    plan.exclude_dates = list(proc.run_window_exclude_dates)
    plan.only_on = list(proc.run_window_only_on)
    plan.holidays = list(proc.run_window_holidays)
    plan.holiday_calendar = proc.run_window_holiday_calendar
    plan.on_window_closed = proc.on_window_closed
    if proc.fail_on_output_pattern:
        if plan.kind in ("os", "python", "script", "hvr_refresh"):
            plan.fail_pattern = proc.fail_on_output_pattern
            notes.append(f"output pattern {proc.fail_on_output_pattern!r} fails the step even on exit 0 (fail_on_output_pattern; RunMyJobs JobFileSearch setting Error)")
        else:
            notes.append(f"output pattern {proc.fail_on_output_pattern!r} (RunMyJobs JobFileSearch setting Error) is not applied to a {plan.kind} step")
    sleep = _sleep_ms(params) if proc.name == "System_Sleep" else None
    if sleep is not None and re.fullmatch(r"\d+", str(sleep).strip()):
        plan.integ["sleep_seconds"] = int(str(sleep).strip()) / 1000
    if proc.name == "System_Sleep" and sleep in (None, ""):
        notes.append("System_Sleep with no MilliSeconds in the export: its wait is not converted (the step fails until a value is given); ask for the definition's default")
    plan.meta = {"runmyjobs_source": source, "runmyjobs_application": proc.application}
    plan.owners = list(proc.owners)
    if proc.outputs:
        plan.meta["produces"] = ", ".join(proc.outputs)
    if (exprs or tools) and plan.status == CONVERTED:
        plan.status = REVIEW
    return plan


def _sleep_ms(params: dict):
    """The wait of a System_Sleep call: the parameter is MilliSeconds in real exports."""
    return next((v for k, v in params.items() if k.lower() == "milliseconds"), None)


def _env_name(plan: Plan, param: str) -> str:
    """The environment variable a script reads a parameter from: a shell command reads $NAME, another interpreter's prelude reads RMJ_PARAM_<NAME>."""
    return param if plan.kind == "os" else f"RMJ_PARAM_{param.upper()}"


def _can_take_env(plan: Plan) -> bool:
    return plan.kind in ("os", "script") and not plan.integ.get("sleep_seconds")


def _ask_at_launch(plan: Plan, name: str, required: bool) -> str:
    """Take a parameter from the run config (env_from_config) instead of a value written in the project; returns its name in the config."""
    key = next((k for k in plan.params if k.lower() == name.lower()), name)
    default = plan.params.pop(key, "")
    plan.env_config[key] = None if required else str(default or "")
    return _env_name(plan, key)


def _return_value(plan: Plan) -> bool:
    """Make a shell step print the Out parameter it sets (NAME=value in its script) as its last line. False when it cannot."""
    if not (plan.kind == "os" or (plan.kind == "script" and plan.script_kind == "ksh")) or not re.fullmatch(r"[A-Za-z_]\w*", plan.returns):
        return False
    d = "$" if plan.kind == "script" else "$$"           # an `os` command is rendered with string.Template, where $$ is a dollar
    plan.command = plan.command.rstrip("\n") + f"\nrmj_rc={d}?\nprintf '%s\\n' \"{d}{{{plan.returns}}}\"\nexit {d}rmj_rc\n"
    return True


# Script definition types: the `interpreter` the registry shell component (and task_chain_asset command steps) runs their `script` with (0.10.227).
_INTERPRETERS = {"perl": "perl", "csh": "csh", "ksh": "ksh", "powershell": "pwsh", "cmd": "cmd"}


def _script_quote(kind: str, v: str) -> str:
    """A literal in the script's own language (for parameter values that cannot go in env_vars: see _coerces)."""
    if kind == "perl":
        return "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'"
    if kind == "powershell":
        return "'" + v.replace("'", "''") + "'"
    if kind == "cmd":
        return v
    return _sh_quote(v)


def _script_body(kind: str, source: str, params: dict, extra_names: list[str] = ()) -> tuple[str, dict | None]:
    """(script, env_vars) for a script definition: each parameter arrives as RMJ_PARAM_<NAME> (env_vars) and the prelude sets it as a variable of the
    script's own language; a value Dagster would coerce to a non-string cannot go in env_vars, so the prelude holds it as a literal. The source is not
    rendered: `$name` in it stays as written. `extra_names` (parameters with no value in the export) are read from the environment if set there."""
    env_all = {k: str(v) for k, v in params.items()}
    env = {f"RMJ_PARAM_{k.upper()}": v for k, v in env_all.items() if not _coerces(v)}
    names = [n for n in list(params) + [x for x in extra_names if x not in params] if re.fullmatch(r"[A-Za-z_]\w*", n)]
    lit = {n: env_all[n] for n in names if n in env_all and _coerces(env_all[n])}

    def read(n: str) -> str:
        e = f"RMJ_PARAM_{n.upper()}"
        if kind == "perl":
            return f"our ${n} = " + (_script_quote(kind, lit[n]) if n in lit else f"$ENV{{'{e}'}}") + ";\n"
        if kind == "csh":
            if n in lit:
                return f"set {n} = {_script_quote(kind, lit[n])}\n"
            return f"set {n} = ${e}:q\n" if n in params else f"if ( $?{e} ) set {n} = ${e}:q\n"     # csh stops on an unset variable
        if kind == "ksh":
            return f"{n}=" + (_script_quote(kind, lit[n]) if n in lit else f'"${{{e}}}"') + "\n"
        if kind == "cmd":
            return f'@set "{n}=' + (lit[n] if n in lit else f"%{e}%") + '"\n'
        return f"${n} = " + (_script_quote(kind, lit[n]) if n in lit else f"$env:{e}") + "\n"

    if kind == "powershell" and re.match(r"\s*(\[cmdletbinding|param\s*\()", source, re.I):
        # a param() block must come first in a script: run the source as a script block and pass the parameters as named arguments
        args = "".join(f" -{n} " + (_script_quote(kind, lit[n]) if n in lit else f"$env:RMJ_PARAM_{n.upper()}") for n in names)
        return f"& {{\n{source.rstrip()}\n}}{args}\n", env or None
    return "".join(read(n) for n in names) + source, env or None


def _heredoc(body: str) -> tuple[str, str]:
    delim = "RMJ_SCRIPT_EOF"
    while delim in body:
        delim += "_"
    return delim, body.rstrip("\n")


def _sqlplus_command(source: str, env: str) -> str:
    """SQL*Plus on the script, connecting with the connect string in `env` (sent on stdin, never on the command line). `$` doubled as above."""
    delim, body = _heredoc("WHENEVER SQLERROR EXIT FAILURE\nWHENEVER OSERROR EXIT FAILURE\n" + source)
    text = (f': "${{{env}:?set {env} to user/password@service}}"\n'          # a missing connect string stops here (sqlplus on an empty stdin would exit 0)
            f'{{ printf \'CONNECT %s\\n\' "${env}"; cat <<\'{delim}\'\n{body}\n{delim}\n}} | sqlplus -s -L /nolog')
    return text.replace("$", "$$")


def _rws_detect(source: str) -> list[dict]:
    from .rewrite.redwoodscript import detect
    return detect(source)


def _bridge_spec(proc: ProcessDef, params: dict) -> dict:
    """What the RunMyJobs bridge (runmyjobs_integration, `convert --bridge`) submits for a definition it cannot translate: the definition by name and
    the parameters with a literal value. A parameter set by a RunMyJobs expression (=..., ${...}) is left out, so RunMyJobs applies the definition's
    own default (an expression set on the call itself is lost: the note says which)."""
    lit = {k: str(v) for k, v in params.items() if v not in ("", None) and not str(v).strip().startswith(("=", "${"))}
    expr = sorted(k for k, v in params.items() if isinstance(v, str) and v.strip().startswith(("=", "${")))
    return {"name": proc.name, "parameters": lit, "expressions": expr, "queue": proc.queue, "application": proc.application}


BRIDGE_ENV = {"endpoint": "RMJ_BRIDGE_ENDPOINT", "api_key": "RMJ_BRIDGE_API_KEY"}


def _stub_plan(*, asset: str, group: str, deps: list[str], reason: str, source: str) -> Plan:
    return Plan(asset=asset, kind="stub", group=group, deps=list(deps), status=UNMAPPED, stub_reason=reason, source=source,
                meta={"runmyjobs_source": source})


def _py_name(asset: str) -> str:
    """A Python identifier (and file name) for an asset key: a key path a/b becomes a__b."""
    return asset.replace("/", "__")


def _emit_python(plan: Plan) -> str:
    delay = plan.retry_delay if plan.retry_delay is not None else 60
    kinds = {"os": '{"shell"}', "python": '{"python"}', "sql": '{"sql"}', "stub": '{"python"}',
             "dbt_cloud": '{"dbt"}', "hvr_refresh": '{"hvr"}', "mail": '{"email"}', "script": '{"shell"}'}[plan.kind]
    if plan.kind in ("os", "hvr_refresh"):
        body = f"return run_shell(context, {_literal(plan.command)}, {_literal(plan.params)}, timeout={_literal(plan.timeout)}, run_as={_literal(plan.run_as)}" + (f", ok_codes={tuple(plan.exit_codes)!r}" if plan.exit_codes else "") + (", ignore_failure=True" if plan.ignore_failure else "") + ")"
    elif plan.kind == "mail":
        body = f"run_mail(context, {_literal(plan.params)})"
    elif plan.kind == "dbt_cloud":
        body = f"run_dbt_cloud(context, {plan.integ['job_id']}, {_literal(plan.params)}, timeout={_literal(plan.timeout)})"
    elif plan.kind == "python":
        body = f"return run_python(context, {_literal(plan.command)}, {_literal(plan.params)}, timeout={_literal(plan.timeout)}" + (", ignore_failure=True" if plan.ignore_failure else "") + ")"
    elif plan.kind == "sql":
        body = f"return run_sql(context, {_literal(plan.command)}, {_literal(plan.params)}, {plan.conn_env.lower()})"
    else:
        body = f"rmj_caveat({_literal(plan.stub_reason)})"
        if plan.stub_source:
            body += f"\n    # --- original {plan.stub_lang} ---\n" + textwrap.indent(plan.stub_source.rstrip(), "    # ")
    py = _py_name(plan.asset)
    args = [f"key={_key_expr(plan.asset)}" if "/" in plan.asset else f"name={_literal(plan.asset)}", f"group_name={_literal(plan.group)}"]
    if plan.owners:
        args.append(f"owners={_literal(list(plan.owners))}")
    if plan.kind != "stub":
        args.append(f"code_version={_literal(_code_version(body))}")
    if plan.description:
        args.append(f"description={_literal(plan.description)}")
    if plan.pool:
        args.append(f"pool={_literal(plan.pool)}")
    if plan.partitions and plan.kind != "stub":
        args.append(f"partitions_def={_part_def_expr(plan.partitions)}")
    if plan.retries and plan.kind != "stub":
        args.append(f"retry_policy=dg.RetryPolicy(max_retries={plan.retries}, delay={delay})")
    if plan.deps:
        args.append("deps=[" + ", ".join(_key_expr(d) for d in plan.deps) + "]")
    args.append(f"kinds={kinds}")
    args.append(f"metadata={_literal(plan.meta)}")
    code = "@dg.asset(\n    " + ",\n    ".join(args) + ",\n)\n"
    # shell and SQL steps return their run's metadata (exit code, duration, output tail, rendered command); a Python step what its script reported
    # through Pipes on top of that
    ret = " -> dg.MaterializeResult" if plan.kind in ("os", "hvr_refresh", "sql") else "" if plan.kind == "python" else " -> None"
    res = f", {plan.conn_env.lower()}: RmjSqlConnection" if plan.kind == "sql" else ""      # the database, as a resource bound in defs/rmj_connections.py
    if plan.config_params and plan.kind in ("os", "python", "sql", "mail", "hvr_refresh"):
        cls = "".join(w.capitalize() for w in py.split("_")) + "Config"
        fields = "".join(f"    {n}: str = \"\"\n" for n in plan.config_params)
        body = body.replace(_literal(plan.params), f"rmj_config({_literal(plan.params)}, config)", 1)
        doc = f'    """Run config: {", ".join(plan.config_params)} (no value in the export; set at launch, blank keeps the default)."""\n'
        return (f"class {cls}(dg.Config):\n{doc}{fields}\n\n\n" + code
                + f"def {py}(context: dg.AssetExecutionContext, config: {cls}{res}){ret}:\n    {body}\n")
    return code + f"def {py}(context: dg.AssetExecutionContext{res}){ret}:\n    {body}\n"


def _coerces(value) -> bool:
    """True when Dagster's YAML resolver would turn this string into a number, boolean, list or other non-string (so a string-typed field rejects it):
    '5000', 'False', '1.5', '0x10', '1e3', '[1]'. Checked on the registry components in 0.10.173 to 0.10.176; '007', 'true', 'null' and 'yes' stay strings."""
    import ast
    try:
        return not isinstance(ast.literal_eval(str(value).strip()), str)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return False


def _env_split(command: str, params: dict) -> tuple[str, dict | None]:
    """(command, env_vars) for a component: parameters that would be coerced to non-strings cannot go in `env_vars`, so they are exported at the top of the command."""
    env = {f"RMJ_PARAM_{k.upper()}": str(v) for k, v in params.items()}
    safe = {k: v for k, v in env.items() if not _coerces(v)}
    exports = "".join(f"export {k}={_sh_quote(v)}\n" for k, v in env.items() if k not in safe)
    return exports + command, safe or None


def _sh_quote(v: str) -> str:
    import shlex
    return shlex.quote(v)


def _tag_value(v: str) -> str:
    """A tag value: only alphanumerics, _ - . and at most 63 characters, and never a number or boolean (those would be coerced)."""
    out = re.sub(r"[^0-9A-Za-z_.-]+", ".", v).strip(".")[:63]
    return f"v{out}"[:63] if _coerces(out) else out


def _render_params(text: str, params: dict) -> str:
    import string
    return string.Template(text).safe_substitute({k: v for k, v in params.items()})


_DRY_RUN_TYPES = {"ShellCommandAssetComponent", "SqlAssetComponent", "TaskChainAssetComponent", "EmailSendAssetComponent",
                  "SapJobTriggerAssetComponent", "EnrichedDbtCloudWorkspaceComponent", "DbtCloudTriggerJobComponent", "WaitUntilAssetComponent"}


def _component_doc(typ: str, attrs: dict, module: str = "dagster_community_components") -> str:
    import json
    if typ in _DRY_RUN_TYPES:
        attrs = {**attrs, "dry_run": DRY_RUN_EXPR}
    return (f"type: {module}.{typ}\nattributes:\n"
            + "\n".join(f"  {k}: {json.dumps(v)}" for k, v in attrs.items() if v is not None))


def _code_version(text: str) -> str:
    """A code version for an asset: a short hash of what it runs (command, script, SQL, its parameters), so Dagster marks the asset changed
    (and its downstream unsynced) when the converted code is edited. It starts with a letter: Dagster reads YAML text such as 786217057122 or
    78621705e122 as a number, and the asset then does not load."""
    import hashlib
    return "v" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _with_source_metadata(doc: str, key: str, meta: dict, owners: list | None = None, only: bool = False) -> str:
    """Through post_processing the component's asset gets: the full RunMyJobs source (and what it produces) as metadata (the components have no
    metadata field, and a tag value stops at 63 characters, so the runmyjobs_source tag is a shortened, searchable copy); its owners; and a code
    version hashed from the component's own attributes."""
    import json
    # `only`: Dagster cannot resolve a selection on a component that reads the value of an asset from another file, so the target is "*" (its one asset)
    md = {k: str(meta[k]) for k in ("runmyjobs_source", "runmyjobs_application", "produces") if meta.get(k)}
    attrs = ("\n        metadata: " + json.dumps(md) if md else "") + ("\n        owners: " + json.dumps(list(owners)) if owners else "")
    return (doc + "\npost_processing:\n  assets:\n    - target: " + json.dumps("*" if only else f'key:"{key}"')
            + "\n      attributes:" + attrs + "\n        code_version: " + json.dumps(_code_version(doc)))


def _emit_component(plan: Plan, pkg: str, files: dict[str, str]) -> str | None:
    """The registry-component document for a plan (with its source metadata), or None when it has no component form (the caller then emits Python)."""
    doc = _emit_component_attrs(plan, pkg, files)
    return None if doc is None else _with_source_metadata(doc, plan.asset, plan.meta, plan.owners, only=bool(plan.env_upstream))


def _emit_component_attrs(plan: Plan, pkg: str, files: dict[str, str]) -> str | None:
    if plan.kind == "stub":
        return None
    tag = _tag_value
    src_note = f"RunMyJobs source: {plan.meta.get('runmyjobs_source', '')}" + (f"; produces {plan.meta['produces']}" if plan.meta.get("produces") else "")
    common: dict = {"group_name": plan.group, "description": (plan.description + " " if plan.description else "") + f"[{src_note}]", "deps": plan.deps or None,
                    "asset_tags": {"runmyjobs_source": tag(plan.meta.get("runmyjobs_source", "")),
                                   **({"runmyjobs_application": tag(plan.meta["runmyjobs_application"])} if plan.meta.get("runmyjobs_application") else {})}}
    retry = {"retry_policy_max_retries": plan.retries, "retry_policy_delay_seconds": 60 if plan.retry_delay is None else plan.retry_delay,
             "retry_policy_backoff": None if plan.retry_delay is not None else "linear"} if plan.retries else {}
    # 'mark completed' on Error on a sql / mail / sap / dbt Cloud component (0.10.232, templates #197): record the failure, materialize, WARN check
    tolerate = {"continue_on_failure": True, "failure_check": "warn"} if plan.mark_completed else {}
    if plan.kind == "dbt_cloud":
        # dbt_cloud_trigger_job in its asset form (0.10.207: pool, retry_policy_*, dry_run, step_timeout_seconds; works with dbt_cloud_resource;
        # 0.10.227: description, asset_tags and the run_window fields, so the post_processing for description and tags is gone and a window is enforced).
        return _component_doc("DbtCloudTriggerJobComponent", {
            "asset_name": plan.asset, "dbt_cloud_job_id": int(plan.integ["job_id"]), "dbt_cloud_resource_key": "dbt_cloud_resource", "wait_for_completion": True,
            "cause": "Triggered by Dagster (migrated from RunMyJobs)",
            "poll_timeout_seconds": plan.timeout, "step_timeout_seconds": plan.timeout,
            "pool": plan.pool or None, **_window_attrs(plan), **retry, **tolerate, **common})
    shell_common = {"success_exit_codes": plan.exit_codes or None, "continue_on_failure": True if plan.ignore_failure else None,
                    "failure_check": "warn" if plan.ignore_failure else None,      # a WARN check named tolerated_failure (0.10.230)
                    "fail_on_output_pattern": plan.fail_pattern or None, **_window_attrs(plan), **retry, **common, **_part_attrs(plan.partitions),
                    # the run-date parameter is also the RMJ_PARAM_* env var: template_vars substitutes {partition_key} into env_vars too
                    "template_vars": True if plan.templates or "{partition_key}" in plan.params.values() else None,
                    "env_from_upstream": {_env_name(plan, k): a for k, a in plan.env_upstream.items()} or None,
                    "env_from_config": {_env_name(plan, k): d for k, d in plan.env_config.items()} or None,
                    "return_last_stdout_line": True if plan.returns else None}
    if plan.kind == "wait":
        w = plan.integ["wait"]
        secs = w.get("seconds")
        return _component_doc("WaitUntilAssetComponent", {
            "asset_name": plan.asset, **({"condition": "delay", "delay_seconds": secs} if secs else {"condition": "time_of_day", "time_of_day": w["at"], "timezone": w["zone"]}),
            "poll_seconds": max(1, min(30, round(secs / 10) or 1)) if secs else 30, "timeout_seconds": secs + 300 if secs else 86400, "kinds": ["wait"], **_window_attrs(plan), **common})
    if plan.kind == "os" and (plan.integ.get("sleep_seconds") or 0) > 0 and not plan.ignore_failure:   # WaitUntil rejects delay 0
        # System_Sleep: wait_until_asset (0.10.227 adds dry_run and pool, so gate 4 can run it; 0.10.232, templates #198, the run-window fields and
        # on_window_closed, so a windowed sleep is the wait component too: a closed window does not wait and materializes skipped)
        secs = plan.integ["sleep_seconds"]
        return _component_doc("WaitUntilAssetComponent", {
            "asset_name": plan.asset, "condition": "delay", "delay_seconds": secs, "poll_seconds": max(1, min(30, round(secs / 10) or 1)),
            "timeout_seconds": secs + 300, "pool": plan.pool or None, "kinds": ["wait"], **_window_attrs(plan), **common})
    if plan.kind in ("os", "hvr_refresh"):
        cmd, env = _env_split(_render_params(plan.command, plan.params), plan.params)
        late = [k for k in (*plan.env_upstream, *plan.env_config)]            # these arrive as $NAME; the script may read RMJ_PARAM_<NAME> as well
        cmd = "".join(f'export RMJ_PARAM_{k.upper()}="${{{k}}}"\n' for k in late) + cmd
        return _component_doc("ShellCommandAssetComponent", {
            "asset_name": plan.asset, "command": cmd,
            "env_vars": env,
            "timeout_seconds": plan.timeout, "pool": plan.pool or None, "kinds": ["hvr" if plan.kind == "hvr_refresh" else "shell"], **shell_common})
    if plan.kind == "script":
        script, env = _script_body(plan.script_kind, plan.command, plan.params, list(dict.fromkeys([*plan.config_params, *plan.env_upstream, *plan.env_config])))
        return _component_doc("ShellCommandAssetComponent", {
            "asset_name": plan.asset, "interpreter": plan.interpreter, "script": script, "env_vars": env,
            "timeout_seconds": plan.timeout, "pool": plan.pool or None, "kinds": [plan.script_kind or "shell"], **shell_common})
    if plan.kind == "python" and "{partition_key}" in plan.params.values():
        return None     # the script file is written at conversion time, so it cannot take the run's partition key: generated Python (run_python) passes it
    if plan.kind == "python":
        files[f"scripts/{_py_name(plan.asset)}.py"] = _render_params(plan.command, plan.params)
        cmd, env = _env_split(f"python src/{pkg}/scripts/{_py_name(plan.asset)}.py", plan.params)
        return _component_doc("ShellCommandAssetComponent", {
            "asset_name": plan.asset, "command": cmd,
            "env_vars": env,
            "timeout_seconds": plan.timeout, "pool": plan.pool or None, "kinds": ["python"], **shell_common})
    if plan.kind == "sap":
        return _component_doc("SapJobTriggerAssetComponent", {
            "asset_key": plan.asset, "sap_rfc_resource_key": "sap_rfc", **plan.integ["sap"], "kinds": ["sap"],
            # XBP's BAPI_XBP_JOB_STATUS_GET returns one character (SAP's XBP 6.10 documentation): F finished, A cancelled, R active, Y ready, S released, P scheduled
            **({"success_statuses": ["F", "FINISHED"], "failure_statuses": ["A", "ABORTED", "CANCELLED"]} if plan.integ["sap"]["target_type"] == "background_job" else {}),
            "timeout_seconds": plan.timeout or None, "pool": plan.pool or None, **_window_attrs(plan), **retry, **tolerate, **common})
    if plan.kind == "mail":
        p = {k.lower(): ("" if v is None else str(v)) for k, v in plan.params.items()}
        runtime_names = {n.lower() for n in plan.config_params}        # parameters with no value in the export: the caller supplies them
        addrs = lambda key: [a.strip() for a in p.get(key, "").replace(";", ",").split(",") if a.strip()]   # noqa: E731
        to, cc, bcc = addrs("to"), addrs("cc"), addrs("bcc")
        subject = _render_params(p.get("subject", ""), plan.params)
        text = _render_params(p.get("text", ""), plan.params)
        if "$" in text:
            return None                      # the body holds a placeholder that only a run-time value could fill, which a static field cannot: generated step
        runtime_body = "text" in runtime_names          # the caller supplies the body: run config `body` / `html_body` (registry 0.10.207), no static field
        env = "RMJ_MAIL_" + re.sub(r"[^0-9A-Z]+", "_", plan.asset.upper()).strip("_")
        runtime_to = not to or "to" in runtime_names or any("$" in a for a in to)
        runtime_cc = "cc" in runtime_names or any("$" in a for a in cc)
        runtime_bcc = "bcc" in runtime_names or any("$" in a for a in bcc)
        runtime_subject = not subject or "subject" in runtime_names or "$" in subject
        html = text if text.lstrip().lower().startswith("<html") else None
        fields = {"to": None if runtime_to else to, "to_env_var": f"{env}_TO" if runtime_to else None,
                  "cc": None if runtime_cc else (cc or None), "cc_env_var": f"{env}_CC" if runtime_cc else None,
                  "bcc": None if runtime_bcc else (bcc or None), "bcc_env_var": f"{env}_BCC" if runtime_bcc else None,
                  "subject": None if runtime_subject else subject, "subject_env_var": f"{env}_SUBJECT" if runtime_subject else None}
        said = [f"{k[:-8].upper()} from env var {v} or run config ops.{plan.asset}.config.{k[:-8]}" for k, v in fields.items() if k.endswith("_env_var") and v]
        if runtime_body:
            said.append(f"BODY from run config ops.{plan.asset}.config.body (plain text) or .html_body (HTML: RunMyJobs sends a Text that starts with <html as HTML, here put it in html_body), no env var")
        if said:
            plan.meta["env_note"] = ("recipient/subject supplied at run time in RunMyJobs: here " + "; ".join(said)
                                     + " (run config wins over the env var; the env var is a deployment-wide default, not per submission)")
        return _component_doc("EmailSendAssetComponent", {
            "asset_key": plan.asset, "provider": "smtp", "resource_key": "smtp_resource", **fields,
            "body": None if runtime_body else ("This message is HTML." if html else text), "html_body": None if runtime_body else html,
            "kinds": ["email"], "pool": plan.pool or None, **_window_attrs(plan), **retry, **tolerate, **common})
    if plan.kind == "sql":
        return _component_doc("SqlAssetComponent", {
            "asset_key": plan.asset, "connection_string_env_var": plan.conn_env,
            "sql": _render_params(plan.command, plan.params), "kinds": ["sql"],
            "pool": plan.pool or None, "timeout_seconds": plan.timeout, **_window_attrs(plan), **retry, **tolerate, **common, **_part_attrs(plan.partitions)})
    return None


def caveat_of(plan: Plan, status: str) -> str:
    return "stub" if plan.kind == "stub" else ("degraded" if status == REVIEW else "")


def _mail_step(plan: Plan) -> dict | str:
    """A task_chain_asset `email` step (0.10.227) for a mail plan, or why it cannot be one: the step has no run-time recipient, subject or body (no
    env var or run config), so everything must be in the export."""
    p = {k.lower(): ("" if v is None else str(v)) for k, v in plan.params.items()}
    runtime = {n.lower() for n in plan.config_params}
    addrs = lambda key: [a.strip() for a in p.get(key, "").replace(";", ",").split(",") if a.strip()]   # noqa: E731
    to, cc, bcc = addrs("to"), addrs("cc"), addrs("bcc")
    subject, text = _render_params(p.get("subject", ""), plan.params), _render_params(p.get("text", ""), plan.params)
    late = [k for k, v in (("recipient", to), ("cc", cc), ("bcc", bcc), ("subject", subject), ("text", text)) if k in runtime or "$" in str(v)]
    if not to or not subject or late or runtime & {"to", "cc", "bcc", "subject", "text"}:
        return "recipient, subject or body is supplied at run time (the email step takes no run config or env var for them)"
    html = text.lstrip().lower().startswith("<html")
    return {"type": "email", "to": to, "cc": cc or None, "bcc": bcc or None, "subject": subject,
            "body": "This message is HTML." if html else text, "html_body": text if html else None,
            "from_addr": _render_params(p.get("from", ""), plan.params) or None, "smtp_host_env_var": "SMTP_HOST", "smtp_username_env_var": "SMTP_USER", "smtp_password_env_var": "SMTP_PASSWORD"}


def _sap_step(plan: Plan) -> dict | str:
    """A task_chain_asset `sap_job` step (0.10.227) for an SAP background job, or why not (a BW process chain has no step form)."""
    sap = plan.integ.get("sap") or {}
    if sap.get("target_type") != "background_job":
        return "an SAP BW process chain (the task chain's sap_job step starts background jobs only)"
    return {"type": "sap_job", "resource_key": "sap_rfc", "job_name": sap["job_name"], "program_name": sap.get("program_name"), "variant_name": sap.get("variant_name"),
            "job_class": sap.get("job_class"), "success_statuses": ["F", "FINISHED"], "failure_statuses": ["A", "ABORTED", "CANCELLED"]}


def _collapse_chain(chain: Chain, c_slug: str, model: Model, pkg: str, files: dict[str, str], status: str, notes: list[str], sep: str = "__",
                    deps: list[str] | None = None):
    """One TaskChainAssetComponent document for a chain, or the reason it cannot be one (a string).

    A chain collapses only when nothing is lost: every step has exactly one call; every call is a shell, script, SQL, Python, mail (static recipients,
    subject and body) or SAP background-job process; and the settings the component applies to the whole chain (queue pool, time window) agree
    across steps. The component stops at the first failed step, like a RunMyJobs chain does. Each step keeps its own timeout, retries ('Maximum
    Starts' and restart handlers) and 'mark completed' (continue_on_failure): per-step fields since 0.10.227 (templates PR #142).
    """
    if not chain.steps:
        return "the chain has no steps"
    plans: list[tuple[Step, Plan, list[str]]] = []
    for step in chain.steps:
        if len(step.calls) != 1:
            return f"step {step.name!r} runs {len(step.calls)} calls in parallel, which one chain asset cannot express"
        call = step.calls[0]
        if call.process in model.chains:
            return f"step {step.name!r} calls the chain {call.process!r}"
        if call.process not in model.processes:
            return f"step {step.name!r} calls {call.process!r}, which is not in the export"
        proc = model.processes[call.process]
        if call.wait_events or proc.wait_events or call.param_refs or call.output_refs:
            return f"step {step.name!r} waits for an event or takes a parameter from the chain or an earlier call, which one chain asset cannot express"
        if any(isinstance(v, str) and _CHAIN_PARAM.match(v) for v in call.params.values()):
            return f"step {step.name!r} takes a parameter from the chain, which one chain asset cannot express"
        if call.start_time or not call.step_waits:
            return f"step {step.name!r} has a call that starts later or that the chain does not wait for, which one chain asset cannot express"
        if any(not r["event"].startswith("file:") for r in proc.raise_events):
            return f"step {step.name!r} raises an event when it ends, so its call keeps its own asset"
        cw, cw_notes = _call_window(step, call, _own_window(proc))
        if cw is None and call.precondition:
            return f"step {step.name!r} has a precondition that cannot be enforced, so its call keeps its own asset"
        step_notes: list[str] = []
        retries, delay = _retries_from_handlers(step, step_notes)
        step_notes.extend(cw_notes)
        plan = _plan_call(asset=f"{c_slug}{sep}{slug(call.name)}", proc=proc, call_params=call.params, group=c_slug, deps=[], retries=retries,
                          notes=step_notes, source=f"chain:{chain.name}/step:{step.name}/call:{call.name}", partitions=chain.partitions, retry_delay=delay)
        if plan.templates:
            return f"step {step.name!r} takes the run's date as a parameter, so its call keeps its own asset"
        if cw is not None:
            _apply_window(plan, cw)
        if plan.kind == "stub" and plan.integ.get("sap"):
            plan.kind, plan.status = "sap", REVIEW
        if plan.kind not in ("os", "python", "sql", "script", "mail", "sap"):
            return f"step {step.name!r} is a {plan.kind} step (it stays its own asset so it keeps its own lineage)"
        if plan.kind == "mail" and isinstance(why := _mail_step(plan), str):
            return f"step {step.name!r} is a mail step whose {why}"
        if plan.kind == "sap" and isinstance(why := _sap_step(plan), str):
            return f"step {step.name!r} is {why}"
        if "{partition_key}" in plan.params.values() and plan.kind == "python":
            return f"step {step.name!r} is a Python step that takes the run date (the partition key) as a parameter: its script file is written at conversion time"
        plans.append((step, plan, step_notes))
    if len({p.pool for _, p, _ in plans}) > 1:
        return "steps use different queues/pools"
    chain_key = (chain.run_window, tuple(chain.run_window_only_on))
    keys = {(p.run_window, tuple(p.only_on)) if p.run_window else chain_key for _, p, _ in plans}   # one chain asset has one window: every step must agree
    if len(keys) > 1 or (chain.run_window and keys != {chain_key}):
        return "steps have different run windows (a time-window precondition on some steps only, for example), which one chain asset cannot express"
    excl = {tuple(p.exclude_dates) for _, p, _ in plans} | ({tuple(chain.run_window_exclude_dates)} if chain.run_window_exclude_dates else set())
    excl.discard(())
    if len(excl) > 1:
        return "steps have different excluded dates"
    cals = {p.holiday_calendar for _, p, _ in plans} | {chain.run_window_holiday_calendar}
    cals.discard("")
    if len(cals) > 1:
        return "steps use different holiday calendars"
    ids: set[str] = set()
    steps_doc: list[dict] = []
    rows: list[Item] = []
    caveat = ""
    for step, plan, step_notes in plans:
        sid = slug(step.calls[0].name)
        while sid in ids:
            sid += "_"
        ids.add(sid)
        if plan.kind == "sql":
            sd = {"id": sid, "type": "sql", "connection_env_var": plan.conn_env, "sql": _render_params(plan.command, plan.params)}
            step_notes.append(f"SQL step: set env var {plan.conn_env} to a SQLAlchemy URL for the target database")
        elif plan.kind == "mail":
            sd = {"id": sid, **{k: v for k, v in _mail_step(plan).items() if v is not None}}
            step_notes.append("email step of the task chain: sent over SMTP with SMTP_HOST, SMTP_USER and SMTP_PASSWORD (port 587, STARTTLS; the sender is the SMTP user); "
                              "attachments (JobFile, RelativeJob) are not sent")
        elif plan.kind == "sap":
            sd = {"id": sid, **{k: v for k, v in _sap_step(plan).items() if v is not None}}
            step_notes.append("SAP job: the task chain's sap_job step starts it over XBP/RFC (sap_rfc resource: SAP_HOST, SAP_SYSNR, SAP_CLIENT, SAP_USER, SAP_PASSWORD) and "
                              "polls to completion; not run against a live SAP system by anyone yet"
                              + (f"; job class {plan.integ['sap']['job_class']!r} is passed as job_class" if plan.integ["sap"].get("job_class") else "")
                              + (f"; call parameter(s) {', '.join(plan.integ['sap_dropped'])} are not passed (the step has no field for them): check them" if plan.integ.get("sap_dropped") else ""))
        elif plan.kind == "script":
            script, env = _script_body(plan.script_kind, plan.command, plan.params)
            sd = {"id": sid, "type": "command", "interpreter": plan.interpreter, "script": script}
            if env:
                sd["env_vars"] = env
        else:
            if plan.kind == "python":
                files[f"scripts/{_py_name(plan.asset)}.py"] = _render_params(plan.command, plan.params)
                cmd = f"python src/{pkg}/scripts/{_py_name(plan.asset)}.py"
            else:
                cmd = _render_params(plan.command, plan.params)
            cmd, env = _env_split(cmd, plan.params)
            sd = {"id": sid, "type": "command", "command": cmd}
            if env:
                sd["env_vars"] = env
        if plan.kind in ("os", "python", "script"):
            if plan.exit_codes:
                sd["success_exit_codes"] = plan.exit_codes
            if plan.fail_pattern:
                sd["fail_on_output_pattern"] = plan.fail_pattern
        if plan.timeout:
            sd["timeout_seconds"] = plan.timeout
        if plan.retries:
            sd.update(retries=plan.retries, retry_delay_seconds=60 if plan.retry_delay is None else plan.retry_delay)
        if _ignores_failure(step, step.calls[0]):
            sd["continue_on_failure"] = True
            step_notes.append(_why_ignored(step, step.calls[0]) + _MARK_COMPLETED_NOTE.replace("; python output: logged by the runtime", ""))
        steps_doc.append(sd)
        st = plan.status
        if step_notes and st == CONVERTED and any(m in n for n in step_notes for m in _REVIEW_MARKERS):
            st = REVIEW
        if st != CONVERTED:
            status, caveat = (REVIEW if status == CONVERTED else status), "degraded"
        rows.append(Item("process_definition", f"{chain.name}/{step.calls[0].name} ({step.calls[0].process})", f"step {sid} of asset {c_slug}", st,
                         step_notes, {}, caveat_of(plan, st)))
    first = plans[0][1]
    win = next(iter(keys))
    holidays = list(dict.fromkeys([h for _, p, _ in plans for h in p.holidays] + list(chain.run_window_holidays)))
    tag = _tag_value(f"chain:{chain.name}")
    window = {"run_window": win[0], "run_window_only_on": list(win[1]) or None, "run_window_exclude_dates": list(excl.pop()) if excl else None,
              "run_window_holidays": holidays or None, "run_window_holiday_calendar": cals.pop() if cals else None,
              "on_window_closed": "skip_downstream" if "skip_downstream" in {chain.on_window_closed} | {p.on_window_closed for _, p, _ in plans} else "continue"} if win[0] else {}
    doc = _component_doc("TaskChainAssetComponent", {
        "asset_key": c_slug, "steps": steps_doc, "group_name": c_slug, "deps": list(deps or []) or None,
        "description": ((chain.description + " ") if chain.description else "") + f"[RunMyJobs source: chain:{chain.name}]",
        **window, "pool": first.pool or None, **_part_attrs(chain.partitions),
        "failure_check": "warn" if any(sd.get("continue_on_failure") for sd in steps_doc) else None,   # a WARN check named tolerated_failure (0.10.230)
        "template_vars": True if any("{partition_key}" in p.params.values() for _, p, _ in plans) else None,
        "asset_tags": {"runmyjobs_source": tag, **({"runmyjobs_application": _tag_value(chain.application)} if chain.application else {})}})
    doc = _with_source_metadata(doc, c_slug, {"runmyjobs_source": f"chain:{chain.name}", "runmyjobs_application": chain.application}, chain.owners)
    if any(p.timeout or p.retries for _, p, _ in plans):
        notes.append("each step keeps its own timeout and retries (task_chain_asset step timeout_seconds / retries; a retry re-runs only that step)")
    if any(s.get("type") == "email" and not s.get("from_addr") for s in steps_doc):
        notes.append("email step: the export names no sender, so the step sends from SMTP_USER (set SMTP_HOST, SMTP_USER and SMTP_PASSWORD; it has no SMTP_FROM)")
    notes.append(f"{len(steps_doc)} steps run in order as one asset and stop at the first failure; use chains=assets for one asset per call")
    return doc, [c_slug], status, caveat, rows



def _builtin(name: str) -> ProcessDef | None:
    """What a call to a RunMyJobs built-in (never part of an export) becomes, or None when the name is not a built-in family."""
    if name == "System_DoNothing":
        return ProcessDef(name=name, type="os", command=f"echo {name}: RunMyJobs built-in, does nothing", description="RunMyJobs built-in that does nothing")
    if name == "System_Sleep":
        return ProcessDef(name=name, type="os", command='sleep "$(awk "BEGIN {print ${MilliSeconds}/1000}")"', description="RunMyJobs built-in that waits",
                          parameters=[Param("MilliSeconds")],
                          extraction_notes=["built-in System_Sleep is reproduced as a real wait of the call's MilliSeconds (seen in a real export); timer padding like this is usually better as a sensor or an upstream dependency"])
    if name == "System_Mail_Send":
        return ProcessDef(name=name, type="mail", description="RunMyJobs built-in that sends an email")
    if name.startswith("SAP_"):
        return ProcessDef(name=name, type="sap", description=f"RunMyJobs SAP connector job {name}")
    if name.startswith("System_"):
        return ProcessDef(name=name, type="other", description=f"RunMyJobs built-in {name}")
    return None


def _with_builtins(model: Model) -> Model:
    """Add a definition for each RunMyJobs built-in a chain calls: the export does not contain built-ins. A no-op call stays a no-op step, a sleep is a
    reviewed no-op, SAP jobs and mail are loud stubs that keep their call parameters; any other missing definition stays a stub saying to export it."""
    import dataclasses
    called = {c.process for ch in model.chains.values() for st in ch.steps for c in st.calls}
    add = {}
    for n in sorted(called):
        if n not in model.processes and n not in model.chains and (b := _builtin(n)) is not None:
            add[n] = b
    return dataclasses.replace(model, processes={**model.processes, **add}) if add else model


EVENT_PREFIX = "rmj_event"
EVENT_PRESET = "all_of_updated_since_last_run"
# The asset components that take freshness_max_lag_minutes (shell and task chain since 0.10.227; the rest since 0.10.230).
_FRESHNESS_TYPES = ("ShellCommandAssetComponent", "TaskChainAssetComponent", "SqlAssetComponent", "EmailSendAssetComponent",
                    "SapJobTriggerAssetComponent", "WaitUntilAssetComponent", "DbtCloudTriggerJobComponent")


def _event_key(event: str) -> str:
    """The external asset that stands for a RunMyJobs event: raising the event is reporting a materialization of it."""
    return f"{EVENT_PREFIX}/{slug(event)}"


def _key_expr(name: str) -> str:
    """Python source for an asset key in python output: a plain name, or AssetKey.from_user_string for a path key ('a/b'); a bare string with a
    slash would be ONE key segment in deps= and AssetSelection.assets()."""
    return f"dg.AssetKey.from_user_string({_literal(name)})" if "/" in name else _literal(name)


def _wait_note(w: dict) -> str:
    key = _event_key(w["event"])
    return (f"waits for event {w['event']!r}: the event is the external asset {key!r}, a dependency of this asset; raise it by reporting a "
            f"materialization (POST /report_asset_materialization/{key} on the Dagster webserver, or GraphQL reportRunlessAssetEvents) where "
            f"RunMyJobs raised the event. Declarative automation ({EVENT_PRESET}) runs this asset once the event and the steps before it have all "
            "updated since its last run, and the assets after it follow; a scheduled run of the chain stops before it. Turn on the automation "
            "condition sensor if it is off"
            + ("" if w.get("clears", True) else "; RunMyJobs does not clear this event (it would let later runs through too): here each run needs the event reported again"))


NOOP = "System_DoNothing"
def _is_noop(call: Call) -> bool:
    """A call that does nothing: System_DoNothing, or System_Sleep of a literal 0 ms. A call that waits for an event is not
    a no-op (the wait is behaviour)."""
    if call.wait_events or call.start_time:
        return False
    if call.process == NOOP:
        return True
    if call.process == "System_Sleep":
        try:
            return float(str(_sleep_ms(call.params))) == 0
        except ValueError:
            return False
    return False


_NOOP_NOTE = ("RunMyJobs built-in System_DoNothing (or a System_Sleep of 0 ms) does nothing (a placeholder or join step): no asset is written for it; the steps after it depend on "
              "the steps before it, as they did through it")


def _with_file_producers(model: Model) -> tuple[Model, dict[str, list[str]]]:
    """A file event whose file another definition of the export produces (its hand-written `outputs` holds a path in the event's directory that
    matches the pattern) is a pipeline-to-pipeline link: the producer raises an internal event when it completes and the target waits for it, so
    the target's first assets depend on the producer's terminal assets (resolved by the event code in convert) instead of a filesystem sensor."""
    import copy
    import fnmatch
    import posixpath
    links: dict[str, list[str]] = {}
    norm = lambda d: posixpath.normpath(str(d).replace("\\", "/")).rstrip("/").lower()
    for fe in model.file_events:
        prod = sorted(p.name for p in model.processes.values() if p.name != fe.target and any(
            fnmatch.fnmatch(posixpath.basename(str(o).replace("\\", "/")), fe.pattern)
            and (norm(posixpath.dirname(str(o).replace("\\", "/"))) == norm(fe.directory)
                 or (fe.recursive and norm(posixpath.dirname(str(o).replace("\\", "/"))).startswith(norm(fe.directory) + "/")))
            for o in p.outputs))
        if prod and (fe.target in model.chains or fe.target in model.processes):
            links[fe.name] = prod
    if not links:
        return model, links
    model = copy.deepcopy(model)
    for fe in [f for f in model.file_events if f.name in links]:
        ev = f"file:{fe.name}"
        target = model.chains.get(fe.target) or model.processes[fe.target]
        target.wait_events.append({"event": ev, "clears": True, "auto_submit": "Never", "file_event": fe.name})
        for p in links[fe.name]:
            model.processes[p].raise_events.append({"event": ev, "on": "Completed"})
    model.file_events = [f for f in model.file_events if f.name not in links]
    return model, links


def _without_noops(model: Model) -> tuple[Model, dict[str, list[tuple[str, str, str]]]]:
    """Drop calls to System_DoNothing, and the steps they leave empty: in Dagster a no-op asset is noise in the lineage graph and still costs a step.
    The next step then depends on the steps before it, which is what it waited for through the no-op. A call that waits for an event keeps its asset
    (the wait is behaviour); a chain made only of no-ops keeps them (its job needs an asset). Returns the model and, per chain, the (step, call) removed."""
    import dataclasses
    removed: dict[str, list[tuple[str, str, str]]] = {}
    chains = {}
    for name, ch in model.chains.items():
        gone: list[tuple[str, str, str]] = []
        steps = []
        for st in ch.steps:
            keep = [c for c in st.calls if not _is_noop(c)]
            gone += [(st.name, c.name, c.process) for c in st.calls if c not in keep]
            if keep:
                steps.append(dataclasses.replace(st, calls=keep))
        if gone and steps:
            chains[name] = dataclasses.replace(ch, steps=steps)
            removed[name] = gone
        else:
            chains[name] = ch
    return (dataclasses.replace(model, chains=chains), removed) if removed else (model, {})


def _with_offset(end: str, tz: str) -> str:
    """An end date with its zone's offset: cron_schedule reads a value without one as UTC."""
    import datetime as dt
    import zoneinfo
    try:
        d = dt.datetime.fromisoformat(str(end))
        return str(end) if d.tzinfo or tz == "UTC" else d.replace(tzinfo=zoneinfo.ZoneInfo(tz)).isoformat()
    except (ValueError, zoneinfo.ZoneInfoNotFoundError):
        return str(end or "")


def _holiday_attrs(s, cond: str | None) -> dict:
    """cron_schedule `holidays` / `holiday_calendar` (0.10.227): they need a calendar_condition."""
    if not cond:
        return {}
    return {"holidays": s.holidays or None, "holiday_calendar": s.holiday_calendar or None}


def _raise_on_success(docs: dict[str, list[str]], asset: str, key: str) -> bool:
    """Let the shell component of `asset` materialize the event asset `key` when it really succeeded, and add the event to every job that holds the asset."""
    import json
    a, k = json.dumps(asset), json.dumps(key)
    hit = [(ds, i) for ds in docs.values() for i, d in enumerate(ds)
           if d.startswith("type: dagster_community_components.ShellCommandAssetComponent") and f"\n  asset_name: {a}\n" in d]
    if len(hit) != 1:
        return False
    ds, i = hit[0]
    ds[i] = ds[i].replace(f"\n  asset_name: {a}\n", f"\n  asset_name: {a}\n  on_success_asset_keys: [{k}]\n", 1)
    for ds in docs.values():
        for i, d in enumerate(ds):
            if d.startswith("type: dagster_community_components.CronScheduleComponent"):
                ds[i] = re.sub(r"(\n  asset_keys: \[[^\n]*)\]", lambda m: m.group(1) + (f", {k}]" if a in m.group(1) else "]"), d)
    return True


def convert(model: Model, output: str = "python", pkg: str = "rmj_migrated", chains: str = "task", dbt_jobs: dict[int, str] | None = None,
            dbt_model_jobs: set[int] | None = None, asset_keys: str = "flat", bridge: bool = False) -> Result:
    """Convert the model. `output` is "python" (one generated module) or "components" (registry-component YAML, with generated Python
    only for what has no component form: loud stubs and the dbt Cloud trigger). `chains` is "task" (components output: a linear chain whose steps
    are all shell, SQL or Python and whose settings agree becomes one TaskChainAssetComponent) or "assets" (every call is its own asset). `dbt_model_jobs` lists the dbt Cloud job ids that keep per-model assets (the default is one asset per job). `dbt_jobs` maps a dbt Cloud job id to its name (from `fetch-dbt-jobs`): a dbt Cloud step whose id is in it
    becomes the mirrored executable job asset (components output) instead of a generated Python step. `asset_keys` is "flat" (a call's asset is
    chain__step: one key segment, the default) or "path" (chain/step: a key path, so the catalog folds each chain into a folder; opt-in because it
    renames every chain step's asset, which loses its materialization history in a project that already ran). `bridge` (opt-in) sends the
    definitions the converter cannot translate (RedwoodScript other than scripts that administer RunMyJobs, and definition types with no mapping) to
    RunMyJobs over its Inbound REST API (runmyjobs_integration, api_style inbound_rest, 0.10.232) instead of stubbing them, so RunMyJobs keeps running
    them until they are ported."""
    if asset_keys not in ("flat", "path"):
        raise ValueError(f"asset_keys must be 'flat' or 'path', got {asset_keys!r}")
    sep = "/" if asset_keys == "path" else "__"
    model, file_links = _with_file_producers(model)
    model, noops = _without_noops(_with_builtins(model))
    comp = output == "components"
    items: list[Item] = []

    def noop_rows(root: str, ch_name: str, seen: set) -> None:
        """A row for each no-op call removed from `ch_name`, under the chain it runs in (`root`: an inlined chain's calls report under the caller)."""
        for _, call, proc in noops.get(ch_name, []):
            if (src := f"{root}/{call} ({proc})") not in seen:
                seen.add(src)
                items.append(Item("process_definition", src, "(none: no-op removed)", CONVERTED, [_NOOP_NOTE], {}, ""))
    blocks: list[str] = []             # python output: the module body
    fallback: list[str] = []           # components output: Python for assets with no component form
    mods: dict[str, list[str]] = {}    # python output: group -> its blocks (defs/<group>/<group>.py)
    fb_mods: dict[str, list[str]] = {} # components output: group -> Python for assets with no component form (defs/<group>/<group>_steps.py)
    docs: dict[str, list[str]] = {}    # components output: group directory -> component documents
    dbt_steps: dict[int, str] = {}     # dbt Cloud job id -> the RunMyJobs step that triggers it
    dbt_mirrored: dict[str, set] = {}  # mirrored asset key -> upstream asset keys the chain steps give it (post_processing deps)
    dbt_ids: dict[str, int] = {}       # mirrored asset key -> job id
    dbt_plans: dict[str, list[Plan]] = {}
    files: dict[str, str] = {}
    jobs: dict[str, str] = {}          # target name -> job name
    job_assets: dict[str, list[str]] = {}
    target_dir: dict[str, str] = {}    # target name -> the group directory its schedules go in
    target_item: dict[str, Item] = {}
    in_chain: set[str] = {proc for calls in noops.values() for _, _, proc in calls}   # a built-in only called as a no-op is not a standalone process
    pools: dict[str, int | None] = {}
    cov: dict[str, dict] = {}          # chain or process name -> coverage_of(...)
    cur: dict = {"n": {}}              # the emission counts of the chain or process being converted
    waits: dict[str, str] = {}         # event asset key -> RunMyJobs event name, for every event something waits for
    proc_assets: dict[str, list[str]] = {}   # process definition -> the assets its calls became (a chain asset for a collapsed chain)
    chain_terminal: dict[str, list[str]] = {}  # chain -> its terminal assets (no other asset of the chain depends on them)
    auto_assets: list[str] = []        # assets that run by declarative automation (they wait for an event, or follow one that does)

    soft: set[str] = set()             # assets that materialize without a real success (a tolerated failure, a closed window)
    root_wait: dict[str, list[str]] = {}     # target that waits for an event before it starts -> its first assets
    delayed: set[str] = set()          # chains with a call that starts some time after the chain's start
    sleeps: set[str] = set()           # chains with a System_Sleep, which counts from its own step
    file_paths: dict[str, dict] = {}   # target -> run config that hands a file event's path to its steps
    framed = {s.target for s in model.schedules}
    zones = {s.target: _zone(s.time_zone) or "UTC" for s in model.schedules}

    def submitted(target: str, events: list[dict]) -> str:
        if target in framed or any((w.get("auto_submit") or "Never") != "Never" or w.get("file_event") for w in events):
            return ""
        return ("; AutoSubmit is Never and nothing in the export submits it, so in RunMyJobs the event alone does not start it, while here it does: not converted; "
                "ask who submits it")

    def tally(form: str) -> None:
        cur["n"][form] = cur["n"].get(form, 0) + 1

    for q in model.queues.values():
        pools[slug(q.name)] = q.max_concurrency

    def mirror_dbt(plan: Plan, taken: set[str], notes: list[str]) -> str:
        """A dbt Cloud step whose job id is in --dbt-jobs becomes the component's mirrored executable asset (renamed to that asset's key);
        returns the step's asset name. A job already used earlier in the same chain keeps its generated Python step (one asset cannot be two steps)."""
        if not (comp and plan.kind == "dbt_cloud" and dbt_jobs and plan.integ.get("job_id") in dbt_jobs):
            return plan.asset
        key = mirrored_asset_key(dbt_jobs[plan.integ["job_id"]])
        if key in taken:
            notes.append(f"dbt Cloud job {plan.integ['job_id']} is called twice in this chain; the second call stays a generated Python step")
            return plan.asset
        plan.integ["mirrored"] = True
        plan.asset = key
        notes.append(f"runs as the mirrored dbt Cloud job asset {key!r} (job {plan.integ['job_id']}, from --dbt-jobs); upstream steps are attached with post_processing deps")
        return key

    def comp_dir(group_dir: str) -> str:
        """The group a component document belongs to: the same in both outputs (see _yaml_path for where it is written)."""
        return group_dir

    owners_ctx = {"v": []}             # the owners of the chain being converted (a process's own owners win)
    bridge_jobs: list[dict] = []       # `bridge`: the definitions RunMyJobs keeps running, one runmyjobs_integration document for all (its sensors have fixed names)
    tolerant: dict[str, list[str]] = {}  # group dir -> assets that carry on after a failure RunMyJobs marks completed: each gets a WARN check

    def module(group_dir: str, block: str, fb: bool = False) -> None:
        """A block of generated Python for a group: its own module, defs/<group>/<group>.py (python output) or <group>_steps.py (components output)."""
        (fb_mods if fb else mods).setdefault(group_dir, []).append(block)
        (fallback if fb else blocks).append(block)

    def emit(plan: Plan, group_dir: str) -> str:
        """Emit one plan in the chosen form; returns a note when a component form was not available."""
        if not plan.owners:
            plan.owners = list(owners_ctx["v"])
        if comp and plan.kind == "dbt_cloud":
            dbt_steps.setdefault(plan.integ["job_id"], plan.source)
            if plan.integ.get("mirrored"):                # the component's own executable asset runs the job; the step is only its upstream deps
                dbt_mirrored.setdefault(plan.asset, set()).update(plan.deps)
                dbt_ids[plan.asset] = plan.integ["job_id"]
                dbt_plans.setdefault(plan.asset, []).append(plan)
                tally("component")
                return ""
        if plan.kind == "stub" and plan.integ.get("sap"):         # both outputs: python output writes the registry component too (no Python form)
            plan.kind, plan.status, plan.stub_reason = "sap", REVIEW, ""
            sap = plan.integ["sap"]
            call_note = ("SAP job: SapJobTriggerAssetComponent starts it over XBP/RFC and polls to completion; set SAP_HOST, SAP_SYSNR, SAP_CLIENT, SAP_USER, SAP_PASSWORD; "
                         "not run against a live SAP system by anyone yet" + ("; the RunMyJobs CLIENT parameter belongs in the connection" if sap["target_type"] == "process_chain" else "")
                         + (f"; ABAP variant {sap['variant_name']!r} is passed as variant_name" if sap.get("variant_name") else "")
                         + (f"; job class {sap['job_class']!r} is passed as job_class" if sap.get("job_class") else "")
                         + (f"; call parameter(s) {', '.join(plan.integ['sap_dropped'])} are not passed (the component has no field for them): check them" if plan.integ.get("sap_dropped") else ""))
            if not comp:
                call_note += "; python output: written as a registry component in the chain's components/ folder (python output has no SAP form)"
            plan.meta["sap_note"] = call_note
        if bridge and plan.kind == "stub" and plan.integ.get("bridge"):
            b = plan.integ["bridge"]
            why_not = ("the asset key is a path (--asset-keys path); the bridge names flat assets" if "/" in plan.asset else
                       "the step is partitioned; the bridge's partitions are one setting for all its jobs" if plan.partitions else "")
            if why_not:
                return f"not bridged: {why_not}"
            bridge_jobs.append({"job_definition": b["name"], "asset_name": plan.asset, "description": f"RunMyJobs runs {b['name']} (bridge until ported)",
                                **({"application": b["application"]} if b["application"] and not b["application"].startswith("$") else {}), **({"queue": b["queue"]} if b["queue"] else {}),
                                "parameters": b["parameters"], "deps": list(plan.deps), "timeout_seconds": plan.timeout or None})
            plan.kind, plan.status, plan.stub_reason = "rmj_bridge", REVIEW, ""
            tally("component")
            return (f"bridged: RunMyJobs runs definition {b['name']!r} (runmyjobs_integration over Inbound REST: set {BRIDGE_ENV['endpoint']} and "
                    f"{BRIDGE_ENV['api_key']}); its parameters are sent with the submit" + (f"; parameter(s) {', '.join(b['expressions'])} hold RunMyJobs "
                    "expressions and are left out, so RunMyJobs uses the definition's defaults" if b["expressions"] else "")
                    + "; the asset is in group rmj_bridge (one component for all bridged definitions); port it later with the rewrite route")
        # Python output writes a registry component where generated Python would lose behaviour: an SAP job (no Python form) and a call with a
        # run_window (the generated runtime does not enforce windows). The rest stays generated Python, so a project with neither is unchanged.
        # A script definition (perl, csh, ksh, PowerShell, CMD) is always the registry shell component with `interpreter` + `script` (0.10.227): the
        # generated runtime has no interpreter support, and the old bash temp-file wrapper is gone.
        # The same goes for what only the shell component does: a value taken from an earlier step or given at launch, a value returned, a run-time date.
        forced = plan.kind in ("sap", "script", "wait") or bool(plan.returns or plan.env_upstream or plan.env_config or plan.templates)
        py_comp = not comp and (forced or (plan.run_window and plan.kind in ("os", "python", "sql", "mail", "hvr_refresh")
                                                                 and not plan.config_params))
        if py_comp:
            doc = _emit_component(plan, pkg, files)
            if doc is not None:
                docs.setdefault(comp_dir(group_dir), []).append(doc)
                tally("component")
                if plan.kind == "script":
                    return (f"python output: written as a registry component in defs/{group_dir}/components/ (the interpreter runs the script)"
                            + (f"; run config is not available on it: {', '.join(plan.config_params)} come from RMJ_PARAM_<NAME> in the environment, if set" if plan.config_params else ""))
                if plan.kind in ("sap", "wait"):
                    return ""
                if not plan.run_window:
                    return f"python output: written as a registry component in defs/{group_dir}/components/ (it passes values between steps or takes them when the run starts)"
                return (f"python output: written as a registry component in defs/{group_dir}/components/ so its run_window is enforced"
                                                      + ("; on a closed day it does no work but materializes, so the steps after it run (on_window_closed: continue)"
                                                         if (plan.on_window_closed or "continue") == "continue" else ""))
        if comp:
            doc = _emit_component(plan, pkg, files)
            if doc is not None:
                docs.setdefault(group_dir, []).append(doc)
                tally("component")
                if plan.kind != "wait" and doc.startswith("type: dagster_community_components.WaitUntilAssetComponent"):
                    return (f"System_Sleep: WaitUntilAssetComponent waits {plan.integ['sleep_seconds']:g}s from the step's start (condition delay; the generated "
                            "schedules set no logical_date tag, which it would count from instead); a dry run returns at once")
                if plan.kind == "dbt_cloud":
                    return ("DbtCloudTriggerJobComponent asset (job id not in --dbt-jobs, so the mirrored asset's key is unknown; run fetch-dbt-jobs and convert with --dbt-jobs to use the mirrored asset instead); "
                            "set DBT_CLOUD_TOKEN and DBT_CLOUD_ACCOUNT_ID (read when the project loads); the timeout is `poll_timeout_seconds` (enforced by the component's own polling) and "
                            "`step_timeout_seconds` (the dagster/max_runtime tag: visible on the asset, enforced only if the launching job carries the tag and run monitoring is on)"
                            + ("; its run_window is enforced by the component: outside it nothing is called" + ("; the asset is not materialized and the steps after it skip (on_window_closed: skip_downstream, from the model)" if plan.on_window_closed == "skip_downstream" else "; the asset is materialized marked skipped, so the steps after it run (on_window_closed: continue)") if plan.run_window else ""))
                return ""
            tally("stub" if plan.kind == "stub" else "python")
            module(group_dir, _emit_python(plan), fb=True)
            if plan.ignore_failure and plan.kind != "stub":
                tolerant.setdefault(group_dir, []).append(plan.asset)
            return "" if plan.kind == "stub" else "no component form: generated Python"
        tally("stub" if plan.kind == "stub" else "python")
        module(group_dir, _emit_python(plan))
        if plan.ignore_failure and plan.kind != "stub":
            tolerant.setdefault(group_dir, []).append(plan.asset)
        if plan.run_window:
            why = "its run config parameters" if plan.config_params else "its body holds a run-time placeholder" if plan.kind == "mail" else f"a {plan.kind} step has no registry form here"
            return f"run_window {plan.run_window!r} is not enforced in python output ({why}; use --output components)"
        return ""

    # chains -> assets with ordered deps (+ a job in python output; schedule components create the job in components output)
    for chain in model.chains.values():
        if chain.inline:                         # a System_Internal_Chain wrapper: it only runs inlined in the chain that calls it
            continue
        c_slug = slug(chain.name)
        owners_ctx["v"] = list(chain.owners)
        notes: list[str] = list(chain.notes)
        status = CONVERTED
        caveat = ""
        if chain.notes:
            status, caveat = REVIEW, "degraded"
        if chain.precondition:
            status, caveat = REVIEW, "degraded"
            notes.append(f"chain precondition {chain.precondition!r} not enforced; model as a schedule window or sensor")
        if noops.get(chain.name):
            notes.append(f"{len(noops[chain.name])} no-op call(s) removed ({NOOP}, or System_Sleep of 0 ms: no asset; the next step depends on the step before)")
        cur["n"] = {}
        cov[chain.name] = cur["n"]
        root_events = [_event_key(w["event"]) for w in chain.wait_events]
        for w in chain.wait_events:
            waits[_event_key(w["event"])] = w["event"]
            status = REVIEW if status == CONVERTED else status
            notes.append(f"the chain (AutoSubmit {w.get('auto_submit') or 'Never'}) " + _wait_note(w).replace("this asset", "its first steps") + submitted(chain.name, chain.wait_events))
        noop_seen: set[str] = set()
        if comp and chains == "task":
            collapsed = _collapse_chain(chain, c_slug, model, pkg, files, status, notes, sep, deps=root_events)
            if isinstance(collapsed, tuple):
                doc, names, status, caveat, rows = collapsed
                cur["n"]["component"] = len(rows)
                docs.setdefault(c_slug, []).append(doc)
                items.extend(rows)
                jobs[chain.name], job_assets[chain.name], target_dir[chain.name] = c_slug + "_job", names, c_slug      # the job needs a name other than the chain asset's op
                for n_ in {p for p in model.processes if p in {c_.process for st_ in chain.steps for c_ in st_.calls}}:
                    in_chain.add(n_)
                    proc_assets.setdefault(n_, []).append(c_slug)
                chain_terminal[chain.name] = [c_slug]
                noop_rows(chain.name, chain.name, noop_seen)
                if root_events:
                    root_wait[chain.name] = [c_slug]
                    auto_assets.append(c_slug)
                    notes.append("the chain asset waits for its event(s): declarative automation runs it once they (and nothing else) have updated; its job is for a manual launch")
                if status == REVIEW and not notes:
                    notes.append("one or more steps need review (see the rows for this chain)")
                item = Item("chain", chain.name, f"asset {c_slug} (TaskChainAssetComponent)", status, notes,
                            {"assets": names, "asset": c_slug, "deps": list(root_events)}, caveat)
                items.append(item)
                target_item[chain.name] = item
                continue
            if collapsed:
                notes.append(f"kept as one asset per call: {collapsed}")
        names: list[str] = []
        used: set[str] = set()

        def unique(asset: str) -> str:
            n, k = asset, 2
            while n in used:
                n, k = f"{asset}_{k}", k + 1
            used.add(n)
            return n

        def walk(ch: Chain, prefix: str, bound: dict, prev: list[str], stack: tuple[str, ...]) -> list[str]:
            """Add the assets of one chain's steps after `prev`; returns the assets the chain ends with. A call to another chain is inlined: its steps
            become assets of this chain (named with the call's prefix) and the next step waits for the last of them."""
            nonlocal status, caveat
            noop_rows(chain.name, ch.name, noop_seen)
            wanted: dict[str, set[str]] = {}                 # definition -> the Out parameters later calls of this chain read
            for c_ in [c for s_ in ch.steps for c in s_.calls]:
                for r in c_.output_refs.values():
                    wanted.setdefault(r["process"], set()).add(r["param"])
            made: dict[str, str] = {}                        # definition -> the asset that returns its Out parameter

            def starts_later(call: Call, asset: str, prev: list[str]) -> list[str]:
                """The wait in front of a call with a StartTime; returns what the call then depends on."""
                nonlocal status, caveat
                clock = [int(x) for x in call.start_time.lstrip("+").split(":")] if call.start_time else [0]
                secs = clock[0] * 3600 + clock[1] * 60 + (clock[2] if len(clock) > 2 else 0) if call.start_time else 0
                if not call.start_time or (call.start_time.startswith("+") and not secs):
                    return prev
                wait = unique(asset + "_start")
                where = f"chain:{chain.name}/call:{call.name} StartTime {call.start_time}"
                if call.start_time.startswith("+"):
                    how = {"seconds": secs}
                    note = (f"StartTime {call.start_time}: the call starts {secs} s after the chain's start in RunMyJobs")
                    if prefix:
                        note += "; this chain runs inside another, so here the time counts from the end of the steps before it (approximate)"
                    else:
                        delayed.add(chain.name)
                        note += "; the schedule tags its runs with their start (add_logical_date_tag) so the wait counts from it; a run started by hand counts from this step"
                else:
                    zone = zones.get(chain.name, "UTC")
                    how = {"at": call.start_time[:5] if len(call.start_time.split(":")[0]) == 2 else "0" + call.start_time[:4], "zone": zone}
                    note = f"StartTime {call.start_time}: the call does not start before that time of day (judged in {zone}: confirm the zone)"
                emit(Plan(asset=wait, kind="wait", group=c_slug, deps=list(prev), source=where, description=f"Waits for the start time of {call.name}.",
                          integ={"wait": how}, meta={"runmyjobs_source": where}), c_slug)
                names.append(wait)
                items.append(Item("process_definition", f"{chain.name}/{call.name} (start time)", wait, REVIEW, [note], {"asset": wait, "deps": list(prev)}, "degraded"))
                status, caveat = (REVIEW if status == CONVERTED else status), caveat or "degraded"
                return [wait]

            for step in ch.steps:
                step_notes: list[str] = []
                retries, delay = _retries_from_handlers(step, step_notes)
                cur: list[str] = []
                for call in step.calls:
                    asset = unique(f"{c_slug}{sep}{prefix}{slug(call.name)}")
                    where = f"chain:{chain.name}/step:{step.name}/call:{call.name}"
                    values = dict(call.params)
                    missing = []
                    missing_names = []
                    paths = []                                      # parameters that take the path of the file that raised an event
                    for local, v_ in list(values.items()):
                        if isinstance(v_, str) and (m_ := _CHAIN_PARAM.match(v_)):
                            values.pop(local)
                            if m_.group(1) in bound:
                                values[local] = bound[m_.group(1)]
                            else:
                                missing.append(f"{local!r} (from {m_.group(1)!r})")
                                missing_names.append(local)
                        elif isinstance(v_, str) and _FINAL_PATH.match(v_):
                            paths.append(local)
                    for local, src in call.param_refs.items():
                        if src in bound:
                            values[local] = bound[src]
                        else:
                            missing.append(f"{local!r} (from {src!r})")
                            missing_names.append(local)
                    if call.process in model.chains:
                        inner = model.chains[call.process]
                        if call.process in stack or ch.name == call.process:
                            plan = _stub_plan(asset=asset, group=c_slug, deps=prev, source=where,
                                              reason=f"chain {call.process!r} calls itself (directly or through another chain); it cannot be inlined")
                            emit(plan, c_slug)
                            names.append(asset)
                            cur.append(asset)
                            items.append(Item("process_definition", f"{chain.name}/{call.name}", asset, UNMAPPED, [plan.stub_reason],
                                              {"asset": asset, "deps": list(prev)}, "stub"))
                            status, caveat = (REVIEW if status == CONVERTED else status), caveat or "degraded"
                            continue
                        inner_bound = {p.name: p.default for p in inner.parameters if p.default is not None}
                        inner_bound.update(values)
                        notes.append(f"step {step.name!r} calls chain {call.process!r}: its steps are inlined here as assets named {c_slug}{sep}{prefix}{slug(call.name)}{sep}*"
                                      + ("; " + ", ".join(f"parameter {m} has no value here (the caller supplies it when the chain is submitted)" for m in missing) if missing else ""))
                        evs = call.wait_events + [w for w in inner.wait_events if w["event"] not in {x["event"] for x in call.wait_events}]
                        ev_keys = [_event_key(w["event"]) for w in evs]
                        for w in evs:
                            waits[_event_key(w["event"])] = w["event"]
                            status = REVIEW if status == CONVERTED else status
                            notes.append(f"the call to chain {call.process!r} " + _wait_note(w).replace("this asset", "its first inlined steps"))
                        if step.precondition or call.precondition:
                            status, caveat = (REVIEW if status == CONVERTED else status), caveat or "degraded"
                            notes.append(f"the call to chain {call.process!r} has a precondition ({_call_window(step, call, '')[1] or 'see the export'}): "
                                         "not enforced on the inlined steps")
                        if call.ignore_status or not call.step_waits or any(h.get("action") in _GOES_ON for h in _on_error(step)):
                            status, caveat = (REVIEW if status == CONVERTED else status), caveat or "degraded"
                            notes.append(f"the call to chain {call.process!r}: {_why_ignored(step, call)}; not applied to its inlined steps, whose failure still "
                                         "stops what depends on them")
                        out = walk(inner, f"{prefix}{slug(call.name)}{sep}", inner_bound, starts_later(call, asset, prev) + ev_keys, stack + (ch.name,))
                        if call.step_waits:
                            cur.extend(out)
                        continue
                    if call.process not in model.processes:
                        plan = _stub_plan(asset=asset, group=c_slug, deps=prev, source=where,
                                          reason=f"definition {call.process!r} is not in this export: export it too (or it is a built-in with no mapping)")
                        emit(plan, c_slug)
                        names.append(asset)
                        cur.append(asset)
                        items.append(Item("process_definition", f"{chain.name}/{call.name} ({call.process})", asset, UNMAPPED, [plan.stub_reason],
                                          {"asset": asset, "deps": list(prev)}, "stub"))
                        status, caveat = (REVIEW if status == CONVERTED else status), caveat or "degraded"
                        continue
                    proc = model.processes[call.process]
                    in_chain.add(proc.name)
                    call_notes = list(step_notes)
                    if missing:
                        call_notes.append(f"parameter(s) {', '.join(missing)} are not set here: the caller supplies them when the chain is submitted (no value is available)")
                    cw, cw_notes = _call_window(step, call, _own_window(proc))
                    call_notes.extend(cw_notes)
                    evs = call.wait_events + [w for w in proc.wait_events if w["event"] not in {x["event"] for x in call.wait_events}]
                    ev_keys = [_event_key(w["event"]) for w in evs]
                    for w in evs:
                        waits[_event_key(w["event"])] = w["event"]
                        call_notes.append(_wait_note(w))
                    before_it = starts_later(call, asset, prev)
                    plan = _plan_call(asset=asset, proc=proc, call_params=values, group=c_slug, deps=before_it + ev_keys, retries=retries,
                                      notes=call_notes, source=where, partitions=chain.partitions, retry_delay=delay)
                    if plan.integ.get("sleep_seconds"):
                        sleeps.add(chain.name)
                    if cw is not None:
                        _apply_window(plan, cw)
                    plan.config_params = [n for n in missing_names if re.fullmatch(r'[A-Za-z_]\w*', n)]
                    for local, r in call.output_refs.items():
                        src = made.get(r["process"])
                        if src and _can_take_env(plan):
                            plan.params.pop(next((k for k in plan.params if k.lower() == local.lower()), local), None)
                            plan.env_upstream[local] = src
                            if src not in plan.deps:
                                plan.deps.append(src)
                            call_notes.append(f"parameter {local!r} is the Out parameter {r['param']!r} of {r['process']!r}: here the last line {src!r} prints (env_from_upstream)")
                        else:
                            call_notes.append(f"parameter {local!r} takes the Out parameter {r['param']!r} of {r['process']!r}: not converted (only a shell step's single "
                                              "Out parameter reaches another shell step); it is passed as an empty string")
                    if len(wanted.get(proc.name, ())) == 1:
                        plan.returns = next(iter(wanted[proc.name]))
                        if _return_value(plan):
                            made[proc.name] = asset
                            call_notes.append(f"its Out parameter {plan.returns!r} is read by a later call: lines added at the end print it as the last line of the output, "
                                              "which is the asset's value (a script that ends with its own exit never reaches them)")
                        else:
                            plan.returns = ""
                    if _can_take_env(plan):
                        mandatory = {p.name.lower() for p in proc.parameters if p.mandatory}
                        if comp or plan.returns or plan.env_upstream or plan.templates or paths:
                            for n in plan.config_params:
                                must = n.lower() in mandatory
                                shown = _ask_at_launch(plan, n, must)
                                call_notes[:] = [x for x in call_notes if not x.startswith(f"mandatory parameter {n!r} has no value")]
                                call_notes.append(f"parameter {n!r} is given when the run starts: run config ops.{_py_name(asset)}.config.{shown}"
                                                  + (" (required, as in RunMyJobs: a run without it does not start, a scheduled one included)" if must else ""))
                            plan.config_params = []
                        for n in paths:
                            shown = _ask_at_launch(plan, n, True)
                            file_paths.setdefault(chain.name, {})[_py_name(asset)] = {"config": {**file_paths.get(chain.name, {}).get(_py_name(asset), {}).get("config", {}), shown: "{file_path}"}}
                            call_notes[:] = [x for x in call_notes if not x.startswith(f"parameter {n!r} is set by the RunMyJobs expression")]
                            call_notes.append(f"parameter {n!r} is the path of the file that raised the event: the file sensor passes it as run config "
                                              f"ops.{_py_name(asset)}.config.{shown}; any other run must be given it")
                    if plan.config_params and not comp:
                        call_notes.append(f"run config: {', '.join(plan.config_params)} can be set at launch (blank keeps the default)")
                    asset = mirror_dbt(plan, set(names), call_notes)
                    proc_assets.setdefault(proc.name, []).append(asset)
                    _apply_mark_completed(step, call, plan, call_notes, comp)
                    if plan.ignore_failure or plan.mark_completed or plan.run_window:
                        soft.add(asset)
                    st = plan.status
                    if call_notes and st == CONVERTED:
                        st = REVIEW if any(m in n for n in call_notes for m in _REVIEW_MARKERS) else CONVERTED
                    before = plan.status
                    extra = emit(plan, c_slug)
                    if extra:
                        call_notes.append(extra)
                    if plan.meta.get("sap_note"):
                        call_notes.append(plan.meta.pop("sap_note"))
                    if plan.meta.get("env_note"):
                        call_notes.append(plan.meta.pop("env_note"))
                    if plan.status != before:               # emit() promoted a stub to a component (SAP)
                        st = plan.status
                    names.append(asset)
                    if call.step_waits:
                        cur.append(asset)
                    if ev_keys and st == CONVERTED:
                        st = REVIEW                          # the event must be raised from wherever RunMyJobs raised it
                    items.append(Item("process_definition", f"{chain.name}/{call.name} ({proc.name})", asset, st, call_notes,
                                      {"asset": asset, "deps": list(plan.deps)}, caveat_of(plan, st)))
                    if st != CONVERTED:
                        status = REVIEW if status == CONVERTED else status
                        caveat = caveat or "degraded"
                prev = cur or prev
            return prev

        start = len(items)
        walk(chain, "", {p.name: p.default for p in chain.parameters if p.default is not None}, list(root_events), (chain.name,))
        deps_of = {it.expected["asset"]: it.expected.get("deps", []) for it in items[start:] if it.expected.get("asset")}
        chain_terminal[chain.name] = [n for n in names if not any(n in deps_of.get(m, []) for m in names)]
        driven: set[str] = set()
        for n in names:                                    # names are in step order: an asset after an event-driven one is event-driven too
            if any(d.startswith(EVENT_PREFIX + "/") or d in driven for d in deps_of.get(n, [])):
                driven.add(n)
        auto_assets.extend(n for n in names if n in driven)
        if root_events:
            root_wait[chain.name] = [n for n in names if set(deps_of.get(n, [])) & set(root_events)]
        scheduled_part = [n for n in names if n not in driven]
        if driven:
            notes.append(f"{len(driven)} asset(s) wait for an event and run by declarative automation; " + (
                f"the chain's job holds the {len(scheduled_part)} before the wait" if scheduled_part else
                "every asset waits for an event, so the job holds them all (for a manual launch; a launch does not wait for the event)"))
        if names:
            jobs[chain.name] = c_slug
            job_assets[chain.name] = scheduled_part or names
            target_dir[chain.name] = c_slug
            if not comp:
                sel = ", ".join(_key_expr(n) for n in job_assets[chain.name])
                module(c_slug, f"{c_slug}_job = dg.define_asset_job({_literal(c_slug)}, selection=dg.AssetSelection.assets({sel}))\n")
        if status == REVIEW and not notes:
            notes.append("one or more calls need review (see the rows for this chain)")
        item = Item("chain", chain.name, f"job {c_slug}" if names else "(none)", status, notes,
                    ({"job": c_slug, "assets": names} if not comp else {"assets": names}) if names else {}, caveat)
        items.append(item)
        target_item[chain.name] = item

    # standalone processes: not in any chain, or directly scheduled
    scheduled = {s.target for s in model.schedules}
    owners_ctx["v"] = []
    for proc in model.processes.values():
        if proc.name in in_chain and proc.name not in scheduled:
            continue
        notes = []
        asset = slug(proc.name)
        group = slug(proc.application) or "runmyjobs"
        ev_keys = [_event_key(w["event"]) for w in proc.wait_events]
        for w in proc.wait_events:
            waits[_event_key(w["event"])] = w["event"]
            notes.append(_wait_note(w) + submitted(proc.name, proc.wait_events))
        auto_assets.extend([asset] if ev_keys else [])
        if ev_keys:
            root_wait[proc.name] = [asset]
        plan = _plan_call(asset=asset, proc=proc, call_params={}, group=group, deps=ev_keys, retries=None, notes=notes, source=f"process:{proc.name}")
        cur["n"] = {}
        cov[proc.name] = cur["n"]
        asset = mirror_dbt(plan, set(), notes)
        proc_assets.setdefault(proc.name, []).append(asset)
        extra = emit(plan, group)
        if extra:
            notes.append(extra)
        if plan.meta.get("env_note"):
            notes.append(plan.meta.pop("env_note"))
        if proc.name in scheduled:
            jobs[proc.name] = asset + "_job"
            job_assets[proc.name] = [asset]
            target_dir[proc.name] = group
            if not comp:
                module(group, f"{asset}_job = dg.define_asset_job({_literal(asset + '_job')}, selection=dg.AssetSelection.assets({_key_expr(asset)}))\n")
        st = REVIEW if ev_keys and plan.status == CONVERTED else plan.status
        items.append(Item("process_definition", proc.name, asset, st, notes, {"asset": asset, "deps": ev_keys}, caveat_of(plan, st)))

    # schedules
    job_uses: dict[str, int] = {}
    cron_rules: list[dict] = []            # a frame on something that waits for an event: one rule for both
    sched_crons: dict[str, list] = {}      # schedule target -> [(crons, has_holidays)]: the freshness policy of its terminal assets
    for s in model.schedules:
        job = jobs.get(s.target)
        if job is None:
            items.append(Item("schedule", s.name, "(none)", UNMAPPED, [f"target {s.target!r} produced no job"], caveat="stub"))
            continue
        notes = []
        status = CONVERTED
        tz = _TZ_LINKS.get(s.time_zone.upper(), s.time_zone) if s.time_zone else "UTC"
        if not s.time_zone:
            notes.append("the export names no time zone for this frame: UTC is assumed; confirm it")
            status = REVIEW
        elif tz != s.time_zone:
            notes.append(f"time zone {s.time_zone} is written as {tz} (the same rules)")
        if "/" not in tz and tz.upper() != "UTC":
            notes.append(f"time zone {tz!r} is not an IANA name; confirm the mapping")
            status = REVIEW
        crons = []
        has_holidays = bool(s.holidays or s.holiday_calendar)
        for el in s.elements:
            cron, n = element_to_cron(el, holidays=has_holidays)
            notes.extend(n)
            if cron is None:
                status = REVIEW
            else:
                cond = calendar_condition(el)
                if tw := el.get("time_window_unresolved"):
                    if tw in _WEEK_WINDOWS and cron.endswith(" * * *"):
                        cron = cron[:-1] + ",".join(str((_DAYS.index(d) + 1) % 7) for d in _WEEK_WINDOWS[tw])
                        notes.append(f"the element runs only during {tw}: written as weekdays in the cron")
                    else:
                        status = REVIEW
                        notes.append(f"the element runs only during time window {tw!r}, whose hours and days are not in the converted objects: not enforced; narrow the cron by hand")
                if not cond and has_holidays and el.get("kind") == "weekly" and sorted(d.lower()[:3] for d in el.get("days", [])) == sorted(_DAYS[:5]):
                    cond = "business_day"           # a work-day frame with a holiday list: cron_schedule skips the holidays (0.10.227)
                    notes.append("Monday-to-Friday frame with holidays: calendar_condition 'business_day' skips the schedule's holidays")
                elif not cond and has_holidays:
                    notes.append("the schedule's holidays are not applied to this element: cron_schedule applies holidays only with a business-day calendar_condition (not enforced)")
                crons.append((cron, cond))
                if cond and "business" in cond and not has_holidays:
                    status = REVIEW                 # business day = Monday to Friday; the export gave no holidays, and a RunMyJobs work-day calendar may skip them
            if n:
                status = REVIEW if status == CONVERTED and any("approx" in x or "mapped" in x or "reset" in x for x in n) else status
        # Python output writes the schedule as a CronScheduleComponent on its generated job (existing_job_name) when it needs what only the component
        # enforces (an end date, a calendar condition); a plain schedule stays a dg.ScheduleDefinition in the module.
        parts = model.chains[s.target].partitions if s.target in model.chains else {}
        end = _with_offset(s.end, tz)
        if crons and s.target in root_wait:           # submitted by the frame, then waiting for the event: a run needs both, in either order
            if any((w.get("auto_submit") or "Never") != "Never" for w in (model.chains.get(s.target) or model.processes[s.target]).wait_events):
                notes.append("the event submits it as well (AutoSubmit), so each raised event starts a run and the frame adds none: the schedule is not converted")
                items.append(Item("schedule", s.name, "(none: the event starts it)", REVIEW, notes, {}, "degraded"))
                continue
            if len(crons) > 1 or s.end or (has_holidays and crons[0][1]):
                notes.append("it waits for an event, and one automation rule holds a single cron with no end date or holiday list: not converted; the event alone starts it here. "
                             "Split the asset, or add the rule by hand")
                items.append(Item("schedule", s.name, "(none)", UNMAPPED, notes, {}, "stub"))
                continue
            cron, cond = crons[0]
            cron_rules.append({"name": slug(s.name), "selection": " or ".join(f'key:"{a}"' for a in root_wait[s.target]), "cron_and_all_deps_updated": cron,
                               "cron_timezone": tz, **({"calendar_condition": cond} if cond else {})})
            notes.append(f"it waits for its event(s), so it has no schedule: an automation rule (cron_and_all_deps_updated) runs its first assets once when {cron!r} ({tz}) has "
                         "passed and every event was raised since the last run, in either order")
            items.append(Item("schedule", s.name, f"automation rule {slug(s.name)}", REVIEW if status == CONVERTED else status, notes, {}, "degraded"))
            continue
        more = {"if_running": "skip",                 # RunMyJobs never overlaps the runs of one frame: a start that falls during a run is skipped
                "add_logical_date_tag": True if s.target in delayed and s.target not in sleeps and not parts else None}
        if s.target in delayed and not more["add_logical_date_tag"]:
            notes.append("a call that starts some time after the chain's start counts from its own step here (the chain is partitioned or also has a System_Sleep): approximate")
        py_comp = not comp
        if parts:
            notes.append(f"the chain is partitioned by run date ({parts['type']}): the schedule is a partitioned CronScheduleComponent, so each tick runs "
                         "the latest finished partition (build_schedule_from_partitioned_job); a backfill runs past dates from the UI")
        if py_comp:
            notes.append(f"python output: written as a CronScheduleComponent in the chain's components/ folder on job {job!r}, which skips a start while the last run is still going")
        exp_scheds = []
        for i, (cron, cond) in enumerate(crons, 1):
            name = slug(s.name) + (f"_{i}" if len(crons) > 1 else "")
            exp_scheds.append({"name": name, "cron": cron})
            if comp:
                n_used = job_uses.get(s.target, 0)
                job_uses[s.target] = n_used + 1
                job_name = job if n_used == 0 else f"{job}_{n_used + 1}"      # each schedule component defines its own job
                if n_used == 0 and s.target in target_item:
                    target_item[s.target].expected["job"] = job
                docs.setdefault(target_dir[s.target], []).append(_component_doc("CronScheduleComponent", {
                    "schedule_name": name, "cron_expression": cron, "asset_keys": job_assets[s.target], "job_name": job_name,
                    "execution_timezone": tz, "end_date": end or None, "calendar_condition": cond, **_holiday_attrs(s, cond), **more, "default_status": "STOPPED",
                    **_part_attrs(parts)}))
            elif py_comp and parts:          # its own partitioned job over the chain's assets (a partitioned schedule builds its job from these fields)
                docs.setdefault(comp_dir(target_dir[s.target]), []).append(_component_doc("CronScheduleComponent", {
                    "schedule_name": name, "cron_expression": cron, "asset_keys": job_assets[s.target], "job_name": f"{name}_scheduled",
                    "execution_timezone": tz, "end_date": end or None, "calendar_condition": cond, **_holiday_attrs(s, cond), **more, "default_status": "STOPPED",
                    **_part_attrs(parts)}))
            else:
                docs.setdefault(comp_dir(target_dir[s.target]), []).append(_component_doc("CronScheduleComponent", {
                    "schedule_name": name, "cron_expression": cron, "existing_job_name": job,
                    "execution_timezone": tz, "end_date": end or None, "calendar_condition": cond, **_holiday_attrs(s, cond), **more, "default_status": "STOPPED"}))
        if crons and not s.end:
            sched_crons.setdefault(s.target, []).append((crons, has_holidays))
        if len(s.elements) > 1:
            notes.append("multiple submit-frame elements become one Dagster schedule each (union of cycles)")
        items.append(Item("schedule", s.name, f"{len(crons)} schedule(s)" if crons else "(none)",
                          status if crons else UNMAPPED, notes, {"schedules": exp_scheds},
                          "" if crons and status == CONVERTED else ("degraded" if crons else "stub")))

    # A scheduled pipeline's terminal assets get a freshness policy: no materialization within the longest gap between its schedule's ticks plus
    # a margin (a quarter of it, at least an hour) means a run was missed or failed. A time window, not a cron deadline, so time zones and run
    # length do not matter. The registry's asset components take it (freshness_max_lag_minutes; shell and task chain since 0.10.227, SQL, email,
    # SAP, wait and dbt Cloud since 0.10.230); generated Python takes dg.FreshnessPolicy.time_window.
    import json as _json
    for target, scheds in sorted(sched_crons.items()):
        gaps = [max_gap_minutes([(c, cond) for c, cond in crons], hol) for crons, hol in scheds]
        if not gaps or None in gaps:
            continue
        gap = min(gaps)                    # several schedules on one target: the most frequent sets the expectation
        lag = gap + max(60, gap // 4)
        terminal = chain_terminal.get(target) if target in model.chains else proc_assets.get(target, [])
        for a in [x for x in (terminal or []) if x not in auto_assets]:
            row = next((it for it in items if it.expected.get("asset") == a or (a in (it.expected.get("assets") or []) and it.kind == "chain")), None)
            done = ""
            for ds in docs.values():
                for i, d in enumerate(ds):
                    if f"\n  asset_name: {_json.dumps(a)}" in d or f"\n  asset_key: {_json.dumps(a)}" in d:
                        if d.startswith(tuple(f"type: dagster_community_components.{t}" for t in _FRESHNESS_TYPES)):
                            ds[i] = d.replace("\nattributes:\n", f"\nattributes:\n  freshness_max_lag_minutes: {lag}\n", 1)
                            done = "component"
                        else:
                            done = "none"
            if not done:
                heads = (f"@dg.asset(\n    name={_literal(a)},", f"@dg.asset(\n    key={_key_expr(a)},")
                for lst in [blocks, fallback, *mods.values(), *fb_mods.values()]:
                    for i, b in enumerate(lst):
                        h = next((x for x in heads if b.startswith(x) or f"\n{x}" in b), None)
                        if h:
                            lst[i] = b.replace(h, h + f"\n    freshness_policy=dg.FreshnessPolicy.time_window(fail_window=datetime.timedelta(minutes={lag})),", 1)
                            done = "python"
            if row is not None and done in ("component", "python"):
                row.notes.append(f"freshness policy: overdue when not materialized for {lag} minutes (its schedule's longest gap, {gap} min, plus a margin): "
                                 "a missed or failed scheduled run shows on the asset and can alert (Dagster+ freshness alerts)")
            elif row is not None and done == "none":
                row.notes.append("no freshness policy: this component has no freshness field")

    # file events -> a filesystem sensor that starts the target's job (components output). Components output defines jobs only through schedule
    # components, so each event gets its own job in defs/jobs.py (named <target job>_on_<event>), which cannot clash with a schedule's job.
    event_jobs: list[str] = []
    for fe in model.file_events:
        base = jobs.get(fe.target)
        if base is None:
            items.append(Item("file_event", fe.name, "(none)", UNMAPPED, [f"target {fe.target!r} produced no job"], caveat="stub"))
            continue
        # python output: the sensor starts the target's generated job (in defs/<chain>/<chain>.py); components output: a job of its own in defs/jobs.py
        sensor, job = slug(fe.name), (f"{slug(base)}_on_{slug(fe.name)}" if comp else base)
        notes = [] if comp else ["python output: a FilesystemMonitorSensorComponent in the chain's components/ folder that starts the generated job " + repr(job)]
        status = CONVERTED
        if not fe.min_size_bytes and not fe.min_age_seconds and not fe.stable:
            notes.append("no minimum size, age or stability check: a file still being written can start the job (RunMyJobs files events usually have one; check the source)")
            status = REVIEW
        notes.append("the sensor starts stopped; its cursor remembers files already seen, so turn it on once the parallel run starts")
        regex = "^" + "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in fe.pattern) + "$"
        docs.setdefault(comp_dir(target_dir[fe.target]), []).append(_component_doc("FilesystemMonitorSensorComponent", {
            "sensor_name": sensor, "directory_path": fe.directory, "file_pattern": regex, "job_name": job,
            "minimum_interval_seconds": fe.poll_seconds, "recursive": fe.recursive or None, "batch_into_one_run": fe.one_run_per_poll or None,
            "run_config_template": {"ops": file_paths[fe.target]} if fe.target in file_paths and not fe.one_run_per_poll else None,
            "default_status": "stopped", "min_age_seconds": fe.min_age_seconds, "min_size_bytes": fe.min_size_bytes,
            "require_stable_size": fe.stable or None}))
        if comp:
            sel = ", ".join(_key_expr(n) for n in job_assets[fe.target])
            event_jobs.append(f"dg.define_asset_job({_literal(job)}, selection=dg.AssetSelection.assets({sel}))")
        items.append(Item("file_event", fe.name, f"sensor {sensor} -> job {job}", status, notes, {"sensor": sensor, "job": job},
                          "" if status == CONVERTED else "degraded"))
    if event_jobs:
        files["defs/jobs.py"] = "import dagster as dg\n\n\n@dg.definitions\ndef defs() -> dg.Definitions:\n    return dg.Definitions(jobs=[\n        " + ",\n        ".join(event_jobs) + ",\n    ])\n"

    # An event that a definition of this export raises when it completes is a link between pipelines: the assets waiting for it depend on the
    # raising pipeline's terminal assets (a chain: the assets nothing else in it depends on; a process: the assets its calls became), not on an
    # external asset, so the catalog shows pipeline -> pipeline and the automation rule fires when the upstream pipeline finishes.
    raisers: dict[str, list[tuple[str, list[str]]]] = {}
    for ch in model.chains.values():
        for r in ch.raise_events:
            raisers.setdefault(r["event"], []).append((f"chain {ch.name!r}" + ("" if (r.get("on") or "Completed") == "Completed" else f" on {r['on']}"),
                                                      chain_terminal.get(ch.name, []) if (r.get("on") or "Completed") == "Completed" else []))
    for p in model.processes.values():
        for r in p.raise_events:
            raisers.setdefault(r["event"], []).append((f"process {p.name!r}" + ("" if (r.get("on") or "Completed") == "Completed" else f" on {r['on']}"),
                                                      proc_assets.get(p.name, []) if (r.get("on") or "Completed") == "Completed" else []))
    import json as _json
    for k, ev in sorted(waits.items()):
        found = raisers.get(ev)
        if not found:
            continue
        waiting = [it for it in items if k in (it.expected.get("deps") or [])]
        prod = list(dict.fromkeys(a for _, keys in found for a in keys))
        own = [a for w, keys in found for a in keys if w.startswith("process ") and a in soft]
        if own:           # the raising step also materializes when it failed (tolerated) or was skipped: only a real success may raise the event
            if len(prod) == 1 and _raise_on_success(docs, prod[0], k):
                for it in waiting:
                    it.notes.append(f"event {ev!r} is raised by {found[0][0]} when it completes: {prod[0]!r} materializes {k!r} only when it really succeeded (on_success_asset_keys)")
                del waits[k]
                continue
            for it in waiting:
                it.notes.append(f"event {ev!r} is raised by {', '.join(w for w, _ in found)}, whose step is also materialized when it failed or was skipped, so it stays the external "
                                f"asset {k!r}: report it when the step really succeeded")
            continue
        if not prod or any(len(keys) == 0 for _, keys in found) or set(prod) & {it.expected.get("asset") for it in waiting}:
            for it in waiting:     # raised on a status other than Completed, by a definition that produced no asset, or a cycle: stays an external asset
                it.notes.append(f"event {ev!r} is raised by {', '.join(w for w, _ in found)} in this export, but not as a plain 'completed' dependency, so it stays "
                                f"the external asset {k!r} (report it where RunMyJobs raised it)")
            continue
        by = ", ".join(w for w, _ in found)
        what = (f"the file event {next(w['file_event'] for c in list(model.chains.values()) + list(model.processes.values()) for w in c.wait_events if w['event'] == ev and w.get('file_event'))!r} watches a file that {by} writes"
                if ev.startswith("file:") else f"event {ev!r} is raised by {by} when it completes")
        for it in waiting:
            it.expected["deps"] = list(dict.fromkeys(d for x in it.expected["deps"] for d in (prod if x == k else [x])))
            it.notes.append(f"{what}: this depends on that pipeline's terminal asset(s) {', '.join(prod)} instead of an event or sensor; the automation rule "
                            f"({EVENT_PRESET}) runs it when they have updated, and the waiting pipeline's own schedule stops before it")
            it.status = REVIEW if it.status == CONVERTED else it.status
        for ds in docs.values():
            for i, d in enumerate(ds):
                ds[i] = d.replace(_json.dumps(k), ", ".join(_json.dumps(a) for a in prod))
        old, new = _key_expr(k), ", ".join(_key_expr(a) for a in prod)
        for lst in [blocks, fallback, *mods.values(), *fb_mods.values()]:
            for i, b in enumerate(lst):
                lst[i] = b.replace(old, new)
        del waits[k]
    for fe_name, prods in sorted(file_links.items()):
        items.append(Item("file_event", fe_name, f"dependency on {', '.join(prods)}", CONVERTED,
                          [f"the file this event watches is written by {', '.join(prods)} (its outputs): no sensor; the target depends on that pipeline instead"],
                          {}, ""))
    rest = [a for a in dict.fromkeys(auto_assets) if not any(f'key:"{a}"' in r["selection"] for r in cron_rules)]
    rules = cron_rules + ([{"name": "runmyjobs_event_waits", "selection": " or ".join(f'key:"{a}"' for a in rest), "preset": EVENT_PRESET}] if rest else [])
    if auto_assets and not waits:
        docs[comp_dir(EVENT_PREFIX)] = [_component_doc("AutomationConditionApplicatorComponent", {"rules": rules})]
    if waits:
        # RunMyJobs events -> external assets (raising an event = reporting a materialization) + one automation rule for every asset that waits
        # for one or follows one that does. The rule needs the registry's defs_with_automation_rules in definitions.py (write_project).
        ev_assets = [{"key": k, "group_name": EVENT_PREFIX, "kinds": ["runmyjobs"], "tags": {"runmyjobs_event": _tag_value(n)},
                      "description": (model.events.get(n) or f"RunMyJobs event {n}") + f" (RunMyJobs event {n}: raise it with POST /report_asset_materialization/{k})"}
                     for k, n in sorted(waits.items())]
        # the applicator is the second document of the same defs.yaml: defs_with_automation_rules reads every document since 0.10.230
        docs[comp_dir(EVENT_PREFIX)] = [_component_doc("ExternalAssetCatalogComponent", {"assets": ev_assets}), _component_doc("AutomationConditionApplicatorComponent", {"rules": rules})]
        for k, n in sorted(waits.items()):
            items.append(Item("event", n, f"external asset {k}", REVIEW,
                              [f"RunMyJobs event {n!r} is the external asset {k!r} (ExternalAssetCatalogComponent): wherever RunMyJobs raised it (an API call, "
                               f"a RedwoodScript, an operator, another system), report a materialization instead: POST /report_asset_materialization/{k} on "
                               "the Dagster webserver. The assets waiting for it carry the AutomationConditionApplicatorComponent rule "
                               f"{EVENT_PRESET} (definitions.py uses defs_with_automation_rules)"], {"asset": k, "deps": []}, ""))

    for tag, names in sorted(model.unparsed.items()):
        shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
        if tag in _FOLDER_OBJECTS:
            items.append(Item("unparsed_object", f"{tag} x{len(names)}: {shown}", "(none)", CONVERTED, [f"{len(names)} {tag} object(s): {_FOLDER_OBJECTS[tag]}"]))
            continue
        hint = _UNPARSED_HINTS.get(tag, "no reader exists for this object type; send a sample so the extractor can be extended against it (never guess the XML)")
        items.append(Item("unparsed_object", f"{tag} x{len(names)}: {shown}", "(none)", UNMAPPED,
                          [f"{len(names)} {tag} object(s) in the export were not read, so nothing was converted from them: {hint}"], caveat="stub"))

    for q in model.queues.values():
        lim = f"limit {q.max_concurrency}" if q.max_concurrency else "no limit declared"
        items.append(Item("queue", q.name, f"pool {slug(q.name)}", CONVERTED if q.max_concurrency else REVIEW,
                          [f"configure Dagster pool {slug(q.name)!r} with {lim}"],
                          {"pool": slug(q.name), "limit": q.max_concurrency}, "" if q.max_concurrency else "degraded"))

    header = ('import datetime  # noqa: F401\n\nimport dagster as dg\n\nfrom ...runtime import RmjSqlConnection, rmj_caveat, rmj_config, rmj_tolerated_failure_check, '
              'run_dbt_cloud, run_mail, run_python, run_shell, run_sql  # noqa: F401\n\n\n')
    if dbt_steps:
        workspace = {"account_id": "{{ env.DBT_CLOUD_ACCOUNT_ID }}", "project_id": "{{ env.DBT_CLOUD_PROJECT_ID }}",
                     "environment_id": "{{ env.DBT_CLOUD_ENVIRONMENT_ID }}", "token": "{{ env.DBT_CLOUD_TOKEN }}"}
        creds = ("set DBT_CLOUD_ACCOUNT_ID, DBT_CLOUD_PROJECT_ID, DBT_CLOUD_ENVIRONMENT_ID, DBT_CLOUD_TOKEN; the component lists the account's jobs from the "
                 "API when the project loads, so `validate` needs them too")
        with_models = set(dbt_model_jobs or ())
        cls = "EnrichedDbtCloudWorkspaceComponent"

        def ws_doc(ids: set[int], mirror: str, models: bool, settings: dict) -> str:
            """One workspace component for a set of jobs. Without `models` the project's per-model assets are switched off (select matches nothing),
            so each Cloud job is priced and shown as one asset; with it the per-model lineage, checks and events stay on."""
            attrs = {"workspace": workspace, "mirror_jobs": mirror, "job_selection_include": " ".join(f"id:{i}" for i in sorted(ids)),
                     "select": None if models else "tag:__never_exists__", **settings}
            doc = _component_doc(cls, attrs)
            post = [(k, sorted(v)) for k, v in sorted(dbt_mirrored.items()) if v and dbt_ids[k] in ids]
            if post:
                doc += "\npost_processing:\n  assets:\n" + "\n".join(
                    f"    - target: {json.dumps('key:' + k)}\n      attributes:\n        deps: {json.dumps(v)}" for k, v in post)
            return doc

        if dbt_mirrored:
            # The mirrored job asset is executable (materializing it triggers the Cloud job, polls, fails with the run URL), so it IS the chain step:
            # the steps before it are attached as deps with post_processing. Only these jobs are mirrored; unmapped ones keep a generated Python step.
            plans = [p for ps in dbt_plans.values() for p in ps]
            settings: dict = {}
            if len({p.pool for p in plans}) == 1 and plans[0].pool:
                settings["pool"] = plans[0].pool
            if len({p.retries or 0 for p in plans}) == 1 and plans[0].retries:
                settings.update(retry_policy_max_retries=plans[0].retries, retry_policy_delay_seconds=60, retry_policy_backoff="linear")
            ids = set(dbt_ids.values())
            docs["dbt_cloud"] = [ws_doc(g, "executable", models, settings) for g, models in ((ids - with_models, False), (ids & with_models, True)) if g]
            for it in items:                                   # gate 3 checks the mirrored asset's deps: the union over every step that uses it
                if it.expected.get("asset") in dbt_mirrored:
                    it.expected["deps"] = sorted(dbt_mirrored[it.expected["asset"]])
            items.append(Item("integration", "dbt Cloud jobs " + ", ".join(map(str, sorted(ids))), "defs/dbt_cloud/defs.yaml", REVIEW,
                              ["EnrichedDbtCloudWorkspaceComponent (mirror_jobs: executable) makes each job a materializable asset; " + creds
                               + (f". Per-model assets are on for job(s) {', '.join(map(str, sorted(ids & with_models)))} and off for the rest (one asset per job)"
                                  if ids & with_models else ". Per-model assets are off: each job is one asset (use --dbt-model-jobs to keep them for a job)")],
                              {}, "degraded"))
        else:
            # No job names (--dbt-jobs), so the asset key is unknown and the chain keeps its generated Python trigger steps. The component still
            # mirrors each referenced job as an asset and a launchable job, for the catalog.
            ids = set(dbt_steps)
            docs["dbt_cloud"] = [ws_doc(g, "both", models, {}) for g, models in ((ids - with_models, False), (ids & with_models, True)) if g]
            items.append(Item("integration", "dbt Cloud jobs " + ", ".join(map(str, sorted(ids))), "defs/dbt_cloud/defs.yaml", REVIEW,
                              ["EnrichedDbtCloudWorkspaceComponent (mirror_jobs: both) mirrors each job as an asset and a job; " + creds
                               + ". To run the jobs through the mirrored asset instead of generated Python steps, run `fetch-dbt-jobs` and convert with --dbt-jobs"],
                              {}, "degraded"))
    if bridge_jobs:
        docs.setdefault(comp_dir("rmj_bridge"), []).append(_component_doc("RunMyJobsIntegrationComponent", {
            "demo_mode": False, "endpoint": "{{ env.%s or 'SET_%s' }}" % (BRIDGE_ENV["endpoint"], BRIDGE_ENV["endpoint"]),
            "api_style": "inbound_rest", "api_key_env": BRIDGE_ENV["api_key"], "verify_ssl": True,
            "dry_run": DRY_RUN_EXPR, "group_name": "rmj_bridge", "jobs": [{k: v for k, v in j.items() if v not in (None, [], {})} for j in bridge_jobs]})
            + "\n  partition_type: null")            # unpartitioned assets (the component's default is daily); _component_doc drops None values
        items.append(Item("integration", "RunMyJobs bridge", f"defs/{comp_dir('rmj_bridge')}/defs.yaml", REVIEW,
                          [f"runmyjobs_integration (api_style inbound_rest, 0.10.232) submits {len(bridge_jobs)} definition(s) RunMyJobs keeps running: "
                           + ", ".join(sorted({j['job_definition'] for j in bridge_jobs}))
                           + f". Set {BRIDGE_ENV['endpoint']} (the tenant's base URL, the paths /rest/v1/Job/<definition>/submit and /rest/v1/Job/<id> are appended) "
                           f"and {BRIDGE_ENV['api_key']} (an Inbound REST API key, sent as X-API-KEY); TLS is verified. The status path is the component's reading "
                           "of the Inbound REST extension, not confirmed against a tenant: check it on the tenant's Swagger page (override with status_path). "
                           "Not run against a real RunMyJobs by anyone yet"], {}, "degraded"))
    alldocs = "\n".join(d for ds in docs.values() for d in ds)
    res_docs = []
    if "SapJobTriggerAssetComponent" in alldocs or '"type": "sap_job"' in alldocs:
        res_docs.append(_component_doc("SapRFCResourceComponent", {"resource_key": "sap_rfc", "ashost": "{{ env.SAP_HOST or 'SET_SAP_HOST' }}",
                        "sysnr": "{{ env.SAP_SYSNR or 'SET_SAP_SYSNR' }}", "client": "{{ env.SAP_CLIENT or 'SET_SAP_CLIENT' }}",
                        "user": "{{ env.SAP_USER or 'SET_SAP_USER' }}", "passwd_env_var": "SAP_PASSWORD"}))
        items.append(Item("integration", "SAP connection", f"defs/{comp_dir('integrations')}/defs.yaml", REVIEW,
                          ["SapRFCResourceComponent reads SAP_HOST, SAP_SYSNR, SAP_CLIENT, SAP_USER and the password from SAP_PASSWORD; needs the SAP NetWeaver RFC SDK and pyrfc on the code location; "
                           "use mshost/sysid/group for a load-balanced system (a placeholder SET_* value loads but fails at run time)"], {}, "degraded"))
    if "DbtCloudTriggerJobComponent" in alldocs:
        res_docs.append(_component_doc("DbtCloudResourceComponent", {"resource_key": "dbt_cloud_resource", "auth_token_env_var": "DBT_CLOUD_TOKEN",
                                                                  "account_id": "{{ env.DBT_CLOUD_ACCOUNT_ID }}",
                                                                  "dbt_cloud_host": "{{ env.DBT_CLOUD_HOST or 'https://cloud.getdbt.com/' }}"}))
        items.append(Item("integration", "dbt Cloud connection", "defs/integrations/defs.yaml", REVIEW,
                          ["DbtCloudResourceComponent reads the account from DBT_CLOUD_ACCOUNT_ID when the project loads (an integer; unset fails the load) and the token from DBT_CLOUD_TOKEN lazily, when a call is made (0.10.209: an unset token no longer fails the load); "
                           "the host is DBT_CLOUD_HOST (default https://cloud.getdbt.com/; set it for a dbt Cloud cell, regional or single-tenant host, as the generated Python step did)"], {}, "degraded"))
    if "EmailSendAssetComponent" in alldocs:
        res_docs.append(_component_doc("SMTPResourceComponent", {"resource_key": "smtp_resource", "host": "{{ env.SMTP_HOST or 'SET_SMTP_HOST' }}", "username": "{{ env.SMTP_USER or 'SET_SMTP_USER' }}",
                        "password_env_var": "SMTP_PASSWORD"}))
        items.append(Item("integration", "SMTP connection", f"defs/{comp_dir('integrations')}/defs.yaml", REVIEW,
                          ["SMTPResourceComponent reads SMTP_HOST, SMTP_USER and the password from SMTP_PASSWORD; attachments (JobFile) are not sent"], {}, "degraded"))
    if res_docs:
        docs[comp_dir("integrations")] = res_docs
    for group_dir, assets in sorted(tolerant.items()):      # generated Python only: a registry component declares its own check (failure_check: warn)
        for a in dict.fromkeys(assets):
            module(group_dir, f"rmj_check_{_py_name(a)} = rmj_tolerated_failure_check({_literal(a)})\n", fb=comp)
    with_py = set(fb_mods if comp else mods)
    for group_dir, ds in docs.items():
        files[_yaml_path(group_dir, group_dir in with_py or not comp)] = "\n---\n".join(ds) + "\n"
    for group_dir, bs in (fb_mods if comp else mods).items():      # one module per chain (or application), next to its components/ folder
        files[f"defs/{group_dir}/{group_dir}{'_steps' if comp else ''}.py"] = header + "\n\n".join(bs)
        files[f"defs/{group_dir}/__init__.py"] = ""          # a package, for the module's relative import of the runtime
    conns = sorted({m for bs in (fb_mods if comp else mods).values() for b in bs for m in re.findall(r"\b(rmj_conn_\w+): RmjSqlConnection", b)})
    if conns:             # generated SQL steps take their database as a resource: one per connection, its URL read from the env var at run time
        files["defs/rmj_connections.py"] = ("import dagster as dg\n\nfrom ..runtime import RmjSqlConnection\n\n"
                                            "# Each SQL step's database: set the env var to a SQLAlchemy URL (read at run time; dg.EnvVar keeps it out of run config).\n"
                                            "defs = dg.Definitions(resources={\n"
                                            + "".join(f"    {c!r}: RmjSqlConnection(url=dg.EnvVar({c.upper()!r})),\n" for c in conns) + "})\n")
    if not comp:          # python output: the modules, plus the registry components written for what generated Python would lose (see emit)
        return Result(code=header + "\n\n".join(blocks), items=items, pools=pools, files=files, questions=chain_questions(model),
                      coverage={k: coverage_of(v) for k, v in cov.items()})
    code = header + "\n\n".join(fallback) if fallback else ""
    return Result(code=code, items=items, pools=pools, output="components", files=files, questions=chain_questions(model), coverage={k: coverage_of(v) for k, v in cov.items()})


_SHARED_DIRS = ("integrations", "dbt_cloud", EVENT_PREFIX, EVENT_PREFIX + "_automation")   # project-wide component folders, not a pipeline


def _yaml_path(group_dir: str, beside_python: bool) -> str:
    """Each pipeline (a chain, or the standalone processes of an application) gets its own folder, defs/<group>/. Its registry components are
    defs/<group>/defs.yaml, or defs/<group>/components/defs.yaml when the folder also holds generated Python (python output: defs/<group>/<group>.py;
    components output: <group>_steps.py for what has no component form), since a folder holding a defs.yaml is loaded as that component alone.
    Project-wide components (connections, dbt Cloud, events) stay in defs/<name>/defs.yaml."""
    return f"defs/{group_dir}/components/defs.yaml" if beside_python and group_dir not in _SHARED_DIRS else f"defs/{group_dir}/defs.yaml"


def write_project(result: Result, out_dir: Path, pkg: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    comp = result.output == "components"
    registry = comp or any("dagster_community_components." in v for v in result.files.values())   # python output with an SAP job, window, file event or end date
    holidays = any("holiday_calendar" in v for v in result.files.values())     # a named holiday calendar needs the optional `holidays` package (checked at load)
    deps = '"dagster>=1.11", "sqlalchemy>=2"' + (f', "dagster-community-components>={MIN_REGISTRY}"' if registry else "") + (', "holidays"' if holidays else "") + (', "dagster-dbt"' if ("defs/dbt_cloud/defs.yaml" in result.files or any("DbtCloudTriggerJobComponent" in v for v in result.files.values())) else "")
    root = out_dir / "src" / pkg
    (root / "defs").mkdir(parents=True, exist_ok=True)
    (out_dir / "pyproject.toml").write_text(textwrap.dedent(f'''\
        [project]
        name = "{pkg}"
        version = "0.1.0"
        requires-python = ">=3.10"
        dependencies = [{deps}]

        [dependency-groups]
        dev = ["dagster-webserver", "dagster-dg-cli"]

        [build-system]
        requires = ["hatchling"]
        build-backend = "hatchling.build"

        [tool.hatch.build.targets.wheel]
        packages = ["src/{pkg}"]

        [tool.dg]
        directory_type = "project"

        [tool.dg.project]
        root_module = "{pkg}"
        '''), encoding="utf-8")
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "defs" / "__init__.py").write_text("", encoding="utf-8")
    (root / "runtime.py").write_text(RUNTIME_SOURCE, encoding="utf-8")
    rules = any("AutomationConditionApplicatorComponent" in v for v in result.files.values())
    (root / "definitions.py").write_text(textwrap.dedent('''\
        from dagster import definitions
        from dagster_community_components import defs_with_automation_rules


        @definitions
        def defs():
            # loads defs/ and applies the AutomationConditionApplicatorComponent rules (the RunMyJobs event waits)
            return defs_with_automation_rules(__file__)
        ''' if rules else '''\
        from pathlib import Path

        from dagster import definitions, load_from_defs_folder


        @definitions
        def defs():
            return load_from_defs_folder(path_within_project=Path(__file__).parent)
        '''), encoding="utf-8")
    for rel, content in result.files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (out_dir / "MIGRATION.md").write_text(render_report(result), encoding="utf-8")


def render_report(result: Result) -> str:
    counts = {CONVERTED: 0, REVIEW: 0, UNMAPPED: 0}
    for i in result.items:
        counts[i.status] += 1
    total = sum(counts.values())
    total = sum(counts.values())
    rate = 100 * counts[CONVERTED] / total if total else 100
    stubs = sum(1 for i in result.items if i.caveat == "stub")
    degraded = sum(1 for i in result.items if i.caveat == "degraded")
    lines = [
        "# Migration report", "",
        f"{total} source objects: **{counts[CONVERTED]} converted**, **{counts[REVIEW]} need review**, "
        f"**{counts[UNMAPPED]} unmapped** ({rate:.0f}% converted without review).", "",
        f"Caveats: **{stubs} stub(s)** (the asset exists in the right place and fails with `RMJ-CAVEAT: <reason>` until it is ported) and "
        f"**{degraded} converted with a known difference** (listed in the Notes column). Nothing is silently dropped.", "",
        "Converted means the generated code loads and encodes the same structure. It does not mean behavior was verified "
        "against RunMyJobs; run both in parallel before cutover.", "",
        "| Kind | Source | Dagster artifact | Status | Notes |", "|---|---|---|---|---|",
    ]
    order = {UNMAPPED: 0, REVIEW: 1, CONVERTED: 2}
    for i in sorted(result.items, key=lambda x: (order[x.status], x.kind, x.source)):
        lines.append(f"| {i.kind} | {i.source} | {i.artifact} | {i.status} | {'; '.join(i.notes).replace('|', '/')} |")
    if result.pools:
        lines += ["", "## Pools (RunMyJobs queues)", ""]
        for p, lim in result.pools.items():
            lines.append(f"- `{p}`: {'limit ' + str(lim) if lim else 'no limit declared'}")
        limited = {p: lim for p, lim in result.pools.items() if lim}
        lines += ["", "A pool's limit caps the steps running at once across all runs (the default granularity is `op`). "
                  "Pools have no limit until one is set. Apply the limits to the deployment:", "", "```bash"]
        lines += [f"dagster instance concurrency set {p} {lim}" for p, lim in limited.items()] or ["# no queue declared a limit"]
        lines += ["```", "", "Or in `dagster.yaml` (open source) / your deployment's concurrency settings, and enable run monitoring so a cancelled "
                  "or failed run releases its slots (without it a pool can deadlock):", "", "```yaml", "run_monitoring:",
                  "  enabled: true", "  free_slots_after_run_end_seconds: 300", "```"]
    lines += render_questions(result.questions)
    return "\n".join(lines) + "\n"
