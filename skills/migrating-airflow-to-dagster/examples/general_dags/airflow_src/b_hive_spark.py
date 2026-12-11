from datetime import datetime
from airflow import DAG
from airflow.providers.apache.hive.operators.hive import HiveOperator
from airflow.providers.apache.spark.operators.spark_submit import SparkSubmitOperator
from airflow.providers.mysql.operators.mysql import MySqlOperator

with DAG("clickstream_hourly", start_date=datetime(2024, 1, 1), schedule="@hourly", catchup=False, tags=["hive"]) as dag:
    part = HiveOperator(task_id="add_partition", hive_cli_conn_id="hive_cli",
                        hql="ALTER TABLE web.clicks ADD IF NOT EXISTS PARTITION (dt='{{ ds }}', hr='{{ logical_date.strftime(\"%H\") }}')")
    sessionize = SparkSubmitOperator(task_id="sessionize", conn_id="spark_yarn", application="/jobs/sessionize.py",
                                     application_args=["--date", "{{ ds }}"], conf={"spark.executor.memory": "4g"}, num_executors=10)
    publish = MySqlOperator(task_id="publish_counts", mysql_conn_id="reporting",
                            sql="REPLACE INTO hourly_sessions SELECT '{{ ts }}', COUNT(*) FROM staging_sessions")
    part >> sessionize >> publish
