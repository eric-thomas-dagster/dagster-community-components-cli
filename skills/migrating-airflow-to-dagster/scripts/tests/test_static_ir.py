"""static_ir.py: reads DAG files without importing Airflow or running them; bounded expansion; explicit needs_execution; agreement with a real Airflow extraction; converts end to end;
safe_eval.py reports what ran against which stand-in."""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(HERE))
import static_ir as S  # noqa: E402
import static_vs_runtime as M  # noqa: E402

LIT = '''
from datetime import datetime, timedelta
from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.operators.python import PythonOperator
from airflow.utils.task_group import TaskGroup
from airflow.utils.trigger_rule import TriggerRule

def f(x):
    return x

with DAG("lit", start_date=datetime(2024, 1, 1), schedule="@daily", default_args={"retries": 2, "retry_delay": timedelta(minutes=5), "owner": "me"}, tags=["b", "a"], catchup=False) as dag:
    a = BashOperator(task_id="a", bash_command="echo {{ ds }}")
    with TaskGroup("g") as g:
        b = PythonOperator(task_id="b", python_callable=f, op_args=[1], pool="p")
        c = BashOperator(task_id="c", bash_command="ls", trigger_rule=TriggerRule.ONE_FAILED, retries=0)
        b >> c
    a >> g
'''


def write(tmp, files):
    d = tmp / "dags"
    d.mkdir(exist_ok=True)
    for n, t in files.items():
        (d / n).write_text(textwrap.dedent(t), encoding="utf-8")
    return d


def extract(tmp, files, major=2):
    return S.extract([write(tmp, files)], major)


def test_literal_dag_is_read_without_importing_airflow_or_running_the_file(tmp_path):
    marker = tmp_path / "ran.txt"
    src = f"open({str(marker)!r}, 'w').write('executed')\n" + textwrap.dedent(LIT)
    code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import static_ir as S; from pathlib import Path\n"
            "ir = S.extract([Path(sys.argv[2])], 2)\n"
            "assert not any(m == 'airflow' or m.startswith('airflow.') for m in sys.modules), 'airflow was imported'\n"
            "print(json.dumps(ir))")
    d = write(tmp_path, {"d.py": src})
    r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(d)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert not marker.exists()                                          # the DAG file's top-level code never ran
    ir = json.loads(r.stdout)
    assert ir["needs_execution"] == [] and len(ir["dags"]) == 1
    dag = ir["dags"][0]
    t = {x["task_id"]: x for x in dag["tasks"]}
    assert set(t) == {"a", "g.b", "g.c"} and dag["static"]["status"] == "complete"
    assert t["g.b"]["upstream"] == ["a"] and t["g.c"]["upstream"] == ["g.b"] and t["a"]["downstream"] == ["g.b"]
    assert t["g.b"]["retries"] == 2 and t["g.c"]["retries"] == 0 and t["g.b"]["retry_delay_s"] == 300.0 and t["g.b"]["pool"] == "p"
    assert t["g.c"]["trigger_rule"] == "one_failed" and t["g.b"]["group"] == "g" and t["g.b"]["callable"]["name"] == "f"
    assert dag["timetable"]["cron"] == "0 0 * * *" and dag["timetable"]["kind"] == "cron_data_interval" and dag["tags"] == ["a", "b"] and dag["start_date"] == "2024-01-01 00:00:00+00:00"
    assert S.extract([d], 3)["dags"][0]["timetable"]["kind"] == "cron_trigger"


def test_taskflow_edges_from_data_flow(tmp_path):
    ir = extract(tmp_path, {"t.py": '''
        from airflow.decorators import dag, task
        from datetime import datetime
        @dag(schedule=None, start_date=datetime(2024, 1, 1))
        def flow():
            @task
            def extract():
                return [1]
            @task
            def load(x, k=2):
                print(x)
            load(extract())
        flow()
    '''})
    d = ir["dags"][0]
    t = {x["task_id"]: x for x in d["tasks"]}
    assert d["dag_id"] == "flow" and t["load"]["upstream"] == ["extract"] and t["load"]["op_args"] == [{"xcom_from": "extract", "key": "return_value"}] and t["extract"]["type"] == "_PythonDecoratedOperator"


def test_loops_comprehensions_and_factories_expand_from_literals(tmp_path):
    ir = extract(tmp_path, {"loop.py": '''
        from airflow import DAG
        from airflow.operators.bash import BashOperator
        from datetime import datetime
        TABLES = ["a", "b", "c"]
        with DAG("loopdag", start_date=datetime(2024, 1, 1), schedule=None):
            start = BashOperator(task_id="start", bash_command="echo")
            for i, t in enumerate(TABLES):
                x = BashOperator(task_id=f"load_{t}", bash_command=f"echo {t} {i}")
                start >> x
            fan = [BashOperator(task_id="p_%d" % n, bash_command="echo") for n in range(2)]
            start >> fan
    ''', "factory.py": '''
        from airflow import DAG
        from airflow.operators.bash import BashOperator
        from datetime import datetime
        def create(name, cmd, cron="@daily"):
            with DAG(f"gen_{name}", start_date=datetime(2024, 1, 1), schedule=cron) as dag:
                BashOperator(task_id="run", bash_command=cmd)
            return dag
        create("one", "echo 1")
        for n in ["two", "three"]:
            globals()[f"gen_{n}"] = create(n, f"echo {n}", cron=None)
    '''})
    by = {d["dag_id"]: d for d in ir["dags"]}
    assert set(by) == {"loopdag", "gen_one", "gen_two", "gen_three"}, ir["needs_execution"]
    assert {t["task_id"] for t in by["loopdag"]["tasks"]} == {"start", "load_a", "load_b", "load_c", "p_0", "p_1"}
    assert {t["task_id"]: t["template_fields"]["bash_command"] for t in by["loopdag"]["tasks"]}["load_b"] == "echo b 1"
    assert by["gen_two"]["timetable"]["kind"] == "manual" and by["gen_one"]["timetable"]["cron"] == "0 0 * * *" and by["gen_three"]["tasks"][0]["template_fields"]["bash_command"] == "echo three"
    assert by["loopdag"]["static"]["expanded"] and by["gen_one"]["static"]["expanded"]
    off = S.EXPAND
    try:
        S.EXPAND = False
        ir2 = S.extract([tmp_path / "dags"], 2)
    finally:
        S.EXPAND = off
    assert ir2["dags"] == [] and len(ir2["needs_execution"]) >= 2                  # without expansion they are flagged, not guessed


