# RunMyJobs to Dagster mapping

What each Dagster target does, and how to set it up, is in `dagster-targets.md`.

Class: MECH = converter output expected correct; JUDG = confirm or fix; REDESIGN = needs a design decision; NONE = no automatic translation.

| RunMyJobs | Dagster | Class | Notes |
|---|---|---|---|
| Process definition, OS | `ShellCommandAssetComponent` (components output) or asset + subprocess | MECH | Parameters become `$name` substitutions and `RMJ_PARAM_*` env vars. `run_as` is not enforced (Dagster runs as the code-location user). |
| Process definition, Python | script file run by `ShellCommandAssetComponent`, or asset + subprocess | MECH | Job type `Python` (named in the RunMyJobs MCP docs). Parameters become `RMJ_PARAM_*` env vars. |
| Process definition, SQL | `SqlAssetComponent` (components output) or asset + SQLAlchemy | MECH | Both outputs read a SQLAlchemy URL from `RMJ_CONN_<NAME>` (`connection_string_env_var`, named `connection_env_var` since 0.10.210 and `connection_env` before registry 0.10.210). The component takes pool, retry, timeout, run window and `dry_run`. Only the shell path has been run against a real command; SQL was dry-run (and run with a missing connection to see it fail). |
| Process definition, RedwoodScript | loud stub asset (`RMJ-CAVEAT`), source in comments | JUDG (stub) | Port with the rewrite route (`analyze`, `prompt`, `accept`; the RedwoodScript patterns and their Dagster shapes are in `reference/rewrite-patterns/`) or by hand. The stub fails until ported. |
| Process definition, RedwoodScript or an unmapped type, with `convert --bridge` (opt-in) | an asset in group `rmj_bridge`: one `runmyjobs_integration` document (`api_style: inbound_rest`, 0.10.232) submits the definition by name to RunMyJobs (`POST <RMJ_BRIDGE_ENDPOINT>/rest/v1/Job/<definition>/submit`, X-API-KEY from `RMJ_BRIDGE_API_KEY`, TLS verified) and polls its status; literal parameters are sent, expression parameters are left to RunMyJobs' defaults. A script that administers RunMyJobs (repository_admin pattern), an SAP job with its component, a path asset key and a partitioned step are not bridged | JUDG (needs review) | RunMyJobs keeps running it until it is ported; the status path is unconfirmed against a tenant (`status_path` overrides it) |
| Process definition, Perl, CSH, KSH, PowerShell (type `PERL`, `CSH`/`TCSH`, `KSH`, `PS1`/`POWERSHELL`) | `ShellCommandAssetComponent` with `interpreter` (`perl`, `csh`, `ksh`, `pwsh`) and `script` (0.10.227), in both outputs (python output writes the component under `defs/components/`) | JUDG | The component writes the script to a temporary file and runs it with the interpreter, which must be installed on the code location. Each parameter is set as a variable of the script's language from `RMJ_PARAM_<NAME>` (a PowerShell `param()` block gets them as named arguments); the script text is not rewritten. How RunMyJobs hands parameters to these types is not verified. Type names from Redwood's type list, no real export sample (synthetic fixture `tests/fixtures/car_types`). Run: Perl and KSH (Linux), in generated projects. |
| Process definition, SQLPLUS | shell component piping the script to `sqlplus -s -L /nolog` after a `CONNECT` read from `RMJ_SQLPLUS_<NAME>` | JUDG | `WHENEVER SQLERROR/OSERROR EXIT FAILURE` is added so a SQL error fails the step; parameters are env vars only (no `DEFINE`). Needs sqlplus on the code location. |
| Process definition, JDBC | `SqlAssetComponent` (python output: `run_sql`) with a SQLAlchemy URL from `RMJ_CONN_<NAME>` | JUDG | The JDBC URL must be rewritten as a SQLAlchemy URL; a result set written to a job file is not written (`sql_to_file_asset` would). |
| Process definition, CMD (Windows batch) | `ShellCommandAssetComponent` with `interpreter: cmd` and `script` (0.10.227) | JUDG | Needs a Windows code location (cmd.exe). Parameters arrive as `RMJ_PARAM_<NAME>` and are set with `@set "NAME=..."`. Run on Windows in generated projects, both outputs. |
| SAP_AbapRun, SAP_BW_ProcessChain | `SapJobTriggerAssetComponent` with `SapRFCResourceComponent`, in both outputs (python output writes it in the chain's `components/` folder) | JUDG | `JOBNAME`, `ABAP_PROGRAM_NAME` and `ABAP_VARIANT_NAME` (as `variant_name`) are passed; any other call parameter is named in the note. Never run against a live SAP system. |
| Process definition, other connector types | loud stub | NONE (stub) | Needs a dedicated integration. |
| Chain: steps run in order, calls in a step run in parallel | assets with deps from every call in the previous step; one job per chain | MECH | Calls from a step with no calls inherit the prior step's deps. |
| Nested chain call | loud stub in the chain's place (order and downstream deps kept) | JUDG (stub) | Flatten into the parent or run as a separate job. |
| Submit frame element: interval, daily, weekly, monthly, cron | `ScheduleDefinition`, one per element | MECH | Multiple elements are a union of cycles; one schedule each. |
| Submit frame time window | hour range in cron | JUDG | Minute-level windows are rounded to hours. |
| "Last day of month", last or first business day of the month (model element `monthly` with `day: last`, `last_business_day`, `first_business_day`) | `CronScheduleComponent` with a candidate-day cron (`28-31`, `26-31`, `1-3`; with holidays `24-31` / `1-8`) and `calendar_condition` (`last_day_of_month`, `last_business_day_of_month`, `first_business_day_of_month`) plus `holidays` / `holiday_calendar` when the schedule in the model has them (0.10.227), in both outputs (python output: `existing_job_name` on the generated job) | MECH (last day; business days with holidays) / JUDG (business days with no holidays known) | Business day = Monday to Friday minus the schedule's holidays. A Monday-to-Friday weekly frame with holidays gets `calendar_condition: business_day`. The extractor reads no holiday list from an export: add `holidays` or `holiday_calendar` to the schedule in the model. |
| Frame end date | `CronScheduleComponent` `end_date`, in both outputs (python output: `existing_job_name` on the generated job) | MECH | |
| Queue | pool on each asset | MECH | The limit must be configured in Dagster; the report lists each pool with the `dagster instance concurrency set` command and the run-monitoring setting that frees slots. See `dagster-targets.md`. |
| Maximum Starts | `RetryPolicy(max_retries=n-1)` | JUDG | Interpretation as total attempts is unconfirmed. |
| Status handler: restart step on error | `RetryPolicy` on the step's assets | MECH | |
| Status handler: mark completed on error | `continue_on_failure: true` on the shell component or the task-chain step (0.10.227); python output: the runtime's `ignore_failure` | MECH | The asset materializes with `failed`, `exit_code` and `failure_reason` metadata and the chain continues; the WARN asset check `tolerated_failure` (`failure_check: warn`, 0.10.230) shows the failure. Standalone SQL, mail and SAP components have no such field: a failure still fails them (said in the note). |
| JobFileSearch on a process definition that sets Error when a pattern is found in the job's output (`stdout.log`, `stderr.log`, `*`) | `fail_on_output_pattern` on the shell component or task-chain command step (0.10.227) | JUDG | Wildcard patterns become a regex (`IgnoreCase` as `(?i)`, `EntireLine` anchored). A search of another file, a line range, `Reverse` or another status stays a named note, as does a search set on a chain (the real export's case). |
| Linear chain, one call per step, all shell / script / SQL / Python / mail (static recipients, subject and body) / SAP background job, same queue and window | one `TaskChainAssetComponent` (components output, `--chains task`) | MECH | Each step keeps its own `timeout_seconds`, `retries` (+ `retry_delay_seconds: 60`) and `continue_on_failure` (0.10.227); `email` steps read `SMTP_HOST`/`SMTP_USER`/`SMTP_PASSWORD`, `sap_job` steps the `sap_rfc` resource. A BW process chain or a run-time mail field keeps the chain as one asset per call. |
| `System_Sleep` call | `WaitUntilAssetComponent` (`condition: delay`, components output; 0.10.227 `dry_run` and `pool`) | MECH | A windowed sleep, a sleep inside a task chain, or python output keep the shell `sleep`. |
| Other status handlers | none (not parsed yet) | JUDG | `EventAutomationComponent` (`run_status` trigger with `launch_job`, `retry_run` or notify actions) or `@run_failure_sensor` / `@run_status_sensor`; see `dagster-targets.md`. |
| Step or call precondition on a built-in weekly time window (`System_Week_<Day>`, `System_Week_WorkDays`; `IsOpen` or `IsClosed`) with an IANA time zone | `run_window: "00:00-24:00 <tz> <days>"` on the call's component, in both outputs (python output writes the call as a component); a chain whose steps all share the window can still be one task chain | MECH | Days read from the built-in name (work days = Monday to Friday); the built-in TimeWindow objects are not in exports. `CET`, `MET`, `EET`, `WET` are written as the city zone tzdata 2024b links them to. Outside the window the asset skips (RunMyJobs: Skipped). |
| Precondition on `System_Month_End`, `System_Month_LastWorkDay` | `run_window: "00:00-24:00 <tz>"` plus `run_window_only_on: [month_end]` / `[last_business_day]` (IsOpen) or the same rule in `run_window_exclude_dates` (IsClosed), 0.10.227 | MECH | Dates are judged in the window's zone (CET and the like written as a city zone). Combined with a weekday window, the weekdays stay in `run_window`. Business days are Monday to Friday unless the model adds `run_window_holidays` / `run_window_holiday_calendar`. On other days the call does no work and materializes marked skipped (`on_window_closed: continue`, 0.10.230), so the next steps run as in RunMyJobs. Run in generated projects on 2026-10-29/30/31. |
| Precondition on a custom time window or an expression | none: a named "not enforced" caveat on the call | JUDG | Custom windows need the TimeWindow object; an expression (often a constant `false`, the call is disabled) has no equivalent. Chain preconditions are not mapped. |
| Events (file, raised) | Raised by a definition of the export (hand-written `raise_events`) or a file it writes (`outputs`): a dependency on the upstream pipeline's terminal assets + `AutomationConditionApplicatorComponent` (`all_of_updated_since_last_run`); raised outside the export: `rmj_event/<event>` in an `ExternalAssetCatalogComponent` + the same rule; other file events: `FilesystemMonitorSensorComponent` | JUDG | File events have poll interval, minimum size and age; the sensor checks them. A raise on a status other than Completed stays an external asset. See SKILL.md "What the output looks like". |
| Time window with closed dates or holidays | `run_window` + `run_window_exclude_dates` / `run_window_only_on` / `run_window_holidays` / `run_window_holiday_calendar` on the component, hand-written in the model | JUDG | Both rule lists take ISO dates and the 0.10.227 vocabulary: `month_end`, `month_start`, `first_business_day`, `last_business_day`, `business_day`, `holiday`, `weekend`, a weekday name, `day_of_month:N`. A holiday calendar by code (`US`, `DE-BY`, `NYSE`) needs the `holidays` package (the generated project depends on it); an unknown code fails in the loader. The extractor does not resolve TimeWindow objects; they appear as `unparsed_object` units. |
| Named calendar rule (month end, month start, first/last business day, business day, holiday, weekend, weekday, day of month) | `run_window_exclude_dates` / `run_window_only_on` rule | MECH | five rules since 0.10.210, the rest since 0.10.227; nested time windows are not built |
| Object types the extractor does not read | pending `unparsed_object` unit per type, with a hint for Trigger, Library, TimeWindow and the like; Application and Partition (folders) are reported as converted | NONE | Recorded in the model YAML (`unparsed_objects`) so the manifest names them. |
| Call parameter set by an expression (`=Loop.getString('x')`, `=Time.now(...)`, `${...}`) | passed as an empty string; the unit needs review | JUDG | RunMyJobs evaluates the expression when the job starts; the converter does not, so the parameter needs a literal or code in the step. Shape from Redwood's public exports. |
| Loop over a Table (`jcsJobContext.loopOverNextJobChainStep` in a RedwoodScript step, `=Loop.getString('<column>')` in the next step) | static partitions (`partition_type: static`, `partition_values`; `dg.StaticPartitionsDefinition` in python output) keyed by the column's values; the looped parameter is the partition key; the driver step and its inline definition go | JUDG | Only when the Table is in the export, the next step reads one column with distinct values, and the chain has no schedule; otherwise named on the chain. A run materializes one row; a backfill of every partition runs them all. Run in generated projects (both outputs, task chain too). |
| Report definition (type `GLOBAL.Report`) and its `Report` object | stub that keeps the report's query | JUDG (stub) | Its data is RunMyJobs' own repository: rebuild on Dagster's run history or the audited database, or retire it. |
| Process outputs (tables, files) | `metadata.produces` | not built | Real lineage needs external assets and table-level deps. |

