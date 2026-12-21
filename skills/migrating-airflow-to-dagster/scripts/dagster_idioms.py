"""Dagster idioms the converter adds on top of the behaviour it preserves.

None of these changes what a run does (the behaviour harness compares outcomes, task states, values, calls and files; it does not read any of them):

- `kinds` name the systems a task talks to (`s3`, `snowflake`, `postgres`), not only how it runs (`python`, `shell`);
- `code_version` is a digest of what the task runs (callable source, command, SQL, arguments), so Dagster flags an asset whose code changed since it was last materialized;
- `freshness_policy` from the DAG's schedule: an asset of a scheduled DAG is overdue once one run is missed (fail window = 2 x the schedule period), or once the Airflow `sla`
  is missed (fail window = period + sla) when the task has one. Irregular crons use their longest gap. Unscheduled and dataset-triggered DAGs get none;
- `backfill_policy` on partitioned assets: one partition per run, as Airflow's catchup runs one DAG run per interval;
- output metadata at run time (`af_output_metadata` in runtime.py): `dagster/row_count` for list-like and DataFrame values, `dagster/column_schema` for DataFrames,
  `airflow/value_type`; never the value itself;
- DAG `params` as a launchpad `dg.Config` (`<Dag>Params`): every field optional, unset fields keep the DAG's default, set ones override it for that run (Airflow's trigger-with-config);
- `email_on_failure` with an `email` list: a run-failure sensor that sends the e-mail through the SMTP connection named by environment variables, generated STOPPED;
- external lineage: tables, buckets and objects an operator names in literal arguments become external `AssetSpec`s, upstream (read) or downstream (written) of the asset.
"""
import hashlib
import json
import re
from typing import Any

# ---- kinds -----------------------------------------------------------------------------------------------------------------------------------------------------------------
# CamelCase token of an operator / sensor / hook class name -> Dagster kind (lower-case, one of Dagster's known kind icons where one exists). Order of appearance in the class name
# is kept, so `S3ToSnowflakeOperator` is {s3, snowflake}.
_TOKEN_KINDS: dict[str, str] = {
    "s3": "s3", "redshift": "redshift", "athena": "athena", "glue": "glue", "emr": "emr", "lambda": "lambda", "sqs": "sqs", "sns": "sns", "dynamodb": "dynamodb",
    "ecs": "ecs", "sagemaker": "sagemaker", "kinesis": "kinesis", "gcs": "gcs", "bigquery": "bigquery", "dataproc": "dataproc", "dataflow": "dataflow", "pubsub": "pubsub",
    "cloudsql": "cloudsql", "snowflake": "snowflake", "databricks": "databricks", "postgres": "postgres", "mysql": "mysql", "mssql": "mssql", "oracle": "oracle",
    "sqlite": "sqlite", "trino": "trino", "presto": "presto", "hive": "hive", "spark": "spark", "kubernetes": "kubernetes", "pod": "kubernetes", "docker": "docker",
    "http": "http", "slack": "slack", "email": "email", "smtp": "email", "sftp": "sftp", "ssh": "ssh", "ftp": "ftp", "wasb": "azure", "adls": "azure", "azure": "azure",
    "mongo": "mongodb", "redis": "redis", "kafka": "kafka", "elasticsearch": "elasticsearch", "teradata": "teradata", "vertica": "vertica", "airbyte": "airbyte",
    "fivetran": "fivetran", "dbt": "dbt", "papermill": "jupyter", "great": "great_expectations", "soda": "soda", "duckdb": "duckdb", "clickhouse": "clickhouse",
    "salesforce": "salesforce", "tableau": "tableau", "looker": "looker", "opsgenie": "opsgenie", "pagerduty": "pagerduty", "jira": "jira", "github": "github",
    "sheets": "googlesheets", "openai": "openai", "cohere": "cohere", "pinecone": "pinecone", "weaviate": "weaviate", "qdrant": "qdrant",
}
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")
_GENERIC = {"sensor", "dagster", "sql"}     # an execution kind that says nothing about a system: dropped when a system was found
MAX_KINDS = 3                               # what the Dagster UI shows on an asset


