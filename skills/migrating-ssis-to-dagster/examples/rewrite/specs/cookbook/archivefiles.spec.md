# SSIS package `ArchiveFiles`: rewrite spec

Source: `cookbook/ArchiveFiles.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Parameters

| Name | Type | Default |
|---|---|---|
| `$Project::Cmgr_DW` | 8 | "Data Source=.;Initial Catalog=AdventureWorksLTDW2016;Provider=SQLNCLI11.1;Integrated Security=SSPI;" |
| `$Project::InboundFolder` | 8 | "C:\\SSIS2016Cookbook\\Inbound" |
| `$Project::ArchiveFolder` | 8 | "C:\\SSIS2016Cookbook\\Archive" |
| `$Project::SmtpPassword` | 8 |  |

## Variables

| Name | Type | Default | Expression |
|---|---|---|---|
| `User::CurrentFile` | 8 |  |  |
| `User::FileCount` | 3 | 0 |  |
| `User::Day` | 3 | 0 |  |

## Tasks and data flow components (6)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `For Each Inbound File` | ForEach |  |  |  |  | external: moves or deletes files |
| `For Each Inbound File/Count File` | Expression | `For Each Inbound File` |  |  |  |  |
| `For Each Inbound File/Move to Archive` | FileSystem | `For Each Inbound File` |  |  |  | external: moves or deletes files |
| `Keep Three Days` | ForLoop |  |  |  |  |  |
| `Keep Three Days/Purge Log Day` | ExecuteSQL | `Keep Three Days` | cmgr_DW |  |  |  |
| `Record Archive` | ExecuteSQL |  | cmgr_DW |  |  |  |

### `For Each Inbound File` (ForEach)

```
{
 "properties": {
  "enumerator": "Microsoft.ForEachFileEnumerator",
  "enumerator_expressions": {
   "Directory": "@[$Project::InboundFolder]"
  },
  "enum": {
   "Folder": "C:\\SSIS2016Cookbook\\Inbound",
   "FileSpec": "*.csv",
   "FileNameRetrievalType": "0",
   "Recurse": "0"
  },
  "mappings": [
   [
    0,
    "User::CurrentFile"
   ]
  ]
 },
 "description": "Foreach Loop Container"
}
```

### `For Each Inbound File/Count File` (Expression)

```
{
 "properties": {
  "Expression": "@[User::FileCount] = @[User::FileCount] + 1"
 },
 "description": "Expression Task"
}
```

### `For Each Inbound File/Move to Archive` (FileSystem)

```
{
 "properties": {
  "TaskOperationType": "MoveFile",
  "TaskSourcePath": "User::CurrentFile",
  "TaskIsSourceVariable": "True",
  "TaskDestinationPath": "{F0CCF925-90B9-5C1A-99CD-184D364C8633}",
  "TaskOverwriteDestFile": "True",
  "_element": "FileSystemData"
 },
 "description": "File System Task"
}
```

### `Keep Three Days` (ForLoop)

```
{
 "properties": {
  "InitExpression": "@Day = 1",
  "EvalExpression": "@Day <= 3",
  "AssignExpression": "@Day = @Day + 1"
 },
 "description": "For Loop Container"
}
```

### `Keep Three Days/Purge Log Day` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "cmgr_DW",
  "SqlStatementSource": "DELETE FROM EtlLog WHERE DaysOld = ?",
  "results": [],
  "params": [
   {
    "name": "0",
    "variable": "User::Day",
    "direction": "Input",
    "dtype": "3",
    "size": "-1"
   }
  ]
 },
 "description": "Execute SQL Task"
}
```

### `Record Archive` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "cmgr_DW",
  "SqlStatementSource": "INSERT INTO EtlLog (BatchId, Step, RowsAffected) VALUES (0, 'ArchiveFiles', ?)",
  "results": [],
  "params": [
   {
    "name": "0",
    "variable": "User::FileCount",
    "direction": "Input",
    "dtype": "3",
    "size": "-1"
   }
  ]
 },
 "description": "Execute SQL Task"
}
```

## Order

- `Keep Three Days` runs after `For Each Inbound File` (Success)
- `Record Archive` runs after `Keep Three Days` (Success and when @[User::FileCount] > 0)
- `For Each Inbound File/Move to Archive` runs after `For Each Inbound File/Count File` (Success)

## Texts to keep verbatim

`Keep Three Days/Purge Log Day#sql` (sql):

```
DELETE FROM EtlLog WHERE DaysOld = ?
```

`Record Archive#sql` (sql):

```
INSERT INTO EtlLog (BatchId, Step, RowsAffected) VALUES (0, 'ArchiveFiles', ?)
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `cmgr_DW` | OLEDB | `SSIS_CONN_CMGR_DW` |

## Objects the header docstring must account for

- `For Each Inbound File` (container): ForEach
- `For Each Inbound File/Count File` (task): Expression inside For Each Inbound File
- `For Each Inbound File/Move to Archive` (task): FileSystem inside For Each Inbound File
- `Keep Three Days` (container): ForLoop
- `Keep Three Days/Purge Log Day` (task): ExecuteSQL inside Keep Three Days
- `Record Archive` (task): ExecuteSQL
- `cmgr_DW` (connection manager): OLEDB connection, read from `SSIS_CONN_CMGR_DW`

## Must be preserved

- SSISDB environment `Dev` sets `$Project::InboundFolder` from `InboundFolder` ('C:\\Data\\Dev\\Inbound'), `$Project::SmtpPassword` from `SmtpPassword` (sensitive)
- parameters keep their names and defaults (run config); a sensitive one is read from the environment
- the order the precedence constraints give, and their outcomes (Success, Failure, Completion, expressions)

## Acceptable differences

- asset keys, groups and module layout are yours
- a data flow's components may be folded into one asset
- tasks a container could run in parallel may run in parallel or in order
- the converter's runtime (SSIS expression evaluation, buffers, dry run) need not be reproduced
- transactions, checkpoints and SSIS logging providers are replaced by Dagster's run log and re-execution: say so if the package used them

## The header must also say how it kept

- `Record Archive` runs after `Keep Three Days` on Success and when @[User::FileCount] > 0

## Inferred (not facts)

- *inferred*: SQL Agent schedules are not in the packages: the package has no schedule unless the user gives one

## What the converter does with this unit today

Disposition `converted`; stubbed: none; degraded: none; assets: `archivefiles`.
