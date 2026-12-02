# Component coverage: what becomes a registry component, what stays Python

Measured with `dagster-community-components` **0.10.200** (`~/airflow-eval-scratch/venvs/reg200`), `--output components` (the default route). Field lists are `model_fields` read from the installed classes ("read"). Nothing was run against a live RunMyJobs tenant, SAP system or SMTP server.

## What is measured, and on what

The corpus is `tests/fixtures`: 7 fixture sets, 16 chains, 9 process definitions, 4 queues, 2 submit-frame schedules, 3 file/raised events, and 106 calls (a call is one process run by a chain step, or one standalone process). It is a handful of real CAR exports plus the REST/JSON fixtures and a linear-chain YAML, not an estate: the figures describe these files.

| Emission (components output) | Calls | Share |
|---|---|---|
| Registry component | 102 | 96.2% |
| Generated Python | 3 | 2.8% |
| Loud stub | 1 | 0.9% |
| **Total** | **106** | |

Of the 102: 84 are their own component assets (75 shell or Python commands, 8 SAP, 1 SQL) and 18 are steps folded into a `TaskChainAssetComponent` (17 commands, 1 SQL). With `--output python` the same 106 calls are 0 components, 97 generated Python and 9 stubs (the 8 SAP calls have no Python form and fail loudly).

Before and after this change: identical, no emission changed (see "Why nothing was upgraded"). New: `migration_manifest.json` units of kind `chain` and standalone `process_definition` carry `coverage` (`calls`, `component`, `python`, `stub`, `component_share`), and `MIGRATION.md` has a "Component coverage per chain" table. A step inside a task-chain asset counts as a component; the share is components over calls, so it measures use of registry components, not how much was translated.

## Per-construct table

