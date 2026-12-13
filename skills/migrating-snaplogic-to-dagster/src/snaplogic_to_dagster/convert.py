"""Deterministic converter: .slp pipelines -> a Dagster project.

Each pipeline becomes one `graph_asset`; each snap becomes an op, and each SnapLogic link becomes an op-to-op dependency (the link graph is the Dagster graph).
Snaps that call a service use a registry `*ResourceComponent` for their Account (emitted as a `defs.yaml`) and the call is plain Python inside the op.
Snaps that cannot be converted faithfully stay in the graph as ops that fail with `SNAPLOGIC-CAVEAT: <reason>`. Nothing was run against a SnapLogic engine:
output is "converted and tested against documented behavior only", never claimed equivalent.

Snap statuses
  native           converted to plain Python and/or a registry resource component, nothing left to decide
  native-with-todo converted, but it carries an unverified assumption or an expression that raises SNAPLOGIC-CAVEAT when evaluated
  stub             a known snap class with no converter yet: the op fails loudly
  unsupported      a snap class this converter has no mapping for: the op fails loudly
"""
from __future__ import annotations

import json
import re
import textwrap
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Callable

import yaml

from . import expr as xp
from .loader import SlpError, load
from .model import Pipeline, Setting, Snap

NATIVE, TODO, STUB, UNSUPPORTED = "native", "native-with-todo", "stub", "unsupported"
RUNTIME_SOURCE = (resources.files("snaplogic_to_dagster") / "runtime.py").read_text(encoding="utf-8-sig")
PREFIX = "com-snaplogic-snaps-"

# settings that change how SnapLogic runs a snap, not what it computes; reported as ignored when they hold a non-default value
IGNORED = {"execution_mode", "executable_during_suggest", "executeDuringPreview", "preventURLEncoding", "advancedProperties", "enableStaging",
           "retries", "retryInterval", "validate", "flushIntervalKb", "UserPermissionsKey", "cannedAcls", "supportTypeExts", "deriveSchemaLimit",
           "schema", "ignoreEmptyStream", "errorPolicy", "escapeChar", "charset", "validateHeaders", "preserveSurroundingSpaces", "maxRetryProp",
           "retryIntervalProp", "sessionParamsProp", "enableIdentityInsert", "writeEmptyFile", "allowNonStandardJson", "newlineCharacter"}

KNOWN_STUB = {"flow-pipeexec", "flow-pipeloop", "transform-multijoin", "transform-jsonsplitter", "transform-excelparser", "transform-excelformatter",
              "transform-structuraltransform", "transform-groupbyn", "transform-conditional", "transform-documenttobinary", "transform-recordreplay",
              "flow-head", "flow-gate", "rest-get", "elt-eltload", "elt-eltscd2", "salesforce-read", "salesforce-create"}


def slug(s: str, limit: int = 40) -> str:
    out = re.sub(r"[^0-9a-zA-Z]+", "_", s or "").strip("_").lower()[:limit] or "x"
    return out if not out[0].isdigit() else "p_" + out


def short(class_id: str) -> str:
    return class_id[len(PREFIX):] if class_id.startswith(PREFIX) else class_id


# ---- accounts -> registry resource components ----------------------------------------------------------------------------------------------
@dataclass
class Account:
    key: str                 # Dagster resource key
    label: str
    ref_class: str
    component: str | None    # registry class, or None when no registry resource fits
    env: list[str]           # environment variable NAMES the generated config reads
    yaml_doc: str | None
    note: str = ""
    used_by: set = field(default_factory=set)


def _tmpl(var: str) -> str:
    return "{{ env." + var + " or 'SET_" + var + "' }}"


