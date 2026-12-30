"""Parse a dbt Cloud job's `execute_steps` (dbt CLI command strings) into structured steps."""

import shlex
from dataclasses import dataclass, field
from typing import Any

# commands whose nodes become Dagster assets / checks of the DbtProjectComponent
NODE_COMMANDS = {"build", "run", "seed", "snapshot", "test"}
# flags that change WHAT a step does and that the converted job carries to dbt as a run tag (DbtCloudProjectComponent)
CARRIED_VALUE_FLAGS = {"--vars", "--target", "-t", "--threads", "--warn-error-options", "--indirect-selection", "--event-time-start", "--event-time-end"}
CARRIED_BOOL_FLAGS = {"--full-refresh", "-f", "--fail-fast", "-x", "--warn-error", "--empty", "--store-failures", "--no-partial-parse"}
SELECT_FLAGS = {"--select", "-s", "--models", "-m"}
STATE_FLAGS_VALUE = {"--state", "--defer-state"}
STATE_FLAGS_BOOL = {"--defer", "--favor-state", "--no-defer"}
# selection methods that depend on run state or artifacts, so cannot be resolved from a manifest alone
STATE_METHODS = ("state:", "result:", "source_status:")


@dataclass
class Step:
    raw: str
    command: str = ""                 # build, run, test, seed, snapshot, run-operation, source freshness, docs generate, ...
    select: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    selector: str | None = None
    resource_types: list[str] = field(default_factory=list)
    carried: list[str] = field(default_factory=list)     # flags + values passed through to dbt, in order
    state_flags: list[str] = field(default_factory=list)
    macro: str | None = None
    macro_args: str | None = None
    unknown: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def selects_nodes(self) -> bool:
        return self.command in NODE_COMMANDS

    @property
    def uses_state(self) -> bool:
        return any(s.startswith(STATE_METHODS) or any(f"{sep}{m}" in s for m in STATE_METHODS for sep in ("+", "@", ",")) for s in self.select + self.exclude) or bool(self.state_flags)

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], "")}


def _split_values(tokens: list[str], i: int) -> tuple[list[str], int]:
    """Values of a multi-value flag (--select a b c) up to the next flag."""
    vals: list[str] = []
    while i < len(tokens) and not tokens[i].startswith("-"):
        vals.append(tokens[i])
        i += 1
    return vals, i


def parse_step(raw: str) -> Step:
    st = Step(raw=raw)
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError as exc:
        st.error = f"cannot split command: {exc}"
        return st
    if tokens and tokens[0] == "dbt":
        tokens = tokens[1:]
    if not tokens:
        st.error = "empty command"
        return st
    lead = 0
    while lead < len(tokens) and tokens[lead].startswith("-"):          # global flags may come before the command
        lead += 2 if tokens[lead] in CARRIED_VALUE_FLAGS | STATE_FLAGS_VALUE else 1
    if lead >= len(tokens):
        st.error = "no dbt command"
        return st
    tokens = tokens[lead:] + tokens[:lead]
    cmd = tokens[0]
    i = 1
    if cmd in ("source", "docs") and len(tokens) > 1 and not tokens[1].startswith("-"):
        cmd = f"{cmd} {tokens[1]}"
        i = 2
    if cmd == "source snapshot-freshness":
        cmd = "source freshness"
    st.command = cmd
    if cmd == "run-operation":
        if i < len(tokens) and not tokens[i].startswith("-"):
            st.macro = tokens[i]
            i += 1
    while i < len(tokens):
        t = tokens[i]
        name, eq, inline = t.partition("=") if t.startswith("--") else (t, "", "")
        if name in SELECT_FLAGS:
            vals, i = ([inline], i + 1) if eq else _split_values(tokens, i + 1)
            st.select += vals
            continue
        if name == "--exclude":
            vals, i = ([inline], i + 1) if eq else _split_values(tokens, i + 1)
            st.exclude += vals
            continue
        if name == "--selector":
            st.selector = inline if eq else (tokens[i + 1] if i + 1 < len(tokens) else None)
            i += 1 if eq else 2
            continue
        if name in ("--resource-type", "--resource-types"):
            vals, i = ([inline], i + 1) if eq else _split_values(tokens, i + 1)
            st.resource_types += vals
            continue
        if name == "--args" and cmd == "run-operation":
            st.macro_args = inline if eq else (tokens[i + 1] if i + 1 < len(tokens) else None)
            i += 1 if eq else 2
            continue
        if name in CARRIED_VALUE_FLAGS:
            val = inline if eq else (tokens[i + 1] if i + 1 < len(tokens) else "")
            st.carried += [{"-t": "--target"}.get(name, name), val]
            i += 1 if eq else 2
            continue
        if name in CARRIED_BOOL_FLAGS:
            st.carried.append({"-f": "--full-refresh", "-x": "--fail-fast"}.get(name, name))
            i += 1
            continue
        if name in STATE_FLAGS_VALUE:
            st.state_flags += [name, inline if eq else (tokens[i + 1] if i + 1 < len(tokens) else "")]
            i += 1 if eq else 2
            continue
        if name in STATE_FLAGS_BOOL:
            st.state_flags.append(name)
            i += 1
            continue
        st.unknown.append(t)
        i += 1
    return st


def parse_steps(steps: list[str] | None) -> list[Step]:
    return [parse_step(s) for s in steps or [] if isinstance(s, str) and s.strip()]
