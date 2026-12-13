"""Routes opened by the registry fixes released in dagster-community-components 0.10.227 (templates PRs #138-#148), one block per row of the StreamSets
section of skills/REGISTRY-ADOPTION-PLAN.md. External services are faked: databricks.sql and snowflake.connector (recording cursors), Elasticsearch (a client
class), MongoDB (mongomock), S3 (pandas writers captured), Salesforce (requests), and the JDBC databases are sqlite."""
import importlib
import json
import re
import sys
import types

import dagster as dg
import pandas as pd
import pytest
import sqlalchemy as sa
import yaml

from streamsets_to_dagster import convert as cv
from streamsets_to_dagster.loader import parse_pipeline
from streamsets_to_dagster.model import Estate

from test_registry_pr135_routes import JDBC, _Dbx

PFX = "ss_p227_"


def _est(title, stages, constants=None):
    est = Estate()
    conf = [{"name": "executionMode", "value": "STANDALONE"}]
    if constants:
        conf.append({"name": "constants", "value": [{"key": k, "value": v} for k, v in constants.items()]})
    est.pipelines[title] = parse_pipeline({"pipelineId": "p", "title": title, "configuration": conf, "stages": stages}, "test")
    return est


def _stage(inst, name, ins, outs, conf, events=()):
    return {"instanceName": inst, "stageName": name, "library": "lib", "inputLanes": ins, "outputLanes": outs, "eventLanes": list(events),
            "configuration": [{"name": k, "value": v} for k, v in conf.items()]}


def _raw(rows):
    return _stage("Raw_01", "x_origin_RawDataDSource", [], ["l1"], {"rawData": "".join(json.dumps(r) + "\n" for r in rows), "dataFormat": "JSON"})


def _with_op_header(dest, rows):
    """Raw rows carrying `op` -> sdc.operation.type header (Expression Evaluator) -> drop /op (Field Remover) -> dest: records as a CDC origin gives them."""
    return [_raw(rows),
            _stage("Expr_01", "x_processor_ExpressionDProcessor", ["l1"], ["l2"],
                   {"headerAttributeConfigs": [{"attributeToSet": "sdc.operation.type", "headerAttributeExpression": "${record:value('/op')}"}]}),
            _stage("Remove_01", "x_processor_FieldFilterDProcessor", ["l2"], ["l3"], {"filterOperation": "REMOVE", "fields": ["/op"]}),
            {**dest, "inputLanes": ["l3"]}]


@pytest.fixture
def project(tmp_path):
    def build(est, pkg):
        out = tmp_path / pkg
        cv.write_project(cv.convert(est, pkg), out, pkg)
        sys.path.insert(0, str(out / "src"))
        return out
    yield build
    for m in [m for m in sys.modules if m.startswith(PFX)]:
        del sys.modules[m]
    sys.path[:] = [p for p in sys.path if PFX not in p]


def _yaml(out, pkg, cls=None):
    docs = [yaml.safe_load(f.read_text(encoding="utf-8")) for f in (out / "src" / pkg / "defs").rglob("defs.yaml")]
    return next(d for d in docs if cls is None or d["type"].endswith(cls))


def _set_yaml(out, pkg, cls, **attrs):
    for f in (out / "src" / pkg / "defs").rglob("defs.yaml"):
        d = yaml.safe_load(f.read_text(encoding="utf-8"))
        if d["type"].endswith(cls):
            d["attributes"].update(attrs)
            f.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")


def _materialize(pkg, inst=None):
    defs = importlib.import_module(f"{pkg}.definitions").defs()
    r = dg.materialize(list(defs.assets), instance=inst or dg.DagsterInstance.ephemeral(), raise_on_error=False)
    assert r.success, [str(e.event_specific_data)[:2000] for e in r.all_events if e.is_failure]
    return r


def _pins(out):
    text = (out / "pyproject.toml").read_text(encoding="utf-8")
    assert '"dagster-community-components>=0.10.227"' in text and text.count("dagster-community-components") == 1
    return text


# ---- row 1: Delta Lake CDC -> dataframe_to_databricks mode upsert + operation_column ----------------------------------------------------------
ROWS = [{"id": 1, "name": "a", "op": 1}, {"id": 2, "name": "b", "op": 2}, {"id": 3, "name": "c", "op": 3}, {"id": 4, "name": "d", "op": 4}]


def _delta_cdc(keys=({"table": "sales.orders", "keyColumns": ["id"]},)):
    dest = _stage("DatabricksDeltaLake_01", "x_destination_DatabricksDeltaLakeDTarget", [], [],
                  {"config.destinationConfig.connectionString": JDBC, "config.destinationConfig.password": "<redacted>", "config.destinationConfig.table": "Sales.Orders",
                   "config.destinationConfig.tableAutoCreate": True, "config.data.dataDriftEnabled": True, "config.data.cdcData": True,
                   "config.data.tableKeyBeans": list(keys)})
    return _est("Delta CDC", _with_op_header(dest, ROWS))


