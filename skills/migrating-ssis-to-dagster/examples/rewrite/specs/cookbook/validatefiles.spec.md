# SSIS package `ValidateFiles`: rewrite spec

Source: `cookbook/ValidateFiles.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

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
| `User::FilePath` | 8 | "C:\\SSIS2016Cookbook\\Inbound\\Products.csv" |  |
| `User::HeaderOk` | 11 | false |  |

## Tasks and data flow components (3)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Check File Header` | Script |  |  |  |  | external: runs C# or VB code (ported by hand, checked on your own data) |
| `Mail Operator` | SendMail |  | SMTP |  |  | external: sends mail |
| `OnError/Log Error` | ExecuteSQL | `OnError` | cmgr_DW |  |  |  |

### `Check File Header` (Script)

```
{
 "properties": {
  "Language": "CSharp",
  "ReadOnlyVariables": "User::FilePath",
  "ReadWriteVariables": "User::HeaderOk",
  "EntryPoint": "",
  "Name": "ST_5f1d9a3c2b7e4f0a8c6d1e2f3a4b5c6d"
 },
 "script": {
  "language": "CSharp",
  "file": "ScriptMain.cs",
  "source": "using System;\nusing System.IO;\nusing Microsoft.SqlServer.Dts.Runtime;\n\nnamespace ST_5f1d9a3c2b7e4f0a8c6d1e2f3a4b5c6d\n{\n    [Microsoft.SqlServer.Dts.Tasks.ScriptTask.SSISScriptTaskEntryPointAttribute]\n    public partial class ScriptMain : Microsoft.SqlServer.Dts.Tasks.ScriptTask.VSTARTScriptObjectModelBase\n    {\n        public void Main()\n        {\n            string path = Dts.Variables[\"User::FilePath\"].Value.ToString();\n            string header = File.ReadLines(path).First();\n            bool ok = header == \"ProductNumber,Name,Color,ListPrice,CategoryCode,SellStartDate\";\n            Dts.Variables[\"User::HeaderOk\"].Value = ok;\n            Dts.TaskResult = ok ? (int)ScriptResults.Success : (int)ScriptResults.Failure;\n        }\n    }\n}\n"
 },
 "description": "Script Task"
}
```

### `Mail Operator` (SendMail)

```
{
 "properties": {
  "SMTPServer": "SMTP",
  "From": "etl@example.com",
  "To": "dataops@example.com",
  "Subject": "File check failed",
  "Priority": "High",
  "MessageSource": "The inbound product file failed its header check."
 },
 "property_expressions": {
  "Subject": "\"File check failed at \" + (DT_WSTR, 30) @[System::StartTime]"
 },
 "description": "Send Mail Task"
}
```

### `OnError/Log Error` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "cmgr_DW",
  "SqlStatementSource": "INSERT INTO EtlError (Source, Message) VALUES (?, ?)",
  "results": [],
  "params": [
   {
    "name": "0",
    "variable": "System::SourceName",
    "direction": "Input",
    "dtype": "130",
    "size": "-1"
   },
   {
    "name": "1",
    "variable": "System::ErrorDescription",
    "direction": "Input",
    "dtype": "130",
    "size": "-1"
   }
  ]
 },
 "description": "Execute SQL Task"
}
```

## Order

- `Mail Operator` runs after `Check File Header` (Failure)

## Texts to keep verbatim

`Mail Operator#recipient` (recipient):

```
dataops@example.com
```

`OnError/Log Error#sql` (sql):

```
INSERT INTO EtlError (Source, Message) VALUES (?, ?)
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `SMTP` | SMTP | `(no URL: a path or server in the steps' facts)` |
| `cmgr_DW` | OLEDB | `SSIS_CONN_CMGR_DW` |

## Objects the header docstring must account for

- `Check File Header` (task): Script
- `Mail Operator` (task): SendMail
- `OnError/Log Error` (task): ExecuteSQL in the OnError event handler of the package
- `OnError` (event handler): the package's OnError handler (1 task(s))
- `SMTP` (connection manager): SMTP connection
- `cmgr_DW` (connection manager): OLEDB connection, read from `SSIS_CONN_CMGR_DW`

## Must be preserved

- what the script of `Check File Header` does, ported to Python (its source is in the facts)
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

- `Mail Operator` runs after `Check File Header` on Failure
- the package's OnError event handler

## Inferred (not facts)

- *inferred*: SQL Agent schedules are not in the packages: the package has no schedule unless the user gives one

## What the converter does with this unit today

Disposition `stubbed`; stubbed: ValidateFiles\Check File Header: Script Task (C#) is kept as a step to port by hand: source in scripts/validatefiles__check_file_header.cs; reads User::FilePath; writes User::HeaderOk; degraded: none; assets: `validatefiles`.
