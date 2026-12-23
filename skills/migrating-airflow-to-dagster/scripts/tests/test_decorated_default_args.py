"""A @task callable gets the parameters its call leaves out from the DAG's and task group's default_args: Airflow's DecoratedOperator._hook_apply_defaults
copies them into op_kwargs. The static reader used to drop them, so the converted call raised TypeError (astronomer/webinar-task-groups telephone_game_1).
Classic PythonOperator does not do this. Read statically, converted, then run in a subprocess."""
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("dagster")
SCRIPTS = Path(__file__).parent.parent

DAG = '''
import pendulum
from airflow.decorators import dag, task, task_group
from airflow.operators.python import PythonOperator


@task
def repeat(times, word):
    return word * times


def classic(times=1):
    return times


@dag(start_date=pendulum.datetime(2024, 1, 1), schedule=None, default_args={"times": 1, "retries": 0})
def d():
    @task
    def start():
        return "ab"

    @task_group(default_args={"times": 2})
    def outer(w):
        x = repeat.override(task_id="t1")(word=w)

        @task_group(group_id="inner", default_args={"times": 3})
        def inner(v):
            return repeat.override(task_id="t2")(word=v)

        return inner(x)

    y = outer(start())
    repeat.override(task_id="own")(word="z", times=4)
    repeat.override(task_id="dag_level")(word="q")
    PythonOperator(task_id="classic", python_callable=classic)


d()
'''

RUN = textwrap.dedent('''
    import json
    import dagster as dg
    import pkg.defs.d as m
    assets = [a for a in vars(m).values() if isinstance(a, dg.AssetsDefinition)]
    res = dg.materialize(assets, raise_on_error=False)
    out = {}
    for ev in res.all_events:
        if ev.event_type_value == "STEP_FAILURE":
            out[ev.step_key] = "FAILED: " + str(ev.event_specific_data.error.message)[:200]
    for a in assets:
        for k in a.keys:
            try:
                out[k.path[-1]] = res.output_for_node(a.node_def.name, a.get_output_name_for_asset_key(k))
            except Exception:
                pass
    print("RESULT=" + json.dumps(out, default=str))
''')


def test_decorated_task_parameters_come_from_default_args(tmp_path):
    dd = tmp_path / "dags"
    dd.mkdir()
    (dd / "d.py").write_text(DAG, encoding="utf-8")
    ir, rep = tmp_path / "ir.json", tmp_path / "report.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(dd), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    tasks = {t["task_id"]: t for t in json.loads(ir.read_text(encoding="utf-8"))["dags"][0]["tasks"]}
    assert tasks["outer.t1"]["op_kwargs"]["times"] == 2                 # the group's default_args win over the DAG's
    assert tasks["outer.inner.t2"]["op_kwargs"]["times"] == 3           # the inner group's win over the outer's
    assert tasks["own"]["op_kwargs"]["times"] == 4                      # the call's own argument wins
    assert tasks["dag_level"]["op_kwargs"]["times"] == 1                # the DAG's default_args
    assert "times" not in tasks["classic"]["op_kwargs"]                 # classic PythonOperator: Airflow does not do this
    assert "retries" not in tasks["dag_level"]["op_kwargs"]             # only keys that name a parameter
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--output", "python", "--out-dir", str(tmp_path / "p" / "pkg" / "defs"), "--report", str(rep)],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    r = subprocess.run([sys.executable, "-c", RUN], cwd=tmp_path / "p", capture_output=True, text=True, encoding="utf-8")
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("RESULT=")), None)
    assert line, r.stderr[-2000:]
    got = json.loads(line.split("=", 1)[1])
    assert not [v for v in got.values() if isinstance(v, str) and v.startswith("FAILED")], got
    src = (tmp_path / "p" / "pkg" / "defs" / "d.py").read_text(encoding="utf-8")
    assert "_af_outer_t1(word=_v_outer_start, times=2)" in src and "times=3)" in src
    assert "_af_own(word='z', times=4)" in src and "_af_dag_level(word='q', times=1)" in src
    assert "_af_classic()" in src
