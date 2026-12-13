"""Routes opened by templates PR #135 (dagster-community-components 0.10.227): the Delta Lake destination on dataframe_to_databricks, the MongoDB origin on
mongodb_reader (offset_type), and the S3 origin's client from aws_s3_resource (addressing_style). Generated projects using them pin >=0.10.227.

Conversion tests always run. Tests that load and run a generated project skip when the installed registry lacks the change (see registry_features), so
they run locally against the registry's main and in CI once 0.10.227 is released. External services are faked: databricks.sql (a recording connection
that answers information_schema), MongoDB (mongomock) and S3 (fake_s3, behind boto3's Session)."""
import datetime as dt
import importlib
import json
import re
import sys
import types

import dagster as dg
import pytest
import yaml

import registry_features
from fake_s3 import FakeS3
from streamsets_to_dagster import convert as cv
from streamsets_to_dagster.loader import parse_pipeline
from streamsets_to_dagster.model import Estate

JDBC = "jdbc:databricks://adb-123.azuredatabricks.net:443/default;transportMode=http;ssl=1;httpPath=/sql/1.0/warehouses/abc123;AuthMech=3;UID=token"
RAW = '{"id": 1, "name": "a", "amount": 2.5}\n{"id": 2, "name": "b", "amount": 4.0}\n'


def _est(title, stages):
    est = Estate()
    est.pipelines[title] = parse_pipeline({"pipelineId": "p", "title": title, "configuration": [{"name": "executionMode", "value": "STANDALONE"}], "stages": stages}, "test")
    return est


def _stage(inst, name, ins, outs, conf, events=()):
    return {"instanceName": inst, "stageName": name, "library": "lib", "inputLanes": ins, "outputLanes": outs, "eventLanes": list(events),
            "configuration": [{"name": k, "value": v} for k, v in conf.items()]}


@pytest.fixture
def project(tmp_path):
    def build(est, pkg):
        out = tmp_path / pkg
        cv.write_project(cv.convert(est, pkg), out, pkg)
        sys.path.insert(0, str(out / "src"))
        return out
    yield build
    for m in [m for m in sys.modules if m.startswith("ss_p135_")]:
        del sys.modules[m]
    sys.path[:] = [p for p in sys.path if "ss_p135_" not in p]


def _defs_yaml(out, pkg):
    return yaml.safe_load(next((out / "src" / pkg / "defs").rglob("defs.yaml")).read_text())


# ---- Delta Lake -> dataframe_to_databricks ----------------------------------------------------------------------------------------------------
def _delta(**over):
    conf = {"config.destinationConfig.connectionString": JDBC, "config.destinationConfig.password": "<redacted>", "config.destinationConfig.table": "Sales.Orders",
            "config.destinationConfig.tableAutoCreate": True, "config.data.dataDriftEnabled": True, "config.data.cdcData": False,
            "config.data.tableKeyBeans": [{"keyColumns": []}]}
    conf.update(over)
    return _est("Delta Sink", [
        _stage("Raw_01", "x_origin_RawDataDSource", [], ["l1"], {"rawData": RAW, "dataFormat": "JSON"}),
        _stage("DatabricksDeltaLake_01", "x_destination_DatabricksDeltaLakeDTarget", ["l1"], [], conf)])


