# Azure Data Factory to Dagster migration (slim)

A skill that helps Claude migrate Azure Data Factory pipelines to Dagster, including Azure Synapse pipelines and Microsoft Fabric Data Factory pipelines, which share ADF's pipeline language. It works one pipeline at a time: Claude reads the exported JSON (the factory's git folder or an ARM template) as text, writes a short spec, rewrites the pipeline as Dagster assets, components, schedules and sensors, and checks the result against ten acceptance checks before calling a pipeline done. Every activity, linked service and trigger gets an explicit outcome, and every behaviour that changes is written down.

It keeps what makes ADF pipelines hard to port by hand: dependency conditions (`Succeeded`, `Failed`, `Skipped`, `Completed`) and ADF's rule for whether a pipeline failed, so a try-catch still succeeds and a do-if-else still fails; ForEach, Until, If Condition and Switch; ADF's expression language; schedule and tumbling-window triggers with Windows time zones. File copies map to the library's one general copy component, `object_store_copy_asset`, from Eric's component library (SQL-to-SQL copies to `sql_to_database_asset`, other pairs to SQL-to-file, REST and Dynamics components), as do stored procedures, Synapse notebooks, Databricks, SSIS packages, Fabric notebooks and Power BI refreshes.

```
ADF                                          Dagster
Copy (Binary, blob -> ADLS Gen2, wildcard    defs.yaml: ObjectStoreCopyAssetComponent
      *.csv, deleteFilesAfterCompletion)       source_url, dest_url, wildcard: "*.csv",
                                               after_transfer: delete
SqlServerStoredProcedure (dependsOn Copy,    defs.yaml: SqlAssetComponent
      Succeeded)                               sql: "EXEC ... @p = :p", deps: [...]
ScheduleTrigger, daily 02:30,                ScheduleDefinition("30 2 * * *",
      Eastern Standard Time                    execution_timezone="America/New_York", stopped)
```

This is the slim, markdown-only edition of the ADF migration skill from Eric's component library. The full edition, with a converter, an ADF semantics runtime and test harnesses, lives in `skills/migrating-adf-to-dagster/` of the same repository.

## Install

In Claude Code:

```
/plugin install migrating-adf-to-dagster-slim --marketplace eric-thomas-dagster/dagster-community-components-cli
```

Or upload the `skills/migrating-adf-to-dagster-slim/` folder as a skill on claude.ai.

The skill checks every Dagster API against the `dagster-expert` skill, which ships in Dagster's own `dagster` plugin:

```
/plugin marketplace add dagster-io/skills
/plugin install dagster@dagster
```

## What it contains

- `skills/migrating-adf-to-dagster-slim/SKILL.md`: the workflow, hard rules and acceptance checks.
- `skills/migrating-adf-to-dagster-slim/references/mapping.md`: what each activity, Copy pair, data flow, trigger and linked service becomes in Dagster.
- `skills/migrating-adf-to-dagster-slim/references/control-flow.md`: dependency conditions, the pipeline outcome rule, a small activity runner that keeps ADF's statuses, loops, Execute Pipeline, policies and expressions.
- `skills/migrating-adf-to-dagster-slim/references/examples.md`: worked pipelines with their rewrites and tested pytests.
- `skills/migrating-adf-to-dagster-slim/references/platforms.md`: Azure Synapse and Fabric Data Factory specifics.
- `skills/migrating-adf-to-dagster-slim/references/repo-migration.md`: migrating a whole factory.
- `skills/migrating-adf-to-dagster-slim/references/triggers.md`: exact schedule, tumbling-window and event-trigger conversion rules, and the Windows time-zone table.
- `skills/migrating-adf-to-dagster-slim/references/expressions.md`: activity output shapes, ADF's text and date formatting, and a small helper module.
- `skills/migrating-adf-to-dagster-slim/references/connections.md`: linked services to resources, credentials, Key Vault and REST / Web authentication.
- `commands/migrate-adf.md`: the `/migrate-adf [path]` command.
- `agents/adf-pipeline-migrator.md`: a subagent that migrates one pipeline and reports back.

## What it runs, sends and needs

The plugin ships only markdown (a skill, a slash command and a subagent definition): no scripts, hooks, MCP servers or binaries. Following the skill, Claude runs ordinary developer commands in your own project with your approval: `uvx create-dagster` and `uv add` (which download packages from PyPI), `dg check defs`, `dg list defs` and `pytest`. It reads the factory export as text and never calls Azure: no factory, workspace or subscription access is needed. It needs no environment variables, API keys or credentials, collects no data and sends nothing to any server.

## What it will not do

- Copy a secret from a linked service, key vault reference or connection string into any file: connections become environment variable names.
- Run converted code against a production database, storage account or workspace without your explicit approval of that exact target.
- Stop, start or delete triggers or pipelines in your factory, or start schedules in Dagster production: it prints the cutover commands for a person to run.
- Invent a component, field or Dagster API, or silently drop an activity: what it cannot convert becomes a loud `ADF-CAVEAT` stub and a deferred item.
- Run Mapping Data Flows on Spark: it rewrites their logic onto the `warehouse_pipeline` or `pandas_pipeline` / `polars_pipeline` components (SQL, pandas or polars ops), and refuses the transformations that have no component form.

It works best in Claude Code or another agent with a shell; on claude.ai it can plan a migration and draft code, but cannot run the checks.

## Example prompts

- "Migrate the pipeline in `pipeline/LoadSales.json` to Dagster."
- `/migrate-adf adf-repo/`
- "Assess what it would take to move our Synapse workspace in `synapse/` to Dagster, and which pipelines to do first."
- "What does an ADF activity with a `Failed` dependency become in Dagster, and does the pipeline still fail?"

## License

MIT, see `LICENSE`.