def test_dag_factory_yaml_is_parsed_not_imported(tmp_path):
    d = write(tmp_path, {"load.py": '''
        # airflow dag loader
        from pathlib import Path
        from dagfactory import load_yaml_dags
        load_yaml_dags(globals_dict=globals(), dags_folder=str(Path(__file__).parent / "factory"), suffix=[".yml"])
    '''})
    (d / "factory").mkdir()
    (d / "factory" / "x.yml").write_text(textwrap.dedent('''
        default:
          default_args: {owner: o, start_date: 2024-01-01, retries: 1}
          schedule: "@daily"
        yaml_dag:
          tasks:
            one: {operator: airflow.operators.bash.BashOperator, bash_command: "echo 1"}
            two: {operator: airflow.operators.bash.BashOperator, bash_command: "echo 2", dependencies: [one]}
    '''), encoding="utf-8")
    ir = S.extract([d], 2)
    assert ir["needs_execution"] == [] and [x["dag_id"] for x in ir["dags"]] == ["yaml_dag"]
    t = {x["task_id"]: x for x in ir["dags"][0]["tasks"]}
    assert t["two"]["upstream"] == ["one"] and t["one"]["retries"] == 1 and ir["dags"][0]["start_date"] == "2024-01-01 00:00:00+00:00"


@pytest.mark.parametrize("src, why", [
    ("from airflow.sensors.time_sensor import TimeSensor\nwith DAG('s', schedule=None) as dag:\n    TimeSensor(task_id='w', target_time=None)\n", "sensor"),
    ("with DAG('m', schedule=None) as dag:\n    BashOperator.partial(task_id='p', bash_command='x').expand(env=make_envs())\n", "mapping"),
    ("import random\nwith DAG('r', schedule=None) as dag:\n    for i in range(random.randint(1, 3)):\n        BashOperator(task_id=f't{i}', bash_command='x')\n", "literal"),
    ("from airflow.models import Variable\nwith DAG('v', schedule=None) as dag:\n    BashOperator(task_id='t', bash_command=Variable.get('cmd'))\n", "runtime lookup"),
    ("with DAG('h', schedule=None) as dag:\n    make_tasks(dag)\n", "not followed"),
    ("with DAG('c', schedule=None) as dag:\n    BashOperator(task_id='t', bash_command='x', outlets=[Asset('a')])\n", "assets"),
])
def test_what_cannot_be_read_is_named_never_guessed(tmp_path, src, why):
    head = "from airflow import DAG\nfrom airflow.operators.bash import BashOperator\n"
    ir = extract(tmp_path, {"d.py": head + src})
    assert ir["dags"] == [] and len(ir["needs_execution"]) >= 1, ir
    assert ir["needs_execution"][0]["reasons"][0]


def test_convert_ir_reports_needs_execution_items_and_converts_the_rest(tmp_path):
    pytest.importorskip("dagster")
    d = write(tmp_path, {"ok.py": LIT, "bad.py": "from airflow import DAG\nfrom airflow.sensors.filesystem import FileSensor\nwith DAG('sens', schedule=None) as dag:\n    FileSensor(task_id='w', filepath='/x', poke_interval=get_interval())\n"})
    ir = S.extract([d], 2)
    (tmp_path / "ir.json").write_text(json.dumps(ir), encoding="utf-8")
    out = tmp_path / "out" / "src" / "pkg" / "defs"
    out.mkdir(parents=True)
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(out), "--report", str(tmp_path / "rep.json")], capture_output=True, text=True, encoding="utf-8")
    rep = json.loads((tmp_path / "rep.json").read_text(encoding="utf-8"))
    assert rep["dags"]["lit"]["status"] == "converted", r.stderr[-500:]
    assert rep["dags"]["sens"]["status"] == "deferred" and "needs_execution" in rep["dags"]["sens"]["reason"] and rep["needs_execution"][0]["dag_id"] == "sens"


def test_static_reading_agrees_with_real_airflow(tmp_path):
    from test_converter_stage2a_v8 import af_python
    d = write(tmp_path, {"d.py": LIT})
    os.environ.setdefault("AF_MIGRATION_EXECUTE", "1")
    out = tmp_path / "rt.json"
    r = subprocess.run([af_python(2), "-W", "ignore", str(SCRIPTS / "airflow_ir.py"), str(d), "--out", str(out), "--pythonpath", str(d), "--execute"], capture_output=True, text=True, timeout=300, encoding="utf-8")
    assert out.exists(), r.stderr[-500:]
    rows = M.measure(S.extract([d], 2), json.loads(out.read_text(encoding="utf-8")))
    assert rows["lit"]["status"] == "complete" and all(rows["lit"]["agree"].values()), rows
    assert M.summarize(rows)["all_fields_agree"] == [1, 1]


