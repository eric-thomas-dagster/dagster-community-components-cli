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

import hashlib
import json
import re
import textwrap
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, Callable

import yaml

from . import expr as xp
from .loader import SlpError, Task, load, load_task
from .lineage import RETRYABLE, SINK_COUNT_VAR, ProjectLineage, snap_io
from .model import Pipeline, Setting, Snap

NATIVE, TODO, STUB, UNSUPPORTED = "native", "native-with-todo", "stub", "unsupported"
RUNTIME_SOURCE = (resources.files("snaplogic_to_dagster") / "runtime.py").read_text(encoding="utf-8-sig")
PREFIX = "com-snaplogic-snaps-"

# settings that change how SnapLogic runs a snap, not what it computes; reported as ignored when they hold a non-default value
IGNORED = {"executable_during_suggest", "executeDuringPreview", "preventURLEncoding", "advancedProperties", "enableStaging",
           "retries", "retryInterval", "validate", "flushIntervalKb", "UserPermissionsKey", "cannedAcls", "supportTypeExts", "deriveSchemaLimit",
           "schema", "errorPolicy", "charset", "validateHeaders", "maxRetryProp",
           "retryIntervalProp", "sessionParamsProp", "enableIdentityInsert", "allowNonStandardJson"}
# settings that matter to some snaps (their handlers read them) and mean nothing to the others: a snap that refuses unknown settings accepts these
TOLERATED = IGNORED | {"execution_mode", "ignoreEmptyStream", "escapeChar", "preserveSurroundingSpaces", "writeEmptyFile", "newlineCharacter"}

KNOWN_STUB = {"flow-pipeexec", "flow-pipeloop", "transform-recordreplay", "elt-eltload", "elt-eltscd2"}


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


_ACCOUNT_FAMILY = {"oracle": "oraclethindatabaseaccount", "mysql": "mysqldatabaseaccount", "postgres": "postgresdatabaseaccount",
                   "databricks": "databricksdatabaseaccount", "jdbc": "jdbcdatabaseaccount", "sqlserver": "sqlserverdatabaseaccount",
                   "redshift": "redshiftdatabaseaccount", "snowflake": "snowflakedatabaseaccount", "email": "email-smtpaccount", "s3": "s3-awsaccount"}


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
                       _doc("SnowflakeResourceComponent", attrs), "a real call needs the dagster-snowflake package (listed in the project's pyproject.toml); the project loads without it (the registry component "
                       "imports it on first use since 0.10.232), so install it before a Snowflake snap runs; key-pair auth is also available on the component")
    if "salesforce" in cls:
        key, pre = f"sl_salesforce_{base}", f"SL_SALESFORCE_{base.upper()}"
        # consumer_secret_env_var is required by the registry component for auth_mode password (its build_defs raises without it)
        attrs = {"resource_key": key, "username": _tmpl(pre + "_USER"), "consumer_key_env_var": pre + "_CONSUMER_KEY", "consumer_secret_env_var": pre + "_CONSUMER_SECRET",
                 "password_env_var": pre + "_PASSWORD", "security_token_env_var": pre + "_SECURITY_TOKEN"}
        return Account(key, label or tail, cls, "SalesforceResourceComponent",
                       [pre + "_USER", pre + "_CONSUMER_KEY", pre + "_CONSUMER_SECRET", pre + "_PASSWORD", pre + "_SECURITY_TOKEN"],
                       _doc("SalesforceResourceComponent", attrs), "SnapLogic's account keeps no credentials in the export: set a Connected App's key and secret and the user's "
                       "password and security token (password grant, domain login; set domain: test for a sandbox). auth_mode jwt_bearer is also available on the component: choose per org")
    if re.search(r"sftp|ssh", cls):
        key, pre = f"sl_sftp_{base}", f"SL_SFTP_{base.upper()}"
        attrs = {"resource_key": key, "host": _tmpl(pre + "_HOST"), "username": _tmpl(pre + "_USER"), "password_env_var": pre + "_PASSWORD"}
        return Account(key, label or tail, cls, "SFTPResourceComponent", [pre + "_HOST", pre + "_USER", pre + "_PASSWORD"], _doc("SFTPResourceComponent", attrs),
                       "SnapLogic SFTP account class matched by name (no corpus sample); host, user and password are not in the export: set them. A key-based account needs "
                       "private_key_env_var instead of password_env_var. Unknown host keys are rejected (the component's default): add the host to known_hosts. A real call needs paramiko")
    if re.search(r"(^|-)s3|awsaccount|aws-s3", cls) and "bedrock" not in cls:
        key, pre = f"sl_s3_{base}", f"SL_S3_{base.upper()}"
        attrs = {"resource_key": key, "aws_access_key_id_env_var": pre + "_ACCESS_KEY_ID", "aws_secret_access_key_env_var": pre + "_SECRET_ACCESS_KEY"}
        return Account(key, label or tail, cls, "S3ResourceComponent", [pre + "_ACCESS_KEY_ID", pre + "_SECRET_ACCESS_KEY"], _doc("S3ResourceComponent", attrs),
                       "SnapLogic AWS/S3 account class matched by name (no corpus sample); keys are not in the export: set them (or switch to role_arn / profile_name on the component). "
                       "The component needs dagster-aws (and boto3) to load")
    if "oracle" in cls:
        key, pre = f"sl_oracle_{base}", f"SL_ORACLE_{base.upper()}"
        attrs = {"resource_key": key, "host": _tmpl(pre + "_HOST"), "service_name": _tmpl(pre + "_SERVICE"), "username": _tmpl(pre + "_USER"),
                 "password_env_var": pre + "_PASSWORD"}
        return Account(key, label or tail, cls, "OracleResourceComponent", [pre + "_HOST", pre + "_SERVICE", pre + "_USER", pre + "_PASSWORD"],
                       _doc("OracleResourceComponent", attrs), "host, service name and user are not in the export: set them (port 1521 is the default; use sid "
                       "instead of service_name for a SID); a real call needs sqlalchemy and oracledb")
    if "databricks" in cls:
        key, pre = f"sl_databricks_{base}", f"SL_DATABRICKS_{base.upper()}"
        attrs = {"resource_key": key, "server_hostname": _tmpl(pre + "_HOST"), "http_path": _tmpl(pre + "_HTTP_PATH"), "access_token_env_var": pre + "_TOKEN"}
        return Account(key, label or tail, cls, "DatabricksSqlResourceComponent", [pre + "_HOST", pre + "_HTTP_PATH", pre + "_TOKEN"],
                       _doc("DatabricksSqlResourceComponent", attrs), "workspace host, SQL warehouse HTTP path and a token are not in the export: set them; a real call "
                       "needs databricks-sql-connector")
    if "postgres" in cls:
        key, pre = f"sl_postgres_{base}", f"SL_POSTGRES_{base.upper()}"
        attrs = {"resource_key": key, "host": _tmpl(pre + "_HOST"), "database": _tmpl(pre + "_DATABASE"), "username": _tmpl(pre + "_USER"),
                 "password_env_var": pre + "_PASSWORD"}
        return Account(key, label or tail, cls, "PostgresResourceComponent", [pre + "_HOST", pre + "_DATABASE", pre + "_USER", pre + "_PASSWORD"],
                       _doc("PostgresResourceComponent", attrs), "host, database and user are not in the export: set them; a real call needs psycopg2")
    if "jdbc" in cls or "mysql" in cls:
        key, pre = f"sl_sql_{base}", f"SL_SQL_{base.upper()}"
        attrs = {"resource_key": key, "connection_url_env_var": pre + "_URL", "no_parameters": True}
        return Account(key, label or tail, cls, "SQLUrlResourceComponent", [pre + "_URL"], _doc("SQLUrlResourceComponent", attrs),
                       "SnapLogic " + ("MySQL" if "mysql" in cls else "JDBC (generic)") + " account: set the variable to a SQLAlchemy URL (not the JDBC URL), e.g. "
                       + ("mysql+pymysql://user:pass@host:3306/db" if "mysql" in cls else "teradatasql://user:pass@host or db2+ibm_db://user:pass@host:50000/db")
                       + "; the driver package for that dialect must be installed")
    if "smtp" in cls:
        key, pre = f"sl_smtp_{base}", f"SL_SMTP_{base.upper()}"
        attrs = {"resource_key": key, "host": _tmpl(pre + "_HOST"), "username": _tmpl(pre + "_USER"), "password_env_var": pre + "_PASSWORD"}
        return Account(key, label or tail, cls, "SMTPResourceComponent", [pre + "_HOST", pre + "_USER", pre + "_PASSWORD"], _doc("SMTPResourceComponent", attrs),
                       "SnapLogic SMTP account: host, user and password are not in the export: set them (port 587 with STARTTLS is the component's default; "
                       "set port / use_tls for another server). Drop username and password_env_var for a relay that needs no login")
    if "slack" in cls:
        return Account(f"sl_slack_{base}", label or tail, cls, "SlackResourceComponent", [], None, "not emitted: no converted snap uses it")
    if "mongo" in cls:
        return Account(f"sl_mongo_{base}", label or tail, cls, "MongoDBResourceComponent", [], None, "not emitted: no converted snap uses it (requires pymongo)")
    if "openai" in cls:
        comp = "AzureOpenAIResourceComponent" if "azure" in cls else "OpenAIResourceComponent"
        return Account(f"sl_llm_{base}", label or tail, cls, comp, [], None, "not emitted: no converted snap uses it")
    return Account(f"sl_acct_{base}", label or tail, cls, None, [], None, "no registry resource identified: write a small shim or keep the dependent snap a loud stub")


def anonymous_http() -> Account:
    """An HTTP resource with no auth, for HTTP snaps that have no HTTP account (a public API). Using the registry resource keeps one call path for every HTTP snap."""
    return Account("sl_http_anonymous", "(no account)", "-", "HTTPResourceComponent", [], _doc("HTTPResourceComponent", {"resource_key": "sl_http_anonymous"}),
                   "HTTP snaps without an account: no auth, the snap's uri is used as given")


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
    returned: bool = False            # True when the output goes somewhere: a link, or back to a parent pipeline through an open view
    pip: set = field(default_factory=set)        # pip requirements the generated code for this snap needs beyond dagster and the registry package
    export_names: set = field(default_factory=set)   # pipeline names and file stems in this export (Pipeline Execute: is the child here?)
    bridge: dict | None = None        # Pipeline Execute: the SnapLogicProjectComponent task this snap is bridged to
    pipe_slug: str = ""
    stub: bool = False                # the handler's op fails unconditionally (a precondition is missing): reported as stub, not native-with-todo
    validator: bool = False           # Data Validator: the op records how many documents it rejected (INVALID), for the pipeline's documents_valid check
    children: dict = field(default_factory=dict)  # Pipeline Execute: pipelines of this export a parent can run in-process (ProjectLineage.children)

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
        errs = [] if self.validator else [v for v in view_exprs if v.startswith("error")]
        if errs:
            view_exprs = {v: "[]" if v in errs else x for v, x in view_exprs.items()}
            self.todos.append("the linked error view gets no documents: a document SnapLogic would send there fails this op instead")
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


_PATH_PART = re.compile(r"""\[\s*(?:'([^']+)'|"([^"]+)")\s*\]|(?:^|\.)([^.\[\]*(){}\s]+)""")


def _path_of(target: str) -> list[str] | None:
    """The plain path a setting names ($a.b, $.a.b, a.b, $['a b'], $['a'].b), or None: '$' itself, wildcards, list indexes and calls are not plain."""
    t = target.strip()
    t = t[1:] if t.startswith("$") else t
    out, i = [], 0
    while i < len(t):
        m = _PATH_PART.match(t, i)
        if not m:
            return None
        out.append(m.group(1) or m.group(2) or m.group(3))
        i = m.end()
    return out or None


def _view_labels(c: "Ctx", views) -> dict[str, str]:
    """{view id: the view's label}; a view without a label of its own is called by its id."""
    labels = dict(c.snap.view_labels)
    return {v: labels.get(v) or v for v in views}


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
    root = str(((spec.get("mappingRoot") or {}).get("value")) or "$").strip()
    rows = ((spec.get("mappingTable") or {}).get("value")) or []
    c.w(f"ns = {ns}")
    if c.need_input():
        c.w(f"X = sl.docs({c.inp()})")
    else:
        c.w("X = [{}]")
        c.todo("Mapper with no input view: run once on an empty document (SnapLogic's behavior for a Mapper without input was not verified)")
    root_path = _path_of(root[:-3]) if root.endswith("[*]") else None
    if root != "$" and root_path is None:
        c.todo(f"Mapper mappingRoot {root!r} is not '$' or $path[*]: not converted")
        c.w(f"sl.caveat({('mappingRoot ' + root)!r} + ' not converted')")
    if root_path:
        # the rows run against, and write to, each element of the list
        c.w("def one(doc):")
    else:
        c.w("OUT = []")
        c.w("for doc in X:")
    c.w("    out = copy.deepcopy(doc) if " + str(pass_through) + " else {}")
    for row in rows:
        tp, e = row.get("targetPath") or {}, row.get("expression") or {}
        target, val, is_expr = tp.get("value"), e.get("value"), bool(e.get("expression"))
        blank_target = target is None or (isinstance(target, str) and not target.strip())
        if (is_expr or blank_target) and val in (None, ""):
            continue                    # a row that names nothing
        if blank_target:
            gone = _path_of(val) if is_expr and isinstance(val, str) and val.strip().startswith("$") else None
            if gone is None:
                c.todo(f"Mapper row {val!r} has no target and does not name a plain field to remove: not converted")
                c.w(f"    sl.caveat({('mapper row without a target: ' + str(val))!r} + ' not converted')")
            elif pass_through:
                c.w(f"    sl.del_path(out, {gone!r})")
            else:
                c.notes.append(f"Mapper row {val!r} has no target (it removes that field), which changes nothing without pass-through")
            continue
        ts = str(target).strip()
        computed = bool(tp.get("expression")) and not re.fullmatch(r"""\$[\w.\[\]'"]*""", ts)
        spread = ts.endswith(".*")
        path = None if computed or not isinstance(target, str) else [] if ts in ("$", "$.*") else _path_of(ts[:-2] if spread else ts)
        if path is None:
            c.todo(f"Mapper row with target {target!r} not converted (path form)")
            c.w(f"    sl.caveat({('mapper target ' + str(target)) !r} + ' not converted')")
            continue
        if tp.get("expression"):
            c.todo(f"Mapper target {target!r} is marked as an expression; read as that path")
        if spread:
            c.todo(f"Mapper target {target!r}: every field of the value is written under {ts[:-2]!r}, over fields of the same name (assumed)")
        elif not path:
            c.todo("Mapper target '$': the value becomes the whole document, over what earlier rows set; later rows add to it (assumed)")
        if is_expr:
            tr_ = xp.translate(val) if isinstance(val, str) else None
            if tr_ is not None and not tr_.ok:
                c.todo(f"expression not translated ({tr_.reason}): {val}")
            py = tr_.py if tr_ is not None else repr(val)
        else:
            py = repr(val)
            if isinstance(val, str) and re.fullmatch(r"-?\d+(\.\d+)?|true|false", val):
                c.todo(f"Mapper constant {val!r} -> {'.'.join(path)} kept as a string; SnapLogic's typing of a non-expression constant was not verified")
        c.w(f"    sl.{'merge_path' if spread else 'set_path'}(out, {path!r}, {py})")
    if root_path:
        c.w("    return out")
        c.w(f"OUT = [sl.map_root(d, {root_path!r}, {pass_through}, one, ns) for d in X]")
        c.todo(f"Mapper mapping root {root!r}: the rows run on each element of that list" + ("" if pass_through else "; without pass-through the output holds only the list"))
    else:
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
    """A route writes to the output view whose LABEL is its outputViewName (view ids are output0, output1, output101 ...: not the route's number)."""
    st = c.s("routes")
    routes = [r for r in st.value if isinstance(r, dict)] if st is not None and isinstance(st.value, list) else []
    first = c.val("firstMatch", False)
    c.w(f"ns = {bool(c.val('nullSafeAccess', False))}")
    exprs = [r.get("expression") or {} for r in routes]

    def refuse(why: str) -> None:
        c.stub = True
        c.todo(f"Router: {why}: not converted")
        c.w(f"sl.caveat({('Router: ' + why + ': not converted')!r})")
        c.produce({v: "[]" for v in c.outs})

    if not isinstance(first, bool):
        return refuse("First match is an expression")
    if not any(str(e.get("value") if e.get("value") is not None else "").strip() for e in exprs):
        return refuse("no route has an expression (SnapLogic then spreads the documents evenly over the output views)")
    views = list(dict.fromkeys([*c.snap.output_views, *c.outs]))
    by_label = {**{v: v for v in views}, **{lab: v for v, lab in _view_labels(c, views).items()}}
    names = list(dict.fromkeys(str((r.get("outputViewName") or {}).get("value") or "") or f"#{i}" for i, r in enumerate(routes)))
    view_of = {n: by_label[n] for n in names if n in by_label}
    lost, free = [n for n in names if n not in view_of], [v for v in views if v not in view_of.values() and not v.startswith("error")]
    if lost:
        if len(lost) != len(free):
            return refuse(f"route outputs {lost} name no output view of the snap (labels: {sorted(by_label)})")
        view_of.update(zip(lost, free))
        c.todo(f"Router: route outputs {lost} match no output view label; matched to the views {free} in table order: check it")
    c.w(f"X = sl.docs({c.inp()})")
    c.w(f"OUTS_ = {{v: [] for v in {views!r}}}")
    c.w("for doc in X:")
    c.w("    hit = False")
    for i, (r, e) in enumerate(zip(routes, exprs)):
        name = str((r.get("outputViewName") or {}).get("value") or "") or f"#{i}"
        py = c.py(Setting(e.get("value"), bool(e.get("expression", True))), "False")          # an empty expression is false
        c.w(f"    if {'not hit and ' if first else ''}sl.b({py}):" + ("" if name.startswith("#") else f"  # {re.sub(r'[^ -~]', '?', name)}"))
        c.w(f"        OUTS_[{view_of[name]!r}].append(copy.deepcopy(doc)); hit = True")
    c.w("    if not hit:")
    c.w("        sl.caveat('Router: a document matched no route (SnapLogic\\'s handling of unmatched documents was not verified)')")
    c.todo("Router: " + ("the first matching route gets the document" if first else "every matching route gets its own copy of the document (First match is off)")
           + "; a document no route matches fails the op instead of being dropped")
    c.w("OUTS = {k: OUTS_.get(k, []) for k in " + repr(c.outs) + "}")


_CONSTRAINTS = ("Required", "Type", "Pattern", "Minimum", "Maximum", "MinLength", "MaxLength")
_DV_TYPES = ("string", "boolean", "array", "object", "number", "integer", "null", "any")


@handler("flow-datavalidator")
def _validator(c: Ctx):
    """Data Validator. Keys confirmed from a public export (SnapLogic/PetStore PostPetPipeline.slp): constraintMappings rows of sourcePath, constraint,
    constraintValue. Invalid documents go to the error view when it is linked; the op records how many it rejected, for the pipeline's documents_valid check."""
    rows = c.val("constraintMappings", []) or []
    c.consumed.update({"constraintMappings", "validateJsonPath", "standardizeErrorOutput"})
    rules = []
    for r in rows if isinstance(rows, list) else []:
        sp, con, val = ((r.get(k) or {}).get("value") for k in ("sourcePath", "constraint", "constraintValue"))
        path = _path_of(sp) if isinstance(sp, str) else None
        if path is None or con not in _CONSTRAINTS or (con == "Type" and str(val).strip().lower() not in _DV_TYPES):
            c.todo(f"Data Validator constraint {con!r} {val!r} on {sp!r} is not converted (only {', '.join(_CONSTRAINTS)}, on a plain path)")
            c.w(f"sl.caveat({('Data Validator constraint ' + str(con) + ' on ' + str(sp) + ' is not converted')!r})")
            continue
        rules.append((path, con, val))
    c.validator = True
    c.w(f"VALID, INVALID = sl.validate(sl.docs({c.inp()}), {rules!r})")
    err = c.snap.error_behavior
    if err in (None, "fail"):
        c.w("if INVALID:")
        c.w("    raise RuntimeError(f'Data Validator: {len(INVALID)} invalid document(s); first: {INVALID[0][\"reason\"]}')")
        c.notes.append("error behavior 'fail': the first run with an invalid document fails the op, as SnapLogic stops the pipeline")
    else:
        c.notes.append(f"error behavior {err!r}: invalid documents are " + ("sent to the error view" if "error0" in c.outs else "discarded")
                       + " and counted; the pipeline's documents_valid check (blocking) fails when any were rejected")
    if "error0" in c.outs:
        c.todo("Data Validator error view document is {error, reason, original}; SnapLogic's error document fields were not compared")
    c.produce({v: "INVALID" if v.startswith("error") else "VALID" for v in c.outs})


# ---- keys of the snaps below confirmed from public exports (docs/DESIGN.md lists them) -------------------------------------------------------
def _plain_path(c: Ctx, raw: Any, what: str) -> list[str] | None:
    path = _path_of(raw) if isinstance(raw, str) else None
    if path is None:
        c.stub = True
        c.todo(f"{what} path {raw!r} is not a plain path: not converted")
        c.w(f"sl.caveat({(what + ' path ' + str(raw) + ' is not converted')!r})")
    return path


def _list_path(raw: Any) -> Any:
    """JSON Splitter's path as a plain path: $.a.b[*], $a.b[*] and jsonPath($, "a.b[*]") all name the list at a.b."""
    if not isinstance(raw, str):
        return raw
    t = raw.strip()
    m = re.fullmatch(r"""jsonPath\(\s*\$\s*,\s*(['"])(.*)\1\s*\)""", t)
    if m:
        t = "$" + m.group(2).strip().lstrip("$")
    return t[:-3] if t.endswith("[*]") else t


