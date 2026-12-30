"""Estate -> Dagster project. One asset per pipeline; every stage becomes a runtime call, a translated-with-caveat call, or a loud stub."""

import json
import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import idioms
from .components_emit import is_transformer
from .el import Untranslatable, is_dynamic, translate
from .model import Estate, Pipeline, Stage, slug

CONVERTED, REVIEW, UNMAPPED = "converted", "review", "unmapped"

# The registry release a generated project pins when it uses a field or behaviour added in templates PRs #135-#148 (released together as 0.10.227:
# dataframe_to_databricks insert by name, merge_schema, create-on-append and CDC op codes; aws_s3_resource addressing_style; mongodb_reader offset_type;
# elasticsearch_reader basic auth, query_mode substitute and offset_type; initial_offset taken as written; dataframe_to_table operation; database_query
# offset_column; dataframe_to_snowflake / mongodb_writer / elasticsearch_asset / dataframe_to_s3 fields; sql_url_resource no_parameters; salesforce_resource
# auth_mode soap). Everything else pins REGISTRY_BASE.
REGISTRY_BASE, REGISTRY_NEXT = "0.10.206", "0.10.229"
REGISTRY_CDC = "0.10.232"         # cdc_events_to_dataframe, mysql_cdc_monitor initial_offset / ignore_table_patterns / parquet transport, hive_table_sync (templates #196, #204)
REGISTRY_RULES = "0.10.230"          # automation_condition_applicator: preset rules take allow_selection (templates PR #167)
# The newest dagster-community-components release on PyPI. Raise it when a release lands: options gated on a later release switch on then.
REGISTRY_RELEASED = "0.10.321"
# 0.10.234 (templates #229, #239, #256): xml_parser `flatten_leaves` (the generic name of `streamsets_flatten`, now a deprecated alias),
# cdc_events_to_dataframe `metadata_prefix` / `on_metadata_collision` and nullable Int64 columns, dataframe_to_parquet `{run_id}` in file_path.
REGISTRY_234 = "0.10.234"
REGISTRY_GENERIC_NAMES = REGISTRY_234
REGISTRY_CASSANDRA = "0.10.321"      # cassandra_writer null_values: keep, UUID text converted to a uuid column (templates PR #657)
# The prefix the MySQL Binary Log route gives cdc_events_to_dataframe's metadata columns, so a source column named `table` or `schema` is kept.
CDC_META_PREFIX = "_sdc_"


def _released(version: str) -> bool:
    return tuple(int(x) for x in REGISTRY_RELEASED.split(".")) >= tuple(int(x) for x in version.split("."))

# The frame column a CDC-capable sink reads the record header `sdc.operation.type` from (rt.frame_sink writes it; the component strips it).
OP_COLUMN = "__sdc_operation_type"

# origins that never finish on their own: the pipeline is a continuous stream, not a batch
STREAMING_ORIGINS = {
    "MysqlDSource": "MySQL binary-log CDC", "OracleCDCDSource": "Oracle CDC", "PostgreSQLCDCDSource": "PostgreSQL CDC",
    "SQLServerCDCDSource": "SQL Server CDC", "MongoDBOplogDSource": "MongoDB oplog",
    "KafkaMultiDSource": "Kafka multi-topic consumer", "KinesisDSource": "Kinesis consumer", "JmsDSource": "JMS consumer",
    "MqttClientDSource": "MQTT subscriber", "RabbitDSource": "RabbitMQ consumer", "PulsarDSource": "Pulsar consumer",
    "HttpServerDSource": "HTTP server", "WebSocketServerDSource": "WebSocket server", "RestServiceDSource": "REST service",
    "GoogleCloudPubSubDSource": "Google Pub/Sub",
    "TcpServerDSource": "TCP server", "UDPDSource": "UDP source", "CoapServerDSource": "CoAP server",
}
# origins that poll forever in StreamSets but can be read as one batch of what exists when the run starts
BATCHED_CONTINUOUS = {"ElasticsearchDSource": "Elasticsearch", "MongoDBDSource": "MongoDB", "HttpClientDSource": "HTTP client (polling)", "SpoolDirDSource": "Directory", "JythonDSource": "Jython scripting", "FileTailDSource": "File tail", "MultiKafkaDSource": "Kafka consumer", "KafkaDSource": "Kafka consumer (single topic)"}
SCRIPTS = {"GroovyDSource": "Groovy", "JavaScriptDSource": "JavaScript"}
SUGGEST = {
    "HdfsDTarget": "write to object storage (fsspec) or load the warehouse directly; Hadoop is usually being retired in the same move",
    "HiveMetadataDProcessor": "Hive drift handling belongs to the warehouse load; replace it with a schema-sync step",
    "HiveMetastoreDTarget": "see HiveMetadataDProcessor", "HiveQueryDExecutor": "run the query through the warehouse resource",
    "CassandraDTarget": "the registry's cassandra_writer runs it when it is the pipeline's only destination, with a literal table and field mappings and no TLS. Written by hand: leave "
                        "null and missing fields out of each INSERT, because writing a null deletes the stored value (cassandra_writer needs null_values: keep for that)",
}


@dataclass
class Item:
    kind: str                 # pipeline | stage
    source: str
    artifact: str
    status: str
    caveat: str = ""
    notes: list[str] = field(default_factory=list)
    expected: dict = field(default_factory=dict)


@dataclass
class Result:
    code: str = ""
    items: list[Item] = field(default_factory=list)
    questions: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)        # path under src/<pkg>/ -> text (hand-written stage replacements)


class _Stub(Exception):
    pass


def _el(v, *, rec: bool = True) -> str:
    """Python lambda source for a config value that may hold EL."""
    return f"lambda rec=None, f=None: {translate(v)}"


def _L(v) -> str:
    return _el(v)


def _lanes(s: Stage) -> str:
    return f"inputs={s.inputs!r}, outputs={s.outputs!r}"


def _pre(s: Stage) -> str:
    out = ""
    if s.preconditions:
        out += ", pre=[" + ", ".join(_el(p) for p in s.preconditions) + "]"
    req = [x for x in (s.conf.get("stageRequiredFields") or []) if isinstance(x, str)]
    return out + (f", req={req!r}" if req else "")


def _pick(c: dict, suffix: str, default=None):
    """A property whose name ends with `suffix` (data-format settings sit under different prefixes per stage and version)."""
    for k, v in c.items():
        if k == suffix or k.endswith("." + suffix):
            return v
    return default


def _log_mode(c: dict) -> str:
    mode = _pick(c, "logMode") or "COMMON_LOG_FORMAT"
    if mode == "GROK":
        import re as _re
        gl = _pick(c, "grokPatternList")                      # the 6.x property: a list of patterns
        g = ((gl[0] if isinstance(gl, list) and gl else None) or _pick(c, "grokPattern") or "").strip()
        m = _re.fullmatch(r"%\{(COMMONAPACHELOG|COMBINEDAPACHELOG)\}", g)
        if not m:
            raise _Stub(f"grok pattern {g!r} is not translated (COMMONAPACHELOG and COMBINEDAPACHELOG are)")
        return m.group(1)
    if mode in ("COMMON_LOG_FORMAT", "COMBINED_LOG_FORMAT"):
        return mode
    raise _Stub(f"log mode {mode} is not translated")


def _uparams(c: dict) -> dict:
    """A scripting stage's `userParams` (script parameters read as sdc.userParams), a list of {key, value} in an export."""
    up = c.get("userParams") or c.get("scriptConf.params") or []
    return {str(r["key"]): r.get("value") for r in up if isinstance(r, dict) and r.get("key")} if isinstance(up, list) else dict(up)


def _delimited(c: dict) -> tuple[str, bool, str]:
    fmt = _pick(c, "dataFormat") or "DELIMITED"
    if fmt == "LOG":
        return fmt, False, ","
    if fmt not in ("DELIMITED", "JSON"):
        raise _Stub(f"data format {fmt} is not translated (DELIMITED, JSON and LOG are)")
    ff = _pick(c, "csvFileFormat") or "CSV"
    delim = {"CSV": ",", "TDF": "\t", "CUSTOM": _pick(c, "csvCustomDelimiter") or ","}.get(ff)
    if delim is None:
        raise _Stub(f"CSV file format {ff} is not translated")
    return fmt, (_pick(c, "csvHeader") or "NO_HEADER") == "WITH_HEADER", delim


def _csv(c: dict) -> str:
    """The `csv=` argument of a text origin: the delimited-reading settings that differ from the runtime's defaults."""
    if (_pick(c, "dataFormat") or "DELIMITED") != "DELIMITED":
        return ""
    limit = _pick(c, "csvMaxObjectLen")
    o = {"skip_header": (_pick(c, "csvHeader") or "") == "IGNORE_HEADER", "extra": bool(_pick(c, "csvAllowExtraColumns")), "skip_lines": int(_pick(c, "csvSkipStartLines") or 0),
         "null": (_pick(c, "nullConstant") or "\\N") if _pick(c, "parseNull") else None, "limit": 1024 if limit in (None, "") else max(int(limit), 0)}
    unset = {"skip_header": False, "extra": False, "skip_lines": 0, "null": None, "limit": 1024}
    o = {k: v for k, v in o.items() if v != unset[k]}
    if o.get("extra") and (_pick(c, "csvExtraColumnPrefix") or "_extra_") != "_extra_":
        raise _Stub("extra columns with a prefix other than _extra_ are not translated")
    return f", csv={o!r}" if o else ""


def _err(s: Stage) -> str:
    return f", on_error={s.on_error or 'TO_ERROR'!r}"


def _conn(c: dict, prefix: str, name: str):
    """A JDBC connection property: Data Collector 6.x writes `<prefix>.connection.<name>`, older versions `<prefix>.<name>`."""
    return c.get(f"{prefix}.connection.{name}") or c.get(f"{prefix}.{name}")


def _url(s: Stage, prefix: str) -> str:
    c = s.conf
    url = _conn(c, prefix, "connectionString")
    user, pw = _conn(c, prefix, "username") or "", _conn(c, prefix, "password") or ""
    if not url:
        raise _Stub("no JDBC connection string in the stage configuration")
    return f"lambda: rt.sa_url({s.instance!r}, ({translate(url)}), ({translate(user) if user else repr('')}), ({translate(pw) if pw and pw != '<redacted>' else 'rt.stage_secret(' + repr(s.instance) + ', ' + repr('PASSWORD') + ')' if pw else repr('')}))"


def _rows(v):
    return [x for x in (v or []) if isinstance(x, dict) and x]


