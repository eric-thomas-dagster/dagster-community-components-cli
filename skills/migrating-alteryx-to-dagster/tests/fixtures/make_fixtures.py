"""Writes the synthetic test workflows in this folder. Run it from anywhere: python make_fixtures.py

The workflows are written for these tests, not copied from anywhere. Their XML follows the shapes of the public
workflows listed in docs/corpus.md (element and attribute names as Designer saves them). The expected values in
tests/test_end_to_end.py were worked out by hand from Alteryx's documented behaviour (reference/semantics.md).
"""
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

HERE = Path(__file__).parent


def node(tid, plugin, config, x=0, annotation=""):
    ann = f'<Annotation DisplayMode="0"><Name /><DefaultAnnotationText>{escape(annotation)}</DefaultAnnotationText></Annotation>' if annotation else ""
    return (f'    <Node ToolID="{tid}">\n      <GuiSettings Plugin="{plugin}"><Position x="{x}" y="54" /></GuiSettings>\n'
            f'      <Properties>\n        <Configuration>{config}</Configuration>\n        {ann}\n      </Properties>\n'
            f'      <EngineSettings EngineDll="AlteryxBasePluginsEngine.dll" />\n    </Node>\n')


def text_input(fields, rows):
    f = "".join(f'<Field name="{n}" type="{t}"' + (f' size="{s}"' if s else "") + " />" for n, t, s in fields)
    d = "".join("<r>" + "".join(f"<c>{escape(v)}</c>" if v is not None else "<c />" for v in r) + "</r>" for r in rows)
    return f'<NumRows value="{len(rows)}" /><Fields>{f}</Fields><Data>{d}</Data>'


def conn(o, oa, d, da="Input"):
    return f'    <Connection>\n      <Origin ToolID="{o}" Connection="{oa}" />\n      <Destination ToolID="{d}" Connection="{da}" />\n    </Connection>\n'


def workflow(nodes, conns, constants=""):
    return ('<?xml version="1.0"?>\n<AlteryxDocument yxmdVer="2023.1">\n  <Nodes>\n' + "".join(nodes) + "  </Nodes>\n  <Connections>\n"
            + "".join(conns) + "  </Connections>\n  <Properties>\n    <MetaInfo><Name>synthetic</Name></MetaInfo>\n"
            + f"    <Constants>{constants}</Constants>\n  </Properties>\n</AlteryxDocument>\n")


B = "AlteryxBasePluginsGui."

ORDERS = text_input(
    [("id", "Int32", ""), ("region", "V_String", "20"), ("product", "V_String", "20"), ("qty", "Int32", ""), ("price", "Double", ""), ("order_date", "Date", "")],
    [["1", "North", "Widget", "10", "5.5", "2024-01-15"],
     ["2", "North", "Gadget", "3", "12", "2024-01-20"],
     ["3", "South", "Widget", "1", "5.5", "2024-02-01"],
     ["4", "South", "Gadget", "15", "12", "2024-02-11"],
     ["5", "East", "Widget", None, "5.5", "2024-03-05"],
     ["6", "West", "Gizmo", "4", "20", "2024-03-09"]])

REGIONS = text_input([("region", "V_String", "20"), ("manager", "V_String", "20")],
                     [["North", "Ann"], ["South", "Bob"], ["Central", "Cy"]])

FILTER = "<Mode>Simple</Mode><Simple><Operator>&gt;</Operator><Field>qty</Field><Operands><Operand>2</Operand></Operands></Simple>"

FORMULA = ("<FormulaFields>"
           '<FormulaField field="revenue" type="Double" size="8" expression=' + quoteattr("[qty] * [price]") + " />"
           '<FormulaField field="tier" type="V_String" size="10" expression=' + quoteattr('IF [revenue] >= 100 THEN "big" ELSEIF [revenue] >= 50 THEN "mid" ELSE "small" ENDIF') + " />"
           '<FormulaField field="month" type="V_String" size="7" expression=' + quoteattr('DateTimeFormat([order_date], "%Y-%m")') + " />"
           '<FormulaField field="is_north" type="Bool" expression=' + quoteattr('[region] = "NORTH" || [region] = "west" && [qty] > 100') + " />"
           "</FormulaFields>")

