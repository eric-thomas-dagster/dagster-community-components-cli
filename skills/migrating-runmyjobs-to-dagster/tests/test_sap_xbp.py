"""The converter's SAP output, run for real (dg.materialize) against a fake XBP system written from SAP's interface documentation."""
from __future__ import annotations

import sys
from pathlib import Path

import dagster as dg
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
from xbp_fake import FakeXbpSystem  # noqa: E402

from runmyjobs_to_dagster.convert import convert  # noqa: E402
from runmyjobs_to_dagster.extract_car import load_car  # noqa: E402

CAR_P2P = Path(__file__).parent / "fixtures/car_plan_to_produce"


def _converted_sap_component(with_variant: bool = False, output: str = "components"):
    import dagster_community_components as dcc
    r = convert(load_car(CAR_P2P)[0], output=output)
    doc = next(d for k, v in r.files.items() if k.endswith("defs.yaml") for d in v.split("\n---\n")
               if "SapJobTriggerAssetComponent" in d and (not with_variant or "variant_name" in d))
    attrs = yaml.safe_load(doc)["attributes"]
    cls = dcc._load_real_class("SapJobTriggerAssetComponent")
    allowed = set(cls.model_fields)
    attrs = {k: v for k, v in attrs.items() if k in allowed}
    assert attrs.pop("dry_run") == "{{ env.RMJ_DRY_RUN == '1' }}"      # Dagster resolves this template at load time; here the component is built directly, so: false
    attrs.update(poll_interval_seconds=0.001, timeout_seconds=1)
    return cls(**attrs), sys.modules[cls.__module__], attrs


def _run(system: FakeXbpSystem, monkeypatch, **kw):
    comp, mod, _ = _converted_sap_component(**kw)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    asset = comp.build_defs(context=None).assets[0]
    return dg.materialize([asset], resources={"sap_rfc": system}, raise_on_error=False)


def test_the_converter_gives_the_component_the_documented_xbp_status_codes():
    _, _, attrs = _converted_sap_component()
    assert attrs["job_name"] and attrs["program_name"] == "RSUSR000" and attrs["sap_rfc_resource_key"] == "sap_rfc"
    assert "F" in attrs["success_statuses"] and "A" in attrs["failure_statuses"]


def test_a_job_runs_to_completion_against_the_documented_interface(monkeypatch):
    system = FakeXbpSystem(statuses=["S", "R", "F"])
    result = _run(system, monkeypatch)
    assert result.success
    assert system.names()[:2] == ["BAPI_XMI_LOGON", "BAPI_XBP_JOB_OPEN"] and system.names()[-1] == "BAPI_XMI_CLOSE"


def test_the_component_uses_only_documented_xbp_calls(monkeypatch):
    """Registry 0.10.188 uses only calls SAP's XBP documentation has (0.10.177 did not: it called BAPI_XBP_JOB_ADD_STEP and others and failed at logon)."""
    import inspect
    import re

    from xbp_fake import DOCUMENTED

    _, mod, _ = _converted_sap_component()
    used = set(re.findall(r'conn\.call\(\s*"(BAPI_XBP_\w+|BAPI_XMI_\w+)"', inspect.getsource(mod)))
    assert used and used - set(DOCUMENTED) == set()


@pytest.mark.parametrize("output", ["components", "python"])
def test_the_abap_variant_reaches_the_documented_add_step_call(monkeypatch, output):
    """3 of the 7 SAP_AbapRun calls in the fixture name an ABAP variant; it is sent as ABAP_VARIANT_NAME (both outputs write the same component)."""
    system = FakeXbpSystem(statuses=["F"])
    _, _, attrs = _converted_sap_component(with_variant=True, output=output)
    assert _run(system, monkeypatch, with_variant=True, output=output).success
    step = next(kw for n, kw in system.calls if n == "BAPI_XBP_JOB_ADD_ABAP_STEP")
    assert step["ABAP_VARIANT_NAME"] == attrs["variant_name"] and attrs["variant_name"].startswith("DEMO")
