# Edge cases: the rules the full converter applies

The full edition of this skill converts with a script. These are the rules that script applies and the warnings it writes, so you can apply them by hand. Each rule names what to write and the decision-record line or header line it needs. Check every field against the component's schema before you write it (`dagster-component schema <id> --format json`).

## Contents

- [Calls and chains](#calls-and-chains)
- [Definitions recognised by name](#definitions-recognised-by-name)
- [SQLPLUS and JDBC](#sqlplus-and-jdbc)
- [Mail](#mail)
- [SAP](#sap)
- [System_Sleep](#system_sleep)
- [Status handlers and output searches](#status-handlers-and-output-searches)
- [Preconditions, windows and time zones](#preconditions-windows-and-time-zones)
- [Events and file events](#events-and-file-events)
- [Run-date partitions](#run-date-partitions)
- [Locks and resources](#locks-and-resources)
- [Shared connections](#shared-connections)
- [Objects with no reader](#objects-with-no-reader)
- [Observe and bridge (tiers 1 and 2)](#observe-and-bridge-tiers-1-and-2)
- [Operator messages and human steps](#operator-messages-and-human-steps)
- [Catalog values](#catalog-values)

## Calls and chains

| Case | Rule |
|---|---|
| `System_DoNothing` that waits for an event | Keep it: the wait is behaviour. It becomes the asset that depends on the event asset. |
| A chain made only of no-op calls | Keep one asset for the chain, so the unit still exists and can be scheduled. |
| A chain that calls itself, directly or through another chain | Cannot be inlined: a loud stub in the call's place (`RMJ-CAVEAT: chain <X> calls itself`), deferred. |
| Nested chain call whose child parameters the caller sets only at submit | Inline the child, and list each child parameter with no value: `parameters: not preserved: <P> is supplied when the chain is submitted`. Ask the user for the value, or make it run config (Python) or a stub. |
| Called definition not in the export (not `System_*` / `SAP_*`) | Loud stub `RMJ-CAVEAT: definition <X> is not in this export: export it too`. Keep its place in the graph. |
| Mandatory In parameter with no value (no call value, no default) | Do not pass an empty string silently: ask, or stub. RunMyJobs would refuse to submit it. |
| Chain parameter that the person submitting the chain fills in | A value per run: `env_from_config` on a shell call, run config on a Python asset, or `{partition_key}` when it is the run date. A fixed default goes in `env_vars`. |
| A call whose own parameter is set by an expression in the chain | Port the expression ([mapping.md](mapping.md#parameters)) or stub it. The full converter passes it as an empty string and flags the unit; never pass the expression text. |

**When a linear chain cannot be one `task_chain_asset`.** Keep one asset per call when any step: runs calls in parallel; calls another chain; calls a definition missing from the export; waits for an event or takes a parameter from the chain or another call; has a precondition you cannot enforce; is a stub, a dbt Cloud job or a bridged call; sends mail whose recipient, subject or body is set at run time; is an SAP BW process chain (the task chain's `sap_job` step starts background jobs only); or has a run window the other steps do not share. The task chain component names its asset with `asset_key` (not `asset_name`), and its `sql` steps take `connection_env_var` or `resource_key`.

## Definitions recognised by name

Some definitions are recognised from their name or command text. The match is a heuristic: confirm it with the user and say so in the decision record.

| Seen | Dagster | Notes |
|---|---|---|
| A call to a dbt Cloud trigger definition (for example `JD_dbt_Cloud_Job_Trigger`, a job id in the parameters) | `dbt_cloud_trigger_job` (`asset_name`, `dbt_cloud_job_id`, `dbt_cloud_resource_key`, `poll_timeout_seconds`) over one shared `dbt_cloud_resource` (`account_id`, `auth_token_env_var: DBT_CLOUD_TOKEN`, `dbt_cloud_host` for a regional or single-tenant host) | The timeout that is enforced is `poll_timeout_seconds`. When the user wants per-model lineage, `enriched_dbt_cloud_workspace` instead; ask. |
| HVR or LDP channel refresh (`JD_HVR_Refresh_CMD`, `JD_LDP_Refresh_CMD`) | `shell_command_asset` with the original command, `kinds: [runmyjobs, hvr]` | Keep the command; no component reads channels from the export. |
| S3 or other file transfer definitions (`JD_aws_s3_*`, FTP, SFTP) | `object_store_copy_asset` (`source_url`, `dest_url`; S3, ADLS, GCS, SFTP, local; `operation: create_directory` for a mkdir step; `dest_table` + `table_load_method` when the file is loaded into a table) | Credentials through `*_storage_options_env_vars` or a shared connection resource; check the schema. |
| `System_Internal_Chain<n>` | an inline chain: read it inside its caller, never as its own unit | |
| Notification templates (names like `*Email*`, `*Notify*`, often 17 of a few hundred) | `event_automation` email actions on failure, not jobs | |
| Names with `Decommissioned`, `DEPRECATED`, `OLD_`, `Archived_`, `(Copied at ...)` | candidates for `retired (not running)` only after run history confirms they no longer run | |

## SQLPLUS and JDBC

- **SQLPLUS:** pipe the script to `sqlplus -s -L /nolog`. The connect string comes from `RMJ_SQLPLUS_<NAME>` and goes on stdin (`printf 'CONNECT %s\n' "$RMJ_SQLPLUS_<NAME>"`), never on the command line, where `ps` shows it. Guard it first with `: "${RMJ_SQLPLUS_<NAME>:?set RMJ_SQLPLUS_<NAME>}"`: sqlplus given an empty connect string exits 0 and the asset would pass. Add `WHENEVER SQLERROR EXIT FAILURE` and `WHENEVER OSERROR EXIT FAILURE` (remove them only if the source relied on carrying on after an error; say so). A script that uses `&NAME` substitution needs `DEFINE NAME = ...` lines: parameters otherwise arrive only as env vars.
- **JDBC:** `sql_asset`. Rewrite the JDBC URL as a SQLAlchemy URL in `RMJ_CONN_<NAME>` (or a shared `sql_url_resource`). A result set RunMyJobs wrote to a job file is not written: `sql_to_file_asset` writes one if anything reads it.
- **Connection name:** the definition's connection, else its queue, else `default`, upper snake case: `RMJ_CONN_<NAME>`.

## Mail

- Fixed recipient, subject and body: `email_send_asset` with `to`, `subject`, `body`, `resource_key: smtp`, `from_addr` when the source names a sender.
- Recipient, cc, bcc or subject the caller supplies at submit: `to_env_var` / `cc_env_var` / `bcc_env_var` / `subject_env_var` (name them `RMJ_MAIL_<ASSET>_TO`, ...). Run config `ops.<asset>.config.to` overrides the env var per run. The env var is a deployment-wide default, not a per-submission value: say so.
- Body supplied at run time: run config `body`, or `html_body` when the text starts with `<html` (RunMyJobs sends such a body as HTML).
- A body holding a `$placeholder` only a run-time value fills: a Python asset, or a stub.
- Attachments (`JobFile`, `RelativeJob`): not sent unless the files are listed in `attachment_paths`.
- An `email` step in a `task_chain_asset` reads `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, sends from `SMTP_USER` on port 587 with STARTTLS, and takes no run-time recipient, subject or body.

## SAP

- `SAP_AbapRun`: `JOBNAME` to `job_name`, `ABAP_PROGRAM_NAME` to `program_name`, `ABAP_VARIANT_NAME` to `variant_name` (without it the program's default variant runs: a silent behaviour change), `JOBCLASS` to `job_class`. Any other call parameter has no field: name it in the header, never drop it silently.
- A loop over SAP jobs: `sap_job_trigger_asset` takes `partition_rows` like the shell component.
- Copying a template job before starting it: `copy_job: true`, `copy_target_job_name`, `job_count` on `sap_job_trigger_asset`. No export has shown the RunMyJobs copy-job definition: mark it *inferred*.
- One `sap_rfc_resource` per SAP system. A load-balanced system uses `mshost`, `sysid` and `group` instead of `ashost` / `sysnr`. A placeholder value loads and fails at run time: never ship one without saying so.
- Connection details that come later: `ashost: "{{ env.SAP_PRD_ASHOST or 'set-SAP_PRD_ASHOST' }}"`, and the same for an SMTP host. A resource with an empty host stops the **whole project** from loading, and `env('X', 'default')` does not help when the variable is set but empty.
- Needs `pyrfc` and the SAP NW RFC SDK on the code location. Nobody has run it against a live SAP system for this skill: test with `dry_run`, and ask for an SAP test connection before cutover.

## System_Sleep

- A literal `MilliSeconds` above 0: `wait_until_asset` with `condition: delay` (the component rejects a delay of 0: a 0 ms sleep is a no-op call, no asset). The delay counts from the run's `logical_date` tag when the run has one (`cron_schedule` `add_logical_date_tag: true`), else from the step's start. A sleep must count from the step: when the same chain needs that tag for a `+HH:mm` start time, make the sleep a `shell_command_asset` (`sleep <seconds>`). A dry run returns at once.
- A sleep that marks completed on error, or sits inside a `task_chain_asset`: a `sleep` command step instead.
- Sleeps used as timer padding ("wait 5 minutes for the file") are usually better as a dependency or a sensor: say so in the report, keep the sleep unless the user agrees.

## Status handlers and output searches

- `RestartStepDelayed` with a delay: `retry_policy_delay_seconds` = the delay in seconds. Without a delay in the export, write the delay you chose and say it differs (the full converter uses 60 s).
- `RaiseError` with a `Message` and `ReturnCode`: the default failure already stops the chain; the message only reaches the log. Declare `status handlers: preserved (message not shown in the UI)`.
- `RestartCount` on the chain itself (not a step): no field restarts a whole run. Declare it not preserved, or an `event_automation` `run_status` trigger with a `retry_run` action (check the schema), started `STOPPED`.
- "On error run step X" (`GotoStep` to a cleanup step, `Otherwise`): an asset X with an `automation_condition_applicator` rule `preset: any_upstream_failed` over X, with the failing calls as X's dependencies. Restarting the chain from a step: re-execute the run from failure, or an `event_automation` `step_error` trigger with a `materialize` action.
- `JobFileSearch` set on the chain, not on a definition: the full converter cannot apply it. Put `fail_on_output_pattern` on each call whose output it searched, or declare it.
- Several searches with different `IgnoreCase`: one combined regex is case-sensitive unless every part has `(?i)`; write one pattern per case or declare the difference.

## Preconditions, windows and time zones

- **Everything that applies is combined.** A call can be limited by its step's precondition and its own precondition, and RunMyJobs requires both (its definition's own window makes it wait instead: [runtime-rules.md](runtime-rules.md#time-windows)). Write the intersection in one `run_window` (the days all of them are open, with any month rule in `run_window_only_on`). When one field cannot hold it (two different hour ranges, windows never open on the same day, two `only_on` rules that must both hold, because `run_window_only_on` opens on any one entry), split the asset or declare `time windows / preconditions: not preserved: <why>`.
- **A month rule and weekday days together**: the weekdays stay in `run_window`, the month rule goes in `run_window_only_on` (IsOpen) or `run_window_exclude_dates` (IsClosed).
- **Precondition status** other than `IsOpen` or `IsClosed` (for example `None` with an expression): only the expression applies; port or stub it.
- **Time zones** must be IANA names the code location knows. A name the component cannot resolve can fall back to UTC without a word, so check every zone (`python -c "import zoneinfo; zoneinfo.ZoneInfo('<tz>')"`). `CET`/`MET` become `Europe/Brussels`, `EET` `Europe/Athens`, `WET` `Europe/Lisbon`.
- **A chain-level precondition**: on the chain's first assets with `on_window_closed: skip_downstream` (the whole chain is skipped), or a schedule that only fires inside it.

## Events and file events

- **An event raised by a definition that only some units run**: raise events belong to the called definition, so every chain that calls it raises the event.
- **A chain with a wait event and a submit frame**: the schedule's job holds only the assets before the wait; the assets from the wait on run by the automation rule. Say so: a scheduled run no longer covers the whole chain.
- **`ClearsEvent` false** (RunMyJobs leaves the event raised, so later runs also pass): in Dagster each run needs a new report of the event asset. Declare it.
- **An event raised on a status other than Completed**, or by nothing in the export: it stays the external asset `rmj_event/<event>`; whoever raised it reports a materialization (`POST /report_asset_materialization/rmj_event/<event>` on the webserver, or GraphQL `reportRunlessAssetEvents`).
- **A file event whose file another unit writes** (that unit's script writes into the watched directory with a matching name): no sensor. The waiting assets depend on the writing unit's terminal asset, with the `all_of_updated_since_last_run` rule.
- **A file event with no minimum size, age or stability check**: a file still being written can start the run. Set `require_stable_size: true` and `min_age_seconds` unless the user says otherwise, and say which.
- **Sensors start stopped** and their cursor remembers files already seen: turn the sensor on when the parallel run starts, not before, or files that arrive meanwhile are skipped.

## Run-date partitions

When a chain carries a run date (a parameter like `P_DATE`, `BUSINESS_DATE` filled by `=Time.now(...)` or by the submitter), ask whether to partition by it:

- Asset components (`shell_command_asset`, `sql_asset`, `task_chain_asset`, `email_send_asset`, `sap_job_trigger_asset`) take `partition_type` (`daily`, `hourly`, `weekly`, `monthly`), `partition_start`, `partition_timezone`, `partition_end_offset`. Put the same values on every asset of the chain.
- The run-date parameter becomes `{partition_key}` in the command or `env_vars`, with `template_vars: true` so the `RMJ_PARAM_<NAME>` env var gets it too. Offsets and formats work there: `{ds:-1d}`, `{ds_nodash}`, `{ts:%H}`.
- The chain's `cron_schedule` gets the same `partition_type` and `partition_start`: each tick runs the latest finished partition, so a daily 02:00 tick runs yesterday. The cron must match the partition cadence (the component refuses a daily cron with hourly partitions). Backfills of past dates come from the UI.
- A housekeeping chain that should stay ops (not assets) can be one `task_graph_job` (steps with `depends_on`, `cron_schedule`, `partition_type`); `python_callable_job` takes partitions too.
- Decision record: `parameters: preserved: <P> is the partition key`.

## Locks and resources

- A queue or a named lock that means "N at a time": `pool` (limit set on the instance).
- A `Resource` on a definition, or a lock several definitions take with different weights (shared versus exclusive, several units of one counter): `resource_gate` on the component (`resource_gate: {resource_key, counters: {<name>: <units>}, locks: {<name>: shared | exclusive}, timeout_seconds}`) over one `resource_gate_resource` in `defs/shared/`. The step waits until everything it asks for is free, then takes it all at once. Check the schema of both before use.

## Shared connections

Every component that reaches an outside service also takes a shared connection resource next to its credential fields. Offer both:

| Service | Per component | Shared resource (one in `defs/shared/`, then `resource_key` on each component) |
|---|---|---|
| Database | `connection_string_env_var: RMJ_CONN_<NAME>` | `sql_url_resource` (`connection_url_env_var: RMJ_CONN_<NAME>`, `resource_key`) |
| Remote host | `ssh_asset` `host_env_var`, `username_env_var`, `private_key_env_var` | `ssh_resource` (same env var names, `resource_key`) |
| Mail | - | `smtp_resource` (`resource_key: smtp`) |
| SAP | - | `sap_rfc_resource` (`resource_key`, `sap_rfc_resource_key` on the asset) |
| RunMyJobs (bridge) | `endpoint`, `api_key_env` | `service_login_resource` (`resource_key` on `runmyjobs_integration`) |

`resource_key` needs the resource registered when the definitions load, so `dg check defs` fails until it exists; `connection_string_env_var` loads without it and fails only at run time. Use one or the other per component, not both.

## Objects with no reader

Objects the full converter does not translate still get a row in the migration log:

| Object | What to do |
|---|---|
| `TimeWindow` | copy its hours, days and closed dates into `run_window` and the calendar fields |
| `AlertSource` | `event_automation` notification on failure |
| `Library` | port it with the RedwoodScript that imports it, once, into a shared Python module |
| `ProcessServer` | note which jobs depend on its host or OS user: they need `ssh_asset`, `run_as_user`, or a code location on that host |
| `Resource` | `pool` or `resource_gate` ([above](#locks-and-resources)) |
| `Trigger` | a hook that runs on changes to RunMyJobs objects: governance of the scheduler, which in Dagster is code review and CI on the project. Usually `retired (scheduler governance)` |
| `Table` | a loop driver (`partition_rows`) or lookup rows in code |
| `Report` | rebuild on Dagster's run history (`run_history_to_warehouse_job` copies it into a warehouse table the query can be rewritten against) or retire |
| `Partition` | a namespace: when two partitions hold objects with the same name, prefix the unit id with the partition |
| `Application` | folder: `group_name` and the `rmj_application` tag |

## Observe and bridge (tiers 1 and 2)

`runmyjobs_integration` does both. Check its schema; the status path is not confirmed against a real tenant.

```yaml
type: dagster_community_components.RunMyJobsIntegrationComponent
attributes:
  demo_mode: false
  dry_run: '{{ env.RMJ_DRY_RUN == ''1'' }}'
  api_style: inbound_rest                 # POST /rest/v1/Job/<definition>/submit, the path Redwood documents
  endpoint: '{{ env.RMJ_BRIDGE_ENDPOINT }}'
  api_key_env: RMJ_BRIDGE_API_KEY         # sent as X-API-KEY
  status_path: /rest/v1/Job/{id}          # confirm on the tenant's Swagger page
  verify_ssl: true
  partition_type: null                    # unpartitioned; default is daily
  group_name: rmj_bridge
  jobs:
    - job_definition: CALC_MARGIN
      asset_name: nightly_sales_load__margin
      parameters: {P_REGION: "EMEA"}
      deps: [nightly_sales_load__load]
```

- Literal parameters only: an expression parameter is left out so RunMyJobs uses the definition's default; say so.
- Never bridge a script that administers RunMyJobs (repository-admin pattern): stub and retire it.
- Bridged calls are `bridged`, not `complete`, until ported.
- Observe only (RunMyJobs stays the scheduler): `observed_chains` instead of `jobs`; Dagster then never submits anything.

## Operator messages and human steps

A chain that waits for an operator reply (user message, an alert that needs an answer) needs a deliberate design: an approval gate asset (`human_approval_gate`, `slack_approval_gate`, `teams_approval_gate`, `email_approval_gate`) upstream of the steps that waited. Ask the user which channel; never auto-approve.

## Catalog values

- `asset_tags` values: letters, digits, `_`, `-`, `.`, at most 63 characters, and never a value YAML reads as a number or boolean. Keep the full RunMyJobs source in `description` or metadata, a short form in tags.
- `owners`: `team:<name>` or an email address only.
- `freshness_max_lag_minutes`: only on terminal assets of a scheduled unit. None on an end-dated schedule, on assets started by events, or where you did not write the cron.
