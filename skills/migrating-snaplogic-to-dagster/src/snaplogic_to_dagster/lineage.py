"""What a snap reads and writes, as Dagster asset keys, from its class and settings.

A literal path names its asset directly. An expression path is resolved only at run time, but the asset it writes is still known: the key comes from the
expression's template, its string literals kept and each variable part named (`'out/' + _day + '.json'` -> `out/{day}.json` -> files/out/day_json), and a
path that is a single pipeline parameter uses that parameter's default. So the same template written by one pipeline and read by another links them too.

Sources become external assets (the registry ExternalAssetCatalogComponent, YAML) that the pipeline's graph depends on; sinks become outputs of the
pipeline's `graph_multi_asset`, so the asset graph reads source -> pipeline -> target instead of one opaque box per pipeline. A sink whose target is an
expression with no literal part at all is keyed by the pipeline and the snap's label, so the write stays visible."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .model import Snap

PREFIX = "com-snaplogic-snaps-"


def _seg(s: str) -> str:
    out = re.sub(r"[^0-9a-zA-Z]+", "_", s or "").strip("_").lower()[:60] or "x"
    return out if not out[0].isdigit() else "p_" + out


@dataclass(frozen=True)
class Io:
    key: tuple[str, ...]
    kind: str
    target: str               # the location (a URL, a table, an object; a template such as out/{day}.json for an expression), for metadata and descriptions
    literal: bool = True      # False: nothing of the location is known (keyed by pipeline and snap)
    templated: bool = False   # True: keyed by the template of an expression


def url_key(url: str) -> tuple[tuple[str, ...], str]:
    """Asset key and kind for a file or HTTP location."""
    if url.startswith("s3://"):
        bucket, _, key = url[5:].partition("/")
        return ("s3", _seg(bucket), *[_seg(p) for p in key.split("/") if p]), "s3"
    if url.startswith(("http://", "https://", "sftp://")):
        u = urlsplit(url)
        scheme = "sftp" if u.scheme == "sftp" else "http"
        return (scheme, _seg(u.hostname or "host"), *[_seg(p) for p in u.path.split("/") if p]), scheme
    path = re.sub(r"^(file|sldb|plexfs):/*", "", url)
    return ("files", *[_seg(p) for p in path.split("/") if p and p != ".."]), "file"


def _split_plus(expr: str) -> list[str]:
    """Top-level `+` operands of an expression (outside quotes, parentheses and brackets)."""
    parts, cur, depth, q, i = [], "", 0, None, 0
    while i < len(expr):
        ch = expr[i]
        if q:
            cur += ch
            if ch == "\\" and i + 1 < len(expr):
                cur += expr[i + 1]
                i += 1
            elif ch == q:
                q = None
        elif ch in "'\"":
            q, cur = ch, cur + ch
        elif ch in "([{":
            depth, cur = depth + 1, cur + ch
        elif ch in ")]}":
            depth, cur = depth - 1, cur + ch
        elif ch == "+" and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
        i += 1
    parts.append(cur.strip())
    return [p for p in parts if p]


_STR = re.compile(r"""^(['"])(.*)\1$""", re.S)
_PARAM = re.compile(r"^_([A-Za-z]\w*)$")
_FIELD = re.compile(r"^\$[\w.\[\]'\"]*?([A-Za-z_]\w*)['\"\]]*$")
_WORD = re.compile(r"[A-Za-z_]\w*")


def template(expr: str, params: dict | None = None) -> str | None:
    """The location an expression builds, with each variable part named: string literals kept, `_param` -> {param} (or its default when that is a base URL such as s3://bucket),
    `$a.b` -> {b}, anything else -> {its first word}. A lone `_param` with a string default resolves to that default. None when the expression has no literal part (nothing to name)."""
    parts = _split_plus(expr.strip())
    if len(parts) == 1 and (m := _PARAM.match(parts[0])):
        d = (params or {}).get(m.group(1))
        return d.strip() if isinstance(d, str) and d.strip() else None
    out, lit = [], False
    for p in parts:
        if (m := _STR.match(p)):
            out.append(m.group(2))
            lit = lit or bool(m.group(2).strip("/ "))
        elif (m := _PARAM.match(p)):
            d = (params or {}).get(m.group(1))
            if isinstance(d, str) and "://" in d:          # a base location (bucket, host) set once per environment: part of the asset's name
                out.append(d.strip())
                lit = True
            else:
                out.append("{" + m.group(1) + "}")
        elif (m := _FIELD.match(p)):
            out.append("{" + m.group(1) + "}")
        else:
            w = _WORD.search(p)
            out.append("{" + (w.group(0).lower() if w else "value") + "}")
    return "".join(out) if lit else None


def _loc(snap: Snap, key: str, params: dict | None) -> tuple[str, bool] | None:
    """(location, templated) of a setting: its literal value, or the template of its expression."""
    st = snap.settings.get(key)
    if st is None or not isinstance(st.value, str) or not st.value.strip():
        return None
    if not st.expression:
        return st.value.strip(), False
    t = template(st.value, params)
    return (t, "{" in t) if t else None


def _lit(snap: Snap, key: str) -> str | None:
    st = snap.settings.get(key)
    return st.value.strip() if st is not None and not st.expression and isinstance(st.value, str) and st.value.strip() else None


def _table(system: str, schema: str | None, table: str) -> tuple[str, ...]:
    parts = [p.strip('"[]` ') for p in table.split(".")]
    if schema and len(parts) == 1:
        parts = [schema.strip('"[]` ')] + parts
    return (system, *[_seg(p) for p in parts if p])


_SOQL_FROM = re.compile(r"\bfrom\s+([A-Za-z_][\w]*)", re.I)


def snap_io(snap: Snap, params: dict | None = None) -> tuple[list[Io], Io | None]:
    """(sources, sink) for one snap; `params`: the pipeline's parameter defaults. Unknown classes, and a source whose location has no literal part, give
    nothing."""
    cls = snap.class_id[len(PREFIX):] if snap.class_id.startswith(PREFIX) else snap.class_id
    sources: list[Io] = []
    sink: Io | None = None

    def at(key):
        return _loc(snap, key, params)

    if cls == "binary-simpleread":
        if (u := at("filePath")):
            k, kind = url_key(u[0])
            sources.append(Io(k, kind, u[0], templated=u[1]))
    elif cls == "binary-write":
        if (u := at("filename")):
            k, kind = url_key(u[0])
            sink = Io(k, kind, u[0], templated=u[1])
        else:
            sink = Io((), "file", "a path built at run time", literal=False)
    elif cls in ("apisuite-httpclient", "rest-get"):
        uri = at("uri" if cls == "apisuite-httpclient" else "serviceUrl")
        method = (_lit(snap, "httpMethod") or "GET").upper() if cls == "apisuite-httpclient" else "GET"
        if uri:
            k, kind = url_key(uri[0].split("?")[0])
        if method == "GET":
            if uri:
                sources.append(Io(k, kind, uri[0], templated=uri[1]))
        elif uri:
            sink = Io(k, kind, f"{method} {uri[0]}", templated=uri[1])
        else:
            sink = Io((), "http", f"{method} to a URL built at run time", literal=False)
    elif cls == "salesforce-read":
        if (o := at("objectType")):
            sources.append(Io(("salesforce", _seg(o[0])), "salesforce", f"Salesforce {o[0]}", templated=o[1]))
    elif cls == "salesforce-query":
        for st in snap.settings.values():
            if not st.expression and isinstance(st.value, str) and re.search(r"\bselect\b.+\bfrom\b", st.value, re.I | re.S):
                if (m := _SOQL_FROM.search(st.value)):
                    sources.append(Io(("salesforce", _seg(m.group(1))), "salesforce", f"Salesforce {m.group(1)}"))
                break
    elif cls == "salesforce-create":
        o = at("objectType")
        sink = Io(("salesforce", _seg(o[0])), "salesforce", f"Salesforce {o[0]}", templated=o[1]) if o else Io((), "salesforce", "an object named at run time", literal=False)
    elif cls in ("redshift-select", "sqlserver-select", "redshift-insert", "sqlserver-insert"):
        system = "redshift" if cls.startswith("redshift") else "sqlserver"
        t, sch = at("tableName"), at("schemaName")
        io = Io(_table(system, sch[0] if sch else None, t[0]), system, (f"{sch[0]}." if sch and "." not in t[0] else "") + t[0],
                templated=t[1] or bool(sch and sch[1])) if t else None
        if cls.endswith("select"):
            if io:
                sources.append(io)
        else:
            sink = io or Io((), system, "a table named at run time", literal=False)
    return sources, sink


# The generated op's variable holding what a sink wrote (its handler's own name for it), for dagster/row_count
SINK_COUNT_VAR = {"binary-write": "blobs", "redshift-insert": "rows", "sqlserver-insert": "rows", "salesforce-create": "X", "apisuite-httpclient": "X"}
# Read snaps whose op may be retried as a whole (a retry re-reads; for a write it would re-send every document, so writes are never retried)
RETRYABLE = {"binary-simpleread", "redshift-select", "sqlserver-select", "salesforce-read", "salesforce-query", "rest-get"}


@dataclass
class ProjectLineage:
    """What every pipeline reads and writes, found before any pipeline is converted.

    A pipeline that reads what another pipeline writes depends on THAT PIPELINE's asset, not on the location in between: the intermediate file or table is
    not an asset of its own (so automation conditions see pipeline -> pipeline). Only a terminal target (no other pipeline reads it) is an asset, and a
    source no pipeline writes is an external asset. A key written by two pipelines is prefixed by each pipeline's slug. Pipeline -> pipeline edges that would
    close a cycle are dropped (Dagster cannot load a cyclic asset graph) and reported."""
    writers: dict[tuple, set] = field(default_factory=dict)
    readers: dict[tuple, set] = field(default_factory=dict)
    edges: dict[str, set] = field(default_factory=dict)          # reader pipeline -> writer pipelines it depends on (cycles broken)
    dropped: dict[str, set] = field(default_factory=dict)        # reader pipeline -> writer pipelines whose edge was dropped to break a cycle
    calls: dict[str, set] = field(default_factory=dict)          # child pipeline -> parents whose Pipeline Execute runs it (the child runs after them)
    children: dict = field(default_factory=dict)                 # pipeline name / file stem / slug -> what a parent needs to run it in-process (see convert)

    def add_call(self, parent: str, child: str) -> None:
        if parent != child:
            self.calls.setdefault(child, set()).add(parent)

    def add(self, pipe_slug: str, snaps: list[Snap], params: dict | None = None) -> None:
        for s in snaps:
            srcs, sink = snap_io(s, params)
            if sink is not None and sink.literal:
                self.writers.setdefault(sink.key, set()).add(pipe_slug)
            for src in srcs:
                self.readers.setdefault(src.key, set()).add(pipe_slug)

    def finalize(self) -> None:
        want: dict[str, set] = {}
        for key, rs in self.readers.items():
            for r in rs:
                want.setdefault(r, set()).update(w for w in self.writers.get(key, ()) if w != r)
        for child, parents in self.calls.items():
            want.setdefault(child, set()).update(parents)
        self.edges = {r: set() for r in want}
        state: dict[str, int] = {}

        def visit(n):                                    # DFS in sorted order: an edge to a pipeline still on the stack closes a cycle
            state[n] = 1
            for w in sorted(want.get(n, ())):
                if state.get(w) == 1:
                    self.dropped.setdefault(n, set()).add(w)
                    continue
                self.edges.setdefault(n, set()).add(w)
                if w not in state:
                    visit(w)
            state[n] = 2

        for n in sorted(want):
            if n not in state:
                visit(n)

    def upstream(self, pipe_slug: str, key: tuple) -> list[str]:
        """The pipelines whose asset `pipe_slug` depends on for reading `key`."""
        return sorted(w for w in self.writers.get(key, ()) if w in self.edges.get(pipe_slug, ()))

    def dropped_for(self, pipe_slug: str, key: tuple) -> list[str]:
        return sorted(w for w in self.writers.get(key, ()) if w in self.dropped.get(pipe_slug, ()))

    def sink_key(self, pipe_slug: str, snap: Snap, io: Io) -> tuple[str, ...] | None:
        """The target's asset key, or None when another pipeline reads it (it depends on this pipeline's asset instead)."""
        if not io.literal:
            return (pipe_slug, _seg(snap.label or snap.class_id))
        if any(pipe_slug in self.edges.get(r, ()) for r in self.readers.get(io.key, ())):
            return None
        return (pipe_slug, *io.key) if len(self.writers.get(io.key, ())) > 1 else io.key

    def produced(self, key: tuple) -> bool:
        return bool(self.writers.get(key))
