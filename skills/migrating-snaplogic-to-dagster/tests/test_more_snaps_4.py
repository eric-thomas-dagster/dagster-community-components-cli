"""Fourth batch: JSON Splitter Include scalar parents and a [*] in the middle of the path, Group By N, Pipeline Loop. Behaviour follows the SnapLogic docs'
examples (docs.snaplogic.com Snap pages for JSON Splitter, Group By N and PipeLoop); what the docs leave open is a TODO in the generated op."""
import json
import os
import subprocess

from snaplogic_to_dagster import runtime as sl
from snaplogic_to_dagster.convert import convert_files
from test_convert import REG_PY, _ex, _lit, _slp, _snap, needs_dagster
from test_more_snaps import _RUN, _gen, _writer
from test_registry_resources import _fmt


def test_splitter_scalar_parents_and_nested_path():
    # the documented root case: a scalar beside the list is copied into each element
    doc = {"id": 111, "add 1 data": [{"a": 1, "b": 2}, {"a": 3, "b": 4}], "obj": {"x": 1}}
    assert sl.split([doc], ["add 1 data"], [], False, parents=True) == [{"id": 111, "a": 1, "b": 2}, {"id": 111, "a": 3, "b": 4}]
    # nested ancestors: scalars on every level, objects and lists left out, the element winning a clash
    deep = {"id": 1, "o": {"n": "parent", "k": "v", "l": [{"n": "el"}], "z": [1]}}
    assert sl.split([deep], ["o", "l"], [], True, parents=True) == [{"id": 1, "k": "v", "n": "el"}]
    # the documented nested example: $orders[*].orderlines gives one document per order line with the order's and the root's scalars
    orders = {"customer": "ACME", "city": "san mateo", "orders": [{"ordernumber": "01", "orderdate": "20131122", "orderlines": [{"prod": "p1", "price": "23"},
                                                                                                                              {"prod": "p2", "price": "10"}]}]}
    got = sl.split_nested([orders], ["orders"], ["orderlines"], [], False, True)
    assert got == [{"customer": "ACME", "city": "san mateo", "ordernumber": "01", "orderdate": "20131122", "prod": "p1", "price": "23"},
                   {"customer": "ACME", "city": "san mateo", "ordernumber": "01", "orderdate": "20131122", "prod": "p2", "price": "10"}]
    assert sl.split_nested([{"batch": [{"metadata": {"m": 1}}, {"metadata": {"m": 2}}]}], ["batch"], ["metadata"], [], False, False) == [{"m": 1}, {"m": 2}]


def test_group_by_n():
    docs = [{"i": k} for k in range(5)]
    assert sl.group_n(docs, 2, ["group"]) == [{"group": docs[0:2]}, {"group": docs[2:4]}, {"group": docs[4:]}]      # the last partial group is emitted
    assert sl.group_n(docs, 0, ["g", "all"]) == [{"g": {"all": docs}}]                                                 # 0: everything in one group
    assert sl.group_n([], 3, ["group"]) == []