def test_delta_lake_cdc_runs_as_dataframe_to_databricks_with_the_op_code_column(project, monkeypatch):
    out = project(_delta_cdc(), PFX + "dbx")
    a = _yaml(out, PFX + "dbx")["attributes"]
    assert {k: a[k] for k in ("mode", "upsert_key_columns", "operation_column", "strip_delete_column", "merge_schema")} == {
        "mode": "upsert", "upsert_key_columns": ["id"], "operation_column": "__sdc_operation_type", "strip_delete_column": True, "merge_schema": True}
    code = (out / "src" / (PFX + "dbx") / "defs" / "streamsets.py").read_text(encoding="utf-8")
    assert "cols={'__sdc_operation_type': lambda rec=None, f=None: rec.attrs.get('sdc.operation.type', '1')}" in code and "rt.delta_target(" not in code
    _pins(out)
    dbx = _Dbx({"main.sales.orders": ["id", "name"]})
    pkgmod, sql = dbx.module()
    monkeypatch.setitem(sys.modules, "databricks", pkgmod)
    monkeypatch.setitem(sys.modules, "databricks.sql", sql)
    for k, v in (("SDC_DATABRICKS_HOST_DATABRICKSDELTALAKE_01", "adb"), ("SDC_SECRET_DATABRICKSDELTALAKE_01_TOKEN", "t"), ("SDC_DATABRICKS_WAREHOUSE_DATABRICKSDELTALAKE_01", "w")):
        monkeypatch.setenv(k, v)
    _materialize(PFX + "dbx")
    stage = next(n for n in dbx.tables if "_stage_" in n)
    staged = dbx.rows[stage]
    assert [(r["id"], str(r["__sdc_operation_type"]), r["__dagster_delete"], r["__dagster_update"]) for r in staged] == [
        (1, "1", 0, 0), (2, "2", 1, 0), (3, "3", 0, 1), (4, "4", 0, 0)]                     # codes 1-4 -> insert, delete, update, upsert
    stmts = [s for s in dbx.statements if not s.startswith(("SELECT", "INSERT INTO"))]
    assert any(s.startswith("DELETE FROM main.sales.orders WHERE EXISTS") and "`__dagster_delete` = 1" in s for s in stmts)
    assert any(s.startswith(f"DELETE FROM {stage} WHERE `__dagster_update` = 1 AND NOT EXISTS") for s in stmts)   # update-only rows never insert
    merge = next(s for s in stmts if s.startswith("MERGE INTO main.sales.orders"))
    assert "ON t.`id` = s.`id`" in merge and "__sdc_operation_type" not in merge and "__dagster" not in merge     # the code is not written to the table
    assert not any("ADD COLUMNS" in s for s in stmts)                                       # nor added to it as a drifted column


def test_delta_lake_cdc_without_keys_for_its_table_stays_on_the_record_graph():
    p = _delta_cdc(keys=({"table": "sales.other", "keyColumns": ["id"]},)).pipelines["Delta CDC"]
    assert cv._split_sink(p, p.topo()) is None
    _, notes = cv.emit(p, p.stage("DatabricksDeltaLake_01"), {})
    assert any("key columns for table 'Sales.Orders'" in n for n in notes)
    p = _delta_cdc(keys=({"keyColumns": ["id"]},)).pipelines["Delta CDC"]                     # one bean without a table applies to every table
    assert cv._split_sink(p, p.topo())[2]["upsert_key_columns"] == ["id"]


# ---- row 2: Elasticsearch origin: basic auth, query_mode substitute, date offsets, offsets as written ------------------------------------------
class _ES:
    calls: list = []
    docs = [{"ts": t, "v": f"d{t}"} for t in (1, 2, 3)]

    def __init__(self, **kw):
        _ES.calls.append(("connect", kw))

    def search(self, index, body, size, **kw):
        _ES.calls.append(("search", json.loads(json.dumps(body))))
        q = json.dumps(body["query"])
        gt = int(re.search(r'"gt": "?(\d+)', q).group(1)) if '"gt"' in q else 0
        after = (body.get("search_after") or [None])[0]
        hits = [d for d in self.docs if d["ts"] > gt and (after is None or d["ts"] > after)][:size]
        return {"hits": {"hits": [{"_id": f"i{d['ts']}", "_score": 1.0, "_source": d, "sort": [d["ts"], f"i{d['ts']}"]} for d in hits]}}


def _es_origin(query, init="1", **conf):
    return _est("ES Sub", [
        _stage("Elasticsearch_01", "x_origin_ElasticsearchDSource", [], ["l1"],
               {"conf.httpUris": ["http://es.example:9200"], "conf.index": "events", "conf.isIncrementalMode": True, "conf.offsetField": "ts",
                "conf.initialOffset": init, "conf.maxBatchSize": 10, "conf.query": query, **conf}),
        _stage("Trash_01", "x_destination_NullDTarget", ["l1"], [], {})])


