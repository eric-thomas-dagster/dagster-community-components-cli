"""Rewrite specs for Azure Data Factory, Azure Synapse and Microsoft Fabric Data Factory pipelines: one unit per pipeline, read from the same model the converter reads
(`loader.load`, which normalises Synapse and Fabric to it), so a spec says nothing the converter could not see. Secrets were dropped when the model was loaded."""
from __future__ import annotations

import copy
import re

from ..convert import Result, WINDOWS_TZ, convert, ls_env, recurrence_to_cron, slug, window_cron
from ..families import SQL_LS, SQL_SINKS, SQL_SOURCES
from ..model import Activity, Factory, Pipeline, parse_activities
from .spec import account, add_text, new_spec

NESTED = ("activities", "ifTrueActivities", "ifFalseActivities", "defaultActivities")
LOCAL = {"SetVariable", "AppendVariable", "Filter", "Wait"}
CONTAINERS = {"ForEach", "IfCondition", "Switch", "Until"}
SQL_TYPES = {"Script", "Lookup", "Copy"}
PROCS = {"SqlServerStoredProcedure", "SqlPoolStoredProcedure"}
PLATFORM_NAMES = {"synapse": "Azure Synapse", "fabric": "Microsoft Fabric Data Factory", "": "Azure Data Factory"}


def platform_of(f: Factory) -> dict:
    name = PLATFORM_NAMES.get((f.platforms or [""])[0], "Azure Data Factory")
    return {"name": name, "cli": "adf-to-dagster", "caveat": "ADF-CAVEAT", "caveat_fn": "adf_caveat", "conn_prefix": "ADF_CONN_", "object_word": "activity", "object_plural": "activities"}


def _literal(v) -> str | None:
    return v if isinstance(v, str) and v.strip() and not v.lstrip().startswith("@") else None


def _children(a: Activity):
    tp = a.props if isinstance(a.props, dict) else {}
    for k in NESTED:
        yield from parse_activities(tp.get(k))
    for c in tp.get("cases") or []:
        if isinstance(c, dict):
            yield from parse_activities(c.get("activities"))


def _walk(acts: list[Activity], parent: str = ""):
    for a in acts:
        yield a, parent
        yield from _walk(list(_children(a)), a.name)


def _datasets_ls(f: Factory, a: Activity) -> list[str]:
    out = []
    for ref in (a.inputs or []) + (a.outputs or []):
        ds = f.datasets.get((ref or {}).get("referenceName", ""))
        if ds and ds.linked_service:
            out.append(ds.linked_service)
    tp = a.props if isinstance(a.props, dict) else {}
    ds = f.datasets.get(((tp.get("dataset") or {}) if isinstance(tp.get("dataset"), dict) else {}).get("referenceName", ""))
    if ds and ds.linked_service:
        out.append(ds.linked_service)
    return out


LOCATION = ("relativeUrl", "folderPath", "fileName", "tableName", "table", "schema", "wildcardFolderPath", "wildcardFileName", "fileSystem", "container", "bucketName", "key")


def _location(props: dict) -> dict:
    """The literal location fields of a dataset (its typeProperties and its location block)."""
    out = {}
    for src in (props, props.get("location") if isinstance(props.get("location"), dict) else {}):
        for k in LOCATION:
            if isinstance(src.get(k), str) and src[k].strip():
                out[k] = src[k]
    return out


def _dataset_refs(a: Activity) -> list[str]:
    tp = a.props if isinstance(a.props, dict) else {}
    refs = [x.get("referenceName") for x in (a.inputs or []) + (a.outputs or []) if isinstance(x, dict)]
    if isinstance(tp.get("dataset"), dict):
        refs.append(tp["dataset"].get("referenceName"))
    return [r for r in refs if r]


