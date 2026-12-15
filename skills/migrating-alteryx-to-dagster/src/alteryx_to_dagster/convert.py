"""Convert Alteryx workflows to a Dagster project.

One asset per tool output that is used (Filter True and False, Join Left/Join/Right, Unique/Duplicates are separate assets),
a registry component (YAML) wherever one reproduces the tool, a Python asset (calling the generated `alteryx_rt` module)
where none does, and a loud stub (fails with ALTERYX-CAVEAT) for what is not converted. Every tool gets a status and a
report row; nothing is dropped silently.
"""
from __future__ import annotations

import copy
import json
import re
import textwrap
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

import yaml

from . import plan as P
from .loader import WorkflowError, load, load_bundle
from .model import Connection, Tool, Workflow, slug
from .plan import PyAsset, ToolPlan, YamlDoc

from . import registry_version as RV
from .registry_version import REGISTRY_MIN  # noqa: F401  (re-exported)
# runtime.py plus every runtime_<area>.py module (reporting, spatial, ...), concatenated into the generated alteryx_rt.py
RUNTIME_SOURCE = "\n\n".join(f.read_text(encoding="utf-8") for f in [Path(__file__).parent / "runtime.py",
                                                                        *sorted(Path(__file__).parent.glob("runtime_*.py"))])

# Anchors each tool type writes, in order (the first is the primary output). Unlisted tools: "Output".
OUTPUT_ANCHORS = {
    "Filter": ["True", "False"], "Join": ["Join", "Left", "Right"], "Unique": ["Unique", "Duplicates"],
    "DateTime": ["Output"], "Detour": ["Left", "Right"], "LockInFilter": ["True", "False"],
}
ANCHOR_SUFFIX = {"True": "", "Join": "", "Unique": "", "Output": "", "False": "_false", "Left": "_left", "Right": "_right", "Duplicates": "_dup"}


@dataclass
class Ctx:
    wf: Workflow
    pkg: str
    wslug: str
    plans: dict[str, ToolPlan] = field(default_factory=dict)
    by_id: dict[str, Tool] = field(default_factory=dict)
    alias: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)  # passthrough (tool, anchor) -> upstream (tool, anchor)
    constants: dict[str, tuple[str, bool]] = field(default_factory=dict)
    search_dirs: list[Path] = field(default_factory=list)
    macro_depth: int = 0
    deps: set[str] = field(default_factory=set)  # extra pip requirements of the generated project
    files: list[str] = field(default_factory=list)  # local files the workflow reads (for the data directory note)
    indb: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)  # In-DB (tool, anchor) -> (SQL, connection)
    # (tool, anchor) pairs that send no records when Alteryx runs: tools in a disabled container, the Detour branch not
    # taken, and everything fed only by those. anchor "*" means every anchor of the tool.
    inactive: set[tuple[str, str]] = field(default_factory=set)
    yxdb_outputs: list[str] = field(default_factory=list)  # .yxdb paths this workflow writes (as Parquet)
    macro_mode: bool = False  # converting the body of a batch/iterative macro: plain functions (macros.py)
    macro_steps: list = field(default_factory=list)  # (function, input assets, {asset: anchor|None}) in macro mode
    extra_files: dict[str, str] = field(default_factory=dict)  # file name -> source, written next to python_assets.py

    def is_inactive(self, c: Connection) -> bool:
        return (c.origin, "*") in self.inactive or (c.origin, c.origin_anchor) in self.inactive

    def data_connections(self, tool: Tool) -> list[Connection]:
        """Connections that carry records into the tool: not interface wiring (Action / Question anchors)."""
        from .tools import INTERFACE_TOOLS
        out = []
        for c in self.wf.inputs_of(tool.tool_id):
            src = self.by_id.get(c.origin)
            if src is not None and src.short in INTERFACE_TOOLS or c.dest_anchor.startswith("Question"):
                continue
            out.append(c)
        return out

    def asset_name(self, tool: Tool, anchor: str) -> str:
        base = f"{self.wslug}__t{slug(tool.tool_id.replace('.', '_'))}_{slug(tool.short, 24)}"
        suffix = ANCHOR_SUFFIX.get(anchor, "_" + slug(anchor, 20))
        return base + suffix

    def resolve(self, tool_id: str, anchor: str) -> str | None:
        """The asset holding what (tool_id, anchor) outputs, following passthrough tools; None when that tool emits no asset."""
        seen = set()
        while (tool_id, anchor) in self.alias:
            if (tool_id, anchor) in seen:
                return None
            seen.add((tool_id, anchor))
            tool_id, anchor = self.alias[(tool_id, anchor)]
        p = self.plans.get(tool_id)
        if p is None:
            return None
        return p.outputs.get(anchor)

    def inputs(self, tool: Tool) -> list[tuple[Connection, str | None]]:
        """Data inputs, without those that send no records (disabled upstream, Detour branch not taken): Alteryx runs a
        Union / Join Multiple on the inputs that have data."""
        conns = self.data_connections(tool)
        live = [c for c in conns if not self.is_inactive(c)]
        return [(c, self.resolve(c.origin, c.origin_anchor)) for c in live]

    def input_assets(self, tool: Tool, anchor: str | None = None) -> list[str | None]:
        return [a for c, a in self.inputs(tool) if anchor is None or c.dest_anchor == anchor]


