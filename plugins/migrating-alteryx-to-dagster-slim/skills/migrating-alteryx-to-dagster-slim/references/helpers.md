# Helper module: Alteryx semantics in plain Python

pandas does not behave like Alteryx: `==` is case-sensitive, NaN propagates through comparisons, `round` is banker's rounding, `%` follows the divisor's sign, and errors in `eval` become NaN. Write this module once per project, at `src/<pkg>/defs/shared/alteryx_ops.py`, and translate every Alteryx expression into calls to it. It holds only the rules in [semantics.md](semantics.md); every function names the rule it implements. Add a function here (with a test) before using an Alteryx function it does not have; never fall back to pandas `eval` or to the `formula` / `filter` components for an Alteryx expression.

Expressions are evaluated **row by row** (`df.apply(fn, axis=1)` or a list comprehension over `df.to_dict("records")`). That is slower than vectorised pandas and is the price of Alteryx's Null and case rules; vectorise later, behind a test that proves the result is unchanged.

## Contents

- [The module](#the-module)
- [How to translate an expression](#how-to-translate-an-expression)
- [Tests to copy](#tests-to-copy)

## The module

```python
"""Alteryx expression semantics for rewritten workflows.

Copied from the migrating-alteryx-to-dagster-slim skill (references/helpers.md). Each function follows the rule
written beside it; rules marked UNCONFIRMED are a reading of Alteryx's documentation that was not checked in Designer.
"""
import calendar
import datetime as _dt
import math
import re
from decimal import ROUND_FLOOR, Decimal

import pandas as pd

INT_RANGES = {"Byte": (0, 255), "Int16": (-2**15, 2**15 - 1), "Int32": (-2**31, 2**31 - 1), "Int64": (-2**63, 2**63 - 1)}
FLOAT_TYPES = {"Float", "Double", "FixedDecimal"}
STRING_TYPES = {"String", "WString", "V_String", "V_WString"}


# ---- Null and comparison (Alteryx null-handling page: comparisons never return Null) ----------------------------------
def isnull(v):
    if v is None or v is pd.NA or v is pd.NaT:
        return True
    return isinstance(v, float) and math.isnan(v)


def isempty(v):                       # IsEmpty: Null or ""
    return isnull(v) or v == ""


def _k(v):                            # string comparisons ignore case
    return v.casefold() if isinstance(v, str) else v


def eq(a, b):                         # Null = Null is True; Null = anything else is False
    if isnull(a) or isnull(b):
        return isnull(a) and isnull(b)
    return _k(a) == _k(b)


def ne(a, b):
    return not eq(a, b)


def lt(a, b):                         # < and > with a Null are False
    return not (isnull(a) or isnull(b)) and _k(a) < _k(b)


def gt(a, b):
    return not (isnull(a) or isnull(b)) and _k(a) > _k(b)


def le(a, b):                         # <= and >= are True with a Null only when both are Null
    return (isnull(a) and isnull(b)) if (isnull(a) or isnull(b)) else _k(a) <= _k(b)


def ge(a, b):
    return (isnull(a) and isnull(b)) if (isnull(a) or isnull(b)) else _k(a) >= _k(b)


def in_(v, *items):                   # IN (...): case-insensitive like = (UNCONFIRMED)
    return any(eq(v, i) for i in items)


def truth(v):                         # a Null condition counts as False (UNCONFIRMED: the docs do not say)
    return False if isnull(v) else bool(v)


# ---- Arithmetic ---------------------------------------------------------------------------------------------------------
def add(a, b):                        # string + Null = the string; number + Null = Null
    if isinstance(a, str) or isinstance(b, str):
        return ("" if isnull(a) else str(a)) + ("" if isnull(b) else str(b))
    return None if isnull(a) or isnull(b) else a + b


def sub(a, b):
    return None if isnull(a) or isnull(b) else a - b


def mul(a, b):
    return None if isnull(a) or isnull(b) else a * b


def div(a, b):                        # / always returns a double; division by zero gives Null
    return None if isnull(a) or isnull(b) or b == 0 else float(a) / float(b)


def round_(x, mult):                  # Round(x, mult): nearest multiple; .5 goes up (Round(-1.5,1) = -1, Round(1.25,0.1) = 1.3)
    if isnull(x) or isnull(mult) or mult == 0:
        return None
    m = Decimal(repr(mult))
    n = (Decimal(repr(x)) / m + Decimal("0.5")).to_integral_value(rounding=ROUND_FLOOR)
    r = n * m
    return int(r) if isinstance(x, int) and isinstance(mult, int) else float(r)


def mod(n, d):                        # integer Mod; the sign follows n; Mod(6, .4) is Null (divisor truncates to 0)
    if isnull(n) or isnull(d) or int(d) == 0:
        return None
    return int(math.fmod(int(n), int(d)))


def average(*vals):                   # Average counts Null as 0
    return sum(0 if isnull(v) else v for v in vals) / len(vals)


def averagenonnull(*vals):
    vs = [v for v in vals if not isnull(v)]
    return sum(vs) / len(vs) if vs else None


def min_(*vals):                      # Null arguments ignored (UNCONFIRMED)
    vs = [v for v in vals if not isnull(v)]
    return min(vs, key=_k) if vs else None


def max_(*vals):
    vs = [v for v in vals if not isnull(v)]
    return max(vs, key=_k) if vs else None


# ---- Conditionals -------------------------------------------------------------------------------------------------------
def iif(cond, a, b):                  # IIF / IF..THEN..ELSE..ENDIF: a Null condition takes the ELSE branch (UNCONFIRMED)
    return a if truth(cond) else b


def switch(value, default, *pairs):   # Switch(v, default, case1, result1, ...); cases compared like = (UNCONFIRMED)
    for case, result in zip(pairs[::2], pairs[1::2]):
        if eq(value, case):
            return result
    return default


# ---- Strings (positions are 0-based) ------------------------------------------------------------------------------------
def contains(s, t, case_insensitive=1):
    if isnull(s) or isnull(t):
        return False
    return (t.casefold() in s.casefold()) if case_insensitive else (t in s)


def startswith(s, t, case_insensitive=1):
    if isnull(s) or isnull(t):
        return False
    return s.casefold().startswith(t.casefold()) if case_insensitive else s.startswith(t)


def endswith(s, t, case_insensitive=1):
    if isnull(s) or isnull(t):
        return False
    return s.casefold().endswith(t.casefold()) if case_insensitive else s.endswith(t)


def findstring(s, t):                 # case-sensitive, -1 when absent
    return -1 if isnull(s) or isnull(t) else s.find(t)


def length(s):
    return None if isnull(s) else len(str(s))


def substring(s, start, length_=None):
    if isnull(s):
        return None
    s, start = str(s), max(int(start), 0)
    return s[start:] if length_ is None else s[start:start + max(int(length_), 0)]


def left(s, n):                       # n < 0 or n > length: the string unchanged
    return None if isnull(s) else (s if n < 0 or n > len(s) else s[:n])


def right(s, n):
    return None if isnull(s) else (s if n < 0 or n > len(s) else s[len(s) - n:])


def trim(s, chars=None):              # chars is a SET of characters, default whitespace
    return None if isnull(s) else str(s).strip(chars)


def trimleft(s, chars=None):
    return None if isnull(s) else str(s).lstrip(chars)


def trimright(s, chars=None):
    return None if isnull(s) else str(s).rstrip(chars)


def padleft(s, n, ch):                # only the first character of ch is used
    return None if isnull(s) else str(s).rjust(int(n), ch[:1] or " ")


def padright(s, n, ch):
    return None if isnull(s) else str(s).ljust(int(n), ch[:1] or " ")


def replace(s, target, repl):         # every occurrence; case-sensitive (UNCONFIRMED)
    return None if isnull(s) else str(s).replace(target, "" if isnull(repl) else repl)


def replacechar(s, chars, repl):      # every char of s in the set `chars` becomes repl[0], or is removed when repl is ""
    if isnull(s):
        return None
    sub_ = (repl or "")[:1]
    return "".join(sub_ if c in chars else c for c in str(s))


def uppercase(s):
    return None if isnull(s) else str(s).upper()


def lowercase(s):
    return None if isnull(s) else str(s).lower()


def titlecase(s):                     # Python title() rules (UNCONFIRMED for apostrophes)
    return None if isnull(s) else str(s).title()


def getword(s, n):                    # 0-based word, split on runs of space, tab, CR, LF
    if isnull(s):
        return None
    words = str(s).split()
    return words[int(n)] if 0 <= int(n) < len(words) else ""


def regex_match(s, pattern, icase=1):  # whole-string match, case-insensitive by default
    if isnull(s):
        return False
    return re.fullmatch(pattern, str(s), re.IGNORECASE if icase else 0) is not None


def regex_replace(s, pattern, repl, icase=1):  # all matches; $1 groups
    if isnull(s):
        return None
    return re.sub(pattern, re.sub(r"\$(\d+)", r"\\\1", repl), str(s), flags=re.IGNORECASE if icase else 0)


# ---- Conversion ---------------------------------------------------------------------------------------------------------
def tonumber(x, ignore_errors=0, keep_nulls=0, dec_sep="."):
    """Leading-number parse: '2022 June' -> 2022, 'June 2022' -> 0, '6/1/2022' -> 6, '2022 5:00:00' -> 20225.
    Null and text with no leading number give 0 (Null when keep_nulls=1)."""
    if isnull(x):
        return None if keep_nulls else 0
    if isinstance(x, bool):
        return int(x)
    if isinstance(x, (int, float)):
        return x
    s, out, i, seen_dec, digits = str(x).strip(), "", 0, False, False
    if s[:1] in "+-":
        out, i = s[0], 1
    while i < len(s):
        c = s[i]
        if c.isdigit():
            out, digits = out + c, True
        elif c == dec_sep and not seen_dec:
            out, seen_dec = out + ".", True
        elif c in " ,.'" and not seen_dec and digits and i + 1 < len(s) and s[i + 1].isdigit():
            pass                          # thousands separator before the decimal separator
        else:
            break
        i += 1
    if not digits:
        return None if keep_nulls else 0
    return float(out) if seen_dec else int(out)


def tostring(x, num_dec=None):        # ToString(10.4, 2) = "10.40"; rounding mode UNCONFIRMED (Python's)
    if isnull(x):
        return None
    if isinstance(x, bool):
        return "True" if x else "False"
    if num_dec is not None and isinstance(x, (int, float)):
        return f"{float(x):.{int(num_dec)}f}"
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x)


def to_type(v, alteryx_type, size=None):
    """A Formula / Select output value converted to its saved Alteryx type: text truncated to its size, doubles to
    integers half away from zero, out-of-range integers become Null (UNCONFIRMED), text to numbers through ToNumber."""
    if isnull(v):
        return None
    if alteryx_type in INT_RANGES or alteryx_type in FLOAT_TYPES:
        if isinstance(v, str):
            v = tonumber(v)
        if alteryx_type in FLOAT_TYPES:
            return float(v)
        r = int(v) if isinstance(v, int) else int(math.floor(abs(v) + 0.5)) * (1 if v >= 0 else -1)
        lo, hi = INT_RANGES[alteryx_type]
        return r if lo <= r <= hi else None
    if alteryx_type in STRING_TYPES:
        s = tostring(v)
        return s[: int(size)] if size not in (None, "", "0", 0) else s
    if alteryx_type == "Bool":
        return v.strip().lower() in ("true", "t", "1", "-1") if isinstance(v, str) else bool(v)
    return v


# ---- Dates (Alteryx keeps dates as 'yyyy-mm-dd' and date-times as 'yyyy-mm-dd HH:MM:SS' text) --------------------------
def _to_dt(v):
    if isnull(v):
        return None
    if isinstance(v, _dt.datetime):
        return v
    if isinstance(v, _dt.date):
        return _dt.datetime(v.year, v.month, v.day)
    m = re.match(r"^\s*(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?", str(v))
    if not m:
        return None
    y, mo, d, h, mi, s = (int(g) if g else 0 for g in m.groups())
    return _dt.datetime(y, mo, d, h, mi, s)


def _is_date_only(v):
    return isinstance(v, str) and re.fullmatch(r"\s*\d{4}-\d{2}-\d{2}\s*", v) is not None


def _unit(u):                         # unit keywords: case-insensitive, prefixes of 3+ letters accepted
    u = str(u).strip().lower()
    for full in ("years", "months", "days", "hours", "minutes", "seconds"):
        if u == full[:-1] or (len(u) >= 3 and full.startswith(u)):
            return full[:-1]
    raise ValueError(f"date/time unit {u!r} is not translated")


def _add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    return d.replace(year=y, month=m + 1, day=min(d.day, calendar.monthrange(y, m + 1)[1]))


def datetimeadd(dt, i, unit):         # fractional i truncated; adding months clamps to the month end
    d = _to_dt(dt)
    if d is None or isnull(i):
        return None
    n, u = int(float(i)), _unit(unit)
    r = _add_months(d, 12 * n if u == "year" else n) if u in ("year", "month") else d + _dt.timedelta(**{u + "s": n})
    return r.strftime("%Y-%m-%d" if _is_date_only(dt) and u in ("year", "month", "day") else "%Y-%m-%d %H:%M:%S")


def datetimediff(dt1, dt2, unit):     # dt1 - dt2 in whole units, truncated; months count only once the day of month is reached
    a, b = _to_dt(dt1), _to_dt(dt2)
    if a is None or b is None:
        return None
    u = _unit(unit)
    if u in ("year", "month"):
        months = (a.year - b.year) * 12 + (a.month - b.month)
        if months > 0 and a.day < b.day:
            months -= 1
        elif months < 0 and a.day > b.day:
            months += 1
        return int(months / 12) if u == "year" else months
    return int((a - b).total_seconds() / {"day": 86400, "hour": 3600, "minute": 60, "second": 1}[u])


_FMT = {"%Y", "%y", "%m", "%d", "%b", "%B", "%a", "%A", "%H", "%I", "%M", "%S", "%p", "%j", "%%"}


def _fmt(f):
    f = f.replace("%h", "%b").replace("%T", "%H:%M:%S").replace("%P", "%p")
    bad = [c for c in re.findall(r"%.", f) if c not in _FMT and c != "%e"]
    if bad:
        raise ValueError(f"date/time format code(s) {bad} not translated")
    return f


def datetimeformat(dt, fmt):          # English names only
    d = _to_dt(dt)
    return None if d is None else d.strftime(_fmt(fmt).replace("%e", f"{d.day:2d}"))


def datetimeparse(s, fmt):            # '/' and '-' are interchangeable; runs of whitespace match one space; mismatch -> Null
    if isnull(s):
        return None
    f = re.sub(r"\s+", " ", _fmt(fmt)).replace("/", "-")
    txt = re.sub(r"\s+", " ", str(s).strip()).replace("/", "-")
    try:
        d = _dt.datetime.strptime(txt, f)
    except ValueError:
        return None
    has_time = any(c in f for c in ("%H", "%I", "%M", "%S"))
    return d.strftime("%Y-%m-%d %H:%M:%S" if has_time else "%Y-%m-%d")


# ---- Running a Formula / Filter -----------------------------------------------------------------------------------------
def apply_formula(df, fields):
    """Formula tool: fields is [(name, alteryx_type, size, fn(row) -> value)], applied in order, so a later expression
    sees the columns written before it. An exception fails the asset (Alteryx stops; pandas would write NaN)."""
    out = df.copy()
    for name, typ, size, fn in fields:
        rows = out.to_dict("records")
        out[name] = [to_type(fn(r), typ, size) for r in rows]
    return out


def split_filter(df, cond):
    """Filter tool: (True rows, False rows), input order kept; a Null condition goes to False."""
    mask = [truth(cond(r)) for r in df.to_dict("records")]
    keep = pd.Series(mask, index=df.index, dtype=bool)
    return df[keep].reset_index(drop=True), df[~keep].reset_index(drop=True)
```

## How to translate an expression

Parse the expression yourself and rewrite it as a Python lambda over a row dict `r`. Precedence, high to low: `* /`, `+ -`, `< <= > >= IN NOT`, `= == != <>`, then **`AND`, `OR`, `&&`, `||` at one level, left to right** (Alteryx's operators page: `C || A && B` is `(C || A) && B`). Python's `and` binds tighter than `or`, so always parenthesise AND/OR chains explicitly from the left.

| Alteryx | Python with `alteryx_ops as ax` |
|---|---|
| `[Field]`, bare `Field` | `r["Field"]` |
| `"text"`, `'text'` | `"text"` |
| `a = b`, `a == b`, `a != b`, `a <> b` | `ax.eq(a, b)`, `ax.ne(a, b)` |
| `a < b`, `<=`, `>`, `>=` | `ax.lt`, `ax.le`, `ax.gt`, `ax.ge` |
| `a + b`, `-`, `*`, `/` | `ax.add`, `ax.sub`, `ax.mul`, `ax.div` |
| `a AND b`, `a && b` | `(ax.truth(a) and ax.truth(b))` |
| `a OR b`, `a \|\| b` | `(ax.truth(a) or ax.truth(b))` |
| `NOT a`, `!a` | `(not ax.truth(a))` |
| `v IN (x, y)`, `v NOT IN (...)` | `ax.in_(v, x, y)`, `not ax.in_(...)` |
| `IF c THEN a ELSEIF c2 THEN b ELSE d ENDIF` | `ax.iif(c, a, ax.iif(c2, b, d))` (no ELSE: `None`) |
| `IIF(c, a, b)` | `ax.iif(c, a, b)` |
| `Null()` | `None` |
| `IsNull(x)`, `IsEmpty(x)` | `ax.isnull(x)`, `ax.isempty(x)` |
| other functions | the same name in lower case (`Round` is `ax.round_`, `Min`/`Max` are `ax.min_`/`ax.max_`) |
| `%` | not an operator in Alteryx: the expression is invalid; use `Mod` |
| `//` and `/* */` | comments: drop them |
| `[Row-1:Field]` | Multi-Row Formula only: see mapping.md |
| `[User.X]`, `[Engine.WorkflowDirectory]` | the workflow constant's saved value (Properties/Constants), or an environment variable named in the decision record |

A function not in the module and not in [semantics.md](semantics.md) is not guessed: add it to the module with its documented rule and a test, or leave the tool as a loud stub (`raise NotImplementedError("ALTERYX-CAVEAT: <function> is not translated")`) and say so in the decision record. `SmartRound`, `GetVal`, `GetEnvironmentVariable`, `Message`, `ConvertFromCodePage`, `MD5_UNICODE`, `IsInteger`, spatial functions other than the ones in semantics.md, and DateTime languages other than English have no documented rule this skill can implement.

Keep the original expression as a comment above its translation, so a reviewer can compare them.

## Tests to copy

These hold the documented examples. Put them in `tests/test_alteryx_ops.py`; they must pass before any workflow that uses the module is accepted.

```python
from my_project.defs.shared import alteryx_ops as ax   # your package name


def test_null_and_case_rules():
    assert ax.eq("ABC", "abc") and ax.eq(None, None) and not ax.eq(1, None)
    assert ax.lt("A", "b") and ax.lt("a", "B") and not ax.lt(1, None) and not ax.gt(1, None)
    assert ax.le(None, None) and not ax.le(None, 1)
    assert ax.add("a", None) == "a" and ax.add(1, None) is None and ax.div(7, 2) == 3.5 and ax.div(1, 0) is None


def test_round_mod_tonumber():
    assert ax.round_(55.34, 2) == 56 and ax.round_(1.227, 0.01) == 1.23 and ax.round_(1.25, 0.1) == 1.3
    assert ax.round_(-1.5, 1) == -1 and ax.round_(-25, 10) == -20 and ax.round_(-25, -10) == -30 and ax.round_(15, -10) == 10
    assert ax.mod(-6, 4) == -2 and ax.mod(6, -4) == 2 and ax.mod(6, 0.4) is None
    assert ax.tonumber("2022 June") == 2022 and ax.tonumber("June 2022") == 0 and ax.tonumber("6/1/2022") == 6
    assert ax.tonumber("2022 5:00:00") == 20225 and ax.tonumber(None) == 0 and ax.tonumber(None, 0, 1) is None


def test_strings_and_dates():
    assert ax.substring("949-222-4356", 4, 6) == "222-43" and ax.trim("!see instructions!!!", "!") == "see instructions"
    assert ax.replacechar("@a#b%c", "@,#,%", "_") == "_a_b_c" and ax.contains("123ABC", "abc") and not ax.contains("123ABC", "abc", 0)
    assert ax.findstring("record", "c") == 2 and ax.left("abc", 9) == "abc" and ax.tostring(10.4, 2) == "10.40"
    assert ax.datetimeadd("2016-01-30", 1, "month") == "2016-02-29"
    assert ax.datetimediff("2016-02-14", "2016-01-15", "months") == 0 and ax.datetimediff("2017-02-28", "2016-02-29", "months") == 11
    assert ax.datetimediff("2020-01-01 00:59:59", "2020-01-01 00:00:00", "hours") == 0
    assert ax.datetimeparse("2024/01/15", "%Y-%m-%d") == "2024-01-15" and ax.datetimeformat("2024-01-15", "%Y-%m") == "2024-01"
```
