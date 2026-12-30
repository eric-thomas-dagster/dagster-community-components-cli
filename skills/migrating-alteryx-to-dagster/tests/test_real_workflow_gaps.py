"""Tools and settings found in real public workflows: converted from the way Designer saves them, then run."""
import importlib
import json
import sys

import pytest

from alteryx_to_dagster import plan as P
from alteryx_to_dagster.convert import convert_paths

PT = '{"type":"point","coordinates":[%s,%s]}'
SPATIAL, BASIC = "AlteryxSpatialPluginsGui", "AlteryxBasePluginsGui"


def text_input(tid, fields, rows):
    f = "".join(f'<Field name="{n}" />' for n in fields)
    r = "".join("<r>" + "".join(f"<c>{c}</c>" if c is not None else "<c />" for c in row) + "</r>" for row in rows)
    return tid, f"{BASIC}.TextInput.TextInput", f'<NumRows value="{len(rows)}" /><Fields>{f}</Fields><Data>{r}</Data>', ""


def workflow(tmp_path, tools, links, name="gaps"):
    nodes = "".join(f'<Node ToolID="{i}"><GuiSettings Plugin="{p}"><Position x="0" y="0" /></GuiSettings><Properties><Configuration>{c}</Configuration>'
                    f'<Annotation DisplayMode="0" />{e if e.startswith("<MetaInfo") else ""}</Properties>{"" if e.startswith("<MetaInfo") else e}</Node>' for i, p, c, e in tools)
    conns = "".join(f'<Connection><Origin ToolID="{a}" Connection="{ao}" /><Destination ToolID="{b}" Connection="{bi}" /></Connection>' for a, ao, b, bi in links)
    f = tmp_path / f"{name}.yxmd"
    f.write_text(f'<?xml version="1.0"?><AlteryxDocument yxmdVer="2021.1"><Nodes>{nodes}</Nodes><Connections>{conns}</Connections><Properties /></AlteryxDocument>', encoding="utf-8")
    return f


def run(tmp_path, monkeypatch, wf, pkg):
    """Convert, then materialize the Python assets of one workflow in memory. Returns {asset name: frame} and the plans by tool id."""
    dg = pytest.importorskip("dagster")
    pytest.importorskip("dagster_community_components")
    out = tmp_path / "proj"
    res = convert_paths([str(wf)], out, pkg)
    monkeypatch.syspath_prepend(str(out / "src"))
    defs = importlib.import_module(f"{pkg}.definitions").defs
    defs = defs() if callable(defs) and not isinstance(defs, dg.Definitions) else defs
    repo = defs.get_repository_def()
    job = repo.get_implicit_global_asset_job_def()
    r = job.execute_in_process(raise_on_error=True)
    vals = {k.path[-1]: r.asset_value(k) for k in repo.asset_graph.materializable_asset_keys}
    for m in [m for m in sys.modules if m.split(".")[0] == pkg]:
        del sys.modules[m]
    return vals, res, out


def _coverage(out):
    return {t["tool_id"]: t for t in json.loads((out / "coverage.json").read_text(encoding="utf-8"))["per_workflow"][0]["tools"]}


def test_spatial_tools_from_real_settings(tmp_path, monkeypatch):
    pytest.importorskip("shapely")
    pytest.importorskip("pyproj")
    draw = (f'<Mode>Draw</Mode><Fields><Field name="Label" /><Field name="SpatialObj" /></Fields>'
            f'<Data><r><c>A</c><c>{PT % (0, 0)}</c></r><r><c>B</c><c>{PT % (0, 1)}</c></r><r><c>C</c><c>{PT % (1, 1)}</c></r></Data>')
    wf = workflow(tmp_path, [
        ("1", f"{SPATIAL}.MapInput.MapInput", draw, ""),
        ("2", f"{SPATIAL}.PolyBuild.PolyBuild", '<SpatialObj field="SpatialObj" /><GroupField field="" /><BuildType>SequencePolyline</BuildType><SequenceField field="Label" />', ""),
        ("3", f"{SPATIAL}.SpatialInfo.SpatialInfo", '<SpatialObj field="SpatialObj_Built" /><SelectedItems><Item name="LengthMi" /></SelectedItems>', ""),
        ("4", f"{SPATIAL}.Buffer.Buffer", '<SpatialObjectField>SpatialObj</SpatialObjectField><IncludeSourceInOutput value="True" /><GeneralizeToOnePercent value="True" />'
              '<BufferSizeSource>SpecificValue</BufferSizeSource><BufferSizeSpecificValue>10</BufferSizeSpecificValue><Units>Kilometers</Units>', ""),
        ("5", f"{SPATIAL}.Distance.Distance", '<OutputDistance value="True" /><OutputDriveTimeAndDistance value="False" /><SpatialObjSource>SpatialObj</SpatialObjSource>'
              '<SpatialObjDest>SpatialObj_Buffer</SpatialObjDest><OutputDirectionDegrees value="False" /><OutputUnits>Miles</OutputUnits>', ""),
        ("6", f"{SPATIAL}.PolySplit.PolySplit", '<SpatialObj field="SpatialObj_Built" /><SplitTo type="Region" />', ""),
    ], [("1", "Output", "2", "Input"), ("2", "Output", "3", "Input"), ("1", "Output", "4", "Input"), ("4", "Output", "5", "Input"), ("2", "Output", "6", "Input")])
    vals, _, out = run(tmp_path, monkeypatch, wf, "gaps_spatial")
    cov = _coverage(out)
    assert {t["status"] for t in cov.values()} == {P.PYTHON}, {i: (t["status"], t.get("todos"), t.get("notes")) for i, t in cov.items()}
    frames = {tuple(v.columns): v for v in vals.values()}
    length = next(v for c, v in frames.items() if "LengthMi" in c)["LengthMi"].iloc[0]
    assert length == pytest.approx((110.574 + 111.303) / 1.609344, rel=1e-3)                # 1 degree north, then 1 degree east at 1 N
    near = next(v for c, v in frames.items() if "DistanceMiles" in c)
    assert near["DistanceMiles"].tolist() == [0.0, 0.0, 0.0]                                  # inside its own buffer
    assert any("Split_SpatialObj_Built" in c for c in frames)


