"""Read Control-M exports into the normalized model.

Two input forms:

* Automation API "jobs as code" JSON (`ctm deploy jobs::get` / the files a team keeps in git). Key names were
  checked against BMC's public samples (github.com/controlm/automation-api-quickstart and the "kitchensink"
  sample in github.com/controlm/automation-api-community-solutions); see reference/mapping.md for which keys
  were seen in a public sample and which come from the Code Reference only.
* The XML DEFTABLE export of Control-M/EM (`exportdeffolder` / `emdef` family, deprecated in 9.0.21.100 in favour
  of the JSON). BMC's utilities guide refuses automated fetches, so the element and attribute names here are the
  documented `defjob` / DEFTABLE names as commonly exported; every name the parser does not know is reported as a
  warning (never dropped silently), and reference/mapping.md marks the XML side unverified against a real export.

Calendars: the DEFCAL XML export (`exportdefcal`) or a JSON calendars file (`Calendar:Regular` objects with
`IncludedDates`). Named calendars that are referenced but not supplied are reported by the converter.
"""

import copy
import json
import re
from pathlib import Path

from defusedxml import ElementTree as ET

from .model import Action, Calendar, Condition, ConnectionProfile, Folder, Job, Model, OnStatement, When
from .variables import expand_user

# ---------------------------------------------------------------------------------------------------------------- types

TYPE_MAP = {
    "job:command": "command",
    "job:script": "script",
    "job:embeddedscript": "embedded",
    "job:detachedembeddedscript": "embedded",
    "job:dummy": "dummy",
    "job:filewatcher:create": "filewatcher_create",
    "job:filewatcher:delete": "filewatcher_delete",
    "job:database:sqlscript": "sql_script",
    "job:database:storedprocedure": "stored_procedure",
    "job:database:embeddedquery": "embedded_query",
    "job:filetransfer": "file_transfer",
    "job:hadoop:spark:python": "spark",
    "job:hadoop:spark:scalajava": "spark",
    "job:hadoop:hdfscommands": "hdfs",
}

WEEKDAY_NUM = {"0": "SUN", "1": "MON", "2": "TUE", "3": "WED", "4": "THU", "5": "FRI", "6": "SAT"}
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

# Properties the JSON extractor reads; anything else on a job is kept in Job.fields and named in the report if unknown.
JOB_SCALARS = {"Type", "Host", "RunAs", "Application", "SubApplication", "Description", "Comment", "CreatedBy",
               "Priority", "Critical", "Confirm", "TimeZone", "RunAsDummy", "Variables", "When", "Rerun", "RerunLimit",
               "RerunIntervals", "RerunSpecificTimes", "DaysKeepActive", "DocumentationUrl", "DocumentationFile",
               "TargetAgent", "TargetCTM", "ControlmServer", "OrderMethod", "SiteStandard", "BusinessFields",
               "ActiveRetentionPolicy", "DaysKeepActiveIfNotOk", "AdjustEvents", "EndFolder"}


def _norm_name(v: str) -> str:
    return str(v).lstrip("%").strip()


# ------------------------------------------------------------------------------------------------------------- JSON side

def _when_from_json(d: dict) -> When:
    w = When()
    if not isinstance(d, dict):
        return w
    w.week_days = [str(x) for x in d.get("WeekDays", [])]
    w.month_days = [str(x) for x in d.get("MonthDays", [])]
    w.months = [str(x) for x in d.get("Months", [])]
    w.days_relation = str(d.get("DaysRelation", "")).upper()
    w.month_days_calendar = d.get("MonthDaysCalendar", "")
    w.week_days_calendar = d.get("WeekDaysCalendar", "")
    cc = d.get("ConfirmationCalendars") or {}
    if isinstance(cc, dict):
        w.confirmation_calendar = cc.get("Calendar", "")
        w.confirmation_policy = cc.get("ExceptionPolicy", "") + (f" shift {cc['ShiftBy']}" if str(cc.get("ShiftBy") or "0").strip("+-0") else "")
    w.specific_dates = [str(x) for x in d.get("SpecificDates", [])]
    w.schedule = d.get("Schedule", "")
    w.start_date = str(d.get("StartDate", ""))
    w.end_date = str(d.get("EndDate", ""))
    w.inactive = str(d.get("ActivePeriod", "")).lower() == "false"      # StartDate..EndDate is then the period it does not run
    w.from_time = str(d.get("FromTime", ""))
    w.to_time = str(d.get("ToTime", ""))
    rbc = d.get("RuleBasedCalendars") or {}
    if isinstance(rbc, dict):
        w.rbc_included = [str(x) for x in rbc.get("Included", [])]
        w.rbc_excluded = [str(x) for x in rbc.get("Excluded", [])]
        w.rbc_relation = {"A": "AND", "AND": "AND", "O": "OR", "OR": "OR"}.get(str(rbc.get("Relationship", "")).upper(), "")
    return w


def _rbc_defs_from_json(d: dict) -> dict:
    out = {}
    rbc = (d or {}).get("RuleBasedCalendars") or {}
    if isinstance(rbc, dict):
        for k, v in rbc.items():
            if isinstance(v, dict) and str(v.get("Type", "")).lower() == "calendar:rulebased":
                out[k] = _when_from_json(v.get("When", {}))
    return out


def _merge_when(base: When, own: When) -> When:
    """A job's own When replaces the inherited days; the time window falls back to the inherited one."""
    merged = When(**(base if own.is_empty() else own).__dict__)
    merged.from_time = own.from_time or base.from_time
    merged.to_time = own.to_time or base.to_time
    return merged


def _events(obj: dict) -> list:
    """WaitForEvents/AddEvents/DeleteEvents Events list -> [Condition]; "(", ")", "AND", "OR" tokens kept as op/group."""
    out, op, group, depth = [], "AND", 0, 0
    for e in obj.get("Events", []):
        if isinstance(e, str):
            t = e.strip().upper()
            if t in ("AND", "OR"):
                op = t
            elif t == "(":
                depth += 1
                group += 1
            elif t == ")":
                depth -= 1
            continue
        if isinstance(e, dict) and e.get("Event"):
            date = str(e.get("OrderDate") or e.get("Date") or "ODAT")
            out.append(Condition(name=str(e["Event"]), date=date, op=op if out else "AND", group=group if depth else 0))
            op = "AND"
    return out


