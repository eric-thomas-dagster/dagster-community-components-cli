"""Dagster idioms in the generated project: one module per pipeline, launchpad config for runtime parameters, shared SQL connection resources,
lineage assets for fixed sources and destinations, the error-record asset check, stopped schedules, pool, retry policy, kinds, tags and owners."""
import importlib
import sys
import types

import dagster as dg
import pytest
import sqlalchemy as sa

from streamsets_to_dagster import idioms
from streamsets_to_dagster import runtime as rt
from streamsets_to_dagster.convert import _lineage_deps, _lineage_module, _redact_url, convert, write_project
from streamsets_to_dagster.loader import load, parse_pipeline
from fake_s3 import FakeS3
from _gen import pipelines

PKG = "ss_idioms"
DISB = "ss_aws_marketplace_data_disbursed"


@pytest.fixture
def built(tmp_path, fix):
    res = convert(load(fix), PKG)
    out = tmp_path / "p"
    write_project(res, out, PKG)
    sys.path.insert(0, str(out / "src"))
    yield out, res, importlib.import_module(f"{PKG}.definitions").defs()
    sys.path.remove(str(out / "src"))
    for m in [m for m in sys.modules if m.startswith(PKG)]:
        del sys.modules[m]


def test_one_module_per_pipeline_next_to_its_component_folders(built):
    out, res, defs = built
    defs_dir = out / "src" / PKG / "defs"
    assert not (defs_dir / "streamsets.py").exists()
    mods = {m["module"] for m in res.meta["pipelines"].values() if m.get("module")}
    assert mods and all((out / "src" / PKG / m).exists() for m in mods)
    assert "defs/aws_marketplace_data_disbursed/pipeline.py" in mods
    graph = defs.resolve_asset_graph()
    assert {dg.AssetKey(m["asset"]) for m in res.meta["pipelines"].values() if m.get("module")} <= set(graph.get_all_asset_keys())


def test_connections_shared_across_pipelines_are_one_resource(built):
    _, res, defs = built
    assert set(defs.resources) == {"mysql_database", "mysql_shipping", "s3_aws_key"}
    assert type(defs.resources["mysql_database"]).__name__ == "SqlConnection"            # the project's own copy of runtime.py
    assert defs.resources["mysql_database"].url_env_var == "SDC_CONN_MYSQL_DATABASE_URL"
    for name in (DISB, "ss_aws_marketplace_data"):                                       # two pipelines, one JDBC URL and user
        assert "mysql_database" in defs.get_assets_def(name).required_resource_keys
    assert res.meta["resources"] == {"mysql_database": "jdbc:mysql://your.instance.rds.amazonaws.com/database", "mysql_shipping": "jdbc:mysql://localhost:3306/shipping"}
    from streamsets_to_dagster.cutover import env_example
    from streamsets_to_dagster.manifest import build_manifest
    env = env_example(build_manifest(res))
    assert "SDC_CONN_MYSQL_DATABASE_URL=" in env


def test_fixed_sources_are_lineage_assets_shared_by_their_readers(built):
    _, _, defs = built
    s3 = dg.AssetKey(["s3", "aws-marketplace-cas-bucket", "aws-marketplace-cas"])
    assert not defs.resolve_asset_graph().get(s3).is_executable                                    # external: Dagster does not materialize it
    graph = defs.resolve_asset_graph()
    for name in (DISB, "ss_aws_marketplace_data"):
        assert s3 in graph.get(dg.AssetKey(name)).parent_keys
    assert dg.AssetKey(["salesforce", "Account"]) in graph.get(dg.AssetKey("ss_salesforce_accounts_to_databricks_delta_lake")).parent_keys


def test_every_pipeline_asset_has_the_error_record_check_and_a_stopped_schedule(built):
    _, res, defs = built
    names = [m["asset"] for m in res.meta["pipelines"].values() if m.get("module")]
    checks = {k.asset_key.to_user_string() for k in defs.resolve_asset_graph().asset_check_keys if k.name == "no_error_records"}
    assert set(names) <= checks
    scheds = {s.name: s for s in defs.schedules}
    assert scheds and all(s.default_status == dg.DefaultScheduleStatus.STOPPED for s in scheds.values())
    assert scheds["ss_salesforce_accounts_to_databricks_delta_lake_schedule"].cron_schedule == "0 0 * * *"   # bounded pipeline: daily until the owner sets it
    assert DISB + "_schedule" not in scheds and {s.name for s in defs.sensors} == {DISB + "_sensor", "ss_aws_marketplace_data_sensor",
                                                                                              "ss_mysql_cdc_to_delta_lake_binlog_sensor"}   # S3 origins and the binlog monitor
    assert all(s.default_status == dg.DefaultSensorStatus.STOPPED for s in defs.sensors)
    assert "ss_mysql_cdc_to_delta_lake_schedule" not in scheds                              # the monitor sensor starts it: no schedule


