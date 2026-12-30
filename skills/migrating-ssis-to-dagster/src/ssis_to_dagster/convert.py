"""Convert an SSIS project into a Dagster project.

Every package becomes an asset that runs its control flow through `runtime.py` (precedence constraints, containers, loops, event handlers,
variables, SSIS expressions translated to Python, data flows in pandas). A package whose top-level tasks share no variables is split instead: each
top-level task is its own asset, joined by its Success constraints, and tasks a registry component covers run on it (Execute SQL with no bindings
-> `sql_asset`; a data flow that only copies one SQL source into one SQL table -> `sql_to_database_asset`). Anything else that is not translated is
a stub that fails with SSIS-CAVEAT and is listed in MIGRATION.md with the reason, never dropped.
"""

import json
import re
import shutil
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import expr as X
from .model import Component, Executable, Package, Project

REGISTRY_PIN = "dagster-community-components>=0.10.328"   # object_store_copy_asset and fsspec_delete_asset for the File System Task
SQL_KINDS = ("OLEDB", "ADO.NET", "ODBC")


def slug(name: str) -> str:
    s = re.sub(r"\W+", "_", name).strip("_").lower()
    if not s or s[0].isdigit():
        s = "p_" + s
    return s


def env_conn(name: str) -> str:
    return "SSIS_CONN_" + re.sub(r"\W", "_", name).upper()


class Stub(Exception):
    pass


@dataclass
class TaskRow:
    path: str
    kind: str
    became: str              # "component <id>", "Python <function>", "stub", "container", "disabled"
    notes: list = field(default_factory=list)


@dataclass
class PkgResult:
    package: Package
    slug: str
    code: str
    rows: list
    assets: list             # [{"asset": key, "deps": [...], "kind": "python"|"component", "component": id}]
    components: dict         # folder -> yaml text
    stubs: list
    split: bool
    split_reason: str
    scripts: dict            # file name -> source
    uses: set


def code_repr(o) -> str:
    """Python source for spec data; `Code` values are written as is (lambdas)."""
    if isinstance(o, Code):
        return o.src
    if isinstance(o, dict):
        return "{" + ", ".join(f"{code_repr(k)}: {code_repr(v)}" for k, v in o.items()) + "}"
    if isinstance(o, (list, tuple)):
        inner = ", ".join(code_repr(v) for v in o)
        return f"[{inner}]" if isinstance(o, list) else f"({inner}{',' if len(o) == 1 else ''})"
    return repr(o)


class Code:
    def __init__(self, src: str):
        self.src = src


# ======================================================================= one package

