# Open gaps for the components (handoff, gaps only)

**2026-12-14, first written on `dagster-community-components` 0.10.231, re-checked on 0.10.232** (installed from PyPI; the converter's tests run on it).
Found while converting the samples in `tests/fixtures/`. "Run" means seen in a generated project executed by the
tests (stand-ins, no live Control-M); "read" means checked in the component's `component.py` / `schema.json`.
Rows 1-15 come from the converter's gap list; rows 16-22 from running the generated projects. Each row was searched first with `dagster-component search "<words>" --json` (the searches are named) so none is
a component that already exists under another id. Components do not share helpers, so each ask is per component.

Every row is also written per job into the generated `MIGRATION.md` ("Registry gaps hit by this export"),
from the converter's own list, so a real export shows which of these it hits.

## Landed in 0.10.232 (checked against the installed 0.10.232; converter adoption status)

0.10.232 closed every row below except 13. "Adopted" means the converter now writes the new field and the tests run it;
"not yet" means the field exists but the converter does not use it (rows 10 and 21 only).

| # | What landed (field / behaviour) | Converter |
|---|---|---|
| 1 | `controlm_integration` `odate_format` (default `%Y%m%d`) | **adopted**: written explicitly; the run test asserts `"odate": "20260302"` |
| 2 | `controlm_integration` per-job / component `ctm_server` (the order's `ctm`), `host` is the agent again | **adopted** |
| 3 | `controlm_integration` `partition_type: none` (orders with the run's logical date), `partition_end_offset` | **adopted**: `partition_type: none`, so a bridged job rides in scheduled and rule-driven runs |
| 4 | `controlm_integration` `demo_mode` defaults to false, `verify_ssl` (default true) / `ca_bundle_path`, `name_prefix` | **adopted**: `demo_mode` and `verify_ssl: true` written explicitly; one instance, so no prefix |
| 5 | `cron_schedule` `only_on_dates`, `start_date`, `if_running` | **adopted**: a named calendar (DAYSCAL / MonthDaysCalendar) becomes the schedule's `only_on_dates` (combined with `calendar_condition` for working-day rules); `StartDate` becomes `start_date` |
| 6 | `automation_condition_applicator` `any_of_updated` preset; calendar conditions on rules | **adopted**: pure OR in-conditions become `any_deps_updated_since_cron` (or the `any_of_updated` preset without a cron); rules carry the schedule's `calendar_condition` (a named calendar as `holiday` over its dates) and `cron_timezone`. Mixed `(A AND B) OR C` groups still wait for all (gap row) |
| 7 | `wait_until_asset` `template_vars`, `min_age_seconds` / `max_age_seconds`, `run_window*`, `retry_policy_*` | **adopted**: dated watchers use `template_vars` (no longer stubs); `MinimalAge` / `MaximalAge` become `min_age_seconds` / `max_age_seconds`; `run_window` kept |
| 8 | `object_store_copy_asset` `template_vars`, `*_storage_options_env_vars`, `pre_command` / `post_command`, `run_window*`, `freshness_*` | **adopted**: dated transfers use `template_vars`; SFTP/FTP credentials are `*_storage_options_env_vars` (read at run time, no longer resolved into the YAML at load); `PreCommand*` / `PostCommand*` become `pre_command` / `post_command` (noted when the side is not local: they run on the code location) |
| 9 | `spark_submit_asset` `pre_commands` / `post_commands`, `run_window*`, `freshness_*` | **adopted**: Hadoop `PreCommands` / `PostCommands` become `pre_commands` / `post_commands` (`hdfs dfs -<op> <arg>`) |
| 10 | `ssh_asset` `template_vars`, `run_window*`, `pool`, `dry_run`, `success_exit_codes` | not yet: Run-As shell jobs can run as that user with `--run-as sudo` (row 14); a remote agent host still runs on the code location (noted) |
| 11 | `sql_asset` `script_variables` | **adopted**: SQLScript `Parameters` become `script_variables` |
| 12 | `shell_command_asset` `succeed_on_output_pattern` | **adopted**: On output pattern -> Set-To-OK becomes `succeed_on_output_pattern` |
| 14 | `shell_command_asset` `run_as_user` | **adopted, opt-in**: `convert --run-as sudo` writes `run_as_user` on shell jobs (sudoers NOPASSWD needed, POSIX only); off by default |
| 15 | `spark_submit_asset` / `sql_asset` dry runs no longer need the master env var / the SQL file | **adopted**: the dry-run test sets no `CTM_SPARK_MASTER` and only the stub fails |
| 16 | `event_automation` `{asset_key}` (and `{partition_key}`) template tokens | **adopted**: `%%JOBNAME` in a mail becomes `{asset_key}`, so a mail defined once in `Defaults` is ONE automation over every job (15 -> 1 in the JSON sample) |
| 17 | `wait_until_asset`'s op is named after its asset | **adopted**: the `_wait_until_` special case is gone |
| 18 | per-component extras (`dagster-community-components[sql-asset]`, `[object-store-copy-asset]`, `[sftp]`) | **adopted**: the generated `pyproject.toml` depends on `dagster-community-components[sql-asset,object-store-copy-asset,sftp]` |
| 19 | `template_vars` `retry_number` / `try_number`, day/hour/week offsets (`{ds:-3d}`), the `template_vars/logical_date` run tag | **adopted**: `%%RUNCOUNT` -> `{try_number}`, `%%RERUN_OCCUR` -> `{retry_number}`, `%%$CALCDATE %%$ODATE ±N` -> `{ds_nodash:±Nd}`, `%%$CALCDATE %%$DATE ±N` -> `{ts:±Nd:%Y%m%d}` |
| 20 | `automation_condition_applicator` `if_not_applied` (`warn` default, `error`) | **adopted**: the applicator is written with `if_not_applied: error`; the rewrite gates now load the project's `definitions.py` |
| 21 | `cron_schedule` restricted-day crons with daily partitions | not yet (the converter keeps unpartitioned schedules) |
| 22 | `object_store_copy_asset` `text_mode` / `newline` | **adopted**: ASCII transfers set `text_mode: true` (`newline: lf`; noted for Windows destinations) |

## SAP: what the converter uses, and asks for `sap_job_trigger_asset`

The registry has 14 SAP hits (`dagster-component search "sap" --json`). Two fit Control-M SAP job types and the converter
uses them: `sap_job_trigger_asset` (tier `code`: its README says it is not verified against a live SAP system) and
`sap_rfc_resource` (one per Control-M `ConnectionProfile:SAP`). The others move data (`sap_hana_*`, `sap_rfc_ingestion`,
`odata_ingestion`, `sap_cpi_observation_sensor`, `sap_event_mesh_sensor`) and do not run SAP jobs. Field names were
checked against BMC's public `ctm-python-client` and `ctm-vscode-extension` snippets.

Converted (JSON exports): `Job:SAP:R3:CREATE` with one ABAP step (`program_name` / `variant_name`, `target_server`,
`job_class`), `Job:SAP:R3:COPY` with `JobCount: SpecificJob` (`copy_job`), `Job:SAP:BW:ProcessChain` (`process_chain_id`).
Everything else stays on the Control-M bridge, with the reason in the report. Asks, so those convert too:

**Templates PR #234 (merged 2026-12-14, in no release yet: next is 0.10.234) answers S1 to S7 in `sap_job_trigger_asset`, all opt-in.** Tier stays `code`: run against a fake XBP client only, not a live SAP system. The XBP parameter names for the newer calls could not be checked against SAP's reference, so every call takes an override (see the component README, "Control-M SAP job types"). The converter still bridges these jobs; adopting them needs a converter change gated on 0.10.234.

| # | Ask | Control-M | Today | Registry status |
|---|---|---|---|---|
| S1 | `job_count` resolved by name at run time (`first_scheduled` / `last_scheduled` / first / last) | R3 COPY `JobCount` other than `SpecificJob` | bridged | **done (#234)**: `job_count_selector` (`first_scheduled` / `last_scheduled` / `first` / `last`), resolved through `BAPI_XBP_JOB_SELECT` (`job_select_params` overrides) |
| S2 | create a job with several steps, and ExternalCommand / ExternalProgram steps | R3 CREATE `Steps` | bridged unless exactly one ABAP step | **done (#234)**: `steps` (ABAP, `external_command`, `external_program`), `BAPI_XBP_JOB_ADD_EXT_STEP` for the external ones |
| S3 | variant parameters set at run time (`VariantParameters` / `TemporaryVariantParameters`) | R3 CREATE steps | bridged | **done (#234)** for `VariantParameters`: `variant_parameters` through `BAPI_XBP_VARIANT_CHANGE` (SELINFO rows; function and table overridable). **Open**: `TemporaryVariantParameters` (no confirmed XBP call for a temporary variant) |
| S4 | start after an SAP event (`StartCondition: AfterEvent` + parameters), and trigger / watch SAP events | R3 jobs, `Job:SAP:R3:TriggerSapEvent` / `WatchSapEvent` | bridged | **done (#234)**: `start_condition: after_event` (`start_event_id`, `start_event_param`), `operation: raise_event` (`BAPI_XBP_EVENT_RAISE`) and `operation: watch_event` (`BAPI_XBP_BTC_EVTHISTORY_GET`) |
| S5 | BW InfoPackages; restart a process chain from the failed step | `Job:SAP:BW:InfoPackage`, `RerunOption` | InfoPackage bridged; restart is a note (a retry restarts the chain) | **restart done (#234)**: `restart_failed_chain_attempts` (`RSPC_API_CHAIN_RESTART`). **Open**: InfoPackages (no SAP-documented RFC to start one; wrap it in a process chain) |
| S6 | copy the spool / job log to a file or the run log; spawned-job detection | `PostJobAction`, `DetectSpawnedJob` | note | **done (#234)**: `job_log_to_run_log`, `job_log_path`, `spool_path` / `spool_step_number`, `wait_for_child_jobs` (`BAPI_XBP_JOB_CHILDREN_GET`) |
| S7 | Data Archiving, batch input sessions, SAP profile (de)activation, monitor an existing SAP job | the other `Job:SAP:*` types | bridged | **monitor done (#234)**: `operation: monitor` watches an existing job by name/count. **Open**: Data Archiving and batch input sessions run as `steps` of a created job; SAP profile (de)activation has no confirmed XBP call |
| S8 | live validation of `sap_job_trigger_asset` (tier `code`) | | dry run only here | **open**: no SAP system available; the tier stays `code` |

DEFTABLE (XML) SAP jobs keep their parameters in `%%SAPR3-*` AUTOEDIT variables, which the converter does not read yet
(no public sample to check the names against); they stay bridged and the report says to export the folder as JSON.

## Open (still, on 0.10.232)

Nothing open outside the SAP table. Row 13 is answered on templates main:

## Done on templates main, not released (next: 0.10.234)

| # | Answer | Converter change once released |
|---|---|---|
| 13 | **Templates PR #248**: new `resource_gate_resource` (named counters with a capacity, and shared / exclusive locks, in a SQL table: SQLite by default, Postgres for several hosts; leases renewed while the step runs) and an opt-in `resource_gate: {resource_key, counters: {name: qty}, locks: {name: shared\|exclusive}, timeout_seconds}` on `shell_command_asset` and `sql_asset`. Tier `code`: run with SQLite across 4 processes, not on Postgres. Not yet on `ssh_asset`, `spark_submit_asset`, `object_store_copy_asset` or `wait_until_asset` | Quantitative resources (`Quantity > 1`), control resources (shared / exclusive) and jobs with several resources become a `resource_gate` on shell and SQL jobs, with one `ResourceGateResourceComponent` in the project; gate on 0.10.234 |


## Converter follow-ups (the registry already has the piece; not asks)

Found while building this skill; they need converter work here, not registry work:

- **`Notify:ExecutionTime` / `Shout EXECTIME` -> `event_automation` `run_duration` trigger**, and **`Notify:DoesNotStart`
  / `Shout LATESUB` -> `absence` trigger**. Today they are notes (late end already becomes a freshness policy).
- **Event-driven file watchers -> `filesystem_monitor` / `s3_monitor` sensors** as an opt-in alternative to the
  blocking `wait_until_asset` step (one run per file instead of a slot held while waiting).
- **Run-As / agent host -> `ssh_asset`** as an opt-in mode once row 10 is closed.

## Not gaps (checked)

- **Mail and shout on job end**: `event_automation` (`step_error` / `asset_materialized` -> `email` / `log`) covers
  them (template tokens: row 16).
- **Month days AND weekdays**: `cron_schedule` holds the month days and `run_window_only_on` (shell / SQL components)
  the weekdays; components without `run_window_only_on` get a note and a gap row in the generated report.
- **Business-day and last-day rules**: `calendar_condition` (`business_day`, `day_of_month:-n`, `first_business_day`).
