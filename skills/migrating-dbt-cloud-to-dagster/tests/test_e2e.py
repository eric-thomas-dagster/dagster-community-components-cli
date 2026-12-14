"""Convert the fixtures, run the validate gates (dg check defs, selection drift) and materialize jaffle_shop on DuckDB
through the converted jobs (gate 4). The generated package is put on PYTHONPATH for the dg subprocesses."""
import os
import shutil

import pytest
import yaml

from dbt_cloud_to_dagster import convert, loader, report, validate
from conftest import EXPORT, JAFFLE

pytestmark = pytest.mark.e2e

PKG = "dbt_cloud_migrated"


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    if not shutil.which("dg") and not os.path.exists(validate._dg()):
        pytest.skip("dg is not installed")
    out = tmp_path_factory.mktemp("migrated")
    pl = convert.plan(loader.load(EXPORT), dbt_projects={101: str(JAFFLE)}, local_duckdb=True, parse_target="local_duckdb",
                      work_dir=tmp_path_factory.mktemp("work"))
    convert.write_project(pl, out, PKG)
    report.write_reports(pl, out, PKG)
    return out


@pytest.fixture()
def env(project, monkeypatch):
    db = project / "e2e.duckdb"
    monkeypatch.setenv("PYTHONPATH", str(project / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""))
    monkeypatch.setenv("DBT_TARGET", "local_duckdb")
    monkeypatch.setenv("DBT_DUCKDB_PATH", str(db))
    monkeypatch.setenv("DBT_FRESHNESS_SQLALCHEMY_URL_JAFFLE_ANALYTICS", f"duckdb:///{db.as_posix()}")
    home = project / "dagster_home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("DAGSTER_HOME", str(home))
    return project


def test_gates_1_to_3(env):
    assert validate.gate_files(env) == []
    ok, tail = validate.gate_defs(env)
    assert ok, tail
    report_ = __import__("json").loads((env / "migration_report.json").read_text(encoding="utf-8"))
    assert validate.gate_drift(env, report_) == []


def test_drift_is_detected(env):
    import json
    rep = json.loads((env / "migration_report.json").read_text(encoding="utf-8"))
    finance = next(j for j in rep["jobs"] if j["id"] == 2003)
    finance["assets"] = []                                   # as if the project gained a tag:finance model since conversion
    problems = validate.gate_drift(env, rep)
    assert len(problems) == 1 and "job 2003" in problems[0]


def test_execute_refuses_a_warehouse_target(env, monkeypatch):
    import json
    monkeypatch.setenv("DBT_TARGET", "prod")
    with pytest.raises(PermissionError, match="refusing"):
        validate.gate_execute(env, json.loads((env / "migration_report.json").read_text(encoding="utf-8")))


def test_gate_4_runs_every_converted_job_on_duckdb(env):
    import json
    rep = json.loads((env / "migration_report.json").read_text(encoding="utf-8"))
    # production already has every model: build them all once first (the nightly job also runs the orders -> customers
    # relationships test, CHECKS_ADDED, and customers is built only by the weekly job)
    import json as _json
    import subprocess
    every = sorted({a for j in rep["jobs"] if j["status"] == "convert" for a in j["assets"]})   # "*" is glob-expanded by dg.exe on Windows
    r = subprocess.run([validate._dg(), "launch", "--assets", ",".join(every), "--config-json", _json.dumps({"execution": {"config": {"in_process": {}}}})],
                       cwd=str(env), env=validate._env(), capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    results = validate.gate_execute(env, rep)            # in job id order
    failed = [r for r in results if not r["ok"]]
    assert not failed, failed[0]["tail"]
    assert {r["id"] for r in results} == {2001, 2002, 2003, 2004, 2007}
    import duckdb
    con = duckdb.connect(str(env / "e2e.duckdb"), read_only=True)
    assert con.execute("select count(*) from main.customers").fetchone()[0] == 100
    assert con.execute("select count(*) from main.orders").fetchone()[0] == 99
    con.close()


def test_job_yaml_targets_registry_components(project):
    d = list(yaml.safe_load_all((project / "src" / PKG / "defs" / "jaffle_analytics" / "jobs" / "grants_after_staging_refresh_2007" / "defs.yaml").read_text(encoding="utf-8")))
    assert [x["type"].split(".")[-1] for x in d] == ["AssetJobComponent", "DbtCommandAssetComponent"]