def emit(p: Pipeline, s: Stage, files: dict | None = None) -> tuple[str, list[str]]:
    """(python call, caveats) for one stage; raises _Stub with the reason when the stage is not translated."""
    c, n = s.conf, []
    lanes, pre, err = _lanes(s), _pre(s), _err(s)
    cls, I = s.cls, repr(s.instance)

    if cls in STREAMING_ORIGINS:
        raise _Stub(f"{STREAMING_ORIGINS[cls]} is a continuous origin; a Dagster run is a batch. Keep it running (tier 1) or pick a micro-batch design"
                    + (f"; {SUGGEST[cls]}" if cls in SUGGEST else ""))
    if cls == "JythonDProcessor":
        if (c.get("scriptRecordType") or "NATIVE_OBJECTS") != "NATIVE_OBJECTS":
            raise _Stub("Jython with SDC_RECORDS record type is not translated (NATIVE_OBJECTS is)")
        n.append("the script runs unchanged under CPython, not Jython: Python 2 syntax, Java imports and Jython-only calls fail at run time; review it")
        if "sdc.createBatch" in str(c.get("script")):
            raise _Stub("script builds its own batches (origin-style API)")
        return (f"rt.jython_processor(run, {I}, {str(c.get('script') or '')!r}, {str(c.get('initScript') or '')!r}, {str(c.get('destroyScript') or '')!r}, "
                f"{c.get('processingMode') or 'BATCH'!r}, user_params={_uparams(c)!r}, {lanes}, events={s.events!r}{err}{pre})"), n
    if cls == "JavaScriptDProcessor":
        if (c.get("processingMode") or "BATCH") != "BATCH" or (c.get("scriptRecordType") or "NATIVE_OBJECTS") != "NATIVE_OBJECTS":
            raise _Stub("JavaScript is translated for BATCH mode with NATIVE_OBJECTS records")
        if files is not None:
            from .jstopy import Unsupported, transpile
            try:
                src = transpile(str(c.get("script") or ""), str(c.get("initScript") or ""))
                mod = f"scr_{slug(p.title)}_{slug(s.instance)}"
                files[f"scripts/{mod}.py"] = f'"""JavaScript Evaluator {s.instance} of {p.title!r}, transpiled to Python."""\n' + src
                n.append("translated from JavaScript to Python (scripts/" + mod + ".py): JavaScript semantics (truthiness, +, ==, undefined, string and array methods) come from jsrt; "
                         "records cross as JSON; Java objects do not exist. Review it like code you inherited")
                return f"rt.script_native(run, {I}, scr.{mod}, user_params={_uparams(c)!r}, {lanes}, events={s.events!r}{err}{pre})", n
            except Unsupported as why:
                n.append(f"not transpilable to Python ({why}): runs in QuickJS instead")
        n.append("the script runs in QuickJS, not Nashorn: records cross as JSON (dates and decimals become strings) and Java objects do not exist; review it")
        return f"rt.js_processor(run, {I}, {str(c.get('script') or '')!r}, {str(c.get('initScript') or '')!r}, user_params={_uparams(c)!r}, {lanes}, events={s.events!r}{err}{pre})", n

    if cls == "JythonDSource":
        if (c.get("scriptConf.scriptRecordType") or "NATIVE_OBJECTS") != "NATIVE_OBJECTS":
            raise _Stub("Jython origin with SDC_RECORDS record type is not translated")
        params = {r.get("key"): r.get("value") for r in _rows(c.get("scriptConf.params")) if r.get("key")}
        n.append("a scripting origin polls forever in StreamSets; here one run is one poll (the script's loop ends after its first processed batch). Schedule the asset at the script's interval")
        n.append("the script runs under CPython, not Jython; review it")
        return f"rt.jython_origin(run, {I}, {str(c.get('script') or '')!r}, {params!r}, outputs={s.outputs!r}, events={s.events!r})", n

    if cls == "LocalLookupDProcessor":
        table = {str(r.get("key")): r.get("value") for r in _rows(c.get("conf.values"))}
        lk = [(r.get("keyExpr"), r.get("outputFieldPath")) for r in _rows(c.get("conf.lookups"))]
        if not lk:
            raise _Stub("no lookups configured")
        n.append("a key with no entry leaves the output field unset (checked against Data Collector 6.4.1)")
        return f"rt.local_lookup(run, {I}, {table!r}, [{', '.join(f'({_el(a)}, {b!r})' for a, b in lk)}], {lanes}{err}{pre})", n

    if cls in ("HttpDProcessor", "HttpClientDTarget", "AnodotDTarget"):
        if (c.get("conf.dataFormat") or "JSON") != "JSON":
            raise _Stub(f"HTTP data format {c.get('conf.dataFormat')} is not translated (JSON is)")
        method = c.get("conf.httpMethod") or "GET"
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"):
            raise _Stub(f"HTTP method {method} (an expression or unsupported verb) is not translated")
        auth = c.get("conf.client.authType") or "NONE"
        if auth == "BASIC":
            u, pw = c.get("conf.client.basicAuth.username"), c.get("conf.client.basicAuth.password")
            afn = (f"lambda: (({translate(u) if u else repr('')}), ({translate(pw) if pw and pw != '<redacted>' else f'rt.stage_secret({s.instance!r}, ' + repr('PASSWORD') + ')'}))")
        elif auth == "NONE":
            afn = "lambda: None"
        else:
            raise _Stub(f"authentication {auth} is not translated (NONE and BASIC are)")
        if (c.get("conf.pagination.mode") or "NONE") != "NONE":
            raise _Stub("pagination is not translated")
        hdrs = "lambda rec=None, f=None: {" + ", ".join(f"{h['key']!r}: ({translate(h.get('value') or '')})" for h in _rows(c.get("conf.headers")) if h.get("key")) + "}"
        n.append("retry/backoff, timeout, TLS and logging settings are not applied (requests defaults, 60 s timeout)")
        if c.get("conf.client.useProxy"):
            n.append("the stage's proxy setting is not applied; set HTTPS_PROXY/HTTP_PROXY where the code location runs")
        url = c.get("conf.resourceUrl")
        if not url:
            raise _Stub("no resource URL")
        if cls == "HttpDProcessor":
            body = c.get("conf.requestBody")
            n.append("response headers are not captured and an HTTP error status sends the record to the error policy")
            return (f"rt.http_processor(run, {I}, {_el(url)}, {method!r}, {_el(body) if body else 'None'}, {hdrs}, {afn}, {c.get('conf.outputField') or '/response'!r}, "
                    f"{lanes}{err}{pre})"), n
        if cls == "AnodotDTarget":
            n.append("vendor destination (Anodot): translated as the HTTP POST it sends; the agent offset callback (conf.agentOffsetUrl) is not performed")
        mode = c.get("conf.dataGeneratorFormatConfig.jsonMode") or "MULTIPLE_OBJECTS"
        n.append(f"body is JSON ({'an array' if mode == 'ARRAY_OBJECTS' else 'one object per line'}); the response is ignored and an HTTP error status sends the batch's records to the error policy")
        return (f"rt.http_target(run, {I}, {_el(url)}, {method!r}, {hdrs}, {afn}, {mode!r}, {bool(c.get('conf.singleRequestPerBatch'))}, "
                f"{_lanes(s).split(', outputs')[0]}{err}{pre})"), n

    if cls in SCRIPTS:
        raise _Stub(f"{SCRIPTS[cls]} script evaluator: the script is not translated (script is in the manifest notes)")
    if cls in SUGGEST:
        raise _Stub(f"{cls} is not translated; {SUGGEST[cls]}")

    if cls == "AmazonS3DSource":
        fmt = _pick(c, "dataFormat") or "DELIMITED"
        if fmt not in ("DELIMITED", "JSON"):
            raise _Stub(f"data format {fmt} is not translated (DELIMITED and JSON are)")
        ff = _pick(c, "csvFileFormat") or "CSV"
        delim = {"CSV": ",", "TDF": "\t", "CUSTOM": _pick(c, "csvCustomDelimiter") or ","}.get(ff)
        if delim is None:
            raise _Stub(f"CSV file format {ff} is not translated")
        if (_pick(c, "postProcessing") or "NONE") != "NONE":
            n.append("post-processing (archive/delete after reading) is not performed")
        n.append("objects are read in LastModified order and each run continues after the last object of the previous run (stored as asset metadata)")
        ep = _pick(c, "nonRegionalEndpoint") or _pick(c, "regionalEndpoint") or c.get("s3ConfigBean.s3Config.endpoint")
        n.append("the S3 client comes from the registry's aws_s3_resource (a dagster-aws S3Resource; needs dagster-community-components>=" + REGISTRY_NEXT + ")")
        if ep or _pick(c, "usePathAddressModel"):
            n.append("custom S3 endpoint or path-style addressing: the resource's addressing_style: path (checked against MinIO through fsspec before the move to the resource; "
                     "the resource path is run against a fake S3 client only)")
        key, sec = _pick(c, "awsAccessKeyId"), _pick(c, "awsSecretAccessKey")
        keyfn = f", key_fn={_el(key)}, secret_fn={_el(sec)}" if key and key != "<redacted>" and sec else ""
        if key == "<redacted>" or (sec == "<redacted>"):
            keyfn = f", key_fn=lambda rec=None, f=None: rt.stage_secret({s.instance!r}, 'KEY'), secret_fn=lambda rec=None, f=None: rt.stage_secret({s.instance!r}, 'SECRET')"
            n.append("the access key and secret were removed from the export: set SDC_SECRET_" + __import__("re").sub(r"[^A-Za-z0-9]", "_", s.instance).upper() + "_KEY and _SECRET")
        epfn = f", endpoint_fn={_el(ep)}, path_style={bool(_pick(c, 'usePathAddressModel'))}" if ep else (f", path_style={bool(_pick(c, 'usePathAddressModel'))}" if _pick(c, "usePathAddressModel") else "")
        prefix = _pick(c, "commonPrefix") or "/"
        ev = f", events={s.events!r}" if s.events else ", events=[]"
        return (f"rt.s3_origin(run, {I}, {_el(_pick(c, 'bucket'))}, {_el(prefix)}, {_pick(c, 'prefixPattern') or '*'!r}, "
                f"{fmt!r}, header={(_pick(c, 'csvHeader') or '') == 'WITH_HEADER'}, delimiter={delim!r}, outputs={s.outputs!r}{ev}"
                f", batch={int(_pick(c, 'maxBatchSize') or 1000)}{keyfn}{epfn}{_csv(c)})"), n

    if cls == "TableJdbcDSource":
        tcs = _rows(c.get("tableJdbcConfigBean.tableConfigs"))
        pats = [t.get("tablePattern") for t in tcs if t.get("tablePattern")]
        if not pats:
            raise _Stub("no table patterns configured")
        if any(t.get("offsetColumns") or t.get("overrideDefaultOffsetColumns") or t.get("partitioningMode", "DISABLED") != "DISABLED" for t in tcs):
            raise _Stub("incremental offset columns or partitioning are configured; only full-table reads are translated")
        n.append("reads every row of each matching table on every run; StreamSets resumes from stored offsets (incremental by primary key)")
        if c.get("tableJdbcConfigBean.tableExclusionPattern") or any(t.get("tableExclusionPattern") for t in tcs):
            n.append("table exclusion patterns are not applied")
        ev = f", events={s.events!r}" if s.events else ""
        return (f"rt.jdbc_multitable_origin(run, {I}, {_url(s, 'hikariConfigBean')}, {pats!r}, "
                f"{int(c.get('commonSourceConfigBean.maxBatchSize') or 1000)}, outputs={s.outputs!r}{ev})"), n

    if cls == "ExpressionDProcessor":
        fields = [(r["fieldToSet"], r["expression"]) for r in _rows(c.get("expressionProcessorConfigs")) if r.get("fieldToSet")]
        heads = [(r["attributeToSet"], r["headerAttributeExpression"]) for r in _rows(c.get("headerAttributeConfigs")) if r.get("attributeToSet")]
        if any(r.get("attributeToSet") or r.get("fieldToSet") for r in _rows(c.get("fieldAttributeConfigs"))
               if r.get("fieldToSet") not in (None, "/") or r.get("attributeToSet")):
            raise _Stub("field attribute expressions are not translated")
        fs = "[" + ", ".join(f"({a!r}, {_el(b)})" for a, b in fields) + "]"
        hs = "[" + ", ".join(f"({a!r}, {_el(b)})" for a, b in heads) + "]"
        return f"rt.expression(run, {I}, {fs}, {hs}, {lanes}{err}{pre})", n

    if cls == "FieldFilterDProcessor":
        op = c.get("filterOperation") or "REMOVE"
        if op not in ("KEEP", "REMOVE"):
            raise _Stub(f"filter operation {op} is not translated (KEEP and REMOVE are)")
        return f"rt.field_filter(run, {I}, {op!r}, {list(c.get('fields') or [])!r}, {lanes}{err}{pre})", n

    if cls == "FieldFlattenerDProcessor":
        if (c.get("config.flattenType") or "") == "ENTIRE_RECORD":
            n.append("the entire record is flattened to top-level fields named by path (separator from the stage; list elements as name[0]); names the leaves by path with the separator, list elements as l.0 (checked against Data Collector 3.18.1)")
            return f"rt.field_flattener(run, {I}, ['/'], {c.get('config.nameSeparator') or '.'!r}, '/', True, {lanes}{err}{pre})", n
        if (c.get("config.flattenType") or "") != "SPECIFIC_FIELDS":
            raise _Stub("only ENTIRE_RECORD and SPECIFIC_FIELDS flattening are translated")
        coll = c.get("config.collisionFieldAction") or "TO_ERROR"
        if coll != "TO_ERROR":
            n.append(f"name collisions ({coll}) overwrite the existing field")
        return (f"rt.field_flattener(run, {I}, {list(c.get('config.fields') or [])!r}, {c.get('config.nameSeparator') or '.'!r}, "
                f"{c.get('config.flattenTargetField') or '/'!r}, {bool(c.get('config.removeFlattenedField'))}, in_place={bool(c.get('config.flattenInPlace'))}, collision={coll!r}, {lanes}{err}{pre})"), n

    if cls == "SelectorDProcessor":
        preds = []
        for r in _rows(c.get("lanePredicates")):
            fn = "None" if r.get("predicate") == "default" else _el(r.get("predicate"))
            preds.append(f"({r['outputLane']!r}, {fn})")
        return f"rt.selector(run, {I}, [{', '.join(preds)}], {lanes}{err}{pre})", n

    if cls == "FieldMapperDProcessor":
        on = c.get("fieldMapperConfig.operateOn")
        if on not in ("FIELD_NAMES", "FIELD_VALUES"):
            raise _Stub(f"Field Mapper operating on {on} is not translated (FIELD_NAMES and FIELD_VALUES are)")
        agg = (c.get("fieldMapperConfig.aggregationExpression") or "").strip()
        if agg not in ("", "${fields}"):
            raise _Stub("Field Mapper aggregation expression is not translated")
        cond = c.get("fieldMapperConfig.conditionalExpression")
        return (f"rt.field_mapper(run, {I}, {on!r}, {_el(c.get('fieldMapperConfig.mappingExpression'))}, "
                f"{_el(cond) if cond else 'None'}, {lanes}{err}{pre})"), n

    if cls == "JdbcQueryDExecutor":
        qs = c.get("config.queries") or ([c.get("config.query")] if c.get("config.query") else [])
        if not qs:
            raise _Stub("no query configured")
        if c.get("config.batchCommit"):
            n.append("batch commit setting is not applied: each query is committed separately")
        return f"rt.jdbc_query_executor(run, {I}, {_url(s, 'config.hikariConfigBean')}, [{', '.join(_el(q) for q in qs)}], {_lanes(s).split(', outputs')[0]}{err}{pre})", n

    if cls == "JdbcDTarget":
        if (_pick(c, "changeLogFormat") or "NONE") != "NONE":
            raise _Stub(f"change-log format {_pick(c, 'changeLogFormat')} (CDC) is not translated")
        op = _pick(c, "defaultOperation") or "INSERT"
        if op != "INSERT":
            raise _Stub(f"default operation {op} is not translated (INSERT is)")
        if any(r.get("columnName") for r in _rows(_pick(c, "columnNames"))) or c.get("fieldToColumnMapping"):
            n.append("explicit field-to-column mappings are not applied: fields are matched to columns by name")
        n.append("fields with no matching column are dropped")
        return f"rt.jdbc_target(run, {I}, {_url(s, 'hikariConfigBean')}, {_el(_pick(c, 'tableNameTemplate'))}, {op!r}, {_lanes(s).split(', outputs')[0]}{err}{pre})", n

    if cls in ("NullDTarget", "ToErrorNullDTarget", "TrashDTarget"):
        return f"rt.null_target(run, {I}, {_lanes(s).split(', outputs')[0]}{err}{pre})", n
    if cls == "PipelineFinisherDExecutor":
        n.append("a batch run ends when its origins are exhausted; the finisher's precondition is not evaluated against a stop")
        return f"rt.pipeline_finisher(run, {I}, {_lanes(s).split(', outputs')[0]}{err}{pre})", n

    if cls == "FieldHasherDProcessor":
        rules = [(list(r.get("sourceFieldsToHash") or []), r["hashType"]) for r in _rows(c.get("hasherConfig.inPlaceFieldHasherConfigs"))]
        rules += [(list(r.get("fieldsToHash") or []), r["hashType"]) for r in _rows(c.get("fieldHasherConfigs"))]          # the older property name
        targets = [(list(r.get("sourceFieldsToHash") or []), r["hashType"], r.get("targetField") or "", r.get("headerAttribute") or "")
                   for r in _rows(c.get("hasherConfig.targetFieldHasherConfigs"))]
        if any(t == "MURMUR3_128" for _, t in rules) or any(x[1] == "MURMUR3_128" for x in targets):
            raise _Stub("MURMUR3_128 is not translated (MD5, SHA1, SHA256 and SHA512 are)")
        if c.get("hasherConfig.recordHasherConfig.hashEntireRecord"):
            raise _Stub("whole-record hashing is not translated (hash in place and to a target are)")
        if c.get("hasherConfig.useSeparator"):
            raise _Stub("a field separator for hashing is not translated")
        n.append("the hash is lower-case hex over the value's UTF-8 string form (checked against Data Collector 3.18.1 in the parity tests)")
        return f"rt.field_hasher(run, {I}, {rules!r}, targets={targets!r}, {lanes}{err}{pre})", n

    if cls == "FieldEncryptDProcessor":
        mode, prov = c.get("conf.mode"), c.get("conf.primaryKeyProvider") or "USER"
        if mode not in ("ENCRYPT", "DECRYPT") or not c.get("conf.fieldPaths"):
            raise _Stub("Encrypt and Decrypt Fields needs a mode and field paths")
        ctx = {str(r.get("key")): str(r.get("value")) for r in _rows(c.get("conf.context")) if r.get("key")}
        if prov == "AWS_KMS":
            if not c.get("conf.aws.keyArn"):
                raise _Stub("AWS KMS provider without a key ARN")
            kms, keyfn = f"lambda: {c.get('conf.aws.keyArn')!r}", "None"
            n.append("AWS KMS: uses the standard AWS credential chain of the code location; this path is interoperable with Data Collector by design but was not exercised (no AWS account in the parity tests)")
        else:
            key = c.get("conf.key")
            keyfn = (f"lambda: rt.stage_secret({s.instance!r}, 'KEY')" if (not key or key == "<redacted>") else f"lambda: ({translate(key)})")
            kms = "None"
            n.append("the Base64 key was removed from the export: set SDC_SECRET_" + __import__("re").sub(r"[^A-Za-z0-9]", "_", s.instance).upper() + "_KEY")
        if (c.get("conf.cipher") or "").startswith("ALG_") and c.get("conf.cipher") != "ALG_AES_256_GCM_IV12_TAG16_HKDF_SHA384_ECDSA_P384":
            n.append(f"cipher {c.get('conf.cipher')} is not applied: the AWS Encryption SDK's default suite for the key is used (decryption reads any suite)")
        n.append("ciphertext is StreamSets-compatible both ways (checked against Data Collector 6.4.1); the SDK's key-commitment default is relaxed for that. Date and time fields are not supported yet")
        return (f"rt.crypto_fields(run, {I}, {mode!r}, {list(c.get('conf.fieldPaths'))!r}, kms_key_arn_fn={kms}, key_fn={keyfn}, key_id={c.get('conf.keyId') or ''!r}, "
                f"context={ctx!r}, {lanes}{err}{pre})"), n

    if cls == "GroovyDProcessor":
        if (c.get("scriptRecordType") or "NATIVE_OBJECTS") != "NATIVE_OBJECTS":
            raise _Stub("Groovy with SDC_RECORDS record type is not translated (NATIVE_OBJECTS is)")
        n.append("runs on the real Groovy (JVM): the `groovy` command (a JDK and Apache Groovy) must be on PATH or in SDC_GROOVY; one process per batch; records cross as JSON. "
                 "Not run against a JVM by this project's tests (they use a stand-in executable): run your script's pipeline once and compare")
        return f"rt.groovy_processor(run, {I}, {str(c.get('script') or '')!r}, {str(c.get('initScript') or '')!r}, {c.get('processingMode') or 'BATCH'!r}, user_params={_uparams(c)!r}, {lanes}, events={s.events!r}{err}{pre})", n

    if cls == "JdbcLookupDProcessor":
        q = _pick(c, "query")
        if not q:
            raise _Stub("no lookup query")
        rows = _rows(_pick(c, "columnMappings"))
        maps, defaults = [], {}
        for r in rows:
            if r.get("columnName") or r.get("field"):
                if not (r.get("columnName") and r.get("field")):
                    raise _Stub("a column mapping without both a column and a field is not translated")
                maps.append((r["columnName"], r["field"]))
                t = r.get("dataType") or "USE_COLUMN_TYPE"
                if t != "USE_COLUMN_TYPE":
                    from .runtime import _to_type
                    if t not in ("BOOLEAN", "SHORT", "INTEGER", "LONG", "DOUBLE", "STRING"):
                        raise _Stub(f"a lookup column converted to {t} is not translated")
                    defaults[r["columnName"]] = _to_type(str(r.get("defaultValue") or ""), t)
                    n.append(f"column {r['columnName']} has a data type: its default is used when no row is found (in place of the missing-row setting); a value that is found keeps the database's type")
        multi = _pick(c, "multipleValuesBehavior") or "FIRST_ONLY"
        miss = _pick(c, "missingValuesBehavior") or "PASS_RECORD_ON"
        if multi not in ("FIRST_ONLY", "SPLIT_INTO_MULTIPLE_RECORDS", "ALL_AS_LIST") or miss not in ("PASS_RECORD_ON", "SEND_TO_ERROR"):
            raise _Stub(f"lookup behaviors {multi}/{miss} are not translated")
        n.append("column mappings use columnName and field (property names checked against Data Collector 6.4.1); a column without a mapping goes to a same-named field, over one that is already there")
        n.append("record values are substituted into the SQL text, exactly as StreamSets does: the query is only as safe as its inputs. A cache setting is not applied")
        extra = f", defaults={defaults!r}" if defaults else ""
        return f"rt.jdbc_lookup(run, {I}, {_url(s, 'hikariConfigBean')}, {_el(q)}, {maps!r}, {multi!r}, {miss!r}{extra}, {lanes}{err}{pre})", n

    if cls == "DevSimulatorDSource":
        if (c.get("basicConfig.inputDataFormat") or "") != "AS_DELIMITED":
            raise _Stub("Dev Simulator is translated for delimited input")
        routes = [(str(r.get("discriminatorValue")), r.get("outputLane")) for r in _rows(c.get("multiTypeConfig.messageTypes"))]
        if not routes:
            raise _Stub("no message types configured")
        n.append("replays the files once and unpaced (the speed-up setting is ignored); the event timestamp is the run's start plus the record's relative delay")
        return (f"rt.dev_simulator_origin(run, {I}, ({translate(c.get('basicConfig.filesDirectory') or '')}), {c.get('basicConfig.fileNamePattern') or '*'!r}, {routes!r}, "
                f"{c.get('multiTypeConfig.discriminatorField') or ''!r}, {c.get('eventTimeConfig.timestampField') or ''!r}, {c.get('eventTimeConfig.eventTimestampOutputField') or ''!r}, "
                f"delimiter={(c.get('csvConfig.csvCustomDelimiter') or ',')!r}, quote={(c.get('csvConfig.csvCustomQuote') or chr(34))!r}, outputs={s.outputs!r}, events={s.events!r})"), n

    if cls in ("Base64EncodingDProcessor", "Base64DecodingDProcessor"):
        mode = "ENCODE" if cls.startswith("Base64Enc") else "DECODE"
        n.append("works on byte array fields only: a string field is a record error, as in Data Collector")
        rows = _rows(c.get("fieldsToEncode") or c.get("fieldsToDecode"))
        if rows:                                       # the 6.x schema: a list of (origin, result) pairs
            pairs = [(r["originFieldPath"], r.get("resultFieldPath") or r["originFieldPath"]) for r in rows]
            return f"rt.base64_field(run, {I}, {mode!r}, {pairs!r}, '', {bool(c.get('urlSafe'))}, {lanes}{err}{pre})", n
        return f"rt.base64_field(run, {I}, {mode!r}, {c.get('originFieldPath')!r}, {c.get('resultFieldPath')!r}, {bool(c.get('urlSafe'))}, {lanes}{err}{pre})", n

    if cls == "FieldValueReplacerDProcessor":
        if c.get("fieldsToNull") or c.get("fieldsToConditionallyReplace"):
            raise _Stub("replace-with-null and conditional replacement are not translated (replace if null is)")
        rules = [(list(r.get("fields") or []), r.get("newValue")) for r in _rows(c.get("fieldsToReplaceIfNull")) if r.get("fields")]
        if not rules:
            raise _Stub("no replacement rules")
        n.append("the replacement value is set as written (a string), not converted to the field's type")
        return f"rt.replace_if_null(run, {I}, {rules!r}, {lanes}{err}{pre})", n

    if cls == "ListPivotDProcessor":
        n.append("the original field name is not saved (no such property was seen in an export)")
        return f"rt.list_pivot(run, {I}, {c.get('listPath')!r}, {bool(c.get('copyFields'))}, {c.get('newPath')!r}, {lanes}{err}{pre})", n

    if cls == "DeDupDProcessor":
        if int(c.get("timeWindowSecs") or 0):
            n.append("the time window is not applied (only the record-count window)")
        n.append("remembers records for one run only; nothing carries over to the next run")
        cmp = list(c.get("fieldsToCompare") or []) if c.get("compareFields") == "SPECIFIED_FIELDS" else None
        return f"rt.dedup(run, {I}, {int(c.get('recordCountWindow') or 1000000)}, {cmp!r}, {lanes}{err}{pre})", n

    if cls == "JsonParserDProcessor":
        return f"rt.json_parser(run, {I}, {c.get('fieldPathToParse')!r}, {c.get('parsedFieldPath') or c.get('fieldPathToParse')!r}, {lanes}{err}{pre})", n

    if cls == "LogParserDProcessor":
        return f"rt.log_parser(run, {I}, {c.get('fieldPathToParse')!r}, {c.get('parsedFieldPath') or '/'!r}, {_log_mode(c)!r}, {lanes}{err}{pre})", n

    if cls == "XMLFlatteningDProcessor":
        n.append("namespace URIs are dropped from names (their rendering is not documented); the flattening follows IBM's documented examples (name(0) for repeated siblings, # for attributes)")
        return (f"rt.xml_flatten(run, {I}, {c.get('fromField')!r}, {c.get('recordDelimiter') or None!r}, {c.get('fieldDelimiter') or '.'!r}, {c.get('attrDelimiter') or '#'!r}, "
                f"{bool(c.get('ignoreAttributes'))}, {bool(c.get('keepOriginalFields'))}, {bool(c.get('newFieldOverwrites'))}, {c.get('outputField') or None!r}, {lanes}{err}{pre})"), n

    if cls == "FieldMergerDProcessor":
        rows = [(r["fromField"], r["toField"]) for r in _rows(c.get("mergeMapping")) if r.get("fromField") and r.get("toField")]
        if not rows:
            raise _Stub("no merge mappings")
        n.append("behaviour checked against Data Collector 6.4.1: maps or lists only, the source field is moved, lists append, maps merge")
        return f"rt.field_merger(run, {I}, {rows!r}, {bool(c.get('overwriteExisting'))}, {lanes}{err}{pre})", n

    if cls == "XmlParserDProcessor":
        el = c.get("configs.xmlRecordElement") or None
        if c.get("configs.outputFieldAttributes") or c.get("configs.includeFieldXpathAttributes") or c.get("configs.xPathNamespaceContext") or (el and "/" in el):
            raise _Stub("XML Parser with field attributes, XPath attributes, namespaces or an XPath delimiter is not translated")
        n.append("output shape checked against Data Collector 6.4.1: attributes as `attr|name`, text as `value`, children as lists of maps")
        return (f"rt.xml_parser(run, {I}, {c.get('configs.fieldPathToParse')!r}, {c.get('configs.parsedFieldPath') or c.get('configs.fieldPathToParse')!r}, {el!r}, "
                f"{c.get('configs.multipleValuesBehavior') or 'FIRST_ONLY'!r}, {lanes}{err}{pre})"), n

    if cls == "FieldReplacerDProcessor":
        rules = []
        for r in _rows(c.get("conf.rules")):
            paths = [x.strip() for x in str(r.get("fields") or "").split(",") if x.strip()]
            if not paths or any("*" in x or "[" in x for x in paths):
                raise _Stub("Field Replacer with wildcard or indexed field paths is not translated")
            rules.append(f"({paths!r}, {bool(r.get('setToNull'))}, {_el(r.get('replacement'))})")
        if not rules:
            raise _Stub("no replacement rules")
        n.append("behaviour checked against Data Collector 6.4.1: the replacement is an expression evaluated per record; several comma-separated paths in one rule are not verified")
        return f"rt.field_replacer(run, {I}, [{', '.join(rules)}], {c.get('conf.nonExistingFieldHandling') or 'ADD_FIELD'!r}, {lanes}{err}{pre})", n

    if cls == "FileTailDSource":
        if (c.get("conf.dataFormat") or "") != "LOG":
            raise _Stub("File Tail is translated for the LOG data format (TEXT's field name is not documented)")
        infos = _rows(c.get("conf.fileInfos"))
        if not infos:
            raise _Stub("no files configured")
        n.append("a File Tail origin follows files forever in StreamSets; here one run reads the lines added since the last run (byte offset stored as asset metadata). Rolled/archived files are not followed")
        n.append("log field names come from StreamSets' documented Common/Combined Log Format or grok names; compare a parsed record with your Data Collector's")
        ev = f", events={s.events!r}" if s.events else ""
        return (f"rt.file_tail_origin(run, {I}, {[i['fileFullPath'] for i in infos]!r}, 'LOG', {_log_mode(c)!r}, {int(c.get('conf.batchSize') or 1000)}, "
                f"outputs={s.outputs!r}{ev})"), n

    if cls == "RawDataDSource":
        fmt = c.get("dataFormat") or "JSON"
        if fmt not in ("JSON", "DELIMITED"):
            raise _Stub(f"raw data format {fmt} is not translated")
        opts = f", header={_delimited(c)[1]}, delimiter={_delimited(c)[2]!r}{_csv(c)}" if fmt == "DELIMITED" else ""
        return f"rt.raw_data_origin(run, {I}, {str(c.get('rawData') or '')!r}, {fmt!r}{opts}, outputs={s.outputs!r}, events={s.events!r})", n

    if cls == "GeolocationDProcessor":
        dbs = _rows(c.get("dbConfigs")) or ([{"geoIP2DBFile": c["geoIP2DBFile"], "geoIP2DBType": "CITY"}] if c.get("geoIP2DBFile") else [])
        if len(dbs) != 1 or dbs[0].get("geoIP2DBType") != "CITY":
            raise _Stub("Geolocation is translated for one GeoIP2 City database")
        if (c.get("missingAddressAction") or "TO_ERROR") != "TO_ERROR":
            raise _Stub("missing-address action other than TO_ERROR is not translated")
        convs = [(r["targetType"], r["inputFieldName"], r["outputFieldName"]) for r in _rows(c.get("fieldTypeConverterConfigs"))]
        bad = [t for t, _, _ in convs if t not in ("LATITUDE", "LONGITUDE", "COUNTRY_NAME", "COUNTRY_ISO_CODE", "CITY_NAME", "POSTAL_CODE")]
        if bad or not convs:
            raise _Stub(f"geolocation fields {bad or 'none'} are not translated")
        n.append("needs the MaxMind GeoIP2/GeoLite2 City database file at the configured path (or SDC_GEOIP_DB). The database is MaxMind-licensed (an account and license key are required to download GeoLite2) and is not obtained or refreshed by this project")
        return f"rt.geolocation(run, {I}, {dbs[0].get('geoIP2DBFile')!r}, {convs!r}, 'TO_ERROR', {lanes}{err}{pre})", n

    if cls == "FieldMaskDProcessor":
        rules = []
        for r in _rows(c.get("fieldMaskConfigs")):
            k = r.get("maskType")
            if k not in ("VARIABLE_LENGTH", "FIXED_LENGTH", "REGEX", "CUSTOM"):
                raise _Stub(f"mask type {k} is not translated")
            show = [int(x) for x in str(r.get("groupsToShow") or "").split(",") if x.strip().isdigit()]
            rules.append((list(r.get("fields") or []), k, r.get("regex") or "", show, r.get("mask") or ""))
        n.append("the mask character is `x` and a value that does not match a regex mask is left as it is (both checked against Data Collector 3.18.1 in the parity tests)")
        return f"rt.field_mask(run, {I}, {rules!r}, {lanes}{err}{pre})", n

    if cls == "MultiKafkaDSource":
        if (c.get("conf.dataFormat") or "JSON") != "JSON" or (c.get("conf.keyCaptureMode") or "NONE") != "NONE":
            raise _Stub("Kafka consumer is translated for JSON values without key capture")
        n.append("a Kafka consumer runs forever in StreamSets; here one run reads from the group's committed offsets until nothing more arrives, and commits only after the run succeeds. Schedule the asset (or drive it with the registry's kafka_monitor)")
        n.append("values that are not valid JSON are counted as error records")
        return (f"rt.kafka_origin(run, {I}, {c.get('conf.brokerURI')!r}, {c.get('conf.consumerGroup') or 'streamsetsDataCollector'!r}, "
                f"{list(c.get('conf.topicList') or [])!r}, {c.get('conf.kafkaAutoOffsetReset') or 'EARLIEST'!r}, {int(c.get('conf.maxBatchSize') or 1000)}, "
                f"{int(c.get('conf.batchWaitTime') or 2000)}, outputs={s.outputs!r}, events={s.events!r})"), n

    if cls == "KafkaDSource":
        broker, topic = _pick(c, "metadataBrokerList"), c.get("kafkaConfigBean.topic")
        if (c.get("kafkaConfigBean.dataFormat") or "JSON") != "JSON" or (c.get("kafkaConfigBean.keyCaptureMode") or "NONE") != "NONE":
            raise _Stub("Kafka consumer is translated for JSON values without key capture")
        if not broker or not topic or _dyn(broker) or _dyn(topic):
            raise _Stub("no literal topic or broker list")
        reset = c.get("kafkaConfigBean.kafkaAutoOffsetReset") or "EARLIEST"
        if reset not in ("EARLIEST", "LATEST"):
            raise _Stub(f"auto offset reset {reset} is not translated")
        n.append("a Kafka consumer runs forever in StreamSets; here one run reads from the group's committed offsets until nothing more arrives, and commits only after the run succeeds. Schedule the asset (or drive it with the registry's kafka_monitor)")
        n.append("values that are not valid JSON are counted as error records; extra Kafka configuration properties and security settings are not applied. If the group's offsets were kept in ZooKeeper (a very "
                 "old broker), the first run starts at the auto offset reset position")
        return (f"rt.kafka_origin(run, {I}, {broker!r}, {c.get('kafkaConfigBean.consumerGroup') or 'streamsetsDataCollector'!r}, [{topic!r}], {reset!r}, "
                f"{int(c.get('kafkaConfigBean.maxBatchSize') or 1000)}, {int(c.get('kafkaConfigBean.maxWaitTime') or 2000)}, outputs={s.outputs!r}, events={s.events!r})"), n

    if cls == "KafkaDTarget":
        if (c.get("conf.dataFormat") or "JSON") != "JSON":
            raise _Stub("Kafka producer is translated for JSON values")
        topic = c.get("conf.topicExpression") if c.get("conf.runtimeTopicResolution") else c.get("conf.topic")
        if not topic or not c.get("conf.metadataBrokerList"):
            raise _Stub("no topic or broker list")
        n.append("one JSON message per record; the partition strategy, key and value serializer settings are not applied (librdkafka defaults)")
        return f"rt.kafka_target(run, {I}, {c.get('conf.metadataBrokerList')!r}, {_el(topic)}, {_lanes(s).split(', outputs')[0]}{err}{pre})", n

    if cls == "SpoolDirDSource":
        if (c.get("conf.pathMatcherMode") or "GLOB") != "GLOB":
            raise _Stub("path matcher mode other than GLOB is not translated")
        fmt, header, delim = _delimited(c)
        if fmt == "LOG":
            n.append("Common/Combined Log Format fields (/remoteHost, /request, /status, ...) and the grok field names are taken from StreamSets' documented names; compare a parsed record with your Data Collector's")
        n.append("a Directory origin polls forever in StreamSets; here one run reads the files present when it starts. Schedule the asset (or add a file sensor) to pick up new files")
        if (c.get("conf.postProcessing") or "NONE") != "NONE":
            n.append("post-processing (archive/delete after reading) is not performed")
        n.append("files already read are skipped on later runs (last file's order key is stored as asset metadata)")
        ev = f", events={s.events!r}" if s.events else ", events=[]"
        return (f"rt.spooldir_origin(run, {I}, {c.get('conf.spoolDir')!r}, {c.get('conf.filePattern') or '*'!r}, {fmt!r}, header={header}, "
                f"delimiter={delim!r}, outputs={s.outputs!r}{ev}, batch={int(c.get('conf.batchSize') or 1000)}, "
                f"order={'TIMESTAMP' if c.get('conf.useLastModified') == 'TIMESTAMP' else 'LEXICOGRAPHICAL'!r}, log_mode={_log_mode(c) if fmt == 'LOG' else ''!r}{_csv(c)})"), n

    if cls == "ForceDSource":
        if not c.get("forceConfig.queryExistingData"):
            raise _Stub("a Salesforce subscription (push topic / CDC) is continuous; only query mode is translated")
        if (c.get("forceConfig.repeatQuery") or "NO_REPEAT") != "NO_REPEAT":
            raise _Stub(f"repeat mode {c.get('forceConfig.repeatQuery')} keeps querying forever; only NO_REPEAT is translated")
        soql = c.get("forceConfig.soqlQuery")
        if not soql:
            raise _Stub("no SOQL query")
        n.append("the Bulk API setting is not applied: rows are read with the REST query API (slow for very large objects)")
        if c.get("forceConfig.queryAll"):
            n.append("'query all': deleted and archived records are read too (/queryAll)")
        ep = str(c.get("forceConfig.authEndpoint") or "login.salesforce.com").strip().lower()
        ep = re.sub(r"^https?://", "", ep).split("/")[0]
        domain = ep[: -len(".salesforce.com")] if ep.endswith(".salesforce.com") else "login"
        api = str(c.get("forceConfig.apiVersion") or "58.0")
        n.append(f"login through the registry's salesforce_resource with auth_mode: soap (SOAP login() with username and password, as Data Collector does; no Connected App; "
                 f"needs dagster-community-components>={REGISTRY_NEXT}); domain {domain!r}, API version {api}. A security token, if the org needs one, goes at the end "
                 "of the password, as in the stage")
        user, pw = c.get("forceConfig.username"), c.get("forceConfig.password")
        ev = f", events={s.events!r}" if s.events else ""
        return (f"rt.salesforce_origin(run, {I}, lambda: (({translate(user)}), ({translate(pw)}), '', {domain!r}), lambda: {soql!r}, "
                f"{c.get('forceConfig.offsetColumn') or ''!r}, {str(c.get('forceConfig.initialOffset') or '')!r}, "
                f"{int(c.get('forceConfig.basicConfig.maxBatchSize') or 1000)}, outputs={s.outputs!r}{ev}, api_version={api!r}, query_all={bool(c.get('forceConfig.queryAll'))})"), n

    if cls == "FieldTypeConverterDProcessor":
        if (c.get("convertBy") or "BY_FIELD") != "BY_FIELD":
            raise _Stub("converting by type is not translated (by field is)")
        from .runtime import NAMED_DATE_FORMATS
        rules = []
        for r in _rows(c.get("fieldTypeConverterConfigs")):
            t = r.get("targetType")
            if t not in ("BOOLEAN", "BYTE", "SHORT", "INTEGER", "LONG", "FLOAT", "DOUBLE", "DECIMAL", "STRING", "DATE", "DATETIME"):
                raise _Stub(f"target type {t} is not translated (numbers, boolean, string, decimal, date and datetime are)")
            for f in r.get("fields") or []:
                if "*" in f and f != "/*":
                    raise _Stub(f"field pattern {f!r} is not translated (exact paths and /* are)")
            if t in ("DATE", "DATETIME"):
                df = r.get("dateFormat")
                jf = r.get("otherDateFormat") if df == "OTHER" else NAMED_DATE_FORMATS.get(df)
                if not jf:
                    raise _Stub(f"date format {df} is not translated")
                rules.append((list(r.get("fields") or []), t, jf))
            else:
                df = r.get("dateFormat") if t == "STRING" else None
                jf = r.get("otherDateFormat") if df == "OTHER" else NAMED_DATE_FORMATS.get(df)          # used when the field holds a date
                rules.append((list(r.get("fields") or []), t, *([jf] if jf else [])))
            empty = r.get("inputFieldEmpty") or "ERROR"
            if empty not in ("ERROR", "NULL", "DELETE", "IGNORE"):
                raise _Stub(f"empty-field setting {empty} is not translated")
            if empty != "ERROR" and t not in ("STRING", "BOOLEAN"):
                rules[-1] = (*rules[-1], *([None] * (3 - len(rules[-1]))), empty)
        n.append("text is read as an English-locale Java NumberFormat reads it (the leading number); locale, scale and rounding settings are not applied; DATE and DATETIME both give a datetime (no time zone unless the pattern has one)")
        return f"rt.field_type_converter(run, {I}, {rules!r}, {lanes}{err}{pre})", n

    if cls == "FieldRenamerDProcessor":
        import re as _re
        m = []
        for r in _rows(c.get("renameMapping")):
            a, b = r.get("fromFieldExpression", ""), r.get("toFieldExpression", "")
            if not _re.fullmatch(r"/[^*+?^$|(){}\[\]\\]+", a) or is_dynamic(b):
                raise _Stub(f"rename {a!r} -> {b!r} uses a regular expression or an expression (literal paths are translated)")
            m.append((a, b))
        miss = c.get("errorHandler.nonExistingFromFieldHandling") or "TO_ERROR"
        ex = c.get("errorHandler.existingToFieldHandling") or "TO_ERROR"
        if miss not in ("TO_ERROR", "CONTINUE") or ex not in ("TO_ERROR", "REPLACE") or (c.get("errorHandler.multipleFromFieldsMatching") or "TO_ERROR") != "TO_ERROR":
            raise _Stub(f"error handling {miss}/{ex} is not translated")
        return f"rt.field_renamer(run, {I}, {m!r}, {miss!r}, {ex!r}, {lanes}{err}{pre})", n

    if cls == "FieldOrderDProcessor":
        if (c.get("config.outputType") or "LIST_MAP") != "LIST_MAP" or (c.get("config.missingFieldAction") or "TO_ERROR") not in ("TO_ERROR",) \
                or (c.get("config.extraFieldAction") or "TO_ERROR") not in ("TO_ERROR", "DISCARD"):
            raise _Stub("Field Order options other than LIST_MAP / TO_ERROR missing / TO_ERROR or DISCARD extra are not translated")
        return (f"rt.field_order(run, {I}, {list(c.get('config.fields') or [])!r}, 'TO_ERROR', {c.get('config.extraFieldAction') or 'TO_ERROR'!r}, "
                f"{lanes}{err}{pre})"), n

    if cls == "SplitterDProcessor":
        if (c.get("tooManySplitsAction") or "TO_LAST_FIELD") != "TO_LAST_FIELD":
            raise _Stub("too-many-splits action other than TO_LAST_FIELD is not translated")
        n.append("a value with fewer parts than split fields is a record error (as in Data Collector 3.18.1)")
        return (f"rt.splitter(run, {I}, {c.get('fieldPath')!r}, {c.get('separator') or ' '!r}, {list(c.get('fieldPathsForSplits') or [])!r}, 'TO_LAST_FIELD', "
                f"{(c.get('originalFieldAction') or 'REMOVE') == 'KEEP'}, {lanes}{err}{pre})"), n

    if cls == "DataParserDProcessor":
        if (c.get("dataFormat") or "JSON") != "JSON" or (c.get("configs.multipleValuesBehavior") or "FIRST_ONLY") != "FIRST_ONLY":
            raise _Stub("Data Parser is translated for JSON with first-value-only")
        return f"rt.json_parser(run, {I}, {c.get('configs.fieldPathToParse')!r}, {c.get('configs.parsedFieldPath') or c.get('configs.fieldPathToParse')!r}, {lanes}{err}{pre})", n

    if cls == "LocalFileSystemDTarget":
        fmt = c.get("configs.dataFormat") or "TEXT"
        if fmt not in ("DELIMITED", "JSON", "TEXT", "SDC_JSON"):
            raise _Stub(f"data format {fmt} is not translated (DELIMITED, JSON, TEXT and SDC_JSON are)")
        if fmt == "SDC_JSON":
            n.append("SDC_JSON is written as one JSON object per line holding {value, attributes}: not byte-compatible with StreamSets' own record format (fine if a converted pipeline reads it back)")
        if (c.get("configs.compression") or "NONE") != "NONE" or (c.get("configs.fileType") or "TEXT") != "TEXT":
            raise _Stub("compressed output and sequence files are not translated")
        ff = _pick(c, "csvFileFormat") or "CSV"
        delim = {"CSV": ",", "RFC4180": ",", "EXCEL": ",", "TDF": "\t", "CUSTOM": _pick(c, "csvCustomDelimiter") or ","}.get(ff)
        if delim is None:
            if fmt == "DELIMITED":
                raise _Stub(f"CSV file format {ff} is not translated")
            delim = ","
        repl = _pick(c, "csvReplaceNewLinesString")
        opts = (f", suffix={c['configs.fileNameSuffix']!r}" if c.get("configs.fileNameSuffix") else "") + (
            f", newline={' ' if repl is None else repl!r}" if fmt == "DELIMITED" and _pick(c, "csvReplaceNewLines") else "")
        n.append("file rolling (size/time) and late-record handling are not applied: one file per directory per run")
        return (f"rt.local_fs_target(run, {I}, {_el(c.get('configs.dirPathTemplate'))}, {('sdc' if c.get('configs.uniquePrefix') is None else c['configs.uniquePrefix'])!r}, {fmt!r}, "
                f"header={(_pick(c, 'csvHeader') or 'NO_HEADER') == 'WITH_HEADER'}, delimiter={delim!r}, text_path={_pick(c, 'textFieldPath') or '/text'!r}{opts}, "
                f"{_lanes(s).split(', outputs')[0]}{err}{pre})"), n

    if cls == "SnowflakeDTarget":
        beans = _rows(c.get("config.data.tableKeyBeans"))
        cdc = bool(c.get("config.data.cdcData"))
        keyed = [b for b in beans if b.get("keyColumns")]
        if cdc and not keyed:
            raise _Stub("CDC mode without key columns")
        acct = c.get("config.snowflake.snowflakeConnection.account")
        if not acct or not c.get("config.snowflake.table"):
            raise _Stub("Snowflake destination needs an account and a table")
        user, pw = c.get("config.snowflake.snowflakeConnection.user") or "", c.get("config.snowflake.snowflakeConnection.password")
        keys = "None"
        if cdc:
            keys = "lambda full: dict([" + ", ".join(f"(({translate(b.get('table', ''))}), {list(b['keyColumns'])!r})" for b in keyed) + "]).get(full, [])"
        sfdb, sfsc = c.get("config.snowflake.database"), c.get("config.snowflake.schema")
        n.append("Snowflake: records are written with SQL through snowflake-sqlalchemy (StreamSets stages files and uses Snowpipe or COPY); new tables and columns are created as in the Delta Lake destination; "
                 "NOT exercised against a Snowflake account")
        n.append("the user's password was removed from the export: set SDC_SECRET_" + __import__("re").sub(r"[^A-Za-z0-9]", "_", s.instance).upper() + "_PASSWORD")
        pwfn = f"({translate(pw)})" if pw and pw != "<redacted>" and is_dynamic(pw) else f"rt.stage_secret({s.instance!r}, 'PASSWORD')"
        table = c.get("config.snowflake.table")
        return (f"rt.delta_target(run, {I}, lambda: rt.snowflake_url({I}, ({translate(acct)}), ({translate(user) if user else repr('')}), {pwfn}, ({translate(sfdb) if sfdb else repr('')}), "
                f"({translate(sfsc) if sfsc else repr('')}), ({translate(c.get('config.snowflake.warehouse') or '')})), {_el(table)}, auto_create=True, drift=bool(True), keys_fn={keys}, cdc={cdc}, "
                f"{_lanes(s).split(', outputs')[0]}{err}{pre})"), n

    if cls == "DatabricksDeltaLakeDTarget":
        d = c.get("config.destinationConfig.connection.connectionString") or c.get("config.destinationConfig.connectionString")      # 6.x nests it under `connection`
        if not d:
            raise _Stub("no connection string")
        cdc = bool(c.get("config.data.cdcData"))
        beans = _rows(c.get("config.data.tableKeyBeans"))
        keyed = [b for b in beans if b.get("keyColumns")]
        if cdc and not keyed:
            raise _Stub("CDC mode without key columns")
        keys = "None"
        if cdc:
            keys = "lambda full: dict([" + ", ".join(f"(({translate(b.get('table', ''))}), {list(b['keyColumns'])!r})" for b in keyed) + "]).get(full, [])"
            if any(b.get("table", "").endswith(".table_name") or "key_column_name" in b["keyColumns"] for b in keyed):
                n.append("the table key bean still holds the template placeholder (table_name / key_column_name): set the real key columns or every CDC record is refused")
        n.append("StreamSets stages files and runs COPY INTO; here records are written with SQL statements (fine for modest volumes, slow for bulk loads)")
        n.append("null-value defaults, newline replacement and space trimming are not applied")
        if cdc:
            n.append("CDC operations are applied by key as delete then insert (the stage uses MERGE INTO)")
        why = _databricks_blocker(s)
        if why:
            n.append(f"not the registry's dataframe_to_databricks: {why}")
        tok = c.get("config.destinationConfig.connection.password") or c.get("config.destinationConfig.password")
        return (f"rt.delta_target(run, {I}, lambda: rt.delta_url({I}, ({translate(d)}), ({translate(tok) if tok else repr('')})), {_el(c.get('config.destinationConfig.table'))}, "
                f"auto_create={bool(c.get('config.destinationConfig.tableAutoCreate'))}, drift={bool(c.get('config.data.dataDriftEnabled'))}, keys_fn={keys}, cdc={cdc}, "
                f"{_lanes(s).split(', outputs')[0]}{err}{pre})"), n

    # Elasticsearch, MongoDB and HTTP origins and the Elasticsearch destination (first added in ab36cf4, lost in 7447661, restored with a regression fixture:
    # tests/fixtures/registry_stages and reference/regression-snapshot-registry-stages.json). An Elasticsearch origin that the registry's elasticsearch_reader
    # can run is routed there by convert_pipeline (_split_origin) before emit is called; this branch is the record-graph path for the rest.
    if cls == "ElasticsearchDSource":
        uris = [u for u in (c.get("conf.httpUris") or []) if isinstance(u, str)]
        if not uris or not c.get("conf.index") or not c.get("conf.query"):
            raise _Stub("Elasticsearch origin needs HTTP URIs, an index and a query")
        n.append("an Elasticsearch origin polls forever in StreamSets; here one run reads until the query returns nothing and stores the last offset field value")
        n.append("connection through the registry's ElasticsearchResource (credentials: SDC_SECRET_<STAGE>_API_KEY, or _USERNAME and _PASSWORD); only the first URI is used")
        return (f"rt.es_origin(run, {I}, {uris[0]!r}, {c.get('conf.index')!r}, {c.get('conf.query')!r}, {c.get('conf.offsetField') or ''!r}, "
                f"{str(c.get('conf.initialOffset') or '')!r}, {int(c.get('conf.maxBatchSize') or 1000)}, outputs={s.outputs!r}, events={s.events!r})"), n

    if cls in ("ElasticSearchDTarget", "ElasticsearchDTarget") and c.get("indexTemplate"):
        n.append("the stage uses the transport protocol (port 9300); this writes over HTTP through the registry's ElasticsearchResource, so set SDC_ES_URL to the HTTP endpoint (credentials: SDC_SECRET_<STAGE>_API_KEY or _USERNAME/_PASSWORD)")
        n.append("document type is not set (types are gone in current Elasticsearch)")
        uris = [u for u in (c.get("uris") or []) if isinstance(u, str)]
        return f"rt.es_target(run, {I}, lambda: {('http://' + uris[0]) if uris else ''!r}, {_el(c.get('indexTemplate'))}, {_lanes(s).split(', outputs')[0]}{err}{pre})", n

    if cls == "MongoDBDSource":
        if (c.get("configBean.mongoConfig.authenticationType") or "NONE") != "NONE":
            raise _Stub("MongoDB origin is translated without separate authentication settings (credentials go in the connection string)")
        conn = c.get("configBean.mongoConfig.connectionString")
        cfn = f"lambda: rt.stage_secret({s.instance!r}, 'CONNECTION_STRING')" if (not conn or conn == "<redacted>") else f"lambda: ({translate(conn)})"
        otype = c.get("configBean.offsetType") or "OBJECTID"
        if otype not in ("OBJECTID", "STRING", "DATE"):
            raise _Stub(f"offset type {otype} is not translated")
        n.append("a MongoDB origin polls forever in StreamSets; here one run reads documents after the stored offset until none are left")
        n.append(("the connection string was removed from the export: set SDC_SECRET_" + re.sub(r"[^A-Za-z0-9]", "_", s.instance).upper() + "_CONNECTION_STRING; "
                  if "stage_secret" in cfn else "") + "connection through the registry's MongoDBResource")
        n.append("not the registry's mongodb_reader: " + (_mongo_blocker(s) or "the pipeline has more than one origin"))
        return (f"rt.mongo_origin(run, {I}, {cfn}, {c.get('configBean.mongoConfig.database')!r}, {c.get('configBean.mongoConfig.collection')!r}, "
                f"{c.get('configBean.offsetField') or '_id'!r}, {otype!r}, {str(c.get('configBean.initialOffset') or '')!r}, {int(c.get('configBean.batchSize') or 1000)}, "
                f"outputs={s.outputs!r}, events={s.events!r})"), n

    if cls == "HttpClientDSource":
        if (c.get("conf.httpMode") or "POLLING") != "POLLING" or (c.get("conf.pagination.mode") or "NONE") != "NONE":
            raise _Stub("HTTP origin is translated for polling mode without pagination")
        if (c.get("conf.dataFormat") or "JSON") not in ("JSON", "DELIMITED"):
            raise _Stub(f"HTTP data format {c.get('conf.dataFormat')} is not translated")
        method = c.get("conf.httpMethod") or "GET"
        auth = c.get("conf.client.authType") or "NONE"
        if auth == "BASIC":
            u, pw = c.get("conf.client.basicAuth.username"), c.get("conf.client.basicAuth.password")
            afn = f"lambda: (({translate(u) if u else repr('')}), ({translate(pw) if pw and pw != '<redacted>' else 'rt.stage_secret(' + repr(s.instance) + ', ' + repr('PASSWORD') + ')'}))"
        elif auth == "NONE":
            afn = "lambda: None"
        else:
            raise _Stub(f"authentication {auth} is not translated")
        n.append("an HTTP polling origin polls forever (every conf.pollingInterval); here one run makes one request. Schedule the asset at the polling interval")
        n.append("retry/backoff, TLS and proxy settings are not applied")
        fmt = c.get("conf.dataFormat") or "JSON"
        return (f"rt.http_origin(run, {I}, {_el(c.get('conf.resourceUrl'))}, {method!r}, {afn}, {fmt!r}, {(_pick(c, 'csvHeader') or 'NO_HEADER') == 'WITH_HEADER'}, "
                f"{(_pick(c, 'csvCustomDelimiter') or ',')!r}{_csv(c) if fmt == 'DELIMITED' else ''}, outputs={s.outputs!r}, events={s.events!r})"), n

    if cls == "JdbcDSource":
        attrs, why = _jdbc_query_consumer(s)
        raise _Stub("JDBC Query Consumer runs only as the registry's database_query (the pipeline's only origin): " + (why if attrs is None else "the pipeline has more than one origin"))
    if cls in ("MongoDBDTarget", "AmazonS3DTarget"):
        raise _Stub(f"{cls} runs only as a registry sink (mongodb_writer / dataframe_to_s3) when it is the pipeline's only destination with static settings "
                    "(literal database, collection and a top-level unique key; literal bucket, a partition template of record fields, JSON or CSV with a header, gzip or none, a literal http(s) endpoint if any)")
    raise _Stub(f"stage type {cls} ({s.library}) has no translation yet")



