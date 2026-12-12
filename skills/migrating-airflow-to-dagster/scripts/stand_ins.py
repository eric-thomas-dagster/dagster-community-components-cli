"""Stand-ins for modules a DAG file imports that are not installed and not in the project (`airflow_ir.py --stand-in-missing`).

Used only by the guarded execution path, to read a DAG's structure (tasks, dependencies, schedule) when the file imports a helper module or
a package the extraction environment does not have. Nothing is hidden:
  - every value from a stand-in prints as `AF_STAND_IN(<module>.<name>)`;
  - a task built from a stand-in class is a placeholder operator whose type names the missing class (the converter stubs it);
  - a callable from a stand-in has no source (the converter stubs the task);
  - each DAG records the stand-in modules its file imported (`stand_ins`), and the converter adds a degraded caveat naming them.
Airflow's own modules (`airflow.*`) never get a stand-in: a removed Airflow import path stays an import error.
"""
from __future__ import annotations

import importlib.abc
import importlib.machinery
import sys
import types
from typing import Any

MARK = "__af_stand_in__"
NEVER = ("airflow", "_pytest", "pytest", "pkg_resources", "setuptools", "importlib", "encodings", "zoneinfo")
_created: set[str] = set()
_roots: tuple[str, ...] = ()


def _name(obj: Any) -> str | None:
    return getattr(type(obj), MARK, None) if not isinstance(obj, type) else getattr(obj, MARK, None)


class _Meta(type):
    def __getattr__(cls, attr: str) -> Any:
        if attr.startswith("__") and attr.endswith("__"):
            raise AttributeError(attr)
        return make(f"{cls.__dict__.get(MARK, cls.__name__)}.{attr}")

    def __repr__(cls) -> str:
        return f"AF_STAND_IN({cls.__dict__.get(MARK)})"

    __str__ = __repr__


class StandIn(metaclass=_Meta):
    """A value, function or class from a missing module: usable anywhere a DAG file touches it at import time, never mistaken for real."""

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:
        if "task_id" in kwargs:                               # `MissingOperator(task_id=..., ...)`: a placeholder task the converter stubs
            return _placeholder_task(cls.__dict__.get(MARK, cls.__name__), kwargs)
        return super().__new__(cls)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def __getattr__(self, attr: str) -> Any:
        if attr.startswith("__") and attr.endswith("__"):
            raise AttributeError(attr)
        return make(f"{_name(self)}.{attr}")()

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return make(f"{_name(self)}()")()

    def __getitem__(self, key: Any) -> Any:
        return make(f"{_name(self)}[{key!r}]")()

    def __iter__(self):
        return iter(())

    def __len__(self) -> int:
        return 0

    def __bool__(self) -> bool:
        return True

    def __repr__(self) -> str:
        return f"AF_STAND_IN({_name(self)})"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return repr(self)

    # comparisons are False and arithmetic yields the stand-in, so a stand-in that reaches library state (a logging handler's level, a
    # numeric setting) cannot crash the process; the value still prints AF_STAND_IN(...) wherever it lands
    def __lt__(self, other: Any) -> bool:
        return False

    __le__ = __gt__ = __ge__ = __lt__

    def __eq__(self, other: Any) -> bool:
        return self is other

    def __hash__(self) -> int:
        return id(self)

    def __int__(self) -> int:
        return 0

    __index__ = __int__

    def __float__(self) -> float:
        return 0.0

    def _same(self, *a: Any) -> Any:
        return self

    __add__ = __radd__ = __sub__ = __rsub__ = __mul__ = __rmul__ = __truediv__ = __rtruediv__ = __floordiv__ = __mod__ = __neg__ = _same
    __or__ = __ror__ = __and__ = __rand__ = _same

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *a: Any) -> bool:
        return False

    def __rshift__(self, other: Any) -> Any:
        return other

    def __rrshift__(self, other: Any) -> Any:
        return self

    __lshift__, __rlshift__ = __rrshift__, __rshift__


def make(qualname: str) -> type:
    leaf = qualname.rsplit(".", 1)[-1].strip("()[]'\" ") or "stand_in"
    cls = _Meta(leaf if leaf.isidentifier() else "stand_in", (StandIn,), {MARK: qualname, "__module__": "af_stand_in"})
    return cls


def _placeholder_task(qualname: str, kwargs: dict[str, Any]) -> Any:
    try:
        from airflow.sdk import BaseOperator                  # Airflow 3
    except ImportError:
        from airflow.models.baseoperator import BaseOperator  # Airflow 2
    import inspect
    base = set(inspect.signature(BaseOperator.__init__).parameters)
    leaf = qualname.rsplit(".", 1)[-1]
    cls = type(leaf if leaf.isidentifier() else "StandInOperator", (BaseOperator,), {
        MARK: qualname, "__module__": "af_stand_in", "execute": lambda self, context: None})
    return cls(**{k: v for k, v in kwargs.items() if k in base})


class _Finder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Last on sys.meta_path: only a module no other finder can find gets a stand-in."""

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> Any:
        if fullname.split(".")[0] in NEVER or not _imported_from_dag_folder(fullname):
            return None
        return importlib.machinery.ModuleSpec(fullname, self, is_package=True)

    def create_module(self, spec: Any) -> Any:
        m = types.ModuleType(spec.name)
        m.__path__ = []                                       # a package, so `import a.b.c` works below it
        m.__getattr__ = lambda attr, _n=spec.name: (_ for _ in ()).throw(AttributeError(attr)) if attr.startswith("__") else make(f"{_n}.{attr}")  # type: ignore[attr-defined]
        setattr(m, MARK, spec.name)
        _created.add(spec.name)
        return m

    def exec_module(self, module: Any) -> None:
        pass


def _imported_from_dag_folder(fullname: str) -> bool:
    """Only an import written in a file under the DAG folders gets a stand-in (or one below a stand-in package): a library's own optional import
    (`try: import x / except ImportError`) keeps failing as it would, so installed code behaves as it does without this module."""
    parent = fullname.rsplit(".", 1)[0]
    if "." in fullname and parent in _created:
        return True
    f = sys._getframe(1)
    while f is not None:
        fn = f.f_code.co_filename
        if not (fn.startswith("<") or "importlib" in fn or fn == __file__):
            import os
            rp = os.path.realpath(fn)
            return any(rp.startswith(r) for r in _roots) and "site-packages" not in rp.split(os.sep)   # a virtualenv committed to the repo is installed code
        f = f.f_back
    return False


def install(roots: list[str]) -> None:
    """`roots`: the DAG folders and the project's own import roots; only imports written in files below them get stand-ins."""
    import os
    global _roots
    _roots = tuple(os.path.join(os.path.realpath(r), "") for r in roots)
    if not any(isinstance(f, _Finder) for f in sys.meta_path):
        sys.meta_path.append(_Finder())


def created() -> set[str]:
    return set(_created)


def used_by(module_globals: dict[str, Any]) -> list[str]:
    """The stand-in modules a DAG file's module refers to (imported whole, or a name imported from one), each by its full dotted name."""
    out: set[str] = set()
    for v in module_globals.values():
        n = getattr(v, MARK, None) if isinstance(v, types.ModuleType) else _name(v)
        if not isinstance(n, str):
            continue
        parts = n.split(".")
        mod = next((".".join(parts[:i]) for i in range(len(parts), 0, -1) if ".".join(parts[:i]) in _created), None)
        if mod:
            out.add(mod)
    return sorted(out)
