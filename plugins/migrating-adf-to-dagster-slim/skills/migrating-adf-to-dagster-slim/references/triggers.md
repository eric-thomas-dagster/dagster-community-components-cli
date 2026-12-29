# Triggers: exact conversion rules

The rules the full edition's converter applies to each trigger, written out so you can apply them by hand. Every rewritten trigger starts stopped. Write one equivalence row per trigger (SKILL.md hard rule 3) and put each "declare" item below on it.

## Contents

- [Schedule trigger: recurrence to cron](#schedule-trigger-recurrence-to-cron)
- [Tumbling window trigger](#tumbling-window-trigger)
- [Storage (blob) event trigger](#storage-blob-event-trigger)
- [Custom event trigger](#custom-event-trigger)
- [Windows time zones](#windows-time-zones)
- [Freshness from the trigger](#freshness-from-the-trigger)

## Schedule trigger: recurrence to cron

Read `properties.typeProperties.recurrence`: `frequency`, `interval`, `startTime`, `timeZone`, `schedule` (`minutes`, `hours`, `weekDays`, `monthDays`, `monthlyOccurrences`). *Documented* rules (all 26 examples in Microsoft's trigger reference pass these):

| Recurrence | Cron | Notes |
|---|---|---|
| Minute, interval n | `*/n * * * *` (`* * * * *` for 1) | n must divide 60, else refuse |
| Hour, interval 1 | `<m> * * * *` | `m` = `schedule.minutes`, else the start time's minute |
| Hour, interval n (n divides 24) | `<m> <hours> * * *`, hours = `start hour % n`, then every n | Start 01:15, every 4 h: `15 1,5,9,13,17,21 * * *`. `*/n` only when `start hour % n` is 0. n that does not divide 24 (5, 7): refuse. Hour 24 is Day 1 |
| Day, interval 1 | `<m> <h> * * *` | Hours not listed come from `startTime`; **minutes listed without hours mean every hour** (`<m> * * * *`) |
| Day, interval n | `<m> <h> */n * *` | Restarts on the 1st of each month: declare it |
| Week, interval 1 | `<m> <h> * * <d>` | `weekDays` as Sunday 0 to Saturday 6; none listed: the start time's weekday |
| Week, interval > 1 | refuse | Cron has no "every 2 weeks" |
| Month, `monthDays` | `<m> <h> <days> * *` | `-1` is `L`; other negative days: refuse. None listed: the start time's day |
| Month, `monthlyOccurrences` | `<m> <h> * * <day>#<k>` | `{day: Friday, occurrence: 3}` is `5#3`; occurrence `-1` is `L5`; other negative occurrences: refuse |
| Month, interval n | month field `*/n` | Aligned to January, not the start month: declare it |

Several `hours` and `minutes` form a cross product, which one cron covers (`0,30 8,17 * * *`). The trigger's `endTime`: `cron_schedule`'s `end_date` field, or a `ScheduleDefinition` you stop by hand (declare which). The trigger's `pipelines[].parameters` become the schedule's `run_config` (literal values, typed like the pipeline parameter); expressions in them are evaluated at run time from the tick time (`dagster/scheduled_execution_time` tag). The time zone is `timeZone` mapped below; no `timeZone` is UTC.

A recurrence you refuse gets no schedule: the pipeline is deferred on that trigger, or the owner agrees a cron that is close (several crons, or a sensor), recorded on the equivalence row.

## Tumbling window trigger

Tumbling windows are UTC and anchored to `startTime`: the first window is `startTime` to `startTime + interval`. Make the pipeline's assets (or job) time-partitioned with a cron built from the start minute and hour, never from midnight. `startTime`'s seconds are dropped (cron has minute resolution).

| `frequency`, `interval` | Partition cron | Refuse when |
|---|---|---|
| Minute, n | `<start minute % n>-59/n * * * *` | n does not divide 60 |
| Hour, 1 | `<start minute> * * * *` | |
| Hour, n | `<start minute> <hours> * * *`, hours = `start hour % n`, then every n | n does not divide 24 (a multiple of 24 is n/24 days) |
| Day (Hour 24), 1 | `<start minute> <start hour> * * *` | interval above 1 day |
| Month, n | `<start minute> <start hour> <start day> <months> *` | start day 29 to 31 |

Settings:

- `windowStartTime` / `windowEndTime` → the partition's time window (`context.partition_time_window`). A registry component on these assets takes the same partitions through its `partition_type: cron`, `partition_cron_schedule`, `partition_start`, `partition_timezone: UTC` fields; a job of ops through `task_graph_job` or `python_callable_job`, which take the same `partition_*` fields.
- `retryPolicy` (`count`, `intervalInSeconds`) → the asset's `RetryPolicy`, delay at least 30 s (*documented*); for a pipeline component, `op_retry_policy=dg.RetryPolicy(...)` on `define_asset_job`.
- `maxConcurrency` → a pool on the assets (`pool: adf_<pipeline>` on the component); when the pipeline also has `concurrency`, the smaller limit.
- `delay` (shorter than the window, whole minutes) → a schedule that runs each window that long after it ends (rebuild the cron from `startTime + delay`). For a daily window from midnight with a delay of 1 hour: `dg.build_schedule_from_partitioned_job(job, name=..., hour_of_day=1, minute_of_hour=0, default_status=dg.DefaultScheduleStatus.STOPPED)`. A delay as long as the window or longer: not applied, declare it.
- `dependsOn`: a self-dependency (`SelfDependencyTumblingWindowTriggerReference`, negative `offset`) or a dependency on another tumbling window trigger with the same window → a `TimeWindowPartitionMapping` (offsets in whole windows) between the assets, so a backfill runs windows in order. Only offsets and sizes that are whole windows of an hourly or by-the-minute trigger translate; others: declare. A window whose dependency is not materialized fails in Dagster, where ADF waits: declare it.
- ADF runs every window since `startTime`, oldest first. A Dagster schedule creates only new windows: launch a backfill for the history (print the command) and declare it.
- `endTime` → the schedule's end (`cron_schedule` `end_date`, or stopped by hand); the partitions keep going unless you end them: declare it.

## Storage (blob) event trigger

`BlobEventsTrigger` → `adls_monitor` (stopped, `start_from: now` so files already there do not run). Field by field:

| Trigger property | `adls_monitor` field |
|---|---|
| `scope` `.../storageAccounts/<account>` | `storage_account_name: <account>`. No `scope`: no sensor, a question |
| `blobPathBeginsWith` `/<container>/blobs/<folder>/` | `container_name`, `directory_path: <folder>`, `recursive: true` |
| `blobPathBeginsWith` `/<container>/blobs/<folder>/<prefix>` (no trailing `/`) | `directory_path: <folder>`, `recursive: false`, and the prefix in `file_pattern`. ADF matches the whole path, so subfolders starting with the prefix also matched there: declare it |
| `blobPathBeginsWith` without `/<container>/blobs/` | refuse: the sensor watches one container |
| `blobPathEndsWith` | `file_pattern: "^<re.escape(prefix)>.*<re.escape(ending)>$"`. An ending containing `/`: refuse (the sensor matches file names) |
| `events` `Microsoft.Storage.BlobCreated` / `BlobDeleted` / both | `event_mode: created` / `deleted` / `both` |
| `ignoreEmptyBlobs` (default true) | `ignore_empty_files` |
| Parameter `@triggerBody().fileName` (Synapse: `@trigger().outputs.body.fileName`) | `run_config_template` placeholder `{file_name}` |
| Parameter `@triggerBody().folderPath` (Synapse: `@trigger().outputs.body.folderPath`) | `{container}/{directory}`. ADF's folderPath includes the container; for a file at the container root the sensor gives `<container>/` and ADF `<container>`: declare it |
| Any other expression parameter | Not passed: the run takes the pipeline default; declare it |

Declare: ADF is pushed Event Grid events; the sensor polls (every 30 s by default) and batches what it finds per tick. The sensor authenticates with `DefaultAzureCredential` or `connection_string_env_var`. `event_grid_sensor` (an Event Grid subscription delivering to a Storage Queue or Service Bus) is the push-like alternative when the customer can add a subscription.

## Custom event trigger

`CustomEventsTrigger` → `event_grid_sensor` with `source: storage_queue`, `queue_name: adf-<trigger name, lowercase, non-alphanumerics as ->` (at most 63 characters), `connection_string_env_var: ADF_EVENTS_<TRIGGER>_CONNECTION`, `event_types` from `events` (none: refuse), `subject_begins_with` / `subject_ends_with` from `subjectBeginsWith` / `subjectEndsWith`, `minimum_interval_seconds: 30`, stopped. Parameters `@triggerBody().event.subject`, `.eventType`, `.id`, `.eventTime`, `.topic`, `.data.<path>` become `run_config_template` placeholders `{subject}`, `{event_type}`, `{id}`, `{event_time}`, `{topic}`, `{data.<path>}`.

Question for the owner: create an Event Grid subscription on the topic (the last segment of `scope`) that delivers to that queue. Declare: ADF subscribes to the topic itself; the sensor polls the queue and deletes the messages it reads.

## Windows time zones

ADF triggers and `convertTimeZone` / `convertFromUtc` / `convertToUtc` use Windows names. Map with this CLDR table; for any other name look up its CLDR mapping, never guess, and never fall back to UTC silently.

| Windows | IANA | Windows | IANA |
|---|---|---|---|
| UTC, Coordinated Universal Time | UTC | Greenwich Standard Time | Atlantic/Reykjavik |
| GMT Standard Time | Europe/London | Eastern Standard Time | America/New_York |
| Central Standard Time | America/Chicago | Mountain Standard Time | America/Denver |
| US Mountain Standard Time | America/Phoenix | Pacific Standard Time | America/Los_Angeles |
| Alaskan Standard Time | America/Anchorage | Hawaiian Standard Time | Pacific/Honolulu |
| Atlantic Standard Time | America/Halifax | Newfoundland Standard Time | America/St_Johns |
| Canada Central Standard Time | America/Regina | Central America Standard Time | America/Guatemala |
| Mexico Standard Time | America/Mexico_City | SA Pacific Standard Time | America/Bogota |
| E. South America Standard Time | America/Sao_Paulo | Argentina Standard Time | America/Argentina/Buenos_Aires |
| W. Europe Standard Time | Europe/Berlin | Central Europe Standard Time | Europe/Budapest |
| Central European Standard Time | Europe/Warsaw | Romance Standard Time | Europe/Paris |
| E. Europe Standard Time | Europe/Chisinau | FLE Standard Time | Europe/Kiev |
| GTB Standard Time | Europe/Bucharest | Russian Standard Time | Europe/Moscow |
| Turkey Standard Time | Europe/Istanbul | Israel Standard Time | Asia/Jerusalem |
| Arab Standard Time | Asia/Riyadh | Arabian Standard Time | Asia/Dubai |
| South Africa Standard Time | Africa/Johannesburg | Egypt Standard Time | Africa/Cairo |
| W. Central Africa Standard Time | Africa/Lagos | E. Africa Standard Time | Africa/Nairobi |
| India Standard Time | Asia/Kolkata | Pakistan Standard Time | Asia/Karachi |
| Bangladesh Standard Time | Asia/Dhaka | SE Asia Standard Time | Asia/Bangkok |
| China Standard Time | Asia/Shanghai | Singapore Standard Time | Asia/Singapore |
| Taipei Standard Time | Asia/Taipei | Tokyo Standard Time | Asia/Tokyo |
| Korea Standard Time | Asia/Seoul | AUS Eastern Standard Time | Australia/Sydney |
| E. Australia Standard Time | Australia/Brisbane | AUS Central Standard Time | Australia/Darwin |
| Cen. Australia Standard Time | Australia/Adelaide | W. Australia Standard Time | Australia/Perth |
| New Zealand Standard Time | Pacific/Auckland | | |

## Freshness from the trigger

A pipeline with a schedule or tumbling window trigger gets a freshness policy on its output assets: find the longest gap between two consecutive ticks of its cron (over the next 60 ticks), then warn at 1.5 times that gap and fail at 2 times (a daily trigger: warn at 36 hours, fail at 48). Hand-written assets: Dagster's `FreshnessPolicy` (check the current spelling with `dagster-expert`); registry components: their `freshness_max_lag_minutes` / `freshness_cron` fields where the schema has them. The pipeline components have none: use `post_processing` and a template variable, in the same folder (`template_vars.py` next to `defs.yaml`):

```yaml
type: dagster_community_components.PandasPipelineComponent
template_vars_module: .template_vars
attributes: {...}
post_processing:
  assets:
    - target: "*"
      attributes: {freshness_policy: "{{ freshness }}"}
```

A table that is written only when files arrive goes stale on a normal quiet day: leave it out of the `target` (`"key:a or key:b"`).

```python
@dg.template_var
def freshness() -> dg.FreshnessPolicy:
    return dg.FreshnessPolicy.time_window(warn_window=timedelta(hours=36), fail_window=timedelta(hours=48))
```

 A pipeline with no time-based trigger gets none. This changes no run; it makes a missed ADF-style run visible.
