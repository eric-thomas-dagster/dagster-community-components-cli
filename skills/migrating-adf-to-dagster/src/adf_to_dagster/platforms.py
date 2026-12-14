"""Azure Synapse and Microsoft Fabric pipelines, read into the same Factory model as ADF.

Synapse and Fabric pipelines are ADF's pipeline language with a few differences. Everything here rewrites those differences into ADF's own shapes
before the rest of the converter sees them, so the translation, the split into registry components, the report and the gates are ADF's.

Synapse workspace (git repo or `TemplateForWorkspace.json`):
  * folders pipeline/, dataset/ (integration datasets), linkedService/, trigger/, dataflow/ are ADF's JSON; notebook/, sparkJobDefinition/, sqlscript/,
    kqlscript/, bigDataPool/, integrationRuntime/, credential/ are workspace artifacts (recorded, reported, not converted on their own)
  * the workspace name comes from the default linked services (`<ws>-WorkspaceDefaultStorage`, `<ws>-WorkspaceDefaultSqlServer`) or the template's
    `workspaceName` parameter; a SynapseNotebook / SparkJob activity in a workspace pipeline has no linked service and runs in that workspace
  * SqlPoolStoredProcedure (the `sqlPool` reference sits next to typeProperties) becomes a SqlServerStoredProcedure on a linked service made for the
    dedicated SQL pool (`SqlPool_<pool>`, an AzureSqlDW connection, ADF_CONN_SQLPOOL_<POOL>)

Fabric (git integration: one `<displayName>.<Type>/` folder per item with a `.platform` file):
  * DataPipeline items: `pipeline-content.json` is `{"properties": {...}}` with no name (the name is the display name) and an optional `.schedules`
  * datasets and linked services are inline (`datasetSettings`, an activity-level `linkedService` / `connectionSettings`) or a connection GUID
    (`externalReferences.connection`) that lives outside git. Each is turned into a Dataset / LinkedService in the model, named after the activity
  * Lakehouse files are OneLake (ADLS Gen2 API): an AzureBlobFS location whose file system is the workspace and whose folder is `<lakehouse>.Lakehouse/Files/...`
  * a Warehouse (DataWarehouse), a Fabric SQL database or a SQL connection is a SQL linked service (AzureSqlDW / AzureSqlDatabase family)
  * item references are git logicalIds with the all-zero workspace for "this workspace": they are resolved to display names (ExecutePipeline /
    InvokePipeline of a pipeline in the export become ADF's ExecutePipeline by name; a notebook, dataflow or Spark job definition is looked up by name
    at run time, because a logicalId is not the item id of any deployed workspace)
  * `.schedules` become ScheduleTriggers (Cron = every N minutes; Daily / Weekly times; Monthly day or ordinal weekday)
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ZERO = "00000000-0000-0000-0000-000000000000"
_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_NESTED = ("activities", "ifTrueActivities", "ifFalseActivities", "defaultActivities")

# Fabric spells a few activity types two ways (the REST definition article and real exports differ); the converter uses one
FABRIC_ALIASES = {"refreshdataflow": "RefreshDataflow", "sparkjobdefinition": "FabricSparkJobDefinition", "fabricsparkjobdefinition": "FabricSparkJobDefinition",
                  "office365email": "Office365Outlook", "microsoftteams": "Teams", "kql": "KustoQueryLanguage"}


def is_guid(v) -> bool:
    return isinstance(v, str) and bool(_GUID.match(v))


def safe(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z_]+", "_", str(s)).strip("_") or "x"


# ------------------------------------------------------------------------------------------------------------------------------------------------
# Synapse
# ------------------------------------------------------------------------------------------------------------------------------------------------

# folders only a Synapse workspace has (integrationRuntime/, credential/, managedVirtualNetwork/ are in ADF repos too, so they say nothing)
SYNAPSE_ARTIFACT_DIRS = {"notebook": "notebook", "sparkjobdefinition": "sparkJobDefinition", "sqlscript": "sqlscript", "kqlscript": "kqlscript",
                         "bigdatapool": "bigDataPool", "sparkconfiguration": "sparkConfiguration"}
SYNAPSE_ARM_KINDS = {"notebooks": "notebook", "sparkjobdefinitions": "sparkJobDefinition", "sqlscripts": "sqlscript", "kqlscripts": "kqlscript",
                     "bigdatapools": "bigDataPool", "sparkconfigurations": "sparkConfiguration"}


def synapse_artifact(f, kind: str, name: str, props: dict, source: str) -> None:
    """Record a workspace artifact (notebook, Spark job definition, SQL script, ...) with what the report needs to say about it."""
    info: dict = {"kind": kind, "name": name, "source": source}
    if kind == "notebook":
        meta = props.get("metadata") or {}
        info["language"] = ((meta.get("language_info") or {}).get("name") or (meta.get("kernelspec") or {}).get("name") or "")
        info["pool"] = (props.get("bigDataPool") or {}).get("referenceName", "") if isinstance(props.get("bigDataPool"), dict) else ""
        cells = props.get("cells") or []
        info["cells"] = len(cells) if isinstance(cells, list) else 0
        info["parameters_cell"] = any("parameters" in ((c.get("metadata") or {}).get("tags") or []) for c in cells if isinstance(c, dict)) if isinstance(cells, list) else False
    elif kind == "sparkJobDefinition":
        jp = props.get("jobProperties") or {}
        info.update(language=props.get("language", ""), pool=(props.get("targetBigDataPool") or {}).get("referenceName", ""),
                    file=jp.get("file", ""), class_name=jp.get("className", ""))
    elif kind in ("sqlscript", "kqlscript"):
        content = props.get("content") or {}
        conn = content.get("currentConnection") or {}
        info.update(query=str(content.get("query") or ""), database=conn.get("databaseName", ""), pool=conn.get("poolName", ""))
    f.artifacts[f"{kind}/{name}"] = info
    f.mark_platform("synapse")


def synapse_workspace_name(f) -> str:
    for n in f.linked_services:
        m = re.match(r"^(.+)-WorkspaceDefault(Storage|SqlServer)$", n)
        if m:
            return m.group(1)
    return ""


def _synapse_activity(a: dict, f) -> None:
    if str(a.get("type", "")).lower() != "sqlpoolstoredprocedure":
        return
    pool = (a.get("sqlPool") or {}).get("referenceName") if isinstance(a.get("sqlPool"), dict) else None
    if not isinstance(pool, str) or not pool or pool.startswith("@"):
        a["type"] = "SqlServerStoredProcedure"
        a.setdefault("description", "")
        a["linkedServiceName"] = {"referenceName": "SqlPool_unknown", "type": "LinkedServiceReference"}
        _sql_pool_ls(f, "unknown")
        return
    a["type"] = "SqlServerStoredProcedure"
    a["linkedServiceName"] = {"referenceName": f"SqlPool_{safe(pool)}", "type": "LinkedServiceReference"}
    a.pop("sqlPool", None)
    _sql_pool_ls(f, pool)
    f.platform_notes.append(f"SqlPoolStoredProcedure {a.get('name')!r}: runs on dedicated SQL pool {pool!r} through the connection ADF_CONN_SQLPOOL_{safe(pool).upper()}")


def _sql_pool_ls(f, pool: str) -> None:
    from .model import LinkedService
    name = f"SqlPool_{safe(pool)}"
    if name not in f.linked_services:
        ws = f.workspace or "<workspace>"
        f.linked_services[name] = LinkedService(name=name, type="AzureSqlDW", props={
            "connectionString": f"Data Source=tcp:{ws}.sql.azuresynapse.net,1433;Initial Catalog={pool}", "synthesized": f"Synapse dedicated SQL pool {pool}"})


# ------------------------------------------------------------------------------------------------------------------------------------------------
# Fabric
# ------------------------------------------------------------------------------------------------------------------------------------------------

def read_platform(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    meta = d.get("metadata") if isinstance(d, dict) else None
    if not isinstance(meta, dict) or not meta.get("type"):
        return None
    return {"type": str(meta["type"]), "name": str(meta.get("displayName") or p.parent.name.rsplit(".", 1)[0]),
            "description": str(meta.get("description") or ""), "logicalId": str((d.get("config") or {}).get("logicalId") or ""), "dir": p.parent}


def load_fabric(root: Path, f) -> set[Path]:
    """Read every Fabric item folder under root. Returns the folders read, so the ADF reader skips their JSON files."""
    items = []
    for p in sorted(root.rglob(".platform")):
        it = read_platform(p)
        if it:
            items.append(it)
    if not items:
        return set()
    f.mark_platform("fabric")
    for it in items:
        f.fabric_items[it["logicalId"] or f"{it['type']}/{it['name']}"] = {k: (str(v) if k == "dir" else v) for k, v in it.items()}
        f.artifacts[f"{it['type']}/{it['name']}"] = {"kind": it["type"], "name": it["name"], "source": str(it["dir"]), "logicalId": it["logicalId"],
                                                      **_item_details(it)}
    for it in items:
        if it["type"] != "DataPipeline":
            continue
        pc = it["dir"] / "pipeline-content.json"
        try:
            d = json.loads(pc.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            f.warnings.append(f"{pc}: not readable as JSON ({e})")
            continue
        props = d.get("properties") if isinstance(d, dict) else None
        if not isinstance(props, dict):
            f.warnings.append(f"{pc}: no properties object")
            continue
        f.fabric_pipelines[it["name"]] = props
        sch = it["dir"] / ".schedules"
        if sch.exists():
            try:
                f.fabric_schedules[it["name"]] = json.loads(sch.read_text(encoding="utf-8-sig")).get("schedules") or []
            except (OSError, ValueError, AttributeError) as e:
                f.warnings.append(f"{sch}: not readable ({e})")
    return {it["dir"] for it in items}


def _item_details(it: dict) -> dict:
    d, t = it["dir"], it["type"]
    out: dict = {}
    if t == "Notebook":
        src = next((p for p in sorted(d.glob("notebook-content.*"))), None)
        if src is not None:
            out["file"] = src.name
            text = src.read_text(encoding="utf-8-sig", errors="replace")
            out["language"] = {".py": "python", ".sql": "sql", ".scala": "scala", ".r": "r"}.get(src.suffix.lower(), src.suffix)
            out["cells"] = len(re.findall(r"^(#|--|//) (PARAMETERS )?CELL \*", text, re.M))
            out["parameters_cell"] = bool(re.search(r"^(#|--|//) PARAMETERS CELL \*", text, re.M))
    elif t == "Dataflow":
        m = d / "mashup.pq"
        if m.exists():
            text = m.read_text(encoding="utf-8-sig", errors="replace")
            out["queries"] = len(re.findall(r"^\s*shared\s+", text, re.M))
            out["sources"] = sorted(set(re.findall(r"\b(Sql\.Database|Lakehouse\.Contents|Csv\.Document|Web\.Contents|SharePoint\.\w+|Excel\.Workbook|Odbc\.\w+|OData\.Feed|Fabric\.Warehouse)\b", text)))
    elif t == "SparkJobDefinition":
        sj = d / "SparkJobDefinitionV1.json"
        if sj.exists():
            try:
                j = json.loads(sj.read_text(encoding="utf-8-sig"))
                out.update(language=j.get("language", ""), file=j.get("executableFile", ""), main_class=j.get("mainClass", ""))
            except ValueError:
                pass
    elif t == "Warehouse":
        out["tables"] = len(list(d.rglob("Tables/*.sql")))
    return out


class FabricNormalizer:
    """Rewrites one Fabric pipeline's activities into ADF shapes (in place), adding the datasets and linked services they imply to the factory."""

    def __init__(self, f, pipeline: str):
        self.f, self.pipeline = f, pipeline

    # item references -------------------------------------------------------------------------------------------------------------------------
    def item(self, item_id, ws) -> dict | None:
        """The item in the export a reference points at (same workspace only)."""
        if not is_guid(item_id) or (ws not in (None, "", ZERO) and not _here(ws)):
            return None
        return self.f.fabric_items.get(item_id)

    def note(self, msg: str) -> None:
        self.f.platform_notes.append(f"{self.pipeline}: {msg}")

    # linked services --------------------------------------------------------------------------------------------------------------------------
    def linked_service(self, ls: dict | None, conn: str | None, hint: str = "") -> str:
        """The name of the model linked service for an inline linkedService / connectionSettings object or a connection GUID ('' when neither)."""
        from .model import LinkedService
        from .loader import redact
        if isinstance(ls, dict) and isinstance(ls.get("properties"), dict):
            props = ls["properties"]
            typ = str(props.get("type") or "")
            tp = props.get("typeProperties") if isinstance(props.get("typeProperties"), dict) else {}
            ext = (props.get("externalReferences") or {}).get("connection") if isinstance(props.get("externalReferences"), dict) else None
            art = tp.get("artifactId")
            target = self.item(art, tp.get("workspaceId")) if art else None
            base = (target or {}).get("name") or ls.get("name") or typ
            name = safe(base)
            n = [0]
            tp = redact(tp, n)
            if typ == "Lakehouse":
                ws = tp.get("workspaceId")
                self.f.linked_services.setdefault(name, LinkedService(name=name, type="AzureBlobFS", props={
                    "url": "https://onelake.dfs.fabric.microsoft.com/", "fabric": "Lakehouse", "lakehouse": base, "workspaceId": ws or ZERO,
                    "artifactId": art or "", "rootFolder": tp.get("rootFolder", "")}))
            elif typ in ("DataWarehouse", "FabricSqlDatabase", "SqlAnalyticsEndpoint"):
                db = base if typ != "FabricSqlDatabase" else base
                self.f.linked_services.setdefault(name, LinkedService(name=name, type="AzureSqlDW" if typ != "FabricSqlDatabase" else "AzureSqlDatabase", props={
                    "connectionString": f"Data Source={tp.get('endpoint') or '<sql endpoint>'};Initial Catalog={db}", "fabric": typ,
                    **({"connection": ext} if ext else {})}, redacted=n[0]))
            else:
                self.f.linked_services.setdefault(name, LinkedService(name=name, type=typ or "FabricConnection",
                                                                      props={**tp, "fabric": typ, **({"connection": ext} if ext else {})}, redacted=n[0]))
            return name
        if is_guid(conn):
            name = "Connection_" + conn.split("-")[0]
            # a dataset on an HTTP location says the connection is an HTTP server (its url is to be supplied); anything else stays a bare connection
            typ = "HttpServer" if hint == "HttpServerLocation" else "FabricConnection"
            self.f.linked_services.setdefault(name, LinkedService(name=name, type=typ, props={"connection": conn, "fabric": "connection", "kind": hint,
                                                                                              **({"authenticationType": "Anonymous"} if typ == "HttpServer" else {})}))
            return name
        return ""

    # datasets ---------------------------------------------------------------------------------------------------------------------------------
    def dataset(self, ds: dict, act: str, side: str) -> str:
        from .model import Dataset
        from .loader import redact
        name = safe(f"{self.pipeline}__{act}__{side}")
        loc0 = (ds.get("typeProperties") or {}).get("location") if isinstance(ds.get("typeProperties"), dict) else None
        hint = str(loc0.get("type")) if isinstance(loc0, dict) and loc0.get("type") else str(ds.get("type") or "")
        ls_name = self.linked_service(ds.get("linkedService"), (ds.get("externalReferences") or {}).get("connection")
                                      if isinstance(ds.get("externalReferences"), dict) else None, hint=hint)
        typ = str(ds.get("type") or "")
        n = [0]
        tp = redact(ds.get("typeProperties") if isinstance(ds.get("typeProperties"), dict) else {}, n)
        tp = json.loads(json.dumps(tp))
        loc = tp.get("location")
        ls = self.f.linked_services.get(ls_name)
        if isinstance(loc, dict) and loc.get("type") == "LakehouseLocation" and ls is not None and ls.props.get("fabric") == "Lakehouse":
            root = ls.props.get("rootFolder") or "Files"
            folder = loc.get("folderPath")
            prefix = f"{ls.props['lakehouse']}.Lakehouse/{root}"
            ws = ls.props.get("workspaceId")
            loc["type"] = "AzureBlobFSLocation"
            loc["fileSystem"] = ws if is_guid(ws) and ws != ZERO else {"value": "@pipeline().DataFactory", "type": "Expression"}
            if isinstance(folder, dict):
                loc["folderPath"] = {"value": f"@concat('{prefix}/', {_expr_body(folder)})", "type": "Expression"}
            else:
                loc["folderPath"] = "/".join(x for x in (prefix, str(folder or "").strip("/")) if x)
        if typ == "DataWarehouseTable":
            typ = "AzureSqlDWTable"
        if typ == "LakehouseTable":
            typ = "LakehouseTable"
        self.f.datasets[name] = Dataset(name=name, type=typ, linked_service=ls_name, props=tp, parameters=ds.get("parameters") or {})
        return name

    # activities -------------------------------------------------------------------------------------------------------------------------------
    def activity(self, a: dict) -> None:
        t = str(a.get("type", ""))
        if t.lower() in FABRIC_ALIASES:
            t = a["type"] = FABRIC_ALIASES[t.lower()]
        tp = a.get("typeProperties") if isinstance(a.get("typeProperties"), dict) else {}
        # an activity-level linked service / connection becomes linkedServiceName
        ext = (a.get("externalReferences") or {}).get("connection") if isinstance(a.get("externalReferences"), dict) else None
        if not a.get("linkedServiceName"):
            ls = a.get("linkedService") or a.get("connectionSettings")
            nm = self.linked_service(ls, ext if t not in _FABRIC_ITEM_CALLS else None, hint=t)
            if nm:
                a["linkedServiceName"] = {"referenceName": nm, "type": "LinkedServiceReference"}
        if t == "Copy":
            for side, key in (("source", "inputs"), ("sink", "outputs")):
                s = tp.get(side)
                if isinstance(s, dict) and isinstance(s.get("datasetSettings"), dict):
                    ds = s.pop("datasetSettings")
                    a[key] = [{"referenceName": self.dataset(ds, a.get("name", ""), side), "type": "DatasetReference"}]
                    self._table_types(s, side)
        elif t in ("Lookup", "GetMetadata", "Delete", "Validation") and isinstance(tp.get("datasetSettings"), dict):
            tp["dataset"] = {"referenceName": self.dataset(tp.pop("datasetSettings"), a.get("name", ""), "dataset"), "type": "DatasetReference"}
            if isinstance(tp.get("source"), dict):
                self._table_types(tp["source"], "source")
        elif t == "ExecutePipeline":
            ref = (tp.get("pipeline") or {}).get("referenceName") if isinstance(tp.get("pipeline"), dict) else None
            target = self.item(ref, None)
            if target and target["type"] == "DataPipeline":
                tp["pipeline"]["referenceName"] = target["name"]
        elif t == "InvokePipeline":
            pid, ws = tp.get("pipelineId"), tp.get("workspaceId")
            target = self.item(pid, ws)
            if target and target["type"] == "DataPipeline" and str(tp.get("operationType", "InvokeFabricPipeline")) == "InvokeFabricPipeline":
                a["type"] = "ExecutePipeline"
                a["typeProperties"] = {"pipeline": {"referenceName": target["name"], "type": "PipelineReference"}, "parameters": tp.get("parameters") or {},
                                       "waitOnCompletion": tp.get("waitOnCompletion", True)}
                a.pop("externalReferences", None)
                a.pop("linkedServiceName", None)
        elif t in ("TridentNotebook", "RefreshDataflow", "FabricSparkJobDefinition", "PBISemanticModelRefresh", "InvokeCopyJob"):
            key = {"TridentNotebook": "notebookId", "RefreshDataflow": "dataflowId", "FabricSparkJobDefinition": "sparkJobDefinitionId",
                   "PBISemanticModelRefresh": "datasetId", "InvokeCopyJob": "copyJobId"}[t]
            ws = tp.get("workspaceId", tp.get("groupId"))
            target = self.item(tp.get(key), ws)
            if target:
                tp["itemName"] = target["name"]                              # resolved by display name at run time (a logicalId is not a deployed id)
                tp["itemType"] = target["type"]
            if _here(ws) or ws in (None, ""):
                tp["sameWorkspace"] = True
        for k in _NESTED:
            if isinstance(tp.get(k), list):
                for sub in tp[k]:
                    if isinstance(sub, dict):
                        self.activity(sub)
        for c in tp.get("cases") or [] if isinstance(tp.get("cases"), list) else []:
            for sub in (c or {}).get("activities") or []:
                if isinstance(sub, dict):
                    self.activity(sub)

    @staticmethod
    def _table_types(s: dict, side: str) -> None:
        """Fabric Warehouse source / sink types are SQL Data Warehouse ones (the converter's SQL families); Lakehouse store settings are ADLS Gen2's."""
        st = str(s.get("type") or "")
        if st in ("DataWarehouseSource", "DataWarehouseSink"):
            s["type"] = st.replace("DataWarehouse", "SqlDW")
            s["fabricType"] = st
        for k in ("storeSettings",):
            ss = s.get(k)
            if isinstance(ss, dict) and ss.get("type") in ("LakehouseReadSettings", "LakehouseWriteSettings"):
                ss["type"] = ss["type"].replace("Lakehouse", "AzureBlobFS")


