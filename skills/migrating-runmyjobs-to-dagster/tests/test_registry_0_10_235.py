"""Registry 0.10.235 round: the pin, and SAP_AbapRun's JOBCLASS passed as sap_job_trigger_asset `job_class` (0.10.235 lists it in the component's
schema and keeps SAP ids as text), run against the fake XBP system. The other 0.10.234 / 0.10.235 changes are not adopted: component-wishlist-open.md."""
from __future__ import annotations

import sys
from importlib.metadata import version
from pathlib import Path

import dagster as dg
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
from xbp_fake import FakeXbpSystem  # noqa: E402

from runmyjobs_to_dagster.convert import MIN_REGISTRY, VERIFIED_REGISTRY, _sap_step, convert  # noqa: E402
from runmyjobs_to_dagster.model import Call, Chain, Model, Step  # noqa: E402


def _ver(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split(".")[:3])


@pytest.fixture(scope="module", autouse=True)
def reg235():
    if _ver(version("dagster-community-components")) < (0, 10, 235):
        pytest.skip("dagster-community-components is older than 0.10.235")


def _model(params: dict) -> Model:
    m = Model()
    m.chains["C"] = Chain(name="C", steps=[Step(name="s", calls=[Call(name="c", process="SAP_AbapRun", params=params)])])
    return m


def test_the_pin_is_0_10_235():
    assert MIN_REGISTRY == VERIFIED_REGISTRY == "0.10.237"


@pytest.mark.parametrize("output", ["components", "python"])
def test_jobclass_is_passed_as_job_class(output):
    """Components output writes the call as a task chain `sap_job` step, python output as a SapJobTriggerAssetComponent: both take job_class."""
    r = convert(_model({"JOBNAME": "J", "ABAP_PROGRAM_NAME": "RSUSR000", "JOBCLASS": "A"}), output=output)
    docs = [yaml.safe_load(d) for k, v in r.files.items() if k.endswith("defs.yaml") for d in v.split("\n---\n")]
    if output == "python":
        (attrs,) = [d["attributes"] for d in docs if d and d["type"].endswith("SapJobTriggerAssetComponent")]
    else:
        (chain,) = [d["attributes"] for d in docs if d and d["type"].endswith("TaskChainAssetComponent")]
        (attrs,) = [st for st in chain["steps"] if st["type"] == "sap_job"]
    assert attrs["job_class"] == "A"
    notes = [n for i in r.items for n in i.notes]
    assert any("job class 'A' is passed as job_class" in n for n in notes) and not any("JOBCLASS are not passed" in n for n in notes)


def test_jobclass_reaches_the_task_chain_sap_job_step():
    from runmyjobs_to_dagster.convert import Plan
    plan = Plan.__new__(Plan)
    plan.integ = {"sap": {"target_type": "background_job", "job_name": "J", "program_name": "P", "job_class": "B"}}
    step = _sap_step(plan)
    assert step["type"] == "sap_job" and step["job_class"] == "B"


def test_the_job_class_reaches_bapi_xbp_job_open(monkeypatch):
    import dagster_community_components as dcc
    r = convert(_model({"JOBNAME": "J", "ABAP_PROGRAM_NAME": "RSUSR000", "JOBCLASS": "A"}), output="python")
    doc = next(d for k, v in r.files.items() if k.endswith("defs.yaml") for d in v.split("\n---\n") if "SapJobTriggerAssetComponent" in d)
    attrs = yaml.safe_load(doc)["attributes"]
    cls = dcc._load_real_class("SapJobTriggerAssetComponent")
    attrs = {k: v for k, v in attrs.items() if k in cls.model_fields}
    attrs.pop("dry_run")                     # a Jinja template Dagster resolves at load; the component is built directly here
    attrs.update(poll_interval_seconds=0.001, timeout_seconds=1)
    comp = cls(**attrs)
    monkeypatch.setattr(sys.modules[cls.__module__].time, "sleep", lambda s: None)
    system = FakeXbpSystem(statuses=["S", "R", "F"])
    result = dg.materialize([comp.build_defs(context=None).assets[0]], resources={"sap_rfc": system}, raise_on_error=False)
    assert result.success
    (open_kw,) = [kw for n, kw in system.calls if n == "BAPI_XBP_JOB_OPEN"]
    assert open_kw["JOBCLASS"] == "A"
