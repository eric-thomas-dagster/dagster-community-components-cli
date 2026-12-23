"""Elasticsearch / MongoDB / HTTP origins and the Elasticsearch destination stay translated (they were lost once, in 7447661, and nothing noticed);
the Elasticsearch origin runs on the registry's elasticsearch_reader when its offset is numeric; JDBC stages get their engine from the registry's
SQLUrlResource; a JDBC Producer with a literal table runs as the registry's dataframe_to_table. External services are faked."""
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import dagster as dg
import pytest
import yaml

from streamsets_to_dagster import convert as cv
from streamsets_to_dagster import snapshot
from streamsets_to_dagster.loader import load, parse_pipeline
from streamsets_to_dagster.model import Estate
from _gen import executable, pipeline_code, pipelines  # noqa: F401


HERE = Path(__file__).parent
REG_FIX = HERE / "fixtures" / "registry_stages"
REG_SNAP = HERE.parent / "reference" / "regression-snapshot-registry-stages.json"


def _stages():
    est = load(REG_FIX)
    return {(t, s.cls): (p, s) for t, p in est.pipelines.items() for s in p.stages}


@pytest.mark.parametrize("title, cls, call", [
    ("Elasticsearch origin (record graph)", "ElasticsearchDSource", "rt.es_origin("),
    ("Elasticsearch destination", "ElasticSearchDTarget", "rt.es_target("),
    ("MongoDB origin", "MongoDBDSource", "rt.mongo_origin("),
    ("HTTP Client origin", "HttpClientDSource", "rt.http_origin("),
])
def test_each_restored_stage_kind_translates_instead_of_stubbing(title, cls, call):
    p, s = _stages()[(title, cls)]
    code, notes = cv.emit(p, s, {})              # raises cv._Stub ("has no translation yet") if the branch is deleted again
    assert code.startswith(call) and notes


def test_the_registry_stage_fixture_matches_its_snapshot():
    text, ok = snapshot.check(REG_FIX, REG_SNAP)
    assert ok, text


def test_the_snapshot_catches_a_deleted_branch_and_a_lost_component_route(monkeypatch):
    real = cv.emit

    def without_es(p, s, files=None):
        if s.cls in ("ElasticsearchDSource", "MongoDBDSource", "HttpClientDSource", "ElasticSearchDTarget"):
            raise cv._Stub(f"stage type {s.cls} ({s.library}) has no translation yet")
        return real(p, s, files)
    monkeypatch.setattr(cv, "emit", without_es)
    monkeypatch.setattr(cv, "_split_origin", lambda p, order: None)          # the reader-routed origins fall back to their record-graph branch
    monkeypatch.setattr(cv, "_split_sink", lambda p, order: None)            # and the Elasticsearch destination (elasticsearch_asset since 0.10.227) to its branch
    text, ok = snapshot.check(REG_FIX, REG_SNAP)
    assert not ok and "new stub Elasticsearch_01" in text and "new stub MongoDB_01" in text and "new stub HTTPClient_01" in text and "new stub Elasticsearch_02" in text
    monkeypatch.setattr(cv, "emit", real)
    monkeypatch.setattr(cv, "_split_origin", lambda p, order: None)
    text, ok = snapshot.check(REG_FIX, REG_SNAP)
    assert not ok and "Elasticsearch origin (registry reader): registry components 1 -> 0" in text and "MongoDB origin: registry components 1 -> 0" in text


@pytest.mark.parametrize("query, base", [
    ('{"query": {"range": {"ts": {"gt": ${OFFSET}}}}, "sort": [{"ts": "asc"}]}', None),
    ('{"query": {"range": {"ts": {"gt": "${OFFSET}"}}}}', None),
    ('{"query": {"bool": {"must": [{"term": {"k": "v"}}], "filter": [{"range": {"ts": {"gt": ${OFFSET}}}}]}}, "sort": ["ts"]}',
     {"query": {"bool": {"must": [{"term": {"k": "v"}}]}}}),
])
def test_offset_clause_is_removed_for_the_reader(query, base):
    assert cv._es_reader_query(query, "ts") == base


@pytest.mark.parametrize("query", [
    '{"query": {"range": {"ts": {"gte": ${OFFSET}}}}}',                         # gte re-reads the last document; the reader uses gt
    '{"query": {"range": {"other": {"gt": ${OFFSET}}}}}',                       # not the offset field
    '{"query": {"range": {"ts": {"gt": ${OFFSET}}}}, "size": 10}',              # a key the reader does not take
    '{"query": {"range": {"ts": {"gt": ${OFFSET}}}}, "sort": [{"ts": "desc"}]}',
    '{"query": {"match_all": {}}}',                                             # no offset at all
])
def test_queries_the_reader_cannot_reproduce_stay_in_the_record_graph(query):
    with pytest.raises(ValueError):
        cv._es_reader_query(query, "ts")