@handler("transform-jsonsplitter")
def _splitter(c: Ctx):
    c.consumed.update({"path", "includePaths", "includeParents", "excludeList", "showNullValues", "nullSafeAccess"})
    raw = _list_path(c.val("path"))
    outer = None
    if isinstance(raw, str) and raw.count("[*]") == 1 and not raw.endswith("[*]"):
        o, i = raw.split("[*]", 1)
        if _path_of(o) is not None and _path_of("$" + i.lstrip(".")) is not None:
            outer, raw = _path_of(o), "$" + i.lstrip(".")
    path = _plain_path(c, raw, "JSON Splitter")
    if path is None:
        c.produce({v: "[]" for v in c.outs})
        return
    inc = []
    for r in c.val("includePaths", []) or []:
        p = _path_of(str((r.get("includePath") or {}).get("value") or ""))
        if p is None:
            c.stub = True
            c.todo(f"JSON Splitter include path {r!r} is not a plain path: not converted")
            c.w("sl.caveat('JSON Splitter include path is not converted')")
            continue
        inc.append((p[-1], p))
    parents = bool(c.val("includeParents", False))
    if parents:
        c.todo("JSON Splitter: Include scalar parents copies the scalar fields (not objects or lists) of every object on the path from the document root "
               "to the list into each output document, with the element's own fields winning on a name clash; SnapLogic documents only the root case (the "
               "list at the top level), so the nested-ancestor and clash behaviour are assumptions")
    extra = (", show_null=True" if c.val("showNullValues", False) is True else "") + (", exclude=True" if c.val("excludeList", False) is True else "")
    if outer is not None:
        c.w(f"OUT = sl.split_nested(sl.docs({c.inp()}), {outer!r}, {path!r}, {inc!r}, {bool(c.val('nullSafeAccess', False))}, {parents}{extra})")
        c.todo("JSON Splitter: a path with [*] in the middle splits every inner list of each outer element, as in SnapLogic's documented nested example "
               "($orders[*].orderlines); an inner object (not a list) becomes one document, and an inner scalar fails the op: both undocumented")
    else:
        c.w(f"OUT = sl.split(sl.docs({c.inp()}), {path!r}, {inc!r}, {bool(c.val('nullSafeAccess', False))}" + (", parents=True" if parents else "") + extra + ")")
    c.todo("JSON Splitter: each list element becomes a document (a text or number as {'splitValue': x}, as in SnapLogic's output); include paths are copied in "
           "under their last path segment, over a field of that name, a null one only with Show null values; a missing list is skipped only with null-safe access")
    _all_views(c, "OUT")


@handler("grouper", "transform-grouper")
def _group_by_n(c: Ctx):
    c.consumed.update({"group_size", "target_field", "groupSize", "targetField"})
    n = _int(c.val("group_size", c.val("groupSize", 10)))
    target = _path_of(str(c.val("target_field", c.val("targetField", "group")) or "group"))
    if n is None or n < 0 or not target:
        c.stub = True
        c.todo("Group By N: group size or target field is an expression or invalid: not converted")
        c.w("sl.caveat('Group By N with an expression setting is not converted')")
        c.produce({v: "[]" for v in c.outs})
        return
    c.w(f"OUT = sl.group_n(sl.docs({c.inp()}), {n}, {target!r})")
    c.todo("Group By N: consecutive documents in groups of the group size (0: all in one), each group an array at the target field; the last partial group is "
           "emitted (documented); memory-sensitivity and flush-timeout options are not applied")
    _all_views(c, "OUT")


@handler("flow-pipeloop")
def _pipeloop(c: Ctx):
    st = c.s("pipeline")
    c.consumed.update({"params", "loopOptions", "executionOptions"})
    child = st.value.strip().rstrip("/").rsplit("/", 1)[-1] if st is not None and not st.expression and isinstance(st.value, str) and st.value.strip() else None
    info = (c.children.get(child) or c.children.get(slug(child, 48))) if child else None
    why = None if child else "the child pipeline is chosen by an expression at run time (or not set)"
    if child and (not info or info.get("why")):
        why = (info or {}).get("why") or f"child {child!r} is not in this export"
    elif info and info["slug"] == c.pipe_slug:
        why = "it loops over itself"
    elif info and not info.get("takes_input"):
        why = f"child {child!r} has no open input view to feed"
    if why:
        c.stub = True
        c.todo(f"Pipeline Loop: {why}: not converted")
        c.w(f"sl.caveat({('Pipeline Loop is not converted: ' + why)!r})")
        c.produce({v: "[]" for v in c.outs})
        return
    lo = c.val("loopOptions", {}) or {}
    limit = _int((lo.get("iterationLimit") or {}).get("value", 10))
    stop = lo.get("stopCondition") or {}
    if limit is None or (lo.get("iterationLimit") or {}).get("expression"):
        c.stub = True
        c.todo("Pipeline Loop: the iteration limit is an expression: not converted")
        c.w("sl.caveat('Pipeline Loop with an expression iteration limit is not converted')")
        c.produce({v: "[]" for v in c.outs})
        return
    stop_py = c.py(Setting(stop.get("value"), bool(stop.get("expression"))), "False")
    params = [r for r in (c.val("params", []) or []) if isinstance(r, dict) and ((r.get("paramName") or {}).get("value"))]
    cells = []
    for r in params:
        v = r.get("paramValue") or {}
        cells.append(f"{str(r['paramName']['value'])!r}: {c.py(Setting(v.get('value'), bool(v.get('expression'))), 'None')}")
    debug = bool((lo.get("debugIterationOutput") or {}).get("value"))
    pkg = "__name__.split('.defs.')[0]"
    c.w("ns = False")
    c.w("OUT = []")
    c.w(f"for doc in sl.docs({c.inp()}):")
    c.w("    trace = []")
    c.w(f"    for it in range({limit}):")
    c.w(f"        got = sl.run_child({pkg}, {info['slug']!r}, {{{', '.join(cells)}}}, {info['outputs']!r}, {info['known']!r}, {info['typed']!r}, [doc])")
    c.w("        if not got:")
    c.w("            raise RuntimeError('Pipeline Loop: the child pipeline produced no output document')")
    c.w("        doc = got[0]")
    c.w(f"        done = bool({stop_py})")
    if debug:
        c.w("        trace.append({'iteration': it, 'child_pipeline_output': doc, 'stop_condition_evaluation': done})")
    c.w("        if done:")
    c.w("            break")
    c.w("    OUT.append({**doc, '_iteration_documents': trace})" if debug else "    OUT.append(doc)")
    c.todo(f"Pipeline Loop: child {child!r} runs in-process up to {limit} times per input document; each run's first output document feeds the next run and the "
           "stop condition is checked on it (documented; further output documents are dropped, as documented); only the last iteration's document is emitted "
           "(the docs do not say whether every iteration is), also when the limit is reached" + ("; debug iteration output adds _iteration_documents" if debug else "")
           + "; executeOn / Snaplex options are not applied")
    _all_views(c, "OUT")


@handler("flow-head")
def _head(c: Ctx):
    n, off = _int(c.val("numberOfDocs", 1)), _int(c.val("offset", 0) or 0)
    if n is None or off is None:
        c.stub = True
        c.todo("Head: number of documents or offset is an expression: not converted")
        c.w("sl.caveat('Head with an expression count is not converted')")
        c.produce({v: "[]" for v in c.outs})
        return
    c.w(f"OUT = sl.head(sl.docs({c.inp()}), {n}, {off})")
    _all_views(c, "OUT")


@handler("transform-groupbyn")
def _groupbyn(c: Ctx):
    c.consumed.update({"groupSize", "minGroupSize", "targetField", "flushTimeoutSecs", "memorySensitivity"})
    size, mn = _int(c.val("groupSize", 0) or 0), _int(c.val("minGroupSize", 1) or 1)
    if size is None or mn is None:
        c.stub = True
        c.todo("Group By N: group size is an expression: not converted")
        c.w("sl.caveat('Group By N with an expression size is not converted')")
        c.produce({v: "[]" for v in c.outs})
        return
    c.w(f"OUT = sl.group_by_n(sl.docs({c.inp()}), {size}, {mn}, {str(c.val('targetField', 'group') or 'group')!r})")
    c.todo("Group By N: groups of groupSize documents under targetField (0 = one group of every document); a last group smaller than minGroupSize is not output "
           "(documented); flushTimeoutSecs has no meaning in a batch run")
    _all_views(c, "OUT")


@handler("flow-gate")
def _gate(c: Ctx):
    mode = c.val("outputDocContent", "All input documents") or "All input documents"
    c.consumed.update({"outputDocContent", "ignoreEmptyStream"})
    if mode != "All input documents":
        c.stub = True
        c.todo(f"Gate output {mode!r} is not converted (its document shape is not confirmed)")
        c.w(f"sl.caveat({('Gate output ' + str(mode) + ' is not converted')!r})")
        c.produce({v: "[]" for v in c.outs})
        return
    c.w(f"OUT = sl.gate({{{', '.join(f'{lab!r}: sl.docs(sl.cat(INS[{v!r}]))' for v, lab in _view_labels(c, c.ins).items())}}}, {bool(c.val('ignoreEmptyStream', False))})")
    c.todo("Gate: one document keyed by input view label, each holding that view's documents, after every input is complete (the op runs once all upstream "
           "ops finish); the document's shape was not compared with SnapLogic's")
    _all_views(c, "OUT")


@handler("transform-documenttobinary")
def _doc2bin(c: Ctx):
    codec = str(c.val("codec", "ENCODE_BASE64") or "ENCODE_BASE64").upper()          # the documented default
    c.consumed.update({"codec", "binaryHeaderProps"})
    if codec not in ("DOCUMENT", "NONE", "ENCODE_BASE64", "DECODE_BASE64"):
        c.stub = True
        c.todo(f"Document to Binary codec {codec!r} is not converted")
        c.w(f"sl.caveat({('Document to Binary codec ' + codec + ' is not converted')!r})")
        c.produce({v: "[]" for v in c.outs})
        return
    hdrs = []
    for r in c.val("binaryHeaderProps", []) or []:
        e, t = r.get("expression") or {}, str((r.get("targetPath") or {}).get("value") or "")
        if t:
            hdrs.append(f"({t.lstrip('$')!r}, {c.py(Setting(e.get('value'), bool(e.get('expression'))), 'None')})")
    c.w("ns = False")
    c.w("OUT = []")
    c.w(f"for doc in sl.docs({c.inp()}):")
    c.w(f"    OUT.extend(sl.doc_to_binary([doc], {codec!r}, [{', '.join(hdrs)}]))")
    c.todo("Document to Binary: DOCUMENT writes the document as JSON (SnapLogic's own encoding was not compared); header properties are kept on the binary "
           "stream (only an HTTP response uses them)") if codec == "DOCUMENT" or hdrs else None
    _all_views(c, "OUT")


def _right_views(c: Ctx, names: list[str]) -> list[str] | None:
    """Multi Join names a right input by its view label (input1, target, input2 ...); map each to the op's input view id."""
    labels = {lab: vid for vid, lab in _view_labels(c, c.ins).items()}
    out = []
    for n in names:
        vid = labels.get(n) or (n if n in c.ins else None)
        if vid not in c.ins:
            return None
        out.append(vid)
    return out


@handler("transform-multijoin")
def _multijoin(c: Ctx):
    jt = str(c.val("joinType", "Inner") or "Inner")
    c.consumed.update({"joinType", "joinPaths", "noMatchData", "nullGreater", "nullSafeAccess", "sortedStreams", "availableMemoryThreshold", "minimumFreeDiskSpace",
                       "minimumMemory", "outOfResourceTimeout"})
    left = "input0" if "input0" in c.ins else (sorted(c.ins)[0] if c.ins else None)
    others = sorted((v for v in c.ins if v != left), key=lambda v: c.snap.input_views.index(v) if v in c.snap.input_views else len(c.snap.input_views))
    if c.val("noMatchData", False):
        c.stub = True
        c.todo("Multi Join 'no match data' is not converted")
        c.w("sl.caveat('Multi Join no-match data is not converted')")
    rights = []
    if jt.lower() == "merge":
        rights = [(v, []) for v in others]
    else:
        by_view: dict[str, list] = {}
        rows = c.val("joinPaths", []) or []
        for r in rows:
            raw = [str((r.get(k) or {}).get("value") or "").strip() for k in ("leftPath", "rightPath")]
            view = str((r.get("rightInputView") or {}).get("value") or "")
            if raw[0].startswith("=") and raw[0] == raw[1]:
                by_view.setdefault(view, [])                # the same constant on both sides (=1 and =1): every pair matches, a cross join
                continue
            lp, rp = (None if x.startswith("=") else _path_of(x) for x in raw)
            if lp is None or rp is None:
                c.stub = True
                c.todo(f"Multi Join join path {r!r} is not a pair of plain paths: not converted")
                c.w("sl.caveat('Multi Join join path is not converted')")
                continue
            by_view.setdefault(view, []).append((lp, rp))
        names = list(by_view)
        vids = _right_views(c, names)
        if vids is None and len(names) == len(others):
            vids = others                       # labels not in the export's views: in table order, as the views are
            c.todo(f"Multi Join right inputs {names} matched to input views {others} in order (their labels are not in the export)")
        if vids is None or not names:
            c.stub = True
            c.todo("Multi Join: the right input views of the join paths could not be matched to the snap's inputs")
            c.w("sl.caveat('Multi Join join paths do not name the snap inputs')")
            c.produce({v: "[]" for v in c.outs})
            return
        rights = [(vid, by_view[n]) for n, vid in zip(names, vids)]
    label = _view_labels(c, others)
    c.w(f"OUT = sl.multi_join(sl.docs(sl.cat(INS[{left!r}])), [{', '.join(f'({label[v]!r}, sl.docs(sl.cat(INS[{v!r}])), {p!r})' for v, p in rights)}], {jt!r})")
    c.todo("Multi Join: an unsorted hash join (key values compared as JSON); a merged document is the left fields then the right fields, in left-input order; a right "
           "field whose name the left has is renamed <input view label>_<name> (documented), the join keys too; Merge joins by position. SnapLogic's own output order "
           "may differ (it sorts unsorted inputs by the key)")
    streams = str(c.val("sortedStreams", "") or "")
    if streams.lower() in ("ascending", "descending"):
        c.todo(f"Multi Join: sortedStreams is {streams}: SnapLogic gives wrong matches when an input is not sorted that way; this join does not need sorted inputs, so "
               "results can differ from today's")
    _all_views(c, "OUT")


@handler("transform-structuraltransform")
def _structural(c: Ctx):
    c.consumed.update({"mappingTable", "passThrough", "nullSafeAccess"})
    pt = str(c.val("passThrough", "None - new map") or "")
    rows = []
    for r in c.val("mappingTable", []) or []:
        op = str((r.get("operation") or {}).get("value") or "").lower()
        to = str((r.get("targetPath") or {}).get("value") or "")
        src, dst = _path_of(str((r.get("sourcePath") or {}).get("value") or "")), [] if to.strip() == "$" else _path_of(to)     # $: the whole document
        if op not in ("move", "copy") or src is None or dst is None:
            c.stub = True
            c.todo(f"Structural Transform row {op!r} {r!r} is not converted (only move and copy between plain paths)")
            c.w("sl.caveat('Structural Transform operation is not converted')")
            continue
        rows.append((op, src, dst))
    keep = not pt.lower().startswith("none")
    c.w(f"OUT = sl.structural(sl.docs({c.inp()}), {rows!r}, {keep})")
    c.todo("Structural Transform: move/copy of plain paths; '" + pt + "' read as " + ("pass-through (the input document kept, a move removes its source)" if keep
           else "a new document holding only what the rows put there") + "; not compared with SnapLogic's output")
    _all_views(c, "OUT")


@handler("transform-conditional")
def _conditional(c: Ctx):
    c.consumed.update({"conditionalTable", "defaultValueTable", "evaluateAll", "nullSafeAccess"})
    every = bool(c.val("evaluateAll", False))
    c.w(f"ns = {bool(c.val('nullSafeAccess', False))}")
    c.w(f"X = sl.docs({c.inp()})")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w("    out, hit = copy.deepcopy(doc), False")
    for r in c.val("conditionalTable", []) or []:
        cond, ret = r.get("conditionalExpression") or {}, r.get("returnValue") or {}
        path = _plain_path(c, (r.get("targetPath") or {}).get("value"), "Conditional target")
        if path is None:
            continue
        cp = c.py(Setting(cond.get("value"), bool(cond.get("expression", True))), "False")
        rp = c.py(Setting(ret.get("value"), bool(ret.get("expression"))), "None")
        c.w(f"    if {'' if every else 'not hit and '}sl.b({cp}):")
        c.w(f"        sl.set_path(out, {path!r}, {rp}); hit = True")
    dv = c.val("defaultValueTable", None)
    for d in (dv if isinstance(dv, list) else [dv] if isinstance(dv, dict) else []):
        e = d.get("defaultValue") or {}
        raw = (d.get("defaultValuePath") or {}).get("value")
        path = _plain_path(c, raw, "Conditional default value") if raw not in (None, "") and e.get("value") not in (None, "") else None
        if path:
            c.w("    if not hit:")
            c.w(f"        sl.set_path(out, {path!r}, {c.py(Setting(e.get('value'), bool(e.get('expression'))), 'None')})")
    c.w("    OUT.append(out)")
    c.todo("Conditional: the input document is kept and each row's return value is written to its target when its condition is true (" +
           ("every true row" if every else "only the first true row, for all targets") + "); the default is written when no row is true (documented)")
    _all_views(c, "OUT")


@handler("transform-excelparser")
def _excelparse(c: Ctx):
    c.consumed.update({"sheetIndexOrNameProp", "sheetNameProp", "containsHeaderProp", "headerRowProp", "startRowProp", "endRowProp", "cellFormatting",
                       "EvaluateFormulasProp", "columnNamesProp", "customLocale", "lastBlankHeaders", "nullEmptyColumns", "roundDateToSeconds"})
    if c.val("columnNamesProp", []):
        c.stub = True
        c.todo("Excel Parser column names (columnNamesProp) are not converted")
        c.w("sl.caveat('Excel Parser column names are not converted')")
    sheet = c.val("sheetNameProp") or c.val("sheetIndexOrNameProp", "0")
    c.pip.add("openpyxl")
    c.w(f"OUT = sl.excel_parse(sl.blobs({c.inp()}), {sheet!r}, {bool(c.val('containsHeaderProp', True))}, {_int(c.val('headerRowProp', 1)) or 1}, "
        f"{c.val('startRowProp')!r}, {c.val('endRowProp')!r})")
    c.todo("Excel Parser through openpyxl: cell values keep their types (dates as ISO strings) whatever cellFormatting says ('Formatted' display strings are not "
           "reproduced); formulas give their cached value; empty rows are skipped")
    _all_views(c, "OUT")


@handler("transform-excelformatter")
def _excelfmt(c: Ctx):
    c.consumed.update({"sheetNameProp", "writeHeaderProp", "convertNumericString", "ignoreEmptyStream", "includeAllColumns", "translateDateTimeTypes", "convertFormulas"})
    if c.val("convertFormulas", False):
        c.stub = True
        c.todo("Excel Formatter convertFormulas is not converted")
        c.w("sl.caveat('Excel Formatter convertFormulas is not converted')")
    c.pip.add("openpyxl")
    c.w(f"OUT = sl.excel_format(sl.docs({c.inp()}), {c.val('sheetNameProp')!r}, {bool(c.val('writeHeaderProp', True))}, {bool(c.val('convertNumericString', False))}"
        + (", ignore_empty=True)" if c.val("ignoreEmptyStream", False) is True else ")"))
    c.todo("Excel Formatter through openpyxl: one sheet, columns are the first document's keys (includeAllColumns is not applied), objects and lists written as "
           "JSON; date handling (translateDateTimeTypes) not compared")
    _all_views(c, "OUT")


@handler("transform-xmlparser")
def _xmlparse(c: Ctx):
    c.consumed.update({"SplitterExpression", "namespaceContext", "matchDataTypes", "schema", "validate"})
    for k in ("namespaceContext",):
        if c.val(k, []):
            c.stub = True
            c.todo(f"XML Parser {k} is not converted")
            c.w(f"sl.caveat('XML Parser {k} is not converted')")
    if c.val("schema") or c.val("validate", False) or c.val("matchDataTypes", False):
        c.todo("XML Parser schema / validate / matchDataTypes are not converted (no XSD validation; every value is a string)")
    split = c.val("SplitterExpression")
    if split is not None and not isinstance(split, str):
        split = None
    c.w(f"OUT = sl.xml_parse(sl.blobs({c.inp()}), {split!r})")
    c.todo("XML Parser through the standard library: an element becomes an object (attributes under '@name', text under '$' when the element also has attributes "
           "or children, repeated children a list, a text-only element its string); with a splitter, one document per matching element (a name matches the element "
           "anywhere; a /path from the root), keyed by its name. The JSON shape follows SnapLogic's documented convention but was not compared with its output")
    _all_views(c, "OUT")


@handler("transform-xmlformatter")
def _xmlformat(c: Ctx):
    c.consumed.update({"isCanonicalXmlOutput", "ignoreEmptyStream", "maxSchemaLevels", "strictXsdOutput", "validate", "root", "schema"})
    if c.val("schema") or c.val("isCanonicalXmlOutput", False) or c.val("strictXsdOutput", False):
        c.todo("XML Formatter schema / canonical / strict-XSD output is not converted")
    c.w(f"OUT = sl.xml_format(sl.docs({c.inp()}), {c.val('root')!r})")
    c.todo("XML Formatter through the standard library: one XML document per input document; its single top-level key is the root element (or the root setting "
           "wraps it); '@name' keys become attributes, '$' text, lists repeated elements. Not compared with SnapLogic's output")
    _all_views(c, "OUT")


@handler("transform-sort")
def _sort(c: Ctx):
    c.consumed.update({"sortPaths", "sortOrder", "nullGreater", "nullSafeAccess", "maxMemoryPercentage", "maxMemoryUnit", "outOfResourceTimeout", "minimumMemory",
                       "minimumFreeDiskSpace"})
    keys = []
    for r in c.val("sortPaths", []) or []:
        p = _path_of(str((r.get("sortPath") or {}).get("value") or ""))
        order = str((r.get("sortOrderInd") or {}).get("value") or "global").lower()
        if order == "global":                                                   # the snap's own sort order
            order = str(c.val("sortOrder", "ascending") or "ascending").lower()
        if p is None:
            c.stub = True
            c.todo(f"Sort path {r!r} is not a plain path: not converted")
            c.w("sl.caveat('Sort path is not converted')")
            continue
        keys.append((p, order.startswith("desc")))
    c.w(f"OUT = sl.sort_docs(sl.docs({c.inp()}), {keys!r}, {bool(c.val('nullGreater', False))})")
    c.todo("Sort: a stable in-memory sort; a null (or missing) value sorts first unless nullGreater; values of different types in one key fail loudly")
    _all_views(c, "OUT")


