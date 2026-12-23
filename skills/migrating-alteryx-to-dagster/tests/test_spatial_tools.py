"""Spatial, Directory, Blob Input and SdPrint tools: runtime helpers (runtime_spatial.py) and a converted, materialized
synthetic workflow. Expected values are worked out by hand (geodesy: a 1-mile circle has area ~pi sq mi; 1 degree of
latitude is ~69 miles), not observed in Designer. Skips when shapely/pyproj are not installed."""
import importlib
import json
import math
import os
import sys
import types
from pathlib import Path

import pandas as pd
import pytest

pytest.importorskip("shapely")
pytest.importorskip("pyproj")

from alteryx_to_dagster import plan as P  # noqa: E402
from alteryx_to_dagster.convert import convert_paths  # noqa: E402

SRC = Path(__file__).resolve().parents[1] / "src" / "alteryx_to_dagster"


@pytest.fixture(scope="module")
def rt():
    """runtime.py + runtime_spatial.py concatenated, as the generated alteryx_rt.py is."""
    m = types.ModuleType("alteryx_rt_spatial_test")
    code = (SRC / "runtime.py").read_text(encoding="utf-8") + "\n\n" + (SRC / "runtime_spatial.py").read_text(encoding="utf-8")
    sys.modules[m.__name__] = m
    exec(compile(code, "alteryx_rt_spatial_test", "exec"), m.__dict__)
    return m


def pt(x, y):
    return json.dumps({"type": "Point", "coordinates": [x, y]})


SQUARE = json.dumps({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]})


# ---------------------------------------------------------------- runtime: ST_* functions

def test_st_area_square_miles_geodesic(rt):
    # a 1x1 degree cell at the equator is ~12,308 km^2 = ~4,752 sq mi on WGS84
    a = rt.st_area(SQUARE)
    assert 4740 < a < 4765
    assert math.isclose(rt.st_area(SQUARE, "Kilometers"), a * 1.609344 ** 2, rel_tol=1e-9)
    assert rt.st_area(None) is None
    assert rt.st_area(pt(1, 2)) == 0
    # WKT is accepted too
    assert math.isclose(rt.st_area("POLYGON ((0 0, 1 0, 1 1, 0 1, 0 0))"), a)


def test_st_area_vectorised(rt):
    s = pd.Series([SQUARE, None])
    out = rt.st_area(s)
    assert out.iloc[1] is None or pd.isna(out.iloc[1])
    assert 4740 < out.iloc[0] < 4765


def test_st_distance_length_centroid(rt):
    d = rt.st_distance(pt(0, 0), pt(0, 1))  # one degree of latitude at the equator: 110.574 km
    assert math.isclose(d, 110574.4 / 1609.344, rel_tol=1e-4)
    assert math.isclose(rt.st_distance(pt(0, 0), pt(0, 1), "Kilometers"), 110.574, rel_tol=1e-4)
    assert rt.st_distance(pt(0.5, 0.5), SQUARE) == 0
    assert math.isclose(rt.st_distance(pt(0, 2), SQUARE, "km"), 110.6, rel_tol=1e-2)
    line = json.dumps({"type": "LineString", "coordinates": [[0, 0], [0, 1]]})
    assert math.isclose(rt.st_length(line, "Kilometers"), 110.574, rel_tol=1e-4)
    assert json.loads(rt.st_centroid(SQUARE)) == {"type": "Point", "coordinates": [0.5, 0.5]}
    assert rt.st_centroidx(SQUARE) == 0.5 and rt.st_centroidy(SQUARE) == 0.5
    assert (rt.st_minx(SQUARE), rt.st_maxy(SQUARE)) == (0.0, 1.0)
    assert rt.st_numparts(SQUARE) == 1 and rt.st_numpoints(SQUARE) == 5
    assert rt.st_intersects(SQUARE, pt(0.5, 0.5)) and rt.st_contains(SQUARE, pt(0.5, 0.5)) and rt.st_within(pt(0.5, 0.5), SQUARE)
    assert not rt.st_intersects(SQUARE, None)
    with pytest.raises(rt.FormulaError):
        rt.st_area(SQUARE, "furlongs")
    with pytest.raises(rt.FormulaError):
        rt.st_area("not a shape")


# ---------------------------------------------------------------- runtime: tools

