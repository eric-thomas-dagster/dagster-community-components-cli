#!/usr/bin/env python3
"""Static-first extraction: read DAG files WITHOUT running them (Python `ast` only; Airflow and the DAG code are never imported) and write the same IR schema `airflow_ir.py` writes.

    python3 static_ir.py <dags_folder> [<dags_folder> ...] --out ir.json [--airflow-major 2|3]

This is the DEFAULT extraction, because executing a customer's DAG files runs their top-level code, `Variable.get` calls and hooks, and a DAG may touch production data.
The pipeline is  inventory.py -> static_ir.py -> convert_ir.py.  What a literal reading cannot decide is never guessed: the DAG is left out of `dags` and listed under
`needs_execution` with the reason (a loop or factory over non-literal input, a non-literal argument, a callable or helper defined where this reader cannot see it, a .map()/.zip() mapping input,
a looped or mapped task group, Cosmos, an @asset function, a Timetable object, ...). Sensors, mapped tasks, setup/teardown, assets, task groups, same-repo helpers and gusty/dag-factory YAML are read.. For those DAGs, and only those, the opt-in fallback is `airflow_ir.py --execute` (inside the execution guard,
ideally in a container with no network and no credentials), and its IR is merged in with `--merge-runtime`.

Per DAG, `static.status` is `complete` (every task, operator, edge, schedule and argument was read from literals), `partial` (read, with notes that do not change what converts: a
callback known only by name, template fields assumed from the argument types) or `needs_execution` (not in `dags`; see `needs_execution`). Task and DAG fields not recorded here carry
the IR's defaults. Airflow 2 and 3 differ in two defaults the DAG file does not state (`catchup` and the timetable class of a cron string); pass `--airflow-major` (default 2).

What this does not do: follow helper imports deeper than 4 calls, import anything, evaluate anything with side effects, or honour `.airflowignore`.
"""

import argparse
import ast
import datetime as _dt
import json
import os
import re
import sys
import textwrap
from pathlib import Path
from typing import Any

BASE_PARAMS = {
    "task_id", "owner", "email", "email_on_retry", "email_on_failure", "retries", "retry_delay", "retry_exponential_backoff", "max_retry_delay", "start_date", "end_date", "depends_on_past",
    "ignore_first_depends_on_past", "wait_for_past_depends_before_skipping", "wait_for_downstream", "dag", "params", "default_args", "priority_weight", "weight_rule", "queue", "pool", "pool_slots", "sla",
    "execution_timeout", "on_execute_callback", "on_failure_callback", "on_success_callback", "on_retry_callback", "on_skipped_callback", "pre_execute", "post_execute", "trigger_rule", "resources",
    "run_as_user", "task_concurrency", "map_index_template", "max_active_tis_per_dag", "max_active_tis_per_dagrun", "executor", "executor_config", "do_xcom_push", "multiple_outputs", "inlets", "outlets",
    "task_group", "doc", "doc_md", "doc_json", "doc_yaml", "doc_rst", "task_display_name", "allow_nested_operators", "logger_name", "self", "args", "kwargs"}
SENSOR_PARAMS = ("poke_interval", "timeout", "mode", "soft_fail", "exponential_backoff", "silent_fail", "never_fail", "max_wait")
SENSOR_DEFAULTS = {"poke_interval": 60.0, "timeout": 604800.0, "mode": "poke", "soft_fail": False, "exponential_backoff": False, "silent_fail": False, "never_fail": False}      # BaseSensorOperator's
CLOCK_SENSORS = ("TimeSensor", "TimeSensorAsync")                                               # their target is made from today's date in the DAG's time zone when the DAG is parsed
CALLBACKS = ("on_failure_callback", "on_success_callback", "on_retry_callback", "on_skipped_callback", "on_execute_callback")
COSMETIC = {"doc", "doc_md", "doc_json", "doc_yaml", "doc_rst", "dag_display_name", "task_display_name", "owner_links", "email", "access_control", "max_active_tasks_per_dag"}
PRESETS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@quarterly": "0 0 1 */3 *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@midnight": "0 0 * * *"}
DECORATORS = {"task": "_PythonDecoratedOperator", "task.python": "_PythonDecoratedOperator", "task.bash": "_BashDecoratedOperator", "task.branch": "_BranchPythonDecoratedOperator",
              "task.short_circuit": "_ShortCircuitDecoratedOperator", "task.virtualenv": "_PythonVirtualenvDecoratedOperator", "task.external_python": "_PythonExternalDecoratedOperator",
              "task.kubernetes": "_KubernetesDecoratedOperator", "task.sensor": "DecoratedSensorOperator"}
DECORATOR_MODULES = {"_PythonDecoratedOperator": "airflow.decorators.python", "_BashDecoratedOperator": "airflow.decorators.bash", "_BranchPythonDecoratedOperator": "airflow.decorators.branch_python",
                     "_ShortCircuitDecoratedOperator": "airflow.decorators.short_circuit", "_PythonVirtualenvDecoratedOperator": "airflow.decorators.python_virtualenv",
                     "_PythonExternalDecoratedOperator": "airflow.decorators.external_python", "_KubernetesDecoratedOperator": "airflow.providers.cncf.kubernetes.decorators.kubernetes", "DecoratedSensorOperator": "airflow.decorators.sensor"}
TEMPLATE_EXTS = (".sql", ".hql", ".sh", ".bash")             # .hql: HiveOperator's template_ext
EXPAND = True                                                                                   # bounded static expansion (loops, comprehensions, factories, dag-factory YAML); False reads only what is written once
MAX_EXPANSION = 500                                                                              # loop iterations / comprehension items per DAG: past this, execute instead
FACTORY_MODULES = ("dagfactory", "dag_factory", "gusty", "cosmos.airflow")                    # YAML-generated DAGs: the DAGs exist only after the library has read the YAML


_READERS: dict[tuple[str, str, int], "FileReader"] = {}                                       # parsed same-repo helper modules, per extraction

MAX_INLINE_DEPTH = 4                                                                            # helper calls followed inside helper calls


class _TaskRef:
    """Stands for a task or group bound to a name, in the one place a condition asks about it (`if prev is not None:`, `if prev:`)."""


_TASKREF = _TaskRef()


def _simple_bindings(s: ast.AST) -> list[tuple[str, ast.AST]]:
    """The (name, value node) pairs a module-level statement binds plainly: `X = v`, `A = B = v`, `A, B = v1, v2` (same length), `X: T = v`."""
    if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name) and s.value is not None:
        return [(s.target.id, s.value)]
    if not isinstance(s, ast.Assign):
        return []
    out: list[tuple[str, ast.AST]] = []
    for t in s.targets:
        if isinstance(t, ast.Name):
            out.append((t.id, s.value))
        elif isinstance(t, (ast.Tuple, ast.List)) and isinstance(s.value, (ast.Tuple, ast.List)) and len(t.elts) == len(s.value.elts) \
                and all(isinstance(x, ast.Name) for x in t.elts) and not any(isinstance(x, ast.Starred) for x in s.value.elts):
            out += [(x.id, v) for x, v in zip(t.elts, s.value.elts)]       # type: ignore[attr-defined]
    return out


class Unresolved(Exception):
    """A value or construct a literal reading cannot decide."""


class NeedsExecution(Exception):
    pass


# ---- values -------------------------------------------------------------------------------------------------------------------------------------------
def dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        b = dotted(node.value)
        return f"{b}.{node.attr}" if b else None
    return None


def fmt_dt(d: _dt.datetime) -> str:
    return (d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)).isoformat()


