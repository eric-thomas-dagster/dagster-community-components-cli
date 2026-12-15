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
from . import registry_version as RV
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
# Interface tools and Actions: their connections into a tool are wiring (they set values), never records
INTERFACE_TOOLS = {k for k, v in DROPPED_TOOLS.items() if v == "interface tool"} | {"Action", "ControlParam"}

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


def _ins_code(ins: list[str]) -> tuple[str, list[str], str]:
    """AssetIn entries, function arguments and a body prelude. Dagster cannot resolve two inputs with one key (a self-join, or one
    asset wired to two macro inputs), so a repeated upstream gets one AssetIn and the later parameter is a copy of it."""
    first: dict[str, int] = {}
    entries, args, prelude = [], ["context: dg.AssetExecutionContext"], []
    for i, a in enumerate(ins):
        if a in first:
            prelude.append(f"in{i} = in{first[a]}.copy()")
            continue
        first[a] = i
        entries.append(f'"in{i}": dg.AssetIn(key={a!r})')
        args.append(f"in{i}: pd.DataFrame")
    return ", ".join(entries), args, "".join(x + "\n" for x in prelude)


def _py_asset(ctx, tool: Tool, name: str, ins: list[str], params: list[str], body: str, anchor: str = "Output", kinds=("pandas",)) -> str:
    insd, args, prelude = _ins_code(ins)
    desc = _desc(tool, f"Output anchor {anchor}." if anchor not in ("Output",) else "")
    if getattr(ctx, "macro_mode", False):  # a step of a batch/iterative macro: a plain function (macros.py)
        fn = _ident(name)
        ctx.macro_steps.append((fn, list(ins), {name: None}))
        return f"def {fn}({', '.join(['context'] + [f'in{i}' for i in range(len(ins))])}):\n" + textwrap.indent(body.strip("\n"), "    ") + "\n"
    body = textwrap.indent(prelude + body.strip("\n"), "    ")
    return (f"@dg.asset(\n    name={name!r},\n    group_name={ctx.wslug!r},\n    ins={{{insd}}},\n    kinds={set(kinds)!r},\n"
            f"    description={desc!r},\n)\ndef {_ident(name)}({', '.join(args)}) -> pd.DataFrame:\n{body}\n")


def _py_multi(ctx, tool: Tool, names: dict[str, str], ins: list[str], body: str) -> str:
    """A multi_asset with one output per Alteryx anchor; body must return a dict anchor -> frame."""
    insd, args, prelude = _ins_code(ins)
    outs = ", ".join(f'{_ident(n)!r}: dg.AssetOut(key={n!r}, group_name={ctx.wslug!r}, kinds={{"pandas"}}, is_required=False)' for n in names.values())
    fn = _ident(list(names.values())[0]) + "_multi"
    if getattr(ctx, "macro_mode", False):
        ctx.macro_steps.append((fn, list(ins), {n: a for a, n in names.items()}))
        return f"def {fn}({', '.join(['context'] + [f'in{i}' for i in range(len(ins))])}):\n" + textwrap.indent(body.strip("\n") + "\nreturn res", "    ") + "\n"
    yields = "\n".join(f"if {a!r} in res and context.op_execution_context.selected_output_names and {_ident(n)!r} in context.op_execution_context.selected_output_names:\n    yield dg.Output(res[{a!r}], output_name={_ident(n)!r}, metadata={{'dagster/row_count': len(res[{a!r}])}})"
                       for a, n in names.items())
    body = textwrap.indent(prelude + body.strip("\n") + "\n" + yields, "    ")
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


_WS_ESC = {" ": "\\x20", "\t": "\\t", "\n": "\\n", "\r": "\\r"}
_STR_LIT = re.compile(r"(?s)^([A-Za-z]*)(['\"])(.*)\2$")


