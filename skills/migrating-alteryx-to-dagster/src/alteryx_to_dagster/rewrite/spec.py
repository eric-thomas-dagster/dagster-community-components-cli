"""Rewrite route, step 1: a facts-only specification per workflow (`rewrite/<unit>.spec.md` and `.spec.json`), plus `ESTATE.md`.

The spec is what Claude (or a person) reads to write the Dagster code for one workflow from scratch. It holds only what the
workflow file says and what the converter did with it: every tool that computes, with its configuration (redacted), its
inputs and its saved output fields; the graph; the files and tables read and written; the macros; the analytic-app
questions; and the converter's status, notes and open TODOs per tool. Nothing in it is inferred unless marked *inferred*.
No secret value is copied: configurations go through the converter's redaction, and connection strings become the
environment variable names the converter uses.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .. import plan as P
from ..convert import WorkflowResult

# Tools that write somewhere outside the workflow: their result is what the business sees.
OUTPUT_TOOLS = {"DbFileOutput", "PortfolioComposerRender", "LockInWrite", "LockInStreamOut_Write", "Email", "AlteryxPlugin_SdPrint"}
INPUT_TOOLS = {"DbFileInput", "TextInput", "MongoInput", "Directory", "LockInInput", "BlobInput", "DynamicInput", "Download"}
CONFIG_LIMIT = 4000
SAVED_ROWS = 5000
NO_ASSET = (P.DROPPED, P.INLINED)

MUST_PRESERVE = [
    "Every output (file, table, report, email) the workflow writes, with its path or table, format and write mode (overwrite, append, update).",
    "Row-level results of every output: the same rows and values from the same inputs. Alteryx semantics apply (reference/semantics.md): Null "
    "propagation, case-insensitive string comparison in expressions, Join's J/L/R anchors and Right_ / Input_#n_ naming, Union by name, "
    "Summarize keeping a Null group, Unique's first-record rule, Select's rename and type changes, Text Input's saved types.",
    "The order between tools: a tool reads only after every tool feeding it.",
    "Connections by name only: the environment variable names in the spec, never a value.",
]
ACCEPTABLE = [
    "Asset boundaries: one asset per data product (an output, or a branch read by several tools) instead of one per tool; row-level tools "
    "(Select, Formula, Filter, Sort, Sample) may be folded into the asset that needs them.",
    "Plain pandas (or SQL) instead of the converter's alteryx_rt runtime, where the result is the same.",
    "Registry components where they reproduce the behaviour (the converter's notes say where a component differs from Alteryx).",
    "Field order of intermediate assets that no output writes.",
]


_USER = re.compile(r"(?i)\b(uid|user id|userid|user|username|user name)\s*=\s*([^;|\"'&<]*)")


def _red(text):
    """P.redact (passwords, encrypted values) plus the user name in a connection string: the spec goes to a model and to
    reviewers, and needs neither."""
    t = P.redact(text)
    return _USER.sub(lambda m: m.group(1) + "=***", t) if isinstance(t, str) else t


def _config_text(tool) -> str:
    raw = ET.tostring(tool.config, encoding="unicode")
    raw = re.sub(r"\s+\n", "\n", raw)
    txt = _red(raw)
    if len(txt) > CONFIG_LIMIT:
        txt = txt[:CONFIG_LIMIT] + f"\n<!-- truncated: {len(raw)} characters in the workflow file -->"
    return txt


def _fields(tool) -> dict[str, list[str]]:
    return {a: [f"{f.name}:{f.type}" + (f"({f.size})" if getattr(f, "size", "") else "") for f in fs] for a, fs in tool.meta.items() if fs}


def build_spec(r: WorkflowResult) -> dict:
    """The spec for one converted workflow (a WorkflowResult from convert_paths / convert_workflow)."""
    ctx, wf = r.ctx, r.ctx.wf
    plans = ctx.plans
    computing = [tid for tid, p in plans.items() if p.status not in NO_ASSET]
    comp = set(computing)
    tools = []
    for tid in computing:
        t, p = ctx.by_id[tid], plans[tid]
        tools.append({
            "tool_id": tid, "type": p.tool, "plugin": t.plugin or t.macro, "label": _red(p.label),
            "inputs": [{"from": c.origin, "anchor": c.origin_anchor, "to_anchor": c.dest_anchor, "name": c.name}
                       for c in wf.inputs_of(tid)],
            "output_fields": _fields(t),
            "config": _config_text(t),
            "expressions": [{"field": f.get("field"), "alteryx": _red(f.get("alteryx", ""))} for f in p.formulas],
            "converter": {"status": p.status, "assets": p.outputs, "registry": p.registry, "notes": [_red(n) for n in p.notes],
                          "todos": [_red(n) for n in p.todos], "python_reason": _red(p.python_reason), "env": p.env,
                          "setup": [_red(n) for n in p.setup]},
            "role": "output" if p.tool in OUTPUT_TOOLS else ("input" if p.tool in INPUT_TOOLS else "transform"),
        })
    pairs = sorted({(c.origin, c.dest) for c in wf.connections if c.origin in comp and c.dest in comp and c.origin != c.dest},
                   key=lambda x: (x[0], x[1]))
    dropped = [{"tool_id": tid, "type": p.tool, "why": (p.notes[-1] if p.notes else "")} for tid, p in plans.items() if p.status in NO_ASSET]
    stubbed = [tid for tid in computing if plans[tid].status in (P.STUB, P.UNSUPPORTED)]
    todo = [tid for tid in computing if plans[tid].todos]
    outputs = [{"tool_id": t["tool_id"], "type": t["type"], "target": _red(ctx.by_id[t["tool_id"]].text("File")),
                "converter_assets": list(t["converter"]["assets"].values())} for t in tools if t["role"] == "output"]
    def source(tid, typ):
        tl = ctx.by_id[tid]
        if typ == "TextInput":
            return f"inline data ({tl.attr('NumRows') or len(tl.config.findall('Data/r'))} rows)"
        return _red(tl.text("File") or tl.text("Connection") or tl.text("Query") or "")
    inputs = [{"tool_id": t["tool_id"], "type": t["type"], "source": source(t["tool_id"], t["type"])} for t in tools if t["role"] == "input"]
    has_next = {a for a, _ in pairs}
    results = [{"tool_id": t["tool_id"], "type": t["type"], "converter_assets": list(t["converter"]["assets"].values())}
               for t in tools if t["role"] != "output" and t["tool_id"] not in has_next and t["role"] != "input"]
    saved = []
    for t in tools:  # a Text Input nothing but a Browse reads: the answer the author typed in to check against
        if t["type"] == "TextInput" and t["tool_id"] not in has_next:
            tl = ctx.by_id[t["tool_id"]]
            names = [f.get("name") for f in tl.config.findall("Fields/Field")]
            data = [[(c.text or "") for c in r.findall("c")] for r in tl.config.findall("Data/r")][:SAVED_ROWS]
            if names and data:
                saved.append({"tool_id": t["tool_id"], "label": t["label"], "fields": names,
                              "rows": [[_red(v) for v in d] + [""] * (len(names) - len(d)) for d in data]})
    env = sorted({e for t in tools for e in t["converter"]["env"]})
    return {
        "unit": r.name, "unit_id": r.wslug, "source": r.source, "kind": wf.kind,
        "tools": tools, "order_pairs": [list(p) for p in pairs], "accounting": computing,
        "outputs": outputs, "results": results, "inputs": inputs, "saved_answers": saved, "env": env,
        "constants": [{"name": f"{k.namespace}.{k.name}", "value": _red(k.value)} for k in wf.constants if k.namespace == "User"],
        "app_questions": {k: _red(v) for k, v in wf.question_defaults.items()},
        "macros": [{k: v for k, v in m.items() if not k.startswith("_")} for m in r.macros],
        "not_computing": dropped,
        "warnings": [_red(w) for w in r.warnings],
        "converter": {"stubbed": stubbed, "with_todos": todo, "counts": r.counts(),
                      "assets": sorted({a for t in tools for a in t["converter"]["assets"].values()})},
        "must_preserve": MUST_PRESERVE, "acceptable_differences": ACCEPTABLE,
    }


def render_md(spec: dict) -> str:
    cv = spec["converter"]
    L = [f"# Specification: Alteryx {spec['kind']} `{spec['unit']}` (unit `{spec['unit_id']}`)", "",
         f"Source: `{spec['source']}`. Facts from the workflow file and from the converter's run; nothing here is inferred unless marked *inferred*.", "",
         "## Summary", "",
         f"- {len(spec['accounting'])} tools compute ({len(spec['inputs'])} read, {len(spec['outputs'])} write); "
         f"{len(spec['not_computing'])} tools have no asset (interface, comments, Browse, disabled, inlined macro calls).",
         f"- Converter: {', '.join(f'{k} {v}' for k, v in cv['counts'].items() if v)}. Stubbed: {', '.join(cv['stubbed']) or 'none'}. "
         f"Open TODOs on: {', '.join(cv['with_todos']) or 'none'}.",
         f"- Environment variables the converter uses (names only): {', '.join(f'`{e}`' for e in spec['env']) or 'none'}. "
         "Files are read and written under `ALTERYX_DATA_DIR` (an absolute Windows path becomes `${ALTERYX_DATA_DIR}/<file name>`).", ""]
    if spec["warnings"]:
        L += ["Workflow warnings: " + "; ".join(spec["warnings"]), ""]
    L += ["## Outputs (must be preserved)", ""]
    L += [f"- tool {o['tool_id']} ({o['type']}): `{o['target']}`" for o in spec["outputs"]] or ["- none (no Output tool)"]
    L += ["", "## Results (tools nothing else reads: what a Browse shows, or the end of a branch; keep them as assets)", ""]
    L += [f"- tool {x['tool_id']} ({x['type']})" for x in spec["results"]] or ["- none"]
    if spec.get("saved_answers"):
        L += ["", "## Saved answers (Text Inputs nothing but a Browse reads: the expected result typed into the workflow)", ""]
        L += [f"- tool {a['tool_id']}{' (' + a['label'] + ')' if a['label'] else ''}: fields {', '.join(a['fields'])}; {len(a['rows'])} rows. "
              "Some asset of the rewrite must equal it (gate `matches_saved_answer`); the Text Input itself may be dropped." for a in spec["saved_answers"]]
    L += ["", "## Inputs", ""]
    L += [f"- tool {i['tool_id']} ({i['type']}): `{i['source']}`" for i in spec["inputs"]] or ["- none"]
    if spec["constants"] or spec["app_questions"]:
        L += ["", "## Constants and analytic-app questions", ""]
        L += [f"- `{c['name']}` = `{c['value']}`" for c in spec["constants"]]
        L += [f"- question tool {k}: saved default `{v}` (the converter reads `ALTERYX_APP_<NAME>`, falling back to it)" for k, v in spec["app_questions"].items()]
    if spec["macros"]:
        L += ["", "## Macros", ""]
        L += [f"- call {m.get('tool_id')}: `{m.get('macro')}`: {m.get('status')} ({m.get('reason', '')})" for m in spec["macros"]]
    L += ["", "## Graph (every earlier-to-later pair must keep its order)", "",
          ", ".join(f"{a}->{b}" for a, b in spec["order_pairs"]) or "none", "",
          "## Tools, in run order", ""]
    for t in spec["tools"]:
        c = t["converter"]
        L += [f"### Tool {t['tool_id']}: {t['type']} ({t['role']})", "",
              f"- Annotation: {t['label'] or '(none)'}",
              f"- Inputs: {', '.join(f'''{i['from']}.{i['anchor']} -> {i['to_anchor']}{' ' + i['name'] if i['name'] else ''}''' for i in t['inputs']) or 'none'}",
              f"- Saved output fields: " + ("; ".join(f"{a}: {', '.join(fs)}" for a, fs in t["output_fields"].items()) or "not saved")]
        for e in t["expressions"]:
            L.append(f"- Expression for `{e['field']}`: `{e['alteryx']}`")
        L.append(f"- Converter: **{c['status']}**" + (f", registry {', '.join(c['registry'])}" if c["registry"] else "")
                 + (f", assets {', '.join(f'`{a}`' for a in c['assets'].values())}" if c["assets"] else ""))
        L += [f"  - note: {n}" for n in c["notes"]]
        L += [f"  - TODO: {n}" for n in c["todos"]]
        L += ["", "```xml", t["config"], "```", ""]
    L += ["## Objects the header docstring must account for", "",
          "One line per tool: " + ", ".join(spec["accounting"]), "",
          "## Must be preserved", ""] + [f"- {x}" for x in spec["must_preserve"]] + ["", "## Acceptable differences", ""] + [f"- {x}" for x in spec["acceptable_differences"]]
    return "\n".join(L) + "\n"


def build_estate(specs: list[dict]) -> dict:
    """How the workflows relate: a file one writes and another reads, a macro several call."""
    def base(p):
        """A file by its name; a database target by its table ("table <name>"), never by the connection string, which is
        shared by every table on the server and may name a user; a connection with no table is not a link."""
        p = p or ""
        if re.match(r"(?i)(odbc|oledb|aka|snowbl|spark|oci|sqlite|mongodb|[a-z]+db)?:", p) and not re.match(r"(?i)[a-z]:[\\/]", p):
            if "|||" not in p:
                return None
            t = p.split("|||", 1)[1].strip().strip('"[]`').split("|||")[0]
            if not t or re.match(r"(?is)\s*(select|with)\b", t):
                return None
            return "table " + re.split(r"[.\\/]", t.replace('"', "").replace("[", "").replace("]", ""))[-1].lower()
        return re.split(r"[\\/]", p)[-1].split("|||")[0].lower() or None
    writes = {s["unit_id"]: {base(o["target"]) for o in s["outputs"] if o["target"]} - {None} for s in specs}
    reads = {s["unit_id"]: {base(i["source"]) for i in s["inputs"] if i["source"]} - {None} for s in specs}
    links = [{"writer": w, "reader": rd, "file": f} for w, fs in writes.items() for rd, rs in reads.items() if w != rd for f in sorted(fs & rs)]
    macros: dict[str, list[str]] = {}
    for s in specs:
        for m in s["macros"]:
            macros.setdefault(re.split(r"[\\/]", m.get("macro", ""))[-1].lower(), []).append(s["unit_id"])
    return {"units": [s["unit_id"] for s in specs], "file_links": links,
            "shared_macros": {k: sorted(set(v)) for k, v in macros.items() if len(set(v)) > 1}}


def render_estate_md(estate: dict) -> str:
    L = ["# Estate view", "", f"{len(estate['units'])} workflows: " + ", ".join(f"`{u}`" for u in estate["units"]), "",
         "## A file one workflow writes and another reads (the reader depends on the writer)", ""]
    L += [f"- `{x['writer']}` writes `{x['file']}`, read by `{x['reader']}`" for x in estate["file_links"]] or ["- none"]
    L += ["", "## Macros called from several workflows (write once, share)", ""]
    L += [f"- `{k}`: {', '.join(v)}" for k, v in estate["shared_macros"].items()] or ["- none"]
    return "\n".join(L) + "\n"


def write_specs(results: list[WorkflowResult], out_dir: Path) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = []
    for r in results:
        if not r.wslug:
            continue
        s = build_spec(r)
        (out_dir / f"{s['unit_id']}.spec.json").write_text(json.dumps(s, indent=1), encoding="utf-8")
        (out_dir / f"{s['unit_id']}.spec.md").write_text(render_md(s), encoding="utf-8")
        specs.append(s)
    est = build_estate(specs)
    (out_dir / "ESTATE.json").write_text(json.dumps(est, indent=1), encoding="utf-8")
    (out_dir / "ESTATE.md").write_text(render_estate_md(est), encoding="utf-8")
    return specs
