# Microsoft Fabric Data Factory pipeline `Score Events`: rewrite spec

Source: `pipeline/Score Events`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Activities (3)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Summarize events` | KustoQueryLanguage |  | EventsKQL |  | 0.12:00:00 | external: calls an external service (KustoQueryLanguage) |
| `Score` | FabricSparkJobDefinition |  |  |  | 0.12:00:00 | external: calls an external service (FabricSparkJobDefinition) |
| `Daily copy job` | InvokeCopyJob |  |  |  | 0.12:00:00 | external: calls an external service (InvokeCopyJob) |

### `Summarize events` (KustoQueryLanguage)

```
{
 "typeProperties": {
  "command": ".set-or-append EventsDaily <| Events | summarize count() by bin(Timestamp, 1d)",
  "commandTimeout": "00:20:00"
 },
 "policy": {
  "timeout": "0.12:00:00",
  "retry": 0,
  "retryIntervalInSeconds": 30,
  "secureOutput": false,
  "secureInput": false
 },
 "linkedService": "EventsKQL"
}
```

### `Score` (FabricSparkJobDefinition)

```
{
 "typeProperties": {
  "sparkJobDefinitionId": "aa11bb22-cc33-4d44-8e55-ff6677889900",
  "workspaceId": "84912f9a-8d9a-43d0-a945-99e74142a0f2"
 },
 "dependsOn": [
  {
   "activity": "Summarize events",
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

### `Daily copy job` (InvokeCopyJob)

```
{
 "typeProperties": {
  "copyJobId": "326f1a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b",
  "workspaceId": "00000000-0000-0000-0000-000000000000",
  "sameWorkspace": true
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

- `Score` runs after `Summarize events` (Succeeded)
- `Daily copy job` runs after `Score` (Succeeded)

## Triggers

- schedule `Score Events schedule 1`: cron `*/15 * * * *` in UTC, state Stopped

## Connections (names only)

| Name | Type | Read from |
|---|---|---|
| `EventsKQL` | KustoDatabase | `ADF_CONN_EVENTSKQL` |

## Objects the header docstring must account for

- `Summarize events` (activity): KustoQueryLanguage
- `Score` (activity): FabricSparkJobDefinition
- `Daily copy job` (activity): InvokeCopyJob
- `EventsKQL` (linked service): KustoDatabase connection (settings from the environment)
- `Score Events schedule 1` (trigger): ScheduleTrigger, Stopped

## Acceptable differences

- asset keys, groups and module layout are yours
- steps that only prepare one output may be folded into it
- the converter's runtime helpers (expression evaluation, dry run) need not be reproduced: write plain Python for the expressions in the spec

## What the converter does with this unit today

Disposition `stubbed`; stubbed: KustoQueryLanguage 'Summarize events': no automatic translation (a KQL command against a Fabric KQL database (Eventhouse) has no translation: dataframe_from_kusto (registry) runs a read query as its own asset, but not a management command inside a pipeline), InvokeCopyJob 'Daily copy job': no automatic translation (a Fabric Copy job is its own item with its own source and destination; its definition (copyjob-content.json) is not converted); degraded: none; assets: `score_events`.
