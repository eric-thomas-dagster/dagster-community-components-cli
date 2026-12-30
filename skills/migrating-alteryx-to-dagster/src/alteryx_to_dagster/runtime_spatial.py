# ====================================================================== spatial, file-system and blob tools
# Concatenated after runtime.py into the generated alteryx_rt.py: _lift, _null, _series, FormulaError, apply_select and
# remap_select come from there. shapely / pyproj / pyshp / bson are imported inside the functions that need them, so a
# project without spatial tools does not need them installed.
#
# Spatial objects are GeoJSON text in WGS84 longitude/latitude. That is how Alteryx itself writes a SpatialObj as text
# (a Text Input holding spatial objects stores GeoJSON, and a SpatialObj written to a text format comes out as
# GeoJSON), it survives every IO manager (Parquet included), and the helpers also accept WKT and shapely objects
# as input. The GeoJSON is written by json.dumps, so whitespace and number formatting differ from Alteryx's text.
import json as _sp_json
import os as _sp_os

_SP_MILE_M = 1609.344
_SP_UNITS_M = {"mi": _SP_MILE_M, "mile": _SP_MILE_M, "miles": _SP_MILE_M, "km": 1000.0, "kilometer": 1000.0,
               "kilometers": 1000.0, "kilometre": 1000.0, "kilometres": 1000.0, "m": 1.0, "meter": 1.0, "meters": 1.0,
               "metre": 1.0, "metres": 1.0, "ft": 0.3048, "foot": 0.3048, "feet": 0.3048}


def _sp_unit_m(units):
    """Metres per unit; Alteryx's spatial functions default to miles."""
    if units is None or (not isinstance(units, str) and _null(units)):
        return _SP_MILE_M
    key = str(units).strip().lower()
    if key not in _SP_UNITS_M:
        raise FormulaError(f"unknown spatial unit {units!r} (expected Miles, Kilometers, Meters or Feet)")
    return _SP_UNITS_M[key]


def _sp_need(module):
    import importlib
    try:
        return importlib.import_module(module)
    except ImportError as e:
        pip = {"shapely": "shapely", "pyproj": "pyproj", "shapefile": "pyshp", "bson": "pymongo"}.get(module.split(".")[0], module)
        raise FormulaError(f"spatial/blob helper needs the '{pip}' package: pip install {pip}") from e


def sp_geom(v):
    """A spatial value (GeoJSON text or dict, WKT text, or a shapely geometry) as a shapely geometry; Null -> None."""
    if v is None:
        return None
    geom_mod = _sp_need("shapely.geometry")
    if isinstance(v, geom_mod.base.BaseGeometry):
        return None if v.is_empty else v
    if isinstance(v, dict):
        return geom_mod.shape(v)
    if not isinstance(v, (str, bytes)) and _null(v):
        return None
    s = v.decode("utf-8") if isinstance(v, bytes) else v
    s = s.strip()
    if not s:
        return None
    try:
        if s.startswith("{"):
            d = _sp_json.loads(s)
            if d.get("type") == "Feature":
                d = d.get("geometry")
            if d is None:
                return None
            g = geom_mod.shape(d)
        else:
            g = _sp_need("shapely.wkt").loads(s)
    except Exception as e:  # noqa: BLE001
        raise FormulaError(f"not a spatial object (GeoJSON or WKT expected): {s[:80]!r}: {e}") from e
    return None if g.is_empty else g


def sp_text(g):
    """A shapely geometry as GeoJSON text (None/empty -> None)."""
    if g is None or g.is_empty:
        return None
    return _sp_json.dumps(_sp_need("shapely.geometry").mapping(g))


def _sp_geod():
    return _sp_need("pyproj").Geod(ellps="WGS84")


def _sp_local(g):
    """(to_metres, to_degrees) transforms for an azimuthal equidistant projection centred on g's centroid: distances
    from the centre are exact on the ellipsoid, and close to exact within a few hundred miles of it."""
    pyproj = _sp_need("pyproj")
    c = g.centroid
    crs = pyproj.CRS.from_proj4(f"+proj=aeqd +lat_0={c.y} +lon_0={c.x} +datum=WGS84 +units=m +no_defs")
    fwd = pyproj.Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    inv = pyproj.Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    return fwd.transform, inv.transform