_AGG = ("SUM", "COUNT", "MIN", "MAX", "AVG", "FIRST", "LAST", "CONCAT", "COUNT_DISTINCT", "UNIQUE_CONCAT")


@handler("transform-aggregate")
def _aggregate(c: Ctx):
    c.consumed.update({"aggregateFields", "groupByFields", "integerMode", "sortedStreams", "minimumMemory", "outOfResourceTimeout", "minimumFreeDiskSpace"})
    groups, aggs = [], []
    for r in c.val("groupByFields", []) or []:
        p = _path_of(str((r.get("fieldPath") or {}).get("value") or ""))
        name = str((r.get("fieldName") or {}).get("value") or (p or ["group"])[-1])
        if p is None:
            c.stub = True
            c.todo(f"Aggregate group-by path {r!r} is not a plain path: not converted")
            c.w("sl.caveat('Aggregate group-by path is not converted')")
            continue
        groups.append((name, p))
    for r in c.val("aggregateFields", []) or []:
        p = _path_of(str((r.get("field") or {}).get("value") or ""))
        fn = str((r.get("function") or {}).get("value") or "").upper()
        out = str((r.get("resultField") or {}).get("value") or "")
        if p is None or fn not in _AGG or not out:
            c.stub = True
            c.todo(f"Aggregate {fn or '?'} of {r!r} is not converted (plain paths and {', '.join(_AGG)} only)")
            c.w("sl.caveat('Aggregate function or field is not converted')")
            continue
        aggs.append((out, fn, p))
    c.w(f"OUT = sl.aggregate(sl.docs({c.inp()}), {groups!r}, {aggs!r}, {bool(c.val('integerMode', False))})")
    c.todo("Aggregate: one document per group (in first-seen order, whatever sortedStreams says) holding the group-by fields and the results; nulls are skipped "
           "by SUM/MIN/MAX/AVG/COUNT; integerMode keeps SUM integral. Not compared with SnapLogic's output")
    _all_views(c, "OUT")


@handler("transform-groupbyfields")
def _groupbyfields(c: Ctx):
    c.consumed.update({"fields", "targetField", "memorySensitivity", "minPartSize"})
    paths = []
    for r in c.val("fields", []) or []:
        p = _path_of(str((r.get("field") or {}).get("value") or ""))
        if p is None:
            c.stub = True
            c.todo(f"Group By Fields field {r!r} is not a plain path: not converted")
            c.w("sl.caveat('Group By Fields field is not converted')")
            continue
        paths.append(p)
    c.w(f"OUT = sl.group_by_fields(sl.docs({c.inp()}), {paths!r}, {str(c.val('targetField', 'group') or 'group')!r})")
    c.todo("Group By Fields: one document per distinct key, {'groupBy': {field: value}, <targetField>: [documents]}, in first-seen order; the groupBy shape was "
           "not compared with SnapLogic's")
    _all_views(c, "OUT")


@handler("transform-binarytodocument")
def _bin2doc(c: Ctx):
    codec = str(c.val("codec", "ENCODE_BASE64") or "ENCODE_BASE64").upper()          # the documented default
    c.consumed.update({"codec", "ignoreEmptyStream"})
    if codec not in ("NONE", "ENCODE_BASE64", "DECODE_BASE64", "DOCUMENT", "BYTE_ARRAY"):
        c.stub = True
        c.todo(f"Binary to Document codec {codec!r} is not converted")
        c.w(f"sl.caveat({('Binary to Document codec ' + codec + ' is not converted')!r})")
        c.produce({v: "[]" for v in c.outs})
        return
    c.w(f"OUT = sl.binary_to_doc(sl.blobs({c.inp()}), {codec!r})")
    c.todo("Binary to Document: NONE gives {'content': <text, UTF-8>}, ENCODE_BASE64 {'content': <base64>}, DECODE_BASE64 the decoded text, BYTE_ARRAY {'content': <bytes>}, DOCUMENT the parsed "
           "JSON document; binary headers are not carried over")
    _all_views(c, "OUT")


@handler("flow-exit")
def _exit(c: Ctx):
    c.consumed.update({"KeyErrorMsg", "KeyThresholdLimit"})
    n = _int(c.val("KeyThresholdLimit", 0) or 0)
    if n is None:
        c.stub = True
        c.todo("Exit threshold is an expression: not converted")
        c.w("sl.caveat('Exit with an expression threshold is not converted')")
    else:
        c.w(f"X = sl.docs({c.inp()})")
        c.w(f"if len(X) > {n}:")
        c.w(f"    raise RuntimeError({str(c.val('KeyErrorMsg', 'Exit snap threshold exceeded') or 'Exit snap threshold exceeded')!r} + f' ({{len(X)}} documents, threshold {n})')")
    c.produce({v: "[]" for v in c.outs})


@handler("com-snaplogic-docconsumer")
def _consumer(c: Ctx):
    c.w(f"X = {c.inp()}  # the documents are consumed: nothing comes out")
    c.produce({v: "[]" for v in c.outs})


@handler("binary-delete")
def _fdelete(c: Ctx):
    py = c.req("filePath")
    c.consumed.update({"deleteAction", "validate", "retries", "retryInterval", "advancedProperties"})
    missing_ok = "ERROR" not in str(c.val("deleteAction", "") or "").upper()
    c.w("ns = False")
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    sl.delete_url({py}, {missing_ok})")
    c.w("    OUT.append(doc)")
    if c.account is not None:
        c.todo(f"File Delete account {c.account.label!r}: only local and SnapLogic-file-store paths are deleted; other schemes fail loudly")
    c.todo("File Delete: local paths (no scheme or file://, the store mapped to SNAPLOGIC_FILE_ROOT); s3://, sftp:// and others fail loudly; the output passes the "
           "input document through (SnapLogic's own result document was not compared)" + ("" if missing_ok else "; a missing file fails the op (deleteAction)"))
    _all_views(c, "OUT")


@handler("binary-directorybrowser")
def _dirbrowse(c: Ctx):
    d = c.req("Directory")
    flt = c.py(c.s("Filter"), "'*'") if c.s("Filter") is not None else "'*'"
    c.consumed.update({"ignoreEmptyResult", "s3SubfolderMetadataProp", "retries", "retryInterval", "advancedProperties"})
    c.w("ns = False")
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    OUT.extend(sl.browse({d}, {flt}))")
    if not c.val("ignoreEmptyResult", True):
        c.w("if not OUT:")
        c.w("    raise RuntimeError('Directory Browser: no file matched (ignoreEmptyResult is false)')")
    c.todo("Directory Browser: local directories only (no scheme or file://, the store mapped to SNAPLOGIC_FILE_ROOT), glob filter, not recursive; one document per "
           "entry with Path, Name, Type, Size and 'Update date' (a subset of SnapLogic's fields; Owner and Permissions are not produced)")
    _all_views(c, "OUT")


@handler("email-emailsender")
def _email(c: Ctx):
    c.consumed.update({"to", "cc", "bcc", "from", "subject", "body", "emailType", "attachments", "retries", "batchSize", "passThrough", "tableDataPath"})
    if not c.account or c.account.component != "SMTPResourceComponent":
        c.stub = True
        c.todo("Email Sender has no SMTP account: nothing to send with")
        c.w("sl.caveat('Email Sender has no SMTP account')")
        c.produce({v: "[]" for v in c.outs})
        return
    if c.val("attachments", []) or c.val("tableDataPath"):
        c.stub = True
        c.todo("Email Sender attachments / table data are not converted")
        c.w("sl.caveat('Email Sender attachments or table data are not converted')")
    c.res.add(c.account.key)
    html = "html" in str(c.val("emailType", "") or "").lower()
    def ex(k):
        return c.py(c.s(k), "None") if c.s(k) is not None else "None"
    c.w("ns = False")
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w(f"smtp = context.resources.{c.account.key}")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    body = sl.js_str({ex('body')} or '')")
    c.w(f"    smtp.send_email(to=sl.js_str({ex('to')}), subject=sl.js_str({ex('subject')} or ''), " +
        ("body='', html_body=body, " if html else "body=body, ") +
        f"from_addr=sl.js_str({ex('from')} or ''), cc=sl.addresses({ex('cc')}), bcc=sl.addresses({ex('bcc')}))")
    c.w("    OUT.append(doc)")
    c.todo("Email Sender through the registry SMTPResourceComponent: one email per input document (batchSize not applied), comma-separated to/cc/bcc; the output "
           "passes the input document through" + (" (passThrough)" if c.val("passThrough", False) else " (SnapLogic's own result document was not compared)"))
    _all_views(c, "OUT")


@handler("transform-jsongenerator")
def _jsongen(c: Ctx):
    raw = c.val("editable_content", "null")
    as_docs = bool(c.val("arrayElementsAsDocuments", True))
    c.consumed.add("passThroughProp")
    text = raw if isinstance(raw, str) else json.dumps(raw)
    text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("##"))         # Velocity comments: every new snap starts with some
    refs = {m.group(1) for m in re.finditer(r"\$!?\{?([A-Za-z_]\w*)", text)}
    params = {p.key for p in c.pipe.parameters}
    live = sorted(r for r in refs if c.need_input() or r.lstrip("_") in params or r in params)
    if live or re.search(r"#(?:if|elseif|else|end|foreach|set|include|parse|macro|define)\b", text):
        c.stub = True
        c.todo("JSON Generator content is a Velocity template (" + (", ".join("$" + r for r in live) or "directives") + "): not converted")
        c.w("sl.caveat('JSON Generator content is a Velocity template')")
        c.produce({v: "[]" for v in c.outs})
        return
    try:
        data = json.loads(text)
    except ValueError:
        c.todo("JSON Generator content is not plain JSON (template or expression): not converted")
        c.w("sl.caveat('JSON Generator content is not plain JSON')")
        c.produce({v: "[]" for v in c.outs})
        return
    made = f"sl.json_load({text.strip()!r})"
    made = made if isinstance(data, list) and as_docs else f"[{made}]"
    if c.need_input():
        c.w("OUT = []")
        c.w(f"for doc in sl.docs({c.inp()}):")
        c.w(f"    OUT.extend(sl.child_docs({made}, doc))" if c.val("passThroughProp", True) else f"    OUT.extend({made})")
        c.notes.append("JSON Generator with an input view: its documents once per input document"
                       + (", the input under 'original' (pass-through)" if c.val("passThroughProp", True) else ""))
    else:
        c.w(f"OUT = {made}")
    _all_views(c, "OUT")


@handler("transform-jsonformatter")
def _jsonfmt(c: Ctx):
    docs = f"sl.docs({c.inp()})"
    content = str(c.val("contentPath", "$") or "$").strip()
    if content != "$":
        path = _plain_path(c, content, "JSON Formatter content")
        docs = f"[sl.get_path(d, {path!r}) for d in {docs}]" if path else docs
    c.consumed.add("header")
    c.w(f"OUT = sl.json_format({docs}, {bool(c.val('formatSingleDocument', False))}, {bool(c.val('jsonLines', False))}, {bool(c.val('prettyPrint', False))}"
        + (", ignore_empty=True)" if c.val("ignoreEmptyStream", False) is True else ")"))
    c.todo("JSON Formatter: one compact array of all documents, no newline at the end, matches SnapLogic's own files; JSON lines, and nested lists or empty objects "
           "with pretty print, were not compared")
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
        c.stub = True
        c.todo("CSV Parser ignoreEmptyData=false is not converted (empty rows are always skipped here)")
        c.w("sl.caveat('CSV Parser ignoreEmptyData=false is not converted')")
    esc, keep = str(c.val("escapeChar", "") or ""), bool(c.val("preserveSurroundingSpaces", False))
    c.consumed.add("columnList")
    c.w(f"OUT = sl.csv_parse(sl.blobs({c.inp()}), {c.val('delimiter', ',')!r}, {c.val('quoteCharacter', chr(34))!r}, {header}, {int(c.val('skipLines', 0) or 0)}, {cols!r}"
        + (f", escape={esc!r}" if esc else "") + (", keep_spaces=True)" if keep else ")"))
    c.notes.append("CSV Parser: every value is a string (no type inference); spaces around unquoted values are " + ("kept" if keep else "dropped")
                   + "; a row with more values than the header fails the op (SnapLogic writes it to the error view)")
    _all_views(c, "OUT")


@handler("transform-csvformatter")
def _csvfmt(c: Ctx):
    for key, ok in (("useDefinedHeader", False), ("writeBOM", False)):
        if bool(c.val(key, ok)) != ok:
            c.todo(f"CSV Formatter {key} is not converted")
            c.w(f"sl.caveat('CSV Formatter {key} is not converted')")
    if c.val("newlineCharacter", "LF") not in ("LF", "\n", None, ""):
        c.stub = True
        c.todo("CSV Formatter newlineCharacter other than LF is not converted")
        c.w("sl.caveat('CSV Formatter newlineCharacter other than LF is not converted')")
    mode = c.val("quoteMode", "ALL")
    if mode not in ("ALL", "MINIMAL"):
        c.todo(f"CSV Formatter quoteMode {mode!r} is not converted")
        c.w("sl.caveat('CSV Formatter quoteMode is not converted')")
    c.consumed.update({"outputHeader", "userDefinedHeader"})
    c.w(f"OUT = sl.csv_format(sl.docs({c.inp()}), {c.val('delimiter', ',')!r}, {c.val('quoteCharacter', chr(34))!r}, {mode == 'ALL'}, {bool(c.val('writeHeader', True))}"
        + (", ignore_empty=True)" if c.val("ignoreEmptyStream", False) is True else ")"))
    c.notes.append("CSV Formatter: header is the first document's keys in order")
    _all_views(c, "OUT")


def _file_resource(c: Ctx) -> tuple[str, str, str]:
    """(s3, http, sftp) resource expressions for the File Reader/Writer, from the snap's account; "None" where the account is not of that kind."""
    s3 = http = sftp = "None"
    comp = c.account.component if c.account else None
    if comp in ("HTTPResourceComponent", "S3ResourceComponent", "SFTPResourceComponent"):
        c.res.add(c.account.key)
        ref = f"context.resources.{c.account.key}"
        if comp == "HTTPResourceComponent":
            http = ref
        elif comp == "S3ResourceComponent":
            s3 = ref
        else:
            sftp = ref
            c.pip.add("paramiko")
    elif c.account is not None:
        c.todo(f"the snap's account {c.account.label!r} ({c.account.ref_class}) is not an HTTP, S3 or SFTP account: the file is read or written without it")
    return s3, http, sftp


def _file_scheme_deps(c: Ctx, key: str, s3: str, http: str) -> None:
    """pip requirements for the schemes this path can reach: a literal path says which; an expression could be any."""
    st = c.snap.settings.get(key)
    lit = st.value if st is not None and not st.expression and isinstance(st.value, str) else None
    if s3 == "None" and (lit is None or lit.startswith("s3://")):
        c.pip.add("boto3")                        # read_url/write_url fall back to boto3's default credentials for s3:// without an S3 account
    if http == "None" and (lit is None or lit.startswith(("http://", "https://"))):
        c.pip.add("requests")
    if lit is not None and lit.startswith("sftp://") and "paramiko" not in c.pip:
        c.todo("sftp:// path but the snap has no SFTP account: the op fails with SNAPLOGIC-CAVEAT until an SFTPResourceComponent is wired to it")


@handler("binary-simpleread")
def _fread(c: Ctx):
    py = c.req("filePath")
    s3, http, sftp = _file_resource(c)
    _file_scheme_deps(c, "filePath", s3, http)
    call = f"sl.read_url({py}, {s3}, {http}, sftp={sftp})"
    if c.need_input():
        c.w(f"X = sl.docs({c.inp()})")
        c.w("ns = False")
        c.w("OUT = []")
        c.w("for doc in X:")
        c.w(f"    OUT.append({call})")
    else:
        c.w("doc, ns = {}, False")
        c.w(f"OUT = [{call}]")
    c.consumed.add("retries")
    lit = c.val("filePath", "")
    fp = c.snap.settings.get("filePath")
    if isinstance(lit, str) and fp is not None and not fp.expression and "://" not in lit:
        c.todo(f"File Reader path {lit!r} has no scheme: it is a SnapLogic project-space file; mapped to a directory named by SNAPLOGIC_FILE_ROOT (a migration decision)")
    _all_views(c, "OUT")


@handler("binary-s3filereader")
def _s3read(c: Ctx):
    c.consumed.update({"enableStaging", "executeDuringPreview", "getObjectTags", "suggestInterval", "versionId"})
    if c.val("versionId"):
        c.todo("S3 File Reader versionId is not converted (the latest version is read)")
        c.w("sl.caveat('S3 File Reader versionId is not converted')")
    _fread(c)
    c.todo("S3 File Reader: read as the File Reader reads an s3:// path (SnapLogic's s3:///bucket@endpoint/key form is accepted; the endpoint/region is left "
           "to the S3 account or boto3's configuration)")


@handler("s3-s3download")
def _s3download(c: Ctx):
    c.consumed.update({"bucket", "objectKey", "maxRetries", "threadPoolSize", "suggestInterval", "getObjectTags", "showAdvancedProperties", "versionId",
                       "enableStaging", "outputHeaders"})
    if c.val("versionId"):
        c.todo("S3 Download versionId is not converted (the latest version is read)")
        c.w("sl.caveat('S3 Download versionId is not converted')")
    s3, _, _ = _file_resource(c)
    if s3 == "None":
        c.pip.add("boto3")
    url = f"'s3://' + sl.js_str({c.req('bucket')}) + '/' + sl.js_str({c.req('objectKey')}).lstrip('/')"
    c.w("ns = False")
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    OUT.append(sl.read_url({url}, {s3}))")
    c.todo("S3 Download: the object's bytes as a binary stream (no object metadata headers)")
    _all_views(c, "OUT")


@handler("s3-s3upload")
def _s3upload(c: Ctx):
    c.consumed.update({"bucket", "objectKey", "maxRetries", "threadPoolSize", "acl", "writeEmptyFile", "userDefinedMetadata", "multipartSize", "cannedACL",
                       "showAdvancedProperties", "passThrough", "objectTags"})
    for k in ("acl", "userDefinedMetadata", "objectTags"):
        if c.val(k, []):
            c.todo(f"S3 Upload {k} is not converted")
            c.w(f"sl.caveat('S3 Upload {k} is not converted')")
    if str(c.val("cannedACL", "None") or "None") != "None":
        c.todo("S3 Upload cannedACL is not converted")
        c.w("sl.caveat('S3 Upload cannedACL is not converted')")
    s3, _, _ = _file_resource(c)
    if s3 == "None":
        c.pip.add("boto3")
    c.w("ns, doc = False, {}")
    c.w("OUT = []")
    c.w(f"for blob in sl.non_empty(sl.blobs({c.inp()}), {bool(c.val('writeEmptyFile', False))}):")
    c.w(f"    bucket, key = sl.js_str({c.req('bucket')}), sl.js_str({c.req('objectKey')}).lstrip('/')")
    c.w(f"    sl.write_url(blob, 's3://' + bucket + '/' + key, False, {s3})")
    c.w("    OUT.append({'bucket': bucket, 'objectKey': key})")
    c.todo("S3 Upload: each binary input becomes one object (put_object; no multipart, ACLs, tags or metadata); bucket and key expressions see no document "
           "(they are evaluated per binary, as on the File Writer); the output document {bucket, objectKey} is an assumed shape, not SnapLogic's")
    _all_views(c, "OUT")


@handler("binary-write")
def _fwrite(c: Ctx):
    py = c.req("filename")
    if c.val("fileAction", "OVERWRITE") != "OVERWRITE":
        c.todo(f"File Writer fileAction {c.val('fileAction')!r} is not converted (only OVERWRITE)")
        c.w("sl.caveat('File Writer fileAction is not OVERWRITE')")
    s3, http, sftp = _file_resource(c)
    if http != "None":
        c.todo("File Writer with an HTTP account: writing over HTTP is not converted (the op fails for http(s):// paths)")
    _file_scheme_deps(c, "filename", s3, "x")
    c.consumed.update({"createDir", "writeHeader"})
    c.w("doc, ns = {}, False")
    c.w(f"blobs, paths = sl.non_empty(sl.blobs({c.inp()}), {bool(c.val('writeEmptyFile', False))}), []")
    c.w("for blob in blobs:")
    c.w(f"    path = {py}")
    c.w("    paths.append(str(path))")
    c.w(f"    sl.write_url(blob, path, {bool(c.val('createDir', False))}, {s3}, sftp={sftp})")
    lit = c.snap.settings.get("filename")
    if lit is not None and not lit.expression and isinstance(lit.value, str) and "://" not in lit.value:
        c.todo(f"File Writer path {lit.value!r} has no scheme: mapped to a directory named by SNAPLOGIC_FILE_ROOT (a migration decision)")
    if c.linked:
        c.todo("File Writer output view (its result document) is not converted")
        c.w("sl.caveat('File Writer output view is not converted')")
    c.produce({v: "[]" for v in c.outs})


_ENTITY_PATH = re.compile(r"^\$entity((?:\.[A-Za-z_]\w*)+)$")


def _page_fields(pag: dict) -> tuple[str | None, str | None] | None:
    """(next_url_field, has_next_field) for paginate(), when BOTH are `$entity.a.b` expressions (the response body's dotted path), else None."""
    out = []
    for k in ("nextUrl", "hasNext"):
        v = (pag.get(k) or {}).get("value")
        m = _ENTITY_PATH.match(str(v).strip()) if v else None
        if not m:
            return None
        out.append(m.group(1)[1:])
    return out[0], out[1]


def _kv(rows: Any, k: str, v: str, c: Ctx) -> str:
    items = []
    for r in rows or []:
        kk, vv = r.get(k) or {}, r.get(v) or {}
        if not kk.get("value"):
            continue
        items.append(f"{kk['value']!r}: {c.py(Setting(vv.get('value'), bool(vv.get('expression'))), 'None')}")
    return "{" + ", ".join(items) + "}"


