"""Snaps routed through registry resources, RUN on Dagster with the real registry components (SNAPLOGIC_TEST_PY): HTTP Client and REST Get through
HTTPResource.request()/paginate() against a local server; Salesforce Read/Create through SalesforceResource against a local server standing in for the REST API
(only the OAuth login is replaced); Redshift Select/Execute/Delete with dagster-aws faked (SQL and cursor use are checked, not a cluster); SQL Server Select on a
SQLite engine (MssqlResource.get_engine replaced); File Reader/Writer through S3ResourceComponent and SFTPResourceComponent with dagster-aws and paramiko faked;
Pipeline Execute bridged to SnapLogicProjectComponent. Also: the generated pyproject lists exactly what the generated code imports."""
import ast
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from snaplogic_to_dagster.convert import convert_files
from test_convert import REG_PY, _ex, _lit, _slp, _snap, needs_dagster
from test_registry_adoption import _with_account

FIX = Path(__file__).parent / "synthetic"          # hand-written, setting keys copied from public exports (see fixtures/NOTICE.md)
FMT = {"formatSingleDocument": _lit(False), "jsonLines": _lit(False), "prettyPrint": _lit(False), "contentPath": _lit("$")}


def _writer(iid, name):
    return _snap(iid, "binary-write", "W" + iid, {"filename": _lit(name), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)}, ins=("input0",), outs=())


def _fmt(iid):
    return _snap(iid, "transform-jsonformatter", "F" + iid, FMT, ins=("input0",))


def _convert(tmp_path, snaps, links, name="p1", params=()):
    tmp_path.mkdir(parents=True, exist_ok=True)
    f = tmp_path / f"{name}.slp"
    f.write_text(json.dumps(_slp(snaps, links, params)), encoding="utf-8")
    out = tmp_path / "out"
    proj = convert_files([f], out)
    return out, proj


