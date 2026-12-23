"""elision.py: the general removal-safety gate and the Dataproc cluster-lifecycle collapse. Output is run only against recording fakes of the google-cloud client; nothing touches a service."""
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import elision as EL  # noqa: E402
from test_provider_ops import op, ir_of  # noqa: E402,F401
from test_registry_resources import _convert, _load, reg207, fake_google_api_core  # noqa: E402,F401
from test_registry_resources_194 import _fake_module, _mod, _reason  # noqa: E402,F401
from test_convert_ir import dag, task  # noqa: E402

dg = pytest.importorskip("dagster")

BASE = {"project_id": "proj", "region": "us-central1", "gcp_conn_id": "gcp_p7"}
JOB = {"placement": {"cluster_name": "cl"}, "pyspark_job": {"main_python_file_uri": "gs://b/j.py"}}


def lifecycle(extra=(), delete_rule="all_done", job2=False, **ckw):
    ops = [op("mk", "DataprocCreateClusterOperator", args={**BASE, "cluster_name": "cl", "cluster_config": {}}),
           op("j1", "DataprocSubmitJobOperator", up=["mk"], args={**BASE, "job": JOB})]
    last = "j1"
    if job2:
        ops.append(op("j2", "DataprocSubmitJobOperator", up=["j1"], args={**BASE, "job": {**JOB, "pyspark_job": {"main_python_file_uri": "gs://b/k.py"}}}))
        last = "j2"
    ops.append(op("rm", "DataprocDeleteClusterOperator", up=[last], args={**BASE, "cluster_name": "cl"}, trigger_rule=delete_rule))
    return [*ops, *extra]


def _d(ops):
    return dag(ops)


# ---- the general gate -------------------------------------------------------------------------------------------------------------------
def test_gate_passes_a_plain_lifecycle_and_flags_only_an_all_success_delete():
    d = _d(lifecycle())
    g = {"mk", "j1", "rm"}
    assert EL.removal_verdict(d, "mk", g, names=("cl",), first="mk", last="rm") == ([], [])
    assert EL.removal_verdict(d, "rm", g, names=("cl",), ok_rules=("all_done",), flag_rules=("all_success",)) == ([], [])
    d2 = _d(lifecycle(delete_rule="all_success"))
    assert EL.removal_verdict(d2, "rm", g, ok_rules=("all_done",), flag_rules=("all_success",)) == ([], ["`rm` has trigger_rule=all_success"])
    b, _ = EL.removal_verdict(_d(lifecycle(delete_rule="one_failed")), "rm", g, ok_rules=("all_done",), flag_rules=("all_success",))
    assert b and "one_failed" in b[0]


@pytest.mark.parametrize("mut,needle", [
    (lambda ops: ops.append(op("use", "PythonOperator", up=["rm"], tf={"x": "{{ ti.xcom_pull(task_ids='mk') }}"})), "read the output of `mk`"),
    (lambda ops: ops.append(op("peek", "BashOperator", up=["j1"], tf={"bash_command": "gcloud dataproc clusters describe cl"})), "also named by"),
    (lambda ops: ops.append(op("mid", "BashOperator", up=["mk"], tf={"bash_command": "echo hi"})) or ops[2].update(upstream=["j1", "mid"]), "run between"),
    (lambda ops: ops.append(op("par", "BashOperator", up=["mk"], tf={"bash_command": "echo hi"})), "run while the resource exists"),
    (lambda ops: ops.append(op("after", "BashOperator", up=["rm"], trigger_rule="all_done", tf={"bash_command": "echo hi"})), "depends on the state of `rm`"),
    (lambda ops: ops[0].update(outlets=[{"uri": "x"}]), "outlets or inlets"),
    (lambda ops: ops[0].update(pool="p"), "pool"),
])
def test_gate_blocks_each_condition_with_a_named_reason(mut, needle):
    ops = lifecycle()
    mut(ops)
    d = _d(ops)
    _, col, kept = EL.collapse_dataproc(d)
    assert not col and kept and needle in kept[0]["reason"], kept


def test_collapse_rewires_edges_and_marks_first_and_last_job():
    ops = lifecycle(job2=True)
    ops.insert(0, op("start", "EmptyOperator"))
    ops[1]["upstream"] = ["start"]
    ops.append(op("after", "BashOperator", up=["rm"], tf={"bash_command": "echo done"}))
    new, col, kept = EL.collapse_dataproc(_d(ops))
    by = {t["task_id"]: t for t in new["tasks"]}
    assert set(by) == {"start", "j1", "j2", "after"} and not kept and col[0]["cluster"] == "cl"
    assert by["j1"]["upstream"] == ["start"] and by["j2"]["upstream"] == ["j1"] and by["after"]["upstream"] == ["j2"]
    assert by["j1"]["_dp_fold"]["create"]["task_id"] == "mk" and "delete" not in by["j1"]["_dp_fold"]
    assert by["j2"]["_dp_fold"]["delete"]["task_id"] == "rm" and "create" not in by["j2"]["_dp_fold"]


