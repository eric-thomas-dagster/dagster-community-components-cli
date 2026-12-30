"""Runtime for SSIS packages converted to Dagster (copied into every generated project as `runtime.py`).

Control flow: `run_flow` runs a container's executables in precedence order (Success / Failure / Completion constraints, expressions, AND / OR),
counts errors against the container's MaximumErrorCount, and raises OnPreExecute / OnPostExecute / OnError / OnTaskFailed events up the container
chain the way SSIS bubbles them. Tasks: Execute SQL, Expression, Execute Package, File System, FTP, Send Mail, Execute Process, data flows.
Data flows run in this process with pandas (not the SSIS buffer engine).

Environment: `SSIS_CONN_<CM>` is a SQLAlchemy URL for each OLE DB / ADO.NET connection manager, `SSIS_FILE_<CM>` overrides a file connection's path,
`SSIS_PARAM_<NAME>` sets a parameter (what an SSISDB environment reference did), `SMTP_*` and `SSIS_FTP_<CM>_PASSWORD` carry credentials.
`SSIS_DRY_RUN=1` logs SQL, files, mail and FTP instead of touching them; stubs still fail with `SSIS-CAVEAT`.
"""
import datetime as _dt
import fnmatch
import glob
import math
import os
import re
import shutil
import socket
import subprocess
import uuid
from decimal import Decimal, ROUND_HALF_UP


class SsisCaveat(Exception):
    """A construct the converter did not translate. The message starts with SSIS-CAVEAT."""

    def __init__(self, msg):
        super().__init__(msg if msg.startswith("SSIS-CAVEAT") else "SSIS-CAVEAT: " + msg)


class SsisError(Exception):
    """A task or component failed the way it fails in SSIS."""


def dry_run() -> bool:
    return os.environ.get("SSIS_DRY_RUN") == "1"


def env_name(prefix: str, name: str) -> str:
    return prefix + re.sub(r"\W", "_", name).upper()


# ======================================================================= expressions

