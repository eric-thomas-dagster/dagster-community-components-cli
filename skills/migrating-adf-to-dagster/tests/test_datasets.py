"""ADF datasets as Dagster assets, and linked services as Dagster resources."""
import json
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
    (fx / "linkedService" / "sqldb.json").write_text(json.dumps({"name": "sqldb", "properties": {"type": "AzureSqlDatabase", "typeProperties": {}}}))
    for d in datasets:
        (fx / "dataset" / f"{d['name']}.json").write_text(json.dumps(d))
    for name, acts in pipelines.items():
        (fx / "pipeline" / f"{name}.json").write_text(json.dumps({"name": name, "properties": {"activities": acts}}))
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
