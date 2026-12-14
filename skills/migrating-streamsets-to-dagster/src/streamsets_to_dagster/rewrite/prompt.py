"""Write `rewrite/<unit>.prompt.md` (and `ESTATE.prompt.md`): a self-contained prompt that asks Claude to write one pipeline's Dagster code from scratch, from its spec.

Deterministic text around the spec; no secret value (the spec has none). It spends model effort per pipeline: use it where it earns it (`SKILL.md`, "Two routes").
"""
from __future__ import annotations

DCC = "skills/dagster-community-components/SKILL.md"

HIERARCHY = f"""1. Load the **`dagster-expert`** skill (by name) and follow its component hierarchy: a community registry component first, an official `dagster-<vendor>` integration next,
   hand-written code last. Create the project with `uvx create-dagster project <name> --uv-sync` if it does not exist (never by hand) and scaffold with `dg scaffold defs`. Check every
   Dagster name and signature with it, with `dg` (`dg list components --json`, `--help`) or with the installed source. Do not invent an API.
2. Load the **`dagster-community-components`** skill (by name; for agents that load skills from files: `{DCC}` in this repository). Its hard rules apply: never invent a component id,
   config field or CLI flag; search by capability and vendor (`dagster-component search "<keywords>" --json`) before concluding nothing exists; read the real schema
   (`dagster-component schema <id> --format json`) before writing any `defs.yaml`.
3. For each registry component you use, name its id, the schema fields you set and its validation tier in the header docstring. A component that is not `live` carries a caveat sentence.
   Where you use an official integration or hand-written code instead, say why no registry component fit."""

IDIOMS = """- **The pipeline's output asset keeps the converter's key** (given in the spec). Downstream pipelines, their automation rules and the lineage the converter declares depend on it.
  Inside the pipeline, choose your own boundaries: one asset, or one per data product (a table or file a destination writes) when that is what a Dagster engineer would build.
- **Records may become DataFrames** (pandas or polars), as long as every record keeps its path: which processors it passes, which destination receives it, and what happens on error.
- **Record errors are behavior, not logging.** For each stage, On Record Error is TO_ERROR (the record goes to the pipeline's error destination and reaches no destination), DISCARD
  (the record is dropped silently) or STOP_PIPELINE (the run fails). Preconditions and required fields route failing records the same way. Keep that. Count records sent to error and
  report them (an asset check such as `no_error_records`, or output metadata); do not let them reach a destination.
- **Event lanes** (a stage's events, e.g. an origin's `finished-file`) feed the stages listed as event consumers; an executor triggered by an event becomes a step after the data it
  waits for (in the same asset, or a downstream asset).
- **Incremental state.** Where the origin keeps an offset (last object, last modified time, an offset column, a binlog position), a second run must continue after the first: keep the
  offset in asset metadata, a cursor, or the destination itself, and say which.
- **Triggers.** Upstream pipelines → `AutomationCondition.eager()` (with `.allow(...)` on the upstream assets when the asset also has external inputs); a new-input origin → a sensor;
  a scheduled pipeline → a schedule, stopped by default (Control Hub's cron is not in the export). A continuous origin (CDC, Kafka, an HTTP server) has no batch equivalent: choose a
  micro-batch design (a sensor that reads what is new and stops) and say so in the header.
- **Retry Pipeline on Error** → a `RetryPolicy` on the output asset (`max_retries` equal to the attempts; "forever" is not possible: pick a number and say so).
- **Connections by environment variable name only**, using the names in the spec (the converter's conventions, so `.env.example` and the cutover checklists stay valid). Never copy a
  secret, a password, a token or a URL with credentials into code, YAML, tests or the header.
- **Queries and scripts verbatim** (from the spec), unless you reimplement the stage, in which case its header line says `reimplemented` and why. A Groovy or JavaScript evaluator
  is usually reimplemented in Python: keep the original in a comment or a file next to the code.
- **A loud stub is the only acceptable placeholder.** A stage you cannot port fails with `SDC-CAVEAT: <reason>` in the right place, its configuration kept in a comment. A body that
  returns success is never acceptable, and neither is silently leaving the stage out (a stage may be `dropped` only with the reason, e.g. Hadoop retired in the same move)."""

HEADER_RULE = """- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_id>/__init__.py` when the unit is YAML only) are a docstring that accounts for every object under
  "Objects the header docstring must account for" in the spec: one line per object, `<id>: replaced by `<asset or sensor>`` / `folded into `<asset>`` / `merged into `<asset>`` /
  `dropped: <reason>`. Name only the replacing asset(s) or sensor(s) in backticks right after the verb; put details after a parenthesis or a semicolon (a later backticked name is read as
  another replacement). Add `reimplemented` on a stage whose query or script you did not keep verbatim. `error_handling`, `trigger` and `retry` get a line too (what replaced them).
  After that list: the registry components and tiers used, and every behavior you could not preserve or verify (stated, not hidden)."""


