> Evidence trail. The open asks live in `component-wishlist-open.md`; this file records what was asked, what the registry delivered (templates PR) and whether the converter adopted it.

# Alteryx asks delivered by the registry

Row numbers are the item numbers of `component-wishlist-open.md` as it stood on 2026-12-14 (37 behaviour items plus the missing-components table). Every PR below is squash-merged in `eric-thomas-dagster/dagster-component-templates`.
- **0.10.232** (released): #194, #200, #206, #208, #212. **0.10.233** (released): #227.
- **0.10.234** (released 2026-12-15): #236, #238, #241, #242, #243. **0.10.235** (released 2026-12-15; templates #264-#271): no Alteryx ask; generated projects pin it.

"Converter" says what the converter does with it. A switch marked **ADOPTED (0.10.234)** was written behind `registry_version.REGISTRY_NEXT` and is on since `REGISTRY_MIN` was raised to 0.10.234 (2026-12-15); `tests/test_registry_next.py` covers those paths, including a materialization on the released package.

Option names are generic (named for the behaviour, never for a tool); Alteryx appears only as the motivating example in descriptions.

## Behaviour items

| # | Component | Delivered as | PR | Converter |
|---|---|---|---|---|
| 1 | formula, filter | `strict` (an expression error fails the run; filter also needs a boolean per row) | #200 | not switched: expressions still go through `alteryx_rt.formula()` / `condition()`, which carry Alteryx function semantics as well as failing loudly |
| 2 | dataframe_join | `join_output: inner\|left_only\|right_only`, `right_prefix`, `keep_right_keys` | #206 | not switched yet (Join still `rt.join`): needs checking that J's row order and key dtypes match before switching |
| 3 | sort | `stable` (default true since 0.10.232), `dictionary_order` (#200); `dictionary_order_style: by_character` (punctuation, digit runs as numbers, then letters with lower case first at each position) (#238) | #200, #238 | number/date sorts use `sort` (since 0.10.232). Text sorts: **ADOPTED (0.10.234)** (`dictionary_order_style: by_character`, Nulls first ascending / last descending; `test_text_sort_uses_registry_by_character`, `test_gated_components_materialize_on_the_released_registry`) |
| 4 | summarize | Null groups `dropna_groups`, `concat_separator`, whole-frame first/last, numeric-text sum (#194); `sum_all_null: zero\|null`, spatial `spatial_combine` / `convex_hull` / `bounding_rectangle` on WKT or GeoJSON text (#236) | #194, #236 | **ADOPTED (0.10.234)**: `dropna_groups: false`, `sum_all_null: null` (`test_summarize_keeps_null_groups_with_next`; `test_end_to_end.py::test_summarize_and_sort` materializes it) (`summarize_registry_null_safe()` replaces `SUMMARIZE_REGISTRY_NULL_SAFE`). Concatenate, Count Distinct and spatial actions still go to `rt.summarize` |
| 5 | append_fields | `mode: first_row\|cartesian`, `clash_prefix` | #206 | not switched yet |
| 6 | transpose, unpivot | transpose `output: name_value` (row-major Name/Value, `key_columns`, `data_columns`); unpivot `order: row_major` | #206 | not switched yet |
| 7 | text_to_columns | `delimiter_mode: literal\|regex\|characters`, `column_naming: one_based`, strip fix on pandas 3 | #194, #200 | not switched yet |
| 8 | multi_row_formula | `operation: expression` with `[Row-1:col]`; grouped rolling fix | #194, #206 | not switched yet |
| 9 | cross_tab | real `concat` + `concat_separator`, `merge_case_insensitive_headers`, `sanitize_headers` (#200); `dropna_groups`, `column_order: code_point\|input\|dictionary` (#236) | #200, #236 | not switched yet: header sanitizing has not been compared with `rt.crosstab` on the corpus' saved outputs |
| 10 | find_replace | `match: whole\|any_part\|beginning`, `case_sensitive`, `mode: replace\|append` + `append_columns` | #206 | not switched yet |
| 11 | record_id | `position: last\|first`, `pad_width` | #200 | not switched yet |
| 12 | running_total | `null_as_zero` | #200 | not switched yet |
| 13 | sample | `group_by` | #200 | not switched yet |
| 14 | dataframe_union | input order past 10 inputs (bug fix) | #194 | in use |
| 15 | dataframe_from_csv | `on_missing_file: empty\|fail`, `keep_default_na` | #200 | used by the header-less / line read below (`keep_default_na: false`) |
| 16 | summarize, text_to_columns, data_cleansing | pandas 3 `str` dtype gates (bug fix) | #194 | n/a |
| 17 | select_columns | a `"*Unknown"` entry in `columns` places the unlisted columns there | #236 | not switched yet (`rt.apply_select` also renames and retypes) |
| 18 | mongodb_reader, dataframe_flatten_nested_columns | `flatten`, `flatten_max_depth` (dotted names, 0-based positions, lists of documents); `expand_document_arrays` | #241 | not switched yet (`rt.mongo_shape` also applies the saved field order and types) |
| 19 | per_row_http_fetcher | `header_fields`, `body_fields` + `body_fields_format`, `response_headers_column`, `output_file_column` / `output_file_template` | #241 | not switched yet |
| 20 | dataframe_from_csv | `has_header` (Field_1..n), `read_mode: lines` + `line_column_name` | #242 | **ADOPTED (0.10.234)** (`test_headerless_csv_input_uses_reader`) for files without a header whose saved names are Field_1..n, and for delimiter `\0` (one line per record); saved custom names and record limits keep `rt.read_delimited` |
| 21 | dataframe_to_csv / _excel / _parquet | `file_name_from_field`, `file_name_mode: full_path\|replace_name\|prefix\|suffix`, `keep_file_name_field` | #242 | **ADOPTED (0.10.234)** (`test_file_name_from_field_suffix`) for ChangeFileName / AppendSuffix / PrependPrefix. Mode Path stays `rt.write_multifile`: its values are Alteryx machine paths that the runtime maps under `ALTERYX_DATA_DIR` |
| 22 | dataframe_from_csv / _excel / _yxdb, file_ingestion | `file_name_field`, `file_name_format: full_path\|name\|stem` | #242 | not switched yet (`rt.add_file_name` still added after the reader) |
| 23 | create_points | `geometry_format: wkt\|geojson`, `null_invalid` | #243 | not switched yet |
| 24 | spatial_info, geo_buffer | `measurement: projected\|geodesic`, WKT/GeoJSON text input; geo_buffer `distances` + `rings` | #243 | not switched yet |
| 25 | spatial_join | `predicate`, any geometry types, `unmatched_asset_name`, `right_prefix` | #243 | not switched yet |
| 26 | spatial_process | `intersection` / `difference` / `symmetric_difference` / `union` with `second_geometry_column`; `dissolve` with `group_by` | #243 | not switched yet |
| 27 | new `find_nearest` | targets + universe, `num_nearest`, `max_distance`, `distance_units`, `direction_format`, `universe_prefix` | #243 | not switched yet |
| 28 | file_lister | `recursive`, `column_set: default\|extended` (FullPath, Directory, FileName, ShortFileName, times, Size, attribute flags) | #242 | not switched yet |
| 29 | pdf_report | `${VAR}` in `file_path`; `template: html_rows` + `html_column` (one PDF per row) | #242 | not switched yet |
| 30 | smtp_send_asset | `host_env_var`, `sender_env_var`; login optional | #242 | not switched yet |
| 31 | dataframe_describe | `output_format: wide\|long` (FieldName / Name / Value) | #236 | not switched yet |
| 32 | loop_gate_asset | `feedback_mode` (feed an iteration output back until empty, union the rest), `feedback_on_max_iterations` | #241 | not switched yet: the iterative macro body is a generated module; it could be the feedback callable |
| 33 | python_asset | `print()` no longer corrupts the result (bug fix) | #194 | converted Python tools are still plain `@asset` functions |
| 34 | optimization | `method: milp` really calls `scipy.optimize.milp`, `variable_type_column`, constraints from a second upstream (`constraints_asset_key`, matrix or long, `<=` `>=` `=`), `objective_value_column` | #241 | not switched yet (the Optimization tool is still a stub) |
| 35 | filter, formula, multi_row_formula | whitespace inside quoted literals kept (bug fix) | #227 | the converter's `\x20` escapes are harmless and stay |
| 36 | pearson_correlation | `null_handling: pairwise\|zero`, `output_shape: matrix_with_field_column` | #236 | not switched yet (still a stub) |
| 37 | dataframe_to_csv (+ reader, see 20) | `header`, `line_terminator`, empty `delimiter` = one column written as is | #242 | **ADOPTED (0.10.234)** (`test_headerless_csv_output_uses_writer`, `test_no_delimiter_output_single_field`) unless quotes are forced or a no-delimiter file has more than one field (those keep `rt.write_delimited`) |

## Missing components

| Need | Delivered as | PR | Converter |
|---|---|---|---|
| Join Multiple | `join_multiple` | #208 | not switched yet |
| JSON Parse long format | `json_parse_long` | #212 | not switched yet |
| Ensure fields | `ensure_fields` | #236 | not switched yet |
| Field metadata (Field Info) | `field_info` (Name, Type, Size, Scale, Source, Description) | #236 | not switched yet |
| Shapefile / GeoJSON reader | `dataframe_from_spatial_file` (pyshp, reprojected with pyproj) | #243 | not switched yet |
| Dynamic Input (list of files) and Blob Input | `dataframe_from_file_list` (`path_column`, `read_mode: blob`) | #242 | not switched yet |
| BSON decoder | `blob_convert` `operation: from_bson` | #241 | not switched yet |
| Download with headers / payload from fields | `per_row_http_fetcher` (row 19) | #241 | not switched yet |