def _facts(a: Activity, f: Factory | None = None) -> dict:
    tp = copy.deepcopy(a.props) if isinstance(a.props, dict) else {"unresolved": a.props}
    for k in NESTED:
        if k in tp:
            tp[k] = [x.get("name") for x in tp[k] if isinstance(x, dict)]
    if isinstance(tp.get("cases"), list):
        tp["cases"] = [{"value": c.get("value"), "activities": [x.get("name") for x in c.get("activities") or [] if isinstance(x, dict)]} for c in tp["cases"] if isinstance(c, dict)]
    out = {"typeProperties": tp}
    if a.depends_on:
        out["dependsOn"] = [{"activity": d, "conditions": c} for d, c in a.depends_on]
    if a.policy:
        out["policy"] = a.policy
    if a.linked_service:
        out["linkedService"] = a.linked_service
    if a.inputs or a.outputs:
        out["datasets"] = {"inputs": [x.get("referenceName") for x in a.inputs or []], "outputs": [x.get("referenceName") for x in a.outputs or []]}
    if a.description:
        out["description"] = a.description
    if f is not None:
        defs = {r: {"type": f.datasets[r].type, "linked_service": f.datasets[r].linked_service, "typeProperties": f.datasets[r].props,
                    **({"parameters": f.datasets[r].parameters} if f.datasets[r].parameters else {})} for r in _dataset_refs(a) if r in f.datasets}
        if defs:
            out["dataset_definitions"] = defs
    return out


def _texts(spec: dict, a: Activity, f: Factory | None = None) -> None:
    tp = a.props if isinstance(a.props, dict) else {}
    t = a.type
    for r in _dataset_refs(a) if f is not None else []:
        ds = f.datasets.get(r)
        loc = _location(ds.props) if ds else {}
        if "schema" in loc and ("table" in loc or "tableName" in loc):          # one text: schema.table (a bare schema name says nothing)
            loc[("table" if "table" in loc else "tableName")] = loc.pop("schema") + "." + loc.get("table", loc.get("tableName"))
        loc.pop("schema", None)
        for k, v in loc.items():
            if (lit := _literal(v)):
                add_text(spec, a.name, "location", lit)
    if t == "Script":
        for sc in tp.get("scripts") or []:
            if isinstance(sc, dict) and (s := _literal(sc.get("text"))):
                add_text(spec, a.name, "sql", s)
    if t in ("SqlServerStoredProcedure", "SqlPoolStoredProcedure") and (s := _literal(tp.get("storedProcedureName"))):
        add_text(spec, a.name, "procedure", s)
    for side in ("source",):
        src = tp.get(side) if isinstance(tp.get(side), dict) else {}
        for k in ("sqlReaderQuery", "query", "sqlReaderStoredProcedureName"):
            if s := _literal(src.get(k)):
                add_text(spec, a.name, "sql" if k != "sqlReaderStoredProcedureName" else "procedure", s)
    sink = tp.get("sink") if isinstance(tp.get("sink"), dict) else {}
    for k in ("preCopyScript", "sqlWriterStoredProcedureName"):
        if s := _literal(sink.get(k)):
            add_text(spec, a.name, "sql" if k == "preCopyScript" else "procedure", s)
    if t in ("WebActivity", "WebHook", "Teams") and (s := _literal(tp.get("url"))):
        add_text(spec, a.name, "url", s)
    for k in ("notebookPath", "pythonFile", "mainClassName", "itemName"):
        if s := _literal(tp.get(k)):
            add_text(spec, a.name, "path" if k != "itemName" else "item", s)
    for k in ("notebook", "sparkJob", "dataflow"):
        ref = tp.get(k) if isinstance(tp.get(k), dict) else {}
        if s := _literal(ref.get("referenceName")):
            add_text(spec, a.name, "item", s)