class PackageGen:
    def __init__(self, proj: Project, pkg: Package, slugs: dict[str, str], callers: dict[str, list]):
        self.proj, self.pkg, self.slugs, self.callers = proj, pkg, slugs, callers
        self.slug = slugs[pkg.file]
        self.fns: list[str] = []
        self.rows: list[TaskRow] = []
        self.stubs: list[tuple[str, str]] = []
        self.scripts: dict[str, str] = {}
        self.uses: set = set()
        self.n = 0
        self.vars = {v.id: v.qname for v in self._all_vars(pkg.root)}

    # ---- helpers
    def _all_vars(self, e: Executable):
        out = list(e.variables)
        for c in e.children:
            out += self._all_vars(c)
        for h in e.handlers.values():
            out += self._all_vars(h)
        return out

    def fname(self, prefix: str, name: str) -> str:
        self.n += 1
        return f"_{prefix}{self.n}_{slug(name)[:40]}"

    def cm(self, ref: str):
        c = self.proj.conn(ref, self.pkg)
        if c is None:
            raise Stub(f"connection manager {ref!r} is not in the project")
        return c

    def expr(self, text: str, **kw) -> X.Result:
        try:
            return X.translate(text, **kw)
        except X.ExprError as e:
            raise Stub(f"expression {text!r} is not translated: {e}")

    def lam(self, text: str, flow=False, lineage=None, assign=False) -> str:
        r = self.expr(text, flow=flow, lineage=lineage, allow_assign=assign)
        if assign and r.assigns:
            return f"lambda ctx: ctx.set({r.assigns!r}, {r.code})"
        return f"lambda r, ctx: {r.code}" if flow else f"lambda ctx: {r.code}"

    # ---- executables
    def executable(self, e: Executable, path: str) -> str:
        """Return the name of a function `f(ctx)` that runs `e`."""
        p = f"{path}\\{e.name}" if path else e.name
        try:
            if e.kind in ("Package", "Sequence", "Handler"):
                return self.container(e, p)
            if e.kind == "ForLoop":
                return self.for_loop(e, p)
            if e.kind == "ForEach":
                return self.for_each(e, p)
            gen = getattr(self, "task_" + e.kind, None)
            if gen is None:
                raise Stub(f"{e.kind} task ({e.creation_name}) is not translated")
            return gen(e, p)
        except Stub as s:
            return self.stub(e, p, str(s))

    def stub(self, e: Executable, p: str, reason: str) -> str:
        fn = self.fname("stub", e.name)
        msg = f"{e.kind} {e.name!r}: {reason}"
        self.stubs.append((p, reason))
        self.rows.append(TaskRow(p, e.kind, "stub", [reason]))
        self.fns.append(f"def {fn}(ctx):\n    raise SsisCaveat({msg!r})\n")
        return fn

    def handlers_of(self, e: Executable, p: str) -> str | None:
        if not e.handlers:
            return None
        parts = []
        for ev, h in e.handlers.items():
            fn = self.container(h, f"{p}.EventHandlers[{ev}]")
            parts.append(f"{ev!r}: {fn}")
        return "{" + ", ".join(parts) + "}"

    def steps(self, e: Executable, p: str) -> tuple[list[str], list[str]]:
        names = {c.ref: c.name for c in e.children}
        steps, cons = [], []
        for c in e.children:
            fn = self.executable(c, p)
            h = self.handlers_of(c, f"{p}\\{c.name}") if c.kind not in ("Package",) else None
            if c.disabled:
                note = "Disabled in SSIS: skipped, and counts as success for its constraints"
                row = next((r for r in self.rows if r.path == f"{p}\\{c.name}"), None)
                if row is None:
                    self.rows.append(TaskRow(f"{p}\\{c.name}", c.kind, "disabled", [note]))
                else:
                    row.became, row.notes = "disabled", [note] + row.notes
            steps.append(f"step({c.name!r}, {fn}" + (", disabled=True" if c.disabled else "") + (f", handlers={h}" if h else "") + ")")
        for k in e.constraints:
            frm, to = names.get(k.frm), names.get(k.to)
            if frm is None or to is None:
                raise Stub(f"precedence constraint {k.frm} -> {k.to} refers to an executable outside its container")
            ex = self.lam(k.expression) if k.eval_op != 2 and k.expression else "None"
            cons.append(f"constraint({frm!r}, {to!r}, value={k.value}, eval_op={k.eval_op}, expr={ex}, logical_and={k.logical_and})")
        return steps, cons

    def container(self, e: Executable, p: str) -> str:
        fn = self.fname("c", e.name)
        try:
            steps, cons = self.steps(e, p)
        except Stub as s:
            return self.stub(e, p, str(s))
        body = "    return run_flow(ctx, {!r}, [\n        {}\n    ], [\n        {}\n    ], max_errors={})\n".format(
            e.name, ",\n        ".join(steps), ",\n        ".join(cons), e.max_errors)
        self.fns.append(f"def {fn}(ctx):\n{body}")
        if e.kind == "Sequence":
            self.rows.append(TaskRow(p, e.kind, "container", ["runs its tasks in precedence order, one at a time (SSIS may run unconstrained tasks in parallel)"]))
        return fn

    def for_loop(self, e: Executable, p: str) -> str:
        fn = self.fname("loop", e.name)
        body = self.container(Executable(ref=e.ref, name=e.name, kind="Body", children=e.children, constraints=e.constraints, max_errors=e.max_errors), p)
        init = self.lam(e.props["InitExpression"], assign=True) if e.props.get("InitExpression") else "None"
        cond = self.lam(e.props["EvalExpression"]) if e.props.get("EvalExpression") else "None"
        asg = self.lam(e.props["AssignExpression"], assign=True) if e.props.get("AssignExpression") else "None"
        self.fns.append(f"def {fn}(ctx):\n    for_loop(ctx, {e.name!r}, {init}, {cond}, {asg}, {body})\n")
        self.rows.append(TaskRow(p, "ForLoop", f"Python {fn}", ["InitExpression / EvalExpression / AssignExpression translated"]))
        return fn

    def for_each(self, e: Executable, p: str) -> str:
        fn = self.fname("foreach", e.name)
        en, props, eex = e.props.get("enumerator", ""), e.props.get("enum", {}), e.props.get("enumerator_expressions", {})
        notes = []
        if en.endswith("ForEachFileEnumerator"):
            folder = self.expr(eex["Directory"]).code if eex.get("Directory") else repr(props.get("Folder", ""))
            spec = self.expr(eex["FileSpec"]).code if eex.get("FileSpec") else repr(props.get("FileSpec", "*.*"))
            items = f"enum_files(ctx, {folder}, {spec}, {int(props.get('FileNameRetrievalType', '0') or 0)}, {props.get('Recurse', '0') in ('1', 'True', 'true')})"
            notes.append("files are enumerated in path order (SSIS takes the file system's order)")
        elif en.endswith("ForEachADOEnumerator"):
            if props.get("EnumType", "EnumerateRowsInFirstTable") != "EnumerateRowsInFirstTable":
                raise Stub(f"ADO enumerator mode {props.get('EnumType')} is not translated")
            items = f"enum_rows(ctx.v({props.get('VarName', '')!r}))"
        elif en.endswith("ForEachFromVarEnumerator"):
            items = f"enum_rows(ctx.v({props.get('VariableName', '')!r}))"
        elif en.endswith("ForEachItemEnumerator"):
            vals = [[_typed(v["type"], v["value"]) for v in row] for row in e.props.get("items", [])]
            items = repr(vals)
        else:
            return self.stub(e, p, f"Foreach enumerator {en or '(none)'} is not translated")
        body = self.container(Executable(ref=e.ref, name=e.name, kind="Body", children=e.children, constraints=e.constraints, max_errors=e.max_errors), p)
        self.fns.append(f"def {fn}(ctx):\n    foreach(ctx, {e.name!r}, {items}, {e.props.get('mappings', [])!r}, {body})\n")
        self.rows.append(TaskRow(p, "ForEach", f"Python {fn}", [f"{en.split('.')[-1]}"] + notes))
        return fn

    # ---- tasks
    def task_ExecuteSQL(self, e: Executable, p: str) -> str:
        pr = e.props
        c = self.cm(pr.get("Connection", ""))
        if c.kind not in SQL_KINDS:
            raise Stub(f"Execute SQL on a {c.kind} connection is not translated")
        notes = []
        src_type = pr.get("SqlStmtSourceType", "DirectInput")
        if "SqlStatementSource" in e.expressions:
            sql = self.expr(e.expressions["SqlStatementSource"]).code
            notes.append("the statement comes from its property expression")
        elif src_type == "Variable":
            sql = f"ctx.v({pr.get('SqlStatementSource', '')!r})"
        elif src_type == "FileConnection":
            sql = f"open(ctx.path({self.cm(pr.get('SqlStatementSource', '')).name!r}), encoding='utf-8-sig').read()"
        else:
            sql = repr(pr.get("SqlStatementSource", ""))
        params = []
        for b in pr.get("params", []):
            if b["direction"] != "Input":
                raise Stub(f"parameter {b['name']} is bound with direction {b['direction']} (output and return values are not translated)")
            params.append((b["name"], b["variable"]))
        rt = {"ResultSetType_None": "None", "ResultSetType_SingleRow": "SingleRow", "ResultSetType_Rowset": "Full"}.get(pr.get("ResultType", "ResultSetType_None"))
        if rt is None:
            raise Stub(f"result type {pr.get('ResultType')} (XML) is not translated")
        if pr.get("IsStoredProc") == "True":
            notes.append("IsStoredProc: the statement is sent as written (write EXEC for a non-SQL Server ADO.NET provider)")
        for k in e.expressions:
            if k != "SqlStatementSource":
                notes.append(f"property expression on {k} is not applied")
        if pr.get("TimeOut") not in (None, "", "0"):
            notes.append(f"TimeOut {pr.get('TimeOut')}s is not enforced")
        if pr.get("ResultType") == "ResultSetType_Rowset":
            notes.append("a full result set is stored as a list of row dicts (an ADO recordset in SSIS); a Foreach ADO enumerator reads it")
        notes.append("batches split on GO run in one transaction, committed at the end")
        fn = self.fname("sql", e.name)
        self.fns.append(f"def {fn}(ctx):\n    return exec_sql(ctx, {e.name!r}, {c.name!r}, {sql}, params={params!r}, result_type={rt!r}, "
                        f"results={pr.get('results', [])!r})\n")
        self.rows.append(TaskRow(p, "ExecuteSQL", f"Python {fn}", notes))
        return fn

    def task_Expression(self, e: Executable, p: str) -> str:
        r = self.expr(e.props.get("Expression", ""), allow_assign=True)
        fn = self.fname("expr", e.name)
        body = f"ctx.set({r.assigns!r}, {r.code})" if r.assigns else r.code
        self.fns.append(f"def {fn}(ctx):\n    {body}\n")
        self.rows.append(TaskRow(p, "Expression", f"Python {fn}", []))
        return fn

    def task_ExecutePackage(self, e: Executable, p: str) -> str:
        pr = e.props
        name = pr.get("PackageName", "")
        if pr.get("UseProjectReference") != "True" or name not in self.slugs:
            raise Stub(f"Execute Package of {name or pr.get('Connection', '?')!r}: only packages in this project (project reference) are translated")
        assigns = [(a.get("ParameterName", ""), a.get("BindedVariableOrParameterName", "")) for a in pr.get("assignments", [])]
        fn = self.fname("pkg", e.name)
        self.fns.append(f"def {fn}(ctx):\n    from ..{self.slugs[name]}.package import run_package_{self.slugs[name]}\n"
                        f"    exec_package(ctx, {e.name!r}, run_package_{self.slugs[name]}, {assigns!r})\n")
        notes = [f"runs {name} inline in the same process and run (SSIS starts it as a child execution)"]
        if pr.get("ExecuteOutOfProcess") == "True":
            notes.append("ExecuteOutOfProcess is ignored")
        self.rows.append(TaskRow(p, "ExecutePackage", f"Python {fn}", notes))
        return fn

    def task_Script(self, e: Executable, p: str) -> str:
        pr = e.props
        lang = "VB" if "visualbasic" in pr.get("Language", "").lower() else "C#"
        fname = f"{self.slug}__{slug(e.name)}.{'vb' if lang == 'VB' else 'cs'}"
        if pr.get("source"):
            self.scripts[fname] = pr["source"]
        ro, rw = pr.get("ReadOnlyVariables", ""), pr.get("ReadWriteVariables", "")
        reason = (f"Script Task ({lang}) is kept as a step to port by hand: source in scripts/{fname}" + (f"; reads {ro}" if ro else "")
                  + (f"; writes {rw}" if rw else ""))
        fn = self.fname("script", e.name)
        self.stubs.append((p, reason))
        src = (pr.get("source") or "").strip().splitlines()
        main = [ln for ln in src if re.search(r"\b(public|Public)\s+(void|Sub)\s+Main\b", ln)]
        comment = "\n".join("    # " + ln for ln in src[:0])
        self.fns.append(f"def {fn}(ctx):\n    \"\"\"Script Task {e.name!r} ({lang}). Port scripts/{fname} here: read variables with ctx.v(...), write them with ctx.set(...)."
                        f"\n    Variables: read-only [{ro}], read-write [{rw}].\"\"\"\n{comment}    raise SsisCaveat({reason!r})\n")
        self.rows.append(TaskRow(p, "Script", "stub (kept as a step)", [reason] + (["has a Main entry point"] if main else [])))
        return fn

    def _path_of(self, ref: str, is_var: bool) -> str:
        if is_var:
            return f"ctx.v({ref!r})"
        c = self.proj.conn(ref, self.pkg)
        return f"ctx.path({c.name!r})" if c else repr(ref)

    def task_FileSystem(self, e: Executable, p: str) -> str:
        pr = e.props
        op = pr.get("TaskOperationType", "CopyFile")
        if op == "SetAttributes":
            raise Stub("SetAttributes (file attributes) is not translated")
        src = self._path_of(pr.get("TaskSourcePath", ""), pr.get("TaskIsSourceVariable") == "True")
        dst = self._path_of(pr.get("TaskDestinationPath", ""), pr.get("TaskIsDestinationVariable") == "True") if pr.get("TaskDestinationPath") else "None"
        ow = pr.get("TaskOverwriteDestFile", pr.get("TaskOverwriteDestination", "False")) == "True"
        fn = self.fname("fs", e.name)
        self.fns.append(f"def {fn}(ctx):\n    file_system(ctx, {e.name!r}, {op!r}, {src}, {dst}, overwrite={ow})\n")
        self.rows.append(TaskRow(p, "FileSystem", f"Python {fn}", [f"{op} on the local file system (UNC paths work where the OS mounts them)"]))
        return fn

    def task_Ftp(self, e: Executable, p: str) -> str:
        pr = e.props
        c = self.cm(pr.get("ConnectionName", ""))
        op = pr.get("TaskOperationType", "Send")
        local = self._path_of(pr.get("TaskLocalPath", ""), pr.get("TaskIsLocalPathVar") == "True")
        remote = f"ctx.v({pr.get('TaskRemotePath', '')!r})" if pr.get("TaskIsRemotePathVar") == "True" else repr(pr.get("TaskRemotePath", ""))
        fn = self.fname("ftp", e.name)
        self.fns.append(f"def {fn}(ctx):\n    ftp(ctx, {e.name!r}, {c.name!r}, {op!r}, {local}, {remote}, overwrite={pr.get('TaskOverwriteDest') == 'True'}, "
                        f"ascii={pr.get('TaskTransferAscii') == 'True'})\n")
        self.rows.append(TaskRow(p, "Ftp", f"Python {fn}", [f"{op} over ftplib; password from SSIS_FTP_{re.sub(chr(92) + 'W', '_', c.name).upper()}_PASSWORD",
                                                             "ASCII transfer mode is not applied (binary)" if pr.get("TaskTransferAscii") == "True" else
                                                             "binary transfer"]))
        self.uses.add("ftp")
        return fn

    def task_SendMail(self, e: Executable, p: str) -> str:
        pr = e.props
        c = self.proj.conn(pr.get("SMTPServer", ""), self.pkg)
        ex = {k.lower(): v for k, v in e.expressions.items()}

        def val(prop: str, key: str) -> str:
            if key in ex:
                return self.expr(ex[key]).code
            return repr(pr.get(prop, ""))
        mst = pr.get("MessageSourceType", "DirectInput")
        if "messagesource" in ex:
            body = self.expr(ex["messagesource"]).code
        elif mst == "Variable":
            body = f"ctx.v({pr.get('MessageSource', '')!r})"
        elif mst == "FileConnection":
            body = f"open(ctx.path({self.cm(pr.get('MessageSource', '')).name!r}), encoding='utf-8').read()"
        else:
            body = repr(pr.get("MessageSource", ""))
        att = pr.get("Attachments") or []
        fn = self.fname("mail", e.name)
        self.fns.append(f"def {fn}(ctx):\n    send_mail(ctx, {e.name!r}, {c.name if c else None!r}, {val('From', 'fromline')}, {val('To', 'toline')}, "
                        f"cc={val('CC', 'ccline')}, bcc={val('BCC', 'bccline')}, subject={val('Subject', 'subject')}, body={body}, "
                        f"priority={pr.get('Priority', 'Normal')!r}, attachments={att!r})\n")
        self.rows.append(TaskRow(p, "SendMail", f"Python {fn}", ["SMTP from SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASSWORD (the connection's Windows authentication is not reproduced)"]))
        return fn

    def task_ExecuteProcess(self, e: Executable, p: str) -> str:
        pr = e.props
        ex = e.expressions
        exe = self.expr(ex["Executable"]).code if "Executable" in ex else repr(pr.get("Executable", ""))
        args = self.expr(ex["Arguments"]).code if "Arguments" in ex else repr(pr.get("Arguments", ""))
        fn = self.fname("proc", e.name)
        self.fns.append(f"def {fn}(ctx):\n    exec_process(ctx, {e.name!r}, {exe}, {args}, {pr.get('WorkingDirectory', '')!r}, "
                        f"success_value={int(pr.get('SuccessValue', '0') or 0)}, fail_on_code={pr.get('FailTaskIfReturnCodeIsNotSuccessValue', 'True') != 'False'}, "
                        f"timeout={int(pr.get('TimeOut', '0') or 0)}"
                        + "".join(f", {k}={pr[v]!r}" for k, v in (("stdin", "StandardInputVariable"), ("stdout", "StandardOutputVariable"), ("stderr", "StandardErrorVariable")) if pr.get(v))
                        + ")\n")
        self.rows.append(TaskRow(p, "ExecuteProcess", f"Python {fn}", ["output is decoded as UTF-8 (undecodable bytes are replaced)"]))
        return fn

    def task_DataFlow(self, e: Executable, p: str) -> str:
        df = e.dataflow
        if df is None:
            raise Stub("the data flow has no pipeline definition")
        specs, notes = DataFlowGen(self, e, df).build()
        fn = self.fname("df", e.name)
        self.fns.append(f"def {fn}(ctx):\n    return run_dataflow(ctx, {e.name!r}, [\n        " + ",\n        ".join(code_repr(s) for s in specs) + "\n    ])\n")
        self.uses.add("pandas")
        if any(s["kind"] in ("excel_source", "excel_dest") for s in specs):
            self.uses.add("excel")
        self.rows.append(TaskRow(p, "DataFlow", f"Python {fn}", notes))
        return fn

    # ---- the package module
    def build(self) -> str:
        root = self.pkg.root
        root_fn = self.executable(Executable(ref=root.ref, name=root.name, kind="Package", children=root.children, constraints=root.constraints,
                                             max_errors=root.max_errors), "")
        handlers = self.handlers_of(root, root.name)
        variables = []
        for v in self._all_vars(root):
            ex = None
            if v.expression:
                try:
                    ex = Code(self.lam(v.expression))
                except Stub as s:
                    self.stubs.append((f"variable {v.qname}", str(s)))
                    ex = Code(f"lambda ctx: (_ for _ in ()).throw(SsisCaveat({('variable ' + v.qname + ': ' + str(s))!r}))")
            variables.append((v.qname, _plain(v.value), ex))
        params = {x.qname: _plain(x.value) for x in self.proj.params + self.pkg.params}
        return root_fn, handlers, variables, params