| Construct | Count (fixtures) | Emission today (components output) | Registry component (fields read) | Gap |
|---|---|---|---|---|
| Process definition, OS (call) | 75 + 17 folded into task-chain assets | component: `ShellCommandAssetComponent` via the generated `RmjShellCommandAssetComponent` subclass | `shell_command_asset`: `asset_name`, `command`, `env_vars`, `timeout_seconds`, `success_exit_codes`, `skip_on_exit_code`, `dry_run`, `run_window`, `pool`, `deps`, retry fields | `run_as` is not enforced (Dagster runs as the code-location user). The `Rmj*` subclass only adds `RMJ_DRY_RUN`; with `dry_run` now on the component it could be dropped (converter work, not done) |
| Process definition, Python | included above (script file run by the shell component) | component | same | same |
| Process definition, SQL (call) | 1 + 1 folded | component: `SqlAssetComponent` (`RmjSqlAssetComponent`) | `sql_asset`: `connection_env` or `resource_key`, `sql`, `sql_statements`, `parameters`, `pre_sql`, `dry_run`, `pool`, `timeout_seconds`, `run_window`, retry fields | none for the fixtures; a connection resource or `RMJ_CONN_<NAME>` URL must be set |
| Chain, linear, one call per step | 7 chains (18 steps) | component: `TaskChainAssetComponent` | `task_chain_asset`: `steps`, `run_window`, `dry_run`, `pool`, `timeout_seconds`, retry fields | Per-step retries and timeouts must agree (summed into one timeout); a step that calls a chain, waits for an event, takes a chain parameter or has a precondition stays one asset per call |
| Chain, other (parallel calls, nested chains, events) | 9 chains | one asset per call (the calls above), a job per chain | none: the structure is deps between assets | n/a |
| SAP_AbapRun, SAP_BW_ProcessChain | 8 | component: `SapJobTriggerAssetComponent` (`RmjSapJobTriggerAssetComponent`) when the job name or process chain is in the export, else stub | `sap_job_trigger_asset`: `sap_rfc_resource_key`, `target_type`, `job_name`, `program_name`, `process_chain_id`, `success_statuses`, `failure_statuses`, `poll_interval_seconds`, `timeout_seconds`, `dry_run`, `run_window`, `pool`, retry fields | Never run against a live SAP system; two `tests/test_sap_xbp.py` tests fail against the installed registry. Python output has no form for it (stub) |
| System_Mail_Send | 3 | Python (`run_mail`): the recipient is supplied at run time, so it is run config | `email_send_asset`: `to` (required list), `cc`, `bcc`, `subject`, `body`, `html_body`, `from_addr`, `reply_to`, `attachment_paths`, `resource_key`, `provider`, `dry_run`, `pool`, `run_window` | Fixed recipients already become the component (`RmjEmailSendAssetComponent`). The 3 here take the recipient from the caller, and `to` is a required static list; attachments are not sent either way |
| dbt Cloud step (command text recognised) | 0 | Python trigger, or the mirrored job asset with `--dbt-jobs` | `dbt_cloud_trigger_job`: `dbt_cloud_job_id`, `dbt_cloud_resource_key`, `wait_for_completion`, `steps_override`, `schedule` ... | It is an op-job, not an asset, so a chain cannot depend on it |
| HVR refresh (command text recognised) | 0 | component (shell command, kind `hvr`) | `shell_command_asset` | the command is the original text; `hvr_hub_workspace` exists but takes channels from the live hub |
| Process definition, RedwoodScript | 1 | loud stub (`RMJ-CAVEAT`), source kept in comments | none | A language, not a service call: port by hand or with the rewrite route |
| Process definition, connector types other than SAP | 0 | loud stub | none checked | Needs a dedicated integration |
| Nested chain call | inlined | assets named after the call | none | n/a |
| Submit frame | 2 | component: `CronScheduleComponent` per element (time zone, `end_date`) | `cron_schedule`: `schedule_name`, `cron_expression`, `asset_keys`, `job_name`, `execution_timezone`, `default_status`, `end_date`, `cadence` | "Last day of month" and minute-level windows are not expressible (see below) |
| Queue | 4 | pool on each asset | `pool` field on the components above | The limit is instance configuration, listed in the report |
| Maximum Starts, restart handler | per call | retry fields on the component | `retry_policy_max_retries`, `retry_policy_delay_seconds`, `retry_policy_backoff` | Interpretation of Maximum Starts unconfirmed |
| Time window, calendar | per call | `run_window` (`HH:MM-HH:MM tz [days]`) | `run_window` on shell, SQL, SAP, email, task chain | Named calendars and excluded dates (holidays, month end) |
| File event, raised event | 3 | sensor for files; raised events not built | `filesystem_monitor_sensor` (stability, minimum age and size; read earlier, not re-read here: its id is not in the 0.10.200 manifest under that name) and `event_automation` (`name`, `when`, `then`, `default_status`) | Raised events and status handlers need real export samples for the XML shapes |

## Why nothing was upgraded

The converter already emits a component for every call whose process type has one (96% of the fixtures' calls). The 4 that do not:

1. **3 mail calls with a run-time recipient.** `email_send_asset.to` is a required static list; there is no field that takes the recipient from run config or an environment variable, so a component would hard-code a value the export does not hold.
2. **1 RedwoodScript process.** No component runs RedwoodScript.

A dbt Cloud step is also still Python, but `dbt_cloud_trigger_job` is an op-job, not an asset, so it cannot be a step in an asset chain (no dbt steps are in the fixtures). No candidate component fitted exactly, so no emission was changed.

## Asks that came out of this (per component, also in `component-wishlist-open.md`)

- `email_send_asset`: `to` (and `cc`, `bcc`, `subject`) from run config or an environment variable.
- `dbt_cloud_trigger_job`: an asset form (an executable asset that depends on others), so a chain step can be one.
- `shell_command_asset`, `sql_asset`, `task_chain_asset`, `sap_job_trigger_asset` (`run_window`): excluded dates, already open as #1.