def test_safe_eval_says_what_ran_against_which_stand_in(tmp_path):
    pytest.importorskip("dagster")
    import safe_eval as SE
    http = {"task_id": "call_api", "type": "HttpOperator", "args": {"http_conn_id": "http_default"}, "template_fields": {}}
    wh = {"task_id": "load_wh", "type": "SnowflakeOperator", "args": {"snowflake_conn_id": "snowflake_prod"}, "template_fields": {}}
    loc = {"task_id": "local", "type": "BashOperator", "args": {}, "template_fields": {"bash_command": "echo hi"}}
    net = {"task_id": "net", "type": "BashOperator", "args": {}, "template_fields": {"bash_command": "curl http://example.com"}}
    plans = {t["task_id"]: SE.plan_task(t) for t in (http, wh, loc, net)}
    assert "fake HTTP" in plans["call_api"]["stand_ins"]["http_default"] and plans["load_wh"]["no_stand_in"] and not plans["local"]["connections"] and plans["net"].get("note")
    assert SE.classify(plans["call_api"], "success") == "ran-on-stand-in" and SE.classify(plans["load_wh"], "failed") == "no-stand-in"
    assert SE.classify(plans["local"], "success") == "ran-local" and SE.classify(plans["local"], "failed") == "failed" and SE.classify(plans["local"], None) == "not-run"
    ev = SE.evaluate({"dag_id": "x", "tasks": [http, wh]}, {"task_keys": {"call_api": "x/call_api", "load_wh": "x/load_wh"}}, {"state": "failed", "assets": {"x/call_api": {"state": "success"}, "x/load_wh": {"state": "failed", "errors": ["boom"]}}})
    assert ev["fake_run"] is True and ev["verified_against_production"] is False and "FAKE RUN" in ev["banner"] and ev["counts"] == {"ran-on-stand-in": 1, "no-stand-in": 1}


def test_safe_eval_end_to_end_blocks_network_tools(tmp_path):
    pytest.importorskip("dagster")
    d = write(tmp_path, {"d.py": '''
        from airflow import DAG
        from airflow.operators.bash import BashOperator
        from datetime import datetime
        with DAG("two", start_date=datetime(2024, 1, 1), schedule=None) as dag:
            a = BashOperator(task_id="a", bash_command="echo hi")
            b = BashOperator(task_id="b", bash_command="curl http://example.com")
            a >> b
    '''})
    ir = S.extract([d], 2)
    (tmp_path / "ir.json").write_text(json.dumps(ir), encoding="utf-8")
    out = tmp_path / "o" / "src" / "pkg" / "defs"
    out.mkdir(parents=True)
    subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(out), "--report", str(tmp_path / "rep.json"), "--return-all"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    env = {k: v for k, v in os.environ.items() if k != "AF_MIGRATION_EXECUTE"}
    r = subprocess.run([sys.executable, str(SCRIPTS / "safe_eval.py"), "--ir", str(tmp_path / "ir.json"), "--report", str(tmp_path / "rep.json"), "--src", str(tmp_path / "o" / "src"), "--dag-id", "two"], capture_output=True, text=True, env=env, encoding="utf-8")
    assert r.returncode == 3 and "--execute" in r.stderr                          # opt-in
    r = subprocess.run([sys.executable, str(SCRIPTS / "safe_eval.py"), "--ir", str(tmp_path / "ir.json"), "--report", str(tmp_path / "rep.json"), "--src", str(tmp_path / "o" / "src"), "--dag-id", "two", "--execute", "--out", str(tmp_path / "ev.json")],
                       capture_output=True, text=True, encoding="utf-8")
    assert "FAKE RUN" in r.stdout and r.returncode == 1                           # the curl task was stopped by the guard's shim, not run
    ev = json.loads((tmp_path / "ev.json").read_text(encoding="utf-8"))
    assert ev["fake_run"] and ev["run_state"] == "failed" and any(t["verdict"] == "failed" for t in ev["tasks"])


def test_compat_sdk_dag_and_task_imports_are_read(tmp_path):
    ir = extract(tmp_path, {"c.py": '''
        from airflow.providers.common.compat.sdk import dag, task

        @dag(tags=["example"])
        def compat_dag():
            @task
            def one() -> str:
                return "x"
            one()

        compat_dag()
    '''})
    assert ir["needs_execution"] == [] and [d["dag_id"] for d in ir["dags"]] == ["compat_dag"] and ir["dags"][0]["tasks"][0]["task_id"] == "one"


def test_files_that_build_dags_in_ways_the_reader_does_not_follow_are_never_silently_dropped(tmp_path):
    ir = extract(tmp_path, {
        "cosmos_dag.py": '''
            # An Airflow DAG rendered from a dbt project
            from cosmos import DbtDag, ProjectConfig
            x = DbtDag(project_config=ProjectConfig("p"), dag_id="dbt_x", schedule=None)
        ''',
        "asset_only.py": '''
            from airflow.sdk import asset

            @asset(schedule="0 16 * * *")
            def only_asset(self):
                return 1
        '''})
    why = {n["file"]: n["reasons"][0] for n in ir["needs_execution"]}
    assert "Cosmos DbtDag" in why["cosmos_dag.py"] and "@asset only_asset" in why["asset_only.py"]      # the second file never says "dag"


