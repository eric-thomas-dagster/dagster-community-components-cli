# Rewrite SSIS package `DailyETLMain` as idiomatic Dagster

You are writing the Dagster code for one SSIS package from scratch. Do not transform the tasks one for one: understand what the package does from the
specification below, then build what a Dagster engineer would build for that behavior. The converter's output is a reference draft and the fallback if your rewrite fails the gates.

## 1. Load the skills and follow them

1. Load the **`dagster-expert`** skill (by name) and follow its component hierarchy: a community registry component first, an official `dagster-<vendor>` integration next,
   hand-written code last. Create the project with `uvx create-dagster project <name> --uv-sync` if it does not exist (never by hand) and scaffold with `dg scaffold defs`. Check every Dagster
   name and signature with it, with `dg` (`dg list components --json`, `--help`) or with the installed source. Do not invent an API.
2. Load the **`dagster-community-components`** skill (by name; or `skills/dagster-community-components/SKILL.md` in this repository, with its `reference/` files). Its hard rules apply: never invent a component id, config
   field or CLI flag; search by capability and vendor before concluding nothing exists (`dagster-component search "<stage keywords>" --json`); read the real schema
   (`dagster-component schema <id> --format json`) before writing any `defs.yaml`; validate with `dg check defs` and `dg list defs --json`.
3. For each registry component you use, say in the header docstring which id you used, which schema fields you set and its validation tier (`validation_level` in
   `dagster-component search --json`); a component that is not `live` carries a caveat sentence. If you use an official integration or hand-written code instead, say why no registry
   component fit.

## 2. The specification (facts; statements marked inferred are not facts)

# SSIS package `DailyETLMain`: rewrite spec

Source: `wwi_daily_etl/DailyETLMain.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Variables

| Name | Type | Default | Expression |
|---|---|---|---|
| `User::LastETLCutoffTime` | 7 | "2016-04-11 10:39:10" |  |
| `User::LineageKey` | 3 | 0 |  |
| `User::TableName` | 8 |  |  |
| `User::TargetETLCutoffTime` | 7 | "2016-04-11 10:39:10" |  |

## Tasks and data flow components (21)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Calculate ETL Cutoff Time backup` | Expression |  |  |  |  |  |
| `Ensure Date Dimension includes current year` | ExecuteSQL |  | WWI_DW_Destination_DB |  |  |  |
| `Trim Any Milliseconds` | Expression |  |  |  |  |  |
| `Load City Dimension` | Sequence |  |  |  |  | external: a stored procedure exists only in the source database |
| `Load City Dimension/Set TableName to City` | Expression | `Load City Dimension` |  |  |  |  |
| `Load City Dimension/Get Lineage Key` | ExecuteSQL | `Load City Dimension` | WWI_DW_Destination_DB |  |  | external: a stored procedure exists only in the source database |
| `Load City Dimension/Truncate City_Staging` | ExecuteSQL | `Load City Dimension` | WWI_DW_Destination_DB |  |  |  |
| `Load City Dimension/Get Last City ETL Cutoff Time` | ExecuteSQL | `Load City Dimension` | WWI_DW_Destination_DB |  |  | external: a stored procedure exists only in the source database |
| `Load City Dimension/Extract Updated City Data to Staging` | DataFlow | `Load City Dimension` | WWI_Source_DB |  |  |  |
| `Load City Dimension/Extract Updated City Data to Staging/Integration_GetCityUpdates` | OleDbSource | `Load City Dimension/Extract Updated City Data to Staging` | WWI_Source_DB |  |  |  |
| `Load City Dimension/Extract Updated City Data to Staging/Integration_City_Staging` | OleDbDestination | `Load City Dimension/Extract Updated City Data to Staging` | WWI_DW_Destination_DB |  |  |  |
| `Load City Dimension/Migrate Staged City Data` | ExecuteSQL | `Load City Dimension` | WWI_DW_Destination_DB |  |  | external: a stored procedure exists only in the source database |
| `Load Customer Dimension` | Sequence |  |  |  |  | external: a stored procedure exists only in the source database |
| `Load Customer Dimension/Set TableName to Customer` | Expression | `Load Customer Dimension` |  |  |  |  |
| `Load Customer Dimension/Get Lineage Key` | ExecuteSQL | `Load Customer Dimension` | WWI_DW_Destination_DB |  |  | external: a stored procedure exists only in the source database |
| `Load Customer Dimension/Truncate Customer_Staging` | ExecuteSQL | `Load Customer Dimension` | WWI_DW_Destination_DB |  |  |  |
| `Load Customer Dimension/Get Last Customer ETL Cutoff Time` | ExecuteSQL | `Load Customer Dimension` | WWI_DW_Destination_DB |  |  | external: a stored procedure exists only in the source database |
| `Load Customer Dimension/Extract Updated Customer Data to Staging` | DataFlow | `Load Customer Dimension` | WWI_Source_DB |  |  |  |
| `Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_GetCustomerUpdates` | OleDbSource | `Load Customer Dimension/Extract Updated Customer Data to Staging` | WWI_Source_DB |  |  |  |
| `Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_Customer_Staging` | OleDbDestination | `Load Customer Dimension/Extract Updated Customer Data to Staging` | WWI_DW_Destination_DB |  |  |  |
| `Load Customer Dimension/Migrate Staged Customer Data` | ExecuteSQL | `Load Customer Dimension` | WWI_DW_Destination_DB |  |  | external: a stored procedure exists only in the source database |

