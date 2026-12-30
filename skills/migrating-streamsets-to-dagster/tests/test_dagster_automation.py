"""Triggers and run metadata in the generated project: a downstream pipeline runs on AutomationCondition.eager instead of a schedule, freshness
policies follow the expected cadence, S3 and Directory origins get a stopped sensor that requests one run when input arrives after the stored offset,
S3 credentials are a shared resource, materializations carry standard metadata, and kinds name the database even when the URL was removed."""
import importlib
import sys
import types

import dagster as dg
import pytest
import sqlalchemy as sa
import yaml

from streamsets_to_dagster import idioms
from streamsets_to_dagster import runtime as rt
from streamsets_to_dagster.convert import convert, write_project
from streamsets_to_dagster.loader import load, parse_pipeline
from streamsets_to_dagster.model import Estate
from fake_s3 import FakeS3
from _gen import pipelines

PKG = "ss_auto"
DISB = "ss_aws_marketplace_data_disbursed"


def _st(inst, cls, ins, outs, conf):
    return {"instanceName": inst, "stageName": f"x_{cls}", "library": "lib", "inputLanes": ins, "outputLanes": outs, "eventLanes": [],
            "configuration": [{"name": k, "value": v} for k, v in conf.items()]}


def _pipe(title, stages, consts):
    return parse_pipeline({"pipelineId": title, "title": title, "stages": stages,
                           "configuration": [{"name": "constants", "value": [{"key": k, "value": v} for k, v in consts.items()]},
                                             {"name": "executionMode", "value": "STANDALONE"}]}, f"{title}.json")


def _chain() -> Estate:
    """Load writes table `staging` (record graph: a hand-written processor keeps the destination off the registry route); Mart reads it and the
    external table `customers` (no pipeline writes it) and writes `mart`."""
    c = {"URI": "jdbc:postgresql://db/x", "USER": "u"}
    load_ = _pipe("Load", [_st("Raw_01", "RawDataDSource", [], ["l1"], {"rawData": '{"id": 1}\n', "dataFormat": "JSON"}),
                           _st("Fix_01", "ExpressionDProcessor", ["l1"], ["l2"], {}),
                           _st("Jdbc_01", "JdbcDTarget", ["l2"], [], {"hikariConfigBean.connectionString": "${URI}", "hikariConfigBean.username": "${USER}",
                                                                      "tableNameTemplate": "staging", "defaultOperation": "INSERT"})], c)
    mart = _pipe("Mart", [_st("Tbl_01", "TableJdbcDSource", [], ["l1"], {"hikariConfigBean.connectionString": "${URI}", "hikariConfigBean.username": "${USER}",
                                                                        "tableJdbcConfigBean.tableConfigs": [{"tablePattern": "staging", "schema": ""},
                                                                                                                {"tablePattern": "customers", "schema": ""}]}),
                          _st("Fix_02", "ExpressionDProcessor", ["l1"], ["l2"], {}),
                          _st("Jdbc_02", "JdbcDTarget", ["l2"], [], {"hikariConfigBean.connectionString": "${URI}", "hikariConfigBean.username": "${USER}",
                                                                     "tableNameTemplate": "mart", "defaultOperation": "INSERT"})], c)
    est = Estate()
    est.pipelines = {"Load": load_, "Mart": mart}
    return est


@pytest.fixture
def built(tmp_path):
    out = tmp_path / "chain"
    ov = {("Load", "Fix_01"): "def process(records, sdc):\n    return records\n", ("Mart", "Fix_02"): "def process(records, sdc):\n    return records\n"}
    res = convert(_chain(), PKG, overrides=ov)
    write_project(res, out, PKG)
    sys.path.insert(0, str(out / "src"))
    yield res, importlib.import_module(f"{PKG}.definitions").defs()
    sys.path.remove(str(out / "src"))
    for m in [m for m in sys.modules if m.startswith(PKG)]:
        del sys.modules[m]


