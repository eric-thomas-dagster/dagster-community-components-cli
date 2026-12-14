"""Write `rewrite/<unit>.prompt.md` (and `ESTATE.prompt.md`): a self-contained prompt asking a Claude worker to write one SnapLogic pipeline's Dagster code from scratch,
from its spec. Deterministic text around the spec; it contains no secret value (the spec has none). It spends model effort per pipeline: SKILL.md, "Two routes", says
where that pays."""
from __future__ import annotations

DCC = "skills/dagster-community-components/SKILL.md"

HIERARCHY = f"""1. Load the **`dagster-expert`** skill (by name) and follow its component hierarchy: a community registry component first, an official `dagster-<vendor>` integration next,
   hand-written code last. Check every Dagster name and signature with it, with `dg` (`dg list components --json`, `--help`) or with the installed source. Do not invent an API.
2. Load the **`dagster-community-components`** skill (by name; agents that load skills from files: `{DCC}` in this repository, with its `reference/` files). Its hard rules apply:
   never invent a component id, config field or CLI flag; read the real schema before writing any `defs.yaml`.
3. **Search the registry before hand-writing anything**, for every snap or group of snaps: `dagster-component search "<capability> <vendor>" --json` (one quoted argument; terms are
   AND-ed), then `dagster-component info <id>` and `dagster-component schema <id> --format json`. Absence is a claim: do not say "no component for X" without a `--json` search.
   SnapLogic Accounts map to registry `*ResourceComponent`s (search `"<vendor> resource"`); a Pipeline Execute child that stays in SnapLogic maps to the registry
   `SnapLogicProjectComponent` (a triggered task).
4. For each registry component you use, say in the header docstring which id and which schema fields you set, and its validation tier (`validation_level` in the search output).
   A component that is not `live` carries a caveat sentence. If you hand-write a step instead, say why no registry component fit."""

IDIOMS = """- **One asset per data product.** A data product is what a snap chain writes or hands on (a table, a file, an API load, the documents a parent pipeline receives). Snaps that only
  shape the documents for one output (Mapper, Filter, Sort, Copy, Union, Router branches) may be folded into the asset that needs them; the header says so.
- **The link graph is the order.** A snap consumes what its upstream snaps produced: keep every link's order (the later snap's asset downstream of the earlier one's, or both in one asset).
  An open output view hands documents back to a parent pipeline's Pipeline Execute; an open input view takes them from it.
- **Accounts become resources, by name only.** Read every connection setting from the environment (`dg.EnvVar` / `os.environ`) or a resource's YAML `{{ env.X }}`. Never copy a secret,
  a password, a token or a URL with credentials into code, YAML, tests or the header. The spec names accounts by label and class; nothing more is known.
- **Local files resolve under `SNAPLOGIC_FILE_ROOT`.** A File Reader or Writer path without a scheme (or `sldb:///`, `plexfs:/`) is SnapLogic's project file store: read and write it as
  `Path(os.environ.get("SNAPLOGIC_FILE_ROOT", ".")) / <path>`, as the converter does, so `snaplogic-to-dagster equivalence` can run both routes on the same input folder.
- **Pipeline parameters become run config or partitions** with the defaults in the spec (a date-like parameter is usually a daily partition key).
- **Expressions are SnapLogic expression language** (evaluated per document at run time). Translate each one you keep; if you cannot be sure of its meaning, keep the original text in a
  comment and say so in the header.
- **Child pipelines**: a child in this export is its own unit (depend on its asset, or call its code); a child chosen at run time by an expression or a parameter needs an explicit mapping
  (a dispatch table from the parameter's values to assets or tasks, or a sensor) that the header states. The error pipeline becomes a run-failure sensor.
- **Script snaps** (JavaScript / Python ScriptHook): read the script in the settings and reimplement its logic in Python; say `reimplemented` on the header line.
- **A loud stub is the only acceptable placeholder.** A snap you cannot port raises `SNAPLOGIC-CAVEAT: <reason>` in the right place in the graph (the gate then keeps the pipeline on
  the converter's output). A body that returns success is never acceptable, and neither is silently leaving the snap out.
- **Structural checks only where the facts show something checkable** (a written file exists and is not empty). Do not invent business rules or thresholds."""

HEADER_RULE = """- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_id>/__init__.py` when the unit is components-only YAML) are a docstring that accounts for every object under
  "Objects the header docstring must account for" in the spec: one line per object, `<snap instance id>: replaced by `<asset key>`` / `folded into `<asset key>`` / `merged into `<asset key>`` /
  `dropped: <reason>`. Name only the replacing asset(s) or sensor(s) in backticks right after the verb; put details after a parenthesis or a semicolon. Add `reimplemented` when you did not keep a
  snap's logic as configured (a script body rewritten, an expression rewritten). After that list: the registry components and tiers used, and every behavior you could not preserve or verify."""