def topo(wf: Workflow) -> list[Tool]:
    ids = [t.tool_id for t in wf.tools]
    deps = {i: set() for i in ids}
    for c in wf.connections:
        if c.dest in deps and c.origin in deps:
            deps[c.dest].add(c.origin)
    order, done = [], set()
    pos = {i: k for k, i in enumerate(ids)}
    pending = list(ids)
    while pending:
        ready = [i for i in pending if deps[i] <= done]
        if not ready:  # a cycle cannot be built in Designer; keep going in file order and report it
            ready = [pending[0]]
            wf.warnings.append(f"connection cycle through tool {pending[0]}")
        ready.sort(key=lambda i: pos[i])
        for i in ready:
            order.append(i)
            done.add(i)
            pending.remove(i)
    bid = wf.by_id()
    return [bid[i] for i in order]


# ---------------------------------------------------------------- macros

def resolve_macro(ref: str, search_dirs: list[Path]) -> Path | None:
    ref_n = ref.replace("\\", "/")
    cands = []
    p = Path(ref_n)
    if p.is_absolute() or re.match(r"^[A-Za-z]:/", ref_n):
        cands.append(Path(ref_n))
        cands += [d / Path(ref_n).name for d in search_dirs]
    else:
        cands += [d / ref_n for d in search_dirs]
        cands += [d / Path(ref_n).name for d in search_dirs]
    for c in cands:
        if c.is_file():
            return c
    for d in search_dirs:  # macros bundled under _externals/<n>/ in a package
        if d.is_dir():
            hits = [h for h in d.rglob(Path(ref_n).name) if h.is_file()]
            if hits:
                return sorted(hits)[0]
    return None


def macro_kind(m: Workflow, root: ET.Element | None) -> str:
    if root is not None and root.find("Properties/RuntimeProperties/BatchMacro") is not None:
        return "batch"
    if root is not None and root.find("Properties/RuntimeProperties/IterativeMacro") is not None:
        return "iterative"
    if any(t.short == "ControlParam" for t in m.tools):
        return "batch"
    return "standard"


