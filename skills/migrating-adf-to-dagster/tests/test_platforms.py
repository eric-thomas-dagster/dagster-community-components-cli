"""Azure Synapse workspace and Microsoft Fabric git exports, read into the ADF model (platforms.py) and converted by the ADF machinery.

The fixtures (tests/fixtures/synapse, tests/fixtures/fabric) are written for these tests in the shapes of Microsoft's documentation and public sample
repos (see tests/fixtures/README.md, "Synapse and Fabric"); they are not customer exports. External services are stand-ins: DuckDB for SQL, a local
folder served as abfs://, a recording SQL engine for a dedicated SQL pool, and faked Synapse, Fabric and HTTP clients."""
import json
import sys
from pathlib import Path

import dagster as dg
import pytest

from adf_to_dagster import manifest as mf
from adf_to_dagster import platforms
from adf_to_dagster.convert import convert, recurrence_to_cron, render_report, write_project
from adf_to_dagster.loader import load
from adf_to_dagster.validate import execute, validate

FIX = Path(__file__).parent / "fixtures"
_n = [0]


def _project(tmp_path, src, *, factory=None):
    f = factory or load(src)
    _n[0] += 1
    pkg = f"platpkg{_n[0]}"
    result = convert(f, pkg=pkg)
    out = tmp_path / "o"
    write_project(result, out, pkg)
    mf.save(mf.build_manifest(result), out / "migration_manifest.json")
    return f, result, out, pkg


# ---- Synapse --------------------------------------------------------------------------------------------------------------------------------------

def test_synapse_workspace_repo_is_read_with_its_artifacts_and_workspace_name():
    f = load(FIX / "synapse")
    assert f.platforms == ["synapse"] and f.workspace == "contosows"
    assert set(f.pipelines) == {"Ingest Sales", "Score Sales"}
    assert {"notebook/Transform Sales", "sparkJobDefinition/Score Sales", "sqlscript/Fact Sales Row Count"} <= set(f.artifacts)
    assert f.artifacts["notebook/Transform Sales"]["pool"] == "sparkpool01" and f.artifacts["sqlscript/Fact Sales Row Count"]["database"] == "salesdw"
    assert "AutoResolveIntegrationRuntime" not in f.linked_services and "WorkspaceSystemIdentity" not in f.linked_services   # not linked services
    # the dedicated SQL pool procedure is a stored procedure on a connection made for the pool (sqlPool sits beside typeProperties)
    act = next(a for a in f.pipelines["Ingest Sales"].activities if a.name == "Load fact sales")
    assert act.type == "SqlServerStoredProcedure" and act.linked_service == "SqlPool_salesdw"
    ls = f.linked_services["SqlPool_salesdw"]
    assert ls.type == "AzureSqlDW" and "contosows.sql.azuresynapse.net" in ls.props["connectionString"] and "Initial Catalog=salesdw" in ls.props["connectionString"]


def test_an_adf_factory_is_not_taken_for_a_synapse_workspace():
    f = load(FIX / "native")
    assert not f.platforms and not f.workspace and not f.artifacts


def test_synapse_publish_template_is_read_and_names_the_workspace(tmp_path):
    tpl = {"$schema": "https://schema.management.azure.com/schemas/2015-01-01/deploymentTemplate.json#", "contentVersion": "1.0.0.0",
           "parameters": {"workspaceName": {"type": "string", "defaultValue": "contosows"}},
           "variables": {"workspaceId": "[concat('Microsoft.Synapse/workspaces/', parameters('workspaceName'))]"},
           "resources": [
               {"name": "[concat(parameters('workspaceName'), '/Nightly')]", "type": "Microsoft.Synapse/workspaces/pipelines", "apiVersion": "2019-06-01-preview",
                "properties": {"activities": [{"name": "Run nb", "type": "SynapseNotebook", "dependsOn": [],
                                               "typeProperties": {"notebook": {"referenceName": "nightly_clean", "type": "NotebookReference"}}},
                                              {"name": "Proc", "type": "SqlPoolStoredProcedure", "dependsOn": [{"activity": "Run nb", "dependencyConditions": ["Succeeded"]}],
                                               "sqlPool": {"referenceName": "dw01", "type": "SqlPoolReference"}, "typeProperties": {"storedProcedureName": "dbo.p"}}]},
                "dependsOn": ["[concat(variables('workspaceId'), '/notebooks/nightly_clean')]"]},
               {"name": "[concat(parameters('workspaceName'), '/nightly_clean')]", "type": "Microsoft.Synapse/workspaces/notebooks", "apiVersion": "2019-06-01-preview",
                "properties": {"nbformat": 4, "metadata": {"language_info": {"name": "python"}}, "cells": []}}]}
    (tmp_path / "TemplateForWorkspace.json").write_text(json.dumps(tpl), encoding="utf-8")
    f = load(tmp_path)
    assert f.platforms == ["synapse"] and f.workspace == "contosows" and "notebook/nightly_clean" in f.artifacts
    assert [a.type for a in f.pipelines["Nightly"].activities] == ["SynapseNotebook", "SqlServerStoredProcedure"]
    assert f.pipelines["Nightly"].activities[1].linked_service == "SqlPool_dw01"


