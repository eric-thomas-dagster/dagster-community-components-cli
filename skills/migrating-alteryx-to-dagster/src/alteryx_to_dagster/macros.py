"""Batch and iterative macros: the macro's body becomes a Python module the calling asset runs.

Alteryx runs a batch macro once per record of its Control input (each control field value replaces a value in the
macro's tools through an Action) and unions the outputs; it runs an iterative macro over and over, feeding what reaches
its Iteration output back into its Iteration input until nothing does. A Dagster asset is one computation, so the
macro's tools are converted in "macro mode": every tool becomes a plain function (registry components are written as the
equivalent pandas / alteryx_rt code), and a `build(cp)` factory returns `run(inputs, context)` that calls them in order.
The calling asset hands `rt.run_batch_macro` / `rt.run_iterative_macro` that factory.

Control parameters: before converting, each value an Action fills from a control parameter is set to a marker
(ZZCP<n>ZZ). In the generated code the marker inside a string literal becomes string concatenation with cp[n] (the
control field's value as text, as Alteryx passes it); a bare marker (a numeric slot) becomes rt.cp_number(cp[n]).
"""
from __future__ import annotations

import copy
import io
import keyword
import re
import textwrap
import tokenize
import xml.etree.ElementTree as ET
from pathlib import Path

from . import plan as P
from .model import Tool, Workflow, slug

MARK = "ZZCP{}ZZ"
_MARK_RE = re.compile(r"ZZCP(\d+)ZZ")


class MacroError(Exception):
    pass


def _set_dest(tools: dict[str, Tool], dest: str, value: str) -> str | None:
    """Set an Action destination (<tool>/<path>[/@attr]) to `value`; returns an error text or None."""
    target_id, _, path = dest.partition("/")
    t = tools.get(target_id)
    if t is None:
        return f"action destination {dest} names no tool"
    attr = None
    m = re.match(r"^(.*?)/?@([A-Za-z_][\w.-]*)$", path)
    if m:
        path, attr = m.group(1), m.group(2)
    el = t.config.find(path) if path else t.config
    if el is None:
        return f"action destination {dest} not found in tool {target_id}"
    if attr:
        el.set(attr, value)
    else:
        el.text = value
    return None


def _get_dest(tools: dict[str, Tool], dest: str):
    """The current text of an Action destination, or None."""
    target_id, _, path = dest.partition("/")
    t = tools.get(target_id)
    if t is None:
        return None
    attr = None
    m = re.match(r"^(.*?)/?@([A-Za-z_][\w.-]*)$", path)
    if m:
        path, attr = m.group(1), m.group(2)
    el = t.config.find(path) if path else t.config
    if el is None:
        return None
    return el.get(attr) if attr else (el.text or "")


def replace_text(a: ET.Element) -> str:
    """The substring an Update Value action with Replace checked replaces ('Replace a specific string')."""
    rep = a.find("Replace")
    return (a.findtext("ReplaceText") or (rep.text if rep is not None else "") or a.findtext("Find") or "").strip()


def apply_value(tools: dict[str, Tool], a: ET.Element, dest: str, value: str) -> str | None:
    """Apply an Update Value action: the whole destination, or (Replace checked) every occurrence of the
    ReplaceText substring. Returns an error text or None."""
    rep = a.find("Replace")
    if rep is not None and rep.get("value", "").lower() == "true":
        find = replace_text(a)
        cur = _get_dest(tools, dest)
        if not find or cur is None or find not in cur:
            return f"the action replaces {find!r} in {dest}, which is not saved or not found there"
        return _set_dest(tools, dest, cur.replace(find, value))
    return _set_dest(tools, dest, value)


def control_params(root: ET.Element) -> list[str]:
    names = [c.findtext("Name") or "" for c in root.findall("Properties/RuntimeProperties/BatchMacro/ControlParams/ControlParam")]
    if not names:
        names = [q.findtext("Name") or "" for q in root.iter("Question") if (q.findtext("Type") or "") == "ControlParam"]
    return [n for n in names if n]


