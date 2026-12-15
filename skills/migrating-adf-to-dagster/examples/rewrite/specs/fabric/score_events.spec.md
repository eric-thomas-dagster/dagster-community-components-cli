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

Disposition `degraded`; stubbed: none; degraded: Summarize events: runs as kusto_command_asset: the control command runs on https://trd-abc123.z1.kusto.fabric.microsoft.com, database 8e9f0a1b-2c3d-4e5f-8a9b-0c1d2e3f4a5b, with azure-kusto-data's execute_mgmt, Summarize events: service principal from AZURE_TENANT_ID, AZURE_CLIENT_ID and AZURE_CLIENT_SECRET (unset: the az CLI login), Summarize events: the database is written as the export names it (8e9f0a1b-2c3d-4e5f-8a9b-0c1d2e3f4a5b); if that is the KQL database's item id rather than its name, set its name in defs.yaml, Daily copy job: the Copy job runs as its own Fabric item (job type CopyJob) through FabricWorkspaceResource; its source and destination are the item's own, not converted, split into assets around Summarize events (score_events_summarize_events); the Python parts run as separate assets, and a run of the pipeline is a run of all of them; assets: `score_events`, `score_events_summarize_events`.
