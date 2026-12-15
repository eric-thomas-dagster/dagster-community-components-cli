# Microsoft Fabric Data Factory pipeline `Load Sales`: rewrite spec

Source: `pipeline/Load Sales`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Activities (9)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Download products` | Copy |  | Connection_e18da205 |  | 0.12:00:00 | external: Copy from BinarySource to BinarySink is not SQL to SQL |
| `Clean sales` | TridentNotebook |  |  |  | 0.12:00:00 | external: calls an external service (TridentNotebook) |
| `Refresh sales prep` | RefreshDataflow |  |  |  | 0.12:00:00 | external: calls an external service (RefreshDataflow) |
| `Copy to warehouse` | Copy |  | SalesLH |  | 0.12:00:00 | external: Copy from LakehouseTableSource to SqlDWSink is not SQL to SQL |
| `Load fact sales` | SqlServerStoredProcedure |  | SalesWH |  | 0.12:00:00 | external: a stored procedure exists only in the source database |
| `Count loaded rows` | Lookup |  | SalesWH |  | 0.12:00:00 |  |
| `Refresh sales model` | PBISemanticModelRefresh |  |  |  | 0.12:00:00 | external: calls an external service (PBISemanticModelRefresh) |
| `Notify` | ExecutePipeline |  |  |  | 0.12:00:00 | external: runs another pipeline (materialize it with that pipeline's unit) |
| `Mail on failure` | Office365Outlook |  |  |  | 0.12:00:00 | external: calls an external service (Office365Outlook) |

### `Download products` (Copy)

```
{
 "typeProperties": {
  "source": {
   "type": "BinarySource",
   "storeSettings": {
    "type": "HttpReadSettings",
    "requestMethod": "GET"
   },
   "formatSettings": {
    "type": "BinaryReadSettings"
   }
  },
  "sink": {
   "type": "BinarySink",
   "storeSettings": {
    "type": "AzureBlobFSWriteSettings"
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
   "Load_Sales__Download_products__source"
  ],
  "outputs": [
   "Load_Sales__Download_products__sink"
  ]
 },
 "dataset_definitions": {
  "Load_Sales__Download_products__source": {
   "type": "Binary",
   "linked_service": "Connection_e18da205",
   "typeProperties": {
    "location": {
     "type": "HttpServerLocation",
     "relativeUrl": "RAW-Product.csv"
    }
   }
  },
  "Load_Sales__Download_products__sink": {
   "type": "Binary",
   "linked_service": "SalesLH",
   "typeProperties": {
    "location": {
     "type": "AzureBlobFSLocation",
     "fileName": "product.csv",
     "folderPath": "SalesLH.Lakehouse/Files/raw",
     "fileSystem": {
      "value": "@pipeline().DataFactory",
      "type": "Expression"
     }
    }
   }
  }
 }
}
```

### `Clean sales` (TridentNotebook)

```
{
 "typeProperties": {
  "notebookId": "99b570c5-0c79-9dc4-4c9b-fa16c621384c",
  "workspaceId": "00000000-0000-0000-0000-000000000000",
  "parameters": {
   "run_date": {
    "value": {
     "value": "@formatDateTime(pipeline().TriggerTime, 'yyyy-MM-dd')",
     "type": "Expression"
    },
    "type": "string"
   }
  },
  "itemName": "Clean Sales",
  "itemType": "Notebook",
  "sameWorkspace": true
 },
 "dependsOn": [
  {
   "activity": "Download products",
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

### `Refresh sales prep` (RefreshDataflow)

```
{
 "typeProperties": {
  "dataflowId": "3d26c1a8-5e4b-4f0d-9c7a-2b8e6f1a4d55",
  "workspaceId": "00000000-0000-0000-0000-000000000000",
  "notifyOption": "NoNotification",
  "dataflowType": "Dataflow-Gen2",
  "itemName": "Sales Prep",
  "itemType": "Dataflow",
  "sameWorkspace": true
 },
 "dependsOn": [
  {
   "activity": "Clean sales",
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

### `Copy to warehouse` (Copy)

```
{
 "typeProperties": {
  "source": {
   "type": "LakehouseTableSource"
  },
  "sink": {
   "type": "SqlDWSink",
   "tableOption": "autoCreate",
   "allowCopyCommand": true,
   "fabricType": "DataWarehouseSink"
  },
  "enableStaging": true,
  "translator": {
   "type": "TabularTranslator",
   "typeConversion": true,
   "typeConversionSettings": {
    "allowDataTruncation": true,
    "treatBooleanAsNumber": false
   }
  }
 },
 "dependsOn": [
  {
   "activity": "Refresh sales prep",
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
 "datasets": {
  "inputs": [
   "Load_Sales__Copy_to_warehouse__source"
  ],
  "outputs": [
   "Load_Sales__Copy_to_warehouse__sink"
  ]
 },
 "dataset_definitions": {
  "Load_Sales__Copy_to_warehouse__source": {
   "type": "LakehouseTable",
   "linked_service": "SalesLH",
   "typeProperties": {
    "table": "product_clean"
   }
  },
  "Load_Sales__Copy_to_warehouse__sink": {
   "type": "AzureSqlDWTable",
   "linked_service": "SalesWH",
   "typeProperties": {
    "schema": "dbo",
    "table": "product"
   }
  }
 }
}
```

### `Load fact sales` (SqlServerStoredProcedure)

```
{
 "typeProperties": {
  "storedProcedureName": "[dbo].[load_fact_sales]",
  "storedProcedureParameters": {
   "run_date": {
    "value": {
     "value": "@formatDateTime(pipeline().TriggerTime, 'yyyy-MM-dd')",
     "type": "Expression"
    },
    "type": "String"
   }
  }
 },
 "dependsOn": [
  {
   "activity": "Copy to warehouse",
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
 "linkedService": "SalesWH"
}
```

### `Count loaded rows` (Lookup)

```
{
 "typeProperties": {
  "source": {
   "type": "SqlDWSource",
   "sqlReaderQuery": "SELECT COUNT(*) AS n FROM dbo.fact_sales",
   "queryTimeout": "02:00:00",
   "partitionOption": "None",
   "fabricType": "DataWarehouseSource"
  },
  "firstRowOnly": true,
  "dataset": {
   "referenceName": "Load_Sales__Count_loaded_rows__dataset",
   "type": "DatasetReference"
  }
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
 "dataset_definitions": {
  "Load_Sales__Count_loaded_rows__dataset": {
   "type": "AzureSqlDWTable",
   "linked_service": "SalesWH",
   "typeProperties": {
    "schema": "dbo",
    "table": "fact_sales"
   }
  }
 }
}
```

### `Refresh sales model` (PBISemanticModelRefresh)

```
{
 "typeProperties": {
  "method": "post",
  "groupId": "00000000-0000-0000-0000-000000000000",
  "datasetId": "5a7c3e1f-9b2d-4e6a-8c40-1d3f5b7a9e66",
  "commitMode": "Transactional",
  "waitOnCompletion": true,
  "operationType": "SemanticModelRefresh",
  "itemName": "Sales Model",
  "itemType": "SemanticModel",
  "sameWorkspace": true
 },
 "dependsOn": [
  {
   "activity": "Count loaded rows",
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

### `Notify` (ExecutePipeline)

```
{
 "typeProperties": {
  "pipeline": {
   "referenceName": "Notify Team",
   "type": "PipelineReference"
  },
  "parameters": {
   "rows": {
    "value": "@string(activity('Count loaded rows').output.firstRow.n)",
    "type": "Expression"
   }
  },
  "waitOnCompletion": true
 },
 "dependsOn": [
  {
   "activity": "Refresh sales model",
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

### `Mail on failure` (Office365Outlook)

```
{
 "typeProperties": {
  "inputs": {
   "method": "post",
   "path": "/v2/Mail",
   "body": {
    "To": "data-team@contoso.com",
    "Subject": "Load Sales failed",
    "Body": "<p>Run @{pipeline().RunId} failed: @{activity('Load fact sales').error.message}</p>",
    "Sensitivity": "",
    "Importance": "High"
   }
  }
 },
 "dependsOn": [
  {
   "activity": "Load fact sales",
   "conditions": [
    "Failed"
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

## Order

- `Clean sales` runs after `Download products` (Succeeded)
- `Refresh sales prep` runs after `Clean sales` (Succeeded)
- `Copy to warehouse` runs after `Refresh sales prep` (Succeeded)
- `Load fact sales` runs after `Copy to warehouse` (Succeeded)
- `Count loaded rows` runs after `Load fact sales` (Succeeded)
- `Refresh sales model` runs after `Count loaded rows` (Succeeded)
- `Notify` runs after `Refresh sales model` (Succeeded)
- `Mail on failure` runs after `Load fact sales` (Failed)

## Triggers

- schedule `Load Sales schedule 1.1`: cron `0 6 * * *` in America/Los_Angeles, state Started
- schedule `Load Sales schedule 1.2`: cron `30 18 * * *` in America/Los_Angeles, state Started

## Texts to keep verbatim

`Download products#location` (location):

```
RAW-Product.csv
```

`Download products#location_1` (location):

```
SalesLH.Lakehouse/Files/raw
```

`Download products#location_2` (location):

```
product.csv
```

`Clean sales#item` (item):

```
Clean Sales
```

`Refresh sales prep#item` (item):

```
Sales Prep
```

`Copy to warehouse#location` (location):

```
product_clean
```

`Copy to warehouse#location_6` (location):

```
dbo.product
```

`Load fact sales#procedure` (procedure):

```
[dbo].[load_fact_sales]
```

`Count loaded rows#location` (location):

```
dbo.fact_sales
```

`Count loaded rows#sql` (sql):

```
SELECT COUNT(*) AS n FROM dbo.fact_sales
```

`Refresh sales model#item` (item):

```
Sales Model
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `Connection_e18da205` | HttpServer | `ADF_CONN_CONNECTION_E18DA205` |
| `SalesLH` | AzureBlobFS | `ADF_CONN_SALESLH` |
| `SalesWH` | AzureSqlDW | `ADF_CONN_SALESWH` |

## Objects the header docstring must account for

- `Download products` (activity): Copy
- `Clean sales` (activity): TridentNotebook
- `Refresh sales prep` (activity): RefreshDataflow
- `Copy to warehouse` (activity): Copy
- `Load fact sales` (activity): SqlServerStoredProcedure
- `Count loaded rows` (activity): Lookup
- `Refresh sales model` (activity): PBISemanticModelRefresh
- `Notify` (activity): ExecutePipeline
- `Mail on failure` (activity): Office365Outlook
- `Connection_e18da205` (linked service): HttpServer connection (settings from the environment)
- `SalesLH` (linked service): AzureBlobFS connection (settings from the environment)
- `SalesWH` (linked service): AzureSqlDW connection, read from `ADF_CONN_SALESWH`
- `Load Sales schedule 1.1` (trigger): ScheduleTrigger, Started
- `Load Sales schedule 1.2` (trigger): ScheduleTrigger, Started

## Acceptable differences

- asset keys, groups and module layout are yours
- steps that only prepare one output may be folded into it
- the converter's runtime helpers (expression evaluation, dry run) need not be reproduced: write plain Python for the expressions in the spec

## The header must also say how it kept

- `Mail on failure` runs when `Load fact sales` ends Failed

## What the converter does with this unit today

Disposition `stubbed`; stubbed: Copy 'Copy to warehouse': the pipeline is not split into assets because Mail on failure depends on Load fact sales with Failed (only Succeeded dependencies survive a split) (Copy is translated for same-format file copies (blob, ADLS Gen2, S3, file server), REST to file, delimited text to SQL and SQL to delimited text; other pairs have no translation yet), PBISemanticModelRefresh 'Refresh sales model': the pipeline is not split into assets because Mail on failure depends on Load fact sales with Failed (only Succeeded dependencies survive a split) (SemanticModelRefreshAssetComponent (registry) refreshes a semantic model; it needs a literal operation type and literal options, and a pipeline that can be split); degraded: none; assets: `load_sales`.
