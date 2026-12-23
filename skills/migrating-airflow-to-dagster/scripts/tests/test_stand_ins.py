"""stand_ins.py (airflow_ir.py --stand-in-missing): a module a DAG file imports that is neither installed nor in the project gets a stand-in, so the
DAG's structure can be read; every value from it prints AF_STAND_IN(...), and imports from outside the DAG folders are never given one.
The converter marks such a DAG degraded and names the modules."""
import importlib
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).parent.parent
sys.path.insert(0, str(SCRIPTS))
import stand_ins as SI  # noqa: E402


def test_stand_ins_only_for_dag_folder_imports_and_always_visible(tmp_path, monkeypatch):
    d = tmp_path / "dags"
    d.mkdir()
    (d / "dagfile_si.py").write_text(
        "import geopandas_si_test as gpd\n"
        "from include_si.helpers import load_data, CONFIG\n"
        "from operators_si.custom import MyOperator\n"
        'x = f"s3://{CONFIG.BUCKET}/k"\n', encoding="utf-8")
    SI.install([str(d)])
    monkeypatch.syspath_prepend(str(d))
    m = importlib.import_module("dagfile_si")
    assert m.x == "s3://AF_STAND_IN(include_si.helpers.CONFIG.BUCKET)/k"
    assert repr(m.load_data) == "AF_STAND_IN(include_si.helpers.load_data)"
    assert SI.used_by(vars(m)) == ["geopandas_si_test", "include_si.helpers", "operators_si.custom"]
    try:
        import surely_missing_lib_si  # noqa: F401
        raise AssertionError("an import from outside the DAG folders got a stand-in")
    except ImportError:
        pass


def test_the_converter_marks_a_dag_read_with_stand_ins_degraded(tmp_path):
    d = tmp_path / "dags"
    d.mkdir()
    (d / "d.py").write_text("from datetime import datetime\nfrom airflow import DAG\nfrom airflow.operators.empty import EmptyOperator\n"
                            "with DAG('d', start_date=datetime(2024, 1, 1), schedule=None):\n    EmptyOperator(task_id='a')\n", encoding="utf-8")
    p = tmp_path / "ir.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(d), "--out", str(p)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    ir = json.loads(p.read_text(encoding="utf-8"))
    ir["dags"][0]["stand_ins"] = ["include.helpers"]              # as airflow_ir.py --stand-in-missing records it
    p.write_text(json.dumps(ir), encoding="utf-8")
    rep = tmp_path / "report.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(p), "--out-dir", str(tmp_path / "x" / "pkg" / "defs"), "--report", str(rep)],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    dd = json.loads(rep.read_text(encoding="utf-8"))["dags"]["d"]
    assert dd["status"] == "converted"
    assert any(c["kind"] == "degraded" and "include.helpers" in c["reason"] for c in dd.get("caveats", [])), dd


def test_the_projects_own_src_package_gets_stand_ins_for_its_imports_but_a_committed_virtualenv_does_not(tmp_path):
    """airflow_ir.py passes the project's import roots too: a src/ package the DAGs import may import a library the stock Airflow image lacks
    (kafka, psycopg), which would otherwise stop the DAG file importing at all."""
    (tmp_path / "dags").mkdir()
    (tmp_path / "src" / "projpkg_si").mkdir(parents=True)
    (tmp_path / "src" / "projpkg_si" / "__init__.py").write_text("import kafka_si_test\nPRODUCER = kafka_si_test.KafkaProducer\n", encoding="utf-8")
    venv = tmp_path / ".venv" / "lib" / "site-packages" / "venvlib_si"
    venv.mkdir(parents=True)
    (venv / "__init__.py").write_text("import other_missing_si_test\n", encoding="utf-8")
    (tmp_path / "dags" / "d_si.py").write_text("from projpkg_si import PRODUCER\n", encoding="utf-8")
    code = ("import sys, importlib; sys.path[:0] = [*sys.argv[1:4], sys.argv[6]]; import stand_ins as SI; SI.install([sys.argv[4], sys.argv[5]])\n"
            "m = importlib.import_module('d_si'); print(repr(m.PRODUCER))\n"
            "try:\n    import venvlib_si\n    print('venv-stand-in')\nexcept ImportError:\n    print('venv-fails')\n")
    r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(tmp_path / "dags"), str(tmp_path / "src"), str(tmp_path / "dags"), str(tmp_path), str(venv.parent)],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["AF_STAND_IN(kafka_si_test.KafkaProducer)", "venv-fails"], (r.stdout, r.stderr)