def question_tool(m: Workflow, tool_id: str) -> str:
    """The question an Action's ToolId stands for: the ToolId names the Action tool, and the question (Control
    Parameter, Numeric Up Down, ...) is the tool wired into it. A ToolId that is itself the question is returned as is."""
    for c in m.connections:
        if c.dest == tool_id:
            return c.origin
    return tool_id


def _is_plain_update(a: ET.Element) -> bool:
    """Update Value, or a Dynamic action whose expression is just the question's value ({{INPUT}})."""
    typ = a.findtext("Type") or ""
    return typ == "UpdateValue" or (typ == "Dynamic" and (a.findtext("Expression") or "").strip() == "{{INPUT}}")


def mark_control_actions(m: Workflow, root: ET.Element) -> tuple[list[str], list[str]]:
    """Replace every value a control parameter fills by its marker. Returns (control parameter names, problems)."""
    names = control_params(root)
    qtool = {}
    for q in root.iter("Question"):
        tid = q.find("ToolId")
        if tid is not None and (q.findtext("Type") or "") == "ControlParam":
            qtool[tid.get("value", "")] = q.findtext("Name") or ""
    tools = m.by_id()
    problems = []
    for a in root.iter("Action"):
        tid = a.find("ToolId")
        raw = tid.get("value", "") if tid is not None else ""
        qname = qtool.get(raw) or qtool.get(question_tool(m, raw))
        if qname is None:
            continue
        if qname not in names:
            names.append(qname)
        mark = MARK.format(names.index(qname))
        typ = a.findtext("Type") or ""
        dest = a.findtext("Destination") or ""
        rep = a.find("Replace")
        if not _is_plain_update(a):
            problems.append(f"control parameter {qname!r} drives a {typ or '?'} action on {dest or '?'} (only Update Value and a plain {{{{INPUT}}}} update are converted)")
            continue
        err = apply_value(tools, a, dest, mark)
        if err:
            problems.append(err)
    return names, problems


# ---------------------------------------------------------------- registry components written as code (macro mode)

def _ins_of(doc) -> list[str]:
    a = doc.attributes
    if "upstream_asset_keys" in a:
        return list(a["upstream_asset_keys"])
    out = [a["upstream_asset_key"]] if a.get("upstream_asset_key") else []
    if a.get("upstream_right_key"):
        out.append(a["upstream_right_key"])
    return out


