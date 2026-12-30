"""alteryx_rt semantics, checked against the examples in Alteryx's function and tool reference (help.alteryx.com, the
"[TAG]" each test names is listed in reference/semantics.md). Values here are the documented ones, not ones observed
in Designer."""
import math

import pandas as pd
import pytest

from alteryx_to_dagster import runtime as rt


# ---------------------------------------------------------------- operators [OPS][NULL]

def test_string_comparison_ignores_case():
    assert rt.eq("abc", "ABC") is True
    assert rt.lt("A", "b") and rt.lt("a", "B")


def test_null_comparisons_are_two_valued():
    assert rt.eq(None, None) is True
    assert rt.ne(None, None) is False
    assert rt.eq(1, None) is False and rt.ne(1, None) is True
    assert rt.gt(1, None) is False and rt.lt(1, None) is False
    assert rt.le(None, None) is True and rt.ge(None, None) is True
    assert rt.le(0, None) is False


def test_null_arithmetic_and_concatenation():
    assert rt.add(1, None) is None
    assert rt.add("abc", None) == "abc"
    assert rt.add("a", "b") == "ab"


def test_division_is_double():
    assert rt.div(7, 2) == 3.5
    assert isinstance(rt.div(6, 3), float)


def test_vectorized_comparison_with_nulls():
    s = pd.Series(["North", None, "south"])
    out = rt.eq(s, "SOUTH")
    assert out.tolist() == [False, False, True]


def test_in_list_and_if_chain():
    s = pd.Series([1, 2, 3, None])
    assert rt.in_(s, [1, 3]).tolist() == [True, False, True, False]
    out = rt.if_chain([(rt.eq(s, 1), "one"), (rt.eq(s, 2), "two")], "other")
    assert out.tolist() == ["one", "two", "other", "other"]


def test_type_mismatch_fails_loudly():
    with pytest.raises(rt.FormulaError):
        rt.gt("10", 5)


# ---------------------------------------------------------------- strings [STR][CONV]

def test_contains_defaults():
    assert rt.contains("123ABC", "abc") is True
    assert rt.contains("123ABC", "abc", 0) is False
    assert rt.findstring("123ABC", "abc") == -1
    assert rt.findstring("record", "c") == 2


def test_substring_left_right():
    assert rt.substring("949-222-4356", 4, 6) == "222-43"
    assert rt.left("abc", 5) == "abc" and rt.left("abc", -1) == "abc" and rt.left("abc", 2) == "ab"
    assert rt.right("abc", 2) == "bc"


def test_trim_set_and_replacechar():
    assert rt.trim("!see instructions!!!", "!") == "see instructions"
    assert rt.replacechar("@a#b%c", "@,#,%", "_") == "_a_b_c"


def test_padleft_first_char_only():
    assert rt.padleft("7", 3, "0x") == "007"


def test_getword_and_countwords():
    assert rt.getword("Basic  Variables\tAge", 1) == "Variables"
    assert rt.countwords("Basic Variables Age:Female (Pop)Age 1") == 5


def test_regex_functions():
    assert rt.regex_match("Hello", "h.*") is True  # case-insensitive default, whole string
    assert rt.regex_match("Hello", "ell") is False  # not a partial match
    assert rt.regex_replace("a1b22", r"(\d+)", "<$1>") == "a<1>b<22>"
    assert rt.regex_countmatches("aAa", "a") == 3


def test_tonumber_leading_parse():
    assert rt.tonumber("2022 June") == 2022
    assert rt.tonumber("June 2022") == 0
    assert rt.tonumber("6/1/2022") == 6
    assert rt.tonumber("2022 5:00:00") == 20225
    assert rt.tonumber(None) == 0
    assert rt.tonumber(None, 0, 1) is None
    assert rt.tonumber("1,234.5") == 1234.5


def test_tostring():
    assert rt.tostring(10.4, 2) == "10.40"
    assert rt.tostring(1234567, 0, 1) == "1,234,567"


# ---------------------------------------------------------------- math [MATH][MINMAX]

@pytest.mark.parametrize("x,m,want", [(55.34, 2, 56), (1.227, 0.01, 1.23), (1.25, 0.1, 1.3), (-1.5, 1, -1), (-25, 10, -20),
                                      (-15, 10, -10), (-25, -10, -30), (15, -10, 10)])
def test_round_to_multiple(x, m, want):
    assert math.isclose(rt.round_(x, m), want)


def test_mod():
    assert rt.mod(-6, 4) == -2
    assert rt.mod(6, -4) == 2
    assert rt.mod(6, 0.4) is None