def workload_shape(p: Pipeline) -> tuple[str, str]:
    """(shape, sentence) for the report. batch: runs to completion and fits a Dagster run as it is. polling: a continuous origin that can be read as micro-batches (Directory,
    File Tail, Kafka consumer, Elasticsearch, MongoDB, HTTP polling, Jython origin): schedule it. unbounded: a stream that never ends and has no micro-batch reader here (CDC,
    HTTP/TCP/UDP servers, queues, push origins): keep it running in StreamSets (tier 1) or redesign it. Transformer pipelines in STREAMING mode over file origins are bounded."""
    origins = [s for s in p.stages if s.role == "origin"]
    mode = (p.execution_mode or "").upper()
    unbounded = [STREAMING_ORIGINS[s.cls] for s in origins if s.cls in STREAMING_ORIGINS]
    polling = [BATCHED_CONTINUOUS[s.cls] for s in origins if s.cls in BATCHED_CONTINUOUS]
    if unbounded:
        return "unbounded", "unbounded stream (" + ", ".join(unbounded) + "): not a Dagster run; keep it in StreamSets with the registry StreamSetsWorkspaceComponent (tier 1) or redesign it"
    if polling:
        return "polling", "continuous in StreamSets but readable as micro-batches (" + ", ".join(polling) + "): schedule the asset at the polling interval"
    if p.product == "transformer" and mode.endswith("STREAMING"):
        return "batch", "Transformer STREAMING mode, but every origin is bounded (files or tables), so it runs as a batch here"
    return "batch", "bounded: runs to completion, fits a Dagster run"


