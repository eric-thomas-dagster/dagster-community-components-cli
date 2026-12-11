from datetime import datetime, timedelta
from airflow import DAG
from airflow.operators.bash_operator import BashOperator
from airflow.operators.dummy_operator import DummyOperator

SOURCES = {"stripe": "0 * * * *", "hubspot": "15 */2 * * *", "zendesk": "@daily"}

def create_dag(name, schedule):
    dag = DAG(f"ingest_{name}", schedule_interval=schedule, start_date=datetime(2023, 6, 1),
              default_args={"owner": "ingest", "depends_on_past": True, "retries": 1}, max_active_runs=1)
    with dag:
        start = DummyOperator(task_id="start")
        pull = BashOperator(task_id="pull", bash_command=f"python /opt/ingest/pull.py --source {name} --since {{{{ prev_ds }}}}")
        start >> pull
    return dag

for name, sched in SOURCES.items():
    globals()[f"ingest_{name}"] = create_dag(name, sched)
