# Control-M -> Dagster mapping

Source column: **seen** = the key appears in a public BMC sample (`controlm/automation-api-quickstart` or the
kitchensink sample in `controlm/automation-api-community-solutions`, read 2026-12); **doc** = from the Automation API
Code Reference / Control-M documentation as commonly published, not seen in a sample; **xml-unverified** = DEFTABLE
names as documented for exportdeffolder, not checked against a real export (BMC's docs site refuses automated reads).

Every key the extractor does not read is named in the report's extraction warnings.

## Job types

| Control-M (JSON / XML) | Source | Registry component | Notes |
|---|---|---|---|
| `Job:Command` / `TASKTYPE="Command"` `CMDLINE` | seen / xml-unverified | `ShellCommandAssetComponent` `command` | Runs in bash (Git bash on Windows) on the code location |
| `Job:Script` `FilePath`+`FileName`+`Arguments` / `TASKTYPE="Job"` `MEMLIB`+`MEMNAME`+`%%PARMn` | seen / xml-unverified | `ShellCommandAssetComponent` `command` | The script must exist on the code location |
| `Job:EmbeddedScript` `Script`, `FileName` / `USE_INSTREAM_JCL` + `INSTREAM_JCL` | seen / xml-unverified | `ShellCommandAssetComponent` `script` + `interpreter` | Interpreter from the shebang, else the file extension, else bash |
| `PreCommand` / `PostCommand` | doc | same shell, before / after; status = the command's | |
| `Job:FileWatcher:Create` `Path`, `SearchInterval`, `TimeLimit`, `MinimumSize` | seen | `WaitUntilAssetComponent` `file_exists`, `poll_seconds`, `timeout_seconds` (= TimeLimit min), `minimum_size` | No TimeLimit: 24 h. Dated paths: `template_vars`. `MinimalAge`/`MaximalAge` -> `min_age_seconds`/`max_age_seconds`; `StartTime`/`StopTime` not enforced |
| `Job:FileWatcher:Delete` | doc | `WaitUntilAssetComponent` `shell_exit_zero` (`! ls <path>`) | |
| `ctmfw <path> CREATE|DELETE ...` command line | xml-unverified | as above | Only path and mode are read |
| `Job:Database:SQLScript` `SQLScript`, `ConnectionProfile`, `Autocommit`, `OutputSQLOutput`, `Parameters` | seen | `SqlAssetComponent` `sql_file`, `connection_string_env_var: CTM_CONN_<PROFILE>`, `autocommit`, `fetch_last_statement_rows` | `Parameters` -> `script_variables` (`&name` / `${name}` in the script) |
| `Job:Database:EmbeddedQuery` `Query` | doc | `SqlAssetComponent` `sql` | |
| `Job:Database:StoredProcedure` | doc | `SqlAssetComponent` `sql: CALL ...` with named parameters | CALL syntax differs per database: caveat |
| `Job:FileTransfer` `ConnectionProfileSrc/Dest`, `FileTransfers[{Src, Dest, TransferOption, TransferType}]` | seen | `ObjectStoreCopyAssetComponent` (`sftp://` / `ftp://` / local paths, wildcard) | One transfer per job; dated paths: `template_vars`; SFTP/FTP credentials: `*_storage_options_env_vars`; `PreCommandSrc/Dest`, `PostCommandSrc/Dest` -> `pre_command` / `post_command` (run on the code location); `TransferType: Ascii` -> `text_mode`; S3 profiles -> stub |
| `Job:Hadoop:Spark:Python` / `:ScalaJava` `SparkScript`/`ProgramJar`, `Arguments`, `MainClass` | seen / doc | `SparkSubmitAssetComponent` (`master_env_var: CTM_SPARK_MASTER`) | `PreCommands` / `PostCommands` -> `pre_commands` / `post_commands` (`hdfs dfs -<op> <arg>`) |
| `Job:Hadoop:HDFSCommands` `Commands` | seen | `ShellCommandAssetComponent` `hdfs dfs -<cmd> <args>` | |
| `Job:Dummy`, `TASKTYPE="Dummy"`, `RunAsDummy` | seen / xml-unverified | none; deps rewired through it | |
| `Job:SAP:R3:CREATE` `SapJobName`, `Steps[{StepType: ABAP, ProgramName, VariantName, VariantParameters}]`, `Target`, `JobClass` | BMC snippets | `SapJobTriggerAssetComponent` `background_job` (`program_name`, `variant_name`, `variant_parameters`, `target_server`, `job_class`) | One ABAP step: `program_name`; several steps or `ExternalCommand` / `ExternalProgram` steps: `steps` (0.10.234). `TemporaryVariantParameters`: bridged (S3) |
| `StartCondition: AfterEvent`, `AfterEvent`, `AfterEventParameters` (R3 CREATE / COPY) | ctm-python-client | `start_condition: after_event`, `start_event_id`, `start_event_param` | 0.10.234 |
| `PostJobAction` `JobLog` CopyToOutput / CopyToFile `JobLogFile`, `Spool` CopyToFile `SpoolFile`; `DetectSpawnedJob` `DetectAndCreate` | ctm-python-client | `job_log_to_run_log`, `job_log_path`, `spool_path`, `wait_for_child_jobs` | 0.10.234. Spool CopyToOutput, SpoolSaveToPDF, `SpoolListRecipient`: noted. Spawned jobs are waited for, not created as assets |
| `Job:SAP:R3:COPY` `SapJobName`, `JobCount` (`SpecificJob` + `JobCountSpecificName`, `FirstScheduled` / `LastScheduled` / `First` / `Last`), `NewJobName` | BMC snippets | `SapJobTriggerAssetComponent` `copy_job` + `job_count` or `job_count_selector` | A numeric `job_count` is plain text (the component accepts the int Dagster's native Jinja makes of it since 0.10.235) |
| `Job:SAP:R3:MonitorSapJob` `SapJobName`, `JobCountSpecificName` | ctm-python-client | `operation: monitor` | 0.10.234 |
| `Job:SAP:R3:TriggerSapEvent` / `Job:SAP:R3:WatchSapEvent` `EventId`, `Parameter` | ctm-python-client | `operation: raise_event` / `watch_event`, `event_id`, `event_param` | 0.10.234 |
| `Job:SAP:BW:ProcessChain` `Id`, `RerunOption` | BMC snippets | `SapJobTriggerAssetComponent` `process_chain` | `RerunOption: RestartFromFailiurePoint` -> `restart_failed_chain_attempts: 1` (0.10.234). `Job:SAP:BW:InfoPackage`: bridged (S5) |
| `ConnectionProfile:SAP` `ApplicationServerLogon` / `GroupLogon`, `SapClient`, `User`, `Language`, `SecuredNetworkConnection` | BMC snippets | `SapRFCResourceComponent` (`passwd_env_var: CTM_CP_<PROFILE>_PASSWORD`) | |
| Any other `Job:*` (other SAP types, Informatica, ApplicationIntegrator, AWS, Azure, ...), `APPL_TYPE` other than OS (incl. DEFTABLE SAP) | seen (AI) | **fallback:** `ControlMIntegrationComponent` bridge | Job stays in Control-M; unpartitioned bridge (`partition_type: none`) ordering with the run's date as YYYYMMDD on `ctm_server`; the report marks it FALLBACK with the reason |

## Flow and conditions

| Control-M | Source | Dagster |
|---|---|---|
| `Flow` `Sequence` | seen | `deps` |
| `WaitForEvents` / `INCOND` added by a job in the export (`AddEvents`, `OUTCOND SIGN="+"`, `Event:Add` in an OK `If`) | seen / xml-unverified | `deps` on that job's asset |
| condition nothing in the export adds | | external asset `ctm_condition/<name>` (`ExternalAssetCatalogComponent`); report its materialization when it is added |
| condition added only on NOTOK (`If NOTOK` -> `Event:Add` / `DOCOND`) | seen / xml-unverified | `EventAutomationComponent` `step_error` -> `materialize` |
| `OrderDate` other than ODAT (`PreviousOrderDate`, `AnyDate`, `PREV`, `****`) | seen | dependency kept for lineage; the rule ignores it (`ignore_selection`) - caveat |
| `"OR"` in Events / `AND_OR="O"` | seen / xml-unverified | AND - caveat |
| `DeleteEvents` / `OUTCOND SIGN="-"` | seen / xml-unverified | nothing (a materialization is not consumed) - informational |
| Dependency on a job in another folder, on an external condition, or on a job that is not scheduled | | `AutomationConditionApplicatorComponent` rule: `cron` = the job's own order time (waits for all deps updated since then), else `preset: eager`; all-OR in-conditions -> `any_deps_updated_since_cron` / `preset: any_of_updated`; `cron_timezone` and the job's calendar ride on the rule |

## Scheduling

| Control-M | Source | Dagster |
|---|---|---|
| `WeekDays`, `MonthDays` (`1`, `+n`, `L<n>`, `D1`, `ALL`), `Months`, `DaysRelation` / `WEEKDAYS`, `DAYS`, `JAN`..`DEC`, `DAYS_AND_OR` | seen / doc / xml-unverified | `CronScheduleComponent` cron (+ `calendar_condition`: `business_day`, `day_of_month:-n`, `first_business_day`) |
| `-n`, `>n`, `<n`, `D<n>` (n>1), week-of-month forms | doc | not enforced - caveat, schedule not exact |
| `MonthDaysCalendar` / `WeekDaysCalendar` / `DAYSCAL` / `WEEKSCAL` with the DEFCAL / Calendar file supplied | doc / xml-unverified | `only_on_dates: <the calendar's dates>` on the schedule; on a wait rule `calendar_condition: holiday` + `holidays` (same dates) |
| `RuleBasedCalendars` `Included` (folder or global) | seen | union of the included calendars' schedules; `Excluded` - caveat |
| `SpecificDates` / `DATE` | doc | one cron per month |
| `StartDate` | doc | `start_date` |
| `ConfirmationCalendars` / `CONFCAL`+`SHIFT` | doc | caveat |
| `EndDate` / `ACTIVE_TILL` | doc | `end_date` |
| `Schedule: Never`, folder `OrderMethod: Manual`, `FOLDER_ORDER_METHOD=""` | doc / xml-unverified | no schedule |
| `Confirm` / `CONFIRM="1"` | seen | no schedule: an operator starts it (that start is the confirmation) |
| `FromTime` / `TIMEFROM` | seen | the schedule's time; a following job with a later FromTime waits in a `WaitUntilAssetComponent` `time_of_day` gate |
| `ToTime` / `TIMETO` | seen | `run_window` (closed window: skipped, and its downstream) |
| `TimeZone` | doc | `execution_timezone` (Control-M codes mapped to IANA; unknown codes -> caveat) |
| `Rerun` (cyclic `Every`/`Units`/`From`/`Times`), `RerunIntervals`, `RerunSpecificTimes` / `CYCLIC`, `INTERVAL`, `CYCLIC_TYPE` | seen / doc / xml-unverified | its own cron (`*/n` within FromTime-ToTime, on the job's days) or `IntervalScheduleComponent` |
| New Day time | | `--new-day` (default 0000): jobs without FromTime fire then |

## Execution settings

| Control-M | Source | Dagster |
|---|---|---|
| `RerunLimit` `Times`/`Every`/`Units`, `MAXRERUN` (non-cyclic), `If NOTOK -> Action:Rerun` | seen / xml-unverified | `retry_policy_max_retries` / `retry_policy_delay_seconds` |
| `Resource:Semaphore` / `Resource:Pool` `Quantity`, `QUANTITATIVE` | seen / xml-unverified | `pool: ctm_<name>` (limit = the resource's max, set by hand) for one unit of one resource |
| `Resource:Mutex` / `Resource:Lock` Exclusive, `CONTROL TYPE="E"` | seen / xml-unverified | `pool: ctm_lock_<name>` (limit 1) |
| Quantity > 1, shared lock, several resources | | `resource_gate: {resource_key: ctm_resource_gate, counters: {name: qty}, locks: {name: shared\|exclusive}}` and one `ResourceGateResourceComponent` in `defs/ctm_resources` (counter capacity = the largest quantity one job asks for; set the Control-M max). Every job touching a gated resource uses the gate: shell, SQL (0.10.234), `--remote ssh`, file watchers, file transfers and Spark (0.10.235), SAP jobs from Automation API JSON (0.10.236, wishlist row 26). A bridged plug-in job holds nothing in Dagster (Control-M enforces its resources; noted). `--no-resource-gate` keeps pools only |
| `Host`, `RunAs`, `NODEID`, `RUN_AS` | seen | default: runs on the code location (noted). `--run-as sudo`: shell jobs get `run_as_user`. `--remote ssh`: shell jobs with an agent host become `ssh_asset` on that host (`host_env_var: CTM_SSH_HOST_<HOST>`, `username_env_var: CTM_SSH_USER_<RUNAS>`, `private_key_path_env_var: CTM_SSH_KEY_PATH_<RUNAS>`, `known_hosts_check: true`, `timeout_seconds: 86400`; embedded scripts run as a heredoc) |
| `Variables`, `%%VAR`, `%%PARMn` | seen | substituted at conversion; ODATE system variables -> `template_vars` tokens (`%%ODATE`->`{ds:%y%m%d}`, `%%$ODATE`->`{ds_nodash}`, `%%$CALCDATE %%$ODATE -N`->`{ds_nodash:-Nd}`, `%%$CALCDATE %%$DATE -N`->`{ts:-Nd:%Y%m%d}`, ...); `%%RUNCOUNT`->`{try_number}`, `%%RERUN_OCCUR`->`{retry_number}`; `%%\GLOBAL` / undefined -> `${CTM_VAR_<NAME>:?...}`; `%%$PREV`/`%%$NEXT`, `%%AVG_TIME` and other functions -> stub |

## On-Do actions and notifications

| Control-M | Source | Dagster |
|---|---|---|
| `If CompletionStatus NOTOK` -> `Mail` / `DOMAIL` | seen / xml-unverified | `EventAutomationComponent` `step_error` -> `email` |
| `If CompletionStatus OK` -> `Mail` | seen | `asset_materialized` -> `email` |
| `If <exit code>` -> `Action:SetToOK` / `COMPSTAT=n` + `DOACTION OK` | seen / xml-unverified | `success_exit_codes` |
| `If NOTOK` -> `Action:SetToOK` | seen | `continue_on_failure` + `failure_check: warn` |
| `If:Output <pattern>` / `CODE="<pattern>"` -> `SetToNotOK` | doc / xml-unverified | `fail_on_output_pattern` |
| `Run` / `Action:Run` / `DOFORCEJOB` | seen / xml-unverified | `step_error` (or `asset_materialized`) -> `materialize` of the target |
| `Action:Set` / `DOAUTOEDIT` | doc / xml-unverified | not converted - caveat |
| `Action:Notify` / `DOSHOUT`, `Shout` NOTOK/OK | doc / xml-unverified | `log` action (route with a Dagster+ alert policy) |
| `Notify:DoesNotEnd` `By`, `SHOUT WHEN="LATETIME"` | seen / xml-unverified | `freshness_cron` + `freshness_max_lag_minutes` |
| `Notify:ExecutionTime`, `Action:Output`, `Action:CaptureOutput`, `StopCyclicRun` | doc | not converted - caveat |
| Folder-level `If` / `Notify` / resources / waits | doc | resources and waits pushed to the folder's jobs; If/Notify - warning |