def _sp_project(g, fn):
    """Apply a pyproj transform (x, y arrays -> x, y arrays) to every coordinate of g."""
    return _sp_need("shapely").transform(g, lambda xy: np.column_stack(fn(xy[:, 0], xy[:, 1])))


def _sp_area_m2(g):
    area, _ = _sp_geod().geometry_area_perimeter(g)
    return abs(area)


def _sp_distance_m(a, b):
    """Shortest geodesic distance between two objects (0 when they intersect)."""
    if a.geom_type == "Point" and b.geom_type == "Point":
        _, _, d = _sp_geod().inv(a.x, a.y, b.x, b.y)
        return abs(d)
    if a.intersects(b):
        return 0.0
    ops = _sp_need("shapely.ops")
    pa, pb = ops.nearest_points(a, b)
    _, _, d = _sp_geod().inv(pa.x, pa.y, pb.x, pb.y)
    return abs(d)


# ---------------------------------------------------------------- formula functions (ST_*)

@_lift
def st_area(obj, units=None):
    """ST_Area: geodesic area on the WGS84 ellipsoid, in square miles by default (units: Miles / Kilometers /
    Meters / Feet, squared). Points and lines have area 0. Null object -> Null."""
    g = sp_geom(obj)
    if g is None:
        return None
    return _sp_area_m2(g) / _sp_unit_m(units) ** 2


@_lift
def st_length(obj, units=None):
    """ST_Length: geodesic length (miles by default). For a polygon, the length of its rings (perimeter)."""
    g = sp_geom(obj)
    if g is None:
        return None
    return _sp_geod().geometry_length(g) / _sp_unit_m(units)


@_lift
def st_distance(obj1, obj2, units=None):
    """ST_Distance: shortest geodesic distance between two objects (miles by default), 0 when they touch or overlap.
    The closest pair of points is found in longitude/latitude, then measured on the ellipsoid."""
    a, b = sp_geom(obj1), sp_geom(obj2)
    if a is None or b is None:
        return None
    return _sp_distance_m(a, b) / _sp_unit_m(units)


@_lift
def st_centroid(obj):
    """ST_Centroid: the centroid as a point object (planar centroid in longitude/latitude)."""
    g = sp_geom(obj)
    return None if g is None else sp_text(g.centroid)


@_lift
def st_centroidx(obj):
    g = sp_geom(obj)
    return None if g is None else float(g.centroid.x)


@_lift
def st_centroidy(obj):
    g = sp_geom(obj)
    return None if g is None else float(g.centroid.y)


def _sp_bound(i):
    def f(obj):
        g = sp_geom(obj)
        return None if g is None else float(g.bounds[i])
    return f


st_minx = _lift(_sp_bound(0))
st_miny = _lift(_sp_bound(1))
st_maxx = _lift(_sp_bound(2))
st_maxy = _lift(_sp_bound(3))
for _n, _f in (("st_minx", st_minx), ("st_miny", st_miny), ("st_maxx", st_maxx), ("st_maxy", st_maxy)):
    _f.__name__ = _n


@_lift
def st_numpoints(obj):
    """ST_NumPoints: number of vertices (a polygon ring's closing vertex counted, as shapely counts)."""
    g = sp_geom(obj)
    if g is None:
        return None
    return int(_sp_need("shapely").get_num_coordinates(g))


@_lift
def st_numparts(obj):
    """ST_NumParts: number of parts of a multi-object (1 for a single point / line / polygon)."""
    g = sp_geom(obj)
    if g is None:
        return None
    return len(g.geoms) if hasattr(g, "geoms") else 1


def _sp_pred(name):
    def f(a, b):
        ga, gb = sp_geom(a), sp_geom(b)
        if ga is None or gb is None:
            return False
        return bool(getattr(ga, name)(gb))
    f.__name__ = "st_" + name
    return _lift(f)


st_intersects = _sp_pred("intersects")
st_contains = _sp_pred("contains")
st_within = _sp_pred("within")
st_touches = _sp_pred("touches")


@_lift
def st_intersection(a, b):
    ga, gb = sp_geom(a), sp_geom(b)
    if ga is None or gb is None:
        return None
    return sp_text(ga.intersection(gb))


# ---------------------------------------------------------------- Create Points

