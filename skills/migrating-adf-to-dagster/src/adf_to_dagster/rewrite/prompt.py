"""`<unit>.prompt.md`: a self-contained prompt that asks Claude to write one unit's Dagster code from scratch, from its spec. Deterministic text around the spec; it holds no secret
value (the spec has none). Each platform adds its own idioms (`IDIOMS` here for ADF / Synapse / Fabric; `ssis_to_dagster.rewrite.ssis_spec.IDIOMS` for SSIS)."""
from __future__ import annotations

DCC = "skills/dagster-community-components/SKILL.md"

HIERARCHY = f"""1. Load the **`dagster-expert`** skill (by name) and follow its component hierarchy: a community registry component first, an official `dagster-<vendor>` integration next,
   hand-written code last. Create the project with `uvx create-dagster project <name> --uv-sync` if it does not exist (never by hand) and scaffold with `dg scaffold defs`. Check every Dagster
   name and signature with it, with `dg` (`dg list components --json`, `--help`) or with the installed source. Do not invent an API.
2. Load the **`dagster-community-components`** skill (by name; or `{DCC}` in this repository, with its `reference/` files). Its hard rules apply: never invent a component id, config
   field or CLI flag; search by capability and vendor before concluding nothing exists (`dagster-component search "<stage keywords>" --json`); read the real schema
   (`dagster-component schema <id> --format json`) before writing any `defs.yaml`; validate with `dg check defs` and `dg list defs --json`.
3. For each registry component you use, say in the header docstring which id you used, which schema fields you set and its validation tier (`validation_level` in
   `dagster-component search --json`); a component that is not `live` carries a caveat sentence. If you use an official integration or hand-written code instead, say why no registry
   component fit."""

COMMON_IDIOMS = """- **One asset per data product or outcome.** A step whose output is persisted (a table, a file, a refreshed model) or used by more than the next step is an asset. Steps that only prepare
  one output (setting a variable, a lookup feeding the next step, a wait) may be folded into the asset that needs them, and the header says so.
- **The source's order becomes asset dependencies** (`deps=`), or the order inside one asset when steps are folded. Every "runs after" in the spec must hold.
- **Outcome-conditional paths are not steps.** A step that runs only when another fails becomes a run-failure sensor, a hook or an explicit `try`/`except` in the asset that holds both,
  stated in the header; a step that runs on completion either way is ordered after it with the failure caught and logged. Say which, for each.
- **Schedules become schedules with an explicit time zone** (`dg.ScheduleDefinition(..., execution_timezone=...)` or the registry's `CronScheduleComponent`), using the cron and zone
  in the spec, stopped by default (`default_status`). An event trigger becomes a sensor (a registry monitor component first) or an automation condition.
- **Connections by name only.** A SQL connection reads a SQLAlchemy URL from the environment variable the spec gives (the converter's convention; the gates point it at a local SQLite
  database to materialize the unit). Never copy a secret, a password, a key, a token or a URL with credentials into code, YAML, tests or the header.
- **Keep SQL, commands, URLs and paths exactly as given** (they are verbatim in the spec), unless you reimplement the step, in which case its header line says `reimplemented` and why.
- **A loud stub is the only acceptable placeholder.** A step you cannot port raises `{caveat}: <reason>` in the right place in the graph, with its source kept in a comment. A body that
  returns success is never acceptable, and neither is silently leaving the step out. A stub fails the `no_stub_left` gate: the unit stays deferred and the converter's output ships."""

IDIOMS = [
    "- **Pipeline parameters become run config or asset config** (`dg.Config`), with the defaults in the spec; global parameters become environment variables or a resource.",
    "- **ForEach / Until / If / Switch** are control flow inside the asset that needs them (a Python loop or branch), or a dynamic partition / a fan-out of assets when each item is a "
    "data product. `isSequential: false` with a `batchCount` is a bounded thread pool. Say which in the header.",
    "- **Execute Pipeline** is the called pipeline's assets as upstream dependencies (or a job that selects both), not a nested run; `waitOnCompletion: false` is a separate run "
    "(a sensor or a run request), stated in the header.",
    "- **Copy, Script, Stored Procedure, Lookup** against SQL stores: the registry's SQL components (`sql_asset`, `sql_to_database_asset`) first; the connection URL from the spec's env var.",
    "- **Notebooks, Spark jobs, Databricks, Synapse, Fabric items**: the registry's component for the service first (search for it); the workspace and item by name, credentials from "
    "the environment. An item named in the spec is looked up by that name.",
    "- **Web, Webhook, Office 365, Teams**: a REST or notification component first; URLs kept verbatim; a failure alert is a run-failure sensor.",
    "- **Pipeline concurrency** (`concurrency` in the spec) is a run-concurrency limit: a tag concurrency limit or a pool on the unit's assets, with the `dagster instance concurrency set` "
    "command in the header.",
]


