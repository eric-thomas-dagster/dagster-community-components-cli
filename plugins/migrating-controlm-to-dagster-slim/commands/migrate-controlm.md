---
description: Migrate a Control-M export (or one folder) to Dagster with the migrating-controlm-to-dagster-slim skill
argument-hint: "[path to an Automation API JSON file, an XML DEFTABLE export, or a folder of exports]"
---

Migrate the Control-M definitions at `$ARGUMENTS` (if empty, ask for the path) to Dagster, following the `migrating-controlm-to-dagster-slim` skill. Read its SKILL.md first, then its `references/repo-migration.md` when the export holds more than one folder. A zip is unpacked into its own new, empty folder first.

1. **Preflight and inventory.** Do the skill's preflight, then inventory every object in the export: folders with job counts by class (MECH, JUDG, REDESIGN), job types, conditions (adders and waiters across all folders, and the external ones), resources, calendars, cyclic jobs, On-Do actions, connection profile names (never values), and what is missing (calendars not in the files, global variables, resource maximums, the New Day time, the server's time zone). Write `rewrite/migration-log.md` and `rewrite/estate.md`.
2. **Plan.** Show the go/no-go outcome, the wave plan, the two or three pilot folders and the questions for the user, and wait for the user's go-ahead before writing Dagster code.
3. **Shared pieces.** Scaffold the project if needed (`uvx create-dagster project <name> --uv-sync`, `uv add dagster-community-components`), and build `definitions.py`, the external conditions and rules (`defs/ctm_conditions/`), the event automations (`defs/ctm_actions/`), the resource gate (`defs/ctm_resources/`), one SAP resource per profile and `.env.example`.
4. **Pilots, then waves.** For a single folder, do the skill's workflow here. For several, give each folder to a `controlm-migrator` subagent (about five at a time), each told its folder, its `folder_id`, the Defaults, the conditions table, the shared pools, gate, environment variable names and external condition assets it may use, and its own `tmp/<folder_id>/` scratch folder. Merge their reports, add the rules, automations and shared pieces they ask for, then run `dg check defs` and the whole test suite for the project.
5. **Log and report.** Update the migration log after each batch. End with the skill's report: accepted, bridged and deferred folders and jobs with reasons, losses, the secrets map (names only), pool and gate limits to set, and the cutover steps for a person to run.

Never run converted code against production, and never order, hold, free, rerun, delete or deploy anything in Control-M or start anything in Dagster production: print the steps for the user instead.