def doc_code(doc, pkg: str) -> str:
    """Body (using in0, in1, ...) that does what the registry component does with these attributes."""
    a = doc.attributes
    c = doc.component
    if c == "FilterComponent":
        neg = "~" if a.get("negate") else ""
        return f"df = in0\nmask = {a['condition']}\nreturn df[{neg}mask].reset_index(drop=True)"
    if c == "FormulaComponent":
        lines = ["df = in0.copy()"] + [f"df[{k!r}] = {v}" for k, v in a["expressions"].items()] + ["return df"]
        return "\n".join(lines)
    if c == "SelectColumnsComponent":
        lines = ["df = in0"]
        if a.get("columns"):
            lines.append(f"df = df[[c for c in {list(a['columns'])!r} if c in df.columns]]")
        if a.get("drop_columns"):
            lines.append(f"df = df.drop(columns=[c for c in {list(a['drop_columns'])!r} if c in df.columns])")
        if a.get("rename"):
            lines.append(f"df = df.rename(columns={dict(a['rename'])!r})")
        return "\n".join(lines + ["return df.reset_index(drop=True)"])
    if c == "SortComponent":
        return (f"return in0.sort_values({list(a['by'])!r}, ascending={list(a['ascending_per_column'])!r}, kind='mergesort', "
                "na_position='first').reset_index(drop=True)")
    if c == "UniqueDedupComponent":
        sub = list(a.get("subset") or []) or None
        if a.get("output_mode") == "duplicates":
            return f"return in0[in0.duplicated(subset={sub!r}, keep='first')].reset_index(drop=True)"
        return f"return in0.drop_duplicates(subset={sub!r}, keep='first').reset_index(drop=True)"
    if c == "SampleComponent":
        n, m = int(a["sample_size"]), a["method"]
        return {"head": f"return in0.head({n}).reset_index(drop=True)", "tail": f"return in0.tail({n}).reset_index(drop=True)",
                "skip_head": f"return in0.iloc[{n}:].reset_index(drop=True)",
                "every_nth": f"return in0.iloc[::{n}].reset_index(drop=True)"}[m]
    if c == "RecordIdComponent":
        return f"df = in0.copy()\ndf[{a['output_column']!r}] = range({int(a.get('start', 1))}, {int(a.get('start', 1))} + len(df))\nreturn df"
    if c == "DataframeUnion":
        frames = "[" + ", ".join(f"in{i}" for i in range(len(a["upstream_asset_keys"]))) + "]"
        if a.get("join") == "inner" and a.get("mode") != "by_position":
            return f"return pd.concat({frames}, join='inner', ignore_index=True)"
        return f"return rt.union({frames}, by_position={a.get('mode') == 'by_position'!r})"
    if c == "CrossJoinComponent":
        return "return in0.reset_index(drop=True).merge(in1.reset_index(drop=True), how='cross')"
    if c == "CountRecordsComponent":
        return f"return pd.DataFrame({{{a.get('count_column', 'Count')!r}: [len(in0)]}})"
    if c == "InlineDataframeComponent":
        body = f"df = pd.DataFrame({a['rows']!r}, columns={a['columns']!r})"
        if a.get("dtypes"):
            body += f"\nfor _c, _t in {dict(a['dtypes'])!r}.items():\n    df[_c] = df[_c].astype(_t)"
        return body + "\nreturn df"
    if c == "DataframeFromCsvComponent":
        return (f"return rt.read_delimited({a['file_path']!r}, {a.get('delimiter', ',')!r}, header=True, nrows={a.get('nrows')!r})")
    if c == "DataframeFromExcelComponent":
        return f"return rt.read_excel_path({a['file_path']!r}, {a.get('sheet_name', 0)!r}, {a.get('nrows')!r})"
    if c == "FileIngestionComponent":
        reader = "read_parquet" if a.get("format") == "parquet" else "read_json"
        return f"return pd.{reader}(rt.expand_path({a['file_path']!r}))"
    if c == "DataframeFromYxdbComponent":
        return f"return rt.read_yxdb(rt.expand_path({a['file_path']!r}), nrows={a.get('nrows')!r})"
    if c in ("DataframeToCsvComponent", "DataframeToExcelComponent", "DataframeToParquetComponent"):
        fmt = {"DataframeToCsvComponent": "csv", "DataframeToExcelComponent": "xlsx", "DataframeToParquetComponent": "parquet"}[c]
        return (f"rt._write_frame(in0, rt.expand_path({a['file_path']!r}), {fmt!r}, sheet={a.get('sheet_name')!r}, "
                f"delimiter={a.get('delimiter', ',')!r})\nreturn in0")
    if c == "DataframeToTableComponent":
        op = a.get("operation", "insert")
        if op != "insert":
            raise MacroError(f"database {op} inside a macro is not converted")
        return (f"import os, sqlalchemy\n_eng = sqlalchemy.create_engine(os.environ[{a['database_url_env_var']!r}])\n"
                f"_sch, _, _tb = str({a['table']!r}).rpartition('.')  # DB.SCHEMA.TABLE: the last part is the table\n"
                f"in0.to_sql(_tb, _eng, schema=_sch.split('.')[-1] or None, if_exists={a.get('if_exists', 'replace')!r}, index=False)\n"
                "return in0")
    if c == "DataframeFromSqlComponent":
        return (f"import os, sqlalchemy\nreturn pd.read_sql({a['query']!r}, sqlalchemy.create_engine(os.environ[{a['database_url_env_var']!r}]))")
    if c == "MongodbReaderComponent":
        return (f"import os, pymongo\n_cl = pymongo.MongoClient(os.environ[{a['connection_string_env_var']!r}])\n"
                f"_docs = list(_cl[{a['database']!r}][{a['collection']!r}].find({a.get('query') or {}!r}, {a.get('projection')!r}).limit({int(a.get('limit') or 0)}))\n"
                "df = pd.DataFrame(_docs)\nif '_id' in df.columns:\n    df['_id'] = df['_id'].astype(str)\nreturn df")
    raise MacroError(f"registry component {c} has no macro-mode equivalent")


