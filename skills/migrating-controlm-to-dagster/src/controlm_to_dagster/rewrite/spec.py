"""`analyze`: a facts-only spec per unit (one top-level Control-M folder), for the rewrite route.

The spec is what a worker (Claude, with `dagster-expert` and `dagster-community-components`) needs to write the
folder's Dagster code from scratch without guessing: every job with its type and command / SQL / script text
verbatim, the in-folder order graph, the folder's waits on other folders, schedules (the cron the converter derives
and the criteria it cannot express), resources, retries, On-Do actions, connection profile names (never values),
and what the converter does with each job today. Inferred statements are marked *inferred*.

It also carries the `expected` block the acceptance gates check against (order pairs, crons, pools, retries,
command texts) and the `accounting` list every header docstring must cover.
"""

import json
import re
from collections import OrderedDict

from ..convert import Converter, slug
from ..schedule import specs_for

SECRET_KEYS = re.compile(r"(?i)pass(word)?|secret|token|private.?key|credential|api.?key")
VAR_TOKEN = re.compile(r"%%[\\]*\$?[A-Za-z_@#][A-Za-z0-9_#@$.\\-]*|\$\{\w+\}|\{\{[^}]*\}\}|\{\w+(:[^}]*)?\}|\$\w+")


def norm_command(text: str) -> str:
    """Whitespace and variable references normalised, so `%%ODATE`, `{ds_nodash}` and `${ODATE}` compare equal."""
    t = VAR_TOKEN.sub("<v>", str(text))
    return re.sub(r"\s+", " ", t).strip()


def _when_dict(w) -> dict:
    d = {k: v for k, v in w.__dict__.items() if v not in ("", [], None)}
    return d


def _clean_fields(fields: dict) -> dict:
    out = {}
    for k, v in (fields or {}).items():
        if SECRET_KEYS.search(str(k)):
            out[k] = "<redacted>"
        elif isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v
        else:
            out[k] = json.loads(json.dumps(v, default=str))
    return out


def command_texts(j) -> list[dict]:
    """The texts the rewrite must keep verbatim (or mark `reimplemented`)."""
    f = j.fields or {}
    out = []

    def add(kind, text):
        if text and str(text).strip():
            out.append({"job": j.key, "kind": kind, "text": str(text).replace("\\n", "\n")})

    if j.source == "xml":
        if j.type == "command":
            add("command", f.get("CMDLINE"))
        elif j.type == "embedded":
            add("script", f.get("INSTREAM"))
        elif j.type == "script":
            add("script path", (f.get("MEMLIB", "").rstrip("/") + "/" if f.get("MEMLIB") else "") + f.get("MEMNAME", ""))
        return out
    if j.type == "command":
        add("command", f.get("Command"))
    elif j.type == "script":
        add("script path", (str(f.get("FilePath", "")).rstrip("/\\") + "/" if f.get("FilePath") else "") + str(f.get("FileName", "")))
    elif j.type == "embedded":
        add("script", f.get("Script"))
    elif j.type == "embedded_query":
        add("sql", f.get("Query"))
    elif j.type == "sql_script":
        add("sql file", f.get("SQLScript"))
    elif j.type == "stored_procedure":
        add("stored procedure", f.get("StoredProcedure"))
    return out


def _on_text(st) -> str:
    when = f"status {st.status}" if st.status else f"output matches {st.output!r}" if st.output else "rerun count " + st.reruns
    acts = []
    for a in st.actions:
        fl = {k: v for k, v in a.fields.items() if not k.startswith("_") and not SECRET_KEYS.search(k)}
        acts.append(f"{a.fields.get('_type', a.kind)} {json.dumps(fl, default=str)}")
    return f"on {when}: " + "; ".join(acts)


