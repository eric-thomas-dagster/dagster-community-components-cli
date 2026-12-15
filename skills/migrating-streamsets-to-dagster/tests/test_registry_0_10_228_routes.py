"""Routes opened by dagster-community-components 0.10.228 (templates PR #155, the five asks filed after adopting 0.10.227): JDBC Producer operations by the
table's primary key with the per-record sdc.operation.type, Snowflake with data drift, S3 with gzip and a custom endpoint, a secured Elasticsearch destination,
and the XML Flattener on xml_parser. External services are faked as in tests/test_registry_0_10_227_routes.py; the JDBC databases are sqlite."""
import importlib
import json
import sys

import dagster as dg
import pandas as pd
import pytest
import sqlalchemy as sa

from streamsets_to_dagster import convert as cv

from test_registry_0_10_227_routes import _Snow, _est, _raw, _stage, _with_op_header, _yaml
from _gen import executable, pipeline_code, pipelines  # noqa: F401

PFX = "ss_p228_"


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


def _run(pkg):
    defs = importlib.import_module(f"{pkg}.definitions").defs()
    return dg.materialize(executable(defs), resources=defs.resources, raise_on_error=False)


def _ok(pkg):
    r = _run(pkg)
    assert r.success, [str(e.event_specific_data)[:2000] for e in r.all_events if e.is_failure]
    return r


def _pins(out):
    text = (out / "pyproject.toml").read_text(encoding="utf-8")
    assert '"dagster-community-components>=0.10.229"' in text and text.count("dagster-community-components") == 1
    return text


def _people(url, pk=True):
    with sa.create_engine(url).begin() as c:
        c.execute(sa.text("CREATE TABLE people (id INTEGER" + (" PRIMARY KEY" if pk else "") + ", name TEXT)"))
        c.execute(sa.text("INSERT INTO people VALUES (1, 'ann'), (2, 'bo')"))


def _rows(url):
    with sa.create_engine(url).connect() as c:
        return [tuple(x) for x in c.execute(sa.text("SELECT id, name FROM people ORDER BY id"))]


# ---- JDBC Producer: key_columns auto (the table's primary key) and the per-record operation header ---------------------------------------------
def _jdbc_dest(op):
    return _stage("JDBCProducer_01", "x_destination_JdbcDTarget", ["l1"], [],
                  {"hikariConfigBean.connectionString": "jdbc:postgresql://db/x", "tableNameTemplate": "people", "changeLogFormat": "NONE", "defaultOperation": op})


@pytest.mark.parametrize("op, rows, want", [
    ("UPSERT", [{"id": 1, "name": "ANN"}, {"id": 3, "name": "cy"}], [(1, "ANN"), (2, "bo"), (3, "cy")]),
    ("DELETE", [{"id": 2, "name": "bo"}], [(1, "ann")]),
    ("UPDATE", [{"id": 2, "name": "BO"}, {"id": 9, "name": "zz"}], [(1, "ann"), (2, "BO")]),
])
def test_jdbc_producer_operations_use_the_tables_primary_key(project, monkeypatch, tmp_path, op, rows, want):
    pkg = f"{PFX}jdbc_{op.lower()}"
    out = project(_est("JDBC Op", [_raw(rows), _jdbc_dest(op)]), pkg)
    a = _yaml(out, pkg)["attributes"]
    assert (a["operation"], a["key_columns"], a["operation_column"], a["strip_delete_column"], a["match_table_columns"]) == (
        op.lower(), "auto", "__sdc_operation_type", True, True)
    assert "SET_PRIMARY_KEY" not in json.dumps(a)
    _pins(out)
    url = f"sqlite:///{tmp_path / (op + '.db')}"
    _people(url)
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCPRODUCER_01", url)
    _ok(pkg)                                                            # no hand edit: the key comes from the table
    assert _rows(url) == want