def _run(tmp_path, out, mod, prelude="", env=None, expect_ok=True):
    """Materialize the pipeline asset with the project's own resources (from its defs.yaml files)."""
    script = (prelude + "\nimport dagster as dg\n"
              "from snaplogic_project import snaplogic_rt as sl\n"
              f"from snaplogic_project.defs.{mod} import {mod} as m\n"
              "from snaplogic_project.definitions import defs\n"
              "d = defs()\n"
              f"r = dg.materialize([m.{mod}_asset], resources={{**d.resources, 'sl_params_{mod}': sl.ParamsResource(values_json=m.PARAM_DEFAULTS)}}, raise_on_error=False)\n"
              "print('SUCCESS' if r.success else 'FAILED')\n"
              "print(' '.join(str(e.event_specific_data) for e in r.all_events if e.is_failure))\n")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home), **(env or {})}
    p = subprocess.run([str(REG_PY), "-c", script], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    assert ("SUCCESS" in p.stdout) == expect_ok, p.stdout[-3000:] + p.stderr[-3000:]
    return p.stdout


def _read(tmp_path, name):
    return json.loads((tmp_path / "files" / name).read_text(encoding="utf-8"))


# ---- HTTP Client and REST Get ---------------------------------------------------------------------------------------------------------
class _Api(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a): ...

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
        _Api.seen.append(("POST", self.path, self.headers.get("content-type"), data))
        self._send({"got": json.loads(data)}, 201)

    def do_GET(self):
        _Api.seen.append(("GET", self.path, self.headers.get("Authorization"), ""))
        u = urlsplit(self.path)
        if u.path == "/missing":
            return self._send({"error": "nope"}, 404)
        if u.path == "/hub":
            off = int(parse_qs(u.query).get("vidOffset", ["0"])[0])
            return self._send({"contacts": [off], "has-more": off < 2, "vid-offset": off + 1})
        if u.path == "/pets/1":
            return self._send({"id": 1, "auth": self.headers.get("Authorization")})
        self._send({"error": "unknown"}, 500)


@pytest.fixture
def api():
    srv = HTTPServer(("127.0.0.1", 0), _Api)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Api.seen = []
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def _http_snaps(base, error_view=False):
    cp = {"value": {"connection": {"value": {"readTimeout": {"value": 30}}}, "outputProps": {"value": {"errorRespToErrorview": {"value": error_view}}}}}
    gen = _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit(json.dumps([{"name": "x", "bearer_token": "T1", "url": base}])),
                                                        "arrayElementsAsDocuments": _lit(True)})
    post = _snap("p", "apisuite-httpclient", "Post", {"httpMethod": _lit("POST"), "uri": _lit(base + "/echo"), "clientProperties": cp,
                                                      "httpEntity": {"value": {"entityType": {"value": "raw"}, "rawEntity": _ex("$")}}}, ins=("input0",))
    miss = _snap("m", "apisuite-httpclient", "Missing", {"httpMethod": _lit("GET"), "uri": _lit(base + "/missing"), "clientProperties": cp,
                                                         "httpEntity": {"value": {"entityType": {"value": "none"}}}})
    hub = _snap("h", "apisuite-httpclient", "Hub", {"httpMethod": _lit("GET"), "uri": _lit(base + "/hub"), "clientProperties": cp,
                                                    "pagination": {"value": {"hasNext": _ex("$entity['has-more']"),
                                                                             "nextUrl": _ex(f'"{base}/hub?vidOffset=" + $entity[\'vid-offset\']')}}})
    rest = _snap("r", "rest-get", "Rest", {"serviceUrl": _ex('$url + "/pets/1"'), "timeout": {"value": 30},
                                           "header": {"value": [{"headerKey": _lit("Authorization"), "headerValue": _ex("'Bearer ' + $bearer_token")}]},
                                           "hasNext": _ex(None), "nextUrl": _ex(None), "processArray": {"value": False}, "rawData": {"value": False},
                                           "responseEntityType": {"value": "DEFAULT"}, "queryParams": {"value": []}}, ins=("input0",))
    snaps = {"g": gen, "p": post, "m": miss, "h": hub, "r": rest, "f1": _fmt("f1"), "w1": _writer("w1", "post.json"), "f2": _fmt("f2"), "w2": _writer("w2", "missing.json"),
             "f3": _fmt("f3"), "w3": _writer("w3", "hub.json"), "f4": _fmt("f4"), "w4": _writer("w4", "rest.json")}
    links = [("g", "output0", "p", "input0"), ("p", "output0", "f1", "input0"), ("f1", "output0", "w1", "input0"), ("m", "output0", "f2", "input0"),
             ("f2", "output0", "w2", "input0"), ("h", "output0", "f3", "input0"), ("f3", "output0", "w3", "input0"), ("g", "output0", "r", "input0"),
             ("r", "output0", "f4", "input0"), ("f4", "output0", "w4", "input0")]
    return snaps, links