### `Calculate ETL Cutoff Time backup` (Expression)

```
{
 "properties": {
  "Expression": "@[User::TargetETLCutoffTime] = DATEADD(\"Minute\", -5, GETUTCDATE()  )"
 },
 "description": "Expression Task"
}
```

### `Ensure Date Dimension includes current year` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "WWI_DW_Destination_DB",
  "SqlStatementSource": "DECLARE @YearNumber int = YEAR(SYSDATETIME());\nEXEC Integration.PopulateDateDimensionForYear @YearNumber;",
  "results": [],
  "params": []
 },
 "description": "Execute SQL Task"
}
```

### `Trim Any Milliseconds` (Expression)

```
{
 "properties": {
  "Expression": "@[User::TargetETLCutoffTime] = DATEADD(\"Millisecond\", -1 * DATEPART(\"Millisecond\", @[User::TargetETLCutoffTime]), @[User::TargetETLCutoffTime])"
 },
 "description": "Expression Task"
}
```

### `Load City Dimension` (Sequence)

```
{
 "properties": {},
 "description": "Sequence Container"
}
```

### `Load City Dimension/Set TableName to City` (Expression)

```
{
 "properties": {
  "Expression": "@[User::TableName] = \"City\""
 },
 "description": "Expression Task"
}
```

### `Load City Dimension/Get Lineage Key` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "WWI_DW_Destination_DB",
  "SqlStatementSource": "EXEC Integration.GetLineageKey ?, ?;",
  "ResultType": "ResultSetType_SingleRow",
  "results": [
   [
    "LineageKey",
    "User::LineageKey"
   ]
  ],
  "params": [
   {
    "name": "0",
    "variable": "User::TableName",
    "direction": "Input",
    "dtype": "130",
    "size": "-1"
   },
   {
    "name": "1",
    "variable": "User::TargetETLCutoffTime",
    "direction": "Input",
    "dtype": "7",
    "size": "-1"
   }
  ]
 },
 "description": "Execute SQL Task"
}
```