def account_for(label: str | None, ref_class: str | None) -> Account:
    cls = (ref_class or "").replace("com-snaplogic-", "")
    tail = cls.rsplit("-", 1)[-1] if cls else "account"
    base = slug(label or tail, 28)
    if re.search(r"(headerauth|httpoauth2|basicauth)account|restbasicauth", cls):
        key, pre = f"sl_http_{base}", f"SL_HTTP_{base.upper()}"
        # no base_url (optional since registry 0.10.206): the snap's uri is absolute and the generated calls pass it as is
        attrs: dict[str, Any] = {"resource_key": key}
        env: list[str] = []
        note = "no base_url: the snap's uri is used as given (it must be absolute)"
        if "basicauth" in cls:
            attrs.update(auth_type="basic", auth_username_env_var=pre + "_USER", auth_password_env_var=pre + "_PASSWORD")
            env += [pre + "_USER", pre + "_PASSWORD"]
        elif "oauth2" in cls:
            attrs.update(auth_type="oauth2_refresh_token", oauth2_token_url=_tmpl(pre + "_TOKEN_URL"), oauth2_client_id_env_var=pre + "_CLIENT_ID",
                         oauth2_client_secret_env_var=pre + "_CLIENT_SECRET", oauth2_refresh_token_env_var=pre + "_REFRESH_TOKEN")
            env += [pre + "_TOKEN_URL", pre + "_CLIENT_ID", pre + "_CLIENT_SECRET", pre + "_REFRESH_TOKEN"]
            note += ("; SnapLogic OAuth2 account: the export keeps no endpoint or credentials, so set the token URL, client id and secret, and a refresh token obtained once from the "
                     "provider's consent flow (the registry resource exchanges it on each session; the authorization-code grant itself is not supported). A provider that uses the "
                     "client-credentials grant needs auth_type oauth2_client_credentials instead")
        else:
            attrs["auth_header_env_var"] = pre + "_AUTH_HEADER"
            env.append(pre + "_AUTH_HEADER")
            note += "; header-auth account: the header name and value are the SnapLogic account's, put the full Authorization value in the variable"
        return Account(key, label or tail, cls, "HTTPResourceComponent", env, _doc("HTTPResourceComponent", attrs), note)
    if "sqlserverdatabaseaccount" in cls:
        key, pre = f"sl_mssql_{base}", f"SL_MSSQL_{base.upper()}"
        attrs = {"resource_key": key, "host": _tmpl(pre + "_HOST"), "database": _tmpl(pre + "_DATABASE"), "username": _tmpl(pre + "_USER"),
                 "password_env_var": pre + "_PASSWORD"}
        return Account(key, label or tail, cls, "MssqlResourceComponent", [pre + "_HOST", pre + "_DATABASE", pre + "_USER", pre + "_PASSWORD"],
                       _doc("MssqlResourceComponent", attrs), "host, database and user are not in the export: set them")
    if "redshiftdatabaseaccount" in cls:
        key, pre = f"sl_redshift_{base}", f"SL_REDSHIFT_{base.upper()}"
        attrs = {"resource_key": key, "host": _tmpl(pre + "_HOST"), "database": _tmpl(pre + "_DATABASE"), "user": _tmpl(pre + "_USER"),
                 "password_env_var": pre + "_PASSWORD"}
        return Account(key, label or tail, cls, "RedshiftResourceComponent", [pre + "_HOST", pre + "_DATABASE", pre + "_USER", pre + "_PASSWORD"],
                       _doc("RedshiftResourceComponent", attrs), "loads without dagster-aws (0.10.206); a real call needs dagster-aws and psycopg2; host, database and user are not in the export: set them")
    if "snowflake" in cls or "eltdatabaseaccount" in cls:
        key, pre = f"sl_snowflake_{base}", f"SL_SNOWFLAKE_{base.upper()}"
        attrs = {"resource_key": key, "account_env_var": pre + "_ACCOUNT", "user_env_var": pre + "_USER", "password_env_var": pre + "_PASSWORD"}
        return Account(key, label or tail, cls, "SnowflakeResourceComponent", [pre + "_ACCOUNT", pre + "_USER", pre + "_PASSWORD"],
                       _doc("SnowflakeResourceComponent", attrs), "no converted snap uses it yet (ELT snaps are stubs); key-pair auth is also available on the component")
    if "salesforce" in cls:
        key, pre = f"sl_salesforce_{base}", f"SL_SALESFORCE_{base.upper()}"
        attrs = {"resource_key": key, "username": _tmpl(pre + "_USER"), "consumer_key_env_var": pre + "_CONSUMER_KEY", "password_env_var": pre + "_PASSWORD",
                 "security_token_env_var": pre + "_SECURITY_TOKEN"}
        return Account(key, label or tail, cls, "SalesforceResourceComponent", [pre + "_USER", pre + "_CONSUMER_KEY", pre + "_PASSWORD", pre + "_SECURITY_TOKEN"],
                       _doc("SalesforceResourceComponent", attrs), "OAuth2 account in SnapLogic; the registry resource also supports auth_mode for JWT or OAuth: choose per org")
    if "smtp" in cls:
        return Account(f"sl_smtp_{base}", label or tail, cls, "SMTPResourceComponent", [], None, "not emitted: no converted snap uses it")
    if "slack" in cls:
        return Account(f"sl_slack_{base}", label or tail, cls, "SlackResourceComponent", [], None, "not emitted: no converted snap uses it")
    if "mongo" in cls:
        return Account(f"sl_mongo_{base}", label or tail, cls, "MongoDBResourceComponent", [], None, "not emitted: no converted snap uses it (requires pymongo)")
    if "openai" in cls:
        comp = "AzureOpenAIResourceComponent" if "azure" in cls else "OpenAIResourceComponent"
        return Account(f"sl_llm_{base}", label or tail, cls, comp, [], None, "not emitted: no converted snap uses it")
    return Account(f"sl_acct_{base}", label or tail, cls, None, [], None, "no registry resource identified: write a small shim or keep the dependent snap a loud stub")


def _doc(typ: str, attrs: dict) -> str:
    return yaml.safe_dump({"type": f"dagster_community_components.{typ}", "attributes": attrs}, sort_keys=False)


# ---- snap handlers -------------------------------------------------------------------------------------------------------------------------
@dataclass
class Ctx:
    pipe: Pipeline
    snap: Snap
    outs: list[str]                       # output views that are linked (the op yields exactly these)
    ins: dict[str, list[str]]             # input view -> op parameter names
    lines: list[str] = field(default_factory=list)
    todos: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    res: set = field(default_factory=set)
    deps: set = field(default_factory=set)
    consumed: set = field(default_factory=set)
    account: Account | None = None
    linked: bool = False              # True when the output views come from real links

    def w(self, line: str = ""):
        self.lines.append(line)

    def s(self, key: str) -> Setting | None:
        self.consumed.add(key)
        return self.snap.settings.get(key)

    def val(self, key: str, default: Any = None) -> Any:
        """A literal (non-expression) setting value."""
        st = self.s(key)
        return default if st is None or st.value is None else st.value

    def py(self, st: Setting | None, default: str = "None") -> str:
        """Python source for a setting: a literal, or the translation of its expression (a raising TODO when not translatable)."""
        if st is None or st.value is None or (st.expression and st.value == ""):
            return default
        if not st.expression or not isinstance(st.value, str):
            return repr(st.value)
        t = xp.translate(st.value)
        if not t.ok:
            self.todos.append(f"expression not translated ({t.reason}): {st.value}")
        return t.py

    def req(self, key: str) -> str:
        """Like `py` for a setting the snap cannot work without: absent or empty becomes a raising TODO, never a None."""
        st = self.s(key)
        if st is None or st.value in (None, ""):
            self.todos.append(f"required setting {key!r} is absent or empty")
            return f"sl.todo({key!r}, 'required setting absent or empty')"
        return self.py(st)

    def expr_py(self, st: Setting | None, default: str = "None") -> str:
        self.consumed.add("<expr>")
        return self.py(st, default)

    def todo(self, text: str):
        self.todos.append(text)

    def inp(self, view: str = "input0") -> str:
        names = self.ins.get(view, [])
        return "sl.cat([" + ", ".join(names) + "])"

    def need_input(self) -> bool:
        return bool(self.ins)

    def produce(self, view_exprs: dict[str, str]):
        self.w("OUTS = {" + ", ".join(f"{k!r}: {v}" for k, v in view_exprs.items()) + "}")


