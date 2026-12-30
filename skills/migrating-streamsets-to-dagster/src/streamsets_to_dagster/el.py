"""Translate the StreamSets expression language (EL, JSP-style `${...}`) to Python source.

Output calls into the generated project's runtime (`fx.*`). Variables available to translated code: `rec` (the record), `C` (runtime
parameters, i.e. the pipeline's constants), `f` (field context inside Field Mapper). Anything outside the supported list raises
Untranslatable and the stage becomes a loud stub: an unknown function is never guessed at.
"""

import re


class Untranslatable(Exception):
    pass


# namespace:function -> runtime.fx attribute
FUNCS = {
    "record:value": "record_value", "record:valueOrDefault": "record_value_or", "record:attribute": "record_attribute",
    "record:attributeOrDefault": "record_attribute_or", "record:exists": "record_exists", "record:eventType": "record_event_type",
    "str:toLower": "to_lower", "str:toUpper": "to_upper", "str:trim": "trim", "str:length": "length", "str:substring": "substring",
    "str:concat": "concat", "str:replace": "replace", "str:replaceAll": "replace_all", "str:contains": "contains",
    "str:startsWith": "starts_with", "str:endsWith": "ends_with", "str:matches": "matches", "str:regExCapture": "reg_ex_capture",
    "str:indexOf": "index_of", "str:truncate": "truncate", "str:isNullOrEmpty": "is_null_or_empty",
    "math:abs": "m_abs", "math:ceil": "m_ceil", "math:floor": "m_floor", "math:round": "m_round", "math:max": "m_max", "math:min": "m_min",
    "time:now": "time_now", "file:fileName": "file_name", "file:parentPath": "file_parent_path", "file:pathElement": "file_path_element",
    "file:removeExtension": "file_remove_extension", "f:name": "f_name", "f:value": "f_value", "f:path": "f_path", "f:type": "f_type",
    "f:index": "f_index", "f:parentPath": "f_parent_path", "uuid": "uuid", "YYYY": "yyyy", "MM": "mm", "DD": "dd", "hh": "hh",
    "mm": "minute", "ss": "ss", "emptyMap": "empty_map", "emptyList": "empty_list",
    "time:dateTimeToMilliseconds": "date_time_to_ms", "time:createDateFromStringTZ": "create_date_from_string_tz",
    "time:createDateFromString": "create_date_from_string", "time:extractStringFromDate": "extract_string_from_date",
    "time:millisecondsToDateTime": "ms_to_date_time", "time:dateTimeZoneOffset": "date_time_zone_offset", "pipeline:id": "pipeline_id", "runtime:conf": "runtime_conf", "pipeline:title": "pipeline_title", "pipeline:name": "pipeline_id",
    "pipeline:version": "pipeline_version", "sdc:id": "sdc_id", "sdc:hostname": "sdc_hostname",
    "str:unescapeJava": "unescape_java", "str:substringBefore": "substring_before", "str:substringAfter": "substring_after",
    "str:lastIndexOf": "last_index_of", "math:sqrt": "m_sqrt", "math:pow": "m_pow", "math:log": "m_log", "math:log10": "m_log10", "math:exp": "m_exp",
}

# Functions that exist in StreamSets but are deliberately NOT translated, with the reason. translate() raises Untranslatable carrying it (and the
# original expression) so the stage becomes a loud TODO instead of a guess. See reference/el-coverage.md.
REFUSED = {
    "str:split": "separator semantics (character set vs. string) not stated in the documentation we can reach",
    "str:splitKV": "key/value splitting and duplicate-key behavior not stated",
    "str:urlEncode": "Java URLEncoder differs from Python quoting (space, ~, *); charset argument handling not verified",
    "str:urlDecode": "see str:urlEncode",
    "str:isEmpty": "not a documented StreamSets function (str:isNullOrEmpty is)",
    "record:fieldAttribute": "field attributes have no representation in the record graph",
    "record:fieldAttributeOrDefault": "field attributes have no representation in the record graph",
    "record:type": "StreamSets type names (STRING, INTEGER, ...) are not recoverable from Python values",
    "record:id": "record ids are assigned by the engine",
    "pipeline:user": "the user that started the pipeline is engine state",
    "runtime:resourcesDirPath": "engine path",
    "runtime:loadResource": "engine resource directory",
    "runtime:availableProcessors": "engine host property",
    "time:extractStringFromDateTZ": "time-zone pattern handling not verified",
    "field:field": "only defined inside the Hive Metadata processor's column-info context",
}
_TIME_UNITS = {"SECONDS": 1, "MINUTES": 60, "HOURS": 3600, "DAYS": 86400}
_KEYWORDS = {"true": "True", "false": "False", "null": "None", "NULL": "None"}          # NULL is a Data Collector constant
_WORD_OPS = {"eq": "==", "ne": "!=", "lt": "<", "gt": ">", "le": "<=", "ge": ">=", "and": "&&", "or": "||", "not": "!", "div": "/", "mod": "%",
             "empty": "empty"}

