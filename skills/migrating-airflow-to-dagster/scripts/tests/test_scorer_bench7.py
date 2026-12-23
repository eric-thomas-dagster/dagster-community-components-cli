"""Five scorer fixes from the bench7slim run, each kept strict (a real difference still differs):

1. a step that ends success, produces none of its outputs and DECLARES its Airflow state with an `airflow/state` marker (log line, or the metadata of the state outputs the library's `task_graph_job`
   yields) is compared as that state: a match is a declared difference (`equivalent-with-differences`), a contradicting marker differs, a marker on a step that produced its value is ignored;
2. a baseline whose failing task fails inside Airflow itself (innermost traceback frame in site-packages/airflow, no frame of the DAG's own code) is an Airflow framework failure: `baseline-failed`, and the
   generated test does not require the rewrite to reproduce it;
3. a string the source DAG wraps in `literal(...)` is exempt from the unrendered-Jinja lint (that exact string only);
4. a package the source DAG installs only inside a task's virtualenv may be missing from the rewrite's environment (that package only);
5. the calls comparison reads the DAG file's own path and the rewrite module's path as `<dag_file>` (a path normalisation only: a template difference still differs).
The pure tests use synthetic run results in the formats `run_airflow.py` and `run_dagster.py` write; the end-to-end test runs a small project through `run_dagster.py` (needs dagster, no Airflow)."""
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "parity"))
import accept_rewrite as A  # noqa: E402
import behavior_compare as B  # noqa: E402
import compare_behavior as CB  # noqa: E402
import trace_compare as TC  # noqa: E402


def task(tid, up=(), down=(), op="BashOperator"):
    return {"task_id": tid, "operator": op, "upstream": list(up), "downstream": list(down), "retries": 0, "trigger_rule": "all_success", "reads_value_from": []}


def spec(dag_id, tasks):
    return {"dag_id": dag_id, "connections": [], "variables": [], "schedule": {"kind": "manual", "cron": None, "timezone": None, "assets": None}, "tasks": tasks}


def af(states, state="success", errors=()):
    return {"state": state, "tasks": {t: {"state": s, "xcom": {}} for t, s in states.items()}, "observed": {}, "errors": list(errors), "error": None}


# ---- fix 1: a declared skip marker ---------------------------------------------------------------------------------------------------------------------
SK_SPEC = spec("sk", [task("run_me", down=("this_will_skip",)), task("this_will_skip", up=("run_me",))])
SK_OPS = {"run_me": {"op": "run_me", "asset_node": None, "job": "sk"}, "this_will_skip": {"op": "this_will_skip", "asset_node": None, "job": "sk"}}
SK_TM = {"run_me": {"mode": "replaced", "asset": None, "op": "run_me"}, "this_will_skip": {"mode": "replaced", "asset": None, "op": "this_will_skip"}}


def sk_route(skip_step):
    return {"state": "success", "assets": {}, "observed": {}, "structure": {"jobs": ["sk"], "schedules": [], "sensors": [], "assets": {}, "ops": SK_OPS},
            "steps": {"run_me": {"state": "success", "outputs": {"result": '"hi"'}, "upstream": [], "errors": []}, "this_will_skip": {"upstream": ["run_me"], "errors": [], **skip_step}}}


def test_a_step_that_logs_airflow_state_skipped_and_yields_nothing_is_a_declared_skip():
    a = af({"run_me": "success", "this_will_skip": "skipped"})
    step = {"state": "success", "outputs": {}, "state_markers": {"metadata": {}, "log": ["skipped"]}}
    assert B.declared_state(step) == "skipped"
    r = B.compare(SK_SPEC, a, a, sk_route(step), SK_TM, "rewrite")
    t = r["dimensions"]["tasks"]
    assert t["verdict"] == B.MATCH and t["declared"] == 1
    assert t["evidence"]["declared_differences"][0]["task"] == "this_will_skip" and "declared via airflow/state marker" in t["evidence"]["declared_differences"][0]["why"]
    assert r["rollup"]["verdict"] == "equivalent-with-differences" and "declared via airflow/state marker" in r["rollup"]["why"]