def system_kinds(op_type: str) -> list[str]:
    """Systems named by an operator class, in order (`S3ToSnowflakeOperator` -> ['s3', 'snowflake'])."""
    toks = [x.lower() for x in _CAMEL.findall(op_type or "")]
    out: list[str] = []
    i = 0
    while i < len(toks):                          # the longest run of adjacent tokens that names a system: My+Sql, Big+Query, Dynamo+DB, Pub+Sub, Duck+DB
        for n in (3, 2, 1):
            k = _TOKEN_KINDS.get("".join(toks[i:i + n])) if i + n <= len(toks) else None
            if k:
                if k not in out:
                    out.append(k)
                i += n
                break
        else:
            i += 1
    return out


def kinds_for(op_type: str, base: set[str] | list[str] | None) -> list[str]:
    """The systems the operator names, then the execution kind(s) it was given, at most three. A generic execution kind (`sensor`, `sql`, `dagster`) is kept only when no system was found."""
    sys_ = system_kinds(op_type)
    rest = [b for b in sorted(base or []) if b not in sys_ and not (sys_ and b in _GENERIC)]
    return (sys_ + rest)[:MAX_KINDS] or sorted(base or [])[:MAX_KINDS]


_KINDS_RE = re.compile(r"kinds=\{([^}]*)\}")


def rewrite_kinds(deco: list[str], op_type: str) -> list[str]:
    """Replace the `kinds={...}` entries of a decorator argument list with one entry from `kinds_for` (adds one when the operator names a system and none was given)."""
    base: list[str] = []
    out: list[str] = []
    for d in deco:
        m = _KINDS_RE.fullmatch(d.strip())
        if m:
            base += [x.strip().strip("'\"") for x in m.group(1).split(",") if x.strip()]
        else:
            out.append(d)
    ks = kinds_for(op_type, base)
    if ks:
        out.append("kinds={" + ", ".join(repr(k) for k in ks) + "}")
    return out


# ---- code version ----------------------------------------------------------------------------------------------------------------------------------------------------------
# `args` (every constructor argument, defaults included, when the IR came from running Airflow) is left out: the static reader writes only what the file wrote, so the same DAG would get two
# versions from the two routes. What the task runs is the type, the callable, the templated fields (the command, the SQL, the paths) and the explicit arguments.
_CODE_FIELDS = ("type", "callable", "template_fields", "template_files", "op_args", "op_kwargs", "params")


def code_version(t: dict[str, Any]) -> str:
    """A 12-character digest of what the task runs. Stable across conversions of the same DAG (keys sorted; reprs only); changes when the callable, command, SQL or arguments change."""
    payload = {k: t.get(k) for k in _CODE_FIELDS if t.get(k) not in (None, {}, [])}
    if isinstance(payload.get("template_fields"), dict):         # a runtime IR lists every templated field, unset ones as None; the static IR lists the ones the file set
        payload["template_fields"] = {k: v for k, v in payload["template_fields"].items() if v not in (None, {}, [])}
        if not payload["template_fields"]:
            del payload["template_fields"]
    cal = payload.get("callable")
    if isinstance(cal, dict):                     # the source is what matters, not where the file was on the extracting machine
        payload["callable"] = {k: v for k, v in cal.items() if k in ("source", "name", "qualname")}
    blob = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


