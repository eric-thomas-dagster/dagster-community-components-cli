# `job_history`: read RunMyJobs's job history or schedule

**Detected by** `executeObjectQuery(Job.TYPE, ...)`, `getJobByJobId`, `getChildJobs`; also every Report definition (its query is in the spec).

**RunMyJobs** (`useful-reports`): Forecast_Scheduled_Jobs walks the planned jobs to forecast what runs when; the Audit_UserLastLoginTimes Report queries
RunMyJobs's own tables. ScripingIntro_SubmitJobAndWaitWriteStatus reads its children's statuses.

That data goes away with RunMyJobs, so the report is rebuilt on Dagster's own history or retired:
- **Dagster** (`job_history.py`): an asset reads `context.instance.get_run_records(...)` and puts the counts in its metadata; the test runs some work and checks
  the report sees it;
- at scale, `RunHistoryToWarehouseJobComponent` (registry) copies run history into a warehouse table, and the report's query is rewritten against it;
- a forecast of scheduled jobs is the schedules' future ticks (Dagster UI, GraphQL `futureTicks`); a status summary of children is the run's step statuses.

**Header line:** `<call id>: replaced by `run_history_report` (reimplemented: job_history; reads Dagster's run records instead of RunMyJobs's Job table)`.

**What is lost:** history from before the cut-over (export it from RunMyJobs first if it matters), and RunMyJobs-specific columns.