def splice_macros(wf: Workflow, search_dirs: list[Path], depth: int = 0, report: list[dict] | None = None) -> list[dict]:
    """Replace each standard-macro call by the macro's own tools (ids '<call>.<inner>'), rewiring its anchors.

    Interface values the call sets (<Value name=...>) are applied to the macro's tools through its UpdateValue actions
    when the action is a plain replacement; other actions leave the call unspliced (a stub that names them). Batch and
    iterative macros are not spliced (stub). Returns one record per macro call for the report.
    """
    report = [] if report is None else report
    if depth > 6:
        wf.warnings.append("macro nesting deeper than 6 levels: not spliced further")
        return report
    calls = [t for t in wf.tools if not t.plugin and t.macro]
    for call in calls:
        rec = {"tool_id": call.tool_id, "macro": call.macro, "status": "", "reason": ""}
        report.append(rec)
        if _stock_macro(call.macro):
            rec["status"] = "stock"
            continue
        path = resolve_macro(call.macro, search_dirs)
        if path is None:
            rec["status"], rec["reason"] = "missing", f"macro file {call.macro} not found next to the workflow, in the package or in --macro-dir"
            continue
        try:
            root = ET.parse(path).getroot()
            m = load(path)
        except (WorkflowError, ET.ParseError) as e:
            rec["status"], rec["reason"] = "missing", f"macro {path.name} could not be read: {e}"
            continue
        kind = macro_kind(m, root)
        if kind != "standard":
            rec["status"], rec["reason"] = kind, f"{kind} macro {path.name}: runs once per {'control record' if kind == 'batch' else 'iteration'}"
            rec["_macro"] = (path, root, m)  # converted by the call's handler (macros.py)
            continue
        applied, problems = _apply_actions(m, root, call)
        if problems:
            rec["status"], rec["reason"] = "actions", "; ".join(problems)
            continue
        first = len(report)
        splice_macros(m, [path.parent] + search_dirs, depth + 1, report)
        for r in report[first:]:  # the macro's own macro calls now live under '<call>.<id>' in this workflow
            r["tool_id"] = call.tool_id + "." + r["tool_id"]
        _splice_one(wf, call, m)
        rec["status"] = "inlined"
        rec["reason"] = f"{len([t for t in m.tools if t.plugin])} tools inlined from {path.name}" + (f"; interface values applied: {', '.join(applied)}" if applied else "")
    return report


STOCK_MACROS = {"countrecords", "cleanse", "selectrecords", "crew_ensurefields"}


def _stock_macro(ref: str) -> bool:
    return Path(ref.replace("\\", "/")).stem.lower().replace(" ", "") in STOCK_MACROS


def _apply_actions(m: Workflow, root: ET.Element, call: Tool) -> tuple[list[str], list[str]]:
    """Apply the macro's interface actions with the values the call saved. An Action's ToolId names the Action tool;
    its question is the tool wired into it. Update Value (whole value or Replace a substring) and a formula action
    whose expression reads one question are applied; a question left at its default keeps the saved configuration."""
    from .macros import _is_plain_update, apply_value, question_tool
    values = {v.get("name", ""): (v.text or "") for v in call.config.findall("Value")}
    applied, problems = [], []
    questions = {}
    for q in root.iter("Question"):
        tid = q.find("ToolId")
        if tid is not None:
            questions[tid.get("value", "")] = (q.findtext("Type") or "", q.findtext("Name") or "")
    tools = m.by_id()
    for a in root.iter("Action"):
        typ = a.findtext("Type") or ""
        tid_el = a.find("ToolId")
        raw = tid_el.get("value", "") if tid_el is not None else ""
        qtype, qname = questions.get(raw) or questions.get(question_tool(m, raw), ("", ""))
        if qtype in ("MacroInput", "MacroOutput", "Tab", "ControlParam", ""):
            continue  # control parameters are bound per batch by macros.mark_control_actions
        if qname not in values:
            continue  # the question was left at its default: the macro's saved configuration stands
        dest = a.findtext("Destination") or ""
        if _is_plain_update(a):
            value = values[qname]
        elif typ in ("UpdateValueFormula", "Dynamic") and (a.findtext("Mode") or "Expression") == "Expression":
            from .macros import _get_dest
            value = _eval_action_formula(a.findtext("Expression") or "", values[qname], _get_dest(tools, dest))
            if value is None:
                problems.append(f"interface action {typ} on {dest or '?'} (question {qname!r}): expression {a.findtext('Expression')!r} is not evaluated by the converter")
                continue
        else:
            problems.append(f"interface action {typ or '?'} on {dest or '?'} (question {qname!r}) is not applied by the converter")
            continue
        if dest.partition("/")[0] not in tools:  # a stale action (its tool was deleted): Alteryx has nothing to update either
            applied.append(f"{qname} -> {dest} skipped (no tool {dest.partition('/')[0]} in the macro)")
            continue
        err = apply_value(tools, a, dest, value)
        if err:
            problems.append(err)
            continue
        applied.append(f"{qname} -> {dest}")
    return applied, problems


