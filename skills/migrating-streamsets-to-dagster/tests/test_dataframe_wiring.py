"""`components_plan.stage_ops` maps Expression Evaluator and Stream Selector stages onto polars_pipeline ops (`with_columns.python_expressions`, `route`).

Differential tests: the record graph (`runtime.expression` / `runtime.selector`, the form that runs today) against the ops run by the INSTALLED polars_pipeline's own `_apply_op`,
on sample rows. They check that the two forms agree; neither is compared with a Data Collector. Tests that execute ops need registry >= 0.10.19x with `python_expressions` and `route`;
they skip on an older install (0.10.186 has neither).
"""
import re

import pytest

pl = pytest.importorskip("polars")

from streamsets_to_dagster import runtime as rt  # noqa: E402
from streamsets_to_dagster.components_plan import plan, stage_ops  # noqa: E402
from streamsets_to_dagster.el import translate  # noqa: E402
from streamsets_to_dagster.loader import load  # noqa: E402
from streamsets_to_dagster.model import Stage  # noqa: E402
from streamsets_to_dagster.runtime import Record, fx  # noqa: E402

CONSTS = {"TABLE_PREFIX": "aws_", "AWS_PREFIX": "mk/in"}


def _apply():
    try:
        from dagster_community_components.assets.transforms.polars_pipeline import component as pc
    except Exception:  # noqa: BLE001
        pytest.skip("polars_pipeline component not importable")
    src = open(pc.__file__).read()
    if "python_expressions" not in src or 'kind == "route"' not in src:
        pytest.skip("installed polars_pipeline has no python_expressions / route")
    return pc._apply_op


def ee(fields=(), heads=(), **conf):
    return Stage("E", "ExpressionDProcessor", "", "", "processor", ["i"], ["o"], conf={
        "expressionProcessorConfigs": [{"fieldToSet": a, "expression": b} for a, b in fields],
        "headerAttributeConfigs": [{"attributeToSet": a, "headerAttributeExpression": b} for a, b in heads], **conf})


def selector(preds, **conf):
    return Stage("S", "SelectorDProcessor", "", "", "processor", ["i"], [n for n, _ in preds], conf={"lanePredicates": [{"outputLane": n, "predicate": p} for n, p in preds], **conf})


def run_ops(ops, rows):
    ap = _apply()
    lf = pl.DataFrame(rows).lazy()
    for op in ops:
        lf = ap(pl, lf, op, {})
        if isinstance(lf, dict):
            return {k: v.collect() for k, v in lf["__route__"].items()}
    return lf.collect()


def record_wise_expression(s, rows):
    run = rt.Run(None, "t", dict(CONSTS))
    c = s.conf
    fields = [(r["fieldToSet"], eval(f"lambda rec=None, f=None: {translate(r['expression'])}", {"fx": fx, "C": CONSTS})) for r in c["expressionProcessorConfigs"]]
    heads = [(r["attributeToSet"], eval(f"lambda rec=None, f=None: {translate(r['headerAttributeExpression'])}", {"fx": fx, "C": CONSTS})) for r in c["headerAttributeConfigs"]]
    rt.expression(run, "E", fields, heads, inputs=["i"], outputs=["o"])
    return run.stages[-1].fn([Record(dict(r)) for r in rows])["o"]


ROWS = [{"a": "2020-01-02T03:04:05.678Z", "b": "x1"}, {"a": "2021-12-31T23:59:59.000Z", "b": "y22"}]


def test_field_and_header_expressions_become_python_expressions_and_agree_with_the_record_graph():
    s = ee([("/d", "${str:substring(record:value('/a'), 0, 19)}"), ("/t", "${TABLE_PREFIX}${str:toLower(record:value('/b'))}"), ("/k", "1")], [("first", "settlement_id")])
    attrs = set()
    ops, why = stage_ops(s, CONSTS, attrs)
    assert not why and attrs == {"first"}
    assert all(o["op"] == "with_columns" and set(o) == {"op", "python_expressions"} for o in ops)
    assert not any("C[" in v or "fx." in v or re.search(r"(?<![\w.])str\(", v) for o in ops for v in o["python_expressions"].values())   # the component evaluates with `pl` only and no builtins
    out = run_ops(ops, ROWS)
    want = record_wise_expression(s, ROWS)
    assert out["d"].to_list() == [r.value["d"] for r in want] == ["2020-01-02T03:04:05", "2021-12-31T23:59:59"]
    assert out["t"].to_list() == [r.value["t"] for r in want] == ["aws_x1", "aws_y22"]
    assert out["k"].to_list() == [r.value["k"] for r in want] == ["1", "1"]
    assert out["__attr_first"].to_list() == [r.attrs["first"] for r in want] == ["settlement_id"] * 2


