from datetime import datetime, timedelta
from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.providers.common.sql.operators.sql import SQLExecuteQueryOperator
from airflow.providers.postgres.operators.postgres import PostgresOperator

with DAG(
    "warehouse_daily",
    start_date=datetime(2024, 1, 1),
    schedule_interval="0 6 * * *",
    catchup=False,
    template_searchpath=["/opt/airflow/dags/sql"],
    dagrun_timeout=timedelta(hours=2),
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5), "email": ["data@acme.io"], "email_on_failure": True},
) as dag:
    load = SQLExecuteQueryOperator(task_id="load_daily_orders", conn_id="warehouse", sql="sql/daily_orders.sql")
    vacuum = PostgresOperator(task_id="vacuum", postgres_conn_id="warehouse", sql="VACUUM ANALYZE mart.daily_orders;", autocommit=True)
    export = BashOperator(task_id="export", bash_command="scripts/export.sh {{ ds_nodash }}")
    notify = BashOperator(task_id="notify", bash_command='curl -s -X POST "$SLACK_URL" -d "{\"text\": \"done {{ ds }}\"}"')
    load >> vacuum >> export >> notify
