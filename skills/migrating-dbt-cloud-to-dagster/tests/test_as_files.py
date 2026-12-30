"""Jobs kept as code: a Terraform folder, dbt-jobs-as-code YAML, and two dbt projects that refer to each other's models."""
import json
import os
import shutil

import pytest
import yaml

from dbt_cloud_to_dagster import convert, hcl, loader, report, validate
from conftest import JAFFLE, codes

FILES = JAFFLE.parent / "as_files"
MESH = FILES / "mesh"
PKG = "dbt_cloud_migrated"


@pytest.fixture(scope="module")
def tf():
    return loader.load(FILES / "terraform")


def _by_address(items):
    return {x["address"]: x for x in items}


def test_terraform_modules_and_references(tf):
    projects, jobs = _by_address(tf["projects"].values()), _by_address(tf["jobs"].values())
    assert {p["name"] for p in projects.values()} == {"platform", "sales"}
    build = jobs["module.sales.dbtcloud_job.build"]
    assert build["project_id"] == projects["module.sales.dbtcloud_project.this"]["id"]
    assert tf["environments"][build["environment_id"]]["deployment_type"] == "production"
    assert build["schedule"]["cron"] == "0 6 * * 1,2,3,4,5" and build["schedule"]["minute_unknown"]        # var.hour + 1
    cond = build["job_completion_trigger_condition"]["condition"]
    assert cond["job_id"] == jobs["module.platform.dbtcloud_job.build"]["id"]                              # through a module output


def test_unknown_values_become_questions_and_secrets_are_not_read(tf, tmp_path):
    folder = tmp_path / "tf"
    shutil.copytree(FILES / "terraform", folder)
    (folder / "terraform.tfvars").write_text('dbt_token = "s3cret-value"\n', encoding="utf-8")
    exp = loader.load(folder)
    assert "s3cret-value" not in json.dumps(exp, default=str)
    assert any("var.notify" in q for q in exp["questions"])
    (tmp_path / "x.tfvars").write_text("hour = 9\n", encoding="utf-8")
    exp = loader.load(folder, var_files=[str(tmp_path / "x.tfvars")])
    assert _by_address(exp["jobs"].values())["module.platform.dbtcloud_job.build"]["schedule"]["cron"].startswith("0 9 ")


def test_a_project_defined_elsewhere_keeps_its_name(tmp_path):
    (tmp_path / "jobs.tf").write_text("""
resource "dbtcloud_job" "daily" {
  project_id     = dbtcloud_project.shop.id
  environment_id = dbtcloud_environment.prod.environment_id
  name           = "Daily"
  execute_steps  = ["dbt build"]
  triggers       = { schedule = true }
  schedule_cron  = var.cron
}
""", encoding="utf-8")
    exp = loader.load(tmp_path)
    assert [p["name"] for p in exp["projects"].values()] == ["shop"]
    pl = convert.plan(exp, dbt_projects={next(iter(exp["projects"])): str(JAFFLE)}, local_duckdb=True, parse_target="local_duckdb", work_dir=tmp_path / "w")
    (job,) = pl["jobs"]
    assert job["status"] == "convert" and not job["schedule"]
    assert "NOT_IN_FILES" in codes(job) and any("not given" in d["text"] for d in job["differences"])
    assert any("dbtcloud_project.shop" in q for q in pl["questions"])


def test_bad_terraform_is_an_export_error(tmp_path):
    (tmp_path / "x.tf").write_text('resource "dbtcloud_job" "a" {\n  name = \n', encoding="utf-8")
    with pytest.raises(loader.ExportError):
        loader.load(tmp_path)
    assert issubclass(hcl.HclError, Exception)


def test_jobs_as_code_yaml(tmp_path):
    exp = loader.load(FILES / "jobs" / "jobs.yml", vars_yml=[str(FILES / "jobs" / "vars.yml")])
    pl = convert.plan(exp, dbt_projects={101: str(JAFFLE)}, local_duckdb=True, parse_target="local_duckdb", work_dir=tmp_path / "w")
    jobs = {j["name"]: j for j in pl["jobs"]}
    nightly = jobs["Nightly build"]
    assert nightly["status"] == "convert" and nightly["schedule"]["cron"] == "30 2 * * *"
    assert nightly["dbt_selection"]["exclude"] == "tag:weekly"
    assert nightly["tags"]["dbt_cloud/job_id"] == "nightly"
    assert jobs["No project"]["status"] == "defer" and any("project_id" in q for q in pl["questions"])


# ------------------------------------------------------------------------------------------------- linked projects

def _mesh_plan(tf, tmp_path, **kw):
    pytest.importorskip("dbt_loom")
    ids = {p["name"]: i for i, p in tf["projects"].items()}
    dirs = {}
    for n in ("platform", "sales"):
        dirs[ids[n]] = str(shutil.copytree(MESH / n, tmp_path / n))
    return ids, convert.plan(tf, dbt_projects=dirs, local_duckdb=True, parse_target="local_duckdb", work_dir=tmp_path / "work", **kw)


