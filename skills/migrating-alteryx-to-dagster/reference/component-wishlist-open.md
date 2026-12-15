# Open registry gaps for Alteryx migration

Only gaps that force a tool to Python or a stub. Every item was checked against **dagster-community-components 0.10.232**:
- by reading the component's source (`reference/registry-audit.md`, file and line);
- and by running `dagster-component search "<query>" --json` (results in `reference/registry-search-evidence.tsv`, run 2026-12-14).

"Corpus" counts come from the public corpus in `docs/corpus.md` (58 workflows; 1,822 computing tools at the first run, 1,664 since tools that receive no records are dropped).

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
3. **`sort`: Alteryx dictionary order.**
   - Stability is fixed in 0.10.232: `stable: true` is the default (sort/component.py:385, :623), and the converter now relies on it.
   - Dictionary order (case-blind, digits as numbers) is not offered, so a sort on a text field stays in `rt.sort`.
4. **`summarize`: Null groups and Alteryx aggregations.**
   - Today: `dropna` drops Null group keys (line 987); whole-frame first/last raise (974); the concat separator is fixed (886); sum over numeric-looking `str` columns concatenates on pandas 3 (945-954). Sum over a group of only Nulls gives 0, where the converter's runtime gives Null (UNCONFIRMED in Alteryx's docs).
   - Because of the Null groups, every Summarize is now converted to `rt.summarize` (`SUMMARIZE_REGISTRY_NULL_SAFE = False` in tools_more.py); the switch flips back once the component keeps Null groups.
   - Spatial actions (Combine, Convex Hull, Bounding Rectangle) are missing too; `rt.summarize` does them with shapely.
5. **`append_fields`: a Cartesian product.** Today it keeps only the first source row (append_fields/component.py:629). `cross_join` covers the no-clash case and is used for it; a `Source_` clash prefix is missing.
6. **`transpose`: Alteryx's row-major Name/Value.** Today it is a matrix `.T` (transpose/component.py:641-650), and `unpivot` comes out column-major (unpivot/component.py:401-406).
7. **`text_to_columns`.**
   - Today a multi-character delimiter is a regex (line 719), names are 0-based (751), and `strip_whitespace` is a no-op on pandas 3 (738).
   - Alteryx treats the delimiter as a set of characters and names columns `<field>1..n`.