def test_jdbc_producer_applies_each_records_operation_header(project, monkeypatch, tmp_path):
    rows = [{"id": 3, "name": "cy", "op": 1}, {"id": 2, "name": "bo", "op": 2}, {"id": 1, "name": "ANN", "op": 3}, {"id": 9, "name": "zz", "op": 3},
            {"id": 4, "name": "di", "op": 4}]
    pkg = PFX + "jdbc_hdr"
    out = project(_est("JDBC CDC", _with_op_header({**_jdbc_dest("UPDATE"), "inputLanes": []}, rows)), pkg)
    code = pipeline_code(out / "src" / pkg / "defs")
    assert "get('sdc.operation.type', '3')" in code                     # a record without the header gets the stage's default (UPDATE = 3)
    url = f"sqlite:///{tmp_path / 'hdr.db'}"
    _people(url)
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCPRODUCER_01", url)
    _ok(pkg)
    assert _rows(url) == [(1, "ANN"), (3, "cy"), (4, "di")]             # 1 inserted, 2 deleted, 3 updated (9: no row, skipped), 4 upserted
    with sa.create_engine(url).connect() as c:
        assert [r[1] for r in c.execute(sa.text("PRAGMA table_info(people)"))] == ["id", "name"]   # the operation column is not written


def test_jdbc_producer_operation_into_a_table_without_a_primary_key_fails_the_sink(project, monkeypatch, tmp_path):
    pkg = PFX + "jdbc_nopk"
    project(_est("JDBC NoPK", [_raw([{"id": 1, "name": "x"}]), _jdbc_dest("UPSERT")]), pkg)
    url = f"sqlite:///{tmp_path / 'nopk.db'}"
    _people(url, pk=False)
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCPRODUCER_01", url)
    r = _run(pkg)
    assert not r.success and "primary key" in json.dumps([str(e.event_specific_data) for e in r.all_events if e.is_failure])


# ---- Snowflake with data drift: merge_schema adds the missing column -------------------------------------------------------------------------
class _SnowCols(_Snow):
    def fetchall(self):
        return [("ID",), ("NAME",)]                     # the table's columns, as INFORMATION_SCHEMA.COLUMNS gives them


def test_snowflake_with_data_drift_adds_the_new_column_with_merge_schema(project, monkeypatch):
    dest = _stage("Snowflake_01", "x_destination_SnowflakeDTarget", ["l1"], [],
                  {"config.snowflake.snowflakeConnection.account": "acme", "config.snowflake.database": "DB", "config.snowflake.schema": "PUBLIC",
                   "config.snowflake.warehouse": "WH", "config.snowflake.table": "orders", "config.data.dataDriftEnabled": True})
    out = project(_est("Snow Drift", [_raw([{"id": 1, "name": "a"}, {"id": 2, "name": "b", "note": "new"}]), dest]), PFX + "snow")
    a = _yaml(out, PFX + "snow")["attributes"]
    assert (a["if_exists"], a["merge_schema"]) == ("append", True)
    _pins(out)
    snow = _SnowCols()
    snow.install(monkeypatch)
    for k, v in (("SDC_SNOWFLAKE_ACCOUNT_SNOWFLAKE_01", "acme"), ("SDC_SNOWFLAKE_USER_SNOWFLAKE_01", "u"), ("SDC_SECRET_SNOWFLAKE_01_PASSWORD", "pw")):
        monkeypatch.setenv(k, v)
    _ok(PFX + "snow")
    alters = [s for s in snow.statements if s.startswith("ALTER TABLE ORDERS ADD COLUMN")]       # the component upper-cases column names
    assert len(alters) == 1 and '"NOTE"' in alters[0].upper() and '"ID"' not in alters[0].upper(), snow.statements
    assert [c.upper() for c in snow.staged["ORDERS"].columns] == ["ID", "NAME", "NOTE"]
    lookup = next(s for s in snow.statements if "INFORMATION_SCHEMA.COLUMNS" in s)            # 0.10.229: only the target database and schema
    assert "TABLE_SCHEMA = CURRENT_SCHEMA()" in lookup and "TABLE_CATALOG = CURRENT_DATABASE()" in lookup


def test_snowflake_with_drift_off_does_not_set_merge_schema():
    dest = _stage("Snowflake_01", "x_destination_SnowflakeDTarget", ["l1"], [],
                  {"config.snowflake.snowflakeConnection.account": "a", "config.snowflake.table": "orders", "config.data.dataDriftEnabled": False})
    p = _est("Snow", [_raw([{"id": 1}]), dest]).pipelines["Snow"]
    assert "merge_schema" not in cv._split_sink(p, p.topo())[2]


