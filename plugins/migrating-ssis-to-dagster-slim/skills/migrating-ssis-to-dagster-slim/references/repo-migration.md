# Migrating a whole SSIS estate

The per-package workflow in SKILL.md is the unit. This page is what changes when the input is one or more SSIS projects with tens or hundreds of packages.

## Contents

- [Project layout](#project-layout)
- [Shared pieces, built once](#shared-pieces-built-once)
- [The table map](#the-table-map)
- [The migration log](#the-migration-log)
- [Running packages in parallel](#running-packages-in-parallel)
- [Order of work](#order-of-work)

## Project layout

One Dagster project per SSIS project (or one for the estate, with a group per SSIS project), one folder per package:

```
<project>/
  src/<pkg>/defs/
    shared/              ssis_flow.py (the task runner), ssis_fx.py (expression helpers), connection resources, external table AssetSpecs
    <package>/           __init__.py (the header, job, schedule), components/<name>/defs.yaml, python/
  tests/test_<package>.py
  rewrite/<package>.spec.md
  rewrite/migration-log.md
  rewrite/table-map.md
  .env.example           every environment variable name, no values
```

`dg` loads every folder under `defs/` automatically: a new package is a new folder. Use a folder name that is a valid Python identifier (lowercase the package name, replace spaces and punctuation with `_`) and keep the SSIS name in the job name and the header.

## Shared pieces, built once

Before the first wave, inventory across all packages (not per package) and build these once:

- **Connection managers.** One environment variable (or resource) per project connection manager, named after it (`SSIS_CONN_<NAME>`), used by every package. Package-level connection managers that point at the same server and database share it; say so. One table: name, type, server, database, authentication (property names), the packages that use it, the environment variable.
- **Parameters and environments.** One table of project parameters (type, default, sensitive) and, per SSISDB environment, which parameters it sets. Each becomes an environment variable per Dagster deployment.
- **Network and identity.** Which servers and UNC shares the packages reach, and with which Windows identity. The Dagster deployment needs the same route and an identity that works.
- **The task runner** (`defs/shared/ssis_flow.py`, control-flow.md) when any package has Failure or Completion constraints, constraint expressions, event handlers or MaximumErrorCount above 1.
- **Expression helpers** (`defs/shared/ssis_fx.py`, expressions.md) once several packages need the same functions.
- **External tables.** One `dg.AssetSpec` per table or file that no package writes, keyed `<connection>/<table>`.

## The table map

`rewrite/table-map.md` lists every table and file the packages write (data flow destinations, Execute SQL `INSERT` / `UPDATE` / `MERGE` / `TRUNCATE` targets, File System and FTP destinations) and read (data flow sources, lookups, Execute SQL `SELECT`s, Foreach file folders), with the packages on each side. It decides:

- **Cross-package dependencies.** A package that reads a table another package writes depends on that package's asset, not on the table. Packages that SQL Agent ran in sequence (job steps, or one schedule after another) become asset dependencies; the downstream one can run on `AutomationCondition.eager()` (or `automation_condition_applicator` naming the upstream assets) instead of its own schedule: write the equivalence row.
- **External and terminal tables.** A table nothing writes is an external `AssetSpec` upstream of its readers. A table nothing reads is a terminal output.
- **One producer per key.** When two packages write the same table, one asset produces it and the other is merged or depends on it, with evidence.
- **Cycles.** Two packages that each read what the other writes: leave the dependency out and name it as a finding.

Execute SQL text is free-form: a table found only by reading SQL is marked *inferred*.

Also map the Execute Package call graph: a child called by several parents is migrated before them.

## The migration log

`rewrite/migration-log.md` is the single source of truth. One row per package:

| Package | Wave | Tier | Status | Checks passed | Open findings | Cutover |
|---|---|---|---|---|---|---|
| `StgCustomers` | 1 | MECH | accepted | 1-10 | - | not started |
| `ValidateFiles` | 1 | JUDG | in progress | 1, 2, 6 | Script Task header check to confirm | - |

Status values: `not started`, `spec`, `in progress`, `accepted`, `deferred (<reason>)`. An estate is done when every row is `accepted` or `deferred` with a reason, and every connection manager, parameter and SQL Agent schedule is accounted for in some package's header (or listed as unused).

## Running packages in parallel

When the agent supports subagents (the plugin ships `ssis-package-migrator`), one package per subagent. Rules that keep them from breaking each other:

- Each subagent writes only its own `defs/<package>/`, `tests/test_<package>.py` and `rewrite/<package>.spec.md`. Shared files (`defs/shared/`, `.env.example`, `pyproject.toml`, the migration log, the table map) are written by the coordinator only. A subagent that needs a new shared piece or dependency asks for it in its report.
- Each subagent uses its own scratch folder (`tmp/<package>/`) and its own `DAGSTER_HOME` for tests (`tmp/<package>/dagster_home`).
- Migrate an Execute Package child before its parents, and a table's producer in the same wave as (or before) its consumers; until then, point the consumer at an external `AssetSpec`.
- Run `dg check defs` for the whole project after merging each batch: per-package checks do not catch asset key collisions.
- Batches of about five packages keep the review load sane.

## Order of work

1. Inventory the whole estate: package count, task and component counts per tier, connection managers, parameters, environments, SQL Agent jobs and schedules, Script Tasks and Script Components, third-party components, the table map and the call graph.
2. Build the shared pieces.
3. Pilot two or three packages end to end (a data flow, control flow with a Failure constraint or an event handler, a loop) and fix what the pilots reveal in the shared pieces.
4. Waves: Execute SQL and table-to-table data flows first, then Execute Package children and their parents, then packages with Script Tasks and complex data flows, then REDESIGN.
5. After each wave: whole-project `dg check defs`, the whole test suite, the migration log updated, and a short wave report (accepted, deferred with reasons, new shared pieces, open questions for the customer).
