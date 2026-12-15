import json

from conftest import PLANTED, codes


def test_job_dispositions(jobs):
    assert {i: j["status"] for i, j in jobs.items()} == {
        2001: "convert", 2002: "convert", 2003: "convert", 2004: "convert", 2005: "defer", 2006: "defer",
        2007: "convert", 2008: "skip", 2009: "defer", 2010: "defer"}
    assert "Staging" in jobs[2009]["reason"] and "--environment 101=1003" in jobs[2009]["reason"]
    assert "--dbt-project" in jobs[2010]["reason"]


def test_nightly_selection_resolved_by_dbt(jobs):
    j = jobs[2001]
    # dbt seed + dbt build --exclude tag:weekly: everything but customers
    assert set(j["assets"]) == {"raw_customers", "raw_orders", "raw_payments", "stg_customers", "stg_orders", "stg_payments", "orders"}
    assert "customers:unique_customers_customer_id" not in j["checks"]
    assert "orders:unique_orders_order_id" in j["checks"]
    # like dbt, a test with an excluded parent (customers, tag:weekly) is excluded too
    assert "orders:relationships_orders_customer_id__customer_id__ref_customers_" not in j["checks"]
    # ...but an asset_job runs every check of a selected asset, so the report names it
    assert j["checks_added"] == ["orders:relationships_orders_customer_id__customer_id__ref_customers_"] and "CHECKS_ADDED" in codes(j)
    assert {"STEPS_MERGED", "RUN_AS_BUILD", "SELECTION_RESOLVED", "SOURCE_FRESHNESS", "DOCS", "SCHEDULE", "TIMEOUT"} <= codes(j)
    assert j["schedule"] == {"cron": "0 6 * * *", "timezone": "UTC"}
    assert j["tags"]["dagster/max_runtime"] == "3600"
    (f,) = j["freshness"]
    assert f["asset_key"] == "jaffle_raw/raw_orders" and set(f["rules"]) == {"warn_after", "error_after"}


def test_weekly_flags_and_job_env(jobs):
    j = jobs[2002]
    assert j["assets"] == ["customers"]
    assert j["tags"]["dbt_cloud/cli_args"] == """--full-refresh --vars '{"run_type": "full"}' --threads 4"""
    assert j["tags"]["dbt_cloud/env"] == "DBT_SOURCE_DATABASE=RAW_BACKFILL"
    assert {"FULL_REFRESH", "JOB_ENV", "JOB_SECRET_OVERRIDE"} <= codes(j)
    assert j["class"] == "JUDG"


def test_completion_trigger(jobs):
    (t,) = jobs[2003]["triggers"]
    assert t["upstream_job"] == "dbt_cloud_nightly_build" and t["statuses"] == ["SUCCESS", "FAILURE"] and t["mode"] == "sensor"
    assert jobs[2003]["assets"] == ["orders"]


def test_test_only_job_with_path_selector(jobs):
    j = jobs[2004]
    assert j["assets"] == [] and len(j["checks"]) == 8 and all(c.split(":")[0].startswith("stg_") for c in j["checks"])
    assert {"TEST_ONLY", "TARGET_NAME"} <= codes(j)
    assert j["tags"]["dbt_cloud/cli_args"] == "--threads 2"


def test_ci_and_merge_jobs_are_deferred_with_differences(jobs):
    assert {"CI_JOB", "ADVANCED_CI"} <= codes(jobs[2005])
    assert "MERGE_JOB" in codes(jobs[2006])


def test_run_operation(jobs):
    j = jobs[2007]
    (ro,) = j["run_operations"]
    assert ro["macro"] == "grant_select" and ro["after_nodes"] and j["assets"] == ["stg_customers"]


def test_project_and_account_differences(plan):
    p101 = next(p for p in plan["projects"] if p["id"] == 101)
    assert {"SEMANTIC_LAYER", "CLEAR_TEXT_SECRET"} <= {d["code"] for d in p101["differences"]}
    assert {"EXPLORER", "IDE", "NOTIFICATIONS", "RUN_HISTORY"} <= {d["code"] for d in plan["account_differences"]}
    p102 = next(p for p in plan["projects"] if p["id"] == 102)
    assert p102["status"] == "partial" and "DBT_VERSION_UNIFIED" in {d["code"] for d in p102["differences"]}
    assert p101["enrichments"] == {}            # jaffle_shop has no exposures / metrics / semantic models: the official component
    assert "dbt-core~=1.9.0" in plan["requirements"] and not any(r.startswith("dbt-core~=1.8") for r in plan["requirements"])


