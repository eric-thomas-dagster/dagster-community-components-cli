"""Deterministic, facts-only specification of each SnapLogic pipeline (the unit of the rewrite route).

`build_specs(paths)` returns one spec dict per pipeline plus an estate dict. Everything in a spec is read from the `.slp` export (what SnapLogic holds) and from what
the converter does with each snap today (native, native-with-todo, stub or unsupported, with its TODO texts), obtained by running the converter on the same files into
a throw-away folder. The same files give the same output (no timestamps, no absolute paths, sorted lists). No secret value is written: a literal setting or parameter
default whose name looks like a credential is replaced with `<redacted>` (the spec counts them), and accounts appear as label and class only (a `.slp` holds no
credentials, and the spec never adds any).

Files, aligned with the RunMyJobs and Airflow rewrite routes: `<unit>.spec.json` (this dict), `<unit>.spec.md` (the same facts as markdown), `ESTATE.md` / `estate.json`,
then `<unit>.prompt.md` (`prompt`) and `<unit>.gates.json` (`accept`).
"""

import json
import re
import tempfile
from pathlib import Path
from typing import Any

from ..convert import NATIVE, STUB, TODO, UNSUPPORTED, convert_files, short, slug
from ..loader import SlpError, load
from ..model import Pipeline, Setting, Snap

SPEC_VERSION = 1
SECRET_NAME = re.compile(r"pass(word|wd|phrase)?\b|password|secret|token|api_?key|credential|private_?key|client_?secret", re.I)
PLACEHOLDER = "<redacted>"
CHILD_CLASSES = {"flow-pipeexec", "flow-pipeloop"}
# what usually sends a pipeline to the rewrite route: classes the converter stubs or has no mapping for (SKILL.md, "Two routes")
REWRITE_HINTS = {
    "script": "Script snap (JavaScript / Python ScriptHook): the converter has no translation for script bodies",
    "taskexec": "Task Execute: the converter has no mapping",
    "eltload": "ELT Load: stubbed by the converter",
    "eltscd2": "ELT SCD2: stubbed by the converter",
    "syndigo": "Syndigo snap: no registry component, not converted",
    "openai": "OpenAI snap: not converted",
}


class _Redactor:
    def __init__(self) -> None:
        self.count = 0

    def value(self, name: str, v: Any, expression: bool) -> Any:
        if not expression and SECRET_NAME.search(str(name)) and not isinstance(v, bool) and v not in (None, "", [], {}) and v != PLACEHOLDER:
            self.count += 1
            return PLACEHOLDER
        return v

    def raw(self, node: Any, name: str = "") -> Any:
        """A raw nested setting value (tables of `{"value": ..., "expression": ...}` leaves), redacted by key name, expressions kept."""
        if isinstance(node, dict):
            if "value" in node and set(node) <= {"value", "expression"}:
                return {"value": self.value(name, self.raw(node["value"], name) if isinstance(node["value"], (dict, list)) else node["value"], bool(node.get("expression"))),
                        "expression": bool(node.get("expression", False))}
            return {k: self.raw(v, k) for k, v in node.items()}
        if isinstance(node, list):
            return [self.raw(v, name) for v in node]
        return node


def _setting(r: _Redactor, name: str, s: Setting) -> dict:
    v = r.raw(s.value, name) if isinstance(s.value, (dict, list)) else s.value
    return {"value": r.value(name, v, s.expression), "expression": s.expression}


def _child_target(pipe: Pipeline, snap: Snap) -> dict:
    """Where a Pipeline Execute / Pipeline Loop points: a literal path, a pipeline parameter (with its default), or a run-time expression."""
    st = snap.settings.get("pipeline")
    out: dict[str, Any] = {"snap": snap.instance_id, "label": snap.label, "class": short(snap.class_id), "raw": None, "expression": False, "via_parameter": None,
                           "resolved": None, "runtime": False}
    if st is None:
        out["runtime"] = True
        return out
    out["raw"], out["expression"] = st.value, st.expression
    if st.expression and isinstance(st.value, str) and re.fullmatch(r"_\w+", st.value.strip()):
        pname = st.value.strip()[1:]
        default = next((p.default for p in pipe.parameters if p.key == pname), None)
        out["via_parameter"] = pname
        if isinstance(default, str) and default.strip():
            out["resolved"] = default.strip()
        out["runtime"] = True                                     # a run may set the parameter to another pipeline
    elif st.expression or not isinstance(st.value, str) or not st.value.strip():
        out["runtime"] = True
    else:
        out["resolved"] = st.value.strip()
    params = []
    rows = snap.settings.get("params").value if snap.settings.get("params") else None
    for row in rows or []:
        if isinstance(row, dict) and (row.get("paramName") or {}).get("value"):
            v = row.get("paramValue") or {}
            params.append({"name": str(row["paramName"]["value"]), "value": v.get("value"), "expression": bool(v.get("expression"))})
    out["params"] = params
    return out


