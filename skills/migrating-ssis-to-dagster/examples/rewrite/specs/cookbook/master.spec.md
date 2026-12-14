# SSIS package `Master`: rewrite spec

Source: `cookbook/Master.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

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
| `User::BatchId` | 3 | 0 |  |

## Tasks and data flow components (5)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Get Vendor Files` | Ftp |  |  |  |  | external: uses an FTP server |
| `New Batch Id` | Expression |  |  |  |  |  |
| `Run LoadProducts` | ExecutePackage |  |  |  |  | external: runs another package (materialize it with that package's unit) |
| `Run ArchiveFiles` | ExecutePackage |  |  |  |  | external: runs another package (materialize it with that package's unit) |
| `Compress Archive` | ExecuteProcess |  |  |  |  | inactive (disabled); external: runs a program |

### `Get Vendor Files` (Ftp)

```
{
 "properties": {
  "ConnectionName": "{DC6D71D1-2057-532B-9551-AF9CBBEFC5E7}",
  "TaskOperationType": "Receive",
  "TaskLocalPath": "Inbound",
  "TaskRemotePath": "/outbound/Products*.csv",
  "TaskOverwriteDest": "True",
  "_element": "FtpData"
 },
 "description": "FTP Task"
}
```

### `New Batch Id` (Expression)

```
{
 "properties": {
  "Expression": "@[User::BatchId] = (DT_I4)(YEAR(GETDATE()) * 10000 + MONTH(GETDATE()) * 100 + DAY(GETDATE()))"
 },
 "description": "Expression Task"
}
```

### `Run LoadProducts` (ExecutePackage)

```
{
 "properties": {
  "UseProjectReference": "True",
  "PackageName": "LoadProducts.dtsx",
  "assignments": [
   {
    "ParameterName": "BatchId",
    "BindedVariableOrParameterName": "User::BatchId"
   }
  ]
 },
 "description": "Execute Package Task"
}
```

### `Run ArchiveFiles` (ExecutePackage)

```
{
 "properties": {
  "UseProjectReference": "True",
  "PackageName": "ArchiveFiles.dtsx"
 },
 "description": "Execute Package Task"
}
```

### `Compress Archive` (ExecuteProcess)

```
{
 "properties": {
  "Executable": "C:\\Program Files\\7-Zip\\7z.exe",
  "Arguments": "a archive.7z *.csv",
  "WorkingDirectory": "C:\\SSIS2016Cookbook\\Archive",
  "_element": "ExecuteProcessData"
 },
 "disabled": true,
 "description": "Execute Process Task"
}
```

## Order

- `New Batch Id` runs after `Get Vendor Files` (Success)
- `Run LoadProducts` runs after `New Batch Id` (Success)
- `Run ArchiveFiles` runs after `Run LoadProducts` (Success)
- `Compress Archive` runs after `Run ArchiveFiles` (Success)

## Texts to keep verbatim

`Run LoadProducts#package` (package):

```
LoadProducts.dtsx
```

`Run ArchiveFiles#package` (package):

```
ArchiveFiles.dtsx
```

`Compress Archive#command` (command):

```
C:\Program Files\7-Zip\7z.exe a archive.7z *.csv
```

## Objects the header docstring must account for

- `Get Vendor Files` (task): Ftp
- `New Batch Id` (task): Expression
- `Run LoadProducts` (task): ExecutePackage
- `Run ArchiveFiles` (task): ExecutePackage
- `Compress Archive` (task): ExecuteProcess (disabled)

## Must be preserved

- `Compress Archive` is disabled in the source (it may be dropped, or kept disabled)
- SSISDB environment `Dev` sets `$Project::InboundFolder` from `InboundFolder` ('C:\\Data\\Dev\\Inbound'), `$Project::SmtpPassword` from `SmtpPassword` (sensitive)
- parameters keep their names and defaults (run config); a sensitive one is read from the environment
- the order the precedence constraints give, and their outcomes (Success, Failure, Completion, expressions)

## Acceptable differences

- asset keys, groups and module layout are yours
- a data flow's components may be folded into one asset
- tasks a container could run in parallel may run in parallel or in order
- the converter's runtime (SSIS expression evaluation, buffers, dry run) need not be reproduced
- transactions, checkpoints and SSIS logging providers are replaced by Dagster's run log and re-execution: say so if the package used them

## Inferred (not facts)

- *inferred*: SQL Agent schedules are not in the packages: the package has no schedule unless the user gives one

## What the converter does with this unit today

Disposition `converted`; stubbed: none; degraded: none; assets: `master`.