def _actions_from_if(obj: dict) -> list:
    acts = []
    for k, v in obj.items():
        if not isinstance(v, dict) or "Type" not in v:
            continue
        t = str(v["Type"]).lower()
        f = {kk: vv for kk, vv in v.items() if kk != "Type"}
        f["_name"] = k
        kind = {"mail": "mail", "action:mail": "mail", "action:settook": "set_ok", "action:settonotok": "set_notok",
                "action:rerun": "rerun", "run": "run", "action:run": "run", "action:set": "set_var",
                "action:setvariable": "set_var", "event:add": "add_cond", "action:addevent": "add_cond",
                "event:delete": "del_cond", "action:deleteevent": "del_cond", "action:notify": "notify",
                "action:output": "output", "action:stopcyclicrun": "stop_cyclic", "action:remedy": "notify",
                "action:capturoutput": "capture", "action:captureoutput": "capture"}.get(t, "other")
        f["_type"] = v["Type"]
        acts.append(Action(kind=kind, fields=f))
    return acts


def _apply_job_object(job: Job, key: str, v: dict, warnings: list) -> None:
    t = str(v.get("Type", "")).lower()
    if t in ("resource:semaphore", "resource:pool"):
        job.pools.append((key, int(str(v.get("Quantity", "1")) or 1)))
    elif t in ("resource:mutex", "resource:lock"):
        job.locks.append((key, v.get("MutexType") or v.get("LockType") or "Exclusive"))
    elif t == "waitforevents":
        job.wait_for.extend(_events(v))
    elif t == "addevents":
        job.add_events.extend(_events(v))
    elif t == "deleteevents":
        job.delete_events.extend(_events(v))
    elif t.startswith("if"):
        st = OnStatement(raw_type=v.get("Type", "If"))
        st.status = str(v.get("CompletionStatus", "")).upper() if v.get("CompletionStatus") is not None else ""
        if t == "if:output":
            st.output = str(v.get("Code", v.get("Pattern", "")))
        if t == "if:numberofreruns":
            st.reruns = str(v.get("NumberOfReruns", ""))
        if t in ("if:numberoffailures", "if:jobstatus", "if:numberofexecutions") and not st.status:
            st.status = t
        st.actions = _actions_from_if(v)
        job.on.append(st)
    elif t.startswith("notify:"):
        job.notify.append({"type": v["Type"].split(":", 1)[1], **{kk: vv for kk, vv in v.items() if kk != "Type"}})
    elif t == "action:captureoutput":
        job.on.append(OnStatement(status="ANY", raw_type=v["Type"], actions=[Action("capture", dict(v))]))
    else:
        job.fields[key] = v
        warnings.append(f"{job.key}: object property {key!r} of type {v.get('Type')!r} is not read by the converter")


def _job_from_json(name, d, folder, path, inherited, defaults_job, defaults_by_type, warnings) -> Job:
    raw_type = str(d.get("Type", ""))
    merged = {}
    merged.update(defaults_job)
    for prefix, dd in defaults_by_type.items():
        if raw_type.lower().startswith(prefix.lower()):
            merged.update(dd)
    merged.update(d)
    jtype = TYPE_MAP.get(raw_type.lower(), "plugin" if raw_type.lower().startswith("job:") else "unknown")
    job = Job(name=name, folder=folder, path=list(path), type=jtype, raw_type=raw_type, source="json", raw=d)
    job.host = merged.get("Host", inherited.get("Host", ""))
    job.run_as = merged.get("RunAs", inherited.get("RunAs", ""))
    job.application = merged.get("Application", inherited.get("Application", ""))
    job.sub_application = merged.get("SubApplication", inherited.get("SubApplication", ""))
    job.description = merged.get("Description", "")
    job.timezone = merged.get("TimeZone", inherited.get("TimeZone", ""))
    job.priority = str(merged.get("Priority", ""))
    job.critical = bool(merged.get("Critical", False))
    job.confirm = str(merged.get("Confirm", "")).lower() in ("true", "1", "y", "yes")
    job.run_as_dummy = str(merged.get("RunAsDummy", "")).lower() in ("true", "1", "y", "yes")
    job.order_method = inherited.get("OrderMethod", "")
    job.variables = dict(inherited.get("Variables", {}))
    for item in merged.get("Variables", []) or []:
        if isinstance(item, dict):
            for k, v in item.items():
                job.variables[_norm_name(k)] = str(v)
    job.when = _merge_when(inherited.get("When", When()), _when_from_json(merged.get("When", {})))
    if isinstance(merged.get("Rerun"), dict):
        r = merged["Rerun"]
        job.cyclic = {"every": str(r.get("Every", "")), "units": r.get("Units", "Minutes"),
                      "from": r.get("From", "Start"), "times": str(r.get("Times", "0"))}
    if isinstance(merged.get("RerunIntervals"), dict):
        job.cyclic = {"intervals": merged["RerunIntervals"].get("Intervals", []),
                      "from": merged["RerunIntervals"].get("From", "Start")}
    if isinstance(merged.get("RerunSpecificTimes"), dict):
        job.cyclic = {"at": merged["RerunSpecificTimes"].get("At", []),
                      "tolerance": merged["RerunSpecificTimes"].get("Tolerance", "")}
    if isinstance(merged.get("RerunLimit"), dict):
        r = merged["RerunLimit"]
        job.rerun_limit = {"times": str(r.get("Times", "")), "every": str(r.get("Every", "")), "units": r.get("Units", "Minutes")}
    for k, v in merged.items():
        if k in JOB_SCALARS:
            continue
        if isinstance(v, dict) and "Type" in v:
            _apply_job_object(job, k, v, warnings)
        elif k == "ReferencePath":
            continue
        else:
            job.fields[k] = v
    # folder-level resources apply to every job of the folder
    job.pools.extend(inherited.get("_pools", []))
    job.locks.extend(inherited.get("_locks", []))
    return job