SUB_Q = '{"query": {"bool": {"should": [{"range": {"ts": {"gt": ${OFFSET}}}}, {"term": {"v": "x${OFFSET}"}}]}}}'


def test_elasticsearch_origin_with_basic_auth_and_a_substituted_query_runs_on_the_reader(project, monkeypatch):
    import elasticsearch
    monkeypatch.setattr(elasticsearch, "Elasticsearch", _ES)
    _ES.calls = []
    monkeypatch.setenv("SDC_SECRET_ELASTICSEARCH_01_USERNAME", "elastic")
    monkeypatch.setenv("SDC_SECRET_ELASTICSEARCH_01_PASSWORD", "test-pw")
    out = project(_es_origin(SUB_Q, **{"conf.useSecurity": True}), PFX + "es")
    a = _yaml(out, PFX + "es")["attributes"]
    assert (a["query_mode"], a["initial_offset"], a["username_env_var"], a["password_env_var"]) == (
        "substitute", "1", "SDC_SECRET_ELASTICSEARCH_01_USERNAME", "SDC_SECRET_ELASTICSEARCH_01_PASSWORD")
    assert a["query"] == {"query": {"bool": {"should": [{"range": {"ts": {"gt": "${OFFSET}"}}}, {"term": {"v": "x${OFFSET}"}}]}}}
    _pins(out)
    _materialize(PFX + "es")
    assert _ES.calls[0][1]["basic_auth"] == ("elastic", "test-pw")
    q = next(c[1] for c in _ES.calls if c[0] == "search")["query"]
    assert q == {"bool": {"should": [{"range": {"ts": {"gt": 1}}}, {"term": {"v": "x1"}}]}}      # the offset text, unquoted where the stage had it unquoted


def test_a_numeric_initial_offset_written_unquoted_loads(project, monkeypatch):
    import elasticsearch
    monkeypatch.setattr(elasticsearch, "Elasticsearch", _ES)
    _ES.calls = []
    out = project(_es_origin('{"query": {"range": {"ts": {"gt": ${OFFSET}}}}}'), PFX + "es1")
    f = next((out / "src" / (PFX + "es1") / "defs").rglob("defs.yaml"))
    f.write_text(f.read_text(encoding="utf-8").replace("initial_offset: '1'", "initial_offset: 1"), encoding="utf-8")
    assert "initial_offset: 1\n" in f.read_text(encoding="utf-8")
    _materialize(PFX + "es1")
    assert next(c[1] for c in _ES.calls if c[0] == "search")["query"]["bool"]["filter"][0]["range"]["ts"]["gt"] == 1


@pytest.mark.parametrize("init, otype", [("now-1d/d", "date"), ("2020-01-01T00:00:00Z", "date"), ("abc", "string"), ("1e3", None), ("7", None)])
def test_elasticsearch_offsets_keep_their_text_and_get_an_offset_type(init, otype):
    p = _es_origin('{"query": {"range": {"ts": {"gt": "${OFFSET}"}}}}', init).pipelines["ES Sub"]
    a = cv._split_origin(p, p.topo())[2]
    assert a["initial_offset"] == init and a.get("offset_type") == otype                       # no leading-space workaround (templates PR #148)


# ---- row 4: JDBC Producer UPDATE / DELETE / UPSERT -> dataframe_to_table operation + key_columns ---------------------------------------------
def _jdbc(op, rows):
    return _est("JDBC Op", [_raw(rows), _stage("JDBCProducer_01", "x_destination_JdbcDTarget", ["l1"], [],
                                                {"hikariConfigBean.connectionString": "jdbc:postgresql://db/x", "tableNameTemplate": "people",
                                                 "changeLogFormat": "NONE", "defaultOperation": op})])


@pytest.mark.parametrize("op, rows, want", [
    ("UPSERT", [{"id": 1, "name": "ANN"}, {"id": 3, "name": "cy"}], [(1, "ANN"), (2, "bo"), (3, "cy")]),
    ("DELETE", [{"id": 2, "name": "bo"}], [(1, "ann")]),
    ("UPDATE", [{"id": 2, "name": "BO"}, {"id": 9, "name": "zz"}], [(1, "ann"), (2, "BO")]),
])
def test_jdbc_producer_operations_run_on_dataframe_to_table_once_the_key_is_set(project, monkeypatch, tmp_path, op, rows, want):
    pkg = f"{PFX}jdbc_{op.lower()}"
    out = project(_jdbc(op, rows), pkg)
    a = _yaml(out, pkg)["attributes"]
    assert (a["operation"], a["key_columns"]) == (op.lower(), ["SET_PRIMARY_KEY"])          # StreamSets reads the primary key from the table: not in the export
    _pins(out)
    url = f"sqlite:///{tmp_path / (op + '.db')}"
    with sa.create_engine(url).begin() as c:
        c.execute(sa.text("CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT)"))
        c.execute(sa.text("INSERT INTO people VALUES (1, 'ann'), (2, 'bo')"))
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCPRODUCER_01", url)
    defs = importlib.import_module(f"{pkg}.definitions").defs()
    r = dg.materialize(list(defs.assets), raise_on_error=False)
    assert not r.success                                                                       # the placeholder fails loudly
    _set_yaml(out, pkg, "DataframeToTableComponent", key_columns=["id"])
    for m in [m for m in sys.modules if m.startswith(pkg)]:
        del sys.modules[m]
    _materialize(pkg)
    with sa.create_engine(url).connect() as c:
        assert [tuple(x) for x in c.execute(sa.text("SELECT id, name FROM people ORDER BY id"))] == want


