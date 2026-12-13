"""Helpers for reading a generated project: one module per pipeline at defs/<pipeline>/pipeline.py, shared resources in defs/resources.py."""
import importlib
import types
from pathlib import Path


def pipeline_code(defs_dir: Path) -> str:
    """The generated source of every pipeline module, concatenated."""
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(Path(defs_dir).glob("*/pipeline.py")))


def pipelines(pkg: str, defs_dir: Path | None = None) -> types.SimpleNamespace:
    """Every pipeline module's names in one namespace, plus `resources` (defs/resources.py, or {})."""
    root = Path(importlib.import_module(pkg).__file__).parent / "defs" if defs_dir is None else Path(defs_dir)
    ns = types.SimpleNamespace()
    for p in sorted(root.glob("*/pipeline.py")):
        ns.__dict__.update({k: v for k, v in vars(importlib.import_module(f"{pkg}.defs.{p.parent.name}.pipeline")).items() if not k.startswith("__")})
    ns.resources = {}
    if (root / "resources.py").exists():
        ns.resources = dict(importlib.import_module(f"{pkg}.defs.resources").resources().resources or {})
    return ns


def executable(defs) -> list:
    """The assets a test can materialize: everything but the lineage assets (external specs)."""
    return [a for a in defs.assets if getattr(a, "is_executable", False)]
