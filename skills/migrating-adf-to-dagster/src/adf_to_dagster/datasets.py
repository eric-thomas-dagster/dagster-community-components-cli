"""ADF datasets as Dagster assets.

A dataset an activity reads (a Copy source, a Lookup, Get Metadata or Validation dataset, a data flow source) or writes (a Copy sink, a data flow sink) becomes an
asset key, so the asset graph shows tables and files and not only pipelines:

- a dataset a translated pipeline writes is an output of that pipeline's asset, materialized when an activity that writes it succeeds;
- a dataset nothing translated writes is a source asset (an `AssetSpec` with no materialization), upstream of the pipelines that read it;
- a pipeline that reads a dataset another pipeline writes depends on it, which links pipelines that ADF only chained with triggers.

The key is `<linked service>/<dataset>`, plus the reference's parameter values when they are literals: a dataset parameterized by table name read with
`tableName: Customers` is `<linked service>/<dataset>/customers`. A dataset read through an expression keeps the plain key, which stands for every table it
can reach.
"""
import re
from dataclasses import dataclass, field

from .model import Activity, Factory, parse_activities


def _slug(s: str) -> str:
    s = re.sub(r"\W+", "_", str(s)).strip("_").lower()
    return s or "x"


# kind tags with an icon in the Dagster UI, by linked service type and by dataset format
LS_KIND = {
    "AzureSqlDatabase": "sqlserver", "SqlServer": "sqlserver", "AzureSqlMI": "sqlserver", "AzureSqlDW": "sqlserver", "AzureSynapseAnalytics": "sqlserver",
    "AzurePostgreSql": "postgres", "PostgreSql": "postgres", "PostgreSqlV2": "postgres", "AzureMySql": "mysql", "MySql": "mysql", "MariaDB": "mariadb",
    "Oracle": "oracle", "OracleV2": "oracle", "Snowflake": "snowflake", "SnowflakeV2": "snowflake", "AzureBlobStorage": "azure", "AzureBlobFS": "azure",
    "AzureStorage": "azure", "AzureFileStorage": "azure", "AzureDataExplorer": "azure", "CosmosDb": "azure", "CosmosDbMongoDbApi": "mongodb", "MongoDbV2": "mongodb",
    "AmazonS3": "s3", "AmazonRedshift": "redshift", "GoogleCloudStorage": "gcs", "GoogleBigQuery": "bigquery", "GoogleBigQueryV2": "bigquery",
    "FileServer": "file", "AzureDatabricksDeltaLake": "databricks", "AzureDatabricks": "databricks", "Salesforce": "salesforce", "SalesforceV2": "salesforce",
    "SapTable": "sap", "SapHana": "sap", "SapOdp": "sap", "SapBW": "sap", "SharePointOnlineList": "sharepoint", "Teradata": "teradata", "Db2": "db2",
    "Lakehouse": "onelake", "Warehouse": "fabric", "DynamicsCrm": "microsoft", "Dynamics": "microsoft", "CommonDataServiceForApps": "microsoft",
}
FORMAT_KIND = {"DelimitedText": "csv", "Parquet": "parquet", "Json": "json", "Excel": "excel", "Avro": "file", "Orc": "file", "Binary": "file", "Xml": "file"}


@dataclass
class Ref:
    key: list[str]
    dataset: str
    activity: str
    dynamic: bool = False          # read through an expression: the key stands for every table or file the dataset reaches


@dataclass
class Usage:
    reads: list[Ref] = field(default_factory=list)
    writes: list[Ref] = field(default_factory=list)


def _literal(v) -> bool:
    return isinstance(v, (str, int, float, bool)) and not (isinstance(v, str) and v.lstrip().startswith("@"))


def dataset_key(f: Factory, ref: dict) -> tuple[list[str], bool] | None:
    """The asset key of a dataset reference, and whether its parameters are expressions. None when the dataset is not in the export."""
    if not isinstance(ref, dict):
        return None
    name = ref.get("referenceName") or ""
    ds = f.datasets.get(name)
    if ds is None:
        return None
    ls = ds.linked_service if ds.linked_service and ds.linked_service in f.linked_services else ""
    key = [_slug(ls) if ls else "adf_datasets", _slug(ds.name)]
    params = ref.get("parameters") or {}
    dynamic = False
    if not isinstance(params, dict):            # an ARM template parameter the loader could not resolve
        return key, True
    if isinstance(ds.parameters, dict) and ds.parameters:
        vals = []
        for p in ds.parameters:
            if p not in params:
                continue
            v = params[p]
            if _literal(v):
                vals.append(_slug(v))
            else:
                dynamic = True
        if vals and not dynamic:
            key.append("_".join(vals))
    return key, dynamic


