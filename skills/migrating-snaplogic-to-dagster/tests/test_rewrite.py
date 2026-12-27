"""The rewrite route: `analyze` (facts-only spec per pipeline + ESTATE.md), `prompt`, and `accept` (gates). Synthetic pipelines only (hand-written, not SnapLogic exports).

The gate tests that load a project need a Python with dagster (SNAPLOGIC_TEST_PY, as in test_convert.py) and are skipped without one; the header and stub gates are also
tested without dagster.
"""
import json
import shutil
import os
import textwrap
from pathlib import Path

from click.testing import CliRunner

from snaplogic_to_dagster.cli import main
from snaplogic_to_dagster.rewrite.accept import Ctx, g_complete, g_secrets, g_stubs, record
from snaplogic_to_dagster.rewrite.introspect import dg_command
from test_convert import REG_PY, _ex, _lit, _slp, _snap, needs_dagster


def _parent() -> dict:
    snaps = {
        "a": _snap("a", "transform-jsongenerator", "Gen", {"editable_content": _lit('[{"n": 1}]')}),
        "b": _snap("b", "transform-datatransform", "Map", {"transformations": {"mappingRoot": {"value": "$"}, "mappingTable": {"value": [
            {"expression": {"expression": True, "value": "$n * 2"}, "targetPath": {"value": "$m"}}]}}, "passThrough": _lit(False)}, ins=("input0",)),
        "c": _snap("c", "binary-write", "Write", {"filename": _ex('"out_" + _day + ".json"'), "fileAction": _lit("OVERWRITE")}, ins=("input0",), outs=()),
        "d": _snap("d", "flow-pipeexec", "Run child", {"pipeline": _lit("child")}),
        "e": _snap("e", "flow-pipeexec", "Run chosen", {"pipeline": _ex("$target")}),
        "f": _snap("f", "script-script", "Script", {"scriptLanguage": _lit("javascript"), "password": _lit("hunter2-not-real")}, ins=("input0",)),
    }
    snaps["c"]["property_map"]["account"] = {"account_ref": {"value": {"label": {"value": "files"}, "ref_class_id": {"value": "com-snaplogic-snaps-binary-awsaccount"}}}}
    doc = _slp(snaps, [("a", "output0", "b", "input0"), ("b", "output0", "c", "input0")], [("day", "2025-01-01")])
    doc["property_map"]["info"]["label"]["value"] = "parent"
    doc["property_map"]["settings"]["error_pipeline"] = {"value": "/org/space/proj/child"}
    return doc


def _child() -> dict:
    snaps = {"x": _snap("x", "transform-jsongenerator", "Gen2", {"editable_content": _lit("[]")})}
    snaps["x"]["property_map"]["account"] = {"account_ref": {"value": {"label": {"value": "files"}, "ref_class_id": {"value": "com-snaplogic-snaps-binary-awsaccount"}}}}
    doc = _slp(snaps, [])
    doc["property_map"]["info"]["label"]["value"] = "child"
    return doc


def _analyze(tmp_path) -> tuple[Path, dict]:
    src = tmp_path / "exports"
    src.mkdir()
    (src / "parent.slp").write_text(json.dumps(_parent()), encoding="utf-8")
    (src / "child.slp").write_text(json.dumps(_child()), encoding="utf-8")
    conv = tmp_path / "conv"
    r = CliRunner().invoke(main, ["convert", str(src), "--out", str(conv)])
    assert r.exit_code == 0, r.output
    out = tmp_path / "rewrite"
    r = CliRunner().invoke(main, ["analyze", str(src), "--out-dir", str(out), "--manifest", str(conv / "coverage.json")])
    assert r.exit_code == 0, r.output
    return out, json.loads((out / "parent.spec.json").read_text(encoding="utf-8"))