def test_create_points_modes_and_nulls(rt):
    df = pd.DataFrame({"x": ["-104.9", None, "abc"], "y": [39.6, 39.7, 1.0]})
    out = rt.create_points(df, "x", "y")
    assert list(out.columns) == ["x", "y", "Centroid"]
    assert json.loads(out["Centroid"][0])["coordinates"] == [-104.9, 39.6]
    assert pd.isna(out["Centroid"][1]) and pd.isna(out["Centroid"][2])
    whole = rt.create_points(pd.DataFrame({"LONGITUDE": ["-105120803"], "LATITUDE": ["039993553"]}), "LONGITUDE", "LATITUDE", whole_number=True)
    assert json.loads(whole["Centroid"][0])["coordinates"] == pytest.approx([-105.120803, 39.993553])


def test_trade_area_and_spatial_info(rt):
    df = rt.create_points(pd.DataFrame({"x": [-104.99], "y": [39.74]}), "x", "y")
    ta = rt.trade_area(df, "Centroid", 1.0, "Miles")
    assert "Centroid" in ta.columns and "SpatialObject_TradeArea" in ta.columns
    info = rt.spatial_info(ta, "SpatialObject_TradeArea", ["AreaMi", "AreaKm"])
    assert info["AreaSqMi"][0] == pytest.approx(math.pi, rel=2e-3)  # 128-vertex polygon is a hair under pi
    assert info["AreaSqKm"][0] == pytest.approx(math.pi * 1.609344 ** 2, rel=2e-3)
    # every vertex is 1 mile from the centre on the ellipsoid
    ring = json.loads(ta["SpatialObject_TradeArea"][0])["coordinates"][0]
    for x, y in ring[::16]:
        assert rt.st_distance(pt(-104.99, 39.74), pt(x, y)) == pytest.approx(1.0, rel=1e-3)
    assert "Centroid" not in rt.trade_area(df, "Centroid", 1.0, include_source=False).columns


def test_spatial_match(rt):
    tg = pd.DataFrame({"name": ["a", "b"], "poly": [SQUARE, json.dumps({"type": "Polygon", "coordinates": [[[5, 5], [6, 5], [6, 6], [5, 5]]]})]})
    un = pd.DataFrame({"Name": ["p1", "p2", "p3"], "pt": [pt(0.5, 0.5), pt(9, 9), pt(0.2, 0.2)]})
    res = rt.spatial_match(tg, un, "poly", "pt", "Intersects")
    m = res["Matched"]
    assert m["name"].tolist() == ["a", "a"] and m["Universe_Name"].tolist() == ["p1", "p3"]  # case-blind clash
    assert res["Unmatched"]["name"].tolist() == ["b"]
    sel = [{"field": "Target_name", "selected": True, "rename": "T", "input": "Target_"},
           {"field": "Universe_Name", "selected": True, "input": "Universe_"}, {"field": "*Unknown", "selected": False}]
    m2 = rt.spatial_match(tg, un, "poly", "pt", "Intersects", select=sel)["Matched"]
    assert list(m2.columns) == ["T", "Universe_Name"]


def test_find_nearest(rt):
    tg = pd.DataFrame({"id": [1, 2], "g": [pt(0, 0), pt(50, 50)]})
    un = pd.DataFrame({"store": ["N", "E"], "s": [pt(0, 1), pt(2, 0)]})
    res = rt.find_nearest(tg, un, "g", "s", how_many=2, max_distance=200, units="Miles")
    m = res["Matched"]
    assert m["store"].tolist() == ["N", "E"] and m["FindNearestRank"].tolist() == [1, 2]
    assert m["DistanceMiles"][0] == pytest.approx(68.71, rel=1e-3)
    assert m["Direction"].tolist() == ["N", "E"]
    assert list(m.columns)[-3:] == ["FindNearestRank", "DistanceMiles", "Direction"]
    assert res["Unmatched"]["id"].tolist() == [2]


def test_spatial_process_pair(rt):
    other = json.dumps({"type": "Polygon", "coordinates": [[[0.5, 0], [2, 0], [2, 1], [0.5, 1], [0.5, 0]]]})
    far = json.dumps({"type": "Polygon", "coordinates": [[[8, 8], [9, 8], [9, 9], [8, 8]]]})
    df = pd.DataFrame({"a": [SQUARE, SQUARE], "b": [other, far]})
    out = rt.spatial_process_pair(df, "a", "b")
    assert rt.st_area(out["SpatialObj_Process"][0]) == pytest.approx(rt.st_area(SQUARE) / 2, rel=1e-3)
    assert pd.isna(out["SpatialObj_Process"][1])
    assert len(rt.spatial_process_pair(df, "a", "b", no_empty=True)) == 1


