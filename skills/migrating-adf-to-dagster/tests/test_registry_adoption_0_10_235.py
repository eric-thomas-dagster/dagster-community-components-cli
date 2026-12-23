"""Registry fields released in dagster-community-components 0.10.235 (templates #270) that the converter emits: SalesforceV2 client credentials
(wishlist row 18), WebHook authentication through an http_resource (row 19) and Custom activity reference files (row 20). Each runs the released
component against fakes (a local `http.server`, a faked azure-batch client, a local fsspec stand-in); never a live service."""
import base64
import json
import re
import types

import pytest

from test_registry_adoption_0_10_234 import _batch_factory, _defs, _materialize, _project, _ref, _serve, _sf_factory, _webhook_callee

pytest.importorskip("dagster_community_components")


# ---- row 18: SalesforceV2 (OAuth 2.0 client credentials) -> salesforce_resource auth_mode client_credentials --------------------------------------

def _sf_v2(env_url="https://contoso.my.salesforce.com"):
    return _sf_factory("SalesforceV2", {"environmentUrl": env_url, "authenticationType": "OAuth2ClientCredential", "clientId": "3MVG9cid",
                                        "clientSecret": {"type": "SecureString", "value": "x"}, "apiVersion": "60.0"})


def test_row18_a_salesforce_v2_copy_logs_in_with_client_credentials_on_the_my_domain_and_writes_the_file(tmp_path, monkeypatch):
    import requests
    from test_registry_adoption import _fake_abfs
    acts, ls, ds = _sf_v2()
    acts[0]["typeProperties"]["source"].pop("readBehavior")
    acts[0]["typeProperties"]["source"]["includeDeletedObjects"] = False
    result, out, pkg = _project(tmp_path, acts, linked_services=ls, datasets=ds)
    assert result.meta["pipelines"]["P"]["stubs"] == []
    res = (out / "src" / pkg / "defs" / "salesforce_sf_resource" / "defs.yaml").read_text(encoding="utf-8")
    assert "auth_mode: client_credentials" in res and "consumer_key_env_var: ADF_SALESFORCE_SF_CLIENT_ID" in res and "domain: contoso.my" in res
    assert "username" not in res and "3MVG9cid" not in res and "consumer_secret_env_var: ADF_SALESFORCE_SF_CLIENT_SECRET" in res
    assert "ADF_SALESFORCE_SF_CLIENT_SECRET" in " ".join(result.questions["P"])

    def answer(method, path, headers, body):
        assert headers["Authorization"] == "Bearer cc-tok" and path.startswith("/services/data/v60.0/query?q=SELECT")
        return 200, {"Content-Type": "application/json"}, json.dumps({"done": True, "records": [
            {"attributes": {"type": "Contact"}, "Id": "003A", "Name": "Ann", "Account": {"attributes": {}, "Name": "Acme"}}]}).encode()
    base, calls, srv = _serve(answer)
    logins, real_post = [], requests.post

    def post(url, data=None, **kw):
        if url.endswith("/services/oauth2/token"):
            logins.append((url, dict(data)))
            return types.SimpleNamespace(status_code=200, text="", json=lambda: {"access_token": "cc-tok", "instance_url": base})
        return real_post(url, data=data, **kw)
    monkeypatch.setattr(requests, "post", post)
    root = _fake_abfs(monkeypatch, tmp_path / "lake", {})
    for k, v in (("ADF_SALESFORCE_SF_CLIENT_ID", "3MVG9cid"), ("ADF_SALESFORCE_SF_CLIENT_SECRET", "cs"), ("ADF_ADLS_LAKE_ACCOUNT_NAME", "acct"),
                 ("ADF_ADLS_LAKE_ACCOUNT_KEY", "key")):
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p_copy_contacts")
    srv.shutdown()
    assert logins == [("https://contoso.my.salesforce.com/services/oauth2/token", {"grant_type": "client_credentials", "client_id": "3MVG9cid", "client_secret": "cs"})]
    text = open(f"{root}/raw/sf/contacts.csv", newline="", encoding="utf-8").read()
    assert text.splitlines()[0] == "Id,Name,Account.Name" and "003A,Ann,Acme" in text


def test_row18_salesforce_v2_on_the_generic_login_host_stays_a_loud_stub(tmp_path):
    acts, ls, ds = _sf_v2("https://login.salesforce.com")
    result, _, _ = _project(tmp_path, acts, linked_services=ls, datasets=ds)
    (stub,) = result.meta["pipelines"]["P"]["stubs"]
    assert "My Domain" in str(stub)


