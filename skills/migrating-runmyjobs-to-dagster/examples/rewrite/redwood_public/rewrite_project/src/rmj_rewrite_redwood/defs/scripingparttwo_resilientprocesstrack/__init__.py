"""RunMyJobs process definition ScripingPartTwo_ResilientProcessTrack (RedwoodScript), rewritten from its spec (rewrite route).

The script runs Iterations (10) System_Sleep jobs of SleepTime (60) seconds one after another, waiting for each, records the count in output parameter
RanIterations, and after a restart continues from the count it had reached (reference/rewrite-patterns/submit-and-wait.md, wait-for-children.md,
output-parameters.md). Here the sleeps are mapped steps of one graph asset run one at a time (executor max_concurrent 1); a restart is re-execution from
failure, which skips the sleeps that finished; RanIterations is the asset's value and its materialization metadata.

- ScripingPartTwo_ResilientProcessTrack: replaced by `resilient_process_track` (reimplemented: submit_and_wait, wait_for_children, output_parameters; the sleeps are the mapped op `sleep_iteration`, RanIterations is metadata)
- System: replaced by `resilient_process_track` (queue System is pool `system` on the step that starts the iterations; `dagster instance concurrency set system <n>`, the export declares no limit)

Registry components: none.
Dropped: refreshObject and persist have no counterpart.
"""
import time

import dagster as dg


class TrackConfig(dg.Config):
    iterations: int = 10          # Iterations
    sleep_time: int = 60          # SleepTime, seconds


@dg.op(out=dg.DynamicOut(int), pool="system")
def iterations(context: dg.OpExecutionContext, config: TrackConfig):
    for i in range(config.iterations):
        yield dg.DynamicOutput(config.sleep_time, mapping_key=str(i))


@dg.op
def sleep_iteration(context: dg.OpExecutionContext, seconds: int) -> int:
    context.log.info("Submitting a sleep")
    time.sleep(seconds)
    return 1


@dg.op
def ran_iterations(context: dg.OpExecutionContext, done: list[int]):
    n = sum(done)
    yield dg.Output(n, metadata={"RanIterations": n})


@dg.graph_asset(group_name="scripingparttwo_resilientprocesstrack", kinds={"python"})
def resilient_process_track() -> int:
    return ran_iterations(iterations().map(sleep_iteration).collect())


scripingparttwo_resilientprocesstrack = dg.define_asset_job(
    "scripingparttwo_resilientprocesstrack", selection=[resilient_process_track],
    executor_def=dg.multiprocess_executor.configured({"max_concurrent": 1}))
