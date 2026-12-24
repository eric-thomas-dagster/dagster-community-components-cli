# Scheduling: When rules, calendars, cyclic jobs

Control-M orders a folder's jobs at New Day when the folder's (or job's) When rule matches the day, then runs each job when its conditions, resources and time window allow. Dagster splits the same job across:

- **when a run starts**: `cron_schedule` (`cron_expression`, `execution_timezone`, `start_date`, `end_date`, `calendar_condition`, `holidays`, `holiday_calendar`, `only_on_dates`) or `interval_schedule`;
- **whether a job does work once the run is going**: `run_window` and its calendar fields on the asset (`run_window_only_on`, `run_window_exclude_dates`, `run_window_holidays`, `on_window_closed`);
- **waiting for another folder or condition**: automation rules ([mapping.md](mapping.md#order-flow-and-conditions)).

Every schedule gets an explicit `execution_timezone` and starts `default_status: STOPPED`. One equivalence row per When rule, cyclic rerun and calendar in the spec and the report.

## Contents

- [One schedule per folder day-set](#one-schedule-per-folder-day-set)
- [Days: WeekDays, MonthDays, Months](#days-weekdays-monthdays-months)
- [Calendars](#calendars)
- [Time: FromTime, ToTime, New Day](#time-fromtime-totime-new-day)
- [Cyclic jobs](#cyclic-jobs)
- [Not scheduled](#not-scheduled)
- [Time zones](#time-zones)
- [Equivalence rows](#equivalence-rows)

## One schedule per folder day-set

Jobs of a folder that share one When (days, calendar, time) go in one `cron_schedule` over their assets, named `<folder_id>_schedule_<n>`. A job with its own different When gets its own schedule. Jobs driven by an automation rule, cyclic jobs, Confirm jobs and manual folders are not in the folder schedule. The jobs after a scheduled job in the Flow are in the same schedule (one run executes the whole order, as one New Day order did).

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
| other AND of month days and weekdays | cron on the month days; the weekdays as `run_window_only_on: [mon, tue, ...]` on the folder's first assets | yes, the run starts and skips |
| WeekDays OR MonthDays (the default) | cron's own OR: `M H 1,15 * 1,5` | yes |
| `-DAY` / `-n` (exclude), `<n` / `>n` (shift), `D<n>` for n > 1, week-of-month forms | the plain day, plus a decision-record line `schedule: not preserved: <rule>` | no |
| `SpecificDates: ["0315", "0915"]` / `DATE` | one cron per month: `M H 15 3 *`, `M H 15 9 *` | yes |
| `StartDate` / `ACTIVE_FROM` | `start_date: "YYYY-MM-DD"` | yes |
| `EndDate` / `ACTIVE_TILL` | `end_date: "YYYY-MM-DD"` | yes |

`calendar_condition` values on `cron_schedule`: `business_day`, `first_business_day`, `last_business_day`, `month_start`, `month_end`, `weekend`, `holiday`, `mon` .. `sun`, `day_of_month:N` (negative from the month end), and `last_day_of_month`, `last_business_day_of_month`, `first_business_day_of_month`. Business day = Monday to Friday minus `holidays` / `holiday_calendar`. Do not restrict the day of week in a cron that also uses a day-of-month candidate range (cron ORs them).

## Calendars

| Control-M | Dagster |
|---|---|
| `MonthDaysCalendar` / `WeekDaysCalendar` / `DAYSCAL` / `WEEKSCAL` naming a Regular calendar (dates in the calendars export) | `only_on_dates: [<the calendar's ISO dates>]` on the schedule, with a cron that fires on every one of those days (`M H * * *` is safe) |
| a calendar of holidays the job must skip | `holidays: [...]` with `calendar_condition: business_day` (or the rule the job had) |
| the same calendar on a job driven by an automation rule (a waiting job) | `calendar_condition: holiday` + `holidays: [<the calendar's run dates>]` on the rule: `holiday` matches a listed date, so the rule fires only on the calendar's days |
| `RuleBasedCalendars` `Included: [R1, R2]` | one schedule per included calendar's When (a union) |
| `RuleBasedCalendars` `Excluded` | decision-record line, or `run_window_exclude_dates` with the excluded dates |
| `ConfirmationCalendars` / `CONFCAL` + `SHIFT` | decision-record line |
| calendar not in the files | finding: ask for it; no schedule guessed |

Calendar dates are only good for the years in the export: list the last year covered in the cutover plan.

## Time: FromTime, ToTime, New Day

- **FromTime** of the first job(s) of a folder is the schedule's hour and minute. No FromTime: the schedule fires at the New Day time (ask; default `0000`).
- A later job with a **later FromTime** than the schedule waits in a `wait_until_asset` gate before it: `condition: time_of_day`, `time_of_day: "HH:MM"`, `timezone: <IANA>`; the job depends on the gate.
- **ToTime** becomes `run_window: "<FromTime>-<ToTime> <tz>"` on the job (`HH:MM` form; `2359` as `23:59`). Outside it the asset skips, and by default so does everything after it (`on_window_closed: skip_downstream`); Control-M keeps the job waiting in Active Jobs instead. Declare it.

## Cyclic jobs

| Control-M | Dagster |
|---|---|
| `Rerun: {Every: n, Units: Minutes, From: Start}` / `CYCLIC="1" INTERVAL="0nnM"`, within FromTime-ToTime, on the job's days | its own `cron_schedule` `<folder_id>__<job>_cyclic`: `*/n H1-H2' * * <days>` (H2' = ToTime hour, minus 1 when ToTime minutes are 00), plus `run_window` with the exact window |
| `Units: Hours` | `0 */n` (inside a window: `0 H1-H2'`) |
| an interval that does not divide the hour (every 25 min) | `interval_schedule` (`schedule_name`, `every`, `asset_keys`, `execution_timezone`), declared |
| `RerunSpecificTimes` / `CYCLIC_TIMES_SEQUENCE` | one cron per time, or one cron with a list of hours when the minutes match |
| `From: End` (interval from the end of the previous run) | the start-based cron; declare `cyclic: not preserved: measured from start` |
| `Times: 0` (unlimited) / a count | unlimited ticks; a count is a decision-record line |

A cyclic run keeps one ODATE across midnight in Control-M; each Dagster tick has its own date.

## Not scheduled

No schedule, and a header line saying why, for: `Confirm: true` / `CONFIRM="1"` (an operator materializes it; that start is the confirmation), folder `OrderMethod: Manual` / `FOLDER_ORDER_METHOD=""`, `When: {Schedule: "Never"}`. Jobs after such a job in the Flow follow by their dependencies: run them in the same manual run, or give them an automation rule `preset: eager`.

## Time zones

`TimeZone` on a job, folder or Defaults, else the Control-M server's zone (ask). Control-M codes to IANA: `EST`/`EDT` America/New_York, `CST`/`CDT` America/Chicago, `MST`/`MDT` America/Denver, `PST`/`PDT` America/Los_Angeles, `GMT` Etc/GMT, `UTC` UTC, `WET` Europe/Lisbon, `CET`/`MET` Europe/Paris, `EET` Europe/Helsinki, `BST` Europe/London, `JST` Asia/Tokyo, `IST` Asia/Kolkata, `HKT` Asia/Hong_Kong, `SGT` Asia/Singapore, `AEST` Australia/Sydney. An unknown code is a finding.

## Equivalence rows

| Control-M | Dagster | Difference |
|---|---|---|
| `FIN_EOD` When: rule-based calendar `FIN_WORKDAYS` (Mon-Fri AND ALL), first job FromTime 1800, EST | `fin_eod_schedule_1`: `0 18 * * 1,2,3,4,5`, America/New_York | none |
| `MonthEndClose` `MonthDays: [L1]`, `Confirm: true` | no schedule | an operator starts it; the L1 rule is checked by the operator |
| `PollPrices` cyclic every 15 min, 0800-1700, Mon-Fri | `fin_eod__pollprices_cyclic`: `*/15 8-16 * * 1,2,3,4,5` + `run_window: "08:00-17:00 America/New_York"` | each tick has its own date; Control-M keeps one ODATE |
| `ops_weekly_backup` waits for `STORAGE_READY` (added outside the export) | rule `cron` at its order time over `ctm_condition/storage_ready` | the adder must report the asset; condition dates not matched |
