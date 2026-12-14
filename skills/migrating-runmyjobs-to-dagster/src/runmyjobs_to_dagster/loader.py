"""Load the intermediate YAML model, validating references."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

import re

from .model import PARTITION_TYPES, RUN_WINDOW_RE, check_holiday_calendar, is_calendar_rule, Call, FileEvent, Chain, Model, Param, ProcessDef, Queue, Schedule, Step


class ModelError(ValueError):
    pass


def _params(raw: list[dict[str, Any]] | None) -> list[Param]:
    return [Param(**p) for p in raw or []]


def load_model(path: str | Path) -> Model:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig")) or {}
    m = Model()

    for q in data.get("queues", []):
        m.queues[q["name"]] = Queue(**q)

    for p in data.get("process_definitions", []):
        p = dict(p)
        p["parameters"] = _params(p.get("parameters"))
        for k in _DATE_LISTS:
            p[k] = [str(d) for d in p.get(k) or []]                     # YAML reads 2026-12-25 as a date
        m.processes[p["name"]] = ProcessDef(**p)

    for c in data.get("chains", []):
        steps = []
        for s in c.get("steps", []):
            calls = [Call(**call) for call in s.get("calls", [])]
            steps.append(Step(
                name=s["name"], calls=calls,
                precondition=s.get("precondition"),
                status_handlers=s.get("status_handlers", []),
            ))
        m.chains[c["name"]] = Chain(
            name=c["name"], application=c.get("application", ""),
            description=c.get("description", ""), steps=steps,
            precondition=c.get("precondition"), run_window=c.get("run_window", ""),
            **{k: [str(d) for d in c.get(k) or []] for k in _DATE_LISTS}, run_window_holiday_calendar=str(c.get("run_window_holiday_calendar") or ""),
            parameters=_params(c.get("parameters")),
            inline=bool(c.get("inline", False)), notes=list(c.get("notes") or []), wait_events=list(c.get("wait_events") or []),
            partitions=dict(c.get("partitions") or {}), raise_events=list(c.get("raise_events") or []),
            owners=list(c.get("owners") or []), on_window_closed=str(c.get("on_window_closed") or ""),
        )

    for s in data.get("schedules", []):
        s = dict(s)
        s["holidays"] = [str(d) for d in s.get("holidays") or []]
        m.schedules.append(Schedule(**s))

    m.unparsed = {str(k): [str(x) for x in (v or [])] for k, v in (data.get("unparsed_objects") or {}).items()}
    m.events = {str(k): str(v or "") for k, v in (data.get("events") or {}).items()}
    m.tables = {str(k): [{str(a): str(b) for a, b in (r or {}).items()} for r in (v or [])] for k, v in (data.get("tables") or {}).items()}
    for fe in data.get("file_events", []):
        try:
            m.file_events.append(FileEvent(**fe))
        except TypeError as e:
            raise ModelError(f"file event {fe.get('name', fe)!r}: {e}") from e

    _validate(m)
    return m


_DATE_LISTS = ("run_window_exclude_dates", "run_window_only_on", "run_window_holidays")


def _validate(m: Model) -> None:
    errors: list[str] = []
    for c in m.chains.values():
        for s in c.steps:
            pass            # a call to a definition that is not in the export is not an error here: convert makes it a loud stub (or a no-op for a built-in)
    for o in list(m.chains.values()) + list(m.processes.values()):
        for w in o.owners:
            if not isinstance(w, str) or not ("@" in w or w.startswith("team:")):
                errors.append(f"{o.name!r}: owners entries are 'team:<name>' or an email address, got {w!r}")
        for r in o.raise_events:
            if not isinstance(r, dict) or not r.get("event"):
                errors.append(f"{o.name!r}: raise_events entries need an event name, got {r!r}")
    for c in m.chains.values():
        pt = c.partitions
        if pt and pt.get("type") == "static":
            vals = pt.get("values")
            if not isinstance(vals, list) or not vals or len(set(map(str, vals))) != len(vals):
                errors.append(f"chain {c.name!r}: static partitions need a non-empty list of distinct values, got {vals!r}")
        elif pt and (pt.get("type") not in PARTITION_TYPES or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(pt.get("start", "")))):
            errors.append(f"chain {c.name!r}: partitions needs type ({', '.join(PARTITION_TYPES)}) and start (YYYY-MM-DD), got {pt}")
    for owner, w in [(f"process {p.name!r}", p.run_window) for p in m.processes.values()] + [(f"chain {c.name!r}", c.run_window) for c in m.chains.values()]:
        if w and not re.match(RUN_WINDOW_RE, w):
            errors.append(f"{owner}: run_window {w!r} must look like '22:00-23:59 America/New_York mon,tue' (a RunMyJobs time window by name is not supported: write out its hours and days, put its calendar rules in run_window_only_on / run_window_exclude_dates and its holidays in run_window_holidays or run_window_holiday_calendar)")
    owners = [(f"process {p.name!r}", p) for p in m.processes.values()] + [(f"chain {c.name!r}", c) for c in m.chains.values()]
    for owner, o in owners:
        if o.on_window_closed not in ("", "continue", "skip_downstream"):
            errors.append(f"{owner}: on_window_closed is 'continue' or 'skip_downstream', got {o.on_window_closed!r}")
        for key in ("run_window_exclude_dates", "run_window_only_on"):
            bad = [d for d in getattr(o, key) if not is_calendar_rule(d)]
            if bad:
                errors.append(f"{owner}: {key} entries must be ISO dates YYYY-MM-DD or calendar rules (month_end, month_start, first_business_day, last_business_day, business_day, "
                              f"holiday, weekend, a weekday name, day_of_month:N), got {bad}. A RunMyJobs TimeWindow by name is not supported: write out its rule or dates")
            if getattr(o, key) and not o.run_window:
                errors.append(f"{owner}: {key} needs a run_window (use '00:00-24:00 <tz>' for a whole-day calendar, so dates are judged in that zone)")
        bad = [d for d in o.run_window_holidays if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)]
        if bad:
            errors.append(f"{owner}: run_window_holidays entries must be ISO dates YYYY-MM-DD, got {bad}")
        if o.run_window_holiday_calendar and (why := check_holiday_calendar(o.run_window_holiday_calendar)):
            errors.append(f"{owner}: run_window_holiday_calendar {why}")
        uses = [str(d).lower() for d in o.run_window_exclude_dates + o.run_window_only_on]
        if "holiday" in uses and not (o.run_window_holidays or o.run_window_holiday_calendar):
            errors.append(f"{owner}: the 'holiday' rule needs run_window_holidays or run_window_holiday_calendar")
    for s in m.schedules:
        bad = [d for d in s.holidays if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)]
        if bad:
            errors.append(f"schedule {s.name!r}: holidays entries must be ISO dates YYYY-MM-DD, got {bad}")
        if s.holiday_calendar and (why := check_holiday_calendar(s.holiday_calendar)):
            errors.append(f"schedule {s.name!r}: holiday_calendar {why}")
    for p in m.processes.values():
        if any((not isinstance(c, int)) or c < 0 or c > 255 for c in p.success_exit_codes):
            errors.append(f"process {p.name!r}: success_exit_codes must be integers 0-255")
    names = set()
    for fe in m.file_events:
        if fe.target not in m.processes and fe.target not in m.chains:
            errors.append(f"file event {fe.name!r}: unknown target {fe.target!r}")
        if not fe.directory:
            errors.append(f"file event {fe.name!r}: directory is required")
        if fe.name in names:
            errors.append(f"file event {fe.name!r}: duplicate name")
        names.add(fe.name)
        for f_ in ("poll_seconds", "min_size_bytes", "min_age_seconds"):
            v = getattr(fe, f_)
            if v is not None and (not isinstance(v, int) or v < 0):
                errors.append(f"file event {fe.name!r}: {f_} must be a non-negative integer")
    for s in m.schedules:
        if s.target not in m.processes and s.target not in m.chains:
            errors.append(f"schedule {s.name!r}: unknown target {s.target!r}")
    if errors:
        raise ModelError("\n".join(errors))
