"""Runtime helpers copied into every generated project as `snaplogic_rt.py` (imported there as `sl`).

Documents are Python dicts; a stream is a list of documents or of `Blob`s (SnapLogic binary data). The helpers are strict on purpose: where SnapLogic's own
coercion rules were not verified, they raise `SnapLogicCaveat` instead of guessing. No SnapLogic engine was run; the CSV and JSON bytes, the Multi Join clash
names and the splitValue documents follow output files SnapLogic wrote for public pipelines.
"""

import copy
import csv
import io
import json
import operator
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal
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
    headers: dict = field(default_factory=dict)     # Document to Binary's binary header properties


class Num(float):
    """A number with a decimal point or exponent, read from JSON: a float everywhere, that also keeps the decimals it came with (SnapLogic writes 62.0 to
    CSV as 62.0, 1.10 as 1.10)."""

    def __new__(cls, text: str):
        self = super().__new__(cls, text)
        self.text = str(Decimal(text))
        return self

    def __getnewargs__(self):
        return (self.text,)


def json_load(text):
    """JSON whose numbers keep the text they came with (`Num`)."""
    return json.loads(text, parse_float=Num)


def _json_value(v: Any):
    if isinstance(v, Decimal):                      # a database driver's number
        return int(v) if v == v.to_integral_value() and v.as_tuple().exponent >= 0 else float(v)
    raise TypeError(f"Object of type {type(v).__name__} is not JSON serializable")


def json_text(v: Any, pretty: bool = False) -> str:
    """SnapLogic's JSON text: compact, characters as they are (no \\u escapes); pretty: indent 2 and a space on both sides of the colon."""
    kw: dict = {"indent": 2, "separators": (",", " : ")} if pretty else {"separators": (",", ":")}
    return json.dumps(v, ensure_ascii=False, default=_json_value, **kw)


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
    if isinstance(x, (int, float, Decimal)):
        return "num"
    return type(x).__name__


def js_str(x: Any) -> str:
    if isinstance(x, str):
        return x
    if x is None:
        return "null"
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, (int, Decimal)):
        return str(x)
    if isinstance(x, Num):
        return x.text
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
    a, b_ = _pair(a, b_)
    return a == b_


def _pair(a: Any, b_: Any) -> tuple:
    """A Decimal (from a database) next to a float: both as floats, so 1.1 equals 1.1."""
    if isinstance(a, Decimal) and isinstance(b_, float):
        return float(a), b_
    if isinstance(b_, Decimal) and isinstance(a, float):
        return a, float(b_)
    return a, b_


def ne(a: Any, b_: Any) -> bool:
    return not eq(a, b_)


def _order(a: Any, b_: Any, op: str) -> bool:
    ka, kb = _kind(a), _kind(b_)
    if {ka, kb} == {"null", "num"}:
        # null counts as 0 in JavaScript and as unknown in SQL: only the result both agree on (false) is used
        if _OPS[op](a or 0, b_ or 0):
            caveat(f"ordering of null and a number ({a!r} {op} {b_!r}) is unverified")
        return False
    if ka != kb or ka not in ("num", "str"):
        caveat(f"ordering comparison of {ka} with {kb} is unverified")
    return _OPS[op](*_pair(a, b_))


_OPS = {"<": operator.lt, ">": operator.gt, "<=": operator.le, ">=": operator.ge}


def lt(a, b_): return _order(a, b_, "<")
def gt(a, b_): return _order(a, b_, ">")
def le(a, b_): return _order(a, b_, "<=")
def ge(a, b_): return _order(a, b_, ">=")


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
    """Set the value at `path`, creating the objects on the way. An empty path (a Mapper target of $) makes the value the whole document."""
    if not path:
        if not isinstance(value, dict):
            caveat(f"a target of '$' needs an object, not {_kind(value)}")
        new = copy.deepcopy(value)
        target.clear()
        target.update(new)
        return
    cur = target
    for p in path[:-1]:
        cur = cur.setdefault(p, {})
        if not isinstance(cur, dict):
            caveat(f"target ${'.'.join(path)} goes through a value that is not an object")
    cur[path[-1]] = copy.deepcopy(value) if isinstance(value, (dict, list)) else value        # a later row may change it: never the input document


def merge_path(target: dict, path: list[str], value: Any):
    """Mapper target $a.*: every field of the value goes under `path`, over fields of the same name."""
    if not isinstance(value, dict):
        caveat(f"a target of '${'.'.join(path)}.*' needs an object, not {_kind(value)}")
    cur = target
    for p in path:
        cur = cur.setdefault(p, {})
        if not isinstance(cur, dict):
            caveat(f"target ${'.'.join(path)}.* goes through a value that is not an object")
    cur.update(copy.deepcopy(value))


def del_path(target: dict, path: list[str]):
    """Mapper row with an expression and no target: the field the expression names is taken out of the output document."""
    cur = target
    for p in path[:-1]:
        cur = cur.get(p) if isinstance(cur, dict) else None
    if isinstance(cur, dict):
        cur.pop(path[-1], None)


def map_root(doc: dict, path: list[str], pass_through: bool, row, null_safe: bool = False) -> dict:
    """Mapper with mappingRoot $path[*]: `row(element)` maps each element of that list; the rest of the document is kept only with pass-through."""
    lst = get_path(doc, path, null_safe)
    if not isinstance(lst, list):
        if lst is None and null_safe:
            lst = []
        else:
            caveat(f"Mapper mapping root ${'.'.join(path)} is not a list")
    out = copy.deepcopy(doc) if pass_through else {}
    set_path(out, path, [row(el) for el in lst])
    return out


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


def _csv_rows(text: str, delimiter: str, quote: str, escape: str, keep_spaces: bool) -> list[list[str]]:
    """The rows of a CSV text. Spaces around unquoted values are dropped unless `keep_spaces` (inside quotes they always stay), which the csv module cannot
    do because it does not say which values were quoted. The character after `escape` is taken as it is."""
    rows: list[list[str]] = []
    row: list[str] = []
    cell: list[str] = []
    quoted = was_quoted = False
    i, n = 0, len(text)

    def end_cell():
        nonlocal cell, was_quoted
        v = "".join(cell)
        row.append(v if was_quoted or keep_spaces else v.strip(" "))
        cell, was_quoted = [], False

    while i < n:
        ch = text[i]
        if escape and ch == escape and escape != quote and i + 1 < n:
            i += 1
            cell.append(text[i])
        elif quoted:
            if ch != quote:
                cell.append(ch)
            elif text[i + 1:i + 2] == quote:
                cell.append(quote)
                i += 1
            else:
                quoted = False
        elif quote and ch == quote and not was_quoted and not "".join(cell).strip(" "):
            cell, quoted, was_quoted = [], True, True
        elif ch == delimiter:
            end_cell()
        elif ch in "\r\n":
            end_cell()
            rows.append(row)
            row = []
            i += text[i:i + 2] == "\r\n"
        elif not (was_quoted and ch == " "):
            cell.append(ch)
        i += 1
    if quoted:
        raise ValueError("CSV Parser: a quoted value is not closed")
    if cell or row or was_quoted:
        end_cell()
        rows.append(row)
    return rows