def test_synapse_conversion_report_and_components(tmp_path):
    f, result, out, pkg = _project(tmp_path, FIX / "synapse")
    report = render_report(result)
    assert "## Source platform" in report and "Azure Synapse workspace `contosows`" in report
    assert "| notebook/Transform Sales | language python, pool sparkpool01, cells 2 | Ingest Sales / Transform sales |" in report
    assert "| sqlscript/Fact Sales Row Count |" in report and "no pipeline in the export" in report
    code = (out / "src" / pkg / "defs" / "ingest_sales" / "pipeline.py").read_text(encoding="utf-8")
    # a notebook name with a space runs on AzureSynapseComponent with an asset_key the converter writes (registry 0.10.232, templates #195); the
    # pipeline is split around it
    assert "adf_synapse_notebook(ctx, 'Transform sales'" not in code
    assert "deps=[dg.AssetKey(['synapse_notebook_Transform_Sales'])]" in code
    y = next((out / "src").rglob("adf_synapse_1/defs.yaml")).read_text(encoding="utf-8")
    assert "- name: Transform Sales\n    asset_key: synapse_notebook_Transform_Sales\n    parameters:\n      region: emea" in y
    assert "- name: Score Sales\n    asset_key: synapse_spark_job_Score_Sales" in y
    assert "EXEC [dbo].[usp_load_fact_sales] @batch_id = :batch_id, @source = :source" in code and "ADF_CONN_SQLPOOL_SALESDW" in code
    # the report survives a regeneration from the manifest
    assert "## Source platform" in mf.render_report(mf.load(out / "migration_manifest.json"))
    # the storage event trigger's Synapse spelling (@trigger().outputs.body.fileName) becomes the sensor's {file_name}
    sensor = next((out / "src").rglob("adf_blobtrigger_new_scoring_file/defs.yaml")).read_text(encoding="utf-8")
    assert "{file_name}" in sensor


def test_a_synapse_notebook_with_a_valid_name_and_literal_parameters_runs_on_azure_synapse_component(tmp_path):
    f = load(FIX / "synapse")
    for a in f.pipelines["Ingest Sales"].activities:
        if a.type == "SynapseNotebook":
            a.props["notebook"]["referenceName"] = "transform_sales"
    _, result, out, pkg = _project(tmp_path, None, factory=f)
    y = next((out / "src").rglob("adf_synapse_1/defs.yaml")).read_text(encoding="utf-8")
    assert "type: dagster_community_components.AzureSynapseComponent" in y and "workspace_name: contosows" in y and "name: transform_sales" in y


def test_synapse_and_fabric_projects_pass_the_gates(tmp_path):
    """Gate 1 (compiles), gate 2 (`dg list defs` loads), gate 3 (assets / schedules match) and gate 4 (a dry run: only the loud stubs fail)."""
    for src, stubs in (("synapse", {"score_sales"}), ("fabric", {"load_sales"})):
        _, _, out, _ = _project(tmp_path / src, FIX / src)
        g = validate(out, mf.load(out / "migration_manifest.json"))
        assert g.ok, (src, g)
        ex = execute(out)
        assert not ex.problem, ex.problem
        failed = {a: r for a, r in ex.ran.items() if not r["ok"]}
        assert all("ADF-CAVEAT" in r["error"] for r in failed.values()), (src, failed)
        assert {a.split("/")[-1] for a in failed} == stubs, (src, failed)


def _fake_artifacts(monkeypatch, calls):
    """azure.synapse.artifacts' ArtifactsClient, recording the notebook run it is asked for."""
    import types
    import azure.synapse.artifacts as art

    class Poller:
        def result(self):
            return None

    class Client:
        def __init__(self, credential, endpoint):
            calls.append(("client", endpoint))
            self.notebook = types.SimpleNamespace(get_notebook=lambda n: calls.append(("get", n)) or {"name": n})
            self.run_notebook = types.SimpleNamespace(
                begin_create_run=lambda rid, req: calls.append(("run", req.notebook["name"], {k: (p.type, p.value) for k, p in (req.parameters or {}).items()})) or Poller(),
                get_status=lambda rid: types.SimpleNamespace(result=types.SimpleNamespace(run_status="success", exit_value="42")))
    monkeypatch.setattr(art, "ArtifactsClient", Client)
    monkeypatch.setenv("AZURE_TENANT_ID", "t")
    monkeypatch.setenv("AZURE_CLIENT_ID", "c")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "s")


