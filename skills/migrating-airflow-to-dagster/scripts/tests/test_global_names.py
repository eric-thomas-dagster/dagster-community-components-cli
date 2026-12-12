"""A callable that declares `global x` needs the module's `x = ...`: the converter copies it with the function."""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import convert_ir as C  # noqa: E402


def test_global_names_are_dependencies() -> None:
    fn = ast.parse(
        "def f(path):\n"
        "    global model, cache\n"
        "    if model is None:\n"
        "        model = load()\n"
        "    cache = {}\n"
        "    return model(path)\n"
    ).body[0]
    free = C._free_names(fn)
    assert {"model", "cache", "load"} <= free
    assert "path" not in free


def test_plain_assignment_stays_local() -> None:
    fn = ast.parse("def f():\n    model = 1\n    return model\n").body[0]
    assert "model" not in C._free_names(fn)