# ---- row 19: WebHook authentication -> an http_resource named in resource_key -------------------------------------------------------------------

def _hook(url, auth):
    return [{"name": "Start load", "type": "WebHook", "typeProperties": {"url": url, "method": "POST", "body": {"table": "sales"}, "timeout": "00:01:00",
                                                                        "authentication": auth}}]


def test_row19_a_basic_auth_webhook_sends_through_its_http_resource(tmp_path, monkeypatch):
    base, calls, srv = _webhook_callee({"Output": {"ok": 1}})
    result, out, pkg = _project(tmp_path, _hook(f"{base}/hooks/load", {"type": "Basic", "username": "svc", "password": {"type": "SecureString", "value": "x"}}))
    assert result.meta["pipelines"]["P"]["stubs"] == []
    res = (out / "src" / pkg / "defs" / "webhook_p_start_load_resource" / "defs.yaml").read_text(encoding="utf-8")
    assert "HTTPResourceComponent" in res and "auth_type: basic" in res and "ADF_WEBHOOK_P_START_LOAD_PASSWORD" in res and "dry_run" not in res
    assert "resource_key: webhook_p_start_load" in next((out / "src").rglob("adf_webhook_*/defs.yaml")).read_text(encoding="utf-8")
    monkeypatch.setenv("ADF_WEBHOOK_P_START_LOAD_USERNAME", "svc")
    monkeypatch.setenv("ADF_WEBHOOK_P_START_LOAD_PASSWORD", "pw")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p_start_load")
    srv.shutdown()
    (sent,) = calls
    assert sent[2]["Authorization"] == "Basic " + base64.b64encode(b"svc:pw").decode() and json.loads(sent[3])["callBackUri"]


def test_row19_a_service_principal_webhook_takes_its_token_from_a_faked_token_endpoint(tmp_path, monkeypatch):
    import requests
    from dagster_community_components.resources.http_resource import component as hc
    hc._OAUTH2_TOKEN_CACHE.clear()
    token_calls = []

    def answer(method, path, headers, body):
        if path.endswith("/oauth2/v2.0/token"):
            token_calls.append((path, body.decode()))
            return 200, {"Content-Type": "application/json"}, json.dumps({"access_token": "sp-tok", "expires_in": 3600}).encode()
        uri = json.loads(body)["callBackUri"]
        import threading
        threading.Timer(0.3, lambda: requests.post(uri, json={"Output": 1}, timeout=10)).start()
        return 202, {}, b""
    base, calls, srv = _serve(answer)
    auth = {"type": "ServicePrincipal", "userTenant": "tid-7", "username": "app-7", "password": {"type": "SecureString", "value": "x"}, "resource": "api://jobs"}
    result, out, pkg = _project(tmp_path, _hook(f"{base}/hooks/load", auth))
    res = (out / "src" / pkg / "defs" / "webhook_p_start_load_resource" / "defs.yaml").read_text(encoding="utf-8")
    assert "oauth2_client_id: app-7" in res and "oauth2_scope: api://jobs/.default" in res and "ADF_WEBHOOK_P_START_LOAD_CLIENT_SECRET" in res
    monkeypatch.setenv("AZURE_AUTHORITY_HOST", base)
    monkeypatch.setenv("ADF_WEBHOOK_P_START_LOAD_CLIENT_SECRET", "s3cret")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p_start_load")
    srv.shutdown()
    assert token_calls[0][0] == "/tid-7/oauth2/v2.0/token" and "client_secret=s3cret" in token_calls[0][1] and "client_id=app-7" in token_calls[0][1]
    hook = [c for c in calls if c[1] == "/hooks/load"]
    assert hook[0][2]["Authorization"] == "Bearer sp-tok"


def test_row19_webhook_auth_through_a_credential_reference_stays_a_loud_stub(tmp_path):
    auth = {"type": "ServicePrincipal", "credential": {"referenceName": "spCred", "type": "CredentialReference"}, "resource": "api://jobs"}
    result, _, _ = _project(tmp_path, _hook("https://x.example/h", auth))
    (stub,) = result.meta["pipelines"]["P"]["stubs"]
    assert "credential reference" in str(stub)


# ---- row 20: Custom referenceObjects -> azure_batch_task_asset reference_files -----------------------------------------------------------------

