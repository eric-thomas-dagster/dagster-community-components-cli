# Migrating a whole RunMyJobs export

The per-unit workflow in SKILL.md is the unit. This page is what changes when the input is a CAR export (or several) with tens or hundreds of chains and definitions.

## Contents

- [Project layout](#project-layout)
- [Shared pieces, built once](#shared-pieces-built-once)
- [The migration log](#the-migration-log)
- [Running units in parallel](#running-units-in-parallel)
- [Cross-unit wiring](#cross-unit-wiring)
- [Order of work](#order-of-work)

## Project layout

One Dagster project for the export, one folder per unit:

```
<project>/
  src/<pkg>/definitions.py          defs_with_automation_rules(__file__) when any unit uses automation rules
  src/<pkg>/defs/
    shared/smtp/defs.yaml           one smtp_resource (resource_key smtp)
    shared/sap_<system>/defs.yaml   one sap_rfc_resource per SAP system
    shared/rmj_events/defs.yaml     external_asset_catalog: events raised outside the export
    <unit_id>/defs.yaml             the unit's components, schedule, sensors, header and decision record
    <unit_id>_py/<module>.py        ported RedwoodScript, when there is any (never next to a defs.yaml)
  tests/helpers.py, tests/test_<unit_id>.py
  rewrite/<unit_id>.spec.md
  rewrite/migration-log.md
  rewrite/estate.md                 queues, events, shared scripts, which unit calls which
  .env.example                      every environment variable name, no values
```

`dg` loads every folder under `defs/`: a new unit is a new folder. A unit id is the chain or definition name in lower snake case; prefix the partition when two partitions hold the same name (`finance__nightly`).

## Shared pieces, built once

Before the first wave, inventory across all units and build these once:

- **Pools.** One table of queues: queue, pool name (lower snake case), limit (ExecutionSize, or what the user says), units that use it. The limits are instance settings: list the `dagster instance concurrency set <pool> <n>` commands for the cutover plan. A queue shared by several units completes only when every unit using it is migrated.
- **Connections.** One table of every connection, database, SAP system and mail server named in the export, with its environment variable names (`RMJ_CONN_<NAME>`, `RMJ_SQLPLUS_<NAME>`, `SAP_<SYSTEM>_PASSWORD`, `SMTP_PASSWORD`). `.env.example` lists them all, without values.
- **Resources.** One `smtp_resource`, one `sap_rfc_resource` per SAP system, and where the user prefers a shared connection over per-component env vars, one `sql_url_resource` per database, one `ssh_resource` per remote host, one `dbt_cloud_resource`, and one `resource_gate_resource` when any unit uses `resource_gate`, all in `defs/shared/`, used by every unit by `resource_key`. Never one copy per unit.
- **Events.** One `external_asset_catalog` with every event raised outside the export (`rmj_event/<name>`), and the list of who must report each one.
- **Shared scripts.** RedwoodScript libraries (`Library/`) and scripts called by several definitions: port once into a shared Python module, or keep the shell scripts on the code location and reference their path.

## The migration log

`rewrite/migration-log.md` is the single source of truth. One row per unit, plus one per queue, event, submit frame and report:

| Unit | Kind | Wave | Class | Status | Checks passed | Open findings | Cutover |
|---|---|---|---|---|---|---|---|
| `nightly` | chain | 1 | MECH | accepted | 1-10 | time zone confirmed by user | not started |
| `calc_margin` | definition | 3 | REDESIGN | deferred (RedwoodScript reads job history) | 1, 6, 7 | - | - |
| `batch_queue` | queue | 1 | MECH | accepted | - | limit 4 to set | - |

Status values: `not started`, `spec`, `in progress`, `accepted`, `bridged`, `retired (<reason>)`, `deferred (<reason>)`. A migration is done when every row has one of the last four with a reason where one is required.

## Running units in parallel

When the agent supports subagents (the plugin ships `runmyjobs-migrator`), one unit per subagent:

- Each subagent writes only `defs/<unit_id>/`, `defs/<unit_id>_py/`, `tests/test_<unit_id>.py`, `rewrite/<unit_id>.spec.md` and its scratch folder `tmp/<unit_id>/`. Shared files (`defs/shared/`, `definitions.py`, `.env.example`, `pyproject.toml`, the migration log, `estate.md`) are written by the coordinator only. A subagent that needs a new shared piece asks for it in its report.
- Each subagent uses its own `DAGSTER_HOME` for tests (`tmp/<unit_id>/dagster_home`).
- Run `dg check defs` and the whole test suite after merging each batch: per-unit checks do not catch asset key, schedule name or sensor name collisions.
- Batches of about five units.

## Cross-unit wiring

`rewrite/estate.md` records what crosses unit boundaries:

- **Chains that call chains.** Decide once per parent: inline the child (one pipeline) or keep the child a unit and depend on its terminal assets. Write the choice in both units' decision records.
- **Events.** For each event: who raises it (a unit, or outside), who waits for it. Migrate a waiter in the same wave as its raiser, or point it at the external asset until the raiser arrives.
- **Definitions called by several chains.** Each call is its own asset in its chain (the same script under different keys is fine: they are different job outcomes). Shared parameters go in the shared connections table.
- **Queues.** One pool per queue across all units.

## Order of work

1. Inventory the whole export: objects per type, chains, calls per class, definition types, built-ins, queues, events, tables, reports, and the missing pieces (frames, windows, called definitions not in the export).
2. Ask for what is missing (submit frames, time windows, queue limits, holiday calendars, connection names).
3. Build the shared pieces.
4. Pilot two or three units end to end (a scheduled chain, an event or file trigger, a status handler or precondition) and fix what the pilots reveal in the shared pieces.
5. Waves: OS and SQL chains first, then events and preconditions, then SAP, then RedwoodScript and REDESIGN.
6. After each wave: whole-project `dg check defs`, the whole test suite, the migration log updated, and a short wave report (accepted, bridged, deferred with reasons, new shared pieces).