def _eval_action_formula(expr: str, answer: str, destination: str | None = None) -> str | None:
    """An Action's formula, evaluated once at conversion. [Destination] is the destination's saved value and [#1] the
    answer of the question wired into the action; any other single field is taken as that answer (the action reads
    its question by the question's name). None when it reads more, reads rows, or does not translate."""
    from . import formula as F
    import types, sys
    try:
        em = F.translate(expr, mode="row")
    except Exception:  # noqa: BLE001 - untranslatable: the caller reports it
        return None
    others = {f for f in em.fields if f != "Destination" and not re.fullmatch(r"#\d+", f)}
    if em.row_refs or len(others) > 1 or ("Destination" in em.fields and destination is None):
        return None
    mod = sys.modules.get("_alteryx_rt_eval")
    if mod is None:
        mod = types.ModuleType("_alteryx_rt_eval")
        sys.modules["_alteryx_rt_eval"] = mod
        exec(compile(RUNTIME_SOURCE, "alteryx_rt", "exec"), mod.__dict__)
    try:
        v = eval(em.code, {"rt": mod}, {"df": {f: (destination if f == "Destination" else answer) for f in em.fields}})  # noqa: S307 - code emitted by our translator
    except Exception:  # noqa: BLE001
        return None
    return None if v is None else (str(v) if not isinstance(v, bool) else str(v))


def _splice_one(wf: Workflow, call: Tool, m: Workflow) -> None:
    pre = call.tool_id + "."
    inner = [copy.copy(t) for t in m.tools]
    for t in inner:
        t.tool_id = pre + t.tool_id
        t.disabled = t.disabled or call.disabled
        t.container = call.container if not t.container else pre + t.container
    names_in = {}
    names_out = {}
    for t in inner:
        if t.short == "MacroInput":
            names_in[t.text("Name") or "Input"] = t.tool_id
            abbrev = t.text("Abbrev")
            if abbrev:
                names_in[abbrev] = t.tool_id
        elif t.short == "MacroOutput":
            names_out[t.text("Name") or "Output"] = t.tool_id
            abbrev = t.text("Abbrev")
            if abbrev:
                names_out[abbrev] = t.tool_id
    new_conns = []
    for c in wf.connections:
        if c.dest == call.tool_id:
            tgt = names_in.get(c.dest_anchor) or (next(iter(names_in.values())) if len(names_in) == 1 else None)
            if tgt is None:
                wf.warnings.append(f"macro {call.macro}: no Macro Input named {c.dest_anchor}")
                continue
            new_conns.append(Connection(c.origin, c.origin_anchor, tgt, "Input", c.name, c.wireless))
        elif c.origin == call.tool_id:
            src = names_out.get(c.origin_anchor) or (next(iter(names_out.values())) if len(names_out) == 1 else None)
            if src is None:
                wf.warnings.append(f"macro {call.macro}: no Macro Output named {c.origin_anchor}")
                continue
            new_conns.append(Connection(src, "Output", c.dest, c.dest_anchor, c.name, c.wireless))
        else:
            new_conns.append(c)
    for c in m.connections:
        new_conns.append(Connection(pre + c.origin, c.origin_anchor, pre + c.dest, c.dest_anchor, c.name, c.wireless))
    idx = wf.tools.index(call)
    call.plugin = "Inlined.MacroCall"  # kept for the report (status inlined); its anchors now belong to the macro's tools
    wf.tools[idx + 1:idx + 1] = inner
    wf.connections = new_conns


# ---------------------------------------------------------------- conversion of one workflow