def create_points(df, x_field, y_field, whole_number=False, out_field="Centroid"):
    """Create Points: a point object per record from X (longitude) and Y (latitude), appended as `Centroid`.
    whole_number: the coordinates are integers in millionths of a degree (the corpus' Int-mode data holds
    039993553 for 39.993553). A Null or non-numeric coordinate gives a Null object (UNCONFIRMED; Alteryx's
    exact handling is not documented here). An existing field of the same name is replaced (UNCONFIRMED)."""
    geom = _sp_need("shapely.geometry")
    out = df.copy()

    def num(v):
        if v is None or (not isinstance(v, str) and _null(v)):
            return None
        try:
            f = float(str(v).strip())
        except ValueError:
            return None
        return f / 1e6 if whole_number else f

    vals = []
    for x, y in zip(df[x_field].tolist(), df[y_field].tolist()):
        xv, yv = num(x), num(y)
        vals.append(None if xv is None or yv is None else sp_text(geom.Point(xv, yv)))
    if out_field in out.columns:
        out = out.drop(columns=[out_field])
    out[out_field] = vals
    return out


# ---------------------------------------------------------------- Spatial Info

_SP_INFO = {"AreaMi": (("AreaSqMi", lambda g: _sp_area_m2(g) / _SP_MILE_M ** 2),),
            "AreaKm": (("AreaSqKm", lambda g: _sp_area_m2(g) / 1e6),),
            "LengthMi": (("LengthMi", lambda g: _sp_geod().geometry_length(g) / _SP_MILE_M),),
            "LengthKm": (("LengthKm", lambda g: _sp_geod().geometry_length(g) / 1000.0),),
            "CentroidObj": (("Centroid", lambda g: sp_text(g.centroid)),),
            "CentroidXY": (("CentroidX", lambda g: float(g.centroid.x)), ("CentroidY", lambda g: float(g.centroid.y)))}


def spatial_info(df, field, items):
    """Spatial Info: appends one field per selected item. AreaMi -> AreaSqMi (geodesic square miles; the field name
    is what downstream tools in the corpus read). LengthMi keeps its name and CentroidXY gives CentroidX and CentroidY (both
    read downstream in the corpus). AreaKm -> AreaSqKm, LengthKm and CentroidObj -> Centroid are UNCONFIRMED names."""
    out = df.copy()
    geoms = [sp_geom(v) for v in df[field].tolist()]
    for item in items:
        if item not in _SP_INFO:
            raise FormulaError(f"Spatial Info item {item!r} is not converted")
        for name, fn in _SP_INFO[item]:
            out[name] = [None if g is None else fn(g) for g in geoms]
    return out


# ---------------------------------------------------------------- Spatial Match / Find Nearest

def _sp_pair_frames(targets, universe, prefix="Universe_"):
    """Target columns keep their names; a universe column whose name a target column already uses (case-blind, as
    Alteryx field names are) becomes Universe_<name> (UNCONFIRMED: the Join tool's Right_ rule applied here)."""
    tl = {c.casefold() for c in targets.columns}
    unames = {c: (prefix + c if c.casefold() in tl else c) for c in universe.columns}
    alias = {**{"Target_" + c: c for c in targets.columns}, **{"Universe_" + c: unames[c] for c in universe.columns}}
    return unames, alias


_SP_METHODS = {
    "intersects": lambda t, u: t.intersects(u),
    "contains": lambda t, u: t.contains(u),
    "within": lambda t, u: t.within(u),
    "touches": lambda t, u: t.touches(u),
    "touchesorintersects": lambda t, u: t.intersects(u),
    "envelope": lambda t, u: t.envelope.intersects(u.envelope),
}


