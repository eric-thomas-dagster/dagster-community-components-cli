---
name: migrating-snaplogic-to-dagster
description: Guide for migrating SnapLogic pipelines (.slp exports), triggered and scheduled tasks and accounts to Dagster. Use when the user mentions migrating, porting, converting or moving off SnapLogic to Dagster, wants to assess such a migration, or asks what a SnapLogic snap (Mapper, Router, Pipeline Execute, HTTP Client, an ELT or database snap) maps to in Dagster. Load dagster-expert alongside this skill for Dagster specifics.
---

# SnapLogic to Dagster migration

Migrate honestly and incrementally: SnapLogic stays authoritative until parity is shown, every source object gets an explicit disposition, and semantic differences are documented, never papered over.

**Status: foundation.** The tool loads `.slp` files, inventories snap classes and has a mapping reference. There is no converter yet; tier 3 below is future work and nothing here should be presented as converting pipelines.

## Install first

```
uv sync --extra dev                 # loader, inventory, tests (click, pytest)
uv sync --extra registry            # dagster, dg and dagster-community-components>=0.10.200: needed to load the tier 1 component and, later, to validate generated projects
```

Check component names and fields against the installed package (`python -c "import dagster_community_components"`), never from memory.

## Pick a tier first

| Tier | What it is | Use when |
|---|---|---|
| 1. Observe | Registry `SnapLogicProjectComponent` with `polling_sensor: true`: Dagster observes completed runs through the runtime API; SnapLogic still runs everything | You want SnapLogic runs in Dagster's lineage and alerting now |
| 2. Bridge | Same component, `tasks:` declared with `invoke_url`: Dagster invokes triggered tasks (sync, or poll to a terminal state) | Dagster should own the schedule and dependencies while SnapLogic still does the work |
| 3. Native | Pipelines become Dagster assets (Python, registry components, resources). Needs a converter | You want to retire the SnapLogic pipeline. Not built yet |

Tiers 1 and 2 need no `.slp`: they need the task list and invocation URLs (`docs/migration-intake.md`). The component README says the URL cannot be derived and the runtime API shape should be checked against the customer's own tenant; this skill ran only that the component imports and a one-task config validates.

## Hard rules

1. **Stubs must be loud, never quiet.** Once a converter exists, every unit (pipeline, snap) is translated, translated with a stated caveat, or a stub that fails with `SNAPLOGIC-CAVEAT: <reason>`, keeping its place in the graph. A body that returns success is never acceptable.
2. **No silent omissions.** Every pipeline, snap and account ends complete or deferred(reason). Unknown snap classes are listed, never dropped.
3. **Do not invent SnapLogic semantics.** `reference/mapping.md` says what was read from samples and what was verified. Anything else (expression language, error views, batching, ordering, Snaplex behavior) is checked against SnapLogic's documentation or a real export first, and the finding recorded.
4. **Resource-first.** A snap that calls a service (database, HTTP, cloud storage, SaaS API) becomes a Dagster resource for its Account (a `*_resource` component from the registry, or an integration library) and the call is plain Python inside an asset. Registry components first, integration libraries next, a small shim or a loud stub last. Search for an existing resource before writing one.
5. **Never copy a secret.** `.slp` account references carry a label and class only. Generate names in a `.env.example`, never values, and a table of SnapLogic Account to Dagster resource. Say "your deployment's environment configuration or secret store"; do not assume a hosted product.
6. **Honest verdicts.** Separate equivalent, equivalent with differences, fails the same way as the source, source could not run, not comparable. Never count an unrunnable original as a pass or fail; say what a pass did not observe.
7. **Held-out discipline.** State which corpus is training data and which is held out; report the held-out number; cap files per source repository so one repository cannot dominate a percentage (`docs/corpus.md`).
8. **Check the harness first.** Before blaming the mapping, check missing env vars, tasks that never ran, and baselines that ran nothing.
9. **Keep the wishlist.** One gaps-only file, `reference/component-wishlist-open.md`, each line run or read against the installed registry version.
10. **Cutover only with approval.** Per-pipeline checklist; pause or disable a SnapLogic task only with the user's explicit approval, one domain at a time.

## Workflow

### Phase 0: Input
Ask for `.slp` exports and the task list (`docs/migration-intake.md`). Check the file loads: `snaplogic-to-dagster show pipeline.slp`. Invalid JSON and files without `snap_map` are reported, not skipped silently.

### Phase 1: Inventory (read-only)
```
snaplogic-to-dagster inventory path/to/exports --out snap-frequency.md
```
Counts snap classes, accounts, parameters, goto links and expression-bearing snaps. Compare each class with `reference/mapping.md`; classes not listed there are unmapped.

### Phase 1.5: Go/no-go
Choose the tier per pipeline. Tier 1 or 2 for everything is the safe start; tier 3 only where every snap has a verdict and the JUDG and manual units have an owner. Record: migrate, migrate with conditions, or not yet with the gaps named.

### Phase 2 onward (future)
Convert, validate (definitions load, structure matches the source graph, dry run), resolve flagged units, run side by side, cut over, report. These follow the sibling skills' shape (`../migrating-runmyjobs-to-dagster`, `../migrating-adf-to-dagster`) but are not implemented here.

## Files

| Path | What |
|---|---|
| `src/snaplogic_to_dagster/` | `loader.py` (.slp to typed model), `inventory.py`, `cli.py` (`show`, `inventory`) |
| `reference/mapping.md` | snap class to target, tier, verdict, run-versus-read marking |
| `reference/snap-frequency.md` | generated from the corpus |
| `reference/component-wishlist-open.md` | open asks for the components registry |
| `docs/DESIGN.md`, `docs/corpus.md`, `docs/migration-intake.md` | observed file shape, corpus provenance, customer asks |
