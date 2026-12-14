# Azure Synapse pipeline `Score Sales`: rewrite spec

Source: `pipeline/Score Sales`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Parameters

| Name | Type | Default |
|---|---|---|
| `fileName` | string | "orders.parquet" |

## Activities (2)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Score` | SparkJob |  |  |  | 0.12:00:00 | external: calls an external service (SparkJob) |
| `Score with override` | SparkJob |  |  |  | 0.12:00:00 | external: calls an external service (SparkJob) |

### `Score` (SparkJob)

```
{
 "typeProperties": {
  "sparkJob": {
   "referenceName": "Score Sales",
   "type": "SparkJobDefinitionReference"
  }
 },
 "policy": {
  "timeout": "0.12:00:00",
  "retry": 0,
  "retryIntervalInSeconds": 30,
  "secureOutput": false,
  "secureInput": false
 }
}
```

### `Score with override` (SparkJob)

```
{
 "typeProperties": {
  "sparkJob": {
   "referenceName": "Score Sales",
   "type": "SparkJobDefinitionReference"
  },
  "args": [
   "--input",
   "@pipeline().parameters.fileName"
  ],
  "targetBigDataPool": {
   "referenceName": "sparkpool01",
   "type": "BigDataPoolReference"
  },
  "executorSize": "Medium",
  "driverSize": "Medium",
  "numExecutors": 2
 },
 "dependsOn": [
  {
   "activity": "Score",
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

## Order

- `Score with override` runs after `Score` (Succeeded)

## Triggers

- event trigger `New scoring file` (BlobEventsTrigger): {"blobPathBeginsWith": "/scoring/blobs/incoming/", "blobPathEndsWith": ".parquet", "ignoreEmptyBlobs": true, "scope": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/contoso-rg/providers/Microsoft.Storage/storageAccounts/contosodl", "events": ["Microsoft.Storage.BlobCreated"]}

## Texts to keep verbatim

`Score#item` (item):

```
Score Sales
```

`Score with override#item` (item):

```
Score Sales
```

## Objects the header docstring must account for

- `Score` (activity): SparkJob
- `Score with override` (activity): SparkJob
- `New scoring file` (trigger): BlobEventsTrigger, Started

## Must be preserved

- parameters keep their names and defaults, and a trigger's literal parameter values are passed

## Acceptable differences

- asset keys, groups and module layout are yours
- steps that only prepare one output may be folded into it
- the converter's runtime helpers (expression evaluation, dry run) need not be reproduced: write plain Python for the expressions in the spec

## What the converter does with this unit today

Disposition `stubbed`; stubbed: SparkJob 'Score': 'Score Sales' is not a valid Dagster name and AzureSynapseComponent uses it unchanged in the asset name (registry gap: no asset name override) (a Synapse Spark job definition run has no component yet), SparkJob 'Score with override': Spark job overrides (args, driverSize, executorSize, numExecutors, targetBigDataPool) cannot be passed: AzureSynapseComponent runs the job definition as saved (a Synapse Spark job definition run has no component yet); degraded: none; assets: `score_sales`.