def test_sensors_are_read_with_their_poll_settings(tmp_path):
    ir = extract(tmp_path, {"s.py": '''
        from datetime import datetime, timedelta
        from airflow import DAG
        from airflow.decorators import task
        from airflow.sensors.filesystem import FileSensor
        from airflow.sensors.python import PythonSensor
        from airflow.sensors.time_delta import TimeDeltaSensor

        def ready():
            return True

        with DAG("sens", start_date=datetime(2024, 1, 1), schedule=None, default_args={"timeout": 900}) as dag:
            f = FileSensor(task_id="wait_file", filepath="/data/in.csv", poke_interval=30, mode="reschedule", timeout=60 * 10, soft_fail=True)
            p = PythonSensor(task_id="wait_py", python_callable=ready)
            d = TimeDeltaSensor(task_id="wait_delta", delta=timedelta(minutes=5), poke_interval=timedelta(seconds=5))

            @task.sensor(poke_interval=15, timeout=120, mode="reschedule")
            def dec():
                return True

            f >> p >> d >> dec()
    '''})
    assert ir["needs_execution"] == [], ir["needs_execution"]
    t = {x["task_id"]: x for x in ir["dags"][0]["tasks"]}
    assert t["wait_file"]["sensor"] == {"poke_interval": 30.0, "timeout": 600.0, "mode": "reschedule", "soft_fail": True, "exponential_backoff": False, "silent_fail": False, "never_fail": False}
    assert t["wait_file"]["args"] == {"filepath": "/data/in.csv"}                     # the polling settings are not operator arguments
    assert t["wait_py"]["sensor"]["timeout"] == 900.0 and t["wait_py"]["sensor"]["poke_interval"] == 60.0 and t["wait_py"]["callable"]["name"] == "ready"          # default_args reach sensors
    assert t["wait_delta"]["sensor"]["poke_interval"] == 5.0 and t["wait_delta"]["args"]["delta"] == {"seconds": 300.0}
    assert t["dec"]["type"] == "DecoratedSensorOperator" and t["dec"]["sensor"]["mode"] == "reschedule" and t["dec"]["upstream"] == ["wait_delta"]
    assert t["wait_file"]["upstream"] == [] and t["wait_py"]["upstream"] == ["wait_file"]


def test_an_undecidable_sensor_is_still_needs_execution_with_a_reason(tmp_path):
    ir = extract(tmp_path, {"s.py": '''
        from airflow import DAG
        from airflow.sensors.filesystem import FileSensor
        from airflow.sensors.time_sensor import TimeSensor
        from airflow.models import Variable
        with DAG("a", schedule=None) as dag:
            FileSensor(task_id="w", filepath="/x", poke_interval=Variable.get("p"))
        with DAG("b", schedule=None) as dag2:
            TimeSensor(task_id="t", target_time=None)
    '''})
    why = {n["dag_id"]: n["reasons"][0] for n in ir["needs_execution"]}
    assert ir["dags"] == [] and "poke_interval" in why["a"] and "TimeSensor" in why["b"]


MAPPED = '''
from datetime import datetime
from airflow import DAG
from airflow.decorators import task
from airflow.operators.bash import BashOperator
from airflow.operators.python import PythonOperator

def work(x, y=1):
    return x

with DAG("mapped", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    @task
    def get_items():
        return [1, 2, 3]

    @task(retries=3)
    def double(x, factor=2):
        return x * factor

    @task
    def total(xs):
        return sum(xs)

    items = get_items()
    lit = double.partial(factor=5).expand(x=[10, 20])
    dyn = double.override(task_id="double_dyn").expand(x=items)
    kw = double.expand_kwargs([{"x": 1, "factor": 2}, {"x": 3, "factor": 4}])
    sh = BashOperator.partial(task_id="sh", retries=2).expand(bash_command=["echo a", "echo b"])
    py = PythonOperator.partial(task_id="py", python_callable=work, op_kwargs={"y": 9}).expand(op_args=[[1], [2]])
    total(dyn)
    items >> lit
'''


def test_mapped_tasks_are_read_with_their_inputs(tmp_path):
    ir = extract(tmp_path, {"m.py": MAPPED})
    assert ir["needs_execution"] == [], ir["needs_execution"]
    t = {x["task_id"]: x for x in ir["dags"][0]["tasks"]}
    assert t["double"]["is_mapped"] and t["double"]["expand"] == {"form": "expand", "args": {"x": {"kind": "literal", "value": [10, 20]}}, "fixed": {"factor": 5}, "fixed_unserializable": [], "fixed_xcom": {}, "partial": {}, "op_args": False}
    assert t["double"]["retries"] == 3 and t["double"]["upstream"] == ["get_items"]
    assert t["double_dyn"]["expand"]["args"]["x"] == {"kind": "xcom", "wrapper": "PlainXComArg", "task_id": "get_items", "key": "return_value"} and t["double_dyn"]["upstream"] == ["get_items"]
    assert t["double__1"]["expand"] == {"form": "expand_kwargs", "args": {"*": {"kind": "literal", "value": [{"x": 1, "factor": 2}, {"x": 3, "factor": 4}]}}} or t["double__1"]["expand"]["form"] == "expand_kwargs"
    assert t["sh"]["type"] == "BashOperator" and t["sh"]["is_mapped"] and t["sh"]["retries"] == 2 and t["sh"]["expand"]["args"] == {"bash_command": {"kind": "literal", "value": ["echo a", "echo b"]}}
    assert t["py"]["expand"]["fixed"] == {"y": 9} and t["py"]["expand"]["args"]["op_args"]["value"] == [[1], [2]] and t["py"]["callable"]["name"] == "work"
    assert t["total"]["upstream"] == ["double_dyn"] and t["get_items"]["is_mapped"] is False


def test_mapping_over_something_undecidable_is_needs_execution(tmp_path):
    ir = extract(tmp_path, {"m.py": '''
        from airflow import DAG
        from airflow.decorators import task
        with DAG("m", schedule=None) as dag:
            @task
            def f(x):
                return x
            @task
            def src():
                return [1]
            f.expand(x=src().map(str))
            f.override(task_id="g").expand(x=range(3))
    '''})
    assert ir["dags"] == [] and ir["needs_execution"][0]["dag_id"] == "m"
    assert any("map" in r for r in ir["needs_execution"][0]["reasons"])


SETUP_TEARDOWN = '''
from datetime import datetime
from airflow import DAG
from airflow.decorators import setup, task, teardown
from airflow.operators.bash import BashOperator

with DAG("st", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    @setup
    def create():
        return 1

    @task
    def work(x):
        return x

    @teardown(on_failure_fail_dagrun=True)
    def delete():
        pass

    @task
    def make_other():
        pass

    c = create()
    w = work(c)
    delete().as_teardown(setups=c)
    c >> w
    s2 = BashOperator(task_id="s2", bash_command="echo up").as_setup()
    t2 = BashOperator(task_id="t2", bash_command="echo down").as_teardown(setups=[s2])
    s2 >> make_other() >> t2
'''