def coverage(stages: int, components: int, stubs: int) -> dict:
    """Per-pipeline emission mix over its stages: stages run by a registry component, stages in the generated record graph (including hand-written overrides)
    and loud stubs. `component_share` is components over stages: use of registry components, not how much was translated."""
    python = max(stages - components - stubs, 0)
    return {"stages": stages, "component": components, "python": python, "stub": stubs, "component_share": round(components / stages, 3) if stages else 0.0}


def _stub_call(s: Stage, why: str) -> str:
    return (f"rt.stub(run, {s.instance!r}, {why!r}, inputs={s.inputs!r}, outputs={s.outputs!r}, events={s.events!r}, "
            f"is_origin={s.role == 'origin'})")


def _override_call(s: Stage, mod: str) -> str:
    if s.role == "origin":
        return f"rt.override_origin(run, {s.instance!r}, {mod}.produce, outputs={s.outputs!r}, events={s.events!r})"
    return (f"rt.override(run, {s.instance!r}, {mod}.process, inputs={s.inputs!r}, outputs={s.outputs!r}, events={s.events!r}"
            f"{_err(s)}{_pre(s)})")


def _dyn(v) -> bool:
    return v is not None and ("${" in str(v) or "#{" in str(v))


def _stage_env(s: Stage, name: str) -> str:
    return "SDC_SECRET_" + re.sub(r"[^A-Za-z0-9]", "_", s.instance).upper() + "_" + name


def _databricks_target(s: Stage) -> tuple:
    """(dataframe_to_databricks attributes, notes) for a Delta Lake destination, or (None, why it stays on rt.delta_target). Needs registry 0.10.227
    (templates PR #135): rows inserted by column name, merge_schema adds missing columns on append, append creates the table on its first write.
    The connection is never in the export (the loader redacts a literal JDBC URL; otherwise it is a parameter), so host, warehouse and token come from
    environment variables: the warehouse id through a `{{ env.* }}` template, read when the code location loads."""
    c = s.conf
    table = c.get("config.destinationConfig.table") or ""
    cdc = bool(c.get("config.data.cdcData"))
    if not isinstance(table, str) or not table or _dyn(table):
        return None, "the table name is an expression; one component instance writes one literal table"
    if not c.get("config.data.dataDriftEnabled"):
        return None, "data drift is off: the component (merge_schema: false) fails the sink on a field the table lacks, where this path drops that field"
    parts = [x.strip("`").lower() for x in table.split(".")]
    if len(parts) > 3:
        return None, f"table name {table!r} has more than three parts"
    catalog = parts[0] if len(parts) == 3 else "main"
    schema = parts[-2] if len(parts) >= 2 else "default"
    if catalog == "hive_metastore":
        return None, "the hive_metastore catalog: the component looks tables up in information_schema, which hive_metastore does not have"
    keys = []
    if cdc:
        keys, why = _cdc_keys(c, table)
        if not keys:
            return None, why
    e = re.sub(r"[^A-Za-z0-9]", "_", s.instance).upper()
    host_env, wh_env = f"SDC_DATABRICKS_HOST_{e}", f"SDC_DATABRICKS_WAREHOUSE_{e}"
    attrs = {"catalog": catalog, "schema": schema, "table": parts[-1], "host_env_var": host_env, "token_env_var": _stage_env(s, "TOKEN"),
             "cluster_id": "{{ env." + wh_env + " or 'SET_" + wh_env + "' }}", "mode": "append", "merge_schema": True}
    if cdc:
        attrs.update(mode="upsert", upsert_key_columns=keys, operation_column=OP_COLUMN, strip_delete_column=True)
    notes = [f"needs dagster-community-components>={REGISTRY_NEXT} (templates PR #135: rows inserted by column name, merge_schema adds the columns a new field needs, "
             "append creates a missing table)",
             f"set {host_env} (the workspace host from the stage's JDBC URL), {wh_env} (the SQL warehouse id from its httpPath=/sql/1.0/warehouses/<id>; read when the "
             f"code location loads) and {_stage_env(s, 'TOKEN')} (an access token). The component reaches SQL warehouses only: a JDBC URL pointing at an all-purpose "
             "cluster (httpPath=sql/protocolv1/...) needs a databricks_sql_resource and resource_key instead",
             "StreamSets stages files and runs COPY INTO; the component inserts rows with parameterized INSERT statements in batches of 1000 (fine for modest volumes, slow for bulk loads)",
             "data drift: a field the table lacks is added as a column (merge_schema: true); a table the component creates takes its column types from the DataFrame, "
             "and a column holding a null is created as STRING",
             "null-value defaults, newline replacement and space trimming are not applied; a failed insert fails the sink asset (no error records)"]
    if len(parts) < 3:
        notes.append("catalog 'main' is assumed (the table name has no catalog): StreamSets wrote to the connection's default catalog, so check it")
    if not c.get("config.destinationConfig.tableAutoCreate"):
        notes.append("table auto create is off in the stage, but the component creates a missing table on its first write instead of failing")
    if cdc:
        notes += [f"CDC: each record's sdc.operation.type header crosses as the frame column {OP_COLUMN} (1 when a record has none, as the record graph did) and the component "
                  f"applies it by key {keys} (mode: upsert, operation_column, templates PR #138): 2 deletes, 3 updates a matching row only, 1 and 4 merge (update or insert); "
                  "strip_delete_column keeps the code out of the table. Another code (5 unsupported, 6 undelete, 7 replace, 8 merge) fails the sink asset where StreamSets "
                  "would send the record to error",
                  "CDC rows are staged in a table and applied with DELETE and MERGE INTO (run against a faked databricks.sql cursor only: run once against Databricks before claiming parity)"]
    return attrs, notes


def _cdc_keys(c: dict, table: str) -> tuple:
    """(key columns, "") for a CDC destination writing `table`, from its tableKeyBeans, or ([], why not). A bean names its table (matched case-insensitively,
    with or without the catalog/schema prefix); one bean with no table applies to every table."""
    beans = [b for b in _rows(c.get("config.data.tableKeyBeans")) if b.get("keyColumns")]
    want = table.strip("`").lower()
    hit = [b for b in beans if str(b.get("table") or "").strip("`").lower() in (want, want.split(".")[-1]) or want.endswith("." + str(b.get("table") or "").strip("`").lower())]
    if not hit and len(beans) == 1 and not beans[0].get("table"):
        hit = beans
    if not hit:
        return [], f"CDC mode without key columns for table {table!r} (config.data.tableKeyBeans)"
    keys = list(hit[0]["keyColumns"])
    if any(_dyn(k) or k == "key_column_name" for k in keys) or str(hit[0].get("table") or "").endswith(".table_name"):
        return [], "CDC key columns still hold the template placeholder (table_name / key_column_name)"
    return keys, ""


def _objectid_hex(when: str) -> str:
    """The ObjectId StreamSets builds from a date (`yyyy-MM-dd HH:mm:ss`, UTC): the epoch seconds as 4 bytes and 8 zero bytes, as 24 hex characters."""
    import calendar
    import datetime as dt
    return f"{calendar.timegm(dt.datetime.strptime(when, '%Y-%m-%d %H:%M:%S').timetuple()):08x}" + "0" * 16


def _mongo_reader(s: Stage) -> tuple:
    """(mongodb_reader attributes, notes) for a MongoDB origin, or (None, why it stays on rt.mongo_origin). Needs registry 0.10.227 (offset_type)."""
    c = s.conf
    otype = c.get("configBean.offsetType") or "OBJECTID"
    conn = c.get("configBean.mongoConfig.connectionString")
    db, coll, field = c.get("configBean.mongoConfig.database"), c.get("configBean.mongoConfig.collection"), c.get("configBean.offsetField") or "_id"
    init = str(c.get("configBean.initialOffset") or "").strip()
    if (c.get("configBean.mongoConfig.authenticationType") or "NONE") != "NONE":
        return None, "separate authentication settings"
    if otype not in ("OBJECTID", "STRING", "DATE"):
        return None, f"offset type {otype}"
    if conn and conn != "<redacted>":
        return None, "the connection string is in the pipeline (a parameter); the reader takes it from an environment variable"
    if s.events:
        return None, "the stage's event lane is used, and the reader has none"
    if not db or not coll or any(_dyn(x) for x in (db, coll, field)):
        return None, "the database, collection or offset field is an expression"
    iso = lambda: __import__("datetime").datetime.strptime(init, "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%dT%H:%M:%SZ")          # noqa: E731
    try:
        start = {"OBJECTID": iso, "DATE": iso, "STRING": lambda: init}[otype]() if init else ""
    except ValueError:
        return None, f"initial offset {init!r} is not a date (yyyy-MM-dd HH:mm:ss)"
    env = _stage_env(s, "CONNECTION_STRING")
    attrs = {"connection_string_env_var": env, "database": db, "collection": coll, "offset_field": field, "offset_type": otype.lower(),
             **({"initial_offset": start} if start else {}), "page_size": int(c.get("configBean.batchSize") or 1000)}
    notes = [f"runs as the registry's mongodb_reader (a second asset, upstream of the pipeline; needs dagster-community-components>={REGISTRY_NEXT} for offset_type): it reads every "
             f"document whose {field} is greater than the stored offset, in pages sorted by {field}, and stores the new offset in its own materialization "
             "(an ObjectId as hex, a date as ISO 8601); the record graph reads its DataFrame",
             f"set {env} to the connection string (credentials included); the export does not carry it",
             (f"the initial offset date is passed as {start}; the reader builds the ObjectId from it (ObjectId.from_datetime, templates PR #141: 4 bytes of epoch seconds and "
              f"8 zero bytes, {_objectid_hex(init)}), as StreamSets does") if otype == "OBJECTID" and start else
             (f"the initial offset is read as UTC ({start})" if otype == "DATE" else "string offsets are compared as strings; the initial offset reaches the reader as written (templates PR #148)"),
             "documents cross as a DataFrame: an ObjectId becomes its hex string (as before), a field one document lacks is null in that record, an integer field some "
             "documents lack arrives as a float, and a date arrives as a pandas Timestamp",
             "if the pipeline asset fails after the reader materialized, re-run only the pipeline asset (it reloads the stored DataFrame); re-running the reader moves past those documents",
             "capped-collection tailing and read preference are not applied. Run against mongomock, not a real MongoDB"]
    return attrs, notes


def _jdbc_query_consumer(s: Stage) -> tuple:
    """(database_query attributes, notes) for a JDBC Query Consumer, or (None, why it stays a stub). Incremental mode: `${OFFSET}` (unquoted) is bound as a
    parameter and max(offset column) is stored after each run (offset_column + initial_offset, templates PR #144); full mode: the query runs unchanged."""
    c = s.conf
    q, col, init = str(_pick(c, "query") or ""), str(_pick(c, "offsetColumn") or ""), str(_pick(c, "initialOffset") or "").strip()
    inc = _pick(c, "isIncrementalMode")
    inc = True if inc is None else bool(inc)
    if not q or "#{" in q or re.search(r"\$\{(?!OFFSET\})", q):
        return None, "the query holds an expression other than ${OFFSET}"
    if (_pick(c, "jdbcRecordType") or "LIST_MAP") not in ("LIST_MAP", "MAP"):
        return None, "record type other than LIST_MAP/MAP"
    if s.events:
        return None, "the stage's event lane is used, and the component has none"
    env = "SDC_SQLALCHEMY_URL_" + re.sub(r"[^A-Za-z0-9]", "_", s.instance).upper()
    attrs = {"database_url_env_var": env, "query": q}
    notes = [f"runs as the registry's database_query (a second asset, upstream of the pipeline; needs dagster-community-components>={REGISTRY_NEXT}); the record graph reads its DataFrame",
             f"set {env} to a SQLAlchemy URL for the database: the component does not derive it from the stage's JDBC URL, user and password",
             "a JDBC Query Consumer polls forever in StreamSets (every query interval); here one run is one query. Schedule the asset at the stage's interval",
             "rows cross as a DataFrame: an integer column with a NULL arrives as a float, and JDBC header attributes (jdbc.<column>.type ...) are not set"]
    if inc:
        if "${OFFSET}" not in q or re.search(r"['\"]\$\{OFFSET\}['\"]", q):
            return None, "incremental mode with ${OFFSET} quoted (or missing): the component binds the offset as a parameter, which cannot sit inside a quoted literal"
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", col) or not init:
            return None, "incremental mode needs a plain offset column name and an initial offset"
        attrs.update(offset_column=col, initial_offset=init)
        notes.append(f"incremental: ${{OFFSET}} is bound as a parameter (not pasted as text; a number-looking offset as a number), starting at {init!r}; after a run max({col}) of "
                     "the rows read is stored in the asset's own materialization as the next offset")
    elif "${OFFSET}" in q:
        return None, "full mode with ${OFFSET} in the query"
    else:
        notes.append("full mode: the query runs unchanged on every run")
    return attrs, notes


def _databricks_blocker(s: Stage) -> str:
    attrs, why = _databricks_target(s)
    return why if attrs is None else "the stage is not the pipeline's only destination, or it has event lanes, outputs or preconditions"


def _mongo_blocker(s: Stage) -> str:
    attrs, why = _mongo_reader(s)
    return why if attrs is None else ""


_FIELD_EL = re.compile(r"\$\{\s*record:value\(\s*'/([A-Za-z0-9_]+)'\s*\)\s*\}")


def _row_template(text: str):
    """`{row.<column>}` key text for a template made of literal text and `${record:value('/<top-level field>')}` only, or None."""
    out, pos = [], 0
    for m in _FIELD_EL.finditer(text):
        out.append(text[pos:m.start()])
        out.append("{row." + m.group(1) + "}")
        pos = m.end()
    out.append(text[pos:])
    joined = "".join(out)
    return None if ("${" in joined or "#{" in joined or "{{" in joined) else joined


