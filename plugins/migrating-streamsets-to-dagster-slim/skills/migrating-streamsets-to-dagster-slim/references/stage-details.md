# Stage details: the rules that change results

Read in the open-source Data Collector code (Apache 2.0, a public copy last updated in May 2021), not measured on an engine. Mark a rule from this page *read in the source* in the spec; a customer on a much newer release checks the ones their pipeline depends on. Read the entry for every stage the pipeline uses before you write its code.

## Contents

- [Records and field types](#records-and-field-types)
- [Reading files](#reading-files)
- [Writing files](#writing-files)
- [Numbers and dates as text](#numbers-and-dates-as-text)
- [Error handling](#error-handling)
- [Field processors](#field-processors)
- [Lookups](#lookups)
- [Databases and stores](#databases-and-stores)
- [Scripts, commands and events](#scripts-commands-and-events)

## Records and field types

- **A missing field, a null field and an empty text are three different things.** Required Fields only asks that the field exists: a field holding null passes. A DataFrame cannot hold "missing", so keep records as dictionaries while a later stage can tell them apart.
- **Every field has a type, and a null keeps it.** An expression that gives null for an existing field keeps the field's type.
- **FLOAT is 32-bit.** Arithmetic on it goes through double, so `0.145` as FLOAT times 100 is 14.4999..., which rounds to 14. Convert with `numpy.float32(x)` where the pipeline converts to FLOAT, then `float()` for the arithmetic.
- **LIST_MAP keeps field order, MAP does not promise it.** A map built in a script is a MAP unless it is made with `sdc.createMap(true)` (`sdcFunctions.createMap(true)`).

## Reading files

**Directory.** Each record carries header attributes `file` (full path), `filename`, `baseDir`, `offset`, `mtime`. Files are read in last-modified or name order. After `poolingTimeoutSecs` without a new file it sends `no-more-data` (`record-count`, `error-count`, `file-count`).

**Delimited files.**

- With a header line, a row **longer** than the header is a **record error** unless extra columns are allowed (then `_extra_01`, `_extra_02`, ...). A **shorter** row leaves the last fields **missing**, not null.
- Every value is text. An empty value is `""`, never null, unless "parse nulls" is on and the value equals the null constant.
- Lines to Skip (`csvSkipStartLines`) leaves out that many lines **before** the header is read.
- Without a header the fields are named `0`, `1`, `2`, ...
- A record longer than Max Record Length (`csvMaxObjectLen`, 1024 by default, line end included) is an error; reading goes on with the next one.
- A byte-order mark stays in the first field's name (`\ufeffCountry Name`), so `/'Country Name'` does not exist. Read such a file as `utf-8`, not `utf-8-sig`, and check how the pipeline names that field.
- pandas changes all of this: use the `csv` module, or `read_csv(dtype=str, keep_default_na=False)` once you know no row has a different length.

**Other formats.** TEXT gives one record per line in `/text`. WHOLE_FILE gives one record per file (`/fileRef`, `/fileInfo`) and copies the bytes: use `object_store_copy_asset`. AVRO, LOG (grok), EXCEL and XML need their own parser.

## Writing files

**Local FS and Hadoop FS.**

- File name: `<uniquePrefix>_<uuid>.<suffix>`; no prefix, no underscore; no suffix, no dot; `_tmp_` in front while it is open. For a name that a retried run writes again, make the uuid from the run: `uuid.uuid5(uuid.NAMESPACE_OID, context.run.run_id)`. The directory comes from the template at the Time Basis, in the stage's Data Time Zone.
- A closed file sends an event with `filepath`, `filename`, `length`.
- The header line comes from the **first record** written to that file. Later records are written in their own field order without a check, so records with different fields shift columns. Only a Field Order (or records that all have the same fields) makes the file regular.
- `csvHeader` is NO_HEADER by default: no header line, as in Reading files.
- The CSV format writes `\r\n` line ends. Null becomes empty. With Replace New Line Characters on, each `\n` and each `\r` in a value becomes `csvReplaceNewLinesString`: a space by default, nothing when that is empty.
- It quotes a value that holds the delimiter, a quote or a line break, **starts with a character up to `#`** (space, `!`, `"`, `#`), **ends with a space or control character**, or is empty **and first on the line**. Python's `csv` module differs in the last three. When the files must be identical:

```python
def csv_line(values, delimiter=","):
    out = []
    for i, value in enumerate(values):
        text = "" if value is None else str(value)
        quote = i == 0 if not text else text[0] <= "#" or text[-1] <= " " or any(c in text for c in (delimiter, '"', "\r", "\n"))
        out.append('"' + text.replace('"', '""') + '"' if quote else text)
    return delimiter.join(out) + "\r\n"
```

- A record whose root is a plain MAP (made in a script with `{...}`) is an error in delimited output; a Field Order set to LIST_MAP before the destination fixes it.

**Error records to a file** (`...ToErrorLocalFSDTarget`): one file per run or size, in StreamSets' own record format, under `directory` with `uniquePrefix`. Write JSON lines with the record, the stage and the message, and say the format differs. `errorRecordPolicy: ORIGINAL_RECORD` writes the record as the origin made it, so before any Field Masker or Field Remover: card numbers and the like are readable in that file. Tell the owner.

## Numbers and dates as text

A field written to a delimited file, joined with `str:concat` or put in a URL is written as Java writes it: a whole DOUBLE is `54211.0`, a large one `3.7172384E7`, a small one `1.0E-4`. Python and pandas write other text. This helper gives Java's text (compared with Java 17 on 40,000 random numbers, no difference; Java 19 and later may write fewer digits):

```python
import math
from decimal import Decimal

import numpy as np


def java_text(value, bits=64):
    """The text Java writes for a value. bits=32 for a FLOAT field."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if not isinstance(value, float):
        return str(value)
    if math.isnan(value):
        return "NaN"
    size, sign = abs(value), "-" if math.copysign(1, value) < 0 else ""
    if math.isinf(value):
        return sign + "Infinity"
    if value == 0:
        return sign + "0.0"
    precision = 24 if bits == 32 else 53
    if 2**precision <= size < 2**62:  # Java writes these from the exact integer
        step = 10 ** int(max(0, math.frexp(size)[1] - precision - 2) * math.log10(2))
        whole, rest = divmod(int(size), step)
        shortest = str((whole + (rest * 2 >= step > 1)) * step)
    else:
        shortest = str(np.float32(size)) if bits == 32 else repr(size)
    _, digits, exponent = Decimal(shortest).normalize().as_tuple()
    text, point = "".join(map(str, digits)), len(digits) + exponent
    if not -3 < point <= 7:
        return f"{sign}{text[0]}.{text[1:] or '0'}E{point - 1}"
    if point <= 0:
        return f"{sign}0.{'0' * -point}{text}"
    if point >= len(text):
        return f"{sign}{text}{'0' * (point - len(text))}.0"
    return f"{sign}{text[:point]}.{text[point:]}"
```

Decide with the owner whether the new files should keep `3.7172384E7`: a reader that parses numbers gets the same value from `37172384`. A date written as text without a format is Java's `Date.toString()` (`Tue Jan 01 00:00:00 UTC 2019`) in the engine's time zone.

## Error handling

- **Preconditions** must all be true. One that cannot be evaluated counts as failed.
- **An expression that fails** (a text that is not a number, a missing parent path, `math:round` on a whole number) sends the record to On Record Error. That includes a Stream Selector predicate. Do not let Python raise for the whole run, and do not turn the failure into null.
- **The `default` lane** takes a record only when no other predicate was true.
- **An error ends the record on that branch only.** When two stages read the same lane, one can write a record to its destination while the other sends the same record to error; both are right. A branch that ends in Trash still produces error records, so port its processors when the error count or error file matters.
- **A script in BATCH mode that raises stops the pipeline** (the exception ends the batch and the run). In RECORD mode only that record goes to error.

## Field processors

**Expression Evaluator.** Expressions run in order and each sees the earlier results. A value without `${}` is plain text. Empty rows in the configuration (`[{}]`, or only `/`) do nothing. A wildcard target (`/*`) sets every matching field. A field attribute expression on a missing field is an error.

**Field Type Converter.**

| Case | Result |
|---|---|
| Field missing | nothing happens, no error |
| Null | null of the target type |
| Empty text to a number or date | `inputFieldEmpty`: ERROR (also when an old export has no such setting), NULL, DELETE, IGNORE |
| Text to a number | trimmed, then Java's `NumberFormat.parse` in the stage's locale: it reads the **leading** number, so `12abc` is 12 and `1,234` is 1234 (English). `1e3` is 1, `1E3` is 1000. `abc`, `+5` and `$5` are errors |
| `1.9` to INTEGER or LONG | 1 (cut, not rounded) |
| Text to BOOLEAN | true only for `true` in any case, otherwise false |
| Text to a date | a lenient Java pattern: `2019-02-30` becomes March 2 |
| Date to STRING, to LONG | formatted, milliseconds since 1970 |

`convertBy: BY_TYPE` converts every field of a type, in nested maps and lists too.

**Field Remover** (`filterOperation`): KEEP, REMOVE, REMOVE_NULL, REMOVE_EMPTY, REMOVE_NULL_EMPTY, REMOVE_CONSTANT (the last four act only on the listed fields).

**Field Renamer.** A source can be a regular expression that must match the whole path; the target then uses its groups (`$1`). When the target exists: TO_ERROR, CONTINUE (not renamed), APPEND_NUMBERS, REPLACE. Two sources matching one field is an error or skipped, by setting.

**Field Order.** A missing field gets the default value or is an error; other fields are dropped or an error. Output is LIST_MAP or LIST. A nested field `/a/b` is named `a.b`.

**Field Value Replacer.** Replace-if-null and the conditional replacements (LESS_THAN, EQUALS, GREATER_THAN, ALL) convert the new value to the field's type.

**Field Masker.** A field that is not text is a record error; null stays. A custom mask uses one input character per mask character and stops at the shorter of the two. A regular expression must match the whole value.

**Field Flattener.** A null map disappears. On collision: TO_ERROR, OVERRIDE, DISCARD. A listed field that is missing is a record error.

**List Pivot** also accepts a map: one record per entry. With "save original field name" it stores the key (for a list, the list's path). An empty list gives no record. A missing list is an error, or with CONTINUE the record is **dropped**.

**Record Deduplicator** compares with the last `recordCountWindow` distinct records within `timeWindowSecs` (0 = no time limit), across batches of one pipeline start.

## Lookups

- **Static Lookup.** The found value is written as text. A key that is not found leaves the output field **as it was**: unset when it is new, and the original value when the output is the input field.
- **JDBC Lookup.** The SQL is filled in as text and the answer cached by that text. Columns without a mapping are written to `/<column>` (an entry with only a `dataType` means no mapping), **over a field that is already there**: `select *` from a table with its own `id` replaces the record's `/id`, and later stages use the new one. A default value in a mapping makes a miss use the defaults instead of the missing-row setting. Several rows: the first, one record per row, or a list.
- **MongoDB Lookup** (`MongoDBDProcessor`). The query is the mapped fields that the record has; none of them is a record error. The document goes to `resultField`. FIRST_ONLY or one record per document; a miss goes to error or passes on.
- **Redis Lookup** (`RedisLookupDProcessor`). Key from an expression, by type STRING, LIST, HASH or SET; a miss leaves the output unset.
- **HTTP Client processor.** One request per record. A GET sends no body. A status outside 200 to 299 is a record error unless the stage has an action for that status.

## Databases and stores

- **JDBC Query Consumer.** `${OFFSET}` or `${offset}` is replaced as plain text by the last row's `offsetColumn`. In full mode the whole query runs again at every interval, and `no-more-data` follows each run: with a Pipeline Finisher that is one read per start. Events `jdbc-query-success` and `jdbc-query-failure` carry the query and row count. Header attributes `jdbc.*` only when `createJDBCNsHeaders` is on.
- **Pipeline Finisher** ends the pipeline on any record it gets. With `resetOffset: true` the next start reads from the beginning: a full read each run, no stored offset.
- **JDBC Producer.** Explicit mappings (`columnNames`: `{field, columnName, paramValue}`) are added to the match by name. `paramValue` other than `?` is SQL around the value. Fields with no column are dropped; a record with no matching column is an error. A failing record goes to error on its own unless `rollbackOnError` is on: then the whole batch.
- **JDBC Tee** (`JdbcTeeDProcessor`) writes like the JDBC Producer, puts generated columns (an identity value) back into the record, and passes **every** record on, also those it reported as failed.
- **Cassandra destination.** Null and missing fields are **left out** of the INSERT, so a stored value stays. Writing a null instead deletes the stored value. An INSERT replaces a row with the same key. UUID text is written to a `uuid` column. A value that cannot be converted to the column's type is a record error. A record **without its key** is not: the statement cannot be prepared, and the pipeline stops. So does any other error from the server, apart from a write timeout, which is a record error in unbatched mode. Usually skip and count such a record, and say so.
- **MongoDB destination.** The operation comes from the `sdc.operation.type` header; a record without it is an error. UPDATE is `$set` (with the upsert option, inserts). A bulk failure sends the whole batch to error.
- **Redis destination.** One key and value per mapping (STRING, LIST, SET, HASH); a missing key or value is skipped; operation 2 deletes the key.

## Scripts, commands and events

- **A script sees each batch as a whole** in BATCH mode, an empty one too: `records[0]` without a check raises there. A `try` around the whole loop sends one record to error and **loses the rest of the batch**; a `try` inside the loop loses nothing. Look which one the script has. Losing records is rarely wanted: write the rest, say so, and ask the owner.
- **Script records.** A null written to an existing field keeps its type, to a new one it is text. Header attributes the script deletes are deleted. `NULL_INTEGER` and the like are typed nulls. `sdcFunctions.*` are older names for `sdc.*`.
- **Shell executor** (`ShellDExecutor`). One run of the script per record, usually per event. Its `environmentVariables` are expressions; the script itself is passed to `sh` unchanged. A non-zero exit code or the timeout (milliseconds) is a record error, not a pipeline failure.
- **Email executor** (`EmailDExecutor`). One message per record and per configured email whose condition is true.
- **HTTP Router** (`HttpRouterDProcessor`). By the `method` and `path` headers of a REST or HTTP Server origin; the path test is "contains"; no match is an error.
- **Start Pipeline / Start Job processors.** Start other pipelines with runtime parameters from the record, and wait unless told to run in the background.
