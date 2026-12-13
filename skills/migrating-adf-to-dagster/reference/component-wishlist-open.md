# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.216** (the released wheel; a field diff of every exported class between 0.10.210 and 0.10.216 shows no removed field in a component the converter emits; the converter's tests run against it: `tests/test_registry_adoption.py`). "Run" means executed in that environment (faked Azure client, sqlite, dry-run of the stored procedure, a fake DBAPI cursor; never a live service); "read" means checked in `component.py` there. `component-wishlist.md` is the evidence trail (written against 0.10.178 and 0.10.179); this file is only what is still open. Components do not share helpers, so each ask is per component. A field diff of every exported class between 0.10.209 and 0.10.210 shows no removed field in a component the converter emits (`SqlServerStoredProcedureWorkspaceComponent.assets_by_procedure` is now a typed `SqlServerProcedureOverride` model; the converter's YAML is unchanged).

## Open

| # | Component | What happens (0.10.210, run) | Ask | Checked |
|---|---|---|---|---|
| 1 | `http_resource` | no client certificate auth; no async (202 + `Location`) polling (0.10.226, read) | certificate (PFX from an env var) auth; an option to poll a `Location` header until it stops answering 202 | Web activities with ClientCertificate auth stay stubs; polling is generated code |
| 2 | `databricks_jobs_resource` | token only (`workspace_token_env_var`); `submit_run_and_wait` returns no notebook output (0.10.226, read and run) | databricks-sdk unified auth (managed identity, Entra ID service principal); return `notebook_output.result` | MSI linked services fall back to databricks-sdk; `runOutput` is read with a second SDK call |
| 3 | `cloud_storage_copy_asset` | credentials are account key or connection string only; no flatten, merge, folder wildcard, modified-time filter or S3 credentials (0.10.226, read; key and connection string RUN with a local fsspec stand-in) | SAS token and service principal env vars; `copy_behavior` (flatten, merge); folder wildcard; modified-time window; S3 key/secret env vars | Those copies stay inline (`adf_copy_files`) |
| 4 | `sql_to_file_asset` | CSV and JSON are written with pandas defaults; no query parameters; no SAS or service principal (0.10.226, read; Parquet RUN on sqlite) | CSV delimiter, quote, escape, header, encoding, line terminator; JSON ISO dates and `arrayOfObjects`; bound parameters | SQL to CSV and JSON stay inline |
| 5 | `dynamics_crm_record_upsert` | row errors are logged and skipped (asset succeeds); `batch_size` caps the rows written; nulls are never sent; one key column; no `dry_run`; needs the entity set name (0.10.226, read) | fail on a row error; no row cap; a `send_nulls` switch; composite keys; look up the entity set and key columns from a logical name and key name; `dry_run` | The converter calls `dynamics_crm_resource` from generated code instead |
| 6 | `dynamics_crm_resource` | client secret only; no bypass headers (0.10.226, read) | certificate and managed-identity auth; `MSCRM.BypassBusinessLogicExecution` / `BypassPowerAutomateFlows` headers | Those Dynamics sinks stay stubs |

Not an open item (checked, by construction): two instances of `sql_server_stored_procedure_workspace` with the SAME `asset_key_prefix` still raise `DagsterInvalidDefinitionError: Duplicate asset key` (the same asset key twice). The converter writes one instance per linked service and one owner per procedure (`test_two_instances_with_the_same_prefix_still_collide_on_the_asset_key`, run on 0.10.210).

Not verified against a real server: `capture_result_set` walks `nextset()` (closed below) only on a fake DBAPI cursor, not with pyodbc and a SQL Server. The converter does not use `capture_result_set`: the ADF activity returns no result set, and a Lookup over a stored procedure feeds later activities, so it stays inline.

## Closed in 0.10.226, verified by run and ADOPTED by the converter (released wheel; faked transports, local fsspec stand-in, sqlite; never a live service)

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
