"""Redwood Software's own public RunMyJobs exports (tests/fixtures/redwood_public, Apache-2.0): what the extractor reads and what the converter says
about them. They brought four changes: an expression call parameter is flagged instead of passed as its own text, a loop over a Table becomes static
partitions, a Report definition keeps its query, and Trigger / Table / Application / Partition objects get a specific hint."""
import sys
from pathlib import Path

import pytest
from test_idiomatic import _project, _run

from runmyjobs_to_dagster.convert import CONVERTED, REVIEW, UNMAPPED, convert
from runmyjobs_to_dagster.extract_car import load_car
from runmyjobs_to_dagster.loader import ModelError, load_model
from runmyjobs_to_dagster.model import Call, Chain, Model, Param, ProcessDef, Step

PUB = Path(__file__).parent / "fixtures" / "redwood_public"
REPOS = sorted(p.name for p in PUB.iterdir() if p.is_dir())


def test_all_five_exports_are_vendored_with_their_license():
    assert REPOS == ["file-transfer-examples", "howto-webinar-scripting-introduction", "howto-webinar-scripting-part2", "useful-reports", "utility-scripts"]
    assert all((PUB / r / "LICENSE").read_text(encoding="utf-8").lstrip().startswith("Apache License") for r in REPOS)


@pytest.mark.parametrize("repo", REPOS)
@pytest.mark.parametrize("output", ["components", "python"])
def test_every_public_export_converts_and_nothing_untranslated_claims_to_be_converted(repo, output):
    model, _ = load_car(PUB / repo)
    r = convert(model, output=output)
    for it in r.items:
        if it.kind == "process_definition" and any("RedwoodScript" in n or "Report definition" in n for n in it.notes):
            assert it.status != CONVERTED, it
    assert not any(it.kind == "unparsed_object" and it.status == UNMAPPED and "no reader exists" in it.notes[0] for it in r.items), \
        [it.notes for it in r.items if it.kind == "unparsed_object"]


# ---- 1. expression call parameters -------------------------------------------------------------------------------------------------------------------

def _expr_model(value: str) -> Model:
    m = Model()
    m.processes["P"] = ProcessDef(name="P", type="os", command="echo $p1", parameters=[Param(name="p1")])
    m.chains["C"] = Chain(name="C", steps=[Step("s", [Call("c", "P", params={"p1": value})])])
    return m


@pytest.mark.parametrize("value", ["=Loop.getString('value')", "=Time.now('yyyyMMdd')", "${today}"])
def test_an_expression_parameter_is_flagged_and_not_passed_as_its_own_text(value):
    r = convert(_expr_model(value), output="components", chains="assets")
    row = next(i for i in r.items if i.kind == "process_definition")
    assert row.status == REVIEW and any("not evaluated here" in n for n in row.notes)
    assert value not in "".join(r.files.values())


def test_a_literal_parameter_is_still_converted():
    r = convert(_expr_model("2026-01-01"), output="components", chains="assets")
    assert next(i for i in r.items if i.kind == "process_definition").status == CONVERTED


# ---- 2. a loop over a Table --------------------------------------------------------------------------------------------------------------------------------

def test_a_loop_over_a_one_column_table_becomes_static_partitions_and_the_driver_goes():
    model, _ = load_car(PUB / "howto-webinar-scripting-introduction")
    assert model.tables["ScriptingIntro_LoopOverTable"] == [{"key": str(i), "value": f"entry {i}"} for i in (1, 2, 3)]
    ch = model.chains["ScriptingIntro_LoopOverTableParameter"]
    assert ch.partitions["type"] == "static" and ch.partitions["values"] == ["entry 1", "entry 2", "entry 3"] and ch.partitions["param"] == "p1"
    assert [s.name for s in ch.steps] == ["Step 2"]                              # the driver step is gone, and so is its inline definition
    assert "System_Internal_Chain22930555" not in model.processes
    sap = model.chains["ScriptingIntro_LoopOverSAPJobsTable"]                    # its driver filters rows (jobname == demo1 / demo2): named, not guessed
    assert not sap.partitions and sum("a filter in the script selects" in n for n in sap.notes) == 2


