# Helper module: Alteryx semantics in plain Python

**Look at [pipeline-mode.md](pipeline-mode.md#expressions-as-sql) first**: most expressions have an exact SQL form there and need no Python. Use this module for what is left: a function that table does not have, `multi_row` formulas that read their own result, dictionary order. Copy only the functions you call and the ones they use, with their tests, and call them from a `call_python` step.

pandas does not behave like Alteryx: `==` is case-sensitive, NaN propagates through comparisons, `round` is banker's rounding, `%` follows the divisor's sign, and errors in `eval` become NaN. It lives once per project, at `src/<pkg>/defs/shared/alteryx_ops.py`. It holds only the rules in [semantics.md](semantics.md); every function names the rule it implements. Add a function here (with a test) before using an Alteryx function it does not have; never fall back to pandas `eval` or to the `formula` / `filter` components for an Alteryx expression.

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
import hashlib
import math
import os
import random
import re
import struct
import unicodedata
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path, PureWindowsPath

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


_POSIX = {"alpha": "a-zA-Z", "digit": "0-9", "alnum": "a-zA-Z0-9", "upper": "A-Z", "lower": "a-z", "space": r"\s",
          "blank": r" \t", "punct": r"!-/:-@\[-`{-~", "xdigit": "0-9A-Fa-f", "word": r"\w", "cntrl": r"\x00-\x1f\x7f",
          "print": r"\x20-\x7e", "graph": r"\x21-\x7e"}


def boost_re(p):
    """Alteryx regex syntax is Boost/Perl. Python reads most patterns the same; these are rewritten: \\< and \\> (word
    start / end; Python reads a literal < >), [[:alpha:]]-style classes, \\Q...\\E (literal text), \\h (space or tab)."""
    out, i, n, in_cls = [], 0, len(p), False
    while i < n:
        c = p[i]
        if c == "\\" and i + 1 < n:
            d = p[i + 1]
            if d == "Q":
                j = p.find("\\E", i + 2)
                out.append(re.escape(p[i + 2:] if j < 0 else p[i + 2:j]))
                i = n if j < 0 else j + 2
                continue
            if not in_cls and d in "<>":
                out.append(r"\b(?=\w)" if d == "<" else r"\b(?<=\w)")
            elif d == "h":
                out.append(r" \t" if in_cls else r"[ \t]")
            else:
                out.append(c + d)
            i += 2
            continue
        j = p.find(":]", i)
        if in_cls and p.startswith("[:", i) and j > 0 and p[i + 2:j] in _POSIX:
            out.append(_POSIX[p[i + 2:j]])
            i = j + 2
            continue
        if c == "[" and not in_cls:
            in_cls, i = True, i + 1
            out.append(c)
            if p[i:i + 1] == "^":
                out.append("^")
                i += 1
            if p[i:i + 1] == "]":          # a ] first in a class is a literal
                out.append(r"\]")
                i += 1
            continue
        if c == "]" and in_cls:
            in_cls = False
        out.append(c)
        i += 1
    return "".join(out)


def _rx_flags(icase):                  # icase defaults to 1 (case-insensitive); Null counts as 1
    return re.IGNORECASE if isnull(icase) or icase else 0


def regex_match(s, pattern, icase=1):  # the whole string must match; . also matches a line break
    if isnull(s):
        return False
    return re.fullmatch(boost_re(pattern), str(s), _rx_flags(icase) | re.S) is not None


def regex_replace(s, pattern, repl, icase=1):  # all matches; $1 groups
    if isnull(s):
        return None
    r = re.sub(r"\$(\d+)", r"\\g<\1>", "" if isnull(repl) else str(repl))
    return re.sub(boost_re(pattern), r, str(s), flags=_rx_flags(icase))


def regex_countmatches(s, pattern, icase=1):
    return 0 if isnull(s) else len(re.findall(boost_re(pattern), str(s), _rx_flags(icase)))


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
    if s and s[0] in "+-":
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


def tostring(x, num_dec=None, thousands=0, dec_sep="."):
    """ToString(10.4, 2) = "10.40"; ToString(1234567, 0, 1) = "1,234,567" (thousands: 1 for ",", or the separator).
    Rounding when num_dec drops digits is UNCONFIRMED (Python's)."""
    if isnull(x):
        return None
    if isinstance(x, str):
        return x
    if isinstance(x, bool):
        return "True" if x else "False"
    if num_dec is not None and isinstance(x, (int, float)):
        txt = f"{float(x):.{int(num_dec)}f}" if isinstance(x, float) or int(num_dec) > 0 else str(int(x))
    elif isinstance(x, float) and x.is_integer():
        txt = str(int(x))
    else:
        txt = str(x)
    neg, (ip, _, fp) = txt.startswith("-"), txt.lstrip("-").partition(".")
    sep = "," if thousands in (1, "1", True) else ("" if thousands in (0, "0", "", False, None) else str(thousands))
    if sep and ip.isdigit():
        ip = f"{int(ip):,}".replace(",", sep)
    return ("-" if neg else "") + ip + ((dec_sep or ".") + fp if fp else "")


def to_type(v, alteryx_type, size=None, scale=None):
    """A Formula / Select output value converted to its saved Alteryx type: text truncated to its size, doubles to
    integers half away from zero, out-of-range integers become Null (UNCONFIRMED), text to numbers through ToNumber,
    FixedDecimal rounded to its scale (Null when it does not fit its size), Float to single precision."""
    if isnull(v):
        return None
    t = alteryx_type
    if t in INT_RANGES or t in FLOAT_TYPES:
        if isinstance(v, str):
            v = tonumber(v)
        elif isinstance(v, bool):
            v = int(v)
        if t in INT_RANGES:
            r = v if isinstance(v, int) else int(math.floor(abs(v) + 0.5)) * (1 if v >= 0 else -1)
            lo, hi = INT_RANGES[t]
            return r if lo <= r <= hi else None
        if t == "FixedDecimal" and scale not in (None, ""):
            sc = int(scale)
            r = math.floor(abs(v) * 10**sc + 0.5) / 10**sc * (1 if v >= 0 else -1)
            return None if size not in (None, "") and len(f"{r:.{sc}f}") > int(size) else r
        if t == "Float":
            return struct.unpack("f", struct.pack("f", float(v)))[0]
        return float(v)
    if t in STRING_TYPES:
        s = tostring(v)
        return s[: int(size)] if size not in (None, "", "0", 0) else s
    if t == "Bool":
        return v.strip().lower() in ("true", "t", "1", "-1", "yes") if isinstance(v, str) else bool(v)
    if t in ("Date", "DateTime", "Time"):
        d = _to_dt(v)
        return None if d is None else d.strftime({"Date": "%Y-%m-%d", "DateTime": "%Y-%m-%d %H:%M:%S", "Time": "%H:%M:%S"}[t])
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
    try:
        return _dt.datetime(y, mo, d, h, mi, s)
    except ValueError:                # 2026-02-30: no such date
        return None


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


def strptime_years(txt, f):          # %Y and %y both read 4 or 2 digits; 2 digits fall in the current year -66 .. +33
    tries = [(f.replace("%y", "%Y"), False), (f.replace("%Y", "%y"), True)] if ("%y" in f or "%Y" in f) else [(f, False)]
    for ff, two in tries:
        try:
            d = _dt.datetime.strptime(txt, ff)
        except ValueError:
            continue
        if two:
            base = _dt.date.today().year - 66
            d = d.replace(year=base + ((d.year % 100 - base) % 100))
        return d
    return None


def datetimeparse(s, fmt):            # '/' and '-' are interchangeable; runs of whitespace match one space; mismatch -> Null
    if isnull(s):
        return None
    f = re.sub(r"\s+", " ", _fmt(fmt)).replace("/", "-")
    d = strptime_years(re.sub(r"\s+", " ", str(s).strip()).replace("/", "-"), f)
    if d is None:
        return None
    has_time = any(c in f for c in ("%H", "%I", "%M", "%S"))
    return d.strftime("%Y-%m-%d %H:%M:%S" if has_time else "%Y-%m-%d")


def datetimetrim(dt, t):              # truncates, never rounds
    d = _to_dt(dt)
    if d is None:
        return None
    t = str(t).strip().lower()
    z = {"hour": 0, "minute": 0, "second": 0, "microsecond": 0}
    if t == "lastofmonth":
        return d.replace(day=calendar.monthrange(d.year, d.month)[1], hour=23, minute=59, second=59).strftime("%Y-%m-%d %H:%M:%S")
    r = {"year": dict(month=1, day=1, **z), "month": dict(day=1, **z), "firstofmonth": dict(day=1, **z), "day": z,
         "hour": dict(minute=0, second=0, microsecond=0), "minute": dict(second=0, microsecond=0),
         "second": dict(microsecond=0), "seconds": dict(microsecond=0)}.get(t)
    if r is None:
        raise ValueError(f"DateTimeTrim unit {t!r} is not translated")
    return d.replace(**r).strftime("%Y-%m-%d %H:%M:%S")


def datetimenow():                    # the run host's local time when the asset runs
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def datetimetoday():
    return _dt.date.today().strftime("%Y-%m-%d")


def datetimefirstofmonth():
    return datetimetrim(datetimenow(), "month")


def datetimelastofmonth():
    return datetimetrim(datetimenow(), "lastofmonth")


def _part(attr):                      # DateTimeYear .. DateTimeSeconds; a bare time has no year/month/day (Null)
    def f(dt):
        if isinstance(dt, str) and re.fullmatch(r"\s*\d{2}:\d{2}(:\d{2})?\s*", dt):
            if attr in ("year", "month", "day"):
                return None
            dt = "1900-01-01 " + dt.strip()
        d = _to_dt(dt)
        return None if d is None else getattr(d, attr)
    return f


datetimeyear, datetimemonth, datetimeday = _part("year"), _part("month"), _part("day")
datetimehour, datetimeminutes, datetimeseconds = _part("hour"), _part("minute"), _part("second")
_EPOCH = _dt.datetime(1899, 12, 30)   # ToDate / ToDateTime of a number: days since 1899-12-30 (Excel style)


def todate(x):
    if isnull(x):
        return None
    d = _EPOCH + _dt.timedelta(days=int(float(x))) if isinstance(x, (int, float)) else _to_dt(x)
    return None if d is None else d.strftime("%Y-%m-%d")


def todatetime(x):
    if isnull(x):
        return None
    d = _EPOCH + _dt.timedelta(days=float(x)) if isinstance(x, (int, float)) else _to_dt(x)
    return None if d is None else d.strftime("%Y-%m-%d %H:%M:%S")


# ---- Math, bits, random -------------------------------------------------------------------------------------------------
def _num1(f):
    def g(x):
        if isnull(x):
            return None
        try:
            return f(float(x))
        except (ValueError, OverflowError):
            return None
    return g


sqrt, exp, log, log10 = _num1(math.sqrt), _num1(math.exp), _num1(math.log), _num1(math.log10)


def abs_(x):
    return None if isnull(x) else abs(x)


def sign(x):
    return None if isnull(x) else (x > 0) - (x < 0)


def pi():
    return math.pi


def pow_(x, e):
    if isnull(x) or isnull(e):
        return None
    try:
        return float(x) ** float(e)
    except (OverflowError, ZeroDivisionError):
        return None


def _mult(x, mult, fn):               # Ceil / Floor(x, mult): mult must be > 0; no mult gives an integer
    if isnull(x) or (mult is not None and isnull(mult)):
        return None
    if mult is None:
        return int(fn(float(x)))
    if float(mult) <= 0:
        raise ValueError("CEIL/FLOOR multiple must be greater than 0")
    r = round(fn(float(x) / float(mult)) * float(mult), 12)
    return int(r) if r.is_integer() else r


def ceil(x, mult=None):
    return _mult(x, mult, math.ceil)


def floor(x, mult=None):
    return _mult(x, mult, math.floor)


def between(x, lo, hi):               # inclusive; case-blind for text; any Null -> False
    return not (isnull(x) or isnull(lo) or isnull(hi)) and ge(x, lo) and le(x, hi)


def bound(x, lo, hi):                 # clamp
    return None if isnull(x) else (lo if lt(x, lo) else hi if gt(x, hi) else x)


def bitand(a, b):
    return None if isnull(a) or isnull(b) else int(a) & int(b)


def bitor(a, b):
    return None if isnull(a) or isnull(b) else int(a) | int(b)


def bitxor(a, b):
    return None if isnull(a) or isnull(b) else int(a) ^ int(b)


def rand():                           # not Alteryx's generator: values differ from Alteryx and run to run (declare)
    return random.random()


def randint(n):
    return random.randint(0, int(n))


# ---- More strings, files, types -----------------------------------------------------------------------------------------
def replacefirst(s, target, repl):    # case-sensitive (UNCONFIRMED)
    return None if isnull(s) else str(s).replace(target, "" if isnull(repl) else repl, 1)


def reversestring(s):
    return None if isnull(s) else str(s)[::-1]


def countwords(s):
    return 0 if isnull(s) else len(str(s).split())


def chartoint(s):
    return None if isnull(s) or str(s) == "" else ord(str(s)[0])


def chartochar(n):
    return None if isnull(n) else chr(int(n))


def md5_ascii(s):                     # text encoded as Latin-1 before hashing
    return None if isnull(s) else hashlib.md5(str(s).encode("latin-1", "replace")).hexdigest()


def escapexmlmetacharacters(s):
    if isnull(s):
        return None
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&apos;")


def decomposeunicodeformatch(s):      # accents removed (NFKD), lower case
    if isnull(s):
        return None
    return "".join(c for c in unicodedata.normalize("NFKD", str(s)) if not unicodedata.combining(c)).lower()


def filegetfilename(s):               # the name without its extension (Windows path rules)
    return None if isnull(s) else PureWindowsPath(str(s)).stem


def filegetext(s):                    # the extension with its dot
    return None if isnull(s) else PureWindowsPath(str(s)).suffix


def filegetdir(s):                    # the folder, ending with a backslash (UNCONFIRMED)
    if isnull(s):
        return None
    p = str(PureWindowsPath(str(s)).parent)
    return p if p.endswith("\\") else p + "\\"


def fileexists(s):                    # on the machine running the asset; relative paths under ALTERYX_DATA_DIR
    if isnull(s):
        return False
    p = Path(str(s).replace("\\", "/"))
    return (p if p.is_absolute() else Path(os.environ.get("ALTERYX_DATA_DIR", ".")) / p).exists()


def isnumber(v):                      # True for a number value only; numeric-looking text is not a number
    return isinstance(v, (int, float)) and not isinstance(v, bool) and not isnull(v)


def isstring(v):
    return isinstance(v, str)


# ---- Sort order, constants, app questions -------------------------------------------------------------------------------
def dict_key(v):
    """Sort key for Alteryx dictionary order (Sort with SortInfo@locale not "0", Join's J order, Cross Tab columns):
    Null first, then numbers, then text case-blind with lower case first, digit runs as numbers, punctuation first."""
    if isnull(v):
        return (0,)
    if isinstance(v, (int, float)):
        return (1, float(v))
    parts = []
    for tok in re.findall(r"\d+|\D", str(v)):
        parts.append((1, int(tok), False) if tok.isdigit() else (2, tok.casefold(), tok.isupper()) if tok.isalpha() else (0, tok, False))
    return (2, tuple(parts))


def engine_constant(name):            # [Engine.X]: env ALTERYX_ENGINE_<X> wins; WorkflowDirectory = ALTERYX_DATA_DIR
    key = "ALTERYX_ENGINE_" + re.sub(r"[^0-9A-Za-z]+", "_", name).upper()
    if name.lower() == "iterationnumber":
        return int(os.environ.get(key, "0"))
    if key in os.environ:
        return os.environ[key]
    if name.lower() == "workflowdirectory":
        return os.environ.get("ALTERYX_DATA_DIR", os.getcwd())
    raise KeyError(f"[Engine.{name}] has no value: set {key}")


def app_value(text):                  # an app / macro answer as Alteryx types it: True/False, integer, number or text
    if text is None:
        return None
    t = str(text).strip()
    if t.lower() in ("true", "false"):
        return t.lower() == "true"
    if re.fullmatch(r"[+-]?\d+", t):
        return int(t)
    try:
        return float(t)
    except ValueError:
        return text


# ---- Running a Formula / Filter -----------------------------------------------------------------------------------------
def apply_formula(df, fields):
    """Formula tool: fields is [(name, alteryx_type, size, fn(row) -> value[, scale])], applied in order, so a later
    expression sees the columns written before it. An exception fails the asset (Alteryx stops; pandas would write NaN)."""
    out = df.copy()
    for name, typ, size, fn, *scale in fields:
        rows = out.to_dict("records")
        vals = [to_type(fn(r), typ, size, scale[0] if scale else None) for r in rows]
        out[name] = pd.array(vals, dtype="Int64") if typ in INT_RANGES else vals      # integers stay whole beside a Null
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
| `[User.X]` | the workflow constant's saved value (Properties/Constants; numeric when `IsNumeric`), or a `dg.Config` field |
| `[Engine.X]` | `ax.engine_constant("X")` (`WorkflowDirectory` is `ALTERYX_DATA_DIR`; `IterationNumber` is the iterative-macro loop counter from 0) |
| an app or macro question read by name | `ax.app_value(<config field>)`, the config field defaulting to the answer saved with the app |
| `ST_Area`, `ST_Distance`, other `ST_` functions | [tool-recipes.md](tool-recipes.md#spatial) (shapely + pyproj, objects as GeoJSON text) |

**Gotchas.** Write every helper call with the arguments the expression gives, in its order (`Contains(s, t, 0)` is `ax.contains(s, t, 0)`). `ax.iif` evaluates both branches before choosing, so a branch that raises fails the row even when not taken: write such an IF as a Python conditional expression (`a if ax.truth(c) else b`). `Rand` and `RandInt` cannot reproduce Alteryx's values: declare it. `DateTimeNow`, `DateTimeToday` and the month functions read the run host's clock and time zone.

A function not in the module is not guessed: add it with its documented rule from [semantics.md](semantics.md) and a test (`FindNth`, `GetLeft`, `GetRight`, `GetPart`, `MinIDX`, `MaxIDX`, `DateTimeStart` and the sub-second units are documented there but not written here), or leave the tool as a loud stub (`raise NotImplementedError("ALTERYX-CAVEAT: <function> is not translated")`) and say so in the decision record. `SmartRound`, `GetVal`, `GetEnvironmentVariable`, `Message`, `ConvertFromCodePage`, `MD5_UNICODE`, `IsInteger`, and spatial functions not in [tool-recipes.md](tool-recipes.md#spatial) (`ST_Buffer`, `ST_Union`, ...) have no documented rule this skill can implement. For DateTime languages other than English, use the month and day name table in [tool-recipes.md](tool-recipes.md).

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
    assert ax.tonumber("") == 0 and ax.tonumber("-") == 0 and ax.tonumber("2022 5:00:00") == 20225 and ax.tonumber(None) == 0 and ax.tonumber(None, 0, 1) is None


def test_strings_and_dates():
    assert ax.substring("949-222-4356", 4, 6) == "222-43" and ax.trim("!see instructions!!!", "!") == "see instructions"
    assert ax.replacechar("@a#b%c", "@,#,%", "_") == "_a_b_c" and ax.contains("123ABC", "abc") and not ax.contains("123ABC", "abc", 0)
    assert ax.findstring("record", "c") == 2 and ax.left("abc", 9) == "abc" and ax.tostring(10.4, 2) == "10.40"
    assert ax.datetimeadd("2016-01-30", 1, "month") == "2016-02-29"
    assert ax.datetimediff("2016-02-14", "2016-01-15", "months") == 0 and ax.datetimediff("2017-02-28", "2016-02-29", "months") == 11
    assert ax.datetimediff("2020-01-01 00:59:59", "2020-01-01 00:00:00", "hours") == 0
    assert ax.datetimeparse("2024/01/15", "%Y-%m-%d") == "2024-01-15" and ax.datetimeformat("2024-01-15", "%Y-%m") == "2024-01"
    assert ax.datetimeparse("05-03-2021", "%d/%m/%Y") == "2021-03-05" and ax.datetimeparse("5 March", "%d/%m/%Y") is None
    assert ax.datetimetrim("2021-02-17 10:11:12", "lastofmonth") == "2021-02-28 23:59:59" and ax.todate(2) == "1900-01-01"
    assert ax.datetimeadd("2026-02-30", 1, "day") is None and ax.datetimemonth("11:43:23") is None and ax.datetimehour("2021-03-05") == 0


def test_regex_types_and_more():
    assert ax.regex_match("Hello", "h.*") and not ax.regex_match("Hello", "ell")
    assert ax.regex_replace("a1b22", r"(\d+)", "<$1>") == "a<1>b<22>" and ax.regex_countmatches("aAa", "a") == 3
    assert ax.regex_match("cat dog", r"\<cat\> dog") and ax.regex_match("ab1", "[[:alpha:]]+[[:digit:]]")
    assert ax.to_type("12abc", "Int32") == 12 and ax.to_type(2.5, "Int32") == 3 and ax.to_type(-2.5, "Int32") == -3
    assert ax.to_type(300, "Byte") is None and ax.to_type("abcdef", "V_String", "3") == "abc"
    assert ax.to_type(1234.567, "FixedDecimal", "7", "2") == 1234.57 and ax.to_type(1234.567, "FixedDecimal", "7", "3") is None
    assert ax.tostring(1234567, 0, 1) == "1,234,567" and ax.tonumber("1,234.5") == 1234.5
    assert ax.ceil(1.2) == 2 and ax.floor(-1.2) == -2 and ax.ceil(12, 5) == 15 and ax.between("b", "A", "C")
    assert ax.countwords("Basic Variables Age:Female (Pop)Age 1") == 5 and ax.padleft("7", 3, "0x") == "007"
    assert sorted(["b", "10", "B", "a", "2"], key=ax.dict_key) == ["2", "10", "a", "b", "B"]
```