Handler = Callable[[Ctx], None]
HANDLERS: dict[str, Handler] = {}


def handler(*names: str):
    def deco(fn: Handler) -> Handler:
        for n in names:
            HANDLERS[n] = fn
        return fn
    return deco


def _all_views(c: Ctx, expr: str) -> None:
    c.produce({v: expr for v in c.outs})


@handler("flow-copy")
def _copy(c: Ctx):
    c.w(f"X = {c.inp()}")
    c.produce({v: "copy.deepcopy(X)" for v in c.outs})


@handler("flow-union")
def _union(c: Ctx):
    c.w("X = sl.cat([" + ", ".join(p for names in c.ins.values() for p in names) + "])")
    c.todo("Union: output order across inputs is the order of the links here; SnapLogic does not document an order, so do not rely on one")
    _all_views(c, "X")


def _path_of(target: str) -> list[str] | None:
    t = target.strip()
    m = re.fullmatch(r"\$?\[\s*'([^']+)'\s*\]", t) or re.fullmatch(r'\$?\[\s*"([^"]+)"\s*\]', t)
    if m:
        return [m.group(1)]
    t = t[1:] if t.startswith("$") else t
    t = t[1:] if t.startswith(".") else t
    if not t or re.search(r"[\[\]*(){}\s]", t):
        return None
    return t.split(".")


@handler("transform-datatransform")
def _mapper(c: Ctx):
    tr = c.s("transformations")
    spec = tr.value if tr else None
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError:
            spec = None
    pass_through = bool(c.val("passThrough", False)) if not isinstance(c.val("passThrough", False), str) else False
    ns = bool(c.val("nullSafeAccess", False))
    c.consumed.add("nullSafeAccess")
    if not isinstance(spec, dict):
        c.todo("Mapper transformations not readable")
        c.w("sl.caveat('Mapper transformations not readable')")
        c.produce({v: "[]" for v in c.outs})
        return
    root = ((spec.get("mappingRoot") or {}).get("value")) or "$"
    rows = ((spec.get("mappingTable") or {}).get("value")) or []
    c.w(f"ns = {ns}")
    if c.need_input():
        c.w(f"X = sl.docs({c.inp()})")
    else:
        c.w("X = [{}]")
        c.todo("Mapper with no input view: run once on an empty document (SnapLogic's behavior for a Mapper without input was not verified)")
    if root.strip() != "$":
        c.todo(f"Mapper mappingRoot {root!r} is not '$' (root iteration is not converted)")
        c.w(f"sl.caveat({('mappingRoot ' + root)!r} + ' not converted')")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w("    out = copy.deepcopy(doc) if " + str(pass_through) + " else {}")
    for row in rows:
        target = ((row.get("targetPath") or {}).get("value"))
        e = row.get("expression") or {}
        path = _path_of(target) if isinstance(target, str) else None
        if path is None:
            c.todo(f"Mapper row with target {target!r} not converted (path form)")
            c.w(f"    sl.caveat({('mapper target ' + str(target)) !r} + ' not converted')")
            continue
        val = e.get("value")
        if e.get("expression"):
            if not val:
                continue
            t = xp.translate(val)
            if not t.ok:
                c.todo(f"expression not translated ({t.reason}): {val}")
            py = t.py
        else:
            py = repr(val)
            c.todo(f"Mapper constant {val!r} -> {'.'.join(path)} kept as a string; SnapLogic's typing of a non-expression constant was not verified") if isinstance(val, str) and re.fullmatch(r"-?\d+(\.\d+)?|true|false", val) else None
        c.w(f"    sl.set_path(out, {path!r}, {py})")
    c.w("    OUT.append(out)")
    _all_views(c, "OUT")


@handler("flow-filter")
def _filter(c: Ctx):
    py = c.req("filterExpression")
    c.w(f"ns = {bool(c.val('nullSafeAccess', False))}")
    c.w(f"X = sl.docs({c.inp()})")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    if sl.b({py}):")
    c.w("        OUT.append(doc)")
    _all_views(c, "OUT")


