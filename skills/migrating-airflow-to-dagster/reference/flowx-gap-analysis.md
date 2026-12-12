# Gap analysis: this skill vs Databricks flowx (December 2026)

**flowx** (https://github.com/databricks-solutions/flowx, Apache-2.0, in the `databricks-solutions` org; docs at https://databricks-solutions.github.io/flowx/) converts Apache Airflow DAGs and Azure Data Factory pipelines to Databricks Lakeflow Jobs, packaged as Declarative Automation Bundles (`databricks.yml`, `resources/jobs/*.yml`, notebooks). It ships as agent skills, a Claude Code plugin, and an MCP server that can run as a Databricks App. The repos and docs don't say whether Databricks officially supports it. It is young and active (about 170 commits).

Its Airflow coverage table is at https://github.com/databricks-solutions/flowx/blob/main/skills/flowx-convert/sources/airflow-coverage.md. The claims below come from its public README, docs and coverage table, read in December 2026. Nothing was installed or run. Earlier passes adopted several flowx ideas (own implementations, credited in `README.md` and `converter-triage.md` passes 22 and 25).

## How the two approaches differ

| | flowx | this skill |
|---|---|---|
| Target | Databricks Lakeflow Jobs (DAB YAML + notebooks) | Dagster assets, components, schedules, sensors; registry components first |
| Reading the DAGs | static `ast` walk only; "anything the static walk can't see, it can't convert" | static `ast` by default (`static_ir.py`); an **opt-in** guarded execution path (`airflow_ir.py --execute`, `exec_guard.py`) for factories and runtime-built DAGs |
| Translation | deterministic translators, then an LLM "agentic" fix of single-task leaf gaps | deterministic converter (`convert_ir.py`), then a spec-driven rewrite route for whole DAGs with nine acceptance gates (`accept_rewrite.py`) |
| Running anything | never runs the source DAGs or the output; validation is `databricks bundle validate` | **runs, on a safe ladder** (`safe-validation.md`): static load with inert placeholders, generated tests and stand-in parity with the network blocked, then opt-in staging runs and read-only output comparison behind a production guard |
| Loud failure | unsupported construct becomes a placeholder notebook that raises `NotImplementedError` | same principle (`AIRFLOW-CAVEAT` stubs, hard rules 1 and 2), plus every unit in a manifest that must end `complete` or `deferred (reason)` |

## What flowx does that this skill does not (or did not)

| flowx | Status here |
|---|---|
| ADF as a second source, one shared Pipeline IR | not in scope (Airflow only) |
| MCP server / Databricks App delivery, Genie Code | not in scope; this skill runs in Claude Code with `dg` |
| `DatabricksNotebookOperator`, `DatabricksSql*`, `DatabricksCopyInto` converted | **closed in this change** for Notebook, Task and SQL operators, on registry `databricks_jobs_resource` / `databricks_sql_resource` (`reference/databricks.md`). `DatabricksCopyIntoOperator` and the Databricks sensors are reported stubs with the target named |
| Named Databricks arguments (`notebook_task=`, `new_cluster=`, ...) merged into the run body | **closed** (the static path used to submit an empty body); `databricks_conn_id` from `default_args` is applied as Airflow does (`static_ir.conn_defaults`) |
| `.expand()` over a literal list read statically | already read; **widened**: a mapped call passed as another task's argument (`combine(fetch.expand(x=LIST))`) is now followed, where it used to fall back to execution |
| File and table sensors become Lakeflow `file_arrival` / `table_update` **triggers** (not polling) | **closed, and wider than flowx**: when every root task is a file, S3, GCS, SQL, HTTP, date-time, Bash or Python sensor, an unscheduled DAG gets an arrival sensor (`airflow_arrival_sensor`, one run per arrival, created stopped) and a cron-scheduled DAG a trigger sensor in place of its schedule (`airflow_gated_schedule`, the tick's logical date kept); no worker waits (`conversion.md`, "Sensors as triggers"). flowx triggers only file and table sensors, and only in unscheduled DAGs. Sensors after other tasks still poll in the run |
| Native backfill parameter (`{{backfill.iso_datetime}}`) and interval macros computed by a generated first task | partly: macros are rebuilt from run tags; `catchup=True` is a **degraded caveat** by default, with `--mapping partitions` / `partitions.md` for partitioned backfills. Making partitions the default for catchup DAGs is a follow-up |
| Per-pipeline complexity report (`profile_report.csv`) and `inventory.json` coverage counts | equivalent: `inventory.py` (MECH / JUDG / REDESIGN per unit), `plan.py` (pattern, complexity bucket, wave, effort), `report.json` (converted / stub / degraded per task) |
| Reconciliation audit that blocks output on unexplained loss | equivalent: `reconcile.py` against Airflow's own view, `status.py summary` exits nonzero on any unit not `complete` or `deferred` |
| Multiple bundle layouts and ordered deploy | not applicable (Dagster code locations; `dg` deploy) |

## All DAGs, not only Databricks: family by family

flowx converts every Airflow DAG to Databricks Lakeflow Jobs, whatever the DAG runs: Python, shell, SQL on any database, Hive, Spark and Dataproc, dbt, sensors and schedules. Its coverage table was compared row by row with this skill on `examples/general_dags/` (eight files, ten DAGs, one or more per family). The numbers below are from that corpus.

| Family | flowx | This skill |
|---|---|---|
| `PythonOperator`, TaskFlow, XCom | notebook task; values via `taskValues`; callables reading `**context`, `ti` or XCom become placeholders | assets or ops; context, XCom and `Variable.get` are carried by the runtime shims |
| `PythonVirtualenvOperator`, `ExternalPythonOperator` | notebook with `%pip install` | in-process, with requirements merged into the project's (degraded caveat), or Pipes for an external interpreter |
| `BranchPythonOperator`, `ShortCircuitOperator`, `@task.branch` | failing placeholder | converted, as a graph with the branch and skip semantics; a lambda callable is now read statically |
| `BashOperator`, `SSHOperator` | `%sh` notebook; reads `.sh` from the DAG folder; names unset variables and missing programs | shell component or `run_shell`; same checks (scripts copied, unset variables and missing programs named); `SSHOperator` on `ssh_resource` |
| dbt in `BashOperator`, dbt operators, Cosmos | `dbt_task` / dbt factory job | `dbt_command_resource` for parsed command lines, `DbtProjectComponent` for Cosmos; **new**: the staging guard refuses `--target prod` and the profile default |
| SQL operators (`SQLExecuteQueryOperator`, Postgres, MySQL, ...), `.sql` files | `sql_task` with Jinja as parameters | `sql_url_resource` with the template rendered as Airflow renders it (**fixed**: the registry path sent `{{ ds }}` unrendered) |
| `HiveOperator`, `.hql` files | `sql_task` | **new**: HiveServer2 through PyHive on `sql_url_resource`; Hive CLI settings and `${hiveconf:}` are refused with the reason |
| `SparkSubmitOperator` | Spark task | `spark_submit_resource` |
| Dataproc (create, submit, delete, batches) | routed by payload key; the cluster lifecycle is absorbed into Jobs compute | **new in generated Python**: `dataproc_resource` calls; the create -> job -> delete lifecycle is folded into the job step in both outputs (create first, delete in a `finally`, so a failed job still removes the cluster, as Airflow's `all_done` teardown does) where the removal gate allows |
| EMR, Athena, Redshift Data, BigQuery DDL, Pub/Sub, GCS and S3 buckets | placeholders (not in its table) | **new in generated Python**: their registry resources (they converted only with `--output components` before) |
| Teradata / BTEQ | gap carrying the script | plain SQL and BTEQ dot-commands on `sql_url_resource`; blocking constructs named |
| File sensors (S3, GCS, local) | `file_arrival` trigger when the sensor gates the whole DAG, else polling | **trigger sensor** when the sensors are the roots of a scheduled DAG, else a polling step (**fixed**: the legacy `google_cloud_conn_id` was ignored and `google_cloud_default` polled) |
| `SqlSensor` | `table_update` trigger or polling | **new**: on `sql_url_resource.get_first` (shims: the driver directly), Airflow's default truth test and `fail_on_empty`; a trigger sensor or a polling step, as for file sensors |
| SQL check operators (`SQLCheckOperator`, `SQLValueCheckOperator`, `SQLThresholdCheckOperator`, `SQLIntervalCheckOperator`) | placeholder | **new**: a step that runs the provider's own check logic (common-sql 1.21.0: first row truthy, value and tolerance, thresholds as numbers or queries, ratio against `days_back`) over the connection's URL and fails the run as the task fails; `retry_on_failure=False` is a failure that is not retried. The registry's `sql_check` component is the asset-check form of `SQLCheckOperator` once the check is attached to the asset it guards |
| `PostgresHook`, `MySqlHook` in callables and operator classes | placeholder | **new**: runtime shims over `sql_url_resource` (`run`, `get_records`, `get_first`, `get_pandas_df`, `insert_rows`, `get_conn`, `get_sqlalchemy_engine`, `get_uri`; Postgres `copy_expert` / `bulk_load` / `bulk_dump`) |
| `HttpSensor` | polling notebook | polling step on `http_resource` (**fixed**: under the registry default it failed to compile) |
| `DateTimeSensor`, `TimeSensor`, `TimeDeltaSensor` | placeholder for the time sensors | **new** for `DateTimeSensor` (rendered target, UTC for a naive time); the other two were already converted |
| `ExternalTaskSensor` | placeholder | a dependency on the other DAG's asset where the shape allows |
| `TriggerDagRunOperator`, `EmailOperator` | `run_job_task`; placeholder for email | launches the target job; `smtp_resource` |
| Schedules, `dagrun_timeout`, `max_active_runs`, `depends_on_past`, `catchup` | Quartz cron anchored to `start_date`; timeout and concurrency on the Job; `depends_on_past` a placeholder | cron schedules; `dagster/max_runtime`; run-queue limits (a `dagster.yaml` snippet); `depends_on_past` checked by failing the step; `catchup` a degraded caveat (follow-up below) |
| Module constants, factories, `globals()` loops | literal constants, a narrow factory shape, bounded `globals()` loops | same, plus **new**: tuple-unpacked and chained constants (`A, B = "x", "y"`); other factories through the guarded execution path |

**Measured on `examples/general_dags/`:**

| | Converted | Needed execution | Stubs |
|---|---|---|---|
| Before | 8 of 10 DAGs | 2 | 3 tasks |
| After | 10 of 10 DAGs | 0 | 0 |

The output passes `safe_validate.py --level mock`:
- `dg check defs`: 35 assets, 10 jobs, 9 resources, 10 schedules;
- generated tests: 40 passed, 10 skipped.

flowx was not run on the same corpus: installing it in this environment was not approved, so its column comes from its published coverage table.

## What this skill does that flowx does not

- **Runs and compares, safely.** flowx has no way to execute a migrated job and compare it with the original. Here: generated pytest per DAG, the stand-in parity harness (task states, values, calls and commands), and now level-2 staging runs and level-3 read-only output comparison (`compare_outputs.py`). All sit behind `prod_guard.py`, which refuses production and unknown targets unless the user confirms that exact target.
- **Constructs flowx leaves as placeholders or does not address:** pools (`pool=` and concurrency limits), `on_failure_callback` and other callbacks (hooks and run-status sensors), SLAs (`af_sla_check`), runtime branching (`BranchPythonOperator`, `@task.branch`, short-circuit), all trigger rules, `ExternalTaskSensor` (some shapes), `@task_group`, mapped task groups, setup/teardown, Datasets/Assets without Databricks table metadata, Connections (resources by name, never values), Variables (`AIRFLOW_VAR_*`), and DAG factories through the guarded execution path.
- **Components first.** Service-calling operators use registry components even in generated Python (`--service-calls registry`, new). Shell, Python, container, dbt (Cosmos) and Soda tasks become asset components with `--output components`. When a component is missing something the converter needs, the component gets fixed (dagster-component-templates e7ef1e9 added the remaining RunNow fields, workspace-URL hostnames and `execute()` to the Databricks resources).
- **Incremental tiers:** observe and bridge with Airlift before a native rewrite, so Airflow stays authoritative until parity is shown.
- **Measured claims:** corpus measurements (static-vs-runtime agreement, converter pass rates with denominators) in `converter-triage.md`.

## Head-to-head run on `examples/general_dags/`

flowx 0.1.0 (source at 9115388, 2026-11-19) was installed in a scratch environment, and its offline phases were run on the same ten DAGs:
- `python -m flowx.adapter discover --source airflow` and `convert --source airflow`;
- nothing deployed, no workspace contacted.

This corpus is mostly non-Databricks operators. That is where a Databricks-only target has the least to offer, so it measures breadth, not flowx's Databricks path.

| DAG | flowx: converted tasks / placeholders | this skill (default Python output) |
|---|---|---|
| warehouse_daily (SQL, Postgres, Bash) | 0 / 4 | converted, no stubs |
| clickstream_hourly (Hive, Spark submit, MySQL) | 0 / 3 | converted, no stubs |
| dataproc_etl (create, submit, delete) | 0 / 3 | converted; lifecycle folded into one step |
| landing_zone (S3, GCS, file, SQL, date-time sensors) | 0 / 7 | converted, no stubs |
| dbt_nightly (Bash dbt, TriggerDagRun, Email) | 0 / 5 | converted, no stubs |
| crm_sync (virtualenv, external Python, @task) | 2 notebooks / 3 | converted, no stubs |
| ml_features (short-circuit, branch, KubernetesPod, SSH) | 0 / 5 | converted, no stubs |
| ingest_hubspot / _stripe / _zendesk (one generator) | not produced (`unsupported_dag_generator`) | converted, three DAGs |

So flowx produced 2 runnable tasks out of 37; this skill converted all ten DAGs. Its schedules are emitted paused while placeholders remain.

What flowx reports that is worth keeping as a check here:
- **Unconsumed operator arguments.** Example: `conn_id` on `load_daily_orders`, an argument the generated task does not use.
- **Unresolved templates.**
- **Deployment-dependent defaults it names explicitly.** No timezone means Airflow's `[core] default_timezone` applies; no `max_active_runs` means the deployment's `max_active_runs_per_dag`.

## Open gaps (follow-ups)

1. Sensors after other tasks: done as an opt-in (`--sensor-triggers split`: two jobs, the second started by a sensor once the first run succeeded and the sensors are met; `reference/conversion.md`). Still open: making it the default, sensors alongside other tasks (no clean cut), and sensors that wait on an upstream asset as `AutomationCondition`s.
2. `catchup=True` as partitions is done as an opt-in (`--catchup partitions`: cron-aligned partitions from `start_date`, a backfill plan in the report); still open: partitioned DAGs with mapped, branching or sensor steps, and making it the default.
3. `--output components` keeps only the blocking task as a Python step when the reason is that task's own (done: `dbt_nightly` moved, 4 of 10 example DAGs are components). Still whole-DAG Python: XComs between tasks, trigger rules, mapped tasks, pools, and DAGs whose only task blocks.
4. `DatabricksWorkflowTaskGroup` is done: one step that submits the group as one multi-task Databricks run (`reference/databricks.md`); still open: shared job clusters (a job created from a bundle and run with `run_now_and_wait`).
5. Done in 0.10.222: the Databricks SQL plan calls `databricks_sql_resource.execute()` (rows as the step value, a workspace URL accepted), RunNow carries every run-now field, and `VERIFIED_IN` is 0.10.222.