def test_a_marker_that_contradicts_airflow_differs_and_no_marker_still_differs():
    a = af({"run_me": "success", "this_will_skip": "skipped"})
    wrong = {"state": "success", "outputs": {}, "state_markers": {"metadata": {}, "log": ["upstream_failed"]}}
    r = B.compare(SK_SPEC, a, a, sk_route(wrong), SK_TM, "rewrite")
    d = r["dimensions"]["tasks"]["evidence"]["differences"]
    assert r["rollup"]["verdict"] == "different" and d[0]["task"] == "this_will_skip" and "contradicts Airflow" in d[0]["route"]
    bare = {"state": "success", "outputs": {}}                                       # the step ends success and says nothing: as before, Airflow skipped vs route success
    r = B.compare(SK_SPEC, a, a, sk_route(bare), SK_TM, "rewrite")
    assert r["rollup"]["verdict"] == "different" and r["dimensions"]["tasks"]["evidence"]["differences"][0]["route"] == "success"


def test_a_marker_on_a_step_that_produced_its_value_or_an_ambiguous_marker_is_ignored():
    assert B.declared_state({"state": "success", "outputs": {"result": '"x"'}, "state_markers": {"metadata": {}, "log": ["skipped"]}}) is None
    assert B.declared_state({"state": "success", "outputs": {}, "state_markers": {"metadata": {}, "log": ["skipped", "failed"]}}) is None
    assert B.declared_state({"state": "success", "outputs": {}, "state_markers": {"metadata": {}, "log": ["success"]}}) is None
    assert B.declared_state({"state": "failed", "outputs": {}, "state_markers": {"metadata": {}, "log": ["skipped"]}}) is None
    # one output carries the marker, the value output does not: not a state record
    assert B.declared_state({"state": "success", "outputs": {"result": '"x"', "state": "null"}, "state_markers": {"metadata": {"state": "skipped"}, "log": []}}) is None
    a = af({"run_me": "success", "this_will_skip": "skipped"})
    produced = {"state": "success", "outputs": {"result": '"x"'}, "state_markers": {"metadata": {}, "log": ["skipped"]}}
    assert B.compare(SK_SPEC, a, a, sk_route(produced), SK_TM, "rewrite")["rollup"]["verdict"] == "different"


def test_task_graph_job_state_outputs_declare_skipped_and_upstream_failed():
    # default mode: a skipped step yields only its `state` output with airflow/state metadata; mixed mode: a step that did not run yields its outcome envelope with the decision as airflow/state
    assert B.declared_state({"state": "success", "outputs": {"state": "null"}, "state_markers": {"metadata": {"state": "skipped"}, "log": []}}) == "skipped"
    env = {"state": "success", "outputs": {"result": '{"state": "upstream_failed", "value": null}'}, "state_markers": {"metadata": {"result": "upstream_failed"}, "log": []}}
    assert B.declared_state(env) == "upstream_failed"
    a = af({"run_me": "failed", "this_will_skip": "upstream_failed"}, state="failed")
    rt = sk_route(env)
    rt["state"] = "failed"
    rt["steps"]["run_me"] = {"state": "failed", "outputs": {}, "upstream": [], "errors": ["Failure: boom"]}
    r = B.compare(SK_SPEC, a, a, rt, SK_TM, "rewrite")
    assert r["dimensions"]["tasks"]["verdict"] == B.MATCH and r["dimensions"]["failure"]["verdict"] == B.MATCH     # the declared upstream_failed is the failure behaviour's upstream_failed too
    assert r["rollup"]["verdict"] == "matches-baseline-failure" and "declared via airflow/state marker" in r["rollup"]["why"]     # Airflow's run fails by design: the route fails the same way


def test_task_states_gate_passes_a_declared_state_and_says_so(monkeypatch, tmp_path):
    a = af({"run_me": "success", "this_will_skip": "skipped"})
    (tmp_path / "airflow1.json").write_text(json.dumps(a), encoding="utf-8")
    step = {"state": "success", "outputs": {}, "state_markers": {"metadata": {}, "log": ["skipped"]}}
    res = B.compare(SK_SPEC, a, a, sk_route(step), SK_TM, "rewrite")
    res["route_error"] = None
    monkeypatch.setattr(CB, "compare_project", lambda *a_, **k: res)
    g = A.g_states(SK_SPEC, Path("."), tmp_path, None, "")
    assert g["passed"] and "declared via airflow/state marker" in g["detail"] and "`this_will_skip` skipped" in g["detail"]


