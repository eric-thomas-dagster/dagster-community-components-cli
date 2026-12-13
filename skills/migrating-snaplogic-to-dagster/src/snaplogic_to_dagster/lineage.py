"""What a snap reads and writes, as Dagster asset keys, from its class and LITERAL settings only (an expression path is unknown until run time).

Sources become external assets (the registry ExternalAssetCatalogComponent, YAML) that the pipeline's graph depends on; sinks become outputs of the
pipeline's `graph_multi_asset`, so the asset graph reads source -> pipeline -> target instead of one opaque box per pipeline. A sink whose target is an
expression still becomes an asset, keyed by the pipeline and the snap's label, so the write stays visible."""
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
    target: str               # what SnapLogic names (a URL, a table, an object), for metadata and descriptions
    literal: bool = True      # False: a sink whose target is an expression (keyed by pipeline and snap)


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


def _lit(snap: Snap, key: str) -> str | None:
    st = snap.settings.get(key)
    return st.value.strip() if st is not None and not st.expression and isinstance(st.value, str) and st.value.strip() else None


def _table(system: str, schema: str | None, table: str) -> tuple[str, ...]:
    parts = [p.strip('"[]` ') for p in table.split(".")]
    if schema and len(parts) == 1:
        parts = [schema.strip('"[]` ')] + parts
    return (system, *[_seg(p) for p in parts if p])


_SOQL_FROM = re.compile(r"\bfrom\s+([A-Za-z_][\w]*)", re.I)


def snap_io(snap: Snap) -> tuple[list[Io], Io | None]:
    """(sources, sink) for one snap. Unknown classes and expression-valued sources give nothing."""
    cls = snap.class_id[len(PREFIX):] if snap.class_id.startswith(PREFIX) else snap.class_id
    sources: list[Io] = []
    sink: Io | None = None
    if cls == "binary-simpleread":
        if (u := _lit(snap, "filePath")):
            k, kind = url_key(u)
            sources.append(Io(k, kind, u))
    elif cls == "binary-write":
        u = _lit(snap, "filename")
        if u:
            k, kind = url_key(u)
            sink = Io(k, kind, u)
        else:
            sink = Io((), "file", "an expression path", literal=False)
    elif cls in ("apisuite-httpclient", "rest-get"):
        uri = _lit(snap, "uri" if cls == "apisuite-httpclient" else "serviceUrl")
        method = (_lit(snap, "httpMethod") or "GET").upper() if cls == "apisuite-httpclient" else "GET"
        if method == "GET":
            if uri:
                k, kind = url_key(uri.split("?")[0])
                sources.append(Io(k, kind, uri))
        elif uri:
            k, kind = url_key(uri.split("?")[0])
            sink = Io(k, kind, f"{method} {uri}")
        else:
            sink = Io((), "http", f"{method} to an expression URL", literal=False)
    elif cls == "salesforce-read":
        if (o := _lit(snap, "objectType")):
            sources.append(Io(("salesforce", _seg(o)), "salesforce", f"Salesforce {o}"))
    elif cls == "salesforce-query":
        for st in snap.settings.values():
            if not st.expression and isinstance(st.value, str) and re.search(r"\bselect\b.+\bfrom\b", st.value, re.I | re.S):
                if (m := _SOQL_FROM.search(st.value)):
                    sources.append(Io(("salesforce", _seg(m.group(1))), "salesforce", f"Salesforce {m.group(1)}"))
                break
    elif cls == "salesforce-create":
        o = _lit(snap, "objectType")
        sink = Io(("salesforce", _seg(o)), "salesforce", f"Salesforce {o}") if o else Io((), "salesforce", "an expression object", literal=False)
    elif cls in ("redshift-select", "sqlserver-select"):
        system = "redshift" if cls.startswith("redshift") else "sqlserver"
        if (t := _lit(snap, "tableName")):
            sources.append(Io(_table(system, _lit(snap, "schemaName"), t), system, t))
    elif cls in ("redshift-insert", "sqlserver-insert"):
        system = "redshift" if cls.startswith("redshift") else "sqlserver"
        t = _lit(snap, "tableName")
        sink = Io(_table(system, _lit(snap, "schemaName"), t), system, t) if t else Io((), system, "an expression table", literal=False)
    return sources, sink


# The generated op's variable holding what a sink wrote (its handler's own name for it), for dagster/row_count
SINK_COUNT_VAR = {"binary-write": "blobs", "redshift-insert": "rows", "sqlserver-insert": "rows", "salesforce-create": "X", "apisuite-httpclient": "X"}
# Read snaps whose op may be retried as a whole (a retry re-reads; for a write it would re-send every document, so writes are never retried)
RETRYABLE = {"binary-simpleread", "redshift-select", "sqlserver-select", "salesforce-read", "salesforce-query", "rest-get"}


@dataclass
class ProjectLineage:
    """Keys every pipeline writes, found before any pipeline is converted: a key written by two pipelines is prefixed by each pipeline's slug (one asset per
    key), and a source some pipeline writes is a real upstream asset rather than an external one."""
    writers: dict[tuple, set] = field(default_factory=dict)

    def add(self, pipe_slug: str, snaps: list[Snap]) -> None:
        for s in snaps:
            _, sink = snap_io(s)
            if sink is not None and sink.literal:
                self.writers.setdefault(sink.key, set()).add(pipe_slug)

    def sink_key(self, pipe_slug: str, snap: Snap, io: Io) -> tuple[str, ...]:
        if not io.literal:
            return (pipe_slug, _seg(snap.label or snap.class_id))
        return (pipe_slug, *io.key) if len(self.writers.get(io.key, ())) > 1 else io.key

    def produced(self, key: tuple) -> bool:
        return len(self.writers.get(key, ())) == 1