class Resolver:
    """Evaluates the literal shapes (constants, containers, timedelta/datetime, names bound to literals) in a scope; anything else raises Unresolved naming why."""

    def __init__(self, env: dict[str, Any], imports: dict[str, str]) -> None:
        self.env, self.imports = env, imports

    def _call_name(self, n: ast.Call) -> str:
        d = dotted(n.func) or ""
        head, _, rest = d.partition(".")
        return (self.imports.get(head, head) + ("." + rest if rest else "")) if d else ""

    def value(self, n: ast.AST) -> Any:
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.JoinedStr):
            out = ""
            for p in n.values:
                if isinstance(p, ast.Constant):
                    out += str(p.value)
                elif isinstance(p, ast.FormattedValue) and p.format_spec is None and p.conversion == -1:
                    v = self.value(p.value)
                    if isinstance(v, (dict, list)):
                        raise Unresolved("f-string over a container")
                    out += str(v)
                else:
                    raise Unresolved("f-string with a format spec")
            return out
        if isinstance(n, (ast.List, ast.Tuple)):
            return [self.value(x) for x in n.elts]
        if isinstance(n, ast.Set):
            return sorted((self.value(x) for x in n.elts), key=lambda x: json.dumps(x, sort_keys=True, default=str))
        if isinstance(n, ast.Dict):
            if any(k is None for k in n.keys):
                raise Unresolved("dict unpacking")
            return {str(self.value(k)): self.value(v) for k, v in zip(n.keys, n.values)}
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            v = self.value(n.operand)
            if isinstance(v, (int, float)):
                return -v
        if isinstance(n, ast.BinOp):
            a, b = self.value(n.left), self.value(n.right)
            if isinstance(n.op, (ast.BitAnd, ast.BitOr)) and all(isinstance(x, dict) and ("asset_obj" in x or "asset_cond" in x) for x in (a, b)):         # `asset_a & asset_b` / `asset_a | asset_b`
                op_ = "and" if isinstance(n.op, ast.BitAnd) else "or"
                left = a["asset_cond"]["items"] if "asset_cond" in a and a["asset_cond"]["op"] == op_ else [a]          # Airflow's AssetAll/AssetAny.__and__/__or__ extend their own list
                return {"asset_cond": {"op": op_, "items": [*left, b]}}
            if isinstance(n.op, ast.Add) and type(a) is type(b) and isinstance(a, (str, list)):
                return a + b
            if isinstance(n.op, ast.Mod) and isinstance(a, str):
                try:
                    return a % (tuple(b) if isinstance(b, list) else b)
                except (TypeError, ValueError, KeyError) as e:
                    raise Unresolved(f"% formatting: {e}") from e
            if isinstance(n.op, (ast.Mult, ast.Add, ast.Sub, ast.Div, ast.FloorDiv)) and isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                return {ast.Mult: lambda: a * b, ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Div: lambda: a / b, ast.FloorDiv: lambda: a // b}[type(n.op)]()
            raise Unresolved("an expression the reader does not evaluate")
        if isinstance(n, ast.Name):
            if n.id in self.env:
                return self.env[n.id]
            raise Unresolved(f"name {n.id} is not a literal in this file")
        if isinstance(n, ast.Subscript):
            base, idx = self.value(n.value), self.value(n.slice)
            try:
                return base[idx if not isinstance(base, dict) else str(idx)]
            except (KeyError, IndexError, TypeError) as e:
                raise Unresolved(f"subscript: {e}") from e
        if isinstance(n, ast.IfExp):
            return self.value(n.body) if self.cond(n.test) else self.value(n.orelse)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("format", "get", "lower", "upper", "replace", "strip", "join", "title") and (n.func.attr == "format" or not n.keywords):
            m = n.func.attr
            if m == "format":
                base = self.value(n.func.value)
                if not isinstance(base, str):
                    raise Unresolved(".format on a non-string")
                try:
                    return base.format(*[self.value(a) for a in n.args], **{k.arg: self.value(k.value) for k in n.keywords if k.arg})
                except (KeyError, IndexError, ValueError) as e:
                    raise Unresolved(f".format: {e}") from e
            if m in ("get", "lower", "upper", "replace", "strip", "join", "title"):
                base = self.value(n.func.value)
                args = [self.value(a) for a in n.args]
                if m == "get" and isinstance(base, dict) and args:
                    return base.get(str(args[0]), args[1] if len(args) > 1 else None)
                if isinstance(base, str) and m in ("lower", "upper", "strip", "title"):
                    return getattr(base, m)()
                if isinstance(base, str) and m == "replace" and len(args) == 2:
                    return base.replace(*args)
                if isinstance(base, str) and m == "join" and args and isinstance(args[0], list) and all(isinstance(x, str) for x in args[0]):
                    return base.join(args[0])
            raise Unresolved(f"method .{m}(...) on a value")
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("str", "int", "len", "float", "bool") and len(n.args) == 1 and not n.keywords:
            v = self.value(n.args[0])
            try:
                return {"str": str, "int": int, "len": len, "float": float, "bool": bool}[n.func.id](v)
            except (TypeError, ValueError) as e:
                raise Unresolved(f"{n.func.id}(): {e}") from e
        if isinstance(n, ast.Call):
            nm = self._call_name(n)
            kw = {k.arg: k.value for k in n.keywords if k.arg}
            tail_ = nm.rsplit(".", 1)[-1]
            if nm.startswith("airflow") and tail_ in ("Asset", "Dataset") and len(n.args) <= 2 and not any(k.arg is None for k in n.keywords):
                pos = [self.value(a) for a in n.args]
                name_ = self.value(kw["name"]) if "name" in kw else None
                uri_ = self.value(kw["uri"]) if "uri" in kw else None
                if tail_ == "Dataset" and pos:                                      # Airflow 2's Dataset(uri, extra=None)
                    uri_ = pos[0] if uri_ is None else uri_
                    extra_ = pos[1] if len(pos) > 1 else None
                else:
                    name_ = pos[0] if pos and name_ is None else name_
                    uri_ = pos[1] if len(pos) > 1 and uri_ is None else uri_
                    extra_ = None
                if "extra" in kw:
                    extra_ = self.value(kw["extra"])
                if not isinstance(name_ or uri_, str):
                    raise Unresolved("Asset without a literal name or uri")
                if "watchers" in kw:
                    raise Unresolved("Asset with watchers (event sources started by Airflow's triggerer)")
                return {"asset_obj": {"cls": tail_, "name": (name_ or uri_) if tail_ == "Asset" else None, "uri": uri_ or name_, "extra": extra_ if isinstance(extra_, dict) else {}}}
            if nm.startswith("airflow") and tail_ in ("AssetAlias", "DatasetAlias") and len(n.args) + len(kw) == 1:
                v_ = self.value(n.args[0] if n.args else next(iter(kw.values())))
                if isinstance(v_, str):
                    return {"asset_alias": v_}
            if nm.startswith("airflow") and tail_ in ("AssetAll", "AssetAny", "DatasetAll", "DatasetAny") and n.args and not kw:
                items = [self.value(a) for a in n.args]
                if all(isinstance(x, dict) and ("asset_obj" in x or "asset_cond" in x) for x in items):
                    return {"asset_cond": {"op": "and" if tail_.endswith("All") else "or", "items": items}}
            if nm.startswith("airflow") and tail_ in ("CronTriggerTimetable", "CronDataIntervalTimetable") and len(n.args) == 1 and not (set(kw) - {"timezone"}):
                cron_, tz_ = self.value(n.args[0]), self.value(kw["timezone"]) if "timezone" in kw else "UTC"
                if isinstance(cron_, str) and tz_ in ("UTC", "Etc/UTC"):
                    return {"timetable_obj": {"cls": tail_, "cron": PRESETS.get(cron_, cron_)}}
            if nm.startswith("airflow") and tail_ in ("AssetOrTimeSchedule", "DatasetOrTimeSchedule") and not n.args and set(kw) == {"timetable", ("assets" if tail_ == "AssetOrTimeSchedule" else "datasets")}:
                tt_, as_ = self.value(kw["timetable"]), self.value(kw["assets" if tail_ == "AssetOrTimeSchedule" else "datasets"])
                if isinstance(tt_, dict) and "timetable_obj" in tt_:
                    return {"asset_or_time": {"cls": tail_, "cron": tt_["timetable_obj"]["cron"], "assets": as_}}
            if (nm.endswith("timedelta") or nm in ("pendulum.duration", "pendulum.Duration")) and not n.args:       # pendulum's Duration is a timedelta subclass
                try:
                    return {"seconds": _dt.timedelta(**{k: self.value(v) for k, v in kw.items()}).total_seconds()}
                except TypeError as e:
                    raise Unresolved(f"timedelta: {e}") from e
            if nm.endswith(("datetime.datetime", "datetime", "pendulum.datetime", "pendulum.DateTime")) and n.args and all(isinstance(a, ast.Constant) for a in n.args):
                tz = kw.get("tz") or kw.get("tzinfo")
                zone: Any = _dt.timezone.utc
                if tz is not None:
                    tn = None
                    if isinstance(tz, ast.Constant) and isinstance(tz.value, str):
                        tn = tz.value
                    elif isinstance(tz, ast.Call) and (self._call_name(tz).endswith(("pendulum.timezone", "pendulum.tz.timezone", "timezone.timezone", "ZoneInfo", "pytz.timezone"))) and tz.args and isinstance(tz.args[0], ast.Constant):
                        tn = tz.args[0].value
                    elif (dotted(tz) or "").endswith(("utc", "UTC")):
                        tn = "UTC"
                    else:                                           # `LOCAL_TZ = pendulum.timezone("Europe/Istanbul")` bound earlier in the file
                        try:
                            tv = self.value(tz)
                            tn = tv["tz"] if isinstance(tv, dict) and "tz" in tv else tv if isinstance(tv, str) else None
                        except Unresolved:
                            tn = None
                    if tn is None:
                        raise Unresolved("datetime with a time zone the reader cannot name")
                    if tn.upper() != "UTC":
                        try:
                            from zoneinfo import ZoneInfo
                            zone = ZoneInfo(tn)
                        except Exception as e:                       # noqa: BLE001
                            raise Unresolved(f"time zone {tn}") from e
                try:
                    return {"datetime": _dt.datetime(*[a.value for a in n.args], tzinfo=zone).isoformat()}
                except (TypeError, ValueError) as e:
                    raise Unresolved(f"datetime: {e}") from e
            if nm.endswith(("pendulum.timezone", "pendulum.tz.timezone", "ZoneInfo", "pytz.timezone", "dateutil.tz.gettz", "tz.gettz")) and len(n.args) == 1 and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                return {"tz": n.args[0].value}
            if nm.endswith("days_ago") and len(n.args) == 1 and isinstance(n.args[0], ast.Constant):
                return {"relative": f"days_ago({n.args[0].value})"}
            if nm.endswith(("Variable.get", "environ.get", "getenv", "Variable.get", "get_current_context", "now", "utcnow", "today")) or "Variable" in nm or "environ" in nm:
                raise Unresolved(f"{nm}(...) is a runtime lookup")
            raise Unresolved(f"call to {nm or 'a function'}(...)")
        if isinstance(n, ast.Attribute):
            d = dotted(n) or ""
            head = d.split(".")[0]
            full = self.imports.get(head, head) + d[len(head):]
            if full.endswith(tuple(f"TriggerRule.{x}" for x in ("ALL_SUCCESS", "ALL_FAILED", "ALL_DONE", "ALL_DONE_MIN_ONE_SUCCESS", "ONE_SUCCESS", "ONE_FAILED", "ONE_DONE", "NONE_FAILED", "NONE_SKIPPED", "NONE_FAILED_MIN_ONE_SUCCESS", "NONE_FAILED_OR_SKIPPED", "ALWAYS", "ALL_SKIPPED"))):
                return n.attr.lower()
            if full.endswith(("timezone.utc", "UTC")):
                return "UTC"
            raise Unresolved(f"attribute {d}")
        raise Unresolved(f"{type(n).__name__} expression")


def _cond(self: Resolver, n: ast.AST) -> bool:
    """A condition the reader can decide from literals (comparisons, and/or/not, `in`); anything else raises Unresolved."""
    if isinstance(n, ast.BoolOp):
        vals = [self.cond(x) for x in n.values]
        return all(vals) if isinstance(n.op, ast.And) else any(vals)
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
        return not self.cond(n.operand)
    if isinstance(n, ast.Compare) and len(n.ops) == 1:
        a, b, op = self.value(n.left), self.value(n.comparators[0]), n.ops[0]
        table = {ast.Eq: lambda: a == b, ast.NotEq: lambda: a != b, ast.Lt: lambda: a < b, ast.Gt: lambda: a > b, ast.LtE: lambda: a <= b, ast.GtE: lambda: a >= b,
                 ast.In: lambda: a in b, ast.NotIn: lambda: a not in b, ast.Is: lambda: a is b, ast.IsNot: lambda: a is not b}
        if type(op) in table:
            try:
                return bool(table[type(op)]())
            except TypeError as e:
                raise Unresolved(f"comparison: {e}") from e
    return bool(self.value(n))


Resolver.cond = _cond                                  # type: ignore[attr-defined]


# ---- one DAG file --------------------------------------------------------------------------------------------------------------------------------------
CALLABLE_ARGS = ("response_check", "response_filter")          # function-valued HTTP operator arguments the converter can carry as source

class Task:
    def __init__(self, tid: str, ttype: str, module: str) -> None:
        self.tid, self.ttype, self.module = tid, ttype, module
        self.group: str | None = None
        self.args: dict[str, Any] = {}
        self.kwargs: dict[str, Any] = {}                      # BaseOperator-level settings as written
        self.callable: dict[str, Any] | None = None
        self.op_args: list[Any] = []
        self.op_kwargs: dict[str, Any] = {}
        self.upstream: set[str] = set()
        self.unresolved: dict[str, str] = {}
        self.callable_args: dict[str, str] = {}               # a function-valued operator argument (an HTTP response_check / response_filter): its name
        self.callable_arg_info: dict[str, Any] = {}           # ... and its source, as airflow_ir.py records them
        self.notes: list[str] = []
        self.line = 0
        self.sensor_kw: dict[str, Any] = {}                   # a sensor's polling settings as written (poke_interval, timeout, mode, ...)
        self.is_sensor = False
        self.is_setup = False
        self.is_teardown = False
        self.on_failure_fail_dagrun = False
        self.expand: dict[str, Any] | None = None             # a mapped task: the IR's `expand` block
        self.partial_kwargs: dict[str, Any] = {}              # a mapped classic operator's arguments that are not expanded
        self.outlets: list[str] = []                          # asset uris (or alias names) the task produces / reads
        self.outlet_assets: list[dict[str, str]] = []
        self.inlets: list[str] = []


class DagBuild:
    def __init__(self, dag_id: str, node: ast.AST) -> None:
        self.dag_id, self.node = dag_id, node
        self.kw: dict[str, Any] = {}
        self.default_args: dict[str, Any] = {}
        self.tasks: dict[str, Task] = {}
        self.groups: dict[str, dict[str, Any]] = {}          # group id -> {"parent", "prefix", "tasks": [ids]}
        self.reasons: list[str] = []                         # needs_execution reasons
        self.notes: list[str] = []
        self.counters: dict[str, int] = {}
        self.names: dict[str, Any] = {}                      # variable -> ("task", id) | ("group", id) | ("xcom", id) | ("list", [refs])
        self.expansions = 0
        self.var: str | None = None
        self.seen: set[int] = set()                          # task-creating calls the reader followed
        self.body: list[ast.stmt] = []
        self.expanded: list[str] = []                        # what was expanded statically: "loop x3", "factory create_dag(...)"
        self.inline_stack: list[str] = []                    # helper functions being followed (depth cap, recursion guard)
        self.line = getattr(node, "lineno", 0)


class FileReader:
    def __init__(self, path: Path, folder: Path, major: int, roots: list[Path]) -> None:
        self.path, self.folder, self.major, self.roots = path, folder, major, roots
        home = next((r for r in [folder, *roots] if within(path, r)), folder)           # a helper module read from an import root is inside the repository too
        bad = unreadable(path, home)
        if bad:
            raise ValueError(bad)
        self.text = path.read_text(encoding="utf-8", errors="replace")
        self.tree = ast.parse(self.text)
        self.rel = os.path.relpath(path, folder)
        self.imports: dict[str, str] = {}
        self.defs: dict[str, ast.FunctionDef] = {}
        self.module_env: dict[str, Any] = {}
        self.file_reasons: list[str] = []
        self.dags: list[DagBuild] = []
        self.lines = self.text.splitlines()
        self._collect_module()
        self.res = Resolver(self.module_env, self.imports)

    # -- module scope
    def _collect_module(self) -> None:
        for n in ast.walk(self.tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    self.imports[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
            elif isinstance(n, ast.ImportFrom) and (n.module or n.level):
                for a in n.names:
                    self.imports[a.asname or a.name] = f"{'.' * n.level}{n.module + '.' if n.module else ''}{a.name}"
        for s in self.tree.body:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.defs[s.name] = s                          # type: ignore[assignment]
        env: dict[str, Any] = {}
        self.module_nodes: dict[str, ast.AST] = {}
        self.factories: dict[str, ast.FunctionDef] = {}
        for s in self.tree.body:
            for nm_, node_ in _simple_bindings(s):
                self.module_nodes[nm_] = node_
        for s in self.tree.body:                               # constants bound to literals, in order (a later one may use an earlier one)
            for nm_, node_ in _simple_bindings(s):
                try:
                    env[nm_] = Resolver(env, self.imports).value(node_)
                except Unresolved:
                    env.pop(nm_, None)                         # a rebinding to something unreadable hides the earlier literal
        self.module_env = env

    def is_airflow_file(self) -> bool:
        low = self.text.lower()
        return "airflow" in low and ("dag" in low or "asset" in low)       # Airflow's safe-mode filter (3.x also accepts a file that only uses `asset`, as an @asset module does)

    # -- callables
    def source_of(self, fn: ast.AST) -> str:
        first = min([fn.lineno] + [d.lineno for d in getattr(fn, "decorator_list", [])])
        return textwrap.dedent("\n".join(self.lines[first - 1:fn.end_lineno])) + "\n"

    def _load_module(self, modpath: str) -> "FileReader | None":
        """The reader of a same-repo module named by an import path (relative or absolute), looked up under the DAG folder, its parents and the plugin roots; never imported."""
        parts = [p for p in modpath.lstrip(".").split(".") if p]
        if not parts or not all(p.isidentifier() for p in parts):
            return None
        rel = Path(*parts)
        for root in [self.path.parent, self.folder, self.folder.parent, *self.roots]:
            for cand in (root / rel.with_suffix(".py"), root / rel / "__init__.py"):
                if cand.is_file():
                    key = (str(cand), str(self.folder), self.major)
                    if key not in _READERS:
                        try:
                            _READERS[key] = FileReader(cand, self.folder, self.major, self.roots)
                        except (SyntaxError, OSError, ValueError):
                            _READERS[key] = None                       # type: ignore[assignment]
                    return _READERS[key]
        return None

    def find_def(self, name: str) -> tuple[ast.AST, "FileReader"] | None:
        if name in self.defs:
            return self.defs[name], self
        if "." in name:                                              # `helpers.make_tasks`: a module imported by name
            head, _, attr = name.partition(".")
            target = self.imports.get(head)
            if target and not target.startswith("airflow") and "." not in attr:
                other = self._load_module(target)
                if other is not None and attr in other.defs:
                    return other.defs[attr], other
            return None
        target = self.imports.get(name)
        if target and not target.startswith("airflow"):
            mod, _, attr = target.rpartition(".")
            other = self._load_module(mod)
            if other is not None and attr in other.defs:
                return other.defs[attr], other
        return None

    def lambda_info(self, lam: ast.Lambda, task_id: str) -> dict[str, Any]:
        """A lambda callable as the def it is equivalent to (`lambda a, **kw: body` -> `def _lambda_<task>(a, **kw): return body`); names it reads resolve as a def's would."""
        a = lam.args
        params = [x.arg for x in [*a.posonlyargs, *a.args]] + ([a.vararg.arg] if a.vararg else []) + [x.arg for x in a.kwonlyargs] + ([a.kwarg.arg] if a.kwarg else [])
        name = "_lambda_" + re.sub(r"\W", "_", task_id)
        src = f"def {name}({ast.unparse(a)}):\n    return {ast.unparse(lam.body)}\n"
        return {"name": name, "module": self.path.stem, "source": src, "file": str(self.path), "params": params, "from_lambda": True}

    def callable_info(self, name: str, env: dict[str, Any] | None = None) -> dict[str, Any]:
        found = self.find_def(name)
        if found is None:
            raise Unresolved(f"callable {name} is not defined in this file or a project module the reader can find")
        fn, rd = found
        args = fn.args                                          # type: ignore[attr-defined]
        params = [a.arg for a in [*args.posonlyargs, *args.args]] + ([args.vararg.arg] if args.vararg else []) + [a.arg for a in args.kwonlyargs] + ([args.kwarg.arg] if args.kwarg else [])
        info = {"name": fn.name, "module": rd.path.stem, "source": rd.source_of(fn), "file": str(rd.path), "params": params}      # type: ignore[attr-defined]
        if env and rd is self:                                  # a callable defined inside a factory or loop reads the names the expansion bound: their values, as the runtime IR records them
            loaded = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)} - set(params)
            clo = {}
            for k in sorted(loaded & set(env)):
                try:
                    txt = repr(env[k])
                    if ast.literal_eval(txt) == env[k]:
                        clo[k] = txt
                except Exception:                              # noqa: BLE001
                    pass
            if clo:
                info["closure"] = clo
        return info

    # -- DAG discovery
    def find_dags(self) -> None:
        for name, mod in self.imports.items():
            if mod.lstrip(".").split(".")[0] == "cosmos" and mod.rsplit(".", 1)[-1] in ("DbtDag", "DbtTaskGroup"):
                self.file_reasons.append(f"Cosmos {mod.rsplit('.', 1)[-1]}: the tasks are rendered from a dbt project (manifest or `dbt ls`) when the file is parsed")
                return
        for mod in self.imports.values():
            if mod.lstrip(".").startswith(FACTORY_MODULES) or ".dagfactory" in mod or ".gusty" in mod:
                if ("dagfactory" in mod or "dag_factory" in mod) and EXPAND:
                    self._dagfactory_yaml()
                elif mod.lstrip(".").startswith("gusty") and EXPAND:
                    self._gusty()
                else:
                    self.file_reasons.append(f"imports {mod.split('.')[0]}: its DAGs are generated from YAML when the file runs, in a layout this reader does not parse")
                return
        uses_globals = any(isinstance(n, ast.Call) and dotted(n.func) == "globals" for n in ast.walk(self.tree))
        parents: dict[int, ast.AST] = {}
        for p in ast.walk(self.tree):
            for c in ast.iter_child_nodes(p):
                parents[id(c)] = p

        def ancestors(n: ast.AST) -> list[ast.AST]:
            out = []
            while id(n) in parents:
                n = parents[id(n)]
                out.append(n)
            return out
        seen: set[int] = set()
        for n in ast.walk(self.tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(self._is_asset_deco(d) for d in n.decorator_list):
                self.file_reasons.append(f"@asset {n.name}: the decorator builds a DAG and a task when the file is parsed")
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(self._is_dag_ctor(d) for d in n.decorator_list):
                anc = ancestors(n)
                if any(isinstance(a, (ast.For, ast.While, ast.FunctionDef, ast.AsyncFunctionDef, ast.If)) for a in anc):
                    self.file_reasons.append(f"@dag function {n.name} is defined inside a loop, condition or function")
                    continue
                self._decorated_dag(n)
            elif isinstance(n, ast.Call) and self._is_dag_ctor(n) and id(n) not in seen:
                seen.add(id(n))
                anc = ancestors(n)
                if any(isinstance(a, (ast.For, ast.While, ast.ListComp, ast.DictComp, ast.GeneratorExp, ast.SetComp, ast.Lambda)) for a in anc):
                    self.file_reasons.append(f"DAG(...) at line {n.lineno} is created inside a loop or comprehension")
                    continue
                fns = [a for a in anc if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef))]
                if fns:
                    if not any(any(self._is_dag_ctor(d) for d in a.decorator_list) for a in fns):
                        if len(fns) == 1 and fns[0] in self.tree.body:
                            self.factories[fns[0].name] = fns[0]       # type: ignore[assignment]
                        else:
                            self.file_reasons.append(f"DAG(...) at line {n.lineno} is created inside a nested function")
                    continue
                if any(isinstance(a, (ast.If, ast.Try)) for a in anc):
                    self.file_reasons.append(f"DAG(...) at line {n.lineno} is created conditionally")
                    continue
                self._classic_dag(n, parents)
        if self.factories and not EXPAND:
            self.file_reasons.append("DAG factory function (expansion off)")
        elif self.factories:
            self._factory_sites(self.tree.body, {})
            for name in self.factories:
                if not any(f"factory {name}(" in e for d in self.dags for e in d.expanded) and not any(name in r for r in self.file_reasons):
                    self.file_reasons.append(f"DAG factory {name}() is not called with literal arguments in this file")
        elif uses_globals and not self.dags:
            self.file_reasons.append("registers DAGs through globals() (the DAG objects are built by code the reader does not follow)")

    # -- DAG factories: a function that builds a DAG, called at module level with literal arguments (possibly in a loop over a literal)
    def _factory_sites(self, stmts: list[ast.stmt], env: dict[str, Any]) -> None:
        for s in stmts:
            if isinstance(s, ast.For):
                if not self._mentions_factory(s):
                    continue
                tmp = DagBuild("?", s)
                tmp.names["_env"] = dict(env)
                try:
                    items = self._iter_items(tmp, s.iter)
                except (Unresolved, NeedsExecution) as e:
                    self.file_reasons.append(f"loop at line {s.lineno} calls a DAG factory over something that is not a literal ({e})")
                    continue
                if len(items) > MAX_EXPANSION:
                    self.file_reasons.append(f"loop at line {s.lineno} calls a DAG factory {len(items)} times")
                    continue
                for item in items:
                    e2 = dict(env)
                    try:
                        self._bind(e2, s.target, item)
                    except Unresolved as e:
                        self.file_reasons.append(f"loop at line {s.lineno}: {e}")
                        break
                    self._factory_sites(s.body, e2)
                continue
            if isinstance(s, ast.If) and self._mentions_factory(s):
                try:
                    c = Resolver(self.module_env | env, self.imports).cond(s.test)
                except Unresolved:
                    self.file_reasons.append(f"a DAG factory is called under a condition the reader cannot decide (line {s.lineno})")
                    continue
                self._factory_sites(s.body if c else s.orelse, env)
                continue
            val = s.value if isinstance(s, (ast.Assign, ast.Expr)) else None
            if isinstance(val, ast.Call) and dotted(val.func) in self.factories:
                try:
                    self._instantiate(self.factories[dotted(val.func)], val, env)       # type: ignore[index]
                except (Unresolved, NeedsExecution) as e:
                    self.file_reasons.append(f"call of factory {dotted(val.func)}() at line {val.lineno}: {e}")
            elif isinstance(s, (ast.Assign, ast.Expr, ast.With, ast.Try)) and self._mentions_factory(s):
                self.file_reasons.append(f"a DAG factory is called in a construct the reader does not follow (line {s.lineno})")

    def _mentions_factory(self, node: ast.AST) -> bool:
        return any(isinstance(n, ast.Call) and dotted(n.func) in self.factories for n in ast.walk(node))

    def _instantiate(self, fn: ast.FunctionDef, call: ast.Call, env: dict[str, Any]) -> None:
        res = Resolver(self.module_env | env, self.imports)
        a = fn.args
        names = [x.arg for x in [*a.posonlyargs, *a.args]]
        local = dict(env)
        if call.keywords and any(k.arg is None for k in call.keywords) or any(isinstance(x, ast.Starred) for x in call.args):
            raise Unresolved("arguments unpacked at the call")
        for nm_, v in zip(names, call.args):
            local[nm_] = res.value(v)
        for k in call.keywords:
            local[k.arg] = res.value(k.value)               # type: ignore[index]
        dflt = dict(zip(reversed(names), reversed(a.defaults)))
        dflt.update({x.arg: dv for x, dv in zip(a.kwonlyargs, a.kw_defaults) if dv is not None})
        for nm_ in [*names, *[x.arg for x in a.kwonlyargs]]:
            if nm_ not in local:
                if nm_ not in dflt:
                    raise Unresolved(f"argument {nm_} is not given")
                local[nm_] = Resolver(self.module_env, self.imports).value(dflt[nm_])
        if a.vararg or a.kwarg:
            raise Unresolved("factory takes *args/**kwargs")
        sres = lambda: Resolver(self.module_env | local, self.imports)           # noqa: E731
        d: DagBuild | None = None
        for i, st in enumerate(fn.body):
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.defs.setdefault(st.name, st)            # type: ignore[arg-type]
                continue
            ctor, var, rest = None, None, None
            if isinstance(st, ast.With) and isinstance(st.items[0].context_expr, ast.Call) and self._is_dag_ctor(st.items[0].context_expr):
                ctor, rest = st.items[0].context_expr, st.body
                var = st.items[0].optional_vars.id if isinstance(st.items[0].optional_vars, ast.Name) else None
            elif isinstance(st, ast.Assign) and isinstance(st.value, ast.Call) and self._is_dag_ctor(st.value) and isinstance(st.targets[0], ast.Name):
                ctor, var, rest = st.value, st.targets[0].id, fn.body[i + 1:]
            elif isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                try:
                    local[st.targets[0].id] = sres().value(st.value)
                except Unresolved:
                    pass
                continue
            if ctor is None:
                continue
            d = DagBuild("?", ctor)
            self._dag_kwargs(ctor, d, self.module_env | local)
            did = d.kw.get("dag_id")
            if not isinstance(did, str):
                d.reasons.append("dag_id could not be read")
                did = f"<line {call.lineno}>"
            d.dag_id = did
            d.names["_env"] = dict(local)
            d.expanded.append(f"factory {fn.name}({', '.join(f'{k}={v!r}' for k, v in list(local.items())[:3])}...)"[:120])
            self.dags.append(d)
            d.body = list(rest or [])
            self._body(d, rest or [], None, var, True)
            return
        raise Unresolved("the factory's DAG(...) is not at the top level of the function")

    # -- dag-factory: the YAML is read declaratively (no import of dagfactory or the DAG code)
    def _dagfactory_yaml(self) -> None:
        try:
            import yaml
        except ImportError:
            self.file_reasons.append("dag-factory YAML: PyYAML is not installed, so the YAML cannot be read here")
            return
        consts = {n.value for n in ast.walk(self.tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        named = {Path(c).name for c in consts if c.endswith((".yml", ".yaml")) and not c.startswith(".")}
        suffixes = tuple(c for c in consts if c in (".yml", ".yaml")) or (".yml", ".yaml")
        files = [p for p in sorted(self.path.parent.rglob("*")) if p.is_file() and p.suffix in (".yml", ".yaml") and (p.name in named if named else p.name.endswith(suffixes))
                 and not any(x in p.parts for x in (".git", "node_modules", ".venv"))]
        skipped = [f_ for f_ in files if unreadable(f_, self.folder)]
        files = [f_ for f_ in files if f_ not in skipped]
        self.file_reasons += [ESCAPED[str(f_)] for f_ in skipped]
        if not files:
            self.file_reasons.append("imports dagfactory but no YAML file it loads was found next to the file")
            return
        for f in files:
            try:
                cfg = yaml.safe_load(f.read_text(encoding="utf-8"))
            except Exception as e:                           # noqa: BLE001
                self.file_reasons.append(f"{f.name}: YAML did not parse ({type(e).__name__})")
                continue
            if not isinstance(cfg, dict):
                continue
            default = cfg.get("default") or {}
            for dag_id, conf in cfg.items():
                if dag_id == "default" or not isinstance(conf, dict) or "tasks" not in conf:
                    continue
                d = DagBuild(str(dag_id), self.tree)
                d.expanded.append(f"dag-factory YAML {f.name}")
                try:
                    self._yaml_dag(d, {**default, **conf, "default_args": {**(default.get("default_args") or {}), **(conf.get("default_args") or {})}}, f)
                except (Unresolved, NeedsExecution) as e:
                    d.reasons.append(str(e))
                self.dags.append(d)

    # -- gusty: a directory of YAML task specs is read as data (yaml.safe_load); gusty itself is never imported
    def _gusty_path(self, n: ast.AST) -> Path | None:
        """A directory expression made only of string literals, `__file__`, os.path.join/dirname/abspath/realpath and `Path(...) / "x"`; else None."""
        def ev(x: ast.AST) -> str | None:
            if isinstance(x, ast.Constant) and isinstance(x.value, str):
                return x.value
            if isinstance(x, ast.Name):
                if x.id == "__file__":
                    return str(self.path)
                node = self.module_nodes.get(x.id)
                return ev(node) if node is not None else None
            if isinstance(x, ast.Call):
                nm = dotted(x.func) or ""
                tail = nm.split(".")[-1]
                head = self.imports.get(nm.split(".")[0], nm.split(".")[0])
                if tail in ("dirname", "abspath", "realpath", "normpath") and len(x.args) == 1 and head.startswith(("os", "posixpath")):
                    a = ev(x.args[0])
                    return None if a is None else (os.path.dirname(a) if tail == "dirname" else os.path.normpath(a))
                if tail == "join" and head.startswith(("os", "posixpath")) and x.args:
                    parts = [ev(a) for a in x.args]
                    return None if any(p is None for p in parts) else os.path.join(*parts)           # type: ignore[arg-type]
                if tail == "Path" and len(x.args) == 1 and not x.keywords:
                    return ev(x.args[0])
                if isinstance(x.func, ast.Attribute) and x.func.attr in ("resolve", "absolute") and not x.args:
                    return ev(x.func.value)
                return None
            if isinstance(x, ast.Attribute) and x.attr == "parent":
                a = ev(x.value)
                return None if a is None else os.path.dirname(a)
            if isinstance(x, ast.BinOp) and isinstance(x.op, (ast.Div, ast.Add)):
                a, b = ev(x.left), ev(x.right)
                return None if a is None or b is None else (os.path.join(a, b) if isinstance(x.op, ast.Div) else a + b)
            return None
        v = ev(n)
        return Path(v) if v else None

    def _gusty(self) -> None:
        try:
            import yaml
        except ImportError:
            self.file_reasons.append("gusty: PyYAML is not installed, so the YAML cannot be read here")
            return
        top = {id(x.value): x for x in self.tree.body if isinstance(x, (ast.Assign, ast.Expr)) and isinstance(x.value, ast.Call)}
        calls = [n for n in ast.walk(self.tree) if isinstance(n, ast.Call) and (dotted(n.func) or "").split(".")[-1] in ("create_dag", "create_dags")
                 and (self.imports.get((dotted(n.func) or "").split(".")[0], "").startswith("gusty"))]
        if not calls:
            self.file_reasons.append("imports gusty, but no gusty.create_dag(...) / create_dags(...) call the reader recognises")
            return
        for c in calls:
            if id(c) not in top:
                self.file_reasons.append(f"gusty call at line {c.lineno} is inside a loop, function or condition: the directories it builds DAGs from are only known when it runs")
                continue
            single = (dotted(c.func) or "").split(".")[-1] == "create_dag"
            kw = {k.arg: k.value for k in c.keywords if k.arg}
            if not c.args and "dag_dir" not in kw and "gusty_dags_dir" not in kw:
                self.file_reasons.append(f"gusty call at line {c.lineno} has no directory argument the reader can see")
                continue
            base = self._gusty_path(c.args[0] if c.args else kw.get("dag_dir") or kw["gusty_dags_dir"])
            if base is None:
                self.file_reasons.append(f"gusty call at line {c.lineno}: the directory is not built from literals and __file__ (an environment variable, a config value or a loop variable)")
                continue
            bases = [(base.resolve(), None)]
            allowed = [self.folder.resolve(), *[r.resolve() for r in self.roots]]
            if not (bases[0][0].is_dir() and any(bases[0][0] == a or a in bases[0][0].parents for a in allowed)):
                self.file_reasons.append(f"gusty call at line {c.lineno}: directory {base.name!r} was not found under the DAG folder")
                continue
            dirs = [bases[0][0]] if single else sorted(p for p in bases[0][0].iterdir() if p.is_dir() and not p.name.startswith((".", "_")))
            extra = {k: v for k, v in kw.items() if k not in ("dag_dir", "gusty_dags_dir", "tags", "latest_only", "description", "extra_tags")}
            if extra:
                self.file_reasons.append(f"gusty call at line {c.lineno}: argument(s) {', '.join(sorted(extra))} are not read statically")
                continue
            res = Resolver({}, {})
            try:
                tags = res.value(kw["tags"]) if "tags" in kw else []
                latest = bool(res.value(kw["latest_only"])) if "latest_only" in kw else True
            except Unresolved as e:
                self.file_reasons.append(f"gusty call at line {c.lineno}: tags/latest_only is not a literal ({e})")
                continue
            for dd in dirs:
                self._gusty_dir(dd, tags if isinstance(tags, list) else [], latest, yaml)

    def _gusty_dir(self, dd: Path, tags: list[Any], latest_only: bool, yaml: Any) -> None:
        d = DagBuild(dd.name, self.tree)
        d.expanded.append(f"gusty directory {dd.name}/")
        self.dags.append(d)
        meta: dict[str, Any] = {}
        specs: dict[str, dict[str, Any]] = {}
        for f in sorted(dd.iterdir()):
            if f.name.startswith(".") or f.name == "__pycache__":
                continue
            if f.is_dir():
                d.reasons.append(f"task group folder {f.name}/ (gusty builds a TaskGroup from it; not read statically)")
                continue
            if f.suffix in (".py", ".sql", ".ipynb", ".Rmd"):
                d.reasons.append(f"task file {f.name}: gusty reads its front matter and builds an operator from it (not read statically)")
                continue
            if f.suffix not in (".yml", ".yaml"):
                continue
            if unreadable(f, dd):
                d.reasons.append(ESCAPED[str(f)])
                continue
            try:
                cfg = yaml.safe_load(f.read_text(encoding="utf-8"))
            except Exception as e:                                           # noqa: BLE001
                d.reasons.append(f"{f.name}: YAML did not parse ({type(e).__name__})")
                continue
            if f.stem.upper() == "METADATA":
                meta = cfg if isinstance(cfg, dict) else {}
                continue
            if not isinstance(cfg, dict) or "operator" not in cfg:
                d.reasons.append(f"{f.name}: not a task spec with an `operator` key")
                continue
            if cfg.get("external_dependencies"):
                d.reasons.append(f"task {f.stem}: external_dependencies (gusty adds ExternalTaskSensors; not read statically)")
                continue
            specs[f.stem] = cfg
        conf = {**meta, "tasks": {k: {**v, "task_id": k} for k, v in specs.items()}}
        conf["tags"] = sorted({*(meta.get("tags") or []), *tags})
        try:
            self._yaml_dag(d, conf, dd)
        except (Unresolved, NeedsExecution) as e:
            d.reasons.append(str(e))
        unknown = {u for t in d.tasks.values() for u in t.upstream if u not in d.tasks}
        if unknown:
            d.reasons.append(f"dependencies on tasks that are not in this directory: {', '.join(sorted(unknown))}")
        if latest_only and d.tasks:                                          # gusty's default: a LatestOnlyOperator `latest_only` ahead of every task without an upstream
            roots = [t.tid for t in d.tasks.values() if not t.upstream]
            lo = Task("latest_only", "LatestOnlyOperator", "airflow.operators.latest_only")
            d.tasks["latest_only"] = lo
            for r in roots:
                d.tasks[r].upstream.add("latest_only")
        d.notes.append("read from gusty's directory layout by this reader's own rules (gusty itself was not run)")

    def _yaml_val(self, v: Any) -> Any:
        if isinstance(v, _dt.datetime):
            return {"datetime": fmt_dt(v)}
        if isinstance(v, _dt.date):
            return {"datetime": fmt_dt(_dt.datetime(v.year, v.month, v.day))}
        if isinstance(v, dict):
            return {str(k): self._yaml_val(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self._yaml_val(x) for x in v]
        return v

    def _yaml_dag(self, d: DagBuild, conf: dict[str, Any], f: Path) -> None:
        known = {"default_args", "schedule", "schedule_interval", "catchup", "tags", "description", "max_active_runs", "tasks", "task_groups", "start_date", "dagrun_timeout", "concurrency", "max_active_tasks"}
        for k, v in conf.items():
            if k not in known:
                d.reasons.append(f"YAML key {k!r} is not read statically")
        d.default_args = {k: self._yaml_val(v) for k, v in (conf.get("default_args") or {}).items()}
        for k in ("catchup", "tags", "description", "max_active_runs", "start_date", "max_active_tasks", "concurrency"):
            if k in conf:
                d.kw[k] = self._yaml_val(conf[k])
        sk = "schedule" if "schedule" in conf else "schedule_interval"
        d.kw[sk] = ast.Constant(conf.get(sk))
        d.kw["dag_id"] = d.dag_id
        for cb in ("on_failure_callback", "on_success_callback", "on_retry_callback"):
            if cb in d.default_args:
                d.default_args[cb] = {"repr": f"<function {d.default_args[cb]}>", "_name": str(d.default_args[cb])}
        groups = conf.get("task_groups") or {}
        if groups:
            d.reasons.append("dag-factory task_groups are not read statically")
        tasks = conf["tasks"]
        if isinstance(tasks, list):
            tasks = {t["task_id"]: t for t in tasks if isinstance(t, dict) and "task_id" in t}
        for tid, tc in tasks.items():
            if not isinstance(tc, dict) or "operator" not in tc:
                d.reasons.append(f"task {tid}: no operator")
                continue
            op = str(tc["operator"])
            cls = op.rsplit(".", 1)[-1]
            if cls in CLOCK_SENSORS:
                d.reasons.append(f"task {tid}: sensor {cls} (target time resolved when the DAG is parsed)")
                continue
            t = Task(str(tid), cls, op.rpartition(".")[0])
            t.is_sensor = "Sensor" in cls
            d.tasks[t.tid] = t
            for k, v in tc.items():
                if k in ("operator", "task_id"):
                    continue
                if k == "dependencies":
                    t.upstream |= set(map(str, v or []))
                elif k == "python_callable":
                    self.imports["__yaml_fn"] = str(v)
                    try:
                        t.callable = self.callable_info("__yaml_fn")
                    except Unresolved as e:
                        t.unresolved[k] = str(e)
                elif k == "python_callable_name":
                    pf = tc.get("python_callable_file")
                    cand = [Path(str(pf)), f.parent / str(pf), self.folder / str(pf)] if pf else []
                    src = next((c for c in cand if c.is_file()), None)
                    if src is None:
                        t.unresolved[k] = "python_callable_file not found"
                        continue
                    other = FileReader(src, self.folder, self.major, self.roots)
                    if str(v) not in other.defs:
                        t.unresolved[k] = f"{v} not defined in {src.name}"
                        continue
                    other_imports = {str(v): str(v)}
                    t.callable = other.callable_info(str(v))
                elif k == "python_callable_file":
                    continue
                elif k == "op_args":
                    t.op_args = self._yaml_val(v)
                elif k == "op_kwargs":
                    t.op_kwargs = self._yaml_val(v)
                elif k in CALLBACKS:
                    t.kwargs[k] = str(v)
                elif t.is_sensor and k in SENSOR_PARAMS:
                    t.sensor_kw[k] = self._yaml_val(v)
                elif k in BASE_PARAMS:
                    t.kwargs[k] = self._yaml_val(v)
                elif k == "task_group_name":
                    t.unresolved[k] = "task groups"
                else:
                    t.args[k] = self._yaml_val(v)
            if t.ttype in ("PythonOperator", "PythonVirtualenvOperator") and t.callable is None and "python_callable" not in t.unresolved:
                t.unresolved["python_callable"] = "no callable"

    def _is_asset_deco(self, n: ast.AST) -> bool:
        d = dotted(n.func if isinstance(n, ast.Call) else n) or ""
        head = d.split(".")[0]
        full = self.imports.get(head, head) + d[len(head):]
        return full.startswith("airflow") and (full.rsplit(".", 1)[-1] == "asset" or ".asset." in full + ".")

    def _is_dag_ctor(self, n: ast.AST) -> bool:
        f = n.func if isinstance(n, ast.Call) else n
        d = dotted(f) or ""
        full = self.imports.get(d.split(".")[0], d.split(".")[0]) + d[len(d.split(".")[0]):]
        if full.endswith(("airflow.DAG", "airflow.models.DAG", "airflow.models.dag.DAG", "airflow.sdk.DAG", "airflow.decorators.dag", "airflow.sdk.dag", "airflow.models.dag.dag")) or (d == "DAG" and "DAG" in self.imports):
            return True
        return full.startswith("airflow.") and full.rsplit(".", 1)[-1] in ("DAG", "dag") and full.count(".") >= 2        # a compat re-export, e.g. airflow.providers.common.compat.sdk.dag

    def _dag_kwargs(self, call: ast.Call, d: DagBuild, scope_env: dict[str, Any]) -> None:
        res = Resolver(scope_env, self.imports)
        pos = ["dag_id", "description", "schedule_interval"]
        for i, a in enumerate(call.args[:1]):
            try:
                d.kw["dag_id"] = res.value(a)
            except Unresolved as e:
                d.reasons.append(f"dag_id is not a literal ({e})")
        for k in call.keywords:
            if k.arg is None:
                d.reasons.append("DAG(**kwargs): arguments built at runtime")
                continue
            if k.arg == "default_args":
                try:
                    v = k.value
                    if isinstance(v, ast.Name) and v.id in scope_env and isinstance(scope_env[v.id], dict):
                        d.default_args = dict(scope_env[v.id])
                    elif isinstance(v, ast.Name) and v.id in self.module_nodes:
                        d.default_args = self._default_args(self.module_nodes[v.id], res, d)
                    else:
                        d.default_args = self._default_args(v, res, d)
                except Unresolved as e:
                    d.reasons.append(f"default_args is not a literal dict ({e})")
                continue
            if k.arg in ("on_failure_callback", "on_success_callback", "sla_miss_callback"):
                d.kw[k.arg] = dotted(k.value) or "<callable>"
                continue
            try:
                if k.arg in ("schedule", "schedule_interval", "timetable"):
                    try:
                        d.kw[k.arg] = ast.Constant(res.value(k.value))              # a name bound by a factory parameter or a loop is resolved here
                    except Unresolved:
                        d.kw[k.arg] = k.value
                else:
                    try:
                        d.kw[k.arg] = res.value(k.value)
                    except Unresolved:
                        rel = self._parse_time_start(k.value, res) if k.arg == "start_date" else None
                        if rel is None:
                            raise
                        d.kw[k.arg] = rel
            except Unresolved as e:
                if k.arg in COSMETIC or k.arg in ("params", "user_defined_macros", "user_defined_filters", "jinja_environment_kwargs", "access_control", "tags") and k.arg != "tags":
                    d.notes.append(f"{k.arg} not a literal ({e}); left out")
                else:
                    d.reasons.append(f"DAG argument {k.arg} is not a literal ({e})")

    @staticmethod
    def _parse_time_start(node: ast.AST, res: Resolver) -> dict[str, str] | None:
        """`datetime.now()`, `pendulum.today("UTC")`, `datetime.now() - timedelta(days=1)` as a start date: relative to the parse time, as days_ago() is."""
        base = node.left if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)) else node
        if not (isinstance(base, ast.Call) and res._call_name(base).split(".")[-1] in ("now", "utcnow", "today", "yesterday")
                and res._call_name(base).split(".")[0] in ("datetime", "pendulum", "airflow")):
            return None
        if base is not node:
            try:
                if res.value(node.right).get("seconds") is None:
                    return None
            except (Unresolved, AttributeError):
                return None
        return {"relative": ast.unparse(node)}

    def _default_args(self, node: ast.AST, res: Resolver, d: DagBuild) -> dict[str, Any]:
        if isinstance(node, ast.Call) and dotted(node.func) == "dict" and not node.args and all(k.arg for k in node.keywords):
            node = ast.Dict(keys=[ast.Constant(k.arg) for k in node.keywords], values=[k.value for k in node.keywords])
        if not isinstance(node, ast.Dict):
            raise Unresolved("not a dict literal")
        out: dict[str, Any] = {}
        for k, v in zip(node.keys, node.values):
            if k is None:
                raise Unresolved("dict unpacking")
            key = str(res.value(k))
            if key in CALLBACKS:
                out[key] = {"repr": f"<function {dotted(v) or 'callback'}>", "_name": dotted(v)}
                continue
            try:
                out[key] = res.value(v)
            except Unresolved as e:
                if key == "start_date" and (rel := self._parse_time_start(v, res)) is not None:
                    out[key] = rel
                    continue
                if key in COSMETIC:
                    continue
                d.reasons.append(f"default_args[{key!r}] is not a literal ({e})")
        return out

    def _classic_dag(self, call: ast.Call, parents: dict[int, ast.AST]) -> None:
        d = DagBuild("?", call)
        self._dag_kwargs(call, d, dict(self.module_env))
        dag_id = d.kw.get("dag_id")
        if not isinstance(dag_id, str):
            d.reasons.append("dag_id could not be read")
            dag_id = f"<line {call.lineno}>"
        d.dag_id = dag_id
        p = parents.get(id(call))
        var = None
        body: list[ast.stmt]
        if isinstance(p, ast.withitem):
            with_ = parents[id(p)]
            var = p.optional_vars.id if isinstance(p.optional_vars, ast.Name) else None
            body = with_.body                                # type: ignore[attr-defined]
        elif isinstance(p, ast.Assign) and isinstance(p.targets[0], ast.Name):
            var = p.targets[0].id
            body = [s for s in self.tree.body if getattr(s, "lineno", 0) > p.lineno]
        else:
            d.reasons.append("DAG(...) is used in a form the reader does not follow")
            self.dags.append(d)
            return
        self.dags.append(d)
        d.var = var
        d.body = list(body)
        self._body(d, body, None, var, is_with=isinstance(p, ast.withitem))

    def _decorated_dag(self, fn: ast.FunctionDef) -> None:
        deco = next(x for x in fn.decorator_list if self._is_dag_ctor(x))
        d = DagBuild(fn.name, fn)
        if isinstance(deco, ast.Call):
            self._dag_kwargs(deco, d, dict(self.module_env))
            if deco.args:
                pass
        d.kw.setdefault("dag_id", fn.name)
        if isinstance(d.kw.get("dag_id"), str):
            d.dag_id = d.kw["dag_id"]
        calls = [s for s in self.tree.body if (isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) and dotted(s.value.func) == fn.name)
                 or (isinstance(s, ast.Assign) and isinstance(s.value, ast.Call) and dotted(s.value.func) == fn.name)]
        if len(calls) != 1:
            d.reasons.append(f"@dag function {fn.name} is called {len(calls)} time(s) at module level (a DAG exists only where it is called)")
        else:
            c = calls[0].value                                # type: ignore[attr-defined]
            if c.args or c.keywords:
                d.reasons.append(f"@dag function {fn.name} is called with arguments")
        if fn.args.args or fn.args.kwonlyargs:
            d.reasons.append("@dag function takes parameters: they are DAG params resolved at runtime")
        self.dags.append(d)
        d.body = list(fn.body)
        self._body(d, fn.body, None, None, is_with=True)

    # -- inside a DAG
    def _task_deco(self, fn: ast.FunctionDef) -> tuple[str, ast.Call | None, dict[str, Any]] | None:
        """(operator type, the decorator call, flags) for a @task-style function; flags carry @setup / @teardown(on_failure_fail_dagrun=...)."""
        flags: dict[str, Any] = {}
        found: tuple[str, ast.Call | None] | None = None
        for dec in fn.decorator_list:
            f = dec.func if isinstance(dec, ast.Call) else dec
            d = dotted(f) or ""
            head = d.split(".")[0]
            src = self.imports.get(head, "")
            if not src.startswith("airflow") or not (d == head or d.startswith(head + ".")):
                continue
            tail = d.split(".")[-1]
            if tail in ("setup", "teardown"):
                flags["is_" + tail] = True
                if tail == "teardown" and isinstance(dec, ast.Call):
                    for k in dec.keywords:
                        if k.arg == "on_failure_fail_dagrun" and isinstance(k.value, ast.Constant):
                            flags["on_failure_fail_dagrun"] = bool(k.value.value)
                continue
            if d in DECORATORS or ("task" in d and tail != "task_group"):
                key = d
                if d.split(".")[0] != "task":
                    key = "task" + d[len(head):]
                if key not in DECORATORS:
                    raise NeedsExecution(f"decorator @{d} is not read statically")
                found = (DECORATORS[key], dec if isinstance(dec, ast.Call) else None)
        if found is None and flags:
            found = ("_PythonDecoratedOperator", None)                  # @setup / @teardown on a plain function wraps it in a Python task
        return (found[0], found[1], flags) if found else None

    def _creates_task(self, node: ast.AST, d: DagBuild) -> bool:
        for n in ast.walk(node):
            if isinstance(n, ast.Call):
                if any(k.arg == "task_id" for k in n.keywords):
                    return True
                nm = dotted(n.func)
                if nm and nm in d.names and d.names[nm][0] in ("taskfn", "groupfn"):
                    return True
                if nm and (nm in self.defs) and any(self._decorated_task_def(self.defs[nm])):
                    return True
                if nm and "task_id" not in {k.arg for k in n.keywords}:
                    h = self._helper(nm)
                    if h is not None and self._adds_tasks(h[0], h[1]):
                        return True
        return False

    def _decorated_task_def(self, fn: ast.AST) -> list[str]:
        try:
            r = self._task_deco(fn)       # type: ignore[arg-type]
        except NeedsExecution:
            return ["x"]
        return [r[0]] if r else []

    def _module_taskfns(self, d: DagBuild) -> None:
        """`@task` functions defined at module level and called inside the DAG (the common TaskFlow layout): known to every DAG of the file, as if
        defined in its body. A definition in the body still wins; a decorator the reader cannot follow is left out, so its call defers as before."""
        if getattr(d, "_module_tasks_done", False):
            return
        d._module_tasks_done = True                               # type: ignore[attr-defined]
        for s in self.tree.body:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name not in d.names and self._decorated_task_def(s) not in ([], ["x"]):
                self.defs.setdefault(s.name, s)                  # type: ignore[arg-type]
                d.names[s.name] = ("taskfn", s)

    def _body(self, d: DagBuild, stmts: list[ast.stmt], group: str | None, dag_var: str | None, is_with: bool) -> None:
        self._module_taskfns(d)
        for s in stmts:
            try:
                self._stmt(d, s, group, dag_var)
            except Unresolved as e:
                d.reasons.append(f"line {getattr(s, 'lineno', '?')}: {e}")
            except NeedsExecution as e:
                d.reasons.append(f"line {getattr(s, 'lineno', '?')}: {e}")

    def _stmt(self, d: DagBuild, s: ast.stmt, group: str | None, dag_var: str | None) -> None:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.defs.setdefault(s.name, s)                  # type: ignore[arg-type]
            tg = [x for x in s.decorator_list if (dotted(x.func if isinstance(x, ast.Call) else x) or "").split(".")[-1] == "task_group"]
            if tg:
                d.names[s.name] = ("groupfn", s, tg[0])
                return
            k = self._decorated_task_def(s)
            if k:
                d.names[s.name] = ("taskfn", s)
            else:
                for dec in s.decorator_list:
                    base = dotted(dec.func if isinstance(dec, ast.Call) else dec) or ""
                    if self.imports.get(base.split(".")[0], "").startswith("airflow") and base.split(".")[-1] in ("task", "asset", "sensor", "bash", "virtualenv", "branch", "short_circuit"):
                        raise NeedsExecution(f"decorator @{base} is not read statically")
            return
        if isinstance(s, ast.For):
            if not (self._creates_task(s, d) or self._has_edges(s)):
                return
            if not EXPAND:
                raise NeedsExecution("tasks are created inside a loop (expansion off)")
            env = d.names.setdefault("_env", {})
            try:
                items = self._iter_items(d, s.iter)
            except Unresolved as e:
                refs = self._iter_refs(d, s.iter)                      # `for t in [task_a, task_b]: start >> t`: a loop over tasks already created
                if refs is None or not isinstance(s.target, ast.Name):
                    raise NeedsExecution(f"a loop that creates tasks or wires dependencies over something the reader cannot enumerate ({e})") from e
                d.expanded.append(f"loop over {len(refs)} tasks")
                for ref in refs:
                    d.names[s.target.id] = ref
                    env.pop(s.target.id, None)
                    self._body(d, s.body, group, dag_var, True)
                return
            d.expanded.append(f"loop x{len(items)}")
            for item in items:
                d.expansions += 1
                if d.expansions > MAX_EXPANSION:
                    raise NeedsExecution(f"more than {MAX_EXPANSION} loop iterations")
                self._bind(env, s.target, item)
                self._body(d, s.body, group, dag_var, True)
            return
        if isinstance(s, (ast.While, ast.AsyncFor)):
            if self._creates_task(s, d) or self._has_edges(s):
                raise NeedsExecution("tasks or dependencies are created inside a while/async loop")
            return
        if isinstance(s, ast.If):
            try:
                c = Resolver({**self.module_env, **d.names.get("_env", {}), **{k: _TASKREF for k, v in d.names.items() if k != "_env" and v[0] in ("task", "xcom", "group", "list")}}, self.imports).cond(s.test)
            except Unresolved as e:
                if self._creates_task(s, d) or self._has_edges(s):
                    raise NeedsExecution(f"tasks or dependencies are created under a condition the reader cannot decide ({e})")
                return
            self._body(d, s.body if c else s.orelse, group, dag_var, True)
            return
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for it in s.items:
                c = it.context_expr
                if isinstance(c, ast.Call) and (dotted(c.func) or "").split(".")[-1] in ("TaskGroup", "DatabricksWorkflowTaskGroup"):
                    gid = self._group(d, c, group)
                    if it.optional_vars is not None and isinstance(it.optional_vars, ast.Name):
                        d.names[it.optional_vars.id] = ("group", gid)
                    self._body(d, s.body, gid, dag_var, True)
                    return
                if isinstance(c, ast.Call) and self._is_dag_ctor(c):
                    return                                    # another DAG's block: read on its own
                if (isinstance(c, ast.Name) and c.id in d.names and d.names[c.id][0] in ("task", "xcom")) or (isinstance(c, ast.BinOp) and isinstance(c.op, (ast.RShift, ast.LShift))):
                    self._scope(d, s, c, group, dag_var)           # `with setup >> teardown:` / `with setup_task:`
                    return
            self._body(d, s.body, group, dag_var, True)
            return
        if isinstance(s, ast.Try):
            self._body(d, s.body, group, dag_var, True)
            return
        if isinstance(s, ast.Assign) and len(s.targets) == 1:
            t = s.targets[0]
            v = s.value
            if isinstance(t, (ast.Tuple, ast.List)) and isinstance(v, ast.Call) and not self._creates_task(v, d) and not any(isinstance(x, ast.Name) and x.id in d.names for a_ in [*v.args, *[k.value for k in v.keywords]] for x in ast.walk(a_)):
                return                                              # a tuple unpacked from a call that touches no task
            if isinstance(v, ast.Call) and (dotted(v.func) or "").split(".")[-1] in ("TaskGroup", "DatabricksWorkflowTaskGroup"):
                gid = self._group(d, v, group)
                if isinstance(t, ast.Name):
                    d.names[t.id] = ("group", gid)
                return
            if isinstance(v, ast.ListComp) and self._creates_task(v, d):
                if isinstance(t, ast.Name):
                    d.names[t.id] = ("list", self._comp(d, v, group, dag_var))
                return
            if isinstance(t, ast.Name) and isinstance(v, ast.Name) and v.id != "_env" and v.id in d.names and d.names[v.id][0] in ("task", "xcom", "group", "list"):
                d.names[t.id] = d.names[v.id]                        # `prev = t`
                d.names.get("_env", {}).pop(t.id, None)
                return
            ref = self._expr(d, v, group, dag_var)
            if ref is not None and isinstance(t, ast.Name):
                d.names[t.id] = ref
                d.names.get("_env", {}).pop(t.id, None)
            elif ref is not None and ref[0] == "list" and isinstance(t, (ast.Tuple, ast.List)) and len(t.elts) == len(ref[1]) and all(isinstance(x, ast.Name) for x in t.elts):
                for x, r in zip(t.elts, ref[1]):                      # `first, second = make_pair(dag)`
                    d.names[x.id] = r
            elif isinstance(t, ast.Name) and not self._creates_task(v, d):
                try:
                    d.names.setdefault("_env", {})[t.id] = Resolver(self.module_env | d.names.get("_env", {}), self.imports).value(v)       # a literal local
                    if t.id in d.names and t.id != "_env":
                        del d.names[t.id]                           # rebound to a plain value: no longer a task
                except Unresolved:
                    pass
            return
        if isinstance(s, ast.Expr):
            self._expr(d, s.value, group, dag_var, stmt=True)
            return
        if isinstance(s, (ast.AugAssign, ast.AnnAssign)) and self._creates_task(s, d):
            raise NeedsExecution("a task is created by an augmented/annotated assignment")

    def _scope(self, d: DagBuild, s: ast.With, expr: ast.AST, group: str | None, dag_var: str | None) -> None:
        """A setup/teardown scope: tasks created inside are downstream of the setups (those with no upstream in the scope) and upstream of the teardowns (those with no downstream in it)."""
        roots, leaves = self._operand(d, expr, group, dag_var)
        ids = list(dict.fromkeys([*roots, *leaves]))
        setups = [i for i in ids if d.tasks[i].is_setup]
        teardowns = [i for i in ids if d.tasks[i].is_teardown]
        if not ids or any(not (d.tasks[i].is_setup or d.tasks[i].is_teardown) for i in ids):
            raise NeedsExecution("`with` on a task that is not marked as setup or teardown")
        before = set(d.tasks)
        self._body(d, s.body, group, dag_var, True)
        new = [i for i in d.tasks if i not in before]
        for n in new:
            if not (d.tasks[n].upstream & set(new)):
                d.tasks[n].upstream |= set(setups)
            if not any(n in d.tasks[o].upstream for o in new):
                for td in teardowns:
                    d.tasks[td].upstream.add(n)

    def _has_edges(self, node: ast.AST) -> bool:
        """Does this statement wire dependencies (`a >> b`, set_upstream, chain, ...)? A loop or branch that does must be followed or flagged, never skipped."""
        for n in ast.walk(node):
            if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.RShift, ast.LShift)):
                return True
            if isinstance(n, ast.Call) and (dotted(n.func) or "").split(".")[-1] in ("set_upstream", "set_downstream", "chain", "cross_downstream", "chain_linear"):
                return True
        return False

    def _iter_refs(self, d: DagBuild, n: ast.AST) -> list[Any] | None:
        if isinstance(n, ast.Name) and n.id in d.names and d.names[n.id][0] == "list":
            return list(d.names[n.id][1])
        if isinstance(n, (ast.List, ast.Tuple)) and n.elts and all(isinstance(x, ast.Name) and x.id in d.names and d.names[x.id][0] in ("task", "xcom", "group", "list") for x in n.elts):
            return [d.names[x.id] for x in n.elts]                      # type: ignore[attr-defined]
        return None

    def _res(self, d: DagBuild) -> Resolver:
        return Resolver(self.module_env | d.names.get("_env", {}), self.imports)

    def _bind(self, env: dict[str, Any], target: ast.AST, item: Any) -> None:
        if isinstance(target, ast.Name):
            env[target.id] = item
        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(item, (list, tuple)) and len(item) == len(target.elts):
            for t, v in zip(target.elts, item):
                self._bind(env, t, v)
        else:
            raise Unresolved("loop target the reader does not bind")

    def _iter_items(self, d: DagBuild, n: ast.AST) -> list[Any]:
        res = self._res(d)
        if isinstance(n, ast.Call):
            nm = dotted(n.func) or ""
            if nm == "range":
                a = [res.value(x) for x in n.args]
                if not a or not all(isinstance(x, int) and not isinstance(x, bool) for x in a):
                    raise Unresolved("range() with a non-literal bound")
                r = range(*a)
                if len(r) > MAX_EXPANSION:
                    raise NeedsExecution(f"range of {len(r)} items")
                return list(r)
            if nm == "enumerate" and n.args:
                return list(enumerate(self._iter_items(d, n.args[0]), start=res.value(n.args[1]) if len(n.args) > 1 else 0))
            if nm == "zip" and n.args:
                return [list(x) for x in zip(*[self._iter_items(d, a) for a in n.args])]
            if nm in ("sorted", "list", "tuple") and len(n.args) == 1:
                items = self._iter_items(d, n.args[0])
                return sorted(items, key=lambda x: json.dumps(x, default=str)) if nm == "sorted" else items
            if isinstance(n.func, ast.Attribute) and n.func.attr in ("items", "keys", "values") and not n.args:
                v = res.value(n.func.value)
                if isinstance(v, dict):
                    return [list(kv) for kv in v.items()] if n.func.attr == "items" else list(v) if n.func.attr == "keys" else list(v.values())
            raise Unresolved(f"iterable {nm or 'call'}(...) is not a literal")
        v = res.value(n)
        if isinstance(v, dict):
            return list(v)
        if isinstance(v, list):
            return v
        raise Unresolved("iterable is not a list, tuple, dict or range literal")

    def _comp(self, d: DagBuild, n: ast.ListComp, group: str | None, dag_var: str | None) -> list[Any]:
        if not EXPAND:
            raise NeedsExecution("tasks are created by a comprehension (expansion off)")
        if len(n.generators) != 1 or n.generators[0].is_async:
            raise NeedsExecution("a comprehension with several generators")
        g = n.generators[0]
        items = self._iter_items(d, g.iter)
        env = d.names.setdefault("_env", {})
        refs: list[Any] = []
        d.expanded.append(f"comprehension x{len(items)}")
        for item in items:
            d.expansions += 1
            if d.expansions > MAX_EXPANSION:
                raise NeedsExecution(f"more than {MAX_EXPANSION} comprehension items")
            self._bind(env, g.target, item)
            if g.ifs and not all(self._res(d).cond(c) for c in g.ifs):
                continue
            ref = self._expr(d, n.elt, group, dag_var)
            if ref is None:
                raise NeedsExecution("a comprehension element that is not a task")
            refs.append(ref)
        return refs

    def _group(self, d: DagBuild, call: ast.Call, parent: str | None) -> str:
        res = self._res(d)
        kw = {k.arg: k.value for k in call.keywords if k.arg}
        name = res.value(call.args[0]) if call.args else res.value(kw["group_id"]) if "group_id" in kw else None
        if not isinstance(name, str):
            raise Unresolved("TaskGroup id is not a literal")
        if "expand" in (dotted(call.func) or ""):
            raise NeedsExecution("mapped TaskGroup")
        gid = self._new_group(d, name, kw, parent, res)
        if (dotted(call.func) or "").split(".")[-1] == "DatabricksWorkflowTaskGroup":     # one Databricks job for the group: its settings go to the IR (databricks_workflows)
            wf: dict[str, Any] = {}
            for k_, v_ in kw.items():
                if k_ in ("group_id", "default_args", "prefix_group_id", "tooltip", "ui_color", "ui_fgcolor", "dag", "parent_group"):
                    continue
                try:
                    wf[k_] = res.value(v_)
                except Unresolved:
                    wf.setdefault("_unresolved", []).append(k_)
            d.groups[gid]["databricks_workflow"] = wf
        return gid

    def _new_group(self, d: DagBuild, name: str, kw: dict[str, ast.AST], parent: str | None, res: Resolver, suffix: bool = False) -> str:
        prefix = True
        if "prefix_group_id" in kw:
            prefix = bool(res.value(kw["prefix_group_id"]))
        gid = f"{parent}.{name}" if parent else name                 # the group's own id always carries its parent's; prefix_group_id only decides whether its tasks do
        if gid in d.groups:
            if not suffix:
                raise NeedsExecution(f"task group id {gid!r} is created more than once")
            n = 1                                                    # @task_group calls that collide get `__1`, `__2`, ... (add_suffix_on_collision)
            while f"{gid}__{n}" in d.groups:
                n += 1
            gid = f"{gid}__{n}"
        gda: dict[str, Any] = {}
        if "default_args" in kw:                                     # a group's default_args override the DAG's for the tasks inside it
            try:
                gda = self._default_args(kw["default_args"], res, d)
            except Unresolved as e:
                raise NeedsExecution(f"TaskGroup default_args is not a literal dict ({e})") from e
        d.groups[gid] = {"parent": parent, "prefix": prefix, "tasks": [], "default_args": gda}
        return gid

    def _group_fn(self, d: DagBuild, nm: str, call: ast.Call, group: str | None, dag_var: str | None) -> Any:
        """A call of a @task_group function: its body is followed with the arguments bound, inside a new group."""
        fn, deco = d.names[nm][1], d.names[nm][2]
        res = self._res(d)
        kw = {k.arg: k.value for k in (deco.keywords if isinstance(deco, ast.Call) else []) if k.arg}
        name = res.value(kw["group_id"]) if "group_id" in kw else fn.name
        if not isinstance(name, str):
            raise Unresolved("task_group id is not a literal")
        gid = self._new_group(d, name, kw, group, res, suffix=True)
        ret = self._run_function(d, fn, self, call, gid, dag_var, nm)
        return ret if ret is not None else ("group", gid)

    # ---- a function whose body is followed (a @task_group, or a same-repo helper that adds tasks): arguments are bound, the body runs on the shared DagBuild
    def _run_function(self, d: DagBuild, fn: ast.FunctionDef, rd: "FileReader", call: ast.Call, group: str | None, dag_var: str | None, label: str) -> Any:
        key = f"{rd.path}:{fn.name}:{fn.lineno}"
        if key in d.inline_stack or len(d.inline_stack) >= MAX_INLINE_DEPTH:
            raise NeedsExecution(f"helper {label}() is recursive or nested deeper than {MAX_INLINE_DEPTH} calls")
        a = fn.args
        if a.vararg or a.kwarg or a.posonlyargs and False:
            raise NeedsExecution(f"helper {label}() takes *args/**kwargs")
        if any(isinstance(x, ast.Starred) for x in call.args) or any(k.arg is None for k in call.keywords):
            raise NeedsExecution(f"helper {label}() is called with unpacked arguments")
        params = [x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs]]
        used = {n.id for st in fn.body for n in ast.walk(st) if isinstance(n, ast.Name)}
        given: dict[str, ast.AST] = dict(zip([x.arg for x in [*a.posonlyargs, *a.args]], call.args))
        given.update({k.arg: k.value for k in call.keywords if k.arg})
        dflt = dict(zip(reversed([x.arg for x in [*a.posonlyargs, *a.args]]), reversed(a.defaults)))
        dflt.update({x.arg: dv for x, dv in zip(a.kwonlyargs, a.kw_defaults) if dv is not None})
        saved = d.names
        scope = dict(saved)                                         # the helper sees the names bound so far (a closure over the DAG body, or the DAG it is handed)
        env = dict(saved.get("_env", {}))
        scope["_env"] = env
        caller_res = self._res(d)
        new_dag_var = dag_var
        for pnm in params:
            if pnm in given:
                node = given[pnm]
                if isinstance(node, ast.Name) and node.id == dag_var and dag_var:
                    new_dag_var = pnm
                    scope.pop(pnm, None)
                    env.pop(pnm, None)
                    continue
                if isinstance(node, ast.Name) and node.id in saved and node.id != "_env":
                    scope[pnm] = saved[node.id]
                    env.pop(pnm, None)
                    continue
                if isinstance(node, ast.Call) and self._is_taskfn(d, node.func) or (isinstance(node, ast.Call) and dotted(node.func) in saved and saved[dotted(node.func)][0] == "taskfn"):
                    ref = self._create(d, node, group, dag_var)
                    if ref is not None:
                        scope[pnm] = ref
                        env.pop(pnm, None)
                        continue
                try:
                    env[pnm] = caller_res.value(node)
                    scope.pop(pnm, None)
                    continue
                except Unresolved as e:
                    if pnm in used:
                        raise NeedsExecution(f"argument {pnm} of helper {label}() is not a literal or a task ({e})") from e
                    continue
            elif pnm in dflt:
                try:
                    env[pnm] = Resolver(rd.module_env, rd.imports).value(dflt[pnm])
                except Unresolved:
                    if pnm in used:
                        raise NeedsExecution(f"default of {pnm} in helper {label}() is not a literal") from None
                scope.pop(pnm, None)
            elif pnm in used:
                raise NeedsExecution(f"argument {pnm} of helper {label}() is not given")
        for st in fn.body:
            if any(isinstance(x, ast.Return) for x in ast.walk(st)) and not isinstance(st, ast.Return):
                if not isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    raise NeedsExecution(f"helper {label}() returns from inside a block")
        d.names = scope
        d.inline_stack.append(key)
        ret: Any = None
        try:
            for st in fn.body:
                if isinstance(st, ast.Return):
                    ret = rd._return_ref(d, st.value, group, new_dag_var)
                    break
                try:
                    rd._stmt(d, st, group, new_dag_var)
                except (Unresolved, NeedsExecution) as e:
                    d.reasons.append(f"in {label}(), line {getattr(st, 'lineno', '?')}: {e}")
        finally:
            d.inline_stack.pop()
            d.names = saved
            for k_ in ("_env",):
                pass
        return ret

    def _return_ref(self, d: DagBuild, v: ast.AST | None, group: str | None, dag_var: str | None) -> Any:
        if v is None or (isinstance(v, ast.Constant) and v.value is None):
            return None
        if isinstance(v, ast.Name):
            return d.names.get(v.id)
        if isinstance(v, (ast.List, ast.Tuple)):
            refs = [self._return_ref(d, x, group, dag_var) for x in v.elts]
            return ("list", refs) if all(r is not None for r in refs) else None
        if isinstance(v, ast.Call):
            return self._create(d, v, group, dag_var)
        return None

    def _helper(self, name: str) -> tuple[ast.FunctionDef, "FileReader"] | None:
        """A same-repo function (this file or an imported module of the project) that is not a @task, found by name."""
        found = self.find_def(name)
        if found is None:
            return None
        fn, rd = found
        if rd._decorated_task_def(fn) or any((dotted(x.func if isinstance(x, ast.Call) else x) or "").split(".")[-1] == "task_group" for x in fn.decorator_list):       # type: ignore[attr-defined]
            return None
        return fn, rd                                                # type: ignore[return-value]

    def _adds_tasks(self, fn: ast.FunctionDef, rd: "FileReader", depth: int = 0) -> bool:
        """Does this function body create tasks or edges (a call with task_id=, a @task call, a `>>`, or another helper that does)?"""
        for n in ast.walk(fn):
            if isinstance(n, ast.Call):
                if any(k.arg == "task_id" for k in n.keywords):
                    return True
                nm = dotted(n.func)
                if nm and nm in rd.defs and rd._decorated_task_def(rd.defs[nm]):
                    return True
                if nm and depth < MAX_INLINE_DEPTH and nm != fn.name:
                    h = rd._helper(nm)
                    if h is not None and rd._adds_tasks(h[0], h[1], depth + 1):
                        return True
            elif isinstance(n, ast.BinOp) and isinstance(n.op, (ast.RShift, ast.LShift)):
                return True
        return False

    # expression statements and values that create tasks or dependencies; returns a name binding ("task", id) | ("group", id) | None
    def _expr(self, d: DagBuild, n: ast.AST, group: str | None, dag_var: str | None, stmt: bool = False) -> Any:
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.RShift, ast.LShift)) and (self._is_label(n.left) or self._is_label(n.right)):
            self._operand(d, n.right if self._is_label(n.left) else n.left, group, dag_var)          # a statement ending or starting in a Label adds no edge
            return None
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.RShift, ast.LShift)):
            left, right = self._operand(d, n.left, group, dag_var), self._operand(d, n.right, group, dag_var)
            if isinstance(n.op, ast.LShift):
                left, right = right, left
            for a in left[1]:
                for b in right[0]:
                    d.tasks[b].upstream.add(a)
            return None
        if isinstance(n, ast.Call):
            nm = dotted(n.func) or ""
            tail = nm.split(".")[-1]
            if tail in ("set_upstream", "set_downstream") and isinstance(n.func, ast.Attribute):
                me = self._operand(d, n.func.value, group, dag_var)
                other = self._operand(d, n.args[0], group, dag_var) if n.args else ([], [])
                a, b = (me, other) if tail == "set_downstream" else (other, me)
                for x in a[1]:
                    for y in b[0]:
                        d.tasks[y].upstream.add(x)
                return None
            if tail in ("chain", "cross_downstream") and self.imports.get(nm.split(".")[0], "").startswith("airflow"):
                ops = []
                for a in n.args:
                    if isinstance(a, ast.Starred) and isinstance(a.value, ast.Name) and d.names.get(a.value.id, ("",))[0] == "list":
                        ops += [self._ref_ends(d, r) for r in d.names[a.value.id][1]]
                    else:
                        ops.append(self._operand(d, a, group, dag_var))
                if tail == "chain":
                    for l, r in zip(ops, ops[1:]):
                        if len(l[1]) != len(r[0]) and len(l[1]) > 1 and len(r[0]) > 1:
                            raise NeedsExecution("chain() of lists with different lengths")
                        for y in r[0]:
                            for x in l[1] if not (len(l[1]) == len(r[0]) and len(l[1]) > 1) else [l[1][r[0].index(y)]]:
                                d.tasks[y].upstream.add(x)
                else:
                    raise NeedsExecution("cross_downstream")
                return None
            return self._create(d, n, group, dag_var)
        if isinstance(n, (ast.Name, ast.Attribute, ast.Subscript)) and stmt:
            return None
        if self._creates_task(n, d):
            raise NeedsExecution("a task is created inside an expression the reader does not follow")
        return None

    def _is_label(self, n: ast.AST) -> bool:
        """`Label("...")` (airflow.utils.edgemodifier / airflow.sdk): an edge annotation in the UI, no task and no dependency of its own."""
        if not isinstance(n, ast.Call):
            return False
        nm = dotted(n.func) or ""
        head = nm.split(".")[0]
        return nm.split(".")[-1] == "Label" and (self.imports.get(head, "") or "").startswith("airflow")

    def _operand(self, d: DagBuild, n: ast.AST, group: str | None, dag_var: str | None) -> tuple[list[str], list[str]]:
        """(roots, leaves) of a dependency operand: a task, a group, a list of those, or a call that creates a task."""
        if isinstance(n, (ast.List, ast.Tuple)):
            parts = [self._operand(d, x, group, dag_var) for x in n.elts]
            return [r for p in parts for r in p[0]], [l for p in parts for l in p[1]]
        if isinstance(n, ast.Name):
            ref = d.names.get(n.id)
            if ref is None:
                raise Unresolved(f"{n.id} is not a task or group known to this reader")
            return self._ref_ends(d, ref)
        if isinstance(n, ast.Attribute) and n.attr == "output" and isinstance(n.value, ast.Name) and n.value.id in d.names:
            return self._ref_ends(d, d.names[n.value.id])
        if isinstance(n, ast.ListComp):
            return self._ref_ends(d, ("list", self._comp(d, n, group, dag_var)))
        if isinstance(n, ast.Subscript):
            return self._operand(d, n.value, group, dag_var)
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.RShift, ast.LShift)):
            if self._is_label(n.right):                       # `a >> Label("x")`: the label annotates the next edge; the chain carries a's ends on
                return self._operand(d, n.left, group, dag_var)
            if self._is_label(n.left):
                return self._operand(d, n.right, group, dag_var)
            left, right = self._operand(d, n.left, group, dag_var), self._operand(d, n.right, group, dag_var)
            lo, hi = (left, right) if isinstance(n.op, ast.RShift) else (right, left)
            for a in lo[1]:
                for b in hi[0]:
                    d.tasks[b].upstream.add(a)
            return (lo[0], hi[1]) if isinstance(n.op, ast.RShift) else (hi[0] if False else right[0], left[1]) if False else ((left[0], right[1]) if isinstance(n.op, ast.RShift) else (right[0], left[1]))
        if isinstance(n, ast.Call):
            ref = self._create(d, n, group, dag_var)
            if ref is None:
                raise Unresolved("a call that is not a task inside a dependency expression")
            return self._ref_ends(d, ref)
        raise Unresolved(f"dependency operand {type(n).__name__}")

    def _ref_ends(self, d: DagBuild, ref: Any) -> tuple[list[str], list[str]]:
        kind, ident = ref
        if kind in ("task", "xcom"):
            return [ident], [ident]
        if kind == "list":
            parts = [self._ref_ends(d, r) for r in ident]
            return [x for p in parts for x in p[0]], [x for p in parts for x in p[1]]
        if kind == "group":
            def _inside(g: str | None) -> bool:                      # structural: a group created with prefix_group_id=False is still nested in its parent
                while g:
                    if g == ident:
                        return True
                    g = d.groups.get(g, {}).get("parent")
                return False
            members = [t.tid for t in d.tasks.values() if _inside(t.group)]
            inner = set(members)
            roots = [t for t in members if not (d.tasks[t].upstream & inner)]
            leaves = [t for t in members if not any(t in d.tasks[o].upstream for o in members)]
            if not members:
                raise Unresolved(f"group {ident} has no tasks")
            return roots, leaves
        raise Unresolved("unknown reference")

    def _new_id(self, d: DagBuild, base: str, group: str | None, prefix_ok: bool = True) -> str:
        full = f"{group}.{base}" if group and prefix_ok and d.groups.get(group, {}).get("prefix", True) else base
        if full in d.tasks:
            raise NeedsExecution(f"task id {full!r} is created more than once")
        return full

    CHAIN = ("expand", "expand_kwargs", "partial", "override", "as_setup", "as_teardown")

    def _chain(self, n: ast.Call) -> tuple[ast.AST, list[tuple[str, ast.Call]]]:
        """`X.partial(...).expand(...).as_teardown(...)` -> (X, [("partial", call), ("expand", call), ("as_teardown", call)])."""
        ops: list[tuple[str, ast.Call]] = []
        cur: ast.AST = n
        while isinstance(cur, ast.Call) and isinstance(cur.func, ast.Attribute) and cur.func.attr in self.CHAIN:
            ops.append((cur.func.attr, cur))
            cur = cur.func.value
        ops.reverse()
        return cur, ops

    def _is_taskfn(self, d: DagBuild, n: ast.AST) -> bool:
        return isinstance(n, ast.Name) and n.id in d.names and d.names[n.id][0] == "taskfn"

    def _create(self, d: DagBuild, n: ast.Call, group: str | None, dag_var: str | None) -> Any:
        nm = dotted(n.func) or ""
        base, ops = self._chain(n)
        root_: ast.AST = n.func
        while isinstance(root_, (ast.Attribute, ast.Call)):
            root_ = root_.value if isinstance(root_, ast.Attribute) else root_.func
        if root_ is not n.func and isinstance(root_, ast.Name) and root_.id in d.names and d.names[root_.id][0] == "groupfn":
            raise NeedsExecution(f"task group function used as {root_.id}.<method>(...) (mapped or looped groups are expanded at run time)")
        if ops and not (isinstance(base, ast.Name) and base.id in d.names and d.names[base.id][0] in ("group", "list")):
            d.seen.add(id(n))
            return self._chained(d, base, ops, group, dag_var)
        if isinstance(n.func, ast.Call):                         # `fn.override(task_id=...)(args)`
            b2, o2 = self._chain(n.func)
            if o2 and all(a == "override" for a, _ in o2) and self._is_taskfn(d, b2):
                d.seen.add(id(n))
                over: dict[str, ast.AST] = {}
                for _, c in o2:
                    d.seen.add(id(c))
                    if c.args or any(k.arg is None for k in c.keywords):
                        raise NeedsExecution(".override() with positional or ** arguments")
                    over.update({k.arg: k.value for k in c.keywords if k.arg})
                return self._taskflow(d, d.names[b2.id][1], n, group, Resolver(self.module_env | d.names.get("_env", {}), self.imports), over=over)    # type: ignore[attr-defined]
        if nm in d.names and d.names[nm][0] == "groupfn":
            d.seen.add(id(n))
            return self._group_fn(d, nm, n, group, dag_var)
        h = self._helper(nm) if nm and "task_id" not in {k.arg for k in n.keywords} else None
        if h is not None and (self._adds_tasks(h[0], h[1]) or any(isinstance(x, ast.Name) and (x.id in d.names or x.id == dag_var) for a_ in [*n.args, *[k.value for k in n.keywords]] for x in ast.walk(a_))):
            d.seen.add(id(n))
            return self._run_function(d, h[0], h[1], n, group, dag_var, nm)                  # a project function that adds tasks or edges: its body is followed
        if isinstance(n.func, ast.Call) and any(isinstance(x, ast.Name) and x.id in d.names and d.names[x.id][0] == "taskfn" for x in ast.walk(n.func)):
            raise NeedsExecution("a task built with a call chain the reader does not follow")
        d.seen.add(id(n))
        kw = {k.arg: k.value for k in n.keywords if k.arg}
        res = Resolver(self.module_env | d.names.get("_env", {}), self.imports)
        # a call of a @task function
        if nm in d.names and d.names[nm][0] == "taskfn":
            return self._taskflow(d, d.names[nm][1], n, group, res)
        if isinstance(n.func, ast.Attribute) and n.func.attr in ("bind",):
            raise NeedsExecution(f"task call .{n.func.attr}() on a task")
        if "task_id" not in kw:
            if self._creates_task(n, d):
                raise NeedsExecution("a task is created by a call the reader does not follow")
            if any(isinstance(x, ast.Name) and (x.id in d.names or x.id == dag_var) for a in [*n.args, *[k.value for k in n.keywords]] for x in ast.walk(a)) and not nm.startswith(("print", "logging", "log.")):
                raise NeedsExecution(f"{nm or 'a call'}(...) receives the DAG or tasks as arguments and may add tasks or edges")
            head = nm.split(".")[0]
            mod = self.imports.get(head, "")
            if mod and not mod.startswith(("airflow", ".")) and mod.split(".")[0] not in sys.stdlib_module_names and head not in ("pendulum",):
                raise NeedsExecution(f"call to imported project code {nm}(...) inside the DAG may add tasks")
            return None
        return self._operator(d, n, nm, kw, group, dag_var, res)

    # ---- call chains: .override() .partial() .expand() .expand_kwargs() .as_setup() .as_teardown()
    def _chained(self, d: DagBuild, base: ast.AST, ops: list[tuple[str, ast.Call]], group: str | None, dag_var: str | None) -> Any:
        post = []
        while ops and ops[-1][0] in ("as_setup", "as_teardown"):
            post.insert(0, ops.pop())
        if not ops:                                              # `existing_task.as_teardown(...)` or `make().as_setup()`
            if isinstance(base, ast.Name):
                ref = d.names.get(base.id)
                if ref is None or ref[0] not in ("task", "xcom"):
                    raise Unresolved(f"{base.id} is not a task known to this reader")
            elif isinstance(base, ast.Call):
                ref = self._create(d, base, group, dag_var)
                if ref is None:
                    raise Unresolved("setup/teardown applied to something that is not a task")
            else:
                raise Unresolved("setup/teardown applied to an expression the reader does not follow")
        else:
            ref = self._mapped_or_overridden(d, base, ops, group, dag_var)
        for attr, c in post:
            self._mark_setup_teardown(d, ref, attr, c, group, dag_var)
        return ref

    def _mark_setup_teardown(self, d: DagBuild, ref: Any, attr: str, call: ast.Call, group: str | None, dag_var: str | None) -> None:
        t = d.tasks[ref[1]]
        kw = {k.arg: k.value for k in call.keywords if k.arg}
        if call.args or any(k.arg is None for k in call.keywords):
            raise NeedsExecution(f".{attr}() with positional or ** arguments")
        if attr == "as_setup":
            t.is_setup = True
            return
        t.is_teardown = True
        if "on_failure_fail_dagrun" in kw:
            v = self._res(d).value(kw["on_failure_fail_dagrun"])
            t.on_failure_fail_dagrun = bool(v)
        if "setups" in kw:                                       # each named setup is marked as a setup task and runs before this teardown
            lo, _ = self._operand(d, kw["setups"], group, dag_var)
            _, leaves = self._operand(d, kw["setups"], group, dag_var)
            for sid in dict.fromkeys(lo + leaves):
                d.tasks[sid].is_setup = True
                t.upstream.add(sid)

    def _mapped_or_overridden(self, d: DagBuild, base: ast.AST, ops: list[tuple[str, ast.Call]], group: str | None, dag_var: str | None) -> Any:
        over: dict[str, ast.AST] = {}
        partial: ast.Call | None = None
        expand: tuple[str, ast.Call] | None = None
        for a, c in ops:
            d.seen.add(id(c))
            if a == "override":
                if c.args or any(k.arg is None for k in c.keywords):
                    raise NeedsExecution(".override() with positional or ** arguments")
                over.update({k.arg: k.value for k in c.keywords if k.arg})
            elif a == "partial":
                if c.args or any(k.arg is None for k in c.keywords):
                    raise NeedsExecution(".partial() with positional or ** arguments")
                partial = c
                d.seen.add(id(c))
            elif a in ("expand", "expand_kwargs"):
                expand = (a, c)
                d.seen.add(id(c))
        if expand is None:
            raise NeedsExecution("a .partial()/.override() chain that is neither expanded nor called creates no task the reader can see")
        res = self._res(d)
        if self._is_taskfn(d, base):
            return self._taskflow(d, d.names[base.id][1], expand[1], group, res, over=over, expand=expand, partial=partial)      # type: ignore[attr-defined]
        nm = dotted(base) or ""
        if not nm or partial is None or over:
            raise NeedsExecution("a mapped task the reader cannot name (expected Operator.partial(...).expand(...) or task_fn.expand(...))")
        kw = {k.arg: k.value for k in partial.keywords if k.arg}
        if "task_id" not in kw:
            raise Unresolved("mapped operator without a literal task_id in partial()")
        return self._operator(d, partial, nm, kw, group, dag_var, res, expand=expand)

    # ---- the argument of a mapping: a literal list or another task's output; anything else cannot be decided from the file
    def _source_ir(self, d: DagBuild, v: ast.AST, t: Task, group: str | None, dag_var: str | None, res: Resolver) -> dict[str, Any]:
        if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and v.func.attr in ("map", "zip", "concat"):
            raise NeedsExecution(f"mapping over .{v.func.attr}(...): the transformation is applied at run time")
        try:
            val = res.value(v)
        except Unresolved as e:
            val = None
            why = str(e)
            xr = self._xcom_ref(d, v)
            if xr is None and isinstance(v, ast.Call):
                ref = self._create(d, v, group, dag_var)
                xr = {"xcom_from": ref[1], "key": "return_value"} if ref is not None and ref[0] == "task" else None
            if xr is not None:
                t.upstream.add(xr["xcom_from"])
                return {"kind": "xcom", "wrapper": "PlainXComArg", "task_id": xr["xcom_from"], "key": xr["key"]}
            raise NeedsExecution(f"mapping over something that is not a literal list or a task's output ({why})") from e
        if isinstance(val, list):
            return {"kind": "literal", "value": val}
        raise NeedsExecution("mapping over a value that is not a list (a dict or a scalar)")

    def _expand_ir(self, d: DagBuild, t: Task, expand: tuple[str, ast.Call], fixed_nodes: dict[str, Any], partial: dict[str, Any], op_args: bool,
                   group: str | None, dag_var: str | None, res: Resolver) -> dict[str, Any]:
        form, call = expand
        fixed: dict[str, Any] = {}
        fixed_xcom: dict[str, Any] = {}
        bad: list[str] = []
        for k, v in fixed_nodes.items():
            if not isinstance(v, ast.AST):
                fixed[k] = v
                continue
            try:
                fixed[k] = res.value(v)
            except Unresolved as e:
                xr = self._xcom_ref(d, v)
                if xr is None:
                    raise NeedsExecution(f"mapped task argument {k} is not a literal ({e})") from e
                t.upstream.add(xr["xcom_from"])
                fixed_xcom[k] = {"kind": "xcom", "wrapper": "PlainXComArg", "task_id": xr["xcom_from"], "key": xr["key"]}
                bad.append(k)
        if form == "expand_kwargs":
            if len(call.args) != 1 or call.keywords:
                raise NeedsExecution(".expand_kwargs() in a form the reader does not follow")
            return {"form": "expand_kwargs", "args": {"*": self._source_ir(d, call.args[0], t, group, dag_var, res)}}
        if call.args or not call.keywords or any(k.arg is None for k in call.keywords):
            raise NeedsExecution(".expand() with positional or ** arguments")
        args = {k.arg: self._source_ir(d, k.value, t, group, dag_var, res) for k in call.keywords}
        partial = {k: v for k, v in partial.items() if k not in args}
        return {"form": "expand", "args": args, "fixed": fixed, "fixed_unserializable": bad, "fixed_xcom": fixed_xcom, "partial": partial, "op_args": op_args}

    def _operator(self, d: DagBuild, n: ast.Call, nm: str, kw: dict[str, ast.AST], group: str | None, dag_var: str | None, res: Resolver, expand: tuple[str, ast.Call] | None = None) -> Any:
        """An operator call (or `Operator.partial(...).expand(...)`, with `expand`)."""
        head = nm.split(".")[0]
        full = self.imports.get(head, head) + nm[len(head):]
        cls = nm.split(".")[-1]
        if cls in ("DummyOperator",):
            cls, full = "EmptyOperator", "airflow.operators.empty.EmptyOperator"
        if "dag" in kw and isinstance(kw["dag"], ast.Name) and dag_var and kw["dag"].id != dag_var:
            return None                                        # belongs to another DAG of this file: read there
        is_sensor = "Sensor" in cls
        if cls in CLOCK_SENSORS:
            raise NeedsExecution(f"sensor {cls}: its target time is combined with the DAG's time zone and today's date when the DAG is parsed")
        tid_v = res.value(kw["task_id"])
        if not isinstance(tid_v, str):
            raise Unresolved("task_id is not a string")
        tid = self._new_id(d, tid_v, group, prefix_ok=True)
        mod = full.rpartition(".")[0] or None
        t = Task(tid, cls, mod or "")
        t.group, t.line = group, n.lineno
        t.module = mod or ""
        t.is_sensor = is_sensor
        d.tasks[tid] = t
        if group:
            d.groups[group]["tasks"].append(tid)
        m_fixed: dict[str, Any] = {}
        m_partial: dict[str, Any] = {}
        m_op_args = False
        for k, v in kw.items():
            if k in ("task_id", "dag", "task_group", "provide_context"):                # provide_context is accepted and dropped by Airflow 2
                continue
            if k in CALLBACKS:
                t.kwargs[k] = dotted(v) or "<callable>"
                continue
            if k == "python_callable":
                nm_ = dotted(v)
                if isinstance(v, ast.Lambda) and not v.args.defaults and not v.args.kw_defaults:
                    t.callable = self.lambda_info(v, tid)       # `python_callable=lambda: ...`: the same function, written as a def
                    continue
                if nm_ is None:
                    t.unresolved[k] = "python_callable is not a plain function name (an expression)"
                    continue
                try:
                    t.callable = self.callable_info(nm_, d.names.get("_env"))
                except Unresolved as e:
                    t.unresolved[k] = str(e)
                continue
            if k in CALLABLE_ARGS and (isinstance(v, ast.Lambda) and not v.args.defaults and not v.args.kw_defaults or isinstance(v, ast.Name) and self.find_def(v.id) is not None):
                info_ = self.lambda_info(v, f"{tid}_{k}") if isinstance(v, ast.Lambda) else self.callable_info(v.id)
                t.callable_args[k], t.callable_arg_info[k] = info_["name"], info_
                continue
            try:
                val = res.value(v)
            except Unresolved as e:
                xr = self._xcom_ref(d, v)
                if xr is not None:
                    t.upstream.add(xr["xcom_from"])
                    val = xr
                elif k in COSMETIC:
                    t.notes.append(f"{k} not a literal; left out")
                    continue
                else:
                    t.unresolved[k] = str(e)
                    continue
            if k in ("outlets", "inlets"):
                try:
                    self._set_assets(t, k, val)
                except Unresolved as e:
                    t.unresolved[k] = str(e)
            elif expand is not None and k in ("op_args", "op_kwargs", "bash_command", "env", "cwd"):          # a mapped operator's arguments that are not expanded
                if k == "op_args":
                    m_op_args = bool(val)
                elif k == "op_kwargs":
                    m_fixed = val if isinstance(val, dict) else {}
                else:
                    m_partial[k] = val
            elif k == "op_args":
                t.op_args = val if isinstance(val, list) else [val]
            elif k == "op_kwargs":
                t.op_kwargs = val if isinstance(val, dict) else {}
            elif is_sensor and k in SENSOR_PARAMS:
                t.sensor_kw[k] = val
            elif k in BASE_PARAMS:
                t.kwargs[k] = val
            elif expand is not None:
                t.partial_kwargs[k] = val
            else:
                t.args[k] = val
        if expand is not None:
            t.expand = self._expand_ir(d, t, expand, m_fixed, m_partial, m_op_args, group, dag_var, res)
        return ("task", tid)

    def _set_assets(self, t: Task, key: str, val: Any) -> None:
        """`outlets=[Asset(...), AssetAlias(...)]` / `inlets=[...]`: the IR lists each one's uri (an alias: its name); Airflow 3 also records the Asset's name and uri in `outlet_assets`."""
        names: list[str] = []
        assets: list[dict[str, str]] = []
        for x in val if isinstance(val, list) else [val]:
            if isinstance(x, dict) and "asset_obj" in x:
                o = x["asset_obj"]
                names.append(o["uri"])
                if key == "outlets" and self.major >= 3:
                    assets.append({"uri": o["uri"], "name": o["name"]})
            elif isinstance(x, dict) and "asset_alias" in x:
                names.append(x["asset_alias"])
            else:
                raise Unresolved(f"{key} entry that is not an Asset, Dataset or alias")
        if key == "outlets":
            t.outlets, t.outlet_assets = names, assets
        else:
            t.inlets = names

    def _xcom_ref(self, d: DagBuild, v: ast.AST) -> dict[str, Any] | None:
        base = v
        key = "return_value"
        if isinstance(v, ast.Subscript) and isinstance(v.slice, ast.Constant):
            base, key = v.value, str(v.slice.value)
        if isinstance(base, ast.Attribute) and base.attr == "output":
            base = base.value
        if isinstance(base, ast.Name) and base.id in d.names and d.names[base.id][0] in ("task", "xcom"):
            return {"xcom_from": d.names[base.id][1], "key": key}
        return None

    def _taskflow(self, d: DagBuild, fn: ast.FunctionDef, call: ast.Call, group: str | None, res: Resolver, over: dict[str, ast.AST] | None = None,
                  expand: tuple[str, ast.Call] | None = None, partial: ast.Call | None = None) -> Any:
        ttype, deco, flags = self._task_deco(fn) or ("", None, {})
        kwd = {k.arg: k.value for k in (deco.keywords if deco else []) if k.arg}
        kwd.update(over or {})
        name = fn.name
        if "task_id" in kwd:
            name = res.value(kwd["task_id"])
        cnt = d.counters.get(f"{group}:{name}", 0)
        d.counters[f"{group}:{name}"] = cnt + 1
        if cnt:
            name = f"{name}__{cnt}"
        tid = self._new_id(d, name, group)
        t = Task(tid, ttype, DECORATOR_MODULES.get(ttype, ""))
        t.group, t.line = group, call.lineno
        t.is_setup, t.is_teardown = bool(flags.get("is_setup")), bool(flags.get("is_teardown"))
        t.on_failure_fail_dagrun = bool(flags.get("on_failure_fail_dagrun"))
        d.tasks[tid] = t
        if group:
            d.groups[group]["tasks"].append(tid)
        try:
            t.callable = self.callable_info(fn.name, d.names.get("_env"))
        except Unresolved as e:
            t.unresolved["python_callable"] = str(e)
        for k, v in kwd.items():
            if k == "task_id":
                continue
            if k in CALLBACKS:
                t.kwargs[k] = dotted(v) or "<callable>"
                continue
            try:
                val = res.value(v)
            except Unresolved as e:
                t.unresolved[k] = str(e)
                continue
            if ttype == "DecoratedSensorOperator" and k in SENSOR_PARAMS:
                t.sensor_kw[k] = val
                continue
            if k in ("outlets", "inlets"):
                try:
                    self._set_assets(t, k, val)
                except Unresolved as e:
                    t.unresolved[k] = str(e)
                continue
            (t.kwargs if k in BASE_PARAMS else t.args)[k] = val
        t.is_sensor = ttype == "DecoratedSensorOperator"
        if expand is not None:                                   # a mapped task: `.partial(...)` values are the fixed arguments, `.expand(...)` the mapped ones
            fixed = {k.arg: k.value for k in (partial.keywords if partial else []) if k.arg}
            t.expand = self._expand_ir(d, t, expand, fixed, {}, False, group, None, res)
            return ("task", tid)
        for a in call.args:
            t.op_args.append(self._call_arg(d, a, group, t, res))
        for k in call.keywords:
            if k.arg is None:
                raise NeedsExecution("**kwargs in a task call")
            t.op_kwargs[k.arg] = self._call_arg(d, k.value, group, t, res)
        return ("task", tid)

    def _call_arg(self, d: DagBuild, a: ast.AST, group: str | None, t: Task, res: Resolver) -> Any:
        chained_taskfn = False
        if isinstance(a, ast.Call):                              # `combine(fetch.expand(x=...))`, `use(fn.override(task_id=...)(...))`: a chained @task call passed as an argument
            b_, o_ = self._chain(a)
            chained_taskfn = bool(o_) and self._is_taskfn(d, b_)
            if not chained_taskfn and isinstance(a.func, ast.Call):
                b_, o_ = self._chain(a.func)
                chained_taskfn = bool(o_) and all(x == "override" for x, _ in o_) and self._is_taskfn(d, b_)
        if isinstance(a, ast.Call) and (chained_taskfn or ((dotted(a.func) or "") in d.names and d.names[dotted(a.func) or ""][0] == "taskfn")):
            ref = self._create(d, a, group, None)
            t.upstream.add(ref[1])
            return {"xcom_from": ref[1], "key": "return_value"}
        xr = self._xcom_ref(d, a)
        if xr is not None:
            t.upstream.add(xr["xcom_from"])
            return xr
        try:
            return res.value(a)
        except Unresolved as e:
            t.unresolved[f"argument {ast.unparse(a)[:40]}"] = str(e)
            return None