def _leaf(path: str | None) -> str | None:
    return path.rstrip("/").rsplit("/", 1)[-1] if isinstance(path, str) and path.strip() else None


def _hint(class_id: str) -> str | None:
    c = short(class_id).lower()
    return next((why for k, why in REWRITE_HINTS.items() if k in c), None)


def build_unit(pipe: Pipeline, source_name: str, unit_id: str, result: Any, by_name: dict[str, str]) -> dict:
    r = _Redactor()
    linked_in = {(l.dst_id, l.dst_view) for l in pipe.links}
    linked_out = {(l.src_id, l.src_view) for l in pipe.links}
    outcomes = {o.instance_id: o for o in (result.outcomes if result else [])}
    dropped = {x["id"]: x["reason"] for x in (result.dropped if result else [])}          # snaps SnapLogic does not run
    snaps, open_views, children, accounts = [], [], [], {}
    for s in sorted(pipe.snaps, key=lambda x: x.instance_id):
        o = outcomes.get(s.instance_id)
        snaps.append({
            "id": s.instance_id, "class": s.class_id, "short": short(s.class_id), "class_version": s.class_version, "label": s.label,
            "settings": {k: _setting(r, k, v) for k, v in sorted(s.settings.items())},
            "account": {"label": s.account.label, "class": s.account.ref_class_id, "expression": s.account.expression} if s.account else None,
            "input_views": list(s.input_views), "output_views": list(s.output_views), "view_labels": [list(x) for x in s.view_labels],
            "error_behavior": s.error_behavior,
            "converter": {"status": o.status, "todos": list(o.todos), "notes": list(o.notes), "component": o.component} if o else
                         {"status": "dropped" if s.instance_id in dropped else "not converted", "todos": [], "component": None,
                          "notes": [dropped[s.instance_id] + ": SnapLogic does not run it, so leave it out"] if s.instance_id in dropped else []},
            "rewrite_hint": _hint(s.class_id),
        })
        open_views += [{"snap": s.instance_id, "label": s.label, "kind": "input", "view": v} for v in s.input_views if (s.instance_id, v) not in linked_in]
        open_views += [{"snap": s.instance_id, "label": s.label, "kind": "output", "view": v} for v in s.output_views if (s.instance_id, v) not in linked_out]
        if short(s.class_id) in CHILD_CLASSES:
            t = _child_target(pipe, s)
            leaf = _leaf(t["resolved"])
            t["in_export"] = (by_name.get(leaf) or by_name.get(slug(leaf, 48))) if leaf else None
            children.append(t)
        if s.account:
            key = f"{s.account.label}|{s.account.ref_class_id}"
            a = accounts.setdefault(key, {"label": s.account.label, "class": s.account.ref_class_id, "expression": s.account.expression, "snaps": []})
            a["snaps"].append(s.instance_id)
    params = [{"key": p.key, "default": r.value(p.key, p.default, False), "data_type": p.data_type, "required": p.required, "description": p.description}
              for p in pipe.parameters]
    ep = pipe.error_pipeline if isinstance(pipe.error_pipeline, str) and pipe.error_pipeline.strip() else None
    eleaf = _leaf(ep)
    error_pipeline = {"raw": ep, "in_export": (by_name.get(eleaf) or by_name.get(slug(eleaf or "", 48))) if eleaf else None} if ep else None
    links = sorted(({"src": l.src_id, "src_view": l.src_view, "dst": l.dst_id, "dst_view": l.dst_view, "goto": l.is_goto} for l in pipe.links),
                   key=lambda x: (x["src"], x["src_view"], x["dst"], x["dst_view"]))
    counts = {NATIVE: 0, TODO: 0, STUB: 0, UNSUPPORTED: 0}
    for s in snaps:
        if s["converter"]["status"] in counts:
            counts[s["converter"]["status"]] += 1
    disposition = ("not converted" if result is None else "stubbed" if counts[STUB] or counts[UNSUPPORTED] else "converted with TODOs" if counts[TODO] else "native")
    accounting = [{"id": s["id"], "what": f"snap {s['short']} {s['label']!r}" + (f" ({dropped[s['id']]}: left out)" if s["id"] in dropped else "")} for s in snaps]
    if error_pipeline:
        accounting.append({"id": "error_pipeline", "what": f"error pipeline {ep!r}"})
    return {
        "spec_version": SPEC_VERSION, "unit": pipe.name or unit_id, "unit_id": unit_id, "source": source_name,
        "pipeline": {"name": pipe.name, "class": pipe.class_id, "class_version": pipe.class_version, "path_id": pipe.path_id, "imports": pipe.imports},
        "parameters": params, "snaps": snaps, "links": links, "open_views": open_views, "children": children, "error_pipeline": error_pipeline,
        "accounts": sorted(accounts.values(), key=lambda a: (str(a["label"]), str(a["class"]))),
        "loader_warnings": list(pipe.warnings),
        "converter": {"disposition": disposition, "counts": counts, "warnings": list(result.warnings) if result else [], "cyclic": bool(result.cyclic) if result else None,
                      "stubbed": [s["id"] for s in snaps if s["converter"]["status"] in (STUB, UNSUPPORTED)],
                      "with_todo": [s["id"] for s in snaps if s["converter"]["status"] == TODO]},
        "rewrite_reasons": sorted({s["rewrite_hint"] for s in snaps if s["rewrite_hint"]} |
                                  ({"run-time Pipeline Execute child (chosen by an expression or a parameter)"} if any(c["runtime"] for c in children) else set())),
        "accounting": accounting,
        "redacted_values": r.count,
        "must_preserve": [
            "every snap's effect (what it reads, computes, writes or calls), or a loud SNAPLOGIC-CAVEAT stub in its place",
            "the link graph's order: a snap runs on what its upstream snaps produced (two snaps folded into one asset keep their order inside it)",
            "pipeline parameters and their defaults (run configuration or partitions)",
            "child pipelines (Pipeline Execute / Pipeline Loop) and the error pipeline, by name",
            "accounts by name and class only; their values come from the environment or a secret store",
        ],
        "acceptable_differences": [
            "asset boundaries: snaps that only prepare one output may be folded into the asset that needs them",
            "documents may be processed as DataFrames or lists instead of streams, when the result is the same",
            "SnapLogic Snaplex settings (execution mode, pool size, batching) need not be reproduced",
        ],
    }