JOIN = ('<JoinInfo connection="Left"><Field field="region" /></JoinInfo><JoinInfo connection="Right"><Field field="region" /></JoinInfo>'
        '<SelectConfiguration><Configuration outputConnection="Join"><OrderChanged value="False" /><SelectFields>'
        '<SelectField field="Right_region" selected="False" input="Right_" /><SelectField field="*Unknown" selected="True" />'
        "</SelectFields></Configuration></SelectConfiguration>")

SUMMARIZE = ('<SummarizeFields><SummarizeField field="region" action="GroupBy" rename="region" />'
             '<SummarizeField field="revenue" action="Sum" rename="Sum_revenue" />'
             '<SummarizeField field="id" action="Count" rename="Count" /></SummarizeFields>')

SORT = '<SortInfo locale="0"><Field field="Sum_revenue" order="Descending" /></SortInfo>'

UNIQUE = '<UniqueFields><Field field="product" /></UniqueFields>'

RECORD_ID = "<FieldName>RecordID</FieldName><StartValue>1</StartValue><FieldType>Int32</FieldType><FieldSize>4</FieldSize><Position>0</Position>"

CROSSTAB = ('<GroupFields><Field field="region" /></GroupFields><HeaderField field="product" /><DataField field="revenue" />'
            '<Methods><Method method="Sum" /><Separator>,</Separator></Methods>')

TRANSPOSE = ('<KeyFields><Field field="id" /></KeyFields><DataFields><Field field="qty" selected="True" /><Field field="price" selected="True" />'
             '<Field field="*Unknown" selected="False" /></DataFields>')

MULTI_ROW = ("<UpdateField value=\"False\" /><UpdateField_Name>qty</UpdateField_Name><CreateField_Name>running</CreateField_Name>"
             "<CreateField_Type>Int32</CreateField_Type><CreateField_Size>4</CreateField_Size><OtherRows>0 or Empty</OtherRows><NumRows value=\"1\" />"
             "<Expression>IIF(IsNull([qty]), 0, [qty]) + [Row-1:running]</Expression><GroupByFields />")

SELECT = ('<OrderChanged value="False" /><SelectFields><SelectField field="price" selected="False" />'
          '<SelectField field="qty" selected="True" rename="quantity" /><SelectField field="*Unknown" selected="True" /></SelectFields>')

SAMPLE = "<Mode>First</Mode><N>2</N><GroupFields orderChanged=\"False\" />"

UNION = "<Mode>ByName</Mode><ByName_ErrorMode>Warning</ByName_ErrorMode><ByName_OutputMode>All</ByName_OutputMode><SetOutputOrder value=\"False\" />"

OUTPUT = ('<File FileFormat="0" MaxRecords="">out\\region_totals.csv</File><Passwords /><FormatSpecificOptions><LineEndStyle>CRLF</LineEndStyle>'
          "<Delimeter>,</Delimeter><ForceQuotes>False</ForceQuotes><HeaderRow>True</HeaderRow><CodePage>28591</CodePage></FormatSpecificOptions>"
          "<MultiFile value=\"False\" />")


