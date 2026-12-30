# SSIS to Dagster: what becomes what

Each row says what the converter emits and what differs from SSIS. MIGRATION.md repeats the relevant rows per task. "Component" means a `dagster-community-components` class (pinned `>=0.10.328`); "runtime" means a function in the generated project's `runtime.py`.

## Inputs

| Input | Read as |
|---|---|
| Project folder (SSDT): `*.dtsx`, `*.conmgr`, `Project.params`, `*.dtproj` | One project; the manifest in the `.dtproj` gives entry points |
| `.dtproj` path | Its folder |
| `.ispac` | A zip of the same files plus `@Project.manifest` |
| A single `.dtsx` | A project with one package |
| `*.sql` with `catalog.create_environment` / `create_environment_variable` / `set_object_parameter_value` (`@value_type='R'`) | SSISDB environments and their parameter references; sensitive values are dropped |
| `PackageFormatVersion` 6 (SQL Server 2012, GUID class ids, assembly-qualified task names) and 8 (2016+) | Both; older formats are reported, not read |

Secrets are never copied: passwords in connection strings, `Sensitive` / `Encrypted` properties, and sensitive parameters and environment variables are dropped when the project is read. Their names appear in MIGRATION.md, and `.env.example` lists the variables to set.

## Packages and the split

Every package becomes `defs/<package>/package.py` with a `run_package_<package>()` function and an `@dg.asset` that runs the whole control flow (group `ssis`, kind `ssis`). Project and package parameters become the asset's `Config` fields. They are also read from `SSIS_PARAM_<NAME>`, which is what an environment reference did.

**Splitting a package.** A package becomes one asset per top-level task, joined by its Success constraints, only when all of these hold:

- no Execute Package task runs it;
- it has no package-level event handlers;
- every top-level constraint is Success without an expression;
- no package variable is an expression;
- no variable written by one top-level task is read by another;
- at least one top-level task maps to a registry component (a package with one top-level task splits when that task maps).

Tasks that map run on the component. The other top-level tasks become Python assets that run that task alone through the runtime. MIGRATION.md gives the reason a package is not split.

A data flow can map to several components: a `dataframe_from_sql` source, a `dataframe_transform_chain` and one `dataframe_to_table` / `dataframe_to_excel` sink per destination, each its own asset (`<package>__<task>__<part>`); downstream tasks depend on the sinks. Every component with a connection carries `dry_run` (the DataFrame components since registry 0.10.235: no connection opened, no env var read; `dataframe_from_sql` returns an empty frame with its `column_lineage` columns). Validate gate 4 runs an asset that loads another asset's DataFrame together with those assets (`dry_run_with` in the manifest). File paths in component YAML are `{{ env.SSIS_FILE_<CM> or '<stored path>' }}`, the runtime's rule.

## Control flow

| SSIS | Becomes | Differences |
|---|---|---|
| Precedence constraint Success / Failure / Completion, `EvalOp` 1-4 with expression, LogicalAnd / OR | `constraint(...)` in `run_flow` | Tasks run one at a time in constraint order (no parallel branches). A task whose constraints are not met is NotRun, and so is everything after it |
| MaximumErrorCount | `run_flow(max_errors=)` | Same rule as SSIS: a failure handled by a Failure constraint still counts, so the container fails at the end |
| Event handlers (OnError, OnTaskFailed, OnPreExecute, OnPostExecute) on packages, containers, tasks | Handler containers passed to `run_executable` / `run_package` | They bubble to every ancestor, as in SSIS. `System::Propagate = False` stops them. Like SSIS, OnError also fires for the container or package that fails because of a task |
| Disabled task | Skipped | Counts as success for its constraints, as in SSIS |
| Variables, expression variables, system variables (`StartTime`, `PackageName`, `SourceName`, `ErrorDescription`, ...) | `Ctx` table | Scoping is flattened to one table per package run; an expression variable is evaluated on every read |
| SSIS expressions | Python through `expr.py` and `fx` | NULL propagation, integer division, lazy `&&` / `\|\|` / `?:`, casts, date functions. Strings compare by code point (no Windows locale). DT_DBTIMESTAMP keeps milliseconds. An expression the translator cannot read makes its task a stub |
| Sequence | `run_flow` | As above |
| For Loop | `for_loop` (InitExpression / EvalExpression / AssignExpression) | A NULL condition fails, as in SSIS |
| Foreach File / ADO (first table) / From Variable / Item enumerators, enumerator property expressions, variable mappings | `foreach` + `enum_files` / `enum_rows` | Files are listed in path order. Other enumerators (NodeList, SMO, Azure Blob, ...) are stubs |
| Transactions, checkpoints, logging providers, MaxConcurrentExecutables | Not reproduced | Listed in every report |

## Tasks

