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
    assert "retry_policy_max_retries" not in a and a["pool"] == "ctm_glslots"      # a rerun limit without a Rerun action reruns nothing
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
    assert cube["cron_and_all_deps_updated"] == "0 21 * * 1,2,3,4,5" and cube["ignore_selection"] == 'key:"ctm_condition/market_data_ready"'
    ext = _docs(p, "ctm_conditions")[0]["attributes"]["assets"]
    assert [e["key"] for e in ext] == ["ctm_condition/market_data_ready"]


def test_on_do_actions_become_event_automations(json_project):
    autos = [d["attributes"] for d in _docs(json_project, "ctm_actions")]
    restore = next(a for a in autos if a["then"][0]["type"] == "materialize")
    assert restore["then"][0]["asset_keys"] == ["fin_recovery__restorelastreport"]
    assert restore["when"][0] == {"type": "step_error", "asset_keys": ["fin_reporting__publishreport"], "only_final_failures": True, "skip_past_events": True}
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
    # 0.10.234: the sample's last registry gap (R3 COPY JobCount LastScheduled) is closed by job_count_selector
    assert "## Registry gaps hit by this export" not in md and "ControlMIntegrationComponent" in md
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
              "Watch": {"Type": "Job:FileWatcher:Create", "Path": "/in/feed_%%$ODATE..csv", "MinimalAge": "5Min", "MaximalAge": "1D"},
              "Ship": {"Type": "Job:FileTransfer", "ConnectionProfileSrc": "FS", "ConnectionProfileDest": "FS",
                       "FileTransfers": [{"Src": "/out/a_%%$ODATE..txt", "Dest": "/sent/a.txt", "TransferType": "Ascii",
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


# ---------------------------------------------------------------------------------------------------- 0.10.234
ADOPT_234 = {
    "DB": {"Type": "ConnectionProfile:Database:SQLite", "Host": "db"},
    "SAPX": {"Type": "ConnectionProfile:SAP", "User": "RFC", "SapClient": "200",
             "ApplicationServerLogon": {"Host": "sapapp", "SystemNumber": "00"}},
    "F": {"Type": "Folder", "When": {"WeekDays": ["MON", "TUE", "WED", "THU", "FRI"], "FromTime": "0600"},
          # row 13: quantity > 1, a shared lock, several resources -> resource_gate
          "Extract": {"Type": "Job:Command", "Command": "echo extract %%$ODATE", "Host": "agent01", "RunAs": "batch",
                      "DBConn": {"Type": "Resource:Semaphore", "Quantity": "3"}},
          "Report": {"Type": "Job:Database:EmbeddedQuery", "ConnectionProfile": "DB", "Query": "select 1",
                     "Ledger": {"Type": "Resource:Mutex", "MutexType": "Shared"}},
          "Close": {"Type": "Job:Command", "Command": "echo close",
                    "DBConn": {"Type": "Resource:Semaphore", "Quantity": "1"},
                    "Ledger": {"Type": "Resource:Mutex", "MutexType": "Exclusive"}},
          "Watch": {"Type": "Job:FileWatcher:Create", "Path": "/in/x.csv",
                    "DBConn": {"Type": "Resource:Semaphore", "Quantity": "1"}},
          "Flow": {"Type": "Flow", "Sequence": ["Extract", "Report", "Close", "Watch"]}},
    "S": {"Type": "Folder",
          "Create": {"Type": "Job:SAP:R3:CREATE", "ConnectionProfile": "SAPX", "SapJobName": "ZMULTI",
                     "StartCondition": "AfterEvent", "AfterEvent": "Z_GL_READY", "AfterEventParameters": "p1",
                     "Steps": [{"StepType": "ABAP", "ProgramName": "ZFI", "VariantName": "V1", "UserName": "BATCHU",
                                "VariantParameters": [{"Type": "Range", "Name": "S_BUKRS", "Low": "1000", "High": "2000",
                                                       "Option": "BT", "Sign": "I"}]},
                               {"StepType": "ExternalCommand", "ProgramName": "PING", "TargetHost": "sapapp"}],
                     "PostJobAction": {"JobLog": "CopyToOutput", "Spool": "CopyToFile", "SpoolFile": "/tmp/spool.txt"},
                     "DetectSpawnedJob": {"DetectAndCreate": "CurrentJobDefinition", "JobCompletionStatusDependsOnChildJobsStatus": True}},
          "Copy": {"Type": "Job:SAP:R3:COPY", "ConnectionProfile": "SAPX", "SapJobName": "ZT", "JobCount": "FirstScheduled",
                   "DBConn": {"Type": "Resource:Semaphore", "Quantity": "1"}},   # SAP: resource_gate since 0.10.236 (row 26)
          "Mon": {"Type": "Job:SAP:R3:MonitorSapJob", "ConnectionProfile": "SAPX", "SapJobName": "ZM",
                  "JobCount": "SpecificJob", "JobCountSpecificName": "123"},
          "Raise": {"Type": "Job:SAP:R3:TriggerSapEvent", "ConnectionProfile": "SAPX", "EventId": "Z_DONE", "Parameter": "x"},
          "WatchEv": {"Type": "Job:SAP:R3:WatchSapEvent", "ConnectionProfile": "SAPX", "EventId": "Z_IN"},
          "Temp": {"Type": "Job:SAP:R3:CREATE", "ConnectionProfile": "SAPX", "SapJobName": "ZTMP",
                   "Steps": [{"StepType": "ABAP", "ProgramName": "ZT", "VariantName": "V",
                              "TemporaryVariantParameters": [{"Type": "Simple", "Name": "P", "Value": "1"}]}],
                   "DBConn": {"Type": "Resource:Semaphore", "Quantity": "2"}},   # bridged (S3): Control-M enforces it
          "Flow": {"Type": "Flow", "Sequence": ["Create", "Copy", "Mon", "Raise", "WatchEv", "Temp"]}}}


def _adopt_234(tmp_path, **kw):
    from controlm_to_dagster.convert import Converter
    src = tmp_path / "a234.json"
    src.write_text(json.dumps(ADOPT_234), encoding="utf-8")
    c = Converter(load([src]), **kw)
    c.run()
    return c


def test_resource_gate_for_resources_a_pool_cannot_express_0_10_234(tmp_path):
    """Wishlist row 13: Quantity > 1, shared locks and several resources become one ResourceGateResourceComponent and a
    resource_gate on shell_command_asset / sql_asset (0.10.234), since 0.10.235 (row 25) wait_until_asset too, and since
    0.10.236 (row 26) sap_job_trigger_asset; a bridged SAP job holds nothing in Dagster (Control-M enforces it), noted."""
    c = _adopt_234(tmp_path)
    a = c.attrs_by_asset
    assert a["f__extract"]["resource_gate"] == {"resource_key": "ctm_resource_gate", "counters": {"DBConn": 3}} and "pool" not in a["f__extract"]
    assert a["f__report"]["resource_gate"] == {"resource_key": "ctm_resource_gate", "locks": {"Ledger": "shared"}}
    assert a["f__close"]["resource_gate"] == {"resource_key": "ctm_resource_gate", "counters": {"DBConn": 1}, "locks": {"Ledger": "exclusive"}}
    w = a["f__watch"]
    assert w["resource_gate"] == {"resource_key": "ctm_resource_gate", "counters": {"DBConn": 1}} and "pool" not in w
    assert ("WaitUntilAssetComponent", "resource_gate") not in [g[:2] for g in c.r.gaps]
    assert a["s__copy"]["resource_gate"] == {"resource_key": "ctm_resource_gate", "counters": {"DBConn": 1}} and "pool" not in a["s__copy"]
    assert not [n for n in c.items["S/Copy"].notes if "has no resource_gate" in n or "pool slot" in n]
    assert not [g for g in c.r.gaps if g[1] == "resource_gate"]
    t = c.items["S/Temp"]                                     # bridged SAP job: no Dagster hold, says so
    assert t.component.startswith("ControlMIntegrationComponent") and "s__temp" not in a
    assert not [n for n in t.notes if n.startswith("Control-M resources held through resource_gate")]
    assert any("enforced by Control-M for this bridged job" in n for n in t.notes)
    res = c.docs["ctm_resources"][0]
    assert res.typ.endswith("ResourceGateResourceComponent") and res.attrs == {"resource_key": "ctm_resource_gate", "counters": {"DBConn": 3}}
    assert c.r.gate == {"DBConn": 3}
    off = _adopt_234(tmp_path, resource_gate=False).attrs_by_asset         # --no-resource-gate: pools only, as before
    assert "resource_gate" not in off["f__extract"] and off["f__extract"]["pool"] == "ctm_dbconn"
    assert "resource_gate" not in off["s__copy"] and off["s__copy"]["pool"] == "ctm_dbconn"


def test_remote_ssh_runs_agent_host_jobs_through_ssh_asset_0_10_234(tmp_path):
    """Wishlist row 10 / converter follow-up: --remote ssh turns a shell job with an agent host into ssh_asset (env var
    names only); without a host it stays a shell job; the default is unchanged."""
    c = _adopt_234(tmp_path, remote="ssh")
    t = c.items["F/Extract"].component
    e = c.attrs_by_asset["f__extract"]
    assert t == "SSHAssetComponent"
    assert e["commands"] == ["echo extract {ds_nodash}"] and e["template_vars"] is True and e["dry_run"] == "{{ env.CTM_DRY_RUN == '1' }}"
    assert (e["host_env_var"], e["username_env_var"], e["private_key_path_env_var"]) == ("CTM_SSH_HOST_AGENT01", "CTM_SSH_USER_BATCH", "CTM_SSH_KEY_PATH_BATCH")
    assert e["known_hosts_check"] is True and "pool" not in e
    assert e["resource_gate"] == {"resource_key": "ctm_resource_gate", "counters": {"DBConn": 3}}   # ssh_asset resource_gate (0.10.235, row 25)
    assert c.items["F/Close"].component == "ShellCommandAssetComponent"
    assert "CTM_SSH_HOST_AGENT01" in c.r.env
    assert _adopt_234(tmp_path).items["F/Extract"].component == "ShellCommandAssetComponent"


def test_partitions_daily_restricted_day_schedule_0_10_234(tmp_path):
    """Wishlist row 21: --partitions daily keeps the weekday cron and partitions the schedule and its assets daily
    (partition_end_offset 1: a tick runs its own day); components without partition fields stay unpartitioned."""
    c = _adopt_234(tmp_path, partitions="daily")
    sched = [d.attrs for d in c.docs["f"] if "schedule_name" in d.attrs][0]
    assert sched["cron_expression"] == "0 6 * * 1,2,3,4,5" and "execution_timezone" not in sched
    assert (sched["partition_type"], sched["partition_start"], sched["partition_timezone"], sched["partition_end_offset"]) == ("daily", "2026-01-01", "UTC", 1)
    for k in ("f__extract", "f__report", "f__close"):
        assert c.attrs_by_asset[k]["partition_type"] == "daily" and c.attrs_by_asset[k]["partition_end_offset"] == 1, k
    assert "partition_type" not in c.attrs_by_asset["f__watch"]
    plain = _adopt_234(tmp_path)
    assert "partition_type" not in [d.attrs for d in plain.docs["f"] if "schedule_name" in d.attrs][0]


def test_sap_fields_adopted_from_0_10_234(tmp_path):
    """SAP rows S1-S7 (templates #234, released in 0.10.234): selector, steps, variant parameters, after-event start,
    event jobs, monitor, job log / spool / child jobs. TemporaryVariantParameters still stay on the bridge."""
    c = _adopt_234(tmp_path)
    a = c.attrs_by_asset
    cr = a["s__create"]
    assert cr["steps"] == [{"type": "abap", "program": "ZFI", "variant": "V1", "sap_user": "BATCHU",
                            "variant_parameters": {"S_BUKRS": {"low": "1000", "high": "2000", "sign": "I", "option": "BT", "kind": "S"}}},
                           {"type": "external_command", "command": "PING", "target_host": "sapapp"}]
    assert (cr["start_condition"], cr["start_event_id"], cr["start_event_param"]) == ("after_event", "Z_GL_READY", "p1")
    assert cr["job_log_to_run_log"] is True and cr["spool_path"] == "/tmp/spool.txt" and cr["wait_for_child_jobs"] is True
    assert a["s__copy"]["job_count_selector"] == "first_scheduled" and a["s__copy"]["copy_job"] is True
    assert (a["s__mon"]["operation"], a["s__mon"]["job_count"]) == ("monitor", "123")   # plain since 0.10.235 (row 24); the run test loads it
    assert (a["s__raise"]["operation"], a["s__raise"]["event_id"], a["s__raise"]["event_param"]) == ("raise_event", "Z_DONE", "x")
    assert (a["s__watchev"]["operation"], a["s__watchev"]["event_id"]) == ("watch_event", "Z_IN")
    assert c.items["S/Temp"].component.startswith("ControlMIntegrationComponent") and "TemporaryVariantParameters" in "; ".join(c.items["S/Temp"].notes)
    assert not [n for i in c.items.values() for n in i.notes if "has no `" in n and "Sap" in n]   # nothing dropped by put()


def test_resource_gate_on_transfer_and_spark_jobs_0_10_235(tmp_path):
    """Row 25 (0.10.235): object_store_copy_asset and spark_submit_asset take resource_gate too, so a transfer and a Spark
    job sharing a counter with a shell job wait for each other; nothing is dropped by put()."""
    from controlm_to_dagster.convert import Converter
    data = {"FS": {"Type": "ConnectionProfile:FileTransfer:Local"}, "HD": {"Type": "ConnectionProfile:Hadoop"},
            "F": {"Type": "Folder",
                  "Sh": {"Type": "Job:Command", "Command": "echo hi", "Net": {"Type": "Resource:Semaphore", "Quantity": "2"}},
                  "Ship": {"Type": "Job:FileTransfer", "ConnectionProfileSrc": "FS", "ConnectionProfileDest": "FS",
                           "FileTransfers": [{"Src": "/a.txt", "Dest": "/b.txt"}], "Net": {"Type": "Resource:Semaphore", "Quantity": "1"}},
                  "Spark": {"Type": "Job:Hadoop:Spark:Python", "ConnectionProfile": "HD", "SparkScript": "/apps/x.py",
                            "Net": {"Type": "Resource:Semaphore", "Quantity": "1"}, "Lk": {"Type": "Resource:Mutex", "MutexType": "Shared"}}}}
    src = tmp_path / "g.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    c = Converter(load([src]))
    c.run()
    a = c.attrs_by_asset
    assert a["f__ship"]["resource_gate"] == {"resource_key": "ctm_resource_gate", "counters": {"Net": 1}} and "pool" not in a["f__ship"]
    assert a["f__spark"]["resource_gate"] == {"resource_key": "ctm_resource_gate", "counters": {"Net": 1}, "locks": {"Lk": "shared"}}
    assert not c.r.gaps and not [n for i in c.items.values() for n in i.notes if "has no `" in n]
