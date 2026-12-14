"""RedwoodScript pattern `job_history`: a script or Report reads RunMyJobs's own job history or schedule (`executeObjectQuery(Job.TYPE, "select ... from Job ...")`,
`getJobByJobId`, `getChildJobs`): an audit report, a forecast of scheduled jobs, a status summary of the children.

Sources: tests/fixtures/redwood_public/useful-reports, Forecast_Scheduled_Jobs and the Audit_UserLastLoginTimes Report (Redwood Software, Apache-2.0).

That data goes away with RunMyJobs. In Dagster the same questions are asked of Dagster's run history: here an asset reads the instance's run records; at
scale, `RunHistoryToWarehouseJobComponent` copies run history into a warehouse table the report's query is rewritten against. Upcoming schedule ticks are in
the UI and the GraphQL API (`scheduleOrError { futureTicks }`).
"""
import dagster as dg


@dg.asset(kinds={"python"})
def some_work(context: dg.AssetExecutionContext) -> None:
    context.log.info("work")


@dg.asset(deps=[some_work], kinds={"python"})
def run_history_report(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    records = context.instance.get_run_records(limit=100)
    by_status: dict[str, int] = {}
    for r in records:
        by_status[r.dagster_run.status.value] = by_status.get(r.dagster_run.status.value, 0) + 1
    return dg.MaterializeResult(metadata={"runs": len(records), **{f"status_{k.lower()}": v for k, v in sorted(by_status.items())}})


defs = dg.Definitions(assets=[some_work, run_history_report])