def csv_parse(blob_list: list[Blob], delimiter: str, quote: str, header: bool, skip: int, columns: list[str] | None, escape: str = "",
              keep_spaces: bool = False) -> list[dict]:
    out: list[dict] = []
    for bl in blob_list:
        rows = _csv_rows(bl.data.decode("utf-8-sig"), delimiter, quote, escape, keep_spaces)[skip:]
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
            if len(r) > len(names):
                raise ValueError(f"CSV Parser: a row has {len(r)} values for {len(names)} columns (SnapLogic writes it to the error view, which is not converted)")
            out.append({n: (r[i] if i < len(r) else None) for i, n in enumerate(names)})
    return out


def _cell(v: Any) -> str:
    """The text of one CSV value: null empty, booleans true / false, a number with the decimals it came with (62.0), objects and lists as JSON."""
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json_text(v)
    if isinstance(v, float) and not isinstance(v, Num):
        return repr(v)
    return js_str(v)


def csv_format(doc_list: list[dict], delimiter: str, quote: str, quote_all: bool, header: bool, ignore_empty: bool = False) -> list[Blob]:
    """No documents: nothing with `ignore_empty`, else a zero-byte binary (a File Writer writes it only when its writeEmptyFile is on)."""
    if not doc_list:
        return [] if ignore_empty else [Blob(b"")]
    names = list(doc_list[0].keys())
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter, quotechar=quote, quoting=csv.QUOTE_ALL if quote_all else csv.QUOTE_MINIMAL, lineterminator="\n")
    if header:
        w.writerow(names)
    for d in doc_list:
        w.writerow([_cell(d.get(n)) for n in names])
    return [Blob(buf.getvalue().encode("utf-8"))]


def json_parse(blob_list: list[Blob], elements_as_docs: bool) -> list[dict]:
    out: list[Any] = []
    for bl in blob_list:
        v = json_load(bl.data.decode("utf-8-sig"))
        if isinstance(v, list) and elements_as_docs:
            out.extend(v)
        else:
            out.append(v)
    return out


def json_format(doc_list: list[dict], single: bool, lines: bool, pretty: bool, ignore_empty: bool = False) -> list[Blob]:
    """The bytes SnapLogic writes: one compact array of all documents with no newline at the end. No documents: `[]`, or nothing with `ignore_empty`."""
    if not doc_list:
        return [] if ignore_empty else [Blob(b"[]")]
    if lines:
        return [Blob("\n".join(json_text(d) for d in doc_list).encode("utf-8"))]
    if single:
        return [Blob(json_text(d, pretty).encode("utf-8")) for d in doc_list]
    return [Blob(json_text(doc_list, pretty).encode("utf-8"))]


def non_empty(blob_list: list[Blob], write_empty: bool) -> list[Blob]:
    """What a file writer writes: a zero-byte binary makes no file unless writeEmptyFile is on (an older file then stays)."""
    return [b_ for b_ in blob_list if b_.data or write_empty]


# ---- more stream, I/O and SQL helpers ---------------------------------------------------------------------------------------------------
def cat(streams: list[list]) -> list:
    out: list = []
    for s in streams:
        out.extend(s)
    return out


def _sftp_path(url: str) -> str:
    from urllib.parse import unquote, urlsplit
    return unquote(urlsplit(url).path) or "/"


def s3_parts(url: str) -> tuple[str, str]:
    """(bucket, key) of s3://bucket/key, and of SnapLogic's s3:///bucket/key and s3:///bucket@s3.<region>.amazonaws.com/key (the endpoint is dropped)."""
    rest = url.split(":", 1)[1].lstrip("/")
    bucket, _, key = rest.partition("/")
    return bucket.split("@", 1)[0], key


def read_url(url: str, s3=None, http=None, sftp=None) -> Blob:
    """Read one file. s3:// uses the registry S3 resource's client when given, else boto3's default credentials; http(s):// uses the registry HTTP resource
    when given, else plain requests; sftp:// needs the registry SFTP resource (the URL's host is the account's; its path is opened); anything else is a local or
    SnapLogic-file-store path (see `local_path`)."""
    if url.startswith("s3:"):
        bucket, key = s3_parts(url)
        client = s3.get_client() if s3 is not None else __import__("boto3").client("s3")
        return Blob(client.get_object(Bucket=bucket, Key=key)["Body"].read(), url)
    if url.startswith(("http://", "https://")):
        if http is not None:
            return Blob(_raw_get(http, url), url)
        import requests
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        return Blob(r.content, url)
    if url.startswith("sftp://"):
        if sftp is None:
            caveat("sftp:// path but the snap has no SFTP account (wire an SFTPResourceComponent)")
        client = sftp.get_client()
        try:
            with client.open(_sftp_path(url), "rb") as f:
                return Blob(f.read(), url)
        finally:
            client.close()
    if "://" in url and not url.startswith(("file:", "sldb:", "plexfs:")):
        caveat(f"File Reader scheme not converted: {url.split('://')[0]}://")
    return Blob(local_path(url).read_bytes(), url)


def _raw_get(http, url: str) -> bytes:
    """Bytes of a GET through the registry HTTP resource's request(): `content` is the raw response body (a non-2xx raises)."""
    return http.request("GET", url, timeout_seconds=900).content


def write_url(blob: Blob, url: str, create_dir: bool, s3=None, sftp=None) -> None:
    if url.startswith("s3:"):
        bucket, key = s3_parts(url)
        client = s3.get_client() if s3 is not None else __import__("boto3").client("s3")
        client.put_object(Bucket=bucket, Key=key, Body=blob.data)
        return
    if url.startswith("sftp://"):
        if sftp is None:
            caveat("sftp:// path but the snap has no SFTP account (wire an SFTPResourceComponent)")
        client = sftp.get_client()
        try:
            path = _sftp_path(url)
            if create_dir:
                parts, cur = [p for p in path.rsplit("/", 1)[0].split("/") if p], ""
                for part in parts:
                    cur += "/" + part
                    try:
                        client.stat(cur)
                    except OSError:
                        client.mkdir(cur)
            with client.open(path, "wb") as f:
                f.write(blob.data)
        finally:
            client.close()
        return
    if "://" in url and not url.startswith(("file:", "sldb:", "plexfs:")):
        caveat(f"File Writer scheme not converted: {url.split('://')[0]}://")
    p = local_path(url)
    if create_dir:
        p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(blob.data)


