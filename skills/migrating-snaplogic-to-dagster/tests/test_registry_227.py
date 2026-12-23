"""Registry 0.10.227 features the converter now emits (skills/REGISTRY-ADOPTION-PLAN.md, SnapLogic rows), RUN on Dagster with the real components
(SNAPLOGIC_TEST_PY). Local HTTP servers stand in for the APIs (HTTP Client, Salesforce REST and Bulk 2.0, a SnapLogic triggered task); dagster-aws is faked or
blocked. Nothing here was run against SnapLogic itself."""
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from test_convert import REG_PY, _ex, _lit, _snap, needs_dagster
from test_registry_adoption import _with_account
from test_registry_resources import SF_ENV, _convert, _fmt, _read, _run, _writer

BIN = bytes(range(256)) * 4 + b"\xff\xfe\x00\x80"          # not valid UTF-8: text decoding would corrupt it


class _Srv(BaseHTTPRequestHandler):
    """Two-page API whose second page is a 404; a binary file; Salesforce REST + Bulk 2.0; a SnapLogic triggered-task feed."""
    seen: list = []
    fail_rec: str | None = None

    def log_message(self, *a): ...

    def _send(self, body, code=200, ctype="application/json", headers=None):
        data = body if isinstance(body, bytes) else (body.encode() if isinstance(body, str) else json.dumps(body).encode())
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        return self.rfile.read(int(self.headers.get("content-length") or 0))

    def do_GET(self):
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        _Srv.seen.append(("GET", u.path, u.query))
        base = f"http://127.0.0.1:{self.server.server_port}"
        if u.path == "/p1":
            return self._send({"items": [1, 2], "next": {"url": base + "/p2", "more": True}})
        if u.path == "/p2":
            return self._send({"error": "gone", "next": {"more": False}}, 404)
        if u.path == "/bin":
            return self._send(BIN, ctype="application/octet-stream")
        if u.path.endswith("/sobjects/Account/describe"):
            return self._send({"fields": [{"name": "Id"}, {"name": "Name"}]})
        if u.path.endswith("/jobs/query/750Q"):
            return self._send({"id": "750Q", "state": "JobComplete"})
        if u.path.endswith("/jobs/query/750Q/results"):
            if q.get("locator") == ["L2"]:
                return self._send("Id,Name\n001B,Globex\n", ctype="text/csv", headers={"Sforce-Locator": "null"})
            return self._send("Id,Name\n001A,Acme\n", ctype="text/csv", headers={"Sforce-Locator": "L2"})
        if u.path.endswith("/jobs/ingest/750I"):
            return self._send({"id": "750I", "state": "JobComplete", "numberRecordsProcessed": 2, "numberRecordsFailed": 0})
        if u.path.startswith("/api/1/rest/slsched/feed/"):
            rec = q.get("rec_id", [""])[0]
            return self._send({"failed": rec}, 500) if rec == _Srv.fail_rec else self._send({"http_status_code": 200, "rec": rec})
        self._send({"error": "unknown " + u.path}, 500)

    def do_POST(self):
        body = json.loads(self._body() or b"{}")
        _Srv.seen.append(("POST", urlsplit(self.path).path, body))
        if self.path.endswith("/jobs/query"):
            return self._send({"id": "750Q"}, 200)
        if self.path.endswith("/jobs/ingest"):
            return self._send({"id": "750I", "contentUrl": "services/data/v58.0/jobs/ingest/750I/batches"}, 200)
        self._send({"error": "unknown"}, 500)

    def do_PUT(self):
        _Srv.seen.append(("PUT", urlsplit(self.path).path, self._body().decode()))
        self._send({}, 201)

    def do_PATCH(self):
        _Srv.seen.append(("PATCH", urlsplit(self.path).path, json.loads(self._body())))
        self._send({"id": "750I", "state": "UploadComplete"})


@pytest.fixture
def srv():
    s = HTTPServer(("127.0.0.1", 0), _Srv)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    _Srv.seen, _Srv.fail_rec = [], None
    yield f"http://127.0.0.1:{s.server_port}"
    s.shutdown()


def _env_from_example(out) -> dict:
    """Every variable the generated .env.example names, set to a dummy value."""
    return {ln.split("=", 1)[0]: "x" for ln in (out / ".env.example").read_text(encoding="utf-8").splitlines() if ln and not ln.startswith(("#", "SNAPLOGIC_FILE_ROOT")) and "=" in ln}


