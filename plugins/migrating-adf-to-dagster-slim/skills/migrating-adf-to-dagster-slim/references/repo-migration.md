# Migrating a whole factory

The per-pipeline workflow in SKILL.md is the unit. This page is what changes when the input is a factory with tens or hundreds of pipelines.

## Contents

- [Project layout](#project-layout)
- [Shared pieces, built once](#shared-pieces-built-once)
- [The dataset map](#the-dataset-map)
- [The migration log](#the-migration-log)
- [Running pipelines in parallel](#running-pipelines-in-parallel)
- [Order of work](#order-of-work)

## Project layout

One Dagster project for the factory, one folder per pipeline:

```
<project>/
  src/<pkg>/defs/
    shared/              resources and helpers: adf_flow.py (the activity runner), adf_expr.py (expressions.md), linked-service resources, external dataset AssetSpecs
    <pipeline>/          __init__.py (the header, job, schedules), components/<name>/defs.yaml, python/
  tests/test_<pipeline>.py
  rewrite/<pipeline>.spec.md
  rewrite/migration-log.md
  rewrite/dataset-map.md
  .env.example           every environment variable name, no values
```

`dg` loads every folder under `defs/` automatically: a new pipeline is a new folder. Use a folder name that is a valid Python identifier (lowercase the pipeline name, replace spaces and punctuation with `_`) and keep the ADF name in the job name and the header.

## Shared pieces, built once

Before the first wave, inventory across all pipelines (not per pipeline) and build these once:

- **Linked services.** One environment variable (or one resource) per linked service, named after it (`ADF_CONN_<NAME>`), used by every pipeline that uses the linked service; components reach a shared resource through their `resource_key` fields ([connections.md](connections.md)). One table of linked services: type, authentication (property names), integration runtime, environment variables, the pipelines that use it.
- **Global parameters.** One table of every global parameter and its environment variable (`ADF_GLOBAL_<NAME>`).
- **Integration runtimes.** Which linked services go through a self-hosted IR, and the network path the Dagster deployment needs.
- **The activity runner** (`defs/shared/adf_flow.py`, control-flow.md) when any pipeline has non-`Succeeded` edges.
- **External datasets.** One `dg.AssetSpec` per dataset that no pipeline writes, keyed `<linked service>/<dataset>`, with kinds from the linked service and the format.

## The dataset map

`rewrite/dataset-map.md` lists every dataset (and, for parameterised datasets, every literal table or file they reach), the pipelines that write it (Copy sinks, data flow sinks) and the pipelines that read it (Copy sources, Lookup, GetMetadata, Validation, data flow sources). It decides:

- **Cross-pipeline dependencies.** A pipeline that reads a dataset another pipeline writes depends on that pipeline's asset, not on the dataset. Pipelines ADF chained only with triggers (one at 02:00, the next at 03:00) become an asset dependency; the downstream one can run on `AutomationCondition.eager()` (or `automation_condition_applicator` with `allow_selection` naming the upstream assets) instead of its own schedule: write the equivalence row.
- **External and terminal datasets.** A dataset nothing writes is an external `AssetSpec` upstream of its readers. A dataset nothing reads is a terminal output: name it in the writer's metadata, or give it its own `AssetSpec` downstream.
- **One producer per key.** When two pipelines write the same table, one asset produces it; the other depends on it or is deferred as a duplicate (with evidence).
- **Cycles.** Two pipelines that each read what the other writes: leave the dependency out and name it as a finding.

Also map the ExecutePipeline call graph: a child called by several parents is migrated before them.

## The migration log

`rewrite/migration-log.md` is the single source of truth. One row per pipeline:

| Pipeline | Wave | Tier | Status | Checks passed | Open findings | Cutover |
|---|---|---|---|---|---|---|
| `LoadSales` | 1 | MECH | accepted | 1-10 | - | not started |
| `Orchestrator` | 2 | JUDG | in progress | 1, 2, 6 | ForEach failure semantics | - |

Status values: `not started`, `spec`, `in progress`, `accepted`, `deferred (<reason>)`. A factory is done when every row is `accepted` or `deferred` with a reason, and every trigger, linked service and data flow is accounted for in some pipeline's header (or listed as unused).

## Running pipelines in parallel

When the agent supports subagents (the plugin ships `adf-pipeline-migrator`), one pipeline per subagent. Rules that keep them from breaking each other:

- Each subagent writes only its own `defs/<pipeline>/`, `tests/test_<pipeline>.py` and `rewrite/<pipeline>.spec.md`. Shared files (`defs/shared/`, `.env.example`, `pyproject.toml`, the migration log, the dataset map) are written by the coordinator only. A subagent that needs a new shared resource or dependency asks for it in its report.
- Each subagent uses its own scratch folder (`tmp/<pipeline>/`) and its own `DAGSTER_HOME` for tests (`tmp/<pipeline>/dagster_home`).
- Migrate an ExecutePipeline child before its parents, and a dataset's producer in the same wave as (or before) its consumers; until then, point the consumer at an external `AssetSpec`.
- Run `dg check defs` for the whole project after merging each batch: per-pipeline checks do not catch asset key collisions.
- Batches of about five pipelines keep the review load sane.

## Order of work

1. Inventory the whole factory: pipeline count, activity count per tier, linked services, global parameters, integration runtimes, triggers, data flows, the dataset map and the call graph.
2. Build the shared pieces.
3. Pilot two or three pipelines end to end (a schedule, a tumbling window or event trigger, control flow with a failure path) and fix what the pilots reveal in the shared pieces.
4. Waves: scheduled Copy / SQL pipelines first, then ExecutePipeline children and their parents, then event triggers and data flows, then REDESIGN.
5. After each wave: whole-project `dg check defs`, the whole test suite, the migration log updated, and a short wave report (accepted, deferred with reasons, new shared pieces, open questions for the customer).
