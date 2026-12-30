"""Extract a Model from a RunMyJobs CAR export (a directory or a .car zip).

Verified against a real JobDefinition XML sample (build 2023.2): element names for process
definitions, parameters, queue, type and script source.

Chains, queues, submit frames and job groups are parsed from the field names in Redwood's
published data model reference (2025.4), NOT from real export samples: element nesting and
enum encodings (name vs one-letter code) are assumed and every such object is reported in the
warnings as "unverified shape". Tests cover synthetic XML only. A submit frame does not name
its target; the binding lives on a JobGroup (JobDefinition + SubmitFrame + EndDate), so a
frame without a JobGroup is reported, not guessed.
"""

import re
import zipfile
from collections import Counter
from pathlib import Path
from typing import Iterator

from defusedxml import ElementTree as ET  # CAR files come from customers: no entity expansion

from .model import Call, Chain, Model, Param, ProcessDef, Queue, Schedule, Step, parse_return_codes

# Job definition type (last segment of the type path) -> model type.
_TYPE_MAP = {"redwoodscript": "redwoodscript", "shell": "os", "sh": "os", "ksh": "ksh", "bash": "os", "python": "python",
             "ps1": "powershell", "powershell": "powershell", "pwsh": "powershell", "perl": "perl", "csh": "csh", "tcsh": "csh",
             "cmd": "cmd", "bat": "cmd", "jdbc": "jdbc", "sqlplus": "sqlplus"}   # PS1, PERL, CSH, CMD, JDBC, SQLPLUS: Redwood type names, no real export sample yet
_DIRECTION = {"in": "in", "out": "out", "inout": "in_out", "in_out": "in_out"}


def _iter_xml(path: Path) -> Iterator[tuple[str, bytes]]:
    if path.is_dir():
        for p in sorted(path.rglob("*.xml")):
            yield str(p.relative_to(path)), p.read_bytes()
    else:
        with zipfile.ZipFile(path) as z:
            for name in sorted(z.namelist()):
                if name.endswith(".xml"):
                    yield name, z.read(name)


def _text(el, tag: str) -> str:
    child = el.find(tag)
    if child is None:
        return ""
    return " ".join("".join(child.itertext()).split())


def _raw(el, tag: str) -> str:
    child = el.find(tag)
    return "" if child is None else (child.text or "")


def _path_name(el, tag: str) -> str:
    """Last segment of a reference like <DefaultQueue type="Queue" path="GLOBAL.System"/>."""
    child = el.find(tag)
    path = "" if child is None else child.get("path", "")
    return path.rsplit(".", 1)[-1] if path else ""


def _is_true(value: str) -> bool:
    return value.strip().lower() == "true"


def _param(el) -> Param:
    default = _raw(el, "DefaultExpression")
    return Param(
        name=_text(el, "Name"),
        direction=_DIRECTION.get(_text(el, "Direction").lower(), "in"),
        type=_text(el, "DataType") or "string",
        default=default if default != "" else None,
        mandatory=not _is_true(_text(el, "Nullable") or "true"),
    )


