# Component coverage: what becomes a registry component, what stays Python

Measured with `dagster-community-components` **0.10.206** (verified release; the constant is `VERIFIED_REGISTRY` in `convert.py`, generated projects pin `>= MIN_REGISTRY`, both 0.10.206), `--output components` (the default route). Field lists are `model_fields` read from the installed classes ("read"). "Run" means the generated project was loaded and executed on Dagster 1.13.32 in a venv with that release. Nothing was run against a live RunMyJobs tenant, SAP system, SMTP server or dbt Cloud account.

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
| Process definition, SQL (call) | 1 + 1 folded | component: `SqlAssetComponent` | `sql_asset`: `connection_env` or `resource_key`, `sql`, `sql_statements`, `parameters`, `pre_sql`, `dry_run`, `pool`, `timeout_seconds`, `run_window`, retry fields | none for the fixtures; a connection resource or `RMJ_CONN_<NAME>` URL must be set |
| Chain, linear, one call per step | 7 chains (18 steps) | component: `TaskChainAssetComponent` | `task_chain_asset`: `steps`, `run_window`, `dry_run`, `pool`, `timeout_seconds`, retry fields | Per-step retries and timeouts must agree (summed into one timeout); a step that calls a chain, waits for an event, takes a chain parameter or has a precondition stays one asset per call |
| Chain, other (parallel calls, nested chains, events) | 9 chains | one asset per call (the calls above), a job per chain | none: the structure is deps between assets | n/a |
| SAP_AbapRun, SAP_BW_ProcessChain | 8 | component: `SapJobTriggerAssetComponent` when the job name or process chain is in the export, else stub | `sap_job_trigger_asset`: `sap_rfc_resource_key`, `target_type`, `job_name`, `program_name`, `process_chain_id`, `success_statuses`, `failure_statuses`, `poll_interval_seconds`, `timeout_seconds`, `dry_run`, `run_window`, `pool`, retry fields | Never run against a live SAP system; the three `tests/test_sap_xbp.py` tests (fake XBP system) pass on 0.10.206. Python output has no form for it (stub) |
| System_Mail_Send | 3 | component: `EmailSendAssetComponent`; a recipient or subject the caller supplies becomes `to_env_var` / `subject_env_var` (`RMJ_MAIL_<ASSET>_TO`), and run config `ops.<asset>.config.to` overrides it (run on 0.10.206: no recipient fails clearly, run config and env var both send in dry run). A body supplied at run time stays a generated step | `email_send_asset`: `to`, `cc`, `bcc`, `subject`, `to_env_var`, `cc_env_var`, `bcc_env_var`, `subject_env_var`, `body`, `html_body`, `from_addr`, `reply_to`, `attachment_paths`, `resource_key`, `provider`, `dry_run`, `pool`, `run_window`, `run_window_exclude_dates` | The env var is a deployment-wide default, not a per-submission value (use run config for that); no body override; attachments (JobFile) are not sent |
| dbt Cloud step (command text recognised) | 0 | Python trigger (`run_dbt_cloud`), or the mirrored job asset with `--dbt-jobs` | `dbt_cloud_trigger_job` with `asset_name` + `deps` (an asset since at least 0.10.200); `dbt_cloud_resource` | Kept as Python after a run on 0.10.206: the trigger asset loads with `deps` and ran to success against a mocked dbt Cloud API when given a `dagster_dbt.DbtCloudClientResource`, but registry `dbt_cloud_resource` hands the legacy client a `dg.EnvVar` and the asset fails at run time (see `component-wishlist-open.md` #2); the asset form also has no `pool`, retry, timeout or `dry_run` |
| HVR refresh (command text recognised) | 0 | component (shell command, kind `hvr`) | `shell_command_asset` | the command is the original text; `hvr_hub_workspace` exists but takes channels from the live hub |
| Process definition, RedwoodScript | 1 | loud stub (`RMJ-CAVEAT`), source kept in comments | none | A language, not a service call: port by hand or with the rewrite route |
| Process definition, connector types other than SAP | 0 | loud stub | none checked | Needs a dedicated integration |
| Nested chain call | inlined | assets named after the call | none | n/a |
| Submit frame | 2 | component: `CronScheduleComponent` per element (time zone, `end_date`) | `cron_schedule`: `schedule_name`, `cron_expression`, `asset_keys`, `job_name`, `execution_timezone`, `default_status`, `end_date`, `cadence` | "Last day of month" and minute-level windows are not expressible (see below) |
| Queue | 4 | pool on each asset | `pool` field on the components above | The limit is instance configuration, listed in the report |
| Maximum Starts, restart handler | per call | retry fields on the component | `retry_policy_max_retries`, `retry_policy_delay_seconds`, `retry_policy_backoff` | Interpretation of Maximum Starts unconfirmed |
| Time window, calendar | per call (hand-written in the model; the extractor does not resolve TimeWindow objects) | `run_window` (`HH:MM-HH:MM tz [days]`) plus `run_window_exclude_dates` (ISO dates), skip not fail (run on 0.10.206: excluded date skipped, other date ran, on a shell asset and a task chain) | `run_window`, `run_window_exclude_dates` on shell, SQL, SAP, email, task chain | A rule-based named calendar (month end, business days) is still not expressible: the dates must be listed |
| File event, raised event | 3 | sensor for files; raised events not built | `filesystem_monitor_sensor` (stability, minimum age and size; read earlier, not re-read here: its id is not in the 0.10.200 manifest under that name) and `event_automation` (`name`, `when`, `then`, `default_status`) | Raised events and status handlers need real export samples for the XML shapes |

## What the 0.10.206 round changed, and what stayed

1. **3 mail calls with a run-time recipient: now the component.** `email_send_asset` takes `to_env_var`/`subject_env_var` and run config. Run on 0.10.206 (see the table).
2. **Dry run: the `Rmj*` subclasses are removed.** Every generated component sets `dry_run: "{{ env.RMJ_DRY_RUN == '1' }}"`. Run: with the variable set the SQL asset passes with no connection, unset it runs the SQL and fails on the missing connection. Gate 4 refuses a registry component without that switch, and gives a mail asset's env vars a placeholder.
3. **`run_window_exclude_dates`: new model field** on a process or chain (hand-written, ISO dates, needs a `run_window`), passed to every component that has it; the task-chain collapse requires the dates to agree like the window does.
4. **dbt Cloud step: still Python.** See the dbt row.
5. **1 RedwoodScript process: still a stub.** No component runs RedwoodScript.

## Asks that came out of this (per component, also in `component-wishlist-open.md`)

- `dbt_cloud_resource`: do not pass `dg.EnvVar` to the legacy `DbtCloudResource` (verified failure); `dbt_cloud_trigger_job` asset form: `pool`, retry, timeout and `dry_run` fields.
- A rule-based calendar for `run_window` (open since earlier rounds).
- `email_send_asset`: a run-config override for `body` (read from `component.py`: only `to`, `cc`, `bcc` and `subject` are in its config schema; not run).
