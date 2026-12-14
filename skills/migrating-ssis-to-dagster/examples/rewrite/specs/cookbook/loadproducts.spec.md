# SSIS package `LoadProducts`: rewrite spec

Source: `cookbook/LoadProducts.dtsx`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Parameters

| Name | Type | Default |
|---|---|---|
| `$Project::Cmgr_DW` | 8 | "Data Source=.;Initial Catalog=AdventureWorksLTDW2016;Provider=SQLNCLI11.1;Integrated Security=SSPI;" |
| `$Project::InboundFolder` | 8 | "C:\\SSIS2016Cookbook\\Inbound" |
| `$Project::ArchiveFolder` | 8 | "C:\\SSIS2016Cookbook\\Archive" |
| `$Project::SmtpPassword` | 8 |  |
| `$Package::BatchId` | 3 | 0 |

## Variables

| Name | Type | Default | Expression |
|---|---|---|---|
| `User::RowsLoaded` | 3 | 0 |  |
| `User::CategoryCount` | 3 | 0 |  |

## Tasks and data flow components (21)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Load Products` | DataFlow |  | cmgr_DW |  |  | external: reads FLATFILE ProductsFile; writes FLATFILE RejectsFile |
| `Load Products/Products File` | FlatFileSource | `Load Products` | ProductsFile |  |  | external: reads FLATFILE ProductsFile |
| `Load Products/Clean Columns` | DerivedColumn | `Load Products` |  |  |  |  |
| `Load Products/Convert Types` | DataConversion | `Load Products` |  |  |  |  |
| `Load Products/Valid Price` | ConditionalSplit | `Load Products` |  |  |  |  |
| `Load Products/Lookup Category` | Lookup | `Load Products` | cmgr_DW |  |  |  |
| `Load Products/Count Loaded` | RowCount | `Load Products` |  |  |  |  |
| `Load Products/DimProduct` | OleDbDestination | `Load Products` | cmgr_DW |  |  |  |
| `Load Products/All Rejects` | UnionAll | `Load Products` |  |  |  |  |
| `Load Products/Reject Reason` | DerivedColumn | `Load Products` |  |  |  |  |
| `Load Products/Rejects File` | FlatFileDestination | `Load Products` | RejectsFile |  |  | external: writes FLATFILE RejectsFile |
| `Summarize Categories` | DataFlow |  | cmgr_DW |  |  |  |
| `Summarize Categories/Products` | OleDbSource | `Summarize Categories` | cmgr_DW |  |  |  |
| `Summarize Categories/Categories` | OleDbSource | `Summarize Categories` | cmgr_DW |  |  |  |
| `Summarize Categories/Join Categories` | MergeJoin | `Summarize Categories` |  |  |  |  |
| `Summarize Categories/Per Category` | Aggregate | `Summarize Categories` |  |  |  |  |
| `Summarize Categories/Sort by Products` | Sort | `Summarize Categories` |  |  |  |  |
| `Summarize Categories/Fan Out` | Multicast | `Summarize Categories` |  |  |  |  |
| `Summarize Categories/CategorySummary` | OleDbDestination | `Summarize Categories` | cmgr_DW |  |  |  |
| `Summarize Categories/Count Categories` | RowCount | `Summarize Categories` |  |  |  |  |
| `Log Row Counts` | ExecuteSQL |  | cmgr_DW |  |  |  |

### `Load Products` (DataFlow)

```
{
 "properties": {},
 "description": "Data Flow Task"
}
```

### `Load Products/Products File` (FlatFileSource)

```
{
 "class": "FlatFileSource",
 "properties": {
  "RetainNulls": "false"
 },
 "connections": {
  "FlatFileConnection": "ProductsFile"
 },
 "outputs": [
  {
   "name": "Flat File Source Output",
   "columns": [
    {
     "name": "ProductNumber",
     "type": "str",
     "length": 25
    },
    {
     "name": "Name",
     "type": "str",
     "length": 50
    },
    {
     "name": "Color",
     "type": "str",
     "length": 15
    },
    {
     "name": "ListPrice",
     "type": "str",
     "length": 20
    },
    {
     "name": "CategoryCode",
     "type": "str",
     "length": 10
    },
    {
     "name": "SellStartDate",
     "type": "str",
     "length": 20
    }
   ]
  },
  {
   "name": "Flat File Source Error Output",
   "error_output": true,
   "columns": [
    {
     "name": "Flat File Source Error Output Column",
     "type": "text"
    }
   ]
  }
 ]
}
```