_FABRIC_ITEM_CALLS = {"TridentNotebook", "RefreshDataflow", "FabricSparkJobDefinition", "InvokePipeline", "InvokeCopyJob", "PBISemanticModelRefresh",
                      "Office365Outlook", "Teams"}


def _here(ws) -> bool:
    if ws == ZERO:
        return True
    return isinstance(ws, dict) and str(ws.get("value", "")).replace(" ", "").lower() == "@pipeline().datafactory"


def _expr_body(v: dict) -> str:
    s = str(v.get("value", ""))
    return s[1:] if s.startswith("@") and not s.startswith("@{") else "'" + s.replace("'", "''") + "'"


def normalize_fabric_pipeline(f, name: str, props: dict) -> dict:
    props = json.loads(json.dumps(props))
    n = FabricNormalizer(f, name)
    for a in props.get("activities") or []:
        if isinstance(a, dict):
            n.activity(a)
    if props.get("libraryVariables"):
        f.platform_notes.append(f"{name}: Fabric variable library values ({', '.join(sorted(props['libraryVariables']))}) are not in the pipeline; "
                                "an expression reading pipeline().libraryVariables is a stub")
    return props


def normalize_synapse_pipeline(f, props: dict) -> dict:
    props = json.loads(json.dumps(props))

    def walk(acts):
        for a in acts or []:
            if not isinstance(a, dict):
                continue
            _synapse_activity(a, f)
            tp = a.get("typeProperties") if isinstance(a.get("typeProperties"), dict) else {}
            for k in _NESTED:
                walk(tp.get(k) if isinstance(tp.get(k), list) else [])
            for c in tp.get("cases") or [] if isinstance(tp.get("cases"), list) else []:
                walk((c or {}).get("activities"))
    walk(props.get("activities") if isinstance(props.get("activities"), list) else [])
    return props


