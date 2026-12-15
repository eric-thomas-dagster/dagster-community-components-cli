# SSIS package `StgCustomers`: rewrite spec

Source: `cookbook/StgCustomers.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Parameters

| Name | Type | Default |
|---|---|---|
| `$Project::Cmgr_DW` | 8 | "Data Source=.;Initial Catalog=AdventureWorksLTDW2016;Provider=SQLNCLI11.1;Integrated Security=SSPI;" |
| `$Project::InboundFolder` | 8 | "C:\\SSIS2016Cookbook\\Inbound" |
| `$Project::ArchiveFolder` | 8 | "C:\\SSIS2016Cookbook\\Archive" |
| `$Project::SmtpPassword` | 8 |  |

## Tasks and data flow components (5)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Truncate StgCustomer` | ExecuteSQL |  | cmgr_DW |  |  |  |
| `Copy Customers to Staging` | DataFlow |  | cmgr_Source |  |  |  |
| `Copy Customers to Staging/Customer` | OleDbSource | `Copy Customers to Staging` | cmgr_Source |  |  |  |
| `Copy Customers to Staging/StgCustomer` | OleDbDestination | `Copy Customers to Staging` | cmgr_DW |  |  |  |
| `Merge DimCustomer` | ExecuteSQL |  | cmgr_DW |  |  |  |

### `Truncate StgCustomer` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "cmgr_DW",
  "SqlStatementSource": "DELETE FROM StgCustomer",
  "results": [],
  "params": []
 },
 "description": "Execute SQL Task"
}
```

### `Copy Customers to Staging` (DataFlow)

```
{
 "properties": {},
 "description": "Data Flow Task"
}
```

### `Copy Customers to Staging/Customer` (OleDbSource)

```
{
 "class": "OleDbSource",
 "properties": {
  "OpenRowset": "[Customer]",
  "AccessMode": "0"
 },
 "connections": {
  "OleDbConnection": "cmgr_Source"
 },
 "outputs": [
  {
   "name": "OLE DB Source Output",
   "columns": [
    {
     "name": "CustomerID",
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

### `Copy Customers to Staging/StgCustomer` (OleDbDestination)

```
{
 "class": "OleDbDestination",
 "properties": {
  "OpenRowset": "[StgCustomer]",
  "AccessMode": "3",
  "FastLoadOptions": "TABLOCK"
 },
 "connections": {
  "OleDbConnection": "cmgr_DW"
 },
 "inputs": [
  {
   "name": "OLE DB Destination Input",
   "columns": [
    {
     "name": "CustomerID",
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

### `Merge DimCustomer` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "cmgr_DW",
  "SqlStatementSource": "INSERT INTO DimCustomer (CustomerKey, CompanyName, City)\nSELECT s.CustomerKey, s.CompanyName, s.City FROM StgCustomer s\nWHERE NOT EXISTS (SELECT 1 FROM DimCustomer d WHERE d.CustomerKey = s.CustomerKey)\nGO\nUPDATE DimCustomer SET City = (SELECT s.City FROM StgCustomer s WHERE s.CustomerKey = DimCustomer.CustomerKey)\nWHERE EXISTS (SELECT 1 FROM StgCustomer s WHERE s.CustomerKey = DimCustomer.CustomerKey AND s.City <> DimCustomer.City)",
  "results": [],
  "params": []
 },
 "description": "Execute SQL Task"
}
```

## Order

- `Copy Customers to Staging/StgCustomer` runs after `Copy Customers to Staging/Customer` (Success (output OLE DB Source Output))
- `Copy Customers to Staging` runs after `Truncate StgCustomer` (Success)
- `Merge DimCustomer` runs after `Copy Customers to Staging` (Success)

## Texts to keep verbatim

`Truncate StgCustomer#sql` (sql):

```
DELETE FROM StgCustomer
```

`Copy Customers to Staging/Customer#table` (table):

```
[Customer]
```

`Copy Customers to Staging/StgCustomer#table` (table):

```
[StgCustomer]
```

`Merge DimCustomer#sql1` (sql):

```
INSERT INTO DimCustomer (CustomerKey, CompanyName, City)
SELECT s.CustomerKey, s.CompanyName, s.City FROM StgCustomer s
WHERE NOT EXISTS (SELECT 1 FROM DimCustomer d WHERE d.CustomerKey = s.CustomerKey)
```

`Merge DimCustomer#sql2` (sql):

```
UPDATE DimCustomer SET City = (SELECT s.City FROM StgCustomer s WHERE s.CustomerKey = DimCustomer.CustomerKey)
WHERE EXISTS (SELECT 1 FROM StgCustomer s WHERE s.CustomerKey = DimCustomer.CustomerKey AND s.City <> DimCustomer.City)
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `cmgr_DW` | OLEDB | `SSIS_CONN_CMGR_DW` |
| `cmgr_Source` | OLEDB | `SSIS_CONN_CMGR_SOURCE` |

## Objects the header docstring must account for

- `Truncate StgCustomer` (task): ExecuteSQL
- `Copy Customers to Staging` (task): DataFlow
- `Copy Customers to Staging/Customer` (data flow component): source OleDbSource in data flow Copy Customers to Staging
- `Copy Customers to Staging/StgCustomer` (data flow component): destination OleDbDestination in data flow Copy Customers to Staging
- `Merge DimCustomer` (task): ExecuteSQL
- `cmgr_DW` (connection manager): OLEDB connection, read from `SSIS_CONN_CMGR_DW`
- `cmgr_Source` (connection manager): OLEDB connection, read from `SSIS_CONN_CMGR_SOURCE`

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

Disposition `converted`; stubbed: none; degraded: none; assets: `stgcustomers__copy_customers_to_staging`, `stgcustomers__merge_dimcustomer`, `stgcustomers__truncate_stgcustomer`.