def test_parallel_jobs_and_a_second_create_are_kept_with_a_reason():
    ops = lifecycle()
    ops.insert(2, op("j1b", "DataprocSubmitJobOperator", up=["mk"], args={**BASE, "job": JOB}))
    ops[3]["upstream"] = ["j1", "j1b"]
    _, col, kept = EL.collapse_dataproc(_d(ops))
    assert not col and "one after another" in kept[0]["reason"]


def test_no_create_means_nothing_to_do():
    d = _d([op("j", "DataprocSubmitJobOperator", args={**BASE, "job": JOB})])
    assert EL.collapse_dataproc(d) == (d, [], [])


# ---- the converter ----------------------------------------------------------------------------------------------------------------------
def _fakes(monkeypatch, fail_job=False):
    fake_google_api_core(monkeypatch)
    seen = {"events": [], "jobs": []}
    NotFound = sys.modules["google.api_core.exceptions"].NotFound
    present = {"cl": False}
    state = lambda n: types.SimpleNamespace(name=n)

    class Op:
        def __init__(self, v=None):
            self.v = v

        def result(self, timeout=None):
            return self.v

    class Cluster:
        def get_cluster(self, project_id, region, cluster_name):
            if not present[cluster_name]:
                raise NotFound("no")
            return types.SimpleNamespace(status=types.SimpleNamespace(state=state("RUNNING")))

        def create_cluster(self, project_id, region, cluster):
            seen["events"].append("create")
            present[cluster["cluster_name"]] = True
            return Op(types.SimpleNamespace(status=types.SimpleNamespace(state=state("RUNNING"))))

        def delete_cluster(self, project_id, region, cluster_name):
            seen["events"].append("delete")
            return Op()

    class Job:
        def submit_job(self, project_id, region, job):
            seen["events"].append("job")
            seen["jobs"].append(job)
            return types.SimpleNamespace(reference=types.SimpleNamespace(job_id="j1"), status=types.SimpleNamespace(state=state("ERROR" if fail_job else "DONE"), details="boom"), driver_output_resource_uri=None)

    DR = _mod("dataproc_resource").DataprocResource
    monkeypatch.setattr(DR, "_cluster_client", lambda self, region: Cluster())
    monkeypatch.setattr(DR, "_job_client", lambda self, region: Job())
    return seen


def test_converter_folds_the_lifecycle_into_the_job_steps_and_runs_it_against_a_recording_fake(tmp_path, monkeypatch, reg207):
    rep = _convert(tmp_path, ir_of(*lifecycle(job2=True)), "pkgel1")["dags"]["d1"]
    assert rep["output"] == "components" and rep["registry_resources"] == ["gcp_p7__dataproc"]
    assert [k[0] for k in rep["keys"]] == ["d1__j1", "d1__j2"]                      # create and delete are not assets
    steps = (tmp_path / "pkgel1" / "defs" / "d1" / "d1_steps.py").read_text(encoding="utf-8")
    assert steps.count("ensure_cluster") == 1 and steps.count("delete_cluster") == 1 and "finally:" in steps
    assert _reason(rep, "lifecycle collapsed into this step")
    seen = _fakes(monkeypatch)
    defs = _load(tmp_path, "pkgel1")
    res = dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources)
    assert res.success and seen["events"] == ["create", "job", "job", "delete"]


def test_the_folded_delete_runs_when_the_job_fails(tmp_path, monkeypatch, reg207):
    _convert(tmp_path, ir_of(*lifecycle()), "pkgel2")
    seen = _fakes(monkeypatch, fail_job=True)
    defs = _load(tmp_path, "pkgel2")
    res = dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources, raise_on_error=False)
    assert not res.success and seen["events"] == ["create", "job", "delete"]


def test_an_all_success_delete_is_collapsed_with_a_caveat_and_a_blocked_lifecycle_keeps_every_task(tmp_path, reg207):
    rep = _convert(tmp_path, ir_of(*lifecycle(delete_rule="all_success")), "pkgel3")["dags"]["d1"]
    assert _reason(rep, "trigger_rule=all_success") and [k[0] for k in rep["keys"]] == ["d1__j1"]
    ops = lifecycle(extra=[op("peek", "BashOperator", up=["j1"], tf={"bash_command": "gcloud dataproc clusters describe cl"})])
    (tmp_path / "b").mkdir()
    rep2 = _convert(tmp_path / "b", ir_of(*ops), "pkgel4")["dags"]["d1"]
    reasons = [c["reason"] for c in rep2["caveats"] if "not collapsed" in c["reason"]]
    assert reasons and "also named by" in reasons[0]