def test_read_spatial_file_shapefile(rt, tmp_path, monkeypatch):
    shapefile = pytest.importorskip("shapefile")
    w = shapefile.Writer(str(tmp_path / "zones"), shapeType=shapefile.POLYGON)
    w.field("ZONE", "C", size=10)
    w.poly([[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]])
    w.record("Z1")
    w.close()
    monkeypatch.setenv("ALTERYX_DATA_DIR", str(tmp_path))
    df = rt.read_spatial_file("${ALTERYX_DATA_DIR}/zones.shp")
    assert list(df.columns) == ["ZONE", "SpatialObj"] and df["ZONE"].tolist() == ["Z1"]
    assert 4740 < rt.st_area(df["SpatialObj"][0]) < 4765


def test_directory_blob_sdprint(rt, tmp_path):
    bson = pytest.importorskip("bson")
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.csv").write_text("x", encoding="utf-8")
    (tmp_path / "B.CSV").write_text("yy", encoding="utf-8")
    (tmp_path / "c.txt").write_text("z", encoding="utf-8")
    (tmp_path / "sub" / "d.csv").write_text("w", encoding="utf-8")
    d = rt.directory_list(str(tmp_path), "*.csv")
    assert list(d.columns)[:8] == ["FullPath", "Directory", "FileName", "ShortFileName", "CreationTime", "LastAccessTime",
                                   "LastWriteTime", "Size"]
    assert list(d.columns)[8:] == ["AttributeArchive", "AttributeCompressed", "AttributeEncrypted", "AttributeHidden", "AttributeNormal",
                                   "AttributeOffline", "AttributeReadonly", "AttributeReparsePoint", "AttributeSparseFile", "AttributeSystem",
                                   "AttributeTemporary"]
    assert d["AttributeReadonly"].tolist() == [False, False]
    assert d["FileName"].tolist() == ["a.csv", "B.CSV"] and d["Size"].tolist() == [1, 2]
    assert rt.directory_list(str(tmp_path), "*.csv", include_subdirs=True)["FileName"].tolist() == ["a.csv", "B.CSV", "d.csv"]
    raw = bson.BSON.encode({"name": "wf", "n": 3})
    (tmp_path / "doc.bson").write_bytes(raw)
    b = rt.blob_input(str(tmp_path / "doc.bson"))
    assert b["BlobField"][0] == raw
    out = rt.sd_print(b, "BlobField")
    assert json.loads(out["BlobField_DebugPrint"][0]) == {"name": "wf", "n": 3}
    ff = rt.blob_input_from_field(pd.DataFrame({"p": [str(tmp_path / "a.csv"), str(tmp_path / "missing.bin")]}), "p")
    assert ff["BlobField"][0] == b"x" and pd.isna(ff["BlobField"][1])
    with pytest.raises(rt.FormulaError):
        rt.blob_input_from_field(pd.DataFrame({"p": [str(tmp_path / "missing.bin")]}), "p", stop_on_error=True)


# ---------------------------------------------------------------- conversion + materialization

def _node(tid, plugin, cfg, entry=""):
    gui = f'<GuiSettings Plugin="{plugin}" />' if plugin else "<GuiSettings />"
    eng = f'<EngineSettings EngineDll="x.dll" EngineDllEntryPoint="{entry}" />' if entry else ""
    return f'<Node ToolID="{tid}">{gui}<Properties><Configuration>{cfg}</Configuration></Properties>{eng}</Node>'


def _ti(tid, fields, rows):
    f = "".join(f'<Field name="{n}" type="{t}" />' for n, t in fields)
    r = "".join("<r>" + "".join(f"<c>{c}</c>" for c in row) + "</r>" for row in rows)
    return _node(tid, "AlteryxBasePluginsGui.TextInput.TextInput", f"<NumRows value=\"{len(rows)}\" /><Fields>{f}</Fields><Data>{r}</Data>")


def _conn(o, d, oa="Output", da="Input"):
    return f'<Connection><Origin ToolID="{o}" Connection="{oa}" /><Destination ToolID="{d}" Connection="{da}" /></Connection>'


SP = "AlteryxSpatialPluginsGui"
SEL_ALL = '<SelectConfiguration><Configuration outputConnection="Matched"><SelectFields><SelectField field="*Unknown" selected="True" /></SelectFields></Configuration></SelectConfiguration>'


