# Alteryx Designer semantics reference (for an Alteryx -> pandas/Dagster converter)

Compiled 2026-12-14 from the official Designer help ("current" docs, `help.alteryx.com/designer/current/en/...`;
the page content references 2025.x-2026.4 releases). Every claim carries a source tag. The tags resolve to the
URLs listed below. All of these are official help.alteryx.com pages. Statements are paraphrased. Quotes are kept to one short quote per section.

**Alteryx Community could not be read.** Every community.alteryx.com URL, Tool Mastery KB articles
included, returned HTTP 403 (Cloudflare challenge) to both curl and WebFetch. So there are **no Community
secondary sources** in this file. A few items list what web-search snippets *suggested* Community threads say.
Those are marked UNCONFIRMED and should not be relied on.

**UNCONFIRMED** = I could not find the claim in the official docs. Test it in Designer before you encode it.

**Engine caveat (applies to every order-related claim).** The docs describe two engines: the original
single-threaded Engine and AMP, which is multi-threaded. AMP can change output record order for many tools. See [AMPDIFF] and §5.0.

## Source tags

| Tag | URL |
|---|---|
| OPS | https://help.alteryx.com/designer/current/en/functions/operators.html |
| NULL | https://help.alteryx.com/designer/current/en/functions/operators/null-handling.html |
| STR | https://help.alteryx.com/designer/current/en/functions/string-functions.html |
| MATH | https://help.alteryx.com/designer/current/en/functions/math-functions.html |
| COND | https://help.alteryx.com/designer/current/en/functions/conditional-functions.html |
| MINMAX | https://help.alteryx.com/designer/current/en/functions/min-max-functions.html |
| CONV | https://help.alteryx.com/designer/current/en/functions/conversion-functions.html |
| TEST | https://help.alteryx.com/designer/current/en/functions/test-functions.html |
| DT | https://help.alteryx.com/designer/current/en/functions/datetime-functions.html |
| FILTER | https://help.alteryx.com/designer/current/en/tools/preparation/filter-tool.html |
| JOIN | https://help.alteryx.com/designer/current/en/tools/join/join-tool.html |
| JOINM | https://help.alteryx.com/designer/current/en/tools/join/join-multiple-tool.html |
| UNION | https://help.alteryx.com/designer/current/en/tools/join/union-tool.html |
| APPEND | https://help.alteryx.com/designer/current/en/tools/join/append-fields-tool.html |
| UNIQUE | https://help.alteryx.com/designer/current/en/tools/preparation/unique-tool.html |
| SORT | https://help.alteryx.com/designer/current/en/tools/preparation/sort-tool.html |
| SAMPLE | https://help.alteryx.com/designer/current/en/tools/preparation/sample-tool.html |
| SUMM | https://help.alteryx.com/designer/current/en/tools/transform/summarize-tool.html |
| SUMMP | https://help.alteryx.com/designer/current/en/tools/transform/summarize-tool/summary-processes.html |
| XTAB | https://help.alteryx.com/designer/current/en/tools/transform/cross-tab-tool.html |
| TRANS | https://help.alteryx.com/designer/current/en/tools/transform/transpose-tool.html |
| MROW | https://help.alteryx.com/designer/current/en/tools/preparation/multi-row-formula-tool.html |
| MFIELD | https://help.alteryx.com/designer/current/en/tools/preparation/multi-field-formula-tool.html |
| RECID | https://help.alteryx.com/designer/current/en/tools/preparation/record-id-tool.html |
| RUNTOT | https://help.alteryx.com/designer/current/en/tools/transform/running-total-tool.html |
| TILE | https://help.alteryx.com/designer/current/en/tools/preparation/tile-tool.html |
| MFBIN | https://help.alteryx.com/designer/current/en/tools/preparation/multi-field-binning-tool.html |
| CLEANSE | https://help.alteryx.com/designer/current/en/tools/preparation/data-cleansing-tool.html |
| FINDREP | https://help.alteryx.com/designer/current/en/tools/join/find-replace-tool.html |
| T2C | https://help.alteryx.com/designer/current/en/tools/parse/text-to-columns-tool.html |
| REGEXT | https://help.alteryx.com/designer/current/en/tools/parse/regex-tool.html |
| DTTOOL | https://help.alteryx.com/designer/current/en/tools/parse/datetime-tool.html |
| GENROWS | https://help.alteryx.com/designer/current/en/tools/preparation/generate-rows-tool.html |
| SELECT | https://help.alteryx.com/designer/current/en/tools/preparation/select-tool.html |
| FORMULA | https://help.alteryx.com/designer/current/en/tools/preparation/formula-tool.html |
| COUNT | https://help.alteryx.com/designer/current/en/tools/transform/count-records-tool.html |
| DATEF | https://help.alteryx.com/designer/current/en/tools/preparation/date-filter-tool.html |
| DYNREN | https://help.alteryx.com/designer/current/en/tools/developer/dynamic-rename-tool.html |
| DYNIN | https://help.alteryx.com/designer/current/en/tools/developer/dynamic-input-tool.html |
| RUNCMD | https://help.alteryx.com/designer/current/en/tools/developer/run-command-tool.html |
| PY | https://help.alteryx.com/designer/current/en/tools/developer/python-tool.html |
| PYFN | https://help.alteryx.com/designer/current/en/tools/developer/python-tool/alteryx-python-functions.html |
| RTOOL | https://help.alteryx.com/designer/current/en/tools/developer/r-tool.html |
| CONNDB | https://help.alteryx.com/designer/current/en/tools/in-database/connect-in-db-tool.html |
| FILTDB | https://help.alteryx.com/designer/current/en/tools/in-database/filter-in-db-tool.html |
| FORMDB | https://help.alteryx.com/designer/current/en/tools/in-database/formula-in-db-tool.html |
| DSIN | https://help.alteryx.com/designer/current/en/tools/in-database/data-stream-in-tool.html |
| DSOUT | https://help.alteryx.com/designer/current/en/tools/in-database/data-stream-out-tool.html |
| WRITEDB | https://help.alteryx.com/designer/current/en/tools/in-database/write-data-in-db-tool.html |
| INPUT | https://help.alteryx.com/designer/current/en/tools/in-out-tools/input-data-tool.html |
| OUTPUT | https://help.alteryx.com/designer/current/en/tools/in-out-tools/output-data-tool.html |
| FFO | https://help.alteryx.com/designer/current/en/file-types-support/file-format-options.html |
| TYPES | https://help.alteryx.com/designer/current/en/file-types-support/data-types.html |
| YXDB | https://help.alteryx.com/designer/current/en/data-sources/alteryx-database-file-format.html |
| ODBC | https://help.alteryx.com/designer/current/en/data-sources/odbc-and-oledb-database-connections.html |
| AMPDIFF | https://help.alteryx.com/designer/current/en/workflows/alteryx-amp-engine/alteryx-engine-and-amp--main-differences.html |
| COMPAT | https://help.alteryx.com/designer/current/en/workflows/alteryx-amp-engine/engine-compatibility-mode.html |
| WXML | https://help.alteryx.com/designer/current/en/tools/parse/workflow-xml-parser-tool.html |
| FAQ | https://help.alteryx.com/designer/current/en/get-started/troubleshooting-and-faq.html |
| SECAPP | https://help.alteryx.com/server/current/en/best-practices/security-best-practices/secure-the-application-layer.html |