# ---- row 1: HTTP Client pagination through paginate(raise_on_failure=False, flatten=False); File Reader binary through request().content ------------------
def _client(iid, base, has_next, next_url):
    return _snap(iid, "apisuite-httpclient", "Call" + iid, {"httpMethod": _lit("GET"), "uri": _lit(base + "/p1"),
                                                           "pagination": {"value": {"hasNext": _ex(has_next), "nextUrl": _ex(next_url)}}})


@needs_dagster
def test_paginate_keeps_a_404_page_as_a_document_exactly_as_the_request_loop_did(tmp_path, srv):
    snaps = {"a": _client("a", srv, "$entity.next.more", "$entity.next.url"),                   # dotted paths: the registry paginate()
             "b": _client("b", srv, "$entity['next']['more']", "$entity['next']['url']"),       # bracket form: still the request() loop (sl.http_pages)
             "fa": _fmt("fa"), "wa": _writer("wa", "paginate.json"), "fb": _fmt("fb"), "wb": _writer("wb", "loop.json")}
    links = [("a", "output0", "fa", "input0"), ("fa", "output0", "wa", "input0"), ("b", "output0", "fb", "input0"), ("fb", "output0", "wb", "input0")]
    out, _ = _convert(tmp_path, snaps, links)
    src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    assert "next_url_field='next.url', has_next_field='next.more'" in src and "raise_on_failure=False, flatten=False" in src and src.count("sl.http_pages(") == 1
    _run(tmp_path, out, "p1")
    want = [{"entity": {"items": [1, 2], "next": {"url": srv + "/p2", "more": True}}, "original": {}, "statusCode": 200},
            {"entity": {"error": "gone", "next": {"more": False}}, "original": {}, "statusCode": 404}]
    assert _read(tmp_path, "paginate.json") == _read(tmp_path, "loop.json") == want            # same documents, same status codes, list body not flattened


def test_page_docs_keeps_the_request_loop_checks():
    from snaplogic_to_dagster import runtime as sl

    class P:
        def __init__(self, code, body):
            self.status_code, self.json, self.body, self.headers, self.url, self.success = code, body, json.dumps(body), {}, "u", 200 <= code < 300

    class R:
        def __init__(self, *pages):
            self.pages = list(pages)
    kw = dict(next_field="n", has_field="h", wrap="http")
    assert sl.page_docs(R(P(200, {"h": False})), {}, "GET", "u", max_pages=None, fail_non2xx=True, **kw) == [{"entity": {"h": False}, "original": {}, "statusCode": 200}]
    with pytest.raises(RuntimeError, match="returned HTTP 404"):
        sl.page_docs(R(P(200, {"h": True, "n": "x"}), P(404, {})), {}, "GET", "u", max_pages=None, fail_non2xx=True, **kw)
    with pytest.raises(sl.SnapLogicCaveat, match="not a boolean"):
        sl.page_docs(R(P(200, {"h": "yes", "n": "x"})), {}, "GET", "u", max_pages=None, fail_non2xx=False, **kw)
    with pytest.raises(sl.SnapLogicCaveat, match="Next URL evaluated to None"):
        sl.page_docs(R(P(200, {"h": True, "n": None})), {}, "GET", "u", max_pages=5, fail_non2xx=False, **kw)
    with pytest.raises(sl.SnapLogicCaveat, match="field 'h' is missing"):                     # as the translated $entity.h does in sl.http_pages
        sl.page_docs(R(P(200, {"h": True, "n": "x"}), P(404, {"error": "gone"})), {}, "GET", "u", max_pages=None, fail_non2xx=False, **kw)
    with pytest.raises(sl.SnapLogicCaveat, match="past a non-2xx page"):                      # the request loop would fetch on; paginate() stops: loud
        sl.page_docs(R(P(200, {"h": True, "n": "x"}), P(404, {"h": True, "n": "y"})), {}, "GET", "u", max_pages=None, fail_non2xx=False, **kw)
    with pytest.raises(sl.SnapLogicCaveat, match="did not stop after 1000 pages"):            # paginate() stopped at its cap with more pages to fetch
        sl.page_docs(R(P(200, {"h": True, "n": "x"})), {}, "GET", "u", max_pages=None, fail_non2xx=False, **kw)
    assert len(sl.page_docs(R(P(200, {"h": True, "n": "x"})), {}, "GET", "u", max_pages=1, fail_non2xx=False, **kw)) == 1     # the snap's own page limit


