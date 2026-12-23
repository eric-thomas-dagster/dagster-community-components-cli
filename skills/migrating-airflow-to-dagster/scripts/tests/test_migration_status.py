"""migration_status.py: every update is a MIGRATION_STATUS line on stderr and, when a file is set, an atomically rewritten status.json; a long step
re-sends it; leaving the block says done, or failed on an exception; the CLI merges into the current file. Each skill carries an identical copy."""
import io
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parent.parent
sys.path.insert(0, str(SCRIPTS))
import migration_status as MS  # noqa: E402


def _lines(buf):
    return [json.loads(ln.split(" ", 1)[1]) for ln in buf.getvalue().splitlines() if ln.startswith("MIGRATION_STATUS ")]


def test_updates_go_to_stderr_lines_and_the_file_with_counts_and_percent(tmp_path, monkeypatch):
    monkeypatch.delenv("MIGRATION_STATUS", raising=False)
    monkeypatch.setenv("MIGRATION_STATUS_FILE", str(tmp_path / "s" / "status.json"))
    buf = io.StringIO()
    with MS.Status("adf", stream=buf, heartbeat_s=0) as st:
        st.phase("convert", total=10)
        for i in range(5):
            st.advance(current=f"pipeline p{i}", stubbed=1 if i == 2 else 0)
    got = _lines(buf)
    mid = next(d for d in got if d["units_done"] == 5 and d["state"] == "running")
    assert mid["percent"] == 50.0 and mid["phase"] == "convert" and mid["phase_index"] == 2 and mid["current"] == "pipeline p4"
    assert mid["message"] == "convert: 5/10 complete, 1 stubbed" and mid["units_stubbed"] == 1
    assert got[-1]["state"] == "done"
    on_disk = json.loads((tmp_path / "s" / "status.json").read_text(encoding="utf-8"))
    assert on_disk["state"] == "done" and on_disk["units_done"] == 5 and on_disk["units_total"] == 10
    assert not [p for p in (tmp_path / "s").iterdir() if p.name.startswith(".status-")]        # the temp file was renamed into place


def test_an_exception_reports_failed_and_a_clean_exit_reports_done(monkeypatch):
    monkeypatch.delenv("MIGRATION_STATUS_FILE", raising=False)
    buf = io.StringIO()
    with pytest.raises(RuntimeError):
        with MS.Status("streamsets", stream=buf, heartbeat_s=0) as st:
            st.phase("validate")
            raise RuntimeError("gate 2 broke")
    assert _lines(buf)[-1]["state"] == "failed" and "gate 2 broke" in _lines(buf)[-1]["message"]
    buf = io.StringIO()
    with pytest.raises(SystemExit):
        with MS.Status("streamsets", stream=buf, heartbeat_s=0):
            raise SystemExit(1)
    assert _lines(buf)[-1]["state"] == "failed"
    buf = io.StringIO()
    with pytest.raises(SystemExit):
        with MS.Status("streamsets", stream=buf, heartbeat_s=0):
            raise SystemExit(0)
    assert _lines(buf)[-1]["state"] == "done"


def test_a_long_step_is_re_sent_on_the_heartbeat(monkeypatch):
    monkeypatch.delenv("MIGRATION_STATUS_FILE", raising=False)
    buf = io.StringIO()
    with MS.Status("airflow", stream=buf, heartbeat_s=0.05) as st:
        st.phase("run", total=3)
        time.sleep(0.4)
    beats = [d for d in _lines(buf) if d["phase"] == "run" and d["state"] == "running"]
    assert len(beats) >= 4


