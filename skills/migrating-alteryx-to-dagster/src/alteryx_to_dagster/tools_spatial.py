"""Converters for the spatial tools (Create Points, Spatial Info, Spatial Match, Spatial Process, Trade Area, Find
Nearest), shapefile input, Directory, Blob Input and the Server-only AlteryxPlugin_SdPrint engine plugin.

Every one becomes a Python asset calling the generated `alteryx_rt` (runtime_spatial.py). The registry has spatial
components (create_points, spatial_info, spatial_join, spatial_process, geo_buffer, nearest_neighbors, file_lister),
but none reproduces the Alteryx tool for the configurations seen: they keep geometry as WKT where Alteryx's text form is
GeoJSON, measure area/buffers in Web Mercator (EPSG:3857) instead of on the ellipsoid, join points only, operate on one
geometry column, or emit other columns. python_reason on each plan names the component and the gap; the findings
(spatial-findings.md) cite the component source lines.

Spatial objects are GeoJSON text in WGS84 longitude/latitude (runtime_spatial.py says why).
"""

from . import plan as P
from .model import Tool
from .plan import PyAsset, ToolPlan
from .tools import Stub, _local_path, _one_input, _py_asset, _py_multi, _used_anchors
from .tools_more import _select_spec

SPATIAL_DEPS = ("shapely", "pyproj")


def _deps(ctx, *extra: str) -> None:
    for d in SPATIAL_DEPS + extra:
        ctx.deps.add(d)


def _single(ctx, tool: Tool, p: ToolPlan, body: str, reason: str, ins: list[str], notes=(), todos=()) -> None:
    name = ctx.asset_name(tool, "Output")
    p.outputs["Output"] = name
    p.python.append(PyAsset(name, _py_asset(ctx, tool, name, ins, [], body)))
    p.todos.extend(todos)
    p.notes.extend(notes)
    p.status = P.PYTHON_TODO if p.todos else P.PYTHON
    p.python_reason = reason


def _multi(ctx, tool: Tool, p: ToolPlan, body: str, reason: str, ins: list[str], primary: str, notes=(), todos=()) -> None:
    anchors = _used_anchors(ctx, tool) or [primary]
    names = {a: ctx.asset_name(tool, a) for a in anchors}
    p.outputs.update(names)
    p.python.append(PyAsset(list(names.values())[0], _py_multi(ctx, tool, names, ins, body)))
    p.todos.extend(todos)
    p.notes.extend(notes)
    p.status = P.PYTHON_TODO if p.todos else P.PYTHON
    p.python_reason = reason


def _field_attr(tool: Tool, path: str, attr: str) -> str:
    el = tool.config.find(path)
    return (el.get(attr) or "").strip() if el is not None else ""


# ---------------------------------------------------------------- Create Points

def h_create_points(ctx, tool: Tool, p: ToolPlan) -> None:
    x, y = _field_attr(tool, "Fields", "fieldX"), _field_attr(tool, "Fields", "fieldY")
    if not x or not y:
        raise Stub("Create Points with no X/Y fields saved")
    mode = (tool.text("Mode") or "Double").strip()
    if mode not in ("Double", "Int"):
        raise Stub(f"Create Points mode {mode!r} is not converted")
    up = _one_input(ctx, tool)
    _deps(ctx)
    _single(ctx, tool, p, f"return rt.create_points(in0, {x!r}, {y!r}, whole_number={mode == 'Int'!r})",
            "create_points (registry) writes WKT into `geometry` and drops rows with a missing coordinate "
            "(drop_invalid; with it off a NaN point is written, not Null); Alteryx appends a GeoJSON point `Centroid` "
            "and has a whole-number (millionths of a degree) mode", [up],
            notes=[f"Create Points ({x}, {y}, {'whole numbers = millionths of a degree' if mode == 'Int' else 'decimal degrees'}) "
                   "-> rt.create_points: GeoJSON point appended as Centroid; a Null or non-numeric coordinate gives a Null object"])


# ---------------------------------------------------------------- Spatial Info