# ---- HTTP through the registry HTTPResource ---------------------------------------------------------------------------------------------
NO_BODY = object()          # the request has no entity (distinct from a null entity value)


def _send(res, method: str, url: str, headers: dict, params: dict | None, entity: Any, timeout: Any):
    kw: dict = {}
    if entity is not NO_BODY:
        if isinstance(entity, (dict, list)):
            kw["json_body"] = entity            # documented: a raw entity taken from a document is converted into JSON
        elif isinstance(entity, str):
            kw["body"] = entity
        elif entity is not None:
            caveat(f"HTTP request entity of type {type(entity).__name__} (its serialization is unverified)")
    r = res.request(method, url, headers=headers or None, params=params or None, raise_on_failure=False, timeout_seconds=int(timeout) if timeout else None, **kw)
    if r.status_code == -1:
        raise RuntimeError(f"{method} {url}: {r.body}")
    return r


def _body_json(r) -> Any:
    """The parsed body, its numbers keeping their decimals (the resource's own `json` turns 62.0 into a plain float, and 1.10 into 1.1)."""
    try:
        v = json_load(r.body)
    except (TypeError, ValueError):
        return r.json
    return v if v == r.json else r.json


def entities(pages: list[dict]) -> list[dict]:
    """HTTP Client with extractEntity on: the response body itself is the output, one document per element when it is a list."""
    out: list = []
    for p in pages:
        out.extend(p["entity"] if isinstance(p["entity"], list) else [p["entity"]])
    for d in out:
        if not isinstance(d, dict):
            caveat(f"HTTP Client: an extracted entity that is a {_kind(d)}, not an object")
    return out


def _wrap(r, doc: Any, wrap: str, text: bool = False) -> dict:
    entity = r.body if text or r.json is None else _body_json(r)
    if wrap == "rest":
        return {"entity": entity, "statusLine": {"statusCode": r.status_code}, "headers": dict(r.headers), "original": doc}
    return {"entity": entity, "original": doc, "statusCode": r.status_code}


def _check(r, method: str, url: str, fail_non2xx: bool) -> None:
    if fail_non2xx and not r.success:
        raise RuntimeError(f"{method} {url} returned HTTP {r.status_code} (SnapLogic would write it to the error view; error views are not converted): {r.body[:500]}")


def http_call(res, method: str, url: str, headers: dict, params: dict, entity: Any, doc: Any, *, fail_non2xx: bool, timeout: Any = None, wrap: str = "http",
              text: bool = False) -> dict:
    """One HTTP Client / REST Get request through the registry HTTPResource.request(raise_on_failure=False), as an output document."""
    r = _send(res, method, url, headers, params, entity, timeout)
    _check(r, method, url, fail_non2xx)
    return _wrap(r, doc, wrap, text)


def http_pages(res, method: str, url: str, headers: dict, params: dict, doc: Any, *, has_next, next_url, max_pages: int | None, reuse_params: bool, wrap: str,
               entity: Any, fail_non2xx: bool, timeout: Any = None) -> list[dict]:
    """Response-driven pagination: after each page, `has_next(page_doc)` (stop when false or null: documented) and `next_url(page_doc)` give the next request.
    Without a page limit, stop with a caveat after 1000 pages rather than loop forever."""
    out: list[dict] = []
    cap = max_pages or 1000
    cur, cur_params = url, params
    for _ in range(cap):
        r = _send(res, method, cur, headers, cur_params, entity, timeout)
        _check(r, method, cur, fail_non2xx)
        page = _wrap(r, doc, wrap)
        out.append(page)
        more = has_next(page)
        if more is None or more is False:
            return out
        if not isinstance(more, bool):
            caveat(f"pagination Has next evaluated to {more!r}, not a boolean (truthiness rules are unverified)")
        nxt = next_url(page)
        if not isinstance(nxt, str) or not nxt:
            caveat(f"pagination Next URL evaluated to {nxt!r}")
        cur, cur_params = nxt, (params if reuse_params else None)
    if not max_pages:
        caveat("pagination did not stop after 1000 pages (set the snap's page limit, or check Has next)")
    return out


def _path(page: dict, path: str) -> Any:
    """`$entity.<path>` on a page document, with the same strict member access as the translated expressions in `http_pages` (a missing field is a caveat)."""
    cur = member(page, "entity")
    for part in path.split("."):
        cur = member(cur, part)
    return cur


def page_docs(pages, doc: Any, method: str, url: str, *, next_field: str, has_field: str, max_pages: int | None, wrap: str, fail_non2xx: bool) -> list[dict]:
    """Output documents of a registry HTTPResource.paginate(raise_on_failure=False, flatten=False): one per page, each with that page's status code. A non-2xx
    page stops paginate() and is kept on `.pages`: it becomes a document, or fails the op when `fail_non2xx`. Has next is read on every page as `http_pages`
    evaluates it (a missing field, or a value that is not a boolean or null, is a caveat), and where paginate() stopped the same checks apply: a true Has next
    needs a Next URL, pagination never continues past a non-2xx page here, and without a page limit reaching 1000 pages stops with a caveat."""
    out: list[dict] = []
    for p in pages.pages:
        _check(p, method, p.url or url, fail_non2xx)
        page = _wrap(p, doc, wrap)
        out.append(page)
        more = _path(page, has_field)
        if more is not None and not isinstance(more, bool):
            caveat(f"pagination Has next evaluated to {more!r}, not a boolean (truthiness rules are unverified)")
    if out and _path(out[-1], has_field) is True:
        if not pages.pages[-1].success:
            caveat(f"pagination Has next is true on an HTTP {pages.pages[-1].status_code} page: paginating past a non-2xx page is not converted")
        nxt = _path(out[-1], next_field)
        if not isinstance(nxt, str) or not nxt:
            caveat(f"pagination Next URL evaluated to {nxt!r}")
        if not max_pages:
            caveat("pagination did not stop after 1000 pages (set the snap's page limit, or check Has next)")
    return out