def test_average_treats_null_as_zero():
    assert rt.average(2, None, 4) == 2.0
    assert rt.averagenonnull(2, None, 4) == 3.0


def test_ceil_floor_multiple():
    assert rt.ceil(1.2) == 2 and rt.floor(-1.2) == -2
    assert rt.ceil(12, 5) == 15


def test_between_case_blind():
    assert rt.between("b", "A", "C") is True


# ---------------------------------------------------------------- date/time [DT]

def test_datetimeadd_month_end_clamp():
    assert rt.datetimeadd("2016-01-30", 1, "months") == "2016-02-29"
    assert rt.datetimeadd("2016-01-30 10:00:00", 1, "day") == "2016-01-31 10:00:00"
    assert rt.datetimeadd("2016-01-30", 1.9, "days") == "2016-01-31"


def test_datetimediff_truncates():
    assert rt.datetimediff("2020-01-01 00:59:59", "2020-01-01 00:00:00", "hours") == 0
    assert rt.datetimediff("2016-02-14", "2016-01-15", "months") == 0
    assert rt.datetimediff("2017-02-28", "2016-02-29", "months") == 11


def test_datetime_format_parse():
    assert rt.datetimeformat("2021-03-05 14:07:09", "%d/%m/%Y %H:%M") == "05/03/2021 14:07"
    assert rt.datetimeparse("05-03-2021", "%d/%m/%Y") == "2021-03-05"
    assert rt.datetimeparse("5 March", "%d/%m/%Y") is None


def test_datetime_parts_and_trim():
    assert rt.datetimemonth("11:43:23") is None
    assert rt.datetimehour("2021-03-05") == 0
    assert rt.datetimetrim("2021-03-17 10:11:12", "month") == "2021-03-01 00:00:00"
    assert rt.datetimetrim("2021-02-17 10:11:12", "lastofmonth") == "2021-02-28 23:59:59"
    assert rt.todate(2) == "1900-01-01"


# ---------------------------------------------------------------- wrappers and types

def test_formula_wrapper_raises_formula_error():
    df = pd.DataFrame({"a": [1]})
    with pytest.raises(rt.FormulaError):
        rt.formula(df, lambda df, rt_: df["missing"])
    assert not issubclass(rt.FormulaError, (KeyError, TypeError, ValueError, NameError, AttributeError))


def test_condition_null_is_false():
    df = pd.DataFrame({"a": [1, None, 3]})
    assert rt.condition(df, lambda df, r: r.gt(df["a"], 1)).tolist() == [False, False, True]


def test_convert_value():
    assert rt.convert_value("12abc", "Int32") == 12
    assert rt.convert_value(2.5, "Int32") == 3 and rt.convert_value(-2.5, "Int32") == -3
    assert rt.convert_value(300, "Byte") is None
    assert rt.convert_value("abcdef", "V_String", "3") == "abc"
    assert rt.convert_value(1234.567, "FixedDecimal", "7", "2") == 1234.57
    assert rt.convert_value(1234.567, "FixedDecimal", "7", "3") is None


# ---------------------------------------------------------------- tools

def test_sort_dictionary_order_stable():
    df = pd.DataFrame({"k": ["b", "B", "a", "10", "2", "b"], "i": range(6)})
    out = rt.sort(df, ["k"], [True])
    assert out["k"].tolist() == ["2", "10", "a", "b", "b", "B"]
    assert out[out.k == "b"]["i"].tolist() == [0, 5]


def test_select_grid_with_unknown_and_type():
    df = pd.DataFrame({"a": ["1", "2"], "b": ["x", "y"], "c": [1, 2]})
    out = rt.apply_select(df, [{"field": "b", "selected": False}, {"field": "a", "selected": True, "rename": "A", "type": "Int32"},
                               {"field": "*Unknown", "selected": True}])
    assert list(out.columns) == ["A", "c"]
    assert out["A"].tolist() == [1, 2]


def test_join_right_prefix_sort_and_anchors():
    left = pd.DataFrame({"k": [2, 1, 3], "v": ["b", "a", "c"]})
    right = pd.DataFrame({"k": [1, 2, 4], "v": ["x", "y", "z"]})
    res = rt.join(left, right, ["k"], ["k"])
    assert list(res["Join"].columns) == ["k", "v", "Right_k", "Right_v"]
    assert res["Join"]["k"].tolist() == [1, 2]
    assert res["Left"]["k"].tolist() == [3]
    assert res["Right"]["k"].tolist() == [4]


