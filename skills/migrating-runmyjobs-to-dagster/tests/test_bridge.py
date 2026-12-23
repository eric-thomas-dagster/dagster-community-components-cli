"""`convert --bridge`: definitions the converter cannot translate are submitted to RunMyJobs over its Inbound REST API (runmyjobs_integration,
api_style inbound_rest, 0.10.232) instead of stubbed. The run below goes through real HTTP to a local server that answers like the Inbound REST
extension (submit, then status); no real RunMyJobs tenant was used."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import yaml
from test_registry_0_10_227 import _docs, _run_in_project

from runmyjobs_to_dagster.convert import REVIEW, convert
from runmyjobs_to_dagster.model import Call, Chain, Model, ProcessDef, Step
from runmyjobs_to_dagster.convert import write_project

SCRIPT = 'jcsOut.println("hello"); jcsSession.getJobDefinitionByName("Other");'
ADMIN = 'JobDefinition jd = jcsSession.getJobDefinitionByName("X"); jd.setDefaultValue("1"); jcsSession.persist();'


def _model() -> Model:
    m = Model()
    m.processes["Before"] = ProcessDef(name="Before", type="os", command="echo before")
    m.processes["Calc"] = ProcessDef(name="Calc", type="redwoodscript", command=SCRIPT, queue="System")
    m.processes["Admin"] = ProcessDef(name="Admin", type="redwoodscript", command=ADMIN)
    m.chains["CH"] = Chain(name="CH", steps=[
        Step(name="a", calls=[Call(name="before", process="Before")]),
        Step(name="b", calls=[Call(name="calc", process="Calc", params={"Region": "EU", "RunDate": "=Time.now()"})]),
        Step(name="c", calls=[Call(name="admin", process="Admin")])])
    return m


def _bridge(result) -> dict:
    (doc,) = _docs(result, "RunMyJobsIntegrationComponent")
    return doc["attributes"]


def test_without_the_flag_nothing_changes():
    r = convert(_model(), output="components", chains="assets")
    assert not _docs(r, "RunMyJobsIntegrationComponent")
    assert {i.source: i.status for i in r.items}["CH/calc (Calc)"] == REVIEW
    assert any("RedwoodScript is not auto-translated" in n for i in r.items for n in i.notes)


def test_the_flag_bridges_the_script_and_keeps_the_admin_script_a_stub():
    r = convert(_model(), output="components", chains="assets", bridge=True)
    a = _bridge(r)
    assert a["api_style"] == "inbound_rest" and a["verify_ssl"] is True and a["demo_mode"] is False and a["partition_type"] is None
    assert a["api_key_env"] == "RMJ_BRIDGE_API_KEY" and "RMJ_BRIDGE_ENDPOINT" in a["endpoint"]
    (job,) = a["jobs"]
    assert job["job_definition"] == "Calc" and job["parameters"] == {"Region": "EU"} and job["queue"] == "System"
    assert job["deps"] == ["ch__before"]
    notes = {i.source: " ".join(i.notes) for i in r.items}
    assert "RunDate" in notes["CH/calc (Calc)"] and "bridged" in notes["CH/calc (Calc)"]
    assert any(i.source == "RunMyJobs bridge" for i in r.items)
    admin = next(i for i in r.items if i.source.startswith("CH/admin"))
    assert admin.caveat == "stub"                  # a script that edits RunMyJobs is not submitted from Dagster


class _Rmj(BaseHTTPRequestHandler):
    seen: list = []

    def _reply(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        self.seen.append(("POST", self.path, self.headers.get("X-API-KEY"), body))
        self._reply({"id": "4711"})

    def do_GET(self):  # noqa: N802
        self.seen.append(("GET", self.path, self.headers.get("X-API-KEY"), None))
        self._reply({"status": "Completed"})

    def log_message(self, *a):
        pass


def test_the_bridged_asset_submits_over_http_and_completes(tmp_path):
    proj = tmp_path / "p"
    write_project(convert(_model(), output="components", chains="assets", bridge=True), proj, "demo")
    srv = HTTPServer(("127.0.0.1", 0), _Rmj)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Rmj.seen = []
    try:
        out = _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False, asset_selection=[dg.AssetKey('ch__before'), dg.AssetKey('ch__calc')])\n"
                                    "print('OUT', r.success, sorted('/'.join(e.asset_key.path) for e in r.get_asset_materialization_events()))\n",
                              {"RMJ_BRIDGE_ENDPOINT": f"http://127.0.0.1:{srv.server_port}", "RMJ_BRIDGE_API_KEY": "test-key"})
    finally:
        srv.shutdown()
    assert out[0] == "True ['ch__before', 'ch__calc']", out
    assert _Rmj.seen[0] == ("POST", "/rest/v1/Job/Calc/submit", "test-key", {"params": {"Region": "EU"}, "queue": "System"})
    assert _Rmj.seen[1][:3] == ("GET", "/rest/v1/Job/4711", "test-key")


def test_a_dry_run_sends_nothing(tmp_path):
    proj = tmp_path / "p"
    write_project(convert(_model(), output="components", chains="assets", bridge=True), proj, "demo")
    out = _run_in_project(proj, "r = job.execute_in_process(raise_on_error=False, asset_selection=[dg.AssetKey('ch__calc')])\nprint('OUT', r.success)\n",
                          {"RMJ_DRY_RUN": "1", "RMJ_BRIDGE_ENDPOINT": "http://127.0.0.1:9"})
    assert out == ["True"]
    assert yaml.safe_load((proj / "src/demo/defs/rmj_bridge/defs.yaml").read_text(encoding="utf-8"))["attributes"]["dry_run"] == "{{ env.RMJ_DRY_RUN == '1' }}"
