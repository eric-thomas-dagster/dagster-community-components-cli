# SSIS package `DimCustomerScd`: rewrite spec

Source: `cookbook/DimCustomerScd.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Parameters

| Name | Type | Default |
|---|---|---|
| `$Project::Cmgr_DW` | 8 | "Data Source=.;Initial Catalog=AdventureWorksLTDW2016;Provider=SQLNCLI11.1;Integrated Security=SSPI;" |
| `$Project::InboundFolder` | 8 | "C:\\SSIS2016Cookbook\\Inbound" |
| `$Project::ArchiveFolder` | 8 | "C:\\SSIS2016Cookbook\\Archive" |
| `$Project::SmtpPassword` | 8 |  |

## Tasks and data flow components (7)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Load DimCustomer SCD` | DataFlow |  | cmgr_DW |  |  |  |
| `Load DimCustomer SCD/StgCustomer` | OleDbSource | `Load DimCustomer SCD` | cmgr_DW |  |  |  |
| `Load DimCustomer SCD/Slowly Changing Dimension` | SCD | `Load DimCustomer SCD` | cmgr_DW |  |  |  |
| `Load DimCustomer SCD/Insert New` | OleDbDestination | `Load DimCustomer SCD` | cmgr_DW |  |  |  |
| `Load DimCustomer SCD/Update Changing` | OleDbCommand | `Load DimCustomer SCD` | cmgr_DW |  |  |  |
| `Load DimCustomer SCD/Expire Current` | OleDbCommand | `Load DimCustomer SCD` | cmgr_DW |  |  |  |
| `Load DimCustomer SCD/Insert History` | OleDbDestination | `Load DimCustomer SCD` | cmgr_DW |  |  |  |

### `Load DimCustomer SCD` (DataFlow)

```
{
 "properties": {},
 "description": "Data Flow Task"
}
```

### `Load DimCustomer SCD/StgCustomer` (OleDbSource)

```
{
 "class": "OleDbSource",
 "properties": {
  "OpenRowset": "[StgCustomer]",
  "AccessMode": "0"
 },
 "connections": {
  "OleDbConnection": "cmgr_DW"
 },
 "outputs": [
  {
   "name": "OLE DB Source Output",
   "columns": [
    {
     "name": "CustomerKey",
     "type": "i4"
    },
    {
     "name": "CompanyName",
     "type": "wstr",
     "length": 128
    },
    {
     "name": "City",
     "type": "wstr",
     "length": 30
    }
   ]
  }
 ]
}
```

### `Load DimCustomer SCD/Slowly Changing Dimension` (SCD)

```
{
 "class": "SCD",
 "properties": {
  "SqlCommand": "SELECT [CustomerKey], [CompanyName], [City], [EndDate] FROM [DimCustomerHistory]",
  "CurrentRowWhere": "[EndDate] IS NULL",
  "UpdateChangingAttributeHistory": "false",
  "FailOnFixedAttributeChange": "true",
  "EnableInferredMember": "false"
 },
 "connections": {
  "OleDbConnection": "cmgr_DW"
 },
 "inputs": [
  {
   "name": "Slowly Changing Dimension Input",
   "columns": [
    {
     "name": "CustomerKey",
     "type": "i4"
    },
    {
     "name": "CompanyName",
     "type": "wstr",
     "length": 128
    },
    {
     "name": "City",
     "type": "wstr",
     "length": 30
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "Unchanged Output",
   "columns": []
  },
  {
   "name": "New Output",
   "columns": []
  },
  {
   "name": "Fixed Attribute Output",
   "columns": []
  },
  {
   "name": "Changing Attribute Updates Output",
   "columns": []
  },
  {
   "name": "Historical Attribute Inserts Output",
   "columns": []
  },
  {
   "name": "Inferred Member Updates Output",
   "columns": []
  }
 ]
}
```

### `Load DimCustomer SCD/Insert New` (OleDbDestination)

```
{
 "class": "OleDbDestination",
 "properties": {
  "OpenRowset": "[DimCustomerHistory]",
  "AccessMode": "3"
 },
 "connections": {
  "OleDbConnection": "cmgr_DW"
 },
 "inputs": [
  {
   "name": "OLE DB Destination Input",
   "columns": [
    {
     "name": "CustomerKey",
     "type": "i4"
    },
    {
     "name": "CompanyName",
     "type": "wstr",
     "length": 128
    },
    {
     "name": "City",
     "type": "wstr",
     "length": 30
    }
   ]
  }
 ]
}
```

### `Load DimCustomer SCD/Update Changing` (OleDbCommand)