def test_delta_lake_with_a_literal_table_and_drift_is_written_by_dataframe_to_databricks(project):
    out = project(_delta(), "ss_p135_dbx")
    doc = _defs_yaml(out, "ss_p135_dbx")
    assert doc["type"] == "dagster_community_components.DataframeToDatabricksComponent"
    a = doc["attributes"]
    assert {k: a[k] for k in ("catalog", "schema", "table", "cluster_id", "mode", "merge_schema", "host_env_var", "token_env_var", "upstream_asset_key")} == {
        "catalog": "main", "schema": "sales", "table": "orders",
        "cluster_id": "{{ env.SDC_DATABRICKS_WAREHOUSE_DATABRICKSDELTALAKE_01 or 'SET_SDC_DATABRICKS_WAREHOUSE_DATABRICKSDELTALAKE_01' }}", "mode": "append", "merge_schema": True,
        "host_env_var": "SDC_DATABRICKS_HOST_DATABRICKSDELTALAKE_01", "token_env_var": "SDC_SECRET_DATABRICKSDELTALAKE_01_TOKEN", "upstream_asset_key": "ss_delta_sink"}
    code = (out / "src" / "ss_p135_dbx" / "defs" / "streamsets.py").read_text()
    assert "rt.frame_sink(" in code and "rt.delta_target(" not in code and "rt.frame(run, typed=True)" in code
    pyproject = (out / "pyproject.toml").read_text()
    assert '"dagster-community-components>=0.10.227"' in pyproject and '"databricks-sql-connector"' in pyproject
    assert pyproject.count("dagster-community-components") == 1                     # one requirement, at the highest pin
    meta = json.loads((out / "sink_components.json").read_text())
    assert meta == ["ss_delta_sink_databricksdeltalake_01"]


def test_catalog_and_schema_come_from_the_table_name():
    p = _delta(**{"config.destinationConfig.table": "orders", "config.destinationConfig.connectionString": "${databricks_jdbc_url}"}).pipelines["Delta Sink"]
    s, _, attrs, notes = cv._split_sink(p, p.topo())                  # a parameter (or redacted) JDBC URL does not matter: the connection is env-based
    assert (attrs["catalog"], attrs["schema"], attrs["table"]) == ("main", "default", "orders")
    assert any("catalog 'main' is assumed" in n for n in notes)
    p = _delta(**{"config.destinationConfig.table": "Cat.DB.t"}).pipelines["Delta Sink"]
    assert [cv._split_sink(p, p.topo())[2][k] for k in ("catalog", "schema", "table")] == ["cat", "db", "t"]


@pytest.mark.parametrize("over, why", [
    ({"config.data.cdcData": True, "config.data.tableKeyBeans": [{"table": "sales.orders", "keyColumns": ["id"]}]}, "delete_column"),
    ({"config.destinationConfig.table": "sales.${record:attribute('t')}"}, "expression"),
    ({"config.data.dataDriftEnabled": False}, "merge_schema: false"),
    ({"config.destinationConfig.table": "hive_metastore.db.t"}, "hive_metastore"),
])
def test_delta_lake_shapes_the_component_cannot_express_stay_on_the_record_graph_with_the_reason(over, why):
    p = _delta(**over).pipelines["Delta Sink"]
    assert cv._split_sink(p, p.topo()) is None
    code, notes = cv.emit(p, p.stages[1], {})
    assert code.startswith("rt.delta_target(")
    assert any(n.startswith("not the registry's dataframe_to_databricks") and why in n for n in notes), notes


class _Dbx:
    """databricks.sql stand-in: one in-memory 'warehouse' that answers the information_schema queries and records every statement and row."""
    def __init__(self, tables=None):
        self.tables = {k: list(v) for k, v in (tables or {}).items()}     # full name -> [column names]
        self.rows: dict = {}
        self.statements: list = []
        self.connects: list = []
        self._last = None

    def module(self):
        sql = types.ModuleType("databricks.sql")
        sql.connect = lambda **kw: self.connects.append(kw) or self
        pkg = types.ModuleType("databricks")
        pkg.__path__ = []
        pkg.sql = sql
        return pkg, sql

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return self

    def execute(self, sql, *a):
        self.statements.append(sql)
        m = re.search(r"table_catalog='([^']*)' AND table_schema='([^']*)' AND table_name='([^']*)'", sql)
        full = ".".join(m.groups()) if m else None
        if "information_schema.tables" in sql:
            self._last = [(1 if full in self.tables else 0,)]
        elif "information_schema.columns" in sql:
            self._last = [(c,) for c in self.tables.get(full, [])]
        elif sql.startswith(("CREATE TABLE", "CREATE OR REPLACE TABLE")):
            name, cols = re.match(r"CREATE (?:OR REPLACE )?TABLE (?:IF NOT EXISTS )?(\S+) \((.*)\)$", sql).groups()
            self.tables.setdefault(name, [c.split("`")[1] for c in cols.split(", ")])
        elif sql.startswith("ALTER TABLE") and "ADD COLUMNS" in sql:
            name, cols = re.match(r"ALTER TABLE (\S+) ADD COLUMNS \((.*)\)$", sql).groups()
            self.tables[name] += [c.split("`")[1] for c in cols.split(", ")]

    def executemany(self, sql, rows):
        self.statements.append(sql)
        name, cols = re.match(r"INSERT INTO (\S+) \((.*)\) VALUES", sql).groups()
        names = [c.strip("` ") for c in cols.split(",")]
        assert set(names) <= set(self.tables[name]), (names, self.tables[name])
        self.rows.setdefault(name, []).extend(dict(zip(names, r)) for r in rows)

    def fetchone(self):
        return self._last[0]

    def fetchall(self):
        return self._last