def _split_sink_227(s: Stage):
    """Destinations routed to registry sinks whose fields came in 0.10.227 (templates PRs #138, #146, #147): Snowflake (dataframe_to_snowflake, CDC op codes),
    MongoDB (mongodb_writer, CDC op codes), Elasticsearch (elasticsearch_asset, per-row index and op type) and Amazon S3 (dataframe_to_s3, literal bucket,
    `{row.<column>}` keys). Returns (stage, component, attributes, notes, frame columns), None when the stage stays in the record graph, or None for other stages."""
    c = s.conf
    base = ["runs as a registry component on the pipeline's output DataFrame (a second asset): the component's own retry, batching and failure handling apply, not the stage's",
            f"needs dagster-community-components>={REGISTRY_NEXT}"]
    if s.cls == "SnowflakeDTarget":
        table = c.get("config.snowflake.table")
        acct, db, sch, wh = (c.get(f"config.snowflake.{k}") for k in ("snowflakeConnection.account", "database", "schema", "warehouse"))
        if not table or not acct or any(_dyn(x) for x in (table, db, sch, wh)) or "." in str(table):
            return None
        drift = bool(c.get("config.data.dataDriftEnabled"))
        e = re.sub(r"[^A-Za-z0-9]", "_", s.instance).upper()
        attrs = {"table": table, **({"database": db} if db else {}), **({"schema": sch} if sch else {}), **({"warehouse": wh} if wh else {}),
                 "account_env_var": f"SDC_SNOWFLAKE_ACCOUNT_{e}", "user_env_var": f"SDC_SNOWFLAKE_USER_{e}", "password_env_var": _stage_env(s, "PASSWORD"), "if_exists": "append",
                 **({"merge_schema": True} if drift else {})}
        notes = base + [f"set SDC_SNOWFLAKE_ACCOUNT_{e} ({acct!r} in the export), SDC_SNOWFLAKE_USER_{e} and {_stage_env(s, 'PASSWORD')}: the component reads the connection from the environment",
                        "rows go in with write_pandas (a missing table is created from the DataFrame); " + (
                            "data drift: a frame column the table lacks is added first (merge_schema, registry 0.10.228; ALTER TABLE ADD COLUMN typed from the pandas dtype, "
                            "where StreamSets types it from the field type; the column lookup is by table name in the connection's database and schema)" if drift else
                            "data drift is off in the stage, and a field the table lacks fails the sink asset"),
                        "NOT run against a Snowflake account (a faked connector only)"]
        cols = {}
        if c.get("config.data.cdcData"):
            keys, why = _cdc_keys(c, str(table))
            if not keys:
                return None
            attrs.update(if_exists="upsert", upsert_key_columns=keys, operation_column=OP_COLUMN, strip_delete_column=True)
            cols = {OP_COLUMN: _HEADER_OP.replace("')", "', '1')")}
            notes.append(f"CDC: sdc.operation.type crosses as {OP_COLUMN} (1 when a record has none) and is applied by key {keys} (templates PR #138): 2 deletes, 3 updates a "
                         "matching row only, 1 and 4 merge; another code fails the sink asset")
        return s, "DataframeToSnowflakeComponent", attrs, notes, cols
    if s.cls == "MongoDBDTarget":
        conn = c.get("configBean.mongoConfig.connectionString")
        db, coll, key = c.get("configBean.mongoConfig.database"), c.get("configBean.mongoConfig.collection"), str(c.get("configBean.uniqueKeyField") or "")
        if (c.get("configBean.mongoConfig.authenticationType") or "NONE") != "NONE" or (conn and conn != "<redacted>"):
            return None
        if not db or not coll or any(_dyn(x) for x in (db, coll)) or not re.fullmatch(r"/?[A-Za-z0-9_]+", key):
            return None
        env = _stage_env(s, "CONNECTION_STRING")
        attrs = {"connection_string_env_var": env, "database": db, "collection": coll, "if_exists": "upsert", "upsert_key": key.lstrip("/"),
                 "operation_column": OP_COLUMN, "strip_delete_column": True, **({"operation_codes": {"3": "upsert"}} if c.get("configBean.isUpsert") else {})}
        notes = base + [f"set {env} to the connection string (credentials included); the export does not carry it",
                        f"each record's sdc.operation.type crosses as {OP_COLUMN} and is applied by {key} (templates PR #138): 1 and 4 upsert ($set, so an insert of an existing "
                        "key updates it), 2 deletes, 3 updates" + (" or inserts (the stage's upsert option)" if c.get("configBean.isUpsert") else " a matching document only")
                        + "; a record without the header, or with code 7 (replace), fails the sink asset where StreamSets sends it to error",
                        "run against mongomock, not a real MongoDB"]
        return s, "MongodbWriterComponent", attrs, notes, {OP_COLUMN: _HEADER_OP}
    if s.cls in ("ElasticSearchDTarget", "ElasticsearchDTarget"):
        tmpl, idt = str(c.get("indexTemplate") or ""), str(c.get("docIdTemplate") or "")
        secured = bool(_pick(c, "useSecurity"))
        if not tmpl or (secured and str(_pick(c, "securityMode") or "BASIC") != "BASIC") or any(c.get(k) for k in ("parentIdTemplate", "routingTemplate")):
            return None
        idm = _FIELD_EL.fullmatch(idt.strip()) if idt else None
        if idt and not idm:
            return None                                   # a computed document id would be indexed as a column
        dop = {"INDEX": "index", "CREATE": "create", "UPDATE": "update", "DELETE": "delete", "UPDATE_WITH_DOC_AS_UPSERT": "upsert"}.get(str(_pick(c, "defaultOperation") or "INDEX"))
        if dop is None:
            return None
        dyn = _dyn(tmpl)
        attrs = {"elasticsearch_url_env_var": "SDC_ES_URL", "index_name": "unrouted" if dyn else tmpl, "mode": "index", **({"id_field": idm.group(1)} if idm else {}),
                 **({"index_column": "__sdc_es_index"} if dyn else {}), "op_type_column": OP_COLUMN, "default_op_type": dop, "drop_routing_columns": True,
                 **({"username_env_var": _stage_env(s, "USERNAME"), "password_env_var": _stage_env(s, "PASSWORD")} if secured else {})}
        cols = {**({"__sdc_es_index": _el(tmpl)} if dyn else {}), OP_COLUMN: _HEADER_OP}
        notes = base + ["set SDC_ES_URL to the HTTP endpoint (the stage speaks the transport protocol on 9300); " + (
                            f"basic auth: set {_stage_env(s, 'USERNAME')} and {_stage_env(s, 'PASSWORD')} (registry 0.10.228; the export does not carry the credentials)" if secured
                            else "no credentials are sent (add api_key_env_var if the cluster needs one)"),
                        ("the index template is evaluated per record into the frame column __sdc_es_index, the component's index_column (templates PR #147); " if dyn else "")
                        + f"sdc.operation.type, when a record has it, is the bulk operation (1 create, 2 delete, 3 update, 4 upsert), otherwise the stage's default ({dop}); the "
                        "routing columns are not indexed (drop_routing_columns)",
                        "run against a faked bulk client only"]
        if dop in ("update", "delete", "upsert") and not idm:
            return None
        return s, "ElasticsearchAssetComponent", attrs, notes, cols
    if s.cls == "AmazonS3DTarget":
        bucket = str(_pick(c, "bucketTemplate") or _pick(c, "bucket") or "")
        fmt, part = _pick(c, "dataFormat") or "JSON", _row_template(str(_pick(c, "partitionTemplate") or ""))
        common, prefix, suffix = str(_pick(c, "commonPrefix") or ""), str(_pick(c, "fileNamePrefix") or "sdc"), str(_pick(c, "fileNameSuffix") or "")
        if not bucket or _dyn(bucket) or part is None or any(_dyn(x) for x in (common, prefix, suffix)):
            return None
        endpoint = str(_pick(c, "endpoint") or "")
        if endpoint and (_dyn(endpoint) or not re.match(r"https?://", endpoint)):
            return None
        if fmt == "JSON" and (_pick(c, "jsonMode") or "MULTIPLE_OBJECTS") == "MULTIPLE_OBJECTS":
            kind = "json"
        elif fmt == "DELIMITED" and (_pick(c, "csvHeader") or "NO_HEADER") == "WITH_HEADER" and (_pick(c, "csvFileFormat") or "CSV") == "CSV":
            kind = "csv"
        else:
            return None
        key = "/".join(x.strip("/") for x in (common, part) if x.strip("/"))
        key = (key + "/" if key else "") + f"{prefix}-{{run_id}}" + (f".{suffix}" if suffix else "")
        gz = bool(_pick(c, "compress"))
        if gz:
            key += ".gz"
        attrs = {"bucket": bucket, "key": key, "format": kind, **({"compression": "gzip"} if gz else {}), **({"endpoint_url": endpoint} if endpoint else {})}
        k, sec = _pick(c, "awsAccessKeyId"), _pick(c, "awsSecretAccessKey")
        if k:
            attrs.update(aws_access_key_env_var=_stage_env(s, "KEY"), aws_secret_key_env_var=_stage_env(s, "SECRET"))
        if _pick(c, "region") and _pick(c, "region") != "OTHER":
            attrs["aws_region"] = str(_pick(c, "region")).lower().replace("_", "-")
        notes = base + [f"objects: s3://{bucket}/{key} (templates PR #146: a literal bucket and one object per distinct {{row.<column>}} value); StreamSets names each object "
                        "<prefix>-<uuid>, here the run id stands in for the uuid. Property names are the Data Collector S3 destination's (not checked against an export)",
                        ("JSON: one object per line" if kind == "json" else "CSV with a header row") + "; the partition fields stay in the written rows, as in StreamSets (drop_routing_columns is left off)" + ("; gzip-compressed, the key ends in .gz (StreamSets' compress option)" if gz else "")
                        + (f"; custom endpoint {endpoint} (endpoint_url, registry 0.10.228)" if endpoint else ""),
                        "run against a faked writer only"]
        if k:
            notes.append(f"set {_stage_env(s, 'KEY')} and {_stage_env(s, 'SECRET')} (the export does not carry the keys)")
        return s, "DataframeToS3Component", attrs, notes, {}
    return None


def _split_sink(p: Pipeline, order: list) -> tuple | None:
    """The one destination a registry component can run on the pipeline's output DataFrame (HTTP Client, Kafka Producer, or JDBC Producer INSERT into a literal table; static settings), as
    (stage, component class, attributes, notes), or None when the stage must stay in the record graph."""
    dests = [x for x in order if x.role in ("destination", "executor")]
    if len(dests) != 1:
        return None
    s = dests[0]
    c = s.conf
    if s.events or s.outputs or s.preconditions or len(s.inputs) != 1 or (c.get("conf.dataFormat") or "JSON") != "JSON":
        return None
    more = _split_sink_227(s)
    if more is not None:
        return more
    dyn = lambda v: v is not None and ("${" in str(v) or "#{" in str(v))          # noqa: E731
    env = lambda n: "SDC_SECRET_" + re.sub(r"[^A-Za-z0-9]", "_", s.instance).upper() + "_" + n          # noqa: E731
    notes = ["runs as a registry component on the pipeline's output DataFrame (a second asset): the component's own retry, batching and failure handling apply, not the stage's",
             "a record key the pipeline did not set is sent as null (a DataFrame column), not omitted"]
    if s.cls == "HttpClientDTarget":
        url, method = c.get("conf.resourceUrl"), c.get("conf.httpMethod") or "GET"
        hdr = _rows(c.get("conf.headers"))
        if not url or dyn(url) or method not in ("POST", "PUT") or any(dyn(h.get("value")) or dyn(h.get("key")) for h in hdr):
            return None
        if (c.get("conf.pagination.mode") or "NONE") != "NONE" or (c.get("conf.client.authType") or "NONE") not in ("NONE", "BASIC"):
            return None
        a = {"url": url, "method": method, "headers": {h["key"]: h.get("value") or "" for h in hdr if h.get("key")} or None, "batch_mode": "per_record", "verify_ssl": True}
        if c.get("conf.singleRequestPerBatch"):
            a["batch_mode"] = "batch_array" if (c.get("conf.dataGeneratorFormatConfig.jsonMode") or "MULTIPLE_OBJECTS") == "ARRAY_OBJECTS" else "ndjson"
        if (c.get("conf.client.authType") or "NONE") == "BASIC":
            a.update(auth_type="basic", auth_username_env_var=env("USERNAME"), auth_password_env_var=env("PASSWORD"))
            notes.append(f"basic auth: set {env('USERNAME')} and {env('PASSWORD')}")
        a = {k: v for k, v in a.items() if v is not None}
        if c.get("conf.client.useProxy"):
            notes.append("the stage's proxy setting is not applied; set HTTPS_PROXY/HTTP_PROXY where the code location runs")
        return s, "DataframeToHttpComponent", a, notes
    if s.cls == "KafkaDTarget":
        topic, brokers = c.get("conf.topic"), c.get("conf.metadataBrokerList")
        if c.get("conf.runtimeTopicResolution") or not topic or not brokers or dyn(topic) or dyn(brokers):
            return None
        notes.append("needs the `kafka-python` package; one JSON message per row, no key, PLAINTEXT unless you add `security_protocol` and SASL settings to the component")
        return s, "DataframeToKafkaComponent", {"bootstrap_servers": brokers, "topic": topic}, notes
    if s.cls == "CassandraDTarget":
        table, hosts = str(c.get("conf.qualifiedTableName") or ""), [h for h in (c.get("conf.contactPoints") or []) if h]
        maps = [(str(r.get("columnName") or ""), str(r.get("field") or "")) for r in _rows(c.get("conf.columnNames"))]
        auth = c.get("conf.authProviderOption") or "NONE"
        if table.count(".") != 1 or dyn(table) or not hosts or any(dyn(h) for h in hosts) or not maps or not all(a and b and not dyn(a) and not dyn(b) for a, b in maps):
            return None
        if auth not in ("NONE", "PLAINTEXT") or c.get("conf.tlsConfig.tlsEnabled"):
            return None
        keyspace, name = (x.strip('"') for x in table.split("."))
        a = {"hosts": hosts, "port": int(c.get("conf.port") or 9042), "keyspace": keyspace, "table": name, "null_values": "keep"}
        if auth == "PLAINTEXT":
            a.update(username_env_var=env("USERNAME"), password_env_var=env("PASSWORD"))
            notes.append(f"set {env('USERNAME')} and {env('PASSWORD')} (the export does not carry the password)")
        notes[1] = ("null_values: keep leaves null and missing fields out of each INSERT, as the stage does, so a stored value stays (the component's default writes the null, which deletes it); "
                    f"needs dagster-community-components>={REGISTRY_CASSANDRA}")
        notes.append("the DataFrame holds only the mapped columns. A value that does not fit its column fails the sink asset, where the stage sends that record to error; a record without its key fails it "
                     "too, and stops the pipeline in StreamSets. Not run against a Cassandra server")
        return s, "CassandraWriterComponent", a, notes, {a_: _el("${record:value('" + b + "')}") for a_, b in maps}
    if s.cls == "JdbcDTarget":
        table = _pick(c, "tableNameTemplate")
        op = _pick(c, "defaultOperation") or "INSERT"
        if (_pick(c, "changeLogFormat") or "NONE") != "NONE" or op not in ("INSERT", "UPDATE", "DELETE", "UPSERT") or not isinstance(table, str) or not table or dyn(table):
            return None
        if any(r.get("columnName") for r in _rows(_pick(c, "columnNames"))) or c.get("fieldToColumnMapping"):
            return None
        schema, _, tbl = table.rpartition(".")
        url_env = "SDC_SQLALCHEMY_URL_" + re.sub(r"[^A-Za-z0-9]", "_", s.instance).upper()
        notes.append(f"set {url_env} to a SQLAlchemy URL for the database: the component does not derive it from the stage's JDBC URL, user and password")
        notes.append("rows go in with INSERT (dataframe_to_table, if_exists: append, match_table_columns: true): a frame column with no column in the table is dropped and logged, "
                     "as the JDBC Producer drops a field with no column; a table that does not exist yet is created (types from the data), where the JDBC Producer fails")
        notes.append("error records and per-batch commits are not reproduced: a failed insert fails the sink asset")
        attrs = {"table": tbl, **({"schema_name": schema} if schema else {}), "database_url_env_var": url_env, "if_exists": "append", "match_table_columns": True}
        if op != "INSERT":
            code = {"INSERT": "1", "DELETE": "2", "UPDATE": "3", "UPSERT": "4"}[op]
            attrs.update(operation=op.lower(), key_columns="auto", operation_column=OP_COLUMN, strip_delete_column=True)
            notes[-2] = ("rows are applied by the table's primary key (dataframe_to_table key_columns: auto, registry 0.10.228), read from the table at run time as the JDBC "
                         "Producer does; the table must exist and have a primary key. match_table_columns drops a frame column with no column in the table, for inserts and updates")
            notes.append(f"each record's sdc.operation.type crosses as {OP_COLUMN} ({code}, the stage's default {op}, when a record has none) and is applied per row "
                         "(operation_column): 1 inserts, 2 deletes by key, 3 updates a matching row only, 4 updates or inserts; another code fails the sink asset, where "
                         "StreamSets applies its unsupported-operation handling")
            return s, "DataframeToTableComponent", attrs, notes, {OP_COLUMN: _HEADER_OP.replace("')", f"', '{code}')")}
        notes.append("default operation INSERT: a record's own sdc.operation.type header is not applied (the plain insert path keeps creating a missing table and needs "
                     "no primary key); a pipeline fed by a CDC origin should set the stage's default operation, or edit the sink to key_columns: auto + operation_column")
        return s, "DataframeToTableComponent", attrs, notes
    if s.cls == "DatabricksDeltaLakeDTarget":
        attrs, more = _databricks_target(s)
        if attrs is None:
            return None
        return (s, "DataframeToDatabricksComponent", attrs, notes[:1] + more) + (({OP_COLUMN: _HEADER_OP.replace("')", "', '1')")},) if attrs["mode"] == "upsert" else ())
    return None


_OFFSET_SENTINEL = "__SDC_OFFSET__"
_HEADER_OP = "lambda rec=None, f=None: rec.attrs.get('sdc.operation.type')"


def _es_reader_query(query: str, field: str):
    """The query without its offset clause, as the registry elasticsearch_reader takes it, or raises ValueError when the query is not the shape the reader
    reproduces: `${OFFSET}` used once, in `{"range": {<offset field>: {"gt": ${OFFSET}}}}` that is the whole query or one clause of a bool's must/filter,
    no top-level key but `query` and `sort`, and any sort ascending on the offset field only (the reader sorts by it and pages with search_after)."""
    import json as _json
    text = query.replace('"${OFFSET}"', f'"{_OFFSET_SENTINEL}"').replace("${OFFSET}", f'"{_OFFSET_SENTINEL}"')
    if text.count(_OFFSET_SENTINEL) != 1:
        raise ValueError("${OFFSET} is not used exactly once")
    body = _json.loads(text)
    if not isinstance(body, dict) or set(body) - {"query", "sort"} or "query" not in body:
        raise ValueError("top-level keys other than query and sort")
    srt = body.get("sort")
    if srt is not None:
        items = srt if isinstance(srt, list) else [srt]
        for it in items:
            ok = it == field or (isinstance(it, dict) and list(it) == [field] and it[field] in ("asc", {"order": "asc"}))
            if not ok:
                raise ValueError("a sort other than ascending on the offset field")
    clause = {"range": {field: {"gt": _OFFSET_SENTINEL}}}
    q = body["query"]
    if q == clause:
        return None
    if isinstance(q, dict) and list(q) == ["bool"] and isinstance(q["bool"], dict):
        b = dict(q["bool"])
        for k in ("filter", "must"):
            v = b.get(k)
            if v == clause:
                del b[k]
                return {"query": {"bool": b}} if b else None
            if isinstance(v, list) and clause in v:
                rest = [x for x in v if x != clause]
                b[k] = rest
                if not rest:
                    del b[k]
                return {"query": {"bool": b}} if b else None
    raise ValueError("the offset is not a range gt clause on the offset field")


def _es_body(query: str, field: str) -> dict:
    """The query body with `${OFFSET}` as the JSON string "${OFFSET}" (StreamSets substitutes it as text, often unquoted), after the checks both reader
    modes need: no top-level key but `query` and `sort`, and any sort ascending on the offset field only (the reader sorts by it and pages with search_after)."""
    import json as _json
    out, i, instr = [], 0, False
    while i < len(query):                     # ${OFFSET} outside a JSON string becomes the string "${OFFSET}"; inside one it stays part of that string
        if query.startswith("${OFFSET}", i):
            out.append(_OFFSET_SENTINEL if instr else f'"{_OFFSET_SENTINEL}"')
            i += len("${OFFSET}")
            continue
        ch = query[i]
        if ch == '"' and (i == 0 or query[i - 1] != "\\"):
            instr = not instr
        out.append(ch)
        i += 1
    text = "".join(out)
    if _OFFSET_SENTINEL not in text:
        raise ValueError("no ${OFFSET} in the query")
    body = _json.loads(text)
    if not isinstance(body, dict) or set(body) - {"query", "sort"} or "query" not in body:
        raise ValueError("top-level keys other than query and sort")
    srt = body.get("sort")
    for it in ([] if srt is None else srt if isinstance(srt, list) else [srt]):
        if not (it == field or (isinstance(it, dict) and list(it) == [field] and it[field] in ("asc", {"order": "asc"}))):
            raise ValueError("a sort other than ascending on the offset field")
    return {"query": _json.loads(_json.dumps(body["query"]).replace(_OFFSET_SENTINEL, "${OFFSET}"))}


def _es_offset_type(init: str) -> str:
    """number for a finite number, date for ISO 8601 or Elasticsearch date math (now, now-1d/d), string otherwise. StreamSets passes the offset as text either way."""
    import math
    try:
        if math.isfinite(float(init)):
            return "number"
    except ValueError:
        pass
    if re.match(r"^now([+-/]|$)", init) or re.match(r"^\d{4}-\d{2}-\d{2}([T ][\d:.]+)?(Z|[+-]\d{2}:?\d{2})?$", init):
        return "date"
    return "string"


def _split_origin(p: Pipeline, order: list) -> tuple | None:
    """The one origin a registry reader component can run, as (stage, component class, attributes, notes), or None when it stays in the record graph.
    Today: an Elasticsearch origin in incremental mode whose offset is numeric and whose query `_es_reader_query` can rewrite (elasticsearch_reader), and a
    MongoDB origin with an OBJECTID, STRING or DATE offset whose connection string comes from the environment (mongodb_reader with offset_type)."""
    origins = [x for x in order if x.role == "origin"]
    if len(origins) != 1:
        return None
    s = origins[0]
    if s.cls == "MysqlDSource":
        attrs, notes = _mysql_cdc(p, s)
        return (s, "CdcEventsToDataframeComponent", attrs, notes) if attrs is not None else None
    if s.cls == "MongoDBDSource":
        attrs, notes = _mongo_reader(s)
        return (s, "MongodbReaderComponent", attrs, notes) if attrs else None
    if s.cls == "JdbcDSource":
        attrs, notes = _jdbc_query_consumer(s)
        return (s, "DatabaseQueryComponent", attrs, notes) if attrs else None
    if s.cls != "ElasticsearchDSource":
        return None
    c = s.conf
    uris = [u for u in (c.get("conf.httpUris") or []) if isinstance(u, str)]
    field, index, query, init = c.get("conf.offsetField") or "", c.get("conf.index"), c.get("conf.query"), str(c.get("conf.initialOffset") or "").strip()
    if not uris or not uris[0].startswith(("http://", "https://")) or not index or not query or not field or "." in field or "/" in field or not init:
        return None
    secured = bool(c.get("conf.useSecurity"))
    if secured and (c.get("conf.securityConfig.securityMode") or "BASIC") != "BASIC":
        return None                                       # AWS SigV4: the reader has no request signing
    if c.get("conf.isIncrementalMode") is False or s.events or "${" in index or "${" in uris[0]:
        return None
    otype = _es_offset_type(init)
    try:
        base, mode = _es_reader_query(str(query), field), "filter"
    except ValueError:
        try:
            base, mode = _es_body(str(query), field), "substitute"
        except ValueError:
            return None
    # initial_offset exactly as written: since 0.10.227 (templates PR #148) the readers take it raw (no Jinja literal_eval), so the old leading-space
    # workaround is gone, also for values like 1e3 or an ObjectId hex that Python would read as a float
    attrs = {"index_name": index, "host": uris[0], **({"query": base} if base else {}), "offset_field": field, "initial_offset": init,
             **({"query_mode": "substitute"} if mode == "substitute" else {}), **({"offset_type": otype} if otype != "number" else {}),
             "page_size": int(c.get("conf.maxBatchSize") or 1000)}
    notes = ["runs as the registry's elasticsearch_reader (a second asset, upstream of the pipeline): it reads every document whose offset field is greater than the stored offset, "
             "paging with search_after sorted by the offset field and _id, and stores the new offset in its own materialization; the record graph reads its DataFrame",
             "the reader's _id and _score columns are dropped (the record holds the document source, as the stage gives it); documents cross as a DataFrame, so a field one document lacks "
             "is null in that record and an integer field some documents lack arrives as a float",
             "if the pipeline asset fails after the reader materialized, re-run only the pipeline asset (it reloads the stored DataFrame); re-running the reader moves past those documents",
             f"needs dagster-community-components>={REGISTRY_NEXT} (initial_offset taken as written; basic auth, query_mode substitute and offset_type: templates PRs #141, #148)",
             "only the first URI is used. Not run against a real Elasticsearch"]
    if mode == "substitute":
        notes.append("query_mode: substitute: ${OFFSET} is replaced in the query as the stage does (once per run, with the stored offset), and the reader sorts by the offset "
                     "field and pages with search_after instead of re-running the query per batch")
    if otype != "number":
        notes.append(f"offset_type: {otype}: the offset stays text ({init!r}){' and is compared as a date by Elasticsearch' if otype == 'date' else ''}")
    if secured:
        u, pw = _stage_env(s, "USERNAME"), _stage_env(s, "PASSWORD")
        attrs.update(username_env_var=u, password_env_var=pw)
        notes.append(f"basic auth: set {u} and {pw} (the export does not carry the credentials; templates PR #141)")
    else:
        notes.append("no credentials are sent (add api_key_env_var, or username_env_var and password_env_var, to the reader's defs.yaml if the cluster needs them)")
    return s, "ElasticsearchReaderComponent", attrs, notes