def _process(root, source: str) -> ProcessDef:
    type_name = _path_name(root, "JobDefinitionType")
    ptype = _TYPE_MAP.get(type_name.lower(), type_name.lower() or "other")
    script = root.find("Script")
    command = _raw(script, "Source").strip("\n") if script is not None else ""
    run_as = _text(script, "RunAsUser") if script is not None else ""

    notes: list[str] = []
    restart: dict = {}
    # Attributes that change behavior but have no converter mapping yet.
    codes: list[int] = []
    for tag, label in (("TimeWindow", "time window"), ("Resource", "resource lock"),
                       ("RestartCount", "restart count"), ("ReturncodeMapToCompleted", "return-code mapping"),
                       ("JobTimeZone", "time zone")):
        value = _text(root, tag) or _path_name(root, tag)       # TimeWindow, Resource and JobTimeZone are references: the name is in the path
        if value:
            if tag == "ReturncodeMapToCompleted":
                parsed = parse_return_codes(value)
                if parsed is not None:
                    codes = parsed
                    continue
            if tag == "TimeWindow":
                notes.append(f"time window {value!r} is set on the definition but not converted: RunMyJobs makes the job WAIT until the window opens (it does "
                             "not skip it, so run_window is the wrong form): move the schedule to the opening time, or put a wait_until_asset time_of_day in front")
                continue
            if tag == "RestartCount" and (_int(root, tag) or 0) > 0:
                acts = [h for h in root.findall("FinalStatusHandler") if _text(h, "Action").lower() in ("restart", "restartnoresubmit")
                        and _text(h, "Status").lower() in ("error", "e")]
                if acts:
                    starts = int(value) + 1                     # on a definition the count leaves the first run out
                    delay = _int(acts[0], "RestartDelayAmount")
                    restart = {"max_starts": starts, "retry_delay_seconds": 15 if delay is None else
                               delay * _UNIT_SECONDS.get(_UNITS.get(_text(acts[0], "RestartDelayUnits").lower(), "seconds"), 1)}
                    notes.append(f"restarts on Error: RestartCount {value} on a definition leaves the first run out, so up to {starts} runs "
                                 "(field names from Redwood's data model, not from a real export)")
                else:
                    notes.append(f"restart count {value!r} with no restart action in the export: it is only a limit, so nothing is retried; check the "
                                 "definition's Restart Behavior in RunMyJobs")
                continue
            notes.append(f"{label} {value!r} is set but not converted")
    waits = [{"event": ev, "clears": _is_true(_text(w, "ClearsEvent")), "auto_submit": _text(w, "AutoSubmit") or "Never"}
             for w in root.findall("JobDefinitionWaitEvent") if (ev := _path_name(w, "EventDefinition"))]
    if _is_true(_text(root, "HoldOnSubmit")):
        notes.append("held on submit; not converted")
    if _is_true(_text(root, "CriticalProcess")):
        notes.append("marked critical process; not converted")
    raises = _raises(root)
    for a in root.findall("JobDefinitionAction"):
        if _text(a, "Enabled").lower() != "false" and _raw(a, "Source").strip():
            notes.append(f"action {_text(a, 'Type') or _text(a, 'Name')!r} (RedwoodScript that runs around the job) is not converted: port it, or retire it")
    for lk in root.findall("JobDefinitionJobLock"):
        notes.append(f"lock {_path_name(lk, 'JobLock')!r} is held for the whole job; not converted: use a pool, or resource_gate when it counts more than 1")
    if root.find("JobChain") is not None or type_name.lower() in ("chain", "jobchain"):
        ptype = "chain"
        pass            # steps and calls are read by _chain
    for p in root.findall("JobDefinitionParameter"):
        if _text(p, "Direction").lower() != "out" and (_raw(p, "DefaultExpression").startswith("=") or "${" in _raw(p, "DefaultExpression")):
            notes.append(f"parameter {_text(p, 'Name')!r} default looks like an expression, not a literal")
    fail_pattern = _file_searches(root, notes) if ptype != "chain" else ""

    return ProcessDef(
        name=_text(root, "Name"),
        type=ptype,
        application=_path_name(root, "ParentApplication"),
        description=_text(root, "Description"),
        command=command,
        parameters=[_param(p) for p in root.findall("JobDefinitionParameter")],
        queue=_path_name(root, "DefaultQueue"),
        run_as=run_as,
        extraction_notes=notes + [f"source: {source}"], success_exit_codes=codes, fail_on_output_pattern=fail_pattern, wait_events=waits, raise_events=raises, **restart,
    )


def _raises(root) -> list[dict]:
    """[{"event", "on"}] from the events a definition or chain raises (JobDefinitionRaiseEvent: field names from Redwood's data model)."""
    return [{"event": ev, "on": _RAISE_STATUS.get((_text(r, "StatusToRaiseOn") or "Completed").lower(), _text(r, "StatusToRaiseOn"))}
            for r in root.findall("JobDefinitionRaiseEvent") if (ev := _path_name(r, "EventDefinition"))]