def _recording_sql(monkeypatch, seen):
    """A SQLAlchemy URL `recording://` that answers every statement with nothing and records it (a dedicated SQL pool's EXEC runs nowhere else)."""
    import sqlalchemy
    from sqlalchemy import event
    real = sqlalchemy.create_engine

    def create_engine(url, *a, **kw):
        if str(url).startswith("recording://"):
            eng = real("sqlite://")

            @event.listens_for(eng, "before_cursor_execute", retval=True)
            def rec(conn, cursor, statement, parameters, context, executemany):
                seen.append((statement, parameters))
                return "SELECT 1 WHERE 0", ()
            return eng
        return real(url, *a, **kw)
    monkeypatch.setattr(sqlalchemy, "create_engine", create_engine)


def test_synapse_ingest_materializes_with_stand_ins(tmp_path, monkeypatch):
    """The Ingest Sales pipeline asset, really run: the Copy reads DuckDB (as AdventureWorksLT) and writes Parquet to a local folder served as abfs://
    (the workspace's default storage); the notebook run goes to a faked ArtifactsClient; the SQL pool procedure goes to a recording engine."""
    pytest.importorskip("duckdb_engine")
    import duckdb
    import pandas as pd
    from test_registry_adoption import _fake_abfs
    _, _, out, pkg = _project(tmp_path, FIX / "synapse")
    db = tmp_path / "awlt.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create schema SalesLT; create table SalesLT.SalesOrderHeader (SalesOrderID int, CustomerID int, OrderDate date, TotalDue decimal(18,2))")
    con.execute("insert into SalesLT.SalesOrderHeader values (71774, 29847, '2026-06-01', 972.79), (71776, 30072, '2026-06-01', 87.09)")
    con.close()
    lake = tmp_path / "lake"
    _fake_abfs(monkeypatch, lake, {})
    calls, sql = [], []
    _fake_artifacts(monkeypatch, calls)
    _recording_sql(monkeypatch, sql)
    monkeypatch.setenv("ADF_CONN_ADVENTUREWORKSLT", f"duckdb:///{db.as_posix()}")
    monkeypatch.setenv("ADF_FS_CONTOSOWS_WORKSPACEDEFAULTSTORAGE", json.dumps({"account_name": "contosodl"}))
    monkeypatch.setenv("ADF_CONN_SQLPOOL_SALESDW", "recording://salesdw")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    # the notebook runs on AzureSynapseComponent (registry 0.10.232 asset_key), so the pipeline is three assets: copy, notebook, procedure
    keys = [dg.AssetKey("ingest_sales__part1"), dg.AssetKey("synapse_notebook_Transform_Sales"), dg.AssetKey("ingest_sales__part2")]
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=keys, raise_on_error=True)
    assert r.success
    frame = pd.read_parquet(lake / "raw" / "sales" / "orders.parquet")
    assert list(frame["SalesOrderID"]) == [71774, 71776]
    assert ("client", "https://contosows.dev.azuresynapse.net") in calls and ("run", "Transform Sales", {"region": ("string", "emea")}) in calls
    assert any("EXEC [dbo].[usp_load_fact_sales]" in s for s, _ in sql)


# ---- Fabric ---------------------------------------------------------------------------------------------------------------------------------------