def _walk_json_folder(model, fname, fd, path, inherited, defaults_job, defaults_by_type):
    """Read a Folder / SimpleFolder / SubFolder object, recursively."""
    inh = dict(inherited)
    for k in ("Host", "RunAs", "Application", "SubApplication", "TimeZone", "OrderMethod"):
        if k in fd:
            inh[k] = fd[k]
    if "Variables" in fd or fd.get("_ref_defaults"):
        vs = {}
        for item in fd.get("_ref_defaults") or []:
            if isinstance(item, dict):
                vs.update({_norm_name(k): str(v) for k, v in item.items()})
        vs.update(inh.get("Variables", {}))
        for item in fd.get("Variables") or []:
            if isinstance(item, dict):
                vs.update({_norm_name(k): str(v) for k, v in item.items()})
        inh["Variables"] = vs
    own_when = _when_from_json(fd.get("When", {}))
    if own_when.rbc_included == ["USE PARENT"]:
        own_when.rbc_included = []
        own_when = _merge_when(inh.get("When", When()), own_when)
    inh["When"] = _merge_when(inh.get("When", When()), own_when)
    folder = model.folders[path[0]]
    folder.rbcs.update(_rbc_defs_from_json(fd.get("When", {})))
    inh["_pools"] = list(inh.get("_pools", []))
    inh["_locks"] = list(inh.get("_locks", []))
    folder_events = {"wait": [], "add": [], "if": []}
    flows = []
    for k, v in fd.items():
        if not isinstance(v, dict) or "Type" not in v:
            continue
        t = str(v["Type"]).lower()
        if t in ("resource:semaphore", "resource:pool"):
            inh["_pools"].append((k, int(str(v.get("Quantity", "1")) or 1)))
        elif t in ("resource:mutex", "resource:lock"):
            inh["_locks"].append((k, v.get("MutexType") or v.get("LockType") or "Exclusive"))
        elif t == "waitforevents":
            folder_events["wait"].extend(_events(v))
        elif t == "addevents":
            folder_events["add"].extend(_events(v))
        elif t.startswith("if"):
            st = OnStatement(raw_type=v["Type"], status=str(v.get("CompletionStatus", "")).upper(), actions=_actions_from_if(v))
            folder.on.append(st) if len(path) == 1 else folder_events["if"].append(k)
        elif t.startswith("notify:"):
            folder.notify.append({"type": v["Type"].split(":", 1)[1], **{kk: vv for kk, vv in v.items() if kk != "Type"}}) \
                if len(path) == 1 else folder_events["if"].append(k)
    start = len(model.jobs)
    for k, v in fd.items():
        if not isinstance(v, dict) or "Type" not in v:
            continue
        t = str(v["Type"]).lower()
        if t.startswith("job:"):
            model.jobs.append(_job_from_json(k, v, path[0], path, inh, defaults_job, defaults_by_type, model.warnings))
        elif t == "subfolder":
            folder.sub_folders.append(path + [k])
            _walk_json_folder(model, fname, v, path + [k], inh, defaults_job, defaults_by_type)
        elif t == "flow":
            flows.append([str(x) for x in v.get("Sequence", [])])
        elif t.startswith(("resource:", "waitforevents", "addevents", "deleteevents", "if", "notify:")):
            pass
        else:
            model.warnings.append(f"{'/'.join(path)}: object {k!r} of type {v['Type']!r} is not read by the converter")
    if folder_events["if"]:
        model.warnings.append(f"{'/'.join(path)}: sub-folder If / Notify objects {folder_events['if']} are not converted: a sub-folder has no run of its own")
    mine = model.jobs[start:]

    def members(name, last):
        """The job(s) a Flow entry names: a job of this folder, else the first / last jobs of a sub-folder."""
        n = name.split(":")[-1]
        own = [j for j in mine if j.name == n and j.path == list(path)] or [j for j in mine if j.name == n][:1]
        if own or ":" in name:
            return own[:1] if ":" not in name or name.split(":", 1)[0] == path[0] else []
        inside = [j for j in mine if j.path[:len(path) + 1] == list(path) + [n]]
        if last:
            followed = {id(u) for j in inside for u in j.flow_up}
            return [j for j in inside if id(j) not in followed]
        return [j for j in inside if not j.flow_up and not j.flow_after]

    for seq in flows:
        for a, b in zip(seq, seq[1:]):
            targets = members(b, False)
            if not targets:
                model.warnings.append(f"{'/'.join(path)}: Flow names {b!r}, which is not a job of this folder")
                continue
            ups = members(a, True)
            if not ups and ":" not in a:
                model.warnings.append(f"{'/'.join(path)}: Flow names {a!r}, which is not a job of this folder")
                continue
            for t in targets:
                if ups:
                    t.flow_up.extend(u for u in ups if u is not t)
                    t.flow_after.extend(u.name for u in ups if u is not t)
                else:
                    t.flow_after.append(a)
    if folder_events["wait"] or folder_events["add"]:
        followed = {id(u) for j in mine for u in j.flow_up}
        roots = [j for j in mine if not j.flow_after and not j.wait_for]
        terminals = [j for j in mine if id(j) not in followed]
        for j in roots:
            j.wait_for.extend(copy.copy(e) for e in folder_events["wait"])
        for j in terminals:
            j.add_events.extend(copy.copy(e) for e in folder_events["add"])
        model.warnings.append(f"{'/'.join(path)}: folder-level events: waits applied to the folder's first jobs "
                              f"({', '.join(j.name for j in roots)}), adds to its last jobs ({', '.join(j.name for j in terminals)})")


def _child(objs, name):
    v = objs.get(name) if isinstance(objs, dict) else None
    return v if isinstance(v, dict) else None


def _expand_references(data, everything, model):
    """A sub-folder with `ReferencePath` runs the jobs of the folder it names: copy that folder's content into it. The
    referenced folder's variables are defaults; what the sub-folder and its parents set wins (see `_ref_defaults`)."""
    used = {}

    def find(ref):
        node = everything
        for part in [p for p in re.split(r"[/\\]", str(ref)) if p]:
            node = _child(node, part)
            if node is None:
                return None
        return node

    def walk(name, fd, trail):
        for k, v in list(fd.items()):
            if not isinstance(v, dict) or str(v.get("Type", "")).lower() not in ("subfolder", "folder", "simplefolder"):
                continue
            ref = v.get("ReferencePath")
            if ref:
                src = find(ref)
                if src is None:
                    model.warnings.append(f"{'/'.join(trail + [k])}: ReferencePath {ref!r} is not in the files, so its jobs are unknown")
                elif str(ref) in used.get("__stack__", []):
                    model.warnings.append(f"{'/'.join(trail + [k])}: ReferencePath {ref!r} refers to itself")
                    continue
                else:
                    used.setdefault(str(ref).strip("/\\"), []).append("/".join(trail + [k]))
                    base = copy.deepcopy(src)
                    keep = {kk: vv for kk, vv in base.items() if isinstance(vv, dict) and "Type" in vv}
                    v = {**keep, **{kk: vv for kk, vv in v.items() if kk != "ReferencePath"}}
                    v["_ref_defaults"] = base.get("Variables") or []
                    if "When" not in v and base.get("When"):
                        v["When"] = base["When"]
                    fd[k] = v
                    used.setdefault("__stack__", []).append(str(ref))
                    walk(k, v, trail + [k])
                    used["__stack__"].pop()
                    continue
            walk(k, v, trail + [k])

    for name, obj in list(data.items()):
        if isinstance(obj, dict) and str(obj.get("Type", "")).lower() in ("folder", "simplefolder"):
            walk(name, obj, [name])
    used.pop("__stack__", None)
    return used


