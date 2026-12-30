# How RunMyJobs behaves at run time

The rules a conversion must reproduce, from Redwood's documentation (`documentation.runmyjobs.cloud`; the page is named after each group). Read this before writing the *expected behaviour* table. Where Redwood's documentation is silent, the line says so: ask the user, and record the answer.

## Contents

- [Chains and steps](#chains-and-steps)
- [Status handlers](#status-handlers)
- [Restarts on a definition](#restarts-on-a-definition)
- [Start time of a call](#start-time-of-a-call)
- [Submit frames](#submit-frames)
- [Time windows](#time-windows)
- [Events](#events)
- [Queues and locks](#queues-and-locks)

## Chains and steps

*Pages: About Steps, Status Handlers, Preconditions, Working with Chain Processes.*

| RunMyJobs | In Dagster |
|---|---|
| Steps run in `SequenceNumber` order; the calls of a step run together, whatever their own `SequenceNumber`; a step ends when every call it waits for is final | `deps` on every call of the previous step |
| A call fails and nothing handles it: the step and the chain become Error and **every remaining step is Skipped** | the default: assets after a failure do not run |
| `JobChain/RequestRestartByDefault` true ("Easy Restart", the default for chains made in the standard editor): the chain does not end; the step goes to Console, the chain to Waiting, and an operator decides. Chain-level status handlers only work with it off | the run fails and a person re-executes it from failure. Record `status handlers: preserved (operator restart becomes re-execute from failure)` and add an alert, since somebody must be told |
| `IgnoreStatus` true on a call: the step still waits for the call, but its status does not count | `continue_on_failure: true`, `failure_check: warn` |
| `StepWaitingOnJob` false on a call: the step neither waits for the call nor counts its status | the call gets its own upstream `deps`, **nothing in the next steps depends on it**, and `continue_on_failure: true` + `failure_check: warn`, or its failure would fail the run. `ChainWaitingOnJob` true means the chain still waits for it before it ends |
| A precondition that is false (or null) marks the step or call Skipped and the chain goes on. The time window part and the expression part must both be true | `run_window` with `on_window_closed: continue` |
| A chain-level precondition that is false marks the whole chain Skipped | `on_window_closed: skip_downstream` on the first assets, or a schedule that only fires inside it |

## Status handlers

*Pages: Status Handlers; API `StatusHandler`, `HandlerAction`.*

After a step ends, handlers are looked at in this order: Completed, Canceled, Error, Killed, Unknown, then Otherwise, and **at most one** runs. Completed only matches when every call that counts is Completed, Skipped or Ignored; each of the others matches when at least one call has that status. A step's handler for a status replaces the chain's handler for the same status.

| Action | Effect | In Dagster |
|---|---|---|
| `Continue` | ignores the failure and runs the next step | `continue_on_failure: true` + `failure_check: warn` on every call of the step |
| `MarkCompleted` | on a step's Error handler, the step stays Error and **the chain's status becomes Completed**; on a chain-level handler, it finishes the chain | the same fields. Redwood does not say whether the steps after a step-level `MarkCompleted` still run: ask, default to running them, and record it |
| `RaiseError` | the chain ends in Error with the message and return code | the default |
| `RestartStep`, `RestartStepDelayed` | runs **all** the step's calls again, at once or after `RestartDelayAmount` `RestartDelayUnits` | retries on every call of the step; a call that succeeded is not run again in Dagster: record it when its work is not repeatable |
| `RestartChain` | runs the chain again from the start | `event_automation` `run_status` + `retry_run` with the full run, or record it |
| `GotoStep` | jumps to a step; a jump backwards is a loop | forwards: an asset on `preset: any_upstream_failed`; backwards: a Python asset that loops, or `task_graph_job`; never drop it silently |
| `RequestRestart` | an operator message; the chain waits | as Easy Restart above |

**How many retries.** The step's `RestartCount` ("Maximum Starts") **includes the first run**: 3 means 3 runs, so `retry_policy_max_retries: 2`; 1 means no retry. The counter goes down only on automatic restarts. A restart handler with an empty `RestartCount`: ask for the limit shown in the editor and never invent one.

## Restarts on a definition

*Page: Process Status Tab; API `FinalStatusAction`.*

A definition's own restart setting is per final status (`FinalStatusHandler`: status, action, delay), separate from its `RestartCount`:

| Action | Effect |
|---|---|
| `ContinueSubmitFrame` (default) | no restart; the next scheduled run happens as usual |
| `StopSubmitFrame` | no restart, **and the schedule stops** until somebody submits it again |
| `Restart`, `RestartNoResubmit` | runs again after the delay (default 15 seconds) while restarts remain |
| `RestartFromError` | a chain starts again at the step that failed |
| `RequestRestart` | an operator message |

- On a definition `RestartCount` does **not** include the first run: 3 means 4 runs, so `retry_policy_max_retries: 3`. The editor's default is 100.
- `RestartCount` alone restarts nothing: it is only the limit. With no restart action in the export, write no retry and say `retries / Maximum Starts: not preserved: RestartCount <n> with no restart action in the export`.
- When a chain calls such a definition, the step waits until its restarts are used up.
- `StopSubmitFrame`: `if_running` does not cover it. Use `event_automation` on the failed run to alert, and list "stop the schedule after a failure" in the cutover plan.

## Start time of a call

*Page: Working with Chain Processes.*

`JobChainCallSchedulingParameter` (`Name` `StartTime`, `Expression`) delays a call:

| Expression | Counted from | In Dagster |
|---|---|---|
| `+00:15` (`+HH:mm[:ss]`) | the start of the innermost **chain** run | `wait_until_asset` `condition: delay`, `delay_seconds: 900`, upstream of the call. For a call in the first step the chain start and the step start are the same; in a later step the time the earlier steps took already counts. With `add_logical_date_tag: true` on the chain's `cron_schedule`, the delay is counted from the schedule tick, which is the chain's start. A run without that tag (started by hand) counts from the step instead: say so |
| `08:30` (`HH:mm[:ss]`) | that time of day, against the step's start | `wait_until_asset` `condition: time_of_day`, `time_of_day: "08:30"`, `timezone` |
| a time expression, a full timestamp, or `=...` | | port it in Python, or stub |

Other names (`TimeWindow`, `Queue`, `Priority`) set that property for the call only.

## Submit frames

*Pages: About Submit Frames, Working with Submit Frames.*

- **Runs never overlap in one recurrence.** The next start is the base time plus a whole number of intervals that lands after now. A run that lasts past the next start time makes that start **skipped**, not queued. So every schedule that replaces a frame has `if_running: skip`.
- **Intervals count from the base time**, not from the clock: "every 15 minutes" submitted at 09:07 runs at :07, :22, :37, :52, and "every 2 days" counts days from the first run. The base is the element's `StartTime` when it has one, else the moment it was submitted. Ask for a run's actual start times when there is no `StartTime`.
- `EveryNumberOf` and `Unit` are the interval; `DuringTimeWindow` limits an element to a window; `MustFitTimeWindow` true drops a start outside the window, false moves the first start to the moment the window opens. `StartTimeZone` is the zone.
- An end date stops new submissions. The documentation does not say whether the end date's own runs still start: ask.

## Time windows

*Pages: About Time Windows, Process Control Tab.*

A window used as a **precondition** and a window set **on the definition, the queue or the call** do different things:

| Where | Window closed when the job is due |
|---|---|
| Precondition of a step or call | the step or call is Skipped, the chain goes on |
| `TimeWindow` on a definition, queue, queue provider or call | the job **waits**, and starts when all the windows that apply are open together. `Never` when they do not meet within two years |

- For a unit's own window, do not use `run_window` (it skips the work). Move the cron to the moment the job really starts: a 02:00 frame on a definition whose window is 06:00-20:00 runs at 06:00.
- For a call inside a chain whose definition has a window, put a `wait_until_asset` `condition: time_of_day` (the opening time, in the window's zone) in front of it. It waits within one day only: a window that also closes on days needs a decision.
- `Overdue` true on the definition: a job that did not start in its first window becomes Overdue and needs an operator (`OverdueStatus` can also hold it).
- A window is open when any of its elements is open; an element includes its opening time and excludes its closing time. Elements can shift a day that falls on a closed day, and can use a period function (for example an SAP factory calendar): list the dates the user gives in `run_window_only_on` / `only_on_dates`.
- The weekday windows (`System_Week_WorkDays`) know nothing of public holidays.
- Whether a window that closes stops a running job is not documented. Windows are described as controlling the start.

## Events

*Pages: Wait Events Tab, About Events, Raising Events with Files.*

- A job that waits for several events needs **all** of them.
- `AutoSubmit` decides whether the events *start* the job:

| `AutoSubmit` | Meaning | In Dagster |
|---|---|---|
| `Never` | the job must be submitted by something else (a frame, a chain, a person); once submitted it waits for the events. An event raised **before** the submission counts | with a frame: rule `cron_and_all_deps_updated`. Not `cron` (it misses an event raised before the tick), and not `all_of_updated_since_last_run` with a run window (it fires early, the window skips the work, and the event is used up). Called from a chain: the call depends on the chain's previous step and the event assets, with `all_of_updated_since_last_run` |
| `Always` | each time the events are raised, a job is submitted | `all_of_updated_since_last_run` |
| `OnlyOne` ("Only one") | the same, unless one is already there | the same rule (it does not fire while the asset is in progress) |

- `ClearsEvent` true: the job clears the event when it starts, so the next job needs a new raise. Raising an event several times queues the raises: each clear brings up the next one. Dagster sees one update however many times the asset was reported between two evaluations: use a sensor with one run per item when each raise must run.
- `JobDefinitionRaiseEvent`: `EventDefinition@path`, `StatusToRaiseOn`, `RaiseComment`, `ErrorCode`.
- A file event moves the file first when `MoveDirectory` is set, and the job reads the path with `=waitEvents.<Event>.finalPath`. See [mapping.md](mapping.md#events).

## Queues and locks

*Pages: About Queues, Working with Queues.*

- `ExecutionSize` on a queue is the number of jobs that run at once; the process server has its own limit, and the lowest one wins. An empty value is no limit: no pool limit to set. Whether a running chain also takes a slot of its own queue, beside its calls, is not documented: ask when the limit is small, and default to counting only the calls.
- `JobDefinitionJobLock` (`JobLock@path`, `Behavior`, `RequiredCount`) holds a lock for the whole job: a `pool`, or `resource_gate` when the count is above 1.
