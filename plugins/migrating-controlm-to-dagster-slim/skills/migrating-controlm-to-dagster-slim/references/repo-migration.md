# Migrating a whole Control-M estate

The per-folder workflow in SKILL.md is the unit. This page is what changes when the input is an export (or several) with tens or hundreds of folders.

## Contents

- [Project layout](#project-layout)
- [Shared pieces, built once](#shared-pieces-built-once)
- [The migration log](#the-migration-log)
- [Running folders in parallel](#running-folders-in-parallel)
- [Cross-folder wiring](#cross-folder-wiring)
- [Order of work](#order-of-work)

## Project layout

One Dagster project for the estate (or one per Control-M application, when teams own them separately), one folder per Control-M folder:

```
<project>/
  src/<pkg>/definitions.py            defs_with_automation_rules(__file__) when any folder uses automation rules
  src/<pkg>/defs/
    ctm_conditions/defs.yaml          external_asset_catalog (conditions nothing adds) + automation_condition_applicator rules
    ctm_actions/defs.yaml             event_automation: On-Do mails, force jobs, Shouts
    ctm_resources/defs.yaml           resource_gate_resource, when any job needs quantities, shared locks or several resources
    <profile>_connection/defs.yaml    one sap_rfc_resource per SAP connection profile
    <folder_id>/defs.yaml             the folder's components, schedules, header and decision record
    <folder_id>_py/<module>.py        Python, when there is any (never next to a defs.yaml)
  tests/helpers.py, tests/test_<folder_id>.py
  rewrite/<folder_id>.spec.md
  rewrite/migration-log.md
  rewrite/estate.md                   conditions, resources, calendars, profiles, which folder uses which
  .env.example                        every environment variable name, no values
```

`dg` loads every folder under `defs/`: a new Control-M folder is a new folder. A folder id is the folder name in lower snake case; prefix the server when two servers hold the same name (`ctm_prod__fin_eod`).

## Shared pieces, built once

Before the first wave, inventory across all folders and build these once:

- **Conditions.** One table: condition, adders (folder/job), waiters (folder/job, OrderDate, AND/OR). Conditions added and waited for inside one folder become deps in that folder. Cross-folder ones become deps plus a rule in `ctm_conditions/`. Conditions with no adder become `ctm_condition/<name>` external assets, with who must report each one.
- **Resources.** One table: resource, type (quantitative / control), maximum (`ctm run resources::get`, or ask), jobs and quantities. One unit and exclusive locks become pools (`ctm_<name>`, `ctm_lock_<name>`); list the `dagster instance concurrency set` commands for the cutover plan. Anything else: counters in the one `resource_gate_resource`. A resource shared by several folders completes only when every folder using it is migrated.
- **Connection profiles.** One table of every profile with its environment variable names (`CTM_CONN_<PROFILE>`, `CTM_CP_<PROFILE>_USER` / `_PASSWORD`, `CTM_SPARK_MASTER`); `.env.example` lists them all, without values. One `sap_rfc_resource` per SAP profile, used by every folder by `resource_key`.
- **Calendars.** One table: calendar, years covered, dates, folders that use it. Copy the dates into each schedule that uses it; note the last year covered.
- **Mail.** One set of `SMTP_*` variable names for every event automation.
- **Global variables.** Every `%%\NAME` as `CTM_VAR_<NAME>`, with who sets it in production.

## The migration log

`rewrite/migration-log.md` is the single source of truth. One row per folder, plus one per condition, resource, calendar and connection profile:

| Unit | Kind | Wave | Class | Status | Checks passed | Open findings | Cutover |
|---|---|---|---|---|---|---|---|
| `fin_eod` | folder | 1 | JUDG | accepted | 1-10 | New Day time confirmed by user | not started |
| `fin_reporting` | folder | 2 | REDESIGN | bridged (RefreshBO plug-in) | 1-10 | PublishReport deferred (%%$PREV) | - |
| `FIN_EOD_COMPLETE` | condition | 1 | MECH | complete (deps) | - | - | - |
| `DB_CONN` | resource | 1 | JUDG | complete (gate counter 2) | - | maximum to confirm | - |

Status values: `not started`, `spec`, `in progress`, `complete`, `accepted`, `bridged (<reason>)`, `removed (Dummy)`, `deferred (<reason>)`. A migration is done when every row has one of the last five with a reason where one is required.

## Running folders in parallel

When the agent supports subagents (the plugin ships `controlm-migrator`), one folder per subagent:

- Each subagent writes only `defs/<folder_id>/`, `defs/<folder_id>_py/`, `tests/test_<folder_id>.py`, `rewrite/<folder_id>.spec.md` and its scratch folder `tmp/<folder_id>/`. Shared files (`ctm_conditions/`, `ctm_actions/`, `ctm_resources/`, connection folders, `definitions.py`, `.env.example`, `pyproject.toml`, the migration log, `estate.md`) are written by the coordinator only. A subagent that needs a rule, automation or shared piece puts it in its report.
- Give each subagent the conditions table, so it knows which waits are cross-folder.
- Each subagent uses its own `DAGSTER_HOME` for tests (`tmp/<folder_id>/dagster_home`).
- Run `dg check defs` and the whole test suite after merging each batch: per-folder checks do not catch asset key, schedule name or sensor name collisions, or a rule whose selection names an asset that does not exist yet.
- Batches of about five folders.

## Cross-folder wiring

- **Conditions.** Migrate a waiter in the same wave as its adder, or point it at an external asset `ctm_condition/<name>` until the adder arrives (then replace the external asset with the adder's asset and keep the rule).
- **Dummy jobs that add conditions for other folders.** The waiters depend on the Dummy's upstreams (see the FIN_EOD / FIN_REPORTING example).
- **Force job (`Run`, `DOFORCEJOB`) across folders.** One event automation in `ctm_actions/`; the target must be migrated (or bridged) first.
- **Shared resources.** One pool or one gate counter across all folders.
- **Bridged jobs.** A bridged job can be a dependency of native assets and the reverse; list each bridged job and its planned port in `estate.md`.

## Order of work

1. Inventory the whole estate: folders, jobs per type and class, conditions, resources, calendars, cyclic jobs, On-Do actions, profiles, plug-ins, and what is missing (calendars, globals, maximums, New Day time).
2. Ask for what is missing.
3. Build the shared pieces.
4. Pilot two or three folders end to end (a scheduled folder, a folder waiting for another folder or a file watcher, a cyclic job or On-Do action) and fix what the pilots reveal in the shared pieces.
5. Waves: command, script, SQL and transfer folders first, then cross-folder conditions and calendars, then SAP and Spark, then plug-ins (bridge) and REDESIGN.
6. After each wave: whole-project `dg check defs`, the whole test suite, the migration log updated, and a short wave report (accepted, bridged, deferred with reasons, new shared pieces).
