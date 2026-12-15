"""Both export forms read into the same model."""

from conftest import CAL, JSON, XML
from controlm_to_dagster.extract import load


def _job(m, key):
    return next(j for j in m.jobs if j.key == key)


def test_json_folders_subfolders_types_and_defaults():
    m = load([JSON])
    assert set(m.folders) == {"FIN_EOD", "FIN_REPORTING", "FIN_RECOVERY", "FIN_SAP"}
    assert m.folders["FIN_EOD"].sub_folders == [["FIN_EOD", "INTRADAY"]]
    assert m.folders["FIN_RECOVERY"].order_method == "Manual"
    types = {j.name: j.type for j in m.jobs}
    assert types["WaitForGLExtract"] == "filewatcher_create" and types["AggregateDaily"] == "sql_script"
    assert types["ReconcileBalances"] == "embedded" and types["SendToPartner"] == "file_transfer"
    assert types["EodComplete"] == "dummy" and types["BuildRiskCube"] == "spark" and types["RefreshBO"] == "plugin"
    load_gl = _job(m, "FIN_EOD/LoadGL")
    assert load_gl.host == "fin-agent-01" and load_gl.run_as == "finops" and load_gl.timezone == "EST"   # Defaults
    assert load_gl.variables["DATA_ROOT"] == "/data/fin"
    assert load_gl.rerun_limit == {"times": "2", "every": "5", "units": "Minutes"}
    assert load_gl.pools == [("GLSlots", 1)] and load_gl.flow_after == ["WaitForGLExtract"]
    # Defaults.Job's NOTOK mail lands on every job
    assert any(a.kind == "mail" for st in load_gl.on for a in st.actions)
    assert _job(m, "FIN_EOD/ReconcileBalances").locks == [("LedgerLock", "Exclusive")]
    # folder rule-based calendar is inherited by jobs without their own days
    assert load_gl.when.rbc_included == ["FIN_WORKDAYS"] and "FIN_WORKDAYS" in m.folders["FIN_EOD"].rbcs
    poll = _job(m, "FIN_EOD/PollPrices")
    assert poll.path == ["FIN_EOD", "INTRADAY"] and poll.cyclic["every"] == "15"
    cube = _job(m, "FIN_REPORTING/BuildRiskCube")
    assert [(c.name, c.date) for c in cube.wait_for] == [("FIN_EOD_COMPLETE", "ODAT"), ("MARKET_DATA_READY", "PreviousOrderDate")]
    assert _job(m, "FIN_REPORTING/RefreshBO").notify[0]["type"] == "DoesNotEnd"
    assert "PARTNER_SFTP" in m.profiles and not any("password" in k.lower() for p in m.profiles.values() for k in p.fields)


def test_xml_deftable_conditions_resources_on_do_and_calendars():
    m = load([XML, CAL])
    assert set(m.folders) == {"OPS_DAILY", "OPS_RECOVER"}
    assert m.folders["OPS_RECOVER"].order_method == "Manual" and m.folders["OPS_DAILY"].order_method == "Automatic"
    types = {j.name: j.type for j in m.jobs}
    assert types == {"ops_wait_feed": "filewatcher_create", "ops_load": "script", "ops_index": "command", "ops_purge": "embedded",
                     "ops_month_report": "command", "ops_heartbeat": "command", "ops_sap_close": "plugin", "ops_end": "dummy",
                     "ops_weekly_backup": "command", "ops_cleanup": "command"}
    load_ = _job(m, "OPS_DAILY/ops_load")
    assert load_.variables["PARM1"] == "%%$ODATE" and load_.rerun_limit["times"] == "3"
    assert [c.name for c in load_.delete_events] == ["ops_wait_feed-TO-ops_load"]
    assert load_.pools == [("DB_CONN", 2)]
    idx = _job(m, "OPS_DAILY/ops_index")
    assert idx.locks == [("OPS_INDEX_LOCK", "Exclusive")]
    assert [(st.status, st.output) for st in idx.on] == [("3", ""), ("", "*ORA-00060*")]
    purge = _job(m, "OPS_DAILY/ops_purge")
    assert [a.kind for a in purge.on[0].actions] == ["mail", "run"]
    assert _job(m, "OPS_DAILY/ops_heartbeat").cyclic["every"] == "10"
    backup = _job(m, "OPS_DAILY/ops_weekly_backup")
    assert backup.path == ["OPS_DAILY", "WEEKLY"] and [c.op for c in backup.wait_for] == ["AND", "OR"]
    assert len(m.calendars["OPS_WORKCAL"].dates) > 500 and "2026-12-25" in m.calendars["OPS_HOLIDAYS"].dates
    assert _job(m, "OPS_DAILY/ops_wait_feed").when.rbc_included == ["OPS_WEEKDAYS"]
