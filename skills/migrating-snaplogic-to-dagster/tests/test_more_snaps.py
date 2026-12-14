"""JSON Splitter, Multi Join, Conditional, Structural Transform, Head, Group By N, Gate, Document to Binary, Excel Formatter / Parser, and Pipeline Execute of a
child in the export: converted (not stubs), then run on real Dagster (SNAPLOGIC_TEST_PY). Setting keys as in public exports (docs/DESIGN.md)."""
import json
import os
import subprocess

import pytest

from snaplogic_to_dagster.convert import STUB, UNSUPPORTED, convert_files
from test_convert import REG_PY, _ex, _has, _lit, _slp, _snap, needs_dagster
from test_registry_resources import _fmt


def _gen(iid, docs):
    return _snap(iid, "transform-jsongenerator", "Gen " + iid, {"editable_content": _lit(json.dumps(docs)), "arrayElementsAsDocuments": _lit(True)})


def _writer(iid, path):
    return _snap(iid, "binary-write", "Write " + iid, {"filename": _lit(path), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)}, ins=("input0",), outs=())


def _project(tmp_path, excel=True):
    orders = [{"order": 1, "cust": "x", "items": [{"sku": "a", "qty": 1}, {"sku": "b", "qty": 2}]}, {"order": 2, "cust": "y", "items": [{"sku": "c", "qty": 5}]}]
    join = _snap("j", "transform-multijoin", "Join", {"joinType": _lit("Inner"), "joinPaths": {"value": [
        {"leftPath": _ex("$cust"), "rightInputView": _lit("customers"), "rightPath": _ex("$cust")}]}, "noMatchData": _lit(False)}, ins=("input0", "input1"))
    join["property_map"]["input"]["input1"] = {"label": {"value": "customers"}}
    p1 = {
        "g": _gen("g", orders),
        "sp": _snap("sp", "transform-jsonsplitter", "Split", {"path": _lit("$items"), "includePaths": {"value": [{"includePath": {"value": "$order"}},
                                                                                                                {"includePath": {"value": "$cust"}}]}}, ins=("input0",)),
        "c": _gen("c", [{"cust": "x", "name": "X"}]),
        "j": join,
        "cd": _snap("cd", "transform-conditional", "Cond", {"evaluateAll": _lit(False), "conditionalTable": {"value": [
            {"conditionalExpression": _ex("$qty > 1"), "targetPath": _lit("$big"), "returnValue": _ex("true")}]},
            "defaultValueTable": {"value": {"defaultValue": _ex("false"), "defaultValuePath": _lit("$big")}}}, ins=("input0",)),
        "st": _snap("st", "transform-structuraltransform", "Struct", {"passThrough": _lit("None - new map"), "mappingTable": {"value": [
            {"sourcePath": _lit("$sku"), "targetPath": _lit("$sku"), "operation": _lit("copy")},
            {"sourcePath": _lit("$big"), "targetPath": _lit("$big"), "operation": _lit("copy")},
            {"sourcePath": _lit("$name"), "targetPath": _lit("$customer"), "operation": _lit("move")}]}}, ins=("input0",)),
        "h": _snap("h", "flow-head", "Head", {"numberOfDocs": _lit(1), "offset": _lit(1)}, ins=("input0",)),
        "gb": _snap("gb", "transform-groupbyn", "Group", {"groupSize": _lit(0), "minGroupSize": _lit(1), "targetField": _lit("group")}, ins=("input0",)),
        "f": _fmt("f"), "w": _writer("w", "out/groups.json"),
        "c2": _gen("c2", [{"z": 1}]),
        "gt": _snap("gt", "flow-gate", "Gate", {"outputDocContent": _lit("All input documents"), "ignoreEmptyStream": _lit(False)}, ins=("input0", "input101")),
        "f2": _fmt("f2"), "w2": _writer("w2", "out/gate.json"),
        "d": _gen("d", [{"k": "v"}]),
        "db": _snap("db", "transform-documenttobinary", "ToBin", {"codec": _lit("DOCUMENT"), "binaryHeaderProps": {"value": []}}, ins=("input0",)),
        "w3": _writer("w3", "out/doc.json"),
        "pe": _snap("pe", "flow-pipeexec", "Run child", {"pipeline": _lit("p3"), "params": {"value": []}}, outs=()),
    }
    links = [("g", "output0", "sp", "input0"), ("sp", "output0", "j", "input0"), ("c", "output0", "j", "input1"), ("j", "output0", "cd", "input0"),
             ("cd", "output0", "st", "input0"), ("st", "output0", "h", "input0"), ("h", "output0", "gb", "input0"), ("gb", "output0", "f", "input0"),
             ("f", "output0", "w", "input0"), ("c", "output0", "gt", "input0"), ("c2", "output0", "gt", "input101"), ("gt", "output0", "f2", "input0"),
             ("f2", "output0", "w2", "input0"), ("d", "output0", "db", "input0"), ("db", "output0", "w3", "input0")]
    if excel:
        p1.update({"x": _gen("x", [{"a": "1", "b": "x"}]), "xf": _snap("xf", "transform-excelformatter", "XF", {"writeHeaderProp": _lit(True), "convertNumericString": _lit(True),
                                                                                                               "sheetNameProp": _lit("S")}, ins=("input0",)),
                   "w4": _writer("w4", "out/x.xlsx")})
        links += [("x", "output0", "xf", "input0"), ("xf", "output0", "w4", "input0")]
    pipes = [("p1", p1, links)]
    if excel:
        pipes.append(("p2", {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("out/x.xlsx")}),
                             "xp": _snap("xp", "transform-excelparser", "XP", {"sheetIndexOrNameProp": _lit("0"), "containsHeaderProp": _lit(True), "headerRowProp": _lit(1)}, ins=("input0",)),
                             "f": _fmt("f"), "w": _writer("w", "out/x.json")},
                      [("r", "output0", "xp", "input0"), ("xp", "output0", "f", "input0"), ("f", "output0", "w", "input0")]))
    pipes.append(("p3", {"g": _gen("g", [{"child": True}]), "f": _fmt("f"), "w": _writer("w", "out/child.json")}, [("g", "output0", "f", "input0"), ("f", "output0", "w", "input0")]))
    files = []
    for name, snaps, ls in pipes:
        (tmp_path / f"{name}.slp").write_text(json.dumps(_slp(snaps, ls)), encoding="utf-8")
        files.append(tmp_path / f"{name}.slp")
    out = tmp_path / "out"
    return out, convert_files(files, out)


