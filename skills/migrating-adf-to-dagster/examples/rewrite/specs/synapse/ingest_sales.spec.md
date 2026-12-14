# Azure Synapse pipeline `Ingest Sales`: rewrite spec

Source: `pipeline/Ingest Sales`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Activities (4)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Copy orders to lake` | Copy |  | AdventureWorksLT |  | 0.12:00:00 | external: Copy from AzureSqlSource to ParquetSink is not SQL to SQL |
| `Transform sales` | SynapseNotebook |  |  |  | 0.12:00:00 | external: calls an external service (SynapseNotebook) |
| `Load fact sales` | SqlServerStoredProcedure |  | SqlPool_salesdw |  | 0.12:00:00 | external: a stored procedure exists only in the source database |
| `Update statistics` | Script |  | contosows-WorkspaceDefaultSqlServer |  | 0.12:00:00 |  |

### `Copy orders to lake` (Copy)

```
{
 "typeProperties": {
  "source": {
   "type": "AzureSqlSource",
   "sqlReaderQuery": "SELECT SalesOrderID, CustomerID, OrderDate, TotalDue FROM SalesLT.SalesOrderHeader",
   "queryTimeout": "02:00:00",
   "partitionOption": "None"
  },
  "sink": {
   "type": "ParquetSink",
   "storeSettings": {
    "type": "AzureBlobFSWriteSettings"
   },
   "formatSettings": {
    "type": "ParquetWriteSettings"
   }
  },
  "enableStaging": false
 },
 "policy": {
  "timeout": "0.12:00:00",
  "retry": 0,
  "retryIntervalInSeconds": 30,
  "secureOutput": false,
  "secureInput": false
 },
 "datasets": {
  "inputs": [
   "SalesOrderHeader"
  ],
  "outputs": [
   "RawSalesParquet"
  ]
 },
 "dataset_definitions": {
  "SalesOrderHeader": {
   "type": "AzureSqlTable",
   "linked_service": "AdventureWorksLT",
   "typeProperties": {
    "schema": "SalesLT",
    "table": "SalesOrderHeader"
   }
  },
  "RawSalesParquet": {
   "type": "Parquet",
   "linked_service": "contosows-WorkspaceDefaultStorage",
   "typeProperties": {
    "location": {
     "type": "AzureBlobFSLocation",
     "fileName": "orders.parquet",
     "folderPath": "sales",
     "fileSystem": "raw"
    },
    "compressionCodec": "snappy"
   }
  }
 }
}
```

### `Transform sales` (SynapseNotebook)

```
{
 "typeProperties": {
  "notebook": {
   "referenceName": "Transform Sales",
   "type": "NotebookReference"
  },
  "parameters": {
   "region": {
    "value": "emea",
    "type": "string"
   }
  },
  "snapshot": true,
  "sparkPool": {
   "referenceName": "sparkpool01",
   "type": "BigDataPoolReference"
  },
  "conf": {
   "spark.dynamicAllocation.enabled": null
  },
  "numExecutors": null
 },
 "dependsOn": [
  {
   "activity": "Copy orders to lake",
   "conditions": [
    "Succeeded"
   ]
  }
 ],
 "policy": {
  "timeout": "0.12:00:00",
  "retry": 0,
  "retryIntervalInSeconds": 30,
  "secureOutput": false,
  "secureInput": false
 }
}
```

### `Load fact sales` (SqlServerStoredProcedure)

```
{
 "typeProperties": {
  "storedProcedureName": "[dbo].[usp_load_fact_sales]",
  "storedProcedureParameters": {
   "batch_id": {
    "value": "1",
    "type": "Int"
   },
   "source": {
    "value": "lake"
   }
  }
 },
 "dependsOn": [
  {
   "activity": "Transform sales",
   "conditions": [
    "Succeeded"
   ]
  }
 ],
 "policy": {
  "timeout": "0.12:00:00",
  "retry": 0,
  "retryIntervalInSeconds": 30,
  "secureOutput": false,
  "secureInput": false
 },
 "linkedService": "SqlPool_salesdw"
}
```

### `Update statistics` (Script)

```
{
 "typeProperties": {
  "scripts": [
   {
    "type": "NonQuery",
    "text": "UPDATE STATISTICS dbo.FactSales;"
   }
  ],
  "scriptBlockExecutionTimeout": "02:00:00"
 },
 "dependsOn": [
  {
   "activity": "Load fact sales",
   "conditions": [
    "Succeeded"
   ]
  }
 ],
 "policy": {
  "timeout": "0.12:00:00",
  "retry": 0,
  "retryIntervalInSeconds": 30,
  "secureOutput": false,
  "secureInput": false
 },
 "linkedService": "contosows-WorkspaceDefaultSqlServer"
}
```

## Order

- `Transform sales` runs after `Copy orders to lake` (Succeeded)
- `Load fact sales` runs after `Transform sales` (Succeeded)
- `Update statistics` runs after `Load fact sales` (Succeeded)

## Triggers

- schedule `Daily ingest`: cron `30 5 * * *` in Europe/Berlin, state Started

## Texts to keep verbatim

`Copy orders to lake#location` (location):

