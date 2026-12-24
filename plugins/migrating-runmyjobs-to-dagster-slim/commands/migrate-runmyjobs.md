---
description: Migrate a RunMyJobs export (or one chain) to Dagster with the migrating-runmyjobs-to-dagster-slim skill
argument-hint: "[path to a CAR export folder or zip, or one job definition XML]"
---

Migrate the RunMyJobs definitions at `$ARGUMENTS` (if empty, ask for the path) to Dagster, following the `migrating-runmyjobs-to-dagster-slim` skill. Read its SKILL.md first, then its `references/repo-migration.md` when the path is an export with more than one unit. A zip is unpacked into its own new, empty folder first.

1. **Preflight and inventory.** Do the skill's preflight, then inventory every object in the export: units (chains and standalone definitions) with call counts by class (MECH, JUDG, REDESIGN), definition types, built-ins, queues, events, tables, reports, connection and credential names (never values), and what is missing (submit frames, time windows, called definitions not in the export). Write `rewrite/migration-log.md` and `rewrite/estate.md`.
2. **Plan.** Show the go/no-go outcome, the wave plan, the two or three pilot units and the questions for the user (missing schedules, time zones, queue limits, holidays), and wait for the user's go-ahead before writing Dagster code.
3. **Shared pieces.** Scaffold the project if needed (`uvx create-dagster project <name> --uv-sync`, `uv add dagster-community-components`), and build the shared resources (SMTP, one per SAP system), the external event assets, `definitions.py` and `.env.example`.
4. **Pilots, then waves.** For a single unit, do the skill's workflow here. For several, give each unit to a `runmyjobs-migrator` subagent (about five at a time), each told its XML files, its `unit_id`, the shared resource keys, pools and event assets it may use, and its own `tmp/<unit_id>/` scratch folder. Merge their reports, add any shared pieces or dependencies they ask for, then run `dg check defs` and the whole test suite for the project.
5. **Log and report.** Update the migration log after each batch. End with the skill's report: accepted, bridged, retired and deferred units with reasons, losses, the secrets map (names only), pool limits to set, and the cutover steps for a person to run.

Never run converted code against production, and never hold, disable, submit, cancel or delete anything in RunMyJobs or start anything in Dagster production: print the steps for the user instead.