def test_linked_projects(tf, tmp_path):
    _, pl = _mesh_plan(tf, tmp_path)
    p = {x["name"]: x for x in pl["projects"]}
    assert pl["key_rule"] and p["sales"]["upstream"] == ["platform"] and "MESH" in codes(p["sales"])
    jobs = {j["address"]: j for j in pl["jobs"]}
    sales, platform = jobs["module.sales.dbtcloud_job.build"], jobs["module.platform.dbtcloud_job.build"]
    assert set(sales["assets"]) == {"sales/calendar", "sales/store_sales"}                # not the platform's models
    assert set(platform["assets"]) == {"platform/calendar", "platform/stores"}
    assert (sales["dagster_job"], platform["dagster_job"]) == ("dbt_cloud_sales_daily_build", "dbt_cloud_platform_daily_build")
    assert {"DOUBLE_TRIGGER", "SCHEDULE_MINUTE"} <= codes(sales)
    assert jobs["module.sales.dbtcloud_job.ci"]["reason"].startswith("dbt Cloud CI job")   # not "a non-primary environment"
    assert "dbt-loom>=0.9,<1" in pl["requirements"]
    assert not any(r.startswith("dbt-core>=") for r in pl["requirements"])


def test_a_missing_upstream_project_is_deferred(tf, tmp_path):
    ids = {p["name"]: i for i, p in tf["projects"].items()}
    pl = convert.plan(tf, dbt_projects={ids["sales"]: str(MESH / "sales")}, local_duckdb=True, parse_target="local_duckdb", work_dir=tmp_path / "work")
    p = {x["name"]: x for x in pl["projects"]}["sales"]
    assert p["status"] == "defer" and "MESH_UNRESOLVED" in codes(p) and "platform" in p["reason"]
    assert {j["status"] for j in pl["jobs"] if j["project_id"] == ids["sales"]} == {"defer"}


def test_upstream_given_as_a_manifest(tf, tmp_path):
    ids, pl = _mesh_plan(tf, tmp_path)
    manifest = {x["name"]: x for x in pl["projects"]}["platform"]["manifest"]
    pl = convert.plan(tf, dbt_projects={ids["sales"]: str(tmp_path / "sales")}, upstream_manifests={"platform": manifest}, local_duckdb=True,
                      parse_target="local_duckdb", work_dir=tmp_path / "work2")
    convert.write_project(pl, tmp_path / "out", PKG)
    d = yaml.safe_load((tmp_path / "out" / "src" / PKG / "defs" / "sales" / "dbt" / "defs.yaml").read_text(encoding="utf-8"))
    (up,) = d["attributes"]["upstream_projects"]
    assert up["name"] == "platform" and up["manifest_path"].endswith("dbt_manifests/platform.json")
    assert (tmp_path / "out" / "src" / PKG / "dbt_manifests" / "platform.json").is_file()


@pytest.mark.e2e
def test_linked_projects_run_on_duckdb(tf, tmp_path, monkeypatch):
    if not os.path.exists(validate._dg()) and not shutil.which("dg"):
        pytest.skip("dg is not installed")
    _, pl = _mesh_plan(tf, tmp_path)
    out = tmp_path / "out"
    convert.write_project(pl, out, PKG)
    report.write_reports(pl, out, PKG)
    (out / "home").mkdir()
    monkeypatch.setenv("PYTHONPATH", str(out / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""))
    monkeypatch.setenv("DBT_TARGET", "local_duckdb")
    monkeypatch.setenv("DBT_DUCKDB_PATH", str(out / "mesh.duckdb"))
    monkeypatch.setenv("DAGSTER_HOME", str(out / "home"))
    ok, tail = validate.gate_defs(out)
    assert ok, tail
    rep = json.loads((out / "migration_report.json").read_text(encoding="utf-8"))
    assert validate.gate_drift(out, rep) == []
    results = validate.gate_execute(out, rep)
    assert results and all(r["ok"] for r in results), [r["tail"] for r in results if not r["ok"]][:1]
    import duckdb
    con = duckdb.connect(str(out / "mesh.duckdb"), read_only=True)
    assert con.execute("select city, amount from sales.store_sales").fetchall() == [("Lisbon", 10)]
    con.close()


def test_state_aware_wording(tf, tmp_path):
    exp = json.loads(json.dumps({"projects": [{"id": 1, "name": "shop"}], "environments": [{"id": 2, "project_id": 1, "name": "Prod", "type": "deployment", "deployment_type": "production"}],
                                 "jobs": [{"id": i, "project_id": 1, "environment_id": 2, "name": f"j{i}", "state": 1, "execute_steps": ["dbt build"],
                                           "triggers": {"schedule": False}, "cost_optimization_features": f, "force_node_selection": n}
                                          for i, f, n in ((3, ["state_aware_orchestration"], False), (4, ["state_aware_orchestration"], True), (5, ["inherit_environment"], None), (6, [], None))]}))
    f = tmp_path / "e.json"
    f.write_text(json.dumps(exp), encoding="utf-8")
    pl = convert.plan(loader.load(f), dbt_projects={1: str(JAFFLE)}, local_duckdb=True, parse_target="local_duckdb", work_dir=tmp_path / "w")
    got = {j["id"]: next((d["text"] for d in j["differences"] if d["code"] == "STATE_AWARE"), "") for j in pl["jobs"]}
    assert got[3].startswith("dbt Cloud skipped") and not got[4] and got[5].startswith("if the environment") and not got[6]