# ---- S3 destination: gzip and a custom endpoint; the partition fields stay in the rows, as StreamSets writes them ------------------------------
def test_s3_destination_with_gzip_and_a_custom_endpoint(project, monkeypatch):
    written = []
    monkeypatch.setattr(pd.DataFrame, "to_json", lambda self, path=None, **kw: written.append((path, self.to_dict("records"), kw)))
    dest = _stage("AmazonS3_02", "x_destination_AmazonS3DTarget", ["l1"], [],
                  {"s3TargetConfigBean.s3Config.bucketTemplate": "b", "s3TargetConfigBean.partitionTemplate": "${record:value('/region')}",
                   "s3TargetConfigBean.fileNameSuffix": "json", "s3TargetConfigBean.dataFormat": "JSON", "s3TargetConfigBean.compress": True,
                   "s3TargetConfigBean.s3Config.endpoint": "http://minio:9000"})
    out = project(_est("S3 Gz", [_raw([{"id": 1, "region": "eu"}, {"id": 2, "region": "us"}]), dest]), PFX + "s3")
    a = _yaml(out, PFX + "s3")["attributes"]
    assert (a["key"], a["compression"], a["endpoint_url"]) == ("{row.region}/sdc-{run_id}.json.gz", "gzip", "http://minio:9000")
    assert "drop_routing_columns" not in a
    r = _ok(PFX + "s3")
    assert sorted(p for p, _, _ in written) == [f"s3://b/eu/sdc-{r.run_id}.json.gz", f"s3://b/us/sdc-{r.run_id}.json.gz"]
    assert all(kw["compression"] == "gzip" and kw["storage_options"]["client_kwargs"]["endpoint_url"] == "http://minio:9000" for _, _, kw in written)
    assert all("region" in row for _, rows, _ in written for row in rows)


# ---- Elasticsearch destination with basic auth ---------------------------------------------------------------------------------------------
def test_secured_elasticsearch_destination_sends_basic_auth(project, monkeypatch):
    import elasticsearch
    import elasticsearch.helpers
    clients, sent = [], []
    monkeypatch.setattr(elasticsearch, "Elasticsearch", lambda *a, **k: clients.append(k) or object())
    monkeypatch.setattr(elasticsearch.helpers, "bulk", lambda es, actions, **kw: (sent.extend(actions), (len(sent), []))[1])
    for k, v in (("SDC_ES_URL", "http://es:9200"), ("SDC_SECRET_ELASTICSEARCH_02_USERNAME", "elastic"), ("SDC_SECRET_ELASTICSEARCH_02_PASSWORD", "pw")):
        monkeypatch.setenv(k, v)
    dest = _stage("Elasticsearch_02", "x_destination_ElasticSearchDTarget", ["l1"], [],
                  {"uris": ["es:9300"], "indexTemplate": "logs", "useSecurity": True, "securityConfig.securityMode": "BASIC"})
    out = project(_est("ES Sec", [_raw([{"id": 1}]), dest]), PFX + "es")
    a = _yaml(out, PFX + "es")["attributes"]
    assert (a["username_env_var"], a["password_env_var"]) == ("SDC_SECRET_ELASTICSEARCH_02_USERNAME", "SDC_SECRET_ELASTICSEARCH_02_PASSWORD")
    _ok(PFX + "es")
    assert clients[0]["basic_auth"] == ("elastic", "pw") and sent[0]["_index"] == "logs"


def test_elasticsearch_destination_with_aws_sigv4_stays_in_the_record_graph():
    dest = _stage("Elasticsearch_02", "x_destination_ElasticSearchDTarget", ["l1"], [],
                  {"uris": ["es:9300"], "indexTemplate": "logs", "useSecurity": True, "securityConfig.securityMode": "AWSSIGV4"})
    p = _est("ES", [_raw([{"id": 1}]), dest]).pipelines["ES"]
    assert cv._split_sink(p, p.topo()) is None