def test_setup_and_teardown_markers_are_read(tmp_path):
    ir = extract(tmp_path, {"s.py": SETUP_TEARDOWN})
    assert ir["needs_execution"] == [], ir["needs_execution"]
    t = {x["task_id"]: x for x in ir["dags"][0]["tasks"]}
    assert t["create"]["is_setup"] and not t["create"]["is_teardown"] and t["work"]["is_setup"] is False
    assert t["delete"]["is_teardown"] and t["delete"]["on_failure_fail_dagrun"] is True and t["delete"]["upstream"] == ["create"] and t["delete"]["trigger_rule"] == "all_done_setup_success"
    assert t["s2"]["is_setup"] and t["t2"]["is_teardown"] and t["t2"]["on_failure_fail_dagrun"] is False and set(t["t2"]["upstream"]) == {"s2", "make_other"}


@pytest.mark.parametrize("major", [2, 3])
def test_mapped_and_setup_teardown_match_real_airflow(tmp_path, major):
    from test_converter_stage2a_v8 import af_python
    d = write(tmp_path, {"m.py": MAPPED, "s.py": SETUP_TEARDOWN})
    os.environ.setdefault("AF_MIGRATION_EXECUTE", "1")
    out = tmp_path / "rt.json"
    r = subprocess.run([af_python(major), "-W", "ignore", str(SCRIPTS / "airflow_ir.py"), str(d), "--out", str(out), "--pythonpath", str(d), "--execute"], capture_output=True, text=True, timeout=300, encoding="utf-8")
    assert out.exists(), r.stderr[-500:]
    rt = json.loads(out.read_text(encoding="utf-8"))
    st = S.extract([d], major)
    rows = M.measure(st, rt)
    assert {k: v["status"] for k, v in rows.items()} == {"mapped": "complete", "st": "complete"} and all(all(v["agree"].values()) for v in rows.values()), rows
    for sd in st["dags"]:
        rd = {x["task_id"]: x for x in next(x for x in rt["dags"] if x["dag_id"] == sd["dag_id"])["tasks"]}
        for t in sd["tasks"]:
            r = rd[t["task_id"]]
            for f in ("is_mapped", "is_setup", "is_teardown", "on_failure_fail_dagrun", "trigger_rule", "upstream"):
                assert t[f] == r[f], (sd["dag_id"], t["task_id"], f, t[f], r[f])
            if t["expand"]:
                assert t["expand"]["form"] == r["expand"]["form"] and t["expand"]["args"] == r["expand"]["args"] and t["expand"].get("fixed") == r["expand"].get("fixed")


def same_conversion(tmp_path, files, major=2):
    """The converter's output from the static IR is identical to its output from real Airflow's IR of the same files (the strongest check that the static IR is convertible)."""
    pytest.importorskip("dagster")
    from test_converter_stage2a_v8 import af_python
    d = write(tmp_path, files)
    os.environ.setdefault("AF_MIGRATION_EXECUTE", "1")
    subprocess.run([af_python(major), "-W", "ignore", str(SCRIPTS / "airflow_ir.py"), str(d), "--out", str(tmp_path / "rt.json"), "--pythonpath", str(d), "--execute"], capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
    (tmp_path / "static.json").write_text(json.dumps(S.extract([d], major), default=str), encoding="utf-8")
    reps = {}
    for nm in ("static", "rt"):
        out = tmp_path / f"out_{nm}" / "src" / "pkg" / "defs"
        out.mkdir(parents=True)
        subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(tmp_path / f"{nm}.json"), "--out-dir", str(out), "--report", str(tmp_path / f"rep_{nm}.json")], capture_output=True, text=True, encoding="utf-8", errors="replace")
        reps[nm] = json.loads((tmp_path / f"rep_{nm}.json").read_text(encoding="utf-8"))["dags"]
    assert {k: v["status"] for k, v in reps["static"].items()} == {k: v["status"] for k, v in reps["rt"].items()}
    cmp = subprocess.run(["diff", "-r", str(tmp_path / "out_static"), str(tmp_path / "out_rt")], capture_output=True, text=True, encoding="utf-8")
    assert cmp.returncode == 0, cmp.stdout[:2000]
    return reps["static"]


def test_mapped_and_setup_teardown_convert_the_same_from_static_and_runtime_ir(tmp_path):
    reps = same_conversion(tmp_path, {"m.py": MAPPED, "s.py": SETUP_TEARDOWN})
    assert reps["mapped"]["status"] == "converted" and reps["st"]["status"] == "converted"


ASSETS3 = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.sdk import Asset, AssetAlias, AssetAll, AssetAny
from airflow.timetables.assets import AssetOrTimeSchedule
from airflow.timetables.trigger import CronTriggerTimetable

a = Asset("s3://b/a")
b = Asset(name="nm", uri="s3://b/b", group="g", extra={"k": 1})
c = Asset(name="onlyname")
u = Asset(uri="s3://b/u")

with DAG("prod", start_date=datetime(2024, 1, 1), schedule="@daily") as d0:
    BashOperator(task_id="p", bash_command="x", outlets=[a, b, c, u, AssetAlias("al")], inlets=[a])
with DAG("c1", start_date=datetime(2024, 1, 1), schedule=[a]) as d1:
    BashOperator(task_id="x", bash_command="x")
with DAG("c2", start_date=datetime(2024, 1, 1), schedule=a) as d2:
    BashOperator(task_id="x", bash_command="x")
with DAG("c3", start_date=datetime(2024, 1, 1), schedule=(a & b & c)) as d3:
    BashOperator(task_id="x", bash_command="x")
