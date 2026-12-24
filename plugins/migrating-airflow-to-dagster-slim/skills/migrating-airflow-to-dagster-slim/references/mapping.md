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
| `EmptyOperator` / `DummyOperator` | Nothing: ordering is kept through asset deps. With `outlets` it is an asset carrying that key | MECH | |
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
| Custom timetable | Custom schedule function or sensor | REDESIGN | |
| `ContinuousTimetable` | A sensor that requests a run when none is in progress | MECH | |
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
| Transfer operators (`S3ToSnowflakeOperator`, `GCSToBigQueryOperator`, ...) | An asset using both resources, or an ingestion component | JUDG | Search the registry first |
| HTTP (`SimpleHttpOperator`, `HttpOperator`) | `requests` with a resource for the base URL and auth | MECH | |
| Email (`EmailOperator`), Slack | A resource call in an asset, or a run-status sensor when it is an alert | MECH | |
| `KubernetesPodOperator` | `dagster-k8s` (`PipesK8sClient` when the container speaks Pipes; `execute_k8s_job` otherwise) or a k8s job component | JUDG | |
| `DockerOperator`, `@task.docker` | `PipesDockerClient` (dagster-docker) | JUDG | Image needs `dagster-pipes` for Pipes |
| `PythonVirtualenvOperator`, `@task.virtualenv` | No per-step virtualenv built at run time. Run in the project environment and add the `requirements`; on a conflict, a separate code location, or a pre-built interpreter via Pipes | REDESIGN on conflicting pins | Declare the lost isolation |
| `ExternalPythonOperator`, `@task.external_python` | `PipesSubprocessClient` on that interpreter; arguments as `extras`, return value as a custom message | MECH | JSON only; the script cannot read the Airflow context |
| dbt (Cosmos `DbtDag`, `DbtTaskGroup`; `BashOperator` running `dbt`) | `dagster_dbt.DbtProjectComponent` (a `defs.yaml`) or `@dbt_assets` | MECH | Per-model assets and checks replace the Cosmos tasks. Map `ProfileConfig` to an `env_var()` `profiles.yml`; never copy a profiles file. Pin the dbt target to dev for validation |
| dbt Cloud, Fivetran, Airbyte operators | The official integration (`dagster-dbt` Cloud, `dagster-fivetran`, `dagster-airbyte`) | MECH | |
| Databricks (`DatabricksRunNowOperator`, `DatabricksSubmitRunOperator`, notebook, SQL) | `dagster-databricks` (Pipes or job client) or the registry's `databricks_resource` (`run_now_and_wait`, `submit_run_and_wait`) | JUDG | |
| Spark submit, EMR, Dataproc (create cluster, submit, delete) | Pipes clients or resources; fold create/delete around the job (`try/finally`) | JUDG | |
| `BranchPythonOperator`, `@task.branch` | Optional outputs (`multi_asset` with `AssetOut(is_required=False)`) or a branch op in a `graph_asset` | MECH to JUDG | See control-flow.md |
| `ShortCircuitOperator`, `@task.short_circuit` | Always-materialized decision asset plus a skippable marker | MECH to JUDG | See control-flow.md |
| `@task.run_if(cond)` / `@task.skip_if(cond)` | The condition evaluated first in the step; skip as a short circuit | MECH | |
| Dynamic mapping (`.expand`, `.expand_kwargs`, `.partial().expand`) | `DynamicOut` + `.map()` + `.collect()` in a `graph_asset`; static partitions when the list is a literal set of independent keys; dynamic partitions when items are tracked units | REDESIGN | One partitioned or mapped asset, not N assets |
| Mapped task group (`@task_group` + `.expand`) | A `@dg.graph` mapped over the items | REDESIGN | Do not unroll into one asset per item |
| `trigger_rule` other than `all_success` | In a job of bash / Python tasks: `task_graph_job` `trigger_rule`; otherwise see control-flow.md | JUDG | Between separate assets Dagster only does `all_success` |
| Setup / teardown tasks | Ops in a job whose executor sets `require_upstream_step_success: false`, workers yielding a `done` signal first (control-flow.md); else teardown op plus `failure_hook`; a resource with `teardown_after_execution` when the pair only opens and closes a connection or client (per step, no step state); `try/finally` when all share one step | JUDG | Airflow runs the teardown after a failed worker; Dagster does not run steps below a failure |
| `LatestOnlyOperator` | Drop it, with a note | JUDG | A schedule does not catch up, but a backfill you launch still runs everything |
| `ExternalTaskMarker` | Drop it, with a note | MECH | |
| User-defined operator (`BaseOperator` subclass in `plugins/`) | Its `execute` body as a plain function called by the asset; `self.x` becomes a parameter; render its `template_fields` first | MECH when plain Python | No `BaseOperator` shim. A class using Airflow hooks or `DagBag` is JUDG |
| Deferrable operators (`self.defer(...)`) | The wait becomes a sensor, or a blocking call in the step | JUDG | No triggerer in Dagster |
| Lambda callables | A named function | MECH | |

