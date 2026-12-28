# RunMyJobs to Dagster migration (slim)

A skill that helps Claude migrate Redwood RunMyJobs (formerly SAP CPS / Redwood Cronacle) process definitions and chains to Dagster. It works one unit at a time: Claude reads the chain's XML from a CAR export as text, writes a short fact sheet (the spec), rewrites the chain as Dagster assets, components, schedules and sensors, and checks the result against ten acceptance checks before calling a unit done. Every call gets an explicit outcome, and every behaviour that changes is written down.

It scales from one chain to a whole export: `/migrate-runmyjobs <export>` inventories every object, asks for what exports usually leave out (submit frames, time windows, queue limits), plans waves, builds the shared pieces once, and hands units to parallel `runmyjobs-migrator` subagents. OS, script, SQL, SQLPLUS, mail and SAP calls map to ready-made components from Eric's component library (`shell_command_asset`, `sql_asset`, `email_send_asset`, `sap_job_trigger_asset`, ...); submit frames become `cron_schedule`s (with `calendar_condition` for last-day and business-day rules); preconditions become `run_window`s; queues become pools; RedwoodScript that drives other jobs becomes lineage, partitions and pools.

```yaml
# RunMyJobs: step "extract" (restart on Error x2), then step "load"     # Dagster: defs/nightly/defs.yaml
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: nightly__extract
  command: echo hi
  retry_policy_max_retries: 2
---
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: nightly__load
  command: echo load
  deps: [nightly__extract]
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: nightly_schedule_1
  cron_expression: "30 2 * * *"
  execution_timezone: UTC
  asset_keys: [nightly__extract, nightly__load]
```

This is the slim, markdown-only edition of the migration skill from Eric's component library. The full edition, with an export reader, a converter and test harnesses, lives in `skills/migrating-runmyjobs-to-dagster/` of the same repository.

## Install

In Claude Code:

```
/plugin install migrating-runmyjobs-to-dagster-slim --marketplace eric-thomas-dagster/dagster-community-components-cli
```

Or upload the `skills/migrating-runmyjobs-to-dagster-slim/` folder as a skill on claude.ai.

The skill checks every Dagster API against the `dagster-expert` skill, which ships in Dagster's own `dagster` plugin:

```
/plugin marketplace add dagster-io/skills
/plugin install dagster@dagster
```

## What it contains

- `skills/migrating-runmyjobs-to-dagster-slim/SKILL.md`: the workflow, hard rules and acceptance checks.
- `skills/migrating-runmyjobs-to-dagster-slim/references/mapping.md`: what each RunMyJobs construct becomes, with component names and fields.
- `skills/migrating-runmyjobs-to-dagster-slim/references/car-export.md`: reading a CAR export and job definition XML.
- `skills/migrating-runmyjobs-to-dagster-slim/references/scheduling.md`: submit frames, time windows and calendars.
- `skills/migrating-runmyjobs-to-dagster-slim/references/redwoodscript.md`: RedwoodScript patterns and the RunMyJobs API, call by call.
- `skills/migrating-runmyjobs-to-dagster-slim/references/examples.md`: three worked units with tested YAML and pytests.
- `skills/migrating-runmyjobs-to-dagster-slim/references/repo-migration.md`: migrating a whole export.
- `skills/migrating-runmyjobs-to-dagster-slim/references/edge-cases.md`: the rules the full edition's converter applies (mail, SAP, SQLPLUS, handlers, combined windows, events, partitions, locks, shared connections, the bridge), written out.
- `commands/migrate-runmyjobs.md`: the `/migrate-runmyjobs [path]` command.
- `agents/runmyjobs-migrator.md`: a subagent that migrates one unit and reports back.

## What it runs, sends and needs

The plugin ships only markdown (a skill, a slash command and a subagent definition): no scripts, hooks, MCP servers or binaries. Following the skill, Claude runs ordinary developer commands in your own project with your approval: `uvx create-dagster` and `uv add` (which download packages from PyPI), `dg check defs`, `dg list defs` and `pytest`. It reads RunMyJobs exports as text and never changes anything in RunMyJobs; if you point it at a RunMyJobs API, it uses read calls only. It needs no environment variables, API keys or credentials, writes secrets only as environment variable names, collects no data and sends nothing to any server. The skill forbids running converted code against production without your explicit approval of the exact target.

It works best in Claude Code or another agent with a shell; on claude.ai it can plan a migration and draft code, but cannot run the checks.

## What it will not do

- Guess a schedule, time window or queue limit the export does not contain: it asks, and records a finding.
- Evaluate RunMyJobs expressions or run RedwoodScript: it ports them or leaves a stub that fails loudly with `RMJ-CAVEAT`.
- Hold, disable, submit or delete anything in RunMyJobs, or start a production schedule: it prints the cutover steps for a person.

## Example prompts

- "Migrate the chain `NIGHTLY_SALES_LOAD` in `export/JobDefinition/` to Dagster."
- `/migrate-runmyjobs exports/finance.car`
- "Assess what it would take to move our RunMyJobs partition FINANCE to Dagster, and which chains to do first."
- "What does a step status handler with `MarkCompleted` become in Dagster?"

## License

MIT, see `LICENSE`.
