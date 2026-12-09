# Component coverage: what becomes a registry component, what stays Python

Measured with `dagster-community-components` **0.10.210** (verified release; the constant is `VERIFIED_REGISTRY` in `convert.py`, generated projects pin `>= MIN_REGISTRY`, both 0.10.210), `--output components` (the default route). Field lists are `model_fields` read from the installed classes ("read"). "Run" means the generated project was loaded and executed on Dagster 1.13.32 in a venv with that release. Nothing was run against a live RunMyJobs tenant, SAP system, SMTP server or dbt Cloud account.

## What is measured, and on what

The corpus is `tests/fixtures`: 7 fixture sets, 16 chains, 9 process definitions, 4 queues, 2 submit-frame schedules, 3 file/raised events, and 106 calls (a call is one process run by a chain step, or one standalone process). It is a handful of real CAR exports plus the REST/JSON fixtures and a linear-chain YAML, not an estate: the figures describe these files.

| Emission (components output) | Calls | Share |
|---|---|---|
| Registry component | 105 | 99.1% |
| Generated Python | 0 | 0.0% |
| Loud stub | 1 | 0.9% |
| **Total** | **106** | |

Of the 105: 87 are their own component assets (75 shell or Python commands, 8 SAP, 3 mail, 1 SQL) and 18 are steps folded into a `TaskChainAssetComponent` (17 commands, 1 SQL). With `--output python` the same 106 calls are 0 components, 97 generated Python and 9 stubs (the 8 SAP calls have no Python form and fail loudly).

Before and after the 0.10.206 round: the 3 mail calls with a caller-supplied recipient moved from generated Python to `EmailSendAssetComponent` (102 to 105 components, 3 to 0 Python); the `Rmj*` dry-run subclasses are gone (every component carries `dry_run: "{{ env.RMJ_DRY_RUN == '1' }}"`). New: `migration_manifest.json` units of kind `chain` and standalone `process_definition` carry `coverage` (`calls`, `component`, `python`, `stub`, `component_share`), and `MIGRATION.md` has a "Component coverage per chain" table. A step inside a task-chain asset counts as a component; the share is components over calls, so it measures use of registry components, not how much was translated.

## Per-construct table

