"""Converted from Airflow DAG `orders_taskgroup_branching` (orders_taskgroup_branching.py) by convert_ir.py.

NOTE: catchup=True: Airflow runs every interval missed since the start date (2024-01-01); the converted schedule runs from now on. Replay history with a Dagster backfill if you need it
NOTE: dynamic task mapping became dynamic outputs inside one graph asset: the whole DAG runs as one Dagster run, mapped tasks are mapped ops and a task after them receives the collected list. Differences from Airflow: retries and pools apply per op; individual tasks cannot be re-run on their own (the asset is the unit), and an empty list skips the mapped step and gives the next step an empty list.

Schedule semantics: tasks converted here read the run context (date values such as ds, logical_date, data_interval_start / _end, prev_ds, next_ds, or the task instance), so the schedule is `airflow_schedule(..., 'data_interval')`: each run is tagged with the logical date Airflow's data-interval timetable (the default in Airflow 2) would give it. A plain cron schedule would not give the same dates.
"""
import itertools
import dagster as dg

from ..runtime import *  # noqa: F401,F403


def _af_clean_extract(ds=None):
    return [{"id": 1, "amount": 10.0, "ds": ds}, {"id": 2, "amount": 32.5, "ds": ds}]


@dg.op(name='orders_taskgroup_branching__clean_extract', retry_policy=dg.RetryPolicy(max_retries=1, delay=300))
def op_clean_extract(context: dg.OpExecutionContext):
    try:
        ctx = af_context(context, 'orders_taskgroup_branching', 'clean.extract', {}, {})
        return call_with_context(_af_clean_extract, [], {}, ctx)
    finally:
        af_sla_check(context, 3600.0, 'orders_taskgroup_branching/clean/extract')


def _af_clean_drop_nulls(rows):
    return [r for r in rows if r["amount"] is not None]


@dg.op(name='orders_taskgroup_branching__clean_drop_nulls', retry_policy=dg.RetryPolicy(max_retries=1, delay=300))
def op_clean_drop_nulls(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'clean.drop_nulls')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    try:
        return _af_clean_drop_nulls(in_0)
    finally:
        af_sla_check(context, 3600.0, 'orders_taskgroup_branching/clean/drop_nulls')


def _af_clean_add_tax(rows):
    return [{**r, "amount_with_tax": round(r["amount"] * 1.08, 2)} for r in rows]


@dg.op(name='orders_taskgroup_branching__clean_add_tax', retry_policy=dg.RetryPolicy(max_retries=1, delay=300))
def op_clean_add_tax(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'clean.add_tax')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    try:
        return _af_clean_add_tax(in_0)
    finally:
        af_sla_check(context, 3600.0, 'orders_taskgroup_branching/clean/add_tax')


def _af_choose_path(**context):
    return "full_refresh" if Variable.get("orders_full_refresh", default_var="false") == "true" else "incremental"


@dg.op(name='orders_taskgroup_branching__choose_path', retry_policy=dg.RetryPolicy(max_retries=1, delay=300))
def op_choose_path(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'choose_path')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    try:
        ctx = af_context(context, 'orders_taskgroup_branching', 'choose_path', {}, {'clean.add_tax': in_0})
        return BranchResult(call_with_context(_af_choose_path, [], {}, ctx))
    finally:
        af_sla_check(context, 3600.0, 'orders_taskgroup_branching/choose_path')


@dg.op(name='orders_taskgroup_branching__full_refresh', retry_policy=dg.RetryPolicy(max_retries=1, delay=300))
def op_full_refresh(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'full_refresh')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    try:
        return None
    finally:
        af_sla_check(context, 3600.0, 'orders_taskgroup_branching/full_refresh')


@dg.op(name='orders_taskgroup_branching__incremental', retry_policy=dg.RetryPolicy(max_retries=1, delay=300))
def op_incremental(context: dg.OpExecutionContext, in_0):
    skip = af_gate(context, 'all_success', [in_0], 'incremental')
    if skip is not None:
        return skip
    in_0 = af_data(in_0)
    try:
        return None
    finally:
        af_sla_check(context, 3600.0, 'orders_taskgroup_branching/incremental')


