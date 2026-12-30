# Alteryx tool -> Dagster mapping

What each Alteryx tool becomes, checked against dagster-community-components **0.10.232** (the 0.10.234 switches noted per row; generated projects pin 0.10.328).

- **Why a tool is Python** comes from `reference/registry-audit.md`, a line-by-line reading of each component's source.
- **Alteryx behaviour** comes from `reference/semantics.md` (official help.alteryx.com pages, each claim tagged; UNCONFIRMED items marked).
- **Gaps** are in `reference/component-wishlist-open.md`.

Statuses are those of the generated `MIGRATION.md`:
- **component**: a registry component in `defs.yaml`.
- **python**: an `@asset` calling `alteryx_rt`, with the reason given.
- **stub**: fails with `ALTERYX-CAVEAT`.
- **dropped / passthrough / inlined**: no asset of its own.

Every expression (Formula, Filter, Multi-Row, Multi-Field, Generate Rows, Dynamic Select/Rename by formula) is translated by `formula.py` and evaluated by `alteryx_rt`, never by pandas `eval`. Untranslated functions make the tool a stub that names them.

## In/Out

| Alteryx tool | Becomes | Differences |
|---|---|---|
| Text Input | `inline_dataframe` (component) | Types from the saved field types (`Int*` -> Int64, numbers -> float64, Bool -> boolean). When no type was saved, a column whose values are all integers becomes Int64 and all numbers Double, as Alteryx infers at run time; a value with a leading zero (`0990930`) keeps the column text (WC046's saved answer depends on it) (note, not TODO; the original engine's T/F to Bool is not applied). Dates stay text in Alteryx's `yyyy-mm-dd` form (alteryx_rt compares and formats them as dates). An empty cell is Null, in a text field too (saved answers of public workflows). |
| Input Data, CSV | `dataframe_from_csv`; with no header row, `dataframe_from_csv` `has_header: false` when the saved names are Field_1..n and delimiter `\0` as `read_mode: lines` (0.10.234), python `rt.read_delimited` for saved custom names or a record limit | The reader returns an **empty frame** on a missing file, and "" becomes Null (Alteryx keeps empty strings). Alteryx's 254-character field-length truncation is not applied. A wildcard path is concatenated by the reader, as Alteryx unions the files. No header row: fields named as saved (Field_1..n by default). "Output File Name as Field" (any file format): `rt.add_file_name` after the reader. |
| Input Data, Excel | `dataframe_from_excel` | The sheet comes from the `|||Sheet$` suffix. Named ranges and SQL against Excel are a TODO. |
| Input Data, yxdb | `dataframe_from_yxdb` | Needs `import-yxdb` (added to the generated pyproject). |
| Input Data, ODBC / OLE DB / alias (`aka:`) / native drivers | `dataframe_from_sql` with `ALTERYX_CONN_<name>` | The connection string is never copied, and passwords are redacted from every file. `<name>` comes from the DSN, driver, server, database or alias; user and password values are left out (before this fix a short connection string put its password into the name). The query is kept as written in the source dialect. |
| Input Data, shapefile | python `rt.read_spatial_file` (pyshp; reprojected to WGS84 when the .prj names another system) | Attribute fields then `SpatialObj` as GeoJSON text. Other spatial formats through geopandas when installed. |
| Output Data, CSV / Excel / Parquet | `dataframe_to_csv` / `dataframe_to_excel` / `dataframe_to_parquet`; `file_name_from_field` + `file_name_mode` for "Take File/Table Name From Field" with Change File Name / Prefix / Suffix (0.10.234), python `rt.write_multifile` for mode Path. CSV without a header or with no delimiter: `header: false`, `line_terminator`, `delimiter: ""` (0.10.234) | pandas formatting (floats, bools). Excel "append/overwrite sheet" options: the component overwrites the file (TODO). One file per field value: whole path or changed file name; prefix/suffix modes add no separator (TODO to check). |
| Output Data, yxdb | `dataframe_to_parquet` (`.yxdb` -> `.parquet`) | No registry component writes yxdb. Inputs of the same conversion that read the file are switched to the Parquet file (`file_ingestion`); readers outside Dagster must move (note). |
| Output Data, database | `dataframe_to_table` | The saved Output Option maps to `if_exists` (overwrite/drop -> replace, append, create -> fail) or `operation` (update / update-insert / upsert, keyed on the table's primary key with `key_columns: auto`). 'Delete Data & Append' appends without deleting (TODO). The connection env var is a setup step. |
| Dynamic Input (ReadList, path) | python `rt.dynamic_input_list` | Reads each listed file and unions them by name. Other modes are stubs. |
| Browse, Browse In-DB | dropped / see In-DB | Dagster shows row counts in materialization metadata. |
| Download | `per_row_http_fetcher` + `select_columns` for a plain GET string download with nothing reading DownloadHeaders (component). python `rt.download` otherwise | One request per row, in order. `rt.download` takes headers and payloads from fields, writes DownloadData / DownloadTempFile and DownloadHeaders; credentials and static secret headers come from `ALTERYX_DL_<id>_*` env vars, never copied. |
| MongoDB Input | `mongodb_reader` + python `rt.mongo_shape` | Connection string from `ALTERYX_MONGO_<server>` (setup step). Nested documents and arrays flatten to dotted names with 0-based positions, in the saved field order, with the saved (or Manual-mode) types; new keys follow in Automatic mode. Manual-mode elements also become a projection. |
| JSON Parse | python `rt.json_parse` | One row per leaf, `JSON_Name` as a dotted path with 0-based array indices. `json_path_extractor` extracts named paths, not Alteryx's long format. |

## Preparation

| Alteryx tool | Becomes | Differences |
|---|---|---|
| Select | `select_columns` when no type changes. python `rt.apply_select` when a field changes type or size. | `*Unknown` handled. Fields listed but missing upstream are skipped, as Alteryx does. Names match whatever their case; the output keeps the grid's spelling. |
| Filter (Basic or Custom) | `filter` per used anchor. The False anchor is a second `filter` with `negate: true`. | The condition runs through alteryx_rt: case-insensitive `=`, Null logic, and AND/OR evaluated left to right at equal precedence. A Null condition sends the row to False. An error fails the run (the component alone would pass rows through or write NaN). |
| Formula | `formula` (expressions in order) | Each expression goes through `rt.formula` and is converted to the field's Alteryx type and size (e.g. V_String size truncation, Int overflow -> Null). An error fails the run instead of setting the column to NaN. A formula on an existing field keeps that field's type and size. A field computed more than once in one tool is python `rt.formula`, one line per expression. |
| Multi-Row Formula | python `rt.multi_row` | A row loop per group, in input order. `[Row-1:X]` reads values computed so far. "0 or Empty" / "Null" / "Nearest" handled. The registry `multi_row_formula` has no expressions, and its grouped rolling returns NaN. |
| Multi-Field Formula | python `rt.multi_field` | `[_CurrentField_]` and `[_CurrentFieldName_]`, copy-output prefix/suffix, and the output type. |
| Sample (First/Last/Skip/1-in-N, no groups) | `sample` | Grouped samples are python (`sample` has no group_by). |
| Sort | `sort` when every key is a number or date (`stable: true`, the default since 0.10.232; `na_position: first`), and when every key is text (`dictionary_order_style: by_character`, 0.10.234). python `rt.sort` when the key types were not saved. | Alteryx dictionary order (punctuation, digit runs as numbers, lower case first at each position) is `by_character`; checked equal to `rt.sort` in `tests/test_registry_next.py`. |
| Unique | `unique_dedup` (U and/or D anchors) | Output keeps input order. Alteryx's original engine sorts by the unique fields (AMP does not guarantee order). |
| Record ID | python `rt.record_id` | The component appends the column last and has no zero-padded text IDs. |
| Auto Field | python `rt.autofield` | Integer-looking text becomes Int64, other numbers float64. Alteryx's smallest-size choice is not modelled. |
| Data Cleansing (tool or the stock Cleanse macro) | python `rt.data_cleansing` | The macro's saved options are read by their interface names (`List Box (11)` the fields, `Check Box (84)` text Nulls, `(117)` number Nulls, `(15)` trim, `(109)` inner whitespace, `(122)` all whitespace, `(53)` letters, `(58)` numbers, `(70)` punctuation, `(77)` with `Drop Down (81)` case) and run in the order of the macro's formulas. |
| Generate Rows | python `rt.generate_rows` | An init/cond/loop expression that leaves the row unchanged fails instead of looping forever. |
| Tile | python `rt.tile` | Equal records / equal sum / smart / manual / unique value. |
| Dynamic Select | python `rt.dynamic_select_types` (by type, decided at run time from the saved types or the pandas dtype family) and `rt.dynamic_select_formula` (by formula, over one row per field) | When types were not saved they are inferred from pandas dtypes (a note). |
| Dynamic Rename | python `rt.dynamic_rename` / `rt.dynamic_rename_formula` | First row, prefix/suffix, right-input rows/metadata, and formula modes. Null first-row headers are not named `Field_<n>`. |
| Select Records (stock macro) | python `rt.select_records` | `1`, `3-4` and `9+` ranges. |
| Count Records (stock macro) | `count_records` (`count_column: Count`) | |

## Join

| Alteryx tool | Becomes | Differences |
|---|---|---|
| Join | python multi-asset `rt.join`, one output per used anchor (J/L/R) | Right fields that clash become `Right_<name>` (keys included), the `Left_`/`Right_` select grid is applied, and J is sorted by key (original-engine sort-merge). `dataframe_join` collapses same-name keys, coerces key dtypes, falls back to a positional concat on missing keys and has one output (audit). Null keys: UNCONFIRMED whether Alteryx matches them. alteryx_rt does not. When the right input already has a `Right_<name>` field that is taken, it gets one more `Right_`. |
| Join by record position | python `rt.join` with by_position | |
| Join Multiple (keys, or by record position) | python `rt.join_multiple` / `rt.join_multiple_by_position` | Full outer by default. Clashing names of inputs 2..n become `Input_#n_<name>`, as Designer saves it in the select grid; the grid's `Input_#n_<field>` entries map onto the output names. Input numbers follow the connection names (#n), so an input that sends no records keeps the others' numbers. |
| Union | `dataframe_union` (10 or fewer inputs, by name or position, connection order or the saved output order). python `rt.union` for 11 or more, `rt.union_manual` for manual mode (saved as `ManualDelayed`). | The component orders 11 or more inputs by sorted input names. Missing fields become Null (integers become float). |
| Append Fields | `cross_join` when the select grid is trivial and the saved field lists do not overlap. python `rt.append_fields` otherwise. | `append_fields` keeps only the first source row. `cross_join` suffixes clashes `_left`/`_right`, where Alteryx prefixes `Source_`. Error/Warn above 16 source rows is python. When `Source_<name>` is taken too, the target's field becomes `Target_<name>`. |
| Find Replace | python `rt.find_replace` | Find any part, beginning or whole field, case and whole-word options, and replace or append. `find_replace` is exact-match only. Anchors are Targets (F) and Source (R). `FieldFind` is the searched field, `FieldSearch` the lookup's find value. Several finds in one text are one pass from left to right. |

## Parse / Transform

| Alteryx tool | Becomes | Differences |
|---|---|---|
| Text To Columns | python `rt.text_to_columns` | The delimiter string is a set of characters. Columns are named `<field>1..n`, and the last column keeps the rest. The component reads a multi-character delimiter as a regex and names columns from 0. An empty root name gives `1`, `2`, `3`. Extra values: Last leaves them in the last column, Error stops the run, otherwise they are dropped. |
| RegEx | python `rt.regex_tool` (parse / replace / match / tokenize) | Case-insensitive unless unchecked. The match is full-string. Boost's `\u`, `\l`, `\U`, `\L` classes are translated. |
| DateTime | python `rt.datetime_tool` | Alteryx `%` format codes translated. English only (other languages are a stub). When reading, `Mon.` also takes a month without the full stop. |
| Summarize | `summarize` with `dropna_groups: false`, `sum_all_null: null` (0.10.234) when the group-by fields come first and every action has an aggregation and numeric type; python `rt.summarize` otherwise (Concatenate, Count Distinct, spatial actions, unsaved types) | Alteryx keeps a Null group and sorts by key. Concat start/separator/end. Count vs Count Non Null. Sum of only Nulls is Null. Spatial Combine / Convex Hull / Bounding Rectangle with shapely. |
| Cross Tab | python `rt.crosstab` | Headers that differ only by case merge, and special characters become `_`. Missing cells are Null (UNCONFIRMED). `cross_tab` 0.10.232 can do all of that and concatenate, but drops Null group keys and orders new columns by code point, not dictionary order. |
| Transpose | python `rt.transpose` (row-major Name/Value) | `transpose` is a matrix `.T`, and `unpivot` comes out column-major. A field that is listed but unticked stays out although `*Unknown` is ticked; a data field missing upstream is skipped. |
| Running Total | python `rt.running_total` | Null counts as 0. The component outputs NaN on Null rows. |

## Developer and macros

| Alteryx tool | Becomes | Differences |
|---|---|---|
| Python tool (Jupyter) | python `rt.run_python_tool` with an `ayx.Alteryx` shim | `Alteryx.read("#1")` / `Alteryx.write(df, n)`. Installs (`Package.installPackages`) are a TODO for the project's dependencies. |
| R tool | `r_script` (component) with `read.Alteryx` / `write.Alteryx` shims | Needs R and Rscript on the run host. |
| Run Command | python `rt.run_command` | **Arguments are never copied** (a public example carried literal credentials). They are read from `ALTERYX_RUNCMD_<id>_ARGS`. The registry `shell_command_asset` does not hand DataFrames in or out. |
| Block Until Done, Cache Dataset | passthrough | |
| Detour / Detour End | python (the branch chosen at conversion from the saved setting, TODO) | |
| Test, Message | python: the record passes through, and the message or test condition is logged or raised | |
| Standard macro (.yxmc found next to the workflow, in the package or in `--macro-dir`) | spliced inline (its tools are converted in place, with Macro Input/Output wired) | Questions and Actions are not applied (warning). Nesting is limited to 6 levels. |
| Batch / iterative macro | python: the macro body is written as a module of plain functions (`macro_<id>_<name>.py`, registry components as equivalent pandas code) run by `rt.run_batch_macro` / `rt.run_iterative_macro` | Batch: once per control record, control fields fill the control parameters through their Update Value actions (whole value or substring) or a Dynamic `{{INPUT}}` action, outputs unioned. Iterative: the Iteration output feeds the next run until empty, `[Engine.IterationNumber]` counts from 0, the limit behaviour is applied. Group-by mappings and other action types are stubs. |
| Analytic app interface tools (Check Box, Drop Down, ...) and Action | dropped, with a workflow warning | An expression that reads a question by name reads `rt.app_value(name, saved default, ALTERYX_APP_<NAME>)`: the env var when set, else the default saved with the app. A TODO only when no default was saved. Action tools are not applied (warning). |
| Standard macro interface actions | applied to the spliced tools from the values the call saved | An Action's ToolId names the Action tool; its question is the tool wired into it. Update Value (whole value or Replace a substring) and a formula action reading `[Destination]`, `[#1]` or one question are applied at conversion; an action on a deleted tool is skipped (reported); anything else leaves the macro a stub. |
| CReW Ensure Fields (macro) | python `rt.ensure_fields` | Missing fields added as Null with the configured type. |
| Reporting: Table, Text, Layout, Report Header, Image, Render | python (`runtime_report.py`): HTML snippet columns named as Alteryx names them, Render writes one HTML document | Conditional styles, pivot tables, batch render and non-HTML outputs (PDF / XLSX: HTML is written beside them, TODO) are not reproduced. |
| Interactive Chart, Report Chart | python `rt.plotly_chart` / `rt.report_chart` | plotly when installed, else a matplotlib PNG. Combination charts are stubs; styling is approximate. |
| Email | python `rt.send_email` | Sends nothing unless `ALTERYX_EMAIL_ENABLED=1`. Server, credentials and literal addresses come from env vars; nothing is copied. |
| Basic Data Profile, Field Info | python `rt.basic_data_profile` / `rt.field_info` | Long FieldName / Name / Value rows; histogram and margin-of-error rows are not produced (TODO). |
| Spatial: Create Points, Spatial Info, Spatial Match, Spatial Process, Trade Area, Find Nearest | python (`runtime_spatial.py`, shapely + pyproj) | Spatial objects are GeoJSON text; areas and distances are geodesic. Multiple radii, drive time, eliminate overlap and non-intersection processes are stubs. ST_Area, ST_Length, ST_Distance and ST_Centroid are translated in expressions. |
| Spatial: Distance, Buffer, Poly-Build, Poly-Split, Map Input | python (`runtime_spatial.py`) | Output names are the ones downstream tools in public workflows read: `DistanceMiles`, `DirectionDegrees`, `<field>_Buffer`, `<field>_Built`, `Split_<field>`. Drive time (it needs a routing service), the compass direction and splitting to detailed regions are stubs. |
| XML Parse | python `rt.xml_parse` | The root or a named element; child values and outer XML. A repeated child is numbered from `_2`. |
| Directory, Blob Input, SdPrint (Server engine plugin) | python `rt.directory_list`, `rt.blob_input`, `rt.sd_print` | Directory columns from saved MetaInfo (8.3 names where Windows gives them); Blob Input reads bytes; SdPrint decodes BSON as extended JSON (TODO). |

## In-Database

The whole In-DB chain is compiled into one SQL query per Data Stream Out (or Browse In-DB) and read with `dataframe_from_sql`. The intermediate tools are `inlined`, and the SQL each one contributed is in the report.

| Alteryx tool | SQL | Differences |
|---|---|---|
| Connect In-DB | the saved query (or `SELECT * FROM table`) | The connection alias becomes `ALTERYX_CONN_<alias>`. |
| Filter In-DB | `WHERE` / `WHERE NOT (...)` | False excludes rows where the condition is NULL (SQL three-valued logic). |
| Formula In-DB | expressions copied as written (already SQL) | |
| Select In-DB, Summarize In-DB, Union In-DB, Join In-DB | `SELECT` list, `GROUP BY`, `UNION ALL`, `JOIN` | Join emits `l.*, r.*`, so same-name columns clash (TODO). `UNION ALL` matches by position. ANSI double-quoted identifiers. |
| Data Stream Out | `dataframe_from_sql` | The 'Sort records' option is a TODO. |
| Data Stream In, Write Data In-DB, others | stub | `WarehousePipelineComponent` could write In-DB results to a table, but it always writes an output table, which Data Stream Out does not, so it is not used for reads. |

The prior project matched In-DB tools as `AlteryxConnectorsGui.InDb*`. Every In-DB workflow in the test corpus uses `LockInGui.LockIn*`.

## Not converted (unsupported -> stub asset that names the plugin)

The tools below fail with `ALTERYX-CAVEAT: no converter for plugin ...`. Tools after them are still converted against the stub asset.
- Report Map (CloudMade base map).
- Predictive and Intelligence Suite models.
- Connectors without a registry reader.

Counts are in the generated `MIGRATION.md` for each corpus.
