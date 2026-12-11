"""A DAG file whose path holds a backslash sequence Python reads as an escape (`dags\\xcom.py` on Windows) and whose text is UTF-8 beyond
ASCII converts; before, the generated module's docstring did not compile and Windows' ANSI code page could not read the file."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).parent.parent

DAG = '''# -*- coding: utf-8 -*-
"""Exporte les données — 数据 “quoted”."""
from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator

with DAG("xcom_test", start_date=datetime(2024, 1, 1), schedule=None):
    BashOperator(task_id="say", bash_command="echo 'héllo — 你好'")
'''


def test_backslash_path_and_utf8_text_convert(tmp_path):
    d = tmp_path / "dags" / "uwiki"
    d.mkdir(parents=True)
    (d / "xcom.py").write_text(DAG, encoding="utf-8")
    ir, rep = tmp_path / "ir.json", tmp_path / "report.json"
    env = {k: v for k, v in __import__("os").environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    for args in ([str(SCRIPTS / "static_ir.py"), str(tmp_path / "dags"), "--out", str(ir)],
                 [str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(tmp_path / "p" / "pkg" / "defs"), "--report", str(rep)]):
        r = subprocess.run([sys.executable, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        assert r.returncode == 0, r.stderr
    data = json.loads(ir.read_text(encoding="utf-8"))
    data["dags"][0]["file"] = "uwiki\\xcom.py"                         # the path as the reader records it on Windows
    ir.write_text(json.dumps(data), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(tmp_path / "q" / "pkg" / "defs"), "--report", str(rep)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    assert r.returncode == 0, r.stderr
    d_ = json.loads(rep.read_text(encoding="utf-8"))["dags"]["xcom_test"]
    assert d_["status"] == "converted", d_
    src = (tmp_path / "q" / "pkg" / "defs" / "xcom_test.py").read_text(encoding="utf-8")
    assert "uwiki/xcom.py" in src and "héllo — 你好" in src