# ---- fix 2: a failure inside Airflow itself ------------------------------------------------------------------------------------------------------------
SITE = "/root/bench/venvs/af210/lib/python3.12/site-packages"
LITERAL_TB = f'''[2026-12-22 10:00:00] ERROR - Task failed with exception
Traceback (most recent call last):
  File "{SITE}/airflow/models/taskinstance.py", line 768, in _execute_task
    result = _execute_callable(context=context, **execute_callable_kwargs)
  File "{SITE}/airflow/models/baseoperator.py", line 424, in wrapper
    return func(self, *args, **kwargs)
  File "{SITE}/airflow/operators/bash.py", line 254, in execute
    if self._is_inline_command(bash_command=self.bash_command):
  File "{SITE}/airflow/operators/bash.py", line 313, in _is_inline_command
    return not bash_command.endswith(self.template_ext)
AttributeError: 'LiteralValue' object has no attribute 'endswith'
'''
OWN_TB = f'''Traceback (most recent call last):
  File "{SITE}/airflow/models/taskinstance.py", line 768, in _execute_task
    result = _execute_callable(context=context, **execute_callable_kwargs)
  File "{SITE}/airflow/operators/python.py", line 240, in execute
    return_value = self.execute_callable()
  File "/root/bench/work/repos/apache_airflow/dags/my_dag.py", line 12, in load
    return context["ti"].xcom_pull(task_ids=7)
  File "{SITE}/airflow/models/taskinstance.py", line 3300, in xcom_pull
    task_ids = [task_ids] if isinstance(task_ids, str) else list(task_ids)
TypeError: 'int' object is not iterable
'''
LW_SPEC = spec("lw", [task("echo_a_jinja_template"), task("use_literal_wrapper_to_ignore_jinja_template")])


def lw_af(text):
    return af({"echo_a_jinja_template": "success", "use_literal_wrapper_to_ignore_jinja_template": "failed"}, state="failed", errors=["[process output] " + text])


def test_a_failure_inside_the_airflow_package_is_a_framework_failure_not_the_dags():
    fw = B.framework_failure(LITERAL_TB)
    assert fw and "LiteralValue" in fw["exception"] and fw["frame"].startswith("airflow/operators/bash.py")
    cls, why = B.baseline_class(lw_af(LITERAL_TB), lw_af(LITERAL_TB), LW_SPEC)
    assert cls == "baseline-failed" and why.startswith("airflow-framework") and "virtualenv" not in why
    r = B.compare(LW_SPEC, lw_af(LITERAL_TB), lw_af(LITERAL_TB), {"state": "success", "assets": {}, "steps": {}, "observed": {}, "structure": {}}, {}, "rewrite")
    assert r["rollup"]["verdict"] == "baseline-failed"


def test_the_dags_own_code_on_the_stack_keeps_it_a_by_design_failure():
    assert B.framework_failure(OWN_TB) is None                                          # the innermost frame is Airflow's, but the DAG's own function called it
    assert B.baseline_class(lw_af(OWN_TB), lw_af(OWN_TB), LW_SPEC)[0] == "by-design-failure"
    assert B.framework_failure(LITERAL_TB + "\n" + OWN_TB) is None                      # every traceback must be Airflow's alone
    raise_in_dag = 'Traceback (most recent call last):\n  File "/repo/dags/d.py", line 3, in f\n    raise ValueError("bad row")\nValueError: bad row\n'
    assert B.framework_failure(raise_in_dag) is None and B.framework_failure("no traceback at all") is None
    # one run Airflow's own failure, the repeat the DAG's: not a framework failure
    assert B.baseline_class(lw_af(LITERAL_TB), lw_af(OWN_TB), LW_SPEC)[0] == "by-design-failure"


def test_the_gate_reads_the_baseline_log_and_does_not_require_the_rewrite_to_fail(tmp_path):
    raw = {"dag_id": "lw", "state": "failed", "error": None, "errors": [], "observed": {},
           "tasks": {"echo_a_jinja_template": {"state": "success", "xcom": {}}, "use_literal_wrapper_to_ignore_jinja_template": {"state": "failed", "xcom": {}}}}
    for n in ("airflow1", "airflow2"):
        (tmp_path / f"{n}.json").write_text(json.dumps(raw), encoding="utf-8")
    assert A.expected_failure(LW_SPEC, tmp_path) is not None                            # without the log: the traceback is not in the result, so it reads as the DAG's own failure (as before)
    for n in ("airflow1", "airflow2"):
        (tmp_path / f"{n}.log").write_text(LITERAL_TB, encoding="utf-8")
    a1, a2 = CB.load_baseline(tmp_path)
    assert any("LiteralValue" in e for e in a1["errors"]) and any("LiteralValue" in e for e in a2["errors"])
    assert A.expected_failure(LW_SPEC, tmp_path) is None                                # an Airflow framework failure: the generated test expects the rewrite to succeed
    (tmp_path / "airflow1.log").write_text(OWN_TB, encoding="utf-8")
    assert A.expected_failure(LW_SPEC, tmp_path) is not None