@dg.op(name='orders_taskgroup_branching__load_orders', retry_policy=dg.RetryPolicy(max_retries=1, delay=300), required_resource_keys={'warehouse_dev__sql'})
def op_load_orders(context: dg.OpExecutionContext, in_0, in_1):
    skip = af_gate(context, 'none_failed_min_one_success', [in_0, in_1], 'load_orders')
    if skip is not None:
        return skip
    in_0, in_1 = af_data(in_0), af_data(in_1)
    try:
        ctx = af_context(context, 'orders_taskgroup_branching', 'load_orders', {}, {'full_refresh': in_0, 'incremental': in_1})
        for _stmt in ["INSERT INTO analytics.orders_daily SELECT * FROM staging.orders WHERE ds = '{{ ds }}'"]:
            context.log.info(f'Running statement: {_stmt[:500]}')
            getattr(context.resources, 'warehouse_dev__sql').execute(_stmt)
        return None
    finally:
        af_sla_check(context, 3600.0, 'orders_taskgroup_branching/load_orders')


def _af_summarize(rows):
    total = sum(r["amount_with_tax"] for r in rows)
    print(f"total={total}")
    return total


@dg.op(name='orders_taskgroup_branching__summarize', retry_policy=dg.RetryPolicy(max_retries=1, delay=300))
def op_summarize(context: dg.OpExecutionContext, in_0, in_1):
    skip = af_gate(context, 'all_success', [in_0, in_1], 'summarize')
    if skip is not None:
        return skip
    in_0, in_1 = af_data(in_0), af_data(in_1)
    try:
        return _af_summarize(in_0)
    finally:
        af_sla_check(context, 3600.0, 'orders_taskgroup_branching/summarize')


@dg.graph(name='orders_taskgroup_branching_graph_body', out={'o0': dg.GraphOut(), 'o1': dg.GraphOut(), 'o2': dg.GraphOut(), 'o3': dg.GraphOut(), 'o4': dg.GraphOut(), 'o5': dg.GraphOut(), 'o6': dg.GraphOut(), 'o7': dg.GraphOut()})
def orders_taskgroup_branching_graph_body():
    v0 = op_clean_extract()
    v1 = op_clean_drop_nulls(v0)
    v2 = op_clean_add_tax(v1)
    v3 = op_choose_path(v2)
    v4 = op_full_refresh(v3)
    v5 = op_incremental(v3)
    v6 = op_load_orders(v4, v5)
    v7 = op_summarize(v2, v6)
    return {'o0': v0, 'o1': v1, 'o2': v2, 'o3': v3, 'o4': v4, 'o5': v5, 'o6': v6, 'o7': v7}


