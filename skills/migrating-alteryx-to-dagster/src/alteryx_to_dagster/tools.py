"""Per-tool conversion: Alteryx tool -> registry component (YAML) or Python asset, with the report notes.

Rule: a registry component is used when its fields reproduce the tool's configuration with Alteryx's documented
semantics (reference/mapping.md says which, and reference/semantics.md where each semantic comes from); otherwise the
tool becomes a Python asset calling `alteryx_rt` (the reason is recorded in python_reason and the wishlist), and what
cannot be converted at all is a stub that fails with ALTERYX-CAVEAT.
"""
from __future__ import annotations

import json
import re
import textwrap
from pathlib import PureWindowsPath

from . import formula as F
from . import plan as P
from .model import FieldInfo, Tool, slug
from .plan import PyAsset, ToolPlan, YamlDoc


class Stub(Exception):
    def __init__(self, reason: str, unsupported: bool = False):
        super().__init__(reason)
        self.unsupported = unsupported


# Tools with no runtime meaning in Dagster
DROPPED_TOOLS = {
    "ToolContainer": "layout container (its tools are converted; a disabled container's tools are dropped)",
    "TextBox": "comment", "Comment": "comment", "HtmlBox": "comment", "Explorer": "viewer",
    "BrowseV2": "Browse: Dagster shows each asset's rows in its materialization metadata; nothing to run",
    "Browse": "Browse: Dagster shows each asset's rows in its materialization metadata; nothing to run",
    "Action": "interface action (applied when its macro is spliced, otherwise app-only)",
    "Tab": "interface tool", "TextBox_Question": "interface tool", "QuestionTextBox": "interface tool",
    "CheckBoxGroup": "interface tool", "CheckBox": "interface tool", "DropDown": "interface tool", "ListBox": "interface tool",
    "NumericUpDown": "interface tool", "Label": "interface tool", "LabelGroup": "interface tool", "RadioButtonGroup": "interface tool",
    "RadioButton": "interface tool", "FileBrowse": "interface tool", "FolderBrowse": "interface tool", "Date": "interface tool",
    "Link": "interface tool", "Condition": "interface tool", "Error": "interface tool", "Map": "interface tool", "Tree": "interface tool",
    "ControlParam": "batch-macro control parameter (the macro is not spliced)",
    "MacroInput": "", "MacroOutput": "",
}
PASSTHROUGH_TOOLS = {
    "BlockUntilDone": "Block Until Done: Dagster runs an asset only after its upstream assets materialize; the outputs are its input unchanged",
    "CacheDataset": "Cache Dataset: Dagster's IO manager already stores every asset's output",
}
FILE_FORMATS = {"0": "csv", "19": "yxdb", "25": "xlsx", "24": "xlsx", "4": "xls", "29": "json", "38": "parquet", "32": "avro"}


# ---------------------------------------------------------------- helpers

def make_stub(ctx, tool: Tool, p: ToolPlan, reason: str, unsupported: bool = False) -> None:
    p.status = P.UNSUPPORTED if unsupported else P.STUB
    p.notes.append(("Unknown tool: " if unsupported else "Not converted: ") + reason)
    p.python, p.docs = [], []
    anchors = _used_anchors(ctx, tool) or ["Output"]
    ins = [a for a in ctx.input_assets(tool) if a]
    for anchor in anchors:
        name = ctx.asset_name(tool, anchor)
        p.outputs[anchor] = name
        p.python.append(PyAsset(name, _py_asset(ctx, tool, name, ins, [], f"raise rt.AlteryxCaveat({('ALTERYX-CAVEAT: tool ' + tool.tool_id + ' (' + tool.short + '): ' + reason)!r})", anchor=anchor)))


def _used_anchors(ctx, tool: Tool) -> list[str]:
    from .convert import OUTPUT_ANCHORS
    used = []
    for c in ctx.wf.outputs_of(tool.tool_id):
        if c.origin_anchor not in used:
            used.append(c.origin_anchor)
    order = OUTPUT_ANCHORS.get(tool.short, ["Output"])
    return sorted(used, key=lambda a: order.index(a) if a in order else 99)


def _anchors(ctx, tool: Tool, primary: str = "Output") -> list[str]:
    """Anchors that get an asset: every used anchor, and the primary one also when nothing is connected (a terminal tool)."""
    used = _used_anchors(ctx, tool)
    return used or [primary]