def _ws_safe(code: str) -> str:
    """The registry filter, formula and multi_row_formula collapse every whitespace run in the expression before eval
    (`" ".join(expr.split())`), inside string literals too: StartsWith([F], '  `') became a test for ' `'. A run of two or
    more whitespace characters, or a tab or newline, inside a string literal is written with escapes (\\x20, \\t, \\n),
    which survive the collapse and mean the same string."""
    import io
    import tokenize
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return code
    offs = [0]
    for ln in code.splitlines(keepends=True):
        offs.append(offs[-1] + len(ln))
    out, last = [], 0
    for t in toks:
        if t.type != tokenize.STRING or not re.search(r"\s\s|[\t\n\r]", t.string):
            continue
        m = _STR_LIT.match(t.string)
        if not m or "r" in m.group(1).lower() or m.group(3).startswith(m.group(2) * 2):
            continue  # raw and triple-quoted literals are left as they are
        a = offs[t.start[0] - 1] + t.start[1]
        b = offs[t.end[0] - 1] + t.end[1]
        body = re.sub(r"\s{2,}|[\t\n\r]", lambda w: "".join(_WS_ESC.get(c, "\\x%02x" % ord(c)) for c in w.group(0)), m.group(3))
        out.append(code[last:a] + m.group(1) + m.group(2) + body + m.group(2))
        last = b
    return "".join(out) + code[last:] if out else code


def _wrap(ctx, kind: str, code: str, extra: str = "") -> str:
    """Expression string for the registry formula/filter: evaluated through alteryx_rt so an error fails the run (not NaN).
    Whitespace runs inside string literals are escaped (_ws_safe): the registry collapses them before eval."""
    return f'__import__("{ctx.pkg}.alteryx_rt", fromlist=["_"]).{kind}(df, lambda df, rt: {_ws_safe(code)}{_ws_safe(extra) if extra else extra})'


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
    ins = ctx.data_connections(tool)
    ins = [c for c in ins if not ctx.is_inactive(c)] or ins
    if ins:
        for anchor in _used_anchors(ctx, tool) or ["Output"]:
            ctx.alias[(tool.tool_id, anchor)] = (ins[0].origin, ins[0].origin_anchor)


def _macro_input(ctx, tool: Tool, p: ToolPlan) -> None:
    ins = ctx.wf.inputs_of(tool.tool_id)
    if getattr(ctx, "macro_mode", False) and not ins:  # a batch/iterative macro's input: the caller hands it in
        p.outputs["Output"] = ctx.asset_name(tool, "Output")
        p.status = P.PASSTHROUGH
        p.notes.append("Macro Input: the frame the calling asset hands to the macro")
        return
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
    if stem in ("countrecords", "cleanse", "selectrecords", "crew_ensurefields"):
        _stock_macro(ctx, tool, p, stem)
        # the call's output anchor is named after the macro's Macro Output tool (Output9, Output26 ...)
        for a in _used_anchors(ctx, tool):
            if a not in p.outputs and "Output" in p.outputs:
                p.outputs[a] = p.outputs["Output"]
        return
    status = rec.get("status", "")
    if status in ("batch", "iterative") and rec.get("_macro"):
        _batch_or_iterative(ctx, tool, p, rec, status)
        return
    raise Stub(rec.get("reason") or f"macro {tool.macro} ({status or 'not resolved'})")