# ---- Salesforce and SQL helpers ----------------------------------------------------------------------------------------------------------
def with_original(rows: list[dict], doc: Any, pass_through: bool, ignore_empty: bool) -> list[dict]:
    """Documented for Salesforce Read/SOQL and the SQL Select snaps: with Pass through the input document goes under 'original'; with no result and Ignore
    empty result cleared, the input passes through (Pass through) or one empty document is written."""
    if not rows:
        if ignore_empty:
            return []
        return [{"original": doc}] if pass_through else [{}]
    return [{**r, "original": doc} for r in rows] if pass_through else list(rows)


def check_bulk_job(job: dict, sobject: str) -> None:
    """A Bulk API 2.0 ingest job summary from the registry SalesforceResource: anything but JobComplete with no failed record fails the op."""
    if job.get("state") != "JobComplete" or job.get("records_failed"):
        raise RuntimeError(f"Salesforce Bulk insert into {sobject!r}: job {job.get('job_id')} ended {job.get('state')} with {job.get('records_failed')} failed "
                           "record(s) (SnapLogic sends failed records to the error view, which is not converted)")


def soql_all_fields(sf, sobject: str) -> str:
    """SELECT every field of an object (Salesforce Read with no output fields), from the registry resource's describe_sobject()."""
    names = [f["name"] for f in (sf.describe_sobject(sobject) or {}).get("fields", [])]
    if not names:
        caveat(f"describe of Salesforce object {sobject!r} returned no fields")
    return f"SELECT {', '.join(names)} FROM {sobject}"


def _table_ref(schema: str | None, table: str) -> str:
    """SnapLogic's table setting is SQL text (it may already be schema-qualified and quoted, e.g. "s"."t"): used as given; schema is prefixed only when the table is bare."""
    table = table.strip()
    if "." in table or not schema or not schema.strip():
        return table
    return f"{schema.strip()}.{table}"


def select_sql(schema: str | None, table: str, where: str | None, limit: Any = None, offset: Any = None) -> str:
    q = f"SELECT * FROM {_table_ref(schema, table)}"
    if where not in (None, ""):
        q += f" WHERE {where}"
    for kw, v in (("LIMIT", limit), ("OFFSET", offset)):
        if v not in (None, ""):
            if not str(v).isdigit():
                caveat(f"{kw} {v!r} is not a whole number")
            q += f" {kw} {int(v)}"
    return q


def delete_sql(schema: str | None, table: str, where: str | None) -> str:
    return f"DELETE FROM {_table_ref(schema, table)}" + (f" WHERE {where}" if where not in (None, "") else "")


def sa_rows(engine, sql: str) -> list[dict]:
    """Rows keyed by column name, through a SQLAlchemy engine (the registry MssqlResourceComponent's get_engine())."""
    from sqlalchemy import text
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(text(sql))]


def sa_execute(engine, sql: str) -> tuple[list[dict], bool]:
    """Run one statement in a transaction (committed): (rows keyed by column name, whether the statement returned rows). Sent to the driver as is (no
    bind-parameter parsing: a ':' or '%' in the SQL text stays literal)."""
    with engine.begin() as conn:
        r = conn.execution_options(no_parameters=True).exec_driver_sql(sql)
        return ([dict(x._mapping) for x in r], True) if r.returns_rows else ([], False)


def sql_run(res, how: str, sql: str) -> tuple[list[dict], bool]:
    """One statement through a registry SQL resource, as (rows as dicts, returned a result set). 'engine' (get_engine(): Oracle, SQL Server); 'sqlurl'
    (JDBC / MySQL as a SQLAlchemy URL), 'dbapi' (PostgreSQL, Databricks SQL) and 'ctx' (Snowflake) go through the resource's
    execute(sql, fetch_dicts=True, none_if_no_result_set=True) (registry 0.10.235): None for a statement with no result set, [] for a query with no rows."""
    if how == "engine":
        return sa_execute(res.get_engine(), sql)
    if how in ("sqlurl", "dbapi", "ctx"):
        rows = res.execute(sql, fetch_dicts=True, none_if_no_result_set=True)
        return (list(rows), True) if rows is not None else ([], False)
    raise ValueError(f"sql_run: unknown access path {how!r}")


def statement_result(rows: list[dict], returned: bool, doc: Any, has_input: bool, pass_through: bool, ignore_empty: bool) -> list[dict]:
    """Output documents of a database Execute. A query: its rows (`with_original`). A statement with no result set (INSERT, UPDATE, DELETE, MERGE, DDL): one
    document per input holding the input under 'original' (documented; the status fields beside it differ per database and are not produced)."""
    if returned:
        return with_original(rows, doc, pass_through and has_input, ignore_empty)
    return [{"original": doc}] if has_input else [{}]


_QUERY = re.compile(r"(?:\s|\(|--[^\n]*(?:\n|$)|/\*.*?\*/)*(select|with|show)\b", re.I | re.S)


def redshift_run(res, sql: str) -> tuple[list[dict], bool]:
    """One statement through the registry Redshift resource, as (rows, returned a result set); the statement's own first word says whether rows are fetched."""
    if _QUERY.match(str(sql)):
        return list(res.execute_query(sql, None, fetch_results=True, fetch_dicts=True) or []), True
    res.execute_query(sql)
    return [], False


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def sql_literal(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (dict, list)):
        v = json.dumps(v, default=_json_value)
    return "'" + str(v).replace("'", "''") + "'"


def insert_sql(schema: str | None, table: str, rows: list[dict], quote: str | None = '"') -> str | None:
    """A literal multi-row INSERT. `quote`: the identifier quote ('"', or '`' for Databricks); None leaves a plain identifier bare (Snowflake folds bare
    names to upper case, as SnapLogic does unless preserveCaseSensistiveness) and double-quotes any other."""
    if not rows:
        return None
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)

    def q(name: str) -> str:
        if quote is None:
            return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name) else _ident(name)
        return quote + name.replace(quote, quote * 2) + quote
    target = ".".join(q(p) for p in (schema.split(".") if schema else [])) + ("." if schema else "") + q(table)
    vals = ",\n".join("(" + ", ".join(sql_literal(r.get(c)) for c in cols) + ")" for r in rows)
    return f"INSERT INTO {target} ({', '.join(q(c) for c in cols)}) VALUES\n{vals}"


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
    params = tuple(json.dumps(v, default=_json_value) if isinstance(v, (dict, list)) else v for r in rows for v in (r.get(c) for c in cols))
    return f"INSERT INTO {target} ({', '.join(_ident(c) for c in cols)}) VALUES\n" + ",\n".join([row_sql] * len(rows)), params


