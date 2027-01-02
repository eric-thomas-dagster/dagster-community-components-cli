# Airflow to Dagster mapping

Class: **MECH** = mechanical; **JUDG** = needs a judgment call or the user's confirmation; **REDESIGN** = needs a design decision. Check every Dagster name with `dagster-expert` or `dg --help` before relying on it.

## Contents

- Structure
- Scheduling
- Tasks and operators
- Sensors and cross-DAG
- Behaviour (retries, pools, XCom, Variables, Connections, callbacks)
- Airflow runtime objects inside callables
- Generated pipelines

## Structure

| Airflow | Dagster | Class | Notes |
|---|---|---|---|
| DAG | A job over the assets it produces, plus a schedule; or assets with an automation condition | JUDG | Granularity is the decision: one asset per data product, not per task |
| Task producing data | Asset | MECH | The unit of migration |
| Task with no data output (notify, cleanup, wait) | Sensor, hook, run-status sensor, or folded into an asset | JUDG | |
| `EmptyOperator` / `DummyOperator` | Nothing: ordering is kept through asset deps. With `outlets` it is an asset carrying that key. In a job of ops (`task_graph_job`): a `command: "true"` step with the same id, never a call to a user function (SKILL.md, joins and skips) | MECH | Keep the step when a branch names it or a trigger rule below reads its state |
| TaskGroup | Assets: `group_name` (and `key_prefix` when tasks persist distinct outputs). A job of ops: a nested `@dg.graph` per group, so step keys equal task ids (`task_graph_job` dotted ids) | MECH | A consumer of a prefixed asset names the key: `ins={"x": dg.AssetIn(key=["group", "task"])}` |
| Dependencies (`>>`, `<<`, `chain`, TaskFlow arguments) | Asset `deps` or inputs | MECH | Edges between non-data tasks collapse |
| Dataset / Asset outlets and inlets | Asset keys and deps | MECH | URIs become key paths |
| Several DAGs writing the same table | One producing asset; the others depend on it | JUDG | Only one definition may produce an asset key |
| Dataset-triggered schedule (`schedule=[ds1, ds2]`) | Deps plus `AutomationCondition.eager()` (or `any_deps_updated()`) | JUDG | Airflow waits for all listed datasets to update since the last run; `eager()` does not mean exactly that. Write the equivalence row |
| `SubDagOperator` | Flatten into the parent | REDESIGN | |

## Scheduling