def _yaml_param(v, consts: dict, env: str):
    """A stage value for a component YAML field: a literal as it is, a lone runtime parameter `${NAME}` as `{{ env.SDC_PARAM_NAME or '<exported default>' }}`
    (read when the code location loads, like the record graph's SDC_PARAM_<NAME>), anything computed as None."""
    v = "" if v is None else str(v)
    m = re.fullmatch(r"\$\{\s*([A-Za-z_]\w*)\s*\}", v.strip())
    if m:
        name = m.group(1)
        dflt = str(consts.get(name, "")).replace("'", "")
        return "{{ env." + f"SDC_PARAM_{name}" + (f" or '{dflt}'" if dflt else f" or 'SET_SDC_PARAM_{name}'") + " }}"
    if "${" in v or "#{" in v:
        return None
    return v


def _mysql_cdc(p: Pipeline, s: Stage) -> tuple[dict | None, list[str]]:
    """MySQL Binary Log origin on the registry's mysql_cdc_monitor sensor and cdc_events_to_dataframe asset (0.10.232). Returns the asset's attributes with
    the sensor's under `_monitor`, or (None, why) when a setting has no equivalent."""
    c, consts = s.conf, {k: v for k, v in p.constants.items()}
    e = re.sub(r"[^A-Za-z0-9]", "_", s.instance).upper()
    host = _yaml_param(c.get("config.hostname"), consts, e)
    user = _yaml_param(c.get("config.username"), consts, e)
    port = _yaml_param(c.get("config.port") or 3306, consts, e)
    sid = _yaml_param(c.get("config.serverId"), consts, e)
    if None in (host, user, port, sid) or not host or not user or not sid:
        return None, ["host, user, port or server id is an expression"]
    pw = str(c.get("config.password") or "")
    m = re.fullmatch(r"\$\{\s*([A-Za-z_]\w*)\s*\}", pw.strip())
    pw_env = f"SDC_SECRET_{m.group(1)}" if m else _stage_env(s, "PASSWORD")
    include = [t.strip() for t in str(c.get("config.includeTables") or "").split(",") if t.strip()]
    ignore = [t.strip() for t in str(c.get("config.ignoreTables") or "").split(",") if t.strip()]
    notes = []
    mon = {"host": host, "port": port, "username": user, "password_env_var": pw_env, "server_id": sid}
    if include:
        dbs = sorted({t.split(".", 1)[0] for t in include if "." in t})
        if len(dbs) != len({t.split(".", 1)[0] for t in include}) or any("%" in d or "*" in d for d in dbs):
            return None, ["Include Tables names a database pattern or a table without its database"]
        mon.update(databases=dbs, table_patterns=include)
    else:
        db_env = f"SDC_MYSQL_DATABASE_{e}"
        mon.update(database="{{ env." + db_env + " or 'SET_" + db_env + "' }}", table_patterns=["*"])
        notes.append(f"StreamSets read every database on the server (Include Tables is empty); the monitor tracks named databases: set {db_env}, or list them under "
                     "`databases` in the sensor's defs.yaml")
    if ignore:
        mon["ignore_table_patterns"] = ignore
    if c.get("config.initialOffset"):
        mon["initial_offset"] = str(c.get("config.initialOffset"))
        notes.append(f"initial_offset {mon['initial_offset']!r} is used on the first tick; at cutover replace it with the Data Collector's last committed offset")
    elif c.get("config.startFromBeginning"):
        mon["on_first_run"] = "from_beginning"
    else:
        notes.append("first tick starts at the server's current position (Start from Beginning is off); at cutover set initial_offset to the Data Collector's last committed "
                     "offset (file:position) so no change is lost or replayed")
    if c.get("config.useSsl") is False or c.get("config.useSsl") is None:
        mon["ssl_disabled"] = True
        notes.append("TLS is off, as in the stage (ssl_disabled: true); turn it on if the server accepts TLS")
    if c.get("config.maxBatchSize"):
        mon["max_events_per_tick"] = int(c.get("config.maxBatchSize"))
    notes += [f"runs as the registry's mysql_cdc_monitor sensor (stopped by default) and cdc_events_to_dataframe asset (needs dagster-community-components>={REGISTRY_CDC}): "
              "each tick reads the binlog from the sensor's stored position until it catches up and starts one run of the job that materializes the changes asset and this "
              "pipeline; the position is the sensor's cursor",
              "a micro-batch, not a continuous stream: changes wait for the next tick (30 s minimum interval)",
              "each change becomes a record shaped like the stage's: /Type (INSERT, UPDATE, DELETE), /Table, /Database, /BinLogFilename, /BinLogPosition, /Data (the row after "
              "an insert or update) or /OldData (the row a delete removed), and the attribute sdc.operation.type (1 insert, 2 delete, 3 update). An update's before image is not "
              "carried (/OldData is empty on an update)",
              "values cross the run_config as strings for decimals, dates and bytes; for typed values set batch_transport: parquet and a batch_path both the sensor and the run can "
              "read (object storage in Dagster+). An integer column that is null in some rows stays integer (nullable Int64, registry 0.10.234). Rows of several "
              "tables share one frame, so a column one table lacks is dropped from that table's records only when it is null in every one of them",
              f"the metadata columns are named {CDC_META_PREFIX}table, {CDC_META_PREFIX}schema, {CDC_META_PREFIX}log_file, {CDC_META_PREFIX}log_pos (metadata_prefix, "
              f"registry {REGISTRY_234}), so a source column named table or schema keeps its value; a source column with one of those prefixed names fails the run "
              "(on_metadata_collision: fail) instead of being overwritten",
              f"set {pw_env} (the replication user's password)"
              + "".join(f", SDC_PARAM_{n}" for n in re.findall(r"env\.SDC_PARAM_(\w+)", json.dumps(mon))) + ". Not run against a real MySQL; the monitor is not live-validated"]
    for k in ("config.connectTimeout", "config.enableKeepAlive", "config.maxWaitTime"):
        if c.get(k) not in (None, "", False):
            notes.append(f"{k.split('.', 1)[1]} has no equivalent on the monitor and is not applied")
            break
    return {"metadata_columns": ["table", "schema", "log_file", "log_pos"], "metadata_prefix": CDC_META_PREFIX, "on_metadata_collision": "fail",
            "_monitor": mon}, notes


_VALUE_EL = re.compile(r"\$\{\s*record:value\(\s*'/([A-Za-z_][\w]*)'\s*\)\s*\}")


def _hive_split(p: Pipeline, order: list) -> tuple[dict | None, str]:
    """Hive drift synchronization (Hive Metadata -> Hadoop FS data lane + Hive Metastore metadata lane, optionally a Hive Query executor on the Hadoop FS
    event lane) on registry components (0.10.232): hive_table_sync keeps the table's columns and partitions in step with the pipeline's frame,
    dataframe_to_parquet writes the files over WebHDFS, hive_query_asset runs an INVALIDATE METADATA. Returns ({stage roles, attrs, notes}, "") or (None, why)."""
    metas = [s for s in order if s.cls == "HiveMetadataDProcessor"]
    if not metas:
        return None, ""
    if len(metas) != 1:
        return None, "more than one Hive Metadata processor"
    m = metas[0]
    c, consts = m.conf, dict(p.constants)
    if len(m.outputs) != 2:
        return None, "the Hive Metadata processor does not have its data and metadata lanes"
    data = [s for s in order if m.outputs[0] in s.inputs]
    meta = [s for s in order if m.outputs[1] in s.inputs]
    if len(data) != 1 or data[0].cls != "HdfsDTarget" or len(meta) != 1 or meta[0].cls != "HiveMetastoreDTarget" or len(data[0].inputs) != 1 or len(meta[0].inputs) != 1:
        return None, "the data lane does not go to one Hadoop FS destination and the metadata lane to one Hive Metastore destination"
    hdfs, store = data[0], meta[0]
    queries = [s for s in order if any(e in s.inputs for e in hdfs.events)]
    if any(q.cls != "HiveQueryDExecutor" for q in queries) or len(queries) > 1:
        return None, "the Hadoop FS event lane feeds a stage other than one Hive Query executor"
    db = _yaml_param(c.get("dbNameEL") or "default", consts, "")
    table = _yaml_param(c.get("tableNameEL"), consts, "")
    if not db or not table:
        return None, (f"the table name ({c.get('tableNameEL')!r}) or database name is a record expression: hive_table_sync keeps one literal table in step "
                      "(one component instance per table, or keep the stages in StreamSets)")
    parts = []
    for e in c.get("partitionList") or []:
        mm = _VALUE_EL.fullmatch(str(e.get("valueEL") or "").strip())
        if not e.get("name") or not mm or mm.group(1) != e.get("name"):
            return None, f"partition {e.get('name')!r} takes its value from {e.get('valueEL')!r}, not from the record field of the same name"
        parts.append(e["name"])
    if c.get("externalTable"):
        loc = _yaml_param(c.get("tablePathTemplate"), consts, "")
        if not loc:
            return None, "the external table's path template is a record expression"
    else:
        loc = "/user/hive/warehouse/" + ("" if db == "default" else f"{db}.db/") + str(table)
    e = re.sub(r"[^A-Za-z0-9]", "_", m.instance).upper()
    he = re.sub(r"[^A-Za-z0-9]", "_", hdfs.instance).upper()
    host_env, port_env, web_env = f"SDC_HIVE_HOST_{e}", f"SDC_HIVE_PORT_{e}", f"SDC_WEBHDFS_URL_{he}"
    conn = {"host": "{{ env." + host_env + " or 'SET_" + host_env + "' }}", "port": "{{ env." + port_env + " or '10000' }}"}
    if c.get("hiveConfigBean.useCredentials"):
        conn.update(auth="LDAP", username="{{ env." + f"SDC_HIVE_USER_{e}" + " or 'SET_" + f"SDC_HIVE_USER_{e}" + "' }}", password_env_var=_stage_env(m, "PASSWORD"))
    sync = {**conn, "database": db, "table": table, "location": loc, "storage_format": "PARQUET", "create_table": True, "add_columns": True, "add_partitions": True,
            **({"partition_columns": parts} if parts else {}), "driver": "pyhive"}
    pq = {"file_path": "${" + web_env + "}" + loc + "".join(f"/{x}={{row.{x}}}" for x in parts) + "/sdc-{run_id}.parquet", "drop_routing_columns": bool(parts),
          "compression": "snappy"}
    notes = [f"Hive drift synchronization runs as registry components (needs dagster-community-components>={REGISTRY_CDC}): hive_table_sync creates {db}.{table} "
             "if it is missing, adds the columns a new field needs and registers new partitions, from the pipeline's frame; then dataframe_to_parquet writes the frame "
             f"under {loc} over WebHDFS" + (f", one directory per {parts} value" if parts else ""),
             f"set {host_env} / {port_env} (the HiveServer2 in {c.get('hiveConfigBean.hiveJDBCUrl')!r}) and {web_env} (the NameNode's WebHDFS URL, e.g. "
             f"webhdfs://namenode:9870, for {hdfs.conf.get('hdfsTargetConfigBean.hdfsUri')!r}); Kerberos needs auth: KERBEROS and storage_options",
             f"files are Parquet (StreamSets wrote {hdfs.conf.get('hdfsTargetConfigBean.dataFormat') or 'its data format'}); a table hive_table_sync creates is EXTERNAL, "
             "STORED AS PARQUET",
             "each run adds a new file sdc-<run id>.parquet " + ("in every partition directory it writes" if parts else "to the table's directory")
             + f", as StreamSets added new files (dataframe_to_parquet fills {{run_id}} in file_path from registry {REGISTRY_234}); a re-executed run writes its own new file",
             "column types come from the frame's pandas dtypes, not from the JDBC precision/scale headers the processor read; set column_types to pin one",
             "a column type change is not applied (StreamSets fails the record; here the file holds the new type and Hive reads it as the old)",
             "not run against a Hive or HDFS cluster (the DDL is checked with plan() in the tests)"]
    qattrs, qnote = None, ""
    if queries:
        q = queries[0]
        qs = [str(x) for x in (q.conf.get("config.queries") or [])]
        if len(qs) == 1 and re.match(r"(?is)\s*invalidate\s+metadata\b", qs[0]):
            qe = re.sub(r"[^A-Za-z0-9]", "_", q.instance).upper()
            qattrs = {"host": "{{ env." + f"SDC_IMPALA_HOST_{qe}" + " or 'SET_" + f"SDC_IMPALA_HOST_{qe}" + "' }}",
                      "port": "{{ env." + f"SDC_IMPALA_PORT_{qe}" + " or '21050' }}", "driver": "impyla", "hql": f"INVALIDATE METADATA {db}.{table}"}
            qnote = (f"the Impala INVALIDATE METADATA after each file closed runs once per run after the files are written (hive_query_asset, impyla; set "
                     f"SDC_IMPALA_HOST_{qe} / SDC_IMPALA_PORT_{qe} for {q.conf.get('config.hiveConfigBean.hiveJDBCUrl')!r})")
        else:
            return None, f"the Hive Query executor runs {qs!r}; only a single INVALIDATE METADATA is mapped"
    return {"meta": m, "hdfs": hdfs, "store": store, "query": queries[0] if queries else None, "sync": sync, "parquet": pq, "hql": qattrs,
            "notes": notes + ([qnote] if qnote else [])}, ""


def _xml_split(p: Pipeline, order: list, split: tuple | None):
    """An XML Flattener that feeds the split destination directly, run as the registry xml_parser (flatten_style: xml_flattener, registry 0.10.228) between the
    record graph and the sink component, as (stage, attributes, notes); None when it stays in the record graph. Only when its output is the same as rt.xml_flatten's
    for well-formed input: a top-level source field, original fields kept, no output field, and no frame column computed from the fields it adds."""
    if not split or len(split[0].inputs) != 1:
        return None
    lane = split[0].inputs[0]
    f = next((x for x in order if lane in (x.outputs or [])), None)
    if f is None or f.cls != "XMLFlatteningDProcessor" or f.outputs != [lane] or f.events or f.preconditions or len(f.inputs) != 1:
        return None
    if any(lane in (x.inputs or []) for x in order if x is not split[0]):
        return None
    c = f.conf
    src = str(c.get("fromField") or "")
    if not re.fullmatch(r"/[A-Za-z0-9_]+", src) or not c.get("keepOriginalFields") or str(c.get("outputField") or "").strip("/"):
        return None
    if any(k != OP_COLUMN for k in (split[4] if len(split) > 4 else {})):
        return None                                       # e.g. an Elasticsearch index template evaluated per record could read a field the flattener adds
    attrs = {"xml_column": src[1:], "flatten_leaves": True, "flatten_style": "xml_flattener", "flatten_field_delimiter": c.get("fieldDelimiter") or ".",
             "flatten_attribute_delimiter": c.get("attrDelimiter") or "#", **({"flatten_record_delimiter": c["recordDelimiter"]} if c.get("recordDelimiter") else {}),
             **({"flatten_ignore_attributes": True} if c.get("ignoreAttributes") else {}),
             "flatten_on_error": "fail" if (f.on_error or "TO_ERROR") == "STOP_PIPELINE" else "drop"}
    notes = [f"runs as the registry's xml_parser (flatten_style: xml_flattener{', flatten_record_delimiter' if c.get('recordDelimiter') else ''}; needs "
             f"dagster-community-components>={REGISTRY_NEXT}), an asset between the record graph and the sink: the same names as the record runtime (root or record tag first, "
             "an index only on repeated siblings, attributes after the attribute delimiter, namespaces dropped), checked in tests/test_registry_0_10_228_routes.py",
             ("a record whose XML does not parse, lacks the field or has no record-delimiter element fails the run (flatten_on_error: fail, registry 0.10.229), as "
              "On Record Error: Stop Pipeline does" if (f.on_error or "TO_ERROR") == "STOP_PIPELINE" else
              "a record whose XML does not parse, lacks the field or has no record-delimiter element is left out (flatten_on_error: drop, registry 0.10.229), as the stage's "
              f"On Record Error ({f.on_error or 'TO_ERROR'}) takes it out of the flow; xml_parser logs it as a warning instead of counting it in the run's error stats"),
             "a flattened name that is already a field overwrites it" + (", as the stage does" if c.get("newFieldOverwrites") else " (the stage would send the record to error)"),
             "the flattened fields are DataFrame columns: a field one record lacks is null for that row, not absent"]
    return f, attrs, notes


_SA_URL = re.compile(r"rt\.sa_url\('((?:[^'\\\\]|\\\\.)*)', \((.*?)\), \((.*?)\), ")


def _const_value(expr: str, consts: dict) -> str | None:
    """The exported value of a generated argument: a C['NAME'] parameter or a string literal; None for anything computed."""
    import ast
    m = re.fullmatch(r"C\[('[^']*')\]", expr.strip())
    if m:
        v = consts.get(ast.literal_eval(m.group(1)))
        return None if v is None else str(v)
    try:
        v = ast.literal_eval(expr.strip())
    except (ValueError, SyntaxError):
        return None
    return v if isinstance(v, str) else None


OFFSET_ORIGINS = {"AmazonS3DSource", "SpoolDirDSource", "TableJdbcDSource", "JdbcDSource", "ForceDSource", "ElasticsearchDSource", "MongoDBDSource",
                  "MultiKafkaDSource", "KafkaDSource", "FileTailDSource", "JythonDSource"}       # origins that store an offset: an empty run is normal
_PROBE_ORIGINS = ("    rt.s3_origin(run, ", "    rt.spooldir_origin(run, ")


def _s3_connections(lines: list[str], registry: dict) -> dict[str, str]:
    """stage instance -> S3Connection resource key for each record-graph S3 origin. Origins whose access key is the same parameter (same SDC_SECRET_<NAME>)
    share one resource across pipelines; registry: key parameter -> resource key."""
    out = {}
    for ln in lines:
        if not ln.startswith("    rt.s3_origin(run, "):
            continue
        m = re.match(r"    rt\.s3_origin\(run, '([^']+)'", ln)
        km = re.search(r"key_fn=lambda rec=None, f=None: C\['([^']+)'\]", ln)
        param = km.group(1) if km else ""
        if param not in registry:
            registry[param] = "s3_" + (slug(param) if param else "default")
        out[m.group(1)] = registry[param]
    return out


def _sensor_src(p: Pipeline, name: str, lines: list[str], s3conns: dict, target: str, sched: tuple) -> str | None:
    """A stopped sensor for a pipeline whose only origin is S3 or Directory (record graph): each tick re-runs the origin call in probe mode (it lists what
    arrived after the stored offset, reads nothing) and requests one run when something is new. One run per tick, not one per object: the pipeline reads
    every new object itself from its offset, so per-object runs (the registry's s3_monitor / filesystem_monitor) would read the same objects twice."""
    origins = [ln for ln in lines if ln.startswith(_PROBE_ORIGINS)]
    if len([s for s in p.stages if s.role == "origin"]) != 1 or len(origins) != 1:
        return None
    ln = origins[0].replace("(run, ", "(probe, ", 1)
    inst = re.match(r"    rt\.[a-z0-9_]+\(probe, '([^']+)'", ln).group(1)
    res = s3conns.get(inst)
    interval = 60 if "spooldir_origin" in ln else 300
    m = re.match(r"\*/(\d+) ", sched[0])
    if m:
        interval = int(m.group(1)) * 60
    what = "S3 objects" if "s3_origin" in ln else "files"
    return (f"\n\n# Event-driven trigger: new {what} after the stored offset start one run (the run reads all of them). Stopped until you turn it on.\n"
            f"# A run that fails keeps its run_key, so the sensor waits for something newer: re-run it by hand (or rely on its retry policy).\n"
            f"@dg.sensor(name={name + '_sensor'!r}, target=dg.AssetSelection.assets({target}), minimum_interval_seconds={interval}, default_status=dg.DefaultSensorStatus.STOPPED)\n"
            f"def {name}_sensor(context: dg.SensorEvaluationContext" + (f", {res}: rt.S3Connection" if res else "") + "):\n"
            f"    C = rt.constants(*C_{name})\n"
            f"    probe = rt.Probe(context, {p.title!r}, C, rt.load_offsets(context, dg.AssetKey({name!r}))" + (f", conns={{{inst!r}: {res}}}" if res else "") + ")\n"
            f"{ln}\n"
            f"    new = probe.new()\n"
            f"    if not new:\n"
            f"        return dg.SkipReason('nothing new after the stored offset')\n"
            f"    return dg.RunRequest(run_key=f'{{len(new)}}:{{new[-1]}}')\n")