```
{
 "class": "OleDbCommand",
 "properties": {
  "SqlCommand": "UPDATE [DimCustomerHistory] SET [CompanyName] = ? WHERE [CustomerKey] = ? AND [EndDate] IS NULL"
 },
 "connections": {
  "OleDbConnection": "cmgr_DW"
 },
 "inputs": [
  {
   "name": "OLE DB Command Input",
   "columns": [
    {
     "name": "CompanyName",
     "type": "wstr",
     "length": 128
    },
    {
     "name": "CustomerKey",
     "type": "i4"
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "OLE DB Command Output",
   "columns": []
  }
 ]
}
```

### `Load DimCustomer SCD/Expire Current` (OleDbCommand)

```
{
 "class": "OleDbCommand",
 "properties": {
  "SqlCommand": "UPDATE [DimCustomerHistory] SET [EndDate] = CURRENT_TIMESTAMP WHERE [CustomerKey] = ? AND [EndDate] IS NULL"
 },
 "connections": {
  "OleDbConnection": "cmgr_DW"
 },
 "inputs": [
  {
   "name": "OLE DB Command Input",
   "columns": [
    {
     "name": "CustomerKey",
     "type": "i4"
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "OLE DB Command Output",
   "columns": []
  }
 ]
}
```

### `Load DimCustomer SCD/Insert History` (OleDbDestination)

```
{
 "class": "OleDbDestination",
 "properties": {
  "OpenRowset": "[DimCustomerHistory]",
  "AccessMode": "3"
 },
 "connections": {
  "OleDbConnection": "cmgr_DW"
 },
 "inputs": [
  {
   "name": "OLE DB Destination Input",
   "columns": [
    {
     "name": "CustomerKey",
     "type": "i4"
    },
    {
     "name": "CompanyName",
     "type": "wstr",
     "length": 128
    },
    {
     "name": "City",
     "type": "wstr",
     "length": 30
    }
   ]
  }
 ]
}
```

## Order

- `Load DimCustomer SCD/Slowly Changing Dimension` runs after `Load DimCustomer SCD/StgCustomer` (Success (output OLE DB Source Output))
- `Load DimCustomer SCD/Insert New` runs after `Load DimCustomer SCD/Slowly Changing Dimension` (Success (output New Output))
- `Load DimCustomer SCD/Update Changing` runs after `Load DimCustomer SCD/Slowly Changing Dimension` (Success (output Changing Attribute Updates Output))
- `Load DimCustomer SCD/Expire Current` runs after `Load DimCustomer SCD/Slowly Changing Dimension` (Success (output Historical Attribute Inserts Output))
- `Load DimCustomer SCD/Insert History` runs after `Load DimCustomer SCD/Expire Current` (Success (output OLE DB Command Output))

## Texts to keep verbatim

`Load DimCustomer SCD/StgCustomer#table` (table):

```
[StgCustomer]
```

`Load DimCustomer SCD/Slowly Changing Dimension#sql` (sql):

```
SELECT [CustomerKey], [CompanyName], [City], [EndDate] FROM [DimCustomerHistory]
```

`Load DimCustomer SCD/Insert New#table` (table):

```
[DimCustomerHistory]
```

`Load DimCustomer SCD/Update Changing#sql` (sql):

```
UPDATE [DimCustomerHistory] SET [CompanyName] = ? WHERE [CustomerKey] = ? AND [EndDate] IS NULL
```

`Load DimCustomer SCD/Expire Current#sql` (sql):

```
UPDATE [DimCustomerHistory] SET [EndDate] = CURRENT_TIMESTAMP WHERE [CustomerKey] = ? AND [EndDate] IS NULL
```

`Load DimCustomer SCD/Insert History#table` (table):

```
[DimCustomerHistory]
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `cmgr_DW` | OLEDB | `SSIS_CONN_CMGR_DW` |

## Objects the header docstring must account for

- `Load DimCustomer SCD` (task): DataFlow
- `Load DimCustomer SCD/StgCustomer` (data flow component): source OleDbSource in data flow Load DimCustomer SCD
- `Load DimCustomer SCD/Slowly Changing Dimension` (data flow component): transformation SCD in data flow Load DimCustomer SCD
- `Load DimCustomer SCD/Insert New` (data flow component): destination OleDbDestination in data flow Load DimCustomer SCD
- `Load DimCustomer SCD/Update Changing` (data flow component): transformation OleDbCommand in data flow Load DimCustomer SCD
- `Load DimCustomer SCD/Expire Current` (data flow component): transformation OleDbCommand in data flow Load DimCustomer SCD
- `Load DimCustomer SCD/Insert History` (data flow component): destination OleDbDestination in data flow Load DimCustomer SCD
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

Disposition `converted`; stubbed: none; degraded: none; assets: `dimcustomerscd`.
