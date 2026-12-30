---
description: Migrate a dbt Cloud account (or one job) to dbt Core orchestrated by Dagster with the migrating-dbt-cloud-to-dagster-slim skill
argument-hint: "[export folder] [job id]"
---

Migrate the dbt Cloud jobs at `$ARGUMENTS`: an Admin API export, Terraform files or `dbt-jobs-as-code` YAML (the skill's `references/job-files.md` for the last two). If empty, look for such files in the repository, then ask for the folder, or print the export calls from the skill's `references/intake-and-cutover.md` for the user to run with their own token. The target is dbt Core orchestrated by Dagster, following the `migrating-dbt-cloud-to-dagster-slim` skill. Read its SKILL.md first, then `references/intake-and-cutover.md` when there is more than one job.

1. **Preflight and inventory.** Do the skill's preflight: the access URL, the projects in scope, the repositories checked out at the production branch. Inventory every project, environment and job: kind (deleted, ci, merge, scheduled, triggered, manual), primary environment, MECH / JUDG / NONE, upstream jobs of triggered jobs, credential and variable names (never values). Write `rewrite/inventory.md` and `rewrite/migration-log.md`.
2. **Plan.** Show what converts, what is deferred and why, the differences with no Dagster equivalent, and the questions the export cannot answer. Wait for the user's go-ahead before writing Dagster code.
3. **Project-level pieces.** Scaffold the Dagster project if needed, copy each dbt project, write `profiles.yml`, the `DbtCloudProjectComponent` subclass, each project's `dbt/defs.yaml`, the freshness checks and `.env.example`. Run `dg check defs`.
4. **Jobs.** For a single job, do the skill's workflow here. For several, upstream jobs first; give each job to a `dbt-cloud-job-migrator` subagent (about five at a time), each told its job id, the export folder, the project slug and dbt project folder, the Dagster names of converted upstream jobs, and its own `tmp/job_<id>/` scratch folder. Merge their reports, apply the shared changes they ask for, then run `dg check defs` and the whole test suite.
5. **Log and report.** Update the migration log after each batch. End with the skill's report: converted, deferred and skipped jobs with reasons, the lost differences, the secrets map (names only), and the cutover steps for a person to run.

Never run converted jobs against a warehouse without the user's explicit approval of that exact target, and never turn schedules or jobs on or off in dbt Cloud or Dagster production: print the steps for the user instead.