def test_fabric_item_folders_are_read_and_references_resolved():
    f = load(FIX / "fabric")
    assert f.platforms == ["fabric"]
    assert set(f.pipelines) == {"Load Sales", "Notify Team", "Score Events"}
    acts = {a.name: a for a in f.pipelines["Load Sales"].activities}
    # the notebook and dataflow are named after their items (git logicalIds are not deployed ids)
    assert acts["Clean sales"].props["itemName"] == "Clean Sales" and acts["Refresh sales prep"].props["itemName"] == "Sales Prep"
    # an InvokePipeline of a pipeline in the export is ADF's ExecutePipeline by name
    assert acts["Notify"].type == "ExecutePipeline" and acts["Notify"].props["pipeline"]["referenceName"] == "Notify Team"
    # inline datasets: Lakehouse files are OneLake (ADLS Gen2), the Warehouse is SQL (SqlDW family), the HTTP connection is an HttpServer to supply
    sink = f.datasets[acts["Download products"].outputs[0]["referenceName"]]
    assert sink.props["location"]["type"] == "AzureBlobFSLocation" and sink.props["location"]["folderPath"] == "SalesLH.Lakehouse/Files/raw"
    assert sink.props["location"]["fileSystem"] == {"value": "@pipeline().DataFactory", "type": "Expression"}
    assert f.linked_services["SalesLH"].props["url"] == "https://onelake.dfs.fabric.microsoft.com/"
    src_ls = f.linked_services[f.datasets[acts["Download products"].inputs[0]["referenceName"]].linked_service]
    assert src_ls.type == "HttpServer" and src_ls.props["connection"] == "e18da205-1457-4fb5-904e-7b853a0fc0c6"
    assert acts["Copy to warehouse"].props["sink"]["type"] == "SqlDWSink" and f.datasets[acts["Copy to warehouse"].outputs[0]["referenceName"]].type == "AzureSqlDWTable"
    assert acts["Load fact sales"].linked_service == "SalesWH" and f.linked_services["SalesWH"].type == "AzureSqlDW"
    assert acts["Count loaded rows"].props["dataset"]["referenceName"] in f.datasets
    assert {"Notebook/Clean Sales", "Dataflow/Sales Prep", "Warehouse/SalesWH", "SemanticModel/Sales Model"} <= set(f.artifacts)
    assert f.artifacts["Dataflow/Sales Prep"]["sources"] == ["Sql.Database"] and f.artifacts["Notebook/Clean Sales"]["parameters_cell"]


def test_fabric_schedules_become_schedule_triggers():
    f = load(FIX / "fabric")
    crons = {n: recurrence_to_cron(t.props["recurrence"])[0] for n, t in f.triggers.items()}
    assert crons == {"Load Sales schedule 1.1": "0 6 * * *", "Load Sales schedule 1.2": "30 18 * * *", "Score Events schedule 1": "*/15 * * * *"}
    assert f.triggers["Load Sales schedule 1.1"].props["recurrence"]["timeZone"] == "Pacific Standard Time"
    assert f.triggers["Score Events schedule 1"].state == "Stopped" and f.triggers["Load Sales schedule 1.1"].state == "Started"


@pytest.mark.parametrize("cfg,cron", [
    ({"type": "Weekly", "times": ["07:15"], "weekdays": ["Monday", "Friday"]}, "15 7 * * 1,5"),
    ({"type": "Monthly", "times": ["02:00"], "recurrence": 1, "occurrence": {"occurrenceType": "DayOfMonth", "dayOfMonth": 15}}, "0 2 15 * *"),
    ({"type": "Monthly", "times": ["02:00"], "recurrence": 1, "occurrence": {"occurrenceType": "OrdinalWeekday", "weekIndex": "Second", "WeekDay": "Tuesday"}}, "0 2 * * 2#2"),
    ({"type": "Cron", "interval": 30}, "*/30 * * * *"),
])
def test_fabric_schedule_shapes(cfg, cron):
    from adf_to_dagster.model import Factory
    f = Factory()
    platforms.fabric_schedule_triggers(f, "P", [{"enabled": True, "jobType": "Execute", "configuration": {"localTimeZoneId": "UTC", **cfg}}])
    (t,) = f.triggers.values()
    assert recurrence_to_cron(t.props["recurrence"])[0] == cron


def test_fabric_conversion_report(tmp_path):
    f, result, out, pkg = _project(tmp_path, FIX / "fabric")
    report = render_report(result)
    assert "Microsoft Fabric workspace" in report and "| Notebook/Clean Sales |" in report and "Load Sales / Clean sales" in report
    code = (out / "src" / pkg / "defs" / "load_sales" / "pipeline.py").read_text(encoding="utf-8")
    assert "adf_fabric_run(ctx, 'Clean sales', 'Notebook'" in code and "item_name='Clean Sales', lookup_type='Notebook'" in code
    assert "adf_fabric_run(ctx, 'Refresh sales prep', 'Dataflow'" in code and "item_name='Sales Prep'" in code
    assert "run_notify_team(" in code                                                    # InvokePipeline in the same workspace runs the converted pipeline
    assert "adf_env('ADF_HTTP_CONNECTION_E18DA205_URL')" in code
    other = (out / "src" / pkg / "defs" / "score_events" / "pipeline.py").read_text(encoding="utf-8")
    assert "adf_fabric_run(ctx, 'Score', 'SparkJobDefinition', 'aa11bb22-cc33-4d44-8e55-ff6677889900', '84912f9a-8d9a-43d0-a945-99e74142a0f2'" in other
    rows = {i.source: i for i in result.items}
    # the Lakehouse -> Warehouse copy would run as fabric_lakehouse_warehouse_copy (0.10.232), but a Failed dependency keeps the pipeline whole: a stub that says so
    assert "Copy 'Copy to warehouse': the pipeline is not split into assets because Mail on failure depends on Load fact sales with Failed" in "; ".join(rows["Load Sales"].notes)
    # registry 0.10.232 / 0.10.234: the KQL command is kusto_command_asset (wishlist row 11), the Copy job a FabricWorkspaceResource run (row 13)
    assert any("runs as kusto_command_asset" in n for n in rows["Score Events"].notes) and any("job type CopyJob" in n for n in rows["Score Events"].notes)
    assert "adf_fabric_run(ctx, 'Daily copy job', 'CopyJob'" in other