| Airflow | Dagster | Class | Notes |
|---|---|---|---|
| Cron or preset (`@daily` = `0 0 * * *`, `@hourly`, `@weekly`, `@monthly`, `@yearly`) | `dg.ScheduleDefinition(job=..., cron_schedule=..., execution_timezone=...)` | MECH without date templates; JUDG with `ds` or the logical date | The cron is the same; what a tick means is not. Airflow 2: the run covers the data interval that just ended (`ds` is the interval start, a day before the tick for `@daily`). Airflow 3 default: the logical date is the tick itself |
| `@once` | A job with no schedule, launched once | JUDG | |
| `schedule=None` | A job with no schedule | MECH | |
| `timedelta` schedule | Cron approximation, or a custom schedule function | JUDG | A fixed interval from `start_date` is not a cron |
| Custom timetable that only picks days (workdays, holidays, last business day, a list of dates) | `cron_schedule` with a cron for the time of day and `calendar_condition` (`business_day`, `last_business_day`, `day_of_month:15`, ...), `holiday_calendar` (`US`, `NYSE`, ...; needs the `holidays` package: `uv add holidays`) or a list of `holidays`, `only_on_dates`, `skip_dates`, `move_to_business_day: next` or `previous` | JUDG | Read `next_dagrun_info` to see which rule it applies, and compare the next ten or so dates with it in a test. The cron must fire on every day the rule can pick. A run's data interval is not carried over. Library 0.10.327+ |
| Any other custom timetable | Custom schedule function or sensor | REDESIGN | |
| `ContinuousTimetable` | A sensor that requests a run when none is in progress | MECH | |
| `CronPartitionTimetable` (Airflow 3.2+) | Hourly / daily / weekly / monthly partitions (or `partition_type: cron`) and a schedule that requests the partition whose window holds the tick | MECH | A 10:15 run works on hour 10, as in Airflow. Partition keys are Dagster's (`2026-03-10-10:00`, `2026-03-10`), not the timetable's `key_format`: code that parses keys changes. Partitions need a `start`, Airflow's have none: say which you chose |
| `PartitionedAssetTimetable` with `IdentityMapper` or `StartOfHour/Day/Week/MonthMapper` | The consumer uses the partitions the mapper names, with a partition mapping to the upstream and an automation condition per partition | JUDG | Several upstream assets combine with AND, as for asset-triggered DAGs |
| `RollupMapper` (`DayWindow` / `WeekWindow` / `MonthWindow`, `WaitForAll` or `MinimumCount(n)`) | `partition_window_sensor` `mode: rollup`: one run for the rolled-up partition once the window is complete | MECH | Day windows need hourly upstream partitions, week and month windows daily ones. Set `process_existing: false` |
| `FanOutMapper` (`DayWindow` / `WeekWindow`) | `partition_window_sensor` `mode: fan_out`: one run per downstream partition | MECH | The upstream key must already be the window start |
| `PartitionedAtRuntime` (`outlet_events[...].add_partitions`) | `runtime_partition_asset` (SKILL.md search table) | MECH | |
| `catchup=True` | Time partitions from `start_date` plus a backfill | JUDG | State the mapping: Airflow 2's data interval = the partition window. A schedule does not catch up missed ticks on its own |
| `catchup=False` | An unpartitioned asset on a schedule, or partitions with no backfill | MECH | |
| `max_active_runs` | Run-level concurrency: a run tag plus `tag_concurrency_limits` in the run queue config | JUDG | Deployment configuration, not code |
| `depends_on_past` | A guard in the asset (see control-flow.md) | JUDG | Airflow waits; the guard fails |
| `dagrun_timeout` | Job run tag `dagster/max_runtime` (seconds) | MECH | Enforced only with run monitoring enabled in the deployment |
| `max_consecutive_failed_dag_runs` | A schedule function that skips while the last N runs failed | JUDG | |
| `start_date` / `end_date` | Partition definition start/end, or schedule logic | MECH | |

## Tasks and operators

For provider operators, look first in [providers-and-factories.md](providers-and-factories.md): it names the registry component or resource for each. The rows below are the general shapes.

