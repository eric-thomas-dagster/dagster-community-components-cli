"""Which dagster-community-components release the generated project pins, and the gate for options that land in the
next release. A handler that needs a component option newer than REGISTRY_MIN checks `has(REGISTRY_NEXT)`: until
REGISTRY_MIN is raised to that release (after it is on PyPI) the tool keeps its runtime (`alteryx_rt`) conversion, so a
generated project never needs an unreleased registry."""
from __future__ import annotations

REGISTRY_MIN = "0.10.234"
# 0.10.234 (templates PRs #236, #238, #241, #242, #243; on PyPI 2026-12-15, so the gate is on): sort dictionary_order_style,
# summarize dropna_groups/sum_all_null, dataframe_from_csv has_header/read_mode, dataframe_to_csv header/line_terminator/empty
# delimiter, file writers file_name_from_field. Set REGISTRY_NEXT to the following release when a switch needs it.
REGISTRY_NEXT = "0.10.234"


def _v(s: str) -> tuple[int, ...]:
    return tuple(int(x) for x in s.split("."))


def has(version: str) -> bool:
    """True when the pinned minimum registry release includes `version`'s component options."""
    return _v(REGISTRY_MIN) >= _v(version)