# ---- IR assembly ---------------------------------------------------------------------------------------------------------------------------------------
def _template_path(root: str, name: str) -> str | None:
    if not root or not name or os.path.isabs(name) or ".." in name.replace("\\", "/").split("/"):
        return None
    cand = os.path.join(root, name)
    if not os.path.isfile(cand):
        return None
    rr, rc = os.path.realpath(root), os.path.realpath(cand)
    return cand if rc == rr or rc.startswith(rr + os.sep) else None


def secs(v: Any) -> float | None:
    return v["seconds"] if isinstance(v, dict) and "seconds" in v else (float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None)


def asset_tree(v: Any) -> Any:
    """The IR's `asset_tree` of a schedule's asset condition: a uri for a leaf, {"op": "and" | "or", "items": [...]} for a combination; a plain list means all of them."""
    if isinstance(v, list):
        return {"op": "and", "items": [asset_tree(x) for x in v]}
    if "asset_obj" in v:
        return v["asset_obj"]["uri"]
    if "asset_alias" in v:                    # an alias leaf is its name: the IR records a task's alias outlet the same way, so it links to that producer
        return v["asset_alias"]
    if "asset_cond" in v:
        return {"op": v["asset_cond"]["op"], "items": [asset_tree(x) for x in v["asset_cond"]["items"]]}
    raise Unresolved("a schedule built from something other than assets")


