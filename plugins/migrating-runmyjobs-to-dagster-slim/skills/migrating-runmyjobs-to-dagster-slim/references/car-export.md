# Reading a RunMyJobs export

How to read a CAR export (and loose job definition XML) as text, element by element, to write the spec. Never run anything from the export. Shapes marked *unverified* come from Redwood's documentation and search summaries, not from a real export: check them against the user's files.

## Contents

- [The CAR layout](#the-car-layout)
- [A process definition](#a-process-definition)
- [A chain](#a-chain)
- [Events, tables and other objects](#events-tables-and-other-objects)
- [Submit frames and time windows](#submit-frames-and-time-windows)
- [Inventory commands](#inventory-commands)
- [Reading a live server](#reading-a-live-server)
- [A job listing instead of an export](#a-job-listing-instead-of-an-export)

## The CAR layout

A CAR (Carry-Forward archive) is a zip or a folder:

```
META-INF/export-info.xml        source system, address, user, export date
JobDefinition/<PARTITION>.<Name>.xml
EventDefinition/<PARTITION>.<Name>.xml
Table/ TableDefinition/ Queue/ SubmitFrame/ TimeWindow/ Report/ Library/ Trigger/ Application/ Partition/ ...
```

One file per object, named `<partition>.<name>.xml`. Business keys are `PARTITION.NAME` (`GLOBAL.ReplenishShop`); references to other objects are elements with `type` and `path` attributes (`<JobDefinition type="JobDefinition" path="GLOBAL.System_DoNothing" />`). Folders are called Applications. Unzip a CAR into its own new, empty folder before reading it.

Most elements in an export are empty (`<KeepAmount />`): skip them. Only the elements below matter for a migration.

## A process definition

`JobDefinition/<P>.<Name>.xml` with no `<JobChain>` child:

| Element | Meaning | Goes to |
|---|---|---|
| `Name`, `Partition@path`, `ParentApplication@path`, `Description` | identity (descriptions may hold MadCap tags: strip them) | asset name, `group_name`, tags, `description` |
| `JobDefinitionType@path` | the type, last segment (`GLOBAL.RedwoodScript`, `GLOBAL.BASH`, `GLOBAL.JobChain`) | [mapping.md](mapping.md#process-definition-types) |
| `Script/Source` | the script or SQL, verbatim (inside CDATA) | `command` / `script` / `sql` |
| `Script/RunAsUser` | OS user the script runs as | `run_as_user` or a declared loss |
| `JobDefinitionParameter` (`Name`, `DataType`, `DefaultExpression`, `Direction` In/Out/InOut, `Nullable`, `Password`) | parameters | `env_vars`; [mapping.md](mapping.md#parameters) |
| `DefaultQueue@path` | queue | `pool` |
| `FinalStatusHandler` (`Status`, `Action`, `RestartDelayAmount`, `RestartDelayUnits`; *from the data model*) with `RestartCount` as its limit | restarts of the definition | `retry_policy_max_retries`, only with a restart action: [runtime-rules.md](runtime-rules.md#restarts-on-a-definition) |
| `JobDefinitionAction` (`Type`, `Source`, `Enabled`) | RedwoodScript that runs before or after the job | [mapping.md](mapping.md#process-definition-types) |
| `JobDefinitionJobLock` (`JobLock@path`, `Behavior`, `RequiredCount`; *from the data model*) | a lock held for the whole job | `pool` or `resource_gate` |
| `ReturncodeMapToCompleted` | extra success codes (`0,3-5`) | `success_exit_codes` |
| `JobFileSearch` (`Filename`, `SearchPattern`, `WildCard`, `IgnoreCase`, `EntireLine`, `Reverse`, `BeginLine`, `EndLine`, `NewJobStatus`) | output search that changes the status (also found on a chain: then it applies to the calls' output) | `fail_on_output_pattern` when on `stdout.log` / `stderr.log` / `*` with status Error; see [edge-cases.md](edge-cases.md#status-handlers-and-output-searches) |
| `JobDefinitionWaitEvent` (`EventDefinition@path`, `ClearsEvent`, `AutoSubmit`, `TimeWindow`) | waits for an event before starting | [mapping.md](mapping.md#events) |
| `JobDefinitionRaiseEvent` (`EventDefinition@path`, `StatusToRaiseOn`, `RaiseComment`, `ErrorCode`) | raises an event on a status | [mapping.md](mapping.md#events) |
| `TimeWindow@path`, `TimeWindowTimeZone`, `JobTimeZone` | the job waits until the window opens | [runtime-rules.md](runtime-rules.md#time-windows), not `run_window` |
| `Resource`, `Priority`, `MaxPriority`, `Keep*`, `HoldOnSubmit`, `CriticalProcess`, `Overdue*` | scheduler housekeeping | dropped with a header line (say which were set) |

A `Password` parameter's default, and any credential-looking assignment in `Script/Source` (`PASSWORD=...`, `-p...`, `user/pass@db`), is redacted in the spec: write `<redacted: env var RMJ_PARAM_<NAME>>`.

## A chain

`JobDefinition/<P>.<Name>.xml` with a `<JobChain>` child. Structure:

```
JobDefinition
  Name, Partition, JobDefinitionParameter*          chain parameters
  JobChain
    RestartCount, RequestRestartByDefault, RestartDelayAmount, RestartDelayUnits
    JobChainStep*                                   in SequenceNumber order
      Name, SequenceNumber, RestartCount, RestartDelayAmount, RestartDelayUnits
      JobChainStepPrecondition                      TimeWindow@path, TimeWindowStatus, TimeZone@path, Expression
      JobChainStepStatusHandler*                    Status, Action, Message, ReturnCode, SequenceNumber
      JobChainCall*                                 run in parallel within the step
        SequenceNumber, Description, IgnoreStatus, StepWaitingOnJob
        JobDefinition@path                          the definition it runs (or an inline System_Internal_Chain... one)
        JobChainCallInExpressionParameter*          LocalJobDefinitionParameter@path, Expression
        JobChainCallInReferenceParameter*           LocalJobDefinitionParameter, SourceJobDefinitionParameter (an earlier call's output)
        JobChainCallSchedulingParameter*            Name (StartTime, Queue, ...), Expression (`+00:15`)
        JobChainCallWaitEvent*                      EventDefinition@path
        JobChainCallPrecondition                    TimeWindow@path, TimeWindowStatus, TimeZone@path, Expression
```

Rules for the spec:

- **Order.** Steps run in `SequenceNumber` order. Calls in one step run in parallel. Every call waits for all calls of the previous step that has calls.
- **Call names.** A call is named by its `Description`, else by the definition's name; make it unique within the chain (`<desc>`, `<desc>_2`). The asset is `<unit_id>__<call>` in lower snake case.
- **The called definition.** Look up `JobDefinition@path` in the export. `GLOBAL.System_*` and `GLOBAL.SAP_*` are built-ins ([mapping.md](mapping.md#built-in-definitions)) and are not in exports. Any other path missing from the export is a finding (ask for it).
- **Inline definitions.** A call to `System_Internal_Chain<digits>` carries its own definition inline: read its `Script/Source` there.
- **Parameters.** Each `JobChainCallInExpressionParameter` sets one parameter of the called definition: a literal (`today`), a chain parameter (`=JobChainParameters.getInValueString('P_REGION')`), or another expression. Parameters the call does not set keep the definition's `DefaultExpression`.
- **Status handlers.** `Action` values seen in exports: `RestartStep`, `RestartStepDelayed` (restart after `RestartDelayAmount` `RestartDelayUnits`), `MarkCompleted`, `RaiseError` (with `Message` and `ReturnCode`), `GotoStep`; Redwood also documents Restart Chain, Request Restart, Continue and Otherwise. `Status` is the job status the handler reacts to (usually `Error`). The step's `RestartCount` caps restarts.
- **Preconditions.** `TimeWindowStatus` `IsOpen` (run only inside the window), `IsClosed` (run only outside), `None` (no window, only an expression). Built-in window names: `System_Week_<Day>`, `System_Week_WorkDays`, `System_Month_End`, `System_Month_LastWorkDay`. A `TimeZone@path` like `CET` names the zone the window is judged in.

## Events, tables and other objects

| Folder | Elements | Use |
|---|---|---|
| `EventDefinition/` | `Name`, `Partition`, `Comment`, `RequiresCommentOnRaise` | the events chains wait on; who raises each is in the raising definition, or outside the export |
| `Table/` | `TableValue` rows: `Key`, `ColumnName`, `ColumnValue` | table loops and lookups: [mapping.md](mapping.md#tables-reports-and-other-objects) |
| `TableDefinition/` | columns of a table | column names |
| `Report/` | `JobDefinition`, `Query` | report definitions: rebuild on Dagster run history or retire |
| `Queue/` *(unverified)* | `Name`, `ExecutionSize`, `Held`, time window | pool limits |
| `Library/`, `Trigger/` | shared RedwoodScript code, triggers on RunMyJobs events | read when a script imports the library; triggers need a decision |
| `Application/`, `Partition/` | folders | `group_name`, tags |

File events are `FileEventDefinition` (`EventDefinition`, `ProcessServer`, `Directory`, `Pattern`, `MoveDirectory`, `OverwriteFile`, `PollInterval` seconds, `MinimalSize` bytes, `MinimalAge` seconds, `CheckLock`; field names *from the data model*). An export of the event alone holds only its name: ask for the file part. When it is there, read every element and record it.

## Submit frames and time windows

*(Unverified shapes; schedules are often absent from exports: ask for them.)*

- `SubmitFrame/<P>.<Name>.xml`: `SubmitFrameElement*` each with `Unit` (seconds to months), `EveryNumberOf`, `StartTime`, `StartTimeZone`, `DuringTimeWindow`, `MustFitTimeWindow`, `PreserveTimes`; the frame can have an end date. Several elements are a union of cycles.
- A job group (or the submit itself) binds a frame to a definition. If the binding is not in the export, ask which frame starts which unit.
- `TimeWindow/<P>.<Name>.xml`: `TimeWindowElement*` with `TimeOfDayFrom`/`To`, `WeekdayFrom`/`To`, `DayFrom`/`To`, `MonthFrom`/`To`, `DateFrom`/`To`, `DayShift`, `PeriodFunction`, `TimeZone`; windows can include or exclude other windows; an element includes its opening time but not its closing time.

Translate them with [scheduling.md](scheduling.md). When the user gives a schedule in words or a screenshot instead, write it in the spec as given, marked *from the user*.

## Inventory commands

```bash
find <export> -name '*.xml' | sed 's|.*/\([^/]*\)/[^/]*$|\1|' | sort | uniq -c    # objects per type
grep -l '<JobChain>' <export>/JobDefinition/*.xml                                 # chains
grep -h -o 'JobDefinitionType type="JobDefinitionType" path="[^"]*"' -r <export> | sort | uniq -c   # types
grep -h -o 'JobDefinition type="JobDefinition" path="[^"]*"' -r <export> | sort | uniq -c           # called definitions
grep -rl -E 'jcsSession|jcsJobContext' <export>                                   # RedwoodScript that uses the API
grep -h -o '<Action>[^<]*' -r <export> | sort | uniq -c                           # status handler actions
grep -h -o 'TimeWindow type="TimeWindow" path="[^"]*"' -r <export> | sort | uniq -c
```

`SimpleConstraint*` on a parameter lists or checks the values a submitter may enter (`List` data `,high,low`; `Expression` data `=value <= 500000`): check them in run config when a person still starts the job by hand.

Compare the list of called definitions with the files present: every path that is neither a file nor a `System_*` / `SAP_*` built-in is a finding.

## Reading a live server

If the user has a RunMyJobs API or MCP server and wants it used, use **read calls only**: get version, list and get job definitions (with their parameters), list and get queues and queue providers, list and get process servers, list and get event definitions, list and get jobs (history), get a definition's alert source. Never call anything that submits, cancels, kills, holds, releases, restarts, creates, updates, deletes, raises or clears. Credentials for the API come from the user's own environment; never write them into the project. A live server has no tool to list chains, schedules or time windows: those still come from an export.

- Save every raw response you use (`extraction/raw/<type>/<key>.json`) and write the server version and every hypothesis you tested in `extraction/NOTES.md`: they are the audit trail.
- Ask the user to restrict the connector to the read tools in its own settings too; an instruction is not a control.
- Get jobs one at a time only with the user's say-so: do not loop `get_job` over hundreds of jobs.
- If a definition that is a chain comes back without its steps, ask for an export of it (or the team's own chain-composition report); never infer step order from job run history.
- `executionSize` on a queue provider as the pool limit is a hypothesis: record it as one.

## A job listing instead of an export

A listing (an HTML report of names, descriptions, applications and dates) sizes the work but cannot be converted. Count chains and definitions by name prefix, fold `System_Internal_Chain<n>` wrappers into their callers, mark notification templates and retired copies ([edge-cases.md](edge-cases.md#definitions-recognised-by-name)), then ask for the steps of each chain (an export, or the team's own chain-composition and parameter reports), the submit frames, and 30 to 90 days of run history (volume, failures, duration) to confirm what still runs.
