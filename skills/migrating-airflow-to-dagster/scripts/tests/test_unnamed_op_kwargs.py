"""PythonOperator passes a callable without **kwargs only the op_kwargs it names: Airflow merges op_kwargs into the context and filters by the
signature, so `def f(): ...` with `op_kwargs={"x": 1}` runs. The converted code used to call f(x=1) and raise TypeError (the public repo
foospidy/cryptoflow: 183 DAGs). Read statically, converted, then run in a subprocess."""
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
from airflow import DAG
from airflow.operators.python import PythonOperator

def no_params():
    return "ran"

def one_param(amount):
    return amount

def positional_then_kw(a, b="default"):
    return [a, b]

def takes_kwargs(**kwargs):
    return kwargs["extra"]

with DAG("d", start_date=pendulum.datetime(2024, 1, 1), schedule=None):
    PythonOperator(task_id="no_params", python_callable=no_params, op_kwargs={"dip_price": "0.0", "amount_usd": "5"})
    PythonOperator(task_id="one_param", python_callable=one_param, op_kwargs={"amount": "5", "dip_price": "0.0"})
    PythonOperator(task_id="positional_then_kw", python_callable=positional_then_kw, op_args=["x"], op_kwargs={"a": "dup", "b": "y", "z": 1})
    PythonOperator(task_id="takes_kwargs", python_callable=takes_kwargs, op_kwargs={"extra": "kept"})
'''

RUN = textwrap.dedent('''
    import json, sys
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


def test_op_kwargs_the_callable_does_not_name_are_dropped_as_in_airflow(tmp_path):
    d = tmp_path / "dags"
    d.mkdir()
    (d / "d.py").write_text(DAG, encoding="utf-8")
    ir, rep = tmp_path / "ir.json", tmp_path / "report.json"
    for args in ([str(SCRIPTS / "static_ir.py"), str(d), "--out", str(ir)],
                 [str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(tmp_path / "p" / "pkg" / "defs"), "--report", str(rep)]):
        r = subprocess.run([sys.executable, *args], capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, r.stderr
    assert json.loads(rep.read_text(encoding="utf-8"))["dags"]["d"]["status"] == "converted"
    src = (tmp_path / "p" / "pkg" / "defs" / "d.py").read_text(encoding="utf-8")
    assert "_af_no_params()" in src and "_af_one_param(amount='5')" in src
    assert "_af_positional_then_kw('x', b='y')" in src              # op_args filled `a`, so op_kwargs' `a` is dropped (Airflow's signature filter); `z` too
    assert "call_with_context(_af_takes_kwargs" in src               # a **kwargs callable still gets everything
    r = subprocess.run([sys.executable, "-c", RUN], cwd=tmp_path / "p", capture_output=True, text=True, encoding="utf-8")
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("RESULT=")), None)
    assert line, r.stderr[-2000:]
    got = json.loads(line.split("=", 1)[1])
    assert set(got) == {"no_params", "one_param", "positional_then_kw", "takes_kwargs"}
    assert not [v for v in got.values() if isinstance(v, str) and v.startswith("FAILED")], got   # used to be TypeError: unexpected keyword argument
