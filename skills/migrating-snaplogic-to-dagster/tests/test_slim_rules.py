"""The rules the markdown-only edition of this skill settled against public pipelines and SnapLogic's own output files, one small invented pipeline per rule.

Every pipeline here is made up. They are converted into one project and run once (SNAPLOGIC_TEST_PY); each test then looks at what its own pipeline wrote."""
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
import yaml

from snaplogic_to_dagster import runtime as sl
from snaplogic_to_dagster.convert import STUB, convert_files
from test_convert import REG_PY, _ex, _lit, _slp, _snap, needs_dagster
from test_more_snaps import _gen, _writer
from test_registry_adoption import _with_account
from test_registry_resources import _fmt


def _rows(*rows):
    return {"value": list(rows)}


def _map(iid, rows, passthrough=False, root="$", outs=("output0",)):
    table = [{"expression": e, "targetPath": t if isinstance(t, dict) else _lit(t)} for t, e in rows]
    return _snap(iid, "transform-datatransform", "Map " + iid, {"transformations": {"mappingRoot": {"value": root}, "mappingTable": {"value": table}},
                                                                "passThrough": _lit(passthrough)}, ins=("input0",), outs=outs)


def _labelled(snap, kind, labels):
    for vid, label in labels.items():
        snap["property_map"][kind][vid] = {"label": {"value": label}}
    return snap


def _chain(*ids):
    return [(a, "output0", b, "input0") for a, b in zip(ids, ids[1:])]


def _csvfmt(iid, **extra):
    return _snap(iid, "transform-csvformatter", "Csv " + iid, {"quoteMode": _lit("MINIMAL"), **extra}, ins=("input0",))


def _route(name, expression):
    return {"outputViewName": {"value": name}, "expression": _ex(expression)}


def _router(iid, routes, first=None, labels=None):
    settings = {"routes": _rows(*routes), **({} if first is None else {"firstMatch": _lit(first)})}
    return _labelled(_snap(iid, "flow-router", "Router " + iid, settings, ins=("input0",), outs=("output0", "output101")), "output",
                     labels or {"output0": "all", "output101": "big"})


def _write_views(name, links):
    """A formatter and a writer for each (snap, view, file)."""
    snaps, out = {}, []
    for i, (snap, view, path) in enumerate(links):
        snaps.update({f"f{name}{i}": _fmt(f"f{name}{i}"), f"w{name}{i}": _writer(f"w{name}{i}", path)})
        out += [(snap, view, f"f{name}{i}", "input0"), (f"f{name}{i}", "output0", f"w{name}{i}", "input0")]
    return snaps, out


def _to_json(snaps, links, *views):
    more, ls = _write_views("x", views)
    return {**snaps, **more}, links + ls


NUMBERS = [{"n": 1}, {"n": 5}, {"n": 9}]


