"""Dagster idioms for a converted pipeline: lineage specs, kinds, connection resources, launchpad config, schedule, pool, retry, tags and owners.

Everything here is read from the export. A value that depends on a record (`${record:...}`) or on a function is not a fixed location, so it gets no lineage
asset: the lineage shows only the sources and destinations a reader could name from the pipeline alone. Runtime parameters resolve to their exported defaults.
"""
from __future__ import annotations

import keyword
import re

from .model import Pipeline, Stage, slug

_PARAM = re.compile(r"\$\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}")
_KEY_PART = re.compile(r"[^A-Za-z0-9_\-]+")

# JDBC scheme -> Dagster kind (the kind names the Dagster UI has icons for)
_DB_KIND = {"mysql": "mysql", "mariadb": "mariadb", "postgresql": "postgres", "sqlserver": "sqlserver", "oracle": "oracle", "db2": "db2",
            "snowflake": "snowflake", "redshift": "redshift", "sqlite": "sqlite", "h2": "h2", "hive2": "hive", "impala": "impala", "databricks": "databricks"}

# stage class (regex) -> kind for stages that talk to a service but have no fixed location the lineage can name
_CLASS_KIND = [(r"^AmazonS3", "s3"), (r"^(Kafka|MultiKafka)", "kafka"), (r"^Elastic[sS]earch", "elasticsearch"), (r"^Mongo", "mongodb"),
               (r"^Force", "salesforce"), (r"^Snowflake", "snowflake"), (r"^DatabricksDeltaLake", "delta"), (r"^(Hdfs|Hive)", "hive"),
               (r"^(Http|RestService)", "http"), (r"^(SpoolDir|LocalFileSystem|FileTail|Directory)", "file")]

# polling origins: a micro-batch per run, so a schedule at the polling interval is the natural trigger
_POLL_MS = ("pollingInterval", "pollInterval", "conf.pollingInterval")


def resolve(v, consts: dict) -> str | None:
    """A configuration value with ${PARAM} replaced by the parameter's exported default; None when anything dynamic is left."""
    if not isinstance(v, str) or not v.strip():
        return None
    out = _PARAM.sub(lambda m: str(consts.get(m.group(1), m.group(0))), v)
    return None if "${" in out else out.strip()


def _pick(c: dict, suffix: str):
    for k, v in c.items():
        if k == suffix or k.endswith("." + suffix):
            return v
    return None


def _part(s: str) -> str:
    return _KEY_PART.sub("_", s).strip("_")


def _parts(*xs: str, sep: str = r"[/.]") -> list[str] | None:
    out = []
    for x in xs:
        for seg in re.split(sep, x or ""):
            p = _part(seg)
            if p:
                out.append(p)
    return out or None


def db_kind(s: Stage, consts: dict) -> str | None:
    url = resolve(_pick(s.conf, "connectionString"), consts) or ""
    m = re.match(r"^jdbc:([a-z0-9]+):", url)
    if m:
        return _DB_KIND.get(m.group(1), m.group(1))
    drv = str(_pick(s.conf, "driverClassName") or "").lower()          # the URL was removed from the export (credentials): the driver still names the database
    return next((k for frag, k in _DRIVER_KIND if frag in drv), None)


_DRIVER_KIND = [("mysql", "mysql"), ("mariadb", "mariadb"), ("postgresql", "postgres"), ("sqlserver", "sqlserver"), ("oracle", "oracle"), ("db2", "db2"),
                ("snowflake", "snowflake"), ("redshift", "redshift"), ("sqlite", "sqlite"), ("hive", "hive"), ("impala", "impala"), ("databricks", "databricks")]
_TABLE_KINDS = set(_DB_KIND.values()) | {"jdbc", "delta", "mariadb"}


def location_meta(key: list[str], kind: str) -> dict:
    """Standard Dagster metadata for a lineage asset: dagster/uri for object stores and directories, dagster/table_name for tables."""
    if kind == "s3" and len(key) > 1:
        return {"dagster/uri": "s3://" + "/".join(key[1:])}
    if kind == "file" and len(key) > 1:
        return {"dagster/uri": "file:///" + "/".join(key[1:])}
    if kind in _TABLE_KINDS and len(key) > 1:
        return {"dagster/table_name": ".".join(key[1:])}
    return {}


def _table(kind: str | None, table: str | None, schema: str | None = None) -> tuple[list[str], str] | None:
    if not table or "%" in table or "*" in table:
        return None
    k = kind or "jdbc"
    p = _parts(*(x for x in (schema, table) if x))
    return ([k, *p], k) if p else None