# ---- generated projects ----------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def project(tmp_path):
    def build(est, pkg):
        out = tmp_path / pkg
        cv.write_project(cv.convert(est, pkg), out, pkg)
        sys.path.insert(0, str(out / "src"))
        return out
    yield build
    for m in [m for m in sys.modules if m.startswith("ss_rr_")]:
        del sys.modules[m]
    sys.path[:] = [p for p in sys.path if "ss_rr_" not in p]


def _est(title, stages):
    est = Estate()
    est.pipelines[title] = parse_pipeline({"pipelineId": "p", "title": title, "configuration": [{"name": "executionMode", "value": "STANDALONE"}], "stages": stages}, "test")
    return est


def _stage(inst, name, ins, outs, conf):
    return {"instanceName": inst, "stageName": name, "library": "lib", "inputLanes": ins, "outputLanes": outs, "eventLanes": [],
            "configuration": [{"name": k, "value": v} for k, v in conf.items()]}


def _es_reader_pipeline(out_dir):
    return _est("ES Reader", [
        _stage("Elasticsearch_01", "x_origin_ElasticsearchDSource", [], ["l1"],
               {"conf.httpUris": ["http://es.example:9200"], "conf.index": "events", "conf.isIncrementalMode": True, "conf.offsetField": "ts", "conf.initialOffset": "1",
                "conf.maxBatchSize": 2, "conf.query": '{"query": {"bool": {"must": [{"term": {"kind": "a"}}], "filter": [{"range": {"ts": {"gt": ${OFFSET}}}}]}}, "sort": [{"ts": "asc"}]}'}),
        _stage("Expr_01", "x_processor_ExpressionDProcessor", ["l1"], ["l2"],
               {"expressionProcessorConfigs": [{"fieldToSet": "/seen", "expression": "${record:value('/ts') * 10}"}]}),
        _stage("LocalFS_01", "x_destination_LocalFileSystemDTarget", ["l2"], [],
               {"configs.dataFormat": "JSON", "configs.dirPathTemplate": str(out_dir).replace("\\", "/"), "configs.uniquePrefix": "out"})])


class _FakeES:
    """Answers the reader's bool/range/search_after pages from a list of documents."""
    calls: list = []
    docs = [{"ts": t, "kind": "a", "v": f"d{t}"} for t in (1, 2, 3, 4, 5)]

    def __init__(self, **kw):
        _FakeES.calls.append(("connect", kw))

    def search(self, index, body, size, **kw):
        _FakeES.calls.append(("search", index, json.loads(json.dumps(body))))
        flt = body["query"]["bool"].get("filter") or []
        gt = flt[0]["range"]["ts"]["gt"] if flt else None
        after = (body.get("search_after") or [None])[0]
        hits = [d for d in self.docs if (gt is None or d["ts"] > gt) and (after is None or d["ts"] > after)][:size]
        return {"hits": {"hits": [{"_id": f"id{d['ts']}", "_score": 1.0, "_source": d, "sort": [d["ts"], f"id{d['ts']}"]} for d in hits]}}


def test_elasticsearch_origin_runs_as_the_registry_reader_and_the_graph_reads_its_frame(project, tmp_path, monkeypatch):
    import elasticsearch
    monkeypatch.setattr(elasticsearch, "Elasticsearch", _FakeES)
    _FakeES.calls = []
    out_dir = tmp_path / "written"
    out = project(_es_reader_pipeline(out_dir), "ss_rr_es")
    root = out / "src" / "ss_rr_es"
    doc = yaml.safe_load(next((root / "defs").rglob("defs.yaml")).read_text(encoding="utf-8"))
    assert doc["type"] == "dagster_community_components.ElasticsearchReaderComponent"
    a = doc["attributes"]
    assert (a["index_name"], a["host"], a["offset_field"], a["initial_offset"], a["page_size"]) == ("events", "http://es.example:9200", "ts", "1", 2)          # as written (registry 0.10.227), no " 1" workaround
    assert a["query"] == {"query": {"bool": {"must": [{"term": {"kind": "a"}}]}}}
    code = pipeline_code(root / "defs")
    assert "rt.frame_origin(" in code and "rt.es_origin(" not in code and "dg.AssetIn" in code
    assert json.loads((out / "origin_components.json").read_text(encoding="utf-8")) == {"ss_es_reader_elasticsearch_01": "ss_es_reader"}
    assert '"elasticsearch"' in (out / "pyproject.toml").read_text(encoding="utf-8") and '"dagster-community-components>=0.10.229"' in (out / "pyproject.toml").read_text(encoding="utf-8")
    defs = importlib.import_module("ss_rr_es.definitions").defs()
    deps = {k.to_user_string(): {d.to_user_string() for d in a.asset_deps[k]} for a in executable(defs) for k in a.keys}
    assert deps["ss_es_reader"] == {"ss_es_reader_elasticsearch_01"}
    inst = dg.DagsterInstance.ephemeral()
    r = dg.materialize(executable(defs), resources=defs.resources, instance=inst, raise_on_error=False)
    assert r.success, [e for e in r.all_events if e.is_failure]
    rows = [json.loads(x) for f in out_dir.iterdir() for x in f.read_text(encoding="utf-8").splitlines()]
    assert sorted(x["ts"] for x in rows) == [2, 3, 4, 5]                    # after the initial offset 1, across pages of 2
    assert all("_id" not in x and "_score" not in x and x["seen"] == x["ts"] * 10 for x in rows)
    # a second run starts after the reader's stored offset (5): nothing new
    for f in out_dir.iterdir():
        f.unlink()
    _FakeES.calls = []
    r2 = dg.materialize(executable(defs), resources=defs.resources, instance=inst, raise_on_error=False)
    assert r2.success
    assert [c[2]["query"]["bool"]["filter"][0]["range"]["ts"]["gt"] for c in _FakeES.calls if c[0] == "search"] == [5]


