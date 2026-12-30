"""Read Terraform files (HCL) far enough to list the resources they define. Nothing is run and no provider is called.

Supported: attributes, nested and `dynamic` blocks, `count` / `for_each`, variables with defaults and `*.tfvars`, locals, local
modules with their outputs, conditionals, operators, string templates, heredocs, `for` expressions and the common functions.
A value the files do not give (a variable without a default, a sensitive one, a data source) becomes an `Unknown` that names the
expression, so the caller can report it as a question instead of guessing.
"""

import json
import re
from pathlib import Path
from typing import Any

import yaml

CREDENTIAL = re.compile(r"(PASSWORD|PASSWD|SECRET|TOKEN|PRIVATE_?KEY|PASSPHRASE|API_?KEY|CREDENTIAL)", re.I)
MAX_FILE = 5_000_000


class HclError(ValueError):
    pass


class Unknown:
    """A value the files do not give. `text` says which expression."""

    def __init__(self, text: str):
        self.text = text

    def __repr__(self) -> str:
        return f"Unknown({self.text})"


class Ref:
    """An id-like attribute of a resource in the files: `dbtcloud_project.this.id`."""

    def __init__(self, address: str, attr: str):
        self.address, self.attr = address, attr

    def __repr__(self) -> str:
        return f"{self.address}.{self.attr}"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Ref) and other.address == self.address

    def __hash__(self) -> int:
        return hash(self.address)