# ---- row 5: JDBC Query executor / Lookup through sql_url_resource execute() with no_parameters ------------------------------------------------
def test_jdbc_query_executor_and_lookup_send_the_sql_as_written(tmp_path):
    import streamsets_to_dagster.runtime as rt
    url = f"sqlite:///{tmp_path / 'q.db'}"
    eng = sa.create_engine(url)
    with eng.begin() as c:
        c.execute(sa.text("CREATE TABLE t (name TEXT)"))
        c.execute(sa.text("INSERT INTO t VALUES ('ab'), ('ba'), ('a%')"))
    seen = []
    orig = rt.sql_resource

    def spy(u, no_parameters=False):
        res = orig(u, no_parameters=no_parameters)
        e = res.get_engine()
        sa.event.listen(e, "before_cursor_execute", lambda conn, cur, stmt, params, ctx, many: seen.append((stmt, params, ctx.execution_options.get("no_parameters"))))
        object.__setattr__(res, "get_engine", lambda: e)
        return res
    rt.sql_resource = spy
    try:
        run = rt.Run(None, "t", {})
        got = []
        run.add(rt.Stage("src", gen=lambda: iter([{"o": [rt.Record({"k": "a"})]}]), outputs=["o"]))
        rt.jdbc_lookup(run, "Lookup_01", lambda: url, lambda r: "SELECT count(*) AS n FROM t WHERE name LIKE 'a%'", [("n", "/n")], "FIRST_ONLY", "PASS_RECORD_ON",
                       inputs=["o"], outputs=["l"])
        run.add(rt.Stage("sink", lambda recs: got.extend(recs) or {}, inputs=["l"]))
        stats = run.execute()
        run2 = rt.Run(None, "t", {})
        run2.add(rt.Stage("src", gen=lambda: iter([{"o": [rt.Record({"k": "b"})]}]), outputs=["o"]))
        rt.jdbc_query_executor(run2, "Exec_01", lambda: url, [lambda r: "DELETE FROM t WHERE name LIKE 'b%'"], inputs=["o"])
        assert not run2.execute()["error_records"]
    finally:
        rt.sql_resource = orig
    assert not stats["error_records"], (stats, getattr(run, "error_log", None))
    assert got[0].value["n"] == 2
    assert ("SELECT count(*) AS n FROM t WHERE name LIKE 'a%'", (), True) in seen and ("DELETE FROM t WHERE name LIKE 'b%'", (), True) in seen
    with eng.connect() as c:
        assert sorted(x[0] for x in c.execute(sa.text("SELECT name FROM t"))) == ["a%", "ab"]          # committed


# ---- row 6: S3 origin: the project loads without dagster-aws ------------------------------------------------------------------------------
def test_s3_project_loads_without_dagster_aws(project, fix, monkeypatch):
    from streamsets_to_dagster.loader import load
    monkeypatch.setitem(sys.modules, "dagster_aws", None)
    monkeypatch.setitem(sys.modules, "dagster_aws.s3", None)
    out = project(load(fix / "AWS Marketplace Data - Disbursed.json"), PFX + "s3load")
    defs = importlib.import_module(f"{PFX}s3load.definitions").defs()
    assert list(defs.assets)
    from dagster_community_components.resources.aws_s3_resource.component import S3ResourceComponent
    assert S3ResourceComponent(resource_key="s3", addressing_style="path").build_defs(None).resources["s3"] is not None      # the deferred resource (templates PR #141)
    assert '"dagster-aws"' in (out / "pyproject.toml").read_text(encoding="utf-8")                            # still needed to read: the deferred resource imports it on first use


# ---- row 7: JDBC Query Consumer -> database_query offset_column + initial_offset ---------------------------------------------------------------
def _jdbc_consumer(out_dir, **conf):
    return _est("JDBC Query", [
        _stage("JDBCQuery_01", "x_origin_JdbcDSource", [], ["l1"],
               {"hikariConfigBean.connectionString": "jdbc:postgresql://db/x", "query": "SELECT id, v FROM src WHERE id > ${OFFSET} ORDER BY id",
                "isIncrementalMode": True, "offsetColumn": "id", "initialOffset": "0", **conf}),
        _stage("LocalFS_01", "x_destination_LocalFileSystemDTarget", ["l1"], [],
               {"configs.dataFormat": "JSON", "configs.dirPathTemplate": str(out_dir).replace("\\", "/"), "configs.uniquePrefix": "out"})])