def test_http_snaps_use_the_registry_request_and_an_anonymous_resource(tmp_path):
    out, proj = _convert(tmp_path, *_http_snaps("http://127.0.0.1:1"))
    src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    assert "sl.request(" not in src and "requests.Session" not in src and "get_session()" not in src
    assert src.count("sl.http_call(context.resources.sl_http_anonymous") == 3 and "sl.http_pages(context.resources.sl_http_anonymous" in src
    assert "request entity" not in src                                   # the raw body is converted, not a caveat
    doc = yaml.safe_load((out / "src/snaplogic_project/defs/resources/sl_http_anonymous/defs.yaml").read_text(encoding="utf-8"))
    assert doc == {"type": "dagster_community_components.HTTPResourceComponent", "attributes": {"resource_key": "sl_http_anonymous"}}
    st = {o.label: o.status for o in proj.pipelines[0].outcomes}
    assert st["Post"] == st["Missing"] == st["Hub"] == st["Rest"] == "native-with-todo"
    # entity types other than none/raw stay loud
    snaps = {"a": _snap("a", "apisuite-httpclient", "Form", {"httpMethod": _lit("POST"), "uri": _lit("https://x.invalid/"),
                                                             "httpEntity": {"value": {"entityType": {"value": "x-www-form-urlencoded"}}}})}
    out2, _ = _convert(tmp_path / "b", snaps, [])
    assert "sl.caveat('HTTP Client request entity type x-www-form-urlencoded is not converted')" in (out2 / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")


@needs_dagster
def test_http_client_and_rest_get_run_through_the_registry_resource(tmp_path, api):
    out, _ = _convert(tmp_path, *_http_snaps(api))
    _run(tmp_path, out, "p1")
    post = _read(tmp_path, "post.json")
    assert post[0]["statusCode"] == 201 and post[0]["entity"] == {"got": {"name": "x", "bearer_token": "T1", "url": api}}
    assert any(s[0] == "POST" and s[2] == "application/json" for s in _Api.seen)           # an object entity is sent as JSON
    assert _read(tmp_path, "missing.json") == [{"entity": {"error": "nope"}, "original": {}, "statusCode": 404}]   # not sent to an error view: a document
    assert [p["entity"]["contacts"] for p in _read(tmp_path, "hub.json")] == [[0], [1], [2]]                     # stops when has-more is false
    rest = _read(tmp_path, "rest.json")[0]
    assert rest["entity"] == {"id": 1, "auth": "Bearer T1"} and rest["statusLine"] == {"statusCode": 200} and rest["original"]["name"] == "x"


@needs_dagster
def test_http_client_error_view_setting_fails_the_op_on_non_2xx(tmp_path, api):
    out, _ = _convert(tmp_path, *_http_snaps(api, error_view=True))
    stdout = _run(tmp_path, out, "p1", expect_ok=False)
    assert "returned HTTP 404" in stdout and "error view" in stdout


# ---- Salesforce ------------------------------------------------------------------------------------------------------------------------
class _Sf(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a): ...

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlsplit(self.path)
        _Sf.seen.append(("GET", u.path, parse_qs(u.query).get("q", [""])[0], self.headers.get("Authorization")))
        if u.path.endswith("/sobjects/Account/describe"):
            return self._send({"fields": [{"name": "Id"}, {"name": "Name"}]})
        if u.path.endswith("/query"):
            return self._send({"records": [{"attributes": {"type": "Account"}, "Id": "001A", "Name": "Acme"}], "nextRecordsUrl": "/services/data/v58.0/query/01g-2"})
        if u.path.endswith("/query/01g-2"):
            return self._send({"records": [{"attributes": {"type": "Account"}, "Id": "001B", "Name": "Globex"}]})
        self._send([{"message": "not found"}], 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])).decode())
        _Sf.seen.append(("POST", self.path, body, self.headers.get("Authorization")))
        self._send({"id": "003" + body["LastName"][:2], "success": True, "errors": []}, 201)


SF_ENV = {"SL_SALESFORCE_SF_PROD_USER": "u@example.com", "SL_SALESFORCE_SF_PROD_CONSUMER_KEY": "ck", "SL_SALESFORCE_SF_PROD_CONSUMER_SECRET": "cs",
          "SL_SALESFORCE_SF_PROD_PASSWORD": "pw", "SL_SALESFORCE_SF_PROD_SECURITY_TOKEN": "st"}


def test_salesforce_fixture_converts_through_the_resource(tmp_path):
    proj = convert_files([FIX / "salesforce_synthetic.slp"], tmp_path / "p")
    st = {o.label: o.status for o in proj.pipelines[0].outcomes}
    assert st["Read Accounts"] == "native-with-todo" and st["Create Contacts"] == "native-with-todo"
    src = (tmp_path / "p/src/snaplogic_project/defs/salesforce_synthetic/salesforce_synthetic.py").read_text(encoding="utf-8")
    assert ".soql(sl.soql_all_fields(context.resources.sl_salesforce_sf_prod, 'Account'))" in src and ".create_record('Contact', doc)" in src
    attrs = yaml.safe_load((tmp_path / "p/src/snaplogic_project/defs/resources/sl_salesforce_sf_prod/defs.yaml").read_text(encoding="utf-8"))["attributes"]
    assert attrs["consumer_secret_env_var"] == "SL_SALESFORCE_SF_PROD_CONSUMER_SECRET"           # the component's password grant requires it
    # a setting whose .slp key is not confirmed (e.g. a WHERE clause) makes the op a loud stub, never ignored
    raw = json.loads((FIX / "salesforce_synthetic.slp").read_text(encoding="utf-8"))
    raw["snap_map"]["r"]["property_map"]["settings"]["whereClause"] = {"value": "Name = 'x'", "expression": False}
    f = tmp_path / "w.slp"
    f.write_text(json.dumps(raw), encoding="utf-8")
    proj2 = convert_files([f], tmp_path / "q")
    o = next(o for o in proj2.pipelines[0].outcomes if o.label == "Read Accounts")
    assert o.status == "stub" and "whereClause" in " ".join(o.todos)
    assert "sl.caveat('Salesforce Read settings not converted (unconfirmed keys): whereClause')" in (tmp_path / "q/src/snaplogic_project/defs/w/w.py").read_text(encoding="utf-8")


