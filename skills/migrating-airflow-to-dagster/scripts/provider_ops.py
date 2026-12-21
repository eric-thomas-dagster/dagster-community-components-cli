"""Provider operators that convert_ir.py translates to calls into Dagster integration libraries or plain Python.

Each handler maps one family of Airflow provider operators. A handler has three parts:

    check(t)         -> (stubs, degraded)   pure on the IR: reasons the task must be a loud stub, and differences to state in the report
    build(t, ex)     -> Prov                the Python statement for the asset body; `ex(value)` renders a value (templates, XComs) as source
    template_values(t)                      what Airflow renders as templates, so convert_ir.py can check the Jinja it contains

Connections are never copied. A connection becomes either environment variables named after the Airflow connection id (read when
the step runs: HTTP, SQL, SMTP, Slack webhook) or an integration resource in resources.py whose credentials are `dg.EnvVar`s of
the same naming scheme (dbt Cloud, Airbyte, Fivetran, Databricks). The names are listed per connection in the report.

The runtime helpers the generated code calls are in PROVIDER_RUNTIME, which convert_ir.py appends to the generated `runtime.py`.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Prov:
    stmt: str                                    # source of the body (a `return ...` line when the operator pushes a value)
    kind: str                                    # key of KINDS
    conn: str | None = None                      # the Airflow connection id this uses
    resource: bool = False                       # True: the body reads `context.resources.<conn>` (an integration resource in resources.py)
    kinds_tag: str = "python"                    # the Dagster asset kind shown in the catalog
    degraded: list[str] = field(default_factory=list)
    check: str | None = None                     # a registry sensor plan: its poke expression alone


def envname(conn_id: str) -> str:
    return re.sub(r"\W", "_", conn_id).upper()


UNVERIFIED = ("UNVERIFIED against a live {what}: the call and its arguments were checked against the real library (its signature, and where noted its client run against a local fake of the service) "
              "or a recording fake, not against a real {what}")


_TRACK: set[str] | None = None            # while set, every key a shim reads through `_a` is recorded here (see `unconsumed_args`)


class _Seen(dict):
    """The merged arguments of a task; records each key read (`get`, `[]`, `in`) into the active tracking set."""

    def get(self, key: Any, default: Any = None) -> Any:
        if _TRACK is not None:
            _TRACK.add(key)
        return super().get(key, default)

    def __getitem__(self, key: Any) -> Any:
        if _TRACK is not None:
            _TRACK.add(key)
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        if _TRACK is not None:
            _TRACK.add(key)                                  # type: ignore[arg-type]
        return super().__contains__(key)


def _a(t: dict[str, Any]) -> dict[str, Any]:
    """Constructor arguments and template fields together (the same value appears in both for template fields)."""
    return _Seen({**(t.get("args") or {}), **(t.get("template_fields") or {})})


def _empty(v: Any) -> bool:
    return v in (None, False, "", [], {}) or (isinstance(v, str) and not v.strip())


def _plain_dict(v: Any) -> bool:
    return isinstance(v, dict) and not ({"repr", "xcom_from"} & set(v))


def k8s_obj(v: Any) -> Any:
    """A Kubernetes model object the IR could only record as its repr (`{'repr': "{'name': 'MODE', 'value': 'full', 'value_from': None}"}`):
    the repr is the object's dict, so read it back as one and drop the unset fields. Anything that does not read back as a dict or list is refused."""
    if isinstance(v, list):
        return [k8s_obj(x) for x in v]
    if isinstance(v, dict) and set(v) == {"repr"}:
        try:
            parsed = ast.literal_eval(v["repr"])
        except (ValueError, SyntaxError):
            raise ValueError(f"a Kubernetes object that cannot be read back ({v['repr'][:60]!r})")
        return k8s_obj(parsed)
    if isinstance(v, dict):
        return {k: k8s_obj(x) for k, x in v.items() if x is not None}
    return v


# ---------------------------------------------------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------------------------------------------------
HTTP_OPTIONS = {"timeout", "verify", "check_response", "allow_redirects"}
HTTP_OPS = {"HttpOperator", "SimpleHttpOperator", "HttpSensor"}



_CHECK_NAMES = {"json", "re", "datetime", "math"}
_CHECK_ATTRS = {"json": {"loads", "dumps", "JSONDecodeError"},
                "re": {"match", "search", "fullmatch", "findall", "finditer", "sub", "subn", "split", "compile", "escape", "error", "IGNORECASE", "I", "MULTILINE", "M", "DOTALL", "S", "VERBOSE", "X", "ASCII", "A"},
                "datetime": {"datetime", "date", "time", "timedelta", "timezone", "UTC"},
                "math": {n for n in dir(__import__("math")) if not n.startswith("_")}}      # the attributes a carried check may use on each module; any other is a way to `os` / `sys` / `open`
# Builtins a carried `response_check` / `response_filter` may NOT use: the converter would otherwise embed code that runs a program, reads a file or reaches back into the interpreter (`__import__('os')`, `open`, `eval`,
# `getattr(x, '__class__')`). Such a function stays a loud stub. The same set is removed from the builtins the carried source runs with (`_run_carried_check` in the runtime).
_CARRIED_DENY = ("__import__", "breakpoint", "compile", "delattr", "eval", "exec", "exit", "getattr", "globals", "help", "input", "locals", "memoryview", "open", "quit", "setattr", "vars", "__builtins__", "__loader__", "__spec__")


