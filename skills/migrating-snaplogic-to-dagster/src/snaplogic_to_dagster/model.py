"""Typed model of a SnapLogic pipeline export (.slp).

Every field here was read from real .slp samples (see docs/DESIGN.md); anything not seen is not modelled.
Settings are kept as the raw `{"value": ..., "expression": bool}` leaves reduced to `Setting`, so a later converter can tell a literal from an expression.
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Setting:
    """One snap or pipeline setting. `expression` is True when SnapLogic marks the value as an expression (evaluated at run time), not a literal."""
    value: Any
    expression: bool = False


@dataclass(frozen=True)
class AccountRef:
    """A snap's reference to an Account (the connection object). Only the label and class are kept; credentials never live in a .slp."""
    label: str | None
    ref_class_id: str | None
    expression: bool = False     # the account is chosen at run time by an expression (label holds the expression text, e.g. a pipeline parameter)


@dataclass(frozen=True)
class Snap:
    instance_id: str
    class_id: str
    class_version: int | None
    label: str | None
    settings: dict[str, Setting]
    account: AccountRef | None
    input_views: tuple[str, ...]
    output_views: tuple[str, ...]
    error_behavior: str | None   # "fail", "ignore", "route to error view" and so on, as exported
    view_labels: tuple = ()      # (view id, label) pairs where a view's label differs from its id (Multi Join names its right inputs by label)


@dataclass(frozen=True)
class Link:
    src_id: str
    src_view: str
    dst_id: str
    dst_view: str
    is_goto: bool = False
    label: str | None = None


@dataclass(frozen=True)
class Parameter:
    key: str
    default: Any
    data_type: str | None
    required: bool
    description: str | None


@dataclass(frozen=True)
class Task:
    """A SnapLogic task (.slt): what runs a pipeline, when, and with which parameters. The bearer token some hold is never kept."""
    name: str
    source: str
    pipeline_path: str | None
    parameters: dict             # pipeline parameter values that override the pipeline's defaults
    schedule: dict               # as exported: {} (triggered), a start with no repeat (once), or repeat {by, cron, ...} and time_zone
    enabled: bool = True
    notifies: tuple = ()         # the run states it sends a notification for
    has_token: bool = False


@dataclass
class Pipeline:
    name: str | None
    class_id: str            # "com-snaplogic-pipeline" (the fqid shape's "com-snaplogic-pipeline_9" is split)
    class_version: int | None
    source_path: str | None  # the file or the export's own path_id when present
    path_id: str | None
    author: str | None
    parameters: list[Parameter] = field(default_factory=list)
    snaps: list[Snap] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    error_pipeline: Any = None
    imports: Any = None
    warnings: list[str] = field(default_factory=list)
    dropped: list = field(default_factory=list)      # (Snap, reason) the converter took out because SnapLogic does not run them
    cut_views: set = field(default_factory=set)      # (snap id, output view) whose link went to a dropped snap

    def snap(self, instance_id: str) -> Snap | None:
        return next((s for s in self.snaps if s.instance_id == instance_id), None)