_TOKEN = re.compile(r"""\s*(?:
    (?P<num>\d+(?:\.\d+)?)|
    (?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")|
    (?P<id>[A-Za-z_][A-Za-z0-9_]*(?::[A-Za-z_][A-Za-z0-9_]*)?)|
    (?P<op>\|\||&&|==|!=|<=|>=|[-+*/%<>!?:(),.\[\]])
)""", re.X)


def _tokens(s: str):
    i, out = 0, []
    while i < len(s):
        if s[i:].strip() == "":
            break
        m = _TOKEN.match(s, i)
        if not m:
            raise Untranslatable(f"cannot read {s[i:i + 20]!r} in expression {s!r}")
        i = m.end()
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
    return out


class _P:
    def __init__(self, src: str, toks):
        self.src, self.t, self.i = src, toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def op(self, *ops) -> str | None:
        k, v = self.peek()
        if k == "op" and v in ops:
            self.i += 1
            return v
        if k == "id" and v in _WORD_OPS and _WORD_OPS[v] in ops:
            self.i += 1
            return _WORD_OPS[v]
        return None

    def need(self, o: str):
        if not self.op(o):
            raise Untranslatable(f"expected {o!r} in {self.src!r}")

    # precedence climbing: ternary < || < && < equality < relational < additive < multiplicative < unary
    def ternary(self) -> str:
        c = self.or_()
        if self.op("?"):
            a = self.ternary()
            self.need(":")
            b = self.ternary()
            return f"({a} if {c} else {b})"
        return c

    def or_(self) -> str:
        l = self.and_()
        while self.op("||"):
            l = f"({l} or {self.and_()})"
        return l

    def and_(self) -> str:
        l = self.eq()
        while self.op("&&"):
            l = f"({l} and {self.eq()})"
        return l

    def eq(self) -> str:
        l = self.rel()
        while (o := self.op("==", "!=")):
            r = self.rel()
            l = f"fx.eq({l}, {r})" if o == "==" else f"(not fx.eq({l}, {r}))"
        return l

    def rel(self) -> str:
        l = self.add()
        while (o := self.op("<", ">", "<=", ">=")):
            l = f"fx.cmp({l!s}, {o!r}, {self.add()})"
        return l

    def add(self) -> str:
        l = self.mul()
        while (o := self.op("+", "-")):
            l = f"fx.arith({l}, {o!r}, {self.mul()})"
        return l

    def mul(self) -> str:
        l = self.unary()
        while (o := self.op("*", "/", "%")):
            l = f"fx.arith({l}, {o!r}, {self.unary()})"
        return l

    def unary(self) -> str:
        if self.op("!"):
            return f"(not {self.unary()})"
        if self.op("-"):
            return f"fx.arith(0, '-', {self.unary()})"
        k, v = self.peek()
        if k == "id" and v == "empty":
            self.i += 1
            return f"fx.empty({self.unary()})"
        return self.primary()

    def primary(self) -> str:
        k, v = self.take()
        if k == "num":
            return v
        if k == "str":
            body = v[1:-1]
            return repr(re.sub(r"\\(.)", r"\1", body))
        if k == "op" and v == "(":
            e = self.ternary()
            self.need(")")
            return f"({e})"
        if k == "id":
            if self.peek() == ("op", "("):
                self.i += 1
                args = []
                if not self.op(")"):
                    while True:
                        args.append(self.ternary())
                        if self.op(")"):
                            break
                        self.need(",")
                if v in REFUSED:
                    raise Untranslatable(f"TODO function {v}() is not translated: {REFUSED[v]}; original expression: {self.src!r}")
                if v not in FUNCS:
                    raise Untranslatable(f"function {v}() is not supported; original expression: {self.src!r}")
                return f"fx.{FUNCS[v]}({', '.join(['rec', 'f'] if v.startswith('f:') else ['rec'] if v.startswith('record:') else [])}{', ' if args and (v.startswith(('f:', 'record:'))) else ''}{', '.join(args)})"
            if v in _KEYWORDS:
                return _KEYWORDS[v]
            if v in _TIME_UNITS:
                return str(_TIME_UNITS[v])
            if v == "fields":
                return "f_fields"          # Field Mapper aggregation: the mapped fields
            if ":" in v:
                raise Untranslatable(f"{v} is not supported")
            return f"C[{v!r}]"
        raise Untranslatable(f"unexpected {v!r} in {self.src!r}")


