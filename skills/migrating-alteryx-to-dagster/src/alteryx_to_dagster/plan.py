"""What each Alteryx tool becomes: the plan the converter emits and the report describes."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Status of one tool in the generated project
COMPONENT = "component"  # a registry component (YAML), nothing left to decide
COMPONENT_TODO = "component-with-todo"  # a registry component, with an assumption or setting to confirm (named in todos)
PYTHON = "python"  # a Python asset (no registry component fits; the reason is in notes)
PYTHON_TODO = "python-with-todo"
STUB = "stub"  # known tool, not converted: an asset that fails with ALTERYX-CAVEAT
UNSUPPORTED = "unsupported"  # unknown tool: an asset that fails with ALTERYX-CAVEAT
DROPPED = "dropped"  # no runtime meaning in Dagster (Browse, comments, containers, interface tools): reason in notes
PASSTHROUGH = "passthrough"  # forwards its input unchanged (Block Until Done, ...): no asset of its own
INLINED = "inlined"  # a macro call whose tools were spliced into the workflow

STATUSES = (COMPONENT, COMPONENT_TODO, PYTHON, PYTHON_TODO, STUB, UNSUPPORTED, DROPPED, PASSTHROUGH, INLINED)
COMPUTE = (COMPONENT, COMPONENT_TODO, PYTHON, PYTHON_TODO, STUB, UNSUPPORTED)


@dataclass
class YamlDoc:
    component: str  # registry class, e.g. "FilterComponent"
    attributes: dict[str, Any]
    comment: str = ""  # written above the document


@dataclass
class PyAsset:
    name: str  # function name
    source: str  # the full decorated function


@dataclass
class ToolPlan:
    tool_id: str
    tool: str  # short plugin name (or Macro:<stem>)
    label: str  # annotation, shortened
    status: str = UNSUPPORTED
    registry: list[str] = field(default_factory=list)  # registry component ids used (e.g. ["filter"])
    outputs: dict[str, str] = field(default_factory=dict)  # Alteryx output anchor -> asset name
    docs: list[YamlDoc] = field(default_factory=list)
    python: list[PyAsset] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # what it became and every known semantic difference
    todos: list[str] = field(default_factory=list)  # decisions for a person (also in the asset's description)
    formulas: list[dict] = field(default_factory=list)  # {field, alteryx, python | error}
    python_reason: str = ""  # why no registry component fits (for status python*)
    connections: list[str] = field(default_factory=list)  # data connections / files named by the tool
    env: list[str] = field(default_factory=list)  # environment variables the asset needs
    setup: list[str] = field(default_factory=list)  # deployment steps that are not open decisions (set a connection env var)

    def to_json(self) -> dict:
        return {
            "tool_id": self.tool_id, "tool": self.tool, "label": self.label, "status": self.status,
            "registry": self.registry, "outputs": self.outputs, "notes": self.notes, "todos": self.todos,
            "formulas": self.formulas, "python_reason": self.python_reason, "connections": self.connections, "env": self.env, "setup": self.setup,
        }


_SECRET = re.compile(r"(?i)\b(pwd|password|passwd|secret|token|api_?key|access_?key)\s*=\s*[^;|'\"\s]*")
_ENC = re.compile(r"__EncPwd\d*__[^;|'\"\s]*")


def redact(text: str) -> str:
    """Hide credential values inside connection strings (PWD=..., Password=..., Alteryx-encrypted __EncPwd1__...)."""
    if not isinstance(text, str):
        return text
    return _ENC.sub("***", _SECRET.sub(lambda m: m.group(1) + "=***", text))


def _redact_any(v):
    if isinstance(v, str):
        return redact(v)
    if isinstance(v, list):
        return [_redact_any(x) for x in v]
    if isinstance(v, dict):
        return {k: _redact_any(x) for k, x in v.items()}
    return v


def redact_plan(p: "ToolPlan") -> None:
    """Applied to every tool plan after conversion, so no handler can leak a credential into a report, YAML or Python."""
    p.notes = [redact(n) for n in p.notes]
    p.todos = [redact(n) for n in p.todos]
    p.setup = [redact(n) for n in p.setup]
    p.connections = [redact(n) for n in p.connections]
    p.label = redact(p.label)
    p.formulas = [_redact_any(f) for f in p.formulas]
    for d in p.docs:
        d.attributes = _redact_any(d.attributes)
        d.comment = redact(d.comment) if d.comment else d.comment
    for a in p.python:
        a.source = redact(a.source)


_CRED_KEY = re.compile(r"(?i)^\s*(pwd|password|passwd|pass|uid|user\s*id|userid|user|username|user\s*name|token|secret|key|apikey|api_key|accesskey|access_key|secretkey|secret_key|account\s*key)\s*$")


def conn_env_name(loc: str) -> str:
    """The environment variable for a connection, named from the parts of the connection string that are not credentials
    (DSN, driver, server, database, alias...). Password and user values, and Alteryx-encrypted values, never reach the name:
    a name is copied into code, YAML, .env.example and reports."""
    from .model import slug
    text = _ENC.sub("", loc or "")
    parts = []
    for seg in re.split(r"[;&]", text):
        k, eq, _v = seg.partition("=")
        if eq and _CRED_KEY.match(k):
            continue
        parts.append(seg)
    return "ALTERYX_CONN_" + slug(";".join(parts) or "db", 30).upper()
