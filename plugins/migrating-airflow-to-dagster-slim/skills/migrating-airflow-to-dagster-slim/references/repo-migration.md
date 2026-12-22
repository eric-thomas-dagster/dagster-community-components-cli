# Migrating a whole Airflow repository

The per-DAG workflow in SKILL.md is the unit. This page is what changes when the input is a `dags/` folder with tens or hundreds of DAGs.

## Contents

- [Project layout](#project-layout)
- [Shared pieces, built once](#shared-pieces-built-once)
- [The migration log](#the-migration-log)
- [Running DAGs in parallel](#running-dags-in-parallel)
- [Cross-DAG wiring](#cross-dag-wiring)
- [Order of work](#order-of-work)

## Project layout

One Dagster project for the repository, one folder per DAG:

```
<project>/
  src/<pkg>/defs/
    shared/              resources.py (one per Airflow Connection), helpers moved from dags/ and plugins/
    <dag_id>/            the DAG's assets, schedule, sensors (Python modules or defs.yaml instances)
  tests/test_<dag_id>.py
  rewrite/<dag_id>.spec.md
  rewrite/migration-log.md
  rewrite/dataset-map.md
  .env.example           every environment variable name, no values
```

`dg` loads every folder under `defs/` automatically: a new DAG is a new folder, no registry file to edit.

## Shared pieces, built once

Before the first wave, inventory across all DAGs (not per DAG) and build these once:

- **Resources.** One resource per Airflow Connection id, defined in `defs/shared/`, under a key named after the connection (`warehouse_pg` for `conn_id="warehouse_pg"`), with fields from environment variables named after it. Every DAG that used the connection uses the same resource. Never one copy per DAG.
- **Helpers.** Modules that DAGs import from `dags/` or `plugins/` (custom operators, SQL builders, utilities) move once to `defs/shared/` (or a `lib/` package), with their Airflow imports removed. Custom operators used by several DAGs become a component (see providers-and-factories.md).
- **Variables.** One table of every Variable key and its environment variable name; `.env.example` lists them all.
- **Pools.** One list of pools with their slot limits (ask the user: the limits live in Airflow's database).
- **Factories.** A factory that produces many DAGs is one component with many instances, migrated as one unit (see providers-and-factories.md).

## The migration log

`rewrite/migration-log.md` is the single source of truth. One row per DAG:

| DAG | Wave | Tier | Status | Checks passed | Open findings | Cutover |
|---|---|---|---|---|---|---|
| `orders_daily` | 1 | MECH | accepted | 1-10 | - | not started |
| `fx_rates` | 1 | JUDG | in progress | 1, 2, 5 | XCom shape of `rates` | - |

Status values: `not started`, `spec`, `in progress`, `accepted`, `deferred (<reason>)`. Update the row when a DAG changes status. A repository is done when every row is `accepted` or `deferred` with a reason.

## Running DAGs in parallel

When the agent supports subagents (the plugin ships `airflow-dag-migrator`), one DAG per subagent. Rules that keep them from breaking each other:

- Each subagent writes only its own `defs/<dag_id>/`, `tests/test_<dag_id>.py` and `rewrite/<dag_id>.spec.md`. Shared files (`defs/shared/`, `.env.example`, `pyproject.toml`, the migration log, the dataset map) are written by the coordinator only. A subagent that needs a new shared resource or dependency asks for it in its report.
- Each subagent uses its own scratch folder (`tmp/<dag_id>/`) and its own `DAGSTER_HOME` for tests (`tmp/<dag_id>/dagster_home`), never a shared temp path.
- Run `dg check defs` for the whole project after merging each batch: per-DAG checks do not catch key collisions between DAGs.
- Batches of about five DAGs at a time keep the review load sane.

## Cross-DAG wiring

`rewrite/dataset-map.md` lists every dataset URI (outlets, inlets, dataset schedules), its asset key, the one DAG that produces it and the DAGs that consume it. Build it during the inventory. It decides:

- **Asset keys.** Each URI maps to one key, used by producer and consumers alike.
- **One producer per key.** When several DAGs write the same table, one asset produces it; the others depend on it or are deferred as duplicates (with evidence). Never invent per-DAG keys for one table.
- **Triggers.** `schedule=[dataset]`, `ExternalTaskSensor` and `TriggerDagRunOperator` become deps plus an automation condition across folders (see mapping.md). Migrate a consumer in the same wave as its producer, or point it at an external `dg.AssetSpec` until the producer arrives.

## Order of work

1. Inventory the whole repository: DAG count, task count per tier, the Connections, Variables, pools, custom operators, factories and the dataset map.
2. Build the shared pieces.
3. Pilot two or three DAGs end to end (a plain schedule, a sensor or dataset trigger, XCom or branching) and fix what the pilots reveal in the shared pieces.
4. Waves: plain scheduled DAGs first, then sensors and cross-DAG triggers, then branching and mapping, then REDESIGN.
5. After each wave: whole-project `dg check defs`, the whole test suite, the migration log updated, and a short wave report (accepted, deferred with reasons, new shared pieces).