orders_taskgroup_branching_graph = dg.AssetsDefinition.from_graph(
    orders_taskgroup_branching_graph_body,
    group_name='orders_taskgroup_branching',
    keys_by_output_name={
        'o0': dg.AssetKey(['orders_taskgroup_branching', 'clean', 'extract']),
        'o1': dg.AssetKey(['orders_taskgroup_branching', 'clean', 'drop_nulls']),
        'o2': dg.AssetKey(['orders_taskgroup_branching', 'clean', 'add_tax']),
        'o3': dg.AssetKey(['orders_taskgroup_branching', 'choose_path']),
        'o4': dg.AssetKey(['orders_taskgroup_branching', 'full_refresh']),
        'o5': dg.AssetKey(['orders_taskgroup_branching', 'incremental']),
        'o6': dg.AssetKey(['orders_taskgroup_branching', 'load_orders']),
        'o7': dg.AssetKey(['orders_taskgroup_branching', 'summarize']),
    },
    internal_asset_deps={
        'o0': set(),
        'o1': {dg.AssetKey(['orders_taskgroup_branching', 'clean', 'extract'])},
        'o2': {dg.AssetKey(['orders_taskgroup_branching', 'clean', 'drop_nulls'])},
        'o3': {dg.AssetKey(['orders_taskgroup_branching', 'clean', 'add_tax'])},
        'o4': {dg.AssetKey(['orders_taskgroup_branching', 'choose_path'])},
        'o5': {dg.AssetKey(['orders_taskgroup_branching', 'choose_path'])},
        'o6': {dg.AssetKey(['orders_taskgroup_branching', 'full_refresh']), dg.AssetKey(['orders_taskgroup_branching', 'incremental'])},
        'o7': {dg.AssetKey(['orders_taskgroup_branching', 'clean', 'add_tax']), dg.AssetKey(['orders_taskgroup_branching', 'load_orders'])},
    },
    metadata_by_output_name={
        'o0': {'airflow_dag': 'orders_taskgroup_branching', 'airflow_task': 'clean.extract', 'airflow_operator': '_PythonDecoratedOperator'},
        'o1': {'airflow_dag': 'orders_taskgroup_branching', 'airflow_task': 'clean.drop_nulls', 'airflow_operator': '_PythonDecoratedOperator'},
        'o2': {'airflow_dag': 'orders_taskgroup_branching', 'airflow_task': 'clean.add_tax', 'airflow_operator': '_PythonDecoratedOperator'},
        'o3': {'airflow_dag': 'orders_taskgroup_branching', 'airflow_task': 'choose_path', 'airflow_operator': 'BranchPythonOperator'},
        'o4': {'airflow_dag': 'orders_taskgroup_branching', 'airflow_task': 'full_refresh', 'airflow_operator': 'EmptyOperator'},
        'o5': {'airflow_dag': 'orders_taskgroup_branching', 'airflow_task': 'incremental', 'airflow_operator': 'EmptyOperator'},
        'o6': {'airflow_dag': 'orders_taskgroup_branching', 'airflow_task': 'load_orders', 'airflow_operator': 'SqlQuery'},
        'o7': {'airflow_dag': 'orders_taskgroup_branching', 'airflow_task': 'summarize', 'airflow_operator': '_PythonDecoratedOperator'},
    },
    tags_by_output_name={
        'o0': {'dagster/kind/python': '', 'orders': ''},
        'o1': {'dagster/kind/python': '', 'orders': ''},
        'o2': {'dagster/kind/python': '', 'orders': ''},
        'o3': {'dagster/kind/python': '', 'orders': ''},
        'o4': {'dagster/kind/python': '', 'orders': ''},
        'o5': {'dagster/kind/python': '', 'orders': ''},
        'o6': {'dagster/kind/python': '', 'orders': ''},
        'o7': {'dagster/kind/python': '', 'orders': ''},
    },
    owners_by_output_name={
        'o0': ['team:analytics'],
        'o1': ['team:analytics'],
        'o2': ['team:analytics'],
        'o3': ['team:analytics'],
        'o4': ['team:analytics'],
        'o5': ['team:analytics'],
        'o6': ['team:analytics'],
        'o7': ['team:analytics'],
    },
)


orders_taskgroup_branching_job = dg.define_asset_job('orders_taskgroup_branching', selection=[dg.AssetKey(k) for k in [['orders_taskgroup_branching', 'choose_path'], ['orders_taskgroup_branching', 'full_refresh'], ['orders_taskgroup_branching', 'incremental'], ['orders_taskgroup_branching', 'load_orders'], ['orders_taskgroup_branching', 'clean', 'extract'], ['orders_taskgroup_branching', 'clean', 'add_tax'], ['orders_taskgroup_branching', 'clean', 'drop_nulls'], ['orders_taskgroup_branching', 'summarize']]])

orders_taskgroup_branching_schedule = airflow_schedule('orders_taskgroup_branching_schedule', orders_taskgroup_branching_job, '0 6 * * *', 'UTC', 'data_interval')