# ---- XML Flattener on xml_parser (flatten_style: xml_flattener) -----------------------------------------------------------------------------
DOCS = ["<order id='7'><item sku='a'>x</item><item>y</item><note>n</note></order>",
        "<o:order xmlns:o='urn:x' o:id='1'><o:item>a</o:item><o:meta><o:k>v</o:k><o:k>w</o:k></o:meta></o:order>",
        "<batch><item id='1'><v>a</v></item><item id='2'><v>b</v><v>c</v></item></batch>"]


def _runtime_rows(docs, delimiter, ignore_attrs, on_error="DISCARD"):
    import streamsets_to_dagster.runtime as rt
    run, got = rt.Run(None, "t", {}), []
    run.add(rt.Stage("src", gen=lambda: iter([{"o": [rt.Record({"xml": d}) for d in docs]}]), outputs=["o"]))
    rt.xml_flatten(run, "XMLFlattener_01", "/xml", delimiter, ".", "#", ignore_attrs, True, False, None, inputs=["o"], outputs=["l"], on_error=on_error)
    run.add(rt.Stage("sink", lambda recs: got.extend(recs) or {}, inputs=["l"]))
    run.execute()
    return [r.value for r in got]


def _component_rows(docs, **attrs):
    from dagster_community_components.assets.transforms.xml_parser.component import XmlParser

    @dg.asset(name="u")
    def u():
        return pd.DataFrame([{"xml": d} for d in docs])
    comp = XmlParser(asset_name="x", upstream_asset_key="u", xml_column="xml", streamsets_flatten=True, flatten_style="xml_flattener", **attrs)
    df = dg.materialize([u, *comp.build_defs(None).assets]).asset_value("x")
    return [{k: v for k, v in row.items() if v is not None and v == v} for row in df.to_dict("records")]


@pytest.mark.parametrize("delimiter, ignore_attrs", [(None, False), (None, True), ("item", False)])
def test_xml_parser_xml_flattener_names_and_values_equal_the_record_runtime(delimiter, ignore_attrs):
    docs = DOCS if delimiter is None else [DOCS[0], DOCS[2]]
    want = _runtime_rows(docs, delimiter, ignore_attrs)
    got = _component_rows(docs, **({"flatten_record_delimiter": delimiter} if delimiter else {}), **({"flatten_ignore_attributes": True} if ignore_attrs else {}))
    assert got == want
    if delimiter is None and not ignore_attrs:
        assert sorted(want[0]) == ["order#id", "order.item(0)", "order.item(0)#sku", "order.item(1)", "order.note", "xml"]
        assert sorted(want[1]) == ["order#id", "order.item", "order.meta.k(0)", "order.meta.k(1)", "xml"]


def _xml_pipeline(**flat):
    conf = {"fromField": "/xml", "keepOriginalFields": True, "fieldDelimiter": ".", "attrDelimiter": "#", "recordDelimiter": "item", **flat}
    return _est("XML Flat", [_raw([{"n": 1, "xml": DOCS[2]}]),
                             _stage("XMLFlattener_01", "x_processor_XMLFlatteningDProcessor", ["l1"], ["l2"], conf),
                             _stage("JDBCProducer_01", "x_destination_JdbcDTarget", ["l2"], [],
                                    {"hikariConfigBean.connectionString": "jdbc:postgresql://db/x", "tableNameTemplate": "flat", "changeLogFormat": "NONE"})])


def test_xml_flattener_before_a_registry_sink_runs_as_xml_parser(project, monkeypatch, tmp_path):
    pkg = PFX + "xml"
    out = project(_xml_pipeline(), pkg)
    x = _yaml(out, pkg, "XmlParser")["attributes"]
    assert {k: x[k] for k in ("asset_name", "upstream_asset_key", "xml_column", "flatten_style", "flatten_record_delimiter")} == {
        "asset_name": f"ss_xml_flat_xmlflattener_01", "upstream_asset_key": "ss_xml_flat", "xml_column": "xml", "flatten_style": "xml_flattener",
        "flatten_record_delimiter": "item"}
    assert _yaml(out, pkg, "DataframeToTableComponent")["attributes"]["upstream_asset_key"] == "ss_xml_flat_xmlflattener_01"
    code = pipeline_code(out / "src" / pkg / "defs")
    assert "rt.xml_flatten(" not in code and "rt.frame_sink(run, 'XMLFlattener_01', inputs=['l1'])" in code
    assert "ss_xml_flat_xmlflattener_01" in json.loads((out / "sink_components.json").read_text(encoding="utf-8"))   # not run in dry mode
    _pins(out)
    url = f"sqlite:///{tmp_path / 'xml.db'}"
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCPRODUCER_01", url)
    _ok(pkg)
    with sa.create_engine(url).connect() as c:
        got = [dict(r._mapping) for r in c.execute(sa.text('SELECT * FROM flat ORDER BY "item#id"'))]
    assert [(r["n"], r["item#id"], r["item.v"], r["item.v(0)"], r["item.v(1)"]) for r in got] == [(1, "1", "a", None, None), (1, "2", None, "b", "c")]