def tree_leaves(tree: Any) -> tuple[list[str], str]:
    if isinstance(tree, str):
        return [tree], "single"
    logic = "all" if tree["op"] == "and" else "any"
    out: list[str] = []
    for i in tree["items"]:
        sub, sl = tree_leaves(i)
        out += sub
        if sl != "single" and sl != logic:
            logic = "mixed"
    return out, logic


def asset_tt_fields(v: Any) -> dict[str, Any]:
    tree = asset_tree(v)
    leaves, logic = tree_leaves(tree)
    aliases = sorted({x["asset_alias"] for x in (v if isinstance(v, list) else [v]) if isinstance(x, dict) and "asset_alias" in x})
    return {"assets": leaves, "asset_logic": logic, "asset_tree": tree, **({"asset_aliases": aliases} if aliases else {})}


def timetable_of(node: Any, major: int) -> dict[str, Any]:
    """The IR `timetable` block for a literal schedule node (an ast node, or None when the DAG states none)."""
    if node is None:
        v: Any = None
    else:
        try:
            v = Resolver({}, {}).value(node)
        except Unresolved:
            raise Unresolved("schedule is not a literal (an asset/dataset list, a Timetable object or an expression)")
    asset_part = v if isinstance(v, dict) and ("asset_obj" in v or "asset_cond" in v or "asset_alias" in v) else v if isinstance(v, list) and v and all(isinstance(x, dict) and ("asset_obj" in x or "asset_alias" in x) for x in v) else None
    if isinstance(v, dict) and "asset_or_time" in v:
        ot = v["asset_or_time"]
        pre = "Asset" if ot["cls"].startswith("Asset") else "Dataset"
        return {"class": ot["cls"], "timezone": "UTC", "summary": f"{pre} or {ot['cron']}", **asset_tt_fields(ot["assets"]), "kind": "asset_triggered"}
    if isinstance(v, dict) and "timetable_obj" in v:                      # CronTriggerTimetable / CronDataIntervalTimetable("<cron>", timezone="UTC")
        to = v["timetable_obj"]
        return {"class": to["cls"], "cron": to["cron"], "timezone": "UTC", "summary": to["cron"],
                "kind": "cron_trigger" if to["cls"] == "CronTriggerTimetable" else "cron_data_interval"}
    if asset_part is not None:
        return {"class": "AssetTriggeredTimetable" if major == 3 else "DatasetTriggeredTimetable", "timezone": "UTC", "summary": "" if major == 3 else "Dataset", **asset_tt_fields(asset_part), "kind": "asset_triggered"}
    if v is None:
        return {"class": "NullTimetable", "timezone": "UTC", "summary": "None" if major == 2 else "", "kind": "manual"}
    if isinstance(v, str):
        if v == "@once":
            return {"class": "OnceTimetable", "timezone": "UTC", "summary": "@once" if major == 2 else "", "kind": "once"}
        if v == "@continuous":
            raise Unresolved("@continuous schedule")
        cron = PRESETS.get(v, v)
        if not re.fullmatch(r"[\d*/,\-?LW#A-Za-z]+(\s+[\d*/,\-?LW#A-Za-z]+){4,5}", cron):
            raise Unresolved(f"schedule string {v!r} is not a cron expression or preset")
        cls, kind = ("CronDataIntervalTimetable", "cron_data_interval") if major == 2 else ("CronTriggerTimetable", "cron_trigger")
        return {"class": cls, "cron": cron, "timezone": "UTC", "summary": cron if major == 2 else "", "kind": kind}
    s = secs(v)
    if s is not None:
        return {"class": "DeltaDataIntervalTimetable", "timezone": "UTC", "interval_seconds": s, "summary": str(_dt.timedelta(seconds=s)), "kind": "delta"}
    raise Unresolved("schedule is not a cron string, preset, timedelta or None")


