"""The scorer reads the three shapes the slim skill recommends: ops inside graph-backed assets (each task judged by its op's STEP and compared on the op's output), jobs of ops with no asset (a DAG that
persists nothing), and header accounting split over several files (module docstrings, leading `#` comment blocks, defs.yaml comment blocks). The pure tests use synthetic run results in the formats
`run_airflow.py` and `run_dagster.py` write; the end-to-end tests run small projects through `run_dagster.py` (needs dagster, no Airflow)."""
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "parity"))
import behavior_compare as B  # noqa: E402
import rewrite_project as RPJ  # noqa: E402


def task(tid, up=(), down=(), op="PythonOperator", reads=()):
    return {"task_id": tid, "operator": op, "upstream": list(up), "downstream": list(down), "retries": 0, "trigger_rule": "all_success", "reads_value_from": list(reads)}


def spec(dag_id, tasks):
    return {"dag_id": dag_id, "connections": [], "variables": [], "schedule": {"kind": "manual", "cron": None, "timezone": None, "assets": None}, "tasks": tasks}


def af(states, xcom=None, state="success"):
    return {"state": state, "tasks": {t: {"state": s, "xcom": {"return_value": (xcom or {}).get(t)} if (xcom or {}).get(t) is not None else {}} for t, s in states.items()}, "observed": {}, "errors": [], "error": None}


# a graph_multi_asset `branch_assets`: op `decide` (two optional outputs) -> ops `path_a`, `path_b`; Airflow followed `path_a`
BR_SPEC = spec("br", [task("decide", down=("path_a", "path_b"), op="BranchPythonOperator"), task("path_a", up=("decide",)), task("path_b", up=("decide",))])
BR_HEADER = ("decide: replaced by op `decide` in `branch_assets`\n"
             "path_a: replaced by op `path_a` (asset `path_a`): skipped when not chosen\n"
             "path_b: replaced by op `path_b` (asset `path_b`): skipped when not chosen\n")
BR_OPS = {"branch_assets.decide": {"op": "decide", "asset_node": "branch_assets"}, "branch_assets.path_a": {"op": "path_a", "asset_node": "branch_assets"},
          "branch_assets.path_b": {"op": "path_b", "asset_node": "branch_assets"}}
BR_ASSETS = {"path_a": {"deps": [], "node": "branch_assets", "step": "branch_assets.path_a", "retry": [], "pool": []},
             "path_b": {"deps": [], "node": "branch_assets", "step": "branch_assets.path_b", "retry": [], "pool": []}}


def br_route(decide="success", a="success", b="skipped", decide_out='["path_a"]', b_up=("branch_assets.decide",)):
    steps = {"branch_assets.decide": {"state": decide, "outputs": {"path_a": decide_out} if decide == "success" else {}, "upstream": [], "errors": []},
             "branch_assets.path_a": {"state": a, "outputs": {"result": "null"} if a == "success" else {}, "upstream": ["branch_assets.decide"], "errors": []},
             "branch_assets.path_b": {"state": b, "outputs": {"result": "null"} if b == "success" else {}, "upstream": list(b_up), "errors": []}}
    assets = {"path_a": {"state": "success" if a == "success" else "skipped", "value": "null"}, "path_b": {"state": "success" if b == "success" else "skipped", "value": None}}
    return {"state": "success", "assets": assets, "steps": steps, "observed": {}, "structure": {"jobs": ["br"], "schedules": [], "sensors": [], "assets": BR_ASSETS, "ops": BR_OPS}}


# ---- fix 1: ops inside graph-backed assets --------------------------------------------------------------------------------------------------------------
def test_header_maps_a_task_to_its_op_inside_a_graph_asset():
    tm = B.parse_header(BR_HEADER, ["decide", "path_a", "path_b"], sorted(BR_ASSETS), {k: v["node"] for k, v in BR_ASSETS.items()}, BR_OPS)
    assert tm["decide"]["op"] == "branch_assets.decide" and tm["decide"]["mode"] == "replaced"
    assert tm["path_a"] == {"mode": "replaced", "asset": "path_a", "op": "branch_assets.path_a"}
    # without ops (a converter task map, an older run result) the shape is unchanged: no `op` key
    assert B.parse_header("a: replaced by asset `d/alpha`.\n", ["a"], ["d/alpha"], {}) == {"a": {"mode": "replaced", "asset": "d/alpha"}}


def test_an_op_named_in_two_graph_assets_is_the_one_inside_the_asset_the_line_names():
    ops = {"g1.load": {"op": "load", "asset_node": "g1"}, "g2.load": {"op": "load", "asset_node": "g2"}}
    tm = B.parse_header("t: replaced by op `load` in asset `two`\n", ["t"], ["one", "two"], {"one": "g1", "two": "g2"}, ops)
    assert tm["t"]["op"] == "g2.load" and tm["t"]["asset"] == "two"


