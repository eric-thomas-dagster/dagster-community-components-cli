# RunMyJobs to Dagster mapping

What each RunMyJobs construct becomes, with the component from Eric's component library and the fields to set. Class: **MECH** = a component with the same effect; **JUDG** = confirm or adjust; **REDESIGN** = needs a design decision; **NONE** = no translation, stub or retire.

Check every field against the component's schema (`dagster-component schema <id> --format json` or `dg list components --json`) before writing it.

## Contents

- [Component class names](#component-class-names)
- [Process definition types](#process-definition-types)
- [Built-in definitions](#built-in-definitions)
- [Chains, steps and calls](#chains-steps-and-calls)
- [Status handlers, restarts and return codes](#status-handlers-restarts-and-return-codes)
- [Preconditions and time windows](#preconditions-and-time-windows)
- [Parameters](#parameters)
- [Events](#events)
- [Queues, locks and resources](#queues-locks-and-resources)
- [Tables, reports and other objects](#tables-reports-and-other-objects)

## Component class names

`defs.yaml` uses `type: dagster_community_components.<Class>`. The id (used in this skill and by `dagster-component info`) and its class:

| id | Class | Used for |
|---|---|---|
| `shell_command_asset` | `ShellCommandAssetComponent` | OS, script and SQLPLUS calls; stubs |
| `task_chain_asset` | `TaskChainAssetComponent` | a linear chain as one asset |
| `sql_asset` | `SqlAssetComponent` | SQL and JDBC calls |
| `wait_until_asset` | `WaitUntilAssetComponent` | `System_Sleep`, file waits inside a run |
| `email_send_asset` | `EmailSendAssetComponent` | `System_Mail_Send` |
| `smtp_resource` | `SMTPResourceComponent` | the mail server, once |
| `sap_job_trigger_asset` | `SapJobTriggerAssetComponent` | `SAP_AbapRun`, `SAP_BW_ProcessChain` |
| `sap_rfc_resource` | `SapRFCResourceComponent` | one per SAP system |
| `ssh_asset` | `SSHAssetComponent` | a script that must run on a remote host |
| `cron_schedule` | `CronScheduleComponent` | submit frames |
| `asset_job` | `AssetJobComponent` | a job over a chain's assets, for a sensor to start |
| `filesystem_monitor` | `FilesystemMonitorSensorComponent` | file events |
| `external_asset_catalog` | `ExternalAssetCatalogComponent` | events raised outside the export |
| `automation_condition_applicator` | `AutomationConditionApplicatorComponent` | event-driven and waiting units |
| `event_automation` | `EventAutomationComponent` | notify-on-error and other reactions |
| `runmyjobs_integration` | `RunMyJobsIntegrationComponent` | tier 1 and 2: observe or bridge to RunMyJobs |
| `object_store_copy_asset` | `ObjectStoreCopyAssetComponent` | file transfers (S3, ADLS, GCS, SFTP, local), mkdir, file-to-table loads |
| `dbt_cloud_trigger_job` | `DbtCloudTriggerJobComponent` | a dbt Cloud trigger definition (with one `dbt_cloud_resource`, `DbtCloudResourceComponent`) |
| `sql_url_resource` | `SQLUrlResourceComponent` | one shared database connection (`resource_key` on `sql_asset`) |
| `ssh_resource` | `SSHResourceComponent` | one shared remote host (`resource_key` on `ssh_asset`) |
| `resource_gate_resource` | `ResourceGateResourceComponent` | counters and shared / exclusive locks for `resource_gate` |
| `task_graph_job` | `TaskGraphJobComponent` | a housekeeping chain kept as a job of ops |

## Process definition types

The type is the last segment of `JobDefinitionType@path` (`GLOBAL.RedwoodScript` is `RedwoodScript`).

| RunMyJobs type | Dagster | Class | Notes |
|---|---|---|---|
| `Shell`, `SH`, `BASH` (OS) | `shell_command_asset`: `command` (one line) or `script` (several lines), `interpreter: bash` | MECH | Parameters as `env_vars` (see [Parameters](#parameters)). Runs on the code location as its user. |
| `KSH`, `CSH`, `TCSH`, `PERL` | `shell_command_asset` with `interpreter` (`ksh`, `csh`, `tcsh`, `perl`) and `script` | JUDG | The interpreter must be installed on the code location. How RunMyJobs hands parameters to these types is not verified: give them as env vars and read them in the script. |
| `PS1`, `POWERSHELL` | `shell_command_asset` with `interpreter: pwsh` and `script` | JUDG | `pwsh` on the code location. |
| `CMD`, `BAT` | `shell_command_asset` with `interpreter: cmd` and `script` | JUDG | Needs a Windows code location. |
| `Python` | `shell_command_asset` with `interpreter: python` and `script` | MECH | `python` alone is the interpreter running Dagster; name another path if the script needs its own environment. |
| `SQL`, `JDBC` | `sql_asset`: `asset_key`, `connection_string_env_var: RMJ_CONN_<NAME>`, `sql` (or `sql_statements`, `split_statements: true` for a multi-statement script) | JUDG | The env var holds a SQLAlchemy URL; a JDBC URL must be rewritten as one. A result set the job wrote to a job file is not written. |
| `SQLPLUS` | `shell_command_asset` with `script` piping the SQL to `sqlplus -s -L /nolog`, first line `CONNECT` built from env var `RMJ_SQLPLUS_<NAME>`, then `WHENEVER SQLERROR EXIT FAILURE` and `WHENEVER OSERROR EXIT FAILURE` | JUDG | A SQL error then fails the asset. Needs `sqlplus` on the code location. Guard the env var first (an empty connect string makes sqlplus exit 0) and send it on stdin, never the command line; `&NAME` needs `DEFINE` lines: [edge-cases.md](edge-cases.md#sqlplus-and-jdbc). |
| `RedwoodScript` | ported as Python following [redwoodscript.md](redwoodscript.md), or a loud stub keeping the source in the header | REDESIGN | Most scripts drive other jobs; the port turns that into lineage, partitions or pools. A repository-admin script is retired. |
| `JobChain` | a chain: see [below](#chains-steps-and-calls) | MECH | |
| `SAPR3` | a copy of `SAP_AbapRun`, `SAP_BW_ProcessChain` or another SAP built-in with its own defaults: read the parameters (`JOBNAME`, `ABAP_PROGRAM_NAME`; or `NAME` described as a process chain) and use that built-in's row [below](#built-in-definitions) | JUDG | |
| `Report` | see [Tables, reports](#tables-reports-and-other-objects) | REDESIGN | |
| `UserMessage` | an approval gate: see [Tables, reports](#tables-reports-and-other-objects) | REDESIGN | |
| any other type (connectors, FTP, web services, Oracle and SAP extension types) | loud stub, or tier 2 bridge (`runmyjobs_integration`) | NONE | Name the type in the stub. Look for a component first (`dagster-component search "<vendor> <action>"`): `object_store_copy_asset` for file transfers (never the deprecated `*_to_database_asset` or `cloud_storage_copy_asset`), `http_external_asset` for HTTP calls. Definitions recognised by name (dbt Cloud, HVR, S3): [edge-cases.md](edge-cases.md#definitions-recognised-by-name). |

Every call keeps: `asset_name` / `asset_key` = `<unit_id>__<call_name>`, `group_name: <unit_id>`, `kinds: [runmyjobs]`, `description: "[RunMyJobs: <CHAIN>/<call>, definition <NAME>, <type>]"`, `dry_run: '{{ env.RMJ_DRY_RUN == ''1'' }}'` where the component has it.

`Script/RunAsUser`: `run_as_user: <user>` on `shell_command_asset` (runs through `sudo -n -u`, POSIX; sudoers must allow it), or declare `run as user: not preserved`. A definition bound to a remote process server's host may use `ssh_asset` (`host_env_var`, `username_env_var`, `private_key_env_var` or `password_env_var`, `commands`).

**Agent tools in a script.** `jtool`, `jftp`, `jscp`, `jsecret` and the other `j*` commands are part of Redwood's platform agent and do not exist on a Dagster host. A script that calls one is not `replaced by` its text: `jtool scp -sftp` and `jftp` become `object_store_copy_asset` (`dest_url: sftp://user@host:22/path`; needs `paramiko` in the project; a file, host, user or path given at submit: run config `source_url` / `dest_url`), `jtool` mail becomes `email_send_asset`, anything else is ported or stubbed. `grep -rnE '\bj(tool|ftp|scp|secret|mail|getfile|putfile)\b'` finds them.

**Actions.** `JobDefinitionAction` (`Type` `PreRunning`, `PostRunning`, `OnChange`; RedwoodScript in `Source`) runs around the job: port it with the job ([redwoodscript.md](redwoodscript.md)) or name it in the header as dropped with the reason. `Enabled` false: drop it.

## Built-in definitions

| Built-in | Dagster | Class |
|---|---|---|
| `System_DoNothing` | no asset; each downstream call depends on the DoNothing call's upstreams | MECH |
| `System_Sleep` (`MilliSeconds`) | `wait_until_asset` with `condition: delay`, `delay_seconds: <ms / 1000>`; 0 ms is no asset; no value in the export: ask for the definition's default, and never invent one | MECH |
| `System_Mail_Send` (`To`, `Subject`, `Text` or `Body`, attachments `JobFile`, `RelativeJob`) | `email_send_asset`: `asset_key`, `resource_key: smtp`, `to`, `subject`, `body`; one `smtp_resource` (`host`, `port`, `username`, `password_env_var: SMTP_PASSWORD`, `use_tls`, `resource_key: smtp`) in `defs/shared/` | JUDG: attachments (job files) only via `attachment_paths`; a recipient, subject or body the caller supplies: `to_env_var` / `subject_env_var` and run config ([edge-cases.md](edge-cases.md#mail)) |
| `SAP_AbapRun` (`JOBNAME`, `ABAP_PROGRAM_NAME`, `ABAP_VARIANT_NAME`, `JOBCLASS`) | `sap_job_trigger_asset`: `asset_key`, `sap_rfc_resource_key`, `job_name`, `program_name`, `variant_name`, `job_class`, `timeout_seconds` (default 3600: set it above the longest run, or a long job is reported failed while SAP goes on); one `sap_rfc_resource` per SAP system **and client** (`ashost`, `sysnr`, `client`, `user`, `passwd_env_var`, `resource_key`) | JUDG |
| `SAP_BW_ProcessChain` (`NAME`) | `sap_job_trigger_asset` with `target_type: process_chain`, `process_chain_id: <NAME>` (it waits for the chain). `CHAIN_RESTARTABLE`, `SYNCHRONOUS` and the log options have no field: name them in the header | JUDG |
| Any other `SAP_AbapRun` parameter (not job name, program, variant, job class) | no field: name it in the header, never drop it silently | JUDG |
| A copy of a template SAP job, then start the copy | `sap_job_trigger_asset` `copy_job: true`, `copy_target_job_name`, `job_count` (*inferred*: no export sample) | JUDG |
| SAP call with no job name or chain in the export | loud stub (`RMJ-CAVEAT: SAP call without job name`) | NONE |
| any other `System_*` or `SAP_*` | loud stub naming the built-in; check the user's documentation | NONE |

## Chains, steps and calls

| RunMyJobs | Dagster | Class | Notes |
|---|---|---|---|
| Chain (a `JobDefinition` with `<JobChain>`) | one asset per call that does work, `group_name` = the unit; one `cron_schedule` over all of them when a submit frame starts it | MECH | |
| Steps in `SequenceNumber` order; calls in one step in parallel | `deps`: every call depends on every call of the previous step that has calls | MECH | A step whose calls were all folded passes its upstreams through. |
| Linear chain, one call per step, same queue and window, shell / SQL / mail / SAP background job | optional: one `task_chain_asset` with `steps` (`id`, `type`: `command`, `sql`, `email`, `sap_job`; per step `timeout_seconds`, `retries`, `retry_delay_seconds`, `continue_on_failure`) | MECH | Loses per-call restart and per-call status in the UI; say so. |
| Nested chain call (a call whose definition is itself a chain) | inline the child's calls into the parent (prefix `<parent>__<child>__<call>`), or make the child its own unit and depend on its terminal assets | JUDG | Record which in the decision record. A chain that calls itself (directly or through another) cannot be inlined: loud stub. |
| Inline definition (`System_Internal_Chain...` wrapper) | the call's own asset with the inline script | MECH | |
| Chain-level parameters passed into calls (`JobChainCallInExpressionParameter` with `=JobChainParameters.getInValueString('P')`) | the value of chain parameter P as an `env_vars` entry on each call | JUDG | |
| Reference parameter (`JobChainCallInReferenceParameter`, an output of an earlier call) | the producer returns its value (Python asset) and the consumer reads it as an input; for shell components, `return_last_stdout_line: true` on the producer and `env_from_upstream: {<PARAM>: <producer key>}` on the consumer | MECH | Spell the travel path in the decision record (`parameters: preserved: <how>`). |
| `IgnoreStatus` true on a call | `continue_on_failure: true` + `failure_check: warn` | MECH | The step still waits for the call. |

## Status handlers, restarts and return codes

| RunMyJobs | Dagster | Class |
|---|---|---|
| Step handler on Error: `RestartStep`, `RestartStepDelayed` (step `RestartCount` n, `RestartDelayAmount` `RestartDelayUnits`) | `retry_policy_max_retries: n - 1` (on a step the count **includes** the first run) and `retry_policy_delay_seconds: <delay in seconds>` on **every** call of the step. No `RestartCount`: ask for the limit | MECH |
| Step handler on Error: `Continue` or `MarkCompleted`; `IgnoreStatus` | `continue_on_failure: true` and `failure_check: warn` on the call's component (`shell_command_asset`, `sql_asset`, `email_send_asset`, task chain step). `MarkCompleted`: ask whether the later steps still run ([runtime-rules.md](runtime-rules.md#status-handlers)) | MECH |
| Step handler on Error: `RaiseError` | the default (a failure fails the asset and stops what depends on it) | MECH |
| `GotoStep`, `RestartChain`, `RequestRestart`, handlers on `Otherwise` | no direct form. "On error run cleanup step X": X depends on the failing calls with an `automation_condition_applicator` rule `preset: any_upstream_failed`. A restart: an `event_automation` with `when: [{type: step_error, ...}]` and a `materialize` action, or `run_status` + `retry_run`. Otherwise a loud decision-record line | REDESIGN |
| Step handler `RaiseError` with `Message` / `ReturnCode` | the default failure; the message reaches only the log (declare it) | MECH |
| `RestartCount` on the chain itself | no field restarts a whole run: declare it, or `event_automation` `run_status` + `retry_run` | JUDG |
| A definition's `FinalStatusHandler` with `Restart` / `RestartNoResubmit`, limit `RestartCount` n | `retry_policy_max_retries: n` (on a definition the count **excludes** the first run), `retry_policy_delay_seconds`: the handler's delay, 15 when it has none | MECH |
| `RestartCount` on a definition with no restart action in the export | no retry: the count is only a limit. Say so in the decision record, and ask for the restart behaviour shown in the editor | JUDG |
| `RequestRestartByDefault` true on the chain (Easy Restart) | the run fails; re-execute from failure replaces the operator's restart; add a failure alert | JUDG |
| `StepWaitingOnJob` false on a call | nothing in later steps depends on the call | MECH |
| `JobChainCallSchedulingParameter` `StartTime` (`+00:15`) | a `wait_until_asset` in front of the call: [runtime-rules.md](runtime-rules.md#start-time-of-a-call) | JUDG |
| `ReturncodeMapToCompleted` (`0,3-5`) | `success_exit_codes: [3, 4, 5]` (0 is always success) | MECH |
| `JobFileSearch` on `stdout.log` / `stderr.log` / `*`, `NewJobStatus` Error | `fail_on_output_pattern: <regex>`: a wildcard becomes a regex, `IgnoreCase` as `(?i)`, `EntireLine` anchored `^...$` | JUDG |
| `JobFileSearch` on another file, a line range, `Reverse`, another status | decision-record line; or a Python asset that reads the file | REDESIGN |
| Timeout (definition or queue) | `timeout_seconds` | MECH |
| Notify on error (mail handler, alert source) | `event_automation`: `when: [{type: step_error, asset_keys: [<key>, <key>], only_final_failures: true}]`, `then: [{type: email, smtp_host_env_var: SMTP_HOST, smtp_port_env_var: SMTP_PORT, smtp_user_env_var: SMTP_USER, smtp_password_env_var: SMTP_PASSWORD, from_addr: ..., to: [...], subject_template: "{asset_key} failed", body_template: "Run {run_id}: {url}"}]`, `default_status: STOPPED` (the sensor is named `<name>__step_error_0`) | JUDG |

## Preconditions and time windows

| RunMyJobs | Dagster | Class |
|---|---|---|
| Precondition on `System_Week_<Day>` / `System_Week_WorkDays`, IsOpen | `run_window: "00:00-24:00 <tz> mon,tue,wed,thu,fri"` and `on_window_closed: continue` on the call | MECH |
| the same, IsClosed | `run_window` with the complement days | MECH |
| `System_Month_End` / `System_Month_LastWorkDay`, IsOpen | `run_window: "00:00-24:00 <tz>"`, `run_window_only_on: [month_end]` / `[last_business_day]`, `on_window_closed: continue` | MECH |
| the same, IsClosed | the same rule in `run_window_exclude_dates` | MECH |
| Custom time window (object in the export, or hours given by the user) | `run_window: "HH:MM-HH:MM <tz> <days>"` plus `run_window_only_on`, `run_window_exclude_dates`, `run_window_holidays`, `run_window_holiday_calendar`: [scheduling.md](scheduling.md#time-windows) | JUDG |
| Custom time window not in the export | decision-record line `time windows / preconditions: not preserved: <window> not in the export`; never guess hours | NONE |
| REL expression precondition (often a constant `false`: the call is disabled) | a constant `false`: drop the call with a header line `dropped: disabled by precondition false`; a test of an earlier call's value on a shell call: read it with `env_from_upstream`, put `[ "$ROWS" = "42" ] \|\| exit 99` in front of the script and set `skip_on_exit_code: 99` (check that the script never exits 99 itself); another expression: port it to Python or stub | JUDG |
| `TimeWindow` on a chain, definition or queue (not a precondition) | the job **waits** for the window: move the cron to the opening time, or put a `wait_until_asset` `condition: time_of_day` in front of the call. Not `run_window`, which skips the work: [runtime-rules.md](runtime-rules.md#time-windows) | JUDG |

Time zones: RunMyJobs `CET`/`MET` become `Europe/Brussels`, `EET` `Europe/Athens`, `WET` `Europe/Lisbon`; others as IANA names. Without a zone, ask; UTC is an assumption you must state.

## Parameters

| RunMyJobs | Dagster |
|---|---|
| Literal input parameter (call value, else the definition's `DefaultExpression`) | `env_vars: {<name>: "<value>", RMJ_PARAM_<NAME>: "<value>"}`: the script reads `$name` as in RunMyJobs; quote every value |
| Run-time date expressions (`=Time.now('yyyyMMdd')`, `=Time.format(Time.now(), 'yyyy-MM-dd')`) | `template_vars: true` and `{ds_nodash}` / `{ds}` / `{ts:%H%M}` in the value (the schedule tick's date, in the schedule's zone); date arithmetic as an offset: `{ds:-1d}`, `{ds_nodash:+1w}` |
| A run date the chain is really keyed by (`P_DATE`, `BUSINESS_DATE`) | partitions (`partition_type`, `partition_start`) and `{partition_key}`: [edge-cases.md](edge-cases.md#run-date-partitions) |
| A parameter the submitter fills in | `env_from_config: {<NAME>: null}` on the call that uses it (required at launch, an empty value fails), `{<NAME>: "<default>"}` when it has a default; the partition key when it is a run date; never an empty string. Several calls that need it: each has its own run config, so name every place in the job's description. A chain whose calls do nothing with it: drop the parameter and say so |
| `=JobChainParameters.getInValueString('P')` | the chain parameter's value, written in |
| `=Loop.getString('<column>')` | a table loop: [Tables](#tables-reports-and-other-objects) |
| `=Table.getColumnString('<table>', '<key>', '<column>')` | the table's cell: a lookup in code or an env var set from it when the table is a settings table |
| `=Time.expression(Time.now(), 'truncate day add 1 day')` | the template form: `{ds}`, `{ds:+1d}`; months and working days in Python |
| Any other expression (`=...`, `${...}`) | port to Python, or a loud stub `RMJ-CAVEAT: expression <text> not evaluated`; never pass it unevaluated |
| `Password` parameter | env var name only: `env_vars` cannot hold it; the script reads `RMJ_PARAM_<NAME>` from the code location's environment |
| Out parameter (`Direction` Out) | a value the asset returns (Python), or `return_last_stdout_line: true`; see [redwoodscript.md](redwoodscript.md#output-parameters) |

**Parameters inside the script's language.** RunMyJobs makes each parameter a variable of the script's own language. An Out parameter is set by assigning the variable (`NAME=value` in `ksh` or `bash`): print it on the last line of a prepended or appended `echo` and use `return_last_stdout_line: true`. The env var reaches every interpreter, but a script that reads the parameter as a language variable needs one line in front of the verbatim body (the only text you add; say so in the decision record: `parameters: preserved: <NAME> set from RMJ_PARAM_<NAME> in a prepended line`):

| Interpreter | The script reads | Prepend |
|---|---|---|
| `bash`, `sh`, `ksh` | `$NAME` | nothing: `env_vars: {NAME: "..."}` |
| `csh`, `tcsh` | `$NAME` | nothing: `env_vars: {NAME: "..."}` |
| `perl` | `$NAME` | `my $NAME = $ENV{RMJ_PARAM_NAME};` |
| `pwsh` | `$NAME` | `$NAME = $env:RMJ_PARAM_NAME` |
| `cmd` | `%NAME%` | nothing: `env_vars: {NAME: "..."}` |
| `python` | `NAME` | `import os; NAME = os.environ["RMJ_PARAM_NAME"]` |

## Events

| RunMyJobs | Dagster | Class |
|---|---|---|
| Event raised by a definition in the export (a raise event on Completed) and waited on by a chain | an asset for the event, materialized only when the raising call really completed: `on_success_asset_keys: [rmj_event/<event_name>]` on that call (list it in the job's `asset_keys` too). Not a dependency on the raising call itself: a call that was skipped, or failed with `continue_on_failure`, is materialized too and would start the waiting job. Then `deps` from the waiting chain's first assets to the event asset, plus an `automation_condition_applicator` rule `preset: all_of_updated_since_last_run` over the waiting chain's assets | JUDG |
| Event raised outside the export (another system, an operator) | an `external_asset_catalog` asset `rmj_event/<event_name>` (with `description` saying who must report it), as a dependency of the waiting assets, plus the same rule; whoever raises the event reports a materialization of that asset | JUDG |
| Waiting unit that also has a submit frame | rule `cron_and_all_deps_updated: <frame cron>` with `cron_timezone`: runs once when the tick has passed and every event was raised since the last run, in either order. Not `cron`, which misses an event raised before the tick | MECH |
| File event (directory, pattern, minimum size and age, poll interval) that starts a chain | `filesystem_monitor`: `sensor_name`, `directory_path`, `file_pattern` (a regex), `min_size_bytes`, `min_age_seconds`, `require_stable_size: true`, `minimum_interval_seconds`, `job_name: <unit_id>`, `default_status: STOPPED`; plus one `asset_job` (`job_name: <unit_id>`, `asset_keys`: the chain's assets) for it to start. A file event that only records an arrival other assets wait on: `emit: materialization` with `asset_key: rmj_event/<event_name>` (declared in `external_asset_catalog`) and the rule above | JUDG |
| Wait for a file inside a running chain | `wait_until_asset`: `condition: file_exists`, `file_pattern`, `minimum_size`, `min_age_seconds`, `poll_seconds`, `timeout_seconds` | MECH |
| Raise on a status other than Completed | external asset + decision-record line; or an `event_automation` reacting to `step_error` | JUDG |
| Wait event with `AutoSubmit` `Never` and nothing in the export that submits the job | the event does **not** start it: ask who submits it. A person: an asset `<unit>__submitted` with its own `asset_job`, as one more dependency of the waiting assets, under `all_of_updated_since_last_run`: the unit runs when it was submitted and the events were raised, in either order | JUDG |
| Definition or chain that nothing starts (no frame, group, event or caller) | started by hand: one `asset_job` per unit, no schedule; its `description` lists the run config to give | MECH |
| Clearing an event (`ClearsEvent`, or a post-running action that calls `ed.clear()` / `clearAllPending()`) | nothing: each materialization is a new event; the rule fires once per update. Raises that queue up run once, not once each: [runtime-rules.md](runtime-rules.md#events) | MECH |
| `=waitEvents.<Event>.finalPath` (the file that raised the event, after any move to `MoveDirectory`) | one run per file: `filesystem_monitor` `run_config_template: {ops: {<step>: {config: {<PARAM>: "{file_path}"}}}}` and `env_from_config: {<PARAM>: null}` on the step (its name is the asset key with `/` as `__`). When the job also waits for something else: `emit: materialization`, and `env_from_upstream: {<PARAM>: {asset: rmj_event/<event_name>, metadata_key: file_path}}`, which reads only the latest file. `MoveDirectory` is `move_after_processing: true` with `archive_directory` | MECH |

## Queues, locks and resources

| RunMyJobs | Dagster | Class |
|---|---|---|
| Queue (`DefaultQueue@path` or call queue) | `pool: <queue_slug>` on every asset of that queue; limit `dagster instance concurrency set <queue_slug> <ExecutionSize>` (empty: no limit) | MECH |
| Queue held or time-windowed | not ported; a person holds the Dagster schedule; or `run_window` | JUDG |
| Job lock, counted lock (RedwoodScript) | [redwoodscript.md](redwoodscript.md#locks) | REDESIGN |
| `Resource` on a definition (process server resource) | runs where the code location runs; a pool when it meant "one at a time"; `resource_gate` (counters, shared or exclusive locks) when calls take different amounts: [edge-cases.md](edge-cases.md#locks-and-resources) | JUDG |
| Process server, priority, keep settings, overview format, `HoldOnSubmit`, `CriticalProcess` | dropped with a header line | NONE |

Free pool slots when a run dies: set run monitoring (`free_slots_after_run_end_seconds`) in the instance's `dagster.yaml`; list it in the report.

## Tables, reports and other objects

| RunMyJobs | Dagster | Class |
|---|---|---|
| Loop over a Table (`loopOverNextJobChainStep` in a RedwoodScript step, `=Loop.getString('col')` in the next) | the looped call's component (`shell_command_asset`, `sql_asset`, `sap_job_trigger_asset`, `email_send_asset`) with `partition_rows` (one `{key: ..., <col>: ...}` per row) and `{partition.<col>}` in `command` / `env_vars`; the driver step is dropped; backfill every partition to run all rows | REDESIGN |
| Table used as a lookup in a script | the rows in code (a dict next to the asset) or in a database table the asset reads | JUDG |
| Report definition (`GLOBAL.Report`) and `Report` object | its data is RunMyJobs' own repository: rebuild on Dagster's run history (`run_history_to_warehouse_job` copies it to a warehouse table), or retire; stub with the query kept in the header | REDESIGN |
| `Application`, `Partition` | `group_name` / asset tags (`rmj_application`, `rmj_partition`); folders, no runtime effect | MECH |
| Submit frame, time window, job group | [scheduling.md](scheduling.md) | MECH / JUDG |
| Alert source, library, trigger, credential, process server objects | named in the migration log; each needs a decision: [edge-cases.md](edge-cases.md#objects-with-no-reader) | NONE |
| Operator message or alert that waits for a reply | an approval gate asset (`human_approval_gate`, `slack_approval_gate`, `teams_approval_gate`, `email_approval_gate`) upstream of the steps that waited | REDESIGN |