def _gates(spec: dict) -> str:
    uid = spec["unit_id"]
    return f"""Your rewrite is accepted only when `snaplogic-to-dagster accept rewrite/{uid}.spec.json --project <project root> [--pkg <package>] --python <interpreter with dagster> --manifest <converter out>/coverage.json`
passes every gate (a gate that cannot run fails):

1. **dg check defs** passes in the project (reported `not run` when `dg` is not installed; then gate 2 loads the definitions).
2. **the project loads**: `load_from_defs_folder` on `src/<package>` succeeds in the given interpreter.
3. **matches the spec**: every asset or sensor the header names exists, and each link between snaps mapped to different assets ({len(spec['links'])} link(s) here) is kept.
4. **completeness**: every object of the spec's accounting list ({len(spec['accounting'])} here) has a header line saying what happened to it.
5. **no stub left**: no `SNAPLOGIC-CAVEAT` (outside docstrings) and no `caveat(...)` call in the unit's code or YAML.
6. **no secrets**: no credential-looking literal or URL with credentials.
7. **no invented APIs**: every import resolves and every component `type:` is a real class.

A rewrite that fails a gate leaves the pipeline on the converter's output (`route: converter`, with the failures in `rewrite_attempt`); fix the cause and run the gates again.
Never edit the manifest or the gate results yourself."""


def render_unit(spec: dict, spec_md: str, project: str = "my_project", package: str = "my_pkg", converter_dir: str | None = None) -> str:
    uid, cv = spec["unit_id"], spec["converter"]
    stubbed = ", ".join(f"`{x}`" for x in cv["stubbed"]) or "none"
    where = (f"The converter's project is under `{converter_dir}` (this pipeline: `{converter_dir}/src/<pkg>/defs/{uid}/`, disposition **{cv['disposition']}**; stubbed or unsupported snaps: "
             f"{stubbed}). Treat it as a **read-only reference**: do not edit it, and do not copy its structure (one op per snap); use it to check that you did not lose behavior, "
             f"and read its `DEFERRED.md` for what it could not convert." if converter_dir else
             f"No converter output path was given (disposition **{cv['disposition']}**; stubbed or unsupported snaps: {stubbed}). Work from the spec.")
    return f"""# Rewrite SnapLogic pipeline `{spec['unit']}` as idiomatic Dagster

You are writing the Dagster code for one SnapLogic pipeline from scratch, in the project `{project}` (package `{package}`). Do not transform the snaps one for one: understand what
the pipeline does from the specification below, then build what a Dagster engineer would build for that behavior. The converter's output is the fallback if your rewrite fails
the gates; it is not the model to imitate.

## 1. Load the skills and follow them

{HIERARCHY}

## 2. The specification (facts; statements marked inferred are not facts)

{spec_md}

## 3. What to build

{IDIOMS}
- Preserve everything under "Must be preserved"; the "Acceptable differences" are yours to use.

## 4. Where to write it

- Create the project with `uvx create-dagster project {project}` if it does not exist (never by hand), and scaffold with `dg scaffold defs`.
- The pipeline's definitions go under `src/{package}/defs/{uid}/` (or `src/{package}/defs/{uid}.py`). A folder holding a `defs.yaml` does not load Python modules beside it: put registry YAML
  in `{uid}/components/defs.yaml`, hand-written modules in `{uid}/python/` (each with an `__init__.py`), and the header docstring in `{uid}/__init__.py`.
{HEADER_RULE}
- Secrets: environment variables and resources only.

## 5. The acceptance gates

{_gates(spec)}

## 6. The converter's output (read-only reference and fallback)

{where}

Say plainly in your final message what you could not preserve or verify. Nothing was run against SnapLogic: say "rewritten and gated", never "equivalent to SnapLogic".
"""


def render_estate(estate: dict, estate_md: str, specs: dict[str, dict], project: str = "my_project", package: str = "my_pkg", converter_dir: str | None = None) -> str:
    lines = "\n".join(f"- `{u}` ({estate['dispositions'][u]}): spec `{u}.spec.md`, prompt `{u}.prompt.md`, gates `snaplogic-to-dagster accept rewrite/{u}.spec.json ...`"
                      for u in estate["units"])
    ref = (f"The converter's project under `{converter_dir}` is a read-only reference and the fallback for any pipeline you do not rewrite." if converter_dir else
           "The converter's project (`snaplogic-to-dagster convert ...`) is the fallback for any pipeline you do not rewrite.")
    return f"""# Rewrite a coherent Dagster project from a SnapLogic estate

You are writing ONE Dagster project (`{project}`, package `{package}`) for several SnapLogic pipelines. Use the estate view below to choose asset boundaries across pipelines (a parent
that runs a child, accounts shared by several pipelines, error pipelines); then write each pipeline following its own prompt so each can be gated on its own.

## 1. Load the skills and follow them

{HIERARCHY}

## 2. The estate (facts)

{estate_md}

## 3. The pipelines

{lines}

## 4. How to proceed

1. Decide the boundaries first: which pipelines stay separate, which children become assets their parents depend on, which accounts are one shared resource (define each once and
   reference it by key), which error pipelines become one run-failure sensor. Write the decision as a docstring at the top of `src/{package}/defs/__init__.py` before writing code.
2. Write each pipeline under `src/{package}/defs/<unit_id>/` following its prompt, and run its gates one pipeline at a time.
3. {ref}

## 5. What to build

{IDIOMS}

## 6. Header docstrings

{HEADER_RULE}

## 7. Acceptance

Each pipeline is gated on its own (`snaplogic-to-dagster accept rewrite/<unit_id>.spec.json --project <root> --python <interpreter> --manifest <converter out>/coverage.json`). The manifest's
`route` field says which route each pipeline ships on; a pipeline whose rewrite fails stays on the converter's output.
"""
