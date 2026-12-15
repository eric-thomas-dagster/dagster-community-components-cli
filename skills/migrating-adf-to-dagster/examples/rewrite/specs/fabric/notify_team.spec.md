# Microsoft Fabric Data Factory pipeline `Notify Team`: rewrite spec

Source: `pipeline/Notify Team`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.

## Parameters

| Name | Type | Default |
|---|---|---|
| `rows` | string | "0" |

## Variables

| Name | Type | Default | Expression |
|---|---|---|---|
| `msg` | String |  |  |

## Activities (2)

| Id | Type | Inside | Connection | Retries | Timeout | Notes |
|---|---|---|---|---|---|---|
| `Build message` | SetVariable |  |  |  |  |  |
| `Post to channel` | Teams |  |  |  | 0.12:00:00 | external: calls an external service (Teams) |

### `Build message` (SetVariable)

```
{
 "typeProperties": {
  "variableName": "msg",
  "value": {
   "value": "@concat('Sales load finished: ', pipeline().parameters.rows, ' rows')",
   "type": "Expression"
  }
 },
 "policy": {
  "secureOutput": false,
  "secureInput": false
 }
}
```

### `Post to channel` (Teams)

```
{
 "typeProperties": {
  "inputs": {
   "body": {
    "recipient": {
     "channelId": "19:a1b2c3d4e5f6@thread.tacv2",
     "groupId": "11111111-2222-4333-8444-555555555555"
    },
    "messageBody": {
     "value": "<p>@{variables('msg')}</p>",
     "type": "Expression"
    }
   },
   "method": "post",
   "path": "/beta/teams/conversation/message/poster/User/location/Channel"
  }
 },
 "dependsOn": [
  {
   "activity": "Build message",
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

- `Post to channel` runs after `Build message` (Succeeded)

## Objects the header docstring must account for

- `Build message` (activity): SetVariable
- `Post to channel` (activity): Teams

## Must be preserved

- parameters keep their names and defaults, and a trigger's literal parameter values are passed

## Acceptable differences

- asset keys, groups and module layout are yours
- steps that only prepare one output may be folded into it
- the converter's runtime helpers (expression evaluation, dry run) need not be reproduced: write plain Python for the expressions in the spec

## What the converter does with this unit today

Disposition `degraded`; stubbed: none; degraded: Post to channel: Fabric posts this message as the connection's user to channelId 19:a1b2c3d4e5f6@thread.tacv2, groupId 11111111-2222-4333-8444-555555555555; here it is posted to the Teams incoming webhook (or Workflows webhook) URL in ADF_TEAMS_WEBHOOK_POST_TO_CHANNEL with the registry's post_teams_message (msteams_resource) as a MessageCard whose title is the subject, so it appears as the webhook's sender, and an @mention or adaptive card is sent as text; assets: `notify_team`.
