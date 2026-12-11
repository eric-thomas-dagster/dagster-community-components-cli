"""The consumed / refused / ignored operator arguments of every provider shim and registry resource plan, read from the converter's own code (so the table cannot drift).

For each operator the converter maps (registry_map.RESOURCE_PLANS and the provider_ops shims) the function that builds the step is parsed (ast), together with the module helpers it passes its
argument dictionary to, and the argument names it touches are collected:

  consumed  read with `a.get("x")`, `a["x"]`, `"x" in a`, or through a loop over a constant list of names (RUN_NOW_KEYS, ...); for a shim's `fields` the names it lists
  refused   named in `_refuse(a, (...))`: set to a non-default value they make the plan decline, and the plain-Python shim (or a stub) runs instead, with the reason in the report
  ignored   everything else the operator sets: at conversion time the converter names each one in a `degraded` caveat (registry plans: `registry_map.plan_or_reason`; shims:
            `provider_ops.unconsumed_args`), except the generic arguments in GENERIC_ARGS and values equal to a recorded constructor default (provider_ops.DEFAULT_ARGS)

Generate: `python3 provider_args.py --write ../reference/provider-arg-table.md`; `tests/test_provider_args.py` fails when the file differs from `render()`.
The idea of a per-argument consumed / ignored table is from Databricks flowx (Apache-2.0); this implementation is our own.
"""
from __future__ import annotations

import ast
import inspect
import sys
import textwrap
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
import provider_ops as P  # noqa: E402
import provider_ops_more  # noqa: E402
import registry_map as RM  # noqa: E402

provider_ops_more.register()                                       # the further shims join P.HANDLERS, as in convert_ir
BASES = {"a", "args"}


def _consts(mod: Any) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k, v in vars(mod).items():
        if isinstance(v, (tuple, list, set, frozenset)) and v and all(isinstance(x, str) for x in v):
            out[k] = sorted(v)
    return out


def _strs(node: ast.AST, consts: dict[str, list[str]]) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    if isinstance(node, ast.Name) and node.id in consts:
        return list(consts[node.id])
    return []


class _Visit(ast.NodeVisitor):
    def __init__(self, mod: Any, bases: set[str], seen: set[str]) -> None:
        self.mod, self.bases, self.seen = mod, bases, seen
        self.consts = _consts(mod)
        self.consumed: set[str] = set()
        self.refused: set[str] = set()
        self.loopvars: dict[str, list[str]] = {}
        self.uses_handler_ok = False

    def visit_For(self, n: ast.For) -> None:
        if isinstance(n.target, ast.Name):
            self.loopvars[n.target.id] = _strs(n.iter, self.consts)
        self.generic_visit(n)

    def visit_comprehension(self, n: ast.comprehension) -> None:
        if isinstance(n.target, ast.Name):
            self.loopvars[n.target.id] = _strs(n.iter, self.consts)
        self.generic_visit(n)

    def _names(self, node: ast.AST) -> list[str]:
        if isinstance(node, ast.Name) and node.id in self.loopvars:
            return self.loopvars[node.id]
        return _strs(node, self.consts) if isinstance(node, ast.Constant) else []

    def visit_Call(self, n: ast.Call) -> None:
        f = n.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in self.bases and f.attr in ("get", "pop", "setdefault") and n.args:
            self.consumed.update(self._names(n.args[0]))
        if isinstance(f, ast.Name) and f.id == "_refuse" and len(n.args) >= 2:
            names = _strs(n.args[1], self.consts)
            self.refused.update(names)
        if isinstance(f, ast.Name) and f.id == "_handler_ok":
            self.uses_handler_ok = True
        if isinstance(f, ast.Name) and f.id not in self.seen and callable(getattr(self.mod, f.id, None)) and inspect.isfunction(getattr(self.mod, f.id)):
            idx = [i for i, x in enumerate(n.args) if isinstance(x, ast.Name) and x.id in self.bases]
            if idx:                                                   # a helper that receives the argument dictionary
                self.seen.add(f.id)
                fn = getattr(self.mod, f.id)
                try:
                    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
                except (OSError, TypeError):
                    tree = None
                if tree is not None:
                    params = [p.arg for p in tree.body[0].args.args]               # type: ignore[attr-defined]
                    sub = _Visit(self.mod, {params[i] for i in idx if i < len(params)}, self.seen)
                    sub.visit(tree)
                    self.consumed |= sub.consumed
                    self.refused |= sub.refused
        self.generic_visit(n)

    def visit_Subscript(self, n: ast.Subscript) -> None:
        if isinstance(n.value, ast.Name) and n.value.id in self.bases and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str):
            self.consumed.add(n.slice.value)
        self.generic_visit(n)

    def visit_Compare(self, n: ast.Compare) -> None:
        if isinstance(n.left, ast.Constant) and isinstance(n.left.value, str) and any(isinstance(c, ast.Name) and c.id in self.bases for c in n.comparators):
            self.consumed.add(n.left.value)
        self.generic_visit(n)


