"""Reporting tools (Table, Text, Layout, Render, Report Header, Image, charts, Email) and profiling tools (Basic Data
Profile, Field Info): the runtime functions, the converters, and a Table -> Text -> Layout -> Render chain materialized
to an HTML file. Expected values follow the tool configuration shapes read from public workflows (docs/corpus.md)."""
import ast
import importlib
import os
import sys
import types
from pathlib import Path

import pandas as pd
import pytest

from alteryx_to_dagster import plan as P
from alteryx_to_dagster import tools as _tools  # noqa: F401  (tools imports tools_report; importing tools_report first is circular)
from alteryx_to_dagster.convert import convert_paths
from alteryx_to_dagster.tools_report import _strip_data, _xml_json, rtf_to_html

SRC = Path(__file__).resolve().parents[1] / "src" / "alteryx_to_dagster"


@pytest.fixture(scope="module")
def rt():
    """runtime.py + runtime_report.py, concatenated as in the generated alteryx_rt.py."""
    mod = types.ModuleType("alteryx_rt_report_test")
    code = (SRC / "runtime.py").read_text(encoding="utf-8") + "\n\n" + (SRC / "runtime_report.py").read_text(encoding="utf-8")
    sys.modules[mod.__name__] = mod
    exec(compile(code, "alteryx_rt.py", "exec"), mod.__dict__)
    return mod


@pytest.fixture
def sales():
    return pd.DataFrame({"region": ["North", "North", "South"], "product": ["A", "B", "A"], "qty": [10, 3, 7],
                         "price": [5.5, 12.0, None]})


# ---------------------------------------------------------------- runtime

def test_table_ungrouped_drops_input_fields(rt, sales):
    fields = [{"name": "region", "align": "Left"}, {"name": "*Unknown", "align": "Right", "exclude": ["price"]}]
    out = rt.report_table(sales, fields)
    assert list(out.columns) == ["Table"] and len(out) == 1
    html = out["Table"][0]
    assert html.count("<tr>") == 4  # header + 3 rows
    assert "<th" in html and ">qty</th>" in html and ">price</th>" not in html
    assert html.index(">region</th>") < html.index(">product</th>")  # *Unknown expands where it is listed


def test_table_grouped_and_places(rt, sales):
    out = rt.report_table(sales, [{"name": "product"}, {"name": "price", "places": 1}], group_by=["region"])
    assert out["region"].tolist() == ["North", "South"]
    assert ">5.5</td>" in out["Table"][0] and ">12.0</td>" in out["Table"][0]
    assert out["Table"][1].count("<tr>") == 2 and "<td" in out["Table"][1]  # Null price is an empty cell


def test_table_alternating_rows_and_header_toggle(rt, sales):
    st = {"Data": {"BackColor": "#ffffff", "AltColor": "#f0f0f0", "RowGroup": "1"}}
    html = rt.report_table(sales, [{"name": "qty"}], show_header=False, styles=st)["Table"][0]
    assert "<th" not in html and html.count("#f0f0f0") == 1


def test_text_fields_formats_and_links(rt, sales):
    out = rt.report_text(sales, "Qty [qty:2] in [region:A] &lt;Link open|[product]&gt; [missing]", out_field="Msg")
    assert out["Msg"][0] == '<div>Qty 10.00 in North <a href="A">open</a> [missing]</div>'
    assert list(out.columns) == list(sales.columns) + ["Msg"]


def test_text_escapes_values_unless_raw(rt):
    df = pd.DataFrame({"v": ["<b>x</b>"]})
    assert rt.report_text(df, "[v]")["Text"][0] == "<div>&lt;b&gt;x&lt;/b&gt;</div>"
    assert rt.report_text(df, "[v]", escape=False)["Text"][0] == "<div><b>x</b></div>"


def test_text_header_mode_and_no_input(rt):
    df = pd.DataFrame({"Table": ["<table></table>"]})
    above = rt.report_text(df, "Title", header_field="Table", position="Above")
    below = rt.report_text(df, "Foot", header_field="Table", position="Below")
    assert list(above.columns) == ["Table"] and above["Table"][0] == "<div>Title</div><table></table>"
    assert below["Table"][0] == "<table></table><div>Foot</div>"
    alone = rt.report_text(None, "Hello")
    assert alone["Text"].tolist() == ["<div>Hello</div>"]