def test_salesforce_soql_takes_the_single_select_setting_and_is_loud_otherwise(tmp_path):
    acct = ("SF Prod", "com-snaplogic-snaps-salesforce-salesforceoauth2account")
    snaps = {"q": _with_account(_snap("q", "salesforce-query", "SOQL", {"soqlQuery": _lit("SELECT Id FROM Account"), "salesforceApi": _lit("REST API")}), *acct)}
    out, proj = _convert(tmp_path, snaps, [])
    assert proj.pipelines[0].outcomes[0].status == "native-with-todo" and "'soqlQuery' was taken as the SOQL Query" in proj.pipelines[0].outcomes[0].todos[0]
    assert ".soql('SELECT Id FROM Account')" in (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    snaps = {"q": _with_account(_snap("q", "salesforce-query", "SOQL", {"salesforceApi": _lit("REST API")}), *acct)}
    _, proj = _convert(tmp_path / "b", snaps, [])
    assert proj.pipelines[0].outcomes[0].status == "stub"


@needs_dagster
def test_salesforce_read_and_create_run_through_the_resource(tmp_path):
    srv = HTTPServer(("127.0.0.1", 0), _Sf)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Sf.seen = []
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        out = tmp_path / "p"
        convert_files([FIX / "salesforce_synthetic.slp"], out)
        prelude = ("from dagster_community_components.resources.salesforce_resource.component import SalesforceResource\n"
                   f"SalesforceResource._login = lambda self: {{'access_token': 'AT', 'instance_url': {base!r}}}\n")
        _run(tmp_path, out, "salesforce_synthetic", prelude, SF_ENV)
    finally:
        srv.shutdown()
    q = [s for s in _Sf.seen if s[1].endswith("/query")][0]
    assert q[2] == "SELECT Id, Name FROM Account" and q[3] == "Bearer AT"
    assert [s[2] for s in _Sf.seen if s[0] == "POST"] == [{"LastName": "Acme"}, {"LastName": "Globex"}]
    created = _read(tmp_path, "created.json")
    assert [c["id"] for c in created] == ["003Ac", "003Gl"] and created[0]["original"] == {"LastName": "Acme"}


# ---- Redshift and SQL Server ------------------------------------------------------------------------------------------------------------
_FAKE_AWS = '''
import json, sys, types, contextlib
REC = []
class Cur:
    description, rowcount = None, -1
    def execute(self, q, p=None):
        REC.append([q, p])
        sel = q.lstrip().upper().startswith("SELECT")
        self.description, self.rowcount = ([("id",), ("name",)], 2) if sel else (None, 1)
    def fetchall(self): return [(1, "ann"), (2, "bob")]
    def close(self): pass
class Conn:
    def cursor(self): return Cur()
class Client:
    @contextlib.contextmanager
    def _get_conn(self): yield Conn()
    @contextlib.contextmanager
    def _get_cursor(self, conn): yield Cur()
class RCR:
    def __init__(self, **kw): pass
    def get_client(self): return Client()
for n in ("dagster_aws", "dagster_aws.redshift"):
    sys.modules[n] = types.ModuleType(n)
sys.modules["dagster_aws.redshift"].RedshiftClientResource = RCR
import atexit
atexit.register(lambda: open(CALLS, "w").write(json.dumps(REC)))
from sqlalchemy import create_engine, text
ENG = create_engine("sqlite:///" + DB)
with ENG.begin() as c:
    c.execute(text("create table employees (id integer, name text)"))
    c.execute(text("insert into employees values (7, 'cy')"))
from dagster_community_components.resources.mssql_resource.component import MssqlResource
MssqlResource.get_engine = lambda self: ENG
'''

SQL_ENV = {**{f"SL_REDSHIFT_REDSHIFT_DW_{k}": "x" for k in ("HOST", "DATABASE", "USER", "PASSWORD")},
           **{f"SL_MSSQL_SQL_SERVER_{k}": "x" for k in ("HOST", "DATABASE", "USER", "PASSWORD")}}


def test_sql_fixture_converts_selects_and_execute(tmp_path):
    proj = convert_files([FIX / "sql_synthetic.slp"], tmp_path / "p")
    st = {o.label: o.status for o in proj.pipelines[0].outcomes}
    assert st["Redshift Select"] == st["SQL Server Select"] == "native-with-todo" and st["Redshift Execute"] == "native"     # a non-query statement, output unlinked
    deps = (tmp_path / "p/pyproject.toml").read_text(encoding="utf-8")
    assert '"sqlalchemy>=2"' in deps and '"pymssql"' in deps and '"dagster-aws"' in deps and '"boto3"' not in deps


@needs_dagster
def test_redshift_and_sql_server_selects_run_with_column_names(tmp_path):
    out = tmp_path / "p"
    convert_files([FIX / "sql_synthetic.slp"], out)
    calls = tmp_path / "calls.json"
    prelude = f"CALLS, DB = {str(calls)!r}, {str(tmp_path / 'ms.db').replace(chr(92), '/')!r}\n" + _FAKE_AWS
    _run(tmp_path, out, "sql_synthetic", prelude, SQL_ENV)
    assert _read(tmp_path, "redshift.json") == [{"id": 1, "name": "ann"}, {"id": 2, "name": "bob"}]       # no input view: no 'original'
    assert _read(tmp_path, "mssql.json") == [{"id": 7, "name": "cy"}]
    sqls = [c[0] for c in json.loads(calls.read_text(encoding="utf-8"))]
    assert """SELECT * FROM "snappod"."employee_data" WHERE employee_code = 'E7'""" in sqls          # schema-qualified table used as given; parameter applied
    assert "delete from snappod.staging where loaded = true" in sqls


def test_redshift_delete_refuses_unknown_settings_before_deleting(tmp_path):
    rs = ("Redshift DW", "com-snaplogic-snap-api-sql-accounts-redshiftdatabaseaccount")
    snaps = {"d": _with_account(_snap("d", "redshift-delete", "Del", {"schemaName": _lit("s"), "tableName": _lit("t"), "deleteCondition": _lit("id = 1")}, outs=()), *rs)}
    out, proj = _convert(tmp_path, snaps, [])
    src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    assert proj.pipelines[0].outcomes[0].status == "stub"
    assert src.index("sl.caveat('Redshift Delete settings not converted (unconfirmed keys): deleteCondition')") < src.index("execute_query(")
    snaps = {"d": _with_account(_snap("d", "redshift-delete", "Del", {"schemaName": _lit("s"), "tableName": _lit("t")}, outs=()), *rs)}
    out, proj = _convert(tmp_path / "b", snaps, [])
    assert proj.pipelines[0].outcomes[0].status == "native-with-todo"
    assert "execute_query(sl.delete_sql('s', 't', None))" in (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")


def test_sql_helpers():
    from snaplogic_to_dagster import runtime as sl
    assert sl.select_sql('"s" ', '"s"."t"', "a = 1", 5, 10) == 'SELECT * FROM "s"."t" WHERE a = 1 LIMIT 5 OFFSET 10'
    assert sl.select_sql("s", "t", None) == "SELECT * FROM s.t" and sl.delete_sql(None, "t", "") == "DELETE FROM t"
    assert sl.with_original([], {"a": 1}, True, False) == [{"original": {"a": 1}}] and sl.with_original([], {}, False, False) == [{}]
    assert sl.with_original([{"x": 1}], {"a": 1}, True, True) == [{"x": 1, "original": {"a": 1}}] and sl.with_original([], {}, True, True) == []


# ---- File Reader / Writer through S3 and SFTP resources --------------------------------------------------------------------------------
_FAKE_S3_SFTP = '''
import io, json, sys, types
import dagster as dg
STORE = {"bkt/in/data.json": json.dumps([{"a": 1}, {"a": 2}]).encode()}
SFTP = {}
class S3Client:
    def get_object(self, Bucket, Key): return {"Body": io.BytesIO(STORE[Bucket + "/" + Key])}
class S3Resource(dg.ConfigurableResource):
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    def get_client(self):
        assert self.aws_access_key_id == "AK", self.aws_access_key_id
        return S3Client()
for n in ("dagster_aws", "dagster_aws.s3"):
    sys.modules[n] = types.ModuleType(n)
sys.modules["dagster_aws.s3"].S3Resource = S3Resource
class F(io.BytesIO):
    def __init__(self, path): super().__init__(); self.path = path
    def close(self): SFTP[self.path] = self.getvalue(); super().close()
class Sftp:
    def stat(self, p):
        if p not in SFTP: raise OSError(p)
    def mkdir(self, p): SFTP[p] = b"<dir>"
    def open(self, p, mode): return F(p)
    def close(self): pass
class SSH:
    def load_system_host_keys(self): pass
    def set_missing_host_key_policy(self, p): pass
    def connect(self, **kw): assert kw["hostname"] == "sftp.example" and kw["password"] == "PW", kw
    def open_sftp(self): return Sftp()
pm = types.ModuleType("paramiko")
pm.SSHClient, pm.RejectPolicy, pm.AutoAddPolicy = SSH, object, object
sys.modules["paramiko"] = pm
import atexit
atexit.register(lambda: open(OUTF, "w").write(json.dumps({k: v.decode() for k, v in SFTP.items()})))
'''


def test_file_reader_writer_use_s3_and_sftp_resources(tmp_path):
    snaps = {"r": _with_account(_snap("r", "binary-simpleread", "Read", {"filePath": _lit("s3://bkt/in/data.json")}), "AWS", "com-snaplogic-snaps-binary-aws-s3-awsaccount"),
             "w": _with_account(_snap("w", "binary-write", "Write", {"filename": _lit("sftp://sftp.example/out/x.json"), "fileAction": _lit("OVERWRITE"),
                                                                    "createDir": _lit(True)}, ins=("input0",), outs=()), "Box", "com-snaplogic-snaps-binary-sftpaccount")}
    out, proj = _convert(tmp_path, snaps, [("r", "output0", "w", "input0")])
    src = (out / "src/snaplogic_project/defs/p1/p1.py").read_text(encoding="utf-8")
    assert "sl.read_url('s3://bkt/in/data.json', context.resources.sl_s3_aws, None, sftp=None)" in src
    assert "path = 'sftp://sftp.example/out/x.json'" in src and "sl.write_url(blob, path, True, None, sftp=context.resources.sl_sftp_box)" in src
    s3 = yaml.safe_load((out / "src/snaplogic_project/defs/resources/sl_s3_aws/defs.yaml").read_text(encoding="utf-8"))
    assert s3["type"].endswith("S3ResourceComponent") and s3["attributes"]["aws_access_key_id_env_var"] == "SL_S3_AWS_ACCESS_KEY_ID"
    deps = (out / "pyproject.toml").read_text(encoding="utf-8")
    assert '"dagster-aws"' in deps and '"boto3"' in deps and '"paramiko"' in deps and '"sqlalchemy' not in deps
    assert {o.status for o in proj.pipelines[0].outcomes} == {"native"}


@needs_dagster
def test_file_reader_writer_run_through_s3_and_sftp_resources(tmp_path):
    test_file_reader_writer_use_s3_and_sftp_resources(tmp_path)
    outf = tmp_path / "sftp.json"
    _run(tmp_path, tmp_path / "out", "p1", f"OUTF = {str(outf)!r}\n" + _FAKE_S3_SFTP,
         {"SL_S3_AWS_ACCESS_KEY_ID": "AK", "SL_S3_AWS_SECRET_ACCESS_KEY": "SK", "SL_SFTP_BOX_HOST": "sftp.example", "SL_SFTP_BOX_USER": "u", "SL_SFTP_BOX_PASSWORD": "PW"})
    written = json.loads(outf.read_text(encoding="utf-8"))
    assert json.loads(written["/out/x.json"]) == [{"a": 1}, {"a": 2}] and written["/out"] == "<dir>"


def test_sftp_path_without_an_account_is_loud(tmp_path):
    snaps = {"w": _snap("w", "binary-simpleread", "Read", {"filePath": _lit("sftp://h/x.csv")})}
    _, proj = _convert(tmp_path, snaps, [])
    assert any("no SFTP account" in t for t in proj.pipelines[0].outcomes[0].todos)
    from snaplogic_to_dagster import runtime as sl
    with pytest.raises(sl.SnapLogicCaveat, match="no SFTP account"):
        sl.read_url("sftp://h/x.csv")


# ---- Pipeline Execute -> SnapLogicProjectComponent ------------------------------------------------------------------------------------
def _pipeexec_project(tmp_path):
    parent = {"a": _snap("a", "flow-pipeexec", "Run remote", {"pipeline": _lit("RemoteChild"), "params": {"value": [{"paramName": {"value": None}, "paramValue": _ex(None)}]}}, outs=()),
              "b": _snap("b", "flow-pipeexec", "Run local", {"pipeline": _lit("LocalChild"), "params": {"value": []}}, outs=()),
              "c": _snap("c", "flow-pipeexec", "Run dynamic", {"pipeline": _ex("_child"), "params": {"value": []}}, outs=())}
    child = {"x": _snap("x", "transform-jsongenerator", "Gen", {"editable_content": _lit("[]")})}
    (tmp_path / "parent.slp").write_text(json.dumps(_slp(parent, [])), encoding="utf-8")
    (tmp_path / "LocalChild.slp").write_text(json.dumps(_slp(child, [])), encoding="utf-8")
    out = tmp_path / "out"
    return out, convert_files([tmp_path / "parent.slp", tmp_path / "LocalChild.slp"], out)


def test_pipeline_execute_child_not_in_export_is_bridged_to_a_snaplogic_task(tmp_path):
    out, proj = _pipeexec_project(tmp_path)
    st = {o.label: o for o in next(r for r in proj.pipelines if r.slug == "parent").outcomes}
    assert st["Run remote"].status == "native-with-todo" and "SL_TASK_REMOTECHILD_INVOKE_URL" in st["Run remote"].todos[0]
    # a child in the export with no parameters runs after the parent as its own asset; a run-time child is looked up by name when the op runs
    assert st["Run local"].status == "native-with-todo" and "runs once after this pipeline" in st["Run local"].todos[0]
    assert st["Run dynamic"].status == "native-with-todo" and any("chosen by an expression at run time" in t for t in st["Run dynamic"].todos)
    doc = yaml.safe_load((out / "src/snaplogic_project/defs/snaplogic_tasks/defs.yaml").read_text(encoding="utf-8"))
    assert doc["type"] == "dagster_community_components.SnapLogicProjectComponent" and doc["attributes"]["demo_mode"] is False
    assert doc["attributes"]["tasks"] == [{"name": "RemoteChild", "invoke_url": "{{ env.SL_TASK_REMOTECHILD_INVOKE_URL or 'SET_SL_TASK_REMOTECHILD_INVOKE_URL' }}",
                                           "asset_name": "remotechild_task", "deps": ["parent"]}]
    env = (out / ".env.example").read_text(encoding="utf-8")
    assert "SL_TASK_REMOTECHILD_INVOKE_URL=" in env and "SNAPLOGIC_ORG=" in env
    assert '"requests"' in (out / "pyproject.toml").read_text(encoding="utf-8")


@needs_dagster
def test_pipeline_execute_task_loads_and_fails_loudly_without_its_invoke_url(tmp_path):
    out, _ = _pipeexec_project(tmp_path)
    script = ("import dagster as dg\n"
              "from snaplogic_project.definitions import defs\n"
              "d = defs()\n"
              "g = d.resolve_asset_graph()\n"
              "k = dg.AssetKey(['snaplogic', 'remotechild_task'])\n"
              "print('DEPS', sorted(x.to_user_string() for x in g.get(k).parent_keys))\n"
              "job = d.resolve_implicit_global_asset_job_def()\n"
              "r = job.execute_in_process(asset_selection=[k], raise_on_error=False)\n"
              "print('OK' if r.success else 'FAILED', ' '.join(str(e.event_specific_data) for e in r.all_events if e.is_failure))\n")
    (tmp_path / "home").mkdir()
    env = {**os.environ, "PYTHONPATH": str(out / "src"), "DAGSTER_HOME": str(tmp_path / "home"), "SNAPLOGIC_EMAIL": "e@example.com", "SNAPLOGIC_PASSWORD": "pw"}
    env.pop("SL_TASK_REMOTECHILD_INVOKE_URL", None)
    p = subprocess.run([str(REG_PY), "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    assert "DEPS ['parent']" in p.stdout
    assert "FAILED" in p.stdout and "SET_SL_TASK_REMOTECHILD_INVOKE_URL" in p.stdout, p.stdout[-2000:]


# ---- dependencies match what the generated code imports ---------------------------------------------------------------------------------
def test_runtime_imports_only_the_standard_library_at_module_level():
    tree = ast.parse((Path(__file__).parent.parent / "src/snaplogic_to_dagster/runtime.py").read_text(encoding="utf-8"))
    mods = set()
    for node in tree.body:                                           # module level only; `try: import dagster` is guarded and dagster is always a dependency
        for n in ([node] if isinstance(node, (ast.Import, ast.ImportFrom)) else []):
            mods.update(a.name.split(".")[0] for a in n.names) if isinstance(n, ast.Import) else mods.add((n.module or "").split(".")[0])
    assert mods <= set(sys.stdlib_module_names) | {"__future__"}, mods


def test_pyproject_lists_only_what_the_generated_code_needs(tmp_path):
    def deps(snaps, links=()):
        out, _ = _convert(tmp_path / str(len(list(tmp_path.iterdir()))), snaps, list(links))
        text = (out / "pyproject.toml").read_text(encoding="utf-8")
        return [d.strip(' "') for d in text.split("dependencies = [", 1)[1].split("]", 1)[0].split(",")]
    gen = {"g": _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit("[{}]")})}
    assert deps(gen) == ["dagster>=1.11", "dagster-community-components>=0.10.237"]          # no boto3, no requests, no sqlalchemy
    local = {**gen, "f": _fmt("f"), "w": _writer("w", "out.json")}
    assert deps(local, [("g", "output0", "f", "input0"), ("f", "output0", "w", "input0")]) == ["dagster>=1.11", "dagster-community-components>=0.10.237"]
    s3 = {**gen, "f": _fmt("f"), "w": _snap("w", "binary-write", "W", {"filename": _ex("'s3://b/' + _k"), "fileAction": _lit("OVERWRITE")}, ins=("input0",), outs=())}
    assert "boto3" in deps(s3, [("g", "output0", "f", "input0"), ("f", "output0", "w", "input0")])       # an expression path could be s3://, read with boto3
    ms = {**gen, "i": _with_account(_snap("i", "sqlserver-insert", "Ins", {"tableName": _lit("t")}, ins=("inputRows",), outs=()), "SQL", "com-snaplogic-snap-api-sql-accounts-sqlserverdatabaseaccount")}
    d = deps(ms, [("g", "output0", "i", "inputRows")])
    assert "sqlalchemy>=2" in d and "pymssql" in d and "boto3" not in d