with DAG("c4", start_date=datetime(2024, 1, 1), schedule=AssetAny(a, AssetAll(b, c))) as d4:
    BashOperator(task_id="x", bash_command="x")
with DAG("c5", start_date=datetime(2024, 1, 1), schedule=(a | b)) as d5:
    BashOperator(task_id="x", bash_command="x")
with DAG("c6", start_date=datetime(2024, 1, 1), schedule=AssetOrTimeSchedule(timetable=CronTriggerTimetable("0 1 * * 3", timezone="UTC"), assets=(a & b))) as d6:
    BashOperator(task_id="x", bash_command="x")
with DAG("c7", start_date=datetime(2024, 1, 1), schedule=[a, b]) as d7:
    BashOperator(task_id="x", bash_command="x")
'''

DATASETS2 = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.datasets import Dataset, DatasetAlias
from airflow.timetables.datasets import DatasetOrTimeSchedule
from airflow.timetables.trigger import CronTriggerTimetable

a = Dataset("s3://b/a")
b = Dataset("s3://b/b", extra={"k": 1})

with DAG("prod", start_date=datetime(2024, 1, 1), schedule="@daily") as d0:
    BashOperator(task_id="p", bash_command="x", outlets=[a, b, DatasetAlias("al")], inlets=[a])
with DAG("c1", start_date=datetime(2024, 1, 1), schedule=[a]) as d1:
    BashOperator(task_id="x", bash_command="x")
with DAG("c3", start_date=datetime(2024, 1, 1), schedule=(a & b)) as d3:
    BashOperator(task_id="x", bash_command="x")
with DAG("c5", start_date=datetime(2024, 1, 1), schedule=(a | b)) as d5:
    BashOperator(task_id="x", bash_command="x")
with DAG("c6", start_date=datetime(2024, 1, 1), schedule=DatasetOrTimeSchedule(timetable=CronTriggerTimetable("0 1 * * 3", timezone="UTC"), datasets=(a & b))) as d6:
    BashOperator(task_id="x", bash_command="x")
with DAG("c7", start_date=datetime(2024, 1, 1), schedule=[a, b]) as d7:
    BashOperator(task_id="x", bash_command="x")
'''


