"""Normalized model of an Azure Data Factory: everything downstream works on this, never on raw JSON files."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Activity:
    name: str
    type: str
    depends_on: list[tuple[str, list[str]]] = field(default_factory=list)   # (activity, [Succeeded|Failed|Skipped|Completed])
    props: Any = field(default_factory=dict)       # typeProperties (a str when an ARM deploy-time parameter could not be resolved)
    policy: dict = field(default_factory=dict)
    description: str = ""
    linked_service: str = ""                       # activity-level linkedServiceName reference
    inputs: list[dict] = field(default_factory=list)
    outputs: list[dict] = field(default_factory=list)
    inactive: str = ""                             # "state": "Inactive" in ADF: not run, its status is this (onInactiveMarkAs: Succeeded, Failed, Skipped)


@dataclass
class Pipeline:
    name: str
    parameters: dict[str, dict] = field(default_factory=dict)   # name -> {type, defaultValue}
    variables: dict[str, dict] = field(default_factory=dict)
    activities: list[Activity] = field(default_factory=list)
    folder: str = ""
    description: str = ""
    concurrency: int | None = None
    notes: list[str] = field(default_factory=list)
    annotations: list[str] = field(default_factory=list)


@dataclass
class Trigger:
    name: str
    type: str                                      # ScheduleTrigger | TumblingWindowTrigger | BlobEventsTrigger | ...
    state: str = ""                                # runtimeState: Started | Stopped
    pipelines: list[dict] = field(default_factory=list)   # [{name, parameters}]
    props: dict = field(default_factory=dict)


@dataclass
class LinkedService:
    name: str
    type: str
    props: dict = field(default_factory=dict)      # typeProperties with every secret removed
    connect_via: str = ""                          # integration runtime reference (self-hosted ones reach private networks)
    redacted: int = 0                              # how many secret values were dropped
    parameters: dict = field(default_factory=dict)  # name -> {type, defaultValue}: read in typeProperties as @linkedService().name


@dataclass
class Dataset:
    name: str
    type: str
    linked_service: str = ""
    props: dict = field(default_factory=dict)
    parameters: dict = field(default_factory=dict)
    ls_parameters: dict = field(default_factory=dict)   # the values the dataset passes its linked service's parameters (linkedServiceName.parameters)


@dataclass
class Factory:
    pipelines: dict[str, Pipeline] = field(default_factory=dict)
    triggers: dict[str, Trigger] = field(default_factory=dict)
    linked_services: dict[str, LinkedService] = field(default_factory=dict)
    datasets: dict[str, Dataset] = field(default_factory=dict)
    data_flows: dict[str, str] = field(default_factory=dict)     # name -> type
    data_flow_defs: dict[str, dict] = field(default_factory=dict)   # name -> typeProperties (sources, sinks, script)
    global_parameters: dict[str, dict] = field(default_factory=dict)  # name -> {type, value}, from the factory's own definition
    warnings: list[str] = field(default_factory=list)
    # Synapse and Fabric (see platforms.py): which services the export came from, the Synapse workspace name, workspace artifacts (notebooks, Spark job
    # definitions, SQL scripts, Fabric items) for the report, Fabric items by logicalId, and what the normalization changed
    platforms: list = field(default_factory=list)           # "synapse", "fabric" (a list, so the model stays JSON-serializable)
    workspace: str = ""
    artifacts: dict[str, dict] = field(default_factory=dict)
    fabric_items: dict[str, dict] = field(default_factory=dict)
    fabric_pipelines: dict[str, dict] = field(default_factory=dict)
    fabric_schedules: dict[str, list] = field(default_factory=dict)
    platform_notes: list[str] = field(default_factory=list)

    def mark_platform(self, name: str) -> None:
        if name not in self.platforms:
            self.platforms.append(name)


# ADF matches activity type names without regard to case (Microsoft's own Filter sample writes "type": "filter"); the converter compares exact names,
# so a known type is spelled the canonical way when the export is read.
_ACTIVITY_TYPES = {t.lower(): t for t in (
    "AppendVariable", "AzureFunctionActivity", "FabricSparkJobDefinition", "InvokeCopyJob", "InvokePipeline", "KustoQueryLanguage", "Office365Outlook", "SqlPoolStoredProcedure", "Teams", "Copy", "Custom", "DatabricksNotebook", "DatabricksSparkJar", "DatabricksSparkPython", "Delete",
    "ExecuteDataFlow", "ExecutePipeline", "ExecuteSSISPackage", "ExecuteWranglingDataflow", "Fail", "Filter", "ForEach", "GetMetadata", "HDInsightHive",
    "HDInsightMapReduce", "HDInsightPig", "HDInsightSpark", "HDInsightStreaming", "IfCondition", "Lookup", "PBISemanticModelRefresh", "RefreshDataflow",
    "Script", "SetVariable", "SparkJob", "SqlServerStoredProcedure", "Switch", "SynapseNotebook", "TridentNotebook", "Until", "Validation", "Wait",
    "WebActivity", "WebHook")}


_INACTIVE_MARKS = {"succeeded": "Succeeded", "failed": "Failed", "skipped": "Skipped"}


def parse_activity(d: dict) -> Activity:
    deps = []
    for dep in d.get("dependsOn") or []:
        if isinstance(dep, dict) and dep.get("activity"):
            deps.append((dep["activity"], list(dep.get("dependencyConditions") or ["Succeeded"])))
    ls = d.get("linkedServiceName") or {}
    return Activity(
        name=d.get("name", ""), type=_ACTIVITY_TYPES.get(str(d.get("type", "")).lower(), d.get("type", "")), depends_on=deps, props=d.get("typeProperties", {}),
        policy=d.get("policy") if isinstance(d.get("policy"), dict) else {}, description=d.get("description", ""),
        linked_service=ls.get("referenceName", "") if isinstance(ls, dict) else "",
        inputs=[x for x in d.get("inputs") or [] if isinstance(x, dict)],
        outputs=[x for x in d.get("outputs") or [] if isinstance(x, dict)],
        inactive=(_INACTIVE_MARKS.get(str(d.get("onInactiveMarkAs") or "Succeeded").lower(), "Succeeded")
                  if str(d.get("state") or "").lower() == "inactive" else ""),
    )


def parse_activities(lst) -> list[Activity]:
    return [parse_activity(a) for a in lst if isinstance(a, dict)] if isinstance(lst, list) else []