### `Load City Dimension/Truncate City_Staging` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "WWI_DW_Destination_DB",
  "SqlStatementSource": "DELETE FROM Integration.City_Staging;",
  "results": [],
  "params": []
 },
 "description": "Execute SQL Task"
}
```

### `Load City Dimension/Get Last City ETL Cutoff Time` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "WWI_DW_Destination_DB",
  "SqlStatementSource": "EXEC Integration.GetLastETLCutoffTime ?;",
  "ResultType": "ResultSetType_SingleRow",
  "results": [
   [
    "CutoffTime",
    "User::LastETLCutoffTime"
   ]
  ],
  "params": [
   {
    "name": "0",
    "variable": "User::TableName",
    "direction": "Input",
    "dtype": "130",
    "size": "-1"
   }
  ]
 },
 "description": "Execute SQL Task"
}
```

### `Load City Dimension/Extract Updated City Data to Staging` (DataFlow)

```
{
 "properties": {},
 "description": "Data Flow Task"
}
```

### `Load City Dimension/Extract Updated City Data to Staging/Integration_GetCityUpdates` (OleDbSource)

```
{
 "class": "OleDbSource",
 "properties": {
  "CommandTimeout": "0",
  "SqlCommand": "EXEC Integration.GetCityUpdates ?, ?\nWITH RESULT SETS (([WWI City ID] int, [City] nvarchar(50), [Valid From] datetime2(7), [Valid To] datetime2(7)));",
  "AccessMode": "2",
  "ParameterMapping": "\"@LastCutoff:Input\",{C4C4D578-EB42-5AFD-B272-16AD033FF3FC};\"@NewCutoff:Input\",{81E2AC33-B1B4-58AB-AD9F-C5F81C39D144};"
 },
 "connections": {
  "OleDbConnection": "WWI_Source_DB"
 },
 "outputs": [
  {
   "name": "OLE DB Source Output",
   "columns": [
    {
     "name": "WWI City ID",
     "type": "i4"
    },
    {
     "name": "City",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "Valid From",
     "type": "dbTimeStamp2"
    },
    {
     "name": "Valid To",
     "type": "dbTimeStamp2"
    }
   ]
  },
  {
   "name": "OLE DB Source Error Output",
   "error_output": true,
   "columns": [
    {
     "name": "ErrorCode",
     "type": "i4"
    },
    {
     "name": "ErrorColumn",
     "type": "i4"
    }
   ]
  }
 ]
}
```

### `Load City Dimension/Extract Updated City Data to Staging/Integration_City_Staging` (OleDbDestination)

```
{
 "class": "OleDbDestination",
 "properties": {
  "CommandTimeout": "0",
  "OpenRowset": "[Integration].[City_Staging]",
  "AccessMode": "3",
  "FastLoadKeepIdentity": "false",
  "FastLoadKeepNulls": "false",
  "FastLoadOptions": "CHECK_CONSTRAINTS",
  "FastLoadMaxInsertCommitSize": "2147483647"
 },
 "connections": {
  "OleDbConnection": "WWI_DW_Destination_DB"
 },
 "inputs": [
  {
   "name": "OLE DB Destination Input",
   "columns": [
    {
     "name": "WWI City ID",
     "type": "i4"
    },
    {
     "name": "City",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "Valid From",
     "type": "dbTimeStamp2"
    },
    {
     "name": "Valid To",
     "type": "dbTimeStamp2"
    }
   ]
  }
 ]
}
```

### `Load City Dimension/Migrate Staged City Data` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "WWI_DW_Destination_DB",
  "SqlStatementSource": "EXEC Integration.MigrateStagedCityData;",
  "results": [],
  "params": []
 },
 "description": "Execute SQL Task"
}
```

### `Load Customer Dimension` (Sequence)

```
{
 "properties": {},
 "description": "Sequence Container"
}
```

### `Load Customer Dimension/Set TableName to Customer` (Expression)

```
{
 "properties": {
  "Expression": "@[User::TableName] = \"Customer\""
 },
 "description": "Expression Task"
}
```

### `Load Customer Dimension/Get Lineage Key` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "WWI_DW_Destination_DB",
  "SqlStatementSource": "EXEC Integration.GetLineageKey ?, ?;",
  "ResultType": "ResultSetType_SingleRow",
  "results": [
   [
    "LineageKey",
    "User::LineageKey"
   ]
  ],
  "params": [
   {
    "name": "0",
    "variable": "User::TableName",
    "direction": "Input",
    "dtype": "130",
    "size": "-1"
   },
   {
    "name": "1",
    "variable": "User::TargetETLCutoffTime",
    "direction": "Input",
    "dtype": "7",
    "size": "-1"
   }
  ]
 },
 "description": "Execute SQL Task"
}
```

