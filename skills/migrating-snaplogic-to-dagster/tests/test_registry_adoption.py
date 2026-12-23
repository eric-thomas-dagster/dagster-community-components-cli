"""Registry 0.10.206 features the converter now emits, RUN on Dagster with the real components in the registry venv (SNAPLOGIC_TEST_PY, default reg206):
HTTP resource without `base_url`, `oauth2_refresh_token` and `paginate()` (Has next and Next URL both `$entity.<path>`) (a local HTTP server stands in for the API and the token endpoint), and the Redshift resource's
parameterized `execute_query` (dagster-aws and psycopg2 are faked, so the SQL and parameters are checked, not a cluster)."""
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import yaml

from snaplogic_to_dagster.convert import convert_files
from test_convert import REG_PY, _ex, _lit, _slp, _snap, needs_dagster


def _with_account(snap: dict, label: str, ref_class: str) -> dict:
    snap["property_map"]["account"] = {"account_ref": {"value": {"label": {"value": label}, "ref_class_id": {"value": ref_class}, "ref_id": {"value": None}}}}
    return snap


def _convert(tmp_path, snaps, links, name="adopt"):
    f = tmp_path / f"{name}.slp"
    f.write_text(json.dumps(_slp(snaps, links)), encoding="utf-8")
    out = tmp_path / "p"
    convert_files([f], out)
    return out


def test_http_account_has_no_base_url_and_oauth2_uses_the_refresh_token_grant(tmp_path):
    snaps = {"a": _with_account(_snap("a", "apisuite-httpclient", "Call", {"httpMethod": _lit("GET"), "uri": _lit("https://x.invalid/items")}), "Api", "com-snaplogic-snaps-apisuite-httpoauth2account"),
             "b": _with_account(_snap("b", "apisuite-httpclient", "Call2", {"httpMethod": _lit("GET"), "uri": _lit("https://x.invalid/items")}), "Basic", "com-snaplogic-snaps-apisuite-basicauthaccount")}
    out = _convert(tmp_path, snaps, [])
    docs = {yaml.safe_load(p.read_text(encoding="utf-8"))["attributes"]["resource_key"]: yaml.safe_load(p.read_text(encoding="utf-8"))["attributes"] for p in (out / "src").rglob("resources/*/defs.yaml")}
    oa, bs = docs["sl_http_api"], docs["sl_http_basic"]
    assert "base_url" not in oa and "base_url" not in bs
    assert oa["auth_type"] == "oauth2_refresh_token" and oa["oauth2_refresh_token_env_var"] == "SL_HTTP_API_REFRESH_TOKEN" and "auth_header_env_var" not in oa
    assert bs["auth_type"] == "basic"
    env = (out / ".env.example").read_text(encoding="utf-8")
    assert "SL_HTTP_API_REFRESH_TOKEN=" in env and "BASE_URL" not in env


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
        form = self.rfile.read(int(self.headers["content-length"])).decode()
        _Api.seen.append(("token", form))
        self._send({"access_token": "AT1", "token_type": "Bearer"} if "grant_type=refresh_token" in form and "refresh_token=RT1" in form else {"error": "bad"}, 200 if "refresh_token=RT1" in form else 400)

    def do_GET(self):
        _Api.seen.append((self.path, self.headers.get("Authorization")))
        if self.headers.get("Authorization") != "Bearer AT1":
            return self._send({"error": "auth"}, 401)
        base = f"http://127.0.0.1:{self.server.server_port}"
        pages = {"/items": {"data": [1, 2], "paging": {"next": base + "/items2", "more": True}}, "/items2": {"data": [3], "paging": {"next": None, "more": False}}}
        self._send(pages[self.path.split("?")[0]])


