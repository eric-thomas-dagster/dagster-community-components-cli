# Migrating a SnapLogic estate

The per-pipeline method in SKILL.md is the unit. This page is what changes for tens or hundreds of pipelines: tiers per pipeline, shared accounts, pipelines that feed each other, and parallel work.

## Contents

- [Tiers: observe, bridge, rewrite](#tiers-observe-bridge-rewrite)
- [Project layout](#project-layout)
- [Shared pieces, built once](#shared-pieces-built-once)
- [The estate map](#the-estate-map)
- [The migration log](#the-migration-log)
- [Running pipelines in parallel](#running-pipelines-in-parallel)
- [Order of work](#order-of-work)

## Tiers: observe, bridge, rewrite

Not every pipeline needs rewriting on day one. Choose per pipeline:

| Tier | What | Needs | Use when |
|---|---|---|---|
| 1. Observe | `SnapLogicProjectComponent` with `polling_sensor: true`: Dagster records SnapLogic's completed runs as materializations; SnapLogic still runs everything | org, task names, credentials by env var name (`email_env_var` / `password_env_var` or `jwt_token_env_var`) | you want SnapLogic runs in Dagster's lineage and alerting now |
| 2. Bridge | the same component with `tasks:` rows holding `invoke_url` (or `project_space` + `project` + `task_type` for the derived URL; check it on the org): Dagster calls the triggered task (`default_execution_mode` `poll` waits for a terminal state) | the task list with invocation URLs (Task Details in SnapLogic Manager; the export does not hold them) | Dagster should own the schedule and dependencies while SnapLogic does the work |
| 3. Rewrite | the pipeline as Dagster assets (SKILL.md) | the `.slp`, samples, accounts by name | you are retiring the pipeline and every snap has an outcome |

Tier 1 and 2 need no `.slp`. The component's own README says the runtime API should be checked against the customer's tenant: validate the YAML with `dg check defs`, then run one task in a non-production org with the user's approval. Read `dagster-component schema snaplogic_project --format json` for the exact fields; never invent one.

A pipeline moves up a tier one at a time; a pipeline in tier 3 that another tier-2 pipeline calls keeps its SnapLogic task until the caller is rewritten too.

## Project layout

```
<project>/
  src/<pkg>/defs/
    shared/              sl_ops.py (expressions.md)
    resources/<account>/ defs.yaml: one resource per SnapLogic account
    external_sources/    defs.yaml (ExternalAssetCatalogComponent) or sources.py: what pipelines read and no pipeline writes
    snaplogic_tasks/     defs.yaml: tier 1 / 2 SnapLogicProjectComponent
    <pipeline>/          <pipeline>.py (assets, job, header), schedule/ or automation/ defs.yaml
  tests/test_sl_ops.py, tests/test_<pipeline>.py
  samples/<pipeline>/    sample inputs and SnapLogic's outputs from the intake
  rewrite/<pipeline>.spec.md, rewrite/migration-log.md, rewrite/estate.md
  .env.example           every variable name, no values
```

Keep each `defs.yaml` in its own folder: a folder holding `defs.yaml` is loaded as one component and Python files beside it are not loaded.

## Shared pieces, built once

- **The helper module** and its tests. Extend it, with a test, when a pipeline needs a documented function it lacks; never fork it per pipeline.
- **Resources: one per account**, named after the account label (`resource_key`), with environment variable names built from the label (`SL_PG_WAREHOUSE_PASSWORD`). Several pipelines sharing an account share the resource and its concurrency pool (`pool=` on each asset that uses it; limit it with `dagster instance concurrency set <pool> <n>`).
- **External sources**: one declaration per thing read that no pipeline writes, keyed as in mapping.md.
- **The file root**: one `SNAPLOGIC_FILE_ROOT` for SnapLogic's file store; list every path under it.
- **Tasks and schedules**: one table from the intake: task, pipeline, kind (triggered, scheduled, Ultra), cron and timezone, invocation URL (by variable name), owner.

## The estate map

`rewrite/estate.md`, built during the inventory from every export:

- **Calls**: each Pipeline Execute, Pipeline Loop and error pipeline: caller, callee, in the export or not, literal or chosen at run time, parameters passed.
- **Data hand-offs**: each location (file path or template, table, object) with the pipeline that writes it and the ones that read it. One producer per asset key: a location two pipelines write is decided with the owner (one owns it, or the key is prefixed by pipeline and both are kept, declared).
- **Accounts**: each account label and kind, the pipelines using it, the resource key.
- **Roots**: pipelines nothing calls or feeds: these get the schedules; the others run from their upstream (eager automation condition) or from the caller.
- **Cycles**: a pipeline-to-pipeline cycle cannot be an asset graph: break it with the owner (usually one edge becomes a schedule).

## The migration log

`rewrite/migration-log.md`, one row per pipeline:

| Pipeline | Tier | Wave | Status | Checks passed | Parity | Open findings | Cutover |
|---|---|---|---|---|---|---|---|
| `split_orders` | 3 | 1 | accepted | 1-10 | equal to SnapLogic output | - | not started |
| `sync_crm` | 2 | - | bridged | 1 | n/a | Script snap: owner to decide | - |

Status: `not started`, `observed`, `bridged`, `spec`, `in progress`, `accepted`, `deferred (<reason>)`. Below the table, every snap that is not `complete` with its reason.

## Running pipelines in parallel

With subagents (the plugin ships `snaplogic-pipeline-migrator`), one pipeline per subagent:

- A subagent writes only `defs/<pipeline>/`, `tests/test_<pipeline>.py` and `rewrite/<pipeline>.spec.md`. Shared files (`shared/`, `resources/`, `external_sources/`, `snaplogic_tasks/`, `.env.example`, `pyproject.toml`, the log, the estate map) are the coordinator's. A subagent asks for a resource, a helper function or an external source in its report.
- Each subagent has its own scratch folder `tmp/<pipeline>/`, its own `DAGSTER_HOME` and `SNAPLOGIC_FILE_ROOT` copy.
- After each batch, run `dg check defs` and the whole test suite: per-pipeline checks miss key collisions and name clashes between pipelines.
- Give a caller and its in-export children to the same subagent, or migrate the children first.

## Order of work

1. Inventory every export (snap classes, accounts, parameters, calls, locations), plus the task list. Every class gets a row in mapping.md or is a finding.
2. Put the estate on tier 1 (observe) if the team wants visibility first.
3. Build the shared pieces.
4. Pilot two or three pipelines end to end: one file-only pipeline with samples, one with an account, one with Pipeline Execute.
5. Waves: file and transform pipelines, then database and API pipelines, then callers with their children, then the redesigns (Script, ELT Load, AI snaps, Ultra tasks), which may stay on tier 2.
6. After each wave: whole-project checks, the log, a short wave report.