8. **`multi_row_formula`: expressions.** Today it has only fixed operations, and grouped rolling returns all NaN (multi_row_formula/component.py:696-705).
9. **`cross_tab`: Null groups and dictionary-ordered columns.** 0.10.232 added `concat` with `concat_separator` (cross_tab/component.py:361, :735-741), `merge_case_insensitive_headers` and `sanitize_headers`, and `fill_value: null` leaves missing cells empty. Still missing: `pd.pivot_table` drops rows whose group-by value is Null, and new columns come in code-point order (`a10` before `a9`, `B` before `a`), where Alteryx's saved outputs use dictionary order (checked on pandas 3 against 0.10.232). Ask: `dropna=False` on the group keys and a `column_order: dictionary` option. Until then Cross Tab stays `rt.crosstab`.
10. **`find_replace`: find any part / beginning, case-insensitive, and an append mode.** Today it is exact-match only (find_replace/component.py:649-654).
11. **`record_id`: position and padding.** Today the column always goes last (record_id/component.py:687-689), with no zero-padded string IDs.
12. **`running_total`: Null as 0.** Today it outputs NaN on Null rows (running_total/component.py:706-710).
13. **`sample`: `group_by`.** Today there is none (sample/component.py:686-732).
14. **`dataframe_union` with 11 or more inputs.** Inputs are ordered by sorted `input_{i}` names, so input_10 comes before input_2 (dataframe_union/component.py:468-471, 540).
15. **`dataframe_from_csv`.** An empty frame is returned on a missing file (dataframe_from_csv/component.py:735-739), and "" becomes NaN. Alteryx errors on a missing file and keeps empty strings.
16. **pandas 3 `dtype == "object"` gates** in several transforms (summarize, text_to_columns, data_cleansing). String columns are `str` now, so the coercions silently stop firing.
17. **`select_columns`: where unlisted fields go.** With `*Unknown` checked and the grid reordered, Alteryx puts the unlisted fields at the `*Unknown` row's position. `select_columns` keeps either the listed columns only or the input order, so those Selects go to `rt.apply_select`.
18. **`mongodb_reader`: Alteryx's flattened field names and types.** It builds `pd.DataFrame(docs)` and only stringifies `_id` (mongodb_reader/component.py:863-865): nested documents stay dicts. Alteryx outputs dotted names with 0-based array positions (`Revisions.0.Applications.0.FileName`, from saved MetaInfo in the corpus) and the saved types. `dataframe_flatten_nested_columns` (live) expands dicts but indexes only lists of primitives (`expand_arrays`), not lists of documents. The converter adds an `rt.mongo_shape` Python step after the reader (29 MongoDB Inputs in the corpus).
19. **`per_row_http_fetcher`: Alteryx's Download options.** It takes one body template and static headers. Missing: headers taken from fields, a body built from several fields, a column with the response headers (DownloadHeaders), and writing the response to a file. The plain GET case uses the component; the others go to `rt.download`.
20. **`dataframe_from_csv`: a file with no header row.** There is no header option (search "csv no header" returns the reader itself). Alteryx names the fields Field_1..n. The converter reads such files with `rt.read_delimited`.
21. **File writers (`dataframe_to_csv` / `_excel` / `_parquet`): one file per value of a field.** Alteryx's "Take File/Table Name From Field" writes one file per value (whole path, changed file name, prefix or suffix). Searches "write file per group" and "partition by column write" return nothing that writes files per value. The converter uses `rt.write_multifile`.
22. **Input file readers: "Output File Name as Field".** Only `dataframe_from_csv` has `add_filename_column`, with the basename only. Alteryx can add the full path, the name, or the name without extension, for any format. The converter adds `rt.add_file_name` after the reader.
23. **`create_points`** writes WKT and drops rows with missing coordinates (analytics/create_points/component.py:405, :124, :394-395). Alteryx gives a GeoJSON `Centroid` and a Null object. Ask: `geometry_format: geojson`, `null_invalid: true`.
24. **`spatial_info` and `geo_buffer`** compute in EPSG:3857 (spatial_info :139-140, :392; geo_buffer :143-150, :368-372). Web Mercator inflates area about 1.7x at 40°N and shrinks buffers. Alteryx measures on the ellipsoid. Ask: a geodesic option (pyproj Geod), GeoJSON/WKT text input, multiple radii as rings.
25. **`spatial_join`** takes points only and fixes the predicate to `within` (analytics/spatial_join/component.py:374-376, :833), with one output. Alteryx Spatial Match takes any object types and a method, has Matched and Unmatched outputs, and prefixes clashes `Universe_`. Ask: `predicate`, `unmatched_asset_name`, `right_prefix`.
26. **`spatial_process`** does unary operations only (transforms/spatial_process/component.py:151-152, :397-436). Ask: two-field intersection / difference and a row-combining union.
27. **`nearest_neighbors`** is a feature-space k-NN in one frame (analytics/nearest_neighbors/component.py:351, :361-366), not a nearest-object search between two inputs. Ask: a `find_nearest` component (targets + universe, how many, max distance, rank / distance / direction columns).
28. **`file_lister`** gives `path, filename, size, modified_at` for one level (source/file_lister/component.py:148-149, :162-168). Alteryx Directory recurses and adds creation/access times, the 8.3 name and attribute flags. Ask: `recursive` and an Alteryx column set.
29. **`pdf_report`** only expands `~` in `file_path` (no `${VAR}`), and weasyprint needs native libraries on Windows. Ask: `os.path.expandvars`, and a mode that joins one HTML column per row (Render to PDF).
30. **`smtp_send_asset`** (live) needs `host` and `sender` as literal YAML strings and user/password env fields even without authentication. Ask: `host_env_var`, `sender_env_var`, optional authentication; the converter's `rt.send_email` sends nothing unless `ALTERYX_EMAIL_ENABLED=1`.
31. **`dataframe_describe`** (live) returns pandas' wide `describe()`. Basic Data Profile gives long FieldName / Name / Value rows. Ask: a long output option.
32. **`loop_gate_asset`** repeats one callable without an upstream DataFrame fed back or outputs unioned. An iterative macro needs: run a sub-graph, feed its Iteration output back as input until it is empty, union the other outputs. The converter does that with `rt.run_iterative_macro` over a generated module.
33. **`python_asset`.** A `print()` in the user code corrupts the pickled result (python_asset/component.py:112-118). That is why converted Python tools are emitted as plain `@asset` functions, not `python_asset` YAML.
34. **`optimization`** (live) cannot hold an Alteryx Optimization problem in matrix mode. `method` is documented as `'linprog'` or `'milp'` (analytics/optimization/component.py:382) but the code always calls `linprog` (:724), so integer variables are solved as continuous; `b_ub` is read from a per-variable column (:722), the wrong shape whenever the number of constraints differs from the number of variables; only `<=` constraints exist. Evidence: the WeeklyChallenge213 rewrite (`reference/rewrite-route.md`) needs integer variables and one budget constraint over eight variables. Ask: call `milp` with `integrality` from a type column when `method: milp`; take constraints from a second upstream frame (constraint, dir, rhs) with `<=`, `>=`, `=`; return the objective value as well. With that, the converter could map the Optimization tool (matrix mode) to it instead of a stub.

