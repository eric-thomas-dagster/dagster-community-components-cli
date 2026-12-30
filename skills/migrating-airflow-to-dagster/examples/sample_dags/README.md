# Sample DAGs: Databricks, task groups and branching, mapping and datasets, sensors and a SubDAG

Four realistic Airflow files (six DAGs, 20 tasks) run through the default pipeline, which never executes DAG code, and then through the safe validation ladder. `converted/` is what the converter wrote, with the report and the validation result. `runtime.py` is left out because it is regenerated on every run.

| File | What it exercises | Result |
|---|---|---|
| `databricks_lakehouse.py` | `DatabricksSubmitRunOperator` with named `spark_python_task=` / `new_cluster=`, `DatabricksRunNowOperator` with `job_id=` / `notebook_params=`, `DatabricksNotebookOperator`, `DatabricksSqlOperator` with `sql_endpoint_name`, `databricks_conn_id` in `default_args`, pools, retries, `on_failure_callback`, an SLA | converted, no stubs: registry `databricks_jobs_resource` and `databricks_sql_resource` under keys `databricks_dev__jobs` / `databricks_dev__sql`; the callback is a hook and the SLA an `af_sla_check`; 19 degraded caveats stated (UNVERIFIED against a live workspace, the warehouse looked up by name, rows not passed on) |
| `orders_taskgroup_branching.py` | TaskFlow XCom, `@task_group`, `BranchPythonOperator` on a Variable, `none_failed_min_one_success`, `SQLExecuteQueryOperator`, DAG-level SLA, `catchup=True`, a timezone | converted, no stubs: the SQL runs on registry `sql_url_resource` (`warehouse_dev__sql`); `catchup=True` is a stated caveat (partitions for backfill) |
| `dynamic_mapping_datasets.py` | `fetch.expand(region=REGIONS)` passed straight into another task, a pool, a Dataset outlet, a consumer DAG scheduled on that Dataset | both DAGs converted (the producer used to fall back to execution); the consumer runs on `AutomationCondition.eager()` |
| `sensors_and_legacy.py` | `S3KeySensor`, `ExternalTaskSensor`, `CronTriggerTimetable`, a `SubDagOperator` built by a factory | **deferred, loudly**: the SubDAG factory needs the opt-in guarded execution path (`airflow_ir.py --execute` in a sandbox, merged with `static_ir.py --merge-runtime`); the report names the line and the reason |

The files in `converted/` are a recorded run of an earlier converter version. Today the converter writes `databricks_resource` where they use the deprecated `databricks_jobs_resource`.

## Commands

```
python3 scripts/inventory.py examples/sample_dags/airflow_src --out manifest.json        # 27 units: JUDG 15, MECH 8, REDESIGN 4
python3 scripts/static_ir.py examples/sample_dags/airflow_src --out ir.json             # 4 DAGs read statically, 1 file needs execution (the SubDAG)
uvx create-dagster project samples_proj --uv-sync
python3 scripts/convert_ir.py ir.json --out-dir samples_proj/src/samples_proj/defs --report report.json    # 4 converted, 1 deferred
(cd samples_proj && uv pip install -r src/samples_proj/converted_requirements.txt pytest)
python3 scripts/safe_validate.py samples_proj --report report.json --level mock
```

## Evidence (`converted/safe_validate.json`)

- **Static level:** `dg check defs` passes. `dg list defs --json` reports 15 assets, 4 jobs, 3 resources (the registry resources), 3 schedules and 1 sensor. Two credential variables of the parent shell were removed, and the four variables the project reads (`DATABRICKS_DEV_HOST`, `DATABRICKS_DEV_TOKEN`, `DATABRICKS_DEV_HTTP_PATH`, `WAREHOUSE_DEV_URL`) were inert `.invalid` placeholders. No credential was used and nothing could be reached.
- **Mock level:** the generated tests ran under the execution guard: 17 passed, 3 skipped. The skips are visible: the materialize tests of the DAGs that call Databricks or a database stay skipped.
- **Staging level, not run** (no Databricks workspace here). `--level staging` with a `.env.staging` naming `adb-1.dev.acme.cloud.databricks.com` and `warehouse-staging.acme.internal` printed the plan (`dg launch --job databricks_lakehouse` on a temporary `DAGSTER_HOME`) and stopped without `--run`. With `acme-prod.cloud.databricks.com` and an unnamed `db1.acme.internal`, it refused with exit 3 and named both. `tests/test_databricks_and_safety.py` repeats these checks.

What this does not show: that the Databricks jobs, the notebook and the SQL behave the same as under Airflow. That needs level 2 against a dev workspace and level 3 (`compare_outputs.py`) against the Airflow run of the same date (`reference/safe-validation.md`).
