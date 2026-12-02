"""Unit tests for the EL functions added in the EL coverage pass.

Expected values come from documentation (Java `Math`/commons-lang javadoc, the JSP EL specification's coercion rules, and the StreamSets function
reference as remembered by the author: docs.streamsets.com returned HTTP 403 to automated fetches, so no page was re-read in this pass). Nothing
here was compared against a Data Collector. Where a test docstring says AMBIGUOUS, the behavior asserted is the converter's chosen policy, not a
documented fact.
"""
import math

import pytest

from streamsets_to_dagster.el import NotColumnwise, Untranslatable, translate, translate_polars
from streamsets_to_dagster.runtime import Record, fx

C = {"TABLE_PREFIX": "aws_", "AWS_PREFIX": "mk/in"}


def ev(s, rec=None, f=None):
    return eval(translate(s), {"fx": fx, "C": C, "rec": rec or Record(), "f": f})


def test_unescape_java_known_escapes():
    """commons-lang StringEscapeUtils.unescapeJava: \\n \\t \\\\ \\uXXXX handled; null -> null. The fixtures' only use is str:unescapeJava('\\\\n') = newline."""
    assert ev("${str:unescapeJava('\\\\n')}") == "\n"
    assert fx.unescape_java(r"a\tb\\cA") == "a\tb\\cA"
    assert fx.unescape_java(None) is None
    assert fx.unescape_java(r"\101") == "A"            # octal escape, per the javadoc


def test_unescape_java_bad_unicode_raises():
    with pytest.raises(ValueError):
        fx.unescape_java(r"\u00zz")


def test_substring_before_after_commons_lang():
    """commons-lang: separator absent -> before returns the whole string, after returns ''. AMBIGUOUS: that StreamSets maps these functions to commons-lang is from memory of the docs."""
    assert ev("${str:substringBefore('a=b=c', '=')}") == "a"
    assert ev("${str:substringAfter('a=b=c', '=')}") == "b=c"
    assert ev("${str:substringBefore('abc', '=')}") == "abc"
    assert ev("${str:substringAfter('abc', '=')}") == ""


def test_last_index_of():
    assert ev("${str:lastIndexOf('a.b.c', '.')}") == 3
    assert ev("${str:lastIndexOf('abc', 'z')}") == -1       # Java String.lastIndexOf


def test_math_round_is_java_half_up():
    """Java Math.round(x) = floor(x + 0.5): 2.5 -> 3, -2.5 -> -2, 0.5 -> 1. (The earlier implementation used Python's banker's round: 2.5 -> 2. Fixed.)"""
    assert [fx.m_round(x) for x in (2.5, -2.5, 0.5, 1.4, -1.5)] == [3, -2, 1, 1, -1]


def test_math_sqrt_pow_log_follow_java_edge_cases():
    """Java Math: sqrt(-1) = NaN, log(0) = -Infinity, pow(2, 10) = 1024.0. Result type is double (float here). AMBIGUOUS: whether StreamSets returns Double or coerces."""
    assert ev("${math:sqrt(9)}") == 3.0 and math.isnan(ev("${math:sqrt(-1)}"))
    assert ev("${math:pow(2, 10)}") == 1024.0
    assert ev("${math:log(0)}") == -math.inf and ev("${math:log10(1000)}") == pytest.approx(3.0)
    assert ev("${math:exp(0)}") == 1.0


def test_sdc_id_and_pipeline_version_need_configuration(monkeypatch):
    """sdc:id() is engine state: read from SDC_ID, else fail loudly rather than invent one."""
    monkeypatch.delenv("SDC_ID", raising=False)
    with pytest.raises(KeyError):
        ev("${sdc:id()}")
    monkeypatch.setenv("SDC_ID", "abc")
    assert ev("sdc-${sdc:id()}") == "sdc-abc"


@pytest.mark.parametrize("fn", ["str:split('a,b', ',')", "str:urlEncode('a b', 'UTF-8')", "record:type('/a')", "record:id()", "field:field()",
                                "record:fieldAttribute('/a', 'x')", "pipeline:user()"])
def test_refused_functions_carry_the_original_expression(fn):
    expr = "${" + fn + "}"
    with pytest.raises(Untranslatable) as e:
        translate(expr)
    assert fn in str(e.value) and "TODO" in str(e.value)


# ---- column-wise forms: differential tests against the record-wise translation of the same expression --------------------------------------
pl = pytest.importorskip("polars")

ROWS = [{"a": "Hello World", "b": "x1", "n": "7", "e": ""}, {"a": "  pad ", "b": "x22", "n": "2.5", "e": "z"}, {"a": "ABC", "b": "y3", "n": "-3", "e": ""}]


def vec(s, rows=ROWS, field_ctx=False, **ctx):
    df = pl.DataFrame(rows)
    code = translate_polars(s, field_ctx=field_ctx)
    return df.with_columns(eval(code, {"pl": pl, "fx": fx, "C": C, **ctx}).alias("o"))["o"].to_list()


def rec_wise(s, rows=ROWS):
    return [ev(s, Record(dict(r))) for r in rows]