def h_spatial_info(ctx, tool: Tool, p: ToolPlan) -> None:
    field = _field_attr(tool, "SpatialObj", "field")
    items = [i.get("name", "") for i in tool.config.findall("SelectedItems/Item")]
    up = _one_input(ctx, tool)
    if not items:
        p.status = P.PASSTHROUGH
        p.notes.append("Spatial Info with no item selected: the output is the input unchanged")
        ins = ctx.wf.inputs_of(tool.tool_id)
        for anchor in _used_anchors(ctx, tool) or ["Output"]:
            ctx.alias[(tool.tool_id, anchor)] = (ins[0].origin, ins[0].origin_anchor)
        return
    known = {"AreaMi", "AreaKm", "LengthMi", "LengthKm", "CentroidXY", "CentroidObj"}
    unknown = [i for i in items if i not in known]
    if unknown:
        raise Stub(f"Spatial Info item(s) {', '.join(unknown)} not converted (their output field names are not confirmed)")
    if not field:
        raise Stub("Spatial Info with no spatial field saved")
    guessed = {"AreaKm": "AreaSqKm", "LengthKm": "LengthKm", "CentroidObj": "Centroid"}
    todos = [f"{i} -> field {guessed[i]}: the name is inferred; check it" for i in items if i in guessed]
    _deps(ctx)
    _single(ctx, tool, p, f"return rt.spatial_info(in0, {field!r}, {items!r})",
            "spatial_info (registry) computes area in a projected CRS (default EPSG:3857, Web Mercator, which inflates "
            "area by 1/cos^2(latitude): about 1.7x in Colorado) and adds area_<unit> columns besides AreaSqMi; it reads "
            "geometry objects, not GeoJSON text", [up], todos=todos,
            notes=[f"Spatial Info ({', '.join(items)} of {field}) -> rt.spatial_info: geodesic measures on the WGS84 ellipsoid "
                   "(pyproj); AreaMi is written as AreaSqMi (the name downstream tools in the corpus read)"])


# ---------------------------------------------------------------- Spatial Match

_MATCH_METHODS = {"Intersects", "Contains", "Within", "Touches", "TouchesOrIntersects", "Envelope"}


def h_spatial_match(ctx, tool: Tool, p: ToolPlan) -> None:
    tf, uf = _field_attr(tool, "Target", "SpatialObj"), _field_attr(tool, "Universe", "SpatialObj")
    method = _field_attr(tool, "Method", "method") or "Intersects"
    if not tf or not uf:
        raise Stub("Spatial Match with no target/universe spatial field saved")
    if method not in _MATCH_METHODS:
        raise Stub(f"Spatial Match method {method!r} is not converted")
    if tool.flag("IntersectPoly"):
        raise Stub("Spatial Match 'output intersection object' is on: the name of that field is not confirmed")
    tgt = _one_input(ctx, tool, "Targets")
    uni = _one_input(ctx, tool, "Universe")
    spec = _select_spec(tool.config.find("SelectConfiguration"))
    todos = []
    if method != "Intersects":
        todos.append(f"method {method!r}: only 'Intersects' is seen in the corpus; check the saved name means target-{method}-universe")
    _deps(ctx)
    _multi(ctx, tool, p, f"res = rt.spatial_match(in0, in1, {tf!r}, {uf!r}, {method!r}, select={spec!r})",
           "spatial_join (registry) joins lat/lng points to regions with predicate 'within' only and suffixes clashing "
           "columns _right; Spatial Match takes any objects, has Matched/Unmatched outputs and a Target_/Universe_ select grid",
           [tgt, uni], "Matched", todos=todos,
           notes=[f"Spatial Match (target {tf} {method} universe {uf}) -> rt.spatial_match: Matched = every matching "
                  "(target, universe) pair in target order, target fields then universe fields (a clashing universe field "
                  "becomes Universe_<name>, case-blind; naming UNCONFIRMED), then the select grid; Unmatched = targets with no match. "
                  "Predicates are tested in longitude/latitude"])


# ---------------------------------------------------------------- Find Nearest