---

## 1. Formula language operators

- **Case sensitivity of comparisons.** `==`, `=`, `!=`, `<`, `>`, `<=` and `>=` on strings ignore case. The doc's
  examples are that both `'A'<'b'` and `'a'<'B'` hold. [OPS] Quote: "== and all comparison operators on strings ignore case differences". [OPS]
  - pandas impact: string `==` needs casefold on both sides, and string ordering needs a case-insensitive
    key. The exact collation for non-ASCII text is UNCONFIRMED.
  - Case-sensitive equality is available through `EqualStrings(a,b)`. [TEST]
- **Equality operators.** `=` and `==` are both accepted. [OPS]
- **Precedence.** From high to low: `* /`, then `+ -`, then `<= < >= > IN NOT`, then `= !=`, then `&& AND || OR`. [OPS]
  - The doc says AND and OR do *not* follow normal precedence and evaluate left to right. Its example: `C||A&&B` is evaluated as `(C||B)&&A`. [OPS]
  - pandas impact: a converter has to parse AND/OR as one left-associative level, **not** AND binding tighter than OR.
- **Division.** `/` always returns a double. `7/2` is 3.5 (inferred), and `6/3` returns the double 2. [OPS]
- **Integer arithmetic.** `+`, `-` and `*` operate in Int64 when both arguments are Int64 and the result is in range. [OPS]
- **Null arithmetic.** A number plus Null is Null, for example `1 + Null() == Null()`. [NULL]
- **String concatenation with Null.** `+` concatenates strings. [OPS] A string plus Null returns the string, so the Null acts as empty. [NULL]
- **Null in comparisons.** [NULL]
  - `1 > Null`, `1 < Null` and `1 == Null` are all False. `1 != Null` is True. The same holds for `0`.
  - `Null == Null` is True and `Null != Null` is False. Both `Null < Null` and `Null > Null` are False.
  - `<=` and `>=` are True only when **both** sides are Null.
  - The same rules apply to numbers and strings. [NULL]
  - pandas impact: this is a two-valued logic. Comparisons never return Null, which differs from SQL and from pandas NA propagation.
- **AND / OR / NOT with a Null operand.** The docs describe them only for Boolean True/False operands. [OPS] Their Null behaviour is UNCONFIRMED.
- **IsNull(v).** Returns True only when v is Null. [TEST]
- **IsEmpty(v).** Returns True when v is Null or `""`. [TEST]
- **Null() function.** It is the way to produce a Null value. [TEST]
- **IN / NOT IN.** `value IN (...)` and `value NOT IN (...)` are supported. [OPS] Whether IN uses case-insensitive string matching is UNCONFIRMED.

## 2. String functions

**Indexing convention.** Positions are 0-based: in "record", the "c" is at position 2. Length counts from 1. [STR]

- **Contains(String, Target, CaseInsensitive=1).** Case-**insensitive** by default. `Contains('123ABC','abc')` is True, and passing `0` makes it case-sensitive. [STR]
- **StartsWith and EndsWith(String, Target, CaseInsensitive=1).** Same convention, case-insensitive by default. [STR]
- **FindString(String, Target).** **Case-sensitive.** Returns the 0-based index of the first occurrence, or -1 if there is none. [STR]
- **FindNth(String, Target, n).**
  - Case-sensitive, with a 0-based result and -1 when not found. A non-integer n is rounded.
  - n of 0 or less returns -1. A Null target returns -1.
  - A non-string first argument is an error. [STR]
- **Substring(s, start, length).** `start` is 0-based and `length` is optional. `Substring("949-222-4356",4,6)` returns "222-43". [STR]
  - Behaviour when start or length is out of range is UNCONFIRMED.
- **Left and Right(s, len).** If len is below 0 or greater than the length, the string is returned unchanged. [STR]
- **Length(s).** Returns the character count. [STR] Length of Null is UNCONFIRMED.
- **Trim, TrimLeft and TrimRight(s, y).** `y` is optional and defaults to whitespace. [STR]
  - `y` is a *set* of characters, not a substring, and order does not matter. `Trim("!see instructions!!!","!")` gives "see instructions". [STR]
- **PadLeft and PadRight(s, len, char).** Pad to `len`. If `char` is longer than one character, only its first character is used. [STR]
  - Behaviour when s is already longer than len is UNCONFIRMED.
- **Replace(s, target, replacement).** Replaces every occurrence. [STR] Its case sensitivity is not stated, so UNCONFIRMED.
- **ReplaceFirst(s, target, replacement).** Replaces the first occurrence only. [STR] Case sensitivity is UNCONFIRMED.
- **ReplaceChar(s, y, z).** Every character of s that is in the *set* y becomes the first character of z. [STR]
  - If z is empty, matching characters are removed. `ReplaceChar("@a#b%c","@,#,%","_")` gives "_a_b_c". [STR]
- **Uppercase, LowerCase, TitleCase.** Plain case conversions, for example `TitleCase("john smith")` gives "John Smith". [STR]
  - TitleCase rules for apostrophes and mixed case are UNCONFIRMED.
- **GetWord(s, n).** Returns the 0-based nth word. Words are separated by space, tab, CR or newline, and runs of delimiters count as one. [STR]
  - Out-of-range n is UNCONFIRMED.
- **CountWords(s).** Words are "separated by a space". `CountWords("Basic Variables Age:Female (Pop)Age 1")` is 5. [STR]
- **GetLeft, GetRight and GetPart(s, delims[, index]).**
  - The delimiter string is a *set of characters*, any one of which splits the string. Delimiters are case-sensitive. [STR]
  - GetPart's index is 0-based. [STR]
- **ToNumber(x, [bIgnoreErrors=0], [keepNulls=0], [decimalSeparator="."]).** [CONV]
  - Parses from the start and stops at the first non-numeric character. "2022 June" gives 2022, "June 2022" gives 0 (or Null), and "6/1/2022" gives 6. [CONV]
  - Thousands separators (space, comma, period, apostrophe) before the decimal separator are removed, so "2022 5:00:00" gives 20225. [CONV]
  - Defaults: non-numeric input, **including Null**, returns **0** and a conversion error is reported. `keepNulls=1` returns Null instead. `bIgnoreErrors=1` suppresses the message. [CONV]
  - Returns an Int64 when the string looks like an in-range integer, otherwise a double. [CONV]
