# RunMyJobs to Dagster mapping

What each Dagster target does, and how to set it up, is in `dagster-targets.md`.

Class: MECH = converter output expected correct; JUDG = confirm or fix; REDESIGN = needs a design decision; NONE = no automatic translation.

| RunMyJobs | Dagster | Class | Notes |
|---|---|---|---|
| Process definition, OS | `ShellCommandAssetComponent` (components output) or asset + subprocess | MECH | Parameters become `$name` substitutions and `RMJ_PARAM_*` env vars. `run_as` is not enforced (Dagster runs as the code-location user). |
| Process definition, Python | script file run by `ShellCommandAssetComponent`, or asset + subprocess | MECH | Job type `Python` (named in the RunMyJobs MCP docs). Parameters become `RMJ_PARAM_*` env vars. |
| Process definition, SQL | `SqlAssetComponent` (components output) or asset + SQLAlchemy | MECH | Both outputs read a SQLAlchemy URL from `RMJ_CONN_<NAME>` (`connection_string_env_var`, named `connection_env_var` since 0.10.210 and `connection_env` before registry 0.10.210). The component takes pool, retry, timeout, run window and `dry_run`. Only the shell path has been run against a real command; SQL was dry-run (and run with a missing connection to see it fail). |
| Process definition, RedwoodScript | loud stub asset (`RMJ-CAVEAT`), source in comments | JUDG (stub) | Port by hand or with the (planned) LLM pass. The stub fails until ported. |
| Process definition, Perl, CSH, PowerShell (type `PERL`, `CSH`/`TCSH`, `PS1`/`POWERSHELL`) | `ShellCommandAssetComponent` (python output: `run_shell`) running the interpreter (`perl`, `csh -f`, `pwsh -NoProfile -NonInteractive -File`) on a temporary copy of the script | JUDG | The registry shell component has no interpreter field (always `/bin/bash`), so the code location needs bash and the interpreter. Each parameter is set as a variable of the script's language from `RMJ_PARAM_<NAME>` (a PowerShell `param()` block gets them as arguments); the script text is not rewritten. How RunMyJobs hands parameters to these types is not verified. Type names from Redwood's type list, no real export sample (synthetic fixture `tests/fixtures/car_types`). |
| Process definition, SQLPLUS | shell component piping the script to `sqlplus -s -L /nolog` after a `CONNECT` read from `RMJ_SQLPLUS_<NAME>` | JUDG | `WHENEVER SQLERROR/OSERROR EXIT FAILURE` is added so a SQL error fails the step; parameters are env vars only (no `DEFINE`). Needs sqlplus on the code location. |
| Process definition, JDBC | `SqlAssetComponent` (python output: `run_sql`) with a SQLAlchemy URL from `RMJ_CONN_<NAME>` | JUDG | The JDBC URL must be rewritten as a SQLAlchemy URL; a result set written to a job file is not written (`sql_to_file_asset` would). |
| Process definition, CMD (Windows batch) | loud stub (`RMJ-CAVEAT`), source in comments | NONE (stub) | The registry shell component always runs `/bin/bash` and has no Windows support, so `cmd.exe` cannot run there (registry gap). |
| SAP_AbapRun, SAP_BW_ProcessChain | `SapJobTriggerAssetComponent` with `SapRFCResourceComponent`, in both outputs (python output writes it under `defs/components/`) | JUDG | `JOBNAME`, `ABAP_PROGRAM_NAME` and `ABAP_VARIANT_NAME` (as `variant_name`) are passed; any other call parameter is named in the note. Never run against a live SAP system. |
| Process definition, other connector types | loud stub | NONE (stub) | Needs a dedicated integration. |
| Chain: steps run in order, calls in a step run in parallel | assets with deps from every call in the previous step; one job per chain | MECH | Calls from a step with no calls inherit the prior step's deps. |
| Nested chain call | loud stub in the chain's place (order and downstream deps kept) | JUDG (stub) | Flatten into the parent or run as a separate job. |
| Submit frame element: interval, daily, weekly, monthly, cron | `ScheduleDefinition`, one per element | MECH | Multiple elements are a union of cycles; one schedule each. |
| Submit frame time window | hour range in cron | JUDG | Minute-level windows are rounded to hours. |
| "Last day of month", last or first business day of the month (model element `monthly` with `day: last`, `last_business_day`, `first_business_day`) | `CronScheduleComponent` with a candidate-day cron (`28-31`, `26-31`, `1-3`) and `calendar_condition` (`last_day_of_month`, `last_business_day_of_month`, `first_business_day_of_month`), in both outputs (python output: `existing_job_name` on the generated job) | MECH (last day) / JUDG (business days) | Business day = Monday to Friday in the component: a RunMyJobs work-day calendar with holidays is not followed. |
| Frame end date | `CronScheduleComponent` `end_date`, in both outputs (python output: `existing_job_name` on the generated job) | MECH | |
| Queue | pool on each asset | MECH | The limit must be configured in Dagster; the report lists each pool with the `dagster instance concurrency set` command and the run-monitoring setting that frees slots. See `dagster-targets.md`. |
| Maximum Starts | `RetryPolicy(max_retries=n-1)` | JUDG | Interpretation as total attempts is unconfirmed. |
| Status handler: restart step on error | `RetryPolicy` on the step's assets | MECH | |
| Other status handlers | none (not parsed yet) | JUDG | `EventAutomationComponent` (`run_status` trigger with `launch_job`, `retry_run` or notify actions) or `@run_failure_sensor` / `@run_status_sensor`; see `dagster-targets.md`. |
| Step or call precondition on a built-in weekly time window (`System_Week_<Day>`, `System_Week_WorkDays`; `IsOpen` or `IsClosed`) with an IANA time zone | `run_window: "00:00-24:00 <tz> <days>"` on the call's component, in both outputs (python output writes the call as a component); a chain whose steps all share the window can still be one task chain | MECH | Days read from the built-in name (work days = Monday to Friday); the built-in TimeWindow objects are not in exports. `CET`, `MET`, `EET`, `WET` are written as the city zone tzdata 2024b links them to. Outside the window the asset skips (RunMyJobs: Skipped). |
| Precondition on `System_Month_End`, `System_Month_LastWorkDay`, a custom time window, or an expression | none: a named "not enforced" caveat on the call | JUDG | Month windows need an "only on" rule the registry lacks (`run_window_exclude_dates` only excludes: `component-wishlist-open.md`); custom windows need the TimeWindow object; an expression (often a constant `false`, the call is disabled) has no equivalent. Chain preconditions are not mapped. |
| Events (file, raised) | `FilesystemMonitorSensorComponent` for files; `EventAutomationComponent` (`emit_event` + `asset_materialized`) for raised events | not built | File events have poll interval, minimum size and age; the sensor checks them. See `dagster-targets.md`. |
| Time window with closed dates (holidays, blackout days) | `run_window` + `run_window_exclude_dates` on the component, hand-written in the model | JUDG | Run on 0.10.206: excluded date skips, other date runs. The five named rules `month_end`, `month_start`, `first_business_day`, `last_business_day` and `weekend` are accepted by the 0.10.210 components (rejected by 0.10.207 and 0.10.209) and the loader passes them through; any other name (a single weekday, a holiday calendar by name) is rejected with a message: write those closed dates out as ISO dates. The extractor does not resolve TimeWindow objects; they appear as `unparsed_object` units. |
| Named calendar rule (month end, month start, first/last business day, weekend) | `run_window_exclude_dates` named rule | MECH | accepted since 0.10.210; a holiday calendar by name and nested time windows are not built, the dates must be listed (`component-wishlist-open.md` #1) |
| Object types the extractor does not read | pending `unparsed_object` unit per type | NONE | Recorded in the model YAML (`unparsed_objects`) so the manifest names them. |
| Process outputs (tables, files) | `metadata.produces` | not built | Real lineage needs external assets and table-level deps. |

## What the rewrite route does with the constructs the converter stubs or degrades

The second route (`SKILL.md`, "Two routes") writes these by hand from the spec. Status says what was actually run (the worked units are in `examples/rewrite/`); everything else is not run.

| Construct (converter today) | Rewrite route | Status |
|---|---|---|
| RedwoodScript process (loud stub) | ported to a Python asset; the header says `reimplemented` and names what was dropped (a RunMyJobs API lookup such as `getJobByName` has no Dagster counterpart). The stub gate fails while any `RMJ-CAVEAT` remains | run on a synthetic unit (`sample`, `CALC_MARGIN`): ported, gates pass. The source is synthetic, so this says nothing about real RedwoodScript volume |
| "Last day of month" submit-frame element (dropped, degraded) | a `@dg.schedule` function on `0 23 28-31 * *` that only requests a run when tomorrow is the 1st | run on `PURGE_TEMP` (synthetic): gate checks the schedule exists with an explicit time zone; the day logic itself is not tested by the gates |
| Step or call precondition with a time window not in the export (not enforced) | stays unenforced and says so (`dropped: ... needs the hours`); with the hours it would be a `run_window` | run: both routes leave it unenforced; the rewrite cannot know the window either |
| Step status handler: restart | retry policy on the asset that holds the call (the gate checks the number) | run |
| Notification step that only echoes (generated shell step) | a run-status sensor that logs (a real email target would use `EmailSendAssetComponent` or an `EventAutomationComponent` email action) | run on `sample` (`notify`); not materialized by the gate (a sensor) |
| Chain with parallel calls (one asset per call) or a linear chain (one task-chain asset) | assets with the same order, folded or split as the spec's data products suggest; the gate checks every earlier-to-later pair | run |
| Queue shared by several chains | one pool, one limit; the manifest queue unit completes only when every unit using it has passed | run on `linear_chain` (two chains, one queue) |
| SAP call with no job name or process chain in the export | cannot be ported: the rewrite stays a loud stub and fails the gate | run on `sample` (`LEGACY_SAP_EXTRACT`): deferred |
| Chains that call chains (inlined by the converter) | an estate decision (one pipeline, or parent over separate sub-pipelines), made from `ESTATE.md` | the estate view is produced and tested; only unit-level rewrites were written, the estate prompt was not followed |

## Confirmed from public documentation

(via search summaries of documentation.runmyjobs.cloud and docs.cs.redwood.com; the sites block automated fetches)

- Steps in a chain run in order; calls within a step run concurrently.
- Preconditions (time window and/or REL expression) are evaluated each time a step or chain runs, including restarts.
- Restart behavior is evaluated at the end of a step; status handlers can restart a step or the chain.
- Submit frames contain one or more elements; several elements form a union of cycles. Elements can be limited by a time window; frames can have an end date and a time zone.
- A time window is open when at least one of its elements is open; elements include their opening time but not their closing time; windows can include or exclude other windows.
- Raise-event and wait-event definitions can be gated by a time window. File events raise a parent event with poll interval, minimum size, minimum age and a file-in-use check.
- Objects export as XML inside CAR archives (export rule sets, "export with related objects"). Object type names seen: `JobDefinition`, `JobChain`. A community report says exports do not carry schedules.
- Inbound REST Extension: path of the form `/api-extension/External/REDWOOD/Redwood_RestService/rest/v1/JobDefinition/<partition>.<name>` (older version page); auth by Basic, Bearer token or API key.

## Verified against a real export sample

From a real `JobDefinition` XML (build 2023.2) and Redwood's description of the CAR layout:

- A CAR is a directory or zip with `META-INF/export-info.xml` (source-system, source-address, user, date) and one directory per object type holding `<partition>.<name>.xml` files. Folders are called Applications.
- `JobDefinition` elements used by the extractor: `Name`, `Partition@path`, `ParentApplication@path`, `JobDefinitionType@path` (e.g. `GLOBAL.RedwoodScript`), `DefaultQueue@path`, `Description` (may contain MadCap tags), `JobDefinitionParameter` (`Name`, `DataType`, `DefaultExpression`, `Direction`, `Nullable`), and `Script/Source`, `Script/RunAsUser`.
- Fields present but not yet mapped (flagged when set): `TimeWindow`, `Resource`, `RestartCount`, `ReturncodeMapToCompleted`, `JobTimeZone`, `HoldOnSubmit`, `CriticalProcess`.

## Unverified (check before relying)

- XML for chain definitions (steps, calls), queues (limits), time windows, events, and submit frames: no sample seen yet.
- REST endpoints for listing definitions. The `runmyjobs_integration` component's `/scheduler/api/...` paths do not match the documented Inbound REST path and were only tested against a mock.
- Exact meaning of "Maximum Starts".
- RedwoodScript API surface.

## Facts from the RunMyJobs MCP docs (supplied by the user)

- Job definition types named: RedwoodScript, Python, BASH. Business keys are `PARTITION.NAME`.
- `get_job_definition` returns the definition and its parameter schema (`JobDefinitionParameters`, parameter names from the `Name` field).
- Queues link to process servers through queue providers (`executionSize`, `held`, `holdLevel`, `inclusive`, `timeWindow`); `executionSize` as a concurrency limit is a hypothesis.
- Event definitions can be read and updated; events are raised and cleared by business key.
- No tool for listing chains, schedules or time windows appears in the catalog.

## Construct audit (what the converter handles, notes, or leaves open)

Read from `extract_car.py`, `convert.py`, the fixtures and the tests. Redwood's own documentation could not be fetched from the machine used (`docs.cs.redwood.com` did not resolve); the behaviors in the last column come from search-result summaries of the 9.2.9 docs and are not verified against a real export.

| Construct | Today | Open |
|---|---|---|
| Process definition types shell/bash/python/SQL/RedwoodScript; PERL, CSH, PS1, SQLPLUS, JDBC; CMD | converted / stub; the six newer types from Redwood's type names and a synthetic fixture (CMD a loud stub) | other definition types (Oracle extension types, FTP, web services, connectors) fall to "unmapped" stubs by type name; no real sample of any of these seen |
| Chain steps and calls, nested chains, parameters and references | converted (inlined) | none known from the fixtures |
| Step status handlers | restart step, mark completed, raise error mapped; any other action is a note | search summaries list Restart Chain, Request Restart, Continue and Otherwise: no sample, not mapped, noted only |
| Preconditions (time window, REL expression) | built-in weekly windows (`System_Week_*`) enforced as `run_window`; month windows, custom windows and expressions noted, not enforced | month-end / last-work-day need a registry "only on" rule; custom windows need the TimeWindow object's content (hand-written `run_window` covers the hours and `run_window_exclude_dates` the closed dates) |
| Time window / calendar objects, alert sources, libraries, process servers, any other unread object type | recorded in the model as `unparsed_objects`, one pending `unparsed_object` unit each | converting them needs real samples |
| Wait/raise events | wait events noted; file events hand-written | raised events not built |
| Submit frames | daily and interval from the data model reference (unverified shape); weekly, monthly (including last day and first/last business day, through `calendar_condition`), cron hand-written | the extractor does not read a monthly or last-day frame element from a CAR yet (no sample); named holiday calendars |
| Queues | pools (limits unverified) | |
| Notifications / alerts | mail steps are components; alert sources are `unparsed_object` units | |
| Library / definition packaging, export formats | CAR directory or zip, REST JSON | no other export format read |