CONN_PROVIDER = {"aws": "amazon", "s3": "amazon", "emr": "amazon", "redshift": "amazon", "gcp": "google", "google_cloud": "google", "bigquery": "google", "azure": "microsoft", "wasb": "microsoft",
                 "mssql": "microsoft", "adls": "microsoft", "spark": "spark", "dbt_cloud": "dbt", "ssh": "ssh", "sftp": "sftp"}


def conn_defaults(da: dict[str, Any], gda: dict[str, Any], module: str, args: dict[str, Any]) -> dict[str, Any]:
    """The `<provider>_conn_id` keys of the DAG's (and task group's) default_args that Airflow would pass to this operator: Airflow's `apply_defaults` hands a default_args key to
    every operator whose constructor takes it. The static reader does not know constructor signatures, so it applies a key only when the operator comes from the provider package the key
    names (`databricks_conn_id` -> `airflow.providers.databricks...`, `aws_conn_id` -> `airflow.providers.amazon...`), and never over an argument the task sets itself. A key it cannot place
    is left out, as before: the converter then uses the operator's default connection id and the report names it."""
    out: dict[str, Any] = {}
    if not module.startswith("airflow.providers."):
        return out
    provider = module.split(".")[2]
    for k, v in {**da, **gda}.items():
        if not isinstance(k, str) or not k.endswith("_conn_id") or k in args or not isinstance(v, str):
            continue
        token = k[: -len("_conn_id")]
        if token == provider or CONN_PROVIDER.get(token) == provider:
            out[k] = v
    return out


