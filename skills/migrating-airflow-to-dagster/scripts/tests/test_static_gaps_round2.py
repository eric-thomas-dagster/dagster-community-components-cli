"""Shapes the public corpus showed deferring to the execution path, now read statically: `pendulum.duration` as a timedelta, `Label(...)` inside
dependency chains, `CronTriggerTimetable` schedules and asset-alias schedules (linked to the task whose outlets name the alias). Plus
`corpus_counts.py`, the counts-only measurement for private corpora."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).parent.parent
sys.path.insert(0, str(SCRIPTS))
import corpus_counts  # noqa: E402

DAGS = '''
import pendulum
from airflow import DAG
from airflow.sdk import Asset, AssetAlias, task
from airflow.operators.empty import EmptyOperator
from airflow.utils.edgemodifier import Label
from airflow.timetables.trigger import CronTriggerTimetable

with DAG("labels", start_date=pendulum.datetime(2024, 1, 1), schedule=CronTriggerTimetable("15 6 * * *", timezone="UTC"),
         default_args={"retries": 2, "retry_delay": pendulum.duration(minutes=5)}):
    a = EmptyOperator(task_id="a")
    j = EmptyOperator(task_id="j")
    for o in ["x", "y"]:
        t = EmptyOperator(task_id=o)
        a >> Label(o) >> t >> j

with DAG("producer", start_date=pendulum.datetime(2024, 1, 1), schedule=None):
    @task(outlets=[AssetAlias("my-alias")])
    def produce(*, outlet_events):
        outlet_events[AssetAlias("my-alias")].add(Asset("s3://b/k"))
    produce()

with DAG("consumer", start_date=pendulum.datetime(2024, 1, 1), schedule=[AssetAlias("my-alias")]):
    EmptyOperator(task_id="c")
'''


def _run(tmp_path, src):
    d = tmp_path / "dags"
    d.mkdir()
    (d / "d.py").write_text(src, encoding="utf-8")
    ir, rep = tmp_path / "ir.json", tmp_path / "report.json"
    for args in ([str(SCRIPTS / "static_ir.py"), str(d), "--out", str(ir)],
                 [str(SCRIPTS / "convert_ir.py"), str(ir), "--out-dir", str(tmp_path / "p" / "pkg" / "defs"), "--report", str(rep)]):
        r = subprocess.run([sys.executable, *args], capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, r.stderr
    return json.loads(ir.read_text(encoding="utf-8")), json.loads(rep.read_text(encoding="utf-8")), tmp_path / "p" / "pkg" / "defs"


def test_the_four_shapes_are_read_statically_and_convert(tmp_path):
    ir, rep, defs = _run(tmp_path, DAGS)
    assert not ir.get("needs_execution")
    dags = {d["dag_id"]: d for d in ir["dags"]}
    lab = dags["labels"]
    assert lab["timetable"]["kind"] == "cron_trigger" and lab["timetable"]["cron"] == "15 6 * * *"
    ups = {t["task_id"]: sorted(t.get("upstream", [])) for t in lab["tasks"]}
    assert ups == {"a": [], "x": ["a"], "y": ["a"], "j": ["x", "y"]}                 # a >> Label(o) >> t is a >> t
    assert "cron_schedule='15 6 * * *'" in (defs / "labels.py").read_text(encoding="utf-8")
    assert "delay=300" in (defs / "labels.py").read_text(encoding="utf-8")                            # pendulum.duration(minutes=5)
    con = dags["consumer"]["timetable"]
    assert con["kind"] == "asset_triggered" and con["assets"] == ["my-alias"] and con["asset_aliases"] == ["my-alias"]
    assert [t["outlets"] for t in dags["producer"]["tasks"]] == [["my-alias"]]
    c = rep["dags"]["consumer"]
    assert c["status"] == "converted" and c["triggers"] == ["my-alias"]
    assert any("asset alias" in x["reason"] and x["kind"] == "degraded" for x in c["caveats"])


def test_reasons_are_shared_without_project_names():
    n = corpus_counts.normalize_reason
    assert n("task legacy: subdag: call to make_subdag(...)") == "task <name>: subdag: call to <name>(...)"
    assert n("line 85: a call that is not a task inside a dependency expression") == "line N: a call that is not a task inside a dependency expression"
    assert n("default_args['retry_delay'] is not a literal (call to pendulum.duration(...))") == "default_args[<key>] is not a literal (call to pendulum.duration(...))"
    assert n("@dag function hello_world_dag is defined inside a loop, condition or function") == "@dag function <name> is defined inside a loop, condition or function"
    assert n("registers DAGs through globals() (the DAG objects are built by code the reader does not follow)").startswith("registers DAGs through globals()")


def test_corpus_counts_prints_counts_only(tmp_path, capsys):
    d = tmp_path / "secret_dags"
    d.mkdir()
    (d / "payroll_export.py").write_text(DAGS + '''
def make_secret_thing(n):
    return DAG(n)
make_secret_thing(f"x_{1}")
''', encoding="utf-8")
    assert corpus_counts.main([str(d), "--reasons", "5"]) == 0
    out = capsys.readouterr().out
    res = json.loads(out)
    assert res["total"]["dags_read"] == 3 and res["total"]["converted"] == 3 and res["total"]["stub_tasks"] == 0
    for private in ("payroll", "secret", "labels", "producer", "my-alias", "make_secret_thing"):
        assert private not in out