@needs_dagster
def test_file_reader_over_http_reads_binary_byte_for_byte_through_request_content(tmp_path, srv):
    snaps = {"r": _with_account(_snap("r", "binary-simpleread", "Read", {"filePath": _lit(srv + "/bin")}), "Files", "com-snaplogic-snaps-apisuite-basicauthaccount"),
             "w": _writer("w", "copy.bin")}
    out, _ = _convert(tmp_path, snaps, [("r", "output0", "w", "input0")])
    rt = (out / "src/snaplogic_project/snaplogic_rt.py").read_text(encoding="utf-8")
    assert "get_session()" not in rt and 'http.request("GET", url, timeout_seconds=900).content' in rt
    _run(tmp_path, out, "p1", env=_env_from_example(out))
    assert (tmp_path / "files" / "copy.bin").read_bytes() == BIN


# ---- row 2: Salesforce Read / Create with the Bulk API --------------------------------------------------------------------------------------
@needs_dagster
def test_salesforce_bulk_api_read_and_create_run_bulk_2_jobs(tmp_path, srv):
    acct = ("SF Prod", "com-snaplogic-snaps-salesforce-salesforceoauth2account")
    snaps = {"r": _with_account(_snap("r", "salesforce-read", "Read Accounts", {"objectType": _lit("Account"), "salesforceApi": _lit("Bulk API")}), *acct),
             "f": _fmt("f"), "w": _writer("w", "bulk_read.json"),
             "g": _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit('[{"LastName":"Acme"},{"LastName":"Globex"}]'), "arrayElementsAsDocuments": _lit(True)}),
             "c": _with_account(_snap("c", "salesforce-create", "Create Contacts", {"objectType": _lit("Contact"), "salesforceApi": _lit("Bulk API")}, ins=("input0",), outs=()), *acct)}
    out, proj = _convert(tmp_path, snaps, [("r", "output0", "f", "input0"), ("f", "output0", "w", "input0"), ("g", "output0", "c", "input0")])
    src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    assert ".bulk_query(sl.soql_all_fields(" in src and ".bulk_insert('Contact', X)" in src and ".create_record(" not in src
    assert {o.label: o.status for o in proj.pipelines[0].outcomes}["Create Contacts"] == "native"
    prelude = ("from dagster_community_components.resources.salesforce_resource.component import SalesforceResource\n"
               f"SalesforceResource._login = lambda self: {{'access_token': 'AT', 'instance_url': {srv!r}}}\n")
    _run(tmp_path, out, "p1", prelude, SF_ENV)
    assert _read(tmp_path, "bulk_read.json") == [{"Id": "001A", "Name": "Acme"}, {"Id": "001B", "Name": "Globex"}]      # both CSV pages, strings
    posts = [s for s in _Srv.seen if s[0] == "POST"]
    assert {"operation": "query", "query": "SELECT Id, Name FROM Account", "contentType": "CSV"} in [p[2] for p in posts]
    assert any(s[0] == "GET" and s[1].endswith("/jobs/query/750Q") for s in _Srv.seen)                                   # the query job was polled
    assert [s[2] for s in _Srv.seen if s[0] == "PUT"] == ["LastName\nAcme\nGlobex\n"]                                    # one ingest job, CSV upload
    assert any(s[0] == "PATCH" and s[2] == {"state": "UploadComplete"} for s in _Srv.seen)


# ---- row 3: Redshift Select through execute_query(fetch_results=True, fetch_dicts=True) ---------------------------------------------------------
_FAKE_RS = '''
import json, sys, types, contextlib
class Cur:
    description, rowcount = None, -1
    def execute(self, q, p=None):
        self.description = [("id",), ("name",)]
        self.rowcount = 0 if "empty" in q else 2
    def fetchall(self): return [] if self.rowcount == 0 else [(1, "ann"), (2, "bob")]
class Client:
    @contextlib.contextmanager
    def _get_conn(self): yield object()
    @contextlib.contextmanager
    def _get_cursor(self, conn): yield Cur()
class RCR:
    def __init__(self, **kw): pass
    def get_client(self): return Client()
for n in ("dagster_aws", "dagster_aws.redshift"):
    sys.modules[n] = types.ModuleType(n)
sys.modules["dagster_aws.redshift"].RedshiftClientResource = RCR
'''


