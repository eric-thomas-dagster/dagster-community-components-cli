"""The rules that change results, one invented case per rule.

Expected values come from the open-source Data Collector code (Apache 2.0, a public copy last updated in May 2021) and, for operators and coercions, from the JSP 2.0
expression language specification. They were read, not measured: no Data Collector ran here. Stages go through `convert.emit`, so a case covers the settings the
converter reads as well as the runtime.
"""
import json
import math
import struct

import pytest
import yaml

from streamsets_to_dagster import runtime as rt
from streamsets_to_dagster.convert import _Stub, emit
from streamsets_to_dagster.convert import convert as convert_estate
from streamsets_to_dagster.el import NotColumnwise, translate, translate_polars
from streamsets_to_dagster.loader import load
from streamsets_to_dagster.model import Estate, Pipeline, Stage
from streamsets_to_dagster.runtime import Record, Run, fx


def ev(s, value=None, attrs=None):
    return eval(translate(s), {"fx": fx, "C": {}, "rec": Record(dict(value or {}), dict(attrs or {}))})


def stage(cls, conf, records=None, role="processor", outputs=("out",), **kw):
    """Run one stage from its exported settings: ({lane: [Record]}, statistics)."""
    st = Stage("S_01", cls, "x_" + cls, "lib", role, [] if role == "origin" else ["in"], list(outputs), [], conf, **kw)
    call, _ = emit(Pipeline("p", "p"), st)
    run, got = Run(None, "t", {}), {o: [] for o in outputs}
    eval(call, {"rt": rt, "fx": fx, "run": run, "C": {}})
    if role != "origin":
        run.add(rt.Stage("src", gen=lambda: iter([{"in": [r if isinstance(r, Record) else Record(dict(r)) for r in records]}]), outputs=["in"]))
    for o in outputs:
        run.add(rt.Stage("sink_" + o, lambda recs, o=o: got[o].extend(recs) or {}, inputs=[o]))
    return got, run.execute()


def values(got, lane="out"):
    return [r.value for r in got[lane]]


# ---- expression functions -------------------------------------------------------------------------------------------------------------------
def test_reg_ex_capture_takes_the_first_match_anywhere_and_null_without_one():
    assert ev("${str:regExCapture('sales_2020-01-02.csv', '(\\\\d{4})-(\\\\d{2})', 1)}") == "2020"
    assert ev("${str:regExCapture('a1 b2', '[a-z](\\\\d)', 0)}") == "a1"
    assert ev("${str:regExCapture('abc', '(\\\\d+)', 1)}") is None
    assert ev("${str:matches('a1 b2', '[a-z](\\\\d)')}") is False            # matches stays a whole-string test


@pytest.mark.parametrize("args, want", [("0, 3", "abc"), ("1, 99", "bc"), ("7, 9", ""), ("3, 3", "")])
def test_substring_is_cut_to_the_text(args, want):
    assert ev("${str:substring('abc', " + args + ")}") == want


@pytest.mark.parametrize("expr", ["str:substring('abc', -1, 2)", "str:substring('abc', 0, -1)", "str:substring('abc', 2, 1)", "str:substring('abc', 3, 1)", "str:truncate('abc', -1)"])
def test_negative_or_reversed_positions_are_errors(expr):
    with pytest.raises(ValueError):
        ev("${" + expr + "}")


@pytest.mark.parametrize("expr, want", [
    ("str:toUpper(X)", ""), ("str:toLower(X)", ""), ("str:trim(X)", ""), ("str:truncate(X, 3)", ""), ("str:replace(X, 'N', 'z')", ""), ("str:replaceAll(X, 'N', 'z')", ""),
    ("str:contains(X, 'on')", False), ("str:startsWith(X, 'N')", False), ("str:endsWith(X, 'e')", False), ("str:indexOf(X, 'o')", -1), ("str:lastIndexOf(X, 'o')", -1),
    ("str:matches(X, 'None')", False), ("str:regExCapture(X, '(N)', 1)", None), ("str:substring(X, 0, 2)", ""), ("str:length(X)", 0), ("str:concat(X, 'a')", "a"),
    ("math:abs(X)", None), ("math:ceil(X)", None), ("math:floor(X)", None), ("math:round(X)", None), ("math:max(X, 1)", None), ("math:min(1, X)", None),
    ("file:fileName(X)", None), ("file:parentPath(X)", None), ("file:pathElement(X, 0)", None), ("file:removeExtension(X)", None),
    ("time:createDateFromString(X, 'yyyy')", None), ("time:extractStringFromDate(X, 'yyyy')", ""),
])
def test_a_missing_field_is_empty_text_never_the_word_none(expr, want):
    assert ev("${" + expr.replace("X", "record:value('/missing')") + "}") == want


