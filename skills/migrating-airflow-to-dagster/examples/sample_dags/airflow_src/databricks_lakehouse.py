"""Nightly lakehouse refresh on Databricks: ingest with a one-off run, transform with an existing job, publish with a notebook, then a SQL check.

Typical of DAGs teams move off Airflow while staying on Databricks for compute."""
from datetime import datetime, timedelta

from airflow import DAG
from airflow.models import Variable
from airflow.providers.databricks.operators.databricks import (
    DatabricksNotebookOperator,
    DatabricksRunNowOperator,
    DatabricksSubmitRunOperator,
)
from airflow.providers.databricks.operators.databricks_sql import DatabricksSqlOperator


def notify_failure(context):
    print(f"lakehouse task failed: {context['task_instance'].task_id}")


CLUSTER = {"spark_version": "14.3.x-scala2.12", "node_type_id": "i3.xlarge", "num_workers": 2}

default_args = {
    "owner": "data-platform",
    "retries": 2,
    "retry_delay": timedelta(minutes=10),
    "on_failure_callback": notify_failure,
    "databricks_conn_id": "databricks_dev",
}

with DAG(
    dag_id="databricks_lakehouse",
    start_date=datetime(2024, 1, 1),
    schedule="30 2 * * *",
    catchup=False,
    max_active_runs=1,
    default_args=default_args,
    tags=["databricks", "lakehouse"],
) as dag:
    ingest = DatabricksSubmitRunOperator(
        task_id="ingest_raw_orders",
        run_name="ingest_raw_orders",
        new_cluster=CLUSTER,
        spark_python_task={"python_file": "dbfs:/jobs/ingest_orders.py", "parameters": ["--date", "{{ ds }}"]},
        pool="databricks_jobs",
    )

    transform = DatabricksRunNowOperator(
        task_id="transform_silver",
        job_id=4242,
        notebook_params={"run_date": "{{ ds }}"},
        pool="databricks_jobs",
    )

    publish = DatabricksNotebookOperator(
        task_id="publish_gold",
        notebook_path="/Repos/data/lakehouse/publish_gold",
        source="WORKSPACE",
        notebook_params={"run_date": "{{ ds }}"},
        existing_cluster_id="0101-123456-abcd123",
        sla=timedelta(hours=2),
    )

    check = DatabricksSqlOperator(
        task_id="check_gold_rowcount",
        sql="SELECT COUNT(*) FROM gold.orders WHERE order_date = '{{ ds }}'",
        sql_endpoint_name="dev-warehouse",
    )

    ingest >> transform >> publish >> check
