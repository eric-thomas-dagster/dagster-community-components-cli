# Alteryx tool -> Dagster mapping

What each Alteryx tool becomes, checked against dagster-community-components **0.10.231**.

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
| Text Input | `inline_dataframe` (component) | Types from the saved field types (`Int*` -> Int64, numbers -> float64, Bool -> boolean). Dates stay text in Alteryx's `yyyy-mm-dd` form (alteryx_rt compares and formats them as dates). |
| Input Data, CSV | `dataframe_from_csv` | The reader returns an **empty frame** on a missing file, and "" becomes Null (Alteryx keeps empty strings). Alteryx's 254-character field-length truncation is not applied. |
| Input Data, Excel | `dataframe_from_excel` | The sheet comes from the `|||Sheet$` suffix. Named ranges and SQL against Excel are a TODO. |
| Input Data, yxdb | `dataframe_from_yxdb` | Needs `import-yxdb` (added to the generated pyproject). |
| Input Data, ODBC / OLE DB / alias (`aka:`) / native drivers | `dataframe_from_sql` with `ALTERYX_CONN_<name>` | The connection string is never copied, and passwords are redacted from every file. The query is kept as written in the source dialect. |
| Input Data, shapefile / other formats | stub | Spatial formats are not read. |
| Output Data, CSV / Excel / Parquet | `dataframe_to_csv` / `dataframe_to_excel` / `dataframe_to_parquet` | pandas formatting (floats, bools). Excel "append/overwrite sheet" options: the component overwrites the file (TODO). |
| Output Data, yxdb | `dataframe_to_parquet` (`.yxdb` -> `.parquet`) | No registry component writes yxdb, so readers of the file must move (TODO). |
| Output Data, database | `dataframe_to_table` | The saved Output Option maps to `if_exists` (overwrite/drop -> replace, append, create -> fail) or `operation` (update/upsert, `key_columns: auto`, TODO). 'Delete Data & Append' appends without deleting (TODO). |
| Dynamic Input (ReadList, path) | python `rt.dynamic_input_list` | Reads each listed file and unions them by name. Other modes are stubs. |
| Browse, Browse In-DB | dropped / see In-DB | Dagster shows row counts in materialization metadata. |
| Download (GET, string output, no field-built headers or payload) | `per_row_http_fetcher` + `select_columns` (component-with-todo) | One request per row (max_workers 1), body named `DownloadData`. No `DownloadHeaders`. A failed request gives an empty body. Credential headers and payload modes are stubs. |
| MongoDB Input | `mongodb_reader` (component-with-todo) | Connection string from `ALTERYX_MONGO_<server>`. Manual-mode elements become a projection, and their types are not applied. Nested documents are not flattened the way Alteryx's Depth setting does. |
| JSON Parse | python `rt.json_parse` | One row per leaf, `JSON_Name` as a dotted path with 0-based array indices. `json_path_extractor` extracts named paths, not Alteryx's long format. |

## Preparation

| Alteryx tool | Becomes | Differences |
|---|---|---|
| Select | `select_columns` when no type changes. python `rt.apply_select` when a field changes type or size. | `*Unknown` handled. Fields listed but missing upstream are skipped, as Alteryx does. |
| Filter (Basic or Custom) | `filter` per used anchor. The False anchor is a second `filter` with `negate: true`. | The condition runs through alteryx_rt: case-insensitive `=`, Null logic, and AND/OR evaluated left to right at equal precedence. A Null condition sends the row to False. An error fails the run (the component alone would pass rows through or write NaN). |
| Formula | `formula` (expressions in order) | Each expression goes through `rt.formula` and is converted to the field's Alteryx type and size (e.g. V_String size truncation, Int overflow -> Null). An error fails the run instead of setting the column to NaN. |
| Multi-Row Formula | python `rt.multi_row` | A row loop per group, in input order. `[Row-1:X]` reads values computed so far. "0 or Empty" / "Null" / "Nearest" handled. The registry `multi_row_formula` has no expressions, and its grouped rolling returns NaN. |
| Multi-Field Formula | python `rt.multi_field` | `[_CurrentField_]` and `[_CurrentFieldName_]`, copy-output prefix/suffix, and the output type. |
| Sample (First/Last/Skip/1-in-N, no groups) | `sample` | Grouped samples are python (`sample` has no group_by). |
| Sort | `sort` when every key is a number or date (stable path forced with `na_position_per_column`). python `rt.sort` otherwise. | Alteryx dictionary order (case-blind, digits as numbers) is in alteryx_rt only. The component sorts by code point and is unstable for single-column sorts. |
| Unique | `unique_dedup` (U and/or D anchors) | Output keeps input order. Alteryx's original engine sorts by the unique fields (AMP does not guarantee order). |
| Record ID | python `rt.record_id` | The component appends the column last and has no zero-padded text IDs. |
| Auto Field | python `rt.autofield` | Integer-looking text becomes Int64, other numbers float64. Alteryx's smallest-size choice is not modelled. |
| Data Cleansing (tool or the stock Cleanse macro) | python `rt.data_cleansing` | Nulls replaced and trimmed by default, as documented. The component cannot remove tabs, line breaks or duplicate whitespace. |
| Generate Rows | python `rt.generate_rows` | An init/cond/loop expression that leaves the row unchanged fails instead of looping forever. |
| Tile | python `rt.tile` | Equal records / equal sum / smart / manual / unique value. |
| Dynamic Select | `select_columns` (by type, chosen at conversion from the saved types, TODO). python `rt.dynamic_select_formula` (by formula, decided at run time over one row per field). | When types were not saved, `[Type]` is inferred from pandas dtypes. |
| Dynamic Rename | python `rt.dynamic_rename` / `rt.dynamic_rename_formula` | First row, prefix/suffix, right-input rows/metadata, and formula modes. Null first-row headers are not named `Field_<n>`. |
| Select Records (stock macro) | python `rt.select_records` | `1`, `3-4` and `9+` ranges. |
| Count Records (stock macro) | `count_records` (`count_column: Count`) | |