def _http_resource(c: Ctx) -> str:
    """The registry HTTP resource for an HTTP snap: the snap's HTTP account, or an unauthenticated one when it has none."""
    if not (c.account and c.account.component == "HTTPResourceComponent"):
        if c.account is not None:
            c.todo(f"the snap's account {c.account.label!r} ({c.account.ref_class}) is not mapped to an HTTP resource: the request is sent without its auth")
        c.account = anonymous_http()
    c.res.add(c.account.key)
    return f"context.resources.{c.account.key}"


def _expr_lambda(c: Ctx, raw: Any) -> str:
    """`lambda doc: <python>` for a pagination expression evaluated on each response document ($entity, $statusCode, $original)."""
    return "lambda doc: " + c.py(Setting(raw, True), "None")


def _paged(c: Ctx, res: str, method: str, uri: str, headers: str, params: str, has_next: Any, next_url: Any, max_pages: Any, reuse_params: bool,
           wrap: str, entity: str | None, fail_non2xx: bool, timeout: Any) -> None:
    """Emit the pagination: `$entity.<path>` pairs on a request with no body and no reused parameters go to the registry paginate(raise_on_failure=False,
    flatten=False) (one document per page, with its status code); any other translatable expressions run per page through request() in sl.http_pages."""
    fields = _page_fields({"nextUrl": {"value": next_url}, "hasNext": {"value": has_next}})
    if fields and entity is None and not reuse_params:
        nxt, has = fields
        cap = int(max_pages) if max_pages else 1000
        c.w(f"    pages = {res}.paginate({method}, {uri}, next_url_field={nxt!r}, has_next_field={has!r}, headers={headers} or None, params={params} or None, "
            f"max_pages={cap}, timeout_seconds={int(timeout) if timeout else None!r}, raise_on_failure=False, flatten=False)")
        c.w(f"    OUT.extend(sl.page_docs(pages, doc, {method}, {uri}, next_field={nxt!r}, has_field={has!r}, max_pages={int(max_pages) if max_pages else None}, "
            f"wrap={wrap!r}, fail_non2xx={fail_non2xx}))")
        c.todo("pagination runs through the registry paginate(raise_on_failure=False, flatten=False): one output document per page with that page's status code; "
               "a non-2xx page stops it and " + ("fails the op" if fail_non2xx else "is the last document") + "; Has next and Next URL are read as dotted paths "
               "of the response body (documented: pagination stops when Has next is false or null)"
               + ("" if max_pages else "; without a page limit the op stops with SNAPLOGIC-CAVEAT after 1000 pages instead of looping on"))
        return
    c.w(f"    OUT.extend(sl.http_pages({res}, {method}, {uri}, {headers}, {params}, doc, has_next={_expr_lambda(c, has_next)}, next_url={_expr_lambda(c, next_url)}, "
        f"max_pages={int(max_pages) if max_pages else None}, reuse_params={reuse_params}, wrap={wrap!r}, entity={entity or 'sl.NO_BODY'}, "
        f"fail_non2xx={fail_non2xx}, timeout={timeout!r}))")
    c.todo("pagination: Has next and Next URL are evaluated on each response document ({entity, original, statusCode}) and pages are fetched through the registry "
           "resource's request() until Has next is false or null (documented); without a page limit the op stops with SNAPLOGIC-CAVEAT after 1000 pages instead of looping on")


@handler("apisuite-httpclient")
def _http(c: Ctx):
    method = c.py(c.s("httpMethod"), "'GET'")
    uri = c.req("uri")
    ent = c.val("httpEntity", {}) or {}
    etype = (ent.get("entityType") or {}).get("value") if isinstance(ent, dict) else None
    pag = c.val("pagination", {}) or {}
    cp = c.val("clientProperties", {}) or {}
    conn = ((cp.get("connection") or {}).get("value") or {}) if isinstance(cp, dict) else {}
    outp = ((cp.get("outputProps") or {}).get("value") or {}) if isinstance(cp, dict) else {}
    timeout = (conn.get("readTimeout") or {}).get("value") or 900
    # "Write unsuccessful response to Error View" (documented default: deselected). Error views are not converted, so selected = a non-2xx fails the op
    to_error_view = bool((outp.get("errorRespToErrorview") or {}).get("value", False))
    c.consumed.update({"clientProperties", "enableDebug", "formEncodeSpace"})
    c.w("ns = False")
    entity = None
    if etype in (None, "none"):
        pass
    elif str(etype).lower() == "raw":
        raw = ent.get("rawEntity") or {}
        entity = c.py(Setting(raw.get("value"), bool(raw.get("expression"))), "None")
        c.todo("HTTP Client raw entity: an object or array is sent as JSON (documented: 'the document is converted into JSON'), a string as is; the Content-Type for a "
               "string body comes only from the snap's headers. The exported option string 'raw' was matched case-insensitively (no corpus sample)")
    else:
        c.todo(f"HTTP Client request entity type {etype!r} is not converted (only none and raw)")
        c.w(f"sl.caveat({('HTTP Client request entity type ' + str(etype) + ' is not converted')!r})")
    res = _http_resource(c)
    headers = _kv(c.val("header", []), "headerNameProp", "headerValProp", c)
    params = _kv(c.val("queryParam", []), "paramKeyProp", "paramValProp", c)
    has_next = (pag.get("hasNext") or {}).get("value") if isinstance(pag, dict) else None
    next_url = (pag.get("nextUrl") or {}).get("value") if isinstance(pag, dict) else None
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    if has_next:
        if not next_url:
            c.todo("HTTP Client Has next is set but Next URL is empty: not converted")
            c.w("    sl.caveat('HTTP Client pagination without a Next URL is not converted')")
        overrides = [r for k in ("overrideHeaders", "overrideParams") for r in ((pag.get(k) or {}).get("value") or [])
                     if any((v or {}).get("value") for v in r.values())]
        if overrides or (pag.get("overrideURI") or {}).get("value") or (pag.get("paginationInterval") or {}).get("value"):
            c.todo("HTTP Client pagination override headers/params/URI or a pagination interval is not converted")
            c.w("    sl.caveat('HTTP Client pagination overrides are not converted')")
        _paged(c, res, method, uri, headers, params, has_next, next_url, (pag.get("maxPage") or {}).get("value"),
               bool((pag.get("reuseParamsForPagination") or {}).get("value", False)), "http", entity, to_error_view, timeout)
    else:
        if next_url:
            c.notes.append("Next URL without Has next: SnapLogic stops after the first page (documented: no Has next value stops pagination), so one request is made")
        c.w(f"    OUT.append(sl.http_call({res}, {method}, {uri}, {headers}, {params}, {entity or 'sl.NO_BODY'}, doc, fail_non2xx={to_error_view}, timeout={timeout!r}))")
    extract = (outp.get("extractEntity") or {}).get("value")
    where = str((outp.get("extractEntityPath") or {}).get("value") or "$.entity").strip()
    if extract is True and where not in ("$.entity", "$entity"):
        c.stub = True
        c.todo(f"HTTP Client extracts {where!r}, not the entity: not converted")
        c.w(f"sl.caveat({('HTTP Client extract entity path ' + where + ' is not converted')!r})")
    if extract is True:
        c.w("OUT = sl.entities(OUT)")
        c.todo("HTTP Client 'Extract entity' is on: the output is the response body itself, one document per element of a list, with no entity / statusCode wrapper")
        after = {l.dst_id for l in c.pipe.links if l.src_id == c.snap.instance_id}
        readers = [s.label or short(s.class_id) for s in c.pipe.snaps if s.instance_id in after and "$entity" in repr(s.settings)]
        if readers:
            c.todo(f"{', '.join(readers)} reads $entity, which these documents do not have: the pipeline is broken in SnapLogic too (or the setting is newer than the "
                   "export): ask its owner")
        _all_views(c, "OUT")
        return
    if extract is None:
        c.todo("HTTP Client 'Extract entity' is not in the export (an older one): the wrapper {entity, statusCode, original} is kept, as those versions write it")
    c.todo("HTTP Client output document is {entity, original, statusCode}, inferred from how the corpus's expressions use $entity and $original; other fields were not verified")
    c.notes.append("request through the registry HTTP resource's request(raise_on_failure=False): " + (
        "a non-2xx fails the op ('Write unsuccessful response to Error View' is selected; error views are not converted)" if to_error_view
        else "a non-2xx response becomes an output document with its statusCode (the snap does not send it to the error view)") + "; the entity is parsed JSON when the "
        "response's content type is JSON, else text; SnapLogic's own retry settings are not applied")
    _all_views(c, "OUT")


@handler("binary-s3filewriter")
def _s3write(c: Ctx):
    c.consumed.update({"acl", "bufferSize", "maxUploadThread", "metadata", "tags", "cannedAcls", "suggestFullyQualifiedNames", "writeEmptyFile", "validate",
                       "retries", "retryInterval"})
    for k in ("acl", "metadata", "tags"):
        if c.val(k, []):
            c.todo(f"S3 File Writer {k} is not converted")
            c.w(f"sl.caveat('S3 File Writer {k} is not converted')")
    _fwrite(c)
    c.todo("S3 File Writer: written as the File Writer writes an s3:// path (put_object; SnapLogic's s3:///bucket@endpoint/key form is accepted, the endpoint/"
           "region is left to the S3 account or boto3's configuration)")


@handler("rest-get")
def _rest_get(c: Ctx):
    """REST Get (the older REST Snap Pack). Setting keys confirmed from public exports: serviceUrl, header[headerKey, headerValue], hasNext, nextUrl, timeout,
    processArray, rawData, responseEntityType, followRedirects."""
    uri = c.req("serviceUrl")
    timeout = c.val("timeout", 900) or 900
    c.consumed.update({"connTimeout", "followRedirects", "showAllHeaders", "trustAllCerts", "paginationInterval"})
    c.w("ns = False")
    if c.val("processArray", False) or c.val("rawData", False):
        c.todo("REST Get processArray / rawData is not converted")
        c.w("sl.caveat('REST Get processArray or rawData is not converted')")
    rtype = str(c.val("responseEntityType", "DEFAULT") or "DEFAULT").upper()
    if rtype not in ("DEFAULT", "JSON", "TEXT"):
        c.todo(f"REST Get responseEntityType {rtype!r} is not converted")
        c.w(f"sl.caveat({('REST Get responseEntityType ' + rtype + ' is not converted')!r})")
    qp = c.val("queryParams", []) or []
    if any(any((v or {}).get("value") for v in r.values()) for r in qp if isinstance(r, dict)):
        c.todo("REST Get queryParams rows are not converted: their row keys are not confirmed from an export (put the query string in the URL or confirm the keys)")
        c.w("sl.caveat('REST Get query parameters are not converted (row keys unconfirmed)')")
    res = _http_resource(c)
    headers = _kv(c.val("header", []), "headerKey", "headerValue", c)
    hn, nu = c.s("hasNext"), c.s("nextUrl")
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    if hn is not None and hn.value:
        if not (nu is not None and nu.value):
            c.todo("REST Get hasNext is set but nextUrl is empty: not converted")
            c.w("    sl.caveat('REST Get pagination without a nextUrl is not converted')")
        _paged(c, res, "'GET'", uri, headers, "{}", hn.value, nu.value if nu is not None else None, None, False,
               "rest", None, True, timeout)
    else:
        c.w(f"    OUT.append(sl.http_call({res}, 'GET', {uri}, {headers}, {{}}, sl.NO_BODY, doc, fail_non2xx=True, timeout={timeout!r}, wrap='rest', text={rtype == 'TEXT'}))")
    c.todo("REST Get output document is assumed to be {entity, statusLine: {statusCode}, headers, original} (not compared with SnapLogic); a non-2xx fails the op "
           "(SnapLogic sends it to the error view, which is not converted)")
    _all_views(c, "OUT")


@handler("rest-post")
def _rest_post(c: Ctx):
    """REST Post (the older REST Snap Pack). Keys as in public exports: serviceUrl, entity, header[headerKey, headerValue], queryParams, uploadFiles, timeout."""
    uri = c.req("serviceUrl")
    timeout = c.val("timeout", 900) or 900
    c.consumed.update({"connTimeout", "followRedirects", "showAllHeaders", "trustAllCerts", "batchSize", "retry", "retryInterval", "mimeType", "uploadBodyType",
                       "uploadTransferRequestType", "uploadFile", "uploadFileKey", "uploadFileName", "uploadFiles", "entity", "header", "queryParams", "rawData",
                       "responseEntityType", "serviceUrl", "timeout"})
    c.w("ns = False")
    files = [r for r in (c.val("uploadFiles", []) or []) if isinstance(r, dict) and (r.get("uploadFile") or {}).get("value")]
    if files or c.val("uploadFile") or c.val("rawData", False):
        c.stub = True
        c.todo("REST Post file upload / rawData is not converted")
        c.w("sl.caveat('REST Post file upload or rawData is not converted')")
    rtype = str(c.val("responseEntityType", "DEFAULT") or "DEFAULT").upper()
    if rtype not in ("DEFAULT", "JSON", "TEXT"):
        c.todo(f"REST Post responseEntityType {rtype!r} is not converted")
        c.w(f"sl.caveat({('REST Post responseEntityType ' + rtype + ' is not converted')!r})")
    qp = c.val("queryParams", []) or []
    if any(any((v or {}).get("value") for v in r.values()) for r in qp if isinstance(r, dict)):
        c.todo("REST Post queryParams rows are not converted (row keys unconfirmed)")
        c.w("sl.caveat('REST Post query parameters are not converted (row keys unconfirmed)')")
    res = _http_resource(c)
    headers = _kv(c.val("header", []), "headerKey", "headerValue", c)
    entity = c.py(c.s("entity"), "sl.NO_BODY") if c.s("entity") is not None and c.val("entity") not in (None, "") else "sl.NO_BODY"
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    OUT.append(sl.http_call({res}, 'POST', {uri}, {headers}, {{}}, {entity}, doc, fail_non2xx=True, timeout={timeout!r}, wrap='rest', text={rtype == 'TEXT'}))")
    c.todo("REST Post: the entity is sent as JSON (an object or list) or as given (a string); output document assumed {entity, statusLine: {statusCode}, headers, "
           "original} as on REST Get (not compared); a non-2xx fails the op; retries are not applied")
    _all_views(c, "OUT")


# ---- Salesforce (SalesforceResourceComponent) --------------------------------------------------------------------------------------------
# Setting keys confirmed from a public export (cward-snaplogic/git-workflow-demo First_Pipeline.slp) and SnapLogic's Salesforce Read/SOQL/Create docs.
_SF_KNOWN = {"objectType", "salesforceApi", "batchSize", "passThrough", "ignoreEmptyResult", "processDateTime", "serviceVersion", "contentType", "numberOfRetries",
             "pollingInterval", "pollingTimeout", "bulkAPISerialMode", "standardizeErrorOutput", "includeDeleted"}
# includeDeleted (boolean, "Include deleted records"): key read from the corpus exports (3 Salesforce Read / SOQL snaps, all false); true -> /queryAll


def _sf_resource(c: Ctx) -> str | None:
    if not (c.account and c.account.component == "SalesforceResourceComponent"):
        c.stub = True
        c.todo("no Salesforce account on the snap: no SalesforceResourceComponent to call")
        c.w("sl.caveat('Salesforce snap has no Salesforce account')")
        c.produce({v: "[]" for v in c.outs})
        return None
    c.res.add(c.account.key)
    return f"context.resources.{c.account.key}"


def _unconfirmed(c: Ctx, what: str, keep: set) -> None:
    """Any other setting with a value: its .slp key is not confirmed, so the op refuses to run rather than ignore it."""
    extra = sorted(k for k, v in c.snap.settings.items() if k not in keep and k not in TOLERATED and not _blank(v.value) and not k.startswith("execution"))
    c.consumed.update(extra)
    if extra:
        c.stub = True
        c.todo(f"{what} settings {', '.join(extra)} are not converted: their .slp keys are not confirmed from SnapLogic's docs or a public export")
        c.w(f"sl.caveat({(what + ' settings not converted (unconfirmed keys): ' + ', '.join(extra))!r})")


def _bulk(api: Any) -> bool:
    return isinstance(api, str) and "bulk" in api.lower()


def _sf_common(c: Ctx, what: str, default_api: str = "REST API") -> tuple[bool, bool]:
    c.consumed.update(_SF_KNOWN)
    api = c.val("salesforceApi", default_api)
    if api and api != "REST API" and not _bulk(api):
        c.todo(f"{what}: Salesforce API {api!r} is converted to the REST API through the registry resource")
    if c.val("processDateTime", False):
        c.todo(f"{what}: Process date/time is selected; date/time fields stay strings here")
        c.w(f"sl.caveat('{what}: Process date/time is not converted')")
    return bool(c.val("passThrough", True)), bool(c.val("ignoreEmptyResult", True))


def _sf_query_loop(c: Ctx, res: str, query_py: str, pass_through: bool, ignore_empty: bool) -> None:
    bulk = _bulk(c.val("salesforceApi", "REST API"))
    deleted = ", include_deleted=True" if c.val("includeDeleted", False) is True else ""
    if deleted:
        c.notes.append("Include deleted records: the query runs as queryAll (deleted and archived records too) through the registry resource's include_deleted")
    elif c.s("includeDeleted") is not None and c.s("includeDeleted").expression:
        c.stub = True
        c.todo("Include deleted records is an expression; only a literal true / false is converted")
        c.w("sl.caveat('Salesforce: Include deleted records as an expression is not converted')")
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    if bulk:
        c.w(f"    recs = {res}.bulk_query({query_py}{deleted})")
        c.todo("Salesforce query with the Bulk API runs as a Bulk API 2.0 query job through the registry resource's bulk_query() (every CSV results page): every "
               "value is a string ('' for an empty field) and records have no `attributes` key; SnapLogic's output document shape was not compared")
    else:
        c.w(f"    recs = list({res}.soql({query_py}{deleted}))")
        c.todo("Salesforce records keep the REST API's `attributes` key and Salesforce's field names; SnapLogic's output document shape was not compared")
    c.w(f"    OUT.extend(sl.with_original(recs, doc, pass_through={pass_through and c.need_input()}, ignore_empty={ignore_empty}))")
    _all_views(c, "OUT")


@handler("salesforce-read")
def _sf_read(c: Ctx):
    res = _sf_resource(c)
    if res is None:
        return
    obj = c.req("objectType")
    pass_through, ignore_empty = _sf_common(c, "Salesforce Read")
    c.w("ns = False")
    _unconfirmed(c, "Salesforce Read", _SF_KNOWN)
    c.notes.append("Salesforce Read with no output fields: SELECT every field from describe_sobject() (documented: an empty Output Fields selects all fields)")
    _sf_query_loop(c, res, f"sl.soql_all_fields({res}, {obj})", pass_through, ignore_empty)


_SOQL = re.compile(r"\bselect\b.+\bfrom\b", re.I | re.S)


@handler("salesforce-query")
def _sf_query(c: Ctx):
    res = _sf_resource(c)
    if res is None:
        return
    pass_through, ignore_empty = _sf_common(c, "Salesforce SOQL")
    c.w("ns = False")
    cands = [k for k, v in c.snap.settings.items() if k not in _SF_KNOWN and isinstance(v.value, str) and _SOQL.search(v.value)]
    if len(cands) != 1:
        c.stub = True
        c.todo("Salesforce SOQL: the query setting was not found (its .slp key is not confirmed; looked for exactly one setting holding SELECT ... FROM)")
        c.w("sl.caveat('Salesforce SOQL query setting not found (key unconfirmed)')")
        c.produce({v: "[]" for v in c.outs})
        return
    query = c.py(c.s(cands[0]))
    c.todo(f"Salesforce SOQL: setting {cands[0]!r} was taken as the SOQL Query because it is the only one holding SELECT ... FROM (the key is not confirmed from an export)")
    _unconfirmed(c, "Salesforce SOQL", _SF_KNOWN | {cands[0]})
    _sf_query_loop(c, res, query, pass_through, ignore_empty)


@handler("salesforce-create")
def _sf_create(c: Ctx):
    res = _sf_resource(c)
    if res is None:
        return
    obj = c.req("objectType")
    pass_through, _ = _sf_common(c, "Salesforce Create", "Bulk API")
    api = c.val("salesforceApi", "Bulk API")
    c.w("ns = False")
    _unconfirmed(c, "Salesforce Create", _SF_KNOWN)
    c.w(f"X = sl.docs({c.inp()})")
    c.w("OUT = []")
    if _bulk(api):
        c.w("if X:")
        c.w(f"    job = {res}.bulk_insert({obj}, X)")
        c.w(f"    sl.check_bulk_job(job, {obj})")
        c.w("    OUT.append(job)")
        c.notes.append("Bulk API: one Bulk API 2.0 insert job for all input documents through the registry resource's bulk_insert(); a job that does not complete, "
                       "or has any failed record, fails the op (SnapLogic sends failed records to the error view, which is not converted)")
        if c.linked:
            c.todo("Salesforce Create output with the Bulk API is SnapLogic's job/batch document; here it is the registry's job summary "
                   "({job_id, state, records_processed, records_failed, ...}): not the same shape")
            c.w("sl.caveat('Salesforce Create (Bulk API) output view is not converted')")
        _all_views(c, "OUT")
        return
    c.w("for doc in X:")
    c.w(f"    r = {res}.create_record({obj}, doc)")
    c.w(f"    OUT.append({{**r, 'original': doc}} if {pass_through} else r)")
    c.notes.append("one REST create per document through create_record(); a failed create fails the op (SnapLogic sends it to the error view, which is not converted)")
    if c.linked:
        c.todo("Salesforce Create output is the REST result {id, success, errors} (+ original); SnapLogic's documented 'ID of the created record and the input data' was not compared field by field")
    _all_views(c, "OUT")


# ---- SQL select / delete / execute (RedshiftResourceComponent, MssqlResourceComponent) ---------------------------------------------------
# Keys confirmed from public exports (JohnSamuels/CICD_Demo): schemaName, tableName, whereClause, orderBy, outputFields, limitRows, limitOffset, passThrough,
# ignoreEmptyResult, matchDataTypes (Select); sqlStatement, passThrough, autoCommit (Redshift Execute).
_SQL_KNOWN = {"schemaName", "tableName", "whereClause", "orderBy", "outputFields", "limitRows", "limitOffset", "passThrough", "ignoreEmptyResult", "matchDataTypes",
              "autoCommit", "stagingMode", "fetchOutputFieldsInSchema", "advancedSnapProperties", "queryHints", "rowversion", "unique_identifier_column_option",
              "sqlStatement"}