def _run_dbx(project, monkeypatch, pkg, dbx):
    pkgmod, sql = dbx.module()
    monkeypatch.setitem(sys.modules, "databricks", pkgmod)
    monkeypatch.setitem(sys.modules, "databricks.sql", sql)
    monkeypatch.setenv("SDC_DATABRICKS_HOST_DATABRICKSDELTALAKE_01", "adb-123.azuredatabricks.net")
    monkeypatch.setenv("SDC_SECRET_DATABRICKSDELTALAKE_01_TOKEN", "test-token")
    monkeypatch.setenv("SDC_DATABRICKS_WAREHOUSE_DATABRICKSDELTALAKE_01", "abc123")
    project(_delta(), pkg)
    defs = importlib.import_module(f"{pkg}.definitions").defs()
    r = dg.materialize(list(defs.assets), raise_on_error=False)
    assert r.success, [e for e in r.all_events if e.is_failure]
    return dbx


needs_dbx = pytest.mark.skipif(not registry_features.databricks_insert_by_name(),
                               reason="the installed dataframe_to_databricks inserts by position and does not create a table on append (needs 0.10.227, templates PR #135)")


@needs_dbx
def test_dataframe_to_databricks_creates_a_missing_table_from_typed_columns(project, monkeypatch):
    dbx = _run_dbx(project, monkeypatch, "ss_p135_dbx_new", _Dbx())
    assert dbx.connects == [{"server_hostname": "adb-123.azuredatabricks.net", "http_path": "/sql/1.0/warehouses/abc123", "access_token": "test-token"}]
    create = next(s for s in dbx.statements if s.startswith("CREATE TABLE"))
    assert create == "CREATE TABLE IF NOT EXISTS main.sales.orders (`id` BIGINT, `name` STRING, `amount` DOUBLE)"     # typed frame: not all STRING
    assert dbx.rows["main.sales.orders"] == [{"id": 1, "name": "a", "amount": 2.5}, {"id": 2, "name": "b", "amount": 4.0}]


@needs_dbx
def test_dataframe_to_databricks_adds_a_drifted_column_and_inserts_by_name(project, monkeypatch):
    dbx = _run_dbx(project, monkeypatch, "ss_p135_dbx_old", _Dbx({"main.sales.orders": ["name", "id"]}))       # an existing table, other column order, no amount
    assert "ALTER TABLE main.sales.orders ADD COLUMNS (`amount` DOUBLE)" in dbx.statements
    assert not any(s.startswith("CREATE") for s in dbx.statements)
    assert dbx.rows["main.sales.orders"][0] == {"id": 1, "name": "a", "amount": 2.5}


# ---- MongoDB origin -> mongodb_reader ---------------------------------------------------------------------------------------------------------
def _oid(when):
    import bson
    return bson.ObjectId.from_datetime(when)


