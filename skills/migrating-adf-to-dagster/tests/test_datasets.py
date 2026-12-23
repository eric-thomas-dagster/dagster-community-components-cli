"""ADF datasets as Dagster assets, and linked services as Dagster resources."""
import json

import yaml
import types

import dagster as dg

from adf_to_dagster.convert import convert
from adf_to_dagster.loader import load


def _sql_ds(name, table, ls="sqldb", params=None):
    props = {"linkedServiceName": {"referenceName": ls, "type": "LinkedServiceReference"}, "type": "AzureSqlTable",
             "typeProperties": {"schema": "dbo", "table": table}}
    if params:
        props["parameters"] = {p: {"type": "String"} for p in params}
    return {"name": name, "properties": props}


def _copy(name, src, dst, src_params=None):
    # inside an IfCondition so the copy stays in the generated Python (a top-level SQL to SQL copy is routed to a registry component)
    return {"name": f"If{name}", "type": "IfCondition", "typeProperties": {"expression": {"value": "@equals(1, 1)", "type": "Expression"}, "ifTrueActivities": [{
        "name": name, "type": "Copy", "inputs": [{"referenceName": src, "type": "DatasetReference", **({"parameters": src_params} if src_params else {})}],
        "outputs": [{"referenceName": dst, "type": "DatasetReference"}],
        "typeProperties": {"source": {"type": "AzureSqlSource"}, "sink": {"type": "AzureSqlSink"}}}]}}


def _lookup(name, ds):
    return {"name": name, "type": "Lookup", "typeProperties": {"source": {"type": "AzureSqlSource", "sqlReaderQuery": "select 1 as x"},
                                                              "dataset": {"referenceName": ds, "type": "DatasetReference"}, "firstRowOnly": True}}


def _factory(tmp_path, pipelines, datasets):
    fx = tmp_path / "f"
    for sub in ("pipeline", "dataset", "linkedService"):
        (fx / sub).mkdir(parents=True, exist_ok=True)
    (fx / "linkedService" / "sqldb.json").write_text(json.dumps({"name": "sqldb", "properties": {"type": "AzureSqlDatabase", "typeProperties": {}}}), encoding="utf-8")
    for d in datasets:
        (fx / "dataset" / f"{d['name']}.json").write_text(json.dumps(d), encoding="utf-8")
    for name, acts in pipelines.items():
        (fx / "pipeline" / f"{name}.json").write_text(json.dumps({"name": name, "properties": {"activities": acts}}), encoding="utf-8")
    result = convert(load(fx), pkg="p")
    mod = types.ModuleType("gen")
    exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
    return result, mod


def _graph(mod):
    g = mod.defs().resolve_asset_graph()
    return {"/".join(k.path): sorted("/".join(p.path) for p in g.get(k).parent_keys) for k in g.get_all_asset_keys()}


def test_a_reader_depends_on_the_pipeline_that_writes_and_datasets_show_only_at_the_edges(tmp_path):
    result, mod = _factory(tmp_path, {"Load": [_copy("CopyOrders", "SrcOrders", "StageOrders")],
                                      "Report": [_lookup("ReadStage", "StageOrders"), _copy("CopyOut", "StageOrders", "Mart")]},
                           [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "StageOrders"), _sql_ds("Mart", "Mart")])
    g = _graph(mod)
    assert g["load"] == ["sqldb/srcorders"]                     # a source nothing writes is an external asset upstream of its reader
    assert g["report"] == ["load"]                              # the reader depends on the pipeline that writes the dataset, not on the dataset
    assert "sqldb/stageorders" not in g                         # an intermediate dataset is not drawn
    assert g["sqldb/mart"] == ["report"]                        # a terminal output is an external asset downstream of its writer
    ag = mod.defs().resolve_asset_graph()
    assert not any(ag.get(dg.AssetKey(k)).is_materializable for k in (["sqldb", "srcorders"], ["sqldb", "mart"]))
    src = ag.get(dg.AssetKey(["sqldb", "srcorders"]))
    assert src.kinds == {"sqlserver", "table"} and src.metadata["table"] == "dbo.Orders"
    assert result.meta["datasets"] == {"outputs": ["sqldb/mart"], "sources": ["sqldb/srcorders"], "resources": ["adf_sqldb"], "notes": []}
    assert next(i for i in result.items if i.source == "Report").expected["deps"] == ["load"]       # gate 3 expects it


