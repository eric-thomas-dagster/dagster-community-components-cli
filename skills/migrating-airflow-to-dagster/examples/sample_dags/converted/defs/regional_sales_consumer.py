"""Converted from Airflow DAG `regional_sales_consumer` (dynamic_mapping_datasets.py) by convert_ir.py.

Schedule semantics: tasks converted here use no date values, so a plain cron schedule is exact for Airflow 3 (trigger timetable) and Airflow 2 (data-interval timetable).
"""
import dagster as dg

from ..runtime import *  # noqa: F401,F403

af_triggers('regional_sales_consumer', {'s3://acme-dev-lake/sales/daily': ['s3', 'acme_dev_lake', 'sales', 'daily']})


@dg.asset(
    key=['regional_sales_consumer', 'refresh_dashboard'],
    group_name='regional_sales_consumer',
    deps=[dg.AssetKey(['s3', 'acme_dev_lake', 'sales', 'daily'])],
    automation_condition=dg.AutomationCondition.eager(),
    metadata={'airflow_dag': 'regional_sales_consumer', 'airflow_task': 'refresh_dashboard', 'airflow_operator': 'BashOperator'},
    kinds={'shell'},
)
def t_refresh_dashboard(
    context: dg.AssetExecutionContext,
) -> None:
    ctx = af_context(context, 'regional_sales_consumer', 'refresh_dashboard', {}, {})
    run_shell(context, render(ctx, 'echo refreshing dashboard for {{ ds }}'), env=None, cwd=None, timeout=None)


regional_sales_consumer_job = dg.define_asset_job('regional_sales_consumer', selection=[dg.AssetKey(k) for k in [['regional_sales_consumer', 'refresh_dashboard']]])
