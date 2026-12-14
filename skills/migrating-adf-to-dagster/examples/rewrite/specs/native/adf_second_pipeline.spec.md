# Azure Data Factory pipeline `adf_Second_Pipeline`: rewrite spec

Source: `pipeline/adf_Second_Pipeline`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Activities (4)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `SprocStage` | SqlServerStoredProcedure |  |  | 3 | 02:00:00 | external: the activity names no connection |
| `Validate_adf_file_Dataset_activity` | Validation |  |  |  |  | external: calls an external service (Validation) |
| `CopyDataToStage` | Copy |  | LS_AzureSQL | 3 | 02:00:00 | external: Copy from BlobSource to SqlSink is not SQL to SQL |
| `Sproc2` | SqlServerStoredProcedure |  |  | 3 | 02:00:00 | external: the activity names no connection |

### `SprocStage` (SqlServerStoredProcedure)

```
{
 "typeProperties": {
  "storedProcedureName": "schema.sproc",
  "storedProcedureParameters": {
   "param1": "value1"
  }
 },
 "policy": {
  "retry": 3,
  "timeout": "02:00:00"
 }
}
```

### `Validate_adf_file_Dataset_activity` (Validation)

```
{
 "typeProperties": {
  "dataset": {
   "referenceName": "adf_file_Dataset",
   "type": "DatasetReference"
  },
  "minimumSize": 0,
  "sleep": 10,
  "timeout": "7.00:00:00"
 }
}
```

### `CopyDataToStage` (Copy)

```
{
 "typeProperties": {
  "sink": {
   "type": "SqlSink",
   "writeBatchSize": 0,
   "writeBatchTimeout": "00:00:00"
  },
  "source": {
   "type": "BlobSource"
  }
 },
 "dependsOn": [
  {
   "activity": "Validate_adf_file_Dataset_activity",
   "conditions": [
    "Succeeded"
   ]
  },
  {
   "activity": "SprocStage",
   "conditions": [
    "Succeeded"
   ]
  }
 ],
 "policy": {
  "retry": 3,
  "timeout": "02:00:00"
 },
 "datasets": {
  "inputs": [
   "adf_file_Dataset",
   "adf_stage_Dataset_truncated_"
  ],
  "outputs": [
   "adf_stage_Dataset"
  ]
 },
 "description": "Copy the data from Blob to Azure sql server.",
 "dataset_definitions": {
  "adf_stage_Dataset": {
   "type": "AzureSqlTable",
   "linked_service": "LS_AzureSQL",
   "typeProperties": {
    "tableName": "schema.table"
   }
  }
 }
}
```

### `Sproc2` (SqlServerStoredProcedure)

```
{
 "typeProperties": {
  "storedProcedureName": "schema.sproc2"
 },
 "dependsOn": [
  {
   "activity": "CopyDataToStage",
   "conditions": [
    "Succeeded"
   ]
  }
 ],
 "policy": {
  "retry": 3,
  "timeout": "02:00:00"
 }
}
```

## Order

- `CopyDataToStage` runs after `Validate_adf_file_Dataset_activity` (Succeeded)
- `CopyDataToStage` runs after `SprocStage` (Succeeded)
- `Sproc2` runs after `CopyDataToStage` (Succeeded)

## Texts to keep verbatim

`SprocStage#procedure` (procedure):

```
schema.sproc
```

`CopyDataToStage#location` (location):

```
schema.table
```

`Sproc2#procedure` (procedure):

```
schema.sproc2
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `LS_AzureSQL` | AzureSqlDatabase | `ADF_CONN_LS_AZURESQL` |

## Objects the header docstring must account for

- `SprocStage` (activity): SqlServerStoredProcedure
- `Validate_adf_file_Dataset_activity` (activity): Validation
- `CopyDataToStage` (activity): Copy
- `Sproc2` (activity): SqlServerStoredProcedure
- `LS_AzureSQL` (linked service): AzureSqlDatabase connection, read from `ADF_CONN_LS_AZURESQL`

## Must be preserved

- `SprocStage` is retried 3 time(s)
- `CopyDataToStage` is retried 3 time(s)
- `Sproc2` is retried 3 time(s)

## Acceptable differences

- asset keys, groups and module layout are yours
- steps that only prepare one output may be folded into it
- the converter's runtime helpers (expression evaluation, dry run) need not be reproduced: write plain Python for the expressions in the spec

## What the converter does with this unit today

Disposition `stubbed`; stubbed: SqlServerStoredProcedure 'SprocStage': the activity names no linked service, Validation 'Validate_adf_file_Dataset_activity': dataset 'adf_file_Dataset' is not in the export (Validation is translated over blob, ADLS Gen2, S3 and file-server datasets), Copy 'CopyDataToStage': BlobSource -> SqlSink (datasets in: adf_file_Dataset, adf_stage_Dataset_truncated_; out: adf_stage_Dataset) (Copy is translated for same-format file copies (blob, ADLS Gen2, S3, file server), REST to file, delimited text to SQL and SQL to delimited text; other pairs have no translation yet), SqlServerStoredProcedure 'Sproc2': the activity names no linked service; degraded: none; assets: `adf_second_pipeline`.