# ---- schedule period and freshness -----------------------------------------------------------------------------------------------------------------------------------------
def schedule_period_s(timetable: dict[str, Any] | None) -> float | None:
    """Seconds between runs of the DAG's schedule: a timedelta schedule's interval, else the longest gap between consecutive cron ticks over two weeks (so `1-5` weekday crons give the weekend gap).
    None for unscheduled, dataset-triggered, continuous and unreadable schedules."""
    tt = timetable or {}
    if tt.get("kind") in ("manual", "once", "asset_triggered", "dataset", "continuous", "other"):      # no regular ticks: no period, no freshness
        return None
    if tt.get("interval_seconds"):
        try:
            return float(tt["interval_seconds"])
        except (TypeError, ValueError):
            return None
    cron = tt.get("cron")
    if not isinstance(cron, str) or not cron.strip():
        return None
    presets = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
    cron = presets.get(cron.strip(), cron.strip())
    if cron.startswith("@"):
        return None
    try:
        import datetime as _dt
        from croniter import croniter
        it = croniter(cron, _dt.datetime(2025, 1, 6))         # a Monday, so weekly patterns start on a boundary
        prev = it.get_next(_dt.datetime)
        end = prev + _dt.timedelta(days=14 if len(cron.split()) < 6 else 1)
        gap = 0.0
        for _ in range(5000):
            nxt = it.get_next(_dt.datetime)
            gap = max(gap, (nxt - prev).total_seconds())
            if nxt > end:
                break
            prev = nxt
        if gap <= 0:
            return None
        return gap
    except Exception:                                           # noqa: BLE001 - croniter missing or a cron it cannot read: no policy, never a wrong one
        return None


def freshness_windows(timetable: dict[str, Any] | None, sla_s: float | None) -> tuple[float, float | None] | None:
    """(fail window, warn window) in seconds, or None. Fail: one missed run (2 x period), or the SLA (period + sla) when there is one. Warn: the period itself (a run is late)."""
    p = schedule_period_s(timetable)
    if not p:
        return None
    if sla_s:
        return float(p + float(sla_s)), None
    return float(2 * p), float(p)


def freshness_expr(timetable: dict[str, Any] | None, sla_s: float | None) -> str | None:
    """Decorator argument for an asset of a scheduled DAG, through runtime.py's `af_freshness` (which returns None on a Dagster without the new freshness API, so the asset still loads)."""
    w = freshness_windows(timetable, sla_s)
    if w is None:
        return None
    return f"freshness_policy=af_freshness({w[0]!r}, {w[1]!r})"