def test_a_later_command_carries_the_counts_on_and_off_silences_only_the_lines(tmp_path, monkeypatch):
    f = tmp_path / "status.json"
    monkeypatch.setenv("MIGRATION_STATUS_FILE", str(f))
    with MS.Status("runmyjobs", stream=io.StringIO(), heartbeat_s=0) as st:
        st.keep_running().phase("convert", total=4, done=4)
    monkeypatch.setenv("MIGRATION_STATUS", "off")
    buf = io.StringIO()
    with MS.Status("runmyjobs", stream=buf, heartbeat_s=0) as st:
        assert st.data["units_total"] == 4 and st.data["units_done"] == 4
        st.phase("validate")
    assert buf.getvalue() == "" and json.loads(f.read_text(encoding="utf-8"))["phase"] == "validate"


def test_the_cli_sets_and_shows(tmp_path):
    f = tmp_path / "status.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "migration_status.py"), "set", "--skill", "snaplogic", "--path", str(f), "--phase", "convert",
                        "--done", "3", "--total", "6"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and "MIGRATION_STATUS " in r.stderr
    d = json.loads(f.read_text(encoding="utf-8"))
    assert d["percent"] == 50.0 and d["state"] == "running"
    subprocess.run([sys.executable, str(SCRIPTS / "migration_status.py"), "set", "--skill", "snaplogic", "--path", str(f), "--state", "done"], check=True,
                   capture_output=True)
    d = json.loads(f.read_text(encoding="utf-8"))
    assert d["state"] == "done" and d["units_total"] == 6                                       # merged into the earlier update


def test_from_manifest_counts_complete_deferred_and_stubs(monkeypatch):
    monkeypatch.delenv("MIGRATION_STATUS_FILE", raising=False)
    monkeypatch.setenv("MIGRATION_STATUS", "off")
    units = [{"status": "complete"}, {"status": "deferred"}, {"status": "pending", "caveat": "stub"}, {"status": "pending"}]
    st = MS.from_manifest("adf", units)
    assert (st.data["units_done"], st.data["units_total"], st.data["units_deferred"], st.data["units_stubbed"], st.data["percent"]) == (2, 4, 1, 1, 50.0)


def test_every_skill_carries_the_same_copy():
    skills = SCRIPTS.parent.parent
    copies = {"adf": "migrating-adf-to-dagster/src/adf_to_dagster", "streamsets": "migrating-streamsets-to-dagster/src/streamsets_to_dagster",
              "snaplogic": "migrating-snaplogic-to-dagster/src/snaplogic_to_dagster", "runmyjobs": "migrating-runmyjobs-to-dagster/src/runmyjobs_to_dagster",
              "dbt-cloud": "migrating-dbt-cloud-to-dagster/src/dbt_cloud_to_dagster"}
    ref = (SCRIPTS / "migration_status.py").read_bytes().replace(b"\r\n", b"\n")
    for name, rel in copies.items():
        p = skills / rel / "migration_status.py"
        assert p.is_file(), f"{name}: no copy at {p}"
        assert p.read_bytes().replace(b"\r\n", b"\n") == ref, f"{name}: {p} differs from the Airflow skill's copy (copy it again)"


def test_current_is_a_quiet_stand_in_outside_a_status_and_run_main_reports_a_nonzero_return(monkeypatch):
    monkeypatch.delenv("MIGRATION_STATUS_FILE", raising=False)
    MS.current().phase("convert", total=3).advance(current="x")             # no status open: nothing happens, nothing raises
    buf = io.StringIO()
    monkeypatch.setattr(MS.sys, "stderr", buf)

    def main_ok():
        MS.current().phase("run", total=2)
        MS.current().advance(current="a")
        return 0

    assert MS.run_main("airflow", main_ok) == 0
    got = _lines(buf)
    assert any(d["units_done"] == 1 and d["current"] == "a" for d in got) and got[-1]["state"] == "done"
    buf.truncate(0); buf.seek(0)
    assert MS.run_main("airflow", lambda: 3) == 3
    assert _lines(buf)[-1]["state"] == "failed" and "status 3" in _lines(buf)[-1]["message"]
    assert isinstance(MS.current(), MS._Quiet)
