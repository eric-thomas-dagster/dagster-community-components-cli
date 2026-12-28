# Behaviour rules for hand-written tasks and data flows

What plain Python must reproduce when a task or data flow is not on a component. These are the rules the full edition's runtime applies and its tests check; where SSIS itself is unclear the rule says so. A rule you do not keep is a decision-record line.

## Contents

- [System variables, variables and parameters](#system-variables-variables-and-parameters)
- [Execute SQL](#execute-sql)
- [File System Task](#file-system-task)
- [FTP Task](#ftp-task)
- [Send Mail](#send-mail)
- [Execute Process and Execute Package](#execute-process-and-execute-package)
- [Data flow components](#data-flow-components)
- [Dry run](#dry-run)

## System variables, variables and parameters

| SSIS | Python |
|---|---|
| `System::StartTime`, `System::ContainerStartTime` | One `datetime.now()` taken when the package run starts, reused on every read |
| `System::PackageName`, `System::TaskName`, `System::MachineName`, `System::UserName` | Literal, the running task's name, `socket.gethostname()`, `os.environ["USERNAME"]` |
| `System::ExecutionInstanceGUID`, `System::ServerExecutionID` | `context.run_id` |
| `System::SourceName`, `System::ErrorCode`, `System::ErrorDescription` (in a handler) | The executable that raised the event, `-1`, `str(error)`; reset after each handler |
| `System::Propagate` | True at the start of each handler; False stops the bubbling at that level |

- Variables live in one dict per package run: container scoping is flattened. Two variables with the same name in different containers: rename one and declare it.
- An expression variable (`EvaluateAsExpression`) is evaluated on every read, not once.
- A parameter's value is, first to last: the Execute Package assignment or run config, then `SSIS_PARAM_<NAME>`, then the default. Parameters are read-only during the run.
- An Object variable holding a full result set is a list of row dicts.

## Execute SQL

- **Batches.** Split the statement on lines holding only `GO` (`^\s*GO\s*;?\s*$`, any case); drop empty batches.
- **Parameters.** OLE DB `?` markers become `:p0`, `:p1`, ... in order, skipping markers inside quotes and `--` comments; ADO.NET `@name` becomes `:name`. Values are the bound variables as they are when the task starts. Output and return directions, and `ResultType` XML: no plain translation (JUDG).
- **SingleRow.** The first row of the last batch that returns rows. No row: the task **fails** (SSIS: "the single row result set is specified, but no rows were returned"). `ResultName` is a column name (match case-insensitively) or an ordinal (`0`, `1`, ...).
- **Full result set.** A list of row dicts in the Object variable; a Foreach ADO enumerator iterates its rows as lists in column order.
- **Statement source.** `SqlStatementSourceType` Variable: the variable's value; FileConnection: the file's text (`encoding="utf-8-sig"`, or its code page).
- **Commit.** Without a transaction SSIS commits each batch as it runs; the full edition's runtime runs all batches in one transaction. Commit per batch to match SSIS, or declare the difference.
- **`IsStoredProc`.** The statement is sent as written; for a non-SQL Server ADO.NET provider write the call out.

## File System Task

Paths come from the file connection's stored path (overridable by `SSIS_FILE_<CM>`), its `ConnectionString` property expression, or a variable when `IsSourcePathVariable` / `IsDestinationPathVariable` is true.

| Operation | Rule |
|---|---|
| CopyFile, MoveFile | A folder destination gets the source's file name. An existing destination with `OverwriteDestination` false fails **before** anything is copied or moved. Copy keeps timestamps (`shutil.copy2`) |
| RenameFile | A move to the exact destination path; same overwrite rule |
| DeleteFile | A missing file fails |
| CreateDirectory | Creates parents. An existing folder with `UseDirectoryIfExists` false fails |
| DeleteDirectory | Removes the whole tree |
| DeleteDirectoryContent | Removes everything inside; the folder stays |
| CopyDirectory, MoveDirectory | Into `<destination>/<source folder name>`; an existing target without overwrite fails |
| SetAttributes | Windows only: JUDG |

## FTP Task

- Plain FTP (the SSIS FTP connection has no TLS): server, port (21), user (`anonymous` when empty), `UsePassiveMode`; the password from `SSIS_FTP_<CM>_PASSWORD`.
- **Send:** the local path may hold wildcards; each matching file goes to `<remote folder>/<file name>`.
- **Receive:** the remote path is `<folder>/<spec>`, the spec matched against file names with wildcards. A local file that exists with `OverwriteFileAtDest` false fails.
- **Other operations:** DeleteRemote, MakeDirRemote, RemoveDirRemote, DeleteLocal, MakeDirLocal, RemoveDirLocal.
- `IsTransferAscii`: ASCII mode, so received text files get Windows (CRLF) line endings; otherwise binary.

## Send Mail

- Recipients (`To`, `CC`, `BCC`) are separated by `;`: split them; BCC goes in the SMTP envelope only, never a header. `FileAttachments` are separated by `|`.
- `MessageSourceType`: DirectInput (the text), FileConnection (the file's text), Variable (its value).
- `Priority` High is `X-Priority: 1`, Low `5`; Normal adds no header.
- SMTP host from `SMTP_HOST`, else the connection's `SmtpServer`; port 25; STARTTLS when the connection has `EnableSsl`; log in only when a user is configured. `UseWindowsAuthentication` is not reproduced: declare it.

## Execute Process and Execute Package

- **Execute Process:** `Executable` plus `Arguments` (split the Windows way, no shell), `WorkingDirectory`, `TimeOut` in seconds (0: none). A return code other than `SuccessValue` fails the task unless `FailTaskIfReturnCodeIsNotSuccessValue` is false. `StandardInputVariable` feeds stdin; `StandardOutputVariable` / `StandardErrorVariable` receive the text. Decode output in the process's code page (`errors="replace"` as the fallback).
- **Execute Package (project reference):** each `ParameterAssignment` sets the child parameter to the parent variable's or parameter's value when the task starts; the child runs inline in the same run, and its failure is the task's failure, which then follows the parent's constraints and MaximumErrorCount. `ExecuteOutOfProcess` is not reproduced.

## Data flow components

Read every column as `object` and turn `NaN` / `NaT` / `pd.NA` into `None` before applying SSIS expressions, so NULL means `None` everywhere.

| Component | Rule |
|---|---|
| OLE DB / ADO.NET Source | Match the query's columns to the output columns case-insensitively; a missing column fails. The number of `?` markers must equal the mapped parameters |
| Flat File Source | Column delimiter from the first column (the last column's delimiter is the row delimiter); `TextQualifier` `<none>`: no quoting. Skip `HeaderRowsToSkip` lines, then the header row when `ColumnNamesInFirstDataRow`, then `DataRowsToSkip` rows. A row with too few columns loads since SQL Server 2012, the missing ones empty (`AlwaysCheckForRowDelimiters`, on by default); it failed before that, or with the property off. Encoding: `Unicode` true is UTF-16; code page 1252 `cp1252`, 65001 `utf-8`, 1200 `utf-16`, 20127 `ascii`, 28591 `latin-1`, else `cp<n>`. `RetainNulls` true: an empty field is NULL; false: `""` for strings, `0` for numbers, NULL for dates and Booleans. Then cast to each output column's type. Fixed width: `read_fwf` with the column widths |
| Excel Source | Sheet name without `$` and quotes; `HDR=NO`: columns `F1`, `F2`, ... |
| Derived Column | Every expression sees the incoming row, not its siblings' results. The result is cast to the column's type; a string longer than its length is a truncation error (fails unless the error disposition ignores it) |
| Data Conversion | A new column per conversion. A string longer than its length fails; `DT_NUMERIC` quantizes to its scale, `DT_CY` to 4 |
| Conditional Split | Cases in `EvaluationOrder`; a row goes to the first true case, else the default output; a NULL result fails the component |
| Lookup (full cache) | Read the reference query once; the first row per key wins; equality is exact and case-sensitive; a NULL key never matches. No match: fail, ignore (lookup columns NULL), or a no-match / error output |
| Merge Join | `JoinType` 0 full, 1 left, 2 inner. `TreatNullsAsEqual` true (the default): NULL keys match each other; false on an inner join: rows with a NULL key drop out. SSIS emits rows in key order; pandas does not: sort when order matters |
| Union All | Columns by the output mapping; an input without a column gives NULL |
| Aggregate | NULL group keys form one group. Count and count distinct skip NULLs; count all counts rows; sum, average, min and max of no non-NULL value are NULL. With no group-by column and no input rows: one row, counts 0 and the rest NULL |
| Sort | Keys by `NewSortKeyPosition`, stable, NULLs first; `EliminateDuplicates` keeps the first row per key; comparison flags and the Windows locale are not applied: declare |
| Row Count | The variable is written when the data flow ends; an expression in the same flow sees the value from before it |
| OLE DB Command | The statement once per row, `?` bound to `Param_0`, `Param_1`, ..., all rows in one transaction |
| Slowly Changing Dimension | Compare with the current rows (`SqlCommand` plus `CurrentRowWhere`) on the business keys. No match: New output. A fixed column changed: fail when `FailOnFixedAttributeChange`, else the Fixed output. A historical column changed: Historical output (only that one, in the full edition's runtime; `scd_type_2` also updates the changing columns), else a changing column changed: Changing output; else Unchanged. Inferred members: JUDG |
| OLE DB / ADO.NET / SQL Server Destination | Map input columns to external columns; table from a variable when the access mode says so; append; `FastLoadMaxInsertCommitSize` as the chunk size. On SQLite in tests, store `Decimal` as float |
| Flat File Destination | Delimiter and qualifier from the connection (a qualifier quotes every field), NULL written as an empty field, row delimiter CRLF unless the connection says otherwise; the header row only when the file is overwritten or new; `Overwrite` false appends |
| Excel Destination | Rows go under the sheet's existing rows (the sheet is rewritten); sheet name without `$` |
| Error outputs | Not populated except the Lookup's no-match rows; a row-level error fails the component |

## Dry run

The full edition gives every component that opens a connection `dry_run: "{{ env.SSIS_DRY_RUN == '1' }}"`, and its hand-written functions log what they would do when `SSIS_DRY_RUN=1` (an Execute SQL full result set becomes `[]`, a missing source file an empty frame). A smoke test then materializes every asset with no system reachable; only an `SSIS-CAVEAT` stub may fail. Worth copying for a large estate.