def _ident(name: str) -> str:
    s = re.sub(r"\W", "_", name)
    return ("_" + s) if (s[:1].isdigit() or keyword.iskeyword(s)) else s


# ---------------------------------------------------------------- markers in generated code

def _lit_with_marks(text: str) -> str:
    """A string literal (source text) holding markers -> an expression concatenating its pieces with cp[n]."""
    import ast
    prefix = re.match(r"^[A-Za-z]*", text).group(0).lower()
    if "f" in prefix or "b" in prefix:
        raise MacroError("a control parameter lands inside an f-string or bytes literal")
    value = ast.literal_eval(text)
    parts = []
    pos = 0
    for mm in _MARK_RE.finditer(value):
        if mm.start() > pos:
            parts.append(repr(value[pos:mm.start()]))
        parts.append(f"cp[{mm.group(1)}]")
        pos = mm.end()
    if pos < len(value):
        parts.append(repr(value[pos:]))
    return parts[0] if len(parts) == 1 else "(" + " + ".join(parts) + ")"


def substitute_marks(src: str) -> str:
    if not _MARK_RE.search(src):
        return src
    toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    lines = src.splitlines(keepends=True)
    offs = [0]
    for ln in lines:
        offs.append(offs[-1] + len(ln))
    edits = []
    for t in toks:
        if not _MARK_RE.search(t.string):
            continue
        a = offs[t.start[0] - 1] + t.start[1]
        b = offs[t.end[0] - 1] + t.end[1]
        if t.type == tokenize.STRING:
            edits.append((a, b, _lit_with_marks(t.string)))
        elif t.type == tokenize.NAME and _MARK_RE.fullmatch(t.string):
            edits.append((a, b, f"rt.cp_number(cp[{_MARK_RE.fullmatch(t.string).group(1)}])"))
        elif t.type == tokenize.COMMENT:
            continue
        else:
            raise MacroError(f"a control parameter lands in generated code as {tokenize.tok_name[t.type]} {t.string[:40]!r}")
    for a, b, new in sorted(edits, reverse=True):
        src = src[:a] + new + src[b:]
    return src


# ---------------------------------------------------------------- the module