## Sensors and cross-DAG

| Airflow | Dagster | Class | Notes |
|---|---|---|---|
| Sensor at the start of a DAG (`S3KeySensor`, `FileSensor`, `HttpSensor`, `PythonSensor`, ...) | A `@dg.sensor` that checks the condition and yields `RunRequest` | JUDG | The wait moves outside the run: no timeout state |
| Sensor in the middle of a DAG, short wait | A poll loop in the asset: check, sleep `poke_interval`, fail after `timeout` (skip with `soft_fail`) | MECH | Holds the worker like `mode="poke"` |
| Sensor waiting on an async external job | Asset A submits and returns the job id; a sensor polls and requests the run of asset B | REDESIGN | Or Dagster Pipes |
| `ExternalTaskSensor` | Dependency on the other DAG's asset plus `AutomationCondition.eager()` | JUDG | Not the same logical date unless both are partitioned alike. `execution_delta` / `execution_date_fn` need a partition mapping |
| `TriggerDagRunOperator` | Asset dependency plus an automation condition; with `conf`, a `run_status_sensor` yielding `RunRequest(run_config=...)` | JUDG | `wait_for_completion` is not reproduced (separate run) |
| Kafka / message-queue asset watcher | A sensor polling the topic | JUDG | |

## Behaviour

| Airflow | Dagster | Class | Notes |
|---|---|---|---|
| `retries`, `retry_delay`, `retry_exponential_backoff` | `dg.RetryPolicy(max_retries=, delay=)` (no `backoff`: constant delay, Airflow's default); add `backoff=dg.Backoff.EXPONENTIAL` only for `retry_exponential_backoff` | MECH | Folded steps share one policy; registry fan-outs: `retry_backoff: fixed` |
| `pool`, `pool_slots` | `pool="<name>"` on the asset or op (not on a `graph_asset`: put it on its ops); limit via `dagster instance concurrency set` | MECH | `pool_slots > 1` and per-run limits have no one-to-one form |
| `max_active_tis_per_dag` | A pool of that size for the task | JUDG | Shared by every run |
| `execution_timeout` | A deadline in the step (`signal.alarm`, a subprocess `timeout=`, the client's timeout) | MECH | |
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
| `AirflowFailException` | `raise dg.Failure(..., allow_retries=False)` | MECH |
| `DagRun`, `TaskInstance`, `XCom.get_many`, `@provide_session` with `session.query(...)` | `context.instance` (`get_runs`, `get_latest_materialization_event`), upstream asset values; a Variable or Connection query becomes an environment read | REDESIGN |
| `ObjectStoragePath("s3://...")` | `pathlib.Path` for local, `universal_pathlib.UPath` or a resource for object stores | MECH |
| `Asset` / `Dataset` objects, `outlet_events[...].extra` | Asset keys; extra becomes materialization metadata | MECH |

## Generated pipelines

| Source | Handling |
|---|---|
| dag-factory YAML | Read the YAML; migrate each generated DAG as above. When the same shape repeats many times, write one Dagster component (or a factory function) and one `defs.yaml` per instance |
| A Python function that builds DAGs in a loop | One factory function returning asset definitions; values the callable reads from the enclosing function become module constants |
| Cosmos | See the dbt row |
| Jinja-heavy or computed DAGs | A text read may miss them; compare your DAG count with the instance's (`airflow dags list`) |