def _finish(model):
    """After every file is read: job keys that are unique, and condition names with their variables filled in."""
    by_key = {}
    for j in model.jobs:
        by_key.setdefault((j.folder, j.name), []).append(j)
    for js in by_key.values():
        if len(js) > 1:                       # every one of them uses its whole path, so no name depends on the file's order
            seen = {}
            for j in js:
                k = "/".join(j.path + [j.name])
                seen[k] = seen.get(k, 0) + 1
                j.key_ = k if seen[k] == 1 else f"{k}#{seen[k]}"
    for j in model.jobs:
        j.server = model.folders[j.folder].server if j.folder in model.folders else ""
        for c in j.wait_for + j.add_events + j.delete_events:
            c.name = expand_user(c.name, j)
        for st in j.on:
            for a in st.actions:
                for k in ("Event", "Job", "Folder"):
                    if isinstance(a.fields.get(k), str):
                        a.fields[k] = expand_user(a.fields[k], j)
    return model


def load_json(path, model: Model = None, everything: dict = None) -> Model:
    alone = model is None
    model = model or Model()
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    model.sources.append(Path(path).name)
    templates = _expand_references(data, copy.deepcopy({**(everything or {}), **data}), model)
    for ref, users in templates.items():
        model.referenced.setdefault(ref, []).extend(users)
    defaults = data.get("Defaults", {}) or {}
    inherited = {k: v for k, v in defaults.items() if not isinstance(v, dict) or k == "When"}
    inherited["When"] = _when_from_json(defaults.get("When", {}))
    if "Variables" in defaults:
        inherited["Variables"] = {_norm_name(k): str(v) for item in defaults["Variables"] or [] if isinstance(item, dict) for k, v in item.items()}
    defaults_job = defaults.get("Job", {}) or {}
    defaults_by_type = {k: v for k, v in defaults.items() if k.startswith("Job:") and isinstance(v, dict)}
    for name, obj in data.items():
        if name == "Defaults" or not isinstance(obj, dict):
            continue
        t = str(obj.get("Type", "")).lower()
        if t in ("folder", "simplefolder"):
            f = Folder(name=name, kind=obj["Type"], order_method=obj.get("OrderMethod", inherited.get("OrderMethod", "")),
                       server=obj.get("ControlmServer", inherited.get("ControlmServer", "")),
                       application=obj.get("Application", inherited.get("Application", "")),
                       sub_application=obj.get("SubApplication", ""), description=obj.get("Description", ""))
            f.when = _when_from_json(obj.get("When", {}))
            model.folders[name] = f
            _walk_json_folder(model, name, obj, [name], inherited, defaults_job, defaults_by_type)
        elif t.startswith("connectionprofile:"):
            fields = {k: v for k, v in obj.items() if k not in ("Type",) and "password" not in k.lower()}
            model.profiles[name] = ConnectionProfile(name=name, type=obj["Type"], fields=fields)
        elif t == "calendar:rulebased":
            model.calendars[name] = Calendar(name=name, type="RuleBased", when=_when_from_json(obj.get("When", {})))
        elif t.startswith("calendar:"):
            model.calendars[name] = Calendar(name=name, type=obj["Type"].split(":", 1)[1],
                                             dates=_iso_dates(obj.get("IncludedDates") or obj.get("Dates") or []))
        else:
            model.warnings.append(f"top-level object {name!r} of type {obj.get('Type')!r} is not read by the converter")
    return _finish(model) if alone else model


def _iso_dates(values) -> list:
    out = []
    for v in values:
        s = re.sub(r"[^0-9]", "", str(v))
        if len(s) == 8:
            out.append(f"{s[:4]}-{s[4:6]}-{s[6:]}")
    return sorted(set(out))


# -------------------------------------------------------------------------------------------------------------- XML side

FOLDER_TAGS = {"FOLDER", "SMART_FOLDER", "TABLE", "SMART_TABLE", "SCHED_TABLE"}
SUB_TAGS = {"SUB_FOLDER", "SUB_TABLE"}
KNOWN_JOB_ATTRS = {
    "JOBNAME", "APPLICATION", "SUB_APPLICATION", "APPL_TYPE", "APPL_VER", "APPL_FORM", "CM_VER", "DESCRIPTION",
    "TASKTYPE", "CMDLINE", "MEMNAME", "MEMLIB", "NODEID", "HOSTID", "RUN_AS", "OWNER", "AUTHOR", "CREATED_BY",
    "TIMEFROM", "TIMETO", "TIMEUNTIL", "DAYS", "WEEKDAYS", "DAYSCAL", "WEEKSCAL", "CONFCAL", "SHIFT", "SHIFTNUM",
    "DAYS_AND_OR", "DATE", "ACTIVE_FROM", "ACTIVE_TILL", "CYCLIC", "INTERVAL", "IND_CYCLIC", "CYCLIC_TYPE",
    "CYCLIC_INTERVAL_SEQUENCE", "CYCLIC_TIMES_SEQUENCE", "CYCLIC_TOLERANCE", "MAXRERUN", "RERUNMEM", "CONFIRM",
    "PRIORITY", "CRITICAL", "TIMEZONE", "USE_INSTREAM_JCL", "INSTREAM_JCL", "INSTREAM_SCRIPT", "MAXWAIT", "RETRO",
    "PARENT_FOLDER", "PARENT_TABLE", "JOBISN", "CREATION_USER", "CREATION_DATE", "CREATION_TIME", "CHANGE_USERID",
    "CHANGE_DATE", "CHANGE_TIME", "VERSION_OPCODE", "IS_CURRENT_VERSION", "VERSION_SERIAL", "VERSION_HOST", "MULTY_AGENT",
    "SYSDB", "AUTOARCH", "USE_INSTREAM_SCRIPT", "SCRIPT_FILE_NAME", "RULE_BASED_CALENDAR_RELATIONSHIP", "PREVENTNCT2",
    "OPTION", "PAR", "HOST", "CALENDAR", "ADJUST_COND", "MAXDAYS", "MAXRUNS", "AUTO_ARCHIVE", "FROM_PROCEDURES", "CONFIRM_REQUIRED", "RUN_AS_DUMMY", "INTERVAL_SEQUENCE", "SPECIFIC_TIMES",
    "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC",
}