def kinds(f: Factory, dataset: str) -> list[str]:
    ds = f.datasets.get(dataset)
    if ds is None:
        return []
    out = []
    ls = f.linked_services.get(ds.linked_service)
    if ls is not None and LS_KIND.get(ls.type):
        out.append(LS_KIND[ls.type])
    fmt = FORMAT_KIND.get(ds.type) or ("table" if ds.type.endswith("Table") or ds.type.endswith("Object") else "")
    if fmt and fmt not in out:
        out.append(fmt)
    return out[:3]


def metadata(f: Factory, dataset: str) -> dict:
    """What the asset page shows about the dataset: its linked service, its type, and the table or the location it names."""
    ds = f.datasets.get(dataset)
    if ds is None:
        return {}
    md = {"adf_dataset": ds.name, "adf_dataset_type": ds.type}
    ls = f.linked_services.get(ds.linked_service)
    if ls is not None:
        md["adf_linked_service"] = f"{ls.name} ({ls.type})"
    props = ds.props if isinstance(ds.props, dict) else {}
    tbl = ".".join(str(props[k]) for k in ("schema", "table") if _literal(props.get(k))) or (str(props["tableName"]) if _literal(props.get("tableName")) else "")
    if tbl:
        md["table"] = tbl
    loc = props.get("location") if isinstance(props.get("location"), dict) else {}
    path = "/".join(str(loc[k]) for k in ("container", "fileSystem", "bucketName", "folderPath", "fileName") if _literal(loc.get(k)))
    if path:
        md["path"] = path
    if isinstance(ds.parameters, dict) and ds.parameters:
        md["adf_parameters"] = ", ".join(map(str, ds.parameters))
    return md


def _walk(acts):
    for a in acts:
        yield a
        tp = a.props if isinstance(a.props, dict) else {}
        for k in ("activities", "ifTrueActivities", "ifFalseActivities", "defaultActivities"):
            yield from _walk(parse_activities(tp.get(k)))
        for c in tp.get("cases") or []:
            if isinstance(c, dict):
                yield from _walk(parse_activities(c.get("activities")))


def usage(f: Factory, acts: list[Activity]) -> Usage:
    """The datasets these activities (and the activities nested in them) read and write. A deactivated activity reads and writes nothing."""
    u = Usage()

    def add(lst, ref, a):
        k = dataset_key(f, ref)
        if k is not None:
            lst.append(Ref(k[0], ref["referenceName"], a.name, k[1]))      # dataset_key returns None unless ref is a dict naming a known dataset

    for a in _walk(acts):
        if a.inactive:
            continue
        tp = a.props if isinstance(a.props, dict) else {}
        if a.type == "Copy":
            for r in a.inputs if isinstance(a.inputs, list) else []:
                add(u.reads, r, a)
            for r in a.outputs if isinstance(a.outputs, list) else []:
                add(u.writes, r, a)
        elif a.type in ("Lookup", "GetMetadata", "Validation") and isinstance(tp.get("dataset"), dict):
            add(u.reads, tp["dataset"], a)
        elif a.type == "ExecuteDataFlow":
            d = f.data_flow_defs.get(((tp.get("dataflow") or {}).get("referenceName")) or "") or {}
            for s in d.get("sources") or []:
                if isinstance(s, dict) and isinstance(s.get("dataset"), dict):
                    add(u.reads, s["dataset"], a)
            for s in d.get("sinks") or []:
                if isinstance(s, dict) and isinstance(s.get("dataset"), dict):
                    add(u.writes, s["dataset"], a)
    return u


def reachable(edges: dict[str, set[str]], start: str, goal: str) -> bool:
    """Whether `goal` is upstream of `start` along `edges` (asset -> the assets it depends on)."""
    seen, todo = set(), [start]
    while todo:
        n = todo.pop()
        if n == goal:
            return True
        if n in seen:
            continue
        seen.add(n)
        todo.extend(edges.get(n, ()))
    return False
