"""`prompt rewrite`: `rewrite/<unit>.prompt.md`, a self-contained prompt that asks Claude to write one Control-M folder's
Dagster code from scratch, from its spec. Deterministic text around the spec; it holds no secret (the spec has none).
It spends model effort per folder: use it where the converter stubs, bridges or degrades a job (SKILL.md, "Two routes").
"""

import json

DCC = "skills/dagster-community-components/SKILL.md"
WISHLIST = "skills/migrating-controlm-to-dagster/reference/component-wishlist-open.md"

HIERARCHY = f"""1. Load the **`dagster-expert`** skill (by name) and follow its component hierarchy: a community registry component first, an official
   `dagster-<vendor>` integration next, hand-written code last. Check every Dagster name and signature with it, with `dg` (`dg list components --json`,
   `--help`) or with the installed source. Do not invent an API.
2. Load the **`dagster-community-components`** skill (by name; for agents that load skills from files: `{DCC}` in this repository). Its hard rules apply:
   never invent a component id, config field or CLI flag; search by capability and vendor (`dagster-component search "<keywords>" --json`) before
   concluding nothing exists; read the real schema (`dagster-component schema <id> --format json`) before writing any `defs.yaml`.
3. Read `{WISHLIST}`: it lists what the registry components cannot do yet for Control-M (run-time variables in file paths, file age, OR conditions,
   resource quantities, Run-As, ...). Where you hit one, hand-write that piece in Python (a `@dg.asset`, a sensor, a schedule function) instead of
   stubbing it, and say so in the header.
4. For each registry component you use, say in the header docstring which id you used and which fields you set, with its validation tier
   (`validation_level` in `dagster-component search --json`); a component that is not `live` carries a caveat sentence."""

IDIOMS = """- **One asset per job outcome.** A Control-M job that produces something (a load, a file, a report) is an asset. A Dummy job is a join point: drop it and
  keep the order through the jobs around it (header: `dropped: Dummy`). A job that only prepares the next one may be folded into it (header: `folded into`).
- **Conditions inside the folder become asset dependencies**: every pair under "Order inside the folder" must stay earlier-to-later. Conditions across folders
  become a dependency on the other folder's asset key (if that folder is in Dagster) or on an external asset (`dg.AssetSpec`) for a condition nothing adds,
  plus an automation condition when the job should start as soon as the other folder finishes. OR between conditions is "any one": say how you kept it.
- **ODATE is the run's logical date.** Use a daily partition, or the schedule tick (`context.run.tags["dagster/scheduled_execution_time"]` or a partition key)
  for `%%ODATE`, `%%$ODATE` and date arithmetic like `%%$CALCDATE %%$ODATE -1`. Never `datetime.now()` for a business date. State the choice in the header.
- **Schedules with an explicit time zone** (`CronScheduleComponent` or `dg.ScheduleDefinition(..., execution_timezone=...)`), stopped by default. Use the crons
  in "What the gates expect"; a criterion with no cron form (a named calendar, weekdays AND month days, a rule-based calendar exception) becomes a schedule
  function, `calendar_condition`, or an in-asset date check, stated in the header. A manual (order method Manual / Schedule Never) folder gets no schedule.
- **Cyclic jobs** become their own interval or cron schedule within the job's time window; **Confirm** becomes a manual job/launch (no schedule) or an
  approval gate; say which.
- **Resources become pools** with the same names in lower snake case (`pool=` on the asset or the component's `pool` field); list the
  `dagster instance concurrency set <pool> <n>` commands in the header with the quantities from the spec. A control (exclusive) resource is a pool of 1.
- **A Rerun action with a rerun limit becomes a retry policy; a limit without the action reruns nothing** (`dg.RetryPolicy(max_retries=<times>)` or the component's `retry_policy`). **On-Do actions are not steps**: mail and
  shout become run-status / run-failure sensors, hooks or an `event_automation` rule; "set to OK" on an exit code becomes an allowed exit code; "force job"
  becomes a sensor or a job the failure path launches; "add / delete condition" on failure becomes a failure-path dependency or sensor. Say which, per statement.
- **Connections by name only.** SQL reads a SQLAlchemy URL from `CTM_CONN_<PROFILE NAME IN UPPER CASE>` (the converter's convention; the gate points it at a
  local SQLite database); file transfer hosts come from the environment. Never copy a password, a token, a host credential or a URL with credentials.
- **Keep commands, scripts and SQL exactly as given** (verbatim in the spec), with `%%VAR` references turned into the runtime value. A text you change in
  substance makes the header line for that job say `reimplemented` and why.
- **Run-As and host**: a job that runs as another user or on a remote agent needs `ssh_asset` or a remote executor; if you run it locally, say so.
- **A loud stub is the only acceptable placeholder.** A job you cannot port fails with `CTM-CAVEAT: <reason>` in the right place in the graph, its source kept
  in a comment. A body that returns success is never acceptable, and neither is silently leaving the job out."""

