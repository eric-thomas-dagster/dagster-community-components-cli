"""RedwoodScript pattern `submit_and_wait`: the script submits another definition, sets its parameters and waits for it (`jcsSession.waitForJob(aJob)`).

Source: tests/fixtures/redwood_public/howto-webinar-scripting-introduction, ScripingIntro_SubmitJobAndWait (Redwood Software, Apache-2.0): it submits the built-in
System_Sleep with MilliSeconds=60000 and waits for it. In Dagster the submitted job is an upstream asset: waiting is lineage, the parameter is run config.
"""
import time

import dagster as dg


class SleepConfig(dg.Config):
    milliseconds: int = 60000          # the parameter the script set on the submitted job (jp.setInValueNumber(new BigDecimal(60000)))


@dg.asset(kinds={"python"})
def system_sleep(context: dg.AssetExecutionContext, config: SleepConfig) -> None:
    """The submitted definition (RunMyJobs built-in System_Sleep)."""
    context.log.info(f"sleeping {config.milliseconds} ms")
    time.sleep(config.milliseconds / 1000)


@dg.asset(deps=[system_sleep], kinds={"python"})
def submit_job_and_wait(context: dg.AssetExecutionContext) -> None:
    """The script itself: whatever it did after waitForJob runs here, after the sleep has finished (and not at all if it failed)."""
    context.log.info("the submitted job finished")


submit_and_wait_job = dg.define_asset_job("scriptingintro_submitjobandwait", selection=[system_sleep, submit_job_and_wait])
defs = dg.Definitions(assets=[system_sleep, submit_job_and_wait], jobs=[submit_and_wait_job])
