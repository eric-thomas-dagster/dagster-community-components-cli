# SSIS to Dagster migration (slim)

A skill that helps Claude migrate SQL Server Integration Services (SSIS) packages to Dagster. It works one package at a time: Claude reads the `.dtsx` (and the project's connection managers, parameters, SSISDB environment scripts and SQL Agent jobs) as text, writes a short spec, rewrites the package as Dagster assets, components and schedules, and checks the result against ten acceptance checks before calling a package done. Every task, data flow component, event handler and connection manager gets an explicit outcome, and every behaviour that changes is written down.

It keeps what makes SSIS packages hard to port by hand: precedence constraints (Success, Failure, Completion, with expressions and AND / OR), NotRun propagation, MaximumErrorCount (a failure a Failure path handles still fails the package), event handlers that bubble from task to package, loops and Execute Package, and the SSIS expression language with its NULL rules, casts and integer division. Execute SQL, table-to-table data flows, lookups, pivots, SCD wizard flows, File System, FTP, Send Mail and Execute Process tasks map to ready-made components from Eric's component library; everything else becomes plain Python or set-based SQL, and Script Tasks are ported from C# by hand.

```
SSIS                                          Dagster
Execute SQL "DELETE FROM StgCustomer"         defs.yaml: SQLToDatabaseAssetComponent
  -> Data Flow: OLE DB [Customer]               source_table: Customer, pre_copy_script: DELETE FROM StgCustomer
     -> OLE DB StgCustomer (fast load TABLOCK,  column_mapping: {CustomerID: CustomerKey}, mapped_only,
        CustomerID -> CustomerKey)              destination_options: {table_lock: true}
  -> Execute SQL "INSERT ... GO UPDATE ..."   defs.yaml: SqlAssetComponent, sql_statements (two batches), deps
```

This is the slim, markdown-only edition of the SSIS migration skill from Eric's component library. The full edition, with a converter, a package runtime and test harnesses, lives in `skills/migrating-ssis-to-dagster/` of the same repository.

## Install

In Claude Code:

```
/plugin install migrating-ssis-to-dagster-slim --marketplace eric-thomas-dagster/dagster-community-components-cli
```

Or upload the `skills/migrating-ssis-to-dagster-slim/` folder as a skill on claude.ai.

The skill checks every Dagster API against the `dagster-expert` skill, which ships in Dagster's own `dagster` plugin:

```
/plugin marketplace add dagster-io/skills
/plugin install dagster@dagster
```

## What it contains

- `skills/migrating-ssis-to-dagster-slim/SKILL.md`: the workflow, hard rules and acceptance checks.
- `skills/migrating-ssis-to-dagster-slim/references/mapping.md`: what each task, data flow shape, data flow component, connection manager, parameter and schedule becomes in Dagster.
- `skills/migrating-ssis-to-dagster-slim/references/control-flow.md`: precedence constraints, MaximumErrorCount and the package outcome, event handlers, a small task runner that keeps SSIS's statuses, containers, loops and Execute Package.
- `skills/migrating-ssis-to-dagster-slim/references/expressions.md`: SSIS expressions in Python.
- `skills/migrating-ssis-to-dagster-slim/references/behaviour-rules.md`: what hand-written task and data flow code must reproduce (result sets, file, FTP and mail tasks, each data flow component).
- `skills/migrating-ssis-to-dagster-slim/references/reading-dtsx.md`: where everything lives in a `.dtsx`, `.conmgr`, `Project.params`, `.ispac`, environment script and Agent job.
- `skills/migrating-ssis-to-dagster-slim/references/examples.md`: worked packages with their rewrites and tested pytests.
- `skills/migrating-ssis-to-dagster-slim/references/repo-migration.md`: migrating a whole SSIS estate.
- `commands/migrate-ssis.md`: the `/migrate-ssis [path]` command.
- `agents/ssis-package-migrator.md`: a subagent that migrates one package and reports back.

## What it runs, sends and needs

The plugin ships only markdown (a skill, a slash command and a subagent definition): no scripts, hooks, MCP servers or binaries. Following the skill, Claude runs ordinary developer commands in your own project with your approval: `uvx create-dagster` and `uv add` (which download packages from PyPI), `dg check defs`, `dg list defs` and `pytest`. It reads the SSIS project as text and never runs a package or connects to SQL Server or SSISDB. It needs no environment variables, API keys or credentials, collects no data and sends nothing to any server.

## What it will not do

- Copy a secret from a connection string, sensitive parameter or environment into any file: connections become environment variable names.
- Run converted code against a production server or share without your explicit approval of that exact target.
- Disable, start or delete SQL Agent jobs, deploy to or delete from SSISDB, or start schedules in Dagster production: it prints the cutover commands for a person to run.
- Invent a component, field or Dagster API, or silently drop a task: what it cannot convert becomes a loud `SSIS-CAVEAT` stub and a deferred item.
- Reproduce transactions, checkpoints, logging providers or SSIS's buffer engine: each is declared as a loss where a package uses it.

It works best in Claude Code or another agent with a shell; on claude.ai it can plan a migration and draft code, but cannot run the checks.

## Example prompts

- "Migrate the package `StgCustomers.dtsx` to Dagster."
- `/migrate-ssis SSISCookbook/`
- "Assess what it would take to move our SSIS catalog to Dagster, and which packages to do first."
- "A task has a Failure constraint to a Send Mail task. Does the package still fail in SSIS, and what does that become in Dagster?"

## License

MIT, see `LICENSE`.