def test_a_read_of_a_missing_field_stays_null_and_NULL_is_null():
    assert ev("${record:value('/missing')}") is None
    assert ev("${NULL}") is None and ev("${record:value('/missing') == NULL}") is True


def test_trim_strips_only_what_java_strips():
    assert ev("${str:trim(record:value('/a'))}", {"a": " \t\x01x\u00a0"}) == "x\u00a0"


def test_replace_all_uses_java_group_references():
    assert ev("${str:replaceAll('ab-12', '([a-z]+)-(\\\\d+)', '$2_$1')}") == "12_ab"
    assert fx.replace_all("a", "a", r"\$1") == "$1" and fx.replace_all("a.b", r"\.", r"\\") == "a\\b"
    with pytest.raises(IndexError):
        fx.replace_all("a", "a", "$1")


@pytest.mark.parametrize("fn", ["ceil", "floor", "round"])
@pytest.mark.parametrize("arg", ["7", "'7'"])
def test_rounding_a_whole_number_is_an_error(fn, arg):
    with pytest.raises(TypeError):
        ev("${math:" + fn + "(" + arg + ")}")


def test_math_results():
    assert [fx.m_round(x) for x in (2.5, -2.5, 0.49999999999999994, "1.5")] == [3, -2, 0, 2] and isinstance(fx.m_round(2.5), int)
    assert isinstance(fx.m_ceil(1.2), float) and (fx.m_ceil(1.2), fx.m_floor("-1.2")) == (2.0, -2.0)
    assert fx.m_abs("-3") == 3 and isinstance(fx.m_abs("-3"), int) and fx.m_abs("-3.5") == 3.5
    assert fx.m_max(1, "3") == 3
    for bad in (lambda: fx.m_max(1, 2.5), lambda: fx.m_abs("1e3"), lambda: fx.m_abs(" 3"), lambda: fx.m_abs("x")):
        with pytest.raises((TypeError, ValueError)):
            bad()


def test_arithmetic_types():
    big = 9007199254740993
    assert ev("${record:value('/n') + 1}", {"n": big}) == big + 1
    r = ev("${record:value('/missing') + 1}")
    assert r == 1 and isinstance(r, int)
    assert isinstance(ev("${'2.0' + 1}"), float) and isinstance(ev("${4 / 2}"), float)
    assert ev("${1 / 0}") == math.inf and ev("${-1 / 0}") == -math.inf and math.isnan(ev("${0 / 0}"))
    assert ev("${-7 % 3}") == -1 and isinstance(ev("${7 % 3}"), int) and ev("${7.5 % 2}") == 1.5
    with pytest.raises(ZeroDivisionError):
        ev("${7 % 0}")
    with pytest.raises((TypeError, ValueError)):
        ev("${'a' + 1}")


def test_comparisons():
    assert ev("${record:value('/missing') < 1}") is False and ev("${record:value('/missing') > 1}") is False and ev("${record:value('/missing') <= null}") is True
    assert ev("${'10' == 10}") is True and ev("${'10' > 9}") is True and ev("${'true' == true}") is True
    for e in ("${'abc' == 1}", "${'abc' > 1}"):
        with pytest.raises(ValueError):
            ev(e)


@pytest.mark.parametrize("value, want", [
    (True, "true"), (1.0, "1.0"), (0.001, "0.001"), (0.0001, "1.0E-4"), (9999999.0, "9999999.0"), (37171840.0, "3.717184E7"), (1e16, "1.0E16"), (-0.0, "-0.0"),
    (float("inf"), "Infinity"), (float("nan"), "NaN"), (1e23, "1.0E23"), (123, "123"), (None, "")])
def test_values_become_java_text(value, want):
    assert ev("${record:value('/v')}|", {"v": value}) == want + "|"
    assert ev("${str:concat(record:value('/v'), '|')}", {"v": value}) == want + "|"


def test_file_functions():
    assert ev("${file:pathElement('/a/b/c.txt', -1)}") == "c.txt" and ev("${file:pathElement('/a/b', 5)}") is None
    assert ev("${file:pathElement('/a/b', 0)}") == "a"