### `Load Products/Clean Columns` (DerivedColumn)

```
{
 "class": "DerivedColumn",
 "properties": {},
 "inputs": [
  {
   "name": "Derived Column Input",
   "columns": [
    {
     "name": "Name",
     "type": "str",
     "length": 50,
     "Expression": "TRIM(#{Package\\Load Products\\Products File.Outputs[Flat File Source Output].Columns[Name]})",
     "FriendlyExpression": "TRIM(Name)"
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "Derived Column Output",
   "columns": [
    {
     "name": "ColorClean",
     "type": "wstr",
     "length": 15,
     "Expression": "ISNULL(#{Package\\Load Products\\Products File.Outputs[Flat File Source Output].Columns[Color]}) || TRIM(#{Package\\Load Products\\Products File.Outputs[Flat File Source Output].Columns[Color]}) == \"\" ? \"N/A\" : UPPER(LEFT(TRIM(#{Package\\Load Products\\Products File.Outputs[Flat File Source Output].Columns[Color]}),1)) + LOWER(SUBSTRING(TRIM(#{Package\\Load Products\\Products File.Outputs[Flat File Source Output].Columns[Color]}),2,14))",
     "FriendlyExpression": "ISNULL(Color) || TRIM(Color) == \"\" ? \"N/A\" : UPPER(LEFT(TRIM(Color),1)) + LOWER(SUBSTRING(TRIM(Color),2,14))"
    },
    {
     "name": "LoadDate",
     "type": "dbTimeStamp",
     "Expression": "@[System::StartTime]",
     "FriendlyExpression": "@[System::StartTime]"
    },
    {
     "name": "BatchId",
     "type": "i4",
     "Expression": "@[$Package::BatchId]",
     "FriendlyExpression": "@[$Package::BatchId]"
    }
   ]
  },
  {
   "name": "Derived Column Error Output",
   "error_output": true,
   "columns": []
  }
 ]
}
```

### `Load Products/Convert Types` (DataConversion)

```
{
 "class": "DataConversion",
 "properties": {},
 "inputs": [
  {
   "name": "Data Conversion Input",
   "columns": [
    {
     "name": "ListPrice",
     "type": "str",
     "length": 20
    },
    {
     "name": "SellStartDate",
     "type": "str",
     "length": 20
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "Data Conversion Output",
   "columns": [
    {
     "name": "ListPriceNum",
     "type": "numeric"
    },
    {
     "name": "SellStart",
     "type": "dbDate"
    }
   ]
  }
 ]
}
```

### `Load Products/Valid Price` (ConditionalSplit)

```
{
 "class": "ConditionalSplit",
 "properties": {},
 "inputs": [
  {
   "name": "Conditional Split Input",
   "columns": [
    {
     "name": "ListPriceNum",
     "type": "numeric"
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "Priced",
   "columns": []
  },
  {
   "name": "No Price",
   "columns": []
  },
  {
   "name": "Conditional Split Error Output",
   "error_output": true,
   "columns": []
  }
 ]
}
```

### `Load Products/Lookup Category` (Lookup)

```
{
 "class": "Lookup",
 "properties": {
  "SqlCommand": "SELECT CategoryCode, ProductCategoryKey FROM DimProductCategory",
  "ConnectionType": "0",
  "CacheType": "0",
  "NoMatchBehavior": "1"
 },
 "connections": {
  "OleDbConnection": "cmgr_DW"
 },
 "inputs": [
  {
   "name": "Lookup Input",
   "columns": [
    {
     "name": "CategoryCode",
     "type": "str",
     "length": 10,
     "JoinToReferenceColumn": "CategoryCode"
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "Lookup Match Output",
   "columns": [
    {
     "name": "ProductCategoryKey",
     "type": "i4",
     "CopyFromReferenceColumn": "ProductCategoryKey"
    }
   ]
  },
  {
   "name": "Lookup No Match Output",
   "columns": []
  },
  {
   "name": "Lookup Error Output",
   "error_output": true,
   "columns": []
  }
 ]
}
```

### `Load Products/Count Loaded` (RowCount)

```
{
 "class": "RowCount",
 "properties": {
  "VariableName": "User::RowsLoaded"
 },
 "inputs": [
  {
   "name": "Row Count Input 1",
   "columns": []
  }
 ],
 "outputs": [
  {
   "name": "Row Count Output 1",
   "columns": []
  }
 ]
}
```