def _typed(t: int, v: str):
    from .parser import coerce
    return _plain(coerce(t, v))


def _plain(v):
    """Values that repr() to valid source: datetimes and decimals as strings the runtime converts back when an expression casts them."""
    import datetime
    from decimal import Decimal
    if isinstance(v, datetime.datetime):
        return Code(f"datetime.datetime({v.year}, {v.month}, {v.day}, {v.hour}, {v.minute}, {v.second})")
    if isinstance(v, Decimal):
        return Code(f"Decimal({str(v)!r})")
    return v


# ======================================================================= data flows

DF_KIND = {"OleDbSource": "sql_source", "AdoNetSource": "sql_source", "FlatFileSource": "flat_source", "ExcelSource": "excel_source",
           "DerivedColumn": "derived", "ConditionalSplit": "split", "Lookup": "lookup", "MergeJoin": "merge_join", "UnionAll": "union",
           "Aggregate": "aggregate", "Sort": "sort", "DataConversion": "convert", "Multicast": "multicast", "RowCount": "rowcount",
           "OleDbCommand": "oledb_command", "SCD": "scd", "OleDbDestination": "sql_dest", "AdoNetDestination": "sql_dest",
           "SqlServerDestination": "sql_dest", "FlatFileDestination": "flat_dest", "ExcelDestination": "excel_dest"}
AGG = {0: "group", 1: "count", 2: "countall", 3: "countdistinct", 4: "sum", 5: "avg", 6: "min", 7: "max"}


