"""Guard: no tracked file may contain the postponed-annotations future import.

Dagster resolves type hints at runtime (component schemas, resources, config, asset signatures). Postponed
annotations turn every hint into a string and break that resolution, so the import is banned across the whole
repo: CLI code, skill scripts and tools, tests, docs and examples, and any code a skill or converter generates.
"""

import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
THIS = Path(__file__).resolve()
# Built from parts so this file does not match its own pattern.
FUTURE = "from " + "__future__" + r"\s+import\s+(\(\s*)?annotations\b"
PATTERN = re.compile(r"^\s*" + FUTURE, re.M)


def _tracked_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True).stdout
    return [REPO / p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def test_no_future_annotations_anywhere() -> None:
    offenders = []
    for path in _tracked_files():
        if path.resolve() == THIS or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192]:  # binary
            continue
        text = data.decode("utf-8", "replace")
        for m in PATTERN.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            offenders.append(f"{path.relative_to(REPO).as_posix()}:{line}")
    assert not offenders, (
        "Remove the postponed-annotations future import (Dagster resolves type hints at runtime):\n  "
        + "\n  ".join(offenders)
    )