def test_join_select_grid_input_prefixes():
    left = pd.DataFrame({"id": [1], "name": ["beer"]})
    right = pd.DataFrame({"id": [1], "name": ["brewery"]})
    sel = [{"field": "Right_name", "selected": True, "rename": "Brewery", "input": "Right_"},
           {"field": "Left_name", "selected": True, "rename": "Beer", "input": "Left_"},
           {"field": "*Unknown", "selected": False}]
    out = rt.join(left, right, ["id"], ["id"], select=sel)["Join"]
    assert list(out.columns) == ["Brewery", "Beer"]
    assert out.iloc[0].tolist() == ["brewery", "beer"]


def test_summarize_null_group_kept_and_sorted():
    df = pd.DataFrame({"g": ["b", None, "a", "b"], "x": [1, 2, 3, 4]})
    out = rt.summarize(df, ["g"], [("g", "GroupBy", "g", {}), ("x", "Sum", "Sum_x", {}), ("x", "Count", "Count", {})])
    assert out["Sum_x"].tolist() == [3, 5, 2]
    assert out["g"].tolist()[:2] == ["a", "b"] and pd.isna(out["g"].tolist()[2])


def test_summarize_empty_input_no_row():
    assert len(rt.summarize(pd.DataFrame({"x": []}), [], [("x", "Sum", "Sum_x", {})])) == 0


def test_summarize_concat_separator():
    df = pd.DataFrame({"g": [1, 1], "s": ["a", "b"]})
    out = rt.summarize(df, ["g"], [("g", "GroupBy", "g", {}), ("s", "Concat", "c", {"start": "[", "sep": ";", "end": "]"})])
    assert out["c"].tolist() == ["[a;b]"]


def test_transpose_row_major():
    df = pd.DataFrame({"id": [1, 2], "a": [10, 20], "b": [11, 21]})
    out = rt.transpose(df, ["id"], ["a", "b"])
    assert out.values.tolist() == [[1, "a", 10], [1, "b", 11], [2, "a", 20], [2, "b", 21]]


def test_crosstab_case_merge_and_sanitized_headers():
    df = pd.DataFrame({"g": [1, 1, 2], "h": ["New York", "new york", "Boston"], "v": [1, 2, 5]})
    out = rt.crosstab(df, ["g"], "h", "v", "Sum")
    assert list(out.columns) == ["g", "Boston", "New_York"]
    assert out["New_York"].tolist()[0] == 3


def test_multi_row_running_value_and_nearest():
    df = pd.DataFrame({"v": [1, 2, 3]})
    out = rt.multi_row(df, "rt", lambda r, R, x: x.add(R(-1, "rt"), r["v"]), out_type="Int32", create=True)
    assert out["rt"].tolist() == [1, 3, 6]
    out2 = rt.multi_row(df, "p", lambda r, R, x: R(-1, "v"), other_rows="Nearest", create=True)
    assert out2["p"].tolist() == [1, 1, 2]


def test_running_total_null_as_zero():
    out = rt.running_total(pd.DataFrame({"x": [1, None, 2]}), ["x"])
    assert out["RunTot_x"].tolist() == [1, 1, 3]


def test_text_to_columns_char_set_delimiters():
    df = pd.DataFrame({"s": ["a,b;c", "d"]})
    out = rt.text_to_columns(df, "s", ",;", 2)
    assert out["s1"].tolist() == ["a", "d"] and out["s2"].tolist()[0] == "b;c" and pd.isna(out["s2"].tolist()[1])


def test_record_id_first_and_padded():
    out = rt.record_id(pd.DataFrame({"x": ["a", "b"]}), "ID", 1, "V_String", 3)
    assert list(out.columns) == ["ID", "x"] and out["ID"].tolist() == ["001", "002"]


def test_generate_rows_and_unchanged_loop():
    df = pd.DataFrame({"lb": [1], "ub": [3]})
    out = rt.generate_rows(df, "lb", lambda r, x: r["lb"], lambda r, x: x.le(r["lb"], r["ub"]), lambda r, x: x.add(r["lb"], 1))
    assert out["lb"].tolist() == [1, 2, 3]
    with pytest.raises(rt.FormulaError):
        rt.generate_rows(df, "lb", lambda r, x: 1, lambda r, x: True, lambda r, x: 1)


def test_append_fields_cartesian():
    out = rt.append_fields(pd.DataFrame({"t": [1, 2]}), pd.DataFrame({"s": ["a", "b", "c"]}))
    assert len(out) == 6


def test_find_replace_any_part():
    df = pd.DataFrame({"s": ["I like NYC", "nothing"]})
    lk = pd.DataFrame({"f": ["NYC"], "r": ["New York"]})
    out = rt.find_replace(df, lk, "f", "s", "any", replace_field="r")
    assert out["s"].tolist() == ["I like New York", "nothing"]


