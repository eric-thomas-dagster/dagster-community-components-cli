"""JSON Splitter, Multi Join, Conditional, Structural Transform, Head, Group By N, Gate, Document to Binary, Excel Formatter / Parser, and Pipeline Execute of a
child in the export: converted (not stubs), then run on real Dagster (SNAPLOGIC_TEST_PY). Setting keys as in public exports (docs/DESIGN.md)."""
import json
import os
import subprocess

import pytest

from snaplogic_to_dagster.convert import STUB, UNSUPPORTED, convert_files
from test_convert import REG_PY, _ex, _has, _lit, _slp, _snap, needs_dagster
from test_registry_adoption import _with_account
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


def _child_input_project(tmp_path):
    pe = _snap("pe", "flow-pipeexec", "Run", {"pipeline": _ex("_kid"), "params": {"value": []}}, ins=("input0",))      # the child is a parameter's default
    child = {"m": _snap("m", "transform-datatransform", "Map", {"transformations": {"mappingRoot": {"value": "$"}, "mappingTable": {"value": [
        {"expression": {"expression": True, "value": "$d"}, "targetPath": {"value": "$x"}}]}}, "passThrough": _lit(False), "nullSafeAccess": _lit(False)},
        ins=("input0",))}                                                                               # an open input view: fed by the parent in SnapLogic
    parent = {"g": _gen("g", [{"d": 1}, {"d": 2}]), "pe": pe, "f": _fmt("f"), "w": _writer("w", "out/kid.json")}
    (tmp_path / "p.slp").write_text(json.dumps(_slp(parent, [("g", "output0", "pe", "input0"), ("pe", "output0", "f", "input0"), ("f", "output0", "w", "input0")],
                                                    params=[("kid", "c")])), encoding="utf-8")
    (tmp_path / "c.slp").write_text(json.dumps(_slp(child, [])), encoding="utf-8")
    out = tmp_path / "out"
    return out, convert_files([tmp_path / "p.slp", tmp_path / "c.slp"], out)


def test_pipeline_execute_feeds_the_childs_open_input_view(tmp_path):
    out, proj = _child_input_project(tmp_path)
    o = next(o for r in proj.pipelines for o in r.outcomes if o.label == "Run")
    assert o.status == "native-with-todo" and any("parameter 'kid'" in t for t in o.todos) and any("open input view" in t for t in o.todos)
    assert "sl.child_input()" in (out / "src/snaplogic_project/defs/c/c.py").read_text(encoding="utf-8")