def bound_insert(res, how: str, schema: str | None, table: str, rows: list[dict], quote: str | None, create_table: bool = False, **kw) -> int:
    """Insert through the registry resource's insert_rows() (Postgres, Snowflake, Databricks SQL, Oracle, SQL URL; 0.10.232, `quote_identifiers` in `kw`
    from 0.10.235): driver binding, `create_table` runs CREATE TABLE IF NOT EXISTS with types from the rows. On 'dbapi' / 'ctx' insert_rows quotes the schema
    as ONE identifier, so a dotted schema (catalog.schema) goes through one literal multi-row INSERT instead (`insert_sql` with `quote`), where
    create_table is not applied. Called with keywords: the SQL URL resource's positional order differs."""
    if not rows:
        return 0
    if schema and "." in schema and how in ("dbapi", "ctx"):          # createTable not applied here: the table must already exist (the snap's TODO says so)
        q = insert_sql(schema, table, rows, quote)
        if q:
            sql_run(res, how, q)
        return len(rows)
    return res.insert_rows(schema=schema, table=table, rows=rows, create_table=create_table, **kw)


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


# ---- Data Validator --------------------------------------------------------------------------------------------------------------------
_MISSING = object()
_TYPES = {"string": (str,), "boolean": (bool,), "array": (list,), "object": (dict,)}


def _lookup(doc: Any, path: list[str]):
    cur = doc
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return _MISSING
        cur = cur[p]
    return cur


def _type_ok(v: Any, want: str) -> bool:
    w = want.strip().lower()
    if w == "any":
        return True
    if w in _TYPES:
        return isinstance(v, _TYPES[w])
    if w == "number":
        return _kind(v) == "num"
    if w == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if w == "null":
        return v is None
    caveat(f"Data Validator: type {want!r} is not converted")


def _broken(v: Any, constraint: str, value: Any) -> str | None:
    """Why the value (present) breaks the constraint, or None."""
    if constraint == "Type":
        return None if _type_ok(v, str(value)) else f"is not of type {value}"
    if constraint == "Pattern":
        return None if isinstance(v, str) and re.search(str(value), v) else f"does not match the pattern {value}"
    try:
        limit = float(value)
    except (TypeError, ValueError):
        caveat(f"Data Validator: {constraint} value {value!r} is not a number")
    if constraint in ("MinLength", "MaxLength"):
        ok = isinstance(v, str) and (len(v) >= limit if constraint == "MinLength" else len(v) <= limit)
        return None if ok else f"breaks {constraint} {value}"
    ok = _kind(v) == "num" and (float(v) >= limit if constraint == "Minimum" else float(v) <= limit)
    return None if ok else f"breaks {constraint} {value}"


def validate(doc_list: list[dict], rules: list[tuple]) -> tuple[list[dict], list[dict]]:
    """(valid, invalid) for the Data Validator's constraints; an invalid document is {'error', 'reason', 'original'} (what goes to the error view).
    Required: the path exists and is not null, whatever the constraint value (documented: it is ignored). The others are checked on a value that is present."""
    valid, invalid = [], []
    for doc in doc_list:
        errs = []
        for path, constraint, value in rules:
            v = _lookup(doc, path)
            name = "$" + ".".join(path)
            if constraint == "Required":
                if v is _MISSING or v is None:
                    errs.append(f"{name} is required")
            elif v is not _MISSING and (why := _broken(v, constraint, value)):
                errs.append(f"{name} {why}")
        (invalid if errs else valid).append({"error": "Data validation failed", "reason": "; ".join(errs), "original": doc} if errs else doc)
    return valid, invalid


# ---- run metadata ----------------------------------------------------------------------------------------------------------------------
def step_documents(context, prefix: str, key: str = "documents") -> dict:
    """{op name: {output view: documents}} for this run's ops of one pipeline (each op records `documents` on its outputs), read back from the run's
    event log so the pipeline's materialization shows how many documents went through each snap, as SnapLogic's run statistics do."""
    from dagster import DagsterEventType
    out: dict = {}
    for e in context.instance.all_logs(context.run_id, of_type=DagsterEventType.STEP_OUTPUT):
        de = e.dagster_event
        data = de.event_specific_data
        md = getattr(data, "metadata", None) or {}
        n = md.get(key)
        op = (de.step_key or "").rsplit(".", 1)[-1]
        if n is None or not op.startswith(prefix):
            continue
        out.setdefault(op[len(prefix):], {})[data.step_output_handle.output_name] = n.value
    return dict(sorted(out.items()))


def partitioned(context, P: dict, name: str) -> dict:
    """The pipeline's parameters with `name` set to the run's partition key (the date being processed), when the run has one."""
    return {**P, name: context.partition_key} if context.has_partition_key else P


def pipeline_failed(context, prefix: str) -> bool:
    """Run-failure sensor: did a step of this pipeline (an op named <prefix>...) fail in the failed run?"""
    from dagster import DagsterEventType
    return any((e.dagster_event.step_key or "").rsplit(".", 1)[-1].startswith(prefix)
               for e in context.instance.all_logs(context.dagster_run.run_id, of_type=DagsterEventType.STEP_FAILURE))


# ---- more flow and transform snaps -----------------------------------------------------------------------------------------------------
def _scalar_parents(doc: Any, path: list[str]) -> dict:
    """The scalar fields of each object on the way from `doc` to the list at `path` (outer first, so nearer parents win)."""
    found: dict = {}
    node = doc
    for key in [None] + list(path[:-1]):
        if key is not None:
            node = node.get(key) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            break
        found.update({k: v for k, v in node.items() if not isinstance(v, (dict, list))})
    return found


def _element(el: Any) -> dict:
    """One element of a split list as a document: an object as it is, a text or number as {"splitValue": x}."""
    if isinstance(el, list):
        caveat("JSON Splitter: a list element that is itself a list (its output shape is not converted)")
    return copy.deepcopy(el) if isinstance(el, dict) else {"splitValue": el}


def _include(d: dict, doc: dict, include: list[tuple], show_null: bool, without: list[str] | None) -> dict:
    """Copy each include path (output name, parent path) into the document, over a field of the same name. A null (or missing) one is left out unless
    `show_null`; `without` (excludeList): the split list is taken out of what is copied."""
    for name, p in include:
        if without is not None and p == without:
            continue
        v = copy.deepcopy(get_path(doc, p, True))
        if without is not None and without[:len(p)] == p and isinstance(v, dict):
            del_path(v, without[len(p):])
        if v is not None or show_null:
            d[name] = v
    return d