def _mongo(out_dir, otype="OBJECTID", field="_id", init="2020-01-01 00:00:00"):
    return _est("Mongo Reader", [
        _stage("MongoDB_01", "x_origin_MongoDBDSource", [], ["l1"],
               {"configBean.mongoConfig.connectionString": "<redacted>", "configBean.mongoConfig.database": "shop", "configBean.mongoConfig.collection": "orders",
                "configBean.mongoConfig.authenticationType": "NONE", "configBean.offsetType": otype, "configBean.offsetField": field,
                "configBean.initialOffset": init, "configBean.batchSize": 2}),
        _stage("Expr_01", "x_processor_ExpressionDProcessor", ["l1"], ["l2"],
               {"expressionProcessorConfigs": [{"fieldToSet": "/seen", "expression": "${record:value('/n') * 10}"}]}),
        _stage("LocalFS_01", "x_destination_LocalFileSystemDTarget", ["l2"], [],
               {"configs.dataFormat": "JSON", "configs.dirPathTemplate": str(out_dir).replace("\\", "/"), "configs.uniquePrefix": "out"})])


def test_mongodb_origin_is_routed_to_the_reader_with_its_offset_type(tmp_path):
    p = _mongo(tmp_path).pipelines["Mongo Reader"]
    s, cls, attrs, notes = cv._split_origin(p, p.topo())
    assert cls == "MongodbReaderComponent"
    assert attrs == {"connection_string_env_var": "SDC_SECRET_MONGODB_01_CONNECTION_STRING", "database": "shop", "collection": "orders", "offset_field": "_id",
                     "offset_type": "objectid", "initial_offset": "5e0be1000000000000000000", "page_size": 2}
    assert attrs["initial_offset"] == str(_oid(dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc)))      # the ObjectId StreamSets builds from the date
    p = _mongo(tmp_path, "DATE", "ts").pipelines["Mongo Reader"]
    assert cv._split_origin(p, p.topo())[2]["initial_offset"] == "2020-01-01T00:00:00Z"
    p = _mongo(tmp_path, "STRING", "code", "B").pipelines["Mongo Reader"]
    assert {k: cv._split_origin(p, p.topo())[2][k] for k in ("offset_type", "initial_offset")} == {"offset_type": "string", "initial_offset": "B"}


@pytest.mark.parametrize("key, value", [("configBean.mongoConfig.authenticationType", "USER_PASS"), ("configBean.mongoConfig.connectionString", "${MONGO_URI}"),
                                        ("configBean.initialOffset", "yesterday"), ("configBean.mongoConfig.collection", "${COLL}")])
def test_mongodb_shapes_the_reader_cannot_take_stay_on_the_record_graph(tmp_path, key, value):
    p = _mongo(tmp_path).pipelines["Mongo Reader"]
    p.stages[0].conf[key] = value
    assert cv._split_origin(p, p.topo()) is None


needs_mongo = pytest.mark.skipif(not registry_features.mongo_offset_type(), reason="the installed mongodb_reader has no offset_type (needs 0.10.227, templates PR #135)")


def _run_mongo(project, monkeypatch, tmp_path, pkg, otype, field, init, docs):
    import mongomock
    import pymongo
    client = mongomock.MongoClient()
    client.shop.orders.insert_many(docs)
    monkeypatch.setattr(pymongo, "MongoClient", lambda *a, **k: client)
    monkeypatch.setenv("SDC_SECRET_MONGODB_01_CONNECTION_STRING", "mongodb://test")
    out_dir = tmp_path / f"w_{pkg}"
    out = project(_mongo(out_dir, otype, field, init), pkg)
    assert '"pymongo"' in (out / "pyproject.toml").read_text() and '"dagster-community-components>=0.10.227"' in (out / "pyproject.toml").read_text()
    code = (out / "src" / pkg / "defs" / "streamsets.py").read_text()
    assert "rt.frame_origin(" in code and "rt.mongo_origin(" not in code and "drop=[]" in code
    defs = importlib.import_module(f"{pkg}.definitions").defs()
    inst = dg.DagsterInstance.ephemeral()

    def run():
        for f in out_dir.glob("*"):
            f.unlink()
        r = dg.materialize(list(defs.assets), instance=inst, raise_on_error=False)
        assert r.success, [e for e in r.all_events if e.is_failure]
        return sorted((json.loads(x) for f in out_dir.glob("*") for x in f.read_text().splitlines()), key=lambda d: d["n"])
    return run, inst