| Airflow | Dagster | Class | Notes |
|---|---|---|---|
| `PythonOperator`, `@task` | Asset (or op) running the same function | MECH | JUDG if it reads XCom, the context or `ti` |
| `BashOperator`, `@task.bash` | Asset running the command (`subprocess`, `PipesSubprocessClient`, or a shell-command component) | MECH | Run under `bash -c` so `set -e`, pipes, heredocs behave. Airflow ran it in a temporary directory: watch relative paths. Exit code 99 means skip (`skip_on_exit_code`), any other non-zero fails |
| `BashOperator(bash_command=fn)`, `@task.bash` | Call `fn` unchanged to build the command, render its Jinja at run time (`jinja2`, Airflow-like context), then run it | MECH | Keep the template as Jinja; `literal(...)` text is printed as written |
| SQL operators (`SQLExecuteQueryOperator`, `PostgresOperator`, `SnowflakeOperator`, `BigQueryInsertJobOperator`, ...) | A resource (official `dagster-<vendor>` or a registry SQL resource) used inside the asset, or a SQL component (`sql_asset` with `resource_key`, e.g. a `snowflake_resource`) | MECH | Render templated SQL with the partition's date before running |
| SQL check operators (`SQLCheckOperator`, `SQLValueCheckOperator`, `SQLThresholdCheckOperator`, ...) | A blocking asset check on the table it guards | MECH | |
| Database-to-database transfers (`GenericTransfer`, custom `PostgresToPostgresOperator`, a hook's `get_records` + `insert_rows`) | `sql_to_database_asset` ([details](providers-and-factories.md#database-to-database)) | MECH | Hand-write only for a row-by-row transform in Python |
| Transfer operators (`S3ToSnowflakeOperator`, `GCSToBigQueryOperator`, ...) | An asset using both resources, or an ingestion component | JUDG | Search the registry first |
| HTTP (`SimpleHttpOperator`, `HttpOperator`) | `requests` with a resource for the base URL and auth | MECH | |
| Email (`EmailOperator`), Slack | A resource call in an asset, or a run-status sensor when it is an alert | MECH | |
| `KubernetesPodOperator` | The `k8s_job_asset` component, on its own or as a `component` step of a `task_graph_job`; in module style `dagster-k8s` (`PipesK8sClient` when the container speaks Pipes, `execute_k8s_job` otherwise) | JUDG | |
| `DockerOperator`, `@task.docker` | The `docker_container_asset` component, on its own or as a `component` step of a `task_graph_job`; in module style `PipesDockerClient` (dagster-docker) | JUDG | Image needs `dagster-pipes` for Pipes |
| `PythonVirtualenvOperator`, `@task.virtualenv` | `pipes_python_asset` `mode: uv` (or `virtualenv`) with the task's `requirements` and `python_version`: the callable keeps its own environment. Else run in the project environment and add the `requirements` (a conflict needs a separate code location) | MECH; REDESIGN when the callable reads the Airflow context | In the project environment, declare the lost isolation. `index_urls` maps to the component's `index_urls`; `system_site_packages`, `pip_install_options` and `inherit_env=False`: declare |
| `ExternalPythonOperator`, `@task.external_python` | `pipes_python_asset` `mode: external_python` (`python_executable_env_var`, `value_from_custom_message: true`), or `PipesSubprocessClient` on that interpreter; arguments as `extras`, return value as a custom message | MECH | JSON only; the script cannot read the Airflow context. A missing interpreter must fail loudly, never fall back to the current one |
| dbt (Cosmos `DbtDag`, `DbtTaskGroup`; `BashOperator` running `dbt`) | `dagster_dbt.DbtProjectComponent` (a `defs.yaml`) or `@dbt_assets` | MECH | Per-model assets and checks replace the Cosmos tasks. Map `ProfileConfig` to an `env_var()` `profiles.yml`; never copy a profiles file. Pin the dbt target to dev for validation |
| dbt Cloud, Fivetran, Airbyte operators | The official integration (`dagster-dbt` Cloud, `dagster-fivetran`, `dagster-airbyte`) | MECH | |
| Databricks (`DatabricksRunNowOperator`, `DatabricksSubmitRunOperator`, notebook, SQL) | `dagster-databricks` (Pipes or job client) or the registry's `databricks_resource` (`run_now_and_wait`, `submit_run_and_wait`) | JUDG | |
| Spark submit, EMR, Dataproc (create cluster, submit, delete) | Pipes clients or resources; fold create/delete around the job (`try/finally`) | JUDG | |
| `BranchPythonOperator`, `@task.branch` | Optional outputs (`multi_asset` with `AssetOut(is_required=False)`) or a branch op in a `graph_asset` | MECH to JUDG | See control-flow.md |
| `ShortCircuitOperator`, `@task.short_circuit` | Always-materialized decision asset plus a skippable marker | MECH to JUDG | See control-flow.md |
| `@task.run_if(cond)` / `@task.skip_if(cond)` | The condition evaluated first in the step; skip as a short circuit | MECH | |
| `BranchDateTimeOperator`, `BranchDayOfWeekOperator` | A branch whose callable compares the logical date (or now, with `use_task_logical_date=False`) with the bounds or weekdays: `task_graph_job` `branch: true`, or `conditional_asset` | MECH | Copy Airflow's comparison exactly: `target_lower` inclusive, `target_upper` exclusive; weekday names as `WeekDay` |
| Cosmos per-task operators used alone (`DbtRunLocalOperator`, `DbtBuildLocalOperator`, `DbtSeedLocalOperator`, `DbtTestLocalOperator`, `DbtSnapshotLocalOperator`, any execution mode) | One asset per operator running the same dbt command (`DbtCliResource`, or `dbt_command_resource`) | MECH | No model-level lineage (the operator only holds a `select`). Cosmos settings: providers-and-factories.md, Cosmos |
| Dynamic mapping (`.expand`, `.expand_kwargs`, `.partial().expand`) | `DynamicOut` + `.map()` + `.collect()` in a `graph_asset`; static partitions when the list is a literal set of independent keys; dynamic partitions when items are tracked units | REDESIGN | One partitioned or mapped asset, not N assets |
| Mapped task group (`@task_group` + `.expand`) | A `@dg.graph` mapped over the items | REDESIGN | Do not unroll into one asset per item |
| `trigger_rule` other than `all_success` | In a job of bash / Python tasks: `task_graph_job` `trigger_rule`; otherwise see control-flow.md | JUDG | Between separate assets Dagster only does `all_success` |
| Setup / teardown tasks | Teardown op plus `failure_hook` for one worker at a time; workers that run side by side: a cleanup job started by a run-status sensor (examples.md, 8); nested scopes: ops in a job on the **in-process** executor with `require_upstream_step_success: false`, workers yielding a `done` signal first (control-flow.md); a resource with `teardown_after_execution` when the pair only opens and closes a connection or client (per step, no step state); `try/finally` when all share one step | JUDG | Airflow runs the teardown after a failed worker; Dagster does not run steps below a failure |
| `LatestOnlyOperator` | Drop it, with a note | JUDG | A schedule does not catch up, but a backfill you launch still runs everything |
| `ExternalTaskMarker` | Drop it, with a note | MECH | |
| User-defined operator (`BaseOperator` subclass in `plugins/`) | Its `execute` body as a plain function called by the asset; `self.x` becomes a parameter; render its `template_fields` first | MECH when plain Python | No `BaseOperator` shim. A class using Airflow hooks or `DagBag` is JUDG |
| Deferrable operators (`self.defer(...)`) | The wait becomes a sensor, or a blocking call in the step | JUDG | No triggerer in Dagster |
| Lambda callables | A named function | MECH | |

## Sensors and cross-DAG

| Airflow | Dagster | Class | Notes |
|---|---|---|---|
| Sensor at the start of a DAG (`S3KeySensor`, `FileSensor`, `HttpSensor`, `PythonSensor`, ...) | A `@dg.sensor` that checks the condition and yields `RunRequest`; registry: `s3_monitor`, `gcs_monitor`, `filesystem_monitor`, `sftp_monitor`, `python_sensor` (`callable_path`), `sql_monitor` (new rows past a watermark) | JUDG | The wait moves outside the run: no timeout state. `filesystem_monitor` starts one run per new file and can pass its path (`run_config_template`); set `track_each_file: true` for a folder people copy files into, because a copied file keeps its old date (library 0.10.327+). `http_poll_sensor` fires when the response *changes*, not when Airflow's `response_check` turns true: for `HttpSensor` use `python_sensor` around the check |
| Sensor in the middle of a DAG, short wait | `wait_until_asset` (SKILL.md search table), or a poll loop in the asset: check, sleep `poke_interval`, fail after `timeout` (skip with `soft_fail`) | MECH | Holds the worker like `mode="poke"`. A sensor timeout fails without retry (`AirflowSensorTimeout`). `exponential_backoff`, `silent_fail`, `never_fail`: declare |
| Sensor waiting on an async external job | Asset A submits and returns the job id; a sensor polls and requests the run of asset B | REDESIGN | Or Dagster Pipes |
| `ExternalTaskSensor` | In the middle of a DAG, or in a DAG that keeps its own schedule: `wait_until_asset` with `condition: asset_updated` (the table the other task makes) or `job_succeeded` (the whole DAG, no `external_task_id`), `wait_partition: "{partition_key}"` when both are partitioned alike, else `wait_since: "{data_interval_end}"` with `wait_since_offset_seconds` for `execution_delta`; `failed_states` is `wait_fail_if_failed` (library 0.10.353+; never a hand-written poll). Otherwise a dependency on the other DAG's asset plus `AutomationCondition.eager()` | JUDG | A DAG that stays in Airflow has to report its asset to Dagster, or the wait times out: say so. For the second form: not the same logical date unless both are partitioned alike. `execution_delta` / `execution_date_fn` need a partition mapping. For job-level coordination only: `event_automation` `run_status` trigger with `launch_job` (fires on any run of the job; cannot wait for one task). Custom `allowed_states` / `failed_states` and a sensor in the middle of a DAG need a decision-record line |
| `TriggerDagRunOperator` | Asset dependency plus an automation condition; with no `conf`, `event_automation` (`run_status: SUCCESS` on this job, `launch_job` the other, also across code locations); with `conf`, a `run_status_sensor` yielding `RunRequest(run_config=...)` | JUDG | `wait_for_completion` is not reproduced (separate run). `reset_dag_run`, `logical_date` and `poke_interval` have no counterpart: declare them |
| Kafka / message-queue asset watcher (`AssetWatcher(trigger=MessageQueueTrigger("kafka://..."))`), `AwaitMessageSensor` | `kafka_monitor` sensor (offsets in its cursor; launches `job_name` per poll, messages as op config under `op_name` or a run tag), or a `@dg.sensor` polling with `kafka_resource` | JUDG | `apply_function` filtering moves into the job's first step; the trigger's async loop is not reproduced |

## Behaviour

| Airflow | Dagster | Class | Notes |
|---|---|---|---|
| `retries`, `retry_delay`, `retry_exponential_backoff` | `dg.RetryPolicy(max_retries=, delay=)` (no `backoff`: constant delay, Airflow's default); add `backoff=dg.Backoff.EXPONENTIAL` only for `retry_exponential_backoff` | MECH | Folded steps share one policy; registry fan-outs: `retry_backoff: fixed` |
| `pool`, `pool_slots` | `pool="<name>"` on the asset or op (not on a `graph_asset`: put it on its ops); limit via `dagster instance concurrency set` | MECH | `pool_slots > 1` and per-run limits have no one-to-one form |
| `max_active_tis_per_dag` | A pool of that size for the task | JUDG | Shared by every run |
| `max_active_tis_per_dagrun`, DAG `max_active_tasks` | Executor `tag_concurrency_limits` (multiprocess executor) on a tag the step carries, within one run; or the executor's `max_concurrent` for the whole run | JUDG | Per run, unlike a pool |
| `execution_timeout` | `timeout_seconds` on a component, `execution_timeout_seconds` on a `task_graph_job` step; in module style a deadline in the step (`signal.alarm`, a subprocess `timeout=`, the client's timeout) | MECH | |
| `sla`, `sla_miss_callback` | `freshness_policy` on the asset; the callback becomes an alert on freshness | JUDG | SLA measures from the scheduled start; freshness from the last materialization |
| XCom return value / TaskFlow argument | The asset's return value, read downstream as an input (IO manager) | MECH | |
| XCom pushed under a key | Return a dict keyed by those names, or materialization metadata for small observability values | JUDG | JSON values; keep large or sensitive values out of metadata |
| XCom pulled from another DAG | Dependency on that DAG's asset, read its latest value | JUDG | |
| Variables (`Variable.get`, `{{ var.value.x }}`, `{{ var.json.x }}`) | Environment variables or secrets (`dg.EnvVar`, `os.environ`) | MECH | Never commit values. `AIRFLOW_VAR_<KEY>` names ease the switch |
| Connections (`conn_id`, `BaseHook.get_connection`) | `ConfigurableResource` with `EnvVar` fields | JUDG | Names only in the repo |
| Jinja `{{ ds }}`, `{{ ds_nodash }}`, `{{ data_interval_start }}`, `{{ logical_date }}`, `macros.ds_add` | Partition key or partition time window of a time-partitioned asset | JUDG | An unpartitioned asset has only the run time, which is not the data interval. Say so |
| `{{ params.x }}`, DAG `params`, trigger with conf | A `dg.Config` class on the asset | MECH | |
| `user_defined_macros` | Plain constants or functions in the module | MECH | |
| `on_failure_callback` (task) | `@dg.failure_hook` (fires after the last attempt) | MECH | Keep the callback body; build the context dict it reads |
| `on_success_callback` (task) | `@dg.success_hook` | MECH | |
| `on_retry_callback` | Inside the step: call it on a failed attempt with retries left, then raise `dg.RetryRequested` | JUDG | Hooks do not fire on retries |
| `on_execute_callback` | First lines of the step | MECH | Runs on every attempt |
| DAG `on_failure_callback` / `on_success_callback` | `@dg.run_status_sensor(run_status=..., monitored_jobs=[job])` | MECH | After the run; needs the sensor daemon; no task context |
| `email_on_failure` | `run_failure_sensor`, created stopped | MECH | `email_on_retry` has no counterpart |
| Notifier (`BaseNotifier`) callbacks | Call its `notify(context)` logic from the hook | MECH | |
| `default_args` | Applied to every asset of the DAG (retries, owners, hooks) | MECH | |
| Owner | `owners=[...]` (email or `team:<name>`) | MECH | Skip Airflow's default `airflow` |

## Airflow runtime objects inside callables

These have no Dagster counterpart; rewrite the code that uses them.

| Airflow | Dagster | Class |
|---|---|---|
| `context["ti"]`, `get_current_context()` | `context: dg.AssetExecutionContext` (run id, partition key, log) | JUDG |
| `ti.xcom_push` / `ti.xcom_pull` | Return values and inputs (see Behaviour) | JUDG |
| `AirflowSkipException` | An optional output not yielded, or `airflow/state: skipped` metadata (`task_graph_job` also writes it as `task/state`; see control-flow.md) | JUDG |
| `AirflowFailException`, `AirflowSensorTimeout` | `raise dg.Failure(..., allow_retries=False)` (no retry, as Airflow) | MECH |
| `AirflowTaskTimeout`, any other exception | An ordinary exception: retried by the `RetryPolicy`, as Airflow retries it | MECH |
| `AirflowRescheduleException` | No counterpart (Dagster has no retry that does not count): a sensor, or a poll loop | JUDG |
| `BaseHook.get_connection(id)`, `Connection.get(id)` in a callable | Keep the callable, read the connection from `AIRFLOW_CONN_<ID>` (Airflow's URI or JSON form) with a small helper, failing loudly when unset; the native form is a resource with `EnvVar` fields, handed to the callable with `resources: {argument: resource_key}` where the component's schema has it | MECH |
| `DagRun`, `TaskInstance`, `XCom.get_many`, `@provide_session` with `session.query(...)` | `context.instance` (`get_runs`, `get_latest_materialization_event`), upstream asset values; a Variable or Connection query becomes an environment read | REDESIGN |
| `ObjectStoragePath("s3://...")` | `pathlib.Path` for local, `universal_pathlib.UPath` or a resource for object stores | MECH |
| `Asset` / `Dataset` objects, `outlet_events[...].extra` | Asset keys; extra becomes materialization metadata | MECH |

## Generated pipelines

| Source | Handling |
|---|---|
| dag-factory YAML | Read the YAML; migrate each generated DAG as above. When the same shape repeats many times, write one Dagster component (or a factory function) and one `defs.yaml` per instance |
| A Python function that builds DAGs in a loop | One factory function returning asset definitions; values the callable reads from the enclosing function become module constants |
| Cosmos | See the dbt row and providers-and-factories.md, Cosmos |
| Blueprint (`class X(Blueprint[Config])`, `*.dag.yaml` with `steps`) | Already a config-driven template: one component, one instance per YAML (providers-and-factories.md, DAG factories) |
| Jinja-heavy or computed DAGs | A text read may miss them; compare your DAG count with the instance's (`airflow dags list`) |