def test_distance_direction_and_drive_time(tmp_path, monkeypatch):
    pytest.importorskip("shapely")
    pytest.importorskip("pyproj")
    base = '<OutputDistance value="True" /><SpatialObjSource>a</SpatialObjSource><SpatialObjDest>b</SpatialObjDest><OutputUnits>Miles</OutputUnits>'
    wf = workflow(tmp_path, [
        text_input("1", ["a", "b"], [[PT % (0, 0), PT % (1, 0)]]),
        ("2", f"{SPATIAL}.Distance.Distance", base + '<OutputDirectionDegrees value="True" /><OutputDriveTimeAndDistance value="False" />', ""),
    ], [("1", "Output", "2", "Input")])
    vals, _, _ = run(tmp_path, monkeypatch, wf, "gaps_distance")
    row = next(v for v in vals.values() if "DistanceMiles" in v.columns).iloc[0]
    assert row["DistanceMiles"] == pytest.approx(69.17, abs=0.02) and row["DirectionDegrees"] == pytest.approx(90)
    wf = workflow(tmp_path, [text_input("1", ["a", "b"], [[PT % (0, 0), PT % (1, 0)]]),
                             ("2", f"{SPATIAL}.Distance.Distance", base + '<OutputDriveTimeAndDistance value="True" />', "")], [("1", "Output", "2", "Input")], "drive")
    convert_paths([str(wf)], tmp_path / "drive_proj", "gaps_drive")
    t = _coverage(tmp_path / "drive_proj")["2"]
    assert t["status"] == P.STUB and "routing service" in json.dumps(t)


def test_cleanse_macro_options_and_not_contains(tmp_path, monkeypatch):
    values = {"List Box (11)": '"qty"', "Check Box (84)": "True", "Check Box (117)": "False", "Check Box (15)": "True", "Check Box (109)": "False",
              "Check Box (122)": "False", "Check Box (53)": "True", "Check Box (58)": "False", "Check Box (70)": "True", "Check Box (77)": "False", "Drop Down (81)": "upper"}
    cfg = "".join(f'<Value name="{k}">{v}</Value>' for k, v in values.items())
    flt = ('<Mode>Simple</Mode><Simple><Operator>NotContains</Operator><Field>name</Field><Operands><Operand>skip</Operand></Operands></Simple>')
    wf = workflow(tmp_path, [
        text_input("1", ["name", "qty"], [["a", " 12 kg."], ["skip me", "3 kg"], ["b", None]]),
        ("2", "", cfg, '<EngineSettings Macro="Cleanse.yxmc" />'),
        ("3", f"{BASIC}.Filter.Filter", flt, ""),
        ("4", f"{BASIC}.BrowseV2.BrowseV2", "", ""),
    ], [("1", "Output", "2", "Input2"), ("2", "Output26", "3", "Input"), ("3", "True", "4", "Input")])
    vals, _, out = run(tmp_path, monkeypatch, wf, "gaps_cleanse")
    cov = _coverage(out)
    assert cov["2"]["status"] == P.PYTHON and not cov["2"].get("todos")
    last = min(vals.values(), key=len)
    assert last["name"].tolist() == ["a", "b"] and last["qty"].tolist() == ["12", ""]