# schedules ----------------------------------------------------------------------------------------------------------------------------------------

_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}


def fabric_schedule_triggers(f, pipeline: str, schedules: list) -> None:
    """Each Fabric schedule of a pipeline as one or more ADF ScheduleTriggers (a list of times whose minutes differ needs one trigger per minute value,
    because ADF's hours x minutes schedule is a cross product)."""
    from .model import Trigger
    for i, s in enumerate(schedules, 1):
        if not isinstance(s, dict):
            continue
        cfg = s.get("configuration") if isinstance(s.get("configuration"), dict) else {}
        typ = str(cfg.get("type") or "")
        base = {"startTime": cfg.get("startDateTime") or "", "endTime": cfg.get("endDateTime") or "", "timeZone": cfg.get("localTimeZoneId") or "UTC"}
        recs: list[dict] = []
        times = [t for t in cfg.get("times") or [] if isinstance(t, str) and re.fullmatch(r"\d{1,2}:\d{2}", t)]
        by_min: dict[int, list[int]] = {}
        for t in times:
            h, m = (int(x) for x in t.split(":"))
            by_min.setdefault(m, []).append(h)
        if typ == "Cron":
            recs.append({**base, "frequency": "Minute", "interval": int(cfg.get("interval") or 1)})
        elif typ in ("Daily", "Weekly") and by_min:
            for m, hs in sorted(by_min.items()):
                sch = {"hours": sorted(hs), "minutes": [m]}
                if typ == "Weekly":
                    sch["weekDays"] = list(cfg.get("weekdays") or [])
                recs.append({**base, "frequency": "Day" if typ == "Daily" else "Week", "interval": 1, "schedule": sch})
        elif typ == "Monthly" and by_min and isinstance(cfg.get("occurrence"), dict):
            occ = cfg["occurrence"]
            for m, hs in sorted(by_min.items()):
                sch = {"hours": sorted(hs), "minutes": [m]}
                if occ.get("occurrenceType") == "DayOfMonth":
                    sch["monthDays"] = [int(occ.get("dayOfMonth") or 1)]
                else:
                    sch["monthlyOccurrences"] = [{"day": occ.get("WeekDay") or occ.get("weekDay"), "occurrence": _ORD.get(str(occ.get("weekIndex", "")).lower())}]
                recs.append({**base, "frequency": "Month", "interval": int(cfg.get("recurrence") or 1), "schedule": sch})
        if not recs:
            f.warnings.append(f"{pipeline}: Fabric schedule {i} ({typ or 'no type'}) could not be read as a recurrence: {cfg}")
            continue
        params = {p.get("name"): p.get("value") for p in cfg.get("parameters") or [] if isinstance(p, dict) and p.get("name")}
        for j, rec in enumerate(recs, 1):
            name = f"{pipeline} schedule {i}" + (f".{j}" if len(recs) > 1 else "")
            f.triggers[name] = Trigger(name=name, type="ScheduleTrigger", state="Started" if s.get("enabled") else "Stopped",
                                       pipelines=[{"name": pipeline, "parameters": params}], props={"recurrence": rec})
            if params:
                f.platform_notes.append(f"{name}: the schedule passes variable references {sorted(params)} as parameters; they are passed as written")
