from datetime import datetime, timedelta
from airflow import DAG
from airflow.providers.amazon.aws.sensors.s3 import S3KeySensor
from airflow.providers.google.cloud.sensors.gcs import GCSObjectExistenceSensor
from airflow.sensors.filesystem import FileSensor
from airflow.providers.common.sql.sensors.sql import SqlSensor
from airflow.sensors.date_time import DateTimeSensor
from airflow.sensors.time_delta import TimeDeltaSensor
from airflow.operators.python import PythonOperator

def load(**context):
    print("loading", context["ds"])

with DAG("landing_zone", start_date=datetime(2024, 1, 1), schedule="@daily", catchup=False) as dag:
    s3 = S3KeySensor(task_id="wait_s3", bucket_name="acme-landing", bucket_key="orders/{{ ds }}/_SUCCESS", aws_conn_id="aws_dev", mode="reschedule", poke_interval=300, timeout=6 * 3600)
    gcs = GCSObjectExistenceSensor(task_id="wait_gcs", bucket="acme-landing-gcs", object="events/{{ ds }}.json", google_cloud_conn_id="gcp_dev")
    local = FileSensor(task_id="wait_file", filepath="/data/in/{{ ds }}.csv", fs_conn_id="fs_default", poke_interval=60)
    ready = SqlSensor(task_id="wait_upstream_table", conn_id="warehouse", sql="SELECT count(*) FROM etl_status WHERE ds='{{ ds }}' AND done")
    at7 = DateTimeSensor(task_id="wait_until_7", target_time="{{ data_interval_end.replace(hour=7) }}")
    delay = TimeDeltaSensor(task_id="settle", delta=timedelta(minutes=15))
    go = PythonOperator(task_id="load", python_callable=load)
    [s3, gcs, local, ready, at7] >> delay >> go
