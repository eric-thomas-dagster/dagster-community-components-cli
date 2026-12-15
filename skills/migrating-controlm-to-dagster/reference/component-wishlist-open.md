# Open gaps for the components (handoff, gaps only)

**2026-12-14, first written on `dagster-community-components` 0.10.231, re-checked on 0.10.232; 2026-12-15 re-checked on 0.10.234, 0.10.235 and 0.10.236** (installed from PyPI; the converter's tests run on it, and the converter's floor is `>=0.10.236`).
Found while converting the samples in `tests/fixtures/`. "Run" means seen in a generated project executed by the
tests (stand-ins, no live Control-M); "read" means checked in the component's `component.py` / `schema.json`.
Rows 1-15 come from the converter's gap list; rows 16-22 from running the generated projects. Each row was searched first with `dagster-component search "<words>" --json` (the searches are named) so none is
a component that already exists under another id. Components do not share helpers, so each ask is per component.

Every row is also written per job into the generated `MIGRATION.md` ("Registry gaps hit by this export"),
from the converter's own list, so a real export shows which of these it hits.

## Landed in 0.10.232 (checked against the installed 0.10.232; converter adoption status)

0.10.232 closed every row below except 13. "Adopted" means the converter now writes the new field and the tests run it.
Rows 10 and 21 were "not yet" here; they are adopted on 0.10.234 and moved to the section below, with row 13.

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
| 11 | `sql_asset` `script_variables` | **adopted**: SQLScript `Parameters` become `script_variables` |
| 12 | `shell_command_asset` `succeed_on_output_pattern` | **adopted**: On output pattern -> Set-To-OK becomes `succeed_on_output_pattern` |
| 14 | `shell_command_asset` `run_as_user` | **adopted, opt-in**: `convert --run-as sudo` writes `run_as_user` on shell jobs (sudoers NOPASSWD needed, POSIX only); off by default |
| 15 | `spark_submit_asset` / `sql_asset` dry runs no longer need the master env var / the SQL file | **adopted**: the dry-run test sets no `CTM_SPARK_MASTER` and only the stub fails |
| 16 | `event_automation` `{asset_key}` (and `{partition_key}`) template tokens | **adopted**: `%%JOBNAME` in a mail becomes `{asset_key}`, so a mail defined once in `Defaults` is ONE automation over every job (15 -> 1 in the JSON sample) |
| 17 | `wait_until_asset`'s op is named after its asset | **adopted**: the `_wait_until_` special case is gone |
| 18 | per-component extras (`dagster-community-components[sql-asset]`, `[object-store-copy-asset]`, `[sftp]`) | **adopted**: the generated `pyproject.toml` depends on `dagster-community-components[sql-asset,object-store-copy-asset,sftp]` |
| 19 | `template_vars` `retry_number` / `try_number`, day/hour/week offsets (`{ds:-3d}`), the `template_vars/logical_date` run tag | **adopted**: `%%RUNCOUNT` -> `{try_number}`, `%%RERUN_OCCUR` -> `{retry_number}`, `%%$CALCDATE %%$ODATE ±N` -> `{ds_nodash:±Nd}`, `%%$CALCDATE %%$DATE ±N` -> `{ts:±Nd:%Y%m%d}` |
| 20 | `automation_condition_applicator` `if_not_applied` (`warn` default, `error`) | **adopted**: the applicator is written with `if_not_applied: error`; the rewrite gates now load the project's `definitions.py` |
| 22 | `object_store_copy_asset` `text_mode` / `newline` | **adopted**: ASCII transfers set `text_mode: true` (`newline: lf`; noted for Windows destinations) |

## Landed in 0.10.234 (checked against the installed 0.10.234; adopted)

