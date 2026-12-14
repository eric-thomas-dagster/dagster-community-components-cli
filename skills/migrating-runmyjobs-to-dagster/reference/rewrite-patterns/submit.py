"""RedwoodScript pattern `submit`: the script submits another definition and does not wait (fire and forget), possibly standalone, on a queue, or later.

Sources (tests/fixtures/redwood_public/howto-webinar-scripting-introduction, Redwood Software, Apache-2.0): ScripingIntro_SubmitJob (submit, no wait),
ScripingIntro_SubmitJobStandalone (`aJob.setParentJob(null)`, `aJob.setQueue(jcsSession.getQueueByName("System_Maintenance"))`) and
ScripingIntro_SubmitJobStandaloneInTheFuture (`aJob.setRequestedStartTime(DateTimeZone.expressionNow("add 1 hour"))`).

In Dagster the submitted work is a downstream asset in its own run, started by the submitter's success, not inside the submitter's run:
- no wait: an automation condition (`eager()`) on the submitted asset starts it after each new materialization of the submitter, in a separate run;
- the queue: a pool;
- one hour later: a sensor that requests the run once an hour has passed since the submitter's materialization.
"""
import datetime
import time

import dagster as dg


@dg.asset(kinds={"python"})
def submit_job(context: dg.AssetExecutionContext) -> None:
    """The script. Its only effect in RunMyJobs was the submit, so the asset just records that it ran."""
    context.log.info("submitting System_Sleep")


@dg.asset(deps=[submit_job], pool="system_maintenance", automation_condition=dg.AutomationCondition.eager(), kinds={"python"})
def system_sleep(context: dg.AssetExecutionContext) -> None:
    """The submitted definition: its own run (standalone), queue System_Maintenance as a pool, started after submit_job without submit_job waiting for it."""
    time.sleep(0.01)


@dg.asset(deps=[submit_job], pool="system_maintenance", kinds={"python"})
def system_sleep_in_an_hour(context: dg.AssetExecutionContext) -> None:
    """The 'in the future' variant: started by the sensor below, an hour after submit_job."""


later_job = dg.define_asset_job("system_sleep_in_an_hour_job", selection=[system_sleep_in_an_hour])


@dg.sensor(job=later_job, minimum_interval_seconds=60, default_status=dg.DefaultSensorStatus.STOPPED)
def an_hour_after_submit_job(context: dg.SensorEvaluationContext):
    ev = context.instance.get_latest_materialization_event(dg.AssetKey("submit_job"))
    if ev is None or str(ev.run_id) == (context.cursor or ""):
        return dg.SkipReason("no new materialization of submit_job")
    due = datetime.datetime.fromtimestamp(ev.timestamp, datetime.timezone.utc) + datetime.timedelta(hours=1)
    if datetime.datetime.now(datetime.timezone.utc) < due:
        return dg.SkipReason(f"due at {due.isoformat()}")
    context.update_cursor(str(ev.run_id))
    return dg.RunRequest(run_key=ev.run_id)


defs = dg.Definitions(assets=[submit_job, system_sleep, system_sleep_in_an_hour], jobs=[later_job], sensors=[an_hour_after_submit_job])
