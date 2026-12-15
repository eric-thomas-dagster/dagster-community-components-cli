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
    # the report names it; the job keeps dbt's selection, whose indirect exclusion the registry applies
    assert j["checks_added"] == ["orders:relationships_orders_customer_id__customer_id__ref_customers_"] and "CHECKS_ADDED" in codes(j)
    assert j["dbt_selection"] == {"select": "fqn:*", "exclude": "tag:weekly", "project": "jaffle_shop"}
    assert {"STEPS_MERGED", "RUN_AS_BUILD", "DBT_SELECTION", "SOURCE_FRESHNESS", "DOCS", "SCHEDULE", "TIMEOUT"} <= codes(j)
    assert "SELECTION_RESOLVED" not in codes(j)
    assert j["schedule"] == {"cron": "0 6 * * *", "timezone": "UTC"}
    assert j["tags"]["dagster/max_runtime"] == "3600"
    # the loaded_at_query source is checked too (dbt evaluates it): no FRESHNESS_QUERY any more
    fr = {f["asset_key"]: f for f in j["freshness"]}
    assert set(fr) == {"jaffle_raw/raw_orders", "jaffle_raw/raw_payments"} and fr["jaffle_raw/raw_payments"]["loaded_at_query"]
    assert all(set(f["rules"]) == {"warn_after", "error_after"} for f in fr.values()) and "FRESHNESS_QUERY" not in codes(j)


def test_weekly_flags_and_job_env(jobs):
    j = jobs[2002]
    assert j["assets"] == ["customers"]
    assert j["tags"]["dbt_cloud/cli_args"] == """--full-refresh --vars '{"run_type": "full"}' --threads 4"""
    assert j["tags"]["dbt_cloud/env"] == "DBT_SOURCE_DATABASE=RAW_BACKFILL"
    assert {"FULL_REFRESH", "JOB_ENV", "JOB_SECRET_OVERRIDE"} <= codes(j)
    assert j["class"] == "JUDG"


def test_dbt_selection_per_job(jobs):
    """Row 1: jobs keep their dbt selection (run + test steps merge into one). Row 1b (registry 0.10.235): a path: selection is
    kept too, because the registry evaluates path: / file: against the dbt project directory, not the Dagster process's cwd."""
    assert jobs[2002]["dbt_selection"] == {"select": "tag:weekly+", "project": "jaffle_shop"}
    assert jobs[2003]["dbt_selection"] == {"select": "tag:finance", "project": "jaffle_shop"}
    assert jobs[2007]["dbt_selection"] == {"select": "stg_customers", "project": "jaffle_shop"}
    j = jobs[2004]
    assert j["dbt_selection"] == {"select": "path:models/staging,resource_type:test", "project": "jaffle_shop"}
    assert j["checks"] and not j["assets"]
    assert not any("SELECTION_RESOLVED" in codes(jobs[i]) for i in (2001, 2002, 2003, 2004, 2007))
    text = next(d["text"] for d in j["differences"] if d["code"] == "DBT_SELECTION")
    assert "evaluated against the dbt project directory" in text and "0.10.235" in text


def test_dbt_selection_resolves_like_the_conversion(plan, jobs, tmp_path, monkeypatch):
    """The released registry's asset_job dbt_selection, resolved against the same manifest, gives exactly the assets and checks
    the converter resolved step by step (dbt's indirect exclusion included: U1 is now the registry's). The dbt assets carry their
    DbtProject (as DbtProjectComponent's do) and the process runs outside the dbt project, so the path: job (2004) proves row 1b."""
    from pathlib import Path
    import dagster as dg
    from dagster_dbt import DbtProject, dbt_assets
    from dagster_community_components.schedules.asset_job.component import _dbt_lazy_selection
    from conftest import JAFFLE

    manifest = next(p for p in plan["projects"] if p["id"] == 101)["manifest"]

    @dbt_assets(manifest=Path(manifest), project=DbtProject(project_dir=JAFFLE))
    def jaffle(context):
        yield from ()

    monkeypatch.chdir(tmp_path)
    graph = dg.Definitions(assets=[jaffle]).resolve_asset_graph()
    checked = []
    for j in jobs.values():
        if not j.get("dbt_selection"):
            continue
        sel = _dbt_lazy_selection(j["dbt_selection"], j["dagster_job"])
        assert {k.to_user_string() for k in sel.resolve(graph)} == set(j["assets"]), j["id"]
        assert {f"{c.asset_key.to_user_string()}:{c.name}" for c in sel.resolve_checks(graph)} == set(j["checks"]), j["id"]
        checked.append(j["id"])
    assert 2004 in checked and jobs[2004]["checks"]