@pytest.mark.parametrize("major, src", [(3, ASSETS3), (2, DATASETS2)])
def test_asset_outlets_inlets_and_schedules_match_real_airflow(tmp_path, major, src):
    from test_converter_stage2a_v8 import af_python
    d = write(tmp_path, {"a.py": src})
    os.environ.setdefault("AF_MIGRATION_EXECUTE", "1")
    out = tmp_path / "rt.json"
    subprocess.run([af_python(major), "-W", "ignore", str(SCRIPTS / "airflow_ir.py"), str(d), "--out", str(out), "--pythonpath", str(d), "--execute"], capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
    rt = {x["dag_id"]: x for x in json.loads(out.read_text(encoding="utf-8"))["dags"]}
    st = S.extract([d], major)
    assert st["needs_execution"] == [], st["needs_execution"]
    assert {x["dag_id"] for x in st["dags"]} == set(rt)
    for sd in st["dags"]:
        r = rt[sd["dag_id"]]
        assert sd["timetable"] == {k: v for k, v in r["timetable"].items() if k in sd["timetable"]} and set(sd["timetable"]) >= {"class", "kind", "summary"}, (sd["dag_id"], sd["timetable"], r["timetable"])
        assert ("assets" in sd["timetable"]) == ("assets" in r["timetable"]), sd["dag_id"]
        for t, rtk in zip(sd["tasks"], r["tasks"]):
            for f in ("outlets", "outlet_assets", "inlets"):
                assert t[f] == rtk[f], (sd["dag_id"], f, t[f], rtk[f])
    assert M.summarize(M.measure(st, json.loads(out.read_text(encoding="utf-8"))))["all_fields_agree"] == [len(rt), len(rt)]


def test_asset_dags_convert_the_same_from_static_and_runtime_ir(tmp_path):
    reps = same_conversion(tmp_path, {"a.py": ASSETS3}, major=3)
    assert {k: v["status"] for k, v in reps.items() if k != "prod"} == {k: "converted" for k in ("c1", "c2", "c3", "c4", "c5", "c6", "c7")}
    assert reps["prod"]["status"] == "deferred" and "outlets" in reps["prod"]["reason"]            # the converter's own limit (five outlets on one task); it says the same from the runtime IR


def test_asset_with_a_non_literal_uri_is_needs_execution(tmp_path):
    ir = extract(tmp_path, {"a.py": '''
        from airflow import DAG
        from airflow.models import Variable
        from airflow.operators.bash import BashOperator
        from airflow.sdk import Asset
        with DAG("p", schedule=None) as dag:
            BashOperator(task_id="t", bash_command="x", outlets=[Asset(Variable.get("uri"))])
        with DAG("q", schedule=[Asset(Variable.get("uri"))]) as dag2:
            BashOperator(task_id="t", bash_command="x")
    '''}, major=3)
    assert ir["dags"] == [] and {n["dag_id"] for n in ir["needs_execution"]} == {"p", "q"}


GROUPS = '''
from datetime import datetime
from airflow import DAG
from airflow.decorators import task, task_group
from airflow.operators.bash import BashOperator
from airflow.utils.task_group import TaskGroup

with DAG("groups", start_date=datetime(2024, 1, 1), schedule=None, default_args={"retries": 1}) as dag:
    start = BashOperator(task_id="start", bash_command="echo")
    with TaskGroup("outer", default_args={"retries": 4}) as outer:
        a = BashOperator(task_id="a", bash_command="echo a")
        with TaskGroup("inner", prefix_group_id=False) as inner:
            b = BashOperator(task_id="b", bash_command="echo b", retries=7)
        a >> inner

    @task
    def produce():
        return [1]

    @task
    def consume(x):
        return x

    @task_group
    def etl(src):
        @task
        def clean(v):
            return v
        r = clean(src)
        return consume(r)

    @task_group(group_id="named", default_args={"retries": 0})
    def second():
        BashOperator(task_id="only", bash_command="echo")

    p = produce()
    e1 = etl(p)
    e2 = etl(p)
    s = second()
    start >> outer >> e1
    e1 >> s
    for t in [e2, s]:
        start >> t
'''

HELPERS_DAG = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator
from helpers import add_steps, make_pair
import common.steps as steps

with DAG("helpers", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    start = BashOperator(task_id="start", bash_command="echo")
    last = add_steps(dag, "load", 3)
    first, second = make_pair(dag, "pair")
    start >> first
    last >> start
    steps.fan_out(dag, start, ["x", "y"])
'''
HELPERS = '''
from airflow.operators.bash import BashOperator

def add_steps(dag, prefix, n):
    prev = None
    for i in range(n):
        t = BashOperator(task_id=f"{prefix}_{i}", bash_command=f"echo {i}", dag=dag)
        if prev is not None:
            prev >> t
        prev = t
    return prev

def make_pair(dag, name):
    a = BashOperator(task_id=f"{name}_a", bash_command="echo a", dag=dag)
    b = BashOperator(task_id=f"{name}_b", bash_command="echo b", dag=dag)
    a >> b
    return a, b
'''
COMMON_STEPS = '''
from .base import cmd

def fan_out(dag, upstream, names):
    for n in names:
        upstream >> cmd(dag, n)
'''
COMMON_BASE = '''
from airflow.operators.bash import BashOperator

def cmd(dag, name):
    return BashOperator(task_id=f"fan_{name}", bash_command=f"echo {name}", dag=dag)
'''


def write_pkg(tmp, files):
    d = tmp / "dags"
    d.mkdir(exist_ok=True)
    for n, t in files.items():
        (d / n).parent.mkdir(parents=True, exist_ok=True)
        (d / n).write_text(textwrap.dedent(t), encoding="utf-8")
    return d


def runtime_ir(tmp, d, major):
    from test_converter_stage2a_v8 import af_python
    os.environ.setdefault("AF_MIGRATION_EXECUTE", "1")
    out = tmp / "rt.json"
    subprocess.run([af_python(major), "-W", "ignore", str(SCRIPTS / "airflow_ir.py"), str(d), "--out", str(out), "--pythonpath", str(d), "--execute"], capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
    return json.loads(out.read_text(encoding="utf-8"))


def assert_matches_runtime(st, rt, fields=("group", "retries", "upstream", "type", "trigger_rule")):
    assert st["needs_execution"] == [], st["needs_execution"]
    rows = M.measure(st, rt)
    assert all(v["status"] in ("complete", "partial") and all(v["agree"].values()) for v in rows.values()), rows
    for sd in st["dags"]:
        rd = {x["task_id"]: x for x in next(x for x in rt["dags"] if x["dag_id"] == sd["dag_id"])["tasks"]}
        for t in sd["tasks"]:
            for f in fields:
                assert t[f] == rd[t["task_id"]][f], (sd["dag_id"], t["task_id"], f, t[f], rd[t["task_id"]][f])


@pytest.mark.parametrize("major", [2, 3])
def test_task_groups_and_task_group_functions_match_real_airflow(tmp_path, major):
    d = write(tmp_path, {"g.py": GROUPS})
    st = S.extract([d], major)
    assert_matches_runtime(st, runtime_ir(tmp_path, d, major))
    t = {x["task_id"]: x for x in st["dags"][0]["tasks"]}
    assert t["outer.a"]["retries"] == 4 and t["b"]["retries"] == 7 and t["start"]["retries"] == 1 and "etl__1.consume" in t and t["named.only"]["retries"] == 0


@pytest.mark.parametrize("major", [2, 3])
def test_helper_modules_in_the_same_repo_that_add_tasks_are_followed(tmp_path, major):
    d = write_pkg(tmp_path, {"h.py": HELPERS_DAG, "helpers.py": HELPERS, "common/__init__.py": "", "common/steps.py": COMMON_STEPS, "common/base.py": COMMON_BASE})
    st = S.extract([d], major)
    assert_matches_runtime(st, runtime_ir(tmp_path, d, major))
    by = {x["dag_id"]: x for x in st["dags"]}
    t = {x["task_id"]: x for x in by["helpers"]["tasks"]}
    assert set(t) == {"start", "load_0", "load_1", "load_2", "pair_a", "pair_b", "fan_x", "fan_y"} and t["start"]["upstream"] == ["load_2"] and t["fan_x"]["upstream"] == ["start"]


def test_group_and_helper_dags_convert_the_same_from_static_and_runtime_ir(tmp_path):
    reps = same_conversion(tmp_path, {"g.py": GROUPS})
    assert reps["groups"]["status"] in ("converted", "deferred")


def test_helper_that_cannot_be_followed_is_needs_execution(tmp_path):
    d = write_pkg(tmp_path, {"h.py": '''
        from datetime import datetime
        from airflow import DAG
        from helpers import add_steps, missing_module_fn
        from not_in_repo import elsewhere
        with DAG("h", start_date=datetime(2024, 1, 1), schedule=None) as dag:
            add_steps(dag, "recursive")
        with DAG("h2", start_date=datetime(2024, 1, 1), schedule=None) as dag2:
            elsewhere(dag2)
    ''', "helpers.py": '''
        from airflow.operators.bash import BashOperator
        def add_steps(dag, prefix):
            BashOperator(task_id=f"{prefix}_a", bash_command="echo", dag=dag)
            add_steps(dag, prefix + "x")
    '''})
    ir = S.extract([d], 2)
    why = {n["dag_id"]: " ".join(n["reasons"]) for n in ir["needs_execution"]}
    assert ir["dags"] == [] and "recursive" in why["h"] and "elsewhere" in why["h2"]


def test_gusty_directory_is_read_as_data_without_importing_gusty(tmp_path):
    marker = tmp_path / "ran.txt"
    d = write(tmp_path, {"load.py": f'''
        # airflow dag built by gusty
        import os
        import gusty
        open({str(marker)!r}, "w").write("executed")
        dag = gusty.create_dag(os.path.join(os.path.dirname(os.path.abspath(__file__)), "gdag"), tags=["g"])
    '''})
    g = d / "gdag"
    g.mkdir()
    (g / "METADATA.yml").write_text("description: from gusty\nschedule_interval: '@daily'\ncatchup: false\ndefault_args:\n  owner: me\n  start_date: 2024-01-01\n  retries: 2\ntags: [m]\n", encoding="utf-8")
    (g / "first.yml").write_text("operator: airflow.operators.bash.BashOperator\nbash_command: echo 1\n", encoding="utf-8")
    (g / "second.yml").write_text("operator: airflow.operators.bash.BashOperator\nbash_command: echo 2\ndependencies: [first]\nretries: 5\n", encoding="utf-8")
    (g / "wait.yml").write_text("operator: airflow.sensors.filesystem.FileSensor\nfilepath: /x\npoke_interval: 30\nmode: reschedule\n", encoding="utf-8")
    ir = S.extract([d], 2)
    assert not marker.exists() and ir["needs_execution"] == [], ir["needs_execution"]
    dag = ir["dags"][0]
    t = {x["task_id"]: x for x in dag["tasks"]}
    assert dag["dag_id"] == "gdag" and dag["tags"] == ["g", "m"] and dag["timetable"]["cron"] == "0 0 * * *" and dag["catchup"] is False and dag["description"] == "from gusty"
    assert set(t) == {"first", "second", "wait", "latest_only"} and t["second"]["upstream"] == ["first"] and t["first"]["upstream"] == ["latest_only"] and t["wait"]["upstream"] == ["latest_only"]
    assert t["first"]["retries"] == 2 and t["second"]["retries"] == 5 and t["wait"]["sensor"]["poke_interval"] == 30.0 and t["wait"]["sensor"]["mode"] == "reschedule"
    assert dag["static"]["status"] == "partial" and any("gusty itself was not run" in n for n in dag["static"]["notes"])


def test_gusty_layouts_the_reader_does_not_recognise_are_needs_execution(tmp_path):
    d = write(tmp_path, {"a.py": '''
        # airflow
        import os
        import gusty
        gusty.create_dag(os.environ["GUSTY_DIR"])
        for n in ["x", "y"]:
            gusty.create_dag(os.path.join(os.path.dirname(__file__), n))
    ''', "b.py": '''
        # airflow
        import os
        import gusty
        gusty.create_dag(os.path.join(os.path.dirname(__file__), "withgroup"))
        gusty.create_dag(os.path.join(os.path.dirname(__file__), "withsql"), latest_only=False)
    '''})
    (d / "withgroup" / "sub").mkdir(parents=True)
    (d / "withgroup" / "t.yml").write_text("operator: airflow.operators.bash.BashOperator\nbash_command: x\n", encoding="utf-8")
    (d / "withsql").mkdir()
    (d / "withsql" / "q.sql").write_text("select 1", encoding="utf-8")
    ir = S.extract([d], 2)
    reasons = " | ".join(r for n in ir["needs_execution"] for r in n["reasons"])
    assert ir["dags"] == [] and "environment variable" in reasons and "inside a loop" in reasons and "task group folder sub/" in reasons and "task file q.sql" in reasons


SCOPES = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator

with DAG("sc", start_date=datetime(2024, 1, 1), schedule=None) as dag:
    s = BashOperator(task_id="s", bash_command="x").as_setup()
    t = BashOperator(task_id="t", bash_command="x").as_teardown(setups=s)
    with s >> t:
        a = BashOperator(task_id="a", bash_command="x")
        b = BashOperator(task_id="b", bash_command="x")
        c = BashOperator(task_id="c", bash_command="x")
        a >> b
    s2 = BashOperator(task_id="s2", bash_command="x").as_setup()
    t2 = BashOperator(task_id="t2", bash_command="x").as_teardown()
    with s2:
        d = BashOperator(task_id="d", bash_command="x")
    with t2:
        e = BashOperator(task_id="e", bash_command="x")
'''

NO_SCHEDULE = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator
with DAG("nosched", start_date=datetime(2024, 1, 1)) as dag:
    BashOperator(task_id="a", bash_command="x")
'''


@pytest.mark.parametrize("major", [2, 3])
def test_setup_teardown_scopes_and_the_default_schedule_match_real_airflow(tmp_path, major):
    d = write(tmp_path, {"sc.py": SCOPES, "ns.py": NO_SCHEDULE})
    st = S.extract([d], major)
    assert_matches_runtime(st, runtime_ir(tmp_path, d, major), fields=("upstream", "is_setup", "is_teardown", "trigger_rule"))
    by = {x["dag_id"]: x for x in st["dags"]}
    assert by["nosched"]["timetable"]["kind"] == ("delta" if major == 2 else "manual")


def test_looped_or_mapped_task_group_functions_are_needs_execution(tmp_path):
    ir = extract(tmp_path, {"g.py": '''
        from airflow import DAG
        from airflow.decorators import task, task_group
        with DAG("lg", schedule=None) as dag:
            @task_group
            def grp(x):
                @task
                def t(y):
                    return y
                t(x)
            grp.expand(x=[1, 2])
            grp.loop(max_iterations=3)
    '''})
    assert ir["dags"] == [] and any("task group function" in r for r in ir["needs_execution"][0]["reasons"])