def _windows_files(command_line: str) -> dict:
    """The files a reference_files PowerShell wrapper writes (decoded from its -EncodedCommand), and the command it runs."""
    script = base64.b64decode(command_line.rsplit(" ", 1)[1]).decode("utf-16-le")
    files = {m.group(1): json.loads(base64.b64decode(m.group(2))) for m in re.finditer(r"'([\w.]+\.json)'\), \[Convert\]::FromBase64String\('([^']+)'\)", script)}
    return files, script


def test_row20_a_custom_activity_s_reference_objects_become_reference_files_without_secrets(tmp_path, monkeypatch):
    import azure.batch
    acts, ls = _batch_factory(extendedProperties={"day": "2026-12-01"},
                              referenceObjects={"linkedServices": [_ref("Blob", "LinkedServiceReference"), _ref("Sql", "LinkedServiceReference")],
                                                "datasets": [_ref("Orders")]})
    ls["Sql"] = {"type": "AzureSqlDatabase", "typeProperties": {"server": "contoso.database.windows.net", "database": "sales", "userName": "etl",
                                                                 "password": {"type": "AzureKeyVaultSecret", "store": _ref("KV", "LinkedServiceReference"), "secretName": "sql-pw"}}}
    ds = {"Orders": {"linkedServiceName": _ref("Sql", "LinkedServiceReference"), "type": "AzureSqlTable", "typeProperties": {"schema": "dbo", "table": "orders"}}}
    result, out, pkg = _project(tmp_path, acts, linked_services=ls, datasets=ds)
    assert result.meta["pipelines"]["P"]["stubs"] == []
    text = next((out / "src").rglob("adf_batch_*/defs.yaml")).read_text(encoding="utf-8")
    assert "reference_files:" in text and "os: auto" in text and "POOL_OS" not in text and "DefaultEndpointsProtocol" not in text
    notes = " ".join(next(i for i in result.items if i.source == "P").notes)
    assert "Blob.connectionString" in notes                    # the dropped secret is reported, not written
    seen = []

    class Client:
        def __init__(self, creds, batch_url):
            self.job = types.SimpleNamespace(add=lambda p: None, delete=lambda j: None)
            self.task = types.SimpleNamespace(add=lambda job_id, task: seen.append(task),
                                              get=lambda j, t: types.SimpleNamespace(state="completed", execution_info=types.SimpleNamespace(exit_code=0, result="success", failure_info=None)))
            self.file = types.SimpleNamespace(get_from_task=lambda j, t, n: [b""])
            self.pool = types.SimpleNamespace(get=lambda p: types.SimpleNamespace(       # a Windows pool, as most ADF Custom pools are (os: auto, 0.10.236)
                virtual_machine_configuration=types.SimpleNamespace(node_agent_sku_id="batch.node.windows amd64"), cloud_service_configuration=None))
    monkeypatch.setattr(azure.batch, "BatchServiceClient", Client)
    monkeypatch.setenv("ADF_BATCH_BATCH_ACCESS_KEY", "k")
    monkeypatch.setenv("ADF_BATCH_BLOB_APPS_CONTAINER_URL", "https://x.blob.core.windows.net/apps?sv=1")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _materialize(_defs(monkeypatch, out, pkg), "p_run_exe")             # the load-time check refuses literal credentials: it passed
    (task,) = seen
    assert task.command_line.startswith("powershell.exe ")
    files, script = _windows_files(task.command_line)
    assert "'/c ' + 'cmd /c run.cmd'" in script
    act = files["activity.json"]
    assert act["name"] == "Run exe" and act["typeProperties"]["command"] == "cmd /c run.cmd" and act["typeProperties"]["extendedProperties"] == {"day": "2026-12-01"}
    assert act["typeProperties"]["referenceObjects"] == {"linkedServices": [{"referenceName": "Blob", "type": "LinkedServiceReference"},
                                                                             {"referenceName": "Sql", "type": "LinkedServiceReference"}],
                                                         "datasets": [{"referenceName": "Orders", "type": "DatasetReference"}]}
    blob, sql = files["linkedServices.json"]
    assert blob == {"name": "Blob", "properties": {"type": "AzureBlobStorage", "typeProperties": {}}}
    assert sql["properties"]["typeProperties"] == {"server": "contoso.database.windows.net", "database": "sales", "userName": "etl", "password": {
        "type": "AzureKeyVaultSecret", "secretName": "sql-pw", "store": {"referenceName": "KV", "type": "LinkedServiceReference"}}}
    (orders,) = files["datasets.json"]
    assert orders["name"] == "Orders" and orders["properties"]["typeProperties"] == {"schema": "dbo", "table": "orders"}