def _location(s: Stage, consts: dict) -> list[tuple[list[str], str]]:
    """(asset key parts, kind) for each fixed location the stage reads or writes."""
    c, cls, r = s.conf, s.cls, (lambda key: resolve(_pick(s.conf, key), consts))
    if cls in ("AmazonS3DSource", "AmazonS3DTarget"):
        b = r("bucket") or r("bucketTemplate")
        if b:
            prefix = r("commonPrefix") if _pick(c, "commonPrefix") else ""
            return [] if prefix is None else [(["s3", *_parts(b, prefix or "", sep="/")], "s3")]
    if cls == "TableJdbcDSource":
        kind = db_kind(s, consts)
        out = []
        for t in c.get("tableJdbcConfigBean.tableConfigs") or []:
            if isinstance(t, dict):
                hit = _table(kind, resolve(t.get("tablePattern"), consts), resolve(t.get("schema"), consts))
                if hit:
                    out.append(hit)
        return out
    if cls == "JdbcDTarget":
        hit = _table(db_kind(s, consts), r("tableNameTemplate"), r("schema"))
        return [hit] if hit else []
    if cls == "SnowflakeDTarget":
        hit = _table("snowflake", r("config.snowflake.table") or r("table"), r("config.snowflake.schema"))
        return [hit] if hit else []
    if cls == "DatabricksDeltaLakeDTarget":
        hit = _table("delta", r("config.destinationConfig.table"))
        return [hit] if hit else []
    if cls in ("MultiKafkaDSource", "KafkaDSource"):
        topics = _pick(c, "topicList") or ([_pick(c, "topic")] if _pick(c, "topic") else [])
        return [(["kafka", *_parts(t)], "kafka") for t in (resolve(x, consts) for x in topics if isinstance(x, str)) if t and _parts(t)]
    if cls == "KafkaDTarget" and str(c.get("conf.runtimeTopicResolution")).lower() != "true":
        t = r("conf.topic")
        return [(["kafka", *_parts(t)], "kafka")] if t and _parts(t) else []
    if cls == "ElasticsearchDSource":
        i = r("conf.index")
        return [(["elasticsearch", *_parts(i)], "elasticsearch")] if i and _parts(i) else []
    if cls in ("ElasticSearchDTarget", "ElasticsearchDTarget"):
        i = r("indexTemplate")
        return [(["elasticsearch", *_parts(i)], "elasticsearch")] if i and _parts(i) else []
    if cls in ("MongoDBDSource", "MongoDBDTarget"):
        d, col = r("database"), r("collection")
        return [(["mongodb", *_parts(d), *_parts(col)], "mongodb")] if d and col and _parts(d) and _parts(col) else []
    if cls == "ForceDSource":
        m = re.search(r"\bFROM\s+([A-Za-z0-9_]+)", str(c.get("forceConfig.soqlQuery") or ""), re.I)
        return [(["salesforce", m.group(1)], "salesforce")] if m else []
    if cls == "SpoolDirDSource":
        d = r("conf.spoolDir") or r("spoolDir")
        return [(["file", *_parts(d)], "file")] if d and _parts(d) else []
    if cls == "LocalFileSystemDTarget":
        d = r("dirPathTemplate")
        return [(["file", *_parts(d)], "file")] if d and _parts(d) else []
    return []


def lineage(p: Pipeline, skip: set[str]) -> tuple[list[tuple[str, list[str], str]], list[tuple[str, list[str], str]]]:
    """(sources, destinations): (stage instance, asset key parts, kind). Stages in `skip` are registry component assets, which carry their own lineage."""
    consts = {k: v for k, v in p.constants.items() if k not in p.secret_constants}
    src, dst = [], []
    for s in p.stages:
        if s.instance in skip:
            continue
        for key, kind in _location(s, consts):
            (src if s.role == "origin" else dst if s.role == "destination" else []).append((s.instance, key, kind))
    return src, dst


def kinds(p: Pipeline) -> list[str]:
    """`streamsets` plus up to three kinds for the services the pipeline's stages talk to, origin first."""
    consts = {k: v for k, v in p.constants.items() if k not in p.secret_constants}
    out: list[str] = []
    order = sorted(p.stages, key=lambda s: {"origin": 0, "destination": 1}.get(s.role, 2))
    for s in order:
        k = db_kind(s, consts) if re.match(r"^(Jdbc|TableJdbc|Mysql)", s.cls) else None
        if k is None:
            k = next((kd for rx, kd in _CLASS_KIND if re.search(rx, s.cls)), None)
        if k and k not in out:
            out.append(k)
    return ["streamsets"] + out[:3]