- **ToString(x, [numDec], [addThousandsSeparator=0], [decimalSeparator="."]).** `ToString(10.4,2)` gives "10.40". numDec has a maximum of 100. [CONV]
  - The thousands-separator argument can be 1 or a literal separator character. Int64 is converted without precision loss. [CONV]
  - The rounding mode used when numDec truncates digits is UNCONFIRMED.
- **REGEX_Match(s, pattern, icase).** Must match the **whole string**: "from the first character to the end". Use `.*` for a partial match. [STR]
  - Default `icase=1`, which means **case-insensitive**. `0` makes it case-sensitive. [STR]
  - The doc example shows the True result as `-1`. [STR]
- **REGEX_Replace(s, pattern, replace, icase).** Replaces **all** matches. Default `icase=1` (case-insensitive). [STR]
  - Groups are written `$1`. [STR]
  - The RegEx tool docs point to Boost/Perl syntax. [REGEXT]
- **REGEX_CountMatches(s, pattern, icase).** Default icase=1 (case-insensitive). [STR]
- **[[:punct:]] differs between engines.** Under AMP, `$ + < = > ^ | ~` are not punctuation. [AMPDIFF]
- **Null input to most string functions.** UNCONFIRMED. One stated exception: FindNth with a Null target returns -1. [STR]

## 3. Math, conditional, min/max

- **Round(x, mult).** Rounds to the nearest **multiple** of `mult`, not to a number of decimals. [MATH]
  - Examples: `Round(55.34, 2)` gives 56, `Round(1.227, 0.01)` gives 1.23, and `Round(1.25, 0.1)` gives 1.3.
  - Ties are half away from zero, **except** that when x/mult is negative and exactly .5, it rounds *up* (toward +infinity). So `Round(-1.5,1)` is -1, `Round(-25,10)` is -20 and `Round(-15,10)` is -10. [MATH]
  - Negative mult: `Round(-25,-10)` is -30 and `Round(15,-10)` is 10. [MATH]
  - pandas impact: this is not Python's banker's rounding. Implement it as `floor(x/mult + 0.5) * mult`. That formula agrees with every example above, but it is my inference.
- **CEIL and FLOOR(x, [mult]).** Round to a multiple, and mult must be greater than 0. [MATH]
  - Without mult the result is an integer: Int64 if in range, else double. [MATH]
  - Null in any parameter gives Null. [MATH]
- **Mod(n, d).** An integer operation, so decimals are truncated. The sign of the result follows **n**: `MOD(-6,4)` is -2 and `MOD(6,-4)` is 2. [MATH]
  - `MOD(6,.4)` returns Null, because the divisor truncates to 0. [MATH]
  - pandas impact: Python `%` follows the divisor's sign. Use `math.fmod` on truncated integers instead.
- **POW(x, e), ABS(x).** Standard. [MATH]
- **Average(n1, ...).** Treats Null as **0**. [MATH]
- **AverageNonNull(...).** Excludes Nulls, and returns Null if all inputs are Null. [MATH]
- **Min and Max(v0, ...) with Null arguments.** UNCONFIRMED: the docs do not say. MinIDX and MaxIDX return a 0-based index. [MINMAX]
- **BETWEEN(x, min, max).** Inclusive, and case-blind for strings. [MINMAX]
- **Bound(x, min, max).** Clamps x to the range. [MINMAX]
- **IF c THEN t ELSEIF c2 THEN t2 ELSE f ENDIF, and IIF(bool, x, y).** Documented only for a True/False condition. [COND]
  - The result for a **Null condition** is UNCONFIRMED.
- **Switch(Value, Default, Case1, Result1, ...).** Returns the Result of the matching Case, otherwise Default. [COND]
  - The example returns Default (Null) for an unlisted value. [COND]
  - Whether case matching is case-insensitive (like `==`) is UNCONFIRMED.
- **Median(...)** works over unsorted values. [MATH]
- **SmartRound(x)** uses a dynamic multiple. [MATH] Exact rules UNCONFIRMED.

## 4. Date/time

- **Canonical format.** Alteryx represents date-times as `YYYY-MM-DD HH:MM:SS`, with optional `.fff`
  fractional digits up to 18. A value in any other format is read as a string. [DT]
- **Data types.** [TYPES]
  - Date is a 10-character `yyyy-mm-dd`.
  - Time is `HH:MM:SS`, with up to 18 fractional digits.
  - DateTime is a 19-character `yyyy-mm-dd HH:MM:SS`, with up to 38 characters including precision.
  - Supported years are 1400 to 9999, in the Gregorian calendar. [DT]
- **DateTimeAdd(dt, i, u).**
  - A fractional i is truncated, so you cannot add "1.5 hours". [DT]
  - Adding months clamps to the end of the month: 2016-01-30 plus 1 month is 2016-02-29. [DT]
  - Adding does not change smaller units, and DST is ignored. [DT]
- **Unit keywords** (DateTimeAdd, DateTimeDiff, DateTimeTrim). Case-insensitive, with prefixes accepted. [DT]
  - `yea`..`years`, `mon`..`months`, `day`/`days`, `hou`..`hours`, `min`..`minutes`, `sec`..`seconds`.
  - Sub-second units: `ds`=1, `cs`=2, `ms`/`msec`/`milliseconds`=3, `us`=6, `ns`=9, `ps`=12, `fs`=15, `as`=18 digits. A bare number gives that many fractional digits.
- **DateTimeDiff(dt1, dt2, u).** Computes dt1 - dt2 as an integer. [DT]
  - Day, hour, minute and second results are computed precisely and then **truncated**, not rounded. `'00:59:59'` minus `'00:00:00'` in hours is 0. [DT]
  - Months and years count only when the end day-of-month reaches the start day-of-month, ignoring time of day. 2016-02-14 minus 2016-01-15 is 0 months, and 2017-02-28 minus 2016-02-29 is 11 months. [DT]
- **DateTimeFormat(dt, f, [lang], [tz]).** Output is a String. If the format carries less precision than the value, it truncates. [DT]
  - When lang is omitted, English is used. [DT]
- **DateTimeParse(string, f, [lang], [tz]).** Returns `YYYY-MM-DD HH:MM:SS`. Extra precision in the input is dropped. [DT]
  - A mismatched separator returns Null **plus a warning**. [DT]
  - `/` and `-` are interchangeable on input. Other separators must match exactly, and any run of whitespace matches a space. [DT]