def _pipelines(port: int) -> dict:
    p: dict[str, tuple] = {}
    # Router: outputViewName is the view's label (the ids are output0 and output101, crossed with the table order); First match absent = every matching route
    routes = [_route("big", "$n > 4"), _route("all", "$n > 0")]
    p["router"] = _to_json({"g": _gen("g", NUMBERS), "r": _router("r", routes)}, _chain("g", "r"), ("r", "output0", "r_all.json"), ("r", "output101", "r_big.json"))
    p["router_first"] = _to_json({"g": _gen("g", NUMBERS), "r": _router("r", routes, True)}, _chain("g", "r"), ("r", "output0", "f_all.json"), ("r", "output101", "f_big.json"))
    # a disabled snap and what only it feeds do not run; the Union still has its other input
    off = _map("off", [("$n", _ex("$n * 100"))])
    off["property_map"]["settings"]["execution_mode"] = _lit("Disabled")
    p["disabled"] = _to_json({"g": _gen("g", NUMBERS), "off": off, "after": _map("after", [("$n", _ex("$n"))]), "u": _snap("u", "flow-union", "Union", {}, ins=("input0", "input1")),
                              "fz": _fmt("fz"), "wz": _writer("wz", "off_only.json")},
                             [("g", "output0", "off", "input0"), ("off", "output0", "after", "input0"), ("after", "output0", "fz", "input0"), ("fz", "output0", "wz", "input0"),
                              ("g", "output0", "u", "input0"), ("off", "output0", "u", "input1")], ("u", "output0", "union.json"))
    # Multi Join: a right field whose name the left has becomes <input view label>_<name>
    def join(iid, left, right):
        return _labelled(_snap(iid, "transform-multijoin", "Join " + iid, {"joinType": _lit("Inner"), "joinPaths": _rows(
            {"leftPath": _ex(left), "rightPath": _ex(right), "rightInputView": _lit("customers")})}, ins=("input0", "input101")), "input", {"input101": "customers"})
    a, b = [{"id": 1, "name": "order"}], [{"id": 1, "name": "Ann", "city": "Rome"}, {"id": 2, "name": "Bo", "city": "Oslo"}]
    p["join"] = _to_json({"a": _gen("a", a), "b": _gen("b", b), "j": join("j", "$id", "$id"), "k": join("k", "=1", "=1")},
                         [(s, "output0", d, v) for d in ("j", "k") for s, v in (("a", "input0"), ("b", "input101"))], ("j", "output0", "join.json"), ("k", "output0", "cross.json"))
    gate = _labelled(_snap("t", "flow-gate", "Gate", {}, ins=("input0", "input1")), "input", {"input0": "orders", "input1": "people"})
    p["gate"] = _to_json({"a": _gen("a", a), "b": _gen("b", b[1:]), "t": gate}, [("a", "output0", "t", "input0"), ("b", "output0", "t", "input1")], ("t", "output0", "gate.json"))
    # Conditional: the first true row stops the table for every target; the default only when no row is true
    def cond(iid, every):
        return _snap(iid, "transform-conditional", "Cond " + iid, {"evaluateAll": _lit(every), "conditionalTable": _rows(
            {"conditionalExpression": _ex("$n > 8"), "targetPath": _lit("$a"), "returnValue": _ex('"high"')},
            {"conditionalExpression": _ex("$n > 4"), "targetPath": _lit("$b"), "returnValue": _ex('"mid"')}),
            "defaultValueTable": {"value": {"defaultValue": _ex('"none"'), "defaultValuePath": _lit("$b")}}}, ins=("input0",))
    p["cond"] = _to_json({"g": _gen("g", NUMBERS), "c": cond("c", False), "e": cond("e", True)}, _chain("g", "c") + _chain("g", "e"),
                         ("c", "output0", "cond.json"), ("e", "output0", "cond_all.json"))
    # numbers keep their text through JSON, a Mapper and a CSV; the JSON file is one compact line with no newline at the end
    prices = _gen("g", [])
    prices["property_map"]["settings"]["editable_content"] = _lit('## a comment new snaps start with\n[{"p": 62.0, "q": 1.10, "big": 12345678901234567890, "s": "é", "z": null, "l": [1, 2.50]}]')
    p["numbers"] = _to_json({"g": prices, "m": _map("m", [("$p", _ex("$p")), ("$q", _ex("$q")), ("$z", _ex("$z")), ("$t", _ex('"p=" + $p + "," + $z')), ("$l", _ex("$l"))]),
                             "c": _csvfmt("c"), "w": _writer("w", "numbers.csv")}, _chain("g", "m", "c", "w"), ("g", "output0", "numbers.json"))
    # JSON Splitter: a list of texts and numbers
    p["split"] = _to_json({"g": _gen("g", [{"id": 7, "note": None, "tags": ["x", 2]}]),
                           "s": _snap("s", "transform-jsonsplitter", "Split", {"path": _lit("$tags[*]"), "includePaths": _rows(*[{"includePath": {"value": x}} for x in ("$id", "$note")])},
                                      ins=("input0",))}, _chain("g", "s"), ("s", "output0", "split.json"))
    # no documents: JSON writes [], CSV writes nothing unless the writer's writeEmptyFile is on
    none = _snap("n", "flow-filter", "None", {"filterExpression": _ex("$n > 99")}, ins=("input0",))
    empty_on = _writer("w2", "empty_on.csv")
    empty_on["property_map"]["settings"]["writeEmptyFile"] = _lit(True)
    quiet = _fmt("q")
    quiet["property_map"]["settings"] = {**quiet["property_map"]["settings"], "ignoreEmptyStream": _lit(True)}
    p["empty"] = _to_json({"g": _gen("g", NUMBERS), "n": none, "c": _csvfmt("c"), "w1": _writer("w1", "empty_off.csv"), "w2": empty_on, "q": quiet, "w3": _writer("w3", "quiet.json")},
                          _chain("g", "n", "c", "w1") + _chain("c", "w2") + _chain("n", "q", "w3"), ("n", "output0", "empty.json"))
    # null: not greater than a number; "null" when joined with text
    p["nulls"] = _to_json({"g": _gen("g", [{"n": None}, {"n": 9}]), "k": _snap("k", "flow-filter", "Keep", {"filterExpression": _ex("$n > 5")}, ins=("input0",)),
                           "m": _map("m", [("$t", _ex('"n:" + $n'))])}, _chain("g", "k") + _chain("g", "m"), ("k", "output0", "null_cmp.json"), ("m", "output0", "null_text.json"))
    # a statement with no result set, and an insert, give the input back under original
    db = ("DB", "com-snaplogic-snaps-jdbc-jdbcdatabaseaccount")
    p["sql"] = _to_json({"g": _gen("g", [{"id": 1}, {"id": 2}]),
                         "e": _with_account(_snap("e", "jdbc-execute", "Create", {"sqlStatement": _ex('"CREATE TABLE IF NOT EXISTS t" + $id + " (id int)"')}, ins=("input0",)), *db),
                         "m": _map("m", [("$id", _ex("$original.id"))]),
                         "i": _with_account(_snap("i", "jdbc-insert", "Insert", {"tableName": _lit("t1")}, ins=("input0",)), *db)}, _chain("g", "e", "m", "i"), ("i", "output0", "sql.json"))
    # a child pipeline's documents come back with the parent's document under original; its second view is linked, so only the open one comes back
    p["parent"] = _to_json({"g": _gen("g", [{"d": 1}, {"d": 2}]), "pe": _snap("pe", "flow-pipeexec", "Run child", {"pipeline": _lit("kid"), "params": _rows()}, ins=("input0",))},
                           _chain("g", "pe"), ("pe", "output0", "parent.json"))
    p["kid"] = ({"m": _map("m", [("$x", _ex("$d"))]), "r": _router("r", [_route("all", "$x < 2"), _route("big", "$x > 1")]), "f": _fmt("f"), "w": _writer("w", "kid.json")},
                _chain("m", "r") + _chain("r", "f", "w"))
    # Mapper: $ as a target, an empty target (removes the field), $a.* and a mapping root
    p["mapper"] = _to_json({"g": _gen("g", [{"a": {"x": 1, "y": 2}, "k": 3, "items": [{"v": 1}, {"v": 2}]}]),
                            "m1": _map("m1", [("$old", _ex("$k")), ("$", _ex("$a")), ("$k", _ex("$k"))]), "m2": _map("m2", [("", _ex("$a.x")), (None, _ex("$items"))], True),
                            "m3": _map("m3", [("$c.*", _ex("$a")), ({"value": "$c.z", "expression": True}, _ex("$k"))]), "m4": _map("m4", [("$w", _ex('"v" + $v'))], True, "$items[*]")},
                           [x for m in ("m1", "m2", "m3", "m4") for x in _chain("g", m)], *[(m, "output0", m + ".json") for m in ("m1", "m2", "m3", "m4")])
    # JSON Generator with an input view: its documents once per input document
    again = _gen("h", [{"k": 1}])
    again["property_map"]["input"] = {"input0": {}}
    p["generator"] = _to_json({"g": _gen("g", [{"d": 1}, {"d": 2}]), "h": again}, _chain("g", "h"), ("h", "output0", "generator.json"))
    # Sort: global = the snap's own order. Codecs: base64 both ways
    p["sort"] = _to_json({"g": _gen("g", NUMBERS), "s": _snap("s", "transform-sort", "Sort", {"sortOrder": _lit("descending"), "sortPaths": _rows(
        {"sortPath": {"value": "$n"}, "sortOrderInd": {"value": "global"}})}, ins=("input0",))}, _chain("g", "s"), ("s", "output0", "sort.json"))
    p["codec"] = ({"g": _gen("g", [{"content": "aGk="}]), "d": _snap("d", "transform-documenttobinary", "Dec", {"codec": _lit("DECODE_BASE64")}, ins=("input0",)),
                   "w": _writer("w", "decoded.txt"), "e": _snap("e", "transform-documenttobinary", "Enc", {}, ins=("input0",)), "v": _writer("v", "encoded.txt")},
                  _chain("g", "d", "w") + _chain("g", "e", "v"))
    # Data Validator: lengths and patterns; the error view of any other snap gets nothing
    valid = _snap("v", "flow-datavalidator", "Valid", {"constraintMappings": _rows(*[{"sourcePath": {"value": "$c"}, "constraint": {"value": k}, "constraintValue": {"value": x}}
                                                                                 for k, x in (("Required", "false"), ("MinLength", "2"), ("Pattern", "^[a-z]+$"))])}, ins=("input0",))
    valid["property_map"]["error"]["error_behavior"] = _lit("continue")
    p["valid"] = _to_json({"g": _gen("g", [{"c": "ok"}, {"c": "x"}, {"c": "UP"}, {}]), "v": valid, "m": _map("m", [("$c", _ex("$c"))])}, _chain("g", "v", "m"),
                          ("m", "output0", "valid.json"), ("v", "error0", "invalid.json"), ("m", "error0", "map_errors.json"))
    # HTTP Client: the wrapper with Extract entity off, the body's elements with it on
    def http(iid, extract):
        return _snap(iid, "apisuite-httpclient", "Get " + iid, {"httpMethod": _lit("GET"), "uri": _lit(f"http://127.0.0.1:{port}/prices"), "clientProperties": {"value": {
            "outputProps": {"value": {"extractEntity": {"value": extract}, "extractEntityPath": {"value": "$.entity"}}}}}})
    p["http"] = _to_json({"on": http("on", True), "off": http("off", False), "c": _csvfmt("c"), "w": _writer("w", "http.csv"), "m": _map("m", [("$first", _ex("$entity[0].v"))])},
                         _chain("on", "c", "w") + _chain("off", "m"), ("m", "output0", "http_wrapper.json"))
    # CSV Parser: the escape character, and spaces around unquoted values
    p["csv"] = _to_json({"r": _snap("r", "binary-simpleread", "Read", {"filePath": _lit("in.csv")}), "p": _snap("p", "transform-csvparser", "Parse", {"escapeChar": _lit("\\")}, ins=("input0",))},
                        _chain("r", "p"), ("p", "output0", "csv.json"))
    # started by tasks
    p["daily"] = _to_json({"g": _gen("g", [{"a": 1}]), "m": _map("m", [("$region", _ex("_region"))])}, _chain("g", "m"), ("m", "output0", "daily.json"))
    p["once"] = _to_json({"g": _gen("g", [{"a": 1}])}, [], ("g", "output0", "once.json"))
    p["triggered"] = _to_json({"g": _gen("g", [{"a": 1}])}, [], ("g", "output0", "triggered.json"))
    return p