def test_the_new_snaps_are_converted_not_stubs(tmp_path):
    out, proj = _project(tmp_path)
    by = {o.label: o for r in proj.pipelines for o in r.outcomes}
    for label in ("Split", "Join", "Cond", "Struct", "Head", "Group", "Gate", "ToBin", "XF", "XP", "Run child"):
        assert by[label].status not in (STUB, UNSUPPORTED), (label, by[label].todos)
    assert by["Head"].status == "native"
    src = (out / "src/snaplogic_project/defs/p3/p3.py").read_text(encoding="utf-8")
    assert "dg.AssetIn(key=['p1'], dagster_type=dg.Nothing)" in src                 # the child runs after the parent that executes it
    assert (out / "src/snaplogic_project/defs/p3/automation/defs.yaml").exists() and not (out / "src/snaplogic_project/defs/p3/schedule").exists()
    assert "openpyxl" in (out / "pyproject.toml").read_text(encoding="utf-8")


def test_pipeline_execute_with_parameters_of_a_child_in_the_export_stays_a_stub(tmp_path):
    pe = _snap("pe", "flow-pipeexec", "Run", {"pipeline": _lit("c"), "params": {"value": [{"paramName": {"value": "d"}, "paramValue": _ex("$d")}]}}, ins=("input0",), outs=())
    for name, snaps, ls in (("p", {"g": _gen("g", [{"d": 1}]), "pe": pe}, [("g", "output0", "pe", "input0")]), ("c", {"g": _gen("g", [{}])}, [])):
        (tmp_path / f"{name}.slp").write_text(json.dumps(_slp(snaps, ls)), encoding="utf-8")
    proj = convert_files([tmp_path / "p.slp", tmp_path / "c.slp"], tmp_path / "out")
    o = next(o for r in proj.pipelines for o in r.outcomes if o.label == "Run")
    assert o.status == STUB and any("once per input document" in t for t in o.todos)


_RUN = '''
import json, warnings
warnings.filterwarnings("ignore")
import dagster as dg
from snaplogic_project.definitions import defs
d = defs()
r = d.resolve_implicit_global_asset_job_def().execute_in_process(raise_on_error=False)
print("RESULT" + json.dumps({"success": r.success, "fail": [str(e.event_specific_data)[-1500:] for e in r.all_events if e.is_failure]}))
'''


@needs_dagster
def test_project_with_the_new_snaps_runs(tmp_path):
    excel = _has("openpyxl")
    out, _ = _project(tmp_path, excel)
    home = tmp_path / "home"
    home.mkdir()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home)}
    p = subprocess.run([str(REG_PY), "-c", _RUN], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600)
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert r["success"], r["fail"]
    f = tmp_path / "files/out"

    def read(n):
        return json.loads((f / n).read_text(encoding="utf-8"))
    # split (3 items, order and cust copied in) -> inner join on cust with the customers (x only) -> Cond big -> Struct new map -> Head offset 1 -> one group
    assert read("groups.json") == [{"group": [{"sku": "b", "big": True, "customer": "X"}]}]
    assert read("gate.json") == [{"input0": [{"cust": "x", "name": "X"}], "input101": [{"z": 1}]}]
    assert read("doc.json") == {"k": "v"}
    assert read("child.json") == [{"child": True}]
    if excel:
        assert read("x.json") == [{"a": 1, "b": "x"}]
    else:
        pytest.skip("openpyxl not installed in SNAPLOGIC_TEST_PY: Excel part not run")