### `Load Customer Dimension/Truncate Customer_Staging` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "WWI_DW_Destination_DB",
  "SqlStatementSource": "DELETE FROM Integration.Customer_Staging;",
  "results": [],
  "params": []
 },
 "description": "Execute SQL Task"
}
```

### `Load Customer Dimension/Get Last Customer ETL Cutoff Time` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "WWI_DW_Destination_DB",
  "SqlStatementSource": "EXEC Integration.GetLastETLCutoffTime ?;",
  "ResultType": "ResultSetType_SingleRow",
  "results": [
   [
    "CutoffTime",
    "User::LastETLCutoffTime"
   ]
  ],
  "params": [
   {
    "name": "0",
    "variable": "User::TableName",
    "direction": "Input",
    "dtype": "130",
    "size": "-1"
   }
  ]
 },
 "description": "Execute SQL Task"
}
```

### `Load Customer Dimension/Extract Updated Customer Data to Staging` (DataFlow)

```
{
 "properties": {},
 "description": "Data Flow Task"
}
```

### `Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_GetCustomerUpdates` (OleDbSource)

```
{
 "class": "OleDbSource",
 "properties": {
  "CommandTimeout": "0",
  "SqlCommand": "EXEC Integration.GetCustomerUpdates ?, ?\nWITH RESULT SETS (([WWI Customer ID] int, [Customer] nvarchar(50), [Valid From] datetime2(7), [Valid To] datetime2(7)));",
  "AccessMode": "2",
  "ParameterMapping": "\"@LastCutoff:Input\",{C4C4D578-EB42-5AFD-B272-16AD033FF3FC};\"@NewCutoff:Input\",{81E2AC33-B1B4-58AB-AD9F-C5F81C39D144};"
 },
 "connections": {
  "OleDbConnection": "WWI_Source_DB"
 },
 "outputs": [
  {
   "name": "OLE DB Source Output",
   "columns": [
    {
     "name": "WWI Customer ID",
     "type": "i4"
    },
    {
     "name": "Customer",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "Valid From",
     "type": "dbTimeStamp2"
    },
    {
     "name": "Valid To",
     "type": "dbTimeStamp2"
    }
   ]
  },
  {
   "name": "OLE DB Source Error Output",
   "error_output": true,
   "columns": [
    {
     "name": "ErrorCode",
     "type": "i4"
    },
    {
     "name": "ErrorColumn",
     "type": "i4"
    }
   ]
  }
 ]
}
```

### `Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_Customer_Staging` (OleDbDestination)

```
{
 "class": "OleDbDestination",
 "properties": {
  "CommandTimeout": "0",
  "OpenRowset": "[Integration].[Customer_Staging]",
  "AccessMode": "3",
  "FastLoadKeepIdentity": "false",
  "FastLoadKeepNulls": "false",
  "FastLoadOptions": "CHECK_CONSTRAINTS",
  "FastLoadMaxInsertCommitSize": "2147483647"
 },
 "connections": {
  "OleDbConnection": "WWI_DW_Destination_DB"
 },
 "inputs": [
  {
   "name": "OLE DB Destination Input",
   "columns": [
    {
     "name": "WWI Customer ID",
     "type": "i4"
    },
    {
     "name": "Customer",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "Valid From",
     "type": "dbTimeStamp2"
    },
    {
     "name": "Valid To",
     "type": "dbTimeStamp2"
    }
   ]
  }
 ]
}
```