def test_a_downstream_pipeline_runs_on_eager_automation_not_a_schedule(built):
    res, defs = built
    g = defs.resolve_asset_graph()
    mart, load_ = g.get(dg.AssetKey("ss_mart")), g.get(dg.AssetKey("ss_load"))
    assert mart.parent_keys == {dg.AssetKey("ss_load"), dg.AssetKey(["postgres", "customers"])}   # the staging table is not an asset; customers is external
    assert mart.automation_condition is not None and load_.automation_condition is None             # set by the applicator rule (defs_with_automation_rules)
    rule = yaml.safe_load(res.files["defs/streamsets_automation/defs.yaml"])["attributes"]["rules"][0]
    assert rule == {"name": "ss_mart_after_upstream", "selection": 'key:"ss_mart"', "preset": "eager", "allow_selection": 'key:"ss_load"'}
    assert {s.name for s in defs.schedules} == {"ss_load_schedule"}
    assert res.meta["pipelines"]["Mart"]["trigger"] == "automation" and res.meta["pipelines"]["Mart"]["upstream_pipelines"] == ["ss_load"]
    assert g.get(dg.AssetKey(["postgres", "mart"])).parent_keys == {dg.AssetKey("ss_mart")}  # terminal output
    assert dg.AssetKey(["postgres", "staging"]) not in g.get_all_asset_keys()


def test_downstream_pipeline_is_requested_after_its_upstream_materializes_despite_an_external_input(built):
    """Run proof: the external `customers` table never materializes, which keeps bare eager() blocked (any_deps_missing); the rule's allow_selection
    limits eager to the upstream pipeline, so one materialization of ss_load requests ss_mart."""
    _, defs = built
    inst = dg.DagsterInstance.ephemeral()
    first = dg.evaluate_automation_conditions(defs=defs, instance=inst)
    assert first.get_num_requested(dg.AssetKey("ss_mart")) == 0
    inst.report_runless_asset_event(dg.AssetMaterialization(asset_key="ss_load"))
    second = dg.evaluate_automation_conditions(defs=defs, instance=inst, cursor=first.cursor)
    assert second.get_num_requested(dg.AssetKey("ss_mart")) == 1
    bare = defs.map_resolved_asset_specs(func=lambda spec: spec.replace_attributes(automation_condition=dg.AutomationCondition.eager()),
                                selection="ss_mart")          # control: the old Python eager() on the same graph
    inst2 = dg.DagsterInstance.ephemeral()
    f2 = dg.evaluate_automation_conditions(defs=bare, instance=inst2)
    inst2.report_runless_asset_event(dg.AssetMaterialization(asset_key="ss_load"))
    assert dg.evaluate_automation_conditions(defs=bare, instance=inst2, cursor=f2.cursor).get_num_requested(dg.AssetKey("ss_mart")) == 0


def test_freshness_follows_the_schedule_and_flows_downstream(built):
    res, defs = built
    g = defs.resolve_asset_graph()
    for name in ("ss_load", "ss_mart"):                                                   # daily schedule on the root; the downstream inherits it
        fp = g.get(dg.AssetKey(name)).freshness_policy
        assert fp.fail_window.to_timedelta().total_seconds() == 2 * 86400 and fp.warn_window.to_timedelta().total_seconds() == 86400
    assert res.meta["pipelines"]["Mart"]["freshness_seconds"] == 86400


def test_whole_source_pipelines_check_that_they_wrote_something(built):
    _, defs = built
    checks = {(k.asset_key.to_user_string(), k.name) for k in defs.resolve_asset_graph().asset_check_keys}
    assert ("ss_load", "records_written") in checks                                       # raw data: read whole every run
    assert ("ss_mart", "records_written") not in checks                                   # table origin stores an offset: an empty run is normal