def _csv(v):
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def _when_from_xml(a: dict) -> When:
    w = When()
    days = _csv(a.get("DAYS"))
    w.month_days = ["ALL" if d.upper() == "ALL" else d for d in days]
    wd = _csv(a.get("WEEKDAYS"))
    w.week_days = ["ALL" if d.upper() == "ALL" else WEEKDAY_NUM.get(d, d) for d in wd]
    months = [m for m in MONTHS if str(a.get(m, "")).strip() in ("1", "Y")]
    if any(m in a for m in MONTHS) and len(months) < 12:
        w.months = months
    rel = str(a.get("DAYS_AND_OR", "")).upper()
    w.days_relation = {"O": "OR", "OR": "OR", "A": "AND", "AND": "AND"}.get(rel, "")
    w.month_days_calendar = a.get("DAYSCAL", "")
    w.week_days_calendar = a.get("WEEKSCAL", "")
    w.confirmation_calendar = a.get("CONFCAL", "")
    w.confirmation_policy = a.get("SHIFT", "") + (f" shift {a['SHIFTNUM']}" if str(a.get("SHIFTNUM") or "0").strip("+-0") else "")
    w.rbc_relation = {"A": "AND", "AND": "AND", "O": "OR", "OR": "OR"}.get(str(a.get("RULE_BASED_CALENDAR_RELATIONSHIP", "")).upper(), "")
    w.start_date = a.get("ACTIVE_FROM", "")
    w.end_date = a.get("ACTIVE_TILL", "")
    if a.get("CALENDAR") and not w.month_days_calendar:
        w.month_days_calendar = a["CALENDAR"]
    if a.get("DATE"):
        w.specific_dates = [f"{d[:2]}/{d[2:]}" for d in _csv(a["DATE"]) if len(d) == 4]
    w.from_time = a.get("TIMEFROM", "")
    w.to_time = a.get("TIMETO", a.get("TIMEUNTIL", ""))
    return w


def _xml_cond(c, sign_attr=None) -> Condition:
    a = c.attrib
    rel = str(a.get("AND_OR", "A")).upper()
    return Condition(name=a.get("NAME", ""), date=a.get("ODATE", "ODAT"), op="OR" if rel in ("O", "OR") else "AND")


def _xml_on(on) -> OnStatement:
    a = on.attrib
    code = str(a.get("CODE", ""))
    st = OnStatement(raw_type="ON")
    m = re.match(r"^\s*(?:COMPSTAT)?\s*([<>=!]*)\s*(\d+)\s*$", code, re.I)
    if code.upper() in ("OK", "ENDEDOK", "NOTOK", "ENDEDNOTOK", "ANY", "*") and a.get("STMT", "*") == "*":
        st.status = {"*": "ANY", "ENDEDOK": "OK", "ENDEDNOTOK": "NOTOK"}.get(code.upper(), code.upper())
    elif m and m.group(1) in ("", "=", "==") and int(m.group(2)) == 0:
        st.status = "OK"
    elif m:
        st.status = (m.group(1) if m.group(1) not in ("", "=", "==") else "") + m.group(2)
    else:
        st.output = code
        st.status = ""
    for d in on:
        da = dict(d.attrib)
        tag = d.tag.upper()
        if tag == "DOMAIL":
            st.actions.append(Action("mail", {"To": da.get("DEST", ""), "CC": da.get("CC_DEST", da.get("CC", "")), "Subject": da.get("SUBJECT", ""),
                                              "Message": da.get("MESSAGE", ""), "AttachOutput": da.get("ATTACH_SYSOUT", "") in ("Y", "1"),
                                              "Urgency": da.get("URGENCY", ""), "_type": "DOMAIL"}))
        elif tag in ("DOACTION", "DO"):
            act = da.get("ACTION", "").upper()
            st.actions.append(Action({"OK": "set_ok", "NOTOK": "set_notok", "RERUN": "rerun", "SPCYC": "stop_cyclic", "STOPCYCLIC": "stop_cyclic", "SETOK": "set_ok",
                                      "SETERROR": "set_notok"}.get(act, "other"),
                                     {"_type": f"DOACTION {act}"}))
        elif tag in ("DOAUTOEDIT", "DOVARIABLE"):
            st.actions.append(Action("set_var", {"Variable": _norm_name(da.get("NAME", "")), "Value": da.get("VALUE", ""), "_type": tag}))
        elif tag == "DOCOND":
            sign = da.get("SIGN", "+").upper()
            st.actions.append(Action("add_cond" if sign in ("+", "ADD") else "del_cond",
                                     {"Event": da.get("NAME", ""), "OrderDate": da.get("ODATE", "ODAT"), "_type": "DOCOND"}))
        elif tag == "DOFORCEJOB":
            st.actions.append(Action("run", {"Folder": da.get("TABLE_NAME", da.get("FOLDER_NAME", "")), "Job": da.get("NAME", ""),
                                             "Date": da.get("ODATE", ""), "_type": "DOFORCEJOB"}))
        elif tag == "DOSHOUT":
            st.actions.append(Action("notify", {"Destination": da.get("DEST", ""), "Message": da.get("MESSAGE", ""),
                                                "Urgency": da.get("URGENCY", ""), "_type": "DOSHOUT"}))
        elif tag == "DOOUTPUT":
            st.actions.append(Action("output", {**da, "_type": "DOOUTPUT"}))
        else:
            st.actions.append(Action("other", {**da, "_type": tag}))
    return st


def _parse_interval(v: str) -> dict:
    m = re.match(r"^(\d{1,2}):(\d{2})$", str(v).strip())
    if m:
        return {"every": str(int(m.group(1)) * 60 + int(m.group(2))), "units": "Minutes"}
    m = re.match(r"^0*(\d+)([MHD])$", str(v).strip().upper())
    if not m:
        return {"every": "", "units": "Minutes"}
    return {"every": m.group(1), "units": {"M": "Minutes", "H": "Hours", "D": "Days"}[m.group(2)]}