def _db(c: Ctx, comp: str) -> str | None:
    if not (c.account and c.account.component == comp):
        c.stub = True
        c.todo(f"no {comp.replace('ResourceComponent', '')} account on the snap: no connection to query with")
        c.w("sl.caveat('database snap has no account')")
        c.produce({v: "[]" for v in c.outs})
        return None
    c.res.add(c.account.key)
    return f"context.resources.{c.account.key}"


def _select(c: Ctx, comp: str, redshift: bool):
    res = _db(c, comp)
    if res is None:
        return
    c.consumed.update(_SQL_KNOWN)
    c.w("ns = False")
    for k in ("outputFields", "orderBy"):
        if c.val(k, []):
            c.todo(f"Select {k} is not converted (its row keys are not confirmed from an export)")
            c.w(f"sl.caveat('Select {k} is not converted')")
    if c.val("matchDataTypes", False):
        c.todo("Select matchDataTypes is not converted")
    _unconfirmed(c, "Select", _SQL_KNOWN)
    limit, offset = c.py(c.s("limitRows")), c.py(c.s("limitOffset"))
    if not redshift and (limit != "None" or offset != "None"):
        c.todo("SQL Server Select limit/offset is not converted (OFFSET/FETCH needs an ORDER BY)")
        c.w("sl.caveat('SQL Server Select limit/offset is not converted')")
        limit = offset = "None"
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    q = sl.select_sql({c.py(c.s('schemaName'))}, {c.req('tableName')}, {c.py(c.s('whereClause'))}, {limit}, {offset})")
    if redshift:
        c.w(f"    rows = {res}.execute_query(q, None, fetch_results=True, fetch_dicts=True)")
        c.pip.update({"dagster-aws", "psycopg2-binary"})
    else:
        c.w(f"    rows = sl.sa_rows({res}.get_engine(), q)")
        c.pip.update({"sqlalchemy>=2", "pymssql"})
    c.w(f"    OUT.extend(sl.with_original(rows, doc, pass_through={bool(c.val('passThrough', True)) and c.need_input()}, ignore_empty={bool(c.val('ignoreEmptyResult', False))}))")
    c.todo("Select: the WHERE clause is SQL text inlined as SnapLogic does (no bind parameters); rows are keyed by the driver's column names and values keep the driver's "
           "types (Decimal, datetime); pass-through (input under 'original') and the empty-result document follow the documented settings, not a comparison")
    _all_views(c, "OUT")


@handler("redshift-select")
def _rs_select(c: Ctx):
    _select(c, "RedshiftResourceComponent", True)


@handler("sqlserver-select")
def _ms_select(c: Ctx):
    _select(c, "MssqlResourceComponent", False)


_STATEMENT_NOTE = ("a statement returning rows gives one document per row keyed by column name (pass-through and the empty-result document as on Select); a statement "
                   "with no result set gives one document per input, the input under 'original' (documented; the status fields SnapLogic adds are not produced)")


def _statement(c: Ctx) -> str:
    """The output documents of one statement run as `rows, returns_rows = ...`."""
    return (f"sl.statement_result(rows, returns_rows, doc, {c.need_input()}, pass_through={bool(c.val('passThrough', True))}, "
            f"ignore_empty={bool(c.val('ignoreEmptyResult', False))})")


@handler("sqlserver-execute")
def _ms_execute(c: Ctx):
    res = _db(c, "MssqlResourceComponent")
    if res is None:
        return
    c.consumed.update(_SQL_KNOWN | {"queryType", "maxRetryProp", "retryIntervalProp"})
    c.w("ns = False")
    _unconfirmed(c, "SQL Server Execute", _SQL_KNOWN | {"queryType", "maxRetryProp", "retryIntervalProp"})
    c.pip.update({"sqlalchemy>=2", "pymssql"})
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    rows, returns_rows = sl.sa_execute({res}.get_engine(), {c.req('sqlStatement')})")
    c.w(f"    OUT.extend({_statement(c)})")
    c.todo("SQL Server Execute: the statement is SQL text run as is (no bind parameters) and committed; " + _STATEMENT_NOTE)
    _all_views(c, "OUT")


@handler("sqlserver-delete")
def _ms_delete(c: Ctx):
    res = _db(c, "MssqlResourceComponent")
    if res is None:
        return
    keep = _SQL_KNOWN | {"deleteCondition", "maxRetryProp", "retryIntervalProp"}
    c.consumed.update(keep)
    c.w("ns = False")
    _unconfirmed(c, "SQL Server Delete", keep)
    c.pip.update({"sqlalchemy>=2", "pymssql"})
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("for doc in X:")
    c.w(f"    sl.sa_execute({res}.get_engine(), sl.delete_sql({c.py(c.s('schemaName'))}, {c.req('tableName')}, {c.py(c.s('deleteCondition'))}))")
    c.todo("SQL Server Delete: DELETE FROM the table WHERE the delete condition (SQL text inlined, as SnapLogic does), once per input document; with no condition every "
           "row is deleted (documented)")
    if c.linked:
        c.todo("SQL Server Delete output view is not converted")
        c.w("sl.caveat('SQL Server Delete output view is not converted')")
    c.produce({v: "[]" for v in c.outs})


# ---- Oracle / generic JDBC / MySQL / PostgreSQL / Databricks: one resource per family, run through sl.sql_run --------------------------------
_SQL_FAMILY = {"oracle": ("OracleResourceComponent", "engine", {"sqlalchemy>=2", "oracledb"}),
               "jdbc": ("SQLUrlResourceComponent", "sqlurl", {"sqlalchemy>=2"}),
               "mysql": ("SQLUrlResourceComponent", "sqlurl", {"sqlalchemy>=2", "pymysql"}),
               "postgres": ("PostgresResourceComponent", "dbapi", {"psycopg2-binary"}),
               "databricks": ("DatabricksSqlResourceComponent", "dbapi", {"databricks-sql-connector"}),
               "snowflake": ("SnowflakeResourceComponent", "ctx", {"dagster-snowflake"})}
_EXEC_KNOWN = _SQL_KNOWN | {"queryType", "maxRetryProp", "retryIntervalProp", "sessionParamsProp", "sqlQueryManagement", "nanosecondTimestampPrecision",
                            "preserveCaseSensistiveness", "createTable", "sqlStatements", "useResultQuery", "handleDateTimeValues", "isIcebergTable",
                            "icebergTableProps", "databaseName", "catalogName", "useUnityCatalog"}


def _family(c: Ctx) -> tuple[str, str] | None:
    comp, how, pip = _SQL_FAMILY[short(c.snap.class_id).split("-", 1)[0]]
    res = _db(c, comp)
    if res is None:
        return None
    c.pip.update(pip)
    return res, how


def _family_execute(c: Ctx, multi: bool = False):
    got = _family(c)
    if got is None:
        return
    res, how = got
    c.consumed.update(_EXEC_KNOWN)
    c.w("ns = False")
    _unconfirmed(c, "Execute", _EXEC_KNOWN)
    if multi:
        stmts = []
        for r in c.val("sqlStatements", []) or []:
            v = r.get("sqlStatement") or {}
            stmts.append(c.py(Setting(v.get("value"), bool(v.get("expression"))), "None"))
        sql_list = "[" + ", ".join(stmts) + "]"
    else:
        sql_list = f"[{c.req('sqlStatement')}]"
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    for sql in {sql_list}:")
    c.w(f"        rows, returns_rows = sl.sql_run({res}, {how!r}, sql)")
    c.w(f"        OUT.extend({_statement(c)})")
    c.todo(f"{'Multi Execute' if multi else 'Execute'}: each statement is SQL text run as is (no bind parameters) and committed, once per input document; "
           + _STATEMENT_NOTE + "; session parameters and retries are not applied")
    _all_views(c, "OUT")


def _family_select(c: Ctx):
    got = _family(c)
    if got is None:
        return
    res, how = got
    c.consumed.update(_SQL_KNOWN)
    c.w("ns = False")
    for k in ("outputFields", "orderBy"):
        if c.val(k, []):
            c.todo(f"Select {k} is not converted (its row keys are not confirmed from an export)")
            c.w(f"sl.caveat('Select {k} is not converted')")
    _unconfirmed(c, "Select", _SQL_KNOWN)
    limit, offset = c.py(c.s("limitRows")), c.py(c.s("limitOffset"))
    if short(c.snap.class_id).startswith(("oracle", "jdbc")) and (limit != "None" or offset != "None"):
        c.todo("Select limit/offset is not converted for this database (LIMIT/OFFSET is not portable)")
        c.w("sl.caveat('Select limit/offset is not converted for this database')")
        limit = offset = "None"
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    rows, _ = sl.sql_run({res}, {how!r}, sl.select_sql({c.py(c.s('schemaName'))}, {c.req('tableName')}, {c.py(c.s('whereClause'))}, {limit}, {offset}))")
    c.w(f"    OUT.extend(sl.with_original(rows, doc, pass_through={bool(c.val('passThrough', True)) and c.need_input()}, ignore_empty={bool(c.val('ignoreEmptyResult', False))}))")
    c.todo("Select: SELECT * with the WHERE clause inlined as SQL text (as SnapLogic does); the table setting is used as given (it may be schema-qualified and "
           "quoted); rows keyed by the driver's column names, values in the driver's types")
    _all_views(c, "OUT")


def _insert_output(c: Ctx, per_document: bool) -> None:
    if c.returned and per_document:
        c.todo("insert output: one document per inserted row, the row under 'original'; the status fields SnapLogic adds are not produced")
        _all_views(c, "[{'original': d} for d in rows]")
    else:
        c.produce({v: "[]" for v in c.outs})


def _family_insert(c: Ctx):
    got = _family(c)
    if got is None:
        return
    res, how = got
    fam = short(c.snap.class_id).split("-", 1)[0]
    c.consumed.update(_EXEC_KNOWN)
    _unconfirmed(c, "Insert", _EXEC_KNOWN)
    if c.val("isIcebergTable", False):
        c.stub = True
        c.todo("Snowflake Insert into an Iceberg table is not converted")
        c.w("sl.caveat('Snowflake Insert into an Iceberg table is not converted')")
    c.w(f"rows = sl.docs({c.inp()})")
    c.w("ns, doc = False, {}")
    if fam == "databricks":
        cat, db = c.py(c.s("catalogName")), c.py(c.s("databaseName"))
        c.w(f"schema = '.'.join(str(x) for x in ({cat}, {db}) if x)" if c.val("useUnityCatalog", False) else f"schema = {db}")
        c.w(f"table = {c.req('tableName')}")
    else:
        c.w(f"schema, table = {c.py(c.s('schemaName'))}, {c.req('tableName')}")
        c.w("table = table.split('.')[-1].strip('\"`')")
        c.w("schema = schema.strip('\"`') if schema else None")
    create = bool(c.val("createTable", False))
    preserve = c.val("preserveCaseSensistiveness", False) is True
    # registry insert_rows (0.10.232, templates #201; quote_identifiers 0.10.235, templates #267) on every family: driver binding, createTable ->
    # CREATE TABLE IF NOT EXISTS with types from the rows. Names: PostgreSQL quotes every name (quote_identifiers=True, as the literal INSERT did: a
    # mixed-case column keeps its case); Snowflake and Oracle leave plain names bare (folded to upper case) unless Preserve case sensitivity is set;
    # SQL URL (JDBC, MySQL) quotes as its SQLAlchemy dialect does unless Preserve case sensitivity is set; Databricks names are case-insensitive.
    quote_ids = {"postgres": True, "databricks": None}.get(fam, preserve)
    kw = "" if quote_ids is None else f", quote_identifiers={quote_ids!r}"
    lit_quote = {"databricks": "`", "snowflake": None}.get(fam, '"')
    c.w(f"sl.bound_insert({res}, {how!r}, schema, table, rows, {lit_quote!r}, create_table={create!r}{kw})")
    names = {"postgres": "every name double-quoted (case kept)", "databricks": "names as written (case-insensitive)",
             "sqlurl": "names quoted as the SQLAlchemy dialect needs" if not preserve else "every name quoted (Preserve case sensitivity)"}
    name_note = names.get(fam, names["sqlurl"] if how == "sqlurl" else
                          ("every name double-quoted (Preserve case sensitivity)" if preserve else "plain names bare, so they fold to upper case"))
    c.todo(f"Insert: the registry resource's insert_rows() with driver binding (objects and arrays as JSON text); {name_note}"
           + ("; a catalog-qualified schema (catalog.schema) goes through one literal multi-row INSERT, where createTable is not applied"
              if how in ("dbapi", "ctx") else "")
           + ("; createTable: CREATE TABLE IF NOT EXISTS first, column types inferred from the first non-null value of each column (SnapLogic reads them "
              "from the input view's schema)" if create else "; the table must exist"))
    if fam == "snowflake" and c.linked:
        c.todo("insert snap output view (its result documents) is not converted")
        c.w("sl.caveat('insert snap output view is not converted')")
    _insert_output(c, fam != "snowflake")


for _fam in _SQL_FAMILY:
    handler(f"{_fam}-execute")(_family_execute)
    handler(f"{_fam}-select")(_family_select)
    handler(f"{_fam}-insert")(_family_insert)
handler("databricks-multiexecute")(lambda c: _family_execute(c, multi=True))


# ---- ELT Select / ELT Transform: they only build SQL text (a document {"SQL": ...}); a downstream ELT snap runs it ------------------------------
@handler("elt-eltselect")
def _elt_select(c: Ctx):
    c.consumed.update({"databaseName", "schemaName", "tableName", "enableSqlQuery", "sqlQuery", "viewTableMapping", "getPreviewData", "execSqlInPreview",
                       "rowsToReturn", "maxRetryProp", "retryIntervalProp", "warehouseName"})
    used = {k for k, v in c.snap.settings.items() if not _blank(v.value)} - c.consumed - TOLERATED - {"loadAction", "encryptType"}
    if c.val("viewTableMapping", []) or used:
        c.stub = True
        c.todo(f"ELT Select settings {sorted(used) or ['viewTableMapping']} are not converted")
        c.w("sl.caveat('ELT Select settings are not converted')")
    c.w("ns = False")
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    if c.val("enableSqlQuery", False):
        c.w(f"    OUT.append({{'SQL': sl.js_str({c.req('sqlQuery')})}})")
    else:
        c.w(f"    db, schema, table = {c.py(c.s('databaseName'))}, {c.py(c.s('schemaName'))}, sl.js_str({c.req('tableName')})")
        c.w("    ref = table if '.' in table else '.'.join(str(x) for x in (db, schema) if x) + ('.' if (db or schema) else '') + table")
        c.w("    OUT.append({'SQL': 'SELECT * FROM ' + ref})")
    c.todo("ELT Select: builds the SELECT text only, as a document {'SQL': ...} (the shape is SnapLogic's documented ELT output, not compared); nothing runs until "
           "a downstream ELT snap executes it; the preview settings have no meaning here")
    _all_views(c, "OUT")


@handler("elt-elttransform")
def _elt_transform(c: Ctx):
    c.consumed.update({"mappingTable", "passThrough", "execSqlInPreview", "getPreviewData"})
    cols = []
    for r in c.val("mappingTable", []) or []:
        src, dst = (r.get("sourceSqlExpression") or {}), str((r.get("targetSqlExpression") or {}).get("value") or "")
        if src.get("expression") or not dst:
            c.stub = True
            c.todo(f"ELT Transform row {r!r} is not converted (only literal SQL expressions with a target name)")
            c.w("sl.caveat('ELT Transform row is not converted')")
            continue
        cols.append(f"{src.get('value')} AS {dst}")
    sel = (["*"] if c.val("passThrough", False) else []) + cols
    c.w(f"OUT = [{{'SQL': 'SELECT ' + {', '.join(sel)!r} + ' FROM (' + d['SQL'] + ')'}} for d in sl.docs({c.inp()})]")
    c.todo("ELT Transform: wraps the incoming SQL as SELECT <expressions> FROM (<incoming SQL>)" + (" with the input columns kept (*)" if c.val("passThrough", False)
           else "") + "; SQL text only, run by a downstream ELT snap; not compared with SnapLogic's generated SQL")
    _all_views(c, "OUT")


@handler("redshift-delete")
def _rs_delete(c: Ctx):
    res = _db(c, "RedshiftResourceComponent")
    if res is None:
        return
    c.consumed.update(_SQL_KNOWN)
    c.w("ns = False")
    # the delete condition's .slp key is not confirmed: any unrecognized setting with a value stops the op BEFORE anything is deleted
    _unconfirmed(c, "Redshift Delete", _SQL_KNOWN)
    where = c.py(c.s("whereClause"))
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("for doc in X:")
    c.w(f"    {res}.execute_query(sl.delete_sql({c.py(c.s('schemaName'))}, {c.req('tableName')}, {where}))")
    c.pip.update({"dagster-aws", "psycopg2-binary"})
    c.todo("Redshift Delete: the delete-condition setting's key is not confirmed from an export ('whereClause' is read, as on Select); with no condition every row is "
           "deleted (documented). Any other setting with a value makes the op fail before deleting")
    if c.linked:
        c.todo("Redshift Delete output view is not converted")
        c.w("sl.caveat('Redshift Delete output view is not converted')")
    c.produce({v: "[]" for v in c.outs})


@handler("redshift-execute")
def _rs_execute(c: Ctx):
    res = _db(c, "RedshiftResourceComponent")
    if res is None:
        return
    c.consumed.update(_SQL_KNOWN)
    c.w("ns = False")
    _unconfirmed(c, "Redshift Execute", _SQL_KNOWN)
    c.pip.update({"dagster-aws", "psycopg2-binary"})
    c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
    c.w("OUT = []")
    c.w("for doc in X:")
    c.w(f"    rows, returns_rows = sl.redshift_run({res}, {c.req('sqlStatement')})")
    c.w(f"    OUT.extend({_statement(c)})")
    st = c.snap.settings.get("sqlStatement")
    query = st is None or st.expression or not isinstance(st.value, str) or re.match(r"\s*(select|with|show)\b", st.value, re.I)
    (c.todo if query or c.returned else c.notes.append)("Redshift Execute: the statement is SQL text run as is and committed, once per input document; rows are fetched "
                                                        "when it starts with SELECT, WITH or SHOW; " + _STATEMENT_NOTE)
    if c.val("autoCommit", "Use account setting") not in ("Use account setting", "False", False):
        c.notes.append("autoCommit setting ignored: execute_query commits each statement (dagster-aws's cursor)")
    _all_views(c, "OUT")


def pipe_slug_called(children: dict, slug_: str) -> bool:
    return slug_ in children.get("__called__", ())


def open_outputs(pipe: Pipeline, snap: Snap) -> list[str]:
    """The snap's output views no link takes: a parent's Pipeline Execute gets their documents. A view whose link went to a snap that does not run
    (disabled in SnapLogic) is not open."""
    linked = {(l.src_id, l.src_view) for l in pipe.links} | pipe.cut_views
    return [v for v in snap.output_views if (snap.instance_id, v) not in linked and not v.startswith("error")]


def drop_disabled(pipe: Pipeline) -> None:
    """Take out what SnapLogic does not run: every snap whose execution_mode is Disabled, and every snap fed only by snaps taken out. A snap that also has
    a running input (a Union) stays, on that input alone."""
    gone: dict[str, str] = {}
    for s in pipe.snaps:
        st = s.settings.get("execution_mode")
        if st is not None and str(st.value).strip().lower() == "disabled":
            gone[s.instance_id] = "disabled in SnapLogic"
    if not gone:
        return
    feeds: dict[str, set] = {}
    for l in pipe.links:
        feeds.setdefault(l.dst_id, set()).add(l.src_id)
    more = True
    while more:
        more = False
        for s in pipe.snaps:
            if s.instance_id not in gone and feeds.get(s.instance_id) and feeds[s.instance_id] <= set(gone):
                gone[s.instance_id], more = "fed only by a snap that is disabled in SnapLogic", True
    pipe.dropped = [(s, gone[s.instance_id]) for s in pipe.snaps if s.instance_id in gone]
    pipe.cut_views = {(l.src_id, l.src_view) for l in pipe.links if l.dst_id in gone and l.src_id not in gone}
    for s in pipe.snaps:
        lost = [l.src_id for l in pipe.links if l.dst_id == s.instance_id and l.src_id in gone]
        if lost and s.instance_id not in gone:
            pipe.warnings.append(f"snap {s.label or s.instance_id!r} runs without the input(s) from {len(lost)} snap(s) that are disabled in SnapLogic")
    pipe.snaps = [s for s in pipe.snaps if s.instance_id not in gone]
    pipe.links = [l for l in pipe.links if l.src_id not in gone and l.dst_id not in gone]


def child_info(pipe: Pipeline, slug_: str) -> dict:
    """What a parent's Pipeline Execute needs to run this pipeline in-process: its slug, the ops whose output views no link takes (SnapLogic hands their
    documents back to the parent), its parameter names, whether its parameters are a typed resource, and why it cannot run so (None when it can)."""
    order = _topo(pipe.snaps, pipe.links)
    defaults = {p.key: p.default for p in pipe.parameters}
    info = {"slug": slug_, "outputs": [], "known": list(defaults), "typed": bool(_params_class(slug_, defaults)) if defaults else True, "why": None,
            "takes_input": False}
    if order is None:
        info["why"] = "its graph has a cycle (goto links)"
        return info
    if date_param(pipe):
        info["why"] = "it is partitioned by its date parameter"
        return info
    dst = {l.dst_id for l in pipe.links}
    info["takes_input"] = any(s.input_views and s.instance_id not in dst for s in order)
    info["outputs"] = [(f"{slug_}__s{n:02d}_{slug(s.label or short(s.class_id), 24)}", v) for n, s in enumerate(order) for v in open_outputs(pipe, s)]
    return info


def inline_child(snap: Snap, in_views: set, out_linked: bool) -> bool:
    """A Pipeline Execute that just starts its child: no input documents, no parameters, no output: the child can run after the parent as its own asset."""
    params = [r for r in ((snap.settings.get("params").value if snap.settings.get("params") else None) or []) if isinstance(r, dict)
              and ((r.get("paramName") or {}).get("value"))]
    return not in_views and not params and not out_linked