## What the rewrite route does with the constructs the converter stubs or degrades

The second route (`SKILL.md`, "Two routes") writes these by hand from the spec. Status says what was actually run (the worked units are in `examples/rewrite/`); everything else is not run.

| Construct (converter today) | Rewrite route | Status |
|---|---|---|
| RedwoodScript process (loud stub) | ported following the pattern(s) the spec names (`reference/rewrite-patterns/`: a submitted definition becomes an upstream or downstream asset, waiting is lineage, locks are pools or an executor limit, output parameters are values or metadata, a table loop is static partitions); the header says `reimplemented` and names what was dropped. Repository-admin scripts stay stubbed. The stub gate fails while any `RMJ-CAVEAT` remains | run on a synthetic unit (`sample`, `CALC_MARGIN`) and on four units of Redwood's public exports (`examples/rewrite/redwood_public/`: a table loop, submit and wait, a counted lock with children, a resumable tracker); see `reference/rewrite-route.md` for the gate results |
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
| Process definition types shell/bash/python/SQL/RedwoodScript; PERL, CSH, KSH, PS1, CMD, SQLPLUS, JDBC | converted (scripts through the shell component's `interpreter`, 0.10.227) / stub (RedwoodScript); the newer types from Redwood's type names and a synthetic fixture | other definition types (Oracle extension types, FTP, web services, connectors) fall to "unmapped" stubs by type name; no real sample of any of these seen, so `object_store_copy_asset` and `http_external_asset` are not mapped yet |
| Chain steps and calls, nested chains, parameters and references | converted (inlined) | none known from the fixtures |
| Step status handlers | restart step, mark completed, raise error mapped; any other action is a note | search summaries list Restart Chain, Request Restart, Continue and Otherwise: no sample, not mapped, noted only |
| Preconditions (time window, REL expression) | built-in weekly windows (`System_Week_*`) as `run_window`; month windows (`System_Month_End`, `System_Month_LastWorkDay`) as `run_window_only_on` / `run_window_exclude_dates` (0.10.227); custom windows and expressions noted, not enforced | custom windows need the TimeWindow object's content (hand-written `run_window` and the calendar fields cover it) |
| Time window / calendar objects, alert sources, libraries, process servers, any other unread object type | recorded in the model as `unparsed_objects`, one pending `unparsed_object` unit each | converting them needs real samples |
| Wait/raise events | wait events read (CAR); raise events and file events hand-written | built: dependency on the raising pipeline, or an external asset |
| Submit frames | daily and interval from the data model reference (unverified shape); weekly, monthly (including last day and first/last business day, through `calendar_condition`), cron hand-written | the extractor does not read a monthly or last-day frame element from a CAR yet (no sample); named holiday calendars |
| Queues | pools (limits unverified) | |
| Notifications / alerts | mail steps are components; alert sources are `unparsed_object` units | |
| Library / definition packaging, export formats | CAR directory or zip, REST JSON | no other export format read |
