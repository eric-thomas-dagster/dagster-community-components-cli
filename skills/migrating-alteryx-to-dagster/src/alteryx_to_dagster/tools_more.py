"""Converters for the preparation, join, transform, parse and developer tools.

Each converter either fills a registry component document (status component*), writes a Python asset that calls the
generated `alteryx_rt` (status python*, with python_reason saying which registry gap forced it), or raises Stub. The
component/Python choice for each tool rests on reference/registry-audit.md: what the 0.10.231 component (0.10.232 changes noted there) actually does
with order, nulls, case and errors, read from its source.
"""

import json
import re

from . import formula as F
from . import plan as P
from . import registry_version as RV
from .model import FieldInfo, Tool, slug
from .plan import PyAsset, ToolPlan, YamlDoc
from .tools import (Stub, _anchors, _common, _desc, _formula_expr, _one_input, _py_asset, _py_multi, _used_anchors,
                    _wrap, upstream_fields)

NUMERIC_TYPES = {"Byte", "Int16", "Int32", "Int64", "Float", "Double", "FixedDecimal"}
TEXT_TYPES = {"String", "V_String", "WString", "V_WString"}


# ---------------------------------------------------------------- shared helpers


def _names(tool, path: str) -> list[str]:
    """Field names listed under a config path; tools save them as field= or name= (Sample uses name=)."""
    return [n for n in ((e.get("field") or e.get("name") or (e.text or "").strip()) for e in tool.config.findall(path)) if n]

def _select_spec(el) -> list[dict]:
    """A <SelectFields> grid as rt.apply_select entries."""
    out = []
    if el is None:
        return out
    for f in el.findall(".//SelectField"):
        d = {"field": f.get("field", ""), "selected": f.get("selected", "True").lower() == "true"}
        if f.get("rename") and f.get("rename") != f.get("field"):
            d["rename"] = f.get("rename")
        if f.get("type"):
            d["type"] = f.get("type")
            if f.get("size"):
                d["size"] = f.get("size")
            if f.get("scale"):
                d["scale"] = f.get("scale")
        if f.get("input"):
            d["input"] = f.get("input")
        out.append(d)
    return out


def _single(ctx, tool: Tool, p: ToolPlan, body: str, reason: str, ins: list[str] | None = None, todo: bool = False, notes=()) -> None:
    """One Python asset on the tool's (single) output."""
    ins = ins if ins is not None else [_one_input(ctx, tool)]
    name = ctx.asset_name(tool, "Output")
    p.outputs["Output"] = name
    p.python.append(PyAsset(name, _py_asset(ctx, tool, name, ins, [], body)))
    p.status = P.PYTHON_TODO if (todo or p.todos) else P.PYTHON
    p.python_reason = reason
    p.notes.extend(notes)


def _field_type(ctx, tool: Tool, field: str, anchor: str | None = None) -> str:
    for f in upstream_fields(ctx, tool, anchor):
        if f.name.lower() == field.lower():
            return f.type
    return ""


def _spelling_unsure(ctx, tool: Tool, names: list[str]) -> bool:
    """No field list saved before this tool, and the workflow spells one of these names in more than one way."""
    if upstream_fields(ctx, tool):
        return False
    if not hasattr(ctx, "_spellings"):
        ctx._spellings = {}
        for t in ctx.wf.tools:
            for e in t.config.iter() if t.config is not None else ():
                for n in (e.get("field"), e.get("name"), e.get("rename")):
                    if n:
                        ctx._spellings.setdefault(n.lower(), set()).add(n)
    return any(len(ctx._spellings.get(n.lower(), ())) > 1 for n in names)


def _spell(ctx, tool: Tool, name: str) -> str:
    """A field name as the tool before spells it: Alteryx matches names whatever their case, a registry component does not."""
    known = [f.name for f in upstream_fields(ctx, tool)]
    return name if name in known else next((k for k in known if k.lower() == name.lower()), name)


def _lit(v) -> str:
    return repr(v)


def _translate_or_stub(ctx, p: ToolPlan, field: str, src: str, **kw) -> F.Emitted:
    em = _formula_expr(ctx, p, field, src, **kw)
    if em is None:
        raise Stub(f"expression for {field or 'the condition'} not translated: {p.formulas[-1]['error']} (expression: {src!r})")
    return em


def _type_args(t: str, size: str = "", scale: str = "") -> str:
    if not t:
        return ""
    return f", {t!r}" + (f", {size!r}" if size else (", None" if scale else "")) + (f", {scale!r}" if scale else "")


# ---------------------------------------------------------------- Select

def h_select(ctx, tool: Tool, p: ToolPlan) -> None:
    spec = _select_spec(tool.config.find("SelectFields"))
    up = _one_input(ctx, tool)
    typed = [f["field"] for f in spec if f.get("type") and f["selected"]]
    unknown = next((f for f in spec if f["field"] == "*Unknown"), {"selected": True})
    order_changed = tool.flag("OrderChanged")
    known = [f.name for f in upstream_fields(ctx, tool)]
    # select_columns fits when no type changes and the output is fixed by the grid alone: *Unknown unchecked (only listed
    # fields pass) or the order unchanged (unlisted fields keep their place). A reordered grid with *Unknown checked puts
    # fields that are new upstream at the *Unknown row, which a fixed column list cannot do.
    unsure = _spelling_unsure(ctx, tool, [f["field"] for f in spec if f["field"] != "*Unknown"])
    if not typed and not unsure and (not unknown["selected"] or not order_changed):
        for f in spec:
            real = f["field"] if f["field"] == "*Unknown" else _spell(ctx, tool, f["field"])
            if real != f["field"]:           # the output keeps the grid's spelling
                f["rename"] = f.get("rename") or f["field"]
                f["field"] = real
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        listed = {f["field"] for f in spec if f["field"] != "*Unknown"}
        drop = [f["field"] for f in spec if f["field"] != "*Unknown" and not f["selected"]]
        a = {**_common(ctx, tool, name, p), "upstream_asset_key": up}
        if not unknown["selected"]:
            # *Unknown unchecked: only the grid's selected fields pass, in grid order; fields new upstream are dropped, as in Alteryx
            a["columns"] = [f["field"] for f in spec if f["field"] != "*Unknown" and f["selected"]]
            drop = []
        if drop:
            a["drop_columns"] = drop
        ren = {f["field"]: f["rename"] for f in spec if f.get("rename") and f["selected"] and f["field"] != "*Unknown"}
        if ren:
            a["rename"] = ren
        p.registry = ["select_columns"]
        p.docs.append(YamlDoc("SelectColumnsComponent", a))
        p.status = P.COMPONENT_TODO if p.todos else P.COMPONENT
        p.notes.append("Select -> select_columns (drop, keep order, rename). A listed field missing upstream is skipped, as Alteryx does (Alteryx also warns)")
        return
    _single(ctx, tool, p, f"return rt.apply_select(in0, {spec!r})",
            "select_columns cannot change field types" if typed else
            "the workflow spells a listed field in more than one way and saves no field list here; select_columns needs the exact name" if unsure else "the grid is reordered with *Unknown checked: fields new upstream go to the *Unknown row, which a fixed column list cannot do",
            notes=[f"Select with type changes ({', '.join(typed)}) -> rt.apply_select: text to number uses ToNumber's leading-number parse, doubles to integers round half away from zero, text is cut to the field size (see reference/semantics.md)"] if typed else [])


def _saved_types(ctx, tool) -> dict:
    return {f.name: (f.type, f.size or None, f.scale or None) for f in upstream_fields(ctx, tool)}


def h_dynamic_select(ctx, tool: Tool, p: ToolPlan) -> None:
    mode = tool.text("Mode")
    if mode == "Formula":
        em = _translate_or_stub(ctx, p, "(condition)", tool.text("Expression"), mode="meta")
        types = _saved_types(ctx, tool)
        _single(ctx, tool, p, f"return rt.dynamic_select_formula(in0, lambda df, rt: {em.code}, types={types!r})",
                "select_columns takes a fixed column list; this selection is decided at run time from field names and types",
                notes=["Dynamic Select by formula -> rt.dynamic_select_formula over one row per field ([Name], [Type], [Size], ...)"]
                + ([] if types else ["upstream field types were not saved in the workflow: [Type] is inferred from pandas dtypes (Int64 / Double / Bool / DateTime / V_WString)"]))
        return
    if mode != "FieldTypes":
        raise Stub(f"Dynamic Select mode {mode or '(not saved)'} is not converted")
    wanted = sorted({t.strip() for t in tool.text("FieldTypes").split(",") if t.strip()})
    types = _saved_types(ctx, tool)
    notes = [f"Dynamic Select by type ({', '.join(wanted)}) -> rt.dynamic_select_types, decided at run time like Alteryx"]
    if not types:
        notes.append("upstream field types were not saved in the workflow: each field's type is inferred from its pandas dtype "
                     "and matches any type of the same family (integer, decimal, string, date/time, bool)")
    _single(ctx, tool, p, f"return rt.dynamic_select_types(in0, {wanted!r}, types={types!r})",
            "select_columns takes a fixed column list; Alteryx chooses the fields at run time from their types", notes=notes)


