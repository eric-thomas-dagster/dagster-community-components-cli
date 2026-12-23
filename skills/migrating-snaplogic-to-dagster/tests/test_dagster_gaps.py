"""Dagster features beyond lineage, loaded and run on real Dagster (SNAPLOGIC_TEST_PY): Data Validator -> blocking asset check (error view routed), per-snap
document counts on the pipeline's materialization, code_version from the .slp, daily partitions from a date parameter (partitioned YAML schedule), error
pipelines -> run-failure sensor, Mapper -> column schema and column lineage, dagster/table_name and dagster/uri, and a concurrency pool per Account."""
import json
import os
import subprocess

import yaml

from snaplogic_to_dagster.convert import convert_files, date_param, loc_meta
from snaplogic_to_dagster.loader import load
from test_convert import REG_PY, _ex, _lit, _slp, _snap, needs_dagster
from test_registry_adoption import _with_account
from test_registry_resources import _fmt

RS = ("RS", "com-snaplogic-snaps-redshift-redshiftdatabaseaccount")


def _writer(iid, path, expr=False):
    return _snap(iid, "binary-write", "Write " + iid, {"filename": _ex(path) if expr else _lit(path), "fileAction": _lit("OVERWRITE"), "createDir": _lit(True)},
                 ins=("input0",), outs=())


def _gen(docs):
    return _snap("g", "transform-jsongenerator", "Gen", {"editable_content": _lit(json.dumps(docs)), "arrayElementsAsDocuments": _lit(True)})