def _ident(name: str) -> str:
    s = re.sub(r"\W", "_", name)
    return s if s and not s[0].isdigit() else "_" + s


def _desc(tool: Tool, extra: str = "") -> str:
    lab = " ".join((tool.annotation or "").split())
    d = f"Alteryx tool {tool.tool_id} ({tool.short})" + (f": {lab}" if lab else "")
    return d + (f". {extra}" if extra else "")


def _common(ctx, tool: Tool, name: str, p: ToolPlan, extra_desc: str = "") -> dict:
    todo = (" TODO: " + "; ".join(p.todos)) if p.todos else ""
    return {"asset_name": name, "group_name": ctx.wslug, "description": _desc(tool, extra_desc) + todo}


def _one_input(ctx, tool: Tool, anchor: str | None = None) -> str:
    ins = [a for a in ctx.input_assets(tool, anchor)]
    if not ins:
        raise Stub(f"no input connected{(' on ' + anchor) if anchor else ''}")
    if ins[0] is None:
        raise Stub("its input comes from a tool that produces no asset (dropped or unconverted upstream)")
    return ins[0]


def _py_asset(ctx, tool: Tool, name: str, ins: list[str], params: list[str], body: str, anchor: str = "Output", kinds=("pandas",)) -> str:
    args = ["context: dg.AssetExecutionContext"] + [f"in{i}: pd.DataFrame" for i in range(len(ins))]
    insd = ", ".join(f'"in{i}": dg.AssetIn(key={a!r})' for i, a in enumerate(ins))
    desc = _desc(tool, f"Output anchor {anchor}." if anchor not in ("Output",) else "")
    body = textwrap.indent(body.strip("\n"), "    ")
    return (f"@dg.asset(\n    name={name!r},\n    group_name={ctx.wslug!r},\n    ins={{{insd}}},\n    kinds={set(kinds)!r},\n"
            f"    description={desc!r},\n)\ndef {_ident(name)}({', '.join(args)}) -> pd.DataFrame:\n{body}\n")


def _py_multi(ctx, tool: Tool, names: dict[str, str], ins: list[str], body: str) -> str:
    """A multi_asset with one output per Alteryx anchor; body must return a dict anchor -> frame."""
    args = ["context: dg.AssetExecutionContext"] + [f"in{i}: pd.DataFrame" for i in range(len(ins))]
    insd = ", ".join(f'"in{i}": dg.AssetIn(key={a!r})' for i, a in enumerate(ins))
    outs = ", ".join(f'{_ident(n)!r}: dg.AssetOut(key={n!r}, group_name={ctx.wslug!r}, kinds={{"pandas"}}, is_required=False)' for n in names.values())
    fn = _ident(list(names.values())[0]) + "_multi"
    yields = "\n".join(f"if {a!r} in res and context.op_execution_context.selected_output_names and {_ident(n)!r} in context.op_execution_context.selected_output_names:\n    yield dg.Output(res[{a!r}], output_name={_ident(n)!r}, metadata={{'dagster/row_count': len(res[{a!r}])}})"
                       for a, n in names.items())
    body = textwrap.indent(body.strip("\n") + "\n" + yields, "    ")
    return (f"@dg.multi_asset(\n    name={fn!r},\n    ins={{{insd}}},\n    outs={{{outs}}},\n    can_subset=True,\n"
            f"    description={_desc(tool)!r},\n)\ndef {fn}({', '.join(args)}):\n{body}\n")


def _formula_expr(ctx, p: ToolPlan, field: str, src: str, mode="vector", current_field=None, row_ref=None) -> F.Emitted | None:
    try:
        em = F.translate(src, mode=mode, constants=ctx.constants, current_field=current_field, row_ref=row_ref)
        p.formulas.append({"field": field, "alteryx": src, "python": em.code})
        for c in em.caveats:
            if c not in p.notes:
                p.notes.append(c)
        return em
    except F.Untranslatable as e:
        p.formulas.append({"field": field, "alteryx": src, "error": str(e)})
        return None


def _wrap(ctx, kind: str, code: str, extra: str = "") -> str:
    """Expression string for the registry formula/filter: evaluated through alteryx_rt so an error fails the run (not NaN)."""
    return f'__import__("{ctx.pkg}.alteryx_rt", fromlist=["_"]).{kind}(df, lambda df, rt: {code}{extra})'