def _xml_plugin(job, el, appl):
    """Plug-in jobs keep their fields in variables with a prefix (%%FTP-*, %%DB-*, %%FileWatch-*): read them as the job
    types the converter knows. What is not recognised stays a plug-in job."""
    v = {}
    for c in el:
        if c.tag.upper() in ("VARIABLE", "AUTOEDIT2", "AUTOEDIT"):
            name, value = c.attrib.get("NAME", ""), c.attrib.get("VALUE", "")
            if not name and "=" in c.attrib.get("EXP", ""):
                name, value = c.attrib["EXP"].split("=", 1)
            v[_norm_name(name).upper()] = value

    def pick(*parts):
        return next((x for k, x in v.items() if all(p in k for p in parts)), "")

    if appl == "FILE_TRANS":
        lhost, rhost = v.get("FTP-LHOST", ""), v.get("FTP-RHOST", "")
        rows = []
        for i in range(1, 100):
            left, right = v.get(f"FTP-LPATH{i}", ""), v.get(f"FTP-RPATH{i}", "")
            if not left and not right:
                break
            row = {"Src": left, "Dest": right, "TransferOption": "SrcToDest" if v.get(f"FTP-UPLOAD{i}", "1") == "1" else "DestToSrc",
                   "TransferType": "Ascii" if v.get(f"FTP-TYPE{i}", "I").upper() == "A" else "Binary"}
            if v.get(f"FTP-NEWNAME{i}"):
                side = "Dest" if row["TransferOption"] == "SrcToDest" else "Src"
                row[side] = row[side].rsplit("/", 1)[0] + "/" + v[f"FTP-NEWNAME{i}"].rsplit("/", 1)[-1]
            if v.get(f"FTP-IF_EXIST{i}"):
                row["IfExist"] = v[f"FTP-IF_EXIST{i}"]
            rows.append(row)
        if rows:
            job.type = "file_transfer"
            job.fields.update({"FileTransfers": rows, "ConnectionProfileSrc": v.get("FTP-ACCOUNT", ""), "ConnectionProfileDest": v.get("FTP-ACCOUNT", ""),
                               "_hosts": (lhost, rhost)})
    elif appl == "DATABASE":
        kind = v.get("DB-EXEC_TYPE", "").lower()
        job.fields["ConnectionProfile"] = v.get("DB-ACCOUNT", "")
        if "script" in kind or v.get("DB-SCRPT_NAME"):
            job.type, job.fields["SQLScript"] = "sql_script", v.get("DB-SCRPT_NAME", "")
            job.fields["Parameters"] = [{v[k]: v.get(k.replace("-VARIABLE", "-VALUE"), "")} for k in sorted(v) if re.match(r"^DB-SCRPT_PARMS-P\d+-VARIABLE$", k)]
        elif "stored" in kind or pick("DB-STP_"):
            name = v.get("DB-STP_NAME", "")
            if name:
                job.type = "stored_procedure"
                job.fields.update({"SPName": name, "Schema": v.get("DB-STP_SCHEM", v.get("DB-STP_SCHEMA", ""))})
        else:
            pieces = sorted((int(re.search(r"(\d+)", k).group(1)), x) for k, x in v.items() if re.match(r"^DB-QTXT-?N?\d+", k))
            if pieces:
                # some exports write the length of the text before it: 0021select ...
                job.type, job.fields["Query"] = "embedded_query", re.sub(r"^\d{4}(?=\D)", "", "".join(x for _, x in pieces))
    elif appl.replace("_", "") in ("FILEWATCH", "FILEWATCHER"):
        path = pick("FILEWATCH", "PATH") or pick("FILEWATCH", "FILE_NAME")
        if path:
            job.type = "filewatcher_delete" if "DELETE" in pick("FILEWATCH", "MODE").upper() else "filewatcher_create"
            job.fields.update({"Path": path, "SearchInterval": pick("FILEWATCH", "INTERVAL"), "TimeLimit": pick("FILEWATCH", "TIME", "LIMIT"),
                               "MinimumSize": pick("FILEWATCH", "SIZE")})


