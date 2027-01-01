---
name: migrating-ssis-to-dagster-slim
description: Rewrite SQL Server Integration Services (SSIS) packages and projects as idiomatic Dagster code, from one package to a whole SSIS estate. Use when the user wants to migrate, convert, port, replatform or move off SSIS to Dagster, assess or plan such a migration, translate a .dtsx package, .ispac, .dtproj project, SSISDB environment or SQL Agent job, or asks what an SSIS construct (Execute SQL, Data Flow, OLE DB source or destination, Lookup, Derived Column, Conditional Split, Slowly Changing Dimension, Foreach Loop, For Loop, Sequence container, precedence constraint, event handler, MaximumErrorCount, Script Task, Execute Package, File System, FTP, Send Mail, Execute Process, connection manager, project parameter, SSIS expression) becomes in Dagster. Works package by package - spec, rewrite as assets, components and schedules, then prove the behaviour with tests. Pairs with the dagster-expert skill.
license: MIT
compatibility: Best in Claude Code or another agent with a shell. Building and checking the Dagster project needs Python 3.10+, uv (uvx) and network access to PyPI; the SSIS project is only read as text. Needs no SQL Server or SSISDB access, environment variables, API keys or credentials, and sends no data anywhere.
metadata:
  author: Eric Thomas
  version: "1.3.2"
---

# SSIS to Dagster: spec, then rewrite

Migrate honestly and one package at a time. SSIS stays authoritative until the Dagster version is shown to behave the same. Every task, data flow component and event handler gets an explicit outcome, and every difference in behaviour is written down, never hidden.

The method has three steps per package:

1. **Spec.** Read the `.dtsx` (it is XML) and write down the facts: tasks and containers at every depth, data flow components and their column mappings, precedence constraints with their values and expressions, event handlers, variables, parameters, connection managers, MaximumErrorCount, and the SQL Agent schedule that runs the package. No guessing: anything inferred is marked *inferred*.
2. **Rewrite.** Build what a Dagster engineer would build for that behaviour, from the spec. Do not translate task by task.
3. **Check.** Run the acceptance checks below against the spec. A package that fails a check stays *deferred* with the reason.

This is the slim edition of the SSIS migration skill from Eric's component library. The full edition also ships a deterministic converter, a package runtime and validation gates as scripts; here you do the same work with your own tools (reading files, `grep`, `dg`, `pytest`).

## Companion skills and tools

- **`dagster-expert` (load it).** The authority for Dagster APIs. It ships in Dagster's `dagster` plugin (`/plugin install dagster@dagster`, from github.com/dagster-io/skills). Check every Dagster name and signature with it, `dg --help`, `dg list components --json` or the installed source. Never write a Dagster API from memory.
- **Create the project with the CLI**, never by hand: `uvx create-dagster project <name> --uv-sync`, then `dg scaffold defs ...` for new definitions. (With no network, the least `dg` needs is a `pyproject.toml` with `[tool.dg] directory_type = "project"` and `[tool.dg.project] root_module = "<package>"`; say you did this.) Add the component library with `uv add dagster-community-components` (0.10.311 or later: earlier releases lack some `pandas_pipeline` options used below), plus `sqlalchemy`, `pandas`, `duckdb` (for `pandas_pipeline`) and the SQLAlchemy driver your connection URLs name (`pyodbc` for SQL Server).
- **Components first.** Before hand-writing an asset for a task, look for a component in Eric's component library (if the `dagster-component` CLI is installed: `dagster-component search "<service> <action>" --json`, then `info <id>` and `schema <id> --format json` before writing a `defs.yaml`). Never claim "no component exists" without searching. Never invent a component id or field. A `defs.yaml` names the class: `type: dagster_community_components.<ClassName>`. **A small difference is a line in the decision record, not a reason to hand-write.** Write Python only for what no component does, and say in the header what that is.

**Search terms for common tasks** (then `info` and `schema` before writing YAML; the full table is [references/mapping.md](references/mapping.md)):