def _fields_meta(tool: Tool, anchor="Output") -> list[FieldInfo]:
    return tool.output_fields(anchor)


def upstream_fields(ctx, tool: Tool, anchor: str | None = None) -> list[FieldInfo]:
    """Fields of what flows into `tool` (from the upstream tool's saved MetaInfo), or [] when unknown."""
    for c in ctx.wf.inputs_of(tool.tool_id):
        if anchor is None or c.dest_anchor == anchor:
            up = ctx.by_id.get(c.origin)
            if up is not None:
                f = up.output_fields(c.origin_anchor) or up.output_fields("Output")
                if f:
                    return f
    return []


# ---------------------------------------------------------------- dispatch

def convert_tool(ctx, tool: Tool, p: ToolPlan, macro_rec: dict | None) -> None:
    short = tool.short
    if short in DROPPED_TOOLS:
        p.status = P.DROPPED
        reason = DROPPED_TOOLS[short]
        if short == "MacroInput":
            _macro_input(ctx, tool, p)
            return
        if short == "MacroOutput":
            _passthrough(ctx, tool, p, "Macro Output: the macro's output is its input (the call site reads it)")
            return
        p.notes.append(reason)
        return
    if short in PASSTHROUGH_TOOLS:
        _passthrough(ctx, tool, p, PASSTHROUGH_TOOLS[short])
        return
    if not tool.plugin and tool.macro:
        _macro_call(ctx, tool, p, macro_rec or {})
        return
    h = HANDLERS.get(short)
    if h is None and short.startswith("LockIn"):
        from . import indb
        indb.convert(ctx, tool, p)
        return
    if h is None:
        raise Stub(f"no converter for plugin {tool.plugin or tool.macro}", unsupported=True)
    h(ctx, tool, p)


def _passthrough(ctx, tool: Tool, p: ToolPlan, why: str) -> None:
    p.status = P.PASSTHROUGH
    p.notes.append(why)
    ins = ctx.wf.inputs_of(tool.tool_id)
    if ins:
        for anchor in _used_anchors(ctx, tool) or ["Output"]:
            ctx.alias[(tool.tool_id, anchor)] = (ins[0].origin, ins[0].origin_anchor)


def _macro_input(ctx, tool: Tool, p: ToolPlan) -> None:
    ins = ctx.wf.inputs_of(tool.tool_id)
    if ins:  # spliced: the call site's input flows through
        _passthrough(ctx, tool, p, "Macro Input of a spliced macro: the caller's input flows through")
        return
    # a macro converted on its own: its Macro Input carries sample data like a Text Input
    ti = tool.config.find("TextInput/Configuration")
    if ti is None:
        raise Stub("Macro Input with no connected input and no sample data")
    sub = Tool(tool.tool_id, "AlteryxBasePluginsGui.TextInput.TextInput", config=ti, annotation=tool.annotation, meta=tool.meta)
    p.notes.append("Macro Input of a macro converted on its own: its saved sample data stands in for the caller's input")
    h_textinput(ctx, sub, p)