def test_a_later_field_expression_sees_an_earlier_one_and_headers_see_the_record_before_field_changes():
    """Record graph: header attributes are evaluated first (record as it entered), then fields in order, each seeing the previous one's result."""
    s = ee([("/a", "new"), ("/b", "${str:concat(record:value('/a'), '!')}")], [("old", "${str:toLower(record:value('/a'))}")])
    ops, why = stage_ops(s, CONSTS, set())
    assert not why
    out = run_ops(ops, [{"a": "orig", "b": "x"}])
    want = record_wise_expression(s, [{"a": "orig", "b": "x"}])[0]
    assert (out["a"][0], out["b"][0], out["__attr_old"][0]) == (want.value["a"], want.value["b"], want.attrs["old"]) == ("new", "new!", "orig")


def test_attribute_written_by_an_earlier_stage_is_readable_and_a_selector_routes_on_it():
    attrs = set()
    o1, why = stage_ops(ee(heads=[("table", "${TABLE_PREFIX}${record:value('/b')}")]), CONSTS, attrs)
    assert not why and attrs == {"table"}
    sel = selector([("hit", "${record:attribute('table') == 'aws_x1'}"), ("dflt", "default")])
    o2, why = stage_ops(sel, CONSTS, attrs)
    assert not why
    assert o2[1] == {"op": "route", "routes": [{"name": "hit", "predicate": '"__lane_0"'}], "default": "dflt"}
    lanes = run_ops(o1 + o2, [{"b": "x1"}, {"b": "y2"}, {"b": None}])
    # the null `b` makes table 'aws_' (concat treats null as ''), which is not 'aws_x1': default lane, as in the record graph
    assert lanes["hit"]["b"].to_list() == ["x1"]
    assert lanes["dflt"]["b"].to_list() == ["y2", None]
    run = rt.Run(None, "t", dict(CONSTS))
    rt.selector(run, "S", [("hit", eval("lambda rec=None, f=None: " + translate(sel.conf["lanePredicates"][0]["predicate"]), {"fx": fx, "C": CONSTS})), ("dflt", None)], inputs=["i"], outputs=["hit", "dflt"])
    recs = [Record({"b": b}, {"table": CONSTS["TABLE_PREFIX"] + (b or "")}) for b in ("x1", "y2", None)]
    out = run.stages[-1].fn(recs)
    assert [r.value["b"] for r in out["hit"]] == ["x1"] and [r.value["b"] for r in out["dflt"]] == ["y2", None]


def test_selector_null_predicate_goes_to_default_lane_where_a_bare_sql_route_would_lose_the_row():
    """Why the lane condition is first made a non-null boolean column: polars_pipeline's `route` default lane is `NOT (p)`, and `NOT NULL` is NULL, so a row whose
    predicate is NULL would be in no lane at all. The record graph sends it to the default lane (a null predicate is falsy)."""
    ap = _apply()
    df = pl.DataFrame({"x": ["a", None]}).lazy()
    raw = ap(pl, df, {"op": "route", "routes": [{"name": "hit", "predicate": "x = 'a'"}], "default": "d"}, {})["__route__"]
    assert raw["hit"].collect()["x"].to_list() == ["a"] and raw["d"].collect()["x"].to_list() == []       # the None row is lost
    sel = selector([("hit", "${record:attribute('t') == 'a'}"), ("d", "default")])
    ops = [{"op": "with_columns", "python_expressions": {"__attr_t": "pl.col('x')"}}] + stage_ops(sel, {}, {"t"})[0]
    lanes = run_ops(ops, [{"x": "a"}, {"x": None}])
    assert lanes["hit"]["x"].to_list() == ["a"] and lanes["d"]["x"].to_list() == [None]


def test_a_row_matching_two_lanes_goes_to_both_as_in_the_record_graph():
    sel = selector([("one", "${record:attribute('t') == 'a'}"), ("two", "${record:attribute('t') != 'b'}"), ("d", "default")])
    ops = [{"op": "with_columns", "python_expressions": {"__attr_t": "pl.col('x')"}}] + stage_ops(sel, {}, {"t"})[0]
    lanes = run_ops(ops, [{"x": "a"}, {"x": "b"}, {"x": "c"}])
    assert lanes["one"]["x"].to_list() == ["a"] and lanes["two"]["x"].to_list() == ["a", "c"] and lanes["d"]["x"].to_list() == ["b"]


@pytest.mark.parametrize("stage, attrs, needle", [
    (ee([("/d", "${str:toUpper(record:value('/a'))}")]), None, None),             # control: maps
    (ee([("/d", "${str:toUpper(record:attribute('Name'))}")]), set(), "header attribute is a column only when"),
    (ee([("/d", "${TABLE_PREFIX}")]), None, "no value to inline"),
    (ee([("/d", "${pipeline:title()}")]), None, "needs the run-time"),
    (ee([("/d", "${uuid()}")]), None, "context-dependent|not column-wise|no vectorized"),
    (ee([("/a/b", "1")]), None, "nested field path"),
    (ee([("/d", "1")], fieldAttributeConfigs=[{"fieldToSet": "/x", "attributeToSet": "k", "fieldAttributeExpression": "1"}]), None, "field attributes"),
    (ee(heads=[("h", "${record:value('/n') > 2}")]), None, "Java's string form"),
    (selector([("a", "${record:attribute('x') == 'y'}"), ("d", "default")]), set(), "header attribute is a column only when"),
    (selector([("a", "${record:value('/n') + 1}"), ("d", "default")]), None, "not a boolean"),
])
def test_everything_else_falls_back_with_a_reason(stage, attrs, needle):
    ops, why = stage_ops(stage, {} if needle == "no value to inline" else CONSTS, attrs)
    if needle is None:
        assert ops and not why
    else:
        assert not ops and re.search(needle, why), why