@handler("flow-router")
def _router(c: Ctx):
    st = c.s("routes")
    routes = st.value if st else []
    if isinstance(routes, str):
        routes = []
    first = bool(c.val("firstMatch", True))
    c.w("ns = False")
    c.w(f"X = sl.docs({c.inp()})")
    c.w(f"OUTS_ = {{f'output{{i}}': [] for i in range({len(routes)})}}")
    c.w("for doc in X:")
    c.w("    hit = False")
    for i, r in enumerate(routes):
        e = r.get("expression") or {}
        py = c.py(Setting(e.get("value"), bool(e.get("expression"))), "True")
        c.w(f"    if {'not hit and ' if first else ''}sl.b({py}):")
        c.w(f"        OUTS_['output{i}'].append(doc); hit = True")
    c.w("    if not hit:")
    c.w("        sl.caveat('Router: a document matched no route (SnapLogic\\'s handling of unmatched documents was not verified)')")
    c.todo("Router: route i is wired to output view output{i} (in table order); unmatched documents fail instead of being routed anywhere")
    c.w("OUTS = {k: OUTS_.get(k, []) for k in " + repr(c.outs) + "}")


@handler("transform-jsongenerator")
def _jsongen(c: Ctx):
    raw = c.val("editable_content", "null")
    as_docs = bool(c.val("arrayElementsAsDocuments", True))
    c.consumed.add("passThroughProp")
    if c.need_input():
        c.todo("JSON Generator with an input view: per-input-document behavior and passThrough were not verified")
        c.w("sl.caveat('JSON Generator with an input view is not converted')")
        c.produce({v: "[]" for v in c.outs})
        return
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        c.todo("JSON Generator content is not plain JSON (template or expression): not converted")
        c.w("sl.caveat('JSON Generator content is not plain JSON')")
        c.produce({v: "[]" for v in c.outs})
        return
    docs = data if isinstance(data, list) and as_docs else [data]
    c.w(f"OUT = json.loads({json.dumps(docs)!r})")
    _all_views(c, "OUT")


@handler("transform-jsonformatter")
def _jsonfmt(c: Ctx):
    if (c.val("contentPath", "$") or "$") != "$":
        c.todo("JSON Formatter contentPath other than '$' is not converted")
        c.w("sl.caveat('JSON Formatter contentPath is not $')")
    c.consumed.add("header")
    c.w(f"OUT = sl.json_format(sl.docs({c.inp()}), {bool(c.val('formatSingleDocument', False))}, {bool(c.val('jsonLines', False))}, {bool(c.val('prettyPrint', False))})")
    c.todo("JSON Formatter: document framing (single document vs array, JSON lines) follows the setting names; not compared with SnapLogic's output")
    _all_views(c, "OUT")


@handler("transform-jsonparser")
def _jsonparse(c: Ctx):
    if c.val("jsonFilterPath", ""):
        c.todo("JSON Parser jsonFilterPath is not converted")
        c.w("sl.caveat('JSON Parser jsonFilterPath is not converted')")
    c.consumed.add("jsonLines")
    if c.val("jsonLines", False):
        c.todo("JSON Parser jsonLines is not converted")
        c.w("sl.caveat('JSON Parser jsonLines is not converted')")
    c.w(f"OUT = sl.json_parse(sl.blobs({c.inp()}), {bool(c.val('arrayElementsAsDocuments', True))})")
    _all_views(c, "OUT")


@handler("transform-csvparser")
def _csvparse(c: Ctx):
    header = bool(c.val("containsHeader", True))
    cols = [(r.get("columns") or {}).get("value") for r in (c.val("columnList", []) or [])] if not header else None
    if not c.val("ignoreEmptyData", True):
        c.todo("CSV Parser ignoreEmptyData=false is not converted (empty rows are always skipped here)")
    c.consumed.add("columnList")
    c.w(f"OUT = sl.csv_parse(sl.blobs({c.inp()}), {c.val('delimiter', ',')!r}, {c.val('quoteCharacter', chr(34))!r}, {header}, {int(c.val('skipLines', 0) or 0)}, {cols!r})")
    c.notes.append("CSV Parser: every value is a string (no type inference)")
    _all_views(c, "OUT")


@handler("transform-csvformatter")
def _csvfmt(c: Ctx):
    for key, ok in (("useDefinedHeader", False), ("writeBOM", False)):
        if bool(c.val(key, ok)) != ok:
            c.todo(f"CSV Formatter {key} is not converted")
            c.w(f"sl.caveat('CSV Formatter {key} is not converted')")
    if c.val("newlineCharacter", "LF") != "LF":
        c.todo("CSV Formatter newlineCharacter other than LF is not converted")
    mode = c.val("quoteMode", "ALL")
    if mode not in ("ALL", "MINIMAL"):
        c.todo(f"CSV Formatter quoteMode {mode!r} is not converted")
        c.w("sl.caveat('CSV Formatter quoteMode is not converted')")
    c.consumed.update({"outputHeader", "userDefinedHeader"})
    c.w(f"OUT = sl.csv_format(sl.docs({c.inp()}), {c.val('delimiter', ',')!r}, {c.val('quoteCharacter', chr(34))!r}, {mode == 'ALL'}, {bool(c.val('writeHeader', True))})")
    c.notes.append("CSV Formatter: header is the first document's keys in order")
    _all_views(c, "OUT")


def _file_resource(c: Ctx) -> tuple[str, str]:
    s3 = http = "None"
    if c.account and c.account.component == "HTTPResourceComponent":
        c.res.add(c.account.key)
        http = f"context.resources.{c.account.key}"
    return s3, http