def h_autofield(ctx, tool: Tool, p: ToolPlan) -> None:
    fields = [f.get("field") for f in tool.config.findall("Fields/Field") if f.get("selected", "True").lower() == "true" and f.get("field") != "*Unknown"]
    unknown = any(f.get("field") == "*Unknown" and f.get("selected", "True").lower() == "true" for f in tool.config.findall("Fields/Field"))
    expr = f"{fields!r}" + (" + [c for c in in0.columns if c not in " + repr(fields) + "]" if unknown else "")
    _single(ctx, tool, p, f"return rt.autofield(in0, {expr})", "no registry component infers field types",
            notes=["Auto Field -> rt.autofield: integer-looking text becomes Int64, other numbers float64; Alteryx also picks the smallest size, which pandas does not model"])


# ---------------------------------------------------------------- Filter / Formula

_SIMPLE_OPS = {"=": "=", "!=": "!=", "<>": "!=", ">": ">", ">=": ">=", "<": "<", "<=": "<="}


def filter_expression(ctx, tool: Tool) -> str:
    mode = tool.text("Mode") or ("Custom" if tool.config.find("Expression") is not None else "Simple")
    if mode != "Simple":
        return tool.text("Expression")
    field = tool.text("Simple/Field")
    op = tool.text("Simple/Operator")
    operand = tool.text("Simple/Operands/Operand")
    fref = "[" + field.replace("]", "]]") + "]"
    ftype = _field_type(ctx, tool, field)
    numeric = ftype in NUMERIC_TYPES or (not ftype and re.fullmatch(r"-?\d+(\.\d+)?", operand or "") is not None)
    if op in _SIMPLE_OPS:
        val = operand if numeric and re.fullmatch(r"-?\d+(\.\d+)?", operand or "") else '"' + operand.replace('"', '\\"') + '"'
        return f"{fref} {_SIMPLE_OPS[op]} {val}"
    q = '"' + (operand or "").replace('"', '\\"') + '"'
    ops = {"IsNull": f"IsNull({fref})", "IsNotNull": f"!IsNull({fref})", "IsEmpty": f"IsEmpty({fref})",
           "IsNotEmpty": f"!IsEmpty({fref})", "Contains": f"Contains({fref}, {q})", "DoesNotContain": f"!Contains({fref}, {q})", "NotContains": f"!Contains({fref}, {q})",
           "IsTrue": f"{fref}", "IsFalse": f"!{fref}"}
    if op in ops:
        return ops[op]
    raise Stub(f"Basic Filter operator {op!r} is not converted")