def test_jdbc_query_consumer_reads_only_new_rows_on_the_second_run(project, monkeypatch, tmp_path):
    out_dir = tmp_path / "w"
    out = project(_jdbc_consumer(out_dir), PFX + "jq")
    a = _yaml(out, PFX + "jq")["attributes"]
    assert (a["offset_column"], a["initial_offset"], a["database_url_env_var"]) == ("id", "0", "SDC_SQLALCHEMY_URL_JDBCQUERY_01")
    assert "rt.frame_origin(" in (out / "src" / (PFX + "jq") / "defs" / "streamsets.py").read_text(encoding="utf-8")
    _pins(out)
    url = f"sqlite:///{tmp_path / 's.db'}"
    eng = sa.create_engine(url)
    with eng.begin() as c:
        c.execute(sa.text("CREATE TABLE src (id INTEGER, v TEXT)"))
        c.execute(sa.text("INSERT INTO src VALUES (1, 'a'), (2, 'b')"))
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCQUERY_01", url)
    inst = dg.DagsterInstance.ephemeral()

    def run():
        for f in out_dir.glob("*"):
            f.unlink()
        _materialize(PFX + "jq", inst)
        return sorted(json.loads(x)["id"] for f in out_dir.glob("*") for x in f.read_text(encoding="utf-8").splitlines())
    assert run() == [1, 2]
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO src VALUES (3, 'c')"))
    assert run() == [3]


@pytest.mark.parametrize("conf, why", [({"query": "SELECT * FROM src WHERE id > '${OFFSET}'"}, "quoted"), ({"offsetColumn": "t.id"}, "offset column"),
                                       ({"query": "SELECT * FROM ${TABLE} WHERE id > ${OFFSET}"}, "expression")])
def test_jdbc_query_consumer_shapes_the_component_cannot_take_stay_a_stub_with_the_reason(tmp_path, conf, why):
    p = _jdbc_consumer(tmp_path, **conf).pipelines["JDBC Query"]
    assert cv._split_origin(p, p.topo()) is None
    with pytest.raises(cv._Stub, match=why):
        cv.emit(p, p.stages[0], {})


def test_jdbc_query_consumer_in_full_mode_runs_the_query_unchanged(tmp_path):
    p = _jdbc_consumer(tmp_path, isIncrementalMode=False, query="SELECT * FROM src").pipelines["JDBC Query"]
    a = cv._split_origin(p, p.topo())[2]
    assert a == {"database_url_env_var": "SDC_SQLALCHEMY_URL_JDBCQUERY_01", "query": "SELECT * FROM src"}


# ---- row 8: Snowflake and MongoDB destinations in CDC mode ------------------------------------------------------------------------------------
class _Snow:
    def __init__(self):
        self.statements, self.staged, self.connects = [], {}, []

    def install(self, monkeypatch):
        pkg, conn_mod, tools = (types.ModuleType(n) for n in ("snowflake", "snowflake.connector", "snowflake.connector.pandas_tools"))
        pkg.__path__, conn_mod.__path__ = [], []
        conn_mod.connect = lambda **kw: self.connects.append(kw) or self
        tools.write_pandas = lambda conn, df, name, **kw: self.staged.setdefault(name, df.copy()) is not None and (True, 1, len(df), None)
        pkg.connector, conn_mod.pandas_tools = conn_mod, tools
        for n, m in (("snowflake", pkg), ("snowflake.connector", conn_mod), ("snowflake.connector.pandas_tools", tools)):
            monkeypatch.setitem(sys.modules, n, m)

    def cursor(self):
        return self

    def execute(self, sql, *a):
        self.statements.append(sql)

    def fetchone(self):
        return (1,)                                     # the target table exists

    def close(self):
        pass


