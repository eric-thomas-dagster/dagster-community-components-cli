"""Runtime and converter behaviour added to close TODOs and stubs: app questions, Join naming, Mongo flattening, file
options, batch and iterative macros."""
import os

import pandas as pd
import pytest

from alteryx_to_dagster import macros as M
from alteryx_to_dagster import runtime as rt


def test_app_value_env_then_default(monkeypatch):
    monkeypatch.delenv("ALTERYX_APP_X", raising=False)
    assert rt.app_value("X", "5", "ALTERYX_APP_X") == 5
    monkeypatch.setenv("ALTERYX_APP_X", "abc")
    assert rt.app_value("X", "5", "ALTERYX_APP_X") == "abc"


def test_join_right_prefix_dropped_when_left_field_deselected():
    left = pd.DataFrame({"id": [1, 2], "a": ["x", "y"]})
    right = pd.DataFrame({"id": [1, 2], "b": [10, 20]})
    sel = [{"field": "Left_id", "selected": False, "input": "Left_"}, {"field": "Left_a", "selected": True, "input": "Left_"},
           {"field": "Right_id", "selected": True, "input": "Right_"}, {"field": "Right_b", "selected": True, "input": "Right_"},
           {"field": "*Unknown", "selected": False}]
    j = rt.join(left, right, ["id"], ["id"], select=sel)["Join"]
    assert list(j.columns) == ["a", "id", "b"]
    kept = rt.join(left, right, ["id"], ["id"])["Join"]
    assert "Right_id" in kept.columns


def test_join_multiple_grid_names_map_onto_output():
    a = pd.DataFrame({"k": [1], "Text": ["one"]})
    b = pd.DataFrame({"k": [1], "Text": ["two"]})
    sel = [{"field": "Input_#1_Text", "selected": True, "rename": "First"}, {"field": "Input_#2_Text", "selected": True, "rename": "Second"},
           {"field": "*Unknown", "selected": False}]
    out = rt.join_multiple_by_position([a[["Text"]], b[["Text"]]], select=sel)
    assert list(out.columns) == ["First", "Second"] and out.iloc[0].tolist() == ["one", "two"]


def test_mongo_shape_flattens_with_positions_and_saved_order():
    df = pd.DataFrame([{"_id": "1", "R": [{"F": "a.txt"}, {"F": "b.txt"}], "n": {"x": "3"}}])
    out = rt.mongo_shape(df, fields=["n.x", "R.0.F", "Missing"], types={"n.x": ("Int32", None)})
    assert list(out.columns)[:3] == ["n.x", "R.0.F", "Missing"]
    assert out.loc[0, "n.x"] == 3 and out.loc[0, "R.0.F"] == "a.txt" and pd.isna(out.loc[0, "Missing"])
    assert "R.1.F" in out.columns and "_id" in out.columns


def test_ensure_fields_adds_missing_only():
    out = rt.ensure_fields(pd.DataFrame({"a": [1]}), ["a", "Processed?"], "Bool")
    assert list(out.columns) == ["a", "Processed?"] and out["a"].tolist() == [1] and out["Processed?"].isna().all()


def test_add_file_name_modes(tmp_path, monkeypatch):
    monkeypatch.setenv("ALTERYX_DATA_DIR", str(tmp_path))
    df = pd.DataFrame({"a": [1]})
    assert rt.add_file_name(df, "${ALTERYX_DATA_DIR}/x.xlsx", "Path")["FileName"][0] == os.path.abspath(str(tmp_path / "x.xlsx"))
    assert rt.add_file_name(df, "${ALTERYX_DATA_DIR}/x.xlsx", "NameOnly")["FileName"][0] == "x"


def test_write_multifile_one_file_per_value(tmp_path, monkeypatch):
    monkeypatch.setenv("ALTERYX_DATA_DIR", str(tmp_path))  # a saved Windows path lands in the data directory
    df = pd.DataFrame({"out": [r"C:\\old\\a.csv", r"C:\\old\\b.csv", r"C:\\old\\a.csv"], "v": [1, 2, 3]})
    res = rt.write_multifile(df, str(tmp_path / "base.csv"), "out", mode="Path", fmt="csv")
    assert res["records"].tolist() == [2, 1]
    assert pd.read_csv(tmp_path / "a.csv").columns.tolist() == ["v"]
    rt.write_multifile(df.assign(out=["x", "y", "x"]), str(tmp_path / "base.csv"), "out", mode="AppendSuffix", keep_field=True)
    assert (tmp_path / "basex.csv").exists() and "out" in pd.read_csv(tmp_path / "basey.csv").columns