def spatial_match(targets, universe, target_field, universe_field, method="Intersects", select=None):
    """Spatial Match. Returns {'Matched', 'Unmatched'}.
    * Matched: one record per (target, universe) pair satisfying `method` (target <method> universe), in target order
      then universe order (UNCONFIRMED order); target fields then universe fields, then the select grid.
    * Unmatched: targets with no match (target fields only).
    * The predicate is evaluated in longitude/latitude (planar), which matches Alteryx except for objects so large that
      their edges curve noticeably on the ellipsoid. Null objects match nothing."""
    test = _SP_METHODS.get(re.sub(r"[^a-z]", "", str(method).lower()))
    if test is None:
        raise FormulaError(f"Spatial Match method {method!r} is not converted")
    strtree = _sp_need("shapely").STRtree
    tg = [sp_geom(v) for v in targets[target_field].tolist()]
    ug = [sp_geom(v) for v in universe[universe_field].tolist()]
    idx = [i for i, g in enumerate(ug) if g is not None]
    tree = strtree([ug[i] for i in idx]) if idx else None
    pairs, matched = [], set()
    for ti, g in enumerate(tg):
        if g is None or tree is None:
            continue
        cand = sorted(idx[k] for k in tree.query(g.envelope if test is _SP_METHODS["envelope"] else g))
        for ui in cand:
            if test(g, ug[ui]):
                pairs.append((ti, ui))
                matched.add(ti)
    unames, alias = _sp_pair_frames(targets, universe)
    m = pd.concat([targets.iloc[[p[0] for p in pairs]].reset_index(drop=True),
                   universe.iloc[[p[1] for p in pairs]].reset_index(drop=True).rename(columns=unames)], axis=1)
    if select is not None:
        m = apply_select(m, remap_select(select, alias))
    un = targets.iloc[[i for i in range(len(targets)) if i not in matched]].reset_index(drop=True)
    return {"Matched": m, "Unmatched": un}