def _carriable_check(t: dict[str, Any], key: str = "response_check") -> dict[str, Any] | None:
    """An HttpSensor `response_check` the converter can carry: its source is known, it takes the response (one parameter, `response`, plus an optional `**kwargs`/context), has no closure, and every name it reads is a
    builtin, a parameter or a local, or one of `json` / `re` / `datetime` / `math` (the step imports those). Anything else (a helper from the DAG file, a Variable read) stays a stub: it needs the DAG's own code."""
    info = (t.get("callable_arg_info") or {}).get(key)
    if not info or not info.get("source") or info.get("closure"):
        return None
    import ast
    import builtins
    try:
        tree = ast.parse(info["source"])
    except SyntaxError:
        return None
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef)), None)
    if fn is None or not fn.args.args:
        return None
    known = {a.arg for a in fn.args.args + fn.args.kwonlyargs} | ({fn.args.kwarg.arg} if fn.args.kwarg else set()) | ({fn.args.vararg.arg} if fn.args.vararg else set())
    for n in ast.walk(fn):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            known.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.Lambda)) and n is not fn:
            known |= {a.arg for a in n.args.args}
        elif isinstance(n, ast.ExceptHandler) and n.name:
            known.add(n.name)
        elif isinstance(n, ast.comprehension):
            for m in ast.walk(n.target):
                if isinstance(m, ast.Name):
                    known.add(m.id)
    free = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)} - known - (set(dir(builtins)) - set(_CARRIED_DENY)) - _CHECK_NAMES
    if any(isinstance(n, ast.Attribute) and n.attr.startswith("__") for n in ast.walk(fn)) or any(isinstance(n, ast.Name) and n.id in _CARRIED_DENY for n in ast.walk(fn)):
        return None                                                                    # dunder attribute access or a denied builtin, even when it is shadowed by a local: not carried
    if any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in ast.walk(fn)):
        return None                                                                    # the runtime has no `__import__`: an import in the check would fail on every run, so it is a visible stub instead
    via_attr = {id(n.value) for n in ast.walk(fn) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
    for n in ast.walk(fn):
        if isinstance(n, ast.Name) and n.id in _CHECK_NAMES and isinstance(n.ctx, ast.Load) and n.id not in known and id(n) not in via_attr:
            return None                                                                # a module handed around (`x = re`) could reach `os` through its attributes
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in _CHECK_NAMES and n.value.id not in known and n.attr not in _CHECK_ATTRS[n.value.id]:
            return None                                                                # `re.enum.sys`, `json.codecs.open`: only the module's own functions are carried
    return None if free else {"source": info["source"], "name": fn.name}


def _http_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a, ca = _a(t), t.get("callable_args") or {}
    stubs: list[str] = []
    for k in ("response_check", "response_filter", "pagination_function"):
        if k in ca:
            if k == "response_check" and t["type"] == "HttpSensor" and _carriable_check(t) is not None:
                continue                                    # carried: the function's source runs on the response in `http_poke`
            if k == "response_filter" and t["type"] != "HttpSensor" and _carriable_check(t, k) is not None:
                continue                                    # carried: `http_run` returns response_filter(response)
            stubs.append(f"{k} is a function ({ca[k]}); the converter does not carry it into the step")
    if not _empty(a.get("auth_type")):
        stubs.append("auth_type is set (the connection's login and password are not applied through it here)")
    if not _empty(a.get("request_kwargs")):
        stubs.append("request_kwargs is set")
    if not _empty(a.get("retry_args")):
        stubs.append("retry_args is set (tenacity retries on the request)")
    opts = a.get("extra_options") or {}
    if not isinstance(opts, dict) or set(opts) - HTTP_OPTIONS:
        stubs.append(f"extra_options {sorted(set(opts) - HTTP_OPTIONS) if isinstance(opts, dict) else opts!r} are not carried (supported: {sorted(HTTP_OPTIONS)})")
    if not isinstance(a.get("method") or "GET", str):
        stubs.append("method is not a string")
    deg: list[str] = []
    if a.get("deferrable"):
        deg.append("deferrable=True is ignored: the request runs inside the step")
    return stubs, deg


def _http_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a = _a(t)
    conn = a.get("http_conn_id") or "http_default"
    opts = a.get("extra_options") or {}
    common = f"{conn!r}, {(a.get('method') or ('GET' if t['type'] == 'HttpSensor' else 'POST'))!r}, {ex(a.get('endpoint'))}"
    if t["type"] == "HttpSensor":
        codes = [str(c) for c in (a.get("response_error_codes_allowlist") or [])]
        chk = _carriable_check(t) if "response_check" in (t.get("callable_args") or {}) else None
        call = (f"http_poke({common}, {ex(a.get('request_params'))}, {ex(a.get('headers'))}, {opts!r}, {codes!r}" + (f", response_check_src={chk['source']!r}, response_check_name={chk['name']!r}" if chk else "") + ")")
        return Prov(call, "http", conn)
    flt = _carriable_check(t, "response_filter") if "response_filter" in (t.get("callable_args") or {}) else None
    call = (f"http_run(context, {common}, {ex(a.get('data'))}, {ex(a.get('headers'))}, {opts!r}, {bool(a.get('log_response'))!r}"
            + (f", response_filter_src={flt['source']!r}, response_filter_name={flt['name']!r}" if flt else "") + ")")
    return Prov("return " + call, "http", conn, kinds_tag="http")


# ---------------------------------------------------------------------------------------------------------------------
# SQL on databases other than Snowflake
# ---------------------------------------------------------------------------------------------------------------------
SQL_OPS = {"SQLExecuteQueryOperator", "PostgresOperator", "MySqlOperator", "MsSqlOperator", "SqliteOperator"}
SQL_CONN_ARGS = ("conn_id", "postgres_conn_id", "mysql_conn_id", "mssql_conn_id", "sqlite_conn_id")


def sql_conn(t: dict[str, Any]) -> str:
    a = _a(t)
    for k in SQL_CONN_ARGS:
        if a.get(k):
            return a[k]
    return {"PostgresOperator": "postgres_default", "MySqlOperator": "mysql_default", "MsSqlOperator": "mssql_default",
            "SqliteOperator": "sqlite_default"}.get(t.get("orig_type") or t["type"], "sql_default")


def sql_text(t: dict[str, Any]) -> Any:
    raw = _a(t).get("sql")                      # read even when a template file holds the text, so the consumed / ignored table counts `sql` as carried
    return (t.get("template_files") or {}).get("sql") or raw


def _sql_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a, ca = _a(t), t.get("callable_args") or {}
    stubs: list[str] = []
    sql = sql_text(t)
    if not (isinstance(sql, str) or (isinstance(sql, list) and all(isinstance(x, str) for x in sql))):
        stubs.append("sql is not a string or a list of strings")
    if "handler" in ca and not ca["handler"].endswith("fetch_all_handler"):
        stubs.append(f"handler {ca['handler']} changes what the step returns")
    if not _empty(a.get("output_processor")) or "output_processor" in ca:
        stubs.append("output_processor is set")
    if not _empty(a.get("database")):
        stubs.append(f"database={a['database']!r} overrides the connection's database (put it in the connection URL instead)")
    if not _empty(a.get("hook_params")):
        stubs.append("hook_params is set")
    if a.get("return_last") is False and isinstance(sql, list) and len(sql) > 1:
        stubs.append("return_last=False returns every statement's result")
    if not isinstance(a.get("parameters"), (dict, list, type(None))):
        stubs.append("parameters is not a dict or a list")
    return stubs, []


def _sql_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a, conn = _a(t), sql_conn(t)
    sql = sql_text(t)
    stmts = [sql] if isinstance(sql, str) else sql
    call = (f"sql_run(context, {conn!r}, {ex(stmts)}, {ex(a.get('parameters'))}, autocommit={bool(a.get('autocommit'))!r}, "
            f"split={bool(a.get('split_statements'))!r})")
    return Prov("return " + call, "sql", conn, kinds_tag="sql")


# ---------------------------------------------------------------------------------------------------------------------
# Kubernetes pods
# ---------------------------------------------------------------------------------------------------------------------
K8S_REFUSED = ("secrets", "ports", "init_containers", "full_pod_spec", "pod_template_file", "pod_template_dict", "hostnetwork", "host_aliases", "dns_config",
               "dnspolicy", "hostname", "subdomain", "schedulername", "pod_runtime_info_envs", "termination_grace_period", "container_security_context",
               "security_context", "priority_class_name", "skip_on_exit_code", "callbacks", "progress_callback")


def _k8s_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a = _a(t)
    stubs: list[str] = []
    for k in K8S_REFUSED:
        if not _empty(a.get(k)):
            stubs.append(f"{k} is set and has no counterpart in the converted step (execute_k8s_job)")
    if a.get("do_xcom_push"):
        stubs.append("do_xcom_push=True reads /airflow/xcom/return.json from a sidecar, which the converted step does not do")
    if not isinstance(a.get("image"), str):
        stubs.append("image is not a string")
    for k in ("env_vars", "image_pull_secrets", "volumes", "volume_mounts", "container_resources", "env_from", "tolerations", "affinity"):
        try:
            k8s_obj(a.get(k))
        except ValueError as e:
            stubs.append(f"{k}: {e}")
    try:
        for e in _env_list(a.get("env_vars")):
            if "value_from" in e:
                stubs.append(f"env var {e.get('name')!r} reads from a secret, config map or field reference (value_from), which is not carried")
    except ValueError as e:
        stubs.append(str(e))
    deg = [UNVERIFIED.format(what="Kubernetes cluster")]
    deg.append("a Job that succeeds is left in the cluster (with its pod): execute_k8s_job does not delete it, as the operator's on_finish_action would; "
               "clean up with a TTL on the Job or a cluster policy")
    if a.get("on_finish_action") in ("keep_pod", "delete_succeeded_pod"):
        deg.append(f"on_finish_action={a['on_finish_action']!r}: failed Jobs are kept for inspection, as the operator keeps them")
    if a.get("get_logs") is False:
        deg.append("get_logs=False: execute_k8s_job always streams the pod logs into the run log")
    if a.get("in_cluster") is None and not a.get("config_file"):
        deg.append("neither in_cluster nor config_file is set: the default kubeconfig is used (Airflow falls back to in-cluster config when there is none)")
    if a.get("kubernetes_conn_id") not in (None, "kubernetes_default"):
        deg.append(f"kubernetes_conn_id={a['kubernetes_conn_id']!r}: the cluster comes from in_cluster/config_file/cluster_context or the default kubeconfig, not from that connection")
    if a.get("startup_timeout_seconds") not in (None, 120):
        deg.append(f"startup_timeout_seconds={a['startup_timeout_seconds']} is not applied")
    if a.get("active_deadline_seconds"):
        deg.append("active_deadline_seconds is applied as the step's wait timeout, not as the pod's own deadline")
    return stubs, deg


def _env_list(v: Any) -> list[dict[str, Any]]:
    """Env vars as a list of {name, value} (or {name, value_from}); Airflow keeps either a dict or a list of V1EnvVar."""
    v = k8s_obj(v)
    if not v:
        return []
    if isinstance(v, dict):
        return [{"name": k, "value": x} for k, x in v.items()]
    out: list[dict[str, Any]] = []
    for e in v:
        if not isinstance(e, dict) or "name" not in e:
            raise ValueError(f"env var {e!r} is not a name and value")
        out.append({k: x for k, x in e.items() if x is not None})
    return out


def _k8s_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a = _a(t)
    env = [(e["name"], e.get("value", "")) for e in _env_list(a.get("env_vars"))]
    pull = [(x["name"] if isinstance(x, dict) else x) for x in (k8s_obj(a.get("image_pull_secrets")) or [])]
    env_from = k8s_obj(a.get("env_from")) or []
    cfg = [e["config_map_ref"]["name"] for e in env_from if e.get("config_map_ref")] + list(a.get("configmaps") or [])
    sec = [e["secret_ref"]["name"] for e in env_from if e.get("secret_ref")]
    pod_spec = {k: k8s_obj(a.get(k)) for k in ("node_selector", "tolerations", "affinity") if not _empty(k8s_obj(a.get(k)))}
    kw = {
        "image": ex(a.get("image")), "command": ex(a.get("cmds") or None), "args": ex(a.get("arguments") or None), "namespace": ex(a.get("namespace") or None),
        "env_vars": ("[" + ", ".join(f"{n!r} + '=' + str({ex(v)})" for n, v in env) + "]") if env else "None",
        "image_pull_policy": repr(a.get("image_pull_policy") or None), "image_pull_secrets": repr([{"name": n} for n in pull] or None),
        "service_account_name": repr(a.get("service_account_name") or None), "env_config_maps": repr(cfg or None), "env_secrets": repr(sec or None),
        "volumes": repr(k8s_obj(a.get("volumes")) or None), "volume_mounts": repr(k8s_obj(a.get("volume_mounts")) or None),
        "labels": ex(a.get("labels") or None), "resources": repr(k8s_obj(a.get("container_resources")) or None),
        "pod_spec_config": repr(pod_spec or None),
        "load_incluster_config": repr(bool(a.get("in_cluster"))), "kubeconfig_file": repr(a.get("config_file") or None),
        "kube_context": repr(a.get("cluster_context") or None),
        "timeout": repr(int(a["active_deadline_seconds"]) if a.get("active_deadline_seconds") else None),
        "delete_failed_k8s_jobs": repr(a.get("on_finish_action") in (None, "delete_pod")),
    }
    return Prov("k8s_pod_run(context, " + ", ".join(f"{k}={v}" for k, v in kw.items()) + ")", "k8s", None, kinds_tag="kubernetes")


# ---------------------------------------------------------------------------------------------------------------------
# Email and Slack
# ---------------------------------------------------------------------------------------------------------------------
EMAIL_OPS = {"EmailOperator"}


def _email_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a = _a(t)
    stubs = []
    html = (t.get("template_files") or {}).get("html_content") or a.get("html_content")
    if not isinstance(html, str):
        stubs.append("html_content is not a string")
    if not _empty(a.get("files")) and not isinstance(a.get("files"), list):
        stubs.append("files is not a list")
    if not _empty(a.get("custom_headers")) and not _plain_dict(a.get("custom_headers")):
        stubs.append("custom_headers is not a plain dict")
    return stubs, []


def _email_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a = _a(t)
    conn = a.get("conn_id") or "smtp_default"
    html = (t.get("template_files") or {}).get("html_content") or a.get("html_content")
    call = (f"send_email(context, {conn!r}, {ex(a.get('to'))}, {ex(a.get('subject'))}, {ex(html)}, {ex(a.get('files') or None)}, {ex(a.get('cc'))}, "
            f"{ex(a.get('bcc'))}, {ex(a.get('from_email'))}, {a.get('mime_subtype') or 'mixed'!r}, {a.get('mime_charset') or 'utf-8'!r}, {ex(a.get('custom_headers') or None)})")
    return Prov(call, "smtp", conn, kinds_tag="email")


SLACK_OPS = {"SlackWebhookOperator"}


def _slack_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a = _a(t)
    stubs = []
    if not _empty(a.get("proxy")):
        stubs.append("proxy is set")
    for k in ("blocks", "attachments"):
        if not _empty(a.get(k)) and not isinstance(a.get(k), (list, dict)):
            stubs.append(f"{k} is not plain JSON")
    return stubs, []


def _slack_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a = _a(t)
    conn = a.get("slack_webhook_conn_id") or "slack_default"
    payload = {"text": a.get("message"), "channel": a.get("channel"), "username": a.get("username"), "icon_emoji": a.get("icon_emoji"),
               "icon_url": a.get("icon_url"), "attachments": a.get("attachments"), "blocks": a.get("blocks")}
    payload = {k: v for k, v in payload.items() if v is not None}
    return Prov(f"slack_webhook_post(context, {conn!r}, {ex(payload)}, {a.get('timeout')!r})", "slack", conn, kinds_tag="slack")


# ---------------------------------------------------------------------------------------------------------------------
# Services with a Dagster integration library
# ---------------------------------------------------------------------------------------------------------------------
def _dbt_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a = _a(t)
    stubs = [f"{k}=True is not supported" for k in ("reuse_existing_run", "retry_from_failure") if a.get(k)]
    deg = [UNVERIFIED.format(what="dbt Cloud account")]
    if a.get("account_id"):
        deg.append("account_id is taken from the connection's environment variable (<CONN>_ACCOUNT_ID), not from the operator argument")
    if a.get("deferrable"):
        deg.append("deferrable=True is ignored: the step polls")
    return stubs, deg


def _dbt_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a = _a(t)
    conn = a.get("dbt_cloud_conn_id") or "dbt_cloud_default"
    extra = a.get("additional_run_config") or {}
    wait = a.get("wait_for_termination", True)
    call = (f"dbt_cloud_run(context, getattr(context.resources, {conn!r}), {ex(a.get('job_id'))}, {ex(a.get('trigger_reason'))}, {ex(a.get('steps_override'))}, "
            f"{ex(a.get('schema_override'))}, {ex(extra)}, wait={bool(wait)!r}, poll_interval={float(a.get('check_interval') or 60)!r}, "
            f"poll_timeout={float(a.get('timeout') or 604800)!r})")
    return Prov("return " + call, "dbt_cloud", conn, resource=True, kinds_tag="dbt", degraded=[])


def _airbyte_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a = _a(t)
    deg = [UNVERIFIED.format(what="Airbyte server")]
    if a.get("deferrable"):
        deg.append("deferrable=True is ignored: the step polls")
    return [], deg


def _airbyte_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a = _a(t)
    conn = a.get("airbyte_conn_id") or "airbyte_default"
    call = (f"airbyte_sync(context, getattr(context.resources, {conn!r}), {ex(a.get('connection_id'))}, wait={not a.get('asynchronous')!r}, "
            f"poll_interval={float(a.get('wait_seconds') or 3)!r}, poll_timeout={float(a.get('timeout') or 3600)!r})")
    return Prov("return " + call, "airbyte", conn, resource=True, kinds_tag="airbyte")


def _fivetran_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a = _a(t)
    stubs = []
    if a.get("schedule_type") not in (None, "manual"):
        stubs.append(f"schedule_type={a['schedule_type']!r} (only the default, manual, is converted)")
    return stubs, [UNVERIFIED.format(what="Fivetran account")]


def _fivetran_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a = _a(t)
    conn = a.get("fivetran_conn_id") or "fivetran"
    call = (f"fivetran_sync(context, getattr(context.resources, {conn!r}), {ex(a.get('connector_id'))}, "
            f"poll_interval={float(a.get('poll_frequency') or 15)!r}, poll_timeout={a.get('timeout_seconds')!r})")
    return Prov("return " + call, "fivetran", conn, resource=True, kinds_tag="fivetran")


DBX_RUN_NOW_KEYS = ("job_id", "job_name", "notebook_params", "python_params", "jar_params", "spark_submit_params", "python_named_params", "job_parameters", "idempotency_token", "dbt_commands")
DBX_SUBMIT_TASK_KEYS = ("notebook_task", "spark_jar_task", "spark_python_task", "spark_submit_task", "pipeline_task", "python_wheel_task", "dbt_task", "new_cluster", "existing_cluster_id",
                        "libraries")
DBX_SUBMIT_TOP_KEYS = ("tasks", "run_name", "timeout_seconds", "idempotency_token", "access_control_list", "git_source", "email_notifications", "notification_settings",
                       "webhook_notifications", "health", "queue", "run_as", "budget_policy_id", "environments", "job_clusters")


def dbx_body(t: dict[str, Any]) -> dict[str, Any]:
    """The JSON body Airflow sends for a Databricks operator. Airflow's constructor copies each named argument (`job_id=`, `notebook_task=`, `new_cluster=`, ...) into `json`, the named
    argument winning over a key of the same name in `json`; a runtime IR already holds the merged `json`, a static IR holds the named arguments separately, so merge them the same way.
    DatabricksNotebookOperator / DatabricksTaskOperator build a one-task runs/submit body from their own arguments."""
    a = _a(t)
    body = dict(a.get("json") or {}) if _plain_dict(a.get("json") or {}) else {}
    ty = t["type"]
    if ty == "DatabricksRunNowOperator":
        for k in DBX_RUN_NOW_KEYS:
            if not _empty(a.get(k)):
                body[k] = a[k]
    elif ty == "DatabricksSubmitRunOperator":
        task = {k: body.pop(k) for k in list(body) if k in DBX_SUBMIT_TASK_KEYS}
        for k in DBX_SUBMIT_TASK_KEYS:
            if not _empty(a.get(k)):
                task[k] = a[k]
        for k in DBX_SUBMIT_TOP_KEYS:
            if not _empty(a.get(k)):
                body[k] = a[k]
        if task and not body.get("tasks"):                    # the single-task form; jobs/runs/submit 2.1 takes it as one entry of `tasks`
            rn = str(body.get("run_name") or t["task_id"])
            body["tasks"] = [{"task_key": rn if re.fullmatch(r"[\w\-]{1,100}", rn) else re.sub(r"[^\w\-]", "_", t["task_id"])[:100], **task}]
        elif task:
            body["_conflict"] = sorted(task)
        body.setdefault("run_name", t["task_id"])
    elif ty in ("DatabricksNotebookOperator", "DatabricksTaskOperator"):
        key = re.sub(r"[^\w\-]", "_", t["task_id"])[:100]
        if ty == "DatabricksNotebookOperator":
            nb = {"notebook_path": a.get("notebook_path"), "source": a.get("source") or "WORKSPACE"}
            if not _empty(a.get("notebook_params")):
                nb["base_parameters"] = a["notebook_params"]
            task = {"task_key": key, "notebook_task": nb}
            if not _empty(a.get("notebook_packages")):
                task["libraries"] = a["notebook_packages"]
        else:
            task = {"task_key": key, **dict(a.get("task_config") or {})}
        for k in ("new_cluster", "existing_cluster_id"):
            if not _empty(a.get(k)):
                task[k] = a[k]
        if not _empty(a.get("execution_timeout_s")):
            task["timeout_seconds"] = int(a["execution_timeout_s"])
        body = {"run_name": t["task_id"], "tasks": [task]}
    return body


def _dbx_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a = _a(t)
    stubs = []
    if not _plain_dict(a.get("json") or {}):
        stubs.append("json is not a plain dict")
        return stubs, []
    body = dbx_body(t)
    ty = t["type"]
    if ty == "DatabricksRunNowOperator":
        if body.get("job_name") and not body.get("job_id"):
            stubs.append("job_name needs a lookup of the job id, which the Python output does not do (use job_id, or --output components: databricks_jobs_resource looks the name up)")
        elif not body.get("job_id"):
            stubs.append("no job_id")
    elif ty == "DatabricksSubmitRunOperator":
        if body.get("_conflict"):
            stubs.append(f"both `tasks` and single-task fields {body['_conflict']} are set")
        elif not body.get("tasks"):
            stubs.append("no task to submit (no notebook_task, spark_*_task, pipeline_task, ... and no tasks)")
    elif ty == "DatabricksNotebookOperator":
        if _empty(a.get("notebook_path")):
            stubs.append("no notebook_path")
        if not _empty(a.get("job_cluster_key")) or (_empty(a.get("new_cluster")) and _empty(a.get("existing_cluster_id"))):
            stubs.append("the notebook runs on a job cluster of a DatabricksWorkflowTaskGroup (job_cluster_key, or no cluster of its own): the group is one Databricks job; "
                         "convert the group as one DatabricksRunNowOperator-style step, or rewrite it with PipesDatabricksClient (reference/databricks.md)")
    elif ty == "DatabricksTaskOperator":
        if not _plain_dict(a.get("task_config") or {}) or not a.get("task_config"):
            stubs.append("task_config is not a plain dict")
        if not _empty(a.get("job_cluster_key")):
            stubs.append("job_cluster_key: the task runs on a DatabricksWorkflowTaskGroup job cluster (reference/databricks.md)")
    for k in ("repair_run", "cancel_previous_runs"):
        if a.get(k):
            stubs.append(f"{k}=True is not supported")
    deg = [UNVERIFIED.format(what="Databricks workspace")]
    if a.get("deferrable"):
        deg.append("deferrable=True is ignored: the step polls")
    return stubs, deg


def _dbx_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a = _a(t)
    conn = a.get("databricks_conn_id") or "databricks_default"
    body = dbx_body(t)
    body.pop("_conflict", None)
    if t["type"] == "DatabricksRunNowOperator" and "job_id" in body:
        try:
            body["job_id"] = int(body["job_id"])          # Airflow stores the id as given; the API wants a number
        except (TypeError, ValueError):
            pass
    path = "/api/2.1/jobs/run-now" if t["type"] == "DatabricksRunNowOperator" else "/api/2.1/jobs/runs/submit"
    call = (f"databricks_run(context, getattr(context.resources, {conn!r}), {path!r}, {ex(body)}, wait={bool(a.get('wait_for_termination', True))!r}, "
            f"poll_interval={float(a.get('polling_period_seconds') or 30)!r})")
    return Prov("return " + call, "databricks", conn, resource=True, kinds_tag="databricks")


DBX_SQL_REFUSED = ("output_path", "output_format", "csv_params", "client_parameters", "http_headers", "session_configuration")


def _dbx_sql_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a = _a(t)
    stubs = [f"{k} is set (writing the result to a file is not converted)" if k.startswith("output") else f"{k} is set (not carried)" for k in DBX_SQL_REFUSED if not _empty(a.get(k))]
    sql = a.get("sql")
    if not (isinstance(sql, str) or (isinstance(sql, list) and all(isinstance(x, str) for x in sql))):
        stubs.append("sql is not a string or a list of strings")
    if not _empty(a.get("parameters")):
        stubs.append("parameters is set (bind parameters are not converted)")
    deg = [UNVERIFIED.format(what="Databricks SQL warehouse")]
    conn = a.get("databricks_conn_id") or "databricks_default"
    if not _empty(a.get("sql_endpoint_name")):
        deg.append(f"sql_endpoint_name={a['sql_endpoint_name']!r} is looked up by name in Airflow; the step connects to the warehouse whose HTTP path is in {envname(conn)}_HTTP_PATH (set it to that warehouse's path)")
    return stubs, deg


def _dbx_sql_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a = _a(t)
    conn = a.get("databricks_conn_id") or "databricks_default"
    sql = a.get("sql")
    stmts = sql if isinstance(sql, list) else [sql]
    call = (f"databricks_sql({conn!r}, {ex(stmts)}, http_path={ex(a.get('http_path'))}, catalog={ex(a.get('catalog'))}, schema={ex(a.get('schema'))}, "
            f"return_last={bool(a.get('return_last', True))!r})")
    return Prov("return " + call, "databricks_sql", conn, kinds_tag="databricks")


# ---------------------------------------------------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------------------------------------------------
@dataclass
class Handler:
    types: set[str]
    check: Callable[[dict[str, Any]], tuple[list[str], list[str]]]
    build: Callable[[dict[str, Any], Callable[[Any], str]], Prov]
    fields: Callable[[dict[str, Any]], Any]


# ---------------------------------------------------------------------------------------------------------------------
# SqlSensor (common.sql): poke = the first cell of the first row is truthy
# ---------------------------------------------------------------------------------------------------------------------
def _sqlsensor_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a, ca = _a(t), t.get("callable_args") or {}
    stubs: list[str] = []
    if not isinstance(a.get("sql"), str):
        stubs.append("sql is not a string")
    for k in ("success", "failure", "selector"):
        if k in ca or a.get(k) not in (None, "<callable>") and k in a:
            stubs.append(f"SqlSensor `{k}` callable is not carried (the converted poke is Airflow's default: the first cell is truthy)")
    if a.get("hook_params"):
        stubs.append("SqlSensor hook_params are not carried")
    return stubs, []


def _sqlsensor_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a, conn = _a(t), sql_conn(t)
    return Prov(f"sql_sensor_poke({conn!r}, {ex(a.get('sql'))}, {ex(a.get('parameters'))}, {bool(a.get('fail_on_empty'))!r})", "sql", conn, kinds_tag="sql")


# ---------------------------------------------------------------------------------------------------------------------
# SQL check operators (common.sql): SQLCheckOperator, SQLValueCheckOperator, SQLThresholdCheckOperator, SQLIntervalCheckOperator.
# The step runs the provider's own `execute` logic (apache-airflow-providers-common-sql 1.21.0) over the connection's SQLAlchemy URL and fails
# the run as the task fails. The registry's `sql_check` component (an asset check, the same contract as SQLCheckOperator) is the idiomatic
# Dagster form once the check is attached to the asset it guards; the converter keeps it a step so the DAG's order is unchanged.
# ---------------------------------------------------------------------------------------------------------------------
SQL_CHECK_OPS = {"SQLCheckOperator", "SQLValueCheckOperator", "SQLThresholdCheckOperator", "SQLIntervalCheckOperator"}
RATIO_FORMULAS = ("max_over_min", "relative_diff")


_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_DOTTED_NAME = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_$]*|\"[^\"]+\")(?:\.(?:[A-Za-z_][A-Za-z0-9_$]*|\"[^\"]+\")){0,3}")
_UNSAFE_METRIC = re.compile(r";|--|/\*|\*/|'|\\|\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|copy|call|exec|execute|union|select|from|into)\b", re.I)


