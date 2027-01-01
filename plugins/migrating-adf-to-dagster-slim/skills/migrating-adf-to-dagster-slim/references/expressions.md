# Expressions and activity outputs in detail

What [control-flow.md](control-flow.md#expressions) leaves out: the exact shape of each activity's output (what `@activity('X').output...` reads), how ADF turns values into text, the less common functions and system variables, and a small helper module that reproduces ADF's text and date formatting. The full edition's runtime applies these rules; here you write them yourself.

## Contents

- [Activity output shapes](#activity-output-shapes)
- [Values to text: where Python differs](#values-to-text-where-python-differs)
- [More functions](#more-functions)
- [System variables](#system-variables)
- [Dates](#dates)
- [Helper module](#helper-module)
- [Documentation errata](#documentation-errata)

## Activity output shapes

Make each activity function return a dict with these keys, so the downstream reads translate one for one. Property names match ignoring case in ADF (`output.FirstRow` works): normalise when you read. `?.` (optional access, `activity('A').output?.x`) is `.get("x")`.

| Activity | Output |
|---|---|
| Copy | `rowsRead`, `rowsCopied` (rows; table and tabular copies), `filesRead`, `filesWritten`, `dataRead`, `dataWritten` (bytes) |
| Lookup | `firstRowOnly` true: `{"firstRow": {...}}`; false: `{"count": n, "value": [...]}` |
| Script | `resultSetCount`, `resultSets: [{rowCount, rows}]` (only the first result set of a query block is read), `recordsAffected` |
| GetMetadata | only the fields asked for: `exists`, `itemName`, `itemType` (`File` / `Folder`), `size` (fails on a folder), `lastModified`, `childItems: [{name, type: File/Folder}]` (fails on a file), `columnCount`, `structure: [{name, type}]` (delimited text and Excel columns are `String`; Parquet uses ADF's interim names Int64, Double, Boolean, DateTime, Decimal, String). A missing path fails unless `exists` is in the field list, then it returns `{"exists": false}` |
| WebActivity, AzureFunctionActivity | the JSON object's fields at the top level, plus `statusCode` and `ADFWebActivityResponseHeaders`; a response that is not a JSON object is under `Response` |
| ExecutePipeline (waited) | `pipelineRunId`, `pipelineName`, `pipelineReturnValue` |
| Filter | `ItemsCount`, `FilteredItemsCount`, `Value` |
| ExecuteDataFlow | `runStatus.metrics.<sink>.rowsWritten` |
| DatabricksNotebook | `runOutput` (the notebook's exit value: `databricks_resource`'s `notebook_output`), `runId`, `runPageUrl` |
| any activity, used whole (`@{activity('A')}` in a log message) | `{activityName, status, output, error}` (*unverified*: ADF's object carries more run detail) |
| `activity('A').status` / `.error.message` / `.error.errorCode` | the runner's status; `str(exception)`; the Fail activity's `errorCode` |

`SetVariable` with `setSystemVariable: true` on `pipelineReturnValue` carries a list of `{key, value: {type, content}}`: the return value is the dict `{key: content}` (evaluate `content` when its `type` is `Expression`). That dict is what a waiting ExecutePipeline exposes as `pipelineReturnValue`.

## Values to text: where Python differs

ADF converts to text the same way in `string()`, `concat()`, `join()` and `@{...}` interpolation. Python's `str()` and f-strings differ in four places. Booleans are the trap: they are `True` / `False` in text, but lower case inside JSON.

| Value | ADF text | Python `str()` |
|---|---|---|
| `true` / `false` on its own | `True` / `False` (so `equals(string(true), 'true')` is false) | `True` / `False` |
| `true` / `false` inside an array or object | `true` / `false` | `True` / `False` |
| a whole float, `1.0` | `1` | `1.0` |
| `null` | empty string | `None` |
| array or object | compact JSON | Python repr (`{'a': 1}`) |

So never interpolate a raw value into a URL, SQL text, file name or message: pass it through `adf_str` (helper below). This is the most common silent difference in hand rewrites (`file_None.csv`, a Python repr in a message body). Keep the capital `True`: a URL, file name or SQL text built by the pipeline has it today. An expression that lowers it, `@toLower(string(...))`, says so itself.

Other conversions: `bool('TRUE')` is true, `bool('false')` false, and any other text (`'1'`, `'yes'`) is an error; `int('7')` is 7 and `int('5.5')` or `int(5.5)` is an error (Python's `int(5.5)` is 5); `json(text)` parses; `concat` always returns text: of arrays it joins their JSON (`[1][2]`), so merge arrays with `union`; `union` of objects merges them (later wins) and of arrays keeps first occurrences in order; `first` / `last` of an empty array are null; `coalesce` returns the first non-null; `equals` compares values without type coercion (`equals(1, '1')` is false) and minding case. `greater` / `less` on text ignore case (`greater('a', 'B')` is false).

Arithmetic: `div` on integers cuts toward zero and `mod` takes the sign of the first number: `div(-7, 2)` is -3 and `mod(-7, 3)` is -1, where Python's `//` and `%` give -4 and 2. Use `int(a / b)` (or `abs` and the sign for large numbers) and `math.fmod`. `substring` past the end of the text is an error, where a Python slice is just shorter.

## More functions

The functions [control-flow.md](control-flow.md#expressions) does not list:

| ADF | Python |
|---|---|
| `lastIndexOf(s, x)` | `s.lower().rfind(x.lower())` (case-insensitive, *documented*) |
| `array(x)` | `[x]` |
| `intersection(a, b, ...)` | items (or object keys with equal values) present in all |
| `decodeBase64` | `base64ToString` |
| `encodeUriComponent` / `decodeUriComponent`, `uriComponentToString` | `urllib.parse.quote(s, safe="")` / `unquote` |
| `dataUri(s)` / `dataUriToString` | `"data:text/plain;charset=utf-8;base64," + b64` / decode after the comma |
| `binary(s)` | `s.encode()` |
| `guid(format)` | `uuid4()` as `N` (hex), `D` (default), `B` (`{...}`), `P` (`(...)`), `X` |
| `rand(min, max)` | `random.randrange(min, max)`: the maximum is excluded |
| `ticks(t)` | 100-nanosecond intervals since 0001-01-01 UTC |
| `getFutureTime(n, unit, fmt)` / `getPastTime` | now (UTC) shifted, formatted |
| `convertToUtc(t, zone, fmt)` | read `t`'s wall time in the zone, convert to UTC |
| `convertFromUtc(t, zone, fmt)`, `convertTimeZone(t, src, dest, fmt)` | convert; the result has no offset in it (exact output string *unverified*) |

Time units for `addToTime`, `subtractFromTime`, `getFutureTime`, `getPastTime`: Second, Minute, Hour, Day, Week, Month (calendar months, clamped to the month's last day), Year. Zones are Windows names: map them with [triggers.md](triggers.md#windows-time-zones).

Anything not here or in control-flow.md (`xml`, `xpath`, `xml` conversions, object literals, `pipeline().libraryVariables`): JUDG, port by hand and record it, never guess.

## System variables

Beyond those in control-flow.md: `pipeline().TriggerId` (no counterpart: empty text, or the schedule or sensor name if something reads it; declare it), `pipeline().GroupId` (the run id), `pipeline()?.TriggeredByPipelineName` and `?.TriggeredByPipelineRunId` (set only when another pipeline ran this one: pass them as optional config from the parent; null otherwise), `trigger().name` (the schedule or sensor name). `pipeline().TriggerTime` and the trigger times are UTC.

## Dates

ADF date functions take and return **text**, not timestamps. Inputs: ISO 8601 with or without a zone (no zone is UTC), or US forms (`03/15/2018 12:00:00`, `03/15/2018`). Output: the format argument, else `o` (`yyyy-MM-ddTHH:mm:ss.fffffffK`, seven fractional digits). `K` follows the input: `...Z` stays `Z`, text **without** a zone gets none (`addDays('2024-01-31', 1)` is `2024-02-01T00:00:00.0000000`), and another offset is converted to UTC first and written `+00:00`. A SQL Server `datetime2(7)` watermark has a seventh digit that a Python datetime drops: a watermark rounded down reads its last rows again. `adf_date` below keeps all of this.

Time zones: `convertFromUtc(t, zone)` returns text without a zone and refuses a `t` that isn't marked UTC with a `Z`; `convertToUtc(t, zone)` wants a `t` without one and returns `Z`. Use `zoneinfo.ZoneInfo` after mapping the Windows name (mapping.md). Code that compares or slices these strings depends on that shape, so keep it.

.NET format strings: custom tokens `yyyy` `yy` `MM` `M` `MMM` `MMMM` `dd` `d` `ddd` `dddd` `HH` `H` `hh` `h` `mm` `m` `ss` `s` `f`..`fffffff` `F`..`FFFFFFF` (trailing zeros dropped) `tt` `K` `z` `zz` `zzz`, quoted literals and `\x`; standard one-letter formats `d` `M/d/yyyy`, `D` `dddd, MMMM d, yyyy`, `g`, `G`, `t` `h:mm tt`, `T`, `m` `MMMM d`, `y` `MMMM yyyy`, `o` / `O`, `s` `yyyy-MM-ddTHH:mm:ss`, `u` `yyyy-MM-dd HH:mm:ssZ` (converted to UTC), `R` / `r` RFC 1123. English month and day names.

## Helper module

Copy into the project (for example `defs/shared/adf_expr.py`) next to the activity runner, and test it with the examples above:

```python
"""ADF's text conversion and .NET date formatting, for expressions rewritten by hand."""
import json
import re
from datetime import datetime, timedelta, timezone

_STD = {"d": "M/d/yyyy", "D": "dddd, MMMM d, yyyy", "g": "M/d/yyyy h:mm tt", "G": "M/d/yyyy h:mm:ss tt", "t": "h:mm tt",
        "T": "h:mm:ss tt", "m": "MMMM d", "M": "MMMM d", "y": "MMMM yyyy", "Y": "MMMM yyyy", "o": "yyyy-MM-ddTHH:mm:ss.fffffffK",
        "O": "yyyy-MM-ddTHH:mm:ss.fffffffK", "s": "yyyy-MM-ddTHH:mm:ss", "u": "yyyy-MM-dd HH:mm:ssZ",
        "R": "ddd, dd MMM yyyy HH:mm:ss 'GMT'", "r": "ddd, dd MMM yyyy HH:mm:ss 'GMT'"}
_TOKEN = re.compile(r"y{1,5}|M{1,4}|d{1,4}|H{1,2}|h{1,2}|m{1,2}|s{1,2}|f{1,7}|F{1,7}|t{1,2}|K|z{1,3}|'[^']*'|\"[^\"]*\"|\\.|.", re.S)
_US = ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d")


def adf_str(v) -> str:
    """string(), concat(), join() and @{...} interpolation. A boolean is True / False, but lower case inside JSON."""
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return str(int(v))
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, separators=(",", ":"), default=str)
    return str(v)


def parse_dt(s) -> datetime:
    if isinstance(s, datetime):
        return s if s.tzinfo else s.replace(tzinfo=timezone.utc)
    t = re.sub(r"(\.\d{6})\d+", r"\1", str(s).strip().replace("Z", "+00:00"))
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        for f in _US:
            try:
                d = datetime.strptime(str(s).strip(), f)
                break
            except ValueError:
                continue
        else:
            raise ValueError(f"cannot read {s!r} as a timestamp")
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def net_format(d: datetime, fmt: str = "o", zone=None, tick: str = "0") -> str:
    """.NET date formatting (en-US). `zone`: the text K writes; `tick`: the seventh fractional digit."""
    if len(fmt) == 2 and fmt[0] == "%":                     # %d: the single custom token, not the standard format d
        d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        return net_format(d, "''" + fmt[1], zone, tick)
    if len(fmt) == 1 and fmt in _STD:
        fmt = _STD[fmt]
        if fmt.endswith("Z") and d.tzinfo is not None:
            d = d.astimezone(timezone.utc)
    out = []
    for t in (m.group(0) for m in _TOKEN.finditer(fmt)):
        c, n = t[0], len(t)
        if c in "'\"":
            out.append(t[1:-1])
        elif c == "\\" and n == 2:
            out.append(t[1])
        elif c == "y":
            out.append(f"{d.year:04d}" if n >= 4 else f"{d.year % 100:02d}" if n == 2 else str(d.year % 100))
        elif c == "M":
            out.append({1: str(d.month), 2: f"{d.month:02d}", 3: d.strftime("%b"), 4: d.strftime("%B")}[n])
        elif c == "d":
            out.append({1: str(d.day), 2: f"{d.day:02d}", 3: d.strftime("%a"), 4: d.strftime("%A")}[n])
        elif c in "Hhms":
            v = {"H": d.hour, "h": d.hour % 12 or 12, "m": d.minute, "s": d.second}[c]
            out.append(f"{v:02d}" if n == 2 else str(v))
        elif c in "fF":
            digits = f"{d.microsecond:06d}{tick}"[:n]
            out.append(digits if c == "f" else digits.rstrip("0"))
        elif c == "t":
            out.append(("AM" if d.hour < 12 else "PM")[:n])
        elif c in "Kz":
            off = d.utcoffset()
            if c == "K" and zone is not None:
                out.append(zone)
            elif c == "K" and off is None:
                out.append("")
            elif c == "K" and off == timedelta(0):
                out.append("Z")
            else:
                off = off or timedelta(0)
                sign, hrs, mins = ("+" if off >= timedelta(0) else "-"), abs(off) // timedelta(hours=1), abs(off) // timedelta(minutes=1) % 60
                out.append(f"{sign}{hrs:02d}:{mins:02d}" if c == "K" or n == 3 else f"{sign}{hrs:02d}" if n == 2 else f"{sign}{hrs}")
        else:
            out.append(t)
    return "".join(out)


def adf_date(t, fmt: str = "o", shift=None) -> str:
    """Every ADF date function: read `t`, move it (`shift`: a timedelta, or a function of a datetime), write it as text."""
    text = str(t).strip()
    d = parse_dt(t).astimezone(timezone.utc)
    if shift is not None:
        d = shift(d) if callable(shift) else d + shift
    seventh = re.search(r"\.\d{6}(\d)", text)
    zone = "Z" if isinstance(t, datetime) or text.endswith("Z") else "+00:00" if re.search(r"\d[+-]\d\d:?\d\d$", text) and ":" in text else ""
    keep = seventh and not (callable(shift) and d.microsecond == 0)      # startOf... clears it
    return net_format(d, fmt, zone, seventh.group(1) if keep else "0")
```

`formatDateTime(t, f)` is `adf_date(t, f)`; `addDays(t, n, f)` is `adf_date(t, f or "o", timedelta(days=n))`; `startOfDay(t)` is `adf_date(t, shift=lambda d: d.replace(hour=0, minute=0, second=0, microsecond=0))`; `utcnow(f)` is `net_format(datetime.now(timezone.utc), f or "o")` (prefer the tick or partition time, see control-flow.md).

## Documentation errata

The rules on this page were compared with the expression engine in Microsoft's `data-factory-testing-framework` (a Python package that needs a .NET runtime). It is optional: a team that already tests its pipelines with it can use it to check a hard expression. Never make a migration depend on it.

Microsoft's expression reference gets a few examples wrong; follow the stated rule, not the example: `dayOfWeek('2018-03-15T13:27:36Z')` is shown as 3, but Sunday is 0 and that day was a Thursday (4). In the data flow reference, `trim('!--!du!mbo!', '-!')` is shown as `dumbo`; the page's own rule gives `du!mbo`.