def test_a_terminal_output_is_reported_when_the_copy_succeeds_and_resources_carry_the_connection(tmp_path, monkeypatch):
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    _, mod = _factory(tmp_path, {"Load": [_copy("CopyOrders", "SrcOrders", "StageOrders")]}, [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "S")])
    assert isinstance(mod.ADF_RESOURCES["adf_sqldb"], mod.AdfSqlConnection)
    r = dg.materialize([mod.load], resources=mod.ADF_RESOURCES)
    assert r.success
    assert {"/".join(e.asset_key.path) for e in r.get_asset_materialization_events()} == {"load", "sqldb/stageorders"}


def test_a_terminal_output_whose_copy_did_not_run_is_not_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    copy = _copy("CopyOrders", "SrcOrders", "StageOrders")
    copy["typeProperties"]["expression"]["value"] = "@equals(1, 2)"
    _, mod = _factory(tmp_path, {"Load": [copy]}, [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "S")])
    r = dg.materialize([mod.load], resources=mod.ADF_RESOURCES)
    assert {"/".join(e.asset_key.path) for e in r.get_asset_materialization_events()} == {"load"}


def test_resources_are_bound_to_the_environment_variable_outside_a_dry_run(tmp_path, monkeypatch):
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    _, mod = _factory(tmp_path, {"Load": [_copy("CopyOrders", "SrcOrders", "StageOrders")]}, [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "S")])
    assert "EnvVar" in repr(mod.ADF_RESOURCES["adf_sqldb"].url) or mod.ADF_RESOURCES["adf_sqldb"].url == dg.EnvVar("ADF_CONN_SQLDB")


def test_a_pipeline_that_reads_what_it_writes_has_no_self_dependency_and_a_two_pipeline_loop_is_cut(tmp_path):
    result, mod = _factory(tmp_path, {
        "A": [_copy("AtoB", "T1", "T2")],
        "B": [_copy("BtoA", "T2", "T1"), _lookup("Peek", "T1")],
    }, [_sql_ds("T1", "t1"), _sql_ds("T2", "t2")])
    g = _graph(mod)                                             # loading the definitions at all proves there is no cycle
    assert g["a"] == ["b"]                                      # A reads T1, which B writes
    assert g["b"] == []                                         # B reading T2 (A writes it) would close the loop; its Peek at T1 is its own write
    assert any(n.startswith("B: reads dataset T2") and "no dependency is drawn" in n for n in result.meta["datasets"]["notes"])
    from adf_to_dagster.convert import render_report
    assert "## Datasets and connections" in render_report(result) and "no dependency is drawn" in render_report(result)


def test_literal_dataset_parameters_name_the_table_and_expressions_keep_the_plain_key(tmp_path):
    ds = _sql_ds("Generic", "@dataset().t", params=["t"])
    result, mod = _factory(tmp_path, {
        "L": [_copy("C1", "Generic", "Out1", src_params={"t": "Customers"}), _copy("C2", "Generic", "Out2", src_params={"t": "@pipeline().parameters.x"})],
    }, [ds, _sql_ds("Out1", "o1"), _sql_ds("Out2", "o2")])
    g = _graph(mod)
    assert sorted(g["l"]) == ["sqldb/generic", "sqldb/generic/customers"]
    assert g["sqldb/out1"] == ["l"] and g["sqldb/out2"] == ["l"]
    spec = mod.defs().resolve_asset_graph().get(dg.AssetKey(["sqldb", "generic"]))
    assert "every table" in spec.metadata["adf_note"]


def _fake_copies(mod, monkeypatch, rows):
    for k in list(vars(mod)):
        if k.startswith("adf_copy_") and k != "adf_copy_checks":
            monkeypatch.setitem(mod.__dict__, k, lambda ctx, name, *a, **kw: mod.Out({"rowsRead": rows, "rowsCopied": rows, "filesRead": 0, "filesWritten": 0}))


