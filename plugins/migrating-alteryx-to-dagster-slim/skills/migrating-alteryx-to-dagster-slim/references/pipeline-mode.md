# Pipeline mode: a workflow as one component

`pandas_pipeline` (`PandasPipelineComponent`) runs a list of named steps: read files, tables and typed-in rows, transform them with operations and DuckDB SQL, write files and tables. **Start here for every workflow.** Most workflows of In/Out, Preparation, Join, Parse and Transform tools need no Python: the expressions become SQL with the translations below, which give Alteryx's results for Null, case, Round and dates. Needs `dagster-community-components` **0.10.319** or later. `polars_pipeline` takes the same steps for large data, and `warehouse_pipeline` runs In-DB chains inside the database ([mapping.md](mapping.md#in-database)). Read the component's schema and README for the fields.

## Contents

- [When to use it](#when-to-use-it)
- [Expressions as SQL](#expressions-as-sql)
- [Tool to step](#tool-to-step)
- [Dictionary order](#dictionary-order)
- [Iterative macro as a loop](#iterative-macro-as-a-loop)
- [Every tool visible](#every-tool-visible)
- [Rules](#rules)
- [Python for one tool](#python-for-one-tool)
- [A worked example](#a-worked-example)

## When to use it

| The workflow | Use |
|---|---|
| In/Out, Preparation, Join, Parse, Transform tools, macros made of them | **One pipeline component**: one asset for the main result, plus one asset for each file and table written (`asset_key`) |
| One tool in it that no step covers (a Python tool, a function not in the table below, a pattern with lookahead) | The same component with `call_python` for **that tool only** ([helpers.md](helpers.md) has the functions to call) |
| Read a file or table and write it, no transform | One reader and one writer component ([mapping.md](mapping.md#in-and-out)) |
| An intermediate result that another workflow reads or a team tracks | Its own asset: a second pipeline component, read with `source: {kind: upstream, upstream_asset_key: <key>}` |
| Predictive, spatial, reporting, a tool with a matching component of its own (Tile, Download, MongoDB) | That component ([mapping.md](mapping.md)) as its own asset, with pipeline components before and after it |

The steps are not separate Dagster assets: say so in the header (`folded into`, with the step's id).

## Expressions as SQL

For `with_columns`, `filter` predicates and `op: sql`. `s`, `t` are text, `x`, `y` numbers. Each line was compared with the helper module over Null, empty, mixed-case, accented, negative and half-way values.

| Alteryx | DuckDB SQL |
|---|---|
| `s = t` / `s != t` | `lower(s) IS NOT DISTINCT FROM lower(t)` / `lower(s) IS DISTINCT FROM lower(t)` (case-blind, Null = Null) |
| `x = y` / `x != y` | `x IS NOT DISTINCT FROM y` / `x IS DISTINCT FROM y` |
| `x > y`, `x < y` | `COALESCE(x > y, FALSE)`; for text `lower()` on both sides |
| `x >= y`, `x <= y` | `COALESCE(x >= y, x IS NULL AND y IS NULL)` |
| `a AND b OR c` | One level, left to right in Alteryx: `((a AND b) OR c)`. Always write the brackets |
| `IF c THEN a ELSEIF d THEN b ELSE e ENDIF`, `IIF` | `CASE WHEN c THEN a WHEN d THEN b ELSE e END` |
| `s + t` | `COALESCE(s \|\| t, s, t)` (Null adds nothing) |
| `x / y` | `x / NULLIF(y, 0)` |
| `Round(x, m)` | `round(floor(round(x / m, 9) + 0.5) * m, 10)` (m is a multiple: `0.01` for two decimals) |
| `Mod(x, y)` | `trunc(x)::BIGINT % NULLIF(trunc(y)::BIGINT, 0)` |
| `IsNull(s)` / `IsEmpty(s)` | `s IS NULL` / `COALESCE(s, '') = ''` |
| `Contains(s, t)`, `StartsWith`, `EndsWith` | `COALESCE(contains(lower(s), lower(t)), FALSE)`, `starts_with`, `ends_with` |
| `Left(s, n)`, `Right(s, n)`, `Substring(s, i, n)` | `left(s, n)`, `right(s, n)`, `substr(s, i + 1, n)` |
| `PadLeft(s, n, "0")` | `CASE WHEN length(s) >= n THEN s ELSE lpad(s, n, '0') END` |
| `Trim(s)`, `Uppercase`, `Lowercase`, `Length`, `Replace(s, a, b)` | `trim(s, E' \t\r\n')`, `upper`, `lower`, `length`, `replace(s, a, b)` |
| `ToNumber(s)`, and text to a number in a Select | `COALESCE(TRY_CAST(regexp_replace(regexp_extract(trim(s, E' \t\r\n'), '^[+-]?([0-9]+([ ,''][0-9]+)*)?([.][0-9]*)?'), '[ ,'']', '', 'g') AS DOUBLE), 0)`: the leading number (`"12 kg"` is 12, `"1,234"` 1234, `"10%"` 10), else 0. Only plain numbers in the data: `COALESCE(TRY_CAST(s AS DOUBLE), 0)`. That a Select turns empty text into 0 is UNCONFIRMED |
| `ToString(x, 2)` | `printf('%.2f', x)` |
| number to `Int32` | `CAST(round(x) AS INTEGER)` (halves away from zero). When the column can hold Nulls, end with `{op: cast, mapping: {Qty: int}}`: without it a Null turns the column into floats and a file shows `3.0` |
| `DateTimeParse(s, "%m/%d/%Y")` | `strftime(TRY_STRPTIME(replace(trim(s), '-', '/'), ['%m/%d/%y', '%m/%d/%Y']), '%Y-%m-%d')`: a bad date is Null, `/` and `-` are the same, `%Y` also takes two digits (60 to 68 become 2060 to 2068 here, 1960 to 1968 in Alteryx) |
| text to `Date` in a Select | `CASE WHEN regexp_matches(s, '^ *[0-9]{4}-[0-9]{2}-[0-9]{2}') THEN strftime(TRY_CAST(left(trim(s), 10) AS DATE), '%Y-%m-%d') END` (anything else is Null; a plain `TRY_CAST` takes more formats) |
| `DateTimeFormat(s, "%b %Y")` | `strftime(s::TIMESTAMP, '%b %Y')` |
| `DateTimeAdd(s, n, "months")` | `strftime(s::DATE + INTERVAL n MONTH, '%Y-%m-%d')`; `DAY` for days |
| `DateTimeDiff(s, t, "days")`, `"hours"` | `date_sub('day', t::TIMESTAMP, s::TIMESTAMP)`, `'hour'` |
| `DateTimeDiff(s, t, "months")` | For s on or after t: `date_diff('month', t::DATE, s::DATE) - CASE WHEN day(s::DATE) < day(t::DATE) THEN 1 ELSE 0 END`. For s before t, swap them and negate |
| `REGEX_Match(s, p)` | `COALESCE(regexp_full_match(s, 'p', 'is'), FALSE)` (whole text, case-blind) |
| `REGEX_Replace(s, p, "<$1>")` | `regexp_replace(s, 'p', '<\1>', 'gi')` |
| RegEx tool, Parse | `NULLIF(regexp_extract(s, 'p', 1, 'i'), '')` for each group, then the conversion above for a typed group |
| `[User.X]`, an app question | `@{pipeline().parameters.X}`, declared under `parameters:` with the saved default. A question can also reach a tool through an Action that replaces one of its settings (reading-workflows.md): put the parameter where that setting goes. Its minimum and maximum are not enforced: use `op: if` and `op: fail`, or declare it |

- `with_columns` evaluates all its expressions on the frame as it was: a formula that reads a column written above it goes in the next `with_columns`.
- DuckDB's `regexp_*` is RE2. Alteryx's `\u` and `\l` are `[A-Z]` and `[a-z]` there, and `[[:alpha:]]` works as written. A pattern with lookahead or a back-reference needs `call_python` with `ax.regex_replace` or `ax.regex_match`.
- A function that is not here and not in [helpers.md](helpers.md) is a loud stub, never a guess.
- Keep the Alteryx expression as a `#` comment beside its translation.
- YAML: a value that is only `'text'` loses its quotes. Write `"'text'::VARCHAR"`. Double the backslashes inside double quotes. A backslash such as `\s` makes Python warn about an escape sequence when the YAML is loaded: `[[:space:]]`, `[.]` and `[0-9]` avoid it.

## Tool to step

A data step is `{id, source, operations}`; `source: {kind: ref, ref: <id>}` starts from an earlier step, so one step per result that more than one tool reads.

| Alteryx tool | Step |
|---|---|
| Input Data, CSV | `source: {kind: file, path, format: csv, delimiter, read_as_text: true}`: every field is text, as in Alteryx, and `""` stays `""`. A wildcard path (`count_*.csv`) reads all matching files, matched by name (*Alteryx may skip a file whose fields differ: check*). Field Length cuts every value: when longer ones can occur, `op: sql` with `SELECT left(COLUMNS(*), 254) FROM self` (leave out the file name column, which has its own size). `@OutputFileName` other than `No`: `file_name_field: FileName`, with `file_name_format: name` or `full_path` |
| Input Data, database | `source: {kind: sql, resource_key, query}`, the query as written |
| Text Input | `source: {kind: inline, rows: [{Sku: "0071", Price: 0.25}]}`: quote text with leading zeros; an empty cell is `null`. More than about 20 rows: `{kind: inline, format: csv, read_as_text: true, null_value: "", text: \|` and the rows as CSV below it `}` (write that text with a script from the XML, not by hand), then a `CAST` for the numbers. A list with one column that has empty cells still needs `rows:`, because blank lines are skipped |
| Select | `rename`, then `with_columns` with a `CAST` for each type change, then `select` in the grid's order when `OrderChanged` is `True`, else only a `drop` of the fields that are off |
| Filter | T: `filter` with the condition. F: a second step with `NOT (condition)`; every translation above gives TRUE or FALSE, never Null, so the two add up. Wrap anything else in `COALESCE(..., FALSE)` |
| Formula | `with_columns`; one per level when formulas read each other |
| Join | J (sorted by the keys on the original engine, text in [dictionary order](#dictionary-order): add the sort): `op: join`, `how: inner`, `on_columns` (or `left_on` + `right_on`). L: the left step again with `how: anti`. R: the right step with `how: anti`. When both sides share a field that is not a key, `op: sql` with the columns listed (`r.Name AS Right_Name`). Keys that can be Null: `op: sql` with `IS NOT DISTINCT FROM` |
| Union | `op: union`, `other: {ref: <id>}`, `mode: by_name` or `by_position` |
| Append Fields, Find Replace | `op: join`, `how: cross`; for Find Replace of an entire field, or Append, `op: sql` with a join on the find rule. Several finds inside one text: `call_python`, one pass ([tool-recipes.md](tool-recipes.md#join-family-and-union)) |
| Sort | `op: sort`, `by`, `descending`, `nulls_last: false`. Good for numbers, real dates, and with `SortInfo@locale="0"`. Text with any other locale is in **dictionary order**, where digits count as numbers: dates kept as text (`2/9/2022` comes before `2/10/2022`), codes (`A2` before `A10`) and mixed case all differ from `op: sort`. Use [the sort key below](#dictionary-order). A Sort usually feeds something that reads the order (Multi-Row, First/Last, Concatenate, Sample, Running Total), so the wrong order gives wrong rows and not only another order |
| Unique | `surrogate_key` `_row`, then `window` `row_number` with `group_by` the fields and `order_by: [_row]`: 1 is U, the rest D. The original engine puts both out in the order of the unique fields: add a `sort` when a later tool or an output depends on it |
| Record ID | `op: surrogate_key`, `column: RecordID` (from 1) |
| Generate Rows | A counter with step 1: `op: sql` with `unnest(generate_series(<start>, <last>)) AS f`, where `<last>` is the last value for which the condition is true (`f < n` ends at `n - 1`); no row when the start already fails. Step 0.25 up to 9.5: `unnest(generate_series(0, 38)) * 0.25`. Days: `strftime(unnest(generate_series(s::DATE, e::DATE, INTERVAL 1 DAY)), '%Y-%m-%d')`. Any other loop: `call_python` with a small function that follows the rule in [tool-recipes.md](tool-recipes.md#row-and-field-tools) |
| Dynamic Rename | The new names are known from the workflow (a Text Input, a fixed formula or prefix): `rename`. First row, names from a file that changes: the `dynamic_rename` component or `call_python`. Names that go straight into a Transpose: a join on the field name does it without renaming |
| DateTime tool | `IsFrom` True (date to text): `strftime(f::TIMESTAMP, '<codes>')`. False (text to date): the `DateTimeParse` line above. Its formats `yyyy MM dd Mon Month hh mm ss` are `%Y %m %d %b %B %H %M %S` |
| Data Cleansing, Cleanse macro | `with_columns` on the chosen fields: `COALESCE(s, '')`, `COALESCE(x, 0)`, `trim(...)`; line breaks and duplicate spaces `trim(regexp_replace(s, '[[:space:]]+', ' ', 'g'))`. What each saved option means: [tool-recipes.md](tool-recipes.md#row-and-field-tools) |
| Multi-Field Formula | The same expression once per field in `with_columns` |
| Sample | `op: sql`: `SELECT * FROM self ORDER BY _row LIMIT n`, or a `row_number` per group |
| Summarize | `op: sql` with `GROUP BY`: Null stays a group, a Sum of only Nulls is Null. Count is `COUNT(*)`, Count Distinct is `COUNT(DISTINCT f) + CASE WHEN COUNT(*) > COUNT(f) THEN 1 ELSE 0 END` (Null counts as a value; Count Distinct Non Null is `COUNT(DISTINCT f)`), Concatenate is `string_agg(f, ',' ORDER BY _row)`, First and Last are `first(f ORDER BY _row)` and `last(f ORDER BY _row)` (Null included, as in Alteryx). With no Group By add `HAVING COUNT(*) > 0`: Alteryx gives no row for no input |
| Multi-Row Formula | A window over the input order. `[X] - [Row-1:X]`: `X - lag(X, 1, 0) OVER (PARTITION BY <group> ORDER BY _row)`; the third argument is what a missing row gives (0, `''` or `NULL`). A formula that adds to its own result (`[Row-1:Bal] + [X]`): `list_reduce(list(X) OVER (PARTITION BY <group> ORDER BY _row ROWS UNBOUNDED PRECEDING), lambda a, c: a + c)`. It adds row by row, and a Null makes every later value Null, both as in Alteryx. **Not `SUM(X) OVER`**: it adds in another order, so a balance that should be 0 can come out as `-0.00000000001` and change a `< 0` test. Groups of more than about 10,000 rows: `python_expressions: {Bal: "df.groupby('<group>', dropna=False)['X'].transform(lambda s: s.to_numpy().cumsum())"}` (Python built-ins are not available there). A fill-down (`IF IsEmpty([X]) THEN [Row-1:X] ELSE [X] ENDIF`): `COALESCE(last_value(NULLIF(X, '') IGNORE NULLS) OVER (ORDER BY _row ROWS UNBOUNDED PRECEDING), '')`; for `IsNull`, without the `NULLIF` and the `COALESCE`. A group counter (`IF <new group> THEN [Row-1:G] + 1 ELSE [Row-1:G] ENDIF`): `(sum(CASE WHEN <new group> THEN 1 ELSE 0 END) OVER (ORDER BY _row ROWS UNBOUNDED PRECEDING))::BIGINT`. Any other formula that reads its own previous result: `call_python` with `multi_row` |
| Running Total | The same `list_reduce`, with `COALESCE(X, 0)`. The new field is `RunTot_X`; a second Running Total of the same field further on gives `RunTot_X_2` |
| Cross Tab | `with_columns` to clean the header, `regexp_replace(COALESCE(h, 'Null'), '[^A-Za-z0-9_]', '_', 'g')`, then `op: sql`: `PIVOT self ON h USING SUM(v) GROUP BY k ORDER BY k`. The new columns come in code-point order; Alteryx uses [dictionary order](#dictionary-order) (`apr` before `Mar`, `a9` before `a10`): list them in a `select` when that matters and the headers are fixed (a `select` silently drops a new one). Headers that differ only by case are one column: `lower()` them if the data has both |
| Transpose | `op: unpivot`, `id_columns`, `value_columns`, `var_name: Name`, `value_name: Value`; when the row order matters (Alteryx goes record by record, fields in their order), number the rows straight after it, `{op: surrogate_key, column: _field}`, and sort by the record's `_row`, then `_field`. Never by `Name` |
| Text To Columns | To rows: `SELECT * REPLACE (unnest(COALESCE(string_split(f, '\|'), [NULL])) AS f), generate_subscripts(COALESCE(string_split(f, '\|'), [NULL]), 1) AS _part FROM self ORDER BY _row, _part` (the plain `unnest` loses rows whose field is Null). To N columns: `string_split(f, ',')[1]`, `[2]`, ... and `NULLIF(array_to_string(string_split(f, ',')[N:], ','), '')` for the last, which keeps the rest. Several delimiter characters: `string_split_regex(f, '[,;]')` |
| RegEx tool, Tokenize | To rows, one match per row: `unnest(regexp_extract_all(s, 'p', 0, 'i'))` with `generate_subscripts` for the order (group 1 when the pattern has a group); one character per row (`.`): `unnest(string_split(s, ''))`. To columns: `regexp_extract_all(s, 'p')[1]`, `[2]`, ... |
| Output Data, file | `op: write`, `kind: csv`, `path`, `line_ending: crlf`, `asset_key`. The folder must exist. One file per value ("Take File Name From Field"): `split_by: Site` with `{Site}` in the path (`MultiFileType` AppendSuffix `x{Site}.csv`, PrependPrefix `{Site}x.csv`, change the file name `{Site}.csv`; no separator is added), and `keep_split_columns` from the tool's "Keep Field in Output" |
| Output Data, table | `op: write`, `kind: table`, `resource_key`, `table`, `asset_key`, and: Append Existing nothing more; **Delete Data & Append** `mode: delete_and_append`; Overwrite Table (Drop) `if_exists: replace`; Update; Insert if New `mode: upsert_on_match` with `match: [<primary key>]`. It deletes the matching rows and inserts the new ones, so a column of the table that the data does not have is lost: read it first and join it in, or use `dataframe_to_table` with `operation: upsert` |
| Pre / Post SQL | `op: call_resource` on the connection, `method: execute`, before or after the write (`depends_on`) |
| Standard macro | Its tools as steps of this pipeline |
| Iterative macro | `op: until`: [Iterative macro as a loop](#iterative-macro-as-a-loop) |
| Batch macro | When each run only filters and calculates with the control values: a join with the control rows, ordered by them. Otherwise `op: foreach` over a `lookup` of the control rows |
| Dynamic Input (a list of files, a query per row) | `op: foreach` with `op: copy` |
| Test, Message with an error | `op: lookup` that counts, `op: if`, `op: fail` |
| Run Command that copies files | `object_store_copy_asset` upstream |
| Browse | Nothing |

## Dictionary order

The sort key for a text field `f`, as `op: sql`. It gives the order of `ax.dict_key` (compared on 400 random lists with digits, punctuation, accents and mixed case):

```yaml
- op: sql                                             # 8 Sort: Name ascending, locale 1033
  sql: |
    SELECT * FROM self ORDER BY
      list_transform(regexp_extract_all(Name, '[0-9]+|[^0-9]'), lambda p: CASE
        WHEN p ~ '[0-9]+' THEN '1' || lpad(p, 20, '0')
        WHEN lower(p) = upper(p) THEN '0' || p
        WHEN p = lower(p) THEN '2' || p || '0'
        ELSE '2' || lower(p) || '1' END) ASC NULLS FIRST,
      _row
```

One such key per text field, in the tool's order; number and date fields go in as they are. `_row` is the input order (a `surrogate_key` before it). Number the rows again after the sort when a later tool reads their order.

## Iterative macro as a loop

`op: until` with the macro's tools as its steps. A step inside it replaces a dataset from outside the loop when it names it with `as:`. Four parts:

```yaml
  variables:
    Iteration: {type: int, default: 0}                # [Engine.IterationNumber]
    RecordsLeft: {type: int, default: 1}              # rows that reached the iteration output
  steps:
    - id: levels                                      # 1. what goes into the first run
      source: {kind: file, path: "@{env('ALTERYX_DATA_DIR')}/top_parts.csv", format: csv, read_as_text: true}
      operations: [{op: with_columns, expressions: {Level: "0::BIGINT"}}]
    - id: parts
      source: {kind: file, path: "@{env('ALTERYX_DATA_DIR')}/parts.csv", format: csv, read_as_text: true}
    - id: collected                                   # 2. the other output, empty and with its column types
      source: {kind: ref, ref: levels}
      operations: [{op: sql, sql: "SELECT Part, Level FROM self LIMIT 0"}]
    - name: walk_down                                 # 7 (macro call): LimitBehavior Error, limit 100
      op: until
      condition: "@equals(variables('RecordsLeft'), 0)"
      max_iterations: 100
      fail_on_error: true
      steps:
        - id: add_run                                 # 3. add this run's records to the output
          as: collected
          source: {kind: ref, ref: collected}
          operations: [{op: union, other: {ref: levels}}]
        - id: next_run                                # 4. the iteration output becomes the next run's input
          as: levels
          source: {kind: ref, ref: levels}
          operations:
            - {op: sql, sql: "SELECT p.Part, l.Level + 1 AS Level FROM self l JOIN parts p ON p.Parent = l.Part ORDER BY p.Part"}
        - {name: count_left, op: set_variable, variable: RecordsLeft, value: "@activity('next_run').output.rowCount"}
        - {name: count_run, op: set_variable, variable: Iteration, value: "@add(variables('Iteration'), 1)"}
  primary_step: collected
```

- **Always `fail_on_error: true`.** Without it a run that fails is logged and the loop goes on.
- **The limit.** `Error`: `max_iterations: <limit>`, which fails the step. `Warn` or stop: end the loop in the condition, `"@or(equals(variables('RecordsLeft'), 0), greaterOrEquals(variables('Iteration'), <limit>))"`, and leave `max_iterations` above the limit, because it always fails the step.
- A step that reads a dataset another step replaces sees the version of that moment, so keep the macro's order: use the old one before you replace it.
- **A batch macro whose tools call an iterative macro**: carry the control value as a column and run one loop over all control records at once. That is right when the macro never compares records of different control values; the loop then ends when no control value has records left.

## Every tool visible

Someone who knows the workflow should find its tools again in Dagster:

- **Name each step after what the tool does**, in the words of the canvas (its annotation when it has one), and put the tool ids in a `#` comment. `label:` on an operation names the tool it comes from: `{op: filter, predicate: "...", label: "6 Filter: low stock"}`.
- **`step_previews: true`**: the asset's `pandas/step_previews` metadata shows, per step, the rows after every operation, the columns added and removed, and a few sample rows, much like clicking an anchor in Designer. The sample rows are stored in Dagster: set `step_preview_rows: 0` when the data is personal or confidential, and tell the user which you chose.
- **`step_execution: op_per_step`** when the user wants to retry or re-run from a single step: each step is its own op, and re-execution starts at the one that failed. It is slower, because the data is stored between steps. Leave it out unless they ask or a step calls something that often fails.
- **`step_execution: asset_per_step`** when the user wants to see the workflow in Dagster as it looks in Designer: every top-level step is an asset, `<asset_name>_steps/<step>`, linked to the steps it uses, with its own row count, preview and history, and one step can be materialized again from what the others stored. Then use more, smaller steps: one per tool that matters, named after it. It stores every step's data (in `warehouse_pipeline` a step's asset stands for its query, and no table is made). Select the whole flow with `+key:"<asset_name>"`, in the job too. Offer it; don't turn it on unasked.

## Rules

- **Row order.** Number the rows once after reading (`{op: surrogate_key, column: _row}`) when a later tool depends on order (Unique, Multi-Row, First / Last, Concatenate, Sample). Order by it in the SQL, and drop it before writing. SQL without `ORDER BY` promises no order.
- **Paths**: `"@{env('ALTERYX_DATA_DIR')}/out/orders.csv"`, read when the asset runs. Keep the folders under the workflow's data root: `C:\Alteryx\data\out\x.csv` is `out/x.csv` when the variable stands for `C:\Alteryx\data`.
- **Text longer than a column** fails the write on SQL Server. A Formula's result is cut to its saved size in Alteryx (`left(s, <size>)`); a column shorter than that needs a decision from the user. Never cut a key: two could become one.
- **Connections**: one `SQLUrlResourceComponent` per saved connection (`resource_key`, `connection_url_env_var: ALTERYX_CONN_<NAME>`).
- **Run settings**: `parameters: {MinAmount: {type: int, default: 10}}` becomes run config, `{"ops": {"<asset_name>": {"config": {"MinAmount": 40}}}}`.
- `asset_name` is the main result (`primary_step`); it must differ from the job's name and from every `asset_key`. Set `pipeline_name` to the workflow's name.
- Every value a write step can't store fails the run. Dates stay `yyyy-mm-dd` text, which SQL Server and SQLite take; on another database, test the write on a copy first.
- A write is one transaction per table. Alteryx commits every 10,000 rows: declare it.
- A step that fails stops the steps after it. Files written before it stay, as in Alteryx.

## Python for one tool

A function in the workflow's own module takes a step's rows as a pandas DataFrame and returns one; later steps read it like any other:

```yaml
    - {name: clean_names, op: call_python, function: "shop.defs.stock_report.python.job:drop_suffix", input: stock_lines, args: [Name]}
    - {id: names, source: {kind: ref, ref: clean_names}, operations: []}
```

```python
def drop_suffix(df, column):                              # 8 Formula: a pattern with lookahead, which SQL has not
    return df.assign(**{column: df[column].map(lambda s: ax.regex_replace(s, r"-(?=\d+$).*", ""))})
```

`inputs: {left: <step>, right: <step>}` passes several by name; give the other values as `kwargs: {column: Name}` then, because `args` are positional and would land on the first frame. Add one `fallback` line per `call_python` to the decision record, with the reason.

## A worked example

`stock_report.yxmd`: 1 Input Data `C:\Data\stock\count_*.csv` (`;`, File Name as Field), 2 Text Input (items), 3 Select (`Date` renamed, `Qty` to Int32), 4 Join on Sku, 5 Formula (`Value`, `Level`), 7 Multi-Row Formula (`Change`), 6 Filter `[Level] = "LOW"`, 8 Output Data (one file per Site), 9 Summarize, 10 Output Data (the Join's L), 11 Output Data to `SiteStock` (Delete Data & Append). Tested as written.

`defs/salesdw/defs.yaml`:

```yaml
type: dagster_community_components.SQLUrlResourceComponent
attributes: {resource_key: salesdw, connection_url_env_var: ALTERYX_CONN_SALESDW}
```

`defs/stock_report/pipeline/defs.yaml`:

```yaml
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: stock_lines
  group_name: stock_report
  pipeline_name: stock_report
  step_previews: true
  steps:
    - id: items                                   # 2 Text Input
      source: {kind: inline, rows: [{Sku: "0071", Name: Bolt, Price: 0.25}, {Sku: "0072", Name: Nut, Price: 0.1}]}
      operations: []
    - id: counts                                  # 1 Input Data, 3 Select
      source: {kind: file, path: "@{env('ALTERYX_DATA_DIR')}/stock/count_*.csv", format: csv, delimiter: ";", read_as_text: true, file_name_field: FileName}
      operations:
        - {op: rename, mapping: {Date: CountDate}}
        - {op: with_columns, expressions: {Qty: "CAST(round(COALESCE(TRY_CAST(Qty AS DOUBLE), 0)) AS INTEGER)"}}      # String to Int32
        - {op: surrogate_key, column: _row}                                                              # input order, for tool 7
    - id: unknown_items                           # 4 Join (Left)
      source: {kind: ref, ref: counts}
      operations:
        - {op: join, right: {ref: items}, how: anti, on_columns: [Sku]}
        - {op: drop, columns: [_row]}
    - id: stock_lines                             # 4 Join (Join), 5 Formula, 7 Multi-Row Formula
      source: {kind: ref, ref: counts}
      operations:
        - {op: join, right: {ref: items}, how: inner, on_columns: [Sku]}
        - op: with_columns                        # Round([Qty] * [Price], 0.05)
          expressions: {Value: "round(floor(round(Qty * Price / 0.05, 9) + 0.5) * 0.05, 10)"}
        - op: with_columns                        # IF IsEmpty([Site]) THEN "?" ELSEIF [Qty] < 10 THEN "low" ELSE "ok" ENDIF
          expressions: {Level: "CASE WHEN COALESCE(Site, '') = '' THEN '?' WHEN COALESCE(Qty < 10, FALSE) THEN 'low' ELSE 'ok' END"}
        - op: with_columns                        # [Qty] - [Row-1:Qty], group by Sku, rows that don't exist: 0
          expressions: {Change: "CAST(Qty - lag(Qty, 1, 0) OVER (PARTITION BY Sku ORDER BY _row) AS INTEGER)"}
        - {op: sort, by: [Sku, _row]}
        - {op: drop, columns: [_row]}
    - id: low_stock                               # 6 Filter (True): [Level] = "LOW"
      source: {kind: ref, ref: stock_lines}
      operations: [{op: filter, predicate: "lower(Level) IS NOT DISTINCT FROM 'low'"}]
    - id: site_value                              # 9 Summarize
      source: {kind: ref, ref: stock_lines}
      operations:
        - {op: sql, sql: "SELECT Site, SUM(Value) AS Value, COUNT(*)::INTEGER AS Lines FROM self GROUP BY Site ORDER BY Site NULLS FIRST"}
    - {name: write_unknown, op: write, input: unknown_items, kind: csv, path: "@{env('ALTERYX_DATA_DIR')}/out/unknown_items.csv", line_ending: crlf, asset_key: unknown_items_csv}   # 10
    - {name: write_low, op: write, input: low_stock, kind: csv, path: "@{env('ALTERYX_DATA_DIR')}/out/low_{Site}.csv", split_by: Site, keep_split_columns: true, line_ending: crlf, asset_key: low_stock_csvs}   # 8
    - {name: write_sites, op: write, input: site_value, kind: table, resource_key: salesdw, table: SiteStock, mode: delete_and_append, asset_key: site_stock}   # 11
  primary_step: stock_lines
```

`defs/stock_report/python/job.py` (the header and decision record go in the docstring of `defs/stock_report/__init__.py`):

```python
import dagster as dg

stock_report = dg.define_asset_job("stock_report", selection=["stock_lines", "unknown_items_csv", "low_stock_csvs", "site_stock"])
stock_report_schedule = dg.ScheduleDefinition(job=stock_report, cron_schedule="30 6 * * 1-5", execution_timezone="Europe/Berlin", default_status=dg.DefaultScheduleStatus.STOPPED)
```

The header line of a tool in a step: `` 4 (Join): folded into `stock_lines` (steps stock_lines and unknown_items) ``.

`tests/test_stock_report.py`:

```python
import sqlite3

import dagster as dg
import pandas as pd
import pytest

from shop.definitions import defs


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    (tmp_path / "stock").mkdir()
    (tmp_path / "out").mkdir()                            # a missing output folder fails the run
    (tmp_path / "stock/count_1.csv").write_text("Sku;Site;Date;Qty\n0071;Köln;2026-01-05;12\n0099;Köln;2026-01-05;4\n0072;Bonn;2026-01-05;3\n", encoding="utf-8")
    (tmp_path / "stock/count_2.csv").write_text("Sku;Site;Date;Qty\n0071;Köln;2026-01-06;7\n0072;Bonn;2026-01-06;\n", encoding="utf-8")
    with sqlite3.connect(tmp_path / "dw.db") as con:
        con.executescript("CREATE TABLE SiteStock (Site TEXT, Value REAL, Lines INT); INSERT INTO SiteStock VALUES ('Old', 1, 1);")
    monkeypatch.setenv("ALTERYX_DATA_DIR", tmp_path.as_posix())
    monkeypatch.setenv("ALTERYX_CONN_SALESDW", f"sqlite:///{(tmp_path / 'dw.db').as_posix()}")
    return tmp_path


def _run():
    with dg.DagsterInstance.ephemeral() as instance:
        return defs().resolve_job_def("stock_report").execute_in_process(instance=instance)


def _csv(path):
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8").values.tolist()


def test_outputs(shop):
    for _ in range(2):                                    # a second run replaces, it does not add
        assert _run().success
        assert _csv(shop / "out/unknown_items.csv") == [["0099", "Köln", "2026-01-05", "4", "count_1.csv"]]
        assert [r[3] for r in _csv(shop / "out/low_Köln.csv")] == ["7"]
        assert [r[-1] for r in _csv(shop / "out/low_Köln.csv")] == ["-5"]
        assert sorted(p.name for p in (shop / "out").iterdir()) == ["low_Bonn.csv", "low_Köln.csv", "unknown_items.csv"]
        with sqlite3.connect(shop / "dw.db") as con:      # 3 * 0.1 = 0.3; 12 * 0.25 = 3.0, 7 * 0.25 = 1.75
            assert con.execute("SELECT * FROM SiteStock ORDER BY Site").fetchall() == [("Bonn", 0.3, 2), ("Köln", 4.75, 2)]


def test_schedule_is_stopped():
    schedule = defs().get_schedule_def("stock_report_schedule")
    assert (schedule.cron_schedule, schedule.execution_timezone) == ("30 6 * * 1-5", "Europe/Berlin")
    assert schedule.default_status == dg.DefaultScheduleStatus.STOPPED
```
