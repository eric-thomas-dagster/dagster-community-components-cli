---
description: Migrate an Airflow repository (or one DAG) to Dagster with the migrating-airflow-to-dagster-slim skill
argument-hint: "[path to dags/ folder or one DAG file]"
---

Migrate the Airflow code at `$ARGUMENTS` (if empty, ask for the path) to Dagster, following the `migrating-airflow-to-dagster-slim` skill. Read its SKILL.md first, then its `references/repo-migration.md` when the path is a folder.

1. **Preflight and inventory.** Do the skill's preflight, then inventory every DAG under the path: DAG ids, task counts by tier (MECH, JUDG, REDESIGN), Connection and Variable names (never values), pools, custom operators, factories, and the dataset map. Write `rewrite/migration-log.md` and `rewrite/dataset-map.md`.
2. **Plan.** Show the go/no-go outcome, the wave plan and the two or three pilot DAGs, and wait for the user's go-ahead before writing Dagster code.
3. **Shared pieces.** Scaffold the project if needed and build the shared resources (one per Connection), helpers and `.env.example`.
4. **Pilots, then waves.** For a single DAG, do the skill's workflow here. For several, give each DAG to an `airflow-dag-migrator` subagent (about five at a time), each told its DAG file, its `dag_id`, the shared resource keys it may use, and its own `tmp/<dag_id>/` scratch folder. Merge their reports, add any shared resources or dependencies they ask for, then run `dg check defs` and the whole test suite for the project.
5. **Log and report.** Update the migration log after each batch. End with the skill's report: accepted and deferred DAGs with reasons, losses, the secrets map (names only), and the cutover steps for a person to run.

Never run converted code against production, and never pause, start or delete anything in Airflow or Dagster production: print the commands for the user instead.