def decorated_defaults(t: "Task", da: dict[str, Any], gda: dict[str, Any]) -> dict[str, Any]:
    """The default_args values Airflow passes to a decorated task's callable: DecoratedOperator._hook_apply_defaults copies every key of the merged DAG and task-group default_args that names
    a parameter of the callable into op_kwargs, unless the call already passes it. Classic PythonOperator does not do this, and a mapped task is left alone. A parameter the call already
    fills positionally is skipped (Airflow would raise "multiple values" for it)."""
    if "Decorated" not in t.ttype or not t.callable or t.expand is not None:
        return {}
    params = [p for p in (t.callable.get("params") or []) if isinstance(p, str)]
    taken = set(params[: len(t.op_args)]) | set(t.op_kwargs)
    merged = {**da, **gda}
    return {p: merged[p] for p in params if p in merged and p not in taken}


def build_dag_ir(d: DagBuild, rd: FileReader, major: int) -> dict[str, Any]:
    kw = d.kw
    da = d.default_args
    sched_node = kw.get("schedule", kw.get("schedule_interval", kw.get("timetable")))
    sched_ast = sched_node if isinstance(sched_node, ast.AST) else None
    if major == 2 and not any(k in kw for k in ("schedule", "schedule_interval", "timetable")):
        sched_ast = ast.Constant({"seconds": 86400.0})                     # Airflow 2 runs a DAG that states no schedule once a day (timedelta(days=1)); Airflow 3's default is no schedule
    if "timetable" in kw and "schedule" not in kw and "schedule_interval" not in kw:
        raise Unresolved("timetable= object")
    tt = timetable_of(sched_ast, major)
    start = kw.get("start_date", da.get("start_date"))
    start_rel = start.get("relative") if isinstance(start, dict) else None
    start_s = start["datetime"].replace("T", " ", 1) if isinstance(start, dict) and "datetime" in start else None
    if isinstance(start, dict) and "relative" in start:
        start, start_s = None, None
        d.notes.append(f"start_date is relative to the parse time ({start_rel}); there is no fixed start date to record")
    if start is not None and start_s is None:
        raise Unresolved("start_date is not a literal datetime")
    tasks_ir = []
    roots_search = [*(kw.get("template_searchpath") or [] if isinstance(kw.get("template_searchpath"), list) else [kw["template_searchpath"]] if kw.get("template_searchpath") else []), str(rd.path.parent)]
    down: dict[str, set[str]] = {tid: set() for tid in d.tasks}
    for t in d.tasks.values():
        for u in t.upstream:
            if u not in d.tasks:
                raise Unresolved(f"edge from unknown task {u}")
            down[u].add(t.tid)
    for t in d.tasks.values():
        gda: dict[str, Any] = {}
        gid_ = t.group
        chain_: list[dict[str, Any]] = []
        while gid_ and gid_ in d.groups:                                   # TaskGroup(default_args=...) overrides the DAG's for the tasks inside it (inner groups last)
            chain_.append(d.groups[gid_].get("default_args") or {})
            gid_ = d.groups[gid_]["parent"]
        for g_ in reversed(chain_):
            gda.update(g_)
        eff = {**{k: v for k, v in da.items() if k in BASE_PARAMS and k != "start_date"}, **{k: v for k, v in gda.items() if k in BASE_PARAMS}, **t.kwargs}
        sensor_ir = None
        if t.is_sensor:                                                    # a sensor's settings: the operator's, else default_args', else the base class default
            st = {**SENSOR_DEFAULTS, **{k: v for k, v in da.items() if k in SENSOR_PARAMS}, **{k: v for k, v in gda.items() if k in SENSOR_PARAMS}, **t.sensor_kw}
            sensor_ir = {"poke_interval": secs(st["poke_interval"]), "timeout": secs(st["timeout"]), "mode": str(st["mode"]), "soft_fail": bool(st["soft_fail"]), "exponential_backoff": bool(st["exponential_backoff"]),
                         "silent_fail": bool(st["silent_fail"]), "never_fail": bool(st["never_fail"])}
        rd_s = secs(eff.get("retry_delay"))
        cbs = [a for a in CALLBACKS if eff.get(a)]
        cb_fns: dict[str, Any] = {}
        for a in cbs:
            v = eff[a]
            name = v.get("_name") if isinstance(v, dict) else v
            if name and name in rd.defs:
                cb_fns[a] = [rd.callable_info(name)]
            elif name:
                cb_fns[a] = [{"name": name.split(".")[-1], "module": None}]
        for k_, v_ in conn_defaults(da, gda, t.module or "", t.args).items():   # Airflow applies a default_args `<provider>_conn_id` to every operator that takes it
            t.args[k_] = v_
        for k_, v_ in decorated_defaults(t, da, gda).items():            # a @task callable's parameter the call leaves out comes from default_args (DecoratedOperator._hook_apply_defaults)
            t.op_kwargs[k_] = v_
        template_fields = {k: v for k, v in t.args.items() if isinstance(v, (str, list, dict))}
        if t.ttype == "BashOperator" or t.ttype == "_BashDecoratedOperator":
            template_fields = {k: v for k, v in t.args.items() if k in ("bash_command", "env", "cwd")}
        if t.ttype in ("PythonOperator", "_PythonDecoratedOperator"):
            template_fields = {k: v for k, v in t.args.items() if k in ("templates_dict",)}
            if t.op_args:
                template_fields["op_args"] = t.op_args
            if t.op_kwargs:
                template_fields["op_kwargs"] = t.op_kwargs
        files: dict[str, str] = {}
        missing: dict[str, str] = {}
        for f, val in template_fields.items():
            if isinstance(val, str) and val.endswith(TEMPLATE_EXTS):
                found = next((c for r in roots_search for c in [_template_path(r, val)] if c), None)
                if found:
                    files[f] = Path(found).read_text(encoding="utf-8")
                else:
                    missing[f] = val
        tir: dict[str, Any] = {
            "task_id": t.tid, "type": t.ttype, "module": t.module, "group": t.group, "upstream": sorted(t.upstream), "downstream": sorted(down[t.tid]),
            "retries": int(eff.get("retries", 0) if not isinstance(eff.get("retries"), dict) else 0), "retry_delay_s": rd_s if rd_s is not None else (300.0 if major == 2 else 300.0),
            "pool": eff.get("pool") if eff.get("pool") not in (None, "default_pool") else None, "do_xcom_push": bool(eff.get("do_xcom_push", True)), "sensor": sensor_ir, "operator_class": None,
            "trigger_rule": "all_done_setup_success" if t.is_teardown else {"none_failed_or_skipped": "none_failed_min_one_success"}.get(str(eff.get("trigger_rule", "all_success")), str(eff.get("trigger_rule", "all_success"))), "owner": eff.get("owner", "airflow"), "queue": eff.get("queue") if eff.get("queue") not in (None, "default") else None,
            "execution_timeout_s": secs(eff.get("execution_timeout")), "expand": t.expand, "is_mapped": t.expand is not None, "loop": None, "cosmos": None, "is_setup": t.is_setup, "is_teardown": t.is_teardown,
            "on_failure_fail_dagrun": t.on_failure_fail_dagrun, "short_circuit_hard": True, "depends_on_past": bool(eff.get("depends_on_past", False)), "wait_for_downstream": bool(eff.get("wait_for_downstream", False)),
            "max_active_tis_per_dag": eff.get("max_active_tis_per_dag"), "max_active_tis_per_dagrun": eff.get("max_active_tis_per_dagrun"), "pool_slots": eff.get("pool_slots", 1),
            "retry_exponential_backoff": bool(eff.get("retry_exponential_backoff", False)), "max_retry_delay_s": secs(eff.get("max_retry_delay")), "sla_s": secs(eff.get("sla")),
            "callback_fns": cb_fns, "callbacks": cbs, "outlets": t.outlets, "outlet_assets": t.outlet_assets, "inlets": t.inlets, "template_fields": template_fields, "params": {}, "mapped_group": None,
            "args": {k: v for k, v in t.args.items()}, "callable_args": dict(t.callable_args), "callable_arg_info": dict(t.callable_arg_info)}
        if t.expand is not None:                                           # a mapped operator keeps its non-expanded arguments in partial_kwargs, as airflow_ir.py records them
            tir["args"] = {"partial_kwargs": dict(t.partial_kwargs)} if t.partial_kwargs else {}
            tir["template_fields"] = {}
            files = {}
        if files:
            tir["template_files"] = files
        if missing:
            tir["template_missing"] = missing
        if t.callable:
            tir["callable"] = t.callable
            tir["op_args"] = t.op_args
            tir["op_kwargs"] = t.op_kwargs
        tir["static"] = {"line": t.line, **({"notes": t.notes} if t.notes else {})}
        tasks_ir.append(tir)
    notes = list(d.notes)
    if any(isinstance(v, dict) and "_name" in v for v in da.values()):
        notes.append("callbacks are known by name; their source is included when the function is defined in this file")
    ir: dict[str, Any] = {
        "dag_id": d.dag_id, "file": rd.rel, "description": kw.get("description"), **({"template_searchpath": [str(x) for x in (kw["template_searchpath"] if isinstance(kw["template_searchpath"], list) else [kw["template_searchpath"]])]} if kw.get("template_searchpath") else {}),
        "tags": sorted(kw.get("tags") or []), "catchup": bool(kw.get("catchup", major == 2)), "max_active_runs": kw.get("max_active_runs", 16), "start_date": start_s,
        "is_subdag": False, "parent_dag_id": None, "timetable": tt,
        "default_args": {k: ({"repr": v["repr"]} if isinstance(v, dict) and "_name" in v else v) for k, v in da.items() if k != "start_date"},
        "user_defined_macros": {}, "user_defined_macro_functions": [], "params": kw.get("params") if isinstance(kw.get("params"), dict) else {},
        "dag_settings": {k: kw[k] for k in ("fail_stop", "max_active_tasks", "max_active_runs", "dagrun_timeout", "max_consecutive_failed_dag_runs", "render_template_as_native_obj", "is_paused_upon_creation", "concurrency") if k in kw},
        "callback_fns": {}, "sla_miss_callback": bool(kw.get("sla_miss_callback")), "has_callbacks": any(kw.get(a) for a in ("on_failure_callback", "on_success_callback", "sla_miss_callback")),
        "cosmos_groups": [], "mapped_groups": {}, "tasks": tasks_ir,
        **({"databricks_workflows": {g: {**v["databricks_workflow"], "tasks": list(v["tasks"])} for g, v in d.groups.items() if "databricks_workflow" in v}}
           if any("databricks_workflow" in v for v in d.groups.values()) else {}),
        "static": {"status": "partial" if notes else "complete", "notes": notes, **({"expanded": d.expanded[:6]} if d.expanded else {})}}
    for a in ("on_failure_callback", "on_success_callback"):
        if kw.get(a):
            nm = kw[a]
            ir["callback_fns"][a] = [rd.callable_info(nm)] if nm in rd.defs else [{"name": str(nm).split(".")[-1], "module": None}]
    return ir


