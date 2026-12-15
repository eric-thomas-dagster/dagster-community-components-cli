"""Registry fields and components released in dagster-community-components 0.10.232 and 0.10.234 that the converter emits, each RUN with the real
released components against fakes (a local `http.server` as the token endpoint, the web endpoint and the called service, faked Azure SDK clients, a
fake Salesforce resource, a local folder as storage, sqlite); never a live service. Rows refer to reference/component-wishlist-open.md."""
import http.server
import json
import sqlite3
import threading
import sys
import types

import dagster as dg
import pytest

from adf_to_dagster.convert import convert, write_project
from adf_to_dagster.loader import load

pytest.importorskip("dagster_community_components")
_n = [0]


def _ref(name, kind="DatasetReference"):
    return {"referenceName": name, "type": kind}


def _serve(handler_fn):
    """A local HTTP server; handler_fn(method, path, headers, body bytes) -> (status, headers dict, body bytes). Returns (base url, calls, server)."""
    calls = []

    class H(http.server.BaseHTTPRequestHandler):
        def _do(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            calls.append((self.command, self.path, dict(self.headers), body))
            status, hdrs, out = handler_fn(self.command, self.path, dict(self.headers), body)
            self.send_response(status)
            for k, v in hdrs.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = do_PUT = do_PATCH = _do

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}", calls, srv


def _factory(root, activities, linked_services=None, datasets=None, name="P"):
    for d in ("pipeline", "dataset", "linkedService"):
        (root / d).mkdir(parents=True, exist_ok=True)
    for n, props in (linked_services or {}).items():
        (root / "linkedService" / f"{n}.json").write_text(json.dumps({"name": n, "properties": props}))
    for n, props in (datasets or {}).items():
        (root / "dataset" / f"{n}.json").write_text(json.dumps({"name": n, "properties": props}))
    (root / "pipeline" / f"{name}.json").write_text(json.dumps({"name": name, "properties": {"activities": activities}}))
    return root


def _project(tmp_path, activities, **kw):
    _n[0] += 1
    pkg = f"adopt234pkg{_n[0]}"
    f = load(_factory(tmp_path / "f", activities, **kw))
    result = convert(f, pkg=pkg)
    out = tmp_path / "o"
    write_project(result, out, pkg)
    return result, out, pkg


def _defs(monkeypatch, out, pkg):
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    return dg.load_from_defs_folder(path_within_project=out / "src" / pkg)


def _materialize(defs, key, ok=True):
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[dg.AssetKey(key) if isinstance(key, str) else key], raise_on_error=False)
    assert r.success == ok, [str(e.event_specific_data) for e in r.all_events if e.is_failure]
    return r


# ---- row 3: http_resource's own service principal auth for Web activities -----------------------------------------------------------------------------

def test_row3_a_service_principal_web_call_takes_its_token_from_a_faked_token_endpoint_with_the_literal_client_id(tmp_path, monkeypatch):
    """The export's username is the resource's literal `oauth2_client_id` (0.10.232); the secret is read from ADF_WEB_<P>_<A>_CLIENT_SECRET. The token
    endpoint and the called API are both a local http.server (AZURE_AUTHORITY_HOST points the tenant's token URL there)."""
    from dagster_community_components.resources.http_resource import component as hc
    hc._OAUTH2_TOKEN_CACHE.clear()

    def answer(method, path, headers, body):
        if path.endswith("/oauth2/v2.0/token"):
            return 200, {"Content-Type": "application/json"}, json.dumps({"access_token": "sp-tok", "expires_in": 3600}).encode()
        return 200, {"Content-Type": "application/json"}, json.dumps({"ok": headers.get("Authorization")}).encode()
    base, calls, srv = _serve(answer)
    acts = [{"name": "Call", "type": "WebActivity", "typeProperties": {"url": f"{base}/api/run", "method": "POST", "body": {"k": 1}, "authentication": {
        "type": "ServicePrincipal", "userTenant": "tid-1", "username": "app-123", "password": {"type": "SecureString", "value": "**********"},
        "resource": "https://management.azure.com/"}}}]
    result, out, pkg = _project(tmp_path, acts)
    assert "'client_id': 'app-123'" in result.code and "'secret_env': 'ADF_WEB_P_CALL_CLIENT_SECRET'" in result.code
    monkeypatch.setenv("AZURE_AUTHORITY_HOST", base)
    monkeypatch.setenv("ADF_WEB_P_CALL_CLIENT_SECRET", "s3cret")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p")
    srv.shutdown()
    tok = [c for c in calls if c[1].endswith("/token")]
    assert len(tok) == 1 and tok[0][1] == "/tid-1/oauth2/v2.0/token"
    form = dict(x.split("=", 1) for x in tok[0][3].decode().split("&"))
    assert form["client_id"] == "app-123" and form["client_secret"] == "s3cret" and form["grant_type"] == "client_credentials"
    assert form["scope"] == "https%3A%2F%2Fmanagement.azure.com%2F.default"
    (api,) = [c for c in calls if c[1] == "/api/run"]
    assert api[2]["Authorization"] == "Bearer sp-tok" and json.loads(api[3]) == {"k": 1}


