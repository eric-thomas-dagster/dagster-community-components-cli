"""RedwoodScript pattern `lock`: work runs under a job lock: one at a time (`LockType` default), or at most N at a time (`LockType.Counted`, `setMaxCount`),
often a temporary lock for one parent job's children (`registerAsTemporaryObject`).

Sources: tests/fixtures/redwood_public/howto-webinar-scripting-part2, ScripingPartTwo_TemporaryLock and ScripingPartTwo_TemporaryCountedLock (Redwood Software, Apache-2.0).

In Dagster:
- a lock shared by several jobs or definitions (a named, permanent lock): a pool, limited on the instance (`dagster instance concurrency set <pool> <n>`);
- a temporary lock over one parent's children (TemporaryCountedLock: MaxParallel children of THIS run at once): the run's executor limit
  (`max_concurrent` on the multiprocess executor), so other runs are not affected.
"""
import time

import dagster as dg


@dg.op(out=dg.DynamicOut(int))
def iterations():
    for i in range(4):
        yield dg.DynamicOutput(i, mapping_key=str(i))


@dg.op(pool="sleep_lock")
def sleep_once(i: int) -> int:
    """pool="sleep_lock" is the permanent-lock form: set its limit with `dagster instance concurrency set sleep_lock 1` (TemporaryLock) or N."""
    time.sleep(0.01)
    return i


@dg.op
def done(xs: list[int]) -> int:
    return len(xs)


@dg.graph_asset
def temporary_counted_lock() -> int:
    return done(iterations().map(sleep_once).collect())


MAX_PARALLEL = 2      # the script's MaxParallel parameter
counted_lock_job = dg.define_asset_job("scriptingparttwo_temporarycountedlock", selection=[temporary_counted_lock],
                                       executor_def=dg.multiprocess_executor.configured({"max_concurrent": MAX_PARALLEL}))
defs = dg.Definitions(assets=[temporary_counted_lock], jobs=[counted_lock_job])
