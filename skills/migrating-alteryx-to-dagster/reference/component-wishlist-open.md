# Open registry gaps for Alteryx migration

Only gaps that force a tool to Python or a stub. Every item was checked against **dagster-community-components 0.10.231**:
- by reading the component's source (`reference/registry-audit.md`, file and line);
- and by running `dagster-component search "<query>" --json` (results in `reference/registry-search-evidence.tsv`, run 2026-12-14).

"Corpus" counts come from the public corpus in `docs/corpus.md` (58 workflows, 1,822 tools).

Each gap is listed in the order: what is missing, then what Alteryx does, then the evidence.

## Behaviour gaps in existing components (fix the component, then the converter can use it)

1. **`formula` / `filter`: a strict mode where an expression error fails the run.**
   - Today: Formula sets the column to NaN on KeyError/NameError/TypeError/ValueError/AttributeError (formula/component.py:693-706). Filter passes all rows through on a KeyError (filter/component.py:719-726).
   - Alteryx stops with an error.
   - The converter works around this by wrapping every expression in `alteryx_rt.formula()` / `condition()`, which raise `FormulaError` (not a subclass of the swallowed types).
2. **`dataframe_join`: Alteryx-style output.**
   - Alteryx gives three outputs (J/L/R) and names right fields `Right_<name>` (keys included).
   - Today the component has no positional-concat fallback guard, coerces key dtypes, and collapses same-name keys (dataframe_join/component.py:812-912).
   - Search "join": `dataframe_join`, `warehouse_join`, `cross_join`, `lookup`; none has J/L/R anchors.
   - Corpus: Join is the most frequent python tool.
3. **`sort`: stable sort and Alteryx dictionary order.**
   - Today `sort_values` has no `kind=` (sort/component.py:752), so a single-column sort is unstable.
   - Dictionary order (case-blind, digits as numbers) is not offered.
4. **`summarize`: Null groups and Alteryx aggregations.**
   - Today: `dropna` drops Null group keys (line 987); whole-frame first/last raise (974); the concat separator is fixed (886); sum over numeric-looking `str` columns concatenates on pandas 3 (945-954).
5. **`append_fields`: a Cartesian product.** Today it keeps only the first source row (append_fields/component.py:629). `cross_join` covers the no-clash case and is used for it; a `Source_` clash prefix is missing.
6. **`transpose`: Alteryx's row-major Name/Value.** Today it is a matrix `.T` (transpose/component.py:641-650), and `unpivot` comes out column-major (unpivot/component.py:401-406).
7. **`text_to_columns`.**
   - Today a multi-character delimiter is a regex (line 719), names are 0-based (751), and `strip_whitespace` is a no-op on pandas 3 (738).
   - Alteryx treats the delimiter as a set of characters and names columns `<field>1..n`.
8. **`multi_row_formula`: expressions.** Today it has only fixed operations, and grouped rolling returns all NaN (multi_row_formula/component.py:696-705).
9. **`cross_tab`.** Today `fill_value` defaults to 0, headers are not sanitized, and `concat` maps to `first` (cross_tab/component.py:707). Alteryx leaves missing cells Null (UNCONFIRMED) and merges headers that differ only by case.
10. **`find_replace`: find any part / beginning, case-insensitive, and an append mode.** Today it is exact-match only (find_replace/component.py:649-654).
11. **`record_id`: position and padding.** Today the column always goes last (record_id/component.py:687-689), with no zero-padded string IDs.
12. **`running_total`: Null as 0.** Today it outputs NaN on Null rows (running_total/component.py:706-710).
13. **`sample`: `group_by`.** Today there is none (sample/component.py:686-732).
14. **`dataframe_union` with 11 or more inputs.** Inputs are ordered by sorted `input_{i}` names, so input_10 comes before input_2 (dataframe_union/component.py:468-471, 540).
15. **`dataframe_from_csv`.** An empty frame is returned on a missing file (dataframe_from_csv/component.py:735-739), and "" becomes NaN. Alteryx errors on a missing file and keeps empty strings.
16. **pandas 3 `dtype == "object"` gates** in several transforms (summarize, text_to_columns, data_cleansing). String columns are `str` now, so the coercions silently stop firing.
17. **`python_asset`.** A `print()` in the user code corrupts the pickled result (python_asset/component.py:112-118). That is why converted Python tools are emitted as plain `@asset` functions, not `python_asset` YAML.

## Missing components (search returned nothing that fits)

| Need | Searches run | Result |
|---|---|---|
| Join Multiple (N inputs, full outer, `Input_#n_` naming) | "join multiple", "join" | `lookup`, `dataframe_union`, `fuzzy_match`: none joins N inputs. |
| yxdb writer | "yxdb" | Only `dataframe_from_yxdb`. Output goes to Parquet with a TODO. |
| Dynamic Input (read a list of files / modify SQL per row) | "dynamic input" | `file_ingestion` reads one path or glob, not a list from a column. |
| Batch / iterative macro runner (one sub-graph per control-parameter group or iteration) | "batch macro", "iterative" | None. `iterative_supervisor_agent` is an LLM agent, not a data loop. |
| JSON Parse in Alteryx's long format (JSON_Name / JSON_Value*) | "json parse" | `json_path_extractor` extracts named paths into columns. |
| Data Stream Out without a table write | (read `warehouse_pipeline` source) | `WarehousePipelineComponent` always writes `output_table`. `dataframe_from_sql` is used instead. |
| Download with headers or a payload built from fields, and DownloadHeaders | "download http" | `per_row_http_fetcher` takes one body template and static headers. Used for the plain-GET case. |
| Spatial: Create Points, Spatial Match/Info, Trade Area, Find Nearest | "spatial" | `spatial_join`, `spatial_info`, `create_points`, `buffer` exist but were **not audited**; a follow-up should check their geometry types against Alteryx's spatial objects. |
| Reporting: Portfolio Composer layout, Render | "report render" | `pdf_report`, `html_dashboard` take DataFrames, not Alteryx layout objects. |
| Analytic app questions and Action tools | n/a | No component. App questions would map to Dagster run config. |

## Converter-side gaps (not the registry's)

These are not registry asks. They are listed here so the gap list is complete.
- Spatial and reporting tools.
- Predictive / Intelligence Suite models.
- Batch and iterative macros.
- The Download payload modes.
- Non-English DateTime languages.
- Null-key matching in Join and other UNCONFIRMED semantics (`reference/semantics.md`).