def convert_workflow(wf: Workflow, pkg: str, wslug: str, search_dirs: list[Path], macro_mode: bool = False) -> tuple[Ctx, list[dict]]:
    from . import tools as T
    macros = splice_macros(wf, search_dirs)
    ctx = Ctx(wf=wf, pkg=pkg, wslug=wslug, by_id=wf.by_id(), search_dirs=search_dirs, macro_mode=macro_mode)
    for k in wf.constants:
        ctx.constants[f"{k.namespace}.{k.name}"] = (k.value, k.is_numeric)
    macro_by_call = {r["tool_id"]: r for r in macros}
    for tool in topo(wf):
        p = ToolPlan(tool_id=tool.tool_id, tool=tool.short, label=_label(tool))
        ctx.plans[tool.tool_id] = p
        if tool.plugin == "Inlined.MacroCall":
            p.status = P.INLINED
            p.notes.append(macro_by_call.get(tool.tool_id, {}).get("reason", "macro inlined"))
            continue
        if tool.disabled:
            p.status = P.DROPPED
            p.notes.append("inside a disabled Tool Container: Alteryx does not run it")
            ctx.inactive.add((tool.tool_id, "*"))
            continue
        conns = ctx.data_connections(tool)
        if conns and all(ctx.is_inactive(c) for c in conns):
            p.status = P.DROPPED
            p.notes.append("every input comes from a tool that sends no records (disabled container or the Detour branch not taken): Alteryx does not run it")
            ctx.inactive.add((tool.tool_id, "*"))
            continue
        try:
            T.convert_tool(ctx, tool, p, macro_by_call.get(tool.tool_id))
        except T.Stub as s:
            T.make_stub(ctx, tool, p, str(s), unsupported=s.unsupported)
        except Exception as e:  # a converter bug on one tool must not lose the rest of the workflow
            p.docs, p.python, p.outputs, p.registry = [], [], {}, []
            T.make_stub(ctx, tool, p, f"converter error ({type(e).__name__}: {e}); please report it with the tool's XML")
        _settle_status(p)
        _finish_descriptions(p)
        P.redact_plan(p)
    _app_questions(wf, ctx)
    for r in macros:
        r.pop("_macro", None)
    return ctx, macros


_INTERFACE = {"CheckBoxGroup", "CheckBox", "DropDown", "ListBox", "NumericUpDown", "RadioButtonGroup", "RadioButton", "TextBox_Question",
              "QuestionTextBox", "FileBrowse", "FolderBrowse", "Date", "Tree", "Map", "Condition", "Action"}


def _app_questions(wf, ctx) -> None:
    """Analytic apps and macros take values from interface tools (questions). An expression that reads a question by
    name gets its answer from an environment variable ALTERYX_APP_<NAME>, defaulting to the answer saved with the app
    (rt.app_value). Action tools that rewrite tool settings are not applied (workflow warning)."""
    tools = [t for t in wf.tools if t.short in _INTERFACE]
    if not tools:
        return
    names: dict[str, str | None] = {}
    for t in tools:
        label = (t.annotation or "").strip()
        m = re.search(r"\(([^()]+)\)\s*$", label)
        default = wf.question_defaults.get(t.tool_id)
        for n in (m.group(1) if m else None, label, t.text("Name"), t.text("Question")):
            if n and n.strip() not in names:
                names[n.strip()] = default
    actions = sum(1 for t in tools if t.short == "Action")
    if actions:
        wf.warnings.append(f"{actions} Action tools rewrite tool settings from app/macro answers at run time: not applied "
                           "(the saved settings are used); expressions that read an answer by name use rt.app_value")
    for p in ctx.plans.values():
        code = " ".join(f.get("python", "") for f in p.formulas)
        hit = sorted(n for n in names if f"df[{n!r}]" in code)
        if not hit:
            continue
        for n in hit:
            env = "ALTERYX_APP_" + slug(n, 40).upper()
            d = names[n]
            repl = f"rt.app_value({n!r}, {d!r}, {env!r})"
            _replace_code(p, f"df[{n!r}]", repl)
            if env not in p.env:
                p.env.append(env)
            p.notes.append(f"app question {n!r}: read from {env}" + (f", default {d!r} (the answer saved with the app)" if d is not None
                           else "; no default was saved, so the run fails until it is set"))
            if d is None:
                p.todos.append(f"set {env}: the app question {n!r} has no saved default")
        if p.todos and p.status == P.COMPONENT:
            p.status = P.COMPONENT_TODO
        elif p.todos and p.status == P.PYTHON:
            p.status = P.PYTHON_TODO
        _finish_descriptions(p)


