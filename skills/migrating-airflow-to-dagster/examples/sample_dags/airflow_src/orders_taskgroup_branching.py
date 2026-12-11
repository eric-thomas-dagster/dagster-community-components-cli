"""Orders pipeline: TaskFlow XCom, a TaskGroup, branching on a Variable, a trigger rule join, an SQL load and an SLA."""
from datetime import datetime, timedelta

import pendulum
from airflow.decorators import dag, task, task_group
from airflow.models import Variable
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import BranchPythonOperator
from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator


def choose_path(**context):
    return "full_refresh" if Variable.get("orders_full_refresh", default_var="false") == "true" else "incremental"


@dag(
    dag_id="orders_taskgroup_branching",
    schedule="0 6 * * *",
    start_date=pendulum.datetime(2024, 1, 1, tz="America/New_York"),
    catchup=True,
    default_args={"owner": "analytics", "retries": 1, "retry_delay": timedelta(minutes=5), "sla": timedelta(hours=1)},
    tags=["orders"],
)
def orders_taskgroup_branching():
    @task
    def extract(ds=None):
        return [{"id": 1, "amount": 10.0, "ds": ds}, {"id": 2, "amount": 32.5, "ds": ds}]

    @task_group(group_id="clean")
    def clean(rows):
        @task
        def drop_nulls(rows):
            return [r for r in rows if r["amount"] is not None]

        @task
        def add_tax(rows):
            return [{**r, "amount_with_tax": round(r["amount"] * 1.08, 2)} for r in rows]

        return add_tax(drop_nulls(rows))

    branch = BranchPythonOperator(task_id="choose_path", python_callable=choose_path)
    full = EmptyOperator(task_id="full_refresh")
    incr = EmptyOperator(task_id="incremental")

    load = SQLExecuteQueryOperator(
        task_id="load_orders",
        conn_id="warehouse_dev",
        sql="INSERT INTO analytics.orders_daily SELECT * FROM staging.orders WHERE ds = '{{ ds }}'",
        trigger_rule="none_failed_min_one_success",
    )

    @task
    def summarize(rows):
        total = sum(r["amount_with_tax"] for r in rows)
        print(f"total={total}")
        return total

    cleaned = clean(extract())
    cleaned >> branch >> [full, incr] >> load
    load >> summarize(cleaned)


orders_taskgroup_branching()