class DataFlowGen:
    def __init__(self, g: PackageGen, e: Executable, df):
        self.g, self.e, self.df = g, e, df
        self.out_of = {}              # output ref -> (component, port)
        self.in_of = {}               # input ref -> (component, port)
        self.lineage = {}             # lineage id -> column name
        self.col_by_ref = {}          # column ref -> column (inputs and outputs)
        for c in df.components.values():
            for o in c.outputs:
                self.out_of[o.ref] = (c, o)
                for col in o.columns:
                    self.lineage[col.lineage] = col.name
                    self.col_by_ref[col.ref] = col
            for i in c.inputs:
                self.in_of[i.ref] = (c, i)
                for col in i.columns:
                    self.col_by_ref[col.ref] = col
        for c in df.components.values():
            for i in c.inputs:
                for col in i.columns:
                    if col.upstream and col.upstream not in self.lineage:
                        self.lineage[col.upstream] = col.name
        self.feeds = {}               # input ref -> output ref
        for s_, t in df.paths:
            self.feeds[t] = s_

    def ext_name(self, port, ref: str) -> str:
        for x in port.external:
            if x["ref"] == ref:
                return x["name"]
        return ref.rsplit("[", 1)[-1].rstrip("]") if "[" in ref else ref

    def order(self) -> list[Component]:
        deps = {c.ref: set() for c in self.df.components.values()}
        for c in self.df.components.values():
            for i in c.inputs:
                src = self.feeds.get(i.ref)
                if src and src in self.out_of:
                    deps[c.ref].add(self.out_of[src][0].ref)
        done, out = set(), []
        while len(out) < len(deps):
            ready = [r for r in deps if r not in done and deps[r] <= done]
            if not ready:
                raise Stub("the data flow's paths form a cycle")
            for r in ready:
                done.add(r)
                out.append(self.df.components[r])
        return out

    def conn_name(self, c: Component) -> str:
        if not c.connections:
            raise Stub(f"component {c.name} has no connection")
        ref = next(iter(c.connections.values()))
        return self.g.cm(ref).name

    def input_spec(self, c: Component, i) -> dict:
        src = self.feeds.get(i.ref)
        if src is None:
            raise Stub(f"input {i.name} of {c.name} is not connected")
        comp, port = self.out_of[src]
        return {"from": (comp.name, port.name)}

    def var_of(self, guid: str) -> str:
        v = self.g.vars.get(guid.strip())
        if v is None:
            raise Stub(f"parameter mapping refers to variable {guid} not found in the package")
        return v

    def build(self) -> tuple[list[dict], list[str]]:
        specs, notes = [], []
        for c in self.order():
            kind = DF_KIND.get(c.cls)
            if kind is None:
                raise Stub(f"data flow component {c.name!r} ({c.cls}) is not translated")
            spec = {"name": c.name, "kind": kind, "inputs": [self.input_spec(c, i) for i in c.inputs]}
            getattr(self, "c_" + kind)(c, spec, notes)
            for o in c.outputs:
                if o.is_error and any(self.feeds.get(i) == o.ref for i in self.feeds):
                    if not (kind == "lookup" and spec.get("nomatch_output") == o.name):
                        notes.append(f"{c.name}: error output {o.name!r} is connected; rows that fail a conversion fail the component instead of being redirected")
            specs.append(spec)
        notes.insert(0, f"{len(specs)} component(s) run in pandas in this process: " + ", ".join(f"{s['name']} ({s['kind']})" for s in specs))
        return specs, notes

    # ---- sources
    def main_output(self, c: Component):
        outs = [o for o in c.outputs if not o.is_error]
        if not outs:
            raise Stub(f"{c.name} has no output")
        return outs[0]

    def c_sql_source(self, c, spec, notes):
        o = self.main_output(c)
        pr = c.props
        mode = int(pr.get("AccessMode", "0") or 0)
        spec["conn"] = self.conn_name(c)
        if c.cls == "AdoNetSource":
            spec.update({"mode": "sql", "sql": pr.get("SqlCommand", "")} if mode == 2 else {"mode": "table", "table": pr.get("TableOrViewName", "").strip('"')})
        elif mode == 0:
            spec.update({"mode": "table", "table": pr.get("OpenRowset", "")})
        elif mode == 1:
            spec.update({"mode": "table_var", "variable": pr.get("OpenRowsetVariable", "")})
        elif mode == 2:
            spec.update({"mode": "sql", "sql": pr.get("SqlCommand", "")})
        elif mode == 3:
            spec.update({"mode": "sql_var", "variable": pr.get("SqlCommandVariable", "")})
        else:
            raise Stub(f"{c.name}: access mode {mode} is not translated")
        params = []
        for m in re.finditer(r'"([^"]*)"\s*,\s*(\{[0-9A-Fa-f-]+\})', pr.get("ParameterMapping", "") or ""):
            params.append(self.var_of(m.group(2)))
        spec["params"] = params
        spec["columns"] = [(self.ext_name(o, col.external) if col.external else col.name, col.name, col.dtype) for col in o.columns]
        spec["output"] = o.name
        if spec["mode"] == "sql" and re.search(r"\bWITH\s+RESULT\s+SETS\b", spec.get("sql", ""), re.I):
            notes.append(f"{c.name}: WITH RESULT SETS is sent to the server as written (SQL Server only)")

    def c_flat_source(self, c, spec, notes):
        o = self.main_output(c)
        cm = self.g.cm(next(iter(c.connections.values()), ""))
        p = cm.props
        spec.update({"conn": cm.name, "file_columns": p.get("columns", []), "format": p.get("Format", "Delimited"),
                     "header": p.get("ColumnNamesInFirstDataRow") == "True", "qualifier": "" if p.get("TextQualifier", "<none>") == "<none>" else p.get("TextQualifier"),
                     "codepage": int(p.get("CodePage", "1252") or 1252), "unicode": p.get("Unicode") == "True",
                     "header_rows_to_skip": int(p.get("HeaderRowsToSkip", "0") or 0), "data_rows_to_skip": int(p.get("DataRowsToSkip", "0") or 0),
                     "retain_nulls": c.props.get("RetainNulls") == "true", "output": o.name,
                     # on by default since SQL Server 2012: a row that ends early has its missing columns empty; off (or older), it fails
                     "short_rows": p.get("AlwaysCheckForRowDelimiters", "True") != "False"})
        spec["columns"] = [(self.ext_name(o, col.external) if col.external else col.name, col.name, col.dtype, col.length, col.scale) for col in o.columns]
        if c.props.get("FileNameColumnName"):
            raise Stub(f"{c.name}: FileNameColumnName is not translated")
        if len({x["delimiter"] for x in p.get("columns", [])[:-1]}) > 1:
            raise Stub(f"{c.name}: columns with different delimiters are not translated")
        notes.append(f"{c.name}: reads {cm.name} with Python's csv module" + ("; empty values become the column type's default (RetainNulls false)" if not spec["retain_nulls"] else ""))

    def c_excel_source(self, c, spec, notes):
        o = self.main_output(c)
        cm = self.g.cm(next(iter(c.connections.values()), ""))
        mode = int(c.props.get("AccessMode", "0") or 0)
        if mode != 0:
            raise Stub(f"{c.name}: Excel access mode {mode} (SQL command or variable) is not translated")
        hdr = "HDR=NO" not in cm.conn_str.upper().replace(" ", "")
        spec.update({"conn": cm.name, "sheet": c.props.get("OpenRowset", "Sheet1$"), "header": hdr, "output": o.name,
                     "columns": [(self.ext_name(o, col.external) if col.external else col.name, col.name, col.dtype) for col in o.columns]})
        notes.append(f"{c.name}: reads the sheet with pandas / openpyxl (the ACE / Jet provider's type guessing is not reproduced)")

    # ---- transforms
    def c_derived(self, c, spec, notes):
        o = self.main_output(c)
        items = []
        for i in c.inputs:
            for col in i.columns:
                if col.props.get("Expression"):
                    items.append({"name": col.name, "fn": Code(self.flow_lam(col.props["Expression"], col.props.get("FriendlyExpression"))),
                                  "dtype": col.dtype, "length": col.length, "scale": col.scale})
        for col in o.columns:
            if col.props.get("Expression") or col.props.get("FriendlyExpression"):
                items.append({"name": col.name, "fn": Code(self.flow_lam(col.props.get("Expression", ""), col.props.get("FriendlyExpression"))),
                              "dtype": col.dtype, "length": col.length, "scale": col.scale})
        spec.update({"items": items, "output": o.name})

    def flow_lam(self, expression: str, friendly: str | None) -> str:
        try:
            r = X.translate(expression, flow=True, lineage=self.lineage)
        except X.ExprError:
            if not friendly:
                raise Stub(f"expression {expression!r} is not translated")
            try:
                r = X.translate(friendly, flow=True, lineage=self.lineage)
            except X.ExprError as e:
                raise Stub(f"expression {friendly!r} is not translated: {e}")
        return f"lambda r, ctx: {r.code}"

    def c_split(self, c, spec, notes):
        conds, default = [], None
        for o in c.outputs:
            if o.is_error:
                continue
            if o.props.get("IsDefaultOut") == "true":
                default = o.name
                continue
            conds.append((int(o.props.get("EvaluationOrder", "0") or 0), {"name": o.name, "fn": Code(self.flow_lam(o.props.get("Expression", ""), o.props.get("FriendlyExpression")))}))
        spec.update({"conditions": [x for _, x in sorted(conds, key=lambda t: t[0])], "default": default or "Conditional Split Default Output"})
        notes.append(f"{c.name}: a condition that evaluates to NULL fails the component, as in SSIS")

    def c_lookup(self, c, spec, notes):
        pr = c.props
        if pr.get("ConnectionType", "0") == "1":
            raise Stub(f"{c.name}: a lookup against a cache connection manager is not translated")
        spec["conn"] = self.conn_name(c)
        sql = pr.get("SqlCommand") or ""
        if not sql.strip():
            raise Stub(f"{c.name}: the lookup has no reference query")
        if pr.get("SqlCommandParam") and int(pr.get("CacheType", "0") or 0) != 0:
            notes.append(f"{c.name}: the partial / no-cache parameterized query is not used; the full reference query is cached")
        spec["sql"] = sql
        joins, copies = [], []
        for i in c.inputs:
            for col in i.columns:
                if col.props.get("JoinToReferenceColumn"):
                    joins.append((col.name, col.props["JoinToReferenceColumn"]))
        match = next((o for o in c.outputs if not o.is_error and "no match" not in o.name.lower()), None)
        nomatch = next((o for o in c.outputs if not o.is_error and "no match" in o.name.lower()), None)
        err = next((o for o in c.outputs if o.is_error), None)
        for col in (match.columns if match else []):
            if col.props.get("CopyFromReferenceColumn"):
                copies.append((col.props["CopyFromReferenceColumn"], col.name))
        nmb = int(pr.get("NoMatchBehavior", "0") or 0)
        disp = (match.props.get("_errorRowDisposition") if match else "") or "FailComponent"
        if nmb == 1:
            mode, nm_out = "nomatch", nomatch.name if nomatch else None
        elif disp == "RedirectRow":
            mode, nm_out = "nomatch", err.name if err else None
        elif disp == "IgnoreFailure":
            mode, nm_out = "ignore", None
        else:
            mode, nm_out = "fail", None
        spec.update({"joins": joins, "copies": copies, "no_match": mode, "match_output": match.name if match else "Lookup Match Output", "nomatch_output": nm_out})
        cache = {0: "full", 1: "partial", 2: "none"}.get(int(pr.get("CacheType", "0") or 0), "full")
        notes.append(f"{c.name}: {cache} cache in SSIS; here the reference query is read once and matched exactly (case-sensitive; the first row wins for a duplicate key)")

    def side_col(self, ref: str):
        r = ref.strip()
        r = r[2:-1] if r.startswith("#{") else r.lstrip("#")
        col = self.col_by_ref.get(r)
        if col is None:
            for comp in self.df.components.values():
                for i in comp.inputs:
                    for x in i.columns:
                        if x.lineage == r or x.ref == r:
                            col = x
        return col

    def c_merge_join(self, c, spec, notes):
        pr = c.props
        left = next((i for i in c.inputs if "left" in i.name.lower()), c.inputs[0])
        right = next((i for i in c.inputs if "right" in i.name.lower()), c.inputs[1])
        spec["inputs"] = [self.input_spec(c, left), self.input_spec(c, right)]
        n = int(pr.get("NumKeyColumns", "1") or 1)
        lk = sorted([x for x in left.columns if x.sort_key], key=lambda x: abs(x.sort_key))[:n]
        rk = sorted([x for x in right.columns if x.sort_key], key=lambda x: abs(x.sort_key))[:n]
        if len(lk) != n or len(rk) != n:
            lk = lk or left.columns[:n]
            rk = rk or right.columns[:n]
            notes.append(f"{c.name}: sort key positions were not on the input columns; the first {n} column(s) of each input are used as keys")
        left_refs = {x.ref for x in left.columns}
        cols = []
        o = self.main_output(c)
        for col in o.columns:
            ic = self.side_col(col.props.get("InputColumnID", ""))
            if ic is None:
                raise Stub(f"{c.name}: output column {col.name} does not name its input column")
            cols.append(("left" if ic.ref in left_refs else "right", ic.name, col.name))
        spec.update({"keys": [(a.name, b.name) for a, b in zip(lk, rk)], "join_type": int(pr.get("JoinType", "2") or 2),
                     "nulls_equal": pr.get("TreatNullsAsEqual", "true").lower() == "true", "columns": cols, "output": o.name})
        notes.append(f"{c.name}: joined with pandas; inputs need not be sorted and the output order is pandas' (SSIS emits key order)")

    def c_union(self, c, spec, notes):
        o = self.main_output(c)
        ins = []
        for i in c.inputs:
            mp = []
            for col in i.columns:
                ref = col.props.get("OutputColumnLineageID", "")
                r = ref[2:-1] if ref.startswith("#{") else ref.lstrip("#")
                mp.append((col.name, self.lineage.get(r, col.name)))
            src = self.feeds.get(i.ref)
            if src is None:
                continue
            comp, port = self.out_of[src]
            ins.append({"from": (comp.name, port.name), "map": mp})
        spec.update({"inputs": ins, "columns": [col.name for col in o.columns], "output": o.name})

    def c_aggregate(self, c, spec, notes):
        outs = [o for o in c.outputs if not o.is_error]
        if len(outs) != 1:
            raise Stub(f"{c.name}: an Aggregate with {len(outs)} outputs is not translated")
        o = outs[0]
        items = []
        in_cols = [x for i in c.inputs for x in i.columns]
        for col in o.columns:
            t = AGG.get(int(col.props.get("AggregationType", "0") or 0))
            ref = col.props.get("AggregationColumnId", "")
            src = None
            if ref and ref not in ("-1", "0") and t != "countall":
                ic = self.side_col(ref)
                if ic is None:
                    by_name = [x for x in in_cols if x.name == col.name]
                    ic = by_name[0] if by_name else None
                if ic is None:
                    raise Stub(f"{c.name}: aggregation column {ref} of {col.name} is not found")
                src = ic.name
            elif t not in ("countall",):
                by_name = [x for x in in_cols if x.name == col.name]
                if not by_name:
                    raise Stub(f"{c.name}: output {col.name} names no input column")
                src = by_name[0].name
            items.append((t, src, col.name))
        spec.update({"items": items, "output": o.name})
        notes.append(f"{c.name}: grouped with pandas; NULL keys form one group, as in SSIS; Keys / CountDistinctKeys hints are not used")

    def c_sort(self, c, spec, notes):
        keys = []
        for i in c.inputs:
            for col in i.columns:
                k = int(col.props.get("NewSortKeyPosition", "0") or 0)
                if k:
                    keys.append((col.name, k > 0, abs(k)))
                if int(col.props.get("NewComparisonFlags", "0") or 0):
                    notes.append(f"{c.name}: comparison flags on {col.name} (ignore case and the like) are not applied")
        o = self.main_output(c)
        spec.update({"keys": keys, "dedupe": c.props.get("EliminateDuplicates", "false").lower() == "true", "output": o.name,
                     "columns": [self.side_col(col.props["SortColumnId"]).name if col.props.get("SortColumnId") and self.side_col(col.props["SortColumnId"]) else col.name
                                 for col in o.columns]})
        notes.append(f"{c.name}: stable sort with NULLs first; strings compare by code point (SSIS uses the Windows locale)")

    def c_convert(self, c, spec, notes):
        o = self.main_output(c)
        items = []
        for col in o.columns:
            ref = col.props.get("SourceInputColumnLineageID", "")
            r = ref[2:-1] if ref.startswith("#{") else ref.lstrip("#")
            src = self.lineage.get(r)
            if src is None:
                raise Stub(f"{c.name}: source column of {col.name} not found")
            items.append((src, col.name, col.dtype, col.length, col.scale))
        spec.update({"items": items, "output": o.name})

    def c_multicast(self, c, spec, notes):
        spec["outputs"] = [o.name for o in c.outputs if not o.is_error]

    def c_rowcount(self, c, spec, notes):
        spec.update({"variable": c.props.get("VariableName", ""), "output": self.main_output(c).name})

    def c_oledb_command(self, c, spec, notes):
        i = c.inputs[0]
        params = []
        for col in i.columns:
            ext = self.ext_name(i, col.external)
            m = re.search(r"(\d+)$", ext)
            params.append((int(m.group(1)) if m else len(params), col.name))
        spec.update({"conn": self.conn_name(c), "sql": c.props.get("SqlCommand", ""), "params": [n for _, n in sorted(params)],
                     "output": self.main_output(c).name})
        notes.append(f"{c.name}: runs its statement once per row in one transaction")

    def c_scd(self, c, spec, notes):
        pr = c.props
        sql = pr.get("SqlCommand", "")
        if pr.get("CurrentRowWhere") and "where" not in sql.lower():
            sql = f"{sql} WHERE {pr['CurrentRowWhere']}"
        i = c.inputs[0]
        groups = {1: [], 2: [], 3: [], 4: []}
        for col in i.columns:
            t = int(col.props.get("ColumnType", "0") or 0)
            if t in groups:
                groups[t].append((col.name, self.ext_name(i, col.external) if col.external else col.name))
        if not groups[1]:
            raise Stub(f"{c.name}: no business key column")
        names = {"unchanged": "unchanged output", "new": "new output", "fixed": "fixed attribute output", "changing": "changing attribute updates output",
                 "historical": "historical attribute inserts output", "inferred": "inferred member updates output"}
        outs = {}
        for k, frag in names.items():
            o = next((o for o in c.outputs if o.name.lower() == frag), None)
            if o is not None and any(self.feeds.get(x) == o.ref for x in self.feeds):
                outs[k] = o.name
        if outs.get("inferred") or pr.get("EnableInferredMember", "false").lower() == "true":
            raise Stub(f"{c.name}: inferred member support is not translated")
        spec.update({"conn": self.conn_name(c), "sql": sql, "keys": groups[1], "changing": groups[2], "historical": groups[3], "fixed": groups[4],
                     "outputs": outs, "fail_on_fixed": pr.get("FailOnFixedAttributeChange", "true").lower() == "true"})
        notes.append(f"{c.name}: rows are split by comparing with the current dimension rows; a row with both historical and changing changes goes to the "
                     "historical output only (UpdateChangingAttributeHistory is not applied)")

    # ---- destinations
    def dest_map(self, c, i) -> list:
        return [(col.name, self.ext_name(i, col.external) if col.external else col.name) for col in i.columns]

    def c_sql_dest(self, c, spec, notes):
        pr = c.props
        i = c.inputs[0]
        spec["conn"] = self.conn_name(c)
        mode = int(pr.get("AccessMode", "3") or 3)
        if c.cls == "AdoNetDestination":
            spec["table"] = pr.get("TableOrViewName", "").strip('"')
        elif c.cls == "SqlServerDestination":
            spec["table"] = pr.get("BulkInsertTableName", "")
        elif mode in (0, 3):
            spec["table"] = pr.get("OpenRowset", "")
        elif mode in (1, 4):
            spec["variable"] = pr.get("OpenRowsetVariable", "")
        else:
            raise Stub(f"{c.name}: destination access mode {mode} (SQL command) is not translated")
        spec["map"] = self.dest_map(c, i)
        spec["batch"] = int(pr.get("FastLoadMaxInsertCommitSize", "0") or 0) if pr.get("FastLoadMaxInsertCommitSize") not in ("2147483647",) else 0
        extra = [k for k in ("FastLoadKeepIdentity", "FastLoadKeepNulls") if pr.get(k, "false").lower() == "true"]
        notes.append(f"{c.name}: rows are appended with pandas to_sql (not a bulk fast load)" + (f"; {', '.join(extra)} not applied" if extra else "")
                     + ("; FastLoadOptions (" + pr["FastLoadOptions"] + ") not applied" if pr.get("FastLoadOptions") else ""))

    def c_flat_dest(self, c, spec, notes):
        i = c.inputs[0]
        cm = self.g.cm(next(iter(c.connections.values()), ""))
        p = cm.props
        spec.update({"conn": cm.name, "file_columns": p.get("columns", []), "header": p.get("ColumnNamesInFirstDataRow") == "True",
                     "qualifier": "" if p.get("TextQualifier", "<none>") == "<none>" else p.get("TextQualifier"), "codepage": int(p.get("CodePage", "1252") or 1252),
                     "unicode": p.get("Unicode") == "True", "overwrite": c.props.get("Overwrite", "true").lower() == "true",
                     "row_delimiter": (p.get("columns") or [{}])[-1].get("delimiter") or "\r\n", "map": self.dest_map(c, i)})
        if c.props.get("Header"):
            notes.append(f"{c.name}: the Header text property is not written")

    def c_excel_dest(self, c, spec, notes):
        i = c.inputs[0]
        cm = self.g.cm(next(iter(c.connections.values()), ""))
        spec.update({"conn": cm.name, "sheet": c.props.get("OpenRowset", "Sheet1$"), "map": self.dest_map(c, i)})
        notes.append(f"{c.name}: appends to the sheet with pandas / openpyxl (rewrites the sheet)")