def schedule(p: Pipeline, shape: str, origin_ok: bool) -> tuple[str, str] | None:
    """(cron, reason) for a stopped schedule, or None. Control Hub job schedules are not in the export, so this is a starting point to edit and turn on."""
    if not origin_ok or shape == "unbounded":
        return None
    for s in p.stages:
        if s.role != "origin":
            continue
        for key in _POLL_MS:
            v = s.conf.get(key) if key in s.conf else _pick(s.conf, key)
            try:
                minutes = int(float(v)) // 60000
            except (TypeError, ValueError):
                continue
            if 1 <= minutes < 60 and 60 % minutes == 0:
                return f"*/{minutes} * * * *", f"{s.instance} polls every {minutes} minute(s)"
            if minutes >= 60 and minutes % 60 == 0 and 24 % (minutes // 60) == 0:
                return f"0 */{minutes // 60} * * *", f"{s.instance} polls every {minutes // 60} hour(s)"
    if shape == "polling":
        return "0 * * * *", "continuous origin read as micro-batches: hourly until you set the polling interval you need"
    return "0 0 * * *", "bounded pipeline: daily until you set the Control Hub job's schedule"


def retry(p: Pipeline) -> str | None:
    """RetryPolicy source for Retry Pipeline on Error. StreamSets retries forever by default (-1); a Dagster run retries a bounded number of times."""
    if not p.should_retry:
        return None
    n = p.retry_attempts if 0 < p.retry_attempts <= 10 else 3
    return f"dg.RetryPolicy(max_retries={n}, delay=30, backoff=dg.Backoff.EXPONENTIAL)"


def tags(p: Pipeline) -> dict[str, str]:
    out = {"streamsets/pipeline_id": _tag_value(p.id)}
    if p.execution_mode:
        out["streamsets/execution_mode"] = _tag_value(p.execution_mode)
    for lb in p.labels:
        k = _part(str(lb))[:60]
        if k:
            out[f"streamsets_label/{k}"] = ""
    return out


def _tag_value(v: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.\-]", "_", str(v))[:63]


def owners(p: Pipeline) -> list[str]:
    """The pipeline's creator, when the export gives an email address (Dagster owners are emails or team:names)."""
    c = p.creator.strip()
    return [c] if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", c) else []


def config_fields(consts: dict) -> dict[str, str]:
    """Launchpad field name -> parameter name for each runtime parameter that can be a Python identifier (others stay environment-only)."""
    import dagster as dg
    reserved = set(dir(dg.Config)) | {"model_config", "model_fields"}
    out = {}
    for k in consts:
        f = k if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", k) else None
        if f and not keyword.iskeyword(f) and f not in reserved and not f.startswith("model_"):
            out[f] = k
    return out


def config_class(name: str, fields: dict[str, str], consts: dict) -> str:
    cls = "".join(w.capitalize() for w in name.split("_")) + "Config"
    body = "\n".join(f"    {f}: str | None = Field(default=None, description={('Runtime parameter ' + k + ' (exported default: ' + repr(str(consts[k]))[:80] + ')')!r})"
                     for f, k in fields.items())
    return (f"class {cls}(dg.Config):\n    \"\"\"Runtime parameters to override from the launchpad. Unset fields use SDC_PARAM_<NAME>, then the exported default.\"\"\"\n"
            + (body or "    pass") + "\n"), cls


def resource_key(scheme: str, url: str, taken: set[str]) -> str:
    """A readable resource key for one SQL connection: <kind>_<database>."""
    db = re.split(r"[/;?]", re.sub(r"^jdbc:[a-z0-9]+:(//)?", "", url))
    name = slug(db[1] if len(db) > 1 and db[1] else db[0].split(":")[0])[:30] or "db"
    base = f"{_DB_KIND.get(scheme, scheme or 'sql')}_{name}"
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    taken.add(key)
    return key


def period_seconds(cron: str) -> int | None:
    """The interval of a cron this module generates (*/N minutes, every N hours, hourly, daily); None for anything else."""
    m = re.fullmatch(r"\*/(\d+) \* \* \* \*", cron)
    if m:
        return int(m.group(1)) * 60
    m = re.fullmatch(r"0 \*/(\d+) \* \* \*", cron)
    if m:
        return int(m.group(1)) * 3600
    return {"0 * * * *": 3600, "0 0 * * *": 86400}.get(cron)


def freshness(period: int | None) -> str | None:
    """A time-window freshness policy for a pipeline expected every `period` seconds: warn after one period without a materialization, fail after two."""
    if not period:
        return None
    return f"dg.FreshnessPolicy.time_window(fail_window=datetime.timedelta(seconds={2 * period}), warn_window=datetime.timedelta(seconds={period}))"