def interval_names_ok(a: dict[str, Any]) -> bool:
    """The table, date column and metric expressions that end up in the generated query are plain: a (dotted) table name, a column name, and metrics such as `COUNT(*)` or `SUM(amount)`
    with no statement separator, comment, string literal or second statement."""
    mt = a.get("metrics_thresholds")
    return (isinstance(a.get("table"), str) and bool(_DOTTED_NAME.fullmatch(a["table"])) and isinstance(a.get("date_filter_column", "ds"), str) and bool(_PLAIN_NAME.fullmatch(a.get("date_filter_column", "ds")))
            and isinstance(mt, dict) and all(isinstance(k, str) and k.strip() and not _UNSAFE_METRIC.search(k) for k in mt))


def interval_sqls(t: dict[str, Any]) -> tuple[Any, Any]:
    """sql1 and sql2 of SQLIntervalCheckOperator: the recorded template fields, or built from the arguments as its constructor builds them.
    Text is only built from names that pass `interval_names_ok`; anything else returns (None, None) and the converter writes a loud stub.
    The text goes into the generated check, which runs in the user's project (and against stand-ins in the parity run); this module never runs it."""
    a = _a(t)
    if a.get("sql1") and a.get("sql2"):
        return a["sql1"], a["sql2"]
    mt = a.get("metrics_thresholds")
    if not isinstance(mt, dict) or not interval_names_ok(a):
        return None, None
    days_back = -abs(int(a.get("days_back", -7)))
    col = a.get("date_filter_column", "ds")
    sqlt = f"SELECT {', '.join(sorted(mt))} FROM {a.get('table')} WHERE {col}="
    return f"{sqlt}'{{{{ ds }}}}'", f"{sqlt}'{{{{ macros.ds_add(ds, {days_back}) }}}}'"