def test_kinds_tags_pool_and_retry(built):
    _, _, defs = built
    a = defs.get_assets_def(DISB)
    spec = next(iter(a.specs))
    assert spec.kinds == {"streamsets", "s3", "mysql"}
    assert spec.tags["streamsets/execution_mode"] == "STANDALONE" and spec.tags["streamsets/pipeline_id"].startswith("AWSMarketplaceDataDisbursed")
    assert a.op.pool == "mysql_database"
    assert a.op.retry_policy == dg.RetryPolicy(max_retries=3, delay=30, backoff=dg.Backoff.EXPONENTIAL)   # shouldRetry, retryAttempts -1


def test_launchpad_config_and_the_connection_resource_drive_a_run(tmp_path, fix, monkeypatch):
    est = load(fix)
    est.pipelines = {k: v for k, v in est.pipelines.items() if k == "AWS Marketplace Data - Disbursed"}
    out = tmp_path / "one"
    write_project(convert(est, PKG), out, PKG)
    sys.path.insert(0, str(out / "src"))
    try:
        mod = pipelines(PKG)
        url = f"sqlite:///{tmp_path / 't.db'}"
        with sa.create_engine(url).begin() as c:
            c.execute(sa.text("CREATE TABLE aws_sales (line_item_number TEXT, amount REAL, effective_date TEXT, current INTEGER)"))
        s3 = FakeS3().install(monkeypatch)
        s3.put("other-bucket", "aws-marketplace-cas/sales_2020-01-02.csv", b"Report\nLine Item #,Amount\nA1,12.50\n")
        monkeypatch.setenv("SDC_CONN_MYSQL_DATABASE_URL", url)                             # one variable for both JDBC stages
        r = dg.materialize([getattr(mod, DISB)], resources=mod.resources, instance=dg.DagsterInstance.ephemeral(),
                           run_config={"ops": {DISB: {"config": {"AWS_BUCKET": "other-bucket"}}}})
        assert r.success
        with sa.create_engine(url).connect() as c:
            assert c.execute(sa.text("SELECT line_item_number, amount FROM aws_sales")).fetchall() == [("A1", 12.5)]
        stats = r.asset_materializations_for_node(DISB)[0].metadata["stats"].value
        ev = r.get_asset_check_evaluations()
        assert [(e.check_name, e.passed) for e in ev] == [("no_error_records", not any(stats["error_records"].values()))]
        assert ev[0].metadata["error_records"].value == sum(stats["error_records"].values())
    finally:
        sys.path.remove(str(out / "src"))
        for m in [m for m in sys.modules if m.startswith(PKG)]:
            del sys.modules[m]


def test_error_check_warns_with_counts_per_stage():
    ok = rt.error_check({"error_records": {"A": 0}})
    bad = rt.error_check({"error_records": {"A": 2, "B": 0, "C": 1}})
    assert ok.passed and not bad.passed and bad.severity == dg.AssetCheckSeverity.WARN
    assert bad.metadata["error_records"].value == 3 and bad.metadata["by_stage"].value == {"A": 2, "C": 1}


def test_destinations_report_a_materialization_only_when_written():
    run = types.SimpleNamespace(dry=False, name="P", counts={"records_in": {"Dest_01": 4}})
    out = rt.report_destinations(run, {"Dest_01": ("postgres", "people"), "Dest_02": ("s3", "b")})
    assert [(m.asset_key, m.metadata["records"].value) for m in out] == [(dg.AssetKey(["postgres", "people"]), 4)]
    assert rt.report_destinations(types.SimpleNamespace(dry=True, name="P", counts={"records_in": {"Dest_01": 4}}), {"Dest_01": ("x",)}) == []


def test_launchpad_overrides_come_before_environment_and_defaults(monkeypatch):
    monkeypatch.setenv("SDC_PARAM_B", "env")
    assert rt.constants({"A": "a", "B": "b", "C": "c"}, [], {"A": "ui", "B": None, "Z": "ignored"}) == {"A": "ui", "B": "env", "C": "c"}


def _pipe(stages, **cfg):
    conf = [{"name": "constants", "value": [{"key": "TBL", "value": "people"}, {"key": "URI", "value": "jdbc:postgresql://db/x"}]}, {"name": "shouldRetry", "value": cfg.get("retry", False)},
            {"name": "retryAttempts", "value": cfg.get("attempts", -1)}, {"name": "executionMode", "value": "STANDALONE"}]
    return parse_pipeline({"pipelineId": "p1", "title": "T", "configuration": conf, "stages": stages, "metadata": {"labels": cfg.get("labels", [])},
                           "info": {"creator": cfg.get("creator", "admin")}}, "t.json")


def _st(inst, cls, ins, outs, conf):
    return {"instanceName": inst, "stageName": f"x_{cls}", "library": "lib", "inputLanes": ins, "outputLanes": outs, "eventLanes": [],
            "configuration": [{"name": k, "value": v} for k, v in conf.items()]}


