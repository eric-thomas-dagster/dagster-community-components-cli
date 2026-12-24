---
description: Migrate SnapLogic pipelines (a folder of .slp exports, or one) to Dagster with the migrating-snaplogic-to-dagster-slim skill
argument-hint: "[path to a folder of .slp exports or one .slp file]"
---

Migrate the SnapLogic pipelines at `$ARGUMENTS` (if empty, ask for the path) to Dagster, following the `migrating-snaplogic-to-dagster-slim` skill. Read its SKILL.md first, then its `references/repo-migration.md` when the path is a folder.

1. **Intake and inventory.** Do the skill's intake (task list with schedules and invocation URLs, account names and kinds, expression libraries, sample inputs with SnapLogic's outputs), then inventory every export under the path: snap classes (MECH, JUDG, REDESIGN; classes with no mapping are findings), accounts by label and kind (never credentials), parameters, calls between pipelines, locations read and written. Write `rewrite/migration-log.md` and `rewrite/estate.md`.
2. **Plan.** Show the tier per pipeline (observe, bridge, rewrite), the go/no-go outcome, the wave plan and the pilot pipelines, and wait for the user's go-ahead before writing Dagster code.
3. **Shared pieces.** Scaffold the project if needed (`uvx create-dagster project <name> --uv-sync`, `uv add dagster-community-components`), write the `sl_ops` helper module with its tests, one resource per account, the external sources, any tier 1 / 2 `SnapLogicProjectComponent` tasks, and `.env.example` (names only).
4. **Pilots, then waves.** For a single pipeline, do the skill's workflow here. For several, give each pipeline (with its in-export children) to a `snaplogic-pipeline-migrator` subagent, about five at a time, each told its export, samples, task, the shared pieces it may use and its own `tmp/<pipeline>/` scratch folder. Merge their reports, add the shared pieces they ask for, then run `dg check defs` and the whole test suite for the project.
5. **Log and report.** Update the migration log after each batch. End with the skill's report: tier and outcome per pipeline, deferred and bridged lists with reasons, parity evidence, losses, the accounts map (names only), and the cutover steps for a person to run.

Never run converted code against production or call a real SnapLogic task without the user's approval of that exact target, and never pause, disable or delete anything in SnapLogic or start anything in Dagster production: print the steps for the user instead.