def _sql_connections(lines: list[str], consts: dict, registry: dict) -> dict[str, str]:
    """stage instance -> resource key, for each rt.sa_url stage whose JDBC URL and user are fixed by the export. Stages of any pipeline that share a URL
    and user share one SqlConnection resource (defs/resources.py); registry: (url, user) -> key, kept across pipelines."""
    from . import idioms
    out = {}
    for ln in lines:
        for m in _SA_URL.finditer(ln):
            url, user = _const_value(m.group(2), consts), _const_value(m.group(3), consts)
            mm = re.match(r"^jdbc:([a-z0-9]+):", url or "")
            if not mm or user is None:
                continue
            if (url, user) not in registry:
                registry[(url, user)] = idioms.resource_key(mm.group(1), url, set(registry.values()))
            out[m.group(1)] = registry[(url, user)]
    return out


def convert_pipeline(p: Pipeline, items: list[Item], overrides: dict | None = None, files: dict | None = None, project: dict | None = None) -> tuple[str, str, dict]:
    """(asset source, asset name, meta). project: state shared across pipelines (SQL connection resources, lineage specs); convert() reads it back."""
    from . import idioms
    project = project if project is not None else {}
    name = "ss_" + slug(p.title)
    lines, stubs, caveats, translated, replaced = [], [], [], 0, 0
    order = p.topo()
    split = _split_sink(p, order) if not any(t == p.title for t, _ in (overrides or {})) else None
    osplit = _split_origin(p, order) if not any(t == p.title for t, _ in (overrides or {})) else None
    sink_asset = origin_asset = xml_asset = ""
    xsplit = _xml_split(p, order, split)
    hsplit, hive_why = _hive_split(p, order) if not split and not any(t == p.title for t, _ in (overrides or {})) else (None, "")
    hive_extra = []
    cols = (split[4] if split and len(split) > 4 else {}) or {}
    colsrc = (", cols={" + ", ".join(f"{k!r}: {v}" for k, v in cols.items()) + "}") if cols else ""
    if split and split[1] == "CassandraWriterComponent":
        colsrc += ", only=True"
    for s in order:
        if hsplit and s is hsplit["meta"]:
            sink_asset = f"{name}_{slug(s.instance)}"
            pq_asset = f"{name}_{slug(hsplit['hdfs'].instance)}"
            docs = [{"type": "dagster_community_components.HiveTableSyncComponent", "attributes": {"asset_name": sink_asset, "upstream_asset_key": xml_asset or name,
                                                                                                    "group_name": "streamsets", **hsplit["sync"]}},
                    {"type": "dagster_community_components.DataframeToParquetComponent", "attributes": {"asset_name": pq_asset, "upstream_asset_key": sink_asset,
                                                                                                         "group_name": "streamsets", **hsplit["parquet"]}}]
            hive_extra = [{"asset": pq_asset, "deps": [sink_asset]}]
            if hsplit["hql"]:
                q_asset = f"{name}_{slug(hsplit['query'].instance)}"
                docs.append({"type": "dagster_community_components.HiveQueryAssetComponent", "attributes": {"asset_name": q_asset, "group_name": "streamsets",
                                                                                                             "deps": [pq_asset], **hsplit["hql"]}})
                hive_extra.append({"asset": q_asset, "deps": [pq_asset]})
            import yaml
            files[f"defs/{slug(p.title)}/{sink_asset}/defs.yaml"] = yaml.safe_dump_all(docs, sort_keys=False, width=140)
            translated += 1
            for t in hsplit["notes"]:
                caveats.append(f"{s.instance}: {t}")
            lines.append(f"    rt.frame_sink(run, {s.instance!r}, inputs={s.inputs!r})")
            continue
        if hsplit and s in (hsplit["hdfs"], hsplit["store"], hsplit["query"]):
            translated += 1
            continue
        if xsplit and s is xsplit[0]:
            xml_asset = f"{name}_{slug(s.instance)}"
            import yaml
            files[f"defs/{slug(p.title)}/{xml_asset}/defs.yaml"] = yaml.safe_dump(
                {"type": "dagster_community_components.XmlParser", "attributes": {"asset_name": xml_asset, "upstream_asset_key": name, "group_name": "streamsets", **xsplit[1]}},
                sort_keys=False, width=140)
            translated += 1
            for t in xsplit[2]:
                caveats.append(f"{s.instance}: {t}")
            lines.append(f"    rt.frame_sink(run, {s.instance!r}, inputs={s.inputs!r}{colsrc})")
            continue
        if osplit and s is osplit[0]:
            origin_asset = f"{name}_{slug(s.instance)}"
            import yaml
            attrs = {k: v for k, v in osplit[2].items() if not k.startswith("_")}
            docs = [{"type": f"dagster_community_components.{osplit[1]}", "attributes": {"asset_name": origin_asset, "group_name": "streamsets", **attrs}}]
            if "_monitor" in osplit[2]:
                cdc_job = f"{name}_cdc_job"
                docs.append({"type": "dagster_community_components.MySQLCDCMonitorSensorComponent",
                             "attributes": {"sensor_name": f"{name}_binlog_sensor", **osplit[2]["_monitor"], "job_name": cdc_job, "op_name": origin_asset,
                                            "minimum_interval_seconds": 30, "default_status": "stopped", "emit_materialization": False}})
            files[f"defs/{slug(p.title)}/{origin_asset}/defs.yaml"] = yaml.safe_dump_all(docs, sort_keys=False, width=140)
            translated += 1
            for t in osplit[3]:
                caveats.append(f"{s.instance}: {t}")
            if osplit[1] == "CdcEventsToDataframeComponent":
                lines.append(f"    rt.cdc_frame_origin(run, {s.instance!r}, sdc_origin, outputs={s.outputs!r}, "
                             f"meta_prefix={osplit[2].get('metadata_prefix', '')!r})")
                continue
            drop = ['_id', '_score'] if osplit[1] == "ElasticsearchReaderComponent" else []          # the reader's own columns; MongoDB's _id is part of the document
            lines.append(f"    rt.frame_origin(run, {s.instance!r}, sdc_origin, outputs={s.outputs!r}, drop={drop!r})")
            continue
        if split and s is split[0]:
            sink_asset = f"{name}_{slug(s.instance)}"
            attrs = {"asset_name": sink_asset, "upstream_asset_key": xml_asset or name, "group_name": "streamsets", **split[2]}
            import yaml
            files[f"defs/{slug(p.title)}/{sink_asset}/defs.yaml"] = yaml.safe_dump({"type": f"dagster_community_components.{split[1]}", "attributes": attrs}, sort_keys=False, width=140)
            translated += 1
            for t in split[3]:
                caveats.append(f"{s.instance}: {t}")
            if not xml_asset:                             # with an xml_parser in between, the flattener's input is the frame
                lines.append(f"    rt.frame_sink(run, {s.instance!r}, inputs={s.inputs!r}{colsrc})")
            continue
        src = (overrides or {}).get((p.title, s.instance))
        if src is not None:
            mod = f"ov_{slug(p.title)}_{slug(s.instance)}"
            files[f"overrides/{mod}.py"] = src
            lines.append(f"    {_override_call(s, 'ovr.' + mod)}")
            replaced += 1
            items.append(Item("stage", f"{p.title} / {s.instance} ({s.cls})", name, REVIEW, "hand-written",
                              [f"replaced by hand-written code (overrides/{mod}.py); review it against the original stage's behavior"]))
            caveats.append(f"{s.instance}: replaced by hand-written code (overrides/{mod}.py)")
            continue
        try:
            call, notes = emit(p, s, files)
            translated += 1
            for t in notes:
                caveats.append(f"{s.instance}: {t}")
            lines.append(f"    {call}")
        except (_Stub, Untranslatable, KeyError, TypeError, ValueError, IndexError) as e:
            why = str(e) if isinstance(e, (_Stub, Untranslatable)) else f"the stage's configuration is incomplete or unexpected ({type(e).__name__}: {e})"
            if hive_why and s.cls in ("HiveMetadataDProcessor", "HiveMetastoreDTarget", "HdfsDTarget", "HiveQueryDExecutor"):
                why += f"; the registry's hive_table_sync route (dagster-community-components>={REGISTRY_CDC}) does not apply: {hive_why}"
            stubs.append((s, why))
            lines.append(f"    {_stub_call(s, why)}")
            detail = [f"{s.stage_name}"]
            if s.cls in SCRIPTS:
                detail.append("script: " + str(s.conf.get("script") or "")[:1500].replace("\n", " ⏎ "))
            items.append(Item("stage", f"{p.title} / {s.instance} ({s.cls})", name, UNMAPPED, "stub", [why, *detail], {}))
    origin = [s for s in order if s.role == "origin"]
    streaming = [STREAMING_ORIGINS[s.cls] for s in origin if s.cls in STREAMING_ORIGINS and (p.title, s.instance) not in (overrides or {}) and not (osplit and s is osplit[0])]
    streaming += [BATCHED_CONTINUOUS[s.cls] + " origin (polls forever in StreamSets, read as one batch here)" for s in origin if s.cls in BATCHED_CONTINUOUS]
    if p.execution_mode and p.execution_mode not in ("STANDALONE", "CLUSTER_BATCH", "BATCH"):
        caveats.append(f"execution mode {p.execution_mode} is not reproduced (a Dagster run is one batch process)")
    if p.error_stage and p.error_stage not in ("ToErrorNullDTarget", "DiscardDTarget"):
        caveats.append(f"error records are counted, not written to the configured error destination ({p.error_stage})")
    elif p.error_stage:
        caveats.append("error records are counted and discarded (as the pipeline's error destination does)")
    if p.start_event_stage and p.start_event_stage != "ToErrorNullDTarget":
        caveats.append(f"pipeline start event handler ({p.start_event_stage}) is not run")
    if p.stop_event_stage and p.stop_event_stage != "ToErrorNullDTarget":
        caveats.append(f"pipeline stop event handler ({p.stop_event_stage}) is not run")
    consts = {k: v for k, v in p.constants.items() if k not in p.secret_constants}
    secrets = list(p.secret_constants)
    stage_count = len(order)
    shape = workload_shape(p)[0]
    # Dagster idioms (idioms.py): launchpad config, shared SQL connection resources, lineage, kinds, checks, schedule, pool, retry, tags, owners
    fields = idioms.config_fields(consts)
    cfg_src, cfg_cls = idioms.config_class(name, fields, consts)
    conns = _sql_connections(lines, consts, project.setdefault("resources", {}))
    s3conns = _s3_connections(lines, project.setdefault("s3", {}))
    rtypes = {**{r: "rt.SqlConnection" for r in conns.values()}, **{r: "rt.S3Connection" for r in s3conns.values()}}
    skip = {s.instance for s in (split[0] if split else None, osplit[0] if osplit else None, xsplit[0] if xsplit else None) if s is not None}
    srcs, dsts = idioms.lineage(p, skip)
    for inst, key, kind in srcs + dsts:
        e = project.setdefault("lineage", {}).setdefault(tuple(key), {"kind": kind, "writers": set(), "readers": set()})
        (e["writers"] if (inst, key, kind) in dsts else e["readers"]).add(name)
    dst_conn = next((conns[s.instance] for s in order if s.role == "destination" and s.instance in conns), None)
    pool = dst_conn or next(iter(dict.fromkeys(conns.values())), None)
    origin_ok = any(s.role == "origin" for s in order) and not any(s.role == "origin" for s, _ in stubs)
    sched = idioms.schedule(p, shape, origin_ok)
    target = ", ".join(repr(a) for a in (origin_asset, name, xml_asset, sink_asset) if a)
    sensor = _sensor_src(p, name, lines, s3conns, target, sched) if sched else None
    dest_insts = [s.instance for s in order if s.role == "destination"]
    whole_read = shape == "batch" and not any(s.cls in OFFSET_ORIGINS for s in order if s.role == "origin") and bool(dest_insts)
    cdc_sensor = f"{name}_binlog_sensor" if osplit and "_monitor" in osplit[2] else ""
    project.setdefault("triggers", {})[name] = {"sched": sched, "sensor": sensor, "target": target, "cdc": cdc_sensor}
    retry = idioms.retry(p)
    tags, owners = idioms.tags(p), idioms.owners(p)
    head = textwrap.dedent(f'''\
        # StreamSets pipeline: {p.title!r} (id {p.id}, {p.execution_mode or "no execution mode"}); source: {p.source}
        # Runtime parameters (the pipeline's constants): set them in the launchpad ({cfg_cls}), or with SDC_PARAM_<NAME>; credential parameters come from SDC_SECRET_<NAME>.
        C_{name} = ({consts!r}, {secrets!r})
        ''') + "\n\n" + cfg_src
    body = "\n".join(lines) or "    pass"
    desc = ((p.description.strip() + "\n\n") if p.description.strip() else "") + f"Converted from StreamSets pipeline {p.title!r}: {translated} of {stage_count} stage(s) translated" + (f", {len(stubs)} loud stub(s)" if stubs else "")
    dec = [f"name={name!r}", 'group_name="streamsets"', "kinds={" + ", ".join(repr(k) for k in idioms.kinds(p)) + "}", f"description={desc!r}", f"tags={tags!r}"]
    if owners:
        dec.append(f"owners={owners!r}")
    if pool:
        dec.append(f"pool={pool!r}")
    if retry:
        dec.append(f"retry_policy={retry}")
    dec.append(f"__SDC_DEPS_{name}__")
    dec.append(f"__SDC_AUTO_{name}__")
    dec.append(f"check_specs=[dg.AssetCheckSpec('no_error_records', asset={name!r}, description='Warns when the run sent records to the error lane (counts per stage in the check metadata)')"
               + (f", dg.AssetCheckSpec('records_written', asset={name!r}, description='Warns when a run wrote nothing (this pipeline reads its whole source on every run)')" if whole_read else "") + "]")
    if origin_asset:
        dec.append(f"ins={{'sdc_origin': dg.AssetIn(key=dg.AssetKey({origin_asset!r}))}}")
    allc = {**conns, **s3conns}
    sig = ["context: dg.AssetExecutionContext", f"config: {cfg_cls}"] + [f"{r}: {rtypes[r]}" for r in dict.fromkeys(allc.values())] + (["sdc_origin"] if origin_asset else [])
    conn_arg = (", conns={" + ", ".join(f"{i!r}: {r}" for i, r in allc.items()) + "}") if allc else ""
    dmap = {inst: tuple(key) for inst, key, _ in dsts}
    project.setdefault("dests", {})[name] = dmap
    code = (head + "\n\n@dg.asset(" + ",\n          ".join(x for x in dec) + ")\n"
            + f"def {name}({', '.join(sig)}):\n"
            + f"    C = rt.constants(*C_{name}, overrides=config.model_dump())\n"
            + f"    run = rt.Run(context, {p.title!r}, C, rt.load_offsets(context, dg.AssetKey({name!r})), pid={p.id!r}{conn_arg})\n"
            + (f"    run.dests = {set(dest_insts)!r}\n" if dest_insts else "")
            + body + "\n    stats = run.execute()\n"
            + (f"    for m in rt.report_destinations(run, __SDC_DESTS_{name}__):\n        context.log_event(m)\n" if dmap else "")
            + ("    yield dg.Output(rt.frame(run" + (", typed=True" if (split and split[1] == "DataframeToDatabricksComponent") or hsplit else "") + "), metadata=rt.materialize_metadata(run, stats))\n"
               "    yield rt.error_check(stats)\n" + ("    yield rt.records_check(run)\n" if whole_read else "")
               if sink_asset else
               "    yield dg.MaterializeResult(metadata=rt.materialize_metadata(run, stats), check_results=[rt.error_check(stats)" + (", rt.records_check(run)" if whole_read else "") + "])\n")
            + f"__SDC_TRIGGER_{name}__")
    if osplit and "_monitor" in osplit[2]:
        code += (f"\n\n# The job the MySQL CDC monitor sensor starts (defs/{slug(p.title)}/{origin_asset}/defs.yaml): the changes asset, then this pipeline.\n"
                 f"{name}_cdc_job = dg.define_asset_job({name + '_cdc_job'!r}, selection=dg.AssetSelection.assets({origin_asset!r}, {name!r}))\n")
    status = CONVERTED
    if stubs or caveats or streaming:
        status = REVIEW
    if not origin or any(s.role == "origin" for s, _ in stubs):
        status = UNMAPPED
    shape, shape_note = workload_shape(p)
    if osplit and "_monitor" in osplit[2]:
        shape, shape_note = "polling", "continuous in StreamSets; here micro-batches started by the registry's mysql_cdc_monitor sensor"
    notes = [f"workload: {shape_note}", f"{translated}/{stage_count} stages translated" + (f", {replaced} replaced by hand-written code" if replaced else "")]
    if streaming:
        notes.append("continuous origin: " + ", ".join(streaming))
    from .components_plan import plan as _plan
    cp = _plan(p)
    if cp["ready"]:
        caveats_cp = f"registry components could run this pipeline: origin {cp['origin']}; polars_pipeline/warehouse_pipeline ops {[o['op'] for o in cp['ops']]}; " + "; ".join(cp["destinations"])
    else:
        caveats_cp = ("registry components cover part of this pipeline: " + (f"origin {cp['origin']}; " if cp["origin"] else "") + (f"ops {[o['op'] for o in cp['ops']]}; " if cp["ops"] else "")
                      + "not covered: " + "; ".join(cp["gaps"][:6]) + ("; ..." if len(cp["gaps"]) > 6 else ""))
    items.insert(next((i for i, x in enumerate(items) if x.kind == "stage" and x.artifact == name), len(items)),
                 Item("pipeline", p.title, name, status, "stubs" if stubs else ("caveats" if caveats else ""), notes + caveats + [caveats_cp],
                      {"asset": name, "deps": [origin_asset] if origin_asset else [],
                       **({"assets": [{"asset": name, "deps": [origin_asset] if origin_asset else []}] + ([{"asset": xml_asset, "deps": [name]}] if xml_asset else [])
                           + ([{"asset": sink_asset, "deps": [xml_asset or name]}] if sink_asset else []) + hive_extra
                           + ([{"asset": origin_asset, "deps": []}] if origin_asset else [])} if (sink_asset or origin_asset) else {})}))
    return code, name, {"resources": sorted(set(conns.values())), "s3_resources": sorted(set(s3conns.values())), "records_check": whole_read, "pool": pool or "", "schedule": list(sched) if sched else [], "retry": bool(retry), "kinds": idioms.kinds(p),
                        "lineage": {"sources": ["/".join(k) for _, k, _ in srcs], "destinations": ["/".join(k) for _, k, _ in dsts]}, "config_fields": list(fields),
                        "sink_component": sink_asset, "origin_component": origin_asset, "transform_component": xml_asset, "component_plan": cp, "shape": shape, "translated": translated, "stages": stage_count, "stubs": [(s.instance, w) for s, w in stubs], "caveats": caveats,
                        "coverage": coverage(stage_count, (1 if sink_asset else 0) + (1 if origin_asset else 0) + (1 if xml_asset else 0), len(stubs)),
                        "streaming": streaming, "secrets": secrets, "constants": list(consts), "status": status}


def engine_tier1(est: Estate, action: str = "noop") -> str:
    """defs.yaml for the registry's StreamSetsEngineComponent: every Data Collector pipeline stays on its engine and Dagster observes (noop) or starts it.
    Transformer pipelines are skipped (the component talks to the Data Collector REST API)."""
    import yaml
    pipes = [p for p in est.pipelines.values() if not is_transformer(p)]
    if not pipes:
        return ""
    attrs = {"base_url_env_var": "STREAMSETS_ENGINE_URL", "username_env_var": "STREAMSETS_USERNAME", "password_env_var": "STREAMSETS_PASSWORD",
             "pipelines": [{"pipeline_id": p.id, "asset_key": f"streamsets_engine/{slug(p.title)}", "description": p.title} for p in pipes],
             "action": action, "polling_sensor": True, "require_running": action == "start", "group_name": "streamsets_engine"}
    return yaml.safe_dump({"type": "dagster_community_components.StreamSetsEngineComponent", "attributes": attrs}, sort_keys=False, width=140)