# ======================================================================= split into assets

def _reads_writes(e: Executable) -> tuple[set, set]:
    reads, writes = set(), set()

    def ex(text):
        try:
            r = X.translate(text, flow=True, allow_assign=True)
            reads.update(r.variables)
            if r.assigns:
                writes.add(r.assigns)
        except X.ExprError:
            pass

    def walk(x: Executable):
        for t in x.expressions.values():
            ex(t)
        pr = x.props
        if x.kind == "ExecuteSQL":
            reads.update(b["variable"] for b in pr.get("params", []))
            writes.update(v for _, v in pr.get("results", []))
            if pr.get("SqlStmtSourceType") == "Variable":
                reads.add(pr.get("SqlStatementSource", ""))
        elif x.kind == "Expression":
            ex(pr.get("Expression", ""))
        elif x.kind == "ForLoop":
            for k in ("InitExpression", "EvalExpression", "AssignExpression"):
                if pr.get(k):
                    ex(pr[k])
        elif x.kind == "ForEach":
            writes.update(v for _, v in pr.get("mappings", []))
            for k in ("VarName", "VariableName"):
                if pr.get("enum", {}).get(k):
                    reads.add(pr["enum"][k])
        elif x.kind == "Script":
            reads.update(v.strip() for v in pr.get("ReadOnlyVariables", "").split(",") if v.strip())
            writes.update(v.strip() for v in pr.get("ReadWriteVariables", "").split(",") if v.strip())
        elif x.kind == "ExecutePackage":
            reads.update(a.get("BindedVariableOrParameterName", "") for a in pr.get("assignments", []))
        elif x.kind == "DataFlow" and x.dataflow:
            for comp in x.dataflow.components.values():
                if comp.props.get("VariableName"):
                    writes.add(comp.props["VariableName"])
                for k in ("OpenRowsetVariable", "SqlCommandVariable"):
                    if comp.props.get(k):
                        reads.add(comp.props[k])
                if comp.props.get("ParameterMapping"):
                    reads.add("<parameter mapping>")
                for port in comp.inputs + comp.outputs:
                    for col in port.columns:
                        if col.props.get("FriendlyExpression"):
                            ex(col.props["FriendlyExpression"])
        for k in x.constraints:
            if k.expression:
                ex(k.expression)
        for c in x.children:
            walk(c)
        for h in x.handlers.values():
            walk(h)
    walk(e)
    return {r for r in reads if not r.startswith(("$", "System::"))}, writes


def _norm(v: str) -> str:
    return v.split("::", 1)[-1].lower()


def split_plan(proj: Project, pkg: Package, callers: dict) -> tuple[bool, str]:
    root = pkg.root
    if callers.get(pkg.file):
        return False, f"it is run by {', '.join(sorted(set(callers[pkg.file])))} (Execute Package), which runs it inline as one unit"
    if root.handlers:
        return False, f"it has package event handlers ({', '.join(root.handlers)}) that see every task's events"
    if len(root.children) < 2 and not (root.children and component_for(proj, pkg, root.children[0])[0]):
        return False, "it has one top-level task, and no registry component covers it"
    for k in root.constraints:
        if k.value != 0 or k.eval_op != 2:
            return False, "a top-level precedence constraint is a Failure / Completion or expression constraint (only Success survives a split into assets)"
    if any(v.expression for v in pkg.variables):
        return False, "a package variable is an expression"
    rw = {c.name: _reads_writes(c) for c in root.children}
    for a, (_, wa) in rw.items():
        for b, (rb, _) in rw.items():
            if a != b:
                shared = {_norm(x) for x in wa} & {_norm(x) for x in rb}
                if shared:
                    return False, f"variable(s) {', '.join(sorted(shared))} written by {a!r} are read by {b!r} (variables do not cross assets)"
    if not any(component_for(proj, pkg, c)[0] for c in root.children):
        return False, "no top-level task maps to a registry component"
    return True, ""