def h_find_nearest(ctx, tool: Tool, p: ToolPlan) -> None:
    tf, uf = _field_attr(tool, "Target", "SpatialObj"), _field_attr(tool, "Universe", "SpatialObj")
    if not tf or not uf:
        raise Stub("Find Nearest with no target/universe spatial field saved")
    how_many = _field_attr(tool, "HowMany", "value") or "1"
    max_d = _field_attr(tool, "MaxDistance", "value") or "0"
    units = (tool.text("MaxDistanceUnits") or "Miles").strip()
    if units not in ("Miles", "Kilometers"):
        raise Stub(f"Find Nearest distance units {units!r} (drive time or other) are not converted")
    import re as _re

    def num(v, conv):  # a control-parameter marker (macro mode) stays a bare token: the macro binds it with rt.cp_number
        if _re.fullmatch(r"ZZCP\d+ZZ", v.strip()):
            return v.strip()
        return repr(conv(v))
    try:
        hm, md = num(how_many, int), num(max_d, float)
    except ValueError:
        raise Stub(f"Find Nearest HowMany/MaxDistance not numbers ({how_many!r}, {max_d!r})")
    tgt = _one_input(ctx, tool, "Targets")
    uni = _one_input(ctx, tool, "Universe")
    spec = _select_spec(tool.config.find("SelectConfiguration"))
    _deps(ctx)
    _multi(ctx, tool, p,
           f"res = rt.find_nearest(in0, in1, {tf!r}, {uf!r}, how_many={hm}, max_distance=({md} or None), units={units!r}, "
           f"ignore_zero={tool.flag('Ignore0')!r}, select={spec!r})",
           "nearest_neighbors (registry) is a feature-space k-NN (euclidean on scaled columns, one frame) and "
           "distance_calculator pairs rows; neither finds the nearest objects of a second input by geodesic distance",
           [tgt, uni], "Matched",
           todos=(["the distance field is named DistanceKilometers by analogy with DistanceMiles (UNCONFIRMED)"] if units == "Kilometers" else [])
           + ["Direction is the 8-point compass direction from the target's centroid to the closest point of the universe object (bearing rule UNCONFIRMED)"],
           notes=[f"Find Nearest ({hm} nearest universe {uf} to target {tf}, within {md or 'any distance'} {units}) -> rt.find_nearest: "
                  "target fields, universe fields (clashing names Universe_<name>), then FindNearestRank, DistanceMiles, Direction "
                  "(names and order from a corpus workflow's saved metadata); shortest geodesic distance between the objects (0 inside a polygon)"])


# ---------------------------------------------------------------- Spatial Process

def h_spatial_process(ctx, tool: Tool, p: ToolPlan) -> None:
    f1, f2 = _field_attr(tool, "SpatialObjFields", "field1"), _field_attr(tool, "SpatialObjFields", "field2")
    action = _field_attr(tool, "Action", "action")
    if action not in ("Intersection", "Cut1_From2", "Cut2_From1") or not f1 or not f2:
        raise Stub(f"Spatial Process action {action or '(none)'!r}" + ("" if f1 and f2 else " with fewer than two fields") + " is not converted")
    no_empty = _field_attr(tool, "Action", "noEmpty").lower() == "true"
    up = _one_input(ctx, tool)
    _deps(ctx)
    _single(ctx, tool, p, f"return rt.spatial_process_pair(in0, {f1!r}, {f2!r}, {action!r}, no_empty={no_empty!r})",
            "spatial_process (registry) applies a one-geometry method (centroid, buffer, ...) per row; it has no two-field intersection",
            [up], todos=["Spatial Process: the input fields are kept and an empty intersection is Null"
                         + (" (records dropped: noEmpty)" if no_empty else "") + " (UNCONFIRMED); check the output fields"],
            notes=[f"Spatial Process ({action}: 1 = {f1}, 2 = {f2}) -> rt.spatial_process_pair, result in SpatialObj_Process"])


# ---------------------------------------------------------------- Trade Area

def h_trade_area(ctx, tool: Tool, p: ToolPlan) -> None:
    field = _field_attr(tool, "SpatialObj", "field")
    include = _field_attr(tool, "SpatialObj", "includeOut").lower() != "false"
    units = _field_attr(tool, "Units", "units") or "Miles"
    radii = [r.strip() for r in (tool.text("Radii") or "").replace(";", ",").split(",") if r.strip()]
    if not field:
        raise Stub("Trade Area with no spatial field saved")
    if tool.flag("Radius_FromField"):
        raise Stub("Trade Area radius from a field is not converted")
    if _field_attr(tool, "Units", "noOverlap").lower() == "true":
        raise Stub("Trade Area 'eliminate overlap' is not converted")
    if units not in ("Miles", "Kilometers"):
        raise Stub(f"Trade Area units {units!r} (drive time) are not converted")
    if len(radii) != 1:
        raise Stub(f"Trade Area with {len(radii)} radii ({tool.text('Radii')!r}): only one radius is converted")
    try:
        r = float(radii[0])
    except ValueError:
        raise Stub(f"Trade Area radius {radii[0]!r} is not a number")
    up = _one_input(ctx, tool)
    _deps(ctx)
    _single(ctx, tool, p, f"return rt.trade_area(in0, {field!r}, {r!r}, {units!r}, include_source={include!r})",
            "geo_buffer / buffer (registry) buffer in EPSG:3857 (Web Mercator) by default, so a 5-mile radius is really "
            "~5*cos(latitude) miles on the ground, and write WKT; drive_time needs a routing service",
            [up], todos=([] if include else ["'includeOut' is off: the source spatial field is dropped (UNCONFIRMED reading of the option)"]),
            notes=[f"Trade Area ({r} {units} around {field}) -> rt.trade_area: geodesic ring (128-vertex polygon) appended as SpatialObject_TradeArea"])