def _replace_code(p: ToolPlan, old: str, new: str) -> None:
    """Replace a code fragment everywhere a plan carries generated code: formulas, YAML attributes, Python sources."""
    for f in p.formulas:
        if "python" in f:
            f["python"] = f["python"].replace(old, new)

    def sub(v):
        if isinstance(v, str):
            return v.replace(old, new)
        if isinstance(v, list):
            return [sub(x) for x in v]
        if isinstance(v, dict):
            return {k: sub(x) for k, x in v.items()}
        return v
    for d in p.docs:
        d.attributes = sub(d.attributes)
    for a in p.python:
        a.source = a.source.replace(old, new)


def _settle_status(p: ToolPlan) -> None:
    """*-with-todo only when a TODO (an open decision) remains; setup steps (env vars to set) do not count."""
    if not p.todos:
        if p.status == P.COMPONENT_TODO:
            p.status = P.COMPONENT
        elif p.status == P.PYTHON_TODO:
            p.status = P.PYTHON
    else:
        if p.status == P.COMPONENT:
            p.status = P.COMPONENT_TODO
        elif p.status == P.PYTHON:
            p.status = P.PYTHON_TODO


def _finish_descriptions(p: ToolPlan) -> None:
    """Every TODO also goes into the asset's description, so it shows in the Dagster UI (handlers add some after
    building their documents)."""
    if not p.todos:
        return
    for doc in p.docs:
        d = doc.attributes.get("description", "")
        base = d.split(" TODO: ")[0]
        doc.attributes["description"] = base + " TODO: " + "; ".join(p.todos)


def _label(tool: Tool) -> str:
    a = " ".join((tool.annotation or "").split())
    return a[:80] + ("…" if len(a) > 80 else "")


# ---------------------------------------------------------------- project

@dataclass
class WorkflowResult:
    source: str
    name: str
    wslug: str
    ctx: Ctx
    macros: list[dict]
    warnings: list[str]

    def counts(self) -> dict[str, int]:
        c = {s: 0 for s in P.STATUSES}
        for p in self.ctx.plans.values():
            c[p.status] += 1
        return c


def convert_paths(paths: list[Path], out_dir: Path, pkg: str = "alteryx_migrated", macro_dirs: list[Path] | None = None, status=None) -> list[WorkflowResult]:
    from .loader import BUNDLE_SUFFIXES, cleanup, discover
    files = discover(paths)
    results: list[WorkflowResult] = []
    tmp: list[Path] = []
    used_slugs: set[str] = set()
    if status:
        status.phase("convert", total=len(files))
    for f in files:
        try:
            if f.suffix.lower() in BUNDLE_SUFFIXES:
                wfs, d = load_bundle(f)
                tmp.append(d)
                dirs = [d, f.parent]
            else:
                wfs, dirs = [load(f)], [f.parent]
        except WorkflowError as e:
            results.append(WorkflowResult(str(f), f.stem, "", Ctx(Workflow(f, "error"), pkg, ""), [], [str(e)]))
            if status:
                status.advance(current=f.name, deferred=1)
            continue
        for wf in wfs:
            ws = slug(wf.name, 24)
            while ws in used_slugs:
                ws = ws + "_2"
            used_slugs.add(ws)
            ctx, macros = convert_workflow(wf, pkg, ws, dirs + list(macro_dirs or []))
            results.append(WorkflowResult(str(f) if f.suffix.lower() not in BUNDLE_SUFFIXES else f"{f}!{wf.path.name}", wf.name, ws, ctx, macros, wf.warnings))
        if status:
            stubbed = any(p.status in (P.STUB, P.UNSUPPORTED) for r in results[-len(wfs):] for p in r.ctx.plans.values())
            status.advance(current=f.name, stubbed=1 if stubbed else 0)
    _relink_yxdb(results)
    _link_file_chains(results)
    write_project(results, out_dir, pkg)
    cleanup(tmp)
    return results