_OUTPUT_FILES = {"stdout.log", "stderr.log", "*.log", "*"}      # the job's own output: what fail_on_output_pattern searches


def _file_searches(root, notes: list[str]) -> str:
    """fail_on_output_pattern (registry 0.10.227) from the JobFileSearch entries of a process definition that set the status to Error when a pattern is
    found in the job's output, as one regex; the rest are named in `notes`. The XML shape is from a real export (on a chain there); its semantics
    (wildcard vs regex, line range) are read from the element names, not checked against a RunMyJobs run."""
    import re
    pats: list[str] = []
    for fs in root.findall("JobFileSearch"):
        name, pattern, status = _text(fs, "Filename"), _raw(fs, "SearchPattern"), _text(fs, "NewJobStatus")
        whole = name in _OUTPUT_FILES and status.lower() == "error" and not _is_true(_text(fs, "Reverse")) and pattern
        if not whole or (_text(fs, "BeginLine") or "1") != "1" or (_text(fs, "EndLine") or "-1") != "-1":
            notes.append(f"output file search (JobFileSearch) on {name!r} for {pattern!r} setting {status or '(no status)'} is set but not converted "
                         "(only a search of the job's own output, over every line, that sets Error maps to fail_on_output_pattern)")
            continue
        rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern) if _is_true(_text(fs, "WildCard")) else pattern
        if _is_true(_text(fs, "EntireLine")):
            rx = f"^{rx}$"
        pats.append(("(?i)" if _is_true(_text(fs, "IgnoreCase")) else "") + rx)
    if pats:
        notes.append("output file search (JobFileSearch) setting Error becomes fail_on_output_pattern (read from the export's fields; not compared with a RunMyJobs run)")
    if len(pats) > 1 and any(p_.startswith("(?i)") for p_ in pats):
        pats = [p_.removeprefix("(?i)") for p_ in pats]
        notes.append("the searches mix ignore-case settings; the combined pattern is case-sensitive")
    return "|".join(f"(?:{p_})" for p_ in pats) if len(pats) > 1 else (pats[0] if pats else "")


_UNITS = {"d": "days", "days": "days", "h": "hours", "hours": "hours", "m": "minutes", "minutes": "minutes",
          "s": "seconds", "seconds": "seconds", "o": "months", "months": "months", "y": "years", "years": "years"}
_RESTART = {"r": "restart_step", "reststep": "restart_step", "restartstep": "restart_step",
            "d": "restart_step", "restartstepdelayed": "restart_step"}
_OTHER_ACTIONS = {"markcompleted": "mark_completed", "raiseerror": "raise_error", "gotostep": "goto_step",   # seen in real exports
                  "continue": "continue", "requestrestart": "request_restart", "restartchain": "restart_chain"}   # from Redwood's documentation
_RAISE_STATUS = {"c": "Completed", "completed": "Completed"}
_UNIT_SECONDS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
_STATUS = {"e": "Error", "error": "Error", "k": "Killed", "killed": "Killed", "a": "Canceled", "canceled": "Canceled"}


def _int(el, tag: str) -> int | None:
    t = _text(el, tag)
    return int(t) if t.lstrip("-").isdigit() else None


def _attr_path(el, tag: str) -> str:
    child = el.find(tag)
    return "" if child is None else child.get("path", "")


def _ref(el, tag: str) -> str:
    return _path_name(el, tag)


def _precondition(el, tag: str) -> dict | None:
    pre = el.find(tag)
    if pre is None:
        return None
    d = {"time_window": _ref(pre, "TimeWindow"), "status": _text(pre, "TimeWindowStatus"), "time_zone": _ref(pre, "TimeZone"),
         "expression": _text(pre, "Expression")}
    d = {k: v for k, v in d.items() if v and not (k == "status" and v == "None" and not d["time_window"])}
    return d or None