def test_snowflake_cdc_runs_as_dataframe_to_snowflake_with_op_codes(project, monkeypatch):
    dest = _stage("Snowflake_01", "x_destination_SnowflakeDTarget", [], [],
                  {"config.snowflake.snowflakeConnection.account": "acme-xy12", "config.snowflake.snowflakeConnection.user": "loader",
                   "config.snowflake.snowflakeConnection.password": "<redacted>", "config.snowflake.database": "DB", "config.snowflake.schema": "PUBLIC",
                   "config.snowflake.warehouse": "WH", "config.snowflake.table": "orders", "config.data.cdcData": True, "config.data.dataDriftEnabled": False,
                   "config.data.tableKeyBeans": [{"table": "orders", "keyColumns": ["id"]}]})
    out = project(_est("Snow CDC", _with_op_header(dest, ROWS)), PFX + "snow")
    a = _yaml(out, PFX + "snow")["attributes"]
    assert {k: a[k] for k in ("table", "database", "schema", "warehouse", "if_exists", "upsert_key_columns", "operation_column", "strip_delete_column")} == {
        "table": "orders", "database": "DB", "schema": "PUBLIC", "warehouse": "WH", "if_exists": "upsert", "upsert_key_columns": ["id"],
        "operation_column": "__sdc_operation_type", "strip_delete_column": True}
    assert '"snowflake-connector-python[pandas]"' in _pins(out)
    snow = _Snow()
    snow.install(monkeypatch)
    for k, v in (("SDC_SNOWFLAKE_ACCOUNT_SNOWFLAKE_01", "acme-xy12"), ("SDC_SNOWFLAKE_USER_SNOWFLAKE_01", "loader"), ("SDC_SECRET_SNOWFLAKE_01_PASSWORD", "pw")):
        monkeypatch.setenv(k, v)
    _materialize(PFX + "snow")
    assert snow.connects[0]["account"] == "acme-xy12" and snow.connects[0]["database"] == "DB"
    df = next(iter(snow.staged.values()))
    assert list(df["__DAGSTER_DELETE"]) == [0, 1, 0, 0] and list(df["__DAGSTER_UPDATE"]) == [0, 0, 1, 0]
    assert any("DELETE FROM ORDERS AS t USING" in s and '"__DAGSTER_DELETE" = 1' in s for s in snow.statements)
    merge = next(s for s in snow.statements if s.startswith("MERGE"))
    assert "__SDC_OPERATION_TYPE" not in merge and "__DAGSTER" not in merge


def test_snowflake_with_data_drift_stays_on_the_record_graph():
    dest = _stage("Snowflake_01", "x_destination_SnowflakeDTarget", ["l1"], [],
                  {"config.snowflake.snowflakeConnection.account": "a", "config.snowflake.table": "orders", "config.data.dataDriftEnabled": True})
    p = _est("Snow", [_raw(ROWS), dest]).pipelines["Snow"]
    assert cv._split_sink(p, p.topo()) is None


def test_mongodb_destination_applies_op_codes_with_mongodb_writer(project, monkeypatch):
    import mongomock
    import pymongo
    client = mongomock.MongoClient()
    client.shop.orders.insert_many([{"id": 2, "name": "old"}, {"id": 3, "name": "old"}])
    monkeypatch.setattr(pymongo, "MongoClient", lambda *a, **k: client)
    monkeypatch.setenv("SDC_SECRET_MONGODB_01_CONNECTION_STRING", "mongodb://test")

    def bulk_write(self, ops, **kw):                    # mongomock's bulk API rejects the `sort` pymongo 4.11+ passes; apply the same operations one by one
        for op in ops:
            if type(op).__name__ == "DeleteOne":
                self.delete_one(op._filter)
            else:
                self.update_one(op._filter, op._doc, upsert=op._upsert)
    monkeypatch.setattr(mongomock.collection.Collection, "bulk_write", bulk_write)
    dest = _stage("MongoDB_01", "x_destination_MongoDBDTarget", [], [],
                  {"configBean.mongoConfig.connectionString": "<redacted>", "configBean.mongoConfig.database": "shop", "configBean.mongoConfig.collection": "orders",
                   "configBean.mongoConfig.authenticationType": "NONE", "configBean.uniqueKeyField": "/id", "configBean.isUpsert": False})
    rows = [{"id": 1, "name": "new", "op": 1}, {"id": 2, "name": "x", "op": 2}, {"id": 3, "name": "upd", "op": 3}, {"id": 5, "name": "nope", "op": 3},
            {"id": 4, "name": "up", "op": 4}]
    out = project(_est("Mongo CDC", _with_op_header(dest, rows)), PFX + "mongo")
    a = _yaml(out, PFX + "mongo")["attributes"]
    assert (a["if_exists"], a["upsert_key"], a["operation_column"], a["strip_delete_column"]) == ("upsert", "id", "__sdc_operation_type", True)
    assert '"pymongo"' in _pins(out)
    _materialize(PFX + "mongo")
    docs = sorted(({k: v for k, v in d.items() if k != "_id"} for d in client.shop.orders.find()), key=lambda d: d["id"])
    assert docs == [{"id": 1, "name": "new"}, {"id": 3, "name": "upd"}, {"id": 4, "name": "up"}]      # 2 deleted, 5 (update, no match) not inserted, no op column