def _batch_or_iterative(ctx, tool: Tool, p: ToolPlan, rec: dict, kind: str) -> None:
    """Batch / iterative macro call -> a Python asset running the macro's converted body (macros.py) per control record
    or per iteration."""
    from . import macros as M
    path, root, m = rec["_macro"]
    try:
        src, info = M.convert_macro(tool, path, root, m, kind, ctx.pkg, ctx.wslug, ctx.search_dirs)
    except M.MacroError as e:
        raise Stub(f"{kind} macro {path.name}: {e}")
    modname = "macro_" + slug(tool.tool_id.replace(".", "_")) + "_" + slug(path.stem, 24)
    ctx.extra_files[modname + ".py"] = src
    ctx.extra_files.update(info["extra_files"])
    ctx.deps |= info["deps"]
    p.env.extend(e for e in info["env"] if e not in p.env)
    conns = ctx.inputs(tool)
    in_names, ins = [], []
    control_asset = None
    for c, a in conns:
        if a is None:
            raise Stub("an input comes from a tool that produces no asset")
        if kind == "batch" and c.dest_anchor == "Control":
            control_asset = a
            continue
        in_names.append(c.dest_anchor)
        ins.append(a)
    outs = info["outputs"]
    anchors = _used_anchors(ctx, tool) or outs[:1]
    names = {a: ctx.asset_name(tool, a) for a in anchors}
    p.outputs.update(names)
    frames = "{" + ", ".join(f"{n!r}: in{i}" for i, n in enumerate(in_names)) + "}"
    imp = f"from .{modname} import build"
    if kind == "batch":
        if control_asset is None:
            raise Stub("batch macro with nothing connected to its Control input")
        vals = {v.get("name", ""): (v.text or "") for v in tool.config.findall("Value")}
        mapping = dict(ln.split("=", 1) for ln in vals.get("ControlParams", "").splitlines() if "=" in ln)
        fields = [mapping.get(cp, "") for cp in info["control_params"]]
        if not all(fields):
            raise Stub(f"control parameters without a control field: {[cp for cp, f in zip(info['control_params'], fields) if not f]}")
        group = [ln.split("=", 1) for ln in vals.get("BatchMacroGroupBy", "").splitlines() if "=" in ln]
        mode = root.findtext("Properties/RuntimeProperties/BatchMacro/OutputMode") or "AllSame"
        saved = {a: [f.name for f in tool.output_fields(a)] for a in names if tool.output_fields(a)}
        ins_all = ins + [control_asset]
        body = (f"{imp}\nres = rt.run_batch_macro(build, {frames}, in{len(ins)}, {fields!r}, group_by={group!r}, "
                f"output_mode={mode!r}, outputs={list(names)!r}, context=context, saved_fields={saved!r})")
        what = (f"once per record of the Control input (control fields {', '.join(fields)} fill the macro's control parameters)"
                + (f", each batch reading only the input records whose {', '.join(d for _, d in group)} match" if group else ", each batch reading every input record"))
    else:
        it = root.find("Properties/RuntimeProperties/IterativeMacro")
        it_in, it_out = it.findtext("Input") or "Input", it.findtext("Output") or "Iteration"
        lim = int((it.find("IterationLimit").get("value") if it.find("IterationLimit") is not None else "100") or 100)
        beh = it.findtext("LimitBehavior") or "Warn"
        mode = it.findtext("OutputMode") or "AutoByName"
        saved = {a: [f.name for f in tool.output_fields(a)] for a in names if tool.output_fields(a)}
        ins_all = ins
        body = (f"{imp}\nres = rt.run_iterative_macro(build, {frames}, {it_in!r}, {it_out!r}, limit={lim}, limit_behavior={beh!r}, "
                f"output_mode={mode!r}, outputs={list(names)!r}, context=context, saved_fields={saved!r})")
        what = f"until no record reaches its {it_out} output (at most {lim} iterations; at the limit: {beh})"
    if len(names) == 1:
        a0 = next(iter(names))
        p.python.append(PyAsset(names[a0], _py_asset(ctx, tool, names[a0], ins_all, [], body + f"\nreturn res[{a0!r}]", anchor=a0)))
    else:
        p.python.append(PyAsset(next(iter(names.values())), _py_multi(ctx, tool, names, ins_all, body)))
    p.python_reason = "a batch or iterative macro reruns its tools per control record / iteration; Dagster assets run once, so the macro body runs inside one asset"
    p.status = P.PYTHON
    p.notes.append(f"{kind} macro {path.name} -> {modname}.py (every macro tool as a function; registry components written as the equivalent pandas code) run {what}; outputs unioned by name ({mode})")
    if info["applied"]:
        p.notes.append("interface values applied: " + ", ".join(info["applied"]))
    for mp in info["mctx"].plans.values():
        for t in mp.todos:
            p.todos.append(f"in the macro, {mp.tool} ({mp.tool_id}): {t}")


