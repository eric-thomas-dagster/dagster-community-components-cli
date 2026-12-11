"""Converted from Airflow DAG `databricks_lakehouse` (databricks_lakehouse.py) by convert_ir.py.

NOTE: task callbacks: on_execute_callback is called at the start of each attempt; on_success/on_failure/on_retry through `@on_hooks` (on_skipped through `af_task_callbacks`); ti.state is set to 'running', 'success', 'failed' or 'up_for_retry' (Airflow's own transient states such as 'scheduled' are not reproduced); notifier instances run through a plain `BaseNotifier` shim (their template_fields are not rendered)

Schedule semantics: tasks converted here read the run context (date values such as ds, logical_date, data_interval_start / _end, prev_ds, next_ds, or the task instance), so the schedule is `airflow_schedule(..., 'data_interval')`: each run is tagged with the logical date Airflow's data-interval timetable (the default in Airflow 2) would give it. A plain cron schedule would not give the same dates.
"""
import dagster as dg
from dagster_community_components import on_hooks

from ..runtime import *  # noqa: F401,F403

def _af_cb_notify_failure(context):
    print(f"lakehouse task failed: {context['task_instance'].task_id}")


def _cb_ingest_raw_orders_failure(context, exc):
    ctx = af_context(context, 'databricks_lakehouse', 'ingest_raw_orders', {}, {})
    ctx['exception'] = exc
    if context.retry_number >= 2:          # on_failure_callback: after the last attempt only
        ctx['ti'].state = 'failed'
        _af_cb_notify_failure(ctx)


@dg.asset(
    key=['databricks_lakehouse', 'ingest_raw_orders'],
    group_name='databricks_lakehouse',
    owners=['team:data-platform'],
    tags={'databricks': '', 'lakehouse': ''},
    retry_policy=dg.RetryPolicy(max_retries=2, delay=600),
    pool='databricks_jobs',
    metadata={'airflow_dag': 'databricks_lakehouse', 'airflow_task': 'ingest_raw_orders', 'airflow_operator': 'DatabricksSubmitRunOperator'},
    required_resource_keys={'databricks_dev__jobs'},
    kinds={'databricks'},
)
@on_hooks(on_failure=[f'{__name__}:_cb_ingest_raw_orders_failure'])
def t_ingest_raw_orders(
    context: dg.AssetExecutionContext,
) -> None:
    ctx = af_context(context, 'databricks_lakehouse', 'ingest_raw_orders', {}, {})
    getattr(context.resources, 'databricks_dev__jobs').submit_run_and_wait({'run_name': 'ingest_raw_orders', 'tasks': [{'task_key': 'ingest_raw_orders', 'spark_python_task': {'python_file': 'dbfs:/jobs/ingest_orders.py', 'parameters': ['--date', render(ctx, '{{ ds }}')]}, 'new_cluster': {'spark_version': '14.3.x-scala2.12', 'node_type_id': 'i3.xlarge', 'num_workers': 2}}]}, poll_timeout_seconds=604800, poll_interval_seconds=30.0)


def _cb_transform_silver_failure(context, exc):
    ctx = af_context(context, 'databricks_lakehouse', 'transform_silver', {}, {})
    ctx['exception'] = exc
    if context.retry_number >= 2:          # on_failure_callback: after the last attempt only
        ctx['ti'].state = 'failed'
        _af_cb_notify_failure(ctx)


@dg.asset(
    key=['databricks_lakehouse', 'transform_silver'],
    group_name='databricks_lakehouse',
    owners=['team:data-platform'],
    tags={'databricks': '', 'lakehouse': ''},
    deps=[dg.AssetKey(['databricks_lakehouse', 'ingest_raw_orders'])],
    retry_policy=dg.RetryPolicy(max_retries=2, delay=600),
    pool='databricks_jobs',
    metadata={'airflow_dag': 'databricks_lakehouse', 'airflow_task': 'transform_silver', 'airflow_operator': 'DatabricksRunNowOperator'},
    required_resource_keys={'databricks_dev__jobs'},
    kinds={'databricks'},
)
@on_hooks(on_failure=[f'{__name__}:_cb_transform_silver_failure'])
def t_transform_silver(
    context: dg.AssetExecutionContext,
) -> None:
    ctx = af_context(context, 'databricks_lakehouse', 'transform_silver', {}, {})
    getattr(context.resources, 'databricks_dev__jobs').run_now_and_wait(job_id=4242, notebook_params={'run_date': render(ctx, '{{ ds }}')}, poll_timeout_seconds=604800, poll_interval_seconds=30.0)


