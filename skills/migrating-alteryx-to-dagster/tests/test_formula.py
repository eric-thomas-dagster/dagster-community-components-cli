"""The formula parser and emitter: precedence, IF chains, IN, comments, constants, and loud failure on what is not
translated. Each translated expression is also evaluated with the runtime to check its value."""
import pandas as pd
import pytest

from alteryx_to_dagster import formula as F
from alteryx_to_dagster import runtime as rt


def ev(src, df=None, **kw):
    em = F.translate(src, **kw)
    df = df if df is not None else pd.DataFrame({"x": [1]})
    return eval(em.code, {"df": df, "rt": rt})  # noqa: S307 - our own generated code


def test_and_or_left_to_right():
    # Alteryx: AND and OR have equal precedence, left to right. Python would read True || True && False as True.
    assert ev("1=1 || 1=1 && 1=0") is False
    assert ev("1=0 && 1=1 || 1=1") is True


def test_arithmetic_precedence():
    assert ev("1 + 2 * 3") == 7
    assert ev("(1 + 2) * 3") == 9
    assert ev("-2 + 5") == 3


def test_if_elseif_chain():
    df = pd.DataFrame({"v": [1, 5, 10]})
    out = ev('IF [v] < 3 THEN "low" ELSEIF [v] < 8 THEN "mid" ELSE "high" ENDIF', df)
    assert out.tolist() == ["low", "mid", "high"]


def test_if_without_else_is_null():
    assert ev('if 1=0 then "a" endif') is None


def test_in_and_not_in():
    df = pd.DataFrame({"s": ["A", "b", "c"]})
    assert ev('[s] IN ("a", "B")', df).tolist() == [True, True, False]
    assert ev('[s] NOT IN ("a")', df).tolist() == [False, True, True]


def test_comments_and_keywords_case():
    assert ev("// comment\nIIF(TRUE, 1, 2) /* block */") == 1


def test_field_names_with_spaces_and_functions_case_blind():
    df = pd.DataFrame({"Sales Rep": ["ann"]})
    assert ev("UpperCase([Sales Rep])", df).tolist() == ["ANN"]


def test_constants_inlined():
    em = F.translate("[User.Rate] * 2", constants={"User.Rate": ("1.5", True)})
    assert em.code == "rt.mul(1.5, 2)"
    assert any("inlined" in c for c in em.caveats)


def test_unknown_function_and_percent_fail():
    with pytest.raises(F.Untranslatable):
        F.translate("Spatial_Area([geom])")
    with pytest.raises(F.Untranslatable):
        F.translate("5 % 2")
    with pytest.raises(F.Untranslatable):
        F.translate("[Row-1:x]")
    with pytest.raises(F.Untranslatable):
        F.translate("DateTimeFormat([d], '%A', 'French')")


def test_row_refs_and_self_reference():
    node = F.parse("[Row-1:total] + [v]")
    assert F.references_self(node, "total")
    em = F.translate("[Row-1:total] + [v]", row_ref=lambda o, n: f"R({o}, {n!r})")
    assert "R(-1, 'total')" in em.code


def test_function_arity_checked():
    with pytest.raises(F.Untranslatable):
        F.translate("Left([x])")


def test_every_function_has_a_runtime_implementation():
    # the generated alteryx_rt is runtime.py plus every runtime_*.py (convert.RUNTIME_SOURCE)
    from alteryx_to_dagster.convert import RUNTIME_SOURCE
    import sys
    import types
    mod = types.ModuleType("alteryx_rt_check")
    sys.modules[mod.__name__] = mod  # dataclasses in the runtime look their module up
    try:
        exec(compile(RUNTIME_SOURCE, "alteryx_rt.py", "exec"), mod.__dict__)
    finally:
        sys.modules.pop(mod.__name__, None)
    for name, (fn, *_rest) in F.FUNCTIONS.items():
        assert hasattr(mod, fn), name


def test_bare_field_name_is_a_field():
    em = F.translate("TestCount <= 1000")
    assert em.code == "rt.le(df['TestCount'], 1000)" and any("without brackets" in c for c in em.caveats)