# ---- Pipeline Execute -> SnapLogicProjectComponent task (child not in the export) ------------------------------------------------------
@handler("flow-pipeexec")
def _pipeexec(c: Ctx):
    st = c.s("pipeline")
    c.consumed.update({"params", "execLabel", "loopDocument", "poolSize", "reuse", "snaplex", "snaplexGovernor", "batchSize", "timeout", "retryLimit", "retryInterval"})
    if st is not None and st.expression and isinstance(st.value, str) and re.fullmatch(r"_\w+", st.value.strip()):
        pname = st.value.strip()[1:]
        default = next((p.default for p in c.pipe.parameters if p.key == pname), None)
        if isinstance(default, str) and default.strip():
            c.todo(f"Pipeline Execute: the child is the pipeline parameter {pname!r}; converted with its default {default!r} (a run that sets the parameter to "
                   "another pipeline still runs this one)")
            st = Setting(default, False)
    if st is None or st.expression or not isinstance(st.value, str) or not st.value.strip():
        c.stub = True
        c.todo("Pipeline Execute: the child pipeline is chosen by an expression at run time (or not set): not converted")
        c.w("sl.caveat('Pipeline Execute with a run-time child pipeline is not converted')")
        c.produce({v: "[]" for v in c.outs})
        return
    child = st.value.strip().rstrip("/").rsplit("/", 1)[-1]
    if (child in c.export_names or slug(child, 48) in c.export_names) and inline_child(c.snap, set(c.ins), bool(c.linked)):
        c.w(f"context.log.info({('child pipeline ' + child + ' (in this export) runs after this pipeline: its asset depends on this one')!r})")
        c.todo(f"Pipeline Execute: child {child!r} is converted in this project; it runs once after this pipeline (its asset depends on this pipeline's asset, "
               "eager automation), not inside this run, and with its own parameter defaults")
        c.produce({v: "[]" for v in c.outs})
        return
    if child in c.export_names or slug(child, 48) in c.export_names:
        info = c.children.get(child) or c.children.get(slug(child, 48))
        why = (info or {}).get("why", "its conversion was not found") if not info or info.get("why") or info["slug"] == c.pipe_slug else None
        if info and info["slug"] == c.pipe_slug:
            why = "it executes itself"
        if why:
            c.stub = True
            c.todo(f"Pipeline Execute: child {child!r} is in this export, but it cannot run inside this pipeline: {why}")
            c.w(f"sl.caveat({('Pipeline Execute of ' + child + ' (in this export) is not converted: ' + why)!r})")
            c.produce({v: "[]" for v in c.outs})
            return
        params = [r for r in (c.val("params", []) or []) if isinstance(r, dict) and ((r.get("paramName") or {}).get("value"))]
        cells = []
        for r in params:
            v = r.get("paramValue") or {}
            cells.append(f"{str(r['paramName']['value'])!r}: {c.py(Setting(v.get('value'), bool(v.get('expression'))), 'None')}")
        unknown = [str(r["paramName"]["value"]) for r in params if str(r["paramName"]["value"]) not in info["known"]]
        c.w("ns = False")
        c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
        c.w("OUT = []")
        c.w("for doc in X:")
        feed = "[doc]" if info.get("takes_input") and c.need_input() else "None"
        run = f"sl.run_child(__name__.split('.defs.')[0], {info['slug']!r}, {{{', '.join(cells)}}}, {info['outputs']!r}, {info['known']!r}, {info['typed']!r}, {feed})"
        c.w(f"    OUT.extend(sl.child_docs({run}, doc))" if c.need_input() else f"    OUT.extend({run})")
        c.w(f"context.log.info(f'child pipeline {child}: {{len(X)}} run(s) in-process, {{len(OUT)}} document(s) back')")
        _all_views(c, "OUT")
        c.todo(f"Pipeline Execute: child {child!r} (converted in this project as {info['slug']!r}) runs in-process " +
               ("once per input document" if c.need_input() else "once") + ", one run at a time, with the parameters from that document; the documents its "
               "open output views produce come back on this snap's output" + (", each with the input document under 'original'" if c.need_input() else "") + ". The child's runs are nested (an in-process execution: they are not recorded as "
               "materializations of its asset); " + ("each input document is passed to the child's open input view (one document per run)" if info.get("takes_input")
               else "the input document itself is not passed to the child") + "; batchSize, poolSize and reuse are not applied" +
               (f"; parameters the child does not declare are dropped: {unknown}" if unknown else ""))
        return
    env = "SL_TASK_" + slug(child, 40).upper() + "_INVOKE_URL"
    path = st.value.strip()
    parts = [x for x in path.split("/") if x]
    # an absolute path /org/project_space/project/pipeline names the project, so the task's invoke URL can be derived (registry SnapLogicProjectComponent)
    space, project = (parts[1], parts[2]) if path.startswith("/") and len(parts) == 4 and ".." not in parts else (None, None)
    params = [r for r in (c.val("params", []) or []) if isinstance(r, dict) and ((r.get("paramName") or {}).get("value"))]
    per_row = bool(params) or c.need_input()
    c.bridge = {"name": child, "asset_name": slug(child, 48) + "_task", "env": env, "dep": c.pipe_slug, "project_path": path if "/" in path else None,
                "project_space": space, "project": project,
                "rows_asset": f"{c.pipe_slug}__{slug(c.snap.label or child, 24)}_params" if per_row else None}
    task = "SnapLogic task asset snaplogic/" + c.bridge["asset_name"]
    why = []
    if c.linked:
        why.append("the child's output documents do not come back into this graph")
    if space:
        url = (f"its invoke URL is derived from the export's path {path!r} (org from SNAPLOGIC_ORG, project space {space!r}, project {project!r}) with the "
               f"registry's triggered-task pattern, which upstream documents as inferred, and assumes the task is named {child!r} like the pipeline: check it on the "
               "org, or set the task's invoke_url in defs/snaplogic_tasks/defs.yaml")
    else:
        url = f"set {env} to the task's invoke URL (not in the export: the pipeline path does not name the org, project space and project)"
    if per_row:
        rows = c.bridge["rows_asset"]
        names = [str(r["paramName"]["value"]) for r in params]
        cells = []
        for r in params:
            v = r.get("paramValue") or {}
            cells.append(f"{str(r['paramName']['value'])!r}: {c.py(Setting(v.get('value'), bool(v.get('expression'))), 'None')}")
        c.outs.append("task_rows")
        c.w("ns = False")
        c.w(f"X = sl.docs({c.inp()}) if {c.need_input()} else [{{}}]")
        c.w("ROWS = []")
        c.w("for doc in X:")
        c.w("    ROWS.append({" + ", ".join(cells) + "})")
        c.w(f"context.log.info(f'child pipeline {child}: {{len(ROWS)}} invocation(s) of {task}, one per row of asset {rows}')")
        c.produce({**{v: "[]" for v in c.outs if v != "task_rows"}, "task_rows": "ROWS"})
        c.todo(f"Pipeline Execute: child {child!r} is not in the export; it is bridged to the {task} (SnapLogicProjectComponent, defs/snaplogic_tasks) with "
               f"for_each_upstream_row: one invocation per input document, in order, fail_fast (the first failed invocation fails the asset), sending that document's "
               f"pipeline parameters ({', '.join(names) or 'none'}) from the asset {rows} this op writes; the input document itself is not sent to the child; "
               f"the invocations run one at a time (poll mode); {url}")
        if c.val("reuse", False):
            c.todo("Pipeline Execute 'Reuse executions' is selected: here every input document gets its own task invocation instead of one reused child execution")
    else:
        c.todo(f"Pipeline Execute: child {child!r} is not in the export; it is bridged to the {task} (SnapLogicProjectComponent, defs/snaplogic_tasks), which "
               f"SnapLogic still runs, after this pipeline's asset; {url}")
        c.produce({v: "[]" for v in c.outs})
    if why:
        c.stub = True
        c.todo("Pipeline Execute: " + "; ".join(why))
        c.lines.insert(0, f"sl.caveat({('Pipeline Execute ' + child + ': bridged to ' + task + ', but ' + '; '.join(why))!r})")
    elif not per_row:
        c.lines.insert(0, f"context.log.info({('child pipeline ' + child + ' runs as ' + task + ' after this asset')!r})")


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
        c.pip.update({"dagster-aws", "psycopg2-binary"})
        c.notes.append("Redshift insert: one parameterized INSERT through the resource's execute_query (psycopg2 binds the values); the table must exist")
    else:
        c.w(f"sl.insert_rows(context.resources.{c.account.key}.get_engine(), schema, table, rows)")
        c.pip.update({"sqlalchemy>=2", "pymssql"})
    if c.val("createTable", False):
        c.todo("createTable is set in SnapLogic; here the table must already exist (creating it would guess column types)")
    _insert_output(c, True)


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
    pip: set = field(default_factory=set)
    bridge: dict | None = None


def _blank(v: Any) -> bool:
    return v in (None, "", [], {}, False, 0)


def _int(v: Any) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _retry_policy(c: Ctx, key: str) -> str:
    """`, retry_policy=dg.RetryPolicy(...)` from the snap's own retry settings (File Reader `retries`/`retryInterval`, SQL `maxRetryProp`/`retryIntervalProp`,
    seconds), for read snaps only: retrying the whole op re-reads, while for a write it would re-send every document."""
    for n_key, d_key in (("retries", "retryInterval"), ("maxRetryProp", "retryIntervalProp")):
        st = c.snap.settings.get(n_key)
        n = _int(st.value) if st is not None and not st.expression else None
        if n and n > 0:
            if key not in RETRYABLE:
                c.notes.append(f"{n_key}={n} not applied as an op retry: this snap writes, and retrying the op would re-send every document")
                return ""
            ds = c.snap.settings.get(d_key)
            d = _int(ds.value) if ds is not None and not ds.expression else None
            c.notes.append(f"{n_key}={n}" + (f", {d_key}={d}s" if d else "") + ": the op is retried as a whole by Dagster (SnapLogic retries the failed request)")
            return f", retry_policy=dg.RetryPolicy(max_retries={n}" + (f", delay={d}" if d else "") + ")"
    return ""


def build_op(pipe: Pipeline, snap: Snap, idx: int, outs: list[str], ins: dict[str, list[str]], params_key: str, account: Account | None, linked: bool = False,
             prefix: str = "", export_names: set | None = None, src_in: int = 0, sink: dict | None = None,
             extra_todos: list[str] | None = None, part_param: str | None = None, children: dict | None = None, returned: bool = False) -> tuple[str, SnapOutcome, set, Account | None]:
    """The op's source, its outcome, the resource keys it needs, and the account it ended up using (an HTTP snap without one gets the anonymous HTTP resource).
    `src_in`: how many upstream assets the op reads (Nothing inputs src0.. wired from the graph's asset inputs, for lineage only). `sink`: the op writes a target
    ({key, kind, target, meta, meta_code}): it yields a `sink_asset` output carrying what it wrote. `part_param`: the parameter the run's partition key sets."""
    key = short(snap.class_id)
    c = Ctx(pipe, snap, outs, ins, account=account, linked=linked, export_names=export_names or set(), pipe_slug=prefix[:-2] if prefix.endswith("__") else prefix,
            children=children or {}, returned=linked or returned)
    c.consumed.add("execution_mode")          # Disabled snaps never get here (drop_disabled); the other modes all run in a real run
    if returned and (key in ("binary-write", "salesforce-create", "snowflake-insert") or key.endswith("-delete")):
        c.todos.append("open output view: SnapLogic gives its result documents back to the parent pipeline; none are given back here")
    if snap.input_views and not ins and pipe_slug_called(children, c.pipe_slug):
        # an open input view of a pipeline another pipeline of the export executes: SnapLogic feeds it the parent's documents (sl.run_child sets them;
        # run on its own, the view is empty)
        c.ins = {snap.input_views[0]: ["sl.child_input()"]}
        c.notes.append("open input view: receives the parent pipeline's documents when a Pipeline Execute of this export runs it (empty when run alone)")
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
        status = STUB if c.stub else TODO if c.todos else NATIVE
        err = snap.error_behavior
        if err and err != "fail" and not c.validator:
            c.todos.append(f"error behavior {err!r}: SnapLogic would not fail the run here; this op fails on error")
            status = STUB if c.stub else TODO
        if extra_todos:
            c.todos.extend(extra_todos)
            status = STUB if c.stub else TODO
        # settings read by no part of the converter and holding a non-default value
        extra = sorted(k for k, v in snap.settings.items() if k not in c.consumed and k not in IGNORED and not _blank(v.value))
        if extra:
            c.notes.append("settings not applied: " + ", ".join(extra))
    name = f"s{idx:02d}_{slug(label, 24)}"
    ins_params = [p for names in ins.values() for p in names]
    needs = {params_key} | c.res
    count_var = SINK_COUNT_VAR.get(key)
    sink_out = sink is not None and h is not None and count_var is not None
    if sink_out:
        outs.append("sink_asset")
    between = sink_out and sink.get("key") is None      # a location another pipeline reads: not an asset; its write record goes to the pipeline's own materialization
    out_decl = ", ".join(f"{v!r}: dg.Out(dg.Nothing)" if v == "sink_asset" and not between else f"{v!r}: dg.Out()" for v in outs)
    sig = ", ".join(["context"] + ins_params)
    in_decl = [f"{p!r}: dg.In()" for p in ins_params] + [f"'src{i}': dg.In(dg.Nothing)" for i in range(src_in)]
    retry = _retry_policy(c, key) if h is not None else ""
    # one concurrency pool per Account: limit how many ops hit the same system at once (dagster instance concurrency set <pool> <n>)
    pool = f", pool={sorted(c.res)[0]!r}" if c.res else ""
    params = f"context.resources.{params_key}.values()"
    head = [f"@dg.op(name={prefix + name!r}, required_resource_keys={sorted(needs)!r}, ins={{{', '.join(in_decl)}}}, out={{{out_decl}}}{retry}{pool})",
            f"def {name}({sig}):",
            f'    """{label.replace(chr(34), chr(39))} [{key}] status: {status}"""',
            f"    P = sl.partitioned(context, {params}, {part_param!r})" if part_param else f"    P = {params}",
            f"    INS = {{{', '.join(f'{v!r}: [{', '.join(n)}]' for v, n in ins.items())}}}"]
    body = [("    " + ln) if ln else "" for ln in c.lines]
    # every output records how many documents went through it (rolled up on the pipeline's materialization, like SnapLogic's run statistics)
    invalid = ", 'invalid_documents': len(INVALID)" if c.validator else ""
    tail = [f"    yield dg.Output(OUTS[{v!r}], output_name={v!r}, metadata={{'documents': len(OUTS[{v!r}]){invalid}}})" for v in outs if v != "sink_asset"]
    if sink_out:
        meta = {"target": sink["target"], "source_snap": label, **(sink.get("meta") or {})}
        # a File Writer reports what it wrote (files, and the paths it resolved at run time); the others report rows
        rows = "'paths': sorted(set(paths))[:100], " if key == "binary-write" else f"'dagster/row_count': len({count_var}), "
        extra = sink.get("meta_code") or ""
        if between:
            tail.append(f"    yield dg.Output({{{rows}'written': len({count_var}), **{meta!r}}}, output_name='sink_asset')")
        else:
            tail.append(f"    yield dg.Output(None, output_name='sink_asset', metadata={{{rows}'written': len({count_var}), **{meta!r}{extra}}})")
    for t in c.todos:
        body.insert(0, "    # TODO(SNAPLOGIC): " + t.replace("\n", " "))
    code = "\n".join(head + body + tail) + "\n"
    # a handler's own `import` lines may appear after use; hoist them
    outcome = SnapOutcome(snap.instance_id, label, snap.class_id, status, c.notes, c.todos, c.account.component if c.account and c.res else None, c.pip, c.bridge)
    return code, outcome, c.res, c.account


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
    pip: set = field(default_factory=set)
    tasks: list[dict] = field(default_factory=list)
    externals: list[dict] = field(default_factory=list)     # sources declared as external assets (defs/external_sources)
    asset_keys: list[str] = field(default_factory=list)     # every asset the pipeline's graph materializes (its schedule selects them all)
    upstream: list[str] = field(default_factory=list)       # pipelines whose asset this one depends on (then it runs on an automation condition, not a schedule)
    partition_start: str | None = None                      # daily partitions from a date parameter: the first partition (its schedule is partitioned too)
    error_pipeline: str | None = None                       # the pipeline (slug) a run-failure sensor runs when this one fails
    dropped: list[dict] = field(default_factory=list)       # snaps SnapLogic does not run (disabled, or fed only by a disabled one): not converted, not counted
    typed_params: bool = True                               # the parameters are fields of a typed resource (else one JSON string)
    schedules: list[dict] = field(default_factory=list)     # schedules written from the export's task files

    def counts(self) -> dict[str, int]:
        c = {NATIVE: 0, TODO: 0, STUB: 0, UNSUPPORTED: 0}
        for o in self.outcomes:
            c[o.status] += 1
        return c

    def coverage(self) -> dict:
        c, n = self.counts(), len(self.outcomes) or 1
        return {"snaps": len(self.outcomes), **c, "native_pct": round(100 * c[NATIVE] / n, 1), "converted_pct": round(100 * (c[NATIVE] + c[TODO]) / n, 1)}


_DATE_NAME = re.compile(r"(^|_)(date|day|dt|as_of|asof|run_date|load_date|business_date|batch_date)$|^(date|run|load|as_of|batch|business)_", re.I)
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def date_param(pipe: Pipeline) -> tuple[str, str] | None:
    """(name, default) of the pipeline parameter that names the day a run processes: a date-like name AND an ISO date default (2024-01-31). Such a pipeline
    becomes daily-partitioned (each partition = one value of the parameter, the default being the first); None when there is not exactly one."""
    hits = [(p.key, str(p.default)) for p in pipe.parameters
            if isinstance(p.default, str) and _ISO_DATE.match(p.default.strip()) and _DATE_NAME.search(p.key or "") and p.key.isidentifier()]
    return hits[0] if len(hits) == 1 else None


def loc_meta(kind: str, target: str, templated: bool) -> dict:
    """Dagster's standard location metadata for a target: dagster/table_name for a table, dagster/uri for a URL (not for a template known only at run time)."""
    if templated or "{" in target:
        return {}
    if kind in ("redshift", "sqlserver"):
        return {"dagster/table_name": target}
    if re.match(r"^(s3|https?|sftp|file)://", target):
        return {"dagster/uri": target}
    return {}


_FIELD_REF = re.compile(r"^\$([A-Za-z_]\w*)$")


def mapper_columns(pipe: Pipeline, snap: Snap, io: dict, external: set) -> tuple[list[str], dict[str, tuple]] | None:
    """For a table write fed directly by a Mapper (no pass-through, root '$', every target a plain field): the table's columns, and for each column
    copied from a field ($x) of a SQL Select the Mapper reads directly from an external table, that (table key, column). None otherwise."""
    def only_parent(s: Snap) -> Snap | None:
        ps = [l.src_id for l in pipe.links if l.dst_id == s.instance_id]
        return pipe.snap(ps[0]) if len(ps) == 1 else None

    m = only_parent(snap)
    if m is None or short(m.class_id) != "transform-datatransform":
        return None
    tr, pt = m.settings.get("transformations"), m.settings.get("passThrough")
    spec = tr.value if tr else None
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError:
            return None
    if not isinstance(spec, dict) or (pt is not None and pt.value is True) or (((spec.get("mappingRoot") or {}).get("value")) or "$").strip() != "$":
        return None
    cols, lineage = [], {}
    src = only_parent(m)
    src_key = None
    if src is not None and short(src.class_id) in ("redshift-select", "sqlserver-select") and io[src.instance_id][0]:
        k = io[src.instance_id][0][0].key
        src_key = k if k in external else None
    for row in ((spec.get("mappingTable") or {}).get("value")) or []:
        target = (row.get("targetPath") or {}).get("value")
        path = _path_of(target) if isinstance(target, str) else None
        if path is None or len(path) != 1:
            return None
        cols.append(path[0])
        e = row.get("expression") or {}
        f = _FIELD_REF.match(str(e.get("value") or "").strip()) if e.get("expression") else None
        if f and src_key:
            lineage[path[0]] = (src_key, f.group(1))
    return (cols, lineage) if cols else None


def _columns_code(cols: list[str], lineage: dict) -> tuple[str, str]:
    """(column_schema, column_lineage) as Python source; the Mapper does not type its output, so every column's type is 'unknown'."""
    schema = "dg.TableSchema(columns=[" + ", ".join(f"dg.TableColumn({c!r}, type='unknown')" for c in cols) + "])"
    lin = ("dg.TableColumnLineage({" + ", ".join(f"{c!r}: [dg.TableColumnDep(asset_key=dg.AssetKey({list(k)!r}), column_name={col!r})]"
                                                 for c, (k, col) in lineage.items()) + "})") if lineage else ""
    return schema, lin


def code_version_of(pipe: Pipeline) -> str:
    """The pipeline's code version: a hash of its .slp (so Dagster marks its assets changed when the SnapLogic pipeline is re-exported with changes)."""
    src = Path(pipe.source_path) if pipe.source_path else None
    data = src.read_bytes() if src is not None and src.is_file() else repr((pipe.parameters, pipe.snaps, pipe.links)).encode()
    return hashlib.sha256(data).hexdigest()[:12]


