"""Converter tests. Everything asserted is "converted and tested against documented behavior only": no SnapLogic engine exists locally.

The load and run tests need a Python with dagster and dagster-community-components (plus dagster-dg-cli for the rewrite gate `dg check defs`) (SNAPLOGIC_TEST_PY; default: ~/airflow-eval-scratch/venvs/reg206, Scripts/python.exe on Windows, bin/python elsewhere) and are skipped without one.
The corpus test needs ~/snaplogic-corpus (local only, not redistributable) and is skipped without it.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from snaplogic_to_dagster.convert import LOAD_TIME_DEPS, convert_files

FIX = Path(__file__).parent / "fixtures"
CORPUS = Path.home() / "snaplogic-corpus" / "files"
# default: a local registry venv, in the Windows (Scripts/python.exe) or POSIX (bin/python) layout; CI sets SNAPLOGIC_TEST_PY
_VENV = Path.home() / "airflow-eval-scratch" / "venvs" / "reg206"
REG_PY = Path(os.environ.get("SNAPLOGIC_TEST_PY") or (_VENV / "Scripts" / "python.exe" if sys.platform == "win32" else _VENV / "bin" / "python"))


def _has(mod: str) -> bool:
    return REG_PY.exists() and subprocess.run([str(REG_PY), "-c", f"import {mod}"], capture_output=True).returncode == 0


needs_dagster = pytest.mark.skipif(not _has("dagster_community_components"), reason="no Python with dagster-community-components (set SNAPLOGIC_TEST_PY)")


# generated-project dependencies a registry component imports when its definitions are built (not at the first call), by import name
BUILD_TIME_IMPORTS: dict[str, str] = {}          # empty since 0.10.232: SnowflakeResourceComponent imports dagster_snowflake on first use


def _missing_build_deps(pyproject: Path) -> list[str]:
    text = pyproject.read_text(encoding="utf-8")
    return [pkg for pkg, mod in BUILD_TIME_IMPORTS.items() if f'"{pkg}"' in text and not _has(mod)]


def _slp(snaps: dict, links: list[tuple], params: list[tuple] = ()) -> dict:
    return {"class_id": "com-snaplogic-pipeline", "class_version": 1,
            "snap_map": snaps,
            "link_map": {f"l{i}": {"src_id": a, "src_view_id": av, "dst_id": b, "dst_view_id": bv} for i, (a, av, b, bv) in enumerate(links)},
            "property_map": {"info": {"label": {"value": "synthetic"}}, "settings": {"param_table": {"value": [
                {"key": {"value": k}, "value": {"value": v}, "data_type": {"value": "string"}, "required": {"value": False}} for k, v in params]}}}}


def _snap(iid, cls, label, settings, ins=(), outs=("output0",)):
    return {"class_id": "com-snaplogic-snaps-" + cls, "class_version": 1, "instance_id": iid,
            "property_map": {"info": {"label": {"value": label}}, "error": {"error_behavior": {"value": "fail"}},
                             "settings": settings, "input": {v: {} for v in ins}, "output": {v: {} for v in outs}}}


def _lit(v):
    return {"value": v, "expression": False}


def _ex(v):
    return {"value": v, "expression": True}


def runnable_pipeline() -> dict:
    """JSON Generator -> Mapper -> Filter -> JSON Formatter -> File Writer, on a hand-written synthetic pipeline (not a SnapLogic export)."""
    mapping = {"mappingRoot": {"value": "$"}, "mappingTable": {"value": [
        {"expression": {"expression": True, "value": "$name"}, "targetPath": {"value": "$full_name"}},
        {"expression": {"expression": True, "value": "$qty"}, "targetPath": {"value": "$qty"}},
        {"expression": {"expression": True, "value": '"item-" + $name'}, "targetPath": {"value": "$label"}}]}}
    snaps = {
        "a": _snap("a", "transform-jsongenerator", "Gen", {"editable_content": _lit('[{"name":"x","qty":1},{"name":"y","qty":5}]'), "arrayElementsAsDocuments": _lit(True)}),
        "b": _snap("b", "transform-datatransform", "Map", {"transformations": mapping, "passThrough": _lit(False), "nullSafeAccess": _lit(False)}, ins=("input0",)),
        "c": _snap("c", "flow-filter", "Keep", {"filterExpression": _ex("$qty > 1")}, ins=("input0",)),
        "d": _snap("d", "transform-jsonformatter", "Fmt", {"formatSingleDocument": _lit(False), "jsonLines": _lit(False), "prettyPrint": _lit(False), "contentPath": _lit("$")}, ins=("input0",)),
        "e": _snap("e", "binary-write", "Write", {"filename": _ex('"out_" + _suffix + ".json"'), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)}, ins=("input0",), outs=()),
    }
    return _slp(snaps, [("a", "output0", "b", "input0"), ("b", "output0", "c", "input0"), ("c", "output0", "d", "input0"), ("d", "output0", "e", "input0")], [("suffix", "r1")])


def test_fixtures_coverage_and_pack(tmp_path):
    proj = convert_files(sorted(FIX.glob("*.slp")), tmp_path / "p")
    by = {r.slug: r for r in proj.pipelines}
    assert set(by) == {"load_azurewasb_to_sf", "mini_pipeline", "scd2_s3_to_sf"}
    # the two Apache-2.0 exports are ELT/Snowflake pipelines: only the plain ELT Select converts (SQL text), the rest stay loud
    assert by["load_azurewasb_to_sf"].coverage()["converted_pct"] == 0
    assert by["scd2_s3_to_sf"].coverage()["converted_pct"] == 16.7
    assert [o.label for o in by["scd2_s3_to_sf"].outcomes if o.status not in ("stub", "unsupported")] == ["Select from tgt"]
    assert by["scd2_s3_to_sf"].coverage()["snaps"] == 6
    # honesty: every non-native snap is listed, every stub op fails loudly
    deferred = (tmp_path / "p" / "DEFERRED.md").read_text()
    for r in proj.pipelines:
        for o in r.outcomes:
            if o.status != "native":
                assert o.label in deferred
    src = (tmp_path / "p/src/snaplogic_project/defs/scd2_s3_to_sf/scd2_s3_to_sf.py").read_text()
    assert src.count("sl.caveat(") >= 5                     # one per stub (the ELT Select now converts)
    cutover = (tmp_path / "p" / "CUTOVER.md").read_text()
    assert "component coverage:" in cutover and "not claimed" in cutover and "SnapLogicProjectComponent" in cutover
    cov = json.loads((tmp_path / "p" / "coverage.json").read_text())
    assert cov["total"]["snaps"] == sum(p["coverage"]["snaps"] for p in cov["pipelines"].values())
    assert "equivalence is not claimed" in cov["label"]
    env = (tmp_path / "p" / ".env.example").read_text()
    assert all(line.endswith("=") or line.startswith("#") or not line for line in env.splitlines())    # names only, never a value


def test_runnable_pipeline_statuses(tmp_path):
    f = tmp_path / "synthetic.slp"
    f.write_text(json.dumps(runnable_pipeline()))
    proj = convert_files([f], tmp_path / "p")
    cov = proj.pipelines[0].coverage()
    # JSON Formatter is native-with-todo on purpose: its document framing follows the setting names and was not compared with SnapLogic
    assert cov["snaps"] == 5 and cov["native"] == 4 and cov["native-with-todo"] == 1 and cov["converted_pct"] == 100.0, proj.pipelines[0].outcomes
    # the link graph is the Dagster graph
    src = (tmp_path / "p/src/snaplogic_project/defs/synthetic/synthetic.py").read_text()
    assert "r01 = s01_map(i0=r00)" in src and "r04 = s04_write(i0=r03)" in src


@needs_dagster
def test_runnable_pipeline_loads_and_runs(tmp_path):
    f = tmp_path / "synthetic.slp"
    f.write_text(json.dumps(runnable_pipeline()))
    out = tmp_path / "p"
    convert_files([f], out)
    root = tmp_path / "files"
    script = ("import dagster as dg\n"
              "from snaplogic_project import snaplogic_rt as sl\n"
              "from snaplogic_project.defs.synthetic import synthetic as m\n"
              "r = dg.materialize([m.synthetic_asset], resources={'sl_params_synthetic': sl.ParamsResource(values_json=m.PARAM_DEFAULTS)})\n"
              "assert r.success\n")
    env = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(root), "DAGSTER_HOME": str(tmp_path / "home")}
    (tmp_path / "home").mkdir()
    p = subprocess.run([str(REG_PY), "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert p.returncode == 0, p.stderr[-2000:]
    assert json.loads((root / "out_r1.json").read_text()) == [{"full_name": "y", "qty": 5, "label": "item-y"}]


@needs_dagster
def test_stub_fails_loudly(tmp_path):
    snaps = {"a": _snap("a", "transform-multijoin", "Join", {}, ins=("input0",))}
    f = tmp_path / "stubby.slp"
    f.write_text(json.dumps(_slp(snaps, [])))
    out = tmp_path / "p"
    proj = convert_files([f], out)
    assert proj.pipelines[0].outcomes[0].status == "stub"
    script = ("import dagster as dg\n"
              "from snaplogic_project import snaplogic_rt as sl\n"
              "from snaplogic_project.defs.stubby import stubby as m\n"
              "r = dg.materialize([m.stubby_asset], resources={'sl_params_stubby': sl.ParamsResource(values_json=m.PARAM_DEFAULTS)}, raise_on_error=False)\n"
              "assert not r.success\n"
              "print(' '.join(str(e.event_specific_data) for e in r.all_events if e.is_failure))\n")
    env = {**os.environ, "PYTHONPATH": str(out / "src"), "DAGSTER_HOME": str(tmp_path / "h")}
    (tmp_path / "h").mkdir()
    p = subprocess.run([str(REG_PY), "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert p.returncode == 0, p.stderr[-2000:]
    assert "SNAPLOGIC-CAVEAT" in p.stdout + p.stderr


@pytest.mark.skipif(not CORPUS.exists(), reason="local corpus not present")
def test_corpus_converts_and_loads(tmp_path):
    """Training-set numbers: the converter was built from this corpus (public demo data), so these are not held-out results."""
    out = tmp_path / "corpus"
    proj = convert_files(sorted(CORPUS.glob("*.slp")), out)
    t = proj.coverage()
    # the 2026-12-14 corpus (docs/corpus.md): 245 files, 226 convertible pipelines
    assert t["pipelines"] == 226 and t["skipped"] == 19 and t["snaps"] == 1658
    assert t["native"] + t["native-with-todo"] + t["stub"] + t["unsupported"] == 1658
    assert 20 <= t["native_pct"] and 70 <= t["converted_pct"] <= 100        # floor guard, see reference/verdict-snapshot.json for exact numbers
    if not _has("dagster_community_components"):
        pytest.skip("no Python with dagster-community-components")
    # Since registry 0.10.206 RedshiftResourceComponent builds without dagster-aws and psycopg2 (they are imported at the first real call), so every pipeline loads.
    files = sorted(CORPUS.glob("*.slp"))
    out2 = tmp_path / "loadable"
    p2 = convert_files(files, out2)
    # registry components that import their library at build time (SnowflakeResourceComponent: dagster_snowflake, wishlist) fail to load without it: say which
    # of the generated project's dependencies the test interpreter lacks, instead of a component-tree dump
    missing = _missing_build_deps(out2 / "pyproject.toml")
    assert not missing, (f"SNAPLOGIC_TEST_PY ({REG_PY}) lacks {missing}, which the generated project lists and its components import when they load: "
                         f"uv pip install --python {REG_PY} {' '.join(missing)}")
    env = {**os.environ, "PYTHONPATH": str(out2 / "src"), "DAGSTER_HOME": str(tmp_path / "h")}
    (tmp_path / "h").mkdir()
    script = ("from snaplogic_project.definitions import defs\n"
              "d = defs()\n"
              "import json\nprint('ASSETS' + json.dumps([k.to_user_string() for k in d.resolve_asset_graph().get_all_asset_keys()]))\n")
    # a few registry components import their client package while the project loads (LOAD_TIME_DEPS): the project lists them in pyproject.toml, and the
    # load check needs them installed in SNAPLOGIC_TEST_PY (the rest import lazily, so the project loads without them)
    pyproject = (out2 / "pyproject.toml").read_text(encoding="utf-8")
    needed = {pkg: mod for r in p2.pipelines for a in r.accounts for pkg, mod in LOAD_TIME_DEPS.get(a.component or "", {}).items()}
    assert all(f'"{pkg}"' in pyproject for pkg in needed), needed
    missing = sorted(pkg for pkg, mod in needed.items() if not _has(mod))
    if missing:
        pytest.skip(f"the generated project needs {missing} to load (listed in its pyproject.toml); install them in SNAPLOGIC_TEST_PY to run the load check")
    p = subprocess.run([str(REG_PY), "-c", script], capture_output=True, text=True, env=env, cwd=out2, timeout=600)
    assert p.returncode == 0, p.stderr[-3000:]
    keys = set(json.loads(p.stdout.split("ASSETS", 1)[1].strip().splitlines()[0]))
    assert {r.slug for r in p2.pipelines} <= keys        # every pipeline's asset (plus external sources, sinks and task bridges)