def test_manual_union_and_formula_on_an_existing_field(tmp_path, monkeypatch):
    def meta(conn, fields):
        return f'<MetaInfo name="{conn}"><RecordInfo>' + "".join(f'<Field name="{n}" type="V_String" column="{c}" />' for n, c in fields) + "</RecordInfo></MetaInfo>"
    union = ("<MultiMetaInfo>" + meta("#1", [("id", 1), ("city", 2)]) + meta("#2", [("town", 2), ("key", 1)]) + "</MultiMetaInfo>"
             "<ByName_OutputMode>All</ByName_OutputMode><Mode>ManualDelayed</Mode><SetOutputOrder value=\"False\" />")
    wf = workflow(tmp_path, [text_input("1", ["id", "city"], [["a", "Rome"]]), text_input("2", ["town", "key"], [["Oslo", "b"]]),
                             ("3", f"{BASIC}.Union.Union", union, "")], [("1", "Output", "3", "Input"), ("2", "Output", "3", "Input")])
    f = wf.read_text(encoding="utf-8")
    f = f.replace('<Connection><Origin ToolID="1"', '<Connection name="#1"><Origin ToolID="1"').replace('<Connection><Origin ToolID="2"', '<Connection name="#2"><Origin ToolID="2"')
    wf.write_text(f, encoding="utf-8")
    vals, _, _ = run(tmp_path, monkeypatch, wf, "gaps_union")
    out = next(v for v in vals.values() if len(v) == 2)
    assert list(out.columns) == ["id", "city"] and out.values.tolist() == [["a", "Rome"], ["b", "Oslo"]]


def test_repeated_formula_blank_cells_and_unticked_transpose_fields(tmp_path, monkeypatch):
    """A field computed twice keeps both steps, an empty Text Input cell is Null, and a field unticked in Transpose stays out
    although *Unknown is ticked."""
    formula = ("<FormulaFields><FormulaField expression=\"[a] + 'x'\" field=\"b\" type=\"V_String\" size=\"10\" />"
               "<FormulaField expression=\"[b] + 'y'\" field=\"b\" type=\"V_String\" size=\"10\" /></FormulaFields>")
    transpose = ('<KeyFields><Field field="a" /></KeyFields><DataFields><Field field="a" selected="False" /><Field field="b" selected="True" />'
                 '<Field field="c" selected="False" /><Field field="*Unknown" selected="True" /></DataFields>')
    wf = workflow(tmp_path, [text_input("1", ["a", "c"], [["p", ""], ["q", "z"]]), ("2", f"{BASIC}.Formula.Formula", formula, ""),
                             ("3", f"{BASIC}.Transpose.Transpose", transpose, "")], [("1", "Output", "2", "Input"), ("2", "Output", "3", "Input")])
    vals, _, _ = run(tmp_path, monkeypatch, wf, "gaps_formula")
    first = next(v for v in vals.values() if list(v.columns) == ["a", "c"])
    assert first["c"].isna().tolist() == [True, False]
    out = next(v for v in vals.values() if "Name" in v.columns)
    assert out[["a", "Name", "Value"]].values.tolist() == [["p", "b", "pxy"], ["q", "b", "qxy"]]


def test_registry_components_get_field_names_as_the_tool_before_spells_them(tmp_path, monkeypatch):
    select = ('<OrderChanged value="False" /><SelectFields><SelectField field="ITEM" selected="True" />'
              '<SelectField field="*Unknown" selected="False" /></SelectFields>')
    meta = '<MetaInfo connection="Output"><RecordInfo><Field name="Item" type="V_String" size="5" /><Field name="n" type="V_String" size="5" /></RecordInfo></MetaInfo>'
    ti = text_input("1", ["Item", "n"], [["b", "1"], ["a", "2"]])
    wf = workflow(tmp_path, [(*ti[:3], meta), ("2", f"{BASIC}.AlteryxSelect.AlteryxSelect", select, "")], [("1", "Output", "2", "Input")])
    vals, _, _ = run(tmp_path, monkeypatch, wf, "gaps_spelling")
    out = next(v for v in vals.values() if len(v.columns) == 1)
    assert out.columns.tolist() == ["ITEM"] and out["ITEM"].tolist() == ["b", "a"]


def test_select_ignores_case_when_no_field_list_is_saved(tmp_path, monkeypatch):
    select = ('<OrderChanged value="False" /><SelectFields><SelectField field="ITEM" selected="True" />'
              '<SelectField field="*Unknown" selected="False" /></SelectFields>')
    wf = workflow(tmp_path, [text_input("1", ["Item", "n"], [["b", "1"], ["a", "2"]]), ("2", f"{BASIC}.AlteryxSelect.AlteryxSelect", select, "")],
                  [("1", "Output", "2", "Input")])
    vals, _, _ = run(tmp_path, monkeypatch, wf, "gaps_nospelling")
    assert next(v for v in vals.values() if len(v.columns) == 1).iloc[:, 0].tolist() == ["b", "a"]
