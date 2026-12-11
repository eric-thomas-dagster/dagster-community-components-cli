# General DAGs: the non-Databricks families flowx converts

flowx converts every Airflow DAG to Databricks Lakeflow Jobs, not only Databricks operators. These eight files, which define ten DAGs, cover the operator families its Airflow coverage table lists, so each family can be checked here against what this skill does. They are converted to Dagster with the default pipeline: the static reader, `--service-calls registry`, Python output. Nothing in them reaches a database, a cluster or a cloud service.

| File | What it exercises | Result |
|---|---|---|
| `a_bash_sql_files.py` | `SQLExecuteQueryOperator` with a `.sql` template file, `PostgresOperator` with `autocommit`, a `BashOperator` running a `.sh` script from the DAG folder, a command reading `$SLACK_URL`, `template_searchpath`, `dagrun_timeout`, `max_active_runs`, retries, failure email | converted. The SQL runs on registry `sql_url_resource` with `{{ ds }}` **rendered**. The script is copied into the project. The unset variable and the `curl` dependency are named. `dagrun_timeout` becomes `dagster/max_runtime`. |
| `b_hive_spark.py` | `HiveOperator` with templated HQL, `SparkSubmitOperator`, `MySqlOperator` | converted. Hive now runs through HiveServer2 (PyHive, a `hive://` URL) on `sql_url_resource`. It used to be a stub. Spark runs on `spark_submit_resource`. |
| `c_dataproc.py` | `DataprocCreateClusterOperator` / `SubmitJobOperator` (PySpark) / `DeleteClusterOperator` with `trigger_rule=all_done`, module constants unpacked as a tuple, a templated cluster name | converted. Before this change it was deferred to execution and the three operators were stubs. Now it is read statically, and the three operators call `dataproc_resource` in a graph that keeps the `all_done` teardown. The cluster name is rendered. |
| `d_sensors.py` | `S3KeySensor`, `GCSObjectExistenceSensor` (legacy `google_cloud_conn_id`), `FileSensor`, `SqlSensor`, `DateTimeSensor`, `TimeDeltaSensor` | converted. `SqlSensor` and `DateTimeSensor` were stubs. The GCS sensor now polls the DAG's own `gcp_dev` connection: it used to fall back to `google_cloud_default`. The five root sensors of `landing_zone` gate its schedule: a trigger sensor checks them for each tick and starts the run once all are met (`TimeDeltaSensor`, after them, still polls in the run). |
| `e_dbt_cli.py` | `dbt deps/run/test` in `BashOperator`s (one built with an f-string), `--target prod`, `TriggerDagRunOperator`, `EmailOperator` | converted. The dbt commands run on `dbt_command_resource` and email on `smtp_resource`. The staging guard now refuses the `prod` target and any step without a target, unless the env file sets `AIRFLOW_MIGRATION_DBT_TARGET`. |
| `f_taskflow_venv.py` | TaskFlow XCom, `Variable.get`, `params`, `@task.virtualenv`, `PythonVirtualenvOperator`, `ExternalPythonOperator`, a timezone-aware cron | converted. The virtualenv tasks run in the project's environment, and their requirements are merged into the project's. |
| `g_factory_legacy.py` | a `globals()` factory loop over three sources, Airflow 1.10 import paths, `depends_on_past`, `{{ prev_ds }}` | converted: three DAGs. The legacy imports are flagged by `inventory.py`. |
| `h_k8s_branch.py` | `ShortCircuitOperator` with a lambda, `BranchPythonOperator`, `KubernetesPodOperator` x2, `none_failed_min_one_success`, `SSHOperator`, a `timedelta` schedule, `catchup=True` | converted. Before this change it was deferred because of the lambda. The pods run through the Kubernetes shim (`k8s_job_asset` with `--output components`) and SSH on `ssh_resource`. |

## Measured here

- **Before this change:** 8 of 10 DAGs converted, 2 needed execution, and 3 tasks were stubs. Two regressions from the previous change surfaced in the same run. Templated SQL reached the database as literal `'{{ ds }}'` on the registry path. Every DAG with an `HttpSensor` failed to compile and was deferred.
- **After:** 10 of 10 DAGs converted, all read statically, with no stubs.
- **Load check:** `safe_validate.py --level mock` passes.
  - Static: `dg check defs` passes with 35 assets, 2 asset checks, 10 jobs, 9 resources and 10 schedules.
  - Mock: 40 generated tests passed and 10 skipped. The skipped tests are the materialize tests of the DAGs that call a database, a cluster or a cloud service.
- **Tests:** `scripts/tests/test_general_dags.py` repeats each of these checks.

What this does not show: the converted steps behave the same against the real services. That needs `--level staging` against dev or staging services, and `compare_outputs.py` (`reference/safe-validation.md`).

## Commands

```
python3 scripts/static_ir.py examples/general_dags/airflow_src --out ir.json
uvx create-dagster project general_proj --uv-sync
python3 scripts/convert_ir.py ir.json --out-dir general_proj/src/general_proj/defs --report report.json
(cd general_proj && uv pip install -r src/general_proj/converted_requirements.txt pytest)
python3 scripts/safe_validate.py general_proj --report report.json --level mock
```