def test_eager_chaining(export, tmp_path):
    from dbt_cloud_to_dagster import convert
    from conftest import JAFFLE
    pl = convert.plan(export, dbt_projects={101: str(JAFFLE)}, local_duckdb=True, parse_target="local_duckdb", chaining="eager",
                      projects=[101], work_dir=tmp_path)
    j = next(j for j in pl["jobs"] if j["id"] == 2003)
    assert j["triggers"][0]["mode"] == "sensor"           # SUCCESS + ERROR is not success-only: stays a sensor


def test_written_project_has_no_secret_values(plan, tmp_path):
    from dbt_cloud_to_dagster import convert, report
    convert.write_project(plan, tmp_path, "migrated", copy_projects=False)
    report.write_reports(plan, tmp_path, "migrated")
    for f in tmp_path.rglob("*"):
        if f.is_file():
            text = f.read_text(encoding="utf-8")
            for planted in PLANTED:
                assert planted not in text, f
    env = (tmp_path / ".env.example").read_text(encoding="utf-8")
    assert "DBT_PRODUCTION_PASSWORD=\n" in env and "DBT_SOURCE_DATABASE=RAW\n" in env
    assert "DBT_ENV_SECRET_SNOWFLAKE_PASSWORD=    # secret" in env
    md = (tmp_path / "MIGRATION.md").read_text(encoding="utf-8")
    assert "dbt Core does the work; Dagster orchestrates it" in md and "no Dagster equivalent" in md
    assert (tmp_path / "ci" / "dbt-slim-ci.yml").is_file()
    assert (tmp_path / "scripts" / "pending_defs" / "marketing_models" / "defs.yaml").is_file()
    assert not (tmp_path / "src" / "migrated" / "defs" / "marketing_models").exists()
    m = json.loads((tmp_path / "migration_manifest.json").read_text(encoding="utf-8"))
    assert {u["id"] for u in m["units"]} >= {"project:101", "job:2001", "job:2010"}


def test_every_schedule_and_sensor_is_stopped(plan, tmp_path):
    import yaml
    from dbt_cloud_to_dagster import convert
    convert.write_project(plan, tmp_path, "migrated", copy_projects=False)
    n = 0
    for f in (tmp_path / "src" / "migrated" / "defs").rglob("defs.yaml"):
        for doc in yaml.safe_load_all(f.read_text(encoding="utf-8")):
            if doc["type"].endswith(("CronScheduleComponent", "EventAutomationComponent")):
                assert doc["attributes"]["default_status"] == "STOPPED"
                n += 1
    assert n == 4                                         # 3 schedules + 1 trigger sensor


def test_enriched_fallback_only_for_content_the_official_component_cannot_show():
    from dbt_cloud_to_dagster import convert
    assert convert.enrichments({"sources": {"s": {"freshness": {"warn_after": {"count": 1, "period": "hour"}}}}}) == {}
    assert convert.enrichments({"exposures": {"e": {}}, "metrics": {"m": {}}, "semantic_models": {"sm": {}}}) == {
        "include_exposures": True, "emit_exposures_as_assets": True, "include_metrics": True, "include_semantic_models": True}


def test_written_project_uses_the_official_component_by_default(plan, tmp_path):
    from dbt_cloud_to_dagster import convert
    convert.write_project(plan, tmp_path, "pkg")
    d = (tmp_path / "src" / "pkg" / "defs" / "jaffle_analytics" / "dbt" / "defs.yaml").read_text(encoding="utf-8")
    assert "pkg.components.dbt_cloud_project.DbtCloudProjectComponent" in d and "Enriched" not in d
    assert not (tmp_path / "src" / "pkg" / "components" / "dbt_cloud_enriched_project.py").exists()


def test_registry_0_10_233_fields_are_written(plan, tmp_path):
    """asset_checks: listed (row 9), dbt_command_asset profile (row 6), if_running: queue (row 5)."""
    import yaml
    from dbt_cloud_to_dagster import convert
    convert.write_project(plan, tmp_path, "migrated", copy_projects=False)
    docs = [d for f in (tmp_path / "src" / "migrated" / "defs").rglob("defs.yaml")
            for d in yaml.safe_load_all(f.read_text(encoding="utf-8"))]
    jobs = {d["attributes"]["job_name"]: d["attributes"] for d in docs if d["type"].endswith("AssetJobComponent")}
    listed = [a for a in jobs.values() if a.get("asset_checks") == "listed"]
    assert listed and all("orders:relationships_orders_customer_id__customer_id__ref_customers_" not in a.get("asset_check_keys", [])
                          for a in listed)
    for d in docs:
        a = d["attributes"]
        if d["type"].endswith("DbtCommandAssetComponent"):
            assert a["profile"] and "--profile" not in (a.get("extra_args") or [])
        if d["type"].endswith("CronScheduleComponent"):
            assert a["if_running"] == "queue"
        if d["type"].endswith("EventAutomationComponent"):
            assert all(t["if_running"] == "queue" for t in a["then"] if t["type"] == "launch_job")
