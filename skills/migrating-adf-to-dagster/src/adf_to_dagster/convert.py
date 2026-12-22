"""Convert a Factory into a Dagster project (generated Python over runtime.py).

One asset per pipeline: the activity graph becomes generated functions run in dependency order, with ADF's condition semantics (a dependency
on Failed or Completed handles a failure, Skipped propagates). Every activity is translated, translated with a stated caveat, or a stub that
fails with `ADF-CAVEAT: <reason>`; nothing is dropped silently.
"""
from __future__ import annotations

import json
import re
import textwrap
from datetime import datetime, timedelta, timezone

import yaml
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from .expr import Untranslatable, is_dynamic, translate
from .tzmap import WINDOWS_TZ
from .families import MSSQL_SOURCES, SQL_LS, SQL_SINKS, SQL_SOURCES, source_query
from .model import Activity, Factory, Pipeline, Trigger, parse_activities
from .questions import pipeline_questions, render_questions
from .split import plan as plan_split

CONVERTED, REVIEW, UNMAPPED = "converted", "review", "unmapped"
REGISTRY_PIN = "dagster-community-components>=0.10.266"       # the release the converter's emitted fields and resource calls were run against (0.10.266: http_resource caches one session per instance, closed by the runtime after each call; 0.10.236: Batch reference_files os: auto; 0.10.235: SalesforceV2 client credentials, WebHook auth through http_resource, Batch reference files; 0.10.234: semantic model ids read at run time, Synapse Spark job overrides, webhook callback, Azure ML, Batch and Salesforce file components)

RUNTIME_SOURCE = (resources.files("adf_to_dagster") / "runtime.py").read_text(encoding="utf-8-sig")
DFLOW_SOURCE = (resources.files("adf_to_dagster") / "dflow.py").read_text(encoding="utf-8-sig")
TZMAP_SOURCE = (resources.files("adf_to_dagster") / "tzmap.py").read_text(encoding="utf-8-sig")   # runtime._zone imports it (convertTimeZone and friends)

_ADF_TYPES = {"int": "int_", "integer": "int_", "float": "float_", "double": "float_", "bool": "bool_", "boolean": "bool_"}
FILE_FAMILY = {"Binary": "Binary", "DelimitedText": "DelimitedText", "Json": "Json", "Parquet": "Parquet", "Avro": "Avro", "Orc": "Orc", "Xml": "Xml"}
DYNAMICS_SINKS = {"DynamicsSink", "DynamicsCrmSink", "CommonDataServiceForAppsSink"}
FS_LS = {"AzureBlobStorage": "abfs", "AzureBlobFS": "abfs", "AzureStorage": "abfs", "AmazonS3": "s3", "FileServer": "file"}
_FMT_DEFAULTS = {"columnDelimiter": ",", "rowDelimiter": None, "quoteChar": '"', "escapeChar": "\\", "firstRowAsHeader": False, "encodingName": "UTF-8",
                 "compressionCodec": None, "compressionLevel": None, "nullValue": ""}
STUB_HINT = {
    "ExecuteDataFlow": "a Mapping Data Flow is a visual Spark graph with no mechanical translation: rewrite it in SQL or Spark, or keep running it in ADF",
    "ExecuteWranglingDataflow": "a Power Query data flow has no mechanical translation",
    "ExecuteSSISPackage": "SsisWorkspaceComponent (registry) runs a package deployed to an SSISDB catalog; it needs the catalog reachable",
    "SynapseNotebook": "a Synapse notebook run has no component yet",
    "PBISemanticModelRefresh": "SemanticModelRefreshAssetComponent (registry) refreshes a semantic model; it needs a literal operation type and literal options, and a pipeline that can be split",
    "RefreshDataflow": "a Fabric dataflow refresh: the export's typeProperties are empty here, so the dataflow is not known (fabric_workspace can run Dataflow items)",
    "TridentNotebook": "a Fabric notebook needs its notebookId and workspace in the export",
    "SparkJob": "a Synapse Spark job definition run has no component yet",
    "KustoQueryLanguage": "a KQL command against a Fabric KQL database (Eventhouse) has no translation: dataframe_from_kusto (registry) runs a read query as its own asset, but not a management command inside a pipeline",
    "InvokeCopyJob": "a Fabric Copy job runs as its own item through FabricWorkspaceResource (job type CopyJob); it needs a copyJobId in the export",
    "Teams": "a Teams message needs a message body",
    "HDInsightSpark": "SparkLivyBatchAssetComponent (registry) submits it to an existing HDInsight cluster's Livy endpoint; it needs the cluster URI, the entry file's storage account and literal settings in the export, and a pipeline that can be split",
    "DatabricksNotebook": "needs an AzureDatabricks linked service with an existing cluster id or basic new-cluster settings in the export",
    "DatabricksSparkJar": "needs an AzureDatabricks linked service with an existing cluster id or basic new-cluster settings in the export",
    "DatabricksSparkPython": "needs an AzureDatabricks linked service with an existing cluster id or basic new-cluster settings in the export",
    "Copy": "Copy is translated for same-format file copies (blob, ADLS Gen2, S3, file server), REST to file, delimited text to SQL and SQL to delimited text; other pairs have no translation yet",
    "Delete": "a Delete is translated over blob, ADLS Gen2, S3 and file-server datasets",
    "GetMetadata": "GetMetadata is translated over blob, ADLS Gen2, S3 and file-server datasets for exists, itemName, itemType, size, lastModified and childItems",
    "Validation": "Validation is translated over blob, ADLS Gen2, S3 and file-server datasets",
}


def slug(name: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z]+", "_", name).strip("_").lower() or "x"
    return ("_" + s) if s[0].isdigit() else s


@dataclass
class Item:
    kind: str
    source: str
    artifact: str
    status: str
    notes: list[str] = field(default_factory=list)
    caveat: str = ""               # "" | "stub" | "degraded"
    expected: dict = field(default_factory=dict)


@dataclass
class Result:
    code: str
    items: list[Item]
    questions: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)       # relative path under defs/ -> content (component YAML)
    modules: dict = field(default_factory=dict)     # relative path under the package -> Python source: defs/<pipeline>/pipeline.py, defs/adf_project.py


def _dur_seconds(v, default: int = 0) -> int:
    """ADF timespan 'd.hh:mm:ss' or 'hh:mm:ss'."""
    m = re.fullmatch(r"(?:(\d+)\.)?(\d+):(\d+):(\d+)(?:\.(\d+))?", str(v or ""))
    if not m:
        return default
    d, h, mi, s = (int(x or 0) for x in m.groups()[:4])
    return d * 86400 + h * 3600 + mi * 60 + s


# activities that pass their policy timeout to the service they wait on (a Databricks or Fabric run), so the runner does not time them out itself;
# a policy timeout of 12 hours (ADF's default) or more is not enforced either: it would put every activity in a worker thread for a limit runs rarely reach
_OWN_TIMEOUT = {"DatabricksNotebook", "DatabricksSparkJar", "DatabricksSparkPython", "TridentNotebook", "ExecutePipeline"}


def _pyid(s: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s))


def _kv_ref(factory, ls_name: str, prop: str):
    """(resource key, secret name, resource expression) of the Key Vault linked service holding a linked service's property, or None."""
    ls = factory.linked_services.get(ls_name)
    ref = ls.props.get(prop) if ls is not None else None
    if not (isinstance(ref, dict) and ref.get("redacted") == "AzureKeyVaultSecret" and isinstance(ref.get("secretName"), str) and not is_dynamic(ref["secretName"])):
        return None
    store = factory.linked_services.get(ref.get("store") or "")
    if store is None or store.type != "AzureKeyVault":
        return None
    base_url = store.props.get("baseUrl")
    lit_url = base_url if isinstance(base_url, str) and base_url.startswith("https://") else ""
    env = "" if lit_url else "ADF_KEYVAULT_" + re.sub(r"[^A-Za-z0-9]", "_", store.name).upper() + "_URL"
    return "adf_" + slug(store.name), ref["secretName"], f"adf_key_vault({lit_url!r}, {env!r})"


def ls_env(name: str) -> str:
    return "ADF_CONN_" + re.sub(r"\W", "_", name).upper()


# ----------------------------------------------------------------------------------------------------------------------------------------------
# schedules
# ----------------------------------------------------------------------------------------------------------------------------------------------

def _signed_seconds(v) -> int | None:
    """An ADF timespan that may be negative ('-01:00:00', '-1.00:00:00'), in seconds; None when it is not one."""
    if v is None:
        return None
    m = re.fullmatch(r"(-)?(?:(\d+)\.)?(\d+):(\d+):(\d+)", str(v).strip())
    if not m:
        return None
    d, h, mi, sec = (int(x or 0) for x in m.groups()[1:])
    n = d * 86400 + h * 3600 + mi * 60 + sec
    return -n if m.group(1) else n


def window_period(props: dict) -> int | None:
    """A tumbling window's length in seconds (Minute and Hour frequencies; a month has no fixed length)."""
    unit = {"minute": 60, "hour": 3600}.get(str(props.get("frequency", "")).lower())
    return unit * int(props.get("interval") or 1) if unit else None