- **Format specifiers** (case-sensitive): [DT]
  - `%Y` outputs 4 digits. On input it accepts 2 or 4 digits, mapping 2 digits into current year -66 .. +33.
  - `%y` outputs 2 digits. On input it reads **up to 4 digits** with the same window, so `%y%m%d` on "170522" misparses.
  - `%m` is the month 01-12, and input accepts 1 or 2 digits.
  - `%d` is the day 01-31, with 1 or 2 digits on input. `%e` is the day with space padding.
  - `%b`/`%h` is the abbreviated month and `%B` the full month. Input accepts any valid abbreviation, for example "SEPT.".
  - `%a` and `%A` are the weekday name. On input it is not checked against the date.
  - `%H` is 00-23 and `%I` is 01-12; `%I` must be followed by `%p` or `%P` (AM/PM, case-blind on input). `%k` is the space-padded 24-hour hour.
  - `%M` is minutes and `%S` seconds. `%1`..`%18` are fractional-second digits. `%T` = `%H:%M:%S`.
  - `%j` is day-of-year, three digits. `%z` is the offset and `%Z` the zone name; both are supported on input.
  - Output only, not supported on input: `%U`, `%W`, `%u`, `%w`, `%c`, `%C`, `%D`, `%x`, `%l`, `%n`, `%t`.
  - `%X` is 12-hour time with AM/PM.
- **DateTimeNow([tz]).** Returns the current date-time to the second. [DT]
- **DateTimeToday().** Returns a **Date** with no time. Wrap it in `ToDateTime()` to get midnight. [DT]
- **DateTimeStart().** Returns the workflow start time. [DT]
- **DateTimeFirstOfMonth().** Returns the first day of the current month at midnight. [DT]
- **DateTimeLastOfMonth().** Returns the last day of the current month at 23:59:59. [DT]
- **DateTimeTrim(dt, t).** Truncates and never rounds. [DT]
  - `t` can be `year`, `month`/`firstofmonth`, `lastofmonth` (23:59:59 on the last day), `day`, `hour`, `minute`, `seconds`, or a precision.
- **DateTimeYear, DateTimeMonth, DateTimeDay, DateTimeHour, DateTimeMinutes, DateTimeSeconds.** Numeric parts of a date-time. [DT]
  - Invalid input such as `DateTimeMonth("11:43:23")` returns Null. [DT]
  - A date with no time has hour 0. [DT]
  - DateTimeSeconds includes the fractional part. [DT]
- **ToDate and ToDateTime.** A number is read as days since 1899-12-30, Excel style. [DT]
- **Time zones.** Unless a tz argument is given, conversions use the system time zone or the workflow's runtime time zone. DST is not modelled in Add or Diff. [DT]

## 5. Tools

### 5.0 Record order: engine matters

- **AMP order differences.** AMP processes records in parallel 4 MB packets, so output order can differ. [AMPDIFF]
  - Tools listed as possibly ordering differently: Cross Tab, Data Cleansing (when removing null rows), Join, Join Multiple, Multi-Row Formula, Running Total, Sort (dictionary order with special characters), Summarize (Group By), Tile, Union and Unique. [AMPDIFF]
- **Original Engine Join.** It is a **sort-merge**, so J output "always" comes **sorted by the join key**. AMP uses a hash join and outputs in arbitrary order. [AMPDIFF]
- **Engine Compatibility Mode.** Restores near-original-Engine order. [COMPAT] It affects:
  - Join and Join Multiple (by field), Multi-Row Formula (Group By), Running Total (Group By), Sample (Group by), Summarize (Group By), Tile (Group by), Unique, Cross Tab, and Data Cleansing (null rows). [COMPAT]
- **Workflow XML flags.** `RunE2` and `Properties/RunWithE2` mean AMP is on. `Properties/SortedGrouping` means Engine Compatibility Mode. [WXML]
- **Implication: Group By outputs are sorted by key on the original Engine.** The docs never state this for Summarize. It is implied by the "sorted grouping" naming and by the Unique docs (below), but remains UNCONFIRMED for Summarize, Cross Tab and Running Total.

### Filter

- **Anchors.** Rows that meet the condition go to T. Rows that "do not meet" it go to F. [FILTER]
- **Null condition.** The routing of a condition that evaluates to Null is not stated, so UNCONFIRMED.
  - Comparisons with Null evaluate to False rather than Null [NULL], so most Null-field cases go to F.
- **Basic filter operators.** [FILTER]
  - `=`, `!=`, `>`, `>=`, `<` and `<=` apply to numbers and dates. Strings use Equals and Does not equal.
  - Also available: Is null, Is not null, Comes before, Comes after, Contains, Does not contain ("case sensitive"), Is empty (Null or ""), Is not empty, Is true, Is false ("Value is not true"), and date ranges.
  - Case sensitivity of the basic **Contains** and **Equals** is not stated, so UNCONFIRMED.
- **Custom filter.** Takes a full formula expression. [FILTER]
- **Floating-point equality caveat.** A double filter `[Value] > 2` can pass values that display as 2. [FAQ]

### Join

- **Modes.** Join by Record Position, or by Specific Field. Multiple key fields are allowed, one per grid row. [JOIN]
- **Anchors.** [JOIN]
  - L holds left rows that did not join, J holds joined rows, and R holds right rows that did not join.
  - Outer joins are built by unioning J with L and/or R, connecting J first to establish the schema.
- **Type restrictions on keys.** [JOIN]
  - Strings join only to strings and numerics only to numerics.
  - DateTime joins only to its exact type. Double joins are discouraged.
  - Spatial and blob fields cannot be joined.
- **Do Null keys match each other?** UNCONFIRMED in the official docs.
  - Web-search snippets of Community threads (not readable, 403) claim nulls do match each other in Designer Desktop.