35. **`filter`, `formula`, `multi_row_formula`** collapse every whitespace run in the expression before `eval`, string literals included: `" ".join(condition.split())` (transforms/filter/component.py:702, transforms/formula/component.py:687, transforms/multi_row_formula/component.py:214). `StartsWith([Field_1], '  `')` became a test for one space, and a Packt workflow lost 24 rows (found by running the world-data chain against the file the book ships). The converter now writes whitespace runs inside literals as `\x20` / `\t` escapes. Ask: tokenize and collapse only outside string literals, or compile the expression as written (the YAML loader already joins folded lines).
36. **`pearson_correlation`** (code) exists, but it uses pandas `.corr()`, which drops Nulls pair by pair. Alteryx's Pearson Correlation counts a Null as 0: Weekly Challenge 30's saved answer equals the Null-as-0 coefficient to every digit, and dropping Nulls gives -0.0337 instead of -0.0181. Its wide output also has no `FieldName` column. Ask: a `null_handling: zero | pairwise` field and an Alteryx wide shape (`FieldName` plus one column per field). With that, the converter could map the tool instead of a stub.
37. **`dataframe_to_csv`** has no header-row option, no line-end option and no "no delimiter" mode. Alteryx writes header-less files, CRLF or LF, and `\0` (one field per line, written as is); a Packt chain's hand-off file needs all three. The converter writes these with `rt.write_delimited`, which reproduces that file byte for byte. Ask: `header: bool`, `line_terminator`, and an empty delimiter meaning "write the single column as is". `dataframe_from_csv` likewise has no header-row option, and nothing reads a file as one line per record.

## Missing components (search returned nothing that fits)

| Need | Searches run | Result |
|---|---|---|
| Join Multiple (N inputs, full outer, `Input_#n_` naming) | "join multiple", "join" | `lookup`, `dataframe_union`, `fuzzy_match`: none joins N inputs. |
| yxdb writer | "yxdb" | Only `dataframe_from_yxdb`. Output goes to Parquet (a note, not a TODO); inputs in the same conversion that read that .yxdb are switched to the Parquet file. |
| Dynamic Input (read a list of files / modify SQL per row) | "dynamic input" | `file_ingestion` reads one path or glob, not a list from a column. |
| Batch / iterative macro runner (one sub-graph per control record or iteration) | "batch macro", "iterative", "iterate until", "loop" | None. `iterative_supervisor_agent` is an LLM agent; `loop_gate_asset` loops one callable (row 32). The converter now writes the macro body as a module (macros.py) run by `rt.run_batch_macro` / `rt.run_iterative_macro`. A registry runner would need a sub-graph of components with the control value bound into their fields. |
| Ensure fields (CReW macro) | "ensure columns", "add missing columns" | Nothing (only `dataframe_union`). Converted to `rt.ensure_fields`. |
| Shapefile / spatial file reader | "shapefile", "geojson", "geopandas" | None. Converted to `rt.read_spatial_file` (pyshp, reprojected to WGS84). |
| File-to-bytes reader (Blob Input), BSON decoder (SdPrint) | "blob", "bson" | Storage components only; nothing for BSON. Converted to runtime functions. |
| HTML report snippets: table per group, layout concatenation, document writer | "html report", "html table", "report" | `html_dashboard`, `static_site` render their own design from a whole DataFrame. About 100 Table / Text / Layout / Render tools in the corpus go to `runtime_report.py`. |
| Chart per group (plotly / PNG) | "chart", "plotly" | No chart component ("plotly" returns nothing). 12 chart tools go to `rt.plotly_chart` / `rt.report_chart`. |
| Field metadata (one row per column) | "field info", "schema columns dtype" | Nothing. Field Info goes to `rt.field_info`. |
| JSON Parse in Alteryx's long format (JSON_Name / JSON_Value*) | "json parse" | `json_path_extractor` extracts named paths into columns. |
| Data Stream Out without a table write | (read `warehouse_pipeline` source) | `WarehousePipelineComponent` always writes `output_table`. `dataframe_from_sql` is used instead. |
| Download with headers or a payload built from fields, and DownloadHeaders | "download http" | `per_row_http_fetcher` takes one body template and static headers. Used for the plain-GET case. |
| Analytic app questions and Action tools | n/a | No component. App questions would map to Dagster run config. |

## Converter-side gaps (not the registry's)

These are not registry asks. They are listed here so the gap list is complete.
- Predictive / Intelligence Suite models.
- Report Map, Table pivot mode, Render batch mode, and the spatial options that raise a stub (multiple radii, drive time, eliminate overlap).
- Batch macros with a group-by mapping, and control parameters that drive actions other than Update Value.
- Non-English DateTime languages.
- Null-key matching in Join and other UNCONFIRMED semantics (`reference/semantics.md`).