HEADER_RULE = """- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_id>/__init__.py` when the folder is YAML only) are a docstring that
  accounts for every object under "Objects the header docstring must account for": one line per object,
  `<id>: replaced by `<asset key or sensor/schedule name>`` / `folded into `<asset key>`` / `merged into `<asset key>`` / `dropped: <reason>`;
  name only the replacing asset(s) in backticks right after the verb and put details after a parenthesis or a semicolon (a later backticked name is read
  as another replacement); add `reimplemented` on a job whose text you did not keep verbatim. After that list: the registry components and tiers used,
  the pool commands, and every behavior you could not preserve or verify (stated, not hidden)."""


def render_prompt(spec: dict, project: str, package: str, converter_dir: str = "") -> str:
    ex = spec["expected"]
    uid = spec["unit_id"]
    ref = (f"\nThe converter's output for this folder is in `{converter_dir}/src/<pkg>/defs/{uid}/` with its report `{converter_dir}/MIGRATION.md`: read it as a "
           "reference draft (it is verified to load and, for its components, to run). The spec below is the source of truth; keep what the converter got "
           "right, fix what its report lists as stub, bridged or with caveats.\n") if converter_dir else ""
    gates = f"""Your rewrite is accepted only when
`controlm-to-dagster accept rewrite/{uid}.spec.json --project {project} --package {package} [--manifest <converter project>/migration_manifest.json]`
passes every gate (a gate that cannot run fails):

1. **definitions_load**: `dg check defs` passes in the project.
2. **matches_spec**: every job in the header maps to an existing asset or sensor (Dummy jobs may be dropped); each earlier-to-later pair
   ({len(ex['order_pairs'])} here) is kept (the later asset is downstream of the earlier, or both are one asset); the schedules include
   {', '.join(f"`{s['cron']}` {s['time_zone']}" for s in ex['schedules']) or 'none'}; pools include {', '.join(f'`{p}`' for p in ex['pools']) or 'none'};
   retries equal {json.dumps(ex['retries']) if ex['retries'] else 'none'} on the asset that holds the job.
3. **commands_preserved**: each text ({len(ex['commands'])} here) appears in your code or YAML after normalising whitespace and variable references, or
   its job's header line says `reimplemented`.
4. **completeness**: every object in the accounting list ({len(spec['accounting'])} here) is named in a header docstring.
5. **materialize**: assets whose jobs only echo, sleep or are Dummy, and SQL against a local SQLite database, are materialized with `dg`; others are
   reported as not materialized, with the reason.
6. **no_stub_left**: no `CTM-CAVEAT` stub remains.
7. **no_secret_values**: no credential-looking literal or URL with credentials.
8. **no_invented_apis**: every import resolves and every component `type:` is a real class."""
    return f"""# Rewrite Control-M folder `{spec['unit']}` as Dagster code

You are writing the Dagster code for one Control-M folder from scratch, from the facts in `rewrite/{uid}.spec.md` (and `.spec.json`).
Project: `{project}`, package `{package}`. Put this folder's code in `src/{package}/defs/{uid}/` (YAML components in `components/<name>/defs.yaml`, Python
in `python/*.py`, as sibling sub-folders: a folder holding `defs.yaml` does not load Python next to it). Create the project with
`uvx create-dagster project {project} --uv-sync` if it does not exist.
{ref}
## How to work

{HIERARCHY}

## Idioms

{IDIOMS}

## Header docstring

{HEADER_RULE}

## Gates

{gates}

Iterate until `accept` exits 0. If a job truly cannot be ported, leave its loud stub, let the gate fail, and say why: the folder stays deferred and the
converter's output remains the fallback.

## The spec

See `rewrite/{uid}.spec.md`. Objects to account for:

{chr(10).join(f"- `{a['id']}`: {a['what']}" for a in spec['accounting'])}
"""


def render_estate_prompt(estate: dict, project: str, package: str) -> str:
    order = sorted(estate["units"], key=lambda u: len(estate["units"][u]["external_waits"]))
    return f"""# Rewrite a Control-M estate, folder by folder

Project `{project}`, package `{package}`. Rewrite in this order (folders others wait on first), one `rewrite/<unit>.prompt.md` at a time, running
`controlm-to-dagster accept` after each: {', '.join(f'`{u}`' for u in order)}.

Resources shared by several folders (use the same pool name everywhere): {', '.join(f'`{p}`' for p in estate['shared_resources']) or 'none'}.
Read `rewrite/ESTATE.md` for the cross-folder waits; a waiting folder depends on the other folder's real asset keys once it is rewritten.
"""