@pytest.mark.parametrize("expr", [
    "${str:toUpper(record:value('/a'))}", "${str:toLower(record:value('/a'))}", "${str:trim(record:value('/a'))}",
    "${str:length(record:value('/a'))}", "${str:concat(record:value('/a'), record:value('/b'))}",
    "${str:replace(record:value('/a'), 'l', 'L')}", "${str:replaceAll(record:value('/b'), '[0-9]+', '#')}",
    "${str:contains(record:value('/a'), 'W')}", "${str:startsWith(record:value('/a'), 'A')}", "${str:endsWith(record:value('/b'), '2')}",
    "${str:matches(record:value('/b'), '[a-z]\\\\d+')}", "${str:regExCapture(record:value('/b'), '([a-z])(\\\\d+)', 2)}",
    "${str:substring(record:value('/a'), 0, 3)}", "${str:substring(record:value('/a'), 2)}",
    "${record:value('/n') + 1}", "${record:value('/n') * 2}", "${math:abs(record:value('/n'))}",
    "${math:floor(record:value('/n'))}", "${math:ceil(record:value('/n'))}", "${math:round(record:value('/n'))}",
    "${record:value('/b') == 'x1'}", "${record:value('/b') != 'x1'}", "${record:value('/n') > 2}", "${empty record:value('/e')}",
    "${record:value('/b') == 'x1' || str:startsWith(record:value('/b'), 'y')}", "${!(record:value('/n') > 2) && record:value('/b') == 'x22'}",
    "${record:value('/e') == '' ? 'blank' : str:toUpper(record:value('/e'))}",
    "${TABLE_PREFIX}${str:toLower(record:value('/b'))}", "${pipeline:title()}",
])
def test_vectorized_equals_record_wise(expr):
    """Differential test: the polars form and the record-wise form of the same EL give the same values on non-null data. This checks the two
    translations agree; it does not check either against StreamSets. Numeric results are compared as floats (AMBIGUOUS: StreamSets' integer/double
    result types are not asserted)."""
    fx.PIPELINE = {"id": "p", "title": "T"}
    got, want = vec(expr), rec_wise(expr)
    norm = lambda x: float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else x
    assert [norm(x) for x in got] == [norm(x) for x in want]


def test_vectorized_regex_with_runtime_parameter_prefix():
    """The fixtures' effective_date / table expressions: regex built from a pipeline parameter with str:concat."""
    rows = [{"filepath": "mk/in/sales_2020-01-02.csv"}]
    e = "${str:regExCapture(record:value('/filepath'), str:concat(AWS_PREFIX, '/\\\\w*?_(\\\\d{4}-\\\\d{2}-\\\\d{2}).csv'), 1)}"
    assert vec(e, rows) == ["2020-01-02"] == rec_wise(e, rows)


def test_vectorized_field_mapper_value_expressions():
    """Field Mapper FIELD_VALUES form from the fixtures: conditional str:matches(f:value(), decimal) then 0.0 + f:value(), evaluated per column."""
    df = pl.DataFrame({"v": ["1.5", "abc", "2.25"]})
    c = eval(translate_polars("${str:matches(f:value(), '^\\\\-?\\\\d+\\\\.\\\\d+$')}", field_ctx=True), {"pl": pl, "fx": fx, "C": C, "name": "v"})
    assert df.select(c.alias("o"))["o"].to_list() == [True, False, True]
    m = eval(translate_polars("${0.0 + f:value()}", field_ctx=True), {"pl": pl, "fx": fx, "C": C, "name": "v"})
    with pytest.raises(Exception):                       # strict cast: "abc" is not silently turned into null (record-wise: an error record)
        df.select(m)
    assert df.filter(c).select(m.alias("o"))["o"].to_list() == [1.5, 2.25]


def test_null_policy_documented_and_asserted():
    """AMBIGUOUS (see reference/el-coverage.md): the EL specification coerces a null String argument to "" and a null number to 0; the converter's fx
    propagates None through str: functions instead. The vectorized form matches fx (null in, null out); concat and interpolation treat null as ''
    (as fx does); arithmetic treats null as 0 (JSP EL rule)."""
    rows = [{"a": None, "n": None}]
    assert vec("${str:toUpper(record:value('/a'))}", rows) == [None]
    assert vec("${str:concat(record:value('/a'), 'x')}", rows) == ["x"]
    assert vec("${record:value('/n') + 1}", rows) == [1.0]


@pytest.mark.parametrize("expr", [
    "${record:attribute('table')}", "${record:eventType() == 'x'}", "${time:now()}", "${uuid()}", "${record:value('/a/b')}",
    "${record:value('/n') == 5}", "${record:value('/n') / 2}", "${str:replaceAll(record:value('/a'), '(a)', '$1')}",
    "${str:matches(record:value('/a'), '(?<=x)y')}", "${str:split(record:value('/a'), ',')}", "${record:value('/a') && true}",
])
def test_not_columnwise_is_loud_and_names_the_expression(expr):
    with pytest.raises(NotColumnwise) as e:
        translate_polars(expr)
    assert "original expression" in str(e.value)
