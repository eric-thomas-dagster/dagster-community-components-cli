# Scheduling: submit frames, time windows, calendars

RunMyJobs starts work with submit frames (cycles), limits it with time windows (open and closed periods) and preconditions, and skips days with calendars. Dagster splits the same job across three places:

- **when a run starts**: `cron_schedule` (`cron_expression`, `execution_timezone`, `end_date`, `start_date`, `calendar_condition`, `holidays`, `holiday_calendar`, `only_on_dates`);
- **whether a call does work once the run is going**: `run_window` and its calendar fields on the asset component (`run_window_only_on`, `run_window_exclude_dates`, `run_window_holidays`, `run_window_holiday_calendar`, `on_window_closed`);
- **what starts a run besides time**: sensors and automation rules ([mapping.md](mapping.md#events)).

Every schedule gets an explicit `execution_timezone` and starts `default_status: STOPPED`. One equivalence row per frame element in the spec and the report.

## Contents

- [Submit frame elements to cron](#submit-frame-elements-to-cron)
- [Month boundaries and business days](#month-boundaries-and-business-days)
- [Time windows](#time-windows)
- [Calendar rule vocabulary](#calendar-rule-vocabulary)
- [Freshness](#freshness)
- [Equivalence rows](#equivalence-rows)

## Submit frame elements to cron

How a frame counts, skips and ends: [runtime-rules.md](runtime-rules.md#submit-frames). One `cron_schedule` per element (a frame with several elements is a union of cycles: several schedules over the same assets, named `<unit_id>_schedule_<n>`). `schedule_name` must be unique in the project.

| Element | `cron_expression` | Notes |
|---|---|---|
| daily at HH:MM | `M H * * *` | |
| weekly on days at HH:MM | `M H * * 1,2,3,4,5` | days as cron numbers (0 or 7 = Sunday) |
| monthly on day N at HH:MM | `M H N * *` | |
| every n minutes | `*/n * * * *`, or with a start time HH:MM the minutes counted from MM (`7-59/15 * * * *`) | counts from the frame's base time, not the hour; when n does not divide 60, cron resets each hour: declare it |
| every n minutes inside a window HH1:MM-HH2:MM on days | `*/n HH1-HH2' * * <days>` where HH2' is HH2 if MM is not 00, else HH2-1 | minute-level window edges round to whole hours: add `run_window` with the exact window on the assets to keep the edges |
| every n hours | `M H1,H1+n,... * * *` counted from the start time (`30 1-23/4 * * *`); `0 */n * * *` only when it starts on the hour at a multiple of n | when n does not divide 24, declare it |
| every n days, weeks or months with n above 1 | fire daily, weekly or monthly and keep the right ones with `only_on_dates`, or ask | cron cannot count from a base date |
| element with `DuringTimeWindow` | the cron inside the window; `MustFitTimeWindow` false also starts one run when the window opens | [runtime-rules.md](runtime-rules.md#submit-frames) |
| cron given by the user | as given | |
| frame end date | `end_date: "YYYY-MM-DDTHH:MM:SS+01:00"`, with the zone's offset: no start at or after it | a bare date is read as midnight **UTC**. Whether RunMyJobs still starts on the end date itself: ask |
| frame start (first valid date) | `start_date: "YYYY-MM-DD"` | |
| frame time zone | `execution_timezone: <IANA>` | `CET`/`MET` as `Europe/Brussels`, `EET` `Europe/Athens`, `WET` `Europe/Lisbon` |

`asset_keys` lists every asset of the unit that the run should materialize (all calls of the chain). Assets started by automation rules are not listed: a chain with a wait event is scheduled only up to the wait.

**Overlap.** Set `if_running: skip` on every schedule that replaces a submit frame: RunMyJobs skips a start that falls while the last run of the frame is still going. (`allow`, the component's default, would start a second run.)

**Partitioned chains.** With `partition_type` / `partition_start` on the schedule (and the same on the assets), each tick runs the latest finished partition: a daily tick at 02:00 runs yesterday's date. The cron must fit the partition cadence. See [edge-cases.md](edge-cases.md#run-date-partitions).

## Month boundaries and business days

Cron cannot say "last day" or "last business day". Fire on every candidate day and let `calendar_condition` keep the true one. Do not restrict the day of week in the same cron (cron ORs day-of-month and day-of-week).

| RunMyJobs | `cron_expression` | `calendar_condition` |
|---|---|---|
| last day of the month at HH:MM | `M H 28-31 * *` | `last_day_of_month` |
| last business day of the month | `M H 26-31 * *` (with holidays: `M H 24-31 * *`) | `last_business_day_of_month` |
| first business day of the month | `M H 1-3 * *` (with holidays: `M H 1-8 * *`) | `first_business_day_of_month` |
| every business day (Mon-Fri minus holidays) | `M H * * *` | `business_day` |
| the Nth day from the month end | `M H 22-31 * *` | `day_of_month:-N` |

Business day means Monday to Friday. `cron_schedule` applies `holidays` / `holiday_calendar` only together with a business-day `calendar_condition`: on a plain daily or weekly frame they do nothing, so a Monday-to-Friday frame that skips holidays is `M H * * *` plus `calendar_condition: business_day`, and any other frame with holidays is a decision-record line. When the RunMyJobs calendar skips holidays, add `holidays: ["YYYY-MM-DD", ...]` (dates the user gives) or `holiday_calendar: "<ISO country[-subdivision]>"` (needs the `holidays` package in the project: `uv add holidays`). Without a known holiday list, say `schedule: preserved without holidays` in the decision record.

A calendar of explicit run dates (a RunMyJobs calendar listing days): `only_on_dates: [...]`, with a cron that fires on those days.

## Time windows

A time window used as a **precondition** is a `run_window` on the call's component (a window set on a definition, queue or call makes the job *wait* instead: [runtime-rules.md](runtime-rules.md#time-windows)): `"HH:MM-HH:MM <IANA tz> [day,day,...]"` (days `mon`..`sun`; `00:00-24:00` is the whole day). Outside the window the asset does no work.

| RunMyJobs | Component fields |
|---|---|
| `System_Week_WorkDays` IsOpen | `run_window: "00:00-24:00 <tz> mon,tue,wed,thu,fri"` |
| `System_Week_Friday` IsOpen | `run_window: "00:00-24:00 <tz> fri"` |
| `System_Week_Friday` IsClosed | `run_window: "00:00-24:00 <tz> mon,tue,wed,thu,sat,sun"` |
| `System_Month_End` IsOpen | `run_window: "00:00-24:00 <tz>"`, `run_window_only_on: [month_end]` |
| `System_Month_LastWorkDay` IsOpen | `run_window: "00:00-24:00 <tz>"`, `run_window_only_on: [last_business_day]` |
| either, IsClosed | the same rule in `run_window_exclude_dates` |
| custom window with hours and days (from the export or the user) | `run_window: "08:00-18:00 <tz> mon,tue,wed,thu,fri"` |
| custom window that excludes holidays | add `run_window_exclude_dates: [holiday]` with `run_window_holidays` or `run_window_holiday_calendar` |
| window that includes another window | the union: two windows cannot be combined in one field, so widen to the union and declare, or split the asset |

**Skip semantics.** RunMyJobs marks a call whose precondition is false as Skipped and the chain continues. Set `on_window_closed: continue`: the asset materializes with `skipped: true` metadata and the assets after it run. The default (`skip_downstream`) instead skips everything after it in the run: use it only where that is what RunMyJobs did (a chain-level window).

Dates are judged in the window's time zone. A malformed `run_window` fails open (the asset runs): test it.

## Calendar rule vocabulary

Both `run_window_only_on` / `run_window_exclude_dates` (on assets) and `calendar_condition` (on schedules and automation rules) take:

| Rule | Meaning |
|---|---|
| `month_start`, `month_end` | first / last calendar day |
| `first_business_day`, `last_business_day`, `business_day` | Monday to Friday, minus holidays |
| `holiday` | a date in the holiday list or calendar |
| `weekend`, `mon` .. `sun` | days of the week |
| `day_of_month:N` | day N (negative counts from the month end) |
| `YYYY-MM-DD` | that date |

On `cron_schedule`, the month-boundary forms are spelled `last_day_of_month`, `last_business_day_of_month`, `first_business_day_of_month` as in the table above. Check the component's schema for the exact list before using a rule not shown here.

## Freshness

A scheduled unit's terminal assets (the last calls) get `freshness_max_lag_minutes` (none for an end-dated schedule, assets started by events, or a cron you did not write): the longest gap between two ticks of its schedules, plus a quarter of it, at least 60 minutes. Daily at 02:30: gap 1440, lag 1440 + 360 = 1800. Every 15 minutes inside 08:00-18:00 on weekdays: the longest gap is Friday evening to Monday morning. Alerting on staleness is a Dagster+ alert policy; list it in the cutover plan.

## Equivalence rows

One row per frame element, window and precondition, in the spec and the report:

| RunMyJobs | Dagster | Difference |
|---|---|---|
| frame `NIGHTLY_SALES_SCHEDULE`: daily 02:30 America/Chicago | `cron_schedule` `nightly_sales_load_schedule_1`: `30 2 * * *`, `America/Chicago` | none |
| frame `PURGE_HOURLY` element 1: every 15 min 08:00-18:00 Mon-Fri | `*/15 8-17 * * 1,2,3,4,5` | last tick 17:45; RunMyJobs' window excludes 18:00 too |
| frame `PURGE_HOURLY` element 2: monthly, last day, 23:00 | `0 23 28-31 * *` + `calendar_condition: last_day_of_month` | none |
| precondition `System_Month_End` IsOpen (CET) on call `close` | `run_window: "00:00-24:00 Europe/Brussels"`, `run_window_only_on: [month_end]`, `on_window_closed: continue` | the asset materializes as skipped instead of RunMyJobs' Skipped status |
| custom window `BUSINESS_HOURS` (not in export) on step `post` | none | not enforced until the window's hours are known |
