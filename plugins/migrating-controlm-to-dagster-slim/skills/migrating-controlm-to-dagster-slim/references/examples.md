# Worked examples

Two folders from one Automation API export (`FIN_EOD` and `FIN_REPORTING`, which waits for it), with the shared conditions and actions files, and their tests. The YAML and tests below load and pass on Dagster 1.13.35 with dagster-community-components 0.10.325 (`dg check defs`, `pytest`, 8 tests). Copy the closest one.

## Contents

- [Test helpers](#test-helpers)
- [1. A scheduled folder: file watcher, command, SQL, embedded script, transfer, Dummy, Confirm, cyclic](#1-a-scheduled-folder)
- [2. A folder that waits for another folder, a plug-in job and an unconvertible variable](#2-a-folder-that-waits-for-another-folder)
- [3. Conditions and On-Do actions shared by both](#3-conditions-and-on-do-actions-shared-by-both)
- [Testing waits, mails and windows](#testing-waits-mails-and-windows)
- [Equivalence rows for these units](#equivalence-rows-for-these-units)

`definitions.py` (the folders use an automation rule):

```python
from dagster_community_components import defs_with_automation_rules

defs = defs_with_automation_rules(__file__)
```

## Test helpers

`defs.yaml` reads `CTM_DRY_RUN` when the definitions load, so a test sets it **before** loading them. `tests/helpers.py` (with `tests/__init__.py`, which `create-dagster` writes):

```python
import importlib
import os


def load(dry_run: bool = True):
    """Load the project's definitions with CTM_DRY_RUN set first: defs.yaml reads it when it loads."""
    os.environ["CTM_DRY_RUN"] = "1" if dry_run else "0"
    import <pkg>.definitions as m
    m = importlib.reload(m)
    return m.defs() if callable(m.defs) else m.defs


def force_exit(monkeypatch, marker: str, code: int = 1):
    """Make every command whose text (or script file) contains `marker` exit with `code` instead of running."""
    import subprocess
    real = subprocess.Popen

    def fake(cmd, *args, **kwargs):
        parts = [cmd] if isinstance(cmd, str) else [str(c) for c in cmd]
        text = " ".join(parts)
        for p in parts:
            if os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        text += f.read()
                except (OSError, UnicodeDecodeError):
                    pass
        if marker in text:
            cmd = f"exit {code}"
            kwargs["shell"] = True
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", fake)
```

`force_exit` makes a shell call fail (or exit with any code) without editing the YAML: the components run commands through `subprocess.Popen`, and the helper swaps any command whose text or script file contains the marker for `exit <code>`.

## 1. A scheduled folder

Source (abridged from the export; `Defaults` set `Host fin-agent-01`, `RunAs finops`, `TimeZone EST`, `Variables DATA_ROOT=/data/fin` and a `Job` `If NOTOK` mail):

```json
"FIN_EOD": {
  "Type": "Folder", "SubApplication": "EOD",
  "When": {"RuleBasedCalendars": {"Included": ["FIN_WORKDAYS"], "FIN_WORKDAYS": {"Type": "Calendar:RuleBased",
           "When": {"WeekDays": ["MON","TUE","WED","THU","FRI"], "MonthDays": ["ALL"], "DaysRelation": "AND"}}}},
  "WaitForGLExtract": {"Type": "Job:FileWatcher:Create", "Path": "/data/fin/inbound/gl_extract_*.csv",
                       "SearchInterval": "60", "TimeLimit": "120", "MinimumSize": "1KB", "When": {"FromTime": "1800"}},
  "LoadGL": {"Type": "Job:Command", "Command": "%%DATA_ROOT/bin/load_gl.sh --date %%$ODATE --prev %%$CALCDATE %%$ODATE -1",
             "RerunLimit": {"Times": "2", "Units": "Minutes", "Every": "5"},
             "IfFailed": {"Type": "If", "CompletionStatus": "NOTOK", "Again": {"Type": "Action:Rerun"}}, "GLSlots": {"Type": "Resource:Semaphore", "Quantity": "1"}},
  "AggregateDaily": {"Type": "Job:Database:SQLScript", "ConnectionProfile": "WAREHOUSE_DB",
                     "SQLScript": "/data/fin/sql/aggregate_daily.sql", "Autocommit": "Y", "OutputSQLOutput": "Y"},
  "ReconcileBalances": {"Type": "Job:EmbeddedScript", "FileName": "reconcile.sh",
                        "Script": "#!/bin/bash\\nset -e\\necho reconciling %%ODATE\\nexit 0",
                        "LedgerLock": {"Type": "Resource:Mutex", "MutexType": "Exclusive"},
                        "IfWarn": {"Type": "If", "CompletionStatus": "4", "OkAnyway": {"Type": "Action:SetToOK"}}},
  "SendToPartner": {"Type": "Job:FileTransfer", "ConnectionProfileSrc": "LOCAL_FS", "ConnectionProfileDest": "PARTNER_SFTP",
                    "FileTransfers": [{"Src": "/data/fin/outbound/balances.csv", "Dest": "/incoming/balances.csv", "TransferType": "Binary"}]},
  "EodComplete": {"Type": "Job:Dummy", "AddEvents": {"Type": "AddEvents", "Events": [{"Event": "FIN_EOD_COMPLETE"}]}},
  "MonthEndClose": {"Type": "Job:Script", "FilePath": "/data/fin/bin", "FileName": "month_end_close.ksh", "Confirm": true,
                    "When": {"MonthDays": ["L1"], "FromTime": "2000"},
                    "WaitForEvents": {"Type": "WaitForEvents", "Events": [{"Event": "FIN_EOD_COMPLETE"}]}},
  "INTRADAY": {"Type": "SubFolder", "PollPrices": {"Type": "Job:Command",
               "Command": "curl -fsS https://prices.example.com/api/latest -o %%DATA_ROOT/prices/latest.json",
               "Rerun": {"Every": "15", "Units": "Minutes", "From": "Start", "Times": "0"},
               "When": {"WeekDays": ["MON","TUE","WED","THU","FRI"], "FromTime": "0800", "ToTime": "1700"}}},
  "Flow": {"Type": "Flow", "Sequence": ["WaitForGLExtract", "LoadGL", "AggregateDaily", "ReconcileBalances", "SendToPartner", "EodComplete"]}
}
```

`src/<pkg>/defs/fin_eod/defs.yaml`:

```yaml
# Control-M folder `FIN_EOD` (server ctm-prod, application FINANCE, sub-application EOD; Defaults: Host fin-agent-01, RunAs finops, TimeZone EST).
#
# FIN_EOD/WaitForGLExtract: replaced by `fin_eod__waitforglextract`
# FIN_EOD/LoadGL: replaced by `fin_eod__loadgl`
# FIN_EOD/AggregateDaily: replaced by `fin_eod__aggregatedaily`
# FIN_EOD/ReconcileBalances: replaced by `fin_eod__reconcilebalances`
# FIN_EOD/SendToPartner: replaced by `fin_eod__sendtopartner`
# FIN_EOD/EodComplete: removed: Dummy (deps rewired: fin_eod__sendtopartner -> fin_eod__monthendclose, fin_reporting__buildriskcube)
# FIN_EOD/MonthEndClose: replaced by `fin_eod__monthendclose` (not scheduled: Confirm)
# FIN_EOD/INTRADAY/PollPrices: replaced by `fin_eod__pollprices`
# FIN_EOD When (rule-based calendar FIN_WORKDAYS: Mon-Fri AND ALL; first FromTime 1800): replaced by schedule `fin_eod_schedule_1`
# FIN_EOD/INTRADAY/PollPrices cyclic every 15 min 0800-1700: replaced by schedule `fin_eod__pollprices_cyclic` + run_window
# condition FIN_EOD_COMPLETE (added by EodComplete): replaced by deps on `fin_eod__sendtopartner`
# resource GLSlots (Semaphore, quantity 1): replaced by pool `ctm_glslots` (dagster instance concurrency set ctm_glslots <max>)
# resource LedgerLock (Mutex, exclusive): replaced by pool `ctm_lock_ledgerlock` (dagster instance concurrency set ctm_lock_ledgerlock 1)
# profile WAREHOUSE_DB: replaced by env var CTM_CONN_WAREHOUSE_DB
# profile LOCAL_FS: replaced by local paths
# profile PARTNER_SFTP: replaced by env vars CTM_CP_PARTNER_SFTP_USER, CTM_CP_PARTNER_SFTP_PASSWORD
# Defaults.Job If NOTOK mail fin-oncall@example.com: replaced by event automation `fin_eod_mail_on_notok` (defs/ctm_actions)
# FIN_EOD/ReconcileBalances If 4 SetToOK: replaced by success_exit_codes [4]
#
# Decision record:
# - order (flow and conditions): preserved (deps follow the Flow; EodComplete removed and rewired)
# - variables: preserved: DATA_ROOT substituted
# - ODATE: not preserved: %%$ODATE / %%ODATE / %%$CALCDATE use the run's logical date (schedule tick), not an ODATE kept across midnight
# - schedule: preserved (0 18 * * 1,2,3,4,5, America/New_York)
# - confirm / manual: preserved: MonthEndClose has no schedule; an operator starts it; its L1 rule is the operator's check
# - cyclic: preserved: */15 8-16 on weekdays + run_window 08:00-17:00; each tick has its own date
# - time window (FromTime / ToTime): not preserved: after ToTime PollPrices is skipped, not kept waiting in Active Jobs
# - resources: preserved (pools; limits set on the instance)
# - reruns: preserved (LoadGL: 2 retries, 5 minutes apart)
# - exit codes / output: preserved (ReconcileBalances exit 4 is OK)
# - file watchers: preserved (TimeLimit 120 min, MinimumSize 1KB, every 60 s)
# - file transfers: preserved (SFTP credentials by env var name)
# - on-do actions: preserved (event automation, starts stopped)
# - run as / host: not preserved: steps run on the code location, not on fin-agent-01 as finops
# - failure semantics: preserved (a failed job stops the jobs after it)
type: dagster_community_components.WaitUntilAssetComponent
attributes:
  asset_name: fin_eod__waitforglextract
  condition: file_exists
  file_pattern: /data/fin/inbound/gl_extract_*.csv
  minimum_size: 1024
  poll_seconds: 60
  timeout_seconds: 7200
  group_name: fin_eod
  kinds: [controlm]
  description: "Wait for the GL extract from the mainframe [Control-M: FIN_EOD/WaitForGLExtract, Job:FileWatcher:Create]"
  dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: fin_eod__loadgl
  command: /data/fin/bin/load_gl.sh --date {ds_nodash} --prev {prev_ds_nodash}
  template_vars: true
  deps: [fin_eod__waitforglextract]
  pool: ctm_glslots
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 300
  group_name: fin_eod
  kinds: [controlm]
  description: "[Control-M: FIN_EOD/LoadGL, Job:Command]"
  dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.SqlAssetComponent
attributes:
  asset_key: fin_eod__aggregatedaily
  connection_string_env_var: CTM_CONN_WAREHOUSE_DB
  sql_file: /data/fin/sql/aggregate_daily.sql
  split_statements: true
  autocommit: true
  fetch_last_statement_rows: true
  deps: [fin_eod__loadgl]
  group_name: fin_eod
  kinds: [controlm, postgres]
  description: "[Control-M: FIN_EOD/AggregateDaily, Job:Database:SQLScript]"
  dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: fin_eod__reconcilebalances
  interpreter: bash
  script: |
    #!/bin/bash
    set -e
    echo reconciling {ds:%y%m%d}
    exit 0
  template_vars: true
  success_exit_codes: [4]
  deps: [fin_eod__aggregatedaily]
  pool: ctm_lock_ledgerlock
  group_name: fin_eod
  kinds: [controlm]
  description: "[Control-M: FIN_EOD/ReconcileBalances, Job:EmbeddedScript]"
  dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.ObjectStoreCopyAssetComponent
attributes:
  asset_name: fin_eod__sendtopartner
  source_url: /data/fin/outbound/balances.csv
  dest_url: sftp://sftp.partner.example.com/incoming/balances.csv
  dest_storage_options: {port: 22}
  dest_storage_options_env_vars: {username: CTM_CP_PARTNER_SFTP_USER, password: CTM_CP_PARTNER_SFTP_PASSWORD}
  deps: [fin_eod__reconcilebalances]
  group_name: fin_eod
  kinds: [controlm, sftp]
  description: "[Control-M: FIN_EOD/SendToPartner, Job:FileTransfer]"
  dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: fin_eod__monthendclose
  command: /data/fin/bin/month_end_close.ksh
  deps: [fin_eod__sendtopartner]
  group_name: fin_eod
  kinds: [controlm]
  description: "[Control-M: FIN_EOD/MonthEndClose, Job:Script] Confirm: started by an operator"
  dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: fin_eod__pollprices
  command: curl -fsS https://prices.example.com/api/latest -o /data/fin/prices/latest.json
  run_window: "08:00-17:00 America/New_York"
  group_name: fin_eod_intraday
  kinds: [controlm]
  description: "[Control-M: FIN_EOD/INTRADAY/PollPrices, Job:Command]"
  dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: fin_eod_schedule_1
  cron_expression: "0 18 * * 1,2,3,4,5"
  execution_timezone: America/New_York
  asset_keys: [fin_eod__waitforglextract, fin_eod__loadgl, fin_eod__aggregatedaily, fin_eod__reconcilebalances, fin_eod__sendtopartner]
  default_status: STOPPED
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: fin_eod__pollprices_cyclic
  cron_expression: "*/15 8-16 * * 1,2,3,4,5"
  execution_timezone: America/New_York
  asset_keys: [fin_eod__pollprices]
  if_running: skip
  default_status: STOPPED
```

Notes: the Dummy `EodComplete` is gone and the jobs that waited for its condition depend on `fin_eod__sendtopartner`; `ReconcileBalances` keeps its script inline with `%%ODATE` as `{ds:%y%m%d}`; `MonthEndClose` (Confirm) is in no schedule; `PollPrices` has its own cyclic schedule and is not in the folder's.

`tests/test_fin_eod.py`:

```python
import dagster as dg

from tests.helpers import force_exit, load

A = dg.AssetKey
SCHEDULED = ["fin_eod__waitforglextract", "fin_eod__loadgl", "fin_eod__aggregatedaily", "fin_eod__reconcilebalances", "fin_eod__sendtopartner"]


def test_schedules():
    d = load()
    s = d.resolve_schedule_def("fin_eod_schedule_1")
    assert (s.cron_schedule, s.execution_timezone) == ("0 18 * * 1,2,3,4,5", "America/New_York")
    c = d.resolve_schedule_def("fin_eod__pollprices_cyclic")
    assert (c.cron_schedule, c.execution_timezone) == ("*/15 8-16 * * 1,2,3,4,5", "America/New_York")


def test_order_matches_flow_with_dummy_removed():
    g = load().resolve_asset_graph()
    for up, down in zip(SCHEDULED, SCHEDULED[1:]):
        assert g.get(A(down)).parent_keys == {A(up)}
    assert g.get(A("fin_eod__monthendclose")).parent_keys == {A("fin_eod__sendtopartner")}
    assert not g.has(A("fin_eod__eodcomplete"))


def test_scheduled_run_in_dry_run():
    d = load(dry_run=True)
    job = d.resolve_implicit_global_asset_job_def().get_subset(asset_selection={A(k) for k in SCHEDULED})
    res = job.execute_in_process(instance=dg.DagsterInstance.ephemeral())
    assert res.success
    assert {e.asset_key for e in res.get_asset_materialization_events()} == {A(k) for k in SCHEDULED}


def test_exit_code_4_is_ok(monkeypatch):
    force_exit(monkeypatch, "echo reconciling", 4)
    job = load(dry_run=False).resolve_implicit_global_asset_job_def().get_subset(asset_selection={A("fin_eod__reconcilebalances")})
    assert job.execute_in_process(instance=dg.DagsterInstance.ephemeral()).success


def test_exit_code_1_fails(monkeypatch):
    force_exit(monkeypatch, "echo reconciling", 1)
    job = load(dry_run=False).resolve_implicit_global_asset_job_def().get_subset(asset_selection={A("fin_eod__reconcilebalances")})
    assert not job.execute_in_process(instance=dg.DagsterInstance.ephemeral(), raise_on_error=False).success
```

## 2. A folder that waits for another folder

Source (abridged):

```json
"FIN_REPORTING": {
  "Type": "Folder", "SubApplication": "REPORTING",
  "When": {"WeekDays": ["MON","TUE","WED","THU","FRI"], "FromTime": "2100"},
  "BuildRiskCube": {"Type": "Job:Hadoop:Spark:Python", "ConnectionProfile": "HADOOP_PROD", "SparkScript": "/apps/risk/build_cube.py",
                    "Arguments": ["--date", "%%$ODATE"],
                    "WaitForEvents": {"Type": "WaitForEvents", "Events": [{"Event": "FIN_EOD_COMPLETE"},
                                      {"Event": "MARKET_DATA_READY", "OrderDate": "PreviousOrderDate"}]}},
  "RefreshBO": {"Type": "Job:ApplicationIntegrator:AI BusinessObjects", "AI-Report": "Daily Risk", "ConnectionProfile": "BO_PROD",
                "Notify:DoesNotEnd": {"Type": "Notify:DoesNotEnd", "By": "2330", "Message": "Risk report late"}},
  "PublishReport": {"Type": "Job:Command", "Command": "/apps/risk/publish.sh %%\\REPORT_BUCKET %%RUNCOUNT %%$PREV",
                    "IfOk": {"Type": "If", "CompletionStatus": "OK", "MailDone": {"Type": "Mail", "To": "risk-team@example.com",
                             "Subject": "Risk report published", "Message": "Report for %%ODATE is out."}},
                    "IfFail": {"Type": "If", "CompletionStatus": "NOTOK", "Recover": {"Type": "Run", "Folder": "FIN_RECOVERY", "Job": "RestoreLastReport"}}},
  "Flow": {"Type": "Flow", "Sequence": ["BuildRiskCube", "RefreshBO", "PublishReport"]}
}
```

`src/<pkg>/defs/fin_reporting/defs.yaml`:

```yaml
# Control-M folder `FIN_REPORTING` (server ctm-prod, application FINANCE, sub-application REPORTING).
#
# FIN_REPORTING/BuildRiskCube: replaced by `fin_reporting__buildriskcube`
# FIN_REPORTING/RefreshBO: bridged by `fin_reporting__refreshbo` (stays in Control-M: Job:ApplicationIntegrator:AI BusinessObjects)
# FIN_REPORTING/PublishReport: deferred: %%$PREV has no Dagster equivalent (loud stub `fin_reporting__publishreport`)
# FIN_REPORTING When (Mon-Fri, FromTime 2100): replaced by automation rule `fin_reporting_wait` (defs/ctm_conditions)
# condition FIN_EOD_COMPLETE (added by FIN_EOD/EodComplete, a Dummy): replaced by deps on `fin_eod__sendtopartner`
# condition MARKET_DATA_READY (PreviousOrderDate; nothing in the export adds it): replaced by external asset `ctm_condition/market_data_ready`, ignored by the rule
# profile HADOOP_PROD: replaced by env vars CTM_SPARK_MASTER, HADOOP_CONF_DIR
# profile BO_PROD: kept in Control-M (bridged job)
# FIN_REPORTING/RefreshBO Notify:DoesNotEnd By 2330: dropped: the bridge asset takes no freshness fields; a Dagster+ alert policy at cutover
# FIN_REPORTING/PublishReport If OK mail risk-team@example.com: replaced by event automation `fin_reporting_publishreport_mail_ok`
# FIN_REPORTING/PublishReport If NOTOK Run FIN_RECOVERY/RestoreLastReport: replaced by event automation `fin_reporting_publishreport_recover` (materialize fin_recovery__restorelastreport, not in this dry run)
# Defaults.Job If NOTOK mail fin-oncall@example.com: replaced by event automation `fin_reporting_mail_on_notok`
#
# Decision record:
# - order (flow and conditions): preserved (deps)
# - cross-folder conditions: preserved: rule `cron_and_all_deps_updated` 0 21 * * 1-5 America/New_York runs once 21:00 has passed and every dependency has updated that day, in either order (reset at 12:00: FIN_EOD may end after midnight)
# - condition dates: not preserved: MARKET_DATA_READY (PreviousOrderDate) is not date-matched; the rule ignores it
# - schedule: preserved through the rule (no cron_schedule: the folder waits for FIN_EOD)
# - plug-ins: not preserved natively: RefreshBO bridged (ordered in Control-M with the run's date as ODATE)
# - variables: not preserved: PublishReport uses %%$PREV (stub); %%\REPORT_BUCKET would be read from CTM_VAR_REPORT_BUCKET
# - notifications: not preserved: DoesNotEnd 2330 on a bridged job needs a Dagster+ alert policy
# - on-do actions: preserved (event automations, start stopped)
# - run as / host: not preserved: steps run on the code location
type: dagster_community_components.SparkSubmitAssetComponent
attributes:
  asset_name: fin_reporting__buildriskcube
  application: /apps/risk/build_cube.py
  application_args: ["--date", "{ds_nodash}"]
  template_vars: true
  master_env_var: CTM_SPARK_MASTER
  deps: [fin_eod__sendtopartner, ctm_condition/market_data_ready]
  group_name: fin_reporting
  kinds: [controlm, spark]
  description: "[Control-M: FIN_REPORTING/BuildRiskCube, Job:Hadoop:Spark:Python]"
  dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.ControlMIntegrationComponent
attributes:
  demo_mode: '{{ env.CTM_DRY_RUN == ''1'' }}'
  endpoint: '{{ env.CTM_AAPI_ENDPOINT or '''' }}'
  controlm_user_env: CTM_AAPI_USER
  controlm_password_env: CTM_AAPI_PASSWORD
  partition_type: none
  group_name: fin_reporting
  jobs:
    - job_name: RefreshBO
      asset_name: fin_reporting__refreshbo
      folder: FIN_REPORTING
      ctm_server: ctm-prod
      description: "[Control-M: FIN_REPORTING/RefreshBO, Job:ApplicationIntegrator:AI BusinessObjects] bridged"
      deps: [fin_reporting__buildriskcube]
---
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: fin_reporting__publishreport
  command: "echo 'CTM-CAVEAT: variables with no Dagster equivalent: %%$PREV' >&2; exit 1"
  deps: [fin_reporting__refreshbo]
  group_name: fin_reporting
  kinds: [controlm]
  description: "[Control-M: FIN_REPORTING/PublishReport, Job:Command] STUB. Source: /apps/risk/publish.sh %%\\REPORT_BUCKET %%RUNCOUNT %%$PREV"
```

Notes: the folder is driven by the rule in `defs/ctm_conditions/` (not a `cron_schedule`): at 21:00 on weekdays it runs once every dependency has updated, before or after that tick, which is when FIN_EOD has finished. The bridge lets the BusinessObjects job stay in Control-M (`demo_mode` fakes the Automation API calls while `CTM_DRY_RUN=1`). `PublishReport` uses `%%$PREV`, which has no Dagster counterpart, so it is a loud stub; with that resolved, `%%\REPORT_BUCKET` would become `${CTM_VAR_REPORT_BUCKET:?CTM-CAVEAT: set CTM_VAR_REPORT_BUCKET (Control-M variable %%\REPORT_BUCKET)}` and `%%RUNCOUNT` `{try_number}`.

`tests/test_fin_reporting.py`:

```python
import dagster as dg

from tests.helpers import load

A = dg.AssetKey


def test_waits_for_fin_eod_and_rule_applied():
    g = load().resolve_asset_graph()
    cube = g.get(A("fin_reporting__buildriskcube"))
    assert cube.parent_keys == {A("fin_eod__sendtopartner"), A(["ctm_condition", "market_data_ready"])}
    for k in ["fin_reporting__buildriskcube", "fin_reporting__refreshbo", "fin_reporting__publishreport"]:
        assert g.get(A(k)).automation_condition is not None


def test_stub_fails_loudly():
    d = load(dry_run=True)
    job = d.resolve_implicit_global_asset_job_def().get_subset(asset_selection={A("fin_reporting__publishreport")})
    res = job.execute_in_process(instance=dg.DagsterInstance.ephemeral(), raise_on_error=False)
    assert not res.success
    text = " ".join(str(e.event_specific_data) for e in res.all_events if e.event_type_value == "STEP_FAILURE")
    assert "CTM-CAVEAT" in text


def test_bridge_in_demo_mode_and_actions_stopped():
    d = load(dry_run=True)
    job = d.resolve_implicit_global_asset_job_def().get_subset(asset_selection={A("fin_reporting__refreshbo")})
    assert job.execute_in_process(instance=dg.DagsterInstance.ephemeral()).success
    for name in ["fin_mail_on_notok__step_error_0", "fin_reporting_publishreport_mail_ok__asset_materialized_0"]:
        assert d.resolve_sensor_def(name).default_status == dg.DefaultSensorStatus.STOPPED
```

## 3. Conditions and On-Do actions shared by both

`src/<pkg>/defs/ctm_conditions/defs.yaml`:

```yaml
# Control-M conditions nothing in the export adds, and the rules for jobs that wait for another folder.
type: dagster_community_components.ExternalAssetCatalogComponent
attributes:
  assets:
    - key: ctm_condition/market_data_ready
      description: "Control-M condition MARKET_DATA_READY (no job in the export adds it): report a materialization when it is added"
      group_name: controlm_conditions
---
type: dagster_community_components.AutomationConditionApplicatorComponent
attributes:
  if_not_applied: error
  rules:
    - name: fin_reporting_wait
      selection: 'key:"fin_reporting__buildriskcube" or key:"fin_reporting__refreshbo" or key:"fin_reporting__publishreport"'
      cron_and_all_deps_updated: "0 21 * * 1,2,3,4,5"
      updates_reset_cron: "0 12 * * *"
      cron_timezone: America/New_York
      ignore_selection: 'key:"ctm_condition/market_data_ready"'
```

`src/<pkg>/defs/ctm_actions/defs.yaml` (the `Defaults.Job` mail applies to every job, so one automation lists them all; `%%JOBNAME` and `%%ODATE` in the mail become `{asset_key}` and `{logical_date}`):

```yaml
# Control-M On-Do actions and Shouts.
type: dagster_community_components.EventAutomationComponent
attributes:
  name: fin_mail_on_notok
  description: "Defaults.Job: On NOTOK mail fin-oncall@example.com (FIN_EOD and FIN_REPORTING jobs)"
  default_status: STOPPED
  when:
    - type: step_error
      asset_keys: [fin_eod__waitforglextract, fin_eod__loadgl, fin_eod__aggregatedaily, fin_eod__reconcilebalances, fin_eod__sendtopartner, fin_eod__monthendclose, fin_eod__pollprices, fin_reporting__buildriskcube, fin_reporting__refreshbo, fin_reporting__publishreport]
      only_final_failures: true
      skip_past_events: true
  then:
    - type: email
      smtp_host_env_var: SMTP_HOST
      smtp_port_env_var: SMTP_PORT
      smtp_user_env_var: SMTP_USER
      smtp_password_env_var: SMTP_PASSWORD
      from_addr: dagster@example.com
      to: [fin-oncall@example.com]
      subject_template: "{asset_key} failed for {logical_date}"
      body_template: "Control-M job {asset_key} ended NOTOK. Run {run_id}: {url}"
---
type: dagster_community_components.EventAutomationComponent
attributes:
  name: fin_reporting_publishreport_mail_ok
  description: "FIN_REPORTING/PublishReport: On OK mail risk-team@example.com"
  default_status: STOPPED
  when:
    - type: asset_materialized
      asset_keys: [fin_reporting__publishreport]
  then:
    - type: email
      smtp_host_env_var: SMTP_HOST
      smtp_port_env_var: SMTP_PORT
      smtp_user_env_var: SMTP_USER
      smtp_password_env_var: SMTP_PASSWORD
      from_addr: dagster@example.com
      to: [risk-team@example.com]
      subject_template: Risk report published
      body_template: "Report for {logical_date} is out. Run {run_id}: {url}"
```

The `If NOTOK` -> `Run FIN_RECOVERY/RestoreLastReport` action would be one more automation: `when: [{type: step_error, asset_keys: [fin_reporting__publishreport], only_final_failures: true, skip_past_events: true}]`, `then: [{type: materialize, asset_keys: [fin_recovery__restorelastreport]}]`, once the manual `FIN_RECOVERY` folder is migrated.

## Testing waits, mails and windows

`tests/test_waits.py` (the helpers are the ones of example 1). A rule is tested by moving the clock, on an instance on disk (`dg.instance_for_test()`; `if_running` and the sensors need one):

```python
import datetime as dt
from zoneinfo import ZoneInfo

import dagster as dg

from tests.helpers import load

A, NY = dg.AssetKey, ZoneInfo("America/New_York")
CUBE, SENT = A("fin_reporting__buildriskcube"), A("fin_eod__sendtopartner")


def asked_at(defs, updates, times):
    """When the rule asks for CUBE, given {time: updated asset}. The first time only starts the clock."""
    cursor, asked = None, []
    with dg.instance_for_test() as instance:
        for t in times:
            if t in updates:
                instance.report_runless_asset_event(dg.AssetMaterialization(updates[t]))
            result = dg.evaluate_automation_conditions(
                defs=defs, instance=instance, cursor=cursor,
                evaluation_time=dt.datetime(2027, 3, *t, tzinfo=NY))  # 1 March 2027 is a Monday
            cursor = result.cursor
            if result.get_num_requested(CUBE):
                asked.append(t)
                instance.report_runless_asset_event(dg.AssetMaterialization(CUBE))
    return asked


def test_early_and_late_upstream():
    defs = load(dry_run=True)
    assert asked_at(defs, {(1, 20, 0): SENT}, [(1, 18, 0), (1, 20, 0), (1, 21, 1), (1, 21, 2)]) == [(1, 21, 1)]
    assert asked_at(defs, {(1, 23, 0): SENT}, [(1, 18, 0), (1, 21, 1), (1, 23, 0), (1, 23, 1)]) == [(1, 23, 0)]


def test_yesterdays_update_does_not_count():
    times = [(1, 18, 0), (1, 20, 0), (1, 21, 1), (1, 21, 2), (1, 22, 0), (2, 12, 1), (2, 21, 1)]
    assert asked_at(load(dry_run=True), {(1, 20, 0): SENT, (1, 22, 0): SENT}, times) == [(1, 21, 1)]


def test_one_mail_per_failure(monkeypatch):
    sent = []

    class Mailbox:
        def __init__(self, *args): ...
        def __enter__(self): return self
        def __exit__(self, *exc): ...
        def starttls(self): ...
        def login(self, *args): ...
        def sendmail(self, sender, to, text): sent.append(to)

    monkeypatch.setattr("smtplib.SMTP", Mailbox)
    for name in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.setenv(name, "test-only")
    defs = load(dry_run=True)
    sensor = defs.resolve_sensor_def("fin_mail_on_notok__step_error_0")
    job = defs.resolve_implicit_global_asset_job_def().get_subset(asset_selection={A("fin_reporting__publishreport")})
    with dg.instance_for_test() as instance:
        cursor = None

        def look():
            nonlocal cursor
            cursor = sensor.evaluate_tick(dg.build_sensor_context(instance=instance, cursor=cursor, definitions=defs)).cursor
            return len(sent)

        assert look() == 0
        for n in (1, 2):
            job.execute_in_process(instance=instance, raise_on_error=False)
            assert look() == n and look() == n
```

A `run_window` closes by the real clock, so a folder's test gives another result at another time of day. Assert the window text on the component's YAML, and run the job with the window taken out in the test's copy of the project.

## Equivalence rows for these units

| Control-M | Dagster | Difference |
|---|---|---|
| FIN_EOD ordered on FIN_WORKDAYS at 18:00 EST | `fin_eod_schedule_1` `0 18 * * 1,2,3,4,5` America/New_York | none |
| WaitForGLExtract: 120 min, every 60 s, 1KB | `wait_until_asset` 7200 s / 60 s / 1024 bytes | none |
| LoadGL `%%$ODATE`, `%%$CALCDATE %%$ODATE -1` | `{ds_nodash}`, `{prev_ds_nodash}` | the schedule tick's date, not an ODATE kept across midnight |
| LoadGL On NOTOK rerun, limit 2, every 5 min | 2 retries, 300 s | none |
| GLSlots semaphore, LedgerLock mutex | pools `ctm_glslots`, `ctm_lock_ledgerlock` | limits set on the instance at cutover |
| ReconcileBalances exit 4 is OK | `success_exit_codes: [4]` | none |
| EodComplete adds FIN_EOD_COMPLETE | Dummy removed; deps on `fin_eod__sendtopartner` | none |
| MonthEndClose Confirm, L1 | no schedule | an operator starts it on the last day |
| PollPrices every 15 min 08:00-17:00 | `*/15 8-16 * * 1-5` + `run_window` | each tick its own date |
| FIN_REPORTING waits for FIN_EOD_COMPLETE, 21:00 | rule `cron_and_all_deps_updated: 0 21 * * 1-5` over the folder | only updates since 12:00 count; Control-M matches the order date |
| MARKET_DATA_READY (PreviousOrderDate) | external asset, ignored by the rule | date not matched; lineage only |
| RefreshBO (BusinessObjects) | `controlm_integration` bridge | stays in Control-M until ported |
| PublishReport `%%$PREV` | loud stub | deferred |
| Defaults NOTOK mail | `event_automation` step_error -> email | starts stopped |
