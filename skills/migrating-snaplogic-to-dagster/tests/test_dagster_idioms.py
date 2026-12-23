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
    # d: File Reader at 'out/' + _day + '.json' (the template b writes: d depends on b) -> File Writer at 'out/copy_' + _day + '.json' (terminal: an asset).
    # Intermediate locations (out/data.json, out/{day}.json) are not assets: b depends on a's asset, d on b's.
    gen = _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit(json.dumps([{"id": 1}, {"id": 2}])), "arrayElementsAsDocuments": _lit(True)})

    def writer(path, expr=False):
        return _snap("w", "binary-write", "Write", {"filename": _ex(path) if expr else _lit(path), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)},
                     ins=("input0",), outs=())

    a = {"g": gen, "f": _fmt("f"), "w": writer("out/data.json")}
    b = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("out/data.json")}), "w": writer("'out/' + _day + '.json'", True)}
    c = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("s3://bkt/in.json"), "retries": _lit(2), "retryInterval": _lit(5)}),
         "w": writer("$name", True)}
    d = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _ex("'out/' + _day + '.json'")}), "w": writer("'out/copy_' + _day + '.json'", True)}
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
        assert (defs / s / f"{s}.py").exists()
        # a schedule only for root pipelines; b and d run when their upstream pipeline updates
        assert (defs / s / "schedule" / "defs.yaml").exists() == (s in "ac")
    assert not list(defs.glob("*.py"))[1:] and [p.name for p in defs.glob("*.py")] == ["__init__.py"]
    src = yaml.safe_load((defs / "external_sources/defs.yaml").read_text(encoding="utf-8"))
    assert src["type"] == "dagster_community_components.ExternalAssetCatalogComponent"
    assert [e["key"] for e in src["attributes"]["assets"]] == ["s3/bkt/in_json"]           # files/out/data_json is written by pipeline a: not external
    sch = yaml.safe_load((defs / "c/schedule/defs.yaml").read_text(encoding="utf-8"))["attributes"]
    assert sch["default_status"] == "STOPPED" and sch["asset_keys"] == ["c", "c/write"] and "PLACEHOLDER" in sch["description"]
    bsrc = (defs / "b/b.py").read_text(encoding="utf-8")
    assert "class BParams(dg.ConfigurableResource):" in bsrc and "day: str | None = Field(default='mon', description='Day of the week to export')" in bsrc
    # b runs after a: a YAML applicator rule (eager, allow a), not Python; a (a root pipeline) has none
    rule = yaml.safe_load((defs / "b/automation/defs.yaml").read_text(encoding="utf-8"))
    assert rule["type"] == "dagster_community_components.AutomationConditionApplicatorComponent"
    assert rule["attributes"]["rules"] == [{"name": "b_runs_after_upstream", "selection": "key:b", "preset": "eager", "allow_selection": "key:a"}]
    assert (defs / "d/automation/defs.yaml").exists() and not (defs / "a/automation").exists() and not (defs / "c/automation").exists()
    assert "automation_condition" not in bsrc and "AutomationCondition" not in bsrc
    assert "group_name='sales_ops'" in bsrc and "owners=['pat@example.com']" in bsrc and "'migrated_from': '/acme/Shared/Sales Ops/b'" in bsrc
    assert "dg.AssetIn(key=['a'], dagster_type=dg.Nothing)" in bsrc and "files" not in bsrc.split("def b_asset")[0].split("graph_multi_asset")[1] and "'snaplogic'" not in bsrc   # no snaplogic kind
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
  "parents": {"/".join(x.path): sorted("/".join(p.path) for p in g.get(x).parent_keys) for x in [k(["a"]), k(["b"]), k(["c"]), k(["c", "write"]), k(["d"]), k(["files", "out", "copy_day_json"])]},
  "keys": sorted("/".join(x.path) for x in g.get_all_asset_keys()),
  "kinds": sorted(g.get(k(["a"])).kinds), "sink_kinds": sorted(g.get(k(["files", "out", "copy_day_json"])).kinds),
  "groups": {"/".join(x.path): g.get(x).group_name for x in [k(["a"]), k(["b"]), k(["d"]), k(["s3", "bkt", "in_json"])]},
  "owners": list(g.get(k(["b"])).owners),
  "checks": sorted(f"{'/'.join(c.asset_key.path)}:{c.name}" for c in g.asset_check_keys),
  "schedules": {s.name: s.default_status.value for s in d.schedules},
  "external": [ "/".join(x.path) for x in g.external_asset_keys],
}
job = d.resolve_implicit_global_asset_job_def()
r = job.execute_in_process(asset_selection=[k(["a"]), k(["b"]), k(["d"]), k(["files", "out", "copy_day_json"])], raise_on_error=False)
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
    p = subprocess.run([str(REG_PY), "-c", _LOAD], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    # pipeline -> pipeline: the locations between them are not assets; terminal targets and external sources are
    assert r["parents"] == {"a": [], "b": ["a"], "c": ["s3/bkt/in_json"], "c/write": ["s3/bkt/in_json"], "d": ["b"], "files/out/copy_day_json": ["b"]}
    assert r["keys"] == ["a", "b", "c", "c/write", "d", "files/out/copy_day_json", "s3/bkt/in_json"]
    assert r["kinds"] == ["file"] and r["sink_kinds"] == ["file"]                                  # the systems only: nothing runs on SnapLogic
    assert r["groups"] == {"a": "default", "b": "sales_ops", "d": "default", "s3/bkt/in_json": "external"}
    assert r["owners"] == ["pat@example.com"]
    assert r["checks"] == [f"{x}:written_bounds_check" for x in ("c/write", "files/out/copy_day_json")]
    assert r["schedules"] == {"a_schedule": "STOPPED", "c_schedule": "STOPPED"}
    assert "s3/bkt/in_json" in r["external"]
    assert r["success"], p.stdout[-4000:]
    # the expression-named terminal asset records the template and the path it resolved this run
    m = r["mats"]["files/out/copy_day_json"]
    assert m["written"] == 1 and m["target"] == "out/copy_{day}.json" and m["paths"] == ["out/copy_mon.json"]
    assert r["evals"] == [["written_bounds_check", True, "AssetCheckSeverity.WARN"]]
    # writes to locations another pipeline reads are not assets: they are reported on the writing pipeline's own materialization
    assert r["mats"]["a"]["writes"] == [{"paths": ["out/data.json"], "written": 1, "target": "out/data.json", "source_snap": "Write"}] and r["mats"]["a"]["written"] == 1
    assert r["mats"]["b"]["writes"][0]["target"] == "out/{day}.json" and r["mats"]["b"]["writes"][0]["paths"] == ["out/mon.json"]
    assert all((tmp_path / "files/out" / f).exists() for f in ("data.json", "mon.json", "copy_mon.json"))


def test_pipelines_that_read_each_others_output_drop_one_edge_to_stay_acyclic(tmp_path):
    def rw(src, dst):
        return {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit(src)}),
                "w": _snap("w", "binary-write", "Write", {"filename": _lit(dst), "fileAction": _lit("OVERWRITE")}, ins=("input0",), outs=())}
    files = []
    for name, snaps in (("e", rw("x.json", "y.json")), ("f", rw("y.json", "x.json"))):
        (tmp_path / f"{name}.slp").write_text(json.dumps(_slp(snaps, [("r", "output0", "w", "input0")])), encoding="utf-8")
        files.append(tmp_path / f"{name}.slp")
    proj = convert_files(files, tmp_path / "out")
    defs = tmp_path / "out/src/snaplogic_project/defs"
    e, f = ((defs / x / f"{x}.py").read_text(encoding="utf-8") for x in "ef")
    assert "dg.AssetIn(key=['f']" in e and "dg.AssetIn(key=['e']" not in f       # e depends on f; f's edge back to e is dropped
    assert "key=['files', 'x_json']" not in f                                    # x.json is read by e through its kept edge to f: not an asset
    assert "AssetOut(key=['files', 'y_json']" in e                               # y.json: its reader's edge (f -> e) was dropped, so it stays a terminal asset
    todos = [t for o in proj.pipelines[1].outcomes for t in o.todos]
    assert any("would close a cycle" in t and "'e'" in t for t in todos)


