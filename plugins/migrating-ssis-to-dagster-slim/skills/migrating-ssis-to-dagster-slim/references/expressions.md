# SSIS expressions in Python

SSIS expressions appear in property expressions (`DTS:PropertyExpression`), expression variables, precedence constraints, For Loop expressions, Expression Tasks, Derived Column and Conditional Split. Every one becomes Python (or T-SQL, when the data flow becomes set-based SQL). An expression you cannot translate with confidence makes its task an `SSIS-CAVEAT` stub; never guess.

## Contents

- [References](#references)
- [NULL](#null)
- [Operators](#operators)
- [Casts](#casts)
- [Functions](#functions)
- [Dates](#dates)
- [A small helper](#a-small-helper)

## References

| SSIS | Python |
|---|---|
| `@[User::BatchId]`, `@BatchId` | `v["User::BatchId"]` (a dict of the package's variables), or a local name. An unqualified `@BatchId` is the variable of that name in any namespace, else the system variable |
| `@[$Project::InboundFolder]`, `@[$Package::Region]` | `config.InboundFolder` (a `dg.Config` field) or `os.environ["SSIS_PARAM_INBOUNDFOLDER"]`. Read-only while the package runs: a task that writes one fails |
| `@[System::StartTime]` | The run's start time, taken once (`datetime.now()` at the start of the asset; local time, as SSIS uses the server's) |
| `@[System::PackageName]`, `@[System::TaskName]`, `@[System::MachineName]` | Literals, the current task's name, `socket.gethostname()` |
| `@[System::SourceName]`, `@[System::ErrorDescription]`, `@[System::ErrorCode]` (event handlers) | The handler's `source`, `str(error)`, a code you choose (`-1`) |
| `@[System::ExecutionInstanceGUID]`, `@[System::ServerExecutionID]` | `context.run_id` |
| A data flow column `[City]`, `City`, `#{...lineage...}` | `row["City"]` (row by row) or `df["City"]` (vectorized, NULL rules below) |

## NULL

- Almost every operator and function returns NULL when an input is NULL (`NULL + 1` is NULL, `UPPER(NULL)` is NULL). Model NULL as `None` and propagate it.
- `ISNULL(x)` is a test (`x is None`), not T-SQL's coalesce. `REPLACENULL(x, y)` is the coalesce.
- `NULL(DT_WSTR, 10)`, `NULL(DT_I4)`: a typed NULL, `None`.
- A precedence constraint, Conditional Split case or For Loop `EvalExpression` that evaluates to NULL **fails** (it is not false).
- In pandas, `None` and `NaN` behave differently in comparisons (`NaN == NaN` is false, a filter drops NULL rows silently): write a row function, or handle NULLs explicitly with `isna()`.

## Operators

| SSIS | Python | Notes |
|---|---|---|
| `+` on strings | concatenation | Both sides must be strings: SSIS refuses `"a" + 1` without a cast |
| `+ - * /` on numbers | arithmetic | Integer `/` integer is integer division **truncating toward zero** (`-7 / 2` is `-3`; Python's `//` gives `-4`). Division by zero fails |
| `%` | remainder with the sign of the dividend | `-7 % 2` is `-1` (Python gives `1`) |
| `==`, `!=`, `<`, `>`, `<=`, `>=` | comparisons | Strings compare by code point in the expression evaluator, case-sensitively. A date compared with a date-time compares as a date-time at midnight |
| `&&`, `\|\|`, `!` | `and`, `or`, `not` | Short-circuit, as in Python. Three-valued with NULL: `FALSE && NULL` is FALSE, `TRUE \|\| NULL` is TRUE, otherwise a NULL operand gives NULL; `!NULL` is NULL. Python's `and` / `or` return the operand itself (`None and False` is `None`): use a helper |
| `cond ? a : b` | `a if cond else b` | Lazy; a NULL condition gives NULL |
| `&`, `\|`, `^`, `~` | bitwise | |

## Casts

| SSIS | Python |
|---|---|
| `(DT_I1)` ... `(DT_I8)`, `(DT_UI1)` ... `(DT_UI8)` | `int(...)`; out-of-range values fail. From a float or a decimal string, round half away from zero (`(DT_I4)2.5` is 3). A Boolean True is -1, False 0 |
| `(DT_R4)`, `(DT_R8)` | `float(...)` |
| `(DT_NUMERIC, p, s)`, `(DT_DECIMAL, s)`, `(DT_CY)` | `Decimal(str(x)).quantize(Decimal(1).scaleb(-s), ROUND_HALF_UP)` |
| `(DT_WSTR, n)`, `(DT_STR, n, codepage)` | `str(...)`, failing (not truncating) when longer than `n`. A date becomes `yyyy-mm-dd hh:mm:ss` with fractional seconds when present; a Boolean `True` / `False`; a float uses SSIS's own formatting: check such cases against a sample |
| `(DT_BOOL)` | `bool(...)`; from a string `"true"` / `"false"` (any case), or a number (non-zero is true) |
| `(DT_DATE)`, `(DT_DBDATE)`, `(DT_DBTIMESTAMP)`, `(DT_DBTIMESTAMP2, s)` | `datetime`; from a string, ISO formats (`yyyy-mm-dd`, `yyyy-mm-dd hh:mm:ss`). `DT_DBTIMESTAMP` keeps milliseconds |
| `(DT_GUID)` | `uuid.UUID(...)` |

## Functions

| SSIS | Python | Notes |
|---|---|---|
| `LEN(s)` | `len(s)` | Counts trailing spaces |
| `SUBSTRING(s, start, length)` | `s[start - 1:start - 1 + length]` | 1-based; `start` below 1 or a negative length fails |
| `LEFT(s, n)`, `RIGHT(s, n)` | `s[:n]`, `s[-n:] if n > 0 else ""` | |
| `UPPER`, `LOWER`, `REVERSE`, `REPLICATE(s, n)` | `upper`, `lower`, `s[::-1]`, `s * n` | |
| `TRIM`, `LTRIM`, `RTRIM` | `strip(" ")`, `lstrip(" ")`, `rstrip(" ")` | Spaces only, not tabs or newlines |
| `REPLACE(s, a, b)` | `s.replace(a, b)` | Case-sensitive; an empty `a` fails |
| `FINDSTRING(s, sub, n)` | position (1-based) of the n-th occurrence, 0 when absent | |
| `TOKEN(s, delims, n)`, `TOKENCOUNT(s, delims)` | split on any of the delimiter characters, ignoring empty tokens; 1-based; an out-of-range `n` gives `""` | |
| `CODEPOINT(s)`, `HEX(n)` | `ord(s[0])`, `format(n, "X")` | |
| `ABS`, `CEILING`, `FLOOR`, `SIGN`, `SQUARE`, `SQRT`, `POWER`, `EXP`, `LN`, `LOG` | `math` equivalents; `LOG` is base 10 | |
| `ROUND(x, n)` | `Decimal.quantize(..., ROUND_HALF_UP)` | Half away from zero; Python's `round` is banker's rounding |
| `ISNULL(x)`, `REPLACENULL(x, y)` | `x is None`, `y if x is None else x` | |

## Dates

| SSIS | Python | Notes |
|---|---|---|
| `GETDATE()`, `GETUTCDATE()` | `datetime.now()`, `datetime.now(timezone.utc)` | Local time is the SSIS server's: the Dagster host may be in another zone. Prefer the run's start time so reruns are stable |
| `YEAR(d)`, `MONTH(d)`, `DAY(d)` | `.year`, `.month`, `.day` | |
| `DATEPART("dw", d)` | `(d.weekday() + 1) % 7 + 1` | Sunday is 1 |
| `DATEPART("wk", d)` | `int(d.strftime("%U")) + 1` | Weeks start on Sunday, 1 January is week 1 |
| `DATEPART("dy" / "q" / "hh" / "mi" / "ss" / "ms", d)` | day of year, `(month - 1) // 3 + 1`, `.hour`, `.minute`, `.second`, `microsecond // 1000` | Part names: `year` / `yy` / `yyyy`, `quarter` / `qq` / `q`, `month` / `mm` / `m`, `dayofyear` / `dy` / `y`, `day` / `dd` / `d`, `week` / `wk` / `ww`, `weekday` / `dw`, `hour` / `hh`, `minute` / `mi` / `n`, `second` / `ss` / `s`, `millisecond` / `ms` |
| `DATEADD(part, n, d)` | `timedelta` for days and smaller; months and years add calendar months and clamp the day to the month's end | |
| `DATEDIFF(part, a, b)` | Boundaries crossed, as T-SQL counts them | `DATEDIFF("yy", "2024-12-31", "2025-01-01")` is 1; `DATEDIFF("dd", ...)` compares dates, not 24-hour spans. Weeks count Sundays crossed |

## A small helper

Rewrites with more than a handful of expressions are easier to check with a few NULL-propagating helpers in `defs/shared/ssis_fx.py`, written to the rules above and tested against the package's own expressions (one test per expression with the values the spec gives):

```python
from decimal import Decimal, ROUND_HALF_UP


def div(a, b):
    """SSIS `/`: NULL-propagating; integer division truncates toward zero."""
    if a is None or b is None:
        return None
    if b == 0:
        raise ZeroDivisionError("divide by zero in an SSIS expression")
    if isinstance(a, int) and isinstance(b, int) and not isinstance(a, bool):
        q = abs(a) // abs(b)
        return q if (a >= 0) == (b >= 0) else -q
    return a / b


def substring(s, start, length):
    if s is None or start is None or length is None:
        return None
    if start < 1 or length < 0:
        raise ValueError("SUBSTRING: start must be 1 or more and length 0 or more")
    return s[start - 1:start - 1 + length]


def land(a, b):
    """SSIS `&&`: b is a zero-argument function (lazy), three-valued with NULL."""
    if a is False:
        return False
    bv = b()
    if bv is False:
        return False
    return None if a is None or bv is None else True


def lor(a, b):
    """SSIS `||`: lazy, three-valued with NULL."""
    if a is True:
        return True
    bv = b()
    if bv is True:
        return True
    return None if a is None or bv is None else False


def round_half_up(x, n):
    return None if x is None or n is None else type(x)(Decimal(str(x)).quantize(Decimal(1).scaleb(-n), ROUND_HALF_UP))
```

Write only the helpers the package needs.
