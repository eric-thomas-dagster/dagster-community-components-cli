"""Operating a converted factory: activity timeouts, tumbling window dependencies, delay and concurrency, global parameters, linked services as resources, and
data flow Assert / Validation as asset checks."""
import json
import threading

import pytest

from adf_to_dagster.convert import convert
from adf_to_dagster.loader import load
from adf_to_dagster.runtime import AdfTimeout, Ctx, Out, run_activities


def _ctx():
    return Ctx("p", {}, {}, {}, log=lambda m: None)


# ---- activity timeouts ----------------------------------------------------------------------------------------------------------------------------------

def test_an_activity_past_its_policy_timeout_fails_and_is_retried(monkeypatch):
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setattr("adf_to_dagster.runtime.time.sleep", lambda s: None)          # the retry interval, not the activity
    calls = []

    def slow(ctx, item):
        calls.append(1)
        threading.Event().wait(1.5)
        return Out()

    ctx = _ctx()
    with pytest.raises(AdfTimeout, match="timeout of 1 seconds"):
        run_activities(ctx, None, [("Slow", [], slow, {"timeout": 1, "retry": 1})])
    assert ctx.statuses["Slow"] == "Failed" and len(calls) == 2


def test_an_activity_within_its_timeout_succeeds_and_its_error_is_kept(monkeypatch):
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    ctx = _ctx()
    run_activities(ctx, None, [("Quick", [], lambda c, i: Out({"x": 1}), {"timeout": 5})])
    assert ctx.statuses["Quick"] == "Succeeded" and ctx.outputs["Quick"]["x"] == 1

    def bad(c, i):
        raise ValueError("nope")

    with pytest.raises(ValueError, match="nope"):
        run_activities(_ctx(), None, [("Bad", [], bad, {"timeout": 5})])


def _fx(tmp_path, acts, *, triggers=(), factory=None, linked=(), name="P", params=None):
    fx = tmp_path / "f"
    for sub in ("pipeline", "trigger", "linkedService", "factory"):
        (fx / sub).mkdir(parents=True, exist_ok=True)
    (fx / "pipeline" / f"{name}.json").write_text(json.dumps({"name": name, "properties": {"activities": acts, "parameters": params or {}}}))
    for t in triggers:
        (fx / "trigger" / f"{t['name']}.json").write_text(json.dumps(t))
    for ls in linked:
        (fx / "linkedService" / f"{ls['name']}.json").write_text(json.dumps(ls))
    if factory:
        (fx / "factory" / "fac.json").write_text(json.dumps(factory))
    return convert(load(fx), pkg="p")


def test_the_policy_timeout_reaches_the_runner_only_under_12_hours(tmp_path):
    def wait(name, timeout):
        return {"name": name, "type": "Wait", "policy": {"timeout": timeout}, "typeProperties": {"waitTimeInSeconds": 1}}

    result = _fx(tmp_path, [wait("Short", "0.00:10:00"), {**wait("Default", "0.12:00:00"), "dependsOn": [{"activity": "Short", "dependencyConditions": ["Succeeded"]}]}])
    assert "'Short', [], " in result.code and "{'timeout': 600}" in result.code
    assert result.code.count("'timeout':") == 1
