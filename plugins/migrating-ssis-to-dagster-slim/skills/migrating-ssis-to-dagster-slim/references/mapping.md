# SSIS to Dagster mapping

Class: **MECH** = mechanical; **JUDG** = needs a judgment call or the user's confirmation; **REDESIGN** = needs a design decision. Component ids are from Eric's component library (`dagster-community-components` 0.10.311); a `defs.yaml` names the class (`type: dagster_community_components.<ClassName>`). Read each component's schema before writing YAML (`dagster-component schema <id> --format json`): fields change between releases. Check every Dagster name with `dagster-expert`.

A component applies only when the task meets the conditions for its own asset (SKILL.md: top level, no package event handlers, Success constraints without expressions, no variables crossing the cut). When only shared variables stand in the way, use one `pandas_pipeline` in [pipeline mode](#data-flows-with-transforms). Otherwise the same work is plain Python inside the package's asset or op, run through the task runner (control-flow.md).

## Contents

- [Tasks](#tasks)
- [Data flows](#data-flows)
- [Data flows with transforms](#data-flows-with-transforms)
- [Data flow components](#data-flow-components)
- [Connections, parameters and schedules](#connections-parameters-and-schedules)
- [Components that differ from SSIS](#components-that-differ-from-ssis)
- [Known differences that apply to every package](#known-differences-that-apply-to-every-package)

## Tasks

| SSIS task | Dagster | Class | Notes |
|---|---|---|---|
| Execute SQL, no result set | `sql_asset` (`connection_string_env_var: SSIS_CONN_<CM>`, `sql`, or `sql_statements` with one entry per `GO` batch) | MECH | SSIS's connection autocommits each batch unless a transaction is configured: set `commit_per_statement: true` to match (the component's default is one commit at the end). `?` markers bound to variables no task writes: `sql` with `:p0`, `:p1` and `named_parameters: true` + `parameters`. `IsStoredProcedure` (ADO.NET): `EXEC <name> @a = :a`. `TimeOut` (seconds, 0 = none): `timeout_seconds` (bounds the step's wait; the query may keep running on the server) |
| Execute SQL, SingleRow / Full result set nobody else reads | `sql_asset` `return_rows: single` / `all` (the row dict or row list is the asset's value) | MECH | When the result binds variables another task reads, run the SQL inside that task's asset (SQLAlchemy `text()`), with the row or rows in a local value. SingleRow with no rows fails the task in SSIS, but `return_rows: single` returns None with a warning: declare it, or keep the task in Python where an empty result raises ([behaviour-rules.md](behaviour-rules.md#execute-sql)) |
| Execute SQL, otherwise (variable SQL source, file connection, property expressions, output or return parameters) | SQLAlchemy in the asset or op | JUDG | `SqlStatementSourceType` Variable / FileConnection: read the text from there. Output and return parameters: rewrite as a `SELECT` of the values, or a JUDG note. XML result sets: REDESIGN. Execute SQL on an Excel or other non-SQL connection: JUDG |
| Data Flow | See [Data flows](#data-flows) | MECH / JUDG | |
| Execute Package (project reference) | Call the child's function inline with the parameter assignments, or depend on the child's assets (control-flow.md) | JUDG | `ExecuteOutOfProcess` is not reproduced. A package-path or msdb reference: migrate that project or keep it on `ssis_workspace` |
| Script Task (C#, VB) | Ported Python in the task's function | JUDG | `ReadOnlyVariables` / `ReadWriteVariables` say what it reads and writes. Keep the source in the spec. A script you cannot port with confidence: `SSIS-CAVEAT` stub, package deferred |
| Expression Task | One Python assignment (`v["User::BatchId"] = ...`) | MECH | The expression through expressions.md |
| File System Task, literal paths, at the top level: CopyFile, MoveFile | `object_store_copy_asset` (`source_url`, `dest_url` as local or UNC paths or any fsspec URL, `overwrite: false` when `OverwriteDestination` is false, `after_transfer: delete` for MoveFile) | MECH | `dest_url` is the full destination file path (SSIS can name a folder: append the source file name). UNC paths go through the OS, so the Dagster host needs the share. With `overwrite: false` the asset fails before copying when the destination exists, as SSIS does |
| File System Task, literal path, at the top level: CreateDirectory | `object_store_copy_asset` (`operation: create_directory`, `dest_url` the folder; `fail_if_directory_exists: true` when `UseDirectoryIfExists` is false) | MECH | Parents are created too. On object stores without real folders nothing is written |
| File System Task, literal path, at the top level: DeleteFile, DeleteDirectoryContent, DeleteDirectory | `fsspec_delete_asset` (`path`; DeleteFile: `fail_if_missing: true`; DeleteDirectoryContent: `recursive: true`, `remove_empty_folders: true`; DeleteDirectory: also `remove_root_folder_if_empty: true`) | MECH | SSIS fails DeleteFile on a missing file (the component succeeds with 0 deleted unless `fail_if_missing`). The component removes only folders a delete emptied: subfolders that were already empty stay, so DeleteDirectory can leave a folder behind: declare, or `shutil.rmtree` |
| File System Task, otherwise (variable paths, CreateDirectory with a variable path, RenameFile, CopyDirectory, MoveDirectory, SetAttributes) | `shutil` / `os` / `pathlib` in the asset or op ([behaviour-rules.md](behaviour-rules.md#file-system-task)) | MECH | CreateDirectory with `UseDirectoryIfExists` false fails when it exists. SetAttributes (hidden, read-only, archive): Windows only, JUDG |
| FTP Task, literal paths, at the top level: Send, Receive, DeleteRemote | `ftp_transfer_asset` (`operation`, `local_path` / `local_dir`, `remote_path` / `remote_dir`, `overwrite`, `transfer_mode: ascii` when `IsTransferAscii`) with an `ftp_resource` (`host`, `port`, `username`, `password_env_var: SSIS_FTP_<CM>_PASSWORD`, `passive_mode`) | MECH | Operations are `send` (`local_path`, may be a wildcard, into `remote_dir`), `receive` (`remote_path`, may be a wildcard, into `local_dir`), `delete_remote`. ASCII receive: also `newline: crlf` (Windows line endings, as SSIS wrote them). `OverwriteDestination` false fails when the local file exists, as in SSIS |
| FTP Task, otherwise (variables, connection expressions, MakeDirRemote / RemoveDirRemote, DeleteLocal / MakeDirLocal / RemoveDirLocal) | `ftplib` in the asset or op, password from `SSIS_FTP_<CM>_PASSWORD` | MECH | The SSIS FTP connection is plain FTP; FTPS is `ftp_resource` `use_tls: true`. A third-party SFTP task: `object_store_copy_asset` with `sftp://` URLs |
| Send Mail, literal fields (attachments included), at the top level | `email_send_asset` (`resource_key` of the `smtp_resource`, `provider: smtp`, `to`, `cc`, `bcc` as lists, `from_addr`, `subject`, `body`, `priority: high / normal / low` in lower case, `attachment_paths` from `FileAttachments`) with an `smtp_resource` (`host` from the SMTP connection's `SmtpServer`, `port: 25`, `use_tls: false` unless the connection says SSL) | MECH | SSIS separates recipients with `;` and attachments with `|`: split them. `MessageSourceType` FileConnection or Variable: read the body there, so Python. Windows authentication to the relay is not reproduced |
| Send Mail, otherwise (property expressions, attachments from variables, on a Failure constraint, in an event handler) | `smtplib` in the task's function, host from `SMTP_HOST` | MECH | Keep `Priority` as the `X-Priority` header (High 1, Normal 3, Low 5); BCC goes in the envelope, not a header. Or `event_automation` (`run_status` FAILURE, `email` action) when it only alerts (control-flow.md) |
| Execute Process, exit code check only, at the top level | `shell_command_asset` (`command`, `interpreter: cmd`, `cwd` from `WorkingDirectory`, `timeout_seconds` from `TimeOut`, `success_exit_codes` from `SuccessValue`) | MECH | Windows only, as SSIS was. `FailTaskIfReturnCodeIsNotSuccessValue` false: accept every code |
| Execute Process, otherwise (StandardInputVariable, StandardOutputVariable / StandardErrorVariable) | `subprocess.run(..., capture_output=True, text=True, encoding="utf-8")` in the task's function | MECH | Write stdout to the variable the task names |
| Bulk Insert Task | `BULK INSERT` through `sql_asset` (the file must be readable by SQL Server), or a file-to-table copy ([`object_store_copy_asset` with `dest_table`](#file-to-table-copies)) | JUDG | Format files, `FIRSTROW`, `CODEPAGE`, `FIELDTERMINATOR`: keep them in the statement, or map them to the copy's format settings |
| Web Service, XML, WMI, Message Queue, Analysis Services Processing / DDL, Data Profiling, CDC Control, Transfer Database / Logins / Jobs, Maintenance Plan tasks, third-party tasks | Search the registry; else hand-written, or `SSIS-CAVEAT` stub and defer | REDESIGN | Name each in the report |

Container tasks (Sequence, For Loop, Foreach Loop) are in control-flow.md.

## Data flows

A data flow (`Microsoft.Pipeline`) is a graph of components joined by paths. Pick by its shape:

| Shape | Dagster | Notes |
|---|---|---|
| One OLE DB / ADO.NET source (table, or literal SQL) into one OLE DB / ADO.NET table, nothing in between (or only a Data Conversion the destination would do anyway) | `sql_to_database_asset` (`source_url_env_var`, `source_table` + `source_schema` or `source_query`, `source_parameters`, `destination_url_env_var`, `destination_table`, `destination_schema`, `if_exists: append`, `column_mapping` + `column_mapping_mode: mapped_only`, `pre_copy_script`, `destination_options`); when source and destination are the same database, one `INSERT ... SELECT` in `sql_asset` instead | Fast load (`AccessMode` 3 or 4) options go in `destination_options`: `table_lock: true` from `TABLOCK`, `check_constraints: false` when `CHECK_CONSTRAINTS` is absent, `keep_identity` (`FastLoadKeepIdentity`; library 0.10.309 or later, see [below](#components-that-differ-from-ssis)), `keep_nulls` (`FastLoadKeepNulls`), `batch_size` from `FastLoadMaxInsertCommitSize` (2147483647, the default, means one commit: leave it out). `?` markers bound to variables no task writes and that have a plain design-time value (not an expression): rename to `:p0`, `:p1` and bind in `source_parameters` (a literal, `{env: NAME}` or `{run_config: KEY}`); a query with a `:` of its own, or bound to a variable a task writes, stays Python. A preceding Execute SQL that only truncates the target can be the `pre_copy_script`. [examples.md](examples.md) has the tested shape |
| One delimited Flat File source (one column delimiter, no `FileNameColumnName`) into one OLE DB / ADO.NET table | `object_store_copy_asset` with `dest_table`: see [File-to-table copies](#file-to-table-copies) | Use it even though it does not check column widths (declare it). `read_as_text: true`, `encoding: <code page>`. `RetainNulls` true: `null_value: ""`, so an empty field is NULL. False: leave `null_value` out and an empty string column stays `""`; SSIS writes 0 to a numeric column, so with empty numeric fields use `pandas_pipeline`. A path from an environment variable is `source_url: "{{ env.X }}"`, read when the project loads. Fixed width or ragged right: Python |
| One SQL source, then Derived Column, Data Conversion, Conditional Split, Multicast, Row Count, Sort, Lookup, Aggregate, Union All, into SQL tables or Excel sheets | `dataframe_from_sql` (`database_url_env_var`, `query`) → `dataframe_transform_chain` (`upstream_asset_key`, `steps`) → one `dataframe_to_table` (`upstream_asset_key`, `database_url_env_var`, `table`, `schema`, `if_exists: append`) or `dataframe_to_excel` (`file_path`, `sheet_name`, `if_sheet_exists`) per destination | Step types: `derived_column`, `filter`, `conditional_split` (`cases`, `default_output`, `continue_with`), `multicast`, `convert`, `row_count`, `sort`, `lookup` (`reference` naming a `dataframe_from_sql` in `reference_asset_keys`, `left_on` / `right_on`, `multiple_match: first`), `union`, `aggregate`, `select`, `dedupe`, `latest`; `branches` (`{output: [steps]}`) holds the transforms on a path after a split or multicast, and `outputs` names what each destination reads. Step expressions are pandas `eval`, not SSIS expressions: translate each through expressions.md, or point a step at a Python callable (`module:function`, for `derived_column` a whole-frame function, for a split case one bool per row). Gotchas: every case condition is evaluated on every row (SSIS stops at the first true case; a NULL in a later case fails the step even for a row an earlier case took: guard it in the callable); a chain `lookup` matches a NULL key to a NULL reference key, which SSIS never does (drop NULL keys first, or declare); `row_count` is metadata `row_count/<name>` (and `@name` in later steps), not a package variable: a flow whose later expression or task reads the Row Count variable stays pandas |
| SQL source, Lookup against a SQL reference query, into SQL destinations taking the columns as they are | `lookup` (`source: {kind: warehouse_query, database_url_env_var, sql}`, `reference_query` + `database_url_env_var`, `on` or `left_on` / `right_on`, `columns_to_add`, `multiple_match: first`, `no_match: output \| ignore \| fail`, `no_match_asset_name`) + `dataframe_to_table` per destination (`match_table_columns: true`) | Only when no destination renames or drops columns and neither query has parameters; else the chain or pandas. `no_match` from NoMatchBehavior and the error disposition (reading-dtsx.md) |
| SQL source into a Pivot, or an Unpivot | `pivot` (`source: {kind: warehouse_query, database_url_env_var, sql}`, `index_columns` (PivotUsage 1), `pivot_column` (2), `value_column` (3), `pivot_values` from `PivotKeyValue`, `agg_func: first`, `on_unlisted: fail` when `PassThroughUnmatchedPivotKeys` is false, `on_duplicate: fail`) / `unpivot` (`source`, `id_columns`, `value_columns`, `var_name`, `value_name`) | Only when the Pivot's output feeds nothing further, the source query returns its own column names (no renames), set keys are not renamed and the pivoted columns are named after the key values (with one common prefix or suffix). Pass-through columns (PivotUsage 0), several value columns or `PassThroughUnmatchedPivotKeys` true: pandas |
| The SCD wizard's shape (Slowly Changing Dimension, start / end date columns, current row `[End] IS NULL`, no inferred members) | `scd_type_2` (`mode: warehouse_merge`, `merge_syntax: update`, `source: {kind: warehouse_query, database_url_env_var, sql}`, `target_table`, `business_key_columns` (ColumnType 1), `type1_columns` (2), `type2_columns` (3), `fixed_columns` (4), `effective_from_column` (the one extra column the inserts write; `null` when the dimension has none), `effective_to_column`, `current_row_where: "{t}.<End> IS NULL"`, `is_current_column: null`, `type1_update_scope: all` when UpdateChangingAttributeHistory is true, else `current`) | Conditions: `FailOnFixedAttributeChange` true (a redirected fixed output: pandas), no inferred members, source and dimension on the same connection, at most one extra inserted column, no source parameters. The wizard's OLE DB Commands and destinations are replaced by the component's statements. Start and end dates are the database's current time; read the package's OLE DB Commands and declare it if they use something else (often `System::StartTime`). A row with both changing and historical changes also updates the changing columns of the row it expires; whether SSIS sends such a row to both outputs is not in Microsoft's documentation, so declare it and still use the component. Inferred members: JUDG |
| All sources and destinations in **one** SQL Server database | Set-based SQL in `sql_asset` (`INSERT ... SELECT` with the transforms as SQL) | Often the best rewrite: faster than any row engine. Translate expressions to T-SQL, not Python |
| Any other mix of delimited flat file and SQL sources, transforms (Lookup, Merge Join, Split, Union All, Aggregate, Sort, ...) and SQL or flat file destinations | `pandas_pipeline`: see [Data flows with transforms](#data-flows-with-transforms) | The default for a flow no row above fits |
| What is left (Excel or fixed-width sources, OLE DB Command, a Script Component, connected error outputs) | The rest of the flow in `pandas_pipeline`, that one step as `op: call_python` naming a function in your project; all pandas only when little else is left | JUDG; see the component table below |

Name each destination's asset after the table or file it writes. Downstream tasks depend on the destination assets.

### File-to-table copies

`object_store_copy_asset` (the library's one copy component) loads files into a SQL table when `dest_table` is set instead of `dest_url`. In wildcard mode every matched file's rows go into the table in one load.

| SSIS setting | `object_store_copy_asset` field |
|---|---|
| Destination connection manager | `table_url_env_var` naming `SSIS_CONN_<NAME>` (a SQLAlchemy URL), or `table_resource_key` for a registered database resource (`mssql_resource`) |
| Destination table (`OpenRowset`) | `dest_table`, `table_schema` |
| Keep or replace the rows; an idempotent reload | `table_if_exists`: `append` (the default; creates a missing table), `replace` (drop and recreate), `fail`, `upsert` + `table_upsert_keys` |
| A truncate or delete run before the data flow (Execute SQL Task) | `table_pre_sql`, when it targets the same table and runs right before the load |
| Column mapping (input column to external column) | `table_column_mapping` (`{file column: table column}`); unmapped file columns keep their names and are loaded too, so map every column or declare it. Columns the file does not feed get their default |
| Fast-load options (`TABLOCK`, `CHECK_CONSTRAINTS`, `KEEP_IDENTITY`, `KEEP_NULLS`, `FastLoadMaxInsertCommitSize`) | No field: `table_load_method` is `insert` (rows through `pandas.to_sql`); its other value, `redshift_copy`, is for Redshift only. Declare them `not preserved` |
| Flat File connection: delimiter, text qualifier, header rows to skip, column names in first row, code page, `RetainNulls` | `csv_delimiter`, `csv_quotechar`, `header_row` (the 0-based row holding the names; `null` when column names are not in the first row), `encoding` (the code page, e.g. `cp1252`), `row_delimiter`; `read_as_text: true` keeps values as text, as SSIS string columns do, and `null_value: ""` is `RetainNulls` true. `RetainNulls` false (empty field becomes the type's default): leave `null_value` out; JUDG for numeric columns |
| File path (and a Foreach File folder and spec) | `source_url`, `wildcard` |

## Data flows with transforms

`pandas_pipeline` runs a data flow as YAML: named steps, each with a `source` and `operations`. `polars_pipeline` takes the same shape for large files (its SQL functions are polars', not DuckDB's). Giving any step `op`, `depends_on` or a `parameters:` block turns on *pipeline mode*: steps run in order, see each other's row counts, and write several tables or files, each its own asset. Link every step to the ones it follows with `depends_on`: a step whose predecessor failed is then skipped, as with a Success constraint, while an unlinked step still runs.

**Every step visible.** `step_previews: true` shows, per step, the rows after every operation, the columns added and removed, and a few sample rows, in the asset's `<engine>/step_previews` metadata. The rows are stored in Dagster: set `step_preview_rows: 0` when the data is personal or confidential, and tell the user which you chose. `step_execution: op_per_step` gives every top-level step its own box, log and retries, and re-execution from the one that failed. `step_execution: asset_per_step` goes further: every top-level step is an asset of its own, `<asset_name>_steps/<step>`, so the asset graph shows the whole flow and one step can be materialized again from what the others stored; select it all with `+key:"<asset_name>"`. Leave both out unless the user wants that. It refuses a top-level step that runs when another has `Failed`, `Skipped` or `Completed`: put both inside one `if` or `foreach`, or stay with the default. Name each step after the component or task it comes from, and use `label:` on an operation for the same reason. Both options need `dagster-community-components` 0.10.316 in `pandas_pipeline` and `polars_pipeline`, and 0.10.318 in the others.

| SSIS | Step or operation |
|---|---|
| Flat File Source | `source: {kind: file, format: csv, path: "@env('X')", delimiter, quote_char, encoding: cp1252, read_as_text: true}`; `null_value: ""` when `RetainNulls` is true. `@env('X')` is read when the asset runs (pipeline mode) and fails when the variable is unset. Columns are matched by header name (SSIS: by position) and blank lines are skipped: declare. Column widths: an `assert` step with `length(<column>) <= <width>` per column fails the run as SSIS's truncation error does, and also catches short rows |
| OLE DB / ADO.NET Source | `source: {kind: sql, resource_key: <key>, query}` or `table`; `url_env_var` instead of `resource_key` for a URL in an environment variable |
| Derived Column, Data Conversion | `with_columns` `expressions: {column: <DuckDB SQL>}`; `CAST(x AS DECIMAL(19,4))` and `CAST(x AS DATE)` fail on bad text, as SSIS does (only `yyyy-mm-dd` dates are read). A DATE comes back as a date and time; when the table has no DATE type (SQLite in tests) follow with `python_expressions: {d: "df['d'].dt.date"}`. SSIS `TRIM` removes spaces only, so write `trim(x, ' ')`: plain `trim(x)` also strips non-breaking spaces. Every expression sees the incoming row. **A constant needs a cast, `"'new'::VARCHAR"`:** loading the YAML strips the quotes from a value that is only `'new'` |
| Conditional Split | One step per output, `source: {kind: ref, ref: <step>}` and a `filter`. The default output is `(<condition>) IS NOT TRUE`: plain `NOT (...)` loses the rows where the condition is NULL. SSIS fails the component on a NULL condition: declare it, or stop the run with `assert` |
| Multicast | Several steps with the same `ref` |
| Lookup | `lookup` (`right: {ref}`, `on_columns` or `left_on` / `right_on`, `columns_to_add`); the first reference row wins, comparison is exact, a NULL key never matches. `match_flag_column: found` tells the outputs apart (`filter` on `found` and `NOT found`); `on_no_match: error` fails the run |
| Merge Join | `join` (`right: {ref}`, `how`, `on_columns` or `left_on` / `right_on`). NULL keys match each other, as with `TreatNullsAsEqual` true; for false, `drop_nulls` on the keys first |
| Union All | `union` |
| Aggregate, Sort | `op: sql` over the step's rows (`self`): `SELECT Name, COUNT(*) AS N, AVG(Price) AS P FROM self GROUP BY Name ORDER BY N DESC, Name NULLS FIRST`. SSIS's Count all is `COUNT(*)`, Count is `COUNT(col)`; SSIS sorts NULLs first. `group_by` and `sort` do the simple cases |
| Join and aggregate of tables in one database | A `kind: sql` source with the join and `GROUP BY` in the query: simpler and faster. It is a rewrite, so say `reimplemented`: NULL keys no longer match, and grouping follows the database's collation (often case-insensitive) |
| Row Count into a variable | `@activity('<step>').output.rowCount` in a later step |
| OLE DB Destination | `{op: write, input: <step>, asset_key, kind: table, resource_key, table}`. Column names must be the table's: `rename` and `select` first. Rows are appended. A missing table is created, where SSIS fails: declare |
| Flat File Destination | `{op: write, input: <step>, asset_key, kind: csv, path, encoding, delimiter, quote_all, line_ending: crlf}`; a text qualifier means `quote_all: true`; `Overwrite` false is `mode: append` |
| Execute SQL Task between or after the flows | `{op: call_resource, resource_key, method: execute, kwargs: {query, params}}` with `:name` markers |
| Package parameter | `parameters: {batch_id: {type: int, default: "{{ env.BATCH_ID or 0 }}"}}` with the package's own default after `or`, read as `@pipeline().parameters.batch_id`; it is the asset's run config. The variable is read when the project loads, and without the `or` an unset one becomes NULL with no error. For a setting that must be present, `@int(env('BATCH_ID'))` in a `set_variable` step reads it at run time and fails when it is missing |
| `System::StartTime` | `current_localtimestamp()` in one early step, so every row has the same value |

Decimals become 64-bit floats between steps: declare it when values need more than 15 digits.

A tested example: a payments file, a lookup, two destinations and a log row that needs the row count.

```yaml
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: import_payments_package      # returns primary_step; the writes below are assets of their own
  parameters:
    run_no: {type: int, default: "{{ env.RUN_NO or 0 }}"}
  primary_step: posted
  steps:
    - id: payments
      source: {kind: file, format: csv, path: "@env('PAYMENTS_FILE')", delimiter: ";", encoding: cp1252, read_as_text: true}
      operations:
        - op: with_columns
          expressions:
            Amount: "CAST(Amount AS DECIMAL(19,4))"
            Source: "'bank file'::VARCHAR"
            RunNo: "@{pipeline().parameters.run_no}"
    - id: accounts
      source: {kind: sql, resource_key: ledger, query: "SELECT Iban, AccountId FROM Account"}
      operations: []
    - id: matched
      depends_on: [payments, accounts]
      source: {kind: ref, ref: payments}
      operations:
        - {op: lookup, right: {ref: accounts}, on_columns: [Iban], match_flag_column: known}
    - id: posted
      depends_on: [matched]
      source: {kind: ref, ref: matched}
      operations:
        - {op: filter, predicate: "known"}
        - {op: select, columns: [AccountId, Amount, Source, RunNo]}
    - id: unknown
      depends_on: [matched]
      source: {kind: ref, ref: matched}
      operations:
        - {op: filter, predicate: "NOT known"}
        - {op: select, columns: [Iban, Amount]}
    - {name: write_unknown, op: write, depends_on: [unknown], input: unknown, asset_key: unknown_accounts,
       kind: csv, path: "@env('UNKNOWN_FILE')", encoding: cp1252, quote_all: true, line_ending: crlf}
    - {name: write_posted, op: write, depends_on: [posted], input: posted, asset_key: payment,
       kind: table, resource_key: ledger, table: Payment}
    - name: log_import
      op: call_resource
      depends_on: [write_posted, write_unknown]
      resource_key: ledger
      method: execute
      kwargs:
        query: "INSERT INTO ImportLog (RunNo, Loaded) VALUES (:run_no, :loaded)"
        params: {run_no: "@pipeline().parameters.run_no", loaded: "@activity('posted').output.rowCount"}
```

`ledger` is a `SQLUrlResourceComponent` (`resource_key: ledger`, `connection_url_env_var: <the URL's variable>`) in its own `defs.yaml`. A job over the package selects every asset it writes.

## Data flow components

Identify a component by `componentClassID` (`Microsoft.OLEDBSource`, ...; format 6 uses GUIDs, and managed components such as ADO.NET are `Microsoft.ManagedComponentHost` with `UserComponentTypeName` naming the class). For a step you do have to write in Python:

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
| The same, shared by several components (SQL login) | One `mssql_resource` per connection manager (`resource_key: ssis_conn_<name>`, `host`, `port`, `database`, `username`, `password_env_var`, `driver: pyodbc`, `encrypt`, `trust_server_certificate`); components name it in `resource_key` (`sql_asset`, `dataframe_from_sql`, `dataframe_to_table`), `source_resource_key` / `destination_resource_key` (`sql_to_database_asset`), `table_resource_key` (`object_store_copy_asset`), `reference_resource_key` (`lookup`) | `mssql_resource` builds a SQL-login URL only: Windows authentication (`Integrated Security=SSPI`) stays a URL in `SSIS_CONN_<NAME>` with `trusted_connection=yes`. `sql_to_database_asset` needs a resource with a `connection_string`: `mssql_resource` has one, `sql_url_resource` does not. A resource key must be registered or the project does not load |
| Flat File / File / Excel connection manager | The stored path, overridable by `SSIS_FILE_<NAME>` | A `ConnectionString` property expression (usually a project parameter): evaluate it at run time |
| SMTP connection manager | `smtp_resource` or `SMTP_HOST` / `SMTP_PORT` | |
| FTP connection manager | `ftp_resource`; password `SSIS_FTP_<NAME>_PASSWORD` | |
| Project / package parameter | `dg.Config` field with the default, or `SSIS_PARAM_<NAME>` | Sensitive: always an environment variable, never a default |
| SSISDB environment | Environment variable values per Dagster deployment | Names in `.env.example`; values from the deployment's secrets |
| SQL Agent job schedule (`freq_type` 4 daily, 8 weekly with `freq_interval` days bitmask, 16 monthly day, 32 monthly relative; `freq_subday_type` 4 minutes, 8 hours; `active_start_time` HHMMSS) | `dg.ScheduleDefinition(cron_schedule=..., execution_timezone=<the server's zone>, default_status=STOPPED)` or `cron_schedule` (`cron_expression`, `execution_timezone`, `default_status: STOPPED`, `asset_keys` or `existing_job_name`) | Agent runs in the SQL Server host's local time: ask for its time zone. A step's retry attempts and interval become a `RetryPolicy`. Several steps in one job: a job over each package's assets in step order |
| Agent schedule details | Cron | `freq_type` 4 with `freq_interval` N > 1 (every N days) has no exact cron (`*/N` in the day field restarts each month): declare, or a daily schedule that skips by date. Weekly bitmask: 1 Sun, 2 Mon, 4 Tue, 8 Wed, 16 Thu, 32 Fri, 64 Sat. `freq_recurrence_factor` N > 1 (every N weeks / months): no exact cron, declare. `active_end_time` with a sub-day interval: an hour range (`*/15 8-17 * * *`). `freq_type` 1 (one time), 64 (when SQL Agent starts), 128 (when the CPU is idle): no schedule; name it in the report |
| Agent job steps (`@on_success_action` 1 quit with success, 3 next step, 4 go to step `@on_success_step_id`; `@on_fail_action` 2 quit with failure, 3 next, 4 go to step) | Default chain (each step goes on to the next on success, the job fails on a failure): one job over the packages' assets in step order. A step on failure, or a jump: `event_automation` (`when: [{type: run_status, status: FAILURE or SUCCESS, job_name: <first job>}]`, `then: [{type: launch_job, job_name: <next job>}]`; the launched job must be in the same code location) | A non-SSIS step (`@subsystem` TSQL, CmdExec, PowerShell): `sql_asset`, `shell_command_asset`, or a step in the same job. Declare a chain that cannot be one job |

## Components that differ from SSIS

Using these is fine; write the matching decision-record line.

| Component | Difference from SSIS | What to do |
|---|---|---|
| `sql_to_database_asset` | pandas inserts in chunks, not the bulk-load API; `column_mapping_mode` defaults to `rename_and_keep_all` | Set `column_mapping_mode: mapped_only`; pass fast-load options in `destination_options`; declare `ROWS_PER_BATCH`, `KILOBYTES_PER_BATCH`, `ORDER`, `FIRE_TRIGGERS` |
| `object_store_copy_asset` | Streams bytes; fsspec paths | The Dagster host needs the share or store |
| `sql_asset` | `sql_statements` commit once at the end by default | Set `commit_per_statement: true` so a later batch's failure does not roll back earlier ones, as in SSIS without a transaction; leave it off only when the package wraps the task in a transaction |
| `pandas_pipeline` | Expressions are DuckDB SQL; decimals pass between steps as floats; no fast load; column widths are not checked by themselves | Translate each expression; check widths with `assert`; declare the rest |
| `dataframe_transform_chain` | Expressions are pandas `eval`, with pandas NULL semantics | Translate each expression; use a callable step where NULL handling matters |
| `lookup` | Exact match on pandas values | Declare collation-sensitive partial-cache lookups |
| `scd_type_2` | Uses the database's current time for start and end dates | Declare it (the wizard used `System::StartTime`) |
| `email_send_asset` | Sends through `smtp_resource`; Windows authentication is not reproduced | Declare it |
| `shell_command_asset` | Runs on the Dagster host | The host needs the executable and paths |
| `ssis_workspace` | Runs the deployed package in SSISDB (tier 1) | Parameters through `package_overrides`; nothing is rewritten |
| `sql_to_database_asset` `destination_options.keep_identity` | From library 0.10.309, turns on `IDENTITY_INSERT` only when the table has an identity column, and otherwise loads the values as given, as SSIS does. Before that, error 8106 on a table without one | Set it from `FastLoadKeepIdentity` with library 0.10.309 or later; on an older one, only for a table with an identity column |
| `sql_asset` `return_rows: single` | No rows gives None with a warning; SSIS fails the task | Declare, or keep the task in Python |
| `dataframe_transform_chain` `conditional_split` / `lookup` | Every case is evaluated on every row; a NULL key matches a NULL reference key | Guard NULLs in the case callable; drop NULL join keys before the lookup step |
| `fsspec_delete_asset` | Succeeds when nothing matched unless `fail_if_missing: true`; keeps folders that were already empty | `fail_if_missing: true` for DeleteFile; declare DeleteDirectory leftovers |
| `email_send_asset` `priority` | Lower-case `high` / `normal` / `low` (SSIS writes `High`, `Normal`, `Low`) | Map the value |
| `python_callable_job` `schedule` | Has no time-zone field | Leave `schedule` unset and add a `cron_schedule` with `existing_job_name` and `execution_timezone` |
| `cron_schedule` on a partitioned job | `execution_timezone` is ignored when partitioned | Set `partition_timezone` to the Agent server's zone |
| `mssql_resource` | SQL login only | Windows authentication stays a URL in an env var |

## Known differences that apply to every package

Data flows run in one process with pandas or SQL, not SSIS's buffer engine (memory holds every row of a flow at once), and with no error-row redirection; independent tasks in one asset run one after another; transactions, checkpoints and logging providers are not reproduced; string comparisons in Python use code points, not the Windows locale; schedules start stopped; SSISDB's execution history does not migrate.
