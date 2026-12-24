# Alteryx tool to Dagster mapping

What each Alteryx tool becomes, and the differences to declare. Component ids are from Eric's component library (`dagster-community-components` 0.10.280); a component's `defs.yaml` uses `type: dagster_community_components.<ClassName>`. Read the component's schema before writing YAML (`dagster-component schema <id> --format json`, or `dg list components --json` and the component's README): fields change between releases. Never invent a component or a field.

**The rule for components.** Use a component only when its behaviour matches Alteryx for that configuration (the "When" column). Otherwise write a `@dg.asset` in pandas using the helper module ([helpers.md](helpers.md)) and say why in the decision record. In particular, never hand an Alteryx expression to the `filter` or `formula` components: they evaluate pandas expressions (case-sensitive `==`, NaN propagation, errors swallowed into NaN), which is not Alteryx.

Class: **MECH** = mechanical; **JUDG** = needs a judgment call or the user's confirmation; **REDESIGN** = needs a design decision.

## Contents

- [In and out](#in-and-out)
- [Preparation](#preparation)
- [Join](#join)
- [Parse and transform](#parse-and-transform)
- [Developer, reporting and macros](#developer-reporting-and-macros)
- [In-Database](#in-database)
- [Scheduling and the platform](#scheduling-and-the-platform)
- [Not convertible without a decision](#not-convertible-without-a-decision)

## In and out

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Text Input | `inline_dataframe` (`asset_name`, `columns`, `rows`, `dtypes`) | Types from the saved `Fields/Field@type`: `Int*`/`Byte` to `Int64`, `Double`/`Float`/`FixedDecimal` to `float64`, `Bool` to `boolean`, everything else text. Without saved types: a column of integers is Int64, numbers float64, and a column with a leading-zero value (`0990930`) stays text. An empty `<c />` is Null: write it as `null` in `rows`. Dates stay `yyyy-mm-dd` text | MECH |
| Input Data, CSV | `dataframe_from_csv` (`file_path`, `delimiter`, `dtype`, `has_header`, `keep_default_na`, `on_missing_file`, `nrows`, `read_mode`) | Set `on_missing_file: fail` (Alteryx errors on a missing file; the default returns an empty frame). Read every saved field as text (`dtype: {<field>: str}`), as Alteryx does, and `keep_default_na: false` so `""` stays `""` (pandas would make it Null). No header row: `has_header: false` (fields `Field_1..n`). Delimiter `\0`: `read_mode: lines`. Record Limit: `nrows`. Alteryx truncates text to the field length (commonly 254); the reader does not: declare it. A wildcard path unions the files | MECH |
| Input Data, Excel | `dataframe_from_excel` (`file_path`, `sheet_name`, `header_row`, `nrows`) | Sheet from the `\|\|\|Sheet1$` suffix. pandas infers cell types; dates and mixed columns can differ. Named ranges or a SQL query against Excel: hand-written | MECH |
| Input Data, yxdb | `dataframe_from_yxdb` (`file_path`, `if_missing`) | Needs the `import-yxdb` package in the project | MECH |
| Input Data, database (ODBC, OLE DB, `aka:` alias, native drivers) | `dataframe_from_sql` (`query`, `database_url_env_var`) | The query is kept as written, in the source dialect. The connection becomes one SQLAlchemy URL in an environment variable named from the DSN / server / database / alias (`ALTERYX_CONN_<NAME>`), never copied | JUDG |
| Input Data, shapefile and other spatial | hand-written asset (`pyshp` / `geopandas`), geometry as GeoJSON text | REDESIGN |
| "Output File Name as Field" | `dataframe_from_csv` `add_filename_column: true` (`filename_column_name`, `file_name_format`) | Check the field name and the path form Alteryx saved | MECH |
| Output Data, CSV | `dataframe_to_csv` (`upstream_asset_key`, `file_path`, `delimiter`, `header`, `line_terminator`, `columns`) | pandas formats floats and bools its own way; compare files as rows, not bytes | MECH |
| Output Data, Excel | `dataframe_to_excel` (`upstream_asset_key`, `file_path`, `sheet_name`, `if_sheet_exists`) | Alteryx's append-to-sheet and overwrite-range options: check `if_sheet_exists`; otherwise declare | JUDG |
| Output Data, yxdb | `dataframe_to_parquet` (`upstream_asset_key`, `file_path`) | No public yxdb writer: write Parquet and switch every reader of that file; readers outside Dagster must change (declare) | JUDG |
| Output Data, database | `dataframe_to_table` (`upstream_asset_key`, `table`, `schema`, `if_exists`, `operation`, `key_columns`, `database_url_env_var`) | Create New Table: `if_exists: fail`; Append Existing: `append`; Overwrite Table (Drop): `replace`; Update / Update-Insert: `operation` with `key_columns` (read the schema for the allowed values). "Delete Data and Append" has no direct field: hand-written, or declare | JUDG |
| Output Data, one file per field value ("Take File/Table Name From Field") | `dataframe_to_csv` / `dataframe_to_excel` / `dataframe_to_parquet` `file_name_from_field`, `file_name_mode`, `keep_file_name_field` | Prefix / suffix modes add no separator: check | JUDG |
| Dynamic Input, read a list of files | `dataframe_from_file_list` (`upstream_asset_key`, `path_column`, `format`, `read_mode: union`) | Unions by name. "Modify SQL Query" per row: hand-written loop over the control rows | JUDG |
| Browse | nothing (drop) | Row counts and a preview go in materialization metadata (`dagster/row_count`, a markdown preview) | MECH |
| Download (plain GET of a URL column, nothing reads `DownloadHeaders`) | `per_row_http_fetcher` (`upstream_asset_key`, `url_column`, `method`, `headers`, `auth_type`, `*_env_var`) then `select_columns` | One request per row; names of the output columns differ (`response...` prefix): rename them to `DownloadData` / `DownloadHeaders` with `select_columns` when downstream reads them. Credentials and secret headers only from environment variables | JUDG |
| Download (POST, payload from fields, headers read downstream, files) | hand-written asset with `requests` | JUDG |
| MongoDB Input | `mongodb_reader`, then flatten nested documents to dotted names in pandas | Connection string from an environment variable | JUDG |
| JSON Parse | hand-written: one row per leaf, `JSON_Name` as a dotted path with 0-based array positions, `JSON_ValueString` | JUDG |

## Preparation

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Select | `select_columns` (`upstream_asset_key`, `columns`, `rename`, `drop_columns`, `reorder`) | When no field changes type or size and the output is fixed by the grid (`*Unknown` unchecked, or the order unchanged). A type or size change, or a reordered grid with `*Unknown` checked: hand-written with `ax.to_type` per changed field | MECH |
| Filter (Basic or Custom) | hand-written: `ax.split_filter(df, cond)`; a `@dg.multi_asset` with outputs `<name>_true` / `<name>_false` when both anchors are read | Case-insensitive `=`, Alteryx Null logic, AND/OR left to right, a Null condition goes to False (UNCONFIRMED), an error fails the asset. Basic mode: build the expression from `Simple/Field`, `Operator`, `Operand` (numbers unquoted when the field is numeric) | MECH |
| Formula | hand-written: `ax.apply_formula(df, [(field, type, size, lambda r: ...), ...])` | Expressions in order; each result converted to the field's saved type and size; an error fails the asset | MECH |
| Multi-Row Formula | hand-written row loop per group (input order) | `[Row-1:X]` reads the values already computed for the field being updated; rows outside the group are "0 or Empty" (0 / ""), Null or nearest, per `OtherRows`. The library's `multi_row_formula` takes no expressions: do not use it | JUDG |
| Multi-Field Formula | hand-written loop over the selected fields (`[_CurrentField_]`, `[_CurrentFieldName_]`) | Copy-output prefix / suffix and output type as saved | MECH |
| Sample (First, Last, Skip, 1 of every N; no groups) | `sample` (`method: head`, `tail`, `skip_head`, `every_nth`; `sample_size`) | `every_nth` keeps rows 1, N+1, ...: check against the tool. With Group By, or 1-in-N chance and N%: hand-written (random draws differ from Alteryx's: declare) | MECH |
| Sort | `sort` (`by`, `ascending_per_column`, `stable: true`, `na_position: first`, `dictionary_order`, `dictionary_order_style: by_character`) | Number and date keys: `stable: true`, `na_position: first`. Text keys with dictionary order (`SortInfo@locale` not `"0"`): `dictionary_order: true`, `dictionary_order_style: by_character` (punctuation, digit runs as numbers, lower case first). Code-point order: `dictionary_order: false`. Key types not saved, or mixed: hand-written | MECH |
| Unique | `unique_dedup` (`subset`, `keep: first`; `output_mode: unique` for U, `duplicates` for D) | Output keeps input order; Alteryx's original Engine sorts by the unique fields: sort first, or declare. Case sensitivity UNCONFIRMED | MECH |
| Record ID | hand-written (`range(start, start + len(df))`, inserted first or last, zero-padded text when the type is String, restarting per group) | JUDG |
| Auto Field | hand-written: integer-looking text to Int64, other numbers to float64; Alteryx's smallest-size choice is not modelled (declare) | JUDG |
| Data Cleansing (tool or the stock Cleanse macro) | hand-written per the options saved | Replace Nulls and trim are on by default; string options touch string fields only | MECH |
| Generate Rows | hand-written loop (init, condition, loop) | A loop that leaves the value unchanged must fail, not loop forever | MECH |
| Tile | hand-written per method | Output field names: check MetaInfo | JUDG |
| Dynamic Select, Dynamic Rename | hand-written | Types decided from MetaInfo when saved; Null first-row headers become `Field_<n>` | JUDG |
| Select Records (stock macro) | hand-written: ranges `1`, `3-4`, `9+` (1-based) | MECH |
| Count Records (stock macro) | `count_records` (`count_column: Count`) | Gives 0 rows counted for empty input, as Alteryx | MECH |
| Date Filter (deprecated) | hand-written filter on the saved range (inclusive; a quarter is 3 months) | MECH |

## Join

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Join | hand-written `@dg.multi_asset` with one output per used anchor (`<name>_join`, `<name>_left`, `<name>_right`) | Clashing right fields become `Right_<name>` (keys included), then the select grid applies; J sorted by the keys (original Engine), L and R in input order; Null keys match each other and keys compare case-sensitively (both UNCONFIRMED: declare). `dataframe_join` collapses same-name keys, coerces key types and has one output: do not use it for an Alteryx Join. Pattern in [examples.md](examples.md) | JUDG |
| Join by record position | hand-written: pair rows by position; extra rows to L / R | MECH |
| Join Multiple | hand-written: full outer by default (inner with "Only Output Records that Join from All Inputs"); clashing names of inputs 2..n become `Input_#<n>_<name>` | JUDG |
| Union | `dataframe_union` (`upstream_asset_keys` in connection order, `mode: by_name` or `by_position`) | When the inputs are in connection-name order (`#1`, `#2`, ...) or a saved output order, and the mode is by name or by position. Manual mode, or "Output Common Subset": hand-written. Missing fields become Null (integers turn float) | MECH |
| Append Fields | `cross_join` (`upstream_asset_key` = Targets, `upstream_right_key` = Source) | Only when the select grid is trivial and no field names clash (`cross_join` suffixes clashes; Alteryx's grid decides). Warn / Error above 16 Source rows: hand-written check | MECH |
| Find Replace | hand-written (find mode, case, whole word, replace or append) | The library's `find_replace` matches whole values only | JUDG |

## Parse and transform

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Summarize | `summarize` (`group_by`, `aggregations`, `dropna_groups: false`, `sum_all_null: "null"`, `group_by_rename`) | When the Group By fields come first and every action is a plain aggregation on a numeric field (Sum `sum`, Count `size`, Count Non Null `count`, Min `min`, Max `max`, Avg `mean`, First `first`, Last `last`, Median `median`); output names from the saved `rename`, in the named form `aggregations: {total_revenue: {col: revenue, agg: sum}}`. `dropna_groups: false` keeps the Null group; `sum_all_null: "null"` makes a Sum of only Nulls Null. Concatenate, Count Distinct, Mode, "Ignore 0's", spatial and finance actions, or no Group By with possibly empty input (Alteryx emits no row): hand-written | MECH |
| Cross Tab | hand-written: headers merged case-insensitively, special characters to `_`, new columns in dictionary order, missing cells Null, method prefixes | The library's `cross_tab` drops Null group keys and orders columns by code point | JUDG |
| Transpose | hand-written: key fields, then `Name` / `Value`, row by row | `transpose` is a matrix `.T` and `unpivot` comes out column by column | MECH |
| Running Total | hand-written cumulative sum per group, `RunTot_<field>` | Null handling UNCONFIRMED (count it as 0 and declare); the library's `running_total` gives NaN on Null rows | MECH |
| Text To Columns | hand-written: each delimiter character splits; columns `<root>1..n`; the last column keeps the rest; or split to rows | The library's `text_to_columns` reads a multi-character delimiter as a regex and numbers from 0 | MECH |
| RegEx | hand-written (parse, replace, match, tokenize), case-insensitive unless unchecked; translate Boost-only syntax (semantics.md) | MECH |
| DateTime tool | hand-written with `ax.datetimeparse` / `ax.datetimeformat` (pattern-style formats translated to `%` codes) | English only | MECH |

## Developer, reporting and macros

| Alteryx tool | Dagster | When / differences | Class |
|---|---|---|---|
| Python tool (Jupyter) | hand-written asset that runs the notebook's code with `Alteryx.read("#1")` returning the upstream DataFrame and `Alteryx.write(df, n)` setting output n (a small shim class in the asset) | Packages it installs (`Package.installPackages`) go in the project's dependencies; a `@dg.multi_asset` when several outputs are read | JUDG |
| R tool | `r_script` (`upstream_asset_key`, `script`, `r_packages`) | Its script gets `df` and must assign `out_df`: replace `read.Alteryx("#1", ...)` with `df` and `write.Alteryx(x, 1)` with `out_df <- x`. Needs R on the run host. Several inputs or outputs: hand-written with Pipes | JUDG |
| Run Command | hand-written asset with `subprocess.run([...], check=True, encoding="utf-8")` | **Arguments are never copied** (they may hold credentials): read them from an environment variable (`ALTERYX_RUNCMD_<id>_ARGS`) or rebuild them with the user. The working directory was the workflow's folder | JUDG |
| Block Until Done, Cache Dataset | nothing (pass-through) | MECH |
| Detour / Detour End | the saved branch (`DetourRight`) is the one that runs; the other branch's tools receive no records: drop them. An app question that flips it becomes a `dg.Config` flag and both branches stay | JUDG |
| Test, Message | folded into the asset: log the message (`context.log`), raise on an error-level message or a failed test | MECH |
| Email | hand-written with the `smtp_resource` resource (`send_email`); sends only when an environment flag is set, so tests never mail anyone | JUDG |
| Reporting (Table, Text, Layout, Render, Report Header, Image) and charts | REDESIGN: a report asset (HTML / PDF written by hand, or a library component such as `html_dashboard` after reading its schema); Alteryx's layout is not reproduced | REDESIGN |
| Basic Data Profile, Field Info | hand-written profile; or materialization metadata | JUDG |
| Standard macro | inline its tools in the calling workflow's rewrite (after applying the call's question answers to them), one header line per macro tool as `<macro tool id>@<call id>` | Nesting: inline recursively; say how deep | JUDG |
| Batch macro | a plain function holding the macro's body, called once per control record inside the calling asset; control fields fill the control parameters (Update Value of a setting or a substring); outputs unioned | Group-by mappings and other action types: REDESIGN | REDESIGN |
| Iterative macro | a loop inside the calling asset: the Iteration output feeds the next run until empty or the iteration limit; `[Engine.IterationNumber]` counts from 0 | REDESIGN |
| Analytic app questions | `dg.Config` on the asset with the saved defaults; an expression reading a question reads the config | JUDG |
| CReW macros (Ensure Fields, ...) | hand-written per the macro's documented behaviour | JUDG |

## In-Database

The whole In-DB chain runs in the database. Compile it into one SQL query per Data Stream Out (or Browse In-DB) and read it with `dataframe_from_sql`; the intermediate tools are `merged into` that asset.

| Alteryx tool | SQL | Differences |
|---|---|---|
| Connect In-DB | the saved query, or `SELECT * FROM <table>` | The connection alias becomes the URL environment variable |
| Filter In-DB | `WHERE ...` (True) / `WHERE NOT (...)` (False) | False excludes rows where the condition is NULL |
| Formula In-DB | the expressions copied as written (they are already SQL) | |
| Select / Summarize / Union / Join In-DB | `SELECT` list, `GROUP BY`, `UNION ALL`, `JOIN` | `UNION ALL` matches by position; a join of same-name columns needs explicit aliases |
| Data Stream Out | `dataframe_from_sql` | "Sort records before streaming out": add the `ORDER BY` |
| Data Stream In, Write Data In-DB | hand-written with a SQL resource (`sql_url_resource` `execute`), or `dataframe_to_table` for a plain write | Temporary tables become a CTE or a staging table |

## Scheduling and the platform

| Alteryx | Dagster | Notes |
|---|---|---|
| Alteryx Server / Gallery schedule (not in the workflow file) | `dg.ScheduleDefinition(job=..., cron_schedule=..., execution_timezone=..., default_status=STOPPED)` | Ask for the schedule; without one, no schedule (the workflow ran by hand) |
| A workflow that reads a file another workflow writes | a dependency on the writing workflow's asset, plus an automation condition or one job over both | List every such file in the estate map (repo-migration.md) |
| Saved connections (`aka:` aliases, DSNs) | one resource or URL environment variable per connection, defined once | Names only in `.env.example` |
| Workflow constants `[User.X]` | `dg.Config` fields or environment variables | |
| `ALTERYX_DATA_DIR` | the one environment variable holding the data folder | Every file path is relative to it |

## Not convertible without a decision

These have no documented behaviour this skill can implement. Leave them as loud stubs (`raise NotImplementedError("ALTERYX-CAVEAT: <reason>")`) in their place in the graph, so the tools after them still have an upstream, and list them in the report with the decision needed: Predictive and Intelligence Suite tools (models), Optimization, Report Map, spatial processes beyond points, distances and areas (drive time, eliminate overlap), Table pivot mode, batch Render, connectors without a reader, non-English DateTime languages. A model the team can retrain in Python (scikit-learn, statsmodels, SciPy `milp` for Optimization) is a rewrite, not a translation: its results differ, and the report says so.