def _sqlcheck_check(t: dict[str, Any]) -> tuple[list[str], list[str]]:
    a, ty = _a(t), t["type"]
    stubs: list[str] = []
    if not _empty(a.get("database")):
        stubs.append(f"database={a['database']!r} overrides the connection's database (put it in the connection URL instead)")
    if not _empty(a.get("hook_params")):
        stubs.append("hook_params is set")
    if ty == "SQLIntervalCheckOperator":
        mt = a.get("metrics_thresholds")
        if not isinstance(mt, dict) or not all(isinstance(v, (int, float)) for v in mt.values()):
            stubs.append("metrics_thresholds is not a dict of numbers")
        if a.get("ratio_formula", "max_over_min") not in RATIO_FORMULAS:
            stubs.append(f"ratio_formula {a.get('ratio_formula')!r} is not one of {RATIO_FORMULAS}")
        s1, s2 = interval_sqls(t)
        if not (isinstance(s1, str) and isinstance(s2, str)):
            stubs.append("the two queries could not be built (no sql1/sql2, and the table, date_filter_column or a metric is not a plain name or expression)")
    else:
        sql = sql_text(t)
        if not isinstance(sql, str):
            stubs.append("sql is not a string")
    if ty == "SQLCheckOperator" and not isinstance(a.get("parameters"), (dict, list, type(None))):
        stubs.append("parameters is not a dict or a list")
    return stubs, []


