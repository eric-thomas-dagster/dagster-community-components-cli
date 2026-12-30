# Control-M variables (%%) to Dagster

Control-M substitutes AutoEdit variables (`%%NAME`) in commands, scripts, paths, SQL parameters and mail text when the job is ordered or submitted. Dagster renders `defs.yaml` through Jinja once at load time and substitutes only its own run-time tokens at run time, so every `%%` reference must be resolved before or at the run:

1. **User variables** (job `Variables` / `VARIABLE`, folder and sub-folder `Variables`, `Defaults.Variables`): substitute the value into the text when you write the YAML, recursively (a value can reference another variable). The innermost definition wins (job, then sub-folder, folder, Defaults).
2. **System date and counter variables**: replace with the run-time tokens below and set `template_vars: true` on the component (`shell_command_asset`, `wait_until_asset`, `object_store_copy_asset`, `spark_submit_asset` and others that list it in their schema).
3. **Global and pool variables** (`%%\NAME`, `%%\\POOL\NAME`) and user variables nothing in the export defines: read at run time from an environment variable. In a shell command write `${CTM_VAR_<NAME>:?CTM-CAVEAT: set CTM_VAR_<NAME> (Control-M variable %%\NAME)}` so an unset variable fails loudly; elsewhere, a stub or a decision-record line. List every `CTM_VAR_<NAME>` in `.env.example`.
4. **Functions with no counterpart**: the job becomes a loud stub (`CTM-CAVEAT: variables with no Dagster equivalent: %%$PREV`) that keeps the original text in its `description`, unless you rewrite it by hand (below).

A variable in a field that is not a shell command (a watcher path, a transfer URL, a SQL script path) and has no token (a global, `%%PARMn` with no value) cannot use `${CTM_VAR_...}`: stub the job, or resolve the value with the user. `template_vars` on `sql_asset` renders the SQL text, not the `sql_file` path.

`%%.` (the concatenation operator) is removed: `%%A.%%B` is the two values side by side.

## System variables

| Control-M | Token (with `template_vars: true`) | Meaning here |
|---|---|---|
| `%%ODATE` | `{ds:%y%m%d}` | YYMMDD of the run's logical date |
| `%%$ODATE` | `{ds_nodash}` | YYYYMMDD |
| `%%OYEAR` / `%%$OYEAR` | `{ds:%y}` / `{ds:%Y}` | |
| `%%OMONTH`, `%%ODAY` | `{ds:%m}`, `{ds:%d}` | |
| `%%OWDAY` | `{ds:%w}` | 0 = Sunday |
| `%%OJULDAY` | `{ds:%j}` | day of year |
| `%%DATE` / `%%$DATE`, `%%RDATE` / `%%$RDATE` | `{ts:%y%m%d}` / `{ts:%Y%m%d}` | the tick date (Control-M: the date the job actually runs) |
| `%%YEAR`, `%%$YEAR`, `%%MONTH`, `%%DAY`, `%%WDAY`, `%%JULDAY` | `{ts:%y}`, `{ts:%Y}`, `{ts:%m}`, `{ts:%d}`, `{ts:%w}`, `{ts:%j}` | |
| `%%TIME` | `{ts:%H%M%S}` | |
| `%%$CALCDATE %%$ODATE -1` | `{prev_ds_nodash}` | the day before |
| `%%$CALCDATE %%$ODATE +1` | `{next_ds_nodash}` | the day after |
| `%%$CALCDATE %%$ODATE -N` / `+N` | `{ds_nodash:-Nd}` / `{ds_nodash:+Nd}` | |
| `%%$CALCDATE %%$DATE -N` | `{ts:-Nd:%Y%m%d}` | |
| `%%ORDERID` | `{run_id}` | the Dagster run id (not a 5-character order id) |
| `%%RUNCOUNT` | `{try_number}` | 1-based attempt of this step in one run; Control-M counts runs of the order, manual reruns included |
| `%%RERUN_OCCUR`, `%%TOTAL_RERUN_OCCUR` | `{retry_number}` | 0-based retry |
| `%%JOBNAME`, `%%$JOBNAME` | the job's name, written in | in an `event_automation` mail template: `{asset_key}` |
| `%%APPLIC` / `%%APPL`, `%%GROUP` / `%%SUBAPPLIC` | the application / sub-application, written in | |
| `%%PARMn` (script arguments) | the value of the job's `VARIABLE NAME="%%PARMn"`, written in | unresolved: a finding |
| `%%$PREV`, `%%$NEXT`, `%%PREV`, `%%NEXT`, `%%AVG_TIME`, `%%SD_TIME`, `%%NODEID`, `%%CYCLIC`, `%%OWNER`, `%%BLANK`, `%%TIMEZONE`, `%%GROUP_ORDID`, other `%%$CALCDATE` forms | none | stub, or rewrite the job by hand with the user |

Tokens are single-brace and survive Jinja; never write `{{ ds }}` in `defs.yaml` (it renders to an empty string at load). Only the names above are replaced; other braces (JSON, awk `'{print $1}'`) and `${VAR}` are left alone.

## The ODATE difference

Control-M fixes a job's order date (ODATE) at New Day and keeps it across midnight and reruns. In an unpartitioned Dagster project the tokens use the run's logical date: the schedule tick in the schedule's time zone; for a manual run, now (UTC unless pinned). A job that runs after midnight, or is rerun the next morning, gets the new date. Every job that uses an O-variable gets the decision-record line `- ODATE: not preserved: the run's logical date (schedule tick); pin a past date with the run tag template_vars/logical_date`, or:

- **Partition the folder daily**: the partition key is the ODATE and reruns keep it. Fields and limits (`partition_end_offset: 1`, no `execution_timezone` on the schedule, watchers stay unpartitioned): [scheduling.md](scheduling.md#daily-partitions-odate-kept).

## Rewriting `%%$PREV` / `%%$NEXT` by hand

`%%$PREV` is the job's previous order date in its own calendar, `%%$NEXT` the next. When the folder's days are a plain rule, a small Python asset can compute it (in a sibling folder `defs/<folder_id>_py/`, `@dg.asset` with the same key, deps, group and `CTM_DRY_RUN` handling): Mon-Fri -> the previous weekday; a named calendar -> the previous date in its list; month days -> the previous listed day. It ignores holidays unless you give it the holiday list. Header line `reimplemented`, and the decision-record line `variables: preserved (reimplemented): %%$PREV = previous <rule> date; holidays <handled / not handled>`. Same for `%%RUNCOUNT` when the user needs Control-M's count of runs of the order: say it becomes the attempt number.

## Where variables appear

| Place | What to do |
|---|---|
| `Command`, `Script`, `Arguments`, `FilePath` / `FileName` | substitute; tokens need `template_vars: true` |
| file watcher `Path` | `file_pattern` with tokens and `template_vars: true` |
| file transfer `Src` / `Dest` | `source_url` / `dest_url` with tokens and `template_vars: true` |
| SQL `Parameters` | `script_variables: {name: value}` on `sql_asset` (the script uses `&name` or `${name}`) |
| mail `Subject` / `Message` | `event_automation` templates: `{asset_key}`, `{run_id}`, `{logical_date}`, `{url}`; `%%ODATE` becomes `{logical_date}` (declare) |
| `If` code or `Code` pattern | write the resolved pattern |
