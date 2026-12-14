# Rewrite SSIS package `LoadProducts` as idiomatic Dagster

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

- The unit's definitions go under `src/ssis_rewrite/defs/loadproducts/` (or `src/ssis_rewrite/defs/loadproducts.py`). A folder that holds a `defs.yaml` does not load Python modules next to it: put
  registry-component YAML in `loadproducts/components/<name>/defs.yaml` and hand-written modules in `loadproducts/python/` (each with an `__init__.py`), and the header docstring in `loadproducts/__init__.py`.
  Define a job named `loadproducts` over the unit's assets and the schedule(s) from the spec.
- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_id>/__init__.py` when the unit is components-only YAML) are a docstring that accounts for every object
  under "Objects the header docstring must account for" in the spec: one line per object, `` `<id>`: replaced by `<asset key>` `` / `folded into` / `merged into` / `dropped: <reason>`
  (dropping is only for a step the source disabled). Name only the replacing asset(s) or sensor(s) in backticks right after the verb and put details after a parenthesis or a semicolon (a
  later backticked name would be read as another replacement); add `reimplemented` on a step whose SQL, command or URL you did not keep verbatim. After that list: the registry
  components and tiers used, any concurrency commands, and every behavior you could not preserve or verify (stated, not hidden).
- Secrets: environment variables and resources only.

## 5. The acceptance gates

Your rewrite is accepted only when `ssis-to-dagster accept rewrite/loadproducts.spec.json --project <project root> [--manifest migration_manifest.json] [--sql-seed seed.sql]`
passes every gate (a gate that cannot run fails; it is never skipped silently):

1. **definitions_load**: `dg check defs` passes in the project, and the definitions load.
2. **matches_spec**: every task accounted for in the header maps to an existing asset or sensor; each "runs after" pair (19 here) is kept (the later asset is
   downstream of the earlier one, or both are folded into one asset); schedules equal the spec's (none); each event trigger (0) became an existing sensor or asset;
   retries are at least the source's; the header says how it kept 0 listed behavior(s).
3. **texts_preserved**: each SQL batch, command, URL or path in the spec (8 here) appears in your code, YAML or `.sql` files (case, whitespace, quotes and parameter
   references normalised), or its step's header line says `reimplemented`.
4. **completeness**: every object in the spec's accounting list (24 here) has a header line.
5. **generated_tests**: `tests/test_loadproducts_rewrite.py` is written for you and run: keys, order, schedules and retries, then every asset whose tasks reach no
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
