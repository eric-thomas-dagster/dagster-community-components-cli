"""Runtime helpers copied into every generated project as `snaplogic_rt.py` (imported there as `sl`).

Documents are Python dicts; a stream is a list of documents or of `Blob`s (SnapLogic binary data). The helpers are strict on purpose: where SnapLogic's own
coercion rules were not verified, they raise `SnapLogicCaveat` instead of guessing. Nothing here was compared with a SnapLogic engine.
"""
from __future__ import annotations

import csv
import io
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class SnapLogicCaveat(RuntimeError):
    """A converted unit that cannot run faithfully. Always carries `SNAPLOGIC-CAVEAT: <reason>`."""


def caveat(reason: str):
    raise SnapLogicCaveat(f"SNAPLOGIC-CAVEAT: {reason}")


def todo(expr: str, reason: str):
    caveat(f"expression not translated ({reason}): {expr}")


@dataclass
class Blob:
    data: bytes
    name: str = ""


# ---- expression helpers ---------------------------------------------------------------------------------------------------------------
def param(P: dict, name: str):
    if name not in P:
        caveat(f"pipeline parameter {name!r} is not defined")
    return P[name]


def member(obj: Any, key: str, null_safe: bool = False):
    if isinstance(obj, dict) and key in obj:
        return obj[key]
    if null_safe:
        return None
    caveat(f"field {key!r} is missing (SnapLogic's missing-field behavior is unverified here; set nullSafeAccess on the snap to read it as null)")


def index(obj: Any, k: Any, null_safe: bool = False):
    if isinstance(obj, dict) and isinstance(k, str):
        return member(obj, k, null_safe)
    if isinstance(obj, list) and isinstance(k, int) and not isinstance(k, bool) and 0 <= k < len(obj):
        return obj[k]
    if null_safe:
        return None
    caveat(f"cannot index {type(obj).__name__} with {k!r}")


def length(x: Any):
    if isinstance(x, (str, list)):
        return len(x)
    caveat(f".length of {type(x).__name__}")


def _kind(x: Any) -> str:
    if x is None:
        return "null"
    if isinstance(x, bool):
        return "bool"
    if isinstance(x, (int, float)):
        return "num"
    return type(x).__name__


def js_str(x: Any) -> str:
    if isinstance(x, str):
        return x
    if x is None:
        return "null"
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, int):
        return str(x)
    if isinstance(x, float):
        return str(int(x)) if x == int(x) else repr(x)
    caveat(f"string concatenation with a {type(x).__name__} (its text form is unverified)")


def concat(a: Any, b: Any) -> str:
    return js_str(a) + js_str(b)


def b(x: Any) -> bool:
    if isinstance(x, bool):
        return x
    caveat(f"non-boolean {x!r} used as a condition (truthiness rules are unverified)")


def _same(a: Any, b_: Any):
    ka, kb = _kind(a), _kind(b_)
    if ka != kb:
        if "null" in (ka, kb):
            return None            # null against anything else: handled by caller
        caveat(f"comparison of {ka} with {kb} (type coercion rules are unverified)")


def eq(a: Any, b_: Any) -> bool:
    if _same(a, b_) is None and (a is None or b_ is None):
        return a is None and b_ is None
    return a == b_


def ne(a: Any, b_: Any) -> bool:
    return not eq(a, b_)


def _ord(a: Any, b_: Any):
    ka, kb = _kind(a), _kind(b_)
    if ka != kb or ka not in ("num", "str"):
        caveat(f"ordering comparison of {ka} with {kb} is unverified")


def lt(a, b_): _ord(a, b_); return a < b_
def gt(a, b_): _ord(a, b_); return a > b_
def le(a, b_): _ord(a, b_); return a <= b_
def ge(a, b_): _ord(a, b_); return a >= b_


def method(obj: Any, name: str, args: list):
    if not isinstance(obj, str):
        caveat(f".{name}() on a {type(obj).__name__}")
    for a in args:
        if not isinstance(a, str):
            caveat(f".{name}() with a non-string argument")
    if name == "toLowerCase":
        return obj.lower()
    if name == "toUpperCase":
        return obj.upper()
    if name == "trim":
        return obj.strip()
    if name == "startsWith":
        return obj.startswith(args[0])
    if name == "endsWith":
        return obj.endswith(args[0])
    if name == "indexOf":
        return obj.find(args[0])
    if name == "split":
        return obj.split(args[0])
    caveat(f"method {name}")