@needs_dagster
def test_redshift_select_returns_dicts_and_no_rows_as_an_empty_result(tmp_path):
    rs = ("Redshift DW", "com-snaplogic-snap-api-sql-accounts-redshiftdatabaseaccount")
    snaps = {"s": _with_account(_snap("s", "redshift-select", "Sel", {"schemaName": _lit("public"), "tableName": _lit("people")}), *rs),
             "e": _with_account(_snap("e", "redshift-select", "Empty", {"schemaName": _lit("public"), "tableName": _lit("empty_t"), "ignoreEmptyResult": _lit(False)}), *rs),
             "fs": _fmt("fs"), "ws": _writer("ws", "rows.json"), "fe": _fmt("fe"), "we": _writer("we", "empty.json")}
    out, _ = _convert(tmp_path, snaps, [("s", "output0", "fs", "input0"), ("fs", "output0", "ws", "input0"), ("e", "output0", "fe", "input0"), ("fe", "output0", "we", "input0")])
    src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    assert "execute_query(q, None, fetch_results=True, fetch_dicts=True)" in src and "rs_rows" not in src
    _run(tmp_path, out, "p1", _FAKE_RS, _env_from_example(out))
    assert _read(tmp_path, "rows.json") == [{"id": 1, "name": "ann"}, {"id": 2, "name": "bob"}]
    assert _read(tmp_path, "empty.json") == [{}]                     # no rows -> [] from the resource -> SnapLogic's one empty document (Ignore empty result cleared)


# ---- rows 4 and 4b: Pipeline Execute through SnapLogicProjectComponent ----------------------------------------------------------------------
def _pe_project(tmp_path, pipeline="/acme/Shared/proj/ChildTask", n=3):
    gen = _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit(json.dumps([{"id": i} for i in range(1, n + 1)])), "arrayElementsAsDocuments": _lit(True)})
    pe = _snap("e", "flow-pipeexec", "Run child", {"pipeline": _lit(pipeline), "params": {"value": [{"paramName": {"value": "rec_id"}, "paramValue": _ex("$id")}]}},
               ins=("input0",), outs=())
    return _convert(tmp_path, {"g": gen, "e": pe}, [("g", "output0", "e", "input0")], name="parent")


def test_pipeline_execute_per_document_becomes_for_each_upstream_row_with_a_derived_url(tmp_path):
    out, proj = _pe_project(tmp_path)
    o = {x.label: x for x in proj.pipelines[0].outcomes}["Run child"]
    assert o.status == "native-with-todo" and "for_each_upstream_row" in o.todos[0] and "inferred" in o.todos[0]
    doc = yaml.safe_load((out / "src/snaplogic_project/defs/snaplogic_tasks/defs.yaml").read_text(encoding="utf-8"))
    assert doc["attributes"]["tasks"] == [{"name": "ChildTask", "project_space": "Shared", "project": "proj", "task_type": "triggered", "asset_name": "childtask_task",
                                           "deps": ["parent"], "project_path": "/acme/Shared/proj/ChildTask", "for_each_upstream_row": True,
                                           "upstream_asset_key": "parent__run_child_params", "max_concurrency": 1, "fail_fast": True}]
    assert "INVOKE_URL" not in (out / ".env.example").read_text(encoding="utf-8")             # derived: nothing to copy by hand
    src = (out / "src/snaplogic_project/defs/parent/parent.py").read_text(encoding="utf-8")
    assert "dg.graph_multi_asset(name='parent'" in src and "'parent__run_child_params': r01.task_rows" in src
    # a bare child name says nothing about the project: the invoke URL is still typed by hand
    out2, _ = _pe_project(tmp_path / "b", pipeline="ChildTask")
    t = yaml.safe_load((out2 / "src/snaplogic_project/defs/snaplogic_tasks/defs.yaml").read_text(encoding="utf-8"))["attributes"]["tasks"][0]
    assert t["invoke_url"] == "{{ env.SL_TASK_CHILDTASK_INVOKE_URL or 'SET_SL_TASK_CHILDTASK_INVOKE_URL' }}" and "project_space" not in t


_PE_RUN = '''
import json, sys
import dagster as dg
from snaplogic_project.definitions import defs
d = defs()
job = d.resolve_implicit_global_asset_job_def()
keys = [dg.AssetKey(["parent"]), dg.AssetKey(["parent__run_child_params"]), dg.AssetKey(["snaplogic", "childtask_task"])]
r = job.execute_in_process(asset_selection=keys, raise_on_error=False)
print("OK" if r.success else "FAILED", " ".join(str(e.event_specific_data) for e in r.all_events if e.is_failure))
'''


