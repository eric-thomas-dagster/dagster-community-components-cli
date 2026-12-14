"""SSIS expressions to Python source.

The SSIS expression grammar (https://learn.microsoft.com/sql/integration-services/expressions/integration-services-ssis-expressions): C-like operators,
casts `(DT_WSTR,20)`, functions, variables `@[User::X]` / `@[$Project::P]` / `@X`, and in a data flow column references (`#{lineage}` in Expression,
`[Name]` or `Name` in FriendlyExpression). The output is a Python expression over the generated project's runtime: `ctx.v("User::X")` for variables and
parameters, `r["Name"]` for columns, `fx.<function>(...)` for operators and functions (NULL-propagating, SSIS integer division, lazy `&&`, `||` and `?:`).

`translate(text)` raises `ExprError` on anything it cannot read; the caller turns that into a stub, never into a guess.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


class ExprError(ValueError):
    pass


_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<lineage>\#\{[^}]*\}|\#\d+)
  | (?P<var>@\[[^\]]+\]|@[A-Za-z_][\w]*)
  | (?P<col>\[[^\]]+\])
  | (?P<str>"(?:[^"\\]|\\.)*")
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?[LlUuFf]{0,2})
  | (?P<op>\|\||&&|==|!=|<=|>=|[-+*/%!~&|^<>?:(),=])
  | (?P<id>[A-Za-z_][\w]*)
""", re.X)

FUNCTIONS = {
    "abs", "ceiling", "codepoint", "datediff", "datepart", "dateadd", "day", "exp", "findstring", "floor", "getdate", "getutcdate", "hex", "isnull",
    "left", "len", "ln", "log", "lower", "ltrim", "month", "power", "replace", "replacenull", "replicate", "reverse", "right", "round", "rtrim", "sign",
    "sqrt", "square", "substring", "token", "tokencount", "trim", "upper", "year",
}
CAST_TYPES = {
    "DT_I1", "DT_I2", "DT_I4", "DT_I8", "DT_UI1", "DT_UI2", "DT_UI4", "DT_UI8", "DT_R4", "DT_R8", "DT_CY", "DT_DECIMAL", "DT_NUMERIC", "DT_BOOL",
    "DT_STR", "DT_WSTR", "DT_TEXT", "DT_NTEXT", "DT_DATE", "DT_DBDATE", "DT_DBTIME", "DT_DBTIME2", "DT_DBTIMESTAMP", "DT_DBTIMESTAMP2",
    "DT_DBTIMESTAMPOFFSET", "DT_FILETIME", "DT_GUID", "DT_BYTES", "DT_IMAGE",
}


@dataclass
class Tok:
    kind: str
    text: str


def tokenize(text: str) -> list[Tok]:
    out, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise ExprError(f"cannot read {text[pos:pos + 20]!r}")
        pos = m.end()
        if m.lastgroup != "ws":
            out.append(Tok(m.lastgroup, m.group()))
    return out


@dataclass
class Result:
    code: str
    variables: set = field(default_factory=set)      # variable / parameter names read
    assigns: str | None = None                       # the variable an assignment expression writes
    columns: set = field(default_factory=set)        # data flow columns read
    functions: set = field(default_factory=set)


def var_name(tok: str) -> str:
    """`@[User::X]` -> `User::X`, `@[$Project::P]` -> `$Project::P`, `@X` -> `X` (resolved by name at run time)."""
    return tok[2:-1].strip() if tok.startswith("@[") else tok[1:]


