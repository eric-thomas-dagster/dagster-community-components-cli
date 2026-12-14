"""fetch against a local fake Admin API (GET only, token from the environment, never written)."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from dbt_cloud_to_dagster import api, loader
from conftest import EXPORT

TOKEN = "fake-test-token-not-real"


def _body(name):
    return json.loads((EXPORT / name).read_text(encoding="utf-8"))


ROUTES = {
    "/api/v2/accounts/1/": _body("account.json"),
    "/api/v2/accounts/1/projects/": _body("projects.json"),
    "/api/v2/accounts/1/environments/": _body("environments.json"),
    "/api/v2/accounts/1/jobs/": _body("jobs.json"),
    "/api/v3/accounts/1/connections/": _body("connections.json"),
    "/api/v3/accounts/1/projects/101/environment-variables/environment/": _body("environment_variables/101.json"),
}


class Handler(BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):          # noqa: N802
        Handler.seen.append((self.command, self.path, self.headers.get("Authorization")))
        path = self.path.split("?")[0]
        if self.headers.get("Authorization") != f"Token {TOKEN}":
            self.send_response(401); self.end_headers(); return
        body = ROUTES.get(path)
        if path.endswith("/environment-variables/job/") and "job_definition_id=2002" in self.path:
            body = _body("job_environment_variables/2002.json")
        if body is None:
            self.send_response(404); self.end_headers(); return
        if "offset=" in self.path and "offset=0" not in self.path:
            body = {"status": {"code": 200}, "data": []}
        data = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture()
def server():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_fetch_writes_a_loadable_export(server, tmp_path, monkeypatch):
    monkeypatch.setenv(api.TOKEN_ENV, TOKEN)
    Handler.seen.clear()
    counts = api.fetch(api.Client(1, server), tmp_path / "exp", log=lambda m: None)
    assert counts["jobs"] == 10 and counts["projects"] == 2
    exp = loader.load(tmp_path / "exp")
    assert len(exp["jobs"]) == 10 and exp["job_env_vars"][2002]["DBT_SOURCE_DATABASE"]["values"]["job"] == "RAW_BACKFILL"
    assert {m for m, _, _ in Handler.seen} == {"GET"}
    for f in (tmp_path / "exp").rglob("*.json"):
        assert TOKEN not in f.read_text(encoding="utf-8")


def test_token_is_required(monkeypatch):
    monkeypatch.delenv(api.TOKEN_ENV, raising=False)
    with pytest.raises(api.ApiError, match=api.TOKEN_ENV):
        api.Client(1, "http://127.0.0.1:1")


def test_http_errors_do_not_echo_the_token(server, monkeypatch):
    monkeypatch.setenv(api.TOKEN_ENV, "wrong-token")
    with pytest.raises(api.ApiError) as e:
        api.Client(1, server).projects()
    assert "401" in str(e.value) and "wrong-token" not in str(e.value)
