# Azure Data Factory pipeline `adf_First_Pipeline`: rewrite spec

Source: `pipeline/adf_First_Pipeline`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Activities (2)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Validate_adf_FileSystemInput_activity` | Validation |  | LS_FileServer |  |  | external: calls an external service (Validation) |
| `FileSystemtoBlob` | Copy |  | LS_FileServer |  | 01:00:00 | external: Copy from FileSystemSource to BlobSink is not SQL to SQL |

### `Validate_adf_FileSystemInput_activity` (Validation)

```
{
 "typeProperties": {
  "dataset": {
   "referenceName": "adf_FileSystemInput",
   "type": "DatasetReference"
  },
  "minimumSize": 0,
  "sleep": 60,
  "timeout": "00:10:00"
 },
 "dataset_definitions": {
  "adf_FileSystemInput": {
   "type": "FileShare",
   "linked_service": "LS_FileServer",
   "typeProperties": {
    "folderPath": "FTFData\\conduent\\"
   }
  }
 }
}
```

### `FileSystemtoBlob` (Copy)

```
{
 "typeProperties": {
  "sink": {
   "type": "BlobSink",
   "writeBatchSize": 0,
   "writeBatchTimeout": "00:00:00"
  },
  "source": {
   "type": "FileSystemSource"
  }
 },
 "dependsOn": [
  {
   "activity": "Validate_adf_FileSystemInput_activity",
   "conditions": [
    "Succeeded"
   ]
  }
 ],
 "policy": {
  "timeout": "01:00:00"
 },
 "datasets": {
  "inputs": [
   "adf_FileSystemInput"
  ],
  "outputs": [
   "adf_AzureBlobOutput"
  ]
 },
 "description": "copy activity",
 "dataset_definitions": {
  "adf_FileSystemInput": {
   "type": "FileShare",
   "linked_service": "LS_FileServer",
   "typeProperties": {
    "folderPath": "FTFData\\conduent\\"
   }
  },
  "adf_AzureBlobOutput": {
   "type": "AzureBlob",
   "linked_service": "LS_Storage",
   "typeProperties": {
    "folderPath": "test-new/",
    "format": {
     "firstRowAsHeader": false,
     "rowDelimiter": "\n",
     "type": "TextFormat"
    }
   }
  }
 }
}
```

## Order

- `FileSystemtoBlob` runs after `Validate_adf_FileSystemInput_activity` (Succeeded)

## Triggers

- schedule `adf_First_Pipeline_Trigger`: cron `15 19 * * *` in UTC

## Texts to keep verbatim

`Validate_adf_FileSystemInput_activity#location` (location):

```
FTFData\conduent\
```

`FileSystemtoBlob#location` (location):

```
FTFData\conduent\
```

`FileSystemtoBlob#location_2` (location):

```
test-new/
```

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `LS_FileServer` | FileServer | `ADF_CONN_LS_FILESERVER` |
| `LS_Storage` | AzureStorage | `ADF_CONN_LS_STORAGE` |

## Objects the header docstring must account for

- `Validate_adf_FileSystemInput_activity` (activity): Validation
- `FileSystemtoBlob` (activity): Copy
- `LS_FileServer` (linked service): FileServer connection (settings from the environment)
- `LS_Storage` (linked service): AzureStorage connection (settings from the environment)
- `adf_First_Pipeline_Trigger` (trigger): TumblingWindowTrigger

## Must be preserved

- trigger adf_First_Pipeline_Trigger runs once per window (Hour x 24) with windowStart / windowEnd: a time-window partition

## Acceptable differences

- asset keys, groups and module layout are yours
- steps that only prepare one output may be folded into it
- the converter's runtime helpers (expression evaluation, dry run) need not be reproduced: write plain Python for the expressions in the spec

## The header must also say how it kept

- the windows of tumbling window trigger adf_First_Pipeline_Trigger

## What the converter does with this unit today

Disposition `stubbed`; stubbed: Validation 'Validate_adf_FileSystemInput_activity': dataset 'adf_FileSystemInput' has no file location (Validation is translated over blob, ADLS Gen2, S3 and file-server datasets), Copy 'FileSystemtoBlob': FileSystemSource -> BlobSink (datasets in: adf_FileSystemInput; out: adf_AzureBlobOutput) (Copy is translated for same-format file copies (blob, ADLS Gen2, S3, file server), REST to file, delimited text to SQL and SQL to delimited text; other pairs have no translation yet); degraded: none; assets: `adf_first_pipeline`.