| SSIS task | Becomes | Differences |
|---|---|---|
| Execute SQL, direct input, no result set or a single row / full result set, top level of a split package | **`sql_asset`** (`connection_string_env_var: SSIS_CONN_<CM>`, GO batches as `sql_statements`). `?` markers bound to variables no task writes become `named_parameters` + `parameters` | Several GO batches: `commit_per_statement: true`, each batch is committed as it ends, as in SSIS |
| | SingleRow / Full result set: `return_rows: single \| all` (registry 0.10.232) | The row (a dict) or rows (a list of dicts) are the asset's value; the result bindings set no variable, which the split rule allows only when no other task reads them |
| Execute SQL, otherwise (variables, file connection, property expression, SingleRow / Full result set, parameters) | runtime `exec_sql` | Each GO batch is committed as it ends, on one connection, as in SSIS. XML results and output / return parameters are stubs. A full result set is a list of row dicts that a Foreach ADO enumerator reads |
| Data Flow that copies one OLE DB / ADO.NET source (table or literal SQL) into one OLE DB / ADO.NET table, top level of a split package | **`sql_to_database_asset`** (`column_mapping`, `column_mapping_mode: mapped_only`, `if_exists: append`) | pandas append, not a bulk fast load |
| | Fast load (AccessMode 3 / 4): **`destination_options`** (registry 0.10.232): `table_lock` from TABLOCK, `check_constraints: false` without CHECK_CONSTRAINTS, `keep_nulls`, `keep_identity`, `batch_size` from FastLoadMaxInsertCommitSize. `?` markers bound to variables no task writes: **`source_parameters`** (`:p0`..) | ROWS_PER_BATCH, KILOBYTES_PER_BATCH, ORDER, FIRE_TRIGGERS are reported, not applied. Parameters bound to variables a task writes keep the copy in Python |
| Data Flow: Flat File Source (delimited, literal connection) into one OLE DB / ADO.NET table, top level of a split package | **`file_to_database_asset`** (`text_qualifier`, `code_page`, header / skip rows, `column_mapping` + `mapped_only`, `if_exists: append`) | Columns are read as text. RetainNulls true writes NULL for an empty field; false writes an empty string |
| Data Flow: SQL source -> Pivot (output unconnected) | **`pivot`** with `source` (warehouse query), `pivot_values` from PivotKeyValue, `on_unlisted: fail` (PassThroughUnmatchedPivotKeys false), `on_duplicate: fail` (registry 0.10.234) | The pivoted rows are the asset's value. Pass-through columns, several value columns, or PassThroughUnmatchedPivotKeys true stay a stub |
| Data Flow: SCD wizard flow in start / end date mode (CurrentRowWhere `[End] IS NULL`, at most one start-date column the inserts write, fixed changes fail, no inferred members) | **`scd_type_2`** `mode: warehouse_merge`, `merge_syntax: update`, `type1_columns` / `type2_columns` / `fixed_columns`, `current_row_where` | The wizard's OLE DB commands, derived columns and destinations are replaced by the component's statements. Start and end dates are CURRENT_TIMESTAMP (the wizard used System::StartTime). A row with both changing and historical changes also updates the changing columns of the row it expires. A dimension without a start-date column (DimCustomerScd) gets `effective_from_column: null` (registry 0.10.235) |
| Data Flow: SQL source -> Lookup (SQL reference query) -> SQL destinations taking the columns as they are | **`lookup`** (`source`, `reference_query`, `no_match: output \| ignore \| fail`, unmatched rows as `<task>__no_match`) + `dataframe_to_table` per destination | First reference row per key |
| Data Flow: one SQL source (table or literal SQL, no parameters); Derived Column, Data Conversion, Aggregate, Conditional Split, Multicast, Row Count, Sort, Lookup; OLE DB / ADO.NET table and Excel sheet destinations | **`dataframe_from_sql`** + **`dataframe_transform_chain`** (+ a `dataframe_from_sql` per lookup reference) + **`dataframe_to_table`** / **`dataframe_to_excel`** (`if_sheet_exists: append`) | Derived Column / Data Conversion / Aggregate and split conditions are the converter's translated expressions, called from `package.py` (`module:function`). A lookup's NULL key matches a NULL reference key. Row Count is metadata (`row_count/<var>`), not a variable, and a flow whose expressions read it stays pandas. Destinations append with `to_sql` (no fast load). A SQL source straight into an Excel sheet is `dataframe_from_sql` + `dataframe_to_excel` |
| | Stays pandas: Flat File / Excel sources, Flat File destinations, Merge Join, Union All, OLE DB Command, an SCD that is not the wizard's start / end date shape, several sources, a source with parameters or a variable table / query, a connected error output, a destination table from a variable | |
| Data Flow, otherwise | runtime `run_dataflow` (pandas, below) | Unknown components make the task a stub |
| Send Mail, literal fields, no attachments, top level of a split package | **`email_send_asset`** + **`smtp_resource`** (host from `SmtpServer`, port 25) | Priority High / Low is set (`priority`, registry 0.10.232) |
| Send Mail, otherwise | runtime `send_mail` (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`) | The connection's Windows authentication is not reproduced |
| Execute Process with exit code 0 as success, no standard input / output variables, top level of a split package | **`shell_command_asset`** (`interpreter: cmd`, `cwd`, `timeout_seconds`) | Windows only, as SSIS was |
| Execute Process, otherwise | runtime `exec_process` | StandardInput / Output / Error variables are read and written. Output is decoded as UTF-8 |
| Execute Package (project reference to a package in the project) | runtime `exec_package`: the child's `run_package_<child>` runs inline with the parameter assignments | Same process and run; no separate execution. A package-path or SQL Server reference is a stub |
| Script Task (C# / VB) | **Stub**, kept as a step. The source is saved to `scripts/<package>__<task>.cs`; the docstring lists its read-only and read-write variables | Port by hand (`ctx.v`, `ctx.set`) |
| Expression Task | `ctx.set(...)` | |
| File System Task on literal file connections, top level of a split package: CopyFile / MoveFile, CreateDirectory | **`object_store_copy_asset`** (`source_url`, `dest_url`; a move is `after_transfer: delete`; `overwrite: false` when OverwriteDestination is false, checked before a byte is read; `operation: create_directory` with `fail_if_directory_exists`) | A folder destination gets the source's stored file name. UNC paths go through the OS (tested on `\\localhost\C$`) |
| The same, DeleteFile, DeleteDirectoryContent | **`fsspec_delete_asset`** (`fail_if_missing: true` for a file; `recursive` and `remove_empty_folders` for a folder's content) | A subfolder that was empty before the task stays; SSIS removes it. DeleteDirectory, rename, copy / move directory, SetAttributes and variable paths stay runtime |
| File System Task (copy / move / rename / delete file, create / delete / copy / move directory, delete content) | runtime `file_system` | SetAttributes is a stub |
| FTP Task with literal paths (no variables, no connection expressions), top level of a split package: Send / Receive / DeleteRemote | **`ftp_transfer_asset`** + **`ftp_resource`** (`password_env_var: SSIS_FTP_<CM>_PASSWORD`, passive mode from the connection), `overwrite`, ASCII as `transfer_mode: ascii` | OverwriteDestination false fails when a local file exists, as in SSIS |
| FTP Task (send, receive, delete remote, make / remove directories) | runtime `ftp` over ftplib (`SSIS_FTP_<CM>_PASSWORD`) | Binary transfer; ASCII mode is not applied |
| Any other task (Bulk Insert, Web Service, XML, WMI, CDC, Analysis Services, ...) | **Stub** | Named in the report |

## Data flow components (runtime `run_dataflow`, pandas)

| SSIS component | Notes |
|---|---|
| OLE DB Source (table, table from variable, SQL, SQL from variable, `?` parameter mapping), ADO.NET Source | `WITH RESULT SETS` is sent as written |
| Flat File Source | Delimited files with a text qualifier, code page, header and rows to skip. RetainNulls false turns empty values into the type's default. Fixed width and per-column delimiters other than the last are stubs. A row that ends early has its missing columns empty (SQL Server 2012 and later), unless the connection has AlwaysCheckForRowDelimiters off: then it fails |
| Excel Source (sheet) | pandas / openpyxl; ACE type guessing is not reproduced |
| Derived Column (new and replacing columns) | Translated expressions, row by row |
| Conditional Split | Conditions in evaluation order with a default output; a NULL condition fails |
| Lookup (full cache from a SQL query) | Exact match; the first row wins on duplicate keys. Fail / ignore / redirect no-match. A cache connection is a stub |
| Merge Join (inner, left, full) | pandas merge; inputs need not be sorted |
| Union All | Columns mapped by output lineage |
| Aggregate (group by, count, count all, count distinct, sum, avg, min, max) | One output; NULL keys form one group |
| Sort (keys and direction, remove duplicates) | Stable; NULLs first; comparison flags are not applied |
| Data Conversion | Typed conversion per SSIS type |
| Multicast | The same frame to every output |
| Row Count | Writes the variable |
| OLE DB Command | One statement per row in one transaction |
| Slowly Changing Dimension (changing, historical, fixed) | Rows are split by comparing with the current dimension rows; inferred members are a stub |
| OLE DB / ADO.NET / SQL Server Destination | pandas `to_sql` append. Fast-load options are reported, not applied. On SQLite, Decimal is stored as float |
| Flat File Destination, Excel Destination | |
| Error outputs | Not populated (except the Lookup no-match redirect); a conversion error fails the component |
| Anything else (Pivot outside the shape above, Unpivot, Fuzzy Lookup, Script Component, Term Extraction, CDC, ...) | The data flow task becomes a stub |

## Connections and environment

| SSIS | Generated project |
|---|---|
| OLE DB / ADO.NET / ODBC connection manager | `SSIS_CONN_<NAME>`: a SQLAlchemy URL |
| File / Flat File / Excel connection manager | The stored path, else its `ConnectionString` expression, else `SSIS_FILE_<NAME>` |
| SMTP | `SMTP_*`, or `smtp_resource` for a mapped Send Mail |
| FTP | Server and user from the connection; password from `SSIS_FTP_<NAME>_PASSWORD` |
| Project / package parameter | Asset config field, or `SSIS_PARAM_<NAME>` |
| SSISDB environment | `environments/<env>.env`: `SSIS_PARAM_<NAME>=<value>` for each referenced parameter, with sensitive values left empty |
| SQL Agent job schedule | Not in the packages: add a Dagster schedule |