def test_branch_op_that_succeeded_is_judged_by_its_step_not_by_the_skipped_asset():
    tm = B.parse_header(BR_HEADER, ["decide", "path_a", "path_b"], sorted(BR_ASSETS), {k: v["node"] for k, v in BR_ASSETS.items()}, BR_OPS)
    a = af({"decide": "success", "path_a": "success", "path_b": "skipped"}, {"decide": '["path_a"]'})
    r = B.compare(BR_SPEC, a, a, br_route(), tm, "rewrite")
    assert r["dimensions"]["tasks"]["verdict"] == B.MATCH and r["dimensions"]["tasks"]["compared"] == 3
    assert r["dimensions"]["values"]["verdict"] == B.MATCH                            # the branch op's own output (the followed ids), not an asset's value
    assert r["dimensions"]["dependencies"]["verdict"] == B.MATCH                      # path_b after decide: read from the op graph inside the asset
    assert r["rollup"]["verdict"] == "equivalent"


def test_a_real_branch_difference_inside_a_graph_asset_still_differs():
    tm = B.parse_header(BR_HEADER, ["decide", "path_a", "path_b"], sorted(BR_ASSETS), {k: v["node"] for k, v in BR_ASSETS.items()}, BR_OPS)
    a = af({"decide": "success", "path_a": "success", "path_b": "skipped"}, {"decide": '["path_a"]'})
    wrong = br_route(a="skipped", b="success", decide_out='["path_b"]')                # the route took the other branch
    r = B.compare(BR_SPEC, a, a, wrong, tm, "rewrite")
    diffs = {d["task"]: d for d in r["dimensions"]["tasks"]["evidence"]["differences"]}
    assert set(diffs) == {"path_a", "path_b"} and diffs["path_b"]["op"] == "branch_assets.path_b"
    assert r["dimensions"]["values"]["verdict"] == B.DIFFER and r["rollup"]["verdict"] == "different"
    failed = br_route(decide="failed", a="not_run", b="not_run")                       # the branch op failed: the ops below it never ran, read as upstream_failed
    assert B.step_states(failed)["branch_assets.path_a"] == "upstream_failed"
    r = B.compare(BR_SPEC, a, a, failed, tm, "rewrite")
    assert {d["task"] for d in r["dimensions"]["tasks"]["evidence"]["differences"]} == {"decide", "path_a"}


def test_lost_ordering_inside_a_graph_asset_is_reported_from_the_step_graph():
    tm = B.parse_header(BR_HEADER, ["decide", "path_a", "path_b"], sorted(BR_ASSETS), {k: v["node"] for k, v in BR_ASSETS.items()}, BR_OPS)
    a = af({"decide": "success", "path_a": "success", "path_b": "skipped"})
    r = B.compare(BR_SPEC, a, a, br_route(b_up=()), tm, "rewrite")
    assert r["dimensions"]["dependencies"]["verdict"] == B.DIFFER
    assert any("path_b after decide" in x for x in r["dimensions"]["dependencies"]["evidence"]["lost_ordering"])


def test_mapped_op_values_are_compared_per_language_not_against_the_one_asset_value():
    sp = spec("p", [task("greet_en"), task("greet_de"), task("show", up=("greet_en", "greet_de"), reads=("greet_en", "greet_de"))])
    a = af({"greet_en": "success", "greet_de": "success", "show": "success"}, {"greet_en": ['"Hello A"', '"Hello B"'], "greet_de": ['"Hallo A"', '"Hallo B"']})
    ops = {"g.greet_en": {"op": "greet_en", "asset_node": "g"}, "g.greet_de": {"op": "greet_de", "asset_node": "g"}, "g.show": {"op": "show", "asset_node": "g"}}
    steps = {"g.greet_en": {"state": "success", "outputs": {"result": '["Hello A", "Hello B"]'}, "upstream": [], "mapped": 2},
             "g.greet_de": {"state": "success", "outputs": {"result": '["Hallo A", "Hallo B"]'}, "upstream": [], "mapped": 2},
             "g.show": {"state": "success", "outputs": {"result": '["Hello A", "Hello B", "Hallo A", "Hallo B"]'}, "upstream": ["g.greet_en", "g.greet_de"]}}
    rt = {"state": "success", "assets": {"greetings": {"state": "success", "value": '["Hello A", "Hello B", "Hallo A", "Hallo B"]'}}, "steps": steps, "observed": {},
          "structure": {"jobs": ["p"], "schedules": [], "sensors": [], "assets": {"greetings": {"deps": [], "node": "g", "step": "g.show", "retry": [], "pool": []}}, "ops": ops}}
    hdr = "".join(f"{t}: replaced by op `{t}` in asset `greetings`\n" for t in ("greet_en", "greet_de", "show"))
    tm = B.parse_header(hdr, ["greet_en", "greet_de", "show"], ["greetings"], {"greetings": "g"}, ops)
    r = B.compare(sp, a, a, rt, tm, "rewrite")
    assert r["dimensions"]["values"]["verdict"] == B.MATCH and r["dimensions"]["values"]["compared"] == 2
    steps["g.greet_de"]["outputs"]["result"] = '["Hello A", "Hello B"]'               # the German op returns English greetings: a real difference
    r = B.compare(sp, a, a, rt, tm, "rewrite")
    assert r["dimensions"]["values"]["verdict"] == B.DIFFER and r["dimensions"]["values"]["evidence"]["differences"][0]["task"] == "greet_de"


