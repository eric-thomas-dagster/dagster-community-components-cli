"""DatabricksWorkflowTaskGroup: Airflow runs the group as ONE Databricks job, so the converter makes it one step that submits the group as one multi-task run
(depends_on from the edges inside the group, each job cluster inlined). The run goes to a recording fake: nothing reaches a Databricks workspace."""
import importlib
import json
import subprocess
import sys
import datetime as dt

import pytest
from pathlib import Path

SCRIPTS = Path(__file__).parent.parent

DAGS = '''
from datetime import datetime
from airflow import DAG
from airflow.operators.empty import EmptyOperator
from airflow.operators.bash import BashOperator
from airflow.providers.databricks.operators.databricks import DatabricksNotebookOperator, DatabricksTaskOperator
from airflow.providers.databricks.operators.databricks_workflow import DatabricksWorkflowTaskGroup

CLUSTER = {"spark_version": "15.4.x-scala2.12", "node_type_id": "i3.xlarge", "num_workers": 2}

with DAG("wf_ok", start_date=datetime(2024, 1, 1), schedule="0 3 * * *", catchup=False) as d1:
    prep = BashOperator(task_id="prep", bash_command="echo prep")
    with DatabricksWorkflowTaskGroup(group_id="nightly", databricks_conn_id="dbx_dev", job_clusters=[{"job_cluster_key": "etl", "new_cluster": CLUSTER}],
                                     notebook_params={"run_date": "{{ ds }}"}, extra_job_params={"timeout_seconds": 3600}) as wf:
        ingest = DatabricksNotebookOperator(task_id="ingest", notebook_path="/Repos/etl/ingest", source="WORKSPACE", job_cluster_key="etl", databricks_conn_id="dbx_dev",
                                            notebook_params={"mode": "full"})
        clean = DatabricksNotebookOperator(task_id="clean", notebook_path="/Repos/etl/clean", source="WORKSPACE", job_cluster_key="etl", databricks_conn_id="dbx_dev")
        model = DatabricksTaskOperator(task_id="model", databricks_conn_id="dbx_dev", task_config={"sql_task": {"file": {"path": "/Repos/etl/model.sql"}, "warehouse_id": "abc123"}})
        [ingest, clean] >> model
    after = BashOperator(task_id="after", bash_command="echo after")
    prep >> wf >> after

with DAG("wf_kept", start_date=datetime(2024, 1, 1), schedule=None) as d2:
    with DatabricksWorkflowTaskGroup(group_id="g", databricks_conn_id="dbx_dev", job_clusters=[], jar_params=["a"]) as wf2:
        DatabricksNotebookOperator(task_id="nb", notebook_path="/x", source="WORKSPACE", job_cluster_key="missing", databricks_conn_id="dbx_dev")
'''


@pytest.fixture(scope="module")
def conv(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("wf")
    src, pkg = tmp / "dags", tmp / "proj" / "wfpkg"
    for d in (src, pkg):
        d.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (src / "wf.py").write_text(DAGS, encoding="utf-8")
    ir, rep = tmp / "ir.json", tmp / "report.json"
    r = subprocess.run([sys.executable, str(SCRIPTS / "static_ir.py"), str(src), "--out", str(ir)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--service-calls", "registry", "--out-dir", str(pkg / "defs"), "--report", str(rep)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    shims = tmp / "shims"
    r = subprocess.run([sys.executable, str(SCRIPTS / "convert_ir.py"), str(ir), "--service-calls", "shims", "--out-dir", str(shims / "defs"), "--report", str(tmp / "rep_shims.json")], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    (tmp / "shims_code.txt").write_text((shims / "defs" / "wf_ok.py").read_text(encoding="utf-8"), encoding="utf-8")
    sys.path.insert(0, str(pkg.parent))
    try:
        yield pkg, json.loads(ir.read_text(encoding="utf-8")), json.loads(rep.read_text(encoding="utf-8")), (tmp / "shims_code.txt").read_text(encoding="utf-8")
    finally:
        sys.path.remove(str(pkg.parent))
        for m in [m for m in sys.modules if m == "wfpkg" or m.startswith("wfpkg.")]:
            del sys.modules[m]


def test_the_reader_records_the_group_settings(conv):
    _pkg, ir, _rep, _sh = conv
    wf = next(d for d in ir["dags"] if d["dag_id"] == "wf_ok")["databricks_workflows"]["nightly"]
    assert wf["databricks_conn_id"] == "dbx_dev" and wf["job_clusters"][0]["job_cluster_key"] == "etl" and wf["tasks"] == ["nightly.ingest", "nightly.clean", "nightly.model"]


class _FakeJobs:
    def __init__(self):
        self.calls = []

    def submit_run_and_wait(self, body, **kw):
        self.calls.append((body, kw))
        return {"run_id": 42}


def test_the_group_is_one_step_that_submits_one_run_with_airflows_task_graph(conv):
    dg = pytest.importorskip("dagster")
    _pkg, _ir, rep, _sh = conv
    d = rep["dags"]["wf_ok"]
    assert d["status"] == "converted"
    mod = importlib.import_module("wfpkg.defs.wf_ok")
    assets = [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)]
    keys = {k.path[-1] for a in assets for k in a.keys}
    assert keys == {"prep", "nightly", "after"}                            # the three group tasks are one step
    graph = {k.path[-1]: {x.path[-1] for x in v} for a in assets for k, v in a.asset_deps.items()}
    assert graph["nightly"] == {"prep"} and graph["after"] == {"nightly"}
    fake = _FakeJobs()
    with dg.instance_for_test() as inst:
        job = dg.Definitions(assets=assets, resources={"dbx_dev__jobs": fake}).get_implicit_global_asset_job_def()
        res = job.execute_in_process(instance=inst, asset_selection=[dg.AssetKey(["wf_ok", "nightly"])], raise_on_error=True)
    assert res.success and len(fake.calls) == 1
    body = fake.calls[0][0]
    assert body["run_name"] == "wf_ok.nightly" and body["timeout_seconds"] == 3600
    t = {e["task_key"]: e for e in body["tasks"]}
    assert set(t) == {"nightly_ingest", "nightly_clean", "nightly_model"}
    assert {x["task_key"] for x in t["nightly_model"]["depends_on"]} == {"nightly_ingest", "nightly_clean"} and "depends_on" not in t["nightly_ingest"]
    assert t["nightly_ingest"]["notebook_task"]["base_parameters"]["mode"] == "full"            # the task's own params win over the group's
    assert t["nightly_clean"]["new_cluster"]["node_type_id"] == "i3.xlarge"                     # the job cluster is inlined
    assert "new_cluster" not in t["nightly_model"] and t["nightly_model"]["sql_task"]["warehouse_id"] == "abc123"
    rd = t["nightly_clean"]["notebook_task"]["base_parameters"]["run_date"]
    assert "{{" not in rd and len(rd) == 10                                                     # {{ ds }} is rendered for the run
    assert any("submits the group as one Databricks run" in c["reason"] for c in d["caveats"])


def test_a_group_it_cannot_express_stays_as_stubs_and_says_why(conv):
    _pkg, _ir, rep, _sh = conv
    d = rep["dags"]["wf_kept"]
    assert any("not converted to one Databricks run" in c["reason"] and "jar_params" in c["reason"] for c in d.get("caveats", []))


def test_with_shims_the_step_posts_the_same_run_to_runs_submit(conv):
    _pkg, _ir, _rep, shims = conv
    assert shims.count("'/api/2.1/jobs/runs/submit'") == 1 and "'run_name': 'wf_ok.nightly'" in shims and "'task_key': 'nightly_model'" in shims