def test_layout_modes(rt):
    df = pd.DataFrame({"a": ["<p>1</p>", "<p>2</p>"], "b": ["x<y", "z"], "k": ["g1", "g1"]})
    fields = [{"name": "a", "align": "Center"}, {"name": "b", "align": "Top", "width": "70%"}]
    per = rt.report_layout(df, fields, orientation="H")
    assert list(per.columns) == ["Layout"] and len(per) == 2
    assert "<td" in per["Layout"][0] and "width:70%" in per["Layout"][0] and "x&lt;y" in per["Layout"][0]
    kept = rt.report_layout(df, fields, preserve_fields=True)
    assert list(kept.columns) == ["a", "b", "k", "Layout"]
    allr = rt.report_layout(df, fields, mode="PerRun")
    assert len(allr) == 1 and allr["Layout"][0].index("<p>1</p>") < allr["Layout"][0].index("<p>2</p>")
    grp = rt.report_layout(df, fields, mode="PerGroup", group_by=["k"])
    assert grp["k"].tolist() == ["g1"]
    brk = rt.report_layout(df, fields, separator="Breaking")
    assert "page-break-after:always" in brk["Layout"][0]
    with pytest.raises(KeyError):
        rt.report_layout(df, [{"name": "nope"}])


def test_render_writes_html(rt, tmp_path, monkeypatch):
    monkeypatch.setenv("ALTERYX_DATA_DIR", str(tmp_path))
    df = pd.DataFrame({"Layout": ["<p>one</p>", "<p>two</p>"]})
    res = rt.report_render(df, "Layout", "${ALTERYX_DATA_DIR}/out/r.html", separator="Breaking",
                           page={"width": "612", "height": "792", "left": "36"}, style={"FontName": "Cambria"})
    text = (tmp_path / "out" / "r.html").read_text(encoding="utf-8")
    assert res["path"][0].endswith("r.html") and res["snippets"][0] == 2
    assert "<p>one</p>" in text and "page-break-after:always" in text and "size:612pt 792pt" in text and "Cambria" in text
    monkeypatch.delenv("ALTERYX_DATA_DIR")
    with pytest.raises(RuntimeError):
        rt.report_render(df, "Layout", "${ALTERYX_DATA_DIR}/x.html")


def test_header_and_net_date_format(rt):
    import datetime as dt
    assert rt.net_datetime_format("yyyy-MM-dd hh:mm:ss tt", dt.datetime(2024, 3, 5, 14, 7, 9)) == "2024-03-05 02:07:09 PM"
    out = rt.report_header(pd.DataFrame({"x": [1]}), "My <Report>", include_date=True)
    assert list(out.columns) == ["x", "Header"] and "My &lt;Report&gt;" in out["Header"][0]


def test_image_snippet(rt, tmp_path, monkeypatch):
    png = "iVBORw0KGgo="
    assert rt.report_image(None, data=png)["Image"][0] == '<img src="data:image/png;base64,iVBORw0KGgo=" />'
    (tmp_path / "logo.jpg").write_bytes(b"\xff\xd8")
    monkeypatch.setenv("ALTERYX_DATA_DIR", str(tmp_path))
    assert "image/jpeg" in rt.image_html(path="${ALTERYX_DATA_DIR}/logo.jpg")