def _job_from_xml(el, folder, path, inherited, warnings) -> Job:
    a = dict(el.attrib)
    task = str(a.get("TASKTYPE", "Job")).strip()
    appl = str(a.get("APPL_TYPE", "")).strip().upper()
    cmd = a.get("CMDLINE", "")
    if appl and appl not in ("OS", ""):
        jtype = "plugin"
    elif task.lower() == "dummy":
        jtype = "dummy"
    elif task.lower() == "command" and re.match(r"^\s*ctmfw\b", cmd):
        jtype = "filewatcher_create" if re.search(r"\bDELETE\b", cmd, re.I) is None else "filewatcher_delete"
    elif task.lower() == "command":
        jtype = "command"
    elif str(a.get("USE_INSTREAM_JCL", a.get("USE_INSTREAM_SCRIPT", ""))).upper() in ("Y", "1") or task.lower() == "embedded script":
        jtype = "embedded"
    elif task.lower() in ("job", "detached"):
        jtype = "script"
    else:
        jtype = "unknown"
    job = Job(name=a.get("JOBNAME", ""), folder=folder, path=list(path), type=jtype,
              raw_type=f"TASKTYPE={task}" + (f" APPL_TYPE={appl}" if appl else ""), source="xml", raw=a)
    job.host = a.get("NODEID", a.get("HOSTID", a.get("HOST", inherited.get("NODEID", ""))))
    job.run_as = a.get("RUN_AS", a.get("OWNER", inherited.get("RUN_AS", "")))
    job.application = a.get("APPLICATION", inherited.get("APPLICATION", ""))
    job.sub_application = a.get("SUB_APPLICATION", inherited.get("SUB_APPLICATION", ""))
    job.description = a.get("DESCRIPTION", "")
    job.timezone = a.get("TIMEZONE", inherited.get("TIMEZONE", ""))
    job.priority = a.get("PRIORITY", "")
    job.critical = a.get("CRITICAL", "0") in ("1", "Y")
    job.confirm = str(a.get("CONFIRM", "0")) in ("1", "Y")
    job.run_as_dummy = str(a.get("RUN_AS_DUMMY", "")).upper() in ("Y", "1")
    job.order_method = inherited.get("OrderMethod", "")
    job.fields = {"CMDLINE": cmd, "MEMNAME": a.get("MEMNAME", ""), "MEMLIB": a.get("MEMLIB", ""),
                  "INSTREAM": a.get("INSTREAM_SCRIPT", a.get("INSTREAM_JCL", "")), "SCRIPT_FILE_NAME": a.get("SCRIPT_FILE_NAME", ""),
                  "APPL_TYPE": appl, "APPL_FORM": a.get("APPL_FORM", "")}
    own = _when_from_xml(a)
    job.when = _merge_when(inherited.get("When", When()), own)
    job.variables = dict(inherited.get("Variables", {}))
    unknown = sorted(k for k in a if k not in KNOWN_JOB_ATTRS)
    if unknown:
        warnings.append(f"{folder}/{job.name}: XML attributes not read: {', '.join(unknown)}")
    if jtype == "plugin":
        _xml_plugin(job, el, appl)
    rbcs = []
    for c in el:
        tag = c.tag.upper()
        ca = dict(c.attrib)
        if tag in ("VARIABLE", "AUTOEDIT2", "AUTOEDIT"):
            if not ca.get("NAME") and "=" in ca.get("EXP", ""):
                ca["NAME"], ca["VALUE"] = ca["EXP"].split("=", 1)
            job.variables[_norm_name(ca.get("NAME", ""))] = ca.get("VALUE", "")
        elif tag == "INCOND":
            job.wait_for.append(_xml_cond(c))
        elif tag == "OUTCOND":
            sign = ca.get("SIGN", "+").upper()
            cond = Condition(name=ca.get("NAME", ""), date=ca.get("ODATE", "ODAT"))
            (job.add_events if sign in ("+", "ADD") else job.delete_events).append(cond)
        elif tag in ("QUANTITATIVE", "RESOURCE"):
            job.pools.append((ca.get("NAME", ""), int(ca.get("QUANT", ca.get("QUANTITY", "1")) or 1)))
        elif tag == "CONTROL":
            job.locks.append((ca.get("NAME", ""), "Shared" if ca.get("TYPE", "E").upper().startswith("S") else "Exclusive"))
        elif tag == "ON":
            job.on.append(_xml_on(c))
        elif tag == "SHOUT":
            job.notify.append({"type": "Shout:" + ca.get("WHEN", ""), "Message": ca.get("MESSAGE", ""),
                               "Destination": ca.get("DEST", ""), "Time": ca.get("TIME", ""), "Urgency": ca.get("URGENCY", "")})
        elif tag == "RULE_BASED_CALENDARS":
            rbcs.append(ca.get("NAME", ""))
        else:
            warnings.append(f"{folder}/{job.name}: XML element <{c.tag}> not read")
    if rbcs:
        if own.is_empty():
            job.when = When(**job.when.__dict__)
            job.when.month_days, job.when.week_days = [], []
        job.when.rbc_included = rbcs
    if a.get("CYCLIC", "0") in ("1", "Y"):
        ctype = str(a.get("CYCLIC_TYPE", "C")).upper()[:1]
        name = str(a.get("CYCLIC_TYPE", "")).lower()
        ctype = "V" if name in ("intervalsequence", "interval_sequence") else "S" if name.startswith("specific") else "C" if name == "interval" else ctype
        if ctype == "V" or (ctype == "S" and not a.get("CYCLIC_TIMES_SEQUENCE") and a.get("CYCLIC_INTERVAL_SEQUENCE")):
            job.cyclic = {"intervals": _csv(a.get("CYCLIC_INTERVAL_SEQUENCE")), "from": a.get("IND_CYCLIC", "START")}
        elif ctype == "S":
            job.cyclic = {"at": _csv(a.get("CYCLIC_TIMES_SEQUENCE")), "tolerance": a.get("CYCLIC_TOLERANCE", "")}
        else:
            job.cyclic = {**_parse_interval(a.get("INTERVAL", "")), "from": {"S": "Start", "E": "End", "T": "Target"}.get(
                str(a.get("IND_CYCLIC", "S")).upper()[:1], "Start"), "times": a.get("MAXRERUN", "0")}
        if a.get("INTERVAL") and not job.cyclic.get("every") and "every" in job.cyclic:
            warnings.append(f"{folder}/{job.name}: cyclic INTERVAL {a['INTERVAL']!r} could not be read")
    elif str(a.get("MAXRERUN") or "0").isdigit() and int(a.get("MAXRERUN") or 0) > 0:
        job.rerun_limit = {"times": a["MAXRERUN"], "every": _parse_interval(a.get("INTERVAL", "")).get("every", ""),
                           "units": _parse_interval(a.get("INTERVAL", "")).get("units", "Minutes")}
    return job