def test_row3_a_certificate_service_principal_web_call_runs_on_the_resource_s_azure_client_certificate_auth(tmp_path, monkeypatch):
    """`pfx` on a ServicePrincipal Web activity is the resource's `auth_type: azure_client_certificate` (0.10.232): azure-identity's CertificateCredential
    (faked here) gets the tenant, the literal client id and the certificate bytes; its token reaches the call."""
    import azure.identity
    from dagster_community_components.resources.http_resource import component as hc
    hc._OAUTH2_TOKEN_CACHE.clear()
    hc._AZURE_CREDENTIALS.clear()
    made = []

    class Cred:
        def __init__(self, tenant_id, client_id, **kw):
            made.append((tenant_id, client_id, kw))

        def get_token(self, scope):
            made.append(("scope", scope))
            return types.SimpleNamespace(token="cert-tok", expires_on=4102444800)
    monkeypatch.setattr(azure.identity, "CertificateCredential", Cred)
    base, calls, srv = _serve(lambda m, p, h, b: (200, {"Content-Type": "application/json"}, b"{}"))
    acts = [{"name": "Cert", "type": "WebActivity", "typeProperties": {"url": f"{base}/x", "method": "GET", "authentication": {
        "type": "ServicePrincipal", "userTenant": "tid-2", "username": "app-9", "pfx": {"type": "SecureString", "value": "**********"},
        "password": {"type": "SecureString", "value": "**********"}, "resource": "https://vault.azure.net"}}}]
    result, out, pkg = _project(tmp_path, acts)
    assert "'type': 'ServicePrincipalCert'" in result.code
    pfx = tmp_path / "sp.pfx"
    pfx.write_bytes(b"PKCS12-BYTES")
    monkeypatch.setenv("ADF_WEB_P_CERT_PFX", str(pfx))
    monkeypatch.setenv("ADF_WEB_P_CERT_PFX_PASSWORD", "pw")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p")
    srv.shutdown()
    assert made[0] == ("tid-2", "app-9", {"certificate_data": b"PKCS12-BYTES", "password": b"pw"}) and made[1] == ("scope", "https://vault.azure.net/.default")
    assert calls[0][2]["Authorization"] == "Bearer cert-tok"


# ---- row 13: FabricWorkspaceResource CopyJob item runs and Spark job definition executionData ------------------------------------------------------

def test_row13_a_copy_job_and_a_spark_job_definition_with_overrides_run_through_fabric_workspace_resource(tmp_path, monkeypatch):
    """InvokeCopyJob runs as a CopyJob item (job type CopyJob) and a FabricSparkJobDefinition's overrides are the run's executionData (0.10.232, templates
    #195). FabricWorkspaceResource.trigger_item_run runs for real; only its HTTP post and the run poll are faked."""
    acts = [{"name": "Spark", "type": "FabricSparkJobDefinition", "typeProperties": {
                "sparkJobDefinitionId": "aa11bb22-cc33-4d44-8e55-ff6677889900", "workspaceId": "84912f9a-8d9a-43d0-a945-99e74142a0f2",
                "mainClass": "com.acme.Score", "commandLineArguments": {"value": "@concat('--day ', pipeline().parameters.day)", "type": "Expression"},
                "environmentId": "e0e0e0e0-1111-2222-3333-444455556666"}},
            {"name": "Copy job", "type": "InvokeCopyJob", "dependsOn": [{"activity": "Spark", "dependencyConditions": ["Succeeded"]}],
             "typeProperties": {"copyJobId": "326f1a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b", "workspaceId": "84912f9a-8d9a-43d0-a945-99e74142a0f2"}}]
    _n[0] += 1
    root = _factory(tmp_path / "f", acts)
    p = json.loads((root / "pipeline" / "P.json").read_text())
    p["properties"]["parameters"] = {"day": {"type": "String", "defaultValue": "2026-12-01"}}
    (root / "pipeline" / "P.json").write_text(json.dumps(p))
    result = convert(load(root), pkg=f"adopt234pkg{_n[0]}")
    row = next(i for i in result.items if i.source == "P")
    assert result.meta["pipelines"]["P"]["stubs"] == [], row.notes
    assert "'SparkJobDefinition'" in result.code and "execution_data={'mainClass': 'com.acme.Score'" in result.code and "'CopyJob'" in result.code
    out = tmp_path / "o"
    write_project(result, out, f"adopt234pkg{_n[0]}")
    defs = _defs(monkeypatch, out, f"adopt234pkg{_n[0]}")
    from dagster_community_components import FabricWorkspaceResource
    posted = []
    monkeypatch.setattr(FabricWorkspaceResource, "post", lambda self, path, body=None: posted.append((self.workspace_id, path, body)) or types.SimpleNamespace(headers={"Location": "loc"}))
    monkeypatch.setattr(FabricWorkspaceResource, "wait_for_run", lambda self, url, **kw: {"status": "Completed", "id": "j1"})
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(defs, "p")
    assert posted == [
        ("84912f9a-8d9a-43d0-a945-99e74142a0f2", "items/aa11bb22-cc33-4d44-8e55-ff6677889900/jobs/instances?jobType=sparkjob",
         {"executionData": {"mainClass": "com.acme.Score", "commandLineArguments": "--day 2026-12-01", "environmentArtifactId": "e0e0e0e0-1111-2222-3333-444455556666"}}),
        ("84912f9a-8d9a-43d0-a945-99e74142a0f2", "items/326f1a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b/jobs/instances?jobType=CopyJob", None)]