def test_plotly_traces_groupby_and_batch(rt, monkeypatch):
    df = pd.DataFrame({"x": [1, 2, 3, 4], "y": [5, 6, 7, 8], "g": ["a", "b", "a", "b"], "batch": ["p", "p", "q", "q"]})
    tr = rt._plotly_traces(df, [{"type": "bar", "xsrc": "x", "ysrc": "y",
                                 "transforms": [{"type": "groupby", "groupssrc": "g", "enabled": True}]}])
    assert [(t["name"], t["x"], t["y"]) for t in tr] == [("a", [1, 3], [5, 7]), ("b", [2, 4], [6, 8])]
    seen = []
    monkeypatch.setattr(rt, "chart_html", lambda traces, layout: seen.append(layout["title"]["text"]) or "<div>c</div>")
    out = rt.plotly_chart(df, [{"type": "scatter", "xsrc": "x", "ysrc": "y"}], {"title": {"text": ""}},
                          batch_by=["batch"], title_template="Batch @[batch](batch) chart")
    assert out["batch"].tolist() == ["p", "q"] and seen == ["Batch p chart", "Batch q chart"]


def test_chart_engines(rt, monkeypatch):
    traces = [{"type": "scatter", "x": [1, 2], "y": [3, 4], "mode": "lines", "name": "s"}]
    if importlib.util.find_spec("plotly"):
        monkeypatch.setenv("ALTERYX_CHART_ENGINE", "plotly")
        assert "plotly" in rt.chart_html(traces, {"title": {"text": "t"}}).lower()
    if importlib.util.find_spec("matplotlib"):
        monkeypatch.setenv("ALTERYX_CHART_ENGINE", "matplotlib")
        assert rt.chart_html(traces, {"title": {"text": "t"}}).startswith('<img src="data:image/png;base64,')
    monkeypatch.setenv("ALTERYX_CHART_ENGINE", "nosuchlib")
    with pytest.raises(RuntimeError, match="plotly"):
        rt.chart_html(traces, {})


def test_report_chart_series(rt, monkeypatch):
    got = []
    monkeypatch.setattr(rt, "chart_html", lambda traces, layout: got.append((traces, layout)) or "<div/>")
    df = pd.DataFrame({"d": ["2024-01", "2024-02"], "ok": [1, 2], "err": [0, 1]})
    out = rt.report_chart(df, "StackedArea", "d", ["ok", "err"], title="Runs", colors=["#018fcd", None])
    traces, layout = got[0]
    assert list(out.columns) == ["Chart"] and [t["name"] for t in traces] == ["ok", "err"]
    assert all(t["stackgroup"] == "s" for t in traces) and traces[0]["line"] == {"color": "#018fcd"}
    assert layout["title"]["text"] == "Runs" and layout["width"] == 432


def test_send_email_is_gated(rt, monkeypatch):
    monkeypatch.delenv("ALTERYX_EMAIL_ENABLED", raising=False)
    df = pd.DataFrame({"to": ["a@example.test"], "body": ["<p>hi</p>"]})
    with pytest.raises(rt.AlteryxCaveat, match="would send 1 message"):
        rt.send_email(df, to_field="to", sender="ALTERYX_EMAIL_FROM", subject="s", body_field="body")


def test_field_info(rt, sales):
    fi = rt.field_info(sales, types={"region": ("V_String", "20", None)})
    assert list(fi.columns) == ["Name", "Type", "Size", "Scale", "Source", "Description"]
    assert fi["Name"].tolist() == ["region", "product", "qty", "price"]
    assert fi["Type"].tolist() == ["V_String", "V_WString", "Int64", "Double"] and fi["Size"][0] == "20"


def test_basic_data_profile(rt):
    df = pd.DataFrame({"n": [1.0, 2.0, 3.0, None], "s": [" a", "bb ", "", "bb "]})
    prof = rt.basic_data_profile(df)
    assert list(prof.columns) == ["FieldName", "Name", "Value"]
    v = {(r.FieldName, r.Name): r.Value for r in prof.itertuples()}
    assert v[("n", "Nulls")] == "1" and v[("n", "Non-Nulls")] == "3" and v[("n", "Sum")] == "6"
    assert v[("n", "Minimum")] == "1" and v[("n", "Maximum")] == "3" and v[("n", "50th Percentile")] == "2"
    assert v[("s", "Unique Values")] == "3" and v[("s", "Uniques")] == "2" and v[("s", "Blanks")] == "1"
    assert v[("s", "Longest Length")] == "3" and v[("s", "Values with Leading Whitespace")] == "1"
    assert v[("s", "Values with Trailing Whitespace")] == "2"
    assert all(isinstance(x, str) or x is None for x in prof["Value"])