def build_specs(model, pkg: str = "ctm_migrated", timezone: str = "UTC", new_day: str = "0000") -> tuple[dict, dict]:
    """Return ({unit_id: spec}, estate). Runs the converter to record what it does with each job."""
    c = Converter(model, pkg=pkg, timezone=timezone, new_day=new_day)
    result = c.run()
    items = {i.source: i for i in result.items if i.kind == "job"}
    sched_docs = {}
    for fname in model.folders:
        sched_docs[fname] = [d.attrs for d in c.docs.get(slug(fname), []) if d.typ.rsplit(".", 1)[-1] in ("CronScheduleComponent", "IntervalScheduleComponent")]
    producers = {}
    for j in model.jobs:
        for cond in j.add_events:
            producers.setdefault(cond.name, []).append(j.key)
    specs = {}
    for fname, folder in model.folders.items():
        jobs = [j for j in model.jobs if j.folder == fname]
        if not jobs:
            continue
        uid = slug(fname)
        keys = {j.key for j in jobs}
        job_specs, accounting, commands = [], [], []
        order_pairs, external_waits, retries, pools = [], [], {}, set()
        for j in jobs:
            it = items.get(j.key)
            sr = specs_for(j.when, calendars=model.calendars, rbcs=model.folders[j.folder].rbcs, new_day=new_day, label=j.name, tz=c.job_tz(j)[0]) if not j.when.is_empty() else None
            deps = c.deps.get(j.key, [])
            ups = [{"job": k, "via": cond, "date": date} for k, cond, date in deps]
            for k, cond, date in deps:
                if k in keys:
                    order_pairs.append([k, j.key])
                else:
                    external_waits.append({"job": j.key, "waits_for_job": k, "condition": re.sub(r" \(via Dummy .*\)$", "", cond), "via": cond, "date": date})
            for key, cond, date in c.ext_deps.get(j.key, []):
                external_waits.append({"job": j.key, "waits_for_external": key, "condition": cond, "date": date,
                                       "note": "no job in the export adds this condition"})
            rerun = any(a.kind == "rerun" for st in j.on if st.status != "OK" for a in st.actions)     # a limit alone reruns nothing
            if rerun and j.rerun_limit and str(j.rerun_limit.get("times", "")).isdigit():
                retries[j.key] = int(j.rerun_limit["times"])
            for name, qty in j.pools:
                pools.add(slug(name))
            for name, mode in j.locks:
                pools.add(slug(name))
            cmds = command_texts(j)
            commands.extend(cmds)
            dummy = j.type == "dummy" or j.run_as_dummy
            job_specs.append(OrderedDict([
                ("id", f"job:{j.key}"), ("name", j.name), ("path", "/".join(j.path)), ("type", j.type), ("raw_type", j.raw_type),
                ("description", j.description), ("host", j.host), ("run_as", j.run_as),
                ("application", j.application), ("sub_application", j.sub_application),
                ("fields", _clean_fields(j.fields)), ("commands", [x["text"] for x in cmds]),
                ("variables", {k: ("<redacted>" if SECRET_KEYS.search(k) else v) for k, v in j.variables.items()}),
                ("when", _when_dict(j.when)), ("timezone", j.timezone),
                ("derived_crons", [s.cron for s in sr.specs] if sr else []),
                ("calendar_conditions", sorted({s.calendar_condition for s in sr.specs if s.calendar_condition}) if sr else []),
                ("schedule_caveats", (sr.caveats + ([sr.manual] if sr.manual else [])) if sr else []),
                ("weekdays_and_monthdays_gate", sr.gate_weekdays if sr else []),
                ("upstream", ups), ("wait_for", [c2.__dict__ for c2 in j.wait_for]),
                ("adds_conditions", [c2.__dict__ for c2 in j.add_events]), ("deletes_conditions", [c2.__dict__ for c2 in j.delete_events]),
                ("resources", [{"name": n, "quantity": q} for n, q in j.pools] + [{"name": n, "lock": m} for n, m in j.locks]),
                ("cyclic", j.cyclic), ("rerun", j.rerun_limit), ("confirm", j.confirm), ("critical", j.critical), ("priority", j.priority),
                ("on_do", [_on_text(st) for st in j.on]), ("notify", j.notify), ("order_method", j.order_method),
                ("dummy", dummy),
                ("converter", {"asset": c.asset.get(j.key), "component": it.component if it else "", "status": it.status if it else "",
                               "mode": c.mode.get(j.key, ""), "notes": it.notes if it else []}),
            ]))
            accounting.append({"id": f"job:{j.key}", "what": f"{j.raw_type} job {j.name}" + (" (Dummy: may be dropped)" if dummy else "")})
            for n, st in enumerate(j.on, 1):
                accounting.append({"id": f"on:{j.key}#{n}", "what": _on_text(st)})
            for n, nt in enumerate(j.notify, 1):
                accounting.append({"id": f"notify:{j.key}#{n}", "what": json.dumps(nt, default=str)})
            if j.cyclic:
                accounting.append({"id": f"cyclic:{j.key}", "what": f"cyclic {json.dumps(j.cyclic, default=str)}"})
            if j.confirm:
                accounting.append({"id": f"confirm:{j.key}", "what": "waits for manual confirmation before it starts"})
        conds = sorted({w["condition"] for w in external_waits} | {cn.name for j in jobs for cn in j.add_events if any(cn.name in [w.name for w in o.wait_for] for o in model.jobs if o.folder != fname)})
        for cn in conds:
            accounting.append({"id": f"cond:{cn}", "what": "condition crossing the folder boundary"})
        for r in sorted({n for j in jobs for n, _ in j.pools + j.locks}):
            accounting.append({"id": f"res:{r}", "what": "Control-M resource (quantitative or control)"})
        cals = sorted({x for j in jobs for x in (j.when.month_days_calendar, j.when.week_days_calendar, j.when.confirmation_calendar) if x})
        for cal in cals:
            accounting.append({"id": f"calendar:{cal}", "what": f"calendar ({model.calendars[cal].type if cal in model.calendars else 'not in the export'})"})
        profiles = sorted({str(j.fields.get(k)) for j in jobs for k in ("ConnectionProfile", "ConnectionProfileSrc", "ConnectionProfileDest") if j.fields.get(k)})
        for p in profiles:
            accounting.append({"id": f"profile:{p}", "what": f"connection profile ({model.profiles[p].type if p in model.profiles else 'not in the export'})"})
        schedules = [{"cron": a.get("cron_expression"), "time_zone": a.get("execution_timezone", timezone), "calendar_condition": a.get("calendar_condition", ""),
                      "assets": a.get("asset_keys", [])} for a in sched_docs.get(fname, []) if a.get("cron_expression")]
        intervals = [{"interval": f"{a.get('interval_minutes') or a.get('interval_hours') or ''}", "attrs": {k: v for k, v in a.items() if "interval" in k}}
                     for a in sched_docs.get(fname, []) if not a.get("cron_expression")]
        spec = OrderedDict([
            ("unit", fname), ("unit_id", uid), ("pkg", pkg),
            ("folder", {"kind": folder.kind, "order_method": folder.order_method or "Automatic", "server": folder.server,
                        "application": folder.application, "description": folder.description, "when": _when_dict(folder.when),
                        "sub_folders": ["/".join(p) for p in folder.sub_folders], "rule_based_calendars": {k: _when_dict(v) for k, v in folder.rbcs.items()}}),
            ("server_timezone", timezone), ("new_day", new_day),
            ("jobs", job_specs),
            ("external_waits", external_waits),
            ("profiles", {p: {"type": model.profiles[p].type, "fields": _clean_fields(model.profiles[p].fields)} if p in model.profiles else {"type": "not in the export"} for p in profiles}),
            ("calendars", {cal: ({"type": model.calendars[cal].type, "dates": model.calendars[cal].dates[:400]} if cal in model.calendars else {"type": "not in the export"}) for cal in cals}),
            ("converter_schedules", schedules + intervals),
            ("expected", {
                "order_pairs": order_pairs,
                "schedules": [{"cron": s["cron"], "time_zone": s["time_zone"]} for s in schedules],
                "pools": sorted(pools),
                "retries": retries,
                "commands": commands,
                "external_waits": len(external_waits),
            }),
            ("accounting", accounting),
            ("manifest_units", [f"job:{j.key}" for j in jobs] + [f"folder:{fname}"]),
            ("preserve", [
                "the in-folder order (every earlier-to-later pair in expected.order_pairs)",
                "each command, script and SQL text verbatim, or a header line saying `reimplemented` and why",
                "the derived schedule crons and time zone (expected.schedules); criteria with no cron form are stated in the header",
                "Control-M resources as pools with the same names (the limits go in the header as `dagster instance concurrency set` commands)",
                "retries equal to the job's rerun limit (only for a job with a Rerun action)",
                "connection profiles by name only: never a host, user or password",
            ]),
            ("acceptable_differences", [
                "asset keys, groups and file layout are yours to choose",
                "a Dummy job may be dropped (its order is kept by the jobs around it)",
                "ODATE becomes the run's logical date (the partition or the schedule tick); state where that differs",
                "conditions inside the folder become asset dependencies; conditions across folders become dependencies on the other folder's assets or an automation condition",
                "On-Do mail / shout become run-status sensors, hooks or event_automation rules",
            ]),
            ("converter_summary", {"assets": [c.asset.get(j.key) for j in jobs if c.asset.get(j.key)],
                                   "status": {s: sum(1 for j in jobs if items.get(j.key) and items[j.key].status == s) for s in sorted({i.status for k, i in items.items() if k in keys})}}),
        ])
        specs[uid] = spec
    estate = {"units": {u: {"folder": s["unit"], "jobs": len(s["jobs"]), "external_waits": s["external_waits"]} for u, s in specs.items()},
              "shared_resources": sorted({p for s in specs.values() for p in s["expected"]["pools"] if sum(p in t["expected"]["pools"] for t in specs.values()) > 1}),
              "condition_producers": {k: v for k, v in producers.items()}}
    return specs, estate