@needs_mongo
def test_mongodb_reader_reads_after_the_objectid_built_from_the_initial_date(project, monkeypatch, tmp_path):
    utc = dt.timezone.utc
    ref = _oid(dt.datetime(2019, 6, 1, tzinfo=utc))
    docs = [{"_id": _oid(dt.datetime(2019, 12, 31, tzinfo=utc)), "n": 0}] + [{"_id": _oid(dt.datetime(2020, 1, d, tzinfo=utc)), "n": d, "ref": ref} for d in (2, 3, 4)]
    run, inst = _run_mongo(project, monkeypatch, tmp_path, "ss_p135_mongo", "OBJECTID", "_id", "2020-01-01 00:00:00", docs)
    rows = run()
    assert [r["n"] for r in rows] == [2, 3, 4]                                    # after the initial date's ObjectId, across pages of 2
    assert rows[0]["_id"] == str(docs[1]["_id"]) and rows[0]["ref"] == str(ref)   # ObjectIds as hex strings, as rt.mongo_origin gave them
    assert all(r["seen"] == r["n"] * 10 for r in rows)
    ev = inst.get_latest_materialization_event(dg.AssetKey("ss_mongo_reader_mongodb_01"))
    assert ev.asset_materialization.metadata["dagster_community_components/last_offset"].value == str(docs[-1]["_id"])
    assert run() == []                                                            # the second run starts after the stored offset


@pytest.mark.parametrize("text, survives", [("1", True), ("2.5", True), ("now-1d/d", True), ("2020-01-01T00:00:00Z", True), ("5e0be1000000000000000000", True),
                                             ("5e0123450000000000000000", False), ("1e3", False), ("1_000", False), ("True", False), ("'a'", False)])
def test_which_offsets_reach_the_reader_as_written(text, survives):
    assert cv._survives_templating(text) is survives          # Dagster's NativeTemplate literal_evals attributes: 5e0123450000000000000000 would be inf
    assert cv._offset_text(text) == (text if survives else " " + text)


@needs_mongo
def test_an_objectid_hex_that_looks_like_a_float_keeps_a_leading_space_and_still_works(project, monkeypatch, tmp_path):
    utc = dt.timezone.utc
    start = dt.datetime(2019, 12, 23, 20, 27, 49, tzinfo=utc)                    # ObjectId 5e0123450000000000000000: a float literal to Python (inf)
    assert str(_oid(start)) == "5e0123450000000000000000"
    p = _mongo(tmp_path, init="2019-12-23 20:27:49").pipelines["Mongo Reader"]
    assert cv._split_origin(p, p.topo())[2]["initial_offset"] == " 5e0123450000000000000000"
    docs = [{"_id": _oid(dt.datetime(2019, 12, 1, tzinfo=utc)), "n": 0}, {"_id": _oid(dt.datetime(2019, 12, 24, tzinfo=utc)), "n": 1}]
    run, _ = _run_mongo(project, monkeypatch, tmp_path, "ss_p135_mhex", "OBJECTID", "_id", "2019-12-23 20:27:49", docs)
    assert [r["n"] for r in run()] == [1]


def test_a_string_offset_dagster_would_rewrite_stays_on_the_record_graph(tmp_path):
    p = _mongo(tmp_path, "STRING", "code", "1e3").pipelines["Mongo Reader"]
    assert cv._split_origin(p, p.topo()) is None
    assert "templating" in cv._mongo_blocker(p.stages[0])