def test_steps_that_are_not_one_selection_keep_resolved_keys(export, tmp_path):
    """Two steps with different --exclude cannot be one dbt_selection (one global exclude): the job lists keys, SELECTION_RESOLVED."""
    import copy
    from dbt_cloud_to_dagster import convert
    from conftest import JAFFLE
    ex = copy.deepcopy(export)
    ex["jobs"][2003]["execute_steps"] = ["dbt build --select tag:weekly", "dbt build --select tag:finance --exclude stg_orders+"]
    pl = convert.plan(ex, dbt_projects={101: str(JAFFLE)}, local_duckdb=True, parse_target="local_duckdb", projects=[101], work_dir=tmp_path)
    j = next(j for j in pl["jobs"] if j["id"] == 2003)
    assert not j.get("dbt_selection") and "SELECTION_RESOLVED" in codes(j) and j["assets"]
    (doc,) = [d for d in convert.job_docs(j, next(p for p in pl["projects"] if p["id"] == 101), "pkg") if d["type"].endswith("AssetJobComponent")]
    assert "dbt_selection" not in doc["attributes"] and set(doc["attributes"]["asset_keys"]) == set(j["assets"])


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


def test_registry_0_10_233_and_0_10_234_fields_are_written(plan, tmp_path):
    """dbt_selection (row 1), freshness_check evaluation: dbt (row 4b), dbt_command_asset profile (row 6), if_running: queue (row 5)."""
    import yaml
    from dbt_cloud_to_dagster import convert
    convert.write_project(plan, tmp_path, "migrated", copy_projects=False)
    docs = [d for f in (tmp_path / "src" / "migrated" / "defs").rglob("defs.yaml")
            for d in yaml.safe_load_all(f.read_text(encoding="utf-8"))]
    jobs = {d["attributes"]["job_name"]: d["attributes"] for d in docs if d["type"].endswith("AssetJobComponent")}
    nightly = jobs["dbt_cloud_nightly_build"]
    assert nightly["dbt_selection"] == {"select": "fqn:*", "exclude": "tag:weekly", "project": "jaffle_shop"}
    # only the freshness checks are listed; no resolved dbt keys, no asset_checks: listed (row 9 is only for jobs that list keys)
    assert "asset_keys" not in nightly and "asset_checks" not in nightly
    assert sorted(nightly["asset_check_keys"]) == ["jaffle_raw/raw_orders:jaffle_raw_raw_orders_freshness",
                                                   "jaffle_raw/raw_payments:jaffle_raw_raw_payments_freshness"]
    grants = jobs["dbt_cloud_grants_after_staging_refresh"]
    assert grants["dbt_selection"]["select"] == "stg_customers" and grants["asset_keys"] == ["dbt_cloud_grants_after_staging_refresh_grant_select"]
    fresh = [d["attributes"] for d in docs if d["type"].endswith("FreshnessCheckComponent")]
    assert {a["dbt_source"] for a in fresh} == {"jaffle_raw.raw_orders", "jaffle_raw.raw_payments"}
    for a in fresh:
        assert a["evaluation"] == "dbt" and a["dbt_project_dir"].endswith("/dbt_projects/jaffle_analytics") and a["dbt_profile"]
        assert "resource_key" not in a and not any(k in a for k in ("table_name", "timestamp_column", "max_lag_minutes"))
    assert not any(d["type"].endswith("SQLUrlResourceComponent") for d in docs)
    text = "".join(f.read_text(encoding="utf-8") for f in tmp_path.rglob("*") if f.is_file())
    assert "DBT_FRESHNESS_SQLALCHEMY_URL" not in text and "sqlalchemy" not in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    for d in docs:
        a = d["attributes"]
        if d["type"].endswith("DbtCommandAssetComponent"):
            assert a["profile"] and "--profile" not in (a.get("extra_args") or [])
        if d["type"].endswith("CronScheduleComponent"):
            assert a["if_running"] == "queue"
        if d["type"].endswith("EventAutomationComponent"):
            assert all(t["if_running"] == "queue" for t in a["then"] if t["type"] == "launch_job")