def component_for(proj: Project, pkg: Package, e: Executable) -> tuple[str | None, dict, list]:
    """(registry component type, attributes, notes) when `e` can run on a registry component as a top-level asset, else (None, {}, [why not])."""
    if e.disabled or e.expressions or e.handlers:
        return None, {}, ["disabled, or has property expressions or event handlers"]
    if e.kind == "ExecuteSQL":
        pr = e.props
        c = proj.conn(pr.get("Connection", ""), pkg)
        if c is None or c.kind not in SQL_KINDS:
            return None, {}, ["connection is not OLE DB / ADO.NET"]
        if pr.get("SqlStmtSourceType", "DirectInput") != "DirectInput":
            return None, {}, ["the statement is not direct input"]
        rows = {"ResultSetType_None": "none", "ResultSetType_SingleRow": "single", "ResultSetType_Rowset": "all"}.get(pr.get("ResultType", "ResultSetType_None"))
        if rows is None:
            return None, {}, ["an XML result set"]
        from .runtime import _qmark_to_named, split_batches
        stmts = [x.strip() for x in split_batches(pr.get("SqlStatementSource", ""))]
        if not stmts:
            return None, {}, ["empty statement"]
        attrs = {"connection_string_env_var": env_conn(c.name), "sql_statements": stmts}
        notes = ["runs on sql_asset: the statement is committed when it ends"]
        if len(stmts) > 1:
            attrs["commit_per_statement"] = True          # SSIS without a transaction keeps what the batches before a failing one wrote
            notes = ["runs on sql_asset: the GO batches are run in order, each committed as it ends"]
        if pr.get("params"):
            # `?` markers bound to variables no task writes (constants for the run): sql_asset's named parameters, one value per marker
            consts = {v.qname: v for v in pkg.variables if not v.expression}
            _, written = _reads_writes(pkg.root)
            binds = sorted(pr["params"], key=lambda b: int(b["name"]) if str(b["name"]).isdigit() else -1)
            if (len(stmts) != 1 or any(b["direction"] != "Input" or not str(b["name"]).isdigit() for b in binds)
                    or [int(b["name"]) for b in binds] != list(range(len(binds)))
                    or any(b["variable"] not in consts or _norm(b["variable"]) in {_norm(w) for w in written} for b in binds)
                    or any(not isinstance(consts[b["variable"]].value, (str, int, float, bool)) for b in binds)):
                return None, {}, ["parameters bound to variables a task writes, or not one ordinal marker per parameter in one batch"]
            sql, n = _qmark_to_named(stmts[0])
            if n != len(binds) or ":" in re.sub(r":p\d+", "", sql):
                return None, {}, ["the statement has a colon of its own or a marker count that differs from its bindings"]
            attrs.update({"sql_statements": [sql], "named_parameters": True,
                          "parameters": {f"p{i}": consts[b["variable"]].value for i, b in enumerate(binds)}})
            notes.append("parameters: " + ", ".join(f"? {i} = {b['variable']} ({consts[b['variable']].value!r}, its design-time value; no task writes it)"
                                                    for i, b in enumerate(binds)))
        if rows != "none":                              # registry 0.10.232 (templates #197): the result set is the asset's value
            attrs["return_rows"] = rows
            binds = ", ".join(f"{n} -> {v}" for n, v in pr.get("results", []))
            notes.append(("single row: the first row of the last statement, as a dict; no row gives None and a warning, where SSIS fails the task" if rows == "single" else "full result set: every row, as a list of dicts")
                         + " (return_rows " + rows + "), is the asset's value for downstream assets" + (f"; the bindings ({binds}) set no variable: no other task reads them"
                                                                                                    if binds else ""))
        return "SqlAssetComponent", attrs, notes
    if e.kind in ("Ftp", "FileSystem"):
        from . import registry as R
        parts, notes = (R.ftp_task if e.kind == "Ftp" else R.fs_task)(proj, pkg, e)
        if parts is None:
            return None, {}, [notes]
        return "Parts", {"parts": parts}, notes
    if e.kind == "ExecuteProcess":
        pr = e.props
        if (not pr.get("Executable") or int(pr.get("SuccessValue", "0") or 0) != 0 or pr.get("FailTaskIfReturnCodeIsNotSuccessValue", "True") == "False"
                or any(pr.get(k) for k in ("StandardInputVariable", "StandardOutputVariable", "StandardErrorVariable"))):
            return None, {}, ["a success value other than 0, an ignored return code, or standard input / output variables"]
        attrs = {"command": f'"{pr["Executable"]}"' + (f" {pr['Arguments']}" if pr.get("Arguments") else ""), "interpreter": "cmd"}
        if pr.get("WorkingDirectory"):
            attrs["cwd"] = pr["WorkingDirectory"]
        if int(pr.get("TimeOut", "0") or 0):
            attrs["timeout_seconds"] = int(pr["TimeOut"])
        return "ShellCommandAssetComponent", attrs, ["runs on shell_command_asset through cmd (Windows, as SSIS ran it); exit code 0 is success"]
    if e.kind == "SendMail":
        pr = e.props
        c = proj.conn(pr.get("SMTPServer", ""), pkg)
        if (c is None or pr.get("MessageSourceType", "DirectInput") != "DirectInput" or pr.get("Attachments")
                or not re.search(r"SmtpServer=([^;]+)", c.conn_str, re.I) or not pr.get("To")):
            return None, {}, ["message from a variable or file, attachments, or no SMTP server"]
        to = [a.strip() for a in re.split(r"[;,]", pr.get("To", "")) if a.strip()]
        attrs = {"provider": "smtp", "resource_key": "ssis_smtp_" + slug(c.name), "to": to, "subject": pr.get("Subject", ""),
                 "body": pr.get("MessageSource", ""), "from_addr": pr.get("From", "")}
        for k in ("CC", "BCC"):
            if pr.get(k):
                attrs[k.lower()] = [a.strip() for a in re.split(r"[;,]", pr[k]) if a.strip()]
        notes = ["runs on email_send_asset through smtp_resource `ssis_smtp_" + slug(c.name) + "` (SMTP_HOST, else the SMTP connection's server; SMTP_PORT, else 25)"]
        prio = str(pr.get("Priority", "Normal") or "Normal").strip().lower()
        if prio in ("high", "low"):                     # registry 0.10.232 (templates #197): X-Priority / X-MSMail-Priority / Importance headers
            attrs["priority"] = prio
        elif prio != "normal":
            notes.append(f"Priority {pr['Priority']} is not one the component sets; the message is sent at normal priority")
        return "EmailSendAssetComponent", attrs, notes
    if e.kind == "DataFlow" and e.dataflow is not None:
        return _dataflow_component(proj, pkg, e)
    return None, {}, [f"{e.kind} has no registry component"]


def _dataflow_component(proj: Project, pkg: Package, e: Executable) -> tuple[str | None, dict, list]:
    """A data flow on registry components: a plain SQL copy (sql_to_database_asset), a flat file load (file_to_database_asset), a Pivot (pivot),
    an SCD wizard flow (scd_type_2), a SQL lookup (lookup), or a pipeline on dataframe_transform_chain. The first that fits wins; else the reasons."""
    from . import registry as R
    reasons = []
    typ, attrs, notes = _sql_copy(proj, pkg, e)
    if typ:
        return typ, attrs, notes
    reasons += notes
    classes = {c.cls for c in e.dataflow.components.values()}
    for fn, applies in ((R.flat_to_table, "FlatFileSource" in classes), (R.pivot_flow, "Pivot" in classes), (R.scd_flow, "SCD" in classes),
                        (R.lookup_flow, "Lookup" in classes), (R.chain_flow, True)):
        if not applies:
            continue
        parts, why = fn(proj, pkg, e)
        if parts:
            return "Parts", {"parts": parts}, why
        reasons.append(f"{R.RID.get(fn.__name__, fn.__name__.replace('_flow', '').replace('_', ' '))}: {why}")
    return None, {}, reasons


def _sql_copy(proj: Project, pkg: Package, e: Executable) -> tuple[str | None, dict, list]:
    """Exactly one OLE DB / ADO.NET source and one OLE DB / ADO.NET destination -> sql_to_database_asset (with source_parameters bound to constant
    variables and the fast load's destination_options, registry 0.10.232)."""
    from . import registry as R
    comps = list(e.dataflow.components.values())
    if len(comps) != 2:
        return None, {}, ["sql_to_database_asset: not a plain one-source, one-destination copy"]
    src = next((x for x in comps if x.cls in ("OleDbSource", "AdoNetSource")), None)
    dst = next((x for x in comps if x.cls in ("OleDbDestination", "AdoNetDestination")), None)
    if src is None or dst is None:
        return None, {}, ["sql_to_database_asset: source and destination are not both OLE DB / ADO.NET"]
    sp, dp = src.props, dst.props
    smode, dmode = int(sp.get("AccessMode", "0") or 0), int(dp.get("AccessMode", "3") or 3)
    if (src.cls == "OleDbSource" and smode not in (0, 2)) or (dst.cls == "OleDbDestination" and dmode not in (0, 3)):
        return None, {}, ["sql_to_database_asset: variable-driven tables or queries"]
    sc = proj.conn(next(iter(src.connections.values()), ""), pkg)
    dc = proj.conn(next(iter(dst.connections.values()), ""), pkg)
    if sc is None or dc is None:
        return None, {}, ["sql_to_database_asset: connection not found"]
    notes = ["runs on sql_to_database_asset: the mapped columns are appended to the destination table (pandas)"]
    params = None
    if sp.get("ParameterMapping"):
        sql, params, why = R.source_parameters(pkg, src)
        if sql is None:
            return None, {}, [f"sql_to_database_asset: {why}"]
        notes.append(why)
    dfg_out = next(o for o in src.outputs if not o.is_error)
    out_ext = {col.lineage: (_ext(dfg_out, col.external) if col.external else col.name) for col in dfg_out.columns}
    mapping = {}
    for col in dst.inputs[0].columns:
        s_name = out_ext.get(col.upstream, col.name)
        mapping[s_name] = _ext(dst.inputs[0], col.external) if col.external else col.name
    attrs = {"source_url_env_var": env_conn(sc.name), "destination_url_env_var": env_conn(dc.name)}
    if params is not None:
        attrs.update({"source_query": sql, "source_parameters": params})
    elif src.cls == "AdoNetSource":
        if smode == 2:
            attrs["source_query"] = sp.get("SqlCommand", "")
        else:
            s_schema, s_table = _table(sp.get("TableOrViewName", ""))
            attrs.update({"source_table": s_table, **({"source_schema": s_schema} if s_schema else {})})
    elif smode == 2:
        attrs["source_query"] = sp.get("SqlCommand", "")
    else:
        s_schema, s_table = _table(sp.get("OpenRowset", ""))
        attrs.update({"source_table": s_table, **({"source_schema": s_schema} if s_schema else {})})
    d_schema, d_table = _table(dp.get("TableOrViewName", "") if dst.cls == "AdoNetDestination" else dp.get("OpenRowset", ""))
    attrs.update({"destination_table": d_table, **({"destination_schema": d_schema} if d_schema else {}), "if_exists": "append",
                  "column_mapping": mapping, "column_mapping_mode": "mapped_only"})
    if not attrs.get("source_query") and not attrs.get("source_table") or not d_table:
        return None, {}, ["sql_to_database_asset: no source table / query or destination table"]
    opts, onotes = R.destination_options(dst)
    if opts:
        attrs["destination_options"] = opts
        notes += onotes
    return "SQLToDatabaseAssetComponent", attrs, notes


def _ext(port, ref):
    for x in port.external:
        if x["ref"] == ref:
            return x["name"]
    return ref.rsplit("[", 1)[-1].rstrip("]") if "[" in ref else ref


def _table(name: str) -> tuple[str | None, str]:
    parts = [p.strip().strip("[]\"`") for p in re.split(r"\.(?![^\[]*\])", (name or "").strip()) if p.strip()]
    if not parts:
        return None, ""
    return (parts[-2] if len(parts) > 1 else None), parts[-1]


# ======================================================================= project

HEADER = '''"""SSIS package {name} ({file}), generated by ssis-to-dagster. See MIGRATION.md for what each task became and what differs from SSIS."""
import datetime
from decimal import Decimal

import dagster as dg

from ...runtime import (Ctx, SsisCaveat, SsisError, constraint, enum_files, enum_rows, exec_package, exec_process, exec_sql, file_system, for_loop,
                        foreach, ftp, fx, run_dataflow, run_flow, run_package, send_mail, step, chain_frame, chain_mask)

'''


def convert(proj: Project) -> list[PkgResult]:
    slugs, used = {}, set()
    for f in sorted(proj.packages):
        sl = slug(proj.packages[f].name)
        while sl in used:
            sl += "_2"
        used.add(sl)
        slugs[f] = sl
    callers: dict[str, list] = {}

    def find_calls(pkg, e):
        for c in e.children + list(e.handlers.values()):
            if c.kind == "ExecutePackage" and c.props.get("UseProjectReference") == "True":
                callers.setdefault(c.props.get("PackageName", ""), []).append(pkg.name)
            find_calls(pkg, c)
    for pkg in proj.packages.values():
        find_calls(pkg, pkg.root)
    results = []
    for f in sorted(proj.packages):
        results.append(convert_package(proj, proj.packages[f], slugs, callers))
    return results


