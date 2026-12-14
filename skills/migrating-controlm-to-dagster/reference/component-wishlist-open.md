# Open gaps for the components (handoff, gaps only)

**2026-12-14, on `dagster-community-components` 0.10.231** (installed from PyPI; the converter's tests run on it).
Found while converting the samples in `tests/fixtures/`. "Run" means seen in a generated project executed by the
tests (stand-ins, no live Control-M); "read" means checked in the component's `component.py` / `schema.json`.
Each row was searched first with `dagster-component search "<words>" --json` (the searches are named) so none is
a component that already exists under another id. Components do not share helpers, so each ask is per component.

Every row is also written per job into the generated `MIGRATION.md` ("Registry gaps hit by this export"),
from the converter's own list, so a real export shows which of these it hits.

## Open

| # | Component | Gap | Effect on a Control-M migration today | Ask | Evidence |
|---|---|---|---|---|---|
| 1 | `controlm_integration` | The order payload sends the partition key (`YYYY-MM-DD`) as `odate`; the Automation API's `odate` is `YYYYMMDD` | A bridged job is ordered with a date the API rejects or misreads | Send `odate` as `YYYYMMDD` (or take an `odate_format`) | **run**: `tests/test_projects_run.py::test_real_run_with_local_stand_ins` asserts the payload the fake API received (`"odate": "2026-03-01"`) |
| 2 | `controlm_integration` | `host` is sent as the order's `ctm` (the Control-M **server**); there is no separate agent/server field | The converter has to put the server name in `host`, so the job's agent host is not visible in Dagster | A `ctm_server` field (component-level default + per job), `host` kept as the agent | **run** (same test: `"ctm": "ctm-test"`) and **read** |
| 3 | `controlm_integration` | Always daily-partitioned, partitions end yesterday; no unpartitioned mode or `partition_end_offset` | A bridged job cannot ride in an unpartitioned scheduled run; driven by an `on_cron` rule it orders the latest partition, i.e. the previous day's ODATE | `partition_type: none` (order with today's date or the run's logical date) and `partition_end_offset` | **read**; the converter drives bridges with an applicator `cron` rule and notes the off-by-one |
| 4 | `controlm_integration` | `demo_mode` defaults to `true`; op/sensor/schedule names are fixed (`controlm_external_execution_monitor`, ...), so two instances in one code location collide; requests use `verify=False` | One bridge component per project (the converter writes one); TLS is not verified | `demo_mode` default false (or required), name prefix field, `verify_ssl` (default true) / CA bundle path | **read** |
| 5 | `cron_schedule` | `calendar_condition` is one string; there is no "run only on these dates" list (the converter passes a named Control-M calendar's dates as `holidays` with `calendar_condition: holiday`, which matches exactly those dates, so the meaning is right but the field names say the opposite) and no `start_date` | Named calendars (`DAYSCAL`, `MonthDaysCalendar`) are approximated; `StartDate` / `ACTIVE_FROM` is not enforced | `only_on_dates: [...]` (+ `only_on_calendar`), a list / AND of conditions, `start_date` | **read**; per-job caveats in the generated report |
| 6 | `automation_condition_applicator` | `cron` rules take no calendar condition; no "any dependency updated since cron" preset | A job that waits for another folder's condition loses its calendar days (only the cron's days remain); OR between conditions becomes AND | `calendar_condition` / `holidays` on cron rules; `any_deps_updated_since_cron` | **read** |
| 7 | `wait_until_asset` | No `retry_policy_*`, `run_window`, `template_vars`; `file_exists` has no minimum/maximum file age | File watchers with `%%ODATE` in the path become stubs; `MinimalAge` / `MaximalAge`, `StartTime` / `StopTime` and a watcher's rerun limit are not enforced | `template_vars`, `min_age_seconds` / `max_age_seconds`, `run_window`, retries | **run** (the file-watcher timeout test) and **read** |
| 8 | `object_store_copy_asset` | No `template_vars`, `run_window`, `freshness_*`; credentials only as `storage_options` values (rendered at load, no `*_env_var`); no pre/post commands on either side | Transfers with dated file names (`file_%%ODATE.csv`, very common) become stubs; post-transfer `rm` / `chmod` / rename are not run | `template_vars`, `source/dest_credentials_env_var` style fields, `pre_command` / `post_command` (or `after_transfer: command`) | **run** (Local -> Local transfer) and **read** |
| 9 | `spark_submit_asset` | No `run_window`, `freshness_*`; no pre/post commands | Hadoop jobs' `PreCommands` / `PostCommands` (usually `hdfs dfs -rm -r` of the output) are not run | `run_window`, `pre_commands` / `post_commands` | **read** |
| 10 | `ssh_asset` | No `template_vars`, `run_window`, `pool`, `dry_run`, `success_exit_codes` | Run-As / agent-host jobs cannot move to remote execution without losing variables, windows and resources, so the converter keeps them local and notes it | Same field set as `shell_command_asset` | **read** (search `"ssh remote command"` -> `ssh_resource`, `ssh_asset`) |
| 11 | `sql_asset` | No substitution of script variables into the SQL text (Control-M SQLScript `Parameters`, sqlplus `&var` style); `parameters` only binds | SQL scripts with parameters run without them (noted) | `script_variables: {name: value}` with `template_vars` tokens allowed in values | **read** |
| 12 | `shell_command_asset` | No "output matches -> success" (`succeed_on_output_pattern`) | `On output <pattern> -> Set To OK` is not converted (noted) | `succeed_on_output_pattern` | **read** |
| 13 | (Dagster core / no component) | A pool slot is one per step: no quantity per step, no shared vs exclusive locks, one pool per step | Quantitative resources with `Quantity > 1`, shared control resources and jobs with several resources are not enforced (noted). Searched: `"semaphore lock concurrency"` -> nothing | A resource-gate component (acquire N units of named counters / shared-exclusive locks before the step, e.g. backed by the instance's concurrency table) | **read** |
| 14 | (no component) | No Run-As (run a step as another OS user). Searched: `"run as user impersonate"` -> nothing | Every step runs as the code location's user (noted on every job with Run-As) | `run_as_user` on `shell_command_asset` (sudo/su wrapper) or a dedicated component | search |
| 15 | `spark_submit_asset`, `sql_asset` | `dry_run` still needs run-time inputs: spark reads `master_env_var` (fails when unset), sql reads `sql_file` from disk | A dry run of a converted project fails on Spark jobs until `CTM_SPARK_MASTER` is set, and on SQL scripts until they are copied from the agent | `dry_run` renders without the master env var / reports a missing `sql_file` as a warning | **run**: `tests/test_projects_run.py::test_dry_run_materializes_the_sample_and_only_the_stub_fails` |

## Not gaps (checked)

- **SAP R/3 and BW jobs**: `sap_job_trigger_asset` exists (search `"sap job"`) and could replace the bridge for
  Control-M SAP jobs (`Job:SAP:R3:COPY` -> `copy_job`, BW process chains -> `process_chain_id`). The converter does
  not map them yet because the Control-M SAP job field names could not be checked against a public sample;
  they go through the bridge. A follow-up for the converter, not the registry.
- **Mail and shout on job end**: `event_automation` (`step_error` / `asset_materialized` -> `email` / `log`) covers
  them; its templates take run tokens (`{run_id}`, `{url}`, `{timestamp}`), not the asset's date, so `%%ODATE` in a
  mail subject becomes `{timestamp}` (noted).