def test_read_delimited_without_header(tmp_path):
    (tmp_path / "f.csv").write_text("1,a\n2,b\n", encoding="utf-8")
    out = rt.read_delimited(str(tmp_path / "f.csv"), ",", header=False)
    assert list(out.columns) == ["Field_1", "Field_2"] and out["Field_1"].tolist() == ["1", "2"]


def test_run_batch_macro_once_per_control_record():
    def build(cp):
        def run(inputs, context=None):
            d = inputs["Input"]
            return {"Output": d[d["k"] == cp[0]].assign(batch=cp[0])}
        return run
    data = pd.DataFrame({"k": ["a", "b", "a"], "v": [1, 2, 3]})
    control = pd.DataFrame({"key": ["a", "b", "a"]})
    out = rt.run_batch_macro(build, {"Input": data}, control, ["key"])["Output"]
    assert out["v"].tolist() == [1, 3, 2, 1, 3]  # a repeated control record runs again
    assert rt.run_batch_macro(build, {"Input": data}, control.iloc[0:0], ["key"])["Output"].empty


def test_run_iterative_macro_until_empty_and_limit(monkeypatch):
    def build(cp):
        def run(inputs, context=None):
            d = inputs["Input"]
            i = rt.engine_constant("IterationNumber")
            return {"Output": d[d["n"] <= 1].assign(it=i), "Iteration": d[d["n"] > 1].assign(n=lambda x: x["n"] - 1)}
        return run
    data = pd.DataFrame({"n": [1, 3]})
    out = rt.run_iterative_macro(build, {"Input": data}, "Input", "Iteration", outputs=["Output", "Iteration"])
    assert out["Output"]["it"].tolist() == [0, 2] and out["Iteration"].empty
    capped = rt.run_iterative_macro(build, {"Input": data}, "Input", "Iteration", limit=1, limit_behavior="Output", outputs=["Output", "Iteration"])
    assert capped["Iteration"]["n"].tolist() == [2]
    with pytest.raises(rt.AlteryxCaveat):
        rt.run_iterative_macro(build, {"Input": data}, "Input", "Iteration", limit=1, limit_behavior="Error")
    assert "ALTERYX_ENGINE_ITERATIONNUMBER" not in os.environ


def test_control_parameter_markers_become_code():
    src = "x = 'ZZCP0ZZ'\ny = 'pre ZZCP1ZZ post'\nz = ZZCP0ZZ + 1  # ZZCP9ZZ in a comment\n"
    out = M.substitute_marks(src)
    assert "x = cp[0]" in out and "('pre ' + cp[1] + ' post')" in out and "rt.cp_number(cp[0]) + 1" in out
    assert rt.cp_number("2") == 2 and rt.cp_number("2.5") == 2.5


def test_batch_macro_with_no_control_records_keeps_saved_fields():
    def build(cp):
        return lambda inputs, context=None: {"Output": inputs["Input"]}
    out = rt.run_batch_macro(build, {"Input": pd.DataFrame({"a": [1]})}, pd.DataFrame({"key": []}), ["key"],
                             saved_fields={"Output": ["FileName", "Column1"]})["Output"]
    assert out.empty and list(out.columns) == ["FileName", "Column1"]


