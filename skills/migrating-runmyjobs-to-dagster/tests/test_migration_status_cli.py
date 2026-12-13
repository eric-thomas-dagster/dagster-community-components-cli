"""The convert command reports its progress: MIGRATION_STATUS lines on stderr and status.json at MIGRATION_STATUS_FILE (migration_status.py is the
Airflow skill's file, copied; its own tests are there)."""
import json
from pathlib import Path

from click.testing import CliRunner

from runmyjobs_to_dagster.cli import main

HERE = Path(__file__).parent


def test_convert_writes_a_done_status_with_unit_counts(tmp_path, monkeypatch):
    status = tmp_path / "status.json"
    monkeypatch.setenv("MIGRATION_STATUS_FILE", str(status))
    monkeypatch.chdir(HERE.parent)
    r = CliRunner().invoke(main, ["convert", "src/runmyjobs_to_dagster/samples/sample_model.yaml", "--out-dir", str(tmp_path / "p")])
    assert r.exit_code == 0, r.output
    d = json.loads(status.read_text(encoding="utf-8"))
    assert d["skill"] == "runmyjobs" and d["state"] == "done" and d["phase"] == "convert"
    assert d["units_total"] and d["units_done"] == d["units_total"] and d["percent"] == 100.0
    assert d["message"].startswith(f"convert: {d['units_done']}/{d['units_total']} complete")
