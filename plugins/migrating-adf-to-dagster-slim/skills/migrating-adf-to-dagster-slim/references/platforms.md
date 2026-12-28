# Azure Synapse and Microsoft Fabric Data Factory

Synapse pipelines and Fabric Data Factory pipelines use ADF's pipeline language: the same activities, dependency conditions, expressions and outcome rule. What differs is how the files are laid out, how connections are named, and a few activities only they have. Name the platform in the spec.

## Contents

- [Azure Synapse](#azure-synapse)
- [Microsoft Fabric Data Factory](#microsoft-fabric-data-factory)

## Azure Synapse

**Input.** The workspace's git repository: `pipeline/`, `dataset/` (integration datasets), `linkedService/`, `trigger/`, `dataflow/`, plus `notebook/`, `sparkJobDefinition/`, `sqlscript/`, `kqlscript/` and `publish_config.json`. Or the publish template `TemplateForWorkspace.json` (`Microsoft.Synapse/workspaces/*` resources), read like an ARM export; the workspace name is the `workspaceName` parameter's default. `integrationRuntime/`, `credential/`, `managedVirtualNetwork/` and `managedPrivateEndpoint/` are not linked services: record them as network questions.

The workspace name also appears in the default linked services `<workspace>-WorkspaceDefaultSqlServer` and `<workspace>-WorkspaceDefaultStorage`; `@pipeline().DataFactory` is that name.

| Synapse activity | Dagster | Notes |
|---|---|---|
| SynapseNotebook | `azure_synapse` (`subscription_id`, `resource_group_name`, `workspace_name`, `notebooks: [{name, parameters, asset_key}]`, `asset_overrides: {<key>: {depends_on: [...]}}`, `tenant_id` / `client_id` / `client_secret`, `dry_run`) | The notebook runs as saved with the declared parameters. `sparkPool`, `conf`, `numExecutors` on the activity are not passed: declare them. A name with spaces or punctuation needs `asset_key`. Parameters from expressions: call the Synapse artifacts API (`azure-synapse-artifacts`) from a hand-written asset |
| SparkJob (Spark job definition) | `azure_synapse` `spark_jobs: [{name, file, class_name, args, conf, driver_size, executor_size, num_executors, target_big_data_pool, asset_key}]` | Literal overrides only; `scanFolder`, `files`, `jars`, `pyFiles` overrides: JUDG |
| SqlPoolStoredProcedure | `sql_asset` `EXEC` on the dedicated pool's URL (`ADF_CONN_SQLPOOL_<POOL>`: server `<workspace>.sql.azuresynapse.net`, database = the pool) | Same rules as SqlServerStoredProcedure |
| Copy, Script, Lookup, data flows | As in mapping.md | Integration datasets are datasets |

Credentials: a service principal from `AZURE_TENANT_ID` / `AZURE_CLIENT_ID` / `AZURE_CLIENT_SECRET`, or `DefaultAzureCredential`. Never copy a workspace key.

## Microsoft Fabric Data Factory

**Input.** The workspace's git-integration folders: each item is `<name>.<Type>/` with a `.platform` file (item type, display name, `logicalId`). A pipeline is `<name>.DataPipeline/pipeline-content.json` (the same `properties.activities` shape), with its schedules in `.schedules` when present. Other items (`.Notebook`, `.Lakehouse`, `.Warehouse`, `.Dataflow`, `.SparkJobDefinition`, `.SemanticModel`) are what the activities refer to.

| Fabric construct | Dagster | Notes |
|---|---|---|
| Inline `datasetSettings` in a Copy or Lookup | A dataset defined at the call site | Name it `<pipeline>/<activity>/<side>` in the spec |
| Connection (by GUID) | An environment variable per connection (`ADF_CONN_<NAME>` for SQL; storage credentials for files), named `Connection_<first 8 characters of the GUID>` when nothing better names it | The GUID names the connection, not its secret. Only HTTP, Lakehouse and Warehouse connections have a known shape; others: a question |
| Lakehouse files | ADLS Gen2 paths on OneLake: `abfss://<workspace>@onelake.dfs.fabric.microsoft.com/<lakehouse>.Lakehouse/Files/...` | Service principal from `AZURE_*` env vars |
| Lakehouse table to or from a Warehouse / SQL table | `fabric_lakehouse_warehouse_copy` (`workspace`, `lakehouse`, `lakehouse_table`, `direction`, `sql_table`, `sql_schema`, `database_url_env_var`, `write_mode`, `pre_copy_script`) | |
| Warehouse or SQL analytics endpoint | SQL over `ADF_CONN_<WAREHOUSE>` | |
| TridentNotebook (Fabric notebook) | `fabric_workspace` (`workspace`, `notebooks`, `item_parameters`, `item_deps`, `exit_value_file`, `dry_run`) for a literal notebook and parameters; else `fabric_workspace_resource` (`workspace_id`, credential env vars) called from an asset | The notebook's exit value: `exit_value_file`, or read it in the asset |
| RefreshDataflow (Dataflow Gen2), FabricSparkJobDefinition, InvokeCopyJob | `fabric_workspace_resource` from an asset: trigger the item's job (job types `Refresh`, `sparkjob`, `CopyJob`) and wait; fail unless it ends `Completed` | Dataflow Gen1: REDESIGN. A Spark job definition's `mainClass`, `commandLineArguments`, environment and default lakehouse go in the run's `executionData`; other overrides (conf, main file, extra lakehouses, libraries): JUDG. A Copy job's source and destination are the item's own. Find items by display name; let an env var override the id (`FABRIC_ITEM_<NAME>`) |
| InvokePipeline of a pipeline in the export | Execute Pipeline rules (control-flow.md) | A Fabric pipeline outside the export: `fabric_workspace_resource` job type `Pipeline`. Of a non-Fabric operation: JUDG |
| Azure Function activity with `functionSetId` (Fabric user data functions) | Hand-written | No component; JUDG |
| PBISemanticModelRefresh | `semantic_model_refresh_asset` (`workspace_id_env_var`, `dataset_id_env_var`, `refresh_type`, `objects`, `wait_for_completion`, credential `*_env_var` fields) | A classic export holds no workspace or model id: env vars, a question |
| Teams | A message step: post the body as a MessageCard to an incoming webhook (`ADF_TEAMS_WEBHOOK_<ACTIVITY>`) from the asset, or `msteams_message_send` (`webhook_url_env_var`, `mode: summary`) when the message renders rows of an upstream asset. A failure alert: `event_automation` (`then: teams`) or `failure_alert_sensor` (`teams.webhook_url_env_var`) | The Teams connection is not copied; channel, group and mentions are reported, not reproduced. Sender identity and adaptive-card options are lost: declare it |
| KustoQueryLanguage (control command) | `kusto_command_asset` | A query, not a `.` command: SDK call in an asset |
| `.schedules` (Cron every N minutes, Daily, Weekly, Monthly) | Schedules as in [triggers.md](triggers.md), stopped | Read `schedules[].configuration`: `type`, `startDateTime`, `localTimeZoneId` (a Windows name), `times` (`HH:MM`), `weekdays`, `interval` (Cron: every N minutes), Monthly `recurrence` (every N months) and `occurrence` (`occurrenceType: DayOfMonth` with `dayOfMonth`, or `weekIndex` First to Fifth / Last with `weekDay`), `parameters`, `enabled` (false: stopped). Times whose minutes differ need one cron per minute value |
| `libraryVariables` | Environment variables, one per library variable | Not resolved from the export: ask for the values |

`@pipeline().DataFactory` in Fabric is the workspace id: read it from `FABRIC_WORKSPACE_ID`.
