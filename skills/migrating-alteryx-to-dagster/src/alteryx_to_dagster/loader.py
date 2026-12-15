"""Read Alteryx workflows into the typed model.

Formats: .yxmd (workflow), .yxmc (macro), .yxwz (analytic app): all the same XML root, <AlteryxDocument yxmdVer=...> with
<Nodes>, <Connections> and <Properties>. .yxzp (package) and .yxmz are zip files; load_bundle() extracts one to a
directory and returns its top-level workflows (the shallowest .yxmd/.yxwz), with the bundled macros resolvable by path.

Prior art: the node walk (GuiSettings/@Plugin, EngineSettings/@Macro, ChildNodes recursion, Connection/@name ordering of
multi-input tools) follows eric-thomas-dagster/alteryx-to-dagster `parser.py`. Added here: disabled Tool Containers,
MetaInfo kept per output anchor, user AnnotationText preferred over DefaultAnnotationText, workflow constants, wireless
connections, and errors that name the file instead of a bare ParseError.
"""
from __future__ import annotations

import shutil
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from .model import Connection, Constant, FieldInfo, Tool, Workflow

WORKFLOW_SUFFIXES = (".yxmd", ".yxmc", ".yxwz")
BUNDLE_SUFFIXES = (".yxzp", ".yxmz")


class WorkflowError(Exception):
    pass


def load(path: str | Path) -> Workflow:
    p = Path(path)
    if p.suffix.lower() not in WORKFLOW_SUFFIXES:
        raise WorkflowError(f"{p}: not an Alteryx workflow ({', '.join(WORKFLOW_SUFFIXES)}); use load_bundle() for {', '.join(BUNDLE_SUFFIXES)}")
    try:
        root = ET.parse(p).getroot()
    except ET.ParseError as e:
        raise WorkflowError(f"{p}: invalid XML ({e})") from e
    except OSError as e:
        raise WorkflowError(f"{p}: {e}") from e
    return from_root(root, p)


def from_root(root: ET.Element, path: Path) -> Workflow:
    if root.tag != "AlteryxDocument":
        raise WorkflowError(f"{path}: root element is <{root.tag}>, expected <AlteryxDocument>")
    wf = Workflow(path=path, kind=path.suffix.lower().lstrip("."), version=root.get("yxmdVer", ""), name=path.stem)
    nodes = root.find("Nodes")
    if nodes is None:
        raise WorkflowError(f"{path}: no <Nodes>")
    for n in nodes.findall("Node"):
        _walk(n, wf, container="", disabled=False)
    conns = root.find("Connections")
    ids = {t.tool_id for t in wf.tools}
    if conns is not None:
        for c in conns.findall("Connection"):
            o, d = c.find("Origin"), c.find("Destination")
            if o is None or d is None:
                wf.warnings.append("a <Connection> without Origin or Destination was skipped")
                continue
            conn = Connection(
                origin=o.get("ToolID", ""), origin_anchor=o.get("Connection", "Output"),
                dest=d.get("ToolID", ""), dest_anchor=d.get("Connection", "Input"),
                name=c.get("name", ""), wireless=c.get("Wireless", "").lower() == "true",
            )
            for end in (conn.origin, conn.dest):
                if end not in ids:
                    wf.warnings.append(f"connection {conn.origin}.{conn.origin_anchor} -> {conn.dest}.{conn.dest_anchor} names unknown tool {end}")
            wf.connections.append(conn)
    props = root.find("Properties")
    if props is not None:
        for k in props.findall("Constants/Constant"):
            num = k.find("IsNumeric")
            wf.constants.append(Constant(
                namespace=k.findtext("Namespace", ""), name=k.findtext("Name", ""), value=k.findtext("Value", "") or "",
                is_numeric=(num is not None and num.get("value", "").lower() == "true")))
    for q in root.iter("Question"):  # app / macro questions with their saved default answers
        tid, d = q.find("ToolId"), q.find("Default")
        if tid is not None and d is not None and tid.get("value"):
            wf.question_defaults[tid.get("value")] = d.get("value", d.text or "") or ""
    for t in wf.tools:
        if t.short == "MacroInput":
            wf.macro_inputs.append(t.tool_id)
        elif t.short == "MacroOutput":
            wf.macro_outputs.append(t.tool_id)
    return wf