def _workflow(tmp_path):
    nodes = [
        _ti(1, [("store", "V_String"), ("lon", "Double"), ("lat", "Double")], [["S1", "-104.99", "39.74"], ["S2", "-105.27", "40.01"]]),
        _node(2, f"{SP}.CreatePoints.CreatePoints", '<Fields fieldX="lon" fieldY="lat" /><Mode>Double</Mode>'),
        _node(3, f"{SP}.TradeArea.TradeArea", '<SpatialObj field="Centroid" includeOut="True" /><Units units="Miles" noOverlap="False" /><Radius_FromField value="False" /><Radii>1.0</Radii>'),
        _node(4, f"{SP}.SpatialInfo.SpatialInfo", '<SpatialObj field="SpatialObject_TradeArea" /><SelectedItems><Item name="AreaMi" /></SelectedItems>'),
        _ti(5, [("cust", "V_String"), ("LATITUDE", "V_String"), ("LONGITUDE", "V_String")],
            [["C1", "039745000", "-104985000"], ["C2", "039000000", "-104000000"]]),
        _node(6, f"{SP}.CreatePoints.CreatePoints", '<Fields fieldX="LONGITUDE" fieldY="LATITUDE" /><Mode>Int</Mode>'),
        _node(7, f"{SP}.SpatialMatch.SpatialMatch", '<Target SpatialObj="SpatialObject_TradeArea" /><Universe SpatialObj="Centroid" /><Method method="Intersects" />'
              + SEL_ALL + '<IntersectPoly value="False" />'),
        _node(8, f"{SP}.FindNearest.FindNearest", '<Target SpatialObj="Centroid" /><Universe SpatialObj="Centroid" /><HowMany value="1" /><MaxDistance value="100" />'
              '<MaxDistanceUnits>Miles</MaxDistanceUnits><Ignore0 value="False" />' + SEL_ALL),
        _node(9, f"{SP}.SpatialProcess.SpatialProcess", '<SpatialObjFields field1="SpatialObject_TradeArea" field2="Universe_Centroid" /><Action action="Intersection" noEmpty="False" />'),
        _node(10, "AlteryxBasePluginsGui.Directory.Directory", "<Directory>C:\\Data\\files</Directory><FileSpec>*.bson</FileSpec><IncludeSubDirs value=\"False\" />"),
        _node(11, "AlteryxBasePluginsGui.BlobInput.BlobInput", "<FileName>C:\\Data\\doc.bson</FileName><ModifyMethod>Replace</ModifyMethod><SplitBlobs value=\"False\" />"),
        _node(12, "", "<Field>BlobField</Field>", entry="AlteryxPlugin_SdPrint"),
    ]
    conns = [_conn(1, 2), _conn(2, 3), _conn(3, 4), _conn(5, 6), _conn(3, 7, da="Targets"), _conn(6, 7, da="Universe"),
             _conn(6, 8, da="Targets"), _conn(2, 8, da="Universe"), _conn(7, 9, oa="Matched"), _conn(11, 12)]
    x = (f'<?xml version="1.0"?><AlteryxDocument yxmdVer="2023.1"><Nodes>{"".join(nodes)}</Nodes>'
         f'<Connections>{"".join(conns)}</Connections><Properties /></AlteryxDocument>')
    f = tmp_path / "spatial.yxmd"
    f.write_text(x, encoding="utf-8")
    return f


@pytest.fixture(scope="module")
def materialized(tmp_path_factory):
    dg = pytest.importorskip("dagster")
    pytest.importorskip("dagster_community_components")
    bson = pytest.importorskip("bson")
    tmp = tmp_path_factory.mktemp("spatial")
    out, pkg = tmp / "proj", "synth_spatial"
    results = convert_paths([_workflow(tmp)], out, pkg, [])
    data = tmp / "data"
    (data / "files").mkdir(parents=True)
    raw = bson.BSON.encode({"job": "nightly"})
    (data / "doc.bson").write_bytes(raw)
    (data / "files" / "doc.bson").write_bytes(raw)
    os.environ["ALTERYX_DATA_DIR"] = str(data)
    sys.path.insert(0, str(out / "src"))
    try:
        for m in [m for m in sys.modules if m == pkg or m.startswith(pkg + ".")]:
            del sys.modules[m]
        defs_mod = importlib.import_module(f"{pkg}.definitions")
        defs = defs_mod.defs() if callable(defs_mod.defs) else defs_mod.defs
        if not isinstance(defs, dg.Definitions):
            defs = dg.Definitions.merge(defs)
        res = defs.resolve_implicit_global_asset_job_def().execute_in_process(instance=dg.DagsterInstance.ephemeral())
        assert res.success
        return results[0], res, out
    finally:
        sys.path.remove(str(out / "src"))


