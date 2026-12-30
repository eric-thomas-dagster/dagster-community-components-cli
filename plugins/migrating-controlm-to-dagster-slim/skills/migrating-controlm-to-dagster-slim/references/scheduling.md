# Scheduling: When rules, calendars, cyclic jobs

Control-M orders a folder's jobs at New Day when the folder's (or job's) When rule matches the day, then runs each job when its conditions, resources and time window allow. Dagster splits the same job across:

- **when a run starts**: `cron_schedule` (`cron_expression`, `execution_timezone`, `start_date`, `end_date`, `calendar_condition`, `holidays`, `holiday_calendar`, `only_on_dates`, `skip_dates`) or `interval_schedule`;
- **whether a job does work once the run is going**: `run_window` and its calendar fields on the asset (`run_window_only_on`, `run_window_exclude_dates`, `run_window_holidays`, `on_window_closed`);
- **waiting for another folder or condition**: automation rules ([mapping.md](mapping.md#order-flow-and-conditions)).

Every schedule gets an explicit `execution_timezone` and starts `default_status: STOPPED`. One equivalence row per When rule, cyclic rerun and calendar in the spec and the report.

## Contents

- [One schedule per folder day-set](#one-schedule-per-folder-day-set)
- [Days: WeekDays, MonthDays, Months](#days-weekdays-monthdays-months)
- [Calendars](#calendars)
- [Days that move: confirmation calendars](#days-that-move-confirmation-calendars)
- [Time: FromTime, ToTime, New Day](#time-fromtime-totime-new-day)
- [Waiting jobs and New Day](#waiting-jobs-and-new-day)
- [Cyclic jobs](#cyclic-jobs)
- [Not scheduled](#not-scheduled)
- [Time zones](#time-zones)
- [Daily partitions (ODATE kept)](#daily-partitions-odate-kept)
- [Equivalence rows](#equivalence-rows)

## One schedule per folder day-set

Jobs of a folder that share one When (days, calendar, time) go in one `cron_schedule` over their assets, named `<folder_id>_schedule_<n>`. A job with its own different When gets its own schedule. Jobs driven by an automation rule, cyclic jobs, Confirm jobs and manual folders are not in the folder schedule. The jobs after a scheduled job in the Flow are in the same schedule (one run executes the whole order, as one New Day order did) **only when they have the same days**; a job after it with different days gets an automation rule `cron_and_all_deps_updated` at its own order time instead (Control-M orders it only on its own days). The exact assignment order is in [converter-rules.md](converter-rules.md#how-each-job-starts).

## Days: WeekDays, MonthDays, Months

Cron day numbers: 0 = Sunday ... 6 = Saturday. XML `WEEKDAYS` already uses 0-6.

| Control-M | `cron_expression` / fields | Exact? |
|---|---|---|
| `WeekDays: [MON..FRI]` | `M H * * 1,2,3,4,5` | yes |
| `MonthDays: [1, 15]` | `M H 1,15 * *` | yes |
| `MonthDays: [ALL]` (or none) and no WeekDays | `M H * * *` | yes |
| `Months: [JAN, JUL]` / `JAN="1"` ... | month field `1,7` | yes |
| `MonthDays: ["+3"]` | `M H 3 * *` | yes |
| `MonthDays: [L1]` (last day), `[L2]` (second to last) | `M H 22-31 * *` + `calendar_condition: day_of_month:-1` (`-2`) | yes |
| `MonthDays: [D1]` (first business day) | `M H 1-7 * *` + `calendar_condition: first_business_day` | yes, Mon-Fri without holidays |
| WeekDays AND MonthDays (`DaysRelation: AND`, `DAYS_AND_OR="A"`) with `MonthDays: [ALL]` and Mon-Fri | `M H * * *` + `calendar_condition: business_day` | yes |
| month days AND Mon-Fri (`MonthDays: [1, 15]`, AND) | cron on the month days, `M H 1,15 * *` + `calendar_condition: business_day` with no holidays | yes |
| the last given weekday of the month (`DAYS="L1,...,L7"` AND `WEEKDAYS="1"`) | `M H * * L1` (last Monday) | yes |
| other AND of month days and weekdays | cron on the month days; the weekdays as `run_window_only_on: [mon, tue, ...]` on the folder's first assets | yes, the run starts and skips |
| WeekDays OR MonthDays | cron's own OR: `M H 1,15 * 1,5` | yes |
| `WeekDays: ["NONE"]` or `MonthDays: ["NONE"]` | that half selects no day: with OR the other half decides (`WeekDays NONE`, `MonthDays ALL`, OR = every day); with AND the job is never ordered | yes |
| both set and `DaysRelation` absent (JSON) | read it as AND, the documented default of the Automation API | yes, declare |
| both set and `DAYS_AND_OR` absent (XML) | ask, or read the job in the Control-M UI: exports normally write it, and the interface's own default is OR. Write the reading you chose as a decision-record line | no |
| `<n` / `>n` (a day that moves) | see [days that move](#days-that-move-confirmation-calendars) | |
| `-DAY` / `-n` (exclude), `D<n>` / `L<n>` business days for n > 1, week-of-month forms | work out the dates for the coming years and list them: `M H * * *` + `only_on_dates`. Put the last year in the cutover plan; never run on the plain day instead | yes, for the listed years |
| only calendar-relative month days, nothing cron can hold | no schedule (run on demand) and a decision-record line; ask the user | no |
| `SpecificDates: ["0315", "0915"]` / `DATE` | one cron per month: `M H 15 3 *`, `M H 15 9 *` | yes |
| `StartDate` / `ACTIVE_FROM` | `start_date: "YYYY-MM-DDT00:00:00-06:00"`: write the time zone's offset, a plain date is midnight UTC | yes |
| `EndDate` / `ACTIVE_TILL` (the last day it runs) | `end_date` = the day **after**, with the offset (`20271231` -> `"2028-01-01T00:00:00-06:00"`): the schedule stops at that moment | yes |
| `ActivePeriod: false` (StartDate..EndDate is the *inactive* period) | no `start_date` / `end_date`; `run_window_exclude_dates` with the dates when the range is short, else a decision-record line | partly |
| a StartDate that is not `YYYYMMDD` | not applied: a cutover step "turn the schedule on that day" | no |

`calendar_condition` values on `cron_schedule`: `business_day`, `first_business_day`, `last_business_day`, `month_start`, `month_end`, `weekend`, `holiday`, `mon` .. `sun`, `day_of_month:N` (negative from the month end), and `last_day_of_month`, `last_business_day_of_month`, `first_business_day_of_month`. Business day = Monday to Friday minus `holidays` / `holiday_calendar`. Do not restrict the day of week in a cron that also uses a day-of-month candidate range (cron ORs them).

## Calendars

| Control-M | Dagster |
|---|---|
| `MonthDaysCalendar` / `WeekDaysCalendar` / `DAYSCAL` / `WEEKSCAL` naming a Regular calendar (dates in the calendars export) | `only_on_dates: [<the calendar's ISO dates>]` on the schedule, with a cron that fires on every one of those days (`M H * * *` is safe) |
| ... whose dates are every day but a few | `skip_dates: [<the days missing from it>]` instead of a list of hundreds. Control-M stops ordering the job after the calendar's last year, `skip_dates` does not: set `end_date` to the first day after it when that matters, and put the year in the cutover plan |
| a calendar of holidays the job must skip | `holidays: [...]` with `calendar_condition: business_day` (or the rule the job had) |
| the same calendar on a job driven by an automation rule (a waiting job) | `calendar_condition: holiday` + `holidays: [<the calendar's run dates>]` on the rule: `holiday` matches a listed date, so the rule fires only on the calendar's days. Not needed when an upstream already follows the calendar and the rule has `updates_reset_cron`: no update that day, no run |
| `RuleBasedCalendars` `Included: [R1, R2]` | one schedule per included calendar's When (a union), each with the job's FromTime; a rule-based calendar not in the export: finding |
| both `MonthDaysCalendar` and a different `WeekDaysCalendar` | `only_on_dates` = the intersection of the two date lists (AND) or their union (OR); the full converter enforced only the first: do better and say which |
| a named calendar plus `Dn` / `Ln` | `Dn` and `Ln` count the calendar's own working days: `D1` is its first date in the month, `L1` its last. Work out those dates and list them in `only_on_dates` |
| a named calendar plus weekdays | both: `only_on_dates` (the calendar) and the weekdays in the cron |
| `RuleBasedCalendars` `Excluded` | `skip_dates` with the excluded dates on the schedule, else a decision-record line |
| `ConfirmationCalendars` / `CONFCAL` + `SHIFT` | [days that move](#days-that-move-confirmation-calendars) |
| `RULE_BASED_CALENDARS NAME="*"`, `Included: ["USE PARENT"]`, or a sub-folder with none | every rule-based calendar of the parent folder |
| a folder's own rule-based calendar (`RULE_BASED_CALENDAR` inside `SMART_FOLDER`; a `Calendar:RuleBased` object under `When.RuleBasedCalendars`) | its `DAYS`, `WEEKDAYS`, months and `DAYS_AND_OR` are the rule; a job names it to take that rule |
| `RULE_BASED_CALENDAR_RELATIONSHIP` / `Relationship`: how the calendars combine with the job's own days | `O` / OR: either; `A` / AND: both |
| calendar not in the files | finding: ask for it; no schedule guessed. Do not drop the calendar and keep the weekdays: leave the job unscheduled, or schedule it with a decision-record line the user accepted |

Calendar dates are only good for the years in the export: list the last year covered in the cutover plan.

## Days that move: confirmation calendars

A confirmation calendar (`CONFCAL`, `ConfirmationCalendars`) lists the working days. When a day chosen by the job's rule is not in it, `SHIFT` says what happens (JSON: `ExceptionPolicy` for the choice and `ShiftBy` for the number, under `ConfirmationCalendars`):

| `SHIFT` | Meaning | Dagster |
|---|---|---|
| `IGNOREJOB` or empty | not ordered that day | the day's cron + `calendar_condition: business_day` + `holidays` |
| `NEXTDAY`, `>` (some files: `NEXT_BUSINESS_DAY`) | ordered on the next working day | the day as `calendar_condition` + `move_to_business_day: next` + `holidays` |
| `PREVDAY`, `<` | ordered on the previous working day | the same with `previous` |
| `NOCONFCAL` | ordered on the day itself | the plain day |

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: ap_payments_schedule_1
  asset_keys: [ap_payments__pay_suppliers]
  cron_expression: "0 2 * * *"            # every day: the 15th can move to the 16th, 17th or later
  execution_timezone: America/New_York
  calendar_condition: "day_of_month:15"
  move_to_business_day: next
  holidays: ["2026-12-25", "2027-01-01"]  # Monday-Friday dates missing from the confirmation calendar
  default_status: STOPPED
```

- `holidays` are the Monday to Friday dates that the confirmation calendar leaves out. A calendar that counts a Saturday or Sunday as a working day does not fit this: work out the dates and use `only_on_dates`.
- `calendar_condition` holds one day (`day_of_month:N`, `month_start`, `month_end`, `mon` .. `sun`): several month days need one schedule each. If two of them move to the same day, Control-M orders the job once: list the dates in `only_on_dates` instead.
- Day 1 moved to the next working day is the first business day: `calendar_condition: first_business_day` + `holidays`, with a cron that covers the first ten days (`M H 1-10 * *`).
- Only some months: keep the cron on every day and month, and use `only_on_dates` when the month matters, because a day can move into the next month.
- On an automation rule the fields are the same: `calendar_condition`, `move_to_business_day`, `holidays`, with a rule cron that ticks every day.
- `SHIFTNUM` other than 0 moves the day by that many more working days: work out the dates and use `only_on_dates`.
- `SHIFT` with no confirmation calendar has no effect in Control-M, and exports write `IGNOREJOB` on every job. When a file asks for a move and names no calendar, ask which holidays count, and declare Mon-Fri until you know.

## Time: FromTime, ToTime, New Day

- **FromTime** of the first job(s) of a folder is the schedule's hour and minute. No FromTime: the schedule fires at the New Day time (ask; default `0000`); Control-M submits it as soon as it is ordered and its conditions are met (declare).
- A later job with a **later FromTime** than the schedule waits in a `wait_until_asset` gate before it: asset `<asset>__not_before_HHMM`, `condition: time_of_day`, `time_of_day: "HH:MM"`, `timezone: <IANA>`, `poll_seconds: 60`, `timeout_seconds: 86400`, `deps` = the job's upstreams; the job depends on the gate, and the gate is in the schedule's `asset_keys`.
- A following job with an **earlier FromTime** than the run's start (often "next morning"): it runs after its deps; a next-morning start is not converted (decision-record line).
- **ToTime** becomes `run_window: "<FromTime>-<ToTime> <tz>"` on the job (`HH:MM` form; `2359` as `23:59`; `ToTime: ">"` means no end: no window). A window that crosses midnight (`22:00-02:00`): check that `run_window` wraps, and test it. Outside it the asset skips, and by default so does everything after it (`on_window_closed: skip_downstream`); Control-M keeps the job waiting in Active Jobs instead. Declare it.
- **After a missed ToTime** Control-M tries again in the next day's window for as long as the job stays active (`MAXWAIT` / keep active, in days; 0 = that day only). Dagster does not try again: declare it when `MAXWAIT` is above 0.
- **Month days AND weekdays** that cron cannot hold (`DAYS="1,2,3"` AND Saturday): the cron holds the month days, and the folder's first jobs get `run_window: "00:00-24:00 <tz>"` + `run_window_only_on: [sat]`. A component without `run_window_only_on` (the bridge) cannot enforce it: declare.

## Waiting jobs and New Day

A condition with `ODAT` counts only on its own order day. For a job driven by `cron_and_all_deps_updated` that is one more field:

```yaml
- name: ops_audit_purge_wait
  selection: 'key:"ops_daily__audit_purge"'
  cron_and_all_deps_updated: "0 2 * * 0"   # Sunday, not before 02:00, once the extract has updated
  updates_reset_cron: "0 0 * * *"          # New Day: what came before it no longer counts
  cron_timezone: America/Chicago
```

- Use the site's New Day time (ask; default 00:00) in the rule's time zone.
- **When the wait can cross New Day** (ordered at 23:00, upstream done at 00:40) Control-M still runs the job, because it stays in Active Jobs with yesterday's order date. A reset at New Day would drop it. Put `updates_reset_cron` in the quiet hours between the end of one day's work and the first order time of the next (`"0 12 * * *"`), or leave it out, and declare which.
- A job kept for days (`MAXWAIT`, `DaysKeepActive` above 0) also survives New Day, but its condition still belongs to its own order date. Keep the reset, at the latest quiet hour that suits the wait: without it a failed upstream is hidden by an older success. Leave it out only when the condition itself spans days (`AnyDate`, `****`, or an upstream ordered on another day), and declare `condition dates: not preserved`.
- With several dependencies each needs an update of its own since the reset.

## Cyclic jobs

| Control-M | Dagster |
|---|---|
| `Rerun: {Every: n, Units: Minutes, From: Start}` / `CYCLIC="1" INTERVAL="0nnM"`, within FromTime-ToTime, on the job's days | its own `cron_schedule` `<folder_id>__<job>_cyclic`: `*/n H1-H2' * * <days>` (H2' = ToTime hour, minus 1 when ToTime minutes are 00; a FromTime with minutes uses `<FromMin mod n>/n`), plus `run_window` with the exact window and `if_running: skip` |
| `Units: Hours` (n divides 24) | `<FromMin> H1-H2'/n * * <days>` (no window: `<FromMin> */n`) |
| an interval that divides neither (every 25 min, every 5 h), or `Units: Days` | `interval_schedule` (`schedule_name`, `every: 25m`, `asset_keys`, `execution_timezone`): it ignores the window, so keep `run_window` on the asset; declared |
| `RerunSpecificTimes` / `CYCLIC_TIMES_SEQUENCE` | one cron per time, or one cron `<mins> <hours>` when every hour has the same minutes (different minutes per hour: one cron per time, else it fires on every combination) |
| `RerunIntervals` / `CYCLIC_INTERVAL_SEQUENCE` (a changing interval) | one cron per resulting time when the sequence is short; else the first interval, declared |
| `From: End` (interval from the end of the previous run) | the start-based cron with `if_running: skip` (a run still going skips the tick); declare `cyclic: not preserved: measured from start` |
| `Times: 0` (unlimited) / a count | unlimited ticks; a count is a decision-record line |
| cyclic job with in-conditions | Control-M waits for them before the first cycle; the schedule does not: declare, or add a `wait_until_asset` gate |
| a cycle that ends NOTOK | Control-M runs the next cycle anyway by default (a server setting can stop it); the schedule also starts the next tick |
| a job that repeats **until its output says it is done** (`ON CODE="<text>"` + `DO ACTION="SPCYC"` / `Action:StopCyclicRun`, often with `MAXRERUN` or `RUNCOUNT<n`) | not cyclic: one start at the job's FromTime that tries again until done. `fail_on_output_pattern: '(?s)\A(?!.*<done text>)'` (fails while the text is missing), `retry_policy_max_retries: <limit>`, `retry_policy_delay_seconds: <interval>`, and `if_running: skip` on its schedule. After the last try the job fails, which is when Control-M's "too many runs" action would fire. When a non-zero exit code can come with the done text, add `succeed_on_output_pattern: '<done text>'`. No limit in the export: use the number of intervals up to ToTime |
| a chain of cyclic jobs with the same interval | one cyclic schedule over the whole chain, not one per job; a chain that loops back to its first job: [mapping.md](mapping.md#order-flow-and-conditions) |
| `CYCLIC="0"` with an `INTERVAL` | not cyclic: `INTERVAL` is then the wait between reruns, and exports write `00001M` on every job |
| cyclic job without an interval | no schedule; finding |

A cyclic run keeps one ODATE across midnight in Control-M; each Dagster tick has its own date. Control-M never runs two cycles of one job at once: `if_running: skip` on every cyclic schedule keeps that. The cyclic schedule takes the job's first day rule (and its `calendar_condition` / `holidays`); a job with several day rules or a weekday gate: declare.

## Not scheduled

No schedule, and a header line saying why, for: `Confirm: true` / `CONFIRM="1"` (an operator materializes it; that start is the confirmation), folder `OrderMethod: Manual` / `FOLDER_ORDER_METHOD=""`, `When: {Schedule: "Never"}`. Jobs after such a job in the Flow follow by their dependencies: run them in the same manual run, or give them an automation rule `preset: eager`.

## Time zones

`TimeZone` on a job, folder or Defaults, else the Control-M server's zone (ask). Control-M codes to IANA: `EST`/`EDT` America/New_York, `CST`/`CDT` America/Chicago, `MST`/`MDT` America/Denver, `PST`/`PDT` America/Los_Angeles, `GMT` Etc/GMT, `UTC` UTC, `WET` Europe/Lisbon, `CET`/`MET` Europe/Paris, `EET` Europe/Helsinki, `BST` Europe/London, `JST` Asia/Tokyo, `IST` Asia/Kolkata, `HKT` Asia/Hong_Kong, `SGT` Asia/Singapore, `AEST` Australia/Sydney. An unknown code is a finding.

## Daily partitions (ODATE kept)

When ODATE must survive midnight and reruns, partition the folder daily:

- On each asset: `partition_type: daily`, `partition_start: "<first business date>"`, `partition_timezone: <tz>`, `partition_end_offset: 1` (today's partition exists during the day).
- On the schedule: the same four fields and **no** `execution_timezone` (the partitioned path evaluates the cron in `partition_timezone`). A restricted-day cron (`0 18 * * 1-5`) is fine: each tick runs the partition of its own day.
- The tokens then use the partition date; backfill a past ODATE from the UI.
- `wait_until_asset` has no partition fields: it stays unpartitioned and runs in every partition run (its date is the run's). `object_store_copy_asset`, `sql_asset`, `spark_submit_asset`, `ssh_asset`, `sap_job_trigger_asset` and the bridge (`partition_type: daily`) take partitions.
- An asset can have one partitions definition: assets shared by runs in two time zones stay unpartitioned (declare).
- `task_graph_job` takes the same `partition_type` / `partition_*` fields for a folder kept as ops.

## Equivalence rows

| Control-M | Dagster | Difference |
|---|---|---|
| `FIN_EOD` When: rule-based calendar `FIN_WORKDAYS` (Mon-Fri AND ALL), first job FromTime 1800, EST | `fin_eod_schedule_1`: `0 18 * * 1,2,3,4,5`, America/New_York | none |
| `MonthEndClose` `MonthDays: [L1]`, `Confirm: true` | no schedule | an operator starts it; the L1 rule is checked by the operator |
| `PollPrices` cyclic every 15 min, 0800-1700, Mon-Fri | `fin_eod__pollprices_cyclic`: `*/15 8-16 * * 1,2,3,4,5` + `run_window: "08:00-17:00 America/New_York"` | each tick has its own date; Control-M keeps one ODATE |
| `ops_weekly_backup` waits for `STORAGE_READY` (added outside the export) | rule `cron_and_all_deps_updated` at its order time over `ctm_condition/storage_ready` | the adder must report the asset; condition dates not matched |