def convert(est: Estate, pkg: str = "streamsets_migrated", overrides: dict | None = None, engine_action: str | None = None, dataframe_route: bool = False) -> Result:
    """overrides: {(pipeline title, stage instance): python source} replacing a stage with hand-written code (`process(records, sdc)`; origins: `produce(sdc)`)."""
    from .questions import build_questions
    res = Result()
    for (t, i) in overrides or {}:
        if t not in est.pipelines or est.pipelines[t].stage(i) is None:
            raise ValueError(f"override target {t!r} / {i!r} does not exist in the export")
    chunks, metas, project = [], {}, {}
    for title, p in est.pipelines.items():
        try:
            p.topo()
        except ValueError as e:
            res.items.append(Item("pipeline", title, "", UNMAPPED, "cycle", [str(e)]))
            continue
        if is_transformer(p):
            from .components_emit import Gap, build
            try:
                built = build(p, {k: v for k, v in p.constants.items() if k not in p.secret_constants})
            except (Gap, KeyError, IndexError) as e:
                built, gap = None, str(e)
            if built:
                names = []
                for aname, docs in built["assets"].items():
                    for i, d in enumerate(docs):
                        rel = f"defs/{slug(title)}/{aname}{'' if len(docs) == 1 else '_' + str(i)}/defs.yaml"
                        res.files[rel] = d
                    names.append(aname)
                comp_assets = []
                for aname, docs in built["assets"].items():
                    comp_assets.append({"asset": aname, "deps": [aname + "_frame"] if len(docs) > 1 else []})
                    if len(docs) > 1:
                        comp_assets.append({"asset": aname + "_frame", "deps": []})
                res.items.append(Item("pipeline", title, ", ".join(names), REVIEW, "components",
                                      [f"workload: {workload_shape(p)[1]}", f"Transformer pipeline emitted as registry components ({len(built['assets'])} destination(s)): polars_pipeline steps"
                                       + (" and dataframe_to_json" if any(len(d) > 1 for d in built['assets'].values()) else "")] + built["notes"],
                                      {"assets": comp_assets}))
                res.meta.setdefault("pipelines", {})[title] = {"translated": len(p.stages), "stages": len(p.stages), "stubs": [], "caveats": built["notes"], "streaming": [],
                                                               "secrets": list(p.secret_constants), "constants": list(p.constants), "status": REVIEW, "asset": ", ".join(names),
                                                               "component_plan": {"ready": True, "gaps": [], "ops": [], "origin": "", "destinations": []}, "components": True, "shape": workload_shape(p)[0],
                                                               "coverage": coverage(len(p.stages), len(p.stages), 0)}
                continue
            res.meta.setdefault("component_gap", {})[title] = gap
        if dataframe_route and not any(t == title for t, _ in (overrides or {})):
            from . import sdc_frame
            try:
                b = sdc_frame.build(p, {k: v for k, v in p.constants.items() if k not in p.secret_constants})
            except sdc_frame.Gap as e:
                res.meta.setdefault("component_gap", {})[title] = str(e)
            else:
                for i, y in enumerate(b["yamls"]):
                    res.files[f"defs/{slug(title)}/{b['name']}{'' if len(b['yamls']) == 1 else '_' + str(i)}/defs.yaml"] = y
                res.items.append(Item("pipeline", title, b["name"], REVIEW, "components", [f"workload: {workload_shape(p)[1]}", "emitted as one registry polars_pipeline (--dataframe-route)"] + b["notes"],
                                      {"asset": b["name"], "deps": [], **({"assets": [{"asset": b["name"], "deps": [b["name"] + "_frame"]}, {"asset": b["name"] + "_frame", "deps": []}]} if len(b["yamls"]) > 1 else {})}))
                metas[title] = {"translated": len(p.stages), "stages": len(p.stages), "stubs": [], "caveats": b["notes"], "streaming": [], "secrets": list(p.secret_constants),
                                "constants": list(p.constants), "status": REVIEW, "asset": b["name"], "components": True, "shape": workload_shape(p)[0],
                                "component_plan": {"ready": True, "gaps": [], "ops": [], "origin": "", "destinations": []}, "coverage": coverage(len(p.stages), len(p.stages), 0)}
                continue
        code, name, meta = convert_pipeline(p, res.items, overrides, res.files, project)
        chunks.append((title, name, code))
        metas[title] = {**meta, "asset": name}
    deps = _lineage_deps(project.get("lineage", {}))
    header = ('"""Generated by streamsets-to-dagster from StreamSets pipeline {title!r}."""\nimport datetime  # noqa: F401  (freshness windows)\n\nimport dagster as dg\nfrom pydantic import Field  # noqa: F401  (launchpad config fields)\n\n'
              'from {up} import overrides as ovr  # noqa: F401  (hand-written stage replacements)\nfrom {up} import runtime as rt\n'
              'from {up} import scripts as scr  # noqa: F401  (JavaScript evaluators transpiled to Python)\nfrom {up}runtime import fx  # noqa: F401  (used by translated expressions)\n\n\n')
    names = {n for _, n, _ in chunks}
    ups = {n: sorted(k[0] for k in deps.get(n, []) if len(k) == 1 and k[0] in names) for n in names}
    period: dict = {}

    def expected(n, seen=()):
        """Seconds between expected materializations: a root's schedule; a downstream pipeline's slowest upstream; None when event-driven or unknown."""
        if n in period:
            return period[n]
        t = project["triggers"][n]
        if ups[n]:
            ps = [expected(u, seen + (n,)) for u in ups[n] if u not in seen]
            v = max(ps) if ps and all(ps) else None
        else:
            v = None if (t["sensor"] or not t["sched"]) else idioms.period_seconds(t["sched"][0])
        period[n] = v
        return v
    rules = []
    for title, name, code in chunks:
        ks = deps.get(name, [])
        t, fp = project["triggers"][name], idioms.freshness(expected(name))
        auto = [f"freshness_policy={fp}"] if fp else []
        if ups[name]:
            # eager().allow(<upstream pipelines>), as an applicator rule: bare eager() never fires when the pipeline also reads an external input
            # (a never-materialized lineage spec keeps any_deps_missing() true); allow() limits eager to the upstream pipeline assets
            rules.append({"name": f"{name}_after_upstream", "selection": f'key:"{name}"', "preset": "eager",
                          "allow_selection": " or ".join(f'key:"{u}"' for u in ups[name])})
        code = code.replace(f"__SDC_AUTO_{name}__", ",\n          ".join(auto)) if auto else code.replace(f"__SDC_AUTO_{name}__,\n          ", "")
        if ups[name]:
            trig = (f"\n\n# Runs when its upstream pipeline(s) {', '.join(ups[name])} materialize: AutomationCondition.eager().allow(<those assets>), set by the rule\n"
                    f"# {name}_after_upstream in defs/streamsets_automation/defs.yaml (definitions.py applies it). No schedule of its own.\n"
                    "# Needs the automation condition sensor turned on (Automation in the Dagster UI).\n")
        elif t["sensor"]:
            trig = t["sensor"]
        elif t["sched"]:
            s = t["sched"]
            trig = (f"\n\n# Control Hub's job schedule is not in the export. {s[1][:1].upper() + s[1][1:]}. Stopped until you set the cron and turn it on.\n"
                    f"{name}_schedule = dg.ScheduleDefinition(name={name + '_schedule'!r}, target=dg.AssetSelection.assets({t['target']}), cron_schedule={s[0]!r}, default_status=dg.DefaultScheduleStatus.STOPPED)\n")
        else:
            trig = ""
        code = code.replace(f"__SDC_TRIGGER_{name}__", trig)
        metas[title]["trigger"] = "automation" if ups[name] else "sensor" if t["sensor"] or t.get("cdc") else "schedule" if t["sched"] else ""
        metas[title]["sensor_name"] = t.get("cdc") or (f"{name}_sensor" if t["sensor"] else "")
        metas[title]["upstream_pipelines"] = ups[name]
        metas[title]["freshness_seconds"] = expected(name)
        if metas[title]["trigger"] != "schedule":
            metas[title]["schedule"] = []
        code = code.replace(f"__SDC_DEPS_{name}__", "deps=[" + ", ".join(f"dg.AssetKey({list(k)!r})" for k in ks) + "]") if ks else code.replace(f"__SDC_DEPS_{name}__,\n          ", "")
        shown = {i: k for i, k in project.get("dests", {}).get(name, {}).items() if not _intermediate(project["lineage"][k])}
        lmeta = {i: idioms.location_meta(list(k), project["lineage"][k]["kind"]) for i, k in shown.items()}
        code = (code.replace(f"__SDC_DESTS_{name}__", repr(shown) + (", " + repr({i: m for i, m in lmeta.items() if m}) if any(lmeta.values()) else "")) if shown else
                code.replace(f"    for m in rt.report_destinations(run, __SDC_DESTS_{name}__):\n        context.log_event(m)\n", ""))
        res.files[f"defs/{slug(title)}/pipeline.py"] = header.format(title=title, up="...") + code
        metas[title]["module"] = f"defs/{slug(title)}/pipeline.py"
        metas[title]["lineage"]["sources"] = ["/".join(k) for k in ks]       # external inputs, or the upstream pipeline asset for an intermediate table
        res.code += header.format(title=title, up="..") + code + "\n\n"
    if project.get("resources") or project.get("s3"):
        res.files["defs/resources.py"] = _resources_module(project.get("resources", {}), project.get("s3", {}))
    if project.get("lineage"):
        res.files["defs/streamsets_lineage.py"] = _lineage_module(project["lineage"])
    if rules:
        res.files["defs/streamsets_automation/defs.yaml"] = (
            "# Downstream pipelines run when an upstream pipeline materializes (eager, limited to those upstream assets).\n"
            "# Applied by defs_with_automation_rules in definitions.py; needs dagster-community-components>=" + REGISTRY_RULES + ".\n"
            + yaml.safe_dump({"type": "dagster_community_components.AutomationConditionApplicatorComponent",
                              "attributes": {"preserve_existing": True, "rules": rules}}, sort_keys=False, width=200))
    res.meta["resources"] = {k: _redact_url(u) for (u, _), k in project.get("resources", {}).items()}
    res.meta = {**res.meta, "pipelines": {**res.meta.get("pipelines", {}), **metas}}
    if engine_action:
        y = engine_tier1(est, engine_action)
        if y:
            res.files["defs/streamsets_engine/defs.yaml"] = y
            res.meta["engine_tier1"] = engine_action
    res.questions = build_questions(est, res)
    from .cutover import collect
    res.meta["connections"] = collect(est)
    return res


def _redact_url(url: str) -> str:
    url = re.sub(r"(?i)((?:password|pwd)=)[^&;]*", r"\1<removed>", url)
    return re.sub(r"//([^/@:]+):[^/@]*@", r"//\1:<removed>@", url)


def _intermediate(e: dict) -> bool:
    """A location a converted pipeline writes and another converted pipeline reads: not shown, the reader depends on the writer directly."""
    return bool(e["writers"]) and bool(e["readers"] - e["writers"])


def _lineage_deps(lineage: dict) -> dict[str, list[tuple]]:
    """pipeline asset -> its deps: an external input's key, or (writer asset,) when it reads what another converted pipeline writes. Depending on the
    writing pipeline rather than on the table keeps automation conditions working (a reader sees its upstream pipeline materialize). A read that would
    close a cycle (pipelines reading each other's output) is left out, since Dagster's asset graph must stay acyclic; the pipeline still reads it."""
    edges: dict = {}

    def reaches(a, b) -> bool:
        seen, todo = set(), [a]
        while todo:
            n = todo.pop()
            if n == b:
                return True
            if n not in seen:
                seen.add(n)
                todo.extend(edges.get(n, ()))
        return False
    out: dict = {}
    for key in sorted(lineage, key=str):
        e = lineage[key]
        for r in sorted(e["readers"]):
            if not e["writers"]:
                out.setdefault(r, []).append(key)                       # an input nothing converted writes: an external asset
            elif _intermediate(e):
                for w in sorted(e["writers"] - {r}):
                    if not reaches(r, w) and (w,) not in out.get(r, []):
                        edges.setdefault(w, set()).add(r)
                        out.setdefault(r, []).append((w,))
    return out


def _lineage_module(lineage: dict) -> str:
    out = ['"""External inputs and terminal outputs the StreamSets pipelines name with a fixed location (bucket and prefix, table, topic, index, collection, directory).',
           '',
           'Dagster does not materialize these. An input no converted pipeline writes is a dep of the pipelines that read it. An output no other converted',
           'pipeline reads depends on its pipeline, which reports a materialization for it after a run that wrote records to it. A location one pipeline',
           'writes and another reads is not listed: the reader depends on the writing pipeline directly, so automation conditions see the real upstream.',
           'Locations built from a record or a function are not listed. Runtime parameters resolve to their exported defaults: if you override a',
           'parameter that names a location, edit the key here too."""',
           'import dagster as dg', '', '']
    shown = [(k, e) for k, e in sorted(lineage.items(), key=lambda kv: str(kv[0])) if not _intermediate(e)]
    for i, (key, e) in enumerate(shown, 1):
        by = ", ".join(sorted(e["writers"])) or "no converted pipeline"
        desc = f"Named in the StreamSets export. Written by: {by}. Read by: {', '.join(sorted(e['readers'])) or 'no converted pipeline'}."
        deps = f", deps={sorted(e['writers'])!r}" if e["writers"] else ""
        md = idioms.location_meta(list(key), e["kind"])
        md = f", metadata={md!r}" if md else ""
        out.append(f"sdc_location_{i} = dg.AssetSpec(key={list(key)!r}, kinds={{{e['kind']!r}}}, group_name='streamsets_lineage', description={desc!r}{deps}{md})")
    return "\n".join(out) + "\n"


def _resources_module(registry: dict, s3: dict | None = None) -> str:
    rows = []
    for param, key in sorted((s3 or {}).items(), key=lambda kv: kv[1]):
        e = key.upper()
        rows.append(f"            {key!r}: rt.S3Connection(access_key_env_var={'SDC_CONN_' + e + '_ACCESS_KEY'!r}, secret_key_env_var={'SDC_CONN_' + e + '_SECRET_KEY'!r}, "
                    f"endpoint_url_env_var={'SDC_CONN_' + e + '_ENDPOINT_URL'!r}),  # S3 origins whose access key is " + (f"parameter {param}" if param else "not set (default AWS credentials)"))
    for (url, _user), key in sorted(registry.items(), key=lambda kv: kv[1]):
        env = f"SDC_CONN_{key.upper()}_URL"
        rows.append(f"            {key!r}: rt.SqlConnection(url_env_var={env!r}, jdbc_url={_redact_url(url)!r}),")
    return ('"""Connections: one Dagster resource per JDBC URL and user, and per S3 access-key parameter, shared by every stage, pipeline and sensor that uses it.\n\n'
            'S3: set SDC_CONN_<KEY>_ACCESS_KEY / _SECRET_KEY / _ENDPOINT_URL to replace the pipeline\'s own key, secret or endpoint for every S3 origin on it.\n'
            'Set SDC_CONN_<KEY>_URL to a full SQLAlchemy URL to point every stage on that connection somewhere else (and to keep the password out of the\n'
            'pipeline parameters). Unset, each stage builds its URL from the pipeline\'s parameters, as StreamSets does. The pipeline asset whose destination\n'
            'uses a connection runs in a pool of the same name: set a limit with `dagster instance concurrency set <key> <n>` to cap concurrent writers."""\n'
            'import dagster as dg\n\nfrom .. import runtime as rt\n\n\n@dg.definitions\ndef resources():\n    return dg.Definitions(\n        resources={\n'
            + "\n".join(rows) + "\n        }\n    )\n")


def write_project(result: Result, out_dir: Path, pkg: str) -> None:
    from . import runtime as _rt
    from .manifest import render_report
    out_dir.mkdir(parents=True, exist_ok=True)
    pipes = result.meta.get("pipelines", {}).values()
    deps = ['"dagster>=1.11"', '"sqlalchemy>=2"']
    sinks = [m["sink_component"] for m in pipes if m.get("sink_component")]
    xmls = [m["transform_component"] for m in pipes if m.get("transform_component")]          # an xml_parser between graph and sink: not run in dry mode either
    yamls = "".join(v for k, v in result.files.items() if k.endswith("defs.yaml"))
    if sinks:
        deps += ['"dagster-community-components>=0.10.206"', '"pandas"', '"requests"']
        if any("dataframe_to_kafka" in k or "DataframeToKafka" in v for k, v in result.files.items() for v in [v]):
            deps += ['"kafka-python"']
        if "DataframeToDatabricksComponent" in yamls:
            deps += ['"databricks-sql-connector"']
        if "DataframeToSnowflakeComponent" in yamls:
            deps += ['"snowflake-connector-python[pandas]"']
        if "MongodbWriterComponent" in yamls:
            deps += ['"pymongo"']
        if "ElasticsearchAssetComponent" in yamls:
            deps += ['"elasticsearch"']
        if "DataframeToS3Component" in yamls:
            deps += ['"boto3"', '"s3fs"']
        if "CassandraWriterComponent" in yamls:
            deps += [f'"dagster-community-components>={REGISTRY_CASSANDRA}"', '"cassandra-driver"']
    if any(m.get("origin_component") for m in pipes):
        deps += ['"dagster-community-components>=0.10.206"', '"pandas"']
        deps += ['"elasticsearch"'] if "ElasticsearchReaderComponent" in yamls else []
        deps += ['"pymongo"'] if "MongodbReaderComponent" in yamls else []
    if any(m.get("components") for m in pipes) or result.meta.get("engine_tier1"):
        deps += ['"dagster-community-components>=0.10.206"', '"polars"', '"pandas"', '"pyarrow"']
    if any(m["translated"] for m in pipes if not m.get("components")):
        deps += ['"pymysql"', '"databricks-sqlalchemy"', '"requests"']
        if "rt.salesforce_origin(" in result.code:
            deps += [f'"dagster-community-components>={REGISTRY_NEXT}"']          # salesforce_resource auth_mode: soap
        if any(x in result.code for x in ("rt.jdbc_query_executor(", "rt.jdbc_lookup(")):
            deps += [f'"dagster-community-components>={REGISTRY_NEXT}"']          # sql_url_resource no_parameters
        if "rt.js_processor" in result.code:
            deps += ['"quickjs"']
        if "rt.kafka_" in result.code:
            deps += ['"confluent-kafka"']
        if "rt.crypto_fields" in result.code or "encrypt_value" in "".join(result.files.values()):
            deps += ['"aws-encryption-sdk"']
        if any(x in result.code for x in ("rt.es_origin", "rt.es_target")):
            deps += ['"dagster-community-components>=0.10.206"', '"elasticsearch"']
        if "rt.mongo_origin" in result.code:
            deps += ['"dagster-community-components>=0.10.206"', '"pymongo"']
        if any(x in result.code for x in ("rt.sa_url", "rt.delta_url", "rt.snowflake_url")):
            deps += ['"dagster-community-components>=0.10.206"']          # the registry's SQLUrlResource gives every SQL stage its engine
        if "rt.snowflake_url" in result.code:
            deps += ['"snowflake-sqlalchemy"']
        if "rt.geolocation" in result.code:
            deps += ['"maxminddb"']
        if "rt.s3_origin(" in result.code:
            deps += [f'"dagster-community-components>={REGISTRY_NEXT}"', '"dagster-aws"', '"boto3"']          # the registry's aws_s3_resource (addressing_style)
    if any(x in yamls for x in ("DataframeToDatabricksComponent", "MongodbReaderComponent", "ElasticsearchReaderComponent", "DatabaseQueryComponent", "DataframeToSnowflakeComponent",
                                "MongodbWriterComponent", "ElasticsearchAssetComponent", "DataframeToS3Component", "operation:", "XmlParser")):
        deps += [f'"dagster-community-components>={REGISTRY_NEXT}"']          # templates PR #135 fields and behaviour (see REGISTRY_NEXT)
    if "AutomationConditionApplicatorComponent" in yamls:
        deps += [f'"dagster-community-components>={REGISTRY_RULES}"']
    if any(x in yamls for x in ("flatten_leaves:", "metadata_prefix:", "{run_id}.parquet")):
        deps += [f'"dagster-community-components>={REGISTRY_234}"']          # xml_parser flatten_leaves, cdc metadata_prefix, parquet {run_id} (templates #239, #256)
    if "HiveTableSyncComponent" in yamls:
        deps += [f'"dagster-community-components>={REGISTRY_CDC}"', '"pyhive[hive]"', '"fsspec"', '"requests"', '"pyarrow"']          # pyhive for HiveServer2, fsspec webhdfs
    if "HiveQueryAssetComponent" in yamls:
        deps += ['"impyla"']
    if any(x in yamls for x in ("CdcEventsToDataframeComponent", "MySQLCDCMonitorSensorComponent")):
        deps += [f'"dagster-community-components>={REGISTRY_CDC}"', '"mysql-replication"', '"pymysql"']          # the monitor's binlog client
    # one dagster-community-components requirement, at the highest version any route needs; no duplicates
    pins = [d for d in deps if d.startswith('"dagster-community-components')]
    deps = list(dict.fromkeys(d for d in deps if d not in pins))
    if pins:
        top = max(pins, key=lambda d: tuple(int(x) for x in d.split(">=")[1].strip('"').split(".")))
        deps.insert(2, top)
    root = out_dir / "src" / pkg
    (root / "defs").mkdir(parents=True, exist_ok=True)
    (out_dir / "pyproject.toml").write_text(textwrap.dedent(f'''\
        [project]
        name = "{pkg}"
        version = "0.1.0"
        requires-python = ">=3.10"
        dependencies = [{", ".join(deps)}]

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
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "defs" / "__init__.py").write_text("", encoding="utf-8")
    (root / "runtime.py").write_text(Path(_rt.__file__).read_text(encoding="utf-8-sig"), encoding="utf-8")
    (root / "jsrt.py").write_text((Path(_rt.__file__).parent / "jsrt.py").read_text(encoding="utf-8-sig"), encoding="utf-8")
    (root / "scripts").mkdir(exist_ok=True)
    smods = sorted(Path(rel).stem for rel in result.files if rel.startswith("scripts/"))
    (root / "scripts" / "__init__.py").write_text("".join(f"from . import {m}  # noqa: F401\n" for m in smods), encoding="utf-8")
    (root / "definitions.py").write_text(textwrap.dedent('''\
        from dagster import definitions
        from dagster_community_components import defs_with_automation_rules


        @definitions
        def defs():
            # loads defs/ and applies the AutomationConditionApplicatorComponent rules (downstream pipelines: eager after their upstream pipelines)
            return defs_with_automation_rules(__file__)
        ''' if "defs/streamsets_automation/defs.yaml" in result.files else '''\
        from pathlib import Path

        from dagster import definitions, load_from_defs_folder


        @definitions
        def defs():
            return load_from_defs_folder(path_within_project=Path(__file__).parent)
        '''), encoding="utf-8")
    (root / "overrides").mkdir(exist_ok=True)
    for rel, text in result.files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    mods = sorted(Path(rel).stem for rel in result.files if rel.startswith("overrides/"))
    (root / "overrides" / "__init__.py").write_text("".join(f"from . import {m}  # noqa: F401\n" for m in mods), encoding="utf-8")
    from .manifest import build_manifest
    if sinks:
        import json as _json
        (out_dir / "sink_components.json").write_text(_json.dumps(sinks + xmls), encoding="utf-8")
    readers = {m["origin_component"]: m["asset"] for m in pipes if m.get("origin_component")}
    if readers:
        import json as _json
        (out_dir / "origin_components.json").write_text(_json.dumps(readers), encoding="utf-8")
    (out_dir / "MIGRATION.md").write_text(render_report(build_manifest(result)), encoding="utf-8")