### `Load Products/DimProduct` (OleDbDestination)

```
{
 "class": "OleDbDestination",
 "properties": {
  "OpenRowset": "[DimProduct]",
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
     "name": "ProductNumber",
     "type": "str",
     "length": 25
    },
    {
     "name": "Name",
     "type": "str",
     "length": 50
    },
    {
     "name": "ColorClean",
     "type": "wstr",
     "length": 15
    },
    {
     "name": "ListPriceNum",
     "type": "numeric"
    },
    {
     "name": "SellStart",
     "type": "dbDate"
    },
    {
     "name": "ProductCategoryKey",
     "type": "i4"
    },
    {
     "name": "LoadDate",
     "type": "dbTimeStamp"
    },
    {
     "name": "BatchId",
     "type": "i4"
    }
   ]
  }
 ]
}
```

### `Load Products/All Rejects` (UnionAll)

```
{
 "class": "UnionAll",
 "properties": {},
 "inputs": [
  {
   "name": "Union All Input 1",
   "columns": [
    {
     "name": "ProductNumber",
     "type": "str",
     "length": 25
    },
    {
     "name": "Name",
     "type": "str",
     "length": 50
    }
   ]
  },
  {
   "name": "Union All Input 2",
   "columns": [
    {
     "name": "ProductNumber",
     "type": "str",
     "length": 25
    },
    {
     "name": "Name",
     "type": "str",
     "length": 50
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "Union All Output 1",
   "columns": [
    {
     "name": "ProductNumber",
     "type": "str",
     "length": 25
    },
    {
     "name": "Name",
     "type": "str",
     "length": 50
    }
   ]
  }
 ]
}
```