@needs_dagster
def test_oauth2_refresh_token_and_paginate_run_end_to_end(tmp_path):
    srv = HTTPServer(("127.0.0.1", 0), _Api)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        snaps = {"a": _with_account(_snap("a", "apisuite-httpclient", "Call", {"httpMethod": _lit("GET"), "uri": _lit(base + "/items"),
                                                                                "pagination": {"value": {"nextUrl": {"value": "$entity.paging.next", "expression": True},
                                                                                                         "hasNext": {"value": "$entity.paging.more", "expression": True}}},
                                                                                "clientProperties": {"value": {"outputProps": {"value": {"errorRespToErrorview": {"value": True}}}}}}), "Api", "com-snaplogic-snaps-apisuite-httpoauth2account"),
                 "d": _snap("d", "transform-jsonformatter", "Fmt", {"formatSingleDocument": _lit(False), "jsonLines": _lit(False), "prettyPrint": _lit(False), "contentPath": _lit("$")}, ins=("input0",)),
                 "e": _snap("e", "binary-write", "Write", {"filename": _lit("pages.json"), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)}, ins=("input0",), outs=())}
        out = _convert(tmp_path, snaps, [("a", "output0", "d", "input0"), ("d", "output0", "e", "input0")])
        src = (out / "src/snaplogic_project/defs/adopt/adopt.py").read_text(encoding="utf-8")
        assert ".paginate(" in src and "next_url_field='paging.next'" in src and "has_next_field='paging.more'" in src
        root = tmp_path / "files"
        script = ("import dagster as dg\n"
                  "from snaplogic_project import snaplogic_rt as sl\n"
                  "from snaplogic_project.defs.adopt import adopt as m\n"
                  "from snaplogic_project.definitions import defs\n"
                  "d = defs()\n"
                  "r = dg.materialize([m.adopt_asset], resources={**d.resources, 'sl_params_adopt': sl.ParamsResource(values_json=m.PARAM_DEFAULTS)})\n"
                  "assert r.success\n")
        env = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(root), "DAGSTER_HOME": str(tmp_path / "home"), "SL_HTTP_API_TOKEN_URL": base + "/token",
               "SL_HTTP_API_CLIENT_ID": "cid", "SL_HTTP_API_CLIENT_SECRET": "sec", "SL_HTTP_API_REFRESH_TOKEN": "RT1"}
        (tmp_path / "home").mkdir()
        p = subprocess.run([str(REG_PY), "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path, encoding="utf-8")
        assert p.returncode == 0, p.stderr[-3000:]
    finally:
        srv.shutdown()
    pages = json.loads((root / "pages.json").read_text(encoding="utf-8"))
    assert [x["entity"]["data"] for x in pages] == [[1, 2], [3]] and {x["statusCode"] for x in pages} == {200}
    assert [s for s in _Api.seen if s[0] == "token"] and all(a == "Bearer AT1" for path, a in _Api.seen if path.startswith("/items"))


@needs_dagster
def test_redshift_insert_binds_parameters_through_the_resource_and_builds_without_dagster_aws(tmp_path):
    snaps = {"g": _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit('[{"id":1,"name":"it\'s"},{"id":2,"name":null}]'), "arrayElementsAsDocuments": _lit(True)}),
             "r": _with_account(_snap("r", "redshift-insert", "Ins", {"schemaName": _lit("public"), "tableName": _lit("people")}, ins=("inputRows",), outs=()), "RS", "com-snaplogic-snaps-redshift-redshiftdatabaseaccount")}
    out = _convert(tmp_path, snaps, [("g", "output0", "r", "inputRows")])
    src = (out / "src/snaplogic_project/defs/adopt/adopt.py").read_text(encoding="utf-8")
    assert "execute_query(q[0], q[1])" in src and "get_client().execute_query" not in src
    calls = tmp_path / "calls.json"
    script = f'''
import json, sys, types, contextlib
rec = []
class Cur:
    def execute(self, q, p): rec.append([q, list(p)])
class Client:
    @contextlib.contextmanager
    def _get_conn(self): yield object()
    @contextlib.contextmanager
    def _get_cursor(self, conn): yield Cur()
class RCR:
    def __init__(self, **kw): rec.append(["init", kw["host"]])
    def get_client(self): return Client()
for n in ("dagster_aws", "dagster_aws.redshift"):
    sys.modules[n] = types.ModuleType(n)
sys.modules["dagster_aws.redshift"].RedshiftClientResource = RCR
import dagster as dg
from snaplogic_project import snaplogic_rt as sl
from snaplogic_project.defs.adopt import adopt as m
from snaplogic_project.definitions import defs
d = defs()
r = dg.materialize([m.adopt_asset], resources={{**d.resources, 'sl_params_adopt': sl.ParamsResource(values_json=m.PARAM_DEFAULTS)}})
assert r.success
open({str(calls)!r}, "w").write(json.dumps(rec))
'''
    env = {**os.environ, "PYTHONPATH": str(out / "src"), "DAGSTER_HOME": str(tmp_path / "home"), "SL_REDSHIFT_RS_PASSWORD": "pw", "SL_REDSHIFT_RS_HOST": "h.example", "SL_REDSHIFT_RS_DATABASE": "db",
           "SL_REDSHIFT_RS_USER": "u"}
    (tmp_path / "home").mkdir()
    p = subprocess.run([str(REG_PY), "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    init, (sql, params) = json.loads(calls.read_text(encoding="utf-8"))
    assert init == ["init", "h.example"]
    assert sql == 'INSERT INTO "public"."people" ("id", "name") VALUES\n(%s, %s),\n(%s, %s)' and params == [1, "it's", 2, None]          # values bound, not inlined


def test_insert_params_json_encodes_nested_values_and_skips_no_rows():
    from snaplogic_to_dagster import runtime as sl
    assert sl.insert_params(None, "t", []) is None
    sql, params = sl.insert_params(None, "t", [{"a": {"k": 1}, "b": [1]}, {"a": 2}])
    assert sql == 'INSERT INTO "t" ("a", "b") VALUES\n(%s, %s),\n(%s, %s)' and params == ('{"k": 1}', "[1]", 2, None)