MAX_SOURCE_BYTES = 2_000_000                  # a DAG or helper module larger than this is not read (a hand-written DAG file is never this big)
ESCAPED: dict[str, str] = {}                  # path -> why it was not read; reset by extract() and reported under needs_execution


def within(f: Path, root: Path) -> bool:
    """`f` really lives under `root`: symlinks are resolved first, so a link that points outside the repository is not inside it."""
    try:
        return f.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def unreadable(f: Path, root: Path) -> str | None:
    """Why `f` must not be read (a symlink out of `root`, or too large), else None. Recorded in ESCAPED so the report says what was left out."""
    if not within(f, root):
        why = f"{f.name} resolves outside {root.name}/ (a symlink out of the repository); it was not read"
    else:
        try:
            big = f.stat().st_size > MAX_SOURCE_BYTES
        except OSError:
            return None
        why = f"{f.name} is larger than {MAX_SOURCE_BYTES // 1_000_000} MB; it was not read" if big else None
    if why:
        ESCAPED.setdefault(str(f), why)
    return why


def discover(folder: Path) -> list[Path]:
    skip = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".tox"}
    return sorted(p for p in folder.rglob("*.py") if not any(part in skip for part in p.relative_to(folder).parts) and not unreadable(p, folder))


def import_roots(folders: list[Path]) -> list[Path]:
    roots: list[Path] = []
    for f in folders:
        cands = [f, f.parent / "plugins"]
        for anc in [f, *list(f.parents)[:4]]:
            if anc.name == "dags":
                cands += [anc, anc.parent / "plugins"]
                break
        for c in cands:
            if c.is_dir() and c not in roots:
                roots.append(c)
    return roots