def test_data_cleansing_defaults():
    df = pd.DataFrame({"s": ["  a ", None], "n": [1.0, None]})
    out = rt.data_cleansing(df, ["s", "n"])
    assert out["s"].tolist() == ["a", ""] and out["n"].tolist() == [1.0, 0.0]


def test_python_tool_shim():
    code = "from ayx import Alteryx\ndf = Alteryx.read('#1')\ndf['y'] = df['x'] * 2\nAlteryx.write(df, 1)\n"
    outs = rt.run_python_tool(code, [pd.DataFrame({"x": [1, 2]})])
    assert outs[1]["y"].tolist() == [2, 4]


def test_select_records():
    df = pd.DataFrame({"x": range(10)})
    assert rt.select_records(df, "1\n3-4\n9+")["x"].tolist() == [0, 2, 3, 8, 9]


def test_json_parse_leaves():
    df = pd.DataFrame({"id": [1], "j": ['{"a": {"b": [10, {"c": true}]}, "d": null}']})
    out = rt.json_parse(df, "j")
    assert out["JSON_Name"].tolist() == ["a.b.0", "a.b.1.c", "d"]
    assert out["JSON_ValueString"].tolist()[:2] == ["10", "true"] and pd.isna(out["JSON_ValueString"].tolist()[2])
    assert list(out.columns) == ["id", "JSON_Name", "JSON_ValueString"]
    typed = rt.json_parse(df, "j", single_field=False)
    assert typed["JSON_ValueInt"].tolist()[0] == 10 and typed["JSON_ValueBool"].tolist()[1] is True


def test_join_multiple_by_position_pads():
    a = pd.DataFrame({"x": [1, 2, 3]})
    b = pd.DataFrame({"x": [9], "y": ["q"]})
    out = rt.join_multiple_by_position([a, b])
    assert list(out.columns) == ["x", "Input_#2_x", "y"] and len(out) == 3
    assert len(rt.join_multiple_by_position([a, b], inner_only=True)) == 1


def test_dynamic_select_and_rename_formula():
    df = pd.DataFrame({"Year": [2020], "Applicants": [5], "Other": ["x"]})
    out = rt.dynamic_select_formula(df, lambda d, r: r.in_(d["Name"], ["year", "APPLICANTS"]))
    assert list(out.columns) == ["Year", "Applicants"]
    out2 = rt.dynamic_select_formula(df, lambda d, r: r.eq(d["Type"], "V_WString"))
    assert list(out2.columns) == ["Other"]
    ren = rt.dynamic_rename_formula(pd.DataFrame({"CPI : Food": [1], "b": [2]}),
                                    lambda d, r: r.iif(r.contains(d["_CurrentField_"], ":"), r.right(d["_CurrentField_"], 4), d["_CurrentField_"]))
    assert list(ren.columns) == ["Food", "b"]


def test_find_replace_multiple_is_one_pass():
    """Replaced text is not searched again: with VII = 7 and I = 1, a second pass would change what the first one wrote."""
    lk = pd.DataFrame({"f": ["VII", "V", "I"], "r": ["seven I", "five", "1"]})
    out = rt.find_replace(pd.DataFrame({"s": ["XVII V", "II", None]}), lk, "f", "s", "any", replace_field="r", replace_multiple=True)
    assert out["s"].tolist()[:2] == ["Xseven I five", "11"] and pd.isna(out["s"].iloc[2])


def test_data_cleansing_option_order():
    """A blank that a removed letter leaves at an end is trimmed, because the macro trims after it removes."""
    out = rt.data_cleansing(pd.DataFrame({"s": ["12 kg", "a  b"]}), ["s"], remove_letters=True, collapse_ws=True)
    assert out["s"].tolist() == ["12", ""]


def test_xml_parse():
    df = pd.DataFrame({"id": [1, 2], "x": ['<?xml version="1.0" encoding="UTF-16"?><c><Venue>Hall</Venue><w n="1">A</w><w>B</w></c>', None]})
    out = rt.xml_parse(df, "x", parse_root=True, child_values=True)
    assert list(out.columns) == ["id", "x", "Venue", "w", "w_n", "w_2"]
    assert out.loc[0, ["Venue", "w", "w_n", "w_2"]].tolist() == ["Hall", "A", "1", "B"] and out["Venue"].isna().tolist() == [False, True]
    out = rt.xml_parse(df.head(1), "x", "w", outer_xml=True)
    assert out["w"].tolist() == ["A", "B"] and out["w_OuterXML"].tolist() == ['<w n="1">A</w>', "<w>B</w>"]
    with pytest.raises(Exception, match="entity"):
        rt.xml_parse(pd.DataFrame({"x": ['<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>']}), "x", parse_root=True)


