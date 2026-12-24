# Control-M to Dagster migration (slim)

A skill that helps Claude migrate BMC Control-M (on-premise or Helix) folders and jobs to Dagster. It works one folder at a time: Claude reads the folder from an Automation API JSON or XML DEFTABLE export as text, writes a short fact sheet (the spec), rewrites the folder as Dagster assets, components, schedules, sensors and automation rules, and checks the result against ten acceptance checks before calling a folder done. Every job gets an explicit outcome, and every behaviour that changes is written down.

It scales from one folder to a whole estate: `/migrate-controlm <export>` inventories every object, resolves conditions across folders, asks for what exports usually leave out (calendars, the New Day time, resource maximums, global variables), plans waves, builds the shared pieces once, and hands folders to parallel `controlm-migrator` subagents. Command, script, file watcher, database, file transfer, Spark and SAP jobs map to ready-made components from Eric's component library (`shell_command_asset`, `wait_until_asset`, `sql_asset`, `object_store_copy_asset`, `spark_submit_asset`, `sap_job_trigger_asset`); When rules become `cron_schedule`s (with `calendar_condition` for last-day and business-day rules); conditions become dependencies and automation rules; resources become pools or a resource gate; On-Do actions become event automations; application plug-in jobs can stay in Control-M behind the `controlm_integration` bridge.

```yaml
# Control-M: FIN_EOD/LoadGL, %%$ODATE, RerunLimit 2 every 5 min, semaphore GLSlots    # Dagster: defs/fin_eod/defs.yaml
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: fin_eod__loadgl
  command: /data/fin/bin/load_gl.sh --date {ds_nodash} --prev {prev_ds_nodash}
  template_vars: true
  deps: [fin_eod__waitforglextract]
  pool: ctm_glslots
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 300
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: fin_eod_schedule_1
  cron_expression: "0 18 * * 1,2,3,4,5"
  execution_timezone: America/New_York
  asset_keys: [fin_eod__waitforglextract, fin_eod__loadgl]
```

This is the slim, markdown-only edition of the migration skill from Eric's component library. The full edition, with an export reader, a converter and acceptance gates, lives in `skills/migrating-controlm-to-dagster/` of the same repository.

## Install

In Claude Code:

```
/plugin install migrating-controlm-to-dagster-slim --marketplace eric-thomas-dagster/dagster-community-components-cli
```

Or upload the `skills/migrating-controlm-to-dagster-slim/` folder as a skill on claude.ai.

The skill checks every Dagster API against the `dagster-expert` skill, which ships in Dagster's own `dagster` plugin:

```
/plugin marketplace add dagster-io/skills
/plugin install dagster@dagster
```

## What it contains

- `skills/migrating-controlm-to-dagster-slim/SKILL.md`: the workflow, hard rules and acceptance checks.
- `skills/migrating-controlm-to-dagster-slim/references/mapping.md`: what each Control-M job type, condition, resource and On-Do action becomes, with component names and fields.
- `skills/migrating-controlm-to-dagster-slim/references/export-formats.md`: reading Automation API JSON, XML DEFTABLE and calendar exports.
- `skills/migrating-controlm-to-dagster-slim/references/scheduling.md`: When rules, calendars, cyclic jobs, time windows and time zones.
- `skills/migrating-controlm-to-dagster-slim/references/variables.md`: `%%` variables and ODATE.
- `skills/migrating-controlm-to-dagster-slim/references/examples.md`: two worked folders with tested YAML and pytests.
- `skills/migrating-controlm-to-dagster-slim/references/repo-migration.md`: migrating a whole estate.
- `commands/migrate-controlm.md`: the `/migrate-controlm [path]` command.
- `agents/controlm-migrator.md`: a subagent that migrates one folder and reports back.

## What it runs, sends and needs

The plugin ships only markdown (a skill, a slash command and a subagent definition): no scripts, hooks, MCP servers or binaries. Following the skill, Claude runs ordinary developer commands in your own project with your approval: `uvx create-dagster` and `uv add` (which download packages from PyPI), `dg check defs`, `dg list defs` and `pytest`. It reads Control-M exports as text and never changes anything in Control-M; if you point it at the Automation API, it uses read calls only. It needs no environment variables, API keys or credentials, writes secrets only as environment variable names, collects no data and sends nothing to any server. The skill forbids running converted code against production without your explicit approval of the exact target.

It works best in Claude Code or another agent with a shell; on claude.ai it can plan a migration and draft code, but cannot run the checks.

## What it will not do

- Guess a calendar, time zone, New Day time or resource maximum the export does not contain: it asks, and records a finding.
- Pretend ODATE, OR conditions or condition dates carry over: each difference is written in the folder's decision record.
- Translate variable functions with no Dagster counterpart (`%%$PREV`, `%%AVG_TIME`): the job becomes a stub that fails loudly with `CTM-CAVEAT`.
- Order, hold, rerun, delete or deploy anything in Control-M, or start a production schedule: it prints the cutover steps for a person.

## Example prompts

- "Migrate the folder `FIN_EOD` in `exports/finance.json` to Dagster."
- `/migrate-controlm exports/`
- "Assess what it would take to move our Control-M application FINANCE to Dagster, and which folders to do first."
- "What does an in-condition with `PreviousOrderDate` become in Dagster?"

## License

MIT, see `LICENSE`.