_SP_CARDINAL = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def find_nearest(targets, universe, target_field, universe_field, how_many=1, max_distance=None, units="Miles",
                 ignore_zero=False, select=None):
    """Find Nearest. Returns {'Matched', 'Unmatched'}.
    * For each target, the `how_many` nearest universe objects within `max_distance` (0/None: no limit), nearest
      first. Distance: shortest geodesic distance between the objects (0 when they overlap); ties keep universe order.
    * ignore_zero drops matches at distance 0.
    * Added fields, after the target and universe fields (as in a corpus workflow's saved Matched metadata):
      FindNearestRank (1 = nearest), DistanceMiles (DistanceKilometers when the units are kilometres: that name is
      UNCONFIRMED) and Direction, the 8-point compass direction (N, NE, ... NW) from the target's centroid to the
      closest point of the universe object (the bearing rule is UNCONFIRMED; Alteryx saves Direction as a 2-character
      String).
    * Unmatched: targets with no universe object in range."""
    unit_m = _sp_unit_m(units)
    unit_name = {_SP_MILE_M: "Miles", 1000.0: "Kilometers", 1.0: "Meters", 0.3048: "Feet"}[unit_m]
    geod = _sp_geod()
    ops = _sp_need("shapely.ops")
    tg = [sp_geom(v) for v in targets[target_field].tolist()]
    ug = [sp_geom(v) for v in universe[universe_field].tolist()]
    rows, extra, matched = [], [], set()
    for ti, g in enumerate(tg):
        if g is None:
            continue
        found = []
        for ui, u in enumerate(ug):
            if u is None:
                continue
            d = _sp_distance_m(g, u) / unit_m
            if ignore_zero and d == 0:
                continue
            if max_distance and d > float(max_distance):
                continue
            found.append((d, ui, u))
        found.sort(key=lambda t: (t[0], t[1]))
        for rank, (d, ui, u) in enumerate(found[: int(how_many)], start=1):
            c = g.centroid
            _, near = ops.nearest_points(c, u)
            if near.equals(c):
                az = 0.0
            else:
                az, _, _ = geod.inv(c.x, c.y, near.x, near.y)
                az = az % 360.0
            rows.append((ti, ui))
            extra.append({"FindNearestRank": rank, f"Distance{unit_name}": d,
                          "Direction": _SP_CARDINAL[int(((az + 22.5) % 360) // 45)]})
            matched.add(ti)
    unames, alias = _sp_pair_frames(targets, universe)
    m = pd.concat([targets.iloc[[r[0] for r in rows]].reset_index(drop=True),
                   universe.iloc[[r[1] for r in rows]].reset_index(drop=True).rename(columns=unames)], axis=1)
    if select is not None:
        m = apply_select(m, remap_select(select, alias))
    ex = pd.DataFrame(extra, columns=["FindNearestRank", f"Distance{unit_name}", "Direction"])
    m = pd.concat([m.reset_index(drop=True), ex], axis=1)
    un = targets.iloc[[i for i in range(len(targets)) if i not in matched]].reset_index(drop=True)
    return {"Matched": m, "Unmatched": un}


# ---------------------------------------------------------------- Spatial Process / Trade Area

def spatial_process_pair(df, field1, field2, action="Intersection", no_empty=False, out_field="SpatialObj_Process"):
    """Spatial Process on two objects of the same record. Intersection: the part common to both. Cut1_From2: the second object
    without the first; Cut2_From1 the other way round. The result is appended
    as SpatialObj_Process (the name downstream tools in the corpus read); input fields are kept (UNCONFIRMED). An empty
    result is Null, and no_empty drops those records (UNCONFIRMED reading of 'noEmpty')."""
    act = re.sub(r"[^a-z]", "", str(action).lower())
    if act not in ("intersection", "cutfrom"):
        raise FormulaError(f"Spatial Process action {action!r} is not converted")
    out = df.copy()
    vals = []
    for a, b in zip(df[field1].tolist(), df[field2].tolist()):
        ga, gb = sp_geom(a), sp_geom(b)
        if act == "cutfrom":
            keep, cut = (gb, ga) if str(action).lower().startswith("cut1") else (ga, gb)
            vals.append(None if keep is None else sp_text(keep if cut is None else keep.difference(cut)))
            continue
        vals.append(None if ga is None or gb is None else sp_text(ga.intersection(gb)))
    out[out_field] = vals
    if no_empty:
        out = out[[v is not None for v in vals]].reset_index(drop=True)
    return out


def trade_area(df, field, radius, units="Miles", include_source=True, out_field="SpatialObject_TradeArea", quad_segs=32):
    """Trade Area (one radius): the area within `radius` of each object, as a polygon appended as
    SpatialObject_TradeArea. Built as a buffer in an azimuthal equidistant projection centred on the object, so a
    point's ring is a geodesic circle (4*quad_segs vertices; Alteryx's vertex count is not documented). include_source
    False drops the source field (UNCONFIRMED reading of 'includeOut')."""
    r_m = float(radius) * _sp_unit_m(units)
    out = df.copy()
    vals = []
    for v in df[field].tolist():
        g = sp_geom(v)
        if g is None:
            vals.append(None)
            continue
        fwd, inv = _sp_local(g)
        vals.append(sp_text(_sp_project(_sp_project(g, fwd).buffer(r_m, quad_segs=quad_segs), inv)))
    out[out_field] = vals
    if not include_source and field != out_field:
        out = out.drop(columns=[field])
    return out


def spatial_distance(df, source, dest, units="Miles", distance=True, degrees=False):
    """Distance: between two objects of the same record. DistanceMiles / DistanceKilometers is the shortest geodesic distance;
    DirectionDegrees is the bearing from the source's centroid to the destination's (0 = north, clockwise)."""
    out = df.copy()
    pairs = [(sp_geom(a), sp_geom(b)) for a, b in zip(df[source].tolist(), df[dest].tolist())]
    if distance:
        out[f"Distance{units}"] = [None if a is None or b is None else _sp_distance_m(a, b) / _sp_unit_m(units) for a, b in pairs]
    if degrees:
        def bearing(a, b):
            p, q = a.centroid, b.centroid
            return _sp_geod().inv(p.x, p.y, q.x, q.y)[0] % 360.0
        out["DirectionDegrees"] = [None if a is None or b is None else bearing(a, b) for a, b in pairs]
    return out


def spatial_buffer(df, field, size, units="Miles", include_source=True):
    """Buffer: each object grown (or shrunk, with a negative size) by `size`, appended as <field>_Buffer. `size` is a number or
    a field name. Alteryx can simplify the result ("generalize to 1%"); this keeps the full shape, so vertex counts differ."""
    sizes = df[size].tolist() if isinstance(size, str) else [size] * len(df)
    out, vals = df.copy(), []
    for v, r in zip(df[field].tolist(), sizes):
        g = sp_geom(v)
        if g is None or _null(r):
            vals.append(None)
            continue
        fwd, inv = _sp_local(g)
        vals.append(sp_text(_sp_project(_sp_project(g, fwd).buffer(float(r) * _sp_unit_m(units), quad_segs=32), inv)))
    out[f"{field}_Buffer"] = vals
    return out if include_source else out.drop(columns=[field])


def poly_build(df, field, build_type="SequencePolyline", group=None, sequence=None):
    """Poly-Build: one object per group from its records' points, in the order of `sequence` (else record order), as
    <field>_Built. SequencePolyline a line, SequencePolygon a polygon, ConvexHull the hull. Output: the group field and the object."""
    shapes = _sp_need("shapely.geometry")
    need = {"SequencePolyline": 2, "SequencePolygon": 3, "ConvexHull": 1}[build_type]
    src = df.sort_values(sequence, kind="stable") if sequence else df
    rows = []
    for key, part in (src.groupby(group, sort=True, dropna=False) if group else [(None, src)]):
        if build_type == "ConvexHull":
            geoms = [g for g in (sp_geom(v) for v in part[field].tolist()) if g is not None]
            g = _sp_need("shapely.ops").unary_union(geoms).convex_hull if geoms else None
        else:
            pts = _sp_coords(part[field].tolist())
            g = None if len(pts) < need else (shapes.LineString(pts) if need == 2 else shapes.Polygon(pts))
        rows.append(([key] if group else []) + [sp_text(g)])
    return pd.DataFrame(rows, columns=([group] if group else []) + [f"{field}_Built"])


def poly_split(df, field, to="Region"):
    """Poly-Split: one record per part of each object, as Split_<field>, the other fields repeated. Region: each separate
    polygon or line, with its holes. Point: each vertex. A Null object keeps one record with Null."""
    rows = []
    for i, v in enumerate(df[field].tolist()):
        g = sp_geom(v)
        if g is None:
            rows.append((i, None))
        elif to == "Point":
            rows.extend((i, sp_text(_sp_need("shapely.geometry").Point(c))) for c in _sp_need("shapely").get_coordinates(g))
        else:
            rows.extend((i, sp_text(x)) for x in (getattr(g, "geoms", None) or [g]))
    out = df.iloc[[i for i, _ in rows]].reset_index(drop=True)
    out[f"Split_{field}"] = [t for _, t in rows]
    return out


# ---------------------------------------------------------------- spatial file input (shapefile)

def _sp_path(path):
    p = _sp_os.path.expandvars(str(path))
    if not _sp_os.path.isabs(p):
        p = _sp_os.path.join(_sp_os.environ.get("ALTERYX_DATA_DIR", "."), p)
    return p


def read_spatial_file(path, record_limit=None, spatial_field="SpatialObj"):
    """Read a spatial file: the attribute fields, then the shape as GeoJSON text in `SpatialObj` (the field name
    Alteryx gives a shapefile's spatial object). .shp is read with pyshp (the .shx/.dbf/.prj side files must sit next
    to it); when a .prj names another coordinate system, shapes are reprojected to WGS84 longitude/latitude with
    pyproj, as Alteryx works in WGS84. Other formats (.geojson, .gpkg, .kml, ...) are read with geopandas if installed."""
    p = _sp_path(path)
    limit = int(record_limit) if record_limit not in (None, "", 0, "0") else None
    if p.lower().endswith(".shp"):
        shapefile = _sp_need("shapefile")
        geom = _sp_need("shapely.geometry")
        tr = None
        prj = p[:-4] + ".prj"
        if _sp_os.path.exists(prj):
            pyproj = _sp_need("pyproj")
            with open(prj, encoding="utf-8", errors="replace") as fh:
                crs = pyproj.CRS.from_wkt(fh.read())
            if not crs.equals(pyproj.CRS.from_epsg(4326), ignore_axis_order=True):
                tr = pyproj.Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform
        with shapefile.Reader(p) as r:
            names = [f[0] for f in r.fields[1:]]
            rows = []
            for i, sr in enumerate(r.iterShapeRecords()):
                if limit is not None and i >= limit:
                    break
                gi = sr.shape.__geo_interface__
                g = geom.shape(gi) if gi.get("type") and gi.get("coordinates") not in (None, [], ()) else None
                if g is not None and tr is not None:
                    g = _sp_project(g, tr)
                rows.append(list(sr.record) + [sp_text(g)])
        return pd.DataFrame(rows, columns=names + [spatial_field])
    gpd = _sp_need("geopandas")
    gdf = gpd.read_file(p, rows=limit) if limit else gpd.read_file(p)
    if gdf.crs is not None and not gdf.crs.equals("EPSG:4326"):
        gdf = gdf.to_crs("EPSG:4326")
    df = pd.DataFrame(gdf.drop(columns=gdf.geometry.name))
    df[spatial_field] = [sp_text(g) for g in gdf.geometry]
    return df


# ---------------------------------------------------------------- Directory

def _sp_short_name(full):
    """The Windows 8.3 short name (WIN32_FIND_DATA cAlternateFileName); '' off Windows or when there is none."""
    if _sp_os.name != "nt":
        return ""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(full, buf, 1024):
            short = _sp_os.path.basename(buf.value)
            return short if short != _sp_os.path.basename(full) else ""
    except Exception:  # noqa: BLE001
        pass
    return ""


_SP_ATTRS = [("AttributeArchive", 0x20), ("AttributeCompressed", 0x800), ("AttributeEncrypted", 0x4000),
             ("AttributeHidden", 0x2), ("AttributeNormal", 0x80), ("AttributeOffline", 0x1000), ("AttributeReadonly", 0x1),
             ("AttributeReparsePoint", 0x400), ("AttributeSparseFile", 0x200), ("AttributeSystem", 0x4),
             ("AttributeTemporary", 0x100)]
DIRECTORY_FIELDS = (["FullPath", "Directory", "FileName", "ShortFileName", "CreationTime", "LastAccessTime", "LastWriteTime", "Size"]
                    + [a for a, _ in _SP_ATTRS])


def _sp_attr_flags(full, st):
    mask = getattr(st, "st_file_attributes", None)
    if mask is None:  # not Windows: read-only from permissions, hidden from a leading dot, the rest False
        mask = (0x1 if not _sp_os.access(full, _sp_os.W_OK) else 0) | (0x2 if _sp_os.path.basename(full).startswith(".") else 0)
        mask |= 0x80 if not mask else 0
    return {a: bool(mask & bit) for a, bit in _SP_ATTRS}


def directory_list(directory, file_spec="*.*", include_subdirs=False):
    """Directory: one record per file matching file_spec (';'-separated patterns, matched case-blind like Windows).
    Fields as a corpus workflow's saved metadata lists them: FullPath, Directory, FileName (with extension),
    ShortFileName (the Windows 8.3 name, saved as 14 characters; empty off Windows or when the name has none),
    CreationTime, LastAccessTime, LastWriteTime, Size (Int64), then one Bool per Windows attribute (AttributeArchive
    ... AttributeTemporary). Off Windows only AttributeReadonly / AttributeHidden / AttributeNormal are derived.
    Order: directory walk, names sorted case-blind (UNCONFIRMED). Directory has no trailing separator (UNCONFIRMED).
    CreationTime off Windows is st_birthtime when the file system has it, else the inode change time."""
    import fnmatch
    root = _sp_path(directory)
    if not _sp_os.path.isdir(root):
        raise FormulaError(f"Directory: {root!r} does not exist")
    pats = [s.strip().lower() for s in str(file_spec or "*.*").split(";") if s.strip()] or ["*.*"]

    def match(name):
        n = name.lower()
        return any(fnmatch.fnmatchcase(n, pt) or (pt == "*.*") for pt in pats)

    def ts(x):
        return pd.Timestamp.fromtimestamp(x).floor("s")

    rows = []
    for d, subdirs, files in _sp_os.walk(root):
        subdirs.sort(key=str.casefold)
        for f in sorted(files, key=str.casefold):
            if not match(f):
                continue
            full = _sp_os.path.join(d, f)
            st = _sp_os.stat(full)
            created = st.st_ctime if _sp_os.name == "nt" else getattr(st, "st_birthtime", st.st_ctime)
            rows.append({"FullPath": full, "Directory": d, "FileName": f, "ShortFileName": _sp_short_name(full),
                         "CreationTime": ts(created), "LastAccessTime": ts(st.st_atime), "LastWriteTime": ts(st.st_mtime),
                         "Size": int(st.st_size), **_sp_attr_flags(full, st)})
        if not include_subdirs:
            break
    return pd.DataFrame(rows, columns=DIRECTORY_FIELDS)


# ---------------------------------------------------------------- Blob Input

def _sp_blob_path(raw):
    """A path as saved in Alteryx: used as is when it exists here; a Windows absolute path that does not exist is
    looked up by file name in ALTERYX_DATA_DIR."""
    p = _sp_os.path.expandvars(str(raw))
    if _sp_os.path.exists(p):
        return p
    if re.match(r"^[A-Za-z]:[\\/]", p) or p.startswith("\\\\"):
        return _sp_os.path.join(_sp_os.environ.get("ALTERYX_DATA_DIR", "."), re.split(r"[\\/]", p)[-1])
    return _sp_path(p)


def blob_input(path, name_field="FileName", blob_field="BlobField"):
    """Blob Input of one file: a single record with the file name and the file's bytes (field names UNCONFIRMED)."""
    p = _sp_blob_path(path)
    with open(p, "rb") as fh:
        data = fh.read()
    return pd.DataFrame({name_field: [str(path)], blob_field: [data]})


def blob_input_from_field(df, field, stop_on_error=False, name_field="FileName", blob_field="BlobField"):
    """Blob Input with the path taken from a field of each incoming record: the record's fields, then the file name and
    the bytes. A file that cannot be read gives a Null blob (stop_on_error: fail the run)."""
    out = df.copy()
    names, blobs = [], []
    for v in df[field].tolist():
        if v is None or (not isinstance(v, str) and _null(v)):
            names.append(None)
            blobs.append(None)
            continue
        try:
            with open(_sp_blob_path(v), "rb") as fh:
                blobs.append(fh.read())
        except OSError as e:
            if stop_on_error:
                raise FormulaError(f"Blob Input: cannot read {v!r}: {e}") from e
            blobs.append(None)
        names.append(str(v))
    out[name_field] = names
    out[blob_field] = blobs
    return out


# ---------------------------------------------------------------- Server ServiceData debug print (AlteryxPlugin_SdPrint)

def sd_print(df, field):
    """Decode the BSON `ServiceData` blob of Alteryx Server's MongoDB into <field>_DebugPrint text. The text is the
    decoded document as MongoDB extended JSON (bson.json_util, relaxed mode); Alteryx's own debug print format is not
    documented, so parsers downstream of it may need adjusting."""
    _sp_need("bson")
    from bson import BSON, json_util
    out = df.copy()
    vals = []
    for v in df[field].tolist():
        if v is None or (not isinstance(v, (bytes, bytearray, memoryview, str)) and _null(v)):
            vals.append(None)
            continue
        raw = bytes(v) if not isinstance(v, str) else v.encode("latin-1")
        try:
            vals.append(json_util.dumps(BSON(raw).decode(), json_options=json_util.RELAXED_JSON_OPTIONS))
        except Exception as e:  # noqa: BLE001
            raise FormulaError(f"SdPrint: {field!r} is not a BSON document: {e}") from e
    out[field + "_DebugPrint"] = vals
    return out


# ---------------------------------------------------------------- object constructors (Formula ST_ functions)

@_lift
def st_createpoint(x, y):
    """ST_CreatePoint(x, y): a point at longitude x, latitude y. A Null or non-numeric coordinate gives Null."""
    if _null(x) or _null(y):
        return None
    try:
        xv, yv = float(_s(x)), float(_s(y))
    except (TypeError, ValueError):
        return None
    if xv != xv or yv != yv:  # NaN
        return None
    return sp_text(_sp_need("shapely.geometry").Point(xv, yv))


def _sp_coords(objs):
    pts = []
    for o in objs:
        g = sp_geom(o)
        if g is None:
            continue
        if g.geom_type == "Point":
            pts.append((g.x, g.y))
        elif g.geom_type in ("LineString", "LinearRing"):
            pts.extend(g.coords)
        elif g.geom_type == "Polygon":
            pts.extend(g.exterior.coords)
        elif hasattr(g, "geoms"):
            pts.extend(_sp_coords([sp_text(x) for x in g.geoms]))
    return pts


@_lift
def st_createline(*objs):
    """ST_CreateLine(obj1, obj2, ...): a line connecting the given points and lines in sequence (Alteryx 2023.1 help). A
    polygon contributes its outer ring (UNCONFIRMED). Fewer than two vertices give Null."""
    pts = _sp_coords(objs)
    return sp_text(_sp_need("shapely.geometry").LineString(pts)) if len(pts) >= 2 else None


@_lift
def st_convexhull(*objs):
    """ST_ConvexHull(obj1, ...): the convex hull of the objects together."""
    geoms = [g for g in (sp_geom(o) for o in objs) if g is not None]
    if not geoms:
        return None
    return sp_text(_sp_need("shapely.ops").unary_union(geoms).convex_hull)


@_lift
def st_cut(a, b):
    """ST_Cut(object1, object2): "the result of cutting object1 from object2" (Alteryx help), read as object2 minus object1.
    UNCONFIRMED: the direction is not shown by an example; the Spatial Process tool documents both directions."""
    ga, gb = sp_geom(a), sp_geom(b)
    if ga is None or gb is None:
        return None
    return sp_text(gb.difference(ga))