def _relink_yxdb(results: list[WorkflowResult]) -> None:
    """A .yxdb that one workflow writes is written as Parquet; inputs of this run that read it read the Parquet."""
    written = {PureWindowsPath(loc).name.lower() for r in results for loc in r.ctx.yxdb_outputs}
    if not written:
        return
    for r in results:
        for p in r.ctx.plans.values():
            for d in p.docs:
                if d.component == "DataframeFromYxdbComponent":
                    fp = str(d.attributes.get("file_path", ""))
                    if PureWindowsPath(fp.replace("/", "\\")).name.lower() in written:
                        d.component = "FileIngestionComponent"
                        d.attributes["file_path"] = re.sub(r"\.yxdb$", ".parquet", fp, flags=re.I)
                        d.attributes["format"] = "parquet"
                        d.attributes.pop("nrows", None)
                        p.registry = ["file_ingestion" if x == "dataframe_from_yxdb" else x for x in p.registry]
                        p.notes.append("reads the Parquet file another converted workflow writes in place of this .yxdb")


_DEPS_READERS = {"DataframeFromCsvComponent", "DataframeFromYxdbComponent", "FileIngestionComponent", "DataframeFromExcelComponent"}


def _file_base(raw: str) -> str:
    path = (raw or "").split("|||")[0]
    if re.match(r"(?i)^[a-z]{2,}:", path) and not re.match(r"(?i)^[a-z]:[\\/]", path):
        return ""  # a database connection, not a file
    return PureWindowsPath(path.replace("/", "\\")).name.lower()


def _asset_names(p) -> list[str]:
    names = [d.attributes.get("asset_name") for d in p.docs if d.attributes.get("asset_name")]
    for a in p.python:
        m = re.search(r"name='([^']+)'", a.source) or re.search(r'name="([^"]+)"', a.source)
        if m:
            names.append(m.group(1))
    return names


def _link_file_chains(results: list[WorkflowResult]) -> None:
    """A file one converted workflow writes and another reads (an estate's chain): the reader's asset gets a lineage-only
    dependency on the writer's, so Dagster runs the writer first and the graph shows the chain. Matched by file name,
    as the estate view does; a reader that is a component without a deps field gets a note instead."""
    writers: dict[str, list[tuple[str, str]]] = {}
    for r in results:
        for p in r.ctx.plans.values():
            if p.tool in ("DbFileOutput",):
                for raw in p.connections:
                    b = _file_base(raw)
                    if b:
                        for n in _asset_names(p)[-1:]:
                            writers.setdefault(b, []).append((r.wslug, n))
    if not writers:
        return
    for r in results:
        for p in r.ctx.plans.values():
            if p.tool not in ("DbFileInput",):
                continue
            ups = sorted({n for raw in p.connections for (w, n) in writers.get(_file_base(raw), []) if w != r.wslug})
            if not ups:
                continue
            linked = False
            for d in p.docs:
                if d.component in _DEPS_READERS:
                    d.attributes["deps"] = sorted(set(d.attributes.get("deps") or []) | set(ups))
                    linked = True
            for a in p.python:
                if "    deps=" not in a.source:
                    new = re.sub(r"(\n    ins=\{[^\n]*\},\n)", lambda m: m.group(1) + f"    deps={ups!r},\n", a.source, count=1)
                    linked = linked or new != a.source
                    a.source = new
            p.notes.append(("depends on " if linked else "reads a file written by ") + ", ".join(f"`{u}`" for u in ups)
                           + " (another converted workflow writes the file it reads)" + ("" if linked else ": order the runs by hand"))


