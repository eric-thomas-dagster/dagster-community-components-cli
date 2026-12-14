import json
from dataclasses import asdict

from ssis_to_dagster.parser import load

from conftest import FIX


def _dump(proj):
    return json.dumps(asdict(proj), default=str)


def test_project_folder_dtproj_and_ispac_read_the_same_project():
    a, b, c = load(FIX / "wwi_daily_etl"), load(FIX / "wwi_daily_etl" / "Daily ETL.dtproj"), load(FIX / "Daily ETL.ispac")
    for p in (a, b, c):
        assert p.name == "Daily ETL" and list(p.packages) == ["DailyETLMain.dtsx"]
        assert sorted(x.name for x in p.connections) == ["WWI_DW_Destination_DB", "WWI_Source_DB"]
        assert p.packages["DailyETLMain.dtsx"].entry_point


def test_wwi_control_flow_and_data_flow():
    pkg = load(FIX / "wwi_daily_etl").packages["DailyETLMain.dtsx"]
    top = [c.name for c in pkg.root.children]
    assert top == ["Calculate ETL Cutoff Time backup", "Ensure Date Dimension includes current year", "Trim Any Milliseconds",
                   "Load City Dimension", "Load Customer Dimension"]
    city = pkg.root.children[3]
    assert city.kind == "Sequence" and len(city.children) == 6 and len(city.constraints) == 5
    lk = city.children[1]
    assert lk.kind == "ExecuteSQL" and lk.props["ResultType"] == "ResultSetType_SingleRow"
    assert lk.props["results"] == [("LineageKey", "User::LineageKey")]
    assert [b["variable"] for b in lk.props["params"]] == ["User::TableName", "User::TargetETLCutoffTime"]
    df = city.children[4].dataflow
    assert sorted(c.cls for c in df.components.values()) == ["OleDbDestination", "OleDbSource"] and len(df.paths) == 1
    src = next(c for c in df.components.values() if c.cls == "OleDbSource")
    assert "WITH RESULT SETS" in src.props["SqlCommand"] and src.props["ParameterMapping"].count("{") == 2


def test_secrets_never_reach_the_model():
    proj = load(FIX / "cookbook")
    d = _dump(proj)
    assert "not-a-real-secret" not in d and "AQAAANCMnd8BFdERjHoAwE" not in d
    assert any("cmgr_Source: Password" in s for s in proj.secrets) and any("ServerPassword" in s for s in proj.secrets)
    assert any("SmtpPassword" in s for s in proj.secrets)
    env = proj.environments[0]
    assert env.name == "Dev" and env.folder == "ETL"
    assert {v.name: v.sensitive for v in env.variables} == {"InboundFolder": False, "SmtpPassword": True}
    assert next(v for v in env.variables if v.name == "SmtpPassword").value is None
    assert env.references["$Project::InboundFolder"] == "InboundFolder"


def test_format_6_package_with_guid_class_ids_and_assembly_task_names():
    pkg = load(FIX / "cookbook").packages["Legacy2012.dtsx"]
    assert pkg.format_version == 6
    clear, df = pkg.root.children
    assert clear.kind == "ExecuteSQL" and df.kind == "DataFlow"
    assert sorted(c.cls for c in df.dataflow.components.values()) == ["DerivedColumn", "OleDbDestination", "OleDbSource"]


def test_parameters_connection_expressions_handlers_and_disabled_tasks():
    proj = load(FIX / "cookbook")
    params = {p.name: p for p in proj.params}
    assert params["InboundFolder"].value == "C:\\SSIS2016Cookbook\\Inbound" and params["SmtpPassword"].sensitive
    dw = next(c for c in proj.connections if c.name == "cmgr_DW")
    assert dw.expressions == {"ConnectionString": "@[$Project::Cmgr_DW]"}
    v = proj.packages["ValidateFiles.dtsx"]
    assert list(v.root.handlers) == ["OnError"] and v.root.constraints[0].value == 1
    assert "public void Main()" in v.root.children[0].props["source"]
    m = proj.packages["Master.dtsx"]
    assert [c.name for c in m.root.children if c.disabled] == ["Compress Archive"]
    ep = next(c for c in m.root.children if c.name == "Run LoadProducts")
    assert ep.props["PackageName"] == "LoadProducts.dtsx" and ep.props["assignments"][0]["BindedVariableOrParameterName"] == "User::BatchId"
    fe = proj.packages["ArchiveFiles.dtsx"].root.children[0]
    assert fe.kind == "ForEach" and fe.props["enumerator_expressions"] == {"Directory": "@[$Project::InboundFolder]"}
    assert fe.props["mappings"] == [(0, "User::CurrentFile")]
    lp = proj.packages["ArchiveFiles.dtsx"].root.children[1]
    assert lp.kind == "ForLoop" and lp.props["EvalExpression"] == "@Day <= 3"
