"""Normalized intermediate model of a RunMyJobs installation.

Everything downstream (mapper, emitter, report) works on this model, never on
raw export files. Extractors (CAR/XML, REST API, hand-written YAML) all produce it.
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Param:
    name: str
    direction: str = "in"          # in | out | in_out
    type: str = "string"
    default: Any = None
    mandatory: bool = False


@dataclass
class ProcessDef:
    name: str
    type: str = "os"               # os | python | sql | mail | redwoodscript | perl | csh | ksh | powershell | cmd | jdbc | sqlplus | sap | other
    application: str = ""
    description: str = ""
    command: str = ""              # shell command / SQL text / RedwoodScript source
    parameters: list[Param] = field(default_factory=list)
    queue: str = ""
    run_as: str = ""
    max_starts: int = 1            # how many times it may run in all, first run included; retries = max_starts - 1. A definition's RestartCount leaves the
                                   # first run out (3 = four runs), so the extractor writes RestartCount + 1, and only when the export has a restart action
    retry_delay_seconds: int | None = None   # the wait before a restart
    timeout_seconds: int | None = None
    time_zone: str = ""
    connection: str = ""           # logical DB connection name for SQL steps
    outputs: list[str] = field(default_factory=list)  # data the process produces (tables, files)
    extraction_notes: list[str] = field(default_factory=list)  # attributes seen by an extractor but not converted
    success_exit_codes: list[int] = field(default_factory=list)  # extra exit codes counted as success (RunMyJobs return-code mapping to Completed)
    run_window: str = ""           # "HH:MM-HH:MM tz [day,day]": outside it the run is skipped (what a PRECONDITION does; a window set on a definition or queue makes the job wait)
    run_window_exclude_dates: list[str] = field(default_factory=list)   # ISO dates (YYYY-MM-DD) or a calendar rule (see is_calendar_rule) on which the window is closed; needs run_window
    run_window_only_on: list[str] = field(default_factory=list)   # the window opens only on dates matching one entry (ISO date or calendar rule); needs run_window
    run_window_holidays: list[str] = field(default_factory=list)  # ISO dates that are not business days (business_day / first_business_day / last_business_day skip them)
    run_window_holiday_calendar: str = ""                          # a holiday calendar by code ("US", "DE-BY", "NYSE"): the `holidays` package on the code location
    fail_on_output_pattern: str = ""                               # regex: a match in the output fails the step even on exit 0 (a RunMyJobs JobFileSearch that sets Error)
    wait_events: list[dict[str, Any]] = field(default_factory=list)   # [{"event", "clears", "auto_submit"}]: the definition waits for the event before it starts
    raise_events: list[dict[str, Any]] = field(default_factory=list)  # [{"event", "on": "Completed"}]: the definition raises the event when it ends so
    owners: list[str] = field(default_factory=list)   # hand-written asset owners ('team:x' or an email): not in a CAR export
    on_window_closed: str = ""     # hand-written: skip_downstream makes a closed run_window skip the steps after it (default continue, as in RunMyJobs)
    report_query: str = ""         # type report: the query of the RunMyJobs Report object it renders (from the export's Report object)


@dataclass
class Call:
    name: str
    process: str
    params: dict[str, Any] = field(default_factory=dict)          # parameter -> literal value set on the call
    param_refs: dict[str, str] = field(default_factory=dict)      # parameter -> the CALLER's parameter it takes its value from
    wait_events: list[dict[str, Any]] = field(default_factory=list)   # [{"event": name, "clears": bool}]: the call waits for the event
    precondition: dict[str, Any] | None = None                    # {time_window, status (IsOpen/IsClosed), time_zone, expression}: the call runs only if it holds
    output_refs: dict[str, dict[str, str]] = field(default_factory=dict)   # parameter -> {"process", "param"}: the Out parameter of an earlier call of this chain
    ignore_status: bool = False    # IgnoreStatus: the step waits for the call, but its failure does not count
    step_waits: bool = True        # StepWaitingOnJob: false = the next steps neither wait for the call nor count its status
    start_time: str = ""           # scheduling parameter StartTime: "+HH:MM" after the chain's start, or "HH:MM" (not before that time of day)


@dataclass
class Step:
    name: str
    calls: list[Call] = field(default_factory=list)
    precondition: dict[str, Any] | None = None       # {time_window: ..., expression: ...}
    status_handlers: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Chain:
    name: str
    application: str = ""
    description: str = ""
    steps: list[Step] = field(default_factory=list)
    precondition: dict[str, Any] | None = None
    parameters: list[Param] = field(default_factory=list)
    inline: bool = False           # defined inside a call of another chain (a System_Internal_Chain wrapper): it only runs as part of that chain
    notes: list[str] = field(default_factory=list)   # attributes of the chain the extractor saw but did not convert
    run_window: str = ""            # "HH:MM-HH:MM tz [day,day]", from a time window the extractor could resolve or the hand-written model
    run_window_exclude_dates: list[str] = field(default_factory=list)
    run_window_only_on: list[str] = field(default_factory=list)
    run_window_holidays: list[str] = field(default_factory=list)
    run_window_holiday_calendar: str = ""
    wait_events: list[dict[str, Any]] = field(default_factory=list)   # [{"event", "clears", "auto_submit"}]: the chain waits for the event before it starts
    raise_events: list[dict[str, Any]] = field(default_factory=list)  # [{"event", "on": "Completed"}]: the chain raises the event when it ends so
    owners: list[str] = field(default_factory=list)   # hand-written owners of the chain's assets ('team:x' or an email); a process's own owners win
    on_window_closed: str = ""      # hand-written: skip_downstream makes a closed run_window skip the pipelines after it (default continue)
    # Hand-written, opt-in: run-date partitions for the chain's assets, {"type": daily|hourly|weekly|monthly, "start": "2024-01-01",
    # "timezone": "Europe/Paris", "end_offset": 0, "param": "P_RUN_DATE"}. "param" names the chain parameter that carried the run date in
    # RunMyJobs: it becomes the run's partition key. No export carries this (RunMyJobs has no partitions); see reference/mapping.md.
    partitions: dict[str, Any] = field(default_factory=dict)


@dataclass
class Schedule:
    """A submit frame (recurrence) attached to a process or chain."""
    name: str
    target: str                    # process or chain name
    elements: list[dict[str, Any]] = field(default_factory=list)
    time_zone: str = "UTC"
    end: str = ""
    holidays: list[str] = field(default_factory=list)      # ISO dates the business-day rules of the frame skip (cron_schedule `holidays`)
    holiday_calendar: str = ""                              # or a calendar code ("US", "DE-BY", "NYSE"): cron_schedule `holiday_calendar`


@dataclass
class Queue:
    name: str
    max_concurrency: int | None = None
    process_server: str = ""


@dataclass
class FileEvent:
    """A RunMyJobs file event: start `target` (a chain or process) when a file arrives."""
    name: str
    target: str
    directory: str
    pattern: str = "*"             # glob on the file name
    poll_seconds: int = 30
    min_size_bytes: int | None = None
    min_age_seconds: int | None = None   # the file must not have been modified for this long
    stable: bool = False           # the "file in use" check: skip a file whose size changed since the last poll
    recursive: bool = False
    one_run_per_poll: bool = False  # one run per poll that found files (a target that processes the whole folder), not one per file


@dataclass
class Model:
    processes: dict[str, ProcessDef] = field(default_factory=dict)
    chains: dict[str, Chain] = field(default_factory=dict)
    schedules: list[Schedule] = field(default_factory=list)
    queues: dict[str, Queue] = field(default_factory=dict)
    file_events: list[FileEvent] = field(default_factory=list)
    events: dict[str, str] = field(default_factory=dict)         # RunMyJobs event definitions in the export: name -> description
    unparsed: dict[str, list[str]] = field(default_factory=dict)  # object types present in the export that no extractor reads: type -> object names (each becomes a manifest unit)
    tables: dict[str, list[dict[str, str]]] = field(default_factory=dict)   # RunMyJobs Table objects: name -> rows ({"key": ..., <column>: value})


NAMED_EXCLUDE_RULES = frozenset({"last_business_day", "first_business_day", "month_end", "month_start", "weekend"})   # the registry components' recurring rules (0.10.210)
# 0.10.227 (templates PR #143): run_window_only_on and run_window_exclude_dates both take these plus business_day, holiday, a weekday name and
# day_of_month:N (1..31, or -1..-31 counted from the month end).
_WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
CALENDAR_RULES = NAMED_EXCLUDE_RULES | {"business_day", "holiday"} | set(_WEEKDAY_NAMES)
HOLIDAY_CALENDAR_RE = r"^[A-Za-z]{2,4}(-[A-Za-z0-9]{1,6})?$"     # an ISO country code with an optional subdivision, or a market code (NYSE)


def is_calendar_rule(entry) -> bool:
    """True for an entry the registry components accept in run_window_only_on / run_window_exclude_dates (0.10.227): an ISO date or a rule."""
    import re
    s = str(entry).strip().lower()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) or s in CALENDAR_RULES:
        return True
    m = re.fullmatch(r"day_of_month:(-?\d+)", s)
    return bool(m) and 1 <= abs(int(m.group(1))) <= 31


def check_holiday_calendar(name: str) -> str | None:
    """None when the code is usable, else why not. With the `holidays` package installed the code is looked up there (as the registry does at load);
    without it only its shape is checked."""
    import re
    if not re.fullmatch(HOLIDAY_CALENDAR_RE, name or ""):
        return f"{name!r} is not a country code with an optional subdivision (US, DE-BY) or a market code (NYSE)"
    try:
        import holidays as _h
    except ImportError:
        return None
    code, _, sub = name.upper().partition("-")
    if code in _h.list_supported_financial():
        return None if not sub else f"{name!r}: a market calendar takes no subdivision"
    countries = _h.list_supported_countries()
    if code not in countries:
        return f"{name!r}: unknown country or market code {code!r}"
    if sub and sub not in [str(x).upper() for x in countries[code]]:
        return f"{name!r}: unknown subdivision {sub!r} for {code}"
    return None
PARTITION_TYPES = ("daily", "hourly", "weekly", "monthly")     # Chain.partitions "type": the registry components' time-based partition_type values
# plus "static" with "values" (a list of keys): what a loop over the rows of a RunMyJobs Table becomes (see extract_car._loops)

RUN_WINDOW_RE = r"^\d{1,2}:\d{2}-\d{1,2}:\d{2}( [A-Za-z_]+/[A-Za-z_]+| UTC)?( (mon|tue|wed|thu|fri|sat|sun)(,(mon|tue|wed|thu|fri|sat|sun))*)?$"


def parse_return_codes(value) -> list[int] | None:
    """Exit codes from a return-code mapping: 3, "0,3", "0-3", [0, 3]. None when the text is not in a shape we know (the caller keeps a note).
    Zero is dropped (always success). Unverified against a real export."""
    import re
    if value is None or value == "":
        return []
    parts = value if isinstance(value, (list, tuple)) else re.split(r"[,\s;]+", str(value).strip())
    codes: list[int] = []
    for p in parts:
        p = str(p).strip()
        if not p:
            continue
        if re.fullmatch(r"-?\d+", p):
            codes.append(int(p))
        elif re.fullmatch(r"\d+\s*-\s*\d+", p):
            lo, hi = (int(x) for x in re.split(r"\s*-\s*", p))
            if hi - lo > 255:
                return None
            codes.extend(range(lo, hi + 1))
        else:
            return None
    return sorted(set(c for c in codes if c != 0))
