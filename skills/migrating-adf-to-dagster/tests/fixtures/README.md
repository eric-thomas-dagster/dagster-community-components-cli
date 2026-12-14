# Fixtures

Copied unmodified from Microsoft's public sample repo
https://github.com/Azure/Azure-DataFactory (MIT license, see
LICENSE-Azure-DataFactory.txt), commit d470e06.

- `arm/` are template-gallery exports in ARM form (`resources[]` with
  `Microsoft.DataFactory/factories/pipelines`, some values deploy-time
  `[parameters('x')]` strings).
- `native/` is the shape a git-integrated factory writes (one JSON file per
  pipeline, trigger, dataset, linked service). `LS-AzureSQL.json` carries a
  sample connection string with a password: it is here to test that the
  converter never copies secrets into its output.

They are teaching examples, not a customer sample. Replace or add to them
with a real export before trusting any coverage figure.

## `synapse/` and `fabric/`

Written for these tests (not copied), in the shapes the public documentation
and public sample repos show. No customer content; names, GUIDs and URLs are
made up (`contosows`, `SalesLH`, `00000000-...` workspace references).

- `synapse/` is a Synapse workspace git repo (workspace `contosows`): the
  folder layout and `publish_config.json` follow
  https://learn.microsoft.com/azure/synapse-analytics/cicd/source-control and
  microsoft/AzureSynapseEndToEndDemo `artifacts/`; the SynapseNotebook,
  SparkJob and SqlPoolStoredProcedure activities follow
  https://learn.microsoft.com/azure/synapse-analytics/synapse-notebook-activity,
  https://learn.microsoft.com/azure/synapse-analytics/data-integration/sql-pool-stored-procedure-activity
  and the REST spec (Azure/azure-rest-api-specs, synapse data-plane
  `Pipeline.json`); the default linked services follow the
  `<ws>-WorkspaceDefaultSqlServer` / `-WorkspaceDefaultStorage` pair every
  workspace repo carries. `AdventureWorksLT.json` refers to a Key Vault
  secret: the converter must report it and copy nothing.
- `fabric/` is a Fabric git-integration workspace: item folders, `.platform`
  and `.schedules` follow
  https://learn.microsoft.com/fabric/cicd/git-integration/source-code-format,
  https://learn.microsoft.com/rest/api/fabric/articles/item-management/definitions/datapipeline-definition
  and microsoft/fabric-cicd `sample/workspace`; inline `datasetSettings`,
  connection GUIDs, Lakehouse / Warehouse linked services and the
  Teams, KQL and InvokeCopyJob activity shapes follow public sample repos
  (RuiRomano/fabric-cli-powerbi-cicd-sample,
  microsoft/data-factory-testing-framework `examples/fabric`,
  microsoft/fabric-analytics-roadshow-lab). The Office 365 Outlook activity
  and system variables follow
  https://learn.microsoft.com/fabric/data-factory/expression-language.