def test_the_run_is_recorded_on_the_materialization_and_copies_are_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    _, mod = _factory(tmp_path, {"Load": [_copy("CopyOrders", "SrcOrders", "StageOrders")]}, [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "S")])
    _fake_copies(mod, monkeypatch, 5)
    r = dg.materialize([mod.load, *mod.ADF_SOURCES], resources=mod.ADF_RESOURCES, selection=[mod.load])
    assert r.success
    mats = {"/".join(e.asset_key.path): e.materialization.metadata for e in r.get_asset_materialization_events()}
    md = mats["load"]
    assert md["rows_copied"].value == 5 and md["activities_succeeded"].value == 2 and md["activities_failed"].value == 0
    assert md["activities"].value["CopyOrders"]["status"] == "Succeeded" and "seconds" in md["activities"].value["CopyOrders"]
    assert mats["sqldb/stageorders"]["dagster/row_count"].value == 5       # the terminal output carries the rows its copy moved
    (chk,) = r.get_asset_check_evaluations()
    assert chk.check_name == "copy_copyorders_moved_data" and chk.passed


def test_a_copy_that_moves_no_rows_warns(tmp_path, monkeypatch):
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    _, mod = _factory(tmp_path, {"Load": [_copy("CopyOrders", "SrcOrders", "StageOrders")]}, [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "S")])
    _fake_copies(mod, monkeypatch, 0)
    r = dg.materialize([mod.load], resources=mod.ADF_RESOURCES)
    assert r.success                                                        # a warning, not a failed run
    (chk,) = r.get_asset_check_evaluations()
    assert not chk.passed and chk.severity == dg.AssetCheckSeverity.WARN


def test_a_terminal_sql_table_gets_a_row_count_check_through_its_resource(tmp_path, monkeypatch):
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    _, mod = _factory(tmp_path, {"Load": [_copy("CopyOrders", "SrcOrders", "StageOrders")]}, [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "S")])
    checks = list(mod.defs().resolve_asset_graph().asset_check_keys)
    assert dg.AssetCheckKey(dg.AssetKey(["sqldb", "stageorders"]), "has_rows") in checks
    assert dg.AssetCheckKey(dg.AssetKey(["sqldb", "srcorders"]), "has_rows") not in checks     # sources are not ours to check


def test_the_table_check_counts_rows(tmp_path, monkeypatch):
    import sqlite3
    from adf_to_dagster.runtime import adf_table_check
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    db = tmp_path / "t.db"
    with sqlite3.connect(db) as c:
        c.execute("create table t (x int)")
    url = f"sqlite:///{db.as_posix()}"
    assert not adf_table_check(url, "main.t", "postgres").passed
    with sqlite3.connect(db) as c:
        c.execute("insert into t values (1)")
    res = adf_table_check(url, "[main].[t]", "postgres")
    assert res.passed and res.metadata["dagster/row_count"].value == 1


def test_a_scheduled_pipeline_gets_a_freshness_policy_from_its_trigger(tmp_path):
    import datetime
    trig = tmp_path / "f" / "trigger"
    trig.mkdir(parents=True)
    (trig / "Daily.json").write_text(json.dumps({"name": "Daily", "properties": {
        "type": "ScheduleTrigger", "pipelines": [{"pipelineReference": {"referenceName": "Load", "type": "PipelineReference"}}],
        "typeProperties": {"recurrence": {"frequency": "Day", "interval": 1, "startTime": "2024-01-01T06:00:00Z", "timeZone": "UTC"}}}}), encoding="utf-8")
    result, mod = _factory(tmp_path, {"Load": [_copy("CopyOrders", "SrcOrders", "StageOrders")], "Adhoc": [_lookup("L", "SrcOrders")]},
                           [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "S")])
    assert "__ADF_" not in result.code
    g = mod.defs().resolve_asset_graph()
    fp = g.get(dg.AssetKey("load")).freshness_policy
    assert fp.fail_window.to_timedelta() == datetime.timedelta(days=2) and fp.warn_window.to_timedelta() == datetime.timedelta(hours=36)
    assert g.get(dg.AssetKey("adhoc")).freshness_policy is None        # no trigger, no expectation