# ---------------------------------------------------------------------------------------------------------------------
# parser: text -> (attributes, blocks) with expressions as tuples
# ---------------------------------------------------------------------------------------------------------------------
_WS = re.compile(r"(?:[ \t\r]+|#[^\n]*|//[^\n]*|/\*.*?\*/)+", re.S)
_WSNL = re.compile(r"(?:\s+|#[^\n]*|//[^\n]*|/\*.*?\*/)+", re.S)
_IDENT = re.compile(r"[A-Za-z_][\w-]*")
_NUM = re.compile(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_HEREDOC = re.compile(r"<<(-?)([A-Za-z_]\w*)[ \t]*\r?\n")
_OPS = [("||",), ("&&",), ("==", "!="), ("<=", ">=", "<", ">"), ("+", "-"), ("*", "/", "%")]
_ESC = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


class Body:
    def __init__(self) -> None:
        self.attrs: dict[str, tuple] = {}
        self.blocks: list[tuple[str, list[str], "Body"]] = []


class Parser:
    def __init__(self, text: str, name: str = "<hcl>"):
        self.s, self.i, self.name, self.depth = text.lstrip("\ufeff"), 0, name, 0

    def err(self, what: str) -> HclError:
        return HclError(f"{self.name}:{self.s.count(chr(10), 0, self.i) + 1}: {what}")

    def ws(self, newlines: bool = False) -> None:
        m = (_WSNL if newlines or self.depth else _WS).match(self.s, self.i)
        if m:
            self.i = m.end()

    def at(self, tok: str) -> bool:
        return self.s.startswith(tok, self.i)

    def eat(self, tok: str) -> bool:
        self.ws()
        if self.at(tok):
            self.i += len(tok)
            return True
        return False

    def need(self, tok: str) -> None:
        if not self.eat(tok):
            raise self.err(f"expected {tok!r}")

    def ident(self) -> str | None:
        m = _IDENT.match(self.s, self.i)
        if not m:
            return None
        self.i = m.end()
        return m.group(0)

    # --- bodies
    def body(self, closing: bool = False) -> Body:
        b = Body()
        while True:
            self.ws(True)
            if self.i >= len(self.s):
                if closing:
                    raise self.err("a block is not closed")
                return b
            if closing and self.at("}"):
                self.i += 1
                return b
            name = self.string_key() if self.at('"') else self.ident()
            if not name:
                raise self.err(f"unexpected {self.s[self.i:self.i + 10]!r}")
            self.ws()
            if self.at("=") and not self.at("=="):
                self.i += 1
                b.attrs[name] = self.expr()
                continue
            labels = []
            while not self.at("{"):
                lab = self.string_key() if self.at('"') else self.ident()
                if not lab:
                    raise self.err(f"expected a block or a value after {name!r}")
                labels.append(lab)
                self.ws()
            self.i += 1
            saved, self.depth = self.depth, 0
            b.blocks.append((name, labels, self.body(True)))
            self.depth = saved

    def string_key(self) -> str:
        e = self.primary()
        if e[0] != "lit":
            raise self.err("a label cannot hold an expression")
        return e[1]

    # --- expressions
    def expr(self) -> tuple:
        start = self.i
        c = self.binary(0)
        self.ws()
        if self.at("?"):
            self.i += 1
            self.depth += 1             # both halves may start on the next line
            a = self.expr()
            self.need(":")
            self.depth -= 1
            self.ws(True)
            return ("if", c, a, self.expr(), self.s[start:self.i].strip())
        return c

    def binary(self, level: int) -> tuple:
        if level == len(_OPS):
            return self.unary()
        left = self.binary(level + 1)
        while True:
            self.ws()
            op = next((o for o in _OPS[level] if self.at(o)), None)
            if not op:
                return left
            self.i += len(op)
            self.ws(True)
            left = ("op", op, left, self.binary(level + 1))

    def unary(self) -> tuple:
        self.ws()
        for op in ("!", "-"):
            if self.at(op) and not self.at("!="):
                self.i += 1
                return ("un", op, self.unary())
        return self.postfix(self.primary())

    def postfix(self, e: tuple) -> tuple:
        while True:
            if self.at(".") and not self.at("..."):
                self.i += 1
                if self.at("*"):
                    self.i += 1
                    e = ("splat", e, self.splat_rest())
                    continue
                m = re.compile(r"\d+").match(self.s, self.i)
                if m:
                    self.i = m.end()
                    e = ("idx", e, ("lit", int(m.group(0))))
                    continue
                n = self.ident()
                if not n:
                    raise self.err("expected a name after '.'")
                e = ("get", e, n)
            elif self.at("["):
                self.i += 1
                self.depth += 1
                self.ws()
                if self.eat("*"):
                    self.need("]")
                    self.depth -= 1
                    e = ("splat", e, self.splat_rest())
                    continue
                k = self.expr()
                self.need("]")
                self.depth -= 1
                e = ("idx", e, k)
            else:
                return e

    def splat_rest(self) -> list[str]:
        names = []
        while self.at("."):
            self.i += 1
            names.append(self.ident() or "")
        return names

    def primary(self) -> tuple:
        self.ws()
        s = self.s
        if self.at('"'):
            self.i += 1
            return self.template('"')
        m = _HEREDOC.match(s, self.i)
        if m:
            end = re.compile(rf"^[ \t]*{re.escape(m.group(2))}[ \t]*\r?$", re.M).search(s, m.end())
            if not end:
                raise self.err("a heredoc is not closed")
            text = s[m.end():end.start()]
            if m.group(1):
                pads = [len(x) - len(x.lstrip(" \t")) for x in text.splitlines() if x.strip()]
                text = "\n".join(x[min(pads or [0]):] for x in text.split("\n"))
            self.i = end.start() + len(end.group(0).rstrip("\r"))
            return Parser(text, self.name).template(None)
        m = _NUM.match(s, self.i)
        if m:
            self.i = m.end()
            t = m.group(0)
            return ("lit", int(t) if t.isdigit() else float(t))
        if self.at("("):
            self.i += 1
            self.depth += 1
            e = self.expr()
            self.need(")")
            self.depth -= 1
            return e
        if self.at("["):
            return self.listing()
        if self.at("{"):
            return self.obj()
        start = self.i
        n = self.ident()
        if not n:
            raise self.err(f"cannot read an expression at {s[self.i:self.i + 15]!r}")
        if n in ("true", "false", "null"):
            return ("lit", {"true": True, "false": False, "null": None}[n])
        if self.at("("):
            self.i += 1
            self.depth += 1
            args = []
            while not self.eat(")"):
                args.append(self.expr())
                if self.eat("..."):
                    args[-1] = ("spread", args[-1])
                if not self.eat(","):
                    self.need(")")
                    break
            self.depth -= 1
            return ("call", n, args, s[start:self.i])
        return ("name", n)

    def loop(self) -> tuple | None:
        """`for k, v in x :` after an opening bracket, or None."""
        self.ws()
        if not re.compile(r"for\s").match(self.s, self.i):
            return None
        self.i += 3
        self.ws()
        names = [self.ident() or ""]
        if self.eat(","):
            self.ws()
            names.append(self.ident() or "")
        self.ws()
        if self.ident() != "in":
            raise self.err("expected 'in'")
        src = self.expr()
        self.need(":")
        return names, src

    def condition(self) -> tuple | None:
        self.ws()
        if re.compile(r"if\b").match(self.s, self.i):
            self.i += 2
            return self.expr()
        return None

    def listing(self) -> tuple:
        self.i += 1
        self.depth += 1
        lp = self.loop()
        if lp:
            val = self.expr()
            cond = self.condition()
            self.need("]")
            self.depth -= 1
            return ("forlist", *lp, val, cond)
        items = []
        while not self.eat("]"):
            items.append(self.expr())
            if not self.eat(","):
                self.need("]")
                break
        self.depth -= 1
        return ("list", items)

    def obj(self) -> tuple:
        self.i += 1
        self.depth += 1
        lp = self.loop()
        if lp:
            k = self.expr()
            self.need("=>")
            v = self.expr()
            group = self.eat("...")
            cond = self.condition()
            self.need("}")
            self.depth -= 1
            return ("forobj", *lp, k, v, cond, group)
        items = []
        while not self.eat("}"):
            self.ws()
            save = self.i
            n = self.ident()
            self.ws()
            if n and (self.at("=") or self.at(":")) and not self.at("=="):
                key: tuple = ("lit", n)
            else:
                self.i = save
                key = self.expr()
            self.ws()
            if not (self.eat("=") or self.eat(":")):
                raise self.err("expected '=' in an object")
            self.ws(True)
            saved, self.depth = self.depth, 0        # a new line ends the value
            val = self.expr()
            self.depth = saved
            items.append((key, val))
            self.eat(",")
        self.depth -= 1
        return ("obj", items)

    def template(self, quote: str | None) -> tuple:
        parts: list[Any] = []
        buf = ""
        s = self.s
        while True:
            if self.i >= len(s):
                if quote:
                    raise self.err("a string is not closed")
                break
            c = s[self.i]
            if quote and c == quote:
                self.i += 1
                break
            if c == "\\" and quote and self.i + 1 < len(s):
                n = s[self.i + 1]
                if n in "uU":
                    size = 4 if n == "u" else 8
                    buf += chr(int(s[self.i + 2:self.i + 2 + size], 16))
                    self.i += 2 + size
                else:
                    buf += _ESC.get(n, "\\" + n)
                    self.i += 2
            elif s.startswith(("$${", "%%{"), self.i):
                buf += s[self.i + 1:self.i + 3]
                self.i += 3
            elif s.startswith("${", self.i):
                self.i += 2
                self.eat("~")
                if buf:
                    parts.append(("lit", buf))
                buf = ""
                self.depth += 1
                parts.append(self.expr())
                self.eat("~")
                self.need("}")
                self.depth -= 1
            elif s.startswith("%{", self.i):
                end = s.find("}", self.i)
                if end < 0:
                    raise self.err("a template directive is not closed")
                parts.append(("unknown", s[self.i:end + 1]))
                self.i = end + 1
            else:
                buf += c
                self.i += 1
        if not parts:
            return ("lit", buf)
        if buf:
            parts.append(("lit", buf))
        return parts[0] if len(parts) == 1 else ("tmpl", parts)


def parse(text: str, name: str = "<hcl>") -> Body:
    try:
        return Parser(text, name).body()
    except RecursionError:
        raise HclError(f"{name}: nested too deeply to read") from None


# ---------------------------------------------------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------------------------------------------------
def _unknown_in(*vals: Any) -> Unknown | None:
    return next((v for v in vals if isinstance(v, Unknown)), None)


def _str(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return "" if v is None else str(v)


def _flat(v: Any) -> list[Any]:
    return [y for x in v for y in (_flat(x) if isinstance(x, (list, tuple)) else [x])]


def _merge(*a: Any) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for x in a:
        out.update(x or {})
    return out


def _format(fmt: str, *a: Any) -> str:
    return re.sub(r"%[vsdq]", "%s", fmt) % tuple(_str(x) for x in a)


FUNCS: dict[str, Any] = {
    "tostring": lambda v: v if v is None else _str(v), "tonumber": lambda v: v if v is None or isinstance(v, (int, float, Ref)) else (int(v) if str(v).isdigit() else float(v)),
    "tobool": lambda v: v if isinstance(v, bool) or v is None else {"true": True, "false": False}[v], "toset": lambda v: list(dict.fromkeys(v)), "tolist": list,
    "tomap": dict, "merge": _merge, "concat": lambda *a: [y for x in a for y in x], "length": len, "keys": lambda m: sorted(m), "values": lambda m: [m[k] for k in sorted(m)],
    "lookup": lambda m, k, *d: m[k] if k in m else d[0], "contains": lambda c, x: x in c, "lower": lambda s: _str(s).lower(), "upper": lambda s: _str(s).upper(),
    "title": lambda s: _str(s).title(), "trimspace": lambda s: _str(s).strip(), "join": lambda sep, xs: sep.join(_str(x) for x in xs),
    "split": lambda sep, s: s.split(sep), "replace": lambda s, a, b: re.sub(a[1:-1], b, s) if len(a) > 1 and a[0] == a[-1] == "/" else s.replace(a, b),
    "format": _format, "flatten": _flat, "distinct": lambda v: list(dict.fromkeys(v)), "compact": lambda v: [x for x in v if x not in (None, "")],
    "range": lambda *a: list(range(*a)), "element": lambda v, i: v[i % len(v)], "slice": lambda v, a, b: v[a:b], "sort": sorted, "reverse": lambda v: v[::-1],
    "zipmap": lambda k, v: dict(zip(k, v)), "one": lambda v: v[0] if v else None, "max": max, "min": min, "jsonencode": json.dumps, "jsondecode": json.loads,
    "yamldecode": yaml.safe_load, "nonsensitive": lambda v: v, "trimprefix": lambda s, p: s.removeprefix(p), "trimsuffix": lambda s, p: s.removesuffix(p),
    "abs": abs, "sum": sum, "index": lambda v, x: v.index(x), "startswith": lambda s, p: s.startswith(p), "endswith": lambda s, p: s.endswith(p),
}


class Resource:
    def __init__(self, address: str, type_: str, attrs: dict[str, Any], is_data: bool = False):
        self.address, self.type, self.attrs, self.is_data = address, type_, attrs, is_data


class Module:
    """One module call (or the root): its files, its arguments, and the resources it defines."""

    def __init__(self, folder: Path, root: Path, args: dict[str, Any] | None = None, prefix: str = "", var_files: list[Path] | None = None, depth: int = 0):
        if depth > 8:
            raise HclError(f"{folder}: modules are nested too deeply")
        self.folder, self.root, self.prefix, self.depth = folder, root, prefix, depth
        self.bodies = [parse(_read(f), f.name) for f in sorted(folder.glob("*.tf"))]
        self.vars: dict[str, Any] = {}
        self.locals: dict[str, tuple] = {}
        self.outputs: dict[str, tuple] = {}
        self.defs: dict[tuple[str, str], tuple[Body, bool]] = {}
        self.calls: dict[str, Body] = {}
        self.busy: set[str] = set()
        self.children: dict[str, Any] = {}
        given = dict(args or {})
        if not prefix:
            for f in _var_files(folder, var_files):
                raw = json.loads(_read(f)) if f.name.endswith(".json") else {k: self.ev(e, {}) for k, e in parse(_read(f), f.name).attrs.items()}
                given.update(raw)
        for b in self.bodies:
            for kind, labels, body in b.blocks:
                if kind == "variable" and labels:
                    n = labels[0]
                    hidden = body.attrs.get("sensitive") == ("lit", True) or bool(CREDENTIAL.search(n))
                    if hidden:
                        self.vars[n] = Unknown(f"var.{n} (sensitive)")
                    elif n in given:
                        self.vars[n] = given[n]
                    else:
                        self.vars[n] = self.ev(body.attrs["default"], {}) if "default" in body.attrs else Unknown(f"var.{n}")
                elif kind == "locals":
                    self.locals.update(body.attrs)
                elif kind == "output" and labels and "value" in body.attrs:
                    self.outputs[labels[0]] = body.attrs["value"]
                elif kind in ("resource", "data") and len(labels) == 2:
                    self.defs[(("data." if kind == "data" else "") + labels[0], labels[1])] = (body, kind == "data")
                elif kind == "module" and labels:
                    self.calls[labels[0]] = body

    # --- instances
    def instances(self, body: Body) -> list[tuple[str, dict[str, Any]]]:
        """[(address suffix, scope)] for count / for_each. An unknown count is read as one, and an unknown for_each as none."""
        if "count" in body.attrs:
            n = self.ev(body.attrs["count"], {})
            if isinstance(n, Unknown):
                return [("", {"count": {"index": 0}, "_question": f"count depends on {n.text}: read as 1"})]
            return [(f"[{i}]" if n > 1 else "", {"count": {"index": i}}) for i in range(int(n or 0))]
        if "for_each" in body.attrs:
            c = self.ev(body.attrs["for_each"], {})
            if not isinstance(c, (dict, list, type(None))):
                c = c if isinstance(c, Unknown) else Unknown(_text(body.attrs["for_each"]))
                return [("[?]", {"each": {"key": c, "value": c}, "_question": f"for_each depends on {c.text}: how many there are is not in the files"})]
            pairs = c.items() if isinstance(c, dict) else [(x, x) for x in c or []]
            return [(f'["{k}"]', {"each": {"key": k, "value": v}}) for k, v in pairs]
        return [("", {})]

    def resources(self) -> list[Resource]:
        out = []
        for (rtype, name), (body, is_data) in self.defs.items():
            if not rtype.removeprefix("data.").startswith("dbtcloud_"):
                continue
            for suffix, scope in self.instances(body):
                attrs = self.block(body, scope)
                if scope.get("_question"):
                    attrs["_question"] = scope["_question"]
                out.append(Resource(f"{self.prefix}{rtype}.{name}{suffix}", rtype.removeprefix("data."), attrs, is_data))
        for name in self.calls:
            for child in self.child(name).values():
                if isinstance(child, Module):
                    out += child.resources()
        return out

    def block(self, body: Body, scope: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {k: self.ev(e, scope) for k, e in body.attrs.items() if k not in ("count", "for_each", "depends_on", "provider")}
        for kind, labels, b in body.blocks:
            if kind in ("lifecycle", "provisioner", "connection", "timeouts"):
                continue
            if kind == "dynamic" and labels:
                items = self.ev(b.attrs["for_each"], scope) if "for_each" in b.attrs else []
                content = next((x for k, _, x in b.blocks if k == "content"), Body())
                it = b.attrs["iterator"][1] if b.attrs.get("iterator", ("",))[0] == "name" else labels[0]
                if isinstance(items, Unknown):
                    out.setdefault(labels[0], []).append(items)
                    continue
                pairs = items.items() if isinstance(items, dict) else enumerate(items or [])
                for k, v in pairs:
                    out.setdefault(labels[0], []).append(self.block(content, {**scope, it: {"key": k, "value": v}}))
            else:
                out.setdefault(kind, [])
                if isinstance(out[kind], list):
                    out[kind].append(self.block(b, scope))
        return out

    def child(self, name: str) -> dict[str, Any]:
        """{instance suffix: Module or Unknown} of one module call."""
        if name not in self.children:
            body = self.calls[name]
            src = self.ev(body.attrs["source"], {}) if "source" in body.attrs else None
            folder = (self.folder / src).resolve() if isinstance(src, str) and src.startswith(".") else None
            insts: dict[str, Any] = {}
            for suffix, scope in self.instances(body):
                if folder is None or not folder.is_dir() or not folder.is_relative_to(self.root):
                    insts[suffix] = Unknown(f"module.{name} ({src}: not in the files)")
                    continue
                args = {k: self.ev(e, scope) for k, e in body.attrs.items() if k not in ("source", "version", "count", "for_each", "providers", "depends_on")}
                insts[suffix] = Module(folder, self.root, args, f"{self.prefix}module.{name}{suffix}.", depth=self.depth + 1)
            self.children[name] = insts
        return self.children[name]

    def missing_modules(self) -> list[str]:
        out = []
        for name in self.calls:
            for c in self.child(name).values():
                out += [c.text] if isinstance(c, Unknown) else c.missing_modules()
        return out

    # --- expressions
    def ev(self, e: tuple, scope: dict[str, Any]) -> Any:
        try:
            return self._ev(e, scope)
        except HclError:
            raise
        except (KeyError, IndexError, TypeError, ValueError, AttributeError, ZeroDivisionError) as exc:
            return Unknown(f"{_text(e)} ({type(exc).__name__})")

    def _ev(self, e: tuple, scope: dict[str, Any]) -> Any:
        k = e[0]
        if k == "lit":
            return e[1]
        if k == "unknown":
            return Unknown(e[1])
        if k == "list":
            return [self.ev(x, scope) for x in e[1]]
        if k == "obj":
            return {self.ev(a, scope): self.ev(b, scope) for a, b in e[1]}
        if k == "tmpl":
            vals = [self.ev(x, scope) for x in e[1]]
            return _unknown_in(*vals) or "".join(_str(v) for v in vals)
        if k == "if":
            c = self.ev(e[1], scope)
            return Unknown(e[4]) if isinstance(c, Unknown) else self.ev(e[2] if c else e[3], scope)
        if k == "un":
            v = self.ev(e[2], scope)
            return v if isinstance(v, Unknown) else ((not v) if e[1] == "!" else -v)
        if k == "op":
            return self._op(e, scope)
        if k in ("forlist", "forobj"):
            return self._for(e, scope)
        if k == "call":
            return self._call(e, scope)
        if k == "splat":
            v = self.ev(e[1], scope)
            if isinstance(v, Unknown):
                return v
            out = []
            for x in v if isinstance(v, list) else ([] if v is None else [v]):
                for n in e[2]:
                    x = self._get(x, n)
                out.append(x)
            return out
        if k == "idx":
            v, i = self.ev(e[1], scope), self.ev(e[2], scope)
            u = _unknown_in(v, i)
            if u:
                return u
            if isinstance(v, _Named):
                return v.at(i)
            return v[i]
        if k in ("name", "get"):
            path = _path(e)
            if path:
                return self._name(path, scope)
            return self._get(self.ev(e[1], scope), e[2])
        raise HclError(f"cannot read {k}")

    def _get(self, v: Any, n: str) -> Any:
        if isinstance(v, Unknown):
            return v
        if isinstance(v, _Named):
            return v.get(n)
        if isinstance(v, Module):
            return v.output(n)
        return v[n]

    def output(self, n: str) -> Any:
        return self.ev(self.outputs[n], {}) if n in self.outputs else Unknown(f"{self.prefix}{n}")

    def _name(self, path: list[str], scope: dict[str, Any]) -> Any:
        head, rest = path[0], path[1:]
        if head in scope and head != "_question":
            v: Any = scope[head]
        elif head == "var" and rest:
            v, rest = self.vars.get(rest[0], Unknown(f"var.{rest[0]}")), rest[1:]
        elif head == "local" and rest:
            n, rest = rest[0], rest[1:]
            if n not in self.locals or n in self.busy:
                return Unknown(f"local.{n}")
            self.busy.add(n)
            try:
                v = self.ev(self.locals[n], {})
            finally:
                self.busy.discard(n)
        elif head == "module" and rest:
            if rest[0] not in self.calls:
                return Unknown(".".join(path))
            insts, rest = self.child(rest[0]), rest[1:]
            v = insts[""] if set(insts) == {""} else {k.strip('[]"'): c for k, c in insts.items()}
        elif head == "path":
            return str(self.folder if path[1:] == ["module"] else self.root)
        else:
            is_data = head == "data"
            if is_data:
                rest, head = rest[1:], "data." + (rest[0] if rest else "")
            if not rest or (head, rest[0]) not in self.defs:
                return Unknown(".".join(path))
            v, rest = _Named(self, head, rest[0]), rest[1:]
        for n in rest:
            v = self._get(v, n)
        return v

    def _op(self, e: tuple, scope: dict[str, Any]) -> Any:
        op, a = e[1], self.ev(e[2], scope)
        if op in ("&&", "||") and not isinstance(a, Unknown) and bool(a) == (op == "||"):
            return bool(a)
        b = self.ev(e[3], scope)
        if op in ("==", "!=") and None in (a, b) and _unknown_in(a, b) and "(sensitive)" in _unknown_in(a, b).text:
            return Unknown(_text(e))
        u = _unknown_in(a, b)
        if u:
            return u
        return {"&&": lambda: bool(a and b), "||": lambda: bool(a or b), "==": lambda: a == b, "!=": lambda: a != b, "<": lambda: a < b, ">": lambda: a > b,
                "<=": lambda: a <= b, ">=": lambda: a >= b, "+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
                "/": lambda: a // b if a % b == 0 else a / b, "%": lambda: a % b}[op]()

    def _for(self, e: tuple, scope: dict[str, Any]) -> Any:
        names, src = e[1], self.ev(e[2], scope)
        if isinstance(src, Unknown):
            return src
        pairs = list(src.items()) if isinstance(src, dict) else list(enumerate(src or []))
        out: Any = [] if e[0] == "forlist" else {}
        cond = e[4] if e[0] == "forlist" else e[5]
        for k, v in pairs:
            sc = {**scope, **({names[0]: k, names[1]: v} if len(names) == 2 else {names[0]: v})}
            if cond is not None:
                c = self.ev(cond, sc)
                if isinstance(c, Unknown):
                    return c
                if not c:
                    continue
            if e[0] == "forlist":
                out.append(self.ev(e[3], sc))
            else:
                key, val = self.ev(e[3], sc), self.ev(e[4], sc)
                if isinstance(key, Unknown):
                    return key
                if e[6]:
                    out.setdefault(key, []).append(val)
                else:
                    out[key] = val
        return out

    def _call(self, e: tuple, scope: dict[str, Any]) -> Any:
        name, text = e[1], e[3]
        args: list[Any] = []
        for x in e[2]:
            if x[0] == "spread":
                v = self.ev(x[1], scope)
                args += v if isinstance(v, list) else [v]
            else:
                args.append(self.ev(x, scope))
        if name in ("try", "coalesce"):
            good = [a for a in args if not isinstance(a, Unknown) and (name == "try" or a not in (None, ""))]
            first = args[0] if args else None
            return first if name == "coalesce" and isinstance(first, Unknown) else (good[0] if good else Unknown(text))
        if name == "can":
            return not isinstance(args[0], Unknown)
        if name == "sensitive":
            return Unknown("a sensitive value")
        if name in ("merge", "concat"):                 # keep what is known
            args = [a for a in args if not isinstance(a, Unknown)] or args
        u = _unknown_in(*args)
        if u:
            return u
        if name == "split" and isinstance(args[1], Ref):        # older provider: "<project>:<environment>" ids
            return [args[1], args[1]]
        if name in ("file", "fileexists", "templatefile"):
            f = (self.folder / args[0]).resolve() if name != "templatefile" else None
            if f is None or not f.is_relative_to(self.root):
                return Unknown(text)
            if name == "fileexists":
                return f.is_file()
            return _read(f) if f.suffix in (".yml", ".yaml", ".json") and f.is_file() else Unknown(text)
        if name not in FUNCS:
            return Unknown(text)
        return FUNCS[name](*args)


class _Named:
    """A resource in the files, before an attribute is read from it."""

    def __init__(self, mod: Module, rtype: str, name: str, suffix: str = ""):
        self.mod, self.rtype, self.name, self.suffix = mod, rtype, name, suffix

    def at(self, i: Any) -> "_Named":
        body, _ = self.mod.defs[(self.rtype, self.name)]
        names = [s for s, _ in self.mod.instances(body)]
        want = f"[{i}]" if isinstance(i, int) else f'["{i}"]'
        return _Named(self.mod, self.rtype, self.name, "" if names == [""] else want)

    def get(self, attr: str) -> Any:
        address = f"{self.mod.prefix}{self.rtype}.{self.name}{self.suffix}"
        body, is_data = self.mod.defs[(self.rtype, self.name)]
        if not self.rtype.removeprefix("data.").startswith("dbtcloud_"):
            return Unknown(f"{address}.{attr}")
        own = {"id", self.rtype.removeprefix("data.").removeprefix("dbtcloud_") + "_id", "credential_id"}
        if attr in own:
            return Ref(address, attr)
        if attr in body.attrs and address not in self.mod.busy:
            scope = dict(next((sc for s, sc in self.mod.instances(body) if s == self.suffix), {}))
            self.mod.busy.add(address)
            try:
                return self.mod.ev(body.attrs[attr], scope)
            finally:
                self.mod.busy.discard(address)
        return Unknown(f"{address}.{attr}")


def _path(e: tuple) -> list[str] | None:
    names: list[str] = []
    while e[0] == "get":
        names.append(e[2])
        e = e[1]
    return [e[1], *reversed(names)] if e[0] == "name" else None


def _text(e: tuple) -> str:
    p = _path(e) if e and e[0] in ("name", "get") else None
    if p:
        return ".".join(p)
    if e[0] in ("call", "if"):
        return e[-1]
    if e[0] == "op":
        return f"{_text(e[2])} {e[1]} {_text(e[3])}"
    if e[0] == "idx":
        return f"{_text(e[1])}[{_text(e[2])}]"
    return repr(e[1]) if e[0] == "lit" else "an expression"


def _read(f: Path) -> str:
    if f.stat().st_size > MAX_FILE:
        raise HclError(f"{f.name}: too large to be a configuration file")
    return f.read_text(encoding="utf-8-sig")


def _var_files(folder: Path, extra: list[Path] | None) -> list[Path]:
    auto = [folder / n for n in ("terraform.tfvars", "terraform.tfvars.json")] + sorted(folder.glob("*.auto.tfvars")) + sorted(folder.glob("*.auto.tfvars.json"))
    return [f for f in auto if f.is_file()] + list(extra or [])


def load_folder(folder: str | Path, var_files: list[Path] | None = None, root: str | Path | None = None) -> tuple[list[Resource], list[str]]:
    """(dbtcloud resources, modules that are not in the files) of a Terraform folder. Modules may live anywhere under `root`
    (default: the folder's parent, where a `modules/` folder next to it usually is)."""
    p = Path(folder).resolve()
    m = Module(p, Path(root).resolve() if root else p.parent, var_files=var_files)
    return m.resources(), m.missing_modules()