def test_row13_spark_job_definition_overrides_with_no_execution_data_key_stay_a_stub(tmp_path):
    acts = [{"name": "Spark", "type": "FabricSparkJobDefinition", "typeProperties": {"sparkJobDefinitionId": "aa11bb22-cc33-4d44-8e55-ff6677889900",
                                                                                    "conf": {"spark.executor.memory": "8g"}}}]
    result, _, _ = _project(tmp_path, acts)
    (stub,) = result.meta["pipelines"]["P"]["stubs"]
    assert "conf" in str(stub) and "executionData" in str(stub)


# ---- rows 14 and 15: semantic model ids, literal or read at run time -------------------------------------------------------------------------------

def test_row14_literal_workspace_and_model_ids_are_written_and_the_refresh_reaches_them(tmp_path, monkeypatch):
    import azure.identity
    import requests
    acts = [{"name": "Refresh", "type": "PBISemanticModelRefresh", "typeProperties": {"method": "post", "operationType": "SemanticModelRefresh",
             "groupId": "11111111-2222-3333-4444-555555555555", "datasetId": "5a7c3e1f-9b2d-4e6a-8c40-1d3f5b7a9e66", "waitOnCompletion": True}}]
    result, out, pkg = _project(tmp_path, acts)
    text = next((out / "src").rglob("adf_pbi_*/defs.yaml")).read_text()
    assert "workspace_id: 11111111-2222-3333-4444-555555555555" in text and "dataset_id: 5a7c3e1f-9b2d-4e6a-8c40-1d3f5b7a9e66" in text and "_env_var: PBI" not in text
    monkeypatch.setattr(azure.identity, "ClientSecretCredential", lambda **kw: types.SimpleNamespace(get_token=lambda s: types.SimpleNamespace(token="pbi-tok")))
    seen = []

    def post(url, json=None, headers=None, timeout=None):
        seen.append(("POST", url, headers["Authorization"]))
        return types.SimpleNamespace(status_code=202, headers={"Location": url + "/r1", "x-ms-request-id": "r1"})

    def get(url, headers=None, timeout=None):
        seen.append(("GET", url, headers["Authorization"]))
        return types.SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"status": "Completed"})
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    for k, v in (("AZURE_TENANT_ID", "t"), ("AZURE_CLIENT_ID", "c"), ("AZURE_CLIENT_SECRET", "s")):
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    defs = _defs(monkeypatch, out, pkg)
    _materialize(defs, "pbi_refresh_p_refresh")
    url = "https://api.powerbi.com/v1.0/myorg/groups/11111111-2222-3333-4444-555555555555/datasets/5a7c3e1f-9b2d-4e6a-8c40-1d3f5b7a9e66/refreshes"
    assert seen == [("POST", url, "Bearer pbi-tok"), ("GET", url + "/r1", "Bearer pbi-tok")]


