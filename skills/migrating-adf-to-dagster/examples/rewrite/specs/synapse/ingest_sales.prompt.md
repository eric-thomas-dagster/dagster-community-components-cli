# Rewrite Azure Synapse pipeline `Ingest Sales` as idiomatic Dagster

You are writing the Dagster code for one Azure Synapse pipeline from scratch. Do not transform the activitys one for one: understand what the pipeline does from the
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

- The unit's definitions go under `src/adf_rewrite/defs/ingest_sales/` (or `src/adf_rewrite/defs/ingest_sales.py`). A folder that holds a `defs.yaml` does not load Python modules next to it: put
  registry-component YAML in `ingest_sales/components/<name>/defs.yaml` and hand-written modules in `ingest_sales/python/` (each with an `__init__.py`), and the header docstring in `ingest_sales/__init__.py`.
  Define a job named `ingest_sales` over the unit's assets and the schedule(s) from the spec.
- The first lines of **every module you write** (and of `src/<pkg>/defs/<unit_id>/__init__.py` when the unit is components-only YAML) are a docstring that accounts for every object
  under "Objects the header docstring must account for" in the spec: one line per object, `` `<id>`: replaced by `<asset key>` `` / `folded into` / `merged into` / `dropped: <reason>`
  (dropping is only for a step the source disabled). Name only the replacing asset(s) or sensor(s) in backticks right after the verb and put details after a parenthesis or a semicolon (a
  later backticked name would be read as another replacement); add `reimplemented` on a step whose SQL, command or URL you did not keep verbatim. After that list: the registry
  components and tiers used, any concurrency commands, and every behavior you could not preserve or verify (stated, not hidden).
- Secrets: environment variables and resources only.

## 5. The acceptance gates

Your rewrite is accepted only when `adf-to-dagster accept rewrite/ingest_sales.spec.json --project <project root> [--manifest migration_manifest.json] [--sql-seed seed.sql]`
passes every gate (a gate that cannot run fails; it is never skipped silently):

1. **definitions_load**: `dg check defs` passes in the project, and the definitions load.
2. **matches_spec**: every activity accounted for in the header maps to an existing asset or sensor; each "runs after" pair (3 here) is kept (the later asset is
   downstream of the earlier one, or both are folded into one asset); schedules equal the spec's (`30 5 * * *` Europe/Berlin); each event trigger (0) became an existing sensor or asset;
   retries are at least the source's; the header says how it kept 0 listed behavior(s).
3. **texts_preserved**: each SQL batch, command, URL or path in the spec (8 here) appears in your code, YAML or `.sql` files (case, whitespace, quotes and parameter
   references normalised), or its step's header line says `reimplemented`.
4. **completeness**: every object in the spec's accounting list (9 here) has a header line.
5. **generated_tests**: `tests/test_ingest_sales_rewrite.py` is written for you and run: keys, order, schedules and retries, then every asset whose activitys reach no
   external system is materialized with each SQL connection pointed at one local SQLite or DuckDB database (`--sql-engine`; `--sql-seed` creates its tables). The others are reported as not materialized.
6. **no_stub_left**: no `ADF-CAVEAT` stub in the unit's code.
7. **no_secret_values**: no credential-looking literal in your files or the generated test.
8. **no_invented_apis**: every import resolves and every component `type:` is a real class.

A rewrite that fails a gate stays **deferred** with the failure recorded; fix the cause and run the gates again. Never mark a unit complete yourself and never edit the gate results.

## 6. The converter's output (reference and fallback)

The converter's output for this unit is under `converter output (adf-to-dagster convert)` (disposition `degraded`; stubbed: none). Read it as a reference draft: it translates the source one step at a time. Do not copy its structure; use it to check you have not lost behavior.

If the rewrite cannot pass the gates, the converter's output ships. Say plainly in your final message what you could not preserve or verify.

## 7. Cost

This route spends model effort on every unit. Use it where idiomatic output matters or where the converter stubs or degrades the unit; the converter stays the default for what it
translates cleanly.
