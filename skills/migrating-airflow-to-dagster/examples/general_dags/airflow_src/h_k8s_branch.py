from datetime import datetime, timedelta
from airflow import DAG
from airflow.operators.python import BranchPythonOperator, ShortCircuitOperator
from airflow.operators.empty import EmptyOperator
from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
from airflow.providers.ssh.operators.ssh import SSHOperator

def pick(**ctx):
    return "full_refresh" if ctx["logical_date"].weekday() == 6 else "incremental"

with DAG("ml_features", start_date=datetime(2024, 1, 1), schedule=timedelta(hours=6), catchup=True, max_active_runs=3) as dag:
    gate = ShortCircuitOperator(task_id="is_enabled", python_callable=lambda: True)
    branch = BranchPythonOperator(task_id="pick_mode", python_callable=pick)
    full = KubernetesPodOperator(task_id="full_refresh", name="feat-full", namespace="ml", image="acme/features:1.4",
                                 cmds=["python", "-m", "features"], arguments=["--full", "--date", "{{ ds }}"])
    inc = KubernetesPodOperator(task_id="incremental", name="feat-inc", namespace="ml", image="acme/features:1.4",
                                cmds=["python", "-m", "features"], arguments=["--since", "{{ data_interval_start }}"])
    join = EmptyOperator(task_id="join", trigger_rule="none_failed_min_one_success")
    publish = SSHOperator(task_id="publish", ssh_conn_id="feature_store_host", command="/opt/fs/publish.sh {{ ds }}")
    gate >> branch >> [full, inc] >> join >> publish