def test_statuses_and_deps(materialized):
    r, _, out = materialized
    plans = r.ctx.plans
    for tid in ("2", "3", "4", "6", "7", "8", "9", "10", "11", "12"):
        assert plans[tid].status in (P.PYTHON, P.PYTHON_TODO), (tid, plans[tid].status, plans[tid].notes)
        assert plans[tid].python_reason
    py = (out / "pyproject.toml").read_text(encoding="utf-8")
    assert "shapely" in py and "pyproj" in py and "pymongo" in py


def test_materialized_values(materialized):
    import dagster as dg
    r, res, _ = materialized
    val = lambda tid, a="Output": res.asset_value(dg.AssetKey(r.ctx.plans[tid].outputs[a]))  # noqa: E731
    info = val("4")
    assert info["AreaSqMi"].tolist() == pytest.approx([math.pi] * 2, rel=2e-3)
    m = val("7", "Matched")
    assert m["store"].tolist() == ["S1"] and m["cust"].tolist() == ["C1"] and "Universe_Centroid" in m.columns
    fn = val("8", "Matched")
    assert fn["cust"].tolist() == ["C1", "C2"] and fn["store"].tolist() == ["S1", "S1"]
    assert fn["DistanceMiles"][0] == pytest.approx(0.436, abs=0.01)
    sp = val("9")
    assert json.loads(sp["SpatialObj_Process"][0])["type"] == "Point"
    d = val("10")
    assert d["FileName"].tolist() == ["doc.bson"]
    assert json.loads(val("12")["BlobField_DebugPrint"][0]) == {"job": "nightly"}


def test_convert_spatial_input_helper(tmp_path):
    """tools.h_input calls convert_spatial_input for a .shp path; exercised directly on a converted workflow's context."""
    from alteryx_to_dagster.plan import ToolPlan
    from alteryx_to_dagster.tools_spatial import convert_spatial_input
    x = ('<?xml version="1.0"?><AlteryxDocument yxmdVer="2023.1"><Nodes>'
         + _node(1, "AlteryxBasePluginsGui.DbFileInput.DbFileInput", '<File FileFormat="" RecordLimit="5">C:\\GIS\\zones.shp</File>')
         + '</Nodes><Connections /><Properties /></AlteryxDocument>')
    f = tmp_path / "shp.yxmd"
    f.write_text(x, encoding="utf-8")
    r = convert_paths([f], tmp_path / "o", "p", [])[0]
    tool = r.ctx.by_id["1"]
    p = ToolPlan("1", tool.short, "")
    convert_spatial_input(r.ctx, tool, p, "C:\\GIS\\zones.shp")
    assert p.status == P.PYTHON_TODO and p.outputs["Output"] and p.python_reason
    src = p.python[0].source
    assert "rt.read_spatial_file('${ALTERYX_DATA_DIR}/zones.shp', record_limit=5)" in src
    assert {"shapely", "pyproj", "pyshp"} <= r.ctx.deps and "ALTERYX_DATA_DIR" in p.env


def test_st_constructors_from_the_weekly_challenge_corpus(rt):
    """ST_CreatePoint (15 expressions in the Weekly Challenge corpus), ST_CreateLine (5), ST_ConvexHull, ST_Cut."""
    p = rt.st_createpoint(pd.Series(["0", "1", None]), pd.Series(["0", "0", "1"]))
    assert json.loads(p.iloc[0])["coordinates"] == [0.0, 0.0] and pd.isna(p.iloc[2])
    line = rt.st_createline(p.iloc[0], p.iloc[1], pt(1, 1))
    assert json.loads(line)["type"] == "LineString" and json.loads(line)["coordinates"] == [[0, 0], [1, 0], [1, 1]]
    assert rt.st_createline(p.iloc[0]) is None
    hull = json.loads(rt.st_convexhull(pt(0, 0), pt(1, 0), pt(0, 1)))
    assert hull["type"] == "Polygon"
    cut = rt.sp_geom(rt.st_cut(json.dumps({"type": "Polygon", "coordinates": [[[0, 0], [0.5, 0], [0.5, 1], [0, 1], [0, 0]]]}), SQUARE))
    assert abs(cut.area - 0.5) < 1e-9  # object2 minus object1 (direction UNCONFIRMED)
    assert rt.st_contains(SQUARE, pt(0.5, 0.5)) is True
    from alteryx_to_dagster import formula as F
    assert "st_createpoint" in F.translate("ST_CreatePoint([Longitude],[Latitude])").code