# ---- row 9: Elasticsearch destination: per-row index and op type -----------------------------------------------------------------------------
def test_elasticsearch_destination_routes_each_row_to_its_index_and_operation(project, monkeypatch):
    import elasticsearch
    import elasticsearch.helpers
    sent = []
    monkeypatch.setattr(elasticsearch, "Elasticsearch", lambda *a, **k: object())
    monkeypatch.setattr(elasticsearch.helpers, "bulk", lambda es, actions, **kw: (sent.extend(actions), (len(sent), []))[1])
    monkeypatch.setenv("SDC_ES_URL", "http://es:9200")
    dest = _stage("Elasticsearch_02", "x_destination_ElasticSearchDTarget", [], [],
                  {"uris": ["es.example:9300"], "indexTemplate": "logs-${record:value('/kind')}", "docIdTemplate": "${record:value('/id')}", "defaultOperation": "INDEX"})
    rows = [{"id": 1, "kind": "a", "op": 1}, {"id": 2, "kind": "b", "op": 2}, {"id": 3, "kind": "a", "op": 4}]
    out = project(_est("ES Sink", _with_op_header(dest, rows)), PFX + "esd")
    a = _yaml(out, PFX + "esd")["attributes"]
    assert (a["index_column"], a["op_type_column"], a["id_field"], a["default_op_type"], a["drop_routing_columns"]) == (
        "__sdc_es_index", "__sdc_operation_type", "id", "index", True)
    _pins(out)
    _materialize(PFX + "esd")
    assert [(x["_index"], x.get("_op_type", "index"), x["_id"]) for x in sent] == [("logs-a", "create", "1"), ("logs-b", "delete", "2"), ("logs-a", "update", "3")]
    assert sent[0]["_source"] == {"id": 1, "kind": "a"} and sent[2]["doc"] == {"id": 3, "kind": "a"} and sent[2]["doc_as_upsert"]   # routing columns dropped


def test_elasticsearch_destination_with_a_computed_document_id_stays_in_the_record_graph():
    dest = _stage("Elasticsearch_02", "x_destination_ElasticSearchDTarget", ["l1"], [],
                  {"uris": ["es:9300"], "indexTemplate": "logs", "docIdTemplate": "${record:value('/a')}-${record:value('/b')}"})
    p = _est("ES", [_raw(ROWS), dest]).pipelines["ES"]
    assert cv._split_sink(p, p.topo()) is None


# ---- row 10: S3 destination: literal bucket and {row.<column>} keys -------------------------------------------------------------------------
def test_s3_destination_writes_one_object_per_partition_value(project, monkeypatch):
    written = []
    monkeypatch.setattr(pd.DataFrame, "to_json", lambda self, path=None, **kw: written.append((path, self.to_dict("records"), kw)))
    dest = _stage("AmazonS3_02", "x_destination_AmazonS3DTarget", ["l1"], [],
                  {"s3TargetConfigBean.s3Config.bucketTemplate": "my-bucket", "s3TargetConfigBean.s3Config.commonPrefix": "out/",
                   "s3TargetConfigBean.partitionTemplate": "region=${record:value('/region')}", "s3TargetConfigBean.fileNamePrefix": "sdc",
                   "s3TargetConfigBean.fileNameSuffix": "json", "s3TargetConfigBean.dataFormat": "JSON", "s3TargetConfigBean.s3Config.region": "US_EAST_1"})
    out = project(_est("S3 Sink", [_raw([{"id": 1, "region": "eu"}, {"id": 2, "region": "us"}, {"id": 3, "region": "eu"}]), dest]), PFX + "s3d")
    a = _yaml(out, PFX + "s3d")["attributes"]
    assert a["bucket"] == "my-bucket" and a["key"] == "out/region={row.region}/sdc-{run_id}.json" and a["format"] == "json" and a["aws_region"] == "us-east-1"
    assert '"s3fs"' in _pins(out)
    r = _materialize(PFX + "s3d")
    run_id = r.run_id
    assert sorted((p, [x["id"] for x in rows]) for p, rows, _ in written) == [
        (f"s3://my-bucket/out/region=eu/sdc-{run_id}.json", [1, 3]), (f"s3://my-bucket/out/region=us/sdc-{run_id}.json", [2])]
    assert all(kw.get("lines") for _, _, kw in written)


@pytest.mark.parametrize("over", [{"s3TargetConfigBean.s3Config.bucketTemplate": "${BUCKET}"}, {"s3TargetConfigBean.partitionTemplate": "${YYYY()}"},
                                  {"s3TargetConfigBean.dataFormat": "AVRO"}, {"s3TargetConfigBean.compress": True}])
def test_s3_destination_shapes_the_component_cannot_take_stay_a_stub(over):
    conf = {"s3TargetConfigBean.s3Config.bucketTemplate": "b", "s3TargetConfigBean.dataFormat": "JSON", **over}
    p = _est("S3", [_raw(ROWS), _stage("AmazonS3_02", "x_destination_AmazonS3DTarget", ["l1"], [], conf)]).pipelines["S3"]
    assert cv._split_sink(p, p.topo()) is None
    with pytest.raises(cv._Stub, match="dataframe_to_s3"):
        cv.emit(p, p.stages[1], {})


