"""Shared helpers for the rewritten units: run a Synapse Spark job definition or notebook, or a Fabric item, and wait for it.

Credentials come from the environment only (AZURE_TENANT_ID / AZURE_CLIENT_ID / AZURE_CLIENT_SECRET, else DefaultAzureCredential). Workspaces and items are named, never ids from an
export: a Fabric git export holds logicalIds, not deployed ids, so items are looked up by display name (FABRIC_ITEM_<NAME> set to an id skips the lookup)."""
import os
import re
import time
import uuid

import dagster as dg

# Synapse node sizes (https://learn.microsoft.com/azure/synapse-analytics/spark/apache-spark-pool-configurations): the memory a Spark job asks for per node size
SYNAPSE_SIZES = {"Small": (4, "28g"), "Medium": (8, "56g"), "Large": (16, "112g"), "XLarge": (32, "224g"), "XXLarge": (64, "400g")}


def _credential():
    from azure.identity import ClientSecretCredential, DefaultAzureCredential
    env = [os.environ.get(k) for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET")]
    return ClientSecretCredential(*env) if all(env) else DefaultAzureCredential()


def required_env(name: str) -> str:
    v = os.environ.get(name, "")
    if not v:
        raise dg.Failure(f"set {name}")
    return v


def synapse_client(workspace: str):
    from azure.synapse.artifacts import ArtifactsClient
    return ArtifactsClient(credential=_credential(), endpoint=f"https://{workspace}.dev.azuresynapse.net")


def run_spark_job_definition(context, workspace: str, definition: str, args: list[str] | None = None, pool: str | None = None,
                             executor_size: str | None = None, driver_size: str | None = None, num_executors: int | None = None) -> dict:
    """Run a Synapse Spark job definition. With no override it runs as saved (execute); with overrides the saved definition is read, changed in memory and submitted
    without saving it (debug), which is how a pipeline's SparkJob overrides apply: the saved definition is never modified."""
    from azure.synapse.artifacts.models import BigDataPoolReference
    client = synapse_client(workspace)
    overrides = any(x is not None for x in (args, pool, executor_size, driver_size, num_executors))
    if not overrides:
        job = client.spark_job_definition.begin_execute_spark_job_definition(definition).result()
    else:
        res = client.spark_job_definition.get_spark_job_definition(definition)
        jp = res.properties.job_properties
        if args is not None:
            jp.args = list(args)
        if pool:
            res.properties.target_big_data_pool = BigDataPoolReference(type="BigDataPoolReference", reference_name=pool)
        if executor_size:
            jp.executor_cores, jp.executor_memory = SYNAPSE_SIZES[executor_size]
        if driver_size:
            jp.driver_cores, jp.driver_memory = SYNAPSE_SIZES[driver_size]
        if num_executors is not None:
            jp.num_executors = int(num_executors)
        job = client.spark_job_definition.begin_debug_spark_job_definition(res).result()
    context.log.info(f"Spark job definition {definition!r}: batch {job.id} ended {job.result} (state {job.state})")
    if str(job.result) != "Succeeded":
        raise dg.Failure(f"Spark job definition {definition!r} (batch {job.id}) ended {job.result}")
    return {"batch_id": job.id, "result": str(job.result), "app_id": job.app_id}


def run_synapse_notebook(context, workspace: str, notebook: str, params: dict | None = None, timeout_s: int = 43200, poll_s: int = 15) -> dict:
    """A Synapse notebook run: run_notebook.begin_create_run, then get_status until success / error / dead / killed. params is {name: (type, value)}."""
    from azure.synapse.artifacts.models import RunNotebookParameter, RunNotebookRequest
    client = synapse_client(workspace)
    nb = client.notebook.get_notebook(notebook)
    run_id = str(uuid.uuid4())
    req = RunNotebookRequest(notebook=nb, parameters={k: RunNotebookParameter(type=t, value=v) for k, (t, v) in (params or {}).items()} or None)
    client.run_notebook.begin_create_run(run_id, req).result()
    waited = 0
    while True:
        res = getattr(client.run_notebook.get_status(run_id), "result", None)
        st = getattr(res, "run_status", None)
        if st in ("success", "error", "dead", "killed"):
            if st != "success":
                raise dg.Failure(f"notebook {notebook!r} (run {run_id}) ended {st}")
            return {"run_id": run_id, "exit_value": getattr(res, "exit_value", None)}
        if waited >= timeout_s:
            raise dg.Failure(f"notebook {notebook!r} (run {run_id}) did not finish in {timeout_s} s (last status {st})")
        time.sleep(poll_s)
        waited += poll_s


def fabric_workspace(workspace_id: str):
    from dagster_community_components import FabricWorkspaceResource
    return FabricWorkspaceResource(workspace_id=workspace_id, tenant_id_env_var="AZURE_TENANT_ID", client_id_env_var="AZURE_CLIENT_ID",
                                   client_secret_env_var="AZURE_CLIENT_SECRET")


def fabric_item_id(res, item_name: str, item_type: str) -> str:
    override = os.environ.get("FABRIC_ITEM_" + re.sub(r"\W", "_", item_name).upper())
    if override:
        return override
    found = [i for i in res.list_items(item_type) if i.get("displayName") == item_name]
    if not found:
        raise dg.Failure(f"no {item_type} named {item_name!r} in the workspace")
    return found[0]["id"]


def run_fabric_item(context, workspace_id: str, item_name: str, item_type: str, params: dict | None = None, timeout_s: int = 43200, poll_s: int = 15) -> dict:
    """Run a Fabric notebook or Dataflow Gen2 by display name through the registry's FabricWorkspaceResource and wait for it; anything but Completed fails."""
    from types import SimpleNamespace
    res = fabric_workspace(workspace_id)
    item_id = fabric_item_id(res, item_name, item_type)
    url = res.trigger_item_run(item_id, item_type, params or None)
    state = res.wait_for_run(url, max_wait_seconds=timeout_s, poll_interval=poll_s, log=SimpleNamespace(info=context.log.info))
    if state.get("status") != "Completed":
        raise dg.Failure(f"Fabric {item_type} {item_name!r} ended {state.get('status')}: {state.get('failureReason') or state}")
    return {"job_instance_id": state.get("id"), "status": "Completed"}