def _sqlcheck_build(t: dict[str, Any], ex: Callable[[Any], str]) -> Prov:
    a, conn, ty = _a(t), sql_conn(t), t["type"]
    retry = a.get("retry_on_failure", True) is not False
    if ty == "SQLCheckOperator":
        call = f"sql_check_first(context, {conn!r}, {ex(sql_text(t))}, {ex(a.get('parameters'))}, retry={retry!r})"
    elif ty == "SQLValueCheckOperator":
        call = f"sql_value_check(context, {conn!r}, {ex(sql_text(t))}, {ex(a.get('pass_value'))}, {ex(a.get('tolerance'))}, retry={retry!r})"
    elif ty == "SQLThresholdCheckOperator":
        call = f"sql_threshold_check(context, {conn!r}, {ex(sql_text(t))}, {ex(a.get('min_threshold'))}, {ex(a.get('max_threshold'))}, retry={retry!r})"
    else:
        s1, s2 = interval_sqls(t)
        call = (f"sql_interval_check(context, {conn!r}, {ex(s1)}, {ex(s2)}, {dict(a.get('metrics_thresholds'))!r}, {a.get('ratio_formula', 'max_over_min')!r}, "
                f"{bool(a.get('ignore_zero', True))!r}, retry={retry!r})")
    return Prov(call, "sql", conn, kinds_tag="sql")


def _sqlcheck_fields(t: dict[str, Any]) -> list[Any]:
    """What each check operator renders as templates (its template_fields)."""
    a, ty = _a(t), t["type"]
    if ty == "SQLIntervalCheckOperator":
        return list(interval_sqls(t))
    if ty == "SQLValueCheckOperator":
        return [sql_text(t), a.get("pass_value")]
    if ty == "SQLThresholdCheckOperator":
        return [sql_text(t), a.get("min_threshold"), a.get("max_threshold")]
    return [sql_text(t), a.get("parameters")]

def _tf(*names: str) -> Callable[[dict[str, Any]], Any]:
    return lambda t: {n: _a(t).get(n) for n in names}


HANDLERS: dict[str, Handler] = {
    "http": Handler({"HttpOperator", "SimpleHttpOperator", "HttpSensor"}, _http_check, _http_build, _tf("endpoint", "data", "headers", "request_params")),
    "sql": Handler(SQL_OPS - {"SQLExecuteQueryOperator"} | {"SqlQuery"}, _sql_check, _sql_build, lambda t: [sql_text(t), _a(t).get("parameters")]),
    "sql_sensor": Handler({"SqlSensor"}, _sqlsensor_check, _sqlsensor_build, _tf("sql", "parameters")),
    "sql_checks": Handler(SQL_CHECK_OPS, _sqlcheck_check, _sqlcheck_build, lambda t: _sqlcheck_fields(t)),
    "k8s": Handler({"KubernetesPodOperator"}, _k8s_check, _k8s_build, lambda t: _k8s_fields(t)),
    "email": Handler(EMAIL_OPS, _email_check, _email_build, _tf("to", "subject", "html_content", "files", "cc", "bcc", "from_email", "custom_headers")),
    "slack": Handler(SLACK_OPS, _slack_check, _slack_build, _tf("message", "channel", "username", "blocks", "attachments")),
    "dbt_cloud": Handler({"DbtCloudRunJobOperator"}, _dbt_check, _dbt_build, _tf("job_id", "trigger_reason", "steps_override", "schema_override", "additional_run_config")),
    "airbyte": Handler({"AirbyteTriggerSyncOperator"}, _airbyte_check, _airbyte_build, _tf("connection_id")),
    "fivetran": Handler({"FivetranOperator"}, _fivetran_check, _fivetran_build, _tf("connector_id")),
    "databricks": Handler({"DatabricksRunNowOperator", "DatabricksSubmitRunOperator", "DatabricksNotebookOperator", "DatabricksTaskOperator"}, _dbx_check, _dbx_build,
                          lambda t: dbx_body(t)),
    "databricks_sql": Handler({"DatabricksSqlOperator"}, _dbx_sql_check, _dbx_sql_build, _tf("sql")),
}


def _k8s_fields(t: dict[str, Any]) -> dict[str, Any]:
    a = _a(t)
    out = {k: a.get(k) for k in ("image", "cmds", "arguments", "namespace", "labels")}
    try:
        out["env_vars"] = _env_list(a.get("env_vars"))
    except ValueError:
        pass                                   # reported by _k8s_check
    return out


TYPES: set[str] = set().union(*(h.types for h in HANDLERS.values()))
ALIASES = {"SimpleHttpOperator": "HttpOperator"}
SENSOR_TYPES = {"HttpSensor", "SqlSensor"}


def handler_for(t: dict[str, Any]) -> Handler | None:
    for h in HANDLERS.values():
        if t["type"] in h.types:
            return h
    return None


# Dagster integration resources that resources.py defines per connection id. `env` lists the variables the generated code reads.
RESOURCE_KINDS: dict[str, dict[str, Any]] = {
    "dbt_cloud": {"import": "from dagster_dbt import DbtCloudClientResource",
                  "ctor": lambda c: f"DbtCloudClientResource(auth_token=dg.EnvVar('{envname(c)}_API_TOKEN'), account_id=dg.EnvVar.int('{envname(c)}_ACCOUNT_ID'), "
                                    "disable_schedule_on_trigger=False)",
                  "env": lambda c: [f"{envname(c)}_API_TOKEN", f"{envname(c)}_ACCOUNT_ID"]},
    "airbyte": {"import": "from dagster_airbyte import AirbyteResource",
                "ctor": lambda c: (f"AirbyteResource(host=dg.EnvVar('{envname(c)}_HOST'), port=dg.EnvVar('{envname(c)}_PORT'), "
                                   f"username=dg.EnvVar('{envname(c)}_USER'), password=dg.EnvVar('{envname(c)}_PASSWORD'))"),
                "env": lambda c: [f"{envname(c)}_{s}" for s in ("HOST", "PORT", "USER", "PASSWORD")]},
    "fivetran": {"import": "from dagster_fivetran import FivetranResource",
                 "ctor": lambda c: f"FivetranResource(api_key=dg.EnvVar('{envname(c)}_API_KEY'), api_secret=dg.EnvVar('{envname(c)}_API_SECRET'))",
                 "env": lambda c: [f"{envname(c)}_API_KEY", f"{envname(c)}_API_SECRET"]},
    "databricks": {"import": "from dagster_databricks import DatabricksClientResource",
                   "ctor": lambda c: f"DatabricksClientResource(host=dg.EnvVar('{envname(c)}_HOST'), token=dg.EnvVar('{envname(c)}_TOKEN'))",
                   "env": lambda c: [f"{envname(c)}_HOST", f"{envname(c)}_TOKEN"]},
}
# Environment variables of the kinds that read them inside the step (no resource).
ENV_KINDS: dict[str, Callable[[str], list[str]]] = {
    "http": lambda c: [f"{envname(c)}_BASE_URL", f"{envname(c)}_AUTH_HEADER (optional)", f"{envname(c)}_LOGIN and {envname(c)}_PASSWORD (optional)",
                       f"{envname(c)}_HEADERS (optional JSON)"],
    "sql": lambda c: [f"{envname(c)}_URL (a SQLAlchemy URL, e.g. postgresql+psycopg2://user:password@host/db) or AIRFLOW_CONN_{envname(c)} alone (the URL is built from it); when both are set, SQL steps check that they agree"],
    "smtp": lambda c: [f"{envname(c)}_HOST", f"{envname(c)}_PORT (default 25)", f"{envname(c)}_USER and {envname(c)}_PASSWORD (optional)",
                       f"{envname(c)}_STARTTLS / {envname(c)}_SSL (1 to enable)", f"{envname(c)}_FROM (default sender)"],
    "slack": lambda c: [f"{envname(c)}_WEBHOOK_URL"],
    "databricks_sql": lambda c: [f"{envname(c)}_HOST (workspace hostname)", f"{envname(c)}_HTTP_PATH (the SQL warehouse's HTTP path)", f"{envname(c)}_TOKEN"],
}
REQUIREMENTS: dict[str, list[str]] = {
    "http": ["requests"], "sql": ["sqlalchemy"], "k8s": ["dagster-k8s"], "smtp": [], "slack": ["requests"],
    "dbt_cloud": ["dagster-dbt"], "airbyte": ["dagster-airbyte"], "fivetran": ["dagster-fivetran"], "databricks": ["dagster-databricks"],
    "databricks_sql": ["databricks-sql-connector"],
}