def test_an_untriggered_reader_runs_when_its_upstream_pipeline_updates(tmp_path, monkeypatch):
    """The reader's condition is an AutomationConditionApplicatorComponent rule (registry 0.10.230: `preset: eager` with `allow_selection`), applied by
    definitions.py's defs_with_automation_rules. It also reads an external source that is never materialized in Dagster; the rule allows only the upstream
    pipeline, so the reader is requested once Load updates (a bare eager() waits for every dependency: run in the registry's own proof)."""
    import importlib
    import sys
    from adf_to_dagster.convert import write_project
    result, _ = _factory(tmp_path, {"Load": [_copy("CopyOrders", "SrcOrders", "StageOrders")],
                                    "Report": [_lookup("ReadStage", "StageOrders"), _lookup("ReadSrc", "SrcOrders")]},
                         [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "StageOrders")])
    assert result.meta["automation"] == ["report"] and "AutomationCondition.eager()" not in result.code
    rule = yaml.safe_load(result.files["defs/adf_automation/defs.yaml"])
    assert rule["type"] == "dagster_community_components.AutomationConditionApplicatorComponent"
    assert rule["attributes"]["rules"] == [{"name": "adf_after_report", "selection": 'key:"report"', "preset": "eager", "allow_selection": 'key:"load"'}]
    out = tmp_path / "proj"
    write_project(result, out, "autopkg")
    assert "defs_with_automation_rules(__file__)" in (out / "src" / "autopkg" / "definitions.py").read_text(encoding="utf-8")
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = importlib.import_module("autopkg.definitions").defs()
    g = defs.resolve_asset_graph()
    assert g.get(dg.AssetKey("report")).automation_condition is not None
    assert g.get(dg.AssetKey("load")).automation_condition is None           # a pipeline that reads only an external source
    assert dg.AssetKey(["sqldb", "srcorders"]) in g.get(dg.AssetKey("report")).parent_keys
    (sensor,) = [s for s in defs.sensors if s.name == "adf_automation"]
    assert sensor.default_status == dg.DefaultSensorStatus.STOPPED
    instance = dg.DagsterInstance.ephemeral()
    first = dg.evaluate_automation_conditions(defs=defs, instance=instance)
    assert first.total_requested == 0
    instance.report_runless_asset_event(dg.AssetMaterialization(asset_key="load"))
    second = dg.evaluate_automation_conditions(defs=defs, instance=instance, cursor=first.cursor)
    assert second.total_requested == 1 and {k for r in second.results if r.true_subset.size for k in [r.key]} == {dg.AssetKey("report")}
    for m in [m for m in sys.modules if m.startswith("autopkg")]:
        sys.modules.pop(m)


def test_annotations_become_tags_and_the_pipeline_shows_the_stores_it_touches(tmp_path):
    result, mod = _factory(tmp_path, {"Load": [_copy("CopyOrders", "SrcOrders", "StageOrders")], "Bare": [{"name": "W", "type": "Wait", "typeProperties": {"waitTimeInSeconds": 1}}]},
                           [_sql_ds("SrcOrders", "Orders"), _sql_ds("StageOrders", "S")])
    pj = tmp_path / "f" / "pipeline" / "Load.json"
    d = json.loads(pj.read_text(encoding="utf-8"))
    d["properties"]["annotations"] = ["Finance", "PII data"]
    pj.write_text(json.dumps(d), encoding="utf-8")
    result = convert(load(tmp_path / "f"), pkg="p")
    mod = types.ModuleType("gen")
    exec(result.code.replace("from ..runtime import", "from adf_to_dagster.runtime import"), mod.__dict__)
    g = mod.defs().resolve_asset_graph()
    load_ = g.get(dg.AssetKey("load"))
    assert {"adf/finance", "adf/pii_data"} <= set(load_.tags)
    assert load_.kinds == {"sqlserver", "python"}
    assert g.get(dg.AssetKey("bare")).kinds == {"python"}