def build_estate(specs: dict[str, dict], skipped: list[dict]) -> dict:
    calls, accounts = [], {}
    for uid, s in sorted(specs.items()):
        for c in s["children"]:
            calls.append({"parent": uid, "snap": c["snap"], "class": c["class"], "child": c["resolved"] or c["raw"], "runtime": c["runtime"],
                          "via_parameter": c["via_parameter"], "in_export": c["in_export"]})
        if s["error_pipeline"]:
            calls.append({"parent": uid, "snap": None, "class": "error_pipeline", "child": s["error_pipeline"]["raw"], "runtime": False, "via_parameter": None,
                          "in_export": s["error_pipeline"]["in_export"]})
        for a in s["accounts"]:
            accounts.setdefault(f"{a['label']}|{a['class']}", {"label": a["label"], "class": a["class"], "pipelines": set()})["pipelines"].add(uid)
    called = {c["in_export"] for c in calls if c["in_export"]}
    return {"spec_version": SPEC_VERSION, "units": sorted(specs), "roots": sorted(u for u in specs if u not in called), "calls": calls,
            "shared_accounts": [{**a, "pipelines": sorted(a["pipelines"])} for a in sorted(accounts.values(), key=lambda a: (str(a["label"]), str(a["class"]))) if len(a["pipelines"]) > 1],
            "accounts": [{**a, "pipelines": sorted(a["pipelines"])} for a in sorted(accounts.values(), key=lambda a: (str(a["label"]), str(a["class"])))],
            "skipped": [{"source": Path(x["source"]).name, "reason": x["reason"]} for x in skipped],
            "dispositions": {u: specs[u]["converter"]["disposition"] for u in sorted(specs)}}


def expand(sources: list[str | Path]) -> list[Path]:
    out: list[Path] = []
    for s in sources:
        p = Path(s)
        out += sorted(p.rglob("*.slp")) if p.is_dir() else [p]
    return sorted(out)


