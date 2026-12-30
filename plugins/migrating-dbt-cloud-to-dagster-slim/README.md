# dbt Cloud to Dagster migration (slim)

A skill that helps Claude move dbt Cloud jobs to dbt Core orchestrated by Dagster. The dbt project is not rewritten: dagster-dbt runs it, models, seeds and snapshots become assets, and tests become asset checks. What moves is everything dbt Cloud did around the project: each job's steps and selection, its flags and job-level environment variables, schedules and job-completion triggers, source freshness, run-operations, timeouts, and the deployment environments' connections (as `profiles.yml`).

It works one job at a time: Claude reads the jobs (the Admin API export, the account's Terraform, or `dbt-jobs-as-code` YAML), writes a short fact sheet per job, rebuilds it as an `asset_job` with dbt's own selection, a schedule or trigger, freshness checks and run-operation assets, and checks the result against ten acceptance checks before calling a job done. The key check compares the Dagster job's assets and checks with `dbt ls` of the dbt Cloud job's steps. dbt projects that read each other's models (dbt Mesh) keep doing so: their `ref`s are resolved with dbt-loom, and the assets are linked across projects. Every difference (CI jobs, deferral, the Semantic Layer, docs hosting, and others) is written down with a code.

```yaml
# dbt Cloud job 2002: dbt build --select tag:weekly+ --full-refresh, Sundays 03:00 UTC
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: dbt_cloud_weekly_full_refresh
  dbt_selection: {select: "tag:weekly+", project: jaffle_shop}
  tags:
    dbt_cloud/cli_args: "--full-refresh"          # applied to the run by a small DbtProjectComponent subclass
    dbt_cloud/env: "DBT_SOURCE_DATABASE=RAW_BACKFILL"
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: dbt_cloud_weekly_full_refresh_schedule
  existing_job_name: dbt_cloud_weekly_full_refresh
  cron_expression: "0 3 * * 0"
  execution_timezone: UTC
  default_status: STOPPED
```

It scales from one job to a whole account: `/migrate-dbt-cloud export/` inventories every project and job, builds the project-level pieces once, and hands jobs to parallel `dbt-cloud-job-migrator` subagents. Jobs, schedules, freshness and run-operations use components from Eric's component library; the official `DbtProjectComponent` runs dbt.

This is the slim, markdown-only edition of the migration skill from Eric's component library. The full edition, with a converter and test harnesses, lives in `skills/migrating-dbt-cloud-to-dagster/` of the same repository.

## Install

In Claude Code:

```
/plugin install migrating-dbt-cloud-to-dagster-slim --marketplace eric-thomas-dagster/dagster-community-components-cli
```

Or upload the `skills/migrating-dbt-cloud-to-dagster-slim/` folder as a skill on claude.ai.

The skill checks every Dagster API against the `dagster-expert` skill, which ships in Dagster's own `dagster` plugin:

```
/plugin marketplace add dagster-io/skills
/plugin install dagster@dagster
```

If you have the older `dagster-expert` plugin installed, uninstall it (`/plugin uninstall dagster-expert`): it is now a stub with no Dagster guidance, and with both installed the stub may load instead.

## What it contains

- `skills/migrating-dbt-cloud-to-dagster-slim/SKILL.md`: the workflow, hard rules and acceptance checks.
- `skills/migrating-dbt-cloud-to-dagster-slim/references/mapping.md`: export fields to Dagster and dbt Core: environments, connections and `profiles.yml`, environment variables, jobs, steps and flags.
- `skills/migrating-dbt-cloud-to-dagster-slim/references/job-files.md`: jobs defined in Terraform or `dbt-jobs-as-code` YAML.
- `skills/migrating-dbt-cloud-to-dagster-slim/references/project-layout.md`: every file to write, tested: the `DbtProjectComponent` subclass, job folders, the completion trigger (`event_automation`, with a hand-written sensor fallback for older library versions), freshness, optional production dbt state and docs site (`dbt_artifacts_store`, `dbt_docs_site`), the acceptance pytest, a CI template.
- `skills/migrating-dbt-cloud-to-dagster-slim/references/differences.md`: every difference code and what to write.
- `skills/migrating-dbt-cloud-to-dagster-slim/references/intake-and-cutover.md`: the Admin API export, customer questions, whole-account migration, cutover.
- `commands/migrate-dbt-cloud.md`: the `/migrate-dbt-cloud [export folder]` command.
- `agents/dbt-cloud-job-migrator.md`: a subagent that migrates one job and reports back.

## What it runs, sends and needs

The plugin ships only markdown (a skill, a slash command and a subagent definition): no scripts, hooks, MCP servers or binaries. Following the skill, Claude runs ordinary developer commands in your own project with your approval: `uvx create-dagster` and `uv add` (which download packages from PyPI), `dbt ls` and `dbt parse` on your dbt project, `dg check defs`, `dg list defs`, `dg launch` on a local DuckDB target, and `pytest`. It prints the dbt Cloud Admin API calls for you to run with your own read-only token; it never sees the token, needs no credentials, collects no data and sends nothing to any server. The skill forbids running converted jobs against a warehouse without your explicit approval of the exact target, and never turns anything on or off in dbt Cloud.

It works best in Claude Code or another agent with a shell; on claude.ai it can plan a migration and draft files, but cannot run the checks.

## Example prompts

- "Migrate dbt Cloud job 2001 to Dagster. The export is in `export/`, the dbt project in `jaffle-analytics/`."
- `/migrate-dbt-cloud export/`
- "What would it take to move our dbt Cloud account to dbt Core and Dagster? Which jobs have no equivalent?"
- "What does a dbt Cloud job-completion trigger on success or error become in Dagster?"

## License

MIT, see `LICENSE`.