class fx:
    """SSIS expression operators and functions. NULL (None) in, NULL out, as in SSIS."""

    @staticmethod
    def _null(*a):
        return any(x is None for x in a)

    @staticmethod
    def cond(c, a, b):
        if c is None:
            return None
        return a() if c else b()

    @staticmethod
    def land(a, b):
        if a is False:
            return False
        bv = b()
        if bv is False:
            return False
        return None if a is None or bv is None else True

    @staticmethod
    def lor(a, b):
        if a is True:
            return True
        bv = b()
        if bv is True:
            return True
        return None if a is None or bv is None else False

    @staticmethod
    def lnot(a):
        return None if a is None else not a

    @staticmethod
    def neg(a):
        return None if a is None else -a

    @staticmethod
    def bnot(a):
        return None if a is None else ~int(a)

    @staticmethod
    def bor(a, b):
        return None if fx._null(a, b) else int(a) | int(b)

    @staticmethod
    def band(a, b):
        return None if fx._null(a, b) else int(a) & int(b)

    @staticmethod
    def bxor(a, b):
        return None if fx._null(a, b) else int(a) ^ int(b)

    @staticmethod
    def add(a, b):
        if fx._null(a, b):
            return None
        if isinstance(a, str) or isinstance(b, str):
            if not (isinstance(a, str) and isinstance(b, str)):
                raise SsisError(f"+ between a string and a {type(b if isinstance(a, str) else a).__name__}: SSIS needs an explicit cast")
            return a + b
        return a + b

    @staticmethod
    def sub(a, b):
        return None if fx._null(a, b) else a - b

    @staticmethod
    def mul(a, b):
        return None if fx._null(a, b) else a * b

    @staticmethod
    def div(a, b):
        if fx._null(a, b):
            return None
        if b == 0:
            raise SsisError("divide by zero in an expression")
        if isinstance(a, int) and isinstance(b, int) and not isinstance(a, bool):
            q = abs(a) // abs(b)
            return q if (a >= 0) == (b >= 0) else -q
        return a / b

    @staticmethod
    def mod(a, b):
        if fx._null(a, b):
            return None
        r = abs(int(a)) % abs(int(b))
        return r if a >= 0 else -r

    @staticmethod
    def _cmp(a, b, op):
        if fx._null(a, b):
            return None
        if isinstance(a, _dt.datetime) and isinstance(b, _dt.date) and not isinstance(b, _dt.datetime):
            b = _dt.datetime(b.year, b.month, b.day)
        if isinstance(b, _dt.datetime) and isinstance(a, _dt.date) and not isinstance(a, _dt.datetime):
            a = _dt.datetime(a.year, a.month, a.day)
        return op(a, b)

    eq = staticmethod(lambda a, b: fx._cmp(a, b, lambda x, y: x == y))
    ne = staticmethod(lambda a, b: fx._cmp(a, b, lambda x, y: x != y))
    lt = staticmethod(lambda a, b: fx._cmp(a, b, lambda x, y: x < y))
    gt = staticmethod(lambda a, b: fx._cmp(a, b, lambda x, y: x > y))
    le = staticmethod(lambda a, b: fx._cmp(a, b, lambda x, y: x <= y))
    ge = staticmethod(lambda a, b: fx._cmp(a, b, lambda x, y: x >= y))

    # ---- casts
    @staticmethod
    def cast(x, typ, *args):
        if x is None:
            return None
        t = typ.upper()
        if t in ("DT_WSTR", "DT_STR", "DT_TEXT", "DT_NTEXT"):
            s = fx._to_str(x)
            n = args[0] if args and t in ("DT_WSTR", "DT_STR") else None
            if n is not None and len(s) > n:
                raise SsisError(f"truncation: {s!r} does not fit ({t},{n})")
            return s
        if t in ("DT_I1", "DT_I2", "DT_I4", "DT_I8", "DT_UI1", "DT_UI2", "DT_UI4", "DT_UI8"):
            if isinstance(x, bool):
                return -1 if x else 0
            if isinstance(x, str):
                x = x.strip()
                return int(Decimal(x).quantize(Decimal(1), ROUND_HALF_UP)) if re.search(r"[.eE]", x) else int(x)
            if isinstance(x, (float, Decimal)):
                return int(Decimal(str(x)).quantize(Decimal(1), ROUND_HALF_UP))
            return int(x)
        if t in ("DT_R4", "DT_R8"):
            return float(x)
        if t in ("DT_NUMERIC", "DT_DECIMAL", "DT_CY"):
            scale = args[-1] if args else (4 if t == "DT_CY" else 0)
            return Decimal(str(x).strip()).quantize(Decimal(1).scaleb(-scale), ROUND_HALF_UP)
        if t == "DT_BOOL":
            if isinstance(x, str):
                v = x.strip().lower()
                if v in ("true", "false"):
                    return v == "true"
                return float(v) != 0
            return bool(x)
        if t in ("DT_DBDATE",):
            d = fx._to_dt(x)
            return d.date() if isinstance(d, _dt.datetime) else d
        if t in ("DT_DATE", "DT_DBTIMESTAMP", "DT_DBTIMESTAMP2", "DT_DBTIMESTAMPOFFSET", "DT_FILETIME"):
            return fx._to_dt(x)
        if t in ("DT_DBTIME", "DT_DBTIME2"):
            d = fx._to_dt(x)
            return d.time() if isinstance(d, _dt.datetime) else d
        if t == "DT_GUID":
            return str(x)
        if t in ("DT_BYTES", "DT_IMAGE"):
            return x if isinstance(x, bytes) else str(x).encode()
        raise SsisCaveat(f"cast to {typ} is not translated")

    @staticmethod
    def _to_str(x):
        if isinstance(x, bool):
            return "True" if x else "False"
        if isinstance(x, _dt.datetime):
            s = x.strftime("%Y-%m-%d %H:%M:%S")
            return s + (f".{x.microsecond:06d}".rstrip("0") if x.microsecond else "")
        if isinstance(x, float) and x.is_integer():
            return str(int(x))
        return str(x)

    @staticmethod
    def _to_dt(x):
        if isinstance(x, _dt.datetime):
            return x
        if isinstance(x, _dt.date):
            return _dt.datetime(x.year, x.month, x.day)
        s = str(x).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M:%S",
                    "%m/%d/%Y", "%Y%m%d"):
            try:
                return _dt.datetime.strptime(s, fmt)
            except ValueError:
                pass
        raise SsisError(f"cannot convert {s!r} to a date")

    # ---- dates
    _PART = {"year": "y", "yy": "y", "yyyy": "y", "quarter": "q", "qq": "q", "q": "q", "month": "m", "mm": "m", "m": "m",
             "dayofyear": "dy", "dy": "dy", "y": "dy", "day": "d", "dd": "d", "d": "d", "week": "wk", "wk": "wk", "ww": "wk",
             "weekday": "dw", "dw": "dw", "hour": "h", "hh": "h", "minute": "mi", "mi": "mi", "n": "mi", "second": "s", "ss": "s", "s": "s",
             "millisecond": "ms", "ms": "ms"}

    @staticmethod
    def _part(p):
        k = fx._PART.get(str(p).strip().lower())
        if k is None:
            raise SsisError(f"unknown date part {p!r}")
        return k

    @staticmethod
    def getdate():
        # DT_DBTIMESTAMP keeps milliseconds (scale 3), so DATEPART("Millisecond", ...) round-trips as in SSIS
        d = _dt.datetime.now()
        return d.replace(microsecond=d.microsecond // 1000 * 1000)

    @staticmethod
    def getutcdate():
        d = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
        return d.replace(microsecond=d.microsecond // 1000 * 1000)

    @staticmethod
    def dateadd(part, n, d):
        if fx._null(part, n, d):
            return None
        d, k, n = fx._to_dt(d), fx._part(part), int(n)
        if k in ("y", "q", "m"):
            months = n * {"y": 12, "q": 3, "m": 1}[k]
            y, mo = divmod(d.month - 1 + months, 12)
            yr, mo = d.year + y, mo + 1
            import calendar
            return d.replace(year=yr, month=mo, day=min(d.day, calendar.monthrange(yr, mo)[1]))
        delta = {"dy": _dt.timedelta(days=n), "d": _dt.timedelta(days=n), "dw": _dt.timedelta(days=n), "wk": _dt.timedelta(weeks=n),
                 "h": _dt.timedelta(hours=n), "mi": _dt.timedelta(minutes=n), "s": _dt.timedelta(seconds=n), "ms": _dt.timedelta(milliseconds=n)}[k]
        return d + delta

    @staticmethod
    def datediff(part, a, b):
        """Boundaries crossed between a and b, as T-SQL counts them."""
        if fx._null(part, a, b):
            return None
        a, b, k = fx._to_dt(a), fx._to_dt(b), fx._part(part)
        if k == "y":
            return b.year - a.year
        if k == "q":
            return (b.year - a.year) * 4 + (b.month - 1) // 3 - (a.month - 1) // 3
        if k == "m":
            return (b.year - a.year) * 12 + b.month - a.month
        if k in ("d", "dy", "dw"):
            return (b.date() - a.date()).days
        if k == "wk":
            sa = a.date() - _dt.timedelta(days=(a.weekday() + 1) % 7)
            sb = b.date() - _dt.timedelta(days=(b.weekday() + 1) % 7)
            return (sb - sa).days // 7
        trunc = {"h": lambda x: x.replace(minute=0, second=0, microsecond=0), "mi": lambda x: x.replace(second=0, microsecond=0),
                 "s": lambda x: x.replace(microsecond=0), "ms": lambda x: x.replace(microsecond=x.microsecond // 1000 * 1000)}[k]
        secs = (trunc(b) - trunc(a)).total_seconds()
        return int(round(secs / {"h": 3600, "mi": 60, "s": 1, "ms": 0.001}[k]))

    @staticmethod
    def datepart(part, d):
        if fx._null(part, d):
            return None
        d, k = fx._to_dt(d), fx._part(part)
        return {"y": d.year, "q": (d.month - 1) // 3 + 1, "m": d.month, "dy": d.timetuple().tm_yday, "d": d.day,
                "wk": int(d.strftime("%U")) + 1, "dw": (d.weekday() + 1) % 7 + 1, "h": d.hour, "mi": d.minute, "s": d.second,
                "ms": d.microsecond // 1000}[k]

    year = staticmethod(lambda d: None if d is None else fx._to_dt(d).year)
    month = staticmethod(lambda d: None if d is None else fx._to_dt(d).month)
    day = staticmethod(lambda d: None if d is None else fx._to_dt(d).day)

    # ---- strings
    @staticmethod
    def substring(s, start, length):
        if fx._null(s, start, length):
            return None
        if start < 1 or length < 0:
            raise SsisError("SUBSTRING: start must be 1 or more and length 0 or more")
        return s[start - 1:start - 1 + length]

    left = staticmethod(lambda s, n: None if fx._null(s, n) else s[:max(int(n), 0)])
    right = staticmethod(lambda s, n: None if fx._null(s, n) else (s[-int(n):] if int(n) > 0 else ""))
    len = staticmethod(lambda s: None if s is None else len(s))
    upper = staticmethod(lambda s: None if s is None else s.upper())
    lower = staticmethod(lambda s: None if s is None else s.lower())
    trim = staticmethod(lambda s: None if s is None else s.strip(" "))
    ltrim = staticmethod(lambda s: None if s is None else s.lstrip(" "))
    rtrim = staticmethod(lambda s: None if s is None else s.rstrip(" "))
    reverse = staticmethod(lambda s: None if s is None else s[::-1])
    replicate = staticmethod(lambda s, n: None if fx._null(s, n) else s * int(n))
    codepoint = staticmethod(lambda s: None if s is None else (ord(s[0]) if s else None))
    hex = staticmethod(lambda n: None if n is None else format(int(n), "X"))

    @staticmethod
    def replace(s, a, b):
        if fx._null(s, a, b):
            return None
        if a == "":
            raise SsisError("REPLACE: the search string cannot be empty")
        return s.replace(a, b)

    @staticmethod
    def findstring(s, sub, occ):
        if fx._null(s, sub, occ):
            return None
        pos = -1
        for _ in range(int(occ)):
            pos = s.find(sub, pos + 1)
            if pos < 0:
                return 0
        return pos + 1

    @staticmethod
    def token(s, delims, n):
        if fx._null(s, delims, n):
            return None
        parts = [p for p in re.split("[" + re.escape(delims) + "]", s) if p != ""]
        return parts[int(n) - 1] if 0 < int(n) <= len(parts) else ""

    @staticmethod
    def tokencount(s, delims):
        if fx._null(s, delims):
            return None
        return len([p for p in re.split("[" + re.escape(delims) + "]", s) if p != ""])

    # ---- math and null
    abs = staticmethod(lambda x: None if x is None else abs(x))
    ceiling = staticmethod(lambda x: None if x is None else math.ceil(x))
    floor = staticmethod(lambda x: None if x is None else math.floor(x))
    sign = staticmethod(lambda x: None if x is None else (x > 0) - (x < 0))
    square = staticmethod(lambda x: None if x is None else x * x)
    sqrt = staticmethod(lambda x: None if x is None else math.sqrt(x))
    power = staticmethod(lambda x, y: None if fx._null(x, y) else x ** y)
    exp = staticmethod(lambda x: None if x is None else math.exp(x))
    ln = staticmethod(lambda x: None if x is None else math.log(x))
    log = staticmethod(lambda x: None if x is None else math.log10(x))

    @staticmethod
    def round(x, n):
        if fx._null(x, n):
            return None
        q = Decimal(str(x)).quantize(Decimal(1).scaleb(-int(n)), ROUND_HALF_UP)
        return type(x)(q) if isinstance(x, (int, float)) and not isinstance(x, bool) else q

    isnull = staticmethod(lambda x: x is None)
    replacenull = staticmethod(lambda x, y: y if x is None else x)


# ======================================================================= context

class Ctx:
    """One package execution: variables, parameters, connections, the log, the event-handler chain."""

    def __init__(self, package, variables, params, connections, log=print, overrides=None, parent=None):
        self.package, self.log, self.parent = package, log, parent
        self.vars = {}
        self.exprs = {}
        for qn, value, expr in variables:
            self.vars[qn] = value
            if expr is not None:
                self.exprs[qn] = expr
        self.params = {}
        for qn, value in params.items():
            env = os.environ.get(env_name("SSIS_PARAM_", qn.split("::", 1)[1]))
            self.params[qn] = env if env is not None else value
        for k, v in (overrides or {}).items():
            qn = k if k.startswith("$") else next((q for q in self.params if q.split("::", 1)[1] == k), "$Package::" + k)
            self.params[qn] = v
        self.connections = connections
        self.handlers = []                  # stack of (container name, {event: fn})
        self.start = _dt.datetime.now()
        self.system = {"PackageName": package, "StartTime": self.start, "ContainerStartTime": self.start, "MachineName": socket.gethostname(),
                       "ExecutionInstanceGUID": "{" + str(uuid.uuid4()).upper() + "}", "PackageID": "{" + package + "}", "UserName": os.environ.get("USERNAME", ""),
                       "InteractiveMode": False, "ServerExecutionID": 0, "Propagate": True, "ErrorCode": 0, "ErrorDescription": "",
                       "SourceName": "", "SourceID": "", "TaskName": "", "CancelEvent": 0, "LocaleID": 1033, "VersionBuild": 0}
        self.engines = {}
        self.stats = {"tasks": 0, "rows_read": 0, "rows_written": 0}

    def v(self, name):
        if name.startswith("$"):
            if name not in self.params:
                raise SsisError(f"parameter {name} is not defined")
            return self.params[name]
        if name.startswith("System::"):
            return self.system.get(name.split("::", 1)[1])
        q = name if "::" in name else next((k for k in self.vars if k.split("::", 1)[1] == name), None)
        if q is None and "::" not in name:
            sys_v = self.system.get(name)
            if sys_v is not None:
                return sys_v
        if q not in self.vars:
            raise SsisError(f"variable {name} is not defined")
        if q in self.exprs:
            return self.exprs[q](self)
        return self.vars[q]

    def set(self, name, value):
        if name.startswith("System::"):
            self.system[name.split("::", 1)[1]] = value
            return value
        q = name if "::" in name else next((k for k in self.vars if k.split("::", 1)[1] == name), "User::" + name)
        if q.startswith("$"):
            raise SsisError(f"parameter {q} is read-only at run time")
        self.vars[q] = value
        return value

    # ---- connections
    def cm(self, name):
        if name not in self.connections:
            raise SsisError(f"connection manager {name!r} is not defined")
        return self.connections[name]

    def engine(self, name):
        if name in self.engines:
            return self.engines[name]
        env = env_name("SSIS_CONN_", name)
        url = os.environ.get(env)
        if not url:
            raise SsisError(f"connection {name!r}: set {env} to a SQLAlchemy URL")
        import sqlalchemy as sa
        self.engines[name] = sa.create_engine(url)
        return self.engines[name]

    def path(self, name):
        """A file, folder, flat file or Excel connection's path: SSIS_FILE_<CM>, else its ConnectionString expression, else the stored value."""
        c = self.cm(name)
        env = os.environ.get(env_name("SSIS_FILE_", name))
        if env:
            return env
        e = (c.get("expressions") or {}).get("ConnectionString") or (c.get("expressions") or {}).get("ExcelFilePath")
        p = e(self) if e else c.get("path", "")
        if c.get("kind") == "EXCEL" and "data source=" in str(p).lower():
            m = re.search(r"data source=([^;]+)", p, re.I)
            p = m.group(1) if m else p
        return p

    def close(self):
        for e in self.engines.values():
            e.dispose()


# ======================================================================= control flow

SUCCESS, FAILURE, COMPLETION = 0, 1, 2


def step(name, fn, disabled=False, handlers=None):
    return {"name": name, "fn": fn, "disabled": disabled, "handlers": handlers}


def constraint(frm, to, value=0, eval_op=2, expr=None, logical_and=True):
    return {"from": frm, "to": to, "value": value, "eval_op": eval_op, "expr": expr, "and": logical_and}


def _fire(ctx, event, source, error=None):
    """Run the handlers for an event from the innermost container out (SSIS bubbles events to every ancestor)."""
    for cname, hs in reversed(ctx.handlers):
        h = hs.get(event)
        if h is None:
            continue
        saved = dict(ctx.system)
        ctx.system.update({"SourceName": source, "SourceID": "{" + source + "}", "Propagate": True})
        if error is not None:
            ctx.system.update({"ErrorCode": -1, "ErrorDescription": str(error)})
        try:
            ctx.log(f"[{cname}] {event} handler for {source}")
            h(ctx)
        finally:
            propagate = ctx.system.get("Propagate", True)
            ctx.system.clear(); ctx.system.update(saved)
        if not propagate:
            break


def run_executable(ctx, name, fn, handlers=None):
    """One executable with its events: OnPreExecute, the work, OnError / OnTaskFailed on failure, OnPostExecute."""
    if handlers:
        ctx.handlers.append((name, handlers))
    try:
        ctx.system["TaskName"] = name
        _fire(ctx, "OnPreExecute", name)
        try:
            ctx.stats["tasks"] += 1
            fn(ctx)
        except Exception as e:
            _fire(ctx, "OnError", name, e)
            _fire(ctx, "OnTaskFailed", name, e)
            raise
        finally:
            _fire(ctx, "OnPostExecute", name)
    finally:
        if handlers:
            ctx.handlers.pop()


def run_package(ctx, root, handlers=None):
    """The package itself is an executable: its OnPreExecute / OnPostExecute / OnError handlers see every event inside it."""
    try:
        run_executable(ctx, ctx.package, root, handlers)
    finally:
        ctx.close()
    return ctx


def run_flow(ctx, container, steps, constraints, max_errors=1, handlers=None):
    """Run a container's executables in precedence order. A task whose incoming constraints are not satisfied does not run (nor anything that
    depends only on it). Every failure counts against MaximumErrorCount, also one a Failure constraint goes on to handle: that is SSIS's rule,
    so the container fails at the end even if the failure path ran."""
    if handlers:
        ctx.handlers.append((container, handlers))
    try:
        status, errors, first = {}, 0, None
        incoming = {}
        for c in constraints:
            incoming.setdefault(c["to"], []).append(c)
        pending = [s["name"] for s in steps]
        by_name = {s["name"]: s for s in steps}
        while pending:
            progressed = False
            for n in list(pending):
                ins = incoming.get(n, [])
                if any(c["from"] not in status for c in ins):
                    continue
                pending.remove(n)
                progressed = True
                if ins:
                    oks = [_satisfied(ctx, c, status[c["from"]]) for c in ins]
                    go = all(oks) if all(c["and"] for c in ins) else any(oks)
                    if not go:
                        status[n] = "NotRun"
                        continue
                st = by_name[n]
                if st["disabled"]:
                    status[n] = "Success"
                    ctx.log(f"{n}: disabled, skipped (counts as success)")
                    continue
                try:
                    run_executable(ctx, n, st["fn"], st.get("handlers"))
                    status[n] = "Success"
                except SsisCaveat as e:
                    status[n], errors = "Failure", errors + 1
                    first = first or e
                    raise
                except Exception as e:
                    status[n], errors = "Failure", errors + 1
                    first = first or e
                    ctx.log(f"{n}: failed: {e}")
            if not progressed:
                raise SsisError(f"{container}: precedence constraints form a cycle among {pending}")
        if errors >= max_errors and first is not None:
            raise first
        return status
    finally:
        if handlers:
            ctx.handlers.pop()


def _satisfied(ctx, c, src):
    if src == "NotRun":
        return False
    by_status = {SUCCESS: src == "Success", FAILURE: src == "Failure", COMPLETION: src in ("Success", "Failure")}[c["value"]]
    if c["eval_op"] == 2:
        return by_status
    ev = c["expr"](ctx) if c["expr"] else True
    if ev is None:
        raise SsisError(f"precedence constraint {c['from']} -> {c['to']}: the expression evaluated to NULL")
    return {1: bool(ev), 3: by_status and bool(ev), 4: by_status or bool(ev)}[c["eval_op"]]


def for_loop(ctx, name, init, cond, assign, body):
    if init:
        init(ctx)
    n = 0
    while True:
        c = cond(ctx) if cond else False
        if c is None:
            raise SsisError(f"{name}: EvalExpression evaluated to NULL")
        if not c:
            break
        body(ctx)
        n += 1
        if assign:
            assign(ctx)
    ctx.log(f"{name}: {n} iteration(s)")


def foreach(ctx, name, items, mappings, body):
    """Run the body once per item; each item is a value or a row (list), mapped to variables by ValueIndex."""
    n = 0
    for item in items:
        row = item if isinstance(item, (list, tuple)) else [item]
        for idx, var in mappings:
            if idx >= len(row):
                raise SsisError(f"{name}: variable mapping index {idx} is out of range for a row of {len(row)} value(s)")
            ctx.set(var, row[idx])
        body(ctx)
        n += 1
    ctx.log(f"{name}: {n} iteration(s)")


def enum_files(ctx, folder, spec, retrieval=0, recurse=False):
    """Foreach File enumerator. Order is by path (SSIS takes the file system's order). Retrieval: 0 full path, 1 name and extension, 2 name."""
    pattern = os.path.join(folder, "**", spec) if recurse else os.path.join(folder, spec)
    out = []
    for p in sorted(glob.glob(pattern, recursive=recurse)):
        if os.path.isfile(p):
            base = os.path.basename(p)
            out.append(p if retrieval == 0 else base if retrieval == 1 else os.path.splitext(base)[0])
    return out


def enum_rows(value):
    """Foreach ADO / From Variable: a full result set (list of dicts) or a list."""
    if value is None:
        return []
    try:
        import pandas as pd
        if isinstance(value, pd.DataFrame):
            return [list(r) for r in value.itertuples(index=False)]
    except ImportError:
        pass
    return [list(r.values()) if isinstance(r, dict) else r for r in value]


# ======================================================================= tasks

def _qmark_to_named(sql):
    """`?` markers (OLE DB) outside quotes and comments -> :p0, :p1 ... for SQLAlchemy text()."""
    out, i, n, q = [], 0, 0, None
    while i < len(sql):
        ch = sql[i]
        if q:
            out.append(ch)
            if ch == q:
                q = None
        elif ch in ("'", '"'):
            q = ch
            out.append(ch)
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            j = len(sql) if j < 0 else j
            out.append(sql[i:j]); i = j; continue
        elif ch == "?":
            out.append(f":p{n}"); n += 1
        else:
            out.append(ch)
        i += 1
    return "".join(out), n


def split_batches(sql):
    return [b for b in re.split(r"^\s*GO\s*;?\s*$", sql, flags=re.I | re.M) if b.strip()]


def exec_sql(ctx, task, conn, sql, params=(), result_type="None", results=(), timeout=0):
    """Execute SQL Task. params: (name, variable) in order, bound to `?` (OLE DB, by ordinal) or `@name` (ADO.NET). result_type: None, SingleRow
    (results: (column name or ordinal, variable)) or Full (results: (0, variable), a list of row dicts)."""
    import sqlalchemy as sa
    values = [ctx.v(var) for _, var in params]
    batches = split_batches(sql)
    if dry_run():
        ctx.log(f"[dry run] {task} on {conn}: {sql.strip()[:300]} params={values}")
        if result_type == "Full":
            for _, var in results:
                ctx.set(var, [])
        return None
    eng = ctx.engine(conn)
    rows, cols = None, []
    with eng.connect() as cx:            # one connection (temp tables live on), each batch committed as it ends, as SSIS does without a transaction
        for b in batches:
            text, nq = _qmark_to_named(b)
            bind = {}
            if nq:
                bind = {f"p{i}": values[i] for i in range(nq)}
            else:
                for (pname, _), val in zip(params, values):
                    nm = pname.lstrip("@")
                    if re.search(r"(?<![\w@])@" + re.escape(nm) + r"\b", text):
                        text = re.sub(r"(?<![\w@])@" + re.escape(nm) + r"\b", ":" + nm, text)
                        bind[nm] = val
            res = cx.execute(sa.text(text), bind)
            if res.returns_rows:
                cols = list(res.keys())
                rows = res.fetchall()
            cx.commit()
    if result_type == "SingleRow":
        if not rows:
            raise SsisError(f"{task}: the single row result set is specified, but no rows were returned")
        row = rows[0]
        for rname, var in results:
            val = row[int(rname)] if str(rname).isdigit() else row[cols.index(next(c for c in cols if c.lower() == str(rname).lower()))]
            ctx.set(var, val)
    elif result_type == "Full":
        for _, var in results:
            ctx.set(var, [dict(zip(cols, r)) for r in (rows or [])])
    return rows


def exec_package(ctx, task, runner, assignments):
    """Execute Package Task of a package in this project: the child runs inline in this process. assignments: child parameter -> parent
    variable or parameter."""
    overrides = {child: ctx.v(src) for child, src in assignments}
    ctx.log(f"{task}: running child package with {sorted(overrides)}")
    runner(overrides, log=ctx.log, parent=ctx)


def exec_process(ctx, task, executable, arguments="", working_dir="", success_value=0, fail_on_code=True, timeout=0, stdin=None, stdout=None, stderr=None):
    """Execute Process Task. stdin / stdout / stderr name the variables of StandardInputVariable / StandardOutputVariable / StandardErrorVariable."""
    import shlex
    cmd = [executable] + (shlex.split(arguments, posix=False) if arguments else [])
    if dry_run():
        ctx.log(f"[dry run] {task}: {cmd} in {working_dir or '.'}")
        return 0
    p = subprocess.run(cmd, cwd=working_dir or None, capture_output=True, text=True, timeout=timeout or None, encoding="utf-8", errors="replace",
                       **({"input": str(ctx.v(stdin) or "")} if stdin else {}))
    ctx.log(p.stdout[-2000:])
    for var, text in ((stdout, p.stdout), (stderr, p.stderr)):
        if var:
            ctx.set(var, text)
    if fail_on_code and p.returncode != success_value:
        raise SsisError(f"{task}: process exited with {p.returncode}, expected {success_value}: {p.stderr[-500:]}")
    return p.returncode


def file_system(ctx, task, op, src=None, dst=None, overwrite=False):
    """File System Task. src / dst are paths already resolved from their connection manager or variable."""
    if dry_run():
        ctx.log(f"[dry run] {task}: {op} {src!r} -> {dst!r}")
        return
    if op in ("CopyFile", "MoveFile", "RenameFile"):
        target = os.path.join(dst, os.path.basename(src)) if op != "RenameFile" and os.path.isdir(dst) else dst
        if os.path.exists(target) and not overwrite:
            raise SsisError(f"{task}: destination {target} exists and OverwriteDestination is False")
        (shutil.copy2 if op == "CopyFile" else shutil.move)(src, target)
    elif op == "DeleteFile":
        if os.path.exists(src):
            os.remove(src)
        else:
            raise SsisError(f"{task}: file {src} does not exist")
    elif op == "CreateDirectory":
        if os.path.isdir(src) and not overwrite:
            raise SsisError(f"{task}: directory {src} exists (UseDirectoryIfExists is False)")
        os.makedirs(src, exist_ok=True)
    elif op == "DeleteDirectory":
        shutil.rmtree(src)
    elif op == "DeleteDirectoryContent":
        for p in os.listdir(src):
            fp = os.path.join(src, p)
            shutil.rmtree(fp) if os.path.isdir(fp) else os.remove(fp)
    elif op in ("CopyDirectory", "MoveDirectory"):
        target = os.path.join(dst, os.path.basename(os.path.normpath(src)))
        if os.path.exists(target) and not overwrite:
            raise SsisError(f"{task}: destination {target} exists and OverwriteDestination is False")
        if op == "CopyDirectory":
            shutil.copytree(src, target, dirs_exist_ok=overwrite)
        else:
            shutil.move(src, target)
    else:
        raise SsisCaveat(f"{task}: File System operation {op} is not translated")


def ftp(ctx, task, conn, op, local, remote, overwrite=False, ascii=False):
    """FTP Task over ftplib (plain FTP, as the SSIS FTP connection manager is). Password from SSIS_FTP_<CM>_PASSWORD."""
    c = ctx.cm(conn)
    if dry_run():
        ctx.log(f"[dry run] {task}: FTP {op} local={local!r} remote={remote!r} on {c.get('server')}")
        return
    import ftplib
    f = ftplib.FTP()
    f.connect(c.get("server"), int(c.get("port") or 21))
    f.login(c.get("user") or "anonymous", os.environ.get(env_name("SSIS_FTP_", conn) + "_PASSWORD", ""))
    f.set_pasv(str(c.get("passive", "False")).lower() == "true")
    try:
        if op == "Send":
            for lp in (glob.glob(local) if any(ch in local for ch in "*?") else [local]):
                with open(lp, "rb") as fh:
                    f.storbinary(f"STOR {remote.rstrip('/')}/{os.path.basename(lp)}", fh)
        elif op == "Receive":
            folder, spec = remote.rsplit("/", 1) if "/" in remote else ("", remote)
            names = [n for n in f.nlst(folder or ".") if fnmatch.fnmatch(n.rsplit("/", 1)[-1], spec)]
            for n in names:
                target = os.path.join(local, n.rsplit("/", 1)[-1])
                if os.path.exists(target) and not overwrite:
                    raise SsisError(f"{task}: {target} exists and OverwriteFileAtDest is False")
                with open(target, "wb") as fh:
                    f.retrbinary(f"RETR {n if '/' in n or not folder else folder + '/' + n}", fh.write)
        elif op == "DeleteRemote":
            f.delete(remote)
        elif op == "MakeDirRemote":
            f.mkd(remote)
        elif op == "RemoveDirRemote":
            f.rmd(remote)
        elif op == "DeleteLocal":
            os.remove(local)
        elif op == "MakeDirLocal":
            os.makedirs(local, exist_ok=True)
        elif op == "RemoveDirLocal":
            os.rmdir(local)
        else:
            raise SsisCaveat(f"{task}: FTP operation {op} is not translated")
    finally:
        f.quit()


def send_mail(ctx, task, conn, sender, to, cc="", bcc="", subject="", body="", priority="Normal", attachments=()):
    """Send Mail Task over SMTP: SMTP_HOST (else the connection's SmtpServer), SMTP_PORT, SMTP_USER / SMTP_PASSWORD, SMTP_STARTTLS=1."""
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, ", ".join(_addr(to)), subject
    if cc:
        msg["Cc"] = ", ".join(_addr(cc))
    if priority and priority != "Normal":
        msg["X-Priority"] = {"High": "1", "Low": "5"}.get(priority, "3")
    msg.set_content(body or "")
    if dry_run():
        ctx.log(f"[dry run] {task}: mail to {to!r} subject {subject!r}")
        return
    for a in attachments:
        with open(a, "rb") as fh:
            msg.add_attachment(fh.read(), maintype="application", subtype="octet-stream", filename=os.path.basename(a))
    import smtplib
    host = os.environ.get("SMTP_HOST") or (ctx.cm(conn).get("server") if conn else None)
    if not host:
        raise SsisError(f"{task}: set SMTP_HOST")
    with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "25"))) as s:
        if os.environ.get("SMTP_STARTTLS") == "1":
            s.starttls()
        if os.environ.get("SMTP_USER"):
            s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
        s.send_message(msg, to_addrs=_addr(to) + _addr(cc) + _addr(bcc))


def _addr(v):
    return [a.strip() for a in re.split(r"[;,]", v or "") if a.strip()]


# ======================================================================= data flow

def _split_table(name):
    parts = [p.strip().strip("[]\"`") for p in re.split(r"\.(?![^\[]*\])", name.strip())]
    return (parts[-2] if len(parts) > 1 else None), parts[-1]


def _encoding(codepage, unicode=False):
    if unicode:
        return "utf-16"
    return {65001: "utf-8", 1252: "cp1252", 1250: "cp1250", 1200: "utf-16", 20127: "ascii", 28591: "latin-1"}.get(int(codepage or 1252), f"cp{codepage}")


def cast_series(s, dtype, length=0, scale=0):
    """Data flow column types: wstr/str (length checked), i1-i8/ui1-ui8, r4/r8, numeric/decimal/cy, bool, dates, guid."""
    import pandas as pd
    t = (dtype or "").lower()
    if t in ("", "wstr", "str", "ntext", "text"):
        def f(x):
            if x is None or (isinstance(x, float) and math.isnan(x)):
                return None
            v = fx._to_str(x)
            if length and len(v) > length:
                raise SsisError(f"truncation: {v!r} is longer than {length}")
            return v
        return s.map(f).astype(object)
    if t in ("i1", "i2", "i4", "i8", "ui1", "ui2", "ui4", "ui8"):
        return s.map(lambda x: None if x is None or (isinstance(x, float) and math.isnan(x)) else fx.cast(x, "DT_I8")).astype("Int64")
    if t in ("r4", "r8"):
        return pd.to_numeric(s, errors="raise").astype(float)
    if t in ("numeric", "decimal", "cy"):
        sc = scale if t != "cy" else 4
        return s.map(lambda x: None if x is None or (isinstance(x, float) and math.isnan(x)) else fx.cast(x, "DT_NUMERIC", sc)).astype(object)
    if t == "bool":
        return s.map(lambda x: None if x is None or (isinstance(x, float) and math.isnan(x)) else fx.cast(x, "DT_BOOL")).astype(object)
    if t in ("date", "dbtimestamp", "dbtimestamp2", "dbtimestampoffset", "filetime"):
        return s.map(lambda x: None if x is None or (isinstance(x, float) and math.isnan(x)) or x == "" else fx._to_dt(x)).astype(object)
    if t == "dbdate":
        return s.map(lambda x: None if x is None or x == "" else fx.cast(x, "DT_DBDATE")).astype(object)
    return s


def _records(df):
    import pandas as pd
    cols = list(df.columns)
    for vals in df.itertuples(index=False, name=None):
        yield {c: (None if (v is pd.NA or (isinstance(v, float) and math.isnan(v)) or v is pd.NaT) else v) for c, v in zip(cols, vals)}


def _frame(rows, columns):
    import pandas as pd
    return pd.DataFrame(list(rows), columns=columns).astype(object) if rows else pd.DataFrame({c: pd.Series(dtype=object) for c in columns})


def run_dataflow(ctx, task, components):
    """Run a data flow: `components` in topological order, each reading the frames its inputs name. Returns {(component, output): frame}."""
    import pandas as pd
    out = {}
    for comp in components:
        kind = comp["kind"]
        ins = []
        for i in comp.get("inputs", []):
            src = out[tuple(i["from"])]
            df = src.copy()
            if i.get("map"):
                keep = [a for a, _ in i["map"] if a in df.columns]
                df = df[keep].rename(columns={a: b for a, b in i["map"]}) if comp.get("project", False) else df
            ins.append(df)
        fn = _DF.get(kind)
        if fn is None:
            raise SsisCaveat(f"{task}: data flow component {comp['name']} ({kind}) is not translated")
        res = fn(ctx, task, comp, ins)
        for oname, frame in res.items():
            out[(comp["name"], oname)] = frame
        ctx.log(f"{task}: {comp['name']}: " + ", ".join(f"{k} {len(v)} row(s)" for k, v in res.items()) if res else f"{task}: {comp['name']}: done")
    return out


def _df_sql_source(ctx, task, c, ins):
    import pandas as pd
    import sqlalchemy as sa
    cols = c["columns"]                 # [(source column, output column, dtype)]
    if dry_run():
        ctx.log(f"[dry run] {task}: {c['name']} reads {c.get('sql') or c.get('table') or c.get('variable')}")
        return {c["output"]: _frame([], [o for _, o, _ in cols])}
    if c["mode"] == "table":
        sql = f"SELECT * FROM {c['table']}"
    elif c["mode"] == "table_var":
        sql = f"SELECT * FROM {ctx.v(c['variable'])}"
    elif c["mode"] == "sql_var":
        sql = ctx.v(c["variable"])
    else:
        sql = c["sql"]
    text, nq = _qmark_to_named(sql)
    vals = [ctx.v(v) for v in c.get("params", [])]
    if nq and nq != len(vals):
        raise SsisError(f"{task}: {c['name']}: {nq} parameter marker(s) and {len(vals)} mapped parameter(s)")
    with ctx.engine(c["conn"]).connect() as cx:
        df = pd.read_sql(sa.text(text), cx, params={f"p{i}": vals[i] for i in range(nq)} if nq else None)
    lower = {k.lower(): k for k in df.columns}
    missing = [s for s, _, _ in cols if s.lower() not in lower]
    if missing:
        raise SsisError(f"{task}: {c['name']}: the source returned no column(s) {missing}")
    df = df[[lower[s.lower()] for s, _, _ in cols]]
    df.columns = [o for _, o, _ in cols]
    ctx.stats["rows_read"] += len(df)
    return {c["output"]: df.astype(object).where(df.notna(), None)}


def _df_flat_source(ctx, task, c, ins):
    import pandas as pd
    cols = c["columns"]                 # [(file column, output column, dtype, length, scale)]
    path = ctx.path(c["conn"])
    names = [x["name"] for x in c["file_columns"]]
    if dry_run() and not os.path.exists(path):
        ctx.log(f"[dry run] {task}: {c['name']} reads {path} (not found; empty)")
        return {c["output"]: _frame([], [o for _, o, *_ in cols])}
    if not os.path.exists(path):
        raise SsisError(f"{task}: {c['name']}: file {path} does not exist")
    fmt = c.get("format", "Delimited")
    enc = _encoding(c.get("codepage"), c.get("unicode"))
    skip = int(c.get("header_rows_to_skip") or 0)
    if fmt in ("FixedWidth", "RaggedRight"):
        widths = [x.get("column_width") or x.get("width") for x in c["file_columns"]]
        df = pd.read_fwf(path, widths=widths, names=names, dtype=str, header=None, encoding=enc, skiprows=skip + (1 if c.get("header") else 0),
                         keep_default_na=False)
    else:
        delim = c["file_columns"][0]["delimiter"] if c["file_columns"] else ","
        qual = c.get("qualifier") or None
        with open(path, encoding=enc, newline="") as fh:
            import csv
            for _ in range(skip):
                fh.readline()
            rdr = csv.reader(fh, delimiter=delim, quotechar=qual or "\0", quoting=csv.QUOTE_MINIMAL if qual else csv.QUOTE_NONE)
            rows = list(rdr)
        if c.get("header") and rows:
            rows = rows[1:]
        rows = rows[int(c.get("data_rows_to_skip") or 0):]
        short = 0
        for n, r in enumerate(rows, 1):
            if len(r) < len(names) and c.get("short_rows"):
                r.extend([""] * (len(names) - len(r)))
                short += 1
            if len(r) != len(names):
                raise SsisError(f"{task}: {c['name']}: data row {n} has {len(r)} column(s), the connection declares {len(names)}")
        if short:
            ctx.log(f"{task}: {c['name']}: {short} row(s) end before the last column; the missing columns are empty")
        df = pd.DataFrame(rows, columns=names, dtype=object)
    out = pd.DataFrame(index=df.index)
    for src, o, dtype, length, scale in cols:
        s = df[src]
        if not c.get("retain_nulls"):
            default = "" if (dtype or "").lower() in ("wstr", "str", "") else ("0" if (dtype or "").lower() not in ("date", "dbtimestamp", "dbdate", "bool") else None)
            s = s.map(lambda x, d=default: d if x == "" else x)
        else:
            s = s.map(lambda x: None if x == "" else x)
        out[o] = cast_series(s, dtype, 0, scale)
    ctx.stats["rows_read"] += len(out)
    return {c["output"]: out}


def _df_excel_source(ctx, task, c, ins):
    import pandas as pd
    path = ctx.path(c["conn"])
    cols = c["columns"]
    if dry_run() and not os.path.exists(path):
        ctx.log(f"[dry run] {task}: {c['name']} reads {path} (not found; empty)")
        return {c["output"]: _frame([], [o for _, o, _ in cols])}
    sheet = c["sheet"].rstrip("$").strip("'[]")
    df = pd.read_excel(path, sheet_name=sheet, header=0 if c.get("header", True) else None, dtype=object)
    if not c.get("header", True):
        df.columns = [f"F{i + 1}" for i in range(len(df.columns))]
    df = df[[s for s, _, _ in cols]]
    df.columns = [o for _, o, _ in cols]
    ctx.stats["rows_read"] += len(df)
    return {c["output"]: df.astype(object).where(df.notna(), None)}


def _df_derived(ctx, task, c, ins):
    df = ins[0]
    rows = list(_records(df))
    cols = list(df.columns)
    out_rows = []
    for r in rows:
        new = dict(r)
        for item in c["items"]:          # every expression sees the input row, not its siblings' results
            new[item["name"]] = item["fn"](r, ctx)
        out_rows.append(new)
    for item in c["items"]:
        if item["name"] not in cols:
            cols.append(item["name"])
    res = _frame(out_rows, cols)
    for item in c["items"]:
        if item.get("dtype"):
            res[item["name"]] = cast_series(res[item["name"]], item["dtype"], item.get("length", 0), item.get("scale", 0))
    return {c["output"]: res}


def _df_split(ctx, task, c, ins):
    df = ins[0]
    buckets = {o["name"]: [] for o in c["conditions"]}
    buckets[c["default"]] = []
    for r in _records(df):
        for cond in c["conditions"]:
            v = cond["fn"](r, ctx)
            if v is None:
                raise SsisError(f"{task}: {c['name']}: condition for {cond['name']!r} evaluated to NULL")
            if v:
                buckets[cond["name"]].append(r)
                break
        else:
            buckets[c["default"]].append(r)
    return {k: _frame(v, list(df.columns)) for k, v in buckets.items()}


def _reference(ctx, task, c):
    import pandas as pd
    import sqlalchemy as sa
    if dry_run():
        return pd.DataFrame(columns=[r for _, r in c["joins"]] + [r for r, _ in c["copies"]])
    with ctx.engine(c["conn"]).connect() as cx:
        text, nq = _qmark_to_named(c["sql"])
        ref = pd.read_sql(sa.text(text), cx)
    return ref


def _df_lookup(ctx, task, c, ins):
    """Full-cache lookup: equality on the join columns (case-sensitive, NULL never matches), first reference row per key."""
    import pandas as pd
    df = ins[0]
    ref = _reference(ctx, task, c)
    lower = {k.lower(): k for k in ref.columns}
    jk = [lower.get(r.lower(), r) for _, r in c["joins"]]
    cp = [lower.get(r.lower(), r) for r, _ in c["copies"]]
    ref = ref[jk + [x for x in cp if x not in jk]].drop_duplicates(subset=jk, keep="first")
    index = {tuple(row[:len(jk)]): row[len(jk):] for row in ref.itertuples(index=False, name=None)}
    extra = [x for x in cp if x not in jk]
    match, nomatch = [], []
    for r in _records(df):
        key = tuple(r[i] for i, _ in c["joins"])
        hit = None if any(k is None for k in key) else index.get(key)
        if hit is None:
            nomatch.append(r)
            continue
        full = dict(zip(jk, key)); full.update(dict(zip(extra, hit)))
        new = dict(r)
        for (rcol, oname), col in zip(c["copies"], cp):
            new[oname] = full.get(col)
        match.append(new)
    cols = list(df.columns) + [o for _, o in c["copies"] if o not in df.columns]
    if nomatch and c["no_match"] == "fail":
        raise SsisError(f"{task}: {c['name']}: row yielded no match during lookup ({len(nomatch)} row(s))")
    if c["no_match"] == "ignore":
        match += [{**r, **{o: None for _, o in c["copies"]}} for r in nomatch]
        nomatch = []
    res = {c["match_output"]: _frame(match, cols)}
    if c.get("nomatch_output"):
        res[c["nomatch_output"]] = _frame(nomatch, list(df.columns))
    return res


def _df_merge_join(ctx, task, c, ins):
    import pandas as pd
    left, right = ins[0].copy(), ins[1].copy()
    lk = [a for a, _ in c["keys"]]
    rk = [b for _, b in c["keys"]]
    how = {0: "outer", 1: "left", 2: "inner"}[c["join_type"]]
    if not c.get("nulls_equal", True):
        left = left.dropna(subset=lk) if how == "inner" else left
        right = right.dropna(subset=rk) if how == "inner" else right
    lsfx = left.add_prefix("__l__")
    rsfx = right.add_prefix("__r__")
    m = lsfx.merge(rsfx, how=how, left_on=["__l__" + k for k in lk], right_on=["__r__" + k for k in rk], sort=False)
    out = pd.DataFrame(index=m.index)
    for side, col, oname in c["columns"]:
        out[oname] = m[("__l__" if side == "left" else "__r__") + col]
    return {c["output"]: out.astype(object).where(out.notna(), None)}


def _df_union(ctx, task, c, ins):
    import pandas as pd
    frames = []
    for df, i in zip(ins, c["inputs"]):
        part = pd.DataFrame(index=df.index)
        mp = dict(i["map"])
        for col in c["columns"]:
            src = next((a for a, b in mp.items() if b == col), None)
            part[col] = df[src] if src in df.columns else None
        frames.append(part)
    res = pd.concat(frames, ignore_index=True) if frames else _frame([], c["columns"])
    return {c["output"]: res.astype(object).where(res.notna(), None)}


def _df_aggregate(ctx, task, c, ins):
    import pandas as pd
    df = ins[0]
    keys = [s for op, s, _ in c["items"] if op == "group"]
    rows = []
    groups = [((), df)] if not keys else list(df.groupby(keys, dropna=False, sort=False))
    for gk, g in groups:
        gk = gk if isinstance(gk, tuple) else (gk,)
        row, ki = {}, 0
        for op, src, oname in c["items"]:
            if op == "group":
                row[oname] = gk[ki]; ki += 1
                continue
            s = g[src] if src else None
            vals = [] if s is None else [v for v in s if v is not None and not (isinstance(v, float) and math.isnan(v))]
            row[oname] = {"count": lambda: len(vals), "countall": lambda: len(g), "countdistinct": lambda: len(set(vals)),
                          "sum": lambda: sum(vals) if vals else None, "avg": lambda: (sum(vals) / len(vals)) if vals else None,
                          "min": lambda: min(vals) if vals else None, "max": lambda: max(vals) if vals else None}[op]()
        rows.append(row)
    if not keys and df.empty:
        rows = [{o: (0 if op in ("count", "countall", "countdistinct") else None) for op, _, o in c["items"]}]
    return {c["output"]: _frame(rows, [o for _, _, o in c["items"]])}


def _df_sort(ctx, task, c, ins):
    df = ins[0]
    keys = sorted(c["keys"], key=lambda k: k[2])
    res = df.sort_values([k[0] for k in keys], ascending=[k[1] for k in keys], kind="stable", na_position="first") if keys else df
    if c.get("dedupe"):
        res = res.drop_duplicates(subset=[k[0] for k in keys], keep="first")
    keep = c.get("columns") or list(res.columns)
    return {c["output"]: res[[k for k in keep if k in res.columns]].reset_index(drop=True)}


def _df_convert(ctx, task, c, ins):
    df = ins[0].copy()
    for src, oname, dtype, length, scale in c["items"]:
        df[oname] = cast_series(df[src], dtype, length, scale)
    return {c["output"]: df}


def _df_multicast(ctx, task, c, ins):
    return {o: ins[0].copy() for o in c["outputs"]}


def _df_rowcount(ctx, task, c, ins):
    ctx.set(c["variable"], len(ins[0]))
    return {c["output"]: ins[0]}


def _df_oledb_command(ctx, task, c, ins):
    import sqlalchemy as sa
    df = ins[0]
    if dry_run():
        ctx.log(f"[dry run] {task}: {c['name']} would run {c['sql'][:200]} for {len(df)} row(s)")
        return {c["output"]: df}
    text, nq = _qmark_to_named(c["sql"])
    with ctx.engine(c["conn"]).begin() as cx:
        for r in _records(df):
            cx.execute(sa.text(text), {f"p{i}": r[col] for i, col in enumerate(c["params"])})
    return {c["output"]: df}


def _df_scd(ctx, task, c, ins):
    """Slowly Changing Dimension: split incoming rows by comparing them with the current dimension rows (SqlCommand) on the business keys."""
    import pandas as pd
    import sqlalchemy as sa
    df = ins[0]
    if dry_run():
        cur = pd.DataFrame(columns=[d for _, d in c["keys"]])
    else:
        with ctx.engine(c["conn"]).connect() as cx:
            cur = pd.read_sql(sa.text(c["sql"]), cx)
    lower = {k.lower(): k for k in cur.columns}
    index = {}
    for r in _records(cur):
        index.setdefault(tuple(r[lower[d.lower()]] for _, d in c["keys"]), r)
    outs = {name: [] for name in c["outputs"].values() if name}
    for r in _records(df):
        hit = index.get(tuple(r[i] for i, _ in c["keys"]))
        if hit is None:
            if c["outputs"].get("new"):
                outs[c["outputs"]["new"]].append(r)
            continue

        def changed(pairs):
            return any(r[i] != hit[lower[d.lower()]] for i, d in pairs)
        if changed(c["fixed"]):
            if c.get("fail_on_fixed"):
                raise SsisError(f"{task}: {c['name']}: a fixed attribute changed")
            if c["outputs"].get("fixed"):
                outs[c["outputs"]["fixed"]].append(r)
            continue
        if changed(c["historical"]) and c["outputs"].get("historical"):
            outs[c["outputs"]["historical"]].append(r)
        elif changed(c["changing"]) and c["outputs"].get("changing"):
            outs[c["outputs"]["changing"]].append(r)
        elif c["outputs"].get("unchanged"):
            outs[c["outputs"]["unchanged"]].append(r)
    return {k: _frame(v, list(df.columns)) for k, v in outs.items()}


def _df_sql_dest(ctx, task, c, ins):
    df = ins[0]
    mp = c["map"]                       # [(input column, destination column)]
    frame = df[[a for a, _ in mp]].copy()
    frame.columns = [b for _, b in mp]
    table = ctx.v(c["variable"]) if c.get("variable") else c["table"]
    if dry_run():
        ctx.log(f"[dry run] {task}: {c['name']} would insert {len(frame)} row(s) into {table}")
        return {}
    schema, name = _split_table(table)
    eng = ctx.engine(c["conn"])
    if eng.dialect.name == "sqlite":        # the sqlite3 driver binds no Decimal (SQL Server's numeric); store it as a float there
        from decimal import Decimal
        for col in frame.columns:
            if frame[col].map(lambda x: isinstance(x, Decimal)).any():
                frame[col] = frame[col].map(lambda x: float(x) if isinstance(x, Decimal) else x)
    with eng.begin() as cx:
        frame.to_sql(name, cx, schema=schema, if_exists="append", index=False, chunksize=int(c.get("batch") or 0) or None)
    ctx.stats["rows_written"] += len(frame)
    return {}


def _df_flat_dest(ctx, task, c, ins):
    import csv
    df = ins[0]
    path = ctx.path(c["conn"])
    if dry_run():
        ctx.log(f"[dry run] {task}: {c['name']} would write {len(df)} row(s) to {path}")
        return {}
    mode = "w" if c.get("overwrite", True) or not os.path.exists(path) else "a"
    fcols = [x["name"] for x in c["file_columns"]]
    mp = dict((b, a) for a, b in c["map"])
    delim = c["file_columns"][0]["delimiter"] if c["file_columns"] else ","
    qual = c.get("qualifier") or None
    with open(path, mode, encoding=_encoding(c.get("codepage"), c.get("unicode")), newline="") as fh:
        w = csv.writer(fh, delimiter=delim, quotechar=qual or '"', quoting=csv.QUOTE_ALL if qual else csv.QUOTE_NONE, escapechar=None if qual else "\\",
                       lineterminator=c.get("row_delimiter") or "\r\n")
        if c.get("header") and mode == "w":
            w.writerow(fcols)
        for r in _records(df):
            w.writerow(["" if r.get(mp.get(f)) is None else fx._to_str(r.get(mp.get(f))) for f in fcols])
    ctx.stats["rows_written"] += len(df)
    return {}


def _df_excel_dest(ctx, task, c, ins):
    import pandas as pd
    df = ins[0]
    path = ctx.path(c["conn"])
    frame = df[[a for a, _ in c["map"]]].copy()
    frame.columns = [b for _, b in c["map"]]
    if dry_run():
        ctx.log(f"[dry run] {task}: {c['name']} would append {len(frame)} row(s) to {path} [{c['sheet']}]")
        return {}
    sheet = c["sheet"].rstrip("$").strip("'[]")
    if os.path.exists(path):
        try:
            old = pd.read_excel(path, sheet_name=sheet, dtype=object)
            frame = pd.concat([old, frame], ignore_index=True)
        except ValueError:
            pass
        with pd.ExcelWriter(path, engine="openpyxl", mode="a", if_sheet_exists="replace") as xw:
            frame.to_excel(xw, sheet_name=sheet, index=False)
    else:
        frame.to_excel(path, sheet_name=sheet, index=False)
    ctx.stats["rows_written"] += len(df)
    return {}


_DF = {"sql_source": _df_sql_source, "flat_source": _df_flat_source, "excel_source": _df_excel_source, "derived": _df_derived, "split": _df_split,
       "lookup": _df_lookup, "merge_join": _df_merge_join, "union": _df_union, "aggregate": _df_aggregate, "sort": _df_sort, "convert": _df_convert,
       "multicast": _df_multicast, "rowcount": _df_rowcount, "oledb_command": _df_oledb_command, "scd": _df_scd, "sql_dest": _df_sql_dest,
       "flat_dest": _df_flat_dest, "excel_dest": _df_excel_dest}


# ======================================================================= dataframe_transform_chain callables

def chain_frame(ctx, task, spec, df):
    """A translated Derived Column / Data Conversion / Aggregate run on a dataframe_transform_chain step's frame (the step's `callable`)."""
    import pandas as pd
    src = df.astype(object).where(df.notna(), None) if len(df) else df.astype(object)
    res = _DF[spec["kind"]](ctx, task, spec, [src.reset_index(drop=True)])[spec["output"]]
    ctx.log(f"{task}: {spec['name']}: {len(res)} row(s)")
    return res if isinstance(res, pd.DataFrame) else pd.DataFrame(res)


def chain_mask(ctx, task, comp, output, fn, df):
    """A translated Conditional Split condition as a dataframe_transform_chain case callable: one bool per row; a NULL result fails, as in SSIS."""
    import pandas as pd
    out = []
    for r in _records(df):
        v = fn(r, ctx)
        if v is None:
            raise SsisError(f"{task}: {comp}: condition for {output!r} evaluated to NULL")
        out.append(bool(v))
    return pd.Series(out, index=df.index, dtype=bool)