def build_specs(paths: list[Path]) -> tuple[dict[str, dict], dict]:
    """Specs keyed by unit id (the converter's pipeline slug, so the rewrite and the converter output share folder names) and the estate."""
    with tempfile.TemporaryDirectory(prefix="sl-rewrite-") as tmp:
        proj = convert_files(list(paths), Path(tmp) / "conv")
    by_source = {str(Path(r.source).resolve()) if r.source else None: r for r in proj.pipelines}
    loaded = []
    for p in sorted(paths):
        try:
            pipe = load(p)
        except SlpError:
            continue
        if pipe.snaps:
            res = by_source.get(str(Path(p).resolve()))
            loaded.append((p, pipe, res))
    by_name: dict[str, str] = {}
    for p, pipe, res in loaded:
        uid = res.slug if res else slug(Path(p).stem, 48)
        for x in (pipe.name, Path(p).stem, slug(Path(p).stem, 48)):
            if x:
                by_name.setdefault(x, uid)
    specs = {}
    for p, pipe, res in loaded:
        uid = res.slug if res else slug(Path(p).stem, 48)
        specs[uid] = build_unit(pipe, Path(p).name, uid, res, by_name)
    return specs, build_estate(specs, proj.skipped)


# ---------------------------------------------------------------- markdown


def _j(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)


def _cell(v: Any) -> str:
    return str(v).replace("|", "\\|").replace("\n", " ")


def _setting_line(k: str, v: dict) -> str:
    val = v["value"]
    shown = val if isinstance(val, str) else _j(val)
    return f"  - `{k}` {'(expression)' if v['expression'] else '(literal)'}: `{_cell(shown)}`"


def render_spec_md(s: dict) -> str:
    cv = s["converter"]
    L = [f"# Pipeline `{s['unit']}` (unit `{s['unit_id']}`)", "",
         f"Source: `{s['source']}`. Facts read from the `.slp` export; nothing was run against SnapLogic. Statements marked *inferred* are not facts.", "",
         f"Converter today: **{cv['disposition']}** ({cv['counts'][NATIVE]} native, {cv['counts'][TODO]} native-with-todo, {cv['counts'][STUB]} stub, "
         f"{cv['counts'][UNSUPPORTED]} unsupported of {len(s['snaps'])} snaps)." + (f" {s['redacted_values']} credential-looking literal value(s) were replaced with `{PLACEHOLDER}`." if s["redacted_values"] else ""), ""]
    if s["rewrite_reasons"]:
        L += ["Why this pipeline may need the rewrite route:", ""] + [f"- {x}" for x in s["rewrite_reasons"]] + [""]
    L += ["## Parameters", ""]
    if s["parameters"]:
        L += ["| Key | Default | Type | Required | Description |", "|---|---|---|---|---|"]
        L += [f"| `{p['key']}` | `{_cell(p['default'])}` | {p['data_type'] or '-'} | {p['required']} | {_cell(p['description'] or '')} |" for p in s["parameters"]]
    else:
        L.append("None.")
    L += ["", "## Accounts (names and classes only; values are never in the export)", ""]
    if s["accounts"]:
        L += [f"- `{a['label']}` ({a['class'] or 'class not in export'}){' chosen at run time by an expression' if a['expression'] else ''}: snaps {', '.join(f'`{x}`' for x in a['snaps'])}"
              for a in s["accounts"]]
    else:
        L.append("None.")
    L += ["", "## Snaps", ""]
    for sn in s["snaps"]:
        c = sn["converter"]
        L += [f"### `{sn['id']}`: {sn['label'] or '(no label)'}", "",
              f"- class `{sn['class']}` v{sn['class_version']}; error behavior `{sn['error_behavior']}`",
              f"- views: in {sn['input_views'] or 'none'}, out {sn['output_views'] or 'none'}" + (f"; labels {sn['view_labels']}" if sn["view_labels"] else ""),
              f"- account: `{sn['account']['label']}` ({sn['account']['class']})" if sn["account"] else "- account: none",
              f"- converter: **{c['status']}**" + (f" via `{c['component']}`" if c["component"] else "")]
        L += [f"  - TODO: {t}" for t in c["todos"]]
        L += [f"  - note: {t}" for t in c["notes"]]
        if sn["rewrite_hint"]:
            L.append(f"- rewrite hint: {sn['rewrite_hint']}")
        L.append("- settings (verbatim; expressions are SnapLogic expression language, evaluated at run time):" if sn["settings"] else "- settings: none")
        L += [_setting_line(k, v) for k, v in sn["settings"].items()]
        L.append("")
    L += ["## Links (the order graph)", ""]
    L += [f"- `{l['src']}`.{l['src_view']} -> `{l['dst']}`.{l['dst_view']}{' (goto)' if l['goto'] else ''}" for l in s["links"]] or ["None."]
    L += ["", "## Open views (no link: SnapLogic takes documents in or hands them back here, e.g. to a parent's Pipeline Execute)", ""]
    L += [f"- {v['kind']} `{v['view']}` of `{v['snap']}` ({v['label']})" for v in s["open_views"]] or ["None."]
    L += ["", "## Child pipelines", ""]
    for c in s["children"]:
        tgt = c["resolved"] or c["raw"]
        how = ("chosen at run time by an expression" if c["runtime"] and not c["via_parameter"] else
               f"from parameter `{c['via_parameter']}` (default {c['resolved']!r}; a run may choose another)" if c["via_parameter"] else "literal")
        L.append(f"- `{c['snap']}` ({c['class']}, {c['label']}): `{_cell(tgt)}`, {how}; " + (f"in this export as unit `{c['in_export']}`" if c["in_export"] else "not in this export") +
                 (f"; parameters {_j(c['params'])}" if c.get("params") else ""))
    if not s["children"]:
        L.append("None.")
    L += ["", "## Error pipeline", ""]
    ep = s["error_pipeline"]
    L.append(f"`{ep['raw']}`: " + (f"in this export as unit `{ep['in_export']}`" if ep["in_export"] else "not in this export") if ep else "None.")
    if cv["warnings"] or s["loader_warnings"]:
        L += ["", "## Warnings", ""] + [f"- {w}" for w in s["loader_warnings"] + cv["warnings"]]
    L += ["", "## Must be preserved", ""] + [f"- {x}" for x in s["must_preserve"]]
    L += ["", "## Acceptable differences", ""] + [f"- {x}" for x in s["acceptable_differences"]]
    L += ["", "## Objects the header docstring must account for", "",
          "One line each, `<id>: replaced by `<asset key>`` / `folded into `<asset key>`` / `merged into `<asset key>`` / `dropped: <reason>`:", ""]
    L += [f"- `{a['id']}`: {a['what']}" for a in s["accounting"]]
    return "\n".join(L) + "\n"