# ---- column-wise forms agree with the record-wise ones ----------------------------------------------------------------------------------------
pl = pytest.importorskip("polars")


@pytest.mark.parametrize("expr", [
    "${str:regExCapture(record:value('/a'), '([a-z])(\\\\d)', 2)}", "${str:toUpper(record:value('/a'))}", "${str:trim(record:value('/a'))}", "${str:replace(record:value('/a'), 'x', 'y')}",
    "${str:contains(record:value('/a'), 'x')}", "${str:startsWith(record:value('/a'), 'x')}", "${str:substring(record:value('/a'), 0, 2)}",
    "${str:replaceAll(record:value('/a'), '[0-9]', '#')}", "${str:matches(record:value('/a'), '.\\\\d')}",
])
def test_column_wise_text_functions_on_nulls(expr):
    rows = [{"a": "x1"}, {"a": None}, {"a": "--b2--"}, {"a": "\u00a0q "}]
    got = pl.DataFrame(rows).select(eval(translate_polars(expr), {"pl": pl, "fx": fx, "C": {}}).alias("o"))["o"].to_list()
    assert got == [ev(expr, r) for r in rows]


@pytest.mark.parametrize("fn", ["ceil", "floor", "round", "abs"])
def test_rounding_a_column_of_unknown_type_stays_record_wise(fn):
    with pytest.raises(NotColumnwise):
        translate_polars("${math:" + fn + "(record:value('/n'))}")


# ---- stages ------------------------------------------------------------------------------------------------------------------------------------
def test_expression_evaluator_sets_fields_before_header_attributes():
    got, _ = stage("ExpressionDProcessor", {"expressionProcessorConfigs": [{"fieldToSet": "/a", "expression": "new"}, {"fieldToSet": "/b", "expression": "${record:value('/a')}"}],
                                            "headerAttributeConfigs": [{"attributeToSet": "h", "headerAttributeExpression": "${record:value('/a')}"},
                                                                       {"attributeToSet": "t", "headerAttributeExpression": "${record:value('/f')}"},
                                                                       {"attributeToSet": "e", "headerAttributeExpression": "${record:value('/missing')}"}]}, [{"a": "old", "f": True}])
    assert values(got) == [{"a": "new", "f": True, "b": "new"}] and got["out"][0].attrs == {"h": "new", "t": "true", "e": ""}


def test_a_selector_condition_that_fails_sends_the_record_to_error():
    conf = {"lanePredicates": [{"outputLane": "out", "predicate": "${record:value('/n') > 1}"}, {"outputLane": "rest", "predicate": "default"}]}
    got, stats = stage("SelectorDProcessor", conf, [{"n": "abc"}, {"n": 5}, {}], outputs=("out", "rest"))
    assert values(got) == [{"n": 5}] and values(got, "rest") == [{}] and stats["error_records"] == {"S_01": 1}


def test_a_precondition_that_fails_counts_as_not_met():
    got, stats = stage("ExpressionDProcessor", {"expressionProcessorConfigs": [{"fieldToSet": "/b", "expression": "1"}]}, [{"n": "abc"}, {"n": 5}],
                       preconditions=["${record:value('/n') > 1}"])
    assert values(got) == [{"n": 5, "b": "1"}] and stats["error_records"] == {"S_01": 1}


def convert(target, value, **extra):
    got, stats = stage("FieldTypeConverterDProcessor", {"convertBy": "BY_FIELD", "fieldTypeConverterConfigs": [{"fields": ["/v"], "targetType": target, **extra}]}, [{"v": value}])
    return values(got)[0] if got["out"] else "error"


@pytest.mark.parametrize("target, value, want", [
    ("INTEGER", " 12abc", 12), ("INTEGER", "1,234", 1234), ("INTEGER", "1.9", 1), ("LONG", -1.9, -1), ("DOUBLE", "1e3", 1.0), ("DOUBLE", "1E3", 1000.0), ("INTEGER", True, 1),
    ("BOOLEAN", "TRUE", True), ("BOOLEAN", "1", False), ("BOOLEAN", "yes", False), ("BOOLEAN", 2, True), ("STRING", 37171840.0, "3.717184E7"), ("STRING", False, "false"),
    ("INTEGER", None, None), ("LONG", "9007199254740993", 9007199254740993)])