### `Load Products/Reject Reason` (DerivedColumn)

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
     "name": "Reason",
     "type": "wstr",
     "length": 100,
     "Expression": "\"no list price or unknown category\"",
     "FriendlyExpression": "\"no list price or unknown category\""
    }
   ]
  }
 ]
}
```

### `Load Products/Rejects File` (FlatFileDestination)

```
{
 "class": "FlatFileDestination",
 "properties": {
  "Overwrite": "true"
 },
 "connections": {
  "FlatFileConnection": "RejectsFile"
 },
 "inputs": [
  {
   "name": "Flat File Destination Input",
   "columns": [
    {
     "name": "ProductNumber",
     "type": "str",
     "length": 25
    },
    {
     "name": "Name",
     "type": "str",
     "length": 50
    },
    {
     "name": "Reason",
     "type": "wstr",
     "length": 100
    }
   ]
  }
 ]
}
```

### `Summarize Categories` (DataFlow)

```
{
 "properties": {},
 "description": "Data Flow Task"
}
```

### `Summarize Categories/Products` (OleDbSource)

```
{
 "class": "OleDbSource",
 "properties": {
  "SqlCommand": "SELECT ProductCategoryKey, ListPrice FROM DimProduct ORDER BY ProductCategoryKey",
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
     "name": "ProductCategoryKey",
     "type": "i4"
    },
    {
     "name": "ListPrice",
     "type": "numeric"
    }
   ]
  }
 ]
}
```

### `Summarize Categories/Categories` (OleDbSource)

```
{
 "class": "OleDbSource",
 "properties": {
  "SqlCommand": "SELECT ProductCategoryKey, CategoryName FROM DimProductCategory ORDER BY ProductCategoryKey",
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
     "name": "ProductCategoryKey",
     "type": "i4"
    },
    {
     "name": "CategoryName",
     "type": "wstr",
     "length": 50
    }
   ]
  }
 ]
}
```

### `Summarize Categories/Join Categories` (MergeJoin)

```
{
 "class": "MergeJoin",
 "properties": {
  "JoinType": "2",
  "NumKeyColumns": "1",
  "TreatNullsAsEqual": "true"
 },
 "inputs": [
  {
   "name": "Merge Join Left Input",
   "columns": [
    {
     "name": "ProductCategoryKey",
     "type": "i4"
    },
    {
     "name": "ListPrice",
     "type": "numeric"
    }
   ]
  },
  {
   "name": "Merge Join Right Input",
   "columns": [
    {
     "name": "ProductCategoryKey",
     "type": "i4"
    },
    {
     "name": "CategoryName",
     "type": "wstr",
     "length": 50
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "Merge Join Output",
   "columns": [
    {
     "name": "CategoryName",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "ListPrice",
     "type": "numeric"
    }
   ]
  }
 ]
}
```

### `Summarize Categories/Per Category` (Aggregate)

```
{
 "class": "Aggregate",
 "properties": {},
 "inputs": [
  {
   "name": "Aggregate Input 1",
   "columns": [
    {
     "name": "CategoryName",
     "type": "wstr",
     "length": 50
    },
    {
     "name": "ListPrice",
     "type": "numeric"
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "Aggregate Output 1",
   "columns": [
    {
     "name": "CategoryName",
     "type": "wstr",
     "length": 50,
     "AggregationType": "0"
    },
    {
     "name": "Products",
     "type": "i8",
     "AggregationType": "2"
    },
    {
     "name": "AvgPrice",
     "type": "numeric",
     "AggregationType": "5"
    },
    {
     "name": "MaxPrice",
     "type": "numeric",
     "AggregationType": "7"
    }
   ]
  }
 ]
}
```

### `Summarize Categories/Sort by Products` (Sort)

```
{
 "class": "Sort",
 "properties": {
  "EliminateDuplicates": "false"
 },
 "inputs": [
  {
   "name": "Sort Input",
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
    },
    {
     "name": "MaxPrice",
     "type": "numeric"
    }
   ]
  }
 ],
 "outputs": [
  {
   "name": "Sort Output",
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
    },
    {
     "name": "MaxPrice",
     "type": "numeric"
    }
   ]
  }
 ]
}
```

### `Summarize Categories/Fan Out` (Multicast)

```
{
 "class": "Multicast",
 "properties": {},
 "inputs": [
  {
   "name": "Multicast Input 1",
   "columns": []
  }
 ],
 "outputs": [
  {
   "name": "Multicast Output 1",
   "columns": []
  },
  {
   "name": "Multicast Output 2",
   "columns": []
  }
 ]
}
```

### `Summarize Categories/CategorySummary` (OleDbDestination)

```
{
 "class": "OleDbDestination",
 "properties": {
  "OpenRowset": "[CategorySummary]",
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
    },
    {
     "name": "MaxPrice",
     "type": "numeric"
    }
   ]
  }
 ]
}
```

### `Summarize Categories/Count Categories` (RowCount)

```
{
 "class": "RowCount",
 "properties": {
  "VariableName": "User::CategoryCount"
 },
 "inputs": [
  {
   "name": "Row Count Input 1",
   "columns": []
  }
 ],
 "outputs": [
  {
   "name": "Row Count Output 1",
   "columns": []
  }
 ]
}
```

### `Log Row Counts` (ExecuteSQL)

```
{
 "properties": {
  "Connection": "cmgr_DW",
  "SqlStatementSource": "INSERT INTO EtlLog (BatchId, Step, RowsAffected) VALUES (?, 'LoadProducts', ?)",
  "results": [],
  "params": [
   {
    "name": "0",
    "variable": "$Package::BatchId",
    "direction": "Input",
    "dtype": "3",
    "size": "-1"
   },
   {
    "name": "1",
    "variable": "User::RowsLoaded",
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

- `Load Products/Clean Columns` runs after `Load Products/Products File` (Success (output Flat File Source Output))
- `Load Products/Convert Types` runs after `Load Products/Clean Columns` (Success (output Derived Column Output))
- `Load Products/Valid Price` runs after `Load Products/Convert Types` (Success (output Data Conversion Output))
- `Load Products/Lookup Category` runs after `Load Products/Valid Price` (Success (output Priced))
- `Load Products/Count Loaded` runs after `Load Products/Lookup Category` (Success (output Lookup Match Output))
- `Load Products/DimProduct` runs after `Load Products/Count Loaded` (Success (output Row Count Output 1))
- `Load Products/All Rejects` runs after `Load Products/Valid Price` (Success (output No Price))
- `Load Products/All Rejects` runs after `Load Products/Lookup Category` (Success (output Lookup No Match Output))
- `Load Products/Reject Reason` runs after `Load Products/All Rejects` (Success (output Union All Output 1))
- `Load Products/Rejects File` runs after `Load Products/Reject Reason` (Success (output Derived Column Output))
- `Summarize Categories/Join Categories` runs after `Summarize Categories/Products` (Success (output OLE DB Source Output))
- `Summarize Categories/Join Categories` runs after `Summarize Categories/Categories` (Success (output OLE DB Source Output))
- `Summarize Categories/Per Category` runs after `Summarize Categories/Join Categories` (Success (output Merge Join Output))
- `Summarize Categories/Sort by Products` runs after `Summarize Categories/Per Category` (Success (output Aggregate Output 1))
- `Summarize Categories/Fan Out` runs after `Summarize Categories/Sort by Products` (Success (output Sort Output))
- `Summarize Categories/CategorySummary` runs after `Summarize Categories/Fan Out` (Success (output Multicast Output 1))
- `Summarize Categories/Count Categories` runs after `Summarize Categories/Fan Out` (Success (output Multicast Output 2))
- `Summarize Categories` runs after `Load Products` (Success)
- `Log Row Counts` runs after `Summarize Categories` (Success)

## Texts to keep verbatim

`Load Products/Products File#path` (path):

```
C:\SSIS2016Cookbook\Files\Products.csv
```

`Load Products/Lookup Category#sql` (sql):

```
SELECT CategoryCode, ProductCategoryKey FROM DimProductCategory
```

`Load Products/DimProduct#table` (table):

```
[DimProduct]
```

`Load Products/Rejects File#path` (path):

```
C:\SSIS2016Cookbook\Files\ProductRejects.csv
```

`Summarize Categories/Products#sql` (sql):

```
SELECT ProductCategoryKey, ListPrice FROM DimProduct ORDER BY ProductCategoryKey
```

`Summarize Categories/Categories#sql` (sql):

```
SELECT ProductCategoryKey, CategoryName FROM DimProductCategory ORDER BY ProductCategoryKey
```

`Summarize Categories/CategorySummary#table` (table):

```
[CategorySummary]
```

`Log Row Counts#sql` (sql):

```
INSERT INTO EtlLog (BatchId, Step, RowsAffected) VALUES (?, 'LoadProducts', ?)
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `ProductsFile` | FLATFILE | `(no URL: a path or server in the steps' facts)` |
| `RejectsFile` | FLATFILE | `(no URL: a path or server in the steps' facts)` |
| `cmgr_DW` | OLEDB | `SSIS_CONN_CMGR_DW` |

## Objects the header docstring must account for

- `Load Products` (task): DataFlow
- `Load Products/Products File` (data flow component): source FlatFileSource in data flow Load Products
- `Load Products/Clean Columns` (data flow component): transformation DerivedColumn in data flow Load Products
- `Load Products/Convert Types` (data flow component): transformation DataConversion in data flow Load Products
- `Load Products/Valid Price` (data flow component): transformation ConditionalSplit in data flow Load Products
- `Load Products/Lookup Category` (data flow component): transformation Lookup in data flow Load Products
- `Load Products/Count Loaded` (data flow component): transformation RowCount in data flow Load Products
- `Load Products/DimProduct` (data flow component): destination OleDbDestination in data flow Load Products
- `Load Products/All Rejects` (data flow component): transformation UnionAll in data flow Load Products
- `Load Products/Reject Reason` (data flow component): transformation DerivedColumn in data flow Load Products
- `Load Products/Rejects File` (data flow component): destination FlatFileDestination in data flow Load Products
- `Summarize Categories` (task): DataFlow
- `Summarize Categories/Products` (data flow component): source OleDbSource in data flow Summarize Categories
- `Summarize Categories/Categories` (data flow component): source OleDbSource in data flow Summarize Categories
- `Summarize Categories/Join Categories` (data flow component): transformation MergeJoin in data flow Summarize Categories
- `Summarize Categories/Per Category` (data flow component): transformation Aggregate in data flow Summarize Categories
- `Summarize Categories/Sort by Products` (data flow component): transformation Sort in data flow Summarize Categories
- `Summarize Categories/Fan Out` (data flow component): transformation Multicast in data flow Summarize Categories
- `Summarize Categories/CategorySummary` (data flow component): destination OleDbDestination in data flow Summarize Categories
- `Summarize Categories/Count Categories` (data flow component): transformation RowCount in data flow Summarize Categories
- `Log Row Counts` (task): ExecuteSQL
- `ProductsFile` (connection manager): FLATFILE connection
- `RejectsFile` (connection manager): FLATFILE connection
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

Disposition `converted`; stubbed: none; degraded: none; assets: `loadproducts`.
