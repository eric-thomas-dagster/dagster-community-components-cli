"""dagster-community-components 0.10.266: what changed under the converter's runtime calls.

templates #404 made `http_resource` keep one `requests.Session` per instance, closed by `teardown_after_execution`, and re-apply its auth on reuse. The
runtime builds one HTTPResource per Web activity call outside a Dagster resource scope, so it now closes that session itself; the HTTP linked-service
download closes the caller-owned session `get_session()` returns. Both run against a local `http.server`; never a live service.
"""
import http.server
import json
import threading

import pytest


class _Echo(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def _answer(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        _Echo.seen.append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if self.path.startswith("/file"):
            data, ctype = b"a,b\n1,2\n", "text/csv"
        else:
            data, ctype = json.dumps({"ok": True, "path": self.path}).encode(), "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _answer

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    _Echo.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def closed(monkeypatch):
    """Records every requests.Session that is closed."""
    import requests
    out = []
    real = requests.Session.close
    monkeypatch.setattr(requests.Session, "close", lambda self: (out.append(self), real(self))[1])
    return out


def test_http_resource_keeps_one_session_per_instance_in_the_installed_wheel():
    from dagster_community_components.resources.http_resource.component import HTTPResource
    res = HTTPResource()
    assert hasattr(res, "teardown_after_execution") and res._cached_session is None
    s1 = res._session()
    assert res._session() is s1                                                     # reused, not rebuilt per call
    res.teardown_after_execution(None)
    assert res._cached_session is None


def test_a_web_call_closes_its_http_resource_session_after_the_request(server, closed, monkeypatch):
    from adf_to_dagster import runtime as rt
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_WEB_P_W_USERNAME", "u1")
    monkeypatch.setenv("ADF_WEB_P_W_PASSWORD", "p1")
    auth = {"type": "Basic", "user_env": "ADF_WEB_P_W_USERNAME", "password_env": "ADF_WEB_P_W_PASSWORD"}
    ctx = rt.Ctx("P", {}, {}, {}, log=lambda m: None)
    out = rt.adf_web(ctx, "w", server + "/api/1", "POST", {}, {"k": 1}, auth=auth)
    assert out["ok"] is True and out["statusCode"] == 200
    assert _Echo.seen[-1]["auth"].startswith("Basic ") and _Echo.seen[-1]["body"] == b'{"k": 1}'
    assert len(closed) == 1                                                         # the resource's cached session, closed once the call returns
    rt.adf_web(ctx, "w", server + "/api/2", "GET", {}, None, auth=auth)
    assert len(closed) == 2 and closed[0] is not closed[1]                          # each call has its own resource and session


def test_a_failed_web_call_still_closes_its_session(server, closed, monkeypatch):
    from adf_to_dagster import runtime as rt
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    with pytest.raises(rt.AdfExprError):                                            # basic auth with no credentials: fails before any request
        rt.adf_web(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "w", server + "/api", "GET", {}, None,
                   auth={"type": "Basic", "user_env": "ADF_NOPE_U", "password_env": "ADF_NOPE_P"})
    import requests
    calls = []
    monkeypatch.setattr(requests.Session, "request", lambda self, *a, **k: (calls.append(1), (_ for _ in ()).throw(requests.ConnectionError("down")))[1])
    with pytest.raises(rt.AdfFail):
        rt.adf_web(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "w", server + "/api", "GET", {}, None)
    assert calls and len(closed) == 1


def test_an_http_linked_service_download_closes_the_session_it_owns(server, closed, monkeypatch, tmp_path):
    import os
    from adf_to_dagster import runtime as rt
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_HTTP_LS_PASSWORD", "pw")
    d = rt.adf_http_source(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "c", server + "/file/data.csv",
                           auth={"type": "Basic", "user": "u", "password_env": "ADF_HTTP_LS_PASSWORD"})
    assert open(os.path.join(d, "data.csv"), "rb").read() == b"a,b\n1,2\n"
    assert _Echo.seen[-1]["auth"].startswith("Basic ")
    assert len(closed) == 1