def _chain(root, source: str, model: Model) -> tuple[Chain, list[str]]:
    """A chain definition. Steps and calls are read from DIRECT children only: a call can hold a whole inline definition (a
    System_Internal_Chain wrapper) whose own steps must not be mixed into this chain. Inline definitions are added to `model` as chains
    (flagged inline) or process definitions, and the call refers to them by name."""
    notes: list[str] = []
    jc = root.find("JobChain")
    chain = Chain(name=_text(root, "Name"), application=_path_name(root, "ParentApplication"),
                  description=_text(root, "Description"))
    chain.parameters = [_param(p) for p in root.findall("JobDefinitionParameter") if _text(p, "Direction").lower() != "out"]
    if root.find("JobFileSearch") is not None:
        notes.append("output file search (JobFileSearch) is set on the chain but not converted: it sets a job status when a pattern is found in the output")
    if jc is not None and _is_true(_text(jc, "RequestRestartByDefault")):
        notes.append("Easy Restart is on (RequestRestartByDefault): after a failure RunMyJobs waits for an operator to restart the step; here the run fails and a person "
                     "re-executes it from the failure (not applied automatically: add a failure alert, since somebody must be told)")
    seen: list[str] = []                                                # definitions called so far: where a reference parameter can come from
    steps = sorted(jc.findall("JobChainStep") if jc is not None else [], key=lambda s: _int(s, "SequenceNumber") or 0)
    for st in steps:
        calls = []
        for c in sorted(st.findall("JobChainCall"), key=lambda c: _int(c, "SequenceNumber") or 0):
            jd = c.find("JobDefinition")
            if jd is None:
                continue
            if jd.get("path"):
                proc = jd.get("path", "").rsplit(".", 1)[-1]
            else:                                                       # a definition embedded in the call
                inner = jd
                proc = _text(inner, "Name")
                if proc and proc not in model.chains and proc not in model.processes:
                    if inner.find("JobChain") is not None:
                        sub, sub_notes = _chain(inner, source, model)
                        sub.inline = True
                        model.chains[sub.name] = sub
                        notes.extend(f"inline chain {sub.name}: {n}" for n in sub_notes)
                    else:
                        model.processes[proc] = _process(inner, source)
            if not proc:
                continue
            label = _text(c, "Description") or f"{_text(st, 'Name')}_{len(calls) + 1}"
            call = Call(name=label.lower(), process=proc)
            for p in c.findall("JobChainCallInExpressionParameter"):         # a literal (or expression) set on the call
                local = _ref(p, "LocalJobDefinitionParameter")
                if local:
                    call.params[local] = "".join(p.find("Expression").itertext()) if p.find("Expression") is not None else ""
            for p in c.findall("JobChainCallInReferenceParameter"):          # taken from a parameter of the chain that holds the call
                local, src = _ref(p, "LocalJobDefinitionParameter"), _ref(p, "SourceJobDefinitionParameter")
                if local and src:
                    owner = (["", ""] + _attr_path(p, "SourceJobDefinitionParameter").split("."))[-2]       # <partition>.<definition>.<parameter>
                    if owner and owner != chain.name and owner in seen:         # an Out parameter of an earlier call, not a parameter of the chain
                        call.output_refs[local] = {"process": owner, "param": src}
                        if seen.count(owner) > 1:
                            notes.append(f"call {label!r} takes {local!r} from an earlier call of {owner!r}, which the chain calls {seen.count(owner)} times: the last one is used; check it")
                    else:
                        call.param_refs[local] = src
            for w in c.findall("JobChainCallWaitEvent"):
                ev = _ref(w, "EventDefinition")
                if ev:
                    call.wait_events.append({"event": ev, "clears": _is_true(_text(w, "ClearsEvent"))})
            call.precondition = _precondition(c, "JobChainCallPrecondition")
            call.ignore_status = _is_true(_text(c, "IgnoreStatus"))
            call.step_waits = _text(c, "StepWaitingOnJob").lower() != "false"
            for sp in c.findall("JobChainCallSchedulingParameter"):
                what, value = _text(sp, "Name"), _text(sp, "Expression")
                if not value:
                    continue
                if what == "StartTime" and re.fullmatch(r"\+?\d{1,2}:\d{2}(:\d{2})?", value):
                    call.start_time = value
                else:
                    notes.append(f"call {label!r}: scheduling parameter {what} = {value!r} is not converted")
            calls.append(call)
        seen.extend(c.process for c in calls)
        step = Step(name=_text(st, "Name") or f"step_{len(chain.steps) + 1}", calls=calls)
        step.precondition = _precondition(st, "JobChainStepPrecondition")
        for h in sorted(st.findall("JobChainStepStatusHandler"), key=lambda h: _int(h, "SequenceNumber") or 0):
            raw = _text(h, "Action")
            action = _RESTART.get(raw.lower())
            status = _STATUS.get(_text(h, "Status").lower(), _text(h, "Status"))
            if action:
                delay = (_int(st, "RestartDelayAmount") or 0) * _UNIT_SECONDS.get(_text(st, "RestartDelayUnits").lower(), 60)
                count = _int(st, "RestartCount")            # on a step the count includes the first run: 3 = two restarts
                step.status_handlers.append({"status": status, "action": action, "max": None if count is None else max(count - 1, 0),
                                             **({"delay_seconds": delay} if delay else {})})
            else:
                d = {"status": status, "action": _OTHER_ACTIONS.get(raw.lower(), raw.lower())}
                for k, v in (("message", _text(h, "Message")), ("return_code", _text(h, "ReturnCode")), ("goto_step", _ref(h, "GotoStepJobChainStep"))):
                    if v:
                        d[k] = v
                step.status_handlers.append(d)
        chain.steps.append(step)
    if jc is not None and _text(jc, "RestartCount"):
        notes.append("chain-level restart count is not converted")
    chain.notes = notes
    return chain, notes