### `Load Customer Dimension/Migrate Staged Customer Data` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "WWI_DW_Destination_DB",
  "SqlStatementSource": "EXEC Integration.MigrateStagedCustomerData;",
  "results": [],
  "params": []
 },
 "description": "Execute SQL Task"
}
```

## Order

- `Load City Dimension/Extract Updated City Data to Staging/Integration_City_Staging` runs after `Load City Dimension/Extract Updated City Data to Staging/Integration_GetCityUpdates` (Success (output OLE DB Source Output))
- `Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_Customer_Staging` runs after `Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_GetCustomerUpdates` (Success (output OLE DB Source Output))
- `Ensure Date Dimension includes current year` runs after `Calculate ETL Cutoff Time backup` (Success)
- `Trim Any Milliseconds` runs after `Ensure Date Dimension includes current year` (Success)
- `Load City Dimension` runs after `Trim Any Milliseconds` (Success)
- `Load Customer Dimension` runs after `Load City Dimension` (Success)
- `Load City Dimension/Get Lineage Key` runs after `Load City Dimension/Set TableName to City` (Success)
- `Load City Dimension/Truncate City_Staging` runs after `Load City Dimension/Get Lineage Key` (Success)
- `Load City Dimension/Get Last City ETL Cutoff Time` runs after `Load City Dimension/Truncate City_Staging` (Success)
- `Load City Dimension/Extract Updated City Data to Staging` runs after `Load City Dimension/Get Last City ETL Cutoff Time` (Success)
- `Load City Dimension/Migrate Staged City Data` runs after `Load City Dimension/Extract Updated City Data to Staging` (Success)
- `Load Customer Dimension/Get Lineage Key` runs after `Load Customer Dimension/Set TableName to Customer` (Success)
- `Load Customer Dimension/Truncate Customer_Staging` runs after `Load Customer Dimension/Get Lineage Key` (Success)
- `Load Customer Dimension/Get Last Customer ETL Cutoff Time` runs after `Load Customer Dimension/Truncate Customer_Staging` (Success)
- `Load Customer Dimension/Extract Updated Customer Data to Staging` runs after `Load Customer Dimension/Get Last Customer ETL Cutoff Time` (Success)
- `Load Customer Dimension/Migrate Staged Customer Data` runs after `Load Customer Dimension/Extract Updated Customer Data to Staging` (Success)

## Texts to keep verbatim

`Ensure Date Dimension includes current year#sql` (sql):

```
DECLARE @YearNumber int = YEAR(SYSDATETIME());
EXEC Integration.PopulateDateDimensionForYear @YearNumber;
```

`Load City Dimension/Get Lineage Key#sql` (sql):

```
EXEC Integration.GetLineageKey ?, ?;
```

`Load City Dimension/Truncate City_Staging#sql` (sql):

```
DELETE FROM Integration.City_Staging;
```

`Load City Dimension/Get Last City ETL Cutoff Time#sql` (sql):

```
EXEC Integration.GetLastETLCutoffTime ?;
```

`Load City Dimension/Extract Updated City Data to Staging/Integration_GetCityUpdates#sql` (sql):

```
EXEC Integration.GetCityUpdates ?, ?
WITH RESULT SETS (([WWI City ID] int, [City] nvarchar(50), [Valid From] datetime2(7), [Valid To] datetime2(7)));
```

`Load City Dimension/Extract Updated City Data to Staging/Integration_City_Staging#table` (table):

```
[Integration].[City_Staging]
```

`Load City Dimension/Migrate Staged City Data#sql` (sql):

```
EXEC Integration.MigrateStagedCityData;
```

`Load Customer Dimension/Get Lineage Key#sql` (sql):

```
EXEC Integration.GetLineageKey ?, ?;
```

`Load Customer Dimension/Truncate Customer_Staging#sql` (sql):

