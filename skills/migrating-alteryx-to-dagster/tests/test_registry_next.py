"""Tools that switched from alteryx_rt to registry components when REGISTRY_MIN reached REGISTRY_NEXT (0.10.234, on PyPI 2026-12-15): text sort,
summarize with Null groups, headerless / one-field CSV read and write, and per-value output file names. The gate stays in the code for the next release."""
import pytest

from alteryx_to_dagster import plan as P
from alteryx_to_dagster import registry_version as RV
from alteryx_to_dagster.convert import convert_paths

from test_convert import _conn, _wf


def _ti(fields):
    meta = "".join(f'<Field name="{n}" type="{t}" size="9" />' for n, t in fields)
    data = "".join("<c>1</c>" for _ in fields)
    return ('<Node ToolID="1"><GuiSettings Plugin="AlteryxBasePluginsGui.TextInput.TextInput" /><Properties><Configuration><NumRows value="1" />'
            f'<Fields>{meta}</Fields><Data><r>{data}</r></Data></Configuration>'
            f'<MetaInfo connection="Output"><RecordInfo>{meta}</RecordInfo></MetaInfo></Properties></Node>')


TI = _ti([("a", "V_String")])


@pytest.fixture
def next_registry():
    """The pinned release includes these options now; kept so each test names the gate it depends on."""
    assert RV.has(RV.REGISTRY_NEXT)


def _plan(tmp_path, body, conns, tid="2"):
    r = convert_paths([_wf(tmp_path, body, conns)], tmp_path / "o", "p", [])[0]
    return r.ctx.plans[tid]


def _doc(p):
    assert len(p.docs) == 1
    return p.docs[0].attributes


SORT = ('<Node ToolID="2"><GuiSettings Plugin="AlteryxBasePluginsGui.Sort.Sort" /><Properties><Configuration><SortInfo locale="1033">'
        '<Field field="a" order="Descending" /></SortInfo></Configuration></Properties></Node>')


def test_pinned_release_includes_the_gated_options():
    assert RV.REGISTRY_MIN == "0.10.237" and RV.has(RV.REGISTRY_NEXT)


def test_text_sort_stays_runtime_when_the_gate_is_off(tmp_path, monkeypatch):
    monkeypatch.setattr(RV, "REGISTRY_MIN", "0.10.232")
    assert _plan(tmp_path, TI + SORT, _conn(1, 2)).status == P.PYTHON


def test_text_sort_uses_registry_by_character(tmp_path, next_registry):
    p = _plan(tmp_path, TI + SORT, _conn(1, 2))
    a = _doc(p)
    assert p.status == P.COMPONENT and p.registry == ["sort"]
    assert a["dictionary_order"] is True and a["dictionary_order_style"] == "by_character"
    assert a["ascending_per_column"] == [False] and a["na_position_per_column"] == ["last"]


SUMM = ('<Node ToolID="2"><GuiSettings Plugin="AlteryxSpatialPluginsGui.Summarize.Summarize" /><Properties><Configuration><SummarizeFields>'
        '<SummarizeField field="a" action="GroupBy" rename="a" /><SummarizeField field="n" action="Sum" rename="Sum_n" />'
        '</SummarizeFields></Configuration></Properties></Node>')
TI_N = _ti([("a", "V_String"), ("n", "Double")])


def test_summarize_keeps_null_groups_with_next(tmp_path, next_registry):
    p = _plan(tmp_path, TI_N + SUMM, _conn(1, 2))
    a = _doc(p)
    assert p.registry == ["summarize"] and p.status == P.COMPONENT
    assert a["dropna_groups"] is False and a["sum_all_null"] == "null"


def _csv_in(path, header, delim=",", fields=("Field_1", "Field_2")):
    meta = "".join(f'<Field name="{f}" type="V_String" size="254" />' for f in fields)
    return (f'<Node ToolID="1"><GuiSettings Plugin="AlteryxBasePluginsGui.DbFileInput.DbFileInput" /><Properties><Configuration>'
            f'<File FileFormat="0">{path}</File><FormatSpecificOptions><HeaderRow>{header}</HeaderRow><Delimeter>{delim}</Delimeter>'
            f'<FieldLen>254</FieldLen></FormatSpecificOptions></Configuration>'
            f'<MetaInfo connection="Output"><RecordInfo>{meta}</RecordInfo></MetaInfo></Properties></Node>')