def _cb_publish_gold_failure(context, exc):
    ctx = af_context(context, 'databricks_lakehouse', 'publish_gold', {}, {})
    ctx['exception'] = exc
    if context.retry_number >= 2:          # on_failure_callback: after the last attempt only
        ctx['ti'].state = 'failed'
        _af_cb_notify_failure(ctx)


@dg.asset(
    key=['databricks_lakehouse', 'publish_gold'],
    group_name='databricks_lakehouse',
    owners=['team:data-platform'],
    tags={'databricks': '', 'lakehouse': ''},
    deps=[dg.AssetKey(['databricks_lakehouse', 'transform_silver'])],
    retry_policy=dg.RetryPolicy(max_retries=2, delay=600),
    metadata={'airflow_dag': 'databricks_lakehouse', 'airflow_task': 'publish_gold', 'airflow_operator': 'DatabricksNotebookOperator'},
    required_resource_keys={'databricks_dev__jobs'},
    kinds={'databricks'},
)
@on_hooks(on_failure=[f'{__name__}:_cb_publish_gold_failure'])
def t_publish_gold(
    context: dg.AssetExecutionContext,
) -> None:
    try:
        ctx = af_context(context, 'databricks_lakehouse', 'publish_gold', {}, {})
        getattr(context.resources, 'databricks_dev__jobs').submit_run_and_wait({'run_name': 'publish_gold', 'tasks': [{'task_key': 'publish_gold', 'notebook_task': {'notebook_path': '/Repos/data/lakehouse/publish_gold', 'source': 'WORKSPACE', 'base_parameters': {'run_date': render(ctx, '{{ ds }}')}}, 'existing_cluster_id': '0101-123456-abcd123'}]}, poll_timeout_seconds=604800, poll_interval_seconds=5.0)
    finally:
        af_sla_check(context, 7200.0, 'databricks_lakehouse/publish_gold')


def _cb_check_gold_rowcount_failure(context, exc):
    ctx = af_context(context, 'databricks_lakehouse', 'check_gold_rowcount', {}, {})
    ctx['exception'] = exc
    if context.retry_number >= 2:          # on_failure_callback: after the last attempt only
        ctx['ti'].state = 'failed'
        _af_cb_notify_failure(ctx)


@dg.asset(
    key=['databricks_lakehouse', 'check_gold_rowcount'],
    group_name='databricks_lakehouse',
    owners=['team:data-platform'],
    tags={'databricks': '', 'lakehouse': ''},
    deps=[dg.AssetKey(['databricks_lakehouse', 'publish_gold'])],
    retry_policy=dg.RetryPolicy(max_retries=2, delay=600),
    metadata={'airflow_dag': 'databricks_lakehouse', 'airflow_task': 'check_gold_rowcount', 'airflow_operator': 'DatabricksSqlOperator'},
    required_resource_keys={'databricks_dev__sql'},
    kinds={'databricks'},
)
@on_hooks(on_failure=[f'{__name__}:_cb_check_gold_rowcount_failure'])
def t_check_gold_rowcount(
    context: dg.AssetExecutionContext,
) -> None:
    ctx = af_context(context, 'databricks_lakehouse', 'check_gold_rowcount', {}, {})
    with getattr(context.resources, 'databricks_dev__sql').get_connection() as _conn, _conn.cursor() as _cur:
        for _stmt in [render(ctx, "SELECT COUNT(*) FROM gold.orders WHERE order_date = '{{ ds }}'")]:
            context.log.info(f'Running statement: {_stmt[:500]}')
            _cur.execute(_stmt)


databricks_lakehouse_job = dg.define_asset_job('databricks_lakehouse', selection=[dg.AssetKey(k) for k in [['databricks_lakehouse', 'ingest_raw_orders'], ['databricks_lakehouse', 'transform_silver'], ['databricks_lakehouse', 'publish_gold'], ['databricks_lakehouse', 'check_gold_rowcount']]], tags={'airflow/dag_id': 'databricks_lakehouse'})

databricks_lakehouse_schedule = airflow_schedule('databricks_lakehouse_schedule', databricks_lakehouse_job, '30 2 * * *', 'UTC', 'data_interval')