def split(doc_list: list[dict], path: list[str], include: list[tuple], null_safe: bool, parents: bool = False, show_null: bool = False,
          exclude: bool = False) -> list[dict]:
    """JSON Splitter: one document per element of the list at `path` (an object there counts as a list of one); each `include` (output name, parent path)
    copies a parent field into it; `parents` (Include scalar parents) adds the scalar fields of the objects above the list, the element's own fields winning."""
    out = []
    for doc in doc_list:
        up = _scalar_parents(doc, path) if parents else {}
        lst = get_path(doc, path, null_safe)
        if lst is None and null_safe:
            continue
        if isinstance(lst, dict):
            lst = [lst]
        if not isinstance(lst, list):
            caveat(f"JSON Splitter: ${'.'.join(path)} is not a list")
        out += [_include({**copy.deepcopy(up), **_element(el)}, doc, include, show_null, path if exclude else None) for el in lst]
    return out


def split_nested(doc_list: list[dict], outer: list[str], inner: list[str], include: list[tuple], null_safe: bool, parents: bool, show_null: bool = False,
                 exclude: bool = False) -> list[dict]:
    """JSON Splitter on a path with [*] in the middle (outer[*].inner): every element of the list at `outer` is split on `inner`."""
    out = []
    for doc in doc_list:
        lst = get_path(doc, outer, null_safe)
        if lst is None and null_safe:
            continue
        if not isinstance(lst, list):
            caveat(f"JSON Splitter: ${'.'.join(outer)} is not a list")
        up = _scalar_parents(doc, outer) if parents else {}
        for el in lst:
            sub = get_path(el, inner, True) if isinstance(el, dict) else None
            if isinstance(sub, list):
                rows = split([el], inner, [], True, parents)
            elif isinstance(sub, dict):
                rows = [copy.deepcopy(sub)]
            elif sub is None and null_safe:
                continue
            else:
                caveat(f"JSON Splitter: ${'.'.join(inner)} in an element of ${'.'.join(outer)} is not a list or an object")
            out += [_include({**up, **r}, doc, include, show_null, outer if exclude else None) for r in rows]
    return out


def group_n(doc_list: list, n: int, target: list[str]) -> list[dict]:
    """Group By N: consecutive documents in groups of n (0: one group of all), each output document holding its group at `target`."""
    if not doc_list:
        return []
    size = n or len(doc_list)
    out = []
    for i in range(0, len(doc_list), size):
        d: dict = {}
        set_path(d, target, list(doc_list[i:i + size]))
        out.append(d)
    return out


def head(doc_list: list, n: int, offset: int) -> list:
    return doc_list[offset:offset + n]


def group_by_n(doc_list: list[dict], size: int, min_size: int, field_name: str) -> list[dict]:
    """Group By N: size 0 puts every document in one group; a group smaller than min_size (the last one) is not output."""
    chunks = [doc_list] if size <= 0 else [doc_list[i:i + size] for i in range(0, len(doc_list), size)]
    return [{field_name: c} for c in chunks if len(c) >= max(min_size, 1)]


def gate(views: dict, ignore_empty: bool) -> list[dict]:
    """Gate, 'All input documents': one document holding every input view's documents, keyed by view name, once all inputs are complete."""
    if ignore_empty and not any(views.values()):
        return []
    return [{k: list(v) for k, v in views.items()}]


def doc_to_binary(doc_list: list[dict], codec: str, headers: list[tuple]) -> list["Blob"]:
    """Document to Binary. DOCUMENT: the document as JSON; NONE: $content (text or bytes) as is; DECODE_BASE64: $content decoded; ENCODE_BASE64: encoded."""
    import base64
    out = []
    for doc in doc_list:
        c = (codec or "ENCODE_BASE64").upper()
        if c == "DOCUMENT":
            data = json_text(doc).encode("utf-8")
        elif c in ("NONE", "DECODE_BASE64", "ENCODE_BASE64"):
            content = doc.get("content") if isinstance(doc, dict) else None
            if content is None:
                caveat("Document to Binary: the document has no $content")
            data = content if isinstance(content, (bytes, bytearray)) else js_str(content).encode("utf-8")
            data = base64.b64decode(data) if c == "DECODE_BASE64" else base64.b64encode(data) if c == "ENCODE_BASE64" else data
        else:
            caveat(f"Document to Binary: codec {codec!r} is not converted")
        out.append(Blob(bytes(data), headers={name: value for name, value in headers}))
    return out


def _merge(left: dict, right: dict, label: str) -> dict:
    """Multi Join's merged document: left fields keep their names; a right field whose name the left has becomes <right view label>_<name>."""
    out = dict(left)
    for k, v in right.items():
        name = f"{label}_{k}" if k in left else k
        if name in out:
            caveat(f"Multi Join: field {name!r} is on both sides after the clash was renamed")
        out[name] = copy.deepcopy(v)
    return out


def _key(v):
    return json.dumps(v, sort_keys=True, default=lambda x: _json_value(x) if isinstance(x, Decimal) else str(x))


def multi_join(left: list[dict], rights: list[tuple], join_type: str) -> list[dict]:
    """Multi Join, joining the left stream with each right stream in turn. `rights`: (view label, documents, [(left path, right path), ...]); no paths: every
    pair matches. Inner: matching pairs; Left outer: also unmatched left documents; Outer: also unmatched right documents. A merged document is the left fields
    then the right fields, a clash renamed (`_merge`). Merge: documents merged by position (document i of each input), join paths unused."""
    cur = [copy.deepcopy(d) for d in left]
    jt = (join_type or "Inner").strip().lower()
    for label, docs_r, paths in rights:
        if jt == "merge":
            n = max(len(cur), len(docs_r))
            cur = [_merge(cur[i] if i < len(cur) else {}, docs_r[i] if i < len(docs_r) else {}, label) for i in range(n)]
            continue
        if jt not in ("inner", "left outer", "outer"):
            caveat(f"Multi Join type {join_type!r} is not converted")
        index: dict = {}
        for j, r in enumerate(docs_r):
            index.setdefault(tuple(_key(get_path(r, rp, True)) for _, rp in paths), []).append(j)
        used, out = set(), []
        for d in cur:
            hits = index.get(tuple(_key(get_path(d, lp, True)) for lp, _ in paths), [])
            for j in hits:
                used.add(j)
                out.append(_merge(d, docs_r[j], label))
            if not hits and jt in ("left outer", "outer"):
                out.append(d)
        if jt == "outer":
            out += [copy.deepcopy(r) for j, r in enumerate(docs_r) if j not in used]
        cur = out
    return cur