def test_fabric_teams_message_goes_to_the_webhook(tmp_path, monkeypatch):
    from test_convert import _http
    _, _, out, pkg = _project(tmp_path, FIX / "fabric")
    sent = _http(monkeypatch, lambda m, u, kw: (200, b"1", {}))
    monkeypatch.setenv("ADF_TEAMS_WEBHOOK_POST_TO_CHANNEL", "https://contoso.webhook.office.com/webhookb2/x")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[dg.AssetKey("notify_team")], raise_on_error=True)
    assert r.success
    (post,) = [s for s in sent if s["method"].upper() == "POST"]
    assert post["url"] == "https://contoso.webhook.office.com/webhookb2/x" and "Sales load finished: 0 rows" in str(post.get("data") or post.get("json"))
    # registry 0.10.232 (templates #207): sent by msteams_resource's post_teams_message, a MessageCard (wishlist row 12)
    assert post["json"]["@type"] == "MessageCard" and "Sales load finished: 0 rows" in post["json"]["text"]


def test_fabric_load_sales_runs_until_its_stub_with_stand_ins(tmp_path, monkeypatch):
    """Load Sales, really run: the HTTP file lands in the Lakehouse (a local folder as OneLake), the notebook and the dataflow run through a faked
    FabricWorkspaceResource found by display name, then the Lakehouse-table-to-Warehouse Copy fails loudly with ADF-CAVEAT (no translation yet)."""
    import http.server, threading
    from test_registry_adoption import _fake_abfs
    _, _, out, pkg = _project(tmp_path, FIX / "fabric")
    lake = tmp_path / "onelake"
    _fake_abfs(monkeypatch, lake, {})

    class _CSV(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"id,name\n1,Road Bike\n"
            self.send_response(200); self.send_header("Content-Type", "text/csv"); self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CSV)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    runs = []
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", "ws-guid")
    monkeypatch.setenv("ADF_HTTP_CONNECTION_E18DA205_URL", f"http://127.0.0.1:{srv.server_address[1]}/data/")
    monkeypatch.setenv("ADF_FS_SALESLH", json.dumps({"account_name": "onelake", "account_host": "onelake.dfs.fabric.microsoft.com"}))
    monkeypatch.setenv("ADF_CONN_SALESWH", "recording://saleswh")             # resources must resolve; nothing reaches it before the stub
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    from dagster_community_components import FabricWorkspaceResource    # imported after loading: the defs load can re-import the module
    monkeypatch.setattr(FabricWorkspaceResource, "list_items", lambda self, t=None: [{"id": f"real-{t}", "displayName": n} for n in ("Clean Sales", "Sales Prep")])
    monkeypatch.setattr(FabricWorkspaceResource, "trigger_item_run", lambda self, iid, typ, params=None: runs.append((self.workspace_id, iid, typ, params)) or "loc")
    monkeypatch.setattr(FabricWorkspaceResource, "wait_for_run", lambda self, url, **kw: {"status": "Completed", "id": "j1"})
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[dg.AssetKey("load_sales")], raise_on_error=False)
    assert not r.success and "ADF-CAVEAT" in str(r.all_events)
    assert (lake / "ws-guid" / "SalesLH.Lakehouse" / "Files" / "raw" / "product.csv").read_bytes() == b"id,name\n1,Road Bike\n"
    assert [(w, i, t) for w, i, t, _ in runs] == [("ws-guid", "real-Notebook", "Notebook"), ("ws-guid", "real-Dataflow", "Dataflow")]
    assert runs[0][3]["run_date"]                                                       # the expression parameter was evaluated