def test_excel_path_spec_and_runtime_absolute_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("ALTERYX_DATA_DIR", str(tmp_path))
    book = tmp_path / "book.xlsx"
    with pd.ExcelWriter(book) as w:
        pd.DataFrame({"a": [1]}).to_excel(w, sheet_name="One", index=False)
        pd.DataFrame({"b": [2, 3]}).to_excel(w, sheet_name="Two", index=False)
    assert rt.read_excel_path("${ALTERYX_DATA_DIR}/book.xlsx|||<List of Sheet Names>")["Sheet Names"].tolist() == ["One", "Two"]
    assert rt.read_excel_path("${ALTERYX_DATA_DIR}/book.xlsx|||`Two$`")["b"].tolist() == [2, 3]
    # a Directory FullPath (absolute) placed after the data-dir prefix by a control parameter
    assert rt.expand_path("${ALTERYX_DATA_DIR}/" + str(book) + "|||Two") == str(book) + "|||Two"
    assert rt.expand_path("${ALTERYX_DATA_DIR}/C:\\elsewhere\\book.xlsx").replace("\\", "/") == str(tmp_path / "book.xlsx").replace("\\", "/")
    assert rt.add_file_name(pd.DataFrame({"x": [1]}), "${ALTERYX_DATA_DIR}/book.xlsx|||Two")["FileName"][0].endswith("book.xlsx|||Two")


def test_datetimeparse_year_digits():
    # Alteryx docs: %y reads up to 4 digits, %Y 2 or 4; 2 digits fall in current year -66 .. +33
    assert rt.datetimeparse("April 03, 2013", "%B %d, %y", "English") == "2013-04-03"
    assert rt.datetimeparse("03-04-99", "%d-%m-%Y") == "1999-04-03"
    assert rt.datetimeparse("2013-05-01", "%Y-%m-%d") == "2013-05-01"


def test_action_formula_reads_destination_and_answer():
    from alteryx_to_dagster.convert import _eval_action_formula
    assert _eval_action_formula('IIF(Length([Text Box Result]) == 0, "True", "False")', "") == "True"
    assert _eval_action_formula('IIF(Length([Text Box Result]) == 0, "True", "False")', "x") == "False"
    assert _eval_action_formula("Replace([Destination], 'localhost', [#1])", "srv", "http://localhost/a") == "http://srv/a"
    assert _eval_action_formula("[A] + [B]", "x") is None  # two questions: not evaluated


# ---- found by the Weekly Challenge corpus (WillHolbrook/alteryx-weekly-challenges, official solutions with saved answers)

def test_summarize_ignore_zeros_and_empty_separator():
    s = pd.Series(["0", "2", "4", None, "0"])
    assert rt._agg(s, "AvgNo0", {}) == 3.0 and rt._agg(s, "Avg", {}) == 1.5
    assert rt._agg(pd.Series(["0"]), "AvgNo0", {}) is None
    assert rt._agg(pd.Series(["f", "f"]), "Concat", {"start": "", "sep": "", "end": ""}) == "ff"


def test_empty_separator_element_is_no_separator():
    import xml.etree.ElementTree as ET
    from alteryx_to_dagster.model import Tool
    import alteryx_to_dagster.tools  # noqa: F401  (tools imports tools_more; importing tools_more first is circular)
    from alteryx_to_dagster.tools_more import _summ_actions
    cfg = ET.fromstring('<Configuration><SummarizeFields>'
                        '<SummarizeField field="r" action="Concat" rename="a"><Concat_Start /><Separator /><Concat_End /></SummarizeField>'
                        '<SummarizeField field="r" action="Concat" rename="b" /></SummarizeFields></Configuration>')
    t = Tool(tool_id="1", plugin="AlteryxBasePluginsGui.Summarize.Summarize", config=cfg)
    acts = _summ_actions(t)
    assert acts[0][3]["sep"] == "" and acts[1][3]["sep"] == ","


def test_datetime_tool_reads_two_digit_years():
    out = rt.datetime_tool(pd.DataFrame({"dob": ["5/27/92", "12/01/2001", "x"]}), "dob", "MM/dd/yyyy", False)
    assert out["DateTime_Out"].tolist()[:2] == ["1992-05-27", "2001-12-01"] and pd.isna(out["DateTime_Out"].tolist()[2])


def test_repeated_upstream_gets_one_asset_in():
    from alteryx_to_dagster.tools import _ins_code
    insd, args, prelude = _ins_code(["a", "b", "a"])
    assert insd.count("AssetIn") == 2 and '"in2"' not in insd
    assert args == ["context: dg.AssetExecutionContext", "in0: pd.DataFrame", "in1: pd.DataFrame"]
    assert prelude == "in2 = in0.copy()\n"


