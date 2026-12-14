"""RedwoodScript pattern `wait_for_children`: the script submits N child jobs and completes only when they all have (`waitForAllChildren`,
`setCompletionStrategy(ExternalWaitForChildJobs)`), may resume after a restart (`getNumChildJobs`) and may kill its children when it fails (`killJobWithParent`).

Source: tests/fixtures/redwood_public/howto-webinar-scripting-part2, ScripingPartTwo_ResilientProcessAutodiscoverWaitKillChildren (Redwood Software, Apache-2.0):
Iterations sleeps of SleepTime seconds, one after another; a restart skips the ones already done.

In Dagster the children are steps of the asset's graph: a dynamic fan-out over the iterations, collected by the step that completes the asset. Waiting is the
fan-in. Resuming after a restart is Dagster's re-execution from failure (the finished steps are not run again). Killing the children when the parent fails
is terminating the run, which stops every step in it.
"""
import time

import dagster as dg


class LoopConfig(dg.Config):
    iterations: int = 3
    sleep_time: float = 1.0           # seconds, as the script's SleepTime


@dg.op(out=dg.DynamicOut(int))
def iterations(config: LoopConfig):
    for i in range(config.iterations):
        yield dg.DynamicOutput(i, mapping_key=str(i))


@dg.op(retry_policy=dg.RetryPolicy(max_retries=1))
def sleep_once(context: dg.OpExecutionContext, i: int) -> int:
    """One child job (System_Sleep with MilliSeconds = SleepTime * 1000)."""
    context.log.info(f"Running Sleep iteration {i}")
    time.sleep(0.01)
    return i


@dg.op
def all_children_done(done: list[int]) -> int:
    return len(done)


@dg.graph_asset
def resilient_process() -> int:
    return all_children_done(iterations().map(sleep_once).collect())


defs = dg.Definitions(assets=[resilient_process])