# ---- row 11: XML Flattener stays generated code: xml_parser names its columns differently ------------------------------------------------
def test_xml_parser_streamsets_flatten_names_differ_from_the_record_runtime():
    """Not adopted: kept as evidence. The record runtime follows IBM's documented XML Flattener examples (root element in every name, (n) only on repeated
    siblings); xml_parser `streamsets_flatten` leaves the root out and indexes every element. Neither was checked against a Data Collector."""
    import streamsets_to_dagster.runtime as rt
    xml = "<order id='7'><item sku='a'>x</item><item>y</item><note>n</note></order>"
    run, got = rt.Run(None, "t", {}), []
    run.add(rt.Stage("src", gen=lambda: iter([{"o": [rt.Record({"xml": xml})]}]), outputs=["o"]))
    rt.xml_flatten(run, "XMLFlattener_01", "/xml", None, ".", "#", False, False, False, None, inputs=["o"], outputs=["l"])
    run.add(rt.Stage("sink", lambda recs: got.extend(recs) or {}, inputs=["l"]))
    run.execute()
    assert sorted(got[0].value) == ["order#id", "order.item(0)", "order.item(0)#sku", "order.item(1)", "order.note"]
    from dagster_community_components.assets.transforms.xml_parser.component import XmlParser

    @dg.asset(name="u")
    def u():
        return pd.DataFrame([{"xml": xml}])
    comp = XmlParser(asset_name="x", upstream_asset_key="u", xml_column="xml", streamsets_flatten=True)
    r = dg.materialize([u, *comp.build_defs(None).assets])
    df = r.asset_value("x")
    assert sorted(c for c in df.columns if c != "xml") == ["#id", "item(0)", "item(0)#sku", "item(1)", "note(0)"]


# ---- row 12: Salesforce origin logs in with SOAP (salesforce_resource auth_mode: soap) -------------------------------------------------------
def test_salesforce_origin_logs_in_with_soap_and_uses_the_session_as_bearer(monkeypatch):
    import requests
    import streamsets_to_dagster.runtime as rt
    posts, gets = [], []

    class R:
        def __init__(self, status=200, content=b"", payload=None):
            self.status_code, self.content, self._p, self.text = status, content, payload, content.decode() if content else ""

        def json(self):
            return self._p

        def raise_for_status(self):
            assert self.status_code < 400

    soap = (b'<?xml version="1.0"?><soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"><soapenv:Body><loginResponse><result>'
            b'<serverUrl>https://acme.my.salesforce.com/services/Soap/u/43.0/00D</serverUrl><sessionId>SESSION123</sessionId></result></loginResponse>'
            b'</soapenv:Body></soapenv:Envelope>')
    monkeypatch.setattr(requests, "post", lambda url, data=None, headers=None, timeout=None: posts.append((url, data, headers)) or R(content=soap))

    def request(method, url, headers=None, params=None, json=None, timeout=None):
        gets.append((url, headers["Authorization"], params))
        after = params["q"].split("Id > '")[1].split("'")[0]
        recs = [{"attributes": {"type": "Account"}, "Id": i, "Name": n} for i, n in (("001A", "Acme"), ("001B", "Bolt")) if i > after]
        return R(content=b"{}", payload={"records": recs, "done": True})
    monkeypatch.setattr(requests, "request", request)
    run, got = rt.Run(None, "t", {}), []
    rt.salesforce_origin(run, "Salesforce_01", lambda: ("user@acme.com", "pw-and-token", "", "login"), lambda: "SELECT Id, Name FROM Account WHERE Id > '${OFFSET}' ORDER BY Id",
                         "Id", "000", 1000, outputs=["o"], api_version="43.0", query_all=True)
    run.add(rt.Stage("sink", lambda recs: got.extend(recs) or {}, inputs=["o"]))
    run.execute()
    assert posts[0][0] == "https://login.salesforce.com/services/Soap/u/43.0" and b"<urn:password>pw-and-token</urn:password>" in posts[0][1]
    assert gets[0][0] == "https://acme.my.salesforce.com/services/data/v43.0/queryAll" and gets[0][1] == "Bearer SESSION123"
    assert [r.value for r in got] == [{"Id": "001A", "Name": "Acme"}, {"Id": "001B", "Name": "Bolt"}] and got[0].attrs["salesforce.sobjectType"] == "Account"
    assert run.offsets_out["Salesforce_01"] == "001B"


def test_salesforce_stage_emits_its_domain_api_version_and_query_all(fix):
    from streamsets_to_dagster.loader import load
    est = load(fix / "Salesforce Accounts to Delta Lake.json")
    p = next(iter(est.pipelines.values()))
    s = next(x for x in p.stages if x.cls == "ForceDSource")
    s.conf["forceConfig.authEndpoint"] = "acme.my.salesforce.com"
    code, notes = cv.emit(p, s, {})
    assert "'acme.my')" in code and "api_version='43.0'" in code and "query_all=False" in code
    assert any("auth_mode: soap" in n for n in notes)