@handler("binary-simpleread")
def _fread(c: Ctx):
    py = c.req("filePath")
    _, http = _file_resource(c)
    if c.need_input():
        c.w(f"X = sl.docs({c.inp()})")
        c.w("ns = False")
        c.w("OUT = []")
        c.w("for doc in X:")
        c.w(f"    OUT.append(sl.read_url({py}, None, {http}))")
    else:
        c.w("doc, ns = {}, False")
        c.w(f"OUT = [sl.read_url({py}, None, {http})]")
    c.consumed.add("retries")
    lit = c.val("filePath", "")
    fp = c.snap.settings.get("filePath")
    if isinstance(lit, str) and fp is not None and not fp.expression and "://" not in lit:
        c.todo(f"File Reader path {lit!r} has no scheme: it is a SnapLogic project-space file; mapped to a directory named by SNAPLOGIC_FILE_ROOT (a migration decision)")
    _all_views(c, "OUT")


@handler("binary-write")
def _fwrite(c: Ctx):
    py = c.req("filename")
    if c.val("fileAction", "OVERWRITE") != "OVERWRITE":
        c.todo(f"File Writer fileAction {c.val('fileAction')!r} is not converted (only OVERWRITE)")
        c.w("sl.caveat('File Writer fileAction is not OVERWRITE')")
    c.consumed.update({"createDir", "writeHeader"})
    c.w("doc, ns = {}, False")
    c.w(f"blobs = sl.blobs({c.inp()})")
    c.w("for blob in blobs:")
    c.w(f"    sl.write_url(blob, {py}, {bool(c.val('createDir', False))})")
    lit = c.snap.settings.get("filename")
    if lit is not None and not lit.expression and isinstance(lit.value, str) and "://" not in lit.value:
        c.todo(f"File Writer path {lit.value!r} has no scheme: mapped to a directory named by SNAPLOGIC_FILE_ROOT (a migration decision)")
    if c.linked:
        c.todo("File Writer output view (its result document) is not converted")
        c.w("sl.caveat('File Writer output view is not converted')")
    c.produce({v: "[]" for v in c.outs})


_ENTITY_PATH = re.compile(r"^\$entity((?:\.[A-Za-z_]\w*)+)$")


def _page_fields(pag: dict) -> tuple[str | None, str | None] | None:
    """(next_url_field, has_next_field) for paginate(), from `$entity.a.b` expressions (the response body's dotted path), or None when an expression is anything else."""
    out = []
    for k in ("nextUrl", "hasNext"):
        v = (pag.get(k) or {}).get("value")
        if not v:
            out.append(None)
            continue
        m = _ENTITY_PATH.match(str(v).strip())
        if not m:
            return None
        out.append(m.group(1)[1:])
    return (out[0], out[1]) if any(out) else None


def _kv(rows: Any, k: str, v: str, c: Ctx) -> str:
    items = []
    for r in rows or []:
        kk, vv = r.get(k) or {}, r.get(v) or {}
        if not kk.get("value"):
            continue
        items.append(f"{kk['value']!r}: {c.py(Setting(vv.get('value'), bool(vv.get('expression'))), 'None')}")
    return "{" + ", ".join(items) + "}"


@handler("apisuite-httpclient")
def _http(c: Ctx):
    method = c.py(c.s("httpMethod"), "'GET'")
    uri = c.req("uri")
    ent = c.val("httpEntity", {}) or {}
    etype = (ent.get("entityType") or {}).get("value") if isinstance(ent, dict) else None
    pag = c.val("pagination", {}) or {}
    c.consumed.update({"clientProperties", "enableDebug", "formEncodeSpace"})
    c.w("ns = False")
    if etype not in (None, "none"):
        c.todo(f"HTTP Client request entity type {etype!r} is not converted (only requests without a body)")
        c.w("sl.caveat('HTTP Client request body is not converted')")
    paged = isinstance(pag, dict) and any((pag.get(k) or {}).get("value") for k in ("nextUrl", "hasNext"))
    fields = _page_fields(pag) if paged else None
    has_res = bool(c.account and c.account.component == "HTTPResourceComponent")
    if paged and not (fields and has_res):
        c.todo("HTTP Client pagination is not converted" + ("" if has_res else " (no HTTP account on the snap: the registry paginate() belongs to the HTTP resource)")
               + ("" if fields else " (only `$entity.<dotted path>` expressions for nextUrl and hasNext are translated)"))
        c.w("sl.caveat('HTTP Client pagination is not converted')")
    if has_res:
        c.res.add(c.account.key)
        c.w(f"session = context.resources.{c.account.key}.get_session()")
    else:
        c.w("import requests")
        c.w("session = requests.Session()")
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    if paged and fields and has_res:
        nxt, has = fields
        c.w(f"    pages = context.resources.{c.account.key}.paginate({method}, {uri}, next_url_field={nxt!r}, has_next_field={has!r}, "
            f"headers={_kv(c.val('header', []), 'headerNameProp', 'headerValProp', c)} or None, params={_kv(c.val('queryParam', []), 'paramKeyProp', 'paramValProp', c)} or None)")
        c.w("    OUT.extend({'entity': page, 'original': doc, 'statusCode': 200} for page in pages)")
        c.todo("HTTP Client pagination follows the response's next URL through the registry resource's paginate(): one output document per page (a page whose body is a JSON list is "
               "flattened into one document per element), at most 100 pages, any non-2xx raises; SnapLogic's own stop rules and per-page status codes were not compared")
    else:
        c.w(f"    OUT.append(sl.request(session, {method}, {uri}, {_kv(c.val('header', []), 'headerNameProp', 'headerValProp', c)}, "
            f"{_kv(c.val('queryParam', []), 'paramKeyProp', 'paramValProp', c)}, doc))")
    c.todo("HTTP Client output document is {entity, original, statusCode}, inferred from how the corpus's expressions use $entity and $original; other fields were not verified")
    c.notes.append("non-2xx responses fail the op (SnapLogic can route them to an error view; not converted)")
    _all_views(c, "OUT")