def window_settings(t, cron: str) -> tuple[str | None, int | None, list[tuple[str, int, int]], list[str]]:
    """A tumbling window trigger's delay, maxConcurrency and dependsOn: the schedule's cron when a delay shifts it, the concurrency limit, and each window
    dependency as (trigger, first window offset, last window offset) in windows of this trigger, with notes for what is not carried over."""
    props, notes = t.props, []
    period = window_period(props)
    sched = None
    delay = _signed_seconds(props.get("delay"))
    if delay:
        st = _start({"startTime": props.get("startTime")}) or datetime(2024, 1, 1, tzinfo=timezone.utc)
        shifted = window_cron({**props, "startTime": (st + timedelta(seconds=delay)).strftime("%Y-%m-%dT%H:%M:%SZ")})[0] \
            if delay > 0 and (period is None or delay < period) else None
        if shifted and shifted != cron:
            sched = shifted
            notes.append(f"delay {props['delay']}: the schedule runs each window {delay} seconds after it ends (cron {shifted})")
        else:
            notes.append(f"delay {props['delay']} is not applied: it is not shorter than the window, or not a whole number of minutes")
    mc = props.get("maxConcurrency")
    limit = mc if isinstance(mc, int) and not isinstance(mc, bool) and mc >= 1 else None
    deps = []
    for d in props.get("dependsOn") or []:
        if not isinstance(d, dict):
            continue
        typ = str(d.get("type", ""))
        ref = t.name if typ == "SelfDependencyTumblingWindowTriggerReference" else (d.get("referenceTrigger") or {}).get("referenceName")
        off = _signed_seconds(d.get("offset")) if d.get("offset") is not None else 0
        size = _signed_seconds(d.get("size")) if d.get("size") is not None else period
        what = "itself" if ref == t.name else f"trigger {ref}"
        if not ref or not period or off is None or not size or size < 0 or off % period or size % period or (ref == t.name and off >= 0):
            notes.append(f"the dependency on {what} (offset {d.get('offset')}, size {d.get('size')}) is not enforced: only offsets and sizes that are whole windows of "
                         "an hourly or by-the-minute trigger are translated")
            continue
        deps.append((ref, off // period, off // period + size // period - 1))
    return sched, limit, deps, notes


def _start(rec: dict):
    from datetime import datetime, timezone
    try:
        return datetime.fromisoformat(str(rec.get("startTime", "")).replace("Z", "+00:00"))
    except ValueError:
        return None


_DOW = {"sunday": 0, "monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4, "friday": 5, "saturday": 6}


def recurrence_to_cron(rec: dict) -> tuple[str | None, list[str]]:
    """A ScheduleTrigger recurrence as one cron expression, with notes about anything approximated. None when it cannot be expressed.

    Follows the examples in Microsoft's trigger reference (tests/data/adf-triggers.md): hours or minutes that are not listed come from the start time, except that
    minutes without hours mean every hour. Cron here is Dagster's: `L` is the last day of the month, `d#n` the nth weekday, `Ld` the last weekday."""
    notes: list[str] = []
    freq, n = str(rec.get("frequency", "")).lower(), int(rec.get("interval") or 1)
    if freq == "hour" and n == 24:
        freq, n = "day", 1
    sch, st = rec.get("schedule") or {}, _start(rec)
    mins = sch.get("minutes") or ([st.minute] if st else [0])
    if sch.get("hours"):
        h = ",".join(str(x) for x in sorted(sch["hours"]))
    elif sch.get("minutes") and freq in ("day", "week", "month"):
        h = "*"                                           # minutes without hours: every hour at those minutes
    else:
        h = str(st.hour if st else 0)
    m = ",".join(str(x) for x in sorted(mins))
    if freq == "minute":
        if 60 % n:
            return None, [f"every {n} minutes does not divide the hour"]
        return ("* * * * *" if n == 1 else f"*/{n} * * * *"), notes
    if freq == "hour":
        if 24 % n:
            return None, [f"every {n} hours does not divide the day"]
        notes.append("hour cadence is aligned to midnight, ADF aligns it to the start time" if n > 1 else "")
        return (f"{m} * * * *" if n == 1 else f"{m} */{n} * * *"), [x for x in notes if x]
    if freq == "day":
        if n > 1:
            notes.append(f"every {n} days becomes day-of-month */{n}, which restarts each month")
        return (f"{m} {h} * * *" if n == 1 else f"{m} {h} */{n} * *"), notes
    if freq == "week":
        if n > 1:
            return None, [f"every {n} weeks cannot be expressed as cron"]
        days = sch.get("weekDays") or ([(st.weekday() + 1) % 7] if st else [0])
        d = ",".join(str(_DOW.get(str(x).lower(), x)) for x in days)
        return f"{m} {h} * * {d}", notes
    if freq == "month":
        occ = sch.get("monthlyOccurrences")
        if occ:
            parts = []
            for o in occ:
                day, k = _DOW.get(str(o.get("day", "")).lower()), o.get("occurrence")
                if day is None or not isinstance(k, int):
                    return None, [f"monthly occurrence {o!r} is not understood"]
                if k >= 1:
                    parts.append(f"{day}#{k}")
                elif k == -1:
                    parts.append(f"L{day}")
                else:
                    return None, [f"occurrence {k} (counted from the end of the month, other than the last) cannot be expressed as cron"]
            if n > 1:
                notes.append(f"every {n} months becomes month */{n}, aligned to January")
            return (f"{m} {h} * * {','.join(parts)}" if n == 1 else f"{m} {h} * */{n} {','.join(parts)}"), notes
        days = sch.get("monthDays") or ([st.day] if st else [1])
        bad = [x for x in days if int(x) < -1 or int(x) == 0]
        if bad:
            return None, [f"monthDays {bad} (counted from the end of the month, other than the last day) cannot be expressed as cron"]
        d = ",".join("L" if int(x) == -1 else str(x) for x in sorted(days, key=lambda v: (int(v) < 0, int(v))))
        if n > 1:
            notes.append(f"every {n} months becomes month */{n}, aligned to January")
        return (f"{m} {h} {d} * *" if n == 1 else f"{m} {h} {d} */{n} *"), notes
    return None, [f"frequency {rec.get('frequency')!r} is not supported"]


def _freshness(crons: list[str]) -> str:
    """A freshness policy for a pipeline that runs on these crons: warn when one and a half of its longest gaps between runs have passed with no
    materialization, fail at two. Empty when there is no cron."""
    import time
    gaps = []
    for cron in crons:
        try:
            from dagster._utils.schedules import cron_string_iterator
            it = cron_string_iterator(time.time(), cron, "UTC")
            ticks = [next(it) for _ in range(60)]
        except Exception:                     # noqa: BLE001 - an unusual cron gets no policy rather than a failed conversion
            continue
        gaps.append(max((b - a).total_seconds() for a, b in zip(ticks, ticks[1:])))
    if not gaps:
        return ""
    g = int(min(gaps))
    return f"dg.FreshnessPolicy.time_window(fail_window=timedelta(seconds={2 * g}), warn_window=timedelta(seconds={g * 3 // 2}))"


def window_cron(props: dict) -> tuple[str | None, list[str]]:
    """The partition cadence of a tumbling window trigger. Windows are anchored to startTime (the first one is startTime to startTime + interval), so the cron is
    built from its minute and hour, not from midnight. ADF's frequencies here are Minute, Hour and Month; windows that drift against the calendar (every 5 hours,
    every 7 minutes) cannot be a cron schedule and are refused. startTime's seconds are dropped."""
    freq, n = str(props.get("frequency", "")).lower(), int(props.get("interval") or 1)
    st = _start({"startTime": props.get("startTime")}) or datetime(2024, 1, 1, tzinfo=timezone.utc)
    notes = ["the seconds of startTime are ignored (cron has minute resolution)"] if st.second or st.microsecond else []
    if freq == "hour" and n % 24 == 0:
        freq, n = "day", n // 24
    if freq == "minute":
        if n < 1 or 60 % n:
            return None, [f"a tumbling window of {n} minutes drifts against the hour and cannot be a cron schedule"]
        return ("* * * * *" if n == 1 else f"{st.minute % n}-59/{n} * * * *"), notes
    if freq == "hour":
        if 24 % n:
            return None, [f"a tumbling window of {n} hours drifts against the calendar day and cannot be a cron schedule"]
        hours = ",".join(str(h) for h in sorted({(st.hour % n) + k * n for k in range(24 // n)}))
        return (f"{st.minute} * * * *" if n == 1 else f"{st.minute} {hours} * * *"), notes
    if freq == "day":
        if n > 1:
            return None, [f"a tumbling window of {n} days drifts against the calendar month and cannot be a cron schedule"]
        return f"{st.minute} {st.hour} * * *", notes
    if freq == "month":
        if st.day > 28:
            return None, [f"a monthly window starting on day {st.day} has no such day in every month"]
        months = ",".join(str(m) for m in sorted({((st.month - 1) % n) + 1 + k * n for k in range(12 // n + 1) if ((st.month - 1) % n) + 1 + k * n <= 12}))
        return f"{st.minute} {st.hour} {st.day} {'*' if n == 1 else months} *", notes
    return None, [f"a tumbling window of {n} {props.get('frequency')} is not translated"]


# ----------------------------------------------------------------------------------------------------------------------------------------------
# pipeline code generation
# ----------------------------------------------------------------------------------------------------------------------------------------------

# Synapse writes a storage event trigger's values as @trigger().outputs.body.<x> (ADF: @triggerBody().<x>)
_TRIGGER_BODY = {"@triggerbody().filename": "{file_name}", "@triggerbody().folderpath": "{container}/{directory}",
                 "@trigger().outputs.body.filename": "{file_name}", "@trigger().outputs.body.folderpath": "{container}/{directory}"}


def blob_trigger_sensor(t: Trigger, ref: dict, params: dict, types: dict, ops_configs: dict) -> tuple[dict | None, list[str]]:
    """A BlobEventsTrigger as ADLSMonitorSensorComponent attributes (registry 0.10.227: run_config_template, ignore_empty_files, event_mode), or (None, why).
    @triggerBody().fileName and @triggerBody().folderPath become the {file_name} and {container}/{directory} placeholders of the run config; literal trigger
    parameters are passed as they are."""
    tp = t.props or {}
    if is_dynamic(tp):
        return None, ["the trigger's settings use expressions"]
    m = re.search(r"/storageAccounts/([^/]+)/?$", str(tp.get("scope") or ""))
    if not m:
        return None, ["the trigger names no storage account (scope), which the sensor needs"]
    begins, ends = str(tp.get("blobPathBeginsWith") or ""), str(tp.get("blobPathEndsWith") or "")
    bm = re.fullmatch(r"/([^/]+)/blobs/(.*)", begins)
    if not bm:
        return None, ["blobPathBeginsWith does not name a container (/<container>/blobs/...), and the sensor watches one container"]
    if "/" in ends:
        return None, [f"blobPathEndsWith {ends!r} matches a path, not a file-name ending; the sensor matches file names only"]
    events = {str(e).rsplit(".", 1)[-1] for e in (tp.get("events") or ["Microsoft.Storage.BlobCreated"])}
    if not events or not events <= {"BlobCreated", "BlobDeleted"}:
        return None, [f"events {sorted(events)} are not blob created / deleted events"]
    container, rest = bm.group(1), bm.group(2)
    notes = []
    if not rest or rest.endswith("/"):
        directory, name_prefix, recursive = rest.rstrip("/"), "", True
    else:
        directory, _, name_prefix = rest.rpartition("/")
        recursive = False
        notes.append(f"blobPathBeginsWith ends in a name prefix ({name_prefix!r}): files in {directory or 'the container root'} whose name starts with it are watched, "
                     "not subfolders whose name starts with it (ADF matches the whole blob path)")
    attrs: dict = {"sensor_name": "", "storage_account_name": m.group(1), "container_name": container, "directory_path": directory,
                   "file_pattern": "^" + re.escape(name_prefix) + ".*" + re.escape(ends) + "$", "recursive": recursive, "job_name": "",
                   "default_status": "stopped", "start_from": "now", "ignore_empty_files": tp.get("ignoreEmptyBlobs", True) is not False,
                   "event_mode": "both" if events == {"BlobCreated", "BlobDeleted"} else ("deleted" if events == {"BlobDeleted"} else "created")}
    pvals = {}
    for k, v in (ref.get("parameters") or {}).items():
        raw = v.get("value") if isinstance(v, dict) and "value" in v else v
        if k not in params:
            continue
        if isinstance(raw, str) and raw.strip().lower() in _TRIGGER_BODY:
            pvals[k] = _TRIGGER_BODY[raw.strip().lower()]
        elif not is_dynamic(raw):
            pvals[k] = _coerce(types.get(k), raw)
        else:
            notes.append(f"trigger parameter {k} ({raw!r}) is an expression other than @triggerBody().fileName / folderPath, so the run takes the pipeline default")
    if any(v == "{container}/{directory}" for v in pvals.values()):
        notes.append("folderPath is <container>/<folder>; for a file at the container root it reads '<container>/' (ADF: '<container>')")
    ops = {}
    for nm, mapping in ops_configs.items():
        cfg_ = {mapping[k]: v for k, v in pvals.items() if k in mapping}
        if cfg_:
            ops[nm] = {"config": cfg_}
    if ops:
        attrs["run_config_template"] = {"ops": ops}
    notes += ["runs as adls_monitor: a polling sensor (every 30s) listing the folder through the ADLS Gen2 (dfs) endpoint, where ADF reacts to Event Grid events; "
              "event_grid_sensor (an Event Grid subscription delivering to a Storage Queue or Service Bus) is the push alternative",
              "the sensor authenticates with DefaultAzureCredential (AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET, or a managed identity) and starts stopped",
              "start_from: now (0.10.228): the first tick records a baseline and launches nothing, so files already there are not re-run, as with an ADF storage event trigger"]
    return attrs, notes


_EVENT_FIELDS = {"subject": "{subject}", "eventtype": "{event_type}", "id": "{id}", "eventtime": "{event_time}", "topic": "{topic}", "dataversion": "{data_version}",
                 "data": "{data}"}


def _event_placeholder(raw) -> str | None:
    """@triggerBody().event.<field> (and .data.<path>) as an event_grid_sensor run-config placeholder, or None."""
    m = re.fullmatch(r"@(?:triggerbody\(\)|trigger\(\)\.outputs\.body)\.event\.([A-Za-z]+)((?:\.[A-Za-z0-9_\-]+)*)", str(raw).strip(), re.I)
    if not m:
        return None
    field_, path = m.group(1).lower(), m.group(2)
    if field_ == "data" and path:
        return "{data" + path + "}"
    return None if path else _EVENT_FIELDS.get(field_)


def custom_event_sensor(t: Trigger, ref: dict, params: dict, types: dict, ops_configs: dict) -> tuple[dict | None, list[str]]:
    """A CustomEventsTrigger as EventGridSensorComponent attributes, or (None, why). ADF subscribes to the custom Event Grid topic itself; the sensor reads an
    Event Grid subscription that delivers the topic's events to an Azure Storage Queue, filtered on the trigger's event types and subject. @triggerBody().event
    fields become the run config's {subject}, {event_type}, {id}, {event_time}, {topic} and {data.<path>} placeholders."""
    tp = t.props or {}
    if is_dynamic(tp):
        return None, ["the trigger's settings use expressions"]
    events = [str(e) for e in (tp.get("events") or []) if isinstance(e, str)]
    if not events:
        return None, ["the trigger names no event types"]
    topic = str(tp.get("scope") or "").rstrip("/").rsplit("/", 1)[-1] or t.name
    qname = re.sub(r"-+", "-", re.sub(r"[^a-z0-9-]", "-", ("adf-" + t.name).lower())).strip("-")[:63]
    env = "ADF_EVENTS_" + re.sub(r"\W", "_", t.name).upper() + "_CONNECTION"
    attrs: dict = {"sensor_name": "", "job_name": "", "source": "storage_queue", "queue_name": qname, "connection_string_env_var": env, "event_types": events}
    if tp.get("subjectBeginsWith"):
        attrs["subject_begins_with"] = str(tp["subjectBeginsWith"])
    if tp.get("subjectEndsWith"):
        attrs["subject_ends_with"] = str(tp["subjectEndsWith"])
    attrs.update({"default_status": "stopped", "minimum_interval_seconds": 30})
    notes = []
    pvals = {}
    for k, v in (ref.get("parameters") or {}).items():
        raw = v.get("value") if isinstance(v, dict) and "value" in v else v
        if k not in params:
            continue
        ph = _event_placeholder(raw) if isinstance(raw, str) else None
        if ph:
            pvals[k] = ph
        elif not is_dynamic(raw):
            pvals[k] = _coerce(types.get(k), raw)
        else:
            notes.append(f"trigger parameter {k} ({raw!r}) is an expression other than @triggerBody().event.<field>, so the run takes the pipeline default")
    ops = {}
    for nm, mapping in ops_configs.items():
        cfg_ = {mapping[k]: v for k, v in pvals.items() if k in mapping}
        if cfg_:
            ops[nm] = {"config": cfg_}
    if ops:
        attrs["run_config_template"] = {"ops": ops}
    notes += [f"runs as event_grid_sensor: create an Event Grid subscription on topic {topic} that delivers to the Storage Queue {qname}, and set {env} to that "
              "storage account's connection string (ADF subscribes to the topic itself)",
              "the sensor polls the queue every 30s, deletes the messages it reads, and starts stopped"]
    return attrs, notes


def coverage(total: int, components: int, stubs: int) -> dict:
    """Per-pipeline emission mix over its activities: registry-component assets, generated Python (runtime helpers, control flow) and loud stubs.
    `component_share` is components / total, so a pipeline of control flow and inline copies scores 0.0 even when it is fully translated: it measures how much
    of the pipeline runs as registry components, not how much was translated."""
    python = max(total - components - stubs, 0)
    return {"activities": total, "component": components, "python": python, "stub": stubs,
            "component_share": round(components / total, 3) if total else 0.0}


class _Stub(Exception):
    pass


class PipeGen:
    def __init__(self, f: Factory, p: Pipeline):
        self.f, self.p = f, p
        self.slug = slug(p.name)
        self.defs: list[str] = []
        self.notes: list[str] = []
        self.stubs: list[tuple[str, str, str]] = []      # (type, name, reason)
        self.total = 0
        self.used_ls: set[str] = set()
        self.web_auth: list[str] = []
        self.used_dbx: set[str] = set()
        self.used_flows: set[str] = set()
        self.flow_components: set[str] = set()
        self.uses_identity = False
        self.uses_fabric = False
        self.uses_synapse = False
        self.uses_http = False                 # web calls go through the registry HTTPResource
        self.uses_pandas = self.uses_parquet = self.uses_excel = False
        self.uses_mail = False
        self.used_fn: dict[str, str] = {}      # AzureFunction linked service -> its Key Vault secret name
        self.used_secrets: list[tuple[str, str, str]] = []   # (linked service, env var, property) of other secrets the generated code reads (a REST password)
        self.used_fs: dict[str, str] = {}      # linked service -> fsspec protocol
        self.hints: dict[str, str] = {}        # activity name -> why a component-backed activity stays a stub
        self.counter = 0

    # -- helpers ------------------------------------------------------------------------------------------------------------------------------
    def _n(self, kind: str, name: str) -> str:
        self.counter += 1
        return f"_{self.slug}_{kind}{self.counter}_{slug(name)}"

    def _web_env(self, a: Activity) -> str:
        """Environment-name prefix for one web activity's credentials (pipeline and activity, so two pipelines never share one by accident)."""
        return "ADF_WEB_" + re.sub(r"\W", "_", f"{self.p.name}_{a.name}").upper()

    def _stub(self, a: Activity, reason: str) -> list[str]:
        hint = STUB_HINT.get(a.type)
        self.stubs.append((a.type, a.name, reason + (f" ({hint})" if hint and hint not in reason else "")))
        msg = f"{a.type} activity '{a.name}': {reason}" + (f" ({hint})" if hint else "")
        return [f"adf_caveat({msg!r})"]

    def _tr(self, v, ds: str = "") -> str:
        return translate(v, ds)

    def _ls_value(self, ls, ds, dsvar: str, v):
        """Python source for a linked service property: a literal, or an expression over the linked service's own parameters (@linkedService().x), whose values
        the dataset passes (expressions over the dataset's parameters) or the linked service declares as defaults. None when it is neither."""
        if isinstance(v, str) and v and not is_dynamic(v) and not v.startswith("["):
            return repr(v)
        text = v.get("value") if isinstance(v, dict) and v.get("type") == "Expression" else v
        if not isinstance(text, str) or not text.startswith("@") or not re.search(r"linkedService\(\)", text, re.I):
            return None
        vals = {k: (d or {}).get("defaultValue") for k, d in (ls.parameters or {}).items() if (d or {}).get("defaultValue") is not None}
        vals.update(ds.ls_parameters or {})
        try:
            lsvar = "{" + ", ".join(f"{k!r}: {self._tr(val, dsvar)}" for k, val in vals.items()) + "}"
            return self._tr(re.sub(r"linkedService\(\)", "dataset()", text, flags=re.I), lsvar)
        except Untranslatable:
            return None

    def _conn(self, ls_name: str, a: Activity) -> str:
        if not ls_name:
            raise _Stub("the activity names no linked service")
        ls = self.f.linked_services.get(ls_name)
        m = re.fullmatch(r"\[parameters\('([^']+)'\)\]", ls_name)
        if ls is None and m:
            # a template's linked service is a deploy-time parameter; a SQL activity says what kind it is, so name the connection after the parameter
            self.used_ls.add(m.group(1))
            return ls_env(m.group(1))
        if ls is None:
            self.used_ls.add(ls_name)
            self.notes.append(f"linked service {ls_name!r} is not in the export; the activity is SQL, so the connection is read from {ls_env(ls_name)}")
            return ls_env(ls_name)
        if ls.type == "FabricConnection":
            # a Fabric connection lives outside git; the activity is SQL, so the connection is a SQLAlchemy URL like any other
            self.used_ls.add(ls_name)
            self.notes.append(f"{a.name}: Fabric connection {ls.props.get('connection')} is not in the export; the activity is SQL, so set {ls_env(ls_name)} to its SQLAlchemy URL")
            return ls_env(ls_name)
        if ls.type not in SQL_LS:
            raise _Stub(f"linked service {ls_name!r} is {ls.type}, only SQL linked services are connected")
        self.used_ls.add(ls_name)
        return ls_env(ls_name)

    def _scope(self, acts_json, label: str) -> str:
        """Generate a scope function for a list of child activities; returns its name."""
        acts = parse_activities(acts_json)
        return self._scope_acts(acts, label)

    def _order(self, acts: list[Activity]) -> list[Activity]:
        names = {a.name for a in acts}
        placed, out, rest = set(), [], list(acts)
        while rest:
            progressed = False
            for a in list(rest):
                if all(d in placed or d not in names for d, _ in a.depends_on):
                    out.append(a)
                    placed.add(a.name)
                    rest.remove(a)
                    progressed = True
            if not progressed:
                self.notes.append(f"activities {', '.join(a.name for a in rest)} depend on each other in a cycle; kept in file order")
                out += rest
                break
        return out

    def _scope_acts(self, acts: list[Activity], label: str) -> str:
        fname = self._n("scope", label)
        entries = []
        local = {a.name for a in acts}
        for a in self._order(acts):
            fn = self._activity(a)
            pol = {k: a.policy[k] for k in ("retry", "retryIntervalInSeconds") if isinstance(a.policy.get(k), int)}
            secs = _dur_seconds((a.policy or {}).get("timeout"), 0)
            if 0 < secs < 43200 and a.type not in _OWN_TIMEOUT:
                pol["timeout"] = secs                                         # policy timeout: the attempt fails after this many seconds
            if a.inactive:
                pol["inactive"] = a.inactive                                  # deactivated in ADF: not run, marked with this status
                self.notes.append(f"{a.name}: deactivated in ADF (state Inactive), so it is not run and is marked {a.inactive}, as ADF does")
            entries.append(f"        ({a.name!r}, {[(d, c) for d, c in a.depends_on if d in local]!r}, {fn}, {pol!r}),")
        body = "\n".join(entries) if entries else ""
        self.defs.append(f"def {fname}(ctx, item):\n    run_activities(ctx, item, [\n{body}\n    ])\n")
        return fname

    # -- activities ---------------------------------------------------------------------------------------------------------------------------
    def _activity(self, a: Activity) -> str:
        self.total += 1
        fname = self._n("act", a.name)
        try:
            lines = self._body(a)
        except Untranslatable as e:
            lines = self._stub(a, f"expression not translated: {e}")
        except _Stub as e:
            lines = self._stub(a, str(e))
        body = "\n".join("    " + ln for ln in lines)
        self.defs.append(f"def {fname}(ctx, item):\n{body}\n")
        return fname

    def _body(self, a: Activity) -> list[str]:
        t, tp = a.type, a.props
        if a.name in self.hints:
            raise _Stub(self.hints[a.name])
        if not isinstance(tp, dict):
            raise _Stub("its properties are a deploy-time value that could not be resolved")
        if t == "SetVariable":
            if tp.get("setSystemVariable"):
                if tp.get("variableName") != "pipelineReturnValue" or not isinstance(tp.get("value"), list):
                    raise _Stub(f"system variable {tp.get('variableName')!r} is not supported")
                parts = []
                for kv in tp["value"]:
                    v = (kv or {}).get("value")
                    if isinstance(v, dict) and "content" in v:
                        content = v["content"]
                        code = self._tr({"type": "Expression", "value": content} if v.get("type") == "Expression" else content)
                    else:
                        code = self._tr(v)
                    parts.append(f"{kv['key']!r}: {code}")
                return ["ctx.set_return({" + ", ".join(parts) + "})"]
            return [f"ctx.set_var({tp['variableName']!r}, {self._tr(tp.get('value'))})"]
        if t == "AppendVariable":
            return [f"ctx.append_var({tp['variableName']!r}, {self._tr(tp.get('value'))})"]
        if t == "Wait":
            return [f"return adf_wait(ctx, {self._tr(tp.get('waitTimeInSeconds', 0))})"]
        if t == "Fail":
            return [f"adf_fail({self._tr(tp.get('message', ''))}, {self._tr(tp.get('errorCode', ''))})"]
        need = {"Filter": ("items", "condition"), "IfCondition": ("expression",), "Switch": ("on",), "ForEach": ("items",), "Until": ("expression",),
                "ExecutePipeline": ("pipeline",), "Lookup": ("dataset",), "GetMetadata": ("dataset",), "Delete": ("dataset",), "ExecuteDataFlow": ("dataflow",)}.get(t, ())
        missing = [k for k in need if tp.get(k) in (None, "", {})]
        if missing:
            raise _Stub(f"the activity has no {' or '.join(missing)} (an unfinished activity: ADF would not publish it)")
        if t == "Filter":
            return [f"return adf_filter({self._tr(tp['items'])}, lambda item: {self._tr(tp['condition'])})"]
        if t == "IfCondition":
            cond = self._tr(tp["expression"])
            yes = self._scope(tp.get("ifTrueActivities") or [], a.name + "_true")
            no = self._scope(tp.get("ifFalseActivities") or [], a.name + "_false")
            return [f"result = bool({cond})", f"({yes} if result else {no})(ctx, item)", "return Out({'ifConditionResult': result})"]
        if t == "Switch":
            lines = [f"v = fx.string({self._tr(tp['on'])})"]
            for i, c in enumerate(tp.get("cases") or []):
                fn = self._scope(c.get("activities") or [], f"{a.name}_case{i}")
                lines += [f"{'if' if i == 0 else 'elif'} v == {str(c.get('value'))!r}:", f"    {fn}(ctx, item)"]
            dfn = self._scope(tp.get("defaultActivities") or [], a.name + "_default")
            lines += ["else:" if tp.get("cases") else "if True:", f"    {dfn}(ctx, item)", "return Out({'matched': v})"]
            return lines
        if t == "ForEach":
            fn = self._scope(tp.get("activities") or [], a.name + "_body")
            seq = bool(tp.get("isSequential", False))
            return [f"return adf_foreach(ctx, {self._tr(tp['items'])}, {fn}, {seq}, {tp.get('batchCount')!r})"]
        if t == "Until":
            fn = self._scope(tp.get("activities") or [], a.name + "_body")
            timeout = _dur_seconds(tp.get("timeout"), 7 * 86400)
            return [f"return adf_until(ctx, item, {fn}, lambda ctx, item: bool({self._tr(tp['expression'])}), {timeout})"]
        if t == "ExecutePipeline":
            ref = (tp.get("pipeline") or {}).get("referenceName", "")
            if ref not in self.f.pipelines:
                raise _Stub(f"pipeline {ref!r} is not in the export")
            params = self._tr(tp.get("parameters") or {})
            if tp.get("waitOnCompletion", True):                       # ADF's default is to wait
                return [f"child = run_{slug(ref)}({params}, log=ctx.log, parent=(ctx.pipeline, ctx.run_id))",
                        "return Out({'pipelineRunId': child.run_id, 'pipelineName': " + repr(ref) + ", 'pipelineReturnValue': child.return_value})"]
            self.notes.append(f"{a.name}: ADF starts '{ref}' without waiting; this runs it to completion first and ignores its failure (waitOnCompletion is false)")
            return ["try:", f"    child = run_{slug(ref)}({params}, log=ctx.log, parent=(ctx.pipeline, ctx.run_id))", "    rid = child.run_id", "except Exception as e:",
                    "    ctx.log(f'child pipeline failed (not waited for in ADF): {e}')", "    rid = ''",
                    "return Out({'pipelineRunId': rid, 'pipelineName': " + repr(ref) + "})"]
        if t == "WebActivity":
            auth = ""
            if tp.get("authentication"):
                at = (tp["authentication"] or {}).get("type", "?")
                if at == "MSI" and (tp["authentication"] or {}).get("resource"):
                    auth = f", auth={{'type': 'MSI', 'resource': {self._tr(tp['authentication']['resource'])}}}"
                    self.uses_identity = True
                    self.notes.append(f"{a.name}: managed-identity authentication is the registry HTTPResource's azure_managed_identity auth: azure-identity's DefaultAzureCredential (the managed identity on Azure, else AZURE_CLIENT_ID, AZURE_TENANT_ID and AZURE_CLIENT_SECRET, else the Azure CLI login)")
                elif at == "ClientCertificate":
                    base = self._web_env(a)
                    auth = f", auth={{'type': 'ClientCertificate', 'pfx_env': {base + '_PFX'!r}, 'password_env': {base + '_PFX_PASSWORD'!r}}}"
                    self.notes.append(f"{a.name}: client certificate authentication is the registry HTTPResource's mutual TLS: set {base}_PFX to the .pfx path or its base64 "
                                      f"PKCS#12 content and {base}_PFX_PASSWORD to its password (never copied from ADF)")
                elif at == "Basic":
                    base = self._web_env(a)
                    auth = f", auth={{'type': 'Basic', 'user_env': {base + '_USERNAME'!r}, 'password_env': {base + '_PASSWORD'!r}}}"
                    self.notes.append(f"{a.name}: basic authentication goes through the registry HTTPResource; the user name and password are read from {base}_USERNAME and {base}_PASSWORD (never copied from ADF)")
                elif at == "ServicePrincipal":
                    au = tp["authentication"] or {}
                    if au.get("credential"):
                        self.web_auth.append(a.name)
                        raise _Stub("service principal authentication through a credential reference is not carried over (the credential's secret is not in the export)")
                    # the editor writes userTenant / username / password (or pfx); tenant / servicePrincipalId is accepted too
                    tenant, cid = au.get("userTenant") or au.get("tenant"), au.get("username") or au.get("servicePrincipalId")
                    if not tenant or not au.get("resource"):
                        raise _Stub("service principal authentication names no tenant or no resource")
                    base = self._web_env(a)
                    who = f"'client_id': {self._tr(cid)}" if cid else f"'client_id_env': {base + '_CLIENT_ID'!r}"
                    if au.get("pfx") or au.get("servicePrincipalEmbeddedCert") or str(au.get("servicePrincipalCredentialType", "")).lower() == "serviceprincipalcert":
                        auth = (f", auth={{'type': 'ServicePrincipalCert', 'tenant': {self._tr(tenant)}, 'resource': {self._tr(au['resource'])}, {who}, "
                                f"'cert_env': {base + '_PFX'!r}, 'password_env': {base + '_PFX_PASSWORD'!r}}}")
                        self.uses_identity = True
                        self.notes.append(f"{a.name}: service principal certificate authentication takes an Entra ID token with azure-identity's CertificateCredential and sends it "
                                          f"as the bearer header; set {base}_PFX to the .pfx path or its base64 PKCS#12 content and {base}_PFX_PASSWORD to its password "
                                          f"(never copied from ADF)" + ("" if cid else f", and {base}_CLIENT_ID to the application id"))
                    else:
                        auth = (f", auth={{'type': 'ServicePrincipal', 'tenant': {self._tr(tenant)}, 'resource': {self._tr(au['resource'])}, {who}, "
                                f"'secret_env': {base + '_CLIENT_SECRET'!r}}}")
                        self.notes.append(f"{a.name}: service principal authentication is OAuth2 client credentials against the tenant's Entra ID token endpoint "
                                          f"(scope <resource>/.default); the secret is read from {base}_CLIENT_SECRET" + ("" if cid else f" and the client id from {base}_CLIENT_ID"))
                elif at == "UserAssignedManagedIdentity" and (tp["authentication"] or {}).get("resource"):
                    base = self._web_env(a)
                    auth = f", auth={{'type': 'MSI', 'resource': {self._tr(tp['authentication']['resource'])}, 'client_id_env': {base + '_MI_CLIENT_ID'!r}}}"
                    self.uses_identity = True
                    self.notes.append(f"{a.name}: user-assigned managed identity is the registry HTTPResource's azure_managed_identity auth with the identity's client id from "
                                      f"{base}_MI_CLIENT_ID (the export names the identity's credential, not its client id)")
                else:
                    self.web_auth.append(a.name)
                    raise _Stub(f"authentication type {at} is not carried over (credentials are never copied)")
            if not isinstance(tp.get("url"), (str, dict)):
                raise _Stub("no url")
            extra = ""
            if tp.get("httpRequestTimeout"):
                secs = _dur_seconds(tp["httpRequestTimeout"], 0)
                if secs:
                    extra += f", timeout_s={min(secs, 600)}"
            if tp.get("turnOffAsync"):
                extra += ", async_off=True"
            self.uses_http = True
            return [f"return adf_web(ctx, {a.name!r}, {self._tr(tp['url'])}, {str(tp.get('method', 'GET'))!r}, "
                    f"{self._tr(tp.get('headers') or {})}, {self._tr(tp.get('body')) if tp.get('body') is not None else 'None'}{auth}{extra})"]
        if t in ("TridentNotebook", "RefreshDataflow", "FabricSparkJobDefinition", "InvokePipeline", "InvokeCopyJob"):
            return self._fabric_item(a, tp)
        if t == "SynapseNotebook":
            return self._synapse_notebook(a, tp)
        if t == "Teams":
            inp = tp.get("inputs") if isinstance(tp.get("inputs"), dict) else {}
            b = inp.get("body") if isinstance(inp.get("body"), dict) else {}
            msg = b.get("messageBody", b.get("content"))
            if msg is None:
                raise _Stub("the Teams activity carries no message body")
            rcp = b.get("recipient") if isinstance(b.get("recipient"), dict) else {}
            where = ", ".join(f"{k} {v}" for k, v in rcp.items() if isinstance(v, str)) or "a chat"
            env = "ADF_TEAMS_WEBHOOK_" + re.sub(r"\W", "_", a.name).upper()
            self.uses_http = True
            self.notes.append(f"{a.name}: Fabric posts this message as the connection's user to {where}; here it is posted to the Teams incoming webhook "
                              f"(or Workflows webhook) URL in {env} with the registry's post_teams_message (msteams_resource) as a MessageCard whose title is the subject, so it "
                              f"appears as the webhook's sender, and an @mention or adaptive card is sent as text")
            return [f"return adf_teams(ctx, {a.name!r}, {env!r}, {self._tr(msg)}, {self._tr(b['subject']) if b.get('subject') else repr('')})"]
        if t == "Office365Outlook":
            inp = tp.get("inputs") if isinstance(tp.get("inputs"), dict) else {}
            if str(inp.get("path", "")) != "/v2/Mail" or not isinstance(inp.get("body"), dict):
                raise _Stub(f"only a send-mail call (path /v2/Mail) is translated, not {inp.get('path')!r}")
            b = inp["body"]
            if not b.get("To"):
                raise _Stub("the mail has no recipient")
            self.uses_mail = True
            self.notes.append(f"{a.name}: the mail goes through the SMTP server named by SMTP_HOST (ADF used an Office 365 connection, which is not copied)")
            return [f"return adf_mail(ctx, {a.name!r}, {self._tr(b['To'])}, {self._tr(b.get('Subject', ''))}, {self._tr(b.get('Body', ''))}, "
                    f"{self._tr(b['From']) if b.get('From') else repr('')}, {self._tr(b['Cc']) if b.get('Cc') else repr('')}, {self._tr(b['Bcc']) if b.get('Bcc') else repr('')})"]
        if t == "AzureFunctionActivity":
            ls = self.f.linked_services.get(a.linked_service)
            if ls is None or ls.type != "AzureFunction":
                raise _Stub(f"linked service {a.linked_service!r} is not an AzureFunction linked service in the export")
            url = ls.props.get("functionAppUrl")
            urlenv = ""
            if not isinstance(url, str):
                raise _Stub("the linked service names no function app url")
            if not url or url.startswith("["):
                urlenv = "ADF_FUNCTIONAPP_" + re.sub(r"\W", "_", ls.name).upper()      # the template left it to deploy time
                url = ""
            if not tp.get("functionName"):
                raise _Stub("the activity names no function")
            if str(tp.get("method", "POST")).upper() not in ("GET", "POST", "PUT"):
                raise _Stub(f"method {tp.get('method')!r}: the Azure Function activity supports GET, POST and PUT")
            if str(tp.get("method", "POST")).upper() in ("POST", "PUT") and tp.get("body") is None:
                self.notes.append(f"{a.name}: the activity page requires a body for POST and PUT; none is set, so none is sent")
            keyenv = "ADF_FUNCTIONKEY_" + re.sub(r"\W", "_", ls.name).upper()
            kv = ls.props.get("functionKey")
            self.used_fn[ls.name] = (kv or {}).get("secretName", "") if isinstance(kv, dict) else ""
            self.uses_http = True
            return [f"return adf_function(ctx, {a.name!r}, {url!r}, {self._tr(tp['functionName'])}, {str(tp.get('method', 'POST'))!r}, "
                    f"{self._tr(tp.get('headers') or {})}, {self._tr(tp.get('body')) if tp.get('body') is not None else 'None'}, {keyenv!r}, {urlenv!r})"]
        if t == "Lookup":
            return self._lookup(a, tp)
        if t in ("Delete", "GetMetadata", "Validation"):
            return self._storage(a, tp)
        if t == "Script":
            env = self._conn(a.linked_service, a)
            blocks = []
            for sc in tp.get("scripts") or []:
                params = {}
                for prm in sc.get("parameters") or []:
                    if str(prm.get("direction", "Input")).lower() != "input":
                        raise _Stub(f"script parameter {prm.get('name')!r} has direction {prm.get('direction')}: output parameters are not supported")
                    nm = str(prm.get("name", "")).lstrip("@")
                    if not _pyid(nm):
                        raise _Stub(f"script parameter name {prm.get('name')!r} is not a plain identifier")
                    pv = prm.get("value")
                    params[nm] = self._tr({"type": "Expression", "value": pv["value"]} if isinstance(pv, dict) and pv.get("type") == "Expression" else pv)
                blocks.append("{'type': " + repr(str(sc.get("type", "Query"))) + ", 'text': " + self._tr(sc["text"]) + ", 'params': {" + ", ".join(f"{k!r}: {v}" for k, v in params.items()) + "}}")
            if tp.get("scriptBlockExecutionTimeout"):
                self.notes.append(f"{a.name}: scriptBlockExecutionTimeout is not enforced")
            if tp.get("logSettings"):
                self.notes.append(f"{a.name}: script logging (logSettings) is not reproduced")
            self.notes.append(f"{a.name}: only the first result set of each script block is read")
            return [f"return adf_script(ctx, {a.name!r}, {env!r}, [{', '.join(blocks)}])"]
        if t == "SqlServerStoredProcedure":
            env = self._conn(a.linked_service, a)
            name = tp.get("storedProcedureName")
            if not isinstance(name, str) or not re.fullmatch(r"[\w.\[\]]+", name):
                raise _Stub("the stored procedure name is not a plain literal")
            ps = tp.get("storedProcedureParameters") or {}
            if not all(_pyid(k) for k in ps):
                raise _Stub("a stored procedure parameter name is not a plain identifier")
            call = f"EXEC {name} " + ", ".join(f"@{k} = :{k}" for k in ps)
            vals = "{" + ", ".join(f"{k!r}: {self._tr((v or {}).get('value'))}" for k, v in ps.items()) + "}"
            return [f"return adf_sql(ctx, {a.name!r}, {env!r}, {call.strip()!r}, {vals}, 'none')"]
        if t in ("DatabricksNotebook", "DatabricksSparkJar", "DatabricksSparkPython"):
            return self._databricks(a, tp)
        if t == "ExecuteDataFlow":
            return self._dataflow(a, tp)
        if t == "Copy":
            try:
                return self._copy(a, tp)
            except _Stub as e:
                pair = f"{(tp.get('source') or {}).get('type', '?') if isinstance(tp.get('source'), dict) else '?'} -> {(tp.get('sink') or {}).get('type', '?') if isinstance(tp.get('sink'), dict) else '?'}"
                raise _Stub(str(e) if str(e).startswith(pair) else f"{pair}: {e}")
        # everything else
        raise _Stub(self._stub_reason(a))


    # -- Mapping Data Flow ----------------------------------------------------------------------------------------------------------------
    def _flow_side(self, a: Activity, entry: dict, node, kind: str, idx: int, lines: list[str]) -> str:
        """Python source for the spec of one source or sink of a data flow: a SQL table or query, or a delimited text, Parquet or JSON file."""
        from . import dflow
        ref = (entry or {}).get("dataset")
        if not ref:
            return self._flow_inline(a, entry or {}, node, kind)
        dsvar = f"ds_{idx}"
        ds = self._ds(ref, dsvar, lines)
        ls = self.f.linked_services.get(ds.linked_service)
        sqlish = (ls is not None and ls.type in SQL_LS) or (ls is None and ds.type.endswith("Table"))
        if sqlish:
            env = self._conn(ds.linked_service, a)
            if kind == "source":
                fmt = dflow.dfs_string(node.opts.get("format", "'table'")) or "table"
                if fmt == "query":
                    q = dflow.dfs_string(node.opts.get("query", ""))
                    if q is None:
                        raise _Stub(f"source {node.name}: the query is not a plain literal")
                    code = repr(q)
                elif fmt == "table":
                    tb = self._tbl(ds, dsvar)
                    if not tb:
                        raise _Stub(f"source {node.name}: the dataset names no table")
                    code = f"fx.concat('SELECT * FROM ', {tb})"
                else:
                    raise _Stub(f"source {node.name}: SQL source format {fmt!r} is not translated (table and query are)")
                iso = dflow.dfs_string(node.opts.get("isolationLevel", "''")) or ""
                return "{'kind': 'sql', 'env': " + repr(env) + ", 'query': " + code + (f", 'isolation': {iso.replace('_', '').lower()!r}" if iso else "") + "}"
            tb = self._tbl(ds, dsvar)
            if not tb:
                raise _Stub(f"sink {node.name}: the dataset names no table")
            return self._flow_sql_sink(env, tb, node)
        if ds.type not in ("DelimitedText", "Parquet", "Json"):
            raise _Stub(f"{kind} {node.name}: dataset type {ds.type} is not translated (SQL tables, delimited text, Parquet and JSON are)")
        if ds.type == "DelimitedText" and not ds.props.get("firstRowAsHeader") and kind == "source":
            raise _Stub(f"source {node.name}: delimited text without a header row is not translated")
        url, env, fname = self._location(ds, dsvar)
        self.uses_pandas = True
        self.uses_parquet = self.uses_parquet or ds.type == "Parquet"
        if kind == "source":
            return "{'kind': 'file', 'url': " + url + f", 'env': {env!r}, 'fmt': {ds.type!r}, 'opts': {self._opts(ds)}, 'file': {self._tr(fname) if fname else repr('')}" + "}"
        names = dflow.string_list(node.opts.get("partitionFileNames", "[]")) or []
        if len(names) != 1 and not fname:
            self.notes.append(f"{a.name}: sink {node.name} names no output file; it writes one Spark-style part file (part-00000-<guid>-c000.<ext>) into the folder")
        return ("{'kind': 'file', 'url': " + url + f", 'env': {env!r}, 'fmt': {ds.type!r}, 'opts': {self._opts(ds)}, 'file': "
                + (repr(names[0]) if len(names) == 1 else (self._tr(fname) if fname else "''")) + f", 'truncate': {str(node.opts.get('truncate', 'false')).lower() == 'true'}" + "}")

    def _flow_sql_sink(self, env: str, table_code: str, node, pre: list | None = None) -> str:
        """Spec of a SQL sink: truncate, the row policies it allows (alterRow marks each row; default is insert) and the key columns for updates, deletes and upserts."""
        from . import dflow
        flag = lambda k, d="false": str(node.opts.get(k, d)).strip().lower() == "true"
        keys = dflow.string_list(node.opts.get("keys", "[]")) or []
        allow = {"insert": flag("insertable", "true"), "update": flag("updateable"), "delete": flag("deletable"), "upsert": flag("upsertable")}
        if any(allow[k] for k in ("update", "delete", "upsert")) and not keys:
            raise _Stub(f"sink {node.name}: updates, deletes and upserts need literal key columns")
        return ("{'kind': 'sql', 'env': " + repr(env) + ", 'table': " + table_code + f", 'truncate': {flag('truncate')}, 'pre_sql': {(pre or [])!r}, 'allow': {allow!r}, 'keys': {keys!r}" + "}")

    def _flow_inline(self, a: Activity, entry: dict, node, kind: str) -> str:
        """An inline dataset: the format, store and location are written in the script itself and the activity's entry names only the linked service."""
        from . import dflow
        lsref = (entry.get("linkedService") or {}).get("referenceName")
        if not lsref:
            raise _Stub(f"{kind} {node.name}: a flowlet or an entry with no dataset and no linked service is not translated")
        fmt = dflow.dfs_string(node.opts.get("format", "''")) or ""
        store = dflow.dfs_string(node.opts.get("store", "''")) or ""
        true = lambda key, default="false": str(node.opts.get(key, default)).strip().lower() == "true"
        if store == "sqlserver":
            env = self._conn(lsref, a)
            tbl = dflow.dfs_string(node.opts.get("tableName", "''")) or ""
            sch = dflow.dfs_string(node.opts.get("schemaName", "''")) or ""
            table = f"{sch}.{tbl}" if sch and tbl and "." not in tbl else tbl
            if kind == "source":
                if fmt == "query":
                    q = dflow.dfs_string(node.opts.get("query", ""))
                    if q is None:
                        raise _Stub(f"source {node.name}: the query is not a plain literal")
                    code = repr(q)
                elif fmt == "table" and table:
                    code = repr(f"SELECT * FROM {table}")
                elif fmt == "procedure":
                    pn = dflow.dfs_string(node.opts.get("procedureName", "''")) or ""
                    if "inputs" in node.opts or not re.fullmatch(r"[\w.\[\]]+", pn):
                        raise _Stub(f"source {node.name}: a stored procedure with input parameters (or an odd name) is not translated")
                    code = repr(f"EXEC {sch + '.' if sch else ''}{pn}")
                else:
                    raise _Stub(f"source {node.name}: SQL source format {fmt!r} is not translated (table, query and procedure without inputs are)")
                iso = (dflow.dfs_string(node.opts.get("isolationLevel", "''")) or "").replace("_", "").lower()
                return "{'kind': 'sql', 'env': " + repr(env) + ", 'query': " + code + (f", 'isolation': {iso!r}" if iso else "") + "}"
            if fmt != "table" or not table:
                raise _Stub(f"sink {node.name}: SQL sink format {fmt!r} is not translated (a table is)")
            pre = dflow.string_list(node.opts.get("preSQLs", "[]"))
            if pre is None:
                raise _Stub(f"sink {node.name}: preSQLs is not a list of plain strings")
            return self._flow_sql_sink(env, repr(table), node, pre)
        if store:
            raise _Stub(f"{kind} {node.name}: the inline store {store!r} is not translated (sqlserver is)")
        fmt_ds = {"delimited": "DelimitedText", "parquet": "Parquet", "json": "Json", "excel": "Excel"}.get(fmt)
        if fmt_ds == "Excel" and kind == "sink":
            raise _Stub(f"sink {node.name}: an Excel sink is not translated")
        if fmt_ds is None:
            raise _Stub(f"{kind} {node.name}: inline format {fmt!r} is not translated (sqlserver, delimited, parquet and json are)")
        ls = self.f.linked_services.get(lsref)
        proto = FS_LS.get(ls.type) if ls is not None else None
        if proto is None:
            raise _Stub(f"{kind} {node.name}: linked service {lsref!r} is {ls.type if ls else 'not in the export'}; file stores reached are blob, ADLS Gen2, S3 and file server")
        container = dflow.dfs_string(node.opts.get("container", "''")) or dflow.dfs_string(node.opts.get("fileSystem", "''")) or dflow.dfs_string(node.opts.get("bucketName", "''")) or ""
        folder = dflow.dfs_string(node.opts.get("folderPath", "''")) or ""
        fname = dflow.dfs_string(node.opts.get("fileName", "''")) or ""
        if proto == "file":
            url, env = folder, ""
        else:
            url, env = f"{proto}://{container}/{folder}", "ADF_FS_" + re.sub(r"\W", "_", lsref).upper()
            self.used_fs[lsref] = proto
        self.uses_pandas = True
        self.uses_parquet = self.uses_parquet or fmt_ds == "Parquet"
        o: dict = {}
        if fmt_ds == "DelimitedText":
            o = {"delimiter": dflow.dfs_string(node.opts.get("columnDelimiter", "','")) or ",", "quote": dflow.dfs_string(node.opts.get("quoteChar", "'\"'")) or "",
                 "header": true("firstRowAsHeader") if kind == "source" else true("columnNamesAsHeader"), "encoding": "utf-8", "null_value": dflow.dfs_string(node.opts.get("nullValue", "''")) or "",
                 "row_delimiter": "\n"}
            if kind == "source" and not o["header"] and not dflow.source_schema(node):
                raise _Stub(f"source {node.name}: delimited text without a header row needs the projection (output(...)) to name its columns")
            if kind == "source" and not o["header"]:
                self.notes.append(f"{a.name}: source {node.name} has no header row; its columns are named by position from the script's projection")
            if len(o["delimiter"]) != 1:
                raise _Stub(f"{kind} {node.name}: a multi-character column delimiter is not translated")
        if fmt_ds == "Excel":
            sheet = dflow.dfs_string(node.opts.get("sheetName", "''")) or None
            o = {"sheet": sheet, "header": true("firstRowAsHeader"), "null_value": ""}
            if dflow.dfs_string(node.opts.get("range", "''")):
                raise _Stub(f"source {node.name}: an Excel range is not translated")
            self.uses_excel = True
        if fmt_ds == "Json" and kind == "sink":
            o["array"] = dflow.dfs_string(node.opts.get("documentForm", "'documentPerLine'")) == "arrayOfDocuments"
        if kind == "source":
            return "{'kind': 'file', 'url': " + repr(url) + f", 'env': {env!r}, 'fmt': {fmt_ds!r}, 'opts': {o!r}, 'file': {fname!r}" + "}"
        names = dflow.string_list(node.opts.get("partitionFileNames", "[]")) or []
        if len(names) != 1 and not fname:
            self.notes.append(f"{a.name}: sink {node.name} names no output file; it writes one Spark-style part file (part-00000-<guid>-c000.<ext>) into the folder")
        return ("{'kind': 'file', 'url': " + repr(url) + f", 'env': {env!r}, 'fmt': {fmt_ds!r}, 'opts': {o!r}, 'file': {(names[0] if len(names) == 1 else fname)!r}, 'truncate': {true('truncate')}" + "}")

    def _flow_sink_is_sql(self, d: dict, node) -> bool:
        from . import dflow
        entry = next((x for x in d.get("sinks") or [] if x.get("name") == node.name), {})
        ref = (entry.get("dataset") or {}).get("referenceName")
        if not ref:
            return dflow.dfs_string(node.opts.get("store", "''")) == "sqlserver"
        ds = self.f.datasets.get(ref)
        ls = self.f.linked_services.get(ds.linked_service) if ds else None
        return ds is not None and ((ls is not None and ls.type in SQL_LS) or ds.type.endswith("Table"))

    def _dataflow(self, a: Activity, tp: dict) -> list[str]:
        from . import dflow
        ref = tp.get("dataflow") or {}
        fname = ref.get("referenceName")
        d = self.f.data_flow_defs.get(fname)
        if d is None:
            raise _Stub(f"data flow {fname!r} is not in the export")
        script = d.get("script") or "\n".join(d.get("scriptLines") or [])
        if not script.strip():
            raise _Stub(f"data flow {fname!r} has no script")
        try:
            declared, nodes = dflow.parse_script(script)
            why = dflow.check_flow(nodes)
        except dflow.Unsupported as e:
            why = [str(e)]
        if why:
            more = f" (and {len(why) - 3} more)" if len(why) > 3 else ""
            raise _Stub(f"data flow {fname!r} is not translated: " + "; ".join(sorted(dict.fromkeys(why))[:3]) + more)
        if any(n.kind == "alterrow" for n in nodes):
            for n in nodes:
                if n.kind == "sink" and not self._flow_sink_is_sql(d, n):
                    raise _Stub(f"sink {n.name}: a flow with alterRow row policies needs SQL sinks (the policies insert, update, delete and upsert rows in a database)")
        lines: list[str] = []
        by_name = {s.get("name"): s for s in d.get("sources") or []}
        by_sink = {s.get("name"): s for s in d.get("sinks") or []}
        sources, sinks = [], []
        for i, n in enumerate(x for x in nodes if x.kind in ("source", "sink")):
            if n.kind == "source":
                sources.append(f"{n.name!r}: " + self._flow_side(a, by_name.get(n.name), n, "source", i, lines))
            else:
                sinks.append(f"{n.name!r}: " + self._flow_side(a, by_sink.get(n.name), n, "sink", i, lines))
        params = []
        for k, v in (ref.get("parameters") or {}).items():
            val = v.get("value") if isinstance(v, dict) and "value" in v else v
            if isinstance(val, str) and val.startswith("@"):
                params.append(f"{k!r}: {self._tr({'type': 'Expression', 'value': val})}")
            elif isinstance(val, str):
                try:
                    dflow.compile_expr(val)
                except dflow.Unsupported as e:
                    raise _Stub(f"data flow parameter {k!r}: {e}")
                params.append(f"{k!r}: df_param({val!r})")
            else:
                params.append(f"{k!r}: {val!r}")
        ignored = [k for k in ("compute", "staging", "runConcurrently", "traceLevel", "continueOnError", "integrationRuntime") if tp.get(k)]
        if ignored:
            self.notes.append(f"{a.name}: data flow setting(s) not applied: {', '.join(ignored)} (the flow runs in this process, row by row)")
        self.notes.append(f"{a.name}: data flow {fname!r} runs in this Python process over lists of rows, not on Spark: it is exact but not fast, and it reads and writes whole tables and files in memory. "
                          "Each derived column sees the incoming row, not the columns derived earlier in the same transformation. Output files are named by partitionFileNames.")
        self.used_flows.add(fname)
        return lines + [f"return adf_dataflow(ctx, {a.name!r}, {fname!r}, {script!r}, {{{', '.join(sources)}}}, {{{', '.join(sinks)}}}, {{{', '.join(params)}}})"]

    # -- Copy -----------------------------------------------------------------------------------------------------------------------------
    def _tbl(self, ds, dsvar: str):
        """Python source for a SQL dataset's table (tableName, or schema and table: each may be an expression), or None."""
        t = ds.props.get("tableName")
        if t:
            return self._tr(t, dsvar)
        sch, tab = ds.props.get("schema"), ds.props.get("table")
        if tab:
            return f"fx.concat({self._tr(sch, dsvar)}, '.', {self._tr(tab, dsvar)})" if sch else self._tr(tab, dsvar)
        return None

    def _ds(self, ref: dict, dsvar: str, lines: list[str]):
        ds = self.f.datasets.get((ref or {}).get("referenceName", ""))
        if ds is None:
            raise _Stub(f"dataset {(ref or {}).get('referenceName')!r} is not in the export")
        if (ref or {}).get("parameters"):
            lines.append(f"{dsvar} = " + self._tr(ref["parameters"]))
        elif ds.parameters:
            lines.append(f"{dsvar} = {{}}")
        return ds

    def _location(self, ds, dsvar: str, root_only: bool = False, side: dict | None = None, act: Activity | None = None):
        """(url code, env var, file name code or None) for a file dataset's location. An HTTP location (HttpServerLocation) is a Copy source only: `side` is
        the Copy's source, whose HttpReadSettings shape the request, and the url code downloads the file into a local folder (see _http_location)."""
        loc = ds.props.get("location")
        if not isinstance(loc, dict):
            raise _Stub(f"dataset {ds.name!r} has no file location")
        if loc.get("type") == "HttpServerLocation":
            if side is None or act is None:
                raise _Stub("an HTTP dataset is translated as a Copy source only (a lookup, metadata, delete or sink on HTTP is not)")
            return self._http_location(ds, dsvar, side, act), "", None
        keys = {"AzureBlobStorageLocation": ("container", "abfs"), "AzureBlobFSLocation": ("fileSystem", "abfs"), "AmazonS3Location": ("bucketName", "s3"),
                "FileServerLocation": (None, "file")}.get(loc.get("type"))
        if keys is None:
            raise _Stub(f"location type {loc.get('type')!r} is not translated")
        ls = self.f.linked_services.get(ds.linked_service)
        m = re.fullmatch(r"\[parameters\('([^']+)'\)\]", ds.linked_service or "")
        if ls is None and m:
            # the template leaves the linked service to deploy time; the dataset's location type says which store it is
            lsname, proto = m.group(1), keys[1]
        elif ls is None:
            if not ds.linked_service:
                raise _Stub(f"dataset {ds.name!r} names no linked service")
            lsname, proto = ds.linked_service, keys[1]
            self.notes.append(f"linked service {ds.linked_service!r} is not in the export; the dataset's location type says it is a {proto}:// store, so its credentials are read from the environment")
        else:
            lsname, proto = ls.name, FS_LS.get(ls.type)
            if proto is None:
                raise _Stub(f"linked service {ls.name!r} is {ls.type}, which Copy does not reach yet")
            if keys[1] != proto:
                raise _Stub(f"location type {loc.get('type')!r} on a {ls.type} linked service is not translated")
        top, _ = keys
        folder = self._tr(loc["folderPath"], dsvar) if loc.get("folderPath") and not (root_only and proto != "file") else "''"
        fname = self._tr(loc["fileName"], dsvar) if loc.get("fileName") else None
        if top and loc.get(top):
            cont = self._tr(loc[top], dsvar)
        elif top:
            # the container is optional in the dataset: the path is then read from the account root, its first segment naming the container
            if not loc.get("folderPath") and not loc.get("fileName"):
                raise _Stub(f"the dataset location names no {top} and no path")
            p = self._tr(loc["folderPath"], dsvar) if loc.get("folderPath") else fname
            cont = f"fx.path_head({p})"
            if loc.get("folderPath"):
                folder = "''" if root_only else f"fx.path_tail({p})"
            else:
                folder, fname = "''", f"fx.path_tail({p})"
            self.notes.append(f"dataset {ds.name}: the location names no {top}, so the first segment of its path is the {top} (the path is read from the account root)")
        if proto == "file":
            url = folder
            env = ""
        else:
            url = f"fx.concat({proto + '://'!r}, {cont}, '/', {folder})"
            env = "ADF_FS_" + re.sub(r"\W", "_", lsname).upper()
            self.used_fs[lsname] = proto
        return url, env, fname

    def _opts(self, ds, sink=None) -> str:
        """A dict literal of the read or write options a file dataset carries (delimiters, header, encoding, compression, sheet)."""
        pr = ds.props
        codec = pr.get("compressionCodec")
        codec = str(codec).lower() if codec else None
        if ds.type in ("DelimitedText", "Json"):
            if codec not in (None, "none", "gzip", "bzip2"):
                raise _Stub(f"compression {pr.get('compressionCodec')!r} is not translated (none, gzip and bzip2 are)")
        elif ds.type == "Parquet":
            if codec not in (None, "none", "snappy", "gzip"):
                raise _Stub(f"Parquet compression {pr.get('compressionCodec')!r} is not translated (snappy and gzip are)")
        o: dict = {}
        if ds.type == "DelimitedText":
            rd = pr.get("rowDelimiter")
            if rd not in (None, "\n", "\r\n", "\r"):
                raise _Stub(f"row delimiter {rd!r} is not translated")
            if pr.get("columnDelimiter", ",") == "":
                raise _Stub("an empty column delimiter is not supported by the Copy activity (nor here)")
            esc = pr.get("escapeChar", "\\")
            if esc not in ("\\", "") and esc != pr.get("quoteChar", '"'):
                self.notes.append(f"escapeChar {esc!r} is not applied: quotes inside values are doubled, as in RFC 4180")
            o = {"delimiter": pr.get("columnDelimiter", ","), "quote": pr.get("quoteChar", '"'), "header": bool(pr.get("firstRowAsHeader", False)),
                 "encoding": self._encoding(pr.get("encodingName", "UTF-8")), "compression": codec if codec != "none" else None,
                 "null_value": pr.get("nullValue", ""), "row_delimiter": rd or "\r\n"}      # Copy writes \r\n unless the dataset says otherwise
        elif ds.type == "Json":
            o = {"encoding": self._encoding(pr.get("encodingName", "UTF-8")), "compression": codec if codec != "none" else None}
            if sink is not None and str((sink.get("formatSettings") or {}).get("filePattern", "setOfObjects")).lower() == "arrayofobjects":
                o["array"] = True
        elif ds.type == "Parquet":
            o = {"compression": codec if codec not in (None, "none") else None}
        elif ds.type == "Excel":
            if pr.get("range"):
                raise _Stub("an Excel range is not translated")
            sheet = pr.get("sheetName", pr.get("sheetIndex"))
            if isinstance(sheet, (dict, list)):
                raise _Stub("the Excel sheet is an expression")
            o = {"sheet": sheet, "header": bool(pr.get("firstRowAsHeader", False)), "null_value": pr.get("nullValue", "")}
        return repr(o)

    def _encoding(self, name) -> str:
        """The Python codec for an ADF encodingName ('UTF-8 without BOM' is utf-8; the others resolve through the codec registry), or a stub."""
        import codecs
        n = str(name or "UTF-8").strip().lower().replace(" without bom", "")
        try:
            return codecs.lookup(n).name
        except LookupError:
            raise _Stub(f"encoding {name!r} is not known to Python")

    def _fmt_signature(self, ds) -> tuple:
        return (ds.type,) + tuple(ds.props.get(k, d) if k in _FMT_DEFAULTS else None for k, d in _FMT_DEFAULTS.items()) if ds.type == "DelimitedText" else (ds.type, ds.props.get("compressionCodec"))

    def _store_settings(self, side: dict, what: str) -> dict:
        """The store settings of a file source or sink. Everything the connector pages define is translated (see _store_kwargs); nothing is silently dropped."""
        return side.get("storeSettings") if isinstance(side.get("storeSettings"), dict) else {}

    def _store_kwargs(self, st: dict, *, binary_copy: bool = False, partitions: bool = False) -> tuple[str, bool]:
        """Keyword arguments for a file read from its store settings, and whether the source location must be the store root (a prefix is a key prefix from the
        container or bucket). `filters` carries fileListPath, prefix and modifiedDatetimeStart / End; deleteFilesAfterCompletion is for binary copies only; with
        enablePartitionDiscovery, key=value folders become columns (partitionRootPath names where they start)."""
        f = {}
        for key, name in (("modifiedDatetimeStart", "modified_start"), ("modifiedDatetimeEnd", "modified_end"), ("fileListPath", "file_list"), ("prefix", "prefix")):
            if st.get(key):
                f[name] = self._tr(st[key])
        kw = ""
        if f:
            kw += ", filters={" + ", ".join(f"{k!r}: {v}" for k, v in f.items()) + "}"
        if st.get("deleteFilesAfterCompletion"):
            if not binary_copy:
                raise _Stub("deleteFilesAfterCompletion is only valid for a binary file copy (the connector page says so)")
            kw += ", delete_source=True"
            self.notes.append("deleteFilesAfterCompletion removes each source file after it was copied; a failure part-way leaves the rest in place, as documented")
        if st.get("enablePartitionDiscovery"):
            if not partitions:
                self.notes.append("enablePartitionDiscovery adds nothing to a byte-for-byte copy")
            else:
                kw += f", partition_root={self._tr(st['partitionRootPath']) if st.get('partitionRootPath') else repr('')}"
                self.notes.append("enablePartitionDiscovery: key=value folders in the file path become extra string columns")
        return kw, bool(st.get("prefix"))


    def _sql_sink_checks(self, snk: dict) -> str:
        """Check a SQL sink and return the keyword arguments it adds to the copy call: upsert keys (writeBehavior upsert needs upsertSettings.keys) and auto_create
        (tableOption autoCreate). A stored-procedure sink is a stub: it needs a table-valued parameter."""
        if snk.get("sqlWriterStoredProcedureName"):
            raise _Stub("a stored-procedure sink (sqlWriterStoredProcedureName with a table type) is not translated: it needs a table-valued parameter")
        out = ""
        wb = str(snk.get("writeBehavior", "insert")).lower()
        if wb == "upsert":
            keys = (snk.get("upsertSettings") or {}).get("keys")
            if not (isinstance(keys, list) and keys and all(isinstance(k, str) and not is_dynamic(k) for k in keys)):
                raise _Stub("an upsert needs literal key columns in upsertSettings.keys")
            out += f", keys={keys!r}"
            if (snk.get("upsertSettings") or {}).get("useTempDB") is False:
                self.notes.append("upsert through a physical interim table (useTempDB false) is not used: rows are updated by key and the rest inserted")
        elif wb != "insert":
            raise _Stub(f"writeBehavior {snk.get('writeBehavior')!r} is not translated (insert and upsert are)")
        if str(snk.get("tableOption", "")).lower() == "autocreate":
            out += ", auto_create=True"
            self.notes.append("an auto-created table takes its column types from the values copied (text for delimited files), not from the source schema")
        if snk.get("writeBatchSize"):
            out += f", batch={int(snk['writeBatchSize'])}" if isinstance(snk["writeBatchSize"], int) else ""
        return out

    def _sql_source(self, src: dict, ds, dsvar: str, family_mssql: bool):
        """(query code, params code, isolation kwarg) for a SQL source: sqlReaderQuery or query, a stored procedure with its parameters (SQL Server family only), or
        the dataset's table."""
        iso = ""
        if src.get("isolationLevel"):
            iso = f", isolation={str(src['isolationLevel'])!r}"
        if src.get("partitionOption") or src.get("partitionOptions"):
            self.notes.append("partitionOption is not applied (it only parallelises the read; the rows are the same)")
        if source_query(src):
            return self._tr(source_query(src), dsvar), "None", iso
        if src.get("sqlReaderStoredProcedureName"):
            name = src["sqlReaderStoredProcedureName"]
            if not family_mssql:
                raise _Stub("a stored-procedure source is translated for the SQL Server family only (EXEC syntax)")
            if not isinstance(name, str) or not re.fullmatch(r"[\w.\[\]]+", name):
                raise _Stub("the stored procedure name is not a plain literal")
            ps = src.get("storedProcedureParameters") or {}
            if not isinstance(ps, dict) or not all(_pyid(k) for k in ps):
                raise _Stub("a stored procedure parameter name is not a plain identifier")
            call = f"EXEC {name} " + ", ".join(f"@{k} = :{k}" for k in ps)
            vals = "{" + ", ".join(f"{k!r}: {self._tr(v.get('value') if isinstance(v, dict) and 'value' in v else v, dsvar)}" for k, v in ps.items()) + "}"
            return repr(call.strip()), vals, iso
        tb = self._tbl(ds, dsvar)
        if not tb:
            raise _Stub("the source dataset names no table and the Copy has no query")
        return f"fx.concat('SELECT * FROM ', {tb})", "None", iso

    def _mapping(self, tp: dict) -> str:
        """Python source for the column mapping of a tabular copy: 'None' (the default mapping, by column name), a {source: sink} dict, or a run-time
        call for a translator that is an expression (metadata-driven pipelines). Sources by name or by 1-based ordinal (Prop_<n-1> for delimited text without
        a header); anything else is a stub."""
        tr = tp.get("translator")
        if not tr:
            return "None"
        if isinstance(tr, str) or (isinstance(tr, dict) and tr.get("type") == "Expression"):
            self.notes.append("the column mapping is an expression and is read when the copy runs (names and ordinals only)")
            return f"fx.translator_mapping({self._tr(tr)})"
        if not (isinstance(tr, dict) and tr.get("type") == "TabularTranslator"):
            raise _Stub("only a TabularTranslator is translated")
        if tr.get("typeConversion") or tr.get("mapComplexValuesToString") is not None:
            self.notes.append("typeConversion settings are not applied: delimited text and Excel are read as text, and a database applies its own column types")
        ms = tr.get("mappings")
        if not ms:
            return "None"
        out = {}
        for m in ms:
            src, snk = (m or {}).get("source") or {}, (m or {}).get("sink") or {}
            if "path" in src or "path" in snk:
                raise _Stub("a path mapping needs a hierarchical source (REST or JSON), not this pair")
            if "ordinal" in snk or not snk.get("name"):
                raise _Stub("a mapping to a sink column by ordinal is not translated")
            key = src.get("name") or (f"Prop_{int(src['ordinal']) - 1}" if "ordinal" in src else None)
            if key is None:
                raise _Stub("a mapping names no source column")
            out[key] = snk["name"]
        return repr(out)

    def _json_source(self, tp: dict, src: dict, dsi) -> tuple[str, str]:
        """(read options, column mapping) for a file source. A JSON source with path mappings reads its rows by those paths (one row per document, or per
        element of the collection reference), named by their sink columns, so the mapping after the read is the default one."""
        tr = tp.get("translator")
        if dsi.type == "Json" and isinstance(tr, dict) and any("path" in ((m or {}).get("source") or {}) for m in tr.get("mappings") or []):
            pairs, coll = self._path_mapping(tp, src)
            o = self._opts(dsi)
            if tr.get("typeConversion") or any(((m or {}).get("sink") or {}).get("type") for m in tr["mappings"]):
                self.notes.append("the sink column types in the mapping are not applied: values are written as the JSON has them (a database applies its own column types)")
            return o[:-1] + (", " if o != "{}" else "") + f"'paths': {pairs!r}, 'collection': {coll!r}}}", "None"
        return self._opts(dsi), self._mapping(tp)

    def _path_mapping(self, tp: dict, src: dict):
        """([(source path, sink name)], collection reference) for a hierarchical source (REST) with path mappings, else (None, collection)."""
        tr = tp.get("translator")
        coll = (tr.get("collectionReference") if isinstance(tr, dict) else None) or src.get("collectionReference") or ""
        if not isinstance(tr, dict) or not tr.get("mappings"):
            return None, coll
        pairs = []
        for m in tr["mappings"]:
            s_, k_ = (m or {}).get("source") or {}, (m or {}).get("sink") or {}
            if "path" not in s_:
                raise _Stub("a hierarchical copy mixes named and path mappings")
            sink = k_.get("name") or (re.findall(r"\['([^']+)'\]", k_["path"])[-1] if re.findall(r"\['([^']+)'\]", str(k_.get("path", ""))) else k_.get("path"))
            if not sink:
                raise _Stub("a path mapping names no sink column")
            pairs.append((s_["path"], sink))
        return pairs, coll

    def _copy(self, a: Activity, tp: dict) -> list[str]:
        src, snk = tp.get("source"), tp.get("sink")
        if not isinstance(src, dict) or not isinstance(snk, dict):
            raise _Stub("the source or sink is a deploy-time value that could not be resolved")
        if not a.inputs or not a.outputs:
            raise _Stub(f"{src.get('type', '?')} -> {snk.get('type', '?')} with no input or output dataset (legacy format)")
        stype, ktype = str(src.get("type")), str(snk.get("type"))
        ignored = [k for k in ("enableSkipIncompatibleRow", "validateDataConsistency", "redirectIncompatibleRowSettings", "logSettings", "preserve")
                   if tp.get(k)]
        if ignored:
            self.notes.append(f"{a.name}: Copy setting(s) not enforced: {', '.join(ignored)}")
        lines: list[str] = []
        fam_src = stype[:-6] if stype.endswith("Source") else ""
        fam_snk = ktype[:-4] if ktype.endswith("Sink") else ""

        # file to file: same format is a byte copy; delimited text, JSON and Parquet (and Excel as a source) convert through pandas
        if (fam_src in FILE_FAMILY or fam_src == "Excel") and fam_snk in FILE_FAMILY:
            dsi, dso = self._ds(a.inputs[0], "ds_in", lines), self._ds(a.outputs[0], "ds_out", lines)
            if dsi.type != fam_src or dso.type != fam_snk:
                raise _Stub(f"dataset types {dsi.type} -> {dso.type} do not match the {fam_src} -> {fam_snk} copy")
            if (src.get("formatSettings") or {}).get("skipLineCount"):
                raise _Stub("skipLineCount is not translated")
            ss, ks = self._store_settings(src, "source"), self._store_settings(snk, "sink")
            surl, senv, sfile = self._location(dsi, "ds_in", root_only=bool(ss.get("wildcardFolderPath") or ss.get("prefix")), side=src, act=a)
            durl, denv, dfile = self._location(dso, "ds_out")
            wild = self._tr(ss.get("wildcardFileName")) if ss.get("wildcardFileName") else (sfile or "''")
            wf = self._tr(ss["wildcardFolderPath"]) if ss.get("wildcardFolderPath") else "''"
            behavior = str(ks.get("copyBehavior", "PreserveHierarchy"))
            if fam_src == fam_snk and self._fmt_signature(dsi) == self._fmt_signature(dso):
                kw, _ = self._store_kwargs(ss, binary_copy=fam_src == "Binary")
                self.notes.append(f"{a.name}: files are copied byte for byte; ADF's own file-level checks and logging are not reproduced")
                if behavior == "MergeFiles":
                    kw += ", merge=True" + (", merge_header=True" if fam_src == "DelimitedText" and dsi.props.get("firstRowAsHeader") is True else "")
                    self.notes.append(f"{a.name}: MergeFiles joins the files' bytes in name order into one file (the sink's file name, else data_<guid>)")
                return lines + [f"return adf_copy_files(ctx, {a.name!r}, {surl}, {senv!r}, {durl}, {denv!r}, {dfile or chr(39)*2}, "
                                f"{bool(ss.get('recursive', True))}, {wild}, {behavior == 'FlattenHierarchy'}, {wf}{kw})"]
            if behavior == "MergeFiles":
                raise _Stub("MergeFiles is translated for same-format byte copies only")
            if fam_src not in ("DelimitedText", "Json", "Parquet", "Excel") or fam_snk not in ("DelimitedText", "Json", "Parquet"):
                raise _Stub(f"a {fam_src} to {fam_snk} reformat is not translated (delimited text, JSON and Parquet, and Excel as a source, are)")
            conv_kw, _ = self._store_kwargs(ss, partitions=True)
            self.uses_pandas, self.uses_parquet = True, self.uses_parquet or "Parquet" in (fam_src, fam_snk)
            self.uses_excel = self.uses_excel or fam_src == "Excel"
            self.notes.append(f"{a.name}: converted through pandas: delimited text and Excel are read as text (no schema is applied), each input file becomes one output file named like it "
                              f"with the new extension (merged into the sink's file name when it has one and there are several inputs)")
            src_opts, mapping = self._json_source(tp, src, dsi)
            return lines + [f"return adf_copy_convert(ctx, {a.name!r}, {surl}, {senv!r}, {fam_src!r}, {src_opts}, {durl}, {denv!r}, {fam_snk!r}, "
                            f"{self._opts(dso, snk)}, {dfile or chr(39)*2}, {bool(ss.get('recursive', True))}, {wild}, {wf}, mapping={mapping}{conv_kw})"]

        # REST to a JSON file
        if stype == "RestSource" and ktype in ("JsonSink", "BinarySink", "DelimitedTextSink"):
            rules = src.get("paginationRules")
            if isinstance(rules, dict):
                # ADF's own editor writes supportRFC5988 (lower-case s); the documentation spells it SupportRFC5988
                rules = {{"supportrfc5988": "SupportRFC5988", "maxrequestnumber": "MaxRequestNumber"}.get(k.lower(), k): v for k, v in rules.items()}
            interval = 1                                          # the documented default is 00:00:01
            if src.get("requestInterval"):
                ri = src["requestInterval"]
                if not isinstance(ri, str) or is_dynamic(ri) or _dur_seconds(ri, -1) < 0:
                    raise _Stub("the REST request interval is not a plain timespan")
                interval = _dur_seconds(ri)
            if rules:
                ok = isinstance(rules, dict) and all(
                    isinstance(v, (str, int)) and not is_dynamic(v) and re.fullmatch(
                        r"AbsoluteUrl(\.\{\w+\})?|QueryParameters(\.[\w-]+|\.\{\w+\}|\['[^']+'\])|Headers(\.[\w-]+|\.\{\w+\}|\['[^']+'\])|EndCondition:.+|MaxRequestNumber|SupportRFC5988", k)
                    for k, v in rules.items())
                if not ok:
                    raise _Stub(f"REST pagination rules {sorted(rules) if isinstance(rules, dict) else rules!r} use keys outside the documented vocabulary "
                                "(AbsoluteUrl, QueryParameters.x, Headers.x, their {variable} RANGE forms, EndCondition:, MaxRequestNumber, SupportRFC5988)")
            dsi, dso = self._ds(a.inputs[0], "ds_in", lines), self._ds(a.outputs[0], "ds_out", lines)
            ls = self.f.linked_services.get(dsi.linked_service)
            if ls is not None and ls.type != "RestService":
                raise _Stub(f"linked service {dsi.linked_service!r} is a {ls.type}, not a RestService")
            base = ls.props.get("url") if ls is not None else None
            rest_auth = self._rest_auth(a, ls) if ls is not None else None
            if ls is None or not isinstance(base, str) or not base or base.startswith("["):
                lsn = re.sub(r"\W", "_", (re.fullmatch(r"\[parameters\('([^']+)'\)\]", dsi.linked_service or "") or [None, dsi.linked_service or "rest"])[1]).upper()
                env = f"ADF_REST_URL_{lsn}"
                self.notes.append(f"{a.name}: the REST base url is not in the export, so it is read from {env}; the service's authentication is unknown, so none is sent (pass headers if it needs a key)")
                url = f"fx.concat(fx.envvar({env!r}), {self._tr(dsi.props.get('relativeUrl', ''), 'ds_in')})"
            else:
                url = f"fx.concat({base!r}, {self._tr(dsi.props.get('relativeUrl', ''), 'ds_in')})"
            durl, denv, dfile = self._location(dso, "ds_out")
            rest_fmt = "DelimitedText" if ktype == "DelimitedTextSink" else "Json"
            if rest_fmt == "DelimitedText" and dso.type != "DelimitedText":
                raise _Stub(f"sink dataset type {dso.type} is not translated")
            if not dfile:
                ext = ".csv" if rest_fmt == "DelimitedText" else ".json"
                dfile = f"fx.concat('data_', fx.guid(), {ext!r})"
                self.notes.append(f"{a.name}: the sink names no file, so the file is called data_<guid>{ext} (ADF also generates a name; the pattern may differ)")
            if rest_fmt == "DelimitedText":
                self.uses_pandas = True
            path_pairs, coll = self._path_mapping(tp, src)
            if path_pairs:
                self.uses_pandas = self.uses_pandas or rest_fmt == "DelimitedText"
                self.notes.append(f"{a.name}: rows are built from the path mappings (paths starting with $ read the document, others the current element of the collection reference, one row per element)")
            elif tp.get("translator") and isinstance(tp["translator"], dict) and tp["translator"].get("mappings") is not None and not path_pairs:
                pass
            if path_pairs:
                pass
            elif rest_fmt == "DelimitedText":
                self.notes.append(f"{a.name}: the rows (the items at the collection reference, else each response) are flattened with pandas' json_normalize into delimited text; check the columns against what ADF writes")
            elif rules or coll:
                self.notes.append(f"{a.name}: pages are followed by the AbsoluteUrl rule and the rows (the items at the collection reference, else each page) are written one JSON object per line; check the layout against what ADF writes")
            else:
                self.notes.append(f"{a.name}: the response body is written as received; ADF re-serialises REST results as JSON, so layout may differ")
            return lines + [f"return adf_copy_rest(ctx, {a.name!r}, {url}, {str(src.get('requestMethod', 'GET'))!r}, "
                            f"{self._tr(src.get('additionalHeaders') or {})}, {self._tr(src['requestBody']) if src.get('requestBody') is not None else 'None'}, "
                            f"{durl}, {denv!r}, {dfile}" + (f", pagination={rules!r}" if rules else "") + (f", collection={coll!r}" if coll else "") + (f", interval_s={interval}" if rules or src.get("paginationRules") else "")
                            + (f", timeout_s={_dur_seconds(src['httpRequestTimeout'], 100)}" if src.get("httpRequestTimeout") else "")
                            + (f", dst_fmt='DelimitedText', dst_opts={self._opts(dso)}" if rest_fmt == "DelimitedText" else "")
                            + (f", path_mappings={path_pairs!r}" if path_pairs else "") + (f", auth={rest_auth}" if rest_auth else "") + ")"]

        # Parquet, JSON or Excel files to a SQL table
        if stype in ("ParquetSource", "JsonSource", "ExcelSource") and ktype in SQL_SINKS:
            dsi, dso = self._ds(a.inputs[0], "ds_in", lines), self._ds(a.outputs[0], "ds_out", lines)
            fmt = stype[:-6]
            if dsi.type != fmt:
                raise _Stub(f"dataset type {dsi.type} does not match the {fmt} source")
            sink_kw = self._sql_sink_checks(snk)
            src_opts, mapping = self._json_source(tp, src, dsi)
            ss = self._store_settings(src, "source")
            src_kw, _ = self._store_kwargs(ss, partitions=True)
            surl, senv, sfile = self._location(dsi, "ds_in", root_only=bool(ss.get("wildcardFolderPath") or ss.get("prefix")), side=src, act=a)
            env = self._conn(dso.linked_service, a)
            tbl = self._tbl(dso, "ds_out")
            if not tbl:
                raise _Stub("the sink dataset names no table")
            wild = self._tr(ss["wildcardFileName"]) if ss.get("wildcardFileName") else (sfile or "''")
            pre = self._tr(snk["preCopyScript"]) if snk.get("preCopyScript") else "''"
            self.uses_pandas, self.uses_parquet, self.uses_excel = True, self.uses_parquet or fmt == "Parquet", self.uses_excel or fmt == "Excel"
            self.notes.append(f"{a.name}: rows are inserted with the destination table's own column types (the table must exist unless tableOption is autoCreate)")
            return lines + [f"return adf_copy_frames_to_sql(ctx, {a.name!r}, {surl}, {senv!r}, {fmt!r}, {src_opts}, {env!r}, {tbl}, recursive={bool(ss.get('recursive', True))}, "
                            f"wildcard={wild}, wildcard_folder={self._tr(ss['wildcardFolderPath']) if ss.get('wildcardFolderPath') else chr(39) * 2}, pre_script={pre}, mapping={mapping}{sink_kw}{src_kw})"]

        # delimited text files to a SQL table
        if stype == "DelimitedTextSource" and ktype in SQL_SINKS:
            dsi, dso = self._ds(a.inputs[0], "ds_in", lines), self._ds(a.outputs[0], "ds_out", lines)
            if dsi.type != "DelimitedText":
                raise _Stub(f"dataset type {dsi.type} does not match the DelimitedText source")
            sink_kw = self._sql_sink_checks(snk)
            mapping = self._mapping(tp)
            header = bool(dsi.props.get("firstRowAsHeader", False))
            if not header and mapping == "None":
                raise _Stub("delimited text without a header row needs an explicit column mapping by ordinal (the documentation says the Copy activity requires one)")
            ss = self._store_settings(src, "source")
            src_kw, _ = self._store_kwargs(ss, partitions=True)
            if (src.get("formatSettings") or {}).get("skipLineCount"):
                raise _Stub("skipLineCount is not translated")
            surl, senv, sfile = self._location(dsi, "ds_in", root_only=bool(ss.get("wildcardFolderPath") or ss.get("prefix")), side=src, act=a)
            env = self._conn(dso.linked_service, a)
            tbl = self._tbl(dso, "ds_out")
            if not tbl:
                raise _Stub("the sink dataset names no table")
            wild = self._tr(ss.get("wildcardFileName")) if ss.get("wildcardFileName") else (sfile or "''")
            pre = self._tr(snk["preCopyScript"]) if snk.get("preCopyScript") else "''"
            o = eval(self._opts(dsi))
            self.notes.append(f"{a.name}: values are inserted as text and the null value ({o['null_value']!r}) as NULL; the database converts types (ADF converts by the dataset schema)")
            return lines + [f"return adf_copy_csv_to_sql(ctx, {a.name!r}, {surl}, {senv!r}, {env!r}, {tbl}, "
                            f"delimiter={o['delimiter']!r}, quote={o['quote']!r}, encoding={o['encoding']!r}, recursive={bool(ss.get('recursive', True))}, "
                            f"wildcard={wild}, pre_script={pre}, mapping={mapping}, header={header}, null_value={o['null_value']!r}{sink_kw}{src_kw}, "
                            f"wildcard_folder={self._tr(ss['wildcardFolderPath']) if ss.get('wildcardFolderPath') else chr(39) * 2})"]

        # SQL table or query to a delimited text, JSON or Parquet file
        if stype in SQL_SOURCES and ktype in ("DelimitedTextSink", "JsonSink", "ParquetSink"):
            dsi, dso = self._ds(a.inputs[0], "ds_in", lines), self._ds(a.outputs[0], "ds_out", lines)
            want = {"DelimitedTextSink": "DelimitedText", "JsonSink": "Json", "ParquetSink": "Parquet"}[ktype]
            if dso.type != want:
                raise _Stub(f"sink dataset type {dso.type} is not translated")
            env = self._conn(dsi.linked_service, a)
            q, qparams, iso = self._sql_source(src, dsi, "ds_in", stype in MSSQL_SOURCES)
            read_kw = (f", params={qparams}" if qparams != "None" else "") + iso
            durl, denv, dfile = self._location(dso, "ds_out")
            if not dfile:
                ext = {"DelimitedText": ".txt", "Json": ".json", "Parquet": ".parquet"}[want]
                dfile = f"fx.concat('data_', fx.guid(), {ext!r})"
                self.notes.append(f"{a.name}: the sink names no file, so the file is called data_<guid>{ext} (ADF also generates a name; the pattern may differ)")
            if want == "Parquet":
                self.uses_pandas = self.uses_parquet = True
                comp = self._opts(dso)
                return lines + [f"return adf_copy_sql_to_parquet(ctx, {a.name!r}, {env!r}, {q}, {durl}, {denv!r}, {dfile}, compression={(eval(comp).get('compression') or 'snappy')!r}, mapping={self._mapping(tp)}{read_kw})"]
            if want == "Json":
                arr = str((snk.get("formatSettings") or {}).get("filePattern", "setOfObjects")).lower() == "arrayofobjects"
                return lines + [f"return adf_copy_sql_to_json(ctx, {a.name!r}, {env!r}, {q}, {durl}, {denv!r}, {dfile}, array={arr}, "
                                f"encoding={self._encoding(dso.props.get('encodingName', 'UTF-8'))!r}, mapping={self._mapping(tp)}{read_kw})"]
            o = eval(self._opts(dso))
            return lines + [f"return adf_copy_sql_to_csv(ctx, {a.name!r}, {env!r}, {q}, {durl}, {denv!r}, {dfile}, "
                            f"delimiter={o['delimiter']!r}, quote={o['quote']!r}, header={o['header']}, encoding={o['encoding']!r}, "
                            f"row_delimiter={o['row_delimiter']!r}, null_value={o['null_value']!r}, mapping={self._mapping(tp)}{read_kw})"]

        # SQL rows to a Dynamics 365 / Dataverse table (upsert by alternate key), through the registry's DynamicsCrmResource
        if ktype in DYNAMICS_SINKS:
            return lines + self._copy_dynamics(a, tp, src, snk, stype, lines)

        # SQL to SQL (any pair of SQL-family databases), inline
        if stype in SQL_SOURCES and ktype in SQL_SINKS:
            dsi, dso = self._ds(a.inputs[0], "ds_in", lines), self._ds(a.outputs[0], "ds_out", lines)
            sink_kw = self._sql_sink_checks(snk)
            mapping = self._mapping(tp)
            senv, denv = self._conn(dsi.linked_service, a), self._conn(dso.linked_service, a)
            q, qparams, iso = self._sql_source(src, dsi, "ds_in", stype in MSSQL_SOURCES)
            read_kw = (f", params={qparams}" if qparams != "None" else "") + iso
            tbl = self._tbl(dso, "ds_out")
            if not tbl:
                raise _Stub("the sink dataset names no table")
            pre = self._tr(snk["preCopyScript"]) if snk.get("preCopyScript") else "''"
            self.notes.append(f"{a.name}: rows are streamed in chunks through SQLAlchemy; the destination table must exist (unless tableOption is autoCreate) and its column types apply")
            return lines + [f"return adf_copy_sql_to_sql(ctx, {a.name!r}, {senv!r}, {q}, {denv!r}, {tbl}, pre_script={pre}, mapping={mapping}{read_kw}{sink_kw})"]

        raise _Stub(self._stub_reason(a))

    def _copy_dynamics(self, a: Activity, tp: dict, src: dict, snk: dict, stype: str, lines: list[str]) -> list[str]:
        """Copy into Dynamics 365 / Dataverse: upsert by the sink's alternate key through the registry's dynamics_crm_resource (runtime.adf_copy_to_dynamics).
        Each gap the resource or the export leaves stays a stub that names it."""
        if stype not in SQL_SOURCES:
            raise _Stub(f"a {stype} source is not translated for a Dynamics sink: only SQL sources are (file values are text, and ADF converts them to the table's column "
                        "types, which this does not; registry gap: dynamics_crm_record_upsert reads csv paths without credentials or typing)")
        if str(snk.get("writeBehavior", "")).lower() != "upsert":
            raise _Stub(f"writeBehavior {snk.get('writeBehavior')!r}: the Dynamics sink documents Upsert only")
        alt = snk.get("alternateKeyName")
        if not alt:
            raise _Stub("a Dynamics upsert without alternateKeyName: the connector page does not say how rows are matched then, so it is not translated "
                        "(the registry upsert takes an alternate key)")
        if not isinstance(alt, str) or is_dynamic(alt):
            raise _Stub("alternateKeyName is an expression")
        dsi, dso = self._ds(a.inputs[0], "ds_in", lines), self._ds(a.outputs[0], "ds_out", lines)
        if dso.type not in ("DynamicsEntity", "DynamicsCrmEntity", "CommonDataServiceForAppsEntity") or not dso.props.get("entityName"):
            raise _Stub("the sink dataset is not a Dynamics entity with an entityName")
        ls = self.f.linked_services.get(dso.linked_service)
        if ls is None or ls.type not in ("Dynamics", "DynamicsCrm", "CommonDataServiceForApps"):
            raise _Stub(f"linked service {dso.linked_service!r} is not a Dynamics linked service in the export")
        lp = ls.props
        from .split import dynamics_resource_kw
        base = "ADF_DYNAMICS_" + re.sub(r"\W", "_", ls.name).upper()
        try:
            res_kw, need_tenant, auth_notes = dynamics_resource_kw(lp, snk, base)
        except ValueError as e:
            raise _Stub(str(e))
        if res_kw.get("auth_type"):
            self.uses_identity = True             # certificate and managed identity auth go through azure-identity
        mapping = self._mapping(tp)
        if mapping.startswith("fx."):
            raise _Stub("the column mapping is an expression")
        m = eval(mapping) if mapping != "None" else None
        if m and any("@" in v for v in m.values()):
            raise _Stub("a mapping to a lookup's @EntityReference column is not translated")
        env = self._conn(dsi.linked_service, a)
        q, qparams, iso = self._sql_source(src, dsi, "ds_in", stype in MSSQL_SOURCES)
        uri = lp.get("serviceUri")
        org = f"org_url={uri!r}" if isinstance(uri, str) and uri.startswith("https://") else f"url_env={base + '_URL'!r}"
        ignore = snk.get("ignoreNullValues") is True or str(snk.get("ignoreNullValues")).lower() == "true"
        self.uses_http = True                     # the registry resource (and requests) are dependencies of the generated project
        self.notes.append(f"{a.name}: rows are upserted one by one through the registry's dynamics_crm_resource ({'; '.join(auth_notes)}); the alternate key's columns and the table's entity set are read from the Dataverse metadata at run time; "
                          + ("null values are left unchanged (ignoreNullValues)" if ignore else "null values clear the field (ignoreNullValues false, the default)")
                          + "; writeBatchSize and parallel batches are not used, and a failed row fails the copy")
        return [f"return adf_copy_to_dynamics(ctx, {a.name!r}, {env!r}, {q}, {self._tr(dso.props['entityName'], 'ds_out')}, {alt!r}, "
                f"tenant_env={base + '_TENANT_ID' if need_tenant else ''!r}, client_id_env={base + '_CLIENT_ID'!r}, secret_env={base + '_CLIENT_SECRET'!r}, {org}, mapping={mapping}, "
                f"ignore_nulls={ignore}" + (f", res_kw={res_kw!r}" if res_kw.get("auth_type") or len(res_kw) > 2 else "") + (f", params={qparams}" if qparams != "None" else "") + iso + ")"]

    _DBX_TASK = {"DatabricksNotebook": ("notebook", "notebookPath", "notebook_path"), "DatabricksSparkJar": ("jar", "mainClassName", "main_class_name"),
                 "DatabricksSparkPython": ("python", "pythonFile", "python_file")}
    _DBX_NEW = {"newClusterSparkConf": "spark_conf", "newClusterSparkEnvVars": "spark_env_vars", "newClusterCustomTags": "custom_tags",
                "newClusterDriverNodeType": "driver_node_type_id", "policyId": "policy_id"}

    def _databricks(self, a: Activity, tp: dict) -> list[str]:
        """DatabricksNotebook, DatabricksSparkJar and DatabricksSparkPython: one task of that kind, submitted as a one-off run through the registry's
        DatabricksJobsResource (runtime.adf_databricks), on the linked service's existing cluster or new-cluster spec, with the activity's libraries."""
        ls = self.f.linked_services.get(a.linked_service)
        if ls is None or ls.type != "AzureDatabricks":
            raise _Stub(f"linked service {a.linked_service!r} is not an AzureDatabricks linked service in the export")
        kind, prop, field = self._DBX_TASK[a.type]
        if not tp.get(prop):
            raise _Stub(f"the activity names no {prop}")
        lp = ls.props
        lit = lambda v: isinstance(v, str) and v and not v.startswith("[")       # noqa: E731
        cid, kw = lp.get("existingClusterId"), ""
        if lit(cid):
            kw = f", existing_cluster_id={cid!r}"
        elif lp.get("instancePoolId"):
            raise _Stub("the linked service uses an instance pool, which is not translated")
        elif all(lit(lp.get(k)) for k in ("newClusterVersion", "newClusterNodeType", "newClusterNumOfWorker")):
            n = str(lp["newClusterNumOfWorker"])
            am = re.fullmatch(r"(\d+):(\d+)", n)
            spec: dict = {"spark_version": lp["newClusterVersion"], "node_type_id": lp["newClusterNodeType"]}
            if n.isdigit():
                spec["num_workers"] = int(n)
            elif am:
                spec["autoscale"] = {"min_workers": int(am.group(1)), "max_workers": int(am.group(2))}
            else:
                raise _Stub(f"new cluster size {n!r} is not a worker count or a min:max range")
            for k, f_ in self._DBX_NEW.items():
                if lp.get(k) is not None:
                    if is_dynamic(lp[k]) or (isinstance(lp[k], str) and lp[k].startswith("[")):
                        raise _Stub(f"the linked service's {k} is an expression or deploy-time value")
                    spec[f_] = lp[k]
            left = [k for k in ("newClusterInitScripts", "newClusterLogDestination", "newClusterEnableElasticDisk", "clusterOption") if lp.get(k)]
            if left:
                self.notes.append(f"{a.name}: the linked service's {', '.join(left)} are not carried to the new cluster")
            kw = f", new_cluster={spec!r}"
        else:
            raise _Stub("the linked service names no usable cluster (existing cluster id or version, node type and worker count)")
        task = f"{{{field!r}: {self._tr(tp[prop])}"
        if kind == "notebook":
            task += f", 'base_parameters': {self._tr(tp.get('baseParameters') or {})}}}"
        else:
            ps = tp.get("parameters") or []
            task += f", 'parameters': {self._tr(ps)}}}"
        if tp.get("libraries"):
            kw += f", libraries={self._tr(tp['libraries'])}"
        if lit(lp.get("domain")):
            kw += f", host={lp['domain']!r}"
        timeout = _dur_seconds((a.policy or {}).get("timeout"), 43200)            # ADF's default activity timeout is 12 hours
        kw += f", timeout_s={timeout}"
        if str(lp.get("authentication", "")).upper() == "MSI" or (lp.get("workspaceResourceId") and "accessToken" not in lp):
            kw += ", token_auth=False"
            self.notes.append(f"{a.name}: the linked service authenticates with a managed identity, which the registry DatabricksJobsResource cannot (token only): "
                              "the run is submitted with the databricks-sdk's unified auth (registry gap: databricks_jobs_resource without a token)")
        self.used_dbx.add(a.linked_service)
        return [f"return adf_databricks(ctx, {a.name!r}, {kind!r}, {task}{kw})"]

    def _http_location(self, ds, dsvar: str, src: dict, a: Activity) -> str:
        """Code that downloads the file an HTTP linked service (HttpServer) serves into a local folder and evaluates to that folder (runtime adf_http_source).
        The url is the linked service's url joined with the location's relativeUrl; the request is the source's HttpReadSettings. Authentication: Anonymous,
        Basic and Digest (password from ADF_HTTP_<LS>_PASSWORD), ClientCertificate with embeddedCertData (the .pfx from ADF_HTTP_<LS>_PFX, its password from
        ADF_HTTP_<LS>_PFX_PASSWORD), literal authHeaders; each secret is a resource, or read from Key Vault when ADF keeps it there. Windows authentication and
        a certificate from the machine's store (certThumbprint) are stubs."""
        loc = ds.props["location"]
        ls = self.f.linked_services.get(ds.linked_service)
        if ls is None or ls.type != "HttpServer":
            raise _Stub(f"an HttpServerLocation needs an HttpServer linked service in the export ({ds.linked_service!r} is {ls.type if ls else 'not in it'})")
        lp = ls.props
        base = "ADF_HTTP_" + re.sub(r"\W", "_", ls.name).upper()

        def lit(v):
            return isinstance(v, str) and v != "" and not is_dynamic(v) and not v.startswith("[")

        if lp.get("connection") and not lp.get("url"):
            # a Fabric connection (outside git): its base url is an environment variable to set, its authentication is assumed anonymous
            url_env = base + "_URL"
            self.notes.append(f"{a.name}: Fabric connection {lp['connection']} is not in the export: set {url_env} to its base url; anonymous access is assumed "
                              "(a connection with credentials needs them added here)")
            url_base = f"adf_env({url_env!r})"
        else:
            url_base = self._ls_value(ls, ds, dsvar, lp.get("url"))
            if url_base is None:
                raise _Stub("the HTTP linked service's url is not a literal or an expression over its own parameters")
        at = str(lp.get("authenticationType", "Anonymous"))
        auth: dict = {}
        if at in ("Basic", "Digest"):
            auth = {"type": at, **({"user": lp["userName"]} if lit(lp.get("userName")) else {"user_env": base + "_USERNAME"}), "password_env": base + "_PASSWORD"}
            self.used_secrets.append((ls.name, base + "_PASSWORD", "password"))
            self.notes.append(f"{a.name}: the HTTP linked service's {at.lower()} authentication: user {lp.get('userName') if lit(lp.get('userName')) else 'from ' + base + '_USERNAME'}, "
                              f"password from {base}_PASSWORD (or Key Vault, when ADF keeps it there)")
        elif at == "ClientCertificate":
            if not lp.get("embeddedCertData"):
                raise _Stub("HTTP client certificate authentication from the machine's certificate store (certThumbprint, self-hosted integration runtime) is not carried over; embeddedCertData is")
            auth = {"type": "ClientCertificate", "pfx_env": base + "_PFX", "password_env": base + "_PFX_PASSWORD"}
            self.used_secrets.append((ls.name, base + "_PFX", "embeddedCertData"))
            if lp.get("password"):
                self.used_secrets.append((ls.name, base + "_PFX_PASSWORD", "password"))
            self.notes.append(f"{a.name}: the HTTP linked service's client certificate is mutual TLS through the registry HTTPResource: set {base}_PFX to the .pfx path or its "
                              f"base64 PKCS#12 content and {base}_PFX_PASSWORD to its password (or Key Vault, when ADF keeps them there)")
        elif at != "Anonymous":
            raise _Stub(f"HTTP authentication {at} is not carried over (Anonymous, Basic, Digest and ClientCertificate with embeddedCertData are)")
        ah = lp.get("authHeaders")
        if ah:
            if not (isinstance(ah, dict) and all(isinstance(v, str) and not is_dynamic(v) for v in ah.values())):
                raise _Stub("the HTTP linked service's authHeaders hold secure or dynamic values, which are not carried over (literal values are)")
            auth["headers"] = dict(ah)
        st = src.get("storeSettings") if isinstance(src.get("storeSettings"), dict) else {}
        if st.get("type") not in (None, "HttpReadSettings"):
            raise _Stub(f"store settings {st.get('type')!r} on an HTTP source")
        extra = sorted(k for k in st if k not in ("type", "requestMethod", "additionalHeaders", "requestBody", "httpRequestTimeout", "requestTimeout", "maxConcurrentConnections"))
        if extra:
            raise _Stub(f"HTTP read settings {extra} are not translated")
        verify = lp.get("enableServerCertificateValidation", True) not in (False, "false", "False")
        if not verify:
            self.notes.append(f"{a.name}: the HTTP linked service disables server certificate validation (enableServerCertificateValidation false), so the download does too")
        self.uses_http = True
        rel = loc.get("relativeUrl")
        url = f"fx.concat({url_base}, {self._tr(rel, dsvar) if rel else repr('')})"
        tmo = st.get("httpRequestTimeout") or st.get("requestTimeout")
        kw = f", method={self._tr(st['requestMethod']) if st.get('requestMethod') else repr('GET')}"
        if st.get("additionalHeaders"):
            kw += f", headers={self._tr(st['additionalHeaders'])}"
        if st.get("requestBody") is not None:
            kw += f", body={self._tr(st['requestBody'])}"
        kw += f", timeout_s={_dur_seconds(tmo, 100) if isinstance(tmo, str) and not is_dynamic(tmo) else 100}"
        if auth:
            kw += f", auth={auth!r}"
        if not verify:
            kw += ", verify=False"
        self.notes.append(f"{a.name}: the HTTP file is downloaded into a local folder first and copied from there (named by the url's last path segment)")
        return f"adf_http_source(ctx, {a.name!r}, {url}{kw})"

    def _rest_auth(self, a: Activity, ls) -> str | None:
        """A REST linked service's authentication as the runtime's auth dict (see rest_auth_headers), or None for Anonymous. Its secret (the password or the
        service principal's key) is read from ADF_REST_<LS>_PASSWORD / _CLIENT_SECRET, a resource bound to it, or Key Vault when ADF keeps it there."""
        lp = ls.props
        at = str(lp.get("authenticationType", "Anonymous"))
        base = "ADF_REST_" + re.sub(r"\W", "_", ls.name).upper()

        def lit(v):
            return isinstance(v, str) and v and not is_dynamic(v) and not v.startswith("[")

        if at == "Anonymous":
            return None
        if at == "Basic":
            self.used_secrets.append((ls.name, base + "_PASSWORD", "password"))
            user = f"'user': {lp['userName']!r}" if lit(lp.get("userName")) else f"'user_env': {base + '_USERNAME'!r}"
            self.notes.append(f"{a.name}: the REST linked service's basic authentication: user {lp.get('userName') if lit(lp.get('userName')) else 'from ' + base + '_USERNAME'}, "
                              f"password from {base}_PASSWORD (or Key Vault, when ADF keeps it there)")
            return f"{{'type': 'Basic', {user}, 'password_env': {base + '_PASSWORD'!r}}}"
        if at == "AadServicePrincipal":
            ctype = str(lp.get("servicePrincipalCredentialType", "ServicePrincipalKey"))
            if ctype not in ("ServicePrincipalKey", "ServicePrincipalCert", ""):
                self.web_auth.append(a.name)
                raise _Stub(f"REST service principal credential type {ctype} is not carried over (ServicePrincipalKey and ServicePrincipalCert are)")
            if not lit(lp.get("tenant")) or not lit(lp.get("aadResourceId")):
                raise _Stub("REST service principal authentication names no tenant or no aadResourceId")
            if ctype == "ServicePrincipalCert":
                if not lp.get("servicePrincipalEmbeddedCert"):
                    self.web_auth.append(a.name)
                    raise _Stub("REST service principal certificate authentication names no servicePrincipalEmbeddedCert")
                self.uses_identity = True
                self.used_secrets.append((ls.name, base + "_CERT", "servicePrincipalEmbeddedCert"))
                if lp.get("servicePrincipalEmbeddedCertPassword"):
                    self.used_secrets.append((ls.name, base + "_CERT_PASSWORD", "servicePrincipalEmbeddedCertPassword"))
                cid = f"'client_id': {lp['servicePrincipalId']!r}" if lit(lp.get("servicePrincipalId")) else f"'client_id_env': {base + '_CLIENT_ID'!r}"
                self.notes.append(f"{a.name}: the REST linked service's service principal gets an Entra ID token for {lp['aadResourceId']} with its certificate "
                                  f"(azure-identity's CertificateCredential); set {base}_CERT to the .pfx path or its base64 PKCS#12 content and {base}_CERT_PASSWORD "
                                  f"to its password (or Key Vault, when ADF keeps them there)")
                return (f"{{'type': 'ServicePrincipalCert', 'tenant': {lp['tenant']!r}, 'resource': {lp['aadResourceId']!r}, {cid}, "
                        f"'cert_env': {base + '_CERT'!r}, 'password_env': {base + '_CERT_PASSWORD'!r}}}")
            self.used_secrets.append((ls.name, base + "_CLIENT_SECRET", "servicePrincipalKey"))
            cid = f"'client_id': {lp['servicePrincipalId']!r}" if lit(lp.get("servicePrincipalId")) else f"'client_id_env': {base + '_CLIENT_ID'!r}"
            self.notes.append(f"{a.name}: the REST linked service's service principal gets an Entra ID token for {lp['aadResourceId']} (client credentials); "
                              f"its secret is read from {base}_CLIENT_SECRET (or Key Vault, when ADF keeps it there)")
            return f"{{'type': 'ServicePrincipal', 'tenant': {lp['tenant']!r}, 'resource': {lp['aadResourceId']!r}, {cid}, 'secret_env': {base + '_CLIENT_SECRET'!r}}}"
        if at == "ManagedServiceIdentity":
            if not lit(lp.get("aadResourceId")):
                raise _Stub("REST managed identity authentication names no aadResourceId")
            self.uses_identity = True
            if lp.get("credential"):
                self.notes.append(f"{a.name}: the REST linked service's user-assigned managed identity is azure-identity's DefaultAzureCredential with the identity's client id "
                                  f"from {base}_MI_CLIENT_ID (the export names its credential, not its client id), with a token for {lp['aadResourceId']}")
                return f"{{'type': 'MSI', 'resource': {lp['aadResourceId']!r}, 'client_id_env': {base + '_MI_CLIENT_ID'!r}}}"
            self.notes.append(f"{a.name}: the REST linked service's managed identity is azure-identity's DefaultAzureCredential (the managed identity on Azure, else "
                              f"AZURE_CLIENT_ID / AZURE_TENANT_ID / AZURE_CLIENT_SECRET), with a token for {lp['aadResourceId']}")
            return f"{{'type': 'MSI', 'resource': {lp['aadResourceId']!r}}}"
        if at == "OAuth2ClientCredential":
            if not lit(lp.get("tokenEndpoint")):
                raise _Stub("REST OAuth2 client credential authentication names no literal tokenEndpoint")
            if lp.get("scope") is not None and not lit(lp.get("scope")) or lp.get("resource") is not None and not lit(lp.get("resource")):
                raise _Stub("REST OAuth2 scope or resource is not a literal")
            self.used_secrets.append((ls.name, base + "_CLIENT_SECRET", "clientSecret"))
            cid = f"'client_id': {lp['clientId']!r}" if lit(lp.get("clientId")) else f"'client_id_env': {base + '_CLIENT_ID'!r}"
            extra = "".join(f", {k!r}: {lp[k]!r}" for k in ("scope", "resource") if lit(lp.get(k)))
            self.notes.append(f"{a.name}: the REST linked service's OAuth2 client credentials: a token from {lp['tokenEndpoint']} (client id and secret in the form body), "
                              f"its secret read from {base}_CLIENT_SECRET (or Key Vault, when ADF keeps it there)")
            return f"{{'type': 'OAuth2ClientCredential', 'token_url': {lp['tokenEndpoint']!r}, {cid}, 'secret_env': {base + '_CLIENT_SECRET'!r}{extra}}}"
        self.web_auth.append(a.name)
        raise _Stub(f"REST authentication {at} is not carried over (Basic, AadServicePrincipal with a secret or certificate, OAuth2ClientCredential and ManagedServiceIdentity are)")

    def _synapse_notebook(self, a: Activity, tp: dict) -> list[str]:
        """A Synapse notebook run when the pipeline cannot be split around AzureSynapseComponent (a notebook name with spaces, expression parameters, a
        Failed dependency): the same Synapse calls the component makes (run_notebook.begin_create_run, then get_status until a final state), in the
        pipeline's own run, through azure-synapse-artifacts and azure-identity."""
        ref = tp.get("notebook") if isinstance(tp.get("notebook"), dict) else {}
        name = ref.get("referenceName")
        if not name:
            raise _Stub("the activity names no notebook")
        from .split import _synapse_ws
        ws = _synapse_ws(self.f, a)
        if not ws:
            raise _Stub("the Synapse workspace is not known (no AzureSynapseArtifacts linked service endpoint and no workspace in the export)")
        items = []
        for k, v in (tp.get("parameters") or {}).items():
            val, typ = (v.get("value"), str(v.get("type") or "string").lower()) if isinstance(v, dict) and "value" in v else (v, "string")
            fn = _ADF_TYPES.get(typ)
            items.append(f"{k!r}: ({typ!r}, fx.{fn}({self._tr(val)}))" if fn else f"{k!r}: ({typ!r}, {self._tr(val)})")
        extra = [k for k in ("sparkPool", "executorSize", "driverSize", "numExecutors", "conf", "configurationType", "targetSparkConfiguration", "sparkConfig")
                 if tp.get(k) and not (isinstance(tp.get(k), dict) and all(v is None for v in tp[k].values()))]
        if extra:
            self.notes.append(f"{a.name}: not carried over: {', '.join(extra)} (the notebook runs on the pool and session settings it was saved with)")
        self.uses_synapse = True
        self.notes.append(f"{a.name}: the notebook runs inline in workspace {ws} through azure-synapse-artifacts (AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET or "
                          "DefaultAzureCredential); its exit value is output.status.Output.result.exitValue when the run reports one")
        timeout = _dur_seconds((a.policy or {}).get("timeout"), 3600)
        return [f"return adf_synapse_notebook(ctx, {a.name!r}, {ws!r}, {self._tr(name)}, {{{', '.join(items)}}}, {min(timeout, 86400)})"]

    def _fabric_item(self, a: Activity, tp: dict) -> list[str]:
        """A Fabric item run (notebook, Dataflow Gen2 refresh, Spark job definition, pipeline in another workspace) through the registry's
        FabricWorkspaceResource. In a git export the id is a logicalId, which is not the id of any deployed item, so an item that is in the export is
        looked up by its display name in the target workspace when the activity runs (FABRIC_ITEM_<NAME> overrides the lookup with an id)."""
        t = a.type
        key, run_type, lookup = {"TridentNotebook": ("notebookId", "Notebook", "Notebook"), "RefreshDataflow": ("dataflowId", "Dataflow", "Dataflow"),
                                 "FabricSparkJobDefinition": ("sparkJobDefinitionId", "SparkJobDefinition", "SparkJobDefinition"),
                                 "InvokePipeline": ("pipelineId", "DataPipeline", "DataPipeline"), "InvokeCopyJob": ("copyJobId", "CopyJob", "CopyJob")}[t]
        iid = tp.get(key)
        if not iid:
            raise _Stub(f"the activity names no {key}")
        if t == "InvokePipeline" and str(tp.get("operationType", "InvokeFabricPipeline")) != "InvokeFabricPipeline":
            raise _Stub(f"invoke operation {tp.get('operationType')!r}: only a Fabric pipeline is translated (an ADF or Synapse pipeline through a connection is not)")
        exec_data = []
        if t == "FabricSparkJobDefinition":
            # registry 0.10.232 (templates #195): FabricWorkspaceResource.trigger_item_run sends a Spark job definition's overrides as the run's
            # executionData (mainClass, commandLineArguments, environmentArtifactId, defaultLakehouseId); the rest has no executionData key
            over = [k for k in ("additionalLakehouses", "conf", "mainDefinitionFile", "additionalLibraryUris") if tp.get(k)]
            if over:
                raise _Stub(f"Spark job definition overrides ({', '.join(over)}) have no executionData key FabricWorkspaceResource sends; mainClass, "
                            "commandLineArguments, environment and defaultLakehouse are carried over")
            for adf_key, fab in (("mainClass", "mainClass"), ("commandLineArguments", "commandLineArguments"), ("environmentId", "environmentArtifactId"),
                                 ("environment", "environmentArtifactId"), ("defaultLakehouse", "defaultLakehouseId")):
                v = tp.get(adf_key)
                if v in (None, ""):
                    continue
                if isinstance(v, dict) and v.get("type") != "Expression":
                    raise _Stub(f"Spark job definition override {adf_key} is an object ({', '.join(sorted(v))}), not an id or an expression")
                exec_data.append(f"{fab!r}: {self._tr(v)}")
        if t == "RefreshDataflow" and tp.get("dataflowType") not in (None, "", "Dataflow-Gen2", "DataflowFabric"):
            raise _Stub(f"dataflow type {tp.get('dataflowType')!r}: only a Dataflow Gen2 refresh is translated")
        ws = tp.get("workspaceId")
        ws_code = "ctx.sys('datafactory')" if (not ws or ws == "00000000-0000-0000-0000-000000000000" or tp.get("sameWorkspace")) else self._tr(ws)
        params = tp.get("parameters") or {}
        items = []
        for k, v in params.items() if isinstance(params, dict) else []:
            val, typ = (v.get("value"), str(v.get("type", "string")).lower()) if isinstance(v, dict) and "value" in v else (v, "string")
            fn = _ADF_TYPES.get(typ)
            items.append(f"{k!r}: fx.{fn}({self._tr(val)})" if fn else f"{k!r}: {self._tr(val)}")
        if items and t == "FabricSparkJobDefinition":
            raise _Stub("a Spark job definition takes no parameters here")
        name = tp.get("itemName")
        self.uses_fabric = True
        if t == "TridentNotebook":
            self.notes.append(f"{a.name}: the notebook runs through the registry's FabricWorkspaceResource and the run's exit value is not available from the job API, so an expression reading output.result.exitValue fails on a real run")
        if exec_data:
            self.notes.append(f"{a.name}: the Spark job definition's overrides are sent as the run's executionData (FabricWorkspaceResource, registry 0.10.232); "
                              "the saved definition is not changed")
        if t == "InvokeCopyJob":
            self.notes.append(f"{a.name}: the Copy job runs as its own Fabric item (job type CopyJob) through FabricWorkspaceResource; its source and destination are "
                              "the item's own, not converted")
        if t == "InvokePipeline" and not tp.get("waitOnCompletion", True):
            self.notes.append(f"{a.name}: Fabric starts the pipeline without waiting; this waits for it to finish")
        if t == "RefreshDataflow" and tp.get("notifyOption") not in (None, "", "NoNotification"):
            self.notes.append(f"{a.name}: the refresh notification ({tp.get('notifyOption')}) is not sent")
        if name:
            self.notes.append(f"{a.name}: {lookup} {name!r} is looked up by display name in the workspace when the activity runs (the export holds a git logicalId)")
        timeout = _dur_seconds((a.policy or {}).get("timeout"), 1800)
        extra = (f", item_name={name!r}, lookup_type={lookup!r}" if name else "") + (f", execution_data={{{', '.join(exec_data)}}}" if exec_data else "")
        return [f"return adf_fabric_run(ctx, {a.name!r}, {run_type!r}, {self._tr(iid)}, {ws_code}, {{{', '.join(items)}}}, {min(timeout, 86400)}{extra})"]

    def _stub_reason(self, a: Activity) -> str:
        t, tp = a.type, a.props if isinstance(a.props, dict) else {}
        if t == "Copy":
            src = tp.get("source", {}).get("type", "?") if isinstance(tp.get("source"), dict) else "?"
            snk = tp.get("sink", {}).get("type", "?") if isinstance(tp.get("sink"), dict) else "?"
            ins = ", ".join(d.get("referenceName", "?") for d in a.inputs) or "none"
            outs = ", ".join(d.get("referenceName", "?") for d in a.outputs) or "none"
            return f"{src} -> {snk} (datasets in: {ins}; out: {outs})"
        if t == "ExecuteDataFlow":
            return f"data flow {((tp.get('dataflow') or {}).get('referenceName') or '?')!r}"
        if t == "ExecuteSSISPackage":
            return f"package {((tp.get('packageLocation') or {}).get('packagePath') or '?')!r}"
        if t == "DatabricksNotebook":
            return f"notebook {tp.get('notebookPath', '?')!r}"
        if t in STUB_HINT:
            return "no automatic translation"
        return "unknown activity type"

    def _storage(self, a: Activity, tp: dict) -> list[str]:
        lines: list[str] = []
        ds = self._ds(tp.get("dataset"), "ds", lines)
        url, env, fname = self._location(ds, "ds")
        st = tp.get("storeSettings") if isinstance(tp.get("storeSettings"), dict) else {}
        if a.type == "GetMetadata":
            if st.get("modifiedDatetimeStart") or st.get("modifiedDatetimeEnd"):
                raise _Stub("a modified-time filter on childItems is not translated")
            fields = tp.get("fieldList") or []
            names = [f if isinstance(f, str) else str(f) for f in fields]
            bad = [f for f in names if f.lower() not in ("exists", "itemname", "itemtype", "size", "lastmodified", "childitems", "columncount", "structure")]
            if bad:
                raise _Stub(f"metadata field(s) not translated: {', '.join(bad)} (exists, itemName, itemType, size, lastModified, childItems, columnCount and structure are)")
            if {f.lower() for f in names} & {"columncount", "structure"}:
                if ds.type not in ("DelimitedText", "Parquet", "Excel"):
                    raise _Stub(f"columnCount and structure are translated over delimited text, Parquet and Excel files, not {ds.type}")
                target = f"fx.concat({url}, '/', {fname})" if fname else url
                return lines + [f"return adf_get_metadata(ctx, {a.name!r}, {target}, {env!r}, {names!r}, fmt={ds.type!r}, opts={self._opts(ds)})"]
            target = f"fx.concat({url}, '/', {fname})" if fname else url
            return lines + [f"return adf_get_metadata(ctx, {a.name!r}, {target}, {env!r}, {names!r})"]
        if a.type == "Delete":
            if st.get("wildcardFolderPath"):
                raise _Stub("the Delete activity does not support wildcard folder paths (the documentation says so)")
            del_kw, _ = self._store_kwargs(st)
            if tp.get("enableLogging"):
                self.notes.append(f"{a.name}: Delete logging (enableLogging) is not reproduced")
            wild = self._tr(st["wildcardFileName"]) if st.get("wildcardFileName") else (fname or "''")
            self.notes.append(f"{a.name}: a path that does not exist fails the Delete here; check ADF's behavior for a missing path")
            return lines + [f"return adf_delete(ctx, {a.name!r}, {url}, {env!r}, {bool(st.get('recursive', False))}, {wild}{del_kw})"]
        target = f"fx.concat({url}, '/', {fname})" if fname else url
        timeout = _dur_seconds(tp.get("timeout"), 12 * 3600)
        return lines + [f"return adf_validate(ctx, {a.name!r}, {target}, {env!r}, {timeout}, {int(tp.get('sleep', 10))}, "
                        f"{tp.get('minimumSize')!r}, {tp.get('childItems')!r})"]

    def _lookup_file(self, a: Activity, tp: dict, src: dict) -> list[str]:
        lines: list[str] = []
        ds = self._ds(tp.get("dataset"), "ds", lines)
        fmt = str(src.get("type"))[:-6]
        if ds.type != fmt:
            raise _Stub(f"dataset type {ds.type} does not match the {fmt} source")
        ss = self._store_settings(src, "source")
        lk_kw, _ = self._store_kwargs(ss)
        url, env, fname = self._location(ds, "ds", root_only=bool(ss.get("wildcardFolderPath") or ss.get("prefix")))
        wild = self._tr(ss["wildcardFileName"]) if ss.get("wildcardFileName") else (fname or "''")
        wf = self._tr(ss["wildcardFolderPath"]) if ss.get("wildcardFolderPath") else "''"
        kw = ""
        if fmt == "DelimitedText":
            kw = (f", delimiter={ds.props.get('columnDelimiter', ',')!r}, quote={ds.props.get('quoteChar', chr(34))!r}, header={bool(ds.props.get('firstRowAsHeader', False))}, "
                  f"encoding={str(ds.props.get('encodingName', 'UTF-8')).lower()!r}")
        return lines + [f"return adf_lookup_file(ctx, {a.name!r}, {url}, {env!r}, {fmt!r}, {bool(tp.get('firstRowOnly', True))}, "
                        f"{bool(ss.get('recursive', False))}, {wild}, {wf}{kw}{lk_kw})"]

    def _lookup(self, a: Activity, tp: dict) -> list[str]:
        src = tp.get("source")
        if isinstance(src, dict) and src.get("type") in ("DelimitedTextSource", "JsonSource"):
            return self._lookup_file(a, tp, src)
        if not isinstance(src, dict) or src.get("type") not in SQL_SOURCES:
            raise _Stub(f"Lookup over {src.get('type') if isinstance(src, dict) else 'a deploy-time source'} is not translated (SQL sources only)")
        dref = tp.get("dataset") or {}
        ds = self.f.datasets.get(dref.get("referenceName", ""))
        if ds is None:
            raise _Stub(f"dataset {dref.get('referenceName')!r} is not in the export")
        env = self._conn(ds.linked_service, a)
        lines = []
        dsvar = ""
        if dref.get("parameters"):
            dsvar = "ds"
            lines.append("ds = " + self._tr(dref["parameters"]))
        if source_query(src):
            q = self._tr(source_query(src), dsvar)
        elif src.get("sqlReaderStoredProcedureName"):
            name = src["sqlReaderStoredProcedureName"]
            if not isinstance(name, str) or not re.fullmatch(r"[\w.\[\]]+", name):
                raise _Stub("the stored procedure name is not a plain literal")
            ps = src.get("storedProcedureParameters") or {}
            if not isinstance(ps, dict) or not all(_pyid(k) for k in ps):
                raise _Stub("a stored procedure parameter name is not a plain identifier")
            call = f"EXEC {name} " + ", ".join(f"@{k} = :{k}" for k in ps)
            vals = "{" + ", ".join(f"{k!r}: {self._tr((v or {}).get('value') if isinstance(v, dict) else v, dsvar)}" for k, v in ps.items()) + "}"
            first = tp.get("firstRowOnly", True)
            return lines + [f"return adf_sql(ctx, {a.name!r}, {env!r}, {call.strip()!r}, {vals}, {'first' if first else 'all'!r}, lookup=True)"]
        else:
            tbl = self._tbl(ds, dsvar)
            if not tbl:
                raise _Stub("the dataset names no table and the Lookup has no query")
            q = f"fx.concat('SELECT * FROM ', {tbl})"
        first = tp.get("firstRowOnly", True)
        return lines + [f"return adf_sql(ctx, {a.name!r}, {env!r}, {q}, None, {'first' if first else 'all'!r}, lookup=True)"]


def _py_default(t: str, v):
    t = (t or "String").lower()
    if t in ("array", "object"):
        return json.dumps(v if v is not None else ([] if t == "array" else {}))
    if t == "int":
        return int(v) if isinstance(v, (int, float)) else 0
    if t == "float":
        return float(v) if isinstance(v, (int, float)) else 0.0
    if t == "bool":
        return bool(v) if isinstance(v, bool) else False
    return v if isinstance(v, str) else ""


def _py_type(t: str) -> str:
    return {"int": "int", "float": "float", "bool": "bool"}.get((t or "String").lower(), "str")


def convert(factory: Factory, pkg: str = "adf_migrated") -> Result:
    items: list[Item] = []
    code: list[str] = []
    meta: dict = {"pipelines": {}, "triggers": {}}
    taken: set[str] = set()

    # triggers, grouped by pipeline
    by_pipe: dict[str, list[tuple[Trigger, dict]]] = {}
    for t in factory.triggers.values():
        for ref in t.pipelines:
            by_pipe.setdefault(ref["name"], []).append((t, ref))
    called = {(a.props.get("pipeline") or {}).get("referenceName") for p in factory.pipelines.values() for a in _walk(p.activities)
              if a.type == "ExecutePipeline" and isinstance(a.props, dict)}

    sched_code: list[str] = []
    defs_names: list[str] = []
    sched_names: list[str] = []
    job_names: list[str] = []
    ssis_pkgs: dict[str, dict] = {}                    # qualified name -> declared package
    syn_ws: dict[str, dict] = {}                       # workspace -> {"notebooks": {name: deps}, "jobs": {name: deps}}
    sql_copies: list[dict] = []
    adls_copies: list[dict] = []                       # delimited text in blob or ADLS to SQL, as ADLSToDatabaseAssetComponent
    file_copies: list[dict] = []                       # same-format blob or ADLS file copies, as CloudStorageCopyAssetComponent
    sql_files: list[dict] = []                         # SQL to one Parquet file, as SqlToFileAssetComponent
    deletes: list[dict] = []                           # Delete over blob or ADLS Gen2, as FsspecDeleteAssetComponent
    rest_calls: list[dict] = []                        # REST to a JSON file on a file server, as RestApiIngestionComponent (0.10.229)
    http_downloads: list[dict] = []                    # an HTTP file copied byte for byte to blob / ADLS Gen2, as HttpFileDownloadAssetComponent (0.10.232)
    dyn_upserts: list[dict] = []                       # SQL to Dynamics / Dataverse, as DynamicsCrmRecordUpsertComponent (0.10.230)
    dyn_resources: dict[str, dict] = {}                # its DynamicsCrmResourceComponent, one per Dynamics linked service
    reg_comps: list[tuple[dict, dict]] = []            # split.py's "registry" kind (0.10.232 / 0.10.234): (spec, attrs) per activity
    reg_resources: dict[str, tuple[str, dict]] = {}    # their resources (salesforce_resource), one per linked service
    validations: list[dict] = []                       # Validation over blob or ADLS Gen2, as WaitUntilAssetComponent
    blob_sensors: list[dict] = []                      # BlobEventsTrigger, as ADLSMonitorSensorComponent
    event_sensors: list[dict] = []                     # CustomEventsTrigger, as EventGridSensorComponent
    livy_batches: list[dict] = []                      # HDInsightSpark on an existing cluster, as SparkLivyBatchAssetComponent
    scripts: list[dict] = []                           # Script activities whose output nothing reads, as SqlAssetComponent
    flow_comps: list[dict] = []
    sprocs: dict[str, dict] = {}                       # linked service name -> {env, procs: {'schema.procedure': the declared procedure}} (one component instance per linked service)
    split_shared: dict = {}                            # what the split's eligibility checks share across pipelines (see split._sproc)
    pbi_comps: list[tuple[str, dict]] = []
    fabric_ws: dict[str, dict] = {}                    # workspace id (or '' for the current workspace) -> declared notebooks

    def keystr(k: list[str]) -> str:
        return "/".join(k)

    from . import datasets as dsets
    ds_writers: dict[str, list[str]] = {}              # dataset key -> the python assets that write it
    ds_info: dict[str, tuple[list[str], str, bool]] = {}   # dataset key -> (key parts, dataset name, read through an expression)
    ds_comp_writers: dict[str, list[str]] = {}         # dataset key -> registry component assets that write it
    py_units: list[dict] = []                          # python assets: {nm, pipeline, deps, reads, expected}
    resources: dict[str, str] = {}                     # resource key -> constructor code
    pipe_items: dict[str, Item] = {}
    ds_notes: list[str] = []                           # facts about the dataset graph (not translation differences: they do not change a pipeline's status)

    pipe_chunks: list[tuple[str, str, int, int, int, int]] = []     # (pipeline, folder, code start, code end, schedule code start, end)
    comp_home: dict[str, str] = {}                     # component asset key -> the folder of the pipeline it belongs to
    for p in factory.pipelines.values():
        g = PipeGen(factory, p)
        asset = slug(p.name)
        while asset in taken:
            asset += "_"
        taken.add(asset)
        c0, s0 = len(code), len(sched_code)
        g.slug = slug(p.name)

        # parameters, variables
        types, unresolved, defaults_all = {}, [], {}
        for name, spec in p.parameters.items():
            spec = spec if isinstance(spec, dict) else {}
            types[name] = spec.get("type", "String")
            if spec.get("defaultValue") is None:
                unresolved.append(name)
            defaults_all[name] = _py_default(types[name], spec.get("defaultValue"))
        variables = {n: ((v or {}).get("defaultValue") if (v or {}).get("defaultValue") is not None
                         else ([] if str((v or {}).get("type", "")).lower() == "array" else False if str((v or {}).get("type", "")).lower() == "bool" else ""))
                     for n, v in p.variables.items()}

        # tumbling window partitions
        part_def, sched_for_asset, trig_notes = "", [], []
        tw = [(t, r) for t, r in by_pipe.get(p.name, []) if t.type == "TumblingWindowTrigger"]
        trigger_expr_params = {}
        window_retry = ""
        tw_cron = None
        tw_sched, tw_limit, tw_deps = None, None, []
        if tw:
            t, ref = tw[0]
            cron, tn = window_cron(t.props)
            if cron:
                start = str(t.props.get("startTime", "2024-01-01T00:00:00Z")).replace("Z", "")[:16] + ":00"
                end = str(t.props.get("endTime", "")).replace("Z", "")[:19]
                tw_cron = cron
                part_def = f"PD_{asset} = dg.TimeWindowPartitionsDefinition(cron_schedule={cron!r}, start={start!r}, fmt='%Y-%m-%dT%H:%M:%S'" + (f", end={end!r})" if end else ")")
                trigger_expr_params = ref.get("parameters") or {}
                tw_sched, tw_limit, tw_deps, wn = window_settings(t, cron)
                tn += wn
                meta["triggers"][t.name] = {"cron": cron, "partitioned": asset, "period": window_period(t.props), "first": start[:19]}
                rp = t.props.get("retryPolicy") or {}
                if isinstance(rp, dict) and int(rp.get("count") or 0) > 0:
                    window_retry = f"dg.RetryPolicy(max_retries={int(rp['count'])}, delay={max(30, int(rp.get('intervalInSeconds') or 30))})"
                tn.append("ADF runs every window from startTime up to now when the trigger starts (a backfill, oldest first); Dagster creates the latest window's run only, so launch a "
                          "backfill of the partitions for the history")
                meta["triggers"][t.name]["notes"] = list(tn)
            else:
                meta["triggers"][t.name] = {"cron": None, "partitioned": ""}
            trig_notes += [f"trigger {t.name}: {x}" for x in tn]
        has_part = bool(part_def)

        # split around the activities a registry component runs
        nodes, hints, comps = plan_split(factory, p, g._order(p.activities), asset, called=p.name in called, partitioned=has_part, shared=split_shared)
        g.hints = hints
        keys_of: dict[int, list[str]] = {}
        units: list[dict] = []                         # this pipeline's assets, in dependency order
        if nodes is None:
            units.append({"kind": "python", "name": asset, "acts": p.activities, "label": "main", "deps": [], "key": [asset]})
        else:
            nseg = sum(1 for n in nodes if n.kind == "segment")
            segno = 0
            for i, n in enumerate(nodes):
                if n.kind == "segment":
                    segno += 1
                    nm = asset if nseg == 1 else f"{asset}__part{segno}"
                    units.append({"kind": "python", "name": nm, "acts": n.acts, "label": f"main{segno}", "node": i, "key": [nm]})
                else:
                    units.append({"kind": "component", "comp": n.comp, "node": i, "key": n.comp.key, "acts": n.acts})
            for u in units:
                keys_of[u["node"]] = [u["key"], *(u["comp"].extra_keys if u["kind"] == "component" else [])]
            for u in units:
                u["deps"] = [k for j in nodes[u["node"]].deps for k in keys_of[j]]

        act_assets = {x.name: keystr(u["key"]) for u in units for x in u["acts"]}      # top-level activity -> the asset that runs it (the rewrite route's equivalence reads it)
        asset_keys: list[list[str]] = []
        ops_configs: dict[str, dict] = {}               # python asset -> {param: field}
        unit_assets: list[dict] = []                    # for gate 3: {asset key string, deps strings}
        for u in units:
            if u["kind"] == "component":
                c = u["comp"]
                comp_home[keystr(c.key)] = asset
                for r in dsets.usage(factory, u["acts"]).writes:
                    ds_info.setdefault(keystr(r.key), (r.key, r.dataset, r.dynamic))
                    ds_comp_writers.setdefault(keystr(r.key), []).append(keystr(c.key))
                g.total += 1
                g.notes += [f"{c.activity}: {x}" for x in c.notes]
                for ls_name in c.used_ls:
                    g.used_ls.add(ls_name)
                dep_strs = [keystr(k) for k in u["deps"]]
                if c.kind == "ssis":
                    q = "/".join([c.spec["folder"], c.spec["project"], c.spec["package"]])
                    e = ssis_pkgs.setdefault(q, {"folder_name": c.spec["folder"], "project_name": c.spec["project"], "package_name": c.spec["package"],
                                                 "key": c.key, "deps": [], "params": c.spec["params"]})
                    if e["params"] != c.spec["params"]:
                        g.notes.append(f"{c.activity}: the package also runs elsewhere with different parameters; one asset stands for both and the first parameters are used")
                    e["deps"] += [d for d in dep_strs if d not in e["deps"]]
                elif c.kind in ("synapse_notebook", "synapse_spark"):
                    ws = c.spec["workspace"]
                    bucket = syn_ws.setdefault(ws, {"notebooks": {}, "jobs": {}, "linked_service": c.spec["linked_service"]})
                    d = bucket["notebooks" if c.kind == "synapse_notebook" else "jobs"].setdefault(c.spec["name"], [])
                    d += [x for x in dep_strs if x not in d]
                    bucket.setdefault("keys", {})[(c.kind, c.spec["name"])] = c.spec.get("asset_key")
                    if c.spec.get("params"):
                        prev = bucket.setdefault("params" if c.kind == "synapse_notebook" else "job_params", {}).setdefault(c.spec["name"], c.spec["params"])
                        if prev != c.spec["params"]:
                            g.notes.append(f"{c.activity}: {c.spec['name']!r} also runs elsewhere with other "
                                           f"{'parameters' if c.kind == 'synapse_notebook' else 'overrides'}; one asset stands for both and the first are used")
                elif c.kind == "fabric_notebook":
                    bucket = fabric_ws.setdefault(c.spec["workspace"], {"notebooks": {}})
                    e = bucket["notebooks"].setdefault(c.spec["name"], {"id": c.spec["id"], "params": c.spec["params"], "deps": []})
                    e["deps"] += [x for x in dep_strs if x not in e["deps"]]
                elif c.kind == "pbi_refresh":
                    attrs = {"asset_key": keystr(c.key), **c.spec["attrs"], "group_name": "adf_fabric"}
                    env_slug = c.spec["slug"].upper()
                    # a literal id from the export, else an env var read at run time (registry 0.10.234, templates #232)
                    attrs.update({"workspace_id": c.spec["workspace_id"]} if c.spec.get("workspace_id") else {"workspace_id_env_var": "PBI_WORKSPACE_ID"})
                    attrs.update({"dataset_id": c.spec["dataset_id"]} if c.spec.get("dataset_id") else {"dataset_id_env_var": "PBI_DATASET_ID_" + env_slug})
                    attrs.update({"tenant_id_env_var": "AZURE_TENANT_ID", "client_id_env_var": "AZURE_CLIENT_ID", "client_secret_env_var": "AZURE_CLIENT_SECRET"})
                    if dep_strs:
                        attrs["deps"] = dep_strs
                    pbi_comps.append((c.spec["slug"], attrs))
                elif c.kind == "sproc":
                    qn = f"{c.spec['schema']}.{c.spec['procedure']}"
                    split_shared.setdefault("sprocs", {})[qn] = (c.spec["ls"], c.spec["params"])
                    inst = sprocs.setdefault(c.spec["ls"], {"env": c.spec["env"], "procs": {}})
                    e = inst["procs"].setdefault(qn, {"schema": c.spec["schema"], "procedure": c.spec["procedure"], "key": keystr(c.key), "params": c.spec["params"], "deps": []})
                    e["deps"] += [d for d in dep_strs if d not in e["deps"]]
                elif c.kind == "warehouse_flow":
                    attrs = dict(c.spec["attrs"])
                    attrs["group_name"] = "adf"
                    if dep_strs:
                        attrs["deps"] = dep_strs
                    flow_comps.append(attrs)
                    g.used_flows.add(c.spec["flow"])
                    g.flow_components.add(c.spec["flow"])
                elif c.kind == "adls_copy":
                    attrs = dict(c.spec["attrs"])
                    attrs.update({"asset_name": keystr(c.key), "group_name": "adf"})
                    if dep_strs:
                        attrs["deps"] = dep_strs
                    adls_copies.append(attrs)
                elif c.kind in ("delete", "validate", "livy", "rest", "dynamics", "http_download"):
                    attrs = dict(c.spec["attrs"])
                    attrs.update({"asset_name": keystr(c.key), "group_name": "adf"})
                    if dep_strs:
                        attrs["deps"] = dep_strs
                    {"delete": deletes, "validate": validations, "livy": livy_batches, "rest": rest_calls, "dynamics": dyn_upserts, "http_download": http_downloads}[c.kind].append(attrs)
                    if c.kind == "dynamics":
                        dyn_resources[c.spec["resource"]["resource_key"]] = c.spec["resource"]
                elif c.kind == "registry":
                    attrs = dict(c.spec["attrs"])
                    attrs.update({c.spec["key_field"]: keystr(c.key), "group_name": "adf"})
                    if dep_strs:
                        attrs["deps"] = dep_strs
                    reg_comps.append((c.spec, attrs))
                    reg_resources.update(c.spec.get("resources") or {})
                elif c.kind == "script":
                    attrs = dict(c.spec["attrs"])
                    attrs.update({"asset_key": keystr(c.key), "group_name": "adf"})
                    if dep_strs:
                        attrs["deps"] = dep_strs
                    scripts.append(attrs)
                elif c.kind in ("file_copy", "sql_file"):
                    attrs = dict(c.spec["attrs"])
                    attrs.update({"asset_key": keystr(c.key), "group_name": "adf"})
                    if dep_strs:
                        attrs["deps"] = dep_strs
                    (file_copies if c.kind == "file_copy" else sql_files).append(attrs)
                else:
                    attrs = dict(c.spec["attrs"])
                    attrs["group_name"] = "adf"
                    if dep_strs:
                        attrs["deps"] = dep_strs
                    sql_copies.append(attrs)
                for k in [c.key, *c.extra_keys]:
                    asset_keys.append(k)
                    unit_assets.append({"asset": keystr(k), "deps": sorted(dep_strs)})
                continue

            nm = u["name"]
            top = g._scope_acts(u["acts"], u["label"])
            text = json.dumps([a.props for a in u["acts"]], default=str)
            used = [n for n in p.parameters if nodes is None or re.search(r"parameters\.%s\b|parameters\['%s'\]" % (re.escape(n), re.escape(n)), text)]
            cls = "".join(w.capitalize() for w in nm.split("_")).strip() + "Config"
            if not cls[0].isalpha():
                cls = "P" + cls
            fields, mapping = [], {}
            for name in used:
                fld = slug(name)
                if not _pyid(fld) or fld in ("self", "config"):
                    fld = "p_" + fld
                mapping[name] = fld
                fields.append(f"    {fld}: {_py_type(types[name])} = {defaults_all[name]!r}")
            ops_configs[nm] = mapping
            if has_part and nodes is None:
                code.append(part_def + "\n")
            body_params = ", ".join(f"{k!r}: config.{v}" for k, v in mapping.items())
            kinds = "{'python'}"
            asset_args = [f"name={nm!r}", f"group_name={slug(p.folder) if p.folder else 'adf'!r}", f"description={(p.description or '').strip()[:300]!r}", f"kinds={kinds}"]
            tags = {("adf/" + slug(a))[:63]: "" for a in p.annotations if slug(a)}
            if tags:
                asset_args.append(f"tags={tags!r}")                # ADF annotations, filterable in the asset catalog
            if has_part and nodes is None:
                asset_args.append(f"partitions_def=PD_{asset}")
                if window_retry:
                    asset_args.append(f"retry_policy={window_retry}")
            limits = [x for x in (p.concurrency if isinstance(p.concurrency, int) and p.concurrency >= 1 else None, tw_limit) if x]
            if limits:
                if nodes is None:
                    lim = min(limits)
                    why = " and ".join(([f"concurrency {p.concurrency}"] if p.concurrency in limits else []) +
                                       ([f"tumbling window maxConcurrency {tw_limit}"] if tw_limit else []))
                    asset_args.append(f"pool={'adf_' + nm!r}")
                    trig_notes.append(f"{why}: the asset runs in pool adf_{nm}; set its limit to {lim} "
                                      f"(`dagster instance concurrency set adf_{nm} {lim}`, or Deployment > Concurrency in Dagster+). "
                                      "ADF queues the extra runs; Dagster starts them and holds the step until the pool has a free slot")
                else:
                    trig_notes.append(f"concurrency {min(limits)} is not applied: the pipeline was split into several assets; "
                                      "limit its runs with a run tag concurrency limit if overlapping runs matter")
            asset_args.append(f"deps=__ADF_DEPS_{nm}__$")
            asset_args.append(f"freshness_policy=__ADF_FRESH_{asset}__$")
            asset_args.append(f"automation_condition=__ADF_AUTO_{nm}__$")
            use = dsets.usage(factory, u["acts"])
            # kinds: the stores the asset reads and writes (sqlserver, azure, snowflake, ...), then python; Dagster shows at most three
            store = list(dict.fromkeys(k for r in use.reads + use.writes for k in dsets.kinds(factory, r.dataset)[:1] if k in set(dsets.LS_KIND.values())))
            ki = next(i for i, a in enumerate(asset_args) if a.startswith("kinds="))
            asset_args[ki] = f"kinds={set(store[:2] + ['python'])!r}"
            writes: dict[str, list[str]] = {}           # dataset key -> the activities of this asset that write it
            for r in use.writes:
                k = keystr(r.key)
                ds_info.setdefault(k, (r.key, r.dataset, r.dynamic))
                ds_writers.setdefault(k, [])
                if nm not in ds_writers[k]:
                    ds_writers[k].append(nm)
                writes.setdefault(k, [])
                if r.activity not in writes[k]:
                    writes[k].append(r.activity)
            reads = []
            for r in use.reads:
                k = keystr(r.key)
                ds_info.setdefault(k, (r.key, r.dataset, r.dynamic))
                if k not in writes and k not in reads:
                    reads.append(k)
            conns = {}
            vaults: dict[str, tuple] = {}
            for ls_name in sorted(g.used_ls):
                rk = "adf_" + slug(ls_name)
                kvr = _kv_ref(factory, ls_name, "connectionString")
                if kvr:
                    # ADF keeps the connection string in Key Vault: read from the vault (and turned into a SQLAlchemy URL) when the variable is not set
                    vaults[ls_env(ls_name)] = (kvr[0], kvr[1], (dsets.LS_KIND.get(factory.linked_services[ls_name].type) or ""))
                    resources.setdefault(kvr[0], kvr[2])
                    resources.setdefault(rk, f"adf_resource(AdfSqlConnection, {ls_env(ls_name)!r}, optional=True)")
                else:
                    resources.setdefault(rk, f"adf_resource(AdfSqlConnection, {ls_env(ls_name)!r})")
                conns[ls_env(ls_name)] = f"context.resources.{rk}.url"
            for ls_name, proto in sorted(g.used_fs.items()):
                if proto == "file":
                    continue
                env = "ADF_FS_" + re.sub(r"\W", "_", ls_name).upper()
                rk = "adf_" + slug(ls_name)
                resources.setdefault(rk, f"adf_resource(AdfStorageConnection, {env!r})")
                conns[env] = f"context.resources.{rk}.storage_options"
            # the secrets other linked services authenticate with: an Azure Function key, a Databricks token. One ADF keeps in Key Vault is read from the
            # vault (the Key Vault linked service as a resource) unless its environment variable is set; any other is a resource bound to the variable
            secrets = [(n, "ADF_FUNCTIONKEY_" + re.sub(r"\W", "_", n).upper(), "functionKey") for n in sorted(g.used_fn)]
            secrets += sorted(set(g.used_secrets))
            secrets += [(n, "DATABRICKS_TOKEN", "accessToken") for n in sorted(g.used_dbx)
                        if factory.linked_services.get(n) is not None and "accessToken" in factory.linked_services[n].props]
            for ls_name, env, prop in secrets:
                kvr = _kv_ref(factory, ls_name, prop)
                if kvr:
                    resources.setdefault(kvr[0], kvr[2])
                    vaults[env] = (kvr[0], kvr[1])
                else:
                    rk = "adf_" + slug(ls_name)
                    if rk in resources and resources[rk] != f"adf_resource(AdfSecretConnection, {env!r})":
                        rk += "_" + slug(prop)          # a second secret of the same linked service (a certificate and its password)
                    resources.setdefault(rk, f"adf_resource(AdfSecretConnection, {env!r})")
                    conns[env] = f"context.resources.{rk}.value"
            use_conns = ("    use_connections({" + ", ".join(f"{e!r}: {v}" for e, v in conns.items()) + "})\n") if conns else ""
            if vaults:
                use_conns += "    use_key_vault({" + ", ".join(f"{e!r}: (context.resources.{v[0]}, " + ", ".join(repr(x) for x in v[1:]) + ")" for e, v in vaults.items()) + "})\n"
            if conns or vaults:
                keys_ = list(dict.fromkeys([v.split(".")[2] for v in conns.values()] + [v[0] for v in vaults.values()]))
                asset_args.append("required_resource_keys={" + ", ".join(repr(k) for k in keys_) + "}")
            code.extend(g.defs)
            g.defs.clear()
            code.append(f"class {cls}(dg.Config):\n" + ("\n".join(fields) if fields else "    pass") + "\n")
            trig_apply = ""
            gl = ", globals_=ADF_GLOBALS" if factory.global_parameters else ""
            if has_part and trigger_expr_params and nodes is None:
                try:
                    over = ", ".join(f"{k!r}: {translate(v)}" for k, v in trigger_expr_params.items() if k in mapping)
                    trig_apply = f"    if trigger:\n        ctx = Ctx({p.name!r}, {{}}, {{}}, {{}}, trigger=trigger{gl})\n        params.update({{{over}}})\n"
                except Untranslatable as e:
                    trig_notes.append(f"trigger parameters not translated: {e}")
            dflt = {k: defaults_all[k] for k in used}
            code.append(f"_DEFAULTS_{nm} = {dflt!r}\n")
            code.append(
                f"def run_{nm}(params=None, *, trigger=None, log=print, parent=None):\n"
                f"    ctx = Ctx({p.name!r}, {{**_DEFAULTS_{nm}, **(params or {{}})}}, {types!r}, {variables!r}, log=log, trigger=trigger, parent=parent{gl})\n"
                f"    {top}(ctx, None)\n    return ctx\n")
            head = (f"    params = {{{body_params}}}\n"
                    f"    trigger = window_trigger({p.name!r}, context) if context.has_partition_key else schedule_trigger({p.name!r}, context)\n"
                    f"{trig_apply}{use_conns}" + (f"__ADF_TWGATE_{nm}__$" if tw_deps and has_part and nodes is None else ""))
            copy_checks = {}
            for a in dsets._walk(u["acts"]):
                if a.type == "Copy" and not a.inactive:
                    copy_checks.setdefault(f"copy_{slug(a.name)}_moved_data", a.name)
            if copy_checks:
                asset_args.append("check_specs=[" + ", ".join(
                    f"dg.AssetCheckSpec({c!r}, asset={nm!r}, description={('Copy activity ' + a + ': warns when it ran and moved no rows (or no files)')!r})"
                    for c, a in copy_checks.items()) + "]")
            act_checks = {}
            for a in dsets._walk(u["acts"]):
                if a.inactive:
                    continue
                if a.type == "ExecuteDataFlow":
                    d_ = factory.data_flow_defs.get(((a.props if isinstance(a.props, dict) else {}).get("dataflow") or {}).get("referenceName")) or {}
                    from . import dflow as _dflow
                    ids = _dflow.assert_ids(d_.get("script") or "\n".join(d_.get("scriptLines") or []))
                    if ids:
                        act_checks.setdefault(f"dataflow_{slug(a.name)}_asserts", ("assert", a.name, [f"{n}: {i}" for n, xs in ids.items() for i in xs]))
                elif a.type == "Validation":
                    act_checks.setdefault(f"validation_{slug(a.name)}_found", ("validation", a.name, []))
            if act_checks:
                desc = {"assert": "Data flow {a}: every row met the Assert expectations (a failing row fails the run, as in ADF)",
                        "validation": "Validation {a}: what it waited for was there (it fails the run when it times out, as in ADF)"}
                spec = ", ".join(f"dg.AssetCheckSpec({c!r}, asset={nm!r}, description={desc[k].format(a=a)!r})" for c, (k, a, _) in act_checks.items())
                if copy_checks:
                    asset_args[-1] = asset_args[-1][:-1] + ", " + spec + "]"
                else:
                    asset_args.append("check_specs=[" + spec + "]")
            results = ([f"adf_copy_checks(ctx, {nm!r}, {copy_checks!r})"] if copy_checks else []) + ([f"adf_activity_checks(ctx, {nm!r}, {act_checks!r})"] if act_checks else [])
            ret = f"    return dg.MaterializeResult(metadata=adf_run_metadata(ctx)" + (f", check_results={' + '.join(results)}" if results else "") + ")\n"
            code.append(
                f"@dg.asset({', '.join(asset_args)})\n"
                f"def {nm}(context: dg.AssetExecutionContext, config: {cls}) -> dg.MaterializeResult:\n"
                f"{head}"
                f"    ctx = run_{nm}(params, trigger=trigger, log=context.log.info)\n"
                f"__ADF_OUT_{nm}__$" + ret)
            py_units.append({"nm": nm, "pipeline": p.name, "deps": [keystr(k) for k in u["deps"]], "dep_keys": {keystr(k): list(k) for k in u["deps"]},
                             "reads": reads, "writes": writes, "split": nodes is not None, "tw": tw_deps if has_part and nodes is None else [],
                             "tw_trigger": tw[0][0].name if tw else ""})
            defs_names.append(nm)
            asset_keys.append(u["key"])
            unit_assets.append({"asset": nm, "deps": sorted(keystr(k) for k in u["deps"])})
        if nodes is not None:
            g.notes.append("split into assets around "
                           + ", ".join(f"{n.comp.activity} ({keystr(n.comp.key)})" for n in nodes if n.kind == "component")
                           + "; the Python parts run as separate assets, and a run of the pipeline is a run of all of them")

        notes = list(p.notes) + g.notes
        select = "dg.AssetSelection.assets(" + ", ".join(f"dg.AssetKey({k!r})" for k in asset_keys) + ")"

        # schedules
        for t, ref in by_pipe.get(p.name, []):
            if t.type == "TumblingWindowTrigger":
                if meta["triggers"].get(t.name, {}).get("cron") and t is tw[0][0] and nodes is None:
                    job = f"{asset}_job"
                    sname = slug(t.name) if len(t.pipelines) == 1 else slug(t.name) + "__" + asset
                    if tw_sched:
                        dl = _signed_seconds(t.props.get("delay"))
                        sched_code.append(f"{job} = dg.define_asset_job({job!r}, selection=[{asset!r}])\n\n\n"
                                          f"@dg.schedule(name={sname!r}, cron_schedule={tw_sched!r}, job={job}, default_status=dg.DefaultScheduleStatus.STOPPED)\n"
                                          f"def {slug(t.name)}_schedule(context):\n"
                                          f"    # tumbling window delay {t.props.get('delay')}: each window runs {dl} seconds after it ends\n"
                                          f"    now = context.scheduled_execution_time or datetime.now(timezone.utc)\n"
                                          f"    window = PD_{asset}.get_prev_partition_window(now - timedelta(seconds={dl}))\n"
                                          f"    if window is None:\n        return dg.SkipReason('no window has ended yet')\n"
                                          f"    key = window.start.strftime('%Y-%m-%dT%H:%M:%S')\n"
                                          f"    return dg.RunRequest(run_key=key, partition_key=key)\n\n\n")
                    else:
                        sched_code.append(f"{job} = dg.define_asset_job({job!r}, selection=[{asset!r}])\n"
                                          f"{slug(t.name)}_schedule = dg.build_schedule_from_partitioned_job({job}, name={sname!r}, "
                                          f"default_status=dg.DefaultScheduleStatus.STOPPED)\n")
                    sched_names.append(f"{slug(t.name)}_schedule")
                    job_names.append(job)
                    sched_for_asset.append({"name": sname, "cron": tw_sched or meta["triggers"][t.name]["cron"]})
            elif t.type == "BlobEventsTrigger":
                nmx = slug(t.name) if len(t.pipelines) == 1 else f"{slug(t.name)}__{asset}"
                if has_part:
                    meta["triggers"].setdefault(t.name, {})["why"] = ["the pipeline is partitioned by a tumbling window trigger, which a file sensor cannot also start"]
                    continue
                attrs_, sn = blob_trigger_sensor(t, ref, p.parameters, types, ops_configs)
                if attrs_ is None:
                    meta["triggers"].setdefault(t.name, {})["why"] = sn
                    continue
                job = f"{nmx}_job"
                attrs_.update({"sensor_name": nmx, "job_name": job})
                sched_code.append(f"{job} = dg.define_asset_job({job!r}, selection={select})\n")
                job_names.append(job)
                blob_sensors.append(attrs_)
                meta["triggers"][t.name] = {"sensor": nmx, "notes": sn}
                trig_notes += [f"trigger {t.name}: {x}" for x in sn]
            elif t.type == "CustomEventsTrigger":
                nmx = slug(t.name) if len(t.pipelines) == 1 else f"{slug(t.name)}__{asset}"
                if has_part:
                    meta["triggers"].setdefault(t.name, {})["why"] = ["the pipeline is partitioned by a tumbling window trigger, which an event sensor cannot also start"]
                    continue
                attrs_, sn = custom_event_sensor(t, ref, p.parameters, types, ops_configs)
                if attrs_ is None:
                    meta["triggers"].setdefault(t.name, {})["why"] = sn
                    continue
                job = f"{nmx}_job"
                attrs_.update({"sensor_name": nmx, "job_name": job})
                sched_code.append(f"{job} = dg.define_asset_job({job!r}, selection={select})\n")
                job_names.append(job)
                event_sensors.append(attrs_)
                meta["triggers"][t.name] = {"event_sensor": nmx, "notes": sn}
                trig_notes += [f"trigger {t.name}: {x}" for x in sn]
            elif t.type == "ScheduleTrigger":
                cron, sn = recurrence_to_cron(t.props.get("recurrence") or {})
                if cron is None or has_part:
                    why = sn or ["the pipeline is partitioned by a tumbling window trigger, which cannot also take a plain schedule"]
                    meta["triggers"].setdefault(t.name, {"cron": None})["why"] = why
                    continue
                tzname = (t.props.get("recurrence") or {}).get("timeZone", "UTC")
                tz = WINDOWS_TZ.get(tzname)
                if tz is None:
                    sn = sn + [f"time zone {tzname!r} is not mapped; UTC used"]
                    tz = "UTC"
                lit = {k: v for k, v in (ref.get("parameters") or {}).items() if k in p.parameters and not is_dynamic(v)}
                dyn = [k for k, v in (ref.get("parameters") or {}).items() if is_dynamic(v)]
                if dyn:
                    sn.append(f"trigger parameters {', '.join(dyn)} use expressions and are not set by the schedule (they take the pipeline defaults)")
                ops = {}
                for nm, mapping in ops_configs.items():
                    cfg_ = {mapping[k]: _coerce(types.get(k), v) for k, v in lit.items() if k in mapping}
                    if cfg_:
                        ops[nm] = {"config": cfg_}
                rc = {"ops": ops} if ops else None
                nmx = slug(t.name) if len(t.pipelines) == 1 else f"{slug(t.name)}__{asset}"
                sched_code.append(f"{nmx}_schedule = dg.ScheduleDefinition(name={nmx!r}, target={select}, cron_schedule={cron!r}, "
                                  f"execution_timezone={tz!r}, default_status=dg.DefaultScheduleStatus.STOPPED"
                                  + (f", run_config={rc!r}" if rc else "") + ")\n")
                sched_names.append(f"{nmx}_schedule")
                sched_for_asset.append({"name": nmx, "cron": cron})
                meta["triggers"][t.name] = {"cron": cron, "notes": sn, "name": nmx}
                trig_notes += [f"trigger {t.name}: {x}" for x in sn]

        # freshness: the pipeline's assets are overdue when a run the schedule (or the tumbling window) should have made has not landed
        fresh = _freshness([x["cron"] for x in sched_for_asset if x.get("cron")] + ([tw_cron] if tw_cron else []))
        code[c0:] = [c.replace(f"__ADF_FRESH_{asset}__$", fresh or "None") for c in code[c0:]]
        if fresh:
            meta.setdefault("freshness", {})[p.name] = fresh

        # pipeline item
        stubs = len(g.stubs)
        if p.activities and stubs >= g.total and g.total > 0:
            status, caveat = UNMAPPED, "stub"
        elif stubs:
            status, caveat = REVIEW, "stub"
        elif notes or trig_notes:
            status, caveat = REVIEW, "degraded"
        else:
            status, caveat = CONVERTED, ""
        item_notes = [f"{t} '{n}': {r}" for t, n, r in g.stubs] + notes + trig_notes
        if not p.activities:
            item_notes.append("the pipeline has no activities")
        expected = {"schedules": sched_for_asset}
        if nodes is None:
            expected.update({"asset": asset, "deps": []})
        else:
            expected["assets"] = unit_assets
        items.append(Item("pipeline", p.name, "assets " + ", ".join(keystr(k) for k in asset_keys) if nodes is not None else f"asset {asset}", status, item_notes, caveat, expected))
        pipe_items[p.name] = items[-1]
        meta["pipelines"][p.name] = {
            "asset": asset, "stubs": g.stubs, "unresolved": unresolved, "params": list(p.parameters), "used_ls": sorted(g.used_ls),
            "web_auth": g.web_auth, "uses_identity": g.uses_identity, "uses_fabric": g.uses_fabric, "uses_synapse": g.uses_synapse, "uses_http": g.uses_http, "uses_pandas": g.uses_pandas, "uses_parquet": g.uses_parquet, "uses_excel": g.uses_excel, "uses_mail": g.uses_mail, "used_fn": dict(g.used_fn), "used_dbx": sorted(g.used_dbx), "used_flows": sorted(g.used_flows), "flow_components": sorted(g.flow_components), "used_fs": dict(g.used_fs), "called": p.name in called, "triggers": [t.name for t, _ in by_pipe.get(p.name, [])],
            "partitioned": has_part, "types": sorted({t for t, _, _ in g.stubs}), "split": nodes is not None, "activity_assets": act_assets,
            "coverage": coverage(g.total, sum(1 for n in nodes if n.kind == "component") if nodes is not None else 0, len(g.stubs)),
            "components": [{"kind": c.kind, "activity": c.activity, "key": keystr(c.key), "workspace": c.spec.get("workspace", ""), "linked_service": c.spec.get("linked_service", ""),
                            **({"type": c.spec["type"], "question": c.spec["question"]} if c.kind == "registry" else {})} for c in comps.values()] if nodes is not None else [],
        }
        pipe_chunks.append((p.name, asset, c0, len(code), s0, len(sched_code)))

    # component YAML for the split pipelines
    files: dict[str, str] = {}

    def registry_doc(typ: str, attrs: dict, dry: bool = True) -> str:
        """A registry component used as is. `dry_run` follows ADF_DRY_RUN so the migration gate's run sends nothing."""
        attrs = {**attrs, "dry_run": "{{ env.ADF_DRY_RUN == '1' }}"} if dry else dict(attrs)
        return yaml.safe_dump({"type": f"dagster_community_components.{typ}", "attributes": attrs}, sort_keys=False, default_flow_style=False)

    if ssis_pkgs:
        by_pkg, overrides, declared = {}, [], []
        for q, e in ssis_pkgs.items():
            declared.append({"folder_name": e["folder_name"], "project_name": e["project_name"], "package_name": e["package_name"]})
            by_pkg[q] = {"key": keystr(e["key"]), **({"deps": e["deps"]} if e["deps"] else {})}
            if e["params"]:
                overrides.append({"match": q, "parameters": e["params"]})
        attrs = {"action": "execute", "group_name": "adf_ssis", "workspace": {"connection_string_env_var": "ADF_CONN_SSISDB", "database": "SSISDB"},
                 "packages": declared, "assets_by_package": by_pkg}
        if overrides:
            attrs["package_overrides"] = overrides
        files["defs/adf_ssis/defs.yaml"] = registry_doc("SsisWorkspaceComponent", attrs)
    for n, (ws, b) in enumerate(sorted(syn_ws.items()), 1):
        env = lambda v: "{{ env." + v + " or 'SET_" + v + "' }}"       # noqa: E731
        keys = b.get("keys", {})
        nb_key = lambda nb: keys.get(("synapse_notebook", nb)) or f"synapse_notebook_{nb}"     # noqa: E731
        job_key = lambda j: keys.get(("synapse_spark", j)) or f"synapse_spark_job_{j}"          # noqa: E731
        ov = {nb_key(nb): {"depends_on": d} for nb, d in b["notebooks"].items() if d}
        ov.update({job_key(j): {"depends_on": d} for j, d in b["jobs"].items() if d})
        attrs = {"subscription_id": env("AZURE_SUBSCRIPTION_ID"), "resource_group_name": env("AZURE_RESOURCE_GROUP"),
                 "workspace_name": ws or env("SYNAPSE_WORKSPACE"), "tenant_id": env("AZURE_TENANT_ID"), "client_id": env("AZURE_CLIENT_ID"),
                 "client_secret": env("AZURE_CLIENT_SECRET"), "import_pipelines": False, "import_notebooks": bool(b["notebooks"]),
                 "import_spark_jobs": bool(b["jobs"]), "generate_sensor": False, "group_name": "adf_synapse",
                 "notebooks": [{"name": nb, **({"asset_key": nb_key(nb)} if nb_key(nb) != f"synapse_notebook_{nb}" else {}),
                                **({"parameters": b["params"][nb]} if nb in b.get("params", {}) else {})} for nb in b["notebooks"]],
                 "spark_jobs": [{"name": j, **({"asset_key": job_key(j)} if job_key(j) != f"synapse_spark_job_{j}" else {}),
                                 **b.get("job_params", {}).get(j, {})} for j in b["jobs"]]}         # literal SparkJob overrides (registry 0.10.234)
        if ov:
            attrs["asset_overrides"] = ov
        files[f"defs/adf_synapse_{n}/defs.yaml"] = registry_doc("AzureSynapseComponent", attrs)
    for n, (wsid, b) in enumerate(sorted(fabric_ws.items()), 1):
        env = lambda v: "{{ env." + v + " or 'SET_" + v + "' }}"       # noqa: E731
        attrs = {"workspace": {"workspace_id": wsid or env("FABRIC_WORKSPACE_ID"), "tenant_id": env("AZURE_TENANT_ID"), "client_id": env("AZURE_CLIENT_ID"),
                               "client_secret": env("AZURE_CLIENT_SECRET")},
                 "key": f"adf_fabric_{n}", "group_name": "adf_fabric", "import_lakehouses": False, "import_warehouses": False, "import_notebooks": True,
                 "import_pipelines": False, "import_dataflows": False,
                 "notebooks": [{"item_id": e["id"], "display_name": nm} for nm, e in b["notebooks"].items()]}
        ip = {nm: e["params"] for nm, e in b["notebooks"].items() if e["params"]}
        idp = {nm: e["deps"] for nm, e in b["notebooks"].items() if e["deps"]}
        if ip:
            attrs["item_parameters"] = ip
        if idp:
            attrs["item_deps"] = idp
        files[f"defs/adf_fabric_{n}/defs.yaml"] = registry_doc("FabricWorkspaceComponent", attrs)
    def _home(key: str, folder: str) -> str:
        """A component that belongs to one pipeline lives in that pipeline's folder: defs/<pipeline>/<component>/defs.yaml."""
        home = comp_home.get(key)
        return f"defs/{home}/{folder}/defs.yaml" if home else f"defs/{folder}/defs.yaml"

    for slug_, attrs in pbi_comps:
        files[_home(attrs.get("asset_key", ""), f"adf_pbi_{slug_}")] = registry_doc("SemanticModelRefreshAssetComponent", attrs)
    for attrs in sql_copies:
        files[_home(attrs['asset_name'], f"adf_sqlcopy_{attrs['asset_name']}")] = registry_doc("SQLToDatabaseAssetComponent", attrs)
    for attrs in adls_copies:
        files[_home(attrs['asset_name'], f"adf_adlscopy_{attrs['asset_name']}")] = registry_doc("ADLSToDatabaseAssetComponent", attrs)
    for attrs in file_copies:
        files[_home(attrs['asset_key'], f"adf_filecopy_{attrs['asset_key']}")] = registry_doc("CloudStorageCopyAssetComponent", attrs)
    for attrs in scripts:
        files[_home(attrs['asset_key'], f"adf_script_{attrs['asset_key']}")] = registry_doc("SqlAssetComponent", attrs)
    for attrs in livy_batches:
        files[_home(attrs['asset_name'], f"adf_spark_{attrs['asset_name']}")] = registry_doc("SparkLivyBatchAssetComponent", attrs)
    for attrs in rest_calls:
        files[_home(attrs['asset_name'], f"adf_rest_{attrs['asset_name']}")] = registry_doc("RestApiIngestionComponent", attrs)
    for attrs in http_downloads:
        files[_home(attrs['asset_name'], f"adf_httpdl_{attrs['asset_name']}")] = registry_doc("HttpFileDownloadAssetComponent", attrs)
    for attrs in dyn_upserts:
        files[_home(attrs['asset_name'], f"adf_dynamics_{attrs['asset_name']}")] = registry_doc("DynamicsCrmRecordUpsertComponent", attrs)
    for rk, attrs in sorted(dyn_resources.items()):
        files[f"defs/{rk}_resource/defs.yaml"] = registry_doc("DynamicsCrmResourceComponent", attrs, dry=False)
    for attrs in deletes:
        files[_home(attrs['asset_name'], f"adf_delete_{attrs['asset_name']}")] = registry_doc("FsspecDeleteAssetComponent", attrs)
    for attrs in validations:
        files[_home(attrs['asset_name'], f"adf_validate_{attrs['asset_name']}")] = registry_doc("WaitUntilAssetComponent", attrs)
    for attrs in blob_sensors:
        files[f"defs/adf_blobtrigger_{attrs['sensor_name']}/defs.yaml"] = yaml.safe_dump(
            {"type": "dagster_community_components.ADLSMonitorSensorComponent", "attributes": attrs}, sort_keys=False, default_flow_style=False)
    for attrs in event_sensors:
        files[f"defs/adf_eventtrigger_{attrs['sensor_name']}/defs.yaml"] = yaml.safe_dump(
            {"type": "dagster_community_components.EventGridSensorComponent", "attributes": attrs}, sort_keys=False, default_flow_style=False)
    for attrs in sql_files:
        files[_home(attrs['asset_key'], f"adf_sqlfile_{attrs['asset_key']}")] = registry_doc("SqlToFileAssetComponent", attrs)
    for ls_name, inst in sorted(sprocs.items()):
        slug_ = re.sub(r"\W+", "_", ls_name).strip("_").lower() or "x"
        # one instance per linked service: registry 0.10.207 and later name the component's multi-asset (and, since 0.10.209, the defs-state key) after asset_key_prefix, so each instance needs its own prefix
        attrs = {"action": "execute", "group_name": "adf", "connection": {"connection_string_env_var": inst["env"]}, "asset_key_prefix": ["adf_sproc", slug_],
                                                                                                           # 0.10.209 derives the defs-state key from asset_key_prefix, so no per-instance `defs_state.key` is needed
                 "procedures": [{"schema_name": e["schema"], "procedure_name": e["procedure"]} for e in inst["procs"].values()],
                 "assets_by_procedure": {qn: {"key": e["key"], **({"params": e["params"]} if e["params"] else {}), **({"deps": e["deps"]} if e["deps"] else {})}
                                         for qn, e in inst["procs"].items()}}
        files[f"defs/adf_sproc_{slug_}/defs.yaml"] = registry_doc("SqlServerStoredProcedureWorkspaceComponent", attrs)
    for attrs in flow_comps:
        files[_home(attrs['asset_name'], f"adf_flow_{attrs['asset_name']}")] = registry_doc("WarehousePipelineComponent", attrs)
    for spec, attrs in reg_comps:
        k = attrs[spec["key_field"]]
        files[_home(k, f"{spec['folder']}_{k}")] = registry_doc(spec["type"], attrs)
    for rk, (typ, attrs) in sorted(reg_resources.items()):
        files[f"defs/{rk}_resource/defs.yaml"] = registry_doc(typ, attrs, dry=False)
    meta["component_files"] = sorted(files)
    meta["uses"] = {"ssis": bool(ssis_pkgs), "synapse": bool(syn_ws), "sqlcopy": bool(sql_copies), "adlscopy": bool(adls_copies), "adlscopy_excel": any(a.get("file_format") == "excel" for a in adls_copies), "filecopy": bool(file_copies), "sqlfile": bool(sql_files), "filecopy_df": any(a.get("copy_mode") == "dataframe" for a in file_copies), "filecopy_s3": any(str(a.get("source_path", "")).startswith("s3") or str(a.get("sink_path", "")).startswith("s3") for a in file_copies),
                    "delete": bool(deletes), "rest": bool(rest_calls), "httpdl": bool(http_downloads), "dynamics": bool(dyn_upserts), "dynamics_identity": any(r.get("auth_type") for r in dyn_resources.values()), "delete_s3": any(str(a.get("path", "")).startswith("s3") for a in deletes), "validate": bool(validations), "blobsensor": bool(blob_sensors), "eventsensor": bool(event_sensors), "script": bool(scripts), "livy": bool(livy_batches), "sproc": bool(sprocs), "flow": bool(flow_comps), "pbi": bool(pbi_comps), "fabric": bool(fabric_ws),
                    "registry_deps": sorted({d for spec, _ in reg_comps for d in spec.get("deps", [])})}

    # triggers as units
    for t in factory.triggers.values():
        m = meta["triggers"].get(t.name, {})
        refs = ", ".join(r["name"] for r in t.pipelines) or "no pipeline"
        if t.type == "ScheduleTrigger" and m.get("cron"):
            notes = list(m.get("notes") or []) + ([f"ADF runtime state is {t.state}; the schedule starts stopped so both systems can run in parallel"] if t.state else [])
            items.append(Item("trigger", t.name, f"schedule {m['name']} ({m['cron']})", REVIEW if m.get("notes") else CONVERTED, notes,
                              "degraded" if m.get("notes") else ""))
        elif t.type == "TumblingWindowTrigger" and m.get("cron"):
            items.append(Item("trigger", t.name, f"partitions + schedule on {m['partitioned']} ({m['cron']})", REVIEW,
                              ["tumbling window as a time-partitioned asset; windows are aligned to the cadence, not to the trigger's start time"]
                              + list(m.get("notes") or []), "degraded"))
        elif t.type == "BlobEventsTrigger" and m.get("sensor"):
            items.append(Item("trigger", t.name, f"sensor {m['sensor']} (adls_monitor, polling)", REVIEW, list(m.get("notes") or []), "degraded"))
        elif t.type == "CustomEventsTrigger" and m.get("event_sensor"):
            items.append(Item("trigger", t.name, f"sensor {m['event_sensor']} (event_grid_sensor, from a Storage Queue)", REVIEW, list(m.get("notes") or []), "degraded"))
        elif t.type in ("BlobEventsTrigger", "CustomEventsTrigger"):
            items.append(Item("trigger", t.name, "none", UNMAPPED, [f"for {refs}: " + w for w in (m.get("why") or ["the pipeline was not translated"])], "stub"))
        else:
            why = (m.get("why") or ["no translation for this trigger type"]) if t.type in ("ScheduleTrigger", "TumblingWindowTrigger") else \
                [f"{t.type} has no translation yet: nothing was generated, the pipeline must be started another way"]
            items.append(Item("trigger", t.name, "none", UNMAPPED, [f"for {refs}: " + w for w in why], "stub"))

    for ls in factory.linked_services.values():
        dbx_users = sorted(n for n, m in meta["pipelines"].items() if ls.name in m["used_dbx"])
        if dbx_users:
            dom = ls.props.get("domain", "")
            items.append(Item("linked_service", ls.name, "env DATABRICKS_HOST and DATABRICKS_TOKEN (databricks-sdk unified auth)", REVIEW,
                              [x for x in (f"used by {', '.join(dbx_users)}", f"workspace {dom}" if dom else "", f"{ls.redacted} secret value(s) were dropped; credentials are never copied" if ls.redacted else "") if x], "degraded"))
            continue
        syn_users = sorted(n for n, m in meta["pipelines"].items() for c in m["components"] if c["kind"].startswith("synapse") and c.get("linked_service") == ls.name)
        if syn_users:
            items.append(Item("linked_service", ls.name, "env AZURE_SUBSCRIPTION_ID, AZURE_RESOURCE_GROUP, AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET (AdfAzureSynapseComponent)", REVIEW,
                              [x for x in (f"used by {', '.join(sorted(set(syn_users)))}", f"workspace {ls.props.get('endpoint')}" if ls.props.get("endpoint") else "",
                                           f"{ls.redacted} secret value(s) were dropped; credentials are never copied" if ls.redacted else "") if x], "degraded"))
            continue
        fn_users = sorted(n for n, m in meta["pipelines"].items() if ls.name in m["used_fn"])
        if fn_users:
            kvname = next((m["used_fn"][ls.name] for m in meta["pipelines"].values() if m["used_fn"].get(ls.name)), "")
            items.append(Item("linked_service", ls.name, f"function app {ls.props.get('functionAppUrl')}; env var ADF_FUNCTIONKEY_{re.sub(r'\W', '_', ls.name).upper()} for the function key", REVIEW,
                              [x for x in (f"used by {', '.join(fn_users)}", f"the key is Key Vault secret {kvname!r} in ADF: when the environment variable is not set, it is read from the vault at run time through the Key Vault "
                                           "linked service's resource (registry key_vault_resource; never copied)" if kvname else "",
                                           f"{ls.redacted} secret value(s) were dropped; credentials are never copied" if ls.redacted else "") if x], "degraded"))
            continue
        fs_users = sorted(n for n, m in meta["pipelines"].items() if ls.name in m["used_fs"])
        if fs_users:
            proto = FS_LS.get(ls.type, "")
            what = "a local path on the machine running Dagster (a file server reached through a self-hosted runtime in ADF)" if proto == "file" else \
                f"resource adf_{slug(ls.name)} (AdfStorageConnection: JSON fsspec storage options for {proto}:// from env var ADF_FS_{re.sub(r'\W', '_', ls.name).upper()})"
            items.append(Item("linked_service", ls.name, what, REVIEW,
                              [x for x in (f"used by {', '.join(fs_users)}",
                                           f"{ls.redacted} secret value(s) were dropped; credentials are never copied" if ls.redacted else "",
                                           f"runs through integration runtime {ls.connect_via}: the Dagster code location needs the same network path" if ls.connect_via else "") if x], "degraded"))
            continue
        users = sorted(n for n, m in meta["pipelines"].items() if ls.name in m["used_ls"])
        sec = f"{ls.redacted} secret value(s) were dropped; credentials are never copied" if ls.redacted else ""
        via = f"runs through integration runtime {ls.connect_via}: the Dagster code location needs the same network path" if ls.connect_via else ""
        if ls.name in {l for m in meta["pipelines"].values() for l in m["used_ls"]}:
            kvr = _kv_ref(factory, ls.name, "connectionString")
            kvn = (f"ADF keeps the connection string in Key Vault secret {kvr[1]!r}: when {ls_env(ls.name)} is not set, the generated Python reads it through resource "
                   f"{kvr[0]} (registry key_vault_resource) and turns it into a SQLAlchemy URL; a registry component reads {ls_env(ls.name)} itself") if kvr else ""
            items.append(Item("linked_service", ls.name, f"resource adf_{slug(ls.name)} (AdfSqlConnection: a SQLAlchemy URL from env var {ls_env(ls.name)})", REVIEW,
                              [x for x in (f"used by {', '.join(users)}", kvn, sec, via) if x], "degraded"))
        else:
            items.append(Item("linked_service", ls.name, "none", UNMAPPED,
                              [x for x in (f"{ls.type}: no translation (used by Copy or storage activities, or not used by a translated activity)", sec, via) if x], "stub"))
    flows_used = {n: sorted(pn for pn, m in meta["pipelines"].items() if n in m.get("used_flows", [])) for n in factory.data_flows}
    for name, t in factory.data_flows.items():
        if flows_used.get(name):
            as_comp = sorted(pn for pn, m in meta["pipelines"].items() if name in m.get("flow_components", []))
            if as_comp:
                items.append(Item("data_flow", name, "warehouse_pipeline component (SQL steps, one asset per sink)", REVIEW,
                                  [f"run by {', '.join(as_comp)}; each transformation is a SQL step and each sink a table rebuilt with CREATE OR REPLACE; the SQL was checked against the inline "
                                   "executor, not against ADF or your database"], "degraded"))
            else:
                items.append(Item("data_flow", name, "adf_dataflow (runs in this process)", REVIEW,
                                  [f"run by {', '.join(flows_used[name])}; translated to a row-by-row Python run (exact, not Spark-fast); check the output against a run in ADF"], "degraded"))
            continue
        d = factory.data_flow_defs.get(name) or {}
        script = d.get("script") or "\n".join(d.get("scriptLines") or [])
        reason = f"{t or 'data flow'}: not translated"
        if script.strip():
            from . import dflow
            try:
                why = dflow.check_flow(dflow.parse_script(script)[1])
            except dflow.Unsupported as e:
                why = [str(e)]
            reason = ("; ".join(sorted(dict.fromkeys(why))[:3]) + (f" (and {len(why) - 3} more)" if len(why) > 3 else "")) if why else \
                "no pipeline runs it, or the pipeline that does could not translate its datasets (see that pipeline)"
        else:
            reason += ": the export has no script; rewrite in SQL or Spark, or keep it in ADF"
        items.append(Item("data_flow", name, "none", UNMAPPED, [reason + ". Rewrite it in SQL or Spark, or keep running it in ADF"], "stub"))

    # datasets. A pipeline that reads a dataset another asset writes depends on that asset (not on the dataset), so automation conditions run from pipeline to
    # pipeline. Datasets show only at the edges, as external assets: a source nothing translated writes, upstream of its readers, and a terminal output nothing
    # reads, downstream of its writers (the writing pipeline reports a materialization of it when the activity that writes it succeeds). A dependency that would
    # close a cycle is left out; a pipeline never depends on itself.
    edges: dict[str, set[str]] = {}
    for it in pipe_items.values():
        for a in it.expected.get("assets", []):
            edges.setdefault(a["asset"], set()).update(a["deps"])
    for pu in py_units:
        edges.setdefault(pu["nm"], set()).update(pu["deps"])
    read_keys = {k for pu in py_units for k in pu["reads"]}
    sources: set[str] = set()
    eager: list[str] = []                              # assets that run when an upstream pipeline's asset updates
    eager_allow: dict[str, list[str]] = {}             # each one's upstream pipeline assets (the eager rule's allow_selection)
    for pu in py_units:
        added = []
        for k in pu["reads"]:
            ups = [w for w in ds_writers.get(k, []) + ds_comp_writers.get(k, []) if w != pu["nm"]]
            if not ups:
                if k not in ds_writers:                # read and written only by this pipeline: nothing outside it
                    sources.add(k)
                    if k not in added:
                        added.append(k)
                continue
            for w in dict.fromkeys(ups):
                if w in added or w in pu["deps"]:
                    continue
                if dsets.reachable(edges, w, pu["nm"]):
                    ds_notes.append(f"{pu['pipeline']}: reads dataset {ds_info[k][1]} ({k}), which {w} writes downstream of {pu['nm']}; "
                                    "no dependency is drawn, so the asset graph has no cycle")
                    continue
                edges[pu["nm"]].add(w)
                added.append(w)
        final = pu["deps"] + added
        # tumbling window dependencies: a window waits for the windows it depends on (of itself, or of another trigger's pipeline)
        tw_render, gates = {}, []
        for ref, a, b in pu.get("tw", []):
            mine, other = meta["triggers"].get(pu["tw_trigger"], {}), meta["triggers"].get(ref, {})
            target = pu["nm"] if ref == pu["tw_trigger"] else other.get("partitioned")
            if not target or target not in {u["nm"] for u in py_units if not u["split"]} or other.get("cron") != mine.get("cron") or other.get("first") is None:
                pipe_items[pu["pipeline"]].notes.append(f"trigger {pu['tw_trigger']}: the dependency on trigger {ref} is not enforced: its pipeline is not one "
                                                        "partitioned asset with the same windows")
                continue
            tw_render[target] = f"dg.AssetDep({target!r}, partition_mapping=dg.TimeWindowPartitionMapping(start_offset={a}, end_offset={b}))"
            gates.append((target, a, b, mine["period"], other["first"]))
            pipe_items[pu["pipeline"]].notes.append(
                f"trigger {pu['tw_trigger']}: each window depends on windows {a} to {b} of {'itself' if target == pu['nm'] else target}; the run fails (ADF waits) when "
                "one of them has not been materialized, so start it again, or launch a backfill, which runs them in order")
        code[:] = [c.replace(f"__ADF_TWGATE_{pu['nm']}__$", f"    adf_window_deps(context, {gates!r})\n" if gates else "") for c in code]
        final = final + [t_ for t_ in tw_render if t_ not in final]
        # a pipeline nothing triggers and nothing calls, that reads what another pipeline writes, runs when that pipeline's asset updates
        ups = [w for w in added if w not in ds_info]
        auto = bool(ups) and not pu["split"] and pu["pipeline"] not in by_pipe and pu["pipeline"] not in called
        code[:] = [c.replace(f"__ADF_AUTO_{pu['nm']}__$", "None") for c in code]       # the condition comes from the applicator rule (defs/adf_automation)
        if auto:
            eager.append(pu["nm"])
            eager_allow[pu["nm"]] = list(dict.fromkeys(ups))
        keyparts = {**{w: w.split("/") for w in added if w not in ds_info}, **{k: ds_info[k][0] for k in added if k in ds_info}, **pu["dep_keys"]}
        rendered = ("[" + ", ".join(tw_render.get(k) or f"dg.AssetKey({keyparts.get(k, [k])!r})" for k in final) + "]") if final else ""
        tok = f"__ADF_DEPS_{pu['nm']}__$"
        code[:] = [c.replace(f", deps={tok}", "") if not rendered else c.replace(tok, rendered) for c in code]
        exp = pipe_items[pu["pipeline"]].expected
        if not pu["split"]:
            exp["deps"] = sorted(final)
        for a in exp.get("assets", []):
            if a["asset"] == pu["nm"]:
                a["deps"] = sorted(final)
    terminal = sorted(k for k in set(ds_writers) | set(ds_comp_writers) if k not in read_keys)
    for pu in py_units:
        out = "".join(f"    if adf_wrote(ctx, {acts!r}):\n        context.log_event(dg.AssetMaterialization(asset_key=dg.AssetKey({ds_info[k][0]!r}), "
                      f"metadata=adf_written_metadata(ctx, {acts!r})))\n"
                      for k, acts in pu["writes"].items() if k in terminal)
        code[:] = [c.replace(f"__ADF_OUT_{pu['nm']}__$", out) for c in code]
    src_specs = []
    table_checks: list[str] = []                       # code of the has_rows checks on terminal SQL tables
    table_check_names: list[str] = []
    for k in sorted(sources | set(terminal)):
        kp, dname, dyn = ds_info[k]
        md = dsets.metadata(factory, dname)
        writers = list(dict.fromkeys(ds_writers.get(k, []) + ds_comp_writers.get(k, [])))
        if dyn:
            md["adf_note"] = "reached through an expression: this asset stands for every table or file the dataset reaches"
        if writers:
            md["adf_written_by"] = ", ".join(writers)
        args = [repr(kp), f"group_name={'adf_outputs' if writers else 'adf_sources'!r}",
                f"description={('ADF dataset ' + dname + (' (written by ' + ', '.join(writers) + ')' if writers else ' (nothing in this project writes it)'))!r}",
                f"kinds={set(dsets.kinds(factory, dname)) or {'table'}!r}", f"metadata={md!r}"]
        if writers:
            args.append("deps=[" + ", ".join(f"dg.AssetKey({w!r})" for w in writers) + "]")
        src_specs.append(f"    dg.AssetSpec({', '.join(args)}),\n")
        ds = factory.datasets.get(dname)
        ls = factory.linked_services.get(ds.linked_service) if ds else None
        tbl = dsets.metadata(factory, dname).get("table")
        if writers and not dyn and ls is not None and ls.type in SQL_LS and tbl and "." in tbl:
            rk = "adf_" + slug(ls.name)
            kvr = _kv_ref(factory, ls.name, "connectionString")
            fn = "check_" + re.sub(r"\W", "_", k)
            kind_ = (dsets.kinds(factory, dname) or [''])[0]
            if kvr:
                resources.setdefault(kvr[0], kvr[2])
                resources.setdefault(rk, f"adf_resource(AdfSqlConnection, {ls_env(ls.name)!r}, optional=True)")
                env_ = ls_env(ls.name)
                body_ = (f"    use_key_vault({{{env_!r}: (context.resources.{kvr[0]}, {kvr[1]!r}, {(dsets.LS_KIND.get(ls.type) or '')!r})}})\n"
                         f"    return adf_table_check(context.resources.{rk}.url or conn_url({env_!r}), {tbl!r}, {kind_!r})\n")
                keys_ = f"{{{rk!r}, {kvr[0]!r}}}"
            else:
                resources.setdefault(rk, f"adf_resource(AdfSqlConnection, {ls_env(ls.name)!r})")
                body_ = f"    return adf_table_check(context.resources.{rk}.url, {tbl!r}, {kind_!r})\n"
                keys_ = f"{{{rk!r}}}"
            table_checks.append(f"@dg.asset_check(asset=dg.AssetKey({kp!r}), name='has_rows', required_resource_keys={keys_}, blocking=False,\n"
                                f"                description={('Warns when ' + tbl + ' is empty (runs SELECT COUNT(*) through the ' + rk + ' resource)')!r})\n"
                                f"def {fn}(context):\n" + body_)
            table_check_names.append(fn)
    auto_sensor = (f"adf_automation = dg.AutomationConditionSensorDefinition('adf_automation', target=dg.AssetSelection.assets({', '.join(map(repr, eager))}), "
                   "default_status=dg.DefaultSensorStatus.STOPPED, description='Runs a converted pipeline when a pipeline whose output it reads updates. "
                   "Starts stopped, like the schedules, so ADF and Dagster can run side by side.')\n") if eager else ""
    meta["automation"] = eager
    if eager:
        # registry 0.10.230: a preset rule takes allow_selection, so eager() reacts to the upstream pipelines only; a bare eager() would wait for every
        # dependency, and an external dataset (never materialized in Dagster) would hold it forever
        sel = lambda keys: " or ".join(f'key:"{k}"' for k in keys)          # noqa: E731
        files["defs/adf_automation/defs.yaml"] = yaml.safe_dump({"type": "dagster_community_components.AutomationConditionApplicatorComponent", "attributes": {"rules": [
            {"name": f"adf_after_{nm.replace('/', '_')}", "selection": sel([nm]), "preset": "eager", "allow_selection": sel(eager_allow[nm])} for nm in eager]}},
            sort_keys=False, default_flow_style=False)
        meta["component_files"] = sorted(files)
        meta["uses"]["automation"] = True                                  # the project depends on the registry (defs_with_automation_rules)
    meta["datasets"] = {"outputs": terminal, "sources": sorted(sources), "resources": sorted(resources), "notes": ds_notes}

    header = textwrap.dedent('''\
        """Generated by adf-to-dagster. One asset per ADF pipeline; see MIGRATION.md for what was translated and what was not."""
        from datetime import datetime, timedelta, timezone

        import dagster as dg

        from ..runtime import (Ctx, Out, adf_caveat, adf_copy_csv_to_sql, adf_copy_files, adf_copy_rest, adf_copy_sql_to_csv, adf_copy_sql_to_json,
                               adf_copy_convert, adf_copy_frames_to_sql, adf_http_source, adf_copy_sql_to_parquet, adf_copy_sql_to_sql, adf_copy_to_dynamics, adf_databricks, adf_dataflow, adf_delete, adf_fabric_run, adf_teams, adf_env, adf_synapse_notebook, df_param, adf_fail, adf_filter, adf_foreach, adf_function, adf_get_metadata,
                               adf_lookup_file, adf_mail, adf_script, adf_sql, adf_until, adf_validate, adf_wait, adf_web, fx, run_activities, schedule_trigger, window_trigger,
                               AdfSqlConnection, AdfStorageConnection, adf_copy_checks, adf_resource, adf_run_metadata, adf_table_check, adf_written_metadata,
                               adf_activity_checks, adf_window_deps, adf_wrote, use_connections,
                               AdfSecretConnection, adf_key_vault, conn_url, use_key_vault)

        ''')
    if factory.global_parameters:
        # the factory's global parameters, as it defines them; ADF_GLOBAL_<NAME> overrides one per deployment
        header += "ADF_GLOBALS = {\n" + "".join(f"    {k!r}: {v['value']!r},\n" for k, v in sorted(factory.global_parameters.items())) + "}\n\n"

    tail = (("\nADF_SOURCES = [\n" + "".join(src_specs) + "]\n" if src_specs else "")
            + ("\n\n" + "\n\n".join(table_checks) + "\n" if table_checks else "")
            + ("\nADF_RESOURCES = {\n" + "".join(f"    {k!r}: {v},\n" for k, v in sorted(resources.items())) + "}\n" if resources else "")
            + ("\n" + auto_sensor if auto_sensor else "")
            + "\n@dg.definitions\ndef defs() -> dg.Definitions:\n    return dg.Definitions(\n"
            f"        assets=[{', '.join(defs_names + (['*ADF_SOURCES'] if src_specs else []))}],\n"
            + ("        resources=ADF_RESOURCES,\n" if resources else "")
            + (f"        asset_checks=[{', '.join(table_check_names)}],\n" if table_check_names else "")
            + ("        sensors=[adf_automation],\n" if auto_sensor else "") +
            f"        jobs=[{', '.join(job_names)}],\n"
            f"        schedules=[{', '.join(sched_names)}],\n    )\n")
    full = header + "\n".join(code) + "\n" + "".join(sched_code) + tail
    meta["platform"] = platform_summary(factory)
    res = Result(code=full, items=items, meta=meta, files=files, modules=_modules(header, code, sched_code, pipe_chunks, src_specs, resources, table_checks, table_check_names, auto_sensor))
    res.questions = pipeline_questions(factory, meta)
    from . import cutover
    meta["cutover"] = cutover.build(factory, res)
    return res


def _modules(header: str, code: list[str], sched_code: list[str], chunks: list, src_specs: list[str], resources: dict, table_checks: list[str] = (),
             table_check_names: list[str] = (), auto_sensor: str = "") -> dict[str, str]:
    """The project as one module per pipeline (defs/<pipeline>/pipeline.py: its config, run function, assets, jobs and schedules) plus defs/adf_project.py
    (the source and terminal datasets, and the linked services as resources). `dg`'s defs folder loads every module, so nothing else wires them together.
    A pipeline that runs another (Execute Pipeline) imports its run function when the activity runs, so two pipelines that call each other still load."""
    imports = header.split('"""', 2)[2].replace("from ..runtime import", "from ...runtime import")
    homes: dict[str, str] = {}
    bodies: dict[str, tuple[str, str]] = {}
    for name, folder, c0, c1, s0, s1 in chunks:
        body = "\n".join(code[c0:c1]) + ("\n" + "".join(sched_code[s0:s1]) if s1 > s0 else "")
        if not body.strip():
            continue
        bodies[folder] = (name, body)
        for fn in re.findall(r"^def (run_\w+)\(", body, re.M):
            homes.setdefault(fn, folder)
    out = {}
    for folder, (name, body) in bodies.items():
        own = set(re.findall(r"^def (run_\w+)\(", body, re.M))
        called = sorted({fn for fn in re.findall(r"\b(run_\w+)\(", body) if fn not in own and fn in homes})
        proxies = "".join(f"\n\ndef {fn}(*args, **kwargs):\n    from ..{homes[fn]}.pipeline import {fn} as run\n    return run(*args, **kwargs)\n" for fn in called)
        doc = f'"""ADF pipeline {name}, generated by adf-to-dagster. See MIGRATION.md for what was translated and what was not."""'
        out[f"defs/{folder}/__init__.py"] = ""
        out[f"defs/{folder}/pipeline.py"] = doc + imports + proxies + "\n" + body
    if src_specs or resources or auto_sensor:
        out["defs/adf_project.py"] = (
            '"""What every converted pipeline shares: the datasets at the edges of the asset graph and the linked services as resources."""\n'
            "import dagster as dg\n\nfrom ..runtime import AdfSecretConnection, AdfSqlConnection, AdfStorageConnection, adf_key_vault, adf_resource, adf_table_check, conn_url, use_key_vault\n"
            + ("\nADF_SOURCES = [\n" + "".join(src_specs) + "]\n")
            + ("\nADF_RESOURCES = {\n" + "".join(f"    {k!r}: {v},\n" for k, v in sorted(resources.items())) + "}\n")
            + ("\n\n" + "\n\n".join(table_checks) if table_checks else "")
            + ("\n\n" + auto_sensor if auto_sensor else "")
            + "\n\n@dg.definitions\ndef defs() -> dg.Definitions:\n    return dg.Definitions(assets=ADF_SOURCES, resources=ADF_RESOURCES"
            + (f", asset_checks=[{', '.join(table_check_names)}]" if table_check_names else "")
            + (", sensors=[adf_automation]" if auto_sensor else "") + ")\n")
    return out


class _Generated:
    """Every generated module seen as one object: it holds each module's names (a run function from the module that defines it, not a forwarding proxy), and
    setting or deleting a name (a test's monkeypatch) does the same in every module that has it."""

    def __init__(self, mods):
        object.__setattr__(self, "_mods", mods)
        for m in mods:
            for k, v in vars(m).items():
                if k.startswith("__"):
                    continue
                proxy = getattr(getattr(v, "__code__", None), "co_varnames", ())[:3] == ("args", "kwargs", "run")
                if k not in self.__dict__ or not proxy:
                    self.__dict__[k] = v

    def __setattr__(self, name, value):
        self.__dict__[name] = value
        for m in self._mods:
            if name in vars(m):
                setattr(m, name, value)

    def __delattr__(self, name):
        self.__dict__.pop(name, None)
        for m in self._mods:
            if name in vars(m):
                delattr(m, name)


def import_generated(pkg: str, result: Result):
    """The written project's generated Python as one object (every pipeline module's run functions, assets and schedules), for tests and tools that call a
    pipeline directly. The project must be on sys.path."""
    import importlib
    if not result.modules:
        return importlib.import_module(f"{pkg}.defs.adf")
    # a module that defines a run function comes before the modules that only forward to it
    mods = [importlib.import_module(pkg + "." + rel[:-3].replace("/", ".")) for rel in sorted(result.modules)
            if rel.endswith(".py") and not rel.endswith("__init__.py")]
    return _Generated(mods)


def _coerce(t, v):
    t = (t or "String").lower()
    if t in ("array", "object"):
        return json.dumps(v)
    return v


def _walk(acts):
    for a in acts:
        yield a
        tp = a.props if isinstance(a.props, dict) else {}
        for k in ("activities", "ifTrueActivities", "ifFalseActivities", "defaultActivities"):
            yield from _walk(parse_activities(tp.get(k)))
        for c in tp.get("cases") or []:
            if isinstance(c, dict):
                yield from _walk(parse_activities(c.get("activities")))


def write_project(result: Result, out_dir: Path, pkg: str, factory_name: str = "") -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    pipes = result.meta.get("pipelines", {}).values()
    protos = {pr for m in pipes for pr in m.get("used_fs", {}).values()}
    deps = ('"dagster>=1.11", "sqlalchemy>=2"' + (f', "databricks-sdk", "{REGISTRY_PIN}"' if any(m.get("used_dbx") for m in pipes) else "")
            + (', "azure-identity"' if any(m.get("uses_identity") for m in pipes) and not result.meta.get("uses", {}).get("synapse") else "")
            + (f', "{REGISTRY_PIN}", "azure-identity", "requests"' if any(m.get("uses_fabric") for m in pipes) else "")
            + (', "azure-identity", "azure-synapse-artifacts"' if any(m.get("uses_synapse") for m in pipes) else "")
            + (f', "{REGISTRY_PIN}", "requests"' if any(m.get("uses_http") for m in pipes) else "")
            + (', "pandas"' if any(m.get("uses_pandas") for m in pipes) and not result.meta.get("uses", {}).get("sqlcopy") and not result.meta.get("uses", {}).get("adlscopy") else "")
            + (', "pyarrow"' if any(m.get("uses_parquet") for m in pipes) else "") + (', "openpyxl"' if any(m.get("uses_excel") for m in pipes) else "")
            + (', "fsspec"' if protos else "") + (', "adlfs"' if "abfs" in protos else "") + (', "s3fs"' if "s3" in protos else "")
            + (f', "{REGISTRY_PIN}", "azure-keyvault-secrets", "azure-identity"' if "adf_key_vault(" in result.code else ""))
    uses = result.meta.get("uses", {})
    comp = any(uses.values())
    if comp:
        deps += f', "{REGISTRY_PIN}"'
        if uses.get("synapse"):
            deps += ', "azure-identity", "azure-synapse-artifacts", "azure-mgmt-synapse"'
        if uses.get("flow"):
            deps += ', "pandas"'
        if uses.get("sqlcopy"):
            deps += ', "pandas"'
        if uses.get("adlscopy"):
            deps += ', "pandas", "azure-storage-blob"' + (', "openpyxl"' if uses.get("adlscopy_excel") else "")
        if uses.get("filecopy"):
            deps += ', "fsspec", "adlfs"' + (', "s3fs"' if uses.get("filecopy_s3") else "")
            if uses.get("filecopy_df"):
                deps += ', "pandas", "pyarrow"'
        if uses.get("delete"):
            deps += ', "fsspec", "adlfs"' + (', "s3fs"' if uses.get("delete_s3") else "")
        if uses.get("validate"):
            deps += ', "azure-storage-blob", "azure-identity"'
        if uses.get("httpdl"):
            deps += ', "requests", "fsspec", "adlfs"'
        if uses.get("livy") or uses.get("rest") or uses.get("dynamics"):
            deps += ', "requests"' + (', "pandas"' if uses.get("rest") or uses.get("dynamics") else "") + (', "azure-identity"' if uses.get("dynamics_identity") else "")
        if uses.get("blobsensor"):
            deps += ', "azure-storage-file-datalake", "azure-identity"'
        if uses.get("eventsensor"):
            deps += ', "azure-storage-queue", "azure-identity"'
        if uses.get("sqlfile"):
            deps += ', "pandas", "pyarrow", "fsspec", "adlfs"'
        if uses.get("fabric") or uses.get("pbi"):
            deps += ', "azure-identity", "requests"'
        for d in uses.get("registry_deps") or []:
            deps += f', "{d}"'
    deps = ", ".join(dict.fromkeys(x.strip() for x in deps.split(",") if x.strip()))      # one entry per requirement
    root = out_dir / "src" / pkg
    (root / "defs").mkdir(parents=True, exist_ok=True)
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
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "defs" / "__init__.py").write_text("", encoding="utf-8")
    (root / "runtime.py").write_text(RUNTIME_SOURCE, encoding="utf-8")
    (root / "dflow.py").write_text(DFLOW_SOURCE, encoding="utf-8")
    (root / "tzmap.py").write_text(TZMAP_SOURCE, encoding="utf-8")
    rules = any("AutomationConditionApplicatorComponent" in v for v in result.files.values())
    (root / "definitions.py").write_text(textwrap.dedent('''\
        from dagster import definitions
        from dagster_community_components import defs_with_automation_rules


        @definitions
        def defs():
            # loads defs/ and applies the AutomationConditionApplicatorComponent rules (defs/adf_automation: run after an upstream pipeline)
            return defs_with_automation_rules(__file__)
        ''' if rules else '''\
        from pathlib import Path

        from dagster import definitions, load_from_defs_folder


        @definitions
        def defs():
            return load_from_defs_folder(path_within_project=Path(__file__).parent)
        '''), encoding="utf-8")
    for rel, content in result.modules.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    if not result.modules:
        (root / "defs" / "adf.py").write_text(result.code, encoding="utf-8")
    if comp:
        for rel, content in result.files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    (out_dir / "MIGRATION.md").write_text(render_report(result), encoding="utf-8")


def platform_summary(factory: Factory) -> dict:
    """What the report says about a Synapse or Fabric source: the service, the workspace, its artifacts and where pipelines use them."""
    if not factory.platforms:
        return {}
    used: dict[str, list[str]] = {}
    for p in factory.pipelines.values():
        for a in _walk(p.activities):
            tp = a.props if isinstance(a.props, dict) else {}
            ref = None
            if a.type == "SynapseNotebook":
                ref = "notebook/" + str((tp.get("notebook") or {}).get("referenceName", "")) if isinstance(tp.get("notebook"), dict) else None
            elif a.type == "SparkJob":
                ref = "sparkJobDefinition/" + str((tp.get("sparkJob") or {}).get("referenceName", "")) if isinstance(tp.get("sparkJob"), dict) else None
            elif tp.get("itemName") and tp.get("itemType"):
                ref = f"{tp['itemType']}/{tp['itemName']}"
            if ref:
                used.setdefault(ref, []).append(f"{p.name} / {a.name}")
    arts = []
    for k, v in sorted(factory.artifacts.items()):
        if v.get("kind") == "DataPipeline":
            continue
        detail = ", ".join(f"{x} {v[x]}" for x in ("language", "pool", "cells", "queries", "sources", "file", "class_name", "main_class", "database", "tables")
                           if v.get(x) not in (None, "", [], 0))
        arts.append({"artifact": k, "detail": detail, "used_by": used.get(k, [])})
    return {"platforms": sorted(factory.platforms), "workspace": factory.workspace, "artifacts": arts, "notes": list(factory.platform_notes)}


_PLATFORM_TEXT = {
    "synapse": "Azure Synapse workspace{ws}: its pipelines are ADF's pipeline language and are converted by the same machinery. Notebooks and Spark job "
               "definitions run in the workspace through the registry's AzureSynapseComponent; a dedicated SQL pool stored procedure runs over a SQL "
               "connection to the pool; @pipeline().DataFactory is the workspace name (set ADF_FACTORY_NAME to it). The artifacts below are not converted "
               "on their own: they keep running in Synapse until they are rewritten.",
    "fabric": "Microsoft Fabric workspace (git integration): pipelines are ADF's pipeline language with inline datasets and connections. A connection "
              "GUID lives outside git, so each becomes a connection to name and supply here; Lakehouse files are OneLake paths; a Warehouse is a SQL "
              "connection; notebooks, Dataflow Gen2 and Spark job definitions run in the workspace through the registry's FabricWorkspaceResource, looked "
              "up by display name; @pipeline().DataFactory is the workspace id (set FABRIC_WORKSPACE_ID). The items below are not converted on their own.",
}


def render_platform(meta: dict) -> list[str]:
    if not meta or not meta.get("platforms"):
        return []
    out = ["", "## Source platform", ""]
    for pl in meta["platforms"]:
        out.append("- " + _PLATFORM_TEXT.get(pl, pl).format(ws=f" `{meta['workspace']}`" if meta.get("workspace") else ""))
    if meta.get("artifacts"):
        out += ["", "| Workspace artifact | Details | Run by |", "|---|---|---|"]
        for a in meta["artifacts"]:
            out.append(f"| {a['artifact']} | {a['detail'].replace('|', '/')} | {'; '.join(a['used_by']) or 'no pipeline in the export'} |")
    if meta.get("notes"):
        out += ["", *[f"- {n}" for n in meta["notes"]]]
    return out


def render_report(result: Result) -> str:
    counts = {CONVERTED: 0, REVIEW: 0, UNMAPPED: 0}
    for i in result.items:
        counts[i.status] += 1
    total = sum(counts.values())
    rate = 100 * counts[CONVERTED] / total if total else 100
    stubs = sum(1 for i in result.items if i.caveat == "stub")
    degraded = sum(1 for i in result.items if i.caveat == "degraded")
    lines = [
        "# Migration report", "",
        f"{total} source objects: **{counts[CONVERTED]} converted**, **{counts[REVIEW]} need review**, "
        f"**{counts[UNMAPPED]} unmapped** ({rate:.0f}% converted without review).", "",
        f"Caveats: **{stubs} with a stub** (the asset exists and fails with `ADF-CAVEAT: <reason>` until it is ported) and "
        f"**{degraded} converted with a known difference** (see Notes). Nothing is silently dropped.", "",
        "Converted means the generated code loads and encodes the same structure. It does not mean behavior was verified against ADF; run both in "
        "parallel before cutover. Differences that apply to every pipeline: independent activities run one after another (ADF runs them in parallel), "
        "an activity policy timeout under 12 hours fails the activity but cannot stop work it started, and every schedule starts stopped.", "",
        "| Kind | Source | Dagster artifact | Status | Notes |", "|---|---|---|---|---|",
    ]
    order = {UNMAPPED: 0, REVIEW: 1, CONVERTED: 2}
    for i in sorted(result.items, key=lambda x: (order[x.status], x.kind, x.source)):
        lines.append(f"| {i.kind} | {i.source} | {i.artifact} | {i.status} | {'; '.join(i.notes).replace('|', '/')} |")
    ds = result.meta.get("datasets") or {}
    if ds.get("outputs") or ds.get("sources") or ds.get("resources"):
        lines += ["", "## Datasets and connections", "",
                  "A pipeline that reads a dataset another pipeline (or a registry component) writes depends on that asset, so pipelines ADF chained only with "
                  "triggers are linked in the asset graph and automation conditions run from one to the next. Datasets show only at the edges, as external "
                  f"assets keyed `<linked service>/<dataset>` (`ADF_SOURCES`): **{len(ds.get('sources', []))}** sources nothing translated writes, and "
                  f"**{len(ds.get('outputs', []))}** terminal outputs nothing reads, whose writing pipeline reports a materialization when the activity that "
                  "writes them succeeds. Registry component assets do not declare the datasets they read yet.", "",
                  "Linked services used by the generated Python are Dagster resources (`ADF_RESOURCES`), each bound to the environment variable named in the "
                  "table above; set them in Dagster+ (Deployment > Environment variables) or in the shell before `dg dev`."
                  + (f" Resources: {', '.join(f'`{r}`' for r in ds.get('resources', []))}." if ds.get("resources") else "")]
        if ds.get("notes"):
            lines += ["", *[f"- {n}" for n in ds["notes"]]]
    lines += render_platform(result.meta.get("platform") or {})
    lines += render_questions(result.questions)
    return "\n".join(lines) + "\n"
