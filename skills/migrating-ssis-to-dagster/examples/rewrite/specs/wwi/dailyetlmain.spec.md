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
