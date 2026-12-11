import json
from datetime import datetime
import pendulum
import requests
from airflow.decorators import dag, task
from airflow.models import Variable
from airflow.operators.python import PythonVirtualenvOperator, ExternalPythonOperator

API = "https://api.example.com/v1"

def _score(rows):
    import sklearn  # noqa
    return len(rows)

@dag(schedule="30 4 * * 1-5", start_date=pendulum.datetime(2024, 1, 1, tz="America/New_York"), catchup=False,
     params={"limit": 500}, max_active_runs=2)
def crm_sync():
    @task(retries=3)
    def extract(params=None):
        token = Variable.get("crm_token")
        r = requests.get(f"{API}/contacts", params={"limit": params["limit"]}, headers={"Authorization": token}, timeout=30)
        r.raise_for_status()
        return r.json()["items"]

    @task
    def transform(items: list) -> list:
        return [{"id": i["id"], "email": i["email"].lower()} for i in items if i.get("email")]

    @task.virtualenv(requirements=["pandas==2.2.2"], system_site_packages=False)
    def summarize(rows: list) -> dict:
        import pandas as pd
        return {"n": int(pd.DataFrame(rows).shape[0])}

    score = PythonVirtualenvOperator(task_id="score", python_callable=_score, requirements=["scikit-learn"], op_args=[[1, 2]])
    ext = ExternalPythonOperator(task_id="legacy", python="/opt/py38/bin/python", python_callable=_score, op_args=[[1]])
    rows = transform(extract())
    summarize(rows) >> score >> ext

crm_sync()