# ---- fix 2: jobs of ops with no asset -------------------------------------------------------------------------------------------------------------------
def job_route(state="success"):
    return {"state": "success" if state == "success" else "failed", "assets": {}, "observed": {},
            "steps": {"print_hello": {"state": state, "outputs": {"result": "null"} if state == "success" else {}, "upstream": [], "errors": [] if state == "success" else ["ValueError: boom"]}},
            "structure": {"jobs": ["hello"], "schedules": [], "sensors": [], "assets": {}, "ops": {"print_hello": {"op": "print_hello", "asset_node": None, "job": "hello", "retry": [], "pool": []}}}}


def test_a_job_of_ops_is_judged_by_its_steps_through_the_header_or_the_op_name():
    sp = spec("hello", [task("print_hello")])
    a = af({"print_hello": "success"})
    tm = B.parse_header("print_hello: replaced by op `print_hello` in job `hello`\n", ["print_hello"], [], {}, job_route()["structure"]["ops"])
    assert tm["print_hello"]["op"] == "print_hello"
    assert B.compare(sp, a, a, job_route(), tm, "rewrite")["rollup"]["verdict"] == "equivalent"
    named = B.name_matched_ops({"print_hello": {"mode": None, "asset": None}}, job_route()["structure"]["ops"])   # no header line: an op named like the task
    assert named["print_hello"]["op"] == "print_hello" and named["print_hello"]["by"] == "name"
    r = B.compare(sp, a, a, job_route("failed"), tm, "rewrite")                       # the op failed where Airflow's task succeeded
    assert r["rollup"]["verdict"] == "different" and r["dimensions"]["tasks"]["verdict"] == B.DIFFER


def test_component_op_named_differently_resolves_through_the_header():
    ops = {"downstream1_on_any_op": {"op": "downstream1_on_any_op", "asset_node": None, "job": "downstream1_on_any"}}
    tm = B.parse_header("say_hello: replaced by op `downstream1_on_any_op` in job `downstream1_on_any`\n", ["say_hello"], ["dataset1"], {}, ops)
    assert tm["say_hello"]["op"] == "downstream1_on_any_op"


# ---- fix 3: header accounting merged over every file ----------------------------------------------------------------------------------------------------
def test_header_accounting_merges_docstrings_comment_blocks_and_defs_yaml():
    main = '"""Airflow DAG `d`.\n\nadd_one: replaced by op `added__process` in asset `added`\nsum_it: replaced by asset `total`\n"""\nimport dagster as dg\n'
    yaml_ = "# Airflow DAG `d`, task `add_one`\n# (`add_one.expand(x=[1, 2])`): replaced by op `added__process`\n# (the mapped XCom that `sum_it` reads)\ntype: x.Y\n"
    commented = "# Airflow DAG `d`.\n# wait: replaced by asset `waited`\n\nimport dagster as dg\n# not header: replaced by asset `nope`\nX = 1\n"
    src = {"defs/added/defs.yaml": yaml_, "defs/d.py": main, "defs/w.py": commented}
    doc, paths = B.header_accounting(src, ["add_one", "sum_it", "wait"])
    assert "wait: replaced by asset `waited`" in doc and "nope" not in doc and set(paths) == set(src)
    ops = {"added.added__process": {"op": "added__process", "asset_node": "added"}}
    tm = B.parse_header(doc, ["add_one", "sum_it", "wait"], ["added", "total", "waited"], {"added": "added", "total": "total", "waited": "waited"}, ops)
    assert tm["add_one"] == {"mode": "replaced", "asset": "added", "op": "added.added__process"}       # its own line in the main header, not the yaml's wrapped mention
    assert tm["sum_it"]["asset"] == "total" and tm["wait"]["asset"] == "waited"
    assert "wait: replaced by asset `waited`" in RPJ.doc_of_source("defs/w.py", commented)               # the gates read the same header
    route = {"structure": {"assets": {k: {"node": k} for k in ("added", "total", "waited")}, "ops": ops}}
    tm2, hdr = B.rewrite_taskmap(src, spec("d", [task("add_one"), task("sum_it"), task("wait")]), route)
    assert tm2 == tm and hdr.startswith("defs/d.py")                                  # the file naming the most tasks first


