"""Fifth batch: Redshift Lookup and Bulk Load, Binary Router, the Binary pack's Read, and Pipeline Execute with a child chosen at run time. Each conversion
follows from the snap's settings (no undocumented output shape is assumed); what is left open is a TODO in the generated op."""
import json
import os
import subprocess

import pytest

from snaplogic_to_dagster import runtime as sl
from snaplogic_to_dagster.convert import convert_files
from test_convert import REG_PY, _ex, _lit, _slp, _snap, needs_dagster
from test_more_snaps import _RUN, _gen, _writer
from test_registry_adoption import _with_account
from test_registry_resources import _fmt

RS = ("RS", "com-snaplogic-snaps-redshift-redshiftdatabaseaccount")


def _convert(tmp_path, snaps, links, name="p"):
    (tmp_path / f"{name}.slp").write_text(json.dumps(_slp(snaps, links)), encoding="utf-8")
    proj = convert_files([tmp_path / f"{name}.slp"], tmp_path / "out")
    src = (tmp_path / f"out/src/snaplogic_project/defs/{name}/{name}.py").read_text(encoding="utf-8")
    return {o.label: o for o in proj.pipelines[0].outcomes}, src


def test_lookup_sql_quotes_each_part_once():
    assert sl.lookup_sql('"ods"."client"', ['"clientcd"'], ['"data_source_id"']) == 'SELECT "data_source_id" FROM "ods"."client" WHERE "clientcd" = %s'
    assert sl.lookup_sql("ods.portal", ["portalcd", "data_source_id"], []) == 'SELECT * FROM "ods"."portal" WHERE "portalcd" = %s AND "data_source_id" = %s'


def test_redshift_lookup_converts(tmp_path):
    look = _with_account(_snap("l", "redshift-lookup", "Look", {
        "lookupConditions": {"value": [{"column": _lit('"portalcd"'), "value": _ex("$portalcd")}, {"column": _lit('"data_source_id"'), "value": _ex("3")}]},
        "outputFields": {"value": [{"outputField": _lit('"portalid"')}]}, "passThrough": _lit(True), "schemaName": _lit('"ods"'),
        "tableName": _lit('"ods"."portal"')}, ins=("input0",)), *RS)
    st, src = _convert(tmp_path, {"g": _gen("g", [{"portalcd": "x"}]), "l": look}, [("g", "output0", "l", "input0")])
    assert st["Look"].status == "native-with-todo" and any("one parameterized SELECT per input document" in t for t in st["Look"].todos)
    assert "sl.lookup_sql('\"ods\".\"portal\"', ['\"portalcd\"', '\"data_source_id\"'], ['\"portalid\"'])" in src
    assert "execute_query(q, (" in src and "fetch_dicts=True" in src and "pass_through=True" in src


def test_redshift_bulk_load_inserts_and_names_copy_options(tmp_path):
    def bulk(**extra):
        s = {"schemaName": _lit('"dev"'), "tableName": _lit('"dev"."customer"'), "truncate": _lit(False), "maxError": _lit(100), "truncateColumns": _lit(True),
             "invalidChars": _lit(True), "createTable": _lit(False), "vacuumType": _lit("NONE")}
        s.update({k: _lit(v) for k, v in extra.items()})
        return _with_account(_snap("b", "redshift-bulkload", "Bulk", s, ins=("inputRows",), outs=()), *RS)
    st, src = _convert(tmp_path, {"g": _gen("g", [{"id": 1}]), "b": bulk()}, [("g", "output0", "b", "inputRows")])
    assert st["Bulk"].status == "native-with-todo" and "sl.insert_params(schema, table, rows)" in src
    assert not any("COPY options" in t for t in st["Bulk"].todos)        # defaults only: nothing to name
    (tmp_path / "x").mkdir()
    st, _ = _convert(tmp_path / "x", {"g": _gen("g", [{"id": 1}]), "b": bulk(maxError=0)}, [("g", "output0", "b", "inputRows")])
    assert any("COPY options maxError" in t for t in st["Bulk"].todos)
    (tmp_path / "y").mkdir()
    st, _ = _convert(tmp_path / "y", {"g": _gen("g", [{"id": 1}]), "b": bulk(truncate=True)}, [("g", "output0", "b", "inputRows")])
    assert st["Bulk"].status == "stub"