def test_headerless_csv_input_uses_reader(tmp_path, next_registry):
    p = _plan(tmp_path, _csv_in("C:\\data\\in.csv", "False"), "", tid="1")
    a = _doc(p)
    assert p.registry == ["dataframe_from_csv"] and a["has_header"] is False
    assert a["dtype"] == {"Field_1": "str", "Field_2": "str"} and a["keep_default_na"] is False


def test_headerless_csv_with_own_names_stays_runtime(tmp_path, next_registry):
    p = _plan(tmp_path, _csv_in("C:\\data\\in.csv", "False", fields=("id", "name")), "", tid="1")
    assert p.status == P.PYTHON and not p.docs


def _csv_out(path, header, delim=",", extra=""):
    return (f'<Node ToolID="2"><GuiSettings Plugin="AlteryxBasePluginsGui.DbFileOutput.DbFileOutput" /><Properties><Configuration>'
            f'<File FileFormat="0">{path}</File><FormatSpecificOptions><HeaderRow>{header}</HeaderRow><Delimeter>{delim}</Delimeter>'
            f'<LineEndStyle>LF</LineEndStyle></FormatSpecificOptions>{extra}</Configuration></Properties></Node>')


def test_headerless_csv_output_uses_writer(tmp_path, next_registry):
    p = _plan(tmp_path, TI + _csv_out("C:\\data\\out.csv", "False"), _conn(1, 2))
    a = _doc(p)
    assert p.registry == ["dataframe_to_csv"] and a["header"] is False and a["line_terminator"] == "\n"


def test_no_delimiter_output_single_field(tmp_path, next_registry):
    p = _plan(tmp_path, TI + _csv_out("C:\\data\\out.txt", "True", "\\0"), _conn(1, 2))
    assert _doc(p)["delimiter"] == ""


def test_file_name_from_field_suffix(tmp_path, next_registry):
    extra = "<MultiFile value=\"True\" /><MultiFileField>a</MultiFileField><MultiFileType>AppendSuffix</MultiFileType><KeepField value=\"False\" />"
    p = _plan(tmp_path, TI + _csv_out("C:\\data\\out.csv", "True", ",", extra), _conn(1, 2))
    a = _doc(p)
    assert a["file_name_from_field"] == "a" and a["file_name_mode"] == "suffix" and a["keep_file_name_field"] is False
    assert not p.python


def test_gated_components_materialize_on_the_released_registry(tmp_path, next_registry):
    """Headerless CSV in -> text sort -> headerless CSV out, and a per-value file name output, run on dagster-community-components 0.10.234."""
    from test_end_to_end import _materialize, val
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "in.csv").write_text("b10,x\nB2,y\na,z\n", encoding="utf-8")
    sort = ('<Node ToolID="2"><GuiSettings Plugin="AlteryxBasePluginsGui.Sort.Sort" /><Properties><Configuration><SortInfo locale="1033">'
            '<Field field="Field_1" order="Ascending" /></SortInfo></Configuration></Properties></Node>')
    out = _csv_out("C:\\data\\out.csv", "False").replace('ToolID="2"', 'ToolID="3"')
    split = _csv_out("C:\\data\\part.csv", "True", ",", "<MultiFile value=\"True\" /><MultiFileField>Field_2</MultiFileField>"
                     "<MultiFileType>AppendSuffix</MultiFileType><KeepField value=\"False\" />").replace('ToolID="2"', 'ToolID="4"')
    wf = _wf(tmp_path, _csv_in("C:\\data\\in.csv", "False") + sort + out + split, _conn(1, 2) + _conn(2, 3) + _conn(2, 4))
    results, res, data = _materialize(tmp_path, [wf], "regnext_e2e")
    plans = results[0].ctx.plans
    assert [plans[t].registry for t in ("1", "2", "3", "4")] == [["dataframe_from_csv"], ["sort"], ["dataframe_to_csv"], ["dataframe_to_csv"]]
    assert [plans[t].status for t in ("1", "2", "3", "4")] == [P.COMPONENT] * 3 + [P.COMPONENT_TODO]          # 4: separator undocumented
    assert (data / "out.csv").read_text(encoding="utf-8").splitlines() == ["a,z", "b10,x", "B2,y"]     # by-character order, as rt.sort gives
    assert sorted(p.name for p in data.glob("part*.csv")) == ["partx.csv", "party.csv", "partz.csv"]
    assert (data / "partx.csv").read_text(encoding="utf-8").splitlines() == ["Field_1", "b10"]