def test_dry_run_gate_skips_the_reader_and_runs_the_pipeline_asset_without_its_input(project, tmp_path):
    from streamsets_to_dagster.validate import _EXEC_SCRIPT
    out = project(_es_reader_pipeline(tmp_path / "w"), "ss_rr_dry")
    env = {**os.environ, "SDC_DRY_RUN": "1", "PYTHONPATH": str(out / "src")}
    proc = subprocess.run([sys.executable, "-c", _EXEC_SCRIPT], cwd=out, capture_output=True, text=True, env=env, encoding="utf-8")
    line = next(ln for ln in proc.stdout.splitlines() if ln.startswith("SDC_EXEC_RESULT=")), proc.stderr[-2000:]
    ran = json.loads(line[0].split("=", 1)[1])
    assert ran["ss_es_reader_elasticsearch_01"].get("skipped") and ran["ss_es_reader"]["ok"], ran


def test_reader_route_is_not_taken_for_sigv4_full_mode_or_a_non_http_uri():
    # basic auth and date offsets are routed since 0.10.227 (tests/test_registry_0_10_227_routes.py); AWS SigV4 has no reader setting
    p = _es_reader_pipeline(Path("x")).pipelines["ES Reader"]
    o = p.stages[0]
    assert cv._split_origin(p, p.topo())
    o.conf["conf.securityConfig.securityMode"] = "AWSSIGV4"
    for k, v in (("conf.useSecurity", True), ("conf.isIncrementalMode", False), ("conf.httpUris", ["es.example:9200"])):
        old = o.conf.get(k)
        o.conf[k] = v
        assert cv._split_origin(p, p.topo()) is None, k
        o.conf[k] = old


def test_mongodb_origin_on_the_record_graph_says_why_it_is_not_on_the_reader():
    p, s = _stages()[("MongoDB origin", "MongoDBDSource")]
    assert cv._split_origin(p, p.topo())[1] == "MongodbReaderComponent"          # the fixture stage is routed to the reader (registry 0.10.227)
    s.conf["configBean.mongoConfig.connectionString"] = "${MONGO_URI}"
    try:
        assert cv._split_origin(p, p.topo()) is None
        code, notes = cv.emit(p, s, {})
        assert code.startswith("rt.mongo_origin(") and any("mongodb_reader" in n and "environment variable" in n for n in notes)
    finally:
        s.conf["configBean.mongoConfig.connectionString"] = "<redacted>"
    _, notes = cv.emit(p, s, {})
    assert any("SDC_SECRET_MONGODB_01_CONNECTION_STRING" in n for n in notes)     # the loader drops a literal connection string
    assert "rt.stage_secret('MongoDB_01', 'CONNECTION_STRING')" in cv.emit(p, s, {})[0]