# ---- fix 3: literal(...) text ---------------------------------------------------------------------------------------------------------------------------
LW_DAG = '''from airflow.decorators import dag
from airflow.operators.bash import BashOperator
from airflow.utils.template import literal


@dag(schedule=None)
def literal_wrapper_example():
    BashOperator(task_id="echo_a_jinja_template", bash_command="echo {{ params.the_best_number }}")
    BashOperator(task_id="use_literal_wrapper_to_ignore_jinja_template", bash_command=literal("echo {{ params.the_best_number }}"))
'''


def test_literal_strings_are_read_from_the_source_dag_under_any_import_form():
    assert A.literal_strings({"d.py": LW_DAG}) == {"echo {{ params.the_best_number }}"}
    aliased = 'from airflow.sdk import literal as lit\nimport airflow.sdk as sdk\nx = lit("{{ ds }}")\ny = sdk.literal("{{ ts }}")\nz = other.literal("{{ run_id }}")\nw = lit(some_var)\n'
    assert A.literal_strings({"d.py": aliased}) == {"{{ ds }}", "{{ ts }}"}             # `other.literal` is not Airflow's, a variable argument is not a constant
    assert A.literal_strings({"d.py": 'def literal(x):\n    return x\nliteral("{{ ds }}")\n'}) == set()         # a local function named literal is not Airflow's


def test_only_the_exact_literal_string_is_exempt_from_the_jinja_lint(tmp_path):
    rewrite = {"m.py": 'LITERAL_COMMAND = "echo {{ params.the_best_number }}"\n'}
    assert A.lint_worker_output(rewrite)                                                 # without the source: flagged, as before
    lits = A.literal_strings({"d.py": LW_DAG})
    assert A.lint_worker_output(rewrite, lits) == []
    assert A.lint_worker_output({"m.py": 'CMD = "echo {{ params.the_best_number }} && echo {{ ds }}"\n'}, lits)          # a different string with the same Jinja is still flagged
    assert A.lint_worker_output({"m.py": 'CMD = "{{ ds }}"\n'}, lits)
    src = tmp_path / "source" / "dags"
    src.mkdir(parents=True)
    (src / "literal_wrapper_example.py").write_text(LW_DAG, encoding="utf-8")
    texts = A.source_dag_texts({"file": "literal_wrapper_example.py"}, tmp_path / "source")
    g = A.g_lint(rewrite, A.literal_strings(texts))
    assert g["passed"] and "literal(...)" in g["detail"]


# ---- fix 4: packages installed only inside a task's virtualenv -----------------------------------------------------------------------------------------
VENV_DAG = '''from airflow.sdk import dag, task
from airflow.providers.standard.operators.python import PythonVirtualenvOperator


@dag(schedule=None)
def example_python_decorator():
    @task.virtualenv(task_id="virtualenv_python", requirements=["colorama==0.4.0"], system_site_packages=False)
    def callable_virtualenv():
        from colorama import Back
        print(Back.GREEN)
    PythonVirtualenvOperator(task_id="v2", python_callable=print, requirements=("Some-Pkg[extra]>=1", "-r other.txt", "# note"))
    PythonVirtualenvOperator(task_id="v3", python_callable=print, requirements="reqs.txt")
    callable_virtualenv()
'''


def test_virtualenv_requirements_are_read_and_normalised(tmp_path):
    (tmp_path / "reqs.txt").write_text("Fancy_Lib==2.0  # pinned\n--index-url https://x\n", encoding="utf-8")
    got = A.virtualenv_requirements({str(tmp_path / "d.py"): VENV_DAG})
    assert got == {"colorama", "some_pkg", "fancy_lib"}
    assert A.virtualenv_requirements({"d.py": 'import requests\nPythonOperator(task_id="x", requirements=["colorama"])\n'}) == set()     # not a virtualenv task