- **Is key comparison case-sensitive?** UNCONFIRMED.
- **Duplicate field naming ("Right_" prefix).** Not stated in the official docs, so UNCONFIRMED.
  - Community snippets (unreadable) claim the right-side duplicate is renamed `Right_<name>`.
  - The docs do describe the embedded select grid with Rename, Add/Remove Prefix and "Deselect Duplicate Columns". [JOIN]
  - Observed in saved workflows (WC240's Poll-Iteration macro): the grid lists `Right_<name>` for every right field, but the saved Join output MetaInfo names `Right_RecordID` and `Right_Name` plainly `RecordID` and `Name` when their left fields are deselected. So the prefix only stays while the name still clashes. `rt.join` does this.
- **J output order.** Sorted by key on the original Engine, arbitrary on AMP. [AMPDIFF]
- **Join by record position.** The docs say only that it pairs rows by position. [JOIN] Behaviour with unequal lengths is UNCONFIRMED.
- **Order of rows after a Join.** The docs warn a Join can change record order. [DYNREN]

### Join Multiple

- **Default join.** A **full outer join** by default. [JOINM]
- **"Only Output Records that Join from All Inputs".** When checked, the result is an inner join. When unchecked, unmatched rows get NULLs. [JOINM]
- **Cartesian handling.** Options are Allow all, Warn on more than 16 records, or Error on more than 16 records. [JOINM]
- **Join by record position.** Also supported. [JOINM]
- **Naming of duplicate fields (e.g. `Input_#2_` prefix).** Not in the docs. Observed in saved workflows (Alteryx Server Usage Report macros): the select grid names every field `Input_#<n>_<field>`, with `n` the input's connection number, and a clashing field of input 2..n keeps that name unless renamed (`Input_#2_CollectionId` saved as its own rename). The saved output names match a grid applied this way.

### Union

- **Modes.** Auto configure by name (default), Auto configure by position, or Manually configure. [UNION]
- **When fields differ.** [UNION]
  - Error, Warning or Ignore.
  - Then either Output All Fields, where missing columns are Null-filled, or Output Common Subset.
- **Output column names.** Taken from the input whose **connection name** sorts first, which is `#1` by default. [UNION]
- **Output row order.** The docs say it "often corresponds" to the order inputs were connected, "but might vary". [UNION]
  - "Set a Specific Output Order" forces the order. [UNION]
- **By-name case sensitivity.** Whether "Amount" and "amount" match by name is UNCONFIRMED.

### Append Fields

- **Behaviour.** A Cartesian product of Target (T) by Source (S). For example, 16 x 5 rows gives 80 rows. [APPEND]
- **Size guard.** Allow all, Warn when **S has more than 16 records**, or Error when S has more than 16. [APPEND]
- **Field-name conflicts.** Handled by the embedded select grid, which has rename and deselect options. [APPEND] Automatic naming of conflicts is UNCONFIRMED.
- **Output row order.** UNCONFIRMED.

### Unique

- **Grouping and sort.** Groups on the selected columns **and sorts on those fields**. [UNIQUE]
- **Anchors.** U gets "the first record of each group". D gets the remaining records of each group. [UNIQUE]
- **Example output order.** The doc's U output is in alphabetical key order (Amy, Constanti, Danielle...), not input order. [UNIQUE] AMP may differ. [AMPDIFF]
- **Advice.** The docs recommend a Sort tool before Unique, with "Use Dictionary Order" unchecked, to control which record is kept. [UNIQUE]
- **Case sensitivity.** UNCONFIRMED. The Cross Tab docs explicitly say case is merged, while the Summarize docs say case is kept. Unique says nothing.

### Sort

- **Algorithm.** Stable. Records with equal keys keep their input order. [SORT]
- **Dictionary order.** On by default for English, French, German, Italian, Portuguese and Spanish. [SORT]
  - Lowercase comes before the uppercase equivalent.
  - Numeric strings sort numerically (1, 2, 3, 10, 100).
  - Punctuation is grouped before other values.
- **Unicode code point order.** Uppercase before lowercase, numeric strings character by character (1, 10, 100, 11...), and punctuation by ASCII value. [SORT]
- **Null placement.** UNCONFIRMED.

### Sample

- **Methods.** [SAMPLE]
  - First N rows, Last N rows, Skip first N rows.
  - 1 of every N rows: the first row of each block of N.
  - 1 in N chance: independent random selection per row, so the count is approximate.
  - First N% of rows: the tool makes two passes.
- **Group by.** Optional. Applies N per group. [SAMPLE]
- **Random seed.** UNCONFIRMED.

### Summarize

- **Actions.** [SUMM][SUMMP]
  - Group By, Sum, Count (all records), Count Non Null, Count Distinct, Count Distinct Non Null, Count Null, Min, Max.
  - First and Last, by record position.
  - Numeric: Average (**excludes nulls**), Product, Percentile (default 50%), Median (the two middle values are averaged), Mode (the smallest of the most frequent values), Std Dev, Variance, plus "Ignore 0's" variants.
  - String: Count Blank, Count Non Blank, Concatenate (start, separator default `,`, end; escapes `\n \t \r \s`), Concatenate Distinct (AMP only, case-sensitive), Longest, Shortest, Mode.
  - Finance: NPV, XNPV, IRR, XIRR, MIRR, MXIRR. Spatial and report actions also exist.
- **Group By is case-sensitive.** The doc says "ARVADA and Arvada appear as separate values". [SUMM]
- **No Group By.** The whole input is summarized into one row. [SUMM]
- **Zero input rows.** Count Records returns 0 where "the Summarize tool doesn't". That implies Summarize emits no row for empty input. [COUNT]
- **Nulls in Sum, Min, Max, Std Dev.** UNCONFIRMED. Only Average (excludes nulls) and the explicit Count variants are documented.
- **Output naming.** The doc example shows field `Spend` with action Sum producing **`Sum_Spend`** (from the screenshot on [SUMM]). The general `<Action>_<Field>` rule is inferred and UNCONFIRMED for other actions.
- **Output field order.** Follows the order of the Actions list. [SUMM]
- **Group output row order.** UNCONFIRMED. It is in the AMP and compatibility-mode lists, which implies sorted by key on the original Engine. [AMPDIFF][COMPAT]

### Cross Tab

- **Case-insensitive grouping.** Cells that differ only by capitalization "are treated as the same string". [XTAB]
- **Column header naming.** [XTAB]
  - On AMP, "Retain Special Characters in New Column Names" is optional.
  - When it is unchecked, special characters are replaced with `_`.
  - Behaviour of spaces and leading digits on the original Engine is UNCONFIRMED.
- **Method prefix.** When methods other than Sum, First or Last alone are chosen, an abbreviation is prepended: `AVG_`, `SUM_`, `COUNT_`. [XTAB]
- **Methods.** [XTAB]
  - String: Concatenate (with separator and field size, truncating with a warning), First, Last, Count Distinct with or without nulls.
  - Number: Sum, Average, Count with or without nulls, Count Distinct with or without nulls, Percent Row, Percent Column, Total Column, Total Row.
- **Limits.** At most 32,000 output columns. [XTAB]
- **New-column order.** Dictionary order (case-blind, digits compared as numbers). Not in the docs; **confirmed empirically**: all 21 Cross Tab tools in the public corpus saved output field lists (written by Alteryx on a run) in that order, including one whose headers 1..15 come in numeric, not text, order.
- **Group row order.** UNCONFIRMED. Possibly sorted on the original Engine; see §5.0.
- **Fill value for missing cells.** Null (empty), not 0. Not in the docs; supported by a public solution (Weekly Challenge 91) whose next tool replaces `IsEmpty([_CurrentField_])` cells after the Cross Tab.

### Transpose

- **Shape.** Key Columns are repeated. Each selected Data Column becomes a row with two output columns, **Name** (the source column name) and **Value**. [TRANS]
- **Missing columns.** Error, Warn or Ignore. [TRANS]
- **Value type conversion.** The type of the Value column when data columns have mixed types is UNCONFIRMED.

### Multi-Row Formula

- **Scope.** Updates one field per tool instance. [MROW]
- **Modes.** Update Existing Field, or Create New Field with type and size. [MROW]
- **Row references.** The Num Rows setting exposes `[Row-1:Field]`, `[Row+0:...]`, `[Row+1:...]`, and so on. [MROW]
- **Rows that don't exist.** Can be Null, "0 or Empty" (**default**), or "Closest Valid Row". [MROW]
- **Group By.** Optional. [MROW]
- **Does `[Row-1:Field]` see the newly computed value when updating an existing field?** UNCONFIRMED in the official docs.
  - Community thread snippets conflict, so test it in Designer. Running-total patterns usually assume it does.

### Multi-Field Formula

- **Field selection.** By type: Numeric, Text, SpatialObj, Bool, DateTime, Time or All. [MFIELD]
- **Placeholders.** `[_CurrentField_]`, `[_CurrentFieldName_]`, `[_CurrentFieldType_]`. [MFIELD]
- **"Copy Output Fields and Add".** Takes a Prefix or Suffix and creates new columns. When unchecked, the tool updates in place. [MFIELD]
  - The default prefix or suffix text is UNCONFIRMED.
- **"Change Output Type to".** Sets the output type and size. [MFIELD]

### Record ID

- **Column.** You set the Column Name and the Starting Value; the ID increments by 1 per record. [RECID]
- **Type.** Numeric or String. A String ID is zero-padded to its size. [RECID]
- **Position.** First Column or Last Column. [RECID]
- **Group by.** Optional. Restarts numbering per group. [RECID]
- **Default name, type and start value.** UNCONFIRMED. `RecordID`, Int32 and 1 are commonly seen.

### Running Total

- **Behaviour.** A cumulative sum per selected numeric field, with optional Group By. [RUNTOT]
- **Naming.** The text says new columns get a **`RunTot_`** prefix, and the second example table shows `RunTot_VALUE_1`. [RUNTOT]
  - The page's first example table shows `RunningTotal_VALUE`, so the page is inconsistent. Use `RunTot_` and verify.
- **Null handling.** UNCONFIRMED.

### Tile

- **Output fields.** Two are appended: a tile number and the sequence number within the tile. [TILE]
  - The exact names (`Tile_Num`, `Tile_SequenceNum`) are UNCONFIRMED for the Tile tool.
  - The Multi-Field Binning tool documents `FieldName_Tile_Num`. [MFBIN]
- **Methods.** [TILE]
  - Equal Sum: the sum is as equal as possible per tile without splitting a record. It has an optional sort field.
  - Equal Records: an optional "do not split tile on column". An optional sort sorts **descending for numbers and ascending otherwise**.
  - Smart Tile: standard-deviation bands (0 is the average band of -0.5..0.5, then 1, -1, and so on), with optional name or verbose-name columns.
  - Unique Value: one tile per unique combination. The table is auto-sorted unless "Leave Unsorted" is checked.
  - Manual: user-entered upper cutoffs, with no sorting.
  - Optional Group by.

### Data Cleansing

- **Remove Null Rows / Remove Null Columns.** Only removes rows or columns that are Null in **every** column or row. Empty strings do not count. [CLEANSE]
- **Replace Nulls.** With blanks (strings) and with 0 (numerics). Both options are **selected by default**. [CLEANSE]
- **Remove unwanted characters.** [CLEANSE]
  - Leading and trailing whitespace (**default on**).
  - Tabs, line breaks and duplicate whitespace, collapsed to a single space.
  - All whitespace.
  - Letters, including non-Latin.
  - Numbers.
  - Punctuation from the listed set `!"#$%&'()*+,\-./:;<=>?@[/]^_\`{|}~`.
- **Modify Case.** Upper, Lower or Title. [CLEANSE]
- **Scope.** String options apply only to string fields. The tool is not dynamic for unknown fields. [CLEANSE]
- **Order.** Case, Null replacement, letters, numbers, punctuation, inner whitespace, leading and trailing whitespace, all whitespace, each on the result of the one before (the stock macro's formulas).

### Find Replace

- **Inputs.** F is the table to update and R is the lookup table. [FINDREP]
- **Find modes.** Beginning of Field, Any Part of Field, or Entire Field. [FINDREP]
- **Options.** "Case Insensitive Find" is optional, so matching is case-sensitive unless checked. "Match Whole Word Only" is also available. [FINDREP]
- **Replace modes.** "Replace Found Text With Value", optionally with Replace Multiple Found Items for Any Part mode, or "Append Field(s) to Record". [FINDREP]
- **Several finds in one text.** One pass from left to right: a replaced part is not searched again (saved answers of public workflows).
- **The same find value twice in R.** UNCONFIRMED.

### Field names

- **Case.** A tool finds a field whatever the case of the name in its settings (observed: settings saying `Required` read `required`).
- **Repeats.** A new field whose name is taken is numbered: `Name_Matched2`, `RunTot_X_2`, `Field_15_2` (saved field lists of public workflows).

### Text To Columns

- **Delimiters.** Each character is a separate delimiter, so you cannot split on a word. Escapes `\t`, `\n`, `\s` are allowed. [T2C]
- **Split to columns.** [T2C]
  - Number of columns.
  - Extra characters: "Leave extra in last column", "Drop extra with warning", "Drop extra without warning", or Error.
  - Output names are the root name plus an increasing integer.
  - The default root name (the source field name) and whether numbering starts at 1 are UNCONFIRMED.
- **Split to rows.** Supported. [T2C] **How it is saved** (observed): no `SplitToRows` element is written. In all 59 Text To Columns tools of the public corpus, split to columns saves `ErrorHandling` and `RootName`, and split to rows saves neither (28 tools; e.g. delimiter `\n` with one field, which splits a downloaded file into lines). The converter decodes it that way; before this, every split-to-rows tool was split to columns.
- **Advanced options.** Ignore delimiters in quotes, single quotes, parentheses or brackets, and "Skip Empty Columns". [T2C] They are saved as bits of `Flags`, whose values are not documented. Observed values: 0 (90), 1 (3), 8 (2), 16 (2). One inference, UNCONFIRMED: in Packt `Import_World_Information` (Flags 8), the Multi-Field Formula's saved field list stops at column 15, and the 16th column appears only on rows with a comma inside single quotes (`'Constitutional Monarchy, Federation'`), so 8 is probably "ignore delimiters in single quotes". The converter applies no Flags bit and leaves a TODO.

### RegEx tool

- **Case Insensitive.** **Checked by default**. [REGEXT]
- **Methods.** [REGEXT]
  - Replace, with replacement text using marked groups and an option to "Copy Unmatched Text to Output".
  - Tokenize, to columns or rows. It matches what to *keep*, and returns only the group if there is one. Extra columns can be dropped with or without a warning, or raise an error. Names are the root name plus an integer.
  - Parse: one output column per marked group, with name, type and size.
  - Match: appends a column with **1 or 0**. The name is user-provided, and "Error if not Matched" is optional.
- **Default match column name.** (e.g. `<Field>_Matched`) UNCONFIRMED.
- **Match semantics.** Whether Match is full-string like REGEX_Match is UNCONFIRMED.
- **Regex syntax.** Alteryx uses Boost (Perl syntax). `rt.boost_re` translates what Python's `re` reads differently, for the RegEx tool and the REGEX_* functions: the word anchors `\<` and `\>` (Python reads a literal `<` `>`; a Packt workflow's Parse matched nothing until this), POSIX classes such as `[[:alpha:]]`, `\Q…\E` literal text, and `\h`. Other differences (Boost `\Z`, `\l`/`\u` classes, recursion) are not translated.

### DateTime tool

- **Directions.** Date/Time to string, or string to Date/Time. The default new column name is **`DateTime_Out`**. [DTTOOL]
- **Custom formats.** Either pattern style (`yyyy`, `MM`, `dd`, `HH`, `hh`, `mm`, `ss`, `fff`, `Mon`, `Month`, `day`, `dy`) or `%` style. The two cannot be mixed. `*` is a wildcard. [DTTOOL]
  - Note: this page documents both `HH` and `hh` as **24-hour** hours.
- **Input separators.** `-` and `/` are equivalent, whitespace is ignored, and `:` and `,` must match. [DTTOOL]
- **Unparseable input.** UNCONFIRMED for the tool. DateTimeParse returns Null with a warning [DT], and the tool likely behaves the same.

### Generate Rows

- **Pattern.** An initialization expression, then a condition, then a loop expression. Rows are generated while the condition is true. [GENROWS]
- **Modes.** Create a New Field (the tool acts as an input), or Update an Existing Field (per incoming row, for example start/end ranges). [GENROWS]
- **Unchanged loop value.** Produces an error. [GENROWS]

### Select

- **Capabilities.** Include, exclude, reorder, retype, resize, rename and describe columns. [SELECT]
- **Dynamic/Unknown row.** Present and **checked by default**, so new columns pass through at that position. [SELECT][FAQ]
  - The XML spelling `*Unknown` is UNCONFIRMED.
- **Optional decimal-comma conversion.** Available for string and number conversions. [SELECT]
- **Type changes.** Truncation and overflow on type change follow the Data Types rules (§6).

### Formula

- **Evaluation order.** Expressions run in configured order. Later expressions can use columns created earlier. Disabled expressions are skipped. [FORMULA]
- **FixedDecimal.** Implicitly converted to **Double** inside Formula. [FORMULA][TYPES]
- **Output types.** A new column has a selectable type and size. [FORMULA]
  - The default type for new columns (commonly V_WString) is UNCONFIRMED.
  - Fixed-length String values longer than the size are truncated. [TYPES]

### Count Records

- **Behaviour.** Outputs a single count, including **0** for empty input. [COUNT]
- **Output column name.** (`Count`) UNCONFIRMED.

### Date Filter

- **Status.** **Deprecated** and folded into Filter. [DATEF]
- **Selection methods.** Start and end dates (inclusive), start date plus N periods, or end date minus N periods. A quarter is computed as 3 months. [DATEF]

### Dynamic Rename

- **Formula mode.** Has an option for dynamic/unknown fields. [DYNREN]
- **Prefix/suffix modes.** Add Prefix/Suffix, or Remove Prefix/Suffix with a warn, error or ignore option. [DYNREN]
- **Take Field Names from First Row of Data.** [DYNREN]
  - A Null value produces the name `Field_(n+1)`, where n is the number of incoming fields.
  - After `Field_9` the names continue `Field_9_2`, `Field_9_3`, and so on.
- **Right-input modes.** Names from the Right Input Metadata (optionally with type and size), names from Right Input Rows (old-to-new map, or positional), and descriptions from metadata or rows. [DYNREN]

### Dynamic Input

- **Template.** Starts from a template data source. [DYNIN]
- **Read a List of Data Sources.** Append suffix, prepend prefix, change the file or table name, or change the entire path. [DYNIN]
- **Modify SQL Query.** [DYNIN]
  - Pass a field to the output.
  - Replace a specific string.
  - Update the WHERE clause, with an option to group values into one SQL IN query.
  - Spatial filter.
  - Update a stored procedure.
- **Schemas.** All files read should have the same schema. [DYNIN]

### Run Command

- **Sequence.** Write Source (optional output), then run the external program, then Read Results (optional input). [RUNCMD]
- **Working directory.** Defaults to the workflow's directory. [RUNCMD]
- **Redirection.** `<<` and `>>` are supported for stdin/stdout programs. [RUNCMD]

### Python tool

- **Imports.** `from ayx import Alteryx`. [PYFN]
- **Reading.** `Alteryx.read("#1")` returns a pandas DataFrame. Input anchors are 1-based. [PYFN]
- **Writing.** `Alteryx.write(df, 1[, metadata])`. It accepts only DataFrames. Output anchors run 1 to 5. [PYFN]
- **Other functions.** `readMetadata`, `getWorkflowConstant("Engine.WorkflowDirectory")`, `installPackages`, `importPythonModule`. [PYFN]

### R tool

- **Reading.** `read.Alteryx("#1", mode="data.frame")`, with chunked and list variants. [RTOOL]
- **Writing.** `write.Alteryx(data, 5)`. [RTOOL]
- **AlteryxFullUpdate.** Read and write are not allowed while `AlteryxFullUpdate = TRUE`. [RTOOL]

### In-Database tools

- **Formula In-DB.** Uses the **database's native SQL**, not the Alteryx formula language. Expressions are embedded in a SELECT, and CASE WHEN is allowed. [FORMDB]
- **Filter In-DB.** [FILTDB]
  - Basic operators: `=`, `<>`, `>`, `>=`, `<`, `<=`, IS NULL, IS NOT NULL and LIKE.
  - The custom filter is a native-SQL WHERE clause.
  - Anchors are T and F.
- **Connect In-DB.** Selects a connection and a table or query (Query Builder). Connection types are User, System or File (`.indbc`). [CONNDB]
- **Data Stream In.** Creation modes are Create Temporary Table (default behaviour, uniquely named), Create New Table, and Overwrite Table (Drop). It supports Pre-SQL. [DSIN]
- **Data Stream Out.** Optional "Sort records before streaming out", plus Pre-/Post-SQL. [DSOUT]
  - Order of output without the sort option is UNCONFIRMED. Assume no guarantee.
- **Write Data In-DB modes.** [WRITEDB]
  - Append Existing.
  - Delete Data & Append: DELETE on Oracle, TRUNCATE on SQL Server.
  - Overwrite Table (Drop), Create New Table, Create Temporary Table.
  - Update Rows and Delete Rows, using a WHERE field map.
  - Merge Tables.
  - The field mapping is by name or by position.
- **Execution order.** Multiple In-DB streams have no guaranteed execution order. [DSIN][WRITEDB]

### Input Data / Output Data

- **Workflow XML.** The File element (`File_File`) holds "the full file path entered in the text box". Other parsed elements are `FileFormat` (numeric), `SearchSubDirs`, `RecordLimit`, `Table`, `PreSQL`, `PostSQL` and `MaxRecords`. [WXML]
  - The exact XML spelling of ODBC strings (`odbc:DSN=...|||table`), `aka:` aliases, and `.yxdb` paths is **UNCONFIRMED** in the official docs.
  - Saved (managed) connections store passwords as `__ENCPWD__` in the workflow XML, with credentials in `GalleryAlias.xml`, `SystemAlias.xml` or `SystemConnections.xml`. [SECAPP]
- **Duplicate input column names.** [INPUT]
  - A name ending in 1 or 9 gets `_2`, `_3`, and so on: `A1` becomes `A1_2`.
  - A name ending in a digit 2-8 has that digit incremented: `A2` becomes `A3`. If the second-to-last character is also a digit, `_2` is appended instead: `A22` becomes `A22_2`.
  - A name ending in a letter or symbol gets a number appended: `age` becomes `age2`.
- **CSV options.** Delimiter (`\0` means no delimiter), "First Row Contains Field Names", Field Length, Start Data Import on Line, Ignore Delimiters in (Quotes / Single Quotes / Auto / None), Code Page, Line Ending Style. [FFO]
  - On output: Quote Output Field (Auto / Always / Never) and Write BOM. [FFO]
  - **Default values** (comma, header on, field length 254) are UNCONFIRMED. The docs list the options but not the defaults.
- **Other input options.** Record Limit (0 = all, -1 = metadata only), Output File Name as Field, Search SubDirs. [FFO]
- **Output Options, databases (ODBC / OLEDB / OCI / .accdb / .mdb / legacy xlsx).** [FFO]
  - Create New Table.
  - Append Existing.
  - Delete Data and Append.
  - Overwrite Table (Drop).
  - Update, warn on failure; Update, error on failure; Update, insert if new. These need the primary key. Duplicate keys mean the later record updates the earlier one.
- **Output Options, Excel (Alteryx xlsx driver).** Create New Sheet, Append to Existing Sheet, Overwrite Sheet or Range, Overwrite File (Remove). [FFO]
- **Other output options.** "Take File/Table Name From Field" (suffix / prefix / change name / change entire path, plus Keep Field in Output), Max Records Per File, Suppress Output if No Records, Transaction Size (default 0 = all), Pre/Post Create SQL. [OUTPUT][FFO]
  - Generic file "Overwrite File" and "Append" options for CSV are UNCONFIRMED (not listed on [FFO]).
- **YXDB.** Alteryx's native format, with no row limit and a 2 GB cell limit. It stores field Source and Description metadata. [YXDB] AMP-written files start with "Alteryx e2 Database file". [AMPDIFF]
- **ODBC.** Uses a DSN created in the ODBC Administrator. OLEDB reaches end of life in December 2026. [ODBC]

## 6. Data types

- **Strings.** [TYPES]
  - `String`: fixed-length Latin-1, up to 8192 characters, and **truncates** values longer than its size.
  - `WString`: fixed-length Unicode, up to 8192 characters.
  - `V_String`: variable-length Latin-1.
  - `V_WString`: variable-length Unicode.
  - The size limit for V_ types is UNCONFIRMED here.
- **Integers.** `Byte` (0-255), `Int16`, `Int32`, `Int64`. [TYPES]
- **Floats.** `Float` has about 7 digits of precision and `Double` about 15. [TYPES]
- **FixedDecimal.** [TYPES]
  - The default is 19.6. The length includes the integer digits, the decimal point and the minus sign, up to a maximum of 50.
  - Values **round** to the scale: 1234.567 at 7.2 gives 1234.57, and at 6.1 gives 1234.6.
  - A value that does not fit gives a **conversion error and Null**: 1234.567 at 7.3, or -1234.567 at 8.3.
  - Formula converts FixedDecimal to Double. [TYPES][FORMULA]
  - Tie-breaking (half-up or half-even) is UNCONFIRMED.
- **Date and time.** `Date` is `yyyy-mm-dd`, `Time` is `HH:MM:SS[.f]`, `DateTime` is `yyyy-mm-dd HH:MM:SS[.f]`. They can be used as strings in expressions. [TYPES]
- **Bool.** Displays as **"True"/"False"**, where False is 0 and True is any non-zero value. [TYPES]
  - REGEX_Match's doc example shows True as `-1`. [STR]
  - How Bool serializes to CSV is UNCONFIRMED.
- **SpatialObj.** Point, line, polyline or polygon. [TYPES]
- **Text Input typing.** The original Engine auto-converts "T"/"F" Text Input values to Bool. AMP does not. [AMPDIFF]
  - A column with a leading-zero value stays text: Weekly Challenge 46's solution applies `Left([date],1) == "0"` to `0990930` and its saved answer is 1999-09-30, which only holds if the zero was kept (observed in a saved Alteryx answer, not documented).
- **Summarize "... - Ignore 0's" actions** (XML `AvgNo0`): the action over the non-zero values; Nulls are excluded as for every numeric action. [Alteryx Summarize tool help] Seen in the XML only for Average; the same suffix is assumed for the others.
- **Pearson Correlation counts Null as 0** (observed, not documented): Weekly Challenge 30's saved answer for Hitter Rank against 2015 Team Rank is -0.0180529218961043, which equals the Pearson coefficient with the 104 empty Hitter Rank cells as 0 to every digit; dropping them gives -0.0337. The output field names of the tool's matrix are not documented.
- **An empty `<Separator />`** on Summarize Concatenate or Cross Tab means no separator (Weekly Challenge 313 joins digits with it, and its saved answer is `ff`, not `f,f`); `,` applies only when the element is missing.
- **AMP string and integer sizes.** AMP creates maximum-size string and integer fields, so there is less truncation downstream. [AMPDIFF]