def test_locations_resolve_parameters_and_skip_record_dependent_names():
    p = _pipe([_st("S3_01", "AmazonS3DSource", [], ["l1"], {"s3ConfigBean.s3Config.bucket": "raw", "s3ConfigBean.s3Config.commonPrefix": "in/2020"}),
               _st("Jdbc_01", "JdbcDTarget", ["l1"], [], {"hikariConfigBean.connectionString": "${URI}", "tableNameTemplate": "${TBL}"}),
               _st("Jdbc_02", "JdbcDTarget", ["l1"], [], {"hikariConfigBean.connectionString": "${URI}", "tableNameTemplate": "${record:attribute('t')}"})])
    src, dst = idioms.lineage(p, set())
    assert src == [("S3_01", ["s3", "raw", "in", "2020"], "s3")]
    assert dst == [("Jdbc_01", ["postgres", "people"], "postgres")]
    assert idioms.lineage(p, {"Jdbc_01"})[1] == []                                         # a registry component carries its own lineage
    assert idioms.kinds(p) == ["streamsets", "s3", "postgres"]


def test_retry_tags_and_owners_from_the_export():
    p = _pipe([], retry=True, attempts=5, labels=["finance", "daily load"], creator="ann@example.com")
    assert idioms.retry(p) == "dg.RetryPolicy(max_retries=5, delay=30, backoff=dg.Backoff.EXPONENTIAL)"
    assert idioms.tags(p) == {"streamsets/pipeline_id": "p1", "streamsets/execution_mode": "STANDALONE", "streamsets_label/finance": "", "streamsets_label/daily_load": ""}
    assert idioms.owners(p) == ["ann@example.com"] and idioms.owners(_pipe([], creator="admin")) == []
    assert idioms.retry(_pipe([], retry=False)) is None and "max_retries=3" in idioms.retry(_pipe([], retry=True))

    @dg.asset(tags=idioms.tags(p), owners=idioms.owners(p))                                 # Dagster accepts the generated tag keys and owners
    def x():
        pass


def test_schedule_follows_the_polling_interval():
    p = _pipe([_st("Http_01", "HttpClientDSource", [], ["l1"], {"conf.pollingInterval": 300000})])
    assert idioms.schedule(p, "polling", True)[0] == "*/5 * * * *"
    p2 = _pipe([_st("Http_01", "HttpClientDSource", [], ["l1"], {"conf.pollingInterval": 7200000})])
    assert idioms.schedule(p2, "polling", True)[0] == "0 */2 * * *"
    assert idioms.schedule(p, "unbounded", True) is None and idioms.schedule(p, "batch", False) is None


def _graph(lineage, deps):
    ns = {}
    exec(_lineage_module(lineage), ns)
    shown = [v for v in ns.values() if isinstance(v, dg.AssetSpec)]
    names = sorted({n for e in lineage.values() for n in e["writers"] | e["readers"]})
    pipes = [dg.AssetSpec(n, deps=[dg.AssetKey(list(k)) for k in deps.get(n, [])]) for n in names]
    return {s.key.to_user_string() for s in shown}, dg.Definitions(assets=shown + pipes).resolve_asset_graph()


def test_a_pipeline_reading_another_pipelines_output_depends_on_that_pipeline():
    lineage = {("s3", "raw"): {"kind": "s3", "writers": set(), "readers": {"a"}},                  # input nothing converted writes
               ("pg", "staging"): {"kind": "postgres", "writers": {"a"}, "readers": {"b"}},       # a writes, b reads: intermediate
               ("pg", "mart"): {"kind": "postgres", "writers": {"b"}, "readers": set()}}          # terminal output
    deps = _lineage_deps(lineage)
    assert deps == {"a": [("s3", "raw")], "b": [("a",)]}
    shown, graph = _graph(lineage, deps)
    assert shown == {"s3/raw", "pg/mart"}                                                          # the intermediate table is not an asset
    assert graph.get(dg.AssetKey("b")).parent_keys == {dg.AssetKey("a")}
    assert graph.get(dg.AssetKey(["pg", "mart"])).parent_keys == {dg.AssetKey("b")}


def test_lineage_never_makes_the_asset_graph_cyclic():
    lineage = {("t",): {"kind": "x", "writers": {"a"}, "readers": {"b"}}, ("u",): {"kind": "x", "writers": {"b"}, "readers": {"a"}},
               ("v",): {"kind": "x", "writers": {"c"}, "readers": {"c"}}}
    deps = _lineage_deps(lineage)
    assert ("c",) not in deps.get("c", [])                                                         # read and written by the same pipeline
    assert (("a",) in deps.get("b", [])) != (("b",) in deps.get("a", []))                         # one of a -> b -> a is dropped
    shown, _ = _graph(lineage, deps)                                                               # resolves: no cycle
    assert shown == {"v"}                                                                          # c's own table is its terminal output


def test_connection_urls_lose_credentials_in_generated_files():
    assert _redact_url("jdbc:mysql://u:secret@h/db?password=x&ssl=1") == "jdbc:mysql://u:<removed>@h/db?password=<removed>&ssl=1"
