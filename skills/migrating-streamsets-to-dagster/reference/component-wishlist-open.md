# Open asks for the components repo (gaps only)

Re-checked against `dagster-community-components` **0.10.206** (installed at `~/airflow-eval-scratch/venvs/reg206`). Every line says **read** (checked in that package's `component.py`) or **run** (executed). Nothing below was run against a real Data Collector with 0.10.206: the engine-verified evidence is in `component-wishlist.md`. Components share no helpers, so each ask is per component.

## Open

None of the four 0.10.200 asks is still open; see the 0.10.206 section below. Open items are only the live-engine verifications listed there.

Not asks (checked): sinks do not need a way to drop `__attr_*` columns, an explicit `drop` op before the sink does it; `route` and `with_columns.python_expressions` exist. `python_expressions` is evaluated with only `pl`, `datetime`, `timezone`, `date`, `timedelta` in scope and no builtins, so the converter inlines runtime parameters as literals (a `SDC_PARAM_*` override at run time does not reach those literals). `pandas_pipeline` has no `route` (read); not asked for, because `polars_pipeline` covers it.

See `component-coverage.md` for the per-stage table (what is a component, what stays Python, and why).

## Closed in 0.10.206 (re-verified; not asks)

- Old #1 JDBC Multitable table patterns: ANSWERED by documentation, not by a new field. **Read**: `sling_replication_asset` README documents Sling's native wildcard streams (`public.*`, `'!public.scratch_tmp'` exclusion, per-stream `update_key`, one Dagster asset per matched table, and each table's own `incremental_watermark` metadata with `emit_incremental_watermarks`), and `sql_to_database_asset` README states it is one table per instance and points to that route. Not run (needs the Sling binary and a database), so whether it matches the StreamSets offset-per-table semantics is unproven.
- Old #2 `dataframe_to_table`: **read**: `match_table_columns: true` reflects the destination table's columns and writes only DataFrame columns that exist there, logging the dropped ones (like a JDBC Producer). Not run.
- Old #3 `polars_pipeline` Field Mapper: **run** (polars 2.2.0, `_apply_op`): `with_columns` with `bulk_python_expressions: ["pl.col(pl.String).str.to_uppercase()"]` uppercased every string column keeping each name, and `rename` with `name_expression: "name.lower()"` renamed every column (`['name', 'v', 'tag']`). The namespace has `pl`, `cs` (`polars.selectors`), `datetime`, `timezone`, `date`, `timedelta`.
- Old #4 `polars_pipeline` `route`: **run** (`_apply_op`): a row whose predicate is NULL (`V > 2` with `V` null) now lands in the `default` lane (the default is built as `NOT COALESCE((p), FALSE)`), not in no lane. The converter's null-filled boolean column workaround is no longer needed (converter work).

Still NOT CHECKABLE here: nothing above was run against a real Data Collector with 0.10.206; the engine-verified evidence stays in `component-wishlist.md`. The `data_masking` hash xfail note below is unchanged and not re-checked.

## Closed in 0.10.200 (read, listed once; not re-run in 0.10.206)

- `data_masking` `method: hash`: `streamsets_field_bytes` hashes native little-endian widths (the old 1.1 ask). Reading it is not the same as comparing against the engine: re-run `tests/test_sdc_registry_crypto_parity.py::test_field_hasher_hashes_native_bytes_and_the_registry_masker_does_not` against a Data Collector before dropping the xfail.
- `dataframe_to_kafka`: `partition_strategy` and `partition_column` exist.
- `polars_pipeline` sinks: `ndjson` is accepted.
- `script_evaluator`: `language: groovy` shells out to a system `groovy`. The skill still runs Groovy through its own JVM runner; adopting the component is a separate decision.
- `streamsets_engine` and `streamsets_workspace` import from `dagster_community_components` (both read, not run against a live engine).