```
DELETE FROM Integration.Customer_Staging;
```

`Load Customer Dimension/Get Last Customer ETL Cutoff Time#sql` (sql):

```
EXEC Integration.GetLastETLCutoffTime ?;
```

`Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_GetCustomerUpdates#sql` (sql):

```
EXEC Integration.GetCustomerUpdates ?, ?
WITH RESULT SETS (([WWI Customer ID] int, [Customer] nvarchar(50), [Valid From] datetime2(7), [Valid To] datetime2(7)));
```

`Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_Customer_Staging#table` (table):

```
[Integration].[Customer_Staging]
```

`Load Customer Dimension/Migrate Staged Customer Data#sql` (sql):

```
EXEC Integration.MigrateStagedCustomerData;
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `WWI_DW_Destination_DB` | OLEDB | `SSIS_CONN_WWI_DW_DESTINATION_DB` |
| `WWI_Source_DB` | OLEDB | `SSIS_CONN_WWI_SOURCE_DB` |

## Objects the header docstring must account for

- `Calculate ETL Cutoff Time backup` (task): Expression
- `Ensure Date Dimension includes current year` (task): ExecuteSQL
- `Trim Any Milliseconds` (task): Expression
- `Load City Dimension` (container): Sequence
- `Load City Dimension/Set TableName to City` (task): Expression inside Load City Dimension
- `Load City Dimension/Get Lineage Key` (task): ExecuteSQL inside Load City Dimension
- `Load City Dimension/Truncate City_Staging` (task): ExecuteSQL inside Load City Dimension
- `Load City Dimension/Get Last City ETL Cutoff Time` (task): ExecuteSQL inside Load City Dimension
- `Load City Dimension/Extract Updated City Data to Staging` (task): DataFlow inside Load City Dimension
- `Load City Dimension/Extract Updated City Data to Staging/Integration_GetCityUpdates` (data flow component): source OleDbSource in data flow Load City Dimension/Extract Updated City Data to Staging
- `Load City Dimension/Extract Updated City Data to Staging/Integration_City_Staging` (data flow component): destination OleDbDestination in data flow Load City Dimension/Extract Updated City Data to Staging
- `Load City Dimension/Migrate Staged City Data` (task): ExecuteSQL inside Load City Dimension
- `Load Customer Dimension` (container): Sequence
- `Load Customer Dimension/Set TableName to Customer` (task): Expression inside Load Customer Dimension
- `Load Customer Dimension/Get Lineage Key` (task): ExecuteSQL inside Load Customer Dimension
- `Load Customer Dimension/Truncate Customer_Staging` (task): ExecuteSQL inside Load Customer Dimension
- `Load Customer Dimension/Get Last Customer ETL Cutoff Time` (task): ExecuteSQL inside Load Customer Dimension
- `Load Customer Dimension/Extract Updated Customer Data to Staging` (task): DataFlow inside Load Customer Dimension
- `Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_GetCustomerUpdates` (data flow component): source OleDbSource in data flow Load Customer Dimension/Extract Updated Customer Data to Staging
- `Load Customer Dimension/Extract Updated Customer Data to Staging/Integration_Customer_Staging` (data flow component): destination OleDbDestination in data flow Load Customer Dimension/Extract Updated Customer Data to Staging
- `Load Customer Dimension/Migrate Staged Customer Data` (task): ExecuteSQL inside Load Customer Dimension
- `WWI_DW_Destination_DB` (connection manager): OLEDB connection, read from `SSIS_CONN_WWI_DW_DESTINATION_DB`
- `WWI_Source_DB` (connection manager): OLEDB connection, read from `SSIS_CONN_WWI_SOURCE_DB`

## Must be preserved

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

Disposition `converted`; stubbed: none; degraded: none; assets: `dailyetlmain`.


## 3. What to build

- **One asset per data product or outcome.** A step whose output is persisted (a table, a file, a refreshed model) or used by more than the next step is an asset. Steps that only prepare
  one output (setting a variable, a lookup feeding the next step, a wait) may be folded into the asset that needs them, and the header says so.
- **The source's order becomes asset dependencies** (`deps=`), or the order inside one asset when steps are folded. Every "runs after" in the spec must hold.
- **Outcome-conditional paths are not steps.** A step that runs only when another fails becomes a run-failure sensor, a hook or an explicit `try`/`except` in the asset that holds both,
  stated in the header; a step that runs on completion either way is ordered after it with the failure caught and logged. Say which, for each.
- **Schedules become schedules with an explicit time zone** (`dg.ScheduleDefinition(..., execution_timezone=...)` or the registry's `CronScheduleComponent`), using the cron and zone
  in the spec, stopped by default (`default_status`). An event trigger becomes a sensor (a registry monitor component first) or an automation condition.
- **Connections by name only.** A SQL connection reads a SQLAlchemy URL from the environment variable the spec gives (the converter's convention; the gates point it at a local SQLite
  database to materialize the unit). Never copy a secret, a password, a key, a token or a URL with credentials into code, YAML, tests or the header.
- **Keep SQL, commands, URLs and paths exactly as given** (they are verbatim in the spec), unless you reimplement the step, in which case its header line says `reimplemented` and why.
- **A loud stub is the only acceptable placeholder.** A step you cannot port raises `SSIS-CAVEAT: <reason>` in the right place in the graph, with its source kept in a comment. A body that
  returns success is never acceptable, and neither is silently leaving the step out. A stub fails the `no_stub_left` gate: the unit stays deferred and the converter's output ships.
- **An Execute SQL Task is a `SqlAssetComponent`** (`sql_asset`) with the statement verbatim. `?` parameter markers stay as they are, with the mapped variables as a positional `parameters` list (sqlite3 and pyodbc use the qmark style); a result set written to a variable is `fetch_last_statement_rows` + `expose_rows_as_output`, read downstream.
- **A data flow is one asset, not one per component.** Read with the source's SQL verbatim (pandas `read_sql`, or `sql_to_database_asset` for a SQL-to-SQL copy across databases, or one INSERT ... SELECT when source and destination share a database); transformations (Derived Column, Lookup, Aggregate, Pivot, Conditional Split, Sort) are pandas; a destination is a write (`to_sql`, `dataframe_to_csv`, `dataframe_to_excel`). Account for every component on its own header line (`folded into` the data flow's asset).
- **Precedence constraints are asset dependencies when they mean Success.** A Failure constraint (`On failure, run X`) is a `run_failure_sensor` filtered to the step that failed, or the asset's own except branch when the failure is handled inside the step; a Completion constraint runs either way (`deps` plus a non-failing upstream, or the same sensor plus the dependency); an expression constraint is a branch in Python or `conditional_route`-style logic. Say which in the header.
- **An event handler is a hook or a sensor.** OnError / OnTaskFailed of the package is a `run_failure_sensor` (or a failure hook on the job); OnPostExecute is a run status sensor on success. System variables it reads (`System::SourceName`, `System::ErrorDescription`) come from the failure event.
- **A Script Task or Script Component is ported to Python**, not called: the C# source is in the spec's facts. Read/write variables become function arguments and return values; say what was not reproduced (Dts.Events, transactions).
- **Execute Package Task (project reference) is a dependency on that package's unit**, not a nested run: the called package is its own unit; materialize it upstream.
- **Parameters are run config** (`dg.Config`) with the same names and defaults; a sensitive parameter is an environment variable (`EnvVar`), never a default. An SSISDB environment's values are deployment settings: environment variables, one per referenced parameter.
- **Connection managers are environment variables**: `SSIS_CONN_<NAME>` holds a SQLAlchemy URL for OLE DB / ADO.NET / ODBC (Windows authentication goes in the URL); a file connection's path is a literal from the spec or a config field. An SMTP connection is `SMTPResourceComponent` + `email_send_asset`, or `smtplib` in a sensor.
- **SQL Agent schedules are not in the packages.** Add a schedule only if the user gives you the job's schedule; otherwise say there is none.
- Preserve every behavior under "Must be preserved"; the "Acceptable differences" are yours to use.

## 4. Where to write it

- The unit's definitions go under `src/ssis_rewrite/defs/dailyetlmain/` (or `src/ssis_rewrite/defs/dailyetlmain.py`). A folder that holds a `defs.yaml` does not load Python modules next to it: put
  registry-component YAML in `dailyetlmain/components/<name>/defs.yaml` and hand-written modules in `dailyetlmain/python/` (each with an `__init__.py`), and the header docstring in `dailyetlmain/__init__.py`.
  Define a job named `dailyetlmain` over the unit's assets and the schedule(s) from the spec.
- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_id>/__init__.py` when the unit is components-only YAML) are a docstring that accounts for every object
  under "Objects the header docstring must account for" in the spec: one line per object, `` `<id>`: replaced by `<asset key>` `` / `folded into` / `merged into` / `dropped: <reason>`
  (dropping is only for a step the source disabled). Name only the replacing asset(s) or sensor(s) in backticks right after the verb and put details after a parenthesis or a semicolon (a
  later backticked name would be read as another replacement); add `reimplemented` on a step whose SQL, command or URL you did not keep verbatim. After that list: the registry
  components and tiers used, any concurrency commands, and every behavior you could not preserve or verify (stated, not hidden).
