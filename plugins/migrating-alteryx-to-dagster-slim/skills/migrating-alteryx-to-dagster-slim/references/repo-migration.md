# Migrating an Alteryx estate

The per-workflow method in SKILL.md is the unit. This page is what changes when the input is a folder of tens or hundreds of workflows, macros and packages.

## Contents

- [Project layout](#project-layout)
- [Shared pieces, built once](#shared-pieces-built-once)
- [The migration log](#the-migration-log)
- [Running workflows in parallel](#running-workflows-in-parallel)
- [Cross-workflow wiring](#cross-workflow-wiring)
- [Order of work](#order-of-work)

## Project layout

One Dagster project for the estate, one folder per workflow:

```
<project>/
  src/<pkg>/defs/
    shared/              alteryx_ops.py (helpers.md), resources.py (one per saved connection), macros/ (shared macro bodies)
    <workflow>/          pipeline/defs.yaml (the pipeline component), python/job.py (job, schedule, any call_python function), __init__.py (the header)
  tests/test_alteryx_ops.py
  tests/test_<workflow>.py
  samples/<workflow>/    sample inputs and Alteryx's outputs from the intake (no production data unless the user says so)
  rewrite/<workflow>.spec.md
  rewrite/migration-log.md
  rewrite/file-map.md
  .env.example           every environment variable name, no values
```

`dg` loads every folder under `defs/` automatically: a new workflow is a new folder.

## Shared pieces, built once

Inventory across all workflows (not per workflow) before the first wave, then build:

- **The helper module** and its tests ([helpers.md](helpers.md)), only when some workflow needs a function that has no SQL form. Extend it, with a test, when a workflow needs a function it lacks; never copy a variant into a workflow folder.
- **Connections.** One environment variable (SQLAlchemy URL) or one resource per saved connection (`aka:` alias, DSN), named after it (`ALTERYX_CONN_WAREHOUSE`), used by every workflow that reads it. Never one copy per workflow.
- **Macros.** A macro called from several workflows is written once in `defs/shared/macros/<macro>.py` as a function (batch and iterative macros) or a set of functions (standard macros the callers inline). Each call's question answers are its arguments.
- **The data folder.** One `ALTERYX_DATA_DIR`; every workflow's files map to paths under it, listed in the file map.
- **Schedules.** One table of every Alteryx Server schedule (from the intake): workflow, cron, time zone, owner.

## The migration log

`rewrite/migration-log.md` is the single source of truth. One row per workflow:

| Workflow | Wave | Tier | Status | Checks passed | Parity | Open findings | Cutover |
|---|---|---|---|---|---|---|---|
| `sales_summary` | 1 | MECH | accepted | 1-10 | equal to Alteryx output | - | not started |
| `churn_model` | 3 | REDESIGN | deferred (Predictive: Boosted Model) | 1, 5, 6 | not run | model owner to decide | - |

Status values: `not started`, `spec`, `in progress`, `accepted`, `deferred (<reason>)`. An estate is done when every row is `accepted` or `deferred` with a reason. Below the table, keep the per-tool rows (workflow, tool id, type, outcome) for the tools that are not `complete`.

## Running workflows in parallel

When the agent supports subagents (the plugin ships `alteryx-workflow-migrator`), one workflow per subagent. Rules that keep them from breaking each other:

- Each subagent writes only its own `defs/<workflow>/`, `tests/test_<workflow>.py` and `rewrite/<workflow>.spec.md`. Shared files (`defs/shared/`, `.env.example`, `pyproject.toml`, the migration log, the file map) are written by the coordinator only. A subagent that needs a helper function, a connection, a shared macro or a dependency asks for it in its report.
- Each subagent uses its own scratch folder (`tmp/<workflow>/`) and its own `DAGSTER_HOME` for tests, never a shared temp path.
- Run `dg check defs` and the whole test suite after merging each batch: per-workflow checks do not catch asset-key collisions between workflows.
- Batches of about five workflows at a time keep the review load sane.

## Cross-workflow wiring

`rewrite/file-map.md` lists every file and table the estate touches: its Alteryx path, its path under `ALTERYX_DATA_DIR` (or table name), the one workflow that writes it, and the workflows that read it. Build it during the inventory. It decides:

- **Asset keys.** A file one workflow writes and another reads is one asset, produced by the writer. The reader depends on that asset instead of reading a path nobody tracks.
- **One producer per key.** When two workflows write the same file, decide which one owns it (with the user); the other is deferred as a duplicate or writes a different file. Never invent per-workflow keys for one file.
- **Triggers.** A reader that Alteryx ran after the writer by schedule becomes a dependency plus an automation condition (`AutomationCondition.eager()` on the reader) or one job over both; write the equivalence row (schedule spelling in Alteryx Server, in Dagster, and the difference). Migrate a reader in the same wave as its writer, or point it at a `dg.AssetSpec` for the file until the writer arrives.
- **.yxdb hand-offs.** A `.yxdb` written by one workflow and read by another becomes Parquet on both sides (mapping.md); a reader outside the estate must change too: list it.

## Order of work

1. Inventory the whole estate: workflow count, tool count per class, macros and their callers, connections, files, schedules, predictive / reporting / spatial tools.
2. Build the shared pieces.
3. Pilot two or three workflows end to end (one plain In/Out-and-preparation workflow with Alteryx's output, one with a Join or macro, one with a database connection) and fix what the pilots reveal in the shared pieces.
4. Waves: plain workflows with samples first, then macros and multi-anchor tools, then In-DB and database writes, then REDESIGN.
5. After each wave: whole-project `dg check defs`, the whole test suite, the migration log updated, a short wave report (accepted, deferred with reasons, new shared pieces).
