"""What the samples convert to: registry components, schedules, rules, notifications, and the report."""

import json

import yaml

from conftest import JSON
from controlm_to_dagster.convert import convert
from controlm_to_dagster.extract import load


def _docs(project, folder):
    text = (project / "src" / "ctm_migrated" / "defs" / folder / "defs.yaml").read_text(encoding="utf-8")
    return [d for d in yaml.safe_load_all(text) if d]


def _asset(project, folder, name):
    for d in _docs(project, folder):
        a = d["attributes"]
        if a.get("asset_name") == name or a.get("asset_key") == name:
            return d["type"].rsplit(".", 1)[1], a
    raise KeyError(name)


def _units(project):
    return {u["id"]: u for u in json.loads((project / "migration_manifest.json").read_text(encoding="utf-8"))["units"]}


def test_every_component_is_from_the_registry_and_no_python_steps(json_project, xml_project):
    for proj in (json_project, xml_project):
        py = [p.name for p in (proj / "src" / "ctm_migrated").rglob("*.py")]
        assert sorted(py) == ["__init__.py", "__init__.py", "definitions.py"]
        for f in (proj / "src" / "ctm_migrated" / "defs").rglob("defs.yaml"):
            for d in yaml.safe_load_all(f.read_text(encoding="utf-8")):
                assert d["type"].startswith("dagster_community_components."), d["type"]


def test_json_job_types_map_to_components(json_project):
    p = json_project
    t, a = _asset(p, "fin_eod", "fin_eod__waitforglextract")
    assert t == "WaitUntilAssetComponent" and a["condition"] == "file_exists" and a["timeout_seconds"] == 7200 and a["minimum_size"] == 1024
    t, a = _asset(p, "fin_eod", "fin_eod__loadgl")
    assert t == "ShellCommandAssetComponent" and a["template_vars"] is True
    assert a["command"] == "/data/fin/bin/load_gl.sh --date {ds_nodash} --prev {prev_ds_nodash}"   # user var + ODATE + CALCDATE
    assert a["retry_policy_max_retries"] == 2 and a["retry_policy_delay_seconds"] == 300 and a["pool"] == "ctm_glslots"
    t, a = _asset(p, "fin_eod", "fin_eod__aggregatedaily")
    assert t == "SqlAssetComponent" and a["connection_string_env_var"] == "CTM_CONN_WAREHOUSE_DB" and a["autocommit"] is True
    t, a = _asset(p, "fin_eod", "fin_eod__reconcilebalances")
    assert a["interpreter"] == "bash" and a["success_exit_codes"] == [4] and a["pool"] == "ctm_lock_ledgerlock"
    t, a = _asset(p, "fin_eod", "fin_eod__sendtopartner")
    assert t == "ObjectStoreCopyAssetComponent" and a["dest_url"] == "sftp://sftp.partner.example.com/incoming/balances.csv"
    # credentials read at run time by env var NAME (0.10.232 dest_storage_options_env_vars), never resolved into the YAML
    assert a["dest_storage_options_env_vars"] == {"username": "CTM_CP_PARTNER_SFTP_USER", "password": "CTM_CP_PARTNER_SFTP_PASSWORD"}
    assert a["dest_storage_options"] == {"port": 22}
    t, a = _asset(p, "fin_reporting", "fin_reporting__buildriskcube")
    assert t == "SparkSubmitAssetComponent" and a["application_args"] == ["--date", "{ds_nodash}"]
    assert a["deps"] == ["fin_eod__sendtopartner", "ctm_condition/market_data_ready"]   # Dummy EodComplete removed, rewired
    t, a = _asset(p, "fin_reporting", "fin_reporting__publishreport")
    assert "CTM-CAVEAT" in a["command"] and "%%$PREV" in a["command"]            # loud stub, never a silent drop
    bridge = _docs(p, "controlm_bridge")[0]["attributes"]
    assert bridge["jobs"][0]["job_name"] == "RefreshBO" and bridge["jobs"][0]["ctm_server"] == "ctm-prod" and bridge["jobs"][0]["host"] == "fin-agent-01"
    assert bridge["verify_ssl"] is True and bridge["partition_type"] == "none" and bridge["odate_format"] == "%Y%m%d"
    assert bridge["demo_mode"] == "{{ env.CTM_DRY_RUN == '1' }}"


