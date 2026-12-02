# Open asks for the components repo (gaps only)

Checked against `dagster-community-components` **0.10.200** (installed at `~/airflow-eval-scratch/venvs/reg200`). Every line says **read** (checked in that package's `component.py`) or **run** (executed). Nothing below was run against a real Data Collector with 0.10.200: the engine-verified evidence is in `component-wishlist.md`. Components share no helpers, so each ask is per component.

## Open

| # | Component | What happens | Ask | Checked |
|---|---|---|---|---|
| 1 | `sql_to_database_asset` / `sling_replication_asset` | A JDBC Multitable origin takes table patterns (`%`) with an offset column per table, discovered at run time. `sql_to_database_asset` has a single table and one `watermark_column`; no table pattern was found in either component | Say whether a pattern with a watermark per table is covered (and which component), or add it | read (not run) |
| 2 | `dataframe_to_table` | A StreamSets JDBC Producer matches fields to columns by name and drops fields with no column. The component writes the DataFrame as is (`if_exists`, `schema_name`, `chunksize`; no column selection), so a DataFrame with an extra column fails where the stage succeeds. This is why a trailing JDBC destination is not emitted as a component | A mode that keeps only the columns the table has (or a `columns:` list) | read: model fields (not run) |

| 3 | `polars_pipeline` | Field Mapper (StreamSets) applies one expression to every field value, or renames every field by an expression of its name. `with_columns` needs `{explicit column: expression}` and `rename` an explicit `mapping`; the converter does not know column names. Tried: `pl.all()...alias(...)` in `python_expressions` fails ("the name ... is duplicate", because the component aliases each expression to its key) | An op that applies an expression to all (or dtype/regex-selected) columns, and a `rename` form taking an expression of the old name (for example `name_expression: "name.lower()"`) | read + run (polars 2.2.0, 0.10.200) |
| 4 | `polars_pipeline` `route` | A row whose predicate is NULL is in no lane, the `default:` lane included, because the default is built as `NOT (p1) AND NOT (p2)` (`NOT NULL` is NULL). StreamSets (and the converter's record graph) send such a row to the default lane. The converter works around it by routing on a null-filled boolean column | Build the default lane null-safe (for example `NOT COALESCE((p), FALSE)`), or document the behavior | read + run (`_apply_op`) |

Not asks (checked): sinks do not need a way to drop `__attr_*` columns, an explicit `drop` op before the sink does it; `route` and `with_columns.python_expressions` exist. `python_expressions` is evaluated with only `pl`, `datetime`, `timezone`, `date`, `timedelta` in scope and no builtins, so the converter inlines runtime parameters as literals (a `SDC_PARAM_*` override at run time does not reach those literals). `pandas_pipeline` has no `route` (read); not asked for, because `polars_pipeline` covers it.

See `component-coverage.md` for the per-stage table (what is a component, what stays Python, and why).

## Closed in 0.10.200 (read, listed once; not asks)

- `data_masking` `method: hash`: `streamsets_field_bytes` hashes native little-endian widths (the old 1.1 ask). Reading it is not the same as comparing against the engine: re-run `tests/test_sdc_registry_crypto_parity.py::test_field_hasher_hashes_native_bytes_and_the_registry_masker_does_not` against a Data Collector before dropping the xfail.
- `dataframe_to_kafka`: `partition_strategy` and `partition_column` exist.
- `polars_pipeline` sinks: `ndjson` is accepted.
- `script_evaluator`: `language: groovy` shells out to a system `groovy`. The skill still runs Groovy through its own JVM runner; adopting the component is a separate decision.
- `streamsets_engine` and `streamsets_workspace` import from `dagster_community_components` (both read, not run against a live engine).
