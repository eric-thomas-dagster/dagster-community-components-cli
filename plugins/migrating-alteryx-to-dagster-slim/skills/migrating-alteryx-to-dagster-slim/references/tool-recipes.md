# Tool recipes: the rules for hand-written tools

The full edition of this skill runs a converter and an Alteryx runtime. This page writes down the rule each runtime function applies, so a hand-written asset reproduces it. Use it when [mapping.md](mapping.md) says "hand-written", or to check that a component's settings match. Items marked UNCONFIRMED are readings the full edition also assumes: declare them in the decision record. `ax` is the helper module ([helpers.md](helpers.md)).

## Contents

- [Row and field tools](#row-and-field-tools)
- [Summarize, Cross Tab, Transpose](#summarize-cross-tab-transpose)
- [Parse tools](#parse-tools)
- [Join family and Union](#join-family-and-union)
- [Files, paths and connectors](#files-paths-and-connectors)
- [Macros](#macros)
- [Developer tools](#developer-tools)
- [Spatial](#spatial)
- [Reporting and profiling](#reporting-and-profiling)
- [Predictive tools](#predictive-tools)

## Row and field tools

**Multi-Row Formula.** One loop per group (Group By fields; a Null key is its own group), rows in input order. `[Row-1:F]` / `[Row+1:F]` read the neighbour in the same group; for the field being updated it reads the value already computed (UNCONFIRMED; running-total formulas rely on it). A row outside the group is, per `OtherRows`: `0 or Empty` (default: 0 for a numeric field, `""` for text), `Null`, or `Nearest` (the first or last row of the group). Each result goes through `ax.to_type` when the tool creates or retypes the field.

```python
def multi_row(df, field, fn, out_type=None, size=None, other_rows="0 or Empty", group_by=()):
    """fn(row, R) where R(offset, name) reads another row of the group, e.g. [Row-1:total] is R(-1, "total")."""
    data = df.reset_index(drop=True).copy()
    if field not in data.columns:
        data[field] = None
    vals = {c: data[c].tolist() for c in data.columns}
    numeric = {c: pd.api.types.is_numeric_dtype(data[c]) for c in data.columns}
    if out_type:
        numeric[field] = out_type in ax.INT_RANGES or out_type in ax.FLOAT_TYPES
    groups = {}
    for i in range(len(data)):
        groups.setdefault(tuple("\0null" if ax.isnull(vals[g][i]) else vals[g][i] for g in group_by), []).append(i)
    mode, result = other_rows.strip().lower(), list(vals[field])
    for rows in groups.values():
        for pos, i in enumerate(rows):
            def R(off, name, pos=pos, rows=rows):
                j = pos + off
                src = result if name == field else vals[name]
                if 0 <= j < len(rows):
                    return src[rows[j]]
                if mode.startswith("null"):
                    return None
                if mode.startswith("nearest"):
                    return src[rows[min(max(j, 0), len(rows) - 1)]]
                return 0 if numeric.get(name) else ""
            row = {c: (result[i] if c == field else vals[c][i]) for c in vals}
            v = fn(row, R)
            result[i] = ax.to_type(v, out_type, size) if out_type else v
    data[field] = result
    return data
```

**Multi-Field Formula.** The expression runs once per selected field with `[_CurrentField_]` = that field's value, `[_CurrentFieldName_]` its name, `[_CurrentFieldType_]` its type. "Copy Output Fields and Add" writes `<prefix><field><suffix>` columns; otherwise the field is updated in place. With the `*Unknown` row selected, fields new upstream that match the tool's type filter (`All`, `Text`, `Numeric`, `Date`, or one type) are processed too, decided at run time. A selected field missing from the input fails the asset.

**Record ID.** `start`, `start+1`, ... (restarting per Group By group, input order); type String gives zero-padded text to the field size; position first (default) or last.

**Running Total.** `RunTot_<field>` per selected field: cumulative sum with Null counted as 0 (UNCONFIRMED), restarting per group, input order kept.

**Tile.** Output fields `Tile_Num` and `Tile_SequenceNum` (names UNCONFIRMED). Each group is tiled separately, in input order. `tile_binning` (**0.10.308**) implements every method with these rules (`method`, `group_by`, `sort_column`, `do_not_split_column`, `unique_leave_unsorted`):
- **Equal Records:** an optional sort field comes first (numbers descending, others ascending), and the output keeps that order. Row `i` (0-based) of `k` gets `min(floor(i * n / k) + 1, n)`. "Do not split tile on column": rows next to each other with the same value take the tile of the first of them (UNCONFIRMED).
- **Equal Sum:** rows are kept whole. Row `i` gets `min(floor(n * S_i / T) + 1, n)`, where `S_i` is the sum of the field over the rows before it and `T` is the group total. Nulls count as 0, and the optional sort is as for Equal Records. This is a reading of "the sum is as equal as possible without splitting a record", chosen because equal values then give exactly the Equal Records tiles: confirm it on a saved output.
- **Smart Tile:** `z = (x - mean) / sd`, with the sample sd; tile = `floor(z + 0.5)`. So 0 is the band mean ± 0.5 sd, then 1, -1, 2, ... A Null value gets a Null tile. The band edges and the sd convention are a reading: confirm on a saved output. The name and verbose-name columns: map each tile number to the name the saved output shows.
- **Unique Value:** one tile per distinct value (Null is a value). By default the rows are sorted by the value and the tiles numbered in that order; with "Leave Unsorted", input order and first-appearance numbering.
- **Manual:** the cutoffs are upper bounds. Tile = 1 + the index of the first cutoff `>= value`, or `len(cutoffs) + 1` above them all; a Null value gets a Null tile.
- `Tile_SequenceNum` counts 1.. within each tile (and group), in output order.

**Generate Rows.** For each input row (or one empty row when nothing feeds it): field = init; while the condition is true, emit the row and set field = loop. A loop value equal to the current one (non-Null) is an error, not an endless loop. Cap the total rows and fail above it. The field's saved type applies at the end.

**Auto Field.** Text fields only. A field whose every non-empty value is an integer (`[+-]?\d+`) becomes Int64, every value a number becomes float64, else it stays text; empty text becomes Null in a converted field. Alteryx's choice of the smallest type and size is not modelled (declare).

**Sample.** First N, Last N, Skip first N, 1 of every N (rows 1, N+1, 2N+1, ... of each group), First N% (`floor(len * N / 100)` rows), 1-in-N chance (random: declare). With Group By, per group; group output order UNCONFIRMED (the full edition sorted groups by key; the `sample` component keeps input order).

**Select Records.** One range per line or comma: `N`, `A-B`, `-B` (1..B), `A+` (A to the end); 1-based; output in record order, each row once.

**Data Cleansing.** The Data Cleansing tool and the stock Cleanse macro do the same thing. As a step of a pipeline: `with_columns`, below. As its own asset: `data_cleansing` (library **0.10.316** or later has every option). Text options touch text fields only, and a Null stays Null unless it is replaced. The macro works in this order, read from its formulas, so write the SQL in this order too, one inside the next:

| Order, option | SQL | `data_cleansing` |
|---|---|---|
| 0. Remove rows / columns that are all Null (newer versions) | `filter` / `drop` | `drop_null_rows`, `drop_null_columns` |
| 1. Modify case | `upper(s)`, `lower(s)`; title case needs `call_python` with `ax.titlecase` | `normalize_case` |
| 2. Null text to blank (default) | `COALESCE(s, '')` | `null_handling: fill`, `null_fill_scope: text` |
| 3. Null number to 0 (default) | `COALESCE(x, 0)` | `null_handling: fill`, `null_fill_scope: numeric`; both: leave the scope out |
| 4. Remove letters | `regexp_replace(s, '\p{L}', '', 'g')` | `remove_letters` |
| 5. Remove numbers | `regexp_replace(s, '[0-9]', '', 'g')` | `remove_digits` |
| 6. Remove punctuation | `regexp_replace(s, '[[:punct:]]', '', 'g')` | `remove_punctuation` |
| 7. Tabs, line breaks, duplicate whitespace | `regexp_replace(s, '[[:space:]]+', ' ', 'g')` | `collapse_whitespace` |
| 8. Leading and trailing whitespace (default) | `trim(s, E' \t\r\n')` | `trim_whitespace` |
| 9. All whitespace | `regexp_replace(s, '[[:space:]]+', '', 'g')` | `remove_all_whitespace` |

The stock Cleanse macro (`Cleanse.yxmc`) saves its options as `Value` elements named after the tools inside it. Their labels, read from the macro:

| Saved name | Option |
|---|---|
| `List Box (11)` | The fields to cleanse |
| `Check Box (84)` | Replace Nulls with blanks (text fields) |
| `Check Box (117)` | Replace Nulls with 0 (numeric fields) |
| `Check Box (15)` | Leading and trailing whitespace |
| `Check Box (109)` | Tabs, line breaks and duplicate whitespace |
| `Check Box (122)` | All whitespace |
| `Check Box (53)`, `(58)`, `(70)` | Letters, numbers, punctuation |
| `Check Box (77)`, `Drop Down (81)` | Modify case, and which (`upper`, `lower`, `title`); the drop-down counts only when the box is `True` |

Newer versions add `Check Box (135)` and `(136)`, for rows and columns that are all Null: which is which is UNCONFIRMED, so ask when only one is `True`.

**Dynamic Select and Dynamic Rename by formula.** Build one metadata row per field: `Name`, `Type` (saved type, else inferred: Int64, Double, Bool, DateTime, V_WString), `Size`, `Scale`, plus `_CurrentField_` and `_CurrentFieldType_`; evaluate the expression per row. Select keeps the fields whose result is True. Rename uses the result as the new name; a Null or empty result keeps the old name (UNCONFIRMED). Dynamic Select by type: a field with a saved type matches only that type; an inferred type matches its family (an inferred integer matches Int16..Int64).

**Dynamic Rename, other modes.** First row: the first row's values become the names and the row is dropped; a Null value names the field `Field_<n>` (n = column count + 1, as the full edition wrote it: UNCONFIRMED). Add / remove prefix or suffix on the selected fields. Right input rows: rename by an old-name / new-name pair of columns. Right input metadata: take the right input's column names by position.

**Count Records.** One row, field `Count`, 0 for an empty input.

**CReW Ensure Fields.** Every listed field missing from the data is added at the end, all Null, with the configured type; present fields are untouched.

## Summarize, Cross Tab, Transpose

**Summarize.** Group by the Group By fields with `dropna=False` (a Null key is a group; grouping is case-sensitive). Groups come out in key order (original Engine; the Null group's place is UNCONFIRMED: the full edition put it last). No Group By: one row, or **no row** for an empty input. Output names: the saved `rename`, else `<Action>_<Field>`. Output order follows the actions list. Actions (XML name: rule):

| Action | Rule |
|---|---|
| `Sum` | numeric sum; only Nulls gives Null (UNCONFIRMED) |
| `Count` / `CountNonNull` / `CountNull` | all rows / non-Null / Null |
| `CountDistinct` / `CountDistinctNonNull` | distinct values with Null counted as one value / without Null |
| `CountBlank` / `CountNonBlank` | Null or `""` / neither |
| `Min` / `Max` | Nulls ignored; text compared case-blind (`ax.min_` / `ax.max_`) |
| `First` / `Last` | first / last row of the group, Null included |
| `Avg`, `Median` | over non-Null numbers; Median averages the two middle values |
| `StdDev`, `Variance` | sample (n-1) over non-Null numbers, Null below 2 values (UNCONFIRMED) |
| `Mode` | most frequent non-Null; ties go to the smallest |
| `Concat` | non-Null values as text joined by `Separator` (default `,`; escapes `\n \t \r \s`; an empty `<Separator />` means none), wrapped in `Concat_Start` / `Concat_End` |
| `Longest` / `Shortest` | the longest / shortest non-Null text |
| `Product` | product of non-Null numbers |
| `<Action>No0` (e.g. `AvgNo0`) | the same action over the non-zero values ("Ignore 0's") |
| `SpatialObjCombine` / `ConvexHull` / `BoundingRectangle` | union, convex hull, envelope of the group's objects ([Spatial](#spatial)) |

**Cross Tab.** Header values that differ only by case are one column, named by the first spelling seen; characters other than letters, digits and `_` become `_`; a Null header is `Null`. New columns in dictionary order (`ax.dict_key` on the first spelling). Groups in key order with the Null group kept. A missing cell is Null. Methods: Sum, Count (with Nulls), Count without Nulls, Average, Concatenate (separator), First, Last, Min, Max, ...; the `cross_tab` component reproduces this with `merge_case_insensitive_headers: true`, `sanitize_headers: true`, `dropna_groups: false`, `column_order: dictionary`, `fill_value: null` for the methods it supports. Methods other than Sum / First / Last alone add a method prefix to the new names (`AVG_`, `COUNT_`, ...): check the saved MetaInfo and rename.

**Transpose.** For each input row, for each data field: one row with the key fields, `Name` (the field name) and `Value`. `Value` is a number when every data field is numeric, else text (UNCONFIRMED).

## Parse tools

**Text To Columns.** The delimiter string is a set of single characters (`\t`, `\n`, `\s` mean tab, newline, space), each splitting on its own. Split to columns: N columns named `<root>1..<root>N` (root = `RootName`, default the field name), split at most N-1 times so the last column keeps the rest; with "drop extra" or "error" in `ErrorHandling`, split fully, then drop the extra parts or fail. Missing parts are Null; a Null input gives Nulls. Split to rows: one row per part, other fields repeated. Values are not trimmed. `Flags` bits (ignore delimiters in quotes, single quotes, parentheses, skip empty columns) are not documented precisely; `0` is none, and `16` probably skips empty parts (UNCONFIRMED). Record any other value and confirm it with the user.

**RegEx tool** (pattern through `ax.boost_re`, case-insensitive unless `CaseInsensitve` is False):
- Match: appends `<field>_Matched` (or the saved name), True when the whole value matches; Null is False.
- Parse: one column per group (`RegExOut1..n` or the saved names) from the first match; no match gives Nulls.
- Replace: every match replaced (`$1` groups); with "Copy Unmatched Text" off, only the expanded matches are kept.
- Tokenize: each match (group 1 if the pattern has a group) to `<root>1..n` columns, or to rows.
- "Error if not matched" is not reproduced by the full edition: add a check that raises when it is set.

**DateTime tool.** Default output field `DateTime_Out`. Translate the pattern format to `%` codes, longest token first: `yyyy`->`%Y`, `yy`->`%y`, `Month`->`%B`, `Mon`->`%b`, `MM`/`M`->`%m`, `dd`/`d`->`%d`, `day`->`%A`, `dy`->`%a`, `HH`/`hh`/`H`->`%H`, `mm`->`%M`, `ss`->`%S`, `ampm` / `AM/PM`->`%p`; a `*` wildcard is not translated (stub). To string: `strftime`. From string: whitespace collapsed, `/` read as `-`, parsed with `ax.strptime_years` (so `yyyy` also reads a 2-digit year); output `yyyy-mm-dd`, or with a time `yyyy-mm-dd HH:MM:SS`, or `HH:MM:SS` for a Time field; no match gives Null. Alteryx accepts `Sept.` style abbreviations; Python needs the exact text: test it.

**DateTime in another language.** This covers the tool's language setting and the language argument of `DateTimeParse` / `DateTimeFormat`, and replaces the "English only" note in [helpers.md](helpers.md). Keep the English pattern translation above and wrap it in a name table:

- **Parse:** replace each localized month or day name with its English name (longest first, case-blind), then parse as English.
- **Format:** format in English, then replace the English names with the language's names.

Take the names from CLDR through `babel` (`get_month_names`, `get_day_names`), or write the table out from the saved output. Alteryx's abbreviations can differ from CLDR's, for example a trailing period, or `Mär` against `März`. So check every name the data uses against a saved output, and keep the table in the helper module with those values as its test.

```python
import re

from babel.dates import get_day_names, get_month_names

def name_table(locale: str) -> list:
    # (localized, English) pairs, longest localized name first
    pairs = set()
    for width in ("wide", "abbreviated"):
        for getter in (get_month_names, get_day_names):
            en, lo = getter(width, locale="en"), getter(width, locale=locale)
            pairs |= {(lo[k], en[k]) for k in lo}
    return sorted(pairs, key=lambda p: -len(p[0]))

def to_english(text: str, table) -> str:
    for local, english in table:
        text = re.sub(re.escape(local), english, text, flags=re.IGNORECASE)
    return text
```

**JSON Parse.** For each record (Null JSON skipped; invalid JSON fails the asset): one row per leaf, the other fields kept (the JSON field too when "include in output"), `JSON_Name` the dotted path with 0-based array positions (`a.0.b`); an empty object or array is one leaf with a Null value. Single-field output: `JSON_ValueString` (booleans as `true` / `false`); typed output: `JSON_ValueString`, `JSON_ValueInt`, `JSON_ValueFloat`, `JSON_ValueBool`, one filled per leaf.

## Join family and Union

**Join.** The pattern in [examples.md](examples.md#2-join-with-all-three-anchors); sort J with `ax.dict_key` on each left key, ties in left then right input order. Join by record position: row i with row i; the longer input's extra rows go to L or R.

**Join Multiple.** By key: outer join of every input on its keys (inner with "Only Output Records that Join from All Inputs"), sorted by key; Null keys match. By record position: row n of every input side by side, shorter inputs padded with Null rows (inner: the shortest decides). A field of input n > 1 whose name is already taken becomes `Input_#<n>_<field>`, n being the input's connection number (`#n`), kept even when another input sends no records; the select grid names every field `Input_#<n>_<field>`: map it onto the output names.

**Append Fields.** Every target row with every source row, target-major order. A source field whose name a target field has becomes `Source_<name>` (UNCONFIRMED; the grid usually renames or drops it). Warn or Error when Source has more than 16 records, per `CartesianMode`.

**Find Replace.** Build one pattern per lookup (R) row from its find value (escaped; `\b...\b` for whole word; `^` for beginning of field; `^...$` for entire field), case-insensitive with "Case Insensitive Find". Replace: the first lookup row that matches (R order, UNCONFIRMED) replaces the found text (one occurrence for "any part" unless "Replace Multiple Found Items"). With several finds in one text it is **one pass from left to right**: at each position the first lookup row that fits is replaced, and replaced text is not searched again. Never replace lookup row by lookup row: with `VII` = 7 and `I` = 1 a second pass would find the `I` in text already changed. In Python: one pattern `'|'.join(re.escape(f) for f in finds)` and `re.sub` with a function that looks the match up. Append: the first matching lookup row's fields are appended, Null when nothing matches; a clashing name gets `_2`.

**Dynamic Replace.** Each lookup row names a field, a condition and a new value. For each data row and each named field, the first lookup row whose condition is true gives the value, which is itself an expression when `ValueIsExpression` is `True`; when no condition is true the field keeps its value, with a warning. When the lookup is typed into the workflow, write it as one `CASE WHEN` per field. When its expressions come from data, it needs `call_python` with a small parser for the operators that occur (never `eval`), and an error for anything else.

**Union.** By name: concatenate in connection-name order (`#1`, `#2`, ...) or the saved output order; missing fields Null (integers turn float). By position: names from the first input, every other input renamed by position. Common Subset: only fields every input has. Manual (`ManualDelayed`): `UNION ALL` of the fields with the same saved `column` number ([reading-workflows.md](reading-workflows.md)).

## Files, paths and connectors

**Paths.** Name the folder that `ALTERYX_DATA_DIR` stands for (the common root of the workflow's files, or the one the user gives) and keep everything below it: with `C:\Alteryx\data` as the root, `C:\Alteryx\data\out\x.csv` is `out/x.csv`. A file outside the root goes to a named subfolder, listed in the file map; two files must never land on one path. A relative path is relative to the workflow's folder. A path built at run time (a control parameter, a Directory `FullPath`) is used as is when it exists on the run host, else mapped the same way. Keep an Excel `|||Sheet1$` suffix as the sheet name (without the `$` and backquotes). `<List of Sheet Names>` returns one `Sheet Names` row per sheet.

**Delimited read** (`dataframe_from_csv` covers most of it, see mapping.md): every field as text, `""` stays `""`, no header: the saved names or `Field_1..n`; delimiter `\0`: one field per line; Field Length truncates every value; a wildcard unions the files (order: the file system's: sort the paths if order matters).

**Delimited write.** Header row on or off; delimiter `\0`: values concatenated per line; BOM or not; CRLF (Alteryx's default on Windows) or LF; quote all or only where needed; Null written as empty.

**One file per field value** ("Take File/Table Name From Field"): group by the field (input order); mode Path: the value is the whole path; Change File Name: the value replaces the file name, keeping the folder and the original extension unless the value has one; Prepend Prefix / Append Suffix: the value is added to the saved file name with no separator. The field is written only with "Keep Field in Output".

**Output File Name as Field** (Input Data): adds `FileName` last: the full path (the sheet spec kept), the file name with extension, or without it, per the saved mode.

**Download** (when `per_row_http_fetcher` does not fit): one request per record in order; URL from the field (percent-encoded unless told not to); headers: static, from fields (field name = header name), credentials from environment variables; body: form from fields and static values (on GET: appended to the query string), or one field's raw value. Outputs: `DownloadData` (text), bytes (Blob), `DownloadTempFile` (path to a temp file), or a file named by a field; `DownloadHeaders` = status line then `Name: value` lines, CRLF-separated. A request with no response leaves `DownloadData` empty and puts the error text in `DownloadHeaders` (the record is kept).

**MongoDB Input.** Flatten each document: nested keys and arrays become dotted names with 0-based positions (`Revisions.0.Applications.0.FileName`) down to the saved depth; deeper values become JSON text. Columns in the saved field order, absent fields Null, keys Alteryx did not save after them (Automatic mode); convert to the saved types.

**Directory.** One row per file matching the spec (`;`-separated patterns, case-blind), optional subfolders: `FullPath`, `Directory`, `FileName`, `ShortFileName`, `CreationTime`, `LastAccessTime`, `LastWriteTime`, `Size`, then attribute flags. `file_lister` with `column_set: extended` gives these columns.

**Blob Input.** One record per file: the file name and its bytes; from a field: the input record plus name and bytes, a file that cannot be read gives a Null blob (or fails, when "stop on error").

## Macros

**Applying a call's answers.** The call's `Configuration/Value@name` elements are the answers. Each macro `Action` has `Type`, a `ToolId` (the Action tool; the question is the interface tool wired into it), and a `Destination` written `<tool id>/<element path>[/@attribute]`. `UpdateValue` replaces the whole destination value, or with `Replace` checked every occurrence of `ReplaceText`. A `Dynamic` action whose expression is just `{{INPUT}}` is the same as Update Value. A formula action reading `[Destination]`, `[#1]` or one question: evaluate it with the helper module. An action whose destination tool was deleted is skipped (report it). `DeleteTool` removes the tool and connects its neighbours; `UpdateSelect` replaces a Select's field list. An action behind a `Condition` tool runs only when the condition holds for this call's answers. The answers of a call are fixed, so work out which tools are left and convert those. Any other action type: REDESIGN.

**Batch macro.** Control parameters are listed at `Properties/RuntimeProperties/BatchMacro/ControlParams/ControlParam/Name`. The body runs once per control record, in order (a repeated record runs again); each control value is passed as text (Null as `""`), and as a number where it fills a numeric setting (a non-number there fails). Every run reads every input record. Outputs are unioned by name (`BatchMacro/OutputMode` `ByName`, or `AllSame`, which also fails when the runs' columns differ; `ByPos`: by position); no control records gives empty outputs with the field names Alteryx saved. `BatchMacroGroupBy` (control field = input field pairs) makes each run read only the input records whose fields match the control record: the full edition stubs it; if you write it, declare it.

```python
def run_batch(body, inputs: dict, control: pd.DataFrame, fields: list, saved_fields=()):
    parts = [body(dict(inputs), *["" if ax.isnull(v) else str(v) for v in rec])
             for rec in control[fields].itertuples(index=False, name=None)]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=list(saved_fields))
```

**Iterative macro.** Settings at `Properties/RuntimeProperties/IterativeMacro`: `Input`, `Output` (default `Iteration`), `IterationLimit@value` (default 100), `LimitBehavior` (`Error`, `Warn`, or stop), `OutputMode`. Run the body; what reaches the iteration output becomes the next run's iteration input, until it is empty; every other output collects every run's records (unioned by name). At the limit with records left: `Error` raises; otherwise the records left come out of the iteration output, with a warning for `Warn`. `[Engine.IterationNumber]` is 0, 1, .... As a pipeline step, tested: [pipeline-mode.md](pipeline-mode.md#iterative-macro-as-a-loop). In hand-written Python: a loop (set `ALTERYX_ENGINE_ITERATIONNUMBER` or pass the number in).

**Standard macro inside a macro.** Inline recursively; the full edition stops at 6 levels: say how deep you went.

## Developer tools

**Python tool.** Shim pattern in [examples.md](examples.md#5-python-tool). `Alteryx.read("#n")` returns input n; `Alteryx.write(df, n)` with n 1..5; any other `Alteryx.*` call (readMetadata, getWorkflowConstant, ...) must be replaced by hand; `Package.installPackages` becomes project dependencies.

**R tool.** `read.Alteryx("#1", mode="data.frame")` is the input, `write.Alteryx(x, n)` an output. `r_script` passes the input as `df` and takes `out_df`; it needs Rscript (and, with the default `intermediate_format: parquet`, the `arrow` R package) on the run host.

**Run Command.** Runs the program with no shell, in the workflow's folder (`ALTERYX_DATA_DIR`): optionally write the input to the configured file first, run, fail the asset on a non-zero exit, then read the configured output file as text CSV (or return stdout). Arguments only from an environment variable or rebuilt with the user. A command that only copies, moves, renames or creates folders is better as `object_store_copy_asset` (mapping.md).

## Spatial

Spatial objects are GeoJSON text in WGS84 longitude/latitude. Shapefiles are read with pyshp (`.shx` / `.dbf` / `.prj` beside the `.shp`) and reprojected to WGS84 when the `.prj` names another system; attribute fields first, then `SpatialObj`. Distances and areas are geodesic on the WGS84 ellipsoid (pyproj `Geod`), in **miles / square miles** unless a unit is given; containment tests are planar in longitude/latitude.

| Function or tool | Rule |
|---|---|
| `ST_Area(obj[, units])` | geodesic area; points and lines 0 |
| `ST_Length(obj[, units])` | geodesic length; a polygon gives its perimeter |
| `ST_Distance(a, b[, units])` | shortest geodesic distance, 0 when they touch or overlap |
| `ST_Centroid`, `ST_CentroidX`, `ST_CentroidY` | planar centroid in lon/lat (a point object, or its x / y) |
| `ST_MinX` .. `ST_MaxY`, `ST_NumPoints`, `ST_NumParts` | bounds; vertices (a ring's closing vertex counted); parts (1 for a single object) |
| `ST_Contains`, `ST_Intersects`, `ST_Touches`, `ST_Within`, `ST_Intersection`, `ST_ConvexHull` | planar shapely operations in lon/lat |
| `ST_CreatePoint(x, y)`, `ST_CreateLine(...)` | point at (lon, lat); a line through the points in order |
| `ST_Cut(a, b)` | read as b minus a (UNCONFIRMED direction) |
| Create Points | a point per record from X (lon) and Y (lat), appended as `Centroid` |
| Spatial Info | appends one field per item; area as `AreaSqMi` (`AreaSqKm` by analogy, UNCONFIRMED). **`LengthMi` is not the ellipsoid length**: it is the great-circle (haversine) length on a sphere of radius 3956.5625 miles, which gives all 7 lengths saved in Weekly Challenge 6 to 12 digits, while the ellipsoid is about 0.3% longer |
| Spatial Match | anchors Matched / Unmatched; target fields then universe fields, then the grid; Null objects match nothing |
| Find Nearest | the N nearest universe objects within a maximum distance by geodesic distance, ties in universe order; Matched / Unmatched |
| Spatial Process | intersection of two objects of a record appended as `SpatialObj_Process`; an empty result is Null; other actions: stub |
| Trade Area | a geodesic buffer (azimuthal equidistant projection on each object) appended as `SpatialObject_TradeArea` |

## Reporting and profiling

Alteryx report snippets (PCXML) become HTML strings in a column named as Alteryx names the snippet field (`Table`, `Text`, `Layout`, `Chart`, `Image`, `Header`). The look is not reproduced; the content and grouping are.
- Table: one HTML table per group (groups in first-appearance order, group fields kept), columns in the saved order, `*Unknown` for the fields not listed, numbers with the saved decimals.
- Text: one snippet per row from the template, `[Field]` replaced by the value and `[Field:N]` by the number with N decimals; with no input, one row; "add to an existing snippet" puts it above or below that field.
- Layout: combine the listed snippet fields side by side (H) or stacked (V), per record, per run, or per group.
- **Table in pivot mode:** pivot first with `cross_tab` (the settings of the Cross Tab row in [mapping.md](mapping.md)), then build the Table snippet from the pivoted rows. The content is exact; the column order and any method prefix follow the saved snippet.
- **Render:** every row's snippet goes into one HTML document (page breaks for "Breaking" separators). To PDF: `pdf_report` with `template: html_rows` and `html_column`. Conditional styles: declare.
  - **Batch render** ("group data into separate reports"): join each group's snippets into one document (`df.groupby(field, sort=False)[snippet].agg("".join)`, groups in first-appearance order). Add a column holding each group's file name, built from the saved name template, and pass it to `pdf_report` `html_rows` as `output_path_column`. For HTML or other formats, write one file per group by hand.
- **Report Map:** one layer per input, drawn in the tool's layer order, with the saved colours, labels, legend and extent where they are set. Use geopandas and matplotlib for a PNG (wrapped as an Image snippet), or folium for HTML. Alteryx's base map tiles are not available: draw no base map, or OpenStreetMap tiles where the licence allows, and declare it.
- Charts: plotly (or a matplotlib PNG) per group; styling is approximate; combination charts: stub.
- Basic Data Profile and Field Info: long rows `FieldName` / `Name` / `Value` (and field metadata rows); histogram and margin-of-error rows are not produced.

## Predictive tools

The component for each tool, its settings and its parity level are in [mapping.md](mapping.md#predictive-and-intelligence-suite). This section covers the parts written by hand.

**Factor coding as R does.** R codes a factor with treatment contrasts: one dummy per level except the first in sort order, which is the reference. Build the design matrix the same way before a scikit-learn or statsmodels fit, so the coefficients mean what they mean in Alteryx's report: `pd.get_dummies(df[col].astype("category"), prefix=col, drop_first=True)`, with the categories sorted.

**Score's output names.** Regression gives one field, `Score`. Classification gives one `Score_<level>` field per class level, holding probabilities. Rename `model_score`'s columns to these, or to the names in the saved MetaInfo.

**Nested Test.** Fit the reduced and the full model on the same rows. Use an F test for a linear model (R's `anova(reduced, full)`) and a likelihood ratio test for a GLM:

```python
import statsmodels.api as sm
import statsmodels.formula.api as smf
from scipy import stats

def nested_test(df, y, reduced, full, family=None):
    if family is None:
        fit = lambda f: smf.ols(f, df).fit()
    else:
        fit = lambda f: smf.glm(f, df, family=family).fit()
    r = fit(f"{y} ~ {' + '.join(reduced) or '1'}")
    f = fit(f"{y} ~ {' + '.join(full)}")
    if family is None:
        table = sm.stats.anova_lm(r, f)  # the test is on the second row
        return {"F": float(table["F"].iloc[1]), "p_value": float(table["Pr(>F)"].iloc[1])}
    lr, df_diff = r.deviance - f.deviance, r.df_resid - f.df_resid
    return {"chi2": float(lr), "df": int(df_diff), "p_value": float(stats.chi2.sf(lr, df_diff))}
```

**Append Cluster on new rows.** Fit the scaler and the clustering once, in the asset that replaces K-Centroids, and save both. Append Cluster then assigns each new row to the nearest centre:

```python
import joblib
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler

def fit_k_centroids(df, cols, k, seed, n_init, path):
    scaler = StandardScaler().fit(df[cols])
    km = KMeans(n_clusters=k, random_state=seed, n_init=n_init).fit(scaler.transform(df[cols]))
    joblib.dump({"scaler": scaler, "model": km, "cols": cols}, path)
    return km.labels_ + 1  # Alteryx numbers clusters from 1

def append_cluster(df, path, out="Cluster"):
    m = joblib.load(path)
    return df.assign(**{out: m["model"].predict(m["scaler"].transform(df[m["cols"]])) + 1})
```

Standardize as the K-Centroids call does: z-score as above, `MinMaxScaler` for unit interval. For K-Medians, save the centres and assign each row to the centre with the smallest Manhattan distance.

**The R route.** When a model must match exactly, the asset runs R's own call through `r_script`, which passes the input as `df` and takes `out_df`. For random models, the seed and the package versions decide whether the results match:

```r
set.seed(1)
fit <- randomForest::randomForest(Churn ~ Tenure + Charges, data = df, ntree = 500)
out_df <- cbind(df, Score_Yes = predict(fit, df, type = "prob")[, "Yes"])
```
