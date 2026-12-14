---
name: migrating-ssis-to-dagster
description: Guide for migrating SQL Server Integration Services (SSIS) packages and projects (.dtsx, .ispac, .dtproj, SSISDB environments) to Dagster. Use when the user mentions migrating, porting, converting or moving off SSIS, wants to assess an SSIS estate, or asks how SSIS control flow, data flows, precedence constraints, event handlers, connection managers or parameters map to Dagster.
---

# SSIS to Dagster migration

## Install first

```
uv sync --extra dev          # click, pyyaml, the ADF skill (shared validation gates), Dagster, the registry components, pandas, openpyxl, sqlalchemy
```

The generated project's own `pyproject.toml` lists what it needs: `dagster`, `sqlalchemy`, `pandas`, `dagster-community-components`, and `openpyxl` when a package uses Excel. Add the SQLAlchemy driver your connection URLs name (for example `pyodbc` for SQL Server). Credentials come from the environment, never from the packages.

Migrate honestly and incrementally. SSIS stays authoritative until parity is shown. Every task gets an explicit disposition in MIGRATION.md, and every semantic difference is written down, never papered over.

## Pick a tier first

| Tier | What it is | Use when |
|---|---|---|
| 1. Orchestrate | The registry's `ssis_workspace` (`dagster-community-components`) runs packages deployed to SSISDB as Dagster assets and polls them. SSIS still does the work | You want SSIS in Dagster's graph, alerting and history now |
| 2. Native | This skill's converter. Packages become Dagster assets; tasks run on registry components where one fits, and on a generated runtime otherwise | You want to retire SSIS |

## Phase 0: get the project

Ask for the SSDT project folder (`.dtsx`, `.conmgr`, `Project.params`, `.dtproj`) or the deployed `.ispac`. For environments, ask for the SSMS **Script** output of each SSISDB environment (`catalog.create_environment` ...); environments are not in the project files. For schedules, ask for the SQL Agent jobs that run the packages.

## Phase 1: inventory

```
uv run ssis-to-dagster inventory <folder | .ispac | .dtproj | .dtsx>
```

This is read only. It lists the packages, their format, the task and data flow component counts, connections, parameters, environments, and how many secrets were dropped.

## Phase 2: convert

```
uv run ssis-to-dagster convert <path> --out-dir <project> --pkg <python_package>
```

It writes a `dg` project plus `MIGRATION.md`, `migration_manifest.json`, `.env.example` (names only), `environments/*.env` and `scripts/` (Script Task sources). Read MIGRATION.md with the user. It has a row per task saying what it became (registry component, generated Python, stub, disabled), why, and what differs from SSIS. `reference/mapping.md` is the full table.

Registry components come first. Before you write code for a construct the converter left as Python, search the registry (`dagster-component search "<terms>" --json`). Never assert a gap without that search. Gaps found so far are in `reference/component-wishlist-open.md`.

## Phase 3: validate

```
uv run ssis-to-dagster validate <project> --execute
cd <project> && uv sync && uv run dg check defs
```

| Gate | What it checks |
|---|---|
| 1 | The generated Python compiles |
| 2 | `dg list defs` loads every definition |
| 3 | The assets and their deps match the manifest |
| 4 | Every asset runs once with `SSIS_DRY_RUN=1`. Stubs must fail with `SSIS-CAVEAT`; nothing else may fail. Registry components must carry `dry_run` |

Then run against stand-ins (a copy of the databases, local folders) and compare row counts and outputs with an SSIS run before cutting over. Run `uv run dg dev` to browse and materialize.

## Phase 4: resolve stubs

Each stub fails with `SSIS-CAVEAT: <task>: <reason>`:

- **Script Task:** port `scripts/<package>__<task>.cs` into the stub function. Read variables with `ctx.v("User::X")` and write them with `ctx.set("User::X", value)`.
- **Untranslated component or expression:** write the pandas step, or use a registry transform.
- **External Execute Package:** convert the other project too.

## Two routes: convert (default) and rewrite

`convert` translates every task deterministically and is the default and the fallback. For a package the converter stubs (a Script Task, a Pivot or another untranslated component, a Failure constraint you would rather make a sensor) or one you want idiomatic, the rewrite route writes a facts-only spec, a prompt, and gates what you write:

```
ssis-to-dagster convert <project> --out-dir out --pkg my_migrated                                   # the reference draft
ssis-to-dagster analyze <project> --out-dir rewrite --manifest out/migration_manifest.json          # <package>.spec.md/.json, deterministic, read-only
ssis-to-dagster prompt rewrite --package my_rewrite --converter-dir out                             # <package>.prompt.md
# ... load dagster-expert and dagster-community-components, follow rewrite/<package>.prompt.md, write src/my_rewrite/defs/<package>/ ...
ssis-to-dagster accept rewrite/<package>.spec.json --project my_rewrite --sql-seed seed.sql         # the 8 gates; exit 0 only when all pass
ssis-to-dagster equivalence rewrite --converter-project out --rewrite-project my_rewrite            # the two routes compared against the spec
```

One unit per package. Its steps are the tasks and containers, every data flow component and every event-handler task, with path ids (`Load Products/Products File`, `OnError/Log Error`); the header docstring of `defs/<package>/__init__.py` accounts for each, and for each connection manager and event handler. The spec holds the precedence constraints with their outcomes and expressions, the SQL and source queries verbatim, Script Task source code, parameters (sensitive ones without a value), variables, SSISDB environment references, and what the converter does today. The gates, the formats and the code are shared with the ADF skill (`adf_to_dagster.rewrite`; its `reference/rewrite-route.md` describes them); `ssis_to_dagster.rewrite.ssis_spec` adds the SSIS spec builder and idioms. SQL Agent schedules are not in the packages, so a rewrite has a schedule only if you give it one. A worked example is in `examples/rewrite/` (ExportSales and ValidateFiles, both stubbed by the converter; `run_all.py` regenerates it).

## What was verified

The tests (`tests/`) cover parsing (folder, `.dtproj`, `.ispac`, format 6 and 8, secrets, environments), the expression translator, the control-flow rules, and the conversion. They run `dg check defs` and gates 1-4 on both sample projects, and materialize the cookbook packages with SQLite, local files and recording FTP / SMTP fakes. The WWI package runs with recording SQL fakes, because its procedures exist only in SQL Server. Nothing was run against SQL Server, SSISDB, a mail server or an FTP server. The rewrite route was followed on 2 packages, ExportSales and ValidateFiles; the converter stubs both. Both pass the 8 gates. The gate materialized the pivot against SQLite with a seed table; the Excel write, the header check and the two failure sensors were not run. `examples/rewrite/equivalence.md` compares the two routes: both keep every precedence pair, and the converter leaves 4 stubs in each package, the rewrite none.