def test_schedules_follow_the_folder_days_and_cross_folder_waits_become_rules(json_project):
    p = json_project
    scheds = {d["attributes"]["schedule_name"]: d["attributes"] for d in _docs(p, "fin_eod") if "schedule_name" in d["attributes"]}
    s1 = scheds["fin_eod_schedule_1"]
    assert s1["cron_expression"] == "0 18 * * 1,2,3,4,5" and s1["execution_timezone"] == "America/New_York"
    assert s1["asset_keys"] == sorted(["fin_eod__waitforglextract", "fin_eod__loadgl", "fin_eod__aggregatedaily",
                                       "fin_eod__reconcilebalances", "fin_eod__sendtopartner"])
    assert s1["default_status"] == "STOPPED"
    assert scheds["fin_eod__pollprices_cyclic"]["cron_expression"] == "*/15 8-16 * * 1,2,3,4,5"
    assert "fin_eod__monthendclose" not in str(scheds)                         # Confirm: started by an operator
    assert not [d for d in _docs(p, "fin_recovery") if "schedule_name" in d["attributes"]]   # manual folder
    rules = _docs(p, "ctm_conditions")[1]["attributes"]["rules"]
    cube = next(r for r in rules if "buildriskcube" in r["selection"])
    assert cube["cron"] == "0 21 * * 1,2,3,4,5" and cube["ignore_selection"] == 'key:"ctm_condition/market_data_ready"'
    ext = _docs(p, "ctm_conditions")[0]["attributes"]["assets"]
    assert [e["key"] for e in ext] == ["ctm_condition/market_data_ready"]


def test_on_do_actions_become_event_automations(json_project):
    autos = [d["attributes"] for d in _docs(json_project, "ctm_actions")]
    restore = next(a for a in autos if a["then"][0]["type"] == "materialize")
    assert restore["then"][0]["asset_keys"] == ["fin_recovery__restorelastreport"]
    assert restore["when"][0] == {"type": "step_error", "step_key_pattern": "^fin_reporting__publishreport$", "only_final_failures": True}
    ok_mail = next(a for a in autos if a["when"][0]["type"] == "asset_materialized")
    assert ok_mail["then"][0]["to"] == ["risk-team@example.com"] and ok_mail["when"][0]["asset_keys"] == ["fin_reporting__publishreport"]
    assert all(a["default_status"] == "STOPPED" for a in autos)


def test_xml_conversion(xml_project):
    p = xml_project
    t, a = _asset(p, "ops_daily", "ops_daily__ops_load")
    assert a["command"] == "/opt/ops/bin/load_feed.sh {ds_nodash} /var/log/ops" and a["retry_policy_max_retries"] == 3
    t, a = _asset(p, "ops_daily", "ops_daily__ops_index")
    assert a["success_exit_codes"] == [3] and "ORA" in a["fail_on_output_pattern"] and a["pool"] == "ctm_lock_ops_index_lock"
    t, a = _asset(p, "ops_daily", "ops_daily__ops_wait_feed")
    assert t == "WaitUntilAssetComponent" and a["file_pattern"] == "/data/ops/in/feed.done"
    t, a = _asset(p, "ops_daily", "ops_daily__ops_weekly_backup")
    assert a["deps"] == ["ops_daily__ops_sap_close", "ctm_condition/storage_ready"]    # Dummy ops_end removed
    autos = [d["attributes"] for d in _docs(p, "ctm_actions")]
    assert any(x["then"][0].get("asset_keys") == ["ops_recover__ops_cleanup"] for x in autos)   # DOFORCEJOB on NOTOK
    u = _units(p)
    assert u["job:OPS_DAILY/ops_end"]["status"] == "removed"
    assert u["job:OPS_DAILY/ops_sap_close"]["status"] == "bridged"
    assert any("Control-M OR" in n for n in u["job:OPS_DAILY/ops_weekly_backup"]["notes"])
    rules = [r for d in _docs(p, "ctm_conditions") for r in d["attributes"].get("rules", [])]
    orr = next(r for r in rules if "ops_daily__ops_weekly_backup" in r["selection"])
    assert orr["any_deps_updated_since_cron"] and orr["cron_timezone"]       # OR in-conditions: any dependency since the tick
    assert orr.get("calendar_condition") == "holiday" and orr["holidays"]   # DAYSCAL run dates checked on the tick