def _insert(c: Ctx, redshift: bool):
    if not c.account or not c.account.component:
        c.todo("no Account on the snap: no connection to insert with")
        c.w("sl.caveat('insert snap has no account')")
        c.produce({v: "[]" for v in c.outs})
        return
    c.res.add(c.account.key)
    c.w("ns = False")
    c.w(f"rows = sl.docs({c.inp('inputRows')})")
    c.w("doc = {}")
    schema = c.py(c.s("schemaName"))
    table = c.req("tableName")
    c.w(f"schema, table = {schema}, {table}")
    c.w("schema = schema.strip('\"') if schema else None")
    c.w("table = table.strip('\"')")
    if redshift:
        c.w("q = sl.insert_params(schema, table, rows)")
        c.w(f"if q: context.resources.{c.account.key}.execute_query(q[0], q[1])")
        c.notes.append("Redshift insert: one parameterized INSERT through the resource's execute_query (psycopg2 binds the values); the table must exist")
    else:
        c.w(f"sl.insert_rows(context.resources.{c.account.key}.get_engine(), schema, table, rows)")
    if c.val("createTable", False):
        c.todo("createTable is set in SnapLogic; here the table must already exist (creating it would guess column types)")
    if c.linked:
        c.todo("insert snap output view (its result documents) is not converted")
        c.w("sl.caveat('insert snap output view is not converted')")
    c.produce({v: "[]" for v in c.outs})


@handler("sqlserver-insert")
def _ins_mssql(c: Ctx):
    _insert(c, False)


@handler("redshift-insert")
def _ins_rs(c: Ctx):
    _insert(c, True)


# ---- one snap -> op ------------------------------------------------------------------------------------------------------------------------
@dataclass
class SnapOutcome:
    instance_id: str
    label: str
    class_id: str
    status: str
    notes: list[str]
    todos: list[str]
    component: str | None = None


def _blank(v: Any) -> bool:
    return v in (None, "", [], {}, False, 0)


def build_op(pipe: Pipeline, snap: Snap, idx: int, outs: list[str], ins: dict[str, list[str]], params_key: str, account: Account | None, linked: bool = False, prefix: str = "") -> tuple[str, SnapOutcome, set]:
    key = short(snap.class_id)
    c = Ctx(pipe, snap, outs, ins, account=account, linked=linked)
    label = re.sub(r"[\"\\\n\r]", "'", snap.label or key)
    h = HANDLERS.get(key)
    if h is None:
        status = STUB if key in KNOWN_STUB else UNSUPPORTED
        why = ("a known snap class with no converter yet" if status == STUB else "snap class has no mapping in this converter")
        c.w(f"sl.caveat({f'{label} ({key}): {why}; see DEFERRED.md for its settings'!r})")
        c.w("OUTS = {" + ", ".join(f"{v!r}: []" for v in outs) + "}")
        c.todos.append(why)
    else:
        h(c)
        status = TODO if c.todos else NATIVE
        err = snap.error_behavior
        if err and err != "fail":
            c.todos.append(f"error behavior {err!r}: SnapLogic would not fail the run here; this op fails on error")
            status = TODO
        # settings read by no part of the converter and holding a non-default value
        extra = sorted(k for k, v in snap.settings.items() if k not in c.consumed and k not in IGNORED and not _blank(v.value))
        if extra:
            c.notes.append("settings not applied: " + ", ".join(extra))
    name = f"s{idx:02d}_{slug(label, 24)}"
    ins_params = [p for names in ins.values() for p in names]
    needs = {params_key} | c.res
    out_decl = ", ".join(f"{v!r}: dg.Out()" for v in outs)
    sig = ", ".join(["context"] + ins_params)
    head = [f"@dg.op(name={prefix + name!r}, required_resource_keys={sorted(needs)!r}, ins={{{', '.join(f'{p!r}: dg.In()' for p in ins_params)}}}, out={{{out_decl}}})",
            f"def {name}({sig}):",
            f'    """{label.replace(chr(34), chr(39))} [{key}] status: {status}"""',
            f"    P = context.resources.{params_key}.values()",
            f"    INS = {{{', '.join(f'{v!r}: [{', '.join(n)}]' for v, n in ins.items())}}}"]
    body = [("    " + ln) if ln else "" for ln in c.lines]
    tail = [f"    yield dg.Output(OUTS[{v!r}], output_name={v!r})" for v in outs]
    for t in c.todos:
        body.insert(0, "    # TODO(SNAPLOGIC): " + t.replace("\n", " "))
    code = "\n".join(head + body + tail) + "\n"
    # a handler's own `import` lines may appear after use; hoist them
    outcome = SnapOutcome(snap.instance_id, label, snap.class_id, status, c.notes, c.todos, account.component if account and c.res else None)
    return code, outcome, c.res


