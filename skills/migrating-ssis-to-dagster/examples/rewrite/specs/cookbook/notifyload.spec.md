# SSIS package `NotifyLoad`: rewrite spec

Source: `cookbook/NotifyLoad.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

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
| `User::Region` | 8 | "West" |  |

## Tasks and data flow components (2)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Purge Region Stage` | ExecuteSQL |  | cmgr_DW |  |  |  |
| `Tell Data Ops` | SendMail |  | SMTP |  |  | external: sends mail |

### `Purge Region Stage` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "cmgr_DW",
  "SqlStatementSource": "DELETE FROM StageSales WHERE Region = ?",
  "results": [],
  "params": [
   {
    "name": "0",
    "variable": "User::Region",
    "direction": "Input",
    "dtype": "130",
    "size": "-1"
   }
  ]
 },
 "description": "Execute SQL Task"
}
```

### `Tell Data Ops` (SendMail)

```
{
 "properties": {
  "SMTPServer": "SMTP",
  "From": "etl@example.com",
  "To": "dataops@example.com;oncall@example.com",
  "Subject": "Region stage purged",
  "MessageSource": "The West region staging rows were purged."
 },
 "description": "Send Mail Task"
}
```

## Order

- `Tell Data Ops` runs after `Purge Region Stage` (Success)

## Texts to keep verbatim

`Purge Region Stage#sql` (sql):

```
DELETE FROM StageSales WHERE Region = ?
```

`Tell Data Ops#recipient` (recipient):

```
dataops@example.com
```

`Tell Data Ops#recipient_2` (recipient):

```
oncall@example.com
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `SMTP` | SMTP | `(no URL: a path or server in the steps' facts)` |
| `cmgr_DW` | OLEDB | `SSIS_CONN_CMGR_DW` |

## Objects the header docstring must account for

- `Purge Region Stage` (task): ExecuteSQL
- `Tell Data Ops` (task): SendMail
- `SMTP` (connection manager): SMTP connection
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

## Inferred (not facts)

- *inferred*: SQL Agent schedules are not in the packages: the package has no schedule unless the user gives one

## What the converter does with this unit today

Disposition `converted`; stubbed: none; degraded: none; assets: `notifyload__purge_region_stage`, `notifyload__tell_data_ops`.