def convert_pipeline(pipe: Pipeline, slug_: str, acct_registry: dict[str, Account], export_names: set | None = None,
                     lin: ProjectLineage | None = None, on_error: str | None = None) -> tuple[str, PipelineResult]:
    """The pipeline's Python module source and its result record. `lin`: the keys every pipeline of the export writes (see lineage.py). `on_error`: the
    slug of the pipeline's error pipeline (in this export): a run-failure sensor runs it when this pipeline fails."""
    if lin is None:
        lin = ProjectLineage()
        lin.add(slug_, pipe.snaps, {p.key: p.default for p in pipe.parameters})
        lin.finalize()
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
    rows_outs: dict[str, str] = {}          # Pipeline Execute per-row bridges: rows asset name -> graph handle
    sink_outs: dict[str, tuple] = {}        # output name -> (asset key, kind, target, graph handle)
    write_handles: list[str] = []           # writes to locations other pipelines read: reported on this pipeline's own materialization
    asset_ins: dict[tuple, str] = {}        # upstream asset key -> graph parameter name
    externals: list[dict] = []              # sources no pipeline of the export writes: declared as external assets
    io = {s.instance_id: snap_io(s, {p.key: p.default for p in pipe.parameters}) for s in pipe.snaps}
    own = {io[s.instance_id][1].key for s in pipe.snaps if io[s.instance_id][1] is not None and io[s.instance_id][1].literal}
    graph: list[str] = []
    used_accounts: dict[str, Account] = {}
    dp = date_param(pipe)
    warnings_: list[str] = []
    if dp and any(short(s.class_id) == "flow-pipeexec" for s in pipe.snaps):
        warnings_.append(f"date parameter {dp[0]!r} not turned into partitions: the pipeline also runs a SnapLogic task (Pipeline Execute), which is not partitioned")
        dp = None
    part_param = dp[0] if dp else None
    external_keys = {src.key for v in io.values() for src in v[0] if not lin.produced(src.key) and src.key not in own}
    has_out = set()
    for l in links:
        has_out.add(l.src_id)
    read_from = {w for v in io.values() for src in v[0] if src.key not in own for w in lin.upstream(slug_, src.key)}
    called = pipe_slug_called(lin.children, slug_)
    open_views: dict[str, list[str]] = {}
    called_by = sorted(u for u in lin.edges.get(slug_, ()) if u not in read_from)      # parents whose Pipeline Execute runs this pipeline
    for s in snaps:
        n = idx[s.instance_id]
        outs = []
        for l in links:
            if l.src_id == s.instance_id and l.src_view not in outs:
                outs.append(l.src_view)
        linked = bool(outs)
        opened = open_outputs(pipe, s) if called else []         # a parent pipeline reads these
        outs += opened
        open_views[s.instance_id] = opened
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
            fam = _ACCOUNT_FAMILY.get("s3" if "s3" in short(s.class_id) else short(s.class_id).split("-", 1)[0]) if a.component is None else None
            if fam:
                # the account is named by an expression (a pipeline parameter) or its class is unknown: the snap's own family says what kind it is
                expr = s.account.label if s.account.expression else s.account.ref_class_id
                a = account_for(re.sub(r"\W+", "_", (s.account.label or s.account.ref_class_id or "account")).strip("_"), fam)
                a.note = (a.note + "; " if a.note else "") + (f"the snap names its account by an expression ({expr!r}): mapped from the snap's family; one "
                                                             "resource per expression, not per run-time value")
            acct = acct_registry.setdefault(a.key, a)
            acct.used_by.add(pipe.name or slug_)
        srcs, snk = io[s.instance_id]
        src_params: list[str] = []
        cycle_notes: list[str] = []
        for src in srcs:
            if src.key in own:
                continue                     # the pipeline reads what it writes itself: no edge (it would be a cycle)
            if lin.produced(src.key):
                # written by another pipeline: depend on that pipeline's asset (the location in between is not an asset of its own)
                deps = [(w,) for w in lin.upstream(slug_, src.key)]
                cycle_notes += [f"reads {src.target!r}, which pipeline {w!r} writes, but that dependency would close a cycle between pipelines: order the two "
                                "runs yourself" for w in lin.dropped_for(slug_, src.key)]
            else:
                deps = [src.key]
                if src.key not in asset_ins:
                    externals.append({"key": "/".join(src.key), "kind": src.kind, "target": src.target, "pipeline": pipe.name or slug_,
                                      "meta": loc_meta(src.kind, src.target, src.templated)})
            for d in deps:
                if d not in asset_ins:
                    asset_ins[d] = f"a{len(asset_ins)}"
                if asset_ins[d] not in src_params:
                    src_params.append(asset_ins[d])
        if n == 0:
            for u in called_by:
                if (u,) not in asset_ins:
                    asset_ins[(u,)] = f"a{len(asset_ins)}"
                src_params.append(asset_ins[(u,)])
        sink = None
        if snk is not None and not cyclic:
            k = lin.sink_key(slug_, s, snk)
            lm = loc_meta(snk.kind, snk.target, snk.templated or not snk.literal)
            if k is None:
                sink = {"key": None, "kind": snk.kind, "target": snk.target, "meta": lm}
            elif k not in {v[0] for v in sink_outs.values()}:
                sink = {"key": k, "kind": snk.kind, "target": snk.target, "meta": lm}
                cl = mapper_columns(pipe, s, io, external_keys) if snk.kind in ("redshift", "sqlserver") else None
                if cl:
                    schema, clin = _columns_code(*cl)
                    sink["schema"] = schema
                    sink["meta_code"] = f", 'dagster/column_schema': {schema}" + (f", 'dagster/column_lineage': {clin}" if clin else "")
        if cyclic:
            code, outcome, res, used = _cyclic_stub(s, n, params_key, outs, slug_), SnapOutcome(s.instance_id, s.label or short(s.class_id), s.class_id, UNSUPPORTED, [],
                                                                                    ["pipeline graph has a cycle (goto links): not converted"]), set(), None
        else:
            code, outcome, res, used = build_op(pipe, s, n, outs, ins, params_key, acct, linked, slug_ + '__', export_names, len(src_params), sink, cycle_notes,
                                                part_param, lin.children, bool(opened))
        if not cyclic:
            call_args += [f"src{i}={p}" for i, p in enumerate(src_params)]
        if sink is not None and "sink_asset" in outs:
            if sink["key"] is None:
                write_handles.append(f"r{n:02d}.sink_asset")
            else:
                sink_outs[f"sink_{n:02d}"] = (sink["key"], sink["kind"], sink["target"], f"r{n:02d}.sink_asset", {**sink["meta"]}, sink.get("schema"))
        if used is not None and res and used.yaml_doc:
            used = acct_registry.setdefault(used.key, used)
            used.used_by.add(pipe.name or slug_)
            used_accounts[used.key] = used
        codes.append(code)
        outcomes.append(outcome)
        opname = f"s{n:02d}_{slug(s.label or short(s.class_id), 24)}"
        var = f"r{n:02d}"
        if outcome.bridge and outcome.bridge.get("rows_asset"):
            rows_outs[outcome.bridge["rows_asset"]] = f"{var}.task_rows"
        handles[s.instance_id] = (var, outs)
        graph.append(f"    {var} = {opname}({', '.join(call_args)})")
    sinks = [f"{handles[s.instance_id][0]}" + ("" if len(handles[s.instance_id][1]) == 1 else f".{handles[s.instance_id][1][0]}") for s in snaps if s.instance_id not in has_out]
    # every output has to go somewhere, or Dagster refuses the op's yield: the open views a parent pipeline reads end in the closing op too
    sinks += [x for s in snaps for v in open_views.get(s.instance_id, []) if (x := f"{handles[s.instance_id][0]}.{v}") not in sinks and len(handles[s.instance_id][1]) > 1]
    done_params = [f"t{i}" for i in range(len(sinks))]
    write_params = [f"w{i}" for i in range(len(write_handles))]
    validates = any(short(s.class_id) == "flow-datavalidator" for s in snaps) and not cyclic
    done_out = "'result': dg.Out()" + (", 'documents_valid': dg.Out(is_required=False)" if validates else "")
    done = (f"@dg.op(name={slug_ + '_done'!r}, ins={{{', '.join(f'{p!r}: dg.In()' for p in done_params + write_params)}}}, out={{{done_out}}})\n"
            f"def {slug_}_done({', '.join(['context'] + done_params + write_params)}):\n"
            f"    context.log.info('pipeline finished (converted and tested against documented behavior only; not verified equivalent to SnapLogic)')\n"
            # documents in and out of every snap this run, read back from the run's events (SnapLogic's pipeline run statistics)
            f"    md = {{'snap_documents': dg.MetadataValue.json(sl.step_documents(context, {slug_ + '__'!r}))}}\n")
    if write_params:
        # what the pipeline wrote to locations other pipelines read (they are not assets: the readers depend on this pipeline's asset)
        done += (f"    writes = [{', '.join(write_params)}]\n"
                 f"    md.update(writes=dg.MetadataValue.json(writes), written=sum(w['written'] for w in writes))\n")
    if validates:
        done += (f"    rejected = sl.step_documents(context, {slug_ + '__'!r}, 'invalid_documents')\n"
                 "    n = sum(v for views in rejected.values() for v in set(views.values()))\n"
                 "    md['invalid_documents'] = n\n")
    done += f"    yield dg.Output({len(sinks)}, output_name='result', metadata=md)\n"
    if validates:
        done += (f"    yield dg.AssetCheckResult(asset_key={[slug_]!r}, check_name='documents_valid', passed=n == 0, severity=dg.AssetCheckSeverity.ERROR,\n"
                 "                             metadata={'invalid_documents': n, 'by_snap': dg.MetadataValue.json(rejected)})\n")
    param_defaults = {p.key: p.default for p in pipe.parameters}
    desc = f"Pipeline {pipe.name or slug_!r}, migrated from SnapLogic by snaplogic-to-dagster. Converted and tested against documented behavior only."
    owners = [pipe.author.strip()] if pipe.author and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", pipe.author.strip()) else []
    group = project_group(pipe)
    src_meta = {k: v for k, v in {"migrated_from": pipe.path_id or (Path(pipe.source_path).name if pipe.source_path else None)}.items() if v}
    mod = textwrap.dedent(f'''\
        """Generated by snaplogic-to-dagster from {Path(pipe.source_path).name if pipe.source_path else 'a .slp export'}. Converted and tested against documented behavior only:
        no SnapLogic engine was available, so equivalence is NOT claimed. Ops marked TODO(SNAPLOGIC) carry an unverified assumption or fail loudly."""
        import copy
        import json
        import warnings

        import dagster as dg

        from ... import snaplogic_rt as sl

        PARAM_DEFAULTS = {json.dumps(param_defaults)!r}


        ''')
    params_cls = _params_class(slug_, param_defaults, {p.key: p.description for p in pipe.parameters if p.description})
    if params_cls:
        if "= Field(" in params_cls:
            mod = mod.replace("import dagster as dg\n", "import dagster as dg\nfrom pydantic import Field\n", 1)
        mod += params_cls + "\n\n"
    if pipe.dropped:
        mod += ("# Not converted, because SnapLogic does not run them:\n"
                + "".join(f"#   {re.sub(r'[^ -~]', '?', s.label or '')} [{short(s.class_id)}]: {why}\n" for s, why in pipe.dropped) + "\n\n")
    mod += "\n\n".join(codes) + "\n\n" + done + "\n\n"
    # kinds: the systems the pipeline touches, most used first (Dagster shows at most three). Not "snaplogic": nothing here runs on SnapLogic any more.
    tally: dict[str, int] = {}
    for k in [x.kind for v in io.values() for x in v[0]] + [v[1].kind for v in io.values() if v[1] is not None]:
        tally[k] = tally.get(k, 0) + 1
    kinds = sorted(tally, key=lambda k: (-tally[k], k))[:3]
    upstream = sorted(lin.edges.get(slug_, ()))
    cv = code_version_of(pipe)
    common = (f", owners={owners!r}" if owners else "") + ", code_version=CODE_VERSION"
    mod += f"# a hash of the .slp this module was generated from: Dagster flags the assets as changed when a re-export changes it\nCODE_VERSION = {cv!r}\n\n"
    if part_param:
        mod += (f"# Daily partitions from the date parameter {part_param!r}: each partition is one value of it (the run's partition key sets it in every op).\n"
                f"# The first partition is the parameter's default in the export: move start_date to the first day you need to backfill.\n"
                f"PARTITIONS = dg.DailyPartitionsDefinition(start_date={dp[1]!r})\n\n")
    kinds_arg = f", kinds={{{', '.join(repr(k) for k in kinds)}}}" if kinds else ""
    outs_decl = [f"{slug_!r}: dg.AssetOut(description={desc!r}{kinds_arg}{common}, metadata={src_meta!r})"]
    outs_decl += [f"{k!r}: dg.AssetOut(description={('Pipeline Execute parameter rows (one per input document) for a SnapLogic task asset; from ' + slug_)!r}{common})"
                  for k in rows_outs]
    # dagster_type Nothing: the target holds the data, so nothing goes through the IO manager (and `<pipeline>/<snap>` never collides with the pipeline's own stored output)
    outs_decl += [f"{name!r}: dg.AssetOut(key={list(key)!r}, dagster_type=dg.Nothing, kinds={{{kind!r}}}, description={('Written by pipeline ' + repr(pipe.name or slug_) + ': ' + target)!r}"
                  f"{common}, metadata={{'target': {target!r}" + "".join(f", {mk!r}: {mv!r}" for mk, mv in lm.items())
                  + (f", 'dagster/column_schema': {schema}" if schema else "") + "})" for name, (key, kind, target, _, lm, schema) in sink_outs.items()]
    ins_decl = ", ".join(f"{p!r}: dg.AssetIn(key={list(k)!r}, dagster_type=dg.Nothing)" for k, p in asset_ins.items())
    graph.append(f"    done = {slug_}_done({', '.join(sinks + write_handles)})")
    returns = [f"{slug_!r}: done.result" if validates else f"{slug_!r}: done"] + [f"{k!r}: {v}" for k, v in rows_outs.items()] + [f"{k!r}: {v[3]}" for k, v in sink_outs.items()]
    checks_arg = ""
    if validates:
        # blocking: when the Data Validator rejected documents, assets downstream of this pipeline in the same run do not materialize
        returns.append(f"{slug_ + '_documents_valid'!r}: done.documents_valid")
        checks_arg = (f", check_specs=[dg.AssetCheckSpec('documents_valid', asset={[slug_]!r}, blocking=True, "
                      "description='No document was rejected by a Data Validator snap (SnapLogic routes them to the error view)')]")
    mod += (f"@dg.graph_multi_asset(name={slug_!r}, group_name={group!r}, outs={{{', '.join(outs_decl)}}}" + (f", ins={{{ins_decl}}}" if ins_decl else "")
            + (", partitions_def=PARTITIONS" if part_param else "") + checks_arg + ")\n"
            f"def {slug_}_asset({', '.join(asset_ins.values())}):\n" + ("\n".join(graph) + "\n" if graph else "")
            + f"    return {{{', '.join(returns)}}}\n\n\n")
    sink_keys = [list(v[0]) for v in sink_outs.values()]
    if sink_keys:
        mod += ("# Non-blocking: warns when a run wrote nothing to a target (a pipeline that silently stops producing is the usual failure)\n"
                "with warnings.catch_warnings():\n    warnings.simplefilter('ignore', dg.BetaWarning)\n"
                f"    CHECKS = dg.build_metadata_bounds_checks(assets=[{', '.join(f'dg.AssetKey({k!r})' for k in sink_keys)}], metadata_key='written', "
                "min_value=1, severity=dg.AssetCheckSeverity.WARN)\n\n\n")
    resource = f"{slug_.title().replace('_', '')}Params()" if params_cls else "sl.ParamsResource(values_json=PARAM_DEFAULTS)"
    extra_defs = ""
    if on_error:
        # SnapLogic's error pipeline: runs when this pipeline fails. STOPPED until switched on in the UI.
        mod += (f"# Error pipeline: when a step of this pipeline fails, run pipeline {on_error!r} (SnapLogic's pipeline setting error_pipeline). SnapLogic also\n"
                "# passes the error to the error pipeline's parameters (error_param_table): not converted; the failed run is in the run's tags instead.\n"
                f"ON_ERROR_JOB = dg.define_asset_job({slug_ + '_error_pipeline'!r}, selection=dg.AssetSelection.assets({[on_error]!r}).required_multi_asset_neighbors())\n\n\n"
                f"@dg.run_failure_sensor(name={slug_ + '_on_failure'!r}, request_job=ON_ERROR_JOB, default_status=dg.DefaultSensorStatus.STOPPED,\n"
                f"                       description={('Runs error pipeline ' + on_error + ' when pipeline ' + slug_ + ' fails')!r})\n"
                f"def {slug_}_on_failure(context: dg.RunFailureSensorContext):\n"
                f"    if not sl.pipeline_failed(context, {slug_ + '__'!r}):\n"
                f"        return dg.SkipReason('the failed run did not run pipeline {slug_}')\n"
                f"    return dg.RunRequest(run_key=context.dagster_run.run_id, tags={{'snaplogic/failed_run': context.dagster_run.run_id, 'snaplogic/failed_pipeline': {slug_!r}}})\n\n\n")
        extra_defs = f", jobs=[ON_ERROR_JOB], sensors=[{slug_}_on_failure]"
    mod += ("@dg.definitions\ndef defs() -> dg.Definitions:\n"
            f"    return dg.Definitions(assets=[{slug_}_asset]" + (", asset_checks=CHECKS" if sink_keys else "") + extra_defs + f", resources={{{params_key!r}: {resource}}})\n")
    asset_keys = [slug_] + list(rows_outs) + ["/".join(k) for k in sink_keys]
    res = PipelineResult(pipe.name or slug_, pipe.source_path, slug_, f"defs/{slug_}/{slug_}.py", outcomes,
                         [{"key": p.key, "default": p.default, "type": p.data_type, "required": p.required} for p in pipe.parameters],
                         list(used_accounts.values()), list(pipe.warnings) + warnings_, cyclic,
                         {d for o in outcomes for d in o.pip}, [o.bridge for o in outcomes if o.bridge], externals, asset_keys, upstream,
                         dp[1] if part_param else None, on_error,
                         [{"id": s.instance_id, "label": s.label or short(s.class_id), "class": short(s.class_id), "reason": why} for s, why in pipe.dropped],
                         bool(params_cls) or not param_defaults)
    return mod, res


def project_group(pipe: Pipeline) -> str:
    """The asset group: the SnapLogic project the pipeline lived in (its export path /org/project_space/project/...), so the asset graph keeps the
    export's own grouping; "default" (Dagster's) when the export does not say."""
    parts = [p for p in (pipe.path_id or "").split("/") if p]
    return slug(parts[2], 40) if len(parts) >= 3 else "default"


def _params_class(slug_: str, defaults: dict, descriptions: dict | None = None) -> str:
    """A typed resource for the pipeline's parameters (one field per parameter, default from the .slp), so the launchpad shows them; None when a name is not
    a plain identifier (then the JSON-string ParamsResource is used)."""
    import keyword
    if not defaults:
        return ""
    reserved = {"values", "configure_at_launch", "setup_for_execution", "teardown_after_execution", "with_replaced_resource_context", "get_resource_context",
                "yield_for_execution", "process_config_and_initialize", "from_resource_context", "copy", "dict", "json", "schema"}
    if not all(k.isidentifier() and not keyword.iskeyword(k) and not k.startswith(("_", "model_")) and k not in reserved for k in defaults):
        return ""
    cls = slug_.title().replace("_", "") + "Params"
    lines = [f"class {cls}(dg.ConfigurableResource):",
             f'    """Parameters of the pipeline (defaults from the SnapLogic export); set per run in the launchpad under resources.sl_params_{slug_}.config."""']
    for k, v in defaults.items():
        d = None if v is None else str(v)
        if (descriptions or {}).get(k):
            lines.append(f"    {k}: str | None = Field(default={d!r}, description={str(descriptions[k])!r})")
        else:
            lines.append(f"    {k}: str | None = {d!r}")
    lines += ["", "    def values(self) -> dict:", "        return {" + ", ".join(f"{k!r}: self.{k}" for k in defaults) + "}"]
    return "\n".join(lines) + "\n"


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
    tasks: list[dict] = field(default_factory=list)
    task_notes: list[str] = field(default_factory=list)      # findings about task files (.slt) that belong to no converted pipeline

    def coverage(self) -> dict:
        tot = {NATIVE: 0, TODO: 0, STUB: 0, UNSUPPORTED: 0}
        for p in self.pipelines:
            for k, v in p.counts().items():
                tot[k] += v
        n = sum(tot.values()) or 1
        return {"pipelines": len(self.pipelines), "skipped": len(self.skipped), "dropped_snaps": sum(len(p.dropped) for p in self.pipelines), "snaps": sum(tot.values()), **tot,
                "native_pct": round(100 * tot[NATIVE] / n, 1), "converted_pct": round(100 * (tot[NATIVE] + tot[TODO]) / n, 1)}


# Project-wide YAML folders under defs/ (registry components shared by every pipeline); each pipeline has its own folder defs/<pipeline>/
SHARED_FOLDERS = ("resources", "external_sources", "snaplogic_tasks")