def _connections_code(proj: Project, pkg: Package, g: PackageGen) -> str:
    out = {}
    for c in proj.connections + pkg.connections:
        d = {"kind": c.kind}
        if c.kind in ("FILE", "FLATFILE", "EXCEL", "MULTIFLATFILE"):
            d["path"] = c.conn_str
        if c.kind == "SMTP":
            m = re.search(r"SmtpServer=([^;]+)", c.conn_str, re.I)
            d["server"] = m.group(1) if m else ""
        if c.kind == "FTP":
            d.update({k: c.props.get(k, "") for k in ("server", "port", "user", "passive")})
        ex = {}
        for k, v in c.expressions.items():
            try:
                ex[k] = Code(g.lam(v))
            except Stub as s:
                g.stubs.append((f"connection {c.name}", str(s)))
                ex[k] = Code(f"lambda ctx: (_ for _ in ()).throw(SsisCaveat({('connection ' + c.name + ': ' + str(s))!r}))")
        if ex:
            d["expressions"] = ex
        out[c.name] = d
    return "CONNECTIONS = " + code_repr(out) + "\n"


def convert_package(proj: Project, pkg: Package, slugs: dict, callers: dict) -> PkgResult:
    g = PackageGen(proj, pkg, slugs, callers)
    sl = slugs[pkg.file]
    split, why = split_plan(proj, pkg, callers)
    for n in pkg.notes:
        g.stubs.append(("package", n))
    root_fn, handlers, variables, params = g.build()
    conn_code = _connections_code(proj, pkg, g)
    lines = [HEADER.format(name=pkg.name, file=pkg.file), conn_code, "VARIABLES = " + code_repr(variables) + "\n",
             "PARAMETERS = " + code_repr(params) + "\n\n"]
    lines += [f + "\n" for f in g.fns]
    lines.append(textwrap.dedent(f'''\
        def run_package_{sl}(overrides=None, log=print, parent=None):
            """Run the whole package; `overrides` sets parameters by name (what an SSISDB environment or a parent package did)."""
            ctx = Ctx({pkg.name!r}, VARIABLES, PARAMETERS, CONNECTIONS, log=log, overrides=overrides, parent=parent)
            return run_package(ctx, {root_fn}, {handlers or "None"})

    '''))
    pfields = []
    for x in proj.params + pkg.params:
        pfields.append((slug(x.name), x))
    cfg = f"class {_camel(sl)}Config(dg.Config):\n"
    if pfields:
        for fname, x in pfields:
            typ, default = _cfg_type(x)
            cfg += f"    {fname}: {typ} = {default}\n"
    else:
        cfg += "    pass\n"
    lines.append(cfg + "\n")
    names = {slug(x.name): x.qname for x in proj.params + pkg.params}
    lines.append(f"_PARAM_NAMES = {names!r}\n\n")
    assets, comps = [], {}
    rows_extra = []
    if not split:
        lines.append(textwrap.dedent(f'''\
            @dg.asset(name={sl!r}, group_name="ssis", kinds={{"ssis"}}, description={("SSIS package " + pkg.name + " (" + pkg.file + ")")!r})
            def {sl}_asset(context: dg.AssetExecutionContext, config: {_camel(sl)}Config) -> dg.MaterializeResult:
                overrides = {{_PARAM_NAMES[k]: v for k, v in config.model_dump().items() if v is not None}}
                ctx = run_package_{sl}(overrides, log=context.log.info)
                return dg.MaterializeResult(metadata={{"tasks_run": ctx.stats["tasks"], "rows_read": ctx.stats["rows_read"], "rows_written": ctx.stats["rows_written"]}})
        '''))
        assets.append({"asset": sl, "deps": [], "kind": "python"})
    else:
        root = pkg.root
        names_by_ref = {c.ref: c.name for c in root.children}
        deps: dict[str, list] = {c.name: [] for c in root.children}
        for k in root.constraints:
            deps[names_by_ref[k.to]].append(names_by_ref[k.frm])
        keys = {c.name: f"{sl}__{slug(c.name)}" for c in root.children}
        step_fns = _top_step_fns(g, root)
        from . import registry as R
        mapped, terms = {}, {}
        for c in root.children:
            typ, attrs, notes = component_for(proj, pkg, c)
            if typ:
                parts = attrs["parts"] if typ == "Parts" else [R.Part("", typ, attrs, terminal=True)]
                mapped[c.name] = (parts, notes)
                terms[c.name] = [keys[c.name] + p.suffix for p in parts if p.terminal and not p.resource]
            else:
                terms[c.name] = [keys[c.name]]
        mapped_paths = tuple(f"{root.name}\\{n}" for n in mapped)
        g.stubs = [x for x in g.stubs if not any(x[0] == m or x[0].startswith(m + "\\") for m in mapped_paths)]
        chain_code = []
        for c in root.children:
            key = keys[c.name]
            d = [t for x in deps[c.name] for t in terms[x]]
            if c.name in mapped:
                parts, notes = mapped[c.name]
                for p in parts:
                    if p.code:
                        chain_code.append(p.code)
                    a = _fill(p.attrs, key, sl)
                    if p.type == "EmailSendAssetComponent":
                        cmn = proj.conn(c.props.get("SMTPServer", ""), pkg)
                        host = re.search(r"SmtpServer=([^;]+)", cmn.conn_str, re.I).group(1)
                        ssl = re.search(r"EnableSsl=True", cmn.conn_str, re.I) is not None
                        comps[f"{sl}__smtp_{slug(cmn.name)}"] = yaml.safe_dump({"type": "dagster_community_components.SMTPResourceComponent", "attributes": {
                            "resource_key": a["resource_key"], "host": "{{ env.SMTP_HOST or '" + host.replace("'", "") + "' }}",
                            "port": "{{ env.SMTP_PORT or 25 }}", "use_tls": ssl}}, sort_keys=False)   # SMTP_HOST / SMTP_PORT as the runtime's send_mail reads them
                    if p.resource:
                        comps[f"{sl}__{p.resource}"] = yaml.safe_dump({"type": f"dagster_community_components.{p.type}", "attributes": a}, sort_keys=False)
                        continue
                    pkey = key + p.suffix
                    reads = [key + r for r in p.reads]
                    pd_ = [] if reads else d
                    a = {R.KEY_FIELD.get(p.type, "asset_name"): pkey, **a, "group_name": "ssis",
                         "description": f"SSIS {c.kind} {c.name!r} in package {pkg.name}" + (f" ({p.suffix.strip('_').replace('_', ' ')})" if p.suffix else ""),
                         **({"deps": pd_} if pd_ else {})}
                    if p.dry:
                        a["dry_run"] = "{{ env.SSIS_DRY_RUN == '1' }}"
                    comps[pkey] = yaml.safe_dump({"type": f"dagster_community_components.{p.type}", "attributes": a}, sort_keys=False, default_flow_style=False,
                                                 allow_unicode=True, width=1000)
                    group = [pkey] + [key + x for x in p.extra]       # one (multi-)asset: selected together
                    assets.append({"asset": pkey, "deps": pd_ + reads, "kind": "component", "component": p.type, "reads": reads, "group": group})
                    for x in p.extra:                    # further outputs of the same multi-asset: same upstreams
                        assets.append({"asset": key + x, "deps": pd_ + reads, "kind": "component", "component": p.type, "reads": reads, "group": group})
                rids = sorted({R.RID[p.type] for p in parts if not p.resource}, key=lambda r: [R.RID[p.type] for p in parts if not p.resource].index(r))
                for r in g.rows:
                    if r.path == f"{root.name}\\{c.name}":
                        r.became, r.notes = "component " + " + ".join(rids), notes
            else:
                fn = step_fns[c.name]
                dep_code = ", ".join(f"dg.AssetKey({x!r})" for x in d)
                lines.append(textwrap.dedent(f'''\
                    @dg.asset(name={key!r}, group_name="ssis", kinds={{"ssis"}}, deps=[{dep_code}], description={("SSIS " + c.kind + " " + c.name + " in package " + pkg.name)!r})
                    def {key}_asset(context: dg.AssetExecutionContext, config: {_camel(sl)}Config) -> dg.MaterializeResult:
                        overrides = {{_PARAM_NAMES[k]: v for k, v in config.model_dump().items() if v is not None}}
                        ctx = Ctx({pkg.name!r}, VARIABLES, PARAMETERS, CONNECTIONS, log=context.log.info, overrides=overrides)
                        run_package(ctx, lambda ctx: run_flow(ctx, {pkg.name!r}, [step({c.name!r}, {fn}{", disabled=True" if c.disabled else ""})], []))
                        return dg.MaterializeResult(metadata={{"tasks_run": ctx.stats["tasks"], "rows_read": ctx.stats["rows_read"], "rows_written": ctx.stats["rows_written"]}})

                '''))
                assets.append({"asset": key, "deps": d, "kind": "python"})
        if chain_code:
            lines.append(textwrap.dedent(f'''\
                # ---- callables of the dataframe_transform_chain components (Derived Column / Data Conversion / Aggregate / split conditions)

                def _chain_ctx():
                    """A package context for one chain callable: design-time variables, parameters (SSIS_PARAM_* overrides), connections."""
                    return Ctx({pkg.name!r}, VARIABLES, PARAMETERS, CONNECTIONS, log=lambda *a, **k: None)


            '''))
            lines += [x + "\n" for x in chain_code]
    return PkgResult(package=pkg, slug=sl, code="".join(lines), rows=g.rows + rows_extra, assets=assets, components=comps, stubs=g.stubs,
                     split=split, split_reason=why, scripts=g.scripts, uses=g.uses)


def _fill(o, key: str, sl: str):
    """Fill the registry placeholders: @K@ the task's asset key, @SLUG@ the package folder (@PKG@, the Python package, is filled by write_project)."""
    if isinstance(o, str):
        return o.replace("@K@", key).replace("@SLUG@", sl)
    if isinstance(o, dict):
        return {k: _fill(v, key, sl) for k, v in o.items()}
    if isinstance(o, list):
        return [_fill(v, key, sl) for v in o]
    return o


def _top_step_fns(g: PackageGen, root: Executable) -> dict:
    """The functions generated for the top-level tasks, found by name in the root container's run_flow call."""
    src = "\n".join(g.fns)
    out = {}
    for c in root.children:
        m = re.search(r"step\(" + re.escape(repr(c.name)) + r", (\w+)", src)
        out[c.name] = m.group(1) if m else "None"
    return out


def _camel(s: str) -> str:
    return "".join(p.capitalize() for p in s.split("_")) or "Pkg"


def _cfg_type(x) -> tuple[str, str]:
    import datetime
    from decimal import Decimal
    v = x.value
    if x.sensitive:
        return "str | None", "None"
    if isinstance(v, bool):
        return "bool", repr(v)
    if isinstance(v, int):
        return "int", repr(v)
    if isinstance(v, float):
        return "float", repr(v)
    if isinstance(v, (datetime.datetime, Decimal)):
        return "str", repr(str(v))
    return "str | None", repr(v) if v is not None else "None"


# ======================================================================= write the project