def translate_expr(s: str) -> str:
    """Python source for one EL expression body (what is between `${` and `}`)."""
    p = _P(s, _tokens(s))
    code = p.ternary()
    if p.i != len(p.t):
        raise Untranslatable(f"unexpected {p.peek()[1]!r} in {s!r}")
    return code


def _split(text: str):
    """Yield ('lit', text) and ('el', body) pieces of a string with ${...} sections (braces and quotes balanced)."""
    i, lit = 0, []
    while i < len(text):
        if text.startswith("${", i):
            if lit:
                yield "lit", "".join(lit)
                lit = []
            depth, j, q = 1, i + 2, ""
            while j < len(text) and depth:
                c = text[j]
                if q:
                    if c == "\\":
                        j += 1
                    elif c == q:
                        q = ""
                elif c in "'\"":
                    q = c
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                j += 1
            if depth:
                raise Untranslatable(f"unterminated ${{ in {text!r}")
            yield "el", text[i + 2:j - 1]
            i = j
        else:
            lit.append(text[i])
            i += 1
    if lit:
        yield "lit", "".join(lit)


def is_dynamic(v) -> bool:
    return isinstance(v, str) and "${" in v


def translate(v) -> str:
    """Python source for a config value: a literal stays a literal; a string with ${...} becomes an expression."""
    if not isinstance(v, str) or "${" not in v:
        return repr(v)
    parts = list(_split(v))
    if len(parts) == 1 and parts[0][0] == "el":
        return translate_expr(parts[0][1])
    return "fx.interp([" + ", ".join(repr(t) if k == "lit" else translate_expr(t) for k, t in parts) + "])"


# ---- column-wise (vectorized) translation -------------------------------------------------------------------------------------------------------
# `translate_polars` turns an EL expression that touches ONE record's fields into a polars expression over a DataFrame (one row per record),
# for the cases where doing so changes nothing but speed. Anything that depends on per-record state (header attributes, event type, uuid, now(),
# field attributes) or whose coercion we cannot state raises NotColumnwise carrying the original expression: the caller keeps the record-wise form.
# Emitted source uses `pl` (polars), `fx` (for constants such as pipeline:title) and `C` (runtime parameters). Null policy of the emitted code is the
# same as the record-wise fx it mirrors (see reference/el-coverage.md, "Null and coercion"): that policy is itself documentation-derived, not
# checked against a Data Collector.

class NotColumnwise(Untranslatable):
    pass


