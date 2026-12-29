# What to ask the customer for

1. Pipeline exports (`.slp`) per project, from the SnapLogic Manager or source control.
2. The task files (`.slt`) per project, exported with the pipelines: `convert` reads schedules and parameters from them. They hold each task's bearer token (`llfeed_token`): keep them out of shared folders. Without them, the Triggered and Scheduled Task list per project: task name, pipeline, schedule, and for triggered tasks the invocation URL from Task Details (the URL cannot be derived from the export).
3. Account (connection) names and types per pipeline, with the owner who can say which target system each one points at. Never credentials.
4. Snaplex layout and which pipelines run on which Snaplex, if networking matters.
5. Which pipelines are business critical, and the observed run durations and failure rate from the runtime history.