def test_a_loop_reading_several_columns_or_an_expression_of_one_is_named_not_converted(monkeypatch):
    import runmyjobs_to_dagster.extract_car as ex
    real = ex._loops
    monkeypatch.setattr(ex, "_loops", lambda m, s: None)
    raw, _ = ex.load_car(PUB / "howto-webinar-scripting-introduction")
    drv = raw.processes["System_Internal_Chain22949555"]
    drv.command = drv.command.replace("(row -> jobname.equals(row.getString(\"jobname\")))", "null")      # no row filter: the columns decide
    real(raw, set())
    sap = raw.chains["ScriptingIntro_LoopOverSAPJobsTable"]
    assert not sap.partitions and any("builds a value from column(s) jobname with an expression" in n for n in sap.notes)


def test_a_scheduled_loop_is_not_converted(monkeypatch):
    import runmyjobs_to_dagster.extract_car as ex
    real = ex._loops
    monkeypatch.setattr(ex, "_loops", lambda m, s: None)                      # extract without the loop pass, then run it with the chain scheduled
    raw, _ = ex.load_car(PUB / "howto-webinar-scripting-introduction")
    real(raw, {"ScriptingIntro_LoopOverTableParameter"})
    ch = raw.chains["ScriptingIntro_LoopOverTableParameter"]
    assert not ch.partitions and any("has a schedule" in n for n in ch.notes) and len(ch.steps) == 2


def _loop_model() -> Model:
    """What the loop pass makes of a chain whose looped step is a shell step: the row value arrives as parameter p1 (RMJ_PARAM_P1)."""
    m = Model()
    code = "import os; open('row.txt', 'w').write(os.environ['RMJ_PARAM_P1'])"
    m.processes["ROW"] = ProcessDef(name="ROW", type="os", command=f'"{sys.executable}" -c "{code}"', parameters=[Param(name="p1")])
    m.chains["L"] = Chain(name="L", steps=[Step("Step 2", [Call("row", "ROW")])],
                          partitions={"type": "static", "values": ["entry 1", "entry 2", "entry 3"], "param": "p1",
                                      "loop": {"table": "T", "column": "value", "step": "Step 2", "driver": "Step 1"}})
    return m


@pytest.mark.parametrize("output,chains", [("components", "assets"), ("components", "task"), ("python", "assets")])
def test_a_run_of_one_partition_runs_the_looped_step_with_that_rows_value(tmp_path, output, chains):
    proj = _project(tmp_path, _loop_model(), output, chains=chains)
    out = _run(proj, "print('OUT', sorted(job.partitions_def.get_partition_keys()))\n"
                     "r = job.execute_in_process(partition_key='entry 2', raise_on_error=False)\n"
                     "print('OUT', r.success, open('row.txt').read())\n")
    assert out == ["['entry 1', 'entry 2', 'entry 3']", "True entry 2"]


def test_static_partitions_need_distinct_values(tmp_path):
    (tmp_path / "m.yaml").write_text("process_definitions:\n- {name: P, type: os, command: echo}\n"
                                     "chains:\n- {name: C, steps: [{name: s, calls: [{name: c, process: P}]}], partitions: {type: static, values: [a, a]}}\n", encoding="utf-8")
    with pytest.raises(ModelError, match="distinct values"):
        load_model(tmp_path / "m.yaml")


# ---- 3. Report definitions ---------------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("output", ["components", "python"])
def test_a_report_definition_keeps_its_query_and_says_what_to_do(output):
    model, _ = load_car(PUB / "useful-reports")
    assert model.processes["Audit_UserLastLoginTimes"].report_query.startswith("select max(l.LoginDateTime), s.Name")
    assert "Report" not in model.unparsed
    r = convert(model, output=output)
    row = next(i for i in r.items if i.source == "Audit_UserLastLoginTimes")
    assert row.status == REVIEW and any("Report definition" in n and "Dagster's run history" in n for n in row.notes)
    assert "AuditSubjectLogin" in "".join(r.files.values()) + r.code


# ---- 4. the other object types ---------------------------------------------------------------------------------------------------------------------------

def test_trigger_table_application_and_partition_objects_get_a_specific_hint():
    items = {}
    for repo in ("howto-webinar-scripting-part2", "howto-webinar-scripting-introduction"):
        model, _ = load_car(PUB / repo)
        items.update({i.source.split(" x")[0]: i for i in convert(model, output="components").items if i.kind == "unparsed_object"})
    assert "governance of the scheduler itself" in items["Trigger"].notes[0] and items["Trigger"].status == UNMAPPED
    assert items["Application"].status == CONVERTED and "runmyjobs_application tag" in items["Application"].notes[0]
    assert items["Partition"].status == CONVERTED
    assert "Table" not in items and "TableDefinition" not in items                  # read: their rows drive the loop