# ---------------------------------------------------------------- converter helpers

def test_rtf_to_html():
    rtf = ("{\\rtf1\\ansi\\ansicpg1252\\deff0\\deflang1033{\\fonttbl{\\f0\\fnil\\fcharset238{\\*\\fname Arial;}Arial CE;}"
           "{\\f1\\fnil\\fcharset0 Arial;}}{\\colortbl ;\\red1\\green143\\blue205;}\n\\viewkind4\\uc1\\pard\\qc\\lang1045\\b\\f0\\fs24 "
           "Coverage \\'e9 [Name:A]\\lang1033\\b0\\f1\\par\n\\cf1\\fs36 Big\\par\n}")
    html = rtf_to_html(rtf)
    assert html.startswith('<p style="margin:0;text-align:center">')
    assert "font-weight:bold" in html and "Coverage é [Name:A]" in html and "font-family:Arial CE" in html
    assert "color:#018fcd" in html and "font-size:18pt" in html
    assert html.count("<p ") == 2  # the editor's trailing \par adds no empty paragraph


def test_plotly_xml_to_json():
    import xml.etree.ElementTree as ET
    xml = ('<ChartingFields xmlns:ns0="http://james.newtonking.com/projects/json"><Traces ns0:Array="true"><type>bar</type>'
           "<xsrc>Year</xsrc><x>2012</x><ysrc>Max</ysrc><transforms ns0:Array=\"true\"><type>groupby</type><groupssrc>W</groupssrc>"
           "<groups>a</groups><groups>b</groups><enabled>true</enabled></transforms></Traces><Layout><width>700</width>"
           "<xaxis><range>-0.5</range><range>2.5</range></xaxis></Layout>"
           '<Batch><ColumnsToBatchBy ns0:Array="true">bedrooms</ColumnsToBatchBy></Batch></ChartingFields>')
    d = _xml_json(ET.fromstring(xml))
    assert d["Layout"] == {"width": 700, "xaxis": {"range": [-0.5, 2.5]}}
    assert d["Batch"]["ColumnsToBatchBy"] == ["bedrooms"]
    tr = _strip_data(d["Traces"])
    assert tr == [{"type": "bar", "xsrc": "Year", "ysrc": "Max", "transforms": [{"type": "groupby", "groupssrc": "W", "enabled": True}]}]


# ---------------------------------------------------------------- conversion

def _node(tid, plugin, config, meta=""):
    return (f'<Node ToolID="{tid}"><GuiSettings Plugin="{plugin}"><Position x="0" y="0" /></GuiSettings>'
            f"<Properties><Configuration>{config}</Configuration>{meta}</Properties></Node>")


def _conn(o, d, oa="Output", da="Input"):
    return f'<Connection><Origin ToolID="{o}" Connection="{oa}" /><Destination ToolID="{d}" Connection="{da}" /></Connection>'


TEXT_INPUT = ('<Fields><Field name="region" type="V_String" size="20" /><Field name="product" type="V_String" size="20" />'
              '<Field name="qty" type="Int32" /></Fields><Data><r><c>North</c><c>A</c><c>10</c></r><r><c>North</c><c>B</c><c>3</c></r>'
              "<r><c>South</c><c>A</c><c>7</c></r></Data>")
TEXT_INPUT_META = ('<MetaInfo connection="Output"><RecordInfo><Field name="region" size="20" type="V_String" />'
                   '<Field name="product" size="20" type="V_String" /><Field name="qty" type="Int32" /></RecordInfo></MetaInfo>')
TABLE = ('<TableMode>Basic</TableMode><GroupingFields orderChanged="False" /><Width>100%</Width><ShowHeader value="True" />'
         '<TableFields><Field name="region" selected="True" Alignment="Left" /><Field name="product" selected="False" />'
         '<Field name="*Unknown" selected="True" Alignment="Right" /></TableFields>'
         '<TableStyles><Style Name="Data" Font="Arial" Size="8" TextColor="#000000" BackColor="#ffffff" AltColor="#f0f0f0" RowGroup="1" />'
         '<Style Name="Header" Font="B-Arial" Size="10" TextColor="#000000" BackColor="#dbdbdb" /></TableStyles><StyleRules />')