def freshness_minutes(timetable: dict[str, Any] | None, sla_s: float | None) -> int | None:
    """The registry components' `freshness_max_lag_minutes` (a time-window policy whose fail window is that many minutes): the same fail window, rounded up."""
    w = freshness_windows(timetable, sla_s)
    return None if w is None else max(1, int(-(-w[0] // 60)))


BACKFILL_EXPR = "backfill_policy=dg.BackfillPolicy.multi_run(max_partitions_per_run=1)"


# ---- params as launchpad config --------------------------------------------------------------------------------------------------------------------------------------------
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PY_KEYWORDS = {"False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue", "def", "del", "elif", "else", "except", "finally", "for", "from",
                "global", "if", "import", "in", "is", "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try", "while", "with", "yield"}
_CONFIG_RESERVED = {"model_config", "model_fields", "schema", "json", "dict", "copy", "construct", "validate"}


def _param_default(v: Any) -> Any:
    """An Airflow `Param` recorded as {'value': ..., 'schema': ...} (or a `__class__` Param repr) -> its default; a plain value stays."""
    if isinstance(v, dict) and "value" in v and ("schema" in v or v.get("__class__") == "Param"):
        return v.get("value")
    return v


def _annot(v: Any) -> str | None:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list) and all(isinstance(x, (str, int, float, bool)) for x in v):
        return "list"
    if isinstance(v, dict) and "repr" not in v:
        return "dict"
    return None


def config_class_name(dag_id: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in re.split(r"[^A-Za-z0-9]+", dag_id) if p) + "Params" if dag_id else "DagParams"


def params_config(dag_id: str, dag_params: dict[str, Any]) -> tuple[str, str] | None:
    """(class name, class source) of a `dg.Config` whose fields are the DAG's params, all `Optional` with default None. Only params whose names are Python identifiers and whose defaults are
    JSON-like are fields; None when there is none. Reserved keys (`__macros__`, `__schedule__`) are never fields."""
    fields: list[str] = []
    for k in sorted(dag_params or {}):
        if k.startswith("__") or not _IDENT.match(k) or k in _PY_KEYWORDS or k in _CONFIG_RESERVED:
            continue
        default = _param_default(dag_params[k])
        a = _annot(default)
        if a is None:
            continue
        desc = f"Airflow param `{k}` (DAG default {json.dumps(default, default=str)[:200]}); leave unset to keep it"
        fields.append(f"    {k}: Optional[{a}] = Field(default=None, description={desc!r})")
    if not fields:
        return None
    name = config_class_name(dag_id)
    src = (f"class {name}(dg.Config):\n"
           f"    \"\"\"Launchpad config for the Airflow params of DAG `{dag_id}`: a field you set overrides the DAG's default for this run (Airflow: trigger with config).\"\"\"\n\n"
           + "\n".join(fields) + "\n")
    return name, src


CONFIG_IMPORTS = "from typing import Optional\n\nfrom pydantic import Field\n"


# ---- failure e-mail ---------------------------------------------------------------------------------------------------------------------------------------------------------
def failure_email_sensor(dag_id: str, job_name: str, default_args: dict[str, Any] | None) -> str | None:
    """Airflow `email_on_failure` (True is Airflow's default when `email` is set) -> a run-failure sensor on the DAG's job that e-mails `email` through SMTP. Generated STOPPED: turn it on
    once the SMTP environment variables are set and Airflow's own alert for the DAG is off, so nobody gets two."""
    da = default_args or {}
    emails = da.get("email")
    if isinstance(emails, str):
        emails = [e.strip() for e in re.split(r"[,;]", emails) if e.strip()]
    if not emails or not isinstance(emails, list) or da.get("email_on_failure") is False:
        return None
    emails = [str(e) for e in emails if isinstance(e, str) and "@" in e]
    if not emails:
        return None
    nm = re.sub(r"[^A-Za-z0-9_]", "_", dag_id) + "_failure_email"
    desc = f"Airflow email_on_failure for DAG {dag_id}: e-mails {', '.join(emails)} when a run of job {job_name} fails (SMTP from AF_SMTP_HOST / AF_SMTP_PORT / AF_SMTP_USER / AF_SMTP_PASSWORD / AF_SMTP_FROM)"
    return (f"\n\n@dg.run_failure_sensor(name={nm!r}, default_status=dg.DefaultSensorStatus.STOPPED, description={desc!r})\n"
            f"def {nm}(context: dg.RunFailureSensorContext):\n"
            f"    if context.dagster_run.job_name == {job_name!r}:            # the jobs of this code location: only this DAG's job\n"
            f"        af_send_failure_email(context, {emails!r}, {dag_id!r})\n")


# ---- external lineage -------------------------------------------------------------------------------------------------------------------------------------------------------
# operator argument -> (role, key prefix). Only literal strings are used: a templated value (`{{ ds }}`) or anything not a plain string is skipped, never guessed.
_READ_ARGS = {"source_bucket_key": "s3", "s3_key": "s3", "s3_bucket": "s3", "source_objects": "gcs", "source_bucket": "gcs", "source_table": "table", "source_project_dataset_table": "bigquery"}
_WRITE_ARGS = {"dest_bucket_key": "s3", "dest_s3_key": "s3", "destination_bucket": "gcs", "destination_object": "gcs", "destination_project_dataset_table": "bigquery",
               "destination_dataset_table": "bigquery", "target_table": "table", "dest_table": "table", "table": "table", "table_name": "table"}
_SENSOR_READ_ARGS = {("bucket_name", "bucket_key"): "s3", ("bucket", "object"): "gcs"}
_KEY_PART = re.compile(r"[^A-Za-z0-9_]+")


def _key(prefix: str, *parts: str) -> list[str] | None:
    segs: list[str] = [prefix]
    for p in parts:
        for s in re.split(r"[/.]", p.replace("s3://", "").replace("gs://", "")):
            s = _KEY_PART.sub("_", s).strip("_")
            if s:
                segs.append(s)
    return segs if len(segs) > 1 else None


def _literal(v: Any) -> str | None:
    if isinstance(v, str) and v.strip() and "{{" not in v and "{%" not in v and "*" not in v:
        return v.strip()
    return None


def external_lineage(t: dict[str, Any]) -> tuple[list[list[str]], list[list[str]]]:
    """(keys the task reads, keys it writes) from literal operator arguments: S3 and GCS objects (with their bucket), BigQuery tables, and table names. An empty pair when nothing literal names one."""
    a = {**(t.get("args") or {}), **{k: v for k, v in (t.get("template_fields") or {}).items() if isinstance(v, str)}}
    reads: list[list[str]] = []
    writes: list[list[str]] = []
    for (b_arg, k_arg), pref in _SENSOR_READ_ARGS.items():
        b, k = _literal(a.get(b_arg)), _literal(a.get(k_arg))
        if k:
            key = _key(pref, *([b] if b and not k.startswith(("s3://", "gs://")) else []), k)
            if key:
                reads.append(key)
    for arg, pref in _READ_ARGS.items():
        v = _literal(a.get(arg))
        if v and arg not in ("s3_bucket", "source_bucket"):
            bucket = _literal(a.get("s3_bucket" if pref == "s3" else "source_bucket")) if not v.startswith(("s3://", "gs://")) else None
            key = _key(pref, *([bucket] if bucket else []), v)
            if key and key not in reads:
                reads.append(key)
    for arg, pref in _WRITE_ARGS.items():
        v = _literal(a.get(arg))
        if v:
            bucket = (_literal(a.get("dest_bucket_name")) if pref == "s3" else _literal(a.get("destination_bucket")) if arg == "destination_object" else None)
            if arg == "destination_bucket":
                continue                                         # the bucket alone is not an object; it prefixes destination_object
            key = _key(pref, *([bucket] if bucket and not v.startswith(("s3://", "gs://")) else []), v)
            if key and key not in writes:
                writes.append(key)
    return reads, writes


# ---- SQL check operators as asset checks -------------------------------------------------------------------------------------------------------------------------------
SQL_CHECK_RE = re.compile(r"^(SQL|Sql|BigQuery|Snowflake|Redshift|Postgres|Druid|Presto|Trino|Databricks)\w*CheckOperator$")
CHECK_NAME = "airflow_sql_check"


def is_sql_check(op_type: str) -> bool:
    return bool(SQL_CHECK_RE.match(op_type or ""))


def check_spec_expr(key: list[str], op_type: str) -> str:
    """`check_specs=` for a SQL check step: the check is on the step's own asset (the gate it already is), so the Checks tab shows each run's result."""
    return (f"check_specs=[dg.AssetCheckSpec({CHECK_NAME!r}, asset=dg.AssetKey({key!r}), "
            f"description='Airflow {op_type}: passes when the step does; a failed check fails the step and the run, as the Airflow task fails')]")


def check_wrap(body: str, op_type: str) -> str:
    """The step's body unchanged (it raises on a failed check, as Airflow does), then a passing check result. Used on bodies that return nothing."""
    inner = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
    return (f"    def _run_check():\n{inner}\n    _run_check()\n"
            f"    return dg.MaterializeResult(check_results=[dg.AssetCheckResult(check_name={CHECK_NAME!r}, passed=True, metadata={{'airflow_operator': {op_type!r}}})])")


# ---- runtime helpers (appended to runtime.py) -------------------------------------------------------------------------------------------------------------------------------
RUNTIME = '''


# ---- Dagster idioms (dagster_idioms.py): catalog and observability only, nothing here changes what a run does ----------------------------------------------------------
def af_freshness(fail_s, warn_s=None):
    """A time-window FreshnessPolicy (Dagster 1.11+): overdue after `fail_s` seconds without a materialization, late after `warn_s`. None on a Dagster without it, so the asset still loads."""
    import datetime as _dtm
    fp = getattr(dg, "FreshnessPolicy", None)
    tw = getattr(fp, "time_window", None)
    if tw is None:
        return None
    try:
        return tw(fail_window=_dtm.timedelta(seconds=fail_s), warn_window=_dtm.timedelta(seconds=warn_s) if warn_s and warn_s < fail_s else None)
    except Exception:                                           # noqa: BLE001
        return None


def af_params(defaults, config):
    """The task's Airflow params with the launchpad's set fields on top (an unset field is None and keeps the DAG's default)."""
    out = dict(defaults or {})
    if config is not None:
        try:
            vals = config.model_dump()
        except AttributeError:
            vals = dict(config.__dict__)
        out.update({k: v for k, v in vals.items() if v is not None})
    return out


def af_output_metadata(context, value):
    """Row count and schema of the value an asset returns, as materialization metadata (never the value itself). Silent when the value has no length or the context takes no metadata."""
    if value is None or isinstance(value, (dg.Output, dg.MaterializeResult, str, bytes)):
        return value
    md = {"airflow/value_type": type(value).__name__}
    try:
        cols = getattr(value, "columns", None)
        dtypes = getattr(value, "dtypes", None)
        if cols is not None and dtypes is not None and hasattr(value, "shape"):
            md["dagster/row_count"] = int(value.shape[0])
            try:
                md["dagster/column_schema"] = dg.TableSchema(columns=[dg.TableColumn(name=str(c), type=str(t)) for c, t in zip(list(cols), list(dtypes))])
            except Exception:                                   # noqa: BLE001
                pass
        elif isinstance(value, (list, tuple, set, frozenset, dict)):
            md["dagster/row_count"] = len(value)
    except Exception:                                           # noqa: BLE001
        pass
    try:
        context.add_output_metadata(md)
    except Exception:                                           # noqa: BLE001 - a multi-output step or an op context without a single output: no metadata, same value
        pass
    return value


def af_send_failure_email(context, to, dag_id):
    """Airflow's email_on_failure: one e-mail per failed run, through SMTP settings named by environment variables (no value in code)."""
    import os as _os
    import smtplib
    from email.message import EmailMessage
    host = _os.environ.get("AF_SMTP_HOST")
    if not host:
        context.log.warning("email_on_failure: AF_SMTP_HOST is not set; no e-mail sent")
        return
    msg = EmailMessage()
    msg["Subject"] = f"[Dagster] {dag_id}: run {context.dagster_run.run_id} failed"
    msg["From"] = _os.environ.get("AF_SMTP_FROM", "dagster@localhost")
    msg["To"] = ", ".join(to)
    err = getattr(getattr(context, "failure_event", None), "message", "") or ""
    msg.set_content(f"Job {context.dagster_run.job_name} (Airflow DAG {dag_id}) failed.\\n\\nRun: {context.dagster_run.run_id}\\n{err[:4000]}")
    with smtplib.SMTP(host, int(_os.environ.get("AF_SMTP_PORT", "25"))) as s:
        if _os.environ.get("AF_SMTP_STARTTLS", "1") != "0":
            try:
                s.starttls()
            except smtplib.SMTPException:
                pass
        if _os.environ.get("AF_SMTP_USER"):
            s.login(_os.environ["AF_SMTP_USER"], _os.environ.get("AF_SMTP_PASSWORD", ""))
        s.send_message(msg)
'''