```
SalesLT.SalesOrderHeader
```

`Copy orders to lake#location_1` (location):

```
sales
```

`Copy orders to lake#location_2` (location):

```
orders.parquet
```

`Copy orders to lake#location_3` (location):

```
raw
```

`Copy orders to lake#sql` (sql):

```
SELECT SalesOrderID, CustomerID, OrderDate, TotalDue FROM SalesLT.SalesOrderHeader
```

`Transform sales#item` (item):

```
Transform Sales
```

`Load fact sales#procedure` (procedure):

```
[dbo].[usp_load_fact_sales]
```

`Update statistics#sql` (sql):

```
UPDATE STATISTICS dbo.FactSales;
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `AdventureWorksLT` | AzureSqlDatabase | `ADF_CONN_ADVENTUREWORKSLT` |
| `SqlPool_salesdw` | AzureSqlDW | `ADF_CONN_SQLPOOL_SALESDW` |
| `contosows-WorkspaceDefaultSqlServer` | AzureSqlDW | `ADF_CONN_CONTOSOWS_WORKSPACEDEFAULTSQLSERVER` |
| `contosows-WorkspaceDefaultStorage` | AzureBlobFS | `ADF_CONN_CONTOSOWS_WORKSPACEDEFAULTSTORAGE` |

## Objects the header docstring must account for

- `Copy orders to lake` (activity): Copy
- `Transform sales` (activity): SynapseNotebook
- `Load fact sales` (activity): SqlServerStoredProcedure
- `Update statistics` (activity): Script
- `AdventureWorksLT` (linked service): AzureSqlDatabase connection, read from `ADF_CONN_ADVENTUREWORKSLT`
- `SqlPool_salesdw` (linked service): AzureSqlDW connection, read from `ADF_CONN_SQLPOOL_SALESDW`
- `contosows-WorkspaceDefaultSqlServer` (linked service): AzureSqlDW connection, read from `ADF_CONN_CONTOSOWS_WORKSPACEDEFAULTSQLSERVER`
- `contosows-WorkspaceDefaultStorage` (linked service): AzureBlobFS connection (settings from the environment)
- `Daily ingest` (trigger): ScheduleTrigger, Started

## Acceptable differences

- asset keys, groups and module layout are yours
- steps that only prepare one output may be folded into it
- the converter's runtime helpers (expression evaluation, dry run) need not be reproduced: write plain Python for the expressions in the spec

## What the converter does with this unit today

Disposition `degraded`; stubbed: none; degraded: partitionOption is not applied (it only parallelises the read; the rows are the same), Transform sales: not carried over: sparkPool (the notebook runs on the pool and session settings it was saved with), Transform sales: the notebook runs inline in workspace contosows through azure-synapse-artifacts (AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET or DefaultAzureCredential); its exit value is output.status.Output.result.exitValue when the run reports one, Update statistics: runs as sql_asset: each script block is one statement, run in order in one transaction committed at the end, Update statistics: nothing reads the activity's output (result sets, recordsAffected), which the asset does not return, Update statistics: scriptBlockExecutionTimeout is not enforced, split into assets around Update statistics (ingest_sales_update_statistics); the Python parts run as separate assets, and a run of the pipeline is a run of all of them; assets: `ingest_sales`, `ingest_sales_update_statistics`.