def _walk(n: ET.Element, wf: Workflow, container: str, disabled: bool) -> None:
    tid = n.get("ToolID", "")
    gui = n.find("GuiSettings")
    eng = n.find("EngineSettings")
    plugin = gui.get("Plugin", "") if gui is not None else ""
    macro = eng.get("Macro", "") if eng is not None else ""
    pos = gui.find("Position") if gui is not None else None
    props = n.find("Properties")
    cfg = props.find("Configuration") if props is not None else None
    ann = props.find("Annotation") if props is not None else None
    user_ann = (ann.findtext("AnnotationText") or "").strip() if ann is not None else ""
    default_ann = ""
    if ann is not None:
        default_ann = (ann.findtext("DefaultAnnotationText") or ann.get("DefaultAnnotationText") or "").strip()
    meta: dict[str, list[FieldInfo]] = {}
    if props is not None:
        for mi in props.findall("MetaInfo"):
            anchor = mi.get("connection") or "Output"
            meta[anchor] = [FieldInfo(f.get("name", ""), f.get("type", ""), f.get("size", ""), f.get("scale", ""))
                            for f in mi.findall("RecordInfo/Field")]
    tool = Tool(
        tool_id=tid, plugin=plugin, macro=macro,
        engine_dll=eng.get("EngineDll", "") if eng is not None else "",
        engine_entry=eng.get("EngineDllEntryPoint", "") if eng is not None else "",
        config=cfg if cfg is not None else ET.Element("Configuration"),
        annotation=user_ann or default_ann, user_annotation=user_ann, meta=meta,
        container=container, disabled=disabled,
        position=(float(pos.get("x", 0) or 0), float(pos.get("y", 0) or 0)) if pos is not None else (0.0, 0.0),
    )
    if tid:
        wf.tools.append(tool)
    is_container = plugin.endswith("ToolContainer.ToolContainer")
    child_disabled = disabled or (is_container and tool.flag("Disabled"))
    for cn in n.findall("ChildNodes"):
        for sub in cn.findall("Node"):
            _walk(sub, wf, container=tid if is_container else container, disabled=child_disabled)


def load_bundle(path: str | Path, extract_to: str | Path | None = None) -> tuple[list[Workflow], Path]:
    """Extract a .yxzp/.yxmz and load its top-level workflows (shallowest .yxmd/.yxwz; a bundle of only macros loads those)."""
    p = Path(path)
    out = Path(extract_to) if extract_to else Path(tempfile.mkdtemp(prefix=f"yxzp_{p.stem[:20]}_"))
    out.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            for m in names:
                target = (out / m).resolve()
                if not str(target).startswith(str(out.resolve())):
                    raise WorkflowError(f"{p}: member {m!r} would extract outside the target directory")
            z.extractall(out)
    except zipfile.BadZipFile as e:
        raise WorkflowError(f"{p}: not a zip package ({e})") from e
    wfs = [n for n in names if n.lower().endswith((".yxmd", ".yxwz"))] or [n for n in names if n.lower().endswith(".yxmc")]
    if not wfs:
        raise WorkflowError(f"{p}: package holds no .yxmd, .yxwz or .yxmc")
    depth = min(n.count("/") for n in wfs)
    loaded = []
    for n in sorted(x for x in wfs if x.count("/") == depth):
        wf = load(out / n)
        wf.bundle_files = sorted(x for x in names if not x.endswith("/"))
        loaded.append(wf)
    return loaded, out


def discover(paths: list[str | Path]) -> list[Path]:
    """Every workflow or package under the given files/directories, sorted; macros (.yxmc) are not listed (they are resolved from their callers)."""
    found: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            found += [f for f in p.rglob("*") if f.suffix.lower() in (".yxmd", ".yxwz") + BUNDLE_SUFFIXES]
        elif p.suffix.lower() in WORKFLOW_SUFFIXES + BUNDLE_SUFFIXES:
            found.append(p)
        else:
            raise WorkflowError(f"{p}: not a workflow, package or directory")
    return sorted(set(found))


def cleanup(dirs: list[Path]) -> None:
    for d in dirs:
        shutil.rmtree(d, ignore_errors=True)