def test_preconditions_keep_an_expression_evaluator_record_wise():
    s = ee([("/d", "1")])
    s.preconditions = ["${record:value('/n') > 0}"]
    assert stage_ops(s, CONSTS, set())[0] == [] and "preconditions" in stage_ops(s, CONSTS, set())[1]


def test_field_mapper_has_no_op_and_says_why():
    s = Stage("F", "FieldMapperDProcessor", "", "", "processor", ["i"], ["o"], conf={})
    ops, why = stage_ops(s, CONSTS, set())
    assert ops == [] and "every field" in why


def test_keep_remover_keeps_carried_attribute_columns_and_all_field_dedup_is_refused_while_attributes_ride():
    keep = Stage("K", "FieldFilterDProcessor", "", "", "processor", ["i"], ["o"], conf={"filterOperation": "KEEP", "fields": ["/a"]})
    assert stage_ops(keep, {}, {"t"})[0] == [{"op": "select", "columns": ["a", "__attr_t"]}]
    assert stage_ops(keep, {}, None)[0] == [{"op": "select", "columns": ["a"]}]
    dd = Stage("D", "DeDupDProcessor", "", "", "processor", ["i"], ["o"], conf={"compareFields": "ALL_FIELDS"})
    assert stage_ops(dd, {}, {"t"})[0] == [] and stage_ops(dd, {}, set())[0]


def test_plan_on_the_fixtures_maps_two_of_the_thirteen_expression_stages(fix):
    """Fixture result: of the 13 Expression Evaluator / Field Mapper / Selector stages, only ExpressionEvaluator_03 and _04 of 'AWS Marketplace Data' map (both write a
    constant header attribute; _04 also has substring field expressions). The others read origin/event attributes, have event-type preconditions, or are Field Mappers."""
    est = load(fix)
    mapped, total = [], 0
    for t, p in est.pipelines.items():
        consts = {k: v for k, v in p.constants.items() if k not in p.secret_constants}
        attrs: set = set()
        for s in p.topo():
            if s.cls in ("ExpressionDProcessor", "FieldMapperDProcessor", "SelectorDProcessor"):
                total += 1
                if stage_ops(s, consts, attrs)[0]:
                    mapped.append((t, s.instance))
    assert total == 13
    assert mapped == [("AWS Marketplace Data", "ExpressionEvaluator_03"), ("AWS Marketplace Data", "ExpressionEvaluator_04")]
    assert "drop" in [o["op"] for o in plan(est.pipelines["AWS Marketplace Data"])["ops"]]          # the attribute column is dropped before any sink


def test_dataframe_route_runs_an_expression_evaluator_with_a_header_attribute_and_drops_the_attribute_column(tmp_path):
    """sdc_frame end to end: header attribute carried as __attr_k, kept through a KEEP remover, dropped before the sink; executed with the installed component."""
    _apply()
    import importlib
    import json
    import sys

    import dagster as dg
    from test_dataframe_route import _est

    from streamsets_to_dagster.convert import convert, write_project
    out = tmp_path / "o"
    out.mkdir()
    est = _est(out, mid=[("ExpressionDProcessor", {"expressionProcessorConfigs": [{"fieldToSet": "/up", "expression": "${str:toUpper(record:value('/name'))}"}],
                                                   "headerAttributeConfigs": [{"attributeToSet": "k", "headerAttributeExpression": "const"}]}),
                         ("FieldFilterDProcessor", {"filterOperation": "KEEP", "fields": ["/id", "/up"]})])
    proj = tmp_path / "proj"
    write_project(convert(est, "ss_wire_e2e", dataframe_route=True), proj, "ss_wire_e2e")
    sys.path.insert(0, str(proj / "src"))
    try:
        defs = importlib.import_module("ss_wire_e2e.definitions").defs()
        assert dg.materialize(list(defs.assets), raise_on_error=False).success
    finally:
        sys.path.remove(str(proj / "src"))
        for m in [m for m in sys.modules if m.startswith("ss_wire_e2e")]:
            del sys.modules[m]
    assert [json.loads(x) for x in (out / "out.jsonl").read_text().splitlines()] == [{"id": 1, "up": "A"}, {"id": 2, "up": "B"}, {"id": 2, "up": "B"}]