def convert_files(paths: list[Path], out_dir: Path, pkg: str = "snaplogic_project", status=None) -> ProjectResult:
    """`status`: a migration_status.Status to report each pipeline on (units = pipelines; a pipeline with a stub or unsupported snap counts as stubbed)."""
    from . import cutover
    out_dir.mkdir(parents=True, exist_ok=True)
    root = out_dir / "src" / pkg
    (root / "defs").mkdir(parents=True, exist_ok=True)
    accounts: dict[str, Account] = {}
    results: list[PipelineResult] = []
    skipped: list[dict] = []
    task_files, task_notes = [], []
    seen: set[str] = set(SHARED_FOLDERS)       # a pipeline folder never takes the name of a shared one
    loaded = []
    for p in sorted(paths):
        if Path(p).suffix.lower() == ".slt":
            try:
                task_files.append(load_task(p))
            except SlpError as e:
                skipped.append({"source": str(p), "reason": str(e)})
            continue
        try:
            pipe = load(p)
        except SlpError as e:
            skipped.append({"source": str(p), "reason": str(e)})
            continue
        if not pipe.snaps:
            skipped.append({"source": str(p), "reason": "pipeline has no snaps"})
            continue
        drop_disabled(pipe)
        if not pipe.snaps:
            skipped.append({"source": str(p), "reason": f"SnapLogic runs none of its {len(pipe.dropped)} snap(s): disabled, or fed only by a disabled one"})
            continue
        loaded.append((p, pipe))
    if status is not None:
        status.phase("convert", total=len(loaded), done=0, stubbed=0, deferred=len(skipped))
    # Pipeline Execute names its child by pipeline name (or path): a child is "in the export" when a loaded pipeline has that name or file stem
    export_names = {x for p, pipe in loaded for x in (pipe.name, Path(p).stem, slug(Path(p).stem, 48)) if x}
    slugs = []
    for p, pipe in loaded:
        base = slug(Path(p).stem, 48)
        s, n = base, 2
        while s in seen:
            s, n = f"{base}_{n}", n + 1
        seen.add(s)
        slugs.append(s)
    lin = ProjectLineage()
    for s, (p, pipe) in zip(slugs, loaded):
        lin.add(s, pipe.snaps, {p.key: p.default for p in pipe.parameters})
    by_name = {}
    for s, (p, pipe) in zip(slugs, loaded):
        for x in (pipe.name, Path(p).stem, slug(Path(p).stem, 48)):
            if x:
                by_name.setdefault(x, s)
    for s, (p, pipe) in zip(slugs, loaded):
        info = child_info(pipe, s)
        for x in (pipe.name, Path(p).stem, slug(Path(p).stem, 48)):
            if x:
                lin.children.setdefault(x, info)
    for s, (p, pipe) in zip(slugs, loaded):
        for sn in pipe.snaps:
            st = sn.settings.get("pipeline")
            if st is not None and st.expression and isinstance(st.value, str) and re.fullmatch(r"_\w+", st.value.strip()):
                st = Setting(next((q.default for q in pipe.parameters if q.key == st.value.strip()[1:]), None), False)     # as the handler resolves it
            if short(sn.class_id) not in ("flow-pipeexec", "flow-pipeloop") or st is None or st.expression or not isinstance(st.value, str) or not st.value.strip():
                continue
            child = st.value.strip().rstrip("/").rsplit("/", 1)[-1]
            target = by_name.get(child) or by_name.get(slug(child, 48))
            if target and target != s:
                lin.children.setdefault("__called__", set()).add(target)
            ins = {l.dst_view for l in pipe.links if l.dst_id == sn.instance_id}
            if target and inline_child(sn, ins, any(l.src_id == sn.instance_id for l in pipe.links)):
                lin.add_call(s, target)
    lin.finalize()
    on_error, err_warn = {}, {}
    for s, (p, pipe) in zip(slugs, loaded):
        ep = pipe.error_pipeline
        if isinstance(ep, str) and ep.strip():
            child = ep.strip().rstrip("/").rsplit("/", 1)[-1]
            target = by_name.get(child) or by_name.get(slug(child, 48))
            if target and target != s:
                on_error[s] = target
            else:
                err_warn[s] = (f"error pipeline {ep!r} is not in this export: not converted (export it too and it runs from a run-failure sensor when "
                               "this pipeline fails)")
    error_targets = set(on_error.values())
    for s, (p, pipe) in zip(slugs, loaded):
        src, res = convert_pipeline(pipe, s, accounts, export_names, lin, on_error.get(s))
        if s in err_warn:
            res.warnings.append(err_warn[s])
        d = root / "defs" / s                      # one folder per pipeline: its module, and its own YAML (schedule) beside it
        d.mkdir(exist_ok=True)
        (d / "__init__.py").write_text("", encoding="utf-8")
        (d / f"{s}.py").write_text(src, encoding="utf-8")
        results.append(res)
        if status is not None:
            c = res.coverage()
            status.advance(current=s, stubbed=1 if (c["stub"] or c["unsupported"]) else 0)
    emitted = {a.key: a for r in results for a in r.accounts}
    for key, a in emitted.items():
        d = root / "defs" / "resources" / key
        d.mkdir(parents=True, exist_ok=True)
        (d / "defs.yaml").write_text(a.yaml_doc or "", encoding="utf-8")
    for f in ("__init__.py", "defs/__init__.py"):
        (root / f).write_text("", encoding="utf-8")
    (root / "snaplogic_rt.py").write_text(RUNTIME_SOURCE, encoding="utf-8")
    (root / "definitions.py").write_text(textwrap.dedent('''\
        from pathlib import Path

        from dagster import definitions
        from dagster_community_components import defs_with_automation_rules


        @definitions
        def defs():
            # load_from_defs_folder, then the AutomationConditionApplicatorComponent rules in defs/<pipeline>/automation/defs.yaml
            return defs_with_automation_rules(str(Path(__file__)))
        '''), encoding="utf-8")
    tasks = _write_tasks(results, root)
    _write_sources(results, root)
    _write_schedules(results, root, error_targets, _tasks_by_pipeline(task_files, by_name, task_notes))
    _write_automation(results, root)
    deps = ", ".join(f'"{d}"' for d in project_deps(results, emitted, bool(tasks)))
    (out_dir / "pyproject.toml").write_text(textwrap.dedent(f'''\
        [project]
        name = "{pkg}"
        version = "0.1.0"
        requires-python = ">=3.10"
        dependencies = [{deps}]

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
    proj = ProjectResult(pkg, results, accounts, skipped, tasks, task_notes)
    manifest = manifest_of(proj)
    (out_dir / "coverage.json").write_text(json.dumps(manifest, indent=1, default=str) + "\n", encoding="utf-8")
    cutover.write_all(proj, manifest, out_dir)
    return proj


# pip requirements each emitted registry resource needs to load or to make a real call (beyond dagster-community-components itself)
COMPONENT_DEPS = {"HTTPResourceComponent": ["requests"], "MssqlResourceComponent": ["sqlalchemy>=2", "pymssql"], "RedshiftResourceComponent": ["dagster-aws", "psycopg2-binary"],
                  "SnowflakeResourceComponent": ["dagster-snowflake"], "SalesforceResourceComponent": ["requests"], "S3ResourceComponent": ["dagster-aws", "boto3"],
                  "SFTPResourceComponent": ["paramiko"]}


def project_deps(results: list[PipelineResult], emitted: dict[str, Account], has_tasks: bool = False) -> list[str]:
    """The generated project's dependencies: exactly what its code imports. dagster and the registry always; each emitted resource's packages; and the
    packages the generated ops reach through snaplogic_rt.py (boto3 for s3:// without an S3 account, sqlalchemy for SQL Server, ...). snaplogic_rt.py
    itself imports only the standard library at module level (tested)."""
    out = ["dagster>=1.11", "dagster-community-components>=0.10.237"]          # 0.10.235: insert_rows quote_identifiers, execute none_if_no_result_set (templates #267)
    extra = {d for r in results for d in r.pip}
    for a in emitted.values():
        extra.update(COMPONENT_DEPS.get(a.component or "", []))
    if has_tasks:
        extra.add("requests")                   # SnapLogicProjectComponent invokes tasks with requests
    return out + sorted(extra)


def _write_tasks(results: list[PipelineResult], root: Path) -> list[dict]:
    """One SnapLogicProjectComponent declaring a task for every Pipeline Execute child that is not in the export (defs/snaplogic_tasks/defs.yaml). A bridge
    that runs the child once per input document gets a task of its own (for_each_upstream_row over its rows asset); the others share one task per child."""
    by: dict[tuple, dict] = {}
    for r in results:
        for t in r.tasks:
            cur = by.setdefault((t["name"], t.get("rows_asset")), {**t, "deps": []})
            if t["dep"] not in cur["deps"]:
                cur["deps"].append(t["dep"])
    if not by:
        return []
    per_name: dict[str, int] = {}
    for name, _ in by:
        per_name[name] = per_name.get(name, 0) + 1
    tasks, envs = [], []
    for (name, rows), t in sorted(by.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        asset_name = t["asset_name"] if per_name[name] == 1 or not rows else slug(rows, 60) + "_task"
        task: dict[str, Any] = {"name": name}
        if t.get("project_space"):
            task.update(project_space=t["project_space"], project=t["project"], task_type="triggered")
            envs.append(None)
        else:
            task["invoke_url"] = _tmpl(t["env"])
            envs.append(t["env"])
        task.update(asset_name=asset_name, deps=sorted(t["deps"]))
        if t.get("project_path"):
            task["project_path"] = t["project_path"]
        if rows:
            task.update(for_each_upstream_row=True, upstream_asset_key=rows, max_concurrency=1, fail_fast=True)
        tasks.append(task)
    doc = {"type": "dagster_community_components.SnapLogicProjectComponent",
           "attributes": {"demo_mode": False, "org": _tmpl("SNAPLOGIC_ORG"), "auth_mode": "basic", "email_env_var": "SNAPLOGIC_EMAIL",
                          "password_env_var": "SNAPLOGIC_PASSWORD", "default_execution_mode": "poll", "group_name": "snaplogic", "tasks": tasks}}
    d = root / "defs" / "snaplogic_tasks"
    d.mkdir(exist_ok=True)
    (d / "defs.yaml").write_text("# Pipeline Execute children that are not in the export: SnapLogic still runs them, Dagster invokes them as triggered tasks and polls to a\n"
                                 "# terminal state. A task with invoke_url names a variable to copy the URL into, from the task's details page in SnapLogic (not in the\n"
                                 "# export). A task with project_space + project has its URL derived from the org, project space, project and task name (the registry's\n"
                                 "# triggered-task pattern, inferred upstream: check it, or set invoke_url). A task with for_each_upstream_row runs once per input document\n"
                                 "# of the Pipeline Execute snap, sending that document's pipeline parameters. Extra parameters for one run: run config\n"
                                 "# {ops: {<task op>: {config: {params: {name: value}}}}} (a document's own parameters win over them).\n"
                                 + yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return [{**task, "env": env} for task, env in zip(tasks, envs)]


def _write_sources(results: list[PipelineResult], root: Path) -> None:
    """What the pipelines read and no pipeline of the export writes, as external assets (registry ExternalAssetCatalogComponent): the pipelines' graphs
    depend on them, so lineage starts at the Salesforce object, table, file or endpoint rather than at the pipeline."""
    by: dict[str, dict] = {}
    for r in results:
        for e in r.externals:
            cur = by.setdefault(e["key"], {"key": e["key"], "kinds": [e["kind"]], "description": f"Read by the migrated pipelines: {e['target']}",
                                           "metadata": {"target": e["target"], **(e.get("meta") or {})}, "group_name": "external", "_by": []})
            if e["pipeline"] not in cur["_by"]:
                cur["_by"].append(e["pipeline"])
    if not by:
        return
    entries = []
    for k in sorted(by):
        e = by[k]
        e["metadata"]["read_by"] = ", ".join(sorted(e.pop("_by")))
        entries.append(e)
    d = root / "defs" / "external_sources"
    d.mkdir(exist_ok=True)
    (d / "defs.yaml").write_text("# What the converted pipelines read that no pipeline in the export writes, declared as external assets (Dagster does not run them).\n"
                                 "# Only literal locations appear here: a path or URL built by an expression is known only at run time.\n"
                                 + yaml.safe_dump({"type": "dagster_community_components.ExternalAssetCatalogComponent", "attributes": {"assets": entries}},
                                                  sort_keys=False), encoding="utf-8")


_CRON_FIELD = re.compile(r"[\d*/,\-]+|(?:(?:sun|mon|tue|wed|thu|fri|sat|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[,\-]?)+", re.I)
_OLD_ZONES = {"US/Eastern": "America/New_York", "US/East-Indiana": "America/Indiana/Indianapolis", "US/Michigan": "America/Detroit", "US/Central": "America/Chicago",
              "US/Indiana-Starke": "America/Indiana/Knox", "US/Mountain": "America/Denver", "US/Arizona": "America/Phoenix", "US/Pacific": "America/Los_Angeles",
              "US/Alaska": "America/Anchorage", "US/Aleutian": "America/Adak", "US/Hawaii": "Pacific/Honolulu", "US/Samoa": "Pacific/Pago_Pago"}


def _tasks_by_pipeline(tasks: list[Task], by_name: dict[str, str], notes: list[str]) -> dict[str, list[Task]]:
    """The export's task files (.slt) by the pipeline (slug) each one runs, matched as Pipeline Execute names a child: by the last part of the path."""
    out: dict[str, list[Task]] = {}
    for t in tasks:
        leaf = re.sub(r"\.slp$", "", (t.pipeline_path or "").strip().rstrip("/").rsplit("/", 1)[-1])
        target = (by_name.get(leaf) or by_name.get(slug(leaf, 48))) if leaf else None
        if target is None:
            notes.append(f"task {t.name!r} runs pipeline {t.pipeline_path!r}, which is not converted here: no schedule written")
            if t.has_token:
                notes.append(_token_note(t))
        else:
            out.setdefault(target, []).append(t)
    return out


def _token_note(t: Task) -> str:
    return (f"task file {Path(t.source).name} holds the task's bearer token (llfeed_token), which lets anyone run the task: it is not copied here; replace the token if "
            "the file was shared")


def _task_cron(t: Task) -> tuple[str | None, str | None]:
    """(cron, None) for a task that repeats on a cron, or (None, why there is no schedule)."""
    rep_ = t.schedule.get("repeat")
    if not isinstance(rep_, dict) or not rep_:
        return None, ("runs once (a start date with no repeat)" if t.schedule.get("start_date") else "has no schedule: a triggered or Ultra task, started by a call to its URL")
    cron = rep_.get("cron")
    if str(rep_.get("by", "")).lower() != "cron" or not isinstance(cron, dict):
        return None, f"repeats by {rep_.get('by')!r}, which is not converted (only cron)"
    parts = [str(cron.get(k) if cron.get(k) not in (None, "") else "*").replace(" ", "") for k in ("minute", "hour", "day", "month", "day_of_week")]
    if not all(_CRON_FIELD.fullmatch(p) for p in parts):
        return None, f"has a cron that is not a plain five-field one ({' '.join(parts)})"
    return " ".join(parts), None


def _task_schedule(r: PipelineResult, t: Task, cron: str, name: str) -> tuple[dict | None, list[str]]:
    """The CronScheduleComponent attributes for a task on a pipeline of its own, and what the schedule does not carry over."""
    says, rep_ = [], t.schedule["repeat"]
    zone = str(t.schedule.get("time_zone") or "").strip()
    zone = _OLD_ZONES.get(zone, zone) or "UTC"
    known = {p["key"] for p in r.params}
    given = {k: v for k, v in t.parameters.items() if v is not None}
    unknown = sorted(set(given) - known)
    if unknown:
        says.append(f"sets parameters the pipeline does not declare, not passed on: {', '.join(unknown)}")
    vals = {k: v if isinstance(v, str) else json.dumps(v) for k, v in given.items() if k in known}
    attrs: dict[str, Any] = {"schedule_name": name, "cron_expression": cron, "asset_keys": r.asset_keys, "default_status": "STOPPED", "execution_timezone": zone,
                             "description": f"Pipeline {r.name!r}, on the schedule of SnapLogic task {t.name!r}."}
    if r.partition_start:
        m, h, *rest = cron.split()
        if not (m.isdigit() and h.isdigit() and rest == ["*", "*", "*"]):
            return None, [f"runs on cron {cron!r} ({zone}), but the pipeline has daily partitions and the schedule component only runs those once a day: no schedule written; "
                          "write one that launches the partition you want"]
        attrs.pop("execution_timezone")
        attrs.update(partition_type="daily", partition_start=r.partition_start)
        if zone != "UTC":
            says.append(f"the task's timezone is {zone}, but a partitioned schedule runs in the partitions' timezone (UTC): {cron!r} is read as UTC, change the hour")
        date = date_key(r)
        if vals.pop(date, None) is not None:
            says.append(f"sets the date parameter {date!r}, which the partition sets here")
    if vals:
        cfg = vals if r.typed_params else {"values_json": json.dumps({**{p["key"]: p["default"] for p in r.params}, **vals})}
        attrs["run_config"] = {"resources": {f"sl_params_{r.slug}": {"config": cfg}}}
    if rep_.get("blackout_dates"):
        says.append(f"blackout dates {', '.join(str(d) for d in rep_['blackout_dates'])} are not applied: it runs on those days")
    ends = rep_.get("ends")
    if isinstance(ends, dict) and str(ends.get("when", "never")).lower() != "never":
        says.append(f"its end ({', '.join(f'{k}: {v}' for k, v in ends.items())}) is not applied")
    if rep_.get("every") not in (None, 1, "1"):
        says.append(f"'every {rep_['every']}' is not applied")
    if re.search(r"\d", cron.split()[4]):
        says.append(f"its day of week {cron.split()[4]!r} is a number: Dagster reads 0 as Sunday; check that SnapLogic does too")
    if not t.enabled:
        says.append("it is disabled in SnapLogic: leave the schedule off")
    return attrs, says


def date_key(r: PipelineResult) -> str | None:
    """The parameter that names the day of a partitioned pipeline (its default is the first partition)."""
    return next((p["key"] for p in r.params if str(p["default"]) == r.partition_start and _DATE_NAME.search(p["key"])), None)


def _write_schedules(results: list[PipelineResult], root: Path, error_targets: set | None = None, tasks: dict[str, list[Task]] | None = None) -> None:
    """Stopped schedules (registry CronScheduleComponent) for ROOT pipelines (those no other pipeline feeds; the others run on an automation condition), each
    selecting every asset its pipeline's graph materializes. A task file (.slt) in the export gives the cron, timezone and parameters: one schedule per task that
    repeats. A pipeline whose tasks do not repeat gets none. With no task file the schedule is a placeholder to correct before turning it on."""
    for r in results:
        mine = (tasks or {}).get(r.slug, [])
        for t in mine:
            if t.has_token:
                r.warnings.append(_token_note(t))
            if t.notifies:
                r.warnings.append(f"task {t.name!r} sends notifications (" + ", ".join(t.notifies) + "): make them Dagster alerts")
        crons = [(t, *_task_cron(t)) for t in mine]
        timed = [(t, cron) for t, cron, why in crons if cron]
        for t, cron, why in crons:
            if why:
                own = {k for k, v in t.parameters.items() if v is not None}
                r.warnings.append(f"task {t.name!r} {why}: no schedule written" + (f"; it sets parameters {', '.join(sorted(own))}: pass them when you start the run" if own else ""))
        other = ("runs when its upstream pipelines update (automation condition)" if r.upstream else
                 "runs when the pipeline it handles errors for fails" if r.slug in (error_targets or ()) else None)
        if other:
            for t, cron in timed:
                zone = t.schedule.get("time_zone") or "UTC"
                r.warnings.append(f"task {t.name!r} runs this pipeline on cron {cron!r} ({zone}); here it {other}, so no schedule is written")
            continue
        d = root / "defs" / r.slug
        if mine:
            for t, cron in timed:
                sub = "schedule" if len(timed) == 1 else "schedule_" + slug(t.name, 40)
                n = 2
                while (d / sub).exists():
                    sub, n = f"schedule_{slug(t.name, 40)}_{n}", n + 1
                attrs, says = _task_schedule(r, t, cron, f"{r.slug}_{sub}")
                r.warnings += [f"task {t.name!r}: {x}" for x in says]
                if attrs is None:
                    continue
                (d / sub).mkdir(parents=True)
                r.schedules.append({"name": attrs["schedule_name"], "task": t.name, "cron": cron, "timezone": attrs.get("execution_timezone", "UTC")})
                (d / sub / "defs.yaml").write_text(
                    f"# From SnapLogic task {re.sub(r'[^ -~]', '?', t.name)!r} ({Path(t.source).name}). STOPPED: stop the SnapLogic task first, then switch this on in the UI\n"
                    "# (or set default_status: RUNNING).\n" + "".join("# Not carried over: " + re.sub(r"[^ -~]", "?", x) + "\n" for x in says)
                    + yaml.safe_dump({"type": "dagster_community_components.CronScheduleComponent", "attributes": attrs}, sort_keys=False), encoding="utf-8")
            continue
        d = d / "schedule"
        d.mkdir(parents=True, exist_ok=True)
        doc = {"type": "dagster_community_components.CronScheduleComponent",
               "attributes": {"schedule_name": f"{r.slug}_schedule", "cron_expression": "0 0 * * *", "asset_keys": r.asset_keys, "default_status": "STOPPED",
                              "description": f"Pipeline {r.name!r}. PLACEHOLDER cron: copy the schedule of the SnapLogic task that runs this pipeline "
                                             "(not in the export) before turning this on."}}
        if r.partition_start:
            # partitioned (a date parameter): each tick runs the latest finished day's partition
            doc["attributes"].update(partition_type="daily", partition_start=r.partition_start)
        (d / "defs.yaml").write_text("# STOPPED, with a placeholder cron (daily at midnight): the SnapLogic task that runs this pipeline is not in the export (a .slt file).\n"
                                     "# Set cron_expression to that task's schedule, then switch the schedule on in the UI (or set default_status: RUNNING).\n"
                                     + yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _write_automation(results: list[PipelineResult], root: Path) -> None:
    """One registry AutomationConditionApplicatorComponent rule per pipeline that another pipeline feeds (defs/<pipeline>/automation/defs.yaml): eager, so it
    runs when an upstream pipeline's asset updates, instead of on a schedule. allow_selection: only the upstream pipelines are waited on, so a source no
    pipeline writes (an external asset, never materialized here) does not hold it back (a plain eager() waits on it forever)."""
    for r in results:
        if not r.upstream:
            continue
        d = root / "defs" / r.slug / "automation"
        d.mkdir(parents=True, exist_ok=True)
        rule = {"name": f"{r.slug}_runs_after_upstream", "selection": " or ".join(f"key:{k}" for k in r.asset_keys), "preset": "eager",
                "allow_selection": " or ".join(f"key:{u}" for u in r.upstream)}
        doc = {"type": "dagster_community_components.AutomationConditionApplicatorComponent", "attributes": {"rules": [rule]}}
        (d / "defs.yaml").write_text(f"# Pipeline {r.name!r} runs when pipeline(s) {', '.join(r.upstream)} update (eager), instead of on a schedule. allow_selection:\n"
                                     "# only those pipelines are waited on, so a source no pipeline writes (never materialized) does not hold it back.\n"
                                     "# Applied by defs_with_automation_rules in definitions.py; needs the automation condition sensor on in the UI.\n"
                                     + yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def manifest_of(proj: ProjectResult) -> dict:
    return {"label": "converted and tested against documented behavior only; no SnapLogic engine was available, equivalence is not claimed",
            "total": proj.coverage(), "skipped": proj.skipped, "task_notes": proj.task_notes,
            "pipelines": {r.slug: {"name": r.name, "source": r.source, "module": r.module, "coverage": r.coverage(), "cyclic": r.cyclic,
                                   "snaps": [{"id": o.instance_id, "label": o.label, "class": short(o.class_id), "status": o.status, "notes": o.notes,
                                              "todos": o.todos, "component": o.component} for o in r.outcomes],
                                   "dropped": r.dropped, "schedules": r.schedules,
                                   "parameters": r.params, "warnings": r.warnings} for r in proj.pipelines}}
