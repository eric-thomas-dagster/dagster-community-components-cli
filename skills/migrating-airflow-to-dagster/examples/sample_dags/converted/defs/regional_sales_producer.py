"""Converted from Airflow DAG `regional_sales_producer` (dynamic_mapping_datasets.py) by convert_ir.py.

NOTE: dynamic task mapping became dynamic outputs inside one graph asset: the whole DAG runs as one Dagster run, mapped tasks are mapped ops and a task after them receives the collected list. Differences from Airflow: retries and pools apply per op; individual tasks cannot be re-run on their own (the asset is the unit), and an empty list skips the mapped step and gives the next step an empty list.

Schedule semantics: tasks converted here use no date values, so a plain cron schedule is exact for Airflow 3 (trigger timetable) and Airflow 2 (data-interval timetable).
"""
import itertools
import dagster as dg

from ..runtime import *  # noqa: F401,F403


def _af_fetch_region(region: str):
    return {"region": region, "orders": len(region) * 100}


@dg.op(name='regional_sales_producer__fetch_region', retry_policy=dg.RetryPolicy(max_retries=3, delay=300), pool='regional_api')
def op_fetch_region(context: dg.OpExecutionContext, item):
    if isinstance(item, Skipped):                               # a `.map()` function raised AirflowSkipException for this item: its mapped instance is skipped
        return af_skip(context, False)
    combo = {'region': item}
    return _af_fetch_region(*[], **{**{**{}, }, **combo})


@dg.op(name='regional_sales_producer__fan_fetch_region', out=dg.DynamicOut())
def fan_fetch_region():
    srcs = []
    if any(isinstance(x, Skipped) for x in srcs):
        return
    if not all(isinstance(x, (list, tuple)) for x in srcs):
        raise dg.Failure(description='expected a list of items to map over')
    lists = [['us', 'eu', 'apac']]
    if not all(isinstance(x, (list, tuple)) for x in lists):
        raise dg.Failure(description='expected a list of items to map over')
    for n, vals in enumerate(itertools.product(*lists)):
        yield dg.DynamicOutput(vals[0], mapping_key=f'i{n}')


@dg.op(name='regional_sales_producer__collect_fetch_region')
def collect_fetch_region(context, items):
    return af_collect(context, items)      # an empty expansion skips the task; a skipped instance makes it count as skipped downstream


def _af_combine(results):
    return sum(r["orders"] for r in results)


@dg.op(name='regional_sales_producer__combine')
def op_combine(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'combine')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    return _af_combine(in_0)


@dg.graph(name='regional_sales_producer_graph_body', out={'o0': dg.GraphOut(), 'o1': dg.GraphOut()})
def regional_sales_producer_graph_body():
    d0 = fan_fetch_region().map(lambda item: op_fetch_region(item))
    v0 = collect_fetch_region(d0.collect())
    v1 = op_combine(v0)
    return {'o0': v0, 'o1': v1}


regional_sales_producer_graph = dg.AssetsDefinition.from_graph(
    regional_sales_producer_graph_body,
    group_name='regional_sales_producer',
    keys_by_output_name={
        'o0': dg.AssetKey(['regional_sales_producer', 'fetch_region']),
        'o1': dg.AssetKey(['s3', 'acme_dev_lake', 'sales', 'daily']),
    },
    internal_asset_deps={
        'o0': set(),
        'o1': {dg.AssetKey(['regional_sales_producer', 'fetch_region'])},
    },
    metadata_by_output_name={
        'o0': {'airflow_dag': 'regional_sales_producer', 'airflow_task': 'fetch_region', 'airflow_operator': '_PythonDecoratedOperator'},
        'o1': {'airflow_dag': 'regional_sales_producer', 'airflow_task': 'combine', 'airflow_operator': '_PythonDecoratedOperator'},
    },
    tags_by_output_name={
        'o0': {'dagster/kind/python': ''},
        'o1': {'dagster/kind/python': ''},
    },
)


regional_sales_producer_job = dg.define_asset_job('regional_sales_producer', selection=[dg.AssetKey(k) for k in [['s3', 'acme_dev_lake', 'sales', 'daily'], ['regional_sales_producer', 'fetch_region']]])

regional_sales_producer_schedule = dg.ScheduleDefinition(name='regional_sales_producer_schedule', job=regional_sales_producer_job, cron_schedule='0 0 * * *', execution_timezone='UTC')