def _macro_call(ctx, tool: Tool, p: ToolPlan, rec: dict) -> None:
    stem = re.sub(r"\s+", "", PureWindowsPath(tool.macro).stem.lower())
    if stem == "countrecords":
        up = _one_input(ctx, tool)
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        p.status, p.registry = P.COMPONENT, ["count_records"]
        p.docs.append(YamlDoc("CountRecordsComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "count_column": "Count"}))
        p.notes.append("stock macro CountRecords -> count_records (one row, column Count)")
        return
    if stem == "cleanse":
        from .tools_more import h_cleanse_macro
        h_cleanse_macro(ctx, tool, p)
        return
    if stem == "selectrecords":
        from .tools_more import h_select_records
        h_select_records(ctx, tool, p)
        return
    status = rec.get("status", "")
    raise Stub(rec.get("reason") or f"macro {tool.macro} ({status or 'not resolved'})")


# ---------------------------------------------------------------- inputs

def h_textinput(ctx, tool: Tool, p: ToolPlan) -> None:
    cols = [f.get("name", "") for f in tool.config.findall("Fields/Field")]
    rows = []
    for r in tool.config.findall("Data/r"):
        cells = [c.text if c.text is not None else "" for c in r.findall("c")]
        rows.append(cells + [""] * (len(cols) - len(cells)))
    meta = {f.name: f for f in _fields_meta(tool)}
    types = {}
    for f in tool.config.findall("Fields/Field"):
        t = f.get("type") or (meta[f.get("name")].type if f.get("name") in meta else "")
        if t:
            types[f.get("name")] = t
    from .runtime import pandas_dtype
    dtypes = {}
    for c in cols:
        dt = pandas_dtype(types.get(c, ""))
        if dt:
            dtypes[c] = dt
    name = ctx.asset_name(tool, "Output")
    p.outputs["Output"] = name
    untyped = [c for c in cols if c not in types]
    if untyped:
        p.todos.append(f"no saved type for {', '.join(untyped)}: kept as text (Alteryx infers Text Input types; run the workflow once in Designer to save them, or set dtypes)")
    p.status, p.registry = (P.COMPONENT_TODO if p.todos else P.COMPONENT), ["inline_dataframe"]
    # empty cells: Alteryx's Text Input gives an empty string for a text field and Null for a numeric one (semantics.md)
    rows_out = [[(None if (v == "" and dtypes.get(c, "object") != "object") else v) for v, c in zip(r, cols)] for r in rows]
    attrs = {**_common(ctx, tool, name, p), "columns": cols, "rows": rows_out}
    if dtypes:
        attrs["dtypes"] = dtypes
    p.docs.append(YamlDoc("InlineDataframeComponent", attrs))
    p.notes.append(f"Text Input -> inline_dataframe ({len(rows)} rows); types from {'the saved field types' if types else 'nowhere (all text)'}")


def _file_target(tool: Tool) -> tuple[str, str, dict]:
    el = tool.config.find("File")
    raw = (el.text or "").strip() if el is not None else ""
    fmt = FILE_FORMATS.get(el.get("FileFormat", "") if el is not None else "", "")
    return raw, fmt, (el.attrib if el is not None else {})


def classify_source(raw: str, fmt: str) -> tuple[str, str, str]:
    """(kind, location, detail): kind file:<ext> | db:<driver> | alias | unknown."""
    low = raw.lower()
    if low.startswith("aka:"):
        alias, _, table = raw[4:].partition("|||")
        return "alias", alias, table
    for pre in ("odbc:", "oledb:", "snowbl:", "sfdb:", "ocidb:", "postgres:", "mysql:", "teradata:", "redshift:"):
        if low.startswith(pre):
            conn, _, table = raw[len(pre):].partition("|||")
            return "db:" + pre.rstrip(":"), conn, table
    path = raw.split("|||")[0]
    m = re.search(r"\.([A-Za-z0-9]+)$", path)
    ext = (m.group(1).lower() if m else "") or fmt
    return "file:" + ext, path, (raw.split("|||")[1] if "|||" in raw else "")


def _local_path(raw: str) -> str:
    """A Windows path in the workflow becomes ${ALTERYX_DATA_DIR}/<name>; a relative path stays relative to it."""
    p = raw.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", p) or p.startswith("//"):
        return "${ALTERYX_DATA_DIR}/" + p.split("/")[-1]
    return "${ALTERYX_DATA_DIR}/" + p.lstrip("./")


def h_input(ctx, tool: Tool, p: ToolPlan) -> None:
    raw, fmt, attrs = _file_target(tool)
    kind, loc, detail = classify_source(raw, fmt)
    p.connections.append(raw)
    name = ctx.asset_name(tool, "Output")
    p.outputs["Output"] = name
    limit = attrs.get("RecordLimit", "")
    if kind.startswith("file:"):
        ext = kind[5:]
        path = _local_path(loc)
        ctx.files.append(loc)
        p.env.append("ALTERYX_DATA_DIR")
        if "*" in loc or "?" in loc:
            p.todos.append("wildcard input: Alteryx unions every matching file; the reader reads the pattern")
        if ext in ("csv", "txt", "tsv"):
            fso = tool.config.find("FormatSpecificOptions")
            delim = (fso.findtext("Delimeter") if fso is not None else None) or ","
            header = (fso.findtext("HeaderRow") if fso is not None else "True") or "True"
            field_len = (fso.findtext("FieldLen") if fso is not None else "") or "254"
            fields = [f.name for f in _fields_meta(tool)]
            a = {**_common(ctx, tool, name, p), "file_path": path, "delimiter": "\t" if delim == "\\t" else delim}
            if fields:
                a["dtype"] = {f: "str" for f in fields}
            else:
                p.todos.append("no saved field list: the CSV reader infers types, Alteryx reads every field as text (V_String)")
            if header.strip().lower() == "false":
                p.todos.append("the file has no header row in Alteryx (fields Field_1..n); the reader takes the first row as the header")
            if limit:
                a["nrows"] = int(limit)
            p.notes.append(f"CSV input -> dataframe_from_csv: fields read as text, like Alteryx; Alteryx truncates text to {field_len} characters (the reader does not)")
            p.registry = ["dataframe_from_csv"]
            p.docs.append(YamlDoc("DataframeFromCsvComponent", a))
        elif ext in ("xlsx", "xls", "xlsm"):
            sheet = detail.strip("`$") if detail else 0
            if isinstance(sheet, str) and sheet.lower().startswith("sheet"):
                pass
            a = {**_common(ctx, tool, name, p), "file_path": path, "sheet_name": sheet or 0}
            if limit:
                a["nrows"] = int(limit)
            p.registry = ["dataframe_from_excel"]
            p.docs.append(YamlDoc("DataframeFromExcelComponent", a))
            ctx.deps.add("openpyxl")
            p.notes.append("Excel input -> dataframe_from_excel; pandas infers types (Alteryx reads the cell types too, but dates and mixed columns can differ)")
            if detail and "select " in detail.lower():
                p.todos.append(f"Excel input with a query ({detail!r}): only the sheet is read")
        elif ext == "yxdb":
            a = {**_common(ctx, tool, name, p), "file_path": path}
            if limit:
                a["nrows"] = int(limit)
            p.registry = ["dataframe_from_yxdb"]
            p.docs.append(YamlDoc("DataframeFromYxdbComponent", a))
            ctx.deps.add("import-yxdb")  # the reader dataframe_from_yxdb prefers (its error message names it)
            p.notes.append("yxdb input -> dataframe_from_yxdb (reads Alteryx's own format)")
        elif ext == "parquet":
            p.registry = ["file_ingestion"]
            p.docs.append(YamlDoc("FileIngestionComponent", {**_common(ctx, tool, name, p), "file_path": path, "format": "parquet"}))
        elif ext in ("json",):
            p.registry = ["file_ingestion"]
            p.docs.append(YamlDoc("FileIngestionComponent", {**_common(ctx, tool, name, p), "file_path": path, "format": "json"}))
            p.todos.append("JSON input: Alteryx yields JSON_Name/JSON_ValueString rows; file_ingestion yields a table")
        else:
            raise Stub(f"input file format {ext or '(unknown)'} for {raw!r}")
        p.status = P.COMPONENT_TODO if p.todos else P.COMPONENT
        return
    # databases
    env = "ALTERYX_CONN_" + slug(loc, 30).upper()
    p.env.append(env)
    table_or_query = detail.strip()
    if not table_or_query:
        raise Stub(f"database input {raw!r} names no table or query")
    query = table_or_query if re.match(r"(?is)^\s*(select|with)\b", table_or_query) else f"SELECT * FROM {table_or_query}"
    p.registry = ["dataframe_from_sql"]
    p.docs.append(YamlDoc("DataframeFromSqlComponent", {**_common(ctx, tool, name, p), "query": query, "database_url_env_var": env}))
    p.todos.append(f"set {env} to a SQLAlchemy URL for {'alias ' if kind == 'alias' else ''}{loc!r} (the workflow's {'alias' if kind == 'alias' else kind[3:].upper() + ' connection'}; secrets are not copied)")
    p.notes.append(f"database input ({kind}) -> dataframe_from_sql; the query runs unchanged in the target database")
    p.status = P.COMPONENT_TODO
    ctx.deps.add("sqlalchemy")


def h_output(ctx, tool: Tool, p: ToolPlan) -> None:
    raw, fmt, attrs = _file_target(tool)
    kind, loc, detail = classify_source(raw, fmt)
    p.connections.append(raw)
    up = _one_input(ctx, tool)
    name = ctx.asset_name(tool, "Output")
    p.outputs["Output"] = name
    disabled = tool.text("Disable").strip().lower() == "true"
    if disabled:
        p.todos.append("output disabled in Alteryx (Disable=True): the asset still writes when materialized")
    opt = (tool.text("FormatSpecificOptions/OutputOption") or "").strip()
    if kind.startswith("file:"):
        ext = kind[5:]
        path = _local_path(loc)
        p.env.append("ALTERYX_OUTPUT_DIR" if False else "ALTERYX_DATA_DIR")
        if ext in ("csv", "txt"):
            fso = tool.config.find("FormatSpecificOptions")
            delim = (fso.findtext("Delimeter") if fso is not None else None) or ","
            a = {**_common(ctx, tool, name, p), "upstream_asset_key": up, "file_path": path, "delimiter": "\t" if delim == "\\t" else delim}
            p.registry = ["dataframe_to_csv"]
            p.docs.append(YamlDoc("DataframeToCsvComponent", a))
            p.notes.append("CSV output -> dataframe_to_csv; number and date formatting is pandas' (Alteryx writes e.g. 1.5 and 2020-01-31 the same way, but floats like 0.1+0.2 and bools differ)")
        elif ext in ("xlsx", "xls", "xlsm"):
            sheet = (detail or "Sheet1").strip("`$") or "Sheet1"
            p.registry = ["dataframe_to_excel"]
            p.docs.append(YamlDoc("DataframeToExcelComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "file_path": re.sub(r"\.xls$", ".xlsx", path), "sheet_name": sheet}))
            ctx.deps.add("openpyxl")
            if opt and opt.lower() not in ("overwrite", "overwritefile", "overwritesheet"):
                p.todos.append(f"Excel output option {opt!r}: the component overwrites the file")
        elif ext == "yxdb":
            pq = re.sub(r"\.yxdb$", ".parquet", path, flags=re.I)
            p.registry = ["dataframe_to_parquet"]
            p.docs.append(YamlDoc("DataframeToParquetComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "file_path": pq}))
            p.todos.append(f"yxdb output written as Parquet ({pq}): no registry component writes .yxdb; readers of the .yxdb must move to the Parquet file")
            ctx.deps.add("pyarrow")
        elif ext == "parquet":
            p.registry = ["dataframe_to_parquet"]
            p.docs.append(YamlDoc("DataframeToParquetComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "file_path": path}))
            ctx.deps.add("pyarrow")
        else:
            raise Stub(f"output file format {ext or '(unknown)'} for {raw!r}")
        if tool.flag("MultiFile"):
            p.todos.append("Alteryx writes one file per value of a field (MultiFile); the component writes one file")
        p.status = P.COMPONENT_TODO if p.todos else P.COMPONENT
        return
    env = "ALTERYX_CONN_" + slug(loc, 30).upper()
    p.env.append(env)
    table = detail.strip()
    if not table:
        raise Stub(f"database output {raw!r} names no table")
    mode = {"overwrite": "replace", "droptable": "replace", "overwritetable": "replace", "append": "append", "appendexisting": "append",
            "create": "fail", "createnew": "fail", "deletedataappend": "truncate", "update": "update", "updateinsert": "upsert"}
    key = re.sub(r"[^a-z]", "", opt.lower())
    if_exists = mode.get(key, "")
    a = {**_common(ctx, tool, name, p), "upstream_asset_key": up, "table": table, "database_url_env_var": env}
    if if_exists in ("replace", "append", "fail"):
        a["if_exists"] = if_exists
    elif if_exists in ("update", "upsert"):
        a["operation"] = if_exists
        a["key_columns"] = "auto"
        p.todos.append(f"Output option {opt!r}: key columns are taken from the table's primary key ('auto'); check them")
    elif if_exists == "truncate":
        a["if_exists"] = "append"
        p.todos.append("'Delete Data & Append': the component appends without deleting first; add a truncate step or use a replace")
    else:
        a["if_exists"] = "append"
        p.todos.append(f"output option {opt or '(not saved)'}: appending; check the intended table behaviour")
    p.registry = ["dataframe_to_table"]
    p.docs.append(YamlDoc("DataframeToTableComponent", a))
    p.todos.append(f"set {env} to a SQLAlchemy URL for {loc!r} (secrets are not copied)")
    p.status = P.COMPONENT_TODO
    ctx.deps.add("sqlalchemy")


# ---------------------------------------------------------------- the rest of the handlers live in tools_more.py

from .tools_more import HANDLERS_MORE  # noqa: E402

HANDLERS = {
    "TextInput": h_textinput,
    "DbFileInput": h_input,
    "DbFileOutput": h_output,
    **HANDLERS_MORE,
}