def test_analyze_spec_lists_every_snap_and_the_facts(tmp_path):
    out, spec = _analyze(tmp_path)
    assert {s["id"] for s in spec["snaps"]} == set(_parent()["snap_map"])
    assert [a["id"] for a in spec["accounting"]] == sorted(_parent()["snap_map"]) + ["error_pipeline"]
    by = {s["id"]: s for s in spec["snaps"]}
    # settings verbatim, with expressions marked
    assert by["c"]["settings"]["filename"] == {"value": '"out_" + _day + ".json"', "expression": True}
    assert by["c"]["account"] == {"label": "files", "class": "com-snaplogic-snaps-binary-awsaccount", "expression": False}
    # never a secret value
    assert by["f"]["settings"]["password"]["value"] == "<redacted>" and spec["redacted_values"] == 1
    assert "hunter2" not in (out / "parent.spec.json").read_text(encoding="utf-8") + (out / "parent.spec.md").read_text(encoding="utf-8")
    # what the converter does with each snap today
    assert by["f"]["converter"]["status"] == "unsupported" and by["e"]["converter"]["status"] == "native-with-todo"      # dispatched by name at run time
    assert any("run time" in t for t in by["e"]["converter"]["todos"])
    assert "f" in spec["converter"]["stubbed"] and "e" not in spec["converter"]["stubbed"]
    assert any("Script" in x for x in spec["rewrite_reasons"]) and any("run-time Pipeline Execute" in x for x in spec["rewrite_reasons"])
    # graph, open views, parameters, children, error pipeline
    assert {(l["src"], l["dst"]) for l in spec["links"]} == {("a", "b"), ("b", "c")}
    assert {"snap": "f", "label": "Script", "kind": "input", "view": "input0"} in spec["open_views"]
    assert spec["parameters"][0]["key"] == "day" and spec["parameters"][0]["default"] == "2025-01-01"
    kids = {c["snap"]: c for c in spec["children"]}
    assert kids["d"]["resolved"] == "child" and kids["d"]["in_export"] == "child" and not kids["d"]["runtime"]
    assert kids["e"]["runtime"] and kids["e"]["raw"] == "$target" and kids["e"]["in_export"] is None
    assert spec["error_pipeline"] == {"raw": "/org/space/proj/child", "in_export": "child"}
    md = (out / "parent.spec.md").read_text(encoding="utf-8")
    for iid in _parent()["snap_map"]:
        assert f"`{iid}`" in md
    assert "(expression)" in md
    # the estate relates the pipelines
    est = json.loads((out / "estate.json").read_text(encoding="utf-8"))
    assert est["roots"] == ["parent"]
    assert {(c["parent"], c["class"], c["in_export"]) for c in est["calls"]} >= {("parent", "flow-pipeexec", "child"), ("parent", "error_pipeline", "child")}
    assert est["shared_accounts"] == [{"label": "files", "class": "com-snaplogic-snaps-binary-awsaccount", "pipelines": ["child", "parent"]}]
    assert "Who calls whom" in (out / "ESTATE.md").read_text(encoding="utf-8")
    # the converter's manifest is stamped
    m = json.loads((tmp_path / "conv" / "coverage.json").read_text(encoding="utf-8"))
    assert m["pipelines"]["parent"]["route"] == "converter" and m["pipelines"]["parent"]["rewrite_spec"] == "parent.spec.json"


def test_analyze_is_deterministic(tmp_path):
    out, _ = _analyze(tmp_path)
    first = {f.name: f.read_text(encoding="utf-8") for f in out.iterdir()}
    r = CliRunner().invoke(main, ["analyze", str(tmp_path / "exports"), "--out-dir", str(out)])
    assert r.exit_code == 0
    assert {f.name: f.read_text(encoding="utf-8") for f in out.iterdir()} == first


def test_prompt_names_the_skills_registry_search_and_read_only_converter(tmp_path):
    out, _ = _analyze(tmp_path)
    r = CliRunner().invoke(main, ["prompt", str(out), "--project", "rw", "--package", "rwpkg", "--converter-dir", str(tmp_path / "conv")])
    assert r.exit_code == 0, r.output
    p = (out / "parent.prompt.md").read_text(encoding="utf-8")
    for needle in ("dagster-expert", "dagster-community-components", "dagster-component search", "--json", "read-only reference", "SNAPLOGIC-CAVEAT",
                   "snaplogic-to-dagster accept rewrite/parent.spec.json", "src/rwpkg/defs/parent/"):
        assert needle in p, needle
    e = (out / "ESTATE.prompt.md").read_text(encoding="utf-8")
    assert "dagster-expert" in e and "`parent`" in e and "`child`" in e