class _Parser:
    BIN = [("||",), ("&&",), ("|",), ("^",), ("&",), ("==", "!="), ("<", ">", "<=", ">="), ("+", "-"), ("*", "/", "%")]
    NAMES = {"||": "lor", "&&": "land", "|": "bor", "^": "bxor", "&": "band", "==": "eq", "!=": "ne", "<": "lt", ">": "gt", "<=": "le", ">=": "ge",
             "+": "add", "-": "sub", "*": "mul", "/": "div", "%": "mod"}

    def __init__(self, toks: list[Tok], flow: bool, lineage: dict[str, str] | None):
        self.t, self.i, self.flow, self.lineage = toks, 0, flow, lineage or {}
        self.res = Result("")

    def peek(self, k: int = 0) -> Tok | None:
        return self.t[self.i + k] if self.i + k < len(self.t) else None

    def take(self, text: str | None = None) -> Tok:
        tk = self.peek()
        if tk is None:
            raise ExprError("unexpected end of expression")
        if text is not None and tk.text != text:
            raise ExprError(f"expected {text!r}, got {tk.text!r}")
        self.i += 1
        return tk

    def parse(self) -> str:
        out = self.cond()
        if self.peek() is not None:
            raise ExprError(f"unexpected {self.peek().text!r}")
        return out

    def cond(self) -> str:
        c = self.binary(0)
        if self.peek() is not None and self.peek().text == "?":
            self.take("?")
            a = self.cond()
            self.take(":")
            b = self.cond()
            return f"fx.cond({c}, lambda: {a}, lambda: {b})"
        return c

    def binary(self, level: int) -> str:
        if level == len(self.BIN):
            return self.unary()
        left = self.binary(level + 1)
        while self.peek() is not None and self.peek().kind == "op" and self.peek().text in self.BIN[level]:
            op = self.take().text
            right = self.binary(level + 1)
            fn = self.NAMES[op]
            left = f"fx.{fn}({left}, lambda: {right})" if op in ("&&", "||") else f"fx.{fn}({left}, {right})"
        return left

    def unary(self) -> str:
        tk = self.peek()
        if tk is None:
            raise ExprError("unexpected end of expression")
        if tk.kind == "op" and tk.text in ("!", "-", "~", "+"):
            self.take()
            inner = self.unary()
            return {"!": f"fx.lnot({inner})", "-": f"fx.neg({inner})", "~": f"fx.bnot({inner})", "+": inner}[tk.text]
        if tk.text == "(" and self.peek(1) is not None and self.peek(1).kind == "id" and self.peek(1).text.upper() in CAST_TYPES:
            self.take("(")
            typ, args = self.type_spec()
            self.take(")")
            inner = self.unary()
            return f"fx.cast({inner}, {typ!r}{''.join(', ' + a for a in args)})"
        return self.primary()

    def type_spec(self) -> tuple[str, list[str]]:
        typ = self.take().text.upper()
        args = []
        while self.peek() is not None and self.peek().text == ",":
            self.take(",")
            tk = self.take()
            if tk.kind != "num":
                raise ExprError(f"cast {typ}: expected a number, got {tk.text!r}")
            args.append(str(int(re.sub(r"[^\d]", "", tk.text))))
        return typ, args

    def primary(self) -> str:
        tk = self.take()
        if tk.kind == "num":
            t = re.sub(r"[LlUuFf]+$", "", tk.text)
            return t if re.fullmatch(r"\d+", t) else repr(float(t))
        if tk.kind == "str":
            return repr(_unescape(tk.text[1:-1]))
        if tk.kind == "var":
            name = var_name(tk.text)
            self.res.variables.add(name)
            return f"ctx.v({name!r})"
        if tk.kind == "lineage":
            if not self.flow:
                raise ExprError("a column reference outside a data flow")
            name = self.lineage.get(tk.text[2:-1] if tk.text.startswith("#{") else tk.text[1:])
            if name is None:
                raise ExprError(f"unknown column {tk.text}")
            self.res.columns.add(name)
            return f"r[{name!r}]"
        if tk.kind == "col":
            if not self.flow:
                raise ExprError(f"column {tk.text} outside a data flow")
            self.res.columns.add(tk.text[1:-1])
            return f"r[{tk.text[1:-1]!r}]"
        if tk.text == "(":
            inner = self.cond()
            self.take(")")
            return f"({inner})"
        if tk.kind == "id":
            low = tk.text.lower()
            nxt = self.peek()
            if low in ("true", "false") and not (nxt is not None and nxt.text == "("):
                return "True" if low == "true" else "False"
            if nxt is not None and nxt.text == "(":
                self.take("(")
                if low == "null":
                    typ, _ = self.type_spec()
                    self.take(")")
                    return "None"
                if low not in FUNCTIONS:
                    raise ExprError(f"function {tk.text} is not translated")
                args = []
                if self.peek() is not None and self.peek().text != ")":
                    args.append(self.cond())
                    while self.peek() is not None and self.peek().text == ",":
                        self.take(",")
                        args.append(self.cond())
                self.take(")")
                self.res.functions.add(low)
                return f"fx.{low}({', '.join(args)})"
            if self.flow:
                self.res.columns.add(tk.text)
                return f"r[{tk.text!r}]"
            raise ExprError(f"unknown name {tk.text!r}")
        raise ExprError(f"unexpected {tk.text!r}")


def _unescape(s: str) -> str:
    rep = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
    out, i = [], 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            nx = s[i + 1]
            if nx in rep:
                out.append(rep[nx]); i += 2; continue
            if nx in "xu" and re.match(r"[0-9a-fA-F]{4}", s[i + 2:i + 6]):
                out.append(chr(int(s[i + 2:i + 6], 16))); i += 6; continue
        out.append(ch); i += 1
    return "".join(out)


def translate(text: str, flow: bool = False, lineage: dict[str, str] | None = None, allow_assign: bool = False) -> Result:
    """Translate one SSIS expression. With `allow_assign`, `@[User::X] = expr` (Expression Task, For Loop init / assign) becomes an assignment:
    `Result.assigns` names the variable and `code` is the value."""
    toks = tokenize(text)
    if not toks:
        raise ExprError("empty expression")
    target = None
    if allow_assign and len(toks) > 2 and toks[0].kind == "var" and toks[1].text == "=":
        target = var_name(toks[0].text)
        toks = toks[2:]
    p = _Parser(toks, flow, lineage)
    code = p.parse()
    p.res.code, p.res.assigns = code, target
    return p.res
