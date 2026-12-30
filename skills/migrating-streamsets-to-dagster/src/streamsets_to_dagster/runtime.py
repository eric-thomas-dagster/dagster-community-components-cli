"""Runtime for generated StreamSets migrations (copied into each generated project as `runtime.py`).

StreamSets moves *records* (a value tree plus string attributes) through a graph of stages in batches. This module keeps that model so a
translated pipeline behaves the way the original stage graph does: origins emit batches (and events), processors and destinations consume
them, a Stream Selector fans out by lane. A Dagster materialization runs the graph until every origin is exhausted ("no-more-data").

Environment:
  SDC_DRY_RUN=1                 origins read nothing and destinations/executors log instead of writing (used by `validate --execute`)
  SDC_PARAM_<NAME>              overrides runtime parameter NAME (the pipeline's constants)
  SDC_SECRET_<NAME>             value of a credential-like runtime parameter (never stored in the project)
  SDC_SQLALCHEMY_URL_<STAGE>    full SQLAlchemy URL for a JDBC stage, replacing the one derived from the stage's JDBC URL
"""

import copy
import datetime as _dt
import fnmatch
import json
import math
import os
import re
import struct
import uuid as _uuid
from dataclasses import dataclass, field


class SdcCaveat(Exception):
    """A stage that was not translated: raised when the stage receives data, so a gap can never pass as success."""


def load_offsets(context, asset_key) -> dict:
    """Offsets stored by the previous materialization (SDC keeps them in the pipeline's offset file)."""
    try:
        ev = context.instance.get_latest_materialization_event(asset_key)
        md = ev.asset_materialization.metadata if ev and ev.asset_materialization else {}
        return dict(md["sdc_offsets"].value) if "sdc_offsets" in md else {}
    except Exception:                                    # noqa: BLE001 - no instance or no history: start from the beginning
        return {}


def stage_secret(inst: str, name: str) -> str:
    """A credential literal that was removed from the export: SDC_SECRET_<STAGE>_<NAME>."""
    return os.environ.get(f"SDC_SECRET_{re.sub(r'[^A-Za-z0-9]', '_', inst).upper()}_{name}", "")


def dry_run() -> bool:
    return os.environ.get("SDC_DRY_RUN") == "1"


def constants(defaults: dict, secrets: list[str], overrides: dict | None = None) -> dict:
    """Runtime parameters: launchpad config (overrides) first, then SDC_PARAM_<NAME>, then the exported default; credentials from SDC_SECRET_<NAME>."""
    out = dict(defaults)
    for k in list(out):
        out[k] = os.environ.get(f"SDC_PARAM_{k}", out[k])
    for k, v in (overrides or {}).items():
        if v is not None and k in out:
            out[k] = v
    for k in secrets:
        v = os.environ.get(f"SDC_SECRET_{k}")
        if v is None and not dry_run():
            v = ""      # resolved lazily: a stage that needs it fails with a clear message when it connects
        out[k] = v or ""
    return out


@dataclass
class Record:
    value: dict = field(default_factory=dict)
    attrs: dict = field(default_factory=dict)
    event: str | None = None

    @property
    def attributes(self) -> dict:                 # name used by StreamSets scripts
        return self.attrs

    def copy(self) -> "Record":
        import copy
        return Record(copy.deepcopy(self.value), dict(self.attrs), self.event)


# ---- field paths: "/a/b", "/a[0]/b", "/" ------------------------------------------------------------------------------------------------------
def _parts(path: str) -> list:
    out = []
    for seg in [x for x in path.strip().split("/") if x != ""]:
        seg = seg.strip("'\"")
        m = re.match(r"^(.*?)((?:\[\d+\])+)$", seg)
        if m and m.group(1):
            out.append(m.group(1))
            out += [int(i) for i in re.findall(r"\[(\d+)\]", m.group(2))]
        else:
            out.append(seg)
    return out


def get_path(value, path: str, default=None):
    cur = value
    for p in _parts(path):
        try:
            cur = cur[p]
        except (KeyError, IndexError, TypeError):
            return default
    return cur


def set_path(value: dict, path: str, v) -> None:
    ps = _parts(path)
    if not ps:
        if isinstance(v, dict):
            value.clear()
            value.update(v)
        return
    cur = value
    for p in ps[:-1]:
        cur = cur.setdefault(p, {}) if isinstance(cur, dict) else cur[p]
    if isinstance(cur, dict):
        cur[ps[-1]] = v
    else:
        cur[ps[-1]] = v


def del_path(value: dict, path: str) -> bool:
    ps = _parts(path)
    if not ps:
        value.clear()
        return True
    cur = value
    for p in ps[:-1]:
        try:
            cur = cur[p]
        except (KeyError, IndexError, TypeError):
            return False
    try:
        del cur[ps[-1]]
        return True
    except (KeyError, IndexError, TypeError):
        return False


def _truthy(x) -> bool:
    return bool(x) if not isinstance(x, str) else x.lower() == "true"


# ---- values as Data Collector (Java) holds and writes them --------------------------------------------------------------------------------------
class Float32(float):
    """A FLOAT field. Data Collector keeps it in 32 bits: the value is rounded to that, arithmetic on it is 64-bit, and its text is the shortest that reads back."""
    def __new__(cls, x):
        try:
            return super().__new__(cls, struct.unpack("f", struct.pack("f", float(x)))[0])
        except OverflowError:                            # past the 32-bit range Java gives Infinity
            return super().__new__(cls, math.copysign(math.inf, float(x)))

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


def java_text(v) -> str:
    """The text Java writes for a value: null is empty, booleans are lower case, and a double is `1.0`, `1.0E-4` or `3.717184E7`."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if not isinstance(v, float):
        return str(v)
    if math.isnan(v):
        return "NaN"
    size, sign, single = abs(float(v)), "-" if math.copysign(1, v) < 0 else "", isinstance(v, Float32)
    if math.isinf(size):
        return sign + "Infinity"
    if size == 0:
        return sign + "0.0"
    bits = 24 if single else 53
    if 2 ** bits <= size < 2 ** 62:                      # Java writes these from the exact whole number
        step = 10 ** int(max(0, math.frexp(size)[1] - bits - 2) * math.log10(2))
        whole, rest = divmod(int(size), step)
        shortest = str((whole + (rest * 2 >= step > 1)) * step)
    elif single:
        shortest = next(s for s in (f"{size:.{p}g}" for p in range(1, 18)) if float(Float32(s)) == size)
    else:
        shortest = repr(size)
    import decimal
    _, digits, exponent = decimal.Decimal(shortest).normalize().as_tuple()
    text, point = "".join(map(str, digits)), len(digits) + exponent
    if not -3 < point <= 7:
        return f"{sign}{text[0]}.{text[1:] or '0'}E{point - 1}"
    if point <= 0:
        return f"{sign}0.{'0' * -point}{text}"
    if point >= len(text):
        return f"{sign}{text}{'0' * (point - len(text))}.0"
    return f"{sign}{text[:point]}.{text[point:]}"


def _dumps(v) -> str:
    """A value as JSON; a FLOAT is written with its own digits (0.1), not those of its 64-bit form (0.10000000149011612)."""
    def plain(x):
        if isinstance(x, Float32):
            return float(java_text(x))
        if isinstance(x, dict):
            return {k: plain(y) for k, y in x.items()}
        return [plain(y) for y in x] if isinstance(x, (list, tuple)) else x
    return json.dumps(plain(v), default=str)


_JAVA_SPACE = "".join(map(chr, range(33)))               # what Java's trim() removes; Python's strip() also takes Unicode spaces


def _coerce(x):
    """A value used as a number: null is 0, text is a whole number unless it has a `.`, `e` or `E`. Text that is not a number and booleans are errors."""
    if x is None or x == "":
        return 0
    if isinstance(x, bool):
        raise TypeError("a boolean is not a number")
    if isinstance(x, str):
        return float(x) if re.search(r"[.eE]", x) else int(x)
    if not isinstance(x, (int, float)) and type(x).__name__ != "Decimal":
        raise TypeError(f"{type(x).__name__} is not a number")
    return x


def _java_replacement(repl: str):
    """A Java replacement text ($1, ${name}, backslash escapes) as a function of the match."""
    def go(m):
        out, i = [], 0
        while i < len(repl):
            c = repl[i]
            if c == "\\":
                if i + 1 >= len(repl):
                    raise ValueError("the replacement ends with a backslash")
                out.append(repl[i + 1])
                i += 2
            elif c == "$":
                name = re.match(r"\{([A-Za-z][A-Za-z0-9]*)\}", repl[i + 1:])
                if name:
                    out.append(m.group(name.group(1)) or "")
                    i += 1 + name.end()
                    continue
                if not repl[i + 1:i + 2].isdigit():
                    raise ValueError("illegal group reference in the replacement")
                j = i + 2
                while repl[j:j + 1].isdigit() and int(repl[i + 1:j + 1]) <= m.re.groups:
                    j += 1
                out.append(m.group(int(repl[i + 1:j])) or "")
                i = j
            else:
                out.append(c)
                i += 1
        return "".join(out)
    return go


class fx:
    """Implementations of the supported EL functions. Names match `el.FUNCS`. The rules come from the open-source Data Collector code and the JSP 2.0 expression
    language it evaluates (reference/el-coverage.md). A function that raises makes the record an error record."""

    @staticmethod
    def interp(parts):
        return "".join(java_text(p) for p in parts)

    @staticmethod
    def eq(a, b):
        if a is None or b is None:
            return a is b
        if isinstance(a, bool) or isinstance(b, bool):
            return _truthy(a) == _truthy(b)
        if isinstance(a, (int, float)) or isinstance(b, (int, float)):
            return _coerce(a) == _coerce(b)              # a text that is not a number is an error
        return a == b if type(a) is type(b) else java_text(a) == java_text(b)

    @staticmethod
    def cmp(a, op, b):
        if a is None or b is None:
            return a is b and op in ("<=", ">=")
        if isinstance(a, (int, float)) or isinstance(b, (int, float)):
            a, b = _coerce(a), _coerce(b)
        elif type(a) is not type(b):
            a, b = java_text(a), java_text(b)
        return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]

    @staticmethod
    def arith(a, op, b):
        x, y = _coerce(a), _coerce(b)
        if op == "/":                                    # always a double; by zero Infinity or NaN
            x, y = float(x), float(y)
            return x / y if y else math.nan if not x or math.isnan(x) else math.copysign(math.inf, x) * math.copysign(1, y)
        if op == "%":
            if isinstance(x, int) and isinstance(y, int):
                r = abs(x) % abs(y)                      # by zero an error; the sign is the left side's
                return -r if x < 0 else r
            x, y = float(x), float(y)
            return math.fmod(x, y) if y and not math.isinf(x) else math.nan
        if isinstance(x, float) or isinstance(y, float):
            x, y = float(x), float(y)
        return x + y if op == "+" else x - y if op == "-" else x * y

    @staticmethod
    def empty(x):
        return x is None or x == "" or x == [] or x == {}

    @staticmethod
    def record_value(rec, path):
        return get_path(rec.value, path)

    @staticmethod
    def record_value_or(rec, path, default):
        v = get_path(rec.value, path)
        return default if v is None else v

    @staticmethod
    def record_attribute(rec, name):
        return rec.attrs.get(name)

    @staticmethod
    def record_attribute_or(rec, name, default):
        v = rec.attrs.get(name)
        return default if v is None else v

    @staticmethod
    def record_exists(rec, path):
        return get_path(rec.value, path, _MISSING) is not _MISSING

    @staticmethod
    def record_event_type(rec):
        return rec.event

    # A text argument that is null arrives as "" (JSP EL), so these give text, never null and never the word "None".
    to_lower = staticmethod(lambda s: java_text(s).lower())
    to_upper = staticmethod(lambda s: java_text(s).upper())
    trim = staticmethod(lambda s: java_text(s).strip(_JAVA_SPACE))
    length = staticmethod(lambda s: len(java_text(s)))
    concat = staticmethod(lambda a, b: java_text(a) + java_text(b))
    replace = staticmethod(lambda s, a, b: java_text(s).replace(java_text(a), java_text(b)))
    contains = staticmethod(lambda s, sub: java_text(sub) in java_text(s))
    starts_with = staticmethod(lambda s, p: java_text(s).startswith(java_text(p)))
    ends_with = staticmethod(lambda s, p: java_text(s).endswith(java_text(p)))
    index_of = staticmethod(lambda s, sub: java_text(s).find(java_text(sub)))
    is_null_or_empty = staticmethod(lambda s: s is None or s == "")

    @staticmethod
    def substring(s, start, end=None):
        """Positions past the end are cut to the text; a negative one, or an end before the start, is an error."""
        s, start = java_text(s), int(start)
        end = len(s) if end is None else int(end)
        if start < 0 or end < 0:
            raise ValueError("a substring position is negative")
        if s and min(end, len(s)) < start <= len(s):
            raise ValueError("the substring ends before it starts")
        return s[start:end]

    @staticmethod
    def truncate(s, n):
        if int(n) < 0:
            raise ValueError("a truncate length is negative")
        return java_text(s)[:int(n)]

    @staticmethod
    def replace_all(s, pattern, repl):
        return re.sub(pattern, _java_replacement(java_text(repl)), java_text(s))

    @staticmethod
    def matches(s, pattern):
        return re.fullmatch(pattern, java_text(s)) is not None     # whole-string match, as Java's String.matches (mapping.md)

    @staticmethod
    def reg_ex_capture(s, pattern, group):
        """The group of the first match anywhere in the text (Java's Matcher.find), or null without a match. Not a whole-string match, unlike `matches`."""
        m = re.search(pattern, java_text(s))
        return m.group(int(group)) if m else None

    @staticmethod
    def unescape_java(s):
        """Java String-literal unescapes (\\n \\t \\r \\b \\f \\' \\" \\\\ \\uXXXX, octal). null -> null (commons-lang unescapeJava(null))."""
        if s is None:
            return None
        s = str(s)
        out, i = [], 0
        simple = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "'": "'", '"': '"', "\\": "\\"}
        while i < len(s):
            c = s[i]
            if c != "\\" or i + 1 >= len(s):
                out.append(c)
                i += 1
                continue
            n = s[i + 1]
            if n in simple:
                out.append(simple[n])
                i += 2
            elif n == "u":
                h = s[i + 2:i + 6]
                if len(h) == 4 and all(x in "0123456789abcdefABCDEF" for x in h):
                    out.append(chr(int(h, 16)))
                    i += 6
                else:
                    raise ValueError(f"unable to parse unicode escape in {s!r}")
            elif n in "01234567":
                j = i + 1
                while j < len(s) and j < i + 4 and s[j] in "01234567":
                    j += 1
                out.append(chr(int(s[i + 1:j], 8)))
                i = j
            else:
                out.append(n)          # commons-lang drops the backslash of an unknown escape
                i += 2
        return "".join(out)

    @staticmethod
    def substring_before(s, sep):
        """commons-lang StringUtils.substringBefore: separator not found -> the whole string; null -> null."""
        if s is None:
            return None
        s = str(s)
        i = s.find(str(sep)) if sep else -1
        return s if i < 0 else s[:i]

    @staticmethod
    def substring_after(s, sep):
        """commons-lang StringUtils.substringAfter: separator not found -> empty string; null -> null."""
        if s is None:
            return None
        s = str(s)
        i = s.find(str(sep)) if sep else -1
        return "" if i < 0 else s[i + len(str(sep)):]

    last_index_of = staticmethod(lambda s, sub: java_text(s).rfind(java_text(sub)))

    @staticmethod
    def _java_math(fn, *xs):
        """Java Math semantics at the edges: domain errors give NaN, overflow gives +-Infinity (Python raises)."""
        try:
            return fn(*[float(x) for x in xs])
        except ValueError:
            return float("nan")
        except OverflowError:
            return float("inf")

    m_sqrt = staticmethod(lambda x: fx._java_math(lambda v: __import__("math").sqrt(v), x))
    m_pow = staticmethod(lambda x, y: fx._java_math(lambda a, b: __import__("math").pow(a, b), x, y))
    m_exp = staticmethod(lambda x: fx._java_math(lambda v: __import__("math").exp(v), x))
    m_log10 = staticmethod(lambda x: -float("inf") if float(x) == 0 else fx._java_math(lambda v: __import__("math").log10(v), x))
    m_log = staticmethod(lambda x: -float("inf") if float(x) == 0 else fx._java_math(lambda v: __import__("math").log(v), x))

    @staticmethod
    def sdc_id():
        """`sdc:id()` is the Data Collector's id. Here: environment variable SDC_ID (set it to the id the pipelines were registered under)."""
        if "SDC_ID" not in os.environ:
            raise KeyError("set SDC_ID (sdc:id())")
        return os.environ["SDC_ID"]

    sdc_hostname = staticmethod(lambda: __import__("socket").gethostname())

    @staticmethod
    def pipeline_version():
        if "version" not in fx.PIPELINE:
            raise KeyError("fx.PIPELINE has no 'version' (pipeline:version())")
        return fx.PIPELINE["version"]

    @staticmethod
    def _n(x):
        """A math:* argument: null stays null, text with a `.` is a double and other text a whole number (`1e3` and ` 3` are errors)."""
        if x is None or (isinstance(x, (int, float)) and not isinstance(x, bool)) or type(x).__name__ == "Decimal":
            return x
        if isinstance(x, str) and "." in x:
            return float(x)
        if isinstance(x, str) and re.fullmatch(r"[-+]?[0-9]+", x):
            return int(x)
        raise ValueError(f"{x!r} is not a number")

    @staticmethod
    def _pick(fn, a, b):
        a, b = fx._n(a), fx._n(b)
        if a is None or b is None:
            return None
        if type(a) is not type(b) and not (isinstance(a, float) and isinstance(b, float)):
            raise TypeError("math:max and math:min need two numbers of the same type")
        return fn(a, b)

    @staticmethod
    def _to_whole(x, how):
        x = fx._n(x)
        if x is None:
            return None
        if isinstance(x, int):
            raise TypeError(f"math:{how} of a whole number is an error in Data Collector")
        x = float(x)
        if math.isnan(x) or math.isinf(x):
            return x if how != "round" else 0 if math.isnan(x) else (2 ** 63 - 1 if x > 0 else -2 ** 63)
        if how == "ceil":
            return float(math.ceil(x))
        f = math.floor(x)
        return float(f) if how == "floor" else f + (x - f >= 0.5)          # half up; floor(x + 0.5) gives 1 for 0.49999999999999994

    m_abs = staticmethod(lambda x: None if fx._n(x) is None else abs(fx._n(x)))
    m_max = staticmethod(lambda a, b: fx._pick(max, a, b))
    m_min = staticmethod(lambda a, b: fx._pick(min, a, b))
    m_ceil = staticmethod(lambda x: fx._to_whole(x, "ceil"))
    m_floor = staticmethod(lambda x: fx._to_whole(x, "floor"))
    m_round = staticmethod(lambda x: fx._to_whole(x, "round"))

    @staticmethod
    def time_now():
        return _dt.datetime.now(_dt.timezone.utc)

    yyyy = staticmethod(lambda: f"{_dt.datetime.now(_dt.timezone.utc):%Y}")
    mm = staticmethod(lambda: f"{_dt.datetime.now(_dt.timezone.utc):%m}")
    dd = staticmethod(lambda: f"{_dt.datetime.now(_dt.timezone.utc):%d}")
    hh = staticmethod(lambda: f"{_dt.datetime.now(_dt.timezone.utc):%H}")
    minute = staticmethod(lambda: f"{_dt.datetime.now(_dt.timezone.utc):%M}")
    ss = staticmethod(lambda: f"{_dt.datetime.now(_dt.timezone.utc):%S}")
    uuid = staticmethod(lambda: str(_uuid.uuid4()))
    PIPELINE: dict = {"id": "", "title": ""}

    @staticmethod
    def runtime_conf(name):
        """`runtime:conf('x')` reads Data Collector's configuration; here the environment variable SDC_RUNTIME_CONF_<X>."""
        key = "SDC_RUNTIME_CONF_" + re.sub(r"[^A-Za-z0-9]", "_", str(name)).upper()
        if key not in os.environ:
            raise KeyError(f"set {key} (runtime:conf({name!r}))")
        return os.environ[key]

    pipeline_id = staticmethod(lambda: fx.PIPELINE["id"])
    pipeline_title = staticmethod(lambda: fx.PIPELINE["title"])

    @staticmethod
    def date_time_to_ms(d):
        d = d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)
        return int(d.timestamp() * 1000)

    @staticmethod
    def ms_to_date_time(ms):
        return _dt.datetime.fromtimestamp(float(ms) / 1000, _dt.timezone.utc)

    @staticmethod
    def create_date_from_string(s, java_fmt):
        return None if s is None or s == "" else parse_date(s, java_fmt)          # an empty text is null, a wrong one an error

    @staticmethod
    def create_date_from_string_tz(s, tz, java_fmt):
        import zoneinfo
        try:
            d = parse_date(s, java_fmt)
        except ValueError:                               # unlike createDateFromString, this one gives null for a wrong text
            return None
        return d if d.tzinfo else d.replace(tzinfo=zoneinfo.ZoneInfo(tz))

    @staticmethod
    def date_time_zone_offset(d, tz):
        import zoneinfo
        d = d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)
        return int(d.astimezone(zoneinfo.ZoneInfo(tz)).utcoffset().total_seconds() * 1000)

    @staticmethod
    def extract_string_from_date(d, java_fmt):
        if d is None:
            return ""
        ms = f"{d.microsecond // 1000:03d}"              # SSS is milliseconds; strftime's %f would write microseconds
        return d.strftime(_strptime_format(java_fmt).replace("%f", ms))
    empty_map = staticmethod(lambda: {})
    empty_list = staticmethod(lambda: [])

    file_name = staticmethod(lambda p: None if not p else str(p).rstrip("/").rsplit("/", 1)[-1])
    file_parent_path = staticmethod(lambda p: None if not p else str(p).rstrip("/").rsplit("/", 1)[0] if "/" in str(p).strip("/") else "/")
    file_remove_extension = staticmethod(lambda p: None if not p else str(p).rsplit(".", 1)[0])

    @staticmethod
    def file_path_element(p, i):
        """A negative index counts from the end; one outside the path gives null."""
        parts, i = [x for x in str(p or "").split("/") if x], int(i)
        return parts[i] if -len(parts) <= i < len(parts) else None

    # Field Mapper context: `f` is a dict {name, value, path, type, index}
    f_name = staticmethod(lambda rec, f: f["name"])
    f_value = staticmethod(lambda rec, f: f["value"])
    f_path = staticmethod(lambda rec, f: f["path"])
    f_type = staticmethod(lambda rec, f: type(f["value"]).__name__)
    f_index = staticmethod(lambda rec, f: f.get("index", 0))
    f_parent_path = staticmethod(lambda rec, f: f["path"].rsplit("/", 1)[0] or "/")


