"""Microsoft Fabric Data Factory pipeline `Load Sales`, rewritten from its spec (rewrite route).

A chain of eight activities becomes a chain of eight assets; the failure mail becomes a run-failure sensor.

- `Download products`: replaced by `load_sales_raw_products` (GET <ADF_CONN_CONNECTION_E18DA205>/RAW-Product.csv, written as is to SalesLH.Lakehouse/Files/raw/product.csv in OneLake)
- `Clean sales`: replaced by `load_sales_clean_sales` (Fabric notebook "Clean Sales" with run_date = the trigger date yyyy-MM-dd, through the registry's FabricWorkspaceResource; depends on load_sales_raw_products)
- `Refresh sales prep`: replaced by `load_sales_sales_prep` (Fabric Dataflow Gen2 "Sales Prep", no notification; depends on load_sales_clean_sales)
- `Copy to warehouse`: replaced by `load_sales_product` (SqlAssetComponent in SalesWH; reimplemented: the Lakehouse table product_clean is read by its three-part name SalesLH.dbo.product_clean and appended to dbo.product, which is created on first use as the copy's tableOption autoCreate does; depends on load_sales_sales_prep)
- `Load fact sales`: replaced by `load_sales_fact_sales` (EXEC [dbo].[load_fact_sales] with run_date = the trigger date, in SalesWH; depends on load_sales_product)
- `Count loaded rows`: replaced by `load_sales_row_count` (SqlAssetComponent, the query verbatim, its first row returned as the asset's output; depends on load_sales_fact_sales)
- `Refresh sales model`: replaced by `load_sales_semantic_model` (SemanticModelRefreshAssetComponent, semantic model "Sales Model", transactional commit, waits for completion; depends on load_sales_row_count)
- `Notify`: replaced by `load_sales_notify` (runs what pipeline Notify Team does, inline: the message "Sales load finished: <n> rows" posted to the team's channel; reimplemented, see below; depends on load_sales_semantic_model and reads load_sales_row_count)
- `Mail on failure`: replaced by `load_sales_mail_on_failure` (run-failure sensor: when a load_sales run fails at load_sales_fact_sales, mails data-team@contoso.com "Load Sales failed", importance High, with the run id and the error message)
- `Connection_e18da205`: replaced by `ADF_CONN_CONNECTION_E18DA205` (env var holding the HTTP connection's base URL; the export has no URL)
- `SalesLH`: replaced by `FABRIC_WORKSPACE_NAME` (OneLake path abfss://<workspace>@onelake.dfs.fabric.microsoft.com/SalesLH.Lakehouse/...; credentials AZURE_TENANT_ID / AZURE_CLIENT_ID / AZURE_CLIENT_SECRET)
- `SalesWH`: replaced by `ADF_CONN_SALESWH` (env var with the warehouse's SQLAlchemy URL)
- `Load Sales schedule 1.1`: replaced by `load_sales_0600` (CronScheduleComponent 0 6 * * * America/Los_Angeles on job load_sales, stopped by default)
- `Load Sales schedule 1.2`: replaced by `load_sales_1830` (CronScheduleComponent 30 18 * * * America/Los_Angeles on the same job, stopped by default)

Outcome paths: in Fabric, Mail on failure runs when Load fact sales fails, the later activities are skipped and the run ends Failed. Here the run fails at load_sales_fact_sales,
the later assets do not run, and the sensor sends the mail: the same outcome.
Registry: SqlAssetComponent (sql_asset, tier unit), SemanticModelRefreshAssetComponent (semantic_model_refresh_asset, tier code), CronScheduleComponent (cron_schedule),
FabricWorkspaceResource (from fabric_workspace, live) for the notebook and dataflow runs. event_automation (live) can mail on run failure; it was not used because its trigger types
were not checked for a condition on the failed step. teams_notification_job posts to a webhook as a job, not as a step of this chain.
Not preserved or not verified: Notify's Teams post goes to an incoming webhook (NOTIFY_TEAM_TEAMS_WEBHOOK), so it posts as the webhook, not as the Fabric connection's user; the
copy's type conversion settings (allowDataTruncation) are not reproduced by INSERT ... SELECT; the semantic model refresh reads its workspace and model ids at load time
(`{{ env.X }}` is None when unset and the component refuses None, so an unset variable becomes a visible `unset-<NAME>` placeholder that fails the refresh, not the load); nothing ran against Fabric. Only load_sales_row_count is materialized by the gate
(against DuckDB, with a seed that creates dbo.fact_sales).
"""