def h_filter(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    expr = filter_expression(ctx, tool)
    em = _translate_or_stub(ctx, p, "(condition)", expr)
    cond = _wrap(ctx, "condition", em.code)
    p.registry = ["filter"]
    for anchor in _anchors(ctx, tool, "True"):
        name = ctx.asset_name(tool, anchor)
        p.outputs[anchor] = name
        a = {**_common(ctx, tool, name, p, "Output anchor " + anchor), "upstream_asset_key": up, "condition": cond}
        if anchor == "False":
            a["negate"] = True
        p.docs.append(YamlDoc("FilterComponent", a, comment=f"Alteryx: {' '.join(expr.split())}"))
    p.notes.append("Filter -> filter; the False output is a second filter with negate: true. The condition runs through alteryx_rt (case-insensitive string comparison, Alteryx null logic) and fails the run on an error instead of passing rows through. A Null condition sends the row to False (Alteryx's docs do not say)")
    p.status = P.COMPONENT


def _formula_fields(tool: Tool) -> list[dict]:
    out = []
    for f in tool.config.findall("FormulaFields/FormulaField"):
        if f.get("enabled", "true").lower() == "false":
            continue
        out.append({"field": f.get("field", ""), "expression": f.get("expression", ""), "type": f.get("type", ""), "size": f.get("size", ""), "scale": f.get("scale", "")})
    return out


def h_formula(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    exprs = {}
    errors = []
    steps = []                       # (field, translated code, type arguments) in the saved order
    before = {u.name.lower(): u for u in upstream_fields(ctx, tool)}
    for f in _formula_fields(tool):
        had = before.get(f["field"].lower())
        if had is not None:
            f["field"] = had.name
        if had is not None and had.type and (had.type, had.size) != (f["type"], f["size"]):
            # a formula on a field that exists already keeps that field's own type, whatever type the formula saved
            p.notes.append(f"{f['field']} exists already: it keeps its type {had.type}{f' ({had.size})' if had.size else ''} (the formula saved {f['type'] or 'none'})")
            f.update(type=had.type, size=had.size, scale=had.scale)
        em = _formula_expr(ctx, p, f["field"], f["expression"])
        if em is None:
            errors.append(f"{f['field']}: {p.formulas[-1]['error']}")
            continue
        before.setdefault(f["field"].lower(), FieldInfo(f["field"], f["type"], f["size"], f["scale"]))
        exprs[f["field"]] = _wrap(ctx, "formula", em.code, _type_args(f["type"], f["size"], f["scale"]))
        steps.append((f["field"], em.code, _type_args(f["type"], f["size"], f["scale"])))
    if errors:
        raise Stub("expressions not translated: " + "; ".join(errors))
    if not exprs:
        raise Stub("no formula fields")
    if len(steps) > len(exprs):      # the formula component has one expression per field
        body = "out = in0.copy()\n" + "\n".join(f"out[{f!r}] = rt.formula(out, lambda df, rt: {code}{args})" for f, code, args in steps) + "\nreturn out"
        _single(ctx, tool, p, body, "one field is computed more than once, and `formula` keeps one expression per field", ins=[up],
                notes=["Formula -> rt.formula, one line per expression, in order: a later expression on the same field reads the earlier result"])
        return
    name = ctx.asset_name(tool, "Output")
    p.outputs["Output"] = name
    p.registry = ["formula"]
    p.docs.append(YamlDoc("FormulaComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "expressions": exprs}))
    p.notes.append("Formula -> formula: expressions run in order (each sees the columns made before it), through alteryx_rt, and the result is converted to the field's Alteryx type; an error fails the run instead of writing NaN")
    p.status = P.COMPONENT


def h_multi_field(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    fields = [f.get("name") for f in tool.config.findall("Fields/Field") if f.get("name") != "*Unknown" and f.get("selected", "True").lower() != "false"]
    unknown = any(f.get("name") == "*Unknown" and f.get("selected", "True").lower() != "false" for f in tool.config.findall("Fields/Field"))
    listed = [f.get("name") for f in tool.config.findall("Fields/Field") if f.get("name") != "*Unknown"]
    ftype = tool.text("FieldType") or "All"
    src = tool.text("Expression")
    copy = tool.flag("CopyOutput")
    prefix = tool.text("OutputPrefix") if copy else ""
    suffix = tool.text("OutputSuffix") if copy else ""
    if copy and not prefix and not suffix:
        pre = tool.config.find("CopyOutput")
        prefix = (pre.get("prefix") if pre is not None else "") or ""
        suffix = (pre.get("suffix") if pre is not None else "") or ""
    change = tool.flag("ChangeFieldType")
    ot = tool.config.find("OutputFieldType")
    out_t = ot.get("type") if (change and ot is not None) else None
    out_size = ot.get("size") if (change and ot is not None) else None
    em =_formula_expr(ctx, p, "[_CurrentField_]", src, current_field="\0CUR\0")
    if em is None:
        raise Stub(f"expression not translated: {p.formulas[-1]['error']} (expression: {src!r})")
    code = em.code.replace(repr("\0CUR\0"), "f")
    if "\0CUR\0" in code:
        raise Stub("expression uses the current field in a way that is not converted")
    _single(ctx, tool, p, f"return rt.multi_field(in0, {fields!r}, lambda df, rt, f: {code}, copy_output={copy!r}, prefix={prefix!r}, suffix={suffix!r}, out_type={out_t!r}, size={out_size!r}"
            + (f", unknown_type={ftype!r}, listed={listed!r}, types={_saved_types(ctx, tool)!r}" if unknown else "") + ")",
            "multi_field_formula evaluates plain Python per column and skips missing columns with a warning; the Alteryx type change and error handling need alteryx_rt",
            notes=["Multi-Field Formula -> rt.multi_field: each listed field is replaced (or copied with the prefix/suffix) by the expression with [_CurrentField_] bound to it"])


def h_multi_row(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    update = tool.flag("UpdateField")
    field = tool.text("UpdateField_Name") if update else tool.text("CreateField_Name")
    t = "" if update else tool.text("CreateField_Type")
    size = "" if update else tool.text("CreateField_Size")
    other = tool.text("OtherRows") or "0 or Empty"
    groups = _names(tool, "GroupByFields/Field")
    src = tool.text("Expression")
    em = _formula_expr(ctx, p, field, src, row_ref=lambda off, name: f"R({off}, {name!r})")
    if em is None:
        raise Stub(f"expression not translated: {p.formulas[-1]['error']} (expression: {src!r})")
    body = (f"return rt.multi_row(in0, {field!r}, lambda df, R, rt: {em.code}, out_type={t or None!r}, size={size or None!r}, "
            f"other_rows={other!r}, group_by={groups!r}, create={not update!r})")
    notes = [f"Multi-Row Formula -> rt.multi_row: a row loop per group in input order; rows outside the group read as {other!r}"]
    if update and F.references_self(F.parse(src), field):
        notes.append("the expression reads earlier rows of the field it updates: the loop reads back the values it already computed (Alteryx's docs do not say; running-total formulas rely on it)")
    _single(ctx, tool, p, body, "multi_row_formula has fixed operations (lag/lead/rolling) and no expressions", notes=notes)


# ---------------------------------------------------------------- Sample / Sort / Unique / Record ID

def h_sample(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    mode = tool.text("Mode")
    n = int(tool.text("N") or "1")
    groups = _names(tool, "GroupFields/Field")
    mode = {"FirstN": "First", "LastN": "Last", "SkipN": "Skip"}.get(mode, mode)  # older/hand-written spellings
    method = {"First": "head", "Last": "tail", "Skip": "skip_head", "NthRecord": "every_nth"}.get(mode)
    if method and not groups:
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        p.registry = ["sample"]
        p.docs.append(YamlDoc("SampleComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "method": method, "sample_size": n}))
        p.status = P.COMPONENT
        p.notes.append(f"Sample {mode} N={n} -> sample method {method}" + (" (1 of every N: rows 1, N+1, ... as in Alteryx)" if method == "every_nth" else ""))
        return
    if mode in ("Random", "1inN"):
        p.todos.append("1-in-N chance sampling: a different random draw from Alteryx's")
    _single(ctx, tool, p, f"return rt.sample(in0, {mode!r}, {n}, {groups!r})",
            "sample has no group_by" if groups else f"sample has no {mode} mode",
            notes=[f"Sample {mode} N={n}" + (f" per group of {', '.join(groups)} (groups in sorted key order)" if groups else "")])


def h_sort(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    keys = [(_spell(ctx, tool, f.get("field")), f.get("order", "Ascending").lower().startswith("asc")) for f in tool.config.findall("SortInfo/Field")]
    if not keys:
        raise Stub("no sort fields")
    types = [_field_type(ctx, tool, k) for k, _ in keys]
    dictionary = tool.attr("SortInfo", "locale", "1033") != "0"
    if all(t in NUMERIC_TYPES or t in ("Date", "DateTime", "Time", "Bool") for t in types):
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        p.registry = ["sort"]
        p.docs.append(YamlDoc("SortComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "by": [k for k, _ in keys],
                                                "ascending_per_column": [a for _, a in keys], "na_position": "first", "stable": True}))
        p.status = P.COMPONENT
        p.notes.append("Sort on number/date fields -> sort, stable (the default since 0.10.232, set explicitly): Alteryx Sort is stable. Nulls first (Alteryx's docs do not say)")
        return
    if RV.has(RV.REGISTRY_NEXT) and all(t in TEXT_TYPES for t in types):
        # sort's dictionary_order_style by_character (registry 0.10.234) is rt.sort's collation: punctuation, digit runs
        # as numbers, then letters with lower case first at each position; Nulls first ascending, last descending.
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        p.registry = ["sort"]
        a = {**_common(ctx, tool, name, p), "upstream_asset_key": up, "by": [k for k, _ in keys],
             "ascending_per_column": [a for _, a in keys], "na_position_per_column": ["first" if a else "last" for _, a in keys],
             "stable": True, "dictionary_order": dictionary}
        if dictionary:
            a["dictionary_order_style"] = "by_character"
        p.docs.append(YamlDoc("SortComponent", a))
        p.status = P.COMPONENT
        p.notes.append("Sort on text fields -> sort, stable, " + ("dictionary order by character (punctuation, digit runs as numbers, letters with lower case first)"
                       if dictionary else "code-point order") + "; Nulls first ascending (Alteryx's docs do not say)")
        return
    _single(ctx, tool, p, f"return rt.sort(in0, {[k for k, _ in keys]!r}, {[a for _, a in keys]!r}, dictionary_order={dictionary!r})",
            ("sort's by-character dictionary order arrives in registry " + RV.REGISTRY_NEXT + "; the project pins " + RV.REGISTRY_MIN) if not RV.has(RV.REGISTRY_NEXT)
            else "the sort fields' types were not saved as text, and sort's dictionary key would turn numbers in a mixed field into text",
            notes=["Sort -> rt.sort: stable; " + ("dictionary order (case-blind with lower case first, digit runs as numbers)" if dictionary else "code-point order") + "; field types unknown or text"])


def h_unique(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    fields = [_spell(ctx, tool, f) for f in _names(tool, "UniqueFields/Field")]
    p.registry = ["unique_dedup"]
    for anchor in _anchors(ctx, tool, "Unique"):
        name = ctx.asset_name(tool, anchor)
        p.outputs[anchor] = name
        p.docs.append(YamlDoc("UniqueDedupComponent", {**_common(ctx, tool, name, p, "Output anchor " + anchor), "upstream_asset_key": up, "subset": fields,
                                                       "keep": "first", "output_mode": "duplicates" if anchor == "Duplicates" else "unique"}))
    p.notes.append("Unique -> unique_dedup (U: first record of each group; D: the rest, output_mode duplicates). Output keeps input order; Alteryx's original engine sorts on the unique fields (AMP does not guarantee order). Comparison is case-sensitive and Null equals Null")
    p.status = P.COMPONENT


def h_record_id(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    nm = tool.text("FieldName") or "RecordID"
    start = int(tool.text("StartValue") or "1")
    ft = tool.text("FieldType") or "Int32"
    size = tool.text("FieldSize")
    first = (tool.text("Position") or "0") == "0"
    groups = _names(tool, "GroupFields/Field")
    if not first and not groups and ft not in ("String", "WString", "V_String", "V_WString"):
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        p.registry = ["record_id"]
        p.docs.append(YamlDoc("RecordIdComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": up, "output_column": nm, "start": start}))
        p.status = P.COMPONENT
        p.notes.append("Record ID (last column) -> record_id")
        return
    _single(ctx, tool, p, f"return rt.record_id(in0, {nm!r}, {start}, {ft!r}, {size or None!r}, first={first!r}, group_by={groups!r})",
            "record_id appends the column last and has no zero-padded text IDs" if first or ft.startswith(("String", "WString", "V_")) else "record_id gives Null IDs to rows with a Null group key",
            notes=[f"Record ID -> rt.record_id ({nm}, from {start}, {ft}, {'first' if first else 'last'} column)"])


# ---------------------------------------------------------------- Join family / Union

def h_join(ctx, tool: Tool, p: ToolPlan) -> None:
    left = _one_input(ctx, tool, "Left")
    right = _one_input(ctx, tool, "Right")
    by_pos = tool.attr("", "joinByRecordPos", "False").lower() == "true"
    lk = [f.get("field") for f in tool.config.findall("JoinInfo[@connection='Left']/Field")]
    rk = [f.get("field") for f in tool.config.findall("JoinInfo[@connection='Right']/Field")]
    if not by_pos and (not lk or len(lk) != len(rk)):
        raise Stub("join fields missing or unequal in number")
    spec = _select_spec(tool.config.find("SelectConfiguration"))
    anchors = _used_anchors(ctx, tool) or ["Join"]
    names = {a: ctx.asset_name(tool, a) for a in anchors}
    p.outputs.update(names)
    body = f"res = rt.join(in0, in1, {lk!r}, {rk!r}, select={spec!r}, by_position={by_pos!r})"
    p.python.append(PyAsset(list(names.values())[0], _py_multi(ctx, tool, names, [left, right], body)))
    p.status = P.PYTHON
    p.python_reason = ("dataframe_join collapses same-name keys (no Right_<key>), keeps left order where Alteryx sorts J by key, "
                       "rewrites key dtypes and falls back to a positional concat when a key is missing (registry-audit.md); "
                       "Alteryx's select grid names fields Left_/Right_")
    p.notes.append("Join -> rt.join in one multi-asset with an output per used anchor (J/L/R): right fields whose names clash become Right_<name>, then the join's select grid applies; J sorted by key (original engine), Null keys match (Community reports; not in Alteryx's docs)")


def h_join_multiple(ctx, tool: Tool, p: ToolPlan) -> None:
    from .model import _conn_order
    pairs = ctx.inputs(tool)
    ins = [a for _, a in pairs]
    nums = [_conn_order(c.name) for c, _ in pairs]
    if None in ins or not ins:
        raise Stub("an input comes from a tool that produces no asset")
    if tool.flag("JoinByRecPos"):
        spec = _select_spec(tool.config.find("SelectConfiguration"))
        frames = "[" + ", ".join(f"in{i}" for i in range(len(ins))) + "]"
        _single(ctx, tool, p, f"return rt.join_multiple_by_position({frames}, inner_only={tool.flag('OutputJoinOnly')!r}, select={spec!r}, numbers={nums!r})",
                "no registry component joins several inputs by record position", ins=ins,
                notes=["Join Multiple by record position -> rt.join_multiple_by_position (shorter inputs padded with Null rows)", "clashing fields of inputs 2..n are named Input_#n_<field> (Designer saves that as their default rename, seen in public workflows); the select grid's Input_#n_<field> entries are mapped onto the output names"])
        return
    infos = tool.config.findall("JoinFields/JoinInfo") or tool.config.findall("JoinInfo")
    by_conn = {_conn_order(ji.get("connection", "")): [f.get("field") for f in ji.findall("Field")] for ji in infos if ji.get("connection")}
    keys = [by_conn[n] for n in nums] if by_conn and all(n in by_conn for n in nums) else [[f.get("field") for f in ji.findall("Field")] for ji in infos]
    if len(keys) != len(ins):
        raise Stub("join fields not saved for every input")
    spec = _select_spec(tool.config.find("SelectConfiguration"))
    inner = tool.flag("OutputJoinOnly")
    frames = "[" + ", ".join(f"in{i}" for i in range(len(ins))) + "]"
    _single(ctx, tool, p, f"return rt.join_multiple({frames}, {keys!r}, inner_only={inner!r}, select={spec!r}, numbers={nums!r})",
            "no registry component joins several inputs with Alteryx's full-outer default and Input_#n_ naming", ins=ins,
            notes=["Join Multiple by key -> rt.join_multiple (full outer unless 'only records that join from all inputs')", "clashing fields of inputs 2..n are named Input_#n_<field> (Designer saves that as their default rename, seen in public workflows); the select grid's Input_#n_<field> entries are mapped onto the output names"])


def h_union(ctx, tool: Tool, p: ToolPlan) -> None:
    conns = ctx.inputs(tool)
    order = [c.text for c in tool.config.findall("OutputOrder/Connection")] if tool.flag("SetOutputOrder") else []
    if order:
        rank = {n: i for i, n in enumerate(order)}
        conns = sorted(conns, key=lambda ca: rank.get(ca[0].name or "#1", rank.get(ca[0].name, 99)))
    ins = [a for _, a in conns]
    if not ins or None in ins:
        raise Stub("an input comes from a tool that produces no asset")
    mode = tool.text("Mode") or "ByName"
    common = (tool.text("ByName_OutputMode") or "All") != "All"
    if mode.startswith("Manual"):
        saved = {m.get("name", ""): {f.get("name", ""): int(f.get("column")) for f in m.findall("RecordInfo/Field") if (f.get("column") or "").isdigit()}
                 for m in tool.config.findall("MultiMetaInfo/MetaInfo")}
        names = [c.name or "#1" for c, _ in conns]
        if any(not saved.get(n) for n in names):
            raise Stub("Union with a manual field mapping that is not saved for every input")
        frames = "[" + ", ".join(f"in{i}" for i in range(len(ins))) + "]"
        _single(ctx, tool, p, f"return rt.union_manual({frames}, {[saved[n] for n in names]!r})", "dataframe_union matches by name or by position only", ins=ins,
                notes=["Union (manual mapping) -> rt.union_manual: fields with the same saved column number go together, and the first input names them"])
        return
    if mode not in ("ByName", "ByPos"):
        raise Stub(f"Union mode {mode!r} is not converted")
    if len(ins) <= 10:
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        p.registry = ["dataframe_union"]
        p.docs.append(YamlDoc("DataframeUnion", {**_common(ctx, tool, name, p), "upstream_asset_keys": ins,
                                                  "mode": "by_position" if mode == "ByPos" else "by_name", "join": "inner" if common else "outer"}))
        p.status = P.COMPONENT
        p.notes.append(f"Union ({mode}) -> dataframe_union in {'the set output order' if order else 'connection order (#1, #2, ...)'}; missing fields are Null (integers become float). By-name matching is case-sensitive (Alteryx's docs do not say)")
        return
    frames = "[" + ", ".join(f"in{i}" for i in range(len(ins))) + "]"
    _single(ctx, tool, p, f"return rt.union({frames}, by_position={mode == 'ByPos'!r})",
            "dataframe_union orders 11 or more inputs by sorted input name (input_10 before input_2)", ins=ins)


def _trivial_select(spec) -> bool:
    """A select grid that keeps every field under its own name, in order (nothing to apply)."""
    return all(d.get("selected") and not d.get("rename") and not d.get("type") for d in spec)


def h_append(ctx, tool: Tool, p: ToolPlan) -> None:
    tgt = _one_input(ctx, tool, "Targets")
    src = _one_input(ctx, tool, "Source")
    spec = _select_spec(tool.config.find("SelectConfiguration"))
    mode = tool.text("CartesianMode") or "Allow"
    tf = {f.name for f in upstream_fields(ctx, tool, "Targets")}
    sf = {f.name for f in upstream_fields(ctx, tool, "Source")}
    if mode == "Allow" and _trivial_select(spec) and tf and sf and not (tf & sf):
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        p.registry = ["cross_join"]
        p.docs.append(YamlDoc("CrossJoinComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": tgt, "upstream_right_key": src,
                                                     "max_result_rows": None}))
        p.status = P.COMPONENT
        p.notes.append("Append Fields -> cross_join (every target row x every source row, target-major order); the saved field lists do not overlap, so no field is renamed")
        return
    guard = ""
    if mode in ("Error", "Warn"):
        guard = f"if len(in1) > 16:\n    {'raise rt.AlteryxCaveat' if mode == 'Error' else 'context.log.warning'}('Append Fields: the source has more than 16 records')\n"
    why = ("the select grid renames, retypes or drops fields" if not _trivial_select(spec) else
           "the target and source share field names (cross_join suffixes them _left/_right; Alteryx names them Source_<name>)" if (tf & sf) else
           "the field lists were not saved, so a name clash cannot be ruled out" if not (tf and sf) else
           f"'{mode}' when the source has more than 16 records is not a cross_join option")
    _single(ctx, tool, p, guard + f"return rt.append_fields(in0, in1, select={spec!r})", "cross_join does not fit here: " + why,
            ins=[tgt, src], notes=["Append Fields -> rt.append_fields (every target row x every source row; the select grid's Target_/Source_ names map to the output fields)"])


def _downstream_reads(ctx, tool: Tool, name: str) -> bool:
    """True when a tool downstream of this one mentions the field name in its configuration (transitively)."""
    seen, todo = set(), [tool.tool_id]
    while todo:
        tid = todo.pop()
        for c in ctx.wf.outputs_of(tid):
            if c.dest in seen:
                continue
            seen.add(c.dest)
            t = ctx.by_id.get(c.dest)
            if t is not None and any(name in (e.text or "") or name in " ".join(e.attrib.values()) for e in t.config.iter()):
                return True
            todo.append(c.dest)
    return False


def _grid_selected(tool: Tool, path: str) -> list[str]:
    """Fields ticked in a Download grid: a field is selected unless saved with selected="False"."""
    return [f.get("name") for f in tool.config.findall(path) if f.get("selected", "True").lower() != "false" and f.get("name") != "*Unknown"]


def h_download(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    url = tool.text("URLField")
    action = (tool.text("Payload/HTTPAction") or "GET").upper()
    hdr_static = {nv.get("name"): nv.get("value", "") for nv in tool.config.findall("Headers/NameValues/NameValue")}
    hdr_fields = _grid_selected(tool, "Headers/Fields/Field")
    body_mode = tool.text("Payload/QueryStringBodyMode") or "Compose"
    body_fields = _grid_selected(tool, "Payload/ComposeFields/Field") if body_mode == "Compose" else []
    body_static = {nv.get("name"): nv.get("value", "") for nv in tool.config.findall("Payload/ComposeNameValues/NameValue")}
    body_field = tool.text("Payload/Field") if body_mode == "Field" else None
    mode = tool.text("OutputMode") or "String"
    encode = tool.flag("EncodeURLs", True)
    secret_static = {k: v for k, v in hdr_static.items() if re.search(r"(?i)auth|key|token|secret|password|login", k or "")}
    has_user = bool(tool.text("UserName")) or bool((tool.text("Password") or "").strip())
    headers_used = _downstream_reads(ctx, tool, "DownloadHeaders")
    simple = (mode == "String" and not hdr_fields and not body_fields and not body_static and body_mode == "Compose"
              and not secret_static and not has_user and not headers_used)
    if simple:
        fetch = ctx.asset_name(tool, "Fetch")
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        p.registry = ["per_row_http_fetcher", "select_columns"]
        a = {**_common(ctx, tool, fetch, p, "HTTP request per row"), "upstream_asset_key": up, "url_column": url, "method": action,
             "output_prefix": "__download", "parse_json": False, "max_workers": 1}
        if hdr_static:
            a["headers"] = hdr_static
        p.docs.append(YamlDoc("PerRowHttpFetcherComponent", a))
        p.docs.append(YamlDoc("SelectColumnsComponent", {**_common(ctx, tool, name, p, "DownloadData field, as Alteryx names it"), "upstream_asset_key": fetch,
                                                          "drop_columns": ["__download_status"], "rename": {"__download_body": "DownloadData"}}))
        p.status = P.COMPONENT
        p.notes.append("Download -> per_row_http_fetcher (one request per row, in order: max_workers 1) + select_columns naming the body DownloadData. "
                       "DownloadHeaders is not produced: no downstream tool reads it. A failed request gives an empty DownloadData; "
                       "URL encoding is requests' (Alteryx 'Encode URL Text' may differ for reserved characters)")
        return
    env_headers = {}
    for k in secret_static:
        env_headers[k] = f"ALTERYX_DL_{slug(tool.tool_id, 10).upper()}_{slug(k, 30).upper()}"
        p.env.append(env_headers[k])
    static = {k: v for k, v in hdr_static.items() if k not in secret_static}
    auth = None
    if has_user:
        auth = (f"ALTERYX_DL_{slug(tool.tool_id, 10).upper()}_USER", f"ALTERYX_DL_{slug(tool.tool_id, 10).upper()}_PASSWORD")
        p.env.extend(auth)
    file_field = (tool.text("FileField") or tool.text("OutputFileField")) if mode == "File" else None
    if mode == "File" and not file_field:
        raise Stub("Download to a file: the field naming the file was not found in the saved configuration")
    args = (f"{url!r}, method={action!r}, headers={static!r}, header_fields={hdr_fields!r}, header_env={env_headers!r}, "
            f"body_mode={body_mode!r}, body_fields={body_fields!r}, body_static={body_static!r}, body_field={body_field!r}, "
            f"output_mode={mode!r}, file_field={file_field!r}, encode_urls={encode!r}, timeout={int(tool.text('Timeout') or 600)}, auth_env={auth!r}")
    notes = [f"Download ({action}, output {mode}) -> rt.download: one request per record in order; DownloadHeaders holds the status line and headers"]
    if env_headers or auth:
        notes.append("credential headers / user name and password are read from environment variables at run time (" +
                     ", ".join([*env_headers.values(), *(auth or ())]) + "); their saved values are not copied")
    _single(ctx, tool, p, f"return rt.download(in0, {args})",
            "per_row_http_fetcher takes one body template and static headers and does not produce DownloadHeaders, a blob or a temporary file",
            notes=notes)
    ctx.deps.add("requests")


def h_mongo_input(ctx, tool: Tool, p: ToolPlan) -> None:
    db, coll = tool.text("Database"), tool.text("Collection")
    if not db or not coll:
        raise Stub("MongoDB Input with no database or collection saved")
    name = ctx.asset_name(tool, "Output")
    p.outputs["Output"] = name
    env = "ALTERYX_MONGO_" + slug(tool.text("Server") or "server", 30).upper()
    p.env.append(env)
    p.connections.append(f"mongodb://{tool.text('Server')}/{db}.{coll}")
    a = {**_common(ctx, tool, name, p), "connection_string_env_var": env, "database": db, "collection": coll}
    flt = (tool.text("Filter") or "").strip()
    if flt:
        try:
            a["query"] = json.loads(flt)
        except ValueError:
            raise Stub(f"MongoDB filter is not JSON: {flt[:80]!r}")
    lim = (tool.text("RecordLimit") or "").strip()
    if lim.isdigit():
        a["limit"] = int(lim)
    elements = tool.config.findall("Elements/Element")
    manual = (tool.text("Mode") or "Automatic") == "Manual" and elements
    if manual:
        a["projection"] = {e.get("name"): 1 for e in elements}
    depth = (tool.text("Depth") or "").strip()
    saved = tool.output_fields("Output")
    if manual:
        types = {e.get("name"): (e.get("type"), e.get("size") or None) for e in elements}
        fields = [e.get("name") for e in elements]
    else:
        types = {f.name: (f.type, f.size or None) for f in saved}
        fields = [f.name for f in saved]
    fetch = ctx.asset_name(tool, "Fetch")
    a["asset_name"] = fetch
    a["description"] = _desc(tool, "documents as the reader returns them")
    p.registry = ["mongodb_reader"]
    p.docs.append(YamlDoc("MongodbReaderComponent", a))
    p.python.append(PyAsset(name, _py_asset(ctx, tool, name, [fetch], [],
                    f"return rt.mongo_shape(in0, depth={int(depth) if depth.isdigit() else None!r}, fields={fields!r}, types={types!r}, keep_new={not manual!r})")))
    p.status = P.COMPONENT
    p.notes.append("MongoDB Input -> mongodb_reader, then rt.mongo_shape: nested documents and arrays flattened to dotted names with "
                   "0-based positions (as in the field lists Alteryx saved), " + ("the Manual mode element types applied" if manual else "the saved field order and types applied")
                   + "; _id comes back as its hex string")
    p.setup.append(f"set {env} to the MongoDB connection string for {tool.text('Server')!r} (the saved user name and password are not copied)")
    ctx.deps.add("pymongo")


def h_json_parse(ctx, tool: Tool, p: ToolPlan) -> None:
    field = tool.text("JSON_Field")
    if not field:
        raise Stub("JSON Parse with no field saved")
    _single(ctx, tool, p, f"return rt.json_parse(in0, {field!r}, include_input={tool.flag('IncludeInOutput')!r}, single_field={tool.flag('SingleField', True)!r})",
            "json_path_extractor pulls named paths into columns; Alteryx's JSON Parse emits one JSON_Name / JSON_ValueString row per leaf",
            notes=["JSON Parse -> rt.json_parse: one row per leaf value, JSON_Name as dotted path with 0-based array indices"])


# ---------------------------------------------------------------- transforms

def _summ_actions(tool: Tool) -> list[tuple[str, str, str, dict]]:
    out = []
    for f in tool.config.findall("SummarizeFields/SummarizeField"):
        opts = {}
        if f.get("action", "").lower().startswith("concat"):
            opts = {"start": f.findtext("Concat_Start") or f.get("Concat_Start") or "",
                    # an empty <Separator /> means no separator (WC313's base converter joins digits with it); "," only when absent
                    "sep": (f.findtext("Separator") or "") if f.find("Separator") is not None else (f.get("separator") if f.get("separator") is not None else ","),
                    "end": f.findtext("Concat_End") or f.get("Concat_End") or ""}
        act = f.get("action", "")
        default = f.get("field", "") if act == "GroupBy" else f"{act}_{f.get('field')}"
        out.append((f.get("field", ""), act, f.get("rename") or default, opts))
    return out


_SUMM_REGISTRY = {"Sum": "sum", "Count": "size", "CountNonNull": "count", "CountNull": "countnull", "Min": "min", "Max": "max", "Avg": "mean",
                  "First": "first", "Last": "last", "CountDistinct": None, "Median": "median"}


def summarize_registry_null_safe() -> bool:
    """summarize keeps Null group keys (dropna_groups: false) and gives Null for an only-Null Sum (sum_all_null: null)
    from registry 0.10.234."""
    return RV.has(RV.REGISTRY_NEXT)


def h_summarize(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    acts = _summ_actions(tool)
    if not acts:
        raise Stub("no summarize fields")
    groups = [(f, n) for f, a, n, _ in acts if a == "GroupBy"]
    others = [x for x in acts if x[1] != "GroupBy"]
    numeric_ok = all(_field_type(ctx, tool, f) in NUMERIC_TYPES for f, a, _, _ in others if a in ("Sum", "Avg", "Median", "Min", "Max"))
    # The registry summarize drops rows whose group-by value is Null (pandas groupby dropna, summarize/component.py:987)
    # and sums only-Null groups to 0, where Alteryx keeps a Null group and gives Null. From registry 0.10.234
    # dropna_groups: false / sum_all_null: null fix both; grids the component cannot express still run through rt.summarize.
    registry_ok = summarize_registry_null_safe() and (groups and numeric_ok and all(_SUMM_REGISTRY.get(a) for _, a, _, _ in others)
                                                   and [a for a in acts if a[1] == "GroupBy"] == acts[: len(groups)])
    if registry_ok:
        groups = [(_spell(ctx, tool, f), n) for f, n in groups]
        others = [(_spell(ctx, tool, f), a, n, x) for f, a, n, x in others]
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        aggs = {n: {"col": f, "agg": _SUMM_REGISTRY[a]} for f, a, n, _ in others}
        a = {**_common(ctx, tool, name, p), "upstream_asset_key": up, "group_by": [f for f, _ in groups], "aggregations": aggs,
             "dropna_groups": False, "sum_all_null": "null"}
        ren = {f: n for f, n in groups if f != n}
        if ren:
            a["group_by_rename"] = ren
        p.registry = ["summarize"]
        p.docs.append(YamlDoc("SummarizeComponent", a))
        p.status = P.COMPONENT_TODO if p.todos else P.COMPONENT
        p.notes.append("Summarize -> summarize: groups in sorted key order (as Alteryx's original engine) with a Null group kept, Count -> size (all records), Count Non Null -> count; a Sum over only Nulls is Null (Alteryx's docs do not say)")
        return
    _single(ctx, tool, p, f"return rt.summarize(in0, {[f for f, _ in groups]!r}, {acts!r})",
            ("the summarized fields' types were not saved in the workflow, and summarize adds numeric-looking text as strings (pandas 3)" if not numeric_ok else
             ("summarize keeps a Null group and gives Null for an only-Null Sum only from registry " + RV.REGISTRY_NEXT + " (dropna_groups, sum_all_null); the project pins " + RV.REGISTRY_MIN
              if not summarize_registry_null_safe() else "summarize needs a group-by field first in the grid, and its aggregations do not cover " + ", ".join(sorted({a for _, a, _, _ in others if not _SUMM_REGISTRY.get(a)}) or {"this grid"}))), notes=["Summarize -> rt.summarize: groups in sorted key order with a Null group kept; output field names from the grid (Sum_<field> by default)"])


def h_crosstab(ctx, tool: Tool, p: ToolPlan) -> None:
    groups = _names(tool, "GroupFields/Field")
    header = tool.attr("HeaderField", "field")
    data = tool.attr("DataField", "field")
    methods = [m.get("method") for m in tool.config.findall("Methods/Method")]
    if len(methods) != 1:
        raise Stub(f"Cross Tab with {len(methods)} methods is not converted (method prefixes are not documented)")
    sep = (tool.text("Methods/Separator") or "") if tool.config.find("Methods/Separator") is not None else ","
    _single(ctx, tool, p, f"return rt.crosstab(in0, {groups!r}, {header!r}, {data!r}, {methods[0]!r}, {sep!r})",
            "cross_tab (0.10.232: concatenate with a separator, case-merged and sanitized headers, fill_value null) still drops rows whose group-by value is Null and orders new columns by code point (a10 before a9), not Alteryx's dictionary order",
            notes=["new columns in dictionary order (the order in all 21 Cross Tab outputs saved by Alteryx in the public corpus) and Null for "
                   "missing cells (a public solution replaces the empty cells after Cross Tab); see reference/semantics.md"])


def h_transpose(ctx, tool: Tool, p: ToolPlan) -> None:
    keys = _names(tool, "KeyFields/Field")
    data = [f.get("field") for f in tool.config.findall("DataFields/Field") if f.get("selected", "False").lower() == "true" and f.get("field") != "*Unknown"]
    unknown = any(f.get("field") == "*Unknown" and f.get("selected", "False").lower() == "true" for f in tool.config.findall("DataFields/Field"))
    listed = [f.get("field") for f in tool.config.findall("DataFields/Field") if f.get("field") != "*Unknown"]
    expr = repr(data) + (f" + [c for c in in0.columns if c not in {keys + [f for f in listed if f not in keys]!r}]" if unknown else "")
    _single(ctx, tool, p, f"return rt.transpose(in0, {keys!r}, {expr})",
            "the registry's transpose is a matrix transpose and unpivot (melt) is column-major; Alteryx Transpose is row-major Name/Value",
            notes=["Transpose -> rt.transpose: each input row's data fields become Name/Value rows, in row order"])


def h_running_total(ctx, tool: Tool, p: ToolPlan) -> None:
    fields = _names(tool, "RunningTotalFields/Field")
    groups = _names(tool, "GroupByFields/Field")
    _single(ctx, tool, p, f"return rt.running_total(in0, {fields!r}, {groups!r})",
            "running_total takes one field, names it running_<field> and outputs NaN on Null rows",
            notes=["Running Total -> rt.running_total: RunTot_<field>, Null adds 0 (Alteryx's docs do not say)"])


def h_tile(ctx, tool: Tool, p: ToolPlan) -> None:
    method = tool.text("Method") or tool.attr("Method", "value")
    m = method.lower().replace(" ", "")
    groups = _names(tool, "GroupFields/Field")
    if m in ("equalrecords", "records"):
        n = tool.text("EqualRecords/NumTiles") or tool.text("NumTiles")
        field = tool.attr("EqualRecords/SortField", "field") or None
        body = f"return rt.tile(in0, 'equalrecords', {int(n or 4)}, {field!r}, {groups!r})"
    elif m == "manual":
        field = tool.attr("Manual/Field", "field") or tool.text("Manual/Field")
        cuts = [c for c in re.split(r"[\r\n]+", tool.text("Manual/Cutoffs")) if c.strip()]
        body = f"return rt.tile(in0, 'manual', None, {field!r}, {groups!r}, cutoffs={cuts!r})"
    elif m in ("uniquevalue", "unique"):
        field = tool.attr("UniqueValue/Field", "field")
        body = f"return rt.tile(in0, 'unique', None, {field!r}, {groups!r})"
    else:
        raise Stub(f"Tile method {method or '(not saved)'} is not converted (Equal Sum and Smart Tile are not implemented)")
    _single(ctx, tool, p, body, "tile_binning returns pandas Interval bins, not Alteryx tile numbers", todo=True)
    p.todos.append("output fields named Tile_Num and Tile_SequenceNum (Alteryx's docs do not name them)")


def h_generate_rows(ctx, tool: Tool, p: ToolPlan) -> None:
    update = tool.flag("UpdateField")
    field = tool.text("UpdateField_Name") if update else tool.text("CreateField_Name")
    t = "" if update else tool.text("CreateField_Type")
    size = "" if update else tool.text("CreateField_Size")
    parts = {}
    for key in ("Init", "Cond", "Loop"):
        src = tool.text("Expression_" + key)
        em = _formula_expr(ctx, p, f"{field} ({key.lower()})", src, mode="row")
        if em is None:
            raise Stub(f"{key} expression not translated: {p.formulas[-1]['error']}")
        parts[key] = em.code
    ins = [a for a in ctx.input_assets(tool)]
    if None in ins:
        raise Stub("its input comes from a tool that produces no asset")
    src_df = "in0" if ins else "None"
    body = (f"return rt.generate_rows({src_df}, {field!r}, lambda df, rt: {parts['Init']}, lambda df, rt: {parts['Cond']}, "
            f"lambda df, rt: {parts['Loop']}, out_type={t or None!r}, size={size or None!r})")
    _single(ctx, tool, p, body, "generate_rows needs an upstream, evaluates plain Python and ends the loop silently on an error", ins=ins,
            notes=["Generate Rows -> rt.generate_rows: rows while the condition holds, an error or a loop that does not change the field fails the run"])


def h_find_replace(ctx, tool: Tool, p: ToolPlan) -> None:
    # anchors: Targets = the F input (records searched), Source = the R input (the find/replace lookup)
    f_in = _one_input(ctx, tool, "Targets") if ctx.input_assets(tool, "Targets") else _one_input(ctx, tool, "Find")
    r_in = _one_input(ctx, tool, "Source") if ctx.input_assets(tool, "Source") else _one_input(ctx, tool, "Replace")
    mode = {"FindAny": "any", "FindBegin": "start", "FindStart": "start", "FindWhole": "entire", "FindEntire": "entire"}.get(tool.text("FindMode"), None)
    if mode is None:
        raise Stub(f"Find mode {tool.text('FindMode')!r} is not converted")
    nocase = tool.flag("NoCase")
    whole = tool.flag("MatchWholeWord")
    if tool.text("ReplaceMode") == "Replace":
        call = f"replace_field={tool.text('ReplaceFoundField')!r}, replace_multiple={tool.flag('ReplaceMultipleFound')!r}"
    else:
        fields = [f.get("field") for f in tool.config.findall("ReplaceAppendFields/Field") if f.get("selected", "True").lower() == "true"]
        call = f"append_fields={fields!r}"
    _single(ctx, tool, p, f"return rt.find_replace(in0, in1, {tool.text('FieldSearch')!r}, {tool.text('FieldFind')!r}, {mode!r}, case_insensitive={nocase!r}, whole_word={whole!r}, {call})",
            "find_replace matches whole values only, case-sensitively, and has no append mode", ins=[f_in, r_in],
            notes=["Find Replace -> rt.find_replace: when several lookup rows match, the first in the R input's order wins (UNCONFIRMED)"
                   + ("; several finds in one text are replaced in one pass from left to right" if tool.flag("ReplaceMultipleFound") else "")])


def h_text_to_columns(ctx, tool: Tool, p: ToolPlan) -> None:
    field = tool.text("Field")
    delims = tool.attr("Delimeters", "value")
    n = tool.attr("NumFields", "value") or "1"
    # Split to rows is not a separate element in the saved XML: in all 59 Text To Columns tools of the public corpus,
    # split-to-columns saves ErrorHandling and RootName and split-to-rows saves neither (e.g. '\n' with one field, which
    # splits a downloaded file into lines). A SplitToRows element, if a version writes one, still wins.
    cfg = tool.config
    shape_rows = cfg is not None and cfg.find("ErrorHandling") is None and cfg.find("RootName") is None
    to_rows = tool.flag("SplitToRows") if (cfg is not None and cfg.find("SplitToRows") is not None) else shape_rows
    flags = int(tool.attr("Flags", "value") or "0")
    # an empty root name gives columns called 1, 2, 3 (public workflows then read [1])
    root = field if cfg is None or cfg.find("RootName") is None else tool.text("RootName").strip()
    # ErrorHandling: Last keeps the extra text in the last column; Warn and Ignore drop it; Error stops the run
    how = (tool.text("ErrorHandling") or "Last").lower()
    extra = "leave" if how == "last" else ("error" if how == "error" else "drop")
    if flags not in (0,):
        p.todos.append(f"Flags={flags}: the advanced options (ignore delimiters in quotes / single quotes / parentheses / "
                       "brackets, skip empty columns) are saved as bits whose values are not documented, so none is applied")
    _single(ctx, tool, p, f"return rt.text_to_columns(in0, {field!r}, {delims!r}, {int(n)}, to_rows={to_rows!r}, extra={extra!r}, root={root!r})",
            "text_to_columns treats a multi-character delimiter as a regex and names columns <field>_0..; Alteryx splits on each character and names them <root>1..N",
            notes=[f"Text To Columns -> rt.text_to_columns ({'rows' if to_rows else n + ' columns'}, delimiters {delims!r})"])


def h_regex(ctx, tool: Tool, p: ToolPlan) -> None:
    field = tool.text("Field")
    pattern = tool.attr("RegExExpression", "value")
    icase = tool.flag("CaseInsensitve", True)
    method = tool.text("Method")
    if method == "ParseComplex":
        outs = _names(tool, "ParseComplex/Field")
        types = [(f.get("field"), f.get("type"), f.get("size")) for f in tool.config.findall("ParseComplex/Field")]
        conv = "".join(f"\nout[{n!r}] = rt.convert_type(out[{n!r}], {t!r}, {s!r})" for n, t, s in types if t and not t.startswith(("V_", "String", "WString")))
        body = f"out = rt.regex_tool(in0, {field!r}, {pattern!r}, 'parse', case_insensitive={icase!r}, outputs={outs!r}){conv}\nreturn out"
    elif method == "Replace":
        body = (f"return rt.regex_tool(in0, {field!r}, {pattern!r}, 'replace', case_insensitive={icase!r}, "
                f"replace_with={tool.attr('Replace', 'expression')!r}, copy_unmatched={tool.flag('Replace/CopyUnmatched', True)!r})")
    elif method == "Match":
        body = f"return rt.regex_tool(in0, {field!r}, {pattern!r}, 'match', case_insensitive={icase!r}, match_field={tool.text('Match/Field') or field + '_Matched'!r})"
        if tool.flag("Match/ErrorUnmatched"):
            p.todos.append("'Error if not matched' is not applied")
    elif method == "ParseSimple":
        body = (f"return rt.regex_tool(in0, {field!r}, {pattern!r}, 'tokenize', case_insensitive={icase!r}, "
                f"tokenize_n={int(tool.attr('ParseSimple/NumFields', 'value') or 1)}, tokenize_to_rows={tool.flag('ParseSimple/SplitToRows')!r}, root={tool.text('ParseSimple/RootName') or field!r})")
    else:
        raise Stub(f"RegEx method {method!r} is not converted")
    _single(ctx, tool, p, body, "regex_parser is case-sensitive by default, matches from the start only and has no tokenize-to-columns",
            notes=[f"RegEx {method} -> rt.regex_tool (Python `re`; Alteryx uses Boost/Perl syntax, most patterns read the same; $1 groups rewritten)"])


def h_datetime(ctx, tool: Tool, p: ToolPlan) -> None:
    to_string = tool.flag("IsFrom")
    field = tool.text("InputFieldName")
    fmt = tool.text("Format")
    out = tool.text("OutputFieldName") or "DateTime_Out"
    lang = tool.text("Language") or "English"
    if lang.lower() != "english":
        raise Stub(f"DateTime tool language {lang} is not converted")
    from .runtime import tool_format, FormulaError
    try:
        tool_format(fmt)
    except FormulaError as e:
        raise Stub(f"format {fmt!r}: {e}") from None
    if "." in fmt and "Mon" in fmt:
        p.todos.append(f"format {fmt!r}: Alteryx accepts abbreviations with or without the dot ('Sept.'); Python needs the exact text")
    _single(ctx, tool, p, f"return rt.datetime_tool(in0, {field!r}, {fmt!r}, to_string={to_string!r}, out_field={out!r})",
            "datetime_parser uses strptime codes and turns bad values into NaT silently; Alteryx formats need translating",
            notes=[f"DateTime ({'to text' if to_string else 'from text'}, {fmt!r}) -> rt.datetime_tool; unparsed values are Null (Alteryx also warns)"])


def h_dynamic_rename(ctx, tool: Tool, p: ToolPlan) -> None:
    mode = tool.text("RenameMode")
    grid = tool.config.findall("Fields/Field")
    listed = [f.get("name") for f in grid if f.get("name") != "*Unknown"]
    fields = [f.get("name") for f in grid if f.get("name") != "*Unknown" and f.get("selected", "True").lower() != "false"]
    unknown = any(f.get("name") == "*Unknown" and f.get("selected", "True").lower() != "false" for f in grid)
    left = _one_input(ctx, tool, "Targets") if ctx.input_assets(tool, "Targets") else _one_input(ctx, tool, "Left") if ctx.input_assets(tool, "Left") else _one_input(ctx, tool)
    right_anchor = "Source" if ctx.input_assets(tool, "Source") else "Right"
    if mode == "Formula":
        em = _translate_or_stub(ctx, p, "(new name)", tool.text("Expression"), mode="meta")
        body = f"return rt.dynamic_rename_formula(in0, lambda df, rt: {em.code}, fields={fields!r}, types={_saved_types(ctx, tool)!r})"
        ins = [left]
    elif mode in ("FirstRow", "TakeFromFirstRow"):
        body = f"return rt.dynamic_rename(in0, 'firstrow', fields={fields!r})"
        ins = [left]
    elif mode in ("Add", "Remove"):
        kind = (tool.text("AddPrefixSuffix/Type") or tool.text("RemovePrefixSuffix/Type") or "Prefix").lower()
        text = tool.text("AddPrefixSuffix/Text") if mode == "Add" else (tool.text("RemovePrefixSuffix/Text") or tool.text("AddPrefixSuffix/Text"))
        rmode = ("add" if mode == "Add" else "remove") + kind
        body = f"return rt.dynamic_rename(in0, {rmode!r}, prefix={text!r}, suffix={text!r}, fields={fields!r})"
        ins = [left]
    elif mode in ("AddPrefix", "AddSuffix", "RemovePrefix", "RemoveSuffix"):
        body = f"return rt.dynamic_rename(in0, {mode!r}, prefix={tool.text('Prefix')!r}, suffix={tool.text('Suffix')!r}, fields={fields!r})"
        ins = [left]
    elif mode == "RightInputRows":
        right = _one_input(ctx, tool, right_anchor)
        body = f"return rt.dynamic_rename(in0, 'rightinputrows', fields={fields!r}, right=in1, old_col={tool.text('NamesFromRows/OldName')!r}, new_col={tool.text('NamesFromRows/NewName')!r})"
        ins = [left, right]
    elif mode == "RightInputMetadata":
        right = _one_input(ctx, tool, right_anchor)
        body = "return rt.dynamic_rename(in0, 'rightinputmetadata', right=in1)"
        ins = [left, right]
    else:
        raise Stub(f"Dynamic Rename mode {mode or '(not saved)'} is not converted")
    if unknown:  # the *Unknown row: fields new upstream are renamed too, unselected listed fields are not (decided at run time)
        body = body.replace(f"fields={fields!r}", f"fields={fields!r} + rt.unknown_fields(in0, {listed!r})")
    _single(ctx, tool, p, body, "dynamic_rename's first-row mode does not name Null headers Field_<n> as Alteryx does; the right-input modes need the Alteryx mapping", ins=ins,
            notes=[f"Dynamic Rename ({mode}) -> rt.dynamic_rename"])


def h_dynamic_input(ctx, tool: Tool, p: ToolPlan) -> None:
    mode = tool.text("Mode")
    if mode != "ReadList":
        raise Stub(f"Dynamic Input mode {mode or '(not saved)'} (modify SQL query) is not converted")
    tmpl = tool.text("InputConfiguration/Configuration/File")
    if not re.search(r"\.(csv|txt)$", tmpl or "", re.I):
        raise Stub(f"Dynamic Input with a template other than CSV ({tmpl!r}) is not converted")
    field = tool.text("ReadList_Field")
    kind = tool.text("ReadList_Type") or "Path"
    if kind != "Path":
        raise Stub(f"Dynamic Input 'change {kind}' is not converted (only full paths from a field)")
    delim = tool.text("InputConfiguration/Configuration/FormatSpecificOptions/Delimeter") or ","
    p.connections.append(tmpl)
    _single(ctx, tool, p, f"return rt.dynamic_input_list(in0[{field!r}].tolist(), {delim!r})",
            "no registry component reads a list of files named by a field", todo=True)
    p.todos.append("each path is read as CSV text (all fields text, like the template); paths must exist on the Dagster host")


# ---------------------------------------------------------------- developer tools

def _notebook_code(tool: Tool) -> str:
    raw = tool.text("Notebook")
    if not raw:
        return ""
    try:
        nb = json.loads(raw)
        if isinstance(nb, dict) and "#cdata-section" in nb:
            nb = json.loads(nb["#cdata-section"])
    except json.JSONDecodeError:
        return ""
    cells = []
    for c in nb.get("cells", []):
        if c.get("cell_type") == "code":
            src = c.get("source", "")
            src = "".join(src) if isinstance(src, list) else src
            lines = [ln for ln in src.splitlines() if not ln.strip().startswith(("%", "!"))]
            cells.append("\n".join(lines))
    return "\n\n".join(cells).strip()


def h_python_tool(ctx, tool: Tool, p: ToolPlan) -> None:
    code = _notebook_code(tool)
    if not code:
        raise Stub("Python tool with no code saved in the workflow")
    ins = [a for a in ctx.input_assets(tool)]
    if None in ins:
        raise Stub("an input comes from a tool that produces no asset")
    anchors = _used_anchors(ctx, tool) or ["Output1"]
    nums = {a: int(re.sub(r"\D", "", a) or "1") for a in anchors}
    names = {a: ctx.asset_name(tool, a) for a in anchors}
    p.outputs.update(names)
    frames = "[" + ", ".join(f"in{i}" for i in range(len(ins))) + "]"
    body = f"_out = rt.run_python_tool({code!r}, {frames})\nres = {{a: _out[n] for a, n in {nums!r}.items() if n in _out}}"
    p.python.append(PyAsset(list(names.values())[0], _py_multi(ctx, tool, names, ins, body)))
    p.status = P.PYTHON_TODO
    p.python_reason = "the tool's own Python code; a shim stands in for `ayx.Alteryx` (read/write)"
    p.todos.append("the notebook's code runs with an Alteryx.read/write shim: install its packages in the project and check any Alteryx.* call other than read/write")


def h_r_tool(ctx, tool: Tool, p: ToolPlan) -> None:
    script = tool.text("RScript")
    ins = [a for a in ctx.input_assets(tool)]
    if len(ins) != 1 or ins[0] is None:
        raise Stub(f"R tool with {len(ins)} inputs: the registry's r_script takes one")
    outs = set(re.findall(r"write\.Alteryx\([^,]+,\s*(\d+)", script))
    if len(outs - {"1"}) > 0:
        raise Stub("R tool writes to an output other than 1")
    name = ctx.asset_name(tool, "Output")
    p.outputs["Output"] = name
    shim = ('read.Alteryx <- function(name, mode = "data.frame", ...) df\n'
            'write.Alteryx <- function(data, source = 1, ...) assign("out_df", as.data.frame(data), envir = .GlobalEnv)\n')
    p.registry = ["r_script"]
    p.docs.append(YamlDoc("RScriptComponent", {**_common(ctx, tool, name, p), "upstream_asset_key": ins[0], "script": shim + script}))
    p.todos.append("R tool -> r_script with read.Alteryx/write.Alteryx shims: needs Rscript and the arrow R package on the host, and the script's own packages")
    p.status = P.COMPONENT_TODO


def h_run_command(ctx, tool: Tool, p: ToolPlan) -> None:
    prog = tool.text("ProgramName")
    if not prog:
        raise Stub("Run Command with no program")
    wfile = tool.text("OutputConfiguration/Configuration/File") or None
    rfile = tool.text("InputConfiguration/Configuration/File") or None
    ins = [a for a in ctx.input_assets(tool)]
    if None in ins:
        raise Stub("its input comes from a tool that produces no asset")
    env = "ALTERYX_RUNCMD_" + slug(tool.tool_id, 10).upper() + "_ARGS"
    has_args = bool(tool.text("Arguments").strip())
    body = (f"import os\nreturn rt.run_command({prog!r}, os.environ.get({env!r}, '') , working_dir={tool.text('WorkingDir') or None!r}, "
            f"write_df={'in0' if ins and wfile else 'None'}, write_path={wfile!r}, read_path={rfile!r})")
    _single(ctx, tool, p, body, "shell_command_asset passes a command string, not the tool's write-source / run / read-results sequence", ins=ins[:1], todo=True)
    p.todos.append(f"Run Command runs {prog!r} on the Dagster host (no shell)" + (f"; its arguments are not copied (they may hold credentials): set {env}" if has_args else ""))
    if has_args:
        p.env.append(env)


def h_detour(ctx, tool: Tool, p: ToolPlan) -> None:
    right = tool.flag("DetourRight")
    ins = ctx.data_connections(tool)
    p.status = P.PASSTHROUGH
    if ins:
        ctx.alias[(tool.tool_id, "Right" if right else "Left")] = (ins[0].origin, ins[0].origin_anchor)
    ctx.inactive.add((tool.tool_id, "Left" if right else "Right"))
    p.notes.append(f"Detour (saved setting: records go {'right' if right else 'left'}): that anchor forwards the input; the other branch gets no records, so its tools do not run (as in Alteryx). An app question that flips it is not converted")


def h_detour_end(ctx, tool: Tool, p: ToolPlan) -> None:
    p.status = P.PASSTHROUGH
    for c, a in ctx.inputs(tool):
        if a is not None:
            ctx.alias[(tool.tool_id, "Output")] = (c.origin, c.origin_anchor)
            break
    p.notes.append("Detour End: forwards whichever detour branch produced data")


def h_message(ctx, tool: Tool, p: ToolPlan) -> None:
    from .tools import _passthrough
    if tool.short == "Message" and ctx.wf.outputs_of(tool.tool_id):
        # the Message tool passes its records through unchanged (its message goes to the results log)
        _passthrough(ctx, tool, p, "Message tool: its records pass through unchanged; the message itself is not reproduced (log it from the downstream asset if needed)")
        return
    p.status = P.DROPPED
    p.notes.append("Message / Test tool: no output; reproduce a check that stops the run as a Dagster asset check")


# The stock Cleanse macro saves its answers under the names of its interface tools. What each one is: the labels and formulas
# inside Cleanse.yxmc.
_CLEANSE = {"Check Box (84)": "replace_null_str", "Check Box (117)": "replace_null_num", "Check Box (15)": "trim", "Check Box (109)": "collapse_ws",
            "Check Box (122)": "remove_all_ws", "Check Box (53)": "remove_letters", "Check Box (58)": "remove_numbers", "Check Box (70)": "remove_punct"}
_CLEANSE_KNOWN = {*_CLEANSE, "List Box (11)", "Check Box (77)", "Drop Down (81)", "Check Box (135)", "Check Box (136)"}


def h_cleanse_macro(ctx, tool: Tool, p: ToolPlan) -> None:
    vals = {v.get("name", ""): (v.text or "").strip() for v in tool.config.findall("Value")}
    on = {k: v.lower() == "true" for k, v in vals.items()}
    fields = re.findall(r'"([^"]+)"', vals.get("List Box (11)", ""))
    opts = {arg: on[k] for k, arg in _CLEANSE.items() if k in on}
    if on.get("Check Box (77)"):
        case = vals.get("Drop Down (81)", "").lower()
        if case in ("upper", "lower", "title"):
            opts["case"] = case
        else:
            p.todos.append(f"Data Cleansing modify case is on with {vals.get('Drop Down (81)', '')!r}: not upper, lower or title, so it is not applied")
    rows, cols = on.get("Check Box (135)", False), on.get("Check Box (136)", False)
    if rows and cols:
        opts["remove_null_rows"] = opts["remove_null_cols"] = True
    elif rows or cols:
        p.todos.append("Data Cleansing removes either the rows or the columns that are all Null, and the saved option does not say which: "
                       "set remove_null_rows or remove_null_cols in rt.data_cleansing")
    if "List Box (11)" not in vals:
        p.todos.append("the fields to cleanse are not saved: every field is cleansed")
    other = sorted(set(vals) - _CLEANSE_KNOWN)
    if other:
        p.todos.append(f"Data Cleansing has options this converter does not know ({', '.join(other)}): not applied")
    default = {"replace_null_str": True, "replace_null_num": True, "trim": True}
    args = "".join(f", {k}={v!r}" for k, v in opts.items() if v != default.get(k, False))
    _single(ctx, tool, p, f"return rt.data_cleansing(in0, {fields!r}{args})" if "List Box (11)" in vals else f"return rt.data_cleansing(in0, list(in0.columns){args})",
            "data_cleansing (registry) works on every row of its own upstream asset in another option order", todo=bool(p.todos),
            notes=[f"Data Cleansing of {', '.join(fields) or 'no field'}: " + (", ".join(k for k in {**default, **opts} if {**default, **opts}[k]) or "no option on")])


def h_xml_parse(ctx, tool: Tool, p: ToolPlan) -> None:
    field, element = (tool.text("XMLField") or "").strip(), (tool.text("XMLElement") or "").strip()
    if not field:
        raise Stub("XML Parse with no field saved")
    root, child, outer = (tool.flag(n) for n in ("ParseRoot", "ChildValues", "OuterXML"))
    _single(ctx, tool, p, f"return rt.xml_parse(in0, {field!r}, {element or None!r}, parse_root={root!r}, child_values={child!r}, outer_xml={outer!r}, ignore_errors={tool.flag('IgnoreErrors')!r})",
            "xml_parser (registry) maps named paths to columns; XML Parse names the fields after what it finds",
            notes=[f"XML Parse ({'the root' if root or not element else element} of {field}{', child values' if child else ''}{', outer XML' if outer else ''}) -> rt.xml_parse; a repeated child is numbered from _2"])


def h_select_records(ctx, tool: Tool, p: ToolPlan) -> None:
    vals = [(v.text or "") for v in tool.config.findall("Value")]
    rng = next((v for v in vals if re.fullmatch(r"[\d\s+\-,\r\n]+", v or "") and re.search(r"\d", v)), None)
    if rng is None:
        raise Stub("Select Records ranges not found in the macro's values")
    _single(ctx, tool, p, f"return rt.select_records(in0, {rng!r})", "sample's range method takes one range; Select Records takes a list",
            notes=[f"Select Records ({' '.join(rng.split())}) -> rt.select_records"])


HANDLERS_MORE = {
    "Download": h_download, "MongoInput": h_mongo_input, "JSONParse": h_json_parse,
    "AlteryxSelect": h_select, "Select": h_select, "DynamicSelect": h_dynamic_select, "AutoField": h_autofield,
    "Filter": h_filter, "Formula": h_formula, "MultiFieldFormula": h_multi_field, "MultiRowFormula": h_multi_row,
    "Sample": h_sample, "Sort": h_sort, "Unique": h_unique, "RecordID": h_record_id,
    "Join": h_join, "JoinMultiple": h_join_multiple, "Union": h_union, "AppendFields": h_append,
    "Summarize": h_summarize, "CrossTab": h_crosstab, "Transpose": h_transpose, "RunningTotal": h_running_total,
    "Tile": h_tile, "GenerateRows": h_generate_rows, "FindReplace": h_find_replace, "XMLParse": h_xml_parse,
    "TextToColumns": h_text_to_columns, "RegEx": h_regex, "DateTime": h_datetime,
    "DynamicRename": h_dynamic_rename, "DynamicInput": h_dynamic_input,
    "JupyterCode": h_python_tool, "R": h_r_tool, "RunCommand": h_run_command,
    "Detour": h_detour, "DetourEnd": h_detour_end, "Message": h_message, "Test": h_message,
}