_MISSING = object()


# ---- Java date patterns -> strptime --------------------------------------------------------------------------------------------------------------
_JAVA = [("yyyy", "%Y"), ("YYYY", "%Y"), ("SSS", "%f"), ("MMMM", "%B"), ("MMM", "%b"), ("MM", "%m"), ("dd", "%d"), ("HH", "%H"), ("mm", "%M"), ("ss", "%S"),
         ("EEE", "%a"), ("y", "%Y"), ("M", "%m"), ("d", "%d"), ("H", "%H"), ("m", "%M"), ("s", "%S"), ("Z", "%z"), ("z", "%Z"), ("X", "%z")]


def _strptime_format(java: str) -> str:
    out, i = "", 0
    while i < len(java):
        if java[i] == "'":
            j = java.index("'", i + 1)
            out += java[i + 1:j]
            i = j + 1
            continue
        for tok, py in _JAVA:
            if java.startswith(tok, i):
                out += py
                i += len(tok)
                break
        else:
            out += java[i].replace("%", "%%")
            i += 1
    return out


# StreamSets' named date formats (Field Type Converter)
NAMED_DATE_FORMATS = {"YYYY_MM_DD": "yyyy-MM-dd", "YYYY_MM_DD_HH_MM_SS": "yyyy-MM-dd HH:mm:ss", "YYYY_MM_DD_HH_MM_SS_SSS": "yyyy-MM-dd HH:mm:ss.SSS",
                      "DD_MM_YYYY": "dd-MM-yyyy", "MM_DD_YYYY": "MM-dd-yyyy"}


def parse_date(s, java: str):
    if isinstance(s, _dt.datetime):
        return s
    return _dt.datetime.strptime(str(s).strip(), _strptime_format(java))


# ---- engine --------------------------------------------------------------------------------------------------------------------------------
class Stage:
    """A node: `fn(records) -> {lane: [records]}` for processors/targets; origins set `gen` instead."""

    def __init__(self, instance, fn=None, gen=None, inputs=(), outputs=(), events=(), on_error="TO_ERROR", pre=(), req=()):
        self.instance, self.fn, self.gen, self.req = instance, fn, gen, list(req)
        self.inputs, self.outputs, self.events = list(inputs), list(outputs), list(events)
        self.on_error, self.pre = on_error, list(pre)


class Run:
    def __init__(self, context, name: str, C: dict, offsets: dict | None = None, pid: str = "", conns: dict | None = None):
        self.ctx, self.name, self.C = context, name, C
        _CONNS.clear()
        _CONNS.update(conns or {})                       # stage instance -> SqlConnection resource (read by sa_url)
        fx.PIPELINE = {"id": pid or name, "title": name}
        self.offsets_in, self.offsets_out = dict(offsets or {}), dict(offsets or {})
        self.stages: list[Stage] = []
        self.counts = {"records_in": {}, "records_out": {}, "errors": {}, "discarded": {}}
        self.dry = dry_run()
        self.stubs: list[tuple[str, str]] = []
        self.closers: list = []
        self.on_success: list = []
        self.probe, self.pending = False, []             # probe mode (sensors): origins list what is new after the stored offset, read nothing
        self.dests: set = set()                          # destination stage instances: records written, column schema
        self.columns: dict = {}
        import time as _t
        self.started = _t.time()

    def _columns(self, recs) -> None:
        for r in recs[:200]:
            if isinstance(r.value, dict):
                for k, v in r.value.items():
                    if v is not None and self.columns.get(k) in (None, "unknown"):
                        self.columns[k] = "float" if isinstance(v, Float32) else type(v).__name__
                    self.columns.setdefault(k, "unknown")

    def add(self, stage: Stage) -> None:
        self.stages.append(stage)

    def log(self, msg: str) -> None:
        (self.ctx.log.info if self.ctx is not None else print)(msg)

    def _precond(self, st: Stage, recs: list[Record]) -> list[Record]:
        if not st.pre and not st.req:
            return recs
        keep = []
        for r in recs:
            if st.req and any(get_path(r.value, f, _MISSING) is _MISSING for f in st.req):
                self._err(st, r, "required field missing")
            elif all(_holds(p, r) for p in st.pre):
                keep.append(r)
            else:
                self._err(st, r, "stageRecordPreconditions not met", drop_ok=True)
        return keep

    def _err(self, st: Stage, rec: Record, why: str, drop_ok: bool = False) -> None:
        if st.on_error == "DISCARD":                     # On Record Error = Discard: dropped silently, not an error record (as Data Collector counts it)
            self.counts["discarded"][st.instance] = self.counts["discarded"].get(st.instance, 0) + 1
            return
        self.counts["errors"][st.instance] = self.counts["errors"].get(st.instance, 0) + 1
        if st.on_error == "STOP_PIPELINE":
            raise RuntimeError(f"{st.instance}: {why}")

    def _deliver(self, lanes: dict, pending: dict) -> None:
        for lane, recs in lanes.items():
            if recs:
                pending.setdefault(lane, []).extend(recs)

    def _push(self, st_index: int, pending: dict, order: list[Stage]) -> None:
        for st in order[st_index:]:
            if st.gen is not None:
                continue
            recs = [r for ln in st.inputs for r in pending.pop(ln, [])]
            if not recs:
                continue
            recs = self._precond(st, recs)
            if not recs:
                continue
            self.counts["records_in"][st.instance] = self.counts["records_in"].get(st.instance, 0) + len(recs)
            if st.instance in self.dests:
                self._columns(recs)
            out = st.fn(recs) or {}
            for ln, rs in out.items():
                self.counts["records_out"][st.instance] = self.counts["records_out"].get(st.instance, 0) + len(rs)
            self._deliver(out, pending)

    def execute(self) -> dict:
        try:
            stats = self._execute()
            for hook in self.on_success:          # e.g. commit Kafka offsets, only once the whole run succeeded
                hook()
            return stats
        finally:
            for c in self.closers:
                c()

    def _execute(self) -> dict:
        if self.stubs:
            # A stage that was not translated means this graph is not the original pipeline: fail before touching any data, never "succeed".
            raise SdcCaveat("SDC-CAVEAT: " + "; ".join(f"{i}: {why}" for i, why in self.stubs))
        order = _topo(self.stages)
        origins = [s for s in order if s.gen is not None]
        for o in origins:
            pending: dict = {}
            for lanes in o.gen():
                self.counts["records_out"][o.instance] = self.counts["records_out"].get(o.instance, 0) + sum(len(v) for ln, v in lanes.items() if ln in o.outputs)
                self._deliver(lanes, pending)
                self._push(0, pending, order)
            # origin exhausted: the batch pipeline's "no-more-data" event
            if o.events:
                self._deliver({o.events[0]: [Record({}, {"sdc.event.type": "no-more-data"}, "no-more-data")]}, pending)
                self._push(0, pending, order)
        return {"records_in": self.counts["records_in"], "records_out": self.counts["records_out"], "error_records": self.counts["errors"],
                "discarded_records": self.counts["discarded"]}


def fx_truthy(x) -> bool:
    return _truthy(x)


def _holds(cond, rec) -> bool:
    """A stage precondition; one that cannot be evaluated counts as not met."""
    try:
        return fx_truthy(cond(rec))
    except Exception:                                    # noqa: BLE001 - the record follows stageOnRecordError
        return False


def _topo(stages: list[Stage]) -> list[Stage]:
    prod = {ln: s.instance for s in stages for ln in [*s.outputs, *s.events]}
    by = {s.instance: s for s in stages}
    out, seen = [], set()

    def visit(s: Stage):
        if s.instance in seen:
            return
        seen.add(s.instance)
        for ln in s.inputs:
            if ln in prod:
                visit(by[prod[ln]])
        out.append(s)
    for s in stages:
        visit(s)
    return out


# ---- stage factories ------------------------------------------------------------------------------------------------------------------------
def _each(st_holder: dict, run: Run, fn):
    """Apply fn(record)->record|list|None to every record, routing a failure per the stage's error policy."""
    def go(recs):
        out = []
        for r in recs:
            try:
                res = fn(r)
            except Exception as e:                    # noqa: BLE001 - a bad record follows stageOnRecordError
                run._err(st_holder["st"], r, f"{type(e).__name__}: {e}")
                continue
            if res is None:
                continue
            out.extend(res if isinstance(res, list) else [res])
        return out
    return go