def _frame_elements(frame) -> list[dict]:
    out = []
    for el in frame.iter("SubmitFrameElement"):
        unit = _UNITS.get(_text(el, "Unit").lower())
        every = _int(el, "EveryNumberOf") or 1
        start = _int(el, "StartTime")           # assumed: milliseconds since midnight (unverified)
        at = f"{start // 3600000:02d}:{start // 60000 % 60:02d}" if start is not None else None
        tw = _ref(el, "DuringTimeWindow")
        if unit == "days" and every == 1 and at:
            d = {"kind": "daily", "at": at}
        elif unit in ("minutes", "hours"):
            d = {"kind": "interval", "every": every, "unit": unit, **({"start": at} if at else {})}
        else:
            d = {"kind": "unsupported", "raw": f"unit={unit} every={every} start={at}"}
        if tw:
            d["time_window_unresolved"] = tw
        out.append(d)
    return out


def load_car(path: str | Path) -> tuple[Model, list[str]]:
    """Return (model, warnings). Warnings describe objects that were present but not converted."""
    model = Model()
    skipped: Counter[str] = Counter()
    unverified: Counter[str] = Counter()
    frames: dict[str, tuple] = {}
    groups: list[tuple] = []
    reports: dict[str, str] = {}
    for name, data in _iter_xml(Path(path)):
        if name.replace("\\", "/").startswith("META-INF/"):
            continue
        root = ET.fromstring(data)
        if root.tag == "JobDefinition":
            proc = _process(root, name)
            if proc.type == "chain":
                chain, _n = _chain(root, name, model)
                chain.notes += [n for n in proc.extraction_notes if not n.startswith(("source: ", "restarts on Error"))]      # TimeWindow, restart count, return codes on the chain itself
                chain.wait_events, chain.raise_events = proc.wait_events, proc.raise_events
                if proc.max_starts > 1:
                    chain.notes.append(f"the whole chain restarts on Error, up to {proc.max_starts} runs: not converted; put a retry on the job (tag dagster/max_retries: "
                                       f"{proc.max_starts - 1}, with run retries enabled on the instance)")
                model.chains[chain.name] = chain
                continue
            key = proc.name if proc.name not in model.processes else f"{_path_name(root, 'Partition') or 'X'}.{proc.name}"
            model.processes[key] = proc
        elif root.tag == "EventDefinition":
            model.events[_text(root, "Name")] = _text(root, "Description")
        elif root.tag == "Table":                     # key/value rows (shape from Redwood's public exports, tests/fixtures/redwood_public)
            rows: dict[str, dict[str, str]] = {}
            for tv in root.findall("TableValue"):
                rows.setdefault(_text(tv, "Key"), {"key": _text(tv, "Key")})[_text(tv, "ColumnName")] = _raw(tv, "ColumnValue")
            model.tables[_text(root, "Name")] = [rows[k] for k in sorted(rows, key=lambda k: (not k.isdigit(), int(k) if k.isdigit() else 0, k))]
        elif root.tag == "TableDefinition":
            pass                                      # the columns of a Table: the rows carry the column names, nothing else to convert
        elif root.tag == "Report":                    # the query a Report definition renders (attached to that definition below)
            reports[_path_name(root, "JobDefinition")] = _raw(root, "Query").strip()
        elif root.tag == "Queue":
            size = _int(root, "ExecutionSize")
            qn = _text(root, "Name")
            model.queues[qn] = Queue(name=qn, max_concurrency=size or None)
            unverified["Queue"] += 1
        elif root.tag == "SubmitFrame":
            zone = next((z for x in root.iter("SubmitFrameElement") if (z := _ref(x, "StartTimeZone"))), "") or _ref(root, "EndDateTimeZone")
            frames[_text(root, "Name")] = (_frame_elements(root), zone, _text(root, "EndDate"))
            unverified["SubmitFrame"] += 1
        elif root.tag == "JobGroup":
            groups.append((_ref(root, "JobDefinition"), _ref(root, "SubmitFrame"), _text(root, "Name")))
            unverified["JobGroup"] += 1
        else:
            skipped[root.tag] += 1
            model.unparsed.setdefault(root.tag, []).append(_text(root, "Name") or name)

    for proc in model.processes.values():
        if proc.queue and proc.queue not in model.queues:
            model.queues[proc.queue] = Queue(name=proc.queue)  # limits live in the Queue object, which is not parsed yet

    bound: set[str] = set()
    for target, frame, gname in groups:
        if frame in frames and target:
            els, tz, end = frames[frame]
            model.schedules.append(Schedule(name=gname or frame, target=target, elements=els, end=end, time_zone=tz))
            bound.add(frame)
    for jd, query in reports.items():
        if jd in model.processes:
            model.processes[jd].report_query = query
        else:
            model.unparsed.setdefault("Report", []).append(f"report of {jd} (its definition is not in the export)")
            skipped["Report"] += 1
    _loops(model, {s.target for s in model.schedules})
    warnings = [f"{n} {tag} object(s) not parsed (no verified schema yet)" for tag, n in sorted(skipped.items())]
    warnings += [f"{n} {tag} object(s) parsed from the data model reference, unverified shape" for tag, n in sorted(unverified.items())]
    warnings += [f"submit frame {f!r} has no JobGroup binding it to a process; not converted" for f in frames if f not in bound]
    if not model.schedules and not frames:
        warnings.append("no submit frames/job groups in this export; if schedules matter, export them or supply them separately")
    return model, warnings