def _walk_xml_folder(model, el, path, inherited):
    a = dict(el.attrib)
    inh = dict(inherited)
    for k in ("NODEID", "RUN_AS", "APPLICATION", "SUB_APPLICATION", "TIMEZONE"):
        if a.get(k):
            inh[k] = a[k]
    own = _when_from_xml(a)
    inh["When"] = _merge_when(inh.get("When", When()), own)
    folder = model.folders[path[0]]
    vs = dict(inh.get("Variables", {}))
    folder_waits, folder_adds, folder_rbcs = [], [], []
    for c in el:
        tag = c.tag.upper()
        if tag in ("VARIABLE", "AUTOEDIT2"):
            vs[_norm_name(c.attrib.get("NAME", ""))] = c.attrib.get("VALUE", "")
        elif tag == "RULE_BASED_CALENDAR":
            folder.rbcs[c.attrib.get("NAME", "")] = _when_from_xml(dict(c.attrib))
        elif tag == "RULE_BASED_CALENDARS":
            folder_rbcs.append(c.attrib.get("NAME", ""))
        elif tag == "INCOND":
            folder_waits.append(_xml_cond(c))
        elif tag == "OUTCOND" and c.attrib.get("SIGN", "+").upper() in ("+", "ADD"):
            folder_adds.append(Condition(name=c.attrib.get("NAME", ""), date=c.attrib.get("ODATE", "ODAT")))
    if folder_rbcs:
        inh["When"] = When(**inh["When"].__dict__)
        inh["When"].rbc_included = folder_rbcs
    inh["Variables"] = vs
    start = len(model.jobs)
    for c in el:
        tag = c.tag.upper()
        if tag == "JOB":
            model.jobs.append(_job_from_xml(c, path[0], path, inh, model.warnings))
        elif tag in SUB_TAGS:
            sub = c.attrib.get("JOBNAME") or c.attrib.get("FOLDER_NAME") or c.attrib.get("TABLE_NAME") or "SUB"
            folder.sub_folders.append(path + [sub])
            _walk_xml_folder(model, c, path + [sub], inh)
        elif tag in ("VARIABLE", "AUTOEDIT2", "RULE_BASED_CALENDAR", "RULE_BASED_CALENDARS", "INCOND", "OUTCOND"):
            pass
        elif tag in ("QUANTITATIVE", "RESOURCE", "CONTROL"):
            pass                                                     # read below: every job of the folder takes them
        elif tag == "ON" and len(path) == 1:
            folder.on.append(_xml_on(c))
        elif tag == "SHOUT" and len(path) == 1:
            folder.notify.append({"type": "Shout:" + c.attrib.get("WHEN", ""), "Message": c.attrib.get("MESSAGE", ""),
                                  "Destination": c.attrib.get("DEST", ""), "Time": c.attrib.get("TIME", "")})
        elif tag in ("ON", "SHOUT"):
            model.warnings.append(f"{'/'.join(path)}: sub-folder <{c.tag}> is not converted: a sub-folder has no run of its own")
        else:
            model.warnings.append(f"{'/'.join(path)}: XML element <{c.tag}> not read")
    mine = model.jobs[start:]
    for c in el:
        tag, ca = c.tag.upper(), c.attrib
        for j in mine:
            if tag in ("QUANTITATIVE", "RESOURCE"):
                j.pools.append((ca.get("NAME", ""), int(ca.get("QUANT", ca.get("QUANTITY", "1")) or 1)))
            elif tag == "CONTROL":
                j.locks.append((ca.get("NAME", ""), "Shared" if ca.get("TYPE", "E").upper().startswith("S") else "Exclusive"))
    if folder_waits or folder_adds:
        consumers = {c.name for j in mine for c in j.wait_for}
        producers_names = {c.name for j in mine for c in j.add_events}
        internal = consumers & producers_names
        roots = [j for j in mine if not any(c.name in producers_names for c in j.wait_for)]
        terminals = [j for j in mine if not any(c.name in consumers for c in j.add_events)]
        del internal
        for j in roots:
            j.wait_for.extend(copy.copy(e) for e in folder_waits)
        for j in terminals:
            j.add_events.extend(copy.copy(e) for e in folder_adds)


def load_xml(path, model: Model = None) -> Model:
    model = model or Model()
    root = ET.parse(str(path)).getroot()
    model.sources.append(Path(path).name)
    tag = root.tag.upper()
    if tag == "DEFCAL":
        return load_calendars_xml(path, model)
    containers = [root] if tag in FOLDER_TAGS else list(root)
    for el in containers:
        t = el.tag.upper()
        if t not in FOLDER_TAGS:
            model.warnings.append(f"{Path(path).name}: top-level <{el.tag}> not read")
            continue
        a = el.attrib
        name = a.get("FOLDER_NAME") or a.get("TABLE_NAME") or a.get("JOBNAME") or "FOLDER"
        # FOLDER_ORDER_METHOD: SYSTEM = ordered by New Day; empty = no automatic order (manual); any other value is
        # the name of a User Daily job that orders the folder (treated as automatic, with a warning).
        om = str(a.get("FOLDER_ORDER_METHOD", a.get("TABLE_USERDAILY", "SYSTEM"))).strip().upper()
        if om not in ("SYSTEM", ""):
            model.warnings.append(f"{name}: ordered by User Daily {om!r}; converted as ordered at New Day")
        f = Folder(name=name, kind=el.tag, order_method="Manual" if om == "" else "Automatic",
                   server=a.get("DATACENTER", ""), application=a.get("APPLICATION", ""),
                   sub_application=a.get("SUB_APPLICATION", ""), description=a.get("DESCRIPTION", ""))
        f.when = _when_from_xml(dict(a))
        model.folders[name] = f
        _walk_xml_folder(model, el, [name], {"OrderMethod": f.order_method})
    return model


def load_calendars_xml(path, model: Model = None) -> Model:
    """DEFCAL export: <CALENDAR NAME TYPE><YEAR NAME="2026" DAYS="YNNY..."/></CALENDAR>; Y = the calendar includes the day."""
    import datetime as _dt

    model = model or Model()
    root = ET.parse(str(path)).getroot()
    for cal in root.iter():
        if cal.tag.upper() != "CALENDAR":
            continue
        name = cal.attrib.get("NAME", "")
        c = Calendar(name=name, type=cal.attrib.get("TYPE", "Regular"))
        for y in cal:
            if y.tag.upper() != "YEAR":
                continue
            year = int(y.attrib.get("NAME", "0") or 0)
            days = re.sub(r"\s", "", y.attrib.get("DAYS", ""))
            d0 = _dt.date(year, 1, 1)
            for i, ch in enumerate(days):
                day = d0 + _dt.timedelta(days=i)
                if day.year != year:
                    break
                if ch.upper() == "Y":
                    c.dates.append(day.isoformat())
        model.calendars[name] = c
    return model


def load(paths) -> Model:
    """Load any mix of JSON definitions, XML DEFTABLE exports and calendar files into one model."""
    model = Model()
    everything = {}
    for p in paths:                            # a ReferencePath may name a folder of another file
        if Path(p).suffix.lower() == ".json":
            everything.update(json.loads(Path(p).read_text(encoding="utf-8-sig")))
    for p in paths:
        p = Path(p)
        if p.suffix.lower() == ".json":
            load_json(p, model, everything)
        elif p.suffix.lower() == ".xml":
            load_xml(p, model)
        else:
            raise ValueError(f"{p}: expected a .json (Automation API) or .xml (DEFTABLE / DEFCAL) file")
    for ref, users in model.referenced.items():
        f = model.folders.get(ref)
        if f is None:
            continue
        if (f.order_method or "").lower() == "manual" or f.when.is_empty():
            # only a template: its jobs exist as the copies
            model.jobs = [j for j in model.jobs if j.folder != ref]
            del model.folders[ref]
            model.warnings.append(f"{ref}: a template used by {', '.join(users)} through ReferencePath; converted as those copies only")
        else:
            model.warnings.append(f"{ref}: used by {', '.join(users)} through ReferencePath and also ordered by itself: converted both ways, check that it should be")
    return _finish(model)