def expression(run: Run, inst: str, fields, headers, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Expression Evaluator: fields = [(path, fn)], headers = [(attribute, fn)]. Fields are set first, in
    order, so each expression sees the earlier results and header expressions see the changed record. A header attribute is text: null gives ""."""
    holder: dict = {}

    def one(r: Record):
        for path, fn in fields:
            set_path(r.value, path, fn(r))
        for name, fn in headers:
            r.attrs[name] = java_text(fn(r))
        return r
    each = _each(holder, run, one)
    st = Stage(inst, lambda recs: {outputs[0]: each(recs)} if outputs else {}, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)
    holder["st"] = st
    run.add(st)


def field_filter(run: Run, inst: str, op: str, fields: list[str], *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Remover (stage FieldFilter): op is REMOVE | KEEP | REMOVE_NULL | REMOVE_EMPTY | REMOVE_NULL_EMPTY | REMOVE_CONSTANT."""
    def one(r: Record):
        if op == "REMOVE":
            for f in fields:
                del_path(r.value, f)
        elif op == "KEEP":
            kept = {}
            for f in fields:
                v = get_path(r.value, f, _MISSING)
                if v is not _MISSING:
                    set_path(kept, f, v)
            r.value = kept
        return r
    holder: dict = {}
    each = _each(holder, run, one)
    st = Stage(inst, lambda recs: {outputs[0]: each(recs)}, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)
    holder["st"] = st
    run.add(st)


def field_flattener(run: Run, inst: str, fields: list[str], sep: str, target: str, remove: bool, *, in_place: bool = False, collision: str = "TO_ERROR", inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """collision: TO_ERROR (default: a flattened name that already exists sends the record to error) or anything else (the flattened value overwrites)."""
    def flat(v, prefix):
        if isinstance(v, dict):
            for k, x in v.items():
                yield from flat(x, f"{prefix}{sep}{k}" if prefix else str(k))
        elif isinstance(v, list):
            for i, x in enumerate(v):
                yield from flat(x, f"{prefix}{sep}{i}" if prefix else str(i))      # list elements are numbered with the separator: l.0, l.1 (Data Collector 3.18.1)
        else:
            yield prefix, v

    def one(r: Record):
        for f in fields:
            sub = get_path(r.value, f, _MISSING)
            if sub is _MISSING:
                continue
            if in_place and f.strip("/") != "":
                set_path(r.value, f, dict(flat(sub, "")))      # flatten inside the field, in its place: o = {"k": 1, "d.deep": 2}
                continue
            if f.strip("/") == "":
                sub = copy.deepcopy(sub)
            if remove:
                del_path(r.value, f)
            base = "" if target in ("", "/") else f.strip("/").replace("/", sep)      # flattening to the root drops the parent's name (mapping.md: unverified)
            for k, x in flat(sub, base):
                if target in ("", "/"):
                    if collision == "TO_ERROR" and k in r.value and not (k == f.strip("/") and remove):
                        raise ValueError(f"flattened field name {k!r} collides with an existing field")
                    r.value[k] = x                       # keys such as `a.c[0]` are names, not paths
                else:
                    path = target.rstrip("/") + "/" + k
                    if collision == "TO_ERROR" and get_path(r.value, path, _MISSING) is not _MISSING:
                        raise ValueError(f"flattened field name {path!r} collides with an existing field")
                    set_path(r.value, path, x)
        return r
    holder: dict = {}
    each = _each(holder, run, one)
    st = Stage(inst, lambda recs: {outputs[0]: each(recs)}, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)
    holder["st"] = st
    run.add(st)


def selector(run: Run, inst: str, preds, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Stream Selector: preds = [(lane, fn)] in order; fn None marks the `default` lane. A record goes to every lane whose predicate is true.
    A predicate that cannot be evaluated sends the record to error; lanes before it keep their copy, lanes after it (and `default`) get none."""
    def go(recs):
        out = {ln: [] for ln, _ in preds}
        for r in recs:
            hit = bad = False
            for ln, fn in preds:
                try:
                    if fn is not None and fx_truthy(fn(r)):
                        out[ln].append(r.copy() if hit else r)
                        hit = True
                except Exception as e:                   # noqa: BLE001 - a bad record follows stageOnRecordError
                    run._err(st, r, f"{type(e).__name__}: {e}")
                    bad = True
                    break
            if not hit and not bad:
                for ln, fn in preds:
                    if fn is None:
                        out[ln].append(r)
        return out
    st = Stage(inst, go, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)
    run.add(st)


def field_mapper(run: Run, inst: str, operate_on: str, mapping, cond, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Mapper over FIELD_NAMES or FIELD_VALUES. `mapping(rec, f)` returns the new name or value; `cond(rec, f)` filters which fields change."""
    def walk(rec, node, path):
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                p = f"{path}/{k}"
                if isinstance(v, (dict, list)):
                    out[k if operate_on != "FIELD_NAMES" else _name(rec, k, v, p)] = walk(rec, v, p)
                elif operate_on == "FIELD_NAMES":
                    out[_name(rec, k, v, p)] = v
                else:
                    f = {"name": k, "value": v, "path": p}
                    out[k] = mapping(rec, f) if cond is None or fx_truthy(cond(rec, f)) else v
            return out
        if isinstance(node, list):
            return [walk(rec, x, f"{path}[{i}]") for i, x in enumerate(node)]
        return node

    def _name(rec, k, v, p):
        f = {"name": k, "value": v, "path": p}
        return mapping(rec, f) if cond is None or fx_truthy(cond(rec, f)) else k

    def one(r: Record):
        r.value = walk(r, r.value, "")
        return r
    holder: dict = {}
    each = _each(holder, run, one)
    st = Stage(inst, lambda recs: {outputs[0]: each(recs)}, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)
    holder["st"] = st
    run.add(st)


def null_target(run: Run, inst: str, *, inputs, on_error="TO_ERROR", pre=(), req=()):
    run.add(Stage(inst, lambda recs: {}, inputs=inputs, on_error=on_error, pre=pre, req=req))


def pipeline_finisher(run: Run, inst: str, *, inputs, on_error="TO_ERROR", pre=(), req=()):
    """Pipeline Finisher: in a batch run the pipeline ends when the origins are exhausted, so receiving the record changes nothing here."""
    run.add(Stage(inst, lambda recs: {}, inputs=inputs, on_error=on_error, pre=pre, req=req))


def stub(run: Run, inst: str, why: str, *, inputs, outputs=(), events=(), is_origin=False, pre=()):
    """A stage that was not translated. It keeps its place in the graph, and the run fails before reading anything, naming the reason."""
    run.stubs.append((inst, why))
    run.add(Stage(inst, (lambda recs: {}), gen=(lambda: iter(())) if is_origin else None, inputs=inputs, outputs=outputs, events=events, pre=pre))


# ---- JDBC ------------------------------------------------------------------------------------------------------------------------------------
_JDBC = {"mysql": "mysql+pymysql", "mariadb": "mysql+pymysql", "postgresql": "postgresql+psycopg2", "redshift": "redshift+psycopg2"}


_CONNS: dict = {}


try:
    import dagster as _dg
except ImportError:                                      # the converter itself runs without Dagster; generated projects always have it
    _dg = None

if _dg is not None:
    class SqlConnection(_dg.ConfigurableResource):
        """One database connection shared by every stage and pipeline that uses it (a Dagster resource, set once in defs/resources.py).

        url_env_var names an environment variable holding a full SQLAlchemy URL. Unset (or empty), each stage builds the URL from the pipeline's
        JDBC connection string, user and password parameters, as StreamSets does. SDC_SQLALCHEMY_URL_<STAGE> still overrides a single stage."""
        url_env_var: str = ""
        jdbc_url: str = ""

        def override(self) -> str:
            return os.environ.get(self.url_env_var, "") if self.url_env_var else ""


if _dg is not None:
    class S3Connection(_dg.ConfigurableResource):
        """One set of S3 credentials shared by every S3 origin (and its sensor) that uses them. Each *_env_var names an environment variable; set,
        it replaces the pipeline's own key, secret or endpoint for every stage on this connection. Unset, stages use the pipeline's parameters."""
        access_key_env_var: str = ""
        secret_key_env_var: str = ""
        endpoint_url_env_var: str = ""
        region_name: str = ""

        def apply(self, key: str, secret: str, region: str, endpoint: str):
            k = os.environ.get(self.access_key_env_var, "") if self.access_key_env_var else ""
            s = os.environ.get(self.secret_key_env_var, "") if self.secret_key_env_var else ""
            e = os.environ.get(self.endpoint_url_env_var, "") if self.endpoint_url_env_var else ""
            return (k or key, s if k else secret, self.region_name or region, e or endpoint)


class Probe(Run):
    """A Run for a sensor: the generated origin call registers its stage, `new()` lists what arrived after the stored offset without reading it."""
    def __init__(self, context, name: str, C: dict, offsets: dict | None = None, conns: dict | None = None):
        super().__init__(context, name, C, offsets, conns=conns)
        self.probe = True

    def new(self) -> list:
        for st in self.stages:
            if st.gen is not None:
                for _ in st.gen():
                    break
        return sorted(set(map(str, self.pending)))


def materialize_metadata(run: "Run", stats: dict) -> dict:
    """Materialization metadata: records written (dagster/row_count), a per-stage table, the destination column schema, duration, offsets."""
    import time
    import dagster as dg
    written = sum(run.counts["records_in"].get(i, 0) for i in run.dests)
    disc = stats.get("discarded_records") or {}
    stages = sorted(set(stats["records_in"]) | set(stats["records_out"]) | set(stats["error_records"]) | set(disc))
    rows = "\n".join(f"| {s} | {stats['records_in'].get(s, 0)} | {stats['records_out'].get(s, 0)} | {stats['error_records'].get(s, 0)} | {disc.get(s, 0)} |" for s in stages)
    md = {"stats": dg.MetadataValue.json(stats), "sdc_offsets": dg.MetadataValue.json(run.offsets_out),
          "stages": dg.MetadataValue.md("| Stage | Records in | Records out | Error records | Discarded |\n|---|---|---|---|---|\n" + rows),
          "error_records": sum(stats["error_records"].values()), "duration_seconds": round(time.time() - run.started, 3)}
    if run.dests:
        md["dagster/row_count"] = written
    if run.columns:
        md["dagster/column_schema"] = dg.TableSchema(columns=[dg.TableColumn(k, t) for k, t in run.columns.items()])
    return md


def records_check(run: "Run", check_name: str = "records_written"):
    """Warns when a run of a pipeline that reads its whole source each time wrote nothing."""
    import dagster as dg
    n = sum(run.counts["records_in"].get(i, 0) for i in run.dests)
    return dg.AssetCheckResult(check_name=check_name, passed=bool(n) or run.dry, severity=dg.AssetCheckSeverity.WARN, metadata={"records_written": n})


def error_check(stats: dict, check_name: str = "no_error_records"):
    """An asset check result for the run's error records (StreamSets' error lane): warns with the per-stage counts."""
    import dagster as dg
    errs = {k: v for k, v in (stats.get("error_records") or {}).items() if v}
    return dg.AssetCheckResult(check_name=check_name, passed=not errs, severity=dg.AssetCheckSeverity.WARN,
                               metadata={"error_records": sum(errs.values()), "by_stage": dg.MetadataValue.json(errs)})


def report_destinations(run: "Run", dests: dict, meta: dict | None = None) -> list:
    """Materializations for the destinations the pipeline wrote (stage instance -> asset key), so their lineage assets show when they last changed."""
    import dagster as dg
    if run.dry:
        return []
    out = []
    for inst, key in dests.items():
        n = run.counts["records_in"].get(inst, 0)
        if n:
            out.append(dg.AssetMaterialization(asset_key=dg.AssetKey(list(key)), metadata={"records": n, "dagster/row_count": n, "stage": inst, "pipeline": run.name,
                                                                                          **((meta or {}).get(inst) or {})}))
    return out


def sa_url(inst: str, jdbc_url: str, user: str = "", password: str = "") -> str:
    env = os.environ.get(f"SDC_SQLALCHEMY_URL_{re.sub(r'[^A-Za-z0-9]', '_', inst).upper()}")
    if env:
        return env
    conn = _CONNS.get(inst)
    if conn is not None and conn.override():
        return conn.override()
    m = re.match(r"^jdbc:([a-z0-9]+)://(.*)$", jdbc_url or "")
    if not m or m.group(1) not in _JDBC:
        raise SdcCaveat(f"SDC-CAVEAT: {inst}: cannot derive a SQLAlchemy URL from {jdbc_url!r}; set SDC_SQLALCHEMY_URL_{re.sub(r'[^A-Za-z0-9]', '_', inst).upper()}")
    auth = f"{user}:{password}@" if user else ""
    return f"{_JDBC[m.group(1)]}://{auth}{m.group(2)}"


def sql_resource(url: str, no_parameters: bool = False):
    """The registry's SQLUrlResource (resources/sql_url_resource) for a SQLAlchemy URL: every JDBC, Delta Lake and Snowflake stage connects through it.
    no_parameters (dagster-community-components 0.10.227, templates PR #144): `execute()` sends a statement with no parameters to the driver as written, so a
    literal `%` (LIKE 'a%') is not read as a placeholder by a pyformat driver (pymysql, psycopg2), as StreamSets sends the SQL."""
    from dagster_community_components.resources.sql_url_resource.component import SQLUrlResource
    return SQLUrlResource(connection_url=url, no_parameters=no_parameters)


def _engine(url: str):
    """An engine from the registry resource (`get_engine()`), for the stages that build statements with SQLAlchemy Core (JDBC Producer, Multitable, Delta Lake).
    Statements written in the pipeline (JDBC Query executor, JDBC Lookup) go through `sql_resource(url, no_parameters=True).execute()` instead."""
    return sql_resource(url).get_engine()


def jdbc_target(run: Run, inst: str, url_fn, table_fn, op: str, *, inputs, on_error="TO_ERROR", pre=(), req=(), key_columns=()):
    """JDBC Producer, default operation INSERT (UPDATE/DELETE need key columns and are translated by the converter only when given)."""
    import sqlalchemy as sa

    def go(recs):
        by_table: dict = {}
        for r in recs:
            by_table.setdefault(table_fn(r), []).append(r)
        for table, batch in by_table.items():
            rows = [r.value for r in batch]
            if run.dry:
                run.log(f"[dry run] {inst}: would {op} {len(rows)} row(s) into {table}")
                continue
            eng = _engine(url_fn())
            try:
                tbl = sa.Table(table, sa.MetaData(), autoload_with=eng)
            except sa.exc.NoSuchTableError:
                for r in batch:                            # a record for a table that does not exist is a record error, not a failed run
                    run._err(st, r, f"NoSuchTableError: table {table!r} does not exist")
                continue
            with eng.begin() as conn:
                if op == "INSERT":
                    conn.execute(tbl.insert(), [{k: v for k, v in row.items() if k in tbl.c} for row in rows])
                else:
                    raise SdcCaveat(f"SDC-CAVEAT: {inst}: operation {op} is not translated")
        return {}
    st = Stage(inst, go, inputs=inputs, on_error=on_error, pre=pre, req=req)
    run.add(st)


def jdbc_query_executor(run: Run, inst: str, url_fn, queries, *, inputs, on_error="TO_ERROR", pre=(), req=()):
    """JDBC Query executor: runs each query (an EL string evaluated per record) once per record, through the registry resource's `execute()` with
    no_parameters (the SQL reaches the driver as written, committed per statement)."""
    res: list = []

    def go(recs):
        for r in recs:
            for q in queries:
                sql = q(r)
                if run.dry:
                    run.log(f"[dry run] {inst}: would run: {sql}")
                    continue
                if not res:
                    res.append(sql_resource(url_fn(), no_parameters=True))
                res[0].execute(sql)
        return {}
    run.add(Stage(inst, go, inputs=inputs, on_error=on_error, pre=pre, req=req))


def jdbc_multitable_origin(run: Run, inst: str, url_fn, patterns: list[str], batch: int, *, outputs, events=()):
    """JDBC Multitable Consumer, non-incremental: every table matching a pattern is read in full. Each record carries `jdbc.tables`."""
    import sqlalchemy as sa

    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would read tables matching {patterns}")
            return
        eng = _engine(url_fn())
        insp = sa.inspect(eng)
        names = insp.get_table_names()
        for t in names:
            if not any(re.fullmatch(re.escape(p).replace("%", ".*").replace("_", "."), t) if False else _like(p, t) for p in patterns):
                continue
            with eng.connect() as conn:
                res = conn.execution_options(stream_results=True).execute(sa.text(f"SELECT * FROM {t}"))
                cols = list(res.keys())
                while True:
                    rows = res.fetchmany(batch)
                    if not rows:
                        break
                    yield {outputs[0]: [Record(dict(zip(cols, row)), {"jdbc.tables": t}) for row in rows]}
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def _like(pattern: str, name: str) -> bool:
    return re.fullmatch("".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in pattern), name, re.I) is not None


def s3_client(inst: str, key: str = "", secret: str = "", region: str = "", endpoint: str = "", path_style: bool = False):
    conn = _CONNS.get(inst)
    if conn is not None and hasattr(conn, "apply"):     # an S3Connection resource (defs/resources.py) overrides credentials, region and endpoint
        key, secret, region, endpoint = conn.apply(key, secret, region, endpoint)
    return _s3_client(inst, key, secret, region, endpoint, path_style)


def _s3_client(inst: str, key: str = "", secret: str = "", region: str = "", endpoint: str = "", path_style: bool = False):
    """A boto3 S3 client from the registry's aws_s3_resource (resources/aws_s3_resource, a dagster-aws S3Resource). A custom endpoint (MinIO, Ceph, ...) or
    the stage's path-style setting uses `addressing_style: path`, which needs dagster-community-components 0.10.227. The resource takes credentials only
    from environment variables, so a key given in the pipeline is handed over in this process's environment (SDC_S3_KEY_<STAGE>, never written to disk)."""
    from dagster_community_components.resources.aws_s3_resource.component import S3ResourceComponent
    kw: dict = {"resource_key": "s3"}
    if key:
        env = re.sub(r"[^A-Za-z0-9]", "_", inst).upper()
        os.environ[f"SDC_S3_KEY_{env}"], os.environ[f"SDC_S3_SECRET_{env}"] = key, secret or ""
        kw.update(aws_access_key_id_env_var=f"SDC_S3_KEY_{env}", aws_secret_access_key_env_var=f"SDC_S3_SECRET_{env}")
    if region:
        kw["region_name"] = region
    if endpoint:
        kw["endpoint_url"] = endpoint
    if endpoint or path_style:
        kw["addressing_style"] = "path"
    res = S3ResourceComponent(**kw).build_defs(None).resources["s3"]
    import dagster as dg
    with dg.build_resources({"s3": res}) as built:          # resolves the EnvVar credentials; dagster-aws's S3Resource builds to the boto3 client itself
        client = built.s3
    return client.get_client() if hasattr(client, "get_client") else client


def _s3_mark(m: str) -> tuple[str, str]:
    """An S3 offset is `<LastModified>|<key>`; an older offset (LastModified alone) still means "after every object of that time"."""
    if not m:
        return ("", "")
    stamp, sep, key = m.partition("|")
    return (stamp, key) if sep else (stamp, "\uffff")


def s3_origin(run: Run, inst: str, bucket_fn, prefix_fn, pattern: str, fmt: str, *, csv: dict | None = None, header: bool, delimiter: str, outputs, events, batch: int = 1000,
              key_fn=None, secret_fn=None, region: str = "", endpoint_fn=None, path_style: bool = False):
    """Amazon S3 origin for DELIMITED (CSV) and JSON: lists `<bucket>/<prefix>` matching `pattern`, emits batches, and a finished-file event per object.
    The client comes from the registry's aws_s3_resource (`s3_client`)."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would read s3://{bucket_fn()}{prefix_fn()} matching {pattern}")
            return
        import io
        key = key_fn() if key_fn else ""
        ep = os.environ.get("SDC_S3_ENDPOINT") or (endpoint_fn() if endpoint_fn else "")
        client = s3_client(inst, key or "", (secret_fn() if (key and secret_fn) else ""), region, ep or "", path_style)
        bucket, prefix = bucket_fn(), prefix_fn().strip("/")
        found = []
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            for o in page.get("Contents") or []:
                k = o["Key"]
                if prefix and k != prefix and not k.startswith(prefix + "/"):          # a prefix names a folder, as the stage reads it
                    continue
                if k.endswith("/") or not fnmatch.fnmatch(k.rsplit("/", 1)[-1], pattern):
                    continue
                found.append((str(o.get("LastModified", "")), k, o))
        mark = _s3_mark(run.offsets_in.get(inst, ""))
        new = sorted((x for x in found if (x[0], x[1]) > mark), key=lambda x: (x[0], x[1]))     # (LastModified, key): objects sharing a timestamp are not skipped
        if run.probe:
            run.pending += [k for _, k, _ in new]
            return
        for stamp, key_name, o in new:
            run.offsets_out[inst] = max(run.offsets_out.get(inst, ""), f"{stamp}|{key_name}", key=lambda m: _s3_mark(m))
            n = 0
            obj = client.get_object(Bucket=bucket, Key=key_name)
            lm = o.get("LastModified")
            meta = {"Name": key_name, "ETag": str(o.get("ETag") or "").strip('"'), "Content-Length": str(o.get("Size", "")),
                    "Content-Type": str(obj.get("ContentType") or "binary/octet-stream")}
            if lm is not None and hasattr(lm, "strftime"):
                meta["Last-Modified"] = lm.strftime("%a %b %d %H:%M:%S GMT %Y")        # java.util.Date.toString, as Data Collector reports it
            if events:
                yield {events[0]: [Record({"filepath": key_name}, {"sdc.event.type": "new-file"}, "new-file")]}
            fh = io.StringIO(obj["Body"].read().decode("utf-8"), newline="")
            rows = _parse(fh, fmt, header, delimiter, bad=_count_error(run, inst), **(csv or {}))
            buf = []
            for row in rows:
                buf.append(Record(row, dict(meta)))
                n += 1
                if len(buf) >= batch:
                    yield {outputs[0]: buf}
                    buf = []
            if buf:
                yield {outputs[0]: buf}
            if events:
                yield {events[0]: [Record({"filepath": key_name, "error-count": 0, "record-count": n}, {"sdc.event.type": "finished-file"}, "finished-file")]}
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


_APACHE = (r'(?P<clientip>\S+) (?P<ident>\S+) (?P<auth>\S+) \[(?P<timestamp>[^\]]+)\] "(?:(?P<verb>\w+) (?P<request>\S+)(?: HTTP/(?P<httpversion>[0-9.]+))?'
           r'|(?P<rawrequest>[^"]*))" (?P<response>\d+) (?:(?P<bytes>\d+)|-)')
_LOG_PATTERNS = {
    "COMMONAPACHELOG": re.compile("^" + _APACHE + "$"),
    "COMBINEDAPACHELOG": re.compile("^" + _APACHE + r' (?P<referrer>"[^"]*"|\S+) (?P<agent>"[^"]*"|\S+)$'),
}


def parse_log(line: str, mode: str):
    """mode: COMMONAPACHELOG or COMBINEDAPACHELOG (grok), or COMMON_LOG_FORMAT / COMBINED_LOG_FORMAT, which Data Collector 6.4.1 parses into the same field names
    (clientip, ident, auth, timestamp, verb, request, httpversion, rawrequest, response, bytes; combined adds referrer and agent). A group that did not match is null.
    Unparsable lines raise."""
    mode = {"COMMON_LOG_FORMAT": "COMMONAPACHELOG", "COMBINED_LOG_FORMAT": "COMBINEDAPACHELOG"}.get(mode, mode)
    m = _LOG_PATTERNS[mode].match(line.rstrip("\r\n"))   # a log written on Windows ends its lines with CRLF
    if not m:
        raise ValueError(f"line does not match {mode}: {line[:80]!r}")
    return dict(m.groupdict())


def _count_error(run: Run, inst: str):
    """An origin's record that could not be read: counted as an error record, reading goes on."""
    def bad(why: str) -> None:
        run.counts["errors"][inst] = run.counts["errors"].get(inst, 0) + 1
        run.log(f"{inst}: {why}")
    return bad


def _parse(fh, fmt: str, header: bool, delimiter: str, log_mode: str = "", quote: str = '"', *, bad=None, extra: bool = False, limit: int = 1024, null: str | None = None,
           skip_header: bool = False, skip_lines: int = 0):
    """Records of a text file. DELIMITED, as Data Collector reads it: every value is text and an empty one is "", a row shorter than the header leaves its last fields
    missing, a longer one is an error record (extra: its values become _extra_01, _extra_02, ...), and so is a record of more than `limit` characters (Max Record
    Length; 0 is no limit). Without a header the fields are named 0, 1, 2; a blank name in the header becomes
    empty-<position>. skip_lines: lines left out before the header (Lines to Skip). null: the text that means null (Parse NULLs). bad(reason) is called for an error record."""
    import csv
    if fmt == "LOG":
        for line in fh:
            if line.strip():
                yield parse_log(line, log_mode)
        return
    if fmt == "DELIMITED":
        size = [0]

        def lines():
            for i, line in enumerate(fh):
                if i >= skip_lines:
                    size[0] += len(line)
                    yield line
        cols, first = None, True
        for row in csv.reader(lines(), delimiter=delimiter, quotechar=quote):
            length, size[0] = size[0], 0
            if not row:
                continue
            if first and (header or skip_header):
                first, cols = False, [c or f"empty-{j}" for j, c in enumerate(row)] if header else None
                continue
            first = False
            why = ""
            if limit and length > limit:
                why = f"a record of {length} characters is longer than the Max Record Length ({limit})"
            elif cols is not None and len(row) > len(cols) and not extra:
                why = f"a row has {len(row)} values and the header {len(cols)}"
            if why:
                if bad is None:
                    raise ValueError(why)
                bad(why)
                continue
            if null is not None:
                row = [None if v == null else v for v in row]
            if cols is None:
                yield {str(j): v for j, v in enumerate(row)}
            else:
                yield {**dict(zip(cols, row)), **{f"_extra_{j:02d}": v for j, v in enumerate(row[len(cols):], 1)}}
    elif fmt == "JSON":
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)
    else:
        raise SdcCaveat(f"SDC-CAVEAT: data format {fmt} is not translated")


# ---- more processors ------------------------------------------------------------------------------------------------------------------------
def _stage(run, inst, fn, *, inputs, outputs, on_error, pre, req=(), events=()):
    st = Stage(inst, fn, inputs=inputs, outputs=outputs, events=events, on_error=on_error, pre=pre, req=req)
    run.add(st)
    return st


def _map_records(run, inst, one, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    holder: dict = {}
    each = _each(holder, run, one)
    holder["st"] = _stage(run, inst, lambda recs: {outputs[0]: each(recs)}, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


_NUMBER = re.compile(r"-?(?:[0-9][0-9,]*(?:\.[0-9]*)?|\.[0-9]+)(?:E-?[0-9]+)?")
_WHOLE = {"BYTE": 8, "SHORT": 16, "INTEGER": 32, "LONG": 64}


def _leading_number(text: str):
    """Java's NumberFormat.parse (English): the number the trimmed text starts with. `12abc` is 12, `1,234` is 1234, `1e3` is 1, `1E3` is 1000; `abc` and `+5` are errors."""
    import decimal
    m = _NUMBER.match(text.strip(_JAVA_SPACE))
    if not m:
        raise ValueError(f"unparseable number: {text!r}")
    return decimal.Decimal(m.group(0).replace(",", ""))


def _to_type(v, t: str, fmt: str | None = None):
    """One value converted to a Data Collector field type (Field Type Converter)."""
    import decimal
    if v is None:
        return None
    if t == "STRING":
        return v if isinstance(v, str) else fx.extract_string_from_date(v, fmt) if fmt and isinstance(v, (_dt.datetime, _dt.date)) else java_text(v)
    if t == "BOOLEAN":
        return v.strip(_JAVA_SPACE).lower() == "true" if isinstance(v, str) else bool(v)          # text: only `true`, in any case
    if t in ("DATE", "DATETIME"):
        return parse_date(v, fmt)
    if isinstance(v, _dt.datetime):
        v = fx.date_time_to_ms(v)
    x = _leading_number(v) if isinstance(v, str) else int(v) if isinstance(v, bool) else v
    if t == "DECIMAL":
        return x if isinstance(x, decimal.Decimal) else decimal.Decimal(java_text(x))
    if t in ("FLOAT", "DOUBLE"):
        return Float32(x) if t == "FLOAT" else float(x)
    bits = _WHOLE[t]                                     # the fraction is cut; a whole number too large for the type wraps, as in Java
    return (int(x) + 2 ** (bits - 1)) % 2 ** bits - 2 ** (bits - 1)


def field_type_converter(run: Run, inst: str, rules, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Type Converter by field: rules = [([paths], TARGET_TYPE[, java date pattern[, empty]])]; `/*` means every top-level field. A missing field is left
    out and null stays null. DECIMAL keeps full precision; DATE and DATETIME parse with the Java pattern and give a datetime; FLOAT is 32-bit. empty: what an empty
    text becomes when the target is a number or a date: ERROR (default), NULL, DELETE (the field) or IGNORE."""
    def one(r: Record):
        for rule in rules:
            paths, t, fmt, empty = (*rule, *(None, None, "ERROR")[len(rule) - 1:])
            for p in paths:
                for q in (list(r.value) and [f"/{k}" for k in r.value]) if p == "/*" else [p]:
                    cur = get_path(r.value, q, _MISSING)
                    if cur is _MISSING:
                        continue
                    if cur == "" and empty != "ERROR" and t not in ("STRING", "BOOLEAN"):
                        if empty == "DELETE":
                            del_path(r.value, q)
                        elif empty == "NULL":
                            set_path(r.value, q, None)
                        continue
                    set_path(r.value, q, _to_type(cur, t, fmt))
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def field_renamer(run: Run, inst: str, mapping, missing: str, existing: str, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Renamer for literal paths. missing: TO_ERROR | CONTINUE (source absent). existing: TO_ERROR | REPLACE (target present)."""
    def one(r: Record):
        for src, dst in mapping:
            v = get_path(r.value, src, _MISSING)
            if v is _MISSING:
                if missing == "TO_ERROR":
                    raise KeyError(f"field {src} does not exist")
                continue
            if get_path(r.value, dst, _MISSING) is not _MISSING and existing == "TO_ERROR":
                raise KeyError(f"field {dst} already exists")
            del_path(r.value, src)
            set_path(r.value, dst, v)
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def field_order(run: Run, inst: str, fields: list[str], missing: str, extra: str, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    def one(r: Record):
        out = {}
        for f in fields:
            v = get_path(r.value, f, _MISSING)
            if v is _MISSING:
                if missing == "TO_ERROR":
                    raise KeyError(f"field {f} is missing")
                v = None
            set_path(out, f, v)
        if extra == "TO_ERROR" and set(r.value) - set(out):
            raise KeyError(f"extra fields {sorted(set(r.value) - set(out))}")
        r.value = out
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def splitter(run: Run, inst: str, path: str, sep: str, targets: list[str], too_many: str, keep_original: bool, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Splitter: separator is a regular expression; too_many TO_LAST_FIELD keeps the remainder in the last field, TO_LIST makes a `list` field."""
    def one(r: Record):
        v = get_path(r.value, path, _MISSING)
        if v is _MISSING or v is None:
            raise KeyError(f"field {path} is missing")
        parts = re.split(sep, str(v), maxsplit=len(targets) - 1 if too_many == "TO_LAST_FIELD" else 0)
        if len(parts) < len(targets):
            raise ValueError(f"field {path} has {len(parts)} part(s), fewer than the {len(targets)} split fields")      # as Data Collector 3.18.1 does
        for i, t in enumerate(targets):
            set_path(r.value, t, parts[i])
        if not keep_original:
            del_path(r.value, path)
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def json_parser(run: Run, inst: str, src: str, dst: str, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Data Parser for a JSON string field (first value only)."""
    def one(r: Record):
        v = get_path(r.value, src, _MISSING)
        if v is _MISSING:
            raise KeyError(f"field {src} is missing")
        set_path(r.value, dst, json.loads(v) if isinstance(v, (str, bytes)) else v)
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def field_merger(run: Run, inst: str, mappings, overwrite: bool, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Merger (checked against Data Collector 6.4.1): both fields must be maps or both lists, else a record error. The source field is moved. A missing target takes the
    source; lists append the source's items after the target's; maps merge, and a clashing key is a record error unless overwrite is on."""
    def one(r: Record):
        for src, dst in mappings:
            s = get_path(r.value, src, _MISSING)
            if s is _MISSING:
                raise KeyError(f"field {src} does not exist")
            if not isinstance(s, (dict, list)):
                raise TypeError("Field merger only supports LIST and MAP types")
            d = get_path(r.value, dst, _MISSING)
            del_path(r.value, src)
            if d is _MISSING:
                set_path(r.value, dst, s)
            elif type(d) is not type(s):
                raise TypeError(f"Cannot merge field of type {type(s).__name__} with field of type {type(d).__name__}")
            elif isinstance(s, list):
                d.extend(s)
            else:
                if not overwrite and any(k in d for k in s):
                    raise KeyError(f"Fields '{dst}' cannot be overwritten")
                d.update(s)
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def _xml_map(el):
    """An element as Data Collector's XML Parser shapes it (checked against 6.4.1): attributes as `attr|name`, text as `value`, children grouped by tag into lists of such maps."""
    out: dict = {}
    for k, v in el.attrib.items():
        out["attr|" + k.rsplit("}", 1)[-1]] = v
    kids = list(el)
    if (el.text or "").strip() and not kids:
        out["value"] = el.text.strip()
    for k in kids:
        out.setdefault(k.tag.rsplit("}", 1)[-1], []).append(_xml_map(k))
    return out


def xml_parser(run: Run, inst: str, src: str, dst: str, element: str | None, multiple: str, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """XML Parser: parses the XML string at `src` into `dst`. Without a delimiter element the document's content becomes one map; with one, FIRST_ONLY keeps the first match,
    ALL_AS_LIST a list, SPLIT_INTO_MULTIPLE_RECORDS one record per match. Attributes are fields (`attr|name`), not field attributes."""
    import xml.etree.ElementTree as ET
    holder: dict = {}

    def one(r: Record):
        text = get_path(r.value, src, _MISSING)
        if text is _MISSING or text is None:
            raise KeyError(f"field {src} is missing")
        root = ET.fromstring(text if isinstance(text, (str, bytes)) else str(text))
        if not element:
            set_path(r.value, dst, _xml_map(root))
            return r
        found = [_xml_map(e) for e in root.findall(element)]
        if not found:
            raise ValueError(f"no <{element}> element in the document")
        if multiple == "ALL_AS_LIST":
            set_path(r.value, dst, found)
            return r
        if multiple == "FIRST_ONLY":
            set_path(r.value, dst, found[0])
            return r
        outs = []
        for f in found:
            n = r.copy()
            set_path(n.value, dst, f)
            outs.append(n)
        return outs
    each = _each(holder, run, one)
    holder["st"] = _stage(run, inst, lambda recs: {outputs[0]: each(recs)}, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def field_replacer(run: Run, inst: str, rules, missing: str, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Replacer (6.x, checked against Data Collector 6.4.1): rules = [([paths], set_to_null, replacement_fn)]. The replacement is an expression evaluated per record (a plain
    string is a literal) and its typed result replaces the field. A field that does not exist: ADD_FIELD creates it, CONTINUE skips it, TO_ERROR is a record error."""
    def one(r: Record):
        for paths, null, fn in rules:
            for p in paths:
                if get_path(r.value, p, _MISSING) is _MISSING:
                    if missing == "TO_ERROR":
                        raise KeyError(f"Rule {p} did not match any fields")
                    if missing == "CONTINUE" or null:
                        continue
                set_path(r.value, p, None if null else fn(r))
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


# ---- hand-written replacements for stages (scripts, retired Hadoop, custom origins) -----------------------------------------------------------
class _Lanes:
    def __init__(self, lanes):
        self.lanes, self.out = list(lanes), {}

    def write(self, record, lane=None, *_):
        if lane is None:
            lane = self.lanes[0] if self.lanes else None
        elif isinstance(lane, int):
            lane = self.lanes[lane]
        if lane is None:
            raise RuntimeError("this stage has no output lane")
        self.out.setdefault(lane, []).append(record)


class Sdc:
    """What a script sees: `sdc.records`, `sdc.output.write(record, lane)`, `sdc.error.write(record, msg)`, `sdc.state`, `sdc.log`."""

    def __init__(self, run: Run, lanes, state: dict):
        import logging
        self.records, self.output, self.state, self.log = [], _Lanes(lanes), state, logging.getLogger("sdc")
        self.errors: list = []
        self.error = type("E", (), {"write": lambda _s, rec, msg="": self.errors.append((rec, msg))})()

    @staticmethod
    def create_record(value=None, attributes=None, event=None) -> Record:
        return Record(value or {}, dict(attributes or {}), event)


def override(run: Run, inst: str, fn, *, inputs, outputs=(), events=(), on_error="TO_ERROR", pre=(), req=()):
    """A person-written replacement for a processor, destination or executor: `fn(records, sdc)`; write records with `sdc.output.write`."""
    state: dict = {}
    holder: dict = {}

    def go(recs):
        sdc = Sdc(run, [*outputs, *events], state)
        sdc.records = recs
        fn(recs, sdc)
        for rec, msg in sdc.errors:
            run._err(holder["st"], rec, msg or "script error")
        return sdc.output.out
    holder["st"] = _stage(run, inst, go, inputs=inputs, outputs=outputs, events=events, on_error=on_error, pre=pre, req=req)


def override_origin(run: Run, inst: str, produce, *, outputs, events=()):
    """A person-written origin: `produce(sdc)` yields lists of records (or {lane: records})."""
    state: dict = {}

    def gen():
        sdc = Sdc(run, [*outputs, *events], state)
        sdc.offsets = run.offsets_in.get(inst)
        for batch in produce(sdc):
            yield batch if isinstance(batch, dict) else {outputs[0]: list(batch)}
        run.offsets_out[inst] = state.get("offset", run.offsets_out.get(inst))
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def _py2_division(source: str, name: str):
    """Jython is Python 2.7, where `/` on two integers is integer (floor) division. Compile the script with `/` and `/=` replaced by a helper that behaves that way
    (true division when either operand is a float), the one Python 2 behaviour that silently changes numbers. Other Python 2 differences still fail loudly."""
    import ast

    class T(ast.NodeTransformer):
        def visit_BinOp(self, node):
            self.generic_visit(node)
            if isinstance(node.op, ast.Div):
                return ast.copy_location(ast.Call(func=ast.Name(id="__py2div__", ctx=ast.Load()), args=[node.left, node.right], keywords=[]), node)
            return node

        def visit_AugAssign(self, node):
            self.generic_visit(node)
            if isinstance(node.op, ast.Div):
                load = ast.copy_location(ast.Name(id=getattr(node.target, "id", "_"), ctx=ast.Load()), node) if isinstance(node.target, ast.Name) else None
                if load is not None:
                    call = ast.Call(func=ast.Name(id="__py2div__", ctx=ast.Load()), args=[load, node.value], keywords=[])
                    return ast.copy_location(ast.Assign(targets=[node.target], value=call), node)
            return node
    tree = T().visit(ast.parse(source, name))
    ast.fix_missing_locations(tree)
    return tree


def __py2div__(a, b):
    return a // b if isinstance(a, int) and isinstance(b, int) and not isinstance(a, bool) else a / b


def jython_processor(run: Run, inst: str, script: str, init: str, destroy: str, mode: str, *, user_params: dict | None = None, inputs, outputs, events=(), on_error="TO_ERROR", pre=(), req=()):
    """Jython Evaluator, run unchanged under CPython with the documented scripting objects: sdc.records, sdc.output.write(record[, lane]),
    sdc.error.write(record, msg), sdc.state, sdc.log, and the globals `records`, `output`, `error`, `log`, `state` (and `record` in RECORD mode).
    Python 2 syntax and Java imports fail with the interpreter's own error."""
    state: dict = {}
    holder: dict = {}
    code = compile(_py2_division(script, f"<{inst} script>"), f"<{inst} script>", "exec")

    def namespace(sdc):
        sdc.userParams = dict(user_params or {})
        return {"sdc": sdc, "records": sdc.records, "output": sdc.output, "error": sdc.error, "log": sdc.log, "state": state, "__py2div__": __py2div__}
    if init.strip():
        exec(compile(init, f"<{inst} init>", "exec"), namespace(Sdc(run, [*outputs, *events], state)))
    run.closers.append(lambda: destroy.strip() and exec(compile(destroy, f"<{inst} destroy>", "exec"), namespace(Sdc(run, [*outputs, *events], state))))

    def go(recs):
        sdc = Sdc(run, [*outputs, *events], state)
        sdc.records = recs
        if mode == "RECORD":
            for r in recs:
                ns = namespace(sdc)
                ns["record"] = r
                try:
                    exec(code, ns)
                except Exception as e:                   # noqa: BLE001 - RECORD mode: only this record goes to error
                    sdc.errors.append((r, f"{type(e).__name__}: {e}"))
        else:
            exec(code, namespace(sdc))                   # BATCH mode: an exception the script does not catch stops the pipeline
        for rec, msg in sdc.errors:
            run._err(holder["st"], rec, msg or "script error")
        return sdc.output.out
    holder["st"] = _stage(run, inst, go, inputs=inputs, outputs=outputs, events=events, on_error=on_error, pre=pre, req=req)


def local_lookup(run: Run, inst: str, table: dict, lookups, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Local Lookup: lookups = [(key_fn, output_path)]; the static table maps keys to values. A key with no entry leaves the output field unset."""
    def one(r: Record):
        for key_fn, path in lookups:
            k = java_text(key_fn(r))
            if k in table:                               # a key with no entry leaves the field unset (checked against Data Collector 6.4.1)
                set_path(r.value, path, table[k])
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


# ---- HTTP -------------------------------------------------------------------------------------------------------------------------------------
def _http(run: Run, inst: str, method: str, url: str, *, body=None, headers=None, auth=None):
    import requests
    resp = requests.request(method, url, data=body, headers=headers or {}, auth=auth, timeout=60)
    if resp.status_code >= 400:
        raise RuntimeError(f"{method} {url.split('?')[0]} returned HTTP {resp.status_code}: {resp.text[:200]}")
    return resp


def http_processor(run: Run, inst: str, url_fn, method: str, body_fn, headers_fn, auth_fn, out_field: str, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """HTTP Client processor (JSON response, no pagination): the response body is parsed and written to `out_field`."""
    def one(r: Record):
        if run.dry:
            run.log(f"[dry run] {inst}: would {method} {str(url_fn(r)).split('?')[0]}")
            set_path(r.value, out_field, None)
            return r
        resp = _http(run, inst, method, url_fn(r), body=body_fn(r) if body_fn else None, headers=headers_fn(r), auth=auth_fn())
        set_path(r.value, out_field, resp.json() if resp.content else None)
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def http_target(run: Run, inst: str, url_fn, method: str, headers_fn, auth_fn, json_mode: str, per_batch: bool, *, inputs, on_error="TO_ERROR", pre=(), req=()):
    """HTTP Client destination, JSON body: one request per batch (ARRAY_OBJECTS: a JSON array; otherwise one object per line) or one per record."""
    holder: dict = {}

    def send(recs, body):
        if run.dry:
            run.log(f"[dry run] {inst}: would {method} {str(url_fn(recs[0])).split('?')[0]} ({len(recs)} record(s))")
            return
        _http(run, inst, method, url_fn(recs[0]), body=body, headers={"Content-Type": "application/json", **headers_fn(recs[0])}, auth=auth_fn())

    def go(recs):
        try:
            if per_batch:
                vals = [r.value for r in recs]
                send(recs, _dumps(vals if json_mode == "ARRAY_OBJECTS" else None) if json_mode == "ARRAY_OBJECTS"
                     else "\n".join(_dumps(v) for v in vals))
            else:
                for r in recs:
                    send([r], _dumps(r.value))
        except Exception as e:                                # noqa: BLE001 - a failed send sends its records to the error policy
            for r in recs:
                run._err(holder["st"], r, f"{type(e).__name__}: {e}")
        return {}
    holder["st"] = _stage(run, inst, go, inputs=inputs, outputs=(), on_error=on_error, pre=pre, req=req)


# ---- JavaScript evaluator (QuickJS) -----------------------------------------------------------------------------------------------------------
_JS_PRELUDE = """
(function () {
  function def(o, n, f) { if (!(n in o)) Object.defineProperty(o, n, {value: f, enumerable: false, writable: true, configurable: true}); }
  def(Array.prototype, 'add', function (a, b) { if (arguments.length === 2) { this.splice(a, 0, b); return; } this.push(a); return true; });
  def(Array.prototype, 'size', function () { return this.length; });
  def(Array.prototype, 'get', function (i) { return this[i]; });
  def(Array.prototype, 'isEmpty', function () { return this.length === 0; });
  def(Array.prototype, 'contains', function (x) { return this.indexOf(x) >= 0; });
  def(Object.prototype, 'put', function (k, v) { var o = this[k]; this[k] = v; return o === undefined ? null : o; });
  def(Object.prototype, 'containsKey', function (k) { return Object.prototype.hasOwnProperty.call(this, k); });
  def(Object.prototype, 'keySet', function () { return Object.keys(this); });
})();
var __out = [], __err = [];
var output = {write: function (r) { __out.push(r); }};
var error = {write: function (r, m) { __err.push([r, String(m)]); }};
var log = {info: function () {}, warn: function () {}, error: function () {}, debug: function () {}, trace: function () {}};
var __ev = [];
var sdc = {log: log, createEvent: function (t, v) { return {value: null, attributes: {}, sourceId: 'event', eventType: t}; }, toEvent: function (e) { __ev.push(e); }};
var sdcFunctions = {createRecord: function (id) { return {value: null, attributes: {}, sourceId: id}; }, createMap: function () { return {}; }};
"""


def js_processor(run: Run, inst: str, script: str, init: str, *, user_params: dict | None = None, inputs, outputs, events=(), on_error="TO_ERROR", pre=(), req=()):
    """JavaScript Evaluator, BATCH mode, run in QuickJS with `records`, `output.write`, `error.write`, `state`, `log` and `sdcFunctions.createRecord`.
    Records cross as JSON (dates and decimals become strings). Nashorn/Java objects (`Java.type`, `new java.*`) do not exist and fail at run time."""
    state: dict = {}
    holder: dict = {}
    counter = [0]

    def run_js(src: str, recs: list) -> dict:
        import quickjs
        payload = [{"value": r.value, "attributes": r.attrs, "sourceId": f"{inst}:{counter[0] + i}"} for i, r in enumerate(recs)]
        counter[0] += len(recs)
        ctx = quickjs.Context()
        ctx.eval("var state = JSON.parse(%s); var records = JSON.parse(%s);" % (json.dumps(json.dumps(state, default=str)), json.dumps(json.dumps(payload, default=str))) + _JS_PRELUDE
                 + "sdc.userParams = JSON.parse(%s);" % json.dumps(json.dumps(user_params or {})))
        ctx.eval(src)
        return json.loads(ctx.eval("JSON.stringify({out: __out, err: __err, ev: __ev, state: state})"))
    started = [False]

    def go(recs):
        if not started[0]:
            started[0] = True
            if init.strip():
                state.update(run_js(init, [])["state"])
        res = run_js(script, recs)
        state.clear()
        state.update(res["state"])
        out = []
        for item in res["out"]:
            if not isinstance(item.get("value"), dict):
                run._err(holder["st"], Record({}), "script wrote a record whose value is not a map")
                continue
            out.append(Record(item["value"], {k: ("" if v is None else str(v)) for k, v in (item.get("attributes") or {}).items()}))
        for item, msg in res["err"]:
            run._err(holder["st"], Record(item.get("value") or {}, {}), msg)
        lanes = {outputs[0]: out} if outputs else {}
        if events and res.get("ev"):
            lanes[events[0]] = [Record(e.get("value") or {}, {}, e.get("eventType")) for e in res["ev"] if isinstance(e.get("value") or {}, dict)]
        return lanes
    holder["st"] = _stage(run, inst, go, inputs=inputs, outputs=outputs, events=events, on_error=on_error, pre=pre, req=req)


def script_native(run: Run, inst: str, module, *, user_params: dict | None = None, inputs, outputs, events=(), on_error="TO_ERROR", pre=(), req=()):
    """A JavaScript Evaluator script that was transpiled to Python (`module.init`, `module.run`, with JavaScript semantics from `jsrt`). Same scripting objects and
    the same JSON boundary as `js_processor` (values are normalised through JSON on the way in and out), so the two behave alike; no JavaScript engine is needed."""
    from . import jsrt
    state: dict = {}
    holder: dict = {}
    counter = [0]
    started = [False]

    class _Log:
        def __getattr__(self, name):
            return lambda *a, **k: UNDEF_RETURN

    UNDEF_RETURN = jsrt.UNDEF

    class _Out:
        def __init__(self):
            self.items: list = []

        def write(self, rec, *_a):
            self.items.append(rec)
            return jsrt.UNDEF

    class _Err:
        def __init__(self):
            self.items: list = []

        def write(self, rec, msg=""):
            self.items.append((rec, jsrt.tostr(msg)))
            return jsrt.UNDEF

    class _Sdc:
        def __init__(self, log):
            self.log, self.events, self.userParams = log, [], dict(user_params or {})

        def createEvent(self, kind, version=1):
            return jsrt.JSRecord(None, {}, "event", jsrt.tostr(kind))

        def toEvent(self, e):
            self.events.append(e)
            return jsrt.UNDEF

    class _Fns:
        createRecord = staticmethod(lambda rid="": jsrt.JSRecord(None, {}, jsrt.tostr(rid)))
        createMap = staticmethod(lambda *_a: {})

    def jin(v):
        return json.loads(json.dumps(v, default=str))

    def go(recs):
        log = _Log()
        sdc = _Sdc(log)
        if not started[0]:
            started[0] = True
            module.init(state, log, sdc, _Fns)
        jr = [jsrt.JSRecord(jin(r.value), {k: v for k, v in jin(r.attrs).items()}, f"{inst}:{counter[0] + i}") for i, r in enumerate(recs)]
        counter[0] += len(recs)
        out, err = _Out(), _Err()
        module.run(jr, out, err, state, log, sdc, _Fns)
        norm = jsrt.normalize(dict(state))
        state.clear()
        state.update(norm)
        good = []
        for rec in out.items:
            v = jsrt.normalize(rec.value)
            if not isinstance(v, dict):
                run._err(holder["st"], Record({}), "script wrote a record whose value is not a map")
                continue
            good.append(Record(v, {k: ("" if x is None else str(x)) for k, x in (jsrt.normalize(rec.attributes) or {}).items()}))
        for rec, msg in err.items:
            run._err(holder["st"], Record(jsrt.normalize(rec.value) if isinstance(rec.value, dict) else {}, {}), msg)
        lanes = {outputs[0]: good} if outputs else {}
        if events and sdc.events:
            lanes[events[0]] = [Record(jsrt.normalize(e.value) if isinstance(e.value, dict) else {}, {}, e.eventType) for e in sdc.events]
        return lanes
    holder["st"] = _stage(run, inst, go, inputs=inputs, outputs=outputs, events=events, on_error=on_error, pre=pre, req=req)


# ---- Jython origin ---------------------------------------------------------------------------------------------------------------------------
class _Offsets(dict):
    containsKey = dict.__contains__
    put = dict.__setitem__


class _Batch:
    def __init__(self, sdc):
        self.sdc, self.recs = sdc, []

    def add(self, rec):
        self.recs.append(rec)

    def process(self, entity, offset):
        self.sdc.batches.append(self.recs)
        self.sdc.offsets[entity] = offset
        self.sdc.stopped = True          # one run is one poll iteration: the script's `while not sdc.isStopped()` loop ends after the first batch
        self.recs = []


class _OriginSdc:
    def __init__(self, params: dict, offsets: dict):
        import logging
        self.userParams, self.lastOffsets, self.offsets = params, _Offsets(offsets), dict(offsets)
        self.batches: list = []
        self.stopped = False
        self.log = logging.getLogger("sdc")

    createRecord = staticmethod(lambda rid: Record({}, {}))
    createBatch = lambda self: _Batch(self)          # noqa: E731
    isStopped = lambda self: self.stopped            # noqa: E731
    importLock = importUnlock = staticmethod(lambda: None)


def jython_origin(run: Run, inst: str, script: str, params: dict, *, outputs, events=()):
    """Jython Scripting origin run under CPython with `sdc.userParams`, `sdc.lastOffsets`, `sdc.createBatch/createRecord`, `batch.add`, `batch.process`
    and `sdc.isStopped`. StreamSets runs the script until the pipeline stops; here it stops after its first processed batch (one poll per run)."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would run the origin script once")
            return
        sdc = _OriginSdc(params, run.offsets_in.get(inst) or {})
        exec(compile(script, f"<{inst} script>", "exec"), {"sdc": sdc})
        run.offsets_out[inst] = sdc.offsets
        for b in sdc.batches:
            yield {outputs[0]: b}
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def file_tail_origin(run: Run, inst: str, paths: list[str], fmt: str, log_mode: str, batch: int, *, outputs, events=()):
    """File Tail as one batch: reads each file from the stored byte offset to the end (a file shorter than its offset restarts at 0).
    Records carry `offset`, `filename`, `file` and `mtime`. Rolled files are not followed."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would read new lines of {paths}")
            return
        offs = dict(run.offsets_in.get(inst) or {})
        for p in paths:
            if not os.path.exists(p):
                continue
            start = offs.get(p, 0)
            if os.path.getsize(p) < start:
                start = 0
            buf = []
            with open(p, "rb") as fh:
                fh.seek(start)
                pos = start
                for raw in iter(fh.readline, b""):
                    here, pos = pos, pos + len(raw)
                    if not raw.endswith(b"\n"):                 # a partial last line is read on the next run
                        pos = here
                        break
                    line = raw.decode("utf-8", "replace")
                    attrs = {"offset": str(here), "filename": os.path.basename(p), "file": p, "mtime": str(int(os.path.getmtime(p) * 1000))}
                    try:
                        value = next(iter(_parse([line], fmt, False, ",", log_mode)))
                    except ValueError:
                        value = None
                    if value is None:
                        run.counts["errors"][inst] = run.counts["errors"].get(inst, 0) + 1
                        continue
                    buf.append(Record(value, attrs))
                    if len(buf) >= batch:
                        yield {outputs[0]: buf}
                        buf = []
            if buf:
                yield {outputs[0]: buf}
            offs[p] = pos
        run.offsets_out[inst] = offs
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def raw_data_origin(run: Run, inst: str, text: str, fmt: str, *, header: bool = True, delimiter: str = ",", csv: dict | None = None, outputs, events=()):
    """Dev Raw Data Source: emits the configured text once (JSON objects, or delimited rows)."""
    def gen():
        import io
        if fmt == "JSON":
            dec, i, out = json.JSONDecoder(), 0, []
            while i < len(text):
                if text[i].isspace():
                    i += 1
                    continue
                obj, i = dec.raw_decode(text, i)
                out.append(Record(obj if isinstance(obj, dict) else {"value": obj}))
        else:
            out = [Record(row) for row in _parse(io.StringIO(text, newline=""), fmt, header, delimiter, bad=_count_error(run, inst), **(csv or {}))]
        yield {outputs[0]: out}
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def geolocation(run: Run, inst: str, db_file: str, conversions, missing: str, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Geo-IP lookup in a MaxMind GeoIP2 City database (`.mmdb`). conversions = [(TARGET, input path, output path)]; TARGET is one of LATITUDE,
    LONGITUDE, COUNTRY_NAME, COUNTRY_ISO_CODE, CITY_NAME, POSTAL_CODE. An address with no entry is a record error. Set SDC_GEOIP_DB to override the path."""
    reader: list = []
    get = {"LATITUDE": lambda d: d["location"]["latitude"], "LONGITUDE": lambda d: d["location"]["longitude"],
           "COUNTRY_NAME": lambda d: d["country"]["names"]["en"], "COUNTRY_ISO_CODE": lambda d: d["country"]["iso_code"],
           "CITY_NAME": lambda d: d["city"]["names"]["en"], "POSTAL_CODE": lambda d: d["postal"]["code"]}

    def one(r: Record):
        if not reader:
            import maxminddb
            reader.append(maxminddb.open_database(os.environ.get("SDC_GEOIP_DB", db_file)))
        cache = {}
        for target, src, dst in conversions:
            addr = get_path(r.value, src)
            if addr not in cache:
                cache[addr] = reader[0].get(str(addr))
            rec = cache[addr]
            if rec is None:
                raise KeyError(f"no geolocation entry for {addr}")
            try:
                set_path(r.value, dst, get[target](rec))
            except KeyError:
                raise KeyError(f"{target} is not in the database entry for {addr}")
        return r
    run.closers.append(lambda: reader and reader[0].close())
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def field_mask(run: Run, inst: str, rules, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Masker: rules = [([paths], MASK_TYPE, regex, groups_to_show[, custom mask])]. Mask character is `x`. FIXED_LENGTH gives ten x's; VARIABLE_LENGTH one x
    per character; REGEX keeps the listed groups and masks the rest (a value that does not match is left as it is); CUSTOM: `#` shows the character, any other
    character is the mask."""
    def mask(v, kind, regex, show, custom=""):
        v = str(v)
        if kind == "CUSTOM":
            return "".join(v[i] if custom[i] == "#" else custom[i] for i in range(min(len(v), len(custom))))
        if kind == "VARIABLE_LENGTH":
            return "x" * len(v)
        if kind == "FIXED_LENGTH":
            return "x" * 10
        m = re.fullmatch(regex, v)
        if not m:
            return v                                       # a value that does not match is left as it is (Data Collector 3.18.1)
        out = ""
        for i in range(1, (m.re.groups or 0) + 1):
            g = m.group(i) or ""
            out += g if i in show else "x" * len(g)
        return out

    def one(r: Record):
        for rule in rules:
            paths, kind, regex, show = rule[:4]
            custom = rule[4] if len(rule) > 4 else ""
            for p in paths:
                v = get_path(r.value, p, _MISSING)
                if v is not _MISSING and v is not None:
                    set_path(r.value, p, mask(v, kind, regex, show, custom))
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


# ---- Kafka (confluent-kafka) ------------------------------------------------------------------------------------------------------------------
def kafka_origin(run: Run, inst: str, brokers: str, group: str, topics: list[str], reset: str, batch: int, wait_ms: int, *, outputs, events=()):
    """Kafka consumer as a micro-batch: reads from the group's committed offsets until a poll returns nothing, then stops. Offsets are committed only
    after the whole run succeeds. Values must be JSON. Records carry `topic`, `partition`, `offset`."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would consume {topics} as group {group}")
            return
        import confluent_kafka as ck
        c = ck.Consumer({"bootstrap.servers": brokers, "group.id": group, "auto.offset.reset": reset.lower(), "enable.auto.commit": False})
        c.subscribe(topics)
        run.on_success.append(lambda: c.commit(asynchronous=False))
        run.closers.append(c.close)
        while True:
            msgs = c.consume(num_messages=batch, timeout=wait_ms / 1000)
            good = [m for m in msgs if m.error() is None]
            if not good:
                break
            recs = []
            for m in good:
                try:
                    v = json.loads(m.value())
                except ValueError:
                    run.counts["errors"][inst] = run.counts["errors"].get(inst, 0) + 1
                    continue
                recs.append(Record(v if isinstance(v, dict) else {"value": v},
                                   {"topic": m.topic(), "partition": str(m.partition()), "offset": str(m.offset())}))
            if recs:
                yield {outputs[0]: recs}
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def frame_sink(run: Run, inst: str, *, inputs, cols=None, only=False, on_error="TO_ERROR", pre=(), req=()):
    """Stands in for a destination that a registry component now runs: the records that reach it become the asset's DataFrame (`frame(run)`).
    cols: {column: fn(record)} added to each row, for what the component reads per row but the record keeps outside its fields: the sdc.operation.type header
    (CDC sinks' operation_column) or an evaluated index template (elasticsearch_asset's index_column). only: the row holds just `cols` (a destination with explicit field mappings)."""
    rows: list = run.__dict__.setdefault("frame_rows", [])

    def go(recs):
        for r in recs:
            row = {**({} if only else r.value), **{k: fn(r) for k, fn in (cols or {}).items()}}
            rows.append({k: float(v) if isinstance(v, Float32) else v for k, v in row.items()})
        return {}
    run.add(Stage(inst, go, inputs=inputs, on_error=on_error, pre=pre, req=req))


def frame_origin(run: Run, inst: str, df, *, outputs, drop=(), batch: int = 1000):
    """Stands in for an origin that a registry reader component now runs (an upstream asset): each row of its DataFrame becomes a record, in batches.
    `drop` names reader-added columns that are not part of the record. A null cell becomes None (not NaN)."""
    def gen():
        if run.dry or df is None:
            run.log(f"[dry run] {inst}: would read the rows of the upstream reader asset")
            return
        d = df.drop(columns=[c for c in drop if c in df.columns])
        if not len(d):
            return
        rows = d.astype(object).where(d.notna(), None).to_dict("records")
        for r in rows:                              # an ObjectId the reader left in a field (it converts only _id) is a string, as the record graph gives it
            for k, v in r.items():
                if type(v).__name__ == "ObjectId":
                    r[k] = str(v)
        for i in range(0, len(rows), batch):
            yield {outputs[0]: [Record(dict(r)) for r in rows[i:i + batch]]}
    run.add(Stage(inst, gen=gen, outputs=outputs))


_CDC_OP = {"insert": 1, "delete": 2, "update": 3}


def cdc_frame_origin(run: Run, inst: str, df, *, outputs, batch: int = 1000, meta_prefix: str = ""):
    """MySQL Binary Log origin on the registry's cdc_events_to_dataframe asset: each change (a row of image columns, `_cdc_op` and the table, schema, log_file
    and log_pos metadata columns) becomes a record shaped like the stage's: /Type, /Table, /Database, /BinLogFilename, /BinLogPosition, and /Data (insert,
    update) or /OldData (delete), with the attribute sdc.operation.type 1 / 2 / 3. Rows of several tables share one frame: a column that is null in every row
    of a table is taken as not belonging to that table and left out of its records. `meta_prefix` is the asset's metadata_prefix (`_sdc_` gives
    `_sdc_table`, ...), so a source column named `table` stays in the image."""
    tcol, scol, fcol, pcol = (meta_prefix + n for n in ("table", "schema", "log_file", "log_pos"))
    meta = {"_cdc_op", tcol, scol, fcol, pcol}

    def gen():
        if run.dry or df is None:
            run.log(f"[dry run] {inst}: would read the changes the CDC monitor sensor handed this run")
            return
        if not len(df):
            return
        d = df.astype(object).where(df.notna(), None)
        cols = [c for c in d.columns if c not in meta]
        own = {}
        if tcol in d.columns:
            for t, part in d.groupby(d[tcol].astype(str), sort=False):
                own[t] = [c for c in cols if part[c].notna().any()]
        recs = []
        for row in d.to_dict("records"):
            op = str(row.get("_cdc_op") or "").lower()
            table = str(row.get(tcol) or "")
            if "." in table and row.get(scol):
                table = table.split(".", 1)[1]               # schema-qualified when the monitor tracks several databases
            image = {c: row[c] for c in own.get(str(row.get(tcol)), cols)}
            value = {"Type": op.upper(), "Table": table, "Database": row.get(scol), "BinLogFilename": row.get(fcol), "BinLogPosition": row.get(pcol),
                     ("OldData" if op == "delete" else "Data"): image}
            recs.append(Record(value, {"sdc.operation.type": str(_CDC_OP.get(op, 1))}))
        for i in range(0, len(recs), batch):
            yield {outputs[0]: recs[i:i + batch]}
    run.add(Stage(inst, gen=gen, outputs=outputs))


def frame(run: Run, typed: bool = False):
    """The DataFrame for `frame_sink`. A key a record lacks becomes null (not NaN), so a component writing JSON never emits `NaN`.
    typed: a column with no nulls gets its inferred dtype back (int64, float64, bool, datetime64), for a sink that creates a table from the dtypes
    (dataframe_to_databricks); a column with a null stays object, so its nulls stay None."""
    import pandas as pd
    df = pd.DataFrame(run.__dict__.get("frame_rows", []))
    if not len(df):
        return df
    df = df.astype(object).where(df.notna(), None)
    if typed:
        for c in df.columns:
            if df[c].notna().all():
                df[c] = df[c].infer_objects()
    return df


def kafka_target(run: Run, inst: str, brokers: str, topic_fn, *, inputs, on_error="TO_ERROR", pre=(), req=()):
    """Kafka producer: one JSON message per record to `topic_fn(record)`; flushed at the end of each batch."""
    prod: list = []

    def go(recs):
        if run.dry:
            run.log(f"[dry run] {inst}: would produce {len(recs)} message(s)")
            return {}
        if not prod:
            import confluent_kafka as ck
            prod.append(ck.Producer({"bootstrap.servers": brokers}))
        for r in recs:
            prod[0].produce(topic_fn(r), _dumps(r.value).encode())
        prod[0].flush()
        return {}
    run.add(Stage(inst, go, inputs=inputs, on_error=on_error, pre=pre, req=req))


# ---- encryption, decryption and hashing ---------------------------------------------------------------------------------------------------------
def _crypto_client():
    """AWS Encryption SDK client. Data Collector writes (and expects) the older non-committing algorithm suites, so reading and writing StreamSets-compatible ciphertext needs
    FORBID_ENCRYPT_ALLOW_DECRYPT; the SDK's default policy refuses to decrypt them. This weakens the SDK's default key-commitment guarantee on purpose, for compatibility only."""
    import aws_encryption_sdk
    from aws_encryption_sdk.identifiers import CommitmentPolicy
    return aws_encryption_sdk.EncryptionSDKClient(commitment_policy=CommitmentPolicy.FORBID_ENCRYPT_ALLOW_DECRYPT)


def _crypto_provider(kms_key_arn: str | None, raw_key_b64: str | None, key_id: str):
    """Master key provider: AWS KMS (needs credentials and network), or a user-supplied Base64 AES key (16, 24 or 32 bytes) under the provider id Data Collector uses for its
    'User Supplied Key' option, `JceMasterKeyProvider`, with the stage's Key ID (verified against Data Collector 6.4.1)."""
    if kms_key_arn:
        from aws_encryption_sdk import StrictAwsKmsMasterKeyProvider
        return StrictAwsKmsMasterKeyProvider(key_ids=[kms_key_arn])
    if not raw_key_b64:
        raise SdcCaveat("SDC-CAVEAT: encryption needs a KMS key ARN or a Base64 key (SDC_SECRET_* or an environment variable)")
    import base64
    from aws_encryption_sdk.identifiers import EncryptionKeyType, WrappingAlgorithm
    from aws_encryption_sdk.internal.crypto.wrapping_keys import WrappingKey
    from aws_encryption_sdk.key_providers.raw import RawMasterKeyProvider
    key = base64.b64decode(raw_key_b64)
    alg = {16: WrappingAlgorithm.AES_128_GCM_IV12_TAG16_NO_PADDING, 24: WrappingAlgorithm.AES_192_GCM_IV12_TAG16_NO_PADDING,
           32: WrappingAlgorithm.AES_256_GCM_IV12_TAG16_NO_PADDING}.get(len(key))
    if alg is None:
        raise SdcCaveat(f"SDC-CAVEAT: a user-supplied key must be 16, 24 or 32 bytes, got {len(key)}")

    class _Provider(RawMasterKeyProvider):
        provider_id = "JceMasterKeyProvider"

        def _get_raw_key(self, key_id_):
            return WrappingKey(wrapping_algorithm=alg, wrapping_key=key, wrapping_key_type=EncryptionKeyType.SYMMETRIC)
    p = _Provider()
    p.add_master_key(key_id or "")
    return p


def encrypt_value(value, *, kms_key_arn: str | None = None, raw_key_b64: str | None = None, key_id: str = "", context: dict | None = None) -> bytes:
    """Encrypt one field value the way Data Collector's Encrypt and Decrypt Fields stage does (verified against 6.4.1, both directions): an AWS Encryption SDK message
    whose plaintext is the value's text in UTF-8 (`42`, `2.5`, `true`) and whose encryption context carries `SDC_FIELD_TYPE` (STRING, INTEGER, LONG, DOUBLE, BOOLEAN, DECIMAL,
    BYTE_ARRAY) plus your own entries. Data Collector can decrypt this, and this can decrypt Data Collector's. Date and time types are not supported (not yet verified)."""
    import decimal
    if isinstance(value, bool):
        kind, plain = "BOOLEAN", b"true" if value else b"false"
    elif isinstance(value, int):
        kind, plain = ("INTEGER" if -2**31 <= value < 2**31 else "LONG"), str(value).encode()
    elif isinstance(value, float):
        kind, plain = "DOUBLE", repr(value).encode()
    elif isinstance(value, decimal.Decimal):
        kind, plain = "DECIMAL", str(value).encode()
    elif isinstance(value, str):
        kind, plain = "STRING", value.encode()
    elif isinstance(value, (bytes, bytearray)):
        kind, plain = "BYTE_ARRAY", bytes(value)
    else:
        raise TypeError(f"cannot encrypt a value of type {type(value).__name__} (dates and times are not supported yet)")
    blob, _ = _crypto_client().encrypt(source=plain, key_provider=_crypto_provider(kms_key_arn, raw_key_b64, key_id),
                                       encryption_context={"SDC_FIELD_TYPE": kind, **{str(k): str(v) for k, v in (context or {}).items()}})
    return blob


def decrypt_value(blob: bytes, *, kms_key_arn: str | None = None, raw_key_b64: str | None = None, key_id: str = "", context: dict | None = None):
    """Inverse of encrypt_value; reads Data Collector's ciphertext. The type comes from `SDC_FIELD_TYPE` in the encryption context. The same key is required, and
    any `context` entries you pass must match the ciphertext's."""
    import decimal
    plain, header = _crypto_client().decrypt(source=blob, key_provider=_crypto_provider(kms_key_arn, raw_key_b64, key_id))
    for k, want in (context or {}).items():
        if header.encryption_context.get(str(k)) != str(want):
            raise ValueError(f"encryption context mismatch for {k!r}")
    kind = header.encryption_context.get("SDC_FIELD_TYPE", "STRING")
    text = plain.decode() if kind != "BYTE_ARRAY" else b""
    conv = {"STRING": lambda: text, "INTEGER": lambda: int(text), "LONG": lambda: int(text), "SHORT": lambda: int(text), "BYTE": lambda: int(text), "DOUBLE": lambda: float(text),
            "FLOAT": lambda: float(text), "BOOLEAN": lambda: text == "true", "DECIMAL": lambda: decimal.Decimal(text), "BYTE_ARRAY": lambda: plain}
    if kind not in conv:
        raise ValueError(f"field type {kind} is not supported yet")
    return conv[kind]()


def crypto_fields(run: Run, inst: str, mode: str, fields: list[str], *, kms_key_arn_fn=None, key_fn=None, key_id: str = "", context: dict | None = None,
                  inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Encrypt or decrypt the listed fields in place (mode ENCRYPT | DECRYPT). Encrypted fields hold bytes. Use from a hand-written override or a
    translated stage; keys are read when the first record arrives."""
    def kw():
        return {"kms_key_arn": kms_key_arn_fn() if kms_key_arn_fn else None, "raw_key_b64": key_fn() if key_fn else None, "key_id": key_id, "context": context}

    def one(r: Record):
        for f in fields:
            v = get_path(r.value, f, _MISSING)
            if v is _MISSING or v is None:
                continue
            set_path(r.value, f, encrypt_value(v, **kw()) if mode == "ENCRYPT" else decrypt_value(v, **kw()))
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


_HASHES = {"MD5": "md5", "SHA1": "sha1", "SHA256": "sha256", "SHA512": "sha512"}


def field_hasher(run: Run, inst: str, rules, *, targets=(), inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Hasher. rules = [([paths], HASH_TYPE)] hash in place; targets = [([paths], HASH_TYPE, target_field, header_attribute)] hash the listed fields together into a field or
    header attribute. The hash is the lower-case hex of the algorithm over the value's native bytes (integers little-endian, strings UTF-8). Maps and lists are hashed element by element."""
    import hashlib

    import struct

    def raw(v) -> bytes:
        """Data Collector hashes a field's native bytes: integers as 4 (or, past 32 bits, 8) little-endian bytes, doubles as 8, strings as UTF-8 (checked against 3.18.1)."""
        if isinstance(v, bool):
            return bytes([1 if v else 0])
        if isinstance(v, int):
            return struct.pack("<i", v) if -2**31 <= v < 2**31 else struct.pack("<q", v)
        if isinstance(v, float):
            return struct.pack("<d", v)
        if isinstance(v, (bytes, bytearray)):
            return bytes(v)
        return str(v).encode()

    def h(t, v):
        return hashlib.new(_HASHES[t], raw(v)).hexdigest()

    def walk(t, v):
        if isinstance(v, dict):
            return {k: walk(t, x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(t, x) for x in v]
        return None if v is None else h(t, v)

    def one(r: Record):
        for paths, t in rules:
            for p in paths:
                v = get_path(r.value, p, _MISSING)
                if v is not _MISSING:
                    set_path(r.value, p, walk(t, v))
        for paths, t, field, header in targets:
            joined = b"".join(raw(get_path(r.value, p, "")) for p in paths)
            hx = hashlib.new(_HASHES[t], joined).hexdigest()
            if field:
                set_path(r.value, field, hx)
            if header:
                r.attrs[header] = hx
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


# ---- Elasticsearch, MongoDB, HTTP origin (connections come from the registry's resources) --------------------------------------------------
def es_origin(run: Run, inst: str, hosts: str, index: str, query: str, offset_field: str, initial_offset: str, batch: int, *, outputs, events=()):
    """Elasticsearch origin as a micro-batch. `${OFFSET}` in the query body is replaced by the stored offset (raw text, as StreamSets does); the query repeats
    until it returns no hits, and the last hit's `offset_field` is stored. Connection: the registry's ElasticsearchResource
    (credentials from SDC_SECRET_<STAGE>_API_KEY, or _USERNAME and _PASSWORD)."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would query index {index}")
            return
        from dagster_community_components.resources.elasticsearch_resource.component import ElasticsearchResource
        client = ElasticsearchResource(hosts=hosts, api_key=stage_secret(inst, "API_KEY"), username=stage_secret(inst, "USERNAME"),
                                       password=stage_secret(inst, "PASSWORD")).get_client()
        offset = str(run.offsets_in.get(inst, initial_offset))
        while True:
            body = json.loads(query.replace("${OFFSET}", offset))
            hits = client.search(index=index, body=body, size=batch)["hits"]["hits"]
            if not hits:
                break
            yield {outputs[0]: [Record(dict(h["_source"])) for h in hits]}
            if not offset_field or "${OFFSET}" not in query:
                break
            offset = str(get_path(hits[-1]["_source"], "/" + offset_field.strip("/")))
            run.offsets_out[inst] = offset
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def es_target(run: Run, inst: str, hosts_fn, index_fn, *, inputs, on_error="TO_ERROR", pre=(), req=()):
    """Elasticsearch destination: bulk-indexes each record into `index_fn(record)`. The stage speaks the transport protocol (port 9300); this uses
    the HTTP API, so the hosts come from `SDC_ES_URL` (or the stage's URIs) and must point at the HTTP port."""
    def go(recs):
        if run.dry:
            run.log(f"[dry run] {inst}: would index {len(recs)} record(s)")
            return {}
        from dagster_community_components.resources.elasticsearch_resource.component import ElasticsearchResource
        from elasticsearch.helpers import bulk
        client = ElasticsearchResource(hosts=os.environ.get("SDC_ES_URL") or hosts_fn(), api_key=stage_secret(inst, "API_KEY"), username=stage_secret(inst, "USERNAME"),
                                       password=stage_secret(inst, "PASSWORD")).get_client()
        bulk(client, ({"_index": index_fn(r), "_source": r.value} for r in recs))
        return {}
    run.add(Stage(inst, go, inputs=inputs, on_error=on_error, pre=pre, req=req))


def mongo_origin(run: Run, inst: str, conn_fn, database: str, collection: str, offset_field: str, offset_type: str, initial_offset: str, batch: int, *, outputs, events=()):
    """MongoDB origin as a micro-batch: documents with `offset_field` greater than the stored offset, in order, until none are left. OBJECTID offsets start
    from an ObjectId built from the initial offset date; DATE and STRING offsets are compared as such. Connection: the registry's MongoDBResource."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would read {database}.{collection}")
            return
        from dagster_community_components.resources.mongodb_resource.component import MongoDBResource
        client = MongoDBResource(connection_string=conn_fn(), database=database).get_client()
        coll = client[database][collection]
        import bson

        def start():
            stored = run.offsets_in.get(inst)
            if stored is not None:
                return bson.ObjectId(stored) if offset_type == "OBJECTID" else (_dt.datetime.fromisoformat(stored) if offset_type == "DATE" else stored)
            if offset_type == "OBJECTID":
                return bson.ObjectId.from_datetime(_dt.datetime.strptime(initial_offset, "%Y-%m-%d %H:%M:%S"))
            return _dt.datetime.strptime(initial_offset, "%Y-%m-%d %H:%M:%S") if offset_type == "DATE" else initial_offset
        cur = start()
        while True:
            docs = list(coll.find({offset_field: {"$gt": cur}}).sort(offset_field, 1).limit(batch))
            if not docs:
                break
            cur = docs[-1][offset_field]
            run.offsets_out[inst] = cur.isoformat() if isinstance(cur, _dt.datetime) else str(cur)
            yield {outputs[0]: [Record({k: (str(v) if isinstance(v, bson.ObjectId) else v) for k, v in d.items()}) for d in docs]}
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def http_origin(run: Run, inst: str, url_fn, method: str, auth_fn, fmt: str, header: bool, delimiter: str, *, csv: dict | None = None, outputs, events=()):
    """HTTP Client origin in polling mode, as one request per run; the response body is parsed as DELIMITED or JSON."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would {method} {str(url_fn()).split('?')[0]}")
            return
        import io
        resp = _http(run, inst, method, url_fn(), auth=auth_fn())
        rows = list(_parse(io.StringIO(resp.text, newline=""), fmt, header, delimiter, bad=_count_error(run, inst), **(csv or {}))) if fmt != "JSON" else (
            resp.json() if isinstance(resp.json(), list) else [resp.json()])
        yield {outputs[0]: [Record(x if isinstance(x, dict) else {"value": x}) for x in rows]}
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


# ---- more processors --------------------------------------------------------------------------------------------------------------------------
def base64_field(run: Run, inst: str, mode: str, src, dst: str, url_safe: bool, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Base64 Field Encoder/Decoder: byte array in, byte array out; a string field is a record error (as in Data Collector). `src` is one path (with `dst`) or, in the
    Data Collector 6.x schema, a list of (origin path, result path) pairs."""
    import base64
    pairs = list(src) if isinstance(src, (list, tuple)) else [(src, dst)]

    def one(r: Record):
        for s, d in pairs:
            v = get_path(r.value, s, _MISSING)
            if v is _MISSING or v is None:
                raise KeyError(f"field {s} is missing")
            if isinstance(v, str):
                raise TypeError(f"field {s} is a string: Base64 works on byte array fields only")      # Data Collector sends such a record to error
            enc, dec = (base64.urlsafe_b64encode, base64.urlsafe_b64decode) if url_safe else (base64.b64encode, base64.b64decode)
            set_path(r.value, d, enc(bytes(v)) if mode == "ENCODE" else dec(bytes(v)))
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def replace_if_null(run: Run, inst: str, rules, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Replacer (Value Replacer), replace-if-null: rules = [([paths], new value)]. The new value is set as written (a string)."""
    def one(r: Record):
        for paths, new in rules:
            for p in paths:
                if get_path(r.value, p, _MISSING) is None:
                    set_path(r.value, p, new)
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def list_pivot(run: Run, inst: str, list_path: str, copy_fields: bool, new_path: str | None, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Field Pivoter: one record per element of the list at `list_path`; the element goes to `new_path` (or replaces the list), other fields copied if asked."""
    holder: dict = {}
    each = _each(holder, run, lambda r: _pivot(r, list_path, copy_fields, new_path))
    holder["st"] = _stage(run, inst, lambda recs: {outputs[0]: each(recs)}, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def _pivot(r: Record, list_path, copy_fields, new_path):
    lst = get_path(r.value, list_path, _MISSING)
    if not isinstance(lst, list):
        raise TypeError(f"field {list_path} is not a list")
    out = []
    for item in lst:
        n = r.copy() if copy_fields else Record({}, dict(r.attrs))
        if copy_fields and not new_path:
            del_path(n.value, list_path)           # Data Collector removes the list field and adds the element at the end of the record
            set_path(n.value, list_path, item)
        else:
            set_path(n.value, new_path or list_path, item)
        out.append(n)
    return out


def dedup(run: Run, inst: str, window: int, compare: list[str] | None, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Record Deduplicator: the first record with a given content (all fields, or the compared fields) goes to the first output; repeats within the last
    `window` records go to the second output (dropped if there is none). The window lives for one run: nothing is remembered across runs."""
    seen: dict = {}

    def go(recs):
        uniq, dup = [], []
        for r in recs:
            key = json.dumps(r.value if compare is None else [get_path(r.value, f) for f in compare], sort_keys=True, default=str)
            if key in seen:
                dup.append(r)
            else:
                seen[key] = True
                uniq.append(r)
                if len(seen) > window:
                    seen.pop(next(iter(seen)))
        out = {outputs[0]: uniq}
        if len(outputs) > 1:
            out[outputs[1]] = dup
        return out
    _stage(run, inst, go, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def log_parser(run: Run, inst: str, src: str, dst: str, log_mode: str, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """Log Parser: parses the string at `src` as Apache Common/Combined Log Format (or the two grok patterns) into a map at `dst` (`/` merges into the record)."""
    def one(r: Record):
        v = get_path(r.value, src, _MISSING)
        if v is _MISSING or v is None:
            raise KeyError(f"field {src} is missing")
        parsed = parse_log(str(v), log_mode)
        if dst in ("/", ""):
            r.value.clear()                  # parsing into the root replaces the record's fields (the original text is gone), as Data Collector does
            r.value.update(parsed)
        else:
            set_path(r.value, dst, parsed)
        return r
    _map_records(run, inst, one, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def jdbc_lookup(run: Run, inst: str, url_fn, query_fn, mappings, multiple: str, missing: str, *, defaults: dict | None = None, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """JDBC Lookup: runs `query_fn(record)` (EL substituted into the SQL text, as StreamSets does) and writes columns to fields. mappings = [(column, field)];
    a column without one goes to a field of the same name, over a field that is already there. defaults = {column: value}: written when no row is found, instead of `missing`. multiple: FIRST_ONLY | SPLIT_INTO_MULTIPLE_RECORDS | ALL_AS_LIST. missing: PASS_RECORD_ON | SEND_TO_ERROR."""
    holder: dict = {}
    res: list = []

    def lookup(r: Record):
        if run.dry:
            run.log(f"[dry run] {inst}: would run the lookup query")
            return [r]
        if not res:
            res.append(sql_resource(url_fn(), no_parameters=True))
        rows = [dict(x) for x in (res[0].execute(query_fn(r)) or [])]          # the SQL as written (no_parameters), as StreamSets sends it
        if not rows and defaults:
            rows = [dict(defaults)]
        if not rows:
            if missing == "SEND_TO_ERROR":
                raise LookupError("no rows returned by the lookup query")
            return [r]
        named = dict(mappings)
        cols = [(c, named.get(c, "/" + c)) for c in rows[0]]
        if multiple == "FIRST_ONLY":
            rows = rows[:1]
        if multiple == "SPLIT_INTO_MULTIPLE_RECORDS":
            out = []
            for row in rows:
                n = r.copy()
                for c, f in cols:
                    set_path(n.value, f, row.get(c))
                out.append(n)
            return out
        for c, f in cols:
            set_path(r.value, f, [row.get(c) for row in rows] if multiple == "ALL_AS_LIST" else rows[0].get(c))
        return [r]
    each = _each(holder, run, lookup)
    holder["st"] = _stage(run, inst, lambda recs: {outputs[0]: each(recs)}, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


def dev_simulator_origin(run: Run, inst: str, directory: str, pattern: str, routes: list, disc_field: str, ts_field: str, ts_out: str, *, delimiter: str, quote: str,
                         outputs, events=()):
    """Dev Simulator origin: replays delimited files (with a header) as records. Each record is routed to the lane whose discriminator value it carries, and
    an event timestamp (run start + the record's relative delay, in ms) is written to `ts_out`. Nothing is paced: the speed-up setting is ignored."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would replay {directory}/{pattern}")
            return
        import glob
        anchor = int(_dt.datetime.now(_dt.timezone.utc).timestamp() * 1000)
        for p in sorted(glob.glob(os.path.join(directory, pattern))):
            lanes: dict = {}
            with open(p, newline="", encoding="utf-8") as fh:
                for row in _parse(fh, "DELIMITED", True, delimiter, quote=quote, bad=_count_error(run, inst), limit=0):
                    if ts_out and ts_field:
                        row[ts_out.strip("/")] = anchor + int(float(row.get(ts_field.strip("/"), 0) or 0))
                    lane = next((ln for val, ln in routes if str(row.get(disc_field.strip("/"))) == val), routes[0][1] if len(routes) == 1 else None)
                    if lane is not None:
                        lanes.setdefault(lane, []).append(Record(row))
            if lanes:
                yield lanes
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


# ---- Groovy (runs on the JVM) -----------------------------------------------------------------------------------------------------------------
_GROOVY_RUNNER = r'''
import groovy.json.*
class Rec { def value; Map attributes = [:]; String sourceId; String eventType }
class Out { List recs = []; void write(r) { recs << r } }
class Err { List errs = []; void write(r, m = "") { errs << [r, m.toString()] } }
class Log { void info(m, Object... a) { System.err.println(m) }; void warn(m, Object... a) { System.err.println(m) }; void error(m, Object... a) { System.err.println(m) }
            void debug(m, Object... a) {}; void trace(m, Object... a) {} }
class Sdc {
  List records; Out output = new Out(); Err error = new Err(); Map state; Log log = new Log(); List events = []; Map userParams = [:]
  def createRecord(String id) { new Rec(sourceId: id, value: [:]) }
  def createMap(boolean listMap) { [:] }
  def createEvent(String type, int version) { new Rec(eventType: type, value: [:], sourceId: "event") }
  void toEvent(e) { events << e }
}
def cfg = new JsonSlurper().parse(new File(args[0]))
def sdc = new Sdc(state: cfg.state ?: [:], userParams: cfg.userParams ?: [:])
def mk = { m -> new Rec(value: m.value, attributes: m.attributes ?: [:], sourceId: m.sourceId) }
sdc.records = cfg.records.collect(mk)
def out = { r -> [value: r.value, attributes: r.attributes ?: [:], eventType: r.eventType] }
def run = { String file, boolean perRecord ->
  def src = new File(file).text
  if (perRecord) {
    sdc.records.each { rec ->
      def shell = new GroovyShell(new Binding([sdc: sdc, records: sdc.records, output: sdc.output, error: sdc.error, log: sdc.log, state: sdc.state, record: rec]))
      try { shell.evaluate(src) } catch (Exception e) { sdc.error.write(rec, e.toString()) }
    }
  } else {
    new GroovyShell(new Binding([sdc: sdc, records: sdc.records, output: sdc.output, error: sdc.error, log: sdc.log, state: sdc.state])).evaluate(src)
  }
}
if (cfg.init) { def saved = sdc.records; sdc.records = []; run(cfg.init, false); sdc.records = saved }
run(cfg.script, cfg.perRecord as boolean)
new File(args[1]).text = JsonOutput.toJson([out: sdc.output.recs.collect(out), err: sdc.error.errs.collect { [out(it[0]), it[1]] }, ev: sdc.events.collect(out), state: sdc.state])
'''


def groovy_processor(run: Run, inst: str, script: str, init: str, mode: str, *, user_params: dict | None = None, inputs, outputs, events=(), on_error="TO_ERROR", pre=(), req=()):
    """Groovy Evaluator run by the real Groovy on the JVM: `groovy` on PATH (or SDC_GROOVY) and a JDK (JAVA_HOME). One process per batch; records cross as JSON.
    The scripting objects are `sdc.records/output/error/log/state/createRecord/createEvent/toEvent` and the globals `records output error log state` (and `record`)."""
    import shutil
    import subprocess
    import tempfile
    state: dict = {}
    holder: dict = {}
    started = [False]

    def call(recs, src, run_init=""):
        exe = os.environ.get("SDC_GROOVY") or shutil.which("groovy")
        if not exe:
            raise SdcCaveat(f"SDC-CAVEAT: {inst}: the Groovy evaluator needs the `groovy` command (a JDK and Apache Groovy): put it on PATH or set SDC_GROOVY")
        with tempfile.TemporaryDirectory() as d:
            payload = [{"value": r.value, "attributes": r.attrs, "sourceId": f"{inst}:{i}"} for i, r in enumerate(recs)]
            open(f"{d}/s.groovy", "w", encoding="utf-8").write(src)
            open(f"{d}/init.groovy", "w", encoding="utf-8").write(run_init)
            open(f"{d}/runner.groovy", "w", encoding="utf-8").write(_GROOVY_RUNNER)
            open(f"{d}/in.json", "w", encoding="utf-8").write(json.dumps({"records": payload, "state": state, "script": f"{d}/s.groovy", "init": f"{d}/init.groovy" if run_init.strip() else None,
                                                         "perRecord": mode == "RECORD", "userParams": user_params or {}}, default=str))
            p = subprocess.run([exe, f"{d}/runner.groovy", f"{d}/in.json", f"{d}/out.json"], capture_output=True, text=True, encoding="utf-8", errors="replace")
            if p.returncode != 0 or not os.path.exists(f"{d}/out.json"):
                raise RuntimeError(f"Groovy script failed: {(p.stderr or p.stdout)[-600:]}")
            return json.load(open(f"{d}/out.json", encoding="utf-8-sig"))

    def go(recs):
        res = call(recs, script, init if not started[0] else "")
        started[0] = True
        state.clear()
        state.update(res["state"] or {})
        out = [Record(x["value"] if isinstance(x["value"], dict) else {}, {k: str(v) for k, v in (x.get("attributes") or {}).items()}) for x in res["out"]]
        for item, msg in res["err"]:
            run._err(holder["st"], Record(item["value"] if isinstance(item["value"], dict) else {}), msg)
        lanes = {outputs[0]: out} if outputs else {}
        if events and res["ev"]:
            lanes[events[0]] = [Record(e["value"] or {}, {}, e.get("eventType")) for e in res["ev"]]
        return lanes
    holder["st"] = _stage(run, inst, go, inputs=inputs, outputs=outputs, events=events, on_error=on_error, pre=pre, req=req)


def xml_flatten(run: Run, inst: str, src: str, delimiter: str | None, field_delim: str, attr_delim: str, ignore_attrs: bool, keep_original: bool, overwrite: bool,
                out_field: str | None, *, inputs, outputs, on_error="TO_ERROR", pre=(), req=()):
    """XML Flattener, as documented: element paths joined with `field_delim`, attributes with `attr_delim`, repeated sibling elements indexed `name(0)`,
    one record per `delimiter` element (rooted at that element) or one record for the document. Namespaces are dropped from names."""
    import xml.etree.ElementTree as ET

    def local(tag):
        return tag.rsplit("}", 1)[-1]

    def flat(el, prefix, out):
        if not ignore_attrs:
            for k, v in el.attrib.items():
                out[f"{prefix}{attr_delim}{local(k)}"] = v
        kids = list(el)
        if not kids:
            if (el.text or "").strip():
                out[prefix] = el.text.strip()
            return
        counts: dict = {}
        for k in kids:
            counts[local(k.tag)] = counts.get(local(k.tag), 0) + 1
        seen: dict = {}
        for k in kids:
            t = local(k.tag)
            i = seen.get(t, 0)
            seen[t] = i + 1
            flat(k, f"{prefix}{field_delim}{t}" + (f"({i})" if counts[t] > 1 else ""), out)

    def one(r: Record):
        text = get_path(r.value, src, _MISSING)
        if text is _MISSING or text is None:
            raise KeyError(f"field {src} is missing")
        root = ET.fromstring(text if isinstance(text, (str, bytes)) else str(text))
        docs = [(local(el.tag), el) for el in root.findall(f".//{delimiter}")] if delimiter else [(local(root.tag), root)]
        if delimiter and not docs:
            raise ValueError(f"no <{delimiter}> element in the document")
        out_recs = []
        for name, el in docs:
            flatmap: dict = {}
            flat(el, name, flatmap)
            n = r.copy() if keep_original else Record({}, dict(r.attrs))
            if out_field:
                set_path(n.value, out_field, flatmap)
            else:
                for k, v in flatmap.items():
                    if k in n.value and not overwrite:
                        raise KeyError(f"field {k} already exists")
                    n.value[k] = v
            out_recs.append(n)
        return out_recs
    holder: dict = {}
    each = _each(holder, run, one)
    holder["st"] = _stage(run, inst, lambda recs: {outputs[0]: each(recs)}, inputs=inputs, outputs=outputs, on_error=on_error, pre=pre, req=req)


# ---- more origins and destinations -----------------------------------------------------------------------------------------------------------
def spooldir_origin(run: Run, inst: str, directory: str, pattern: str, fmt: str, *, header: bool, delimiter: str, outputs, events, batch: int = 1000,
                    order: str = "LEXICOGRAPHICAL", log_mode: str = "", csv: dict | None = None):
    """Directory origin as one batch: reads the files that match when the run starts, in order, then stops (StreamSets keeps polling).
    Files already read by an earlier run are skipped (the last file's order key is stored as an offset)."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would read {directory}/{pattern}")
            return
        import glob
        files = glob.glob(os.path.join(directory, pattern))
        key = (lambda p: (os.path.getmtime(p), p)) if order == "TIMESTAMP" else (lambda p: p)
        mark = run.offsets_in.get(inst)
        if run.probe:
            run.pending += [p for p in files if mark is None or (list(key(p)) if isinstance(key(p), tuple) else key(p)) > mark]
            return
        for p in sorted(files, key=key):
            k = key(p)
            if mark is not None and (list(k) if isinstance(k, tuple) else k) <= mark:
                continue
            n, meta = 0, {"file": p, "filename": os.path.basename(p), "Name": os.path.basename(p)}
            import gzip
            with (gzip.open(p, "rt", newline="", encoding="utf-8") if p.endswith(".gz") else open(p, newline="", encoding="utf-8")) as fh:          # a byte-order mark stays in the first field name
                buf = []
                for row in _parse(fh, fmt, header, delimiter, log_mode, bad=_count_error(run, inst), **(csv or {})):
                    buf.append(Record(row, dict(meta)))
                    n += 1
                    if len(buf) >= batch:
                        yield {outputs[0]: buf}
                        buf = []
                if buf:
                    yield {outputs[0]: buf}
            run.offsets_out[inst] = list(k) if isinstance(k, tuple) else k
            if events:
                yield {events[0]: [Record({"filepath": p, "filename": meta["filename"], "record-count": n}, dict(meta), "finished-file")]}
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def salesforce_client(user: str, password: str, token: str = "", domain: str = "login", api_version: str = "58.0"):
    """The registry's SalesforceResource with auth_mode soap (dagster-community-components 0.10.227, templates PR #141): SOAP login() with username, password and
    security token, as Data Collector logs in, so no Connected App is needed; the session id is the REST Bearer token."""
    from dagster_community_components.resources.salesforce_resource.component import SalesforceResource
    return SalesforceResource(username=user, password=password, security_token=token or "", domain=domain or "login", api_version=api_version or "58.0", auth_mode="soap")


def salesforce_origin(run: Run, inst: str, creds_fn, soql_fn, offset_col: str, initial_offset: str, batch: int, *, outputs, events=(), api_version: str = "58.0",
                      query_all: bool = False):
    """Salesforce origin (REST query through the registry's salesforce_resource, SOAP login). `${OFFSET}` in the query is replaced by the stored offset; the
    query repeats until it returns no rows, and the last `offset_col` value is stored for the next run. Records carry `salesforce.sobjectType`.
    query_all reads deleted and archived records too (/queryAll)."""
    def gen():
        if run.dry:
            run.log(f"[dry run] {inst}: would run the SOQL query")
            return
        user, pw, token, domain = creds_fn()
        sf = salesforce_client(user, pw, token, domain, api_version)
        soql = soql_fn()
        offset = run.offsets_in.get(inst, initial_offset)
        while True:
            q = soql.replace("${OFFSET}", str(offset))
            buf, last = [], None
            for row in sf.soql(q, include_deleted=query_all):
                attrs = {"salesforce.sobjectType": (row.get("attributes") or {}).get("type", "")}
                value = {k: v for k, v in row.items() if k != "attributes"}
                buf.append(Record(value, attrs))
                last = value
                if len(buf) >= batch:
                    yield {outputs[0]: buf}
                    buf = []
            if buf:
                yield {outputs[0]: buf}
            if not last or not offset_col or "${OFFSET}" not in soql or last.get(offset_col) is None:
                break
            offset = last[offset_col]
            run.offsets_out[inst] = offset
    run.add(Stage(inst, gen=gen, outputs=outputs, events=events))


def snowflake_url(inst: str, account: str, user: str, password: str, database: str = "", schema: str = "", warehouse: str = "") -> str:
    """SQLAlchemy URL for Snowflake (needs snowflake-sqlalchemy); SDC_SQLALCHEMY_URL_<STAGE> overrides it."""
    env = os.environ.get(f"SDC_SQLALCHEMY_URL_{re.sub(r'[^A-Za-z0-9]', '_', inst).upper()}")
    if env:
        return env
    from urllib.parse import quote
    path = "/".join(x for x in (database, schema) if x)
    return f"snowflake://{quote(user)}:{quote(password)}@{account}/{path}" + (f"?warehouse={warehouse}" if warehouse else "")


def delta_url(inst: str, jdbc_url: str, token: str = "") -> str:
    """SQLAlchemy URL for a Databricks JDBC URL (needs databricks-sqlalchemy); SDC_SQLALCHEMY_URL_<STAGE> overrides it."""
    env = os.environ.get(f"SDC_SQLALCHEMY_URL_{re.sub(r'[^A-Za-z0-9]', '_', inst).upper()}")
    if env:
        return env
    m = re.match(r"^jdbc:(?:databricks|spark)://([^:/;]+)(?::\d+)?/?([^;]*)(.*)$", jdbc_url or "")
    if not m:
        raise SdcCaveat(f"SDC-CAVEAT: {inst}: cannot derive a SQLAlchemy URL from {jdbc_url!r}; set SDC_SQLALCHEMY_URL_{re.sub(r'[^A-Za-z0-9]', '_', inst).upper()}")
    http = re.search(r"httpPath=([^;]+)", m.group(3))
    return f"databricks://token:{token}@{m.group(1)}?http_path={http.group(1) if http else ''}"


_SA_TYPES = {bool: "Boolean", int: "BigInteger", float: "Float"}


def delta_target(run: Run, inst: str, url_fn, table_fn, *, auto_create: bool, drift: bool, keys_fn=None, cdc: bool = False, inputs, on_error="TO_ERROR", pre=(), req=()):
    """Databricks Delta Lake destination via SQL: creates the table from the first record when missing, adds columns for new fields when drift is on,
    and in CDC mode applies `sdc.operation.type` (1 insert, 2 delete, 3 update, 4 upsert) by key as delete-then-insert."""
    import decimal
    import sqlalchemy as sa

    def sa_type(v):
        if isinstance(v, decimal.Decimal):
            return sa.Numeric(38, 10)
        if isinstance(v, __import__("datetime").datetime):
            return sa.DateTime()
        if isinstance(v, __import__("datetime").date):
            return sa.Date()
        return getattr(sa, _SA_TYPES.get(type(v), "Text"))()

    def go(recs):
        by: dict = {}
        for r in recs:
            by.setdefault(table_fn(r), []).append(r)
        for full, rs in by.items():
            if run.dry:
                run.log(f"[dry run] {inst}: would write {len(rs)} record(s) to {full}")
                continue
            schema, _, name = full.rpartition(".")
            eng = _engine(url_fn())
            insp = sa.inspect(eng)
            cols = {}
            for r in rs:
                for k, v in r.value.items():
                    if v is not None and k not in cols:
                        cols[k] = v
                    cols.setdefault(k, None)
            if not insp.has_table(name, schema=schema or None):
                if not auto_create:
                    raise RuntimeError(f"table {full} does not exist and table auto create is off")
                with eng.begin() as conn:
                    sa.Table(name, sa.MetaData(), *[sa.Column(k, sa_type(v)) for k, v in cols.items()], schema=schema or None).create(conn)
            elif drift:
                have = {c["name"] for c in insp.get_columns(name, schema=schema or None)}
                with eng.begin() as conn:
                    for k, v in cols.items():
                        if k not in have:
                            conn.execute(sa.text(f'ALTER TABLE {full} ADD COLUMN {k} {sa_type(v).compile(dialect=eng.dialect)}'))
            tbl = sa.Table(name, sa.MetaData(), autoload_with=eng, schema=schema or None)
            keys = keys_fn(full) if (cdc and keys_fn) else []
            if cdc and not keys:
                raise RuntimeError(f"CDC mode needs key columns for {full} (config.data.tableKeyBeans); none match")
            with eng.begin() as conn:
                for r in rs:
                    row = {k: v for k, v in r.value.items() if k in tbl.c}
                    op = int(r.attrs.get("sdc.operation.type", 1)) if cdc else 1
                    if cdc and op in (2, 3, 4):
                        cond = sa.and_(*[tbl.c[k] == r.value.get(k) for k in keys])
                        conn.execute(tbl.delete().where(cond))
                    if op in (1, 3, 4):
                        conn.execute(tbl.insert(), [row])
        return {}
    run.add(Stage(inst, go, inputs=inputs, on_error=on_error, pre=pre, req=req))


def csv_line(values, delimiter: str = ",") -> str:
    """One delimited line as Data Collector writes it (Apache Commons CSV, minimal quoting): CRLF, null as nothing, Java's number text. A value is quoted when it holds the
    delimiter, a quote or a line break, starts with a character up to `#`, ends with a space or control character, or is empty and first on the line."""
    out = []
    for i, v in enumerate(values):
        text = java_text(v)
        quote = i == 0 if not text else text[0] <= "#" or text[-1] <= " " or any(c in text for c in (delimiter, '"', "\r", "\n"))
        out.append('"' + text.replace('"', '""') + '"' if quote else text)
    return delimiter.join(out) + "\r\n"


def local_fs_target(run: Run, inst: str, dir_fn, prefix: str, fmt: str, *, header: bool, delimiter: str, text_path: str = "/text", suffix: str = "", newline: str | None = None,
                    inputs, on_error="TO_ERROR", pre=(), req=()):
    """Local FS destination: one file per directory per run, named `<prefix>_<uuid>.<suffix>`; DELIMITED, JSON (one object per line) and TEXT. The header line comes from the
    file's first record and every record is written in its own field order, unchecked, as in Data Collector: records with different fields shift columns.
    newline: what replaces each line-break character in a value (Replace New Line Characters), None to keep them."""
    files: dict = {}

    def close():
        for fh in files.values():
            fh.close()
    run.closers.append(close)

    def go(recs):
        for r in recs:
            try:
                d = java_text(dir_fn(r))
            except Exception as e:                       # noqa: BLE001 - a bad record follows stageOnRecordError
                run._err(st, r, f"{type(e).__name__}: {e}")
                continue
            if run.dry:
                run.log(f"[dry run] {inst}: would write to {d}")
                continue
            first = d not in files
            if first:
                os.makedirs(d, exist_ok=True)
                name = (prefix + "_" if prefix else "") + str(_uuid.uuid4()) + ("." + suffix if suffix else "")
                files[d] = open(os.path.join(d, name), "w", newline="", encoding="utf-8")
            fh = files[d]
            if fmt == "SDC_JSON":
                fh.write(_dumps({"value": r.value, "attributes": r.attrs}) + "\n")
            elif fmt == "JSON":
                fh.write(_dumps(r.value) + "\n")
            elif fmt == "TEXT":
                fh.write(java_text(get_path(r.value, text_path, "")) + "\n")
            else:
                if first and header:
                    fh.write(csv_line(r.value, delimiter))
                row = [java_text(v) for v in r.value.values()]
                fh.write(csv_line(row if newline is None else [re.sub("[\r\n]", lambda _m: newline, v) for v in row], delimiter))
        return {}
    st = Stage(inst, go, inputs=inputs, on_error=on_error, pre=pre, req=req)
    run.add(st)


def finish(run: Run) -> dict:
    stats = run.execute()
    return stats
