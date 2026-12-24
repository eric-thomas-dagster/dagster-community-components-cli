---
description: Migrate StreamSets pipelines (an export folder, a Control Hub .zip, or one pipeline JSON) to Dagster with the migrating-streamsets-to-dagster-slim skill
argument-hint: "[path to exports folder, .zip or one pipeline JSON]"
---

Migrate the StreamSets pipelines at `$ARGUMENTS` (if empty, ask for the path, or list the intake questions from the skill's `references/estate-and-cutover.md`) to Dagster, following the `migrating-streamsets-to-dagster-slim` skill. Read its SKILL.md first, then `references/estate-and-cutover.md` when there is more than one pipeline. Read exports as JSON only; unpack a `.zip` into a new empty folder.

1. **Preflight and inventory.** Do the skill's preflight, then inventory every pipeline: title, id, shape (batch, polling, unbounded), tier, MECH / JUDG / REDESIGN, stage classes, scripting and encryption stages, parameter names (never values), fixed sources and destinations, and which pipelines read what another writes. Write `rewrite/inventory.md` and `rewrite/migration-log.md`.
2. **Plan.** Show the go/no-go outcome per pipeline, the pipelines that stay in StreamSets (tier 1), the order (upstream first), the two or three pilots, and the questions the export cannot answer. Wait for the user's go-ahead before writing Dagster code.
3. **Shared pieces.** Scaffold the project if needed; add tier 1 observation for the Control Hub jobs the user listed; build the shared resources (one per connection), lineage assets and `.env.example`.
4. **Pilots, then batches.** For a single pipeline, do the skill's workflow here. For several, give each pipeline to a `streamsets-pipeline-migrator` subagent (about five at a time), each told its export file, unit name, the shared resource keys and pools it may use, the asset keys of its upstream pipelines, and its own `tmp/<unit>/` scratch folder. Merge their reports, add what they ask for, then run `dg check defs` and the whole test suite.
5. **Log and report.** Update the migration log after each batch. End with the skill's report: accepted, deferred and tier 1 pipelines with reasons, the losses, the environment variable names (never values), and the cutover steps for a person to run.

Never run converted code against production, never copy a credential from an export, and never stop a StreamSets job or start a Dagster schedule: print the steps for the user instead.