TEXT_HEADER = ('<HeaderMode value="True" /><HeaderField>Table</HeaderField><Position>Above</Position><RawMode value="False" />'
               '<Message /><RichTextMode value="True" /><RichTextString>{\\rtf1\\ansi{\\fonttbl{\\f0\\fnil Arial;}}\\pard\\qc\\b\\fs24 '
               "Sales by region\\b0\\par\n}</RichTextString>")
TEXT_ALONE = ('<Output>Footer</Output><HeaderMode value="False" /><RawMode value="True" /><Message>&lt;i&gt;end&lt;/i&gt;</Message>'
              '<RichTextMode value="False" />')
LAYOUT = ('<GroupingMode>PerRecord</GroupingMode><PreserveSourceFields value="False" /><Orientation>V</Orientation>'
          '<Separator>Continuous</Separator><Padding>2</Padding><LayoutFields><Field name="Table" selected="True" Alignment="Center" />'
          '<Field name="Footer" selected="True" Alignment="Left" /></LayoutFields><MergeIntoTable value="False" />')
APPEND = '<SelectConfiguration><Configuration outputConnection="Output"><SelectFields><SelectField field="*Unknown" selected="True" /></SelectFields></Configuration></SelectConfiguration>'
RENDER = ('<OutputFile>.\\out\\report.html</OutputFile><BatchMode value="False" /><DataField>Layout</DataField>'
          '<Separator>Continuous</Separator><PortraitMode value="True" /><PaperType Width="612" Height="792" Left="36" Right="36" Top="36" Bottom="36" />'
          '<DefaultStyles><Style Name="TextStyle" FontName="Arial" FontSize="14" Justify="Left" ForeColor="#000000" /></DefaultStyles>')


def _workflow(nodes, conns):
    return f'<?xml version="1.0"?><AlteryxDocument yxmdVer="2023.1"><Nodes>{"".join(nodes)}</Nodes><Connections>{"".join(conns)}</Connections></AlteryxDocument>'


REPORT_WF = _workflow(
    [_node(1, "AlteryxBasePluginsGui.TextInput.TextInput", TEXT_INPUT, TEXT_INPUT_META),
     _node(2, "PortfolioPluginsGui.ComposerTable.PortfolioComposerTable", TABLE),
     _node(3, "PortfolioPluginsGui.ComposerText.PortfolioComposerText", TEXT_HEADER),
     _node(4, "PortfolioPluginsGui.ComposerText.PortfolioComposerText", TEXT_ALONE),
     _node(5, "AlteryxBasePluginsGui.AppendFields.AppendFields", APPEND),
     _node(6, "PortfolioPluginsGui.ComposerLayout.PortfolioComposerLayout", LAYOUT),
     _node(7, "PortfolioPluginsGui.ComposerRender.PortfolioComposerRender", RENDER),
     _node(8, "AlteryxBasePluginsGui.FieldInfo.FieldInfo", ""),
     _node(9, "AlteryxBasePluginsGui.BasicDataProfile.BasicDataProfile", "<Limit_UniqueCount>10000</Limit_UniqueCount>")],
    [_conn(1, 2), _conn(2, 3), _conn(3, 5, da="Targets"), _conn(4, 5, da="Source"), _conn(5, 6), _conn(6, 7),
     _conn(1, 8), _conn(1, 9)])

PLOTLY = ('<ChartingFields><Traces><type>bar</type><xsrc>product</xsrc><ysrc>qty</ysrc></Traces><Layout><width>400</width></Layout></ChartingFields>')
EMAIL = ('<SMTPServerName>smtp.corp.example</SMTPServerName><ToIsField value="False" /><To>someone@example.test</To>'
         '<FromIsField value="False" /><From /><SubjectIsField value="False" /><Subject>Report</Subject><BodyIsField value="True" />'
         '<Body>Chart</Body><Password>secret</Password><Port>25</Port><Encryption>None</Encryption><SMTPAuth value="False" />')
