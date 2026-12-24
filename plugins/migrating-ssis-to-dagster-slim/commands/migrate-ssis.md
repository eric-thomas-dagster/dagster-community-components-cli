---
description: Migrate an SSIS project (or one package) to Dagster with the migrating-ssis-to-dagster-slim skill
argument-hint: "[path to the SSDT project folder, .ispac, .dtproj, or one .dtsx]"
---

Migrate the SSIS code at `$ARGUMENTS` (if empty, ask for the path) to Dagster, following the `migrating-ssis-to-dagster-slim` skill. Read its SKILL.md first, then its `references/reading-dtsx.md`, and `references/repo-migration.md` when the path holds more than one package.

1. **Preflight and inventory.** Do the skill's preflight (ask for the SQL Agent job scripts and SSISDB environment scripts, which are not in the project), then inventory every package under the path: task and component counts by tier (MECH, JUDG, REDESIGN), connection managers and their authentication (property names, never values), parameters and environments, Script Tasks and Script Components, the Execute Package call graph and the table map. Write `rewrite/migration-log.md` and `rewrite/table-map.md`.
2. **Plan.** Show the go/no-go outcome, the wave plan and the two or three pilot packages, and wait for the user's go-ahead before writing Dagster code.
3. **Shared pieces.** Scaffold the project if needed and build the shared pieces: one environment variable or resource per connection manager, the task runner when any package needs it, external table specs and `.env.example` (names only).
4. **Pilots, then waves.** For a single package, do the skill's workflow here. For several, give each package to an `ssis-package-migrator` subagent (about five at a time), each told its `.dtsx`, the project folder, its SQL Agent schedule, the shared resources and environment variables it may use, and its own `tmp/<package>/` scratch folder. Migrate Execute Package children before their parents. Merge their reports, add any shared pieces or dependencies they ask for, then run `dg check defs` and the whole test suite for the project.
5. **Log and report.** Update the migration log after each batch. End with the skill's report: accepted and deferred packages with reasons, losses, the secrets map (names only), and the cutover steps for a person to run.

Never run converted code against production, and never disable, start or delete a SQL Agent job, deploy to or delete from SSISDB, or start anything in Dagster production: print the commands for the user instead.
