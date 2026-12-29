# Linked services, credentials and connections

How each linked service is reached from Dagster, and the credential rules the full edition's converter applies. Names only: never copy a value from the export. Write `CONNECTIONS.md` (one row per linked service: ADF type, Dagster resource, environment names, pipelines that use it, integration runtime) and a names-only `.env.example` from this.

## Contents

- [One resource per linked service](#one-resource-per-linked-service)
- [Linked service types](#linked-service-types)
- [What counts as a secret in the export](#what-counts-as-a-secret-in-the-export)
- [ARM templates and missing linked services](#arm-templates-and-missing-linked-services)
- [Key Vault](#key-vault)
- [REST, HTTP and Web activity authentication](#rest-http-and-web-activity-authentication)

## One resource per linked service

A linked service used by one component: the component's own `*_env_var` fields are enough. Used by several components or by hand-written assets too: register **one** resource for it (named after the linked service: `sqldw` for `SqlDw`) and point every component at it through its connection field, so credentials are set once. The fields that take a shared resource, as of 0.10.290 (read each schema):

| Component | Shared-resource field |
|---|---|
| `sql_asset`, `sql_to_file_asset`, `warehouse_pipeline` | `resource_key` |
| `sql_to_database_asset` | `source_resource_key`, `destination_resource_key` |
| `object_store_copy_asset` loading a table | `table_resource_key` |
| `http_file_download_asset`, `webhook_callback_asset` | `resource_key` (an `http_resource`) |
| `adls_monitor`, `kusto_command_asset`, `azure_ml_pipeline_job_asset`, `fabric_lakehouse_warehouse_copy`, `semantic_model_refresh_asset`, `salesforce_to_file_asset`, `dynamics_crm_record_upsert`, `spark_livy_batch_asset`, `email_send_asset` | `resource_key` |

Hand-written assets take the same resource as a parameter (`dg.ResourceParam` or a `ConfigurableResource`); check the spelling with `dagster-expert`.

## Linked service types

| ADF type | Resource (registry) | Environment names (convention) |
|---|---|---|
| AzureSqlDatabase, SqlServer, AzureSqlDW, AzureSqlMI, AzureSynapseAnalytics | `sql_url_resource`, or `mssql_resource` | `ADF_CONN_<NAME>`: a SQLAlchemy URL (`mssql+pyodbc://...?driver=ODBC+Driver+18+for+SQL+Server`) |
| AzurePostgreSql, PostgreSql(V2) / AzureMySql, MySql / Oracle(V2) / Snowflake(V2) | `sql_url_resource`, or `postgres_resource` / `mysql_resource` / `oracle_resource` / `snowflake_resource` | `ADF_CONN_<NAME>` |
| AzureBlobStorage, AzureBlobFS (ADLS Gen2), AzureStorage | `adls_resource`, or fsspec (`adlfs`) storage options | account name plus one of key, SAS, connection string, service principal: one env var each. Managed identity: `DefaultAzureCredential` (state it) |
| AmazonS3 | `aws_s3_resource`, or fsspec (`s3fs`) | key and secret env vars |
| FileServer | none: a local or UNC path on the machine running Dagster | the share must be mounted there (a network question) |
| Sftp | `sftp_resource`, or fsspec `sftp://` | host, user, key or password env vars |
| AzureFunction | `http_resource` | `ADF_FUNCTIONKEY_<NAME>` (sent as `x-functions-key`); `ADF_FUNCTIONAPP_<NAME>` when a template leaves the app URL to deploy time |
| RestService, HttpServer | `http_resource` | see the auth table below |
| AzureDatabricks | `databricks_resource` (`host` = the linked service's `domain`) | `DATABRICKS_HOST`, `DATABRICKS_TOKEN`, or unset for the SDK's unified auth |
| AzureKeyVault | `key_vault_resource` (`vault_url` = `baseUrl`) | secret names only |
| Office365 (Outlook) | `smtp_resource` | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` |
| Dynamics, DynamicsCrm, CommonDataServiceForApps | `dynamics_crm_resource` | tenant, client id, secret (or certificate path and password, or managed identity) |
| Salesforce / SalesforceV2 | `salesforce_resource` (`auth_mode: soap` / `client_credentials`) | password and security token / client id and secret |
| SapTable, SapHana | `sap_rfc_resource`, `sap_hana_resource` | |
| Lakehouse, Warehouse (Fabric) | `fabric_lakehouse_resource`; a Warehouse through its SQL endpoint and `sql_url_resource` | `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` |
| AzureSynapseArtifacts | `azure_synapse` component | `AZURE_SUBSCRIPTION_ID`, `AZURE_RESOURCE_GROUP` and the `AZURE_*` service principal |
| anything else | search the registry; none found: a small resource of your own, or keep the activity a loud `ADF-CAVEAT` stub | |

A linked service with `connectVia` naming a self-hosted integration runtime: add "the Dagster code location needs the same network path" to its row and to the pipeline's questions. A parameterised linked service (`@{linkedService().x}`) takes the values each dataset passes, or the parameters' defaults.

## What counts as a secret in the export

Treat as secret, and record only the property name: any `SecureString` value; any `AzureKeyVaultSecret` (record `store.referenceName` and `secretName`, never a value); any property whose name contains `password`, `pwd`, `secret`, `accountKey`, `sasToken`, `sasUri`, `connectionString`, `servicePrincipalKey`, `apiKey`, `credential` or `encryptedCredential`. Count what you dropped per linked service in its `CONNECTIONS.md` row.

## ARM templates and missing linked services

- A linked service left to deploy time (`"[parameters('X')]"` with no default) is named after the parameter: `ADF_CONN_X` for SQL, storage options for files (the store from the dataset's location type).
- A dataset or activity whose linked service is not in the export still works when its type says what kind of store it is: read its credentials from the same convention (`ADF_CONN_<name>`, storage options for files, a base URL env var for REST) and say so in the header and the report.

## Key Vault

A secret ADF keeps in Key Vault is read at run time through `key_vault_resource` (`DefaultAzureCredential`) when its environment variable is not set; record the secret name. Nothing is read from a vault in tests.

A SQL linked service whose whole connection string is in Key Vault holds an ADO.NET string, not a SQLAlchemy URL. Convert it at run time:

| Driver in the string | SQLAlchemy URL |
|---|---|
| SQL Server (`Server=`, `Initial Catalog=`, `User ID=` ...) | `mssql+pyodbc:///?odbc_connect=<url-encoded ODBC string>`, keywords mapped to ODBC (`Server`, `Database`, `UID`, `PWD`, `Encrypt`, `TrustServerCertificate`), driver from `ADF_ODBC_DRIVER` (default `ODBC Driver 18 for SQL Server`) |
| Npgsql (PostgreSQL) | `postgresql+psycopg2://...` |
| MySQL | `mysql+pymysql://...` |

Refuse (name it) any keyword with no ODBC equivalent rather than drop it. A linked service that keeps only its **password** in Key Vault still needs `ADF_CONN_<NAME>` set: the rest of the connection string was in the export and is not a secret, but compose the URL in the deployment, not in the repo.

## REST, HTTP and Web activity authentication

| ADF authentication | `http_resource` | Credential env vars (convention) |
|---|---|---|
| Anonymous | `auth_type: none` | |
| Basic (Digest on HttpServer: same fields) | `basic`, `auth_username_env_var`, `auth_password_env_var` | user may be literal in the export; password always from env |
| AadServicePrincipal / ServicePrincipal with a secret | `oauth2_client_credentials`, `oauth2_client_id` (the export's literal id) or `oauth2_client_id_env_var`, `oauth2_client_secret_env_var`, `oauth2_scope: <aadResourceId or resource>/.default`, token URL on `AZURE_AUTHORITY_HOST` (default `login.microsoftonline.com/<tenant>`) | |
| ServicePrincipal with a certificate (`ServicePrincipalCert`, `pfx`) | `azure_client_certificate`, `azure_tenant_id`, `azure_client_id`, `azure_client_certificate_env_var` (a .pfx path or its base64 content), `azure_client_certificate_password_env_var`, `azure_scope` | |
| MSI / ManagedServiceIdentity (system-assigned) | `azure_managed_identity`, `azure_scope` = the activity's `resource` | |
| UserAssignedManagedIdentity (a `credential` reference) | `azure_managed_identity` plus `azure_managed_identity_client_id` | the client id is **not in the export** (it names the credential): a question |
| ClientCertificate (mutual TLS, `embeddedCertData`) | `client_cert_pfx_env_var`, `client_cert_password_env_var` | |
| OAuth2ClientCredential (REST) | `oauth2_client_credentials` with `oauth2_token_url` = `tokenEndpoint`, `oauth2_scope` / `oauth2_audience` from `scope` / `resource` | |
| Literal `authHeaders` | `headers` on the call | a secure or expression header: JUDG |

Not translatable without a decision: Windows (NTLM) authentication, a certificate from the machine store (`certThumbprint`), secure or dynamic `authHeaders`, a service principal behind a credential reference. `enableServerCertificateValidation: false` turns certificate checks off for that call (`verify_ssl: false` on `http_file_download_asset`): declare it.

A REST or HTTP source with authentication is a hand-written copy on the `http_resource` (pages included); `rest_api_ingestion` and an `http(s)://` `source_url` on `object_store_copy_asset` cover anonymous services only. An HTTP file download into storage is `http_file_download_asset` (`url`, `method`, `headers`, `body`, `timeout_seconds`, `verify_ssl`, `dest_url`, `resource_key` for auth): `url` is `relativeUrl` joined to the linked service's `url`; set `dest_url`'s file name from the sink dataset, else the URL's last path segment. An HTTP dataset used by a Lookup or GetMetadata: hand-written.