def test_s3_origin_gets_a_sensor_that_requests_one_run_for_new_objects(tmp_path, fix, monkeypatch):
    est = load(fix)
    est.pipelines = {k: v for k, v in est.pipelines.items() if k == "AWS Marketplace Data - Disbursed"}
    out = tmp_path / "s3"
    res = convert(est, PKG)
    write_project(res, out, PKG)
    sys.path.insert(0, str(out / "src"))
    try:
        mod = pipelines(PKG)
        assert res.meta["pipelines"]["AWS Marketplace Data - Disbursed"]["trigger"] == "sensor" and not hasattr(mod, DISB + "_schedule")
        sensor = getattr(mod, DISB + "_sensor")
        assert sensor.default_status == dg.DefaultSensorStatus.STOPPED
        assert set(mod.resources) == {"mysql_database", "s3_aws_key"} and type(mod.resources["s3_aws_key"]).__name__ == "S3Connection"
        inst = dg.DagsterInstance.ephemeral()
        s3 = FakeS3().install(monkeypatch)

        def tick():
            return sensor(dg.build_sensor_context(instance=inst, resources=mod.resources))
        assert isinstance(tick(), dg.SkipReason)                                          # nothing there yet
        s3.put("aws-marketplace-cas-bucket", "aws-marketplace-cas/sales_2020-01-02.csv", b"Report\nLine Item #,Amount\nA1,12.50\nA2,7\n")
        s3.put("aws-marketplace-cas-bucket", "aws-marketplace-cas/sales_2020-01-03.csv", b"Report\nLine Item #,Amount\nB1,1\n")
        req = tick()
        assert isinstance(req, dg.RunRequest) and req.run_key.startswith("2:")             # one run for both objects

        url = f"sqlite:///{tmp_path / 't.db'}"
        with sa.create_engine(url).begin() as c:
            c.execute(sa.text("CREATE TABLE aws_sales (line_item_number TEXT, amount REAL, effective_date TEXT, current INTEGER)"))
        monkeypatch.setenv("SDC_CONN_MYSQL_DATABASE_URL", url)
        r = dg.materialize([getattr(mod, DISB)], resources=mod.resources, instance=inst)
        assert r.success
        md = r.asset_materializations_for_node(DISB)[0].metadata
        assert md["dagster/row_count"].value == 3
        assert md["error_records"].value == 0                                             # the event lane's DISCARD precondition drops are not errors
        assert md["stats"].value["discarded_records"] == {"ExpressionEvaluator_02": 3}
        assert {c.name for c in md["dagster/column_schema"].schema.columns} >= {"line_item_number", "amount", "effective_date", "current"}
        assert "| JDBCProducer_01 | 3 |" in md["stages"].value and md["duration_seconds"].value >= 0
        assert isinstance(tick(), dg.SkipReason)                                          # the stored offset covers both objects
    finally:
        sys.path.remove(str(out / "src"))
        for m in [m for m in sys.modules if m.startswith(PKG)]:
            del sys.modules[m]


def test_s3_connection_overrides_credentials_only_when_its_variables_are_set(monkeypatch):
    c = rt.S3Connection(access_key_env_var="K", secret_key_env_var="S", endpoint_url_env_var="E")
    assert c.apply("k0", "s0", "us-east-1", "") == ("k0", "s0", "us-east-1", "")
    monkeypatch.setenv("K", "k1")
    monkeypatch.setenv("S", "s1")
    monkeypatch.setenv("E", "http://minio:9000")
    assert c.apply("k0", "s0", "us-east-1", "") == ("k1", "s1", "us-east-1", "http://minio:9000")


def test_records_check_warns_on_an_empty_run():
    run = types.SimpleNamespace(dry=False, dests={"D"}, counts={"records_in": {"D": 0}})
    r = rt.records_check(run)
    assert not r.passed and r.severity == dg.AssetCheckSeverity.WARN
    run.counts["records_in"]["D"] = 2
    assert rt.records_check(run).passed


def test_kinds_lead_with_streamsets_and_name_the_database_without_its_url():
    p = _pipe("K", [_st("J", "JdbcDTarget", ["l"], [], {"hikariConfigBean.connectionString": "jdbc:oracle:thin:@h:1521/x",           # literal: removed by the loader
                                                       "hikariConfigBean.driverClassName": "oracle.jdbc.OracleDriver"}),
                    _st("D", "DatabricksDeltaLakeDTarget", ["l"], [], {})], {})
    assert idioms.kinds(p) == ["streamsets", "oracle", "delta"]
    assert idioms.location_meta(["s3", "b", "in", "x"], "s3") == {"dagster/uri": "s3://b/in/x"}
    assert idioms.location_meta(["postgres", "public", "t"], "postgres") == {"dagster/table_name": "public.t"}
    assert idioms.period_seconds("*/5 * * * *") == 300 and idioms.period_seconds("0 */2 * * *") == 7200 and idioms.period_seconds("15 3 * * 1") is None