def test_field_type_converter_reads_text_as_java_does(target, value, want):
    got = convert(target, value)
    assert got == {"v": want} and type(got["v"]) is type(want)


@pytest.mark.parametrize("value", ["abc", "+5", "$5", ""])
def test_field_type_converter_errors(value):
    assert convert("INTEGER", value) == "error"


@pytest.mark.parametrize("how, want", [("NULL", {"v": None}), ("DELETE", {}), ("IGNORE", {"v": ""}), ("ERROR", "error")])
def test_field_type_converter_empty_text(how, want):
    assert convert("INTEGER", "", inputFieldEmpty=how) == want


def test_float_is_32_bit():
    f32 = struct.unpack("f", struct.pack("f", 0.145))[0]
    got = convert("FLOAT", "0.145")
    assert got["v"] == f32 and fx.m_round(got["v"] * 100) == 14
    assert ev("${str:concat(record:value('/v'), '')}", got) == "0.145"


CSV = {"dataFormat": "DELIMITED", "csvHeader": "WITH_HEADER"}


def test_delimited_rows_longer_or_shorter_than_the_header():
    got, stats = stage("RawDataDSource", {**CSV, "rawData": "a,b\n1,2,3\n4\n5,\n"}, role="origin")
    assert values(got) == [{"a": "4"}, {"a": "5", "b": ""}] and stats["error_records"] == {"S_01": 1}
    got, stats = stage("RawDataDSource", {**CSV, "csvAllowExtraColumns": True, "rawData": "a\n1,2,3\n"}, role="origin")
    assert values(got) == [{"a": "1", "_extra_01": "2", "_extra_02": "3"}] and not stats["error_records"]


def test_delimited_header_settings():
    text = "a,b\n1,2\n"
    assert values(stage("RawDataDSource", {"dataFormat": "DELIMITED", "rawData": text}, role="origin")[0]) == [{"0": "a", "1": "b"}, {"0": "1", "1": "2"}]
    assert values(stage("RawDataDSource", {"dataFormat": "DELIMITED", "csvHeader": "IGNORE_HEADER", "rawData": text}, role="origin")[0]) == [{"0": "1", "1": "2"}]


def test_lines_to_skip_come_before_the_header_and_blank_names_are_numbered():
    got, _ = stage("RawDataDSource", {**CSV, "csvSkipStartLines": 1, "rawData": "Report of today\na,,c\n1,2,3\n"}, role="origin")
    assert values(got) == [{"a": "1", "empty-1": "2", "c": "3"}]


def test_a_max_record_length_of_minus_one_is_no_limit():
    got, stats = stage("RawDataDSource", {**CSV, "csvMaxObjectLen": -1, "rawData": "a\n" + "x" * 2000 + "\n"}, role="origin")
    assert len(values(got)[0]["a"]) == 2000 and not stats["error_records"]


def test_a_delimited_record_longer_than_the_limit_is_an_error():
    got, stats = stage("RawDataDSource", {**CSV, "csvMaxObjectLen": 10, "rawData": "a\n" + "x" * 20 + "\nok\n"}, role="origin")
    assert values(got) == [{"a": "ok"}] and stats["error_records"] == {"S_01": 1}


def test_a_directory_file_keeps_its_byte_order_mark(tmp_path):
    (tmp_path / "a.csv").write_text("\ufeffname,n\nx,1\n", encoding="utf-8")
    got, _ = stage("SpoolDirDSource", {"conf.spoolDir": str(tmp_path), "conf.filePattern": "*.csv", "conf.dataFormat": "DELIMITED", "conf.dataFormatConfig.csvHeader": "WITH_HEADER"}, role="origin")
    assert values(got) == [{"\ufeffname": "x", "n": "1"}]


def write(tmp_path, records, **conf):
    stage("LocalFileSystemDTarget", {"configs.dirPathTemplate": str(tmp_path / "o"), "configs.dataFormat": "DELIMITED", "configs.uniquePrefix": "p", **conf}, records, role="destination", outputs=())
    f, = (tmp_path / "o").iterdir()
    return f, f.read_bytes().decode("utf-8")


