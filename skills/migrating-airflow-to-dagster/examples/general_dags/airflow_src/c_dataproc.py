from datetime import datetime
from airflow import DAG
from airflow.providers.google.cloud.operators.dataproc import (
    DataprocCreateClusterOperator, DataprocSubmitJobOperator, DataprocDeleteClusterOperator)
from airflow.utils.trigger_rule import TriggerRule

PROJECT, REGION, CLUSTER = "acme-analytics-dev", "us-central1", "etl-{{ ds_nodash }}"
with DAG("dataproc_etl", start_date=datetime(2024, 1, 1), schedule="@daily", catchup=False) as dag:
    create = DataprocCreateClusterOperator(task_id="create_cluster", project_id=PROJECT, region=REGION, cluster_name=CLUSTER,
        cluster_config={"master_config": {"num_instances": 1, "machine_type_uri": "n2-standard-4"},
                        "worker_config": {"num_instances": 4, "machine_type_uri": "n2-standard-8"},
                        "software_config": {"properties": {"spark:spark.sql.shuffle.partitions": "200"}}})
    job = DataprocSubmitJobOperator(task_id="pyspark_transform", project_id=PROJECT, region=REGION,
        job={"placement": {"cluster_name": CLUSTER},
             "pyspark_job": {"main_python_file_uri": "gs://acme-jobs/transform.py", "args": ["--date", "{{ ds }}"]}})
    delete = DataprocDeleteClusterOperator(task_id="delete_cluster", project_id=PROJECT, region=REGION,
        cluster_name=CLUSTER, trigger_rule=TriggerRule.ALL_DONE)
    create >> job >> delete
