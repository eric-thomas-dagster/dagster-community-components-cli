"""Azure Synapse pipeline `Ingest Sales`, rewritten from its spec (rewrite route).

Four activities in a chain, four assets in a chain, on the source's schedule.

- `Copy orders to lake`: replaced by `ingest_sales_raw_orders` (SqlToFileAssetComponent: the source query verbatim from SalesLT.SalesOrderHeader to abfss://raw@<account>.dfs.core.windows.net/sales/orders.parquet, snappy)
- `Transform sales`: replaced by `ingest_sales_transformed` (Synapse notebook "Transform Sales" with region = emea, through azure-synapse-artifacts; depends on ingest_sales_raw_orders)
- `Load fact sales`: replaced by `ingest_sales_fact_sales` (SqlAssetComponent: EXEC [dbo].[usp_load_fact_sales] with batch_id 1 and source 'lake'; depends on ingest_sales_transformed)
- `Update statistics`: replaced by `ingest_sales_statistics` (SqlAssetComponent, the script verbatim; depends on ingest_sales_fact_sales)
- `AdventureWorksLT`: replaced by `ADF_CONN_ADVENTUREWORKSLT` (env var with the SQLAlchemy URL; the source keeps its password in Key Vault, so does the environment)
- `SqlPool_salesdw`: replaced by `ADF_CONN_SQLPOOL_SALESDW` (env var)
- `contosows-WorkspaceDefaultSqlServer`: replaced by `ADF_CONN_CONTOSOWS_WORKSPACEDEFAULTSQLSERVER` (env var)
- `contosows-WorkspaceDefaultStorage`: replaced by `INGEST_SALES_LAKE_ACCOUNT` (env vars INGEST_SALES_LAKE_ACCOUNT and AZURE_TENANT_ID / AZURE_CLIENT_ID / AZURE_CLIENT_SECRET for the abfss sink)
- `Daily ingest`: replaced by `ingest_sales_daily` (CronScheduleComponent 30 5 * * * Europe/Berlin on job ingest_sales, stopped by default; the source trigger is Started: turn it on at cutover)

Registry: SqlToFileAssetComponent (sql_to_file_asset, tier code: not live-validated against ADLS here), SqlAssetComponent (sql_asset, tier unit), CronScheduleComponent (cron_schedule).
The notebook run is hand-written (the converter runs it the same way): AzureSynapseComponent names the asset after the notebook, and "Transform Sales" is not a valid asset name.
Not preserved: partitionOption None and the 2 h query timeout of the copy, the activities' 12 h policy timeouts and the notebook's sparkPool (the notebook runs with the pool it was
saved with) are not enforced. Not verified: none of the four ran against Azure; the SQL is T-SQL, so the gate does not run it on SQLite (accepted with --no-sql).
"""
