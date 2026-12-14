"""RunMyJobs process definition ScripingIntro_SubmitJobAndWait (RedwoodScript), rewritten from its spec (rewrite route).

The script submits the built-in System_Sleep with MilliSeconds = 60000 and waits for it (reference/rewrite-patterns/submit-and-wait.md): the sleep is an upstream
asset whose parameter is run config, and waiting is the dependency.

- ScripingIntro_SubmitJobAndWait: replaced by `submit_job_and_wait` (reimplemented: submit_and_wait; System_Sleep is the upstream asset `scripingintro_submitjobandwait_sleep`)
- System: replaced by `submit_job_and_wait` (queue System is pool `system`; set its limit with `dagster instance concurrency set system <n>`, the export declares none)

Registry components: none (the sleep is `time.sleep`; wait_until_asset waits for a clock time, not a duration).
Dropped: jcsSession.persist (the RunMyJobs transaction commit) has no counterpart.
"""
import time

import dagster as dg


class SleepConfig(dg.Config):
    milliseconds: int = 60000           # jp.setInValueNumber(new BigDecimal(60000))


@dg.asset(group_name="scripingintro_submitjobandwait", kinds={"python"})
def scripingintro_submitjobandwait_sleep(context: dg.AssetExecutionContext, config: SleepConfig) -> None:
    """System_Sleep, as the script submitted it."""
    context.log.info(f"sleeping {config.milliseconds} ms")
    time.sleep(config.milliseconds / 1000)


@dg.asset(deps=[scripingintro_submitjobandwait_sleep], pool="system", group_name="scripingintro_submitjobandwait", kinds={"python"})
def submit_job_and_wait(context: dg.AssetExecutionContext) -> None:
    """The script: it ends once the submitted sleep has finished (it does not run if the sleep failed)."""
    context.log.info("System_Sleep finished")


scripingintro_submitjobandwait = dg.define_asset_job("scripingintro_submitjobandwait", selection=[scripingintro_submitjobandwait_sleep, submit_job_and_wait])
