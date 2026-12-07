# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.207** (the released wheel, `~/airflow-eval-scratch/venvs/reg207`). "Run" means executed in that environment (faked Azure client, same fake as `tests/test_registry_adoption.py`; fake engine for the stored procedure; never a live service); "read" means checked in `component.py` there. `component-wishlist.md` is the evidence trail (written against 0.10.178 and 0.10.179); this file is only what is still open. Components do not share helpers, so each ask is per component. A field diff of every exported class between 0.10.206 and 0.10.207 shows additions only on the classes this converter emits.

## Open

| # | Component | What happens (0.10.207) | Ask | Checked |
|---|---|---|---|---|
| 1 | `adls_to_database_asset` (`ADLSToDatabaseAssetComponent`) | **PARTLY CLOSED; two remainders.** (a) `null_value` alone (without `read_as_text`) still infers types: a blob `id,zip,note` with `001` and an empty note lands as `(1, 1, None)`, so `'001'` becomes 1; use `read_as_text: true` with `null_value` to keep strings. (b) An fsspec URI is not accepted as a credential, by design: the component's own text says it talks to Azure through `BlobServiceClient` and does not use fsspec or adlfs; the replacements are `azure_account_url_env_var` (account URL, SAS in the URL), `azure_sas_token_env_var` and the key/connection string forms | (a) optional: keep string dtypes when `null_value` is set without `read_as_text`, or document that `read_as_text` is the route. (b) none, if account URL or SAS covers the ADF linked service | run (faked client): `null_only` rows `[(1,1,None),(2,2,None)]`; read: no `fsspec` in the model fields, docstring says why |
| 2 | `sql_server_stored_procedure_workspace` | **NARROWER.** (a) Two instances in one code location collide only when they resolve to the same `asset_key_prefix` (default `["sqlserver", <server>]`): the node name is now `sql_server_procedures_<prefix>`; **run**: same prefix raises `DagsterInvalidDefinitionError` (`conflicting node definitions ... sql_server_procedures_sqlserver_demo`), a distinct `asset_key_prefix` merges. (b) Only the first result set is read (`capture_result_set`; no `nextset()` walk, stated in the source); a procedure with several SELECTs loses the later ones | (a) none if the converter sets a distinct prefix per instance; (b) walk `nextset()` when `capture_result_set` is on | run (merge of two instances; fake engine for the call), read for (b) |

## Closed in 0.10.207, verified by run (released wheel; faked Azure client or fake engine, never a live service)

- `adls_to_database_asset` `read_as_text` honours `null_value`: **run**: a blob with an empty note and `NA` writes `[('1','001',None),('2','002','NA')]` (0.10.206 wrote `''`). The inline null handling can now be reproduced; adoption is converter work (the pinned test that asserted `('1','001','')` will fail against 0.10.207, which is the signal to adopt).
- `adls_to_database_asset` `azure_sas_token_env_var` (with `azure_account_name_env_var`): **run** with a fake `AzureSasCredential`; the client received `AzureSasCredential` and `https://<account>.blob.core.windows.net`. New `azure_account_url_env_var` is **read** only.
- `adls_to_database_asset` `compression: gzip`: **run** (a gzip blob read and loaded).
- `adls_to_database_asset` `row_delimiter`: **run**: a CSV with `|` as the row terminator, `row_delimiter: "|"`, `read_as_text: true`, loaded `[('1','001',None),('2','002','NA')]`. It must be one character (pandas limit; the model rejects longer).
- `sql_server_stored_procedure_workspace` parameters sent as text: **run** (fake engine): `{"n": 3, "d": "x"}` reached `EXEC [dbo].[P] @n = :n, @d = :d` with `{'n': 3, 'd': 'x'}`, the int stays an int (only `{partition_key}` / `{run_id}` strings are substituted). New `capture_result_set` returns the first result set as metadata `sqlserver/result_set` (run, fake engine: `[{'a': 1}]`, `rows_affected: 2`). Not run against SQL Server.

See `component-coverage.md` for the per-construct table (what is a component, what stays Python, and why).

## Closed in 0.10.206 and ADOPTED by the converter (run)

- `warehouse_pipeline` `dry_run`: the generated subclass is removed; the YAML sets `dry_run` from `ADF_DRY_RUN`. Run on DuckDB (`tests/test_dataflow_sql.py`).
- `sql_server_stored_procedure_workspace` `procedures:` + `dry_run`: a top-level stored procedure is a component asset. Run as a dry run with no connection (`tests/test_registry_adoption.py`); never against a SQL Server. One component per distinct `asset_key_prefix` per code location in 0.10.206 (the fixed multi-asset name collided); superseded in 0.10.207, see open row 2 and the closed list above. In a dry run `rows_affected` is None (**run**, unchanged in 0.10.207).
- `sql_to_database_asset` `pre_copy_script` and `column_mapping_mode: mapped_only`: used for a literal `preCopyScript` and a by-name mapping. Run on two sqlite files.
- `adls_to_database_asset` `read_as_text`, `null_value`, `encoding`, account-key credentials: read and RUN (faked Azure client), NOT adopted in 0.10.206 because `read_as_text` ignored `null_value`; that is fixed in 0.10.207 (see above).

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