def write_project(results: list[WorkflowResult], out_dir: Path, pkg: str) -> None:
    from . import report
    root = out_dir / "src" / pkg
    (root / "defs").mkdir(parents=True, exist_ok=True)
    for f in ("__init__.py", "defs/__init__.py"):
        (root / f).write_text("", encoding="utf-8")
    (root / "alteryx_rt.py").write_text(RUNTIME_SOURCE, encoding="utf-8")
    (root / "definitions.py").write_text(textwrap.dedent('''\
        from pathlib import Path

        from dagster import definitions, load_from_defs_folder


        @definitions
        def defs():
            # one folder per Alteryx workflow under defs/: components/defs.yaml (registry components) and python_assets.py
            return load_from_defs_folder(path_within_project=Path(__file__).parent)
        '''), encoding="utf-8")
    deps = {"dagster", f"dagster-community-components>={RV.REGISTRY_MIN}", "pandas", "numpy"}
    for r in results:
        if not r.wslug:
            continue
        deps |= r.ctx.deps
        d = root / "defs" / r.wslug
        d.mkdir(parents=True, exist_ok=True)
        (d / "__init__.py").write_text("", encoding="utf-8")
        docs = [doc for p in r.ctx.plans.values() for doc in p.docs]
        pys = [a for p in r.ctx.plans.values() for a in p.python]
        if docs:
            # a folder holding defs.yaml is one component folder for dg, which then ignores Python files beside it: the
            # YAML goes one level down so python_assets.py in the workflow folder is loaded too
            (d / "components").mkdir(exist_ok=True)
            (d / "components" / "defs.yaml").write_text(render_yaml(docs, r), encoding="utf-8")
        if pys:
            (d / "python_assets.py").write_text(render_python(pys, r, pkg), encoding="utf-8")
        for fname, src in r.ctx.extra_files.items():
            (d / fname).write_text(src, encoding="utf-8")
    dep_list = ", ".join(f'"{x}"' for x in sorted(deps))
    (out_dir / "pyproject.toml").write_text(textwrap.dedent(f'''\
        [project]
        name = "{pkg}"
        version = "0.1.0"
        requires-python = ">=3.10"
        dependencies = [{dep_list}]

        [dependency-groups]
        dev = ["dagster-webserver", "dagster-dg-cli"]

        [build-system]
        requires = ["hatchling"]
        build-backend = "hatchling.build"

        [tool.hatch.build.targets.wheel]
        packages = ["src/{pkg}"]

        [tool.dg]
        directory_type = "project"

        [tool.dg.project]
        root_module = "{pkg}"
        '''), encoding="utf-8")
    report.write_all(results, out_dir, pkg)


class _Dumper(yaml.SafeDumper):
    pass


def _str_repr(dumper, data):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_Dumper.add_representer(str, _str_repr)


def render_yaml(docs: list[YamlDoc], r: WorkflowResult) -> str:
    head = (f"# Generated by alteryx-to-dagster from {Path(r.source.split('!')[0]).name}"
            f"{' (' + r.source.split('!')[1] + ')' if '!' in r.source else ''}: one registry component per tool output.\n"
            "# Converted and tested against documented Alteryx behaviour only; MIGRATION.md lists every difference.\n")
    parts = []
    for doc in docs:
        body = yaml.dump({"type": f"dagster_community_components.{doc.component}", "attributes": doc.attributes},
                         Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=120)
        c = "".join(f"# {line}\n" for line in doc.comment.splitlines()) if doc.comment else ""
        parts.append(c + body)
    return head + "---\n".join(parts)


def render_python(assets: list[PyAsset], r: WorkflowResult, pkg: str) -> str:
    head = textwrap.dedent(f'''\
        """Python assets for Alteryx workflow {r.name}: tools no registry component reproduces (MIGRATION.md says why, per tool).

        Generated by alteryx-to-dagster. Converted and tested against documented Alteryx behaviour only.
        """
        import dagster as dg
        import pandas as pd

        from {pkg} import alteryx_rt as rt

        ''')
    return head + "\n\n".join(a.source.rstrip() + "\n" for a in assets)
