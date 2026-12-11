"""Producer fans out over regions with dynamic task mapping and a pool, and publishes a Dataset; a consumer DAG is scheduled on that Dataset."""
from datetime import datetime

from airflow import DAG, Dataset
from airflow.decorators import task
from airflow.operators.bash import BashOperator

REGIONS = ["us", "eu", "apac"]
DAILY_SALES = Dataset("s3://acme-dev-lake/sales/daily")

with DAG(dag_id="regional_sales_producer", start_date=datetime(2024, 1, 1), schedule="@daily", catchup=False) as producer:

    @task(pool="regional_api", retries=3)
    def fetch_region(region: str):
        return {"region": region, "orders": len(region) * 100}

    @task(outlets=[DAILY_SALES])
    def combine(results):
        return sum(r["orders"] for r in results)

    combine(fetch_region.expand(region=REGIONS))

with DAG(dag_id="regional_sales_consumer", start_date=datetime(2024, 1, 1), schedule=[DAILY_SALES], catchup=False) as consumer:
    BashOperator(task_id="refresh_dashboard", bash_command="echo refreshing dashboard for {{ ds }}")
