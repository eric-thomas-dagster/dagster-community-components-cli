"""Rewrite route, step 2: `rewrite/<unit>.prompt.md` (and `ESTATE.prompt.md`), a self-contained prompt that asks Claude to
write one workflow's Dagster code from scratch, from its spec. Deterministic text around the spec; no secret value (the
spec has none). It spends model effort per workflow: use it where the converter stubs or leaves TODOs, or where idiomatic
output matters (SKILL.md, "Two routes")."""
from __future__ import annotations

DCC = "skills/dagster-community-components/SKILL.md"

HIERARCHY = f"""1. Load the **`dagster-expert`** skill (by name) and follow it for every Dagster name, signature and project layout. Create the project with
   `uvx create-dagster project <name> --uv-sync` if it does not exist (never by hand). Check every API with `dg` (`dg list components --json`, `--help`) or
   the installed source. Do not invent an API.
2. Load the **`dagster-community-components`** skill (for agents that load skills from files: `{DCC}`). Its hard rules apply: never invent a component id,
   field or CLI flag; search by capability (`dagster-component search "<keywords>" --json`) before concluding nothing exists; read the schema
   (`dagster-component schema <id> --format json`) before writing a `defs.yaml`; registry component first, official integration second, hand-written code last.
3. Read this skill's `reference/semantics.md` (Alteryx behaviour, with sources), `reference/mapping.md` (what each tool maps to and where registry
   components differ from Alteryx) and `reference/formula-coverage.md` (expression functions). A registry component whose notes in the spec say it
   differs from Alteryx (Join, Summarize, Union, Unique ...) may be used only when the difference cannot change this workflow's result; say why in the header."""

IDIOMS = """- **One asset per data product.** An output the workflow writes, or a branch read by several tools, is an asset. Row-level tools that only prepare
  one of them (Select, Formula, Filter, Sort, Sample, Data Cleansing, Record ID) may be folded into that asset; the header says so per tool.
- **Multi-output tools keep every anchor that is used**: Filter True/False, Join J/L/R, Unique U/D become separate assets (or one multi-asset), never a
  silently dropped branch.
- **Alteryx semantics, not pandas defaults.** Expressions: Null propagation, case-insensitive `=` on strings, `IIF`/`IF` on Null takes the else branch,
  string-to-number conversions as documented. Join: unmatched rows go to L/R, duplicate names get `Right_` (dropped when the left field is deselected),
  Join Multiple names clashing fields `Input_#n_`. Summarize keeps a Null group and sums only-Null groups to Null. Union by name, missing fields Null.
  You may copy the converter's `alteryx_rt.py` (in the converter project's package) and call it for these rules, or write pandas that gives the same
  result; say which in the header.
- **Batch and iterative macros**: a batch macro is the macro's logic applied per control record (often a group-by or a parameterised read); an iterative
  macro is a loop until no record reaches the iteration output. Write that logic directly; partitions are acceptable when each control value is a
  natural partition (say so).
- **Files under `ALTERYX_DATA_DIR`**: read and write with the converter's convention (an absolute Windows path becomes `${ALTERYX_DATA_DIR}/<file name>`,
  a relative one is relative to it), so the gates can run the unit on the sample inputs. Keep each output's file name, format and write mode;
  a `.yxdb` output becomes Parquet with the same stem (no writer exists), stated in the header.
- **Connections by name only**: databases read a SQLAlchemy URL from the environment variable the spec names (`ALTERYX_CONN_*`, `ALTERYX_MONGO_*`);
  never copy a server, user, password or token into code, YAML, tests or the header.
- **Analytic-app questions** become run config or environment variables (`ALTERYX_APP_<NAME>`), defaulting to the saved default in the spec.
- **No invented business rules.** Asset checks only where the spec shows something checkable (an output that must not be empty because a later tool
  requires a record, a field type). A loud stub (`raise Exception("ALTERYX-CAVEAT: <reason>")`) is the only acceptable placeholder for a tool you cannot
  port (a predictive model, a missing macro); a body that returns success is never acceptable, and the gate rejects a unit that still has a stub."""

HEADER_RULE = """- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_id>/__init__.py`) are a docstring that accounts for every tool under
  "Objects the header docstring must account for" in the spec, one line per tool: `<tool id> (<type>): replaced by `<asset key>`` / `folded into `<asset key>`` /
  `merged into `<asset key>`` / `dropped: <reason>`. Name only the replacing asset(s) or sensor in backticks right after the verb, and put details after a
  parenthesis or a semicolon (a later backticked name is read as another replacement). An output or result tool may not be dropped. After the list: the registry
  components used with their validation tier, whether `alteryx_rt` is used, and every behaviour you could not preserve or verify (stated, not hidden)."""


