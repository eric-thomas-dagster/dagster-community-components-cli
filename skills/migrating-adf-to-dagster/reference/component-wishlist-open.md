# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.206** (installed at `~/airflow-eval-scratch/venvs/reg206`). "Run" means executed in that environment; "read" means checked in `component.py` or `schema.json` there. `component-wishlist.md` is the evidence trail (written against 0.10.178 and 0.10.179); this file is only what is still open. Components do not share helpers, so each ask is per component.

## Re-checked against unreleased GitHub main (2026-12-04)

Wheel built from `eric-thomas-dagster/dagster-component-templates` main at `e1f50166e` (not on PyPI; pyproject still says 0.10.206), installed into `~/airflow-eval-scratch/venvs/regmain`. All **run** (faked Azure client, same fake as `tests/test_registry_adoption.py`). `adls_to_database_asset`: `read_as_text` with `null_value` is FIXED ON MAIN, NOT YET RELEASED (commit 661638f0f): `as_text` now writes `[('1','001',None),('2','002','NA')]` where 0.10.206 wrote `''`, so the pinned test `test_adls_to_database_asset_still_cannot_reproduce_the_inline_text_with_null_value_read` will FAIL against main (its assertion of `('1','001','')`), which is the signal to adopt once released. `azure_sas_token_env_var` (with `azure_account_name_env_var`; ran with a fake `AzureSasCredential`) and `compression` (ran a gzip blob) are FIXED ON MAIN. Still open on main: an fsspec URI as a credential (no field), a row delimiter (none; `csv_delimiter` is the column one), and `null_value` alone still infers types (`'001'` becomes 1; run, unchanged). `sql_server_stored_procedure_workspace`: unchanged on main, see the note under the closed list.

## Open

| # | Component | What happens | Ask | Checked |
|---|---|---|---|---|
| 1 | `adls_to_database_asset` (`ADLSToDatabaseAssetComponent`) | **PARTLY FIXED ON MAIN, not yet released (commit 661638f0f): `read_as_text` now honours `null_value`, SAS token and `compression` added; fsspec credential and `null_value`-alone type inference still open.** CHANGED, narrower. 0.10.206 adds `read_as_text` (string dtypes, no null inference), `null_value`, `encoding`, `azure_account_key_env_var` and `azure_account_name_env_var`; what is still missing is a SAS token or an fsspec URI as the credential (the only credentials are a connection string, or account name plus key), and no row delimiter or compression field | `null_value` honoured with `read_as_text`, account SAS or fsspec options as an alternative credential, and `compression` | read: no `sas` or `fsspec` match; run (faked Azure client): `read_as_text` leaves '' as '' and ignores `null_value`, `null_value` alone infers types |

See `component-coverage.md` for the per-construct table (what is a component, what stays Python, and why).

## Closed in 0.10.206 and ADOPTED by the converter (run)

- `warehouse_pipeline` `dry_run`: the generated subclass is removed; the YAML sets `dry_run` from `ADF_DRY_RUN`. Run on DuckDB (`tests/test_dataflow_sql.py`).
- `sql_server_stored_procedure_workspace` `procedures:` + `dry_run`: a top-level stored procedure is a component asset. Run as a dry run with no connection (`tests/test_registry_adoption.py`); never against a SQL Server. One component per code location (a second one collides on the fixed multi-asset name, shown by a run). **Re-run on unreleased main (`e1f50166e`): STILL OPEN**: two instances still fail with `DagsterInvalidDefinitionError: Detected conflicting node definitions with the same name "sql_server_procedures"` (`name="sql_server_procedures"` is hard coded in both multi_asset shapes). Also still true on main (**read**, `_execute_procedure`): parameters are bound as text (`str(v)` after `{partition_key}`/`{run_id}` substitution) and the procedure's result sets are never read (`conn.execute` then `commit`; `rows_affected` is always None, **run** in a dry run shows `rows_affected: None`).
- `sql_to_database_asset` `pre_copy_script` and `column_mapping_mode: mapped_only`: used for a literal `preCopyScript` and a by-name mapping. Run on two sqlite files.
- `adls_to_database_asset` `read_as_text`, `null_value`, `encoding`, account-key credentials: read and RUN (faked Azure client), NOT adopted: `read_as_text` ignores `null_value`, so the inline null handling cannot be reproduced (open row 1).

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

Re-checked against 0.10.206: still NOT CHECKABLE here, since each needs a live service. The `warehouse_pipeline`, stored procedure and SQL copy probes above ran against DuckDB or sqlite only.

Every registry component named in `CONNECTIONS.md` and the SSIS, Synapse, Fabric, semantic-model refresh and SQL-copy assets were loaded and dry-run offline only. `fabric_workspace` was proven against a live Fabric workspace in one earlier engagement; the rest never ran against a live service.