PROVIDER_RUNTIME = '''

# ---- provider operators (provider_ops.py) -----------------------------------------------------------------------------------
import re as _re


def _envname(conn_id):
    return _re.sub(r"\\W", "_", conn_id).upper()


def _need_env(name, what):
    value = os.environ.get(name)
    if not value:
        raise dg.Failure(description=f"{what}: set the environment variable {name} (the Airflow connection's value is not copied by the conversion)")
    return value


def _http_session(conn_id):
    import requests
    e = _envname(conn_id)
    session = requests.Session()
    if os.environ.get(e + "_LOGIN"):
        session.auth = (os.environ[e + "_LOGIN"], os.environ.get(e + "_PASSWORD", ""))
    if os.environ.get(e + "_AUTH_HEADER"):
        session.headers["Authorization"] = os.environ[e + "_AUTH_HEADER"]
    if os.environ.get(e + "_HEADERS"):
        session.headers.update(json.loads(os.environ[e + "_HEADERS"]))
    return session


def _base_from_airflow_conn_env(conn_id):
    """The base URL from Airflow's own connection variable (`AIRFLOW_CONN_<ID>=http://host:port`), which a migrated deployment often still has: scheme, host and port (credentials stay out of the URL)."""
    uri = os.environ.get("AIRFLOW_CONN_" + _envname(conn_id))
    if not uri or "://" not in uri:
        return None
    from urllib.parse import urlsplit
    u = urlsplit(uri)
    if u.scheme not in ("http", "https") or not u.hostname:
        return None
    return f"{u.scheme}://{u.hostname}" + (f":{u.port}" if u.port else "")


def _http_url(conn_id, endpoint):
    """HttpHook.url_from_endpoint: the connection's base URL and the endpoint joined with exactly one slash."""
    base = os.environ.get(_envname(conn_id) + "_BASE_URL") or _base_from_airflow_conn_env(conn_id) or _need_env(_envname(conn_id) + "_BASE_URL", f"HTTP connection {conn_id}")
    if base and not base.endswith("/") and endpoint and not endpoint.startswith("/"):
        return base + "/" + endpoint
    if base and base.endswith("/") and endpoint and endpoint.startswith("/"):
        return base + endpoint[1:]
    return (base or "") + (endpoint or "")


def _http_send(conn_id, method, endpoint, data, headers, options):
    """HttpHook.run: GET sends the data as query parameters, other methods as the body; HTTP errors fail unless check_response is false."""
    import requests
    session = _http_session(conn_id)
    url = _http_url(conn_id, endpoint)
    method = method.upper()
    if method == "GET":
        req = requests.Request(method, url, params=data, headers=headers)
    elif method == "HEAD":
        req = requests.Request(method, url, headers=headers)
    else:
        req = requests.Request(method, url, data=data, headers=headers)
    prepped = session.prepare_request(req)
    settings = session.merge_environment_settings(prepped.url, proxies={}, stream=None, verify=options.get("verify"), cert=None)
    response = session.send(prepped, timeout=options.get("timeout"), allow_redirects=options.get("allow_redirects", True), **settings)
    if options.get("check_response", True):
        try:
            response.raise_for_status()
        except requests.exceptions.HTTPError:
            raise dg.Failure(description=f"{response.status_code}:{response.reason}", metadata={"url": url, "body": response.text[:2000]})
    return response


def _run_carried_check(src, name, response):
    """Run a function the converter carried as source (an HTTP `response_check` / `response_filter`): `json`, `re`, `datetime`, `math` and the builtins WITHOUT open, eval, exec, compile, __import__, getattr, ... (a name the converter already refused)."""
    import builtins
    import datetime
    import json
    import math
    import re
    deny = @@DENY@@
    ns = {"json": json, "re": re, "datetime": datetime, "math": math, "__builtins__": {k: v for k, v in vars(builtins).items() if k not in deny}}
    exec(src, ns)                                          # noqa: S102
    return ns[name](response)


def http_run(context, conn_id, method, endpoint, data=None, headers=None, options=None, log_response=False, response_filter_src=None, response_filter_name=None):
    """HttpOperator.execute: the response body is the task's value, or `response_filter(response)` when the DAG gave one."""
    response = _http_send(conn_id, method, endpoint, data, headers, options or {})
    if log_response:
        context.log.info(response.text)
    if response_filter_src:                                # the DAG's own filter, carried as source (the converter carries it only when it reads builtins (minus open, eval, __import__, ...), json, re, datetime, math)
        return _run_carried_check(response_filter_src, response_filter_name, response)
    return response.text


def http_resource_call(resource, method, endpoint, data=None, headers=None, options=None, log=None):
    """HttpOperator.execute through the registry's http_resource (`resource.request`): the connection's base URL and auth live in the resource.
    A GET sends dict data as the query string (`params`), other methods send a form body (a dict) or the text as given; the body text is returned."""
    import urllib.parse
    options = options or {}
    method = method.upper()
    path, params, body, hdrs = endpoint or "", None, None, dict(headers or {})
    if method == "GET":
        if isinstance(data, dict):
            params = data
        elif data:
            path += ("&" if "?" in path else "?") + (urllib.parse.urlencode(data) if isinstance(data, list) else str(data))
    elif method != "HEAD" and data is not None:
        if isinstance(data, (dict, list)):
            body = urllib.parse.urlencode(data)
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
        else:
            body = data
    result = resource.request(method, path, headers=hdrs or None, params=params, body=body, timeout_seconds=options.get("timeout"), raise_on_failure=options.get("check_response", True))
    if log is not None:
        log.info(result.body)
    return result.body


def http_poke(conn_id, method, endpoint, params, headers, options, allowed_codes, response_check_src=None, response_check_name=None):
    """HttpSensor.poke: true once the request succeeds (and `response_check(response)` is true, when the DAG gave one); the allowed error codes (404 by default) mean not yet."""
    try:
        response = _http_send(conn_id, method, endpoint, params, headers, options or {})
    except dg.Failure as e:
        if str(e.description).startswith(tuple(allowed_codes)):
            return False
        raise
    if response_check_src:                                 # the DAG's own check, carried as source (checked at conversion, and run with the dangerous builtins removed)
        return bool(_run_carried_check(response_check_src, response_check_name, response))
    return True


def _split_sql(text):
    try:
        import sqlparse
    except ImportError:
        raise dg.Failure(description="split_statements=True needs the sqlparse package (pip install sqlparse)")
    return [s for s in sqlparse.split(text) if s.strip()]


_SQL_DIALECT = {"postgres": "postgresql", "postgresql": "postgresql", "redshift": "postgresql", "mysql": "mysql", "mariadb": "mysql", "mssql": "mssql", "sqlite": "sqlite", "oracle": "oracle"}


def _airflow_conn_parts(conn_id):
    """The parts of Airflow's own connection variable (`AIRFLOW_CONN_<ID>`, URI or JSON) a SQL step compares with its URL, or None when the variable is not set."""
    raw = os.environ.get("AIRFLOW_CONN_" + _envname(conn_id))
    if not raw:
        return None
    if raw.lstrip().startswith("{"):
        d = json.loads(raw)
        return {"scheme": str(d.get("conn_type") or ""), "host": d.get("host") or "", "port": d.get("port"), "database": d.get("schema") or "", "user": d.get("login") or "", "password": d.get("password") or ""}
    from urllib.parse import unquote, urlsplit
    u = urlsplit(raw)
    return {"scheme": u.scheme.replace("-", "_"), "host": unquote(u.hostname or ""), "port": u.port, "database": unquote(u.path[1:]) if u.path else "", "user": unquote(u.username or ""), "password": unquote(u.password or "")}


def sql_sensor_result(row, fail_on_empty=False):
    """SqlSensor.poke on the first row: no row is 'not yet' (or a failure with fail_on_empty); otherwise the first cell's truth value (Airflow's default when no success callable is given)."""
    if not row:
        if fail_on_empty:
            raise dg.Failure(description="No rows returned, raising as per fail_on_empty flag")
        return False
    return bool(row[0])


def sql_sensor_poke(conn_id, sql, parameters=None, fail_on_empty=False):
    """SqlSensor.poke through the SQLAlchemy URL of the connection (`<CONN>_URL`): one query, read-only use, the first row only."""
    from sqlalchemy import create_engine
    engine = create_engine(_sql_url(conn_id))
    try:
        with engine.connect() as conn:
            cur = conn.exec_driver_sql(sql, parameters) if parameters else conn.exec_driver_sql(sql)
            row = cur.fetchone() if cur.returns_rows else None
    finally:
        engine.dispose()
    return sql_sensor_result(row, fail_on_empty)


def _sql_url(conn_id):
    """The SQLAlchemy URL of a SQL connection. One Airflow connection can reach the converted code through two variables: callables (`Connection.get`, `BaseHook.get_connection`) read AIRFLOW_CONN_<ID>,
    SQL steps read <ID>_URL. When both are set they must agree (scheme, host, port, database, user, password: the names of any that differ are reported, never the values) or the step fails;
    when only AIRFLOW_CONN_<ID> is set the URL is built from it, so one variable can be the single source of truth."""
    e = _envname(conn_id)
    url = os.environ.get(e + "_URL")
    parts = _airflow_conn_parts(conn_id)
    if url and parts:
        from sqlalchemy.engine import make_url
        u = make_url(url)
        mine = {"scheme": _SQL_DIALECT.get(u.drivername.split("+")[0], u.drivername.split("+")[0]), "host": u.host or "", "port": u.port, "database": u.database or "", "user": u.username or "", "password": u.password or ""}
        theirs = {**parts, "scheme": _SQL_DIALECT.get(parts["scheme"], parts["scheme"])}
        sqlite = mine["scheme"] == "sqlite"
        diff = [k for k in ("scheme", "host", "port", "database", "user", "password")
                if theirs[k] not in ("", None) and mine[k] not in ("", None) and (str(mine[k]).strip("/") != str(theirs[k]).strip("/") if sqlite and k == "database" else str(mine[k]) != str(theirs[k]))
                and not (sqlite and k in ("host", "port", "user", "password"))]
        if diff:
            raise dg.Failure(description=f"SQL connection {conn_id}: {e}_URL (read by SQL steps) and AIRFLOW_CONN_{e} (read by callables) disagree on {diff}: set one of them, or make them the same connection")
        return url
    if url:
        return url
    if parts:
        from sqlalchemy.engine import URL
        dialect = _SQL_DIALECT.get(parts["scheme"])
        if dialect is None:
            raise dg.Failure(description=f"SQL connection {conn_id}: AIRFLOW_CONN_{e} has the connection type {parts['scheme']!r}, which has no SQLAlchemy dialect mapping here: set {e}_URL")
        if dialect == "sqlite":                              # Airflow keeps a SQLite file in the connection's host (or schema), SQLAlchemy in the database part
            return URL.create("sqlite", database=parts["host"] or parts["database"] or None).render_as_string(hide_password=False)
        return URL.create(dialect, username=parts["user"] or None, password=parts["password"] or None, host=parts["host"] or None, port=parts["port"], database=parts["database"] or None).render_as_string(hide_password=False)
    return _need_env(e + "_URL", f"SQL connection {conn_id} (or AIRFLOW_CONN_{e})")


def _sql_first(conn_id, sql, parameters=None):
    """DbApiHook.get_first: the first row of one query (a tuple), or None when it returns none."""
    from sqlalchemy import create_engine
    engine = create_engine(_sql_url(conn_id))
    try:
        with engine.connect() as conn:
            cur = conn.exec_driver_sql(sql, parameters) if parameters else conn.exec_driver_sql(sql)
            row = cur.fetchone() if cur.returns_rows else None
    finally:
        engine.dispose()
    return tuple(row) if row is not None else None


def _check_failed(message, retry):
    """BaseSQLOperator._raise_exception: an ordinary task failure (retried), or with retry_on_failure=False one that is not retried."""
    raise dg.Failure(description=message, allow_retries=retry)


def _float_if_possible(s):
    try:
        return float(s)
    except (ValueError, TypeError):
        return s


def sql_check_first(context, conn_id, sql, parameters=None, retry=True):
    """SQLCheckOperator.execute: every value of the first row must be truthy; no row fails."""
    context.log.info(f"Executing SQL check: {sql}")
    records = _sql_first(conn_id, sql, parameters)
    context.log.info(f"Record: {records}")
    if not records:
        _check_failed(f"The following query returned zero rows: {sql}", retry)
    if not all(records):
        _check_failed(f"Test failed.\\nQuery:\\n{sql}\\nResults:\\n{records!s}", retry)
    context.log.info("Success.")


def sql_value_check(context, conn_id, sql, pass_value, tolerance=None, retry=True):
    """SQLValueCheckOperator.execute: every value of the first row equals pass_value (as text, or as a number within the tolerance when pass_value is numeric)."""
    context.log.info(f"Executing SQL check: {sql}")
    records = _sql_first(conn_id, sql)
    if not records:
        _check_failed(f"The following query returned zero rows: {sql}", retry)
    tol = _float_if_possible(tolerance)
    tol = tol if isinstance(tol, float) else None
    pv = _float_if_possible(str(pass_value))
    msg = f"Test failed.\\nPass value:{pv}\\nTolerance:{f'{tol:.1%}' if tol is not None else None}\\nQuery:\\n{sql}\\nResults:\\n{records!s}"
    if not isinstance(pv, float):
        tests = [str(r) == pv for r in records]
    else:
        try:
            nums = [float(r) for r in records]
        except (ValueError, TypeError):
            raise dg.Failure(description=f"Converting a result to float failed.\\n{msg}")
        tests = [pv * (1 - tol) <= r <= pv * (1 + tol) for r in nums] if tol is not None else [r == pv for r in nums]
    if not all(tests):
        _check_failed(msg, retry)


def sql_threshold_check(context, conn_id, sql, min_threshold, max_threshold, retry=True):
    """SQLThresholdCheckOperator.execute: the first cell is between the two thresholds, each a number or a query whose first cell is the bound."""
    row = _sql_first(conn_id, sql)
    if not row:
        _check_failed(f"The following query returned zero rows: {sql}", retry)
    result = row[0]
    lo, hi = _float_if_possible(min_threshold), _float_if_possible(max_threshold)
    lower = lo if isinstance(lo, float) else _sql_first(conn_id, lo)[0]
    upper = hi if isinstance(hi, float) else _sql_first(conn_id, hi)[0]
    within = lower <= result <= upper
    context.log.info(f"result: {result}\\nmin_threshold: {lower}\\nmax_threshold: {upper}\\nwithin_threshold: {within}")
    if not within:
        shown = round(result, 2) if result is not None else "<None>"
        _check_failed(f"Threshold Check failed.\\nSQL: {sql}\\nResult: {shown} is not within thresholds {lower} and {upper}", retry)


def sql_interval_check(context, conn_id, sql1, sql2, metrics_thresholds, ratio_formula="max_over_min", ignore_zero=True, retry=True):
    """SQLIntervalCheckOperator.execute: each metric today (sql1) against days_back ago (sql2); the ratio must be under its threshold (a zero passes when ignore_zero)."""
    formulas = {"max_over_min": lambda cur, ref: max(cur, ref) / min(cur, ref), "relative_diff": lambda cur, ref: abs(cur - ref) / ref}
    metrics = sorted(metrics_thresholds)
    context.log.info(f"Executing SQL check: {sql2}")
    row2 = _sql_first(conn_id, sql2)
    context.log.info(f"Executing SQL check: {sql1}")
    row1 = _sql_first(conn_id, sql1)
    if not row2:
        _check_failed(f"The following query returned zero rows: {sql2}", retry)
    if not row1:
        _check_failed(f"The following query returned zero rows: {sql1}", retry)
    current, reference = dict(zip(metrics, row1)), dict(zip(metrics, row2))
    failed = []
    for m in metrics:
        cur, ref = current[m], reference[m]
        if cur == 0 or ref == 0:
            ok, ratio = ignore_zero, None
        else:
            ratio = formulas[ratio_formula](cur, ref)
            ok = ratio < metrics_thresholds[m]
        context.log.info(f"Current metric for {m}: {cur}\\nPast metric for {m}: {ref}\\nRatio for {m}: {ratio}\\nThreshold: {metrics_thresholds[m]}")
        if not ok:
            failed.append(m)
    if failed:
        _check_failed(f"The following tests have failed:\\n {', '.join(sorted(failed))}", retry)


def sql_run(context, conn_id, statements, parameters=None, autocommit=False, split=False):
    """DbApiHook.run through a SQLAlchemy URL: every statement gets the parameters; one transaction committed at the end, or each statement committed when
    autocommit is set. Returns the rows (as lists) of the last statement that returned any, which is what the operator pushes."""
    from sqlalchemy import create_engine
    url = _sql_url(conn_id)
    stmts = []
    for s in statements:
        stmts += _split_sql(s) if split else [s]
    engine = create_engine(url)
    rows = None
    try:
        with engine.connect() as conn:                     # an explicit transaction: SQLAlchemy 1.4 connections have no commit method (SQLAlchemy 2 only), and the Airflow environment's own pin may be 1.4
            trans = conn.begin()
            try:
                for s in stmts:
                    context.log.info(f"Running statement: {s[:500]}")
                    cur = conn.exec_driver_sql(s, parameters) if parameters else conn.exec_driver_sql(s)
                    if cur.returns_rows:
                        rows = [list(r) for r in cur.fetchall()]
                    if autocommit:
                        trans.commit()
                        trans = conn.begin()
                trans.commit()
            except BaseException:
                trans.rollback()
                raise
    finally:
        engine.dispose()
    return rows


def _addresses(v):
    if v is None:
        return []
    if isinstance(v, str):
        return [x.strip() for x in _re.split(r"[,;]", v) if x.strip()]
    return list(v)


def send_email(context, conn_id, to, subject, html, files, cc, bcc, from_email, mime_subtype, mime_charset, custom_headers):
    """EmailOperator through smtplib (airflow.utils.email.send_email_smtp): one HTML part, files attached by name, Bcc kept out of the headers."""
    import smtplib
    from email.mime.application import MIMEApplication
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formatdate
    e = _envname(conn_id)
    host = _need_env(e + "_HOST", f"SMTP connection {conn_id}")
    sender = from_email or _need_env(e + "_FROM", f"SMTP connection {conn_id} (no from_email on the operator)")
    to, cc, bcc = _addresses(to), _addresses(cc), _addresses(bcc)
    msg = MIMEMultipart(mime_subtype)
    msg["Subject"], msg["From"], msg["To"], msg["Date"] = subject, sender, ", ".join(to), formatdate(localtime=True)
    if cc:
        msg["Cc"] = ", ".join(cc)
    for k, v in (custom_headers or {}).items():
        msg[k] = v
    msg.attach(MIMEText(html, "html", mime_charset))
    for path in files or []:
        with open(path, "rb") as f:
            part = MIMEApplication(f.read(), Name=os.path.basename(path))
        part["Content-Disposition"] = f'attachment; filename="{os.path.basename(path)}"'
        msg.attach(part)
    port = int(os.environ.get(e + "_PORT") or 25)
    on = lambda name: os.environ.get(name, "").lower() in ("1", "true", "yes")
    smtp = (smtplib.SMTP_SSL if on(e + "_SSL") else smtplib.SMTP)(host, port)
    try:
        if on(e + "_STARTTLS"):
            smtp.starttls()
        if os.environ.get(e + "_USER"):
            smtp.login(os.environ[e + "_USER"], os.environ.get(e + "_PASSWORD", ""))
        smtp.sendmail(sender, to + cc + bcc, msg.as_string())
    finally:
        smtp.quit()
    context.log.info(f"Sent an email to {len(to + cc + bcc)} recipient(s)")


def slack_webhook_post(context, conn_id, payload, timeout=None):
    """SlackWebhookOperator: POST the message as JSON to the webhook URL; any other status than 200 fails."""
    import requests
    url = _need_env(_envname(conn_id) + "_WEBHOOK_URL", f"Slack webhook connection {conn_id}")
    resp = requests.post(url, json=payload, timeout=timeout or 30)
    if resp.status_code != 200:
        raise dg.Failure(description=f"Slack webhook returned {resp.status_code}", metadata={"body": resp.text[:500]})


def k8s_pod_run(context, *, kube_context=None, **kw):
    """KubernetesPodOperator through dagster-k8s: run the image as a Kubernetes Job, wait for it, stream its logs into the run log.
    (PipesK8sClient needs a container that speaks the Pipes protocol; a pod operator's image usually does not.)"""
    from dagster_k8s import execute_k8s_job
    kw = {k: v for k, v in kw.items() if v is not None}
    if kube_context is not None:
        kw["_kubeconfig_file_context"] = kube_context
    execute_k8s_job(context=context, **kw)


def dbt_cloud_run(context, resource, job_id, cause, steps_override, schema_override, extra, wait=True, poll_interval=60.0, poll_timeout=None):
    """DbtCloudRunJobOperator through dagster-dbt's client. The resource is built with disable_schedule_on_trigger=False: the operator never touches the job's schedule."""
    client = resource.get_dbt_client()
    body = {k: v for k, v in {"cause": cause or "Triggered via Dagster", "steps_override": steps_override, "schema_override": schema_override}.items() if v is not None}
    body.update(extra or {})
    job_id = int(job_id)
    if not wait:
        return client.run_job(job_id, **body)["id"]
    run = client.run_job(job_id, **body)
    client.poll_run(run["id"], poll_interval=poll_interval, poll_timeout=poll_timeout)
    return run["id"]


def airbyte_sync(context, resource, connection_id, wait=True, poll_interval=3.0, poll_timeout=3600.0):
    """AirbyteTriggerSyncOperator through dagster-airbyte: start the sync, poll until it ends (unless asynchronous); the job id is the value."""
    if not wait:
        return resource.start_sync(connection_id)["job"]["id"]
    return resource.sync_and_poll(connection_id, poll_interval=poll_interval, poll_timeout=poll_timeout).job_details["job"]["id"]


def fivetran_sync(context, resource, connector_id, poll_interval=15.0, poll_timeout=None):
    """FivetranOperator through dagster-fivetran: sync the connector and poll until it ends (the resource sets the connector to manual scheduling, as the operator does)."""
    resource.sync_and_poll(connector_id, poll_interval=poll_interval, poll_timeout=poll_timeout)


def af_client(resource):
    """What a step gets for `context.resources.<key>` is not always the configured resource: dagster-databricks, dagster-gcp (GCS) and dagster-aws hand the step the CLIENT they build
    (a `DatabricksClient`, a `storage.Client`, a boto3 client) and only a plain resource (dagster-slack) still has `get_client()`. Use `get_client()` when it is there, else the object itself."""
    return resource.get_client() if hasattr(resource, "get_client") else resource


def af_bq_client(resource):
    """A context manager for a BigQuery client from whatever the step was given: dagster-gcp's BigQueryResource attaches a GENERATOR that yields the open client (close it to release the
    client), a plain resource has the `get_client()` context manager, and a bare client is used as it is."""
    import contextlib
    import inspect

    @contextlib.contextmanager
    def cm():
        if inspect.isgenerator(resource):
            client = next(resource)
            try:
                yield client
            finally:
                resource.close()
        elif hasattr(resource, "get_client"):
            with resource.get_client() as client:
                yield client
        else:
            yield resource
    return cm()


def databricks_run(context, resource, path, body, wait=True, poll_interval=30.0):
    """DatabricksRunNowOperator / DatabricksSubmitRunOperator: POST the same JSON body to the Jobs API, then wait for the run to finish; the run id is the value."""
    client = af_client(resource)
    run_id = client.workspace_client.api_client.do("POST", path, body=body)["run_id"]
    context.log.info(f"Databricks run {run_id} started")
    if wait:
        client.wait_for_run_to_complete(logger=context.log, databricks_run_id=run_id, poll_interval_sec=poll_interval, max_wait_time_sec=604800, verbose_logs=True)
    return run_id

def databricks_sql(conn_id, statements, http_path=None, catalog=None, schema=None, return_last=True):
    """DatabricksSqlOperator: run the statements on a SQL warehouse with databricks-sql-connector (the connection is `<CONN>_HOST`, `<CONN>_HTTP_PATH` and `<CONN>_TOKEN`, names only);
    the value is the last statement's rows (Airflow's default handler), or every statement's rows with return_last=False."""
    from databricks import sql as _dbsql
    e = _envname(conn_id)
    kwargs = {"server_hostname": _need_env(e + "_HOST", conn_id).replace("https://", "").rstrip("/"),
              "http_path": http_path or _need_env(e + "_HTTP_PATH", conn_id), "access_token": _need_env(e + "_TOKEN", conn_id)}
    if catalog:
        kwargs["catalog"] = catalog
    if schema:
        kwargs["schema"] = schema
    results = []
    with _dbsql.connect(**kwargs) as conn, conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
            results.append([tuple(r) for r in cur.fetchall()] if cur.description else None)
    return results[-1] if return_last else results
'''.replace("@@DENY@@", repr(_CARRIED_DENY))


