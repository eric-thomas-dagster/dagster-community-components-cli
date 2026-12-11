"""Sensors, a timetable, an external-task wait and a legacy SubDAG: the constructs a converter should defer loudly rather than guess."""
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.operators.subdag import SubDagOperator
from airflow.providers.amazon.aws.sensors.s3 import S3KeySensor
from airflow.sensors.external_task import ExternalTaskSensor
from airflow.timetables.trigger import CronTriggerTimetable


def make_subdag(parent, child, args):
    sub = DAG(dag_id=f"{parent}.{child}", default_args=args, schedule=None)
    BashOperator(task_id="legacy_step", bash_command="echo legacy", dag=sub)
    return sub


args = {"owner": "ops", "start_date": datetime(2024, 1, 1)}

with DAG(
    dag_id="sensors_and_legacy",
    default_args=args,
    schedule=CronTriggerTimetable("0 7 * * 1-5", timezone="UTC"),
    catchup=False,
) as dag:
    wait_file = S3KeySensor(
        task_id="wait_for_export",
        bucket_name="acme-dev-landing",
        bucket_key="exports/{{ ds }}/done.flag",
        aws_conn_id="aws_dev",
        poke_interval=300,
        timeout=6 * 3600,
        mode="reschedule",
    )
    wait_upstream = ExternalTaskSensor(
        task_id="wait_for_orders",
        external_dag_id="orders_taskgroup_branching",
        external_task_id="load_orders",
        execution_delta=timedelta(hours=1),
        mode="reschedule",
    )
    legacy = SubDagOperator(task_id="legacy", subdag=make_subdag("sensors_and_legacy", "legacy", args))
    report = BashOperator(task_id="report", bash_command="echo report {{ ds }}")

    [wait_file, wait_upstream] >> legacy >> report
