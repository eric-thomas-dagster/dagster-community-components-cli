from datetime import datetime
from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.operators.email import EmailOperator

DBT = "cd /opt/dbt/acme && dbt"
with DAG("dbt_nightly", start_date=datetime(2024, 1, 1), schedule="0 2 * * *", catchup=False) as dag:
    deps = BashOperator(task_id="dbt_deps", bash_command=f"{DBT} deps")
    run = BashOperator(task_id="dbt_run", bash_command="cd /opt/dbt/acme && dbt run --select tag:nightly --target prod")
    test = BashOperator(task_id="dbt_test", bash_command="cd /opt/dbt/acme && dbt test --select tag:nightly")
    downstream = TriggerDagRunOperator(task_id="trigger_reports", trigger_dag_id="warehouse_daily", wait_for_completion=False)
    mail = EmailOperator(task_id="mail", to="data@acme.io", subject="dbt nightly {{ ds }}", html_content="ok")
    deps >> run >> test >> [downstream, mail]