def test_report_lists_every_job_with_component_and_differences(json_project):
    md = (json_project / "MIGRATION.md").read_text(encoding="utf-8")
    for name in ("FIN_EOD/LoadGL", "FIN_EOD/EodComplete", "FIN_REPORTING/RefreshBO", "FIN_REPORTING/PublishReport", "FIN_RECOVERY/NotifyFinance"):
        assert f"| {name} |" in md
    assert "ODATE vs the run's date" in md and "No job became custom Python" in md
    assert "dagster instance concurrency set ctm_glslots" in md
    assert "## Registry gaps hit by this export" in md and "ControlMIntegrationComponent" in md
    env = (json_project / ".env.example").read_text(encoding="utf-8")
    assert "CTM_CONN_WAREHOUSE_DB=" in env and "CTM_CP_PARTNER_SFTP_PASSWORD=" in env
    assert all(line.endswith("=") for line in env.splitlines() if line and not line.startswith("#"))   # names only


def test_dropped_fields_are_reported_not_silent():
    from controlm_to_dagster.convert import CAVEAT, Converter, Item
    c = Converter(load([JSON]))
    it = Item("job", "F/J")
    out = []
    clean = c.put(it, "SqlAssetComponent", {"asset_key": "f__j", "success_exit_codes": [0, 4]}, out)   # sql_asset has no success_exit_codes
    assert "success_exit_codes" not in clean and it.status == CAVEAT
    assert any("has no `success_exit_codes` field" in n for n in it.notes)
    assert ("SqlAssetComponent", "success_exit_codes") in [g[:2] for g in c.r.gaps]


def test_watcher_time_window_is_enforced_since_0_10_232():
    m = load([JSON])
    m.jobs[0].when.to_time = "2200"        # a ToTime on the file watcher: wait_until_asset has run_window since 0.10.232
    r = convert(m)
    item = next(i for i in r.items if i.source == "FIN_EOD/WaitForGLExtract")
    assert not any("has no `run_window` field" in n for n in item.notes)


def test_conversion_is_deterministic(tmp_path):
    from conftest import convert_to
    a = convert_to(tmp_path / "a", JSON)
    b = convert_to(tmp_path / "b", JSON)
    for f in a.rglob("*"):
        if f.is_file():
            assert f.read_bytes() == (b / f.relative_to(a)).read_bytes(), f


def test_month_days_and_weekdays_gate_the_first_job(tmp_path):
    import json as _j
    from conftest import convert_to
    data = {"F": {"Type": "Folder", "J": {"Type": "Job:Command", "Command": "echo hi",
                                          "When": {"MonthDays": ["1", "2", "3"], "WeekDays": ["MON"], "DaysRelation": "AND", "FromTime": "0500"}}}}
    src = tmp_path / "g.json"
    src.write_text(_j.dumps(data), encoding="utf-8")
    p = convert_to(tmp_path / "p", src)
    t, a = _asset(p, "f", "f__j")
    assert a["run_window_only_on"] == ["mon"] and a["run_window"] == "00:00-24:00 UTC"
    sched = [d["attributes"] for d in _docs(p, "f") if "schedule_name" in d["attributes"]][0]
    assert sched["cron_expression"] == "0 5 1,2,3 * *"


