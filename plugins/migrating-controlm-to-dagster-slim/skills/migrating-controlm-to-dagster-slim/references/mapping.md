# Control-M to Dagster mapping

What each Control-M construct becomes, with the component from Eric's component library and the fields to set. Class: **MECH** = a component with the same effect; **JUDG** = confirm or adjust; **REDESIGN** = needs a design decision; **NONE** = no translation, stub or bridge. JSON keys are Automation API names; XML names are DEFTABLE attributes (documented names, check them against the user's export).

Check every field against the component's schema (`dagster-component schema <id> --format json` or `dg list components --json`) before writing it.

## Contents

- [Component class names](#component-class-names)
- [Job types](#job-types)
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
| `cron_schedule` | `CronScheduleComponent` | When rules, cyclic jobs |
| `interval_schedule` | `IntervalScheduleComponent` | cyclic jobs with a plain interval |
| `asset_job` | `AssetJobComponent` | a job over assets, for a sensor or schedule to target |
| `filesystem_monitor` | `FilesystemMonitorSensorComponent` | a file that starts a folder |
| `external_asset_catalog` | `ExternalAssetCatalogComponent` | conditions nothing in the export adds |
| `automation_condition_applicator` | `AutomationConditionApplicatorComponent` | jobs that wait for another folder, an external condition or a non-scheduled job |
| `event_automation` | `EventAutomationComponent` | On-Do mail, force job, add condition on NOTOK |
| `resource_gate_resource` | `ResourceGateResourceComponent` | quantities above 1, shared locks, several resources |

## Job types

Every job keeps: `asset_name` / `asset_key` = `<folder_id>__<job>`, `group_name`, `kinds: [controlm]`, `description: "[Control-M: <FOLDER>/<job>, <type>]"`, `dry_run: '{{ env.CTM_DRY_RUN == ''1'' }}'` where the component has it.

| Control-M (JSON / XML) | Dagster | Class | Notes |
|---|---|---|---|
| `Job:Command` `Command` / `TASKTYPE="Command"` `CMDLINE` | `shell_command_asset` `command` | MECH | bash on the code location |
| `Job:Script` `FilePath` + `FileName` + `Arguments` / `TASKTYPE="Job"` `MEMLIB` + `MEMNAME` + `%%PARMn` | `shell_command_asset` `command: <FilePath>/<FileName> <args>` | MECH | the script must exist on the code location (copy it into the project or mount it) |
| `Job:EmbeddedScript` `Script`, `FileName` / in-stream script | `shell_command_asset` `script` + `interpreter` from the shebang, else the file extension (`.ksh` ksh, `.ps1` pwsh, `.pl` perl, `.cmd`/`.bat` cmd, `.py` python), else bash | MECH | JSON escapes newlines as `\n`: restore real lines |
| `PreCommand` / `PostCommand` | prepend / append to the same `command` with `&&` / `;` as the status rule requires | JUDG | |
| `Job:FileWatcher:Create` `Path`, `SearchInterval`, `TimeLimit`, `MinimumSize`, `MinimalAge`, `MaximalAge` | `wait_until_asset` `condition: file_exists`, `file_pattern`, `poll_seconds`, `timeout_seconds` (TimeLimit minutes x 60; none: 86400), `minimum_size` (bytes: `1KB` = 1024), `min_age_seconds`, `max_age_seconds` | MECH | dated paths: `template_vars: true` and tokens; `StartTime` / `StopTime` not enforced |
| `Job:FileWatcher:Delete` | `wait_until_asset` `condition: shell_exit_zero`, `command: "! ls <path>"` | MECH | |
| `ctmfw <path> CREATE\|DELETE ...` in a command line | as above | JUDG | read the path and mode; check size, interval and iteration arguments by hand |
| `Job:Database:SQLScript` `SQLScript`, `ConnectionProfile`, `Autocommit`, `OutputSQLOutput`, `Parameters` | `sql_asset` `sql_file`, `connection_string_env_var: CTM_CONN_<PROFILE>`, `split_statements: true`, `autocommit`, `fetch_last_statement_rows`, `script_variables` (`Parameters`) | MECH | the SQL file must be on the code location |
| `Job:Database:EmbeddedQuery` `Query` | `sql_asset` `sql` | MECH | |
| `Job:Database:StoredProcedure` | `sql_asset` `sql: CALL <proc>(...)` | JUDG | CALL syntax differs per database |
| `Job:FileTransfer` `ConnectionProfileSrc` / `Dest`, `FileTransfers[{Src, Dest, TransferOption, TransferType}]` | `object_store_copy_asset` `source_url`, `dest_url` (`sftp://host/path`, `ftp://...`, local path), `wildcard`, `dest_storage_options: {port: 22}`, `dest_storage_options_env_vars: {username: CTM_CP_<P>_USER, password: CTM_CP_<P>_PASSWORD}` (and `source_*` likewise), `text_mode` for `TransferType: Ascii`, `pre_command` / `post_command` | JUDG | one asset per transfer entry; S3 or other profiles: check the component's fsspec support, else stub |
| `Job:Hadoop:Spark:Python` / `:ScalaJava` `SparkScript` / `ProgramJar`, `Arguments`, `MainClass`, `PreCommands`, `PostCommands` | `spark_submit_asset` `application`, `application_args`, `class_name`, `master_env_var: CTM_SPARK_MASTER`, `pre_commands`, `post_commands` | JUDG | |
| `Job:Hadoop:HDFSCommands` `Commands` | `shell_command_asset` `command: hdfs dfs -<cmd> <args>` | MECH | |
| `Job:Dummy`, `TASKTYPE="Dummy"`, `RunAsDummy: true` | none; the jobs after it depend on the jobs before it | MECH | header line `removed: Dummy` |
| `Job:SAP:R3:CREATE` `SapJobName`, `Steps[{ProgramName, VariantName, VariantParameters}]`, `Target`, `JobClass` | `sap_job_trigger_asset` `job_name`, `program_name`, `variant_name`, `variant_parameters`, `target_server`, `job_class`, `sap_rfc_resource_key`; several steps: `steps` | JUDG | needs `pyrfc` and the SAP NW RFC SDK |
| `Job:SAP:R3:COPY` `SapJobName`, `JobCount`, `NewJobName` | `sap_job_trigger_asset` `copy_job: true`, `job_name`, `job_count` or `job_count_selector` (`first_scheduled`, `last_scheduled`, ...), `copy_target_job_name` | JUDG | |
| `Job:SAP:R3:MonitorSapJob` / `TriggerSapEvent` / `WatchSapEvent` | `sap_job_trigger_asset` `operation` (`monitor`, `raise_event`, `watch_event`), `event_id`, `event_param` | JUDG | |
| `Job:SAP:BW:ProcessChain` `Id`, `RerunOption` | `sap_job_trigger_asset` `target_type: process_chain`, `process_chain_id`, `restart_failed_chain_attempts: 1` for `RestartFromFailiurePoint` | JUDG | a Dagster retry restarts the chain from the start |
| Any other `Job:*` (Informatica, ApplicationIntegrator, AWS, Azure, other SAP types), `APPL_TYPE` other than OS | first `dagster-component search "<vendor> <action>"`; none fits: `controlm_integration` bridge (`jobs: [{job_name, asset_name, folder, ctm_server, deps, ...}]`, `endpoint`, `controlm_user_env: CTM_AAPI_USER`, `controlm_password_env: CTM_AAPI_PASSWORD`, `demo_mode: '{{ env.CTM_DRY_RUN == ''1'' }}'`, `partition_type: none`), or a loud stub | NONE | the bridge orders the job in Control-M with the run's date as ODATE and waits; port later |

## Order: flow and conditions

| Control-M | Dagster | Class |
|---|---|---|
| `Flow` `Sequence: [A, B, C]` | `deps`: B on A, C on B | MECH |
| `WaitForEvents` / `INCOND` for a condition a job in the same folder adds (`AddEvents`, `OUTCOND SIGN="+"`, `Event:Add` in an OK `If`) | `deps` on the adding job's asset | MECH |
| the same, added in another folder of the export | `deps` on that asset, plus an `automation_condition_applicator` rule on the waiting job: `cron: <the waiting job's order time>` with `cron_timezone` (Dagster's `on_cron`: once the tick has passed and every dependency updated since, run once) | JUDG |
| a condition nothing in the export adds | `external_asset_catalog` asset `ctm_condition/<name>` (`description`: who must report it), `deps` on it, and the same rule | JUDG |
| waiting job not scheduled at all (Confirm aside) | rule `preset: eager` | JUDG |
| all in-conditions OR (`"OR"` in `Events`, `AND_OR="O"`) | rule `any_deps_updated_since_cron: <order time>` (or `preset: any_of_updated` when unscheduled) | JUDG |
| mixed `(A AND B) OR C` | AND; declare `OR conditions: not preserved` | JUDG |
| `OrderDate` other than ODAT (`PreviousOrderDate`, `AnyDate`, `PREV`, `****`) | keep the `deps` for lineage and add `ignore_selection: 'key:"<that asset>"'` to the rule; declare `condition dates: not preserved` | JUDG |
| condition added only on NOTOK (`If NOTOK` -> `Event:Add` / `DOCOND`) | `event_automation` `when: [{type: step_error, asset_keys: [<adder>], only_final_failures: true}]`, `then: [{type: materialize, asset_keys: [<waiter>]}]` | JUDG |
| `DeleteEvents` / `OUTCOND SIGN="-"` | nothing (a materialization is not consumed); header line | MECH |
| a file that starts a folder (an external watcher, not a job) | `filesystem_monitor` with `job_name` of an `asset_job` over the folder's assets, `default_status: STOPPED` | JUDG |

A rule's `selection` names assets as `key:"<asset>"` joined with ` or `. Rules live in `defs/ctm_conditions/defs.yaml` with `if_not_applied: error`; the external conditions in the same file. A job driven by a rule is **not** in the folder's `cron_schedule`.

## Resources, reruns and hosts

| Control-M | Dagster | Class |
|---|---|---|
| `Resource:Semaphore` / `Resource:Pool` `Quantity: 1`, `QUANTITATIVE QUANT="1"` | `pool: ctm_<name>`; limit = the resource's maximum: `dagster instance concurrency set ctm_<name> <max>` | MECH |
| `Resource:Mutex` / `Resource:Lock` `MutexType: Exclusive`, `CONTROL TYPE="E"` | `pool: ctm_lock_<name>`, limit 1 | MECH |
| quantity above 1, shared control (`TYPE="S"`), several resources on one job | `resource_gate: {resource_key: ctm_resource_gate, counters: {<NAME>: <qty>}, locks: {<NAME>: shared\|exclusive}}` on the job, and one `resource_gate_resource` (`resource_key: ctm_resource_gate`, `counters: {<NAME>: <capacity>}`) in `defs/ctm_resources/`; every job touching that resource uses the gate | JUDG |
| `RerunLimit` `Times` / `Every` / `Units`, `MAXRERUN` (non-cyclic), `If NOTOK` -> `Action:Rerun` | `retry_policy_max_retries: <Times>`, `retry_policy_delay_seconds: <Every in seconds>` | MECH |
| `Host`, `NODEID` | runs on the code location (declare), or `ssh_asset` (`host_env_var: CTM_SSH_HOST_<HOST>`, `username_env_var: CTM_SSH_USER_<RUNAS>`, `private_key_path_env_var: CTM_SSH_KEY_PATH_<RUNAS>`, `known_hosts_check: true`, `commands`) | JUDG |
| `RunAs`, `RUN_AS` | `run_as_user: <user>` on `shell_command_asset` (sudo, POSIX; sudoers NOPASSWD), or declare | JUDG |
| `Priority`, `Critical`, `DaysKeepActive`, `Description`-only fields | dropped with a header line (Description goes in `description`) | NONE |

## On-Do actions and notifications

Shared mail settings for `event_automation` email actions: `smtp_host_env_var: SMTP_HOST`, `smtp_port_env_var: SMTP_PORT`, `smtp_user_env_var: SMTP_USER`, `smtp_password_env_var: SMTP_PASSWORD`, `from_addr`. Event automations live in `defs/ctm_actions/defs.yaml`, `default_status: STOPPED`; each becomes a sensor named `<name>__<trigger type>_<n>` (`fin_mail_on_notok__step_error_0`). One automation may cover several jobs with the same action: list their assets in `asset_keys`, which matches whatever op name a component uses.

| Control-M | Dagster | Class |
|---|---|---|
| `If CompletionStatus NOTOK` -> `Mail` / `ON CODE="NOTOK"` + `DOMAIL` | `event_automation` `when: [{type: step_error, asset_keys: [<asset>, ...], only_final_failures: true}]`, `then: [{type: email, ..., to: [...], subject_template: "{asset_key} failed for {timestamp}", body_template: "Run {run_id}: {url}"}]` | MECH |
| `If CompletionStatus OK` -> `Mail` | `when: [{type: asset_materialized, asset_keys: [<asset>]}]` -> `email` | MECH |
| `If <exit code>` -> `Action:SetToOK` / `ON CODE="COMPSTAT=n"` + `DOACTION ACTION="OK"` | `success_exit_codes: [n]` | MECH |
| `If NOTOK` -> `Action:SetToOK` | `continue_on_failure: true` + `failure_check: warn` | MECH |
| `If:Output` / `ON CODE="<pattern>"` -> `SetToNotOK` | `fail_on_output_pattern: <regex>` (Control-M `*` becomes `.*`) | JUDG |
| `If:Output` -> `SetToOK` | `succeed_on_output_pattern: <regex>` | JUDG |
| `Run` / `Action:Run` / `DOFORCEJOB` (force another job) | `event_automation` `step_error` (or `asset_materialized`) -> `{type: materialize, asset_keys: [<target>]}` | JUDG |
| `Action:Set` / `DOAUTOEDIT` (set a variable) | not converted: decision-record line, or redesign as a value one asset passes to another | REDESIGN |
| `Action:Notify` / `DOSHOUT`, `Shout` on OK / NOTOK | `event_automation` with a `log` action (route with a Dagster+ alert policy) | JUDG |
| `Notify:DoesNotEnd` `By`, `SHOUT WHEN="LATETIME" TIME=` | `freshness_cron: "<MM HH> * * <days>"` + `freshness_max_lag_minutes` on the asset | JUDG |
| `Notify:ExecutionTime`, `Action:Output`, `Action:CaptureOutput`, `StopCyclicRun` | not converted: decision-record line | NONE |
| Folder-level `If` / `Notify` | apply to every job of the folder | JUDG |

## Connection profiles

| Profile type | Dagster |
|---|---|
| `ConnectionProfile:Database:*` (PostgreSQL, Oracle, MSSQL, DB2, JDBC) | env var `CTM_CONN_<PROFILE>` holding a SQLAlchemy URL; `connection_string_env_var` on `sql_asset` |
| `ConnectionProfile:FileTransfer:Local` | local paths; nothing to set |
| `ConnectionProfile:FileTransfer:SFTP` / `FTP` `HostName`, `Port`, `User` | in the URL (`sftp://<HostName>/<path>`), `*_storage_options: {port: <Port>}`, `*_storage_options_env_vars: {username: CTM_CP_<P>_USER, password: CTM_CP_<P>_PASSWORD}` |
| `ConnectionProfile:SAP` `ApplicationServerLogon` (`Host`, `SystemNumber`), `GroupLogon`, `SapClient`, `User`, `Language` | one `sap_rfc_resource` in `defs/<profile>_connection/`: `resource_key`, `ashost`, `sysnr` (quoted: `'00'`), `client` (quoted), `user`, `passwd_env_var: CTM_CP_<P>_PASSWORD`, `lang` (or `mshost`, `sysid`, `group`) |
| `ConnectionProfile:Hadoop` | `CTM_SPARK_MASTER`, `HADOOP_CONF_DIR` on the code location |
| any password, key or token field | never copied: an env var name only |

## Scheduling and variables

See [scheduling.md](scheduling.md) for When rules, calendars and cyclic jobs, and [variables.md](variables.md) for `%%` variables.
