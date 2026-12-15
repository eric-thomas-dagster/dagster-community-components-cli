"""Registry 0.10.234 adoption (templates #229, #239, #256; asks R1, R2 and R4 in reference/component-wishlist-open.md): the MySQL Binary Log route's
cdc_events_to_dataframe with metadata_prefix / on_metadata_collision and nullable Int64 columns, run through the record runtime, and the
Salesforce api_version validator. Everything runs on the released component classes with faked monitor events; no MySQL or Salesforce."""
import dagster as dg
import pytest
import yaml

import streamsets_to_dagster.runtime as rt
from streamsets_to_dagster import convert as cv
from streamsets_to_dagster.loader import load
from dagster_community_components import CdcEventsToDataframeComponent
from _gen import pipelines  # noqa: F401

CDC = "MySQL CDC to Delta Lake"


def _cdc_attrs(fix):
    est = load(fix)
    est.pipelines = {k: v for k, v in est.pipelines.items() if k == CDC}
    res = cv.convert(est, "r234_cdc")
    path = next(k for k in res.files if k.endswith("mysqlbinarylog_01/defs.yaml"))
    asset = next(yaml.safe_load_all(res.files[path]))
    return asset["attributes"], res


def _frame(attrs, events):
    """Materialize the released cdc_events_to_dataframe with the converter's attributes and a monitor-shaped batch; return its DataFrame."""
    comp = CdcEventsToDataframeComponent(**attrs)
    defs = comp.build_defs(None)
    asset = next(iter(defs.assets))
    key = attrs["asset_name"]
    r = dg.materialize([asset], run_config={"ops": {key: {"config": {"events": events, "database": "shop"}}}}, raise_on_error=False)
    return r


def _records(df, prefix):
    run, got = rt.Run(None, "t", {}), []
    rt.cdc_frame_origin(run, "MySQLBinaryLog_01", df, outputs=["o"], meta_prefix=prefix)
    run.add(rt.Stage("sink", lambda recs: got.extend(recs) or {}, inputs=["o"]))
    run.execute()
    return got


def _ev(op, table="orders", **kw):
    return {"_cdc_op": op, "table": table, "schema": "shop", "log_file": "mysql-bin.000001", "log_pos": 4, **kw}


def test_cdc_route_prefixes_metadata_and_keeps_a_source_column_named_table(fix):
    attrs, res = _cdc_attrs(fix)
    assert attrs["metadata_prefix"] == cv.CDC_META_PREFIX == "_sdc_" and attrs["on_metadata_collision"] == "fail"
    code = "\n".join(v for k, v in res.files.items() if k.endswith(".py"))
    assert "meta_prefix='_sdc_'" in code
    events = [_ev("insert", after={"id": 1, "table": "t-7", "qty": 3}), _ev("insert", after={"id": 2, "table": "t-9", "qty": None}),
              _ev("delete", before={"id": 1, "table": "t-7", "qty": 3})]
    r = _frame(attrs, events)
    assert r.success
    df = r.output_for_node(attrs["asset_name"])
    assert {"table", "_sdc_table", "_sdc_schema", "_sdc_log_file", "_sdc_log_pos"} <= set(df.columns)
    assert str(df["qty"].dtype) == "Int64"                     # a null no longer turns the integer column into float (R2a)
    recs = _records(df, "_sdc_")
    assert [r.value["Type"] for r in recs] == ["INSERT", "INSERT", "DELETE"]
    assert recs[0].value["Table"] == "orders" and recs[0].value["Database"] == "shop" and recs[0].value["BinLogPosition"] == 4
    assert recs[0].value["Data"] == {"id": 1, "table": "t-7", "qty": 3}           # the source's own `table` column survives (R2b)
    assert recs[1].value["Data"] == {"id": 2, "table": "t-9", "qty": None}
    assert type(recs[0].value["Data"]["qty"]) is int                               # an int, not 3.0
    assert recs[2].value["OldData"] == {"id": 1, "table": "t-7", "qty": 3} and recs[2].attrs["sdc.operation.type"] == "2"


def test_cdc_route_fails_on_a_source_column_with_a_prefixed_metadata_name(fix):
    attrs, _ = _cdc_attrs(fix)
    r = _frame(attrs, [_ev("insert", after={"id": 1, "_sdc_table": "x"})])
    assert not r.success
    err = next(e for e in r.all_events if e.is_failure)
    assert "_sdc_table" in str(err.event_specific_data)


def test_cdc_project_pins_0_10_234(tmp_path, fix):
    est = load(fix)
    est.pipelines = {k: v for k, v in est.pipelines.items() if k == CDC}
    res = cv.convert(est, "r234_pin")
    cv.write_project(res, tmp_path / "r234_pin", "r234_pin")
    assert f'"dagster-community-components>={cv.REGISTRY_234}"' in (tmp_path / "r234_pin" / "pyproject.toml").read_text(encoding="utf-8")


@pytest.mark.parametrize("value", [43.0, "43.0", "v43.0", 43])
def test_salesforce_api_version_validator_accepts_what_yaml_rendering_produces(value):
    """R1: the released salesforce_resource component (its YAML form) turns a numeric api_version (what "43.0" becomes after Dagster's YAML rendering) back into "43.0".
    The converter needs no change: its Salesforce route builds the resource in the generated Python (rt.salesforce_client), never in YAML."""
    from dagster_community_components.resources.salesforce_resource.component import SalesforceResourceComponent
    fields = SalesforceResourceComponent.model_fields
    req = {k: "x" for k, f in fields.items() if f.is_required()}
    assert SalesforceResourceComponent(**{**req, "api_version": value}).api_version == "43.0"


def test_salesforce_route_writes_no_yaml_api_version(fix):
    est = load(fix / "Salesforce Accounts to Delta Lake.json")
    res = cv.convert(est, "r234_sf")
    assert not any("api_version" in v for k, v in res.files.items() if k.endswith(".yaml"))
    assert any("api_version='43.0'" in v for k, v in res.files.items() if k.endswith(".py"))