def test_delimited_writing(tmp_path):
    f, text = write(tmp_path, [{"a": " x", "b": None, "c": 1e10}, {"a": "", "b": "", "c": True}, {"a": "#1", "b": "end ", "c": 'q"'}, {"c": "a\nb"}],
                    **{"configs.dataGeneratorFormatConfig.csvHeader": "WITH_HEADER"})
    assert text == 'a,b,c\r\n" x",,1.0E10\r\n"",,true\r\n"#1","end ","q"""\r\n"a\nb"\r\n'
    assert f.name.startswith("p_") and "." not in f.name


def test_delimited_writing_replaces_line_breaks(tmp_path):
    pre = "configs.dataGeneratorFormatConfig."
    _, text = write(tmp_path, [{"a": "x\r\ny"}], **{pre + "csvReplaceNewLines": True, pre + "csvReplaceNewLinesString": "-"})
    assert text == "x--y\r\n"


def test_file_name_prefix_and_suffix(tmp_path):
    f, _ = write(tmp_path, [{"a": 1}], **{"configs.uniquePrefix": "", "configs.fileNameSuffix": "csv"})
    assert f.suffix == ".csv" and "_" not in f.name


def lookup(tmp_path, monkeypatch, maps, records, **conf):
    import sqlite3
    con = sqlite3.connect(tmp_path / "d.db")
    con.executescript("CREATE TABLE t (id INTEGER, name TEXT, code TEXT); INSERT INTO t VALUES (7, 'ann', 'c1');")
    con.close()
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_S_01", "sqlite:///" + str(tmp_path / "d.db").replace("\\", "/"))
    pre = "jdbcLookupProcessorConfigBean."
    return stage("JdbcLookupDProcessor", {"hikariConfigBean.connectionString": "jdbc:mysql://h/d", pre + "query": "SELECT * FROM t WHERE code = '${record:value('/code')}'",
                                          pre + "columnMappings": maps, **{pre + k: v for k, v in conf.items()}}, records)


def test_jdbc_lookup_writes_over_an_existing_field(tmp_path, monkeypatch):
    got, _ = lookup(tmp_path, monkeypatch, [{"dataType": "USE_COLUMN_TYPE"}], [{"id": 1, "code": "c1"}])
    assert values(got) == [{"id": 7, "code": "c1", "name": "ann"}]


def test_jdbc_lookup_writes_columns_without_a_mapping_too(tmp_path, monkeypatch):
    got, _ = lookup(tmp_path, monkeypatch, [{"columnName": "name", "field": "/who", "dataType": "USE_COLUMN_TYPE"}], [{"id": 1, "code": "c1"}])
    assert values(got) == [{"id": 7, "code": "c1", "who": "ann"}]


def test_jdbc_lookup_default_values_replace_the_missing_row_setting(tmp_path, monkeypatch):
    maps = [{"columnName": "name", "field": "/who", "dataType": "STRING", "defaultValue": "nobody"}, {"columnName": "id", "field": "/n", "dataType": "INTEGER", "defaultValue": "0"}]
    got, stats = lookup(tmp_path, monkeypatch, maps, [{"code": "zz"}], missingValuesBehavior="SEND_TO_ERROR")
    assert values(got) == [{"code": "zz", "who": "nobody", "n": 0}] and not stats["error_records"]


def test_static_lookup_of_a_null_key_does_not_look_for_none():
    got, _ = stage("LocalLookupDProcessor", {"conf.values": [{"key": "None", "value": "bad"}, {"key": "", "value": "empty"}], "conf.lookups": [{"keyExpr": "${record:value('/k')}", "outputFieldPath": "/o"}]}, [{}])
    assert values(got) == [{"o": "empty"}]


PY = "for record in ([record] if 'record' in globals() else records):\n    record.value['x'] = 1 / record.value['n']\n    output.write(record)\n"


def test_a_failing_jython_script():
    got, stats = stage("JythonDProcessor", {"script": PY, "processingMode": "RECORD"}, [{"n": 1}, {"n": 0}, {"n": 1}])
    assert len(got["out"]) == 2 and stats["error_records"] == {"S_01": 1}
    with pytest.raises(ZeroDivisionError):
        stage("JythonDProcessor", {"script": PY, "processingMode": "BATCH"}, [{"n": 1}, {"n": 0}])


def test_a_failing_javascript_batch_stops_the_run():
    with pytest.raises(Exception, match="boom"):
        stage("JavaScriptDProcessor", {"script": "throw new Error('boom');", "processingMode": "BATCH"}, [{"n": 1}])


