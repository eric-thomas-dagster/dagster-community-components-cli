# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.207** (the released wheel; the converter's tests run against it: `tests/test_registry_adoption.py`). "Run" means executed in that environment (faked Azure client, sqlite, dry-run of the stored procedure; never a live service); "read" means checked in `component.py` there. `component-wishlist.md` is the evidence trail (written against 0.10.178 and 0.10.179); this file is only what is still open. Components do not share helpers, so each ask is per component. The converter adopted the 0.10.207 fields on both components (see the closed list); the open rows are what running them showed.

## Open

| # | Component | What happens (0.10.207) | Ask | Checked |
|---|---|---|---|---|
| 1 | `adls_to_database_asset` (`ADLSToDatabaseAssetComponent`) | **Two remainders and one new finding.** (a) `null_value` alone (without `read_as_text`) still infers types: a blob `id,zip,note` with `001` and an empty note lands as `(1, 1, None)`, so `'001'` becomes 1; the converter uses `read_as_text: true` with `null_value`. (b) `dry_run: true` skips the write and `pre_copy_script` but still resolves the credentials and DOWNLOADS the blob first: with the credential variable unset it fails, with a client it reads the file. A migration gate that must run offline cannot dry-run this asset (the converter's gate 4 skips it and says so). (c) An fsspec URI is not accepted as a credential, by design (the component talks to Azure through `BlobServiceClient`); the account-name plus SAS or key, and connection-string forms cover the ADF linked services whose export names a SAS, key or connection string | (a) optional: keep string dtypes when `null_value` is set without `read_as_text`, or document that `read_as_text` is the route. (b) a dry run that validates the configuration without touching Azure (or a separate `validate_only` switch). (c) none | run (faked client): (a) `null_only` rows `[(1,1,None),(2,2,None)]`; (b) `tests/test_registry_adoption.py::test_the_adls_components_dry_run_still_downloads_the_file_and_needs_its_credentials`; (c) read: no `fsspec` in the model fields |
| 2 | `sql_server_stored_procedure_workspace` | **Two findings from adopting it per linked service.** (a) Two instances in one code location log `DuplicateDefsStateKeyWarning` (`SqlServerStoredProcedureWorkspaceComponent[conn]`) because the default `defs_state` key is derived from `connection.server` only, even though `procedures:` makes the component skip state entirely and the node name already carries `asset_key_prefix`; the converter sets `defs_state.key` per instance to avoid it. (b) A string in `assets_by_procedure.<proc>.params` that reads as a number reaches the call as a number: `'1.50'` arrives as `1.5` (`'007'` stays text). The dict is `Dict[str, Any]`, so the YAML resolver coerces it; a text parameter that looks numeric cannot be sent as text | (a) default the state key from `asset_key_prefix` too (or from the declared procedures), so two instances do not share a key. (b) pass `params` through without coercion, or accept a per-parameter type (`{value, type}`) so text can be forced | run: (a) the warning appeared with two instances and was gone with `defs_state.key` set (`test_a_procedure_on_a_second_linked_service_...`); (b) dry-run log `params={'n': 3, 'flag': True, 'd': '2024-01-02', 'z': '007'}` and the `'1.50'` case in the same file's parametrized test |

Not newly verified by a run (read only, from before): with `capture_result_set` only the FIRST result set is returned (the source calls `result.mappings().all()`, no `nextset()` walk, and the field's text says so); a procedure with several SELECTs loses the later ones. The converter does not use `capture_result_set`: the ADF activity returns no result set, and a Lookup over a stored procedure feeds later activities, so it stays inline.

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

Re-checked against 0.10.207: still NOT CHECKABLE here, since each needs a live service. The `warehouse_pipeline`, stored procedure and SQL copy probes above ran against DuckDB or sqlite only.

Every registry component named in `CONNECTIONS.md` and the SSIS, Synapse, Fabric, semantic-model refresh and SQL-copy assets were loaded and dry-run offline only. `fabric_workspace` was proven against a live Fabric workspace in one earlier engagement; the rest never ran against a live service.
