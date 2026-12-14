# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.230** (the released wheel the converter's tests run against: `tests/test_registry_adoption.py`, `tests/test_trigger_conformance.py`). "Run" means executed in that environment (faked Azure, Livy, Dataverse and HTTP transports, a local fsspec stand-in, a local `http.server`, sqlite, dry runs; never a live service); "read" means checked in `component.py` there. `component-wishlist.md` is the evidence trail (written against 0.10.178 and 0.10.179); this file is only what is still open. Components do not share helpers, so each ask is per component.

## Open

0.10.230 (templates #167, #168) released the three asks of the previous open list, and the converter adopted all three (see the closed section below). Rows 1 and 2 are fixed in templates #184 (merged as aa55649c8, 2026-12-14) but not released: they close when the converter pins the release that carries them (0.10.231 or later) and drops the dry-run workaround. Rows 3 to 8 come from the held-out corpus of 158 public GitHub repos (2026-12-14, `corpus-results.md`): each is something the converter now does inline, or leaves a stub, that a component could own. Every "no component" claim was checked with `dagster-component search "..." --json` on 2026-12-14 (the searches are listed in the row).

| # | Component | What happens (0.10.230, run or read) | Ask | Effect on the converter today |
|---|---|---|---|---|
| 1 | `dynamics_crm_record_upsert` `dry_run` | **run**: the dry run writes nothing and touches no Dataverse resource, but still reads the SQL source, so it fails with "database_url_env_var ... is unset" where no database is reachable (the migration gate's dry run) | read nothing in a dry run (or skip the source read when its env var is unset), as the other components' dry runs do | the generated `source.kind` is `{{ 'inline' if env.ADF_DRY_RUN == '1' else 'sql' }}`, so a dry run reads an empty inline source (`test_dynamics_dry_run_reads_nothing_from_dataverse_nor_the_database`) |
| 2 | `dynamics_crm_resource` `get_alternate_key_attributes` | **read**: the alternate key is matched by its LogicalName or SchemaName exactly; ADF (and `adf_copy_to_dynamics`) match it case-insensitively | match the key name case-insensitively | none in practice: the converter emits the name ADF has, which is the key's own spelling; a case-mismatched export would fail at run time with "has no alternate key" |
| 3 | `http_resource` (`HTTPResource`) auth | **read**: `oauth2_client_credentials` takes the client id only through an env var name (`oauth2_client_id_env_var`), and there is no Entra ID certificate auth (`client_cert_pfx` is mutual TLS, not a token) | a literal `oauth2_client_id`, and an `azure_client_certificate` auth (tenant, client id, PFX path or base64 from an env var, its password env var, scope) that takes the token with azure-identity's `CertificateCredential` | a Web activity's service principal in the shape ADF's editor writes (`userTenant`, `username` = the application id, `password` or `pfx`: 12 in the corpus) takes its own token in the converter's runtime (`rest_auth_headers`) and hands HTTPResource a ready `auth_header_value`, so the token is not refreshed by the resource |
| 4 | `adls_to_database_asset`, `cloud_storage_copy_asset` JSON sources | **read**: JSON is flattened with `json_normalize` (or read as JSON Lines); there are no per-column JSONPath mappings. `rest_api_ingestion` has `json_path` (where the records are) and `column_map`, not per-column paths | per-column path mappings `[{path, column}]` with a `collection_reference`: a path starting with `$` reads the document, any other path the current element of the collection (one row per element), as the Copy activity's TabularTranslator does | a JSON file copied with path mappings (`$['Contact']['Email']`: 14 in 9 corpus repos) runs inline (`_read_frame` with `paths`), so it never splits to the component |
| 5 | (no component) HTTP file download | **searched** "http file download", "download url to storage": no component downloads a file over HTTP into a file store or hands it to a reformat or SQL load | an `http_file_download_asset` (url, method, headers, body, timeout, auth through `http_resource`, server certificate check) writing to an fsspec path, or a `source.kind: http` on `cloud_storage_copy_asset` | every HttpServer copy (the Covid course pattern: 12 in 6 corpus repos once parameterised urls are read) runs inline (`adf_http_source`) |
| 6 | (no component) ADF WebHook activity | **searched** "webhook", "webhook callback", "callback wait": `webhook_inbox_sensor` polls a local JSONL inbox; nothing POSTs with a callback url and blocks until the callee calls it back | a webhook-with-callback op: POST the body with a `callBackUri`, wait (with ADF's timeout) for the callback, fail on a callback whose status says so | WebHook activities (5 in 2 corpus repos) stay stubs |
| 7 | (no component) Azure Machine Learning pipelines, Azure Batch (`Custom`), HDInsight MapReduce | **searched** "azureml", "aml", "azure machine learning pipeline", "azure batch", "hdinsight", "hadoop mapreduce": no hits | `azure_ml_pipeline_job` (publish id or endpoint, experiment, parameters, wait), `azure_batch_task` (pool, command, resource files, wait) | these activity types (6, 6 and 5 in the corpus) stay stubs; HDInsight on-demand clusters stay stubs too (see below) |
| 8 | `salesforce_ingestion` / `salesforce_resource` for a Salesforce V2 Copy | **searched** "salesforce": `salesforce_ingestion` (live, dlt) and `salesforce_resource` (code) exist; **not checked** whether either writes a SOQL query's result to a blob or ADLS file as the Copy does | none yet: an adoption check on the converter's side first | SalesforceV2 to delimited text (6 in 1 corpus repo) stays a stub |

Note on SQL to JSON: the inline copy's `default=str` is the converter's own choice, not verified against ADF; if ADF writes decimals as numbers and ISO datetimes, the fix is on the inline side and the component would then match. Checked on 2026-12-14: Microsoft's format and type-mapping pages (format-json, copy-activity-schema-and-type-mapping, the Azure SQL connector's type table) give the interim types (Decimal, DateTime, Guid, Byte[]) but not how the JSON sink writes them, so this stays open until a real ADF copy's output is compared.

Not registry gaps (fixed in the converter, from the same corpus): `@{activity('x')}` used whole, blob and ADLS datasets with no container, HTTP linked service urls over their own parameters, GetMetadata `columnCount` / `structure` (control flow the converter runs itself), unfinished activities. A user-assigned managed identity on a Web activity reads its client id from `ADF_WEB_..._MI_CLIENT_ID` (`http_resource` has `azure_managed_identity_client_id`). `adls_monitor` polls (latency is the sensor interval) where a BlobEventsTrigger is pushed: by design; `event_grid_sensor` is the push alternative. HDInsight on-demand clusters stay stubs: no component creates a cluster.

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