def _task(name, pipeline, schedule, params=None, **extra):
    return {"job_name": name, "trigger_type": "ScheduleTrigger", "schedule": schedule,
            "parameters": {"pipeline_path": "/org/space/project/" + pipeline, "pipeline_parameters": params or {}, "enabled": True, **extra}}


def _cron(zone="US/Eastern", **cron):
    return {"start_date": "2026-01-05", "time_zone": zone, "repeat": {"by": "cron", "every": 1, "ends": {"when": "never"}, "blackout_dates": ["2026-12-25"], "cron": {
        "minute": "30", "hour": "6", "day": "*", "month": "*", "day_of_week": "mon-fri", **cron}}}


TOKEN = "not-a-real-token-0001"
TASKS = {"weekdays": _task("Weekday run", "daily", _cron(), {"region": "north", "extra": "x"}, llfeed_token=TOKEN, notification={"recipients": "a", "states": ["Failed"]}),
         "sundays": _task("Sunday run", "daily", _cron("UTC", day_of_week="sun", hour="8")),
         "once": _task("Once", "once", {"start_date": "2026-01-05", "start_time": "10:00:00", "time_zone": "UTC"}),
         "called": _task("Called", "triggered", {}, {"p": "1"}), "lost": _task("Lost", "nowhere", {})}