# ---- JDBC through the registry's SQLUrlResource -----------------------------------------------------------------------------------------------
def test_jdbc_stages_get_their_engine_from_the_registry_sql_url_resource(tmp_path, monkeypatch):
    import sqlalchemy as sa
    from dagster_community_components.resources.sql_url_resource.component import SQLUrlResource
    import streamsets_to_dagster.runtime as rt
    seen = []
    real = SQLUrlResource.get_engine
    monkeypatch.setattr(SQLUrlResource, "get_engine", lambda self: seen.append(self.connection_url) or real(self))
    url = f"sqlite:///{(tmp_path / 'db.sqlite').as_posix()}"
    with sa.create_engine(url).begin() as c:
        c.execute(sa.text("CREATE TABLE t (id INTEGER, name TEXT)"))
    run = rt.Run(None, "t", {})
    run.add(rt.Stage("src", gen=lambda: iter([{"in": [rt.Record({"id": 1, "name": "a%b", "extra": 1})]}]), outputs=["in"]))
    rt.jdbc_target(run, "JDBC_01", lambda: url, lambda r: "t", "INSERT", inputs=["in"])
    run.execute()
    run2 = rt.Run(None, "t", {})                    # a literal % reaches the database as written (sqlalchemy.text escapes it for pyformat drivers)
    run2.add(rt.Stage("src", gen=lambda: iter([{"in": [rt.Record({"id": 1})]}]), outputs=["in"]))
    rt.jdbc_query_executor(run2, "Q_01", lambda: url, [lambda r: "UPDATE t SET name = name || '%' WHERE id = 1"], inputs=["in"])
    run2.execute()
    assert seen and set(seen) == {url}
    with sa.create_engine(url).connect() as c:
        assert c.execute(sa.text("SELECT id, name FROM t")).all() == [(1, "a%b%")]


def test_generated_project_depends_on_the_registry_for_jdbc(project):
    est = load(HERE / "fixtures" / "sdc" / "AWS Marketplace Data - Disbursed.json")
    out = project(est, "ss_rr_jdbc")
    text = pipeline_code(out / "src" / "ss_rr_jdbc" / "defs")
    assert "rt.sa_url(" in text and "dagster-community-components" in (out / "pyproject.toml").read_text(encoding="utf-8")


# ---- JDBC Producer as dataframe_to_table ------------------------------------------------------------------------------------------------------
RAW = '{"id": 1, "name": "a", "tmp": "x"}\n{"id": 2, "name": "b", "tmp": "y"}\n'


def _jdbc_pipeline(table):
    return _est("JDBC Sink", [
        _stage("Raw_01", "x_origin_RawDataDSource", [], ["l1"], {"rawData": RAW, "dataFormat": "JSON"}),
        _stage("JDBCProducer_01", "x_destination_JdbcDTarget", ["l1"], [],
               {"hikariConfigBean.connectionString": "jdbc:mysql://db:3306/shop", "tableNameTemplate": table, "changeLogFormat": "NONE", "defaultOperation": "INSERT"})])


def test_jdbc_producer_with_a_literal_table_runs_as_dataframe_to_table(project, tmp_path, monkeypatch):
    import sqlalchemy as sa
    url = f"sqlite:///{(tmp_path / 'sink.sqlite').as_posix()}"
    with sa.create_engine(url).begin() as c:
        c.execute(sa.text("CREATE TABLE people (id INTEGER, name TEXT)"))
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCPRODUCER_01", url)
    out = project(_jdbc_pipeline("people"), "ss_rr_tbl")
    root = out / "src" / "ss_rr_tbl"
    doc = yaml.safe_load(next((root / "defs").rglob("defs.yaml")).read_text(encoding="utf-8"))
    assert doc["type"] == "dagster_community_components.DataframeToTableComponent"
    assert {k: doc["attributes"][k] for k in ("table", "database_url_env_var", "if_exists", "match_table_columns", "upstream_asset_key")} == {
        "table": "people", "database_url_env_var": "SDC_SQLALCHEMY_URL_JDBCPRODUCER_01", "if_exists": "append", "match_table_columns": True, "upstream_asset_key": "ss_jdbc_sink"}
    assert "rt.frame_sink(" in pipeline_code(root / "defs")
    defs = importlib.import_module("ss_rr_tbl.definitions").defs()
    r = dg.materialize(executable(defs), resources=defs.resources, raise_on_error=False)
    assert r.success, [e for e in r.all_events if e.is_failure]
    with sa.create_engine(url).connect() as c:
        assert c.execute(sa.text("SELECT id, name FROM people ORDER BY id")).all() == [(1, "a"), (2, "b")]       # `tmp` has no column: dropped


def test_jdbc_producer_with_a_table_expression_stays_in_the_record_graph():
    p = _jdbc_pipeline("${record:attribute('table')}").pipelines["JDBC Sink"]
    assert cv._split_sink(p, p.topo()) is None
    p2 = _jdbc_pipeline("people").pipelines["JDBC Sink"]
    p2.stages[1].conf["changeLogFormat"] = "MSSQL"                  # CDC change logs stay in the record graph (a stub); UPDATE/DELETE/UPSERT are routed since 0.10.227
    assert cv._split_sink(p2, p2.topo()) is None