def test_a_missing_virtualenv_only_package_is_not_an_invented_api_and_nothing_else_is_exempt(tmp_path):
    (tmp_path / "src").mkdir()
    mod = "zz_not_installed_pkg_b7"
    texts = {"m.py": f"import {mod}\nfrom {mod}.sub import Back\n"}
    assert not A.g_apis(texts, tmp_path, "pkg")["passed"]                                # not listed: still an invented API
    g = A.g_apis(texts, tmp_path, "pkg", {A.norm_dist(mod)})
    assert g["passed"] and mod in g["detail"]
    g = A.g_apis({"m.py": f"import {mod}\nimport zz_other_missing_b7\n"}, tmp_path, "pkg", {A.norm_dist(mod)})
    assert not g["passed"] and "zz_other_missing_b7" in g["detail"] and mod not in g["detail"]
    g = A.g_apis({"m.py": "from json import no_such_name_b7\n"}, tmp_path, "pkg", {"json"})       # an installed module's missing name is never exempt
    assert not g["passed"]


# ---- fix 5: the DAG file's own path in recorded calls --------------------------------------------------------------------------------------------------
def call(fn, ret, file="example_bash_decorator"):
    return {"fn": fn, "file": file, "fp": f"fp_{fn}", "args": {}, "ret": ret, "exc": None}


def trace(calls):
    return {"engine": "sys.monitoring", "cap": 100, "dropped": {"calls": 0, "commands": 0}, "calls": list(calls), "commands": []}


DAG_FILE = "/root/bench/work/repos/apache_airflow/providers/standard/src/airflow/providers/standard/example_dags/example_bash_decorator.py"
PROJ = "/root/bench/work/bench7slim/example_bash_decorator/out/rw_example_bash_decorator"
MOD = f"{PROJ}/src/rw_example_bash_decorator/defs/example_bash_decorator.py"
HELPER = f"{PROJ}/src/rw_example_bash_decorator/defs/helpers.py"
CALLS_SPEC = {"dag_id": "example_bash_decorator", "tasks": [{"task_id": "get_file_stats", "callable": {"name": "get_file_stats"}, "upstream": [], "downstream": []}]}


def calls_cmp(base_ret, route_ret, extra_base=(), extra_route=()):
    a1 = {"calltrace": trace([call("get_file_stats", base_ret), *extra_base]), "run_epoch": None, "code_paths": {"dag_file": DAG_FILE, "roots": ["/root/bench/work/repos/apache_airflow"]}}
    r = {"calltrace": trace([call("get_file_stats", route_ret), *extra_route]), "code_paths": {"module_files": [HELPER, MOD], "roots": [PROJ]}}
    return TC.compare_calls(CALLS_SPEC, a1, a1, r, {}, "rewrite")


def test_the_dag_files_own_path_and_the_rewrite_modules_path_compare_equal():
    assert calls_cmp(f"'stat {DAG_FILE}'", f"'stat {MOD}'")["verdict"] == "match"
    assert calls_cmp("'stat /root/bench/work/repos/apache_airflow/include/x.csv'", f"'stat {PROJ}/include/x.csv'")["verdict"] == "match"   # the roots too
    assert calls_cmp(f"'stat {DAG_FILE}'", f"'stat {DAG_FILE}'")["verdict"] == "match"          # a route that reproduces the DAG file's own path (the converter keeps `__file__`)


def test_path_normalisation_is_only_for_those_paths_and_a_template_difference_still_differs():
    assert calls_cmp(f"'stat {DAG_FILE}'", f"'stat {HELPER}'")["verdict"] == "differ"          # a helper module with no traced function is not the DAG file
    assert calls_cmp(f"'stat {DAG_FILE}'", "'stat /etc/passwd'")["verdict"] == "differ"
    tmpl = calls_cmp(f"'stat {DAG_FILE}'", f"'stat {MOD}'", extra_base=[call("also_run_this", "'echo \"ti_key={{ task_instance_key_str }}\"'")],
                     extra_route=[call("also_run_this", "'echo \"ti_key=%(task_instance_key_str)s\"'")])
    assert tmpl["verdict"] == "differ" and [d["function"] for d in tmpl["evidence"]["differences"]] == ["also_run_this"]
    assert TC.code_path_subs({}) == [] and TC.sub_paths("x", None) == "x"


# ---- end to end through run_dagster.py: the markers are recorded ----------------------------------------------------------------------------------------
dagster = pytest.importorskip("dagster")

