"""RunMyJobs process definition ScripingPartTwo_TemporaryCountedLock (RedwoodScript), rewritten from its spec (rewrite route).

The script submits Iterations (10) System_Sleep jobs of SleepTime (60) seconds under a temporary counted lock of MaxParallel (3), kills them if it is killed, and
completes when they all have (reference/rewrite-patterns/locks.md, wait-for-children.md, submit.md). Here the sleeps are a fan-out inside one graph asset, the
temporary counted lock is the job's executor limit (max_concurrent = MaxParallel), and completion is the fan-in.

- ScripingPartTwo_TemporaryCountedLock: replaced by `temporary_counted_lock` (reimplemented: submit, wait_for_children, lock; the children are the mapped op `sleep_once`, MaxParallel is the job executor's max_concurrent)
- System: replaced by `temporary_counted_lock` (queue System is pool `system` on the step that starts the children; `dagster instance concurrency set system <n>`, the export declares no limit)

Registry components: none.
Not preserved: MaxParallel is fixed in code (3) because an executor limit is set when the job is defined; a run-time value needs a pool limit instead.
killJobWithParent is terminating the run, which stops every child step. Dropped: registerAsTemporaryObject and persist have no counterpart.
"""
import time

import dagster as dg

MAX_PARALLEL = 3          # the MaxParallel parameter's default


class LoopConfig(dg.Config):
    iterations: int = 10          # Iterations
    sleep_time: int = 60          # SleepTime, seconds


@dg.op(out=dg.DynamicOut(int), pool="system")
def start_children(context: dg.OpExecutionContext, config: LoopConfig):
    for i in range(config.iterations):
        context.log.info(f"Submitting a sleep, iteration {i}")
        yield dg.DynamicOutput(config.sleep_time, mapping_key=str(i))


@dg.op
def sleep_once(context: dg.OpExecutionContext, seconds: int) -> int:
    """System_Sleep with MilliSeconds = SleepTime * 1000."""
    time.sleep(seconds)
    return seconds


@dg.op
def all_children_done(context: dg.OpExecutionContext, done: list[int]) -> int:
    context.log.info(f"{len(done)} sleeps finished")
    return len(done)


@dg.graph_asset(group_name="scripingparttwo_temporarycountedlock", kinds={"python"})
def temporary_counted_lock() -> int:
    return all_children_done(start_children().map(sleep_once).collect())


scripingparttwo_temporarycountedlock = dg.define_asset_job(
    "scripingparttwo_temporarycountedlock", selection=[temporary_counted_lock],
    executor_def=dg.multiprocess_executor.configured({"max_concurrent": MAX_PARALLEL}))
