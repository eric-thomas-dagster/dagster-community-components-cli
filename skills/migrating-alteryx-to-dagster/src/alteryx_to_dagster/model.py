"""Typed model of an Alteryx workflow (.yxmd / .yxmc / .yxwz), as read by loader.py.

Only what was observed in real workflow XML is modelled (docs/DESIGN.md lists the shapes and where they were read).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class FieldInfo:
    """One field of a <MetaInfo><RecordInfo>: what Alteryx last saw on an output anchor (stale if the workflow changed since its last run)."""

    name: str
    type: str = ""
    size: str = ""
    scale: str = ""


@dataclass
class Tool:
    tool_id: str
    plugin: str  # GuiSettings/@Plugin, e.g. "AlteryxBasePluginsGui.Filter.Filter"; "" for a macro call
    macro: str = ""  # EngineSettings/@Macro for a macro call (relative or absolute .yxmc path, as written)
    engine_dll: str = ""
    engine_entry: str = ""
    config: ET.Element = field(default_factory=lambda: ET.Element("Configuration"))
    annotation: str = ""  # the user's AnnotationText, else Alteryx's DefaultAnnotationText
    user_annotation: str = ""
    meta: dict[str, list[FieldInfo]] = field(default_factory=dict)  # output anchor name -> fields
    container: str = ""  # tool_id of the enclosing Tool Container ("" at top level)
    disabled: bool = False  # inside a disabled Tool Container: Alteryx does not run it
    position: tuple[float, float] = (0.0, 0.0)

    @property
    def short(self) -> str:
        """The tool's short name: 'Filter' for AlteryxBasePluginsGui.Filter.Filter, the macro file stem for a macro call."""
        if self.plugin:
            return self.plugin.split(".")[-1]
        if self.macro:
            return "Macro:" + Path(self.macro.replace("\\", "/")).stem
        if self.engine_entry:
            return self.engine_entry  # a plugin with no GUI class, named by its engine DLL entry point (e.g. AlteryxPlugin_SdPrint)
        return "Unknown"

    def text(self, path: str, default: str = "") -> str:
        el = self.config.find(path)
        if el is None:
            return default
        return el.text if el.text is not None else default

    def attr(self, path: str, name: str = "value", default: str = "") -> str:
        el = self.config.find(path) if path else self.config
        if el is None:
            return default
        return el.get(name, default)

    def flag(self, path: str, default: bool = False) -> bool:
        el = self.config.find(path)
        if el is None:
            return default
        v = el.get("value", el.text or "")
        return v.strip().lower() in ("true", "1", "yes")

    def output_fields(self, anchor: str = "Output") -> list[FieldInfo]:
        return self.meta.get(anchor) or []


@dataclass
class Connection:
    origin: str
    origin_anchor: str  # Output, True, False, Join, Left, Right, Unique, Duplicates, ...
    dest: str
    dest_anchor: str  # Input, Left, Right, Source, Targets, Input2, ... (Union/Join Multiple: Input, with `name` giving #1, #2 ...)
    name: str = ""  # Connection/@name, e.g. "#2": orders the inputs of multi-input tools
    wireless: bool = False


@dataclass
class Constant:
    namespace: str  # User, Engine, Question
    name: str
    value: str
    is_numeric: bool = False


@dataclass
class Workflow:
    path: Path
    kind: str  # yxmd, yxmc, yxwz
    version: str = ""
    tools: list[Tool] = field(default_factory=list)
    connections: list[Connection] = field(default_factory=list)
    constants: list[Constant] = field(default_factory=list)
    macro_inputs: list[str] = field(default_factory=list)
    macro_outputs: list[str] = field(default_factory=list)
    bundle_files: list[str] = field(default_factory=list)  # every file inside a .yxzp (relative names)
    warnings: list[str] = field(default_factory=list)
    name: str = ""
    question_defaults: dict[str, str] = field(default_factory=dict)  # interface tool id -> saved default answer (Properties/RuntimeProperties Questions)

    def by_id(self) -> dict[str, Tool]:
        return {t.tool_id: t for t in self.tools}

    def inputs_of(self, tool_id: str) -> list[Connection]:
        """Incoming connections in Alteryx's input order: anchor, then #n from the connection name (#1 is unnamed)."""
        ins = [c for c in self.connections if c.dest == tool_id]
        return sorted(ins, key=lambda c: (c.dest_anchor, _conn_order(c.name)))

    def outputs_of(self, tool_id: str) -> list[Connection]:
        return [c for c in self.connections if c.origin == tool_id]


def _conn_order(name: str) -> int:
    m = re.match(r"#(\d+)", name or "")
    return int(m.group(1)) if m else 1


def slug(text: str, max_len: int = 40) -> str:
    s = re.sub(r"[^0-9a-zA-Z]+", "_", text or "").strip("_").lower()
    if not s:
        s = "x"
    if s[0].isdigit():
        s = "n" + s
    return s[:max_len].rstrip("_")
