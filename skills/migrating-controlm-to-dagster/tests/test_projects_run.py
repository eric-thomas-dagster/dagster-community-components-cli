"""The generated projects load with `dg check defs` and materialize, with stand-ins for the external systems:
local files for the file watcher and the transfer, SQLite for the database, a fake Control-M Automation API for the bridge."""

import json
import socket
from pathlib import Path

import pytest

from conftest import RUNNABLE, convert_to, dg_check, run_in_project


def test_dg_check_defs_json_sample(json_project):
    rc, out = dg_check(json_project)
    assert rc == 0, out[-4000:]
    assert "All definitions loaded successfully" in out


def test_dg_check_defs_xml_sample(xml_project):
    rc, out = dg_check(xml_project)
    assert rc == 0, out[-4000:]


def test_dry_run_materializes_the_sample_and_only_the_stub_fails(json_project):
    """CTM_DRY_RUN=1: every component renders its command / SQL / copy without running it; the loud stub still fails."""
    out = run_in_project(json_project, (
        "sel = [k for k in job.asset_layer.executable_asset_keys if not defs.get_assets_def(k).partitions_def]\n"
        "r = job.execute_in_process(asset_selection=sel, raise_on_error=False, tags={'dagster/scheduled_execution_time': '2026-03-02T18:00:00+00:00'})\n"
        "failed = {e.step_key: str(e.event_specific_data.error.to_string()) for e in r.all_events if e.event_type_value == 'STEP_FAILURE'}\n"
        "done = sorted(e.step_key for e in r.all_events if e.event_type_value == 'STEP_SUCCESS')\n"
        "print('FAILED', sorted(failed))\nprint('SQLERR', 'aggregate_daily.sql' in failed.get('fin_eod__aggregatedaily', ''))\n"
        "rest = [k for k in sel if k.to_user_string() not in ('fin_eod__aggregatedaily', 'fin_reporting__publishreport')]\n"
        "r2 = job.execute_in_process(asset_selection=rest, raise_on_error=False)\n"
        "done += [e.step_key for e in r2.all_events if e.event_type_value == 'STEP_SUCCESS']\n"
        "print('REST_OK', r2.success)\n"
        "print('DONE', sorted(set(done)))\n"), env={"CTM_DRY_RUN": "1"})   # no CTM_SPARK_MASTER: spark_submit_asset's dry run no longer needs it (0.10.232)
    # only the stub fails (loudly); since 0.10.232 sql_asset's dry run no longer reads the SQL file, which is still on the Control-M agent
    assert "FAILED ['fin_reporting__publishreport']" in out, out
    assert "SQLERR False" in out, out
    assert "REST_OK True" in out, out          # the steps after them, run on their own, all render
    done = out.split("DONE ", 1)[1]
    for k in ("fin_eod__waitforglextract", "fin_reporting__refreshbo", "fin_eod__aggregatedaily", "fin_eod__reconcilebalances", "fin_eod__sendtopartner", "fin_eod__loadgl", "fin_eod__pollprices", "fin_eod__monthendclose",
              "fin_reporting__buildriskcube", "fin_recovery__restorelastreport", "fin_recovery__notifyfinance",
              "fin_sap__closeperiod", "fin_sap__loadbw", "fin_sap__archivespool"):   # SAP: sap_job_trigger_asset dry runs, no pyrfc needed
        assert k in done, (k, out)


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


FAKE_AAPI = r'''
import json, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
CALLS = []
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, obj):
        b = json.dumps(obj).encode(); self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        CALLS.append((self.path, body))
        if self.path.endswith("/session/login"): return self._send({"token": "t0k"})
        if self.path.endswith("/run/order"): return self._send({"runId": "r-1"})
        return self._send({})
    def do_GET(self):
        CALLS.append((self.path, None))
        return self._send({"statuses": [{"jobId": "r-1", "name": "SapClose", "status": "Ended OK"}]})
srv = HTTPServer(("127.0.0.1", PORT), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
'''


@pytest.fixture()
def runnable(tmp_path):
    work = tmp_path / "work"
    (work / "in").mkdir(parents=True)
    (work / "sql").mkdir()
    (work / "in" / "input.csv").write_text("id,amount\n1,10\n2,20\n", encoding="utf-8")
    (work / "sql" / "load.sql").write_text("CREATE TABLE IF NOT EXISTS loaded (id INTEGER, amount INTEGER);\n"
                                           "INSERT INTO loaded VALUES (1, 10);\nINSERT INTO loaded VALUES (2, 20);\n", encoding="utf-8")
    src = RUNNABLE.read_text(encoding="utf-8").replace("__WORK__", work.as_posix())
    fixture = tmp_path / "local_flow.json"
    fixture.write_text(src, encoding="utf-8")
    proj = convert_to(tmp_path / "proj", fixture)
    return proj, work