# ---- stream helpers ---------------------------------------------------------------------------------------------------------------------
def docs(stream: list) -> list[dict]:
    out = []
    for d in stream:
        if isinstance(d, Blob):
            caveat("a binary stream reached a snap that needs documents (add a parser snap)")
        out.append(d)
    return out


def blobs(stream: list) -> list[Blob]:
    out = []
    for d in stream:
        if not isinstance(d, Blob):
            caveat("a document stream reached a snap that needs binary data (add a formatter snap)")
        out.append(d)
    return out


def set_path(target: dict, path: list[str], value: Any):
    cur = target
    for p in path[:-1]:
        cur = cur.setdefault(p, {})
    cur[path[-1]] = value


def get_path(doc: Any, path: list[str], null_safe: bool = False):
    cur = doc
    for p in path:
        cur = member(cur, p, null_safe)
    return cur


# ---- file and format helpers ------------------------------------------------------------------------------------------------------------
def local_path(url: str) -> Path:
    """File snaps: `file:///x` is a local path. A path without a scheme, or sldb:/// or plexfs:/, is SnapLogic's own file store (a project-space file),
    which has no Dagster equivalent: it is mapped to a directory named by SNAPLOGIC_FILE_ROOT (default: the working directory). This mapping is a decision
    for the migrating team, not SnapLogic behavior."""
    for pre in ("file:///", "file://", "file:/"):
        if url.startswith(pre):
            return Path("/" + url[len(pre):].lstrip("/"))
    for pre in ("sldb:///", "sldb:/", "plexfs:///", "plexfs:/"):
        if url.startswith(pre):
            url = url[len(pre):]
            break
    return Path(os.environ.get("SNAPLOGIC_FILE_ROOT", ".")) / url.lstrip("/")


def csv_parse(blob_list: list[Blob], delimiter: str, quote: str, header: bool, skip: int, columns: list[str] | None) -> list[dict]:
    out: list[dict] = []
    for bl in blob_list:
        text = bl.data.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter, quotechar=quote))[skip:]
        if header:
            if not rows:
                continue
            names, rows = rows[0], rows[1:]
        else:
            if not columns:
                caveat("CSV Parser without a header row needs a column list")
            names = columns
        for r in rows:
            if not any(c.strip() for c in r):
                continue            # ignoreEmptyData is True in every sample; other values are refused by the converter
            out.append({n: (r[i] if i < len(r) else None) for i, n in enumerate(names)})
    return out


def csv_format(doc_list: list[dict], delimiter: str, quote: str, quote_all: bool, header: bool) -> list[Blob]:
    if not doc_list:
        return []
    names = list(doc_list[0].keys())
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter, quotechar=quote, quoting=csv.QUOTE_ALL if quote_all else csv.QUOTE_MINIMAL, lineterminator="\n")
    if header:
        w.writerow(names)
    for d in doc_list:
        w.writerow(["" if d.get(n) is None else js_str(d[n]) if not isinstance(d.get(n), (dict, list)) else json.dumps(d[n]) for n in names])
    return [Blob(buf.getvalue().encode("utf-8"))]


def json_parse(blob_list: list[Blob], elements_as_docs: bool) -> list[dict]:
    out: list[Any] = []
    for bl in blob_list:
        v = json.loads(bl.data.decode("utf-8-sig"))
        if isinstance(v, list) and elements_as_docs:
            out.extend(v)
        else:
            out.append(v)
    return out


def json_format(doc_list: list[dict], single: bool, lines: bool, pretty: bool) -> list[Blob]:
    dump = (lambda v: json.dumps(v, indent=2)) if pretty else json.dumps
    if lines:
        return [Blob("\n".join(json.dumps(d) for d in doc_list).encode("utf-8"))]
    if single:
        return [Blob(dump(d).encode("utf-8")) for d in doc_list]
    return [Blob(dump(doc_list).encode("utf-8"))]


# ---- more stream, I/O and SQL helpers ---------------------------------------------------------------------------------------------------
def cat(streams: list[list]) -> list:
    out: list = []
    for s in streams:
        out.extend(s)
    return out


