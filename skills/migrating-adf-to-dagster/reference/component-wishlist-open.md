# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.266** (2026-12-22; the released wheel the converter's tests run against: `tests/test_registry_adoption.py`, `tests/test_registry_adoption_0_10_234.py`, `tests/test_registry_adoption_0_10_235.py`, `tests/test_registry_adoption_0_10_236.py`, `tests/test_registry_adoption_0_10_266.py`, `tests/test_trigger_conformance.py`). "Run" means executed in that environment (faked Azure, Livy, Dataverse and HTTP transports, a local fsspec stand-in, a local `http.server`, sqlite, dry runs; never a live service); "read" means checked in `component.py` there. `component-wishlist.md` is the evidence trail (written against 0.10.178 and 0.10.179); this file is only what is still open. Components do not share helpers, so each ask is per component.

## Open

**2026-12-22: no registry ask is open** (re-confirmed on 0.10.266). Rows 18 to 20 were released in 0.10.235 (templates #270) and row 21 in 0.10.236 (templates #274); the converter has adopted all four (see "Closed in 0.10.236" and "Closed in 0.10.235" below).

Re-confirmed on 0.10.266 (2026-12-22), the rows a hand-over still listed as open. Each was adopted earlier, and its run test passes on 0.10.266 in the full suite. The fields were read in that wheel's `component.py`:
- Row 3, `http_resource`: `oauth2_client_id` and `auth_type: azure_client_certificate` are still there. The runtime no longer fetches a token itself.
- Row 6, `webhook_callback_asset`: `callback_mode` and `resource_key` are still there.
- Row 7, `azure_ml_pipeline_job_asset` (`region`) and `azure_batch_task_asset` (`reference_files`, the `batch.node.windows` check behind `os: auto`) are still there.
- Row 8, `salesforce_resource`: `auth_mode: client_credentials` is still there. The converter uses `salesforce_to_file_asset`, not `salesforce_ingestion`.
- Row 17, `adls_to_database_asset` `json_path_mappings`: a relative path is still written dotted, and bracket form for a key that dotted form cannot spell (`split._yaml_safe_json_path`). The component turns the list that Dagster's Jinja rendering makes back into the path (0.10.234).
- `dagster-component search --json`: `hdinsight` and `mapreduce` return `[]`, so HDInsight stays without a component. `kusto query` returns `kusto_command_asset` (control commands) and `dataframe_from_kusto` (a query as its own asset), so a KQL query stays a stub, as noted below.

0.10.238 to 0.10.266 changed what the converter calls in two places. First, the HTTP resource now keeps one session per instance (templates #404). The runtime now closes that session itself (see "0.10.266" below). Second, `key_vault_resource` keeps one `SecretClient` (templates #405). That needs no change: the runtime keeps one KeyVaultResource per vault for the run, and the Key Vault tests in `tests/test_convert.py`, `tests/test_operations.py` and `tests/test_registry_adoption_0_10_235.py` pass on 0.10.266. The aliases removed from `sql_asset` (`connection_env_var`, `connection_env`) and `cron_schedule` (`asset_selection`) in templates #303 are not written by the converter. The op renames in templates #397 touch no component the converter emits.

Not registry gaps (kept as stubs on purpose):
- A KQL **query** (not a `.` control command) stays a stub: it has no in-pipeline result to feed later activities, and `dataframe_from_kusto` reads a query as its own asset (`test_row11_a_kql_query_is_not_a_control_command_and_stays_a_loud_stub`).
- SparkJob arguments and Fabric Spark job definition overrides that are expressions stay stubs: YAML cannot hold run-time values (`test_row16_expression_arguments_stay_a_loud_stub`).
- A Salesforce copy with no SOQL query stays a stub (ADF reads every field of the object, and the component needs the field list).
- A SalesforceV2 linked service on `login.salesforce.com` / `test.salesforce.com` stays a stub: Salesforce serves the client-credentials grant only on the org's My Domain (`test_row18_salesforce_v2_on_the_generic_login_host_stays_a_loud_stub`).
- A WebHook (or Web activity) service principal reached through a credential reference stays a stub: the export holds no client id or secret for it (`test_row19_webhook_auth_through_a_credential_reference_stays_a_loud_stub`).
- Secret values of a Custom activity's referenced linked services are never written to `linkedServices.json`: the component refuses literal credentials, and the converter drops them first and reports which (a Key Vault reference is kept).

Still with no registry ask: HDInsight MapReduce and on-demand HDInsight clusters (no component creates a cluster).

Note on SQL to JSON: the inline copy's `default=str` is the converter's own choice, not verified against ADF; if ADF writes decimals as numbers and ISO datetimes, the fix is on the inline side and the component would then match. Checked on 2026-12-14: Microsoft's format and type-mapping pages (format-json, copy-activity-schema-and-type-mapping, the Azure SQL connector's type table) give the interim types (Decimal, DateTime, Guid, Byte[]) but not how the JSON sink writes them, so this stays open until a real ADF copy's output is compared.

Not registry gaps (fixed in the converter, from the same corpus): `@{activity('x')}` used whole, blob and ADLS datasets with no container, HTTP linked service urls over their own parameters, GetMetadata `columnCount` / `structure` (control flow the converter runs itself), unfinished activities. A user-assigned managed identity on a Web activity reads its client id from `ADF_WEB_..._MI_CLIENT_ID` (`http_resource` has `azure_managed_identity_client_id`). `adls_monitor` polls (latency is the sensor interval) where a BlobEventsTrigger is pushed: by design; `event_grid_sensor` is the push alternative. HDInsight on-demand clusters stay stubs: no component creates a cluster.

## 0.10.266: runtime follow-up (released wheel; a local `http.server`; never a live service)

The skill's floor is `dagster-community-components>=0.10.266`. The tests named here are in `tests/test_registry_adoption_0_10_266.py`.

| Change | What the converter does | How verified |
|---|---|---|
| `http_resource` keeps one `requests.Session` per instance, closed by `teardown_after_execution`, and re-applies auth on reuse (templates #404) | `adf_web` builds one HTTPResource per call, outside any Dagster resource scope, so it now calls `teardown_after_execution` once the call returns or fails. `adf_http_source` closes the caller-owned session from `get_session()` (`with`) | **run** against a local `http.server`: `test_a_web_call_closes_its_http_resource_session_after_the_request` (Basic auth, one closed session per call), `test_a_failed_web_call_still_closes_its_session`, `test_an_http_linked_service_download_closes_the_session_it_owns`, `test_http_resource_keeps_one_session_per_instance_in_the_installed_wheel` |

## Closed in 0.10.236, ADOPTED by the converter (released wheel; a faked azure-batch 14.2 client; never a live service)

The skill's floor is `dagster-community-components>=0.10.236`. The tests named here are in `tests/test_registry_adoption_0_10_236.py`.

| # | Component | Verdict | How verified |
|---|---|---|---|
| 21 | `azure_batch_task_asset` `reference_files.os: auto` | ADOPTED: a Custom activity's `reference_files` carry `os: auto`. When the task is added, the component reads the linked service's pool from Batch and picks the PowerShell wrapper if the node agent SKU starts with `batch.node.windows` (or the pool is a Cloud Services pool), else `/bin/sh`; it logs the choice and records `pool_os` metadata. `ADF_BATCH_<LS>_POOL_OS` and its question are gone. The converter always uses command-line delivery (no `upload_container_url_env_var`), the only path where `auto` is read. A pool with no node agent SKU fails the run and asks for `reference_files.os` to be set to `windows` or `linux` | **run** with a faked BatchServiceClient: `test_row21_reference_files_use_os_auto_and_the_project_asks_for_no_pool_os` (Ubuntu SKU: the `/bin/sh` wrapper, `pool_os: linux`, no `POOL_OS` anywhere in the generated project or questions), `test_row21_a_windows_pool_gets_the_powershell_wrapper`, `test_row21_a_pool_with_no_node_agent_sku_fails_and_asks_for_os` (no task is added). Rows 7 and 20 now read the OS the same way |

## Closed in 0.10.235, ADOPTED by the converter (released wheel; a local `http.server` as Salesforce API, token endpoint and webhook callee, a faked Salesforce token request, a faked azure-batch 14.2 client, a local fsspec stand-in; never a live service)

The skill's floor was `dagster-community-components>=0.10.235` (now 0.10.236). The tests named here are in `tests/test_registry_adoption_0_10_235.py`.

| # | Component | Verdict | How verified |
|---|---|---|---|
| 18 | `salesforce_resource` `auth_mode: client_credentials` | ADOPTED: a SalesforceV2 (OAuth2ClientCredential) SOQL copy runs on `salesforce_to_file_asset`. Its resource uses `auth_mode: client_credentials`, `consumer_key_env_var` / `consumer_secret_env_var` = `ADF_SALESFORCE_<LS>_CLIENT_ID` / `_CLIENT_SECRET`, and `domain` from the My Domain environmentUrl. No username is written. A non-My-Domain host stays a stub | **run**: `test_row18_a_salesforce_v2_copy_logs_in_with_client_credentials_on_the_my_domain_and_writes_the_file`: the token POST to `https://contoso.my.salesforce.com/services/oauth2/token` carries the env-var key and secret, the query reaches a local server, and the CSV is written. Also `test_row18_salesforce_v2_on_the_generic_login_host_stays_a_loud_stub` |
| 19 | `webhook_callback_asset` `resource_key` | ADOPTED: a WebHook with `authentication` gets an `http_resource` of its own (`webhook_<pipeline>_<activity>`), mapped as the component README's table says. MSI becomes `azure_managed_identity` (a user-assigned one's client id from `..._MI_CLIENT_ID`). A service principal with a secret becomes `oauth2_client_credentials` (literal client id, secret env var, token URL on `AZURE_AUTHORITY_HOST`); with a certificate it becomes `azure_client_certificate`. Basic and ClientCertificate get env vars. Every secret is an env var, and `questions.py` names them | **run** against a local callee: `test_row19_a_basic_auth_webhook_sends_through_its_http_resource` (the Basic header), `test_row19_a_service_principal_webhook_takes_its_token_from_a_faked_token_endpoint` (the token request and the bearer header), `test_row19_webhook_auth_through_a_credential_reference_stays_a_loud_stub` |
| 20 | `azure_batch_task_asset` `reference_files` | ADOPTED: a Custom activity with referenceObjects or extendedProperties writes ADF's `activity.json`, `linkedServices.json` and `datasets.json`. The linked service and dataset objects come from the export, in ADF's `{name, properties}` shape. Every redacted value and every literal string under a credential-looking key is dropped and reported; a Key Vault reference is kept. `os` came from `ADF_BATCH_<LS>_POOL_OS`; since 0.10.236 it is `auto` (row 21) | **run** with a faked BatchServiceClient: `test_row20_a_custom_activity_s_reference_objects_become_reference_files_without_secrets`. The load-time secret check passes, and the decoded PowerShell wrapper writes the three files: no connection string, the Key Vault reference kept, then the command. Also `tests/test_registry_adoption_0_10_234.py::test_row7_a_custom_activity_runs_as_a_batch_task_on_a_faked_batch_client` on Linux |

## Closed in 0.10.234, ADOPTED by the converter (released wheel; a local `http.server` as token endpoint, web endpoint, webhook callee and Salesforce API, faked Azure SDK clients (CertificateCredential, ClientSecretCredential, azure-ai-ml, azure-batch 14.2, azure-kusto-data, ArtifactsClient), a local Delta table, a local fsspec stand-in, sqlite; never a live service)

The skill's floor is `dagster-community-components>=0.10.234`. All tests named here are in `tests/test_registry_adoption_0_10_234.py` unless another file is named.

| # | Component | Verdict | How verified |
|---|---|---|---|
| 3 | `http_resource` auth | ADOPTED: a ServicePrincipal Web activity runs on the resource's own `oauth2_client_credentials`, with the export's `username` as the literal `oauth2_client_id` and the token URL from `AZURE_AUTHORITY_HOST`. One with `pfx` runs on `auth_type: azure_client_certificate` | **run**: `test_row3_a_service_principal_web_call_takes_its_token_from_a_faked_token_endpoint_with_the_literal_client_id`, `test_row3_a_certificate_service_principal_web_call_runs_on_the_resource_s_azure_client_certificate_auth` |
| 6 | `webhook_callback_asset` | ADOPTED: WebHook maps url, method, body, headers, timeout and reportStatusOnCallBack, with `callback_mode: listen`. `callback_base_url` / `listen_port` come from `ADF_WEBHOOK_<PIPELINE>_<ACTIVITY>_CALLBACK_BASE_URL` / `_LISTEN_PORT`, and `questions.py` asks for the route. Secret-looking headers become `header_env_vars`. `authentication` was adopted in 0.10.235 (see above) | **run** against a local callee that POSTs back to `callBackUri`: `test_row6_a_webhook_runs_as_webhook_callback_asset_and_waits_for_the_callback` (an `Output` callback succeeds; an `Error` / 500 callback fails the asset) |
| 7 | `azure_ml_pipeline_job_asset` | ADOPTED: AzureMLExecutePipeline maps the linked service's subscription, resource group and workspace, and the activity's literal pipeline or endpoint id, version, experiment, parameters and data paths. The derived endpoint form uses `region` from `ADF_AZUREML_<LS>_REGION`. `questions.py` asks to compare that URL with the studio's REST endpoint | **run**: `test_row7_an_azure_ml_pipeline_runs_on_the_derived_endpoint_and_is_polled_with_a_faked_ml_client` (the derived PipelineSubmit URL, the body and the bearer token, then the poll through a faked `MLClient`) |
| 7 | `azure_batch_task_asset` | ADOPTED: Custom maps the Batch linked service (url, account, pool, key from `ADF_BATCH_<LS>_ACCESS_KEY`), command, resource folder (container SAS URL env var + `blob_prefix`), extendedProperties, retentionTimeInDays and a pool-scope admin auto-user. `referenceObjects` were adopted in 0.10.235 (see above) | **run** with a faked azure-batch 14.2 `BatchServiceClient`: `test_row7_a_custom_activity_runs_as_a_batch_task_on_a_faked_batch_client` (exit 0 succeeds and a non-zero exit fails; checks the task's resource file, environment and retention) |
| 8 | `salesforce_to_file_asset` + `salesforce_resource` | ADOPTED for the legacy Salesforce linked service: a SOQL copy to one delimited text file in blob / ADLS Gen2 runs on the component. It uses a `salesforce_resource` per linked service (`auth_mode: soap`, password and security token env vars, `domain` from environmentUrl). `readBehavior: queryAll` is `include_deleted`. SalesforceV2 was adopted in 0.10.235 (see above) | **run**: `test_row8_a_salesforce_copy_runs_on_salesforce_resource_s_soap_login_and_writes_the_file` (the resource's SOAP login gets the env-var secrets; queryAll against a local server; the CSV in a faked abfs has dotted relationship columns) |
| 9 | `azure_synapse` asset names | ADOPTED (previous round): `asset_key: synapse_notebook_<sanitized name>` | **run**: `tests/test_platforms.py` |
| 10 | `fabric_lakehouse_warehouse_copy` | ADOPTED: a Fabric Copy from a Lakehouse table to a Warehouse / SQL table (or the reverse) runs on the component. It maps the Lakehouse by display name (a git export's artifactId is a logicalId), the workspace from `FABRIC_WORKSPACE_ID` when it is the pipeline's own, and preCopyScript, tableOption autoCreate and the Lakehouse sink's Append / Overwrite. The fixture's `Load Sales` stays whole: a Failed dependency keeps its pipeline from splitting, and its stub says so | **run**: `test_row10_a_lakehouse_to_warehouse_copy_runs_through_deltalake_and_sqlalchemy` (a local Delta table into sqlite through the converter's `ADF_CONN_<LS>` URL; the pre-copy script runs) |
| 11 | `kusto_command_asset` | ADOPTED: a KustoQueryLanguage (Fabric) or AzureDataExplorerCommand control command runs on the component, with `command_timeout`. The Fabric fixture's `Score Events` now splits around it | **run** with a faked azure-kusto-data: `test_row11_a_kusto_control_command_runs_through_a_faked_kusto_client`; `tests/test_platforms.py::test_fabric_conversion_report` and the gates test |
| 12 | `msteams_resource` `post_teams_message` | ADOPTED: `adf_teams` sends through `post_teams_message` (a MessageCard) | **run**: `tests/test_platforms.py::test_fabric_teams_message_goes_to_the_webhook` |
| 13 | `FabricWorkspaceResource` CopyJob, `execution_data` | ADOPTED: InvokeCopyJob runs as a CopyJob item. A FabricSparkJobDefinition's mainClass, commandLineArguments, environment and default lakehouse are its `executionData`. Overrides with no executionData key (conf, ...) stay a stub | **run**: `test_row13_a_copy_job_and_a_spark_job_definition_with_overrides_run_through_fabric_workspace_resource`, `test_row13_spark_job_definition_overrides_with_no_execution_data_key_stay_a_stub` |
| 14 | `semantic_model_refresh_asset` literal ids | ADOPTED: a GUID groupId / datasetId is written as `workspace_id` / `dataset_id` | **run**: `test_row14_literal_workspace_and_model_ids_are_written_and_the_refresh_reaches_them` |
| 15 | `semantic_model_refresh_asset` ids at run time | ADOPTED: ids the export lacks become `workspace_id_env_var: PBI_WORKSPACE_ID` / `dataset_id_env_var: PBI_DATASET_ID_<SLUG>`. The rewrite example uses them too | **run**: `test_row15_ids_the_export_lacks_are_env_var_fields_read_at_run_time`; `tests/test_convert.py` (FabricPbi) |
| 16 | `azure_synapse` Spark job overrides | ADOPTED for literal overrides: args, file, className, conf, driver / executor size, numExecutors and targetBigDataPool. Expression arguments stay a stub | **run**: `test_row16_a_spark_job_with_literal_overrides_runs_on_azure_synapse_component_as_a_debug_submission`, `test_row16_expression_arguments_stay_a_loud_stub` |
| 17 | JSON path keys with a dot, space or quote | ADOPTED: such a key is written in bracket form (`['unit price']`, `["it's"]`). A key with both quote characters stays inline. The inline `_jpath` reads the same forms | **run**: `tests/test_registry_adoption.py::test_json_path_mappings_to_sql_run_on_adls_to_database_asset_and_match_the_inline_copy[odd keys]` |

## Closed in 0.10.232, verified by run and ADOPTED by the converter (released wheel; faked Blob client and fsspec, a local `http.server`, sqlite; never a live service)

| Item | Verdict | How verified |
|---|---|---|
| previous open 1: `dynamics_crm_record_upsert` dry run reads the source | ADOPTED: the generated `source.kind` is `sql` again (the `ADF_DRY_RUN` inline swap is gone) | **run**: `test_dynamics_upsert_is_offline_in_a_dry_run...`: the dry run with no database reachable materializes |
| previous open 2: alternate key matched exactly | ADOPTED (nothing to emit; the note now says the name is matched without regard to case) | **read** in 0.10.232's `dynamics_crm_resource` |
| previous open 4: JSON path mappings (templates #207) | ADOPTED: one literal JSON file with path mappings into SQL runs on `adls_to_database_asset` (`json_path_mappings`, `collection_reference`); relative paths are written dotted (open 17) | **run** with a faked Blob client: one row per document and one row per element of a collection, equal to the inline copy (which now also writes objects and arrays as JSON text) |
| previous open 5: HTTP file download (templates #210) | ADOPTED: an anonymous literal-url HTTP copy with the same format settings into blob or ADLS Gen2 runs on `http_file_download_asset` | **run** against a local `http.server` with a faked abfs: the written bytes equal the inline download's, the header and timeout carry over, the account key is passed as `account_key` |

## Closed in 0.10.230, verified by run and ADOPTED by the converter (released wheel; faked Dataverse and fsspec transports, a local `http.server`, sqlite; never a live service)

| Item (previous open #) | Verdict | How verified |
|---|---|---|
| 1: `sql_to_file_asset` datetimes in CSV | ADOPTED: SQL to delimited text in blob / ADLS runs on the component (`csv_datetime_format: str`, with `nullable_integers`, `preserve_decimals` and the dataset's delimiter, quote, header, encoding, row delimiter and null value). JSON stays inline (the records differ, see the note) | **run**: `test_sql_to_csv_runs_on_sql_to_file_asset_and_writes_the_inline_copy_s_bytes_datetimes_and_decimals_included`: the generated project's file equals `adf_copy_sql_to_csv`'s bytes; with `datetime` and `Decimal` values (as pyodbc returns them) `03:04:05` and `03:04:06.500000` are written as each value's `str()` |
| 2: `dynamics_crm_record_upsert` value conversion | ADOPTED: SQL to Dynamics / Dataverse runs on the component with a `dynamics_crm_resource` component per linked service (`entity_logical_name` + `alternate_key_name`, `page_batches`, `send_nulls` from ignoreNullValues, `fail_on_row_error`). Query parameters, isolation levels and bypass settings stay on `adf_copy_to_dynamics` | **run** against a faked Dataverse: `test_copy_sql_to_dynamics_runs_on_dynamics_crm_record_upsert_and_sends_what_the_inline_copy_sends` (the PATCH URLs and bodies equal the inline copy's; a datetime column is sent as `adf_copy_to_dynamics`'s ISO text), the failed-row and dry-run tests beside it |
| 3: `rest_api_ingestion` file sink credentials | ADOPTED: REST to blob, ADLS Gen2 and S3 runs on the component; only the keys of the path's scheme are emitted (`azure_*_env_var` for abfs, `s3_*_env_var` for s3) | **run**: `test_rest_to_blob_and_s3_runs_on_rest_api_ingestion_with_the_sink_linked_service_s_own_credentials`: the credentials reach fsspec and the records equal `adf_copy_rest`'s |
| `automation_condition_applicator` `preset` + `allow_selection` (templates #167) | ADOPTED: a pipeline nothing triggers that reads another pipeline's output gets its condition from a YAML rule (`defs/adf_automation`, `preset: eager`, `allow_selection` = its upstream pipelines), applied by `defs_with_automation_rules` in `definitions.py` | **run**: `tests/test_datasets.py::test_an_untriggered_reader_runs_when_its_upstream_pipeline_updates`: with an external source that is never materialized, the reader is requested once its upstream pipeline updates |

## Closed in 0.10.229, verified by run (released wheel; faked transports, local `http.server`, sqlite; never a live service)

| Item (previous open #) | Verdict | How verified |
|---|---|---|
| 1: `sql_to_file_asset` decimals and JSON writer options | CLOSED (`preserve_decimals`, `json_force_ascii`, `json_escape_slashes`); NOT ADOPTED: new open 1 (datetimes, JSON records) | **run**: `10.50` stays `10.50` in CSV, the same bytes as `adf_copy_sql_to_csv` for decimals |
| 2: `dynamics_crm_record_upsert` offline dry run | CLOSED (no resource, `dry_run_unresolved`); NOT ADOPTED: new open 2 (datetime values) | **run** with a fake resource: the dry run succeeds with no resource; a datetime column fails the real run |
| 3: `rest_api_ingestion` `dry_run`, `request_interval_seconds`, `<target>.{v}` keys | ADOPTED for REST to a JSON file on a file server | **run** against a local `http.server`: RANGE in the url and the query, a `$.next` link, pages without a collection reference: the same records as `adf_copy_rest`; a dry run sends nothing and writes no file |
| 4: `adls_to_database_asset` `json_lines: auto` | ADOPTED: any `.json` file to SQL | **run** with a faked Blob client: one array and one object per line land as the inline copy reads them |
| 5: `cloud_storage_copy_asset` `sink_file_naming: '.json'` | ADOPTED: several inputs converted to JSON Lines | **run**: `<stem>.json` outputs equal `adf_copy_convert`'s |

## Closed in 0.10.228, verified by run and ADOPTED by the converter (released wheel; faked transports, local fsspec stand-in, local `http.server`, sqlite; never a live service)

| Item (previous open #) | Verdict | How verified |
|---|---|---|
| 1, 1b: `sql_to_file_asset` integers and line terminator | CLOSED (`nullable_integers`, `csv_line_terminator: lf \| crlf \| cr`); NOT ADOPTED: new open 1 (decimals) | **run** on sqlite: the same bytes as `adf_copy_sql_to_csv` for integers with a NULL, text and CRLF |
| 1, 2: `dynamics_crm_record_upsert` integers and NULL keys | CLOSED; NOT ADOPTED: new open 2 (dry run reads Dataverse) | **run** with a fake resource: `{"qty": 5}`, the NULL-key row fails the run, the dry run calls the metadata lookups |
| 3: `adls_to_database_asset` JSON types and Excel `NA` | ADOPTED: JSON Lines with `json_native_types`, Excel with `read_as_text` | **run** with a faked Blob client: `'001'` stays text, 3 stays 3, a list is JSON text, Excel `NA` stays `NA` (`test_json_lines_and_excel_to_sql_run_on_adls_to_database_asset_and_keep_adf_s_values`) |
| 4: `rest_api_ingestion` as-received file sink, ADF pagination rules | CLOSED; NOT ADOPTED: new open 3 (no dry run or interval) | **run** against a local `http.server` with RANGE + EndCondition: the same records as `rest_pages` |
| 5: `cloud_storage_copy_asset` writer options, headerless names, wildcard dataframe sources | ADOPTED: conversions between delimited text, Parquet and JSON, headerless files, folder / `*` sources | **run**: the output files equal `adf_copy_convert`'s, byte for byte for CSV and JSON, frame for frame for Parquet (`test_format_conversions_run_on_cloud_storage_copy_asset_and_match_adf_copy_convert`) |
| 6: flatten duplicates, ADF's `?` | ADOPTED (`flatten_name_conflict: rename`, `wildcard_question_mark: zero_or_one`) | **run**: `a?.csv` copies `a.csv` and `a1.csv`, not `a12.csv`, as `adf_copy_files` does |
| 7: `fsspec_delete_asset` S3 credentials and emptied folders | ADOPTED (S3 env vars; `remove_empty_folders` + `remove_root_folder_if_empty` for a whole-folder recursive delete) | **run**: the folder and its subfolders are removed as by `adf_delete`; an S3 delete gets the `ADF_S3_*` env vars |
| 8: `spark_livy_batch_asset` `dry_run`, `proxy_user` | ADOPTED: `proxyUser` is `proxy_user`; gate 4 runs the asset (no skip) | **run** with a faked Livy endpoint: `proxyUser` in the POST; a dry run sends nothing |
| 9: `adls_monitor` start from now | ADOPTED (`start_from: now`) | **run** with a faked listing: the first tick records a baseline and requests no run; a later file fires one |

## Closed in 0.10.227, verified by run and ADOPTED by the converter (released wheel; faked transports, local fsspec stand-in, sqlite; never a live service)

| Item | Verdict | How verified |
|---|---|---|
| Old open 3: `cloud_storage_copy_asset` SAS / service-principal credentials, flatten, folder wildcard, modified-time window, delete after copy, S3 | ADOPTED for same-format copies. Prefixes, file lists, managed identity and certificate credentials, `?` wildcards and flatten with duplicate names stay inline | **run** against a local fsspec stand-in: flatten, a folder wildcard and a modified window give the same files as `adf_copy_files`; SAS, service principal and S3 key options reach the filesystem; a dry run reads no credential. `test_flatten_folder_wildcard_and_modified_window_run_on_cloud_storage_copy_asset_and_match_the_inline_copy`, `test_delete_files_after_completion_removes_the_copied_sources_only` and the credential tests in `tests/test_registry_adoption.py` |
| `copy_behavior: merge` + `merge_skip_header_rows` | ADOPTED for delimited text and JSON merges into a named sink file; other formats and unnamed sinks stay inline | **run**: two header CSVs merge into one header row and the same bytes as the inline merge (which now drops later headers too) |
| Old open 4: `sql_to_file_asset` CSV / JSON options | NOT ADOPTED: open item 1 | **run** on sqlite |
| Old open 1: `http_resource` client certificate, managed identity, function key header, async 202 polling | ADOPTED: ClientCertificate and system-assigned MSI Web activities are calls instead of stubs; `adf_function` sends the key through `auth_header_name: x-functions-key`; the generated 202 loop is removed | **run** with a faked transport and a faked credential |
| Old open 2: `databricks_jobs_resource` unified auth and `notebook_output` | ADOPTED: no token env var means unified auth; `runOutput` is `notebook_output`, and the second SDK call is removed | **run** with a faked `WorkspaceClient` |
| Old open 5 and 6: `dynamics_crm_record_upsert`, `dynamics_crm_resource` auth and bypass | NOT ADOPTED: open items 1 and 2 | **run** with a fake resource |
| `fsspec_delete_asset` (new) | ADOPTED for Delete over blob and ADLS Gen2; S3 and whole-folder recursive deletes stay inline (open item 7) | **run**: files deleted, a dry run deletes none, a missing single file fails |
| `wait_until_asset` `adls_path_exists` | ADOPTED for Validation over blob and ADLS Gen2 | **run** with a faked Blob client: a missing blob times out, a too-small blob waits, `child_items: false` passes on an empty folder |
| `adls_monitor` `run_config_template`, `ignore_empty_files`, `event_mode` | ADOPTED: BlobEventsTrigger (was UNMAPPED) becomes a sensor whose run config carries `@triggerBody().fileName` / `folderPath` | **run** with a faked DataLake listing; the run config is accepted by the generated job |
| `sql_asset` `named_parameters` | ADOPTED: a top-level Script whose output nothing reads runs on `sql_asset` with `:name` binds | **run**: a dry run with no connection and a sqlite run |
| `spark_livy_batch_asset` basic auth | ADOPTED: HDInsightSpark on an existing cluster (was a stub) | **run** with a faked Livy endpoint: the batch, its args and conf, basic auth and `X-Requested-By` |
| `cloud_storage_copy_asset` dataframe mode `read_as_text`, `null_value`, CSV read options | ADOPTED for one delimited file with a header row to Parquet; the rest is open item 5 | **run**: the Parquet frame equals `adf_copy_convert`'s (`'001'` kept, `NA` kept, `\N` NULL) |
| `cron_schedule` `run_config` | NOT ADOPTED, not needed: the generated `dg.ScheduleDefinition` already carries the trigger's parameters | **run**: `test_a_parameterized_schedule_trigger_puts_its_parameters_in_the_run_request` |

Not an open item (checked, by construction): two instances of `sql_server_stored_procedure_workspace` with the SAME `asset_key_prefix` still raise `DagsterInvalidDefinitionError: Duplicate asset key` (the same asset key twice). The converter writes one instance per linked service and one owner per procedure (`test_two_instances_with_the_same_prefix_still_collide_on_the_asset_key`, run on 0.10.210).

Not verified against a real server: `capture_result_set` walks `nextset()` (closed below) only on a fake DBAPI cursor, not with pyodbc and a SQL Server. The converter does not use `capture_result_set`: the ADF activity returns no result set, and a Lookup over a stored procedure feeds later activities, so it stays inline.

## Closed in 0.10.226, verified by run and ADOPTED by the converter (released wheel; faked transports, local fsspec stand-in, sqlite; never a live service)

The remaining cases named here as "open item 3" and "open item 4" were released in 0.10.227 (see above).

| Item | Verdict | How verified |
|---|---|---|
| Old ask 6 (`component-wishlist.md`): a configurable same-format file copy | CLOSED for blob copies with literal paths (account key or connection string), ADOPTED (`cloud_storage_copy_asset`); the remaining cases are open item 3 | **run**: wildcard + recursive copy through the generated project equals `adf_copy_files` on the same files; single file to folder; dry run reads no credential. `test_same_format_blob_wildcard_copy_runs_on_cloud_storage_copy_asset_and_matches_the_inline_copy` |
| No SQL-to-file component | CLOSED for Parquet, ADOPTED (`sql_to_file_asset`); CSV and JSON are open item 4 | **run** on sqlite: same frame as `adf_copy_sql_to_parquet`. `test_sql_to_parquet_runs_on_sql_to_file_asset_and_matches_the_inline_copy` |
| Web and Databricks calls had no registry resource the converter could fill | ADOPTED (`http_resource`, `databricks_jobs_resource`, `dynamics_crm_resource` from generated code) | **run** with faked transports under each resource (`tests/test_convert.py`, `tests/test_copy_conformance.py`) |

## Closed in 0.10.216, verified by run (released wheel; faked Azure client, sqlite; never a live service)

| Item | Verdict | How verified in 0.10.216 |
|---|---|---|
| `adls_to_database_asset` `null_value` alone (without `read_as_text`) coerced `'001'` to 1 | CLOSED; NOT needed by the converter (it writes `read_as_text: true` with `null_value`, which keeps every non-null cell as text) | **run**: a blob `id,zip,note` with `001`, an empty note and `NA` lands as `[(1, '001', None), (2, '002', None)]` with `null_value: ''` alone: the zero-padded column keeps its text and the 0.10.210 `UserWarning` no longer fires. Remaining difference to `read_as_text`: `NA` is NULL (pandas default missing tokens) and `id` is a number. `test_adls_to_database_asset_reproduces_the_inline_text_with_null_value_read` |

## Closed in 0.10.210, verified by run and ADOPTED by the converter (released wheel; faked Azure client, sqlite, dry run; never a live service)

| Item | Verdict | How verified in 0.10.210 |
|---|---|---|
| `sql_server_stored_procedure_workspace` `assets_by_procedure.<proc>.params`: text that reads as a number reached the call as a number (`'1.50'` as `1.5`, `'1e3'` as `1000.0`) | CLOSED, ADOPTED (a parameter that reads as a number no longer keeps the call inline: `split._coerces` and its refusal are removed) | **run**: with the typed model and `Resolver.passthrough()`, `'1.50'`, `'1e3'`, `'007'`, `'true'`, `'0x10'`, `'  5 '`, `'1_000'`, `'null'`, `'NaN'` and `'{{ env.X }}'` all arrive as the exact text, while `n: 3` stays an int and `b: true` a bool. Through the converter's generated project the dry-run log shows `'p': '1.50'` (and `'n': 3`) (`test_stored_procedure_text_parameters_that_read_as_numbers_stay_text_in_the_component_since_0_10_210`). Tradeoff: `{{ env.X }}` in a params value is not templated any more (the converter writes literals only) |

## Closed in 0.10.209, verified by run (released wheel; faked Azure client, fake cursor, sqlite; never a live service)

| Item | Verdict | How verified in 0.10.209 |
|---|---|---|
| `adls_to_database_asset` `dry_run` downloaded the blob and needed the credentials | CLOSED, ADOPTED (gate 4 no longer skips the asset) | **run** (faked Azure client): with `T_CS` unset and with it set, a `dry_run: true` materialization succeeds, the client is never built (no read recorded), and no table is written. `test_the_adls_components_dry_run_needs_no_credentials_and_downloads_nothing_since_0_10_209`; `test_gate4_no_longer_skips_the_adls_asset_...` |
| `sql_server_stored_procedure_workspace` shared defs-state key between instances (`DuplicateDefsStateKeyWarning`) | CLOSED, ADOPTED (the per-instance `defs_state.key` the converter wrote is removed) | **run**: two instances with different `asset_key_prefix` and no `defs_state` load in one code location with no warning (`a/x/dbo/P`, `b/y/dbo/P`); the converter's generated project loads and dry-runs the same way (`test_a_procedure_on_a_second_linked_service_...`). **read**: the key derives from `_instance_prefix()` |
| `capture_result_set` returned only the first result set | CLOSED, NOT ADOPTED (the activity has no result set) | **run** against a fake DBAPI cursor with `nextset()` (three result sets, an interim non-SELECT between them): `sqlserver/result_sets` holds all three and `result_set` the first. `test_capture_result_set_walks_every_result_set_of_a_procedure_on_0_10_209`. Not run with pyodbc |

## Closed in 0.10.207, verified by run and ADOPTED by the converter (released wheel; faked Azure client or fake engine or sqlite, never a live service)

- `adls_to_database_asset` `read_as_text` honours `null_value`: **run**: a blob with an empty note and `NA` writes `[('1','001',None),('2','002','NA')]` (0.10.206 wrote `''`), and the result equals what the converter's inline copy (`adf_copy_csv_to_sql`) writes from the same bytes on sqlite. Adopted: a single literal blob or ADLS Gen2 file with a header row, insert into a table, becomes this component. The test that pinned the 0.10.206 behaviour was flipped to assert the new one.
- `azure_sas_token_env_var` (with `azure_account_name_env_var`): **run** through the converter's output: the client received an `AzureSasCredential` and `https://<account>.blob.core.windows.net`. Used when the linked service's export names `sasUri` or `sasToken`. Account key and connection string: **run** (client received the key; `from_connection_string` received the string). `azure_account_url_env_var` was read, not run, and is not used (an ADF `sasUri` can be container-level, which is not an account URL).
- `compression: gzip` (ADF `compressionCodec` gzip; bzip2 maps to `bz2`, not run): **run** (a gzip blob with a semicolon delimiter and latin-1 text loaded). `row_delimiter` with `"\r"`: **run** (and a custom `null_value` marker `\N`). `row_delimiter` must be one character (pandas limit).
- `sql_server_stored_procedure_workspace` node name now carries `asset_key_prefix`: **run**: two instances with different prefixes load in one code location and dry-run; the converter emits one instance per linked service (`adf_sproc/<linked service>`). The same prefix raises `DagsterInvalidDefinitionError`.
- Parameters keep their type: **run** (dry-run log shows `{'n': 3, 'flag': True}`); the converter keeps Int16/Int32/Int64 and Boolean as typed values. Not run against SQL Server.

See `component-coverage.md` for the per-construct table (what is a component, what stays Python, and why).

## Closed in 0.10.206 and ADOPTED by the converter (run)

- `warehouse_pipeline` `dry_run`: the generated subclass is removed; the YAML sets `dry_run` from `ADF_DRY_RUN`. Run on DuckDB (`tests/test_dataflow_sql.py`).
- `sql_server_stored_procedure_workspace` `procedures:` + `dry_run`: a top-level stored procedure is a component asset. Run as a dry run with no connection (`tests/test_registry_adoption.py`); never against a SQL Server. One component per distinct `asset_key_prefix` per code location in 0.10.206 (the fixed multi-asset name collided); superseded in 0.10.207, see the closed list above. In a dry run `rows_affected` is None (**run**, unchanged in 0.10.207).
- `sql_to_database_asset` `pre_copy_script` and `column_mapping_mode: mapped_only`: used for a literal `preCopyScript` and a by-name mapping. Run on two sqlite files.
- `adls_to_database_asset` `read_as_text`, `null_value`, `encoding`, account-key credentials: read and RUN (faked Azure client), not adopted in 0.10.206 because `read_as_text` ignored `null_value`; fixed in 0.10.207 and adopted (see above).

## Closed in 0.10.200 (read; not re-run in 0.10.206)

- Old #6: `adls_to_database_asset` now has `wildcard`, `recursive`, `header_row`, `csv_quotechar`, `csv_escapechar`, `dtype_mapping`, `pre_copy_script` and `dry_run`. Not run.
- Old #7: `file_ingestion` reads an fsspec URI (`abfss://`, `s3://`) with `azure_*_env_var` settings. Not run.
- Old #9: `adls_monitor` and `servicebus_monitor` sensors emit a `RunRequest` whose run config carries `blob_name` (polling, not Event Grid delivery, so a latency difference to say in the report). Not run.
- Old #13: `polars_pipeline` sources take `has_header`, `quote_char` and `schema_overrides` (pins a zero-padded column to a string), a `url` source, and the ops `join`, `union`, `sql`, `pivot`, `lookup`, `window_calculation`. Whether each matches ADF data flow semantics (pivot naming, Rank key, null order) was not re-checked.
- Old #12: `warehouse_pipeline` sinks have `append`, `truncate_insert` and `merge` (with `merge_keys`). Read, not run.

## Not asks (limits outside the components, or design choices)

- `azure_synapse` Spark job definitions take only a name: the Synapse SDK's `begin_execute_spark_job_definition` accepts nothing else (stated in the component's own docstring).
- Fabric run parameters from earlier activities in the same run cannot come from a run config set before launch, so those notebooks stay inline through `FabricWorkspaceResource`.
- Transform conditions are expression strings in pandas, polars or SQL; an ADF data flow expression would need a second translator, so the in-process executor stays.

## Not run against the real system (treat as unproven)

Re-checked against 0.10.209: still NOT CHECKABLE here, since each needs a live service. The `warehouse_pipeline`, stored procedure and SQL copy probes above ran against DuckDB or sqlite only.

Every registry component named in `CONNECTIONS.md` and the SSIS, Synapse, Fabric, semantic-model refresh and SQL-copy assets were loaded and dry-run offline only. `fabric_workspace` was proven against a live Fabric workspace in one earlier engagement; the rest never ran against a live service.
