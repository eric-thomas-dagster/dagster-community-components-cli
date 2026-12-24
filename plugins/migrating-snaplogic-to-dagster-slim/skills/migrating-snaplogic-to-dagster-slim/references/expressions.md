# SnapLogic expressions

SnapLogic expressions are JavaScript-like and run against the current document (`$`), pipeline parameters (`_name`) and a library of functions. A setting is an expression only when its `expression` flag is `true` in the export (`{"value": "$qty * 2", "expression": true}`); otherwise its value is a literal, even if it looks like an expression.

Translate only what you can translate exactly. JavaScript's coercion rules (`"1" == 1`, `"a" + 1`, truthiness of `""` and `0`) are not something this skill can show SnapLogic shares, so the translation is **strict**: a cross-type comparison, a non-boolean condition, a missing field (unless the snap sets null-safe access), or text concatenated with an object raises instead of coercing. A strict failure on real data is a finding to resolve with the pipeline's owner, not a reason to loosen the rule.

## Contents

- [The helper module](#the-helper-module)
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
    """Mapper target path: creates intermediate objects."""
    parts = parse_path(path) if isinstance(path, str) else path
    if not parts:
        raise SnapLogicCaveat("a Mapper target of '$' is not converted")
    cur = doc
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
        if not isinstance(cur, dict):
            raise SnapLogicCaveat(f"target {path!r} goes through a non-object")
    cur[parts[-1]] = value


def has_path(doc, path) -> bool:
    try:
        get(doc, path)
        return True
    except SnapLogicCaveat:
        return False


def _kind(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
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
    """'+' where one operand is a string literal: strings and numbers join as text; null, objects and lists raise."""
    out = []
    for p in parts:
        if isinstance(p, bool) or p is None or isinstance(p, (dict, list)):
            raise SnapLogicCaveat(f"concatenating {_kind(p)} {p!r} to text is not converted")
        out.append(str(int(p)) if isinstance(p, float) and p.is_integer() else str(p))
    return "".join(out)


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


def deep_copy(doc):
    """Copy snap: each output view gets its own copy."""
    return copy.deepcopy(doc)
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
| `$.hasPath("a.b")` / `$a.hasOwnProperty("b")` | `sl.has_path(doc, "a.b")` | paths with array indices |
| `$a.get("k", d)` | `(doc["a"].get("k", d))` | a present key holding null |
| arithmetic `+ - * /` on two numbers | Python arithmetic after checking both are numbers | integer division (`/` gives a float in JavaScript too) and float formatting |
| `Date.now()` | `datetime.now(timezone.utc)` | SnapLogic returns a date object; its text form must be checked where it is written |
| `parseInt(s)` / `parseFloat(s)` | a leading-number parse | JavaScript reads the leading number and ignores the rest (`parseInt("12px")` is 12) |

## Do not translate

`pipe.*` (pipeline run properties: `pipe.ruuid`, `pipe.startTime`, `pipe.label` ... map them to Dagster's run id, run start and asset key only with the user's agreement, and declare it), `lib.*` (expression libraries imported by the pipeline: read the `.expr` file, then translate its functions one by one), `jsonPath(...)` with filters, `sprintf`, `match` and regular expressions, arrow functions and `.map` / `.filter` / `.reduce`, `eval`, `Date` arithmetic and formatting, `+` of two non-literals of unknown type. Leave them loud: `raise SnapLogicCaveat("<expression> not translated: <reason>")` inside the asset, and list the expression in the report. Most frequent in public pipelines: `JSON.parse`, `.hasPath`, `pipe.*`, `jsonPath`, `lib.*`, `Date.now()`, `.hasOwnProperty`.

## Tests to copy

```python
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
    assert sl.concat("id-", 7) == "id-7"
    with pytest.raises(sl.SnapLogicCaveat):
        sl.concat("x", None)
```