RUN = '''
import datetime, json, warnings
warnings.filterwarnings("ignore")
import dagster as dg
from snaplogic_project.definitions import defs
d = defs()
r = d.resolve_implicit_global_asset_job_def().execute_in_process(raise_on_error=False)
ticks = {}
repo = d.get_repository_def()
for s in repo.schedule_defs:
    ctx = dg.build_schedule_context(repository_def=repo, scheduled_execution_time=datetime.datetime(2026, 3, 2, 12, tzinfo=datetime.timezone.utc))
    ticks[s.name] = [s.cron_schedule, s.execution_timezone, [q.run_config for q in s.evaluate_tick(ctx).run_requests]]
print("RESULT" + json.dumps({"fail": {e.step_key: str(e.event_specific_data)[-1500:] for e in r.all_events if e.is_step_failure}, "ticks": ticks}, default=str))
'''


class _Prices(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'[{"v": 62.0}, {"v": 1.50}]'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("slim")
    server = HTTPServer(("127.0.0.1", 0), _Prices)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        paths = []
        for name, (snaps, links) in _pipelines(server.server_port).items():
            paths.append(tmp / f"{name}.slp")
            paths[-1].write_text(json.dumps(_slp(snaps, links, [("region", "all")] if name == "daily" else ())), encoding="utf-8")
        for name, task in TASKS.items():
            paths.append(tmp / f"{name}.slt")
            paths[-1].write_text(json.dumps(task), encoding="utf-8")
        out = tmp / "out"
        proj = convert_files(paths, out)
        files = tmp / "files"
        files.mkdir()
        (files / "in.csv").write_bytes(b'a,b,c\n x , y,\\"q\\,r\n" x ",1.10\n')
        yield SimpleNamespace(tmp=tmp, out=out, proj=proj, files=files, by={r.slug: r for r in proj.pipelines}, defs=out / "src/snaplogic_project/defs", ran=None)
    finally:
        server.shutdown()


@pytest.fixture(scope="module")
def ran(project):
    (project.tmp / "home").mkdir()
    env = {**os.environ, "PYTHONPATH": str(project.out / "src"), "SNAPLOGIC_FILE_ROOT": str(project.files), "DAGSTER_HOME": str(project.tmp / "home"),
           "SL_SQL_DB_URL": "sqlite:///" + (project.tmp / "db.sqlite").as_posix(), "NO_PROXY": "127.0.0.1"}
    p = subprocess.run([str(REG_PY), "-c", RUN], capture_output=True, text=True, env=env, cwd=project.tmp, timeout=600, encoding="utf-8")
    assert p.returncode == 0, p.stderr[-3000:]
    r = json.loads(p.stdout.split("RESULT", 1)[1])
    # the one failure expected: the pipeline whose Data Validator rejected documents fails its blocking check, after its files are written
    assert list(r["fail"]) == ["valid.valid_done"], r["fail"]

    def read(name):
        return json.loads((project.files / name).read_text(encoding="utf-8"))
    return SimpleNamespace(read=read, files=project.files, ticks=r["ticks"])


@needs_dagster
def test_router_writes_to_the_view_with_the_routes_label(ran):
    assert ran.read("r_all.json") == NUMBERS and ran.read("r_big.json") == NUMBERS[1:]          # First match is off by default: 5 and 9 go to both
    assert ran.read("f_big.json") == NUMBERS[1:] and ran.read("f_all.json") == NUMBERS[:1]


def test_router_labels_that_match_nothing(tmp_path):
    def convert(name, routes, **kw):
        snaps, links = _to_json({"g": _gen("g", NUMBERS), "r": _router("r", routes, **kw)}, _chain("g", "r"), ("r", "output0", "a.json"), ("r", "output101", "b.json"))
        (tmp_path / f"{name}.slp").write_text(json.dumps(_slp(snaps, links)), encoding="utf-8")
        out = tmp_path / name
        o = next(o for o in convert_files([tmp_path / f"{name}.slp"], out).pipelines[0].outcomes if o.label == "Router r")
        return o, (out / f"src/snaplogic_project/defs/{name}/{name}.py").read_text(encoding="utf-8")
    o, src = convert("renamed", [_route("one", "$n > 4"), _route("two", "$n > 0")])
    assert o.status != STUB and any("in table order" in t for t in o.todos)                     # as many lost names as free views: by position, and said
    assert src.index("OUTS_['output0']") < src.index("OUTS_['output101']")
    o, _ = convert("lost", [_route("one", "$n > 4"), _route("two", "$n > 0"), _route("three", "$n > 1")])
    assert o.status == STUB
    o, _ = convert("spread", [_route("all", ""), _route("big", "")])                            # no expression anywhere: SnapLogic spreads the documents
    assert o.status == STUB


@needs_dagster
def test_disabled_snaps_do_not_run(project, ran):
    r = project.by["disabled"]
    assert {d["id"] for d in r.dropped} == {"off", "after", "fz", "wz"} and {o.instance_id for o in r.outcomes} == {"g", "u", "fx0", "wx0"}
    assert ran.read("union.json") == NUMBERS and not (ran.files / "off_only.json").exists()
    assert [d["reason"] for d in r.dropped if d["id"] == "off"] == ["disabled in SnapLogic"]
    deferred = (project.out / "DEFERRED.md").read_text(encoding="utf-8")
    assert "| disabled | Map off | transform-datatransform | dropped |" in deferred
    assert json.loads((project.out / "coverage.json").read_text(encoding="utf-8"))["total"]["dropped_snaps"] == 4


def test_a_pipeline_with_only_disabled_snaps_is_skipped_and_the_spec_says_dropped(tmp_path):
    from snaplogic_to_dagster.rewrite.spec import build_specs
    g = _gen("g", NUMBERS)
    g["property_map"]["settings"]["execution_mode"] = _lit("Disabled")
    (tmp_path / "all_off.slp").write_text(json.dumps(_slp({"g": g, "f": _fmt("f")}, _chain("g", "f"))), encoding="utf-8")
    (tmp_path / "some_off.slp").write_text(json.dumps(_slp({"g": g, "h": _gen("h", NUMBERS)}, [])), encoding="utf-8")
    proj = convert_files([tmp_path / "all_off.slp"], tmp_path / "out")
    assert not proj.pipelines and "disabled" in proj.skipped[0]["reason"]
    specs, _ = build_specs([tmp_path / "some_off.slp"])
    s = {x["id"]: x["converter"]["status"] for x in specs["some_off"]["snaps"]}
    assert s["g"] == "dropped" and s["h"] == "native"


@needs_dagster
def test_multi_join_renames_a_clash_and_crosses_on_a_constant(ran):
    assert ran.read("join.json") == [{"id": 1, "name": "order", "customers_id": 1, "customers_name": "Ann", "city": "Rome"}]
    assert [d["customers_name"] for d in ran.read("cross.json")] == ["Ann", "Bo"]


@needs_dagster
def test_gate_is_keyed_by_input_view_label(ran):
    assert ran.read("gate.json") == [{"orders": [{"id": 1, "name": "order"}], "people": [{"id": 2, "name": "Bo", "city": "Oslo"}]}]


@needs_dagster
def test_conditional_stops_at_the_first_true_row(ran):
    assert ran.read("cond.json") == [{"n": 1, "b": "none"}, {"n": 5, "b": "mid"}, {"n": 9, "a": "high"}]
    assert ran.read("cond_all.json") == [{"n": 1, "b": "none"}, {"n": 5, "b": "mid"}, {"n": 9, "a": "high", "b": "mid"}]


@needs_dagster
def test_numbers_keep_their_text_and_json_is_compact(ran):
    assert (ran.files / "numbers.csv").read_bytes() == b'p,q,z,t,l\n62.0,1.10,,"p=62.0,null","[1,2.5]"\n'
    assert (ran.files / "numbers.json").read_bytes() == '[{"p":62.0,"q":1.1,"big":12345678901234567890,"s":"é","z":null,"l":[1,2.5]}]'.encode("utf-8")


def test_pretty_json_puts_a_space_on_both_sides_of_the_colon():
    assert sl.json_format([{"a": 1}], False, False, True)[0].data == b'[\n  {\n    "a" : 1\n  }\n]'


@needs_dagster
def test_splitter_wraps_texts_and_numbers(ran):
    assert ran.read("split.json") == [{"splitValue": "x", "id": 7}, {"splitValue": 2, "id": 7}]          # the null include path is left out


def test_splitter_can_keep_nulls_and_leave_the_list_out():
    doc = {"n": None, "o": {"k": 1, "l": [{"v": 1}]}}
    assert sl.split([doc], ["o", "l"], [("n", ["n"]), ("o", ["o"])], False, show_null=True, exclude=True) == [{"v": 1, "n": None, "o": {"k": 1}}]


@needs_dagster
def test_files_for_empty_streams(ran):
    assert (ran.files / "empty.json").read_bytes() == b"[]"
    assert not (ran.files / "empty_off.csv").exists() and (ran.files / "empty_on.csv").read_bytes() == b"" and not (ran.files / "quiet.json").exists()


@needs_dagster
def test_null_in_comparisons_and_text(ran):
    assert ran.read("null_cmp.json") == [{"n": 9}] and ran.read("null_text.json") == [{"t": "n:null"}, {"t": "n:9"}]


def test_null_comparison_fails_where_the_two_readings_differ():
    assert sl.gt(None, 5) is False and sl.lt(5, None) is False
    with pytest.raises(sl.SnapLogicCaveat):
        sl.lt(None, 5)


@needs_dagster
def test_statements_and_inserts_give_the_input_back(ran):
    assert ran.read("sql.json") == [{"original": {"id": 1}}, {"original": {"id": 2}}]


@needs_dagster
def test_child_documents_carry_the_parents_document(ran):
    assert ran.read("parent.json") == [{"x": 2, "original": {"d": 2}}]            # the kid's open view only gets 2; its linked view went to the kid's own file


@needs_dagster
def test_mapper_target_forms(ran):
    assert ran.read("m1.json") == [{"x": 1, "y": 2, "k": 3}]
    assert ran.read("m2.json") == [{"a": {"y": 2}, "k": 3}]
    assert ran.read("m3.json") == [{"c": {"x": 1, "y": 2, "z": 3}}]
    assert ran.read("m4.json") == [{"a": {"x": 1, "y": 2}, "k": 3, "items": [{"v": 1, "w": "v1"}, {"v": 2, "w": "v2"}]}]


@needs_dagster
def test_generator_with_an_input_view(ran):
    assert ran.read("generator.json") == [{"k": 1, "original": {"d": 1}}, {"k": 1, "original": {"d": 2}}]


@pytest.mark.parametrize("content,stub", [('{"a": "$name"}', True), ('{"a": "$other"}', False), ('#if(true)\n{"a": 1}\n#end', True), ('## only a comment\n{"a": 1}', False)])
def test_generator_templates_are_loud(tmp_path, content, stub):
    g = _gen("g", [])
    g["property_map"]["settings"]["editable_content"] = _lit(content)
    (tmp_path / "t.slp").write_text(json.dumps(_slp({"g": g}, [], [("name", "x")])), encoding="utf-8")
    assert (convert_files([tmp_path / "t.slp"], tmp_path / "out").pipelines[0].outcomes[0].status == STUB) is stub


@needs_dagster
def test_sort_global_codecs_and_csv_parser(ran):
    assert ran.read("sort.json") == NUMBERS[::-1]
    assert (ran.files / "decoded.txt").read_bytes() == b"hi" and (ran.files / "encoded.txt").read_bytes() == b"YUdrPQ=="       # no codec: ENCODE_BASE64
    assert ran.read("csv.json") == [{"a": "x", "b": "y", "c": '"q,r'}, {"a": " x ", "b": "1.10", "c": None}]


def test_a_csv_row_with_more_values_than_the_header_fails():
    with pytest.raises(ValueError, match="3 values for 2 columns"):
        sl.csv_parse([sl.Blob(b"a,b\n1,2,3\n")], ",", '"', True, 0, None)


@needs_dagster
def test_validator_constraints_and_error_views(ran):
    assert ran.read("valid.json") == [{"c": "ok"}]
    assert [d["original"] for d in ran.read("invalid.json")] == [{"c": "x"}, {"c": "UP"}, {}]
    assert ran.read("map_errors.json") == []                                      # not a copy of the output


@needs_dagster
def test_http_extract_entity(ran):
    assert (ran.files / "http.csv").read_bytes() == b"v\n62.0\n1.50\n"
    assert ran.read("http_wrapper.json") == [{"first": 62.0}]


def _yaml(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))["attributes"]