def test_row15_ids_the_export_lacks_are_env_var_fields_read_at_run_time(tmp_path, monkeypatch):
    """No ids in the export: `workspace_id_env_var` / `dataset_id_env_var` (0.10.234, templates #232). The project loads and dry-runs with both unset; a
    real run fails and names the missing variable."""
    acts = [{"name": "Refresh", "type": "PBISemanticModelRefresh", "typeProperties": {"method": "post", "operationType": "SemanticModelRefresh",
             "groupId": "00000000-0000-0000-0000-000000000000"}}]
    result, out, pkg = _project(tmp_path, acts)
    text = next((out / "src").rglob("adf_pbi_*/defs.yaml")).read_text()
    assert "workspace_id_env_var: PBI_WORKSPACE_ID" in text and "dataset_id_env_var: PBI_DATASET_ID_P_REFRESH" in text and "{{ env.PBI" not in text
    monkeypatch.delenv("PBI_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("PBI_DATASET_ID_P_REFRESH", raising=False)
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    defs = _defs(monkeypatch, out, pkg)
    _materialize(defs, "pbi_refresh_p_refresh")
    monkeypatch.delenv("ADF_DRY_RUN")
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    r = _materialize(defs, "pbi_refresh_p_refresh", ok=False)
    assert "PBI_WORKSPACE_ID" in str([e.event_specific_data for e in r.all_events if e.is_failure])


# ---- row 16: Synapse SparkJob literal overrides on AzureSynapseComponent ----------------------------------------------------------------------------

def test_row16_a_spark_job_with_literal_overrides_runs_on_azure_synapse_component_as_a_debug_submission(tmp_path, monkeypatch):
    """Literal args, pool, sizes, executors and conf go to the declared Spark job (0.10.234, templates #232): the saved definition is changed in memory and
    submitted with begin_debug_spark_job_definition (ArtifactsClient and SparkClient faked)."""
    import sys
    import azure.synapse.artifacts as art
    acts = [{"name": "Score", "type": "SparkJob", "linkedServiceName": _ref("Syn", "LinkedServiceReference"), "typeProperties": {
        "sparkJob": _ref("Score Sales", "SparkJobDefinitionReference"), "args": ["--input", "orders.parquet", "--top", "10"],
        "targetBigDataPool": _ref("sparkpool02", "BigDataPoolReference"), "executorSize": "Medium", "driverSize": "small", "numExecutors": 3,
        "conf": {"spark.dynamicAllocation.enabled": "false"}, "className": "com.acme.Score"}}]
    ls = {"Syn": {"type": "AzureSynapseArtifacts", "typeProperties": {"endpoint": "https://contosows.dev.azuresynapse.net"}}}
    result, out, pkg = _project(tmp_path, acts, linked_services=ls)
    assert result.meta["pipelines"]["P"]["stubs"] == []
    y = next((out / "src").rglob("adf_synapse_1/defs.yaml")).read_text()
    assert "args:\n    - --input\n    - orders.parquet\n    - --top\n    - '10'" in y and "target_big_data_pool: sparkpool02" in y and "executor_size: Medium" in y
    assert "driver_size: Small" in y and "num_executors: 3" in y and "class_name: com.acme.Score" in y
    seen = []
    job = types.SimpleNamespace(properties=types.SimpleNamespace(target_big_data_pool=None, job_properties=types.SimpleNamespace(
        args=["--input", "x"], conf={"a": "1"}, executor_cores=4, executor_memory="28g", driver_cores=4, driver_memory="28g", num_executors=1,
        file="abfss://x/score.py", class_name=None)))

    class Ops:
        def get_spark_job_definition(self, name):
            seen.append(("get", name))
            return job

        def begin_debug_spark_job_definition(self, resource):
            seen.append(("debug", resource))
            return types.SimpleNamespace(result=lambda: types.SimpleNamespace(id=7, state="starting", spark_pool_name=None))

        def begin_execute_spark_job_definition(self, name):
            raise AssertionError("a job with overrides must not run as saved")

    monkeypatch.setattr(art, "ArtifactsClient", lambda credential, endpoint: types.SimpleNamespace(spark_job_definition=Ops()))
    spark = types.ModuleType("azure.synapse.spark")
    spark.SparkClient = lambda cred, endpoint, pool: seen.append(("poll", endpoint, pool)) or types.SimpleNamespace(
        spark_batch=types.SimpleNamespace(get_spark_batch_job=lambda bid: types.SimpleNamespace(state="success")))
    monkeypatch.setitem(sys.modules, "azure.synapse.spark", spark)
    for k, v in (("AZURE_SUBSCRIPTION_ID", "sub"), ("AZURE_RESOURCE_GROUP", "rg"), ("AZURE_TENANT_ID", "t"), ("AZURE_CLIENT_ID", "c"), ("AZURE_CLIENT_SECRET", "s")):
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    defs = _defs(monkeypatch, out, pkg)
    _materialize(defs, "synapse_spark_job_Score_Sales")
    jp = job.properties.job_properties
    assert seen[0] == ("get", "Score Sales") and seen[1][0] == "debug" and seen[2] == ("poll", "https://contosows.dev.azuresynapse.net", "sparkpool02")
    assert jp.args == ["--input", "orders.parquet", "--top", "10"] and (jp.executor_cores, jp.executor_memory) == (8, "56g") and (jp.driver_cores, jp.driver_memory) == (4, "28g")
    assert jp.num_executors == 3 and jp.conf == {"a": "1", "spark.dynamicAllocation.enabled": "false"} and jp.class_name == "com.acme.Score"
    assert job.properties.target_big_data_pool.reference_name == "sparkpool02"


def test_row16_expression_arguments_stay_a_loud_stub(tmp_path):
    """The sample's `Score with override` passes @pipeline().parameters.fileName: the YAML cannot hold a run-time value, so it stays a stub that says so."""
    from test_platforms import FIX
    result = convert(load(FIX / "synapse"), pkg="syn16")
    stubs = result.meta["pipelines"]["Score Sales"]["stubs"]
    assert any("Score with override" in str(s) and "expression" in str(s) for s in stubs), stubs


# ---- row 6: WebHook -> webhook_callback_asset -----------------------------------------------------------------------------------------------------

def _webhook_callee(status_body):
    """A local service that answers 202 and, a moment later, POSTs status_body to the callBackUri it was given (as an ADF webhook target does)."""
    import requests

    def answer(method, path, headers, body):
        uri = json.loads(body)["callBackUri"]
        threading.Timer(0.3, lambda: requests.post(uri, json=status_body, timeout=10)).start()
        return 202, {}, b""
    return _serve(answer)


@pytest.mark.parametrize("callback, ok", [({"Output": {"rows": 42}, "StatusCode": "200"}, True), ({"Error": {"Message": "load failed"}, "StatusCode": "500"}, False)])
def test_row6_a_webhook_runs_as_webhook_callback_asset_and_waits_for_the_callback(tmp_path, monkeypatch, callback, ok):
    """WebHook -> WebhookCallbackAssetComponent (0.10.234, templates #237): the body gets callBackUri, the asset listens for the callback on its own port,
    reportStatusOnCallBack fails it on a callback error; a secret-looking header comes from an environment variable, never the YAML."""
    base, calls, srv = _webhook_callee(callback)
    acts = [{"name": "Start load", "type": "WebHook", "typeProperties": {"url": f"{base}/hooks/load", "method": "POST", "body": {"table": "sales"},
             "headers": {"Content-Type": "application/json", "x-api-key": "abc"}, "timeout": "00:01:00", "reportStatusOnCallBack": True}}]
    result, out, pkg = _project(tmp_path, acts)
    assert result.meta["pipelines"]["P"]["stubs"] == []
    text = next((out / "src").rglob("adf_webhook_*/defs.yaml")).read_text()
    assert "WebhookCallbackAssetComponent" in text and "abc" not in text and "ADF_WEBHOOK_P_START_LOAD_X_API_KEY" in text
    assert "ADF_WEBHOOK_P_START_LOAD_CALLBACK_BASE_URL" in text and "report_status_on_callback: true" in text
    assert any("ADF_WEBHOOK_P_START_LOAD_CALLBACK_BASE_URL" in q and "call back" in q for q in result.questions["P"])
    monkeypatch.setenv("ADF_WEBHOOK_P_START_LOAD_X_API_KEY", "abc")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    r = _materialize(_defs(monkeypatch, out, pkg), "p_start_load", ok=ok)
    srv.shutdown()
    (sent,) = calls
    assert sent[0] == "POST" and sent[2]["x-api-key"] == "abc"
    body = json.loads(sent[3])
    assert body["table"] == "sales" and body["callBackUri"].startswith("http://127.0.0.1:")
    if ok:
        (md,) = [e.event_specific_data.materialization.metadata for e in r.all_events if e.event_type_value == "ASSET_MATERIALIZATION"]
        assert md["callback_output"].data == {"rows": 42}


def test_row6_webhook_authentication_stays_a_loud_stub(tmp_path):
    acts = [{"name": "Hook", "type": "WebHook", "typeProperties": {"url": "https://x.example/h", "method": "POST", "body": {},
             "authentication": {"type": "MSI", "resource": "https://management.azure.com/"}}}]
    result, _, _ = _project(tmp_path, acts)
    (stub,) = result.meta["pipelines"]["P"]["stubs"]
    assert "MSI" in str(stub) and "webhook_callback_asset" in str(stub)


# ---- row 7: AzureMLExecutePipeline -> azure_ml_pipeline_job_asset; Custom -> azure_batch_task_asset ---------------------------------------------------

def test_row7_an_azure_ml_pipeline_runs_on_the_derived_endpoint_and_is_polled_with_a_faked_ml_client(tmp_path, monkeypatch):
    import azure.identity
    import requests
    acts = [{"name": "Train", "type": "AzureMLExecutePipeline", "linkedServiceName": _ref("AML", "LinkedServiceReference"), "typeProperties": {
             "mlPipelineId": "5e1f0c2a-0000-4000-8000-000000000001", "experimentName": "nightly", "mlPipelineParameters": {"epochs": "5"}}}]
    ls = {"AML": {"type": "AzureMLService", "typeProperties": {"subscriptionId": "sub-1", "resourceGroupName": "rg-ml", "mlWorkspaceName": "ws-ml",
                                                                "servicePrincipalId": "app", "servicePrincipalKey": {"type": "SecureString", "value": "x"}, "tenant": "t"}}}
    result, out, pkg = _project(tmp_path, acts, linked_services=ls)
    assert result.meta["pipelines"]["P"]["stubs"] == []
    text = next((out / "src").rglob("adf_azureml_*/defs.yaml")).read_text()
    assert "published_pipeline_id: 5e1f0c2a-0000-4000-8000-000000000001" in text and "ADF_AZUREML_AML_REGION" in text and "ADF_AZUREML_AML_CLIENT_SECRET" in text
    assert "studio" in " ".join(result.questions["P"])
    posted, polled = [], []

    class Cred:
        def __init__(self, *a):
            posted.append(("cred", a))

        def get_token(self, scope):
            return types.SimpleNamespace(token="aml-tok")
    monkeypatch.setattr(azure.identity, "ClientSecretCredential", Cred)
    monkeypatch.setattr(requests, "post", lambda url, json=None, headers=None, timeout=None: posted.append((url, json, headers)) or
                        types.SimpleNamespace(status_code=200, content=b"1", json=lambda: {"Id": "run-9"}, text=""))
    ml = types.ModuleType("azure.ai.ml")
    ml.MLClient = lambda cred, sub, rg, ws: types.SimpleNamespace(jobs=types.SimpleNamespace(
        get=lambda rid: polled.append((sub, rg, ws, rid)) or types.SimpleNamespace(status="Completed", studio_url="https://ml.azure.com/runs/run-9")))
    monkeypatch.setitem(sys.modules, "azure.ai.ml", ml)
    for k, v in (("ADF_AZUREML_AML_REGION", "westeurope"), ("ADF_AZUREML_AML_TENANT_ID", "t"), ("ADF_AZUREML_AML_CLIENT_ID", "c"), ("ADF_AZUREML_AML_CLIENT_SECRET", "s")):
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p_train")
    assert posted[0] == ("cred", ("t", "c", "s"))
    url, body, headers = posted[1]
    assert url == ("https://westeurope.api.azureml.ms/pipelines/v1.0/subscriptions/sub-1/resourceGroups/rg-ml/providers/Microsoft.MachineLearningServices/"
                   "workspaces/ws-ml/PipelineRuns/PipelineSubmit/5e1f0c2a-0000-4000-8000-000000000001")
    assert body["ExperimentName"] == "nightly" and body["ParameterAssignments"] == {"epochs": "5"} and headers["Authorization"] == "Bearer aml-tok"
    assert polled == [("sub-1", "rg-ml", "ws-ml", "run-9")]


def _batch_factory(**tp):
    return ([{"name": "Run exe", "type": "Custom", "linkedServiceName": _ref("Batch", "LinkedServiceReference"), "typeProperties": {
              "command": "cmd /c run.cmd", "resourceLinkedService": _ref("Blob", "LinkedServiceReference"), "folderPath": "apps/etl/v2", **tp}}],
            {"Batch": {"type": "AzureBatch", "typeProperties": {"accountName": "contosobatch", "batchUri": "https://contosobatch.westeurope.batch.azure.com",
                                                                 "poolName": "etl-pool", "accessKey": {"type": "SecureString", "value": "x"},
                                                                 "linkedServiceName": _ref("Blob", "LinkedServiceReference")}},
             "Blob": {"type": "AzureBlobStorage", "typeProperties": {"connectionString": "DefaultEndpointsProtocol=https;AccountName=x"}}})


@pytest.mark.parametrize("exit_code", [0, 3])
def test_row7_a_custom_activity_runs_as_a_batch_task_on_a_faked_batch_client(tmp_path, monkeypatch, exit_code):
    import azure.batch
    acts, ls = _batch_factory(extendedProperties={"day": "2026-12-01"}, retentionTimeInDays=2)
    result, out, pkg = _project(tmp_path, acts, linked_services=ls)
    assert result.meta["pipelines"]["P"]["stubs"] == []
    text = next((out / "src").rglob("adf_batch_*/defs.yaml")).read_text()
    assert "AzureBatchTaskAssetComponent" in text and "ADF_BATCH_BATCH_ACCESS_KEY" in text and "blob_prefix: etl/v2/" in text
    assert "activity.json" in " ".join(result.questions["P"])
    seen = []

    class Client:
        def __init__(self, creds, batch_url):
            seen.append(("client", creds.auth._account_name, creds.auth._key, batch_url))
            self.job = types.SimpleNamespace(add=lambda p: seen.append(("job", p.id, p.pool_info.pool_id)), delete=lambda j: seen.append(("delete", j)))
            self.task = types.SimpleNamespace(add=lambda job_id, task: seen.append(("task", task)),
                                              get=lambda j, t: types.SimpleNamespace(state="completed", execution_info=types.SimpleNamespace(
                                                  exit_code=exit_code, result="success" if exit_code == 0 else "failure", failure_info=None)))
            self.file = types.SimpleNamespace(get_from_task=lambda j, t, n: [b"done\n"])
    monkeypatch.setattr(azure.batch, "BatchServiceClient", Client)
    monkeypatch.setenv("ADF_BATCH_BATCH_ACCESS_KEY", "k")
    monkeypatch.setenv("ADF_BATCH_BLOB_APPS_CONTAINER_URL", "https://x.blob.core.windows.net/apps?sv=1")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p_run_exe", ok=exit_code == 0)
    assert seen[0] == ("client", "contosobatch", "k", "https://contosobatch.westeurope.batch.azure.com") and seen[1][0] == "job" and seen[1][2] == "etl-pool"
    task = seen[2][1]
    assert task.command_line == "cmd /c run.cmd"
    (rf,) = task.resource_files
    assert rf.storage_container_url == "https://x.blob.core.windows.net/apps?sv=1" and rf.blob_prefix == "etl/v2/"
    assert {e.name: e.value for e in task.environment_settings} == {"ACTIVITY_EXTENDED_PROPERTIES": json.dumps({"day": "2026-12-01"})}
    assert task.constraints.retention_time.days == 2 and seen[-1][0] == "delete"


def test_row7_custom_reference_objects_stay_a_loud_stub(tmp_path):
    acts, ls = _batch_factory(referenceObjects={"linkedServices": [_ref("Blob", "LinkedServiceReference")], "datasets": []})
    result, _, _ = _project(tmp_path, acts, linked_services=ls)
    (stub,) = result.meta["pipelines"]["P"]["stubs"]
    assert "linkedServices.json" in str(stub)


# ---- row 8: Salesforce copy -> salesforce_to_file_asset on a salesforce_resource ------------------------------------------------------------------

def _sf_factory(ls_type="Salesforce", ls_props=None):
    ls = {"SF": {"type": ls_type, "typeProperties": ls_props or {"environmentUrl": "https://contoso.my.salesforce.com", "username": "etl@contoso.com",
                                                                  "password": {"type": "SecureString", "value": "x"}, "securityToken": {"type": "SecureString", "value": "x"},
                                                                  "apiVersion": "59.0"}},
          "Lake": {"type": "AzureBlobStorage", "typeProperties": {"accountKey": {"type": "SecureString", "value": "x"}}}}
    ds = {"Contacts": {"linkedServiceName": _ref("SF", "LinkedServiceReference"), "type": "SalesforceObject", "typeProperties": {"objectApiName": "Contact"}},
          "Out": {"linkedServiceName": _ref("Lake", "LinkedServiceReference"), "type": "DelimitedText", "typeProperties": {
              "location": {"type": "AzureBlobStorageLocation", "container": "raw", "folderPath": "sf", "fileName": "contacts.csv"},
              "columnDelimiter": ",", "firstRowAsHeader": True, "quoteChar": '"'}}}
    acts = [{"name": "Copy contacts", "type": "Copy", "inputs": [_ref("Contacts")], "outputs": [_ref("Out")], "typeProperties": {
             "source": {"type": "SalesforceSource" if ls_type == "Salesforce" else "SalesforceV2Source", "query": "SELECT Id, Name, Account.Name FROM Contact",
                        "readBehavior": "queryAll"},
             "sink": {"type": "DelimitedTextSink", "storeSettings": {"type": "AzureBlobStorageWriteSettings"}, "formatSettings": {"type": "DelimitedTextWriteSettings"}}}}]
    return acts, ls, ds


def test_row8_a_salesforce_copy_runs_on_salesforce_resource_s_soap_login_and_writes_the_file(tmp_path, monkeypatch):
    from test_registry_adoption import _fake_abfs
    from dagster_community_components.resources.salesforce_resource.component import SalesforceResource
    acts, ls, ds = _sf_factory()
    result, out, pkg = _project(tmp_path, acts, linked_services=ls, datasets=ds)
    assert result.meta["pipelines"]["P"]["stubs"] == []
    res = (out / "src" / pkg / "defs" / "salesforce_sf_resource" / "defs.yaml").read_text()
    assert "auth_mode: soap" in res and "ADF_SALESFORCE_SF_PASSWORD" in res and "ADF_SALESFORCE_SF_SECURITY_TOKEN" in res and "domain: contoso.my" in res
    comp = next((out / "src").rglob("adf_salesforce_*/defs.yaml")).read_text()
    assert "include_deleted: true" in comp and "sink_path: abfs://raw/sf/contacts.csv" in comp and "resource_key: salesforce_sf" in comp

    def answer(method, path, headers, body):
        assert headers["Authorization"] == "Bearer sess-1" and path.startswith("/services/data/v59.0/queryAll?q=SELECT")
        return 200, {"Content-Type": "application/json"}, json.dumps({"done": True, "records": [
            {"attributes": {"type": "Contact"}, "Id": "003A", "Name": "Ann", "Account": {"attributes": {"type": "Account"}, "Name": "Acme"}},
            {"attributes": {"type": "Contact"}, "Id": "003B", "Name": "Bo", "Account": None}]}).encode()
    base, calls, srv = _serve(answer)
    logins = []
    monkeypatch.setattr(SalesforceResource, "_soap_login", lambda self: logins.append((self.username, self.password, self.security_token, self.domain))
                        or {"access_token": "sess-1", "instance_url": base})
    seen = {}
    root = _fake_abfs(monkeypatch, tmp_path / "lake", seen)
    for k, v in (("ADF_SALESFORCE_SF_PASSWORD", "pw"), ("ADF_SALESFORCE_SF_SECURITY_TOKEN", "tok"), ("ADF_ADLS_LAKE_ACCOUNT_NAME", "acct"), ("ADF_ADLS_LAKE_ACCOUNT_KEY", "key")):
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p_copy_contacts")
    srv.shutdown()
    assert logins == [("etl@contoso.com", "pw", "tok", "contoso.my")] and len(calls) == 1
    text = open(f"{root}/raw/sf/contacts.csv", newline="").read()
    assert text.splitlines()[0] == "Id,Name,Account.Name" and "003A,Ann,Acme" in text


def test_row8_salesforce_v2_client_credentials_stay_a_loud_stub(tmp_path):
    acts, ls, ds = _sf_factory("SalesforceV2", {"environmentUrl": "https://contoso.my.salesforce.com", "authenticationType": "OAuth2ClientCredential",
                                                "clientId": "cid", "clientSecret": {"type": "SecureString", "value": "x"}})
    result, _, _ = _project(tmp_path, acts, linked_services=ls, datasets=ds)
    (stub,) = result.meta["pipelines"]["P"]["stubs"]
    assert "client credentials" in str(stub) and "salesforce_resource" in str(stub)


# ---- row 10: Fabric Lakehouse table -> Warehouse copy -> fabric_lakehouse_warehouse_copy -----------------------------------------------------------

def test_row10_a_lakehouse_to_warehouse_copy_runs_through_deltalake_and_sqlalchemy(tmp_path, monkeypatch):
    """A Fabric git export (the fixture's Lakehouse and Warehouse items, a pipeline with one Copy). The OneLake table is a local Delta table (the
    component's OneLake URI is redirected there) and the Warehouse is sqlite through the converter's ADF_CONN_<LS> URL."""
    import shutil
    pd = pytest.importorskip("pandas")
    deltalake = pytest.importorskip("deltalake")
    from test_platforms import FIX
    src = tmp_path / "fab"
    for item in ("SalesLH.Lakehouse", "SalesWH.Warehouse"):
        shutil.copytree(FIX / "fabric" / item, src / item)
    pdir = src / "Copy Products.DataPipeline"
    pdir.mkdir()
    shutil.copy(FIX / "fabric" / "Load Sales.DataPipeline" / ".platform", pdir / ".platform")
    plat = json.loads((pdir / ".platform").read_text())
    plat["metadata"]["displayName"] = "Copy Products"
    plat["config"]["logicalId"] = "9a9a9a9a-1111-4222-8333-444455556666"
    (pdir / ".platform").write_text(json.dumps(plat))
    lh = {"name": "SalesLH", "properties": {"type": "Lakehouse", "typeProperties": {"workspaceId": "00000000-0000-0000-0000-000000000000",
                                                                                    "artifactId": "4b1f6a0e-2c1d-4a7e-9a52-1f0c6d3e8a10", "rootFolder": "Tables"}}}
    wh = {"name": "SalesWH", "properties": {"type": "DataWarehouse", "typeProperties": {"endpoint": "x.datawarehouse.fabric.microsoft.com",
                                                                                        "artifactId": "7d2e9b4c-6f3a-4c8b-8e21-5a9f0b1c2d33", "workspaceId": "00000000-0000-0000-0000-000000000000"}}}
    (pdir / "pipeline-content.json").write_text(json.dumps({"properties": {"activities": [{"name": "Copy to warehouse", "type": "Copy", "typeProperties": {
        "source": {"type": "LakehouseTableSource", "datasetSettings": {"linkedService": lh, "type": "LakehouseTable", "typeProperties": {"table": "product_clean"}}},
        "sink": {"type": "DataWarehouseSink", "tableOption": "autoCreate", "preCopyScript": "CREATE TABLE copy_log (n INTEGER)",
                 "datasetSettings": {"linkedService": wh, "type": "DataWarehouseTable", "typeProperties": {"table": "product"}}}}}]}}))
    _n[0] += 1
    pkg = f"adopt234pkg{_n[0]}"
    result = convert(load(src), pkg=pkg)
    assert result.meta["pipelines"]["Copy Products"]["stubs"] == [], [i.notes for i in result.items if i.source == "Copy Products"]
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_lakehouse_*/defs.yaml")).read_text()
    assert "FabricLakehouseWarehouseCopyComponent" in text and "lakehouse: SalesLH" in text and "lakehouse_table: product_clean" in text
    assert "FABRIC_WORKSPACE_ID" in text and "table_option: auto_create" in text and "database_url_env_var: ADF_CONN_SALESWH" in text
    table = tmp_path / "delta" / "product_clean"
    deltalake.write_deltalake(str(table), pd.DataFrame({"id": [1, 2], "name": ["bolt", "nut"]}))
    from dagster_community_components.assets.ingestion.fabric_lakehouse_warehouse_copy import component as fc
    asked = []
    monkeypatch.setattr(fc, "_onelake_table_uri", lambda ws, lh_, t, schema=None: asked.append((ws, lh_, t)) or str(table))
    db = tmp_path / "wh.db"
    monkeypatch.setenv("ADF_CONN_SALESWH", f"sqlite:///{db}")
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", "84912f9a-8d9a-43d0-a945-99e74142a0f2")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "copy_products_copy_to_warehouse")
    assert asked == [("84912f9a-8d9a-43d0-a945-99e74142a0f2", "SalesLH", "product_clean")]
    con = sqlite3.connect(db)
    assert sorted(con.execute("SELECT id, name FROM product").fetchall()) == [(1, "bolt"), (2, "nut")]
    assert con.execute("SELECT count(*) FROM sqlite_master WHERE name = 'copy_log'").fetchone() == (1,)


# ---- row 11: KQL / Azure Data Explorer command -> kusto_command_asset ----------------------------------------------------------------------------

def test_row11_a_kusto_control_command_runs_through_a_faked_kusto_client(tmp_path, monkeypatch):
    acts = [{"name": "Rollup", "type": "AzureDataExplorerCommand", "linkedServiceName": _ref("ADX", "LinkedServiceReference"), "typeProperties": {
             "command": ".set-or-append Daily <| Events | summarize count() by bin(Timestamp, 1d)", "commandTimeout": "00:20:00"}}]
    ls = {"ADX": {"type": "AzureDataExplorer", "typeProperties": {"endpoint": "https://contoso.westeurope.kusto.windows.net", "database": "telemetry",
                                                                   "servicePrincipalId": "app", "servicePrincipalKey": {"type": "SecureString", "value": "x"}, "tenant": "t"}}}
    result, out, pkg = _project(tmp_path, acts, linked_services=ls)
    assert result.meta["pipelines"]["P"]["stubs"] == []
    text = next((out / "src").rglob("adf_kusto_*/defs.yaml")).read_text()
    assert "KustoCommandAssetComponent" in text and "ADF_KUSTO_ADX_CLIENT_SECRET" in text and "command_timeout: 00:20:00" in text
    seen = []
    kd = types.ModuleType("azure.kusto.data")

    class KCSB:
        @staticmethod
        def with_aad_application_key_authentication(cluster, cid, secret, tenant):
            seen.append(("auth", cluster, cid, secret, tenant))
            return "kcsb"

    class CRP:
        request_timeout_option_name = "servertimeout"

        def set_option(self, k, v):
            seen.append(("opt", k, v.total_seconds()))

    class Client:
        def __init__(self, kcsb):
            pass

        def execute_mgmt(self, db, cmd, props):
            seen.append(("mgmt", db, cmd))
            return types.SimpleNamespace(primary_results=[])
    kd.KustoConnectionStringBuilder, kd.ClientRequestProperties, kd.KustoClient = KCSB, CRP, Client
    monkeypatch.setitem(sys.modules, "azure.kusto.data", kd)
    for k, v in (("ADF_KUSTO_ADX_TENANT_ID", "t"), ("ADF_KUSTO_ADX_CLIENT_ID", "c"), ("ADF_KUSTO_ADX_CLIENT_SECRET", "s")):
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p_rollup")
    assert seen == [("auth", "https://contoso.westeurope.kusto.windows.net", "c", "s", "t"), ("opt", "servertimeout", 1200.0),
                    ("mgmt", "telemetry", ".set-or-append Daily <| Events | summarize count() by bin(Timestamp, 1d)")]


def test_row11_a_kql_query_is_not_a_control_command_and_stays_a_loud_stub(tmp_path):
    acts = [{"name": "Q", "type": "AzureDataExplorerCommand", "linkedServiceName": _ref("ADX", "LinkedServiceReference"), "typeProperties": {"command": "Events | take 10"}}]
    ls = {"ADX": {"type": "AzureDataExplorer", "typeProperties": {"endpoint": "https://c.kusto.windows.net", "database": "d"}}}
    result, _, _ = _project(tmp_path, acts, linked_services=ls)
    (stub,) = result.meta["pipelines"]["P"]["stubs"]
    assert "control command" in str(stub)
