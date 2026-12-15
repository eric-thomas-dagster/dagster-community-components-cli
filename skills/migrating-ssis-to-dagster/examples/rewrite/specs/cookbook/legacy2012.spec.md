# SSIS package `Legacy2012`: rewrite spec

Source: `cookbook/Legacy2012.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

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
| `User::LoadID` | 3 | 42 |  |

## Tasks and data flow components (5)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Clear DimOrderProvenance` | ExecuteSQL |  | cmgr_DW |  |  |  |
| `Copy Order Provenance` | DataFlow |  | cmgr_Source |  |  |  |
| `Copy Order Provenance/Order Sources` | OleDbSource | `Copy Order Provenance` | cmgr_Source |  |  |  |
| `Copy Order Provenance/Add Load Id` | DerivedColumn | `Copy Order Provenance` |  |  |  |  |
| `Copy Order Provenance/DimOrderProvenance` | OleDbDestination | `Copy Order Provenance` | cmgr_DW |  |  |  |

### `Clear DimOrderProvenance` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "cmgr_DW",
  "SqlStatementSource": "DELETE FROM DimOrderProvenance",
  "results": [],
  "params": []
 },
 "description": "Execute SQL Task"
}
```

### `Copy Order Provenance` (DataFlow)

```
{
 "properties": {},
 "description": "Data Flow Task"
}
```

### `Copy Order Provenance/Order Sources` (OleDbSource)

```
{
 "class": "OleDbSource",
 "properties": {
  "SqlCommand": "SELECT OrderSource, COUNT(*) AS OrderCount FROM SalesOrder GROUP BY OrderSource",
  "AccessMode": "2"
 },
 "connections": {
  "OleDbConnection": "cmgr_Source"
 },
 "outputs": [
  {
   "name": "OLE DB Source Output",
   "columns": [
    {
     "name": "OrderSource",
     "type": "wstr",
     "length": 20
    },
    {
     "name": "OrderCount",
     "type": "i4"
    }
   ]
  }
 ]
}
```

### `Copy Order Provenance/Add Load Id` (DerivedColumn)

```
{
 "class": "DerivedColumn",
 "properties": {},
 "inputs": [
  {
   "name": "Derived Column Input",
   "columns": []
  }
 ],
 "outputs": [
  {
   "name": "Derived Column Output",
   "columns": [
    {
     "name": "LoadID",
     "type": "i4",
     "Expression": "@[User::LoadID]",
     "FriendlyExpression": "@[User::LoadID]"
    },
    {
     "name": "SourceUpper",
     "type": "wstr",
     "length": 20,
     "Expression": "UPPER(#{Package\\Copy Order Provenance\\Order Sources.Outputs[OLE DB Source Output].Columns[OrderSource]})",
     "FriendlyExpression": "UPPER(OrderSource)"
    }
   ]
  }
 ]
}
```

### `Copy Order Provenance/DimOrderProvenance` (OleDbDestination)

```
{
 "class": "OleDbDestination",
 "properties": {
  "OpenRowset": "[DimOrderProvenance]",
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
     "name": "SourceUpper",
     "type": "wstr",
     "length": 20
    },
    {
     "name": "OrderCount",
     "type": "i4"
    },
    {
     "name": "LoadID",
     "type": "i4"
    }
   ]
  }
 ]
}
```

## Order

- `Copy Order Provenance/Add Load Id` runs after `Copy Order Provenance/Order Sources` (Success (output OLE DB Source Output))
- `Copy Order Provenance/DimOrderProvenance` runs after `Copy Order Provenance/Add Load Id` (Success (output Derived Column Output))
- `Copy Order Provenance` runs after `Clear DimOrderProvenance` (Success)

## Texts to keep verbatim

`Clear DimOrderProvenance#sql` (sql):

```
DELETE FROM DimOrderProvenance
```

`Copy Order Provenance/Order Sources#sql` (sql):

```
SELECT OrderSource, COUNT(*) AS OrderCount FROM SalesOrder GROUP BY OrderSource
```

`Copy Order Provenance/DimOrderProvenance#table` (table):

```
[DimOrderProvenance]
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `cmgr_DW` | OLEDB | `SSIS_CONN_CMGR_DW` |
| `cmgr_Source` | OLEDB | `SSIS_CONN_CMGR_SOURCE` |

## Objects the header docstring must account for

- `Clear DimOrderProvenance` (task): ExecuteSQL
- `Copy Order Provenance` (task): DataFlow
- `Copy Order Provenance/Order Sources` (data flow component): source OleDbSource in data flow Copy Order Provenance
- `Copy Order Provenance/Add Load Id` (data flow component): transformation DerivedColumn in data flow Copy Order Provenance
- `Copy Order Provenance/DimOrderProvenance` (data flow component): destination OleDbDestination in data flow Copy Order Provenance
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

Disposition `converted`; stubbed: none; degraded: none; assets: `legacy2012__clear_dimorderprovenance`, `legacy2012__copy_order_provenance`.