def _project(tmp_path):
    # v: Gen (3 docs, 2 invalid) -> Data Validator (error view linked) -> Fmt -> Write out/v_<run_date>.json; error view -> Fmt -> Write out/rejected.json.
    #    run_date '2024-01-01' -> daily partitions. Error pipeline h.
    # h: Gen -> Fmt -> Write out/err.json (only runs when v or x fails: no schedule).
    # x: Read missing.json (fails) -> Write out/x.json; error pipeline h.
    # m: Redshift Select public.customers -> Mapper ($id -> cust_id, $name -> full_name, a computed tag) -> Redshift Insert public.dim_customer.
    val = _snap("val", "flow-datavalidator", "Validate", {"constraintMappings": {"value": [
        {"sourcePath": {"value": "$id"}, "constraint": {"value": "Required"}, "constraintValue": {"value": "true"}},
        {"sourcePath": {"value": "$name"}, "constraint": {"value": "Type"}, "constraintValue": {"value": "string"}}]}}, ins=("input0",), outs=("output0", "error0"))
    val["property_map"]["error"]["error_behavior"] = {"value": "continue"}
    v = {"g": _gen([{"id": 1, "name": "a"}, {"name": "b"}, {"id": 3, "name": 5}]), "val": val, "f": _fmt("f"), "w": _writer("w", "'out/v_' + _run_date + '.json'", True),
         "f2": _fmt("f2"), "w2": _writer("w2", "out/rejected.json")}
    vl = [("g", "output0", "val", "input0"), ("val", "output0", "f", "input0"), ("f", "output0", "w", "input0"),
          ("val", "error0", "f2", "input0"), ("f2", "output0", "w2", "input0")]
    h = {"g": _gen([{"alert": 1}]), "f": _fmt("f"), "w": _writer("w", "out/err.json")}
    hl = [("g", "output0", "f", "input0"), ("f", "output0", "w", "input0")]
    x = {"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("missing.json")}), "w": _writer("w", "out/x.json")}
    mapping = {"mappingRoot": {"value": "$"}, "mappingTable": {"value": [
        {"expression": {"expression": True, "value": "$id"}, "targetPath": {"value": "$cust_id"}},
        {"expression": {"expression": True, "value": "$name"}, "targetPath": {"value": "$full_name"}},
        {"expression": {"expression": True, "value": '"c-" + $id'}, "targetPath": {"value": "$tag"}}]}}
    m = {"s": _with_account(_snap("s", "redshift-select", "Sel", {"schemaName": _lit("public"), "tableName": _lit("customers")}), *RS),
         "map": _snap("map", "transform-datatransform", "Map", {"transformations": mapping, "passThrough": _lit(False)}, ins=("input0",)),
         "i": _with_account(_snap("i", "redshift-insert", "Ins", {"schemaName": _lit("public"), "tableName": _lit("dim_customer")}, ins=("inputRows",), outs=()), *RS)}
    ml = [("s", "output0", "map", "input0"), ("map", "output0", "i", "inputRows")]
    files = []
    for name, snaps, links, params, err in (("v", v, vl, [("run_date", "2024-01-01")], "/acme/Shared/proj/h"), ("h", h, hl, (), None),
                                            ("x", x, [("r", "output0", "w", "input0")], (), "h"), ("m", m, ml, (), None)):
        doc = _slp(snaps, links, params)
        if err:
            doc["property_map"]["settings"]["error_pipeline"] = {"value": err}
        (tmp_path / f"{name}.slp").write_text(json.dumps(doc), encoding="utf-8")
        files.append(tmp_path / f"{name}.slp")
    out = tmp_path / "out"
    return out, convert_files(files, out)


def test_generated_code_carries_checks_partitions_sensors_columns_pools(tmp_path):
    out, proj = _project(tmp_path)
    defs = out / "src/snaplogic_project/defs"
    vsrc, xsrc, msrc = ((defs / s / f"{s}.py").read_text(encoding="utf-8") for s in "vxm")
    assert "dg.AssetCheckSpec('documents_valid', asset=['v'], blocking=True" in vsrc and "PARTITIONS = dg.DailyPartitionsDefinition(start_date='2024-01-01')" in vsrc
    assert "sl.partitioned(context, context.resources.sl_params_v.values(), 'run_date')" in vsrc
    assert "x_on_failure" in xsrc and "dg.AssetSelection.assets(['h']).required_multi_asset_neighbors()" in xsrc
    assert "pool='sl_redshift_rs'" in msrc
    assert "dg.TableColumnDep(asset_key=dg.AssetKey(['redshift', 'public', 'customers']), column_name='id')" in msrc and "'tag'" in msrc
    assert "column_name='name'" in msrc and msrc.count("TableColumnDep(") == 2              # the computed tag has no column dependency
    # schedules: h only runs on failure; v's is partitioned
    assert not (defs / "h/schedule").exists()
    sch = yaml.safe_load((defs / "v/schedule/defs.yaml").read_text(encoding="utf-8"))["attributes"]
    assert sch["partition_type"] == "daily" and sch["partition_start"] == "2024-01-01"
    src = yaml.safe_load((defs / "external_sources/defs.yaml").read_text(encoding="utf-8"))["attributes"]["assets"]
    assert {e["key"]: e["metadata"].get("dagster/table_name") for e in src}["redshift/public/customers"] == "public.customers"
    by = {r.slug: r for r in proj.pipelines}
    assert by["x"].error_pipeline == "h" and by["v"].error_pipeline == "h" and by["v"].partition_start == "2024-01-01"


def test_date_param_and_location_metadata_rules(tmp_path):
    def pipe(params):
        f = tmp_path / "p.slp"
        f.write_text(json.dumps(_slp({"g": _gen([{}])}, [], params)), encoding="utf-8")
        return load(f)
    assert date_param(pipe([("run_date", "2024-03-01")])) == ("run_date", "2024-03-01")
    assert date_param(pipe([("cutoff", "2024-03-01")])) is None                       # a date default but not a date-like name
    assert date_param(pipe([("day", "mon")])) is None                                 # a date-like name but not a date
    assert date_param(pipe([("run_date", "2024-03-01"), ("load_date", "2024-03-02")])) is None   # ambiguous
    assert loc_meta("s3", "s3://b/k.json", False) == {"dagster/uri": "s3://b/k.json"}
    assert loc_meta("file", "out/{day}.json", True) == {} and loc_meta("file", "out/a.json", False) == {}
    assert loc_meta("sqlserver", "dbo.t", False) == {"dagster/table_name": "dbo.t"}


def test_error_pipeline_outside_the_export_is_reported(tmp_path):
    doc = _slp({"g": _gen([{}]), "f": _fmt("f"), "w": _writer("w", "o.json")}, [("g", "output0", "f", "input0"), ("f", "output0", "w", "input0")])
    doc["property_map"]["settings"]["error_pipeline"] = {"value": "/org/space/proj/NotHere"}
    (tmp_path / "a.slp").write_text(json.dumps(doc), encoding="utf-8")
    proj = convert_files([tmp_path / "a.slp"], tmp_path / "out")
    assert any("'/org/space/proj/NotHere' is not in this export" in w for w in proj.pipelines[0].warnings)
    assert "run_failure_sensor" not in (tmp_path / "out/src/snaplogic_project/defs/a/a.py").read_text(encoding="utf-8")


_LOAD = '''
import json, warnings
warnings.filterwarnings("ignore")
import dagster as dg
from snaplogic_project.definitions import defs
d = defs()
g = d.resolve_asset_graph()
k = dg.AssetKey
inst = dg.DagsterInstance.get()
dim = g.get(k(["redshift", "public", "dim_customer"]))
out = {
  "code_version": g.get(k(["v"])).code_version,
  "partitioned": g.get(k(["v"])).partitions_def is not None and g.get(k(["h"])).partitions_def is None,
  "dim_meta": {"table": dim.metadata.get("dagster/table_name"), "cols": [c.name for c in dim.metadata["dagster/column_schema"].columns]},
  "checks": sorted(f"{'/'.join(c.asset_key.path)}:{c.name}" for c in g.asset_check_keys),
  "sensors": sorted(s.name for s in d.sensors),
  "error_job": sorted("/".join(x.path) for x in d.resolve_job_def("x_error_pipeline").asset_layer.selected_asset_keys),
}
vkeys = [k(["v"]), k(["files", "out", "v_run_date_json"]), k(["files", "out", "rejected_json"])]
r = d.resolve_implicit_job_def_def_for_assets(vkeys).execute_in_process(asset_selection=vkeys, partition_key="2024-01-02", instance=inst, raise_on_error=False)
mats = {"/".join(e.event_specific_data.materialization.asset_key.path): {m: v.value for m, v in e.event_specific_data.materialization.metadata.items()}
        for e in r.all_events if e.event_type_value == "ASSET_MATERIALIZATION"}
evals = [(e.event_specific_data.check_name, e.event_specific_data.passed, e.event_specific_data.metadata["invalid_documents"].value) for e in r.all_events
         if e.event_type_value == "ASSET_CHECK_EVALUATION" and e.event_specific_data.check_name == "documents_valid"]
out.update(v_success=r.success, mats=mats, evals=evals)
xr = d.resolve_implicit_job_def_def_for_assets([k(["x"])]).execute_in_process(asset_selection=[k(["x"]), k(["files", "out", "x_json"])], instance=inst, raise_on_error=False)
ctx = dg.build_run_status_sensor_context(sensor_name="x_on_failure", dagster_event=xr.get_run_failure_event(), dagster_instance=inst,
                                         dagster_run=xr.dagster_run).for_run_failure()
req = d.get_sensor_def("x_on_failure")(ctx)
hr = d.resolve_implicit_job_def_def_for_assets([k(["h"])]).execute_in_process(asset_selection=[k(["h"]), k(["files", "out", "err_json"])], instance=inst, raise_on_error=False)
ctx2 = dg.build_run_status_sensor_context(sensor_name="x_on_failure", dagster_event=hr.get_run_failure_event() if not hr.success else xr.get_run_failure_event(),
                                          dagster_instance=inst, dagster_run=hr.dagster_run).for_run_failure()
other = d.get_sensor_def("x_on_failure")(ctx2)
out.update(x_success=xr.success, request=type(req).__name__, tags=dict(req.tags) if hasattr(req, "tags") else None, other=type(other).__name__)
print("RESULT" + json.dumps(out, default=str))
'''


@needs_dagster
def test_project_runs_validator_check_partitions_counts_and_error_sensor(tmp_path):
    out, _ = _project(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    e = {**os.environ, "PYTHONPATH": str(out / "src"), "SNAPLOGIC_FILE_ROOT": str(tmp_path / "files"), "DAGSTER_HOME": str(home)}
    p = subprocess.run([str(REG_PY), "-c", _LOAD], capture_output=True, text=True, env=e, cwd=tmp_path, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    assert len(r["code_version"]) == 12 and r["partitioned"]
    assert r["dim_meta"] == {"table": "public.dim_customer", "cols": ["cust_id", "full_name", "tag"]}
    assert "v:documents_valid" in r["checks"]
    assert r["sensors"] == ["v_on_failure", "x_on_failure"]
    assert r["error_job"] == ["files/out/err_json", "h"]
    # the Data Validator rejected 2 of 3 documents: the blocking check fails (so the run does), the pipeline and its targets still materialize
    assert r["evals"] == [["documents_valid", False, 2]] and not r["v_success"]
    v = r["mats"]["v"]
    assert v["invalid_documents"] == 2
    docs = v["snap_documents"]
    assert docs["s00_gen"] == {"output0": 3} and docs["s01_validate"] == {"output0": 1, "error0": 2}
    # the partition key set the date parameter: the expression-named file is that day's
    assert r["mats"]["files/out/v_run_date_json"]["paths"] == ["out/v_2024-01-02.json"]
    rejected = json.loads((tmp_path / "files/out/rejected.json").read_text(encoding="utf-8"))
    assert [d["reason"] for d in rejected] == ["$id is required", "$name is not of type string"]
    # x failed: its sensor asks for a run of the error pipeline h, tagged with the failed run; a failure elsewhere is skipped
    assert not r["x_success"] and r["request"] == "RunRequest" and r["tags"]["snaplogic/failed_pipeline"] == "x"
    assert r["other"] == "SkipReason"
