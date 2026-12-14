import datetime as dt

import pytest

from ssis_to_dagster.expr import ExprError, translate
from ssis_to_dagster.runtime import Ctx, fx


def ctx(**vars):
    return Ctx("P", [(f"User::{k}", v, None) for k, v in vars.items()], {"$Project::Folder": "C:\\in", "$Package::N": 3}, {}, log=lambda *a: None)


def ev(text, c=None, row=None, **kw):
    r = translate(text, **kw)
    return eval(r.code, {"fx": fx, "ctx": c or ctx(), "r": row or {}, "datetime": dt})


@pytest.mark.parametrize("text,want", [
    ('"a" + "b"', "ab"),
    ("7 / 2", 3),                     # integer division, as in SSIS
    ("-7 / 2", -3),                   # truncates toward zero
    ("7 % 3", 1),
    ("(DT_R8)7 / 2", 3.5),
    ('(DT_WSTR, 5)12345', "12345"),
    ('(DT_I4)"42" + 1', 43),
    ('UPPER(LEFT(TRIM("  hello "), 1)) + LOWER(SUBSTRING("hELLO", 2, 4))', "Hello"),
    ('FINDSTRING("a,b,c", ",", 2)', 4),
    ('TOKEN("a|b|c", "|", 2)', "b"),
    ('REPLACE("2026-12-14", "-", "")', "20261214"),
    ("1 == 1 ? \"y\" : \"n\"", "y"),
    ("ISNULL(NULL(DT_WSTR, 10))", True),
    ("NULL(DT_I4) + 1", None),          # NULL propagates
    ('REPLACENULL(NULL(DT_WSTR, 5), "x")', "x"),
    ('LEN("abc") > 2 && LEN("") == 0', True),
    ('DATEPART("yyyy", (DT_DBTIMESTAMP)"2026-12-14 10:00:00")', 2026),
    ('DATEDIFF("dd", (DT_DBTIMESTAMP)"2026-12-01", (DT_DBTIMESTAMP)"2026-12-14")', 13),
    ('(DT_WSTR, 30)DATEADD("Minute", -5, (DT_DBTIMESTAMP)"2026-12-14 10:00:00")', "2026-12-14 09:55:00"),
    ("@[$Project::Folder] + \"\\\\a.csv\"", "C:\\in\\a.csv"),
    ("@[$Package::N] * 2", 6),
])
def test_values(text, want):
    assert ev(text) == want


def test_variables_and_assignment():
    c = ctx(Day=1)
    r = translate("@Day = @Day + 1", allow_assign=True)
    assert r.assigns == "Day" and "User::Day" in r.variables or "Day" in r.variables
    c.set(r.assigns, eval(r.code, {"fx": fx, "ctx": c}))
    assert c.v("User::Day") == 2


def test_lazy_logic_does_not_evaluate_the_other_side():
    # SSIS evaluates || and && left to right with short circuit: the division never runs
    assert ev("1 == 1 || 1 / 0 == 1") is True
    assert ev("1 == 2 && 1 / 0 == 1") is False


def test_data_flow_columns_by_lineage_and_friendly_name():
    lineage = {"Pkg\\DF\\Src.Outputs[O].Columns[Color]": "Color"}
    assert ev("UPPER(#{Pkg\\DF\\Src.Outputs[O].Columns[Color]})", row={"Color": "red"}, flow=True, lineage=lineage) == "RED"
    assert ev('ISNULL(Color) ? "N/A" : Color', row={"Color": None}, flow=True) == "N/A"
    assert ev("[List Price] * 2", row={"List Price": 2}, flow=True) == 4


@pytest.mark.parametrize("text", ['@[User::X] +', "FOO(1)", "(DT_WHAT)1", '"unterminated'])
def test_unknown_input_raises(text):
    with pytest.raises(ExprError):
        translate(text)