def test_xml_parser_option_name_follows_the_released_registry(project, monkeypatch):
    """xml_parser's generic `flatten_leaves` (templates #256, 0.10.234) is written only once that release is the newest on PyPI; until then the
    released name `streamsets_flatten` (now a deprecated alias) is, so the generated project never needs an unreleased registry."""
    out = project(_xml_pipeline(), PFX + "xmlname")
    x = _yaml(out, PFX + "xmlname", "XmlParser")["attributes"]
    assert x["streamsets_flatten"] is True and "flatten_leaves" not in x
    _pins(out)
    monkeypatch.setattr(cv, "REGISTRY_RELEASED", cv.REGISTRY_GENERIC_NAMES)
    out = project(_xml_pipeline(), PFX + "xmlname2")
    x = _yaml(out, PFX + "xmlname2", "XmlParser")["attributes"]
    assert x["flatten_leaves"] is True and "streamsets_flatten" not in x
    assert f'"dagster-community-components>={cv.REGISTRY_GENERIC_NAMES}"' in (out / "pyproject.toml").read_text(encoding="utf-8")


@pytest.mark.parametrize("flat", [{"keepOriginalFields": False}, {"outputField": "/flat"}, {"fromField": "/a/xml"}])
def test_xml_flattener_shapes_xml_parser_does_not_reproduce_stay_in_the_record_graph(flat):
    p = _xml_pipeline(**flat).pipelines["XML Flat"]
    order = p.topo()
    assert cv._xml_split(p, order, cv._split_sink(p, order)) is None


# ---- 0.10.229: flatten_on_error follows the stage's On Record Error --------------------------------------------------------------------------
BAD = ["<order><item>x</item>", "<batch><other/></batch>"]                 # not parseable; no <item> record delimiter


@pytest.mark.parametrize("delimiter", [None, "item"])
def test_bad_documents_are_left_out_as_the_record_runtime_leaves_them_out(delimiter):
    docs = [DOCS[0], *BAD, DOCS[2]]
    want = _runtime_rows(docs, delimiter, False, on_error="TO_ERROR")      # the record graph routes them to error; they leave the flow
    got = _component_rows(docs, flatten_on_error="drop", **({"flatten_record_delimiter": delimiter} if delimiter else {}))
    assert got == want and len(got) == (3 if delimiter is None else 4)          # no delimiter: only the unparseable one goes; "item": both bad ones


@pytest.mark.parametrize("on_error, want", [("TO_ERROR", "drop"), ("DISCARD", "drop"), ("STOP_PIPELINE", "fail"), ("", "drop")])
def test_flatten_on_error_follows_on_record_error(on_error, want):
    est = _xml_pipeline()
    p = est.pipelines["XML Flat"]
    flat = next(s for s in p.stages if s.cls == "XMLFlatteningDProcessor")
    flat.on_error = on_error
    order = p.topo()
    attrs, notes = cv._xml_split(p, order, cv._split_sink(p, order))[1:]
    assert attrs["flatten_on_error"] == want
    assert ("fails the run" if want == "fail" else "is left out") in " ".join(notes) and "empty flatten columns" not in " ".join(notes)


def test_stop_pipeline_flattener_fails_the_run_on_a_bad_document():
    with pytest.raises(Exception, match="record-delimiter"):
        _component_rows([DOCS[2], BAD[1]], flatten_record_delimiter="item", flatten_on_error="fail")