# ---------------------------------------------------------------------------------------------------------------------
# Consumed / ignored arguments of a shim
# ---------------------------------------------------------------------------------------------------------------------
GENERIC_ARGS = frozenset({"doc_md", "doc", "doc_rst", "doc_json", "doc_yaml", "params", "task_id", "do_xcom_push", "multiple_outputs", "show_return_value_in_logs", "outlets", "inlets",
                          "map_index_template", "weight_rule", "deferrable", "hook_params", "tcp_keep_alive", "tcp_keep_alive_count", "tcp_keep_alive_idle", "tcp_keep_alive_interval"})


def consumed_args(t: dict[str, Any], ex: Callable[[Any], str]) -> set[str]:
    """The argument names the shim of this task reads when it checks, builds and lists its template fields (recorded, not declared)."""
    global _TRACK
    h = handler_for(t)
    if h is None:
        return set()
    _TRACK = set()
    try:
        for fn in (lambda: h.check(t), lambda: h.build(t, ex), lambda: h.fields(t)):
            try:
                fn()
            except Exception:                                # noqa: BLE001 (a refusal still read what it looked at)
                pass
        return set(_TRACK)
    finally:
        _TRACK = None


def unconsumed_args(t: dict[str, Any], ex: Callable[[Any], str]) -> list[str]:
    """Arguments the operator sets to a non-empty value that its shim never reads: the converted step does not carry them. `_empty` values, generic ones, and values equal to the
    constructor default recorded in `DEFAULT_ARGS` are not reported."""
    read = consumed_args(t, ex)
    out = []
    for k, v in (t.get("args") or {}).items():
        if k in read or k in GENERIC_ARGS or str(k).startswith("_") or _empty(v):
            continue
        if k in DEFAULT_ARGS.get(t.get("orig_type") or t["type"], {}) and DEFAULT_ARGS[t.get("orig_type") or t["type"]][k] == v:
            continue
        out.append(k)
    return sorted(out)


# Constructor defaults of arguments that are not read by the shim and are not empty (an argument equal to its default is not "set"). Taken from Airflow 2.10.5 with the provider packages
# the test IR was produced with (tests/fixtures_providers/ir.json); an operator absent here has no non-empty unread default recorded.
DEFAULT_ARGS: dict[str, dict[str, Any]] = {
    "KubernetesPodOperator": {"base_container_name": "base", "container_logs": "base", "log_pod_spec_on_failure": True, "poll_interval": 2, "random_name_suffix": True, "reattach_on_restart": True,
                              "startup_check_interval_seconds": 5, "termination_message_policy": "File"},
    "AirbyteTriggerSyncOperator": {"api_version": "v1"},
    "DatabricksRunNowOperator": {"databricks_retry_delay": 1, "databricks_retry_limit": 3},
    "DatabricksSubmitRunOperator": {"databricks_retry_delay": 1, "databricks_retry_limit": 3},
}