def test_binary_read_settings(tmp_path):
    read = _snap("r", "binary-read", "Read", {"selectedFiles": {"value": [
        {"fileFolder": _lit("Invoice1.pdf"), "wildcardRegex": _lit(None), "includeSubfolders": {"value": False}},
        {"fileFolder": _lit("in/"), "wildcardRegex": _lit("*.csv"), "includeSubfolders": {"value": False}}]}})
    st, src = _convert(tmp_path, {"r": read}, [])
    assert st["Read"].status == "native-with-todo"
    assert "sl.read_url('Invoice1.pdf'" in src and "sl.browse('in/', '*.csv')" in src
    remote = _snap("r", "binary-read", "Read", {"selectedFiles": {"value": [{"fileFolder": _lit("s3:///bucket/prefix/"), "wildcardRegex": _lit("*.csv")}]}})
    (tmp_path / "z").mkdir()
    st, _ = _convert(tmp_path / "z", {"r": remote}, [])
    assert st["Read"].status == "stub" and any("remote folder" in t for t in st["Read"].todos)


def test_run_named_child_fails_naming_an_unconverted_child():
    with pytest.raises(sl.SnapLogicCaveat, match="'nowhere' .* is not converted in this project"):
        sl.run_named_child("no_such_pkg", "../../space/project/nowhere", {}, "parent")


def _router_and_dyn_project(tmp_path):
    d2b = _snap("b", "transform-documenttobinary", "ToBin", {"codec": _lit("DOCUMENT"), "binaryHeaderProps": {"value": [
        {"expression": _ex("$kind"), "targetPath": _lit("$kind")}]}}, ins=("input0",))
    router = _snap("r", "flow-binaryrouter", "BinRoute", {"firstMatch": _lit(True), "routes": {"value": [
        {"expression": _ex("$kind == 'a'"), "outputViewName": {"value": "output0"}}, {"expression": _ex("true"), "outputViewName": {"value": "output1"}}]}},
        ins=("input0",), outs=("output0", "output1"))
    pe = _snap("pe", "flow-pipeexec", "RunChild", {"pipeline": _ex("'../../' + $space + '/proj/child'"), "params": {"value": [
        {"paramName": _lit("n"), "paramValue": _ex("$n")}]}}, ins=("input0",))
    parent = {"g": _gen("g", [{"kind": "a"}, {"kind": "b"}]), "b": d2b, "r": router, "wa": _writer("wa", "out/a.json"), "wb": _writer("wb", "out/b.json"),
              "g2": _gen("g2", [{"space": "shared", "n": "7"}]), "pe": pe, "f": _fmt("f"), "w": _writer("w", "out/child.json")}
    links = [("g", "output0", "b", "input0"), ("b", "output0", "r", "input0"), ("r", "output0", "wa", "input0"), ("r", "output1", "wb", "input0"),
             ("g2", "output0", "pe", "input0"), ("pe", "output0", "f", "input0"), ("f", "output0", "w", "input0")]
    mapper = _snap("m", "transform-datatransform", "Map", {"transformations": {"mappingRoot": {"value": "$"}, "mappingTable": {"value": [
        {"expression": _ex("_n"), "targetPath": {"value": "$got"}}]}}, "passThrough": _lit(False), "nullSafeAccess": _lit(False)}, ins=("input0",))
    child = _slp({"cg": _gen("cg", [{"x": 1}]), "m": mapper}, [("cg", "output0", "m", "input0")], params=[("n", "0")])
    (tmp_path / "parent.slp").write_text(json.dumps(_slp(parent, links)), encoding="utf-8")
    (tmp_path / "child.slp").write_text(json.dumps(child), encoding="utf-8")
    out = tmp_path / "out"
    return out, convert_files([tmp_path / "parent.slp", tmp_path / "child.slp"], out)


def test_binary_router_and_run_time_child_convert(tmp_path):
    out, proj = _router_and_dyn_project(tmp_path)
    st = {o.label: o for r in proj.pipelines for o in r.outcomes}
    assert st["BinRoute"].status == "native-with-todo" and st["RunChild"].status == "native-with-todo"
    assert any("chosen by an expression at run time" in t for t in st["RunChild"].todos)
    index = json.loads((out / "src/snaplogic_project/snaplogic_children.json").read_text(encoding="utf-8"))
    assert index["child"]["slug"] == "child" and index["child"]["known"] == ["n"]


@needs_dagster
def test_binary_router_and_run_time_child_run_on_dagster(tmp_path):
    out, _ = _router_and_dyn_project(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home)}
    p = subprocess.run([str(REG_PY), "-c", _RUN], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600)
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert r["success"], r["fail"]
    assert json.loads((tmp_path / "files/out/a.json").read_text(encoding="utf-8")) == {"kind": "a"}       # the header routes; the stream is written as is
    assert json.loads((tmp_path / "files/out/b.json").read_text(encoding="utf-8")) == {"kind": "b"}
    assert json.loads((tmp_path / "files/out/child.json").read_text(encoding="utf-8")) == [{"got": "7"}]