def test_union_manual():
    a, b = pd.DataFrame({"id": [1], "x": ["a"], "extra": [9]}), pd.DataFrame({"key": [2], "note": ["n"]})
    out = rt.union_manual([a, b], [{"id": 1, "x": 2}, {"key": 1, "note": 3}])
    assert list(out.columns) == ["id", "x", "note"] and out["id"].tolist() == [1, 2]
    assert out["x"].iloc[0] == "a" and pd.isna(out["x"].iloc[1]) and out["note"].iloc[1] == "n"
    with pytest.raises(rt.AlteryxCaveat, match="gone"):
        rt.union_manual([a, b], [{"gone": 1}, {"key": 1}])


def test_a_repeated_new_field_is_numbered():
    df = pd.DataFrame({"Name": ["Ann", "Bob"], "x": [1, 2]})
    once = rt.regex_tool(df, "Name", "A.*", "match")
    twice = rt.regex_tool(once, "Name", "B.*", "match")
    assert twice["Name_Matched"].tolist() == [True, False] and twice["Name_Matched2"].tolist() == [False, True]
    assert list(rt.running_total(rt.running_total(df, ["x"]), ["x"]).columns) == ["Name", "x", "RunTot_x", "RunTot_x_2"]


def test_field_names_match_whatever_their_case():
    df = pd.DataFrame({"Item": [2, 1], "Priority": ["b", "a"]})
    assert rt.sort(df, ["item"], [True])["Item"].tolist() == [1, 2]
    assert list(rt.apply_select(df, [{"field": "priority", "selected": True}, {"field": "*Unknown", "selected": False}]).columns) == ["Priority"]
    j = rt.join(df, df.rename(columns={"Priority": "Store"}), ["ITEM"], ["item"], select=[{"field": "Right_item", "selected": False}, {"field": "*Unknown", "selected": True}])["Join"]
    assert list(j.columns) == ["Item", "Priority", "Store"]
    assert rt.formula(df, lambda r, this: r["ITEM"] + 1).tolist() == [3, 2]
    assert rt.multi_row(df, "n", lambda row, R, this: row["ITEM"] + (R(-1, "item") or 0), create=True)["n"].tolist() == [2, 3]
    assert rt.datetime_tool(pd.DataFrame({"d": ["16-JUN-01"]}), "D", "d/-Mon.-yy", False)["DateTime_Out"].astype(str).tolist()[0].startswith("2001-06-16")
    assert rt.transpose(df, ["item"], ["priority", "not there"])["Name"].tolist() == ["Priority", "Priority"]


def test_append_fields_twice_names_the_first_ones_target():
    a = pd.DataFrame({"n": [1, 2]})
    twice = rt.append_fields(rt.append_fields(a, a), a)
    assert list(twice.columns) == ["n", "Target_Source_n", "Source_n"] and len(twice) == 8
    picked = rt.append_fields(rt.append_fields(a, a), a, select=[{"field": "Target_Source_n", "selected": True, "rename": "m", "input": "Target_"}, {"field": "*Unknown", "selected": False}])
    assert list(picked.columns) == ["m"]


def test_boost_letter_case_classes():
    assert rt.regex_match("Kalamazoo MI 49001", r".+\s(\u\u).*", 0) is True
    assert rt.regex_match("ab", r"\l\L", 0) is False and rt.regex_match("aB", r"[\l][\u]", 0) is True


def test_first_row_names_are_numbered_and_extra_columns():
    df = pd.DataFrame([["a", None, None], [1, 2, 3]], columns=["F1", "F2", "F3"])
    assert list(rt.dynamic_rename(df, "FirstRow").columns) == ["a", "Field_4", "Field_4_2"]
    parts = pd.DataFrame({"x": ["a,b,c"]})
    assert list(rt.text_to_columns(parts, "x", ",", 2, root="").columns) == ["x", "1", "2"]
    assert rt.text_to_columns(parts, "x", ",", 2, extra="drop")["x2"].tolist() == ["b"]


def test_join_moves_a_taken_right_name_on():
    left, right = pd.DataFrame({"k": [1], "x": ["l"]}), pd.DataFrame({"k": [1], "Right_x": ["old"], "x": ["r"]})
    out = next(iter(rt.join(left, right, ["k"], ["k"]).values()))
    assert out.columns.is_unique and out["Right_x"].tolist() == ["r"] and out["Right_Right_x"].tolist() == ["old"]