@needs_dagster
def test_pipeline_execute_feeds_the_childs_open_input_view_runs(tmp_path):
    out, _ = _child_input_project(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home)}
    p = subprocess.run([str(REG_PY), "-c", _RUN], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert r["success"], r["fail"]
    assert json.loads((tmp_path / "files/out/kid.json").read_text(encoding="utf-8")) == [
        {"x": 1, "original": {"d": 1}}, {"x": 2, "original": {"d": 2}}]                                # one child run per parent document, which comes back under original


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
    p = subprocess.run([str(REG_PY), "-c", _RUN], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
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


# ---- second batch: Sort, Aggregate, Group By Fields, Binary to Document, Exit, Delete, Directory Browser, splitter path forms, Pipeline Execute per document
def _batch2(tmp_path):
    files = tmp_path / "files"
    (files / "in").mkdir(parents=True)
    for n in ("a.csv", "b.csv", "c.txt"):
        (files / "in" / n).write_text("x", encoding="utf-8")
    emp = [{"dept": "b", "sal": 2}, {"dept": "a", "sal": 5}, {"dept": "b", "sal": 3}, {"dept": None, "sal": 1}]
    mapping = {"mappingRoot": {"value": "$"}, "mappingTable": {"value": [
        {"expression": {"expression": True, "value": "_n"}, "targetPath": {"value": "$n"}},
        {"expression": {"expression": True, "value": "_tag + '!'"}, "targetPath": {"value": "$tag"}}]}}
    p = {
        "g": _gen("g", emp),
        "so": _snap("so", "transform-sort", "Sort", {"sortPaths": {"value": [{"sortPath": {"value": "$dept"}, "sortOrderInd": {"value": "ascending"}},
                                                                            {"sortPath": {"value": "$sal"}, "sortOrderInd": {"value": "descending"}}]},
                                                    "nullGreater": _lit(True)}, ins=("input0",)),
        "f1": _fmt("f1"), "w1": _writer("w1", "out/sorted.json"),
        "ag": _snap("ag", "transform-aggregate", "Agg", {"groupByFields": {"value": [{"fieldName": {"value": "dept"}, "fieldPath": {"expression": True, "value": "$dept"}}]},
                                                       "aggregateFields": {"value": [{"field": {"expression": True, "value": "$sal"}, "function": {"value": "SUM"}, "resultField": {"value": "total"}},
                                                                                     {"field": {"expression": True, "value": "$sal"}, "function": {"value": "COUNT"}, "resultField": {"value": "n"}}]},
                                                       "integerMode": _lit(True)}, ins=("input0",)),
        "f2": _fmt("f2"), "w2": _writer("w2", "out/agg.json"),
        "gf": _snap("gf", "transform-groupbyfields", "GroupF", {"fields": {"value": [{"field": {"value": "$dept"}}]}, "targetField": _lit("rows")}, ins=("input0",)),
        "f3": _fmt("f3"), "w3": _writer("w3", "out/gf.json"),
        "ex": _snap("ex", "flow-exit", "Exit", {"KeyThresholdLimit": _lit(10), "KeyErrorMsg": _lit("too many")}, ins=("input0",), outs=()),
        "dc": {**_snap("dc", "x", "Consume", {}, ins=("input0",), outs=()), "class_id": "com-snaplogic-docconsumer"},     # its real class id has no "snaps-"
        "db": _snap("db", "binary-directorybrowser", "Browse", {"Directory": _lit("in"), "Filter": _lit("*.csv"), "ignoreEmptyResult": _lit(True)}),
        "fd": _snap("fd", "binary-delete", "Delete", {"filePath": _ex("$Path"), "deleteAction": _lit("ERROR if file not found")}, ins=("input0",)),
        "f4": _fmt("f4"), "w4": _writer("w4", "out/deleted.json"),
        "rd": _snap("rd", "binary-simpleread", "Read", {"filePath": _lit("in/c.txt")}),
        "bd": _snap("bd", "transform-binarytodocument", "BinDoc", {"codec": _lit("ENCODE_BASE64")}, ins=("input0",)),
        "f5": _fmt("f5"), "w5": _writer("w5", "out/bin.json"),
        "g2": _gen("g2", [{"o": {"items": [{"k": 1}, {"k": 2}]}}]),
        "sp": _snap("sp", "transform-jsonsplitter", "Split", {"path": _lit('jsonPath($, "o.items[*]")')}, ins=("input0",)),
        "f6": _fmt("f6"), "w6": _writer("w6", "out/split.json"),
        "g3": _gen("g3", [{"d": 1}, {"d": 2}]),
        "pe": _snap("pe", "flow-pipeexec", "Run child", {"pipeline": _lit("kid"), "params": {"value": [{"paramName": {"value": "n"}, "paramValue": _ex("$d")},
                                                                                                         {"paramName": {"value": "tag"}, "paramValue": _lit("t")}]}}, ins=("input0",)),
        "f7": _fmt("f7"), "w7": _writer("w7", "out/child.json"),
    }
    links = [("g", "output0", "so", "input0"), ("so", "output0", "f1", "input0"), ("f1", "output0", "w1", "input0"),
             ("g", "output0", "ag", "input0"), ("ag", "output0", "f2", "input0"), ("f2", "output0", "w2", "input0"),
             ("g", "output0", "gf", "input0"), ("gf", "output0", "f3", "input0"), ("f3", "output0", "w3", "input0"),
             ("g", "output0", "ex", "input0"), ("g", "output0", "dc", "input0"),
             ("db", "output0", "fd", "input0"), ("fd", "output0", "f4", "input0"), ("f4", "output0", "w4", "input0"),
             ("rd", "output0", "bd", "input0"), ("bd", "output0", "f5", "input0"), ("f5", "output0", "w5", "input0"),
             ("g2", "output0", "sp", "input0"), ("sp", "output0", "f6", "input0"), ("f6", "output0", "w6", "input0"),
             ("g3", "output0", "pe", "input0"), ("pe", "output0", "f7", "input0"), ("f7", "output0", "w7", "input0")]
    kid = {"g": _gen("g", [{"base": 1}]),
           "m": _snap("m", "transform-datatransform", "Map", {"transformations": mapping, "passThrough": _lit(True), "nullSafeAccess": _lit(False)}, ins=("input0",))}
    (tmp_path / "p.slp").write_text(json.dumps(_slp(p, links)), encoding="utf-8")
    (tmp_path / "kid.slp").write_text(json.dumps(_slp(kid, [("g", "output0", "m", "input0")], params=[("n", "0"), ("tag", "x")])), encoding="utf-8")
    out = tmp_path / "out"
    return out, convert_files([tmp_path / "p.slp", tmp_path / "kid.slp"], out)


def test_second_batch_is_converted(tmp_path):
    _, proj = _batch2(tmp_path)
    by = {o.label: o for r in proj.pipelines for o in r.outcomes}
    for label in ("Sort", "Agg", "GroupF", "Exit", "Consume", "Browse", "Delete", "BinDoc", "Split", "Run child"):
        assert by[label].status not in (STUB, UNSUPPORTED), (label, by[label].todos)
    assert any("runs in-process once per input document" in t for t in by["Run child"].todos)


@needs_dagster
def test_second_batch_runs(tmp_path):
    out, _ = _batch2(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home)}
    p = subprocess.run([str(REG_PY), "-c", _RUN], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert r["success"], r["fail"]
    f = tmp_path / "files"

    def read(n):
        return json.loads((f / "out" / n).read_text(encoding="utf-8"))
    assert read("sorted.json") == [{"dept": "a", "sal": 5}, {"dept": "b", "sal": 3}, {"dept": "b", "sal": 2}, {"dept": None, "sal": 1}]
    assert read("agg.json") == [{"dept": "b", "total": 5, "n": 2}, {"dept": "a", "total": 5, "n": 1}, {"dept": None, "total": 1, "n": 1}]
    assert [(g["groupBy"], len(g["rows"])) for g in read("gf.json")] == [({"dept": "b"}, 2), ({"dept": "a"}, 1), ({"dept": None}, 1)]
    assert sorted(d["Name"] for d in read("deleted.json")) == ["a.csv", "b.csv"]
    assert sorted(x.name for x in (f / "in").iterdir()) == ["c.txt"]           # Directory Browser + File Delete removed the two .csv files
    assert read("bin.json") == [{"content": "eA=="}]
    assert read("split.json") == [{"k": 1}, {"k": 2}]
    # the child ran once per parent document with that document's parameters; its open output view came back
    assert read("child.json") == [{"base": 1, "n": n, "tag": "t!", "original": {"d": int(n)}} for n in ("1", "2")]


def test_email_sender_and_sql_server_execute_delete_are_converted(tmp_path):
    smtp = ("Mail", "com-snaplogic-snaps-email-smtpaccount")
    ms = ("MSSQL", "com-snaplogic-snap-api-sql-accounts-sqlserverdatabaseaccount")
    snaps = {"g": _gen("g", [{"id": 7}]),
             "m": _with_account(_snap("m", "email-emailsender", "Mail", {"to": _lit("a@x.test, b@x.test"), "subject": _ex("'Run ' + $id"), "body": _lit("done"),
                                                                       "from": _lit("etl@x.test"), "emailType": _lit("Plain text"), "attachments": {"value": []}},
                                      ins=("input0",), outs=()), *smtp),
             "x": _with_account(_snap("x", "sqlserver-execute", "Exec", {"sqlStatement": _ex("'UPDATE t SET a = 1 WHERE id = ' + $id"), "passThrough": _lit(True)},
                                      ins=("input0",), outs=()), *ms),
             "d": _with_account(_snap("d", "sqlserver-delete", "Del", {"schemaName": _lit("dbo"), "tableName": _lit("t"), "deleteCondition": _ex("'id = ' + $id")},
                                      ins=("input0",), outs=()), *ms)}
    links = [("g", "output0", "m", "input0"), ("g", "output0", "x", "input0"), ("g", "output0", "d", "input0")]
    (tmp_path / "p.slp").write_text(json.dumps(_slp(snaps, links)), encoding="utf-8")
    out = tmp_path / "out"
    proj = convert_files([tmp_path / "p.slp"], out)
    st = {o.label: o.status for o in proj.pipelines[0].outcomes}
    assert st["Mail"] == st["Exec"] == st["Del"] == "native-with-todo", st
    src = (out / "src/snaplogic_project/defs/p/p.py").read_text(encoding="utf-8")
    assert "smtp.send_email(to=" in src and "sl.sa_execute(" in src and "sl.delete_sql('dbo', 't'," in src
    res = {d.name for d in (out / "src/snaplogic_project/defs/resources").iterdir()}
    assert {"sl_smtp_mail", "sl_mssql_mssql"} <= res
    assert "SMTPResourceComponent" in (out / "src/snaplogic_project/defs/resources/sl_smtp_mail/defs.yaml").read_text(encoding="utf-8")
    from snaplogic_to_dagster import runtime as sl
    assert sl.addresses("a@x.test, b@x.test") == ["a@x.test", "b@x.test"] and sl.addresses(None) is None
