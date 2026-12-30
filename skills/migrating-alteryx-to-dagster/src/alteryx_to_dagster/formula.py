"""Alteryx formula language -> Python (pandas) expressions.

A tokenizer and precedence parser build an AST; `emit` turns it into one Python expression evaluated with `df` (the input
frame, or a row dict in row mode) and `rt` (the generated project's `alteryx_rt` module) in scope. Whatever is not
supported raises `Untranslatable` with the reason, so the caller can keep the tool loud instead of guessing.

What is translated, and every semantic difference known, is listed in reference/formula-coverage.md (generated from
FUNCTIONS below by tools/formula_coverage.py). Semantics come from Alteryx's function reference (URLs there); a
function whose behaviour was not confirmed is not in FUNCTIONS.

Prior art: eric-thomas-dagster/alteryx-to-dagster `expr_translator.py` (regex-based) covered roughly the same function
list; this module replaces its string rewriting with a parser so nesting, operator precedence, IF/ELSEIF chains, IN
lists and comments are handled uniformly, and anything unknown fails instead of passing through.
"""

import re
from dataclasses import dataclass, field


class Untranslatable(Exception):
    pass


# ---------------------------------------------------------------- tokens

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<lcomment>//[^\n]*)
  | (?P<bcomment>/\*.*?\*/)
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<str>"[^"]*"|'[^']*')
  | (?P<field>\[[^\[\]]*\](?!\])|\[(?:[^\]]|\]\])*\])
  | (?P<op><>|!=|==|<=|>=|&&|\|\||[-+*/%=<>!(),])
  | (?P<name>[^\W\d][\w.]*)
    """,
    re.X | re.S,
)

KEYWORDS = {"if", "then", "elseif", "else", "endif", "and", "or", "not", "in", "true", "false"}


@dataclass
class Tok:
    kind: str
    text: str
    pos: int


def tokenize(src: str) -> list[Tok]:
    toks: list[Tok] = []
    i = 0
    while i < len(src):
        m = _TOKEN_RE.match(src, i)
        if not m:
            raise Untranslatable(f"cannot read the expression at position {i}: {src[i:i + 20]!r}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "name" and text.lower() in KEYWORDS:
            kind = "kw"
            text = text.lower()
        if kind not in ("ws", "lcomment", "bcomment"):
            toks.append(Tok(kind, text, i))
        i = m.end()
    toks.append(Tok("eof", "", len(src)))
    return toks


# ---------------------------------------------------------------- AST

@dataclass
class Node:
    pass


@dataclass
class Num(Node):
    text: str


@dataclass
class Str(Node):
    value: str


@dataclass
class Bool(Node):
    value: bool


@dataclass
class FieldRef(Node):
    name: str
    bare: bool = False  # written without brackets (TestCount <= 1000), which Designer accepts for simple names


@dataclass
class RowRef(Node):
    offset: int  # -1 for [Row-1:X]
    name: str


@dataclass
class ConstRef(Node):
    namespace: str
    name: str


@dataclass
class Call(Node):
    name: str
    args: list[Node]


@dataclass
class Unary(Node):
    op: str  # neg, not
    x: Node


@dataclass
class Bin(Node):
    op: str
    a: Node
    b: Node


@dataclass
class If(Node):
    branches: list[tuple[Node, Node]]
    other: Node | None


@dataclass
class In(Node):
    x: Node
    items: list[Node]
    negated: bool


_ROWREF = re.compile(r"^Row([+-])(\d+):(.+)$", re.S)
_CONSTREF = re.compile(r"^(User|Engine|Question)\.(.+)$", re.S | re.I)


class _Parser:
    def __init__(self, src: str):
        self.src = src
        self.toks = tokenize(src)
        self.i = 0

    def peek(self) -> Tok:
        return self.toks[self.i]

    def next(self) -> Tok:
        t = self.toks[self.i]
        self.i += 1
        return t

    def accept(self, kind: str, text: str | None = None) -> Tok | None:
        t = self.peek()
        if t.kind == kind and (text is None or t.text == text):
            self.i += 1
            return t
        return None

    def expect(self, kind: str, text: str | None = None) -> Tok:
        t = self.accept(kind, text)
        if t is None:
            got = self.peek()
            raise Untranslatable(f"expected {text or kind} at position {got.pos}, found {got.text or 'end of expression'!r}")
        return t

    def parse(self) -> Node:
        if self.peek().kind == "eof":
            raise Untranslatable("empty expression")
        n = self.expr()
        if self.peek().kind != "eof":
            t = self.peek()
            raise Untranslatable(f"unexpected {t.text!r} at position {t.pos}")
        return n

    def expr(self) -> Node:
        return self.or_()

    def or_(self) -> Node:
        # The Alteryx operators reference says AND and OR do not follow the usual precedence and are evaluated left to
        # right, unlike Python and SQL where AND binds tighter: `C || A && B` is read as `(C || A) && B` here.
        # (The reference's own example rewrites it as `(C||B)&&A`, which looks like a typo; see reference/semantics.md.)
        a = self.not_()
        while True:
            if self.accept("kw", "or") or self.accept("op", "||"):
                a = Bin("or", a, self.not_())
            elif self.accept("kw", "and") or self.accept("op", "&&"):
                a = Bin("and", a, self.not_())
            else:
                return a

    def not_(self) -> Node:
        if self.accept("kw", "not") or self.accept("op", "!"):
            return Unary("not", self.not_())
        return self.cmp()

    def cmp(self) -> Node:
        a = self.add()
        while True:
            t = self.peek()
            if t.kind == "op" and t.text in ("=", "==", "!=", "<>", "<", "<=", ">", ">="):
                self.next()
                op = {"=": "eq", "==": "eq", "!=": "ne", "<>": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge"}[t.text]
                a = Bin(op, a, self.add())
            elif t.kind == "kw" and t.text == "in":
                self.next()
                a = In(a, self.paren_list(), False)
            elif t.kind == "kw" and t.text == "not" and self.toks[self.i + 1].kind == "kw" and self.toks[self.i + 1].text == "in":
                self.i += 2
                a = In(a, self.paren_list(), True)
            else:
                return a

    def paren_list(self) -> list[Node]:
        self.expect("op", "(")
        items = [self.expr()]
        while self.accept("op", ","):
            items.append(self.expr())
        self.expect("op", ")")
        return items

    def add(self) -> Node:
        a = self.mul()
        while True:
            t = self.peek()
            if t.kind == "op" and t.text in ("+", "-"):
                self.next()
                a = Bin("add" if t.text == "+" else "sub", a, self.mul())
            else:
                return a

    def mul(self) -> Node:
        a = self.unary()
        while True:
            t = self.peek()
            if t.kind == "op" and t.text in ("*", "/", "%"):
                self.next()
                if t.text == "%":
                    raise Untranslatable("'%' is not an operator of the Alteryx formula language (use MOD)")
                a = Bin("mul" if t.text == "*" else "div", a, self.unary())
            else:
                return a

    def unary(self) -> Node:
        if self.accept("op", "-"):
            return Unary("neg", self.unary())
        if self.accept("op", "+"):
            return self.unary()
        return self.atom()

    def atom(self) -> Node:
        t = self.next()
        if t.kind == "num":
            return Num(t.text)
        if t.kind == "str":
            return Str(t.text[1:-1])
        if t.kind == "kw" and t.text in ("true", "false"):
            return Bool(t.text == "true")
        if t.kind == "field":
            inner = t.text[1:-1].replace("]]", "]")       # a ] inside a field name is written ]]
            m = _ROWREF.match(inner)
            if m:
                off = int(m.group(2))
                return RowRef(off if m.group(1) == "+" else -off, m.group(3))
            m = _CONSTREF.match(inner)
            if m:
                return ConstRef(m.group(1).capitalize(), m.group(2))
            return FieldRef(inner)
        if t.kind == "op" and t.text == "(":
            n = self.expr()
            self.expect("op", ")")
            return n
        if t.kind == "kw" and t.text == "if":
            return self.if_()
        if t.kind == "name":
            if self.accept("op", "("):
                args: list[Node] = []
                if not self.accept("op", ")"):
                    args.append(self.expr())
                    while self.accept("op", ","):
                        args.append(self.expr())
                    self.expect("op", ")")
                return Call(t.text, args)
            # Designer accepts a field name without brackets when it is a plain identifier (seen in a public solution
            # workflow, WeeklyChallenge140's Generate Rows: "TestCount <= 1000"); a misspelt function name followed by
            # "(" never reaches here
            return FieldRef(t.text, bare=True)
        raise Untranslatable(f"unexpected {t.text or 'end of expression'!r} at position {t.pos}")

    def if_(self) -> Node:
        branches = []
        c = self.expr()
        self.expect("kw", "then")
        branches.append((c, self.expr()))
        other = None
        while True:
            if self.accept("kw", "elseif"):
                c = self.expr()
                self.expect("kw", "then")
                branches.append((c, self.expr()))
            elif self.accept("kw", "else"):
                other = self.expr()
                self.expect("kw", "endif")
                break
            else:
                self.expect("kw", "endif")
                break
        return If(branches, other)


def parse(src: str) -> Node:
    return _Parser(src).parse()


# ---------------------------------------------------------------- functions
#
# name (lower case) -> (rt function, min args, max args, caveat or "").
# Every function here has a runtime implementation in runtime.py tested in tests/test_runtime.py against the examples of
# Alteryx's function reference. Caveats are copied into the per-tool report.

FUNCTIONS: dict[str, tuple[str, int, int, str]] = {
    # conditional
    "iif": ("iif", 3, 3, ""),
    "switch": ("switch", 2, 99, ""),
    # null / test
    "isnull": ("isnull", 1, 1, ""),
    "isempty": ("isempty", 1, 1, ""),
    "null": ("null", 0, 0, ""),
    "isnumber": ("isnumber", 1, 1, "true for numeric columns only; a numeric-looking string is not a number"),
    "isstring": ("isstring", 1, 1, ""),
    # string
    "contains": ("contains", 2, 3, ""),
    "startswith": ("startswith", 2, 3, ""),
    "endswith": ("endswith", 2, 3, ""),
    "findstring": ("findstring", 2, 2, ""),
    "length": ("length", 1, 1, ""),
    "trim": ("trim", 1, 2, ""),
    "trimleft": ("trimleft", 1, 2, ""),
    "trimright": ("trimright", 1, 2, ""),
    "uppercase": ("uppercase", 1, 1, ""),
    "lowercase": ("lowercase", 1, 1, ""),
    "titlecase": ("titlecase", 1, 1, "Python str.title() rules: letters after an apostrophe are capitalised"),
    "substring": ("substring", 2, 3, ""),
    "left": ("left", 2, 2, ""),
    "right": ("right", 2, 2, ""),
    "replace": ("replace", 3, 3, ""),
    "replacefirst": ("replacefirst", 3, 3, ""),
    "replacechar": ("replacechar", 3, 3, ""),
    "padleft": ("padleft", 3, 3, ""),
    "padright": ("padright", 3, 3, ""),
    "reversestring": ("reversestring", 1, 1, ""),
    "getword": ("getword", 2, 2, ""),
    "countwords": ("countwords", 1, 1, ""),
    "regex_match": ("regex_match", 2, 3, "Python `re` syntax; Alteryx uses Boost/Perl syntax (most patterns are the same)"),
    "regex_replace": ("regex_replace", 3, 4, "Python `re` syntax; $1 back-references are rewritten to \\1"),
    "regex_countmatches": ("regex_countmatches", 2, 3, "Python `re` syntax"),
    "tostring": ("tostring", 1, 4, ""),
    "tonumber": ("tonumber", 1, 4, ""),
    "chartoint": ("chartoint", 1, 1, ""),
    "chartochar": ("chartochar", 1, 1, ""),
    "md5_ascii": ("md5_ascii", 1, 1, "text is encoded as Latin-1 before hashing"),
    "escapexmlmetacharacters": ("escapexmlmetacharacters", 1, 1, ""),
    "st_area": ("st_area", 1, 2, "geodesic area on WGS84 (pyproj), square miles unless a unit is given; spatial objects are GeoJSON text"),
    "st_length": ("st_length", 1, 2, "geodesic length (pyproj), miles unless a unit is given; a polygon gives its perimeter"),
    "st_distance": ("st_distance", 2, 3, "shortest geodesic distance (pyproj), miles unless a unit is given; 0 when the objects touch"),
    "st_centroid": ("st_centroid", 1, 1, "planar centroid in longitude/latitude, as a GeoJSON point"),
    "st_centroidx": ("st_centroidx", 1, 1, "longitude of the planar centroid"),
    "st_centroidy": ("st_centroidy", 1, 1, "latitude of the planar centroid"),
    "st_minx": ("st_minx", 1, 1, ""), "st_miny": ("st_miny", 1, 1, ""), "st_maxx": ("st_maxx", 1, 1, ""), "st_maxy": ("st_maxy", 1, 1, ""),
    "st_numpoints": ("st_numpoints", 1, 1, "a polygon ring's closing vertex is counted"),
    "st_numparts": ("st_numparts", 1, 1, ""),
    "st_intersects": ("st_intersects", 2, 2, "planar test in longitude/latitude"),
    "st_contains": ("st_contains", 2, 2, "planar test in longitude/latitude"),
    "st_within": ("st_within", 2, 2, "planar test in longitude/latitude"),
    "st_touches": ("st_touches", 2, 2, "planar test in longitude/latitude"),
    "st_intersection": ("st_intersection", 2, 2, "planar, in longitude/latitude"),
    "st_createpoint": ("st_createpoint", 2, 2, "point at (longitude, latitude), GeoJSON text"),
    "st_createline": ("st_createline", 2, 99, "line through the points and lines in order; a polygon adds its outer ring (UNCONFIRMED)"),
    "st_convexhull": ("st_convexhull", 1, 99, "planar convex hull in longitude/latitude"),
    "st_cut": ("st_cut", 2, 2, "read as object2 minus object1 (UNCONFIRMED: the help's wording leaves the direction open)"),
    "decomposeunicodeformatch": ("decomposeunicodeformatch", 1, 1, "accents removed by Unicode NFKD decomposition, then lower case"),
    "filegetfilename": ("filegetfilename", 1, 1, ""),
    "filegetext": ("filegetext", 1, 1, ""),
    "filegetdir": ("filegetdir", 1, 1, "the trailing backslash is assumed (Alteryx's docs show no example)"),
    "fileexists": ("fileexists", 1, 1, "checked on the machine running the asset; relative paths are read from ALTERYX_DATA_DIR"),
    # math
    "abs": ("abs_", 1, 1, ""),
    "ceil": ("ceil", 1, 2, ""),
    "floor": ("floor", 1, 2, ""),
    "round": ("round_", 2, 2, ""),
    "mod": ("mod", 2, 2, ""),
    "pow": ("pow_", 2, 2, ""),
    "sqrt": ("sqrt", 1, 1, ""),
    "exp": ("exp", 1, 1, ""),
    "log": ("log", 1, 1, ""),
    "log10": ("log10", 1, 1, ""),
    "min": ("min_", 1, 99, "Null arguments are ignored (Alteryx's documentation does not say)"),
    "max": ("max_", 1, 99, "Null arguments are ignored (Alteryx's documentation does not say)"),
    "pi": ("pi", 0, 0, ""),
    "average": ("average", 1, 99, ""),
    "averagenonnull": ("averagenonnull", 1, 99, ""),
    "between": ("between", 3, 3, ""),
    "bound": ("bound", 3, 3, ""),
    "sign": ("sign", 1, 1, ""),
    "rand": ("rand", 0, 0, "numpy's generator, not Alteryx's: values differ run to run and from Alteryx"),
    "randint": ("randint", 1, 1, "numpy's generator, not Alteryx's"),
    "bitand": ("bitand", 2, 2, ""),
    "bitor": ("bitor", 2, 2, ""),
    "bitxor": ("bitxor", 2, 2, ""),
    # date/time
    "datetimenow": ("datetimenow", 0, 0, "the time the asset runs, in the run host's local time zone"),
    "datetimetoday": ("datetimetoday", 0, 0, "the run host's local date"),
    "datetimeadd": ("datetimeadd", 3, 3, ""),
    "datetimediff": ("datetimediff", 3, 3, ""),
    "datetimeformat": ("datetimeformat", 2, 3, "English month/day names only (language argument other than English not supported)"),
    "datetimeparse": ("datetimeparse", 2, 3, "English month/day names only (language argument other than English not supported)"),
    "datetimetrim": ("datetimetrim", 2, 2, ""),
    "datetimefirstofmonth": ("datetimefirstofmonth", 0, 0, ""),
    "datetimelastofmonth": ("datetimelastofmonth", 0, 0, ""),
    "datetimeyear": ("datetimeyear", 1, 1, ""),
    "datetimemonth": ("datetimemonth", 1, 1, ""),
    "datetimeday": ("datetimeday", 1, 1, ""),
    "datetimehour": ("datetimehour", 1, 1, ""),
    "datetimeminutes": ("datetimeminutes", 1, 1, ""),
    "datetimeseconds": ("datetimeseconds", 1, 1, ""),
    "todate": ("todate", 1, 1, ""),
    "todatetime": ("todatetime", 1, 1, ""),
}


# ---------------------------------------------------------------- emit

@dataclass
class Emitted:
    code: str
    fields: set[str] = field(default_factory=set)
    row_refs: set[tuple[int, str]] = field(default_factory=set)
    functions: set[str] = field(default_factory=set)
    caveats: list[str] = field(default_factory=list)


class Emitter:
    """mode 'vector': fields are columns of `df` (pandas Series); mode 'row': fields are values of the row mapping `df`.

    row_ref(offset, name) renders [Row±n:Field]; the default raises (Multi-Row Formula supplies one).
    constants maps "User.Name" (as written) to its literal value.
    """

    def __init__(self, mode: str = "vector", constants: dict[str, tuple[str, bool]] | None = None, row_ref=None, current_field: str | None = None):
        self.mode = mode
        self.constants = {k.lower(): v for k, v in (constants or {}).items()}
        self.row_ref = row_ref
        self.current_field = current_field
        self.out = Emitted("")

    def run(self, node: Node) -> Emitted:
        self.out.code = self.e(node)
        return self.out

    def col(self, name: str) -> str:
        if self.mode == "meta":  # Dynamic Select / Rename: df is one row per field, with these as columns
            return f"df[{name!r}]"
        if name in ("_CurrentField_",):
            if self.current_field is None:
                raise Untranslatable("[_CurrentField_] outside a Multi-Field Formula")
            name = self.current_field
        if name == "_CurrentFieldName_":
            if self.current_field is None:
                raise Untranslatable("[_CurrentFieldName_] outside a Multi-Field Formula")
            return repr(self.current_field)
        self.out.fields.add(name)
        return f"df[{name!r}]"

    def e(self, n: Node) -> str:
        if isinstance(n, Num):
            t = n.text
            return t if not t.startswith(".") else "0" + t
        if isinstance(n, Str):
            return repr(n.value)
        if isinstance(n, Bool):
            return "True" if n.value else "False"
        if isinstance(n, FieldRef):
            if n.bare:
                note = f"field {n.name} written without brackets: read as the field [{n.name}]"
                if note not in self.out.caveats:
                    self.out.caveats.append(note)
            return self.col(n.name)
        if isinstance(n, RowRef):
            if self.row_ref is None:
                raise Untranslatable(f"[Row{n.offset:+d}:{n.name}] is only valid in a Multi-Row Formula")
            self.out.row_refs.add((n.offset, n.name))
            return self.row_ref(n.offset, n.name)
        if isinstance(n, ConstRef):
            key = f"{n.namespace}.{n.name}".lower()
            if key in self.constants:
                val, numeric = self.constants[key]
                self.out.caveats.append(f"constant [{n.namespace}.{n.name}] inlined as its saved value {val!r}")
                if numeric:
                    try:
                        float(val)
                        return val
                    except ValueError:
                        pass
                return repr(val)
            if n.namespace == "Engine":
                self.out.caveats.append(f"[Engine.{n.name}] read from the environment variable ALTERYX_ENGINE_{_envname(n.name)} at run time")
                return f"rt.engine_constant({n.name!r})"
            raise Untranslatable(f"constant [{n.namespace}.{n.name}] has no value in the workflow")
        if isinstance(n, Unary):
            if n.op == "neg":
                return f"rt.neg({self.e(n.x)})"
            return f"rt.not_({self.e(n.x)})"
        if isinstance(n, Bin):
            a, b = self.e(n.a), self.e(n.b)
            fn = {"and": "and_", "or": "or_"}.get(n.op, n.op)
            return f"rt.{fn}({a}, {b})"
        if isinstance(n, In):
            items = ", ".join(self.e(x) for x in n.items)
            return f"rt.{'not_in' if n.negated else 'in_'}({self.e(n.x)}, [{items}])"
        if isinstance(n, If):
            parts = []
            for c, v in n.branches:
                parts.append(f"({self.e(c)}, {self.e(v)})")
            other = self.e(n.other) if n.other is not None else "rt.null()"
            return f"rt.if_chain([{', '.join(parts)}], {other})"
        if isinstance(n, Call):
            key = n.name.lower()
            spec = FUNCTIONS.get(key)
            if spec is None:
                raise Untranslatable(f"function {n.name}() is not translated")
            fn, lo, hi, caveat = spec
            if not lo <= len(n.args) <= hi:
                raise Untranslatable(f"{n.name}() takes {lo}..{hi} arguments, got {len(n.args)}")
            if key in ("datetimeformat", "datetimeparse") and len(n.args) == 3:
                lang = n.args[2]
                if not (isinstance(lang, Str) and lang.value.strip().lower() in ("english", "en", "")):
                    raise Untranslatable(f"{n.name}() with a language other than English")
            self.out.functions.add(n.name)
            if caveat:
                self.out.caveats.append(f"{n.name}(): {caveat}")
            args = ", ".join(self.e(a) for a in n.args)
            return f"rt.{fn}({args})"
        raise Untranslatable(f"cannot emit {type(n).__name__}")


def _envname(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "_", s).upper()


def translate(src: str, **kw) -> Emitted:
    """Parse and emit one expression; raises Untranslatable."""
    if src is None or not src.strip():
        raise Untranslatable("empty expression")
    return Emitter(**kw).run(parse(src))


def references_self(node: Node, field_name: str) -> bool:
    """True when a Multi-Row expression reads [Row-n:<field_name>] (it needs the values it computes itself)."""
    found = False

    def walk(n):
        nonlocal found
        if isinstance(n, RowRef) and n.name == field_name and n.offset < 0:
            found = True
        for v in vars(n).values():
            if isinstance(v, Node):
                walk(v)
            elif isinstance(v, list):
                for x in v:
                    if isinstance(x, Node):
                        walk(x)
                    elif isinstance(x, tuple):
                        for y in x:
                            if isinstance(y, Node):
                                walk(y)
    walk(node)
    return found
