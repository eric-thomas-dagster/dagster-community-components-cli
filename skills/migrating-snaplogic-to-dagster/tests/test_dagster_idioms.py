"""The generated project's Dagster shape, loaded and run on real Dagster with the registry components (SNAPLOGIC_TEST_PY): one folder per pipeline, source
and target assets with cross-pipeline lineage, kinds, row-count metadata, a WARN check when nothing is written, read retries, typed parameters, and a stopped
YAML schedule per pipeline."""
import json
import os
import subprocess

import yaml

from snaplogic_to_dagster.convert import convert_files
from test_convert import REG_PY, _ex, _lit, _slp, _snap, needs_dagster
from test_registry_resources import _fmt


def _project(tmp_path):
    # a: JSON Generator -> JSON Formatter -> File Writer out/data.json (literal).  b: File Reader out/data.json (written by a) -> File Writer at an expression path, with a parameter.
    # c: File Reader s3://bkt/in.json (no pipeline writes it: external), with its own retry setting.
    gen = _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit(json.dumps([{"id": 1}, {"id": 2}])), "arrayElementsAsDocuments": _lit(True)})
    a = {"g": gen, "f": _fmt("f"), "w": _snap("w", "binary-write", "Write", {"filename": _lit("out/data.json"), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)},
                              ins=("input0",), outs=())}
    b = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("out/data.json")}),
         "w": _snap("w", "binary-write", "Write", {"filename": _ex("'out/' + _day + '.json'"), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)},
                    ins=("input0",), outs=())}
    c = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("s3://bkt/in.json"), "retries": _lit(2), "retryInterval": _lit(5)})}
    files = []
    for name, snaps, links, params in (("a", a, [("g", "output0", "f", "input0"), ("f", "output0", "w", "input0")], ()), ("b", b, [("r", "output0", "w", "input0")], [("day", "mon")]),
                                       ("c", c, [], ())):
        f = tmp_path / f"{name}.slp"
        f.write_text(json.dumps(_slp(snaps, links, params)), encoding="utf-8")
        files.append(f)
    out = tmp_path / "out"
    return out, convert_files(files, out)


def test_each_pipeline_has_its_own_folder_and_yaml_carries_sources_and_schedules(tmp_path):
    out, proj = _project(tmp_path)
    defs = out / "src/snaplogic_project/defs"
    assert sorted(p.name for p in defs.iterdir() if p.is_dir()) == ["a", "b", "c", "snaplogic_sources"]
    for s in ("a", "b", "c"):
        assert (defs / s / f"{s}.py").exists() and (defs / s / "schedule" / "defs.yaml").exists()
    assert not list(defs.glob("*.py"))[1:] and [p.name for p in defs.glob("*.py")] == ["__init__.py"]
    src = yaml.safe_load((defs / "snaplogic_sources/defs.yaml").read_text(encoding="utf-8"))
    assert src["type"] == "dagster_community_components.ExternalAssetCatalogComponent"
    assert [e["key"] for e in src["attributes"]["assets"]] == ["s3/bkt/in_json"]           # files/out/data_json is written by pipeline a: not external
    sch = yaml.safe_load((defs / "b/schedule/defs.yaml").read_text(encoding="utf-8"))["attributes"]
    assert sch["default_status"] == "STOPPED" and sch["asset_keys"] == ["b", "b/write"] and "PLACEHOLDER" in sch["description"]
    bsrc = (defs / "b/b.py").read_text(encoding="utf-8")
    assert "class BParams(dg.ConfigurableResource):" in bsrc and "day: str | None = 'mon'" in bsrc
    csrc = (defs / "c/c.py").read_text(encoding="utf-8")
    assert "retry_policy=dg.RetryPolicy(max_retries=2, delay=5)" in csrc
    asrc = (defs / "a/a.py").read_text(encoding="utf-8")
    assert "retry_policy" not in asrc                                                      # writes are never retried


_LOAD = '''
import json, warnings
import dagster as dg
from snaplogic_project.definitions import defs
d = defs()
g = d.resolve_asset_graph()
k = dg.AssetKey
out = {
  "parents": {"/".join(x.path): sorted("/".join(p.path) for p in g.get(x).parent_keys) for x in [k(["files", "out", "data_json"]), k(["b"]), k(["b", "write"]), k(["c"])]},
  "kinds": sorted(g.get(k(["a"])).kinds), "sink_kinds": sorted(g.get(k(["files", "out", "data_json"])).kinds),
  "checks": sorted(f"{'/'.join(c.asset_key.path)}:{c.name}" for c in g.asset_check_keys),
  "schedules": {s.name: s.default_status.value for s in d.schedules},
  "external": [ "/".join(x.path) for x in g.external_asset_keys],
}
job = d.resolve_implicit_global_asset_job_def()
r = job.execute_in_process(asset_selection=[k(["a"]), k(["files", "out", "data_json"])], raise_on_error=False)
mats = {"/".join(e.event_specific_data.materialization.asset_key.path): {m: v.value for m, v in e.event_specific_data.materialization.metadata.items()}
        for e in r.all_events if e.event_type_value == "ASSET_MATERIALIZATION"}
evals = [(e.event_specific_data.check_name, e.event_specific_data.passed, str(e.event_specific_data.severity)) for e in r.all_events
         if e.event_type_value == "ASSET_CHECK_EVALUATION"]
out.update(success=r.success, mats=mats, evals=evals, fail=[str(e.event_specific_data)[-1500:] for e in r.all_events if e.is_failure])
print("RESULT" + json.dumps(out, default=str))
'''


@needs_dagster
def test_project_loads_with_lineage_kinds_checks_and_schedules_and_reports_rows_written(tmp_path):
    out, _ = _project(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home)}
    p = subprocess.run([str(REG_PY), "-c", _LOAD], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600)
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert r["parents"] == {"files/out/data_json": [], "b": ["files/out/data_json"], "b/write": ["files/out/data_json"], "c": ["s3/bkt/in_json"]}
    assert r["kinds"] == ["file", "snaplogic"] and r["sink_kinds"] == ["file"]
    assert r["checks"] == ["b/write:snaplogic_written_bounds_check", "files/out/data_json:snaplogic_written_bounds_check"]
    assert r["schedules"] == {"a_schedule": "STOPPED", "b_schedule": "STOPPED", "c_schedule": "STOPPED"}
    assert "s3/bkt/in_json" in r["external"]
    assert r["success"], p.stdout[-4000:]
    assert r["mats"]["files/out/data_json"]["snaplogic/written"] == 1 and r["mats"]["files/out/data_json"]["snaplogic/target"] == "out/data.json"
    assert r["evals"] == [["snaplogic_written_bounds_check", True, "AssetCheckSeverity.WARN"]]
    assert (tmp_path / "files/out/data.json").exists()