- Secrets: environment variables and resources only.

## 5. The acceptance gates

Your rewrite is accepted only when `ssis-to-dagster accept rewrite/dailyetlmain.spec.json --project <project root> [--manifest migration_manifest.json] [--sql-seed seed.sql]`
passes every gate (a gate that cannot run fails; it is never skipped silently):

1. **definitions_load**: `dg check defs` passes in the project, and the definitions load.
2. **matches_spec**: every task accounted for in the header maps to an existing asset or sensor; each "runs after" pair (16 here) is kept (the later asset is
   downstream of the earlier one, or both are folded into one asset); schedules equal the spec's (none); each event trigger (0) became an existing sensor or asset;
   retries are at least the source's; the header says how it kept 0 listed behavior(s).
3. **texts_preserved**: each SQL batch, command, URL or path in the spec (13 here) appears in your code, YAML or `.sql` files (case, whitespace, quotes and parameter
   references normalised), or its step's header line says `reimplemented`.
4. **completeness**: every object in the spec's accounting list (23 here) has a header line.
5. **generated_tests**: `tests/test_dailyetlmain_rewrite.py` is written for you and run: keys, order, schedules and retries, then every asset whose tasks reach no
   external system is materialized with each SQL connection pointed at one local SQLite or DuckDB database (`--sql-engine`; `--sql-seed` creates its tables). The others are reported as not materialized.
6. **no_stub_left**: no `SSIS-CAVEAT` stub in the unit's code.
7. **no_secret_values**: no credential-looking literal in your files or the generated test.
8. **no_invented_apis**: every import resolves and every component `type:` is a real class.

A rewrite that fails a gate stays **deferred** with the failure recorded; fix the cause and run the gates again. Never mark a unit complete yourself and never edit the gate results.

## 6. The converter's output (reference and fallback)

The converter's output for this unit is under `converter output (ssis-to-dagster convert)` (disposition `converted`; stubbed: none). Read it as a reference draft: it translates the source one step at a time. Do not copy its structure; use it to check you have not lost behavior.

If the rewrite cannot pass the gates, the converter's output ships. Say plainly in your final message what you could not preserve or verify.

## 7. Cost

This route spends model effort on every unit. Use it where idiomatic output matters or where the converter stubs or degrades the unit; the converter stays the default for what it
translates cleanly.