# ---------------------------------------------------------------- shapefile input (called from tools.h_input)

def convert_spatial_input(ctx, tool: Tool, p: ToolPlan, path: str) -> None:
    """Input Data of a spatial file (.shp; other spatial formats via geopandas): a Python asset reading it with
    rt.read_spatial_file. `path` is the file as saved in the workflow (Windows paths map to ${ALTERYX_DATA_DIR}/<name>).
    Sets p.outputs['Output'], status, notes, deps and env."""
    el = tool.config.find("File")
    limit = (el.get("RecordLimit", "") if el is not None else "").strip()
    local = _local_path(path)
    if path not in ctx.files:
        ctx.files.append(path)
    if "ALTERYX_DATA_DIR" not in p.env:
        p.env.append("ALTERYX_DATA_DIR")
    is_shp = path.lower().endswith(".shp")
    _deps(ctx, *(("pyshp",) if is_shp else ("geopandas",)))
    name = ctx.asset_name(tool, "Output")
    p.outputs["Output"] = name
    p.python = [PyAsset(name, _py_asset(ctx, tool, name, [], [], f"return rt.read_spatial_file({local!r}, record_limit={int(limit) if limit.isdigit() else None!r})"))]
    p.docs = []
    p.todos.append(("copy the shapefile's side files (.shx, .dbf, .prj) next to it in ALTERYX_DATA_DIR; " if is_shp else "")
                   + "the spatial object is GeoJSON text in field SpatialObj (WGS84); Alteryx's own GeoJSON text and field sizes may differ")
    p.status = P.PYTHON_TODO
    p.python_reason = "no registry component reads shapefiles (dagster-component search \"shapefile\" returns nothing)"
    p.notes.append(f"spatial file input -> rt.read_spatial_file ({'pyshp' if is_shp else 'geopandas'}; reprojected to WGS84 when a .prj names another system)")


# ---------------------------------------------------------------- Directory

def h_directory(ctx, tool: Tool, p: ToolPlan) -> None:
    d = (tool.text("Directory") or "").strip()
    spec = (tool.text("FileSpec") or "*.*").strip()
    if not d:
        raise Stub("Directory tool with no directory saved")
    sub = tool.flag("IncludeSubDirs")
    p.connections.append(d)
    p.env.append("ALTERYX_DATA_DIR")
    _single(ctx, tool, p, f"return rt.directory_list({_local_path(d)!r}, {spec!r}, include_subdirs={sub!r})",
            "file_lister (registry) returns path/filename/size/modified_at for one directory level (no recursion, no "
            "creation/access times, 8.3 names or attribute flags); Directory returns FullPath ... AttributeTemporary", [],
            todos=[f"the directory {d!r} is read as {_local_path(d)} on the Dagster host; off Windows ShortFileName is empty and only "
                   "AttributeReadonly/Hidden/Normal are derived; file order is the walk order, names sorted case-blind (UNCONFIRMED)"],
            notes=[f"Directory ({spec}{', with subdirectories' if sub else ''}) -> rt.directory_list: FullPath, Directory, FileName, "
                   "ShortFileName (8.3 name), CreationTime, LastAccessTime, LastWriteTime, Size, Attribute* booleans (fields as in the corpus' saved metadata)"])


# ---------------------------------------------------------------- Blob Input