def test_schedules_come_from_the_task_files(project):
    a = _yaml(project.defs / "daily/schedule_weekday_run/defs.yaml")
    assert a["cron_expression"] == "30 6 * * mon-fri" and a["execution_timezone"] == "America/New_York" and a["default_status"] == "STOPPED"
    assert a["run_config"] == {"resources": {"sl_params_daily": {"config": {"region": "north"}}}}
    assert _yaml(project.defs / "daily/schedule_sunday_run/defs.yaml")["cron_expression"] == "30 8 * * sun"
    said = "\n".join(project.by["daily"].warnings)
    assert "2026-12-25" in said and "does not declare, not passed on: extra" in said and "bearer token" in said and "notifications (Failed)" in said
    # runs once, or is called by URL: a finding, and no made-up schedule
    for slug, why in (("once", "runs once"), ("triggered", "triggered or Ultra")):
        assert not list((project.defs / slug).glob("schedule*")) and any(why in w for w in project.by[slug].warnings)
    assert any("'Lost'" in n for n in project.proj.task_notes)
    # a pipeline no task file names keeps the placeholder
    assert "PLACEHOLDER" in _yaml(project.defs / "join/schedule/defs.yaml")["description"]
    assert not [f for f in project.out.rglob("*") if f.is_file() and TOKEN in f.read_text(encoding="utf-8")]         # the token is copied nowhere