_PL_UNSAFE_REGEX = re.compile(r"\(\?<|\(\?=|\(\?!|\\[1-9]|[*+?}]\+|\(\?>|\\[pPXRGZ]|\\k")
_NUMLIKE = re.compile(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*$")


class _V:
    """Parser returning (python source of a polars expression, kind). kind: str | num | bool | any | strlit | numlit."""

    def __init__(self, src: str, toks, field_ctx: bool = False, consts: dict | None = None, attrs=None):
        self.src, self.t, self.i, self.field_ctx = src, toks, 0, field_ctx
        self.consts, self.attrs = consts, attrs

    def no(self, why):
        raise NotColumnwise(f"not column-wise: {why}; original expression: {self.src!r}")

    peek, take, op, need = _P.peek, _P.take, _P.op, _P.need

    # precedence: ternary < || < && < equality < relational < additive < multiplicative < unary
    def ternary(self):
        c = self.or_()
        if self.op("?"):
            a = self.ternary()
            self.need(":")
            b = self.ternary()
            if c[1] != "bool":
                self.no("ternary condition is not a boolean expression")
            return f"pl.when({c[0]}).then({a[0]}).otherwise({b[0]})", ("str" if a[1] == b[1] == "str" else "any")
        return c

    def _bool(self, x):
        if x[1] != "bool":
            self.no("operand of and/or/not is not a boolean expression (truthiness of a column is not stated)")
        return f"({x[0]}).fill_null(False)"

    def or_(self):
        l = self.and_()
        while self.op("||"):
            l = (f"({self._bool(l)} | {self._bool(self.and_())})", "bool")
        return l

    def and_(self):
        l = self.eq()
        while self.op("&&"):
            l = (f"({self._bool(l)} & {self._bool(self.eq())})", "bool")
        return l

    @staticmethod
    def _text(x):
        return f"({x[0]}).cast(pl.Utf8)"

    def _arg(self, x):
        """A text argument of a str: function: null arrives as an empty text (JSP EL)."""
        return self._text(x) + ".fill_null('')"

    def eq(self):
        l = self.rel()
        while (o := self.op("==", "!=")):
            r = self.rel()
            if l[1] in ("str", "strlit") and r[1] in ("str", "strlit"):
                code = f"{l[0]}.eq_missing({r[0]})"
            elif {l[1], r[1]} & {"strlit"} and {l[1], r[1]} <= {"strlit", "any", "str"} and not any(
                    x[1] == "strlit" and _NUMLIKE.match(x[3]) for x in (l, r)):
                # any-typed value vs non-numeric string literal: the record-wise fallback compares str(a) == str(b)
                code = f"{self._text(l)}.eq_missing({self._text(r)})"
            elif l[1] in ("num", "numlit") and r[1] in ("num", "numlit"):
                code = f"({l[0]} == {r[0]}).fill_null(False)"
            else:
                self.no("equality between operands whose types are not known (record-wise code coerces numeric strings to numbers)")
            l = (code if o == "==" else f"(~{code})", "bool")
        return l

    def rel(self):
        l = self.add()
        while (o := self.op("<", ">", "<=", ">=")):
            r = self.add()
            if not (l[1] in ("num", "numlit", "any") and r[1] in ("num", "numlit", "any")) and not (l[1] in ("str", "strlit") and r[1] in ("str", "strlit")):
                self.no("relational comparison of operands whose types are not known")
            if l[1] == "any" or r[1] == "any":
                a = f"({l[0]}).cast(pl.Float64)" if l[1] == "any" else l[0]
                b = f"({r[0]}).cast(pl.Float64)" if r[1] == "any" else r[0]
            else:
                a, b = l[0], r[0]
            l = (f"(({a}) {o} ({b})).fill_null(False)", "bool")
        return l

    def _num(self, x):
        if x[1] in ("num", "numlit"):
            return f"({x[0]}).fill_null(0)"
        return f"({x[0]}).cast(pl.Float64).fill_null(0)"        # strict cast: a non-numeric string raises (record-wise: an error record); null -> 0 (EL arithmetic)

    def add(self):
        l = self.mul()
        while (o := self.op("+", "-")):
            r = self.mul()
            l = (f"({self._num(l)} {o} {self._num(r)})", "num")
        return l

    def mul(self):
        l = self.unary()
        while (o := self.op("*", "/", "%")):
            r = self.unary()
            if o in ("/", "%"):
                self.no("division and modulo by zero (and result type) are not verified")
            l = (f"({self._num(l)} * {self._num(r)})", "num")
        return l

    def unary(self):
        if self.op("!"):
            return f"(~{self._bool(self.unary())})", "bool"
        if self.op("-"):
            return f"(-{self._num(self.unary())})", "num"
        k, v = self.peek()
        if k == "id" and v == "empty":
            self.i += 1
            x = self.unary()
            return f"({self._text(x)}.is_null() | ({self._text(x)} == ''))", "bool"
        return self.primary()

    def _lit_str(self, a, what):
        if len(a) < 4 or a[1] != "strlit":
            self.no(f"{what} needs a literal argument")
        return a[3]

    def _scalar(self, a, what):
        """Python source of a run-constant string argument (a literal, a runtime parameter, or str:concat of those)."""
        if len(a) < 3:
            self.no(f"{what} needs a literal or run-constant argument")
        if self.consts is not None:                                    # evaluate now: the emitted expression is run with no builtins (no `str`)
            try:
                return repr(eval(a[2], {"str": str, "C": self.consts}))
            except Exception:
                self.no(f"{what}: argument is not a run constant")
        return a[2]

    def _rx(self, a, what):
        """Python source of a regex argument. Only literal text can be screened for constructs whose Java and Rust meaning differ."""
        if len(a) >= 4 and _PL_UNSAFE_REGEX.search(a[3]):
            self.no(f"{what}: regex uses a construct (lookaround, backreference, possessive, \\p class) whose Java and Rust meaning is not verified to match")
        return self._scalar(a, what)

    def primary(self):
        k, v = self.take()
        if k == "num":
            return f"pl.lit({v})", "numlit"
        if k == "str":
            s = re.sub(r"\\(.)", r"\1", v[1:-1])
            return f"pl.lit({s!r})", "strlit", repr(s), s
        if k == "op" and v == "(":
            e = self.ternary()
            self.need(")")
            return e
        if k != "id":
            self.no(f"unexpected {v!r}")
        if self.peek() == ("op", "("):
            self.i += 1
            args = []
            if not self.op(")"):
                while True:
                    args.append(self.ternary())
                    if self.op(")"):
                        break
                    self.need(",")
            return self.call(v, args)
        if v in _KEYWORDS:
            return {"true": ("pl.lit(True)", "bool"), "false": ("pl.lit(False)", "bool"), "null": ("pl.lit(None)", "any")}[v.lower()]
        if v in _TIME_UNITS:
            return f"pl.lit({_TIME_UNITS[v]})", "numlit"
        if v == "fields" or ":" in v:
            self.no(f"{v} is context-dependent")
        if self.consts is not None:                                   # standalone mode (a defs.yaml has no `C`, no `fx`, no builtins): inline the parameter's current value
            if v not in self.consts:
                self.no(f"runtime parameter {v} has no value to inline")
            return f"pl.lit({self.consts[v]!r})", "any", repr(str(self.consts[v]))
        return f"pl.lit(C[{v!r}])", "any", f"str(C[{v!r}])"          # a runtime parameter: its type is whatever the pipeline parameter holds

    def call(self, fn, a):
        t = self._arg
        n = len(a)
        if fn in REFUSED:
            raise NotColumnwise(f"TODO function {fn}() is not translated: {REFUSED[fn]}; original expression: {self.src!r}")

        def need(k):
            if n != k:
                self.no(f"{fn} takes {k} arguments")
        if fn == "record:value":
            need(1)
            path = self._lit_str(a[0], "record:value")
            m = re.fullmatch(r"/([^/\[\]]+)", path)
            if not m:
                self.no("record:value of a nested or indexed path (struct/list column handling is not defined here)")
            return f"pl.col({m.group(1)!r})", "any"
        if fn == "record:attribute":
            need(1)
            name = self._lit_str(a[0], fn)
            if self.attrs is None or name not in self.attrs:
                self.no(f"record:attribute({name!r}): a header attribute is a column only when an earlier stage of the same DataFrame segment wrote it (origin and event attributes are not columns)")
            return f"pl.col({ATTR_PREFIX + name!r})", "str"
        if fn in ("f:value", "f:name") and self.field_ctx:
            need(0)
            return ("pl.col(name)", "any") if fn == "f:value" else ("pl.lit(name)", "str")
        if fn in ("pipeline:id", "pipeline:name", "pipeline:title", "pipeline:version", "sdc:id", "sdc:hostname", "runtime:conf") and self.consts is not None:
            self.no(f"{fn} needs the run-time `fx` helpers, which a standalone polars_pipeline expression does not have")
        if fn in ("pipeline:id", "pipeline:name", "pipeline:title", "pipeline:version", "sdc:id", "sdc:hostname"):
            need(0)
            return f"pl.lit(fx.{FUNCS[fn]}())", "str", f"fx.{FUNCS[fn]}()"
        if fn == "runtime:conf":
            need(1)
            return f"pl.lit(fx.runtime_conf({self._lit_str(a[0], fn)!r}))", "str"
        if fn in ("str:toUpper", "str:toLower", "str:trim"):
            need(1)
            m = {"str:toUpper": "to_uppercase()", "str:toLower": "to_lowercase()", "str:trim": f"strip_chars({_JAVA_SPACE!r})"}[fn]
            return f"{t(a[0])}.str.{m}", "str"
        if fn == "str:length":
            need(1)
            return f"{t(a[0])}.str.len_chars()", "num"
        if fn == "str:isNullOrEmpty":
            need(1)
            return f"({t(a[0])} == '')", "bool"
        if fn == "str:concat":
            need(2)
            sc = f"(str({a[0][2]}) + str({a[1][2]}))" if len(a[0]) > 2 and len(a[1]) > 2 else None
            code = f"pl.concat_str([{t(a[0])}, {t(a[1])}])"
            return (code, "str", sc) if sc else (code, "str")
        if fn == "str:replace":
            need(3)
            return f"{t(a[0])}.str.replace_all({self._lit_str(a[1], fn)!r}, {self._lit_str(a[2], fn)!r}, literal=True)", "str"
        if fn == "str:replaceAll":
            need(3)
            rep = self._lit_str(a[2], fn)
            if "$" in rep or "\\" in rep:
                self.no("replacement uses group references/escapes (Java and Rust syntax differ)")
            return f"{t(a[0])}.str.replace_all({self._rx(a[1], fn)}, {rep!r})", "str"
        if fn in ("str:contains", "str:startsWith", "str:endsWith"):
            need(2)
            m = {"str:contains": "contains({!r}, literal=True)", "str:startsWith": "starts_with({!r})", "str:endsWith": "ends_with({!r})"}[fn]
            return f"{t(a[0])}.str.{m.format(self._lit_str(a[1], fn))}", "bool"
        if fn == "str:matches":
            need(2)
            return f"{t(a[0])}.str.contains('^(?:' + {self._rx(a[1], fn)} + ')$')", "bool"
        if fn == "str:regExCapture":
            need(3)
            if a[2][1] != "numlit":
                self.no("capture group index must be a literal")
            return f"{t(a[0])}.str.extract({self._rx(a[1], fn)}, {a[2][0][len('pl.lit('):-1]})", "str"          # the first match anywhere; none gives null
        if fn == "str:substring":
            if n not in (2, 3) or any(x[1] != "numlit" for x in a[1:]) or any(not re.fullmatch(r"\d+", x[0][7:-1]) for x in a[1:]):
                self.no("substring needs literal non-negative integer bounds")
            b = int(a[1][0][7:-1])
            if n == 3:
                e = int(a[2][0][7:-1])
                if e < b:
                    self.no("substring end before start (Java throws)")
                return f"{t(a[0])}.str.slice({b}, {e - b})", "str"
            return f"{t(a[0])}.str.slice({b})", "str"
        if fn in ("math:abs", "math:ceil", "math:floor", "math:round"):
            self.no(f"{fn} depends on the value's own type (a whole number is an error for ceil, floor and round, a null stays null), which a column does not tell")
        self.no(f"function {fn}() has no vectorized form here")


_JAVA_SPACE = "".join(map(chr, range(33)))          # what Java's trim() removes
ATTR_PREFIX = "__attr_"          # a header attribute carried as a column; the planner drops these before any sink


def translate_polars_kind(v, *, field_ctx: bool = False, consts: dict | None = None, attrs=None) -> tuple[str, str]:
    """(polars expression source, kind) for a config value (a literal stays `pl.lit(...)`), or NotColumnwise carrying the original expression.

    consts: when given, the source is standalone: runtime parameters are inlined as literals and anything that needs `fx` is refused, so it can be
    evaluated with only `pl` in scope (what polars_pipeline's `with_columns.python_expressions` provides). attrs: names of header attributes that
    earlier stages of the same segment wrote as `__attr_<name>` columns (record:attribute reads those; any other name is refused).
    kind is str | num | bool | any | strlit | numlit."""
    if not isinstance(v, str) or "${" not in v:
        return f"pl.lit({v!r})", "strlit"
    parts = list(_split(v))
    pieces, kind = [], "str"
    for k, text in parts:
        if k == "lit":
            pieces.append(f"pl.lit({text!r})")
            continue
        p = _V(text, _tokens(text), field_ctx, consts, attrs)
        out = p.ternary()
        if p.i != len(p.t):
            raise NotColumnwise(f"unexpected {p.peek()[1]!r} in {text!r}")
        if len(parts) == 1:
            return out[0], out[1]
        pieces.append(f"({out[0]}).cast(pl.Utf8).fill_null('')")
    return "pl.concat_str([" + ", ".join(pieces) + "])", kind


def translate_polars(v, *, field_ctx: bool = False, consts: dict | None = None, attrs=None) -> str:
    """Polars expression source for a config value; see translate_polars_kind."""
    return translate_polars_kind(v, field_ctx=field_ctx, consts=consts, attrs=attrs)[0]