# ---- end to end through run_dagster.py ------------------------------------------------------------------------------------------------------------------
dagster = pytest.importorskip("dagster")


def project(tmp, name, body):
    p = tmp / name
    d = p / "src" / name / "defs"
    d.mkdir(parents=True)
    (p / "src" / name / "__init__.py").write_text("", encoding="utf-8")
    (d / "__init__.py").write_text("", encoding="utf-8")
    (d / "m.py").write_text(body, encoding="utf-8")
    (p / "src" / name / "definitions.py").write_text("from pathlib import Path\n\nfrom dagster import definitions, load_from_defs_folder\n\n\n@definitions\n"
                                                    "def defs():\n    return load_from_defs_folder(path_within_project=Path(__file__).parent)\n", encoding="utf-8")      # as create-dagster writes it
    (p / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n\n[tool.dg]\ndirectory_type = "project"\n\n[tool.dg.project]\nroot_module = "{name}"\n', encoding="utf-8")
    return p


GRAPH = '''"""decide: replaced by op `decide` in `branch_assets`
path_a: replaced by op `path_a` (asset `path_a`): skipped when not chosen
path_b: replaced by op `path_b` (asset `path_b`): skipped when not chosen
"""
import dagster as dg


@dg.op(out={"path_a": dg.Out(is_required=False), "path_b": dg.Out(is_required=False)})
def decide():
    yield dg.Output(["path_a"], output_name="path_a")


@dg.op
def path_a(_go) -> None:
    pass


@dg.op
def path_b(_go) -> None:
    pass


@dg.graph_multi_asset(outs={"path_a": dg.AssetOut(is_required=False), "path_b": dg.AssetOut(is_required=False)})
def branch_assets():
    a, b = decide()
    return {"path_a": path_a(a), "path_b": path_b(b)}


br = dg.define_asset_job("br", selection=[branch_assets])
'''

OPJOB = '''"""print_hello: replaced by op `print_hello` in job `hello`"""
import dagster as dg


@dg.op(name="print_hello")
def print_hello_op() -> None:
    print("Hello, World!")


@dg.job(name="hello")
def hello():
    print_hello_op()
'''


def test_run_dagster_records_each_op_step_of_a_graph_asset(tmp_path):
    import compare_behavior as CB
    p = project(tmp_path, "rw_br", GRAPH)
    rt = CB.run_rewrite(p, BR_SPEC, "br", None, python=sys.executable)
    assert rt["state"] == "success", rt
    assert {h: s["state"] for h, s in rt["steps"].items()} == {"branch_assets.decide": "success", "branch_assets.path_a": "success", "branch_assets.path_b": "skipped"}
    assert json.loads(rt["steps"]["branch_assets.decide"]["outputs"]["path_a"]) == ["path_a"]
    assert rt["steps"]["branch_assets.path_b"]["upstream"] == ["branch_assets.decide"] and "branch_assets.decide" in rt["structure"]["ops"]
    tm, _ = B.rewrite_taskmap(RPJ.sources(p), BR_SPEC, rt)
    a = af({"decide": "success", "path_a": "success", "path_b": "skipped"}, {"decide": '["path_a"]'})
    r = B.compare(BR_SPEC, a, a, rt, tm, "rewrite")
    assert r["dimensions"]["tasks"]["verdict"] == B.MATCH and r["dimensions"]["values"]["verdict"] == B.MATCH, r["dimensions"]


def test_run_dagster_runs_a_job_of_ops_with_no_asset_and_the_gates_accept_it(tmp_path):
    import accept_rewrite as A
    import compare_behavior as CB
    sp = spec("hello", [task("print_hello")])
    p = project(tmp_path, "rw_hello", OPJOB)
    rt = CB.run_rewrite(p, sp, "hello", None, python=sys.executable)
    assert rt.get("error") is None and rt["state"] == "success", rt
    assert rt["steps"]["print_hello"]["state"] == "success" and rt["structure"]["ops"]["print_hello"]["job"] == "hello"
    tm, _ = B.rewrite_taskmap(RPJ.sources(p), sp, rt)
    a = af({"print_hello": "success"})
    assert B.compare(sp, a, a, rt, tm, "rewrite")["rollup"]["verdict"] == "equivalent"
    summary = RPJ.defs_summary(p, "rw_hello", python=sys.executable)
    g = A.g_tasks(sp, RPJ.header_text(p, "rw_hello"), summary)
    assert g["passed"], g
    g = A.g_tests(sp, None, p)                                                         # the generated contract accepts a job of ops (no asset) named after the DAG
    assert g["passed"], g