def test_real_run_with_local_stand_ins(runnable):
    proj, work = runnable
    rc, out = dg_check(proj)
    assert rc == 0, out[-4000:]
    port = _free_port()
    db = (work / "dwh.sqlite").as_posix()
    out = run_in_project(proj, FAKE_AAPI.replace("PORT", str(port)) + (
        "unpart = [k for k in job.asset_layer.executable_asset_keys if not defs.get_assets_def(k).partitions_def]\n"
        "r = job.execute_in_process(asset_selection=unpart, raise_on_error=False, tags={'dagster/scheduled_execution_time': '2026-03-02T06:00:00+00:00'})\n"
        "print('UNPART', r.success, sorted(e.step_key for e in r.all_events if e.event_type_value == 'STEP_FAILURE'))\n"
        "print('CALLS', json.dumps([c[0].split('?')[0] for c in CALLS]))\n"
        "print('ORDER', json.dumps([c[1] for c in CALLS if c[0].endswith('/run/order')]))\n"),
        env={"CTM_CONN_LOCAL_DB": f"sqlite:///{db}", "CTM_AAPI_ENDPOINT": f"http://127.0.0.1:{port}",
             "CTM_AAPI_USER": "u", "CTM_AAPI_PASSWORD": "p", "CTM_DRY_RUN": ""})
    assert "UNPART True []" in out, out
    assert (work / "out" / "data_20260302.csv").exists()            # %%$ODATE -> the scheduled tick's date
    assert (work / "check.txt").read_text(encoding="utf-8").strip() == "checked 260302"   # %%ODATE (YYMMDD); exit 4 tolerated (Set-To-OK)
    assert (work / "sent" / "fixed.csv").exists()                   # Local -> Local file transfer
    assert (work / "report.txt").read_text(encoding="utf-8").strip() == "report-ok"  # cross-folder condition: dependency order held
    import sqlite3
    assert sqlite3.connect(db).execute("select count(*) from loaded").fetchone()[0] == 2
    order = json.loads(out.split("ORDER ", 1)[1].splitlines()[0])[0]
    assert order["ctm"] == "ctm-test" and order["folder"] == "RUN_REPORT" and order["jobs"] == "SapClose"
    assert order["odate"] == "20260302"            # YYYYMMDD from the run's logical date (the schedule tick), registry >= 0.10.232


def test_file_watcher_times_out_when_the_file_never_comes(runnable):
    proj, work = runnable
    (work / "in" / "input.csv").unlink()
    out = run_in_project(proj, (
        "r = job.execute_in_process(asset_selection=[dg.AssetKey('run_local__waitinput')], raise_on_error=False)\n"
        "print('OK', r.success)\n"), env={"CTM_DRY_RUN": ""})
    assert "OK False" in out


def test_ssh_partitions_and_resource_gate_project_runs_0_10_234(tmp_path):
    """--remote ssh --partitions daily on the 0.10.234 sample: the project loads; the weekday schedule ticks a run of its
    own day's partition; a dry run renders the ssh_asset command for that ODATE without connecting; the gated shell and
    SQL steps really run, holding the resource_gate (SQLite under DAGSTER_HOME)."""
    from test_convert import ADOPT_234
    src = tmp_path / "a234.json"
    src.write_text(json.dumps(ADOPT_234), encoding="utf-8")
    proj = convert_to(tmp_path / "proj", src, extra=("--remote", "ssh", "--partitions", "daily"))
    rc, out = dg_check(proj)
    assert rc == 0, out[-4000:]
    db = (tmp_path / "db.sqlite").as_posix()
    out = run_in_project(proj, (
        "import datetime, json\n"
        "sch = defs.get_schedule_def('f_schedule_1')\n"
        "ctx = dg.build_schedule_context(instance=dg.DagsterInstance.ephemeral(), repository_def=defs.get_repository_def(),\n"
        "    scheduled_execution_time=datetime.datetime(2026, 3, 2, 6, 0, tzinfo=datetime.timezone.utc))\n"
        "print('TICK', [rr.partition_key for rr in sch.evaluate_tick(ctx).run_requests])\n"
        "pjob = defs.get_job_def(sch.job_name)\n"
        "r = pjob.execute_in_process(partition_key='2026-03-02', raise_on_error=False)\n"
        "print('DRY', r.success, sorted(e.step_key for e in r.all_events if e.event_type_value == 'STEP_FAILURE'))\n"
        "mats = [e.event_specific_data.materialization for e in r.all_events if e.event_type_value == 'ASSET_MATERIALIZATION']\n"
        "print('SSHMETA', json.dumps({k: str(v.value) for m in mats if m.asset_key.to_user_string() == 'f__extract' for k, v in m.metadata.items()}))\n"),
        env={"CTM_DRY_RUN": "1", "CTM_CONN_DB": f"sqlite:///{db}"})
    assert "TICK ['2026-03-02']" in out, out            # a Monday tick runs the Monday partition (partition_end_offset 1)
    assert "DRY True []" in out, out
    assert "20260302" in out.split("SSHMETA ", 1)[1], out   # %%$ODATE -> the partition's day, rendered by ssh_asset's dry run
    out = run_in_project(proj, (
        "sch = defs.get_schedule_def('f_schedule_1')\n"
        "pjob = defs.get_job_def(sch.job_name)\n"
        "r = pjob.execute_in_process(partition_key='2026-03-03', asset_selection=[dg.AssetKey('f__report'), dg.AssetKey('f__close')])\n"
        "print('REAL', r.success)\n"), env={"CTM_DRY_RUN": "", "CTM_CONN_DB": f"sqlite:///{db}"})
    assert "REAL True" in out, out
    assert (proj / ".dagster_home" / "resource_gate.db").exists()       # the gate's holds table, SQLite under DAGSTER_HOME