| Construct | Count (fixtures) | Emission today (components output) | Registry component (fields read) | Gap |
|---|---|---|---|---|
| Process definition, OS (call) | 75 + 17 folded into task-chain assets | component: `ShellCommandAssetComponent` (plain registry type, `dry_run` from the environment) | `shell_command_asset`: `asset_name`, `command`, `env_vars`, `timeout_seconds`, `success_exit_codes`, `skip_on_exit_code`, `dry_run`, `run_window`, `pool`, `deps`, retry fields | `run_as` is not enforced (Dagster runs as the code-location user). Run on 0.10.206: dry run on (`RMJ_DRY_RUN=1`) logs, off runs the command |
| Process definition, Python | included above (script file run by the shell component) | component | same | same |
| Process definition, SQL (call) | 1 + 1 folded | component: `SqlAssetComponent` | `sql_asset`: `connection_string_env_var` (0.10.216 name; `connection_env_var` and `connection_env` are aliases) or `resource_key`, `sql`, `sql_statements`, `parameters`, `pre_sql`, `dry_run`, `pool`, `timeout_seconds`, `run_window`, retry fields | none for the fixtures; a connection resource or `RMJ_CONN_<NAME>` URL must be set |
| Chain, linear, one call per step | 7 chains (18 steps) | component: `TaskChainAssetComponent` | `task_chain_asset`: `steps`, `run_window`, `dry_run`, `pool`, `timeout_seconds`, retry fields | Per-step retries and timeouts must agree (summed into one timeout); a step that calls a chain, waits for an event, takes a chain parameter or has a precondition stays one asset per call |
| Chain, other (parallel calls, nested chains, events) | 9 chains | one asset per call (the calls above), a job per chain | none: the structure is deps between assets | n/a |
| SAP_AbapRun, SAP_BW_ProcessChain | 8 | component: `SapJobTriggerAssetComponent` when the job name or process chain is in the export, else stub | `sap_job_trigger_asset`: `sap_rfc_resource_key`, `target_type`, `job_name`, `program_name`, `process_chain_id`, `success_statuses`, `failure_statuses`, `poll_interval_seconds`, `timeout_seconds`, `dry_run`, `run_window`, `pool`, retry fields | Never run against a live SAP system; the three `tests/test_sap_xbp.py` tests (fake XBP system) pass on 0.10.206. Python output has no form for it (stub) |
| System_Mail_Send | 3 | component: `EmailSendAssetComponent`; a recipient or subject the caller supplies becomes `to_env_var` / `subject_env_var` (`RMJ_MAIL_<ASSET>_TO`), and run config `ops.<asset>.config.to` overrides it (run on 0.10.206: no recipient fails clearly, run config and env var both send in dry run). A body supplied at run time (0.10.207) is run config `ops.<asset>.config.body` / `html_body` (run, fake `smtplib.SMTP`); a body with a `$placeholder` stays a generated step | `email_send_asset`: `to`, `cc`, `bcc`, `subject`, `to_env_var`, `cc_env_var`, `bcc_env_var`, `subject_env_var`, `body`, `html_body`, `from_addr`, `reply_to`, `attachment_paths`, `resource_key`, `provider`, `dry_run`, `pool`, `run_window`, `run_window_exclude_dates` | The env var is a deployment-wide default, not a per-submission value (use run config for that); a run-time HTML body must go in `html_body` (RunMyJobs detects `<html`); attachments (JobFile) are not sent |
| dbt Cloud step (command text recognised) | 0 | component: `DbtCloudTriggerJobComponent` (asset form) with `DbtCloudResourceComponent`, or the mirrored job asset with `--dbt-jobs`; python output keeps `run_dbt_cloud` | `dbt_cloud_trigger_job`: `asset_name`, `dbt_cloud_job_id`, `dbt_cloud_resource_key`, `deps`, `group_name`, `pool`, `retry_policy_*`, `dry_run`, `poll_timeout_seconds`, `step_timeout_seconds`, `cause`; `dbt_cloud_resource`: `auth_token_env_var`, `account_id` | Adopted in 0.10.207 (run in a generated project against mocked HTTP: success, `Bearer` token, pool, retries, dry run, poll timeout). No `description`/tags/`run_window` field (description and tags go through `post_processing`; a window is not enforced on dbt steps); no host field; `step_timeout_seconds` is visibility only on the asset shape (the enforced bound is `poll_timeout_seconds`); the resource needs `DBT_CLOUD_TOKEN` at load |
| HVR refresh (command text recognised) | 0 | component (shell command, kind `hvr`) | `shell_command_asset` | the command is the original text; `hvr_hub_workspace` exists but takes channels from the live hub |
| Process definition, RedwoodScript | 1 | loud stub (`RMJ-CAVEAT`), source kept in comments | none | A language, not a service call: port by hand or with the rewrite route |
| Process definition, connector types other than SAP | 0 | loud stub | none checked | Needs a dedicated integration |
| Nested chain call | inlined | assets named after the call | none | n/a |
| Submit frame | 2 | component: `CronScheduleComponent` per element (time zone, `end_date`) | `cron_schedule`: `schedule_name`, `cron_expression`, `asset_keys`, `job_name`, `execution_timezone`, `default_status`, `end_date`, `cadence` | "Last day of month" and minute-level windows are not expressible (see below) |
| Queue | 4 | pool on each asset | `pool` field on the components above | The limit is instance configuration, listed in the report |
| Maximum Starts, restart handler | per call | retry fields on the component | `retry_policy_max_retries`, `retry_policy_delay_seconds`, `retry_policy_backoff` | Interpretation of Maximum Starts unconfirmed |
| Time window, calendar | per call (hand-written in the model; the extractor does not resolve TimeWindow objects) | `run_window` (`HH:MM-HH:MM tz [days]`) plus `run_window_exclude_dates` (ISO dates), skip not fail (run on 0.10.206: excluded date skipped, other date ran, on a shell asset and a task chain) | `run_window`, `run_window_exclude_dates` on shell, SQL, SAP, email, task chain | The named rules `month_end`, `month_start`, `first_business_day`, `last_business_day`, `weekend` are accepted since 0.10.210 (0.10.207 and 0.10.209 rejected them at validation, 0.10.206 accepted and ignored them); other names (a holiday calendar) still are not: the loader accepts ISO dates and those five rules and says so |
| File event, raised event | 3 | sensor for files; raised events not built | `filesystem_monitor_sensor` (stability, minimum age and size; read earlier, not re-read here: its id is not in the 0.10.200 manifest under that name) and `event_automation` (`name`, `when`, `then`, `default_status`) | Raised events and status handlers need real export samples for the XML shapes |