def _stock_macro(ctx, tool: Tool, p: ToolPlan, stem: str) -> None:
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
    if stem == "crew_ensurefields":
        vals = {v.get("name", ""): (v.text or "") for v in tool.config.findall("Value")}
        fields = [f.strip() for f in re.split(r"[\n;]", vals.get("Fields", "")) if f.strip()]
        if not fields:
            raise Stub("CReW Ensure Fields with no fields saved")
        ftype = vals.get("FieldType") or None
        from .tools_more import _single
        _single(ctx, tool, p, f"return rt.ensure_fields(in0, {fields!r}, {ftype!r})",
                "no registry component adds missing fields",
                notes=[f"CReW Ensure Fields macro -> rt.ensure_fields: adds {', '.join(fields)} as Null ({ftype or 'text'}) when missing; field list split on new lines and ';' (the macro's own format is not documented)"])
        return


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
    inferred = {}
    for j, c in enumerate(cols):
        if c in types:
            continue
        vals = [r[j] for r in rows if j < len(r) and r[j].strip() != ""]
        if any(re.fullmatch(r"[+-]?0\d+(\.\d*)?", v.strip()) for v in vals):
            continue  # a leading zero keeps the field text: WC046's saved answer reads 0990930 as text (Left gives "0")
        if vals and all(re.fullmatch(r"[+-]?\d{1,18}", v.strip()) for v in vals):
            dtypes[c], inferred[c] = "Int64", "Int64"
        elif vals and all(re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", v.strip()) for v in vals):
            dtypes[c], inferred[c] = "float64", "Double"
    if untyped:
        p.notes.append("no saved type for " + ", ".join(untyped) + ": types inferred from the values as Alteryx's Text Input does when it runs ("
                       + (", ".join(f"{c} {t}" for c, t in inferred.items()) or "all text") + "; other fields text; the original engine's T/F to Bool is not applied)")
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


KNOWN_FILE_EXTS = {"csv", "txt", "tsv", "xlsx", "xls", "xlsm", "yxdb", "parquet", "json", "shp", "zip", "avro", "xml", "sav", "dbf"}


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
    if fmt and ext not in KNOWN_FILE_EXTS:
        ext = fmt  # the saved FileFormat decides for an extension the converter does not know (a .sql file read as delimited text)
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
            if ext not in ("csv", "txt", "tsv"):
                p.todos.append("wildcard input: Alteryx unions every matching file; this reader reads one file")
            else:
                p.notes.append("wildcard input: dataframe_from_csv concatenates every matching file, as Alteryx unions them (file order: the file system's)")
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
            no_header = header.strip().lower() == "false"
            default_names = [f"Field_{i + 1}" for i in range(len(fields))]
            if RV.has(RV.REGISTRY_NEXT) and (delim in ("\\0", "") or (no_header and fields and fields == default_names)) and not limit:
                # dataframe_from_csv has_header / read_mode lines (registry 0.10.234): Field_1..n names, text, "" kept
                a = {**_common(ctx, tool, name, p), "file_path": path, "keep_default_na": False}
                if delim in ("\\0", ""):
                    a["read_mode"] = "lines"
                    if no_header:
                        a["has_header"] = False
                        a["line_column_name"] = fields[0] if len(fields) == 1 else "Field_1"
                else:
                    a["has_header"] = False
                    a["delimiter"] = "\t" if delim == "\\t" else delim
                    a["dtype"] = {f: "str" for f in fields}
                p.registry = ["dataframe_from_csv"]
                p.docs.append(YamlDoc("DataframeFromCsvComponent", a))
                p.notes.append("CSV input " + ("read one line per record" if delim in ("\\0", "") else "without a header row") + " -> dataframe_from_csv "
                               + ("(read_mode lines)" if delim in ("\\0", "") else "(has_header false: Field_1..n, all text)") + f"; Alteryx truncates text to {field_len} characters (the reader does not)")
                p.status = P.COMPONENT_TODO if p.todos else P.COMPONENT
                return
            if no_header:
                # dataframe_from_csv has no header option: read in the runtime with Alteryx's Field_1..n names
                p.python.append(PyAsset(name, _py_asset(ctx, tool, name, [], [],
                    f"return rt.read_delimited({path!r}, {chr(9) if delim == chr(92) + 't' else delim!r}, header=False, nrows={int(limit) if limit else None!r}, fields={fields!r}, field_len={int(field_len) if field_len.isdigit() else None!r})")))
                p.python_reason = "dataframe_from_csv has no option for a file without a header row"
                p.notes.append("CSV input without a header row -> rt.read_delimited: fields named as Alteryx saved them (Field_1..n by default), all text")
                p.status = P.PYTHON
                return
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
        elif ext == "shp":
            from .tools_spatial import convert_spatial_input
            convert_spatial_input(ctx, tool, p, loc)
            return
        else:
            raise Stub(f"input file format {ext or '(unknown)'} for {raw!r}")
        ofn = attrs.get("OutputFileName", "")
        if ofn and ofn.lower() not in ("none", "false") and p.docs:
            # "Output File Name as Field": the reader's asset becomes an inner step, a Python step adds FileName
            read = ctx.asset_name(tool, "Read")
            p.docs[-1].attributes["asset_name"] = read
            p.python.append(PyAsset(name, _py_asset(ctx, tool, name, [read], [], f"return rt.add_file_name(in0, {path!r}, {ofn!r})")))
            p.notes.append(f"'Output File Name as Field' ({ofn}) -> rt.add_file_name adds the FileName field after the reader")
            p.status = P.PYTHON_TODO if p.todos else P.PYTHON
            return
        p.status = P.COMPONENT_TODO if p.todos else P.COMPONENT
        return
    # databases
    env = P.conn_env_name(loc)
    p.env.append(env)
    table_or_query = detail.strip()
    if not table_or_query:
        raise Stub(f"database input {raw!r} names no table or query")
    query = table_or_query if re.match(r"(?is)^\s*(select|with)\b", table_or_query) else f"SELECT * FROM {table_or_query}"
    p.registry = ["dataframe_from_sql"]
    p.docs.append(YamlDoc("DataframeFromSqlComponent", {**_common(ctx, tool, name, p), "query": query, "database_url_env_var": env}))
    p.setup.append(f"set {env} to a SQLAlchemy URL for {'alias ' if kind == 'alias' else ''}{loc!r} (the workflow's {'alias' if kind == 'alias' else kind[3:].upper() + ' connection'}; secrets are not copied)")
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
            hdr = ((fso.findtext("HeaderRow") if fso is not None else None) or "True").strip().lower() != "false"
            if RV.has(RV.REGISTRY_NEXT) and (not hdr or delim in ("\\0", "")) and not tool.flag("MultiFile"):
                bom = ((fso.findtext("WriteBOM") if fso is not None else None) or "False").strip().lower() == "true"
                crlf = ((fso.findtext("LineEndStyle") if fso is not None else None) or "CRLF").strip().upper() != "LF"
                fq = ((fso.findtext("ForceQuotes") if fso is not None else None) or "Never").strip().lower() == "always"
                flat = delim in ("\\0", "")
                if not fq and (not flat or len(upstream_fields(ctx, tool)) == 1):
                    # dataframe_to_csv header / line_terminator / empty delimiter (registry 0.10.234)
                    a = {**_common(ctx, tool, name, p), "upstream_asset_key": up, "file_path": path, "header": hdr,
                         "delimiter": "" if flat else ("\t" if delim == "\\t" else delim), "line_terminator": "\r\n" if crlf else "\n"}
                    if bom:
                        a["encoding"] = "utf-8-sig"
                    p.registry = ["dataframe_to_csv"]
                    p.docs.append(YamlDoc("DataframeToCsvComponent", a))
                    p.notes.append("CSV output" + (" without a header row" if not hdr else "") + (" with no delimiter (one field per line)" if flat else "")
                                   + " -> dataframe_to_csv (line ends and BOM as saved; numbers as pandas writes them)")
                    p.status = P.COMPONENT
                    return
            if not hdr or delim in ("\\0", ""):
                bom = ((fso.findtext("WriteBOM") if fso is not None else None) or "False").strip().lower() == "true"
                crlf = ((fso.findtext("LineEndStyle") if fso is not None else None) or "CRLF").strip().upper() != "LF"
                fq = ((fso.findtext("ForceQuotes") if fso is not None else None) or "Never").strip().lower() == "always"
                d = chr(9) if delim == chr(92) + "t" else delim
                p.python.append(PyAsset(name, _py_asset(ctx, tool, name, [up], [],
                    f"rt.write_delimited(in0, {path!r}, {d!r}, header={hdr!r}, bom={bom!r}, crlf={crlf!r}, force_quotes={fq!r})\nreturn in0")))
                p.python_reason = "dataframe_to_csv has no header-row or line-end option" + (" and no 'no delimiter' mode" if delim in ("\\0", "") else "")
                p.notes.append("CSV output " + ("without a header row" if not hdr else "") + (" with no delimiter (one field per line)" if delim in ("\\0", "") else "")
                               + " -> rt.write_delimited (BOM, line ends and quoting as saved)")
                p.status = P.PYTHON
                return
            a = {**_common(ctx, tool, name, p), "upstream_asset_key": up, "file_path": path, "delimiter": "\t" if delim == "\\t" else delim}
            p.registry = ["dataframe_to_csv"]
            p.docs.append(YamlDoc("DataframeToCsvComponent", a))
            p.notes.append("CSV output -> dataframe_to_csv; number and date formatting is pandas' (Alteryx writes e.g. 1.5 and 2020-01-31 the same way, but floats like 0.1+0.2 and bools differ)")
        elif ext in ("xlsx", "xls", "xlsm"):
            sheet = (detail or "Sheet1").strip("`$") or "Sheet1"
            p.registry = ["dataframe_to_excel"]
            p.docs.append(YamlDoc("DataframeToExcelComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "file_path": re.sub(r"\.xls$", ".xlsx", path), "sheet_name": sheet}))
            ctx.deps.add("openpyxl")
            if opt and opt.lower() not in ("overwrite", "overwritefile", "overwritesheet", "removefile"):
                p.todos.append(f"Excel output option {opt!r}: the component overwrites the file")
        elif ext == "yxdb":
            pq = re.sub(r"\.yxdb$", ".parquet", path, flags=re.I)
            p.registry = ["dataframe_to_parquet"]
            p.docs.append(YamlDoc("DataframeToParquetComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "file_path": pq}))
            p.notes.append(f"yxdb output written as Parquet ({pq}): no registry component (or maintained Python library) writes .yxdb. "
                           "Inputs converted in the same run that read this .yxdb are switched to the Parquet file; readers outside Dagster must change")
            ctx.yxdb_outputs.append(loc)
            ctx.deps.add("pyarrow")
        elif ext == "parquet":
            p.registry = ["dataframe_to_parquet"]
            p.docs.append(YamlDoc("DataframeToParquetComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "file_path": path}))
            ctx.deps.add("pyarrow")
        else:
            raise Stub(f"output file format {ext or '(unknown)'} for {raw!r}")
        if tool.flag("MultiFile"):
            field = tool.text("MultiFileField")
            mode = tool.text("MultiFileType") or "Path"
            if not field:
                raise Stub("Output Data takes the file name from a field, but the field is not saved")
            reg_mode = {"ChangeFileName": "replace_name", "AppendSuffix": "suffix", "PrependPrefix": "prefix"}.get(mode)
            if RV.has(RV.REGISTRY_NEXT) and reg_mode and p.docs:
                # file writers' file_name_from_field (registry 0.10.234). Mode Path stays in the runtime: its values are
                # Alteryx machine paths that rt.write_multifile maps under ALTERYX_DATA_DIR.
                p.todos = [t for t in p.todos if "overwrites the file" not in t]
                p.docs[-1].attributes.update({"file_name_from_field": field, "file_name_mode": reg_mode, "keep_file_name_field": tool.flag("KeepField")})
                p.notes.append(f"Output Data with file names from the field {field!r} ({mode}) -> {p.registry[0]} file_name_from_field: one file per value"
                               + ("" if mode == "ChangeFileName" else "; how Alteryx joins the value to the saved name is not documented (no separator is added)"))
                if mode != "ChangeFileName":
                    p.todos.append(f"file name mode {mode}: check the file names against an Alteryx run")
                p.status = P.COMPONENT_TODO if p.todos else P.COMPONENT
                return
            fso = tool.config.find("FormatSpecificOptions")
            delim = (fso.findtext("Delimeter") if fso is not None else None) or ","
            sheet = (detail or "Sheet1").strip("`$") or "Sheet1"
            p.docs, p.registry, p.todos = [], [], [t for t in p.todos if "overwrites the file" not in t]
            p.python.append(PyAsset(name, _py_asset(ctx, tool, name, [up], [],
                f"return rt.write_multifile(in0, {path!r}.replace('${{ALTERYX_DATA_DIR}}', __import__('os').environ.get('ALTERYX_DATA_DIR', '.')), "
                f"{field!r}, mode={mode!r}, keep_field={tool.flag('KeepField')!r}, fmt={ext!r}, sheet={sheet!r}, delimiter={chr(9) if delim == chr(92) + 't' else delim!r})")))
            p.python_reason = "the registry file writers write one file; Alteryx writes one file per value of a field"
            p.notes.append(f"Output Data with file names from the field {field!r} ({mode}) -> rt.write_multifile: one file per value"
                           + ("" if mode in ("Path", "ChangeFileName") else "; how Alteryx joins the value to the saved name is not documented (no separator is added)"))
            if mode not in ("Path", "ChangeFileName"):
                p.todos.append(f"file name mode {mode}: check the file names against an Alteryx run")
            p.status = P.PYTHON_TODO if p.todos else P.PYTHON
            return
        p.status = P.COMPONENT_TODO if p.todos else P.COMPONENT
        return
    env = P.conn_env_name(loc)
    p.env.append(env)
    table = detail.strip()
    if not table:
        raise Stub(f"database output {raw!r} names no table")
    mode = {"overwrite": "replace", "droptable": "replace", "overwritetable": "replace", "append": "append", "appendexisting": "append",
            "create": "fail", "createnew": "fail", "deletedataappend": "truncate", "update": "update", "updateinsert": "upsert",
            "upsert": "upsert", "updateinsertifnew": "upsert", "updatewarnonupdatefailure": "update", "updateerroronupdatefailure": "update"}
    key = re.sub(r"[^a-z]", "", opt.lower())
    if_exists = mode.get(key, "")
    a = {**_common(ctx, tool, name, p), "upstream_asset_key": up, "table": table, "database_url_env_var": env}
    if if_exists in ("replace", "append", "fail"):
        a["if_exists"] = if_exists
    elif if_exists in ("update", "upsert"):
        a["operation"] = if_exists
        a["key_columns"] = "auto"
        p.notes.append(f"Output option {opt!r} -> operation {if_exists} keyed on the table's primary key (key_columns: auto), as Alteryx's update modes require a primary key")
    elif if_exists == "truncate":
        a["if_exists"] = "append"
        p.todos.append("'Delete Data & Append': the component appends without deleting first; add a truncate step or use a replace")
    else:
        a["if_exists"] = "append"
        p.todos.append(f"output option {opt or '(not saved)'}: appending; check the intended table behaviour")
    p.registry = ["dataframe_to_table"]
    p.docs.append(YamlDoc("DataframeToTableComponent", a))
    p.setup.append(f"set {env} to a SQLAlchemy URL for {loc!r} (secrets are not copied)")
    p.status = P.COMPONENT_TODO
    ctx.deps.add("sqlalchemy")


# ---------------------------------------------------------------- the rest of the handlers live in tools_more.py

from .tools_more import HANDLERS_MORE  # noqa: E402
from .tools_report import HANDLERS_REPORT  # noqa: E402
from .tools_spatial import HANDLERS_SPATIAL  # noqa: E402

HANDLERS = {
    "TextInput": h_textinput,
    "DbFileInput": h_input,
    "DbFileOutput": h_output,
    **HANDLERS_MORE,
    **HANDLERS_REPORT,
    **HANDLERS_SPATIAL,
}