# ---------------------------------------------------------------- accept

HEADER = '''"""Rewrite of SnapLogic pipeline `parent`.

- a: folded into `parent_out` (the JSON Generator's literal documents)
- b: folded into `parent_out` (the Mapper's one expression, reimplemented in Python)
- c: replaced by `parent_out`; writes out_<day>.json
- d: replaced by `child_rows`
- e: dropped: no target known; the run-time child is chosen by `$target`, recorded for the owner
- f: replaced by `scripted` (reimplemented)
- error_pipeline: replaced by `on_failure`
"""
'''

BODY = '''
import dagster as dg


@dg.asset
def child_rows() -> list:
    return []


@dg.asset
def parent_out() -> list:
    return [{"m": 2}]


@dg.asset(deps=[parent_out])
def scripted() -> None:
    STUB


@dg.run_failure_sensor
def on_failure(context):
    return None

'''


def _project(tmp_path: Path, header: str = HEADER, stub: str = "return None") -> Path:
    root = tmp_path / "rw"
    unit = root / "src" / "rwpkg" / "defs" / "parent"
    unit.mkdir(parents=True)
    (root / "src" / "rwpkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "rwpkg" / "defs" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "rwpkg" / "definitions.py").write_text(textwrap.dedent('''\
        from pathlib import Path

        import dagster as dg


        @dg.definitions
        def defs():
            return dg.load_from_defs_folder(path_within_project=Path(__file__).parent)
        '''), encoding="utf-8")
    (unit / "__init__.py").write_text(header + BODY.replace("STUB", stub), encoding="utf-8")
    (root / "pyproject.toml").write_text(textwrap.dedent('''\
        [project]
        name = "rwpkg"
        version = "0.1.0"
        dependencies = ["dagster"]

        [build-system]
        requires = ["hatchling"]
        build-backend = "hatchling.build"

        [tool.dg]
        directory_type = "project"

        [tool.dg.project]
        root_module = "rwpkg"
        '''), encoding="utf-8")
    return root


def test_header_and_stub_gates_without_dagster(tmp_path):
    _, spec = _analyze(tmp_path)
    root = _project(tmp_path)
    ctx = Ctx(spec, root, "python", "rwpkg")
    assert g_complete(ctx)["passed"] and g_stubs(ctx)["passed"] and g_secrets(ctx)["passed"]
    root2 = _project(tmp_path / "missing", header=HEADER.replace("- b: folded into `parent_out` (the Mapper's one expression, reimplemented in Python)\n", ""))
    g = g_complete(Ctx(spec, root2, "python", "rwpkg"))
    assert not g["passed"] and "'b'" in g["detail"]
    root3 = _project(tmp_path / "stub", stub="raise RuntimeError('SNAPLOGIC-CAVEAT: script snap not ported')")
    g = g_stubs(Ctx(spec, root3, "python", "rwpkg"))
    assert not g["passed"] and "__init__.py" in g["detail"]
    root4 = _project(tmp_path / "secret", stub='password = "hunter2-not-real"')
    assert not g_secrets(Ctx(spec, root4, "python", "rwpkg"))["passed"]


def test_record_keeps_the_converter_as_fallback():
    m = {"pipelines": {"parent": {"route": "converter"}}}
    ok = [{"gate": "project_loads", "passed": True, "ran": True, "detail": ""}]
    bad = [{"gate": "no_stub_left", "passed": False, "ran": True, "detail": "stub at x.py:3"}]
    record(m, "parent", bad)
    assert m["pipelines"]["parent"]["route"] == "converter" and m["pipelines"]["parent"]["rewrite_attempt"]["failures"] == ["no_stub_left: stub at x.py:3"]
    record(m, "parent", ok)
    assert m["pipelines"]["parent"]["route"] == "rewrite" and "rewrite_attempt" not in m["pipelines"]["parent"] and m["rewrite_passed"] == ["parent"]


def _accept(tmp_path, root):
    return CliRunner().invoke(main, ["accept", str(tmp_path / "rewrite" / "parent.spec.json"), "--project", str(root), "--python", str(REG_PY),
                                     "--manifest", str(tmp_path / "conv" / "coverage.json")])


@needs_dagster
def test_accept_accepts_a_minimal_correct_rewrite(tmp_path):
    _analyze(tmp_path)
    r = _accept(tmp_path, _project(tmp_path))
    assert r.exit_code == 0, r.output
    assert "ACCEPTED" in r.output
    m = json.loads((tmp_path / "conv" / "coverage.json").read_text(encoding="utf-8"))
    p = m["pipelines"]["parent"]
    assert p["route"] == "rewrite" and p["rewrite_gates"]["passed"] and p["rewrite_gates"]["gates"]["project_loads"] == "pass"
    assert m["pipelines"]["child"]["route"] == "converter"
    # `dg check defs` runs whenever dg is installed beside the interpreter (CI installs dagster-dg-cli, so there it must run)
    if dg_command(str(REG_PY)) or os.environ.get("CI"):
        assert p["rewrite_gates"]["gates"]["dg_check_defs"] == "pass", r.output
    g = json.loads((tmp_path / "rewrite" / "parent.gates.json").read_text(encoding="utf-8"))
    assert g["passed"] and {x["gate"] for x in g["results"]} >= {"project_loads", "matches_spec", "completeness", "no_stub_left", "no_secret_values", "no_invented_apis"}


@needs_dagster
def test_accept_rejects_a_leftover_caveat(tmp_path):
    _analyze(tmp_path)
    r = _accept(tmp_path, _project(tmp_path, stub="raise RuntimeError('SNAPLOGIC-CAVEAT: script snap not ported')"))
    assert r.exit_code == 1 and "FAIL  no_stub_left" in r.output
    p = json.loads((tmp_path / "conv" / "coverage.json").read_text(encoding="utf-8"))["pipelines"]["parent"]
    assert p["route"] == "converter" and any(f.startswith("no_stub_left") for f in p["rewrite_attempt"]["failures"])


@needs_dagster
def test_accept_rejects_a_missing_snap_and_a_lost_order(tmp_path):
    _analyze(tmp_path)
    hdr = HEADER.replace("- b: folded into `parent_out` (the Mapper's one expression, reimplemented in Python)\n", "")
    r = _accept(tmp_path, _project(tmp_path, header=hdr))
    assert r.exit_code == 1 and "FAIL  completeness" in r.output and "'b'" in r.output
    # b and c on different assets with no dependency: the link b -> c is lost
    hdr2 = HEADER.replace("- b: folded into `parent_out`", "- b: replaced by `child_rows`")
    r = CliRunner().invoke(main, ["accept", str(tmp_path / "rewrite" / "parent.spec.json"), "--project", str(_project(tmp_path / "order", header=hdr2)),
                                  "--python", str(REG_PY)])
    assert r.exit_code == 1 and "FAIL  matches_spec" in r.output and "order lost" in r.output


@needs_dagster
def test_dg_gate_rejects_a_project_dg_cannot_load(tmp_path):
    """A project without src/<pkg>/definitions.py loads with load_from_defs_folder (project_loads passes) but not with `dg check defs`."""
    if not dg_command(str(REG_PY)):
        import pytest
        pytest.skip("dg is not installed beside SNAPLOGIC_TEST_PY (pip install dagster-dg-cli)")
    _analyze(tmp_path)
    root = _project(tmp_path)
    (root / "src" / "rwpkg" / "definitions.py").unlink()
    r = _accept(tmp_path, root)
    assert r.exit_code == 1 and "FAIL  dg_check_defs" in r.output and "rwpkg.definitions" in r.output
    assert "PASS  project_loads" in r.output


# ---------------------------------------------------------------- equivalence

EQ_REWRITE = '''"""Rewrite of SnapLogic pipeline `synthetic` (runnable).

- a: folded into `runnable_out` (the generator's two literal documents)
- b: folded into `runnable_out` (Mapper; reimplemented)
- c: folded into `runnable_out` (Filter qty > 1; reimplemented)
- d: folded into `runnable_out` (JSON Formatter)
- e: replaced by `runnable_out`; writes out_<suffix>.json under SNAPLOGIC_FILE_ROOT
"""
import json
import shutil
import os
from pathlib import Path

import dagster as dg


@dg.asset
def runnable_out() -> None:
    docs = [{"name": "x", "qty": 1}, {"name": "y", "qty": 5}]
    out = [{"full_name": d["name"], "qty": d["qty"], "label": LABEL + d["name"]} for d in docs if d["qty"] > 1]
    BODY
    Path(os.environ.get("SNAPLOGIC_FILE_ROOT", "."), "out_r1.json").write_text(json.dumps(out), encoding="utf-8")
'''


def _eq_setup(tmp_path, label='"item-"', body="pass"):
    from test_convert import runnable_pipeline
    src = tmp_path / "exports"
    src.mkdir(parents=True)
    (src / "runnable.slp").write_text(json.dumps(runnable_pipeline()), encoding="utf-8")
    assert CliRunner().invoke(main, ["convert", str(src), "--out", str(tmp_path / "conv")]).exit_code == 0
    assert CliRunner().invoke(main, ["analyze", str(src), "--out-dir", str(tmp_path / "rewrite")]).exit_code == 0
    root = _project(tmp_path, header="", stub="return None")
    unit = root / "src" / "rwpkg" / "defs" / "runnable"
    shutil.rmtree(root / "src" / "rwpkg" / "defs" / "parent")
    unit.mkdir()
    (unit / "__init__.py").write_text(EQ_REWRITE.replace("LABEL", label).replace("BODY", body), encoding="utf-8")
    return root


def _equiv(tmp_path, root, *extra):
    return CliRunner().invoke(main, ["equivalence", str(tmp_path / "rewrite" / "runnable.spec.json"), "--converter-project", str(tmp_path / "conv"),
                                     "--rewrite-project", str(root), "--python", str(REG_PY), *extra])


@needs_dagster
def test_equivalence_equivalent_and_differs(tmp_path):
    r = _equiv(tmp_path / "a", _eq_setup(tmp_path / "a"))
    assert r.exit_code == 0, r.output
    rep = json.loads((tmp_path / "a" / "rewrite" / "runnable.equivalence.json").read_text(encoding="utf-8"))
    assert rep["verdict"] == "equivalent", rep
    assert rep["converter"]["files"] == rep["rewrite"]["files"] == ["out_r1.json"]
    r = _equiv(tmp_path / "b", _eq_setup(tmp_path / "b", label='"item_"'))
    rep = json.loads((tmp_path / "b" / "rewrite" / "runnable.equivalence.json").read_text(encoding="utf-8"))
    assert rep["verdict"] == "differs" and "out_r1.json: content differs" in rep["detail"] and "item_y" in rep["detail"]


@needs_dagster
def test_equivalence_one_side_failed(tmp_path):
    _equiv(tmp_path, _eq_setup(tmp_path, body="raise RuntimeError('boom')"))
    rep = json.loads((tmp_path / "rewrite" / "runnable.equivalence.json").read_text(encoding="utf-8"))
    assert rep["verdict"] == "one side failed" and "rewrite run failed" in rep["detail"] and "boom" in rep["detail"]


def test_equivalence_not_comparable_with_an_account(tmp_path):
    """The parent pipeline uses an account and an external child: nothing is run (no dagster needed)."""
    from snaplogic_to_dagster.rewrite.equivalence import comparable
    _, spec = _analyze(tmp_path)
    why = comparable(spec)
    assert "account(s) 'files'" in why and "child pipeline(s) not in the export: ['$target']" in why