def _topo(snaps: list[Snap], links) -> list[Snap] | None:
    ids = [s.instance_id for s in snaps]
    indeg = {i: 0 for i in ids}
    adj: dict[str, list[str]] = {i: [] for i in ids}
    for l in links:
        if l.src_id in indeg and l.dst_id in indeg:
            adj[l.src_id].append(l.dst_id)
            indeg[l.dst_id] += 1
    order, ready = [], [i for i in ids if indeg[i] == 0]
    while ready:
        n = ready.pop(0)
        order.append(n)
        for m in adj[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                ready.append(m)
    if len(order) != len(ids):
        return None
    by = {s.instance_id: s for s in snaps}
    return [by[i] for i in order]


@dataclass
class PipelineResult:
    name: str
    source: str | None
    slug: str
    module: str
    outcomes: list[SnapOutcome]
    params: list[dict]
    accounts: list[Account]
    warnings: list[str]
    cyclic: bool = False

    def counts(self) -> dict[str, int]:
        c = {NATIVE: 0, TODO: 0, STUB: 0, UNSUPPORTED: 0}
        for o in self.outcomes:
            c[o.status] += 1
        return c

    def coverage(self) -> dict:
        c, n = self.counts(), len(self.outcomes) or 1
        return {"snaps": len(self.outcomes), **c, "native_pct": round(100 * c[NATIVE] / n, 1), "converted_pct": round(100 * (c[NATIVE] + c[TODO]) / n, 1)}


def convert_pipeline(pipe: Pipeline, slug_: str, acct_registry: dict[str, Account]) -> tuple[str, PipelineResult]:
    """The pipeline's Python module source and its result record."""
    params_key = f"sl_params_{slug_}"
    order = _topo(pipe.snaps, pipe.links)
    cyclic = order is None
    snaps = pipe.snaps if cyclic else order
    ids = {s.instance_id for s in snaps}
    links = [l for l in pipe.links if l.src_id in ids and l.dst_id in ids]
    idx = {s.instance_id: n for n, s in enumerate(snaps)}
    outcomes: list[SnapOutcome] = []
    codes: list[str] = []
    handles: dict[str, tuple[str, list[str]]] = {}
    graph: list[str] = []
    used_accounts: dict[str, Account] = {}
    has_out = set()
    for l in links:
        has_out.add(l.src_id)
    for s in snaps:
        n = idx[s.instance_id]
        outs = []
        for l in links:
            if l.src_id == s.instance_id and l.src_view not in outs:
                outs.append(l.src_view)
        linked = bool(outs)
        if not outs:
            outs = ["output0"]
        ins: dict[str, list[str]] = {}
        call_args: list[str] = []
        for l in links:
            if l.dst_id != s.instance_id:
                continue
            p = f"i{len(call_args)}"
            ins.setdefault(l.dst_view, []).append(p)
            var, souts = handles[l.src_id]
            call_args.append(f"{p}={var}" if len(souts) == 1 else f"{p}={var}.{l.src_view}")
        acct = None
        if s.account and (s.account.label or s.account.ref_class_id):
            a = account_for(s.account.label, s.account.ref_class_id)
            acct = acct_registry.setdefault(a.key, a)
            acct.used_by.add(pipe.name or slug_)
        if cyclic:
            code, outcome, res = _cyclic_stub(s, n, params_key, outs, slug_), SnapOutcome(s.instance_id, s.label or short(s.class_id), s.class_id, UNSUPPORTED, [],
                                                                                    ["pipeline graph has a cycle (goto links): not converted"]), set()
        else:
            code, outcome, res = build_op(pipe, s, n, outs, ins, params_key, acct, linked, slug_ + '__')
        if acct is not None and res and acct.yaml_doc:
            used_accounts[acct.key] = acct
        codes.append(code)
        outcomes.append(outcome)
        opname = f"s{n:02d}_{slug(s.label or short(s.class_id), 24)}"
        var = f"r{n:02d}"
        handles[s.instance_id] = (var, outs)
        graph.append(f"    {var} = {opname}({', '.join(call_args)})")
    sinks = [f"{handles[s.instance_id][0]}" + ("" if len(handles[s.instance_id][1]) == 1 else f".{handles[s.instance_id][1][0]}") for s in snaps if s.instance_id not in has_out]
    done_params = [f"t{i}" for i in range(len(sinks))]
    done = (f"@dg.op(name={slug_ + '_done'!r}, ins={{{', '.join(f'{p!r}: dg.In()' for p in done_params)}}})\n"
            f"def {slug_}_done({', '.join(['context'] + done_params)}):\n"
            f"    context.log.info('pipeline finished (converted and tested against documented behavior only; not verified equivalent to SnapLogic)')\n"
            f"    return {len(sinks)}\n")
    param_defaults = {p.key: p.default for p in pipe.parameters}
    desc = f"SnapLogic pipeline {pipe.name or slug_!r} converted by snaplogic-to-dagster. Converted and tested against documented behavior only."
    mod = textwrap.dedent(f'''\
        """Generated by snaplogic-to-dagster from {Path(pipe.source_path).name if pipe.source_path else 'a .slp export'}. Converted and tested against documented behavior only:
        no SnapLogic engine was available, so equivalence is NOT claimed. Ops marked TODO(SNAPLOGIC) carry an unverified assumption or fail loudly."""
        import copy
        import json

        import dagster as dg

        from ... import snaplogic_rt as sl

        PARAM_DEFAULTS = {json.dumps(param_defaults)!r}


        ''').replace("from ... import", "from .. import")
    mod += "\n\n".join(codes) + "\n\n" + done + "\n\n"
    mod += (f"@dg.graph_asset(name={slug_!r}, group_name='snaplogic', description={desc!r})\n"
            f"def {slug_}_asset():\n" + ("\n".join(graph) if graph else "    pass") + "\n" + f"    return {slug_}_done({', '.join(sinks)})\n\n\n")
    mod += ("@dg.definitions\ndef defs() -> dg.Definitions:\n"
            f"    return dg.Definitions(assets=[{slug_}_asset], resources={{{params_key!r}: sl.ParamsResource(values_json=PARAM_DEFAULTS)}})\n")
    res = PipelineResult(pipe.name or slug_, pipe.source_path, slug_, f"defs/{slug_}.py", outcomes,
                         [{"key": p.key, "default": p.default, "type": p.data_type, "required": p.required} for p in pipe.parameters],
                         list(used_accounts.values()), list(pipe.warnings), cyclic)
    return mod, res


def _cyclic_stub(s: Snap, n: int, params_key: str, outs: list[str], slug_: str) -> str:
    name = f"s{n:02d}_{slug(s.label or short(s.class_id), 24)}"
    return (f"@dg.op(name={slug_ + '__' + name!r}, required_resource_keys={{{params_key!r}}}, out={{{', '.join(f'{v!r}: dg.Out()' for v in outs)}}})\n"
            f"def {name}(context):\n    sl.caveat('pipeline graph has a cycle (goto links): not converted')\n"
            + "".join(f"    yield dg.Output([], output_name={v!r})\n" for v in outs))


# ---- project ----------------------------------------------------------------------------------------------------------------------------------
@dataclass
class ProjectResult:
    pkg: str
    pipelines: list[PipelineResult]
    accounts: dict[str, Account]
    skipped: list[dict]

    def coverage(self) -> dict:
        tot = {NATIVE: 0, TODO: 0, STUB: 0, UNSUPPORTED: 0}
        for p in self.pipelines:
            for k, v in p.counts().items():
                tot[k] += v
        n = sum(tot.values()) or 1
        return {"pipelines": len(self.pipelines), "skipped": len(self.skipped), "snaps": sum(tot.values()), **tot,
                "native_pct": round(100 * tot[NATIVE] / n, 1), "converted_pct": round(100 * (tot[NATIVE] + tot[TODO]) / n, 1)}


def convert_files(paths: list[Path], out_dir: Path, pkg: str = "snaplogic_project") -> ProjectResult:
    from . import cutover
    out_dir.mkdir(parents=True, exist_ok=True)
    root = out_dir / "src" / pkg
    (root / "defs").mkdir(parents=True, exist_ok=True)
    accounts: dict[str, Account] = {}
    results: list[PipelineResult] = []
    skipped: list[dict] = []
    seen: set[str] = set()
    for p in sorted(paths):
        try:
            pipe = load(p)
        except SlpError as e:
            skipped.append({"source": str(p), "reason": str(e)})
            continue
        if not pipe.snaps:
            skipped.append({"source": str(p), "reason": "pipeline has no snaps"})
            continue
        base = slug(Path(p).stem, 48)
        s, n = base, 2
        while s in seen:
            s, n = f"{base}_{n}", n + 1
        seen.add(s)
        src, res = convert_pipeline(pipe, s, accounts)
        (root / "defs" / f"{s}.py").write_text(src, encoding="utf-8")
        results.append(res)
    emitted = {a.key: a for r in results for a in r.accounts}
    for key, a in emitted.items():
        d = root / "defs" / f"res_{key}"
        d.mkdir(exist_ok=True)
        (d / "defs.yaml").write_text(a.yaml_doc or "", encoding="utf-8")
    for f in ("__init__.py", "defs/__init__.py"):
        (root / f).write_text("", encoding="utf-8")
    (root / "snaplogic_rt.py").write_text(RUNTIME_SOURCE, encoding="utf-8")
    (root / "definitions.py").write_text(textwrap.dedent('''\
        from pathlib import Path

        from dagster import definitions, load_from_defs_folder


        @definitions
        def defs():
            return load_from_defs_folder(path_within_project=Path(__file__).parent)
        '''), encoding="utf-8")
    deps = ['"dagster>=1.11"', '"dagster-community-components>=0.10.206"', '"requests"']
    kinds = {a.component for a in emitted.values()}
    if "MssqlResourceComponent" in kinds:
        deps += ['"sqlalchemy>=2"', '"pymssql"']
    if "RedshiftResourceComponent" in kinds:
        deps += ['"dagster-aws"', '"psycopg2-binary"']
    if "SnowflakeResourceComponent" in kinds:
        deps.append('"dagster-snowflake"')
    (out_dir / "pyproject.toml").write_text(textwrap.dedent(f'''\
        [project]
        name = "{pkg}"
        version = "0.1.0"
        requires-python = ">=3.10"
        dependencies = [{', '.join(deps)}, "boto3"]

        [dependency-groups]
        dev = ["dagster-webserver", "dagster-dg-cli"]

        [build-system]
        requires = ["hatchling"]
        build-backend = "hatchling.build"

        [tool.hatch.build.targets.wheel]
        packages = ["src/{pkg}"]

        [tool.dg]
        directory_type = "project"

        [tool.dg.project]
        root_module = "{pkg}"
        '''), encoding="utf-8")
    proj = ProjectResult(pkg, results, accounts, skipped)
    manifest = manifest_of(proj)
    (out_dir / "coverage.json").write_text(json.dumps(manifest, indent=1, default=str) + "\n", encoding="utf-8")
    cutover.write_all(proj, manifest, out_dir)
    return proj


def manifest_of(proj: ProjectResult) -> dict:
    return {"label": "converted and tested against documented behavior only; no SnapLogic engine was available, equivalence is not claimed",
            "total": proj.coverage(), "skipped": proj.skipped,
            "pipelines": {r.slug: {"name": r.name, "source": r.source, "module": r.module, "coverage": r.coverage(), "cyclic": r.cyclic,
                                   "snaps": [{"id": o.instance_id, "label": o.label, "class": short(o.class_id), "status": o.status, "notes": o.notes,
                                              "todos": o.todos, "component": o.component} for o in r.outcomes],
                                   "parameters": r.params, "warnings": r.warnings} for r in proj.pipelines}}