_AUTO = '''
import json, warnings
warnings.filterwarnings("ignore")
import dagster as dg
from snaplogic_project.definitions import defs
d = defs()
inst = dg.DagsterInstance.ephemeral()
r = dg.evaluate_automation_conditions(defs=d, instance=inst)
before = r.total_requested
d.resolve_implicit_global_asset_job_def().execute_in_process(asset_selection=[dg.AssetKey(["p"])], instance=inst)
r = dg.evaluate_automation_conditions(defs=d, instance=inst, cursor=r.cursor)
print("RESULT" + json.dumps({"before": before, "after": sorted("/".join(x.key.path) for x in r.results if x.true_subset.size)}))
'''


@needs_dagster
def test_downstream_pipeline_runs_when_its_upstream_pipeline_updates_even_with_an_external_source(tmp_path):
    # p writes x.json; q reads x.json AND s3://bkt/ext.json (external: never materialized), so a plain eager() would wait on it forever
    gen = _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit(json.dumps([{"id": 1}])), "arrayElementsAsDocuments": _lit(True)})
    p = {"g": gen, "f": _fmt("f"), "w": _snap("w", "binary-write", "Write", {"filename": _lit("x.json"), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)}, ins=("input0",), outs=())}
    q = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("x.json")}), "e": _snap("e", "binary-simpleread", "Ext", {"filePath": _lit("s3://bkt/ext.json")})}
    files = []
    for name, snaps, links in (("p", p, [("g", "output0", "f", "input0"), ("f", "output0", "w", "input0")]), ("q", q, [])):
        (tmp_path / f"{name}.slp").write_text(json.dumps(_slp(snaps, links)), encoding="utf-8")
        files.append(tmp_path / f"{name}.slp")
    out = tmp_path / "out"
    convert_files(files, out)
    # the condition comes from the YAML applicator rule, not from the pipeline's module
    assert "AutomationCondition" not in (out / "src/snaplogic_project/defs/q/q.py").read_text(encoding="utf-8")
    assert (out / "src/snaplogic_project/defs/q/automation/defs.yaml").exists()
    home = tmp_path / "home"
    home.mkdir()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home)}
    r = subprocess.run([str(REG_PY), "-c", _AUTO], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-3000:]
    res = json.loads(r.stdout.split("RESULT", 1)[1])
    assert res == {"before": 0, "after": ["q"]}
