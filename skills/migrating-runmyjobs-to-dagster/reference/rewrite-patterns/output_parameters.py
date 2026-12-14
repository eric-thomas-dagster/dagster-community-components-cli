"""RedwoodScript pattern `output_parameters`: the script writes an output parameter (`jcsJobContext.setJobOutputParameter("RanIterations", ...)`) that a later
step or a restart reads back (`getOutValueNumber`).

Source: tests/fixtures/redwood_public/howto-webinar-scripting-part2, ScripingPartTwo_ResilientProcessTrack (Redwood Software, Apache-2.0).

In Dagster an output parameter is the asset's value (passed to downstream assets through the IO manager) and, to be visible in the UI and to the next run, its
materialization metadata. "Read back on restart" is the previous materialization's metadata.
"""
import dagster as dg


@dg.asset(kinds={"python"})
def resilient_process_track(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    prev = context.instance.get_latest_materialization_event(context.asset_key)
    ran = int(prev.asset_materialization.metadata["RanIterations"].value) if prev and "RanIterations" in prev.asset_materialization.metadata else 0
    iterations = 3
    for i in range(ran, iterations):
        context.log.info(f"Running Sleep iteration {i}")
    return dg.MaterializeResult(metadata={"RanIterations": iterations})


@dg.asset(kinds={"python"})
def iterations_value(context: dg.AssetExecutionContext) -> int:
    """When a later step needs the value itself, return it: the downstream asset gets it as an input."""
    return 3


@dg.asset(kinds={"python"})
def uses_iterations(context: dg.AssetExecutionContext, iterations_value: int) -> None:
    context.log.info(f"the upstream step ran {iterations_value} iterations")


defs = dg.Definitions(assets=[resilient_process_track, iterations_value, uses_iterations])