def read_url(url: str, s3=None, http=None) -> Blob:
    """Read one file. s3:// uses the registry S3 resource's client when given, else boto3's default credentials; http(s):// uses the HTTP resource's session when
    given, else plain requests; anything else is a local or SnapLogic-file-store path (see `local_path`)."""
    if url.startswith("s3://"):
        bucket, _, key = url[5:].partition("/")
        client = s3.get_client() if s3 is not None else __import__("boto3").client("s3")
        return Blob(client.get_object(Bucket=bucket, Key=key)["Body"].read(), url)
    if url.startswith(("http://", "https://")):
        import requests
        r = (http.get_session() if http is not None else requests).get(url, timeout=60)
        r.raise_for_status()
        return Blob(r.content, url)
    if "://" in url and not url.startswith(("file:", "sldb:", "plexfs:")):
        caveat(f"File Reader scheme not converted: {url.split('://')[0]}://")
    return Blob(local_path(url).read_bytes(), url)


def write_url(blob: Blob, url: str, create_dir: bool, s3=None) -> None:
    if url.startswith("s3://"):
        bucket, _, key = url[5:].partition("/")
        client = s3.get_client() if s3 is not None else __import__("boto3").client("s3")
        client.put_object(Bucket=bucket, Key=key, Body=blob.data)
        return
    if "://" in url and not url.startswith(("file:", "sldb:", "plexfs:")):
        caveat(f"File Writer scheme not converted: {url.split('://')[0]}://")
    p = local_path(url)
    if create_dir:
        p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(blob.data)


def request(session, method: str, url: str, headers: dict, params: dict, doc: Any) -> dict:
    r = session.request(method, url, headers=headers or None, params=params or None, timeout=900)
    r.raise_for_status()
    try:
        entity = r.json()
    except ValueError:
        entity = r.text
    return {"entity": entity, "original": doc, "statusCode": r.status_code}


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def sql_literal(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (dict, list)):
        v = json.dumps(v)
    return "'" + str(v).replace("'", "''") + "'"


def insert_sql(schema: str | None, table: str, rows: list[dict]) -> str | None:
    if not rows:
        return None
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    target = (_ident(schema) + "." if schema else "") + _ident(table)
    vals = ",\n".join("(" + ", ".join(sql_literal(r.get(c)) for c in cols) + ")" for r in rows)
    return f"INSERT INTO {target} ({', '.join(_ident(c) for c in cols)}) VALUES\n{vals}"


def insert_params(schema: str | None, table: str, rows: list[dict]):
    """(sql, params) for one multi-row INSERT with psycopg2 `%s` placeholders (what RedshiftResourceComponent.execute_query binds), or None for no rows.
    A dict or list value is sent as JSON text."""
    if not rows:
        return None
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    target = (_ident(schema) + "." if schema else "") + _ident(table)
    row_sql = "(" + ", ".join(["%s"] * len(cols)) + ")"
    params = tuple(json.dumps(v) if isinstance(v, (dict, list)) else v for r in rows for v in (r.get(c) for c in cols))
    return f"INSERT INTO {target} ({', '.join(_ident(c) for c in cols)}) VALUES\n" + ",\n".join([row_sql] * len(rows)), params


def insert_rows(engine, schema: str | None, table: str, rows: list[dict]) -> int:
    """Insert into an EXISTING table through SQLAlchemy (columns are matched by name)."""
    if not rows:
        return 0
    from sqlalchemy import MetaData, Table, inspect
    if not inspect(engine).has_table(table, schema=schema):
        caveat(f"table {schema}.{table} does not exist; SnapLogic's createTable option is not converted (column types would be guessed): create the table first")
    t = Table(table, MetaData(), schema=schema, autoload_with=engine)
    with engine.begin() as conn:
        conn.execute(t.insert(), rows)
    return len(rows)


try:                                                   # the generated project has dagster; the converter's own tests may not
    import dagster as _dg

    class ParamsResource(_dg.ConfigurableResource):
        """A pipeline's parameters: defaults from the .slp, overridable per run through this resource's `values_json` config."""
        values_json: str = "{}"

        def values(self) -> dict:
            return json.loads(self.values_json)
except ImportError:                                    # pragma: no cover
    pass