RENDER_PDF = RENDER.replace("report.html", "report.pdf").replace("<DataField>Layout", "<DataField>Chart")
OTHER_WF = _workflow(
    [_node(1, "AlteryxBasePluginsGui.TextInput.TextInput", TEXT_INPUT),
     _node(2, "PlotlyCharting", PLOTLY),
     _node(3, "PortfolioPluginsGui.Email.Email", EMAIL),
     _node(4, "PortfolioPluginsGui.ComposerRender.PortfolioComposerRender", RENDER_PDF),
     _node(5, "AlteryxSpatialPluginsGui.ReportMap.ReportMap", "<ReferenceMap>None</ReferenceMap>")],
    [_conn(1, 2), _conn(2, 3), _conn(2, 4), _conn(1, 5)])


@pytest.fixture(scope="module")
def converted(tmp_path_factory):
    d = tmp_path_factory.mktemp("rpt")
    (d / "report_chain.yxmd").write_text(REPORT_WF, encoding="utf-8")
    (d / "report_other.yxmd").write_text(OTHER_WF, encoding="utf-8")
    out = d / "proj"
    results = convert_paths([d / "report_chain.yxmd", d / "report_other.yxmd"], out, "rpt_proj", [])
    return results, out


def test_statuses(converted):
    results, out = converted
    chain, other = (r.ctx.plans for r in results)
    assert {k: chain[k].status for k in "2346789"} == {k: P.PYTHON for k in "2346789"} | {"9": P.PYTHON_TODO}
    assert all(chain[k].python_reason for k in "234678")
    assert other["2"].status == P.PYTHON and other["3"].status == P.PYTHON_TODO
    assert other["4"].status == P.PYTHON_TODO and any("PDF" in t for t in other["4"].todos)
    assert other["5"].status == P.STUB
    for py in out.rglob("*.py"):
        ast.parse(py.read_text(encoding="utf-8"), str(py))


def test_email_never_copies_addresses_or_server(converted):
    _, out = converted
    text = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in out.rglob("*") if p.is_file())
    assert "someone@example.test" not in text and "smtp.corp.example" not in text and "secret" not in text
    assert "ALTERYX_EMAIL_ENABLED" in text


def test_report_chain_materializes(tmp_path, monkeypatch):
    dg = pytest.importorskip("dagster")
    pytest.importorskip("dagster_community_components")
    src = tmp_path / "report_chain.yxmd"
    src.write_text(REPORT_WF, encoding="utf-8")
    out = tmp_path / "proj"
    convert_paths([src], out, "rpt_mat", [])
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("ALTERYX_DATA_DIR", str(data))
    sys.path.insert(0, str(out / "src"))
    try:
        for m in [m for m in sys.modules if m == "rpt_mat" or m.startswith("rpt_mat.")]:
            del sys.modules[m]
        defs_mod = importlib.import_module("rpt_mat.definitions")
        defs = defs_mod.defs() if callable(defs_mod.defs) else defs_mod.defs
        if not isinstance(defs, dg.Definitions):
            defs = dg.Definitions.merge(defs)
        res = defs.resolve_implicit_global_asset_job_def().execute_in_process(instance=dg.DagsterInstance.ephemeral())
        assert res.success
    finally:
        sys.path.remove(str(out / "src"))
    html = (data / "out" / "report.html").read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>")
    assert "Sales by region" in html and "<i>end</i>" in html
    assert html.index("Sales by region") < html.index(">region</th>") < html.index("<i>end</i>")
    assert ">qty</th>" in html and ">product</th>" not in html and html.count("<tr>") == 4
    fi = res.asset_value(dg.AssetKey("report_chain__tn8_fieldinfo"))
    assert fi["Name"].tolist() == ["region", "product", "qty"] and fi["Type"].tolist() == ["V_String", "V_String", "Int32"]
    prof = res.asset_value(dg.AssetKey("report_chain__tn9_basicdataprofile"))
    assert prof.query("FieldName == 'qty' and Name == 'Sum'")["Value"].tolist() == ["20"]
