# SSIS package `ExportSales`: rewrite spec

Source: `cookbook/ExportSales.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Parameters

| Name | Type | Default |
|---|---|---|
| `$Project::Cmgr_DW` | 8 | "Data Source=.;Initial Catalog=AdventureWorksLTDW2016;Provider=SQLNCLI11.1;Integrated Security=SSPI;" |
| `$Project::InboundFolder` | 8 | "C:\\SSIS2016Cookbook\\Inbound" |
| `$Project::ArchiveFolder` | 8 | "C:\\SSIS2016Cookbook\\Archive" |
| `$Project::SmtpPassword` | 8 |  |

## Tasks and data flow components (6)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Export Category Summary` | DataFlow |  | DW ADO.NET |  |  | external: writes EXCEL Report Workbook |
| `Export Category Summary/Summary` | AdoNetSource | `Export Category Summary` | DW ADO.NET |  |  |  |
| `Export Category Summary/Summary Sheet` | ExcelDestination | `Export Category Summary` | Report Workbook |  |  | external: writes EXCEL Report Workbook |
| `Pivot Monthly Sales` | DataFlow |  | cmgr_DW |  |  |  |
| `Pivot Monthly Sales/Monthly` | OleDbSource | `Pivot Monthly Sales` | cmgr_DW |  |  |  |
| `Pivot Monthly Sales/Pivot` | Pivot | `Pivot Monthly Sales` |  |  |  |  |

### `Export Category Summary` (DataFlow)

```
{
 "properties": {},
 "description": "Data Flow Task"
}
```

### `Export Category Summary/Summary` (AdoNetSource)

```
{
 "class": "AdoNetSource",
 "properties": {
  "UserComponentTypeName": "Microsoft.DataReaderSourceAdapter",
  "SqlCommand": "SELECT CategoryName, Products, AvgPrice FROM CategorySummary",
  "AccessMode": "2"
 },
 "connections": {
  "IDbConnection": "DW ADO.NET"
 },
 "outputs": [
  {
   "name": "ADO NET Source Output",
   "columns": [
    {
     "name": "CategoryName",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "Products",
     "type": "i8"
    },
    {
     "name": "AvgPrice",
     "type": "numeric"
    }
   ]
  }
 ]
}
```

### `Export Category Summary/Summary Sheet` (ExcelDestination)

```
{
 "class": "ExcelDestination",
 "properties": {
  "OpenRowset": "Summary$",
  "AccessMode": "0"
 },
 "connections": {
  "OleDbConnection": "Report Workbook"
 },
 "inputs": [
  {
   "name": "Excel Destination Input",
   "columns": [
    {
     "name": "CategoryName",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "Products",
     "type": "i8"
    },
    {
     "name": "AvgPrice",
     "type": "numeric"
    }
   ]
  }
 ]
}
```

### `Pivot Monthly Sales` (DataFlow)

```
{
 "properties": {},
 "description": "Data Flow Task"
}
```

### `Pivot Monthly Sales/Monthly` (OleDbSource)

```
{
 "class": "OleDbSource",
 "properties": {
  "SqlCommand": "SELECT CategoryName, SalesMonth, Amount FROM MonthlySales",
  "AccessMode": "2"
 },
 "connections": {
  "OleDbConnection": "cmgr_DW"
 },
 "outputs": [
  {
   "name": "OLE DB Source Output",
   "columns": [
    {
     "name": "CategoryName",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "SalesMonth",
     "type": "i4"
    },
    {
     "name": "Amount",
     "type": "numeric"
    }
   ]
  }
 ]
}
```

### `Pivot Monthly Sales/Pivot` (Pivot)

```
{
 "class": "Pivot",
 "properties": {
  "PassThroughUnmatchedPivotKeys": "false"
 },
 "inputs": [
  {
   "name": "Pivot Default Input",
   "columns": []
  }
 ],
 "outputs": [
  {
   "name": "Pivot Default Output",
   "columns": [
    {
     "name": "CategoryName",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "Jan",
     "type": "numeric"
    },
    {
     "name": "Feb",
     "type": "numeric"
    }
   ]
  }
 ]
}
```

## Order

- `Export Category Summary/Summary Sheet` runs after `Export Category Summary/Summary` (Success (output ADO NET Source Output))
- `Pivot Monthly Sales/Pivot` runs after `Pivot Monthly Sales/Monthly` (Success (output OLE DB Source Output))
- `Pivot Monthly Sales` runs after `Export Category Summary` (Success)

## Texts to keep verbatim

`Export Category Summary/Summary#sql` (sql):

```
SELECT CategoryName, Products, AvgPrice FROM CategorySummary
```

`Export Category Summary/Summary Sheet#table` (table):

```
Summary$
```

`Export Category Summary/Summary Sheet#path` (path):

```
C:\SSIS2016Cookbook\Files\CategorySummary.xlsx
```

`Pivot Monthly Sales/Monthly#sql` (sql):

```
SELECT CategoryName, SalesMonth, Amount FROM MonthlySales
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `DW ADO.NET` | ADO.NET | `SSIS_CONN_DW_ADO_NET` |
| `Report Workbook` | EXCEL | `(no URL: a path or server in the steps' facts)` |
| `cmgr_DW` | OLEDB | `SSIS_CONN_CMGR_DW` |

## Objects the header docstring must account for

- `Export Category Summary` (task): DataFlow
- `Export Category Summary/Summary` (data flow component): source AdoNetSource in data flow Export Category Summary
- `Export Category Summary/Summary Sheet` (data flow component): destination ExcelDestination in data flow Export Category Summary
- `Pivot Monthly Sales` (task): DataFlow
- `Pivot Monthly Sales/Monthly` (data flow component): source OleDbSource in data flow Pivot Monthly Sales
- `Pivot Monthly Sales/Pivot` (data flow component): transformation Pivot in data flow Pivot Monthly Sales
- `DW ADO.NET` (connection manager): ADO.NET connection, read from `SSIS_CONN_DW_ADO_NET`
- `Report Workbook` (connection manager): EXCEL connection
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

Disposition `stubbed`; stubbed: ExportSales\Pivot Monthly Sales: data flow component 'Pivot' (Pivot) is not translated; degraded: none; assets: `exportsales`.