def _analyse(fn: Any) -> tuple[set[str], set[str], bool]:
    mod = sys.modules[fn.__module__]
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    v = _Visit(mod, set(BASES), {fn.__name__})
    v.visit(tree)
    return v.consumed, v.refused, v.uses_handler_ok


def _shim_fields(h: Any) -> set[str]:
    P._TRACK = set()
    try:
        for ty in sorted(h.types):                                   # every type of the handler, in a fixed order: a handler whose types read different fields (Databricks) stays deterministic
            try:
                h.fields({"type": ty, "task_id": "t", "args": {}, "template_fields": {}})
            except Exception:                                        # noqa: BLE001
                pass
        return set(P._TRACK)
    finally:
        P._TRACK = None


def rows() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    shim_consumed: dict[str, set[str]] = {}
    for h in P.HANDLERS.values():
        c1, r1, _ = _analyse(h.check)
        c2, r2, _ = _analyse(h.build)
        cons = c1 | c2 | _shim_fields(h)
        for ty in sorted(h.types):
            shim_consumed[ty] = cons
            out.append({"route": "plain-Python shim (provider_ops)", "operators": [ty], "consumed": sorted(cons), "refused": sorted(r1 | r2), "defaults": P.DEFAULT_ARGS.get(ty, {})})
    by_fn: dict[Any, list[str]] = {}
    for ty, fn in RM.RESOURCE_PLANS.items():
        by_fn.setdefault(fn, []).append(ty)
    for fn, types in by_fn.items():
        cons, ref, ho = _analyse(fn)
        if ho:                                                       # the plan defers to the shim's own refusals, so it reads what the shim reads
            for ty in types:
                cons = cons | shim_consumed.get(ty, set())
        out.append({"route": "registry resource plan (registry_map)", "operators": sorted(types), "consumed": sorted(cons), "refused": sorted(ref), "defaults": {}})
    return sorted(out, key=lambda r: (r["route"], r["operators"][0]))


def render() -> str:
    lines = [
        "# Provider arguments: consumed, refused, ignored",
        "",
        "Generated from the converter's code by `scripts/provider_args.py` (`python3 scripts/provider_args.py --write reference/provider-arg-table.md`); `scripts/tests/test_provider_args.py` fails when this file differs from the code.",
        "",
        "- **consumed**: the converted step reads the argument (the names the shim or plan touches: `a.get(...)`, `a[...]`, `in a`, constant name lists).",
        "- **refused**: set to a non-default value, the argument makes the registry plan decline; the plain-Python shim (or a stub) runs instead and the report says which argument.",
        "- **ignored**: every other argument the operator sets. The converter names each one in a `degraded` caveat (\"operator argument(s) ... are set but ... does not read them\"). Not reported: empty values, the generic arguments "
        f"({', '.join('`' + g + '`' for g in sorted(P.GENERIC_ARGS | RM.GENERIC_ARGS))}) and values equal to a recorded constructor default (`provider_ops.DEFAULT_ARGS`).",
        "",
        "A shim reads arguments with the same names as the plan for its operator only where the plan defers to it (`_handler_ok`); a plan row lists what the plan itself reads plus that.",
        "",
        "| Operator(s) | Route | Consumed | Refused when non-default | Recorded defaults (not reported) |",
        "|---|---|---|---|---|",
    ]
    for r in rows():
        lines.append(f"| {', '.join('`' + o + '`' for o in r['operators'])} | {r['route']} | {', '.join('`' + c + '`' for c in r['consumed']) or '-'} | "
                     f"{', '.join('`' + c + '`' for c in r['refused']) or '-'} | {', '.join(f'`{k}={v!r}`' for k, v in sorted(r['defaults'].items())) or '-'} |")
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--write":
        Path(sys.argv[2]).write_text(render())
        print(f"wrote {sys.argv[2]}")
    else:
        print(render())
