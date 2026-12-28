# Alteryx tool to Dagster mapping

What each Alteryx tool becomes, and the differences to declare. Component ids and fields were checked against Eric's component library (`dagster-community-components` 0.10.290); a component's `defs.yaml` uses `type: dagster_community_components.<ClassName>`. Read the component's schema before writing YAML (`dagster-component schema <id> --format json`, or `dg list components --json` and the component's README): fields change between releases. Never invent a component or a field. "Hand-written" means a `@dg.asset` in pandas following the rule in [tool-recipes.md](tool-recipes.md).

**The rule for components.** Use a component only when its behaviour matches Alteryx for that configuration (the "When" column). Otherwise write a `@dg.asset` in pandas using the helper module ([helpers.md](helpers.md)) and say why in the decision record. In particular, never hand an Alteryx expression to the `filter` or `formula` components: they evaluate pandas expressions (case-sensitive `==`, NaN propagation, errors swallowed into NaN), which is not Alteryx. Prefer one general component over a tool-specific one, and never use a deprecated component (`cloud_storage_copy_asset` and the `*_to_database_asset` family: use `object_store_copy_asset`).

**Shared connections.** Components that reach a database or service take a shared resource next to their credential fields: `resource_key` on `dataframe_from_sql`, `dataframe_to_table`, `mongodb_reader` and `per_row_http_fetcher`, `table_resource_key` on `object_store_copy_asset`. For an estate, define one resource per saved connection (`sql_url_resource` with `connection_url_env_var`, a `mongodb_resource`, an `http_resource`) and point every component at it, instead of repeating `database_url_env_var` everywhere.

Class: **MECH** = mechanical; **JUDG** = needs a judgment call or the user's confirmation; **REDESIGN** = needs a design decision.

## Contents