def core():
    nodes = [
        node(1, B + "TextInput.TextInput", ORDERS, 0, "orders"),
        node(2, B + "TextInput.TextInput", REGIONS, 0, "regions"),
        node(3, B + "Filter.Filter", FILTER, 100),
        node(4, B + "Formula.Formula", FORMULA, 200),
        node(5, B + "Join.Join", JOIN, 300),
        node(6, B + "Summarize.Summarize", SUMMARIZE, 400),
        node(7, B + "Sort.Sort", SORT, 500),
        node(8, B + "Union.Union", UNION, 400),
        node(9, B + "Unique.Unique", UNIQUE, 100),
        node(10, B + "RecordID.RecordID", RECORD_ID, 200),
        node(11, B + "Sample.Sample", SAMPLE, 100),
        node(12, B + "CrossTab.CrossTab", CROSSTAB, 300),
        node(13, B + "Transpose.Transpose", TRANSPOSE, 100),
        node(14, B + "MultiRowFormula.MultiRowFormula", MULTI_ROW, 100),
        node(15, B + "AlteryxSelect.AlteryxSelect", SELECT, 300),
        node(16, B + "DbFileOutput.DbFileOutput", OUTPUT, 600),
        node(17, B + "BrowseV2.BrowseV2", "", 500),
    ]
    conns = [conn(1, "Output", 3), conn(3, "True", 4), conn(4, "Output", 5, "Left"), conn(2, "Output", 5, "Right"),
             conn(5, "Join", 6), conn(6, "Output", 7), conn(7, "Output", 16),
             conn(3, "False", 8, "Input"), conn(5, "Left", 8, "Input"), conn(8, "Output", 17),
             conn(1, "Output", 9), conn(9, "Unique", 10), conn(1, "Output", 11), conn(4, "Output", 12),
             conn(1, "Output", 13), conn(1, "Output", 14), conn(4, "Output", 15)]
    # Union's two inputs are told apart by connection name (#1, #2), as Designer saves them
    conns[7] = conns[7].replace('Connection="Input" />\n    </Connection>', 'Connection="Input" />\n    </Connection>').replace("<Connection>", '<Connection name="#1">', 1)
    conns[8] = conns[8].replace("<Connection>", '<Connection name="#2">', 1)
    return workflow(nodes, conns)


L = "LockInGui."


def indb():
    """Connect In-DB -> Filter In-DB (T and F) -> Formula In-DB -> Summarize In-DB -> Data Stream Out, plus Join In-DB."""
    nodes = [
        node(1, L + "LockInInput.LockInInput", "<Connection>Local Orders DB</Connection><Query>select id, region, qty, price from orders</Query>", 0),
        node(2, L + "LockInFilter.LockInFilter", "<Mode>Simple</Mode><Simple><Field>qty</Field><Operator>&gt;</Operator><Operands><Operand>2</Operand></Operands></Simple>", 100),
        node(3, L + "LockInFormula.LockInFormula", '<FormulaFields><FormulaField field="revenue" type="Double" size="8" expression="qty * price" /></FormulaFields>', 200),
        node(4, L + "LockInSummarize.LockInSummarize", '<SummarizeFields><SummarizeField field="region" action="GroupBy" rename="region" />'
             '<SummarizeField field="revenue" action="Sum" rename="Sum_revenue" /><SummarizeField field="id" action="Count" rename="Count" /></SummarizeFields>', 300),
        node(5, L + "LockInStreamOut.LockInStreamOut", "<Sort value=\"False\" />", 400),
        node(6, L + "LockInInput.LockInInput", "<Connection>Local Orders DB</Connection><Query>select region as r_region, manager from regions</Query>", 0),
        node(7, L + "LockInJoin.LockInJoin", '<JoinMode>LEFT</JoinMode><JoinFields><JoinInfo connection="Left"><Field field="region" /></JoinInfo>'
             '<JoinInfo connection="Right"><Field field="r_region" /></JoinInfo></JoinFields>', 400),
        node(8, L + "LockInStreamOut.LockInStreamOut", "<Sort value=\"False\" />", 500),
        node(9, L + "LockInStreamOut.LockInStreamOut", "<Sort value=\"False\" />", 200),
    ]
    conns = [conn(1, "Output", 2), conn(2, "True", 3), conn(3, "Output", 4), conn(4, "Output", 5),
             conn(4, "Output", 7, "Left"), conn(6, "Output", 7, "Right"), conn(7, "Output", 8), conn(2, "False", 9)]
    return workflow(nodes, conns)


if __name__ == "__main__":
    (HERE / "synthetic_indb.yxmd").write_text(indb(), encoding="utf-8")
    (HERE / "synthetic_core.yxmd").write_text(core(), encoding="utf-8")
    print("wrote", HERE / "synthetic_core.yxmd")