def test_fields_adopted_from_0_10_232(tmp_path):
    """Each Control-M feature that was a stub or a caveat on 0.10.231 now lands in a registry field."""
    from controlm_to_dagster.convert import Converter
    data = {
        "Defaults": {"RunAs": "batch"},
        "DB": {"Type": "ConnectionProfile:Database:Oracle", "Host": "db"},
        "FS": {"Type": "ConnectionProfile:FileTransfer:Local"},
        "HD": {"Type": "ConnectionProfile:Hadoop"},
        "SAPX": {"Type": "ConnectionProfile:SAP", "User": "RFC", "SapClient": "200",
                 "GroupLogon": {"SystemID": "PRD", "MessageServerHostName": "sapms", "GroupName": "PUBLIC"}},
        "F": {"Type": "Folder",
              "Sql": {"Type": "Job:Database:SQLScript", "ConnectionProfile": "DB", "SQLScript": "/sql/load.sql",
                      "Parameters": [{"schema": "SALES"}, {"run_date": "%%$ODATE"}]},
              "Out": {"Type": "Job:Command", "Command": "run.sh %%$CALCDATE %%$DATE -2 try %%RUNCOUNT",
                      "IfWarn": {"Type": "If:Output", "Code": "*WARNING*", "Ok": {"Type": "Action:SetToOK"}}},
              "Watch": {"Type": "Job:FileWatcher:Create", "Path": "/in/feed_%%$ODATE.csv", "MinimalAge": "5Min", "MaximalAge": "1D"},
              "Ship": {"Type": "Job:FileTransfer", "ConnectionProfileSrc": "FS", "ConnectionProfileDest": "FS",
                       "FileTransfers": [{"Src": "/out/a_%%$ODATE.txt", "Dest": "/sent/a.txt", "TransferType": "Ascii",
                                          "PreCommandSrc": "mkdir -p /sent", "PostCommandDest": "chmod 640 /sent/a.txt"}]},
              "Spark": {"Type": "Job:Hadoop:Spark:Python", "ConnectionProfile": "HD", "SparkScript": "/apps/x.py",
                        "PreCommands": {"FailJobOnCommandFailure": True, "Commands": [{"rm": "-r -f /out/%%$ODATE"}]}},
              "Chain": {"Type": "Job:SAP:R3:COPY", "ConnectionProfile": "SAPX", "SapJobName": "ZT",
                        "JobCount": "SpecificJob", "JobCountSpecificName": "12345678", "NewJobName": "ZT_RUN"},
              "Flow": {"Type": "Flow", "Sequence": ["Sql", "Out", "Watch", "Ship", "Spark", "Chain"]}}}
    src = tmp_path / "f.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    c = Converter(load([src]), run_as="sudo")
    c.run()
    a = c.attrs_by_asset
    assert a["f__sql"]["script_variables"] == {"schema": "SALES", "run_date": "{ds_nodash}"} and a["f__sql"]["template_vars"]
    assert a["f__out"]["command"] == "run.sh {ts:-2d:%Y%m%d} try {try_number}"
    assert a["f__out"]["succeed_on_output_pattern"] and a["f__out"]["run_as_user"] == "batch"
    w = a["f__watch"]
    assert w["template_vars"] and w["file_pattern"] == "/in/feed_{ds_nodash}.csv" and (w["min_age_seconds"], w["max_age_seconds"]) == (300, 86400)
    s = a["f__ship"]
    assert s["template_vars"] and s["text_mode"] and s["pre_command"] == "mkdir -p /sent" and s["post_command"] == "chmod 640 /sent/a.txt"
    assert a["f__spark"]["pre_commands"] == ["hdfs dfs -rm -r -f /out/{ds_nodash}"]
    sap = a["f__chain"]
    assert (sap["copy_job"], sap["job_count"], sap["copy_target_job_name"], sap["sap_rfc_resource_key"]) == (True, "12345678", "ZT_RUN", "sapx")
    res = c.sap_profiles["SAPX"][1]
    assert (res["mshost"], res["sysid"], res["group"], res["client"], res["passwd_env_var"]) == ("sapms", "PRD", "PUBLIC", "200", "CTM_CP_SAPX_PASSWORD")
    assert not [i for i in c.r.items if i.status == "stub"]