def render_estate_md(e: dict, specs: dict[str, dict]) -> str:
    L = ["# SnapLogic estate", "", f"{len(e['units'])} pipeline(s). Facts read from the `.slp` exports; nothing was run against SnapLogic.", "",
         "## Pipelines", "", "| Unit | Pipeline | Snaps | Converter today | Root (no parent in the export) |", "|---|---|---|---|---|"]
    L += [f"| `{u}` | {_cell(specs[u]['unit'])} | {len(specs[u]['snaps'])} | {e['dispositions'][u]} | {'yes' if u in e['roots'] else 'no'} |" for u in e["units"]]
    L += ["", "## Who calls whom (Pipeline Execute, Pipeline Loop, error pipelines)", ""]
    for c in e["calls"]:
        L.append(f"- `{c['parent']}` -> `{_cell(c['child'])}` ({c['class']}" + (f", snap `{c['snap']}`" if c["snap"] else "") + ")" +
                 (f": in the export as `{c['in_export']}`" if c["in_export"] else ": not in the export") +
                 (" [run-time choice" + (f" via parameter `{c['via_parameter']}`" if c["via_parameter"] else "") + "]" if c["runtime"] else ""))
    if not e["calls"]:
        L.append("None.")
    L += ["", "## Shared accounts (one resource each, used by several pipelines)", ""]
    L += [f"- `{a['label']}` ({a['class']}): {', '.join(f'`{p}`' for p in a['pipelines'])}" for a in e["shared_accounts"]] or ["None."]
    if e["skipped"]:
        L += ["", "## Not loaded", ""] + [f"- `{x['source']}`: {x['reason']}" for x in e["skipped"]]
    return "\n".join(L) + "\n"


def write_all(specs: dict[str, dict], estate: dict, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for uid, s in sorted(specs.items()):
        for name, text in ((f"{uid}.spec.json", json.dumps(s, indent=1, sort_keys=True, default=str) + "\n"), (f"{uid}.spec.md", render_spec_md(s))):
            (out_dir / name).write_text(text, encoding="utf-8")
            written.append(out_dir / name)
    (out_dir / "estate.json").write_text(json.dumps(estate, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    (out_dir / "ESTATE.md").write_text(render_estate_md(estate, specs), encoding="utf-8")
    return written + [out_dir / "estate.json", out_dir / "ESTATE.md"]


def annotate_manifest(manifest: dict, specs: dict[str, dict]) -> int:
    """Stamp the converter's manifest (`coverage.json`): every pipeline gets `route: converter` unless already set, and the spec file of its unit."""
    n = 0
    for uid, p in (manifest.get("pipelines") or {}).items():
        p.setdefault("route", "converter")
        if uid in specs:
            p["rewrite_spec"] = f"{uid}.spec.json"
            n += 1
    return n