## What the 0.10.210 round changed

1. **Named calendar rules: closed for five rules, adopted.** `run_window_exclude_dates` accepts `last_business_day`, `first_business_day`, `month_end`, `month_start` and `weekend` (RUN on fixed dates in the five components that carry `run_window`); the loader and the model pass them through. A holiday calendar by name, a single weekday and nested time windows are still written out as ISO dates.
2. **`connection_env` renamed `connection_env_var`** on `sql_asset` and the task-chain sql step (0.10.210), then `sql_asset` again to **`connection_string_env_var`** in 0.10.216 (all old names kept as aliases; RUN). The converter writes `connection_string_env_var` for `sql_asset` and `connection_env_var` for task-chain steps; the cutover scan reads all three.
3. Fixtures: no emission change except the key rename; the converter's own tests (90 tests, one of them new) were run on 0.10.210.

## What the 0.10.209 round changed

1. **dbt Cloud resource: host and lazy token.** `DbtCloudResourceComponent` is written with `dbt_cloud_host` from `DBT_CLOUD_HOST` (default `https://cloud.getdbt.com/`), so a dbt Cloud cell, regional or single-tenant host is reachable again, as the generated Python step allowed. An unset `DBT_CLOUD_TOKEN` no longer fails the project load, so gate 4 gives only the account id a placeholder.
2. **Named calendars: re-run, unchanged.** The five components still reject everything but literal ISO dates in `run_window_exclude_dates` (the converter keeps writing explicit dates).
3. Fixtures: no emission change (the fixtures hold no dbt Cloud step); the converter's own tests (89 tests, one of them new) were run on 0.10.209.

## What the 0.10.207 round changed

1. **dbt Cloud step: now a component** (`DbtCloudTriggerJobComponent` + `DbtCloudResourceComponent`) instead of `run_dbt_cloud` Python, with the queue as `pool`, Maximum Starts as retry fields, `dry_run` from `RMJ_DRY_RUN`, the process timeout as `poll_timeout_seconds` and `step_timeout_seconds`. Python output is unchanged.
2. **Mail with a run-time body: now the component** (`body`/`html_body` from run config); gate 4 gives such an asset a body through run config, and a dbt Cloud resource placeholder account id (since 0.10.209 no token placeholder) so the project loads.
3. **Named calendars**: unchanged in the converter (explicit ISO dates), but the loader message now states that the components reject them.
4. Fixtures: the score is unchanged by this round (105 of 106 calls components, 0 Python, 1 stub; 99.1%; re-measured by converting the seven fixture sets), because the fixtures hold no dbt Cloud step and their 3 mail calls already had recipients the component covered. The new paths are exercised by the synthetic models in `tests/test_convert.py` (a dbt step is one component in a chain; a run-time-body mail is one component). Gate 4 (`validate --execute`) on the `car_plan_to_produce` fixture converted with `--output components`: gate 1 and 2 pass, gate 3 27 units match, gate 4 26 of 26 assets ok, 0 stubs, 0 unexpected failures.

## What the 0.10.206 round changed, and what stayed

1. **3 mail calls with a run-time recipient: now the component.** `email_send_asset` takes `to_env_var`/`subject_env_var` and run config. Run on 0.10.206 (see the table).
2. **Dry run: the `Rmj*` subclasses are removed.** Every generated component sets `dry_run: "{{ env.RMJ_DRY_RUN == '1' }}"`. Run: with the variable set the SQL asset passes with no connection, unset it runs the SQL and fails on the missing connection. Gate 4 refuses a registry component without that switch, and gives a mail asset's env vars a placeholder.
3. **`run_window_exclude_dates`: new model field** on a process or chain (hand-written, ISO dates, needs a `run_window`), passed to every component that has it; the task-chain collapse requires the dates to agree like the window does.
4. **dbt Cloud step: still Python.** See the dbt row.
5. **1 RedwoodScript process: still a stub.** No component runs RedwoodScript.

## Asks that came out of this (per component, also in `component-wishlist-open.md`)

- A holiday calendar (by name) for `run_window_exclude_dates`, if real exports need it (the five recurring rules are accepted since 0.10.210; anything else fails loudly instead of being ignored).
- Smaller note from the dbt adoption (see `component-wishlist-open.md`): `dbt_cloud_trigger_job` has no description, tags or `run_window`. (`dbt_cloud_resource` has a host field since 0.10.209.)