| # | What landed (field / behaviour) | Converter |
|---|---|---|
| 10 | `ssh_asset` `template_vars`, `run_window*`, `pool`, `dry_run`, `success_exit_codes` (0.10.232) | **adopted, opt-in** (`convert --remote ssh`; default unchanged): a shell job with a Control-M agent host becomes `ssh_asset` on that host as its Run-As login. Connection settings are env var names only (`CTM_SSH_HOST_<HOST>`, `CTM_SSH_USER_<RUNAS>`, `CTM_SSH_KEY_PATH_<RUNAS>`), `known_hosts_check: true`, `timeout_seconds: 86400`, embedded scripts as a heredoc. `template_vars`, `run_window*`, `pool`, `dry_run`, `success_exit_codes` come over from the shell path. `ssh_asset` has no `succeed_on_output_pattern` / `fail_on_output_pattern` / `resource_gate`: a job using them gets the usual dropped-field caveat. Tests: `test_remote_ssh_runs_agent_host_jobs_through_ssh_asset_0_10_234`, `test_ssh_partitions_and_resource_gate_project_runs_0_10_234` (dry run renders the remote command for the partition's ODATE; no SSH server) |
| 13 | `resource_gate_resource` + `resource_gate` on `shell_command_asset` / `sql_asset` (templates PR #248) | **adopted** (on by default where a pool cannot express the resources; `--no-resource-gate` keeps pools only): shell and SQL jobs with `Quantity > 1`, a shared control resource or several resources get `resource_gate: {resource_key: ctm_resource_gate, counters, locks}`, and every shell / SQL job touching a gated resource uses the gate too (so holders exclude each other). One `ResourceGateResourceComponent` in `defs/ctm_resources`. Counter capacity is written as the largest quantity one job asks for and listed in MIGRATION.md ("Resource gate") to set to the Control-M maximum. Holds live in SQLite under `$DAGSTER_HOME` (no URL in YAML). Not on `ssh_asset`, `wait_until_asset`, `object_store_copy_asset`, `spark_submit_asset` or SAP: those keep the pool, with a note and a gap row when they share a gated resource. Tests: `test_resource_gate_for_resources_a_pool_cannot_express_0_10_234`, `test_ssh_partitions_and_resource_gate_project_runs_0_10_234` (a gated shell step and a gated SQL step really run) |
| 21 | `cron_schedule` restricted-day crons with daily partitions (0.10.232): with `partition_type: daily`, a cron like `M H * * 1-5` / `M H 1,15 * *` is accepted and each tick targets the partition window as of that tick | **adopted, opt-in** (`convert --partitions daily`; default unchanged): each scheduled run's schedule gets `partition_type: daily`, `partition_start` (`--partition-start`), `partition_timezone` (the schedule's time zone, replacing `execution_timezone`, which the partitioned path ignores) and `partition_end_offset: 1`, keeping its restricted-day cron. The run's assets get the same partitions, so the partition key is the ODATE. Components without partition fields (`wait_until_asset`, `object_store_copy_asset`) and the bridge stay unpartitioned (noted). Tests: `test_partitions_daily_restricted_day_schedule_0_10_234`, `test_ssh_partitions_and_resource_gate_project_runs_0_10_234` (a Monday 06:00 tick of `0 6 * * 1,2,3,4,5` requests partition `2026-03-02`) |

Rows 23 and 24 were found while adopting these; both landed in 0.10.235 (next section).

## SAP: what the converter uses, and asks for `sap_job_trigger_asset`

The registry has 14 SAP hits (`dagster-component search "sap" --json`). Two fit Control-M SAP job types and the converter
uses them: `sap_job_trigger_asset` (tier `code`: its README says it is not verified against a live SAP system) and
`sap_rfc_resource` (one per Control-M `ConnectionProfile:SAP`). The others move data (`sap_hana_*`, `sap_rfc_ingestion`,
`odata_ingestion`, `sap_cpi_observation_sensor`, `sap_event_mesh_sensor`) and do not run SAP jobs. Field names were
checked against BMC's public `ctm-python-client` and `ctm-vscode-extension` snippets.

Converted (JSON exports): `Job:SAP:R3:CREATE` with one ABAP step (`program_name` / `variant_name`, `target_server`,
`job_class`), `Job:SAP:R3:COPY` with `JobCount: SpecificJob` (`copy_job`), `Job:SAP:BW:ProcessChain` (`process_chain_id`).
Everything else stays on the Control-M bridge, with the reason in the report. Asks, so those convert too:

**Templates PR #234 answers S1 to S7 in `sap_job_trigger_asset`, all opt-in; released in 0.10.234 and adopted by the converter (2026-12-15).** Tier stays `code`: run against a fake XBP client only, not a live SAP system, so the converted jobs are marked "converted with caveats" where they use the new calls. Control-M key names were checked against BMC's public `ctm-python-client` (`src/aapi/job.py`) and `ctm-vscode-extension` snippets. Test: `test_sap_fields_adopted_from_0_10_234` (and the JSON sample's dry run, which now runs `ArchiveSpool` with `job_count_selector` instead of bridging it).

| # | Ask | Control-M | Converter (0.10.234) | Registry status |
|---|---|---|---|---|
| S1 | `job_count` resolved by name at run time (`first_scheduled` / `last_scheduled` / first / last) | R3 COPY `JobCount` other than `SpecificJob` | **adopted**: `FirstScheduled` / `LastScheduled` / `First` / `Last` -> `job_count_selector` (also `Job:SAP:R3:MonitorSapJob` -> `operation: monitor`) | **done (#234)**: `job_count_selector` (`first_scheduled` / `last_scheduled` / `first` / `last`), resolved through `BAPI_XBP_JOB_SELECT` (`job_select_params` overrides) |
| S2 | create a job with several steps, and ExternalCommand / ExternalProgram steps | R3 CREATE `Steps` | **adopted**: several steps or `ExternalCommand` / `ExternalProgram` steps -> `steps` (`ProgramName`, `Parameters`, `TargetHost`, `UserName` -> `sap_user`); one ABAP step keeps `program_name` | **done (#234)**: `steps` (ABAP, `external_command`, `external_program`), `BAPI_XBP_JOB_ADD_EXT_STEP` for the external ones |
| S3 | variant parameters set at run time (`VariantParameters` / `TemporaryVariantParameters`) | R3 CREATE steps | **adopted** for `VariantParameters` (`Range` rows -> `{low, high, sign, option, kind: S}`, `Simple` -> a value); `TemporaryVariantParameters` still bridged (noted) | **done (#234)** for `VariantParameters`: `variant_parameters` through `BAPI_XBP_VARIANT_CHANGE` (SELINFO rows; function and table overridable). **Open**: `TemporaryVariantParameters` (no confirmed XBP call for a temporary variant) |
| S4 | start after an SAP event (`StartCondition: AfterEvent` + parameters), and trigger / watch SAP events | R3 jobs, `Job:SAP:R3:TriggerSapEvent` / `WatchSapEvent` | **adopted**: `StartCondition: AfterEvent` + `AfterEvent` / `AfterEventParameters` -> `start_condition: after_event`, `start_event_id`, `start_event_param`; `EventId` / `Parameter` -> `operation: raise_event` / `watch_event`, `event_id`, `event_param` | **done (#234)**: `start_condition: after_event` (`start_event_id`, `start_event_param`), `operation: raise_event` (`BAPI_XBP_EVENT_RAISE`) and `operation: watch_event` (`BAPI_XBP_BTC_EVTHISTORY_GET`) |
| S5 | BW InfoPackages; restart a process chain from the failed step | `Job:SAP:BW:InfoPackage`, `RerunOption` | **adopted** for `RerunOption: RestartFromFailiurePoint` -> `restart_failed_chain_attempts: 1`; InfoPackage still bridged | **restart done (#234)**: `restart_failed_chain_attempts` (`RSPC_API_CHAIN_RESTART`). **Open**: InfoPackages (no SAP-documented RFC to start one; wrap it in a process chain) |
| S6 | copy the spool / job log to a file or the run log; spawned-job detection | `PostJobAction`, `DetectSpawnedJob` | **adopted**: `JobLog` CopyToOutput -> `job_log_to_run_log`, CopyToFile -> `job_log_path`; `Spool` CopyToFile -> `spool_path`; `DetectSpawnedJob.DetectAndCreate` -> `wait_for_child_jobs` (children are waited for, not created as assets). Spool CopyToOutput, SpoolSaveToPDF, SpoolListRecipient: noted | **done (#234)**: `job_log_to_run_log`, `job_log_path`, `spool_path` / `spool_step_number`, `wait_for_child_jobs` (`BAPI_XBP_JOB_CHILDREN_GET`) |
| S7 | Data Archiving, batch input sessions, SAP profile (de)activation, monitor an existing SAP job | the other `Job:SAP:*` types | monitor **adopted** (`Job:SAP:R3:MonitorSapJob`); Data Archiving, batch input sessions, SAP profile jobs still bridged (no Control-M sample of them as `steps`) | **monitor done (#234)**: `operation: monitor` watches an existing job by name/count. **Open**: Data Archiving and batch input sessions run as `steps` of a created job; SAP profile (de)activation has no confirmed XBP call |
| S8 | live validation of `sap_job_trigger_asset` (tier `code`) | | dry run only here | **open**: no SAP system available; the tier stays `code` |

DEFTABLE (XML) SAP jobs keep their parameters in `%%SAPR3-*` AUTOEDIT variables, which the converter does not read yet
(no public sample to check the names against); they stay bridged and the report says to export the folder as JSON.

## Landed in 0.10.235 (templates #265; checked against the installed 0.10.235; adopted)

| # | Asked (found adopting 0.10.234) | What landed | Converter |
|---|---|---|---|
| 23 | `sap_job_trigger_asset` `schema.json` had no `job_count_selector` or `steps` (only in `component.py`) | `schema.json` lists both | **confirmed**: the regenerated `registry_fields.json` gets both from `schema.json`. `tools/snapshot_registry_fields.py` keeps its pydantic-model fallback as a guard against the next schema/model drift (it adds nothing on 0.10.235 for these components except `ShellCommandAssetComponent.automation_condition`) |
| 24 | a numeric `job_count` reached the model as an int (Dagster's native Jinja) and failed `Optional[str]` | `job_count` accepts an int and pads it to 8 digits | **adopted**: the quoted `"'12345678'"` workaround is gone; `job_count` is written as plain text. Tests: `test_sap_fields_adopted_from_0_10_234` (asserts `job_count: "123"`), `test_ssh_partitions_and_resource_gate_project_runs_0_10_234` (the project with that MonitorSapJob loads in `dg check defs` and its dry run passes) |
| 25 | no `resource_gate` on `ssh_asset`, `spark_submit_asset`, `object_store_copy_asset`, `wait_until_asset` | the same opt-in `resource_gate` on all four | **adopted**: every gate-capable job type (shell, SQL, `--remote ssh`, file watchers, file transfers, Spark) takes its resources from the gate when one of them needs it; the pool fallback and gap row then remained only for SAP jobs (row 26, closed in 0.10.236). Tests: `test_resource_gate_for_resources_a_pool_cannot_express_0_10_234` (file watcher gated, SAP keeps the pool), `test_remote_ssh_runs_agent_host_jobs_through_ssh_asset_0_10_234` (ssh job gated), `test_resource_gate_on_transfer_and_spark_jobs_0_10_235`, `test_ssh_partitions_and_resource_gate_project_runs_0_10_234` (gated ssh and watcher steps load and dry-run; gated shell and SQL steps really run) |

## Landed in 0.10.236 (templates #273; checked against the installed 0.10.236; adopted)

| # | Asked (found adopting 0.10.235) | What landed | Converter |
|---|---|---|---|
| 26 | no `resource_gate` on `sap_job_trigger_asset` (row 25 covered the four other step components): an SAP job sharing a gated Control-M resource kept a pool slot and did not wait for the gate's holders | the same opt-in `resource_gate` (`resource_key` default `resource_gate`, `counters`, `locks`, `timeout_seconds`), held from before the first RFC call until the SAP job ends; unset means none. Confirmed in the 0.10.236 wheel's `schema.json` and in the regenerated `registry_fields.json` | **adopted in this PR**: an SAP job exported as Automation API JSON is gate-capable like shell / SQL / ssh / watcher / transfer / Spark jobs, so when it needs the gate (Quantity > 1, a shared lock, several resources) or touches a gated resource it gets `resource_gate: {resource_key: ctm_resource_gate, counters, locks}` instead of a pool, and the SAP gap row is gone. An SAP job that falls back to the bridge (e.g. S3 temporary variants) holds nothing in Dagster: Control-M enforces its resources, and the job's note says gated Dagster jobs do not wait for it. `--no-resource-gate` still keeps pools only. Tests: `test_resource_gate_for_resources_a_pool_cannot_express_0_10_234` (R3 COPY gated, bridged CREATE noted, pools with `--no-resource-gate`), `test_ssh_partitions_and_resource_gate_project_runs_0_10_234` (the project with the gated `sap_job_trigger_asset` loads in `dg check defs` and its dry run passes) |

## Open (still, on 0.10.236)

Outside the SAP table (S3 temporary variants, S5 InfoPackages, S7 archiving / batch input / profiles, S8 live
validation):

| # | Component | Gap | Effect on a Control-M migration today | Ask |
|---|---|---|---|---|
| - | | none: row 26 landed in 0.10.236 (above) | | |


## Converter follow-ups (the registry already has the piece; not asks)

Found while building this skill; they need converter work here, not registry work:

- **`Notify:ExecutionTime` / `Shout EXECTIME` -> `event_automation` `run_duration` trigger**, and **`Notify:DoesNotStart`
  / `Shout LATESUB` -> `absence` trigger**. Today they are notes (late end already becomes a freshness policy).
- **Event-driven file watchers -> `filesystem_monitor` / `s3_monitor` sensors** as an opt-in alternative to the
  blocking `wait_until_asset` step (one run per file instead of a slot held while waiting).
- ~~**Run-As / agent host -> `ssh_asset`** as an opt-in mode once row 10 is closed.~~ Done: `convert --remote ssh` (row 10).

## Not gaps (checked)

- **Mail and shout on job end**: `event_automation` (`step_error` / `asset_materialized` -> `email` / `log`) covers
  them (template tokens: row 16).
- **Month days AND weekdays**: `cron_schedule` holds the month days and `run_window_only_on` (shell / SQL components)
  the weekdays; components without `run_window_only_on` get a note and a gap row in the generated report.
- **Business-day and last-day rules**: `calendar_condition` (`business_day`, `day_of_month:-n`, `first_business_day`).
