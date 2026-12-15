# Rewrite Microsoft Fabric Data Factory pipeline `Load Sales` as idiomatic Dagster

You are writing the Dagster code for one Microsoft Fabric Data Factory pipeline from scratch. Do not transform the activitys one for one: understand what the pipeline does from the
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
- **A loud stub is the only acceptable placeholder.** A step you cannot port raises `ADF-CAVEAT: <reason>` in the right place in the graph, with its source kept in a comment. A body that
  returns success is never acceptable, and neither is silently leaving the step out. A stub fails the `no_stub_left` gate: the unit stays deferred and the converter's output ships.
- **Pipeline parameters become run config or asset config** (`dg.Config`), with the defaults in the spec; global parameters become environment variables or a resource.
- **ForEach / Until / If / Switch** are control flow inside the asset that needs them (a Python loop or branch), or a dynamic partition / a fan-out of assets when each item is a data product. `isSequential: false` with a `batchCount` is a bounded thread pool. Say which in the header.
- **Execute Pipeline** is the called pipeline's assets as upstream dependencies (or a job that selects both), not a nested run; `waitOnCompletion: false` is a separate run (a sensor or a run request), stated in the header.
- **Copy, Script, Stored Procedure, Lookup** against SQL stores: the registry's SQL components (`sql_asset`, `sql_to_database_asset`) first; the connection URL from the spec's env var.
- **Notebooks, Spark jobs, Databricks, Synapse, Fabric items**: the registry's component for the service first (search for it); the workspace and item by name, credentials from the environment. An item named in the spec is looked up by that name.
- **Web, Webhook, Office 365, Teams**: a REST or notification component first; URLs kept verbatim; a failure alert is a run-failure sensor.
- **Pipeline concurrency** (`concurrency` in the spec) is a run-concurrency limit: a tag concurrency limit or a pool on the unit's assets, with the `dagster instance concurrency set` command in the header.
- Preserve every behavior under "Must be preserved"; the "Acceptable differences" are yours to use.

## 4. Where to write it

- The unit's definitions go under `src/adf_rewrite/defs/load_sales/` (or `src/adf_rewrite/defs/load_sales.py`). A folder that holds a `defs.yaml` does not load Python modules next to it: put
  registry-component YAML in `load_sales/components/<name>/defs.yaml` and hand-written modules in `load_sales/python/` (each with an `__init__.py`), and the header docstring in `load_sales/__init__.py`.
  Define a job named `load_sales` over the unit's assets and the schedule(s) from the spec.
- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_id>/__init__.py` when the unit is components-only YAML) are a docstring that accounts for every object
  under "Objects the header docstring must account for" in the spec: one line per object, `` `<id>`: replaced by `<asset key>` `` / `folded into` / `merged into` / `dropped: <reason>`
  (dropping is only for a step the source disabled). Name only the replacing asset(s) or sensor(s) in backticks right after the verb and put details after a parenthesis or a semicolon (a
  later backticked name would be read as another replacement); add `reimplemented` on a step whose SQL, command or URL you did not keep verbatim. After that list: the registry
  components and tiers used, any concurrency commands, and every behavior you could not preserve or verify (stated, not hidden).
- Secrets: environment variables and resources only.

## 5. The acceptance gates

Your rewrite is accepted only when `adf-to-dagster accept rewrite/load_sales.spec.json --project <project root> [--manifest migration_manifest.json] [--sql-seed seed.sql]`
passes every gate (a gate that cannot run fails; it is never skipped silently):

1. **definitions_load**: `dg check defs` passes in the project, and the definitions load.
2. **matches_spec**: every activity accounted for in the header maps to an existing asset or sensor; each "runs after" pair (8 here) is kept (the later asset is
   downstream of the earlier one, or both are folded into one asset); schedules equal the spec's (`0 6 * * *` America/Los_Angeles, `30 18 * * *` America/Los_Angeles); each event trigger (0) became an existing sensor or asset;
   retries are at least the source's; the header says how it kept 1 listed behavior(s).
3. **texts_preserved**: each SQL batch, command, URL or path in the spec (11 here) appears in your code, YAML or `.sql` files (case, whitespace, quotes and parameter
   references normalised), or its step's header line says `reimplemented`.
4. **completeness**: every object in the spec's accounting list (14 here) has a header line.
5. **generated_tests**: `tests/test_load_sales_rewrite.py` is written for you and run: keys, order, schedules and retries, then every asset whose activitys reach no
   external system is materialized with each SQL connection pointed at one local SQLite or DuckDB database (`--sql-engine`; `--sql-seed` creates its tables). The others are reported as not materialized.
6. **no_stub_left**: no `ADF-CAVEAT` stub in the unit's code.
7. **no_secret_values**: no credential-looking literal in your files or the generated test.
8. **no_invented_apis**: every import resolves and every component `type:` is a real class.

A rewrite that fails a gate stays **deferred** with the failure recorded; fix the cause and run the gates again. Never mark a unit complete yourself and never edit the gate results.

## 6. The converter's output (reference and fallback)

The converter's output for this unit is under `converter output (adf-to-dagster convert)` (disposition `stubbed`; stubbed: Copy 'Copy to warehouse': the pipeline is not split into assets because Mail on failure depends on Load fact sales with Failed (only Succeeded dependencies survive a split) (Copy is translated for same-format file copies (blob, ADLS Gen2, S3, file server), REST to file, delimited text to SQL and SQL to delimited text; other pairs have no translation yet), PBISemanticModelRefresh 'Refresh sales model': the pipeline is not split into assets because Mail on failure depends on Load fact sales with Failed (only Succeeded dependencies survive a split) (SemanticModelRefreshAssetComponent (registry) refreshes a semantic model; it needs a literal operation type and literal options, and a pipeline that can be split)). Read it as a reference draft: it translates the source one step at a time. Do not copy its structure; use it to check you have not lost behavior.

If the rewrite cannot pass the gates, the converter's output ships. Say plainly in your final message what you could not preserve or verify.

## 7. Cost

This route spends model effort on every unit. Use it where idiomatic output matters or where the converter stubs or degrades the unit; the converter stays the default for what it
translates cleanly.