def build_module(mctx, macro_name: str, inputs: dict[str, str], outputs: dict[str, str]) -> str:
    """Source of a module with build(cp) -> run(inputs, context) for the macro converted in macro mode (mctx).
    inputs: Macro Input name -> asset name inside the macro; outputs: Macro Output name -> asset name."""
    blocking = [p for p in mctx.plans.values() if p.status in (P.STUB, P.UNSUPPORTED)]
    if blocking:
        raise MacroError("tools in the macro are not converted: " + "; ".join(f"{p.tool} ({p.tool_id}): {p.notes[-1] if p.notes else ''}"[:200] for p in blocking[:4]))
    funcs, calls = [], []
    for p in mctx.plans.values():
        for a in p.python:
            funcs.append(a.source.rstrip())
        for d in p.docs:
            body = doc_code(d, mctx.pkg)
            fn = _ident(d.attributes["asset_name"])
            ins = _ins_of(d)
            args = ", ".join(["context"] + [f"in{i}" for i in range(len(ins))])
            funcs.append(f"def {fn}({args}):\n" + textwrap.indent(body, "    "))
            mctx.macro_steps.append((fn, ins, {d.attributes["asset_name"]: None}))
    for fn, ins, outs in mctx.macro_steps:
        args = ", ".join(["context"] + [f"f[{a!r}]" for a in ins])
        if list(outs.values()) == [None]:
            calls.append(f"f[{next(iter(outs))!r}] = {fn}({args})")
        else:
            calls.append("\n".join([f"_r = {fn}({args})"] + [f"f[{n!r}] = _r.get({anc!r})" for n, anc in outs.items()]))
    order = _order_calls(mctx.macro_steps, set(inputs.values()))
    calls = [calls[i] for i in order]
    names_of: dict[str, list[str]] = {}
    for name, asset in inputs.items():  # a Macro Input is keyed by its name and by its abbreviation: take whichever the caller passed
        names_of.setdefault(asset, []).append(name)
    seed = "\n".join(f"f[{asset!r}] = next((inputs[k] for k in {names!r} if inputs.get(k) is not None), None)" for asset, names in names_of.items())
    ret = "{" + ", ".join(f"{name!r}: f.get({asset!r})" for name, asset in outputs.items()) + "}"
    inner = "\n\n".join(funcs) + "\n\ndef run(inputs, context=None):\n" + textwrap.indent(
        "f = {}\n" + seed + "\n" + "\n".join(calls) + f"\nreturn {ret}", "    ") + "\n\nreturn run"
    inner = substitute_marks(inner)
    head = textwrap.dedent(f'''\
        """Alteryx macro {macro_name}, converted for the asset that calls it (rt.run_batch_macro / rt.run_iterative_macro).

        Generated by alteryx-to-dagster: every tool of the macro is a function below; build(cp) binds the control
        parameter values (cp[n], text) and returns run(inputs, context), which runs the tools in order.
        """
        import pandas as pd

        from {mctx.pkg} import alteryx_rt as rt


        def build(cp=()):
        ''')
    return head + textwrap.indent(inner, "    ") + "\n"


def _order_calls(steps, seeded: set[str]) -> list[int]:
    """Steps in dependency order (the plans are already topological; this guards multi-output steps)."""
    have = set(seeded)
    pending = list(range(len(steps)))
    order = []
    while pending:
        nxt = [i for i in pending if all(a in have or not any(a in s[2] for s in steps) for a in steps[i][1])]
        if not nxt:
            order.extend(pending)
            break
        for i in nxt:
            order.append(i)
            have.update(steps[i][2])
            pending.remove(i)
    return order


def convert_macro(call: Tool, path: Path, root: ET.Element, m: Workflow, kind: str, pkg: str, wslug: str, search_dirs: list[Path]):
    """Convert macro `m` for `call`. Returns (module source, info dict); raises MacroError."""
    from .convert import _apply_actions, convert_workflow
    m = copy.deepcopy(m)
    cps, problems = (mark_control_actions(m, root) if kind == "batch" else ([], []))
    applied, more = _apply_actions(m, root, call)
    problems += more
    if problems:
        raise MacroError("; ".join(problems))
    mslug = f"{wslug}_m{slug(call.tool_id.replace('.', '_'))}"
    mctx, _ = convert_workflow(m, pkg, mslug, [path.parent] + search_dirs, macro_mode=True)
    ins, outs = {}, {}
    for t in m.tools:
        if t.short == "MacroInput":
            p = mctx.plans.get(t.tool_id)
            for nm in filter(None, {t.text("Name") or "Input", t.text("Abbrev")}):
                ins[nm] = p.outputs.get("Output") if p else None
        elif t.short == "MacroOutput":
            src = mctx.input_assets(t)
            if src and src[0]:
                for nm in filter(None, {t.text("Name") or "Output", t.text("Abbrev")}):
                    outs[nm] = src[0]
    if any(v is None for v in ins.values()):
        raise MacroError("a Macro Input of the macro was not converted")
    src = build_module(mctx, path.name, ins, outs)
    info = {"control_params": cps, "inputs": list(ins), "outputs": list(outs), "applied": applied, "mctx": mctx,
            "deps": set(mctx.deps), "env": sorted({e for p in mctx.plans.values() for e in p.env}),
            "extra_files": dict(mctx.extra_files)}
    return src, info