@needs_dagster
def test_a_task_schedule_launches_with_its_parameters(ran):
    cron, zone, configs = ran.ticks["daily_schedule_weekday_run"]
    assert (cron, zone) == ("30 6 * * mon-fri", "America/New_York")
    assert configs == [{"resources": {"sl_params_daily": {"config": {"region": "north"}}}}]


def test_a_date_partitioned_pipeline_keeps_its_partition_on_a_task_schedule(tmp_path):
    (tmp_path / "part.slp").write_text(json.dumps(_slp({"g": _gen("g", NUMBERS)}, [], [("run_date", "2026-01-01")])), encoding="utf-8")
    for name, cron in (("ok", {"day_of_week": "*"}), ("weekly", {"day_of_week": "mon"})):
        (tmp_path / f"{name}.slt").write_text(json.dumps(_task(name, "part", _cron("UTC", **cron), {"run_date": "2026-05-05"})), encoding="utf-8")
    r = convert_files(sorted(tmp_path.glob("*.sl?")), tmp_path / "out").pipelines[0]
    a = _yaml(tmp_path / "out/src/snaplogic_project/defs/part/schedule_ok/defs.yaml")
    assert a["partition_type"] == "daily" and "run_config" not in a and "execution_timezone" not in a
    assert [s["task"] for s in r.schedules] == ["ok"] and any("daily partitions" in w for w in r.warnings)