def _external(f: Factory, a: Activity, conns: list[str], kids: list[tuple[bool, str]]) -> tuple[bool, str]:
    t = a.type
    if t == "Fail":
        return True, "a Fail activity fails the run by design"
    if t in LOCAL:
        return False, ""
    if t in CONTAINERS:
        bad = sorted({why for ext, why in kids if ext})
        return (bool(bad), "; ".join(bad))
    if t == "ExecutePipeline":
        return True, "runs another pipeline (materialize it with that pipeline's unit)"
    if t in PROCS:
        return True, "a stored procedure exists only in the source database" if conns else "the activity names no connection"
    tp = a.props if isinstance(a.props, dict) else {}
    if t in ("Copy", "Lookup"):
        src = (tp.get("source") or {}) if isinstance(tp.get("source"), dict) else {}
        if src.get("sqlReaderStoredProcedureName"):
            return True, "reads through a stored procedure, which exists only in the source database"
        if src.get("type") not in SQL_SOURCES or (t == "Copy" and ((tp.get("sink") or {}).get("type") if isinstance(tp.get("sink"), dict) else None) not in SQL_SINKS):
            return True, f"{t} from {src.get('type') or 'an unknown source'}" + (f" to {(tp.get('sink') or {}).get('type')}" if t == "Copy" else "") + " is not SQL to SQL"
    if t in SQL_TYPES and not conns:
        return True, "the activity names no connection"
    if t in SQL_TYPES and conns and all((f.linked_services.get(c) and f.linked_services[c].type in SQL_LS) for c in conns):
        return False, ""
    if t in SQL_TYPES and conns:
        return True, f"{t} against a non-SQL store ({', '.join(sorted({f.linked_services[c].type for c in conns if c in f.linked_services}))})"
    return True, f"calls an external service ({t})"


def build_specs(f: Factory, only: tuple[str, ...] = (), manifest: dict | None = None, result: Result | None = None) -> list[dict]:
    plat = platform_of(f)
    result = result or convert(f)
    meta = result.meta.get("pipelines", {})
    if manifest is None:
        from ..manifest import build_manifest
        manifest = build_manifest(result)
    specs = []
    for p in f.pipelines.values():
        if only and p.name not in only:
            continue
        specs.append(_pipeline_spec(f, p, plat, meta.get(p.name, {}), result, manifest))
    return specs


