"""Rewrite of Control-M folder FIN_REPORTING (written from rewrite/fin_reporting.spec.md; the converter stubbed PublishReport).

job:FIN_REPORTING/BuildRiskCube: replaced by `fin_reporting__buildriskcube` (components/build_risk_cube/defs.yaml)
on:FIN_REPORTING/BuildRiskCube#1: replaced by `fin_reporting_buildriskcube_mail_7` (the shared event_automation mail in defs/ctm_actions; %%ODATE in the subject is the run timestamp)
job:FIN_REPORTING/RefreshBO: replaced by `fin_reporting__refreshbo` (kept on the Control-M bridge in defs/controlm_bridge: no registry component runs BusinessObjects reports)
on:FIN_REPORTING/RefreshBO#1: replaced by `fin_reporting_refreshbo_mail_8` (shared event_automation mail)
notify:FIN_REPORTING/RefreshBO#1: replaced by `fin_reporting__refreshbo` (its freshness policy from the converter; alerting on it is a Dagster+ alert policy)
job:FIN_REPORTING/PublishReport: replaced by `fin_reporting__publishreport` (Python asset below; %%RUNCOUNT is the Dagster attempt number, %%$PREV the previous weekday)
on:FIN_REPORTING/PublishReport#1: replaced by `fin_reporting_publishreport_mail_9` (shared event_automation mail on failure)
on:FIN_REPORTING/PublishReport#2: replaced by `fin_reporting_publishreport_mail_10` (shared event_automation mail on materialization)
on:FIN_REPORTING/PublishReport#3: replaced by `fin_recovery_restorelastreport_after_fin_reporting_publishreport` (event_automation launches FIN_RECOVERY/RestoreLastReport on failure)
cond:FIN_EOD_COMPLETE: replaced by `fin_reporting__buildriskcube` (dependency on fin_eod__sendtopartner, the job before the EodComplete Dummy)
cond:MARKET_DATA_READY: replaced by `fin_reporting__buildriskcube` (dependency on the external asset ctm_condition/market_data_ready; PreviousOrderDate is not checked)
profile:BO_PROD: dropped: used by Control-M itself (the bridge orders RefreshBO there)
profile:HADOOP_PROD: replaced by `fin_reporting__buildriskcube` (CTM_SPARK_MASTER and HADOOP_CONF_DIR on the code location)

Registry components: spark_submit_asset (tier unit: caveat, only its dry-run path is exercised here), event_automation and controlm_integration
(shared with the converter's project). Schedule: the folder starts at 21:00 Mon-Fri America/New_York through the converter's shared
automation rule on_cron(`0 21 * * 1,2,3,4,5`) in defs/ctm_conditions, which targets these asset keys (kept identical on purpose).
Not preserved or not verified: Run-As finops and agent host fin-agent-01 (everything runs on the code location); the folder variable
%%\\REPORT_BUCKET is read from CTM_VAR_REPORT_BUCKET; %%RUNCOUNT counts Dagster attempts of this step in one run (Control-M counts reruns
of the order, also across manual reruns); %%$PREV (the job's previous order date in its calendar) is computed as the previous
weekday Mon-Fri of the run's logical date, which matches the folder's WeekDays schedule but not a holiday calendar.
"""

import datetime as dt
import os
import subprocess

import dagster as dg


@dg.asset(
    name="fin_reporting__publishreport",
    deps=["fin_reporting__refreshbo"],
    group_name="fin_reporting",
    kinds={"controlm", "shell"},
    description="Control-M FIN_REPORTING/PublishReport (Job:Command), rewritten: %%RUNCOUNT is the attempt number, %%$PREV the previous weekday",
)
def fin_reporting__publishreport(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    runcount = context.retry_number + 1
    bucket = os.environ.get("CTM_VAR_REPORT_BUCKET", "")
    run_date = dt.date.fromisoformat(context.run.tags.get("dagster/scheduled_execution_time", dt.datetime.now().isoformat())[:10])
    prev = run_date - dt.timedelta(days=3 if run_date.weekday() == 0 else 1)   # previous Mon-Fri order date
    prev_odate = prev.strftime("%Y%m%d")
    command = f"/apps/risk/publish.sh {bucket} {runcount} {prev_odate}"
    if os.environ.get("CTM_DRY_RUN") == "1":
        context.log.info(f"dry run: {command}")
        return dg.MaterializeResult(metadata={"command": command, "dry_run": True})
    if not bucket:
        raise dg.Failure("CTM_VAR_REPORT_BUCKET is not set (Control-M folder variable REPORT_BUCKET)")
    proc = subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, encoding="utf-8", errors="replace")
    context.log.info(proc.stdout[-4000:])
    if proc.returncode != 0:
        raise dg.Failure(f"publish.sh exited {proc.returncode}: {proc.stderr[-2000:]}")
    return dg.MaterializeResult(metadata={"command": command, "runcount": runcount})
