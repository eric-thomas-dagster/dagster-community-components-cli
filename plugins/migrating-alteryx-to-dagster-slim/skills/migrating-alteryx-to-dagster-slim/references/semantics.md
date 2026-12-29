# Alteryx behaviour to preserve

What Alteryx Designer does, as its official help pages (help.alteryx.com, Designer "current") describe it, plus a few behaviours observed in saved public workflows (marked *observed*). **UNCONFIRMED** means the documentation does not say: the rule given is a reading, not a fact. When a rewrite depends on an UNCONFIRMED rule, write a decision-record line for it, and prefer a test against the customer's saved Alteryx output over the reading.

The expression rules are implemented in [helpers.md](helpers.md); this page is the source for them and for the tool behaviours.

## Contents

- [Engines and record order](#engines-and-record-order)
- [Expression language](#expression-language)
- [Data types](#data-types)
- [Tools](#tools)

## Engines and record order

- Designer has two engines: the original single-threaded Engine and AMP (multi-threaded). The workflow XML says which: `RunE2` / `Properties/RunWithE2` means AMP; `Properties/SortedGrouping` means Engine Compatibility Mode (near-original order). Record it in the spec.
- On the **original Engine**, Join's J output is sorted by the join key (sort-merge), and Unique, Summarize, Cross Tab and other Group By tools come out in key order, by code point: digits, then `A`-`Z`, `_`, `a`-`z` (*observed* for Cross Tab rows; Unique documented, the others UNCONFIRMED but implied by "sorted grouping").
- On **AMP**, Cross Tab, Data Cleansing (null rows), Join, Join Multiple, Multi-Row Formula, Running Total, Sort (dictionary order with special characters), Summarize, Tile, Union and Unique may change record order.
- Practical rule: reproduce the original Engine's order (sorted Join and Group By output), and compare outputs as multisets of rows unless the workflow sorts explicitly before the output.

## Expression language

**Operators.**
- Every comparison on strings ignores case (`'A' < 'b'` and `'a' < 'B'` both hold). `EqualStrings(a, b)` is the case-sensitive test.
- `=` and `==` both mean equals; `!=` and `<>` both mean not equals.
- Precedence, high to low: `* /`; `+ -`; `< <= > >= IN NOT`; `= !=`; then `AND && OR ||` together at one level, **evaluated left to right** (the docs' example: `C || A && B` is `(C || A) && B`).
- `/` always returns a double (`7/2` is 3.5); division by zero gives Null.
- `+ - *` on two Int64 values stay Int64 while in range.
- `%` is not an operator (use `Mod`). Comments are `//` to end of line and `/* */`.

**Null.**
- Number + Null is Null; string + Null is the string.
- `1 > Null`, `1 < Null`, `1 = Null` are False; `1 != Null` is True; `Null = Null` is True; `<` and `>` with any Null are False; `<=` and `>=` are True only when both sides are Null. Comparisons never return Null (unlike SQL and pandas).
- `IsNull(v)` is True only for Null; `IsEmpty(v)` for Null or `""`.
- AND / OR / NOT and IF / IIF with a Null operand: UNCONFIRMED (the helper treats Null as False).

**String functions** (positions 0-based, lengths count from 1).
- `Contains`, `StartsWith`, `EndsWith`: case-insensitive unless the third argument is 0. `FindString`: case-sensitive, -1 when absent. `FindNth`: case-sensitive, -1 for n <= 0 or a Null target.
- `Substring(s, start, len)`: `Substring("949-222-4356", 4, 6)` is "222-43"; out-of-range arguments UNCONFIRMED.
- `Left` / `Right(s, len)`: len < 0 or > length returns s unchanged.
- `Trim`, `TrimLeft`, `TrimRight(s, y)`: y is a set of characters (default whitespace). `ReplaceChar(s, y, z)`: each character of s in the set y becomes z's first character, or is removed when z is empty.
- `PadLeft` / `PadRight(s, len, char)`: only char's first character is used.
- `Replace` (all occurrences) and `ReplaceFirst`: case sensitivity UNCONFIRMED.
- `GetWord(s, n)`: 0-based, words split on runs of space, tab, CR, LF. `CountWords`: words separated by spaces.
- `GetLeft`, `GetRight`, `GetPart(s, delims[, i])`: delims is a set of characters, case-sensitive; GetPart's index is 0-based.
- `REGEX_Match(s, p, icase=1)`: must match the whole string; case-insensitive by default. `REGEX_Replace(s, p, r, icase=1)`: all matches, groups as `$1`. `REGEX_CountMatches`: case-insensitive by default. Syntax is Boost/Perl: Python's `re` reads most patterns the same, but not `\<` and `\>` (word anchors: use `\b`), POSIX classes `[[:alpha:]]` (use `[A-Za-z]`), `\Q...\E` (use `re.escape`) or `\h` (use `[ \t]`). Under AMP, `$ + < = > ^ | ~` are not `[[:punct:]]`.

**Conversion.**
- `ToNumber(x, ignoreErrors=0, keepNulls=0, decSep=".")`: parses from the start and stops at the first non-numeric character ("2022 June" is 2022, "June 2022" is 0, "6/1/2022" is 6); thousands separators (space, comma, period, apostrophe) before the decimal separator are removed ("2022 5:00:00" is 20225); Null and non-numbers give 0 unless keepNulls=1 (then Null). Returns Int64 for an integer, else a double.
- `ToString(x, numDec, thousands=0, decSep=".")`: `ToString(10.4, 2)` is "10.40"; the rounding mode when digits are dropped is UNCONFIRMED.

**Math.**
- `Round(x, mult)` rounds to the nearest multiple of mult, not to a number of decimals: `Round(55.34, 2)` is 56, `Round(1.227, 0.01)` is 1.23, `Round(1.25, 0.1)` is 1.3. Halves go up toward +infinity when x/mult is negative (`Round(-1.5, 1)` is -1, `Round(-25, 10)` is -20). Negative mult: `Round(-25, -10)` is -30, `Round(15, -10)` is 10. Python's `round` is wrong for all of these.
- `Ceil` / `Floor(x, mult)`: mult must be > 0; Null in any argument gives Null.
- `Mod(n, d)`: integer operation (decimals truncated), the sign follows n (`Mod(-6, 4)` is -2, `Mod(6, -4)` is 2), `Mod(6, .4)` is Null. Python's `%` is wrong.
- `Average(...)` counts Null as 0; `AverageNonNull(...)` skips Nulls (Null if all are Null). `Min` / `Max` with Nulls: UNCONFIRMED. `Between(x, lo, hi)` inclusive and case-blind; `Bound(x, lo, hi)` clamps.
- `Switch(value, default, case1, result1, ...)`: the result of the matching case, else default; case-insensitive matching UNCONFIRMED. `SmartRound`: rules UNCONFIRMED, do not translate.

**Dates.** Alteryx keeps dates as text: Date `yyyy-mm-dd`, Time `HH:MM:SS[.f]`, DateTime `yyyy-mm-dd HH:MM:SS[.f]`; any other format is a plain string.
- `DateTimeAdd(dt, i, unit)`: fractional i truncated; adding months clamps to the month end (2016-01-30 + 1 month is 2016-02-29); DST ignored.
- `DateTimeDiff(dt1, dt2, unit)`: dt1 - dt2, truncated (`00:59:59 - 00:00:00` in hours is 0); months and years count only once the end day reaches the start day (2016-02-14 - 2016-01-15 is 0 months; 2017-02-28 - 2016-02-29 is 11 months).
- Unit keywords: case-insensitive, prefixes accepted (`yea`, `mon`, `day`, `hou`, `min`, `sec`); sub-second units `ms`, `us`, ... exist (not in the helper).
- `DateTimeFormat(dt, f)` returns text; `DateTimeParse(s, f)` returns `yyyy-mm-dd HH:MM:SS` (only `yyyy-mm-dd` when the result goes to a Date field or the format has no time part), Null (with a warning) on a mismatch; `/` and `-` are interchangeable on input and runs of whitespace match a space. Codes: `%Y %y %m %d %e %b %h %B %a %A %H %I %p %M %S %j %T %z %Z`, `%1`..`%18` for fractional digits. On input, `%Y` and `%y` both read 2 or 4 digits (2 digits map into the current year -66..+33). Other languages than English: not translated.
- `DateTimeNow()` is the run time (local time zone of the run host); `DateTimeToday()` a Date; `DateTimeFirstOfMonth()` midnight on day 1; `DateTimeLastOfMonth()` 23:59:59 on the last day; `DateTimeTrim(dt, t)` truncates. `ToDate` / `ToDateTime` of a number count days since 1899-12-30.

## Data types

- Strings: `String` (fixed, Latin-1) and `WString` (fixed, Unicode) truncate values longer than their size; `V_String` / `V_WString` are variable length. A Formula field typed `V_String` size 20 truncates to 20 characters.
- Integers `Byte` (0-255), `Int16`, `Int32`, `Int64`; `Float` (~7 digits), `Double` (~15 digits).
- `FixedDecimal` (default 19.6): rounds to the scale (1234.567 at 7.2 is 1234.57); a value that does not fit is a conversion error and Null. Formula reads FixedDecimal as Double.
- `Bool` shows as "True"/"False"; True is any non-zero value. The original Engine turns Text Input values "T"/"F" into Bool; AMP does not.
- Text Input typing (*observed*): a column holding a value with a leading zero (`0990930`) stays text.
- AMP creates maximum-size string and integer fields, so it truncates less downstream than the original Engine.

## Tools

**Filter.** True rows to T, the rest to F, input order kept. A condition that evaluates to Null: UNCONFIRMED (comparisons with Null are False, so most Null cases go to F). Basic mode operators: `=`, `!=`, `>`, `>=`, `<`, `<=`, Is null, Is not null, Is empty, Is not empty, Contains, Does not contain, Is true, Is false. A double filter `[Value] > 2` can pass values that display as 2.

**Formula.** Expressions run in the configured order; later ones see columns created earlier; disabled ones (`enabled="false"`) are skipped. A new field gets the type and size saved with the formula. **An existing field keeps its own type and size**, whatever type the formula saves (*observed*: a `Double` field stayed Double although the formula saved `Byte`).

**Select.** Includes, excludes, reorders, renames, retypes and resizes fields. The `*Unknown` row (checked by default) passes fields that are new upstream at its position. Fields listed but missing upstream are skipped.

**Join.** Anchors: L (left rows that did not join), J (joined), R (right rows that did not join). Strings join only to strings, numbers to numbers. On the original Engine, J is sorted by the join key. A right field whose name clashes with a left field is renamed `Right_<name>` (keys included), then the embedded select grid applies; *observed*: when the clashing left field is deselected, the right field keeps its plain name. A right field already called `Right_X` that clashes becomes `Right_Right_X`. The L and R anchors keep the names their input had. A Select or Join grid can spell a field in another case (`priority`): it is the same field, and the output keeps the spelling of the data (`Priority`). Null keys matching each other and case-sensitive keys: UNCONFIRMED (treat Null keys as matching and keys as case-sensitive, and declare both). Join by record position pairs rows by position (unequal lengths UNCONFIRMED: the extra rows go to L or R).

**Join Multiple.** Full outer join by default; "Only Output Records that Join from All Inputs" makes it inner. Cartesian guard: Allow, Warn above 16, Error above 16. *Observed*: clashing fields of inputs 2..n are named `Input_#<n>_<field>`, n being the input's connection number.

**Union.** By name (default), by position, or manual. Missing fields: Output All Fields (Null-filled) or Common Subset. Output names come from the input whose connection name sorts first (`#1`). Row order "often corresponds" to connection order; "Set a Specific Output Order" fixes it. By-name case sensitivity UNCONFIRMED.

**Append Fields.** Cartesian product Target x Source (16 x 5 is 80 rows). Guard: Allow, Warn or Error when Source has more than 16 records. Name clashes go through the select grid (automatic naming UNCONFIRMED; the converter used a `Source_` prefix).

**Unique.** Groups on the selected fields and sorts on them: U gets the first record of each group, D the rest. Case sensitivity UNCONFIRMED. The docs recommend a Sort before Unique to choose which record is kept.

**Sort.** Stable. Dictionary order (on by default in the XML: `SortInfo@locale` not `"0"`): lower case before upper case, digit runs compared as numbers (1, 2, 10, 100), punctuation first. Code-point order (`locale="0"`): upper case first, digits character by character (1, 10, 100, 11), punctuation by ASCII. Null placement UNCONFIRMED (put Nulls first ascending).

**Sample.** First N, Last N, Skip first N, 1 of every N (first row of each block), 1 in N chance (random, count approximate), First N%. Optional Group By applies N per group.

**Summarize.** Group By is case-sensitive ("ARVADA" and "Arvada" are separate groups) and keeps a Null group. Actions: Sum, Count (all records), Count Non Null, Count Distinct, Count Distinct Non Null, Count Null, Count Blank, Count Non Blank, Min, Max, First, Last, Average (excludes Nulls), Median (two middle values averaged), Mode (smallest of the most frequent), Std Dev, Variance, Percentile, Product, Concatenate (start, separator default `,`, end; escapes `\n \t \r \s`; *observed*: an empty `<Separator />` means no separator), Longest, Shortest, and "Ignore 0's" variants (XML `AvgNo0`: the action over non-zero values). No Group By: one row for the whole input; zero input rows give **no row** (Count Records gives 0). Sum of only Nulls: Null (UNCONFIRMED). Output name: the saved `rename`, else `<Action>_<Field>` (UNCONFIRMED beyond Sum). Output field order follows the actions list. Group output order: key order on the original Engine (UNCONFIRMED). The Null group's place in that order is not documented (the full edition put it last). Std Dev and Variance: sample (n-1) is assumed, not documented: declare. Per-action rules: [tool-recipes.md](tool-recipes.md#summarize-cross-tab-transpose).

**Cross Tab.** Header values that differ only by case are the same column; special characters become `_` (unless AMP's "Retain Special Characters" is set). Methods other than Sum/First/Last alone prefix the column (`AVG_`, `SUM_`, `COUNT_`). New columns in dictionary order (*observed* in all 21 public Cross Tab tools). Missing cells are Null, not 0 (*observed*).

**Transpose.** Key fields repeated; each selected data field becomes a row with `Name` (source column name) and `Value`, row by row (row-major).

**Multi-Row Formula.** Updates or creates one field. `[Row-1:Field]` / `[Row+1:Field]` read neighbouring rows; rows that do not exist are "0 or Empty" (default: 0 for numbers, "" for text), Null, or the nearest row. Optional Group By restarts per group, input order kept. Whether `[Row-1:Field]` sees the newly computed value when updating an existing field is UNCONFIRMED; running-total formulas assume it does.

**Multi-Field Formula.** One expression applied to each selected field (`[_CurrentField_]`, `[_CurrentFieldName_]`, `[_CurrentFieldType_]`); "Copy Output Fields and Add" with a prefix or suffix makes new columns, otherwise it updates in place; "Change Output Type" sets type and size.

**Record ID.** Name, start value (commonly `RecordID`, 1), type numeric or String (zero-padded to its size), first or last column, optional Group By restart.

**Running Total.** Cumulative sum per selected field, new column `RunTot_<field>`, optional Group By. Null handling UNCONFIRMED (the converter counted Null as 0).

**Tile.** Appends a tile number and a sequence number within the tile (names UNCONFIRMED; commonly `Tile_Num`, `Tile_SequenceNum`). Methods: Equal Sum, Equal Records (optional sort: numbers descending, others ascending), Smart Tile (standard-deviation bands), Unique Value, Manual cutoffs.

**Data Cleansing.** Remove Null rows / columns only when Null in every column / row (empty strings do not count). Replace Nulls with blanks (text) and 0 (numbers): both on by default. Leading/trailing whitespace removal on by default; options for tabs, line breaks and duplicate whitespace (collapsed to one space), all whitespace, letters, numbers, punctuation; Modify Case. String options touch string fields only.

**Find Replace.** F is the table to update, R the lookup. Find: beginning of field, any part, or entire field; case-sensitive unless "Case Insensitive Find"; optional whole word. Replace found text, or append fields from R.

**Text To Columns.** Each delimiter character splits on its own (escapes `\t \n \s`). Split to columns: N columns named root + 1..N, extra text left in the last column (or dropped, or error). Split to rows: one row per piece. *Observed*: split-to-rows tools save no `ErrorHandling` / `RootName` element. Ignore-delimiters-in-quotes options are bits of `Flags` (8 probably means single quotes, UNCONFIRMED).

**RegEx tool.** Case-insensitive by default. Parse (one column per group), Replace (with "Copy Unmatched Text"), Tokenize (to columns or rows; keeps the group if there is one), Match (adds a 1/0 column; whole-string match UNCONFIRMED).

**DateTime tool.** Date to string or string to date; default output field `DateTime_Out`. Formats in pattern style (`yyyy`, `MM`, `dd`, `HH`, `mm`, `ss`, `Mon`, `Month`, `day`) or `%` style, never mixed. Unparseable input: Null (UNCONFIRMED for the tool).

**Generate Rows.** Init expression, condition, loop expression; rows generated while the condition is true; a loop expression that leaves the value unchanged is an error.

**Count Records.** One row, `Count`, 0 for empty input.

**Dynamic Rename.** First-row names (a Null gives `Field_(n+1)`), add/remove prefix or suffix, names from the right input's rows or metadata, formula mode.

**Dynamic Input.** Read a list of sources (change file name, path, prefix or suffix) and union them by name; or modify a SQL query per row (replace a string, update a WHERE clause, a stored procedure). All files should share a schema.

**Run Command.** Write source, run the program in the workflow's directory, read results.

**Python tool.** `from ayx import Alteryx`; `Alteryx.read("#1")` returns a DataFrame (inputs 1-based); `Alteryx.write(df, n)` with n from 1 to 5; `Package.installPackages` installs packages.

**R tool.** `read.Alteryx("#1", mode="data.frame")`, `write.Alteryx(data, n)`.

**In-Database.** Formula In-DB and the custom Filter In-DB are native SQL of the database, not the Alteryx language. Filter In-DB F excludes rows where the condition is NULL (three-valued logic). Data Stream Out may sort before streaming; otherwise order is not guaranteed. Write Data In-DB modes: append, delete and append, overwrite (drop), create, temporary, update, delete, merge.

**Input Data / Output Data.** Duplicate input column names: `A1` becomes `A1_2`, `A2` becomes `A3`, `A22` becomes `A22_2`, `age` becomes `age2`. CSV options: delimiter (`\0` means none: one field per line), first row has names, field length (text truncated to it, commonly 254), start line, quote handling, code page. Record Limit (0 = all). Output database options: Create New Table, Append Existing, Delete Data and Append, Overwrite Table (Drop), Update (warn / error on failure), Update; Insert if New (need the primary key). Excel output: Create New Sheet, Append, Overwrite Sheet or Range, Overwrite File. "Take File/Table Name From Field" writes one file per value. Saved connections store passwords as `__EncPwd__`: never copy them.

**Pearson Correlation** (*observed*): counts Null as 0 (a public challenge's saved answer matches only that reading).

**Output Data `Disable`.** An Output Data tool saved with `Disable` True (or a workflow with "Disable All Tools that Write Output") writes nothing; the records still flow on.

**Union In-DB** matches fields by name; SQL `UNION ALL` matches by position, so the compiled query must list the columns in one order.
