"""`convert --dataframe-route`: a linear Data Collector pipeline becomes one polars_pipeline, run here for real."""
import importlib
import json
import sys

import dagster as dg
import pytest
import yaml

from streamsets_to_dagster.convert import convert, write_project
from streamsets_to_dagster.loader import parse_pipeline
from streamsets_to_dagster.model import Estate
from _gen import executable, pipeline_code, pipelines  # noqa: F401

RAW = '{"id": 1, "name": "a", "tmp": "x"}\n{"id": 2, "name": "b", "tmp": "y"}\n{"id": 2, "name": "b", "tmp": "y"}\n'
LIB = "streamsets-datacollector-basic-lib"


def _est(out_dir, mid=None, dest="JSON"):
    mid = mid if mid is not None else [("FieldFilterDProcessor", {"filterOperation": "REMOVE", "fields": ["/tmp"]}),
                                       ("DeDupDProcessor", {"compareFields": "ALL_FIELDS"})]
    stages = [{"instanceName": "Raw_01", "stageName": "com_streamsets_pipeline_stage_origin_rawdata_RawDataDSource", "library": LIB, "outputLanes": ["l0"], "eventLanes": [],
               "configuration": [{"name": "rawData", "value": RAW}, {"name": "dataFormat", "value": "JSON"}]}]
    lane = "l0"
    for i, (cls, conf) in enumerate(mid):
        nxt = f"l{i + 1}"
        stages.append({"instanceName": f"P_{i}", "stageName": f"com_streamsets_pipeline_stage_processor_x_{cls}", "library": LIB, "inputLanes": [lane], "outputLanes": [nxt],
                       "eventLanes": [], "configuration": [{"name": k, "value": v} for k, v in conf.items()]})
        lane = nxt
    stages.append({"instanceName": "Out_01", "stageName": "com_streamsets_pipeline_stage_destination_localfilesystem_LocalFileSystemDTarget", "library": LIB, "inputLanes": [lane],
                   "outputLanes": [], "eventLanes": [], "configuration": [{"name": "configs.dataFormat", "value": dest}, {"name": "configs.dirPathTemplate", "value": str(out_dir)},
                                                                         {"name": "configs.uniquePrefix", "value": "out"}]})
    est = Estate()
    est.pipelines["Frame Demo"] = parse_pipeline({"pipelineId": "f1", "title": "Frame Demo", "configuration": [{"name": "executionMode", "value": "STANDALONE"}], "stages": stages}, "t")
    return est


@pytest.fixture
def build(tmp_path):
    def go(est, pkg, **kw):
        out = tmp_path / pkg
        write_project(convert(est, pkg, **kw), out, pkg)
        sys.path.insert(0, str(out / "src"))
        return out
    yield go
    for m in [m for m in sys.modules if m.startswith("ss_frame")]:
        del sys.modules[m]
    sys.path[:] = [p for p in sys.path if "ss_frame" not in p]


def test_off_by_default(build, tmp_path):
    out = build(_est(tmp_path / "o"), "ss_frame_off")
    assert not list((out / "src").rglob("defs.yaml"))


def test_linear_pipeline_runs_as_a_polars_pipeline(build, tmp_path):
    dest = tmp_path / "o"
    dest.mkdir()
    out = build(_est(dest), "ss_frame_on", dataframe_route=True)
    doc = yaml.safe_load(sorted((out / "src").rglob("defs.yaml"))[0].read_text(encoding="utf-8"))
    assert doc["type"].endswith("PolarsPipelineComponent")
    assert [o["op"] for o in doc["attributes"]["steps"][0]["operations"]] == ["drop", "unique"]
    defs = importlib.import_module("ss_frame_on.definitions").defs()
    r = dg.materialize(executable(defs), resources=defs.resources, raise_on_error=False)
    assert r.success, [e for e in r.all_events if e.is_failure]
    rows = [json.loads(x) for x in (dest / "out.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows == [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
    assert "polars" in (out / "pyproject.toml").read_text(encoding="utf-8")


def test_unsupported_stage_falls_back_to_the_record_graph(build, tmp_path):
    est = _est(tmp_path / "o", mid=[("ExpressionDProcessor", {})])
    out = build(est, "ss_frame_fb", dataframe_route=True)
    assert not list((out / "src").rglob("defs.yaml"))
    assert "rt.expression" in pipeline_code(out / "src" / "ss_frame_fb" / "defs") or "def ss_frame_demo" in pipeline_code(out / "src" / "ss_frame_fb" / "defs")


def _jdbc_est(table="people_out", **conf):
    est = _est("/unused")
    p = est.pipelines["Frame Demo"]
    out = p.stages[-1]
    out.cls, out.conf = "JdbcDTarget", {"tableNameTemplate": table, "defaultOperation": "INSERT", "changeLogFormat": "NONE", **conf}
    return est


def test_jdbc_producer_becomes_dataframe_to_table_with_match_table_columns_and_runs(build, tmp_path, monkeypatch):
    """Registry 0.10.206 `match_table_columns`: the frame has columns `id`, `name`, `tmp`; the table has no `tmp`, so it is dropped (as the JDBC Producer drops a
    field with no column) instead of the write failing. Run on a sqlite file."""
    import sqlite3
    db = tmp_path / "t.db"
    with sqlite3.connect(db) as c:
        c.execute("create table people_out (id integer, name text)")
    est = _jdbc_est()
    est.pipelines["Frame Demo"].stages[1:-1] = []                                 # raw origin straight to the destination: `tmp` stays in the frame
    est.pipelines["Frame Demo"].stages[-1].inputs = ["l0"]
    out = build(est, "ss_frame_jdbc", dataframe_route=True)
    docs = [yaml.safe_load(f.read_text(encoding="utf-8")) for f in sorted((out / "src").rglob("defs.yaml"))]
    tbl = next(d for d in docs if d["type"].endswith("DataframeToTableComponent"))["attributes"]
    assert tbl["match_table_columns"] is True and tbl["table"] == "people_out" and tbl["database_url_env_var"] == "SDC_JDBC_URL_OUT_01"
    monkeypatch.setenv("SDC_JDBC_URL_OUT_01", f"sqlite:///{db}")
    defs = importlib.import_module("ss_frame_jdbc.definitions").defs()
    r = dg.materialize(executable(defs), resources=defs.resources, raise_on_error=False)
    assert r.success, [e for e in r.all_events if e.is_failure]
    with sqlite3.connect(db) as c:
        assert c.execute("select id, name from people_out order by id").fetchall() == [(1, "a"), (2, "b"), (2, "b")]
        assert [x[1] for x in c.execute("pragma table_info(people_out)")] == ["id", "name"]


def test_jdbc_producer_with_an_expression_table_or_cdc_stays_a_record_graph(build):
    # (an UPDATE / DELETE / UPSERT default operation into a literal table runs as dataframe_to_table operation since 0.10.227: tests/test_registry_0_10_227_routes.py)
    for conf in ({"tableNameTemplate": "${record:attribute('t')}"}, {"changeLogFormat": "MYSQL_BINLOG"}, {"defaultOperation": "MERGE"}):
        est = _jdbc_est(**conf)
        out = build(est, f"ss_frame_jdbcx{abs(hash(str(conf))) % 1000}", dataframe_route=True)
        assert not list((out / "src").rglob("defs.yaml"))