def _gates(spec: dict) -> str:
    ex, uid = spec["expected"], spec["unit_id"]
    return f"""Your rewrite is accepted only when `streamsets-to-dagster accept rewrite/{uid}.spec.json --project <project root> [--pkg <package>] [--manifest migration_manifest.json]`
passes every gate (a gate that cannot run fails; it is never skipped silently):

1. **definitions load** (through `src/<pkg>/definitions.py` when it exists).
2. **definitions match the spec**: the output asset `{ex['asset']}` exists; every stage the header maps names an existing asset or sensor; each earlier-to-later stage pair
   ({len(ex['order_pairs'])} here) is kept (same asset, or downstream); the output asset's ancestors include {', '.join(f'`{k}`' for k in [*ex['lineage_sources'], *ex['upstream_assets']]) or 'no declared input'};
   the trigger is kept ({ex['trigger'] or 'none'}); retries: {'not checked' if ex['retries'] == 0 else 'at least 1 (the source retries forever)' if ex['retries'] is None else ex['retries']}.
3. **queries and scripts preserved** ({len(spec['texts'])} here): verbatim in your code, YAML or a `.sql`/`.groovy`/`.js` file in the unit's folder, or the stage says `reimplemented`.
4. **completeness**: all {len(spec['accounting'])} object(s) in the accounting list have a header line.
5. **behavior test**: write `tests/test_{uid}_behavior.py`. It materializes `{ex['asset']}` with local stand-ins (SQLite for JDBC, a fake or moto S3, temp files; set the
   connection environment variables with `monkeypatch`), feeds sample records that exercise every path (each Stream Selector lane, a record that fails a precondition or required
   field, a record a processor sends to error) and asserts what each destination received and that error records reached none. A second run must not re-read what the first did when
   the origin is incremental. The gate runs it; it must pass.
6. **no stub left** (`SDC-CAVEAT`), 7. **no secret values**, 8. **no invented APIs** (imports resolve, component `type:` values are real classes).

A rewrite that fails a gate stays **deferred** with the failure recorded; fix the cause and run the gates again. Never mark a unit complete yourself and never edit the gate results.
Manifest units this pipeline covers: {', '.join(spec['manifest_units']) or 'none'}."""


def render_unit(spec: dict, spec_md: str, package: str = "my_pkg", converter_dir: str | None = None) -> str:
    cv, uid = spec["converter"], spec["unit_id"]
    stubs = "; ".join(f"`{i}`" for i, _ in cv["stubs"]) or "none"
    where = (f"The converter's output for this pipeline is under `{converter_dir}` (module `{cv['module']}`; status `{cv['status']}`; stubs: {stubs}). Read it as a reference draft: "
             "its record graph (`runtime.py`) is a verified stage-by-stage translation, and its tests show the record semantics. Keep its verified logic where it is right; fix what the "
             "spec lists as stubbed or caveated; do not copy its one-asset-per-pipeline shape just because it is there." if converter_dir else
             f"No converter output path is given (status `{cv['status']}`; stubs: {stubs}). Work from the spec; `streamsets-to-dagster convert` gives you the reference draft.")
    return f"""# Rewrite StreamSets pipeline `{spec['unit']}` as idiomatic Dagster

You are writing the Dagster code for one StreamSets pipeline from scratch. Do not transform the stages one for one: understand what the pipeline does from the specification below,
then build what a Dagster engineer would build for that behavior. The converter's output is the reference draft and the fallback if your rewrite fails the gates.

## 1. Load the skills and follow them

{HIERARCHY}

## 2. The specification (facts; statements marked inferred are not facts)

{spec_md}

## 3. What to build: the target idioms

{IDIOMS}
- Preserve every behavior under "Must be preserved"; the "Acceptable differences" are yours to use.

## 4. Where to write it

- Everything for this pipeline goes under `src/{package}/defs/{uid}/` (a package) or `src/{package}/defs/{uid}.py`. A folder that holds a `defs.yaml` does not load Python modules next
  to it: put registry-component YAML in `{uid}/components/defs.yaml` and hand-written modules in `{uid}/python/` (each with an `__init__.py`), and the header docstring in `{uid}/__init__.py`.
- A module that defines a `dg.Definitions` object (for example `defs = dg.Definitions(resources=...)`) is loaded through that object only: assets and sensors defined
  next to it at module level are then ignored. Put every asset, sensor and resource of the module in its `Definitions`, or define none in it.
- Shared resources (one per connection) may live in `src/{package}/defs/resources.py`; the gates read only the unit's folder for the header and the stub and secret scans.
{HEADER_RULE}

## 5. The acceptance gates

{_gates(spec)}

## 6. The converter's output (reference and fallback)

{where}

If the rewrite cannot pass the gates, the converter's output is what ships. Say plainly in your final message what you could not preserve or verify.

## 7. Cost

This route spends model effort on every pipeline (reading the spec, searching the registry, writing a behavior test and iterating until the gates pass). Use it where idiomatic output
matters or the converter stubs or caveats the pipeline; the converter stays the default for what it translates cleanly.
"""


def render_estate(estate: dict, estate_md: str, specs: dict[str, dict], package: str = "my_pkg") -> str:
    lines = "\n".join(f"- `{t}`: spec `{specs[t]['unit_id']}.spec.md`, prompt `{specs[t]['unit_id']}.prompt.md`" for t in estate["units"])
    return f"""# Rewrite a coherent Dagster project from a StreamSets estate

You are writing ONE Dagster project for several StreamSets pipelines. Use the estate view to decide what is shared (one resource per connection, one asset where two pipelines write
the same table, upstream pipelines as asset dependencies); then write each pipeline following its own prompt, so each can be gated on its own.

## 1. Load the skills and follow them

{HIERARCHY}

## 2. The estate

{estate_md}

## 3. The pipelines

{lines}

## 4. How to proceed

1. Read the estate and every spec. Decide the shared pieces first and write the decision in a docstring at the top of `src/{package}/defs/__init__.py`.
2. Write each pipeline under `src/{package}/defs/<unit_id>/` following its prompt, then run its gates (`streamsets-to-dagster accept rewrite/<unit_id>.spec.json --project .`).
3. A pipeline you do not rewrite stays on the converter's output; the manifest's `route` field says which.

## 5. Target idioms

{IDIOMS}

## 6. Header docstrings

{HEADER_RULE}
"""
