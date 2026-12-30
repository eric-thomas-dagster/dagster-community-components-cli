# Control-M to Dagster mapping

What each Control-M construct becomes, with the component from Eric's component library and the fields to set. Class: **MECH** = a component with the same effect; **JUDG** = confirm or adjust; **REDESIGN** = needs a design decision; **NONE** = no translation, stub or bridge. JSON keys are Automation API names; XML names are DEFTABLE attributes (documented names, check them against the user's export).

Check every field against the component's schema (`dagster-component schema <id> --format json` or `dg list components --json`) before writing it.

## Contents

- [Component class names](#component-class-names)
- [Job types](#job-types)
- [SAP jobs](#sap-jobs)
- [Application plug-ins](#application-plug-ins)
- [Order: flow and conditions](#order-flow-and-conditions)
- [Resources, reruns and hosts](#resources-reruns-and-hosts)
- [On-Do actions and notifications](#on-do-actions-and-notifications)
- [Connection profiles](#connection-profiles)
- [Scheduling and variables](#scheduling-and-variables)

## Component class names

`defs.yaml` uses `type: dagster_community_components.<Class>`:

| id | Class | Used for |
|---|---|---|
| `shell_command_asset` | `ShellCommandAssetComponent` | Command, Script, EmbeddedScript, HDFS commands, stubs |
| `wait_until_asset` | `WaitUntilAssetComponent` | file watchers, FromTime gates |
| `sql_asset` | `SqlAssetComponent` | Database jobs |
| `object_store_copy_asset` | `ObjectStoreCopyAssetComponent` | FileTransfer |
| `spark_submit_asset` | `SparkSubmitAssetComponent` | Hadoop Spark jobs |
| `sap_job_trigger_asset` | `SapJobTriggerAssetComponent` | SAP R3 and BW jobs |
| `sap_rfc_resource` | `SapRFCResourceComponent` | one per SAP connection profile |
| `ssh_asset` | `SSHAssetComponent` | a job that must run on its agent host |
| `controlm_integration` | `ControlMIntegrationComponent` | the bridge for plug-in jobs (tier 2) |
| `deferred_external_job` | `DeferredExternalJobComponent` | Databricks, dbt Cloud, Snowflake, Kubernetes, Step Functions, Glue, AWS Batch, BigQuery, Redshift plug-in jobs ([plug-ins](#application-plug-ins)) |
| `task_graph_job` | `TaskGraphJobComponent` | a folder of housekeeping ops, when the user wants no assets |
| `cron_schedule` | `CronScheduleComponent` | When rules, cyclic jobs |
| `interval_schedule` | `IntervalScheduleComponent` | cyclic jobs with a plain interval |
| `asset_job` | `AssetJobComponent` | a job over assets, for a sensor or schedule to target |
| `filesystem_monitor` | `FilesystemMonitorSensorComponent` | a file that starts a folder |
| `sftp_monitor`, `s3_monitor` | `SftpMonitorSensorComponent`, `S3MonitorSensorComponent` | the same, for a file on SFTP or S3 |
| `service_login_resource`, `ssh_resource` | `ServiceLoginResourceComponent`, `SSHResourceComponent` | shared connections (`resource_key`) for the bridge and `ssh_asset` |
| `external_asset_catalog` | `ExternalAssetCatalogComponent` | conditions nothing in the export adds |
| `automation_condition_applicator` | `AutomationConditionApplicatorComponent` | jobs that wait for another folder, an external condition or a non-scheduled job |
| `event_automation` | `EventAutomationComponent` | On-Do mail, force job, add condition on NOTOK |
| `resource_gate_resource` | `ResourceGateResourceComponent` | quantities above 1, shared locks, several resources |

## Job types

Every job keeps: `asset_name` / `asset_key` = `<folder_id>__<job>`, `group_name`, `kinds: [controlm]`, `description: "[Control-M: <FOLDER>/<job>, <type>]"`, `dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'` where the component has it.

| Control-M (JSON / XML) | Dagster | Class | Notes |
|---|---|---|---|
| `Job:Command` `Command` / `TASKTYPE="Command"` `CMDLINE` | `shell_command_asset` `command` | MECH | bash on the code location |
| `Job:Script` `FilePath` + `FileName` + `Arguments` / `TASKTYPE="Job"` `MEMLIB` + `MEMNAME` + `%%PARMn` | `shell_command_asset` `command: <FilePath>/<FileName> <args>` | MECH | the script must exist on the code location (copy it into the project or mount it); if it can only run on the agent, `ssh_asset` |
| `Job:EmbeddedScript` `Script`, `FileName` / in-stream script | `shell_command_asset` `script` + `interpreter` from the shebang, else the file extension (`.ksh` ksh, `.ps1` pwsh, `.pl` perl, `.cmd`/`.bat` cmd, `.py` python), else bash | MECH | JSON escapes newlines as `\n`: restore real lines |
| `PreCommand` / `PostCommand` | prepend / append to the same `command` with `&&` / `;` as the status rule requires | JUDG | |
| `Job:FileWatcher:Create` `Path`, `SearchInterval`, `TimeLimit`, `MinimumSize`, `MinimalAge`, `MaximalAge` | `wait_until_asset` `condition: file_exists`, `file_pattern`, `poll_seconds` (`SearchInterval`; none: 60), `timeout_seconds` (TimeLimit minutes x 60; none: 86400), `minimum_size` (bytes: `1KB` = 1024, `1MB` = 1048576), `min_age_seconds`, `max_age_seconds` (`3Min` 180, `2H` 7200, `1D` 86400, `1Y2M3D4H5Min` adds up with Y = 365 d, M = 30 d; a bare number is minutes) | MECH | dated paths: `template_vars: true` and tokens; `StartTime` / `StopTime` not enforced (declare); the job's FromTime / ToTime is `run_window` on the watcher |
| watched path on the agent's disk, not the code location's | mount the path on the code location; or `condition: sftp_file_exists` (`sftp_path`, `sftp_host_env_var`, `sftp_username_env_var`, `sftp_private_key_env_var`) against the agent host; `s3_key_exists` / `gcs_object_exists` when the file lands in a bucket | JUDG | a path that exists only on the agent makes the watcher time out: check it before you call it MECH |
| `Job:FileWatcher:Delete` | `wait_until_asset` `condition: shell_exit_zero`, `command: "! ls <path>"` | MECH | |
| `ctmfw <path> CREATE\|DELETE ...` in a command line | as above | JUDG | read the path and mode; check size, interval and iteration arguments by hand |
| `Job:Database:SQLScript` `SQLScript`, `ConnectionProfile`, `Autocommit`, `OutputSQLOutput`, `Parameters` | `sql_asset` `sql_file`, `connection_string_env_var: CTM_CONN_<PROFILE>` (or `resource_key` of a shared database resource), `split_statements: true`, `autocommit`, `fetch_last_statement_rows`, `script_variables` (`Parameters`; values may hold `{ds_nodash}`-style tokens) | MECH | the SQL file must be on the code location. `template_vars` renders the SQL text, not the `sql_file` path: a dated script path (`/sql/load_%%$ODATE.sql`) means inlining the file as `sql`, or a stub |
| ... an Oracle script written for SQL*Plus (`SET ...`, `WHENEVER`, `SPOOL`, `EXEC`, a line with only `/`) | inline what the database itself runs as `sql` (the `BEGIN ... END;` block with `split_statements: false`; `EXEC p` is `BEGIN p; END;`) and drop the SQL*Plus lines; or keep the file and run `sqlplus` with `shell_command_asset` | JUDG | the driver does not know SQL*Plus commands |
| `Job:Database:EmbeddedQuery` `Query` | `sql_asset` `sql` | MECH | |
| `Job:Database:StoredProcedure` `SPName`, `Parameters` | `sql_asset` `sql: CALL <proc>(...)` with the parameters written in (named where the database allows) | JUDG | CALL syntax and OUT parameters differ per database: declare and test |
| `Job:FileTransfer` `ConnectionProfileSrc` / `Dest`, `FileTransfers[{Src, Dest, TransferOption, TransferType}]` | `object_store_copy_asset` `source_url`, `dest_url` (`sftp://host/path`, `ftp://...`, `s3://bucket/key`, `gs://...`, `az://container/path`, local path), `dest_storage_options: {port: 22}`, `dest_storage_options_env_vars: {username: CTM_CP_<P>_USER, password: CTM_CP_<P>_PASSWORD}` (and `source_*` likewise), `sftp_known_hosts: system` | JUDG | one asset per transfer entry (`<folder_id>__<job>_<n>`, chained by deps in entry order); rules below. A path without a leading `/` is relative to the login folder: keep it so (`sftp://host/reports/x.csv` is the root: ask for the login folder) |
| `TransferOption: DestToSrc` | swap: the `Dest` side and profile become `source_url`, the `Src` side `dest_url` | MECH | |
| `Src` with `*` / `?` | `source_url` = the directory, `wildcard` = the file pattern, `dest_url` = the destination directory | MECH | |
| `TransferOption: SrcToDestFileWatcher` / `DestToSrcFileWatcher` (wait for the file, then copy) | a `wait_until_asset` before the copy (`sftp_file_exists`, `s3_key_exists`, `file_exists`; its interval, size and time limit), and the copy depends on it | MECH |
| `IfExist` / `%%FTP-IF_EXIST1`: the destination already exists | overwrite: the default; fail: `overwrite: false`; append or skip: not available, decision-record line | JUDG |
| a new name at the destination (`%%FTP-NEWNAME1`) | written in `dest_url` | MECH |
| `TransferType: Ascii` | `text_mode: true`, `newline: lf` (`crlf` for a Windows destination) | MECH | Control-M converts to the destination's convention |
| `PreCommandSrc` / `PostCommandDest` ... (a string, or `{action, arg1, arg2}` joined by spaces) | `pre_command` / `post_command` (several joined with `&&`) | JUDG | they run on the code location, not on the remote host: declare unless that side is local |
| source deleted, renamed or archived after the transfer (a post command such as `rm`, `mv`) | `after_transfer: delete` / `rename` (+ `after_transfer_suffix`) / `archive` (+ `archive_url`) instead of a post command | JUDG | runs only after every file copied. A command you keep as `post_command` runs again on a retry: write `rm -f`, not `rm` |
| a transfer that only makes a directory (`mkdir` and nothing to copy) | `object_store_copy_asset` `operation: create_directory`, `dest_url` | MECH | |
| `Job:Hadoop:Spark:Python` / `:ScalaJava` `SparkScript` / `ProgramJar`, `Arguments`, `MainClass`, `PreCommands`, `PostCommands` | `spark_submit_asset` `application`, `application_args`, `class_name`, `master_env_var: CTM_SPARK_MASTER`, `pre_commands`, `post_commands` (each `{<op>: <arg>}` entry is `hdfs dfs -<op> <arg>`) | JUDG | `FailJobOnCommandFailure: false`: here a failing pre / post command fails the step (declare); needs the Hadoop client and `HADOOP_CONF_DIR` on the code location |
| `Job:Hadoop:HDFSCommands` `Commands` | `shell_command_asset` `command: hdfs dfs -<cmd> <args>` | MECH | |
| `Job:Dummy`, `TASKTYPE="Dummy"`, `RunAsDummy: true` | none; the jobs after it depend on the jobs before it | MECH | header line `removed: Dummy` |
| `Job:SAP:*` | `sap_job_trigger_asset` | JUDG | see [SAP jobs](#sap-jobs) |
| Any other `Job:*`, `APPL_TYPE` other than OS | the component in [Application plug-ins](#application-plug-ins); none fits: the `controlm_integration` bridge, or a loud stub | JUDG / NONE | |

## SAP jobs

One `sap_rfc_resource` per SAP connection profile; every SAP asset sets `sap_rfc_resource_key` to it and `asset_key: <folder_id>__<job>`. Needs `pyrfc` and the SAP NW RFC SDK on the code location; the component is tier `code` (not verified against a live SAP system), so every SAP job is JUDG and gets a dry run before staging. Only Automation API JSON carries the fields: DEFTABLE SAP jobs keep them in `%%SAPR3-*` AUTOEDIT variables, so ask for that folder as JSON, else bridge it.

| Control-M | `sap_job_trigger_asset` |
|---|---|
| `Job:SAP:R3:CREATE`, one ABAP step | `job_name` (`SapJobName`, else the job name), `program_name`, `variant_name`, `target_server` (`Target`), `job_class` (first letter of `JobClass`) |
| ... several steps, or `ExternalCommand` / `ExternalProgram` steps | `steps: [{type: abap, program, variant, variant_parameters, sap_user, language}, {type: external_command, command, parameters, operating_system, target_host}, {type: external_program, program, parameters, target_host}]` |
| `VariantParameters` (needs a `VariantName`) | `variant_parameters: {<Name>: <Value>}` for `Simple`; `{<Name>: {low, high, sign (default I), option (default EQ), kind: S}}` for `Range` |
| `StartCondition: AfterEvent`, `AfterEvent`, `AfterEventParameters` (CREATE, COPY) | `start_condition: after_event`, `start_event_id`, `start_event_param`; any other non-immediate StartCondition: bridge |
| `PostJobAction` `JobLog: CopyToOutput` / `CopyToFile` + `JobLogFile`; `Spool: CopyToFile` + `SpoolFile` | `job_log_to_run_log: true` / `job_log_path`; `spool_path` (files are written on the code location). `Spool: CopyToOutput`, `SpoolSaveToPDF`, `SpoolListRecipient`, `JobCompletionStatusWillDependOnApplicationStatus`: decision-record lines |
| `DetectSpawnedJob` `DetectAndCreate` | `wait_for_child_jobs: true` (children are waited for, not made assets) |
| step print / archive settings, step `UserName` | not set (SAP uses the user's defaults; an ABAP step runs as the RFC user): header line |
| `Job:SAP:R3:COPY` `SapJobName`, `JobCount: SpecificJob` + `JobCountSpecificName`, `NewJobName` | `copy_job: true`, `job_name`, `job_count`, `copy_target_job_name`; `CopyFromStep` other than 1: bridge (the component copies the whole job) |
| `JobCount: FirstScheduled` / `LastScheduled` / `First` / `Last` | `job_count_selector: first_scheduled` / `last_scheduled` / `first` / `last` |
| `Job:SAP:R3:MonitorSapJob` | `operation: monitor`, `job_name`, `job_count` or `job_count_selector` |
| `Job:SAP:R3:TriggerSapEvent` / `WatchSapEvent` `EventId`, `Parameter` | `operation: raise_event` / `watch_event`, `event_id`, `event_param` |
| `Job:SAP:BW:ProcessChain` `Id`, `RerunOption: RestartFromFailiurePoint` | `target_type: process_chain`, `process_chain_id`, `restart_failed_chain_attempts: 1` (a Dagster retry still restarts the chain from the start) |
| `TemporaryVariantParameters`, `Job:SAP:BW:InfoPackage`, Data Archiving, batch input, SAP profile jobs | no confirmed XBP call: bridge, `bridged (<reason>)` |
| `ConnectionProfile:SAP` | see [Connection profiles](#connection-profiles); SNC: `snc_lib`, `snc_partnername`, `snc_myname`, `snc_qop` from `SecuredNetworkConnection` |

## Application plug-ins

Search first (`dagster-component search "<vendor> <action>" --json`) and read the schema; prefer the general component. These exist in 0.10.325:

| Control-M plug-in | Component |
|---|---|
| Databricks, dbt Cloud, Snowflake, Kubernetes job, AWS Step Functions, AWS Glue, AWS Batch, BigQuery, Redshift Data | `deferred_external_job` `backend: databricks \| dbt_cloud \| snowflake \| kubernetes_job \| step_functions \| glue_job \| aws_batch \| bigquery \| redshift_data` (starts the job, a sensor polls it; no run slot held) |
| Informatica (PowerCenter / IDMC) | `informatica_powercenter_workspace` (`InformaticaPowerCenterWorkspaceComponent`) / `informatica_workspace` (`InformaticaWorkspaceComponent`) |
| Azure Data Factory | `azure_data_factory` (`AzureDataFactoryComponent`) |
| Azure Blob, S3, GCS copies written as an application plug-in | `object_store_copy_asset`, as for `Job:FileTransfer`; a delete or create-container action: `shell_command_asset` with the cloud's CLI |
| Google Dataflow | `google_dataflow` (`GoogleDataflowComponent`), or `shell_command_asset` with `gcloud dataflow jobs run` |
| a plug-in that only calls an HTTP API (Logic Apps, Azure Pipelines, webhooks) | search for the vendor first; none: `shell_command_asset` with `curl --fail`, polling until the job ends, credentials from the environment |
| ServiceNow ticket | `servicenow_record_upsert`; opened when a job fails: `event_automation` `webhook` |
| SSIS | `ssis_workspace` (`SsisWorkspaceComponent`) |
| AWS Lambda | `lambda_invoke_asset` (`LambdaInvokeAssetComponent`) |
| Azure Batch | `azure_batch_task_asset` (`AzureBatchTaskAssetComponent`) |
| Airflow | `airflow_trigger_job` (`AirflowTriggerJobComponent`) |
| BusinessObjects, Application Integrator types, anything not found | the `controlm_integration` bridge |

Each of these takes its credentials by env var name or a shared connection `resource_key`, never a value. A component that runs the work in another tool still gets the header line, `kinds`, deps and the decision-record line `plug-ins: preserved (<component>)`.

**The bridge** (`controlm_integration`, tier 2): `jobs: [{job_name, asset_name, description, folder, application, sub_application, host, ctm_server, run_as, deps}]`, `endpoint`, `controlm_user_env: CTM_AAPI_USER`, `controlm_password_env: CTM_AAPI_PASSWORD` (or `resource_key` of a `service_login_resource`), `demo_mode: '{{ env.CTM_DRY_RUN == ''1'' }}'`, `verify_ssl: true`, `odate_format: "%Y%m%d"`, `max_retries: 0` (the default 2 would order the job again after a failure; use the job's own limit when it has a rerun action). `folder` is the whole path (`<folder>/<subfolder>`) for a job in a sub-folder, or jobs with the same name cannot be told apart. `ctm_server` is the folder's `ControlmServer` (sent as the order's `ctm`; none in the export: a finding, the job stays a stub until the user names it); `host` is the agent, metadata only. `partition_type: none` orders with the run's logical date as ODATE; in a daily-partitioned folder use `partition_type: daily` so the partition date is the ODATE. A bridged job holds no Dagster pool or gate: Control-M enforces its resources, and gated Dagster jobs do not wait for it (declare). Mark it `bridged` and plan the port.

## Order: flow and conditions

| Control-M | Dagster | Class |
|---|---|---|
| `Flow` `Sequence: [A, B, C]` | `deps`: B on A, C on B | MECH |
| `WaitForEvents` / `INCOND` for a condition a job in the same folder adds (`AddEvents`, `OUTCOND SIGN="+"`, `Event:Add` in an OK `If`) | `deps` on the adding job's asset | MECH |
| the same, added in another folder of the export | `deps` on that asset, plus an `automation_condition_applicator` rule on the waiting job: `cron_and_all_deps_updated: <the waiting job's order time>` with `cron_timezone`: runs once when the tick has passed **and** every dependency has updated since the job's last run, in either order. (Do not use `cron:` here: it only counts updates after the tick, so an upstream that finished before the job's FromTime is missed and the job never runs.) | JUDG |
| ... on the same order date (`ODAT`, the default) | add `updates_reset_cron: "<New Day as a cron>"` to the rule: only updates since New Day count, and an order time still waiting at New Day is dropped, as when the job leaves Active Jobs. When it must not be set: [scheduling.md](scheduling.md#waiting-jobs-and-new-day) | JUDG |
| a condition nothing in the export adds | `external_asset_catalog` asset `ctm_condition/<name>` (`description`: who must report it), `deps` on it, and the same rule. Whoever adds the condition today reports it with `POST http://<webserver>/report_asset_materialization/ctm_condition/<name>` (Dagster+: with a token header): put that call in the cutover plan | JUDG |
| waiting job not scheduled at all (Confirm aside) | rule `preset: eager` | JUDG |
| a Flow or conditions that form a **loop** (C adds a condition A waits for; a Dummy or an operator adds it the first time): a chain that repeats all day | an asset graph cannot loop, and Dagster refuses to load one. Drop the edge that closes the loop (the wait of the job the Dummy starts), keep A -> B -> C as `deps`, and put the whole chain in **one** schedule at the jobs' cyclic interval with `if_running: skip`: one run is one lap. Header line for the dropped edge; declare that a new lap starts on the interval, not when the last one ends | JUDG |
| all in-conditions OR (`"OR"` in `Events`, `AND_OR="O"`) | rule `any_deps_updated_since_cron: <order time>` (or `preset: any_of_updated` when unscheduled) | JUDG |
| mixed `(A AND B) OR C` | AND; declare `OR conditions: not preserved` | JUDG |
| `OrderDate` other than ODAT (`PreviousOrderDate`, `AnyDate`, `PREV`, `****`) | keep the `deps` for lineage and add `ignore_selection: 'key:"<that asset>"'` to the rule; declare `condition dates: not preserved` | JUDG |
| condition added only on NOTOK (`If NOTOK` -> `Event:Add` / `DOCOND`) | `event_automation` `when: [{type: step_error, asset_keys: [<adder>], only_final_failures: true, skip_past_events: true}]`, `then: [{type: materialize, asset_keys: [<waiter>, <every job after the waiter>]}]` | JUDG |
| `DeleteEvents` / `OUTCOND SIGN="-"` | nothing (a materialization is not consumed); header line | MECH |
| a condition several jobs add (Control-M needs any one) | `deps` on every adder: Dagster waits for all; when they are the waiter's only deps, the rule's `any_deps_updated_since_cron` keeps "any one"; else declare `OR conditions: not preserved` | JUDG |
| condition added on any end (`If ANY` -> `Event:Add`, or both an OK and a NOTOK action that add it) | the OK half is ordinary `deps` in the same schedule; the NOTOK half is an `event_automation` `step_error` on the adder -> `materialize` with the waiter and everything after it (in the failed run they are skipped, so nothing runs twice). Do not use `preset: all_upstream_done` for this: it is evaluated on its own clock, not the run's | JUDG |
| a Dummy with no predecessor that only adds conditions | no asset; its waiters lose that wait and start by their own schedule or rule (header line) | MECH |
| folder-level `WaitForEvents` / `AddEvents` | the waits go on the folder's first jobs (no Flow predecessor, no own waits), the adds on its last jobs | MECH |
| `Flow` naming `<OTHER_FOLDER>:<job>` | cross-folder dep: `deps` plus the rule above | JUDG |
| a file that starts a folder (an external watcher, not a job) | `filesystem_monitor` (local or mounted path), `sftp_monitor`, `s3_monitor`, with `job_name` of an `asset_job` over the folder's assets, `default_status: STOPPED` | JUDG |

A rule's `selection` names assets as `key:"<asset>"` joined with ` or `. Rules live in `defs/ctm_conditions/defs.yaml` with `if_not_applied: error`; the external conditions in the same file. A job driven by a rule is **not** in the folder's `cron_schedule`.

## Resources, reruns and hosts

| Control-M | Dagster | Class |
|---|---|---|
| `Resource:Semaphore` / `Resource:Pool` `Quantity: 1`, `QUANTITATIVE QUANT="1"` | `pool: ctm_<name>`; limit = the resource's maximum: `dagster instance concurrency set ctm_<name> <max>` | MECH |
| `Resource:Mutex` / `Resource:Lock` `MutexType: Exclusive`, `CONTROL TYPE="E"` | `pool: ctm_lock_<name>`, limit 1 | MECH |
| quantity above 1, shared control (`TYPE="S"`), several resources on one job | `resource_gate: {resource_key: ctm_resource_gate, counters: {<NAME>: <qty>}, locks: {<NAME>: shared\|exclusive}}` on the job, and one `resource_gate_resource` (`resource_key: ctm_resource_gate`, `counters: {<NAME>: <capacity>}`) in `defs/ctm_resources/`; every job touching that resource uses the gate, not a pool | JUDG |
| gate capacity and storage | capacity = the resource's Control-M maximum (`ctm run resources::get`; unknown: the largest quantity one job asks for, as a finding). Holds live in SQLite under `$DAGSTER_HOME` by default: fine on one host; when runs execute in separate containers or hosts set `database_url_env_var: CTM_GATE_DB_URL` (Postgres / MySQL) | JUDG |
| components with `resource_gate` | `shell_command_asset`, `sql_asset`, `ssh_asset`, `wait_until_asset`, `object_store_copy_asset`, `spark_submit_asset`, `sap_job_trigger_asset`; not the bridge | - |
| a rerun action: `If NOTOK` -> `Action:Rerun`, `DOACTION ACTION="RERUN"`, with the limit `RerunLimit` `Times` / `MAXRERUN` | `retry_policy_max_retries: <limit>` (the limit counts reruns, not the first run), `retry_policy_delay_seconds: <the rerun interval in seconds>` (`Every` + `Units`; XML `INTERVAL`: `00010M` = 10 minutes, `00002H` = 2 hours). `Action:Rerun` and no limit (or 0): Control-M does not rerun; no retries | MECH |
| **a rerun limit and no rerun action** (the common case in real exports) | no retries: the limit only caps reruns that an action asks for, so a failed job stays failed. Decision-record line `reruns: preserved (limit <n>, no rerun action: Control-M does not rerun by itself)`, and ask whether the team wants retries now | MECH |
| one quantitative resource, quantity above 1, and no gate wanted | `pool: ctm_<name>` with limit = maximum / quantity (exact only when every user takes the same quantity): declare | JUDG |
| folder-level resources | on every job of the folder | MECH |
| `OnFail: Keep`, `ONFAIL="K"` / `"WAIT"` (a failed job keeps its resource until it is rerun OK) | not preserved: pools and gates release when the step ends, whatever its outcome (`R`, release, is the default and matches): decision-record line | JUDG |
| `Host`, `NODEID` | runs on the code location (declare), or `ssh_asset` (`host_env_var: CTM_SSH_HOST_<HOST>`, `username_env_var: CTM_SSH_USER_<RUNAS>`, `private_key_path_env_var: CTM_SSH_KEY_PATH_<RUNAS>`, `known_hosts_check: true`, `commands`) | JUDG |
| `RunAs`, `RUN_AS` | `run_as_user: <user>` on `shell_command_asset` (sudo, POSIX; sudoers NOPASSWD), or declare | JUDG |
| `ssh_asset` for an agent host | `ssh_asset` also takes `resource_key` (an `ssh_resource`), `template_vars`, `run_window`, `pool`, `resource_gate`, `success_exit_codes`, `timeout_seconds: 86400`; an embedded script goes in `commands` as a heredoc. It has no `fail_on_output_pattern` / `succeed_on_output_pattern`: a job with output rules keeps `shell_command_asset`, or declare | JUDG |
| `Priority`, `Critical`, `DaysKeepActive`, `Description`-only fields | dropped with a header line (Description goes in `description`) | NONE |

## On-Do actions and notifications

Shared mail settings for `event_automation` email actions: `smtp_host_env_var: SMTP_HOST`, `smtp_port_env_var: SMTP_PORT`, `smtp_user_env_var: SMTP_USER`, `smtp_password_env_var: SMTP_PASSWORD`, `from_addr`. A mail server without a login: leave the user and password names out (with names that are not set, the mail is skipped with a warning). Every `step_error` trigger gets `skip_past_events: true`. Event automations live in `defs/ctm_actions/defs.yaml`, `default_status: STOPPED`; each becomes a sensor named `<name>__<trigger type>_<n>` (`fin_mail_on_notok__step_error_0`). One automation may cover several jobs with the same action: list their assets in `asset_keys`, which matches whatever op name a component uses.

| Control-M | Dagster | Class |
|---|---|---|
| `If CompletionStatus NOTOK` -> `Mail` / `ON CODE="NOTOK"` + `DOMAIL` | `event_automation` `when: [{type: step_error, asset_keys: [<asset>, ...], only_final_failures: true, skip_past_events: true}]`, `then: [{type: email, ..., to: [...], subject_template: "{asset_key} failed on {timestamp@America/New_York:%Y-%m-%d}", body_template: "Run {run_id}: {url}"}]` | MECH |
| the same on a job with a rerun action | `only_final_failures: true` mails once, after the last retry; Control-M runs the On-Do actions after every run that ends NOTOK. There is no setting for a mail per attempt (Dagster stores an attempt it will retry as a retry, not a failure): declare it | JUDG |
| `If CompletionStatus OK` -> `Mail` | `when: [{type: asset_materialized, asset_keys: [<asset>]}]` -> `email` | MECH |
| `If CompletionStatus ANY` -> an action | `when` with both triggers (`step_error` and `asset_materialized`; triggers are OR) | MECH |
| mail details | `To` and `CC` both in `to`; `AttachOutput`: not attached (the body links the run: declare); no `Subject`: `"{asset_key} ended NOTOK"`; `from_addr: "{{ env.CTM_MAIL_FROM }}"`; `%%JOBNAME` -> `{asset_key}`, `%%NODEID` -> the host, written in. Dates: `{timestamp@<zone>:%Y-%m-%d}` (when the sensor looked, seconds after the job ended) always has a value; `{logical_date}` is the run's date but is **empty** for a run started by hand or by an automation rule, so use it only for scheduled or partitioned jobs. `{timestamp}` alone is epoch seconds. The other placeholders are `{run_id}`, `{url}`, `{message}`, `{status}`, `{job_name}`, `{partition_key}` | MECH |
| `If <exit code>` -> `Mail` / `ON CODE="COMPSTAT=n"` + `DOMAIL` | the same `step_error` with `exception_pattern: 'exited <n>\b'` (`shell_command_asset`'s error says `exited <n>`). An exit code the job counts as OK raises no error: no mail | MECH |
| `If <exit code>` -> `Action:SetToOK` / `ON CODE="COMPSTAT=n"` + `DOACTION ACTION="OK"` | `success_exit_codes: [n]` | MECH |
| `If NOTOK` -> `Action:SetToOK` | `continue_on_failure: true` + `failure_check: warn` | MECH |
| ... and a NOTOK mail (or other action) on the same job | the step no longer fails, so `step_error` never fires: `when: [{type: asset_check_failed, asset_keys: [<asset>], skip_past_events: true}]` | MECH |
| `If:Output` / `ON CODE="<pattern>"` -> `SetToNotOK` | `fail_on_output_pattern: <regex>` (Control-M `*` becomes `.*`) | JUDG |
| `If:Output` -> `SetToOK` | `succeed_on_output_pattern: <regex>` | JUDG |
| `If:Output` -> `Mail` / `Run` / other actions | `event_automation` `log_pattern` (`pattern`, `sources: [stdout, stderr]`; needs a compute log manager) -> the action; else not converted | JUDG |
| `If:NumberOfFailures`, `If:NumberOfReruns`, `If:JobStatus`, `If:NumberOfExecutions` | not converted: decision-record line | NONE |
| `Run` / `Action:Run` / `DOFORCEJOB` (force another job) | `event_automation` `step_error` (or `asset_materialized`) -> `{type: materialize, asset_keys: [<target>]}`; the target is then in no schedule | JUDG |
| ... forcing a whole folder (no `Job`) | `materialize` with every asset of the folder listed in `asset_keys` (an action takes a list, not a selection) | JUDG |
| ... a target not in the export | finding: ask; header line `not converted` until it is migrated or bridged | NONE |
| `Action:Set` / `DOAUTOEDIT` (set a variable) | not converted: decision-record line, or redesign as a value one asset passes to another | REDESIGN |
| `Action:Notify` / `DOSHOUT`, `Shout` on OK / NOTOK | `event_automation` with a `log` action (level `error` on NOTOK); when the user maps the shout destination to a channel, `slack` / `teams` / `pagerduty` / `opsgenie` with `*_env_var` names | JUDG |
| `Notify:DoesNotEnd` `By`, `SHOUT WHEN="LATETIME" TIME=` | `freshness_cron: "<MM HH> * * <days>"` + `freshness_max_lag_minutes` = By minus the job's FromTime (else the New Day time) in minutes, at least 15; By not after FromTime: 60 | JUDG |
| `Notify:DoesNotStart`, `SHOUT WHEN="LATESUB"` | the same freshness fields (stale if not done by then; Dagster has no "not started" signal on an asset), declared | JUDG |
| `Notify:ExecutionTime`, `SHOUT WHEN="EXECTIME"` | `event_automation` `run_stuck` (`max_running_seconds`, fires while running) or `run_duration` (`max_duration_seconds`, after the end), filtered by the run's `job_name`: per job only when the asset runs in its own job, else per folder run (declare) | JUDG |
| `StopCyclicRun` / `DOACTION ACTION="SPCYC"` / `"STOPCYCLIC"`: a job that repeats until its output says it is done | [scheduling.md](scheduling.md#cyclic-jobs) | JUDG |
| `Action:Output`, `Action:CaptureOutput` | not converted: decision-record line | NONE |
| `Job:SLAManagement` (a job at the end of a flow that watches the service's deadline) | no asset: the jobs before it are the service. `CompleteBy` (a clock time): `freshness_cron` + `freshness_max_lag_minutes` on the last job. `CompleteIn` (`HH:MM` after the start): `event_automation` `run_stuck` with `max_running_seconds` on the folder's `job_name`. Its `If:SLA:*` actions become that automation's actions. `ServicePriority` and the run-time tolerances have no counterpart: decision-record line | JUDG |
| folder-level `If` / `Notify` (the folder ended OK / NOTOK) | the folder's scheduled run: set `job_name: <folder_id>_job` on its `cron_schedule` and use `event_automation` `run_status` (`status: FAILURE` / `SUCCESS`, `job_name: <folder_id>_job`). A rule-driven or manual folder has no single run: `step_error` over the folder's assets fires per job; declare | JUDG |

## Connection profiles

| Profile type | Dagster |
|---|---|
| `ConnectionProfile:Database:*` (PostgreSQL, Oracle, MSSQL, DB2, JDBC) | env var `CTM_CONN_<PROFILE>` holding a SQLAlchemy URL; `connection_string_env_var` on `sql_asset`. Or one shared database resource component (`postgres_resource`, `oracle_resource`, `mssql_resource`, `db2_resource`, ...) per profile and `resource_key` on every `sql_asset` that uses it |
| `ConnectionProfile:FileTransfer:Local` | local paths; nothing to set |
| `ConnectionProfile:FileTransfer:SFTP` / `FTP` / `FTPS` `HostName`, `Port`, `User` | in the URL (`sftp://<HostName>/<path>`, `ftp://...`), `*_storage_options: {port: <Port>}`, `*_storage_options_env_vars: {username: CTM_CP_<P>_USER, password: CTM_CP_<P>_PASSWORD}`, `sftp_known_hosts: system` |
| `ConnectionProfile:FileTransfer:S3` / Amazon, Azure Blob, GCS | `s3://<bucket>/<key>`, `az://<container>/<path>`, `gs://<bucket>/<key>`; credentials as `*_storage_options_env_vars` names (`key` / `secret` for S3, `account_name` / `account_key` for Azure, `token` for GCS: check the schema) or the platform's ambient identity |
| `ConnectionProfile:SAP` `ApplicationServerLogon` (`Host`, `SystemNumber`), `GroupLogon`, `SapClient`, `User`, `Language` | one `sap_rfc_resource` in `defs/<profile>_connection/`: `resource_key`, `ashost`, `sysnr` (quoted: `'00'`), `client` (quoted), `user`, `passwd_env_var: CTM_CP_<P>_PASSWORD`, `lang` (or `mshost`, `sysid`, `group`) |
| `ConnectionProfile:Hadoop` | `CTM_SPARK_MASTER`, `HADOOP_CONF_DIR` on the code location |
| the Automation API itself (for the bridge) | `CTM_AAPI_USER` / `CTM_AAPI_PASSWORD`, or one `service_login_resource` and the bridge's `resource_key` |
| a profile a job names but the export lacks | finding: ask for its type; the job stays a stub until then |
| any password, key or token field | never copied: an env var name only |

## Scheduling and variables

See [scheduling.md](scheduling.md) for When rules, calendars and cyclic jobs, and [variables.md](variables.md) for `%%` variables.