def test_connection_env_name_never_holds_a_credential(tmp_path):
    """The env var name was a slug of the first 30 characters of the connection string, so a short one put the password
    in the name (and from there in code, YAML, .env.example and reports)."""
    from alteryx_to_dagster import plan as P
    from alteryx_to_dagster.convert import convert_paths
    assert P.conn_env_name("DSN=a;UID=b;PWD=hunter2") == "ALTERYX_CONN_DSN_A"
    assert "SA" not in P.conn_env_name("Server=h;Database=d;User Id=sa;Password=p").split("_")
    assert "ENCPWD" not in P.conn_env_name("Server=h;pwd=__EncPwd1__abcdef")
    wf = tmp_path / "leak.yxmd"
    wf.write_text('<?xml version="1.0"?><AlteryxDocument yxmdVer="2020.1"><Nodes><Node ToolID="1"><GuiSettings '
                  'Plugin="AlteryxBasePluginsGui.DbFileInput.DbFileInput"><Position x="0" y="0"/></GuiSettings><Properties><Configuration>'
                  '<File>odbc:DSN=a;UID=bob;PWD=hunter2|||sales</File></Configuration></Properties></Node></Nodes><Connections/></AlteryxDocument>',
                  encoding="utf-8")
    convert_paths([wf], tmp_path / "out", "leakpkg", [])
    for f in (tmp_path / "out").rglob("*"):
        if f.is_file() and f.suffix in (".py", ".yaml", ".md", ".json", ".example", ".toml", ".txt"):
            assert "hunter2" not in f.read_text(encoding="utf-8", errors="replace").lower(), f


def test_text_to_columns_split_to_rows_from_config_shape():
    """No SplitToRows element is saved: split-to-rows is the config without ErrorHandling and RootName (corpus: 28 tools)."""
    import xml.etree.ElementTree as ET
    import alteryx_to_dagster.tools  # noqa: F401  (import order: tools before tools_more)
    from alteryx_to_dagster import tools_more as TM
    from alteryx_to_dagster.model import Tool
    from alteryx_to_dagster.plan import ToolPlan

    class Ctx:
        pkg, wslug, macro_mode = "p", "w", False
        def asset_name(self, tool, anchor="Output"):
            return "w__t1_" + anchor.lower()
        def inputs(self, *a, **k):
            return []
    rows = ET.fromstring('<Configuration><Field>Values</Field><Delimeters value="," /><NumFields value="1" /><Flags value="8" /></Configuration>')
    cols = ET.fromstring('<Configuration><Field>V</Field><NumFields value="3" /><ErrorHandling>Last</ErrorHandling>'
                         '<RootName>V</RootName><Delimeters value="," /><Flags value="0" /></Configuration>')
    seen = {}
    orig = TM._single
    try:
        TM._single = lambda ctx, tool, p, body, *a, **k: seen.setdefault(tool.tool_id, body)
        for tid, cfg in (("1", rows), ("2", cols)):
            TM.h_text_to_columns(Ctx(), Tool(tool_id=tid, plugin="AlteryxBasePluginsGui.TextToColumns.TextToColumns", config=cfg), ToolPlan(tid, "TextToColumns", ""))
    finally:
        TM._single = orig
    assert "to_rows=True" in seen["1"] and "to_rows=False" in seen["2"]


def test_boost_regex_word_anchors_posix_classes_and_quoting():
    """Boost syntax Python reads differently: \\< \\> were literal < >, so a workflow's RegEx parsed nothing."""
    import re
    from alteryx_to_dagster import runtime as rt
    pat = r"`(\<\w+\>)`\sVALUES\s\((.*)\);"
    m = re.search(rt.boost_re(pat), "`city` VALUES (1,'Kabul');")
    assert m and m.group(1) == "city" and m.group(2) == "1,'Kabul'"
    assert re.fullmatch(rt.boost_re(r"[[:alpha:]]+[[:digit:]]"), "abc1")
    assert re.fullmatch(rt.boost_re(r"\Q1.5+\E"), "1.5+") and not re.fullmatch(rt.boost_re(r"\Q1.5\E"), "125")
    assert rt.boost_re(r"\\<") == r"\\<"  # an escaped backslash then a literal <
    assert bool(rt.regex_match("cat dog", r".*\<dog\>")) and not bool(rt.regex_match("catdog", r".*\<dog\>"))
