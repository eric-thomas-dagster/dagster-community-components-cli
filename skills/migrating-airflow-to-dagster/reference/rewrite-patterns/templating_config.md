# Templates, params, Variables, connections

Use the converter's translation set (ds, ds_nodash, ts, logical_date, data_interval_start/end, ds_add, ds_format) and `templating_config.py` (all of it executed): `{{ ds }}` / `data_interval_*` -> `partition_key` /
`partition_time_window` of a time-partitioned asset (add a `DailyPartitionsDefinition` when the interval matters; an unpartitioned asset has only the run time, which is NOT the data interval: say so);
`{{ params.x }}` -> a `dg.Config` field; `{{ var.value.x }}` -> an environment variable by name (`EnvVar`); connections -> a `ConfigurableResource` with `EnvVar` fields injected as an argument, mockable in tests.
Header: `<task>: replaced by asset `<key>`` plus which translation you used. Decision record (templating / connections): `preserved` or `not preserved: <why>` (for example `the interval is the run time`).
Limits: partitioned assets change how the job is launched (one partition per run); a Jinja expression the table does not cover is `not preserved`, not guessed.

**Component style (registry 0.10.227 `template_vars`).** In a `defs.yaml`, never write Airflow's `{{ ds }}`: Dagster renders the YAML through Jinja when it LOADS, and the template silently becomes `''`.
Set `template_vars: true` on `sql_asset`, `shell_command_asset`, `task_chain_asset`, `email_send_asset` or `trigger_job_asset` and write single-brace tokens, replaced when the step runs: `{ds}`, `{ds_nodash}`,
`{ts}`, `{ts_nodash}`, `{data_interval_start}`, `{data_interval_end}`, `{prev_ds}`, `{next_ds}`, `{run_id}`, `{partition_key}` (`${name}` is never touched; Dagster's own `{{ env.X }}` stays as it is).
For SQL values prefer `named_parameters: true` with `:ds`. Values: a time-partitioned asset takes ds from its partition window (Airflow's ds: give the component its `partition_type` fields); an
unpartitioned asset takes it from the schedule tick (`dagster/scheduled_execution_time`), else now, with data_interval_start == data_interval_end, which is NOT Airflow 2's previous data interval (decision
record: `not preserved: ds is the schedule tick`, or partition the asset). An expression (`{{ logical_date.strftime('%H') }}`, `{{ macros.ds_add(ds, 1) }}`, a filter, `{% if %}`) has no token: compute it in
Python. `spark_submit_asset`, `hive_query_asset` and `dbt_command_asset` take no `template_vars`; `email_send_asset`, `dbt_command_asset` and `trigger_job_asset` take no partition fields, so a ds-partitioned
job needs at least one partitioned asset (a partitioned schedule over only unpartitioned assets fails). The gate `no_airflow_or_jinja` fails a `{{ ds }}` in a defs.yaml and a `{ds}` token in a component
without `template_vars: true`. With 0.10.227, `dg check defs` rejects `template_vars` from a stale `library_snapshot.json`: use `dg check defs --no-check-yaml` (fixed in the release after 0.10.227).
