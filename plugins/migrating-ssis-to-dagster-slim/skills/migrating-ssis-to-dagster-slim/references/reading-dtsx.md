# Reading SSIS project files

Everything is XML (or a zip of XML). Read it as text; never run the package. Element names below drop the namespace prefix where it does not matter (`DTS:` is `www.microsoft.com/SqlServer/Dts`).

## Contents

- [Project files](#project-files)
- [A package](#a-package)
- [Tasks](#tasks)
- [Data flows](#data-flows)
- [Connection managers and parameters](#connection-managers-and-parameters)
- [SSISDB environments and SQL Agent jobs](#ssisdb-environments-and-sql-agent-jobs)

## Project files

| File | What it holds |
|---|---|
| `*.dtproj` | The SSDT project: the package list (entry points marked), project connection managers, project parameters (in the manifest) |
| `*.dtsx` | One package |
| `*.conmgr` | One project-level connection manager (`DTS:ConnectionManager` with `DTS:ObjectName`, `DTS:DTSID`, `DTS:CreationName` such as `OLEDB`, `ADO.NET:...`, `FLATFILE`, `SMTP`, `FTP`, `FILE`, `EXCEL`) |
| `Project.params` | Project parameters (`SSIS:Parameter` with `Name`, and `Properties`: `Value`, `DataType`, `Required`, `Sensitive`) |
| `*.ispac` | A zip of the deployed project: the same files plus `@Project.manifest`. Unzip it into a new empty folder and read the files |

Package-level references to a project connection manager use its `DTSID` (`{B7D3...}`), sometimes with `:external` appended in data flows: resolve them against the `.conmgr` files.

## A package

```
DTS:Executable  (DTS:ExecutableType="Microsoft.Package", DTS:ObjectName, PackageFormatVersion property, DTS:MaxErrorCount)
  DTS:ConnectionManagers / DTS:ConnectionManager     package-level connections
  DTS:PackageParameters / DTS:PackageParameter       package parameters
  DTS:Variables / DTS:Variable                       DTS:Namespace (User), DTS:ObjectName, DTS:VariableValue (DTS:DataType), DTS:EvaluateAsExpression + DTS:Expression
  DTS:Executables / DTS:Executable                   tasks and containers (containers nest DTS:Executables again)
  DTS:PrecedenceConstraints / DTS:PrecedenceConstraint   DTS:From, DTS:To, DTS:Value, DTS:EvalOp, DTS:Expression, DTS:LogicalAnd
  DTS:EventHandlers / DTS:EventHandler               DTS:EventName (OnError, ...), with its own Variables, Executables, PrecedenceConstraints
```

Every executable has `DTS:refId` (its path, `Package\Load Files\Import File`: use it, with `/`, as the path id), `DTS:ObjectName`, `DTS:ExecutableType` (format 8: `Microsoft.ExecuteSQLTask`, `Microsoft.Pipeline`, `Microsoft.ScriptTask`, `Microsoft.ExecutePackageTask`, `Microsoft.FileSystemTask`, `Microsoft.FtpTask`, `Microsoft.SendMailTask`, `Microsoft.ExecuteProcess`, `Microsoft.ExpressionTask`, `STOCK:SEQUENCE`, `STOCK:FORLOOP`, `STOCK:FOREACHLOOP`; format 6 uses assembly-qualified names, such as `Microsoft.SqlServer.Dts.Tasks.ExecuteSQLTask.ExecuteSQLTask, ...`), `DTS:Disabled`, `DTS:MaxErrorCount`, `DTS:FailPackageOnFailure`, `DTS:PropertyExpression` children (`DTS:Name` is the property, the text is the expression), and `DTS:ObjectData` with the task's own settings.

Text is XML-escaped: `&#10;` is a newline, `&lt;&gt;` is `<>`. Unescape before you copy SQL into the spec.

## Tasks

Inside `DTS:ObjectData`:

| Task | Element and attributes |
|---|---|
| Execute SQL | `SQLTask:SqlTaskData`: `SQLTask:Connection` (DTSID), `SQLTask:SqlStatementSource`, `SQLTask:SqlStatementSourceType` (DirectInput, FileConnection, Variable), `SQLTask:ResultType` (ResultSetType_None, _SingleRow, _Rowset, _XML), `SQLTask:IsStoredProc`, `SQLTask:TimeOut`; children `SQLTask:ParameterBinding` (`ParameterName` 0, 1, ... for OLE DB or `@name`, `DtsVariableName`, `ParameterDirection`) and `SQLTask:ResultBinding` (`ResultName`, `DtsVariableName`) |
| Data Flow | `pipeline` with `components`, `paths` (below) |
| Script Task | `ScriptProject` (`Language`, `ReadOnlyVariables`, `ReadWriteVariables`) with `ProjectItem Name="ScriptMain.cs"` (or `.vb`) holding the source in CDATA |
| Execute Package | `ExecutePackageTask`: `UseProjectReference`, `PackageName`, `ExecuteOutOfProcess`; `ParameterAssignment` children (`ParameterName`, `BindedVariableOrParameterName`) |
| File System | `FileSystemData`: `TaskOperationType` (CopyFile, MoveFile, DeleteFile, RenameFile, CreateDirectory, ...), `TaskSourcePath`, `TaskDestinationPath`, `TaskOverwriteDestFile`, `TaskIsSourceVariable`, `TaskIsDestinationVariable` |
| FTP | `FtpData`: `ConnectionName`, `Operation` (Send, Receive, DeleteRemote, ...), `LocalPath`, `RemotePath`, `OverwriteDestination`, `IsTransferAscii`, `IsLocalPathVariable`, `IsRemotePathVariable` |
| Send Mail | `SendMailTask:SendMailTaskData`: `SMTPServer` (DTSID), `From`, `To`, `CC`, `BCC`, `Subject`, `Priority`, `MessageSourceType`, `MessageSource`, `FileAttachments` |
| Execute Process | `ExecuteProcessData`: `Executable`, `Arguments`, `WorkingDirectory`, `SuccessValue`, `FailTaskIfReturnCodeIsNotSuccessValue`, `TimeOut`, `StandardInputVariable`, `StandardOutputVariable` |
| Expression Task | `ExpressionTask`: `Expression` (an assignment, `@[User::X] = ...`) |
| For Loop | Attributes on the executable: `InitExpression`, `EvalExpression`, `AssignExpression` |
| Foreach Loop | `DTS:ForEachEnumerator` (`DTS:CreationName`: `Microsoft.ForEachFileEnumerator`, `...ADOEnumerator`, `...ForEachFromVariableEnumerator`, `...ForEachItemEnumerator`, ...) with its `DTS:ObjectData` (`FEFEProperty` Folder, FileSpec, FileNameRetrievalType, Recurse) and property expressions; `DTS:ForEachVariableMappings` (`DTS:ValueIndex`, `DTS:VariableName`) |

Attribute names vary slightly between SSDT versions; when one is missing, search the task's XML for the property name rather than guess.

## Data flows

```
pipeline
  components / component      refId (Package\Data Flow\Component name), name, componentClassID, contactInfo
    properties / property     name="OpenRowset" (table), "SqlCommand", "AccessMode", "FastLoadOptions", "FastLoadMaxInsertCommitSize", "ParameterMapping", ...
    connections / connection  connectionManagerID or connectionManagerRefId
    inputs / input            inputColumns / inputColumn (lineageId of the upstream column, cachedName, externalMetadataColumnId), externalMetadataColumns
    outputs / output          outputColumns / outputColumn (name, lineageId, dataType, length, precision, scale, externalMetadataColumnId), isErrorOut
  paths / path                startId (an output refId), endId (an input refId)
```

- **Component type.** `componentClassID` is `Microsoft.OLEDBSource`, `Microsoft.OLEDBDestination`, `Microsoft.FlatFileSource`, `Microsoft.DerivedColumn`, `Microsoft.ConditionalSplit`, `Microsoft.Lookup`, `Microsoft.MergeJoin`, `Microsoft.UnionAll`, `Microsoft.Aggregate`, `Microsoft.Sort`, `Microsoft.DataConvert`, `Microsoft.Multicast`, `Microsoft.RowCount`, `Microsoft.SCD`, `Microsoft.OLEDBCommand`, `Microsoft.Pivot`, `Microsoft.Unpivot`, ... Format 6 uses GUIDs (OLE DB Source `{165A526D-D5DE-47FF-96A6-F8274C19826B}`, OLE DB Destination `{4ADA7EAA-136C-4215-8098-D7A7C27FC0D1}`, Data Conversion `{62B1106C-7DB8-4EC8-ADD6-4C664DFFC54A}`, Derived Column `{49928E82-9C4E-49F0-AABE-3812B82707EC}`); for other GUIDs read `contactInfo` (its first part names the component). Managed components (`Microsoft.ManagedComponentHost`) are named by the `UserComponentTypeName` property: ADO.NET source (`DataReaderSourceAdapter`), ADO.NET destination, Script Component, ODBC.
- **Column mapping.** A destination input column's name is the upstream column (`cachedName`); the table column it writes is the external column its `externalMetadataColumnId` points to. A destination external column that no input points to is not written (it gets its default or NULL).
- **Expressions.** Derived Column and Conditional Split keep `FriendlyExpression` (readable, `[Column]` names) and `Expression` (lineage ids, `#{...}`): translate the friendly one.
- **Lookup.** `SqlCommand` (reference query), `CacheType` (0 full, 1 partial, 2 none), `ConnectionType` (1: a Cache connection manager, not a query: JUDG), join columns via `JoinToReferenceColumn` on input columns, returned columns via `CopyFromReferenceColumn` on output columns. No-match handling takes two properties: `NoMatchBehavior` 1 sends unmatched rows to the *Lookup No Match Output*; 0 treats them as errors, and then the match output's error row disposition decides: `FailComponent` (the default) fails, `IgnoreFailure` passes the row on with NULL lookup columns, `RedirectRow` sends it to the error output.
- **Other component properties** the rewrite needs:

| Component | Properties |
|---|---|
| OLE DB Source | `AccessMode` 0 table (`OpenRowset`), 1 table name from a variable (`OpenRowsetVariable`), 2 SQL command (`SqlCommand`), 3 SQL from a variable (`SqlCommandVariable`); `ParameterMapping` (`"Parameter0:Input",{variable GUID};...`) |
| OLE DB Destination | `AccessMode` 0 table, 1 table from a variable, 2 SQL command, 3 fast load, 4 fast load from a variable; `FastLoadOptions` (`TABLOCK,CHECK_CONSTRAINTS,ROWS_PER_BATCH=n`), `FastLoadKeepIdentity`, `FastLoadKeepNulls`, `FastLoadMaxInsertCommitSize`. ADO.NET destination: `TableOrViewName`; SQL Server Destination: `BulkInsertTableName` |
| Flat File Source / Destination | Source: `RetainNulls`, `FileNameColumnName`; the connection's `DTS:DataRowsToSkip` (after the header). Destination: `Overwrite` (false appends), `Header` (extra text, written before the rows) |
| Excel Source | `AccessMode` 0 sheet (`OpenRowset`, `Sheet1$`), 2 SQL command; `HDR=NO` in the connection's extended properties means no header row (columns `F1`, `F2`, ...) |
| Conditional Split | Per output: `Expression` / `FriendlyExpression`, `EvaluationOrder`, `IsDefaultOut` |
| Merge Join | `JoinType` 0 full, 1 left, 2 inner; `NumKeyColumns`; `TreatNullsAsEqual`; keys from the inputs' sort key positions |
| Sort | Per input column: `NewSortKeyPosition` (order; negative is descending), `NewComparisonFlags` (ignore case, ...); `EliminateDuplicates` |
| Aggregate | Per output column: `AggregationType` 0 group by, 1 count, 2 count all, 3 count distinct, 4 sum, 5 average, 6 minimum, 7 maximum; `AggregationColumnId` |
| Data Conversion | Per output column: `SourceInputColumnLineageID`, data type, length, precision, scale |
| Row Count | `VariableName` |
| Pivot | Per input column: `PivotUsage` 0 pass through, 1 set key, 2 pivot key, 3 pivot value; per output column: `PivotKeyValue`; `PassThroughUnmatchedPivotKeys` |
| Slowly Changing Dimension | `SqlCommand` (the dimension query), `CurrentRowWhere`, per input column `ColumnType` 1 business key, 2 changing, 3 historical, 4 fixed; `FailOnFixedAttributeChange`, `EnableInferredMember`, `UpdateChangingAttributeHistory`; outputs named *Unchanged*, *New*, *Fixed Attribute*, *Changing Attribute Updates*, *Historical Attribute Inserts*, *Inferred Member Updates* |
| OLE DB Command | `SqlCommand` with `?` markers; input columns map to `Param_0`, `Param_1`, ... external columns |
- **Error outputs.** An output with `isErrorOut="true"` that a path leaves from is a redirected error output: a decision-record line.

## Connection managers and parameters

- A connection manager's `DTS:ConnectionString` holds server (`Data Source`), database (`Initial Catalog`), provider and authentication (`Integrated Security=SSPI` or `User ID`). Record those, never `Password=`.
- A `DTS:PropertyExpression DTS:Name="ConnectionString"` (often `@[$Project::Cmgr_DW]`) means the string comes from a parameter at run time: the environment variable replaces both.
- A flat file connection's `DTS:FlatFileColumns` list the columns with `DTS:ColumnDelimiter`, `DTS:DataType`, `DTS:TextQualified`, `DTS:ColumnWidth` (fixed width); the connection holds `DTS:Format` (Delimited, FixedWidth, RaggedRight), `DTS:HeaderRowsToSkip`, `DTS:DataRowsToSkip`, `DTS:ColumnNamesInFirstDataRow`, `DTS:CodePage`, `DTS:TextQualifier` (`<none>` for none), `DTS:Unicode` (UTF-16). A File connection's `FileUsageType` 0 existing file, 1 create file, 2 existing folder, 3 create folder.
- Parameter `DataType` is a TypeCode: 3 Boolean, 6 Int16, 9 Int32, 11 Int64, 14 Double, 15 Decimal, 16 DateTime, 18 String.
- Variable `DTS:DataType`: 3 Int32, 7 DateTime, 8 String, 11 Boolean, 13 Object, 20 Int64, plus others; an Object variable usually holds a full result set.

## SSISDB environments and SQL Agent jobs

- An environment script (SSMS: Integration Services Catalogs > SSISDB > folder > Environments > Properties > Script) has `catalog.create_environment` (name, folder), `catalog.create_environment_variable` (`@variable_name`, `@sensitive`, `@data_type`, `@value`), and `catalog.set_object_parameter_value` with `@value_type=N'R'` (the parameter takes the environment variable named in `@parameter_value`). Record names and which parameter each feeds; never copy a sensitive `@value`.
- A SQL Agent job script has `sp_add_job`, `sp_add_jobstep` (`@subsystem=N'SSIS'`, `@command` naming the package path in SSISDB, the environment reference, parameter overrides `/Par`, `@retry_attempts`, `@retry_interval`), and `sp_add_schedule` / `sp_add_jobschedule` (`@freq_type`, `@freq_interval`, `@freq_subday_type`, `@freq_subday_interval`, `@freq_relative_interval`, `@active_start_time` as HHMMSS). Agent runs in the SQL Server host's local time zone.
