# SSIS to Dagster mapping

Class: **MECH** = mechanical; **JUDG** = needs a judgment call or the user's confirmation; **REDESIGN** = needs a design decision. Component ids are from Eric's component library (`dagster-community-components` 0.10.282); a `defs.yaml` names the class (`type: dagster_community_components.<ClassName>`). Read each component's schema before writing YAML (`dagster-component schema <id> --format json`): fields change between releases. Check every Dagster name with `dagster-expert`.

A component applies only when the task meets the conditions for its own asset (SKILL.md: top level, no package event handlers, Success constraints without expressions, no variables crossing the cut). Otherwise the same work is plain Python inside the package's asset or op, run through the task runner (control-flow.md).

## Contents

- [Tasks](#tasks)
- [Data flows](#data-flows)
- [Data flow components](#data-flow-components)
- [Connections, parameters and schedules](#connections-parameters-and-schedules)
- [Components that differ from SSIS](#components-that-differ-from-ssis)
- [Known differences that apply to every package](#known-differences-that-apply-to-every-package)

## Tasks

| SSIS task | Dagster | Class | Notes |
|---|---|---|---|
| Execute SQL, no result set | `sql_asset` (`connection_string_env_var: SSIS_CONN_<CM>`, `sql`, or `sql_statements` with one entry per `GO` batch) | MECH | SSIS's connection autocommits each batch unless a transaction is configured: set `commit_per_statement: true` to match (the component's default is one commit at the end). `?` markers bound to variables no task writes: `sql` with `:p0`, `:p1` and `named_parameters: true` + `parameters`. `IsStoredProcedure` (ADO.NET): `EXEC <name> @a = :a` |
| Execute SQL, SingleRow / Full result set nobody else reads | `sql_asset` `return_rows: single` / `all` (the row dict or row list is the asset's value) | MECH | When the result binds variables another task reads, run the SQL inside that task's asset (SQLAlchemy `text()`), with the row or rows in a local value |
| Execute SQL, otherwise (variable SQL source, file connection, property expressions, output or return parameters) | SQLAlchemy in the asset or op | JUDG | `SqlStatementSourceType` Variable / FileConnection: read the text from there. Output and return parameters: rewrite as a `SELECT` of the values, or a JUDG note. XML result sets: REDESIGN |
| Data Flow | See [Data flows](#data-flows) | MECH / JUDG | |
| Execute Package (project reference) | Call the child's function inline with the parameter assignments, or depend on the child's assets (control-flow.md) | JUDG | `ExecuteOutOfProcess` is not reproduced. A package-path or msdb reference: migrate that project or keep it on `ssis_workspace` |
| Script Task (C#, VB) | Ported Python in the task's function | JUDG | `ReadOnlyVariables` / `ReadWriteVariables` say what it reads and writes. Keep the source in the spec. A script you cannot port with confidence: `SSIS-CAVEAT` stub, package deferred |
| Expression Task | One Python assignment (`v["User::BatchId"] = ...`) | MECH | The expression through expressions.md |
| File System Task, literal paths, at the top level: CopyFile, MoveFile | `object_store_copy_asset` (`source_url`, `dest_url` as local or UNC paths or any fsspec URL, `overwrite: false` when `OverwriteDestination` is false, `after_transfer: delete` for MoveFile) | MECH | `dest_url` is the full destination file path (SSIS can name a folder: append the source file name). UNC paths go through the OS, so the Dagster host needs the share. With `overwrite: false` the asset fails before copying when the destination exists, as SSIS does |
| File System Task, literal path, at the top level: CreateDirectory | `object_store_copy_asset` (`operation: create_directory`, `dest_url` the folder; `fail_if_directory_exists: true` when `UseDirectoryIfExists` is false) | MECH | Parents are created too. On object stores without real folders nothing is written |
| File System Task, otherwise (variable paths, CreateDirectory with a variable path, DeleteDirectory, DeleteDirectoryContent, DeleteFile, RenameFile, CopyDirectory, MoveDirectory, SetAttributes) | `shutil` / `os` / `pathlib` in the asset or op | MECH | CreateDirectory with `UseDirectoryIfExists` false fails when it exists. SetAttributes (hidden, read-only, archive): Windows only, JUDG |
| FTP Task, literal paths, at the top level: Send, Receive, DeleteRemote | `ftp_transfer_asset` (`operation`, `local_path` / `local_dir`, `remote_path` / `remote_dir`, `overwrite`, `transfer_mode: ascii` when `IsTransferAscii`) with an `ftp_resource` (`host`, `port`, `username`, `password_env_var: SSIS_FTP_<CM>_PASSWORD`, `passive_mode`) | MECH | `OverwriteDestination` false fails when the local file exists, as in SSIS. A remote wildcard (`/outbound/Products*.csv`) needs the component's matching: read its schema, else Python |
| FTP Task, otherwise (variables, connection expressions, MakeDir / RemoveDir) | `ftplib` in the asset or op, password from `SSIS_FTP_<CM>_PASSWORD` | MECH | |
| Send Mail, literal fields, no attachments, at the top level | `email_send_asset` (`provider: smtp`, `to`, `cc`, `bcc`, `from_addr`, `subject`, `body`, `priority`) with an `smtp_resource` (`host` from the SMTP connection's `SmtpServer`, `port: 25`, `use_tls: false` unless the connection says SSL) | MECH | SSIS separates recipients with `;`. Windows authentication to the relay is not reproduced |
| Send Mail, otherwise (property expressions, attachments from variables, on a Failure constraint, in an event handler) | `smtplib` in the task's function, host from `SMTP_HOST` | MECH | Keep `Priority` as the `X-Priority` header (High 1, Normal 3, Low 5). Or a run-failure sensor when it only alerts (control-flow.md) |
| Execute Process, exit code check only, at the top level | `shell_command_asset` (`command`, `interpreter: cmd`, `cwd` from `WorkingDirectory`, `timeout_seconds` from `TimeOut`, `success_exit_codes` from `SuccessValue`) | MECH | Windows only, as SSIS was. `FailTaskIfReturnCodeIsNotSuccessValue` false: accept every code |
| Execute Process, otherwise (StandardInputVariable, StandardOutputVariable / StandardErrorVariable) | `subprocess.run(..., capture_output=True, text=True, encoding="utf-8")` in the task's function | MECH | Write stdout to the variable the task names |
| Bulk Insert Task | `BULK INSERT` through `sql_asset` (the file must be readable by SQL Server), or a file-to-table copy ([`object_store_copy_asset` with `dest_table`](#file-to-table-copies)) | JUDG | Format files, `FIRSTROW`, `CODEPAGE`, `FIELDTERMINATOR`: keep them in the statement, or map them to the copy's format settings |
| Web Service, XML, WMI, Message Queue, Analysis Services Processing / DDL, Data Profiling, CDC Control, Transfer Database / Logins / Jobs, Maintenance Plan tasks, third-party tasks | Search the registry; else hand-written, or `SSIS-CAVEAT` stub and defer | REDESIGN | Name each in the report |

Container tasks (Sequence, For Loop, Foreach Loop) are in control-flow.md.

## Data flows

A data flow (`Microsoft.Pipeline`) is a graph of components joined by paths. Pick by its shape:

| Shape | Dagster | Notes |
|---|---|---|
| One OLE DB / ADO.NET source (table, or literal SQL) into one OLE DB / ADO.NET table, nothing in between (or only a Data Conversion the destination would do anyway) | `sql_to_database_asset` (`source_url_env_var`, `source_table` + `source_schema` or `source_query`, `source_parameters`, `destination_url_env_var`, `destination_table`, `destination_schema`, `if_exists: append`, `column_mapping` + `column_mapping_mode: mapped_only`, `pre_copy_script`, `destination_options`); when source and destination are the same database, one `INSERT ... SELECT` in `sql_asset` instead | Fast load (`AccessMode` 3 or 4) options go in `destination_options`: `table_lock: true` from `TABLOCK`, `check_constraints: false` when `CHECK_CONSTRAINTS` is absent, `keep_identity` (`FastLoadKeepIdentity`), `keep_nulls` (`FastLoadKeepNulls`), `batch_size` from `FastLoadMaxInsertCommitSize`. `?` markers bound to variables no task writes: rename to `:name` and bind in `source_parameters` (a literal, `{env: NAME}` or `{run_config: KEY}`). A preceding Execute SQL that only truncates the target can be the `pre_copy_script`. [examples.md](examples.md) has the tested shape |
| One delimited Flat File source into one OLE DB / ADO.NET table | `object_store_copy_asset` with `dest_table`: see [File-to-table copies](#file-to-table-copies) | `read_as_text: true`, `encoding: <code page>`. `RetainNulls` true writes NULL for an empty field; false writes the type's default |
| One SQL source, then Derived Column, Data Conversion, Conditional Split, Multicast, Row Count, Sort, Lookup, Aggregate, Union All, into SQL tables or Excel sheets | `dataframe_from_sql` (`database_url_env_var`, `query`) → `dataframe_transform_chain` (`upstream_asset_key`, `steps`) → one `dataframe_to_table` (`upstream_asset_key`, `database_url_env_var`, `table`, `schema`, `if_exists: append`) or `dataframe_to_excel` (`file_path`, `sheet_name`, `if_sheet_exists`) per destination | Step types: `derived_column`, `filter`, `conditional_split` (`cases`, `default_output`), `multicast`, `convert`, `row_count`, `sort`, `lookup`, `union`, `aggregate`, `select`, `dedupe`. Step expressions are pandas `eval`, not SSIS expressions: translate each through expressions.md, or point a step at a Python callable (`module:function`). Check NULL handling per expression |
| SQL source, Lookup against a SQL reference query, into SQL destinations taking the columns as they are | `lookup` (`source`, `reference_query`, `on` or `left_on` / `right_on`, `columns_to_add`, `no_match: output | ignore | fail`, `no_match_asset_name`) + `dataframe_to_table` per destination | |
| SQL source into a Pivot, or an Unpivot | `pivot` (`source`, `index_columns`, `pivot_column`, `value_column`, `pivot_values` from `PivotKeyValue`, `on_unlisted: fail` when `PassThroughUnmatchedPivotKeys` is false, `on_duplicate: fail`) / `unpivot` (`source`, `id_columns`, `value_columns`, `var_name`, `value_name`) | Pass-through columns or several value columns: pandas |
| The SCD wizard's shape (Slowly Changing Dimension, start / end date columns, current row `[End] IS NULL`, no inferred members) | `scd_type_2` (`mode: warehouse_merge`, `source`, `target_table`, `business_key_columns`, `type1_columns`, `type2_columns`, `fixed_columns`, `effective_from_column`, `effective_to_column`, `current_row_where`) | The wizard's OLE DB Commands and destinations are replaced by the component's statements. Start and end dates are the database's current time; the wizard used `System::StartTime`: declare it. Inferred members: JUDG |
| All sources and destinations in **one** SQL Server database | Set-based SQL in `sql_asset` (`INSERT ... SELECT` with the transforms as SQL) | Often the best rewrite: faster than any row engine. Translate expressions to T-SQL, not Python |
| Anything else (Flat File / Excel sources with transforms, Merge Join, OLE DB Command, several sources, variable table names, connected error outputs) | pandas inside one asset per destination (or one asset with several outputs) | JUDG; see the component table below |

Name each destination's asset after the table or file it writes. Downstream tasks depend on the destination assets.

### File-to-table copies

`object_store_copy_asset` (the library's one copy component) loads files into a SQL table when `dest_table` is set instead of `dest_url`. In wildcard mode every matched file's rows go into the table in one load.

| SSIS setting | `object_store_copy_asset` field |
|---|---|
| Destination connection manager | `table_url_env_var` naming `SSIS_CONN_<NAME>` (a SQLAlchemy URL), or `table_resource_key` for a registered database resource |
| Destination table (`OpenRowset`) | `dest_table`, `table_schema` |
| Keep or replace the rows; an idempotent reload | `table_if_exists`: `append` (the default; creates a missing table), `replace` (drop and recreate), `fail`, `upsert` + `table_upsert_keys` |
| A truncate or delete run before the data flow (Execute SQL Task) | `table_pre_sql`, when it targets the same table and runs right before the load |
| Column mapping (input column to external column) | `table_column_mapping` (`{file column: table column}`); unmapped file columns keep their names and are loaded too, so map every column or declare it. Columns the file does not feed get their default |
| Fast-load options (`TABLOCK`, `CHECK_CONSTRAINTS`, `KEEP_IDENTITY`, `KEEP_NULLS`, `FastLoadMaxInsertCommitSize`) | No field: rows are inserted through `pandas.to_sql`, not the bulk-load API. Declare them `not preserved` |
| Flat File connection: delimiter, text qualifier, header rows to skip, column names in first row, code page, `RetainNulls` | `csv_delimiter`, `csv_quotechar`, `header_row` (the 0-based row holding the names; `null` when column names are not in the first row), `encoding` (the code page, e.g. `cp1252`), `row_delimiter`; `read_as_text: true` keeps values as text, as SSIS string columns do, and `null_value` names the text read as NULL. `RetainNulls` false (empty field becomes the type's default): JUDG |
| File path (and a Foreach File folder and spec) | `source_url`, `wildcard` |

## Data flow components

Identify a component by `componentClassID` (`Microsoft.OLEDBSource`, ...; format 6 uses GUIDs, and managed components such as ADO.NET are `Microsoft.ManagedComponentHost` with `UserComponentTypeName` naming the class). In pandas:

| SSIS component | pandas | Notes |
|---|---|---|
| OLE DB Source (`AccessMode` 0 table, 1 table from variable, 2 SQL command, 3 SQL from variable; `ParameterMapping`), ADO.NET Source | `pd.read_sql(sa.text(sql), conn, params=...)` | `WITH RESULT SETS` is sent as written |
| Flat File Source | `pd.read_csv(..., dtype=str, keep_default_na=False, encoding=<code page>)` | Delimiter from the connection's columns (the last column's delimiter is the row delimiter), text qualifier, header rows to skip. Fixed width: `read_fwf` |
| Excel Source | `pd.read_excel(sheet_name=...)` with openpyxl | The ACE driver guessed types from the first rows; pandas reads differently: declare |
| Derived Column | New or replaced columns, row by row through expressions.md | All derived columns in one component see the incoming row, not each other |
| Data Conversion | `astype` per SSIS type (`DT_I4` Int64, `DT_WSTR` str, `DT_NUMERIC` Decimal, ...) | A conversion error fails the component unless the error output says ignore |
| Conditional Split | Boolean masks in evaluation order; a row goes to the first true case, else the default output | A NULL condition fails the component |
| Multicast | The same frame to every output | |
| Lookup (full cache) | Left merge on the join columns, keeping the first reference row per key | Full cache compares case-sensitively and exactly; a NULL key never matches; no-match behaviour: fail (default), ignore (NULLs), redirect to the no-match output. Partial / no cache compares in SQL Server's collation: declare |
| Merge Join (inner, left, full) | `merge` | SSIS needs sorted inputs and joins in sort order; pandas does not |
| Union All | `concat`, columns mapped by lineage | |
| Aggregate (group by, count, count all, count distinct, sum, avg, min, max) | `groupby(dropna=False).agg()` | NULL keys form one group |
| Sort (keys, direction, remove duplicates) | `sort_values(kind="stable", na_position="first")` | Comparison flags (ignore case, ...) are not applied; SSIS uses the Windows locale, pandas code points: declare |
| Row Count | `len(df)` into the variable | |
| OLE DB Command | One parameterized statement per row, in one transaction | Slow in SSIS too; consider a set-based statement |
| Slowly Changing Dimension (outside the wizard's shape) | Compare with the current dimension rows; split into new, changing, historical | Inferred members: JUDG |
| OLE DB / ADO.NET / SQL Server Destination | `to_sql(if_exists="append", chunksize=...)` | Fast-load options are not applied in pandas; columns the mapping does not feed get their default |
| Flat File Destination | `to_csv(sep=..., quotechar=..., encoding=..., lineterminator="\r\n", index=False)` | Header row and qualifiers from the connection |
| Excel Destination | `to_excel` with openpyxl, or `dataframe_to_excel` | |
| Error outputs (`Redirect row`) | Not reproduced except a Lookup's no-match output; a row-level error fails the step | Declare each redirected output |
| Script Component, Fuzzy Lookup / Grouping, Term Extraction, CDC Source / Splitter, Percentage / Row Sampling, Character Map, Copy Column, Audit, Export / Import Column, third-party components | Port by hand (Character Map, Copy Column, Audit and Row Sampling are short pandas), or REDESIGN | |

## Connections, parameters and schedules

| SSIS | Dagster | Notes |
|---|---|---|
| OLE DB / ADO.NET / ODBC connection manager | `SSIS_CONN_<NAME>`: a SQLAlchemy URL | `Provider=SQLNCLI11` / `MSOLEDBSQL` become `mssql+pyodbc` with an ODBC driver. Components read it through `connection_string_env_var` / `*_url_env_var` / `database_url_env_var` |
| Flat File / File / Excel connection manager | The stored path, overridable by `SSIS_FILE_<NAME>` | A `ConnectionString` property expression (usually a project parameter): evaluate it at run time |
| SMTP connection manager | `smtp_resource` or `SMTP_HOST` / `SMTP_PORT` | |
| FTP connection manager | `ftp_resource`; password `SSIS_FTP_<NAME>_PASSWORD` | |
| Project / package parameter | `dg.Config` field with the default, or `SSIS_PARAM_<NAME>` | Sensitive: always an environment variable, never a default |
| SSISDB environment | Environment variable values per Dagster deployment | Names in `.env.example`; values from the deployment's secrets |
| SQL Agent job schedule (`freq_type` 4 daily, 8 weekly with `freq_interval` days bitmask, 16 monthly day, 32 monthly relative; `freq_subday_type` 4 minutes, 8 hours; `active_start_time` HHMMSS) | `dg.ScheduleDefinition(cron_schedule=..., execution_timezone=<the server's zone>, default_status=STOPPED)` or `cron_schedule` | Agent runs in the SQL Server host's local time: ask for its time zone. A step's retry attempts and interval become a `RetryPolicy`. Several steps in one job: a job over each package's assets in step order |

## Components that differ from SSIS

Using these is fine; write the matching decision-record line.

| Component | Difference from SSIS | What to do |
|---|---|---|
| `sql_to_database_asset` | pandas inserts in chunks, not the bulk-load API; `column_mapping_mode` defaults to `rename_and_keep_all` | Set `column_mapping_mode: mapped_only`; pass fast-load options in `destination_options`; declare `ROWS_PER_BATCH`, `KILOBYTES_PER_BATCH`, `ORDER`, `FIRE_TRIGGERS` |
| `object_store_copy_asset` | Streams bytes; fsspec paths | The Dagster host needs the share or store |
| `sql_asset` | `sql_statements` commit once at the end by default | Set `commit_per_statement: true` so a later batch's failure does not roll back earlier ones, as in SSIS without a transaction; leave it off only when the package wraps the task in a transaction |
| `dataframe_transform_chain` | Expressions are pandas `eval`, with pandas NULL semantics | Translate each expression; use a callable step where NULL handling matters |
| `lookup` | Exact match on pandas values | Declare collation-sensitive partial-cache lookups |
| `scd_type_2` | Uses the database's current time for start and end dates | Declare it (the wizard used `System::StartTime`) |
| `email_send_asset` | Sends through `smtp_resource`; Windows authentication is not reproduced | Declare it |
| `shell_command_asset` | Runs on the Dagster host | The host needs the executable and paths |
| `ssis_workspace` | Runs the deployed package in SSISDB (tier 1) | Parameters through `package_overrides`; nothing is rewritten |

## Known differences that apply to every package

Data flows run in one process with pandas or SQL, not SSIS's buffer engine, and with no error-row redirection; independent tasks in one asset run one after another; transactions, checkpoints and logging providers are not reproduced; string comparisons in Python use code points, not the Windows locale; schedules start stopped; SSISDB's execution history does not migrate.