def source_files(roots: list[Path], cap: tuple[int, int] = (3000, 8_000_000)) -> dict[str, str]:
    out: dict[str, str] = {}
    total = 0
    for r in roots:
        for f in sorted(Path(r).rglob("*.py")):
            if any(part in ("__pycache__", ".venv", "venv", "node_modules", ".git") for part in f.parts):
                continue
            if unreadable(f, Path(r)):
                continue
            key = str(f.resolve())
            if key in out:
                continue
            try:
                t = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            out[key] = t
            total += len(t)
            if len(out) > cap[0] or total > cap[1]:
                return {}
    return out


def passthrough_base(name: str, module: str, roots: list[Path], depth: int = 0) -> tuple[str, str] | None:
    """(stock class, its Airflow module) for an operator class defined in the project's own code (`from include.ops import MyPythonOperator`) that adds nothing
    to an Airflow operator it subclasses: no body, or only an `__init__` that hands every argument to `super().__init__`. Such a task is the stock operator, whose
    arguments the reader already has. None for anything else: a class with methods, attributes or an `__init__` that does more is the project's own behaviour."""
    if depth > 3 or not module or module.split(".")[0] == "airflow":
        return None
    rel = Path(*module.split("."))
    f = next((c for r in roots for c in (r / rel.with_suffix(".py"), r / rel / "__init__.py") if c.is_file()), None)
    if f is None:
        return None
    home = next((r for r in roots if within(f, r)), None)
    if home is None or unreadable(f, home):
        ESCAPED.setdefault(str(f), f"{f.name} resolves outside the import roots (a symlink out of the repository); it was not read")
        return None
    try:
        tree = ast.parse(f.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        return None
    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name), None)
    if cls is None or len(cls.bases) != 1 or cls.keywords or cls.decorator_list:
        return None
    body = [st for st in cls.body if not (isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant))]
    for st in body:
        if isinstance(st, ast.Pass):
            continue
        if not (isinstance(st, ast.FunctionDef) and st.name == "__init__" and not st.decorator_list):
            return None
        a = st.args
        inner = [x for x in st.body if not (isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant)) and not isinstance(x, ast.Pass)]
        if a.args[1:] or a.kwonlyargs or a.posonlyargs or len(inner) != 1:
            return None
        c = inner[0].value if isinstance(inner[0], ast.Expr) else None
        ok_func = isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "__init__" and isinstance(c.func.value, ast.Call) and getattr(c.func.value.func, "id", None) == "super" and not c.func.value.args
        star = {x.value.id for x in (c.args if ok_func else []) if isinstance(x, ast.Starred) and isinstance(x.value, ast.Name)}
        kws = {k.value.id for k in (c.keywords if ok_func else []) if k.arg is None and isinstance(k.value, ast.Name)}
        if not ok_func or len(c.args) != len(star) or len(c.keywords) != len(kws) or star != ({a.vararg.arg} if a.vararg else set()) or kws != ({a.kwarg.arg} if a.kwarg else set()) or not a.kwarg:
            return None
    base = dotted(cls.bases[0]) or ""
    imports: dict[str, str] = {}
    for n in tree.body:
        if isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            for al in n.names:
                imports[al.asname or al.name] = f"{n.module}.{al.name}"
    head, _, rest = base.partition(".")
    full = imports.get(head, f"{module}.{head}") + (f".{rest}" if rest else "")
    bmod, _, bname = full.rpartition(".")
    if bmod.split(".")[0] == "airflow":
        return bname, bmod
    return passthrough_base(bname, bmod, roots, depth + 1)


def extract(folders: list[Path], major: int = 2, extra_roots: list[Path] | None = None) -> dict[str, Any]:
    folders = [f.resolve() for f in folders]
    _READERS.clear()
    ESCAPED.clear()
    roots = [*[r.resolve() for r in (extra_roots or []) if r.is_dir()], *import_roots(folders)]
    dags: list[dict[str, Any]] = []
    needs: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for folder in folders:
        for path in discover(folder):
            try:
                rd = FileReader(path, folder, major, roots)
            except SyntaxError as e:
                errors[os.path.relpath(path, folder)] = f"SyntaxError: {e.msg} (line {e.lineno})"
                continue
            except (OSError, ValueError) as e:
                errors[os.path.relpath(path, folder)] = f"{type(e).__name__}: {e}"[:200]
                continue
            if not rd.is_airflow_file():
                continue
            rd.find_dags()
            for r in rd.file_reasons:
                needs.append({"file": rd.rel, "dag_id": None, "reasons": [r]})
            if not rd.dags and not rd.file_reasons:
                has_factory_call = any(isinstance(s, (ast.Expr, ast.Assign)) and isinstance(getattr(s, "value", None), ast.Call)
                                       and not (rd.imports.get((dotted(s.value.func) or "").split(".")[0], "airflow").startswith(("airflow", "datetime", "pendulum", "os", "logging", "sys")))
                                       for s in rd.tree.body)
                if has_factory_call and any(v.startswith(("airflow", ".")) or "airflow" in v for v in rd.imports.values()):
                    needs.append({"file": rd.rel, "dag_id": None, "reasons": ["no DAG(...) or @dag in this file, but it calls imported code at module level and imports Airflow: it may build DAGs through a factory"]})
            for d in rd.dags:
                reasons = list(d.reasons)
                if not reasons:                                   # every call that creates a task must have been followed: a miss would be a task silently absent from the IR
                    expected = {id(n): n for st in d.body for n in ast.walk(st) if isinstance(n, ast.Call) and (any(k.arg == "task_id" for k in n.keywords) or (dotted(n.func) in rd.defs and rd._decorated_task_def(rd.defs[dotted(n.func)])))}
                    for st in d.body:                                          # `fn.override(...)(...)`-style: a call whose function expression names a task function
                        for n in ast.walk(st):
                            if isinstance(n, ast.Call) and isinstance(n.func, ast.Call) and any(isinstance(x, ast.Name) and x.id in d.names and d.names[x.id][0] == "taskfn" for x in ast.walk(n.func)):
                                expected[id(n)] = n
                    for st in d.body:                                          # `.expand(...)` / `.expand_kwargs(...)` on a task function or on `Operator.partial(...)`: a mapped task
                        for n in ast.walk(st):
                            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("expand", "expand_kwargs"):
                                root, _ops = rd._chain(n)
                                if (isinstance(root, ast.Name) and root.id in d.names and d.names[root.id][0] == "taskfn") or any(a == "partial" for a, _ in _ops):
                                    expected[id(n)] = n
                    missed = [n.lineno for i, n in expected.items() if i not in d.seen and not any(k.arg == "dag" and isinstance(k.value, ast.Name) and k.value.id != d.var for k in n.keywords)]
                    if missed:
                        reasons.append(f"{len(missed)} task-creating call(s) were not followed (first at line {missed[0]})")
                for t in d.tasks.values():
                    for k, why in t.unresolved.items():
                        reasons.append(f"task {t.tid}: {k}: {why}")
                if not reasons:
                    try:
                        dir_ = build_dag_ir(d, rd, major)
                        cls_roots = [*roots, *[a.parent for a in [folder, *folder.parents][:5] if a.name == "dags"]]
                        for t_ in dir_["tasks"]:                              # `class MyPythonOperator(PythonOperator)` with nothing of its own: the stock operator
                            b_ = passthrough_base(t_["type"], t_.get("module") or "", cls_roots) if (t_.get("module") or "airflow").split(".")[0] != "airflow" else None
                            if b_:
                                t_.update({"orig_type": t_["type"], "type": b_[0], "module": b_[1]})
                        dags.append(dir_)
                        continue
                    except Unresolved as e:
                        reasons.append(str(e))
                needs.append({"file": rd.rel, "dag_id": d.dag_id if not d.dag_id.startswith("<") else None, "reasons": reasons[:12]})
    srcs = source_files(roots)
    for p_, why in sorted(ESCAPED.items()):
        if not any(why in n["reasons"] for n in needs):
            needs.append({"file": os.path.relpath(p_, folders[0]) if folders else p_, "dag_id": None, "reasons": [why]})
    dags.sort(key=lambda x: (x["dag_id"], str(x.get("file"))))
    return {"airflow_version": f"{major} (assumed; read statically)", "ir_kind": "static", "airflow_major_assumed": major, "dags": dags, "import_errors": dict(sorted(errors.items())), "needs_execution": needs,
            "source_roots": [str(r) for r in roots], "source_files": srcs, "package_versions": {},
            "static": {"dags_read": len(dags), "needs_execution": len(needs), "note": "read without importing Airflow or running any DAG code; DAGs under needs_execution are not in `dags`"}}


def merge_runtime(static_ir: dict[str, Any], runtime_ir: dict[str, Any]) -> dict[str, Any]:
    """Add the DAGs of an `airflow_ir.py --execute` IR (run only for the needs_execution DAGs) to the static IR; a DAG both have keeps the static one."""
    have = {d["dag_id"] for d in static_ir["dags"]}
    extra = [d for d in runtime_ir.get("dags", []) if d["dag_id"] not in have]
    out = dict(static_ir)
    out["dags"] = sorted([*static_ir["dags"], *[{**d, "static": {"status": "runtime"}} for d in extra]], key=lambda x: (x["dag_id"], str(x.get("file"))))
    served = {d["dag_id"] for d in extra}
    served_files = {str(d.get("file") or "").replace("\\", "/") for d in runtime_ir.get("dags", [])}
    out["needs_execution"] = [n for n in static_ir["needs_execution"] if n.get("dag_id") not in served
                              and not (n.get("dag_id") is None and str(n.get("file") or "").replace("\\", "/") in served_files)]   # a file-level entry the run read
    for k in ("airflow_version", "package_versions"):
        out[k] = runtime_ir.get(k) or out.get(k)
    out["source_files"] = {**static_ir.get("source_files", {}), **runtime_ir.get("source_files", {})}
    out["import_errors"] = {**static_ir.get("import_errors", {}), **runtime_ir.get("import_errors", {})}
    return out


def src_layout_roots(roots: list[Path]) -> list[Path]:
    """`<root>/src` for each import root laid out as an installable package (a `src/` folder beside pyproject.toml, setup.py or setup.cfg): the project's
    own image installs it, so its packages import from there; adding the folder stands in for that install."""
    out: list[Path] = []
    for r in roots:
        s = r / "src"
        if s.is_dir() and any((r / f).is_file() for f in ("pyproject.toml", "setup.py", "setup.cfg")) and s not in roots and s not in out:
            out.append(s)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, default=Path("ir.json"))
    ap.add_argument("--airflow-major", type=int, choices=[2, 3], default=2, help="the Airflow major version the project runs: catchup's default and a cron string's timetable class differ")
    ap.add_argument("--merge-runtime", type=Path, help="an IR written by `airflow_ir.py --execute` for the needs_execution DAGs: its DAGs are added to the static IR")
    ap.add_argument("--pythonpath", type=Path, action="append", default=[], help="extra root to look for same-repo modules under (e.g. the repo root when the DAG folder is nested deeper), repeatable; the DAG folder, its parent and plugins/ are always searched. Nothing is imported")
    ap.add_argument("--no-expand", action="store_true", help="do not expand loops, comprehensions, factories or dag-factory YAML (they are reported as needs_execution)")
    a = ap.parse_args(argv)
    a.pythonpath = [*a.pythonpath, *src_layout_roots([p_.resolve() for p_ in a.pythonpath])]
    global EXPAND
    EXPAND = not a.no_expand
    import migration_status as MS
    MS.current().phase("inventory", done=0, units_total=None, stubbed=0, deferred=0, current="reading DAG files without executing them")
    ir = extract(a.folders, a.airflow_major, a.pythonpath)
    if a.merge_runtime:
        ir = merge_runtime(ir, json.loads(a.merge_runtime.read_text(encoding="utf-8")))
    a.out.write_text(json.dumps(ir, indent=1, default=str) + "\n", encoding="utf-8")
    n_tasks = sum(len(d["tasks"]) for d in ir["dags"])
    MS.current().update(total=len(ir["dags"]), done=len(ir["dags"]), deferred=len(ir["needs_execution"]), current=None)
    print(f"static IR: {len(ir['dags'])} DAGs, {n_tasks} tasks read without executing anything; {len(ir['needs_execution'])} item(s) need execution; {len(ir['import_errors'])} file(s) did not parse")
    for n in ir["needs_execution"][:10]:
        print(f"  needs_execution: {n.get('dag_id') or n['file']}: {n['reasons'][0][:140]}")
    if ir["needs_execution"]:
        print("  for those only: python3 airflow_ir.py <dags_folder> --out runtime_ir.json --execute   (inside a container with no network and no credentials), then re-run with --merge-runtime runtime_ir.json")
    return 0


if __name__ == "__main__":
    if os.name == "nt" and not sys.flags.utf8_mode:      # Windows: DAG files and generated code are UTF-8, but open() defaults to the ANSI code page
        import subprocess
        raise SystemExit(subprocess.call([sys.executable, "-X", "utf8", *sys.argv]))
    import migration_status as MS                            # MIGRATION_STATUS lines on stderr; status.json when MIGRATION_STATUS_FILE is set
    raise SystemExit(MS.run_main("airflow", main))
