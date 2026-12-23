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
    # every fixture job keeps its dbt selection since 0.10.235 (row 1b: path: too); a job written with resolved keys (two steps
    # with different --exclude, say) is the one that can drift: treat 2004 as one
    staging = next(j for j in rep["jobs"] if j["id"] == 2004)
    staging.pop("dbt_selection")
    staging["checks"] = staging["checks"][1:]                     # as if the project gained a staging test since conversion
    finance = next(j for j in rep["jobs"] if j["id"] == 2003)    # dbt_selection: evaluated at load, never drifts
    finance["assets"] = []
    problems = validate.gate_drift(env, rep)
    assert len(problems) == 1 and "job 2004" in problems[0]


def test_execute_refuses_a_warehouse_target(env, monkeypatch):
    import json
    monkeypatch.setenv("DBT_TARGET", "prod")
    with pytest.raises(PermissionError, match="refusing"):
        validate.gate_execute(env, json.loads((env / "migration_report.json").read_text(encoding="utf-8")))


def test_gate_4_runs_every_converted_job_on_duckdb(env):
    import json
    rep = json.loads((env / "migration_report.json").read_text(encoding="utf-8"))
    # on an empty database, the nightly job (dbt_selection with --exclude tag:weekly) must leave out the orders -> customers
    # relationships test, as dbt does (indirect exclusion, now applied by the registry): customers does not exist yet
    (first,) = validate.gate_execute(env, rep, jobs=[2001])
    assert first["ok"], first["tail"]
    assert "relationships_orders_customer_id" not in first["tail"]
    # production already has every model: build them all once first (the nightly job also runs the orders -> customers
    # relationships test, CHECKS_ADDED, and customers is built only by the weekly job)
    import json as _json
    import subprocess
    every = sorted({a for j in rep["jobs"] if j["status"] == "convert" for a in j["assets"]})   # "*" is glob-expanded by dg.exe on Windows
    r = subprocess.run([validate._dg(), "launch", "--assets", ",".join(every), "--config-json", _json.dumps({"execution": {"config": {"in_process": {}}}})],
                       cwd=str(env), env=validate._env(), capture_output=True, text=True, encoding="utf-8")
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
    # source freshness ran through dbt (freshness_check evaluation: dbt), for the loaded_at_field and the loaded_at_query source
    import dagster as dg
    inst = dg.DagsterInstance.get()
    for table in ("raw_orders", "raw_payments"):
        key = dg.AssetCheckKey(dg.AssetKey(["jaffle_raw", table]), f"jaffle_raw_{table}_freshness")
        (rec,) = inst.event_log_storage.get_asset_check_execution_history(key, limit=1)
        ev = rec.event.dagster_event.event_specific_data
        # order dates are in 2018: older than warn_after (1000 days), younger than error_after (36500 days)
        assert ev.metadata["dbt_status"].value == "warn" and not ev.passed and ev.severity == dg.AssetCheckSeverity.WARN, ev.metadata
    inst.dispose()


def test_job_yaml_targets_registry_components(project):
    d = list(yaml.safe_load_all((project / "src" / PKG / "defs" / "jaffle_analytics" / "jobs" / "grants_after_staging_refresh_2007" / "defs.yaml").read_text(encoding="utf-8")))
    assert [x["type"].split(".")[-1] for x in d] == ["AssetJobComponent", "DbtCommandAssetComponent"]


EXPOSURE = """
exposures:
  - name: customer_dashboard
    type: dashboard
    owner: {name: Analytics, email: analytics@example.com}
    depends_on: [ref('customers'), ref('orders')]
"""


def test_enriched_fallback_for_a_project_with_an_exposure(tmp_path, monkeypatch):
    """A project with an exposure gets the enriched base; it loads, and the exposure is an asset downstream of its models."""
    import json
    import subprocess
    dbt = tmp_path / "jaffle_with_exposure"
    shutil.copytree(JAFFLE, dbt, ignore=shutil.ignore_patterns("target", "logs", "*.duckdb*"))
    (dbt / "models" / "exposures.yml").write_text("version: 2\n" + EXPOSURE, encoding="utf-8")
    out = tmp_path / "out"
    pl = convert.plan(loader.load(EXPORT), dbt_projects={101: str(dbt)}, local_duckdb=True, parse_target="local_duckdb",
                      projects=[101], work_dir=tmp_path / "work")
    convert.write_project(pl, out, PKG)
    defs = (out / "src" / PKG / "defs" / "jaffle_analytics" / "dbt" / "defs.yaml").read_text(encoding="utf-8")
    assert "DbtCloudEnrichedProjectComponent" in defs and "emit_exposures_as_assets: true" in defs
    db = out / "e2e.duckdb"
    monkeypatch.setenv("PYTHONPATH", str(out / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""))
    monkeypatch.setenv("DBT_TARGET", "local_duckdb")
    monkeypatch.setenv("DBT_DUCKDB_PATH", str(db))
    r = subprocess.run([validate._dg(), "list", "defs", "--json"], cwd=str(out), env=validate._env(), capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    assets = {a["asset_key"]: a for a in json.loads(r.stdout[r.stdout.index("{"):])["assets"]}
    assert set(assets["customer_dashboard"]["dependency_keys"]) == {"customers", "orders"}