def _pipeline_spec(f: Factory, p: Pipeline, plat: dict, pm: dict, result: Result, manifest: dict) -> dict:
    spec = new_spec(p.name, slug(p.name), "pipeline", f"pipeline/{p.name}", plat)
    spec["parameters"] = [{"name": k, "type": v.get("type", ""), **({} if str(v.get("type", "")).lower().startswith("secure") else {"default": v.get("defaultValue")})}
                          for k, v in p.parameters.items()]
    spec["variables"] = [{"name": k, "type": v.get("type", ""), "default": v.get("defaultValue")} for k, v in p.variables.items()]
    walked = list(_walk(p.activities))
    used_ls: dict[str, str] = {}
    ext_of: dict[str, tuple[bool, str]] = {}
    for a, parent in reversed(walked):                 # children first, so a container knows whether its body is external
        conns = [c for c in [a.linked_service, *_datasets_ls(f, a)] if c]
        kids = [ext_of[c.name] for c in _children(a) if c.name in ext_of]
        ext_of[a.name] = _external(f, a, conns, kids)
    for a, parent in walked:
        conns = [c for c in [a.linked_service, *_datasets_ls(f, a)] if c]
        for c in conns:
            used_ls[c] = f.linked_services[c].type if c in f.linked_services else "unknown"
        pol = a.policy or {}
        retries = int(pol.get("retry") or 0) if str(pol.get("retry", "0")).isdigit() else 0
        ext, why = ext_of[a.name]
        spec["steps"].append({"id": a.name, "type": a.type, "parent": parent, "connection": conns[0] if conns else "", "retries": retries,
                              "timeout": pol.get("timeout", ""), "inactive": a.inactive, "external": ext, "why_external": why, "facts": _facts(a, f)})
        account(spec, a.name, "activity", f"{a.type}" + (f" inside {parent}" if parent else "") + (f" (inactive, marked {a.inactive})" if a.inactive else ""))
        _texts(spec, a, f)
        for dep, conds in a.depends_on:
            cond = "/".join(conds) or "Succeeded"
            spec["order_pairs"].append([dep, a.name, cond])
            if cond != "Succeeded":
                spec["must_mention"].append({"what": f"`{a.name}` runs when `{dep}` ends {cond}", "pattern": re.escape(a.name) + r".*(fail|complet|skip|either|always|outcome|except|sensor|hook)"})
        if retries:
            spec["must_preserve"].append(f"`{a.name}` is retried {retries} time(s)" + (f", {pol.get('retryIntervalInSeconds')} s apart" if pol.get("retryIntervalInSeconds") else ""))
        if a.inactive:
            spec["must_preserve"].append(f"`{a.name}` is inactive in the source and counts as {a.inactive} (it may be dropped, or kept disabled)")
    for name, typ in sorted(used_ls.items()):
        spec["connections"].append({"name": name, "type": typ, "env": ls_env(name), "sql": typ in SQL_LS})
        account(spec, name, "linked service", f"{typ} connection, read from `{ls_env(name)}`" if typ in SQL_LS else f"{typ} connection (settings from the environment)")
    for t in f.triggers.values():
        refs = [r for r in t.pipelines if (r or {}).get("name") == p.name]
        if not refs:
            continue
        account(spec, t.name, "trigger", f"{t.type}" + (f", {t.state}" if t.state else ""))
        if t.type == "ScheduleTrigger":
            rec = t.props.get("recurrence") or {}
            cron, notes = recurrence_to_cron(rec)
            tzname = rec.get("timeZone", "UTC")
            tz = WINDOWS_TZ.get(tzname) or (tzname if "/" in tzname or tzname == "UTC" else "UTC")
            if tz == "UTC" and tzname not in ("UTC", "Coordinated Universal Time"):
                spec["inferred"].append(f"time zone {tzname!r} of trigger {t.name} is not mapped; UTC assumed")
            spec["schedules"].append({"name": t.name, "cron": cron, "time_zone": tz, "untranslatable": [] if cron else (notes or ["no cron form"]), "state": t.state,
                                      "notes": notes, "parameters": (refs[0] or {}).get("parameters") or {}})
        elif t.type == "TumblingWindowTrigger":
            cron, notes = window_cron(t.props)
            spec["schedules"].append({"name": t.name, "cron": cron, "time_zone": "UTC", "untranslatable": [] if cron else (notes or ["no cron form"]), "state": t.state,
                                      "notes": notes, "window": {k: t.props.get(k) for k in ("frequency", "interval", "startTime", "delay", "maxConcurrency", "retryPolicy") if k in t.props}})
            spec["must_preserve"].append(f"trigger {t.name} runs once per window ({t.props.get('frequency')} x {t.props.get('interval')}) with windowStart / windowEnd: a time-window partition")
            spec["must_mention"].append({"what": f"the windows of tumbling window trigger {t.name}", "pattern": r"partition|window"})
        else:
            spec["events"].append({"id": t.name, "type": t.type, "facts": {k: v for k, v in t.props.items() if k not in ("pipelines",)}})
    if p.concurrency:
        spec["must_preserve"].append(f"at most {p.concurrency} run(s) of the pipeline at a time (`concurrency`)")
        spec["must_mention"].append({"what": f"pipeline concurrency {p.concurrency}", "pattern": r"concurren"})
    if spec["parameters"]:
        spec["must_preserve"].append("parameters keep their names and defaults, and a trigger's literal parameter values are passed")
    spec["acceptable"] += ["asset keys, groups and module layout are yours", "steps that only prepare one output may be folded into it",
                           "the converter's runtime helpers (expression evaluation, dry run) need not be reproduced: write plain Python for the expressions in the spec"]
    for n in p.notes:
        spec["inferred"].append("loader note: " + n)
    # what the converter does today
    item = next((i for i in result.items if i.kind == "pipeline" and i.source == p.name), None)
    stubs = [f"{t} '{n}': {r}" for t, n, r in pm.get("stubs", [])]
    top = pm.get("activity_assets", {})
    call_assets: dict[str, list[str]] = {}
    for a, parent in walked:
        root = a.name
        parents = {x.name: par for x, par in walked}
        while parents.get(root):
            root = parents[root]
        if root in top:
            call_assets[a.name] = [top[root]]
    spec["converter"] = {"disposition": "stubbed" if stubs else (item.caveat or "converted") if item else "not converted", "stubbed": stubs,
                         "degraded": [n for n in (item.notes if item and item.caveat == "degraded" else [])][:12], "call_assets": call_assets,
                         "assets": sorted({k for v in call_assets.values() for k in v})}
    spec["manifest_units"] = [u["id"] for u in manifest.get("units", []) if u.get("kind") == "pipeline" and u.get("source") == p.name]
    return spec