def structural(doc_list: list[dict], rows: list[tuple], pass_through: bool) -> list[dict]:
    """Structural Transform: each row (operation, source path, target path) moves or copies a value; without pass-through the output holds only what the
    rows put there."""
    out = []
    for doc in doc_list:
        o = copy.deepcopy(doc) if pass_through else {}
        for op, src, dst in rows:
            v = _lookup(doc, src)
            if v is _MISSING:
                continue
            set_path(o, dst, copy.deepcopy(v))
            if op == "move" and pass_through and dst:
                parent = _lookup(o, src[:-1]) if len(src) > 1 else o
                if isinstance(parent, dict) and src[-1] in parent and src != dst:
                    del parent[src[-1]]
        out.append(o)
    return out


def excel_parse(blob_list: list["Blob"], sheet: Any, header: bool, header_row: int, start_row: Any, end_row: Any) -> list[dict]:
    """Excel Parser through openpyxl: rows of one sheet (index or name) as documents keyed by the header row (or A, B, C... without one). Values keep
    openpyxl's types (numbers, datetimes); empty cells are null."""
    import openpyxl
    out = []
    for b in blob_list:
        wb = openpyxl.load_workbook(io.BytesIO(b.data), read_only=True, data_only=True)
        s = str(sheet if sheet is not None else "0")
        ws = wb.worksheets[int(s)] if s.isdigit() else wb[s]
        rows = list(ws.iter_rows(values_only=True))
        hr = int(header_row or 1)
        names = [str(c) if c is not None else f"col{i}" for i, c in enumerate(rows[hr - 1])] if header and rows else None
        first = int(start_row) if start_row not in (None, "") else (hr + 1 if header else 1)
        last = int(end_row) if end_row not in (None, "") else len(rows)
        for r in rows[first - 1:last]:
            if all(c is None for c in r):
                continue
            keys = names or [openpyxl.utils.get_column_letter(i + 1) for i in range(len(r))]
            out.append({k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in zip(keys, r)})
    return out


def excel_format(doc_list: list[dict], sheet_name: Any, header: bool, numeric_strings: bool, ignore_empty: bool = False) -> list["Blob"]:
    """Excel Formatter through openpyxl: one .xlsx with one sheet; columns are the first document's keys; numeric strings become numbers when
    convertNumericString is set. No documents: a workbook with one empty sheet and no header row, or nothing with `ignore_empty`."""
    import openpyxl
    if not doc_list and ignore_empty:
        return []
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = str(sheet_name or "Sheet0")[:31]
    names = list(doc_list[0].keys()) if doc_list else []
    if header and names:
        ws.append(names)
    for d in doc_list:
        row = []
        for n in names:
            v = d.get(n)
            if isinstance(v, (dict, list)):
                v = json_text(v)
            elif numeric_strings and isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v.strip()):
                v = float(v) if "." in v else int(v)
            row.append(v)
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return [Blob(buf.getvalue())]


# ---- Pipeline Execute of a pipeline converted in the same project ------------------------------------------------------------------------
_CHILD_JOBS: dict = {}


_CHILD_INPUT: list = []


def child_input() -> list:
    """The documents a parent's Pipeline Execute passes to this (child) pipeline's open input view; empty when the pipeline runs on its own."""
    return list(_CHILD_INPUT[-1]) if _CHILD_INPUT else []


def child_docs(got: list, doc: Any) -> list:
    """Pipeline Execute's output: each document the child gave back, with the parent's document under 'original' (binary data stays as it is)."""
    return [{**d, "original": doc} if isinstance(d, dict) else d for d in got]


def run_child(pkg: str, child: str, params: dict, outputs: list[tuple], known: list[str], typed: bool, docs: list | None = None) -> list:
    """Run the child pipeline's asset in-process (a nested execution of the project's own definitions) with `params`, and return the documents of its
    (op, output view) pairs no link takes (what SnapLogic hands back to the parent's Pipeline Execute)."""
    import importlib
    import dagster as dg
    job = _CHILD_JOBS.get((pkg, child))
    if job is None:
        name = f"sl_child_{child}"
        d = importlib.import_module(pkg + ".definitions").defs()
        sel = dg.AssetSelection.assets(child).required_multi_asset_neighbors()
        job = _CHILD_JOBS[(pkg, child)] = dg.Definitions.merge(d, dg.Definitions(jobs=[dg.define_asset_job(name, selection=sel)])).resolve_job_def(name)
    vals = {k: (v if isinstance(v, str) or v is None else json.dumps(v) if isinstance(v, (dict, list)) else js_str(v)) for k, v in params.items() if k in known}
    if typed:
        cfg = vals
    else:
        defaults = getattr(importlib.import_module(f"{pkg}.defs.{child}.{child}"), "PARAM_DEFAULTS", "{}")
        defaults = json.loads(defaults) if isinstance(defaults, str) else defaults
        cfg = {"values_json": json.dumps({**defaults, **vals})}
    _CHILD_INPUT.append(list(docs or []))         # execute_in_process runs the child's ops in this process: child_input() reads this
    try:
        r = job.execute_in_process(run_config={"resources": {f"sl_params_{child}": {"config": cfg}}} if cfg else None)
    finally:
        _CHILD_INPUT.pop()
    out: list = []
    for op, view in outputs:
        out.extend(r.output_for_node(f"{child}.{op}", view) or [])
    return out


# ---- sort, aggregate, group, binary, files, email ----------------------------------------------------------------------------------------
def sort_docs(doc_list: list[dict], keys: list[tuple], null_greater: bool) -> list[dict]:
    """Sort: stable, by each (path, descending) key in turn; nulls first unless null_greater."""
    out = list(doc_list)
    for path, desc in reversed(keys):
        nulls = [d for d in out if get_path(d, path, True) is None]
        vals = [d for d in out if get_path(d, path, True) is not None]
        kinds = {_kind(get_path(d, path, True)) for d in vals}
        if len(kinds) > 1:
            caveat(f"Sort: values of different types under ${'.'.join(path)} ({', '.join(sorted(kinds))})")
        vals.sort(key=lambda d: get_path(d, path, True), reverse=desc)
        first, last = (vals, nulls) if null_greater else (nulls, vals)
        out = (last + first) if desc else (first + last)
    return out


