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
    # a: JSON Generator -> JSON Formatter -> File Writer out/data.json (literal).
    # b: File Reader out/data.json (written by a) -> File Writer at 'out/' + _day + '.json' (an expression: asset files/out/day_json); project Sales, author pat.
    # c: File Reader s3://bkt/in.json (no pipeline writes it: external), with its own retry setting -> File Writer at $name (nothing literal: asset c/write).
    # d: File Reader at 'out/' + _day + '.json' (the template b writes: linked to b) -> File Writer out/copy.json.
    gen = _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit(json.dumps([{"id": 1}, {"id": 2}])), "arrayElementsAsDocuments": _lit(True)})

    def writer(path, expr=False):
        return _snap("w", "binary-write", "Write", {"filename": _ex(path) if expr else _lit(path), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)},
                     ins=("input0",), outs=())

    a = {"g": gen, "f": _fmt("f"), "w": writer("out/data.json")}
    b = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("out/data.json")}), "w": writer("'out/' + _day + '.json'", True)}
    c = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("s3://bkt/in.json"), "retries": _lit(2), "retryInterval": _lit(5)}),
         "w": writer("$name", True)}
    d = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _ex("'out/' + _day + '.json'")}), "w": writer("out/copy.json")}
    files = []
    rw = [("r", "output0", "w", "input0")]
    for name, snaps, links, params in (("a", a, [("g", "output0", "f", "input0"), ("f", "output0", "w", "input0")], ()), ("b", b, rw, [("day", "mon")]),
                                       ("c", c, rw, ()), ("d", d, rw, [("day", "mon")])):
        doc = _slp(snaps, links, params)
        if name == "b":
            doc["path_id"] = "/acme/Shared/Sales Ops/b"
            doc["property_map"]["info"]["author"] = {"value": "pat@example.com"}
            doc["property_map"]["settings"]["param_table"]["value"][0]["description"] = {"value": "Day of the week to export"}
        f = tmp_path / f"{name}.slp"
        f.write_text(json.dumps(doc), encoding="utf-8")
        files.append(f)
    out = tmp_path / "out"
    return out, convert_files(files, out)


def test_each_pipeline_has_its_own_folder_and_yaml_carries_sources_and_schedules(tmp_path):
    out, proj = _project(tmp_path)
    defs = out / "src/snaplogic_project/defs"
    assert sorted(p.name for p in defs.iterdir() if p.is_dir()) == ["a", "b", "c", "d", "external_sources"]
    for s in ("a", "b", "c", "d"):
        assert (defs / s / f"{s}.py").exists() and (defs / s / "schedule" / "defs.yaml").exists()
    assert not list(defs.glob("*.py"))[1:] and [p.name for p in defs.glob("*.py")] == ["__init__.py"]
    src = yaml.safe_load((defs / "external_sources/defs.yaml").read_text(encoding="utf-8"))
    assert src["type"] == "dagster_community_components.ExternalAssetCatalogComponent"
    assert [e["key"] for e in src["attributes"]["assets"]] == ["s3/bkt/in_json"]           # files/out/data_json is written by pipeline a: not external
    sch = yaml.safe_load((defs / "b/schedule/defs.yaml").read_text(encoding="utf-8"))["attributes"]
    assert sch["default_status"] == "STOPPED" and sch["asset_keys"] == ["b", "files/out/day_json"] and "PLACEHOLDER" in sch["description"]
    bsrc = (defs / "b/b.py").read_text(encoding="utf-8")
    assert "class BParams(dg.ConfigurableResource):" in bsrc and "day: str | None = Field(default='mon', description='Day of the week to export')" in bsrc
    assert "group_name='sales_ops'" in bsrc and "owners=['pat@example.com']" in bsrc and "'migrated_from': '/acme/Shared/Sales Ops/b'" in bsrc
    assert "'target': 'out/{day}.json'" in bsrc and "'snaplogic'" not in bsrc   # no snaplogic kind
    assert "group_name='default'" in (defs / "a/a.py").read_text(encoding="utf-8")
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
  "parents": {"/".join(x.path): sorted("/".join(p.path) for p in g.get(x).parent_keys) for x in [k(["files", "out", "data_json"]), k(["b"]), k(["files", "out", "day_json"]), k(["c"]), k(["c", "write"]), k(["d"]), k(["files", "out", "copy_json"])]},
  "kinds": sorted(g.get(k(["a"])).kinds), "sink_kinds": sorted(g.get(k(["files", "out", "data_json"])).kinds),
  "groups": {"/".join(x.path): g.get(x).group_name for x in [k(["a"]), k(["b"]), k(["files", "out", "day_json"]), k(["s3", "bkt", "in_json"])]},
  "owners": list(g.get(k(["b"])).owners),
  "checks": sorted(f"{'/'.join(c.asset_key.path)}:{c.name}" for c in g.asset_check_keys),
  "schedules": {s.name: s.default_status.value for s in d.schedules},
  "external": [ "/".join(x.path) for x in g.external_asset_keys],
}
job = d.resolve_implicit_global_asset_job_def()
r = job.execute_in_process(asset_selection=[k(["a"]), k(["files", "out", "data_json"]), k(["b"]), k(["files", "out", "day_json"])], raise_on_error=False)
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
    assert r["parents"] == {"files/out/data_json": [], "b": ["files/out/data_json"], "files/out/day_json": ["files/out/data_json"], "c": ["s3/bkt/in_json"],
                            "c/write": ["s3/bkt/in_json"], "d": ["files/out/day_json"], "files/out/copy_json": ["files/out/day_json"]}
    assert r["kinds"] == ["file"] and r["sink_kinds"] == ["file"]                                  # the systems only: nothing runs on SnapLogic
    assert r["groups"] == {"a": "default", "b": "sales_ops", "files/out/day_json": "sales_ops", "s3/bkt/in_json": "external"}
    assert r["owners"] == ["pat@example.com"]
    assert r["checks"] == [f"{x}:written_bounds_check" for x in ("c/write", "files/out/copy_json", "files/out/data_json", "files/out/day_json")]
    assert r["schedules"] == {f"{x}_schedule": "STOPPED" for x in "abcd"}
    assert "s3/bkt/in_json" in r["external"]
    assert r["success"], p.stdout[-4000:]
    assert r["mats"]["files/out/data_json"]["written"] == 1 and r["mats"]["files/out/data_json"]["target"] == "out/data.json"
    # the expression-named asset records the template and the path it resolved this run
    assert r["mats"]["files/out/day_json"]["target"] == "out/{day}.json" and r["mats"]["files/out/day_json"]["paths"] == ["out/mon.json"]
    assert r["evals"] == [["written_bounds_check", True, "AssetCheckSeverity.WARN"]] * 2
    assert (tmp_path / "files/out/data.json").exists() and (tmp_path / "files/out/mon.json").exists()
