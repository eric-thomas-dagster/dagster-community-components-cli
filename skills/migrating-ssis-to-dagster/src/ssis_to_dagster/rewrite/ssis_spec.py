"""Rewrite specs for SSIS packages: one unit per package, read from the same model the converter reads (`parser.load`), so a spec says nothing the converter could not
see. Secrets (passwords in connection strings, sensitive parameter values) were dropped when the project was loaded.

Steps are the control-flow tasks and containers, every data flow component, and the tasks of every event handler, with a path id: `Load Products` (a top-level task),
`Keep Three Days/Purge Log Day` (a task in a container), `Load Products/Products File` (a data flow component), `OnError/Log Error` (a task of the package's OnError
handler), `Load Products/OnError/Log Error` (a task's own handler)."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from adf_to_dagster.rewrite.spec import account, add_text, new_spec

from .. import convert as C
from ..model import Component, Executable, Package, Project

PLATFORM = {"name": "SSIS", "cli": "ssis-to-dagster", "caveat": "SSIS-CAVEAT", "caveat_fn": "SsisCaveat", "conn_prefix": "SSIS_CONN_", "object_word": "task",
            "object_plural": "tasks and data flow components"}
SQL_KINDS = {"OLEDB", "ADO.NET", "ODBC"}
FILE_KINDS = {"FILE", "FLATFILE", "EXCEL", "MULTIFLATFILE", "MULTIFILE"}
CONTAINERS = {"Sequence", "ForLoop", "ForEach", "Package"}
LOCAL_TASKS = {"Expression"}
CONSTRAINT = {0: "Success", 1: "Failure", 2: "Completion"}
SOURCES = ("Source",)
DESTS = ("Destination",)
PROC = re.compile(r"(?is)^\s*(exec|execute|call)\b|\{\s*call\b")

IDIOMS = [
    "- **An Execute SQL Task is a `SqlAssetComponent`** (`sql_asset`) with the statement verbatim. `?` parameter markers stay as they are, with the mapped variables as a positional "
    "`parameters` list (sqlite3 and pyodbc use the qmark style); a result set written to a variable is `fetch_last_statement_rows` + `expose_rows_as_output`, read downstream.",
    "- **A data flow is one asset, not one per component.** Read with the source's SQL verbatim (pandas `read_sql`, or `sql_to_database_asset` for a SQL-to-SQL copy across "
    "databases, or one INSERT ... SELECT when source and destination share a database); transformations (Derived Column, Lookup, Aggregate, Pivot, Conditional Split, Sort) are "
    "pandas; a destination is a write (`to_sql`, `dataframe_to_csv`, `dataframe_to_excel`). Account for every component on its own header line (`folded into` the data flow's asset).",
    "- **Precedence constraints are asset dependencies when they mean Success.** A Failure constraint (`On failure, run X`) is a `run_failure_sensor` filtered to the step "
    "that failed, or the asset's own except branch when the failure is handled inside the step; a Completion constraint runs either way (`deps` plus a non-failing upstream, or "
    "the same sensor plus the dependency); an expression constraint is a branch in Python or `conditional_route`-style logic. Say which in the header.",
    "- **An event handler is a hook or a sensor.** OnError / OnTaskFailed of the package is a `run_failure_sensor` (or a failure hook on the job); OnPostExecute is a run status "
    "sensor on success. System variables it reads (`System::SourceName`, `System::ErrorDescription`) come from the failure event.",
    "- **A Script Task or Script Component is ported to Python**, not called: the C# source is in the spec's facts. Read/write variables become function arguments and return "
    "values; say what was not reproduced (Dts.Events, transactions).",
    "- **Execute Package Task (project reference) is a dependency on that package's unit**, not a nested run: the called package is its own unit; materialize it upstream.",
    "- **Parameters are run config** (`dg.Config`) with the same names and defaults; a sensitive parameter is an environment variable (`EnvVar`), never a default. An SSISDB "
    "environment's values are deployment settings: environment variables, one per referenced parameter.",
    "- **Connection managers are environment variables**: `SSIS_CONN_<NAME>` holds a SQLAlchemy URL for OLE DB / ADO.NET / ODBC (Windows authentication goes in the URL); a file "
    "connection's path is a literal from the spec or a config field. An SMTP connection is `SMTPResourceComponent` + `email_send_asset`, or `smtplib` in a sensor.",
    "- **SQL Agent schedules are not in the packages.** Add a schedule only if the user gives you the job's schedule; otherwise say there is none.",
]


def _kind_of(c: Component) -> str:
    if c.cls.endswith(SOURCES):
        return "source"
    if c.cls.endswith(DESTS):
        return "destination"
    return "transformation"


def _ids(pkg: Package) -> tuple[list[tuple[str, Executable, str]], dict[str, str], dict[str, tuple[str, str]]]:
    """[(id, executable, parent id)] in document order, refId -> id, and for each task of an event handler (scope id, event)."""
    out, by_ref, handler_of = [], {}, {}

    def walk(e: Executable, eid: str, parent: str, handler: tuple[str, str] | None):
        if eid:
            out.append((eid, e, parent))
            if handler:
                handler_of[eid] = handler
        by_ref[e.ref] = eid
        for c in e.children:
            walk(c, f"{eid}/{c.name}" if eid else c.name, eid, handler)
        for ev, h in e.handlers.items():
            hid = f"{eid}/{ev}" if eid else ev
            by_ref[h.ref] = hid
            for c in h.children:
                walk(c, f"{hid}/{c.name}", hid, (eid, ev))
    walk(pkg.root, "", "", None)
    return out, by_ref, handler_of


def _conn_name(proj: Project, pkg: Package, ref: str) -> tuple[str, str]:
    cm = proj.conn(ref, pkg)
    return (cm.name, cm.kind) if cm else (ref or "", "")


def _comp_conns(proj: Project, pkg: Package, c: Component) -> list[tuple[str, str]]:
    return [_conn_name(proj, pkg, v) for v in c.connections.values() if v]


def _script_source(e: Executable) -> str:
    return e.props.get("source", "") if isinstance(e.props.get("source"), str) else ""


def _task_connections(proj: Project, pkg: Package, e: Executable) -> list[tuple[str, str]]:
    out = []
    for k in ("Connection", "SMTPServer", "Source", "Destination", "FtpConnection", "Connection Manager"):
        v = e.props.get(k)
        if isinstance(v, str) and v.strip():
            cm = proj.conn(v, pkg)
            if cm:
                out.append((cm.name, cm.kind))
    return out


def _external_task(proj: Project, pkg: Package, e: Executable, conns: list[tuple[str, str]], kids: list[tuple[bool, str]]) -> tuple[bool, str]:
    k = e.kind
    if k in CONTAINERS:
        bad = sorted({why for ext, why in kids if ext})
        return bool(bad), "; ".join(bad)
    if k in LOCAL_TASKS:
        return False, ""
    if k == "ExecuteSQL":
        if e.props.get("SqlStatementSourceType", "DirectInput") not in ("DirectInput", "", None):
            return True, "the statement is read from a variable or a file at run time"
        if PROC.search(e.props.get("SqlStatementSource", "") or ""):
            return True, "a stored procedure exists only in the source database"
        if not conns:
            return True, "the task names no connection"
        if all(kind in SQL_KINDS for _, kind in conns):
            return False, ""
        return True, f"Execute SQL against a {conns[0][1]} connection"
    if k == "DataFlow":
        bad = sorted({why for ext, why in kids if ext})
        return bool(bad), "; ".join(bad)
    if k == "Script":
        return True, "runs C# or VB code (ported by hand, checked on your own data)"
    if k == "ExecutePackage":
        return True, "runs another package (materialize it with that package's unit)"
    return True, {"SendMail": "sends mail", "Ftp": "uses an FTP server", "FileSystem": "moves or deletes files", "ExecuteProcess": "runs a program",
                  "BulkInsert": "loads a file"}.get(k, f"calls an external system ({k})")


def _external_component(c: Component, conns: list[tuple[str, str]]) -> tuple[bool, str]:
    role = _kind_of(c)
    if "Script" in c.cls:
        return True, "a Script Component runs C# or VB code"
    if role in ("source", "destination") or conns:
        if not conns:
            return True, f"{c.cls} names no connection"
        bad = [f"{kind} {name}" for name, kind in conns if kind not in SQL_KINDS]
        if bad:
            return True, f"{'reads' if role == 'source' else 'writes'} {', '.join(bad)}"
    return False, ""


def _facts_task(proj: Project, pkg: Package, e: Executable) -> dict:
    props = {k: v for k, v in e.props.items() if k not in ("source", "source_name")}
    for k in ("params", "results"):
        if isinstance(props.get(k), str) and props[k].startswith("["):
            try:
                props[k] = ast.literal_eval(props[k])
            except (ValueError, SyntaxError):
                pass
    for k in ("Connection", "SMTPServer"):
        if isinstance(props.get(k), str) and proj.conn(props[k], pkg):
            props[k] = proj.conn(props[k], pkg).name
    out = {"properties": props}
    if e.expressions:
        out["property_expressions"] = e.expressions
    if _script_source(e):
        out["script"] = {"language": e.props.get("Language", ""), "file": e.props.get("source_name", ""), "source": _script_source(e)}
    if e.variables:
        out["variables"] = [{"name": v.qname, "value": v.value, **({"expression": v.expression} if v.expression else {})} for v in e.variables]
    if e.disabled:
        out["disabled"] = True
    if e.max_errors != 1:
        out["MaximumErrorCount"] = e.max_errors
    if e.fail_package_on_failure:
        out["FailPackageOnFailure"] = True
    if e.description:
        out["description"] = e.description
    return out


def _facts_component(proj: Project, pkg: Package, c: Component) -> dict:
    out = {"class": c.cls, "properties": {k: v for k, v in c.props.items() if v not in ("", None)}}
    if c.connections:
        out["connections"] = {k: _conn_name(proj, pkg, v)[0] for k, v in c.connections.items()}
    for side in ("inputs", "outputs"):
        ports = getattr(c, side)
        if ports:
            out[side] = [{"name": p.name, **({"error_output": True} if p.is_error else {}), "columns": [
                {"name": col.name, "type": col.dtype, **({"length": col.length} if col.length else {}),
                 **({k: v for k, v in col.props.items() if k in ("Expression", "FriendlyExpression", "PivotUsage", "PivotKeyValue", "SourceColumn", "AggregationType",
                                                                  "SortKeyPosition", "JoinToReferenceColumn", "CopyFromReferenceColumn")})} for col in p.columns]}
                for p in ports]
    return out


def _texts_task(spec: dict, sid: str, proj: Project, pkg: Package, e: Executable) -> None:
    p = e.props
    if e.kind == "ExecuteSQL" and p.get("SqlStatementSourceType", "DirectInput") in ("DirectInput", "", None):
        add_text(spec, sid, "sql", p.get("SqlStatementSource", ""))
    if e.kind == "ExecuteProcess":
        add_text(spec, sid, "command", " ".join(x for x in (p.get("Executable", ""), p.get("Arguments", "")) if x))
    if e.kind == "ExecutePackage":
        add_text(spec, sid, "package", p.get("PackageName", ""))
    if e.kind == "SendMail":
        for k in ("To", "CC"):
            for addr in re.split(r"[;,]", p.get(k, "") or ""):
                add_text(spec, sid, "recipient", addr.strip())
    if e.kind == "FileSystem":
        for k in ("Source", "Destination"):
            v = p.get(k, "")
            if v and not proj.conn(v, pkg) and not v.startswith("{"):
                add_text(spec, sid, "path", v)


def _texts_component(spec: dict, sid: str, proj: Project, pkg: Package, c: Component) -> None:
    p = c.props
    if p.get("SqlCommand") and str(p.get("AccessMode", "")) in ("2", ""):
        add_text(spec, sid, "sql", p["SqlCommand"])
    elif p.get("SqlCommand") and "Command" in c.cls:
        add_text(spec, sid, "sql", p["SqlCommand"])
    if p.get("OpenRowset") and str(p.get("AccessMode", "0")) in ("0", "3"):
        add_text(spec, sid, "table", p["OpenRowset"])
    if p.get("TableOrViewName"):
        add_text(spec, sid, "table", p["TableOrViewName"])
    for ref in c.connections.values():
        cm = proj.conn(ref, pkg)
        if cm and cm.kind in FILE_KINDS:
            path = cm.conn_str
            m = re.search(r"Data Source=([^;]+)", path, re.I)
            add_text(spec, sid, "path", m.group(1) if m else path)


def build_specs(proj: Project, only: tuple[str, ...] = (), manifest: dict | None = None, results: list | None = None) -> list[dict]:
    results = results if results is not None else C.convert(proj)
    if manifest is None:
        manifest = C.build_manifest(proj, results)
    by_file = {r.package.file: r for r in results}
    specs = []
    for f in sorted(proj.packages):
        pkg = proj.packages[f]
        r = by_file.get(f)
        uid = r.slug if r else C.slug(pkg.name)
        if only and pkg.name not in only and uid not in only and f not in only:
            continue
        specs.append(_package_spec(proj, pkg, uid, r, manifest))
    return specs


def _package_spec(proj: Project, pkg: Package, uid: str, r, manifest: dict) -> dict:
    spec = new_spec(pkg.name, uid, "package", f"{Path(proj.source).name}/{pkg.file}" if proj.source else pkg.file, PLATFORM)
    for x in proj.params + pkg.params:
        spec["parameters"].append({"name": x.qname, "type": str(x.dtype), **({"sensitive": True} if x.sensitive else {"default": x.value}), **({"required": True} if x.required else {})})
    spec["variables"] = [{"name": v.qname, "type": str(v.dtype), "default": v.value, **({"expression": v.expression} if v.expression else {})} for v in pkg.variables]
    walked, by_ref, handler_of = _ids(pkg)
    used: dict[str, str] = {}
    ext_of: dict[str, tuple[bool, str]] = {}
    comp_rows: dict[str, list] = {}
    # data flow components first: a data flow is external when one of its components is
    for sid, e, parent in walked:
        if e.kind == "DataFlow" and e.dataflow:
            rows = []
            for c in e.dataflow.components.values():
                conns = _comp_conns(proj, pkg, c)
                rows.append((f"{sid}/{c.name}", c, conns, _external_component(c, conns)))
            comp_rows[sid] = rows
    for sid, e, parent in reversed(walked):
        conns = _task_connections(proj, pkg, e)
        kids = [ext_of[k] for k, _, par in walked if par == sid and k in ext_of] + [x[3] for x in comp_rows.get(sid, [])]
        ext_of[sid] = _external_task(proj, pkg, e, conns, kids)
    for sid, e, parent in walked:
        conns = _task_connections(proj, pkg, e)
        if e.kind == "DataFlow":
            conns = [x for row in comp_rows.get(sid, []) for x in row[2]]
        for name, kind in conns:
            used[name] = kind
        ext, why = ext_of[sid]
        spec["steps"].append({"id": sid, "type": e.kind, "parent": parent, "connection": next((n for n, k in conns if k in SQL_KINDS), conns[0][0] if conns else ""),
                              "retries": 0, "timeout": "", "inactive": "disabled" if e.disabled else "", "external": ext, "why_external": why,
                              "facts": _facts_task(proj, pkg, e)})
        where = f" inside {parent}" if parent else ""
        if sid in handler_of:
            sc, ev = handler_of[sid]
            where = f" in the {ev} event handler of {sc or 'the package'}"
        account(spec, sid, "task" if e.kind not in CONTAINERS else "container", f"{e.kind}{where}" + (" (disabled)" if e.disabled else ""))
        _texts_task(spec, sid, proj, pkg, e)
        for csid, c, cconns, (cext, cwhy) in comp_rows.get(sid, []):
            spec["steps"].append({"id": csid, "type": c.cls, "parent": sid, "connection": next((n for n, k in cconns if k in SQL_KINDS), cconns[0][0] if cconns else ""),
                                  "retries": 0, "timeout": "", "inactive": "", "external": cext, "why_external": cwhy, "facts": _facts_component(proj, pkg, c)})
            account(spec, csid, "data flow component", f"{_kind_of(c)} {c.cls} in data flow {sid}")
            _texts_component(spec, csid, proj, pkg, c)
        if e.dataflow:
            names = {c.ref: c.name for c in e.dataflow.components.values()}
            for start, end in e.dataflow.paths:
                a = names.get(start.split(".Outputs[")[0]) or start
                b = names.get(end.split(".Inputs[")[0]) or end
                port = start.split(".Outputs[")[-1].rstrip("]") if ".Outputs[" in start else ""
                spec["order_pairs"].append([f"{sid}/{a}", f"{sid}/{b}", "Success" + (f" (output {port})" if port else "")])
        if e.disabled:
            spec["must_preserve"].append(f"`{sid}` is disabled in the source (it may be dropped, or kept disabled)")
        if e.kind == "Script":
            spec["must_preserve"].append(f"what the script of `{sid}` does, ported to Python (its source is in the facts)")
    # precedence constraints, at every level (handlers included)

    def constraints(e: Executable):
        for k in e.constraints:
            yield k
        for c in e.children:
            yield from constraints(c)
        for h in e.handlers.values():
            yield from constraints(h)
    allk = list(constraints(pkg.root))
    into: dict[str, int] = {}
    for k in allk:
        into[k.to] = into.get(k.to, 0) + 1
    for k in allk:
        a, b = by_ref.get(k.frm, k.frm), by_ref.get(k.to, k.to)
        outcome = CONSTRAINT.get(k.value, str(k.value))
        if k.eval_op == 1 and k.expression:
            cond = f"when {k.expression}"
        elif k.eval_op == 3 and k.expression:
            cond = f"{outcome} and when {k.expression}"
        elif k.eval_op == 4 and k.expression:
            cond = f"{outcome} or when {k.expression}"
        else:
            cond = outcome
        spec["order_pairs"].append([a, b, cond])
        if cond != "Success":
            spec["must_mention"].append({"what": f"`{b}` runs after `{a}` on {cond}" + ((" (all constraints into it must hold)" if k.logical_and else " (any one constraint into it is enough)") if into[k.to] > 1 else ""),
                                         "pattern": re.escape(b) + r".*(fail|complet|either|always|outcome|except|sensor|hook|when|if |condition|branch)"})
    for ev, h in pkg.root.handlers.items():
        account(spec, ev, "event handler", f"the package's {ev} handler ({len(h.children)} task(s))")
        spec["must_mention"].append({"what": f"the package's {ev} event handler", "pattern": re.escape(ev) + r".*(sensor|hook|fail|except|success|status)"})
    for sid, e, parent in walked:
        for ev, h in e.handlers.items():
            account(spec, f"{sid}/{ev}", "event handler", f"the {ev} handler of {sid} ({len(h.children)} task(s))")
    for name, kind in sorted(used.items()):
        sql = kind in SQL_KINDS
        env = C.env_conn(name) if sql else ""
        spec["connections"].append({"name": name, "type": kind, "env": env or "(no URL: a path or server in the steps' facts)", "sql": sql})
        account(spec, name, "connection manager", f"{kind} connection" + (f", read from `{env}`" if sql else ""))
    # SSISDB environments: which parameters of this package an environment sets
    names = {x.qname for x in proj.params + pkg.params}
    for env in proj.environments:
        refs = {p: v for p, v in env.references.items() if p in names or ("$Project::" + p) in names or ("$Package::" + p) in names}
        if refs:
            vals = {v.name: (None if v.sensitive else v.value) for v in env.variables}
            spec["must_preserve"].append(f"SSISDB environment `{env.name}` sets " + ", ".join(f"`{p}` from `{v}`" + (f" ({vals[v]!r})" if vals.get(v) is not None else " (sensitive)" if v in vals else "")
                                                                                       for p, v in sorted(refs.items())))
    if spec["parameters"]:
        spec["must_preserve"].append("parameters keep their names and defaults (run config); a sensitive one is read from the environment")
    spec["must_preserve"].append("the order the precedence constraints give, and their outcomes (Success, Failure, Completion, expressions)")
    spec["acceptable"] += ["asset keys, groups and module layout are yours", "a data flow's components may be folded into one asset",
                           "tasks a container could run in parallel may run in parallel or in order", "the converter's runtime (SSIS expression evaluation, buffers, dry run) need not be reproduced",
                           "transactions, checkpoints and SSIS logging providers are replaced by Dagster's run log and re-execution: say so if the package used them"]
    spec["inferred"].append("SQL Agent schedules are not in the packages: the package has no schedule unless the user gives one")
    for n in pkg.notes:
        spec["inferred"].append("parser note: " + n)
    # what the converter does today
    stubs = [f"{p}: {why}" for p, why in (r.stubs if r else [])]
    call_assets: dict[str, list[str]] = {}
    if r:
        keys = {a["asset"] for a in r.assets}
        for sid, e, parent in walked:
            top = sid.split("/")[0]
            if r.split:
                key = f"{r.slug}__{C.slug(top)}"
                if key in keys:
                    call_assets[sid] = [key]
            elif r.slug in keys:
                call_assets[sid] = [r.slug]
        for rows in comp_rows.values():
            for csid, *_ in rows:
                parent_assets = call_assets.get(csid.rsplit("/", 1)[0])
                if parent_assets:
                    call_assets[csid] = parent_assets
    spec["converter"] = {"disposition": "stubbed" if stubs else "converted" if r else "not converted", "stubbed": stubs, "degraded": [], "call_assets": call_assets,
                         "assets": sorted({k for v in call_assets.values() for k in v})}
    spec["manifest_units"] = [u["id"] for u in manifest.get("units", []) if u.get("kind") == "package" and u.get("source") == pkg.file]
    return spec
