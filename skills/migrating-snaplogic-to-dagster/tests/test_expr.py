"""Unit tests for the expression translator and the strict runtime it targets. Behavior asserted here is the converter's documented subset, not SnapLogic's engine."""
import pytest

from snaplogic_to_dagster import expr, runtime as sl


def ev(src, doc=None, P=None, ns=False):
    t = expr.translate(src)
    assert t.ok, (src, t.reason)
    return eval(t.py, {"sl": sl, "doc": doc if doc is not None else {}, "P": P or {}, "ns": ns})


def test_field_paths_and_params():
    assert ev("$a", {"a": 1}) == 1
    assert ev("$a.b.c", {"a": {"b": {"c": "x"}}}) == "x"
    assert ev("$['a b']", {"a b": 2}) == 2
    assert ev("$", {"k": 1}) == {"k": 1}
    assert ev("_p", P={"p": "v"}) == "v"


def test_path_detection_for_pure_renames():
    assert expr.translate("$a.b").path == ("a", "b")
    assert expr.translate("$['x y']").path == ("x y",)
    assert expr.translate("$a + 'x'").path is None


def test_concat_needs_a_string_literal():
    assert ev('"out_" + _s + ".json"', P={"s": "r1"}) == "out_r1.json"
    assert ev('"n=" + $n', {"n": 3}) == "n=3"
    assert ev('"f=" + $f', {"f": 2.0}) == "f=2"
    t = expr.translate("$a + $b")
    assert not t.ok and "'+'" in t.reason


def test_comparisons_and_logic():
    assert ev('$x == "a" && $n >= 2', {"x": "a", "n": 2}) is True
    assert ev("!($n < 2)", {"n": 1}) is False
    assert ev('_m == "" ? "all" : _m', P={"m": ""}) == "all"
    assert ev("$x == null", {"x": None}) is True
    assert ev("$x != null", {"x": 1}) is True


def test_string_methods_and_length():
    assert ev("$s.toLowerCase()", {"s": "AbC"}) == "abc"
    assert ev('$s.split(",")', {"s": "a,b"}) == ["a", "b"]
    assert ev("$s.length", {"s": "abcd"}) == 4
    assert ev('$s.startsWith("ab")', {"s": "abc"}) is True


@pytest.mark.parametrize("src", ["Date.now()", "lib.x.y($a)", "pipe.label", "jsonPath($, '$.a')", '$a.get("k")', "$.hasPath('a')", "'%s'.sprintf($a)",
                                 "$a + $b", "$a * 2", "$a.map(x => x)", "JSON.parse(_g)", "$[?(!(key matches 'n'))]", "$a.contains('x')"])
def test_unsupported_becomes_loud_todo(src):
    t = expr.translate(src)
    assert not t.ok and t.reason
    assert src in t.py                      # the original text travels with the TODO
    with pytest.raises(sl.SnapLogicCaveat, match="SNAPLOGIC-CAVEAT"):
        eval(t.py, {"sl": sl, "doc": {}, "P": {}, "ns": False})


def test_runtime_is_strict_not_guessing():
    with pytest.raises(sl.SnapLogicCaveat):
        ev("$a == 1", {"a": "1"})            # string vs number: coercion is unverified
    with pytest.raises(sl.SnapLogicCaveat):
        ev("$a ? 1 : 2", {"a": "x"})         # non-boolean test
    with pytest.raises(sl.SnapLogicCaveat):
        ev("$missing", {})                   # missing field
    assert ev("$missing", {}, ns=True) is None
    with pytest.raises(sl.SnapLogicCaveat):
        ev('"x" + $d', {"d": {"k": 1}})      # text form of an object is unverified
    with pytest.raises(sl.SnapLogicCaveat):
        ev("_nope", P={})


def test_runtime_formats():
    blobs = sl.csv_format([{"a": "1", "b": "x,y"}], ",", '"', True, True)
    assert blobs[0].data == b'"a","b"\n"1","x,y"\n'
    back = sl.csv_parse(blobs, ",", '"', True, 0, None)
    assert back == [{"a": "1", "b": "x,y"}]
    assert sl.json_parse([sl.Blob(b'[{"a":1},{"a":2}]')], True) == [{"a": 1}, {"a": 2}]
    assert sl.json_parse([sl.Blob(b'[{"a":1}]')], False) == [[{"a": 1}]]
    with pytest.raises(sl.SnapLogicCaveat):
        sl.docs([sl.Blob(b"x")])
    assert sl.insert_sql("s", "t", [{"a": 1, "b": "it's"}]) == 'INSERT INTO "s"."t" ("a", "b") VALUES\n(1, \'it\'\'s\')'