KAFKA = {"kafkaConfigBean.dataFormat": "JSON", "kafkaConfigBean.connectionConfig.connection.metadataBrokerList": "b:9092", "kafkaConfigBean.consumerGroup": "g", "kafkaConfigBean.topic": "t1"}


@pytest.mark.parametrize("broker", ["kafkaConfigBean.connectionConfig.connection.metadataBrokerList", "kafkaConfigBean.metadataBrokerList"])
def test_the_single_topic_kafka_consumer_is_translated(broker):
    conf = {"kafkaConfigBean.dataFormat": "JSON", broker: "b:9092", "kafkaConfigBean.consumerGroup": "g", "kafkaConfigBean.topic": "t1", "kafkaConfigBean.maxBatchSize": 50, "kafkaConfigBean.maxWaitTime": 100}
    call, _ = emit(Pipeline("p", "p"), Stage("K_01", "KafkaDSource", "x_KafkaDSource", "lib", "origin", [], ["out"], [], conf))
    assert call.startswith("rt.kafka_origin(run, 'K_01', 'b:9092', 'g', ['t1'], 'EARLIEST', 50, 100, ")


@pytest.mark.parametrize("extra", [{"kafkaConfigBean.dataFormat": "AVRO"}, {"kafkaConfigBean.keyCaptureMode": "RECORD_HEADER"}, {"kafkaConfigBean.topic": ""}])
def test_the_single_topic_kafka_consumer_refuses_what_it_cannot_read(extra):
    with pytest.raises(_Stub):
        emit(Pipeline("p", "p"), Stage("K_01", "KafkaDSource", "x_KafkaDSource", "lib", "origin", [], ["out"], [], {**KAFKA, **extra}))


CASSANDRA = {"conf.contactPoints": ["c1", "c2"], "conf.port": 9042, "conf.qualifiedTableName": "ks.events", "conf.authProviderOption": "PLAINTEXT",
             "conf.columnNames": [{"field": "/id", "columnName": "event_id"}, {"field": "/v", "columnName": "val"}]}


def cassandra(**extra):
    src = Stage("O_01", "RawDataDSource", "x_RawDataDSource", "lib", "origin", [], ["a"], [], {"dataFormat": "JSON", "rawData": '{"id": 1, "v": null, "other": 2}'})
    dst = Stage("C_01", "CassandraDTarget", "x_CassandraDTarget", "lib", "destination", ["a"], [], [], {**CASSANDRA, **extra})
    return convert_estate(Estate({"p": Pipeline("p", "p", stages=[src, dst])}))


def test_cassandra_destination_leaves_nulls_out():
    res = cassandra()
    doc = yaml.safe_load(next(v for k, v in res.files.items() if k.endswith("defs.yaml")))
    a = doc["attributes"]
    assert doc["type"].endswith("CassandraWriterComponent") and a["null_values"] == "keep" and (a["keyspace"], a["table"], a["hosts"]) == ("ks", "events", ["c1", "c2"])
    assert "only=True" in res.code
    from dagster_community_components import CassandraWriterComponent
    assert set(a) <= set(CassandraWriterComponent.model_fields)
    run = Run(None, "t", {})
    run.add(rt.Stage("src", gen=lambda: iter([{"in": [Record({"id": 1, "v": None, "other": 2})]}]), outputs=["in"]))
    line = next(ln.strip() for ln in res.code.splitlines() if "rt.frame_sink(" in ln).replace("['a']", "['in']")
    eval(line, {"rt": rt, "fx": fx, "run": run, "C": {}})
    run.execute()
    assert rt.frame(run).to_dict("records") == [{"event_id": 1, "val": None}]


def test_a_cassandra_destination_without_a_component_says_to_leave_nulls_out():
    res = cassandra(**{"conf.tlsConfig.tlsEnabled": True})
    assert "rt.stub(" in res.code and "leave null and missing fields out" in res.code


def test_an_export_without_a_title_uses_its_info_block(tmp_path):
    base = {"stages": [], "configuration": []}
    for i, info in enumerate(({"title": "Orders", "name": "n1", "pipelineId": "id1"}, {"name": "Returns", "pipelineId": "id2"})):
        (tmp_path / f"{i}.json").write_text(json.dumps({"pipelineConfig": {**base, "info": info}}), encoding="utf-8")
    assert {t: p.id for t, p in load(tmp_path).pipelines.items()} == {"Orders": "id1", "Returns": "id2"}