def h_blob_input(ctx, tool: Tool, p: ToolPlan) -> None:
    if tool.flag("SplitBlobs"):
        raise Stub("Blob Input 'split blobs' is not converted")
    ins = ctx.input_assets(tool)
    todo_names = "output fields named FileName and BlobField (UNCONFIRMED names); check them downstream"
    reason = "no registry component reads whole files into a bytes column (blob_convert converts an existing column)"
    if ins:
        method = (tool.text("ModifyMethod") or "").strip()
        field = (tool.text("ModifyFilename_Field") or "").strip()
        if method != "Path" or not field:
            raise Stub(f"Blob Input modifying the file name by {method or '(none)'!r} is not converted (only the full path from a field)")
        up = _one_input(ctx, tool)
        _single(ctx, tool, p, f"return rt.blob_input_from_field(in0, {field!r}, stop_on_error={tool.flag('ModifyFilename_StopOnError')!r})",
                reason, [up], todos=[todo_names, "paths from the field are read on the Dagster host; a Windows path that does not exist there is looked up by file name in ALTERYX_DATA_DIR"],
                notes=[f"Blob Input (path from field {field}) -> rt.blob_input_from_field: each record's file read as bytes"])
        return
    fn = (tool.text("FileName") or "").strip()
    if not fn:
        raise Stub("Blob Input with no file name and no input")
    ctx.files.append(fn)
    p.connections.append(fn)
    p.env.append("ALTERYX_DATA_DIR")
    _single(ctx, tool, p, f"return rt.blob_input({_local_path(fn)!r})", reason, [], todos=[todo_names],
            notes=["Blob Input (one file) -> rt.blob_input: one record with the file's bytes"])


# ---------------------------------------------------------------- AlteryxPlugin_SdPrint (Server engine plugin)

def h_sd_print(ctx, tool: Tool, p: ToolPlan) -> None:
    field = (tool.text("Field") or "").strip()
    if not field:
        raise Stub("SdPrint with no field saved")
    up = _one_input(ctx, tool)
    ctx.deps.add("pymongo")
    _single(ctx, tool, p, f"return rt.sd_print(in0, {field!r})",
            "no registry component decodes a BSON blob column", [up],
            todos=[f"{field}_DebugPrint is MongoDB extended JSON of the decoded document; Alteryx Server's debug-print text format is not documented, so tools that parse it may need changes"],
            notes=[f"AlteryxPlugin_SdPrint (Server engine plugin) -> rt.sd_print: decodes the BSON in {field} (bson from pymongo) into {field}_DebugPrint"])


# ---------------------------------------------------------------- Distance, Buffer, Poly-Build, Poly-Split, Map Input

def _on(tool: Tool, path: str) -> bool:
    return _field_attr(tool, path, "value").lower() == "true"


def _units(tool: Tool, path: str, what: str) -> str:
    units = (tool.text(path) or "Miles").strip()
    if units not in ("Miles", "Kilometers"):
        raise Stub(f"{what} units {units!r} are not converted")
    return units


def h_distance(ctx, tool: Tool, p: ToolPlan) -> None:
    a, b = (tool.text("SpatialObjSource") or "").strip(), (tool.text("SpatialObjDest") or "").strip()
    if not a or not b:
        raise Stub("Distance with no source or destination spatial field saved")
    if _on(tool, "OutputDriveTimeAndDistance"):
        raise Stub("Distance with drive time or drive distance: it needs a routing service (a street network), which Alteryx ships as licensed data")
    for path, what in (("DistToInsideEdge", "distance to the inside edge"), ("ReturnNearest", "the nearest point"), ("OutputCardinalDirection", "the compass direction")):
        if _on(tool, path):
            raise Stub(f"Distance with {what} on: the output field's name is not confirmed")
    units = _units(tool, "OutputUnits", "Distance")
    up = _one_input(ctx, tool)
    _deps(ctx)
    _single(ctx, tool, p, f"return rt.spatial_distance(in0, {a!r}, {b!r}, {units!r}, distance={_on(tool, 'OutputDistance')!r}, degrees={_on(tool, 'OutputDirectionDegrees')!r})",
            "distance_calculator (registry) takes latitude/longitude columns; Distance takes two spatial objects of any kind", [up],
            todos=(["the distance field is named DistanceKilometers by analogy with DistanceMiles (UNCONFIRMED)"] if units == "Kilometers" else []),
            notes=[f"Distance ({a} to {b}, {units}) -> rt.spatial_distance: shortest geodesic distance (0 when they touch); DistanceMiles and "
                   "DirectionDegrees are the names downstream tools in the corpus read"])