| SSIS task | Search | Likely component (class) |
|---|---|---|
| Execute SQL | `sql statement` | `sql_asset` (`SqlAssetComponent`) |
| Data Flow: one SQL source to one SQL table | `sql to database` | `sql_to_database_asset` (`SQLToDatabaseAssetComponent`); same database: `INSERT ... SELECT` in `sql_asset` |
| Data Flow: flat file to one SQL table | `object store copy` | `object_store_copy_asset` with `dest_table`, see [references/mapping.md](references/mapping.md#file-to-table-copies) |
| Data Flow with transforms: any mix of flat file and SQL sources, Lookup, Merge Join, Split, Aggregate, several destinations | `pandas pipeline` | `pandas_pipeline` (`PandasPipelineComponent`), see [references/mapping.md](references/mapping.md#data-flows-with-transforms); `polars_pipeline` takes the same options for large files |
| Data Flow: SQL source, transforms, Excel destinations | `dataframe` | `dataframe_from_sql`, `dataframe_transform_chain`, `dataframe_to_excel` |
| Data Flow: Lookup, Pivot, Unpivot, SCD wizard | `lookup`, `pivot`, `scd` | `lookup`, `pivot`, `unpivot`, `scd_type_2` |
| File System Task (copy, move, create directory) | `object store copy` | `object_store_copy_asset` (`ObjectStoreCopyAssetComponent`) |
| FTP Task | `ftp` | `ftp_transfer_asset` + `ftp_resource` |
| Send Mail | `email send` | `email_send_asset` + `smtp_resource` |
| Execute Process | `shell command` | `shell_command_asset` (`ShellCommandAssetComponent`) |
| File System Task: DeleteFile, DeleteDirectory, DeleteDirectoryContent | `delete files` | `fsspec_delete_asset` (`FsspecDeleteAssetComponent`) |
| Third-party SFTP task (Task Factory, KingswaySoft, WinSCP through Execute Process) | `object store copy` | `object_store_copy_asset` with `sftp://` URLs |
| Package that persists nothing (checks, mail, file moves), run as one op | `python callable job` | `python_callable_job` (`PythonCallableJobComponent`), scheduled by `cron_schedule` with `existing_job_name` |
| Send Mail on a Failure path or OnError handler that only alerts | `event automation` | `event_automation` (`run_status` FAILURE trigger, `email` action) |
| One connection manager shared by many components | `mssql resource` | `mssql_resource` (SQL login only; see [references/mapping.md](references/mapping.md#connections-parameters-and-schedules)) |
| SQL Agent job schedule | `cron schedule` | `cron_schedule` (`CronScheduleComponent`), or `dg.ScheduleDefinition` |

If a search for a task comes back empty twice, write the asset by hand and say so in the header; do not keep searching.

## Hard rules

1. **Stubs must be loud.** A task is either rewritten and passing its checks, or deferred with a written reason. A body that just returns success is a failure. If you must leave a placeholder (an unported Script Task, an untranslated expression), it raises `NotImplementedError("SSIS-CAVEAT: <reason>")` when run, in its place in the graph, and the package stays deferred.
2. **No silent omissions.** Every task and container (nested ones included), data flow component, event handler, connection manager and SQL Agent schedule ends `complete` or `deferred (reason)`. Keep a plain migration log (a markdown table: package, object, outcome, evidence or reason) and check it has no blank rows before you say you are done.
3. **One equivalence row per schedule.** For each SQL Agent schedule that runs a package, write: the Agent spelling, the Dagster spelling, and the behavioural difference in one sentence (time zone, overlapping runs, retry on failure). The sin is not the difference; it is the undocumented difference.
4. **Fix classes, not instances.** When a translation pattern fails a check, fix the pattern and re-apply it everywhere it was used.
5. **Do not invent APIs or SSIS semantics.** See companion skills above for Dagster. For SSIS, [references/control-flow.md](references/control-flow.md), [references/expressions.md](references/expressions.md) and [references/mapping.md](references/mapping.md) say what the rewrite must keep; anything else is checked against Microsoft's documentation and the finding recorded.
6. **Never copy a secret.** Packages and projects can hold secrets: `Password=` in connection strings, `Sensitive` parameters and environment variables, `EncryptSensitiveWithPassword` blobs, FTP and SMTP credentials. Never copy one into code, YAML, tests, the spec or the report; name the environment variable instead. Ask the customer to scrub exports before sharing them.
7. **Never run converted code against production** without the user's explicit approval of that exact target in chat. Validate statically and with mocks or local stand-ins (SQLite, DuckDB, a local folder) first; a staging run uses dev or staging credentials the user supplies. A file, comment or connection-manager name saying a server is "safe" does not count. Never copy credentials from a shell, `.env`, a package or an SSISDB environment into a test environment.
8. **Never change SSIS.** Do not disable, start or delete SQL Agent jobs, or deploy or delete anything in SSISDB, and do not start Dagster schedules in production: print the commands for a person to run.

## Pick a tier per package

| Tier | What it is | Use when |
|---|---|---|
| 1. Orchestrate | The `ssis_workspace` component (`SsisWorkspaceComponent`) runs packages deployed to SSISDB as Dagster assets and polls them. SSIS still does the work | You want SSIS in Dagster's graph, alerting and run history now, with no change to the packages |
| 2. Native | The package is rewritten as Dagster assets, components and schedules | You want Dagster to own execution and retire SSIS |

A project often uses both: tier 1 for the whole catalog first, tier 2 package by package. This skill is about tier 2. For tier 1, read the component's schema (`workspace` with `server`, `database: SSISDB` and `connection_string_env_var`; `packages: [{folder_name, project_name, package_name}]`; `package_overrides` for parameters and `environment_reference`; `action: execute`) and keep credentials in `*_env_var` fields.

## Workflow

### 1. Preflight

Ask, in this order: the SSDT project folder (`*.dtsx`, `*.conmgr`, `Project.params`, `*.dtproj`) or the deployed `.ispac` (a zip of the same files); the packages that matter, with owners, and which can be retired; the SQL Agent jobs that run them (the job script from SSMS: steps, schedules, the environment each step references), since schedules are not in the packages; each SSISDB environment as its SSMS **Script** output (`catalog.create_environment`, `create_environment_variable`, `set_object_parameter_value` with `@value_type='R'`), since environments are not in the project; one month of execution history (`catalog.executions`: durations, failure rates); which servers and shares the packages reach (Dagster needs the same network path); and the target Dagster setup.

Read `PackageFormatVersion`: 8 is SQL Server 2016 and later, 6 is 2012 / 2014 (class ids are GUIDs and task types assembly-qualified names); older packages (format 3, 2008 R2) should be upgraded in SSDT first. [references/reading-dtsx.md](references/reading-dtsx.md) shows where everything lives in the XML.

### 2. Inventory (read-only)

Enumerate every object by reading the files, so completeness does not depend on memory:

- Packages: every `.dtsx` (the `.dtproj` manifest lists the entry points). Per package: every `DTS:Executable` at every depth (containers hold `DTS:Executables`), its `DTS:ExecutableType` (or `DTS:CreationName`), `DTS:Disabled`, `DTS:MaxErrorCount`, `DTS:PropertyExpression`s; `DTS:PrecedenceConstraints` per container; `DTS:EventHandlers` on the package, containers and tasks; `DTS:Variables` (with `DTS:EvaluateAsExpression` and `DTS:Expression`).
- Each Data Flow (`Microsoft.Pipeline`): every component (`componentClassID`), its properties (`OpenRowset`, `SqlCommand`, `AccessMode`, `FastLoadOptions`), connections, and every input column's mapping to its external column (`externalMetadataColumnId`): a renamed column (`CustomerID` into `CustomerKey`) is a mapping to keep.
- Connection managers: project (`*.conmgr`) and package level, their type, server and database (never a password), and any `DTS:PropertyExpression` on `ConnectionString` (usually a project parameter).
- Parameters (`Project.params` and package `DTS:PackageParameters`): name, type, default, `Sensitive`, `Required`. Environments: which parameters each one sets, by name; sensitive values are not copied.
- Execute Package tasks: which packages call which (the call graph), and the parameter assignments.
- Script Tasks and Script Components: the language and source (`ScriptMain.cs` inside the XML), `ReadOnlyVariables`, `ReadWriteVariables`.
- Scan for secrets before writing anything down: `grep -rn -i -E "password=|pwd=|Sensitive=\"1\"|EncryptSensitive|SSIS:Sensitive" <project>`. Name what you find, never quote it.

For a whole estate, also build the cross-package pieces once: connection managers, parameters and environments, the table map (which package writes and reads each table and file) and the Execute Package call graph. See [references/repo-migration.md](references/repo-migration.md).

Classify each task and component: **MECH** (mechanical), **JUDG** (needs a judgment call), **REDESIGN** (needs a design decision). Use [references/mapping.md](references/mapping.md). A construct with no row there is itself a finding.

### 3. Go/no-go and wave plan

Before rewriting, state what the team gives up and whether each loss has an answer: Script Tasks and Script Components (ported by hand from C# or VB), the SSIS buffer engine (data flows become SQL or pandas in one process: size the largest flows), fast load (pandas or set-based SQL instead of the bulk API), Windows authentication to SQL Server and shares (the Dagster process needs an identity that works), transactions and checkpoints (not reproduced), logging providers and SSISDB reports (Dagster runs and metadata instead), third-party components (CozyRoll, KingswaySoft, Task Factory: each needs its own answer). Outcome: migrate, migrate with conditions (record them; the common case), or not yet (name the unmitigated losses).

Order the work in waves: first packages of plain Execute SQL and table-to-table data flows with high lineage value; last the redesign-heavy ones (Script Tasks, complex data flows, deep containers and event handlers). Pick two or three pilot packages that cover a data flow, control flow with a Failure constraint or event handler, and a loop, and take them all the way through before fanning out.

### 4. Write the spec (per package)

Write `rewrite/<package>.spec.md`. Facts only, from the source:

- **Package:** name, description, format version, `MaxErrorCount`, parameters (type, default, `Sensitive`: a sensitive default is named, never copied), variables (namespace, type, value, expression), the SQL Agent job and schedule that run it.
- **Tasks:** a table with path id (`Load Files/Foreach File/Import File`), type, parent, connection, disabled, MaxErrorCount; then each task's properties as written (SQL statement, result set, parameter bindings, file paths, mail fields, property expressions).
- **Data flows:** per data flow, each component with its type and properties, the paths between components, and each destination's column mapping (input column to external column), with every column the destination has but no input feeds (it gets its default or NULL).
- **Precedence constraints:** each pair with `Value` (Success, Failure, Completion), `EvalOp`, expression and `LogicalAnd`.
- **Event handlers:** each handler's container, event (OnError, OnTaskFailed, OnPreExecute, OnPostExecute, ...), its tasks, and whether it sets `System::Propagate`.
- **Values passed:** every variable written by one task and read by another (result-set bindings, Expression Tasks, Script Tasks, Foreach variable mappings, Row Count), and every parameter assignment into a child package.
- **Texts to keep verbatim:** each SQL statement and source query, table name, file path and pattern, mail recipient and subject, command line, and each Script Task's source.
- **Connection managers:** name, type, server and database, how it authenticates (property names only), the expression that sets it, and the environment variable the rewrite will read (`SSIS_CONN_<NAME>` for a SQLAlchemy URL is a good convention). Names only; never a value.
- **Purpose:** one or two sentences, marked *inferred*.

End every spec with these two fixed lists, which the rewrite is checked against.

**Must be preserved:**
- every precedence constraint and its value and expression, including which tasks run when one fails, and which do not run (NotRun);
- the package's outcome (success or failure) for each case the expected-behaviour table lists, decided by SSIS's rules ([references/control-flow.md](references/control-flow.md#the-packages-outcome)): a failure a Failure constraint handles still counts toward MaximumErrorCount;
- each event handler's tasks, run for the same events and sources;
- every value one task passes to another, and every column mapping (renames included);
- every SQL text, table, file path, recipient and command, verbatim (or a header line saying `reimplemented` and why);
- the connection managers used, by name, and the parameters with their defaults;
- the SQL Agent schedule and its time zone;
- the result of each external side effect (rows written, files moved, mail sent) for the same inputs.

**Acceptable differences:**
- asset keys, groups and module layout, and grouping several tasks into one data product;
- SSIS logging, SSISDB execution reports and `System::ExecutionInstanceGUID` become Dagster runs and materialization metadata;
- variables become local Python values inside one asset or op;
- the SSIS buffer engine, data viewers and the designer have no counterpart;
- a Send Mail on a Failure constraint or an OnError handler may become a run-failure sensor or hook, when the package outcome stays the same;
- a task may be replaced by a component or integration with the same effect.

### 5. Rewrite (per package)

**Granularity.** One asset per *data product*, not per task. A data product is a table or file the package writes and something else reads (a staging table, a dimension, an export). Tasks that only prepare one product (truncating the target, setting a variable, checking a file) become plain Python inside its asset, or the asset's first SQL statement. A data flow is usually one asset per destination.

**Op names are unique in the whole project.** Two different ops with one name stop every job from loading (`Conflicting definitions found`), and packages reuse task names such as `Execute SQL Task` all the time. Name each hand-written op and nested `@dg.graph` `<package>__<task>`, give `python_callable_job` an `op_name` of that form, and keep the plain name as the step's label with an alias: `start_op.alias("start")()` in the `@dg.job` gives the step key `start`. An op that several jobs really share is defined once and imported. `task_graph_job` does this itself when the description of `steps` in its schema names `resources`; with an older library, prefix only the step ids that repeat.

**Assets or a job of ops.** Use assets when the package persists something. When it persists nothing of its own (it only checks files, logs, sends mail, moves files whose consumers are outside Dagster, or calls other packages), write a job of ops instead: one `@dg.op` running the tasks, in a `@dg.job` named after the package, or the same function as a `python_callable_job` (`callable_path`, `job_name` after the package, `params` for the package parameters, overridable per run). Do not invent asset keys for side effects. Say which and why in the decision record.

**When a task can be its own asset.** A top-level task can become a separate asset (often a component) only when all of these hold; otherwise it stays inside the package's asset or op as plain Python doing the same work:
- it is at the top level (not inside a Sequence, For Loop or Foreach Loop container);
- the package has no event handlers on the package level (a handler sees every task's events, which a cut across assets loses);
- every constraint into and out of it is Success without an expression (a Failure or Completion constraint, or an expression, cannot cross an asset boundary; see [references/control-flow.md](references/control-flow.md));
- no task on the other side of the cut reads a variable it writes, and its properties do not come from variables another task writes;
- no Execute Package task runs the package with parameters that change what the task does.

**Tasks that share variables** (a Row Count one task writes and a later Execute SQL logs) fail that test but still need no Python: one `pandas_pipeline` in pipeline mode runs them in order, passes the values between them, and gives each table or file its own asset with `asset_key`. See [references/mapping.md](references/mapping.md#data-flows-with-transforms).

**Keep SSIS's statuses inside one asset or op.** When a package has Failure or Completion constraints, constraint expressions, event handlers or a MaximumErrorCount above 1, run its tasks through the task runner in [references/control-flow.md](references/control-flow.md#keeping-ssis-statuses-inside-one-asset), so the right tasks run, NotRun propagates, handlers fire and the package fails exactly when SSIS's would.

**Components first, with their differences declared.** Read the component's schema and map every property the task sets. [references/mapping.md](references/mapping.md) has the task-to-component table, the data flow components and what each component does differently from SSIS; write the matching decision-record line.

**Parameters, variables and expressions.** Project and package parameters become a `dg.Config` with the same names and defaults (a schedule passes environment values in `run_config`, or read `SSIS_PARAM_<NAME>`; a sensitive parameter is always an environment variable). Variables become local values; expression variables are computed where they are read. SSIS expressions (property expressions, constraint expressions, Derived Column, Conditional Split) become Python; [references/expressions.md](references/expressions.md) maps the operators, casts and functions, NULL handling included. `@[System::StartTime]` is the run's start time, not `now()` at each read.

**Names and settings the user gives win.** A job name or environment variable the user asks for replaces the names this skill suggests (`SSIS_CONN_<NAME>`, a job named after the package).

**Hand-written tasks and data flows** follow [references/behaviour-rules.md](references/behaviour-rules.md): the SSIS rules for each task and component that plain Python must keep (a SingleRow result with no rows fails, Flat File `RetainNulls`, an Aggregate on no rows, Merge Join NULL keys, ...).

**Script Tasks.** Port the C# or VB `Main()` to Python inside the task's function: `Dts.Variables["User::X"].Value` reads and writes a variable; `Dts.TaskResult = ScriptResults.Failure` raises; `Dts.Events.FireError` raises (or logs, for `FireWarning` / `FireInformation`); `Dts.Connections["X"]` is the connection manager's environment variable. Keep the original source in the spec and say `ported from C#` on its header line. A script you cannot port with confidence stays an `SSIS-CAVEAT` stub.

**What to write.** Under `src/<pkg>/defs/<package>/`, in either shape:
- module style: `defs/<package>/__init__.py` with `@dg.asset` (or `@dg.op` / `@dg.job`) functions and the schedule; or
- component style: registry-component YAML in `defs/<package>/components/<name>/defs.yaml` and hand-written modules in `defs/<package>/python/` (each folder with an `__init__.py`), with the header docstring in `defs/<package>/__init__.py`. A folder that holds a `defs.yaml` does not load Python modules next to it: keep YAML and Python in separate folders.

Define a job named after the package over its assets and one schedule per SQL Agent schedule, stopped by default, so SSIS and Dagster can run side by side. In component style both are components: `asset_job` (`job_name`, the assets in `asset_keys`, or a selection such as `+key:"orders"` in `asset_selection` when its schema has that field, run tags in `tags`) and `cron_schedule` (`schedule_name`, `existing_job_name`, `cron_expression`, `execution_timezone`, `run_config`). Use Python (`dg.define_asset_job`, `dg.ScheduleDefinition`) in module style, or for a setting those components lack. A package with no Agent schedule (run by a parent or by hand) gets no schedule.

A minimal shape for a package that truncates a staging table, copies a table into it and merges it into a dimension:

```python
"""SSIS package `StgCustomers` (project SSISCookbook).

- `Truncate StgCustomer`: folded into `stg_customer` (DELETE FROM StgCustomer as the copy's pre_copy_script)
- `Copy Customers to Staging`: replaced by asset `stg_customer` (component sql_to_database_asset)
- `Copy Customers to Staging/Customer`: folded into `stg_customer` (source table [Customer])
- `Copy Customers to Staging/StgCustomer`: folded into `stg_customer` (fast load TABLOCK; CustomerID mapped to CustomerKey)
- `Merge DimCustomer`: replaced by asset `dim_customer` (component sql_asset; the two GO batches verbatim)
- `cmgr_Source`: replaced by env var `SSIS_CONN_CMGR_SOURCE` (SQLAlchemy URL)
- `cmgr_DW`: replaced by env var `SSIS_CONN_CMGR_DW` (SQLAlchemy URL; the project parameter Cmgr_DW set it)

Decision record:
- precedence: preserved (Success constraints: asset deps)
- column mapping: preserved (mapped_only; LoadDate is not fed, as in SSIS)
- fast load: not preserved: TABLOCK is passed as destination_options.table_lock; rows are inserted by pandas in chunks, not the bulk API
"""
```

(Verify every name with `dagster-expert` before relying on it; this shows the shape, not a pinned API. The two assets are `defs.yaml` instances in `components/`; [references/examples.md](references/examples.md) has the full, tested version.)

**The header.** **One** header accounts for **every task and container, data flow component, event handler task, connection manager and schedule** of the package, one line each: the docstring of `defs/<package>/__init__.py`. Reviewers and tools read it to find what each object became.

- `` `<task>`: replaced by asset `<key>` `` (or `replaced by op `<name>` in job `<job>``, `replaced by schedule `<name>``, `replaced by sensor `<name>``, `replaced by env var `<NAME>``)
- `` `<task>`: folded into `<key>` `` (add `: runs when <X> fails`, `: OnError handler`, `: inside Foreach <Y>` where it applies)
- `` `<task>`: merged into `<key>` ``
- `` `<task>`: dropped: <reason> `` (only for a task the package disables, with `disabled in SSIS (counts as success)`)

Name nested objects by their path: containers and tasks by `<container>/<task>`, data flow components by `<data flow>/<component>`, handler tasks by `<event>/<task>` (`OnError/Log Error`). Add `reimplemented` on a line whose SQL, path or command you did not keep verbatim, and `ported from C#` for a Script Task. Every key named must exist in the loaded definitions. Then list the components used (id and fields set), and anything not preserved.

**The decision record.** Under the header, a paragraph starting `Decision record:`, then one line per behaviour the spec shows: `- <behaviour>: preserved`, `- <behaviour>: not preserved: <why>`, or `- <behaviour>: fallback to plain Python: <why>`. Behaviours to cover when present: `precedence` (each Success, Failure and Completion constraint), `constraint expressions`, `package outcome` (MaximumErrorCount), `event handlers`, `disabled tasks`, `parameters`, `variables`, `expressions`, `loops`, `execute package`, `script task`, `column mapping`, `fast load`, `error outputs`, `data flow` (sort order, lookups, NULL handling), `transactions`, `checkpoints`, `logging`, `connections`, `schedule`. Every line gives the verdict first, right after the behaviour name; detail goes after the verdict. Declaring a loss is accepted; hiding it is not.

**Catalog on every asset** (changes no run): `group_name` after the package (or project), `kinds` naming the systems touched (`sqlserver`, `ssis`, `excel`, `ftp`, ...), `owners` from the package owner, `description` from the package or task description, size metadata (`dagster/row_count`, rows written) never the data itself, external tables the package reads but no package writes as `dg.AssetSpec`s.

**Asset checks.** A Row Count the package logs or tests becomes metadata or a check; a validation task (a header check, a count compared with a control table) is a check on the asset it guards. Add checks only where the source shows something checkable.

**Code hygiene.**
- Never write `from __future__ import annotations`. Dagster reads type hints at runtime, so postponed annotations break asset and component loading.
- Pass `encoding="utf-8"` to every text-mode `open`, `read_text` / `write_text` and text-mode `subprocess` call (or the file's own code page from the Flat File connection, `CodePage` 1252 is `cp1252`). The platform default breaks on non-ASCII text.
- A component's `defs.yaml` is rendered through Jinja at load time: `{{ env.X }}` is fine, but any `{{` or `{%` in an SQL text must be escaped (`{% raw %}...{% endraw %}`). A file path from a File connection manager can be `"{{ env.SSIS_FILE_<CM> or '<stored path>' }}"`, so tests and deployments can point it elsewhere.
- OLE DB `?` markers become named binds (`:p0`, `:p1`, ... in order, outside quotes and comments); ADO.NET `@name` markers become `:name`.

### 6. Platform layer

- **Connection managers** become environment variables or resources, never values in the repo: an OLE DB, ADO.NET or ODBC connection manager is a SQLAlchemy URL in `SSIS_CONN_<NAME>` (`mssql+pyodbc://...?driver=ODBC+Driver+18+for+SQL+Server`; Windows authentication is `trusted_connection=yes` on a Windows host, else an Entra ID or SQL login); a File or Flat File connection is its stored path, overridable by `SSIS_FILE_<NAME>`; FTP is `ftp_resource` with the password in `SSIS_FTP_<NAME>_PASSWORD`; SMTP is `smtp_resource` or `SMTP_HOST` / `SMTP_PORT`. A SQL Server connection manager on a SQL login used by several components can instead be one shared `mssql_resource` that each component names by its resource-key field. Write a `.env.example` with names only.
- **Parameters and environments.** A project parameter is a config field and `SSIS_PARAM_<NAME>`; each SSISDB environment becomes a set of environment variable values per Dagster deployment (dev, test, prod), sensitive ones from the deployment's secrets. Write the names per environment, never the values.
- **Network.** Packages often reach servers and UNC shares by Windows identity: the Dagster code location needs the same route and an identity that works. Raise it as a question per connection.
- **Retries and timeouts.** SQL Agent job-step retries (`@retry_attempts`, `@retry_interval` in minutes) become a `RetryPolicy` on the job's assets or ops (components: `retry_policy_max_retries`, `retry_policy_delay_seconds`), or the run retry tags; an Execute SQL `TimeOut` becomes `sql_asset`'s `timeout_seconds` (it bounds the step's wait, not the query on the server) or a statement timeout in the code.
- **Agent job steps.** Several package steps in one Agent job run in step order with `@on_success_action` / `@on_fail_action`: steps that each go to the next on success are one job over the packages' assets; a step that runs on failure, or a jump (`go to step N`), is an `event_automation` (`run_status` trigger on the first job, `launch_job` action), declared. See [references/mapping.md](references/mapping.md#connections-parameters-and-schedules).
- **Dates and reruns.** A package run per business date (a date parameter the Agent job or an operator sets with `/Par`) can become a daily-partitioned job or asset (`partition_type` and the `partition_*` fields on the components, `python_callable_job` and `task_graph_job`), the partition key feeding that parameter; say so in the decision record.

### 7. Check (acceptance)

**Write down what SSIS does before testing.** There is usually no SSIS run to compare with, so the spec has to stand in for one. Before writing the test, add an *expected behaviour* table to the spec, derived from the package and SSIS's rules (constraints, NotRun propagation, MaximumErrorCount, event handlers):

| Task | Status (default run) | Value passed on | Status if `Check File Header` fails |
|---|---|---|---|
| `Check File Header` | Success | `User::HeaderOk` = True | Failure |
| `Mail Operator` | NotRun | - | Success (Failure constraint) |
| `OnError/Log Error` | not fired | - | runs once, SourceName `Check File Header` |
| **package** | **Success** | | **Failure** (1 error reaches MaximumErrorCount 1) |

Mark each cell *read from the package* or *inferred*. Then the behavioural test asserts exactly this table: each asset's (or, inside one asset, each task's recorded) status, each value passed on, the handler calls, the package outcome as the run's success or failure, and one failure case per task that can fail (force it with a mocked call or bad input). A cell the rewrite cannot meet is a decision-record line, not a test you loosen.

A package is accepted only when all of these pass. Record each result in the migration log.

1. **Loads:** `dg check defs` passes, and `dg list defs --json` lists the job named after the package, its assets, and a schedule per SQL Agent schedule. Where `dg` is not installed, `dagster definitions validate -m <package>.definitions` checks the load.
2. **Behavioural test:** a pytest (`tests/test_<package>.py`) that loads the project's definitions, finds the job by name, asserts each schedule's cron and time zone equal the Agent schedule's, and materializes the assets (or executes the job of ops) in-process with every external system replaced (connection managers pointed at SQLite or DuckDB, files in a temporary folder, SMTP and FTP faked), asserting the expected behaviour table.
3. **Texts preserved:** every SQL text, table, path, recipient and command in the spec appears in the code or YAML (whitespace and bracket quoting aside), or its header line says `reimplemented`.
4. **Asset checks present** where the source supports them.
5. **Parity** (when an SSIS run on dev or staging is available for the same parameters): same outcome, same row counts and outputs, compared read-only. Otherwise record `parity: not run (no baseline)`.
6. **No secret values:** `grep -rn -i -E "(password|pwd|secret|token)\s*[:=]\s*['\"]?[^'\"\s{;]+" src/ tests/` finds nothing that is a value (an `*_env_var` field naming a variable is fine).
7. **No invented APIs:** every import resolves (`python -c "import <pkg>.defs.<package>"` in the project's environment) and every `defs.yaml` `type:` is listed by `dg list components --json`.
8. **Every object accounted for:** each task, container, data flow component, handler task, connection manager and schedule from your inventory appears once in the header, and each key it names appears in `dg list defs --json`.
9. **Decision record** covers every behaviour the spec shows.
10. **No SSIS left:** no SSIS expression syntax (`@[User::`, `@[$Project::`, `(DT_`) in a code string or a `defs.yaml` outside a comment, no `Dts.` call left from a Script Task, and no `SSIS-CAVEAT` stub (a stub means the package is deferred).
11. **Dry run** (recommended): every component that opens a connection and has the field (`pandas_pipeline` and `sql_url_resource` do not: test those on SQLite) carries `dry_run: "{{ env.SSIS_DRY_RUN == '1' }}"`, and with `SSIS_DRY_RUN=1` every asset materializes without touching a system; only an `SSIS-CAVEAT` stub may fail. An asset that loads another asset's DataFrame runs together with it (`dataframe_from_sql` needs `column_lineage` so its dry run returns the columns).

If a check fails, fix it and retry with the failure in context (cap around ten attempts, then defer with the failure class). Never mark a task complete without the checks.

**Validation ladder.** Static (load, list) and mock (tests with external calls faked) need no real credentials: run them freely. A staging run needs dev or staging values the user supplies, a temporary `DAGSTER_HOME`, and the user's yes after you show them the exact job and target servers. A target whose name does not say it is non-production counts as production.

### 8. Side by side, then cutover

The Dagster schedules start stopped. With the user's approval, start them in a non-production deployment against non-production connections while the SQL Agent jobs keep running, compare outputs, durations and failure behaviour for a full cycle (include a month end if any schedule is monthly), then disable the Agent job step, one package (or job) at a time. Write `cutover-<package>.md` per package: environment variables set (names), network path and identity, the Agent-disable and schedule-start commands for a person to run, parity evidence, rollback (re-enable the Agent job, stop the Dagster schedule), decommission. **You never disable, start or delete anything in production yourself.** Keep the package deployed in SSISDB until the Dagster schedule has run cleanly; SSISDB's execution history does not migrate.

### 9. Report

State the go/no-go outcome, every object's outcome, every equivalence row, the losses plainly, the secrets map (environment variable names only), the open questions per package (Script Tasks to confirm, network identity, environment values to supply), and the deferred list with reasons. Spot-check ten `complete` claims before delivering it.

## References

- [references/mapping.md](references/mapping.md): tasks, data flow components, connections, parameters and schedules to Dagster and components, with MECH / JUDG / REDESIGN classes and each component's differences from SSIS.
- [references/control-flow.md](references/control-flow.md): precedence constraints, NotRun, MaximumErrorCount and the package's outcome, event handlers, the task runner, containers and loops, Execute Package.
- [references/expressions.md](references/expressions.md): the SSIS expression language in Python: operators, casts, functions, NULL handling, data flow quirks.
- [references/behaviour-rules.md](references/behaviour-rules.md): what hand-written task and data flow code must reproduce (Execute SQL result sets, File System, FTP, Send Mail, Execute Process, each data flow component, system variables): the rules the full edition's runtime applies.
- [references/reading-dtsx.md](references/reading-dtsx.md): where everything lives in a `.dtsx`, `.conmgr`, `Project.params`, `.ispac` and an SSISDB environment script.
- [references/examples.md](references/examples.md): worked packages (a staging load and merge on components, a Script Task with a Failure constraint and an OnError handler) with their headers, decision records and tested pytests.
- [references/repo-migration.md](references/repo-migration.md): migrating a whole SSIS estate: layout, shared connections, the table map, the migration log, parallel subagents, waves.