def aggregate(doc_list: list[dict], groups: list[tuple], aggs: list[tuple], integer_mode: bool) -> list[dict]:
    order: list = []
    buckets: dict = {}
    for d in doc_list:
        k = tuple(_key(get_path(d, p, True)) for _, p in groups)
        if k not in buckets:
            buckets[k] = []
            order.append(k)
        buckets[k].append(d)
    if not groups and not order:
        order, buckets = [()], {(): []}
    out = []
    for k in order:
        ds = buckets[k]
        o = {name: copy.deepcopy(get_path(ds[0], p, True)) for name, p in groups} if ds else {}
        for res, fn, p in aggs:
            vals = [get_path(d, p, True) for d in ds]
            nn = [v for v in vals if v is not None]
            if fn == "COUNT":
                r: Any = len(nn)
            elif fn == "COUNT_DISTINCT":
                r = len({_key(v) for v in nn})
            elif fn == "FIRST":
                r = vals[0] if vals else None
            elif fn == "LAST":
                r = vals[-1] if vals else None
            elif fn in ("CONCAT", "UNIQUE_CONCAT"):
                seen, parts = set(), []
                for v in nn:
                    if fn == "UNIQUE_CONCAT" and _key(v) in seen:
                        continue
                    seen.add(_key(v))
                    parts.append(js_str(v))
                r = ",".join(parts)
            else:
                nums = []
                for v in nn:
                    if _kind(v) == "num":
                        nums.append(v)
                    elif not isinstance(v, str):
                        caveat(f"Aggregate {fn}: a {type(v).__name__} value")
                    elif re.fullmatch(r"\s*[+-]?\d+\s*", v):
                        nums.append(int(v))
                    elif re.fullmatch(r"\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\s*", v):
                        nums.append(Num(v.strip()))
                    else:
                        caveat(f"Aggregate {fn}: {v!r} is not a number")
                if any(isinstance(v, float) for v in nums):
                    nums = [float(v) if isinstance(v, Decimal) else v for v in nums]
                if fn == "SUM":
                    r = sum(nums)
                    r = int(r) if integer_mode else r
                elif fn == "AVG":
                    r = sum(nums) / len(nums) if nums else None
                elif fn == "MIN":
                    r = min(nums) if nums else None
                else:
                    r = max(nums) if nums else None
            set_path(o, [res], r)
        out.append(o)
    return out


def group_by_fields(doc_list: list[dict], paths: list[list[str]], target: str) -> list[dict]:
    order: list = []
    buckets: dict = {}
    for d in doc_list:
        k = tuple(_key(get_path(d, p, True)) for p in paths)
        if k not in buckets:
            buckets[k] = {"groupBy": {p[-1]: copy.deepcopy(get_path(d, p, True)) for p in paths}, target: []}
            order.append(k)
        buckets[k][target].append(d)
    return [buckets[k] for k in order]


def binary_to_doc(blob_list: list["Blob"], codec: str) -> list[dict]:
    import base64
    out = []
    for b in blob_list:
        if codec == "ENCODE_BASE64":
            out.append({"content": base64.b64encode(b.data).decode("ascii")})
        elif codec == "DECODE_BASE64":
            out.append({"content": base64.b64decode(b.data).decode("utf-8")})
        elif codec == "BYTE_ARRAY":
            out.append({"content": b.data})
        elif codec == "DOCUMENT":
            v = json_load(b.data.decode("utf-8-sig"))
            out.extend(v if isinstance(v, list) else [v])
        else:
            out.append({"content": b.data.decode("utf-8")})
    return out


def _local_only(url: str, what: str) -> Path:
    if "://" in url and not url.startswith(("file:", "sldb:", "plexfs:")):
        caveat(f"{what}: {url.split('://', 1)[0]}:// paths are not converted (local paths only)")
    return local_path(url)


def delete_url(url: str, missing_ok: bool) -> None:
    p = _local_only(str(url), "File Delete")
    if not p.exists():
        if missing_ok:
            return
        raise FileNotFoundError(f"File Delete: {url} not found")
    p.unlink()


def browse(directory: str, pattern: str) -> list[dict]:
    import datetime
    d = _local_only(str(directory), "Directory Browser")
    base = str(directory).rstrip("/")
    out = []
    for p in sorted(d.glob(str(pattern or "*"))):
        st = p.stat()
        out.append({"Path": f"{base}/{p.name}", "Name": p.name, "Type": "dir" if p.is_dir() else "file", "Size": st.st_size,
                    "Update date": datetime.datetime.fromtimestamp(st.st_mtime, datetime.timezone.utc).isoformat()})
    return out


def addresses(v: Any) -> list[str] | None:
    if v in (None, ""):
        return None
    items = v if isinstance(v, list) else str(v).split(",")
    return [str(a).strip() for a in items if str(a).strip()] or None


# ---- XML ---------------------------------------------------------------------------------------------------------------------------------
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _el_to_obj(el) -> Any:
    kids = list(el)
    text = (el.text or "").strip()
    if not kids and not el.attrib:
        return text
    o: dict = {f"@{_local(k)}": v for k, v in el.attrib.items()}
    for k in kids:
        name, v = _local(k.tag), _el_to_obj(k)
        if name in o:
            o[name] = o[name] if isinstance(o[name], list) else [o[name]]
            o[name].append(v)
        else:
            o[name] = v
    if text:
        o["$"] = text
    return o


def xml_parse(blob_list: list["Blob"], splitter: str | None) -> list[dict]:
    import xml.etree.ElementTree as ET
    out = []
    for b in blob_list:
        root = ET.fromstring(b.data)
        if not splitter:
            out.append({_local(root.tag): _el_to_obj(root)})
            continue
        s = splitter.strip()
        if s.startswith("/"):
            parts = [p for p in s.split("/") if p]
            if not parts or _local(root.tag) != parts[0]:
                hits = []
            else:
                hits = [root]
                for p in parts[1:]:
                    hits = [k for h in hits for k in h if _local(k.tag) == p]
        else:
            hits = [e for e in root.iter() if _local(e.tag) == s]
        out += [{_local(e.tag): _el_to_obj(e)} for e in hits]
    return out


def _obj_to_el(name: str, v: Any):
    import xml.etree.ElementTree as ET
    el = ET.Element(name)
    if isinstance(v, dict):
        for k, x in v.items():
            if k.startswith("@"):
                el.set(k[1:], js_str(x))
            elif k == "$":
                el.text = js_str(x)
            else:
                for item in (x if isinstance(x, list) else [x]):
                    el.append(_obj_to_el(k, item))
    elif v is not None:
        el.text = js_str(v)
    return el


def xml_format(doc_list: list[dict], root: str | None) -> list["Blob"]:
    import xml.etree.ElementTree as ET
    out = []
    for d in doc_list:
        if root:
            el = _obj_to_el(str(root), d)
        else:
            if not isinstance(d, dict) or len(d) != 1:
                caveat("XML Formatter: without a root setting the document needs exactly one top-level key (the root element)")
            (name, v), = d.items()
            el = _obj_to_el(name, v)
        out.append(Blob(b'<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(el, encoding="utf-8").split(b"?>", 1)[-1]))
    return out