- [In and out](#in-and-out)
- [Preparation](#preparation)
- [Join](#join)
- [Parse and transform](#parse-and-transform)
- [Developer, reporting and macros](#developer-reporting-and-macros)
- [Spatial](#spatial)
- [In-Database](#in-database)
- [Scheduling and the platform](#scheduling-and-the-platform)
- [Not convertible without a decision](#not-convertible-without-a-decision)

## In and out

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Text Input | `inline_dataframe` (`asset_name`, `columns`, `rows`, `dtypes`) | Types from the saved `Fields/Field@type`: `Int*`/`Byte` to `Int64`, `Double`/`Float`/`FixedDecimal` to `float64`, `Bool` to `boolean`, everything else text. Without saved types: a column of integers is Int64, numbers float64, and a column with a leading-zero value (`0990930`) stays text. An empty `<c />` is Null: write it as `null` in `rows`. Dates stay `yyyy-mm-dd` text | MECH |
| Input Data, CSV | `dataframe_from_csv` (`file_path`, `delimiter`, `dtype`, `has_header`, `keep_default_na`, `on_missing_file`, `nrows`, `read_mode`) | Set `on_missing_file: fail` (Alteryx errors on a missing file; the default returns an empty frame). Read every saved field as text (`dtype: {<field>: str}`), as Alteryx does, and `keep_default_na: false` so `""` stays `""` (pandas would make it Null). No header row: `has_header: false` (fields `Field_1..n`). Delimiter `\0`: `read_mode: lines`. Record Limit: `nrows`. Always set `delimiter` (its default `auto` sniffs; Alteryx uses the saved one; tab is `\t`). Alteryx truncates text to the field length (commonly 254); the reader does not: declare it, or hand-write the truncation when values can be longer. A wildcard path unions the files (in file-system order) | MECH |
| Input Data, Excel | `dataframe_from_excel` (`file_path`, `sheet_name`, `header_row`, `nrows`) | Sheet from the `\|\|\|Sheet1$` suffix (without `$` and backquotes). pandas infers cell types; dates and mixed columns can differ. Named ranges, a SQL query against Excel, or `<List of Sheet Names>` (one `Sheet Names` row per sheet): hand-written | MECH |
| Input Data from S3, Azure Data Lake, GCS, SFTP / FTP (Amazon S3 Download, Azure Data Lake File Input, a Download of an `ftp://` / `sftp://` URL) | `object_store_copy_asset` (`source_url`, `dest_url` under `ALTERYX_DATA_DIR`, `*_storage_options_env_vars`, `wildcard`) then the file reader | The general file mover: copy the object down, then read it as above. Credentials only through the storage-options environment variables. For a plain file-to-table load with no transform in between, `object_store_copy_asset` can load the table itself (`dest_table`, `table_if_exists`, `table_load_method`, `read_as_text: true`) | JUDG |
| Input Data, yxdb | `dataframe_from_yxdb` (`file_path`, `if_missing`) | Needs the `import-yxdb` package in the project | MECH |
| Input Data, database (ODBC, OLE DB, `aka:` alias, native drivers) | `dataframe_from_sql` (`query`, `database_url_env_var` or `resource_key`) | The query is kept as written, in the source dialect. The connection becomes one SQLAlchemy URL in an environment variable named from the DSN / server / database / alias (`ALTERYX_CONN_<NAME>`), never copied; or `resource_key` naming the shared connection resource | JUDG |
| Input Data, shapefile and other spatial | hand-written asset (`pyshp` / `geopandas`), geometry as GeoJSON text ([tool-recipes.md](tool-recipes.md#spatial)) | REDESIGN |
| "Output File Name as Field" | `dataframe_from_csv` `add_filename_column: true` (`filename_column_name: FileName`, `file_name_format`: `full_path` / `name` / `stem` for Alteryx's full path / file name / file name only) | The field is added last. Alteryx keeps an Excel sheet spec in the full path: check | MECH |
| Output Data, CSV | `dataframe_to_csv` (`upstream_asset_key`, `file_path`, `delimiter`, `header`, `line_terminator`, `columns`) | pandas formats floats and bools its own way; compare files as rows, not bytes. No header row: `header: false`; delimiter `\0`: `delimiter: ""`; Alteryx writes CRLF line ends on Windows: `line_terminator: "\r\n"` when a reader cares. BOM or forced quoting: hand-written | MECH |
| Output Data with `Disable` True (or the workflow's "Disable All Tools that Write Output") | nothing written: keep the upstream asset, drop the write, or gate it behind a `dg.Config` flag that defaults off | Alteryx skips the write; a component would write on every run | JUDG |
| Upload to S3, Azure Data Lake, GCS, SFTP / FTP (Amazon S3 Upload, Azure Data Lake File Output, an FTP Upload) | the file writer, then `object_store_copy_asset` (`source_url` = the written file, `dest_url`) | Same rules as the download row; `after_transfer: delete` when the local copy must not stay | JUDG |
| Output Data, Excel | `dataframe_to_excel` (`upstream_asset_key`, `file_path`, `sheet_name`, `if_sheet_exists`) | Alteryx's append-to-sheet and overwrite-range options: check `if_sheet_exists`; otherwise declare | JUDG |
| Output Data, yxdb | `dataframe_to_parquet` (`upstream_asset_key`, `file_path`) | No public yxdb writer: write Parquet and switch every reader of that file; readers outside Dagster must change (declare) | JUDG |
| Output Data, database | `dataframe_to_table` (`upstream_asset_key`, `table`, `schema`, `if_exists`, `operation`, `key_columns`, `database_url_env_var` or `resource_key`) | Create New Table: `if_exists: fail`; Append Existing: `append`; Overwrite Table (Drop): `replace`; Update (warn or error on failure): `operation: update`; Update; Insert if New: `operation: upsert`; both need `key_columns` (the table's primary key, which Alteryx's update modes also require). "Delete Data and Append" has no field: hand-written (`DELETE FROM` then append, in one transaction), or declare | JUDG |
| Output Data, one file per field value ("Take File/Table Name From Field") | `dataframe_to_csv` / `dataframe_to_excel` / `dataframe_to_parquet` `file_name_from_field`, `file_name_mode`, `keep_file_name_field` | `MultiFileType` to `file_name_mode`: Path `full_path`, Change File Name `replace_name`, Prepend Prefix `prefix`, Append Suffix `suffix` (no separator added, as in Alteryx). `keep_file_name_field` defaults to true; set it from `KeepField` (Alteryx's default is off) | JUDG |
| Dynamic Input, read a list of files | `dataframe_from_file_list` (`upstream_asset_key`, `path_column`, `format`, `read_mode: union`, `delimiter`, `has_header`, `keep_default_na: false`, `on_missing_file: fail`) | Unions by name, every file read like the template. "Modify SQL Query" per row (replace a string, update a WHERE clause, a stored procedure): hand-written loop over the control rows with `dataframe_from_sql`'s connection | JUDG |
| Directory | `file_lister` (`path` = the folder plus the file spec as a glob, `recursive` for subfolders, `column_set: extended`, `download: false`) | A spec with several `;`-separated patterns: one lister per pattern, unioned. `extended` gives Alteryx's columns (`FullPath`, `Directory`, `FileName`, `ShortFileName`, times, `Size`, attribute flags); row order is not guaranteed: sort when it matters | MECH |
| Blob Input, Blob Output, Blob Convert | Blob Convert: `blob_convert`; Blob Input / Output: hand-written (bytes column, see tool-recipes.md) | JUDG |
| Browse | nothing (drop) | Row counts and a preview go in materialization metadata (`dagster/row_count`, a markdown preview) | MECH |
| Download (text body, headers and form payload from fields, output to a file named by a field) | `per_row_http_fetcher` (`upstream_asset_key`, `url_column`, `method`, `headers`, `header_fields`, `body_fields`, `body_fields_format: form`, `response_headers_column: DownloadHeaders`, `output_file_column`, `max_workers: 1`, `auth_username_env_var` / `auth_password_env_var` / `auth_token_env_var` or `resource_key`) then `select_columns` | Set `max_workers: 1`: the default (10) runs requests in parallel, Alteryx one at a time in order. The body lands in `<output_prefix>_body` (plus `_status`, `_json`): rename it to `DownloadData` and drop the others with `select_columns`. Credentials and secret headers only from environment variables or the shared `http_resource`. Check the failed-request behaviour against tool-recipes.md | JUDG |
| Download (Blob or temp-file output, body from one field, anything the row above cannot set) | hand-written asset with `requests` ([tool-recipes.md](tool-recipes.md#files-paths-and-connectors)) | JUDG |
| MongoDB Input | `mongodb_reader` (`database`, `collection`, `query`, `projection`, `connection_string_env_var` or `resource_key`), then flatten in pandas | Flatten to dotted names with 0-based array positions in the saved field order (tool-recipes.md); the reader's own `flatten` option may name or order fields differently: check against the saved MetaInfo before using it. Manual-mode fields: also a `projection` | JUDG |
| JSON Parse | hand-written: one row per leaf, `JSON_Name` as a dotted path with 0-based array positions, `JSON_ValueString` | JUDG |

## Preparation

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Select | `select_columns` (`upstream_asset_key`, `columns`, `rename`, `drop_columns`, `reorder`) | When no field changes type or size and the output is fixed by the grid (`*Unknown` unchecked, or the order unchanged). A type or size change, or a reordered grid with `*Unknown` checked: hand-written with `ax.to_type` per changed field. A listed field missing upstream is skipped, as Alteryx does (it warns) | MECH |
| Filter (Basic or Custom) | hand-written: `ax.split_filter(df, cond)`; a `@dg.multi_asset` with outputs `<name>_true` / `<name>_false` when both anchors are read | Case-insensitive `=`, Alteryx Null logic, AND/OR left to right, a Null condition goes to False (UNCONFIRMED), an error fails the asset. Basic mode: build the expression from `Simple/Field`, `Operator`, `Operand` (numbers unquoted when the field is numeric) | MECH |
| Formula | hand-written: `ax.apply_formula(df, [(field, type, size, lambda r: ...), ...])` | Expressions in order; each result converted to the field's saved type, size and scale; a disabled expression (`enabled="false"`) is skipped; an error fails the asset | MECH |
| Multi-Row Formula | hand-written: `multi_row` in [tool-recipes.md](tool-recipes.md#row-and-field-tools) | `[Row-1:X]` reads the values already computed for the field being updated; rows outside the group are "0 or Empty" (0 / ""), Null or nearest, per `OtherRows`. The library's `multi_row_formula` takes pandas operations, not Alteryx expressions: do not use it | JUDG |
| Multi-Field Formula | hand-written loop over the selected fields (`[_CurrentField_]`, `[_CurrentFieldName_]`, `[_CurrentFieldType_]`) | Copy-output prefix / suffix and output type as saved; with `*Unknown` selected, new upstream fields of the filtered type are processed too | MECH |
| Sample (First, Last, Skip, 1 of every N) | `sample` (`method: head`, `tail`, `skip_head`, `every_nth`; `sample_size`; `group_by` for Group By) | `every_nth` keeps rows 1, N+1, ... as Alteryx does. With `group_by` the component keeps input order; Alteryx's grouped output order is UNCONFIRMED: declare. First N%, 1-in-N chance: hand-written (random draws differ from Alteryx's: declare) | MECH |
| Sort | `sort` (`by`, `ascending_per_column`, `stable: true`, `na_position: first`, `dictionary_order`, `dictionary_order_style: by_character`) | Number and date keys: `stable: true`, `na_position: first` (the default is `last`). Text keys with dictionary order (`SortInfo@locale` not `"0"`): `dictionary_order: true`, `dictionary_order_style: by_character` (punctuation, digit runs as numbers, lower case first). Code-point order: `dictionary_order: false`. Key types not saved, or mixed: hand-written with `ax.dict_key` | MECH |
| Unique | `unique_dedup` (`subset`, `keep: first`; `output_mode: unique` for U, `duplicates` for D) | Output keeps input order; Alteryx's original Engine sorts by the unique fields: sort first, or declare. Case sensitivity UNCONFIRMED | MECH |
| Record ID | `record_id` (`output_column` = the saved name, `start`, `position: first` or `last`, `group_by`; `pad_width` = the field size when the type is String) | Integer IDs otherwise; Alteryx's default is first position. Leave `sort_by` and `id_prefix` unset | MECH |
| Auto Field | hand-written ([tool-recipes.md](tool-recipes.md#row-and-field-tools)) | The library's `auto_field` optimises memory dtypes, not Alteryx's rule | JUDG |
| Data Cleansing (tool or the stock Cleanse macro) | hand-written per the options saved | Replace Nulls (text to `""`, numbers to 0) and trim are on by default; text options touch text fields only. The library's `data_cleansing` has no number-Null, tab, line-break or duplicate-whitespace options: use it only when the saved options are exactly trim, case and punctuation | MECH |
| Generate Rows | hand-written loop (init, condition, loop) | A loop that leaves the value unchanged must fail, not loop forever. The library's `generate_rows` repeats rows; it has no expressions | MECH |
| Tile | hand-written per method ([tool-recipes.md](tool-recipes.md#row-and-field-tools)) | Output names `Tile_Num`, `Tile_SequenceNum` (check MetaInfo); Equal Sum and Smart Tile: ask or stub | JUDG |
| Dynamic Rename | `dynamic_rename` (`mode`: `first_row`, `add_prefix`, `add_suffix`, `mapping_from_column` with `mapping_asset_key`, `mapping_key_column`, `mapping_value_column`; `columns`) | First-row mode: the component keeps the old name for a Null header cell where Alteryx writes `Field_<n>`: hand-written when the first row can hold Nulls. Remove prefix / suffix, right-input metadata and formula modes: hand-written | JUDG |
| Dynamic Select | hand-written ([tool-recipes.md](tool-recipes.md#row-and-field-tools)) | Types from the saved MetaInfo when known, else inferred by family | JUDG |
| Select Records (stock macro) | hand-written: ranges `1`, `3-4`, `-5`, `9+` (1-based) | | MECH |
| Count Records (stock macro) | `count_records` (`count_column: Count`) | Gives 0 rows counted for empty input, as Alteryx | MECH |
| Date Filter (deprecated) | hand-written filter on the saved range (inclusive; a quarter is 3 months) | MECH |

## Join

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Join | hand-written `@dg.multi_asset` with one output per used anchor (`<name>_join`, `<name>_left`, `<name>_right`) | Clashing right fields become `Right_<name>` (keys included), then the select grid applies; J sorted by the keys in dictionary order (original Engine), L and R in input order; Null keys match each other and keys compare case-sensitively (both UNCONFIRMED: declare). `dataframe_join` collapses same-name keys, coerces key types and has one output: do not use it for an Alteryx Join. Pattern in [examples.md](examples.md) | JUDG |
| Join by record position | hand-written: pair rows by position; extra rows to L / R | MECH |
| Join Multiple | hand-written ([tool-recipes.md](tool-recipes.md#join-family-and-union)): full outer by default (inner with "Only Output Records that Join from All Inputs"), or by record position; clashing names of inputs 2..n become `Input_#<n>_<name>`, n the connection number | JUDG |
| Union | `dataframe_union` (`upstream_asset_keys` in connection order, `mode: by_name` or `by_position`) | When the inputs are in connection-name order (`#1`, `#2`, ...) or a saved output order, and the mode is by name or by position. "Output Common Subset": `join: inner`. Manual mode: hand-written. Missing fields become Null (integers turn float). With 11 or more inputs, check the component keeps your list order (the full edition found it sorting them by name) | MECH |
| Append Fields | `append_fields` (`upstream_asset_key` = Targets, `source_asset_key` = Source, `mode: cartesian`, `clash_prefix: Source_`) | Then the select grid (hand-written rename or `select_columns`). The default `mode: first_row` keeps only the first source row: always set `cartesian`. Warn / Error above 16 Source rows (`CartesianMode`): add a check that logs or raises | MECH |
| Find Replace | `find_replace` (`lookup_asset_key` = Source, `lookup_key_column` = `FieldSearch`, `target_column` = `FieldFind`, `match: whole` / `any_part` / `beginning`, `case_sensitive`, `replace_multiple`; `mode: replace` with `lookup_value_column`, or `mode: append` with `append_columns`) | Whole-word matching: hand-written. Several matching lookup rows: check which wins (Alteryx: UNCONFIRMED; the full edition took the first in R order) | JUDG |

## Parse and transform

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Summarize | `summarize` (`group_by`, `aggregations`, `dropna_groups: false`, `sum_all_null: "null"`, `group_by_rename`, `concat_separator`) | When the Group By fields come first and every action is a plain aggregation on a numeric field (Sum `sum`, Count `size`, Count Non Null `count`, Min `min`, Max `max`, Avg `mean`, First `first`, Last `last`, Median `median`); output names from the saved `rename`, in the named form `aggregations: {total_revenue: {col: revenue, agg: sum}}`. `dropna_groups: false` keeps the Null group; `sum_all_null: "null"` makes a Sum of only Nulls Null. Concatenate with start / end text, Count Distinct, Count Blank, Mode, Longest / Shortest, "Ignore 0's", spatial and finance actions, text Min / Max (case-blind in Alteryx), or no Group By with possibly empty input (Alteryx emits no row): hand-written ([tool-recipes.md](tool-recipes.md#summarize-cross-tab-transpose)) | MECH |
| Cross Tab | `cross_tab` (`index_column`, `pivot_column`, `value_column`, `agg_func`, `merge_case_insensitive_headers: true`, `sanitize_headers: true`, `dropna_groups: false`, `column_order: dictionary`, `fill_value: null`, `concat_separator`) | When the method is one the component's `agg_func` supports (read the schema) and the new names need no method prefix (`AVG_`, `COUNT_`: check the saved MetaInfo). The defaults (`fill_value: 0`, `dropna_groups: true`, `column_order: code_point`) are not Alteryx: set all of them | MECH |
| Transpose | `transpose` (`output: name_value`, `key_columns`, `data_columns`, `name_column: Name`, `value_column: Value`) | Row by row, as Alteryx. The default `output: matrix` is a matrix `.T`: always set `name_value`. Value type when data fields mix numbers and text: check (UNCONFIRMED) | MECH |
| Running Total | `running_total` (`value_column`, `output_column: RunTot_<field>`, `group_by`, `null_as_zero: true`) | One field per component; several fields in one tool, or a step inside a chain: hand-written. Leave `sort_by` unset (Alteryx keeps input order) | MECH |
| Text To Columns | `text_to_columns` (`column`, `separator`, `delimiter_mode: characters`, `column_naming: one_based`, `strip_whitespace: false`, `max_splits: <N-1>`, `output_columns: [<root>1, ...]`, `keep_source: true`; `expand_to_rows: true` for split to rows) | `separator` holds the delimiter characters with `\t` / `\s` turned into a tab / a space. "Drop extra" or "error" for extra text, and the quote / parenthesis `Flags`: hand-written ([tool-recipes.md](tool-recipes.md#parse-tools)) | MECH |
| RegEx | hand-written (parse, replace, match, tokenize) with `ax.boost_re`, case-insensitive unless unchecked | The library's `regex_parser` uses Python syntax and its own column names: not used | MECH |
| DateTime tool | hand-written with the pattern translation in [tool-recipes.md](tool-recipes.md#parse-tools) | English only | MECH |
| JSON Parse | hand-written: one row per leaf, `JSON_Name` as a dotted path with 0-based array positions, `JSON_ValueString` (or the typed value fields) | `json_flatten` makes columns, not Alteryx's long rows | JUDG |

## Developer, reporting and macros

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Python tool (Jupyter) | hand-written asset that runs the notebook's code with `Alteryx.read("#1")` returning the upstream DataFrame and `Alteryx.write(df, n)` setting output n (a small shim class in the asset) | Packages it installs (`Package.installPackages`) go in the project's dependencies; a `@dg.multi_asset` when several outputs are read | JUDG |
| R tool | `r_script` (`upstream_asset_key`, `script`, `r_packages`) | Its script gets `df` and must assign `out_df`: replace `read.Alteryx("#1", ...)` with `df` and `write.Alteryx(x, 1)` with `out_df <- x`. Needs Rscript and the `arrow` R package (the default `intermediate_format: parquet`) on the run host. Several inputs or outputs: hand-written with Pipes | JUDG |
| Run Command that copies, moves, renames files or creates a folder (`copy`, `xcopy`, `robocopy`, `move`, `mkdir`) | `object_store_copy_asset` (`source_url`, `dest_url`, `wildcard`, `recursive`; `after_transfer: delete` for a move; `operation: create_directory` for a folder) | Works for local, S3, ADLS, GCS and SFTP paths; nothing to shell out to | MECH |
| Run Command (any other program) | hand-written asset with `subprocess.run([...], check=True, encoding="utf-8")` | **Arguments are never copied** (they may hold credentials): read them from an environment variable (`ALTERYX_RUNCMD_<id>_ARGS`) or rebuild them with the user. The working directory was the workflow's folder; no shell; a non-zero exit fails the asset | JUDG |
| Block Until Done, Cache Dataset | nothing (pass-through) | MECH |
| Detour / Detour End | the saved branch (`DetourRight`) is the one that runs; the other branch's tools receive no records: drop them. An app question that flips it becomes a `dg.Config` flag and both branches stay | JUDG |
| Test, Message | folded into the asset: log the message (`context.log`), raise on an error-level message or a failed test; a Test becomes a blocking asset check | MECH |
| Email (one message per record) | hand-written with the `smtp_resource` resource; sends only when an environment flag is set (`ALTERYX_EMAIL_ENABLED=1`), so tests never mail anyone | Server, credentials and literal addresses from environment variables | JUDG |
| Email (one notification per run) | `email_send_asset` (`provider: smtp`, `resource_key`, `to_env_var`, `subject`, `body`, `dry_run`) | `dry_run: true` in tests | JUDG |
| Reporting (Table, Text, Layout, Report Header, Image) and charts | hand-written HTML snippets ([tool-recipes.md](tool-recipes.md#reporting-and-profiling)), or a redesign with `html_dashboard` / `static_site` | Alteryx's layout engine is not reproduced: say so | REDESIGN |
| Render | to HTML: hand-written document; to PDF: `pdf_report` (`template: html_rows`, `html_column`, `output_path_column`, `file_path`) | Batch render, page layout details: declare | REDESIGN |
| Basic Data Profile, Field Info | hand-written profile rows ([tool-recipes.md](tool-recipes.md#reporting-and-profiling)); or materialization metadata | JUDG |
| Standard macro | inline its tools in the calling workflow's rewrite (after applying the call's question answers to them), one header line per macro tool as `<macro tool id>@<call id>` | Nesting: inline recursively; say how deep. Action rules: [tool-recipes.md](tool-recipes.md#macros) | JUDG |
| Batch macro | a plain function holding the macro's body, called once per control record inside the calling asset; control fields fill the control parameters (Update Value of a setting or a substring); outputs unioned | Rules and runner: [tool-recipes.md](tool-recipes.md#macros). Group-by mappings and other action types: REDESIGN | REDESIGN |
| Iterative macro | a loop inside the calling asset: the Iteration output feeds the next run until empty or the iteration limit (`LimitBehavior`: error, warn, stop); `[Engine.IterationNumber]` counts from 0 | REDESIGN |
| Analytic app questions | `dg.Config` on the asset with the saved defaults; an expression reading a question reads the config | JUDG |
| CReW macros: Ensure Fields | hand-written ([tool-recipes.md](tool-recipes.md#row-and-field-tools)) | JUDG |
| CReW Runner / Conditional Runner / List Runner (one workflow starts another) | a dependency between the two workflows' assets, or one job over both; across code locations: `event_automation` with a `run_status` trigger (`status: SUCCESS`, `job_name`) and a `launch_job` action | Conditional Runner's "run on error" branch: `status: FAILURE` | JUDG |
| Optimization | `optimization` (`method: milp` with `variable_type_column` for integer problems, `constraints_asset_key`, `objective_value_column`, `maximize`) | Solver results can differ in ties and tolerance: compare against the saved answer | REDESIGN |

## Spatial

Objects are GeoJSON text in WGS84; measures are geodesic, in miles unless a unit is given ([tool-recipes.md](tool-recipes.md#spatial)). A component is used only when its output column names, units and geometry format are set to match the saved MetaInfo; otherwise hand-written with shapely and pyproj.

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Create Points | `points_from_latlon` (`longitude_column`, `latitude_column`, `geometry_column: Centroid`) | The component makes shapely objects; convert to GeoJSON text when a later step or output reads the text | JUDG |
| Spatial Info | `spatial_info` (`measurement: geodesic`, `geometry_format: geojson`, `area_unit: sq_miles`, `length_unit: miles`, `metrics`) | Rename the outputs to Alteryx's names (`AreaSqMi`, ...) | JUDG |
| Trade Area (one or several radii, eliminate overlap) | `geo_buffer` (`measurement: geodesic`, `units: miles`, `distance` or `distances`, `rings: true` for eliminate overlap, `geometry_format: geojson`) | Vertex counts differ from Alteryx's; output column `SpatialObject_TradeArea`: rename | JUDG |
| Drive Time | `drive_time` (`provider`, `drive_minutes`, `api_key_env_var`) | A routing service other than Alteryx's: polygons differ, declare | REDESIGN |
| Spatial Match | `spatial_join` (`regions_asset_key` = universe, `predicate`, `unmatched_asset_name` for the Unmatched anchor) | Check field order and naming against the grid; else hand-written | JUDG |
| Spatial Process | `geo_overlay` (`how: intersection` ...) for two layers; two objects of one record: hand-written (`SpatialObj_Process`) | JUDG |
| Find Nearest, Poly-Build, Generalize, other spatial tools | hand-written, or `poly_build` / `geo_simplify` after reading their schema | JUDG |

## In-Database

The whole In-DB chain runs in the database. Compile it into one SQL query per Data Stream Out (or Browse In-DB) and read it with `dataframe_from_sql`; the intermediate tools are `merged into` that asset. The SQL is ANSI-quoted: check it against the target dialect.

| Alteryx tool | SQL | Differences |
|---|---|---|
| Connect In-DB | the saved query, or `SELECT * FROM <table>` | The connection alias becomes the URL environment variable (or the shared resource) |
| Filter In-DB | `WHERE ...` (True) / `WHERE NOT (...)` (False) | Rows where the condition is NULL are in neither output |
| Formula In-DB | the expressions copied as written (they are already SQL) | |
| Select / Summarize / Union / Join In-DB | `SELECT` list, `GROUP BY`, `UNION ALL`, `JOIN` | Union In-DB matches fields by name, `UNION ALL` by position: list the columns in one order. A join of same-name columns needs explicit aliases (Alteryx's naming is not documented) |
| Data Stream Out | `dataframe_from_sql` | "Sort records before streaming out": add the `ORDER BY` of its sort fields; otherwise order is not guaranteed |
| Browse In-DB | `dataframe_from_sql` | Materialized as an asset so the logic is kept (Alteryx only showed it) |
| Data Stream In, Write Data In-DB | hand-written with a SQL resource (`sql_url_resource` `execute`), or `dataframe_to_table` for a plain write | Temporary tables become a CTE or a staging table. A chain that ends in a table can stay in the warehouse with `warehouse_filter` / `warehouse_formula` / `warehouse_union` (CTAS) after reading their schema |

## Scheduling and the platform

| Alteryx | Dagster | Notes |
|---|---|---|
| Alteryx Server / Gallery schedule (not in the workflow file) | `dg.ScheduleDefinition(job=..., cron_schedule=..., execution_timezone=..., default_status=STOPPED)` | Ask for the schedule; without one, no schedule (the workflow ran by hand) |
| A workflow run once per date or per value (an app question filled per run, a backfill by hand) | a partitioned job: partitions on the assets, or `task_graph_job` / `python_callable_job` with `partition_type` and the `partition_*` fields | The question becomes the partition key; backfills replace the manual reruns |
| A workflow that reads a file another workflow writes | a dependency on the writing workflow's asset, plus an automation condition or one job over both | List every such file in the estate map (repo-migration.md) |
| Workflow Events (Run Command or Send Email before run, after run, after run with errors, after run without errors) | `event_automation`: a `run_status` trigger (`STARTED`, `SUCCESS`, `FAILURE`, with `job_name`) and an `email`, `webhook` or `launch_job` action; a command run before the job: an upstream asset | Email credentials only through the action's `*_env_var` fields; create it `default_status: stopped` |
| Saved connections (`aka:` aliases, DSNs) | one resource or URL environment variable per connection, defined once | Names only in `.env.example` |
| Workflow constants `[User.X]` | `dg.Config` fields or environment variables | |
| `ALTERYX_DATA_DIR` | the one environment variable holding the data folder | Every file path is relative to it |

## Not convertible without a decision

These have no documented behaviour this skill can implement. Leave them as loud stubs (`raise NotImplementedError("ALTERYX-CAVEAT: <reason>")`) in their place in the graph, so the tools after them still have an upstream, and list them in the report with the decision needed: Predictive and Intelligence Suite tools (models), Report Map, Table pivot mode, batch Render, Equal Sum and Smart Tile, connectors without a reader, non-English DateTime languages, `SmartRound`. A model the team can retrain in Python (scikit-learn, statsmodels) is a rewrite, not a translation: its results differ, and the report says so. Optimization and drive time have components now (above), but their results still differ from Alteryx's: declare it.