def _loop_project(tmp_path):
    loop = _snap("lp", "flow-pipeloop", "Loop", {"pipeline": _lit("child"), "params": {"value": []}, "loopOptions": {
        "iterationLimit": {"value": 3, "expression": False}, "debugIterationOutput": {"value": True}, "stopCondition": {"expression": True, "value": "$num > 3"}},
        "executionOptions": {"executeOn": {"value": "LOCAL_NODE"}}}, ins=("input0",))
    parent = {"g": _gen("g", [{"num": 1}, {"num": 5}]), "lp": loop, "f": _fmt("f"), "w": _writer("w", "out/loop.json"),
              "g2": _gen("g2", [{"a": 1}, {"a": 2}, {"a": 3}]),
              "gn": _snap("gn", "grouper", "GroupN", {"group_size": _lit(2), "target_field": _lit("group")}, ins=("input0",)),
              "f2": _fmt("f2"), "w2": _writer("w2", "out/groups.json")}
    child = {"m": _snap("m", "transform-datatransform", "Map", {"transformations": {"mappingRoot": {"value": "$"}, "mappingTable": {"value": [
        {"expression": {"expression": True, "value": "$num"}, "targetPath": {"value": "$num"}}]}}, "passThrough": _lit(False), "nullSafeAccess": _lit(False)},
        ins=("input0",))}
    (tmp_path / "parent.slp").write_text(json.dumps(_slp(parent, [("g", "output0", "lp", "input0"), ("lp", "output0", "f", "input0"), ("f", "output0", "w", "input0"),
                                                                  ("g2", "output0", "gn", "input0"), ("gn", "output0", "f2", "input0"),
                                                                  ("f2", "output0", "w2", "input0")])), encoding="utf-8")
    (tmp_path / "child.slp").write_text(json.dumps(_slp(child, [])), encoding="utf-8")
    out = tmp_path / "out"
    return out, convert_files([tmp_path / "parent.slp", tmp_path / "child.slp"], out)


def test_pipeline_loop_and_group_by_n_convert(tmp_path):
    _, proj = _loop_project(tmp_path)
    st = {o.label: o for r in proj.pipelines for o in r.outcomes}
    assert st["Loop"].status == "native-with-todo" and any("up to 3 times" in t for t in st["Loop"].todos)
    assert st["GroupN"].status == "native-with-todo"
    # the loop's child is not in the export: a stub that says why
    p = {"lp": _snap("lp", "flow-pipeloop", "Loop", {"pipeline": _lit("elsewhere"), "loopOptions": {"iterationLimit": {"value": 2}}}, ins=("input0",))}
    (tmp_path / "x.slp").write_text(json.dumps(_slp(p, [])), encoding="utf-8")
    o = convert_files([tmp_path / "x.slp"], tmp_path / "o2").pipelines[0].outcomes[0]
    assert o.status == "stub" and any("not in this export" in t for t in o.todos)


def test_splitter_settings_convert(tmp_path):
    snaps = {"g": _gen("g", [{"id": 1, "orders": [{"n": "01", "lines": [{"p": "a"}]}]}]),
             "s": _snap("s", "transform-jsonsplitter", "Split", {"path": _lit("$orders[*].lines"), "includeParents": _lit(True), "includePaths": {"value": []},
                                                                "nullSafeAccess": _lit(True)}, ins=("input0",))}
    (tmp_path / "p.slp").write_text(json.dumps(_slp(snaps, [("g", "output0", "s", "input0")])), encoding="utf-8")
    proj = convert_files([tmp_path / "p.slp"], tmp_path / "out")
    o = next(o for o in proj.pipelines[0].outcomes if o.label == "Split")
    assert o.status == "native-with-todo" and any("Include scalar parents" in t for t in o.todos)
    assert "sl.split_nested(" in (tmp_path / "out/src/snaplogic_project/defs/p/p.py").read_text(encoding="utf-8")


@needs_dagster
def test_pipeline_loop_runs_on_dagster(tmp_path):
    out, _ = _loop_project(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home)}
    p = subprocess.run([str(REG_PY), "-c", _RUN], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert r["success"], r["fail"]
    got = json.loads((tmp_path / "files/out/loop.json").read_text(encoding="utf-8"))
    # num 1 never meets $num > 3: the loop stops at its limit of 3; num 5 meets it after the first iteration
    assert [d["num"] for d in got] == [1, 5]
    assert [len(d["_iteration_documents"]) for d in got] == [3, 1]
    assert [i["stop_condition_evaluation"] for i in got[0]["_iteration_documents"]] == [False, False, False] and got[1]["_iteration_documents"][0]["stop_condition_evaluation"]
    assert json.loads((tmp_path / "files/out/groups.json").read_text(encoding="utf-8")) == [{"group": [{"a": 1}, {"a": 2}]}, {"group": [{"a": 3}]}]