HEADER_RULE = """- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_id>/__init__.py` when the unit is components-only YAML) are a docstring that accounts for every object
  under "Objects the header docstring must account for" in the spec: one line per object, `` `<id>`: replaced by `<asset key>` `` / `folded into` / `merged into` / `dropped: <reason>`
  (dropping is only for a step the source disabled). Name only the replacing asset(s) or sensor(s) in backticks right after the verb and put details after a parenthesis or a semicolon (a
  later backticked name would be read as another replacement); add `reimplemented` on a step whose SQL, command or URL you did not keep verbatim. After that list: the registry
  components and tiers used, any concurrency commands, and every behavior you could not preserve or verify (stated, not hidden)."""


def gates_text(spec: dict) -> str:
    p = spec["platform"]
    sched = ", ".join(f"`{s['cron']}` {s['time_zone']}" for s in spec["schedules"] if s.get("cron")) or "none"
    return f"""Your rewrite is accepted only when `{p['cli']} accept rewrite/{spec['unit_id']}.spec.json --project <project root> [--manifest migration_manifest.json] [--sql-seed seed.sql]`
passes every gate (a gate that cannot run fails; it is never skipped silently):

1. **definitions_load**: `dg check defs` passes in the project, and the definitions load.
2. **matches_spec**: every {p['object_word']} accounted for in the header maps to an existing asset or sensor; each "runs after" pair ({len(spec['order_pairs'])} here) is kept (the later asset is
   downstream of the earlier one, or both are folded into one asset); schedules equal the spec's ({sched}); each event trigger ({len(spec['events'])}) became an existing sensor or asset;
   retries are at least the source's; the header says how it kept {len(spec['must_mention'])} listed behavior(s).
3. **texts_preserved**: each SQL batch, command, URL or path in the spec ({len(spec['texts'])} here) appears in your code, YAML or `.sql` files (case, whitespace, quotes and parameter
   references normalised), or its step's header line says `reimplemented`.
4. **completeness**: every object in the spec's accounting list ({len(spec['accounting'])} here) has a header line.
5. **generated_tests**: `tests/test_{spec['unit_id']}_rewrite.py` is written for you and run: keys, order, schedules and retries, then every asset whose {p['object_word']}s reach no
   external system is materialized with each SQL connection pointed at one local SQLite or DuckDB database (`--sql-engine`; `--sql-seed` creates its tables). The others are reported as not materialized.
6. **no_stub_left**: no `{p['caveat']}` stub in the unit's code.
7. **no_secret_values**: no credential-looking literal in your files or the generated test.
8. **no_invented_apis**: every import resolves and every component `type:` is a real class.

A rewrite that fails a gate stays **deferred** with the failure recorded; fix the cause and run the gates again. Never mark a unit complete yourself and never edit the gate results."""


def render_unit(spec: dict, spec_md: str, package: str = "my_pkg", converter_dir: str | None = None, idioms: list[str] | None = None) -> str:
    p = spec["platform"]
    cv = spec["converter"]
    uid = spec["unit_id"]
    where = (f"The converter's output for this unit is under `{converter_dir}` (disposition `{cv['disposition']}`; stubbed: {', '.join(cv['stubbed']) or 'none'}). Read it as a "
             "reference draft: it translates the source one step at a time. Do not copy its structure; use it to check you have not lost behavior." if converter_dir else
             f"No converter output path was given (disposition `{cv['disposition']}`; stubbed: {', '.join(cv['stubbed']) or 'none'}). Work from the spec.")
    idioms = idioms if idioms is not None else IDIOMS
    return f"""# Rewrite {p['name']} {spec['kind']} `{spec['unit']}` as idiomatic Dagster

You are writing the Dagster code for one {p['name']} {spec['kind']} from scratch. Do not transform the {p['object_word']}s one for one: understand what the {spec['kind']} does from the
specification below, then build what a Dagster engineer would build for that behavior. The converter's output is a reference draft and the fallback if your rewrite fails the gates.

## 1. Load the skills and follow them

{HIERARCHY}

## 2. The specification (facts; statements marked inferred are not facts)

{spec_md}

## 3. What to build

{COMMON_IDIOMS.format(caveat=p['caveat'])}
{chr(10).join(idioms)}
- Preserve every behavior under "Must be preserved"; the "Acceptable differences" are yours to use.

## 4. Where to write it

- The unit's definitions go under `src/{package}/defs/{uid}/` (or `src/{package}/defs/{uid}.py`). A folder that holds a `defs.yaml` does not load Python modules next to it: put
  registry-component YAML in `{uid}/components/<name>/defs.yaml` and hand-written modules in `{uid}/python/` (each with an `__init__.py`), and the header docstring in `{uid}/__init__.py`.
  Define a job named `{uid}` over the unit's assets and the schedule(s) from the spec.
{HEADER_RULE}
- Secrets: environment variables and resources only.

## 5. The acceptance gates

{gates_text(spec)}

## 6. The converter's output (reference and fallback)

{where}

If the rewrite cannot pass the gates, the converter's output ships. Say plainly in your final message what you could not preserve or verify.

## 7. Cost

This route spends model effort on every unit. Use it where idiomatic output matters or where the converter stubs or degrades the unit; the converter stays the default for what it
translates cleanly.
"""
