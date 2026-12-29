---
description: Migrate an Alteryx estate (or one workflow) to Dagster with the migrating-alteryx-to-dagster-slim skill
argument-hint: "[path to a workflows folder or one .yxmd / .yxwz / .yxzp file]"
---

Migrate the Alteryx workflows at `$ARGUMENTS` (if empty, ask for the path) to Dagster, following the `migrating-alteryx-to-dagster-slim` skill. Read its SKILL.md first, then its `references/repo-migration.md` when the path is a folder.

1. **Intake and inventory.** Do the skill's intake (macros, connection names, schedules, sample inputs with Alteryx's outputs), then inventory every workflow under the path: tools by class (MECH, JUDG, REDESIGN), macros and their callers (missing macros are findings), connections by alias or DSN name (never their strings), files read and written, schedules. Write `rewrite/migration-log.md` and `rewrite/file-map.md`.
2. **Plan.** Show the go/no-go outcome, the wave plan and the two or three pilot workflows, and wait for the user's go-ahead before writing Dagster code.
3. **Shared pieces.** Scaffold the project if needed (`uvx create-dagster project <name> --uv-sync`, `uv add "dagster-community-components>=0.10.314" pandas duckdb`), the connections, the `alteryx_ops` helper module with its tests when some workflow needs a function that has no SQL form, shared macro functions and `.env.example`.
4. **Pilots, then waves.** For a single workflow, do the skill's workflow here. For several, give each workflow to an `alteryx-workflow-migrator` subagent (about five at a time), each told its workflow file and macros, its samples, the shared pieces it may use, and its own `tmp/<workflow>/` scratch folder. Merge their reports, add any shared pieces they ask for, then run `dg check defs` and the whole test suite for the project.
5. **Log and report.** Update the migration log after each batch. End with the skill's report: accepted and deferred workflows with reasons, parity evidence, losses, the connections map (names only), and the cutover steps for a person to run.

Never run converted code against production, and never disable, start or delete anything in Alteryx Server or Dagster production: print the steps for the user instead.
