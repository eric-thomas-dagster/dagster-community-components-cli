# SnapLogic expressions

SnapLogic expressions are JavaScript-like and run against the current document (`$`), pipeline parameters (`_name`) and a library of functions. A setting is an expression only when its `expression` flag is `true` in the export (`{"value": "$qty * 2", "expression": true}`); otherwise its value is a literal, even if it looks like an expression.

Translate only what you can translate exactly. JavaScript's coercion rules (`"1" == 1`, `"a" + 1`, truthiness of `""` and `0`) are not something this skill can show SnapLogic shares, so the translation is **strict**: a cross-type comparison, a non-boolean condition, a missing field (unless the snap sets null-safe access), or text concatenated with an object raises instead of coercing. A strict failure on real data is a finding to resolve with the pipeline's owner, not a reason to loosen the rule.

## Contents

- [The helper module](#the-helper-module)
- [The document helpers](#the-document-helpers)
- [Translation table](#translation-table)
- [Translate with a declared difference](#translate-with-a-declared-difference)
- [Do not translate](#do-not-translate)
- [Tests to copy](#tests-to-copy)

## The helper module

Write it once per project at `src/<pkg>/defs/shared/sl_ops.py`.

```python
"""Strict evaluation helpers for translated SnapLogic expressions.

Copied from the migrating-snaplogic-to-dagster-slim skill (references/expressions.md). Anything whose meaning depends on
JavaScript's coercion rules raises SnapLogicCaveat instead of guessing.
"""
import copy
import re
from datetime import timezone
from decimal import Decimal
from zoneinfo import ZoneInfo


class SnapLogicCaveat(RuntimeError):
    """Raised where SnapLogic's behaviour is not reproduced; the message starts with SNAPLOGIC-CAVEAT."""

    def __init__(self, msg: str):
        super().__init__(f"SNAPLOGIC-CAVEAT: {msg}")


_MISSING = object()


def parse_path(path: str) -> list:
    """'$a.b', '$.a.b', "$['k']", 'a.b' -> ['a', 'b'] / ['k']; '$' -> []."""
    p = path.strip()
    if p in ("$", ""):
        return []
    m = re.fullmatch(r"\$?\[\s*(['\"])(.+)\1\s*\]", p)
    if m:
        return [m.group(2)]
    p = p[1:] if p.startswith("$") else p
    p = p[1:] if p.startswith(".") else p
    if re.search(r"[\[\]*(){}\s]", p):
        raise SnapLogicCaveat(f"path {path!r} is not a plain path")
    return p.split(".")


def get(doc, path, null_safe: bool = False):
    """$a.b: a missing field raises unless the snap has null-safe access (then None)."""
    cur = doc
    for part in parse_path(path) if isinstance(path, str) else path:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        elif null_safe:
            return None
        else:
            raise SnapLogicCaveat(f"field {path!r} is missing from the document")
    return cur


def set_path(doc: dict, path, value) -> None:
    """Mapper target path: creates intermediate objects. '$' replaces the whole document with an object."""
    parts = parse_path(path) if isinstance(path, str) else path
    if not parts:
        if not isinstance(value, dict):
            raise SnapLogicCaveat(f"a Mapper target of '$' needs an object, not {_kind(value)}")
        new = copy.deepcopy(value)
        doc.clear()
        doc.update(new)
        return
    cur = doc
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
        if not isinstance(cur, dict):
            raise SnapLogicCaveat(f"target {path!r} goes through a non-object")
    cur[parts[-1]] = value


def has_path(doc, path) -> bool:
    """$.hasPath: the path exists, also when its value is null."""
    try:
        get(doc, path)
        return True
    except SnapLogicCaveat:
        return False


def has_own(doc, key) -> bool:
    """$.hasOwnProperty: false when the key is missing or its value is null."""
    return isinstance(doc, dict) and doc.get(key) is not None


def _kind(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float, Decimal)):  # Decimal: database drivers and json_load
        return "number"
    if isinstance(v, str):
        return "string"
    return type(v).__name__


def eq(a, b, strict: bool = False):
    """== / ===: same kind compared by value; null equals only null; any other cross-kind comparison raises."""
    if a is None or b is None:
        return a is None and b is None
    if _kind(a) != _kind(b):
        raise SnapLogicCaveat(f"comparison of {_kind(a)} with {_kind(b)} ({a!r}, {b!r}) is not converted")
    return a == b


def ne(a, b, strict: bool = False):
    return not eq(a, b, strict)


def _order(a, b, op):
    if (a is None and _kind(b) == "number") or (b is None and _kind(a) == "number"):
        # null counts as 0 in JavaScript and as unknown in SQL; only a result both agree on (false) is used
        x, y = a or 0, b or 0
        if {"<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y}[op]:
            raise SnapLogicCaveat(f"ordering of null and a number ({a!r} {op} {b!r}) is not converted")
        return False
    if _kind(a) != _kind(b) or _kind(a) not in ("number", "string"):
        raise SnapLogicCaveat(f"ordering of {_kind(a)} and {_kind(b)} ({a!r} {op} {b!r}) is not converted")
    return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]


def lt(a, b):
    return _order(a, b, "<")


def gt(a, b):
    return _order(a, b, ">")


def le(a, b):
    return _order(a, b, "<=")


def ge(a, b):
    return _order(a, b, ">=")


def b(v) -> bool:
    """A condition (Filter, Router, ?:, &&, ||, !) must be a boolean."""
    if not isinstance(v, bool):
        raise SnapLogicCaveat(f"condition value {v!r} is not a boolean")
    return v


def concat(*parts):
    """'+' with text: strings and numbers join as text, null as 'null' (seen in SnapLogic's output); others raise."""
    out = []
    for p in parts:
        if p is None:
            out.append("null")
            continue
        if _kind(p) not in ("string", "number"):  # a date too: str(date) is not SnapLogic's text
            raise SnapLogicCaveat(f"concatenating {_kind(p)} {p!r} to text is not converted")
        out.append(str(int(p)) if isinstance(p, float) and p.is_integer() else str(p))
    return "".join(out)


def add(a, b):
    """'+' of two values whose types are not known from the expression: numbers add, text joins, anything else raises."""
    if _kind(a) == "number" and _kind(b) == "number":
        return a + b
    if isinstance(a, str) or isinstance(b, str):
        return concat(a, b)
    raise SnapLogicCaveat(f"{_kind(a)} + {_kind(b)} is not converted")


def parse_int(v):
    """parseInt: the leading whole number of a text or number."""
    m = re.match(r"\s*([+-]?\d+)", str(v)) if v is not None and not isinstance(v, bool) else None
    if not m:
        raise SnapLogicCaveat(f"parseInt({v!r}) is not a number")
    return int(m.group(1))


def parse_float(v):
    """parseFloat: the leading number of a text or number ('12.34.56' is 12.34)."""
    m = re.match(r"\s*([+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?)", str(v)) if v is not None and not isinstance(v, bool) else None
    if not m:
        raise SnapLogicCaveat(f"parseFloat({v!r}) is not a number")
    return float(m.group(1))


def date_text(d):
    """The text of a date value (.toString(), or a date written by a formatter): 2026-06-28T00:00:00.000Z."""
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def sprintf(fmt, *args):
    """'text %s'.sprintf(a, b): only %s, %d and %% are converted."""
    if re.search(r"%(?![sd%])", fmt):
        raise SnapLogicCaveat(f"sprintf format {fmt!r} is not converted")
    return fmt % tuple(concat(a) for a in args)


def length(v):
    if not isinstance(v, (str, list)):
        raise SnapLogicCaveat(f".length of {_kind(v)} is not converted")
    return len(v)


def _s(v, method):
    if not isinstance(v, str):
        raise SnapLogicCaveat(f".{method}() on {_kind(v)} is not converted")
    return v


def lower(v):
    return _s(v, "toLowerCase").lower()


def upper(v):
    return _s(v, "toUpperCase").upper()


def trim(v):
    return _s(v, "trim").strip()


def startswith(v, t):
    return _s(v, "startsWith").startswith(t)


def endswith(v, t):
    return _s(v, "endsWith").endswith(t)


def index_of(v, t):
    return _s(v, "indexOf").find(t)


def split(v, sep):
    return _s(v, "split").split(sep)


def contains(v, t):
    return _s(t, "contains") in _s(v, "contains")


def at(v, i):
    """x[i] on a list."""
    if not isinstance(v, list) or not 0 <= i < len(v):
        raise SnapLogicCaveat(f"index [{i}] of {_kind(v)} is out of range or not a list")
    return v[i]


def local_date_text(d, zone="UTC", fmt=""):
    """toLocaleDateTimeString; `fmt` is a strftime pattern, without one the text is 2024-03-29T00:00:00.000."""
    local = d.astimezone(ZoneInfo(zone))
    return local.strftime(fmt) if fmt else local.strftime("%Y-%m-%dT%H:%M:%S.") + f"{local.microsecond // 1000:03d}"


def deep_copy(doc):
    """Copy snap: each output view gets its own copy."""
    return copy.deepcopy(doc)
```

## The document helpers

Write this once per project at `src/<pkg>/defs/shared/sl_docs.py`, next to `sl_ops.py`: the parser, formatter, join and splitter rules that most pipelines share ([snap-rules.md](snap-rules.md) has the reasons). Its CSV and JSON output matched files written by SnapLogic byte for byte.

```python
"""SnapLogic's file and document rules (migrating-snaplogic-to-dagster-slim, references/expressions.md)."""
import csv
import io
import json
import os
from decimal import Decimal
from pathlib import Path

from my_project.defs.shared import sl_ops as sl   # your package name


def file_path(p: str) -> Path:
    """A path with no scheme: SnapLogic's file store, under SNAPLOGIC_FILE_ROOT."""
    return Path(os.environ["SNAPLOGIC_FILE_ROOT"]) / p.lstrip("/")


def json_load(text):
    """JSON with decimals kept as written, so 62.0 and 1.10 come out again as they came in."""
    return json.loads(text, parse_float=Decimal)


def csv_parse(data: bytes, columns=None, delimiter=",", quote='"', skip_lines=0) -> list:
    """CSV Parser. Every value is text; spaces around unquoted values are dropped, inside quotes they stay."""
    text = data.decode("utf-8-sig")
    rows, row, cell, quoted, was_quoted, i = [], [], [], False, False, 0

    def end_cell():
        nonlocal cell, was_quoted
        value = "".join(cell)
        row.append(value if was_quoted else value.strip(" "))
        cell, was_quoted = [], False

    while i < len(text):
        ch = text[i]
        if quoted:
            if ch == quote and text[i + 1:i + 2] == quote:
                cell.append(quote)
                i += 1
            elif ch == quote:
                quoted = False
            else:
                cell.append(ch)
        elif ch == quote and not "".join(cell).strip(" "):
            cell, quoted, was_quoted = [], True, True
        elif ch == delimiter:
            end_cell()
        elif ch in "\r\n":
            end_cell()
            rows.append(row)
            row = []
            i += text[i:i + 2] == "\r\n"
        elif not (was_quoted and ch == " "):
            cell.append(ch)
        i += 1
    if quoted:
        raise ValueError("CSV Parser: a quoted value is not closed")
    if cell or row or was_quoted:
        end_cell()
        rows.append(row)
    rows = rows[skip_lines:]
    if columns is None:
        if not rows:
            return []
        columns, rows = rows[0], rows[1:]
    docs = []
    for r in rows:
        if not any(c.strip() for c in r):
            continue
        if len(r) > len(columns):
            raise ValueError(f"CSV Parser: a row has {len(r)} values for {len(columns)} columns")
        docs.append({n: (r[k] if k < len(r) else None) for k, n in enumerate(columns)})
    return docs


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False, default=float) if isinstance(v, (dict, list)) else str(v)


def csv_format(docs: list, quote_all=True, header=True, delimiter=",") -> bytes:
    """CSV Formatter: the first document's keys are the columns; LF after every row; a number keeps its decimals (62.0)."""
    if not docs:
        return b""
    buf, names = io.StringIO(), list(docs[0])
    w = csv.writer(buf, delimiter=delimiter, quoting=csv.QUOTE_ALL if quote_all else csv.QUOTE_MINIMAL, lineterminator="\n")
    if header:
        w.writerow(names)
    w.writerows([_cell(d.get(n)) for n in names] for d in docs)
    return buf.getvalue().encode("utf-8")


def json_format(docs: list, pretty=False) -> bytes:
    """JSON Formatter: one array of all documents, no newline at the end ('[]' for none)."""
    kw = {"indent": 2, "separators": (",", " : ")} if pretty else {"separators": (",", ":")}
    return json.dumps(docs, ensure_ascii=False, default=float, **kw).encode("utf-8")


def merge_docs(left: dict, right: dict, label: str) -> dict:
    """A right field whose name the left has becomes <label>_<name>."""
    return {**left, **{(f"{label}_{k}" if k in left else k): v for k, v in right.items()}}


def merge_join(left: list, *rights) -> list:
    """Multi Join, joinType Merge: document i of each input; `rights` are (view label, documents)."""
    out = []
    for i in range(max(len(left), *(len(d) for _, d in rights))):
        doc = dict(left[i]) if i < len(left) else {}
        for label, docs in rights:
            doc = merge_docs(doc, docs[i], label) if i < len(docs) else doc
        out.append(doc)
    return out


def split_list(value) -> list:
    """JSON Splitter: each object is a document, text or a number becomes {"splitValue": x}."""
    items = value if isinstance(value, list) else [value]
    if any(isinstance(x, list) for x in items):
        raise sl.SnapLogicCaveat("JSON Splitter: an element that is a list is not converted")
    return [x if isinstance(x, dict) else {"splitValue": x} for x in items]
```

## Translation table

`doc` is the current document, `params` the pipeline parameters (a dict from the asset's `dg.Config`), `ns` the snap's null-safe access setting.

| SnapLogic | Python with `sl_ops as sl` |
|---|---|
| `"text"`, `'text'`, numbers, `true`, `false`, `null` | the same literal (`True`, `False`, `None`) |
| `$name`, `$a.b`, `$['odd key']` | `sl.get(doc, "a.b", ns)` |
| `$` | `doc` |
| `_param` | `params["param"]` |
| `a == b`, `a === b`, `a != b`, `a !== b` | `sl.eq(a, b)`, `sl.ne(a, b)` |
| `<`, `>`, `<=`, `>=` | `sl.lt`, `sl.gt`, `sl.le`, `sl.ge` |
| `a && b`, `a \|\| b`, `!a` | `(sl.b(a) and sl.b(b))`, `(sl.b(a) or sl.b(b))`, `(not sl.b(a))` |
| `c ? x : y` | `(x if sl.b(c) else y)` |
| `"lit" + x`, `x + "lit"` (one operand a string literal) | `sl.concat("lit", x)` |
| `$a + $b` (types not visible) | `sl.add(a, b)`, left to right |
| `$.get("k")`, `$.get("k", d)` | `doc.get("k")`, `doc.get("k", d)`: a missing key gives null, no error |
| `$.hasPath("a.b")`; `$a.hasOwnProperty("b")` | `sl.has_path(doc, "a.b")`; `sl.has_own(sl.get(doc, "a", ns), "b")`: false for a null value |
| `parseInt(x)`, `parseFloat(x)` | `sl.parse_int(x)`, `sl.parse_float(x)` |
| `x.contains(t)`; `x[0]` on a list | `sl.contains(x, t)`; `sl.at(x, 0)` |
| `"%s/%s".sprintf(a, b)` | `sl.sprintf("%s/%s", a, b)` |
| `$list.map(x => ...)`, `.map((x, i) => ...)`, `$list.filter(x => ...)` | a list comprehension (`enumerate` for the index); the body follows this table, and is a separate function when it is long |
| `$a.merge($b)`; `$a.extend($b)` | a recursive merge; `{**a, **b}` (shallow) |
| `[..].toObject(e => e.key, e => e.value)`, `$.mapKeys((v, k) => ...)`, `$o.filter((v, k) => ...)`, `.isEmpty()` | dict comprehensions; the value comes **first** in the arguments; `not x` |
| `jsonPath($, "a[*].b")`, `jsonPath($, "$.name")` | `[e["b"] for e in doc["a"]]`; a path with no wildcard gives the value itself |
| `$[_param]` | `sl.get(doc, [params["param"]], ns)` |
| `snap.in.totalCount` | the 1-based number of the document at that snap |
| `[a, b]` | `[a, b]` |
| `x.length` | `sl.length(x)` |
| `x.toLowerCase()`, `toUpperCase()`, `trim()` | `sl.lower(x)`, `sl.upper(x)`, `sl.trim(x)` |
| `x.startsWith(t)`, `endsWith(t)`, `indexOf(t)`, `split(s)` | `sl.startswith(x, t)`, `sl.endswith(x, t)`, `sl.index_of(x, t)`, `sl.split(x, s)` |

Keep the original expression as a comment above each translation.

## Translate with a declared difference

These have a documented meaning in SnapLogic's expression language reference (docs-snaplogic.atlassian.net, "Expression Language"). Read the page for the function before translating it, translate only the documented behaviour, and write a decision-record line `- expressions: <function> translated: <difference>`:

| SnapLogic | Python | Difference to check |
|---|---|---|
| `JSON.parse(s)` | `json.loads(s)` | error message on invalid JSON |
| `JSON.stringify(v)` | `json.dumps(v, separators=(",", ":"))` | key order and number formatting |
| arithmetic `+ - * /` on two numbers | Python arithmetic after checking both are numbers | integer division (`/` gives a float in JavaScript too) and float formatting |
| `Date.now()` | `datetime.now(timezone.utc)` | a date object; its text form is `sl.date_text(d)`, seen in SnapLogic's output as `2026-06-28T00:00:00.000Z` |
| `Date.parse(s[, format])` | parse the format given (Java patterns: `yyyy MM dd HH:mm`), or ISO; no zone in the text = the Snaplex's zone, UTC on SnapLogic's cloud | ask which zone a Groundplex runs in. `.toString()` as above; `.getTime()` milliseconds since 1970 |
| `d.toLocaleDateTimeString({format: "...", timeZone: "..."})` | `sl.local_date_text(d, zone, <the Java pattern as strftime>)` | the options are sometimes JSON text: same meaning. With no format the documented example gives `2024-03-29T00:00:00.000`. A misspelt option (`timezone`) is assumed ignored: declare. `EST` is a fixed -05:00, without daylight saving. On Windows `ZoneInfo` needs the `tzdata` package |
| `pipe.ruuid` | `context.run_id` | another identifier: fine as a correlation id, not where a value is compared with SnapLogic's |
| `pipe.startTime`, `pipe.label`, `snap.label` | the run's start time, the pipeline's name, the snap's label | text form of the time |
| `Digest.md5(s)`, `Base64.encode(s)` / `decode(s)` | `hashlib.md5(s.encode("utf-8")).hexdigest()`, `base64` | letter case and line breaks |

## Do not translate

`pipe.args` (the request of a triggered pipeline), `pipe.plexPath` and other `pipe.*`, `lib.*` (expression libraries imported by the pipeline: read the `.expr` file, then translate its functions one by one), `jsonPath(...)` with filters, `match` with patterns whose syntax Python does not share, the `match [...] { ... }` form, `.reduce`, `eval` of anything that is not a constant. Leave them loud: `raise SnapLogicCaveat("<expression> not translated: <reason>")` inside the asset, and list the expression in the report. Most frequent in public pipelines: `.hasPath`, `JSON.parse`, `.split`, `.get`, `parseFloat`, `Date.now()`, `.hasOwnProperty`, `pipe.*`, `.toLocaleDateTimeString`, arrow functions, `sprintf`.

## Tests to copy

```python
from datetime import datetime, timezone

import pytest
from my_project.defs.shared import sl_ops as sl   # your package name


def test_paths_and_nulls():
    doc = {"a": {"b": 1}, "odd key": "x"}
    assert sl.get(doc, "$a.b") == 1 and sl.get(doc, "$['odd key']") == "x" and sl.get(doc, "$.a.b") == 1
    assert sl.get(doc, "$missing", True) is None
    with pytest.raises(sl.SnapLogicCaveat):
        sl.get(doc, "$missing")
    out = {}
    sl.set_path(out, "$x.y", 2)
    assert out == {"x": {"y": 2}}


def test_strictness():
    assert sl.eq("a", "a") and sl.eq(None, None) and not sl.eq(None, 1)
    with pytest.raises(sl.SnapLogicCaveat):
        sl.eq("1", 1)
    with pytest.raises(sl.SnapLogicCaveat):
        sl.b("yes")
    assert sl.concat("id-", 7) == "id-7" and sl.concat("x", None) == "xnull"
    assert sl.add(1, 2) == 3 and sl.add("1", 2) == "12"
    with pytest.raises(sl.SnapLogicCaveat):
        sl.concat("x", {})
    assert sl.gt(None, 5) is False                    # both readings of null agree
    with pytest.raises(sl.SnapLogicCaveat):
        sl.lt(None, 5)                                # they do not


def test_values():
    doc = {"a": None}
    assert sl.has_path(doc, "a") and not sl.has_own(doc, "a")
    assert sl.parse_int("12px") == 12 and sl.parse_float("12.34.56") == 12.34
    out = {"old": 1}
    sl.set_path(out, "$", {"new": 2})
    assert out == {"new": 2}
    assert sl.date_text(datetime(2026, 6, 28, tzinfo=timezone.utc)) == "2026-06-28T00:00:00.000Z"
    assert sl.sprintf("/pets/%s", 7) == "/pets/7"


def test_dates_and_lists():
    d = datetime(2026, 7, 1, 16, 5, tzinfo=timezone.utc)
    assert sl.local_date_text(d, "US/Eastern", "%Y-%m-%d %H:%M") == "2026-07-01 12:05"
    assert sl.local_date_text(d) == "2026-07-01T16:05:00.000"
    assert sl.at([1, 2], 1) == 2 and sl.contains("island", "land")
    with pytest.raises(sl.SnapLogicCaveat):
        sl.concat("day ", d)
```

`tests/test_sl_docs.py`:

```python
import pytest
from my_project.defs.shared import sl_docs   # your package name


def test_csv():
    data = b'\xef\xbb\xbfa, b ,c\r\n1,  x y ," z "\r\n\r\n2,"q ""r"", s"\r\n3,"two\nlines",'
    assert sl_docs.csv_parse(data) == [{"a": "1", "b": "x y", "c": " z "}, {"a": "2", "b": 'q "r", s', "c": None},
                                       {"a": "3", "b": "two\nlines", "c": ""}]
    with pytest.raises(ValueError):
        sl_docs.csv_parse(b"a\n1,2\n")
    docs = [{"t": x, "ok": True, "n": None} for x in sl_docs.json_load("[62.0, 62, 1.10]")]
    assert sl_docs.csv_format(docs) == b'"t","ok","n"\n"62.0","true",""\n"62","true",""\n"1.10","true",""\n'
    assert sl_docs.csv_format([{"a": "x,y", "b": 1}], quote_all=False) == b'a,b\n"x,y",1\n' and sl_docs.csv_format([]) == b""


def test_json_join_and_split():
    assert sl_docs.json_format([]) == b"[]" and sl_docs.json_format([{"a": "\u00e9"}]) == '[{"a":"\u00e9"}]'.encode("utf-8")
    assert sl_docs.json_format([{"a": 1}], pretty=True) == b'[\n  {\n    "a" : 1\n  }\n]'
    assert sl_docs.merge_join([{"v": 1}], ("input1", [{"v": 2}, {"v": 3}])) == [{"v": 1, "input1_v": 2}, {"v": 3}]
    assert sl_docs.split_list([1, {"a": 2}]) == [{"splitValue": 1}, {"a": 2}]
```