def _j(v) -> str:
    return json.dumps(v, default=str, ensure_ascii=False)


def render_spec_md(s: dict) -> str:
    L = [f"# Rewrite spec: Control-M folder `{s['unit']}`", "",
         "Facts only, from the export (inferred statements are marked *inferred*). Source of truth for the rewrite; the converter's project is a reference draft.", "",
         "## Folder", "", f"- kind {s['folder']['kind']}, order method {s['folder']['order_method']}, server `{s['folder']['server'] or '?'}`, "
         f"application `{s['folder']['application'] or '-'}`", f"- server time zone `{s['server_timezone']}`, New Day `{s['new_day']}`"]
    if s["folder"]["sub_folders"]:
        L.append(f"- sub-folders: {', '.join(s['folder']['sub_folders'])}")
    if s["folder"]["when"]:
        L.append(f"- folder When: `{_j(s['folder']['when'])}`")
    if s["folder"]["rule_based_calendars"]:
        L.append(f"- folder rule-based calendars: `{_j(s['folder']['rule_based_calendars'])}`")
    L += ["", "## Jobs", ""]
    for j in s["jobs"]:
        L += [f"### `{j['id']}` ({j['raw_type']})", ""]
        for k in ("path", "description", "host", "run_as", "timezone", "order_method", "priority"):
            if j.get(k):
                L.append(f"- {k}: `{j[k]}`")
        for t in j["commands"]:
            L += ["- text (verbatim):", "", "```", t, "```"]
        other = {k: v for k, v in j["fields"].items() if k not in ("Command", "Script", "Query", "CMDLINE", "INSTREAM")}
        if other:
            L.append(f"- fields: `{_j(other)}`")
        if j["variables"]:
            L.append(f"- variables: `{_j(j['variables'])}`")
        if j["when"]:
            L.append(f"- When: `{_j(j['when'])}`; derived cron(s) {', '.join('`' + c + '`' for c in j['derived_crons']) or 'none'}"
                     + (f"; calendar condition {j['calendar_conditions']}" if j["calendar_conditions"] else ""))
        for cv in j["schedule_caveats"]:
            L.append(f"- schedule: {cv}")
        if j["weekdays_and_monthdays_gate"]:
            L.append(f"- weekdays AND month days: the cron holds the month days; weekdays {j['weekdays_and_monthdays_gate']} (0 = Sunday) must be enforced on the job")
        if j["upstream"]:
            L.append("- runs after: " + "; ".join(f"`{u['job']}` ({u['via']}, {u['date']})" for u in j["upstream"]))
        if j["wait_for"]:
            L.append(f"- waits for conditions: `{_j(j['wait_for'])}`")
        if j["adds_conditions"]:
            L.append(f"- adds on OK: {', '.join(c['name'] + ' ' + c['date'] for c in j['adds_conditions'])}")
        if j["deletes_conditions"]:
            L.append(f"- deletes on OK: {', '.join(c['name'] for c in j['deletes_conditions'])}")
        if j["resources"]:
            L.append(f"- resources: `{_j(j['resources'])}`")
        for k in ("cyclic", "rerun", "notify"):
            if j.get(k):
                L.append(f"- {k}: `{_j(j[k])}`")
        if j["confirm"]:
            L.append("- Confirm: waits for an operator before starting")
        for o in j["on_do"]:
            L.append(f"- {o}")
        cv = j["converter"]
        L.append(f"- converter today: {cv['status'] or '-'}, `{cv['component'] or '-'}` asset `{cv['asset']}` ({cv['mode'] or '-'})"
                 + ("".join(f"\n  - {n}" for n in cv["notes"]) if cv["notes"] else ""))
        L.append("")
    L += ["## Order inside the folder", ""]
    L += [f"- `{a}` -> `{b}`" for a, b in s["expected"]["order_pairs"]] or ["- none"]
    L += ["", "## Waits on other folders and conditions", ""]
    L += [f"- `{w['job']}` waits for {('job `' + w['waits_for_job'] + '`') if 'waits_for_job' in w else ('`' + w['waits_for_external'] + '` (' + w['note'] + ')')} via {w['condition']} ({w['date']})"
          for w in s["external_waits"]] or ["- none"]
    L += ["", "## Schedules the converter derives", ""]
    L += [f"- `{_j(x)}`" for x in s["converter_schedules"]] or ["- none (manual or rule-driven)"]
    if s["profiles"]:
        L += ["", "## Connection profiles (names and types only)", ""] + [f"- `{p}`: {_j(v)}" for p, v in s["profiles"].items()]
    if s["calendars"]:
        L += ["", "## Calendars", ""] + [f"- `{c}`: {v['type']}, {len(v.get('dates', []))} date(s)" for c, v in s["calendars"].items()]
    L += ["", "## What must be preserved", ""] + [f"- {p}" for p in s["preserve"]]
    L += ["", "## Acceptable differences", ""] + [f"- {p}" for p in s["acceptable_differences"]]
    L += ["", "## Objects the header docstring must account for", ""] + [f"- `{a['id']}`: {a['what']}" for a in s["accounting"]]
    L += ["", "## What the gates expect", "", f"```json\n{json.dumps(s['expected'], indent=2, default=str)}\n```", ""]
    return "\n".join(L)


def render_estate_md(estate: dict, specs: dict) -> str:
    L = ["# Control-M estate: how the folders relate", "", "| Unit | Folder | Jobs | Waits on other folders |", "|---|---|---|---|"]
    for u, e in estate["units"].items():
        L.append(f"| `{u}` | {e['folder']} | {e['jobs']} | {len(e['external_waits'])} |")
    L += ["", "## Cross-folder waits", ""]
    for u, e in estate["units"].items():
        for w in e["external_waits"]:
            L.append(f"- `{w['job']}` <- {w.get('waits_for_job') or w.get('waits_for_external')} ({w['condition']})")
    L += ["", "## Resources shared by several folders", ""] + ([f"- `{p}`" for p in estate["shared_resources"]] or ["- none"])
    L += ["", "Rewrite a folder that others wait on first, or keep its converter output, so the waiting folder can depend on real asset keys.", ""]
    return "\n".join(L)
