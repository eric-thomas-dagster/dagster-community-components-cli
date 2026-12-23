import json

from click.testing import CliRunner

from dbt_cloud_to_dagster.cli import main
from conftest import EXPORT, JAFFLE


def test_convert_status_cycle(tmp_path, monkeypatch):
    status = tmp_path / "status.json"
    monkeypatch.setenv("MIGRATION_STATUS_FILE", str(status))
    out = tmp_path / "p"
    r = CliRunner().invoke(main, ["convert", str(EXPORT), "--out-dir", str(out), "--dbt-project", f"101={JAFFLE}", "--local-duckdb",
                                  "--parse-target", "local_duckdb"])
    assert r.exit_code == 0, r.output
    d = json.loads(status.read_text(encoding="utf-8"))
    assert d["skill"] == "dbt-cloud" and d["state"] == "done" and d["units_total"] == 10
    assert (out / "src" / "dbt_cloud_migrated" / "dbt_projects" / "jaffle_analytics" / "dbt_project.yml").is_file()
    mf = out / "migration_manifest.json"
    r = CliRunner().invoke(main, ["status", "summary", str(mf)])
    assert r.exit_code == 1 and "open: job:2001" in r.output
    units = json.loads(mf.read_text(encoding="utf-8"))["units"]
    for u in units:
        if u["status"] == "pending":
            r = CliRunner().invoke(main, ["status", "advance", str(mf), u["id"], "--evidence", "test"])
            assert r.exit_code == 0, r.output
    r = CliRunner().invoke(main, ["status", "summary", str(mf)])
    assert r.exit_code == 0, r.output
    r = CliRunner().invoke(main, ["status", "defer", str(mf), "job:2001", "--reason", "x"])
    assert r.exit_code == 0 and json.loads(mf.read_text(encoding="utf-8"))["units"]


def test_convert_refuses_non_empty_out_dir(tmp_path):
    (tmp_path / "x").write_text("x", encoding="utf-8")
    r = CliRunner().invoke(main, ["convert", str(EXPORT), "--out-dir", str(tmp_path)])
    assert r.exit_code != 0 and "not empty" in r.output


def test_inventory(tmp_path):
    r = CliRunner().invoke(main, ["inventory", str(EXPORT), "--dbt-project", f"101={JAFFLE}"])
    assert r.exit_code == 0, r.output
    assert "job   2005 ci" in r.output and "convert" in r.output