def _pe_run(tmp_path, out, base):
    y = out / "src/snaplogic_project/defs/snaplogic_tasks/defs.yaml"
    doc = yaml.safe_load(y.read_text(encoding="utf-8"))
    doc["attributes"].update(controlplane_url=base, default_execution_mode="sync")      # test only: the local server stands in for SnapLogic; no runtime polling
    y.write_text(yaml.safe_dump(doc), encoding="utf-8")
    (tmp_path / "home").mkdir(exist_ok=True)
    env = {**os.environ, "PYTHONPATH": str(out / "src"), "DAGSTER_HOME": str(tmp_path / "home"), "SNAPLOGIC_ORG": "acme", "SNAPLOGIC_EMAIL": "e@example.com",
           "SNAPLOGIC_PASSWORD": "pw"}
    p = subprocess.run([str(REG_PY), "-c", _PE_RUN], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    return p.stdout


@needs_dagster
def test_pipeline_execute_invokes_the_task_once_per_input_document_with_its_parameters(tmp_path, srv):
    out, _ = _pe_project(tmp_path)
    stdout = _pe_run(tmp_path, out, srv)
    assert stdout.startswith("OK"), stdout[-3000:]
    calls = [(s[1], s[2]) for s in _Srv.seen if s[1].startswith("/api/1/rest/slsched/feed/")]
    assert calls == [("/api/1/rest/slsched/feed/acme/Shared/proj/ChildTask", f"rec_id={i}") for i in (1, 2, 3)]


@needs_dagster
def test_pipeline_execute_fail_fast_stops_at_the_first_failed_invocation(tmp_path, srv):
    _Srv.fail_rec = "2"
    out, _ = _pe_project(tmp_path)
    stdout = _pe_run(tmp_path, out, srv)
    assert stdout.startswith("FAILED") and "fail_fast" in stdout, stdout[-3000:]
    assert [s[2] for s in _Srv.seen if s[1].startswith("/api/1/rest/slsched/feed/")] == ["rec_id=1", "rec_id=2"]      # row 3 never invoked


@needs_dagster
def test_ultra_task_url_matches_snaplogic_docs_and_run_config_params_reach_the_demo_invoke(tmp_path):
    from test_registry_resources import _pipeexec_project
    out, _ = _pipeexec_project(tmp_path)
    y = out / "src/snaplogic_project/defs/snaplogic_tasks/defs.yaml"
    doc = yaml.safe_load(y.read_text(encoding="utf-8"))
    doc["attributes"]["demo_mode"] = True
    y.write_text(yaml.safe_dump(doc), encoding="utf-8")
    script = '''
import dagster as dg
from dagster_community_components.integrations.snaplogic_project.component import _derive_invoke_url
# docs.snaplogic.com/manager/invoke-ultra-pipelines-tasks.html: {feed_master_uri}/api/1/rest/feed-master/queue/{org}/{project_space}/{project}/{task_name}
print("ULTRA", _derive_invoke_url("ultra", "https://feed.example.com", "acme", "Shared", "proj", "Orders Task"))
from snaplogic_project.definitions import defs
d = defs()
k = dg.AssetKey(["snaplogic", "remotechild_task"])
op = d.resolve_assets_def(k).op.name
inst = dg.DagsterInstance.ephemeral()
r = d.resolve_implicit_global_asset_job_def().execute_in_process(asset_selection=[k], instance=inst, run_config={"ops": {op: {"config": {"params": {"region": "eu"}}}}})
print("OK" if r.success else "FAILED")
print("\\n".join(e.user_message for e in inst.all_logs(r.run_id) if "simulated invoke" in (e.user_message or "")))
'''
    (tmp_path / "home").mkdir()
    env = {**os.environ, "PYTHONPATH": str(out / "src"), "DAGSTER_HOME": str(tmp_path / "home"), "SNAPLOGIC_EMAIL": "e@example.com", "SNAPLOGIC_PASSWORD": "pw"}
    p = subprocess.run([str(REG_PY), "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    assert "ULTRA https://feed.example.com/api/1/rest/feed-master/queue/acme/Shared/proj/Orders%20Task" in p.stdout
    assert "OK" in p.stdout and "'region': 'eu'" in p.stdout, p.stdout[-2000:]


# ---- row 5: File Reader on an AWS account loads without dagster-aws ---------------------------------------------------------------------
@needs_dagster
def test_s3_file_reader_project_loads_without_dagster_aws_and_names_the_install(tmp_path):
    snaps = {"r": _with_account(_snap("r", "binary-simpleread", "Read", {"filePath": _lit("s3://bkt/in.json")}), "AWS", "com-snaplogic-snaps-binary-aws-s3-awsaccount"),
             "w": _writer("w", "x.json")}
    out, _ = _convert(tmp_path, snaps, [("r", "output0", "w", "input0")])
    prelude = "import sys\nsys.modules['dagster_aws'] = None\nsys.modules['dagster_aws.s3'] = None\n"        # import dagster_aws -> ImportError
    stdout = _run(tmp_path, out, "p1", prelude, _env_from_example(out), expect_ok=False)
    assert "pip install dagster-aws" in stdout, stdout[-2000:]
