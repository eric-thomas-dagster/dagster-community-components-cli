---
description: Migrate an Azure Data Factory, Synapse or Fabric export (or one pipeline) to Dagster with the migrating-adf-to-dagster-slim skill
argument-hint: "[path to the factory's git folder, ARM template, or one pipeline JSON file]"
---

Migrate the Azure Data Factory export at `$ARGUMENTS` (if empty, ask for the path) to Dagster, following the `migrating-adf-to-dagster-slim` skill. Read its SKILL.md first, then its `references/repo-migration.md` when the path holds more than one pipeline, and `references/platforms.md` when it is a Synapse workspace or a Fabric workspace.

1. **Preflight and inventory.** Do the skill's preflight, then inventory every pipeline under the path: activity counts by tier (MECH, JUDG, REDESIGN), linked services and their authentication (property names, never values), global parameters, integration runtimes, triggers, data flows, the ExecutePipeline call graph and the dataset map. Write `rewrite/migration-log.md` and `rewrite/dataset-map.md`.
2. **Plan.** Show the go/no-go outcome, the wave plan and the two or three pilot pipelines, and wait for the user's go-ahead before writing Dagster code.
3. **Shared pieces.** Scaffold the project if needed and build the shared pieces: one environment variable or resource per linked service, the activity runner when any pipeline needs it, external dataset specs and `.env.example` (names only).
4. **Pilots, then waves.** For a single pipeline, do the skill's workflow here. For several, give each pipeline to an `adf-pipeline-migrator` subagent (about five at a time), each told its pipeline file, the export folder, the shared resources and environment variables it may use, and its own `tmp/<pipeline>/` scratch folder. Migrate ExecutePipeline children before their parents. Merge their reports, add any shared pieces or dependencies they ask for, then run `dg check defs` and the whole test suite for the project.
5. **Log and report.** Update the migration log after each batch. End with the skill's report: accepted and deferred pipelines with reasons, losses, the secrets map (names only), and the cutover steps for a person to run.

Never run converted code against production, and never stop, start or delete a trigger or pipeline in the factory, or start anything in Dagster production: print the commands for the user instead.