def h_buffer(ctx, tool: Tool, p: ToolPlan) -> None:
    field = (tool.text("SpatialObjectField") or "").strip()
    source = (tool.text("BufferSizeSource") or "SpecificValue").strip()
    if not field:
        raise Stub("Buffer with no spatial field saved")
    if source != "SpecificValue":
        raise Stub(f"Buffer size from {source!r} is not converted")
    try:
        size = float(tool.text("BufferSizeSpecificValue"))
    except (TypeError, ValueError):
        raise Stub(f"Buffer size {tool.text('BufferSizeSpecificValue')!r} is not a number")
    units = _units(tool, "Units", "Buffer")
    up = _one_input(ctx, tool)
    _deps(ctx)
    _single(ctx, tool, p, f"return rt.spatial_buffer(in0, {field!r}, {size!r}, {units!r}, include_source={_on(tool, 'IncludeSourceInOutput')!r})",
            "geo_buffer / buffer (registry) buffer in EPSG:3857 (Web Mercator) by default, which is too small on the ground away from the equator", [up],
            notes=[f"Buffer ({size} {units} around {field}) -> rt.spatial_buffer, result in {field}_Buffer (the name downstream tools in the corpus read)"
                   + ("; 'generalize to 1%' is not applied: the shape has more vertices than Alteryx's" if _on(tool, "GeneralizeToOnePercent") else "")])


def h_poly_build(ctx, tool: Tool, p: ToolPlan) -> None:
    field, group, seq = (_field_attr(tool, n, "field") for n in ("SpatialObj", "GroupField", "SequenceField"))
    kind = (tool.text("BuildType") or "").strip()
    if not field:
        raise Stub("Poly-Build with no spatial field saved")
    if kind not in ("SequencePolyline", "SequencePolygon", "ConvexHull"):
        raise Stub(f"Poly-Build type {kind!r} is not converted")
    up = _one_input(ctx, tool)
    _deps(ctx)
    _single(ctx, tool, p, f"return rt.poly_build(in0, {field!r}, {kind!r}, group={group or None!r}, sequence={seq or None!r})",
            "poly_build (registry) reads latitude/longitude columns and writes WKT; the tool reads point objects", [up],
            notes=[f"Poly-Build ({kind} of {field}" + (f" per {group}" if group else "") + (f" by {seq}" if seq else "") + f") -> rt.poly_build, result in {field}_Built "
                   "(the name downstream tools in the corpus read); the output holds the group field and the object"])


def h_poly_split(ctx, tool: Tool, p: ToolPlan) -> None:
    field, to = _field_attr(tool, "SpatialObj", "field"), _field_attr(tool, "SplitTo", "type")
    if not field:
        raise Stub("Poly-Split with no spatial field saved")
    if to not in ("Region", "Point"):
        raise Stub(f"Poly-Split to {to!r} is not converted")
    up = _one_input(ctx, tool)
    _deps(ctx)
    _single(ctx, tool, p, f"return rt.poly_split(in0, {field!r}, {to!r})", "no registry component splits a spatial object into its parts", [up],
            notes=[f"Poly-Split ({field} to {to}) -> rt.poly_split: one record per part in Split_{field} (the name downstream tools in the corpus read), other fields repeated"])


def h_map_input(ctx, tool: Tool, p: ToolPlan) -> None:
    fields = [f.get("name", "") for f in tool.config.findall("Fields/Field")]
    rows = [[c.text for c in r.findall("c")] for r in tool.config.findall("Data/r")]
    if (tool.text("Mode") or "Draw").strip() != "Draw" or not fields or not rows:
        raise Stub("Map Input reading a file, or with nothing drawn, is not converted")
    if any(len(r) != len(fields) for r in rows):
        raise Stub("Map Input rows do not match its fields")
    _single(ctx, tool, p, f"return pd.DataFrame({rows!r}, columns={fields!r}, dtype=object)", "the drawn objects are GeoJSON text saved in the workflow", [],
            notes=[f"Map Input -> the {len(rows)} drawn object(s) as saved, GeoJSON text in {', '.join(fields)}"])


HANDLERS_SPATIAL: dict = {
    "Distance": h_distance, "Buffer": h_buffer, "PolyBuild": h_poly_build, "PolySplit": h_poly_split, "MapInput": h_map_input,
    "CreatePoints": h_create_points, "SpatialInfo": h_spatial_info, "SpatialMatch": h_spatial_match,
    "FindNearest": h_find_nearest, "SpatialProcess": h_spatial_process, "TradeArea": h_trade_area,
    "Directory": h_directory, "BlobInput": h_blob_input, "AlteryxPlugin_SdPrint": h_sd_print,
}