_LOOP_REF = re.compile(r"^=Loop\.getString\('([^']+)'\)$")
_LOOP_ANY = re.compile(r"Loop\.getString\('([^']+)'\)")
_LOOP_FILTER = re.compile(r"loopOverNextJobChainStep\s*\([^;]*->")          # a row filter (a lambda) among the call's arguments


def _loops(model: Model, scheduled: set[str]) -> None:
    """A RedwoodScript step that calls jcsJobContext.loopOverNextJobChainStep over a Table parameter runs the NEXT step once per row of that Table, the
    row's columns reaching that step's calls as =Loop.getString('<column>'). When the Table is in the export, the next step reads one column and the
    chain has no schedule, the chain becomes static partitions keyed by that column's values (the looped parameter is the partition key) and the
    driver step goes (it only drove the loop). Otherwise the loop is named on the chain and nothing is guessed. Shape read from Redwood's public
    exports (tests/fixtures/redwood_public), not checked against a RunMyJobs run."""
    for chain in [c for c in model.chains.values() if not c.inline]:
        for i, st in enumerate(chain.steps):
            drv = model.processes.get(st.calls[0].process) if len(st.calls) == 1 else None
            if drv is None or drv.type != "redwoodscript" or "loopOverNextJobChainStep" not in drv.command:
                continue
            tabs = [str(p.default)[6:] for p in drv.parameters if p.type.lower() == "table" and str(p.default or "").startswith("Table:")]
            table = tabs[0].rsplit(".", 1)[-1] if len(tabs) == 1 else ""
            rows = model.tables.get(table)
            nxt = chain.steps[i + 1] if i + 1 < len(chain.steps) else None
            refs = [(c, k, m.group(1)) for c in (nxt.calls if nxt else []) for k, v in c.params.items() if (m := _LOOP_REF.match(str(v)))]
            cols = {col for _, _, col in refs}
            built = sorted({col for c in (nxt.calls if nxt else []) for v in c.params.values() if not _LOOP_REF.match(str(v)) for col in _LOOP_ANY.findall(str(v))})
            cols |= set(built)
            said = (f"step {st.name!r} loops over the rows of table {table or '(a Table parameter)'}"
                    + (f" ({len(rows)} rows)" if rows else "") + (f" and runs step {nxt.name!r} once per row" if nxt else ""))
            why = ("the table is not in the export" if not rows
                   else "the loop runs only the rows a filter in the script selects (`row -> ...`), which the converter does not evaluate" if _LOOP_FILTER.search(drv.command)
                   else f"the next step builds a value from column(s) {', '.join(built)} with an expression" if built
                   else "the next step reads no row column" if not cols
                   else f"the next step reads several columns ({', '.join(sorted(cols))}), which one partition key cannot carry" if len(cols) > 1
                   else "the chain has a schedule, and a scheduled run cannot pick a row" if chain.name in scheduled else "")
            vals = [r.get(next(iter(cols)), "") for r in rows] if rows and len(cols) == 1 else []
            if not why and (not all(vals) or len(set(vals)) != len(vals)):
                why = f"the values of column {next(iter(cols))!r} are not distinct and non-empty, so they cannot be partition keys"
            if why or chain.partitions:
                chain.notes.append(said + f": not converted ({why or 'the chain already has partitions'}); a static partition per row, or a fan-out, "
                                   "is the Dagster form" + (f"; rows: {rows[:5]}" + (" ..." if len(rows) > 5 else "") if rows else ""))
                continue
            col = next(iter(cols))
            params = sorted({k for _, k, _ in refs})
            for c, k, _ in refs:
                c.params.pop(k)
            chain.partitions = {"type": "static", "values": vals, "param": params[0],
                                "loop": {"table": table, "column": col, "step": nxt.name, "driver": st.name}}
            chain.notes.append(said + f": converted to static partitions, one per row (the values of column {col!r}); parameter "
                               f"{', '.join(params)} of step {nxt.name!r} is the partition key; the driver step is gone. A run materializes one row: "
                               "backfill every partition to run all rows, as the RunMyJobs loop did (the other steps run once per row too)")
            del chain.steps[i]
            if not any(c.process == drv.name for ch in model.chains.values() for s_ in ch.steps for c in s_.calls):
                model.processes.pop(st.calls[0].process, None)
            break