## Join

| Alteryx tool | Becomes | Differences |
|---|---|---|
| Join | python multi-asset `rt.join`, one output per used anchor (J/L/R) | Right fields that clash become `Right_<name>` (keys included), the `Left_`/`Right_` select grid is applied, and J is sorted by key (original-engine sort-merge). `dataframe_join` collapses same-name keys, coerces key dtypes, falls back to a positional concat on missing keys and has one output (audit). Null keys: UNCONFIRMED whether Alteryx matches them. alteryx_rt does not. |
| Join by record position | python `rt.join` with by_position | |
| Join Multiple (keys, or by record position) | python `rt.join_multiple` / `rt.join_multiple_by_position` | Full outer by default. Clashing names become `Input_#n_<name>` (UNCONFIRMED naming). No registry component joins N inputs this way. |
| Union | `dataframe_union` (10 or fewer inputs, by name or position, connection order or the saved output order). python `rt.union` for 11 or more, or for manual mode. | The component orders 11 or more inputs by sorted input names. Missing fields become Null (integers become float). |
| Append Fields | `cross_join` when the select grid is trivial and the saved field lists do not overlap. python `rt.append_fields` otherwise. | `append_fields` keeps only the first source row. `cross_join` suffixes clashes `_left`/`_right`, where Alteryx prefixes `Source_`. Error/Warn above 16 source rows is python. |
| Find Replace | python `rt.find_replace` | Find any part, beginning or whole field, case and whole-word options, and replace or append. `find_replace` is exact-match only. Anchors are Targets (F) and Source (R). `FieldFind` is the searched field, `FieldSearch` the lookup's find value. |

## Parse / Transform

| Alteryx tool | Becomes | Differences |
|---|---|---|
| Text To Columns | python `rt.text_to_columns` | The delimiter string is a set of characters. Columns are named `<field>1..n`, and the last column keeps the rest. The component reads a multi-character delimiter as a regex and names columns from 0. |
| RegEx | python `rt.regex_tool` (parse / replace / match / tokenize) | Case-insensitive unless unchecked. The match is full-string. |
| DateTime | python `rt.datetime_tool` | Alteryx `%` format codes translated. English only (other languages are a stub). |
| Summarize | `summarize` with a TODO when every field is numeric with simple actions and there is a group-by. python `rt.summarize` otherwise. | Alteryx keeps a Null group and sorts by key. Concat start/separator/end. Count vs Count Non Null. Sum of only Nulls is Null. On pandas 3, the component adds numeric-looking text as strings. |
| Cross Tab | python `rt.crosstab` | Headers that differ only by case merge, and special characters become `_`. Missing cells are Null (UNCONFIRMED). The component fills 0. |
| Transpose | python `rt.transpose` (row-major Name/Value) | `transpose` is a matrix `.T`, and `unpivot` comes out column-major. |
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
| Batch / iterative macro | stub | Runs once per control-parameter group or iteration. Dagster partitions or a loop asset have to be designed by hand. |
| Analytic app interface tools (Check Box, Drop Down, ...) and Action | dropped, with a workflow warning | Every expression that reads a question by name gets a TODO and fails at run time until the value is supplied. |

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
- Spatial: Create Points, Spatial Match, Spatial Info, Buffer, Trade Area, Find Nearest.
- Reporting: Portfolio Composer, Report Header/Map, charts. `pdf_report` / `html_dashboard` exist, but layout objects do not translate.
- Predictive and Intelligence Suite models.
- Email.
- Directory.
- Blob tools.
- Connectors without a registry reader.

Counts are in the generated `MIGRATION.md` for each corpus.