def _gates(spec: dict) -> str:
    uid = spec["unit_id"]
    return f"""Your rewrite is accepted only when
`alteryx-to-dagster accept rewrite/{uid}.spec.json --project <project root> --pkg <package> --data-dir <sample inputs> [--expected <files Alteryx wrote>]`
passes every gate (a gate that cannot run fails):

1. **definitions_load**: `dg check defs` passes in the project.
2. **completeness**: every tool in the spec's accounting list ({len(spec['accounting'])} here) has a header line.
3. **matches_spec**: every asset named in the header exists; each earlier-to-later pair of the graph ({len(spec['order_pairs'])} here) is kept (the later
   asset depends, directly or not, on the earlier one, or both are folded into the same asset); no output tool ({len(spec['outputs'])} here) and no result tool ({len(spec.get('results', []))} here) is dropped.
4. **no_stub_left**: no `ALTERYX-CAVEAT` and no `NotImplementedError` in the unit's code.
5. **no_secret_values**: a pattern scan of the unit's files finds no credential-looking literal.
6. **materializes**: every asset named in the header materializes on a copy of the sample inputs (`--data-dir`, with `ALTERYX_DATA_DIR` pointing at it).
7. **outputs_match_alteryx** (when `--expected` is given): each output file the rewrite writes equals the file Alteryx wrote from the same inputs (same
   fields, same rows, values normalised). Without `--expected` this gate says `not run`, and the acceptance says behaviour was not compared with Alteryx.
8. **matches_saved_answer** (when the workflow holds one; {len(spec.get('saved_answers', []))} here): an asset of the rewrite, other than the one the saved
   Text Input itself became, has the answer's fields with the same rows (order ignored, values normalised). Keep the result the answer checks as an asset.

A rewrite that fails a gate is not accepted; the converter's output stays what ships. Fix the cause and run the gates again; never edit the gate results.
Then compare the two routes: `alteryx-to-dagster equivalence rewrite/{uid}.spec.json --converter-project <converter project> --converter-pkg <pkg>
--rewrite-project <project root> --rewrite-pkg <package> --data-dir <sample inputs>`."""


def render_unit(spec: dict, spec_md: str, package: str = "my_pkg", converter_dir: str | None = None) -> str:
    uid, cv = spec["unit_id"], spec["converter"]
    where = (f"The converter's output for this workflow is under `{converter_dir}` (group `{uid}`; stubbed tools: {', '.join(cv['stubbed']) or 'none'}; "
             f"tools with TODOs: {', '.join(cv['with_todos']) or 'none'}). Read it as a reference draft: it shows each tool translated on its own, with "
             "the semantic notes the spec repeats. Keep its verified logic where it is right; do not copy its one-asset-per-tool structure."
             if converter_dir else
             f"No converter output path is given (stubbed tools: {', '.join(cv['stubbed']) or 'none'}; tools with TODOs: {', '.join(cv['with_todos']) or 'none'}). Work from the spec.")
    return f"""# Rewrite Alteryx workflow `{spec['unit']}` as idiomatic Dagster

You are writing the Dagster code for one Alteryx workflow from scratch. Do not translate the tools one for one: understand what the workflow
produces from the specification below, then build what a Dagster engineer would build for it, with the same outputs. The converter's output is a
reference draft and the fallback if your rewrite fails the gates.

## 1. Load the skills and follow them

{HIERARCHY}

## 2. The specification (facts; statements marked inferred are not facts)

{spec_md}

## 3. What to build: the target idioms

{IDIOMS}
- Preserve everything under "Must be preserved" in the spec; the "Acceptable differences" are yours to use.

## 4. Where to write it

- The workflow's definitions go under `src/{package}/defs/{uid}/`: registry-component YAML in `{uid}/components/defs.yaml`, hand-written modules in
  `{uid}/python/` (an `__init__.py` in each; a folder holding a `defs.yaml` does not load Python modules next to it), and the header docstring in
  `{uid}/__init__.py` as well. Put the unit's assets in group `{uid}` and define a job named `{uid}` over them.
{HEADER_RULE}
- Secrets: environment variables and resources only.

## 5. The acceptance gates

{_gates(spec)}

## 6. The converter's output (reference and fallback)

{where}

Say plainly in your final message what you could not preserve or verify.

## 7. Cost

This route spends model effort on every workflow (reading the spec, searching the registry, writing and iterating until the gates pass). Use it where
the converter stubs tools or leaves TODOs, or where idiomatic output matters; the converter stays the default for what it translates cleanly.
"""


def render_estate(estate: dict, estate_md: str, specs: dict[str, dict], package: str = "my_pkg") -> str:
    lines = "\n".join(f"- `{u}`: spec `{u}.spec.md`, prompt `{u}.prompt.md`, gates `alteryx-to-dagster accept rewrite/{u}.spec.json ...`" for u in estate["units"])
    return f"""# Rewrite a coherent Dagster project from several Alteryx workflows

You are writing ONE Dagster project for several workflows. Use the estate view to choose boundaries across workflows (a file one writes and another
reads becomes one asset the reader depends on; a macro several workflows call becomes one shared function or component), then write each workflow
following its own prompt so each can be gated on its own.

## 1. Load the skills and follow them

{HIERARCHY}

## 2. The estate (facts)

{estate_md}

## 3. The workflows

{lines}

## 4. How to proceed

1. Decide the shared boundaries first and write them at the top of `src/{package}/defs/__init__.py` (a docstring) before writing code.
2. Write each workflow under `src/{package}/defs/<unit_id>/` following its prompt, and gate it on its own.
3. A file written by one workflow and read by another: the reader's asset depends on the writer's asset; keep the file only if something outside
   Dagster reads it.

## 5. Target idioms

{IDIOMS}

## 6. Header docstrings

{HEADER_RULE}
"""