def write_project(proj: Project, results: list[PkgResult], out: Path, pkg_name: str) -> dict:
    out = Path(out)
    src = out / "src" / pkg_name
    if (src / "defs").exists():
        shutil.rmtree(src / "defs")
    (src / "defs").mkdir(parents=True, exist_ok=True)
    uses = set().union(*(r.uses for r in results)) if results else set()
    deps = ["dagster>=1.11", "sqlalchemy>=2", "pandas>=2", REGISTRY_PIN]
    if "excel" in uses:
        deps.append("openpyxl")
    (out / "pyproject.toml").write_text(textwrap.dedent(f'''\
        [project]
        name = "{pkg_name}"
        version = "0.1.0"
        requires-python = ">=3.10"
        dependencies = {json.dumps(deps)}

        [dependency-groups]
        dev = ["dagster-webserver", "dagster-dg-cli"]

        [build-system]
        requires = ["hatchling"]
        build-backend = "hatchling.build"

        [tool.hatch.build.targets.wheel]
        packages = ["src/{pkg_name}"]

        [tool.dg]
        directory_type = "project"

        [tool.dg.project]
        root_module = "{pkg_name}"
    '''), encoding="utf-8")
    (src / "__init__.py").write_text("", encoding="utf-8")
    (src / "definitions.py").write_text(textwrap.dedent('''\
        from pathlib import Path

        from dagster import definitions, load_from_defs_folder


        @definitions
        def defs():
            return load_from_defs_folder(path_within_project=Path(__file__).parent)
    '''), encoding="utf-8")
    shutil.copy(Path(__file__).parent / "runtime.py", src / "runtime.py")
    (src / "defs" / "__init__.py").write_text("", encoding="utf-8")
    for r in results:
        d = src / "defs" / r.slug
        d.mkdir(parents=True, exist_ok=True)
        (d / "__init__.py").write_text("", encoding="utf-8")
        (d / "package.py").write_text(r.code, encoding="utf-8")
        for key, text in r.components.items():
            cd = d / key
            cd.mkdir(exist_ok=True)
            (cd / "defs.yaml").write_text(text.replace("@PKG@", pkg_name), encoding="utf-8")
        for fname, text in r.scripts.items():
            (out / "scripts").mkdir(exist_ok=True)
            (out / "scripts" / fname).write_text(text, encoding="utf-8")
    manifest = build_manifest(proj, results)
    (out / "migration_manifest.json").write_text(json.dumps(manifest, indent=1, default=str), encoding="utf-8")
    (out / "MIGRATION.md").write_text(render_report(proj, results, manifest), encoding="utf-8")
    (out / ".env.example").write_text(render_env(proj, results), encoding="utf-8")
    for env in proj.environments:
        (out / "environments").mkdir(exist_ok=True)
        (out / "environments" / f"{slug(env.name)}.env").write_text(render_environment(env), encoding="utf-8")
    return manifest


def coverage(results: list[PkgResult]) -> dict:
    tasks = [row for r in results for row in r.rows if row.became not in ("container",)]
    return {"tasks": len(tasks), "component": sum(1 for t in tasks if t.became.startswith("component")),
            "python": sum(1 for t in tasks if t.became.startswith("Python")), "stub": sum(1 for t in tasks if t.became.startswith("stub")),
            "disabled": sum(1 for t in tasks if t.became == "disabled")}


def build_manifest(proj: Project, results: list[PkgResult]) -> dict:
    units = []
    for n, r in enumerate(results, 1):
        exp = {"assets": [{"asset": a["asset"], "deps": a["deps"]} for a in r.assets]}
        units.append({"id": f"P{n:03d}", "kind": "package", "source": r.package.file, "artifact": ", ".join(a["asset"] for a in r.assets),
                      "caveat": "stub" if r.stubs else "", "status": "pending", "stubs": [list(s) for s in r.stubs], "split": r.split,
                      "split_reason": r.split_reason, "coverage": coverage([r]), "expected": exp,
                      "stub_assets": sorted({a["asset"] for a in r.assets if a["kind"] == "python"}) if r.stubs else [],
                      "dry_run_with": dry_run_with(r)})
    return {"version": 1, "project": proj.name, "units": units, "coverage": coverage(results), "secrets_dropped": len(proj.secrets),
            "dry_run_with": {k: v for u in units for k, v in u["dry_run_with"].items()}}


def dry_run_with(r: PkgResult) -> dict:
    """{asset: the other assets gate 4 selects with it}: the assets whose DataFrame it loads (transitively; a single-asset run has no upstream
    value) and the other outputs of its multi-asset (which cannot be selected apart). Every one of them has dry_run, so the run still connects nowhere."""
    by = {a["asset"]: a for a in r.assets}
    out = {}
    for a in r.assets:
        sel, todo = set(), [a["asset"]]
        while todo:
            k = todo.pop()
            if k in sel or k not in by:
                continue
            sel.add(k)
            todo += by[k].get("reads", []) + by[k].get("group", [])
        sel.discard(a["asset"])
        if sel:
            out[a["asset"]] = sorted(sel)
    return out


GLOBAL_DIFFS = [
    "Tasks a container could run in parallel run one at a time, in precedence order (SSIS's MaxConcurrentExecutables is not reproduced).",
    "Data flows run in pandas in this process: no buffers, no back pressure; memory holds every row of a data flow at once.",
    "Error outputs are not populated except the Lookup no-match redirect: a row that fails a conversion fails the component.",
    "Transactions (TransactionOption), checkpoints (CheckpointFileName) and logging providers are not reproduced; Dagster's run log and re-execution replace them.",
    "Every failure counts against the container's MaximumErrorCount, also one a Failure constraint handles: as in SSIS, the package then fails at the end.",
    "Event handlers bubble from each task to every container above it, as in SSIS; System::Propagate set to False in a handler stops the bubbling.",
    "Variables live in one table per package run (container scoping is flattened); expression variables are re-evaluated on every read.",
    "SSIS expression strings compare by code point (the Windows locale is not used); (DT_WSTR) of a date writes YYYY-MM-DD HH:MM:SS.",
    "Connection managers become SSIS_CONN_<NAME> (SQLAlchemy URL) environment variables; Windows authentication must be expressed in that URL.",
    "SQL Agent schedules are not in the packages: add a Dagster schedule for each job step that ran a package.",
]


def render_report(proj: Project, results: list[PkgResult], manifest: dict) -> str:
    cov = manifest["coverage"]
    lines = [f"# Migration report: SSIS project {proj.name}", "",
             f"Source: `{proj.source}` ({len(results)} package(s), {len(proj.connections)} project connection manager(s), "
             f"{len(proj.params)} project parameter(s), {len(proj.environments)} environment(s)).", "",
             f"Tasks and containers: {cov['tasks']}, of which **{cov['component']} run on registry components**, {cov['python']} are generated Python, "
             f"{cov['stub']} are stubs (fail with SSIS-CAVEAT) and {cov['disabled']} are disabled.", "",
             f"Secrets dropped on load (names only, never copied): {len(proj.secrets)}." + ("" if not proj.secrets else " " + "; ".join(proj.secrets)), ""]
    for r in results:
        cv = coverage([r])
        lines += [f"## {r.package.name} (`{r.package.file}`)", "",
                  f"Assets: {', '.join('`' + a['asset'] + '`' + (' (' + a['component'] + ')' if a['kind'] == 'component' else '') for a in r.assets)}. "
                  f"{cv['component']} component, {cv['python']} Python, {cv['stub']} stub.", ""]
        if r.split:
            lines.append("Split: each top-level task is its own asset, joined by the package's Success constraints; tasks share no variables.")
        else:
            lines.append(f"Not split into per-task assets: {r.split_reason}.")
        if r.package.format_version:
            lines.append(f"PackageFormatVersion {r.package.format_version}; protection level {r.package.protection or 'default'}.")
        lines += ["", "| Task | Type | Became | Notes / differences |", "|---|---|---|---|"]
        for row in r.rows:
            lines.append(f"| {row.path} | {row.kind} | {row.became} | {'; '.join(row.notes).replace('|', '/')} |")
        if r.stubs:
            lines += ["", "Stubs (each fails with SSIS-CAVEAT until resolved):", ""]
            lines += [f"- `{p}`: {why}" for p, why in r.stubs]
        lines.append("")
    lines += ["## Differences that apply to every package", ""] + [f"- {d}" for d in GLOBAL_DIFFS] + [""]
    if proj.environments:
        lines += ["## Environments", ""]
        for env in proj.environments:
            refs = ", ".join(f"{k} <- {v}" for k, v in env.references.items()) or "none"
            lines.append(f"- `{env.name}`: {len(env.variables)} variable(s) ({sum(1 for v in env.variables if v.sensitive)} sensitive, values not kept); "
                         f"references {refs}. Written as `environments/{slug(env.name)}.env` (SSIS_PARAM_<NAME> per referenced parameter).")
        lines.append("")
    lines += ["## Run it", "", "```", "uv sync", "uv run dg check defs", "uv run dg dev", "```", "",
              "Set the variables in `.env.example` first. `SSIS_DRY_RUN=1` runs every asset without touching databases, files, mail or FTP.", ""]
    if manifest.get("dry_run_with"):
        lines[-2:] = [lines[-2][:-1] + "; an asset that loads another asset's DataFrame is dry-run together with it (validate gate 4 selects them "
                      "together: `dry_run_with` in migration_manifest.json).", ""]
    return "\n".join(lines)


def render_env(proj: Project, results: list[PkgResult]) -> str:
    names = set()
    for r in results:
        names.update(re.findall(r"SSIS_CONN_\w+", "\n".join(r.components.values())))
    for c in proj.connections + [c for r in results for c in r.package.connections]:
        if c.kind in SQL_KINDS:
            names.add(env_conn(c.name))
        if c.kind == "FTP":
            names.add("SSIS_FTP_" + re.sub(r"\W", "_", c.name).upper() + "_PASSWORD")
        if c.kind == "SMTP":
            names.update({"SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD"})
    sens = [x for x in proj.params + [p for r in results for p in r.package.params] if x.sensitive]
    names.update("SSIS_PARAM_" + re.sub(r"\W", "_", x.name).upper() for x in sens)
    return "# names only: values are never copied from the SSIS project\n" + "".join(f"{n}=\n" for n in sorted(names))


def render_environment(env) -> str:
    out = [f"# SSISDB environment {env.name} (folder {env.folder or '?'}): parameters it set, as SSIS_PARAM_<NAME>. Sensitive values are not kept."]
    byname = {v.name: v for v in env.variables}
    for param, var in sorted(env.references.items()):
        v = byname.get(var)
        val = "" if v is None or v.sensitive or v.value is None else str(v.value)
        out.append(f"SSIS_PARAM_{re.sub(chr(92) + 'W', '_', param.split('::', 1)[-1]).upper()}={val}")
    return "\n".join(out) + "\n"
