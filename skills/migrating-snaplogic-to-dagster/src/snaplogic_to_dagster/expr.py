"""Translate a SnapLogic expression to a Python expression, for a deliberately small subset.

SnapLogic expressions are JavaScript-like (`$field`, `_param`, `a ? b : c`, string methods). Their exact semantics were NOT checked against SnapLogic's
documentation or an engine (none is available locally), so only constructs whose meaning is the same in any JavaScript-like language are translated:

  literals; `$name`, `$a.b`, `$['k']`, `$`; pipeline parameters `_name`; `+` where an operand is a string literal (concatenation);
  `== != === !== < > <= >=`; `&& || !`; `c ? a : b`; array literals; `.length`; toLowerCase, toUpperCase, trim, startsWith, endsWith, indexOf, split(string).

Anything else (`Date.now()`, `lib.*`, `pipe.*`, `jsonPath`, `.get`, `.hasPath`, `sprintf`, `match`, arrow functions, arithmetic, `+` of two non-literals ...)
raises `Unsupported`; the caller turns that into a loud TODO that carries the original text. Nothing is translated by guessing.

The emitted Python calls helpers in the generated project's `snaplogic_rt.py` (`sl`), which are strict: comparing values of different types, a non-boolean
in `&&`, `||`, `!` or a ternary test, or a missing field (unless the snap sets nullSafeAccess) raises `SnapLogicCaveat` at run time instead of guessing a coercion.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


class Unsupported(Exception):
    pass


@dataclass
class Node:
    kind: str
    a: object = None
    b: object = None
    c: object = None


_TOK = re.compile(r"""\s*(?:
    (?P<num>\d+(?:\.\d+)?)
  | (?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<id>[$A-Za-z_][$\w]*)
  | (?P<op>===|!==|==|!=|<=|>=|&&|\|\||=>|[-+*/%<>!?:.,()\[\]{}])
)""", re.X)


def _tokens(src: str):
    pos, out = 0, []
    src = src.strip()
    while pos < len(src):
        m = _TOK.match(src, pos)
        if not m or m.end() == pos:
            raise Unsupported(f"cannot tokenize at {src[pos:pos + 12]!r}")
        pos = m.end()
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
    return out


def _unquote(s: str) -> str:
    body = s[1:-1]
    if "\\" not in body:
        return body
    esc = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "/": "/"}
    out, i = [], 0
    while i < len(body):
        if body[i] == "\\":
            if i + 1 >= len(body) or body[i + 1] not in esc:
                raise Unsupported("unsupported string escape")
            out.append(esc[body[i + 1]])
            i += 2
        else:
            out.append(body[i])
            i += 1
    return "".join(out)


class _Parser:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self, val=None):
        k, v = self.peek()
        if k is None or (val is not None and v != val):
            raise Unsupported(f"expected {val!r}")
        self.i += 1
        return k, v

    def at(self, *vals):
        k, v = self.peek()
        return k in ("op",) and v in vals

    def parse(self):
        n = self.ternary()
        if self.i != len(self.t):
            raise Unsupported(f"unexpected {self.peek()[1]!r}")
        return n

    def ternary(self):
        c = self.orx()
        if self.at("?"):
            self.take("?")
            a = self.ternary()
            self.take(":")
            b = self.ternary()
            return Node("cond", c, a, b)
        return c

    def orx(self):
        n = self.andx()
        while self.at("||"):
            self.take()
            n = Node("or", n, self.andx())
        return n

    def andx(self):
        n = self.eqx()
        while self.at("&&"):
            self.take()
            n = Node("and", n, self.eqx())
        return n

    def eqx(self):
        n = self.rel()
        while self.at("==", "!=", "===", "!=="):
            op = self.take()[1]
            n = Node("cmp", op, n, self.rel())
        return n

    def rel(self):
        n = self.add()
        while self.at("<", ">", "<=", ">="):
            op = self.take()[1]
            n = Node("cmp", op, n, self.add())
        return n

    def add(self):
        n = self.mul()
        while self.at("+"):
            self.take()
            n = Node("add", n, self.mul())
        return n

    def mul(self):
        n = self.unary()
        if self.at("*", "/", "%", "-"):
            raise Unsupported("arithmetic")
        return n

    def unary(self):
        if self.at("!"):
            self.take()
            return Node("not", self.unary())
        if self.at("-"):
            raise Unsupported("unary minus")
        return self.postfix()

    def postfix(self):
        n = self.primary()
        while True:
            if self.at("."):
                self.take()
                k, v = self.take()
                if k != "id":
                    raise Unsupported("member name")
                n = Node("member", n, v)
            elif self.at("["):
                self.take()
                idx = self.ternary()
                self.take("]")
                n = Node("index", n, idx)
            elif self.at("("):
                self.take()
                args = []
                if not self.at(")"):
                    args.append(self.ternary())
                    while self.at(","):
                        self.take()
                        args.append(self.ternary())
                self.take(")")
                if n.kind != "member":
                    raise Unsupported("call of a non-method")
                n = Node("call", n.a, n.b, args)
            else:
                return n

    def primary(self):
        k, v = self.peek()
        if k == "num":
            self.take()
            return Node("lit", float(v) if "." in v else int(v))
        if k == "str":
            self.take()
            return Node("lit", _unquote(v))
        if k == "id":
            self.take()
            if v == "true":
                return Node("lit", True)
            if v == "false":
                return Node("lit", False)
            if v == "null":
                return Node("lit", None)
            if v == "$":
                return Node("doc")
            if v.startswith("$"):
                return Node("field", v[1:])
            if v.startswith("_") and len(v) > 1:
                return Node("param", v[1:])
            raise Unsupported(f"identifier {v!r}")
        if self.at("("):
            self.take()
            n = self.ternary()
            self.take(")")
            return n
        if self.at("["):
            self.take()
            items = []
            if not self.at("]"):
                items.append(self.ternary())
                while self.at(","):
                    self.take()
                    items.append(self.ternary())
            self.take("]")
            return Node("array", items)
        raise Unsupported(f"unexpected {v!r}")


_METHODS = {"toLowerCase": 0, "toUpperCase": 0, "trim": 0, "startsWith": 1, "endsWith": 1, "indexOf": 1, "split": 1}
_CMP = {"==": "eq", "===": "eq", "!=": "ne", "!==": "ne", "<": "lt", ">": "gt", "<=": "le", ">=": "ge"}


def _is_concat(n: Node) -> bool:
    return (n.kind == "lit" and isinstance(n.a, str)) or (n.kind == "add" and (_is_concat(n.a) or _is_concat(n.b)))


def _emit(n: Node) -> str:
    k = n.kind
    if k == "lit":
        return repr(n.a)
    if k == "doc":
        return "doc"
    if k == "field":
        return f"sl.member(doc, {n.a!r}, ns)"
    if k == "param":
        return f"sl.param(P, {n.a!r})"
    if k == "member":
        if n.b == "length":
            return f"sl.length({_emit(n.a)})"
        return f"sl.member({_emit(n.a)}, {n.b!r}, ns)"
    if k == "index":
        return f"sl.index({_emit(n.a)}, {_emit(n.b)}, ns)"
    if k == "call":
        if n.b not in _METHODS or len(n.c) != _METHODS[n.b]:
            raise Unsupported(f"method .{n.b}()")
        if n.b == "split" and not (n.c[0].kind == "lit" and isinstance(n.c[0].a, str) and n.c[0].a):
            raise Unsupported("split with a non-literal or empty separator")
        return f"sl.method({_emit(n.a)}, {n.b!r}, [{', '.join(_emit(x) for x in n.c)}])"
    if k == "add":
        if not _is_concat(n):
            raise Unsupported("'+' of two non-literals (number addition and string concatenation cannot be told apart)")
        return f"sl.concat({_emit(n.a)}, {_emit(n.b)})"
    if k == "cmp":
        return f"sl.{_CMP[n.a]}({_emit(n.b)}, {_emit(n.c)})"
    if k == "and":
        return f"(sl.b({_emit(n.a)}) and sl.b({_emit(n.b)}))"
    if k == "or":
        return f"(sl.b({_emit(n.a)}) or sl.b({_emit(n.b)}))"
    if k == "not":
        return f"(not sl.b({_emit(n.a)}))"
    if k == "cond":
        return f"({_emit(n.b)} if sl.b({_emit(n.a)}) else {_emit(n.c)})"
    if k == "array":
        return "[" + ", ".join(_emit(x) for x in n.a) + "]"
    raise Unsupported(k)


@dataclass(frozen=True)
class Translation:
    source: str
    py: str          # a Python expression over `doc`, `P`, `ns`, `sl`
    ok: bool         # False: `py` raises SnapLogicCaveat when evaluated
    reason: str = ""
    path: tuple[str, ...] | None = None   # set when the expression is a pure field path ($a.b.c / $['a b']): a rename or copy


def _path(n: Node) -> tuple[str, ...] | None:
    if n.kind == "doc":
        return ()
    if n.kind == "field":
        return (n.a,)
    if n.kind == "member" and n.b != "length":
        p = _path(n.a)
        return None if p is None else p + (n.b,)
    if n.kind == "index" and n.b.kind == "lit" and isinstance(n.b.a, str):
        p = _path(n.a)
        return None if p is None else p + (n.b.a,)
    return None


def translate(src: str) -> Translation:
    """A Python expression for `src`, or one that raises SnapLogicCaveat (ok=False) with the original text and the reason."""
    try:
        node = _Parser(_tokens(src)).parse()
        return Translation(src, _emit(node), True, path=_path(node))
    except Unsupported as e:
        return Translation(src, f"sl.todo({src!r}, {str(e)!r})", False, str(e))