@needs_mongo
def test_mongodb_reader_with_a_date_offset(project, monkeypatch, tmp_path):
    docs = [{"ts": dt.datetime(2019, 12, 31), "n": 0}, {"ts": dt.datetime(2020, 1, 2, 5), "n": 1}, {"ts": dt.datetime(2020, 1, 3), "n": 2}]
    run, inst = _run_mongo(project, monkeypatch, tmp_path, "ss_p135_mdate", "DATE", "ts", "2020-01-01 00:00:00", docs)
    assert [r["n"] for r in run()] == [1, 2]
    ev = inst.get_latest_materialization_event(dg.AssetKey("ss_mongo_reader_mongodb_01"))
    assert ev.asset_materialization.metadata["dagster_community_components/last_offset"].value.startswith("2020-01-03T00:00:00")
    assert run() == []


# ---- S3 origin: client from aws_s3_resource ---------------------------------------------------------------------------------------------------
def _s3_run(rt, monkeypatch, **kw):
    s3 = FakeS3().install(monkeypatch)
    s3.put("bkt", "in/a.csv", b"x,y\n1,2\n", dt.datetime(2020, 1, 2, tzinfo=dt.timezone.utc))
    s3.put("bkt", "in/b.json", b'{"x": 1}\n')
    s3.put("bkt", "inbox/c.csv", b"x,y\n9,9\n")                                  # same leading characters, another folder: not read
    run = rt.Run(None, "t", {})
    got = []
    rt.s3_origin(run, "AmazonS3_01", lambda: "bkt", lambda: "/in", "*.csv", "DELIMITED", header=True, delimiter=",", outputs=["o"], events=[], **kw)
    run.add(rt.Stage("sink", lambda recs: got.extend(recs) or {}, inputs=["o"]))
    run.execute()
    return s3, got, run


def test_s3_origin_lists_and_reads_through_the_registry_resource(monkeypatch):
    import streamsets_to_dagster.runtime as rt
    s3, got, run = _s3_run(rt, monkeypatch, key_fn=lambda: "AKIDTEST", secret_fn=lambda: "test-secret")
    assert [r.value for r in got] == [{"x": "1", "y": "2"}]
    assert got[0].attrs["Name"] == "in/a.csv" and got[0].attrs["ETag"] == "etag-in/a.csv" and got[0].attrs["Content-Length"] == "8"
    assert s3.reads == ["in/a.csv"] and run.offsets_out["AmazonS3_01"] == "2020-01-02 00:00:00+00:00"
    assert (s3.sessions[0]["aws_access_key_id"], s3.sessions[0]["aws_secret_access_key"]) == ("AKIDTEST", "test-secret")
    assert s3.sessions[0]["endpoint_url"] is None


@pytest.mark.skipif(not registry_features.s3_addressing_style(), reason="the installed aws_s3_resource has no addressing_style (needs 0.10.227, templates PR #135)")
def test_s3_origin_with_a_custom_endpoint_uses_path_style_addressing(monkeypatch):
    import streamsets_to_dagster.runtime as rt
    s3, got, _ = _s3_run(rt, monkeypatch, endpoint_fn=lambda: "http://minio:9000", path_style=True)
    assert [r.value for r in got] == [{"x": "1", "y": "2"}]
    assert s3.sessions[0]["endpoint_url"] == "http://minio:9000" and s3.addressing_style(0) == "path"


@pytest.mark.skipif(registry_features.s3_addressing_style(), reason="only meaningful on a registry without addressing_style")
def test_s3_origin_with_path_style_on_an_older_registry_fails_loudly(monkeypatch):
    import streamsets_to_dagster.runtime as rt
    with pytest.raises(Exception, match="0.10.227"):
        _s3_run(rt, monkeypatch, path_style=True)


def test_s3_project_depends_on_dagster_aws_and_the_next_registry(project, fix):
    from streamsets_to_dagster.loader import load
    est = load(fix / "AWS Marketplace Data - Disbursed.json")
    out = project(est, "ss_p135_s3")
    text = (out / "pyproject.toml").read_text()
    assert '"dagster-aws"' in text and '"dagster-community-components>=0.10.227"' in text and '"s3fs"' not in text