MARKED = '''"""run_me: replaced by op `run_me` in job `sk`
this_will_skip: replaced by op `this_will_skip` in job `sk`: exit 99 ends the step success with no output (Airflow: skipped)
"""
import dagster as dg


@dg.op
def run_me() -> str:
    return "hi"


@dg.op(out=dg.Out(is_required=False))
def this_will_skip(context, _go):
    context.log.info("Bash command returned exit code 99. Skipping. (airflow/state: skipped)")
    return
    yield


@dg.op(out={"result": dg.Out(is_required=False), "state": dg.Out(dg.Nothing, is_required=False)})
def graph_job_skip(context):
    yield dg.Output(None, "state", metadata={"airflow/state": "skipped", "reason": "exit 99"})


@dg.job(name="sk")
def sk():
    this_will_skip(run_me())
    graph_job_skip()
'''


def test_run_dagster_records_log_and_metadata_state_markers(tmp_path):
    p = tmp_path / "rw_sk"
    d = p / "src" / "rw_sk" / "defs"
    d.mkdir(parents=True)
    (p / "src" / "rw_sk" / "__init__.py").write_text("", encoding="utf-8")
    (d / "__init__.py").write_text("", encoding="utf-8")
    (d / "m.py").write_text(MARKED, encoding="utf-8")
    rt = CB.run_rewrite(p, SK_SPEC, "sk", None, python=sys.executable)
    assert rt["state"] == "success", rt
    st = rt["steps"]
    assert st["this_will_skip"]["state_markers"] == {"metadata": {}, "log": ["skipped"]} and st["this_will_skip"]["outputs"] == {}
    assert st["graph_job_skip"]["state_markers"]["metadata"] == {"state": "skipped"}
    assert B.declared_state(st["this_will_skip"]) == "skipped" and B.declared_state(st["graph_job_skip"]) == "skipped"
    assert "state_markers" not in st["run_me"] and B.declared_state(st["run_me"]) is None
    assert any(f.endswith("m.py") for f in rt["code_paths"]["module_files"]) and rt["code_paths"]["roots"] == [str(p.resolve())]
    a = af({"run_me": "success", "this_will_skip": "skipped"})
    r = B.compare(SK_SPEC, a, a, rt, SK_TM, "rewrite")
    assert r["dimensions"]["tasks"]["verdict"] == B.MATCH and r["rollup"]["verdict"] == "equivalent-with-differences", r["rollup"]


def test_an_unchanged_copy_of_the_dag_file_in_the_project_is_the_dag_file():
    # bench10 example_bash_decorator: skill 1.3.8 copies the DAG file into the project and stats the copy
    copy = f"{PROJ}/dags/example_bash_decorator.py"
    a1 = {"calltrace": trace([call("get_file_stats", f"'stat {DAG_FILE}'")]), "run_epoch": None, "code_paths": {"dag_file": DAG_FILE, "roots": ["/root/bench/work/repos/apache_airflow"]}}
    r = {"calltrace": trace([call("get_file_stats", f"'stat {copy}'")]), "code_paths": {"module_files": [HELPER, MOD], "roots": [PROJ], "dag_copies": [copy]}}
    assert TC.compare_calls(CALLS_SPEC, a1, a1, r, {}, "rewrite")["verdict"] == "match"
    r["code_paths"].pop("dag_copies")                              # not recorded as a copy (edited, or another file): still differs
    assert TC.compare_calls(CALLS_SPEC, a1, a1, r, {}, "rewrite")["verdict"] == "differ"


def test_a_task_graph_job_envelope_is_read_as_its_value():
    # bench11 setup_teardown_csv_*, planet_conditions: a trigger-rule task_graph_job passes {"state", "value"} envelopes
    env = json.dumps({"state": "success", "value": [[1, "Joe", 40]]})
    assert B.op_value({"result": env}, '[[1, "Joe", 40]]') == '[[1, "Joe", 40]]'
    assert B.op_value({"result": json.dumps({"state": "success", "value": 29.5, "id": "g"})}, "29.5") == "29.5"
    assert B.op_value({"result": json.dumps({"state": "skipped", "value": None})}, None) is None          # no value unless success
    assert B.op_value({"result": json.dumps({"state": "success", "value": 1, "other": 2})}, "1") != "1"   # not an envelope: other keys
    assert B.op_value({"result": json.dumps({"state": "done", "value": 1})}, "1") != "1"                  # not an Airflow state


def test_airflow_3_task_log_suffix_is_not_part_of_the_printed_line():
    text = "+----+--+ [airflow.task] loc=planet_conditions.py:196\nplain\n"
    assert B.printed_lines(text) == ["+----+--+", "plain"]
