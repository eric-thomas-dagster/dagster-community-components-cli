# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.206** (installed at `~/airflow-eval-scratch/venvs/reg206`). "Run" means executed in that environment; "read" means checked in `component.py` or `schema.json` there. `component-wishlist.md` is the evidence trail (written against 0.10.178 and 0.10.179); this file is only what is still open. Components do not share helpers, so each ask is per component.

## Open

| # | Component | What happens | Ask | Checked |
|---|---|---|---|---|
| 1 | `adls_to_database_asset` (`ADLSToDatabaseAssetComponent`) | CHANGED, narrower. 0.10.206 adds `read_as_text` (string dtypes, no null inference), `null_value`, `encoding`, `azure_account_key_env_var` and `azure_account_name_env_var`; what is still missing is a SAS token or an fsspec URI as the credential (the only credentials are a connection string, or account name plus key), and no row delimiter or compression field | account SAS (`azure_sas_token_env_var`) or fsspec options as an alternative credential, and `compression` | read: model fields and `component.py` (no `sas` or `fsspec` match); the read-as-text path was not run |

See `component-coverage.md` for the per-construct table (what is a component, what stays Python, and why).

## Closed in 0.10.206 (re-verified; the converter has not adopted them, so these are adoption decisions, not asks)

- Old #1 `warehouse_pipeline` `dry_run`: **run** (0.10.206, duckdb dialect): `dry_run: true` on a flat `source` + `operations` + `output_table` asset executed successfully and wrote nothing, with `status: dry_run — not executed` and the compiled `CREATE OR REPLACE TABLE ... AS WITH ...` SQL in the materialization metadata. The generated subclass kept only for dry-run can go (converter work).
- Old #2 `sql_server_stored_procedure_workspace`: **run**: `procedures: [{schema_name: dbo, procedure_name: p1}]` plus `dry_run: true` loaded with no `defs_state` and no connection (asset key `sqlserver/<server>/dbo/p1`) and materialized as a dry run. The connection block takes flat `server`, `database`, `user`, `password` (or `connection_string_env_var`). An offline load, check and dry run now works.
- Old #4 `sql_to_database_asset`: **run** (two sqlite files): `column_mapping_mode: mapped_only` with `column_mapping: {a: a2}` wrote only `a2` (the unmapped source columns `b` and `c` were dropped), and `pre_copy_script: DELETE FROM o` removed the destination's old row before the write (destination held one row, `(1, None)`).
- Old #3 (part) `adls_to_database_asset`: `read_as_text`, `null_value`, `encoding`, account key credentials, `wildcard`, `recursive`, `header_row`, `csv_quotechar`, `csv_escapechar`, `dtype_mapping`, `pre_copy_script` and `dry_run`: **read** (model fields in 0.10.206; not run against storage). Remaining part is open row 1.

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
