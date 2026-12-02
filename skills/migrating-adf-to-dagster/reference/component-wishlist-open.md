# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.200** (installed at `~/airflow-eval-scratch/venvs/reg200`). "Run" means executed in that environment; "read" means checked in `component.py` or `schema.json` there. `component-wishlist.md` is the evidence trail (written against 0.10.178 and 0.10.179); this file is only what is still open. Components do not share helpers, so each ask is per component.

## Open

| # | Component | What happens | Ask | Checked |
|---|---|---|---|---|
| 1 | `warehouse_pipeline` | Has no `dry_run`. The migration's gate 4 runs every asset once with nothing leaving the process; a Mapping Data Flow compiled to this component keeps a small generated subclass only for that reason | A `dry_run` flag that renders and logs the SQL and writes nothing, as on `sql_to_database_asset`, `adls_to_database_asset`, `fabric_workspace` and `azure_synapse` | read: `schema.json` lists no `dry_run` and `component.py` has 0 matches |
| 2 | `sql_server_stored_procedure_workspace` | Assets exist only after discovery writes `defs_state` (`build_defs_from_state` returns empty `Definitions` without it), so a generated project cannot load, be checked or be dry-run offline. It runs the same `EXEC [schema].[proc] @p = :p` through SQLAlchemy that the inline `SqlServerStoredProcedure` step does. It has `demo_mode`, not a `dry_run` | Declared procedures (name, parameters) that skip discovery, as `ssis_workspace` has `packages:`, and a `dry_run` that logs the `EXEC` and runs nothing | read: model fields and `build_defs_from_state` in `component.py` |
| 3 | `adls_to_database_asset` | Reads CSV through pandas with default null parsing and type inference (`001` becomes `1`, the text `NA` becomes NULL); no `encoding`, `null_value`, row delimiter or compression; authenticates with a connection string only. The inline file-to-SQL Copy reads text and lets the database coerce, so the component would change values | `read_as_text` (pandas `dtype=str`, `keep_default_na=False`), `null_value`, `encoding`; account key, SAS or fsspec options as an alternative to the connection string | read: `component.py` `_read_and_write` |
| 4 | `sql_to_database_asset` | No `pre_copy_script` (ADF `preCopyScript` keeps a Copy inline). `column_mapping` renames and keeps every other column; an ADF translator copies only the mapped columns | `pre_copy_script` (as on `adls_to_database_asset`); a mapping mode that selects only the mapped columns | read: model fields, `component.py` lines applying `column_mapping` |

See `component-coverage.md` for the per-construct table (what is a component, what stays Python, and why).

## Closed in 0.10.200 (read; the converter has not adopted them, so these are adoption decisions, not asks)

- Old #6: `adls_to_database_asset` now has `wildcard`, `recursive`, `header_row`, `csv_quotechar`, `csv_escapechar`, `dtype_mapping`, `pre_copy_script` and `dry_run`. It still authenticates with a connection-string environment variable, which is how ADF's storage linked services are used here too. Not run.
- Old #7: `file_ingestion` reads an fsspec URI (`abfss://`, `s3://`) with `azure_*_env_var` settings. Not run.
- Old #9: `adls_monitor` and `servicebus_monitor` sensors emit a `RunRequest` whose run config carries `blob_name` (polling, not Event Grid delivery, so a latency difference to say in the report). Not run.
- Old #13: `polars_pipeline` sources take `has_header`, `quote_char` and `schema_overrides` (pins a zero-padded column to a string), a `url` source, and the ops `join`, `union`, `sql`, `pivot`, `lookup`, `window_calculation`. Whether each matches ADF data flow semantics (pivot naming, Rank key, null order) was not re-checked.
- Old #12: `warehouse_pipeline` sinks have `append`, `truncate_insert` and `merge` (with `merge_keys`). Read, not run.

## Not asks (limits outside the components, or design choices)

- `azure_synapse` Spark job definitions take only a name: the Synapse SDK's `begin_execute_spark_job_definition` accepts nothing else (stated in the component's own docstring).
- Fabric run parameters from earlier activities in the same run cannot come from a run config set before launch, so those notebooks stay inline through `FabricWorkspaceResource`.
- Transform conditions are expression strings in pandas, polars or SQL; an ADF data flow expression would need a second translator, so the in-process executor stays.

## Not run against the real system (treat as unproven)

Every registry component named in `CONNECTIONS.md` and the SSIS, Synapse, Fabric, semantic-model refresh and SQL-copy assets were loaded and dry-run offline only. `fabric_workspace` was proven against a live Fabric workspace in one earlier engagement; the rest never ran against a live service.
