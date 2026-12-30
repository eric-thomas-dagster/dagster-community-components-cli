#!/usr/bin/env python3
"""Convert the IR from airflow_ir.py into Dagster code, deterministically, for the constructs with a mechanical mapping.

    python3 convert_ir.py ir.json --out-dir <dagster project>/src/<pkg>/defs --report report.json

For each DAG it writes one module (assets, a job, a schedule or automation conditions), or DEFERS the whole DAG with every
reason when part of it cannot be expressed at all. By default (`--caveats raise`) a single task that cannot be translated is
written as a loud stub in its place (an asset whose body raises `AIRFLOW-CAVEAT: <reason>`), and a setting that has no equivalent
is a `degraded` caveat in the report; `--caveats off` defers the whole DAG instead of using either.

Converted
  tasks      PythonOperator / @task (callable source copied with the imports, constants and helpers it needs, Airflow's task
             context and Jinja templates rebuilt from run tags), BashOperator, @task.bash, EmptyOperator (elided, edges rewired),
             virtualenv / external-python operators (run in their own interpreter), user-defined operator classes (copied),
             callables using S3Hook (a mirrored subset), sensors (poll step), branches, short-circuits, clock branches,
             TriggerDagRunOperator (target in the same conversion), ExternalTaskSensor (some shapes),
             S3ListOperator, S3CopyObjectOperator, S3DeleteObjectsOperator (explicit keys), LocalFilesystemToS3Operator,
             S3CreateObjectOperator, CopyFromExternalStageToSnowflakeOperator, SnowflakeOperator / SQLExecuteQueryOperator
             on a Snowflake connection
  data       a value returned by one task and passed to another becomes an asset parameter (the IO manager carries it)
  lineage    a task with one outlet is the asset with that key; inlets become dependencies
  schedule   none, @once, cron (trigger or data-interval timetable) with timezone; asset triggers (single, any-of, all-of,
             nested); partition timetables; retries, retry delay, exponential backoff, pool, SLA
  structure  task groups become key prefixes; one asset per task, one job per DAG; dynamic task mapping, trigger rules,
             setup/teardown and callbacks are translated (graph form or `@on_hooks`)
Stubbed (loud, with the reason): a callable that uses the Airflow API or an unresolved import, a template the runtime does not
rebuild, an operator with no conversion yet (the report names the integration or registry component that fits), a mapped provider
operator outside the S3 and Snowflake ones, human-in-the-loop operators.
Deferred with the reason (whole DAG): producer conflicts, SubDAGs, schedules with no mapping, `catchup=True` (unless
`--catchup ignore`), a custom operator class that cannot be copied, and the mapped or partitioned shapes listed in
reference/conversion.md. Settings Dagster cannot enforce (`depends_on_past`, `pool_slots` above 1, `fail_stop`, ...) are `degraded`
caveats, or deferrals with `--caveats off`.
"""

import argparse
import ast
import builtins
import json
import os
import copy
import re
import shutil
import sys
import textwrap
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import connections as CN
import cosmos_ops as K
import dbt_fold as DF
import gen_tests as G
import isolation_ops as IS
import partition_keymap as PK
import pattern_emit as PE
import provider_ops as P
import provider_ops_more
import dbt_shell as DBT
import soda_shell as SODA
import shell_check as SH
import import_failures as IMF
import script_files as SF
import jinja_safety as JS
import registry_map as RM
import dagster_idioms as DI
import bteq as BQ
import elision as EL
import template_vars as TV

provider_ops_more.register()          # more provider operators: Slack API, S3 key sensor, GCS, SSH, Docker, Lambda, BigQuery query jobs, Spark submit

CONTEXT_PARAMS = {"ds", "ds_nodash", "ts", "ti", "task_instance", "dag_run", "logical_date", "data_interval_start",
                  "data_interval_end", "context", "execution_date", "params", "prev_ds", "next_ds", "run_id", "conf", "dag", "task"}
# Airflow's task context. SUPPORTED are rebuilt from run tags by the generated runtime; the others defer.
KNOWN_CTX = CONTEXT_PARAMS | {"ts_nodash", "ts_nodash_with_tz", "prev_ds", "prev_ds_nodash", "next_ds", "next_ds_nodash", "prev_execution_date",
                              "next_execution_date", "prev_data_interval_start_success", "prev_data_interval_end_success", "macros", "var", "conn",
                              "inlets", "outlets", "templates_dict", "test_mode", "map_index_template", "triggering_asset_events",
                              "triggering_dataset_events", "inlet_events", "outlet_events", "tomorrow_ds", "yesterday_ds", "expanded_ti_count",
                              "prev_start_date_success", "prev_end_date_success", "loop", "asset_state_store", "reason"}
SUPPORTED_CTX = {"ds", "ds_nodash", "ts", "ts_nodash", "logical_date", "execution_date", "data_interval_start", "data_interval_end",
                 "run_id", "params", "dag", "task", "ti", "task_instance", "dag_run", "conf", "outlet_events", "inlet_events",
                 "next_ds", "next_ds_nodash", "next_execution_date", "prev_ds", "prev_ds_nodash", "prev_execution_date",     # Airflow 2 macros
                 "tomorrow_ds", "tomorrow_ds_nodash", "yesterday_ds", "yesterday_ds_nodash", "ts_nodash_with_tz",
                 "prev_data_interval_start_success", "prev_data_interval_end_success", "task_instance_key_str", "task_state_store", "asset_state_store",
                 "triggering_asset_events", "triggering_dataset_events", "prev_start_date_success", "prev_end_date_success",
                 "context", "var", "conn", "test_mode"}                                                                  # `test_mode` is False (a scheduled / triggered run, not `airflow tasks test`); `context`: the context dict itself, `var` / `conn`: Variables and Connections from the environment
JINJA_VARS = SUPPORTED_CTX | {"macros", "var"}
USER_MACROS: set[str] = set()     # the DAG's `user_defined_macros` names (set per DAG): a template may use them
CTX_ATTRS = {"dag_run": {"run_id", "conf", "logical_date", "execution_date", "dag_id", "partition_key", "partition_date", "state", "run_after", "data_interval_start", "data_interval_end",
                         "start_date", "end_date", "queued_at", "clear_number", "run_type", "external_trigger", "id"}, "dag": {"dag_id", "following_schedule"}, "task": {"task_id", "dag_id", "render_template", "params"},
             "ti": {"id", "dag_id", "task_id", "run_id", "try_number", "map_index", "xcom_pull", "xcom_push", "state"},
             "task_instance": {"id", "dag_id", "task_id", "run_id", "try_number", "map_index", "xcom_pull", "xcom_push", "state"}}
SUPPORTED_MACROS = {"ds_add", "ds_format", "ds_format_locale", "datetime", "timedelta", "json", "yaml", "time", "uuid", "random", "dateutil"}
SHIM_IMPORTS = {(m, "WeekDay") for m in ("airflow.providers.standard.utils.weekday", "airflow.utils.weekday")} | {("airflow.sdk", "LoopDecision"), ("airflow.models", "Variable"), ("airflow.sdk", "Variable"), ("airflow.models.variable", "Variable"),
                ("airflow.operators.python", "get_current_context"), ("airflow.sdk", "get_current_context"),
                ("airflow.providers.amazon.aws.hooks.s3", "S3Hook"), ("airflow.hooks.base", "BaseHook"), ("airflow.providers.amazon.aws.hooks.base_aws", "AwsBaseHook"), ("airflow.providers.amazon.aws.hooks.base_aws", "AwsGenericHook"),
                ("airflow.providers.http.hooks.http", "HttpHook"), ("airflow.hooks.http_hook", "HttpHook"), ("airflow.providers.sqlite.hooks.sqlite", "SqliteHook"), ("airflow.hooks.base_hook", "BaseHook"), ("airflow.sdk", "BaseHook"),
                ("airflow.exceptions", "AirflowNotFoundException"), ("airflow.sdk.exceptions", "AirflowNotFoundException"),
                ("airflow.exceptions", "AirflowTaskTimeout"), ("airflow.sdk.exceptions", "AirflowTaskTimeout"),
                ("airflow.providers.amazon.aws.secrets.secrets_manager", "SecretsManagerBackend")} | \
    {(m, n) for m in ("airflow.providers.common.sql.operators.sql", "airflow.operators.sql") for n in ("BaseSQLOperator", "SQLExecuteQueryOperator")} | \
    {(m, "PostgresHook") for m in ("airflow.providers.postgres.hooks.postgres", "airflow.hooks.postgres_hook")} | \
    {(m, "MySqlHook") for m in ("airflow.providers.mysql.hooks.mysql", "airflow.hooks.mysql_hook")} | \
    {(m, "Connection") for m in ("airflow.models", "airflow.models.connection", "airflow.sdk", "airflow.sdk.definitions.connection")} | \
    {(m, "ObjectStoragePath") for m in ("airflow.io.path", "airflow.sdk", "airflow.sdk.io", "airflow.sdk.io.path")} | \
    {(m, "BashOperator") for m in ("airflow.operators.bash", "airflow.providers.standard.operators.bash")} | \
    {(m, "BaseNotifier") for m in ("airflow.notifications.basenotifier", "airflow.sdk.bases.notifier", "airflow.sdk")} | \
    {(m, "BaseOperator") for m in ("airflow.models", "airflow.models.baseoperator", "airflow.sdk", "airflow.sdk.bases.operator")} | \
    {(m, n) for m in ("airflow", "airflow.sdk", "airflow.datasets", "airflow.assets", "airflow.sdk.definitions.asset", "airflow.datasets.metadata") for n in ("Asset", "Dataset", "Metadata", "AssetAlias", "DatasetAlias")} | \
    {("airflow.utils.decorators", "apply_defaults"), ("airflow.utils", "dates"), ("airflow.utils.dates", "days_ago")} | {(m, "Context") for m in ("airflow.utils.context", "airflow.sdk", "airflow.sdk.definitions.context")} | \
    {(m, n) for m in ("airflow.exceptions", "airflow.sdk.exceptions", "airflow.sdk") for n in ("AirflowException", "AirflowSkipException", "AirflowFailException", "AirflowSensorTimeout")} | \
    {(m, "PokeReturnValue") for m in ("airflow.sensors.base", "airflow.sdk", "airflow.sdk.bases.sensor")} | \
    {(m, n) for m in ("airflow.utils.session", "airflow.utils.db") for n in ("provide_session", "create_session")} | {("airflow.utils.session", "NEW_SESSION"), ("airflow", "settings"), ("airflow.settings", "Session")} | \
    {("airflow.sdk.execution_time.context", "NEVER_EXPIRE"), ("airflow.configuration", "conf"), ("asgiref.sync", "sync_to_async")} | \
    {(m, n) for m in ("airflow.triggers.base", "airflow.sdk.triggers.base", "airflow.sdk") for n in ("BaseTrigger", "TriggerEvent", "StartTriggerArgs")}
SQL_BASES = {"BaseSQLOperator", "SQLExecuteQueryOperator"}   # user operators built on the common-sql provider's classes: the runtime provides both (over the registry's sql_url_resource)
ELIDED = {"EmptyOperator", "DummyOperator", "LatestOnlyOperator", "ExternalTaskMarker"}      # nothing to run; LatestOnly and ExternalTaskMarker have no effect once schedules do not backfill
ISOLATED = IS.VENV | IS.EXTERNAL | set(IS.CONTAINER)           # a callable run in another environment (isolation_ops.py): in-process for a virtualenv, Pipes for the rest
PY_TASKS = {"PythonOperator", "_PythonDecoratedOperator", "DecoratedOperator", "_AssetMainOperator"} | ISOLATED      # _AssetMainOperator: an Airflow 3 @asset function
BASH = {"BashOperator"}
BASH_DEC = {"_BashDecoratedOperator"}
ISOLATED_BRANCH = IS.VENV_BRANCH | IS.EXTERNAL_BRANCH
BRANCH = {"BranchPythonOperator", "_BranchPythonDecoratedOperator"} | ISOLATED_BRANCH
SHORT = {"ShortCircuitOperator", "_ShortCircuitDecoratedOperator"}
TRIGGER = {"TriggerDagRunOperator"}          # launches another converted DAG's job and waits for it (wait_for_completion=True)
SENSOR_CALL = {"PythonSensor", "DecoratedSensorOperator"}                                # sensors that poll a callable
DATETIME_SENSORS = {"DateTimeSensor", "DateTimeSensorAsync"}                              # wait until target_time (a template or a datetime)
SENSORS = SENSOR_CALL | {"BashSensor", "FileSensor", "TimeSensor", "TimeDeltaSensor", "HttpSensor"} | DATETIME_SENSORS | P.SENSOR_TYPES   # converted as a polling step (Airflow's default `poke` behavior)
CLOCK_BRANCH = {"BranchDateTimeOperator", "BranchDayOfWeekOperator"}      # branch on the clock or the logical date: no callable
GATE_RULES = {"all_success", "all_failed", "all_done", "one_success", "one_failed", "one_done", "none_failed", "none_failed_min_one_success",
              "none_skipped", "all_skipped", "all_done_min_one_success", "always", "all_done_setup_success"}
PLAIN_RULES = {"all_success", "none_failed", "none_failed_min_one_success"}               # behave like all_success when a failure stops the run anyway
S3_OPS = {"S3ListOperator", "S3CopyObjectOperator", "S3DeleteObjectsOperator", "LocalFilesystemToS3Operator", "S3CreateObjectOperator", "S3ListPrefixesOperator", "S3CreateBucketOperator", "S3DeleteBucketOperator"}
SNOWFLAKE_OPS = {"CopyFromExternalStageToSnowflakeOperator", "SnowflakeOperator", "SQLExecuteQueryOperator"}
PROV = P.TYPES                  # provider operators translated by provider_ops.py (HTTP, SQL on other databases, Kubernetes pods, email, Slack, dbt Cloud, Airbyte, Fivetran, Databricks)
COSMOS_STEP = {"CosmosDbtStep"}      # a per-task Cosmos operator, run through dagster_dbt.DbtCliResource (cosmos_ops.py)
PROV_STEPS = PROV - P.SENSOR_TYPES          # the ones that run as a step of their own (the sensor is a polling step)


HOOK_KINDS = ("pre_execute", "post_execute")        # operator hooks that run around the task body (not through @on_hooks)


class Defer(Exception):
    pass


SENSOR_TRIGGERS = os.environ.get("AIRFLOW_MIGRATION_SENSOR_TRIGGERS", "auto")   # --sensor-triggers auto|off: a scheduled DAG whose root tasks are all sensors gets a trigger sensor instead of a schedule
SERVICE_CALLS = os.environ.get("AIRFLOW_MIGRATION_SERVICE_CALLS", "registry")   # --service-calls registry|shims: Python output calls registry resources for service operators that have a plan (default), or the plain-Python shims
OUTPUT = "components"     # --output components|python: per-DAG folders with registry components where a task has a component form (Python steps beside them for the rest), or generated Python only
PKG_DIR: list[Path | None] = [None]   # the package folder the conversion writes into (the output folder's parent): a trigger component needs <package>/definitions.py
TRIGGER_TARGETS: set[str] = set()     # DAG ids another converted DAG starts with TriggerDagRunOperator or waits on with ExternalTaskSensor (their runs get Airflow's own dates, so ds stays a run-context value)
IR_DAGS: dict[str, dict[str, Any]] = {}     # dag id -> its IR, for checks across DAGs (a trigger target's partitions follow its triggering DAGs)
SCHEDULED_DAGS: set[str] = set()      # DAG ids with a schedule (their converted job exists under the DAG's name)
CAVEATS = "raise"    # --caveats off|raise|skip: what to do with a task whose callable or arguments cannot be translated (a marked stub instead of deferring the DAG)
DATASET_KEYS = "path"     # --dataset-keys path (s3://bucket/a/b -> s3/bucket/a/b) | script-orchestrator (airflow_dataset_bucket_a_b, the script_orchestrator component's naming)
CATCHUP = "defer"      # --catchup defer | ignore | partitions: what to do with catchup=True (Airflow runs every missed interval since start_date)
ALL_DAG_IDS: set[str] = set()
TASK_TYPES: dict[tuple[str, str], str] = {}
PARTITION_START = "2025-01-01"   # --partition-start: where partitioned assets begin (Airflow's partitions have no start; Dagster needs one)
XDAG_TARGETS: set[tuple[str, str]] = set()          # (dag id, task id) whose return value another converted DAG pulls with xcom_pull(dag_id=...): it is stored, kept as its own asset
TASK_KEYS: dict[tuple[str, str], list[str]] = {}    # (dag id, task id) -> the asset key of that task, for dependencies between DAGs (ExternalTaskSensor)
DAG_LEAVES: dict[str, list[list[str]]] = {}          # dag id -> the asset keys of its last tasks
ASSET_NAMES: dict[str, str] = {}      # an Airflow asset name -> its URI, so a reference by name (Asset.ref(name=...)) gets the same key as the producer's outlet
COPY_LOCAL_PARTIAL = [False]   # --copy-local-modules: a package that has files importing Airflow is still copied, without those files
LOCAL_REWRITTEN: dict[str, str] = {}   # helper files copied with their Airflow imports pointed at the generated runtime (every name they import from Airflow is one the runtime provides): path -> new text
RUNTIME_MODULE = ["pkg.runtime"]   # the generated runtime as an absolute import (the package is the output folder's parent)
LOCAL_EXCLUDED: set[str] = set()   # the files of such a package that were left out (they import Airflow)
VENDORED = [False]      # the project's own helper modules were copied into project_modules/ (runtime.py then puts it on sys.path)
USES_KEYMAP = [False]   # a converted DAG uses a partition mapper over producer-chosen keys: partition_keymap.RUNTIME is written into runtime.py
COMPONENT_REFUSALS: dict[str, str] = {}   # dag_id -> why --output components kept the DAG as Python
RUNTIME_PARTS: dict[str, str] = {}   # asset key -> dynamic partitions name, for assets whose producer chooses the partition key while it runs (PartitionedAtRuntime)
PARTITIONS: dict[str, dict] = {}   # asset key -> its time partitioning, from the partition timetables in the IR (filled by build_partition_catalog)
AF_MAJOR = 2             # the Airflow major version of the IR being converted (set from the IR): Airflow 3 parses a shell task's output as JSON
MAP_MODE = "graph"       # --mapping graph (dynamic outputs in one graph asset) | partitions (leaf mapped tasks as dynamic/static partitions)
DBT_DIR = "dbt"          # --dbt-dir: where the dbt projects of converted Cosmos DAGs are expected, inside the package
GRANULARITY = "product"   # --granularity product (default: an asset is a data product; steps folded into the asset they feed, see the report's `granularity`) | task (fallback: one asset per task, faithful)
RETURN_ALL = False        # set by --return-all: keep every Python return value so a parity run can compare them


def safe(name: str) -> str:
    s = re.sub(r"\W", "_", name)
    return f"_{s}" if s[:1].isdigit() else s


def name_collisions(dags: list[dict[str, Any]]) -> dict[str, str]:
    """dag_id -> why it cannot be converted, for DAGs whose generated names would collide. `safe()` maps `a-b` and `a_b` to the same module, folder, asset group and test file, so the second one
    written silently replaced the first. Of each group the DAG whose id already IS the safe name (else the first in sorted order) keeps it; the others are deferred, loudly. Two tasks of one
    DAG whose safe names are the same (`x-y`, `x_y`) would define one function twice: that DAG is deferred."""
    out: dict[str, str] = {}
    groups: dict[str, list[str]] = {}
    for d in dags:
        groups.setdefault(safe(d["dag_id"]), []).append(d["dag_id"])
    for name, ids in groups.items():
        if len(ids) > 1:
            keep = name if name in ids else sorted(ids)[0]
            for i in ids:
                if i != keep:
                    out[i] = f"its generated name {name!r} collides with DAG {keep!r} (`-`, `.` and other characters all become `_`); rename one of the DAG ids, or convert them in separate runs"
    for d in dags:
        seen: dict[tuple[str, ...], str] = {}
        for t in d["tasks"]:
            k = tuple(safe(x) for x in t["task_id"].split("."))
            if k in seen and seen[k] != t["task_id"] and d["dag_id"] not in out:
                out[d["dag_id"]] = f"tasks {seen[k]!r} and {t['task_id']!r} would generate the same names ({'.'.join(k)!r}); rename one of the task ids"
            seen.setdefault(k, t["task_id"])
    return out


# ---- catalog metadata: owners, tags and description of an asset (no runtime effect) -------------------------------------------------------------------------------
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z|]{2,7}")        # dagster's own owner check (an email is accepted as is)
_TAG_PART_RE = re.compile(r"[^A-Za-z0-9_.-]+")                                      # Dagster tag keys/values: alphanumeric, `_`, `-`, `.`, at most 63 characters


def asset_owners(t: dict[str, Any]) -> list[str]:
    """Airflow `owner` (task owner / default_args owner; a comma separated list is several owners) -> Dagster `owners`: an email stays, anything else becomes `team:<slug>`.
    Airflow's default owner `airflow` means nobody chose one: no owner is emitted. Never returns a string Dagster would reject."""
    out: list[str] = []
    for raw in str(t.get("owner") or "").split(","):
        raw = raw.strip()
        if not raw or raw == "airflow":
            continue
        if _EMAIL_RE.fullmatch(raw):
            o = raw
        else:
            slug = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9_.-]+", "-", raw.lower())).strip("-")
            o = f"team:{slug}" if slug else ""
        if o and o not in out:
            out.append(o)
    return out


def asset_tags(dag: dict[str, Any]) -> dict[str, str]:
    """Airflow DAG tags -> Dagster tags `{<tag>: ''}` (a label with no value). A tag is sanitized to Dagster's tag-key rules (alphanumeric, `_` `-` `.`, at most 63 characters; other characters become `_`);
    one that is empty after that, or that would collide, is dropped: an invalid tag is never emitted."""
    out: dict[str, str] = {}
    for raw in dag.get("tags") or []:
        k = _TAG_PART_RE.sub("_", str(raw).strip()).strip("_")[:63]
        if k and k not in out:
            out[k] = ""
    return out


def asset_description(dag: dict[str, Any], t: dict[str, Any]) -> str | None:
    """The task's own documentation (`doc_md` / `doc`, else its callable's docstring), else the DAG's description (`description`, else `doc_md`)."""
    doc = t.get("doc_md")
    if not doc:
        src = (t.get("callable") or {}).get("source")
        if src:
            try:
                import ast
                import textwrap
                node = next((n for n in ast.parse(textwrap.dedent(src)).body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
                doc = ast.get_docstring(node) if node is not None else None
            except SyntaxError:
                doc = None
    doc = doc or dag.get("description") or dag.get("doc_md")
    return str(doc).strip()[:2000] or None if doc else None


def asset_meta_kwargs(dag: dict[str, Any], t: dict[str, Any]) -> list[str]:
    """`owners=`, `tags=` and `description=` for one asset decorator (empty when the DAG has none)."""
    out = []
    own, tags, desc = asset_owners(t), asset_tags(dag), asset_description(dag, t)
    if own:
        out.append(f"owners={own!r}")
    if tags:
        out.append(f"tags={tags!r}")
    if desc:
        out.append(f"description={desc!r}")
    if t.get("type"):                                              # dagster_idioms.py: a digest of what the task runs, and the schedule's freshness (no runtime effect)
        out.append(f"code_version={DI.code_version(t)!r}")
        fr = DI.freshness_expr(dag.get("timetable"), t.get("sla_s"))
        if fr:
            out.append(fr)
    return out


# What the registry components (0.10.210) take as catalog metadata, from each component's schema.json: field -> kind. A component that lacks a field gets nothing (never an invented attribute);
# the gaps are rows in reference/component-wishlist-open.md. Pinned by a test against the installed registry's schemas.
COMPONENT_META_FIELDS: dict[str, set[str]] = {
    "ShellCommandAssetComponent": {"owners", "asset_tags", "description", "kinds", "freshness_max_lag_minutes"},
    "PythonCallableAssetComponent": {"owners", "asset_tags", "description", "kinds", "freshness_max_lag_minutes"},
    "WaitUntilAssetComponent": {"owners", "asset_tags", "description", "kinds"},
    "K8sJobAssetComponent": {"owners", "asset_tags", "description", "kinds", "freshness_max_lag_minutes"},            # 0.10.217: description added (owners, asset_tags since 0.10.210)
    "DockerContainerAssetComponent": {"owners", "asset_tags", "description"},   # 0.10.217: all three added
    "SodaCheckComponent": {"description"},                                      # 0.10.217: description added (checks have no owners or tags in Dagster)
    "CronScheduleComponent": {"description"},                                   # 0.10.217: description added (a schedule has no owners; `tags` are run tags)
    "TriggerJobAssetComponent": {"owners", "asset_tags", "description", "kinds"},        # TriggerDagRunOperator (checked in 0.10.226)
    "SqlAssetComponent": {"owners", "asset_tags", "description", "kinds"},               # 0.10.227: SQL operators (template_vars, autocommit)
    "EmailSendAssetComponent": {"owners", "asset_tags", "description", "kinds"},         # 0.10.227: EmailOperator (template_vars)
    "DbtCommandAssetComponent": {"owners", "asset_tags", "description", "kinds"},        # 0.10.227: one dbt command in a BashOperator
    "SparkSubmitAssetComponent": {"owners", "asset_tags", "description", "kinds"},       # 0.10.227: SparkSubmitOperator without templates
    "HiveQueryAssetComponent": {"owners", "asset_tags", "description", "kinds"},         # 0.10.227: HiveOperator without templates
    "PipesPythonAssetComponent": {"owners", "asset_tags", "description", "kinds"},          # 0.10.232: a virtualenv task in its own uv environment
}


# How each registry component runs, as its execution kind (after the systems the operator names; dagster_idioms.kinds_for).
DOP_COMPONENTS = {"SqlAssetComponent", "ShellCommandAssetComponent", "DbtCommandAssetComponent",     # 0.10.232: `depends_on_past: true` (#219)
                  "SparkSubmitAssetComponent", "HiveQueryAssetComponent", "EmailSendAssetComponent",  # 0.10.233: the same field (#222)
                  "TriggerJobAssetComponent", "SSHAssetComponent", "TaskChainAssetComponent"}
COMPONENT_EXEC_KIND = {"ShellCommandAssetComponent": "shell", "PythonCallableAssetComponent": "python", "WaitUntilAssetComponent": "sensor", "K8sJobAssetComponent": "kubernetes",
                       "TriggerJobAssetComponent": "dagster", "SqlAssetComponent": "sql", "EmailSendAssetComponent": "email", "DbtCommandAssetComponent": "dbt",
                       "SparkSubmitAssetComponent": "spark", "HiveQueryAssetComponent": "hive", "PipesPythonAssetComponent": "python"}


def component_meta_attrs(typ: str, dag: dict[str, Any], t: dict[str, Any] | None) -> dict[str, Any]:
    """`owners`, `asset_tags` and `description` attributes for one registry component of `--output components`, only those the component's schema has."""
    fields = COMPONENT_META_FIELDS.get(typ, set())
    out: dict[str, Any] = {}
    if t is None:                                                  # a schedule has no task: the DAG's own description
        d_ = dag.get("description") or dag.get("doc_md")
        return {"description": str(d_).strip()[:2000]} if "description" in fields and d_ and str(d_).strip() else {}
    if "owners" in fields and asset_owners(t):
        out["owners"] = asset_owners(t)
    if "asset_tags" in fields and asset_tags(dag):
        out["asset_tags"] = asset_tags(dag)
    if "description" in fields and asset_description(dag, t):
        out["description"] = asset_description(dag, t)
    if "kinds" in fields:                                          # dagster_idioms.py: the systems the operator names, then how the component runs
        ks = DI.kinds_for(str(t.get("orig_type") or t.get("type") or ""), {COMPONENT_EXEC_KIND[typ]} if typ in COMPONENT_EXEC_KIND else set())
        if ks:
            out["kinds"] = ks
    if "freshness_max_lag_minutes" in fields:
        fm = DI.freshness_minutes(dag.get("timetable"), t.get("sla_s"))
        if fm:
            out["freshness_max_lag_minutes"] = fm
    return out


def key_from_asset(ref: str) -> list[str]:
    """Airflow asset/dataset name or URI -> Dagster key path (s3://bucket/a/b -> [s3, bucket, a, b]).
    With --dataset-keys script-orchestrator: one flat key named as the script_orchestrator component names it.
    A reference of the form `keyparts:a|b` is an asset key given directly (a task of another DAG)."""
    if ref.startswith("keyparts:"):
        return ref[len("keyparts:"):].split("|")
    ref = ASSET_NAMES.get(ref, ref)
    if DATASET_KEYS == "script-orchestrator":
        cleaned = re.sub(r"^[a-z]+://", "", ref)
        cleaned = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_]", "_", cleaned)).strip("_")
        return [f"airflow_dataset_{cleaned}"]
    u = urlparse(ref)
    parts = [u.scheme, u.netloc, *u.path.strip("/").split("/")] if u.scheme and u.netloc else [ref]
    return [safe(p) for p in parts if p]


# --------------------------------------------------------------------------------------------------------------------
# Callable extraction: the function source plus exactly the module-level code it needs
# --------------------------------------------------------------------------------------------------------------------
def _free_names(fn: ast.FunctionDef) -> set[str]:
    local = {a.arg for a in [*fn.args.args, *fn.args.kwonlyargs, *fn.args.posonlyargs]}
    for extra in (fn.args.vararg, fn.args.kwarg):
        if extra:
            local.add(extra.arg)
    used: set[str] = set()
    probe = ast.Module(body=[*fn.body], type_ignores=[])          # decorators are dropped, so they are not dependencies
    for n in ast.walk(probe):
        if isinstance(n, ast.Name):
            (used if isinstance(n.ctx, ast.Load) else local).add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            local.add(n.name)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            local.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                local.add((a.asname or a.name).split(".")[0])
        elif isinstance(n, ast.arg):
            local.add(n.arg)
    for d in [*fn.args.defaults, *[x for x in fn.args.kw_defaults if x is not None]]:   # default values run in the enclosing scope
        for n in ast.walk(d):
            if isinstance(n, ast.Name):
                used.add(n.id)
    glob = {g for n in ast.walk(probe) if isinstance(n, ast.Global) for g in n.names}   # `global x`: x is the module's, read or assigned here, so its module-level definition is needed
    return (used | glob) - (local - glob) - set(dir(builtins))


def _annotation_names(node: ast.AST) -> set[str]:
    """Names used in the argument and return annotations of a definition (and, for a class, of its methods): a copy without `from __future__ import annotations` evaluates them when it is defined."""
    out: set[str] = set()
    for a in ast.walk(node):
        anns = [a.annotation] if isinstance(a, ast.arg) and a.annotation is not None else ([a.returns] if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef)) and a.returns is not None else [])
        for ann in anns:
            out |= {n.id for n in ast.walk(ann) if isinstance(n, ast.Name)}
    return out


def _type_only_names(node: ast.AST, isinstance_too: bool = False) -> set[str]:
    """Names a definition uses only as types: in annotations, or as the first argument of `cast(...)` / `typing.cast(...)`, which returns its second argument unchanged.
    An Airflow class used only so (`cast(TaskInstance, context["ti"])`) is not a dependency: the copy binds the name to `object`."""
    typed: list[ast.Name] = []
    for a in ast.walk(node):
        anns = []
        if isinstance(a, ast.arg) and a.annotation is not None:
            anns.append(a.annotation)
        elif isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef)) and a.returns is not None:
            anns.append(a.returns)
        elif isinstance(a, ast.AnnAssign):
            anns.append(a.annotation)
        elif isinstance(a, ast.Call) and a.args and ((isinstance(a.func, ast.Name) and a.func.id == "cast") or (isinstance(a.func, ast.Attribute) and a.func.attr == "cast")):
            anns.append(a.args[0])
        elif isinstance_too and isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id in ("isinstance", "issubclass") and len(a.args) == 2:
            anns.append(a.args[1])
        for ann in anns:
            typed += [n for n in ast.walk(ann) if isinstance(n, ast.Name)]
    ids = {id(n) for n in typed}
    other = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and id(n) not in ids}
    return {n.id for n in typed} - other


TI_IMPORTS = {("airflow.models", "TaskInstance"), ("airflow.models.taskinstance", "TaskInstance")}


def _runtime_task_instance(node: ast.AST, mod: str, al: Any, name: str) -> bool:
    """`from airflow.models import TaskInstance` used only in annotations, `cast(...)` or `isinstance` / `issubclass`: the runtime's TaskInstance (the class context["ti"] is)
    keeps that meaning, so the import is provided by the runtime. Any other use (a metadata query) stays a loud stub."""
    return al is not None and (mod, al.name) in TI_IMPORTS and name in _type_only_names(node, isinstance_too=True)


def _deps_of(node: ast.AST) -> set[str]:
    """The module-level names a copied definition needs: a function's free names, or for a class the free names of each method (parameters and locals are not dependencies), its class-level statements,
    decorators and bases, minus the names the class defines itself."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        free_ = _free_names(node)
        for d in node.decorator_list:               # a helper is copied with its decorators (`@provide_session`, `@lru_cache`): they need their names too
            free_ |= _loads(d)
        return free_
    if not isinstance(node, ast.ClassDef):
        return _loads(node)
    free: set[str] = set()
    own: set[str] = set()
    for st in node.body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            own.add(st.name)
            free |= _free_names(st)
            for d in st.decorator_list:
                free |= _loads(d)
        else:
            free |= _loads(st)
            own |= {t.id for a in ast.walk(st) if isinstance(a, ast.Assign) for t in a.targets if isinstance(t, ast.Name)}
    for b in [*node.bases, *node.decorator_list]:
        free |= _loads(b)
    return free - own - {node.name}


_PLAIN_CALLS = {"dict", "list", "set", "tuple", "str", "int", "float", "bool", "len", "range", "sorted", "min", "max", "sum", "frozenset", "reversed", "abs", "round"}


def _plain_local(value: ast.AST) -> bool:
    """A DAG-function local whose value is plain data: literals, containers, names, attribute reads, operators, f-strings, comprehensions, and builtin calls over those."""
    for n in ast.walk(value):
        if isinstance(n, (ast.Await, ast.Yield, ast.YieldFrom, ast.NamedExpr, ast.Lambda)):
            return False
        if isinstance(n, ast.Call) and not (isinstance(n.func, ast.Name) and n.func.id in _PLAIN_CALLS):
            return False
    return True


class ModuleIndex:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self.src = Path(path).read_text(encoding="utf-8")
        self.tree = ast.parse(self.src)
        self.defs: dict[str, tuple[str, ast.AST]] = {}
        for node in self.tree.body:
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.defs[(a.asname or a.name).split(".")[0]] = ("import", node)
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    self.defs[a.asname or a.name] = ("import", node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.defs[node.name] = ("def", node)
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                self.defs[node.targets[0].id] = ("assign", node)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                self.defs[node.target.id] = ("assign", node)

        # plain helper functions defined inside the DAG function or `with DAG(...)` block (a skip condition, a date helper): usable when they use nothing but module names
        for top in self.tree.body:
            body = top.body if isinstance(top, (ast.FunctionDef, ast.With)) else []
            for node in body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.decorator_list and node.name not in self.defs:
                    self.defs[node.name] = ("def", node)
            # a helper that closes over the DAG function's locals: the locals it reads are copied in too when they are plain values (constants, containers, f-strings,
            # arithmetic over other such names; no call except a builtin). A local that holds a task's output, an Airflow object or any other call stays unresolved: loud.
            for node in body:
                tgt = (node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else getattr(node, "target", None)) if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
                if isinstance(tgt, ast.Name) and getattr(node, "value", None) is not None and tgt.id not in self.defs and _plain_local(node.value):
                    self.defs[tgt.id] = ("assign", node)

    def package_parts(self) -> list[str]:
        """The dotted package of this module's folder: every folder up from it that has an `__init__.py` (empty when the module is not inside a package)."""
        parts: list[str] = []
        d = self.path.resolve().parent
        while (d / "__init__.py").is_file() and d != d.parent:
            parts.insert(0, d.name)
            d = d.parent
        return parts

    def seg(self, node: ast.AST) -> str:
        if isinstance(node, ast.ImportFrom) and node.level > 0:      # `from .data_uploader import X` copied out of `utils/main.py` into the DAG module: written as `from utils.data_uploader import X`, and the package is copied into project_modules/
            pkg = self.package_parts()
            if len(pkg) >= node.level:
                base = pkg[:len(pkg) - (node.level - 1)]
                modname = ".".join([*base, *(node.module.split(".") if node.module else [])])
                if modname:
                    return ast.unparse(ast.ImportFrom(module=modname, names=node.names, level=0))
        text = ast.get_source_segment(self.src, node) or ""
        if isinstance(node, ast.ClassDef) and node.decorator_list:           # a copied class keeps its decorators (`@dataclass`): the segment starts at `class`
            first = min(d.lineno for d in node.decorator_list)
            text = "\n".join(self.src.splitlines()[first - 1:node.end_lineno])
            text = textwrap.dedent(text) if getattr(node, "col_offset", 0) else text
            return text
        if getattr(node, "col_offset", 0):                     # a nested definition: restore the first line's indent so the block dedents
            text = textwrap.dedent(" " * node.col_offset + text)
        return text


def shim_rewrite(text: str) -> str | None:
    """A project helper file whose only uses of Airflow are imports of names the generated runtime provides (`from airflow.models import Variable`, `BaseHook`, ...):
    the same text with those imports taken from the runtime instead, so the file can be copied into project_modules/. None when the file uses Airflow in any other way."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    lines = text.splitlines(keepends=True)
    edits: list[tuple[int, int, str]] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.level == 0 and (n.module or "").split(".")[0] == "airflow":
            if not all((n.module, a.name) in SHIM_IMPORTS and not re.search(r"(Operator|Sensor|Trigger|Notifier|TriggerArgs|TriggerEvent)$", a.name) for a in n.names):
                return None                                  # operators, triggers and notifiers are shims for converting a DAG's own classes, not for helper code that builds tasks
            names = ", ".join(a.name + (f" as {a.asname}" if a.asname and a.asname != a.name else "") for a in n.names)
            indent = re.match(r"\s*", lines[n.lineno - 1]).group(0)
            edits.append((n.lineno, n.end_lineno or n.lineno, f"{indent}from {RUNTIME_MODULE[0]} import {names}   # was: from {n.module} import ...\n"))
    if not edits:
        return None
    for start, end, new in sorted(edits, reverse=True):
        lines[start - 1:end] = [new]
    out = "".join(lines)
    return out if not mentions_airflow(out) else None


def mentions_airflow(text: str) -> bool:
    """Whether code refers to the `airflow` package: a name `airflow`, an import of `airflow...`, or a string that is itself a dotted `airflow.x` path. The word inside an ordinary string (a bucket or host name such as
    `aws_default@airflow-tutorial-data`, a message) is not a reference."""
    try:
        tree = ast.parse(textwrap.dedent(text))
    except SyntaxError:
        return bool(re.search(r"\bairflow\b", text))
    for n in ast.walk(tree):
        if (isinstance(n, ast.Name) and n.id == "airflow") or (isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "airflow") \
                or (isinstance(n, ast.Import) and any(a.name.split(".")[0] == "airflow" for a in n.names)) \
                or (isinstance(n, ast.Constant) and isinstance(n.value, str) and re.fullmatch(r"airflow(\.\w+)+", n.value)):
            return True
    return False


def _loads(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)} - set(dir(builtins))


def repo_local_module_file(source_file: str, mod: str) -> Path | None:
    """A module imported under the `airflow.` namespace that is a file of the PROJECT being converted (Airflow's own example DAGs keep `airflow/example_dags/libs/helper.py` beside the DAGs),
    not the installed Airflow package: found by walking up from the DAG file."""
    rel = Path(*mod.split("."))
    here = Path(source_file).resolve().parent if source_file else None
    for r in ([here, *here.parents] if here else []):
        for cand in (r / rel.with_suffix(".py"), r / rel / "__init__.py"):
            if cand.exists() and "site-packages" not in cand.parts:
                return cand
    return None


AIRFLOW_METADATA_EQUIVALENTS = [
    (r"\bDagRun\b|\bDagBag\b|\bDagModel\b|\bDagRunState\b", "DagRun / DagBag", "context.instance.get_runs(...) and context.run (a DagsterInstance), or run tags for the logical date"),
    (r"\bTaskInstance\b|\bTaskInstanceKey\b|\bTaskInstanceState\b", "TaskInstance", "context.instance.get_run_records(...) / the run's step events (DagsterInstance); for the current step, the op context"),
    (r"\bXCom\b|\bBaseXCom\b", "XCom", "the value a step returns (an upstream asset's value through the IO manager) or context.instance.get_latest_materialization_event(AssetKey(...)).asset_materialization.metadata"),
    (r"\bprovide_session\b|\bcreate_session\b|\bsettings\b|\bSession\b|\bsession\b", "provide_session / a SQLAlchemy session on the Airflow metadata DB",
     "a DagsterInstance (context.instance): there is no SQL session on Dagster's storage to hand a callable"),
    (r"\bPool\b|\bTrigger\b|\bLog\b|\bSlaMiss\b", "an Airflow metadata model", "the matching Dagster concept (pool= on an op, a sensor, the event log) through context.instance"),
]


def airflow_api_hint(text: str, what: str = "") -> str:
    """For a callable that reaches the Airflow metadata database or its session: which call, and the Dagster equivalent. Empty when the text uses none of them."""
    for pat, call, eq in AIRFLOW_METADATA_EQUIVALENTS:
        m = re.search(pat, text)
        if m:
            return f" [{what or m.group(0)}: {call}; the Dagster equivalent is {eq}]"
    return ""


_ORM_MIRRORED_QUERY = {"filter", "filter_by", "first", "one", "one_or_none", "all", "count"}
_ORM_NOOP = {"commit", "rollback", "flush", "close", "expunge_all"}


def orm_residue(node: ast.AST) -> list[str]:
    """What a copied custom operator class (or callable) still does with a SQLAlchemy session that the runtime's stand-in (`provide_session`, `create_session`, `settings.Session()`, see runtime.py) does not serve:
    anything but `session.query(Variable | Connection)` with filter / filter_by / first / one / one_or_none / all / count, and the no-op commit / rollback / flush / close. Each entry is a short phrase naming the call;
    an empty list means the code uses no session or only the mirrored part. Such a call fails loudly when the task runs (NotImplementedError naming it), so the task is not a verified conversion."""
    sess: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(isinstance(d, ast.Name) and d.id == "provide_session" or isinstance(d, ast.Attribute) and d.attr == "provide_session" for d in n.decorator_list):
                sess |= {a.arg for a in [*n.args.args, *n.args.kwonlyargs] if a.arg in ("session", "sess")}
        elif isinstance(n, ast.withitem) and isinstance(n.context_expr, ast.Call) and isinstance(n.optional_vars, ast.Name) \
                and re.search(r"create_session|Session$", ast.unparse(n.context_expr.func)):
            sess.add(n.optional_vars.id)
        elif isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and re.search(r"(^|\.)(Session|create_session)$", ast.unparse(n.value.func)) \
                and "Session" in ast.unparse(n.value.func):
            sess |= {t.id for t in n.targets if isinstance(t, ast.Name)}
    if not sess:
        return []
    out: list[str] = []

    def root_and_chain(e: ast.AST) -> tuple[str | None, list[str], list[ast.Call]]:
        names: list[str] = []
        calls: list[ast.Call] = []
        while True:
            if isinstance(e, ast.Call):
                calls.append(e)
                e = e.func
            elif isinstance(e, ast.Attribute):
                names.append(e.attr)
                e = e.value
            else:
                break
        return (e.id if isinstance(e, ast.Name) else None), names[::-1], calls[::-1]

    for n in ast.walk(node):
        if not isinstance(n, ast.Call):
            continue
        root, names, calls = root_and_chain(n)
        if root not in sess or not names or n is not (calls[-1] if calls else None):
            continue
        if names[0] == "query":
            model = ast.unparse(calls[0].args[0]) if calls and calls[0].args else "?"
            if len(calls[0].args) != 1 or model not in ("Variable", "Connection"):
                out.append(f"session.query({', '.join(ast.unparse(a) for a in calls[0].args)})")
            else:
                out += [f"session.query({model}).{m}(...)" for m in names[1:] if m not in _ORM_MIRRORED_QUERY]
        elif names[0] not in _ORM_NOOP:
            out.append(f"session.{names[0]}(...)")
    return sorted(set(out))


def _imports_airflow(path: Path, seen: set[str] | None = None) -> bool:
    """Whether importing this repo module needs Airflow: it imports `airflow...` itself, or a repo module that does (followed through absolute and relative imports found under the project)."""
    seen = seen if seen is not None else set()
    if str(path) in seen:
        return False
    seen.add(str(path))
    try:
        idx = ModuleIndex(str(path))
    except (OSError, SyntaxError):
        return False
    for node in idx.tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if mentions_airflow(idx.seg(node)):
                return True
            mod = ast.parse(idx.seg(node)).body[0]
            names = [getattr(mod, "module", None)] if isinstance(mod, ast.ImportFrom) else [a.name for a in mod.names]
            for m in names:
                lf = repo_local_module_file(str(path), m) if m and getattr(mod, "level", 0) == 0 else None
                if lf is not None and lf != path and _imports_airflow(lf, seen):
                    return True
    return False


def airflow_tainted_import(src_file: str, node: ast.AST, name: str) -> tuple[Path, str, str] | None:
    """`from repo.module import name` where repo.module is a file of the project that needs Airflow to import: (that file, the original name, an alias line or ""), so the caller copies the definition instead of the import
    (the package cannot be copied into project_modules/ as it is: it would import Airflow in an environment that has none). None for any other import."""
    if not isinstance(node, ast.ImportFrom):
        return None
    al = next((a for a in node.names if (a.asname or a.name) == name), None)
    seg = ast.parse(ModuleIndex(src_file).seg(node)).body[0]
    mod = getattr(seg, "module", None)
    if al is None or not mod or getattr(seg, "level", 0) or mod.split(".")[0] == "airflow":
        return None
    lf = repo_local_module_file(src_file, mod)
    if lf is None or not _imports_airflow(lf):
        return None
    return lf, al.name, (f"{al.asname} = {al.name}" if al.asname and al.asname != al.name else "")


def inline_local_helper(modfile: Path, name: str, out: dict[int, str], counter: list[int], seen: set[tuple[str, str]], where: str) -> None:
    """Copy the definition of `name` from a repo-local module (and what it uses, from that module) into `out`, dependencies first. Anything that is not plain Python stays a loud deferral."""
    if (str(modfile), name) in seen:
        return
    seen.add((str(modfile), name))
    idx2 = ModuleIndex(str(modfile))
    hit = idx2.defs.get(name)
    if hit is None:
        raise Defer(f"{name!r} is not defined in the repo-local module {modfile.name} (used by {where})")
    kind, node = hit
    seg = idx2.seg(node)
    if kind == "import":
        mod = getattr(node, "module", None) or ""
        al_ = next((a for a in getattr(node, "names", []) if (a.asname or a.name) == name), None)
        if al_ is not None and (mod, al_.name) in SHIM_IMPORTS:               # provided by the generated runtime (star-imported)
            if al_.asname and al_.asname != al_.name:
                counter[0] += 1
                out[counter[0]] = f"{al_.asname} = {al_.name}"
            return
        if _runtime_task_instance(idx2.tree, mod, al_, name):
            if al_.asname and al_.asname != al_.name:
                counter[0] += 1
                out[counter[0]] = f"{al_.asname} = {al_.name}"
            return
        if mod.split(".")[0] == "airflow" or mentions_airflow(seg):
            raise Defer(f"{name!r} (from {modfile.name}) depends on Airflow")
        tainted = airflow_tainted_import(str(modfile), node, name)
        if tainted is not None:                               # the name lives in another repo module that imports Airflow: its definition is copied from there too
            inline_local_helper(tainted[0], tainted[1], out, counter, seen, where)
            if tainted[2]:
                counter[0] += 1
                out[counter[0]] = tainted[2]
            return
        counter[0] += 1
        out[counter[0]] = seg
        return
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):         # `from repo.mod import x` inside the function, where repo.mod needs Airflow: x is copied instead and the import line goes
        for imp in [n_ for n_ in ast.walk(node) if isinstance(n_, ast.ImportFrom)]:
            copied = []
            for al_ in imp.names:
                tn = airflow_tainted_import(str(modfile), imp, al_.asname or al_.name)
                if tn is not None:
                    inline_local_helper(tn[0], tn[1], out, counter, seen, name)
                    if tn[2]:
                        counter[0] += 1
                        out[counter[0]] = tn[2]
                    copied.append(al_)
            if copied and len(copied) == len(imp.names):
                seg = seg.replace(ast.unparse(imp), "pass")
    if mentions_airflow(seg):
        raise Defer(f"{name!r} (from the repo-local module {modfile.name}) depends on Airflow")
    for dep in sorted((_free_names(node) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else _loads(node)) - {name}):
        if dep in idx2.defs:
            inline_local_helper(modfile, dep, out, counter, seen, name)
    counter[0] += 1
    out[counter[0]] = seg


def resolve_operator_class(info: dict[str, Any] | None, shims: set[str] | None = None, meta: dict[str, Any] | None = None, entry: str = "execute", base: str = "BaseOperator") -> tuple[str, list[str]]:
    """The source of a user-defined operator class (an `execute` method on a BaseOperator subclass) and the module-level code it needs. Also used for a notifier (`entry="notify"`, `base="BaseNotifier"`)."""
    shims = shims if shims is not None else set()
    meta = meta if meta is not None else {}
    if not info or "source" not in info:
        raise Defer(f"operator class source unavailable ({(info or {}).get('source_error', 'no class')})")
    try:
        tree = ast.parse(info["source"])
    except SyntaxError as e:
        raise Defer(f"operator class source does not parse: {e.msg}") from e
    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef)), None)
    methods = {m.name: m for m in (cls.body if cls else []) if isinstance(m, ast.FunctionDef)}
    starts_from_trigger = entry == "execute" and cls is not None and any(isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "start_trigger_args" for t in st.targets) for st in cls.body)
    if cls is None or (entry not in methods and not starts_from_trigger):
        raise Defer(f"operator class without a {entry} method" + (" (and no `start_trigger_args`: Airflow itself raises NotImplementedError when it runs the task)" if entry == "execute" else ""))
    inner_shims = [n for n in ast.walk(cls) if isinstance(n, ast.ImportFrom) and n.module and all((n.module, a.name) in SHIM_IMPORTS for a in n.names)]
    for n in inner_shims:
        shims.update(a.name for a in n.names)
    body_text = ast.unparse(ast.Module(body=[*cls.body], type_ignores=[]))
    for n in inner_shims:
        body_text = body_text.replace(ast.unparse(n), "")
    if mentions_airflow(body_text):
        raise Defer("operator class uses the Airflow API (a direct airflow reference)")
    if re.search(r"\bself\.(?:xcom_push|xcom_pull)\b|\bset_xcom\b", body_text):                 # `context["ti"].xcom_push(...)` is rebuilt; the BaseOperator's own methods are not
        raise Defer("operator class calls self.xcom_push / self.xcom_pull (use context['ti'].xcom_push / xcom_pull, which the runtime rebuilds)")
    meta["skips"] = "AirflowSkipException" in info["source"]
    meta["orm"] = orm_residue(cls)
    idx = ModuleIndex(info["file"])
    type_only = _type_only_names(cls)
    local_counter = [0]
    class_level = {t.id for st in cls.body if isinstance(st, ast.Assign) for t in st.targets if isinstance(t, ast.Name)} | set(methods)
    needed: dict[int, str] = {}
    seen: set[str] = set()

    def need(names: set[str], where: str) -> None:
        for name in sorted(names):
            if name in seen or name in class_level:
                continue
            seen.add(name)
            if name in ("af_loop", "af_loop_ti"):                                # provided by the generated runtime (a converted task-group loop)
                continue
            hit = idx.defs.get(name)
            if hit is None:
                raise Defer(f"unresolved name {name!r} in {where}")
            kind, node = hit
            if kind == "import":
                mod = getattr(node, "module", None) or (node.names[0].name if isinstance(node, ast.Import) else "")
                al = next((a for a in node.names if (a.asname or a.name) == name), None) if isinstance(node, ast.ImportFrom) else None
                if al is not None and (mod, al.name) in SHIM_IMPORTS:
                    shims.add(al.name)
                    if al.asname and al.asname != al.name:
                        needed[node.lineno] = f"{al.asname} = {al.name}"
                    continue
                if _runtime_task_instance(cls, mod, al, name):
                    shims.add(al.name)
                    if al.asname and al.asname != al.name:
                        needed[node.lineno] = f"{al.asname} = {al.name}"
                    continue
                if mod.split(".")[0] == "airflow" and name in type_only:
                    needed[-20_000_000 + len(needed)] = f"{name} = object   # {mod}.{al.name if al is not None else name}: used only as a type here"
                    continue
                if mod.split(".")[0] == "airflow":
                    raise Defer(f"operator class depends on an Airflow import ({mod}.{al.name if al is not None else ''})" + airflow_api_hint(al.name if al is not None else mod, al.name if al is not None else mod))
                taint = airflow_tainted_import(info["file"], node, name)
                if taint is not None:
                    loc_: dict[int, str] = {}
                    inline_local_helper(taint[0], taint[1], loc_, local_counter, set(), cls.name)
                    needed.update({-10_000_000 + k: v for k, v in loc_.items()})
                    if taint[2]:
                        local_counter[0] += 1
                        needed[-10_000_000 + local_counter[0]] = taint[2]
                    continue
                needed[node.lineno] = idx.seg(node)
                continue
            if mentions_airflow(idx.seg(node)):
                raise Defer(f"{name!r} (used by the operator class) depends on Airflow")
            needed[node.lineno] = idx.seg(node)
            need(_deps_of(node), name)
            need({n_ for n_ in _annotation_names(node) if n_ in idx.defs and not (idx.defs[n_][0] == "import" and (getattr(idx.defs[n_][1], "module", None) or "").split(".")[0] == "airflow" and (getattr(idx.defs[n_][1], "module", None), n_) not in SHIM_IMPORTS)}, name)

    free = set()
    for m in methods.values():
        free |= _free_names(m)
        for d in m.decorator_list:                               # the copy keeps a method's decorators (`@provide_session`): they need their imports like any other name
            free |= _loads(d)
    for st in cls.body:                                          # class-level statements and the base classes run in the module's scope
        if not isinstance(st, ast.FunctionDef):
            free |= _loads(st)
    for b in cls.bases:
        free |= _loads(b)
    need(free - {base, "apply_defaults", "Context", "super", "self"}, cls.name)
    module_classes = {k for k, (kind, nd) in idx.defs.items() if kind == "def" and isinstance(nd, ast.ClassDef)}
    for n in cls.bases:                                          # BaseOperator itself, the SQL operator bases (the runtime's shims over the registry SQL resource), or a class of the same module (copied with it)
        if not (isinstance(n, ast.Name) and (n.id == base or n.id in SQL_BASES or n.id in module_classes)):
            raise Defer(f"operator class extends {ast.unparse(n)}, not {base}")
    if base != "BaseOperator":
        shims.add(base)
    lines = textwrap.dedent(info["source"]).splitlines()
    for n in inner_shims:
        indent = re.match(r"\s*", lines[n.lineno - 1]).group(0)
        lines[n.lineno - 1:n.end_lineno] = [indent + "pass"] + [""] * (n.end_lineno - n.lineno)
    start = next(i for i, l in enumerate(lines) if re.match(r"class\s", l))
    body_src = "\n".join(lines[start:])
    for m_ in set(re.findall(r"trigger_cls\s*=\s*['\"][\w.]*?(\w+)['\"]", body_src)):          # `StartTriggerArgs(trigger_cls="pkg.mod.MyTrigger")`: the class defined in the operator's module is used directly
        if idx.defs.get(m_, ("", None))[0] == "def" and isinstance(idx.defs[m_][1], ast.ClassDef):
            need({m_}, cls.name)
            body_src = re.sub(r"(trigger_cls\s*=\s*)['\"][\w.]*?" + m_ + r"['\"]", r"\1" + m_, body_src)
    typing_used = sorted(n for n in ("Any", "Callable", "Dict", "Iterable", "List", "Mapping", "Optional", "Sequence", "Set", "Tuple", "Union")
                         if re.search(rf"\b{n}\b", body_src) and not any(re.search(rf"\b{n}\b", v) for v in needed.values()))
    if typing_used:                                              # annotations in the class body name typing classes the original module imported
        needed[-1] = "from typing import " + ", ".join(typing_used)
    return body_src, [needed[k] for k in sorted(needed)]


def _strip_asset_watchers(node: ast.AST) -> str | None:
    """`name = Asset(..., watchers=[...])` (or Dataset): the same assignment without `watchers`, or None when the node is not that."""
    val = getattr(node, "value", None)
    if not (isinstance(node, ast.Assign) and isinstance(val, ast.Call) and isinstance(val.func, ast.Name) and val.func.id in ("Asset", "Dataset")
            and any(k.arg == "watchers" for k in val.keywords)):
        return None
    val.keywords = [k for k in val.keywords if k.arg != "watchers"]
    return ast.unparse(node)


def named_kwargs(kws: dict[str, Any], meta: dict[str, Any], n_pos: int = 0) -> dict[str, Any]:
    """PythonOperator's rule for a callable without **kwargs: op_kwargs are merged into the context and only the parameters the callable
    names are passed, so a key it does not name (or one op_args already filled) is dropped, not an error. Airflow runs
    `def f(): ...` with `op_kwargs={"x": 1}`; calling it as f(x=1) raises TypeError."""
    if meta.get("var_kw") or "kw_params" not in meta:
        return kws
    params = meta["kw_params"]
    filled = set(params[:min(meta.get("n_args", 0), max(0, n_pos - meta.get("n_posonly", 0)))])      # op_args fill the positional parameters first
    return {k: v for k, v in kws.items() if k in params and k not in filled}


def resolve_callable(info: dict[str, Any] | None, shims: set[str] | None = None, meta: dict[str, Any] | None = None,
                     context_arg: bool = False) -> tuple[str, list[str]]:
    """(function source without decorators, support blocks in source order). Raises Defer with the reason.

    `shims` collects compatibility shims the code relies on (names provided by the runtime module); `meta` receives how the
    callable uses the Airflow task context: needs_ctx (context names, **kwargs or get_current_context) and needs_ti (ti/xcom_pull)."""
    shims = shims if shims is not None else set()
    meta = meta if meta is not None else {}
    if not info or "source" not in info:
        raise Defer(f"callable source unavailable ({(info or {}).get('source_error', 'no callable')})")
    if info.get("name") == "<lambda>" or info["source"].lstrip().startswith("lambda"):
        raise Defer("callable is a lambda")
    try:
        tree = ast.parse(info["source"])
    except SyntaxError as e:
        raise Defer(f"callable source does not parse: {e.msg}") from e
    fn = next((n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
    if fn is None:
        raise Defer("callable is not a plain function")
    if isinstance(fn, ast.AsyncFunctionDef):
        meta["async"] = True                                     # run with asyncio.run (af_sync wraps it where the task is emitted)
    named = [a.arg for a in [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]]
    if context_arg and named:
        named = named[1:]                                        # a callback's first parameter is the whole context dict, whatever it is called
    unsupported = sorted(set(named) & (KNOWN_CTX - SUPPORTED_CTX) - {"templates_dict"})
    if unsupported:
        raise Defer(f"callable uses Airflow task context names the runtime does not rebuild {unsupported}")
    ctx_named = sorted(set(named) & SUPPORTED_CTX)
    inner_shims = [n for n in ast.walk(fn) if isinstance(n, ast.ImportFrom) and n.module and all((n.module, a.name) in SHIM_IMPORTS for a in n.names)]
    for n in inner_shims:                                        # `from airflow.exceptions import AirflowSkipException` inside the function: the runtime provides the name
        shims.update(a.name for a in n.names)
    body_text = ast.unparse(ast.Module(body=[*fn.body], type_ignores=[]))
    for n in inner_shims:
        body_text = body_text.replace(ast.unparse(n), "")
    if mentions_airflow(body_text) or re.search(r"\bset_xcom\b", body_text):
        raise Defer("callable uses the Airflow API (a direct airflow reference)" + airflow_api_hint("\n".join(ln for ln in body_text.splitlines() if "airflow" in ln)))
    for n in (m for stmt in [*fn.body, *fn.args.defaults, *[d for d in fn.args.kw_defaults if d is not None]] for m in ast.walk(stmt)):    # the body, not the decorators (`@task.sensor` is not the `task` context object)
        obj = n.value if isinstance(n, ast.Attribute) else None
        if isinstance(obj, ast.Subscript) and isinstance(obj.slice, ast.Constant):
            obj_name = obj.slice.value
        else:
            obj_name = obj.id if isinstance(obj, ast.Name) else None
        if obj_name == "task" and n.attr == "python_callable":
            meta["python_callable"] = True                       # `task.python_callable`: the runtime hands the step's own function back, carrying the original source (af_keep_source, below)
        elif obj_name in CTX_ATTRS and n.attr not in CTX_ATTRS[obj_name]:
            raise Defer(f"callable uses {obj_name}.{n.attr}, which the runtime's {obj_name} does not provide")
    conds = []
    cond_names: set[str] = set()                                 # @task.run_if(cond) / @task.skip_if(cond): the condition decides at run time whether the task skips itself
    for dec in fn.decorator_list:
        if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr in ("run_if", "skip_if") and dec.args:
            if not isinstance(dec.args[0], (ast.Lambda, ast.Name)):
                raise Defer(f"@task.{dec.func.attr} with a condition that is neither a lambda nor a function defined in the DAG file")
            conds.append((dec.func.attr == "run_if", ast.unparse(dec.args[0])))
            if isinstance(dec.args[0], ast.Name):
                cond_names.add(dec.args[0].id)                   # a named condition function is copied with the callable's other support code
    meta["conds"] = conds[::-1]                                  # decorators apply bottom up
    meta["skips"] = "AirflowSkipException" in info["source"] or bool(conds)
    meta["var_kw"] = fn.args.kwarg.arg if fn.args.kwarg else None
    meta["kw_params"] = [a.arg for a in [*fn.args.args, *fn.args.kwonlyargs]]       # the names a keyword argument can fill (not positional-only)
    meta["n_posonly"] = len(fn.args.posonlyargs)
    meta["n_args"] = len(fn.args.args)
    meta["ctx_named"] = ctx_named
    meta["needs_ti"] = bool({"ti", "task_instance"} & set(ctx_named)) or bool(re.search(r"\bxcom_pull\b|\bti\b|\btask_instance\b", body_text))
    _no_pull = re.sub(r"\b(?:ti|task_instance)\.(?:id|map_index|dag_id|task_id|run_id|try_number|xcom_push)\b", "", body_text)
    meta["needs_xcom"] = bool(re.search(r"\bxcom_pull\b|\bti\b|\btask_instance\b", _no_pull))           # `ti.map_index` and the like need the ti but pull nothing: only an xcom_pull needs the upstream values wired in
    meta["needs_ctx"] = bool(conds) or bool(ctx_named) or bool(fn.args.kwarg) or "get_current_context" in body_text or bool(re.search(r"\bMetadata\b|\boutlet_events\b|\binlet_events\b", body_text))
    if not info.get("file"):                                     # a `@task` object passed as `python_callable`: the IR has its source but not the file it lives in, so the module-level code it needs cannot be found
        raise Defer(f"callable's module file is unknown ({info.get('source_error') or 'no file recorded'}): the module-level names it uses cannot be resolved")
    idx = ModuleIndex(info["file"])
    if meta.get("python_callable"):                              # where the function started in the original file (its first decorator's line, as `inspect.getsourcelines` counts), so the copy can answer inspect.getsource like the original
        lineno = 1
        for fn_ in ast.walk(idx.tree):
            if isinstance(fn_, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn_.name == info["name"] and (ast.get_source_segment(idx.src, fn_, padded=False) or "") .strip() in info["source"]:
                lineno = min([fn_.lineno, *[d.lineno for d in fn_.decorator_list]])
                break
        meta["python_callable"] = {"name": info["name"], "source": textwrap.dedent(info["source"]), "file": str(info["file"]), "lineno": lineno}
    needed: dict[int, str] = {}
    seen: set[str] = set()
    local_counter = [0]
    file_used = [False]
    type_only = _type_only_names(fn)

    def need(names: set[str], where: str) -> None:
        for name in sorted(names):
            if name in seen:
                continue
            seen.add(name)
            if name in ("af_loop", "af_loop_ti"):                                # provided by the generated runtime (a converted task-group loop)
                continue
            if name == "__file__":                               # the DAG file's own path: a shim constant (overridable by env), not the converted module's path
                file_used[0] = True
                continue
            if name in (info.get("closure") or {}):               # DAG factory: the enclosing function's argument or local, as it was for THIS generated DAG (recorded at extraction)
                needed[-30_000_000 + len(needed)] = f"{name} = {info['closure'][name]}"
                continue
            hit = idx.defs.get(name)
            if hit is None:
                raise Defer(f"unresolved name {name!r} in {where}")
            kind, node = hit
            if kind == "import":
                mod = getattr(node, "module", None) or (node.names[0].name if isinstance(node, ast.Import) else "")
                al = next((a for a in node.names if (a.asname or a.name) == name), None) if isinstance(node, ast.ImportFrom) else None
                if al is not None and (mod, al.name) in SHIM_IMPORTS:       # this name is provided by the generated runtime module (star-imported)
                    shims.add(al.name)
                    if al.asname and al.asname != al.name:
                        needed[node.lineno] = f"{al.asname} = {al.name}"
                    continue
                if _runtime_task_instance(fn, mod, al, name):
                    shims.add(al.name)
                    if al.asname and al.asname != al.name:
                        needed[node.lineno] = f"{al.asname} = {al.name}"
                    continue
                if mod.split(".")[0] == "airflow" and name in type_only:
                    needed[-20_000_000 + len(needed)] = f"{name} = object   # {mod}.{al.name if al is not None else name}: used only as a type here"
                    continue
                if mod.split(".")[0] == "airflow":
                    lf = repo_local_module_file(info["file"], mod) if al is not None else None
                    if lf is None:
                        raise Defer(f"callable depends on an Airflow import ({mod}.{al.name if al is not None else ''})" + airflow_api_hint(al.name if al is not None else mod, al.name if al is not None else mod))
                    loc: dict[int, str] = {}                      # the project's own helper that happens to live under the `airflow.` namespace: copied in as plain Python
                    inline_local_helper(lf, al.name, loc, local_counter, set(), info["name"])
                    needed.update({-10_000_000 + k: v for k, v in loc.items()})
                    if al.asname and al.asname != al.name:
                        needed[-10_000_000 + local_counter[0] + 1] = f"{al.asname} = {al.name}"
                        local_counter[0] += 1
                    continue
                needed[node.lineno] = idx.seg(node)
                continue
            if re.fullmatch(r"\s*\w+\s*=\s*\w+\.getLogger\(\s*['\"]airflow\.task['\"]\s*\)\s*", idx.seg(node)):     # `t_log = logging.getLogger("airflow.task")`: only a logger name, no Airflow code
                needed[node.lineno] = idx.seg(node)
                need(_loads(node), name)
                continue
            watch_stripped = _strip_asset_watchers(node)
            if watch_stripped is not None:                       # `Asset(..., watchers=[AssetWatcher(...)])`: the watchers belong to the schedule (a sensor), the callable only needs the asset
                needed[node.lineno] = watch_stripped
                need(_loads(ast.parse(watch_stripped)), name)
                continue
            if mentions_airflow(idx.seg(node)):
                raise Defer(f"{name!r} (used by the callable) depends on Airflow")
            seg_ = idx.seg(node)
            if re.match(rf"\s*{re.escape(name)}\s*=\s*ObjectStoragePath\(", seg_):          # a module-level `base = ObjectStoragePath("s3://conn@bucket/")`: built on first use, so an unset connection fails the task that uses it, not the import of the module
                seg_ = seg_.replace("ObjectStoragePath(", "af_lazy_path(", 1)
            needed[node.lineno] = seg_
            need(_deps_of(node), name)
            need({n_ for n_ in _annotation_names(node) if n_ in idx.defs and not (idx.defs[n_][0] == "import" and (getattr(idx.defs[n_][1], "module", None) or "").split(".")[0] == "airflow" and (getattr(idx.defs[n_][1], "module", None), n_) not in SHIM_IMPORTS)}, name)

    need(_free_names(fn), info["name"])
    need(cond_names, info["name"])
    drop: list[Any] = []                                         # annotations naming something the module does not carry (an Airflow class): removed from the copy
    for a in [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs, fn.args.vararg, fn.args.kwarg]:
        if a is not None and a.annotation is not None:
            drop.append((a, a.annotation))
    if fn.returns is not None:
        drop.append((None, fn.returns))
    bad_ann = []
    known_text = set(re.findall(r"\b\w+\b", "\n".join(needed.values())))
    for owner, node in drop:
        if any(isinstance(n, ast.Name) and not hasattr(builtins, n.id) and n.id not in known_text and n.id not in ("dg", "dagster")
               and n.id not in idx.defs or isinstance(n, ast.Name) and idx.defs.get(n.id, ("", None))[0] == "import" and n.id not in known_text and n.id not in shims
               for n in ast.walk(node)):
            bad_ann.append((owner, node))
    lines = textwrap.dedent(info["source"]).splitlines()
    for n in inner_shims:                                        # the import line goes; `pass` keeps the block valid
        indent = re.match(r"\s*", lines[n.lineno - 1]).group(0)
        lines[n.lineno - 1:n.end_lineno] = [indent + "pass"] + [""] * (n.end_lineno - n.lineno)
    for owner, node in sorted(bad_ann, key=lambda x: (x[1].lineno, x[1].col_offset), reverse=True):
        row = node.lineno - 1
        if owner is None:                                        # `-> T`
            m = re.search(r"\s*->\s*$", lines[row][:node.col_offset])
            lines[row] = lines[row][:m.start()] + lines[row][node.end_col_offset:] if m and node.end_lineno == node.lineno else lines[row]
        else:                                                    # `name: T`
            m = re.search(r"\s*:\s*$", lines[row][:node.col_offset])
            if m and node.end_lineno == node.lineno:
                lines[row] = lines[row][:m.start()] + lines[row][node.end_col_offset:]
    start = next(i for i, l in enumerate(lines) if re.match(r"(async\s+)?def\s", l))
    code_text = "\n".join(lines[start:])
    if any(isinstance(d, ast.Name) and d.id == "provide_session" or isinstance(d, ast.Attribute) and d.attr == "provide_session" for d in fn.decorator_list):
        shims.add("provide_session")                             # the other decorators are the framework's (`@task`); this one changes how the function is called, so the copy keeps it (the runtime provides it)
        code_text = "@provide_session\n" + code_text
    meta["orm"] = orm_residue(fn)
    if file_used[0]:
        code_text = re.sub(r"\b__file__\b", "_AF_DAG_FILE", code_text)
        needed = {k: (re.sub(r"\b__file__\b", "_AF_DAG_FILE", v) if isinstance(v, str) else v) for k, v in needed.items()}      # the module-level lines the callable uses (`root = dirname(abspath(__file__))`) too
        needed[-20_000_000] = (f"import os\n\n_AF_DAG_FILE = os.environ.get('AIRFLOW_DAG_FILE', {str(info['file'])!r})   # the original DAG file's path: set AIRFLOW_DAG_FILE where that file lives in "
                               "your deployment (`__file__` of the converted module would be a different file)")
    return code_text, [needed[k] for k in sorted(needed)]


# --------------------------------------------------------------------------------------------------------------------
# helpers shared by the per-task handlers
# --------------------------------------------------------------------------------------------------------------------
def is_custom(t: dict[str, Any]) -> bool:
    """A user-defined operator (an `execute` method on a BaseOperator subclass in the project, not a provider's) that nothing else here maps."""
    known = ELIDED | PY_TASKS | BASH | BASH_DEC | BRANCH | SHORT | CLOCK_BRANCH | SENSORS | TRIGGER | S3_OPS | SNOWFLAKE_OPS | PROV | COSMOS_STEP | {"ExternalTaskSensor"}
    return bool(t.get("operator_class")) and t["type"] not in known


def _walk_values(v: Any):
    yield v
    if isinstance(v, dict):
        for x in v.values():
            yield from _walk_values(x)
    elif isinstance(v, list):
        for x in v:
            yield from _walk_values(x)


def asset_fn_kwargs(t: dict[str, Any], kws: dict[str, str]) -> None:
    """An Airflow 3 `@asset` function receives its own asset as `self` and, as a parameter named after it, each asset it reads (an inlet): both are handed over as the runtime's `Asset` objects."""
    params = (t.get("callable") or {}).get("params") or []
    if "self" in params and t.get("outlet_assets"):
        kws["self"] = "Asset(name=%r, uri=%r)" % (t["outlet_assets"][0].get("name"), t["outlet_assets"][0].get("uri"))
    if t["type"] == "_AssetMainOperator":
        inl = {x for x in (t.get("inlets") or []) if isinstance(x, str)}
        for pn in params:
            if pn not in kws and pn not in ("self", "context") and pn in inl:
                kws[pn] = f"Asset(name={pn!r})"


def unplain_ctor_args(t: dict[str, Any]) -> list[str]:
    """Constructor arguments of a user-defined operator that cannot be written as code: an object the IR could only describe with its repr."""
    return [k for k, v in (t.get("args") or {}).items() if any(isinstance(x, dict) and "repr" in x for x in _walk_values(v))]


def ctor_expr(v: Any, params: dict[str, str]) -> str:
    """A constructor argument as Python: plain values as literals, and the structured forms the IR uses (datetime, time, timedelta, an ObjectStoragePath, an upstream value, a group item)."""
    if isinstance(v, dict):
        if "datetime" in v:
            return f"af_datetime.fromisoformat({v['datetime']!r})"
        if "time" in v:
            return f"af_time.fromisoformat({v['time']!r})"
        if "seconds" in v:
            return f"af_timedelta(seconds={v['seconds']!r})"
        if {"object_storage_path", "xcom_from", "group_arg", "repr", "asset_obj"} & set(v):
            return expr(v, params)
        return "{" + ", ".join(f"{k!r}: {ctor_expr(x, params)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(ctor_expr(x, params) for x in v) + "]"
    return repr(v)


def _local_roots(files: Any) -> list[Path]:
    """The folders Airflow keeps on sys.path for a DAG file: its own folder and the folders above it (the dags folder), and a `plugins/` folder beside any of them;
    also a `src/` folder beside a pyproject.toml, setup.py or setup.cfg (a package the project's image installs: its modules are the project's own, not pip packages)."""
    roots: list[Path] = []
    for f in ([files] if isinstance(files, str) else files):
        if f and Path(f).is_absolute():
            here = Path(f).resolve().parent
            for r in [here, *here.parents[:4]]:
                roots.append(r)
                if (r / "plugins").is_dir():
                    roots.append(r / "plugins")
                if (r / "src").is_dir() and any((r / n).is_file() for n in ("pyproject.toml", "setup.py", "setup.cfg")):
                    roots.append(r / "src")
    return roots


PROJECT_MARKERS = (".git", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "README.md", "README.rst", "README", "Dockerfile", "docker-compose.yml", ".gitignore")


def project_root_of(files: Any) -> Path | None:
    """The project folder of a DAG's source files: the nearest folder above them holding a project marker (.git, pyproject.toml, requirements.txt, README, Dockerfile, ...)."""
    for f in ([files] if isinstance(files, str) else files):
        if f and Path(f).is_absolute() and Path(f).exists():
            for r in Path(f).resolve().parents:
                if any((r / m).exists() for m in PROJECT_MARKERS):
                    return r
    return None


def repo_module_hits(mods: set[str], files: Any, cap: int = 5000) -> dict[str, Path]:
    """Imported names that are modules somewhere in the project (`<name>.py`, or a `<name>/` folder of .py files), though not where Airflow's import path finds them
    (the DAG appends a folder to sys.path itself, or the module is missing from the path Airflow sets up). They are the project's own code, never a pip requirement:
    a PyPI package of the same name would be unrelated."""
    root = project_root_of(files)
    if root is None or not mods:
        return {}
    out: dict[str, Path] = {}
    n = 0
    for q in root.rglob("*.py"):
        n += 1
        if n > cap:
            break
        if any(part in ("__pycache__", ".venv", "venv", "node_modules", ".git", "site-packages") for part in q.parts):
            continue
        if q.stem in mods and q.stem not in out:
            out[q.stem] = q
        if q.parent.name in mods and q.parent.name not in out:
            out[q.parent.name] = q.parent
    return out


def local_modules(mods: set[str], files: Any) -> set[str]:
    """The imported modules that live next to a source file or in a folder above it (a project's own `include/`, `utils/`): they are not pip packages."""
    roots = _local_roots(files)
    return {m for m in mods if any((r / f"{m}.py").exists() or (r / m).is_dir() for r in roots)}


SHELL_TOOL_NOTES = [
    (r"\bsoda\s+scan\b", "{soda}"),
    (DBT.DBT_LINE.pattern, "{dbt}"),
]
SODA_SHELL_NOTE = ("runs `soda scan` as a shell command, kept as written: {why}. The command's exit code, `-v` variables, a directory of checks and a configuration path relative to the working directory all behave as before; soda-core and its "
                   "data-source package must be installed in the code location. `--output components` runs a `soda scan -d <source> -c <configuration> [-v NAME=value] <checks>` as the registry `SodaCheckComponent` when the checks files "
                   "(read at conversion time) hold only `checks for <dataset>:` blocks (plain, or filter-scoped; a scoped header with no filter in the file is a soda error that fails the run since 0.10.216), `for each dataset` blocks (a literal list, or a wildcard) of verified check types with `name`, `warn`, `fail` or `attributes` attributes (an `attributes:` block adds `strict_outcomes: true`, 0.10.234).")
SODA_PY_NOTE = ("runs `soda scan` as a shell command, kept as written in this output (the Python route has no place for an asset check). The line is one the registry `SodaCheckComponent` runs (checks files read: {files}): "
                "`--output components` converts it to blocking asset checks, one per SodaCL check, on a gate asset.")
SODA_COMPONENT_NOTE = ("runs `soda scan` through the registry component `soda_check` (SodaCheckComponent, `blocking: true`): one asset check per SodaCL check on the asset key `{key}` (derived from the DAG and task id; the checks files read at conversion: {files}). "
                       "A failed or errored check fails the run and keeps the assets after it from running, as soda's exit code 2 or 3 failed the task. A filter-scoped or wildcard block is reported by one catch-all or aggregate check (`_unenumerated_soda_results`, `soda_check_aggregate`) with the scan's outcome, not one check per SodaCL check.")
DBT_RESOURCE_NOTE = ("runs `dbt {cmd}` through the registry resource `dbt_command_resource` (`DbtCommandResource.run`: command, select, exclude, full_refresh, target, vars, extra_args and the project directory parsed from the command line; "
                     "it raises on a non-zero exit as the shell command did, and the step returns dbt's last stdout line as the BashOperator's XCom). `dbt` must be on PATH in the code location, with its adapter. "
                     "For per-model assets, lineage and tests as asset checks use `DbtProjectComponent` (what the converter writes for Cosmos `DbtDag` / `DbtTaskGroup`)")
DBT_SHELL_NOTE = ("runs a dbt command as a shell command, kept as written: {why}. For one dbt command per step the registry `dbt_command_resource` takes `command`, `select`, `exclude`, `full_refresh`, `target`, `vars`, `extra_args` and a project directory "
                  "(`dbt <run|build|test|seed|snapshot|deps|ls|parse>` or `dbt source freshness`, alone or after `cd <dir> &&`); for per-model assets and checks use `DbtProjectComponent`")


def local_module_paths(mods: set[str], files: Any) -> dict[str, Path]:
    """Where each project-local module (see local_modules) lives: the first `<mod>.py` file or `<mod>/` package found next to a source file or in a folder above it, as Airflow's dags folder is on sys.path."""
    roots = _local_roots(files)
    out: dict[str, Path] = {}
    for m in sorted(mods):
        for r in roots:
            if (r / f"{m}.py").is_file():
                out[m] = r / f"{m}.py"
                break
            if (r / m).is_dir():
                out[m] = r / m
                break
    return out


def vendorable_local_modules(paths: dict[str, Path]) -> dict[str, Path]:
    """The project-local modules that can be copied into the converted project unchanged: plain Python that does not itself import Airflow. Sibling modules they import are included (transitively)."""
    import sys
    out: dict[str, Path] = {}
    pending = list(paths.items())
    while pending:
        m, p = pending.pop()
        if m in out:
            continue
        pyfiles = [p] if p.is_file() else [q for q in p.rglob("*.py") if "__pycache__" not in q.parts]
        texts = []
        for q in pyfiles:
            try:
                texts.append(q.read_text(encoding="utf-8"))
            except OSError:
                return {}
        for i_, (q, t) in enumerate(zip(pyfiles, texts)):           # a file that only imports runtime-provided names from Airflow is copied with those imports rewritten
            if mentions_airflow(t):
                new_ = shim_rewrite(t)
                if new_ is not None:
                    LOCAL_REWRITTEN[str(q)] = new_
                    texts[i_] = new_
        if COPY_LOCAL_PARTIAL[0] and p.is_dir():
            keep = [(q, t) for q, t in zip(pyfiles, texts) if not mentions_airflow(t)]
            LOCAL_EXCLUDED.update(str(q) for q, t in zip(pyfiles, texts) if mentions_airflow(t))
            if not keep:
                continue
            pyfiles, texts = [q for q, _ in keep], [t for _, t in keep]
        elif any(mentions_airflow(t) for t in texts):
            continue
        out[m] = p
        for t in texts:
            try:
                tree = ast.parse(t)
            except SyntaxError:
                continue
            for n in ast.walk(tree):
                names = {a.name.split(".")[0] for a in n.names} if isinstance(n, ast.Import) else ({n.module.split(".")[0]} if isinstance(n, ast.ImportFrom) and n.module and n.level == 0 else set())
                for x in names - set(sys.stdlib_module_names) - set(out):
                    for cand in (p.parent / f"{x}.py", p.parent / x):
                        if cand.exists() and x not in {m}:
                            pending.append((x, cand))
                            break
    return out


def third_party(support: dict[str, int]) -> set[str]:
    """Top-level third-party modules imported by the copied support code (the project must install them)."""
    import sys
    mods: set[str] = set()
    for block in support:
        try:
            tree = ast.parse(block)
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                mods |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
                mods.add(n.module.split(".")[0])
    return {m for m in mods if m not in sys.stdlib_module_names}


def delta_to_cron(seconds: float | None, start_date: str | None) -> tuple[str | None, str]:
    """A fixed interval (`timedelta`) as a cron string, when the interval divides the day and the start date is aligned to it: otherwise (None, why)."""
    if not seconds:
        return None, "interval not found"
    secs = int(seconds)
    t = (start_date or "")[11:19] or "00:00:00"
    hh, mm = int(t[0:2] or 0), int(t[3:5] or 0)
    if secs % 60 == 0 and secs < 3600 and 3600 % secs == 0:
        n = secs // 60
        return (f"*/{n} * * * *" if n > 1 else "* * * * *"), ""
    if secs % 3600 == 0 and secs < 86400 and 86400 % secs == 0:
        h = secs // 3600
        if mm == 0 and hh % h == 0:
            return (f"0 */{h} * * *" if h > 1 else "0 * * * *"), ""
        return None, "an hourly interval whose start date is not aligned to it"
    if secs == 86400:
        return f"{mm} {hh} * * *", ""
    if secs == 7 * 86400 and start_date:
        import datetime as _d
        try:
            dow = (_d.date.fromisoformat(start_date[:10]).isoweekday() % 7)
        except ValueError:
            return None, "start date not readable"
        return f"{mm} {hh} * * {dow}", ""
    return None, "an interval that is not a divisor of a day, a day or a week"


def normalize_cron(tt: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Dagster schedules take 5-field cron strings. Airflow's croniter also accepts a sixth (seconds, last) field: with seconds `0` it is the same
    schedule without it; any other form has no Dagster schedule, so the job converts unscheduled (launch it on demand) with a stated gap."""
    cron = tt["cron"].strip()
    fields = cron.split()
    if len(fields) == 5 or cron.startswith("@"):
        return tt, None
    if len(fields) == 6 and fields[5] == "0":
        return {**tt, "cron": " ".join(fields[:5])}, None
    return {**tt, "kind": "manual", "cron": None}, (f"the schedule {cron!r} has {len(fields)} fields: Dagster cron schedules take 5 (no seconds), so the job converts without a schedule "
                                                    "(launch it on demand, or set the cadence you meant)")


def tz_name(tz: str | None) -> str:
    if not tz or tz in ("None", "UTC", "Timezone('UTC')"):
        return "UTC"
    m = re.search(r"FixedTimezone\((-?\d+)", tz)
    if m:
        secs = int(m.group(1))
        return "UTC" if secs == 0 else f"Etc/GMT{'-' if secs > 0 else '+'}{abs(secs) // 3600}"
    m = re.search(r"Timezone\('([^']+)'\)", tz)
    return m.group(1) if m else tz


def xcom_refs(x: Any) -> set[str]:
    if isinstance(x, dict):
        return ({x["xcom_from"]} if "xcom_from" in x and x["xcom_from"] else set()) | {r for v in x.values() for r in xcom_refs(v)}
    if isinstance(x, list):
        return {r for v in x for r in xcom_refs(v)}
    return set()


GROUP_ITEM: list[str | None] = [None]                    # the variable holding the mapped task group's item while a member task's step is written


GATE_TYPES = P.SENSOR_TYPES | {"FileSensor", "BashSensor"} | DATETIME_SENSORS | SENSOR_CALL      # sensors a trigger sensor can check outside a run (a callable one unless it is isolated)


def trigger_gates(real: list[dict[str, Any]], roots: list[str], tt: dict[str, Any], continuous: bool, pplan: Any, ppart: Any, max_failed: int) -> dict[str, dict[str, Any]]:
    """The sensors that gate a cron-scheduled DAG (every root task is one of them, and something else runs after them): {task_id: sensor settings}, or {} when the DAG keeps
    its schedule and in-run polls. flowx makes the same move for unscheduled DAGs (file_arrival / table_update triggers); here it is the scheduled case, where the run keeps its logical date."""
    if tt.get("kind") not in ("cron_trigger", "cron_data_interval", "manual") or continuous or pplan or ppart or max_failed:
        return {}
    by = {t["task_id"]: t for t in real}
    if not roots or len(roots) == len(real):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for r in roots:
        t = by[r]
        sn = t.get("sensor") or {}
        if t["type"] not in GATE_TYPES or t.get("is_mapped") or t.get("_caveat") or t.get("callbacks") or t.get("callback_fns") or t.get("outlets") \
                or sn.get("exponential_backoff") or sn.get("silent_fail") or sn.get("never_fail") or t.get("isolation") or (t.get("callable") or {}).get("isolation") \
                or (tt.get("kind") == "manual" and t["type"] in DATETIME_SENSORS):          # a date-time wait with no schedule is a one-off, not an arrival
            return {}
        out[r] = sn
    return out


def split_gates(real: list[dict[str, Any]], eff_up: Any, tt: dict[str, Any], continuous: bool, pplan: Any, ppart: Any, max_failed: int) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    """--sensor-triggers split: sensors after other tasks. ({sensor: settings}, tasks before, tasks after) when the DAG splits cleanly at its first sensors: every task is an
    ancestor of one of them or comes after one, every trigger rule is all_success, no XCom crosses the cut, no setup/teardown. Else ({}, [], [])."""
    none: tuple[dict[str, dict[str, Any]], list[str], list[str]] = ({}, [], [])
    if tt.get("kind") not in ("cron_trigger", "cron_data_interval", "manual") or continuous or pplan or ppart or max_failed:
        return none
    by = {t["task_id"]: t for t in real}

    def anc(tid: str) -> set[str]:
        out: set[str] = set()
        for u in eff_up(tid):
            if u in by:
                out |= {u, *anc(u)}
        return out
    cand = [t["task_id"] for t in real if t["type"] in GATE_TYPES and eff_up(t["task_id"])]
    first = [c for c in cand if not any(o in anc(c) for o in cand if o != c)]       # the first layer: a later sensor polls in its run as before
    if not first:
        return none
    for c in first:
        t, sn = by[c], by[c].get("sensor") or {}
        if t.get("is_mapped") or t.get("_caveat") or t.get("callbacks") or t.get("callback_fns") or t.get("outlets") or sn.get("exponential_backoff") or sn.get("silent_fail") \
                or sn.get("never_fail") or t.get("isolation") or (t.get("callable") or {}).get("isolation") or (tt.get("kind") == "manual" and t["type"] in DATETIME_SENSORS):
            return none
    before = set().union(*(anc(c) for c in first))
    after = {t["task_id"] for t in real} - before
    if set(first) & before or any(not (set(first) & ({tid} | anc(tid))) for tid in after):
        return none                                    # a sensor before another, or a task that runs alongside the sensors (neither before nor after them)
    if any(t["trigger_rule"] != "all_success" or t.get("is_setup") or t.get("is_teardown") for t in real):
        return none
    if any(x in before for tid in after for x in xcom_refs(by[tid].get("op_args")) | xcom_refs(by[tid].get("op_kwargs")) | xcom_refs(by[tid]["template_fields"])):
        return none
    order = [t["task_id"] for t in real]
    return {c: by[c].get("sensor") or {} for c in first}, [x for x in order if x in before], [x for x in order if x in after]


def registry_only(t: dict[str, Any]) -> bool:
    """An operator with a registry resource plan and no plain-Python shim (registry_map.PLAN_ONLY_TYPES), converted in generated Python with `--service-calls registry`."""
    return SERVICE_CALLS == "registry" and (t.get("orig_type") or t["type"]) in RM.PLAN_ONLY_TYPES and not t.get("is_mapped")


def expr(v: Any, params: dict[str, str], ctx: str | None = None) -> str:
    if isinstance(v, dict):
        if "group_arg" in v:                                   # an argument of the mapped task group the task sits in: the group's current item
            if GROUP_ITEM[0] is None or v["group_arg"] is None:
                raise Defer("a mapped task group argument outside its group")
            return f"{GROUP_ITEM[0]}[{v['group_arg']!r}]"
        if "xcom_from" in v:
            if v["xcom_from"] not in params:
                raise Defer(f"XCom reference to {v['xcom_from']!r}, which is not an upstream task the converter can wire")
            if v.get("key") not in (None, "return_value"):         # a key of a task that returns a dict with multiple_outputs
                return f"af_xcom_key({params[v['xcom_from']]}, {v['key']!r})"
            return params[v["xcom_from"]]
        if "object_storage_path" in v:                          # an ObjectStoragePath argument: rebuilt at run time by the runtime's pathlib/UPath shim
            return f"ObjectStoragePath({v['object_storage_path']!r})"
        if "asset_obj" in v:                                    # an airflow Dataset / Asset handed to a callable: the runtime's plain class (uri, name, extra)
            a_ = v["asset_obj"]
            if a_["cls"] == "Dataset":
                return f"Dataset({a_['uri']!r}, {expr(a_.get('extra'), params, ctx)})"
            return f"Asset(name={a_.get('name')!r}, uri={a_.get('uri')!r}, extra={expr(a_.get('extra'), params, ctx)})"
        if "repr" in v:
            hint = " (an IR extracted before pass 5 holds Dataset / Asset / ObjectStoragePath arguments as reprs: re-extract it with the current extractor)" if re.match(r"(Dataset|Asset|ObjectStoragePath)\(|<.*ObjectStoragePath", v["repr"]) else ""
            raise Defer(f"argument {v['repr'][:60]!r} cannot be serialised{hint}")
        if "seconds" in v:
            return repr(v["seconds"])
        return "{" + ", ".join(f"{k!r}: {expr(x, params, ctx)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(expr(x, params, ctx) for x in v) + "]"
    if isinstance(v, str) and ctx and (m_ := re.fullmatch(r"\{#dag_param#\}\{\{ params\.(\w+) \}\}", v)):
        return f"{ctx}['params'][{m_.group(1)!r}]"            # a DagParam (a `@dag` function's argument, `dag.param(...)`): Airflow resolves it to the value itself, not to its string form
    if isinstance(v, str) and ctx and ("{{" in v or "{%" in v):
        return f"render({ctx}, {v!r})"            # only literal templates are rendered, never values passed in from upstream tasks
    return repr(v)


def strings_of(x: Any):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from strings_of(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings_of(v)


def jinja_vars(x: Any) -> tuple[set[str], str | None]:
    """(variables the templates in x use, a problem or None). Parsed with real Jinja, with the Airflow filters registered."""
    import jinja2
    from jinja2 import meta
    env = jinja2.Environment(extensions=["jinja2.ext.do"])
    env.filters.update({k: (lambda v: v) for k in ("ds", "ds_nodash", "ts", "ts_nodash")})
    names: set[str] = set()
    for text in strings_of(x):
        if "{{" not in text and "{%" not in text:
            continue
        try:
            tree = env.parse(text)
            assigned = {t_.name for t_ in tree.find_all(jinja2.nodes.Name) if t_.ctx == "store"}
            names |= meta.find_undeclared_variables(tree) - assigned        # `{% set x %}` inside an `{% if %}` is visible after it at run time, which the undeclared-variable analysis does not see
            used = {n.attr for n in tree.find_all(jinja2.nodes.Getattr) if isinstance(n.node, jinja2.nodes.Name) and n.node.name == "macros"}
            if used - SUPPORTED_MACROS:
                return names, f"template uses macros {sorted(used - SUPPORTED_MACROS)}, which the runtime does not provide"
        except jinja2.TemplateSyntaxError as e:
            return names, f"template does not parse ({e.message})"
        except jinja2.TemplateAssertionError as e:
            return names, f"template uses an unsupported filter or test ({e.message})"
    bad = names - JINJA_VARS - USER_MACROS - set(env.globals)
    return names, (f"template uses {sorted(bad)}, which the runtime does not provide" if bad else None)


def has_jinja(x: Any) -> bool:
    if isinstance(x, str):
        return "{{" in x or "{%" in x
    if isinstance(x, dict):
        return any(has_jinja(v) for v in x.values())
    if isinstance(x, list):
        return any(has_jinja(v) for v in x)
    return False


S3_FIELDS = {
    "S3ListOperator": ("bucket", "prefix", "delimiter", "aws_conn_id", "apply_wildcard"),
    "S3ListPrefixesOperator": ("bucket", "prefix", "delimiter", "aws_conn_id"),
    "S3CreateBucketOperator": ("bucket_name", "region_name", "aws_conn_id"),
    "S3DeleteBucketOperator": ("bucket_name", "force_delete", "aws_conn_id"),
    "S3CopyObjectOperator": ("source_bucket_key", "dest_bucket_key", "source_bucket_name", "dest_bucket_name", "source_version_id",
                             "acl_policy", "meta_data_directive", "kms_key_id", "kms_encryption_type", "aws_conn_id"),
    "S3DeleteObjectsOperator": ("bucket", "keys", "prefix", "from_datetime", "to_datetime", "aws_conn_id"),
    "LocalFilesystemToS3Operator": ("filename", "dest_key", "dest_bucket", "replace", "encrypt", "gzip", "acl_policy", "aws_conn_id"),
    "S3CreateObjectOperator": ("s3_bucket", "s3_key", "data", "replace", "encrypt", "acl_policy", "compression", "encoding", "aws_conn_id"),
}


def snowflake_call(t: dict[str, Any], ctx: str | None = None) -> tuple[str, str]:
    """(statement, snowflake connection id) for a supported Snowflake operator."""
    ty, tid = t["type"], t["task_id"]
    a = {**t["template_fields"], **(t.get("args") or {})}
    conn = a.get("snowflake_conn_id") or a.get("conn_id") or "snowflake_default"
    ov = {k: a.get(k) for k in ("warehouse", "database", "role", "schema") if a.get(k)}
    if ty == "CopyFromExternalStageToSnowflakeOperator":
        if any(a.get(k) for k in ("columns_array", "storage_integration", "authenticator", "session_parameters")):
            raise Defer(f"{tid}: COPY operator option not mapped")
        kw = {k: a.get(k) for k in ("table", "stage", "file_format", "schema", "prefix", "files", "pattern", "copy_options", "validation_mode")}
        return f"snowflake_run(context, {conn!r}, {ov!r}, [copy_into_sql(**{expr(kw, {}, ctx)})])", conn
    if ty == "SQLExecuteQueryOperator" and "snowflake" not in conn.lower():
        raise Defer(f"{tid}: SQLExecuteQueryOperator on connection {conn!r} (only Snowflake connections are mapped)")
    sql = (t.get("template_files") or {}).get("sql") or a.get("sql")
    if not isinstance(sql, (str, list)):
        raise Defer(f"{tid}: SQL is not a string or a list of strings")
    if a.get("parameters"):
        raise Defer(f"{tid}: SQL parameters")
    return f"snowflake_run(context, {conn!r}, {ov!r}, {expr([sql] if isinstance(sql, str) else sql, {}, ctx)}, split=True)", conn


def task_templates(t: dict[str, Any]) -> Any:
    """The fields of a task that Airflow renders as templates (the ones this converter maps)."""
    ty, tf = t["type"], t["template_fields"]
    if ty in TRIGGER:
        return [tf.get("conf"), tf.get("trigger_dag_id")]
    h = P.handler_for(t)
    if h:
        return h.fields(t)
    if (t.get("orig_type") or ty) in RM.RESOURCE_PLANS:      # an operator converted only through a registry resource plan: its recorded template fields are rendered as Airflow renders them
        return list(tf.values())
    if t.get("operator_class"):
        return [t.get("args")]
    if ty == "BashSensor":
        return [tf.get("bash_command"), tf.get("env")]
    if ty == "FileSensor":
        return [tf.get("filepath")]
    if ty in DATETIME_SENSORS:
        return [tf.get("target_time")]
    if ty in PY_TASKS | BASH_DEC | BRANCH | SHORT | SENSOR_CALL:
        return [t.get("op_args"), t.get("op_kwargs"), tf.get("env") if ty in BASH_DEC else None, tf.get("templates_dict")]
    if ty in BASH:
        return [(t.get("template_files") or {}).get("bash_command") or tf.get("bash_command"), tf.get("env"), tf.get("cwd")]
    if ty in SNOWFLAKE_OPS:
        a = {**tf, **(t.get("args") or {})}
        return [(t.get("template_files") or {}).get("sql") or a.get("sql"), {k: a.get(k) for k in ("table", "stage", "prefix", "files", "pattern", "copy_options")}]
    if ty in S3_FIELDS:
        return {k: tf.get(k) for k in S3_FIELDS[ty]}
    return None


def and_condition(keys: list[list[str]]) -> str:
    """Fires only once EVERY upstream asset has updated since this asset was last handled (Airflow's schedule=[a, b])."""
    terms = [f"dg.AutomationCondition.asset_matches(dg.AssetKey({k!r}), dg.AutomationCondition.newly_updated()).since_last_handled()" for k in keys]
    return ("(" + " & ".join(terms) + " & ~dg.AutomationCondition.any_deps_missing() & ~dg.AutomationCondition.any_deps_in_progress() "
            "& ~dg.AutomationCondition.in_progress())")


def mapped_base(t: dict[str, Any]) -> dict[str, Any]:
    """The arguments of a mapped operator that are not expanded (Airflow's partial_kwargs), as plain values."""
    pk = (t.get("args") or {}).get("partial_kwargs") or {}
    skip = {"task_id", "owner", "retries", "retry_delay", "queue", "pool", "pool_slots", "trigger_rule", "depends_on_past", "email", "email_on_failure",
            "email_on_retry", "start_date", "end_date", "do_xcom_push", "executor_config", "weight_rule", "priority_weight", "allow_nested_operators",
            "wait_for_downstream", "retry_exponential_backoff", "max_retry_delay", "resources", "on_failure_callback", "on_success_callback", "on_retry_callback"}
    return {k: v for k, v in pk.items() if k not in skip and isinstance(v, (str, int, float, bool, list, dict, type(None)))}


def tree_condition(tree: Any) -> str:
    """An Airflow asset condition with nested AND/OR as a Dagster automation condition over the same assets."""
    def term(n: Any) -> str:
        if isinstance(n, str):
            return f"dg.AutomationCondition.asset_matches(dg.AssetKey({key_from_asset(n)!r}), dg.AutomationCondition.newly_updated()).since_last_handled()"
        return "(" + (" & " if n["op"] == "and" else " | ").join(term(x) for x in n["items"]) + ")"
    return f"({term(tree)} & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress())"


def s3_call(t: dict[str, Any], params: dict[str, str], ctx: str | None = None) -> tuple[str, str]:
    """(statement, aws connection id) for a supported S3 operator."""
    ty, f = t["type"], t["template_fields"]
    conn = f.get("aws_conn_id") or "aws_default"
    g = lambda k: expr(f.get(k), params, ctx)
    if ty == "S3ListOperator":
        if f.get("apply_wildcard"):
            raise Defer(f"{t['task_id']}: S3ListOperator apply_wildcard")
        return f"return s3_list_keys(client, {g('bucket')}, {g('prefix')}, {g('delimiter')})", conn
    if ty == "S3CreateBucketOperator":
        return f"s3_create_bucket(client, {g('bucket_name')}, {g('region_name')})", conn
    if ty == "S3DeleteBucketOperator":
        return f"s3_delete_bucket(client, {g('bucket_name')}, {bool(f.get('force_delete'))!r})", conn
    if ty == "S3ListPrefixesOperator":
        return f"return s3_list_prefixes(client, {g('bucket')}, {g('prefix')}, {g('delimiter')})", conn
    if ty == "S3CopyObjectOperator":
        for k in ("acl_policy", "meta_data_directive", "kms_key_id", "kms_encryption_type", "source_version_id"):
            if f.get(k):
                raise Defer(f"{t['task_id']}: S3CopyObjectOperator {k}")
        return (f"s3_copy_object(client, {g('source_bucket_key')}, {g('dest_bucket_key')}, {g('source_bucket_name')}, "
                f"{g('dest_bucket_name')})"), conn
    if ty == "S3DeleteObjectsOperator":
        if f.get("prefix") or f.get("from_datetime") or f.get("to_datetime") or f.get("keys") is None:
            raise Defer(f"{t['task_id']}: S3DeleteObjectsOperator by prefix or date range")
        return f"s3_delete_keys(client, {g('bucket')}, {g('keys')})", conn
    if ty == "S3CreateObjectOperator":
        if f.get("compression") or f.get("encrypt") or f.get("acl_policy"):
            raise Defer(f"{t['task_id']}: S3CreateObjectOperator compression/encrypt/acl")
        return f"s3_create_object(client, {g('s3_bucket')}, {g('s3_key')}, {g('data')}, {bool(f.get('replace'))!r}, {g('encoding')})", conn
    if f.get("gzip") or f.get("encrypt") or f.get("acl_policy"):
        raise Defer(f"{t['task_id']}: LocalFilesystemToS3Operator gzip/encrypt/acl")
    return f"s3_upload_file(client, {g('filename')}, {g('dest_bucket')}, {g('dest_key')}, {bool(f.get('replace'))!r})", conn


# --------------------------------------------------------------------------------------------------------------------
# Where an existing integration or community component fits (ids verified against the registry with `dagster-component search`)
# --------------------------------------------------------------------------------------------------------------------
HINTS: dict[str, dict[str, Any]] = {
    "BashOperator": {"registry": ["shell_command_asset"], "gap": "no retries, pool, multi-part asset key, automation condition or metadata attributes"},
    "_BashDecoratedOperator": {"registry": ["shell_command_asset"], "gap": "same as BashOperator; the command comes from a function"},
    "S3ListOperator": {"official": "dagster-aws S3Resource", "registry": ["file_lister"], "gap": "file_lister lists a prefix of any store into a DataFrame (`path: s3://bucket`, `prefix`; `include_folders` is delimiter \"/\"); the converter does not route to it yet and lists through the S3 client itself"},
    "S3CopyObjectOperator": {"official": "dagster-aws S3Resource", "registry": ["object_store_copy_asset"], "gap": "object_store_copy_asset copies one URL to another (`source_url`, `dest_url`, `dest_write_options` for acl and KMS); it has no field for source_version_id; the converter does not route to it yet"},
    "S3DeleteObjectsOperator": {"official": "dagster-aws S3Resource", "registry": ["fsspec_delete_asset", "s3_cleanup_job"], "gap": "fsspec_delete_asset deletes keys (`paths`) or a selection (`wildcard`, `recursive`, `modified_after`, `modified_before`); the converter does not route to it yet"},
    "LocalFilesystemToS3Operator": {"official": "dagster-aws S3Resource", "registry": ["object_store_copy_asset"], "gap": "object_store_copy_asset uploads a local `source_url` (`overwrite`, `compression: gzip`, `dest_write_options` for encryption and acl); the converter does not route to it yet"},
    "CopyFromExternalStageToSnowflakeOperator": {"official": "dagster-snowflake SnowflakeResource", "registry": ["snowflake_copy_into_asset", "snowflake_resource"], "gap": "snowflake_copy_into_asset mirrors the operator (table, stage, files, pattern, file_format, copy_options, validation_mode); the converter does not route to it yet"},
    "SnowflakeOperator": {"official": "dagster-snowflake SnowflakeResource", "registry": ["sql_asset", "snowflake_resource", "snowflake_stored_procedure_call_asset"], "gap": "sql_asset with a snowflake_resource runs the statements (sql, parameters; warehouse, database, schema and role as `USE` statements in `pre_sql`); the converter does not route Snowflake connections to it yet"},
    "SQLExecuteQueryOperator": {"official": "dagster-snowflake SnowflakeResource (Snowflake connections)", "registry": ["sql_asset", "snowflake_resource"], "gap": "sql_asset with a snowflake_resource runs the statements as an asset; the converter does not route Snowflake connections to it yet"},
    "KubernetesPodOperator": {"official": "dagster-k8s execute_k8s_job (PipesK8sClient needs a container that speaks the Pipes protocol)", "registry": ["k8s_job_asset"],
                              "gap": "k8s_job_asset (checked on 0.10.217) has args, labels, node selector, tolerations, affinity, kubeconfig and use_pipes fields, but the converter does not route to it yet: it calls execute_k8s_job itself"},
    "SimpleHttpOperator": {"registry": ["http_external_asset", "http_webhook_job", "http_resource"], "gap": "no component returns the response body as the asset value; the converter calls requests itself"},
    "HttpOperator": {"registry": ["http_external_asset", "http_webhook_job", "http_resource"], "gap": "no component returns the response body as the asset value; the converter calls requests itself"},
    "HttpSensor": {"registry": ["wait_until_asset", "http_poll_sensor"], "gap": "wait_until_asset (condition http: http_url, method, headers, auth, success status codes) holds a step open until the endpoint answers; the converter polls with requests inside the step and does not route to it yet. http_poll_sensor starts a run when a response changes, which is a different thing"},
    "EmailOperator": {"registry": ["email_send_asset", "smtp_resource"], "gap": "email_send_asset sends one message (to, cc, bcc, subject, body or html_body, attachment_paths) through smtp_resource; the converter sends through the resource inside the step and does not route to it yet. smtp_send_asset is the per-row DataFrame sender, not this"},
    "SlackWebhookOperator": {"registry": ["slack_notification_job", "slack_message_send"], "gap": "slack_notification_job is a job, not a step in a DAG; slack_message_send needs an upstream DataFrame"},
    "DbtCloudRunJobOperator": {"official": "dagster-dbt DbtCloudClientResource", "registry": ["dbt_cloud_trigger_job"], "gap": "dbt_cloud_trigger_job has an asset form (asset_name, deps, pool, retry policy, dry_run, wait_for_completion), so it can be a step; the converter does not route to it yet"},
    "AirbyteTriggerSyncOperator": {"official": "dagster-airbyte AirbyteResource", "registry": ["airbyte_sync_trigger_job"], "gap": "airbyte_sync_trigger_job is a job, not a step in a DAG"},
    "FivetranOperator": {"official": "dagster-fivetran FivetranResource", "registry": ["fivetran_sync_trigger_job"], "gap": "fivetran_sync_trigger_job is a job, not a step in a DAG, and does not wait"},
    "DatabricksRunNowOperator": {"official": "dagster-databricks DatabricksClientResource", "registry": ["databricks_resource"], "gap": "databricks_resource is run_now plus wait for an existing job (a resource, the call stays plain Python in the step); the converter uses it"},
    "DatabricksSubmitRunOperator": {"official": "dagster-databricks DatabricksClientResource", "registry": ["databricks_resource"], "gap": "databricks_resource has submit_run_and_wait (a one-off run from a JSON body; a resource, the call stays plain Python in the step); the converter uses it"},
    "SqlQuery": {"registry": ["sql_asset", "sql_url_resource"],
                 "gap": "the converter runs the statements through sql_url_resource (`<CONN>_URL`) inside the step. sql_asset (0.10.216: `resource_key` or `connection_string_env_var` (renamed from `connection_env_var`, which still works, as does `connection_env`), `sql` / `sql_statements` / `sql_file`, `parameters`, `pre_sql`, "
                        "`commit_per_statement`, retry, pool, `owners`, `asset_tags`) runs them as an asset and can return the last statement's rows (`fetch_last_statement_rows`, `expose_rows_as_output`, capped at 1000 rows); "
                        "it is not routed to yet, and it has no Airflow `handler` / `output_processor` equivalent"},
    "TriggerDagRunOperator": {"registry": ["asset_to_job_trigger_sensor"], "gap": "usually an asset dependency or automation condition instead"},
    "ExternalTaskSensor": {"registry": [], "gap": "usually an asset dependency; no sensor component for a task state in another job"},
    "TimeSensor": {"registry": ["wait_until_asset"], "gap": "wait_until_asset (condition time_of_day, timezone) is what the converter writes for --output components; the Python output waits in the step"},
    "PythonVirtualenvOperator": {"official": "no equivalent: Dagster has no per-step virtualenv built at run time (code locations, Dagster Pipes on a pre-built interpreter, or a container per step isolate dependencies)", "registry": [],
                                 "gap": "converted in-process in the project's environment with its requirements added to converted_requirements.txt (isolation_ops.py)"},
    "ExternalPythonOperator": {"official": "Dagster Pipes (PipesSubprocessClient)", "registry": [], "gap": "no run-a-callable-on-a-given-interpreter component; converted through PipesSubprocessClient with a generated script (isolation_ops.py)"},
}


def operator_hint(ty: str, tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """The registry / integration hint of an operator type in the report. A SQL operator is converted by what its CONNECTION is (`normalise_provider_tasks`): on Snowflake it stays the Snowflake route
    (`HINTS[ty]`), on any other database it becomes `SqlQuery`, so its hint is `HINTS["SqlQuery"]`; a type used on both gets both (`SQLExecuteQueryOperator`, which used to be reported as Snowflake-only)."""
    if ty in P.SQL_OPS:
        snow = [t for t in tasks if "snowflake" in P.sql_conn(t).lower()]
        other = len(tasks) - len(snow)
        if other and not snow:
            return dict(HINTS["SqlQuery"])
        if other and snow:
            sn = HINTS.get(ty) or HINTS["SnowflakeOperator"]
            sq = HINTS["SqlQuery"]
            return {"official": sn.get("official"), "registry": sorted({*(sn.get("registry") or []), *sq["registry"]}),
                    "gap": f"{len(snow)} task(s) on a Snowflake connection: {sn.get('gap')}; {other} on another database: {sq['gap']}"}
    return dict(HINTS.get(ty) or ({"registry": [OPERATOR_COMPONENTS[ty]]} if ty in OPERATOR_COMPONENTS else {}))


# Operators the converter does not translate, and the registry components that cover the same work: named in the caveat so the stub can be replaced by hand.
OPERATOR_COMPONENTS: dict[str, str] = {
    "HITLOperator": "no equivalent: Dagster cannot pause a run for a person's choice",
    "HITLEntryOperator": "no equivalent: Dagster cannot pause a run for a person's choice",
    "HITLBranchOperator": "no equivalent: Dagster cannot pause a run for a person's choice",
    "ApprovalOperator": "no equivalent: Dagster cannot pause a run for a person's choice",
    "SageMakerTransformOperator": "aws_sagemaker",
    "SageMakerTrainingOperator": "aws_sagemaker",
    "SageMakerProcessingOperator": "aws_sagemaker",
    "S3ToRedshiftOperator": "aws_redshift",
    "RedshiftSQLOperator": "aws_redshift",
    "GlueJobOperator": "aws_glue",
    "BigQueryInsertJobOperator": "google_bigquery",
    "DataflowTemplatedJobStartOperator": "google_dataflow",
    "AzureDataFactoryRunPipelineOperator": "azure_data_factory",
    "SQLColumnCheckOperator": "enhanced_data_quality_checks (null_check, uniqueness_check, range_check as asset checks)",
    "SlackAPIPostOperator": "slack_notification_job",
    "S3CreateObjectOperator": "s3_create_object_asset",
    "LoopGateOperator": "python_asset (Airflow 3.4 task-group loops: callable_path, loop_until_callable_path, loop_max_iterations)",
    "S3ListPrefixesOperator": "file_lister (include_folders: subfolders are rows with is_folder true)",
}


# --------------------------------------------------------------------------------------------------------------------
# Per-DAG conversion
# --------------------------------------------------------------------------------------------------------------------
def cron_grain(expr: str) -> dict[str, Any] | None:
    """The partition grain of a cron string (hourly, daily, weekly, monthly), or None when the cadence is not one of those."""
    f = (expr or "").split()
    if len(f) != 5 or f[3] != "*":
        return None
    minute, hour, dom, _, dow = f
    isint = lambda x: x.isdigit()
    if isint(minute) and hour == "*" and dom == "*" and dow == "*":
        return {"grain": "hourly"}
    if isint(minute) and isint(hour) and dom == "*" and dow == "*":
        return {"grain": "daily"}
    if isint(minute) and isint(hour) and dom == "*" and isint(dow):
        return {"grain": "weekly", "offset": int(dow) % 7}
    if isint(minute) and isint(hour) and isint(dom) and dow == "*":
        return {"grain": "monthly", "offset": int(dom)}
    return None


GRAIN_ORDER = {"hourly": 0, "daily": 1, "weekly": 2, "monthly": 3}


def partitions_code(info: dict[str, Any]) -> str:
    """Dagster's own time partitions for a grain. `end_offset=1` includes the window that is running now: Airflow's run at a tick works on that tick's partition."""
    if info.get("dynamic"):
        return f"dg.DynamicPartitionsDefinition(name={info['dynamic']!r})"
    if info.get("static"):
        return f"dg.StaticPartitionsDefinition({list(info['static'])!r})"
    tz, start, g = info["tz"], info["start"], info["grain"]
    if g == "cron":                                      # any other cron (every 2 hours, every 6 hours, ...): a window per cron interval
        return f"dg.TimeWindowPartitionsDefinition(cron_schedule={info['cron']!r}, start={start!r}, timezone={tz!r}, fmt='%Y-%m-%d-%H:%M', end_offset={info.get('end_offset', 1)})"
    if g == "hourly" and len(start) == 10:
        start += "-00:00"                                # Dagster's hourly partitions take a start in the hourly key format
    cls = {"hourly": "HourlyPartitionsDefinition", "daily": "DailyPartitionsDefinition", "weekly": "WeeklyPartitionsDefinition", "monthly": "MonthlyPartitionsDefinition"}[g]
    extra = f", day_offset={info['offset']}" if g in ("weekly", "monthly") else ""
    if info.get("minute_offset"):
        extra += f", minute_offset={info['minute_offset']}"
    if info.get("hour_offset") and g != "hourly":
        extra += f", hour_offset={info['hour_offset']}"
    return f"dg.{cls}(start_date={start!r}, timezone={tz!r}{extra}, end_offset={info.get('end_offset', 1)})"


def mapper_kind(m: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    """(class name, arguments) of a serialized Airflow partition mapper."""
    if not m:
        return "IdentityMapper", {}
    return str(m.get("__type", "")).rsplit(".", 1)[-1], m.get("__var") or {}


def same_partitions(info: dict[str, Any]) -> dict[str, Any]:
    """The partitioning without the firing cron: producers that fire at :00, :15 and :30 of every hour have the same hourly partitions."""
    return {k: v for k, v in info.items() if k not in ("cron", "via")}


def mapped_partitions(up: dict[str, Any] | None, mapper: dict[str, Any] | None) -> tuple[dict[str, Any] | None, str | None]:
    """The partitions of a downstream asset for one upstream asset and mapper: (info, None) or (None, why it is not converted)."""
    kind, args = mapper_kind(mapper)
    if up is None:
        return None, "an upstream asset that is not a time-partitioned asset converted in this run"
    up = same_partitions(up)
    if kind == "IdentityMapper":
        return up, None
    if kind in ("RollupMapper", "FanOutMapper"):
        return rollup_or_fan_out(kind, args, up)
    coarser = {"StartOfHourMapper": "hourly", "StartOfDayMapper": "daily", "StartOfWeekMapper": "weekly", "StartOfMonthMapper": "monthly"}
    if kind in coarser:
        g = coarser[kind]
        if GRAIN_ORDER[g] < GRAIN_ORDER[up["grain"]]:
            return None, f"{kind} over {up['grain']} partitions (a finer grain than the upstream has)"
        return ({**up, "grain": g, "offset": 1 if g in ("weekly", "monthly") else 0} if g != up["grain"] else up), None
    return None, f"partition mapper {kind} (not converted yet)"


KEY_FORMATS = {"hourly": "%Y-%m-%d-%H:%M", "daily": "%Y-%m-%d", "weekly": "%Y-%m-%d", "monthly": "%Y-%m-%d"}


def rollup_or_fan_out(kind: str, args: dict[str, Any], up: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """RollupMapper (many upstream partitions -> one run) and FanOutMapper (one upstream partition -> many runs): the downstream partitions and the
    settings of the registry's partition_window_sensor, which does the waiting. Only time windows are converted here."""
    wk, wa = mapper_kind(args.get("window"))
    wt = {"DayWindow": "day", "WeekWindow": "week", "MonthWindow": "month"}.get(wk)
    if wt is None:
        return None, f"{kind} with {wk} (only day, week and month windows are converted)"
    rollup = kind == "RollupMapper"
    if rollup:
        need, down = {"day": ("hourly", "daily"), "week": ("daily", "weekly"), "month": ("daily", "monthly")}[wt]
    else:
        if wt == "month":
            return None, "FanOutMapper over a month window (the number of days varies)"
        need, down = {"day": ("daily", "hourly"), "week": ("weekly", "daily")}[wt]
    if up["grain"] != need:
        return None, f"{kind} over a {wt} window needs {need} upstream partitions, not {up['grain']}"
    via: dict[str, Any] = {"mode": "rollup" if rollup else "fan_out", "window_type": wt, "upstream_key_format": KEY_FORMATS[up["grain"]],
                           "downstream_key_format": KEY_FORMATS[down]}
    if rollup:
        pk, pa = mapper_kind(args.get("wait_policy"))
        if pk == "MinimumCount":
            via.update(wait_policy="minimum_count", minimum_count=int(pa.get("n")))
        elif pk in ("WaitForAll", "IdentityMapper"):
            via.update(wait_policy="all")
        else:
            return None, f"RollupMapper with the wait policy {pk}"
    else:
        via["max_downstream_keys"] = args.get("max_downstream_keys") or {"day": 24, "week": 7}[wt]
        via["direction"] = wa.get("direction") or "forward"
    info = {"grain": down, "tz": up["tz"], "start": up["start"], **({"offset": 1} if down in ("weekly", "monthly") else {}), "via": via}
    return info, None


def keymap_plan(dag_id: str, tt: dict[str, Any], leaves: list[str], logic: str | None) -> tuple[bool, dict[str, Any] | None, str | None]:
    """(applies, plan, why not): a partition-triggered DAG whose mapper is not the time-to-time mapping handled elsewhere: a producer-chosen (dynamic) upstream with a non-identity
    mapper, or a mapper per upstream asset. The plan carries one mapper spec per upstream asset, how its keys are read, the downstream partition set and the sensor's mode."""
    ser = (tt.get("partition") or {}).get("__var") or {}
    default = ser.get("default_partition_mapper")
    config = ser.get("partition_mapper_config") or []
    keys = ["/".join(key_from_asset(a)) for a in leaves]
    dyn = [RUNTIME_PARTS.get(k) for k in keys]
    if not config and not (any(dyn) and mapper_kind(default)[0] != "IdentityMapper"):
        return False, None, None
    by_key: dict[str, Any] = {}
    for pair in config:
        a, m = pair[0], pair[1]
        ref = a.get("uri") if a.get("__type") == "asset" else a.get("name")
        by_key["/".join(key_from_asset(ref))] = m
    ups, why = [], None
    for a, k, dn in zip(leaves, keys, dyn):
        spec, why = PK.spec_from_mapper(by_key.get(k, default))
        if spec is None:
            return True, None, why
        if not dn and PARTITIONS.get(k) is None:
            return True, None, f"the upstream asset {k} is neither a time-partitioned asset converted in this run nor a producer-chosen (dynamic) partition set"
        ups.append({"key": key_from_asset(a), "spec": spec, "time": None if dn else PARTITIONS[k]["grain"], "dynamic": dn})
    if len(ups) > 1 and logic not in ("all", "any"):
        return True, None, "a nested AND/OR schedule over assets with partition mappers"
    rollup = [PK.is_rollup(u["spec"]) for u in ups]
    if any(rollup) and len(ups) > 1:
        return True, None, "a rollup over several upstream assets (the sensor watches one)"
    mode = "rollup" if any(rollup) else ("align" if len(ups) > 1 and logic == "all" else "each")
    statics = [PK.static_down_keys(u["spec"]) for u in ups]
    static = statics[0] if mode != "align" and len(ups) == 1 or (mode != "align" and all(x == statics[0] for x in statics)) else None
    if mode == "align" and statics[0] is not None and all(x == statics[0] for x in statics):
        static = statics[0]
    down_dynamic = None if static else safe(dag_id) + "_keys"
    return True, {"ups": ups, "mode": mode, "down_static": static, "down_dynamic": down_dynamic}, None


def build_task_catalog(ir: dict[str, Any]) -> None:
    """The asset key every task will have, so that one DAG can depend on a task of another."""
    TASK_KEYS.clear()
    DAG_LEAVES.clear()
    for d in ir["dags"]:
        ups = {u for t in d["tasks"] for u in t["upstream"]}
        leaves = []
        for t in d["tasks"]:
            key = key_from_asset(t["outlets"][0]) if t.get("outlets") else [safe(d["dag_id"])] + [safe(x) for x in t["task_id"].split(".")]
            TASK_KEYS[(d["dag_id"], t["task_id"])] = key
            if t["task_id"] not in ups and t["type"] not in ELIDED:
                leaves.append(key)
        DAG_LEAVES[d["dag_id"]] = leaves


def xdag_pulls(t: dict[str, Any], own_dag: str) -> list[tuple[str, str]]:
    """(dag id, task id) pairs a callable pulls the RETURN VALUE of from another DAG: `xcom_pull(dag_id="a", task_ids="b" | ["b", ...])` with literal ids (the key is "return_value" or absent)."""
    src = (t.get("callable") or {}).get("source")
    if not src:
        return []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out: list[tuple[str, str]] = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "xcom_pull"):
            continue
        kw = {k.arg: k.value for k in n.keywords if k.arg}
        d, ids, key = kw.get("dag_id"), kw.get("task_ids"), kw.get("key")
        if not (isinstance(d, ast.Constant) and isinstance(d.value, str) and d.value != own_dag):
            continue
        if key is not None and not (isinstance(key, ast.Constant) and key.value == "return_value"):
            continue
        if isinstance(ids, ast.Constant) and isinstance(ids.value, str):
            out.append((d.value, ids.value))
        elif isinstance(ids, (ast.List, ast.Tuple)) and ids.elts and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in ids.elts):
            out += [(d.value, e.value) for e in ids.elts]
    return list(dict.fromkeys(out))


def build_xdag_targets(ir: dict[str, Any]) -> None:
    XDAG_TARGETS.clear()
    for d in ir["dags"]:
        for t in d["tasks"]:
            XDAG_TARGETS.update(x for x in xdag_pulls(t, d["dag_id"]) if x in TASK_KEYS)


def external_sensor_targets(t: dict[str, Any], dag_ids: set[str], types: dict[tuple[str, str], str]) -> tuple[list[str], list[str]]:
    """(references to the assets an ExternalTaskSensor waits for, reasons it cannot be converted)."""
    a, tf = t.get("args") or {}, t.get("template_fields") or {}
    why: list[str] = []
    if t["upstream"]:
        why.append(f"{t['task_id']}: an ExternalTaskSensor that is not the first step of its DAG")
    if a.get("execution_delta") or a.get("execution_date_fn"):
        why.append(f"{t['task_id']}: an ExternalTaskSensor with an execution delta or date function (it waits for a run at another logical date)")
    if (a.get("allowed_states") or ["success"]) != ["success"] or a.get("failed_states") or a.get("check_existence") or a.get("external_task_group_id"):
        why.append(f"{t['task_id']}: an ExternalTaskSensor with custom states, a task group or check_existence")
    ext = a.get("external_dag_id") or tf.get("external_dag_id")
    if ext not in dag_ids:
        why.append(f"{t['task_id']}: the awaited DAG {ext!r} is not in this conversion")
    if why:
        return [], why
    ids = a.get("external_task_ids") or tf.get("external_task_ids") or ([tf["external_task_id"]] if tf.get("external_task_id") else [])
    keys = []
    for tid in ids:
        if (ext, tid) not in TASK_KEYS:
            return [], [f"{t['task_id']}: the awaited task {ext}.{tid} was not found"]
        if types.get((ext, tid)) in ELIDED:
            return [], [f"{t['task_id']}: the awaited task {ext}.{tid} is an empty operator (it produces nothing to depend on)"]
        keys.append(TASK_KEYS[(ext, tid)])
    if not ids:
        keys = list(DAG_LEAVES.get(ext, []))
        if not keys:
            return [], [f"{t['task_id']}: the awaited DAG {ext!r} has no tasks that produce assets"]
    return ["keyparts:" + "|".join(k) for k in keys], []


def build_partition_catalog(ir: dict[str, Any]) -> None:
    """Which assets are time-partitioned: the outlets of every DAG scheduled by a CronPartitionTimetable, then the assets of partition-triggered
    DAGs through their mappers (repeated until nothing new, so a chain of consumers resolves)."""
    PARTITIONS.clear()
    RUNTIME_PARTS.clear()
    USES_KEYMAP[0] = False
    ASSET_NAMES.clear()
    dags = ir["dags"]
    for d in dags:
        for t in d["tasks"]:
            for o in t.get("outlet_assets") or []:
                if o["name"] != o["uri"]:
                    ASSET_NAMES[o["name"]] = o["uri"]
    for d in dags:
        if d["timetable"].get("kind") == "partitioned_at_runtime":
            for t in d["tasks"]:
                for o in t.get("outlets") or []:
                    RUNTIME_PARTS["/".join(key_from_asset(o))] = "_".join(key_from_asset(o))
    for d in dags:
        tt = d["timetable"]
        if tt.get("kind") != "cron_partition":
            continue
        ser = (tt.get("partition") or {}).get("__var") or {}
        g = cron_grain(ser.get("expression", ""))
        if not g or ser.get("run_offset") not in (None, 0):
            continue
        info = {**g, "tz": ser.get("timezone") or "UTC", "start": PARTITION_START, "cron": ser.get("expression")}
        for t in d["tasks"]:
            for k in task_keys(d, t):
                PARTITIONS[k] = info
    for _ in range(4):
        for d in dags:
            tt = d["timetable"]
            if tt.get("kind") != "partitioned_asset":
                continue
            ups = [PARTITIONS.get("/".join(key_from_asset(a))) for a in tt.get("assets") or []]
            maps = [mapped_partitions(u, ((tt.get("partition") or {}).get("__var") or {}).get("default_partition_mapper")) for u in ups]
            infos = [m[0] for m in maps]
            if infos and all(i is not None for i in infos) and all(i == infos[0] for i in infos):
                for t in d["tasks"]:
                    for k in task_keys(d, t):
                        PARTITIONS.setdefault(k, same_partitions(infos[0]))


def task_keys(dag: dict[str, Any], t: dict[str, Any]) -> list[str]:
    """The asset key(s) a task produces, as strings: its outlets, or the DAG and task name."""
    if t.get("outlets"):
        return ["/".join(key_from_asset(o)) for o in t["outlets"]]
    return ["/".join([safe(dag["dag_id"])] + [safe(x) for x in t["task_id"].split(".")])]


def src_leaves(v: tuple[str, Any]) -> list[str]:
    """Task ids a mapped task's source reads (in order, once each)."""
    def walk(sp: Any) -> list[str]:
        k = sp[0]
        if k == "task":
            return [sp[1]]
        if k == "map":
            return walk(sp[1])
        if k in ("concat", "zip"):
            return [x for q in sp[1] for x in walk(q)]
        return []
    return list(dict.fromkeys(walk(v[1] if v[0] == "expr" else v)))


def source_spec(a: dict[str, Any], tasks: dict[str, Any], why: list[str], tid: str) -> tuple | None:
    """A `.map(f)`, `.concat(...)` or `.zip(...)` expand source as a tree: ('lit', list) ('task', id) ('map', spec, [callable]) ('concat', [spec]) ('zip', [spec], fill)."""
    if a.get("kind") == "literal" and isinstance(a.get("value"), list):
        return ("lit", a["value"])
    if a.get("kind") != "xcom":
        why.append(f"{tid}: mapping over a {a.get('kind')} source")
        return None
    w = a.get("wrapper")
    if w in ("PlainXComArg", "XComArg") and a.get("key") == "return_value" and a.get("task_id") in tasks:
        return ("task", a["task_id"])
    if w == "MapXComArg":
        inner = source_spec(a.get("inner") or {}, tasks, why, tid)
        fns = a.get("callables") or []
        if inner is None or not fns:
            return None
        return ("map", inner, fns)
    if w in ("ConcatXComArg", "ZipXComArg"):
        parts = [source_spec(x, tasks, why, tid) for x in a.get("parts") or []]
        if not parts or any(x is None for x in parts):
            return None
        return ("concat", parts) if w == "ConcatXComArg" else ("zip", parts, a.get("fillvalue"))
    why.append(f"{tid}: mapping over {w or a.get('kind')} (only a literal list, a task's return value, .map, .concat and .zip are converted)")
    return None


def dbt_step_call(t: dict[str, Any]) -> Any:
    """The parsed dbt command of a BashOperator the converter runs through dbt_command_resource (None: the task stays a shell command)."""
    call = RM.dbt_shell_call(t)[0]
    return None if call is None or RM.has_templates_in_attrs(call) else call


def dbt_call_expr(t: dict[str, Any], call: Any, params: dict[str, str], ctxn: str | None) -> str:
    """The call that runs a parsed dbt command through dbt_command_resource (`af_dbt_command` in runtime.py); Jinja in its values is rendered by the same `expr` as any other task's."""
    ex_ = lambda v: expr(v, params, ctxn)
    return f"af_dbt_command(context, {call.project_dir!r}, {call.profiles_dir!r}, {', '.join(RM.dbt_run_kwargs(call, t, ex_))}{', xcom_json=True' if AF_MAJOR >= 3 else ''})"


def bash_skip_codes(t: dict[str, Any]) -> list[int]:
    a = t.get("args") or {}
    v = a.get("skip_on_exit_code", [99])
    return [] if v is None else ([v] if isinstance(v, int) else [int(x) for x in v])


def skx(t: dict[str, Any]) -> str:
    codes = bash_skip_codes(t)
    return "" if codes == [99] else f", skip_on_exit_code={codes!r}"


def bash_skips(t: dict[str, Any]) -> bool:
    """A shell task whose command visibly exits with one of its skip codes (Airflow's default is 99): it can skip, so it needs the graph form's skip handling."""
    if t.get("type") not in BASH | BASH_DEC:
        return False
    text = " ".join(str(x) for x in ((t.get("callable") or {}).get("source"), (t.get("template_fields") or {}).get("bash_command"),
                                     (t.get("template_files") or {}).get("bash_command")) if x)
    return any(int(c) in bash_skip_codes(t) for c in re.findall(r"\bexit\s+(\d+)", text))


def plan_groups(dag: dict[str, Any], tasks: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Mapped task groups (`@task_group.expand(...)`): ({group id: plan}, {group id: why it is not converted}).
    A convertible group is a literal list, a task's plain return value, or `expand_kwargs` over one of those; its members are plain steps (no branches, mapping or gated trigger rules).
    The plan is the verified native form (rewrite-patterns/mapped_tasks.py, `mapped_group`): a `@dg.graph` of the member steps mapped over a DynamicOut of the group's items."""
    ids = {t["mapped_group"] for t in tasks.values() if t.get("mapped_group")}
    good: dict[str, Any] = {}
    bad: dict[str, str] = {}
    for gid in sorted(ids):
        members = [tid for tid, t in tasks.items() if t.get("mapped_group") == gid]
        g = (dag.get("mapped_groups") or {}).get(gid)
        why = None
        if not g:
            why = "the extractor did not record what the group iterates over (re-extract the IR)"
        elif g.get("form") not in ("expand", "expand_kwargs") or not g.get("args"):
            why = f"the group is mapped with {g.get('form')}"
        else:
            srcs: dict[str, tuple[str, Any]] = {}
            for name, a in g["args"].items():
                if a.get("kind") == "literal" and isinstance(a.get("value"), list):
                    srcs[name] = ("lit", a["value"])
                elif a.get("kind") == "xcom" and a.get("wrapper") in ("PlainXComArg", "XComArg") and a.get("key") == "return_value" and a.get("task_id") in tasks \
                        and tasks[a["task_id"]].get("mapped_group") != gid:
                    srcs[name] = ("task", a["task_id"])
                else:
                    why = f"the group iterates over {a.get('wrapper') or a.get('kind')} for `{name}` (only a literal list or a task's plain return value is converted)"
                    break
            if why is None:
                for tid in members:
                    t = tasks[tid]
                    if t.get("is_mapped"):
                        why = f"{tid} is a mapped task inside the mapped group"
                    elif t["type"] in BRANCH | SHORT | CLOCK_BRANCH or t.get("is_setup") or t.get("is_teardown"):
                        why = f"{tid} branches, short-circuits, or has a setup/teardown role (not converted inside a mapped group)"
                    elif t["type"] in SENSORS:
                        why = f"{tid} is a sensor inside the mapped group"
                    if why:
                        break
        if why:
            bad[gid] = why
        else:
            good[gid] = {"members": members, "srcs": srcs, "mode": "kwargs" if g["form"] == "expand_kwargs" else "kw"}
    return good, bad


def plan_graph(dag: dict[str, Any], tasks: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """Dynamic task mapping as Dagster dynamic outputs: the whole DAG becomes one graph asset in which a mapped task is a mapped op
    and a task after it receives the collected list. Python and shell tasks only; `expand` with literal lists or other tasks' outputs."""
    mapped = {k: t for k, t in tasks.items() if t.get("is_mapped")}
    gated = any(t["type"] in BRANCH | SHORT | CLOCK_BRANCH or (t["type"] in SENSORS and (t.get("sensor") or {}).get("soft_fail"))
                or t["trigger_rule"] in GATE_RULES - PLAIN_RULES or t.get("is_setup") or t.get("is_teardown")
                or re.search(r"AirflowSkipException|task\.(run_if|skip_if)\(", ((t.get("callable") or {}).get("source", "") + (t.get("operator_class") or {}).get("source", ""))) or bash_skips(t) for t in tasks.values())
    groups = dag.get("_mapped_groups_plan") or {}
    if not mapped and not gated and not groups:
        return None, []
    why: list[str] = []
    for tid, t in tasks.items():
        if t["type"] not in ELIDED | PY_TASKS | BASH | BASH_DEC | BRANCH | SHORT | CLOCK_BRANCH | SENSORS | S3_OPS | SNOWFLAKE_OPS | PROV and not is_custom(t) and not registry_only(t):
            why.append(f"{tid}: a {t['type']} inside a DAG converted as one graph (mapped tasks, branches or gating trigger rules), where this operator has no op form")
    mp: dict[str, Any] = {}
    for tid, t in mapped.items():
        e = t.get("expand") or {}
        if e.get("form") not in ("expand", "expand_kwargs") or not e.get("args"):
            why.append(f"{tid}: dynamic task mapping with {e.get('form')} is not converted")
            continue
        fx = {k: v for k, v in (e.get("fixed_xcom") or {}).items() if v.get("key") == "return_value" and v.get("task_id") in tasks and v.get("task_id") != tid}      # a fixed argument that is another task's plain return value is an extra input of the mapped op
        if set(e.get("fixed_unserializable") or []) - set(fx) or e.get("op_args"):
            why.append(f"{tid}: mapped task with fixed arguments that are not plain values")
            continue
        srcs: dict[str, tuple[str, Any]] = {}
        for name, a in e["args"].items():
            if a["kind"] == "literal" and isinstance(a.get("value"), list):
                srcs[name] = ("lit", a["value"])
            elif a["kind"] == "xcom" and a.get("wrapper") in ("PlainXComArg", "XComArg") and a.get("key") == "return_value" and a.get("task_id") in tasks:
                srcs[name] = ("task", a["task_id"])
            elif (spec := source_spec(a, tasks, why, tid)) is not None:
                srcs[name] = ("expr", spec)
            elif a.get("wrapper") in ("MapXComArg", "ConcatXComArg", "ZipXComArg"):
                break                                                           # source_spec said why
            else:
                why.append(f"{tid}: mapping over {a['kind']}{':' + a['wrapper'] if a.get('wrapper') else ''} for `{name}` "
                           "(only a literal list or a task's plain return value is converted)")
                break
        else:
            mode = "kwargs" if e["form"] == "expand_kwargs" else ("args" if list(srcs) == ["op_args"] else
                                                                  "opargs" if t["type"] in PY_TASKS and not is_custom(t) and set(srcs) <= {"op_args", "op_kwargs"} else "kw")      # opargs: `expand(op_args=..., op_kwargs=...)`, cross product of the two (each item's args and kwargs)
            if is_custom(t):
                bad = ["op_args"] if mode == "args" else []                  # the item's values are constructor arguments of the user-defined operator
            elif t["type"] in S3_OPS | SNOWFLAKE_OPS:
                bad = ["op_args"] if mode == "args" else []                  # the item's values are the operator's own arguments
            elif mode != "kw":
                bad = [] if t["type"] in PY_TASKS | BASH_DEC or mode == "kwargs" else ["op_args"]
                if mode == "kwargs" and t["type"] in BASH and "bash_command" not in (e.get("partial") or {}):
                    pass
            elif t["type"] in PY_TASKS | BASH_DEC:
                bad = [n for n in srcs if n not in (t.get("callable") or {}).get("params", "")]
            else:
                bad = [n for n in srcs if n not in ("bash_command", "env", "cwd")]
                if "bash_command" not in srcs and "bash_command" not in (e.get("partial") or {}):
                    bad.append("bash_command (not found)")
            if bad:
                why.append(f"{tid}: mapped arguments {bad} are not supported for this task")
            elif len(srcs) > 1 and any(x in tasks and tasks[x].get("is_mapped") for v in srcs.values() for x in src_leaves(v)):
                why.append(f"{tid}: a cross product over the output of a mapped task")
            else:
                mp[tid] = {"srcs": srcs, "fixed": e.get("fixed") or {}, "partial": e.get("partial") or {}, "mode": mode, "fixed_xcom": {k: v["task_id"] for k, v in fx.items()}}
    if why:
        return None, why
    return {"mode": "graph", "mapped": mp, "groups": groups}, []


def plan_mapping(dag: dict[str, Any], tasks: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    if tasks and all(t["type"] in ELIDED for t in tasks.values()):
        return {"mode": "graph", "mapped": {}}, []              # nothing to run, but the steps and their trigger rules are kept
    if MAP_MODE == "graph" or dag.get("_mapped_groups_plan") or any(t["type"] in BRANCH | SHORT | CLOCK_BRANCH or (t["type"] in SENSORS and (t.get("sensor") or {}).get("soft_fail"))
                                  or t["trigger_rule"] in GATE_RULES - PLAIN_RULES or t.get("is_setup") or t.get("is_teardown")
                                  or re.search(r"AirflowSkipException|task\.(run_if|skip_if)\(", ((t.get("callable") or {}).get("source", "") + (t.get("operator_class") or {}).get("source", ""))) or bash_skips(t) for t in tasks.values()):
        return plan_graph(dag, tasks)
    return plan_partitions(dag, tasks)


def plan_partitions(dag: dict[str, Any], tasks: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """Dynamic task mapping in the one shape converted today: leaf mapped Python tasks that all iterate over the same literal
    list, or over the return value of one root Python task (the producer). Anything else is reported, never guessed."""
    mapped = {k: t for k, t in tasks.items() if t.get("is_mapped")}
    if not mapped:
        return None, []
    why: list[str] = []
    down: dict[str, list[str]] = {}
    for t in tasks.values():
        for u in t["upstream"]:
            down.setdefault(u, []).append(t["task_id"])
    sources, argnames = set(), {}
    for tid, t in mapped.items():
        e = t.get("expand") or {}
        if t["type"] not in PY_TASKS:
            why.append(f"{tid}: dynamic task mapping of a {t['type']}")
            continue
        if e.get("form") != "expand" or len(e.get("args") or {}) != 1:
            why.append(f"{tid}: dynamic task mapping other than a single `expand` argument ({e.get('form')}, {len(e.get('args') or {})} arguments)")
            continue
        (name, a), = e["args"].items()
        if e.get("fixed_unserializable") or e.get("op_args"):
            why.append(f"{tid}: mapped task with fixed arguments that are not plain values")
            continue
        if a["kind"] == "literal" and a["value"] and t["upstream"] == []:
            sources.add(("literal", json.dumps(a["value"], sort_keys=True)))
        elif a["kind"] == "xcom" and a.get("wrapper") in ("PlainXComArg", "XComArg") and a.get("key") == "return_value" and t["upstream"] == [a["task_id"]]:
            sources.add(("xcom", a["task_id"]))
        else:
            why.append(f"{tid}: dynamic task mapping over {a['kind']}{':' + a['wrapper'] if a.get('wrapper') else ''} "
                       "(only a literal list or the plain return value of its single upstream task is converted)")
            continue
        argnames[tid] = name
        if down.get(tid):
            why.append(f"{tid}: a task runs after the mapped task (a reduce step is not converted)")
        if name not in (t.get("callable") or {}).get("params", ""):
            why.append(f"{tid}: mapped argument {name!r} is not a parameter of the callable")
    if len(sources) > 1:
        why.append("mapped tasks iterate over different sources")
    if why or not sources:
        return None, why
    kind, src = next(iter(sources))
    plan: dict[str, Any] = {"mode": "partitions", "kind": kind, "args": argnames, "fixed": {k: (t["expand"]["fixed"]) for k, t in mapped.items()}}
    if kind == "literal":
        plan["items"] = json.loads(src)
    else:
        p = tasks[src]
        if p.get("is_mapped") or p["type"] not in PY_TASKS or p["upstream"] or set(down.get(src, [])) != set(mapped):
            return None, [f"{src}: the producer of the mapped list must be a root Python task used only by the mapped tasks"]
        plan["producer"] = src
    return plan, []


def retry_delay_s(t: dict[str, Any]) -> int:
    """The task's retry delay in seconds: Airflow's default is 5 minutes, but an explicit zero is zero."""
    return 300 if t.get("retry_delay_s") is None else int(t["retry_delay_s"])


def sla_wrap(body: str, t: dict[str, Any], key: str) -> str:
    """An Airflow `sla` is a deadline after the scheduled time; a miss is recorded and the task still runs. The step reports a breach as an observation on its asset."""
    if not t.get("sla_s"):
        return body
    inner = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
    return f"    try:\n{inner}\n    finally:\n        af_sla_check(context, {float(t['sla_s'])!r}, {key!r})"


COMPONENT_TASKS = {"BashOperator", "EmptyOperator", "DummyOperator", "DockerOperator"} | {"PythonOperator", "_PythonDecoratedOperator"} | {"BashSensor", "TimeSensor"}
# Service-calling operators are NOT asset components here: each is an asset in `defs/<dag>/<dag>_steps.py` that calls a resource in plain Python (see registry_map.py).
STEP_TASKS = (S3_OPS | PROV_STEPS | {"SqlQuery"} | RM.PLAN_ONLY_TYPES | RM.SENSOR_PLAN_TYPES) - {"DockerOperator"}
CONTAINER_COMPONENTS = {"DockerOperator": ("DockerContainerAssetComponent", lambda t, a: RM.docker_container_attrs(t, a), "dagster-docker"),
                        "KubernetesPodOperator": ("K8sJobAssetComponent", lambda t, a: RM.k8s_job_attrs(t, a), "dagster-k8s")}
REG_RESOURCES: dict[str, tuple[str, dict[str, Any]]] = {}      # resource key -> (registry component type, attributes), written once to defs/registry_resources/defs.yaml


class TemplateLeak(Exception):
    """Generated component YAML still holds `{{`, `{%` or `{#` (other than Dagster's `{{ env.NAME }}`): Dagster renders those when the YAML loads, so an Airflow template would silently become ''."""


def check_yaml_templates(rel: str, text: str) -> None:
    """The converter's last check on a YAML document it writes (template_vars.yaml_jinja_leaks)."""
    leaks = TV.yaml_jinja_leaks(text)
    if leaks:
        raise TemplateLeak(f"{rel}: generated YAML still holds {leaks[:3]}, which Dagster would render when the YAML loads (an Airflow template must be a template_vars `{{name}}` token)")


def _plain(v: Any) -> bool:
    """A value that can sit in component YAML as is: no template markers, nothing that refers to another task."""
    if isinstance(v, str):
        return "{{" not in v and "{%" not in v and "{#" not in v
    if isinstance(v, dict):
        return all(_plain(x) for x in v.values()) and not ({"xcom_from", "repr", "seconds", "datetime", "object_storage_path", "group_arg"} & set(v))
    if isinstance(v, (list, tuple)):
        return all(_plain(x) for x in v)
    return True


def _loader_safe(v: Any) -> Any:
    """dagster's component loader runs `ast.literal_eval` on every string attribute it reads, so the quoted YAML string "1" (an environment value, a CPU limit, a text argument) reaches a `str`
    field as the int 1 and fails validation (found by loading the generated component with the real loader). A string that evaluates to anything is written as its Python literal, which
    evaluates back to exactly the string; other strings (including templates like `{{ env.X }}`) are written as they are."""
    if isinstance(v, str):
        try:
            ast.literal_eval(v)
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            return v
        return repr(v)
    if isinstance(v, dict):
        return {k: _loader_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_loader_safe(x) for x in v]
    return v


def nest_relative_imports(code: str, levels: int = 1) -> str:
    """A generated module moved `levels` folders deeper (defs/<dag>/<dag>.py instead of defs/<dag>.py): each relative import climbs that many more levels (`from ..runtime` -> `from ...runtime`)."""
    return re.sub(r"(?m)^(\s*from )(\.+)(?=[\w ])", lambda m: m.group(1) + m.group(2) + "." * levels, code)


SCAFFOLD_PYPROJECT = """[project]
name = "{project}"
requires-python = ">=3.10,<3.15"
version = "0.1.0"
dependencies = [
    "dagster",
    "dagster-community-components>=0.10.328",
]

[dependency-groups]
dev = [
    "dagster-dg-cli",
    "dagster-webserver",
]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
force-include = {{ "pyproject.toml" = "pyproject.toml" }}

[tool.dg]
directory_type = "project"

[tool.dg.project]
root_module = "{package}"
registry_modules = [
    "{package}.components.*",
]
"""
SCAFFOLD_DEFINITIONS = """from pathlib import Path

from dagster import definitions, load_from_defs_folder


@definitions
def defs():
    return load_from_defs_folder(path_within_project=Path(__file__).parent)
"""


def scaffold_project(out_dir: Path) -> list[str]:
    """--scaffold: the files `create-dagster project` writes (checked against create-dagster with Dagster 1.13.33), around the output folder <project>/src/<package>/defs
    (or <project>/<package>/defs). Nothing that exists is overwritten; returns what was written. The converted code's own libraries are in converted_requirements.txt."""
    out_dir = out_dir.resolve()
    pkg_dir = out_dir.parent
    project = pkg_dir.parent.parent if pkg_dir.parent.name == "src" else pkg_dir.parent
    made: list[str] = []

    def put(path: Path, text: str) -> None:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            made.append(path.relative_to(project).as_posix())
    put(project / "pyproject.toml", SCAFFOLD_PYPROJECT.format(project=project.name, package=pkg_dir.name))
    put(pkg_dir / "__init__.py", "")
    put(pkg_dir / "definitions.py", SCAFFOLD_DEFINITIONS)
    put(out_dir / "__init__.py", "")
    put(project / "tests" / "__init__.py", "")
    return made


DS_VARS = {"ds": ("daily", "%Y-%m-%d"), "ds_nodash": ("cron", "%Y%m%d")}       # Airflow's date macros that are exactly a daily partition key in some key format
_JINJA_ANY = re.compile(r"\{\{(.*?)\}\}|\{%|\{#", re.S)


def _template_strings(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [s for x in v.values() for s in _template_strings(x)]
    if isinstance(v, (list, tuple)):
        return [s for x in v for s in _template_strings(x)]
    return []


def ds_partition_plan(dag: dict[str, Any], summary: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """When every Airflow template value the DAG uses is `{{ ds }}` or `{{ ds_nodash }}` and the schedule runs once a day at a fixed UTC time, ds is exactly the key of a daily partition:
    the DAG's assets share one daily partitions definition and the schedule targets the partition Airflow's run would cover (the interval that just ended under Airflow 2's data-interval
    timetable, partition_end_offset 0; the day of the tick under Airflow 3's trigger timetable, partition_end_offset 1). Returns (plan, '') or (None, why not)."""
    sched, kind, tz = summary.get("schedule"), summary.get("schedule_kind"), summary.get("timezone") or "UTC"
    if not sched or kind not in ("cron_data_interval", "cron_trigger"):
        return None, f"the schedule is not a cron timetable ({kind})"
    m = re.fullmatch(r"\s*(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+\*\s*", {"@daily": "0 0 * * *", "@midnight": "0 0 * * *"}.get(str(sched).strip(), str(sched)))
    mh = re.fullmatch(r"\s*(\d{1,2})\s+\*\s+\*\s+\*\s+\*\s*", {"@hourly": "0 * * * *"}.get(str(sched).strip(), str(sched)))
    if mh and tz in ("UTC", "Etc/UTC"):
        return hourly_partition_plan(dag, summary, int(mh.group(1)), kind)
    if not m:
        return None, f"the schedule {sched!r} does not run once a day at a fixed time, or once an hour"
    if tz not in ("UTC", "Etc/UTC"):
        return None, f"the DAG's timezone is {tz} (ds is the UTC date of the logical date; a daily partition in another timezone has other boundaries)"
    if summary.get("partitions") or summary.get("mapping"):
        return None, "the DAG is already partitioned or mapped"
    if dag["dag_id"] in TRIGGER_TARGETS and not _partitioned_trigger_sources(dag["dag_id"]):
        return None, ("another converted DAG starts this one (TriggerDagRunOperator) or waits on its runs (ExternalTaskSensor), and not every such DAG is itself daily-partitioned: "
                      "Airflow gives that run the current date as ds, which a daily partition set does not have yet")
    used: set[str] = set()
    for t in dag["tasks"]:
        if t["type"] in ELIDED:
            continue
        if (t.get("depends_on_past") and t["type"] in PY_TASKS) or t.get("wait_for_downstream") or t.get("sensor") or t["type"] in P.SENSOR_TYPES:
            return None, f"{t['task_id']}: depends_on_past on a Python task, wait_for_downstream or a sensor reads more of the run than ds"
        if t["type"] in PY_TASKS:
            meta: dict[str, Any] = {}
            try:
                resolve_callable(t.get("callable"), set(), meta)
            except Defer:
                return None, f"{t['task_id']}: the callable could not be read"
            if meta.get("needs_ctx") or meta.get("needs_ti"):
                return None, f"{t['task_id']}: the callable reads the Airflow context"
        for s in _template_strings([t.get("template_fields"), t.get("template_files"), t.get("op_args"), t.get("op_kwargs")]):
            for mm in _JINJA_ANY.finditer(s):
                expr_ = (mm.group(1) or "").strip() if mm.group(0).startswith("{{") else None
                if expr_ not in DS_VARS:
                    return None, f"{t['task_id']}: the template value {mm.group(0)[:60]!r} is not ds or ds_nodash"
                used.add(expr_)
    if not used:
        return None, "no task uses ds"
    shell_vars = []
    for t in dag["tasks"]:
        if t["type"] == "BashOperator":
            cmd = (t.get("template_files") or {}).get("bash_command") or (t.get("template_fields") or {}).get("bash_command")
            vs = {(mm.group(1) or "").strip() for mm in _JINJA_ANY.finditer(cmd)} if isinstance(cmd, str) else set()
            if len(vs) == 1:
                shell_vars.append(vs.pop())
    var = "ds_nodash" if shell_vars and all(v_ == "ds_nodash" for v_ in shell_vars) else "ds"
    ptype, fmt = DS_VARS[var]
    import datetime as _dtm
    sd = str(dag.get("start_date") or "")[:10] or PARTITION_START
    try:
        start = _dtm.date.fromisoformat(sd)
    except ValueError:
        start = _dtm.date.fromisoformat(PARTITION_START)
    off = 0 if kind == "cron_data_interval" else 1
    minute, hour = int(m.group(1)), int(m.group(2))
    if ptype == "daily":
        attrs = {"partition_type": "daily", "partition_start": start.isoformat(), "partition_end_offset": off, "partition_timezone": "UTC"}
        py = f"dg.DailyPartitionsDefinition(start_date={start.isoformat()!r}, end_offset={off}, timezone='UTC')"
    else:
        attrs = {"partition_type": "cron", "partition_cron_schedule": "0 0 * * *", "partition_cron_fmt": fmt, "partition_start": start.strftime(fmt), "partition_end_offset": off, "partition_timezone": "UTC"}
        py = f"dg.TimeWindowPartitionsDefinition(start={start.strftime(fmt)!r}, fmt={fmt!r}, cron_schedule='0 0 * * *', end_offset={off}, timezone='UTC')"
    return {"var": var, "attrs": attrs, "py": py, "hour": hour, "minute": minute, "cron": f"{minute} {hour} * * *", "end_offset": off, "used": sorted(used)}, ""


def _lite_summary(d: dict[str, Any]) -> dict[str, Any]:
    tt = d.get("timetable") or {}
    return {"schedule": tt.get("cron"), "schedule_kind": tt.get("kind"), "timezone": tz_name(tt["timezone"]) if tt.get("cron") and tt.get("timezone") else ("UTC" if tt.get("cron") else None),
            "mapping": any(t.get("is_mapped") or t["type"] in BRANCH | SHORT | CLOCK_BRANCH for t in d["tasks"])}


def _trigger_refs(target: str) -> list[tuple[str, dict[str, Any]]]:
    return [(d["dag_id"], t) for d in IR_DAGS.values() for t in d["tasks"]
            if (t["type"] == "TriggerDagRunOperator" and (t.get("args") or {}).get("trigger_dag_id") == target) or (t["type"] == "ExternalTaskSensor" and (t.get("args") or {}).get("external_dag_id") == target)]


_STANDALONE_META: dict[str, dict[str, Any]] = {}


def _try_standalone(t: dict[str, Any]) -> tuple[str, list[str], str | None] | None:
    """(code, support, None) when the task's callable resolves without the runtime's Airflow shims and reads no task context (it can run as a standalone script in
    another environment), (code, support, why not) otherwise, None when it does not resolve."""
    shims: set[str] = set()
    meta: dict[str, Any] = {}
    try:
        code, sup = resolve_callable(t.get("callable"), shims, meta)
    except Defer:
        return None
    _STANDALONE_META[t["task_id"]] = meta
    why = ("it uses Airflow names only the runtime provides" if shims else
           "it reads the Airflow task context" if meta.get("needs_ctx") or meta.get("needs_ti") or meta.get("needs_xcom") else
           "it is async, or has run_if / skip_if" if meta.get("async") or meta.get("conds") else None)
    return code, sup, why


def _would_fold_dbt(d: dict[str, Any]) -> bool:
    """dbt_fold.plan on the IR alone: True when the DAG's dbt tasks become one (unpartitioned) DbtProjectComponent, so the DAG has no daily partition."""
    tasks = {t["task_id"]: t for t in d["tasks"]}

    def up(tid: str) -> list[str]:
        out: list[str] = []
        for u in tasks[tid]["upstream"]:
            out += up(u) if tasks[u]["type"] in ELIDED else [u]
        return list(dict.fromkeys(out))
    real = {k: t for k, t in tasks.items() if t["type"] not in ELIDED}
    return DF.plan(d, real, up, lambda tid: [k for k in real if tid in up(k)])[0] is not None


def _partitioned_trigger_sources(target: str, _seen: frozenset[str] = frozenset()) -> bool:
    """True when every DAG that starts `target` does it with a plain TriggerDagRunOperator (no conf, no logical_date) and is itself daily ds-partitioned: its trigger then starts the
    target's partition for the same day (`partition_key: "{ds}"`), and the target keeps its own daily partitions. An ExternalTaskSensor on the target keeps it unpartitioned."""
    refs = _trigger_refs(target)
    if not refs or target in _seen:
        return False
    for src, t in refs:
        a = t.get("args") or {}
        if t["type"] != "TriggerDagRunOperator" or a.get("conf") or a.get("logical_date") or a.get("execution_date") or src not in IR_DAGS:
            return False
        plan, _ = ds_partition_plan(IR_DAGS[src], _lite_summary(IR_DAGS[src])) if src not in TRIGGER_TARGETS or _partitioned_trigger_sources(src, _seen | {target}) else (None, "")
        if plan is None or plan.get("period") == "hour" or _would_fold_dbt(IR_DAGS[src]):
            return False
    return True


HOURLY_VARS = re.compile(r"(ds|ds_nodash|ts|ts_nodash|logical_date|execution_date|data_interval_start|data_interval_end)(\.strftime\(\s*(['\"])[^'\"]*\3\s*\))?")


def hourly_partition_plan(dag: dict[str, Any], summary: dict[str, Any], minute: int, kind: str) -> tuple[dict[str, Any] | None, str]:
    """An hourly UTC schedule whose templates use only the run's dates (ds, ts, logical_date, data_interval_*, with or without .strftime): the run's interval is exactly one hourly
    partition, so the assets share a cron partitions definition (`M * * * *`) and each date token is read from the partition window, as Airflow's data interval. Returns (plan, '') or (None, why)."""
    if summary.get("partitions") or summary.get("mapping") or dag["dag_id"] in TRIGGER_TARGETS:
        return None, ("another converted DAG starts this one (TriggerDagRunOperator) or waits on its runs (ExternalTaskSensor)" if dag["dag_id"] in TRIGGER_TARGETS else "the DAG is already partitioned or mapped")
    used: set[str] = set()
    for t in dag["tasks"]:
        if t["type"] in ELIDED:
            continue
        if t.get("wait_for_downstream") or t.get("sensor") or t["type"] in P.SENSOR_TYPES or t["type"] in PY_TASKS:
            return None, f"{t['task_id']}: a Python task, wait_for_downstream or a sensor reads more of the run than its dates"
        for s_ in _template_strings([t.get("template_fields"), t.get("template_files"), t.get("op_args"), t.get("op_kwargs")]):
            for mm in _JINJA_ANY.finditer(s_):
                expr_ = (mm.group(1) or "").strip() if mm.group(0).startswith("{{") else None
                if expr_ is None or not HOURLY_VARS.fullmatch(expr_):
                    return None, f"{t['task_id']}: the template value {mm.group(0)[:60]!r} is not one of the run's dates"
                used.add(expr_.split(".")[0])
    if not used:
        return None, "no task uses the run's dates"
    import datetime as _dtm
    sd = str(dag.get("start_date") or "")[:10] or PARTITION_START
    try:
        start = _dtm.date.fromisoformat(sd)
    except ValueError:
        start = _dtm.date.fromisoformat(PARTITION_START)
    off = 0 if kind == "cron_data_interval" else 1
    fmt, cron = "%Y-%m-%d-%H:%M", f"{minute} * * * *"
    first = _dtm.datetime(start.year, start.month, start.day, 0, minute).strftime(fmt)
    attrs = {"partition_type": "cron", "partition_cron_schedule": cron, "partition_cron_fmt": fmt, "partition_start": first, "partition_end_offset": off, "partition_timezone": "UTC"}
    py = f"dg.TimeWindowPartitionsDefinition(start={first!r}, fmt={fmt!r}, cron_schedule={cron!r}, end_offset={off}, timezone='UTC')"
    return {"var": "hourly", "attrs": attrs, "py": py, "hour": None, "minute": minute, "cron": cron, "end_offset": off, "used": sorted(used), "period": "hour"}, ""


UNVERIFIED_PATTERNS = (
    re.compile(r"^registry component (?P<what>\S+) was run (?:against|on) (?P<how>.+?), not (?:your|a) [^:]*: check it against yours"),
    re.compile(r"^registry resource (?P<what>\S+) was run against (?P<how>.+?), not a live service"),
    re.compile(r"^registry resource (?P<what>\S+): service call through the registry resource \S+ \(key [^)]*\); run only against (?P<how>recording fakes or local stand-ins)"),
    re.compile(r"^(?:registry resource \S+: )?(?P<what>\w+): UNVERIFIED against a live (?P<how>[^:(]+)"),
    re.compile(r"^(?P<what>registry resource \S+) was run against (?P<how>a recording fake or a local stand-in)"),
)


def merge_unverified(caveats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The per-task 'run against a fake, not your system: check it' caveats of one DAG, as ONE caveat that lists each task with what it was run against. The rest are kept in order."""
    keep, seen, items, details = [], set(), [], []
    by_task: dict[Any, list[str]] = {}
    for c in caveats:
        by_task.setdefault(c.get("task"), []).append(str(c.get("reason") or ""))
    def _redundant(c: dict[str, Any]) -> bool:      # said again under another prefix, or a 'not known to provide' for a script the converter copied into the project
        r, mine = str(c.get("reason") or ""), by_task.get(c.get("task"), [])
        if any(o != r and o.endswith(": " + r) for o in mine):
            return True
        m = re.match(r"the BashOperator command calls `([^`]+)`, which the Dagster runtime is not known to provide", r)
        return bool(m and any(f"was copied unchanged to `{m.group(1)}`" in o or f"copied unchanged to `{m.group(1)}`" in o for o in mine))
    caveats = [c for c in caveats if not _redundant(c)]
    for c in caveats:
        r = str(c.get("reason") or "")
        m = next((p.match(r) for p in UNVERIFIED_PATTERNS if p.match(r)), None)
        if m is None or c.get("kind") not in ("degraded", None):
            keep.append(c)
            continue
        details.append({"task": c.get("task"), "reason": r})
        key = (c.get("task"), m.group("what"))
        if key not in seen:
            seen.add(key)
            items.append(f"{c.get('task') or 'DAG'} ({m.group('what')}: {m.group('how').strip()})")
    if items:
        keep.append({"task": None, "kind": "degraded", "unverified": True, "details": details, "reason": "UNVERIFIED: not run against your systems (the converter's tests used fakes or local stand-ins): "
                     + "; ".join(items) + ". Check each in a dev or staging workspace (reference/safe-validation.md; each task's full note is in this caveat's `details`)"})
    return keep


def soda_done_notes(done: dict[str, str]) -> list[str]:
    return [f"{tid_}: {n_}" for tid_, n_ in done.items()]


SHELL_TASKS = {"BashOperator", "_BashDecoratedOperator", "SSHOperator"}


TERADATA_SCRIPT_OPERATORS = {"BteqOperator": ("bteq", "BTEQ"), "TeradataOperator": ("sql", "Teradata SQL"), "TeradataStoredProcedureOperator": ("procedure", "Teradata stored procedure call")}
ATTACH_LIMIT = 32_000


def attached_source(t: dict[str, Any]) -> dict[str, Any] | None:
    """The script text of a Teradata operator that has no conversion (BTEQ commands, SQL, a procedure call), to travel with the stub: a worker or a person porting it starts from the real script.
    Pattern from Databricks flowx (Apache-2.0: the gap carries the BTEQ script); our own implementation. Capped at 32 000 characters."""
    spec = TERADATA_SCRIPT_OPERATORS.get(t.get("orig_type") or t.get("type"))
    if spec is None:
        return None
    field, kind = spec
    tf, a = t.get("template_fields") or {}, t.get("args") or {}
    text = (t.get("template_files") or {}).get(field) or tf.get(field) or a.get(field)
    if not isinstance(text, str) or not text.strip():
        return None
    out = {"kind": kind, "operator": t.get("orig_type") or t.get("type"), "field": field, "text": BQ.redact(text)[:ATTACH_LIMIT], "truncated": len(text) > ATTACH_LIMIT, "chars": len(text),
           "connection": a.get("teradata_conn_id") or a.get("ttu_conn_id") or None, "credentials_redacted": BQ.redact(text) != text}
    if kind == "BTEQ":                                                      # what blocks a conversion to the SQL resource (scripts/bteq.py): named, so the work is visible
        parsed, why = BQ.bteq_plan(text)
        out["bteq"] = {"plain_sql": parsed is not None, "blocked_by": why, "statements": len(BQ.parse_bteq(text).statements)}
    if re.search(r"\bDEFINE\s+JOB\b", text, re.I):                         # a TPT script: never converted
        out["tpt"] = BQ.parse_tpt(text)
    return out


def shell_task_caveats(t: dict[str, Any]) -> list[dict[str, str]]:
    """`degraded` caveats for a BashOperator / `@task.bash` / SSHOperator command: variables it reads that nothing sets, and programs the Dagster runtime is not known to have
    (shell_check.py; idea credited to Databricks flowx, Apache-2.0). `--caveats off` adds none (they are advisory, so they never defer a DAG)."""
    if CAVEATS == "off":
        return []
    if t.get("type") not in SHELL_TASKS:                       # a SQL operator: a Jinja value rendered into an identifier position
        sc = JS.sql_caveat((t.get("template_files") or {}).get("sql") or (t.get("template_fields") or {}).get("sql") or (t.get("args") or {}).get("sql"))
        return [{"task": t["task_id"], "kind": "degraded", "shell_check": True, "reason": sc}] if sc else []
    tf, a = t.get("template_fields") or {}, t.get("args") or {}
    if t["type"] == "SSHOperator":
        cmd, env, remote = a.get("command") if a.get("command") is not None else tf.get("command"), a.get("environment") or tf.get("environment"), True
    else:
        cmd, env, remote = (t.get("template_files") or {}).get("bash_command") or tf.get("bash_command"), tf.get("env") or a.get("env"), False
    cwd = None if remote else (tf.get("cwd") or a.get("cwd"))
    jc = JS.shell_caveat(cmd)
    return ([{"task": t["task_id"], "kind": "degraded", "shell_check": True, "reason": jc}] if jc else []) + [{"task": t["task_id"], "kind": "degraded", "shell_check": True, "reason": r} for r in SH.shell_caveats(cmd, env, operator={"_BashDecoratedOperator": "@task.bash"}.get(t["type"], t["type"]), remote=remote, cwd=cwd if isinstance(cwd, str) else None)]


COLLAPSE_NOTES: dict[str, list[dict[str, Any]]] = {}     # dag id -> caveats about lifecycles the converter looked at and kept (read by main when the DAG stays on the Python route)


def collapse_for_components(dag: dict[str, Any], note: str, produced: dict[str, str]) -> dict[str, Any]:
    """The DAG with its Dataproc cluster lifecycles folded into the job steps (scripts/elision.py), when the gate allows AND the folded DAG has a component form; else the DAG as it is.
    What the gate kept, and what it allowed but could not use, is recorded in COLLAPSE_NOTES for the report (never silent)."""
    new, col, kept = EL.collapse_dataproc(dag)
    notes = [{"task": r["tasks"][0], "kind": "degraded", "reason": f"Dataproc cluster `{r['cluster']}`: create/delete tasks kept as separate steps, not collapsed into the job step: {r['reason']}"} for r in kept]
    out = dag
    if col:
        try:
            c2, s2 = convert_dag(new, note, dict(produced))
            ok = not (s2.get("cosmos") or s2.get("cosmos_steps")) and component_files(new, s2, "trial", c2) is not None
        except Exception:                                          # noqa: BLE001 (a trial: any failure means the DAG is not collapsed)
            ok = False
        if ok:
            out = new
        else:
            notes += [{"task": r["tasks"][0], "kind": "degraded", "reason": f"Dataproc cluster `{r['cluster']}`: the removal gate allowed folding the lifecycle into the job steps, but the DAG has no registry-component form, so the create/delete tasks stay as they are"} for r in col]
    COLLAPSE_NOTES[dag["dag_id"]] = notes
    return out


WF_NOTES: dict[str, list[dict[str, Any]]] = {}     # dag id -> caveats about DatabricksWorkflowTaskGroups (folded into one Databricks run, or kept as stubs and why)
WF_TASK_TYPES = ("DatabricksNotebookOperator", "DatabricksTaskOperator")


def fold_databricks_workflows(dag: dict[str, Any]) -> dict[str, Any]:
    """Each DatabricksWorkflowTaskGroup (static_ir.py records it in `databricks_workflows`) becomes ONE step that submits the group as one multi-task Databricks run
    (a synthetic DatabricksSubmitRunOperator: runs/submit with a `tasks` entry per group task, `depends_on` from the edges inside the group, each task's job cluster
    inlined as its `new_cluster`). Airflow runs the group as one Databricks job, so the job is the unit either way. A group this cannot express stays as it was
    (its tasks stubs) and WF_NOTES says why."""
    wfs = dag.get("databricks_workflows") or {}
    notes: list[dict[str, Any]] = []
    if not wfs:
        WF_NOTES[dag["dag_id"]] = notes
        return dag
    dag = copy.deepcopy(dag)
    by_id = {t["task_id"]: t for t in dag["tasks"]}
    for gid, wf in wfs.items():
        members = [m for m in wf.get("tasks") or [] if m in by_id]
        first = members[0] if members else gid

        def keep(why: str) -> None:
            notes.append({"task": first, "kind": "degraded", "reason": f"DatabricksWorkflowTaskGroup `{gid}` not converted to one Databricks run: {why}; its tasks stay as stubs (reference/databricks.md)"})
        if not members:
            keep("the group has no tasks the reader saw")
            continue
        if wf.get("_unresolved"):
            keep(f"group arguments {wf['_unresolved']} are not literals")
            continue
        odd = [m for m in members if by_id[m]["type"] not in WF_TASK_TYPES]
        if odd:
            keep(f"tasks {odd} are not DatabricksNotebookOperator / DatabricksTaskOperator")
            continue
        unsupported = sorted(k for k in ("jar_params", "python_params", "spark_submit_params") if wf.get(k))
        if unsupported:
            keep(f"{unsupported} are run-now parameters of the job Airflow creates; a submitted run has no job-level parameters")
            continue
        extra = dict(wf.get("extra_job_params") or {})
        bad = sorted(set(extra) - set(RM.SUBMIT_TOP_KEYS) - {"tasks", "run_name"})
        if bad:
            keep(f"extra_job_params {bad} are not arguments of a submitted run")
            continue
        clusters = {c.get("job_cluster_key"): c.get("new_cluster") for c in wf.get("job_clusters") or [] if isinstance(c, dict)}
        entries: list[dict[str, Any]] = []
        why = ""
        conns = {str(by_id[m]["args"].get("databricks_conn_id") or wf.get("databricks_conn_id") or "databricks_default") for m in members}
        for m in members:
            t, a = by_id[m], by_id[m]["args"]
            key = re.sub(r"[^\w\-]", "_", m)[:100]
            if t["type"] == "DatabricksNotebookOperator":
                nb = {"notebook_path": a.get("notebook_path"), "source": a.get("source") or "WORKSPACE"}
                params = {**dict(wf.get("notebook_params") or {}), **dict(a.get("notebook_params") or {})}
                if params:
                    nb["base_parameters"] = params
                entry: dict[str, Any] = {"task_key": key, "notebook_task": nb}
                libs = [*(wf.get("notebook_packages") or []), *(a.get("notebook_packages") or [])]
                if libs:
                    entry["libraries"] = libs
            else:
                if not isinstance(a.get("task_config"), dict) or not a.get("task_config"):
                    why = f"`{m}` has no literal task_config"
                    break
                entry = {"task_key": key, **dict(a["task_config"])}
            if a.get("job_cluster_key"):
                if clusters.get(a["job_cluster_key"]) is None:
                    why = f"`{m}` uses job cluster {a['job_cluster_key']!r}, which job_clusters does not define"
                    break
                entry["new_cluster"] = clusters[a["job_cluster_key"]]
            elif a.get("existing_cluster_id"):
                entry["existing_cluster_id"] = a["existing_cluster_id"]
            elif a.get("new_cluster"):
                entry["new_cluster"] = a["new_cluster"]
            elif "sql_task" not in entry and "pipeline_task" not in entry:
                why = f"`{m}` has no cluster (no job_cluster_key, existing_cluster_id or new_cluster)"
                break
            deps = [re.sub(r"[^\w\-]", "_", u)[:100] for u in by_id[m]["upstream"] if u in members]
            if deps:
                entry["depends_on"] = [{"task_key": d_} for d_ in deps]
            if by_id[m].get("execution_timeout_s"):
                entry["timeout_seconds"] = int(by_id[m]["execution_timeout_s"])
            entries.append(entry)
        if why:
            keep(why)
            continue
        if len(conns) > 1:
            keep(f"the tasks use several Databricks connections {sorted(conns)}")
            continue
        body = {"run_name": f"{dag['dag_id']}.{gid}", **extra, "tasks": entries}
        ms = set(members)
        ups = sorted({u for m in members for u in by_id[m]["upstream"] if u not in ms})
        downs = sorted({d_ for m in members for d_ in by_id[m]["downstream"] if d_ not in ms})
        base = by_id[members[0]]
        step = {**copy.deepcopy(base), "task_id": gid, "type": "DatabricksSubmitRunOperator", "module": "airflow.providers.databricks.operators.databricks", "group": None,
                "upstream": ups, "downstream": downs, "args": {"json": body, "databricks_conn_id": conns.pop()}, "template_fields": {"json": body},
                "callable": None, "operator_class": None, "outlets": sorted({o for m in members for o in by_id[m].get("outlets") or []}),
                "execution_timeout_s": None, "retries": max(int(by_id[m].get("retries") or 0) for m in members)}
        for k_ in ("template_files", "template_missing", "callable", "op_args", "op_kwargs"):
            step.pop(k_, None)
        new_tasks = []
        for t in dag["tasks"]:
            if t["task_id"] in ms:
                if t["task_id"] == members[0]:
                    new_tasks.append(step)
                continue
            t["upstream"] = sorted({gid if u in ms else u for u in t["upstream"]})
            t["downstream"] = sorted({gid if d_ in ms else d_ for d_ in t["downstream"]})
            new_tasks.append(t)
        dag["tasks"] = new_tasks
        by_id = {t["task_id"]: t for t in dag["tasks"]}
        cav = [f"DatabricksWorkflowTaskGroup `{gid}` ({', '.join(f'`{m}`' for m in members)}) is one step that submits the group as one Databricks run "
               f"({len(entries)} tasks, depends_on from the edges inside the group): the tasks are not separate Dagster steps; a failed task fails the step, and a step retry resubmits the whole run (Airflow repairs the failed task)"]
        if clusters:
            cav.append("each task's job cluster is inlined as its own new_cluster (a submitted run has no shared job_clusters): tasks that shared a cluster in Airflow start their own, which costs more cluster start-up")
        if wf.get("max_concurrent_runs"):
            cav.append(f"max_concurrent_runs={wf['max_concurrent_runs']} limited the Databricks job; a submitted run has no job, so it does not carry")
        notes += [{"task": gid, "kind": "degraded", "reason": c_} for c_ in cav]
    dag.pop("databricks_workflows", None)
    WF_NOTES[dag["dag_id"]] = notes
    return dag


def collapse_for_python(dag: dict[str, Any], note: str, produced: dict[str, str]) -> dict[str, Any]:
    """Python output with registry service calls: the DAG with its Dataproc cluster lifecycles folded into the job steps where the removal gate allows it and the folded DAG
    converts with every fold on a registry Dataproc step (a trial conversion); else the DAG as it is. Notes go to COLLAPSE_NOTES, as for the components route."""
    new, col, kept = EL.collapse_dataproc(dag)
    notes = [{"task": r["tasks"][0], "kind": "degraded", "reason": f"Dataproc cluster `{r['cluster']}`: create/delete tasks kept as separate steps, not collapsed into the job step: {r['reason']}"} for r in kept]
    out = dag
    if col:
        try:
            code_ = convert_dag(new, note, dict(produced))[0]
            ok = code_.count(".ensure_cluster(") + code_.count(".ephemeral_cluster(") >= len(col)
        except Exception:                                          # noqa: BLE001 (a trial: any failure means the DAG is not collapsed)
            ok = False
        if ok:
            out = new
        else:
            notes += [{"task": r["tasks"][0], "kind": "degraded", "reason": f"Dataproc cluster `{r['cluster']}`: the removal gate allowed folding the lifecycle into the job steps, but the job step is not a registry Dataproc call here; kept as separate steps"} for r in col]
    COLLAPSE_NOTES[dag["dag_id"]] = notes
    return out


def dp_fold_body(t: dict[str, Any], stmt: str, ex_) -> tuple[str, list[str]] | None:
    """The job step's statement with the cluster lifecycle folded in: ensure_cluster before it and delete_cluster in a `finally` after it. None: a plan for the create or delete is missing."""
    fold = t.get("_dp_fold") or {}
    pre = post = None
    cav: list[str] = []
    if fold.get("create"):
        pre = RM.plan_or_reason(fold["create"], ex_)[0]
        if pre is None:
            return None
        cav += pre.caveats
    if fold.get("delete"):
        post = RM.plan_or_reason(fold["delete"], ex_)[0]
        if post is None:
            return None
        cav += post.caveats
    ind = lambda x: "\n".join("    " + ln for ln in x.split("\n"))            # every line of a multi-line statement goes inside the try / finally
    if pre and post:                                     # create and delete around ONE job: dataproc_resource.ephemeral_cluster (0.10.227) deletes on success, a failed job and a failed create
        out = f"{RM.dp_ephemeral_header(fold['create'], ex_)}\n{ind(stmt)}"
        cav.append("Dataproc lifecycle collapsed with dataproc_resource.ephemeral_cluster(keep_preexisting=False): the cluster is deleted after the job whether it succeeds or fails, and also when the "
                   "create itself fails part-way, as Airflow's all_done delete task does; a cluster that already existed is deleted too, as Airflow's delete task deletes it")
    else:                                                # several jobs: create before the first step, delete in a `finally` of the last
        out = (pre.body + "\n" if pre else "") + (f"try:\n{ind(stmt)}\nfinally:\n{ind(post.body)}" if post else stmt)
    cav += [f"Dataproc lifecycle collapsed: {x}" for x in fold.get("flags") or []]
    return out, cav


def step_reason(t: dict[str, Any], kind: str, dbt: bool, templated: bool) -> str:
    """Why a service-calling task is a Python step in the components output (said per task in the report): no 0.10.227 asset component carries this call exactly."""
    names = TV.names_in([t.get("template_fields"), t.get("template_files")]) if templated else []
    tmpl = (f"the Airflow template(s) {', '.join(f'`{x}`' for x in names[:4])} have no exact template_vars token here (a token exists only for a plain `{{{{ name }}}}` of "
            "ds, ds_nodash, ts, ts_nodash, logical_date, data_interval_start/end, prev_ds/next_ds, and for `logical_date` / `data_interval_*` a `.strftime(\"...\")` (0.10.228); "
            "another expression, a filter, a macro or another name is rendered in the step with the run's Airflow context)")
    ty = t["type"]
    if dbt:
        why = ("a dbt CLI command on dbt_command_resource: dbt_command_asset runs in the project directory, and its template_vars (0.10.228) renders select, exclude, vars, extra_args and env only; "
               + ("this command line has " + tmpl + ", or a template in --target / --project-dir / --profiles-dir" if templated else "this one runs from another directory, has text `--vars`, or a command it does not build (it puts --project-dir after the command word)"))
    elif "dataproc" in kind:
        why = ("a Dataproc call on dataproc_resource, as a step: " + ("dataproc_job_asset has no template_vars, so a job whose arguments are Airflow templates is rendered with the run context in a step"
                                                                      if templated else "a Dataproc job is a step on dataproc_resource by choice (reference/component-wishlist-open.md, row 9)"))
    elif ty == "HiveOperator" and templated:
        why = "HQL on the SQL resource: hive_query_asset's template_vars (0.10.228) cannot carry it: " + tmpl
    elif kind in ("sql_url", "sql"):
        why = (("SQL on the registry SQL resource: sql_asset's template_vars (0.10.227) cannot carry it: " + tmpl) if templated else
               f"{ty}: sql_asset routes only the generic SQL operators (this one runs on sql_url_resource; Hive, Teradata and sensors keep their own plans)" if ty != "SqlQuery" else
               "SQL on the registry SQL resource: the plan has a form sql_asset does not take (a sensor, or templated parameters)")
    elif ty == "SparkSubmitOperator" and templated:
        why = ("spark-submit on spark_submit_resource: spark_submit_asset's template_vars (0.10.228) renders application, application_args, conf, env and name only, and cannot carry it: " + tmpl
               + "; or a template is in another argument")
    elif ty == "EmailOperator" and templated:
        why = "an email on smtp_resource: email_send_asset's template_vars (0.10.227) cannot carry it: " + tmpl
    else:
        why = f"{ty} calls a registry resource ({kind}); 0.10.227 has no asset component for that call" + ("; its arguments are Airflow templates rendered with the run context" if templated else "")
    return why


DBT_ASSET_COMMANDS = {"run", "build", "test", "seed", "snapshot", "deps", "compile", "parse", "ls", "list", "clean", "debug"}     # dbt_command_asset puts --project-dir after the command word


def service_component(t: dict[str, Any], dbt_plan: Any, tvf: Any, dsp: dict[str, Any] | None = None) -> tuple[str, dict[str, Any], tuple[str, str, dict[str, Any], list[str]] | None, list[str], list[str]] | None:
    """A service-calling task as a 0.10.227 asset component instead of a step in <dag>_steps.py: (component type, attributes, registry resource (key, type, attrs, env) or None,
    requirements, caveats), or None when the component cannot carry the call exactly (the task stays a step; step_reason says why). `tvf(task id, value)` writes Airflow templates
    as template_vars tokens (None when one has no exact token): only sql_asset, email_send_asset (and the shell and trigger components, handled by the caller) take template_vars.
    `dsp` is the DAG's ds partition plan: sql_asset takes its partition fields (as the shell component does); a templated email_send_asset, which has none, is refused there, so the task
    stays a partitioned step and its `{{ ds }}` is the partition's day even when no other asset of the job is partitioned."""
    ty, tid, a, tf = t["type"], t["task_id"], t.get("args") or {}, t.get("template_fields") or {}
    timeout = int(t["execution_timeout_s"]) if t.get("execution_timeout_s") else None
    if dbt_plan is not None:                                       # `dbt <command>` in a BashOperator: dbt_command_asset
        call, _ = RM.dbt_shell_call(t)
        env = tf.get("env")
        if call is not None and isinstance(call.vars, str):         # `--vars '{"day": "{{ ds }}"}'`: a JSON object is the mapping dbt_command_asset takes (dbt passes it on as JSON)
            try:
                parsed_ = json.loads(call.vars)
            except ValueError:
                parsed_ = None
            if isinstance(parsed_, dict):
                call = type(call)(**{**call.__dict__, "vars": parsed_})
        if call is None or call.command not in DBT_ASSET_COMMANDS or call.cwd or not (call.vars is None or isinstance(call.vars, dict)) \
                or TV.has_template([call.target, call.project_dir, call.profiles_dir]):
            return None
        vals = [call.select, call.exclude, call.vars or None, list(call.extra_args) or None, {str(k): str(v) for k, v in env.items()} if env else None]
        templated = TV.has_template(vals)                          # 0.10.228: template_vars renders select / exclude / vars / extra_args / env
        if templated:
            vals = tvf(tid, vals)
            if vals is None:
                return None
        attrs = {"command": call.command, "project_dir": call.project_dir, "profiles_dir": call.profiles_dir, "target": call.target, "select": vals[0], "exclude": vals[1],
                 "vars": vals[2], "full_refresh": True if call.full_refresh else None, "extra_args": vals[3], "env": vals[4], "timeout_seconds": timeout,
                 "template_vars": True if templated else None, **(dsp["attrs"] if dsp is not None else {})}
        return ("DbtCommandAssetComponent", attrs, None, [],
                [f"registry component dbt_command_asset runs `dbt {call.command}` with --project-dir {call.project_dir} as one asset (`dbt` must be on PATH in the code location, with the adapter of your warehouse); "
                 "a non-zero exit fails the asset as it failed the shell task, and run_results.json is summarised into the asset's metadata",
                 "registry component dbt_command_asset was run against a fake dbt executable (the command line it builds was checked), not a warehouse: check it against yours"])
    try:
        plan, _ = RM.plan_or_reason(t, repr)
    except Exception:                                              # noqa: BLE001 (no plan: the step route reports why)
        return None
    if plan is None:
        return None
    if plan.resource_type == "SQLUrlResourceComponent" and plan.sql and ty == "SqlQuery":        # sql_asset (template_vars, autocommit:)
        stmts, params = plan.sql["statements"], plan.sql["parameters"]
        templated = TV.has_template(stmts)
        if templated:
            stmts = tvf(tid, stmts)
            if stmts is None:
                return None
        if TV.has_template(params):
            return None
        e = P.envname(plan.sql["conn"])
        attrs = {"connection_string_env_var": f"{e}_URL", "sql_statements": stmts, "autocommit": True if plan.sql["autocommit"] else None, "template_vars": True if templated else None,
                 "named_parameters": True if params else None, "parameters": params or None, "timeout_seconds": timeout, **(dsp["attrs"] if dsp is not None else {})}
        return ("SqlAssetComponent", attrs, None, list(plan.requirements),
                [f"registry component sql_asset reads the SQLAlchemy URL from `{e}_URL` when the run starts (connection_string_env_var, a name only; install the driver of its dialect) and runs the "
                 + (f"{len(stmts)} statements" if len(stmts) > 1 else "statement") + " on one connection, "
                 + ("with autocommit on, as the operator set" if plan.sql["autocommit"] else "committing once at the end, as Airflow's operator did")
                 + ("; parameters are bound as `:name` (named_parameters), from the driver's `%(name)s`" if params else ""),
                 "registry component sql_asset was run on SQLite, not your database: check it against yours"])
    if plan.resource_type == "SMTPResourceComponent" and ty == "EmailOperator":             # email_send_asset on the same smtp_resource (template_vars:)
        html = (t.get("template_files") or {}).get("html_content") or a.get("html_content")
        try:
            to, cc, bcc = RM._addrs(a.get("to")), RM._addrs(a.get("cc")), RM._addrs(a.get("bcc"))
        except RM.NoPlan:
            return None
        if TV.has_template([to, cc, bcc, a.get("files"), a.get("from_email")]):
            return None
        text = [a.get("subject"), html]
        templated = TV.has_template(text)
        if templated:
            text = tvf(tid, text)
            if text is None:
                return None
        e = P.envname(a.get("conn_id") or "smtp_default")
        attrs = {"provider": "smtp", "resource_key": plan.resource_key, "to": to, "cc": cc or None, "bcc": bcc or None, "subject": text[0], "html_body": text[1],
                 "from_addr": a.get("from_email") or "{{ env." + e + "_FROM }}", "attachment_paths": list(a.get("files") or []) or None, "template_vars": True if templated else None,
                 **(dsp["attrs"] if dsp is not None else {})}           # 0.10.228: partition fields, so in a ds-partitioned DAG `{ds}` is the partition's day
        return ("EmailSendAssetComponent", attrs, (plan.resource_key, plan.resource_type, plan.attrs, list(plan.conn_env)), list(plan.requirements),
                [f"registry resource smtp_resource: {c}" for c in plan.caveats] + ["registry component email_send_asset sends through that smtp_resource" + ("" if a.get("from_email") else f"; the sender is `{e}_FROM`, read when the YAML loads")
                                                                                   + "; it was run against a local SMTP stand-in, not your mail server",
                                                                                   "Airflow's EmailOperator sends html_content only, so the component has `html_body` and no `body` (0.10.229); smtp_resource "
                                                                                   "still adds an empty text/plain part beside the HTML (multipart/alternative), where Airflow sent the HTML part alone"])
    if plan.resource_type == "SparkSubmitResourceComponent" and ty == "SparkSubmitOperator":   # spark_submit_asset; it has no template_vars
        if a.get("proxy_user") and (a.get("principal") or a.get("keytab")):    # the component refuses this pair when it loads (spark-submit rejects it); the step passes them as Airflow did
            return None
        e = P.envname(a.get("conn_id") or "spark_default")
        lst = lambda v: [x.strip() for x in v.split(",") if x.strip()] if isinstance(v, str) else (list(v) if v else None)
        attrs = {"application": a["application"], "master_env_var": f"{e}_MASTER", "deploy_mode": a.get("deploy_mode"), "class_name": a.get("java_class"), "name": a.get("name"),
                 "conf": {str(k): str(v) for k, v in a["conf"].items()} if a.get("conf") else None,
                 **{k: lst(a.get(k)) for k in ("packages", "exclude_packages", "repositories", "jars", "py_files", "files", "archives")},
                 "driver_memory": a.get("driver_memory"), "executor_memory": a.get("executor_memory"), "num_executors": a.get("num_executors"), "executor_cores": a.get("executor_cores"),
                 "total_executor_cores": a.get("total_executor_cores"), "queue": a.get("queue"), "driver_class_path": a.get("driver_class_path"), "properties_file": a.get("properties_file"),
                 "keytab": a.get("keytab") or None, "principal": a.get("principal") or None, "proxy_user": a.get("proxy_user") or None, "verbose": True if a.get("verbose") else None,
                 "application_args": [str(x) for x in a["application_args"]] if a.get("application_args") else None,
                 "env": {str(k): str(v) for k, v in a["env_vars"].items()} if a.get("env_vars") else None,
                 "spark_submit_binary": a.get("spark_binary") or None, "timeout_seconds": timeout}
        tv_keys = ("application", "application_args", "conf", "env", "name")    # 0.10.228: the fields spark_submit_asset's template_vars renders
        if TV.has_template({k: v for k, v in attrs.items() if k not in tv_keys}):
            return None
        templated = TV.has_template([attrs[k] for k in tv_keys])
        if templated:
            done = tvf(tid, {k: attrs[k] for k in tv_keys})
            if done is None:
                return None
            attrs.update(done)
        attrs.update(template_vars=True if templated else None, **(dsp["attrs"] if dsp is not None else {}))
        return ("SparkSubmitAssetComponent", attrs, None, [],
                [f"registry component spark_submit_asset runs spark-submit with the master from `{e}_MASTER` (it fails when that variable is unset; Airflow took the master from the connection) "
                 "and decides by the exit code (no polling of a cluster driver)",
                 "registry component spark_submit_asset was run against a fake spark-submit (the command line it builds was checked), not a cluster: check it against yours"])
    if plan.resource_type == "SQLUrlResourceComponent" and ty == "HiveOperator":           # hive_query_asset: HiveServer2; it has no template_vars
        hql = (t.get("template_files") or {}).get("hql") or a.get("hql")
        if not isinstance(hql, str) or TV.has_template(a.get("schema")) or a.get("schema") not in (None, "", "default") and not isinstance(a.get("schema"), str):
            return None
        templated = TV.has_template(hql)                           # 0.10.228: hive_query_asset's template_vars renders the HQL before Hive's own ${...}
        if templated:
            hql = tvf(tid, hql)
            if hql is None:
                return None
        e = P.envname(a.get("hive_cli_conn_id") or "hive_cli_default")
        attrs = {"host": "{{ env." + e + "_HOST }}", "database": a.get("schema") or "default", "hql": hql, "timeout_seconds": timeout, "template_vars": True if templated else None,
                 **(dsp["attrs"] if dsp is not None else {})}
        return ("HiveQueryAssetComponent", attrs, None, ["pyhive[hive_pure_sasl]"],
                [f"registry component hive_query_asset runs the HQL on HiveServer2 at `{e}_HOST` (read when the YAML loads; port 10000, auth NONE: set `port`, `auth`, `username` and "
                 "`password_env_var` in the component for a secured server), one statement at a time; HiveOperator ran the Hive CLI on the worker, so hive-site.xml defaults and CLI queue settings are not applied",
                 "registry component hive_query_asset was run against a fake HiveServer2 cursor, not a cluster: check it against yours"])
    return None


PY_FALLBACK_ASK: dict[str, set[str]] = {}     # dag id -> the tasks whose refusal is their own (a Python step for them would let the rest be components)


def component_files(dag: dict[str, Any], summary: dict[str, Any], pkg: str, code: str | None = None) -> tuple[dict[str, str], dict[str, Any]] | None:
    """The DAG as registry components, with the tasks that have no component form kept as plain Python steps (their asset lifted from the Python output `code`)
    when only those tasks block; None when the DAG as a whole stays Python (COMPONENT_REFUSALS says why)."""
    dag_id_ = dag["dag_id"]
    force: dict[str, str] = {}
    real_ = {t_["task_id"] for t_ in dag["tasks"] if t_["type"] not in ELIDED}
    first = None
    for _ in range(len(dag["tasks"]) + 1):
        COMPONENT_REFUSALS.pop(dag_id_, None)
        PY_FALLBACK_ASK.pop(dag_id_, None)
        try:
            out = _component_files(dag, summary, pkg, code, dict(force))
        except TemplateLeak as e:                                  # never write a document Dagster would render at load time: the DAG stays Python
            COMPONENT_REFUSALS[dag_id_] = str(e)
            return None
        if out is not None:
            return out
        why = COMPONENT_REFUSALS.get(dag_id_, "")
        first = first or why
        ask = PY_FALLBACK_ASK.pop(dag_id_, set())
        if not code or not ask or ask & set(force) or not all(py_step_source(code, dag_id_, t_, {}, []) for t_ in ask) or real_ <= set(force) | ask:
            if force:                                              # a partial attempt failed: say the first reason (the one the user can act on)
                COMPONENT_REFUSALS[dag_id_] = first + (f" (a Python step for {sorted(set(force) | ask)} did not make the rest components: {why})" if why != first else "")
            return None
        force.update({t_: why for t_ in ask})
    return None


def py_step_source(code: str, dag_id: str, tid: str, aname: dict[str, str], ups: list[str]) -> tuple[str, list[str], list[str]] | None:
    """The Python-output asset of one Airflow task, re-keyed for the components output: (source, helper statements it uses, resource keys), or None when it cannot stand alone
    (not one plain @dg.asset, folded tasks, XCom inputs, a reference to another asset or the job)."""
    try:
        mod = ast.parse(code)
    except SyntaxError:
        return None
    assets: dict[str, ast.FunctionDef] = {}
    target = None
    top_names: dict[str, ast.stmt] = {}
    for st in mod.body:
        if isinstance(st, ast.FunctionDef):
            for dc in st.decorator_list:
                if isinstance(dc, ast.Call) and ast.unparse(dc.func) in ("dg.asset", "dg.multi_asset"):
                    assets[st.name] = st
                    kw = {k.arg: k.value for k in dc.keywords}
                    try:
                        key = ast.literal_eval(kw["key"]) if "key" in kw else None
                    except ValueError:
                        key = None
                    if ast.unparse(dc.func) == "dg.asset" and key == [dag_id, tid]:
                        target = (st, dc)
            if st.name not in assets:
                top_names[st.name] = st
        elif isinstance(st, (ast.Assign, ast.AnnAssign)):
            for tg in (st.targets if isinstance(st, ast.Assign) else [st.target]):
                if isinstance(tg, ast.Name):
                    top_names[tg.id] = st
        elif isinstance(st, ast.ClassDef):
            top_names[st.name] = st
    if target is None:
        return None
    fn, dc = target
    src = ast.get_source_segment(code, fn) or ""
    if "folded from Airflow task" in src or any(k.arg in ("ins", "outs") for k in dc.keywords) or len(fn.args.args) > 1:
        return None
    used: list[str] = []
    todo = [fn]
    while todo:
        node = todo.pop()
        for n_ in ast.walk(node):
            if isinstance(n_, ast.Name) and isinstance(n_.ctx, ast.Load):
                if n_.id in assets or n_.id.endswith(("_job", "_schedule", "_sensor")) and n_.id in top_names:
                    return None
                if n_.id in top_names and n_.id not in used:
                    used.append(n_.id)
                    todo.append(top_names[n_.id])
    helpers = list(dict.fromkeys(ast.get_source_segment(code, top_names[u]) or ast.unparse(top_names[u]) for u in reversed(used)))
    res_keys: list[str] = []
    new_kw = []
    for k in dc.keywords:
        if k.arg == "key":
            k = ast.keyword("key", ast.parse(f"dg.AssetKey({aname.get(tid, tid)!r})", mode="eval").body)
        elif k.arg == "deps":
            continue
        elif k.arg == "required_resource_keys":
            try:
                res_keys = sorted(ast.literal_eval(k.value))
            except ValueError:
                return None
        new_kw.append(k)
    if ups:
        new_kw.append(ast.keyword("deps", ast.parse("[" + ", ".join(f"dg.AssetKey({u!r})" for u in ups) + "]", mode="eval").body))
    dc.keywords = new_kw
    fn.name = "py_" + safe(aname.get(tid, tid))
    return ast.unparse(fn) + "\n", helpers, res_keys


def _component_files(dag: dict[str, Any], summary: dict[str, Any], pkg: str, py_code: str | None, force_py: dict[str, str]) -> tuple[dict[str, str], dict[str, Any]] | None:
    """The DAG as registry components, or None when some part of it has no component form (the caller then keeps the generated Python).

    Returns ({relative path: content}, summary overrides). One component per task in a `defs.yaml` (documents separated by `---`), a schedule
    component for the cron, and a module with the copied callables for Python tasks."""
    def refuse(reason: str, own_tasks: set[str] | None = None) -> None:     # why this DAG stays Python: said in the report (output_reason), not only implied
        COMPONENT_REFUSALS[dag["dag_id"]] = reason
        if own_tasks:                                     # the reason is these tasks' own: component_files may retry with them as Python steps
            PY_FALLBACK_ASK[dag["dag_id"]] = set(own_tasks)
        return None

    dag = normalise_provider_tasks(dag)
    own = {t_["task_id"] for t_ in dag["tasks"] if t_["type"] in STEP_TASKS | {"DockerOperator"} | IS.VENV}      # tasks whose Python-route caveats are replaced or carried below
    carried = [c for c in summary.get("caveats") or [] if not c.get("task") and c.get("kind") == "degraded" and str(c.get("reason", "")).startswith("catchup=")]     # DAG-level notes that hold for the components output too
    types_ = {t_["task_id"]: t_["type"] for t_ in dag["tasks"]}
    blocking = [c for c in summary.get("caveats") or [] if c.get("task") not in own and c.get("task") not in force_py and not c.get("shell_check") and c not in carried
                and not (c.get("dop") and types_.get(c.get("task")) not in PY_TASKS)]          # depends_on_past on a would-be component: decided per component below
    dop_caveat_ = {c["task"]: c["reason"] for c in summary.get("caveats") or [] if c.get("dop")}
    if summary.get("mapping") or summary.get("partitions") or summary.get("triggers") or summary.get("pools") or blocking or summary.get("snowflake_resources") \
            or (summary.get("uses_context") and summary.get("schedule_kind") not in ("cron_trigger", "cron_data_interval", "manual", None)):
        return refuse("; ".join(w_ for w_, on_ in (("mapped tasks" if any(t_.get("is_mapped") for t_ in dag["tasks"]) else "a branch, short-circuit or trigger rule (one graph asset)", summary.get("mapping")), ("partitions", summary.get("partitions")), ("dataset or asset triggers", summary.get("triggers")),
                                                        ("pools", summary.get("pools")), ("Snowflake resources", summary.get("snowflake_resources")),
                                                        (f"a task reads the run context under a {summary.get('schedule_kind')} timetable", summary.get("uses_context") and summary.get("schedule_kind") not in ("cron_trigger", "cron_data_interval", "manual", None)),
                                                        ("caveats: " + "; ".join(sorted({(c.get("task") or "DAG") + ": " + str(c.get("reason"))[:120] for c in blocking})), blocking)) if on_),
                      {c["task"] for c in blocking} if blocking and all(c.get("task") for c in blocking) and not (summary.get("mapping") or summary.get("partitions") or summary.get("triggers")
                                                                                                                   or summary.get("pools") or summary.get("snowflake_resources")
                                                                                                                   or (summary.get("uses_context") and summary.get("schedule_kind") not in ("cron_trigger", "cron_data_interval", "manual", None))) else None)
    tasks = {t["task_id"]: t for t in dag["tasks"]}
    dag_id, name = dag["dag_id"], safe(dag["dag_id"])
    if any(t["type"] not in COMPONENT_TASKS | STEP_TASKS | {"TriggerDagRunOperator"} | IS.VENV or t.get("is_mapped") or t["trigger_rule"] != "all_success" or t["outlets"] or t["inlets"] or t.get("sla_s")
           or t.get("is_setup") or t.get("is_teardown") or t.get("callback_fns") or t.get("callbacks") or t.get("pool")
           or (t.get("sensor") or {}).get("soft_fail")
           for t in tasks.values() if t["task_id"] not in force_py):
        bad_ = next(t for t in tasks.values() if t["task_id"] not in force_py and (t["type"] not in COMPONENT_TASKS | STEP_TASKS | {"TriggerDagRunOperator"} | IS.VENV or t.get("is_mapped") or t["trigger_rule"] != "all_success" or t["outlets"] or t["inlets"] or t.get("sla_s")
                    or t.get("is_setup") or t.get("is_teardown") or t.get("callback_fns") or t.get("callbacks") or t.get("pool") or (t.get("sensor") or {}).get("soft_fail")))
        return refuse(bad_["task_id"] + ": " + ", ".join(w_ for w_, on_ in ((f"no component form for {bad_['type']}", bad_["type"] not in COMPONENT_TASKS | STEP_TASKS | {"TriggerDagRunOperator"}), ("mapped", bad_.get("is_mapped")),
                      (f"trigger_rule={bad_['trigger_rule']}", bad_["trigger_rule"] != "all_success"), ("outlets", bad_["outlets"]), ("inlets", bad_["inlets"]), ("sla", bad_.get("sla_s")),
                      ("setup/teardown", bad_.get("is_setup") or bad_.get("is_teardown")), ("callbacks", bad_.get("callback_fns") or bad_.get("callbacks")), (f"pool={bad_.get('pool')}", bad_.get("pool")),
                      ("soft_fail sensor", (bad_.get("sensor") or {}).get("soft_fail"))) if on_),
                      {bad_["task_id"]} if not (bad_.get("is_mapped") or bad_["trigger_rule"] != "all_success" or bad_["outlets"] or bad_["inlets"] or bad_.get("is_setup") or bad_.get("is_teardown")
                                                or bad_.get("pool")) else None)
    real = [t for t in tasks.values() if t["type"] not in ELIDED]
    if not real:
        return refuse('no task to convert (every task is elided)')
    def whole_value_refs_(t_: dict[str, Any]) -> bool:      # a virtualenv task whose XCom arguments are upstream tasks' whole return values: pipes_python_asset passes them as inputs
        vals_ = list(t_.get("op_args") or []) + list((t_.get("op_kwargs") or {}).values())
        refs_ = [v_ for v_ in vals_ if isinstance(v_, dict) and "xcom_from" in v_]
        return (t_["type"] in IS.VENV and t_["task_id"] not in force_py and not xcom_refs(t_["template_fields"])
                and all(set(v_) == {"xcom_from", "key"} and v_["key"] == "return_value" and v_["xcom_from"] in t_["upstream"]
                        and tasks.get(v_["xcom_from"], {}).get("type") in IS.VENV | {"PythonOperator", "_PythonDecoratedOperator"} and v_["xcom_from"] not in force_py for v_ in refs_))
    consumed = {x for t in real if not whole_value_refs_(t) for x in xcom_refs(t.get("op_args")) | xcom_refs(t.get("op_kwargs")) | xcom_refs(t["template_fields"])}
    if consumed:
        return refuse('a task passes an XCom value to another task (component documents do not carry XComs)')
    aname = {t["task_id"]: safe(f"{dag_id}__{t['task_id']}") for t in real}

    def eff_up(tid: str) -> list[str]:
        out: list[str] = []
        for u in tasks[tid]["upstream"]:
            out += eff_up(u) if tasks[u]["type"] in ELIDED else [u]
        return list(dict.fromkeys(out))

    def eff_down(tid: str) -> list[str]:
        out: list[str] = []
        for t_ in real:
            if tid in eff_up(t_["task_id"]):
                out.append(t_["task_id"])
        return out

    fold_file_: tuple[str, str] | None = None
    fold, fold_why = DF.plan(dag, {t_["task_id"]: t_ for t_ in real if t_["task_id"] not in force_py}, eff_up, eff_down)   # dbt_fold.py: a chain of dbt shell tasks as one DbtProjectComponent
    fold_members = set(fold["members"]) if fold else set()

    def up_keys(tid: str) -> list[str]:
        return list(dict.fromkeys(k_ for u in eff_up(tid) for k_ in (fold["leaf_keys"] if u in fold_members else [aname[u]])))

    def sel_keys() -> list[str]:
        return list(dict.fromkeys(k_ for t_ in real for k_ in (fold["keys"] if t_["task_id"] in fold_members else [aname[t_["task_id"]]])))

    dsp, dsp_why = ds_partition_plan(dag, summary)                  # `{{ ds }}` as a daily partition key, when that is exact for this DAG
    if fold and dsp is not None:                                     # the dbt project's assets are not partitioned, and one job cannot mix them with daily partitions: the per-model assets win
        dsp, dsp_why = None, "the dbt tasks are one DbtProjectComponent, whose assets are not partitioned"
    comp_tasks: list[str] = []                                       # tasks written as registry components
    py_tasks: dict[str, str] = {}                                    # tasks written as Python steps -> why (no component form, or the component cannot express it)
    docs: list[str] = []
    callables: list[str] = ["from ..runtime import *  # noqa: F401,F403", ""]
    support: dict[str, int] = {}
    reg_res: dict[str, tuple[str, dict[str, Any]]] = {}
    reg_env: dict[str, set[str]] = {}                               # resource key -> the environment variables its settings and calls read (names only)
    step_fns: list[str] = []
    step_caveats: list[dict[str, Any]] = []
    step_reqs: set[str] = set()
    step_resources: set[str] = set()
    step_conns: dict[str, str] = {}
    soda_done: dict[str, str] = {}                                  # task id -> the note of a `soda scan` that became SodaCheckComponent
    uses_os = False

    def doc(typ: str, attrs: dict[str, Any], t: dict[str, Any] | None = None) -> None:
        if t is not None:
            comp_tasks.append(t["task_id"])
            if t["task_id"] in dop_caveat_:
                if dsp is not None and typ in DOP_COMPONENTS:
                    attrs["depends_on_past"] = True
                    dop_comp_.append(t["task_id"])
                else:
                    dop_refused_.add(t["task_id"])
        for field, val in component_meta_attrs(typ, dag, t).items():
            attrs.setdefault(field, val)
        text_ = f"type: dagster_community_components.{typ}\nattributes:\n" + "\n".join(f"  {k}: {json.dumps(_loader_safe(v))}" for k, v in attrs.items() if v is not None)
        leaks_ = TV.yaml_jinja_leaks(text_)
        if leaks_:                                         # Dagster renders `{{ }}` when the YAML loads: an Airflow template that reached a document would silently become ''
            raise TemplateLeak(f"{dag['dag_id']}.{t['task_id'] if t else typ}: generated component YAML still holds {leaks_[:3]} (Dagster would render it at load time)")
        docs.append(text_)
        stale_.update(f"{typ}.{k}" for k, v in attrs.items() if v is not None and k in RM.SNAPSHOT_STALE_227.get(typ, ()))

    stale_: set[str] = set()                                          # fields 0.10.227's library_snapshot.json does not list (dg's YAML schema check rejects them)
    dop_comp_: list[str] = []                                         # components written with depends_on_past: true
    uv_scripts_: dict[str, str] = {}                                  # pipes_python_asset scripts, by path relative to the package
    dop_refused_: set[str] = set()                                    # depends_on_past tasks no component here can carry: Python steps
    tv_allowed = TV.allowed_names(summary.get("schedule"), summary.get("schedule_kind"), dsp is not None and dsp.get("period") != "hour")     # an hourly partition window is the run's whole interval: every date name
    tv_used: dict[str, set[str]] = {}                               # task id -> Airflow names written as template_vars tokens

    def tv(tid_: str, value: Any) -> Any:
        """`value` with its Airflow templates as template_vars tokens, or None when some template has no exact token here."""
        out_ = TV.rewrite(value, tv_allowed)
        if out_ is None:
            return None
        tv_used.setdefault(tid_, set()).update(out_[1])
        return out_[0]

    for t in real:
        tid, ty, tf = t["task_id"], t["type"], t["template_fields"]
        a = t.get("args") or {}
        attrs: dict[str, Any] = {"asset_name": aname[tid], "group_name": name}
        ups = up_keys(tid)
        if tid in fold_members:                            # dbt_fold.py: written once, as defs/<dag>_dbt/defs.yaml (the dbt project's own assets)
            comp_tasks.append(tid)
            if tid == fold["first"]:
                fold_file_ = (f"defs/{name}_dbt/defs.yaml", DF.component_doc(fold, dag_id, [k_ for k_ in ups], DBT_DIR))
                step_caveats.append({"task": tid, "kind": "degraded", "reason": DF.caveat(fold, DBT_DIR)})
            continue
        if tid in force_py:                                # no component form for this task alone: its Python-output asset, re-keyed, in defs/<dag>/<dag>_steps.py
            lifted = py_step_source(py_code or "", dag_id, tid, aname, ups)
            if lifted is None:
                return refuse(f"{tid}: {force_py[tid]} (and its Python asset cannot stand alone)")
            src_, helpers_, keys_ = lifted
            for h_ in helpers_:
                if h_ not in step_fns:
                    step_fns.insert(0, h_ + "\n")
            step_fns.append(src_)
            for k_ in keys_:
                if k_ in (summary.get("registry_resources") or []) and k_ in REG_RESOURCES:
                    reg_res[k_] = REG_RESOURCES[k_]
                    reg_env.setdefault(k_, set()).update((summary.get("registry_resource_env") or {}).get(k_, []))
                elif k_ in (summary.get("provider_connections") or {}):
                    step_conns[k_] = summary["provider_connections"][k_]
                else:
                    step_resources.add(k_)
            py_tasks[tid] = force_py[tid].split(': ', 1)[-1] if force_py[tid].startswith(tid + ': ') else force_py[tid]
            step_caveats.append({"task": tid, "kind": "degraded", "reason": f"components output: `{tid}` is a plain Python step in defs/{name}/{name}_steps.py (the rest of the DAG is components) because {py_tasks[tid]}"})
            step_caveats += [c for c in summary.get("caveats") or [] if c.get("task") == tid]
            continue
        if ups:
            attrs["deps"] = ups
        if t["retries"]:
            attrs["retry_policy_max_retries"] = int(t["retries"])
            attrs["retry_policy_delay_seconds"] = retry_delay_s(t)
            attrs["retry_policy_backoff"] = "exponential" if t.get("retry_exponential_backoff") else "linear"
        container, container_why = None, None                      # a container to completion is a job: an asset component when the component can carry every argument, else the plain-Python shim
        if ty in CONTAINER_COMPONENTS:
            comp_, build_, req_ = CONTAINER_COMPONENTS[ty]
            try:
                container = build_(t, P._a(t))
            except RM.NoPlan as e:
                container_why = str(e)
        dbt_plan = RM.dbt_shell_plan(t, lambda v: expr(v, {}, None))[0] if ty == "BashOperator" else None     # `dbt <command> ...` in a shell command: dbt_command_resource inside a step (a line that is not parsed stays the shell component)
        soda_plan, soda_why, soda_read, soda_reqs = RM.soda_shell_plan(t, aname[tid], _local_roots(dag.get("file") or [])) if ty == "BashOperator" and dbt_plan is None else (None, None, [], [])
        if soda_plan is None:
            step_caveats += shell_task_caveats(t)                  # variables read but never set, programs the runtime may not have
        if soda_plan is not None:                                  # `soda scan ...`: the registry SodaCheckComponent (blocking asset checks) on a gate asset
            if not _plain(soda_plan):
                return refuse(f"{tid}: the soda scan command is templated", {tid})
            doc("SodaCheckComponent", soda_plan, t)
            step_fns.append(f"@dg.asset(key=dg.AssetKey({aname[tid]!r}), group_name={name!r}, deps=[{', '.join(f'dg.AssetKey({u!r})' for u in ups)}], kinds={{'soda'}}, " + "".join(x_ + ", " for x_ in asset_meta_kwargs(dag, t) if not x_.startswith("description=")) +
                            f"description={('Gate asset of the Airflow task ' + tid + ' (soda scan): it has no data product of its own; the SodaCheckComponent checks of the same key are blocking, so the assets after it run only when they pass.')!r})\n"
                            f"def {safe(aname[tid])}(context: dg.AssetExecutionContext):\n    return None\n")
            step_reqs.update(soda_reqs)
            soda_done[tid] = SODA_COMPONENT_NOTE.format(key=aname[tid], files=", ".join(Path(f_).name for f_ in soda_read))
            step_caveats.append({"task": tid, "kind": "degraded", "reason": "registry component soda_check: " + RM.SODA_CAV.format(key=aname[tid])})
            step_caveats.append({"task": tid, "kind": "degraded", "reason": "registry component soda_check was run with real soda-core 3.5.6 on DuckDB, and the same DAG on real Airflow 2.10, not against your warehouse: check it against yours"})
        elif ty == "BashOperator" and dbt_plan is None:
            cmd = (t.get("template_files") or {}).get("bash_command") or tf.get("bash_command")
            env, cwd = tf.get("env"), tf.get("cwd")
            vars_ = sorted({(mm.group(1) or "").strip() if mm.group(0).startswith("{{") else mm.group(0) for mm in _JINJA_ANY.finditer(cmd)}) if isinstance(cmd, str) else []
            if dsp is not None and isinstance(cmd, str) and vars_ == [dsp["var"]] and "{partition_key}" not in cmd and _plain([env, cwd]) and (env is None or isinstance(env, dict)):
                # `{{ ds }}` (or `{{ ds_nodash }}`) is this DAG's daily partition key: the component substitutes `{partition_key}` into the command
                attrs.update(command=re.sub(r"\{\{\s*" + dsp["var"] + r"\s*\}\}", "{partition_key}", cmd), env_vars=env or None, cwd=cwd, skip_on_exit_code=99,
                             timeout_seconds=int(t["execution_timeout_s"]) if t.get("execution_timeout_s") else None, **dsp["attrs"])
                doc("ShellCommandAssetComponent", attrs, t)
                continue
            tv_shell = tv(tid, [cmd, env, cwd]) if isinstance(cmd, str) and not _plain([cmd, env, cwd]) and (env is None or isinstance(env, dict)) else None
            if tv_shell is not None:                               # 0.10.227 template_vars: `{{ ds }}` written `{ds}`, substituted by the component when the run starts
                attrs.update(command=tv_shell[0], env_vars=tv_shell[1] or None, cwd=tv_shell[2], template_vars=True, skip_on_exit_code=99,
                             timeout_seconds=int(t["execution_timeout_s"]) if t.get("execution_timeout_s") else None, **(dsp["attrs"] if dsp is not None else {}))
                doc("ShellCommandAssetComponent", attrs, t)
                continue
            if isinstance(cmd, str) and not _plain([cmd, env, cwd]) and (env is None or isinstance(env, dict)) and _plain([env, cwd]):      # a templated command: a step that renders it with the run's Airflow context
                py_tasks[tid] = (f"the command uses the Airflow template value(s) {', '.join(vars_)}; ShellCommandAssetComponent's template_vars (0.10.227) has a token only for "
                                 + ", ".join(sorted(tv_allowed)) + " in this DAG" + (f" (ds is not a partition key here: {dsp_why})" if dsp is None else " (the DAG's daily partition gives the day only)"))
                params_ = {**(summary.get("dag_params") or {}), **(t.get("params") or {})}
                step_fns.append(f"@dg.asset(key=dg.AssetKey({aname[tid]!r}), group_name={name!r}, deps=[{', '.join(f'dg.AssetKey({u!r})' for u in ups)}], kinds={{'bash'}}, "
                                + (f"retry_policy=dg.RetryPolicy(max_retries={int(t['retries'])}, delay={retry_delay_s(t)!r}), " if t["retries"] else "")
                                + f"description={('Airflow task ' + tid + ': a shell command rendered with the run context (the ShellCommandAssetComponent takes plain text)')!r})\n"
                                f"def {safe(aname[tid])}(context: dg.AssetExecutionContext):\n"
                                f"    ctx = af_context(context, {dag_id!r}, {tid!r}, {params_!r}, {{}})\n"
                                f"    return run_shell(context, render(ctx, {cmd!r}), env={env!r}, cwd={cwd!r}, timeout={t.get('execution_timeout_s')!r}{', xcom_json=True' if AF_MAJOR >= 3 else ''})\n")
                continue
            if not isinstance(cmd, str) or not _plain([cmd, env, cwd]) or (env is not None and not isinstance(env, dict)):
                return refuse(f"{tid}: the shell command, env or cwd is templated or not plain text", {tid})
            attrs.update(command=cmd, env_vars=env or None, cwd=cwd, skip_on_exit_code=99, timeout_seconds=int(t["execution_timeout_s"]) if t.get("execution_timeout_s") else None,
                         **(dsp["attrs"] if dsp is not None and "{partition_key}" not in cmd else {}))       # in a ds-partitioned DAG a plain command shares the partitions (one partition per run)
            doc("ShellCommandAssetComponent", attrs, t)
        elif ty in IS.VENV:                                     # 0.10.232 pipes_python_asset: the function in its own uv environment, through Pipes
            st_ = _try_standalone(t)
            if st_ is None or st_[2] or not IS.uv_candidate(t):
                return refuse(f"{tid}: a virtualenv task whose function " + (st_[2] if st_ and st_[2] else "cannot run as a standalone script with uv") + " (pipes_python_asset needs one that can)", {tid})
            spec_: dict[str, Any] = {"args": [], "kwargs": {}}
            ins_: list[str] = []

            def argv_(v_: Any) -> dict[str, Any] | None:
                if isinstance(v_, dict) and set(v_) == {"xcom_from", "key"} and v_["key"] == "return_value" and v_["xcom_from"] in aname and v_["xcom_from"] in t["upstream"] and v_["xcom_from"] not in fold_members:
                    k_ = aname[v_["xcom_from"]]
                    if k_ not in ins_:
                        ins_.append(k_)
                    return {"input": k_}
                return {"literal": v_} if _plain([v_]) else None
            for v_ in t.get("op_args") or []:
                spec_["args"].append(argv_(v_))
            for k_, v_ in (t.get("op_kwargs") or {}).items():
                spec_["kwargs"][k_] = argv_(v_)
            if None in spec_["args"] or None in spec_["kwargs"].values():
                return refuse(f"{tid}: an argument is neither a literal nor an upstream task's whole return value", {tid})
            pl_ = IS.plan(t, tid, dag_id, st_[0], st_[1], _STANDALONE_META.get(tid, {}), uv=True)
            script_rel_ = f"uv_scripts/{name}__{safe(tid)}.py"
            uv_scripts_[script_rel_] = IS.component_script(t, tid, dag_id, st_[0], st_[1])
            attrs.update(script_path=f"../../../{script_rel_}", mode="uv", value_from_custom_message=True, timeout_seconds=int(t["execution_timeout_s"]) if t.get("execution_timeout_s") else None, requirements=pl_["spec"]["requirements"] or None, python_version=pl_["spec"]["python"],
                         index_urls=pl_["spec"]["index_urls"] or None, upstream_asset_keys=ins_ or None, extras={"af_args": spec_},
                         env_vars=pl_["spec"]["env"] or None)
            if attrs.get("deps"):
                attrs["deps"] = [d_ for d_ in attrs["deps"] if d_ not in ins_] or None
            doc("PipesPythonAssetComponent", attrs, t)
            step_caveats += [{"task": tid, "kind": "degraded", "reason": f"registry component pipes_python_asset: {c}"} for c in pl_["caveats"]]
            step_caveats.append({"task": tid, "kind": "degraded", "reason": f"registry component pipes_python_asset: `uv run --isolated --with <requirements>` builds the environment when the step runs (`uv` must be on PATH in "
                                 f"the code location); the function is copied to {script_rel_}; upstream values and the return value travel as JSON (Airflow pickled them)"
                                 + ("; at execution_timeout the step fails, but the script's process is not stopped" if t.get("execution_timeout_s") else "")})
        elif ty in PY_TASKS:
            meta: dict[str, Any] = {}
            try:
                code, sup = resolve_callable(t.get("callable"), set(), meta)
            except Defer:
                return refuse(f"{tid}: the callable could not be copied as plain code", {tid})
            if meta.get("needs_ctx") or meta.get("needs_ti") or meta.get("async") or not _plain([t.get("op_args"), t.get("op_kwargs")]):
                return refuse(f"{tid}: the callable reads the Airflow context, the task instance, is async, or its arguments are templated", {tid})
            fn = f"task_{safe(tid)}"
            for line in sup:
                support.setdefault(line, len(support))
            callables.append(re.sub(r"^def\s+\w+", f"def {fn}", code, count=1) + "\n")
            attrs.pop("asset_name")
            attrs.update(asset_key=aname[tid], callable_path=f"{pkg}.callables.{name}:{fn}", args=t.get("op_args") or None, kwargs=t.get("op_kwargs") or None,
                         timeout_seconds=None)
            doc("PythonCallableAssetComponent", attrs, t)
        elif container is not None:                               # registry component docker_container_asset / k8s_job_asset
            comp_, _, req_ = CONTAINER_COMPONENTS[ty]
            attrs.update({k: v for k, v in container[0].items() if v is not None})
            if t.get("execution_timeout_s") and ty == "KubernetesPodOperator":
                attrs["timeout_seconds"] = min(int(t["execution_timeout_s"]), attrs.get("timeout_seconds") or 10 ** 9)
            doc(comp_, attrs, t)
            step_reqs.add(req_)
            step_caveats += [{"task": tid, "kind": "degraded", "reason": f"registry component {RM.COMPONENT_IDS[comp_]}: {c}"} for c in container[1]]
            step_caveats.append({"task": tid, "kind": "degraded", "reason": f"registry component {RM.COMPONENT_IDS[comp_]} " + (
                "was run with the real execute_k8s_job (it builds the real Job) against a recording fake of the cluster calls, not a live cluster: check it against yours" if ty == "KubernetesPodOperator" else
                "was run with the real execute_docker_container and docker-py against a fake Docker Engine API, not a live daemon: check it against yours")})
        elif ty in STEP_TASKS or ty == "DockerOperator" or dbt_plan is not None:          # a service call: an asset in defs/<dag>/<dag>_steps.py that calls a resource in plain Python
            sc_ = service_component(t, dbt_plan, tv, dsp) if not (t.get("_dp_fold") or ty in P.SENSOR_TYPES) else None
            if sc_ is not None:                                    # 0.10.227: an asset component carries the call (sql_asset, email_send_asset, dbt_command_asset, spark_submit_asset, hive_query_asset)
                typ_, extra_, res_, reqs_, cavs_ = sc_
                if res_ is not None:
                    if reg_res.get(res_[0], (res_[1], res_[2])) != (res_[1], res_[2]):
                        return refuse(f"{tid}: another task of this DAG uses the resource key {res_[0]!r} with other settings", {tid})
                    reg_res[res_[0]] = (res_[1], res_[2])
                    reg_env.setdefault(res_[0], set()).update(res_[3])
                if typ_ in ("SqlAssetComponent", "EmailSendAssetComponent"):
                    attrs = {"asset_key": attrs.pop("asset_name"), **attrs}
                attrs.update({k_: v_ for k_, v_ in extra_.items() if v_ is not None})
                doc(typ_, attrs, t)
                step_reqs.update(reqs_)
                step_caveats += [{"task": tid, "kind": "degraded", "reason": c_} for c_ in cavs_]
                continue
            a_ = RM.prepare_args(t, P._a(t))
            try:
                plain_view = [P.k8s_obj(a_), P.k8s_obj(tf)] if ty == "KubernetesPodOperator" else [a_, tf]       # a Kubernetes object is recorded as its repr: the shim reads it back
                plain_view.append(t.get("template_files") or {})      # a template file (`sql="x.sql"`) holds its own Jinja: rendered in the step like an inline template
            except ValueError:
                return refuse(f"{tid}: an argument cannot be written as YAML", {tid})
            if t.get("execution_timeout_s"):
                return refuse(f"{tid}: execution_timeout (a step asset has no per-step time limit here)", {tid})
            templated_ = not _plain(plain_view)                 # templated arguments: rendered in the step with the run's Airflow context, as the Python route does
            ex_ = (lambda v: expr(v, {**(summary.get("dag_params") or {}), **(t.get("params") or {})}, "ctx")) if templated_ else (lambda v: expr(v, {}, None))
            try:
                plan, no_plan = (dbt_plan, None) if dbt_plan is not None else RM.plan_or_reason(t, ex_)
                if plan is None and (P.handler_for(t) is None or (ty in P.SENSOR_TYPES)):
                    return refuse(f"{tid}: {ty} converts only to a registry resource and its arguments need more than the resource has ({no_plan})", {tid})                                   # an operator whose only conversion is a registry resource (or a sensor), and its arguments need more than the resource has: the Python route stubs it
                if plan is not None:
                    if reg_res.get(plan.resource_key, (plan.resource_type, plan.attrs)) != (plan.resource_type, plan.attrs):
                        return refuse(f"{tid}: another task of this DAG uses the resource key {plan.resource_key!r} with other settings", {tid})                               # two tasks of one DAG want the same resource key with different settings: keep this DAG as Python
                    reg_res[plan.resource_key] = (plan.resource_type, plan.attrs)
                    reg_env.setdefault(plan.resource_key, set()).update(plan.conn_env)
                    step_reqs.update(plan.requirements)
                    step_caveats += [{"task": tid, "kind": "degraded", "reason": f"registry resource {RM.RESOURCE_TYPE_IDS[plan.resource_type]}: {c}"} for c in plan.caveats]
                    step_caveats.append({"task": tid, "kind": "degraded", "reason": f"registry resource {RM.RESOURCE_TYPE_IDS[plan.resource_type]} was run against a recording fake or a local stand-in, not a live service: check it against your environment"})
                    stmt, keys_, kind_ = plan.body, {plan.resource_key}, RM.RESOURCE_TYPE_IDS[plan.resource_type].split("_resource")[0]
                    if plan.needs_os:
                        uses_os = True
                elif ty in S3_OPS:
                    stmt, conn_ = s3_call(t, {}, None)
                    step_resources.add(conn_)
                    step_reqs.add("dagster-aws")
                    stmt = f"client = getattr(context.resources, {conn_!r})\n" + (stmt if stmt.startswith("return") else stmt)
                    keys_, kind_ = {conn_}, "s3"
                else:
                    if P.handler_for(t).check(t)[0]:
                        return refuse(f"{tid}: the {ty} call has caveats ({P.handler_for(t).check(t)[0]})", {tid})
                    pv = P.handler_for(t).build(t, ex_)
                    if pv.conn:
                        step_conns[pv.conn] = pv.kind
                    step_reqs.update(P.REQUIREMENTS.get(pv.kind, []))
                    stmt, keys_, kind_ = pv.stmt, ({pv.conn} if pv.resource else set()), pv.kinds_tag
                    step_caveats += [c for c in summary.get("caveats") or [] if c.get("task") == tid]
                    if container_why:                             # an operator with a registry component, but not for these arguments
                        step_caveats.append({"task": tid, "kind": "degraded", "reason": f"registry component {RM.COMPONENT_IDS[CONTAINER_COMPONENTS[ty][0]]} not used for this task: {container_why}; the plain-Python call in resources.py / runtime.py carries it"})
                    if no_plan:                                   # the operator has a registry resource, but not for these arguments: the plain-Python shim carries the call, and the report says why
                        step_caveats.append({"task": tid, "kind": "degraded", "reason": f"registry resource not used for this task: {no_plan}; the plain-Python call in resources.py / runtime.py carries it"})
            except Defer:
                return refuse(f"{tid}: the {ty} arguments could not be converted", {tid})
            stmt = stmt[len("return "):] if stmt.startswith("return ") else stmt
            py_tasks[tid] = step_reason(t, kind_, dbt_plan is not None, templated_)
            if t.get("_dp_fold"):
                folded = dp_fold_body(t, stmt, ex_)
                if folded is None:
                    return refuse(f"{tid}: the Dataproc lifecycle could not be folded into one step", {tid})
                stmt = folded[0]
                step_caveats += [{"task": tid, "kind": "degraded", "reason": c} for c in dict.fromkeys(folded[1])]
                step_caveats.append({"task": tid, "kind": "degraded", "reason": "Dataproc cluster lifecycle collapsed into this step: the cluster is created before the job and deleted after it (`ephemeral_cluster` for one job, a `finally` for several); the create/delete tasks "
                                     + ", ".join(f"`{x['task_id']}`" for x in (t["_dp_fold"].get(k) for k in ("create", "delete")) if x) + " are not separate assets"})
            if templated_:                                     # before the Dataproc create / try / finally wrapper, which renders the cluster name too
                stmt = f"ctx = af_context(context, {dag_id!r}, {tid!r}, {({**(summary.get('dag_params') or {}), **(t.get('params') or {})})!r}, {{}})\n" + stmt
            retry = ""
            if t["retries"]:
                retry = (f", retry_policy=dg.RetryPolicy(max_retries={int(t['retries'])}, delay={retry_delay_s(t)}, "
                         f"backoff=dg.Backoff.{'EXPONENTIAL' if t.get('retry_exponential_backoff') else 'LINEAR'})")
            step_fns.append(f"@dg.asset(key=dg.AssetKey({aname[tid]!r}), group_name={name!r}, deps=[{', '.join(f'dg.AssetKey({u!r})' for u in ups)}], "
                            f"required_resource_keys={('{' + ', '.join(repr(k) for k in sorted(keys_)) + '}') if keys_ else 'set()'}, kinds={{{', '.join(repr(k_) for k_ in DI.kinds_for(str(t.get("orig_type") or ty), {kind_}))}}}{retry}" + "".join(", " + x_ for x_ in asset_meta_kwargs(dag, t)) + ")\n"
                            f"def {safe(aname[tid])}(context: dg.AssetExecutionContext):\n" + "".join(f"    {ln}\n" for ln in stmt.split("\n")) + "    return None\n")
            if DI.is_sql_check(str(t.get("orig_type") or ty)):          # dagster_idioms.py: the SQL check also reports an asset check result (the step still fails the run on a failed check)
                _head, _sep, _rest = step_fns[-1].partition(")\ndef ")
                _fn, _sep2, _body = _rest.partition(":\n")
                _body = _body[: -len("    return None\n")]
                step_fns[-1] = (_head + ", " + DI.check_spec_expr(aname[tid], str(t.get("orig_type") or ty)) + ")\ndef " + _fn + ":\n"
                                + DI.check_wrap(_body.rstrip("\n"), str(t.get("orig_type") or ty)) + "\n")
        elif ty == "TriggerDagRunOperator":                      # trigger_job_asset: launches the converted target DAG's job through the project's definitions
            tgt = a.get("trigger_dag_id")
            extra_ = sorted(k for k in a if k not in ("trigger_dag_id", "wait_for_completion", "poke_interval", "conf", "task_id") and a.get(k) not in (None, False, [], {}))
            conf_ = a.get("conf")
            conf_tv = tv(tid, conf_) if isinstance(conf_, dict) and not _plain(conf_) and not ({"xcom_from", "repr", "seconds", "datetime", "object_storage_path", "group_arg"} & set(conf_)) else None
            if conf_tv is not None:                                 # 0.10.227 template_vars: the conf's `{{ ds }}` written `{ds}`, rendered into the run tags when the step runs
                conf_ = conf_tv
            why_ = (f"the target {tgt!r} is not a DAG of this conversion" if not isinstance(tgt, str) or not _plain(tgt) or tgt not in ALL_DAG_IDS else
                    f"the target {tgt!r} has no schedule, so it has no job of that name" if tgt not in SCHEDULED_DAGS else
                    "the target is partitioned (--catchup partitions) and the component takes one fixed partition key" if CATCHUP == "partitions" else
                    f"the arguments {extra_} are not carried by the component" if extra_ else
                    "conf is not a plain mapping, or its templates have no exact template_vars token (" + ", ".join(TV.names_in(a.get("conf"))[:4]) + ")" if conf_ is not None and (not isinstance(conf_, dict) or not _plain(conf_)) else
                    f"{pkg}/definitions.py does not exist (create the project with `create-dagster project`, or pass --scaffold)" if PKG_DIR[0] is None or not (PKG_DIR[0] / "definitions.py").exists() else "")
            tgt_part_ = isinstance(tgt, str) and tgt in TRIGGER_TARGETS and _partitioned_trigger_sources(tgt)      # the target keeps its daily partitions: start the same day's partition
            if not why_ and tgt_part_ and dsp is None:
                why_ = f"the target {tgt!r} is daily-partitioned and this DAG has no daily partition to pass on ({dsp_why})"
            if why_:
                return refuse(f"{tid}: TriggerDagRunOperator as trigger_job_asset: {why_}", {tid})
            attrs.pop("asset_name")
            attrs.update(asset_key=aname[tid], definitions_module=f"{pkg}.definitions:defs", job_name=safe(tgt), wait=bool(a.get("wait_for_completion")),
                         tags={"airflow/conf": json.dumps(conf_)} if conf_ else None, template_vars=True if conf_tv is not None or tgt_part_ else None,
                         partition_key="{ds}" if tgt_part_ else None,
                         **(dsp["attrs"] if dsp is not None else {}))     # 0.10.228: partition fields, so the conf's `{ds}` is the partition's day
            doc("TriggerJobAssetComponent", attrs, t)
            step_caveats.append({"task": tid, "kind": "degraded", "reason": f"registry component trigger_job_asset starts the job `{safe(tgt)}` of the converted DAG `{tgt}` from `{pkg}.definitions:defs` (the step loads the code location's definitions)"
                                 + ("; it waits for that run and fails if it fails, as wait_for_completion=True" if a.get("wait_for_completion") else "; it creates the run and returns, as wait_for_completion=False")
                                 + (f". The target is daily-partitioned, so the triggered run is the partition of this run's own day ({{ds}}); Airflow 2 gave a triggered run the trigger time as its "
                                    "logical date (today, a day still in progress), so a target that filters on ds now reads the finished day this run covered" if tgt_part_ else
                                    ". The triggered run has no Airflow dates as tags, so its ds is the time it starts, as for Airflow's manual run")})
        elif ty in ("BashSensor", "TimeSensor"):                 # wait_until_asset
            sn = t.get("sensor") or {}
            attrs.update(poll_seconds=sn.get("poke_interval"), timeout_seconds=sn.get("timeout"))
            if ty == "BashSensor":
                cmd = (t.get("template_fields") or {}).get("bash_command")
                if not isinstance(cmd, str) or not _plain(cmd) or (t.get("template_fields") or {}).get("env") or (a.get("retry_exit_code") is None):
                    return refuse(f"{tid}: BashSensor with a templated command, env, or no retry_exit_code (the component fails on any non-zero exit)", {tid})                                  # without retry_exit_code Airflow keeps polling on any failure; the component fails at once
                attrs.update(condition="shell_exit_zero", command=cmd, retry_exit_code=a["retry_exit_code"])
            else:
                import datetime as _d
                import zoneinfo
                tzn = summary.get("timezone") or "UTC"
                if not sn.get("target_datetime") or sn.get("target_clock"):
                    return refuse(f"{tid}: TimeSensor target computed from the clock at parse time", {tid})                                  # a target computed from the clock at parse time is not a time of day
                at = _d.datetime.fromisoformat(sn["target_datetime"]).astimezone(zoneinfo.ZoneInfo(tzn)).time()
                if at.second or at.microsecond:
                    return refuse(f"{tid}: TimeSensor target has seconds (time_of_day has minute precision)", {tid})                                  # time_of_day has minute precision
                attrs.update(condition="time_of_day", time_of_day=at.strftime("%H:%M"), timezone=tzn)
            doc("WaitUntilAssetComponent", attrs, t)
        else:
            return refuse(f"{tid}: no component form for {ty}", {tid})
    job_tags_ = {**({"airflow/dag_id": dag_id} if summary.get("max_active_runs") else {}), **({"dagster/max_runtime": str(summary["run_timeout_s"])} if summary.get("run_timeout_s") else {})}
    ctx_py_ = bool(summary.get("uses_context")) and dsp is None and any("af_context(" in f_ for f_ in step_fns)    # a Python step renders Airflow templates: it needs Airflow's dates as run tags (template_vars components read the schedule tick)
    if dop_refused_:
        return refuse("; ".join(f"{t_}: {dop_caveat_[t_]}" for t_ in sorted(dop_refused_)) + (" (depends_on_past needs a time-partitioned DAG and a component that carries it: sql, shell, dbt command, spark-submit, Hive, email, trigger, SSH or task chain)"), dop_refused_)
    if dop_comp_:
        step_caveats.append({"task": dop_comp_[0], "kind": "degraded", "reason": "components output: depends_on_past is `depends_on_past: true` on " + ", ".join(sorted(dop_comp_))
                             + ": each asset depends on its own previous partition, and a partition fails before doing any work when the previous one is not materialized (Airflow waits instead). "
                             "Airflow lets the first run after a deploy go ahead; here the first scheduled partition fails until the partition before it is materialized or reported "
                             "(asset page, Report materialization), unless it is the definition's first partition"})
    interval_tags_ = ({"template_vars/interval_cron": summary["schedule"], "template_vars/interval_timezone": summary.get("timezone") or "UTC"}
                      if tv_used and dsp is None and summary.get("schedule") and summary.get("schedule_kind") == "cron_data_interval" else {})     # 0.10.232: the run reads Airflow 2's data interval
    if tv_used:                                                      # what the template_vars tokens mean for this DAG's runs, said once
        names_ = set().union(*tv_used.values())
        step_caveats.append({"task": next(t_ for t_ in tasks if t_ in tv_used), "kind": "degraded", "reason": (
            TV.unpartitioned_caveat(names_, summary.get("schedule"), summary.get("schedule_kind"), bool(interval_tags_)) if dsp is None else
            "components output: " + ", ".join(f"`{{{{ {n_} }}}}`" for n_ in sorted(names_)) + " are written as `template_vars: true` tokens (`{name}`); each run is one " + ("hourly" if dsp.get("period") == "hour" else "daily") + " partition, "
            "so they are read from the partition's window, as Airflow's data interval (see the partition note)") + f" (tasks: {', '.join(sorted(tv_used))})"})
    if ctx_py_ or job_tags_ or summary.get("max_active_tasks"):          # the run context needs Airflow's dates (airflow_schedule) and the limits need job tags: the job and schedule are Python
        exec_ = {"max_concurrent": summary["max_active_tasks"]} if summary.get("max_active_tasks") else {}
        sched_ = ""
        if summary.get("schedule"):
            sem_ = "data_interval" if summary.get("schedule_kind") == "cron_data_interval" else "trigger"
            sched_ = (f"\n{name}_schedule = dg.build_schedule_from_partitioned_job({name}_job, name={name + '_schedule'!r}, " + (f"hour_of_day={dsp['hour']}, " if dsp.get('hour') is not None else "") + f"minute_of_hour={dsp['minute']})\n" if dsp is not None
                      else f"\n{name}_schedule = airflow_schedule({name + '_schedule'!r}, {name}_job, {summary['schedule']!r}, {summary.get('timezone') or 'UTC'!r}, {sem_!r}" + (f", tags={interval_tags_!r}" if interval_tags_ else "") + ")\n" if ctx_py_
                      else f"\n{name}_schedule = dg.ScheduleDefinition(name={name + '_schedule'!r}, job={name}_job, cron_schedule={summary['schedule']!r}, execution_timezone={summary.get('timezone') or 'UTC'!r}" + (f", tags={interval_tags_!r}" if interval_tags_ else "") + ")\n")
        step_fns.append(f"{name}_job = dg.define_asset_job({name!r}, selection=[dg.AssetKey(k) for k in {sel_keys()!r}]"
                        + (f", partitions_def={name}_partitions" if dsp is not None else "")
                        + (f", tags={job_tags_!r}" if job_tags_ else "") + (f", executor_def=dg.multiprocess_executor.configured({exec_!r})" if exec_ else "") + ")\n" + sched_)
        step_caveats.append({"task": next(iter(tasks)), "kind": "degraded", "reason": "components output: the job and schedule are Python (defs/" + name + "/" + name + "_steps.py), not CronScheduleComponent, "
                             "because " + ", ".join(w_ for w_, on_ in (("a task reads the run context (Airflow's logical date as run tags)", ctx_py_), ("max_active_runs (run-queue tag airflow/dag_id)", summary.get("max_active_runs")),
                                                                      ("dagrun_timeout (dagster/max_runtime)", summary.get("run_timeout_s")), ("max_active_tasks (executor limit)", summary.get("max_active_tasks"))) if on_)})
    elif summary.get("schedule"):
        doc("CronScheduleComponent", {"schedule_name": f"{name}_schedule", "job_name": name, "cron_expression": summary["schedule"] if dsp is None else dsp["cron"],
                                      "asset_keys": sel_keys(), **({"execution_timezone": summary.get("timezone") or "UTC"} if dsp is None else dsp["attrs"]), **({"tags": interval_tags_} if interval_tags_ else {})})
    if dsp is not None:
        step_caveats.append({"task": next(iter(tasks)), "kind": "degraded", "reason": f"components output: {' and '.join('`{{ ' + v_ + ' }}`' for v_ in dsp['used'])} become the key of " + ("an hourly" if dsp.get("period") == "hour" else "a daily") + " partition "
                             f"(UTC, from {dsp['attrs']['partition_start']}, partition_end_offset {dsp['end_offset']}): the schedule runs the partition Airflow's run would cover "
                             + (f"(the {dsp.get('period') or 'day'} that ended, Airflow 2's data interval)" if dsp["end_offset"] == 0 else f"(the {dsp.get('period') or 'day'} of the tick, Airflow 3's trigger timetable)")
                             + "; a run started by hand in Dagster must name a partition (Airflow's manual trigger uses the current date), and a backfill is a partition range"})
    for k_, (typ_, at_) in reg_res.items():
        if k_ in REG_RESOURCES and REG_RESOURCES[k_] != (typ_, at_):
            return refuse(f"the resource key {k_!r} is used by another DAG with other settings")                                           # the same resource key with different settings in another DAG: keep this DAG as Python
    files = {f"defs/{name}/components/defs.yaml": "\n---\n".join(docs) + "\n"} if docs else {}
    files.update(uv_scripts_)
    if fold_file_:
        files[fold_file_[0]] = fold_file_[1]
    if len(callables) > 2:
        files[f"callables/{name}.py"] = "\n".join([callables[0], "", *[s_ for s_, _ in sorted(support.items(), key=lambda kv: kv[1])], "", *callables[1:]])
    fsens_ = DI.failure_email_sensor(dag_id, name, dag.get("default_args"))      # dagster_idioms.py: email_on_failure as a run-failure sensor (STOPPED)
    if fsens_:
        step_fns.append(fsens_.strip("\n") + "\n")
    if step_fns:
        body_ = "\n\n".join(step_fns)
        if dsp is not None:                                  # every Python asset of the DAG shares the components' daily partitions (one partitioned job)
            body_ = f"{name}_partitions = {dsp['py']}\n\n\n" + body_.replace("@dg.asset(", f"@dg.asset(partitions_def={name}_partitions, ")
        listed_ = "".join(f"#   {k_}: {v_}\n" for k_, v_ in py_tasks.items())
        files[f"defs/{name}/{name}_steps.py"] = (f'"""Airflow DAG `{dag_id}`: the tasks that are not registry components' + (' (components/defs.yaml beside this file holds those)' if any(k_.endswith(f"{name}/components/defs.yaml") for k_ in files) else '') + ', as plain Python assets'
                                                 + (', and the job and schedule because they need the Airflow dates or limits' if any(f_.startswith(f"{name}_job = ") for f_ in step_fns) else '') + '."""\n'
                                                 + (f"# Why each task is Python here (dagster-community-components 0.10.227):\n{listed_}" if listed_ else "")
                                                 + ("import os\n" if uses_os else "") + "import dagster as dg\n\nfrom ...runtime import *  # noqa: F401,F403\n\n\n" + body_)
    REG_RESOURCES.update(reg_res)
    prov_reqs_all = set()
    for t_ in tasks.values():
        h_ = P.handler_for(t_)
        if h_ is not None and t_["type"] in PROV_STEPS and t_["task_id"] not in force_py:      # a Python step keeps the requirements its shim needs
            try:
                prov_reqs_all.update(P.REQUIREMENTS.get(h_.build(t_, lambda v: "None").kind, []))
            except Exception:
                pass
    reqs = (set(summary.get("requirements") or []) - prov_reqs_all - {"dagster-aws"}) | step_reqs | ({RM.DCC_REQUIREMENT} if (reg_res or docs) else set())
    reqs.discard("dagster-community-components")
    comp_caveats = [c for c in step_caveats if c["task"] in tasks] + [c for c in COLLAPSE_NOTES.get(dag["dag_id"], []) if c["task"] in tasks] + carried
    fold_key_ = (fold["leaf_keys"] or fold["keys"])[0] if fold else None
    overrides = {"caveats": comp_caveats, "keys": [[k_] for k_ in sel_keys()], "task_keys": {t["task_id"]: (fold_key_ if t["task_id"] in fold_members else aname[t["task_id"]]) for t in real}, "output": "components",
                 **({"folded": {**(summary.get("folded") or {}), **{m_: f"{name}_dbt" for m_ in fold_members}}, "dbt_fold": {k_: fold[k_] for k_ in ("members", "project_dir", "select", "cli")}} if fold else {}),
                 **({"dbt_fold_reason": fold_why} if not fold and fold_why else {}),
                 "component_tasks": [t_ for t_ in comp_tasks if t_ in tasks], "python_tasks": {k_: v_ for k_, v_ in py_tasks.items() if k_ in tasks},
                 "ds_partition": ({"key_format": dsp["var"], **dsp["attrs"]} if dsp is not None else None), "ds_partition_reason": dsp_why if dsp is None else None,
                 "external": [], "resources": sorted(step_resources), "provider_connections": step_conns, "requirements": sorted(reqs),
                 "resource_types": sorted({typ_ for typ_, _ in reg_res.values()}), "registry_resources": sorted(reg_res),
                 "registry_resource_env": {k_: sorted(v_) for k_, v_ in sorted(reg_env.items()) if v_},
                 "notes": [*[n_ for n_ in summary.get("notes", []) if not any(n_.startswith(f"{tid_}: runs `soda scan`") for tid_ in soda_done)], *soda_done_notes(soda_done), "registry components: asset keys are `<dag>__<task>`, single-part; shell, Python, container and wait tasks are asset components (retries and timeouts are component settings); "
                 "each DAG is a folder defs/<dag>/ with components/defs.yaml; service-calling tasks are assets in defs/<dag>/<dag>_steps.py that call a resource in plain Python" + ("; the DAG has no schedule so no job is defined" if not summary.get("schedule") else "")]}
    return files, overrides


def expand_loops(dag: dict[str, Any]) -> dict[str, Any]:
    """Airflow 3.4 task-group loops. A loop group (its Python tasks plus the gate) becomes ONE task: its callable runs the group's tasks in order once per
    iteration, handing each the `loop` object (index from 1, `previous` the preceding iteration's result), and consults the `until` callable after each.
    A group with a mapped, non-Python or externally fed task is left as it is (its gate then becomes a stub)."""
    gates = [t for t in dag["tasks"] if t["type"] == "LoopGateOperator" and (t.get("loop") or {}).get("group") and (t["loop"].get("max_iterations"))]
    if not gates:
        return dag
    tasks = list(dag["tasks"])
    for gate in gates:
        grp = gate["loop"]["group"]
        body = [t for t in tasks if t.get("group") == grp and t is not gate and t["type"] != "LoopGateOperator"]
        ids = {t["task_id"] for t in body}
        def loop_mapped_ok(t):                                               # `.expand(name=<an XCom of a task in this group>)`: the supported mapped shape inside a loop body
            ex = t.get("expand") or {}
            return (ex.get("form") == "expand" and not ex.get("op_args") and not ex.get("fixed") and not ex.get("partial") and bool(ex.get("args"))
                    and all(isinstance(v, dict) and v.get("kind") == "xcom" and v.get("wrapper") == "PlainXComArg" and v.get("key") == "return_value" and v.get("task_id") in ids for v in ex["args"].values()))
        ok = bool(body) and all(t["type"] in PY_TASKS and (not t.get("is_mapped") or loop_mapped_ok(t)) and isinstance(t.get("callable"), dict) and "source" in t["callable"] for t in body)
        refs_ok = all(r in ids for t in body for r in xcom_refs(t.get("op_args")) | xcom_refs(t.get("op_kwargs")))
        until = gate["loop"].get("until")
        if not (ok and refs_ok) or (until is not None and "source" not in until):
            continue
        order = [t["task_id"] for t in body]                                  # IR order is topological within a group
        down_in = {u for t in body for u in t["upstream"]}
        terminal = next((x for x in reversed(order) if x in set(gate["upstream"])), order[-1])
        names: dict[str, str] = {}
        src: list[str] = []

        def nested(info: dict[str, Any], hint: str) -> str:
            tree = ast.parse(textwrap.dedent(info["source"]))
            fn = next(n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
            fn.decorator_list = []
            nm = f"{safe(hint)}_{len(names)}"
            names[nm] = nm
            fn.name = nm
            src.append(textwrap.indent(ast.unparse(fn), "    "))
            return nm
        fns = {t["task_id"]: nested(t["callable"], t["callable"].get("name") or t["task_id"]) for t in body}
        until_fn = nested(until, until.get("name") or "until") if until else None
        calls = []
        for t in body:
            tid = t["task_id"]

            def arg(v: Any) -> str:
                if isinstance(v, dict) and "xcom_from" in v:
                    return f"v[{v['xcom_from']!r}]"
                return repr(v)
            a = [arg(x) for x in (t.get("op_args") or [])] + [f"{k}={arg(x)}" for k, x in (t.get("op_kwargs") or {}).items()]
            params_ = t["callable"].get("params") or []
            if "loop" in params_:
                a.append("loop=loop")
            if t.get("is_mapped"):                                           # one call per item (the cross product when several arguments are mapped); `ti.map_index` is the item's position
                keys_ = list(t["expand"]["args"])
                srcs_ = ", ".join(f"v[{t['expand']['args'][k]['task_id']!r}]" for k in keys_)
                ti_ = ", ti=af_loop_ti(" + repr(tid) + ", _i)" if "ti" in params_ else ""
                a_ = ", ".join(a + [f"{k}=_x[{n}]" for n, k in enumerate(keys_)])
                calls.append(f"        v[{tid!r}] = [{fns[tid]}({a_}{ti_}) for _i, _x in enumerate(itertools.product({srcs_}))]")
                continue
            if "ti" in params_:
                a.append(f"ti=af_loop_ti({tid!r}, None)")
            calls.append(f"        v[{tid!r}] = {fns[tid]}({', '.join(a)})")
        outer = (f"def loop_{safe(grp)}():\n    import itertools\n" + "\n".join(src) + "\n    def _body(loop):\n        v = {}\n" + "\n".join(calls) + f"\n        return v[{terminal!r}]\n"
                 f"    return af_loop(_body, {until_fn or 'None'}, {int(gate['loop']['max_iterations'])})\n")
        ext_up = sorted({u for t in body for u in t["upstream"] if u not in ids})
        synth = {**gate, "task_id": grp, "type": "PythonOperator", "group": None, "loop": None, "is_mapped": False, "expand": None,
                 "callable": {"name": f"loop_{safe(grp)}", "module": body[0]["callable"].get("module"), "file": body[0]["callable"].get("file"), "source": outer, "params": []},
                 "loop_members": sorted(ids | {gate["task_id"]}),
                 "op_args": [], "op_kwargs": {}, "template_fields": {}, "upstream": ext_up, "retries": gate.get("retries") or 0, "outlets": [], "inlets": []}
        rename = {gate["task_id"]: grp, **{i: grp for i in ids}}
        out = []
        for t in tasks:
            if t is gate:
                out.append(synth)
            elif t["task_id"] in ids:
                continue
            else:
                ups = list(dict.fromkeys(rename.get(u, u) for u in t["upstream"]))
                out.append({**t, "upstream": ups} if ups != t["upstream"] else t)
        tasks = out
    return {**dag, "tasks": tasks}


def loop_members_report(dag: dict[str, Any], keyparts: dict[str, Any], fold_into: dict[str, str]) -> dict[str, str]:
    """Airflow's own task ids inside a converted task-group loop (`group.task`, `group.__loop_gate`) -> the asset key of the loop's step, so a comparison can account for them. They have no step of their own."""
    out: dict[str, str] = {}
    for t in dag["tasks"]:
        grp = t["task_id"]
        for m in t.get("loop_members") or []:
            target = fold_into.get(grp, grp)                  # a loop folded into the step that consumes it: that step's asset
            if target in keyparts:
                out[m] = "/".join(keyparts[target])
    return out


def stock_base(t: dict[str, Any]) -> str | None:
    """The stock operator a user-defined class stands for when it only overrides `__init__` (and so inherits `execute`): its nearest base the converter maps, else None."""
    oc = t.get("operator_class") or {}
    if not oc.get("source") or not oc.get("mro"):
        return None
    known = PY_TASKS | BASH | BASH_DEC | S3_OPS | SNOWFLAKE_OPS | PROV | TRIGGER | SENSORS | CLOCK_BRANCH | BRANCH | SHORT
    if t["type"] in known or t["type"] in ELIDED:
        return None
    try:
        cls = next(n for n in ast.parse(oc["source"]).body if isinstance(n, ast.ClassDef))
    except (SyntaxError, StopIteration):
        return None
    if any(not isinstance(st, ast.FunctionDef) or st.name != "__init__" for st in cls.body if not (isinstance(st, ast.Expr) and isinstance(getattr(st, "value", None), ast.Constant))):
        return None                                         # it defines methods or class attributes of its own: its behaviour is its own
    return next((b for b in oc["mro"] if b in known), None)


ASYNC_SENSOR_ALIASES = {"TimeSensorAsync": "TimeSensor", "TimeDeltaSensorAsync": "TimeDeltaSensor"}


GCP_CONN_ALIASES = ("google_cloud_conn_id", "google_cloud_storage_conn_id", "bigquery_conn_id")


def normalise_provider_tasks(dag: dict[str, Any]) -> dict[str, Any]:
    """Give provider operators that share a handler one type: SimpleHttpOperator is HttpOperator, and SQL operators on a connection that is not Snowflake
    (SQLExecuteQueryOperator, PostgresOperator, MySqlOperator, ...) are `SqlQuery`. The type the DAG used stays in `orig_type` for messages."""
    out = []
    for t in dag["tasks"]:
        ty = t["type"]
        new = None
        if ty in ASYNC_SENSOR_ALIASES:                      # `TimeSensorAsync` / `TimeDeltaSensorAsync`: the same wait as the sync sensor, handed to the triggerer; converted as the polling step (Dagster has no triggerer)
            t = {**t, "type": ASYNC_SENSOR_ALIASES[ty], "orig_type": ty}
            ty = t["type"]
        base_ = stock_base(t)
        if base_:                                           # `class MyBash(BashOperator): def __init__(...)`: nothing but the constructor differs, so the task is the stock operator (the instance's own settings are already in the IR)
            t = {**t, "type": base_, "orig_type": ty, "operator_class": None}
            ty = base_
        a_ = t.get("args") or {}
        legacy_ = [k for k in GCP_CONN_ALIASES if a_.get(k)]
        if legacy_ and (t.get("module") or "").startswith("airflow.providers.google") and not a_.get("gcp_conn_id"):
            t = {**t, "args": {**{k: v for k, v in a_.items() if k not in legacy_}, "gcp_conn_id": a_[legacy_[0]]}}     # older Google provider names of the connection argument: the shims read `gcp_conn_id`, so the DAG's connection is never swapped for google_cloud_default
        if t.get("template_missing") and ty in PY_TASKS and isinstance(t.get("callable"), dict) and t["callable"].get("name"):
            path_ = next(iter(t["template_missing"].values()))      # Airflow loads a templated string that ends with the operator's template extension as a file; a missing file fails the task (jinja2.TemplateNotFound) before the callable runs
            cname = t["callable"]["name"]
            t = {**t, "callable": {**t["callable"], "name": cname, "params": [], "closure": None,
                                   "source": f"def {cname}():\n    from jinja2 import TemplateNotFound\n    raise TemplateNotFound({path_!r})\n"},
                 "op_args": [], "op_kwargs": {}, "template_fields": {k: v for k, v in t["template_fields"].items() if k not in ("templates_dict", "op_args", "op_kwargs")}}
        tfiles = {k: v for k, v in (t.get("template_files") or {}).items() if k.startswith(("op_kwargs.", "op_args.", "templates_dict."))}
        if tfiles and ty in PY_TASKS:                       # `templates_exts`: a callable argument naming a template file receives the file's text (rendered like any template string)
            kw, ar = dict(t.get("op_kwargs") or {}), list(t.get("op_args") or [])
            td = dict((t.get("template_fields") or {}).get("templates_dict") or {})
            for k, c in tfiles.items():
                kind, name = k.split(".", 1)
                if kind == "op_kwargs":
                    kw[name] = c
                elif kind == "templates_dict":
                    td[name] = c
                else:
                    ar[int(name)] = c
            t = {**t, "op_kwargs": kw, "op_args": ar, "template_fields": {**t["template_fields"], "op_kwargs": kw, "op_args": ar, **({"templates_dict": td} if td else {})}}
        if ty in P.ALIASES:
            new = P.ALIASES[ty]
        elif ty in P.SQL_OPS and not (ty == "SQLExecuteQueryOperator" and "snowflake" in P.sql_conn({**t, "type": ty}).lower()):
            new = "SqlQuery"
        out.append({**t, "type": new, "orig_type": ty} if new else t)
    return {**dag, "tasks": out}


def bash_callable(t: dict[str, Any]) -> dict[str, Any] | None:
    """The callable of a BashOperator whose `bash_command` is a function of (context, jinja_env) (Airflow calls it when the task renders its fields), when the IR holds its source."""
    cmd = (t.get("template_fields") or {}).get("bash_command")
    info = (t.get("callable_arg_info") or {}).get("bash_command")
    return info if isinstance(cmd, dict) and "repr" in cmd and info and info.get("source") else None


def tname(t: dict[str, Any]) -> str:
    return t.get("orig_type") or t["type"]


def convert_dag(dag: dict[str, Any], note: str, produced: dict[str, str]) -> tuple[str, dict[str, Any]]:
    """(module source, summary). Raises Defer if any part of the DAG cannot be converted."""
    USER_MACROS.clear()
    USER_MACROS.update(dag.get("user_defined_macros") or {})
    dag = normalise_provider_tasks(dag)
    dag, cosmos_clusters, cosmos_stubs = K.plan(dag, produced, DBT_DIR)        # Cosmos groups become dbt components, per-task operators become steps, the rest stub
    task_info: dict[str, dict[str, Any]] = {}            # per asset-form task: key, dependencies, pool, retries (written into the generated test)
    check_blocks: list[str] = []                         # generated structural asset checks
    check_list: list[dict[str, str]] = []
    cosmos_steps: list[dict[str, Any]] = []
    cosmos_files: dict[str, str] = {}
    cosmos_reqs: set[str] = set()
    reasons: list[str] = []
    caveats: list[dict[str, str]] = []                         # kind "stub": a task written as a marked stub; "degraded": translated with a known difference
    catchup_note = ""
    ext_trigs: list[str] = []

    dop_tasks: dict[str, str] = {}                               # tasks whose asset step starts with the depends_on_past guard (the library's verified check)

    def soften(msg: str, tid: str = "") -> None:
        """A setting that cannot be mapped: a degraded caveat (the DAG converts without it) unless --caveats off, which defers the DAG."""
        if CAVEATS != "off":
            caveats.append({"task": tid, "kind": "degraded", "reason": msg.split(": ", 1)[-1] if tid else msg})
        else:
            reasons.append(msg)

    for t_sh in dag["tasks"]:                                 # variables read but never set, programs the runtime may not have (BashOperator / SSHOperator commands)
        caveats += shell_task_caveats(t_sh)

    ext_ids = [t["task_id"] for t in dag["tasks"] if t["type"] == "ExternalTaskSensor"]
    if ext_ids:                                              # waiting for another DAG's task becomes a dependency on that task's asset
        for t in dag["tasks"]:
            if t["task_id"] in ext_ids:
                refs, why = external_sensor_targets(t, ALL_DAG_IDS, TASK_TYPES)
                if why and CAVEATS != "off":                  # keep the step as an empty one in its place; the wait itself is dropped
                    caveats += [{"task": t["task_id"], "kind": "degraded", "reason": f"the wait for the other DAG was dropped (add a dependency or sensor by hand): {w.split(': ', 1)[-1]}"} for w in why]
                    refs, why = [], []
                ext_trigs += refs
                reasons += why
        dag = {**dag, "tasks": [({**t, "type": "EmptyOperator"} if t["task_id"] in ext_ids else t) for t in dag["tasks"]]}
    dag = expand_loops(dag)
    mg_good, mg_bad = plan_groups(dag, {t["task_id"]: t for t in dag["tasks"]})
    dag = {**dag, "_mapped_groups_plan": mg_good}
    if CAVEATS == "off":
        reasons += [f"{tid}: {why}" for tid, why in cosmos_stubs.items()]
        reasons += [f"{t['task_id']}: in the mapped task group {t['mapped_group']!r} (not converted: {mg_bad[t['mapped_group']]})" for t in dag["tasks"] if t.get("mapped_group") in mg_bad]
    if CAVEATS != "off":                                     # tasks the converter cannot translate become marked stubs; the DAG keeps its shape
        soft_known = ELIDED | PY_TASKS | BASH | BASH_DEC | S3_OPS | SNOWFLAKE_OPS | PROV | SENSORS | TRIGGER | BRANCH | SHORT | CLOCK_BRANCH | COSMOS_STEP

        def soft_reason(t: dict[str, Any]) -> str | None:
            if t["task_id"] in cosmos_stubs:
                return cosmos_stubs[t["task_id"]]
            if t.get("mapped_group") in mg_bad:                # the group's expand() values reach its tasks as arguments that cannot be wired: say so instead of running with a dangling argument
                return f"{tname(t)} is in the mapped task group {t['mapped_group']!r} (@task_group.expand(...)): this group is not converted: {mg_bad[t['mapped_group']]}"
            if t["type"] in TRIGGER:
                tgt = (t.get("args") or {}).get("trigger_dag_id")
                if isinstance(tgt, str) and "{{" not in tgt and tgt not in ALL_DAG_IDS:
                    return f"TriggerDagRunOperator target DAG {tgt!r} is not among the converted DAGs"
            h = P.handler_for(t)
            if h:                                              # a provider operator: its own refusals, then the template check below
                if t.get("is_mapped"):
                    return f"mapped {tname(t)} is not converted (only mapped S3 and Snowflake operators are)"
                stubs, _ = h.check(t)
                if stubs:
                    return f"{tname(t)}: " + "; ".join(stubs)
            if registry_only(t):                                # an operator whose only conversion is a registry resource (Dataproc, EMR, Athena, Pub/Sub, ...): its plan, or the reason there is none
                plan_, why_ = RM.plan_or_reason(t, lambda v: expr(v, {}, None))
                if plan_ is None:
                    return f"{tname(t)}: the registry resource cannot carry these arguments: {why_}" if why_ else f"operator {t['type']} has no conversion for these arguments"
                return None
            if t["type"] not in soft_known and not is_custom(t):
                hint = OPERATOR_COMPONENTS.get(t["type"])
                return f"operator {t['type']} has no conversion yet" + (f" (registry: {hint})" if hint else "") + (" (the script text is attached to this stub in the report, `attached_source`: it is the work to port)" if attached_source(t) else "")
            if is_custom(t):                                   # a user-defined operator that cannot be copied or built from plain arguments
                if unplain_ctor_args(t):
                    return f"constructor argument(s) {unplain_ctor_args(t)} of {t['type']} cannot be written as a plain value (the IR could only record their repr)"
                try:
                    resolve_operator_class(t.get("operator_class"), set(), {})
                except Defer as e:
                    return str(e)
            if t["type"] in BASH and not t.get("is_mapped") and not isinstance(((t.get("template_files") or {}).get("bash_command") or (t.get("template_fields") or {}).get("bash_command")), str):
                if bash_callable(t) and not (t.get("template_files") or {}).get("bash_command"):
                    try:
                        resolve_callable(bash_callable(t), set(), {}, context_arg=True)
                    except Defer as e:
                        return f"bash_command is a function that cannot be copied: {e}"
                else:
                    return "bash_command is not a string (a callable or another object)"
            _, jprob = jinja_vars(task_templates(t))
            return jprob
        stubbed = {t["task_id"]: soft_reason(t) for t in dag["tasks"]}
        dag = {**dag, "tasks": [({**t, "type": "PythonOperator", "callable": None, "_caveat": stubbed[t["task_id"]], "_attached": attached_source(t), "is_mapped": False, "expand": None,
                                  "op_args": [], "op_kwargs": {}, "template_fields": {}, "callbacks": [], "callback_fns": {}, "execution_timeout_s": None,
                                  "operator_class": None}
                                 if stubbed.get(t["task_id"]) else t) for t in dag["tasks"]]}
    dag_id = dag["dag_id"]
    if dag.get("is_subdag"):
        raise Defer(f"a SubDAG of {dag.get('parent_dag_id')} (it runs inside the parent's SubDagOperator; SubDAGs were removed in Airflow 3: use a task group or a separate job)")
    tasks = {t["task_id"]: t for t in dag["tasks"]}
    tt = dag["timetable"]
    if tt.get("kind") == "delta":
        cron, why = delta_to_cron(tt.get("interval_seconds"), dag.get("start_date"))
        if cron:
            tt = {**tt, "kind": "cron_data_interval" if tt["class"] == "DeltaDataIntervalTimetable" else "cron_trigger", "cron": cron}
            catchup_note = (catchup_note + " " if catchup_note else "") + f"the interval schedule every {int(tt['interval_seconds'])} s is the cron `{cron}` (the interval divides the day and the start date is aligned)"
        elif tt.get("interval_seconds") and tt["interval_seconds"] > 0 and dag.get("start_date"):
            tt = {**tt, "kind": "interval", "semantics": "data_interval" if tt["class"] == "DeltaDataIntervalTimetable" else "trigger"}
            catchup_note = (catchup_note + " " if catchup_note else "") + (f"the interval schedule every {int(tt['interval_seconds'])} s ({why}) has no cron form: a sensor requests one run at each "
                                                                           f"boundary start_date + n x interval, with the Airflow logical date as run tags")
        else:
            reasons.append(f"schedule type {tt['class']} ({why})")
    if dag.get("stand_ins"):                                  # read by airflow_ir.py --stand-in-missing
        if CAVEATS != "off":
            caveats.append({"task": "", "kind": "degraded", "reason": f"read with stand-ins for modules that were not installed or not in the project ({', '.join(dag['stand_ins'])}): "
                            "tasks and callables from them are stubs, and any value taken from them reads AF_STAND_IN(...) in the converted code; install or add those modules and re-extract"})
        else:
            reasons.append(f"read with stand-ins for missing modules ({', '.join(dag['stand_ins'])})")
    if tt.get("kind") in ("cron_trigger", "cron_data_interval") and isinstance(tt.get("cron"), str):
        tt, cron_cav = normalize_cron(tt)
        if cron_cav and CAVEATS != "off":
            caveats.append({"task": "", "kind": "degraded", "reason": cron_cav})
        elif cron_cav:
            reasons.append(cron_cav)
    triggers: list[str] = []
    continuous = False
    max_failed_done = False
    per_run_limits: dict[str, int] = {}                       # task -> max_active_tis_per_dagrun
    elided_dop: list[str] = []                                # EmptyOperators with depends_on_past (nothing runs, so nothing to guard)
    rt_producer = False                                       # a PartitionedAtRuntime DAG: its outlets are dynamically partitioned assets
    trig_mode = "eager"
    trig_tree: Any = None
    ppart: dict[str, Any] | None = None                       # time partitions of this DAG's assets (Airflow 3.2+ partition timetables)
    if tt["kind"] in ("cron_trigger", "cron_data_interval", "manual", "once", "interval"):
        pass
    elif tt["kind"] == "cron_partition":
        ser = (tt.get("partition") or {}).get("__var") or {}
        grain = cron_grain(ser.get("expression", ""))
        if not grain:
            reasons.append(f"CronPartitionTimetable with the cron {ser.get('expression')!r} (only hourly, daily, weekly and monthly cadences are converted)")
        elif ser.get("run_offset") not in (None, 0):
            reasons.append("CronPartitionTimetable with a run_offset")
        else:
            ppart = {"role": "producer", "info": {**grain, "tz": ser.get("timezone") or "UTC", "start": PARTITION_START, "cron": ser["expression"]}}
    elif tt["kind"] in ("asset_triggered", "partitioned_asset"):
        leaves, logic = tt.get("assets") or [], tt.get("asset_logic")
        if tt["kind"] == "partitioned_asset":
            ser = (tt.get("partition") or {}).get("__var") or {}
            km_applies, km_plan, km_why = keymap_plan(dag_id, tt, leaves, logic)
            outs = [mapped_partitions(PARTITIONS.get("/".join(key_from_asset(a))), ser.get("default_partition_mapper")) for a in leaves]
            rt_names = {RUNTIME_PARTS.get("/".join(key_from_asset(a))) for a in leaves}
            if km_applies:
                if km_plan is None:
                    reasons.append(f"partition mapper not converted: {km_why}")
                else:
                    info_ = {"dynamic": km_plan["down_dynamic"], "grain": "dynamic", "start": "", "tz": "UTC"} if km_plan["down_dynamic"] else {"static": km_plan["down_static"], "grain": "static", "start": "", "tz": "UTC"}
                    ppart = {"role": "consumer", "info": info_, "via": None, "keymap": km_plan}
            elif leaves and None not in rt_names and len(rt_names) == 1:           # the upstream's partition keys are chosen at run time
                ppart = {"role": "consumer", "info": {"dynamic": next(iter(rt_names)), "grain": "dynamic", "start": "", "tz": "UTC"}, "via": None}
            elif any(o[0] is None for o in outs):
                reasons.extend(dict.fromkeys(o[1] for o in outs if o[0] is None))
            elif any(same_partitions(o[0]) != same_partitions(outs[0][0]) for o in outs):
                reasons.append("upstream assets with different partitions")
            elif outs and outs[0][0].get("via") and len(leaves) > 1:
                reasons.append("a rollup or fan-out over several upstream assets (the sensor watches one)")
            elif outs:
                ppart = {"role": "consumer", "info": same_partitions(outs[0][0]), "via": outs[0][0].get("via")}
        if tt.get("asset_aliases") and CAVEATS != "off":
            caveats.append({"task": "", "kind": "degraded", "reason": f"scheduled on asset alias(es) {', '.join(tt['asset_aliases'])}, read statically: the trigger is the "
                            "asset of the task whose outlets name the alias. Airflow resolves an alias to the assets added to it at run time; if other DAGs add "
                            "events to it, add those assets to the automation condition"})
        if not leaves and CAVEATS != "off":
            caveats.append({"task": "", "kind": "degraded", "reason": "the DAG is scheduled on an asset alias that the extractor could not resolve to assets; it converts without a trigger (add an automation condition on the assets that feed the alias)"})
            tt = {**tt, "kind": "manual", "cron": None}
        elif not leaves:
            reasons.append("asset-triggered schedule with no assets in the IR")
        elif len(leaves) == 1 or logic == "any":
            triggers = list(leaves)                               # one asset, or any of several: eager() fires on any update
        elif logic == "all":
            triggers, trig_mode = list(leaves), "and"             # Airflow waits for all; verified against Dagster's evaluator
        elif tt.get("asset_tree"):
            triggers, trig_mode, trig_tree = list(leaves), "tree", tt["asset_tree"]     # nested AND/OR: written as the same combination of conditions
        else:
            reasons.append(f"schedule mixes AND and OR over {len(leaves)} assets")
    elif tt["kind"] == "partitioned_at_runtime":
        tt = {**tt, "kind": "manual", "cron": None}                  # launched on demand: the key comes from the launch or from the task
        rt_producer = True
    elif tt["class"] == "ContinuousTimetable":
        tt = {**tt, "kind": "manual", "cron": None}
        continuous = True                                       # a sensor requests the next run when no run of the job is in progress (Airflow's ContinuousTimetable: max_active_runs=1, a new run as soon as the last ends)

    elif tt["class"] == "AfterWorkdayTimetable" and CAVEATS != "off":
        tt = {**tt, "kind": "cron_data_interval", "cron": "0 0 * * 2-6"}
        caveats.append({"task": "", "kind": "degraded", "reason": "AfterWorkdayTimetable became the cron `0 0 * * 2-6` (each weekday's interval, run after it ends); holidays are not modeled"})
    else:
        reasons.append(f"schedule type {tt['class']} ({tt['kind']})")
    if ext_trigs and not reasons:
        if tt["kind"] in ("asset_triggered", "partitioned_asset"):
            triggers = list(dict.fromkeys([*triggers, *ext_trigs]))
        else:
            triggers = ext_trigs
        trig_mode = trig_mode if trig_mode == "tree" else ("and" if len(triggers) > 1 else "eager")
        if tt["kind"] not in ("asset_triggered", "partitioned_asset"):
            tt = {**tt, "kind": "manual", "cron": None}
        catchup_note = (catchup_note + " " if catchup_note else "") + (
            "the ExternalTaskSensor became a dependency on " + ", ".join("/".join(key_from_asset(x)) for x in ext_trigs) +
            ": this DAG's assets update when those do, and the DAG's own schedule no longer starts it (Airflow also waited for the same logical date, which is not matched)")
    if dag.get("has_callbacks"):
        if "callback_fns" in dag:                                   # the IR carries the callables: on_success/on_failure become run-status sensors; sla_miss_callback has no equivalent
            dag_unconv = ["sla_miss_callback"] if dag.get("sla_miss_callback") else []
            if not (dag.get("callback_fns") or {}) and not dag_unconv:
                dag_unconv = ["on_success_callback / on_failure_callback (not callable objects the IR could copy)"]
        else:
            dag_unconv = ["on_failure_callback", "on_success_callback", "sla_miss_callback"]       # an IR from before the callbacks were recorded: re-extract
        if dag_unconv and CAVEATS != "off":
            caveats.append({"task": "", "kind": "degraded", "reason": f"DAG-level callbacks {dag_unconv} were not converted (" + ("re-extract the IR to convert on_success_callback / on_failure_callback; " if "callback_fns" not in dag else "") + "Airflow's sla_miss_callback has no Dagster run-level equivalent: use freshness checks or an alert policy)"})
        elif dag_unconv:
            reasons.append("DAG-level callbacks")
    ds = dag.get("dag_settings") or {}
    if ds.get("fail_stop"):
        soften("fail_stop=True (Airflow cancels running tasks on the first failure; Dagster lets independent steps finish)")
    max_runs = ds.get("max_active_runs")
    max_runs = max_runs if isinstance(max_runs, int) and not isinstance(max_runs, bool) and max_runs > 0 and max_runs != 16 else None
    def _pos(v):
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None
    max_tasks = _pos(ds.get("max_active_tasks")) if ds.get("max_active_tasks") != 16 else None
    pool_limits: dict[str, int | None] = {}                    # pool name -> limit (None: take it from the Airflow pool's slot count)
    for k, default in (("max_active_tasks", 16), ("max_active_runs", 16), ("concurrency", 16)):
        v = ds.get(k)
        if k == "max_active_tasks" and max_tasks is not None:
            continue                                          # mapped below: a per-run executor limit
        if k == "max_active_runs" and max_runs is not None:
            continue                                          # mapped below: a run tag plus a deployment concurrency limit
        if k == "concurrency" and v == ds.get("max_active_tasks") and max_tasks is not None:
            continue                                          # `concurrency=` is the old name of `max_active_tasks` (the same limit, mapped above)
        if v not in (None, default, 0) and not (isinstance(v, dict)):
            reasons.append(f"{k}={v} (a concurrency limit that is not mapped)")
    run_timeout = None
    dt_ = ds.get("dagrun_timeout")
    if dt_:
        if isinstance(dt_, dict) and dt_.get("seconds"):
            run_timeout = int(dt_["seconds"])                  # a tag Dagster's run monitoring reads: the deployment must enable run monitoring
        else:
            reasons.append("dagrun_timeout (not readable as a number of seconds)")
    max_failed = int(ds.get("max_consecutive_failed_dag_runs") or 0)          # enforced by the schedule where it is a plain cron one (see the emission below); otherwise a stated gap
    if ds.get("render_template_as_native_obj"):
        soften("render_template_as_native_obj (templates render to strings here, not to Python objects)")
    catchup_grain = None
    if dag.get("catchup") and CATCHUP == "partitions" and tt["kind"] in ("cron_trigger", "cron_data_interval") and not ppart and dag.get("start_date"):
        catchup_grain = cron_grain(tt.get("cron") or "")
        if catchup_grain is None:
            try:                                             # any cron Dagster can window: TimeWindowPartitionsDefinition(cron_schedule=...)
                from dagster import TimeWindowPartitionsDefinition as _TW
                _TW(cron_schedule=tt["cron"], start=str(dag["start_date"])[:10] + "-00:00", fmt="%Y-%m-%d-%H:%M", timezone=tz_name(tt["timezone"]))
                catchup_grain = {"grain": "cron"}
            except Exception:                                # noqa: BLE001  not a cron Dagster windows (or dagster not installed here): keep the caveat
                catchup_grain = None
    if catchup_grain and catchup_grain["grain"] == "cron":
        sem_c = "data_interval" if tt["kind"] == "cron_data_interval" else "trigger"
        ppart = {"role": "producer", "catchup": sem_c,
                 "info": {"grain": "cron", "tz": tz_name(tt["timezone"]), "start": str(dag["start_date"])[:10] + "-" + (str(dag["start_date"])[11:16] if len(str(dag["start_date"])) >= 16 else "00:00"),
                          "cron": tt["cron"], "end_offset": 0 if sem_c == "data_interval" else 1}}
    elif catchup_grain:
        f_ = tt["cron"].split()
        sem_c = "data_interval" if tt["kind"] == "cron_data_interval" else "trigger"
        start_c = str(dag["start_date"])[:16].replace("T", "-").replace(":", ":") if catchup_grain["grain"] == "hourly" else str(dag["start_date"])[:10]
        if catchup_grain["grain"] == "hourly":
            start_c = str(dag["start_date"])[:10] + "-" + str(dag["start_date"])[11:13] + ":00" if len(str(dag["start_date"])) >= 13 else str(dag["start_date"])[:10] + "-00:00"
        ppart = {"role": "producer", "catchup": sem_c,
                 "info": {**catchup_grain, "tz": tz_name(tt["timezone"]), "start": start_c, "cron": tt["cron"], "minute_offset": int(f_[0]),
                          "hour_offset": int(f_[1]) if f_[1].isdigit() else 0, "end_offset": 0 if sem_c == "data_interval" else 1}}
    elif dag.get("catchup") and tt["kind"] in ("cron_trigger", "cron_data_interval", "interval"):
        inc_hint_ = ("; this DAG looks incremental (depends_on_past, or a template that reads the previous run such as prev_ds): convert it with `--catchup partitions`, where each run is a "
                     "time partition, history is a backfill, and depends_on_past is a dependency on the previous partition" if CATCHUP != "partitions" and any(
                         t_.get("depends_on_past") or re.search(r"\bprev_(ds|ds_nodash|execution_date|start_date_success|data_interval)", json.dumps(t_.get("template_fields") or {}, default=str))
                         for t_ in tasks.values() if t_["type"] not in ELIDED) else "")
        if CATCHUP in ("ignore", "partitions") or CAVEATS != "off":
            if CATCHUP != "ignore":
                caveats.append({"task": "", "kind": "degraded", "reason": ("catchup=True with a schedule --catchup partitions cannot window as partitions: " if CATCHUP == "partitions" else "") + "catchup=True: Airflow replays every interval since the start date; this schedule runs from now on (backfill history with Dagster partitions if needed)"
                                 + inc_hint_})
            catchup_note = (f"catchup=True: Airflow runs every interval missed since the start date ({(dag.get('start_date') or 'none')[:10]}); the converted schedule "
                            "runs from now on. Replay history with a Dagster backfill if you need it" + inc_hint_)
        else:
            reasons.append("catchup=True needs partitions and a backfill (convert with --catchup ignore to run from now on)")
    mplan, mwhy = plan_mapping(dag, tasks)
    reasons += mwhy
    if mplan and triggers and mplan["mode"] != "graph":
        reasons.append("dynamic task mapping in an asset-triggered DAG")
    for t in tasks.values():
        ty, tid, tf = t["type"], t["task_id"], t["template_fields"]
        if t["is_mapped"] and not mplan and not mwhy:
            reasons.append(f"{tid}: dynamic task mapping")
        if (t["is_setup"] or t["is_teardown"]) and not (mplan and mplan["mode"] == "graph"):
            reasons.append(f"{tid}: setup/teardown (converted only in the graph form)")
        # without a branch or short-circuit nothing is ever skipped here, so these rules behave like all_success (a failure stops the
        # downstream task in Dagster, which is also what Airflow does under them)
        if t["trigger_rule"] != "all_success" and not (mplan and mplan["mode"] == "graph" and t["trigger_rule"] in GATE_RULES) \
                and t["trigger_rule"] not in PLAIN_RULES:
            reasons.append(f"{tid}: trigger_rule {t['trigger_rule']}")
        # every behavior-affecting task setting is mapped or defers the DAG: none is silently ignored
        if t.get("depends_on_past") or t.get("wait_for_downstream"):
            # depends_on_past / wait_for_downstream: Airflow WAITS until the previous run's instance of the task (and, for wait_for_downstream, of its direct downstream tasks) succeeded or was skipped. Dagster has no waiting
            # dependency on the previous run, so the step FAILS when that earlier step failed (a first run, or a run after a success, goes ahead). Asset form: the library's guard on the asset's own history;
            # graph form: the same check on the step's own STEP_FAILURE / STEP_SUCCESS events. A mapped task and a partitioned asset have no such step history that maps to Airflow's "previous run".
            graph_ = bool(mplan and mplan["mode"] == "graph") and not t.get("is_mapped")
            asset_ = not mplan and not ppart
            kinds_ok = ty in PY_TASKS | BASH | BASH_DEC | PROV_STEPS | S3_OPS | SNOWFLAKE_OPS | BRANCH | SHORT | SENSOR_CALL
            wfd = bool(t.get("wait_for_downstream"))
            if ty in ELIDED and not wfd:
                elided_dop.append(tid)            # an EmptyOperator runs nothing that could fail: the wait on its previous instance has nothing to guard (stated in the notes at the end of the DAG)
            elif DOP_GUARD and kinds_ok and ppart and ppart.get("catchup") is not None and not wfd and not t.get("is_mapped") and not mplan:
                dop_tasks[tid] = "partition"      # a time-partitioned asset (catchup=True as partitions): depends on its own previous partition, and the step checks it
                soften(f"{tid}: depends_on_past is the asset's dependency on its own previous partition (AssetDep with TimeWindowPartitionMapping(-1, -1)): a backfill runs the partitions in order, "
                       "and the step fails when the previous partition is not materialized (Airflow waits instead); the first partition goes ahead", tid)
            elif DOP_GUARD and kinds_ok and (asset_ or graph_):
                dop_tasks[tid] = "graph" if graph_ else "asset"
                what_ = "depends_on_past" + (" and wait_for_downstream" if wfd else "")
                soften(f"{tid}: {what_} is checked by failing the step when the previous run's step failed" + (" or when a direct downstream task's step failed" if wfd else "") + " (Airflow waits instead); a first run, or a run after a success, goes ahead", tid)
                if not wfd and caveats and caveats[-1].get("task") == tid:
                    caveats[-1]["dop"] = True     # the components route may carry it as a component's `depends_on_past: true` (a partitioned DAG)
            else:
                alt = ("a partitioned asset: check that the previous partition is among `instance.get_materialized_partitions(asset_key)` at the start of the step (reference/rewrite-patterns/depends_on_past.py, the guarded_partition variant)" if ppart else
                       "a mapped task has no step of its own per previous run: order the runs with a run queue / `dagster/concurrency_key` tag or a sensor that launches the next run after the previous succeeded")
                soften(f"{tid}: depends_on_past{' / wait_for_downstream' if wfd else ''} is NOT enforced here (no previous-run check exists for this form). Dagster equivalent: {alt}", tid)
        if t.get("max_active_tis_per_dagrun"):
            if _pos(t["max_active_tis_per_dagrun"]) is not None:
                per_run_limits[tid] = _pos(t["max_active_tis_per_dagrun"])        # an in-run tag limit in the job's multiprocess executor (see the job)
                soften(f"{tid}: max_active_tis_per_dagrun={per_run_limits[tid]} is enforced by the job's multiprocess executor (at most {per_run_limits[tid]} steps of this task at once within a run); "
                       "a run launched with another executor (in-process, or a custom one) does not apply it", tid)
            else:
                soften(f"{tid}: max_active_tis_per_dagrun is not enforced", tid)
        mtis = t.get("max_active_tis_per_dag")
        if mtis:
            if _pos(mtis) is None or t.get("pool"):
                reasons.append(f"{tid}: max_active_tis_per_dag={mtis}" + (" together with a named pool" if t.get("pool") else ""))
            else:
                pool_limits[f"{safe(dag_id)}__{safe(tid)}"] = mtis   # a Dagster pool of that size, shared by every run
        if t.get("pool"):
            pool_limits.setdefault(t["pool"], None)
        if t.get("pool_slots") not in (None, 1):
            soften(f"{tid}: pool_slots={t['pool_slots']} is not enforced (one slot is used)", tid)
        runif_ = bool(re.search(r"@task\.(?:run_if|skip_if)\(", (t.get("callable") or {}).get("source", "")))      # `@task.run_if` / `skip_if` ARE a pre_execute hook, and the converter runs them as the skip condition (af_run_if)
        cbs = [c for c in (t.get("callbacks") or []) if not (t["is_mapped"] and c in ("pre_execute", "post_execute")) and not (runif_ and c == "pre_execute")]   # a mapped wrapper overrides them; mapping already defers
        cb_ok = ("on_failure_callback", "on_success_callback", "on_retry_callback", "on_skipped_callback", "on_execute_callback", "pre_execute", "post_execute")       # converted: @on_hooks (asset form) or af_task_callbacks (graph ops, and on_skipped in the asset form) for the state callbacks, a call at the start of the step for on_execute, pre_execute / post_execute around the task body
        unsupported = [c for c in cbs if c not in cb_ok or not (t.get("callback_fns") or {}).get(c)]
        if unsupported:
            soften(f"{tid}: task callbacks or hooks {unsupported} were not converted (a pre_execute / post_execute that is a method override of a custom operator class is not copied)", tid)
        if t.get("execution_timeout_s") and ty not in BASH | BASH_DEC | PY_TASKS | BRANCH | SHORT:
            soften(f"{tid}: execution_timeout on a non-shell task is not enforced (only Python tasks, bash tasks and the container and pod operators enforce it)", tid)
        if len(t["outlets"]) > 1:
            reasons.append(f"{tid}: {len(t['outlets'])} outlets")
        h_ = P.handler_for(t)
        if h_ and not t.get("_caveat"):
            if t.get("is_mapped"):
                reasons.append(f"{tid}: mapped {tname(t)} is not converted")
            else:
                stubs_, deg_ = h_.check(t)
                reasons += [f"{tid}: {tname(t)}: {x}" for x in stubs_]
                for x in deg_:
                    soften(f"{tid}: {tname(t)}: {x}", tid)
                ign_ = P.unconsumed_args(t, lambda v: "None") if CAVEATS != "off" else []
                if ign_:                                       # the shim's consumed / ignored table (reference/provider-arg-table.md): a set argument the shim never reads has no effect in the converted step
                    caveats.append({"task": tid, "kind": "degraded", "ignored_args": ign_, "reason": RM.IGNORED_ARGS.format(names=", ".join(f"`{n}`" for n in ign_)).replace("resource plan does not read them", "converted step does not read them")})
        if ty in TRIGGER:
            a = t.get("args") or {}
            for k in ("reset_dag_run", "trigger_run_id", "logical_date", "skip_when_already_exists", "fail_when_dag_is_paused"):
                if a.get(k):
                    soften(f"{tid}: TriggerDagRunOperator {k} is not applied", tid)
            if not a.get("trigger_dag_id"):
                reasons.append(f"{tid}: TriggerDagRunOperator target not found")
        if ty in SENSORS:
            sn = t.get("sensor") or {}
            if sn.get("exponential_backoff") or sn.get("silent_fail") or sn.get("never_fail"):
                reasons.append(f"{tid}: a sensor with exponential_backoff, silent_fail or never_fail")
            if ty == "TimeSensor" and not sn.get("target_datetime"):
                reasons.append(f"{tid}: TimeSensor target time not found")
            if ty == "TimeSensor" and sn.get("target_clock"):
                soften(f"{tid}: target_time is computed from the clock in the DAG file ({sn['target_clock']['expr']}): Airflow fixes it when the file is parsed; here it is fixed when the converted module is imported, offset {sn['target_clock']['offset_seconds']} s from that moment (the extraction-time reading is not kept, so two extractions give the same IR)", tid)
            if ty == "TimeDeltaSensor" and "delta" not in (t.get("args") or {}):
                reasons.append(f"{tid}: TimeDeltaSensor delta not found")
            if sn.get("soft_fail") and not (mplan and mplan["mode"] == "graph"):
                reasons.append(f"{tid}: a sensor with soft_fail (skip handling needs the graph form)")
        if ty not in ELIDED | PY_TASKS | BASH | BASH_DEC | S3_OPS | SNOWFLAKE_OPS | PROV | SENSORS | TRIGGER | COSMOS_STEP and not is_custom(t) and not registry_only(t) and not (mplan and mplan["mode"] == "graph" and ty in BRANCH | SHORT | CLOCK_BRANCH):
            reasons.append(f"{tid}: operator {ty}")
        _, jprob = jinja_vars(task_templates(t))
        if jprob:
            reasons.append(f"{tid}: {jprob}")
        if ty in BASH and isinstance(tf.get("bash_command"), str) and tf["bash_command"].rstrip().endswith((".sh", ".bash")) \
                and "bash_command" not in (t.get("template_files") or {}) \
                and not (tf["bash_command"] != tf["bash_command"].rstrip() and tf["bash_command"].lstrip().startswith("/")):      # `"/abs/path/run.sh "`: the trailing space keeps Airflow from loading it as a template file, so the command is exactly that path (a relative name is looked up in a directory the IR does not know)
            reasons.append(f"{tid}: bash_command names a script file ({tf['bash_command'].strip()[:40]}) that was not found")
    if reasons:
        raise Defer("; ".join(dict.fromkeys(reasons)))
    pplan = mplan if mplan and mplan["mode"] == "partitions" else None
    gplan = mplan if mplan and mplan["mode"] == "graph" else None
    part_var = f"{safe(dag_id)}_partitions"
    if ppart and ppart.get("catchup") and (mplan or any(t["type"] in BRANCH | SHORT | SENSORS | TRIGGER for t in tasks.values())):
        ppart = None                                     # --catchup partitions never makes a DAG worse than the default: these shapes keep the plain schedule and the catchup caveat
        caveats.append({"task": "", "kind": "degraded", "reason": "catchup=True: --catchup partitions was not applied (a partitioned DAG with mapped, branching, sensor or trigger steps is not converted yet); "
                        "Airflow replays every interval since the start date; this schedule runs from now on (backfill history with Dagster partitions if needed)"})
        catchup_note = (f"catchup=True: Airflow runs every interval missed since the start date ({(dag.get('start_date') or 'none')[:10]}); the converted schedule "
                        "runs from now on. Replay history with a Dagster backfill if you need it")
    if ppart and (mplan or any(t["type"] in BRANCH | SHORT | SENSORS | TRIGGER for t in tasks.values())):
        raise Defer("a partitioned DAG with mapped, branching, sensor or trigger steps (not converted yet)")
    has_cosmos = bool(cosmos_clusters) or any(t["type"] in COSMOS_STEP for t in tasks.values())
    if has_cosmos and (gplan or ppart or triggers):
        raise Defer("Cosmos dbt tasks in a DAG with dynamic mapping, branching, partitions or an asset trigger (not converted yet)")

    # in the graph form an EmptyOperator stays a step: its trigger rule is what joins skipped branches. An EmptyOperator that declares outlets or inlets is NOT glue: the
    # outlet is the dataset it publishes, so it stays an asset (returning None) and carries the asset key
    elided = set() if gplan else {tid for tid, t0 in tasks.items() if t0["type"] in ELIDED and not (t0["outlets"] or t0["inlets"])}

    def eff_up(tid: str) -> list[str]:
        out: list[str] = []
        for u in tasks[tid]["upstream"]:
            out += eff_up(u) if u in elided else [u]
        return list(dict.fromkeys(out))

    real = [t for t in dag["tasks"] if t["task_id"] not in elided]
    if not real and not cosmos_clusters:
        raise Defer("the DAG has no tasks: nothing to run" if not dag["tasks"] else "only EmptyOperators: nothing to run")
    notes: list[str] = [catchup_note] if catchup_note else []
    if any(t["type"] == "LatestOnlyOperator" for t in tasks.values()):
        notes.append("LatestOnlyOperator is dropped: it skips runs that are not the latest, and a Dagster schedule does not catch up on missed ticks (a backfill you launch will run everything)")
    if any(t["type"] == "ExternalTaskMarker" for t in tasks.values()):
        notes.append("ExternalTaskMarker is dropped: it only declares which tasks to clear in another DAG")

    def reaches(a: str, b: str) -> bool:
        """True if task a is upstream of task b (possibly through elided tasks)."""
        stack, seen = list(tasks[b]["upstream"]), set()
        while stack:
            x = stack.pop()
            if x == a:
                return True
            if x not in seen:
                seen.add(x)
                stack += tasks[x]["upstream"]
        return False

    keyparts: dict[str, list[str]] = {}
    rt_outlets: dict[str, list[str]] = {}                    # task -> the key of the dynamically partitioned asset it records partitions of
    shared_outlets: dict[str, list[str]] = {}                # task -> the key it shares with another DAG's producer: its own asset is `<key>/by_<dag>`, and each run also records a materialization of the shared key
    for t in real:
        keyparts[t["task_id"]] = key_from_asset(t["outlets"][0]) if t["outlets"] else [safe(dag_id)] + [safe(p) for p in t["task_id"].split(".")]
        if rt_producer and t["outlets"] and "/".join(keyparts[t["task_id"]]) in RUNTIME_PARTS:     # the step is its own asset; the partitioned asset it feeds is separate
            rt_outlets[t["task_id"]] = keyparts[t["task_id"]]
            keyparts[t["task_id"]] = [safe(dag_id)] + [safe(p) for p in t["task_id"].split(".")]
        k = "/".join(keyparts[t["task_id"]])
        if k in produced and produced[k] != dag_id:
            if CAVEATS == "off":
                raise Defer(f"{t['task_id']}: asset key {k} is already produced by DAG {produced[k]} (one producer per asset)")
            shared_outlets[t["task_id"]] = list(keyparts[t["task_id"]])
            keyparts[t["task_id"]] = [*keyparts[t["task_id"]], "by_" + safe(dag_id)]      # a second producer gets its own asset under the first one's key
            caveats.append({"task": t["task_id"], "kind": "degraded", "reason": f"the asset {k} is also produced by DAG {produced[k]}; Dagster allows one producer per asset, so this DAG's output is {k}/by_{safe(dag_id)}; "
                            f"each run of this task also records a materialization of {k}, so what depends on {k} (automation, lineage freshness) sees this DAG's updates too"})
            k = "/".join(keyparts[t["task_id"]])
    # Several tasks naming the same outlet: if they form a strict chain, the LAST one produces the asset and the earlier ones
    # become ordinary step assets. Unordered writers need an owner decision (Dagster allows one producer per asset).
    by_key: dict[str, list[str]] = {}
    for tid, kp in keyparts.items():
        by_key.setdefault("/".join(kp), []).append(tid)
    for k, tids in by_key.items():
        if len(tids) < 2:
            continue
        order = sorted(tids, key=lambda x: sum(reaches(y, x) for y in tids))        # most upstream first
        if not all(reaches(a, b) for a, b in zip(order, order[1:])):
            if CAVEATS == "off":
                raise Defer(f"tasks {sorted(tids)} update the same asset {k} but are not ordered: one producer per asset, so the owner must choose")
            for tid in order[1:]:                                   # the first keeps the asset; each other writer gets its own asset under it
                keyparts[tid] = [*keyparts[tid], "by_" + safe(tid)]
            caveats.append({"task": "", "kind": "degraded", "reason": f"tasks {sorted(tids)} update the same asset {k} without an order; Dagster allows one producer per asset, so only {order[0]} keeps it and the others write {k}/by_<task>"})
            continue
        for tid in order[:-1]:
            keyparts[tid] = [safe(dag_id)] + [safe(p) for p in tid.split(".")]
        notes.append(f"{' -> '.join(order)} all update {k}; only {order[-1]} produces the asset (the earlier steps are plain assets). "
                     "Airflow emits a dataset event after each of them; Dagster emits one, after the last.")
    cosmos_out: list[dict[str, Any]] = []
    cosmos_keys: list[list[str]] = []
    for c in cosmos_clusters:
        up = [keyparts[x] for u in c["ext_up_tasks"] for x in (eff_up(u) if u in elided else [u]) if x in keyparts] + c["ext_up_keys"]
        up = [list(k) for k in dict.fromkeys(tuple(k) for k in up)]
        cosmos_files[f"defs/{c['dir']}/defs.yaml"] = K.component_yaml(c, up)
        cosmos_files.update(c["profile"]["generated"])
        cosmos_keys += c["keys"]
        for pl in c["pools"]:
            pool_limits.setdefault(pl, None)
        if len(c["pools"]) > 1:
            caveats.append({"task": c["members"][0], "kind": "degraded", "reason": f"the Cosmos tasks use several pools {c['pools']}; the component takes one op pool, so none was applied"})
        cosmos_reqs.update(["dagster-dbt", *c["requirements"]])
        caveats += [{**cv, "task": cv["task"] or c["members"][0]} for cv in c["caveats"]]
        notes += c["notes"]
        notes.append(f"Cosmos {'DbtDag' if not c['gid'] else 'DbtTaskGroup ' + repr(c['gid'])} ({len(c['members'])} Airflow tasks) became one dbt component, defs/{c['dir']}/defs.yaml: "
                     f"{len(c['keys'])} dbt assets (one per model, seed or snapshot) with lineage between them and the tests as asset checks. The dbt project is used "
                     f"unchanged: copy it from {c['project_path']} to <package>/{c['dbt_dir']}/{c['project']}; with `dg dev` the component refreshes its manifest, in a deployment run "
                     "`dg utils refresh-defs-state` at build time")
        cosmos_out.append({"id": c["id"], "dir": c["dir"], "members": c["members"], "project": c["project"], "airflow_project_path": c["project_path"], "select": c["select"],
                           "exclude": c["exclude"], "selector": c["selector"], "cli_args": c["cli_args"], "mode": c["mode"], "retries": c["retries"], "profiles_generated": sorted(c["profile"]["generated"]), "keys": ["/".join(k) for k in c["keys"]],
                           "upstream_keys": ["/".join(k) for k in up], "profile": c["profile"]["profile"], "target": c["profile"]["target"], "environment": c["env"],
                           "test_behavior": c["test_behavior"], "prefix": c["prefix"], "pools": c["pools"]})
    consumed: set[str] = set()
    for t in real:
        consumed |= xcom_refs(t.get("op_args")) | xcom_refs(t.get("op_kwargs")) | xcom_refs(t["template_fields"])
    if pplan and pplan.get("producer"):
        consumed.add(pplan["producer"])                       # the producer returns the list the fan-out reads
    consumed |= {tid_ for (d_, tid_) in XDAG_TARGETS if d_ == dag_id}          # another DAG reads this task's return value
    own_keys = {"/".join(v) for v in keyparts.values()}
    external: set[tuple[str, ...]] = set()
    resources: set[str] = set()
    sf_resources: set[str] = set()
    shims_used: set[str] = set()
    support: dict[str, int] = {}
    blocks: list[str] = []
    cfg_used = False                                     # some asset takes the DAG's params as launchpad config
    ext_writes: dict[str, list[list[str]]] = {}          # external object or table -> the assets that write it (dagster_idioms.external_lineage)
    roots = [t["task_id"] for t in real if not eff_up(t["task_id"])]
    gates = trigger_gates(real, roots, tt, continuous, pplan, ppart, max_failed) if SENSOR_TRIGGERS in ("auto", "split") else {}
    split, split_before, split_after = split_gates(real, eff_up, tt, continuous, pplan, ppart, max_failed) if SENSOR_TRIGGERS == "split" and not gates else ({}, [], [])
    gating = {**gates, **split}
    gate_fns: dict[str, tuple[str, str]] = {}                       # gate task -> (check expression, poke settings), filled by sensor_body
    gate_keys: set[str] = set()                                     # resources the trigger sensor reads

    def ancestors(tid: str) -> list[str]:
        out: list[str] = []
        for u in eff_up(tid):
            out += [*ancestors(u), u]
        return list(dict.fromkeys(out))

    # pre-pass: which callables need the Airflow context, which tasks pull upstream values (ti.xcom_pull), which templates need dates
    resolved: dict[str, tuple[str, list[str], dict[str, Any]]] = {}
    iso_files: dict[str, str] = {}                                     # wrapper scripts of Pipes tasks, by path relative to the package (written next to runtime.py)
    isolation: dict[str, dict[str, Any]] = {}                          # task -> isolation_ops plan (virtualenv in-process, or Pipes), set while the callables are resolved
    ctx_tasks: set[str] = set()
    ti_inputs: dict[str, list[str]] = {}
    for t in real:
        tid, ty = t["task_id"], t["type"]
        meta: dict[str, Any] = {}
        if t.get("_caveat"):
            caveats.append({"task": tid, "kind": "stub", "reason": t["_caveat"], **({"attached_source": t["_attached"]} if t.get("_attached") else {})})
            resolved[tid] = (f"def _stub(*args, **kwargs):\n    # AIRFLOW-CAVEAT: {t['_caveat'][:160]!r}\n    return af_caveat({t['_caveat'][:300]!r}, skip={CAVEATS == 'skip'})\n", [], {})
            continue
        try:
            if is_custom(t):
                if unplain_ctor_args(t):
                    raise Defer(f"{tid}: constructor argument(s) {unplain_ctor_args(t)} of {t['type']} cannot be written as a plain value (the IR could only record their repr)")
                if {"handler", "output_processor"} & set(t.get("sql_args") or {}):
                    raise Defer(f"{tid}: a SQL operator with its own {sorted({'handler', 'output_processor'} & set(t['sql_args']))} ({', '.join(str(t['sql_args'][k_]) for k_ in ('handler', 'output_processor') if k_ in t['sql_args'])}): the converted step runs the provider's default handler only")
                code, sup = resolve_operator_class(t.get("operator_class"), shims_used, meta)
                resolved[tid] = (code, sup, meta)
                ctx_tasks.add(tid)
            elif ty in ISOLATED | ISOLATED_BRANCH and IS.kind_of(ty) == "venv" and not (ppart or pplan) and IS.uv_candidate(t) and (lambda r_: r_ is not None and r_[2] is None)(_try_standalone(t)):
                code, sup, _ = _try_standalone(t)                    # a virtualenv task: its own environment, built by uv when the step runs, through Dagster Pipes (isolation_ops.py)
                meta.update(_STANDALONE_META.get(tid) or {})
                iso = IS.plan(t, tid, dag["dag_id"], code, sup, meta, uv=True)
                isolation[tid] = iso
                if t.get("execution_timeout_s"):
                    soften(f"{tid}: execution_timeout on a task run in another interpreter (Pipes) is not enforced: the parent step waits for the child process", tid)
                resolved[tid] = (code, sup, meta)
            elif ty in ISOLATED | ISOLATED_BRANCH and IS.kind_of(ty) != "venv":       # a function run through Pipes: a standalone script, so it may not use the runtime's shims
                local_shims: set[str] = set()
                code, sup = resolve_callable(t.get("callable"), local_shims, meta)
                if local_shims:
                    raise Defer(f"{ty}: the callable uses Airflow names that only the converter's runtime provides {sorted(local_shims)}, which a separate environment does not have")
                if ppart or pplan:
                    raise Defer(f"{ty}: a task run in another environment is not wired into a partitioned or runtime-mapped DAG")
                try:
                    iso = IS.plan(t, tid, dag["dag_id"], code, sup, meta)
                except ValueError as e:
                    raise Defer(str(e)) from e
                isolation[tid] = iso
                if t.get("execution_timeout_s") and iso.get("spec") is not None:
                    soften(f"{tid}: execution_timeout on a task run in another interpreter (Pipes) is not enforced: the parent step waits for the child process", tid)
                resolved[tid] = (code, sup, meta)
            elif ty in BASH and bash_callable(t):                           # bash_command=fn(context, jinja_env): the function is copied and called in the step to compute the command
                code, sup = resolve_callable(bash_callable(t), shims_used, meta, context_arg=True)
                resolved[tid] = (code, sup, meta)
                ctx_tasks.add(tid)
            elif ty in PY_TASKS | BASH_DEC | BRANCH | SHORT | SENSOR_CALL:
                code, sup = resolve_callable(t.get("callable"), shims_used, meta)
                resolved[tid] = (code, sup, meta)
                if ty in ISOLATED | ISOLATED_BRANCH:                     # a virtualenv task: no equivalent in Dagster, so it runs in the project's environment
                    isolation[tid] = IS.plan(t, tid, dag["dag_id"], code, sup, meta)
        except Defer as e:
            if CAVEATS == "off" or is_custom(t):          # a custom operator class is built and called as a whole; no stub shape yet
                raise
            caveats.append({"task": tid, "kind": "stub", "reason": str(e)})
            ctx_tasks.discard(tid)
            resolved[tid] = (f"def _stub(*args, **kwargs):\n    # AIRFLOW-CAVEAT: {str(e)[:160]!r}\n    return af_caveat({str(e)[:300]!r}, skip={CAVEATS == 'skip'})\n", [], {})
        if meta.get("orm"):                  # a session call the runtime's stand-in does not serve: the task fails when it runs, so it is not a verified conversion (counted like a stub by plan.py, cutover.py and dag_spec.py)
            caveats.append({"task": tid, "kind": "stub", "residual": "orm", "reason": f"the copied code still uses the Airflow metadata-database session in ways the runtime does not mirror ({', '.join(meta['orm'])}): "
                                                                                      "only session.query(Variable | Connection) reads, from the environment; the call raises NotImplementedError when the task runs. Rewrite it with a Dagster resource, an environment variable or context.instance"})
        names, _ = jinja_vars(task_templates(t))
        if meta.get("needs_ctx") or names or ty == "TimeDeltaSensor" or (ty in CLOCK_BRANCH and (t.get("args") or {}).get("use_task_logical_date")):
            ctx_tasks.add(tid)
        if meta.get("needs_xcom") or {"ti", "task_instance"} & names:
            ti_inputs[tid] = [u for u in ancestors(tid) if u in keyparts]      # xcom_pull may name any task that ran before
            consumed |= set(ti_inputs[tid])
    iso_reqs: dict[str, list[str]] = {}                               # virtualenv task -> its requirements (they join the project's)
    for tid_, iso_ in isolation.items():
        for c_ in iso_["caveats"]:
            soften(c_, tid_)
        notes.extend(iso_["notes"])
        if iso_["requirements"]:
            iso_reqs[tid_] = iso_["requirements"]
    if iso_reqs:                                                       # requirements that cannot live in one environment, or that clash with Dagster's own
        for msg_ in IS.req_conflicts([(f"{dag['dag_id']}.{k_}", r_) for k_, v_ in iso_reqs.items() for r_ in v_], IS.dagster_requirements()):
            soften(f"{msg_}: Dagster runs these tasks in ONE environment (there is no per-task virtualenv), so move one of them to a separate Dagster code location "
                   "(its own environment or container) or run it on a pre-built interpreter with Dagster Pipes", "")
    map_fns: dict[str, list[str]] = {}                                # mapped task -> names of its `.map(f)` functions, in source order
    map_blocks: list[str] = []
    for tid, m_ in ((gplan or {}).get("mapped") or {}).items():
        def collect(sp: Any, tid: str = tid) -> None:
            if sp[0] == "map":
                collect(sp[1])
                for info in sp[2]:
                    code, sup = resolve_callable(info, shims_used, {})
                    for sline in sup:
                        support.setdefault(sline, len(support))
                    nm = f"_af_map_{safe(tid)}_{len(map_fns.setdefault(tid, []))}"
                    map_fns[tid].append(nm)
                    map_blocks.append(re.sub(r"^def\s+\w+", f"def {nm}", code, count=1))
            elif sp[0] in ("concat", "zip"):
                for q in sp[1]:
                    collect(q)
        for _, v in m_["srcs"].items():
            if v[0] == "expr":
                collect(v[1])
    cb_code: dict[str, list[tuple[str, str]]] = {}                 # task -> [(kind, function name)] and the generated adapters
    dag_cb: list[tuple[str, str]] = []                             # DAG-level callbacks: (kind, function name), run in run-status sensors
    cb_blocks: list[str] = []
    notifier_classes: set[str] = set()

    def copy_callback(info: Any, fn_name: str, owner: str, kind: str) -> bool:
        """Write one callback (a function, or a notifier instance) as `fn_name`; False (with a degraded caveat) when it cannot be copied."""
        try:
            if info and info.get("notifier"):                      # `on_failure_callback=MyNotifier()`: the class (BaseNotifier is a runtime shim) and an instance with the state it had
                n_ = info["notifier"]
                body_src, sup_ = resolve_operator_class(n_["class"], shims_used, {}, entry="notify", base="BaseNotifier")
                cname = n_["class"]["name"]
                for sline in sup_:
                    support.setdefault(sline, len(support))
                if cname not in notifier_classes:
                    notifier_classes.add(cname)
                    cb_blocks.append(body_src)
                cb_blocks.append(f"{fn_name} = {cname}.__new__({cname})\n{fn_name}.__dict__.update({{{', '.join(f'{k!r}: {v}' for k, v in n_['state'].items())}}})")
                if n_.get("state_dropped"):
                    caveats.append({"task": owner, "kind": "degraded", "reason": f"{kind}: notifier {cname} attributes {n_['state_dropped']} are not plain values and were not copied (its __init__ is not run)"})
                return True
            code, sup = resolve_callable(info, shims_used, {}, context_arg=True)
        except Defer as e:
            if CAVEATS == "off":
                raise
            caveats.append({"task": owner, "kind": "degraded", "reason": f"{kind} could not be copied and was dropped: {e}"})
            return False
        for sline in sup:
            support.setdefault(sline, len(support))
        cb_blocks.append(re.sub(r"^def\s+\w+", f"def {fn_name}", code, count=1))
        return True

    shared_cb: dict[str, str] = {}                                # one copy of a callback that several tasks (or kinds) share: `default_args={"on_failure_callback": f}` is one function, not one per task

    def shared_cb_name(info: Any, kind: str) -> str:
        base = "_af_cb_" + safe(((info or {}).get("notifier") or {}).get("class", {}).get("name") or (info or {}).get("name") or kind)
        name, n_ = base, 1
        while name in shared_cb.values():
            n_ += 1
            name = f"{base}_{n_}"
        return name

    for t in real:
        for kind, fns in (t.get("callback_fns") or {}).items():
            for k, info in enumerate(fns):
                ck = json.dumps(info, sort_keys=True, default=str)
                if ck in shared_cb:
                    cb_code.setdefault(t["task_id"], []).append((kind, shared_cb[ck]))
                    continue
                fn_name = shared_cb_name(info, kind)
                if copy_callback(info, fn_name, t["task_id"], kind):
                    shared_cb[ck] = fn_name
                    cb_code.setdefault(t["task_id"], []).append((kind, fn_name))
    for kind, fns in (dag.get("callback_fns") or {}).items():
        for k, info in enumerate(fns):
            fn_name = f"_af_dagcb_{safe(dag_id)}_{kind[3:-9]}_{k}"
            if copy_callback(info, fn_name, "", kind):
                dag_cb.append((kind, fn_name))
    if dag_cb:
        notes.append("DAG-level callbacks run in run-status sensors on this DAG's job (" + ", ".join(sorted({k_ for k_, _ in dag_cb})) + "): they need the sensor daemon, run after the run ends rather than inside it, "
                     "and receive a minimal context (dag, dag_run, run_id, logical_date, reason, exception message; no task instance)")
    if cb_code:
        notes.append("task callbacks: on_execute_callback is called at the start of each attempt; on_success/on_failure/on_retry through " + ("a wrapper around each graph op (`af_task_callbacks`, on_skipped too)" if gplan else "`@on_hooks` (on_skipped through `af_task_callbacks`)") + "; ti.state is set to 'running', 'success', 'failed' or "
                     "'up_for_retry' (Airflow's own transient states such as 'scheduled' are not reproduced); notifier instances run through a plain `BaseNotifier` shim (their template_fields are not rendered)")
    uses_ctx = bool(ctx_tasks)
    if gplan and any(ti_inputs.values()):
        if CAVEATS == "off" and any(tid_ in {m_ for G_ in (gplan.get("groups") or {}).values() for m_ in G_["members"]} and ups_ for tid_, ups_ in ti_inputs.items()):
            raise Defer("a mapped task group where a member pulls XComs by task id (not converted yet)")
        grouped_ = {m_ for G_ in (gplan.get("groups") or {}).values() for m_ in G_["members"]}
        for tid_, ups_ in list(ti_inputs.items()):                  # a task that pulls by id outside a mapped group is wired to the producers' values; one inside a group stays a stub
            if ups_ and tid_ in grouped_:
                reason_ = "the callable pulls XComs by task id (ti.xcom_pull) inside a mapped task group, which the graph form does not rebuild yet"
                caveats.append({"task": tid_, "kind": "stub", "reason": reason_})
                resolved[tid_] = (f"def _stub(*args, **kwargs):\n    # AIRFLOW-CAVEAT: {reason_!r}\n    return af_caveat({reason_!r}, skip={CAVEATS == 'skip'})\n", [], {})
                ctx_tasks.discard(tid_)
                ti_inputs[tid_] = []
    if pplan and (uses_ctx or any(resolved[x][2].get("needs_ti") for x in pplan["args"] if x in resolved)):
        raise Defer("dynamic task mapping where a callable uses the task context or pulls XComs (not converted yet)")
    dag_params = dict(dag.get("params") or {})
    cfg_ = DI.params_config(dag_id, dag_params)                  # dagster_idioms.py: the DAG's params as launchpad config (unset fields keep the DAG's defaults)
    if tt.get("cron") and any("following_schedule" in str((t_.get("callable") or {}).get("source") or "") for t_ in tasks.values()):      # `dag.following_schedule(...)` in a callable: the cron expression travels to the context under a reserved key
        dag_params["__schedule__"] = {"cron": tt["cron"], "timezone": tt.get("timezone") or "UTC"}
    if USER_MACROS:                                              # `user_defined_macros={"my_json": ...}`: names a template may use, carried to af_context under a reserved key
        dag_params["__macros__"] = dict(dag["user_defined_macros"])
    graph_outs: list[str] = []

    prov_conns: dict[str, str] = {}                              # connection id -> kind of the provider operators that use it (listed in the report)
    prov_reqs: set[str] = set()
    reg_conns: dict[str, dict[str, Any]] = {}                     # registry resource key -> what it reads (names only), for the report

    def prov_for(t: dict[str, Any], params: dict[str, str], ctxn: str | None) -> "P.Prov":
        """The body of a provider operator (see provider_ops.py), with its connection and the packages it needs recorded.

        With `--service-calls registry` (the default) an operator that has a registry resource plan (registry_map.py: Databricks jobs and SQL, HTTP, SQL URL, SMTP, Slack, SSH,
        Lambda, Spark, ...) calls that registry resource, registered once in defs/registry_resources/defs.yaml, instead of the plain-Python shim: the generated module keeps
        what the components route cannot carry (pools, callbacks, retries, XCom, SLAs) and the service call is still a registry component. No plan, or a plan refused for these
        arguments, keeps the shim and the report says why."""
        ex_ = lambda v: expr(v, params, ctxn)
        if SERVICE_CALLS == "registry":
            plan, why = RM.plan_or_reason(t, ex_)
            if plan is not None and REG_RESOURCES.get(plan.resource_key, (plan.resource_type, plan.attrs)) == (plan.resource_type, plan.attrs):
                REG_RESOURCES[plan.resource_key] = (plan.resource_type, plan.attrs)
                rid = RM.RESOURCE_TYPE_IDS[plan.resource_type]
                prov_reqs.update([RM.DCC_REQUIREMENT, *plan.requirements])
                reg_conns[plan.resource_key] = {"kind": rid, "environment": list(plan.conn_env), "read_by": "registry resource in defs/registry_resources/defs.yaml"}
                for c_ in [*plan.caveats, f"service call through the registry resource {rid} (key {plan.resource_key!r}); run only against recording fakes or local stand-ins by the converter's tests, "
                           "check it in a dev or staging workspace (reference/safe-validation.md)"]:
                    item = {"task": t["task_id"], "kind": "degraded", "reason": f"registry resource {rid}: {c_}"}
                    if item not in caveats:
                        caveats.append(item)
                body = plan.body if "\n" in plan.body or plan.body.startswith("return ") else "return " + plan.body
                if t.get("_dp_fold"):                                     # a Dataproc lifecycle folded into this job step (collapse_for_python): create before it, delete in a finally after it
                    folded_ = dp_fold_body(t, body, ex_)
                    if folded_ is None:
                        raise Defer("a folded Dataproc lifecycle whose create or delete has no registry plan")
                    body = folded_[0]
                    for c_ in [*dict.fromkeys(folded_[1]), "Dataproc cluster lifecycle collapsed into this step: the cluster is created before the job and deleted after it (`ephemeral_cluster` for one job, a `finally` for several); the create/delete tasks "
                               + ", ".join(f"`{x['task_id']}`" for x in (t["_dp_fold"].get(k) for k in ("create", "delete")) if x) + " are not separate assets"]:
                        item = {"task": t["task_id"], "kind": "degraded", "reason": c_}
                        if item not in caveats:
                            caveats.append(item)
                return P.Prov(body, "registry", plan.resource_key, resource=True, kinds_tag=rid.split("_resource")[0].split("_")[0], check=plan.check)
            if why:
                item = {"task": t["task_id"], "kind": "degraded", "reason": f"registry resource not used for this task: {why}; the plain-Python shim carries the call"}
                if item not in caveats:
                    caveats.append(item)
        pv = P.handler_for(t).build(t, ex_)
        if pv.conn and not (prov_conns.get(pv.conn) in P.RESOURCE_KINDS and pv.kind not in P.RESOURCE_KINDS):
            prov_conns[pv.conn] = pv.kind                          # one connection used by a resource kind (Databricks jobs) and an env kind (Databricks SQL) keeps the resource
        prov_reqs.update(P.REQUIREMENTS.get(pv.kind, []))
        if pv.kind == "sql" and "split=True" in pv.stmt:           # split_statements=True: the step splits the text with sqlparse
            prov_reqs.add("sqlparse")
        return pv

    def custom_body(t: dict[str, Any], ctx_line: str, params: dict[str, str] | None = None, mapped: bool = False) -> str:
        """A user-defined operator: its copied class, created with the operator's own arguments, then execute(context)."""
        code, sup, _ = resolved[t["task_id"]]
        for sline in sup:
            support.setdefault(sline, len(support))
        support.setdefault(code, len(support))
        args = {k: v for k, v in (t.get("args") or {}).items() if k not in ("task_id",)}
        if SQL_BASES & set((t.get("operator_class") or {}).get("mro") or []):         # a user operator on the common-sql classes: their constructor settings (sql, parameters, ...) are template fields or `sql_args`, not the subclass's own parameters
            tf_ = {**(t.get("template_fields") or {}), **{k: v for k, v in (t.get("template_files") or {}).items() if k == "sql"}}
            blob_ = code + "\n".join(sup)
            for k in ("sql", "parameters", "hook_params", "database", "conn_id"):
                if k in tf_ and k not in args and tf_[k] not in (None, {}) and not (k == "conn_id" and re.search(r"\bconn_id\s*=", blob_)):      # a conn_id the subclass sets itself is not passed twice
                    args[k] = tf_[k]
            args.update({k: v for k, v in (t.get("sql_args") or {}).items() if k not in args and k not in ("handler", "output_processor")})
        special = any(isinstance(x, dict) and ({"datetime", "time", "seconds", "object_storage_path", "xcom_from", "group_arg"} & set(x)) for v in args.values() for x in _walk_values(v))
        base = "{" + ", ".join(f"{k!r}: {ctor_expr(v, params or {})}" for k, v in args.items()) + "}" if special else repr(args)
        kw = f"**{{**{base}, **combo}}" if mapped else f"**{base}"        # a mapped operator: the fixed (partial) arguments with this item's
        return ctx_line + f"    op = {t['operator_class']['name']}(task_id={t['task_id']!r}, {kw})\n    return run_operator(op, ctx)"

    def sensor_body(t: dict[str, Any], params: dict[str, str], ctxn: str | None, call_inner: str | None = None) -> str:
        """A sensor as a polling step: Airflow's default `poke` loop (check, give up after the timeout, sleep poke_interval)."""
        ty, tid, tf, a, sn = t["type"], t["task_id"], t["template_fields"], t.get("args") or {}, t.get("sensor") or {}
        tzn = tz_name(tt["timezone"]) if tt.get("timezone") else "UTC"
        setup = ""
        if ty in SENSOR_CALL:
            check = call_inner
        elif ty in P.SENSOR_TYPES:                                     # HttpSensor, SqlSensor
            pv_ = prov_for(t, params, ctxn)
            if pv_.kind == "registry" and not pv_.check:               # a registry plan that writes the whole poke loop itself
                return setup + "\n".join(f"    {ln}" for ln in pv_.stmt.split("\n"))
            check = pv_.check if pv_.kind == "registry" else pv_.stmt
            if tid in gating and pv_.resource:
                gate_keys.add(pv_.conn)
        elif ty in DATETIME_SENSORS:                                   # DateTimeSensor: wait until the (rendered) target time
            check = f"af_utcnow() > af_parse_target({expr(tf.get('target_time'), params, ctxn)})"
        elif ty == "BashSensor":
            check = f"bash_sensor({expr(tf.get('bash_command'), params, ctxn)}, {tf.get('env')!r}, {a.get('retry_exit_code')!r})"
        elif ty == "FileSensor":
            check = f"file_sensor({expr(tf.get('filepath'), params, ctxn)}, {bool(a.get('recursive'))!r}, {a.get('fs_conn_id') or 'fs_default'!r})"
        elif ty == "TimeSensor":
            import datetime as _d
            import zoneinfo
            if sn.get("target_clock"):                                    # the source computes the target from the clock: fixed once, when this module is imported (Airflow: when the DAG file is parsed)
                support.setdefault(f"_AF_TARGET_{safe(tid)} = af_utcnow() + af_timedelta(seconds={sn['target_clock']['offset_seconds']!r})      # source: {sn['target_clock']['expr']}", len(support))
                setup = f"    target = _AF_TARGET_{safe(tid)}\n"
            else:
                target = _d.datetime.fromisoformat(sn["target_datetime"]).astimezone(zoneinfo.ZoneInfo(tzn)).time().isoformat()
                setup = f"    target = time_sensor_target({target!r}, {tzn!r})\n"
            check = "af_utcnow() > target"
        else:                                                          # TimeDeltaSensor
            d = a.get("delta")
            seconds = d["seconds"] if isinstance(d, dict) else int(d) * 60
            check = f"af_utcnow() > ctx['data_interval_end'] + af_timedelta(seconds={seconds!r})"
        poke = f"{sn.get('poke_interval', 60.0)!r}, {sn.get('timeout', 604800.0)!r}, {bool(sn.get('soft_fail'))!r}"
        if tid in gating and not any(x_ in str(check) for x_ in ("af_pipes_run(", "af_caveat(", "combo", "item")):      # the DAG's trigger sensor checks this before the run starts; a manual launch still polls
            gate_fns[tid] = (check, poke)
            return setup + f"    return af_sensor_gate(context, {tid!r}, lambda: {check}, {poke})"
        return setup + f"    return af_poke(context, lambda: {check}, {poke})"

    def emit_graph() -> None:
        """One graph asset for the whole DAG: every task is an op, a mapped task a mapped op, a task after it gets the collected list."""
        order: list[str] = []
        seen_t: set[str] = set()
        groups = gplan.get("groups") or {}                                 # mapped task groups: their member steps are written together, as the body of one graph
        grp_of = {m_: g_ for g_, G_ in groups.items() for m_ in G_["members"]}
        for G_ in groups.values():
            G_.update(lines=[], val={}, ext={}, done=[])

        def visit(x: str) -> None:
            if x in seen_t:
                return
            g_ = grp_of.get(x)
            if g_ is not None and x not in seen_t:
                G_ = groups[g_]
                for m_ in G_["members"]:
                    for u in eff_up(m_):
                        if grp_of.get(u) != g_:
                            visit(u)
                for v_ in G_["srcs"].values():
                    if v_[0] == "task":
                        visit(v_[1])

                def inner(y: str) -> None:
                    if y in seen_t:
                        return
                    seen_t.add(y)
                    for u in eff_up(y):
                        if grp_of.get(u) == g_:
                            inner(u)
                    order.append(y)
                for m_ in G_["members"]:
                    inner(m_)
                return
            seen_t.add(x)
            for u in eff_up(x):
                visit(u)
            order.append(x)
        for t in real:
            visit(t["task_id"])
        mp = gplan["mapped"]
        fail_aware = any(tasks[x]["trigger_rule"] in GATE_RULES - PLAIN_RULES for x in order) or bool(groups)     # a failure must not stop the steps that react to it; inside a mapped task group a failed member is a value, so the group's other members keep their own states
        idx = {tid: i for i, tid in enumerate(order)}
        ops: list[str] = []
        lines: list[str] = []
        outs: dict[str, str] = {}
        val: dict[str, str] = {}          # task -> variable holding its value (a collected list for a mapped task)
        dyn: dict[str, str] = {}          # mapped task -> variable holding its dynamic output
        def emit_group(g_: str, i_: int) -> None:
            """The whole mapped task group: fan-out over its items, the member steps as a graph mapped over them, the collected results, one value per member (a list over the items)."""
            G_ = groups[g_]
            gn = safe(dag_id) + "__" + safe(g_)
            members = G_["members"]
            names = list(G_["srcs"])
            leaf = [v_[1] for v_ in G_["srcs"].values() if v_[0] == "task"]
            leaf = list(dict.fromkeys(leaf))
            fp = [f"src_{k}" for k in range(len(leaf))]
            lists = ", ".join(repr(v_[1]) if v_[0] == "lit" else fp[leaf.index(v_[1])] for v_ in G_["srcs"].values())
            if G_["mode"] == "kwargs":
                item_loop = "    for n, vals in enumerate(lists[0]):\n        yield dg.DynamicOutput(dict(vals), mapping_key=f'i{n}')\n"
            else:
                item_loop = (f"    for n, vals in enumerate(itertools.product(*lists)):\n        yield dg.DynamicOutput(dict(zip({names!r}, vals)), mapping_key=f'i{{n}}')\n")
            ops.append(f"@dg.op(name={gn + '__fan'!r}, out=dg.DynamicOut())\ndef fan_{safe(g_)}({', '.join(fp)}):\n"
                       f"    srcs = [{', '.join(fp)}]\n"
                       "    if any(isinstance(x, Skipped) for x in srcs):\n        return\n"
                       "    if not all(isinstance(x, (list, tuple)) for x in srcs):\n        raise dg.Failure(description='expected a list of items to map over')\n"
                       f"    lists = [{lists}]\n"
                       "    if not all(isinstance(x, (list, tuple)) for x in lists):\n        raise dg.Failure(description='expected a list of items to map over')\n" + item_loop)
            mv = [G_["val"][m_] for m_ in members]
            ops.append(f"@dg.op(name={gn + '__pack'!r})\ndef pack_{safe(g_)}({', '.join(f'm_{k}' for k in range(len(members)))}):\n"
                       f"    return {{{', '.join(f'{m_!r}: m_{k}' for k, m_ in enumerate(members))}}}\n")
            ext = list(G_["ext"].items())
            ops.append(f"@dg.graph(name={gn + '__body'!r})\ndef group_{safe(g_)}({', '.join(['gitem'] + [e for _, e in ext])}):\n"
                       + "\n".join(G_["lines"]) + f"\n    return pack_{safe(g_)}({', '.join(mv)})\n")
            ops.append(f"@dg.op(name={gn + '__collect'!r})\ndef collect_{safe(g_)}(context, items):\n"
                       "    items = list(items)\n    return items if items else af_skip(context, False)      # Airflow skips a mapped task group that expands to nothing\n")
            for k, m_ in enumerate(members):
                ops.append(f"@dg.op(name={gn + '__pick_' + safe(m_)!r})\ndef pick_{safe(g_)}_{k}(context, results):\n"
                           "    if isinstance(results, Skipped):\n        return results                                    # an empty expansion: the group and what follows are skipped\n"
                           f"    vals = [None if isinstance(r[{m_!r}], Skipped) else r[{m_!r}] for r in results]      # the member's value over the items: Airflow's XCom list of its mapped instances\n"
                           "    if any(isinstance(v, Failed) for v in vals):                    # the member's own state: a failed instance fails it, whatever its siblings did\n"
                           "        context.add_output_metadata({'airflow/state': 'failed'})\n"
                           "    elif vals and all(isinstance(v, UpstreamFailed) for v in vals):\n"
                           "        context.add_output_metadata({'airflow/state': 'upstream_failed'})\n"
                           "    return vals\n")
            fan_args = ", ".join(val[x] for x in leaf)
            ext_args = "".join(f", {val[u]}" for u, _ in ext)
            lines.append(f"    gd{i_} = fan_{safe(g_)}({fan_args}).map(lambda item: group_{safe(g_)}(item{ext_args}))")
            lines.append(f"    gr{i_} = collect_{safe(g_)}(gd{i_}.collect())")
            for k, m_ in enumerate(members):
                lines.append(f"    v{idx[m_]} = pick_{safe(g_)}_{k}(gr{i_})")
                val[m_] = f"v{idx[m_]}"

        for tid in order:
            t = tasks[tid]
            ty = t["type"]
            ups = [u for u in eff_up(tid) if u in keyparts]
            i = idx[tid]
            g = grp_of.get(tid)
            if g is not None:                                           # a member of a mapped task group: written into the group's body, its outside inputs passed in
                G = groups[g]
                for u in ups:
                    if grp_of.get(u) != g and u not in G["ext"]:
                        G["ext"][u] = f"ext_{len(G['ext'])}"
                        G["val"][u] = G["ext"][u]
                saved_ctx = (lines, val)
                lines, val = G["lines"], G["val"]
                GROUP_ITEM[0] = "gitem"
            fname = safe("op_" + tid)
            deco = [f"name={safe(dag_id) + '__' + safe(tid)!r}"]
            if tid in per_run_limits:
                deco.append(f"tags={{'airflow/task': {dag_id + '.' + tid!r}}}")
            if t["retries"]:                                            # declared even when a failure guard (fail_aware) raises the RetryRequested itself: the policy then states the same limit and delay
                deco.append(f"retry_policy=dg.RetryPolicy(max_retries={t['retries']}, delay={retry_delay_s(t)}{', backoff=dg.Backoff.EXPONENTIAL' if t.get('retry_exponential_backoff') else ''})")
            if t["pool"]:
                deco.append(f"pool={t['pool']!r}")
            elif f"{safe(dag_id)}__{safe(tid)}" in pool_limits:
                deco.append(f"pool={safe(dag_id) + '__' + safe(tid)!r}")
            m = mp.get(tid)
            src_tasks = {x for v in m["srcs"].values() for x in src_leaves(v)} if m else set()
            extras = [u for u in ups if u not in src_tasks]
            params = {u: f"in_{k}" for k, u in enumerate(extras if m else ups)}
            pulls = [u for u in ti_inputs.get(tid, []) if g is None and u not in ups and u in val and u in keyparts]      # `ti.xcom_pull(task_ids=...)` of a task that is not a direct upstream: its value is wired in too (it is not part of the skip logic)
            pparams = {u: f"pl_{k}" for k, u in enumerate(pulls)}
            ctxn = "ctx" if tid in ctx_tasks else None
            ctx_line = (f"    ctx = af_context(context, {dag_id!r}, {tid!r}, {({**dag_params, **(t.get('params') or {})})!r}, "
                        "{" + ", ".join(f"{u!r}: {v_}" for u, v_ in {**params, **pparams}.items()) + "}"
                        + (", keys=" + repr({u: keyparts[u] for u in ti_inputs[tid] if u in keyparts}) if ti_inputs.get(tid) else "") + ")\n") if ctxn else ""
            sig = (["context: dg.OpExecutionContext"] + (["gitem"] if g is not None else []) + (["item"] if m else []) + list(params.values()) + list(pparams.values()))
            if m:
                single = len(m["srcs"]) == 1
                kwexpr = ({"kw": f"{{{list(m['srcs'])[0]!r}: item}}", "opargs": f"{{{list(m['srcs'])[0]!r}: item}}", "args": "{}", "kwargs": "dict(item)"}[m["mode"]] if single else "dict(item)")
                combo = f"    combo = {kwexpr}\n"
            if is_custom(t):
                body = (combo if m else "") + custom_body(t, ctx_line, params, mapped=bool(m))
            elif ty in SENSORS - SENSOR_CALL:
                if ty in P.SENSOR_TYPES and prov_for(t, params, ctxn).resource:
                    deco.append(f"required_resource_keys={{{prov_for(t, params, ctxn).conn!r}}}")
                body = ctx_line + sensor_body(t, params, ctxn)
            elif ty in PY_TASKS | BASH_DEC | BRANCH | SHORT | SENSOR_CALL:
                code, sup, meta = resolved[tid]
                iso = isolation.get(tid)
                pyname = "_af_" + safe(tid)
                if iso and iso["spec"] is not None:                    # run through Pipes: the function lives in a script, the op only calls the client
                    iso_files[iso["script"][0]] = iso["script"][1]
                    ops.append(f"_AF_PIPES_{safe(tid)} = {iso['spec']!r}\n")
                else:
                    for sline in sup:
                        support.setdefault(sline, len(support))
                    ops.append(re.sub(r"^(async\s+)?def\s+\w+", lambda mm: f"{mm.group(1) or ''}def {pyname}", code, count=1) + "\n")
                    if meta.get("python_callable"):
                        ops.append(f"{pyname} = af_keep_source({pyname}, **{meta['python_callable']!r})\n")
                    if meta.get("async"):
                        ops.append(f"{pyname} = af_sync({pyname})\n")
                    if t.get("execution_timeout_s") and ty in PY_TASKS | BRANCH | SHORT:
                        ops.append(f"{pyname} = af_timeout({pyname}, {t['execution_timeout_s']!r}, {tid!r})\n")
                    for run_, cond_ in meta.get("conds") or []:
                        ops.append(f"{pyname} = af_run_if({pyname}, {cond_}, run={run_!r})\n")
                    if iso and iso["env_vars"]:
                        ops.append(f"{pyname} = af_with_env({pyname}, {iso['env_vars']!r})\n")
                if m:
                    fixed_ = f"{{**{m['fixed']!r}, " + "".join(f"{n_!r}: af_data({params[u_]}), " for n_, u_ in (m.get("fixed_xcom") or {}).items() if u_ in params) + "}"       # fixed values, and the outputs of the tasks a `.partial(x=task())` names
                    kw = f"{{**{fixed_}, **combo.get('op_kwargs', {{}})}}" if m["mode"] == "opargs" else f"{{**{fixed_}, **combo}}"
                    posl = "list(item)" if m["mode"] == "args" else "list(combo.get('op_args', ()))" if m["mode"] == "opargs" else "[]"
                    inner = (f"call_with_context({pyname}, {posl}, {kw}, ctx)" if meta.get("needs_ctx")
                             else f"af_pipes_run(context, _AF_PIPES_{safe(tid)}, {posl}, {kw}, op=True)" if iso and iso["spec"] is not None
                             else f"{pyname}(*{posl}, **{kw})")
                else:
                    try:
                        pos = [expr(a, params, ctxn) for a in (t.get("op_args") or [])]
                        kws = {k: expr(v, params, ctxn) for k, v in (t.get("op_kwargs") or {}).items()}
                        if isinstance((t.get("template_fields") or {}).get("templates_dict"), dict) and ("templates_dict" in str((t.get("callable") or {}).get("params", "")) or "templates_dict" in str((t.get("callable") or {}).get("source", ""))):
                            kws["templates_dict"] = expr(t["template_fields"]["templates_dict"], params, ctxn)      # rendered templates handed to the callable
                        asset_fn_kwargs(t, kws)
                        if not meta.get("needs_ctx"):
                            kws = named_kwargs(kws, meta, len(pos))
                        inner = (f"call_with_context({pyname}, [{', '.join(pos)}], {{{', '.join(f'{k!r}: {v}' for k, v in kws.items())}}}, ctx)"
                                 if meta.get("needs_ctx") else
                                 f"af_pipes_run(context, _AF_PIPES_{safe(tid)}, [{', '.join(pos)}], {{{', '.join(f'{k!r}: {v}' for k, v in kws.items())}}}, op=True)" if iso and iso["spec"] is not None
                                 else f"{pyname}(" + ", ".join(pos + [f"{k}={v}" for k, v in kws.items()]) + ")")
                    except Defer as e:
                        if CAVEATS == "off":
                            raise
                        caveats.append({"task": tid, "kind": "stub", "reason": str(e)})
                        inner = f"af_caveat({str(e)[:300]!r}, skip={CAVEATS == 'skip'})"      # AIRFLOW-CAVEAT: the call's arguments could not be wired
                if ty in BASH_DEC:
                    body = ((combo if m else "") + (ctx_line or f"    ctx = af_context(context, {dag_id!r}, {tid!r}, {({**dag_params, **(t.get('params') or {})})!r}, {{}})\n") + f"    cmd = {inner}\n    if not isinstance(cmd, str) or not cmd.strip():\n"
                            "        raise dg.Failure(description='@task.bash must return a non-empty command string')\n"
                            + "    if '{{' in cmd or '{%' in cmd:                      # Airflow renders the command a @task.bash returns as a template\n        cmd = render(ctx, cmd)\n" +
                            f"    return run_shell(context, cmd, env={t['template_fields'].get('env')!r}, cwd={t['template_fields'].get('cwd')!r}, timeout={t.get('execution_timeout_s')!r}{', xcom_json=True' if AF_MAJOR >= 3 else ''}{skx(t)})")
                elif ty in SENSOR_CALL:
                    body = ctx_line + sensor_body(t, params, ctxn, inner)
                elif ty in BRANCH:
                    body = ctx_line + f"    return BranchResult({inner})"
                elif ty in SHORT:
                    body = ctx_line + f"    return bool({inner})"      # the value is the plain bool Airflow records; downstream gates read short-circuit-ness from the graph (sc=)"
                else:
                    body = (combo if m else "") + ctx_line + f"    return {inner}"
            elif ty in S3_OPS and m:                                        # a mapped provider operator: the fixed arguments merged with the item's, at run time
                conn = (t.get("args") or {}).get("partial_kwargs", {}).get("aws_conn_id") or "aws_default"
                resources.add(conn)
                deco.append(f"required_resource_keys={{{conn!r}}}")
                body = (combo + ctx_line + f"    client = getattr(context.resources, {conn!r})\n"
                        f"    return af_s3_mapped(client, {ty!r}, {{**{mapped_base(t)!r}, **combo}})")
            elif ty in SNOWFLAKE_OPS and m:
                base = mapped_base(t)
                conn = base.get("snowflake_conn_id") or base.get("conn_id") or "snowflake_default"
                ov = {k: base.get(k) for k in ("warehouse", "database", "role", "schema") if base.get(k)}
                sf_resources.add(conn)
                deco.append(f"required_resource_keys={{{conn!r}}}")
                body = combo + ctx_line + f"    af_snowflake_mapped(context, {ty!r}, {conn!r}, {ov!r}, {{**{base!r}, **combo}})\n    return None"
            elif ty in S3_OPS:
                stmt, conn = s3_call(t, params, ctxn)
                resources.add(conn)
                deco.append(f"required_resource_keys={{{conn!r}}}")
                body = ctx_line + f"    client = getattr(context.resources, {conn!r})     # dagster-aws attaches the boto client\n    " + (stmt if stmt.startswith("return") else f"{stmt}\n    return None")
            elif ty in SNOWFLAKE_OPS:
                stmt, conn = snowflake_call(t, ctxn)
                sf_resources.add(conn)
                deco.append(f"required_resource_keys={{{conn!r}}}")
                body = ctx_line + f"    {stmt}\n    return None"
            elif ty in PROV_STEPS or registry_only(t):
                pv = prov_for(t, params, ctxn)
                if pv.resource:
                    deco.append(f"required_resource_keys={{{pv.conn!r}}}")
                body = ctx_line + "".join(f"    {ln}\n" for ln in pv.stmt.split("\n")) + ("" if pv.stmt.startswith("return") else "    return None")
            elif ty in ELIDED:
                body = "    return None"
            elif ty in CLOCK_BRANCH:
                a = t.get("args") or {}
                yes, no = a.get("follow_task_ids_if_true"), a.get("follow_task_ids_if_false")
                logical = bool(a.get("use_task_logical_date"))
                tzn = tz_name(tt["timezone"]) if tt.get("timezone") else "UTC"

                def lit(v):
                    if v is None:
                        return "None"
                    if isinstance(v, dict) and "datetime" in v:
                        return f"af_datetime.fromisoformat({v['datetime']!r})"
                    if isinstance(v, dict) and "time" in v:
                        return f"af_time.fromisoformat({v['time']!r})"
                    raise Defer(f"{tid}: a branch bound this converter cannot read ({v!r})")
                if ty == "BranchDateTimeOperator":
                    call = f"branch_datetime({'ctx' if logical else 'None'}, {lit(a.get('target_lower'))}, {lit(a.get('target_upper'))}, {yes!r}, {no!r}, {tzn!r})"
                else:
                    call = f"branch_weekday({'ctx' if logical else 'None'}, {a.get('week_day')!r}, {yes!r}, {no!r}, {tzn!r})"
                body = ctx_line + f"    return BranchResult({call})"
            else:                                                       # BashOperator
                if m:
                    part = m["partial"]
                    body = (combo + f"    cmd = combo.get('bash_command', {part.get('bash_command')!r})\n"
                            f"    if not isinstance(cmd, str) or '{{{{' in cmd:\n"
                            f"        raise dg.Failure(description='a mapped command is run as written; templates inside mapped values are not rendered')\n"
                            f"    return run_shell(context, cmd, env=combo.get('env', {part.get('env')!r}), cwd=combo.get('cwd', {part.get('cwd')!r}), "
                            f"timeout={t.get('execution_timeout_s')!r}{', xcom_json=True' if AF_MAJOR >= 3 else ''}{skx(t)})")
                elif (dcall := dbt_step_call(t)) is not None:             # `dbt <command> ...`: dbt_command_resource's run(), the command line parsed into its fields (templates rendered as for any other task)
                    body = ctx_line + "    return " + dbt_call_expr(t, dcall, params, ctxn)
                else:
                    cmd = (t.get("template_files") or {}).get("bash_command") or t["template_fields"].get("bash_command")
                    if not isinstance(cmd, str):
                        raise Defer(f"{tid}: bash_command is not a string")
                    env = t["template_fields"].get("env")
                    body = (ctx_line + f"    return run_shell(context, {expr(cmd, params, ctxn)}, env={expr(env, params, ctxn) if env else 'None'}, "
                            f"cwd={expr(t['template_fields'].get('cwd'), params, ctxn)}, timeout={t.get('execution_timeout_s')!r}{', xcom_json=True' if AF_MAJOR >= 3 else ''}{skx(t)})")
            if ty in BASH | BASH_DEC and t.get("do_xcom_push") is False:      # nothing is pushed: the value downstream is None
                body = body.replace("return run_shell(", "run_shell(").replace("return af_dbt_command(", "af_dbt_command(") + "\n    return None"
            if cb_code.get(tid) and not t.get("_caveat"):               # task callbacks in a graph op: the body runs inside af_task_callbacks (on_execute before; on_success / on_failure / on_retry / on_skipped by outcome)
                kinds_ = {}
                for k_, fn_ in cb_code[tid]:
                    kinds_.setdefault(k_, []).append(fn_)       # pre_execute / post_execute too: af_task_callbacks runs them in Airflow's order (pre_execute, on_execute_callback, body, post_execute)
                if kinds_:
                    inner_cb = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
                    body = ("    def _cb_run():\n" + inner_cb + f"\n    return af_task_callbacks(context, _cb_run, {dag_id!r}, {tid!r}, {({**dag_params, **(t.get('params') or {})})!r}, {int(t['retries'] or 0)}, "
                            "{" + ", ".join(f"{k_!r}: [{', '.join(v_)}]" for k_, v_ in kinds_.items()) + "}" + (", bash=True" if ty in BASH | BASH_DEC else "") + ")")
            prefix = "    if isinstance(item, Skipped):                               # a `.map()` function raised AirflowSkipException for this item: its mapped instance is skipped\n        return af_skip(context, False)\n" if m else ""
            if params:                                                  # skip semantics: branch choices, short-circuits and trigger rules
                names = list(params.values())
                setup_arg = (f", setup={[bool(tasks[u].get('is_setup')) for u in params]!r}" if t["trigger_rule"] == "all_done_setup_success" else "")
                sc_flags = [(bool(tasks[u].get("short_circuit_hard", True)) if tasks[u]["type"] in SHORT else None) for u in params]
                sc_arg = f", sc={sc_flags!r}" if any(f is not None for f in sc_flags) else ""
                prefix += (f"    skip = af_gate(context, {t['trigger_rule']!r}, [{', '.join(names)}], {tid!r}{setup_arg}{sc_arg})\n    if skip is not None:\n        return skip\n"
                          f"    {', '.join(names)} = {', '.join(f'af_data({n})' for n in names)}\n")
            if dop_tasks.get(tid) == "graph":                           # depends_on_past / wait_for_downstream: a dependency check (no callback fires when it blocks), after the upstream gating
                dn_ = [safe(dag_id) + "__" + safe(d_) for d_ in t.get("downstream", []) if t.get("wait_for_downstream") and d_ in tasks and tasks[d_]["type"] not in ELIDED]
                prefix += f"    af_depends_on_past(context, graph=True{', downstream=' + repr(dn_) if dn_ else ''})\n"
            skips = ((ty in PY_TASKS | BASH_DEC | BRANCH | SHORT | SENSOR_CALL or is_custom(t)) and resolved.get(tid, ("", [], {}))[2].get("skips")) or bash_skips(t)
            if skips and not fail_aware:
                inner_lines = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
                body = "    def _run():\n" + inner_lines + "\n    return af_skippable(context, _run)"
            if fail_aware:                                              # the body runs inside a guard that turns a failure into a value
                inner_lines = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
                body = ("    def _run():\n" + inner_lines +
                        f"\n    return af_guard(context, _run, {int(t['retries'] or 0)}, {retry_delay_s(t)})")
            body = sla_wrap(body, t, "/".join(keyparts[tid]))
            typed = "@af_typed_result\n" if (isolation.get(tid) or {}).get("spec") is not None else ""      # a Pipes session was opened in this op
            ops.append("@dg.op(" + ", ".join(deco) + ")\n" + typed + "def " + fname + "(" + ", ".join(sig) + "):\n" + prefix + body + "\n")
            if m:                                                       # the fan-out op, then the mapped op
                lit_names = [n for n, v in m["srcs"].items() if v[0] == "lit"]
                srcs = list(m["srcs"].items())
                chain = len(srcs) == 1 and srcs[0][1][0] == "task" and tasks[srcs[0][1][1]].get("is_mapped")
                extra_call = "".join(f", {val[u]}" for u in [*extras, *pulls])
                if chain:
                    dyn[tid] = f"d{i}"
                    lines.append(f"    d{i} = {dyn[srcs[0][1][1]]}.map(lambda item: {fname}(item{extra_call}))")
                else:
                    leaf_ids = list(dict.fromkeys(x for _, v in srcs for x in src_leaves(v)))
                    task_srcs = [(None, x) for x in leaf_ids]
                    fan_params = [f"src_{k}" for k in range(len(leaf_ids))]
                    pname = {x: f"src_{k}" for k, x in enumerate(leaf_ids)}
                    fn_names = map_fns.get(tid, [])
                    counter = iter(range(10 ** 6))

                    def spec_expr(sp: Any) -> str:
                        if sp[0] == "lit":
                            return repr(sp[1])
                        if sp[0] == "task":
                            return pname[sp[1]]
                        if sp[0] == "map":
                            inner_expr = spec_expr(sp[1])                      # numbered in the same order the functions were collected
                            chain = [fn_names[next(counter)] for _ in sp[2]]
                            return f"af_map_items([{', '.join(chain)}], {inner_expr})"
                        if sp[0] == "concat":
                            return "[" + ", ".join(f"*{spec_expr(q)}" for q in sp[1]) + "]"
                        parts = ", ".join(spec_expr(q) for q in sp[1])
                        return f"list(itertools.zip_longest({parts}, fillvalue={sp[2]!r}))" if sp[2] is not None else f"list(zip({parts}))"

                    lists = [repr(v[1]) if v[0] == "lit" else pname[v[1]] if v[0] == "task" else spec_expr(v[1]) for _, v in srcs]
                    guard = ", ".join(fan_params)
                    names = [n for n, _ in srcs]
                    item = "vals[0]" if len(srcs) == 1 else f"dict(zip({names!r}, vals))"
                    ops.append(f"@dg.op(name={safe(dag_id) + '__fan_' + safe(tid)!r}, out=dg.DynamicOut())\n"
                               f"def fan_{safe(tid)}({', '.join(fan_params)}):\n"
                               f"    srcs = [{guard}]\n"
                               "    if any(isinstance(x, Skipped) for x in srcs):\n"
                               "        return\n"
                               "    if not all(isinstance(x, (list, tuple)) for x in srcs):\n"
                               "        raise dg.Failure(description='expected a list of items to map over')\n"
                               f"    lists = [{', '.join(lists)}]\n"
                               "    if not all(isinstance(x, (list, tuple)) for x in lists):\n"
                               "        raise dg.Failure(description='expected a list of items to map over')\n"
                               "    for n, vals in enumerate(itertools.product(*lists)):\n"
                               f"        yield dg.DynamicOutput({item}, mapping_key=f'i{{n}}')\n")
                    fan_args = ", ".join(val[u] for _, u in task_srcs)
                    dyn[tid] = f"d{i}"
                    lines.append(f"    d{i} = fan_{safe(tid)}({fan_args}).map(lambda item: {fname}(item{extra_call}))")
                ops.append(f"@dg.op(name={safe(dag_id) + '__collect_' + safe(tid)!r})\ndef collect_{safe(tid)}(context, items):\n"
                           "    return af_collect(context, items)      # an empty expansion skips the task; a skipped instance makes it count as skipped downstream\n")
                lines.append(f"    v{i} = collect_{safe(tid)}(d{i}.collect())")
                val[tid] = f"v{i}"
            else:
                args = ", ".join((["gitem"] if g is not None else []) + [val[u] for u in [*ups, *pulls]])
                lines.append(f"    v{i} = {fname}({args})")
                val[tid] = f"v{i}"
            outs[tid] = f"o{i}"
            if g is not None:
                lines, val = saved_ctx
                GROUP_ITEM[0] = None
                G["done"].append(tid)
                if len(G["done"]) == len(G["members"]):
                    emit_group(g, i)
        def is_effective_leaf(x: str) -> bool:                          # Airflow's DagRun._tis_for_dagrun_state: teardowns do not decide the run unless they ask to
            for y in order:
                if x in tasks[y]["upstream"] and (not tasks[y].get("is_teardown") or tasks[y].get("on_failure_fail_dagrun")):
                    return False
            return not tasks[x].get("is_teardown") or bool(tasks[x].get("on_failure_fail_dagrun"))
        leaf_ids = {x for x in order if is_effective_leaf(x)} or {x for x in order if not any(x in tasks[y]["upstream"] for y in order)}
        if fail_aware:                                                  # the run fails at the end if a leaf task failed
            fin_params = [f"in_{k}" for k in range(len(order))]
            ops.append(f"@dg.op(name={safe(dag_id) + '__finish'!r})\ndef op_finish(context, {', '.join(fin_params)}):\n"
                       f"    af_finish(context, {{{', '.join(f'{tid!r}: in_{k}' for k, tid in enumerate(order))}}}, leaves={sorted(leaf_ids)!r})\n")
            lines.append(f"    fin = op_finish({', '.join(val[x] for x in order)})")
            graph_outs.append("run_check")
        trig_cond = ""
        if triggers:                                                    # the whole graph runs when the triggering assets update (no per-task dependencies in a graph asset)
            keys_ = [key_from_asset(a) for a in triggers]
            for k_ in keys_:
                if "/".join(k_) not in own_keys:
                    external.add(tuple(k_))
            terms_ = [f"dg.AutomationCondition.asset_matches(dg.AssetKey({k_!r}), dg.AutomationCondition.newly_updated()).since_last_handled()" for k_ in keys_]
            trig_cond = (tree_condition(trig_tree) if trig_mode == "tree" else
                         "(" + (" & " if trig_mode == "and" else " | ").join(terms_) + " & ~dg.AutomationCondition.any_deps_in_progress() & ~dg.AutomationCondition.in_progress())")
            notes.append("the graph asset is triggered by an automation condition on " + ", ".join("/".join(k_) for k_ in keys_)
                         + " (a graph asset cannot declare dependencies, so the lineage edge from those assets is not drawn)")
        # One asset per task, backed by one graph. graph_multi_asset cannot declare the edges between its own outputs, so the graph is built with
        # @dg.graph(out=GraphOut) and AssetsDefinition.from_graph(internal_asset_deps=...): every Airflow edge is an asset dependency.
        keyed = [tid for tid in order if tid in keyparts]
        gname = safe(dag_id) + "_graph"

        def kind_tag(tid: str) -> str:
            return "shell" if tasks[tid]["type"] in BASH | BASH_DEC else "python"
        internal: dict[str, list[list[str]]] = {}
        for tid in keyed:
            internal[outs[tid]] = [keyparts[u] for u in dict.fromkeys(eff_up(tid)) if u in keyparts]
        if fail_aware:
            internal["o_run_check"] = [keyparts[x] for x in keyed]
        out_names = [outs[tid] for tid in keyed] + (["o_run_check"] if fail_aware else [])
        kbo = ",\n        ".join(f"{outs[tid]!r}: dg.AssetKey({keyparts[tid]!r})" for tid in keyed) + (f",\n        'o_run_check': dg.AssetKey({[safe(dag_id), 'run_check']!r})" if fail_aware else "")
        deps_decl = ",\n        ".join(f"{n!r}: " + ("{" + ", ".join(f"dg.AssetKey({k_!r})" for k_ in internal[n]) + "}" if internal[n] else "set()") for n in out_names)
        meta_decl = ",\n        ".join(f"{outs[tid]!r}: {{'airflow_dag': {dag_id!r}, 'airflow_task': {tid!r}, 'airflow_operator': {tasks[tid]['type']!r}}}" for tid in keyed)
        tags_decl = ",\n        ".join(f"{outs[tid]!r}: {({f'dagster/kind/{kind_tag(tid)}': '', **asset_tags(dag)})!r}" for tid in keyed) + (",\n        'o_run_check': {'dagster/kind/python': ''}" if fail_aware else "")
        own_decl = ",\n        ".join(f"{outs[tid]!r}: {asset_owners(tasks[tid])!r}" for tid in keyed if asset_owners(tasks[tid]))
        desc_decl = ",\n        ".join(f"{outs[tid]!r}: {asset_description(dag, tasks[tid])!r}" for tid in keyed if asset_description(dag, tasks[tid]))
        meta_extra = (f"    owners_by_output_name={{\n        {own_decl},\n    }},\n" if own_decl else "") + (f"    descriptions_by_output_name={{\n        {desc_decl},\n    }},\n" if desc_decl else "")
        auto_decl = (f"    automation_conditions_by_output_name={{\n        " + ",\n        ".join(f"{outs[tid]!r}: {trig_cond}" for tid in keyed) + "\n    },\n") if trig_cond else ""
        gouts = ", ".join(f"{n!r}: dg.GraphOut()" for n in out_names)
        ret = "{" + ", ".join(f"{outs[tid]!r}: {val[tid]}" for tid in keyed) + (", 'o_run_check': fin" if fail_aware else "") + "}"
        blocks.append("\n\n".join(ops) + f"\n\n@dg.graph(name={gname + '_body'!r}, out={{{gouts}}})\n"
                      f"def {gname}_body():\n" + "\n".join(lines) + f"\n    return {ret}\n\n\n"
                      f"{gname} = dg.AssetsDefinition.from_graph(\n    {gname}_body,\n    group_name={safe(dag_id)!r},\n"
                      f"    keys_by_output_name={{\n        {kbo},\n    }},\n"
                      f"    internal_asset_deps={{\n        {deps_decl},\n    }},\n"
                      f"    metadata_by_output_name={{\n        {meta_decl},\n    }},\n"
                      f"    tags_by_output_name={{\n        {tags_decl},\n    }},\n" + meta_extra + auto_decl + ")\n")
        notes.append("dynamic task mapping became dynamic outputs inside one graph asset: the whole DAG runs as one Dagster run, mapped tasks are mapped ops "
                     "and a task after them receives the collected list. Differences from Airflow: retries and pools apply per op; individual tasks cannot be "
                     "re-run on their own (the asset is the unit), and an empty list skips the mapped step and gives the next step an empty list.")

    # ---- product granularity: which tasks are data products, which are steps folded into the asset they feed, which are glue ------------------------------------
    elided_ids = set(elided)
    fold_into: dict[str, str] = {}
    gran_decisions: dict[str, dict[str, Any]] = {}
    if GRANULARITY == "product":
        cons: dict[str, list[str]] = {t["task_id"]: [] for t in real}
        for t in real:
            for u in eff_up(t["task_id"]):
                if u in cons:
                    cons[u].append(t["task_id"])
        foldable = PY_TASKS - ISOLATED
        pulled_by_id = {u for us in ti_inputs.values() for u in us}      # tasks some task's xcom_pull(task_ids=...) may name: folded away, they would have no asset to read
        for t in dag["tasks"]:
            if t["task_id"] in elided_ids and t["task_id"] not in cons:
                gran_decisions[t["task_id"]] = {"role": "glue", "reason": f"{t['type']} only joins dependencies (or has no effect once schedules do not backfill): not an asset, its edges are rewired"}
        stop = bool(gplan or pplan or ppart or triggers or rt_producer or cosmos_clusters)
        for t in real:
            tid, ty = t["task_id"], t["type"]
            why = None
            if tid in elided_ids:
                gran_decisions[tid] = {"role": "glue", "reason": "an EmptyOperator only joins dependencies: elided"}
                continue
            if stop:
                why = "product folding is not applied to graph-form, partitioned, asset-triggered, runtime-partitioned or Cosmos DAGs"
            elif t["outlets"] or t["inlets"]:
                why = "its output is persisted under an asset key (outlets or inlets)"
            elif (dag["dag_id"], tid) in XDAG_TARGETS:
                why = "another DAG reads its return value (xcom_pull with dag_id), so it keeps its own asset"
            elif ty not in foldable | BASH or t.get("_caveat") or t.get("is_mapped"):
                why = f"{tname(t)} is an external or special step (storage, warehouse, sensor, trigger, branch, mapped, stub), kept as its own asset"
            elif len(cons[tid]) != 1:
                why = "no downstream task consumes it" if not cons[tid] else f"{len(cons[tid])} downstream tasks consume it"
            elif t["retries"] or t.get("execution_timeout_s") or t["pool"] or t.get("max_active_tis_per_dag") or t.get("callback_fns") or t.get("sla_s") or t["trigger_rule"] != "all_success":
                why = "it has its own retries, timeout, pool, callback, SLA or trigger rule: kept as its own restart point"
            elif tid in ctx_tasks or ti_inputs.get(tid) or resolved.get(tid, ("", [], {}))[2].get("async") or resolved.get(tid, ("", [], {}))[2].get("skips"):
                why = "it uses the Airflow context, XCom pulls by task id, async code or skip logic"
            elif tid in pulled_by_id:
                why = "a later task pulls XComs by task id and may read its value, so it keeps its own asset"
            else:
                c_ = cons[tid][0]
                ct = tasks[c_]
                if ct["type"] not in foldable | BASH or ct.get("_caveat") or ct.get("is_mapped") or ct["type"] in ISOLATED:
                    why = f"its consumer {c_} is a {tname(ct)}, which cannot host the step"
                elif ti_inputs.get(c_):
                    why = f"its consumer {c_} pulls XComs by task id"
                else:
                    fold_into[tid] = c_
                    gran_decisions[tid] = {"role": "step", "into": c_, "reason": f"its value feeds only {c_} and nothing persists it or needs its own restart point: plain Python inside {c_}'s asset"}
                    continue
            gran_decisions[tid] = {"role": "product", "reason": why or "it is not a foldable step"}
        direct_fold = dict(fold_into)

        def collapse(d: dict[str, str]) -> dict[str, str]:       # a chain folds into the final consumer
            out_ = dict(d)
            for tid_ in out_:
                while out_[tid_] in out_:
                    out_[tid_] = out_[out_[tid_]]
            return out_
        while True:                                              # folding makes every folded step wait for ALL the asset's upstream assets: a step whose Airflow ancestors lack one of them stays its own asset
            fold_into = collapse(direct_fold)
            groups_: dict[str, list[str]] = {}
            for tid_, c_ in fold_into.items():
                groups_.setdefault(c_, []).append(tid_)
            offender = None
            for c_, members_ in groups_.items():
                ext_ = {u for x in [c_, *members_] for u in eff_up(x) if u not in fold_into}
                for f_ in members_:
                    missing_ = ext_ - set(ancestors(f_))
                    if missing_:
                        offender = (f_, sorted(missing_))
                        break
                if offender:
                    break
            if offender is None:
                break
            f_, missing_ = offender
            del direct_fold[f_]
            gran_decisions[f_] = {"role": "product", "reason": f"folding it into its consumer would make it wait for {', '.join(missing_)}, which Airflow does not make it wait for"}
        fold_into = collapse(direct_fold)
        for tid, c_ in fold_into.items():
            gran_decisions[tid]["into"] = c_
        real = [t for t in real if t["task_id"] not in fold_into]
        notes.append(f"granularity=product: {len(fold_into)} step task(s) were folded into the asset they feed ({', '.join(f'{k} into {v}' for k, v in sorted(fold_into.items())) or 'none'}); "
                     "they restart with that asset (plain Python steps restart from the beginning), so they no longer have asset keys of their own") if fold_into else None

    def folded_chain(tid: str) -> list[str]:
        out: list[str] = []
        for u in eff_up(tid):
            if u in fold_into:
                out += [*folded_chain(u), u]
        return list(dict.fromkeys(out))

    def expand_ups(tid: str) -> list[str]:
        out: list[str] = []
        for u in eff_up(tid):
            out += expand_ups(u) if u in fold_into else ([u] if u in keyparts else [])
        return list(dict.fromkeys(out))

    if gplan:
        emit_graph()
    for t in ([] if gplan else real):
        tid = t["task_id"]
        chain_ = folded_chain(tid) if fold_into else []
        ups = expand_ups(tid) if fold_into else [u for u in eff_up(tid) if u in keyparts]
        refs = xcom_refs(t.get("op_args")) | xcom_refs(t.get("op_kwargs")) | xcom_refs(t["template_fields"])
        for f_ in chain_:
            refs |= xcom_refs(tasks[f_].get("op_args")) | xcom_refs(tasks[f_].get("op_kwargs")) | xcom_refs(tasks[f_]["template_fields"])
        ordered = list(dict.fromkeys([*ups, *ti_inputs.get(tid, [])]))
        params = {u: f"in_{i}" for i, u in enumerate(ordered)}
        for f_ in chain_:
            params[f_] = f"_v_{safe(f_)}"
        data = {u for u in ordered if u in refs or u in ti_inputs.get(tid, [])}
        if pplan and pplan["kind"] == "xcom" and tid in pplan["args"]:
            data.add(pplan["producer"])                       # the mapped task finds its item in the producer's list
        ctxn = "ctx" if tid in ctx_tasks else None
        xpulls: dict[tuple[str, str], list[str]] = {}         # another DAG's task whose return value this one pulls: the step reads that asset's latest stored value through the IO manager
        if ctxn and not (pplan or ppart):
            for x_ in [x for tt_ in [t, *[tasks[f] for f in chain_]] for x in xdag_pulls(tt_, dag_id)]:
                if x_ in XDAG_TARGETS and TASK_KEYS[x_] != keyparts[tid]:
                    xpulls.setdefault(x_, TASK_KEYS[x_])
        _pl = repr({**dag_params, **(t.get('params') or {})})
        _cfg_on = bool(ctxn and cfg_ and not (pplan or ppart))
        ctx_line = (f"    ctx = af_context(context, {dag_id!r}, {tid!r}, {('af_params(' + _pl + ', config)') if _cfg_on else _pl}, "
                    "{" + ", ".join(f"{u!r}: {params[u]}" for u in ordered if u in data) + "}"
                    + (", keys=" + repr({u: keyparts[u] for u in ti_inputs[tid]}) if ti_inputs.get(tid) else "")
                    + (", xdag=" + repr(xpulls) if xpulls else "") + ")\n") if ctxn else ""
        args = ["    context: dg.AssetExecutionContext"] + [f"    {params[u]}" for u in ordered if u in data] + ([f"    config: {cfg_[0]}"] if _cfg_on else [])
        cfg_used = cfg_used or _cfg_on
        deco = [f"key={keyparts[tid]!r}", f"group_name={safe(dag_id)!r}", *asset_meta_kwargs(dag, t)]
        if tid in per_run_limits:
            deco.append(f"op_tags={{'airflow/task': {dag_id + '.' + tid!r}}}")
        if data:
            deco.append("ins={" + ", ".join(f"{params[u]!r}: dg.AssetIn(key={keyparts[u]!r})" for u in ordered if u in data) + "}")
        deps = [keyparts[u] for u in ups if u not in data]
        for x_ in xpulls:
            if x_[0] in ALL_DAG_IDS and "/".join(TASK_KEYS[x_]) not in own_keys:
                external.add(tuple(TASK_KEYS[x_]))
        for inl in t["inlets"]:
            k = key_from_asset(inl)
            if k == keyparts[tid]:
                notes.append(f"{tid}: reads and writes {'/'.join(k)}; the self-dependency was dropped (an asset cannot depend on itself unless partitioned)")
                continue
            if "/".join(k) not in own_keys:
                external.add(tuple(k))
            deps.append(k)
        _lr, _lw = DI.external_lineage(t)                      # dagster_idioms.py: objects and tables named by literal arguments (lineage only; nothing is read through them)
        for k in _lr:
            if "/".join(k) not in own_keys and k != keyparts[tid] and k not in deps:
                external.add(tuple(k))
                deps.append(k)
        for k in _lw:
            if "/".join(k) not in own_keys and k != keyparts[tid]:
                ext_writes.setdefault("/".join(k), []).append(keyparts[tid])
        if triggers and tid in roots:
            for a in triggers:
                k = key_from_asset(a)
                if "/".join(k) not in own_keys:
                    external.add(tuple(k))
                deps.append(k)
        deps += [k_ for k_ in xpulls.values() if k_ not in deps]            # the producing DAG's asset: a dependency (lineage), read through the IO manager
        if xpulls:
            deco.append("required_resource_keys={'io_manager'}")
        self_dep_ = ([f"dg.AssetDep(dg.AssetKey({keyparts[tid]!r}), partition_mapping=dg.TimeWindowPartitionMapping(start_offset=-1, end_offset=-1))"]
                     if dop_tasks.get(tid) == "partition" else [])     # depends_on_past on a time-partitioned asset: a self-dependency on the previous partition
        if deps or self_dep_:
            km_by = {"/".join(u_["key"]): u_ for u_ in (ppart or {}).get("keymap", {}).get("ups", [])}
            deco.append("deps=[" + ", ".join([*((f"dg.AssetDep(dg.AssetKey({d!r}), partition_mapping=AfKeyMapping({json.dumps(km_by['/'.join(d)]['spec'])!r}, {km_by['/'.join(d)]['time']!r}))"
                                              if "/".join(d) in km_by else f"dg.AssetKey({d!r})") for d in deps), *self_dep_]) + "]")
        if ppart and (ppart.get("via") or ppart.get("keymap")):
            pass                                              # the partition window sensor requests this asset's runs
        elif triggers and trig_mode == "tree" and tid in roots:
            deco.append("automation_condition=" + tree_condition(trig_tree))
        elif triggers and trig_mode == "and" and tid in roots:
            deco.append("automation_condition=" + and_condition([key_from_asset(a) for a in triggers]))
        elif triggers:
            deco.append("automation_condition=dg.AutomationCondition.eager()")
        if pplan and tid in pplan["args"]:
            deco.append(f"partitions_def={safe(dag_id)}_items")
        elif ppart:
            deco.append(f"partitions_def={part_var}")
            deco.append(DI.BACKFILL_EXPR)                     # one partition per run, as Airflow's catchup runs one DAG run per interval
        if t["retries"]:
            deco.append(f"retry_policy=dg.RetryPolicy(max_retries={t['retries']}, delay={retry_delay_s(t)}{', backoff=dg.Backoff.EXPONENTIAL' if t.get('retry_exponential_backoff') else ''})")
        if t["pool"]:
            deco.append(f"pool={t['pool']!r}")
        elif t.get("max_active_tis_per_dag") and f"{safe(dag_id)}__{safe(tid)}" in pool_limits:
            deco.append(f"pool={safe(dag_id) + '__' + safe(tid)!r}")
        deco.append(f"metadata={{'airflow_dag': {dag_id!r}, 'airflow_task': {tid!r}, 'airflow_operator': {t['type']!r}}}")
        fname = safe("t_" + tid)
        ty = t["type"]
        ret_none = tid not in consumed and not (RETURN_ALL and ty in PY_TASKS | BASH | BASH_DEC)
        if ty in BASH | BASH_DEC | PY_TASKS and t.get("do_xcom_push") is False:
            ret_none = True                                   # Airflow pushes nothing, so a downstream pull gets None
        if any(k_ == "post_execute" for k_, _ in cb_code.get(tid, [])) and ty in BASH | BASH_DEC | PY_TASKS:
            ret_none = False                                  # post_execute receives the task's return value
        if ty in BASH:
            cmd = (t.get("template_files") or {}).get("bash_command") or t["template_fields"].get("bash_command")
            callable_cmd = bool(bash_callable(t) and not isinstance(cmd, str))
            if not isinstance(cmd, str) and not callable_cmd:
                raise Defer(f"{tid}: bash_command is not a string")
            env = t["template_fields"].get("env")
            env_expr = expr(env, params, ctxn) if env else "None"
            if callable_cmd:
                fcode, fsup, _ = resolved[tid]
                for sline in fsup:
                    support.setdefault(sline, len(support))
                fpy = "_af_cmd_" + safe(tid)
                cmd_pre = re.sub(r"^(async\s+)?def\s+\w+", lambda mm: f"def {fpy}", fcode, count=1) + "\n\n\n"
                cmd_line = f"    _cmd = af_bash_command(ctx, {fpy})\n"
                cmd_expr = "_cmd"
            else:
                cmd_pre = cmd_line = ""
                cmd_expr = expr(cmd, params, ctxn)
            dcall_ = dbt_step_call(t)                           # `dbt <command> ...`: dbt_command_resource's run()
            body = (ctx_line + f"    {'' if ret_none else 'return '}{dbt_call_expr(t, dcall_, params, ctxn)}") if dcall_ is not None else (ctx_line + cmd_line + f"    {'' if ret_none else 'return '}run_shell(context, {cmd_expr}, env={env_expr}, "
                    f"cwd={expr(t['template_fields'].get('cwd'), params, ctxn)}, timeout={t.get('execution_timeout_s')!r}{', xcom_json=True' if AF_MAJOR >= 3 else ''}{skx(t)})")
            deco.append("kinds={'dbt'}" if dcall_ is not None else "kinds={'shell'}")
            pre = cmd_pre
        elif ty in TRIGGER:
            conf = t["template_fields"].get("conf")
            if isinstance(conf, dict) and "repr" in conf and CAVEATS != "off":      # a callable or object: the run is launched without it
                caveats.append({"task": tid, "kind": "degraded", "reason": "the conf passed to the triggered DAG is not a plain value and was dropped"})
                conf = None
            body = ctx_line + f"    trigger_dag_run(context, __name__, {t['args']['trigger_dag_id']!r}, {expr(conf, params, ctxn) if conf else 'None'}{'' if t['args'].get('wait_for_completion') else ', wait=False'})"
            deco.append("kinds={'dagster'}")
            pre = ""
            ret_none = True
            notes.append(f"{tid} launches the job of DAG {t['args']['trigger_dag_id']!r} " + ("and waits for it; its run fails if the launched run fails" if t["args"].get("wait_for_completion") else "and does not wait (the run executes in the background of this step's process)") + " (the DAG must be converted into the same package)")
        elif is_custom(t):
            body = custom_body(t, ctx_line, params)
            if tid not in consumed and not RETURN_ALL:
                body = body.replace("    return run_operator(", "    run_operator(")
            deco.append("kinds={'python'}")
            pre = ""
            ret_none = tid not in consumed and not RETURN_ALL
        elif ty in SENSORS - SENSOR_CALL:
            if ty in P.SENSOR_TYPES and prov_for(t, params, ctxn).resource:
                deco.append(f"required_resource_keys={{{prov_for(t, params, ctxn).conn!r}}}")
            body = ctx_line + sensor_body(t, params, ctxn)
            deco.append("kinds={'sensor'}")
            pre = ""
            ret_none = False
        elif ty in PY_TASKS | BASH_DEC | SENSOR_CALL:
            code, sup, meta = resolved[tid]
            iso = isolation.get(tid)
            pipes_ = bool(iso and iso["spec"] is not None)
            pyname = "_af_" + safe(tid)
            if pipes_:
                ret_none = False                                        # the asset returns the Pipes result (an Output or a MaterializeResult), never a bare None
            if pipes_:                                                  # run through Pipes: the function lives in a script, the asset only calls the client
                iso_files[iso["script"][0]] = iso["script"][1]
                code = f"_AF_PIPES_{safe(tid)} = {iso['spec']!r}"
            else:
                for sline in sup:
                    support.setdefault(sline, len(support))
                code = re.sub(r"^(async\s+)?def\s+\w+", lambda mm: f"{mm.group(1) or ''}def {pyname}", code, count=1)
                if meta.get("python_callable"):
                    code += f"\n\n\n{pyname} = af_keep_source({pyname}, **{meta['python_callable']!r})"
                if meta.get("async"):
                    code += f"\n\n\n{pyname} = af_sync({pyname})"
                if t.get("execution_timeout_s") and ty in PY_TASKS | BRANCH | SHORT:
                    code += f"\n\n\n{pyname} = af_timeout({pyname}, {t['execution_timeout_s']!r}, {tid!r})"
                if iso and iso["env_vars"]:
                    code += f"\n\n\n{pyname} = af_with_env({pyname}, {iso['env_vars']!r})"
            arg_caveat = ""
            try:
                pos = [expr(a, params, ctxn) for a in (t.get("op_args") or [])]
                kws = {k: expr(v, params, ctxn) for k, v in (t.get("op_kwargs") or {}).items()}
                if isinstance((t.get("template_fields") or {}).get("templates_dict"), dict) and ("templates_dict" in str((t.get("callable") or {}).get("params", "")) or "templates_dict" in str((t.get("callable") or {}).get("source", ""))):
                    kws["templates_dict"] = expr(t["template_fields"]["templates_dict"], params, ctxn)      # rendered templates handed to the callable
                asset_fn_kwargs(t, kws)
            except Defer as e:
                if CAVEATS == "off":
                    raise
                arg_caveat, pos, kws = str(e), [], {}
                caveats.append({"task": tid, "kind": "stub", "reason": arg_caveat})      # AIRFLOW-CAVEAT: the call's arguments could not be wired
            is_mapped_task = bool(pplan and tid in pplan["args"])
            if is_mapped_task:
                kws = {**{k: repr(v) for k, v in pplan["fixed"][tid].items()}, pplan["args"][tid]: "item"}
            is_producer = bool(pplan and pplan.get("producer") == tid)
            if meta.get("needs_ctx"):
                inner = f"call_with_context({pyname}, [{', '.join(pos)}], {{{', '.join(f'{k!r}: {v}' for k, v in kws.items())}}}, ctx)"
            elif pipes_:
                inner = (f"af_pipes_run(context, _AF_PIPES_{safe(tid)}, [{', '.join(pos)}], {{{', '.join(f'{k!r}: {v}' for k, v in kws.items())}}}"
                         + ("" if (tid in consumed or RETURN_ALL) else ", keep=False") + ")")
            else:
                kws = named_kwargs(kws, meta, len(pos))
                inner = f"{pyname}(" + ", ".join(pos + [f"{k}={v}" for k, v in kws.items()]) + ")"
            if arg_caveat:
                inner = f"af_caveat({arg_caveat[:300]!r}, skip={CAVEATS == 'skip'})"
            pre = code + "\n\n\n"
            if ty in SENSOR_CALL:
                body = ctx_line + sensor_body(t, params, ctxn, inner)
                deco.append("kinds={'sensor'}")
                ret_none = False
            elif ty in BASH_DEC:
                body = ((ctx_line or f"    ctx = af_context(context, {dag_id!r}, {tid!r}, {({**dag_params, **(t.get('params') or {})})!r}, {{}})\n") + f"    cmd = {inner}\n    if not isinstance(cmd, str) or not cmd.strip():\n"
                        f"        raise dg.Failure(description='@task.bash must return a non-empty command string')\n"
                        + "    if '{{' in cmd or '{%' in cmd:                      # Airflow renders the command a @task.bash returns as a template\n        cmd = render(ctx, cmd)\n" +
                        f"    {'' if ret_none else 'return '}run_shell(context, cmd, env={t['template_fields'].get('env')!r}, cwd={t['template_fields'].get('cwd')!r}, timeout={t.get('execution_timeout_s')!r}{', xcom_json=True' if AF_MAJOR >= 3 else ''}{skx(t)})")
                deco.append("kinds={'shell'}")
            elif is_mapped_task:
                src_items = f"{safe(dag_id)}_literal_items" if pplan["kind"] == "literal" else params[pplan["producer"]]
                body = (f"    item = decode_item(context.partition_key, {src_items})\n" + ctx_line +
                        (f"    return {inner}" if not ret_none else f"    {inner}"))
                deco.append("kinds={'python'}")
            elif is_producer:
                body = (ctx_line + f"    result = {inner}\n"
                        "    context.add_output_metadata({'airflow/map_keys': dg.MetadataValue.json(item_keys(result))})\n"
                        "    return result")
                deco.append("kinds={'python'}")
            else:
                body = ctx_line + (f"    return {inner}" if not ret_none or pipes_ else f"    {inner}")
                if t.get("do_xcom_push") is False and ty in PY_TASKS and not pipes_:
                    body += "\n    return None                                        # do_xcom_push=False: nothing is pushed, a downstream pull (also of one key) gets None"
                deco.append("kinds={'python'}")
        elif ty in COSMOS_STEP:
            cs = t["cosmos_step"]
            cosmos_steps.append({"task": tid, **{k: cs[k] for k in ("project", "project_path", "kind", "args", "profile", "target", "profiles_dir", "env", "mode")}, "profiles_generated": sorted(cs["generated"])})
            cosmos_files.update(cs["generated"])
            cosmos_reqs.update(["dagster-dbt", *cs["requirements"]])
            body = ctx_line + K.step_body(cs)
            deco.append("kinds={'dbt'}")
            pre = ""
            ret_none = True
            caveats.append({"task": tid, "kind": "degraded", "reason": "a per-task Cosmos operator runs one dbt command from a `select` string and never records which nodes it ran, so this is one asset "
                                                                         "without model-level lineage; use a DbtDag or DbtTaskGroup (or build a dbt component by hand) for per-model assets"})
            for text in cs["profile_notes"]:
                caveats.append({"task": tid, "kind": "degraded", "reason": text})
            notes += [f"{tid}: {x}" for x in cs["profile_info"]]
            if cs.get("has_callback"):
                caveats.append({"task": tid, "kind": "degraded", "reason": "the Cosmos `callback` is not applied"})
            if cs.get("mode_note"):
                notes.append(cs["mode_note"])
        elif ty in PROV_STEPS or registry_only(t):
            pv = prov_for(t, params, ctxn)
            if pv.resource:
                deco.append(f"required_resource_keys={{{pv.conn!r}}}")
            deco.append(f"kinds={{{pv.kinds_tag!r}}}")
            stmt = pv.stmt
            if ret_none and stmt.startswith("return "):         # nothing reads the value: do not store it
                stmt = stmt[len("return "):]
            body = ctx_line + "".join(f"    {ln}\n" for ln in stmt.split("\n")).rstrip("\n")
            pre = ""
            ret_none = not stmt.startswith("return")
        elif ty in SNOWFLAKE_OPS:
            stmt, conn = snowflake_call(t, ctxn)
            sf_resources.add(conn)
            deco.append(f"required_resource_keys={{{conn!r}}}")
            deco.append("kinds={'snowflake'}")
            body = ctx_line + f"    {stmt}"
            pre = ""
            ret_none = True
        elif ty in ELIDED:                                     # an EmptyOperator that declares outlets/inlets: the asset is the dataset it publishes, nothing runs
            body = "    return None"
            pre = ""
            ret_none = True
        else:
            stmt, conn = s3_call(t, params, ctxn)
            resources.add(conn)
            deco.append(f"required_resource_keys={{{conn!r}}}")
            deco.append("kinds={'s3'}")
            body = ctx_line + f"    client = getattr(context.resources, {conn!r})     # dagster-aws attaches the boto client\n    {stmt}"
            pre = ""
            ret_none = not stmt.startswith("return")
        sig = "(\n" + ",\n".join(args) + ",\n)" + (" -> None" if ret_none and tid not in consumed else "")
        hook_deco = ""
        if tid in cb_code:                                    # task callbacks through the registry's @on_hooks decorator
            fails = [fn for kind, fn in cb_code[tid] if kind == "on_failure_callback"]
            retries_cb = [fn for kind, fn in cb_code[tid] if kind == "on_retry_callback"]
            succ = [fn for kind, fn in cb_code[tid] if kind == "on_success_callback"]
            ad = f"_cb_{safe(tid)}"
            execs = [fn for kind, fn in cb_code[tid] if kind == "on_execute_callback"]
            ctx_new = f"    ctx = af_context(context, {dag_id!r}, {tid!r}, {({**dag_params, **(t.get('params') or {})})!r}, {{}})\n"
            state_line = lambda st: f"    ctx['ti'].state = {st!r}\n"          # noqa: E731  (the callback reads ctx['ti'].state)
            adapters = ""
            kw = []
            if execs:                                           # on_execute_callback: called at the start of every attempt, before the task's own code
                adapters += f"def {ad}_execute(context):\n{ctx_new}{state_line('running')}" + "".join(f"    {fn}(ctx)\n" for fn in execs) + "\n\n"
                body = f"    {ad}_execute(context)\n" + body
            pres_ = [fn for kind, fn in cb_code[tid] if kind == "pre_execute"]
            posts_ = [fn for kind, fn in cb_code[tid] if kind == "post_execute"]
            if pres_ or posts_:                                 # pre_execute(context) runs before the task body and post_execute(context, result) after it, with the body's return value (as Airflow does);
                # outlet_events set in a hook are flushed to the asset's materialization metadata
                inner_ = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
                body = (f"    _hctx = af_context(context, {dag_id!r}, {tid!r}, {({**dag_params, **(t.get('params') or {})})!r}, {{}})\n"
                        + "".join(f"    af_hook(_hctx, {fn}, 'pre_execute')\n" for fn in pres_)
                        + f"    def _run():\n{inner_}\n    _result = _run()\n"
                        + "".join(f"    af_hook(_hctx, {fn}, 'post_execute', {'_result if _result is not None else \'\'' if ty in BASH else '_result'})\n" for fn in posts_)
                        + "    return _result")
            if fails or retries_cb:
                adapters += f"def {ad}_failure(context, exc):\n{ctx_new}    ctx['exception'] = exc\n"
                if fails:
                    adapters += f"    if context.retry_number >= {int(t['retries'] or 0)}:          # on_failure_callback: after the last attempt only\n        ctx['ti'].state = 'failed'\n" + "".join(f"        {fn}(ctx)\n" for fn in fails)
                if retries_cb:
                    adapters += f"    if context.retry_number < {int(t['retries'] or 0)}:           # on_retry_callback: before another attempt\n        ctx['ti'].state = 'up_for_retry'\n" + "".join(f"        {fn}(ctx)\n" for fn in retries_cb)
                adapters += "\n\n"
                kw.append(f"on_failure=[f'{{__name__}}:{ad}_failure']")
            if succ:
                adapters += f"def {ad}_success(context, result):\n{ctx_new}{state_line('success')}" + "".join(f"    {fn}(ctx)\n" for fn in succ) + "\n\n"
                kw.append(f"on_success=[f'{{__name__}}:{ad}_success']")
            pre = pre + adapters
            hook_deco = ("@on_hooks(" + ", ".join(kw) + ")\n") if kw else ""
        if chain_:                                              # the folded steps run first, in order, as plain Python inside this asset
            prelude = ""
            for f_ in chain_:
                ft = tasks[f_]
                if ft["type"] in BASH and dbt_step_call(ft) is not None:
                    call_ = dbt_call_expr(ft, dbt_step_call(ft), params, None)
                elif ft["type"] in BASH:
                    cmd_ = (ft.get("template_files") or {}).get("bash_command") or ft["template_fields"].get("bash_command")
                    envf = ft["template_fields"].get("env")
                    call_ = (f"run_shell(context, {expr(cmd_, params, None)}, env={expr(envf, params, None) if envf else 'None'}, cwd={expr(ft['template_fields'].get('cwd'), params, None)}, "
                             f"timeout=None{', xcom_json=True' if AF_MAJOR >= 3 else ''})")
                else:
                    fcode, fsup, fmeta = resolved[f_]
                    for sline in fsup:
                        support.setdefault(sline, len(support))
                    fpy = "_af_" + safe(f_)
                    pre = re.sub(r"^(async\s+)?def\s+\w+", lambda mm: f"def {fpy}", fcode, count=1) + "\n\n\n" + pre
                    fpos = [expr(a_, params, None) for a_ in (ft.get("op_args") or [])]
                    fkws = {k: expr(v_, params, None) for k, v_ in (ft.get("op_kwargs") or {}).items()}
                    call_ = f"{fpy}(" + ", ".join(fpos + [f"{k}={v_}" for k, v_ in fkws.items()]) + ")"
                prelude += f"    {params[f_]} = {call_}      # folded from Airflow task {f_!r}\n"
                if ft.get("do_xcom_push") is False and ft["type"] in PY_TASKS:
                    prelude += f"    {params[f_]} = None      # do_xcom_push=False: nothing is pushed\n"
            body = prelude + body
        skip_cb_ = [fn for kind, fn in cb_code.get(tid, []) if kind == "on_skipped_callback"]
        if skip_cb_:                                           # on_skipped_callback: called when the task raises AirflowSkipException (the exception then propagates as before)
            inner_ = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
            body = (f"    def _cb_run():\n{inner_}\n    return af_task_callbacks(context, _cb_run, {dag_id!r}, {tid!r}, {({**dag_params, **(t.get('params') or {})})!r}, {int(t['retries'] or 0)}, "
                    "{'on_skipped_callback': [" + ", ".join(skip_cb_) + "]})")
        if dop_tasks.get(tid) == "partition":
            body = "    af_depends_on_past_partition(context)\n" + body
        if dop_tasks.get(tid) == "asset":
            dn_ = [tuple(keyparts[d_]) for d_ in t.get("downstream", []) if t.get("wait_for_downstream") and d_ in keyparts and tasks[d_]["type"] not in ELIDED]
            body = f"    af_depends_on_past(context{', downstream=' + repr(dn_) if dn_ else ''})\n" + body
        body = sla_wrap(body, t, "/".join(keyparts[tid]))
        if tid in shared_outlets and not (pplan or ppart):
            inner_ = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
            body = (f"    def _run():\n{inner_}\n    _result = _run()\n"
                    f"    context.log_event(dg.AssetMaterialization(asset_key=dg.AssetKey({shared_outlets[tid]!r}), metadata={{'airflow_dag': {dag_id!r}, 'airflow_task': {tid!r}, 'written_by_asset': {'/'.join(keyparts[tid])!r}}}))\n"
                    "    return _result")
        if tid in rt_outlets:
            inner_ = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
            body = f"    def _run():\n{inner_}\n    _result = _run()\n    af_runtime_partition_tag(context, {rt_outlets[tid]!r})\n    return _result"
        deco = DI.rewrite_kinds(deco, str(t.get("orig_type") or ty))                       # dagster_idioms.py: kinds name the systems the operator talks to
        if DI.is_sql_check(str(t.get("orig_type") or ty)) and ret_none and tid not in consumed and "yield" not in body:     # the SQL check also reports an asset check result
            deco.append(DI.check_spec_expr(keyparts[tid], str(t.get("orig_type") or ty)))
            body = DI.check_wrap(body, str(t.get("orig_type") or ty))
            sig = sig.replace(" -> None", "")
        elif not ret_none and "yield" not in body:              # row count and schema of the returned value as materialization metadata (never the value)
            inner_ = "\n".join(("    " + ln if ln.strip() else ln) for ln in body.split("\n"))
            body = f"    def _run_out():\n{inner_}\n    return af_output_metadata(context, _run_out())"
        blocks.append(pre + "@dg.asset(\n    " + ",\n    ".join(deco) + ",\n)\n" + hook_deco + "def " + fname + sig + ":\n" + body + "\n")
        pool_name = t["pool"] or (f"{safe(dag_id)}__{safe(tid)}" if t.get("max_active_tis_per_dag") and f"{safe(dag_id)}__{safe(tid)}" in pool_limits else None)
        task_info[tid] = {"deps": sorted({"/".join(d) for d in deps} | {"/".join(keyparts[u]) for u in ordered if u in data}), "pool": pool_name, "retries": int(t["retries"] or 0)}
        if tid in consumed and not ret_none and not (pplan or ppart) and not t.get("_caveat"):
            nm = f"chk_{safe(tid)}_value"
            check_blocks.append(f"{nm} = returned_value_check({keyparts[tid]!r})\n")
            check_list.append({"name": "returned_value_present", "asset": "/".join(keyparts[tid]), "kind": "returned_value"})
        if ty in S3_OPS and not t.get("is_mapped") and not (pplan or ppart):
            dest = {"S3CopyObjectOperator": ("dest_bucket_name", "dest_bucket_key"), "LocalFilesystemToS3Operator": ("dest_bucket", "dest_key"),
                    "S3CreateObjectOperator": ("s3_bucket", "s3_key")}.get(ty)
            if dest:
                tf_ = t["template_fields"]
                b_, k_ = tf_.get(dest[0]), tf_.get(dest[1])
                plain = lambda x: isinstance(x, str) and x and "{{" not in x and "{%" not in x          # noqa: E731
                if plain(k_) and (plain(b_) or k_.startswith("s3://")):
                    if k_.startswith("s3://"):
                        b_, k_ = k_[5:].split("/", 1) if "/" in k_[5:] else (k_[5:], "")
                    conn_ = tf_.get("aws_conn_id") or "aws_default"
                    if k_:
                        check_blocks.append(
                            f"@dg.asset_check(asset=dg.AssetKey({keyparts[tid]!r}), name='s3_object_exists', blocking=False, required_resource_keys={{{conn_!r}}},\n"
                            f"                description='Structural check generated from the Airflow DAG (not a business check): the object the task writes exists.')\n"
                            f"def chk_{safe(tid)}_s3(context) -> dg.AssetCheckResult:\n"
                            f"    client = getattr(context.resources, {conn_!r})\n"
                            "    try:\n"
                            f"        client.head_object(Bucket={b_!r}, Key={k_!r})\n"
                            "    except Exception as e:  # noqa: BLE001\n"
                            f"        return dg.AssetCheckResult(passed=False, severity=dg.AssetCheckSeverity.ERROR, metadata={{'kind': 'structural', 'bucket': {b_!r}, 'key': {k_!r}, 'error': type(e).__name__}})\n"
                            f"    return dg.AssetCheckResult(passed=True, metadata={{'kind': 'structural', 'bucket': {b_!r}, 'key': {k_!r}}})\n")
                        check_list.append({"name": "s3_object_exists", "asset": "/".join(keyparts[tid]), "kind": "s3_object_exists"})

    blocks.extend(check_blocks)
    keys = [keyparts[t["task_id"]] for t in real] + ([[safe(dag_id), "run_check"]] if graph_outs else []) + cosmos_keys
    imports = (["import itertools"] if gplan else []) + ["import dagster as dg"] + (["from dagster_community_components import on_hooks"] if not gplan and any(k not in HOOK_KINDS and k not in ("on_execute_callback", "on_skipped_callback") for v_ in cb_code.values() for k, _ in v_) else []) \
        + (["from dagster_community_components import PartitionWindowSensorComponent"] if ppart and ppart.get("via") else []) + ["", "from ..runtime import *  # noqa: F401,F403"]
    mod = [f'"""Converted from Airflow DAG `{dag_id}` ({str(dag["file"]).replace(chr(92), "/")}) by convert_ir.py.', "", note, '"""', *imports, ""]
    if cfg_used and cfg_:
        mod += [DI.CONFIG_IMPORTS, "", cfg_[1], ""]
    if support:
        mod += [s for s, _ in sorted(support.items(), key=lambda kv: kv[1])] + [""]
    if map_blocks:
        mod += ["\n\n".join(map_blocks), ""]
    if cb_blocks:
        mod += ["\n\n".join(cb_blocks), ""]
    if ppart:
        mod += [f"{part_var} = {partitions_code(ppart['info'])}", ""]
        if ppart.get("keymap"):
            USES_KEYMAP[0] = True
            km_ = ppart["keymap"]
            notes.append("the assets are partitioned by "
                         + (f"the static keys {km_['down_static']}" if km_["down_static"] else f"the dynamic partition set {km_['down_dynamic']!r} (the sensor {safe(dag_id)}_partition_keys registers each key)")
                         + "; the upstream partitions each downstream partition reads follow Airflow's mapper through `AfKeyMapping`, a `dg.PartitionMapping` subclass: "
                         + "; ".join(f"{'/'.join(u_['key'])}: {PK.describe(u_['spec'])}" for u_ in km_["ups"])
                         + ". The sensor requests a run when Airflow's scheduler would queue one"
                         + (" (every upstream event)" if km_["mode"] == "each" else " (the window complete, or the wait policy's minimum met)" if km_["mode"] == "rollup" else " (every upstream asset has an event for the same mapped key)")
                         + ". Not preserved: Airflow's `batch_asset_events`, and the asset-triggering run's `triggering_asset_events` payload for a window")
        elif ppart["info"].get("dynamic"):
            notes.append(f"the assets are partitioned by the dynamic partition set {ppart['info']['dynamic']!r}, whose keys the upstream producer registers while it runs; "
                         "the assets update for each key the upstream records (Airflow's identity partition mapping)")
        elif ppart.get("catchup"):
          notes.append(f"catchup=True as partitions: the assets are {ppart['info']['grain']} partitions from the DAG's start_date {ppart['info']['start']}, aligned to the cron "
                       f"{ppart['info']['cron']!r} (timezone {ppart['info']['tz']}), so ds / data_interval_start / data_interval_end of a partition are Airflow's for that run. "
                       "Each tick runs its own partition; replay the history Airflow would catch up on as a backfill of the earlier partitions (report.json `backfill`)")
        else:
          notes.append(f"the assets are {ppart['info']['grain']} partitions starting {ppart['info']['start']} (set with --partition-start; Airflow's partitions have no start date). "
                     "Partition keys are Dagster's own format for the grain, not the key_format of the Airflow timetable"
                     + ("; each tick runs the partition whose window contains the tick, as Airflow does" if ppart["role"] == "producer"
                        else "; the assets update when an upstream partition does, for the partition the mapper names"))
    for tid_, okey in rt_outlets.items():
        mod += [f"{safe(tid_)}_runtime_asset = dg.AssetSpec(key={okey!r}, partitions_def=dg.DynamicPartitionsDefinition(name={RUNTIME_PARTS['/'.join(okey)]!r}), "
                f"group_name={safe(dag_id)!r}, description='Partitioned by keys the step {tid_} records while it runs', metadata={{'airflow_dag': {dag_id!r}}})", ""]
        notes.append(f"{tid_} records the partition keys of {'/'.join(okey)} while it runs (the key comes from `outlet_events[...].add_partitions` or, when the run is launched "
                     "with the tag `airflow/partition_key`, from that tag): the step is the asset " + "/".join(keyparts[tid_]) + ", the partitioned asset is reported separately")
    if pplan:
        pdef = (f"dg.StaticPartitionsDefinition({list(dict.fromkeys(item_key(i) for i in pplan['items']))!r})" if pplan["kind"] == "literal"
                else f"dg.DynamicPartitionsDefinition(name={safe(dag_id) + '_items'!r})")
        mod += [f"{safe(dag_id)}_items = {pdef}", ""]
        if pplan["kind"] == "literal":
            mod += [f"{safe(dag_id)}_literal_items = {pplan['items']!r}", ""]
        notes.append("dynamic task mapping became partitions: " + (
            "one static partition per list item. A run is requested for each at the schedule tick; the items are a fixed list, so a change to it is a code change."
            if pplan["kind"] == "literal" else
            f"one dynamic partition per item {pplan['producer']} returns. After each run of {pplan['producer']}, a sensor registers the new items as partitions "
            "and requests one run per item. Differences from Airflow: the items run as separate runs, so one failed item does not stop the others "
            "(Airflow also lets sibling mapped instances finish), but they no longer share a single DAG run, and dynamic partitions accumulate over time."))
    lm = local_modules(third_party(support), {t["callable"].get("file") for t in real if t.get("callable")})
    lm_paths = local_module_paths(lm, {t["callable"].get("file") for t in real if t.get("callable")}) if lm else {}
    lm_vendor = vendorable_local_modules(lm_paths)
    if lm:
        if set(lm) <= set(lm_vendor):
            notes.append(f"the copied code imports the project's own module(s) {sorted(lm)}: they are copied unchanged into project_modules/ next to runtime.py, which puts that folder on sys.path (they are not pip packages)")
        else:
            notes.append(f"the copied code imports the project's own module(s) {sorted(lm)}: copy them into the Dagster project (they are not pip packages)" + (f"; {sorted(set(lm) - set(lm_vendor))} import Airflow, so they were not copied" if lm_vendor != lm_paths else ""))
    for tid_, t_ in tasks.items():                                  # shell commands that run a data-quality or transformation tool: kept as the command, with where the Dagster-native form stands
        text_ = " ".join(str(x) for x in ((t_.get("template_fields") or {}).get("bash_command"), (t_.get("template_files") or {}).get("bash_command"), (t_.get("callable") or {}).get("source")) if x)
        for pat_, msg_ in SHELL_TOOL_NOTES:
            if re.search(pat_, text_):
                if msg_ == "{dbt}":                                  # a BashOperator's command line is parsed (dbt_shell.py): the resource, or the precise reason it stays a command
                    call_, why_ = RM.dbt_shell_call(t_)
                    if call_ is not None and dbt_step_call(t_) is not None:
                        notes.append(f"{tid_}: " + DBT_RESOURCE_NOTE.format(cmd="source freshness" if call_.command == "source" else call_.command))
                    else:
                        notes.append(f"{tid_}: " + DBT_SHELL_NOTE.format(why=why_ or ("only the literal command line of a BashOperator is parsed (a mapped task, `@task.bash`, or dbt run from Python code stays a command)" if call_ is None else "the project or profiles directory is templated")))
                elif msg_ == "{soda}":                               # a BashOperator's `soda scan` line (soda_shell.py): the component of `--output components`, or the precise reason it stays a command
                    call_, why_ = RM.soda_shell_call(t_)
                    read_: list[str] = []
                    if call_ is not None:
                        read_, why_ = SODA.inspect_checks(call_, _local_roots(dag.get("file") or []))
                    if call_ is not None and why_ is None:
                        notes.append(f"{tid_}: " + SODA_PY_NOTE.format(files=", ".join(Path(f_).name for f_ in read_)))
                    else:
                        notes.append(f"{tid_}: " + SODA_SHELL_NOTE.format(why=why_ or "only the literal command line of a BashOperator is parsed (a mapped task, `@task.bash`, or soda run from Python code stays a command)"))
                else:
                    notes.append(f"{tid_}: {msg_}")
    if shims_used & {"Connection", "BaseHook"}:
        notes.append("callables use Connection / BaseHook.get_connection through an environment shim: it reads AIRFLOW_CONN_<CONN_ID> (a URI or JSON, as Airflow's environment backend does) and "
                     "raises AirflowNotFoundException naming the variable when it is not set; the Dagster-native form is a ConfigurableResource fed from EnvVar")
    if "ObjectStoragePath" in shims_used or any("object_storage_path" in json.dumps(t, default=str) for t in tasks.values()):
        notes.append("ObjectStoragePath became a pathlib.Path (file://) or a universal_pathlib UPath (s3://, gs://, ...): install universal-pathlib and the fsspec backend; a connection id in the URI "
                     "reads AIRFLOW_CONN_<ID> and fails loudly if it is not set. A file:// path is the absolute path seen when the IR was extracted: point it where the data lives")
    if shims_used & {"AwsBaseHook", "AwsGenericHook"}:
        notes.append("callables use AwsBaseHook / AwsGenericHook through a boto3 shim: the AIRFLOW_CONN_<CONN_ID> connection (login, password, extra region_name / endpoint_url / aws_session_token) becomes the boto3 session, "
                     "and an undefined connection id means boto3's default credential chain, as in Airflow; assume-role connections raise")
    if "HttpHook" in shims_used:
        notes.append("callables use HttpHook through a requests shim reading the AIRFLOW_CONN_<CONN_ID> connection (host, schema, port, login, password, extra headers)")
    if shims_used & SQL_BASES:
        notes.append("an operator built on the common-sql provider's BaseSQLOperator / SQLExecuteQueryOperator runs on a shim whose `get_db_hook()` is the registry's sql_url_resource class (dagster-community-components "
                     + RM.VERIFIED_IN + "): the connection `<CONN_ID>_URL` (a SQLAlchemy URL; install the driver of its dialect, e.g. pymysql for MySQL / StarRocks) is the resource's connection_url. Any dialect SQLAlchemy has a driver for "
                     "works; Airflow's connection types without a SQLAlchemy dialect, a hook with its own methods (get_db_log_messages, copy_expert, ...), a custom handler or output_processor and a non-default hook_params are not mirrored")
    if "SecretsManagerBackend" in shims_used:
        notes.append("callables use the amazon SecretsManagerBackend through a shim on dagster-aws's SecretsManagerResource (the boto3 Secrets Manager client; dagster-aws and boto3 are in the requirements): "
                     "`client`, `get_variable`, `get_conn_value`, `get_config` and `get_connection` read `<prefix><sep><id>` with the provider's own rules. Client settings the resource has no field for (role_arn, config_kwargs, api_version) raise. "
                     "Variable.get / Connection.get ask a backend named by AIRFLOW__SECRETS__BACKEND (and AIRFLOW__SECRETS__BACKEND_KWARGS) first; a backend set only in airflow.cfg is not read")
    if "S3Hook" in shims_used:
        notes.append("callables use S3Hook through a compatibility shim (default AWS credentials; the connection id is not applied)")
    if elided_dop:
        notes.append(f"depends_on_past on the empty task(s) {', '.join(elided_dop)} is not modelled: they run nothing (their instance cannot fail), so the wait on the previous run's instance has nothing to guard")
    if max_failed and tt["kind"] == "manual" and not (triggers or continuous or rt_producer or ppart):
        notes.append(f"max_consecutive_failed_dag_runs={max_failed} has no effect here: the DAG has no schedule, and Airflow's auto-pause only stops runs the scheduler creates (a manual trigger still runs)")
        max_failed_done = True
    if continuous:
        notes.append("ContinuousTimetable became a sensor that requests a run of this job whenever none is in progress (it ticks every 10 s, so a new run starts within that interval of the last one ending); "
                     "turn the sensor on to start the loop")
    for ref_, ws_ in (tt.get("watchers") or {}).items():                # asset watchers: which ones become a sensor (emitted below) and which stay a caveat
        for w_ in ws_:
            tr_ = w_.get("trigger") or {}
            kw_ = tr_.get("kwargs") or {}
            if str(tr_.get("class", "")).endswith("AwaitMessageTrigger") and ref_ in triggers and not tr_.get("error"):
                nm_ = f"{safe(dag_id)}_{safe(w_.get('name') or 'watcher')}"
                notes.append(f"asset watcher {w_.get('name')!r} on {ref_!r} (Kafka topics {kw_.get('topics')}) became the sensor {nm_}: it consumes the topics with confluent-kafka (connection {kw_.get('kafka_config_id') or 'kafka_default'} "
                             "read from AIRFLOW_CONN_*, its extras are the consumer config), passes each message to apply_function and records an asset event per accepted message; the DAG's tasks run on that event. "
                             "Preserved: topics, apply_function and its arguments, the connection's config, commit_offset. Not preserved: the triggerer's async loop, `poll_interval` below 5 s, and the event payload "
                             "(an `AssetMaterialization` with topic, partition, offset and `str(payload)` as metadata; `triggering_asset_events` gives those)")
            else:
                caveats.append({"task": "", "kind": "degraded", "reason": f"asset watcher {w_.get('name')!r} on {ref_!r} uses the trigger {tr_.get('class')} ({tr_.get('error') or json.dumps(kw_, default=str)[:120]}), which has no "
                                "sensor mapping here: nothing watches the source, so the DAG runs only when something else records an event on the asset (a Dagster sensor polling the same source, a manual materialization)"})
    if triggers and not (ppart and ppart.get("via")):
        mod += [f"af_triggers({dag_id!r}, {{{', '.join(f'{ref_!r}: {key_from_asset(ref_)!r}' for ref_ in triggers)}}})", ""]
    if notes:
        mod[1:1] = ["", *[f"NOTE: {n}" for n in notes]]
    out = "\n".join(mod) + "\n\n" + "\n\n".join(blocks) + "\n"
    mapped_keys = [keyparts[x] for x in (pplan["args"] if pplan else [])]
    job_keys = [k for k in keys if k not in mapped_keys] if pplan and pplan["kind"] == "xcom" else keys
    pd_arg = (f", partitions_def={safe(dag_id)}_items" if pplan and pplan["kind"] == "literal" else (f", partitions_def={part_var}" if ppart else ""))
    cosmos_retries = max((c["retries"] for c in cosmos_clusters), default=0)       # the dbt component has no retry-policy field: Cosmos task retries become run retries
    job_tags = {**({"airflow/dag_id": dag_id} if max_runs else {}), **({"dagster/max_runtime": str(run_timeout)} if run_timeout else {}),
                **({"dagster/max_retries": str(cosmos_retries)} if cosmos_retries else {})}
    exec_cfg: dict[str, Any] = {**({"max_concurrent": max_tasks} if max_tasks else {}),
                                **({"tag_concurrency_limits": [{"key": "airflow/task", "value": f"{dag_id}.{k_}", "limit": n_} for k_, n_ in per_run_limits.items()]} if per_run_limits else {})}
    split_ok = bool(split) and set(gate_fns) >= set(split) and not pd_arg
    if split_ok:
        where_ = lambda x: fold_into.get(x, x)                   # a task folded into the step it feeds runs in that step's asset
        crosses_ = any((where_(x) in split_after) != (x in split_after) for x in [*split_before, *split_after])
        bk_ = [k for k in job_keys if any(keyparts.get(x) == k for x in split_before)]
        ak_ = [k for k in job_keys if any(keyparts.get(x) == k for x in split_after)]
        split_ok = not crosses_ and bool(bk_) and bool(ak_) and not set(map(tuple, bk_)) & set(map(tuple, ak_)) and len(bk_) + len(ak_) == len(job_keys)
        if split_ok:
            job_keys = bk_
    out += (f"\n{safe(dag_id)}_job = dg.define_asset_job({safe(dag_id)!r}, selection=[dg.AssetKey(k) for k in {job_keys!r}]{pd_arg}"
            + (f", tags={job_tags!r}" if job_tags else "")
            + (f", executor_def=dg.multiprocess_executor.configured({exec_cfg!r})" if exec_cfg else "") + ")\n")
    out += DI.failure_email_sensor(dag_id, safe(dag_id), dag.get("default_args")) or ""
    if split_ok:                                       # the tasks from the sensors on: a second job, started by a sensor once the first run succeeded and the sensors are met
        out += (f"\n{safe(dag_id)}_after_job = dg.define_asset_job({safe(dag_id) + '_after_sensors'!r}, selection=[dg.AssetKey(k) for k in {ak_!r}]"
                + (f", tags={job_tags!r}" if job_tags else "") + (f", executor_def=dg.multiprocess_executor.configured({exec_cfg!r})" if exec_cfg else "") + ")\n")
        for g_ in sorted(split):
            out += f"\n\ndef _af_gate_{safe(g_)}(context, ctx):\n    return {gate_fns[g_][0]}\n"
        spec_ = "{" + ", ".join(f"{g_!r}: (_af_gate_{safe(g_)}, {gate_fns[g_][1]})" for g_ in sorted(split)) + "}"
        out += (f"\n\n{safe(dag_id)}_continue = airflow_split_sensor({safe(dag_id) + '_continue'!r}, {safe(dag_id)}_after_job, {safe(dag_id)!r}, {dag_id!r}, {dict(dag_params)!r}, {spec_}, "
                f"{sorted(gate_keys)!r})\n")
        caveats.append({"task": "", "kind": "degraded", "reason": f"sensor split: the DAG is two jobs. `{safe(dag_id)}` runs {', '.join(split_before)}; when one of its runs succeeds, the sensor "
                        f"`{safe(dag_id)}_continue` checks {', '.join(sorted(split))} with that run's Airflow dates and starts `{safe(dag_id)}_after_sensors` ({', '.join(split_after)}) once every one is met, "
                        "so no worker waits; a check still unmet after its timeout (counted from the end of the first run) starts a run whose sensor step fails (soft_fail: no run). "
                        "The checks run in the code server. A run of the first job that fails starts nothing, as Airflow stops at the failed task. A manual launch of either job runs only that part"})
    elif split:
        caveats.append({"task": "", "kind": "degraded", "reason": f"--sensor-triggers split: not split ({', '.join(sorted(split))} keep their in-run poll): the tasks before and after the sensors share an asset, or a sensor check is not a plain expression"})
    for kind_ in dict.fromkeys(k_ for k_, _ in dag_cb):             # DAG-level callbacks: a run-status sensor on this DAG's job (needs the sensor daemon), one per kind, calling every function of that kind
        status_ = "SUCCESS" if kind_ == "on_success_callback" else "FAILURE"
        nm_ = f"{safe(dag_id)}_{kind_}"
        fns_ = [f_ for k_, f_ in dag_cb if k_ == kind_]
        out += (f"\n\n@dg.run_status_sensor(name={nm_!r}, run_status=dg.DagsterRunStatus.{status_}, monitored_jobs=[{safe(dag_id)}_job], default_status=dg.DefaultSensorStatus.RUNNING)\n"
                f"def {nm_}(context):\n    af_dag_callbacks(context, {dag_id!r}, {('success' if status_ == 'SUCCESS' else 'failed')!r}, [{', '.join(fns_)}], first_task={next(iter(tasks), None)!r})\n")
    for ref_, ws_ in (tt.get("watchers") or {}).items():                # asset watchers: a sensor that polls the watcher's trigger source and records the asset event
        for w_ in ws_:
            tr_ = w_.get("trigger") or {}
            kw_ = tr_.get("kwargs") or {}
            if str(tr_.get("class", "")).endswith("AwaitMessageTrigger") and ref_ in triggers and not tr_.get("error"):
                nm_ = f"{safe(dag_id)}_{safe(w_.get('name') or 'watcher')}"
                out += (f"\n\n@dg.sensor(name={nm_!r}, minimum_interval_seconds={max(int(kw_.get('poll_interval') or 5), 5)}, default_status=dg.DefaultSensorStatus.RUNNING)\n"
                        f"def {nm_}(context):\n    return af_kafka_watcher(context, {nm_!r}, {key_from_asset(ref_)!r}, {kw_.get('topics')!r}, apply_function={kw_.get('apply_function')!r}, "
                        f"apply_args={kw_.get('apply_function_args') or []!r}, apply_kwargs={kw_.get('apply_function_kwargs') or {}!r}, kafka_config_id={kw_.get('kafka_config_id') or 'kafka_default'!r}, "
                        f"poll_timeout={kw_.get('poll_timeout') or 1!r}, commit_offset={kw_.get('commit_offset', True)!r})\n")
    if pplan and pplan["kind"] == "xcom":
        out += (f"\n{safe(dag_id)}_items_job = dg.define_asset_job({safe(dag_id) + '_items'!r}, selection=[dg.AssetKey(k) for k in {mapped_keys!r}], "
                f"partitions_def={safe(dag_id)}_items)\n"
                f"\n\n@dg.asset_sensor(asset_key=dg.AssetKey({keyparts[pplan['producer']]!r}), job={safe(dag_id)}_items_job, "
                f"name={safe(dag_id) + '_fanout'!r}, default_status=dg.DefaultSensorStatus.RUNNING)\n"
                f"def {safe(dag_id)}_fanout(context, asset_event):\n"
                f"    return fan_out(context, asset_event, {safe(dag_id) + '_items'!r})\n")
    if gates and set(gate_fns) == set(gates) and tt["kind"] == "manual":
        for g_ in sorted(gates):
            out += f"\n\ndef _af_gate_{safe(g_)}(context, ctx):\n    return {gate_fns[g_][0]}\n"
        spec_ = "{" + ", ".join(f"{g_!r}: (_af_gate_{safe(g_)}, {gate_fns[g_][1]})" for g_ in sorted(gates)) + "}"
        out += (f"\n\n{safe(dag_id)}_arrival = airflow_arrival_sensor({safe(dag_id) + '_arrival'!r}, {safe(dag_id)}_job, {dag_id!r}, {dict(dag_params)!r}, {spec_}, {sorted(gate_keys)!r})\n")
        caveats.append({"task": "", "kind": "degraded", "reason": f"sensor trigger (unscheduled DAG): `{safe(dag_id)}_arrival` checks {', '.join(sorted(gates))} and starts a run each time they become met "
                        "(Databricks flowx's file_arrival / table_update trigger). It is created STOPPED: in Airflow this DAG ran only when someone triggered it; turn the sensor on to run on arrival. "
                        "The checks run in the code server. A manual launch polls in the run as before"})
    elif gates and set(gate_fns) == set(gates) and tt["kind"] != "manual":
        sem_ = "data_interval" if tt["kind"] == "cron_data_interval" else "trigger"
        gp_ = {**dag_params}
        for g_ in sorted(gates):
            chk_, poke_ = gate_fns[g_]
            out += f"\n\ndef _af_gate_{safe(g_)}(context, ctx):\n    return {chk_}\n"
        spec_ = "{" + ", ".join(f"{g_!r}: (_af_gate_{safe(g_)}, {gate_fns[g_][1]})" for g_ in sorted(gates)) + "}"
        out += (f"\n\n{safe(dag_id)}_schedule = airflow_gated_schedule({safe(dag_id) + '_schedule'!r}, {safe(dag_id)}_job, {tt['cron']!r}, {tz_name(tt['timezone'])!r}, {sem_!r}, "
                f"{dag_id!r}, {gp_!r}, {spec_}, {sorted(gate_keys)!r})\n")
        caveats.append({"task": "", "kind": "degraded", "reason": f"sensor trigger: the schedule is a Dagster sensor that checks {', '.join(sorted(gates))} for each tick and starts the run only when "
                        "every one is met (the run's sensor steps then pass at once, so no worker waits); a check still unmet after its timeout starts a run whose sensor step fails "
                        "(soft_fail: no run), as Airflow fails or skips it. The checks run in the code server, not in a run: a FileSensor path and the connections must be reachable from there. "
                        "A manual launch polls in the run as before. `--sensor-triggers off` keeps the in-run poll"})
    elif pplan and pplan["kind"] == "literal" and tt["kind"] in ("cron_trigger", "cron_data_interval"):
        out += (f"\n\n@dg.schedule(name={safe(dag_id) + '_schedule'!r}, job={safe(dag_id)}_job, cron_schedule={tt['cron']!r}, "
                f"execution_timezone={tz_name(tt['timezone'])!r})\n"
                f"def {safe(dag_id)}_schedule(context):\n"
                f"    tick = context.scheduled_execution_time.isoformat()\n"
                f"    return [dg.RunRequest(run_key=f'{{tick}}:{{k}}', partition_key=k) for k in {safe(dag_id)}_items.get_partition_keys()]\n")
    elif ppart and ppart.get("keymap"):
        km_ = ppart["keymap"]
        cfg_ = {"ups": [{"key": u_["key"], "spec": u_["spec"], "time": u_["time"]} for u_ in km_["ups"]], "mode": km_["mode"], "down_dynamic": km_["down_dynamic"], "down_static": km_["down_static"]}
        out += (f"\n\n{safe(dag_id)}_keymap = {cfg_!r}\n\n\n@dg.sensor(name={safe(dag_id) + '_partition_keys'!r}, job={safe(dag_id)}_job, minimum_interval_seconds=30, default_status=dg.DefaultSensorStatus.RUNNING)\n"
                f"def {safe(dag_id)}_partition_keys(context):\n    return af_keymap_tick(context, {safe(dag_id)}_keymap)\n")
    elif ppart and ppart.get("via"):
        v = ppart["via"]
        up_key = "/".join(key_from_asset(triggers[0]))
        args_s = ", ".join(f"{k}={v[k]!r}" for k in ("mode", "window_type", "upstream_key_format", "downstream_key_format", "wait_policy", "minimum_count", "max_downstream_keys", "direction") if k in v)
        out += (f"\n{safe(dag_id)}_window_sensor = PartitionWindowSensorComponent(sensor_name={safe(dag_id) + '_window'!r}, upstream_asset_key={up_key!r}, "
                f"job_name={safe(dag_id)!r}, {args_s}, default_status='running').build_defs(None).sensors[0]\n")
    elif ppart and ppart["role"] == "producer" and ppart.get("catchup"):
        back_ = ("the interval that ended at the tick (Airflow 2's data interval: the tick's logical date is the previous tick)" if ppart["catchup"] == "data_interval"
                 else "the window that starts at the tick (Airflow 3's trigger timetable)")
        out += (f"\n\n@dg.schedule(name={safe(dag_id) + '_schedule'!r}, job={safe(dag_id)}_job, cron_schedule={ppart['info']['cron']!r}, "
                f"execution_timezone={ppart['info']['tz']!r})\n"
                f"def {safe(dag_id)}_schedule(context):\n"
                f"    \"\"\"catchup=True as partitions: each tick runs {back_}; history is a backfill of the partitions before the first tick.\"\"\"\n"
                f"    ts = context.scheduled_execution_time.timestamp(){' - 1' if ppart['catchup'] == 'data_interval' else ''}\n"
                f"    return dg.RunRequest(run_key=context.scheduled_execution_time.isoformat(), partition_key={part_var}.get_partition_key_for_timestamp(ts))\n")
    elif ppart and ppart["role"] == "producer":
        out += (f"\n\n@dg.schedule(name={safe(dag_id) + '_schedule'!r}, job={safe(dag_id)}_job, cron_schedule={ppart['info']['cron']!r}, "
                f"execution_timezone={ppart['info']['tz']!r})\n"
                f"def {safe(dag_id)}_schedule(context):\n"
                f"    return dg.RunRequest(partition_key={part_var}.get_partition_key_for_timestamp(context.scheduled_execution_time.timestamp()))\n")
    elif tt["kind"] == "interval":
        out += (f"\n{safe(dag_id)}_interval = airflow_interval_sensor({safe(dag_id) + '_interval'!r}, {safe(dag_id)}_job, {float(tt['interval_seconds'])!r}, "
                f"{dag['start_date']!r}, {tt['semantics']!r})\n")
    elif continuous:
        out += (f"\n\n@dg.sensor(name={safe(dag_id) + '_continuous'!r}, job={safe(dag_id)}_job, minimum_interval_seconds=10)\n"
                f"def {safe(dag_id)}_continuous(context):\n    return af_continuous(context, {safe(dag_id)!r})\n")
    elif tt["kind"] in ("cron_trigger", "cron_data_interval") and (uses_ctx or max_failed):
        if max_failed:
            caveats.append({"task": "", "kind": "degraded", "reason": f"max_consecutive_failed_dag_runs={max_failed}: Airflow auto-pauses the DAG after {max_failed} consecutive failed runs until a person unpauses it; here the schedule "
                            f"skips its ticks while the job's last {max_failed} finished runs all failed, and resumes once one run (a manual launch, say) succeeds"})
            max_failed_done = True
        sem = "data_interval" if tt["kind"] == "cron_data_interval" else "trigger"
        out += (f"\n{safe(dag_id)}_schedule = airflow_schedule({safe(dag_id) + '_schedule'!r}, {safe(dag_id)}_job, "
                f"{tt['cron']!r}, {tz_name(tt['timezone'])!r}, {sem!r}" + (f", max_failed={max_failed}" if max_failed else "") + ")\n")
    elif tt["kind"] in ("cron_trigger", "cron_data_interval"):
        out += (f"\n{safe(dag_id)}_schedule = dg.ScheduleDefinition(name={safe(dag_id) + '_schedule'!r}, job={safe(dag_id)}_job, "
                f"cron_schedule={tt['cron']!r}, execution_timezone={tz_name(tt['timezone'])!r})\n")
    if max_failed and not max_failed_done:
        caveats.append({"task": "", "kind": "degraded", "reason": "max_consecutive_failed_dag_runs (auto-pause after failures) is not mapped for this kind of schedule"})
    for k in own_keys | {"/".join(x) for x in cosmos_keys}:
        produced[k] = dag_id
    ext_ops = SENSORS | TRIGGER | ISOLATED | ISOLATED_BRANCH | PROV | S3_OPS | SNOWFLAKE_OPS | COSMOS_STEP
    mat_skip: str | None = None
    if cosmos_clusters or cosmos_steps:
        mat_skip = "the DAG runs dbt (Cosmos) against a warehouse"
    elif resources or sf_resources or prov_conns or reg_conns or any(t["type"] in ext_ops or registry_only(t) for t in real):
        mat_skip = "the DAG calls external systems (cloud storage, a warehouse, an HTTP or SQL service, a sensor, a container or a triggered DAG): only the load and shape tests apply; run it side by side with Airflow instead"
    elif any(c.get("kind") == "stub" for c in caveats):
        mat_skip = ("the DAG contains a loud stub (AIRFLOW-CAVEAT), which fails when it runs by design" if any(c.get("kind") == "stub" and not c.get("residual") for c in caveats)
                    else "the DAG runs code that uses the Airflow metadata-database session beyond Variable / Connection reads (see its caveat), which fails when it runs")
    elif ppart or pplan:
        mat_skip = "the assets are partitioned: a run needs a partition key chosen by a person"
    elif external:
        mat_skip = "the DAG reads assets that are produced outside this DAG (by another converted DAG, or by nothing: sources.py lists the ones no converted DAG produces); a run of this DAG alone cannot supply them"
    elif any(is_custom(t) for t in real):
        mat_skip = "the DAG runs a user-defined operator class, which may reach external systems"
    if tt["kind"] in ("cron_trigger", "cron_data_interval") and uses_ctx and not (ppart or pplan) and note in out:      # the header must match what was generated: the schedule runs through airflow_schedule when a task reads the run context
        sem_ = "data_interval" if tt["kind"] == "cron_data_interval" else "trigger"
        out = out.replace(note, "Schedule semantics: tasks converted here read the run context (date values such as ds, logical_date, data_interval_start / _end, prev_ds, next_ds, or the task instance), so the schedule is "
                          f"`airflow_schedule(..., {sem_!r})`: each run is tagged with the logical date Airflow's {'data-interval timetable (the default in Airflow 2)' if sem_ == 'data_interval' else 'trigger timetable (the default in Airflow 3)'} would give it. "
                          "A plain cron schedule would not give the same dates." + (f" The DAG's root tasks are sensors ({', '.join(sorted(gates))}), so the schedule is a trigger sensor "
                          "(`airflow_gated_schedule`): it checks them for each tick and starts the run, with the same tags, once they are met." if gates and set(gate_fns) == set(gates) and tt["kind"] != "manual" else ""), 1)
    sched_info: Any = {"cron": tt.get("cron"), "timezone": tz_name(tt["timezone"]) if tt.get("cron") else None} if tt["kind"] in ("cron_trigger", "cron_data_interval") and not (ppart or pplan) else None
    if ppart or pplan or tt["kind"] == "interval" or (gates and set(gate_fns) == set(gates)):
        sched_info = "unchecked"
    var_names = sorted({m_ for t_ in tasks.values() for txt_ in [json.dumps([t_.get("template_fields"), t_.get("op_args"), t_.get("op_kwargs"), (t_.get("callable") or {}).get("source"), (t_.get("operator_class") or {}).get("source")], default=str)]
                        for rx_ in (r"var\.(?:value|json)\.([A-Za-z0-9_\-]+)", r"Variable\.(?:get|set)\(\s*\\?['\"]([^'\"\\]+)", r"Variable\.key\s*==\s*\\?['\"]([^'\"\\]+)")
                        for m_ in re.findall(rx_, txt_)})
    json_var_names = sorted({m_ for t_ in tasks.values() for txt_ in [json.dumps([t_.get("template_fields"), t_.get("op_args"), t_.get("op_kwargs"), (t_.get("callable") or {}).get("source"), (t_.get("operator_class") or {}).get("source")], default=str)]
                             for rx_ in (r"var\.json\.([A-Za-z0-9_\-]+)", r"Variable\.get\(\s*\\?['\"]([^'\"\\]+)\\?['\"][^)]*deserialize_json\s*=\s*True")
                             for m_ in re.findall(rx_, txt_)})
    _cfiles = {t["callable"].get("file") for t in real if t.get("callable")} | {(t.get("operator_class") or {}).get("file") for t in real}
    _tp = third_party(support)
    off_path = repo_module_hits(_tp - local_modules(_tp, _cfiles), _cfiles - {None})
    for m_, path_ in sorted(off_path.items()):
        caveats.append({"task": "", "kind": "degraded", "reason": f"`{m_}` is the project's own module ({path_.name} in {path_.parent.name}/), not a pip package, but not on the import path Airflow sets up "
                        "(the DAG may add its folder to sys.path itself): put it in the converted project or install it as a package; it is left out of converted_requirements.txt"})
    test_info = {"dag_id": dag_id, "job": safe(dag_id), "json_variables": json_var_names, "schedule": sched_info, "materialize_skip": mat_skip, "variables": var_names,
                 "needs_shell": any(t["type"] in BASH | BASH_DEC for t in real),
                 "assets": {"/".join(keyparts[t["task_id"]]): task_info.get(t["task_id"], {}) for t in real},
                 "checks": check_list, "loadable_alone": not cosmos_keys, "sql_connections": sorted(c_ for c_, k_ in prov_conns.items() if k_ == "sql")}
    return out, {"assets": len(real), "elided": len(tasks) - len(real), "schedule": tt.get("cron"), "schedule_kind": tt.get("kind"), "dag_params": {k_: v_ for k_, v_ in dag_params.items() if k_ != "__macros__"},
                 "timezone": tz_name(tt["timezone"]) if tt.get("cron") else None, "triggers": triggers,
                 "resources": sorted(resources), "snowflake_resources": sorted(sf_resources), "provider_connections": dict(sorted(prov_conns.items())), "registry_connections": dict(sorted(reg_conns.items())), "shims": sorted(shims_used), "notes": notes, "caveats": caveats, "catalog_keys": [list(v) for v in rt_outlets.values()], "local_modules": sorted(local_modules(third_party(support), {t["callable"].get("file") for t in real if t.get("callable")})), "local_module_files": {k: str(v) for k, v in lm_vendor.items()},
                 "requirements": sorted((third_party(support) - local_modules(third_party(support), {t["callable"].get("file") for t in real if t.get("callable")}) - set(off_path)) | {r_ for v_ in iso_reqs.values() for r_ in v_} | {r_ for v_ in isolation.values() for r_ in v_.get("extra_requirements", [])} | ({"croniter"} if (uses_ctx and tt["kind"] == "cron_data_interval") or "__schedule__" in dag_params or (gates and tt["kind"] != "manual") else set()) | ({"babel"} if any("ds_format_locale" in json.dumps(task_templates(t), default=str) for t in tasks.values()) else set()) | ({"dagster-aws", "boto3"} if "SecretsManagerBackend" in shims_used else set()) | ({RM.DCC_REQUIREMENT, "sqlalchemy"} if shims_used & SQL_BASES else set()) | ({"sqlparse"} if shims_used & SQL_BASES and any("split_statements" in str((t_.get("operator_class") or {}).get("source") or "") + json.dumps(t_.get("sql_args") or {}, default=str) for t_ in tasks.values()) else set()) | ({"universal-pathlib"} if "ObjectStoragePath" in shims_used or any("object_storage_path" in json.dumps(t, default=str) for t in tasks.values()) else set()) | prov_reqs | cosmos_reqs | ({RM.DCC_REQUIREMENT} if any(dbt_step_call(t_) is not None for t_ in tasks.values()) else set()) | ({"dagster-community-components"} if (not gplan and any(k not in HOOK_KINDS and k not in ("on_execute_callback", "on_skipped_callback") for v_ in cb_code.values() for k, _ in v_)) or (ppart and ppart.get("via")) else set())), "external": sorted("/".join(e) for e in external), "external_writes": {k_: sorted(v_) for k_, v_ in sorted(ext_writes.items())}, "keys": keys,
                 "cosmos": cosmos_out, "cosmos_steps": cosmos_steps, "cosmos_files": cosmos_files,
                 "isolated": {k_: {"kind": v_["kind"], "requirements": v_["requirements"], **({"python_env": v_["spec"].get("python_env"), "python": v_["spec"].get("python")} if v_["spec"] and v_["spec"]["kind"] == "external" else {}),
                                   **({"script": v_["script"][0]} if v_["script"] else {})} for k_, v_ in isolation.items()},
                 "external_files": iso_files,
                 "cosmos_tasks": {m: ["/".join(k) for k in c["keys"]] for c in cosmos_clusters for m in c["members"]},
                 "cosmos_sinks": {m: ["/".join(k) for k in c["sink_keys"]] for c in cosmos_clusters for m in c["members"]},
                 "uses_context": uses_ctx, "ti_inputs": {k_: sorted(v_) for k_, v_ in ti_inputs.items() if v_}, "run_timeout_s": run_timeout, "partitions": (({"role": ppart["role"], **ppart["info"]}) if ppart else None),
                 "backfill": ({"job": safe(dag_id), "partitions": f"{ppart['info']['grain']} from {ppart['info']['start']} ({ppart['info']['tz']})",
                               "how": f"Dagster UI: Jobs > {safe(dag_id)} > Partitions > select the range > Launch backfill; or `dagster job backfill -j {safe(dag_id)} --from <first key> --to <last key>`. "
                                      "max_active_runs limits how many backfill runs run at once only once concurrency_limits.yaml is applied"} if ppart and ppart.get("catchup") else None), "mapping": ({"kind": pplan["kind"], "mapped": sorted(pplan["args"]), "producer": pplan.get("producer")} if pplan else
                             ({"kind": "graph", "mapped": sorted(gplan["mapped"])} if gplan else None)), "max_active_runs": max_runs, "max_active_tasks": max_tasks, "pools": pool_limits,
                 "task_keys": {**{t["task_id"]: "/".join(keyparts[t["task_id"]]) for t in real}, **{f: "/".join(keyparts[c]) for f, c in fold_into.items()}, **loop_members_report(dag, keyparts, fold_into)},
                 "loop_members": loop_members_report(dag, keyparts, fold_into),
                 "folded": dict(sorted(fold_into.items())), "glue": sorted(elided), "granularity": ({"mode": "product", "decisions": dict(sorted(gran_decisions.items()))} if GRANULARITY == "product" else None), "test_info": test_info, "asset_checks": check_list}


RUNTIME = '''"""Helpers used by the converted DAGs. Each mirrors what the Airflow operator or hook does."""

import os
import subprocess
import threading
from typing import Any, Optional

import dagster as dg


def run_shell(context: dg.AssetExecutionContext, command: str, env: Optional[dict[str, Any]] = None,
              cwd: Optional[str] = None, timeout: Optional[int] = None, xcom_json: bool = False, skip_on_exit_code: Any = (99,)) -> Any:
    """Run a BashOperator command with `bash -c`, as Airflow does. Returns the last line written to stdout, which is what
    Airflow pushes as the task's XCom (None when the command wrote nothing). An exit code in `skip_on_exit_code` (Airflow's default is 99)
    skips the task instead of failing it."""
    full_env = {**os.environ, **{k: str(v) for k, v in (env or {}).items()}}
    context.log.info(f"$ {command}")
    try:
        proc = subprocess.run(["bash", "-c", command], capture_output=True, text=True, encoding="utf-8", env=full_env, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired as e:           # Airflow raises AirflowTaskTimeout: the task fails
        raise dg.Failure(description=f"execution_timeout of {timeout} s exceeded", metadata={"command": command}) from e
    if proc.stdout:
        context.log.info(proc.stdout)
    skip_codes = [skip_on_exit_code] if isinstance(skip_on_exit_code, int) else list(skip_on_exit_code or [])
    if proc.returncode != 0 and proc.returncode in skip_codes:
        raise AirflowSkipException(f"command exited {proc.returncode}, which skips the task")
    if proc.returncode != 0:
        raise dg.Failure(description=f"command exited {proc.returncode}", metadata={"stderr": proc.stderr[-4000:], "command": command})
    lines = proc.stdout.splitlines() if proc.stdout else []
    last = lines[-1].rstrip() if lines else None
    if xcom_json and last is not None:                 # Airflow 3 stores the output as JSON when it parses as JSON (1 -> 1, '{"a": 1}' -> a dict)
        try:
            return json.loads(last)
        except ValueError:
            pass
    return last


def af_dbt_vars(text: Any) -> Any:
    """`--vars` after Jinja is rendered: dbt reads it as YAML (JSON is YAML), and the resource wants a dict."""
    import yaml
    v = yaml.safe_load(text) if isinstance(text, str) else text
    if not isinstance(v, dict):
        raise dg.Failure(description=f"--vars must be a YAML or JSON mapping, got {text!r}")
    return v


def af_dbt_command(context: dg.OpExecutionContext, project_dir: str, profiles_dir: Optional[str] = None, xcom_json: bool = False, env_vars: Optional[dict[str, Any]] = None, **run_kwargs: Any) -> Any:
    """A `dbt <command>` shell command run through the registry resource `dbt_command_resource` (DbtCommandResource.run), which raises dg.Failure on a non-zero exit.
    Returns the last line dbt wrote to stdout, which is what a BashOperator pushes as its XCom."""
    try:
        from dagster_community_components.resources.dbt_command_resource.component import DbtCommandResource
    except ImportError as e:
        raise dg.Failure(description="dagster-community-components (the registry's dbt_command_resource) is not installed in this code location; `dbt` must be on PATH too") from e
    res = DbtCommandResource(project_dir=project_dir, profiles_dir=profiles_dir)
    if os.environ.get("AIRFLOW_MIGRATION_DBT_TARGET"):       # a staging run (safe_validate.py): every dbt step uses the dev/staging target the env file names, never the code's own
        run_kwargs["target"] = os.environ["AIRFLOW_MIGRATION_DBT_TARGET"]
    if "log" in inspect.signature(res.run).parameters:      # newer releases stream dbt's output to the run log
        run_kwargs["log"] = context.log
    context.log.info(f"dbt_command_resource: {run_kwargs}")
    out = res.run(env_vars={k: str(v) for k, v in (env_vars or {}).items()} or None, **run_kwargs)
    lines = (out.get("stdout") or "").splitlines()
    last = lines[-1].rstrip() if lines else None
    if xcom_json and last is not None:
        try:
            return json.loads(last)
        except ValueError:
            pass
    return last


import collections.abc as _abc
import contextvars
import datetime as _dt
import inspect
import json
import logging
import re
import types
import uuid as _uuid_mod

_MISSING = object()
_AF_CTX: contextvars.ContextVar = contextvars.ContextVar("airflow_context", default=None)


class _DagRunView(types.SimpleNamespace):
    """`dag_run` as templates and callables see it. Airflow 2 prints a DagRun as `<DagRun dag @ logical date: run id, state:running, queued_at: None. externally triggered: False>`
    (a template such as `{{ dag_run }}` renders that text); Airflow 3 passes a plain data object, whose repr is the namespace's."""

    def __repr__(self):
        if AF_RT_MAJOR >= 3:
            return super().__repr__()
        queued = None if self.run_type == "manual" else self.queued_at
        return f"<DagRun {self.dag_id} @ {self.logical_date}: {self.run_id}, state:{self.state}, queued_at: {queued}. externally triggered: {self.external_trigger}>"


class _TaskInstance:
    """The part of Airflow's TaskInstance converted callables and templates use. Anything else raises."""

    def __init__(self, dag_id, task_id, run_id, try_number, upstream, context=None, keys=None):
        self.dag_id, self.task_id, self.run_id, self.try_number, self._up = dag_id, task_id, run_id, try_number, upstream
        self._dg_run_id = run_id                             # Dagster's run id (event lookups); `run_id` is replaced by the Airflow-style id in af_context
        self._ctx, self._keys = context, keys or {}
        self._rv = _MISSING
        self._xdag = {}                                      # {(dag id, task id): asset key path}: other converted DAGs' return values this step may pull (see af_context)
        self.state = "running"                               # a callback adapter sets it ('running', 'success', 'failed', 'up_for_retry') before calling the callback
        self.map_index = -1                                  # Airflow's value for a task that is not mapped; a mapped op sets its index (see af_context)

    @property
    def id(self):
        """Airflow's task instance id (a UUID): stable for the same task, run and map index here."""
        return _uuid_mod.uuid5(_uuid_mod.NAMESPACE_URL, f"airflow-ti/{self.dag_id}/{self.task_id}/{self.run_id}/{self.map_index}")

    def xcom_pull(self, task_ids=None, dag_id=None, key="return_value", include_prior_dates=False, map_indexes=None, default=None):
        if task_ids is None:
            return self._pull_any(dag_id, key, include_prior_dates, map_indexes, default)
        if map_indexes is not None and key == "return_value" and dag_id in (None, self.dag_id) and not include_prior_dates:
            ids = [task_ids] if isinstance(task_ids, str) else list(task_ids)
            idxs = [map_indexes] if isinstance(map_indexes, int) else list(map_indexes)
            out = []
            for i in ids:                                    # Airflow 3: one value per (task id, map index), task-major; a mapped task's collected values are the list over its instances
                seq = self._up.get(i)
                for m in idxs:
                    v = seq[m] if isinstance(seq, (list, tuple)) and -len(seq) <= m < len(seq) else None
                    out.append(default if v is None else v)
            return out[0] if isinstance(task_ids, str) and isinstance(map_indexes, int) else _pulled(out)
        if map_indexes is not None:
            raise NotImplementedError("xcom_pull with map_indexes of another DAG, a prior run or a pushed key is not mirrored")
        if dag_id not in (None, self.dag_id) or include_prior_dates:
            # another DAG's value, or a PRIOR run's: in Dagster that is the latest materialization of the asset that task became. A value pushed under a key is metadata on it;
            # the DAG's own return value cannot be read this way (load that asset as an input instead), so it stays loud.
            ids = [task_ids] if isinstance(task_ids, str) else list(task_ids)
            if key == "return_value" and dag_id not in (None, self.dag_id) and all((dag_id, i) in self._xdag for i in ids):
                vals = [self._pull_asset_value(self._xdag[(dag_id, i)], dag_id, i) for i in ids]      # the other DAG's asset: the value its latest run returned
                return vals[0] if isinstance(task_ids, str) else _pulled(vals)
            if key == "return_value":
                raise NotImplementedError("xcom_pull of another DAG's (or a prior run's) return value: declare that asset as an input (deps / AssetIn) or use context.instance to load it; only values pushed under a key (asset metadata) are mirrored")
            vals = [self._pull_latest(dag_id or self.dag_id, i, key, default) for i in ids]
            return vals[0] if isinstance(task_ids, str) else vals
        ids = [task_ids] if isinstance(task_ids, str) else list(task_ids)
        if key != "return_value":                            # a value another task pushed under a key: read from its materialization metadata
            vals = [self._pull_key(i, key, default) for i in ids]
            return vals[0] if isinstance(task_ids, str) else vals
        vals = []
        for i in ids:
            if i not in self._up:          # Airflow returns None for a task id it does not know (often a TaskGroup prefix left out)
                self._warn(i)
            vals.append(self._up.get(i, default))
        return vals[0] if isinstance(task_ids, str) else _pulled(vals)

    def _pull_any(self, dag_id, key, include_prior_dates, map_indexes, default):
        """`xcom_pull(key=...)` with no task id: Airflow reads that key from any task of this DAG run and returns the value pushed last. The tasks that ran before this one are wired in, so the
        candidates are their return values (key `return_value`) or the values they pushed under the key; the one pushed last (latest materialization) wins. Another DAG, a prior run or a mapped
        task has no counterpart here and stays loud."""
        if dag_id not in (None, self.dag_id) or include_prior_dates or map_indexes is not None:
            raise NotImplementedError("xcom_pull without task_ids from another DAG, a prior run or a mapped task is not mirrored: name the task")
        if key == "return_value":
            found = [(i, v) for i, v in self._up.items() if v is not None]
            if len(found) > 1:
                raise NotImplementedError(f"xcom_pull without task_ids: several upstream tasks returned a value ({sorted(i for i, _ in found)}) and Airflow returns the one pushed last, which is not recorded here: name the task")
            return found[0][1] if found else default
        best = None
        for i, ak in self._keys.items():
            if self._ctx is None or ak is None:
                continue
            records = self._ctx.instance.get_event_records(
                dg.EventRecordsFilter(event_type=dg.DagsterEventType.ASSET_MATERIALIZATION, asset_key=dg.AssetKey(ak)), limit=50, ascending=False)
            for r in records:
                md = r.asset_materialization.metadata
                if r.event_log_entry.run_id == self._dg_run_id and key in md:
                    ordered = md.get(key + _ORDER_SUFFIX)
                    value = json.loads(ordered.value) if ordered is not None else md[key].value
                    if best is None or r.event_log_entry.timestamp > best[0]:
                        best = (r.event_log_entry.timestamp, value)
                    break
        return best[1] if best else default

    def _pull_asset_value(self, key, dag_id, task_id):
        """The value of another converted DAG's task: its asset's latest materialization, loaded through the IO manager that stored it (a missing one fails, naming the asset)."""
        ak = dg.AssetKey(key)
        rec = self._ctx.instance.get_latest_materialization_event(ak)
        if rec is None:
            raise dg.Failure(description=f"xcom_pull(dag_id={dag_id!r}, task_ids={task_id!r}): the asset {ak.to_user_string()} that task became has never been materialized, so there is no return value "
                                         "to read (Airflow would return None). Materialize it first, or make this DAG depend on it.")
        out = dg.build_output_context(step_key=rec.step_key or "xdag", name="result", asset_key=ak, run_id=rec.run_id)
        return self._ctx.resources.io_manager.load_input(dg.build_input_context(asset_key=ak, upstream_output=out))

    def _pull_latest(self, dag_id, task_id, key, default):
        """the metadata `key` on the latest materialization (any run) of the asset (dag_id, task_id) became (default key path: [dag_id, task_id]); None when it was never materialized, as Airflow returns None."""
        asset_key = (self._keys.get(task_id) if dag_id == self.dag_id else None) or [dag_id, task_id]
        rec = self._ctx.instance.get_latest_materialization_event(dg.AssetKey(asset_key)) if self._ctx is not None else None
        mat = rec.asset_materialization if rec is not None else None
        if mat is not None and key in mat.metadata:
            ordered = mat.metadata.get(key + _ORDER_SUFFIX)
            return json.loads(ordered.value) if ordered is not None else mat.metadata[key].value
        return default

    def _warn(self, task_id):
        if getattr(self._ctx, "log", None) is not None:
            self._ctx.log.warning(f"xcom_pull of {task_id!r}: no such upstream task in this DAG run, so None was returned (as Airflow does). "
                                  "If the task is in a task group, its id starts with the group id.")

    def _pull_key(self, task_id, key, default):
        asset_key = self._keys.get(task_id)
        if asset_key is None or self._ctx is None:
            self._warn(task_id)
            return default
        records = self._ctx.instance.get_event_records(
            dg.EventRecordsFilter(event_type=dg.DagsterEventType.ASSET_MATERIALIZATION, asset_key=dg.AssetKey(asset_key)), limit=50, ascending=False)
        for r in records:
            if r.event_log_entry.run_id == self._dg_run_id and key in r.asset_materialization.metadata:
                ordered = r.asset_materialization.metadata.get(key + _ORDER_SUFFIX)
                return json.loads(ordered.value) if ordered is not None else r.asset_materialization.metadata[key].value
        return default

    def xcom_push(self, key, value=None, **_):
        """A value pushed under a key becomes metadata on this asset's materialization (a return value is the asset's value)."""
        if key == "return_value":                            # the task's value: kept, and used when the callable itself returns nothing (or, for a sensor, only the done flag)
            self._rv = value
            return
        try:
            json.dumps(value)
        except TypeError as e:
            raise dg.Failure(description=f"xcom_push of {key!r}: the value is not JSON-serializable ({e})") from e
        meta = dg.MetadataValue.json(value) if isinstance(value, (dict, list)) else value
        out = {key: meta}
        if _has_dict(value):                                 # Dagster stores a JSON metadata value with its keys sorted: the pushed order is kept in a text copy that a pull reads back
            out[key + _ORDER_SUFFIX] = dg.MetadataValue.text(json.dumps(value))
        self._ctx.add_output_metadata(out)


TaskInstance = _TaskInstance   # `from airflow.models import TaskInstance`: the class context["ti"] is, so isinstance(x, TaskInstance) and annotations hold; an ORM query on it still needs the metadata DB


NEVER_EXPIRE = _dt.timedelta.max      # Airflow 3.4's retention sentinel for the task / asset state stores: the shim keeps state until it is deleted whatever the retention


_ORDER_SUFFIX = "::order"


def _has_dict(value):
    return isinstance(value, dict) or (isinstance(value, (list, tuple)) and any(_has_dict(x) for x in value))


class _TaskStateStore:
    """Airflow 3.4's `task_state_store` (key/value state of ONE task instance, kept across its retries): a JSON file per (dag, task, run, map_index) under AIRFLOW_TASK_STATE_DIR
    (default: <tempdir>/af_task_state). Values must be JSON. A plain-Python shim: Dagster has no per-step key/value store (asset metadata is the nearest durable record)."""

    def __init__(self, dag_id, task_id, run_id, map_index):
        import tempfile
        d = os.environ.get("AIRFLOW_TASK_STATE_DIR") or os.path.join(tempfile.gettempdir(), "af_task_state")
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{dag_id}__{task_id}__{run_id}__{map_index}")
        self._path = os.path.join(d, name + ".json")

    def _load(self):
        try:
            with open(self._path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def _save(self, data):
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        with open(self._path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def get(self, key, default=None):
        return self._load().get(key, default)

    def set(self, key, value, retention=None):
        """`retention` (a timedelta or NEVER_EXPIRE) is accepted and not applied: the file stays until it is deleted (the state of one run id is not read by any other run)."""
        json.dumps(value)                                  # Airflow stores JSON: a value that is not JSON fails there too
        data = self._load()
        data[key] = value
        self._save(data)

    def delete(self, key):
        data = self._load()
        data.pop(key, None)
        self._save(data)

    def clear(self):
        self._save({})

    async def aget(self, key, default=None):               # the async forms of an `async def` task (Airflow 3.4): the same file, no real I/O wait
        return self.get(key, default)

    async def aset(self, key, value, retention=None):
        self.set(key, value, retention)

    async def adelete(self, key):
        self.delete(key)

    async def aclear(self):
        self.clear()


class BaseNotifier:
    """Airflow's `BaseNotifier` (a callable object whose `notify(context)` is called with the callback context), as a plain class: a notifier subclass copied from the DAG file runs unchanged.
    Airflow also renders the notifier's `template_fields` against the context first; that is not mirrored."""
    template_fields = ()

    def __init__(self, *args, **kwargs):
        pass

    def notify(self, context):
        raise NotImplementedError

    def __call__(self, *args):
        self.notify(args[-1])


def af_dag_callbacks(context, dag_id, state, fns, first_task=None):
    """Run a DAG's `on_success_callback` / `on_failure_callback` functions from a Dagster run-status sensor, with the context dict Airflow hands them (the parts a Dagster run can supply:
    dag, dag_id, run_id, dag_run (run_id, dag_id, state, conf, logical_date), logical_date, execution_date, ds, ts, params, conf, reason, exception = the run failure message). Not provided:
    task_instance / ti are supplied for Airflow 2 DAGs only (a namespace for the DAG's first task: task_id, state, run_id; an Airflow 2 DAG callback has one), and a DAG callback has none in Airflow 3; the DAG object's own attributes are not provided."""
    run = context.dagster_run
    ld = None
    try:
        tag = (run.tags or {}).get("airflow/logical_date")
        ld = _dt.datetime.fromisoformat(tag) if tag else _dt.datetime.fromtimestamp(context.instance.get_run_record_by_id(run.run_id).create_timestamp.timestamp(), tz=_dt.timezone.utc)
    except Exception:                                    # noqa: BLE001
        ld = _dt.datetime.now(_dt.timezone.utc)
    dag_run = types.SimpleNamespace(run_id=run.run_id, dag_id=dag_id, state=state, conf={}, logical_date=ld, execution_date=ld)
    ctx = {"dag": types.SimpleNamespace(dag_id=dag_id), "dag_id": dag_id, "run_id": run.run_id, "dag_run": dag_run, "logical_date": ld, "execution_date": ld,
           "ds": ld.astimezone(_dt.timezone.utc).strftime("%Y-%m-%d"), "ts": ld.isoformat(), "params": {}, "conf": {},
           "reason": "success" if state == "success" else "task_failure", "exception": None if state == "success" else getattr(context.dagster_event, "message", None)}
    if AF_RT_MAJOR < 3 and first_task:                    # Airflow 2 builds a DAG callback's context from the run's first task instance, so `context["ti"]` / `context["task_instance"]` exist there (Airflow 3 passes none)
        ti = types.SimpleNamespace(task_id=first_task, dag_id=dag_id, run_id=run.run_id, state="success" if state == "success" else "failed", try_number=1, map_index=-1,
                                   xcom_pull=lambda *a, **k: None, xcom_push=lambda *a, **k: None)
        ctx["ti"] = ctx["task_instance"] = ti
    for fn in fns:
        fn(ctx)


class _AssetStateStore:
    """Airflow 3.4's `asset_state_store[asset]` (key/value state kept ON THE ASSET across runs, e.g. a watermark): a JSON file per asset (its URI, else its name) under AIRFLOW_ASSET_STATE_DIR
    (default: <tempdir>/af_asset_state). Same `get`/`set`/`delete`/`clear` as the task store. A plain-Python shim: Dagster has no per-asset key/value store (the nearest durable records are the
    asset's materialization metadata, or a resource you back with a database); point AIRFLOW_ASSET_STATE_DIR at durable storage to keep the state between deployments."""

    def __getitem__(self, asset):
        import tempfile
        d = os.environ.get("AIRFLOW_ASSET_STATE_DIR") or os.path.join(tempfile.gettempdir(), "af_asset_state")
        ref = asset if isinstance(asset, str) else (getattr(asset, "uri", None) or getattr(asset, "name", None) or str(asset))
        store = _TaskStateStore.__new__(_TaskStateStore)
        store._path = os.path.join(d, re.sub(r"[^A-Za-z0-9_.-]", "_", ref) + ".json")
        return store


AF_ISO_DT = False          # set when the runtime is written: Airflow before 2.8 prints datetimes in templates with a T (2026-07-02T05:00:00+00:00)
AF_RT_MAJOR = 2          # the Airflow major version of the converted DAGs (written by convert_ir.py): Airflow 2's xcom_pull of several tasks / indexes returns a lazy sequence, Airflow 3's a list


class LazySelectSequence(list):
    """What Airflow 2's `ti.xcom_pull` returns for several task ids or map indexes: a read-only lazy sequence that prints as `LazySelectSequence([n items])`."""

    def __repr__(self):
        return f"LazySelectSequence([{len(self)} item{'' if len(self) == 1 else 's'}])"

    __str__ = __repr__


def _pulled(vals):
    return LazySelectSequence(vals) if AF_RT_MAJOR < 3 else vals


class _PDate(_dt.datetime):
    """The dates of an Airflow context are pendulum DateTimes: a datetime plus the helpers templates and callables use (`data_interval_end.in_timezone("Asia/Seoul")`, `.to_date_string()`, `.add(days=1)`, `.start_of("month")`)."""

    @classmethod
    def _of(cls, x):
        return cls(x.year, x.month, x.day, x.hour, x.minute, x.second, x.microsecond, x.tzinfo)

    def in_timezone(self, tz):
        import zoneinfo
        return self._of(self.astimezone(zoneinfo.ZoneInfo(tz) if isinstance(tz, str) else tz))

    in_tz = in_timezone

    def to_date_string(self):
        return self.strftime("%Y-%m-%d")

    def to_datetime_string(self):
        return self.strftime("%Y-%m-%d %H:%M:%S")

    def to_iso8601_string(self):
        return self.isoformat()

    @property
    def int_timestamp(self):
        return int(self.timestamp())

    def add(self, years=0, months=0, weeks=0, days=0, hours=0, minutes=0, seconds=0, microseconds=0):
        from dateutil.relativedelta import relativedelta
        return self._of(self + relativedelta(years=years, months=months, weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds, microseconds=microseconds))

    def subtract(self, **kw):
        return self.add(**{k: -v for k, v in kw.items()})

    def start_of(self, unit):
        order = ["year", "month", "day", "hour", "minute", "second"]
        reset = {"month": 1, "day": 1, "hour": 0, "minute": 0, "second": 0}
        return self._of(self.replace(microsecond=0, **{k: reset[k] for k in order[order.index(unit) + 1:]}))

    def end_of(self, unit):
        from dateutil.relativedelta import relativedelta
        nxt = self.start_of(unit) + relativedelta(**{unit + "s": 1})
        return self._of(nxt - _dt.timedelta(microseconds=1))


class _IsoDatetime(_PDate):
    def __str__(self):
        return self.isoformat()


def _iso(x):
    if not isinstance(x, _dt.datetime):
        return x
    return (_IsoDatetime if AF_ISO_DT else _PDate)._of(x)


def days_ago(n, hour=0, minute=0, second=0, microsecond=0):
    """`airflow.utils.dates.days_ago` (Airflow 2): midnight UTC today, n days back, at the given time of day; a timezone-aware datetime, as pendulum's `today('UTC').add(days=-n)`."""
    today = _dt.datetime.now(_dt.timezone.utc).replace(hour=hour, minute=minute, second=second, microsecond=microsecond)
    return _iso(today - _dt.timedelta(days=n))


dates = types.SimpleNamespace(days_ago=days_ago)        # `from airflow.utils import dates`


class _DagShim:
    """The `dag` of the Airflow context: its id and `following_schedule(dttm)` for a plain cron schedule (the next time the cron expression fires after dttm, in UTC); any other schedule raises."""

    def __init__(self, dag_id, schedule=None):
        self.dag_id = dag_id
        self._schedule = schedule or {}

    def __repr__(self):                                  # what the context's `dag` printed before it had methods (a SimpleNamespace)
        return f"namespace(dag_id={self.dag_id!r})"

    def __eq__(self, other):
        return isinstance(other, _DagShim) and other.dag_id == self.dag_id

    __hash__ = None

    def following_schedule(self, dttm):
        cron = self._schedule.get("cron")
        if not cron:
            raise NotImplementedError("dag.following_schedule: the DAG's schedule is not a plain cron expression the converter carried, so the next run time is not known here")
        from croniter import croniter
        import zoneinfo
        tz = zoneinfo.ZoneInfo(self._schedule.get("timezone") or "UTC")
        base = dttm if dttm.tzinfo is not None else dttm.replace(tzinfo=_dt.timezone.utc)
        return _iso(croniter(cron, base.astimezone(tz)).get_next(_dt.datetime).astimezone(_dt.timezone.utc))


class _TaskShim:
    """The `task` of the Airflow context: its ids, and `render_template(content, context)`, which renders a string (or each string in a list, tuple, set or dict) with the runtime's Jinja environment."""

    def __init__(self, task_id, dag_id, params=None):
        self.task_id, self.dag_id = task_id, dag_id
        self.params = dict(params or {})
        self.python_callable = None                     # set by call_with_context for a callable converted with af_keep_source

    def render_template(self, content, context=None, jinja_env=None, seen_oids=None):
        ctx = context if context is not None else (_AF_CTX.get() or {})
        if isinstance(content, str):
            return render(ctx, content) if ("{{" in content or "{%" in content or "{#" in content) else content
        if isinstance(content, (list, tuple, set)):
            return type(content)(self.render_template(x, ctx) for x in content)
        if isinstance(content, dict):
            return {k: self.render_template(v, ctx) for k, v in content.items()}
        return content


_AF_LOG: contextvars.ContextVar = contextvars.ContextVar("airflow_task_log", default=None)


class _TaskLogHandler(logging.Handler):
    """Airflow's `airflow.task` logger is the task log; here it is the step's Dagster log (the step that called af_context last in this thread)."""

    def emit(self, record):
        log = _AF_LOG.get()
        if log is not None:
            try:
                log.log(record.levelno, record.getMessage())
            except Exception:                            # noqa: BLE001  the step that set this log has ended (its instance is gone): drop the line
                _AF_LOG.set(None)


class _ModuleLogHandler(logging.Handler):
    """A task's own `logging.getLogger(__name__)` lines are in Airflow's task log too (the root logger carries the task handler there); here they go to the running step's Dagster log. Dagster's own loggers and `airflow.*`
    (already routed) are skipped; outside a step a warning still reaches stderr, as Python's last-resort handler would."""

    _busy = threading.local()

    def emit(self, record):
        if record.name.split(".")[0] in ("dagster", "dagster_shared", "airflow", "asyncio", "sqlalchemy", "alembic"):
            return
        if getattr(self._busy, "on", False):             # writing the step's log can itself log (the event store): never recurse into it
            return
        self._busy.on = True
        try:
            log = _AF_LOG.get() or dg.OpExecutionContext.get().log
            log.log(record.levelno, record.getMessage())
        except Exception:                                # noqa: BLE001  no step is running (or its instance is gone)
            if record.levelno >= logging.WARNING:
                logging.lastResort.handle(record)
        finally:
            self._busy.on = False


def _route_task_logger(context):
    lg = logging.getLogger("airflow.task")
    if not any(isinstance(h, _TaskLogHandler) for h in lg.handlers):
        lg.addHandler(_TaskLogHandler())
        lg.setLevel(logging.INFO)                        # Airflow's task logger logs INFO and up
    _AF_LOG.set(getattr(context, "log", None))


def _route_module_loggers():
    root = logging.getLogger()
    if not any(isinstance(h, _ModuleLogHandler) for h in root.handlers):
        root.addHandler(_ModuleLogHandler())
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)                  # Airflow's root logger logs INFO and up


_route_module_loggers()


def _prev_success(context, run):
    """The previous successful run of this job, as Airflow's prev_*_success context members: the data interval it covered and when it started and ended (None when there was none)."""
    out = {}
    try:
        inst = context.instance
        rec = inst.get_run_record_by_id(run.run_id)
        prev = inst.get_run_records(dg.RunsFilter(job_name=run.job_name, statuses=[dg.DagsterRunStatus.SUCCESS], created_before=rec.create_timestamp), limit=1)
        if prev:
            p, tags = prev[0], dict(prev[0].dagster_run.tags or {})
            utc = _dt.timezone.utc
            lo = _dt.datetime.fromisoformat(tags["airflow/logical_date"]) if tags.get("airflow/logical_date") else p.create_timestamp
            hi = _dt.datetime.fromisoformat(tags["airflow/data_interval_end"]) if tags.get("airflow/data_interval_end") else lo
            out = {"start": _iso(lo.astimezone(utc)), "end": _iso(hi.astimezone(utc)),
                   "started": _iso(p.start_time and _dt.datetime.fromtimestamp(p.start_time, tz=utc)), "ended": _iso(p.end_time and _dt.datetime.fromtimestamp(p.end_time, tz=utc))}
    except Exception:                                    # noqa: BLE001  no instance or run record (a bare context)
        pass
    return out


class _Context(dict):
    """Airflow's task `Context` is a mapping, not a dict; the same here (it is a dict underneath, so `**context` and `context['ti']` work, and a call trace can tell it from a plain dict)."""


def af_context(context, dag_id, task_id, params, upstream, keys=None, xdag=None):
    """Rebuild the Airflow task context from the Dagster run. The logical date comes from run tags that airflow_schedule sets;
    a run without them (a manual run) uses the current time, as Airflow does for a manual trigger. ds is the UTC date of the
    logical date."""
    run = getattr(context, "run", None)
    tags = dict(getattr(run, "tags", None) or {})
    utc = _dt.timezone.utc
    window = None                                        # a time-partitioned run: the verified templating pattern takes ds and the interval from the partition's window
    try:
        if context.has_partition_key:
            window = context.partition_time_window
    except Exception:                                    # noqa: BLE001  not a time partition (static or dynamic keys), or an op context without one
        window = None
    if tags.get("airflow/logical_date"):                 # a scheduled run carries Airflow's own logical date
        ld = _dt.datetime.fromisoformat(tags["airflow/logical_date"])
    elif window is not None:
        ld = window.start
    else:
        ld = None                                        # a manual run: Airflow's logical date is the moment the run started, the same for every task of the run
        try:
            ld = _dt.datetime.fromtimestamp(context.instance.get_run_record_by_id(run.run_id).create_timestamp.timestamp(), tz=utc)
        except Exception:                                # noqa: BLE001  no instance or run record (a bare context)
            ld = _dt.datetime.now(utc)
    if tags.get("airflow/data_interval_end"):
        de = _dt.datetime.fromisoformat(tags["airflow/data_interval_end"])
    else:
        de = window.end if window is not None else ld
    ld, de = ld.astimezone(utc), de.astimezone(utc)
    ds = ld.strftime("%Y-%m-%d")
    nxt = _dt.datetime.fromisoformat(tags["airflow/next_logical_date"]).astimezone(utc) if tags.get("airflow/next_logical_date") else (de if de != ld else ld)
    prv = _dt.datetime.fromisoformat(tags["airflow/prev_logical_date"]).astimezone(utc) if tags.get("airflow/prev_logical_date") else None
    if prv is None and window is None and not tags.get("airflow/logical_date") and "dagster/from_automation_condition" not in tags:
        prv = ld                                         # a manually triggered run (Airflow: external_trigger): the "previous" date is the logical date itself, as `prev_ds` / `prev_execution_date` give
    one = _dt.timedelta(days=1)
    ra = _dt.datetime.fromisoformat(tags["airflow/run_after"]).astimezone(utc) if tags.get("airflow/run_after") else de      # when the run became due: the tick of a schedule, the end of the window of a partition, the moment of a manual run (= its logical date)
    if window is not None and not tags.get("airflow/run_after"):
        ra = max(window.end.astimezone(utc), ld)
    prev_ok = _prev_success(context, run)
    conf = json.loads(tags.get("airflow/conf", "{}"))
    run_id = run.run_id if run is not None else context.run_id        # context.run_id is deprecated in current Dagster
    started = db_id = None
    try:
        rec_ = context.instance.get_run_record_by_id(run.run_id)
        started, db_id = rec_.create_timestamp, rec_.storage_id         # `dag_run.id` is Airflow's DagRun primary key: the run record's storage id is the same kind of counter (1 for the first run of a fresh instance)
    except Exception:                                    # noqa: BLE001
        pass
    started = (started or _dt.datetime.now(utc)).astimezone(utc)
    run_type = "scheduled" if tags.get("airflow/logical_date") else ("asset_triggered" if "dagster/from_automation_condition" in tags else "manual")
    _route_task_logger(context)
    ti = _TaskInstance(dag_id, task_id, run_id, getattr(context, "retry_number", 0) + 1, upstream, context, keys)
    ti._xdag = xdag or {}
    af_run_id = tags.get("airflow/run_id") or f"{'scheduled' if tags.get('airflow/logical_date') else 'manual'}__{ld.isoformat()}"      # Airflow's `<run type>__<logical date>`; Dagster's own id stays the key for event lookups
    ti.run_id = af_run_id
    try:                                                 # a dynamically mapped op: the mapping key is `i<index>` (see the fan-out op), which is Airflow's map_index
        mk = context.get_mapping_key() if hasattr(context, "get_mapping_key") else None
        if mk and re.fullmatch(r"i\\d+", mk):
            ti.map_index = int(mk[1:])
    except Exception:                                    # noqa: BLE001  an asset context has no mapping key
        pass
    pkey = pdate = None                                  # the Dagster partition of this run (the key is Dagster's format, the date the window start)
    try:
        if context.has_partition_key:
            pkey = context.partition_key
            pdate = context.partition_time_window.start
    except Exception:                                    # noqa: BLE001
        pass
    if pkey is None:
        pkey = tags.get("airflow/partition_key")           # a run launched for a partition key the producer records itself
    return _Context({"ds": ds, "ds_nodash": ds.replace("-", ""), "ts": ld.isoformat(), "ts_nodash": ld.strftime("%Y%m%dT%H%M%S"),
            "logical_date": _iso(ld), "execution_date": _iso(ld), "data_interval_start": _iso(ld), "data_interval_end": _iso(de),
            "run_id": af_run_id, "params": {k: v for k, v in dict(params or {}).items() if k not in ("__macros__", "__schedule__")}, "conf": conf, **dict((params or {}).get("__macros__") or {}),
            "next_execution_date": _iso(nxt), "next_ds": nxt.strftime("%Y-%m-%d"), "next_ds_nodash": nxt.strftime("%Y%m%d"),
            "prev_execution_date": _iso(prv), "prev_ds": prv.strftime("%Y-%m-%d") if prv else None, "prev_ds_nodash": prv.strftime("%Y%m%d") if prv else None,
            "tomorrow_ds": (ld + one).strftime("%Y-%m-%d"), "tomorrow_ds_nodash": (ld + one).strftime("%Y%m%d"),
            "yesterday_ds": (ld - one).strftime("%Y-%m-%d"), "yesterday_ds_nodash": (ld - one).strftime("%Y%m%d"),
            "ts_nodash_with_tz": ld.strftime("%Y%m%dT%H%M%S%z"), "task_instance_key_str": f"{dag_id}__{task_id}__{ld.strftime('%Y%m%d')}", "prev_data_interval_start_success": prev_ok.get("start"), "prev_data_interval_end_success": prev_ok.get("end"),
            "prev_start_date_success": prev_ok.get("started"), "prev_end_date_success": prev_ok.get("ended"),
            "dag": _DagShim(dag_id, (params or {}).get("__schedule__")), "task": _TaskShim(task_id, dag_id, params), "test_mode": False, "ti": ti, "task_instance": ti,
            "dag_run": _DagRunView(id=db_id, state="running", run_id=af_run_id, conf=conf, logical_date=ld, execution_date=ld, dag_id=dag_id, partition_key=pkey, partition_date=pdate,
                                             run_after=_iso(ra), data_interval_start=_iso(ld), data_interval_end=_iso(de), start_date=_iso(started), end_date=None, queued_at=_iso(started), clear_number=0,
                                             run_type=run_type, external_trigger=run_type == "manual"),
            "partition_key": pkey, "outlet_events": _OutletEvents(context), "inlet_events": _InletEvents(context),
            "triggering_asset_events": (_te := _TriggeringEvents(context, dag_id)), "triggering_dataset_events": _te,
            "task_state_store": _TaskStateStore(dag_id, task_id, run_id, ti.map_index), "asset_state_store": _AssetStateStore(),
            "var": _VarNamespace(), "conn": _ConnNamespace()})


def af_keep_source(fn, name, source, file, lineno):
    """A copy of the converted function that answers `inspect.getsource`, `getsourcelines`, `__name__` and `__code__.co_filename` / `co_firstlineno` like the ORIGINAL function: the original source text is
    registered with `linecache` under the original file name (at the original's line numbers; callables of one file share the entry), and the code object is re-labelled with that file, line and name. The body is the
    converted function's own (the converter may have changed it, e.g. a shimmed import), so the text `inspect` returns is the original's, not necessarily what runs. `task.python_callable` is this copy."""
    import linecache
    import types
    new_lines = source.splitlines(True)
    if new_lines and not new_lines[-1].endswith("\\n"):
        new_lines[-1] += "\\n"
    have = linecache.cache.get(file)
    lines = list(have[2]) if have and have[1] is None else []              # every callable of one file shares the file's entry (text at its own line numbers)
    lines += ["\\n"] * (lineno - 1 + len(new_lines) - len(lines))
    lines[lineno - 1:lineno - 1 + len(new_lines)] = new_lines
    linecache.cache[file] = (len("".join(lines)), None, lines, file)      # mtime None: linecache.checkcache leaves it alone, even when a file of that name exists
    code = fn.__code__.replace(co_filename=file, co_firstlineno=lineno, co_name=name, co_qualname=name)
    new = types.FunctionType(code, fn.__globals__, name, fn.__defaults__, fn.__closure__)
    new.__kwdefaults__ = fn.__kwdefaults__
    new.__annotations__ = dict(fn.__annotations__)
    new.__doc__ = fn.__doc__
    new._af_callable = new
    return new


def call_with_context(fn, args, kwargs, ctx):
    """PythonOperator's rule: context is merged under op_kwargs; a **kwargs callable gets everything, otherwise only the
    parameters it names (and that op_args did not already fill)."""
    sig = inspect.signature(fn)
    merged = {**ctx, **kwargs}
    if "context" in sig.parameters and "context" not in kwargs:          # a callable that takes the whole context dict (`def f(context)`): the same dict `get_current_context()` returns
        merged["context"] = ctx
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        call_kwargs = merged
    else:
        bound = set(sig.bind_partial(*args).arguments)
        call_kwargs = {k: merged[k] for k, p in sig.parameters.items()
                       if k in merged and k not in bound and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)}
    kept = getattr(fn, "_af_callable", None)
    if kept is not None and ctx.get("task") is not None:             # `task.python_callable`: the function carrying the original source (functools.wraps copies the marker through timeout / sync wrappers)
        ctx["task"].python_callable = kept
    token = _AF_CTX.set(ctx)
    try:
        result = fn(*args, **call_kwargs)
        if inspect.isgenerator(result):                      # a task that yields Metadata(asset, extra) and may return a value
            value = None
            try:
                while True:
                    item = next(result)
                    if isinstance(item, Metadata) and "outlet_events" in ctx:
                        ctx["outlet_events"][item.asset].extra.update(item.extra)
            except StopIteration as stop:
                value = stop.value
            result = value
        if "outlet_events" in ctx:
            ctx["outlet_events"].flush()
        rv = getattr(ctx.get("ti"), "_rv", _MISSING)
        if rv is not _MISSING:                              # ti.xcom_push(key="return_value", ...) inside the callable
            if isinstance(result, bool):
                result = PokeReturnValue(result, rv)
            elif result is None:
                result = rv
        return result
    finally:
        _AF_CTX.reset(token)
        _AF_LOG.set(None)                                # the step's log is not the task logger's target any more


def get_current_context():
    ctx = _AF_CTX.get()
    if ctx is None:
        raise RuntimeError("get_current_context() called outside a converted task")
    return ctx


class AirflowRuntimeError(Exception):
    """airflow.sdk.exceptions.AirflowRuntimeError (Airflow 3's task SDK): the error a missing Variable or Connection raises."""


class _AfCrit:
    """One `Model.column == value` / `Model.column.in_([...])` criterion, as `session.query(Variable).filter(...)` hands it over."""

    def __init__(self, col, op, val):
        self.col, self.op, self.val = col, op, val


class _AfColumn:
    """A model column on the Variable / Connection shims: a class-level `Variable.key == "x"` builds a criterion, an instance reads its own value."""

    def __init__(self, name=None):
        self.name = name

    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, obj, owner=None):
        return self if obj is None else obj.__dict__.get(self.name)

    def __eq__(self, other):
        return _AfCrit(self.name, "eq", other)

    __hash__ = object.__hash__

    def in_(self, values):
        return _AfCrit(self.name, "in", list(values))


class Variable:
    """Airflow Variables from the environment (AIRFLOW_VAR_<KEY>), which is what Airflow's own environment backend reads. `session.query(Variable)` (see Session below) reads through `Variable.get`."""

    key = _AfColumn()
    val = _AfColumn()

    def __init__(self, key=None, val=None, description=None):
        self.key, self.val, self.description = key, val, description

    def get_val(self):
        return self.val

    @classmethod
    def get(cls, key, default_var=_MISSING, deserialize_json=False, default=_MISSING):
        v = _secrets_backend_value("get_variable", key)           # a secrets backend named by AIRFLOW__SECRETS__BACKEND is asked first, as Airflow does
        if v is None:
            v = os.environ.get("AIRFLOW_VAR_" + key.upper())
        if v is not None and deserialize_json and AF_RT_MAJOR >= 3:
            try:
                return json.loads(v)
            except ValueError:
                v = None                       # Airflow 3's task SDK logs "Unable to retrieve variable from secrets backend" for a value that is not JSON and goes on as if the variable were missing
        if v is None:
            d = default if default is not _MISSING else default_var
            if d is _MISSING:
                if AF_RT_MAJOR >= 3:
                    raise AirflowRuntimeError(f"VARIABLE_NOT_FOUND: {{'key': {key!r}}}")      # what Airflow 3's task SDK raises for a missing Variable
                raise KeyError(f"Variable {key} does not exist")
            return d
        return json.loads(v) if deserialize_json else v

    @classmethod
    def set(cls, *a, **k):
        raise NotImplementedError("Variable.set is not mirrored")


def _ds_add(ds, days):
    return (_dt.datetime.strptime(ds, "%Y-%m-%d") + _dt.timedelta(days=days)).strftime("%Y-%m-%d")


def _ds_format(ds, input_format, output_format):
    return _dt.datetime.strptime(str(ds), input_format).strftime(output_format)


def _ds_format_locale(ds, input_format, output_format, locale=None):
    """Airflow's macros.ds_format_locale: needs `babel` (pip install babel), as Airflow does."""
    from babel.dates import format_date
    return format_date(_dt.datetime.strptime(str(ds), input_format), format=output_format, locale=locale)


def _lazy_macro_modules():
    out = {}
    for name in ("yaml", "dateutil"):                  # macros.yaml / macros.dateutil: present when the package is installed (Airflow ships both)
        try:
            out[name] = __import__(name)
        except ImportError:
            pass
    if "dateutil" in out:
        import dateutil.parser, dateutil.relativedelta, dateutil.tz  # noqa: E401,F401
    return out


class _VarValue:
    def __getattr__(self, key):
        v = os.environ.get("AIRFLOW_VAR_" + key.upper())
        if v is None:
            raise KeyError(f"Variable {key} does not exist")
        return v


class _VarJson:
    def __getattr__(self, key):
        return json.loads(getattr(_VarValue(), key))


class _VarNamespace:
    """`{{ var.value.x }}` and `{{ var.json.x }}`: Airflow Variables from AIRFLOW_VAR_<KEY>, as Variable.get reads them."""
    value = _VarValue()
    json = _VarJson()


def render(ctx, text):
    """Render an Airflow-style Jinja template: sandboxed, strict about undefined names, with the ds/ts filters and ds macros."""
    import jinja2
    from jinja2.sandbox import SandboxedEnvironment
    env = SandboxedEnvironment(undefined=jinja2.StrictUndefined, extensions=["jinja2.ext.do"], cache_size=0)
    env.filters.update({"ds": lambda v: v.strftime("%Y-%m-%d"), "ds_nodash": lambda v: v.strftime("%Y%m%d"),
                        "ts": lambda v: v.isoformat(), "ts_nodash": lambda v: v.strftime("%Y%m%dT%H%M%S")})
    import random as _random
    import time as _time
    import uuid as _uuid
    macros = types.SimpleNamespace(ds_add=_ds_add, ds_format=_ds_format, ds_format_locale=_ds_format_locale, datetime=_dt.datetime, timedelta=_dt.timedelta,
                                   json=json, time=_time, uuid=_uuid, random=_random, **_lazy_macro_modules())
    return env.from_string(text).render(**{"var": _VarNamespace(), **ctx}, macros=macros)


def af_continuous(context, job_name):
    """ContinuousTimetable: a new run as soon as the last one ends. Requests a run of the job when none is queued or in progress, otherwise skips the tick."""
    active = context.instance.get_runs(dg.RunsFilter(job_name=job_name, statuses=[dg.DagsterRunStatus.QUEUED, dg.DagsterRunStatus.NOT_STARTED, dg.DagsterRunStatus.STARTING,
                                                                                  dg.DagsterRunStatus.STARTED, dg.DagsterRunStatus.CANCELING]), limit=1)
    if active:
        return dg.SkipReason(f"run {active[0].run_id[:8]} of {job_name} is still in progress")
    return dg.RunRequest(tags={"airflow/run_after": _dt.datetime.now(_dt.timezone.utc).isoformat()})


def af_kafka_watcher(context, name, asset_key, topics, apply_function=None, apply_args=(), apply_kwargs=None, kafka_config_id="kafka_default", poll_timeout=1, commit_offset=True,
                     max_messages=100):
    """An `AssetWatcher` on the Kafka provider's `AwaitMessageTrigger` (what `MessageQueueTrigger("kafka://...")` resolves to): consume the topics with confluent-kafka (the client the provider
    uses, the connection's extras are the consumer config), pass each message to `apply_function` (a dotted path, imported now; no function: every message counts) and, for a truthy result,
    record an asset event on the watched asset. The eager condition of the DAG's tasks then runs the DAG, one run per evaluation that saw events."""
    import importlib
    try:
        from confluent_kafka import Consumer
    except ImportError:
        return dg.SkipReason("confluent-kafka is not installed (pip install confluent-kafka): the Kafka watcher cannot poll")
    fn = None
    if apply_function:
        mod_, _, attr_ = str(apply_function).rpartition(".")
        try:
            fn = getattr(importlib.import_module(mod_), attr_)
        except (ImportError, AttributeError) as e:
            raise RuntimeError(f"the watcher's apply_function {apply_function!r} cannot be imported ({e}): put the module on the code location's path") from e
    conf = dict(Connection.get(kafka_config_id).extra_dejson)
    conf.setdefault("group.id", "dagster_" + name)
    conf["enable.auto.commit"] = False
    consumer = Consumer(conf)
    events = []
    try:
        consumer.subscribe(list(topics))
        msgs = consumer.consume(num_messages=max_messages, timeout=poll_timeout) or []
        for m in msgs:
            if m.error():
                raise RuntimeError(f"Kafka error on {topics}: {m.error()}")
            payload = fn(m, *(apply_args or ()), **(apply_kwargs or {})) if fn else m.value()
            if payload:
                events.append(dg.AssetMaterialization(asset_key=dg.AssetKey(asset_key), metadata={"topic": str(m.topic()), "partition": int(m.partition()), "offset": int(m.offset()),
                                                                                                  "payload": str(payload)[:500]}))
        if commit_offset and msgs:
            consumer.commit(asynchronous=False)
    finally:
        consumer.close()
    if not events:
        return dg.SkipReason(f"no message on {list(topics)} that apply_function accepts")
    return dg.SensorResult(asset_events=events)


def af_paused_by_failures(instance, job_name, limit):
    """max_consecutive_failed_dag_runs: True when the job's last `limit` finished runs all failed."""
    done = instance.get_runs(dg.RunsFilter(job_name=job_name, statuses=[dg.DagsterRunStatus.SUCCESS, dg.DagsterRunStatus.FAILURE, dg.DagsterRunStatus.CANCELED]), limit=limit)
    return len(done) == limit and all(r.status == dg.DagsterRunStatus.FAILURE for r in done)


def airflow_interval_sensor(name, job, interval_seconds, start, semantics):
    """A fixed-interval schedule that is not a cron one (e.g. every 365 days and 6 hours), the way Airflow's DeltaDataIntervalTimetable / DeltaTriggerTimetable fire it: at the
    boundaries start + n x interval. Each evaluation requests the latest boundary that has passed and no run has been requested for (the run key dedupes), carrying the logical date
    as run tags: the interval's start for "data_interval" (runs after the interval ends, n >= 1), the boundary itself for "trigger" (n >= 0)."""
    start_dt = _dt.datetime.fromisoformat(start)
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=_dt.timezone.utc)
    step = _dt.timedelta(seconds=interval_seconds)

    @dg.sensor(name=name, job=job, minimum_interval_seconds=60)
    def interval_sensor(context):
        now = _dt.datetime.now(_dt.timezone.utc)
        n = int((now - start_dt) // step)
        if n < (1 if semantics == "data_interval" else 0):
            return dg.SkipReason(f"the first run is due at {(start_dt + step * (1 if semantics == 'data_interval' else 0)).isoformat()}")
        boundary = start_dt + step * n
        if context.cursor == boundary.isoformat():
            return dg.SkipReason(f"the run for {boundary.isoformat()} was requested")
        utc = _dt.timezone.utc
        logical = boundary - step if semantics == "data_interval" else boundary
        tags = {"airflow/logical_date": logical.astimezone(utc).isoformat(), "airflow/data_interval_end": boundary.astimezone(utc).isoformat(),
                "airflow/run_after": boundary.astimezone(utc).isoformat(), "airflow/prev_logical_date": (logical - step).astimezone(utc).isoformat(),
                "airflow/next_logical_date": (logical + step).astimezone(utc).isoformat()}
        context.update_cursor(boundary.isoformat())
        return dg.RunRequest(run_key=boundary.isoformat(), tags=tags)

    return interval_sensor


def airflow_schedule(name, job, cron, tz, semantics, max_failed=0, tags=None):
    """A cron schedule whose runs carry the Airflow logical date as tags. semantics: "trigger" (Airflow 3: logical date = the tick)
    or "data_interval" (Airflow 2: the run covers the interval that ended at the tick, so the logical date is the previous tick)."""
    if semantics == "data_interval":
        try:
            from croniter import croniter       # not a Dagster dependency: the project must install it (converted_requirements.txt lists it)
        except ImportError as e:
            raise ImportError("Airflow 2 data-interval schedules need the `croniter` package") from e

    try:
        from croniter import croniter
    except ImportError:
        croniter = None                         # only the next/prev macros need it outside data-interval schedules

    def execution_fn(ctx):
        if max_failed and af_paused_by_failures(ctx.instance, job.name, max_failed):
            return dg.SkipReason(f"paused: the last {max_failed} runs of {job.name} all failed (max_consecutive_failed_dag_runs); a successful run resumes the schedule")
        tick = ctx.scheduled_execution_time
        logical = croniter(cron, tick).get_prev(_dt.datetime) if semantics == "data_interval" else tick
        utc = _dt.timezone.utc
        tags_ = {**(tags or {}), "airflow/logical_date": logical.astimezone(utc).isoformat(), "airflow/data_interval_end": tick.astimezone(utc).isoformat(), "airflow/run_after": tick.astimezone(utc).isoformat()}
        if croniter is not None:                # the schedule's previous and next logical dates (the prev_ds / next_ds macros)
            tags_["airflow/prev_logical_date"] = croniter(cron, logical).get_prev(_dt.datetime).astimezone(utc).isoformat()
            tags_["airflow/next_logical_date"] = (tick if semantics == "data_interval" else croniter(cron, tick).get_next(_dt.datetime)).astimezone(utc).isoformat()
        return dg.RunRequest(tags=tags_)

    return dg.ScheduleDefinition(name=name, job=job, cron_schedule=cron, execution_timezone=tz, execution_fn=execution_fn)


def af_sensor_gate(context, task_id, check, interval, timeout, soft_fail=False):
    """A sensor task the DAG's trigger sensor checks before the run starts (airflow_gated_schedule). A run it started passes at once; a run it started after the check
    timed out fails here, as Airflow's sensor fails (AirflowSensorTimeout, no retry), or skips with soft_fail; any other run (a manual launch) polls as before."""
    tags = dict(getattr(getattr(context, "run", None), "tags", None) or {})
    failed = json.loads(tags.get("airflow/gate_failed") or "{}")
    if task_id in failed:                              # the check raised a failure (BashSensor's retry_exit_code mismatch, a dg.Failure from the callable): Airflow fails the try
        raise dg.Failure(description=f"{task_id}: the trigger sensor's check failed: {failed[task_id]}", allow_retries=False)
    if task_id in (tags.get("airflow/gate_timed_out") or "").split(","):
        if soft_fail:
            return af_skip(context, False)
        raise dg.Failure(description=f"Sensor has timed out: the trigger sensor checked {task_id} until its timeout ({timeout} s after the tick) and it was never met", allow_retries=False)
    if tags.get("airflow/gates_met") == "1":           # met when the run was requested: the one check here returns at once, with the sensor's XCom value (PokeReturnValue)
        context.log.info(f"{task_id}: met before the run started (checked by the trigger sensor); checking once more for its value")
    return af_poke(context, check, interval, timeout, soft_fail)


class _SensorRunView:
    """Enough of a Dagster run context for af_context, inside a sensor evaluation: the would-be run's tags, the instance, the log, the resources."""
    def __init__(self, sctx, tags):
        import types
        self.run = types.SimpleNamespace(tags=tags, run_id="trigger-sensor", job_name=None)
        self.instance = getattr(sctx, "instance", None)
        self.log = getattr(sctx, "log", None)
        self.resources = getattr(sctx, "resources", None)
        self.retry_number = 0
        self.has_partition_key = False


def _af_gate_met(sctx, dag_id, gate, params, fn, tags):
    """One gate check inside a sensor evaluation: True / False, or the failure message when the check fails the way Airflow fails the sensor try (dg.Failure:
    BashSensor's unexpected exit code, AirflowFailException in a callable). Any other error is logged and the check is repeated at the next evaluation."""
    try:
        ctx = af_context(_SensorRunView(sctx, tags), dag_id, gate, params, {})
        r = fn(sctx, ctx)
        return bool(getattr(r, "is_done", r))
    except dg.Failure as e:
        return str(e.description or e)[:500]
    except Exception as e:                           # noqa: BLE001
        sctx.log.warning(f"{gate}: the check raised {type(e).__name__}: {e}")
        return False


def airflow_arrival_sensor(name, job, dag_id, params, gates, resource_keys=()):
    """An unscheduled DAG whose roots are sensors, run on arrival (Databricks flowx's file_arrival / table_update trigger): each evaluation checks every gate with a
    manual-run context (logical date = now) and requests a run when all become met, i.e. on the change from not met to met (the cursor keeps the last state), so a file
    that stays in place starts one run, not one per evaluation. Created STOPPED: in Airflow the DAG ran only when someone triggered it."""
    import json
    interval = max(30, int(min(g[1] for g in gates.values())))

    @dg.sensor(name=name, job=job, minimum_interval_seconds=interval, required_resource_keys=set(resource_keys), default_status=dg.DefaultSensorStatus.STOPPED)
    def arrival(context):
        states = {g: _af_gate_met(context, dag_id, g, params, fn, {}) for g, (fn, _i, _t, _s) in gates.items()}
        failed = {g: v for g, v in states.items() if isinstance(v, str)}
        now_met = not failed and all(states.values())
        was_met = (json.loads(context.cursor) if context.cursor else {}).get("met", False)
        context.update_cursor(json.dumps({"met": now_met}))
        if failed:
            return dg.SkipReason("; ".join(f"{g}: {m}" for g, m in failed.items()))
        if now_met and not was_met:
            at = _dt.datetime.now(_dt.timezone.utc).isoformat()
            return dg.RunRequest(run_key=f"arrival:{at}", tags={"airflow/gates_met": "1", "airflow/arrival": at})
        return dg.SkipReason("met, and a run was already requested for this arrival" if now_met else "waiting for " + ", ".join(g for g, v in states.items() if not v))

    return arrival


def airflow_split_sensor(name, job, first_job, dag_id, params, gates, resource_keys=()):
    """--sensor-triggers split: the second half of a DAG whose sensors come after other tasks. For each successful run of `first_job` (since the sensor was first evaluated),
    check every gate with that run's Airflow dates and request the second job (run key = the first run's id, its airflow/* tags copied) once all are met. A gate still unmet
    when its timeout has passed since the first run ended: the run is requested with `airflow/gate_timed_out`, so that sensor step fails (soft_fail: no run)."""
    import json
    utc = _dt.timezone.utc
    interval = max(30, int(min(g[1] for g in gates.values())))

    @dg.sensor(name=name, job=job, minimum_interval_seconds=interval, required_resource_keys=set(resource_keys), default_status=dg.DefaultSensorStatus.RUNNING)
    def continue_(context):
        now = _dt.datetime.now(utc)
        cur = json.loads(context.cursor) if context.cursor else {}
        pending = dict(cur.get("pending", {}))
        since = cur.get("since", now.timestamp())
        recs = context.instance.get_run_records(dg.RunsFilter(job_name=first_job, statuses=[dg.DagsterRunStatus.SUCCESS], updated_after=_dt.datetime.fromtimestamp(since, utc)),
                                                limit=200, ascending=True)
        for r in recs:
            run = r.dagster_run
            if run.run_id not in pending and run.run_id not in cur.get("done", []):
                pending[run.run_id] = {"tags": {k: v for k, v in (run.tags or {}).items() if k.startswith("airflow/") and not k.startswith("airflow/gate")},
                                       "end": r.end_time or r.update_timestamp.timestamp()}
            since = max(since, r.update_timestamp.timestamp())
        requests, waiting, done = [], [], list(cur.get("done", []))[-500:]
        for run_id, p in list(pending.items()):
            tags = p["tags"]
            states = {g: _af_gate_met(context, dag_id, g, params, fn, tags) for g, (fn, _i, _t, _s) in gates.items()}
            failed = {g: v for g, v in states.items() if isinstance(v, str)}
            unmet = [g for g, v in states.items() if not v]
            base = {**tags, "airflow/continues_run": run_id}
            if failed:
                requests.append(dg.RunRequest(run_key=run_id, tags={**base, "airflow/gate_failed": json.dumps(failed)}))
            elif not unmet:
                requests.append(dg.RunRequest(run_key=run_id, tags={**base, "airflow/gates_met": "1"}))
            else:
                late = [g for g in unmet if now.timestamp() - p["end"] > gates[g][2]]
                if late and all(gates[g][3] for g in late):
                    context.log.info(f"{run_id}: {', '.join(late)} timed out with soft_fail: the rest of the DAG is skipped")
                elif late:
                    requests.append(dg.RunRequest(run_key=run_id, tags={**base, "airflow/gate_timed_out": ",".join(late)}))
                else:
                    waiting.append(f"{run_id}: waiting for {', '.join(unmet)}")
                    continue
            pending.pop(run_id)
            done.append(run_id)
        context.update_cursor(json.dumps({"since": since, "pending": pending, "done": done}))
        return requests or dg.SkipReason("; ".join(waiting) or "no finished run of " + first_job + " to continue")

    return continue_


def airflow_gated_schedule(name, job, cron, tz, semantics, dag_id, params, gates, resource_keys=()):
    """A cron schedule whose runs wait for the DAG's root sensors without holding a worker: a Dagster sensor that, for each tick since the last evaluation, checks every gate with
    the tick's Airflow context (logical date as airflow_schedule sets it) and requests the run (run key = the tick) once all are met. A gate still unmet when its own timeout has passed
    since the tick: the run is requested with `airflow/gate_timed_out`, so that gate's step fails as Airflow's sensor does (soft_fail: skipped). The first evaluation starts
    from the latest tick (no backfill), as a schedule does. gates: {task_id: (check(context, ctx), poke_interval, timeout, soft_fail)}."""
    import json
    import zoneinfo
    from croniter import croniter
    utc = _dt.timezone.utc

    def tags_for(tick):
        logical = croniter(cron, tick).get_prev(_dt.datetime) if semantics == "data_interval" else tick
        return {"airflow/logical_date": logical.astimezone(utc).isoformat(), "airflow/data_interval_end": tick.astimezone(utc).isoformat(), "airflow/run_after": tick.astimezone(utc).isoformat(),
                "airflow/prev_logical_date": croniter(cron, logical).get_prev(_dt.datetime).astimezone(utc).isoformat(),
                "airflow/next_logical_date": (tick if semantics == "data_interval" else croniter(cron, tick).get_next(_dt.datetime)).astimezone(utc).isoformat()}

    def met(sctx, gate, fn, tags):
        return _af_gate_met(sctx, dag_id, gate, params, fn, tags)

    interval = max(30, int(min(g[1] for g in gates.values())))

    @dg.sensor(name=name, job=job, minimum_interval_seconds=interval, required_resource_keys=set(resource_keys))
    def gated(context):
        now = _dt.datetime.now(zoneinfo.ZoneInfo(tz))
        cur = json.loads(context.cursor) if context.cursor else {}
        pending, last = list(cur.get("pending", [])), cur.get("last_tick")
        if last is None:
            last = croniter(cron, now).get_prev(_dt.datetime).isoformat()
            pending.append(last)
        else:
            it = croniter(cron, _dt.datetime.fromisoformat(last))
            while (nxt := it.get_next(_dt.datetime)) <= now:
                pending.append(nxt.isoformat())
                last = nxt.isoformat()
        requests, keep, waiting = [], [], []
        for tick_s in pending:
            tick = _dt.datetime.fromisoformat(tick_s)
            tags = tags_for(tick)
            states = {g: met(context, g, fn, tags) for g, (fn, _i, _t, _s) in gates.items()}
            failed = {g: v for g, v in states.items() if isinstance(v, str)}
            if failed:
                requests.append(dg.RunRequest(run_key=tick_s, tags={**tags, "airflow/gate_failed": json.dumps(failed)}))
                continue
            unmet = [g for g, v in states.items() if not v]
            if not unmet:
                requests.append(dg.RunRequest(run_key=tick_s, tags={**tags, "airflow/gates_met": "1"}))
                continue
            late = [g for g in unmet if (now - tick).total_seconds() > gates[g][2]]
            if late and all(gates[g][3] for g in late):
                context.log.info(f"{tick_s}: {', '.join(late)} timed out with soft_fail: the run is skipped")
            elif late:
                requests.append(dg.RunRequest(run_key=tick_s, tags={**tags, "airflow/gate_timed_out": ",".join(late)}))
            else:
                keep.append(tick_s)
                waiting.append(f"{tick_s}: waiting for {', '.join(unmet)}")
        context.update_cursor(json.dumps({"last_tick": last, "pending": keep}))
        return requests or dg.SkipReason("; ".join(waiting) or "no tick is due")

    return gated


def copy_into_sql(*, table, stage, file_format, schema=None, prefix=None, files=None, pattern=None, copy_options=None, validation_mode=None):
    """The COPY INTO statement exactly as Airflow's CopyFromExternalStageToSnowflakeOperator builds it."""
    enclose = lambda p: "'" + p.replace("'", "''") + "'"
    into = f"{schema}.{table}" if schema else table
    return f"""
        COPY INTO {into}
             FROM  @{stage}/{prefix or ""}
        {"FILES=(" + ",".join(map(enclose, files)) + ")" if files else ""}
        {"PATTERN=" + enclose(pattern) if pattern else ""}
        FILE_FORMAT={file_format}
        {copy_options or ""}
        {validation_mode or ""}
        """


def snowflake_run(context, conn_id, overrides, statements, split=False):
    """Run SQL on the Snowflake connection `conn_id` (a SnowflakeResource attaches a SnowflakeConnection).

    The operator's warehouse/database/role/schema override the connection's: they become USE statements for the session.
    """
    import io

    use = [f"USE {k.upper()} {overrides[k]}" for k in ("role", "warehouse", "database") if overrides.get(k)]
    if overrides.get("schema"):
        use.append(f"USE SCHEMA {overrides['schema']}")
    stmts: list[str] = []
    for text in statements:
        if split:
            from snowflake.connector.util_text import split_statements
            stmts += [s for s, _ in split_statements(io.StringIO(text)) if s.strip()]
        else:
            stmts.append(text)
    with getattr(context.resources, conn_id).get_connection() as conn:
        cur = conn.cursor()
        for stmt in [*use, *stmts]:
            cur.execute(stmt)


class S3Hook:
    """Compatibility shim for the commonly used part of Airflow's S3Hook, so callables that use it can be copied unchanged.

    Calls boto the way the Airflow hook does. It uses the default AWS credential chain; the connection id is recorded only
    (a callable constructs the hook itself, so it cannot reach a Dagster resource). Anything not mirrored raises
    NotImplementedError instead of behaving differently.
    """

    def __init__(self, aws_conn_id: Optional[str] = "aws_default", **kwargs: Any) -> None:
        if kwargs:
            raise NotImplementedError(f"S3Hook arguments not mirrored: {sorted(kwargs)}")
        self.aws_conn_id = aws_conn_id
        self._client: Any = None

    def get_conn(self) -> Any:
        if self._client is None:
            from dagster_aws.s3 import S3Resource
            self._client = S3Resource().get_client()
        return self._client

    @staticmethod
    def _unsupported(**flags: Any) -> None:
        bad = [k for k, v in flags.items() if v]
        if bad:
            raise NotImplementedError(f"S3Hook option(s) not mirrored: {bad}")

    def check_for_key(self, key: str, bucket_name: Optional[str] = None) -> bool:
        bucket_name, key = s3_bucket_key(bucket_name, key)
        return _s3_head(self.get_conn(), bucket_name, key)

    def load_file(self, filename: Any, key: str, bucket_name: Optional[str] = None, replace: bool = False,
                  encrypt: bool = False, gzip: bool = False, acl_policy: Optional[str] = None) -> None:
        self._unsupported(encrypt=encrypt, gzip=gzip, acl_policy=acl_policy)
        s3_upload_file(self.get_conn(), str(filename), *s3_bucket_key(bucket_name, key), replace)

    def load_bytes(self, bytes_data: bytes, key: str, bucket_name: Optional[str] = None, replace: bool = False,
                   encrypt: bool = False, acl_policy: Optional[str] = None) -> None:
        import io
        self._unsupported(encrypt=encrypt, acl_policy=acl_policy)
        bucket_name, key = s3_bucket_key(bucket_name, key)
        if not replace and _s3_head(self.get_conn(), bucket_name, key):
            raise ValueError(f"The key {key} already exists.")
        self.get_conn().upload_fileobj(io.BytesIO(bytes_data), bucket_name, key, ExtraArgs={}, Config=_transfer_config())

    def load_string(self, string_data: str, key: str, bucket_name: Optional[str] = None, replace: bool = False,
                    encrypt: bool = False, encoding: Optional[str] = None, acl_policy: Optional[str] = None,
                    compression: Optional[str] = None) -> None:
        self._unsupported(compression=compression)
        self.load_bytes(string_data.encode(encoding or "utf-8"), key, bucket_name, replace, encrypt, acl_policy)

    def read_key(self, key: str, bucket_name: Optional[str] = None) -> str:
        raise NotImplementedError("S3Hook.read_key uses boto's resource API and is not mirrored")

    def list_keys(self, bucket_name: Optional[str] = None, prefix: str = "", delimiter: str = "", **kwargs: Any) -> list[str]:
        self._unsupported(**kwargs)
        return s3_list_keys(self.get_conn(), bucket_name, prefix, delimiter or None)

    def delete_objects(self, bucket: str, keys: Any) -> None:
        s3_delete_keys(self.get_conn(), bucket, keys)

    def copy_object(self, source_bucket_key: str, dest_bucket_key: str, source_bucket_name: Optional[str] = None,
                    dest_bucket_name: Optional[str] = None, **kwargs: Any) -> Any:
        self._unsupported(**kwargs)
        return s3_copy_object(self.get_conn(), source_bucket_key, dest_bucket_key, source_bucket_name, dest_bucket_name)


def s3_bucket_key(bucket: Optional[str], key: str) -> tuple[str, str]:
    """S3Hook.get_s3_bucket_key: a full s3:// url may carry the bucket."""
    if bucket is None:
        if not key.startswith("s3://"):
            raise ValueError(f"bucket name missing for key {key!r}")
        rest = key[len("s3://"):]
        b, _, k = rest.partition("/")
        return b, k
    return bucket, key


def s3_list_keys(client: Any, bucket: str, prefix: Optional[str] = None, delimiter: Optional[str] = None) -> list[str]:
    """S3Hook.list_keys without wildcard or date filters: the same paginate call, returning the keys."""
    params = {"Bucket": bucket, "Prefix": prefix or "", "Delimiter": delimiter or "",
              "PaginationConfig": {"PageSize": None, "MaxItems": None}, "StartAfter": ""}
    keys: list[str] = []
    for page in client.get_paginator("list_objects_v2").paginate(**params):
        keys += [o["Key"] for o in page.get("Contents", [])]
    return keys


def _s3_head(client: Any, bucket: str, key: str) -> bool:
    """S3Hook.head_object: True if present, False on HTTP 404, otherwise raise."""
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except client.exceptions.ClientError as e:
        if e.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
            return False
        raise


def _transfer_config() -> Any:
    from boto3.s3.transfer import TransferConfig
    return TransferConfig()


def s3_copy_object(client: Any, source_key: str, dest_key: str, source_bucket: Optional[str] = None,
                   dest_bucket: Optional[str] = None) -> Any:
    """S3Hook.copy_object with the operator defaults (ACL private)."""
    dbucket, dkey = s3_bucket_key(dest_bucket, dest_key)
    sbucket, skey = s3_bucket_key(source_bucket, source_key)
    return client.copy_object(Bucket=dbucket, Key=dkey, CopySource={"Bucket": sbucket, "Key": skey, "VersionId": None}, ACL="private")


def s3_delete_keys(client: Any, bucket: str, keys: Any) -> None:
    """S3DeleteObjectsOperator with explicit keys: delete in chunks of 1000, raise on any error."""
    keys = [keys] if isinstance(keys, str) else list(keys or [])
    for i in range(0, len(keys), 1000):
        resp = client.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]]})
        if "Errors" in resp:
            raise dg.Failure(description=f"errors deleting: {[e['Key'] for e in resp['Errors']]}")


def s3_create_object(client: Any, bucket: Any, key: str, data: Any, replace: bool, encoding: Any = None) -> None:
    """S3CreateObjectOperator without compression/encrypt/acl: S3Hook.load_string for text, load_bytes for bytes."""
    b, k = s3_bucket_key(bucket, key)
    if not replace and _s3_head(client, b, k):
        raise ValueError(f"The key {k} already exists.")
    body = data.encode(encoding or "utf-8") if isinstance(data, str) else data
    client.put_object(Bucket=b, Key=k, Body=body)


def s3_upload_file(client: Any, filename: str, bucket: str, key: str, replace: bool) -> None:
    """LocalFilesystemToS3Operator without gzip/encrypt/acl (S3Hook.load_file)."""
    b, k = s3_bucket_key(bucket, key)
    if not replace and _s3_head(client, b, k):
        raise ValueError(f"The key {k} already exists.")
    client.upload_file(str(filename), b, k, ExtraArgs={}, Config=_transfer_config())
'''


ITEM_SRC = '''
def item_key(item):
    """Partition key for one mapped item: a short string is used as it is, a small value is its JSON, anything longer a digest."""
    if isinstance(item, str) and len(item) <= 120 and not item.startswith(("json:", "sha1:")):
        return item
    text = json.dumps(item, sort_keys=True, default=str)
    if len(text) <= 120:
        return "json:" + text
    import hashlib
    return "sha1:" + hashlib.sha1(text.encode()).hexdigest()


def decode_item(key, items):
    """The item a partition key stands for, found again in the list the producer returned."""
    for item in items:
        if item_key(item) == key:
            return item
    raise dg.Failure(description=f"partition {key!r} is not among the items the producer returned (it may have run again with a different list)")


def item_keys(items):
    if not isinstance(items, (list, tuple)):
        raise dg.Failure(description=f"expected a list of items to map over, got {type(items).__name__}")
    return list(dict.fromkeys(item_key(i) for i in items))          # identical items collapse into one partition


def fan_out(context, asset_event, partitions_name):
    """After the producer ran: register each item as a dynamic partition and request one run per item."""
    meta = asset_event.dagster_event.event_specific_data.materialization.metadata.get("airflow/map_keys")
    keys = list(meta.value) if meta is not None else []
    if not keys:
        return dg.SkipReason("the producer returned no items")
    existing = set(context.instance.get_dynamic_partitions(partitions_name))
    new = [k for k in keys if k not in existing]
    if new:
        context.instance.add_dynamic_partitions(partitions_name, new)
    return [dg.RunRequest(run_key=f"{asset_event.run_id}:{k}", partition_key=k) for k in keys]
'''
GATE_SRC = '''
class Skipped:
    """A task Airflow would have skipped. `hard` skips everything downstream whatever its trigger rule (a short-circuit's default)."""

    def __init__(self, hard=False):
        self.hard = hard

    def __repr__(self):
        return "Skipped"


class PartialSkip(list):
    """The collected values of a mapped task some of whose instances were skipped (the values of the others): for a downstream's trigger rule the mapped task is skipped, the value is still the plain list."""


def af_collect(context, items):
    items = list(items)
    if not items:
        return af_skip(context, False)                   # Airflow skips a mapped task that expands to nothing
    if any(isinstance(i, Skipped) for i in items):
        context.add_output_metadata({"airflow/skipped_instances": sum(isinstance(i, Skipped) for i in items)})
        return PartialSkip(i for i in items if not isinstance(i, Skipped))
    return items


class Failed:
    """A task that failed (after its retries). The run is failed at the end; steps whose trigger rule allows it still run."""

    def __init__(self, error=""):
        self.error = error

    def __repr__(self):
        return f"Failed({self.error})"


class UpstreamFailed:
    """A task that did not run because an upstream task failed (Airflow's `upstream_failed`)."""

    def __repr__(self):
        return "UpstreamFailed"


class _Branch:
    """What a branch task chose: the task ids (or task group ids) to follow. The value IS what the callable returned (a str or a list), so the asset's value, metadata and the IO manager see exactly Airflow's XCom."""

    @property
    def selected(self):
        return [str(self)] if isinstance(self, str) else list(self)

    def selects(self, task_id):
        return any(task_id == s or task_id.startswith(s + ".") for s in self.selected)


class _BranchStr(_Branch, str):
    pass


class _BranchList(_Branch, list):
    pass


def BranchResult(selected):
    """Wrap a branch callable's return value (a task id, a list of ids, or None for 'follow nothing') in a value that also carries the choice."""
    return _BranchStr(selected) if isinstance(selected, str) else _BranchList([] if selected is None else selected)


import enum


class WeekDay(enum.IntEnum):
    """Airflow's WeekDay: Monday is 1 ... Sunday is 7."""
    MONDAY = 1
    TUESDAY = 2
    WEDNESDAY = 3
    THURSDAY = 4
    FRIDAY = 5
    SATURDAY = 6
    SUNDAY = 7

    @classmethod
    def get_weekday_number(cls, date_time):
        return date_time.isoweekday()


class AirflowException(Exception):
    """Stands in for Airflow's exception so converted callables that raise it need no Airflow import."""


class AirflowTaskTimeout(AirflowException):
    """Raised in a task that ran past its `execution_timeout` (Airflow's exception of the same name): the attempt fails and the retry policy applies."""


class AirflowSkipException(AirflowException):
    """Raised by a task to skip itself: in the graph form the step becomes a skipped step."""


class AirflowFailException(AirflowException, dg.Failure):
    """Raised by a task to fail without retrying (Airflow: `handle_failure(force_fail=True)`). It is a dg.Failure with allow_retries=False, so Dagster's RetryPolicy (asset form, ops, mapped and branch
    steps alike) lets it fail at once, whichever code raised it."""
    def __init__(self, *args):
        dg.Failure.__init__(self, description=(str(args[0]) if args else None), allow_retries=False)
        self.args = args


class AirflowSensorTimeout(AirflowFailException):
    """A sensor ran out its timeout: Airflow force-fails the task (no retry), as for AirflowFailException."""


def af_no_retry(e):
    """True when a failure must not be retried: Airflow's AirflowFailException and AirflowSensorTimeout (force_fail, both dg.Failure with allow_retries=False here) and a plain dg.Failure raised with
    allow_retries=False (the graph form decides retries itself, so it reads this)."""
    return isinstance(e, AirflowFailException) or (isinstance(e, dg.Failure) and not e.allow_retries)


class AirflowNotFoundException(AirflowException):
    """Raised for a connection (or variable) that is not defined, as Airflow does."""


class BashOperator:
    """A BashOperator built and executed inside a task callable (`BashOperator(task_id=..., bash_command=...).execute(context)`): runs the command with `bash -c` as the operator does.
    Called directly the command is NOT rendered as a template (Airflow renders only when the scheduler runs the task), so none is here. A non-zero exit raises AirflowException
    (an exit code in `skip_on_exit_code` raises AirflowSkipException); the return value is the last stdout line."""

    def __init__(self, *, bash_command, task_id=None, env=None, append_env=False, output_encoding="utf-8", skip_on_exit_code=99, cwd=None, **kwargs):
        self.task_id, self.bash_command, self.env, self.append_env, self.cwd = task_id, bash_command, env, append_env, cwd
        self.skip_on_exit_code = skip_on_exit_code
        self.output_encoding = output_encoding

    def execute(self, context=None):
        full_env = {**os.environ, **{k: str(v) for k, v in self.env.items()}} if self.env and self.append_env else ({k: str(v) for k, v in self.env.items()} if self.env else dict(os.environ))
        logging.getLogger(__name__).info("$ %s", self.bash_command)
        proc = subprocess.run(["bash", "-c", self.bash_command], capture_output=True, env=full_env, cwd=self.cwd)
        out = proc.stdout.decode(self.output_encoding, "replace")
        skip = [self.skip_on_exit_code] if isinstance(self.skip_on_exit_code, int) else list(self.skip_on_exit_code or [])
        if proc.returncode in skip:
            raise AirflowSkipException(f"Bash command returned exit code {proc.returncode}. Skipping.")
        if proc.returncode != 0:
            raise AirflowException(f"Bash command failed. The command returned a non-zero exit code {proc.returncode}.")
        lines = out.splitlines()
        return lines[-1].rstrip() if lines else None


def _conn_env_name(conn_id):
    return "AIRFLOW_CONN_" + str(conn_id).upper()


class Connection:
    """Airflow connections from the environment (AIRFLOW_CONN_<CONN_ID>, a URI or Airflow's JSON form), which is what Airflow's own environment backend reads.
    Loud when the variable is missing: nothing is guessed. Dagster's native form is a ConfigurableResource or EnvVar; this keeps `Connection.get(...)` and
    `BaseHook.get_connection(...)` calls working unchanged while you move the secrets there."""

    conn_id = _AfColumn()
    conn_type = _AfColumn()

    def __init__(self, conn_id=None, conn_type=None, host=None, login=None, password=None, schema=None, port=None, extra=None, uri=None, description=None):
        self.conn_id, self.conn_type, self.host, self.login, self.password, self.schema, self.port = conn_id, conn_type, host, login, password, schema, port
        self.description = description
        self.extra = json.dumps(extra) if isinstance(extra, dict) else extra
        if uri:
            self._from_uri(uri)

    def _from_uri(self, uri):
        from urllib.parse import unquote, urlsplit, parse_qsl
        parts = urlsplit(uri if "://" in uri else "//" + uri)
        self.conn_type = (parts.scheme or "").replace("-", "_") or self.conn_type
        if self.conn_type == "postgresql":
            self.conn_type = "postgres"
        self.host = unquote(parts.hostname) if parts.hostname else ""        # Airflow gives "" (not None) for a URI with no host, e.g. sqlite:///path
        self.login = unquote(parts.username) if parts.username else None
        self.password = unquote(parts.password) if parts.password else None
        self.port = parts.port
        self.schema = unquote(parts.path[1:]) if parts.path else None
        if parts.query:
            q = dict(parse_qsl(parts.query, keep_blank_values=True))
            self.extra = q["__extra__"] if list(q) == ["__extra__"] else json.dumps(q)

    @classmethod
    def from_json(cls, value, conn_id=None):
        d = json.loads(value)
        d.pop("conn_id", None)
        if "conn_type" not in d:
            raise AirflowException(f"The connection JSON for {conn_id} has no conn_type")
        return cls(conn_id=conn_id, **d)

    @classmethod
    def get(cls, conn_id):
        raw = _secrets_backend_value("get_conn_value", conn_id)
        if raw is None:
            raw = os.environ.get(_conn_env_name(conn_id))
        if raw is None:
            raise AirflowNotFoundException(
                f"The conn_id `{conn_id}` isn't defined: set the environment variable {_conn_env_name(conn_id)} (a URI or JSON, as Airflow's environment backend reads it), "
                "or move the call to a Dagster ConfigurableResource")
        return cls.from_json(raw, conn_id) if raw.lstrip().startswith("{") else cls(conn_id=conn_id, uri=raw)

    get_connection_from_secrets = get

    @property
    def extra_dejson(self):
        return json.loads(self.extra) if self.extra else {}

    def get_uri(self):
        from urllib.parse import quote
        auth = (quote(self.login or "", safe="") + (":" + quote(self.password or "", safe="") if self.password else "") + "@") if self.login else ""
        host = (self.host or "") + (f":{self.port}" if self.port else "")
        return f"{(self.conn_type or '').replace('_', '-')}://{auth}{host}" + (f"/{self.schema}" if self.schema else "") + (f"?__extra__={quote(self.extra, safe='')}" if self.extra else "")

    def __repr__(self):
        return f"Connection(conn_id={self.conn_id!r}, conn_type={self.conn_type!r}, host={self.host!r})"        # never prints the password


_SM_CLIENT_KEYS = ("region_name", "profile_name", "endpoint_url", "verify", "use_ssl", "aws_access_key_id", "aws_secret_access_key", "aws_session_token")


class SecretsManagerBackend:
    """Airflow's amazon `SecretsManagerBackend` on dagster-aws: `client` is the boto3 Secrets Manager client of `dagster_aws.secretsmanager.SecretsManagerResource`, and `get_variable` / `get_conn_value` /
    `get_config` / `get_connection` build the secret's path (`<prefix><sep><id>`) and read it through that client, with the provider's own rules (the lookup pattern, a missing or invalid secret is None, a JSON
    connection secret gets its keys standardised). Client settings the resource has no field for (`role_arn`, `config_kwargs`, `api_version`, ...) raise instead of being dropped."""

    def __init__(self, connections_prefix="airflow/connections", connections_lookup_pattern=None, variables_prefix="airflow/variables", variables_lookup_pattern=None,
                 config_prefix="airflow/config", config_lookup_pattern=None, sep="/", extra_conn_words=None, **kwargs):
        self.connections_prefix = connections_prefix.rstrip(sep) if connections_prefix else connections_prefix
        self.variables_prefix = variables_prefix.rstrip(sep) if variables_prefix else variables_prefix
        self.config_prefix = config_prefix.rstrip(sep) if config_prefix else config_prefix
        self.connections_lookup_pattern, self.variables_lookup_pattern, self.config_lookup_pattern = connections_lookup_pattern, variables_lookup_pattern, config_lookup_pattern
        self.sep = sep
        self.are_secret_values_urlencoded = False
        self.extra_conn_words = extra_conn_words or {}
        self.profile_name = kwargs.get("profile_name", None)
        self.api_version = kwargs.pop("api_version", None)
        self.use_ssl = kwargs.pop("use_ssl", None)
        self.kwargs = kwargs
        self._client = None

    @staticmethod
    def build_path(path_prefix, secret_id, sep="/"):
        return f"{path_prefix}{sep}{secret_id}"

    @property
    def client(self):
        if self._client is None:
            if self.api_version is not None:
                raise NotImplementedError("SecretsManagerBackend(api_version=...) has no counterpart on dagster-aws's SecretsManagerResource")
            extra = {k: v for k, v in self.kwargs.items() if v is not None}
            bad = sorted(set(extra) - set(_SM_CLIENT_KEYS))
            if bad:
                raise NotImplementedError(f"SecretsManagerBackend client settings {bad} are not mirrored (supported: {list(_SM_CLIENT_KEYS)})")
            from dagster_aws.secretsmanager import SecretsManagerResource
            if self.use_ssl is not None:
                extra["use_ssl"] = self.use_ssl
            self._client = SecretsManagerResource(**extra).get_client()
        return self._client

    def _standardize_secret_keys(self, secret):
        words = {"login": ["login", "user", "username", "user_name"], "password": ["password", "pass", "key"], "host": ["host", "remote_host", "server"], "port": ["port"],
                 "schema": ["database", "schema"], "conn_type": ["conn_type", "conn_id", "connection_type", "engine"], "extra": ["extra"]}
        for field, more in self.extra_conn_words.items():
            words["login" if field == "user" else field].extend(more)
        return {field: next((v for k, v in secret.items() if k in ws), None) for field, ws in words.items()}

    def _get_secret(self, path_prefix, secret_id, lookup_pattern):
        import re as _re
        if lookup_pattern and not _re.match(lookup_pattern, secret_id, _re.IGNORECASE):
            return None
        path = self.build_path(path_prefix, secret_id, self.sep) if path_prefix else secret_id
        try:
            return self.client.get_secret_value(SecretId=path).get("SecretString")
        except self.client.exceptions.ResourceNotFoundException:
            return None
        except self.client.exceptions.InvalidParameterException:
            return None

    def get_conn_value(self, conn_id):
        if self.connections_prefix is None:
            return None
        secret = self._get_secret(self.connections_prefix, conn_id, self.connections_lookup_pattern)
        if secret is not None and secret.strip().startswith("{"):
            return json.dumps(self._standardize_secret_keys(json.loads(secret)))
        return secret

    get_conn_uri = get_conn_value

    def get_variable(self, key):
        return None if self.variables_prefix is None else self._get_secret(self.variables_prefix, key, self.variables_lookup_pattern)

    def get_config(self, key):
        return None if self.config_prefix is None else self._get_secret(self.config_prefix, key, self.config_lookup_pattern)

    def get_connection(self, conn_id):
        value = self.get_conn_value(conn_id)
        if not value:
            return None
        return Connection.from_json(value, conn_id) if value.startswith("{") else Connection(conn_id=conn_id, uri=value)


_AF_SECRETS = {}


def _secrets_backend_value(method, key):
    """The value Airflow's configured secrets backend serves for a Variable or Connection, or None. Honoured: AIRFLOW__SECRETS__BACKEND naming the amazon SecretsManagerBackend, with its
    AIRFLOW__SECRETS__BACKEND_KWARGS (JSON); no other backend is mirrored (it is ignored, as before), and a backend set in airflow.cfg is not read."""
    spec = os.environ.get("AIRFLOW__SECRETS__BACKEND") or ""
    if not spec.endswith("SecretsManagerBackend"):
        return None
    raw = os.environ.get("AIRFLOW__SECRETS__BACKEND_KWARGS") or "{}"
    if _AF_SECRETS.get("key") != (spec, raw):
        _AF_SECRETS.update(key=(spec, raw), backend=SecretsManagerBackend(**json.loads(raw)))
    return getattr(_AF_SECRETS["backend"], method)(key)


class _ConnNamespace:
    """`context["conn"].my_conn_id` / `conn.get("my_conn_id")`: the Connection from the environment (loud when its variable is not set)."""

    def __getattr__(self, conn_id):
        if conn_id.startswith("__"):
            raise AttributeError(conn_id)
        return Connection.get(conn_id)

    def get(self, conn_id, default_conn=None):
        try:
            return Connection.get(conn_id)
        except AirflowNotFoundException:
            return default_conn


class BaseHook:
    """`BaseHook.get_connection(conn_id)` from the environment (see Connection). A provider hook subclass is not mirrored: its methods raise instead of guessing."""

    @classmethod
    def get_connection(cls, conn_id):
        return Connection.get(conn_id)


class _AfNotMirrored(NotImplementedError, AttributeError):
    """Raised for a session / settings call the runtime does not serve. It is also an AttributeError, so `getattr(obj, "name", None)` over a module's star-imported names (a reconstructor scanning for jobs) is a plain miss."""


_SESSION_MODELS = {}


class _AfQuery:
    """`session.query(Variable)` / `session.query(Connection)` on the environment: the rows are what Variable.get / Connection.get return. Supported: filter / filter_by with `==` and `in_` on the key
    column (and `==` on the others), first, one, one_or_none, all, count. A query with no key criterion (it would have to list the whole table) and every other method raises NotImplementedError."""

    def __init__(self, model):
        self.model, self.criteria = model, []

    def filter(self, *criteria):
        self.criteria += list(criteria)
        return self

    def filter_by(self, **kw):
        self.criteria += [_AfCrit(k, "eq", v) for k, v in kw.items()]
        return self

    def _rows(self):
        key = "key" if self.model is Variable else "conn_id"
        ids, rest = None, []
        for c in self.criteria:
            if not isinstance(c, _AfCrit):
                raise NotImplementedError(f"session.query({self.model.__name__}).filter(...) takes `Model.column == value` or `.in_([...])` only (got {c!r})")
            if c.col == key:
                these = [c.val] if c.op == "eq" else c.val
                ids = these if ids is None else [i for i in ids if i in these]
            else:
                rest.append(c)
        if ids is None:
            raise NotImplementedError(f"session.query({self.model.__name__}) without a {key} criterion would list every {self.model.__name__} of the Airflow metadata database: there is no table here, "
                                      f"only the environment (AIRFLOW_{'VAR' if self.model is Variable else 'CONN'}_<ID>); name the {key} values the code needs")
        rows = []
        for i in ids:
            if self.model is Variable:
                v = Variable.get(i, default_var=None)
                row = None if v is None else Variable(key=i, val=v if isinstance(v, str) else json.dumps(v))
            else:
                try:
                    row = Connection.get(i)
                except AirflowNotFoundException:
                    row = None
            if row is not None and all((getattr(row, c.col, None) == c.val) if c.op == "eq" else (getattr(row, c.col, None) in c.val) for c in rest):
                rows.append(row)
        return rows

    def all(self):
        return self._rows()

    def first(self):
        rows = self._rows()
        return rows[0] if rows else None

    def one_or_none(self):
        rows = self._rows()
        if len(rows) > 1:
            raise RuntimeError("Multiple rows were found when one or none was required")
        return rows[0] if rows else None

    def one(self):
        rows = self._rows()
        if len(rows) != 1:
            raise RuntimeError(f"Expected one row, found {len(rows)}")
        return rows[0]

    def count(self):
        return len(self._rows())

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise _AfNotMirrored(f"session.query({self.model.__name__}).{name}(...) is not mirrored: the runtime reads Variables and Connections from the environment, there is no metadata database session")


class _AfSession:
    """The stand-in for the SQLAlchemy session `provide_session` / `create_session` / `settings.Session()` hand out. Only `query(Variable | Connection)` reads (through the environment, see _AfQuery);
    commit, rollback, flush, close and expunge_all do nothing (nothing was written); every other call raises NotImplementedError naming it: Dagster's storage is not an Airflow metadata database."""

    def query(self, *models):
        if len(models) != 1 or models[0] not in (Variable, Connection):
            raise NotImplementedError(f"session.query({', '.join(getattr(m, '__name__', str(m)) for m in models)}): only Variable and Connection are mirrored (from the environment); "
                                      "a DagRun / TaskInstance / XCom query has a Dagster equivalent through context.instance (a DagsterInstance), not a session")
        return _AfQuery(models[0])

    def commit(self):
        return None

    rollback = flush = close = expunge_all = commit

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise _AfNotMirrored(f"session.{name}(...) is not mirrored: there is no Airflow metadata database here (only session.query(Variable | Connection) reads, from the environment)")


class _AfScopedSession(_AfSession):
    """`settings.Session`: calling it gives a session, as Airflow's scoped_session does."""

    def __call__(self):
        return _AfSession()


NEW_SESSION = None
Session = _AfScopedSession()


class _AfSettings:
    """`from airflow import settings`: `settings.Session` (a stand-in session over the environment's Variables and Connections), and `settings.engine` /
    `settings.SQL_ALCHEMY_CONN`, which Airflow builds from its own metadata database setting: here too, from AIRFLOW__DATABASE__SQL_ALCHEMY_CONN
    (or the older AIRFLOW__CORE__SQL_ALCHEMY_CONN), so code that reads or writes Airflow's tables directly reaches the same database while both run."""
    Session = Session
    _engine = None

    @staticmethod
    def _metadata_url():
        url = os.environ.get("AIRFLOW__DATABASE__SQL_ALCHEMY_CONN") or os.environ.get("AIRFLOW__CORE__SQL_ALCHEMY_CONN")
        if not url:
            raise _AfNotMirrored("airflow.settings.engine is Airflow's metadata database: set AIRFLOW__DATABASE__SQL_ALCHEMY_CONN to its SQLAlchemy URL "
                                 "(the value Airflow uses) for this code to reach it; Dagster itself has no Airflow metadata database")
        return url

    def __getattr__(self, name):
        if name.startswith("_"):                  # introspection (`inspect.getmembers` over the module, a component loader scan) asks for dunder and private names: they are plain misses
            raise AttributeError(name)
        if name == "SQL_ALCHEMY_CONN":
            return self._metadata_url()
        if name == "engine":
            if _AfSettings._engine is None:
                from sqlalchemy import create_engine
                _AfSettings._engine = create_engine(self._metadata_url())
            return _AfSettings._engine
        raise _AfNotMirrored(f"airflow.settings.{name} is not mirrored (only settings.Session, and settings.engine over AIRFLOW__DATABASE__SQL_ALCHEMY_CONN, are)")


settings = _AfSettings()


def provide_session(func):
    """`airflow.utils.session.provide_session`: the function gets a stand-in session (see _AfSession) when its caller passes none."""
    import functools as _ft
    sig = inspect.signature(func)

    @_ft.wraps(func)
    def wrapper(*args, **kwargs):
        if "session" in sig.bind_partial(*args, **kwargs).arguments and sig.bind_partial(*args, **kwargs).arguments["session"] is not None:
            return func(*args, **kwargs)
        return func(*args, **{**kwargs, "session": _AfSession()})
    return wrapper


def create_session():
    """`airflow.utils.session.create_session`: a context manager yielding the stand-in session."""
    import contextlib as _cl
    return _cl.nullcontext(_AfSession())


class SqliteHook(BaseHook):
    """Compatibility shim for the commonly used part of Airflow's SqliteHook, on Python's own `sqlite3`: the database file comes from the connection (`AIRFLOW_CONN_<ID>=sqlite:///path/to.db`). Methods:
    get_conn, get_records, get_first, run, insert_rows, get_pandas_df, get_uri. Errors are sqlite3's own, as in Airflow."""

    conn_name_attr = "sqlite_conn_id"
    default_conn_name = "sqlite_default"

    def __init__(self, sqlite_conn_id="sqlite_default", **kwargs):
        self.sqlite_conn_id = sqlite_conn_id

    def get_uri(self):
        var = "AIRFLOW_CONN_" + "".join(c if c.isalnum() or c == "_" else "_" for c in self.sqlite_conn_id).upper()
        uri = os.environ.get(var)
        if not uri:
            raise AirflowNotFoundException(f"The conn_id `{self.sqlite_conn_id}` isn't defined (set {var}=sqlite:///path/to.db)")
        return uri

    def _path(self):
        rest = self.get_uri().split("sqlite://", 1)[-1].split("?", 1)[0]
        return "/" + rest.lstrip("/") if rest.startswith("//") else rest or ":memory:"

    def get_conn(self):
        import sqlite3
        return sqlite3.connect(self._path())

    def get_records(self, sql, parameters=None):
        with self.get_conn() as conn:
            cur = conn.execute(sql, parameters or ())
            return cur.fetchall()

    def get_first(self, sql, parameters=None):
        with self.get_conn() as conn:
            return conn.execute(sql, parameters or ()).fetchone()

    def run(self, sql, autocommit=False, parameters=None, handler=None, split_statements=False, return_last=True):
        conn = self.get_conn()
        try:
            last = None
            for stmt in ([sql] if isinstance(sql, str) else list(sql)):
                cur = conn.execute(stmt, parameters or ())
                if handler is not None:
                    last = handler(cur)
            conn.commit()
            return last
        finally:
            conn.close()

    def insert_rows(self, table, rows, target_fields=None, commit_every=1000, replace=False, **kwargs):
        rows = [tuple(r) for r in rows]
        if not rows:
            return
        cols = f" ({', '.join(target_fields)})" if target_fields else ""
        stmt = f"{'REPLACE' if replace else 'INSERT'} INTO {table}{cols} VALUES ({','.join('?' * len(rows[0]))})"
        with self.get_conn() as conn:
            conn.executemany(stmt, rows)

    def get_pandas_df(self, sql, parameters=None, **kwargs):
        import pandas as pd
        with self.get_conn() as conn:
            return pd.read_sql(sql, conn, params=parameters, **kwargs)


class _FilePath(type(__import__("pathlib").Path())):
    """A local ObjectStoragePath. Airflow 2's (universal_pathlib 0.2) `rename` / `replace` read a RELATIVE target as a sibling (relative to the parent directory); Airflow 3's read it against the working directory, like pathlib."""

    @property
    def fs(self):                                            # ObjectStoragePath.fs: the fsspec filesystem (`conn.register_filesystem(path.fs)` in duckdb code)
        try:
            import fsspec
        except ImportError as e:
            raise ImportError("`.fs` on a local ObjectStoragePath needs `pip install fsspec`") from e
        return fsspec.filesystem("file")

    @property
    def protocol(self):
        return "file"

    @property
    def key(self):
        return os.path.abspath(str(self)).lstrip("/")

    def rename(self, target):
        if AF_RT_MAJOR < 3 and isinstance(target, (str, os.PathLike)) and not os.path.isabs(target):
            target = self.parent / os.path.normpath(target)
        return super().rename(target)

    def replace(self, target):
        if AF_RT_MAJOR < 3 and isinstance(target, (str, os.PathLike)) and not os.path.isabs(target):
            target = self.parent / os.path.normpath(target)
        return super().replace(target)


def ObjectStoragePath(path, conn_id=None, **storage_options):
    """Airflow's ObjectStoragePath as plain Python: pathlib.Path for file:// and bare paths; universal_pathlib's UPath for other schemes (pip install universal-pathlib plus
    the fsspec backend, e.g. s3fs). A `conn_id@bucket` netloc or conn_id= reads AIRFLOW_CONN_<ID> (key, secret, endpoint) and fails loudly if it is not set; with no
    connection the backend's default credentials apply, as in Airflow."""
    import pathlib
    from urllib.parse import urlsplit
    text = path.uri if isinstance(path, Asset) else str(path)         # Airflow 2.9+: an ObjectStoragePath built from a Dataset / Asset uses its URI
    parts = urlsplit(text)
    if not parts.scheme or parts.scheme == "file":
        # `file://include/bears` is the RELATIVE path include/bears (fsspec's local filesystem reads the host part as the first segment), resolved against the task's working directory
        return _FilePath(parts.netloc + parts.path if parts.scheme else text)
    netloc = parts.netloc
    if "@" in netloc:
        conn_id, netloc = netloc.rsplit("@", 1)
    uri = f"{parts.scheme}://{netloc}{parts.path}"
    if conn_id:
        c = Connection.get(conn_id)
        if parts.scheme in ("s3", "s3a"):
            if c.login:
                storage_options.setdefault("key", c.login)
            if c.password:
                storage_options.setdefault("secret", c.password)
            ep = c.extra_dejson.get("endpoint_url") or c.extra_dejson.get("host")
            if ep:
                storage_options.setdefault("endpoint_url", ep)
        elif c.login:
            storage_options.setdefault("username", c.login)
            if c.password:
                storage_options.setdefault("password", c.password)
    try:
        from upath import UPath
    except ImportError as e:
        raise ImportError("ObjectStoragePath for " + parts.scheme + ":// needs `pip install universal-pathlib` and the fsspec backend for the scheme (s3fs, gcsfs, adlfs)") from e
    return UPath(uri, **storage_options)


class _LazyPath:
    """A path object built on first use (`af_lazy_path`): every attribute, operator and conversion goes to the real ObjectStoragePath."""

    def __init__(self, args, kwargs):
        object.__setattr__(self, "_args", (args, kwargs))
        object.__setattr__(self, "_real", None)

    def _get(self):
        if self._real is None:
            a, k = self._args
            object.__setattr__(self, "_real", ObjectStoragePath(*a, **k))
        return self._real

    def __getattr__(self, name):
        return getattr(self._get(), name)

    def __truediv__(self, other):
        return self._get() / other

    def __rtruediv__(self, other):
        return other / self._get()

    def __fspath__(self):
        return os.fspath(self._get())

    def __str__(self):
        return str(self._get())

    def __repr__(self):
        return repr(self._get())

    def __eq__(self, other):
        return self._get() == (other._get() if isinstance(other, _LazyPath) else other)

    def __hash__(self):
        return hash(self._get())


def af_lazy_path(path, conn_id=None, **storage_options):
    return _LazyPath((path,), {"conn_id": conn_id, **storage_options})


class PokeReturnValue:
    """What a sensor callable may return: done or not, and a value to pass on."""

    def __init__(self, is_done, xcom_value=None):
        self.is_done, self.xcom_value = is_done, xcom_value

    def __bool__(self):
        return bool(self.is_done)


def _skip(context, hard):
    context.add_output_metadata({"airflow/state": "skipped"})
    return Skipped(hard)


af_skip = _skip


def _state(x):
    """An upstream value as an Airflow task state."""
    if isinstance(x, Skipped):
        return "skipped"
    if isinstance(x, Failed) or (isinstance(x, list) and any(isinstance(i, Failed) for i in x)):
        return "failed"
    if isinstance(x, UpstreamFailed) or (isinstance(x, list) and any(isinstance(i, UpstreamFailed) for i in x)):
        return "upstream_failed"
    if isinstance(x, PartialSkip):                                              # a mapped task with a skipped instance counts as skipped for its downstream's trigger rule
        return "skipped"
    return "success"


def _upstream_failed(context):
    context.add_output_metadata({"airflow/state": "upstream_failed"})
    return UpstreamFailed()


def af_gate(context, rule, inputs, task_id, setup=None, sc=None):
    """Airflow's decision for one task from its upstream states (TriggerRuleDep): None to run it, or a marker (Skipped, UpstreamFailed)."""
    if any(isinstance(x, Skipped) and x.hard for x in inputs):
        return _skip(context, True)
    for i, x in enumerate(inputs):
        if isinstance(x, _Branch) and not x.selects(task_id):
            return _skip(context, False)
        if sc and sc[i] is not None and not isinstance(x, (Skipped, Failed, UpstreamFailed)) and not x:
            return _skip(context, sc[i])      # a ShortCircuit that returned a falsy value; its value stays the plain bool Airflow records
    states = [_state(x) for x in inputs]
    n = len(states)
    if not n:
        return None
    ok, sk = states.count("success"), states.count("skipped")
    bad = states.count("failed") + states.count("upstream_failed")
    SKIP, UPF = "skip", "upf"
    if rule == "all_success":
        out = UPF if bad else (SKIP if sk else None)
    elif rule == "all_failed":
        out = SKIP if (ok or sk) else None
    elif rule == "one_success":
        out = SKIP if sk == n else (UPF if ok <= 0 else None)
    elif rule == "one_failed":
        out = None if bad else SKIP
    elif rule == "one_done":
        out = None if (states.count("failed") or ok) else SKIP
    elif rule == "none_failed":
        out = UPF if bad else None
    elif rule == "none_failed_min_one_success":
        out = UPF if bad else (SKIP if sk == n else (UPF if ok == 0 else None))
    elif rule == "none_skipped":
        out = SKIP if sk else None
    elif rule == "all_skipped":
        out = SKIP if (ok or bad) else None
    elif rule == "all_done_min_one_success":
        out = SKIP if sk else (UPF if ok == 0 else None)
    elif rule == "all_done_setup_success":                         # a teardown: skip if every setup was skipped, fail if no setup succeeded
        flags = [i for i, f in enumerate(setup or []) if f]
        if flags and sum(states[i] == "skipped" for i in flags) >= len(flags):
            out = SKIP
        elif flags and not any(states[i] == "success" for i in flags):
            out = UPF
        else:
            out = None
    else:                                                          # all_done, always
        out = None
    if out == SKIP:
        return _skip(context, False)
    if out == UPF:
        return _upstream_failed(context)
    return None


def af_guard(context, run, retries, delay):
    """Run a step so that a failure (after its retries) becomes a Failed value that later steps can react to."""
    try:
        return run()
    except dg.RetryRequested:
        raise
    except AirflowSkipException:
        return af_skip(context, False)
    except Exception as e:                                         # noqa: BLE001
        if context.retry_number < retries and not af_no_retry(e):
            raise dg.RetryRequested(max_retries=retries, seconds_to_wait=delay) from e
        context.add_output_metadata({"airflow/state": "failed", "error": f"{type(e).__name__}: {str(e)[:1000]}"})
        return Failed(f"{type(e).__name__}: {str(e)[:300]}")


def af_task_callbacks(context, run, dag_id, task_id, params, retries, cbs, bash=False):
    """Run a task body with Airflow's task callbacks around it (graph ops, and on_skipped_callback in the asset form). `cbs` maps a callback kind to the functions to call:
    on_execute_callback before the body; then by outcome on_success_callback, on_skipped_callback (AirflowSkipException), on_retry_callback (a failure with attempts left) or on_failure_callback (the last attempt,
    or AirflowFailException). Each function gets the rebuilt task context (ti / task_instance with state, try_number, task_id, dag_id, run_id; dag, dag_run, run_id, ds, task, params, and `exception`
    on a failure, retry or skip). A callback that raises is logged and does not change the task's outcome, as in Airflow. The original exception propagates to the guard / retry policy unchanged."""
    def call(kind, state, exc=None):
        fns = cbs.get(kind) or []
        if not fns:
            return
        ctx = af_context(context, dag_id, task_id, params, {})
        ctx["ti"].state = state
        if exc is not None:
            ctx["exception"] = exc
        token = _AF_CTX.set(ctx)
        try:
            for fn in fns:
                try:
                    fn(ctx)
                except Exception as cb_err:                    # noqa: BLE001  Airflow logs a failing callback and carries on
                    context.log.error(f"{kind} {getattr(fn, '__name__', fn)} of {task_id} raised {type(cb_err).__name__}: {cb_err}")
        finally:
            _AF_CTX.reset(token)
    def hooks(kind, *res):
        """pre_execute(context) / post_execute(context, result): an exception fails the task (and reaches the failure or retry callback), as in Airflow."""
        fns = cbs.get(kind) or []
        if not fns:
            return
        ctx = af_context(context, dag_id, task_id, params, {})
        ctx["ti"].state = "running"
        for fn in fns:
            af_hook(ctx, fn, kind, *res)
    try:
        hooks("pre_execute")                                       # Airflow order: pre_execute, on_execute_callback, execute, post_execute, then the outcome callback
        call("on_execute_callback", "running")
        result = run()
        hooks("post_execute", (result if result is not None else "") if bash else result)
    except dg.RetryRequested:
        raise
    except AirflowSkipException as e:
        call("on_skipped_callback", "skipped", e)
        raise
    except Exception as e:                                         # noqa: BLE001
        if context.retry_number < retries and not af_no_retry(e):
            call("on_retry_callback", "up_for_retry", e)
        else:
            call("on_failure_callback", "failed", e)
        raise
    call("on_success_callback", "success")
    return result


def af_sla_check(context, seconds, key):
    """Airflow's task `sla`: the task should finish within `seconds` of the scheduled time (the schedule tick). A miss is recorded as an observation on the asset;
    the task is not stopped. A run without a scheduler tick (a manual launch) is measured from the run's start."""
    import datetime as _d
    try:
        tag = context.run.tags.get("dagster/scheduled_execution_time")
        if tag:
            start = _d.datetime.fromisoformat(tag)
        else:
            stats = context.instance.get_run_stats(context.run_id)
            start = _d.datetime.fromtimestamp(stats.start_time, _d.timezone.utc) if stats.start_time else None
        if start is None:
            return
        late = (_d.datetime.now(_d.timezone.utc) - (start if start.tzinfo else start.replace(tzinfo=_d.timezone.utc))).total_seconds() - seconds
        if late > 0:
            context.log.warning(f"SLA missed: {key} finished {late:.0f}s after its {seconds:.0f}s deadline")
            context.log_event(dg.AssetObservation(asset_key=dg.AssetKey(key.split("/")), metadata={
                "sla_breach": True, "sla_expected_seconds": seconds, "sla_overrun_seconds": late}))
    except Exception as e:                                         # noqa: BLE001  a monitoring failure must not fail the task
        context.log.warning(f"could not evaluate the SLA of {key}: {e}")


def af_s3_mapped(client, op_type, f):
    """A mapped S3 operator: one instance's arguments (the fixed ones merged with its expanded ones)."""
    if op_type == "S3ListOperator":
        return s3_list_keys(client, f.get("bucket"), f.get("prefix"), f.get("delimiter"))
    if op_type == "S3CopyObjectOperator":
        return s3_copy_object(client, f.get("source_bucket_key"), f.get("dest_bucket_key"), f.get("source_bucket_name"), f.get("dest_bucket_name"))
    if op_type == "S3DeleteObjectsOperator":
        if f.get("keys") is None:
            raise dg.Failure(description="S3DeleteObjectsOperator by prefix or date range is not supported in a mapped task")
        return s3_delete_keys(client, f.get("bucket"), f.get("keys"))
    if op_type == "S3CreateObjectOperator":
        return s3_create_object(client, f.get("s3_bucket"), f.get("s3_key"), f.get("data"), bool(f.get("replace")), f.get("encoding"))
    return s3_upload_file(client, f.get("filename"), f.get("dest_bucket"), f.get("dest_key"), bool(f.get("replace")))


def af_snowflake_mapped(context, op_type, conn, overrides, f):
    """A mapped Snowflake operator: COPY INTO with this instance's arguments, or its SQL."""
    ov = {**overrides, **{k: f[k] for k in ("warehouse", "database", "role", "schema") if f.get(k)}}
    if op_type == "CopyFromExternalStageToSnowflakeOperator":
        kw = {k: f.get(k) for k in ("table", "stage", "file_format", "schema", "prefix", "files", "pattern", "copy_options", "validation_mode")}
        return snowflake_run(context, conn, ov, [copy_into_sql(**kw)])
    sql = f.get("sql")
    return snowflake_run(context, conn, ov, [sql] if isinstance(sql, str) else list(sql or []), split=True)


def af_timeout(fn, seconds, label=""):
    """`execution_timeout` on a Python task, enforced in the step. In the main thread a SIGALRM interval timer raises AirflowTaskTimeout in the running code (it interrupts `time.sleep`, blocking
    reads and ordinary Python); in any other thread (SIGALRM works only in the main thread) a watchdog thread raises it asynchronously in the step's thread, which takes effect the next time that
    thread runs Python bytecode (a long C call such as a blocking socket read is not interrupted until it returns). The exception is a failed attempt, so the task's retries apply, as in Airflow."""
    import functools
    import signal
    import threading

    msg = f"Timeout of {seconds} s exceeded (execution_timeout{' of ' + label if label else ''})"

    @functools.wraps(fn)
    def run(*args, **kwargs):
        if hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread():
            def _alarm(signum, frame):
                raise AirflowTaskTimeout(msg)
            old = signal.signal(signal.SIGALRM, _alarm)
            signal.setitimer(signal.ITIMER_REAL, float(seconds))
            try:
                return fn(*args, **kwargs)
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, old)
        import ctypes
        tid = threading.get_ident()
        fired = []

        def _fire():
            fired.append(True)
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), ctypes.py_object(AirflowTaskTimeout))
        timer = threading.Timer(float(seconds), _fire)
        timer.daemon = True
        timer.start()
        try:
            return fn(*args, **kwargs)
        except AirflowTaskTimeout as e:
            raise AirflowTaskTimeout(msg) from e if not e.args else e
        finally:
            timer.cancel()
    return run


def af_sync(fn):
    """An async callable run to completion (Airflow's PythonOperator awaits nothing: a coroutine function is run with asyncio)."""
    import asyncio
    import functools

    @functools.wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


def af_xcom_key(value, key):
    """A named XCom of a task that returns a dict with multiple_outputs: Airflow pushes each dict key as its own XCom."""
    return value.get(key) if isinstance(value, dict) else None


class AfTaskRef:
    """A task defined in the DAG body that a callable names (`astronauts.operator.task_id`, `skip_roster.task_id`): the Airflow task id, group prefix included."""

    def __init__(self, task_id):
        self.task_id = task_id

    @property
    def operator(self):
        return self

    def __repr__(self):
        return f"AfTaskRef({self.task_id!r})"


class LoopDecision:
    """What an `until` callable of a loop returns in Airflow 3.4: whether to stop, and why."""

    def __init__(self, stop, reason=None):
        self.stop, self.reason = bool(stop), reason


def af_loop_ti(task_id, map_index):
    """The `ti` a loop body's task is handed: its id and (for a mapped task) the item's position, as `ti.map_index`."""
    return types.SimpleNamespace(task_id=task_id, map_index=-1 if map_index is None else map_index, try_number=1,
                                 id=_uuid_mod.uuid5(_uuid_mod.NAMESPACE_URL, f"airflow-ti/{task_id}/{map_index}"))


class _LoopState:
    def __init__(self, index, max_iterations, previous, result=None):
        self.index, self.max_iterations, self.previous, self.result = index, max_iterations, previous, result


def af_loop(body, until, max_iterations):
    """An Airflow 3.4 task-group loop: run the body (the group's tasks, in order) up to max_iterations times. `loop.index` starts at 1 and `loop.previous` is the
    preceding iteration's result (None on the first). After each iteration `until(loop=...)` decides: a LoopDecision, a bool, or a (stop, reason) pair. Without an
    `until` the body runs exactly max_iterations times; with one, running out of iterations before it says stop fails the step."""
    previous = None
    result = None
    for index in range(1, max_iterations + 1):
        result = body(_LoopState(index, max_iterations, previous))
        if until is not None:
            decision = until(loop=_LoopState(index, max_iterations, previous, result))
            if isinstance(decision, LoopDecision):
                stop = decision.stop
            elif isinstance(decision, bool):
                stop = decision
            elif isinstance(decision, tuple) and len(decision) == 2 and isinstance(decision[0], bool):
                stop = decision[0]
            else:
                raise dg.Failure(description=f"the loop's until callable must return a LoopDecision, a bool or a (stop, reason) pair, not {decision!r}")
            if stop:
                return result
        previous = result
    if until is not None:
        raise dg.Failure(description=f"the loop ran {max_iterations} iterations and its until callable never said stop")
    return result


def af_map_items(fns, items):
    """`.map(f)` on an XCom: each item through the functions in turn; an item whose function raises AirflowSkipException becomes a Skipped marker: Airflow skips that mapped task instance."""
    out = []
    for x in items:
        try:
            for f in fns:
                x = f(x)
        except AirflowSkipException:
            out.append(Skipped())                        # the mapped instance for this item exists and is skipped (its downstream under all_success is skipped too)
            continue
        out.append(x)
    return out


def structural_size(value):
    """The number of items of a sized result (list, dict, string, DataFrame), or None when it has no size: used by the generated structural asset checks."""
    try:
        if hasattr(value, "shape") and hasattr(value, "columns"):
            return len(value)
        return len(value)
    except TypeError:
        return None


def returned_value_check(asset_key):
    """The structural `returned_value_present` check of one asset, built once here for every asset instead of being written out per asset (the value is loaded by the IO manager)."""
    @dg.asset_check(asset=dg.AssetKey(asset_key), name="returned_value_present", blocking=False,
                    description="Structural check generated from the Airflow DAG (not a business check): the task's return value is consumed downstream, so it must not be None; an empty list, dict, string or DataFrame is a warning.")
    def _returned_value_present(value) -> dg.AssetCheckResult:
        if value is None:
            return dg.AssetCheckResult(passed=False, severity=dg.AssetCheckSeverity.ERROR, metadata={"kind": "structural", "why": "the value is None but a downstream task consumes it"})
        size = structural_size(value)
        if size == 0:
            return dg.AssetCheckResult(passed=False, severity=dg.AssetCheckSeverity.WARN, metadata={"kind": "structural", "size": 0, "why": "the value is empty"})
        return dg.AssetCheckResult(passed=True, metadata={"kind": "structural", "type": type(value).__name__, **({"size": size} if size is not None else {})})
    return _returned_value_present


def af_caveat(reason, skip=False):
    """A task the converter could not translate. It fails with the reason, or (skip mode) returns nothing so the rest of the DAG runs."""
    if skip:
        return None
    raise dg.Failure(description=f"AIRFLOW-CAVEAT: {reason}", allow_retries=False)      # a stub fails the same way every time: no retries (they only delay the failure)


def af_run_if(fn, cond, run=True):
    """@task.run_if / @task.skip_if: the condition gets the task context; the task skips itself when run_if is false (skip_if is true)."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        if bool(cond(_AF_CTX.get() or {})) != run:
            raise AirflowSkipException("the run_if / skip_if condition skipped the task")
        return fn(*a, **kw)
    return wrapper


def af_skippable(context, run):
    """Run a step; a raised AirflowSkipException skips the step (and what depends on it under its trigger rule) instead of failing it."""
    try:
        return run()
    except AirflowSkipException:
        return af_skip(context, False)


def af_finish(context, values, ignore=(), leaves=None):
    """The last step of a failure-aware DAG. Airflow decides a DAG run by its LEAF tasks: the run fails if a leaf failed or was upstream-failed,
    so a failed task whose downstream (a cleanup, an alert) succeeded does not fail the run. A failed teardown does not either, unless it asks to."""
    failed = []
    for name, v in values.items():
        if name in ignore or (leaves is not None and name not in leaves):
            continue
        items = v if isinstance(v, list) else [v]
        failed += [f"{name}: {i.error if isinstance(i, Failed) else 'an upstream task failed'}" for i in items if isinstance(i, (Failed, UpstreamFailed))]
    if failed:
        raise dg.Failure(description="tasks failed: " + "; ".join(failed))


af_datetime, af_time = _dt.datetime, _dt.time          # public names: generated modules import the runtime with *


def _target_times_as_dates(base, lower, upper):
    """Airflow's combination of time-of-day bounds with the date being checked."""
    if isinstance(lower, _dt.datetime) and isinstance(upper, _dt.datetime):
        return lower, upper
    if lower is not None and isinstance(lower, _dt.time):
        lower = _dt.datetime.combine(base, lower)
    if upper is not None and isinstance(upper, _dt.time):
        upper = _dt.datetime.combine(base, upper)
    if lower is None or upper is None:
        return lower, upper
    if upper < lower:
        upper += _dt.timedelta(days=1)
    return lower, upper


def _in_tz(dt, tz):
    return None if dt is None else (dt.replace(tzinfo=tz) if dt.tzinfo is None else dt)


def branch_datetime(ctx, lower, upper, if_true, if_false, tzname):
    """BranchDateTimeOperator: follow if_true when the time (the system's, or the logical date) is inside [lower, upper]."""
    import zoneinfo
    tz = zoneinfo.ZoneInfo(tzname)
    now = ctx["logical_date"] if ctx is not None else _dt.datetime.now(_dt.timezone.utc)
    lower, upper = _target_times_as_dates(now, lower, upper)
    lower, upper = _in_tz(lower, tz), _in_tz(upper, tz)
    if upper is not None and upper < now:
        return if_false
    if lower is not None and lower > now:
        return if_false
    return if_true


_WEEKDAYS = {"MONDAY": 1, "TUESDAY": 2, "WEDNESDAY": 3, "THURSDAY": 4, "FRIDAY": 5, "SATURDAY": 6, "SUNDAY": 7}


def branch_weekday(ctx, week_day, if_true, if_false, tzname):
    """BranchDayOfWeekOperator: follow if_true when today (the system's day in the DAG timezone, or the logical date) is one of week_day."""
    import zoneinfo
    days = {d if isinstance(d, int) else _WEEKDAYS[d.upper()] for d in ([week_day] if isinstance(week_day, (str, int)) else week_day)}   # names, or Airflow's WeekDay numbers (Monday=1)
    now = ctx["logical_date"] if ctx is not None else _dt.datetime.now(_dt.timezone.utc).astimezone(zoneinfo.ZoneInfo(tzname))
    return if_true if now.isoweekday() in days else if_false


af_utcnow = lambda: _dt.datetime.now(_dt.timezone.utc)
af_timedelta = _dt.timedelta


def af_parse_target(value):
    """DateTimeSensor's target_time: a datetime, or a string parsed as Airflow's timezone.parse does (ISO 8601; a naive time is UTC, Airflow's default_timezone)."""
    import datetime as _dt
    if isinstance(value, _dt.datetime):
        d = value
    else:
        d = _dt.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)


def af_poke(context, check, interval, timeout, soft_fail=False):
    """BaseSensorOperator.execute in `poke` mode: check, give up (or skip, with soft_fail) once the timeout has passed, sleep, repeat. A timeout is Airflow's AirflowSensorTimeout:
    the task is force-failed with NO retry (taskinstance.py: `except (AirflowFailException, AirflowSensorTimeout): handle_failure(force_fail=True)`), so the failure is not retryable here either."""
    import time
    start = time.monotonic()
    while True:
        result = check()
        if getattr(result, "is_done", result):
            return getattr(result, "xcom_value", None)
        if time.monotonic() - start > timeout:
            if soft_fail:
                return af_skip(context, False)
            raise dg.Failure(description=f"Sensor has timed out after {timeout} s", allow_retries=False)
        time.sleep(interval)


def bash_sensor(command, env, retry_exit_code):
    """BashSensor.poke: true on exit 0; with retry_exit_code, that code means try again and any other non-zero code fails."""
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="airflowtmp") as tmp:
        proc = subprocess.run(["bash", "-c", command], cwd=tmp, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode == 0:
        return True
    if retry_exit_code is not None:
        if proc.returncode == retry_exit_code:
            return False
        raise dg.Failure(description=f"Command exited with return code {proc.returncode}", allow_retries=False)      # BashSensor raises AirflowFailException here: no retry
    return False


def file_sensor(filepath, recursive, fs_conn_id="fs_default"):
    """FileSensor.poke: a file matching the glob, or a directory that holds files, under the connection's base path (`extra` `path`, as Airflow's FSHook reads it). The default `fs_default`
    needs no variable (base path /); any other connection is read from AIRFLOW_CONN_<ID> and is loud when it is missing."""
    import glob
    import os
    if fs_conn_id == "fs_default" and _conn_env_name(fs_conn_id) not in os.environ:
        base = "/"
    else:
        base = Connection.get(fs_conn_id).extra_dejson.get("path", "")
    for path in glob.glob(os.path.join(base, filepath), recursive=recursive):
        if os.path.isfile(path):
            return True
        for _, _, files in os.walk(path):
            if files:
                return True
    return False


def time_sensor_target(time_str, tzname):
    """TimeSensor: today's date in the DAG timezone at the given time, as a UTC moment."""
    import zoneinfo
    tz = zoneinfo.ZoneInfo(tzname)
    return _dt.datetime.combine(_dt.datetime.now(tz), _dt.time.fromisoformat(time_str), tz).astimezone(_dt.timezone.utc)


def reconstruct_dag_job(module, job_name):
    """Rebuild a converted DAG's job in a fresh process, for execute_job (the same mechanism as the registry's trigger_job_asset)."""
    import importlib
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as e:
        if e.name != module:
            raise
        mod = None
    assets = [v for v in vars(mod).values() if isinstance(v, dg.AssetsDefinition)] if mod is not None else []
    if assets:                                   # a converted module (a DAG converted to components is a folder: a namespace package with no assets)
        return dg.Definitions(assets=assets, jobs=[v for v in vars(mod).values() if getattr(v, "name", None) == job_name and hasattr(v, "selection")]).get_job_def(job_name)
    # a DAG converted to registry components has no module of its own (defs/<dag>/components/defs.yaml): load the defs folder and take its job (the schedule's), else its asset group
    from dagster.components import load_defs
    defs = load_defs(importlib.import_module(module.rsplit(".", 1)[0]))
    resolve = getattr(defs, "resolve_job_def", None) or defs.get_job_def
    try:
        return resolve(job_name)
    except Exception:  # noqa: BLE001  no job of that name (a DAG with no schedule): the DAG's asset group as a job
        return dg.Definitions.merge(defs, dg.Definitions(jobs=[dg.define_asset_job(job_name, selection=dg.AssetSelection.groups(job_name))])).get_job_def(job_name)


def trigger_dag_run(context, calling_module, dag_id, conf=None, wait=True):
    """TriggerDagRunOperator: launch the other converted DAG's job here. With wait, fail if its run fails; without, start the run in a
    background thread and move on (the registry's trigger_job_asset `wait: false` does the same)."""
    from dagster._core.definitions.reconstruct import build_reconstructable_job
    name = "".join(c if c.isalnum() or c == "_" else "_" for c in dag_id)
    name = f"_{name}" if name[:1].isdigit() else name           # the module and the job of a converted DAG are named like this
    root = __name__.rsplit(".", 1)[0]                           # this runtime is <package>.runtime; the calling module is <package>.<defs>.<dag> or, in a DAG folder, <package>.<defs>.<dag>.<module>
    parts = calling_module.split(".")
    defs_pkg = ".".join(parts[:len(root.split(".")) + 1]) if calling_module.startswith(root + ".") and len(parts) > len(root.split(".")) + 1 else calling_module.rsplit(".", 1)[0]
    module = defs_pkg + "." + name
    job = build_reconstructable_job(__name__, "reconstruct_dag_job", reconstructable_kwargs={"module": module, "job_name": name})
    tags = {"airflow/triggered_by": context.run.run_id, **({"airflow/conf": json.dumps(conf)} if conf else {})}
    cfg = {"execution": {"config": {"in_process": {}}}} if context.instance.is_ephemeral else None       # an ephemeral instance cannot coordinate subprocesses
    if not wait:
        import threading
        threading.Thread(target=lambda: dg.execute_job(job, instance=context.instance, tags=tags, run_config=cfg, raise_on_error=False), daemon=False).start()
        context.log.info(f"launched {dag_id!r} without waiting")
        return
    result = dg.execute_job(job, instance=context.instance, tags=tags, run_config=cfg)
    if not result.success:
        raise dg.Failure(description=f"the triggered DAG {dag_id!r} failed (run {result.run_id})", metadata={"triggered_run_id": result.run_id})


DATASET_KEYS_MODE = "path"


def asset_key_of(ref):
    """The Dagster asset key of an Airflow asset or dataset name or URI (the converter names assets the same way)."""
    import re as _re
    from urllib.parse import urlparse

    def safe_(p):
        s_ = _re.sub("[^0-9A-Za-z_]", "_", p)
        return f"_{s_}" if s_[:1].isdigit() else s_
    if DATASET_KEYS_MODE == "script-orchestrator":
        cleaned = _re.sub(r"^[a-z]+://", "", ref)
        return [f"airflow_dataset_{_re.sub('_+', '_', _re.sub('[^A-Za-z0-9_]', '_', cleaned)).strip('_')}"]
    u = urlparse(ref)
    parts = [u.scheme, u.netloc, *u.path.strip("/").split("/")] if u.scheme and u.netloc else [ref]
    return [safe_(p) for p in parts if p]


class Asset:
    """An Airflow Asset: a name or URI that maps to a Dagster asset key. A plain class with the attributes callables read (`name`, `uri`, `group`, `extra`), so a callable that is handed one
    (or builds one to return) runs; the key mapping for outlets and inlets is separate (`key`)."""

    def __init__(self, name=None, uri=None, *, group="asset", extra=None, **kwargs):
        self.uri = uri if uri is not None else name              # Airflow: one of the two given, the other defaults to it
        self.name = name if name is not None else uri
        self.group, self.extra = group, (extra if extra is not None else {})
        self.ref = uri or name

    @property
    def key(self):
        return asset_key_of(self.ref)

    def __repr__(self):
        return f"Asset(name={self.name!r}, uri={self.uri!r}, group={self.group!r}, extra={self.extra!r})"

    def __eq__(self, other):
        return isinstance(other, Asset) and (self.name, self.uri) == (other.name, other.uri)

    def __hash__(self):
        return hash((self.name, self.uri))


class Dataset(Asset):
    """Airflow 2's `Dataset(uri, extra=None)`: the same plain class (`uri`, `extra`; `name` is the URI)."""

    def __init__(self, uri=None, extra=None, **kwargs):
        super().__init__(name=uri, uri=uri, extra=extra, **kwargs)
        self.extra = extra

    def __repr__(self):
        return f"Dataset(uri={self.uri!r}, extra={self.extra!r})"


class AssetAlias:
    def __init__(self, name):
        self.name, self.ref = name, name


DatasetAlias = AssetAlias


class Metadata:
    """`yield Metadata(asset, {"k": v})` from a task: metadata on that asset's materialization."""

    def __init__(self, asset, extra, alias=None):
        self.asset, self.extra, self.alias = asset, dict(extra or {}), alias


class _OutletEvent:
    def __init__(self):
        self.extra, self.added, self.partitions = {}, [], []

    def add_partitions(self, keys):
        """PartitionedAtRuntime: the partition key(s) of this asset that this run produced."""
        self.partitions += [keys] if isinstance(keys, str) else list(keys)

    def add(self, asset, extra=None):
        self.added.append((asset, dict(extra or {})))


def _meta_value(v):
    try:
        json.dumps(v)
    except TypeError:
        return str(v)
    return dg.MetadataValue.json(v) if isinstance(v, (dict, list)) else v


class _OutletEvents:
    """outlet_events[asset].extra = {...}: becomes metadata on the materialization of that asset."""

    def __init__(self, context):
        self._ctx, self._events = context, {}

    def __getitem__(self, asset):
        return self._events.setdefault(tuple(asset_key_of(getattr(asset, "ref", asset))), _OutletEvent())

    def flush(self):
        try:
            own = self._ctx.asset_key                                  # raises in a multi-asset context
        except Exception:                                              # noqa: BLE001
            own = None
        for key, ev in self._events.items():
            if ev.extra:
                meta = {k: _meta_value(v) for k, v in ev.extra.items()}
                if own is not None and tuple(own.path) == key:
                    self._ctx.add_output_metadata(meta)
                else:
                    self._ctx.log_event(dg.AssetMaterialization(asset_key=dg.AssetKey(list(key)), metadata=meta))
            for pk in dict.fromkeys(ev.partitions):            # duplicate keys collapse to one event, as in Airflow
                af_report_partition(self._ctx, key, pk, {k: _meta_value(v) for k, v in ev.extra.items()})
            for added, extra in ev.added:                      # an alias resolved at run time: the asset it names is materialized
                self._ctx.log_event(dg.AssetMaterialization(asset_key=dg.AssetKey(asset_key_of(added.ref)), metadata={k: _meta_value(v) for k, v in extra.items()}))


def af_report_partition(context, key, partition, metadata=None):
    """Record a partition of a dynamically partitioned asset that a run chose while it ran: register the key, then report the materialization for it."""
    name = "_".join(key)
    if not context.instance.has_dynamic_partition(name, partition):
        context.instance.add_dynamic_partitions(name, [partition])
    context.instance.report_runless_asset_event(dg.AssetMaterialization(asset_key=dg.AssetKey(list(key)), partition=partition, metadata=metadata or None))


def af_runtime_partition_tag(context, key):
    """A run launched for one partition key (the run tag `airflow/partition_key`): that key is recorded for the asset when the step succeeds."""
    tag = context.run.tags.get("airflow/partition_key")
    if tag:
        af_report_partition(context, key, tag)


class _InletEvent:
    def __init__(self, record):
        self.timestamp = record.timestamp
        self.run_id = record.run_id
        mat = record.asset_materialization
        self.extra = {k: getattr(v, "value", v) for k, v in (mat.metadata if mat else {}).items()}


_AF_TRIGGERS = {}


def af_triggers(dag_id, refs):
    """Registered by a converted DAG module that an asset update triggers: {Airflow asset reference: Dagster asset key path}."""
    _AF_TRIGGERS[dag_id] = refs


class _TriggeringEvents(_abc.Mapping):
    """`triggering_asset_events` / `triggering_dataset_events`: {asset reference: [events that triggered this run]}, empty for a run nothing triggered (a manual run), as in Airflow.
    A run Dagster's automation launched (tag dagster/from_automation_condition) gets, for each triggering asset, its materializations since the last earlier run of the same job
    started (all of them when there was none) and before this run was created; each event has `.extra` (the materialization metadata), `.timestamp` and `.run_id` (the Dagster run that
    materialized it; Airflow's `source_dag_run` is not recorded)."""

    def __init__(self, context, dag_id):
        self._ctx, self._dag_id, self._data = context, dag_id, None

    def _load(self):
        if self._data is not None:
            return self._data
        self._data = {}
        refs = _AF_TRIGGERS.get(self._dag_id) or {}
        run = getattr(self._ctx, "run", None)
        if not refs or "dagster/from_automation_condition" not in dict(getattr(run, "tags", None) or {}):
            return self._data
        instance = self._ctx.instance
        upper = lower = None
        try:
            rec = instance.get_run_record_by_id(run.run_id)
            upper = rec.create_timestamp.timestamp()
            earlier = instance.get_run_records(dg.RunsFilter(job_name=run.job_name, created_before=rec.create_timestamp), limit=1)
            lower = earlier[0].create_timestamp.timestamp() if earlier else None
        except Exception:                                    # noqa: BLE001  no run record (a bare context)
            pass
        for ref, key in refs.items():
            records = instance.get_event_records(dg.EventRecordsFilter(event_type=dg.DagsterEventType.ASSET_MATERIALIZATION, asset_key=dg.AssetKey(key)), limit=200, ascending=False)
            events = [_InletEvent(r) for r in reversed(list(records)) if (lower is None or r.timestamp > lower) and (upper is None or r.timestamp <= upper)]
            if events:
                self._data[ref] = events
        return self._data

    def __getitem__(self, ref):
        data = self._load()
        return data.get(getattr(ref, "uri", None) or getattr(ref, "name", None) or ref, [])         # Airflow's accessor is a defaultdict(list): an asset with no event is an empty list

    def __iter__(self):
        return iter(self._load())

    def __len__(self):
        return len(self._load())


class _InletEvents:
    """inlet_events[asset]: the asset's materializations, oldest first, each with the metadata it carried as `.extra`."""

    def __init__(self, context):
        self._ctx = context

    def __getitem__(self, asset):
        records = self._ctx.instance.get_event_records(
            dg.EventRecordsFilter(event_type=dg.DagsterEventType.ASSET_MATERIALIZATION, asset_key=dg.AssetKey(asset_key_of(getattr(asset, "ref", asset)))), limit=200, ascending=False)
        return [_InletEvent(r) for r in reversed(list(records))]

    def for_asset(self, *, name=None, uri=None, alias_name=None):
        return self[uri or name or alias_name]


class BaseOperator:
    """Stands in for Airflow's BaseOperator for a copied operator class: it keeps the arguments, offers `self.log`, and the converted task runs `execute`."""
    template_fields: tuple = ()
    do_xcom_push = True

    def __init__(self, *args, task_id=None, **kwargs):
        import logging
        self.task_id = task_id
        self.log = logging.getLogger(f"airflow.task.{task_id}")
        for k, v in kwargs.items():                      # retries, owner and the like are stored and not used
            setattr(self, k, v)

    def execute(self, context):
        raise NotImplementedError

    def render_template_fields(self, context, jinja_env=None):
        """Render this operator's template fields with the task context, as Airflow does before `execute` (an operator that overrides this to add names to the context calls `super()` with the new context)."""
        self._do_render_template_fields(self, self.template_fields, context, jinja_env)

    def _do_render_template_fields(self, parent, template_fields, context, jinja_env=None, *args, **kwargs):
        for f in ((template_fields,) if isinstance(template_fields, str) else (template_fields or ())):       # `template_fields = ("sql")` is a plain string: Airflow reads it as the one field
            if hasattr(parent, f):
                setattr(parent, f, _render_deep(context, getattr(parent, f)))

    def defer(self, *, trigger, method_name, kwargs=None, timeout=None):
        """A deferrable operator, run to completion in place: the trigger's `run()` (an async generator) is driven until its first event, then `method_name(context, event=<payload>, **kwargs)` runs and its
        result is the task's result. Airflow hands the wait to a triggerer process and frees the worker; here the step simply waits (a trigger that never yields an event never returns)."""
        event = _first_trigger_event(trigger)
        raise _TaskDeferred(getattr(self, method_name)(getattr(self, "_af_ctx", None), event=getattr(event, "payload", event), **(kwargs or {})))

    def _run_start_trigger(self, context):
        """An operator with `start_from_trigger` and no `execute`: Airflow starts the trigger from `start_trigger_args` without a worker, then calls `next_method`."""
        a = self.start_trigger_args
        cls = a.trigger_cls
        if isinstance(cls, str):
            raise RuntimeError(f"start_trigger_args names the trigger class {cls!r} as a string and the converter could not find that class next to the operator: copy the class into the module and pass it")
        event = _first_trigger_event(cls(**(a.trigger_kwargs or {})))
        return getattr(self, a.next_method)(context, event=getattr(event, "payload", event), **(a.next_kwargs or {}))


def fetch_all_handler(cursor):
    """The common-sql provider's handler: every row of the statement, or None when it returns no result set (DDL, DML)."""
    if cursor.description is not None:
        return cursor.fetchall()
    return None


def fetch_one_handler(cursor):
    if cursor.description is not None:
        return cursor.fetchone()
    return None


def default_output_processor(results, descriptions):
    return results


def return_single_query_results(sql, return_last, split_statements):
    if split_statements is not None:
        return isinstance(sql, str) and (return_last or not split_statements)
    return isinstance(sql, str) and return_last


class _SqlHook:
    """What `BaseSQLOperator.get_db_hook()` returns (a DbApiHook's `run`, `get_records`, `get_first`, `get_pandas_df`, `insert_rows`, `get_conn`, `descriptions`) on the registry's `sql_url_resource`
    class (`SQLUrlResource`, dagster-community-components 0.10.210): the connection `<CONN_ID>_URL` (a SQLAlchemy URL, the airflow connection's value is not copied) is the resource's `connection_url`, its
    engine opens the DBAPI connection, and the helper methods are the resource's own. `run` is the resource's own `run(handler=...)` (0.10.210: the handler gets the raw DBAPI cursor after each statement, so tuples from `fetch_all_handler`, DDL gives None, one commit at the end; a
    wrapper keeps `descriptions`), except `autocommit=True` with several statements, which commits after each statement like DbApiHook and so still runs on the resource's DBAPI connection here. `conn_type` is the URL's dialect (`mysql`, `postgresql`, `sqlite`, ...: any SQLAlchemy dialect whose driver is installed)."""
    log_sql = True

    def __init__(self, conn_id, hook_params=None, database=None):
        self.conn_id, self.hook_params, self.database = conn_id, dict(hook_params or {}), database
        self.descriptions = []
        self._resource = None
        import logging
        self.log = logging.getLogger("airflow.task")

    @property
    def resource(self):
        if self._resource is None:
            try:
                from dagster_community_components.resources.sql_url_resource.component import SQLUrlResource
            except ImportError as e:
                raise AirflowException("the SQL operators need the registry's sql_url_resource: pip install 'dagster-community-components>=0.10.217' (and the driver of the connection's dialect)") from e
            url = _sql_url(self.conn_id)                     # the same precedence and agreement check as the converted SQL steps: <ID>_URL and AIRFLOW_CONN_<ID> must agree, either alone is enough
            if self.database:
                from sqlalchemy.engine import make_url
                url = make_url(url).set(database=self.database).render_as_string(hide_password=False)
            self._resource = SQLUrlResource(connection_url=url)
        return self._resource

    @property
    def conn_type(self):
        from sqlalchemy.engine import make_url
        return make_url(self.resource.connection_url).get_backend_name()

    def get_conn(self):
        return self.resource.get_engine().raw_connection()

    def get_records(self, sql, parameters=None):
        return self.resource.get_records(sql, parameters)

    def get_first(self, sql, parameters=None):
        return self.resource.get_first(sql, parameters)

    def get_pandas_df(self, sql, parameters=None, **kwargs):
        return self.resource.get_pandas_df(sql, parameters)

    def insert_rows(self, table, rows, target_fields=None, commit_every=1000, replace=False, **kwargs):
        return self.resource.insert_rows(table, rows, target_fields=target_fields, replace=replace, commit_every=commit_every)

    def run(self, sql, autocommit=False, parameters=None, handler=None, split_statements=False, return_last=True):
        self.descriptions = []
        if isinstance(sql, str):
            sql_list = _split_sql(sql) if split_statements else ([sql] if sql.strip() else [])
        else:
            sql_list = list(sql)
        if not sql_list:
            raise ValueError("List of SQL statements is empty")
        single = return_single_query_results(sql, return_last, split_statements)
        if autocommit and len(sql_list) > 1:
            return self._run_committing_each(sql_list, parameters, handler, single)
        seen = []

        def take(cur):                                   # the resource calls this with the DBAPI cursor after each statement (0.10.210 `handler=`): keep the description like DbApiHook.run
            seen.append(cur.description)
            return handler(cur) if handler is not None else None
        self.log.info("Running statements: %s, parameters: %s", sql_list, parameters)
        results = self.resource.run(sql_list, parameters=parameters or None, autocommit=True, return_last=False, handler=take)     # one commit at the end, like DbApiHook.run with autocommit False
        if handler is None:
            return None
        if single:
            self.descriptions = [seen[-1]]
            return results[-1]
        self.descriptions = list(seen)
        return results

    def _run_committing_each(self, sql_list, parameters, handler, single):
        """`autocommit=True` with several statements: DbApiHook commits after each one, so an earlier statement stays committed when a later one fails. The resource's `run` commits once at the end,
        so this one case still runs on the resource's own DBAPI connection and cursor here."""
        conn = self.get_conn()
        try:
            cur = conn.cursor()
            try:
                results, last_result, last_description = [], None, None
                for stmt in sql_list:
                    self.log.info("Running statement: %s, parameters: %s", stmt, parameters)
                    cur.execute(stmt, parameters) if parameters else cur.execute(stmt)
                    if handler is not None:
                        result = handler(cur)
                        if single:
                            last_result, last_description = result, cur.description
                        else:
                            results.append(result)
                            self.descriptions.append(cur.description)
                    conn.commit()
            finally:
                cur.close()
        finally:
            conn.close()
        if handler is None:
            return None
        if single:
            self.descriptions = [last_description]
            return last_result
        return results


class PostgresHook(_SqlHook):
    """Airflow's PostgresHook on `_SqlHook` (see there): `postgres_conn_id` (or `conn_id`) names the connection (`<ID>_URL` or `AIRFLOW_CONN_<ID>`, as the SQL steps read it), and
    `database` (or the older `schema`) overrides its database. Beyond the DbApiHook methods: get_uri, get_sqlalchemy_engine, get_cursor, and copy_expert / bulk_load / bulk_dump
    on the DBAPI cursor (psycopg2's `copy_expert`), as the provider does them."""
    conn_name_attr = "postgres_conn_id"
    default_conn_name = "postgres_default"

    def __init__(self, *args, **kwargs):
        cid = kwargs.pop(self.conn_name_attr, None) or kwargs.pop("conn_id", None) or (args[0] if args else None) or self.default_conn_name
        db = kwargs.pop("database", None) or kwargs.pop("schema", None)
        super().__init__(cid, kwargs.pop("hook_params", None), db)
        setattr(self, self.conn_name_attr, cid)

    def get_uri(self):
        return self.resource.connection_url

    def get_sqlalchemy_engine(self, engine_kwargs=None):
        return self.resource.get_engine()

    def get_cursor(self):
        return self.get_conn().cursor()

    def copy_expert(self, sql, filename):
        if not os.path.isfile(filename):
            with open(filename, "w", encoding="utf-8"):
                pass
        conn = self.get_conn()
        try:
            with open(filename, "r+", encoding="utf-8") as f:
                cur = conn.cursor()
                cur.copy_expert(sql, f)
                f.truncate(f.tell())
                conn.commit()
        finally:
            conn.close()

    def bulk_load(self, table, tmp_file):
        self.copy_expert(f"COPY {table} FROM STDIN", tmp_file)

    def bulk_dump(self, table, tmp_file):
        self.copy_expert(f"COPY {table} TO STDOUT", tmp_file)


class MySqlHook(PostgresHook):
    """Airflow's MySqlHook on `_SqlHook`: `mysql_conn_id` (or `conn_id`) names the connection, `database` (or `schema`) overrides its database; get_uri, get_sqlalchemy_engine,
    get_cursor as for PostgresHook. COPY is PostgreSQL's: copy_expert / bulk_load / bulk_dump are not mirrored here."""
    conn_name_attr = "mysql_conn_id"
    default_conn_name = "mysql_default"

    def copy_expert(self, sql, filename):
        raise _AfNotMirrored("MySqlHook has no copy_expert")

    def bulk_load(self, table, tmp_file):
        raise _AfNotMirrored("MySqlHook.bulk_load (LOAD DATA LOCAL INFILE) is not mirrored: load the file with insert_rows or the database's own client")

    def bulk_dump(self, table, tmp_file):
        raise _AfNotMirrored("MySqlHook.bulk_dump (SELECT ... INTO OUTFILE) is not mirrored")


class BaseSQLOperator(BaseOperator):
    """The common-sql provider's base class for a SQL operator: `conn_id`, `database`, `hook_params`, and `get_db_hook()` (a `_SqlHook`, on the registry's SQLUrlResource, see there)."""
    conn_id_field = "conn_id"
    template_fields = ("conn_id", "database", "hook_params")

    def __init__(self, *, conn_id=None, database=None, hook_params=None, retry_on_failure=True, **kwargs):
        super().__init__(**kwargs)
        self.conn_id, self.database, self.hook_params, self.retry_on_failure = conn_id, database, hook_params or {}, retry_on_failure
        self._af_hook = None

    @classmethod
    def get_hook(cls, conn_id, hook_params=None):
        return _SqlHook(conn_id, hook_params)

    def get_db_hook(self):
        if self._af_hook is None:
            hook = self.get_hook(conn_id=getattr(self, self.conn_id_field), hook_params=self.hook_params)
            hook.database = self.database or None
            self._af_hook = hook
        return self._af_hook

    def _raise_exception(self, exception_string):
        if self.retry_on_failure:
            raise AirflowException(exception_string)
        raise AirflowFailException(exception_string)


class SQLExecuteQueryOperator(BaseSQLOperator):
    """The common-sql provider's SQLExecuteQueryOperator: `execute` runs `sql` through `get_db_hook().run` and returns the processed result (the handler, `output_processor` and `return_last` rules of the provider)."""
    template_fields = ("sql", "parameters", *BaseSQLOperator.template_fields)
    template_ext = (".sql", ".json")

    def __init__(self, *, sql, autocommit=False, parameters=None, handler=fetch_all_handler, output_processor=None, conn_id=None, database=None, split_statements=None,
                 return_last=True, show_return_value_in_logs=False, **kwargs):
        super().__init__(conn_id=conn_id, database=database, **kwargs)
        self.sql, self.autocommit, self.parameters, self.handler = sql, autocommit, parameters, handler
        self._output_processor = output_processor or default_output_processor
        self.split_statements, self.return_last, self.show_return_value_in_logs = split_statements, return_last, show_return_value_in_logs

    def _process_output(self, results, descriptions):
        if self.show_return_value_in_logs:
            self.log.info("Operator output is: %s", results)
        return self._output_processor(results, descriptions)

    def _should_run_output_processing(self):
        return self.do_xcom_push

    def execute(self, context):
        self.log.info("Executing: %s", self.sql)
        hook = self.get_db_hook()
        extra = {} if self.split_statements is None else {"split_statements": self.split_statements}
        output = hook.run(sql=self.sql, autocommit=self.autocommit, parameters=self.parameters, handler=self.handler if self._should_run_output_processing() else None, return_last=self.return_last, **extra)
        if not self._should_run_output_processing():
            return None
        if return_single_query_results(self.sql, self.return_last, self.split_statements):
            return self._process_output([output], hook.descriptions)[-1]
        result = self._process_output(output, hook.descriptions)
        self.log.info("result: %s", result)
        return result


class _TaskDeferred(Exception):
    def __init__(self, result):
        super().__init__("deferred")
        self.result = result


class BaseTrigger:
    """Airflow's BaseTrigger as a plain class: a subclass's `run()` (an async generator that yields TriggerEvent) is driven by `BaseOperator.defer`."""

    def __init__(self, **kwargs):
        import logging
        self.log = logging.getLogger("airflow.triggers." + type(self).__name__)

    def serialize(self):
        raise NotImplementedError


class TriggerEvent:
    def __init__(self, payload):
        self.payload = payload

    def __repr__(self):
        return f"TriggerEvent({self.payload!r})"


class StartTriggerArgs:
    def __init__(self, trigger_cls, trigger_kwargs=None, next_method=None, next_kwargs=None, timeout=None):
        self.trigger_cls, self.trigger_kwargs, self.next_method, self.next_kwargs, self.timeout = trigger_cls, trigger_kwargs, next_method, next_kwargs, timeout


def _first_trigger_event(trigger):
    import asyncio

    async def first():
        async for event in trigger.run():
            return event
        raise RuntimeError("the trigger finished without yielding an event")
    return asyncio.run(first())


def sync_to_async(fn=None, **_):
    """asgiref's `sync_to_async` without the thread pool or the package: an async wrapper that calls the function in place."""
    import functools

    def deco(f):
        @functools.wraps(f)
        async def run(*a, **k):
            return f(*a, **k)
        return run
    return deco(fn) if fn is not None else deco


class _Conf:
    """`airflow.configuration.conf` read from the environment: `conf.get("section", "key", fallback=...)` is `AIRFLOW__SECTION__KEY`, else the fallback."""

    def get(self, section, key, fallback=None, **_):
        return os.environ.get(f"AIRFLOW__{section}__{key}".upper(), fallback)

    def getboolean(self, section, key, fallback=None, **_):
        v = os.environ.get(f"AIRFLOW__{section}__{key}".upper())
        return fallback if v is None else v.strip().lower() in ("1", "true", "t", "yes", "y")

    def getint(self, section, key, fallback=None, **_):
        v = os.environ.get(f"AIRFLOW__{section}__{key}".upper())
        return fallback if v is None else int(v)

    def getfloat(self, section, key, fallback=None, **_):
        v = os.environ.get(f"AIRFLOW__{section}__{key}".upper())
        return fallback if v is None else float(v)


conf = _Conf()


def apply_defaults(fn):
    return fn


Context = dict


def _render_deep(ctx, v):
    if isinstance(v, str):
        return render(ctx, v) if "{{" in v or "{%" in v else v
    if isinstance(v, (list, tuple)):
        return type(v)(_render_deep(ctx, x) for x in v)
    if isinstance(v, dict):
        return {k: _render_deep(ctx, x) for k, x in v.items()}
    return v


def run_operator(op, ctx):
    """Render the operator's template fields (as Airflow does before execute) and run it with the rebuilt task context."""
    op.render_template_fields(ctx)
    op._af_ctx = ctx
    try:
        if type(op).execute is BaseOperator.execute and getattr(op, "start_trigger_args", None) is not None:
            return op._run_start_trigger(ctx)
        return op.execute(ctx)
    except _TaskDeferred as d:
        return d.result


def af_data(x):
    """The value a downstream task sees: None for a skipped task, the chosen ids for a branch, the flag for a short-circuit."""
    if isinstance(x, (Skipped, Failed, UpstreamFailed)):
        return None
    if isinstance(x, _BranchStr):
        return str(x)
    if isinstance(x, _BranchList):
        return list(x)
    return x
'''
exec(ITEM_SRC)           # item_key is also used at conversion time, so the converter and the generated runtime share one definition
RUNTIME += ITEM_SRC + GATE_SRC


RUNTIME += P.PROVIDER_RUNTIME
import inspect as _inspect                 # noqa: E402 (the BTEQ control-flow loop the converter tests is the one the generated steps run)
RUNTIME += "\n\n" + _inspect.getsource(BQ.run_program).replace("def run_program(", "def bteq_run(", 1)
RUNTIME += K.RUNTIME
RUNTIME += IS.RUNTIME
RUNTIME += DI.RUNTIME
# depends_on_past: the library's VERIFIED step-event check, embedded from reference/rewrite-patterns/depends_on_past.py (index.json is read now, so a refined library is picked up);
# `previous_run_failed` is the library's own function, the wrapper only turns it into Airflow's wording.
DOP_GUARD = PE.status("depends_on_past", "STEP_FAILURE") == "VERIFIED"      # emitted only while the library still says VERIFIED; otherwise the old degraded caveat
RUNTIME += ("\n\n" + PE.pull("depends_on_past", ["_latest_id", "previous_run_failed"]) if DOP_GUARD else "\n\nprevious_run_failed = None") + '''

def af_bash_command(ctx, fn):
    """`bash_command=fn`: Airflow calls fn(context=, jinja_env=) when it renders the task's fields and runs what it returns (a string; the result is not rendered again)."""
    import jinja2
    from jinja2.sandbox import SandboxedEnvironment
    token = _AF_CTX.set(ctx)
    try:
        out = fn(context=ctx, jinja_env=SandboxedEnvironment(undefined=jinja2.StrictUndefined, extensions=["jinja2.ext.do"]))
    finally:
        _AF_CTX.reset(token)
    if not isinstance(out, str):
        raise TypeError(f"the bash_command function {fn.__name__} returned {type(out).__name__}, not a command string (Airflow fails the task the same way)")
    return out


def af_hook(ctx, fn, kind, *result):
    """An operator's pre_execute(context) / post_execute(context, result): called with the rebuilt task context; outlet_events set inside are written as metadata on the asset."""
    token = _AF_CTX.set(ctx)
    try:
        fn(ctx, *result)
    finally:
        _AF_CTX.reset(token)
    if "outlet_events" in ctx:
        ctx["outlet_events"].flush()


def af_failed_steps(context, names):
    """The step names (own step: ``""``; others are siblings of it: an op of the same graph, or an asset step given as its key path) that failed in their latest run: a STEP_FAILURE newer than the last STEP_SUCCESS, or a materialization with airflow/state failed or upstream_failed (a graph op that failed is a successful step with that state)."""
    ctx = getattr(context, "op_execution_context", context)
    own = ctx.get_step_execution_context().step.key
    prefix = own.rsplit(".", 1)[0] + "." if "." in own else ""
    keys = {n: (own if n == "" else prefix + ("__".join(n) if isinstance(n, (list, tuple)) else n)) for n in names}

    def last(event_type):
        out = {}
        for r in ctx.instance.get_event_records(dg.EventRecordsFilter(event_type=event_type), limit=1000, ascending=False):
            out.setdefault(r.event_log_entry.step_key, r)
        return out
    fails, oks, mats = last(dg.DagsterEventType.STEP_FAILURE), last(dg.DagsterEventType.STEP_SUCCESS), last(dg.DagsterEventType.ASSET_MATERIALIZATION)

    def failed(k):
        """a graph op that failed is a SUCCESSFUL step whose materialization says airflow/state failed or upstream_failed (the failure-aware rejoin); a plain failed step is a STEP_FAILURE newer than its last success."""
        if k in fails and fails[k].storage_id > (oks[k].storage_id if k in oks else 0):
            return True
        if k in mats:
            m = mats[k].asset_materialization
            st = (m.metadata.get("airflow/state") if m else None)
            return getattr(st, "value", st) in ("failed", "upstream_failed")
        return False
    return [("this task" if n == "" else (n if isinstance(n, str) else "/".join(n))) for n, k in keys.items() if failed(k)]


def af_depends_on_past_partition(context):
    """depends_on_past=True on a time-partitioned asset (catchup=True as partitions): the previous partition of this asset must be materialized. Airflow WAITS for the previous run's
    instance; here the step FAILS (the asset's self-dependency also makes a backfill run the partitions in order). The first partition goes ahead."""
    pd_ = context.assets_def.partitions_def
    w = context.partition_time_window
    first = pd_.get_first_partition_window()
    if first is None or w.start <= first.start:
        return
    prev = pd_.get_partition_key_for_timestamp(w.start.timestamp() - 1)
    if prev not in context.instance.get_materialized_partitions(context.asset_key):
        raise dg.Failure(description=f"depends_on_past: the previous partition {prev} of {context.asset_key.to_user_string()} is not materialized")


def af_depends_on_past(context, downstream=(), graph=False):
    """depends_on_past=True (and wait_for_downstream=True: the direct downstream tasks too): Airflow WAITS until the previous run's instance succeeded or was skipped; here the step FAILS when that earlier step
    failed (waits become fails). A first run, or a run after a success, goes ahead."""
    if graph:
        if af_failed_steps(context, [""]):
            raise dg.Failure(description="depends_on_past: the previous run of this task did not succeed")
    elif previous_run_failed(context):
        raise dg.Failure(description="depends_on_past: the previous run of this task did not succeed")
    if downstream:
        blocked = af_failed_steps(context, list(downstream))
        if blocked:
            raise dg.Failure(description=f"wait_for_downstream: the previous run's downstream task(s) {', '.join(blocked)} did not succeed")
'''


def source_remap(ir: dict[str, Any], specs: list[str]) -> list[tuple[str, str]]:
    """`--source-root` values as (old prefix, new prefix) pairs; a bare NEW maps the IR's single recorded root."""
    out: list[tuple[str, str]] = []
    for sp in specs:
        if "=" in sp:
            old, new = sp.split("=", 1)
        else:
            roots = ir.get("source_roots") or []
            if len(roots) != 1:
                raise SystemExit(f"--source-root {sp!r} has no OLD= part and the IR records {len(roots)} source roots ({roots}): write OLD=NEW")
            old, new = roots[0], sp
        out.append((old.rstrip("/"), str(Path(new).expanduser().resolve())))
    return sorted(out, key=lambda kv: -len(kv[0]))


def remap_paths(node: Any, remap: list[tuple[str, str]]) -> Any:
    """Every string value that is a path under an old root, rewritten under the new one (source text, which has newlines, is left alone)."""
    if isinstance(node, dict):
        return {k: remap_paths(v, remap) for k, v in node.items()}
    if isinstance(node, list):
        return [remap_paths(v, remap) for v in node]
    if isinstance(node, str) and "\n" not in node:
        for old, new in remap:
            if node == old or node.startswith(old + "/"):
                return new + node[len(old):]
    return node


def under(base: Path, rel: str) -> Path:
    """`base / rel`, refusing a path that resolves outside `base` (a generated file name built from a DAG or task id must never leave the output folder)."""
    dest = (base / rel).resolve()
    if not dest.is_relative_to(base.resolve()):
        raise Defer(f"generated file {rel!r} would be written outside the output folder")
    return dest


def _unsafe_source_key(f: str) -> bool:
    parts = f.replace("\\", "/").split("/")
    return "\\" in f or "\x00" in f or ".." in parts


def materialize_embedded_sources(ir: dict[str, Any]) -> tuple[int, list[tuple[str, str]], str] | None:
    """The IR embeds the text of the source files (`source_files`, written by airflow_ir.py). When those paths do not exist here and `--source-root` did not fix them, write the missing ones under a temporary
    folder (same layout) and return (count, [(old root, new root) pairs], folder): the converter then reads, and vendors, them from there. None when nothing is missing or nothing is embedded."""
    sf = ir.get("source_files") or {}
    gone = {f: t for f, t in sf.items() if os.path.isabs(f) and not os.path.exists(f)}
    if not gone:
        return None
    import tempfile
    bad = [f for f in gone if _unsafe_source_key(f)]
    if bad:                                                           # the IR can come from --merge-runtime or a third party: a key must stay under the temp folder
        raise SystemExit(f"convert_ir: the IR's source_files has {len(bad)} key(s) that would write outside the temporary folder (a `..` part, a backslash or a NUL), e.g. {bad[0]!r}; "
                         "refusing to materialize any embedded source. Re-extract the IR with static_ir.py / airflow_ir.py.")
    base = Path(tempfile.mkdtemp(prefix="ir_sources_"))
    base_r = base.resolve()
    for f, t in gone.items():
        dest = (base / f.lstrip("/")).resolve()
        if not dest.is_relative_to(base_r):
            raise SystemExit(f"convert_ir: source_files key {f!r} resolves outside {base}; refusing.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(t, encoding="utf-8")
    roots = [r for r in (ir.get("source_roots") or []) if any(f == r or f.startswith(r.rstrip("/") + "/") for f in gone)]
    pairs = [(r, str(base / r.lstrip("/"))) for r in roots]
    return len(gone), pairs, str(base)


def missing_sources(ir: dict[str, Any]) -> tuple[int, int, list[str]]:
    """(absolute source files the IR names that do not exist, how many it names, the missing paths)."""
    seen: set[str] = set()

    def walk(n: Any) -> None:
        if isinstance(n, dict):
            f = n.get("file")
            if isinstance(f, str) and os.path.isabs(f) and ("source" in n or "source_error" in n):
                seen.add(f)
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(ir.get("dags") or [])
    gone = sorted(f for f in seen if not os.path.exists(f))
    return len(gone), len(seen), gone


def pin_requirements(reqs: list[str], ir: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    """(requirement lines, the ones pinned to a version the IR recorded, the ones left unpinned). A requirement that already has a version specifier or is a dagster package keeps its form; a plain module or
    distribution name is looked up in the packages installed where the IR was extracted (airflow_ir.py records them) and written as `distribution==version`."""
    rec = ir.get("package_versions") or {}
    pk = {k.lower().replace("_", "-"): (k, v) for k, v in (rec.get("packages") or {}).items()}
    mods = rec.get("module_dists") or {}
    lines: list[str] = []
    pinned: list[str] = []
    loose: list[str] = []
    for r in reqs:
        base = re.split(r"[<>=!~\[ ;]", r, 1)[0]
        if base != r or base.startswith("dagster"):
            lines.append(r)
            continue
        dist = mods.get(base) or base
        hit = pk.get(dist.lower().replace("_", "-"))
        if hit:
            lines.append(f"{hit[0]}=={hit[1]}")
            pinned.append(f"{hit[0]}=={hit[1]}")
        else:
            lines.append(r)
            loose.append(r)
    return lines, pinned, loose


SMOKE_IMPORT = r"""
import importlib, json, sys
out = {}
for name in sys.argv[1:]:
    try:
        importlib.import_module(name)
        out[name] = None
    except BaseException as e:
        out[name] = [type(e).__name__, str(e)[:400]]
print("SMOKE_JSON" + json.dumps(out))
"""


def _exec_guard() -> Any:
    here = str(Path(__file__).resolve().parent)
    for d in (here, os.path.join(here, "parity")):
        if d not in sys.path:
            sys.path.append(d)
    import exec_guard
    return exec_guard


def smoke_import(out_dir: Path, report: dict[str, Any]) -> list[str]:
    """Only under the opt-in (`--smoke-import --execute`): the child is started with a scrubbed environment and the exec_guard (loopback-only network, HOME moved, tool shims). Import every generated Python module in a subprocess (one module's import error takes down every DAG of a Dagster code location, and a converted DAG must not hide one). Records `import_check` on each DAG
    of the report; a missing third-party library is a warning (install it), any other exception (NameError, ImportError of a name, SyntaxError, a failure in module-level code) is a failure: the DAG gets a
    `stub` caveat (so plan.py and cutover.py do not count it as clean) and its module is returned. Component outputs are not Python modules and are not imported."""
    import subprocess
    import sys as _sys
    pkg_dir = out_dir.resolve().parent
    mods = {dag_id: f"{pkg_dir.name}.{out_dir.name}.{safe(dag_id)}" for dag_id, v in report["dags"].items() if v["status"] == "converted" and (out_dir / f"{safe(dag_id)}.py").exists()}
    mods.update({dag_id: f"{pkg_dir.name}.{out_dir.name}.{safe(dag_id)}.{safe(dag_id)}" for dag_id, v in report["dags"].items()      # a whole-Python DAG of the components output: defs/<dag>/<dag>.py
                 if v["status"] == "converted" and dag_id not in mods and (out_dir / safe(dag_id) / f"{safe(dag_id)}.py").exists()})
    if not mods:
        return []
    EG = _exec_guard()
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    EG.scrub_env(env)                                                    # importing a generated module runs its top-level code and the DAG's own modules: no credentials, and (child_env) no non-loopback network
    env = EG.child_env(env)
    try:
        r = subprocess.run([_sys.executable, "-c", SMOKE_IMPORT, *mods.values()], capture_output=True, text=True, cwd=str(pkg_dir.parent), env={**env, "PYTHONPATH": os.pathsep.join([str(pkg_dir.parent), env.get("PYTHONPATH", "")])}, timeout=600, encoding="utf-8")
        line = next((ln for ln in r.stdout.splitlines() if ln.startswith("SMOKE_JSON")), None)
        results = json.loads(line[len("SMOKE_JSON"):]) if line else {}
    except (subprocess.TimeoutExpired, OSError, ValueError) as e:
        print(f"WARNING: could not smoke-import the generated modules ({type(e).__name__}: {e})", file=_sys.stderr)
        return []
    broken: list[str] = []
    for dag_id, mod in mods.items():
        res = results.get(mod, ["Unchecked", "the check did not report"])
        if res is None:
            report["dags"][dag_id]["import_check"] = {"module": ".".join(mod.split(".")[1:]), "ok": True}
            continue
        etype, msg = res
        missing = etype in ("ModuleNotFoundError",) and "No module named" in msg
        report["dags"][dag_id]["import_check"] = {"module": ".".join(mod.split(".")[1:]), "ok": False, "kind": "missing-library" if missing else "import-error", "error": f"{etype}: {msg}"}
        if missing:
            print(f"WARNING: {mod} could not be imported here: {etype}: {msg} (install it in the project environment; converted_requirements.txt lists what the converter knows)", file=_sys.stderr)
            continue
        broken.append(mod)
        report["dags"][dag_id]["caveats"].append({"task": "", "kind": "stub", "residual": "import", "reason": f"the generated module {mod} raises on import ({etype}: {msg}); one failing module takes down every DAG of the Dagster code location"})
        print(f"\n*** IMPORT FAILED: {mod}: {etype}: {msg}\n*** this module raises when Dagster loads the code location, which takes down EVERY DAG of the location; the DAG is NOT clean (see its caveat in the report)", file=_sys.stderr)
    if broken:
        print(f"\n*** {len(broken)} generated module(s) fail to import: {', '.join(broken)}", file=_sys.stderr)
    return broken


def main(argv: list[str] | None = None) -> int:
    REG_RESOURCES.clear()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ir", type=Path)
    ap.add_argument("--out-dir", type=Path, required=True, help="the project's defs directory (src/<pkg>/defs)")
    ap.add_argument("--report", type=Path, default=Path("conversion_report.json"))
    ap.add_argument("--mapping", choices=["graph", "partitions"], default="graph",
                    help="dynamic task mapping: dynamic outputs in one graph asset (default; keeps one run, reduce steps and all-or-nothing) "
                         "or partitions (leaf mapped tasks become independently runnable partitions)")
    ap.add_argument("--dataset-keys", choices=["path", "script-orchestrator"], default="path",
                    help="how Airflow Dataset/Asset names become Dagster asset keys: path parts (s3/bucket/a/b), or the flat airflow_dataset_<name> keys "
                         "the script_orchestrator component uses, so both tools produce the same lineage")
    ap.add_argument("--catchup", choices=["defer", "ignore", "partitions"], default="defer",
                    help="catchup=True runs every interval missed since start_date (it is the default in Airflow 2 when the DAG does not say): defer the DAG (default), "
                         "convert it and say in the report that history is not replayed (ignore), or make its assets time partitions from start_date, aligned to the cron, "
                         "with a backfill plan for the history (partitions; hourly, daily, weekly and monthly crons)")
    ap.add_argument("--caveats", choices=["off", "raise", "skip"], default="raise",
                    help="a task whose callable or arguments cannot be translated (it uses the Airflow API, an unrecognised import, a template the runtime does not rebuild) "
                         "becomes a marked stub and the DAG still converts: raise (default) makes the stub fail with an AIRFLOW-CAVEAT message when it runs, "
                         "skip makes it return nothing, off defers the whole DAG with the reason")
    ap.add_argument("--sensor-triggers", choices=["auto", "split", "off"], default=os.environ.get("AIRFLOW_MIGRATION_SENSOR_TRIGGERS", "auto"),
                    help="auto (default): a cron-scheduled DAG whose root tasks are all sensors (S3, GCS, file, SQL, HTTP, date-time) is started by a Dagster sensor that checks them for each tick, "
                         "instead of a schedule whose run polls; split: that, and a DAG whose sensors come after other tasks becomes two jobs, the second started by a sensor once the "
                         "first run succeeded and the sensors are met (no worker waits); off: always the schedule and the in-run poll")
    ap.add_argument("--service-calls", choices=["registry", "shims"], default=os.environ.get("AIRFLOW_MIGRATION_SERVICE_CALLS", "registry"),
                    help="registry (default): in generated Python, a service-calling operator with a registry resource plan (Databricks jobs and SQL, HTTP, SQL, SMTP, Slack, SSH, Lambda, Spark, ...) "
                         "calls that registry resource (defs/registry_resources/defs.yaml); shims: the plain-Python shims of provider_ops.py, as before")
    ap.add_argument("--output", choices=["python", "components"], default=os.environ.get("AIRFLOW_MIGRATION_OUTPUT", "components"),
                    help="components (default): a folder per DAG, defs/<dag>/, with components/defs.yaml (one registry component per task that has a component form, and the schedule) "
                         "and <dag>_steps.py for the tasks that do not (a DAG with no component form at all is defs/<dag>/<dag>.py); the report says per task which it is and why. "
                         "python: generated Python only, one defs/<dag>.py per DAG (also AIRFLOW_MIGRATION_OUTPUT=python)")
    ap.add_argument("--scaffold", action="store_true",
                    help="make the output folder's parent a Dagster project if it is not one yet: pyproject.toml ([tool.dg] project, dagster-community-components>=0.10.328, dagster-dg-cli), "
                         "<package>/__init__.py, <package>/definitions.py (load_from_defs_folder) and tests/__init__.py, in the shape `create-dagster project` writes; existing files are never overwritten. "
                         "Use with --out-dir <project>/src/<package>/defs")
    ap.add_argument("--dbt-dir", default="dbt", help="where the dbt projects of converted Cosmos DAGs are expected, relative to the package (default dbt): the converter "
                    "writes components that point at <package>/<dbt-dir>/<project name>; it does not copy the projects")
    ap.add_argument("--granularity", choices=["task", "product"], default="product",
                    help="product (default): an asset is a data product. A step whose value feeds only one downstream task, with no outlets and no restart need of its own, "
                         "is folded into that task's asset as plain Python; EmptyOperators are glue; the report's `granularity` section lists the decision and reason for every task. "
                         "task (fallback): one asset per Airflow task, the faithful form")
    ap.add_argument("--partition-start", default="2025-01-01", help="where time-partitioned assets begin (Airflow's partitions have no start date)")
    ap.add_argument("--provided-tools", default="", metavar="A,B,C", help="programs the Dagster code location's image has, added to the defaults of shell_check.py (a BashOperator / SSHOperator command that calls any other program gets a degraded caveat naming it); also AIRFLOW_MIGRATION_PROVIDED_TOOLS")
    ap.add_argument("--return-all", action="store_true", help="return every Python task's value (stored by the IO manager), for parity runs")
    ap.add_argument("--dbt-project", action="append", default=[], metavar="OLD=NEW",
                    help="a local copy of a dbt project that BashOperator `dbt ...` commands name (OLD, the directory on the Airflow worker), with target/manifest.json from `dbt parse`: "
                         "a chain of dbt tasks over it becomes one DbtProjectComponent (per-model assets, tests as asset checks) instead of one dbt_command_asset per command (repeatable)")
    ap.add_argument("--source-root", action="append", default=[], metavar="[OLD=]NEW",
                    help="the IR records absolute source paths (and `source_roots`, the folders they live under) from the machine that extracted it; when the DAG sources are somewhere else now "
                         "(extracted in a container at /opt/airflow/dags, converting on the host), remap them: `--source-root /opt/airflow=/home/me/project` (repeatable; a bare NEW maps the IR's single recorded root)")
    ap.add_argument("--copy-local-modules", action="store_true",
                    help="copy the project's own helper packages (`include/`, `utils/`) into project_modules/ even when some of their files import Airflow: those files are left out and listed (default: a package is copied only when none of its files import Airflow). "
                         "Copying is otherwise automatic for plain modules; this widens it to the plain files of mixed packages")
    ap.add_argument("--smoke-import", action="store_true", help="OPT-IN, needs --execute: at the end, import every generated Python module in a guarded subprocess (a module that raises on import takes down the whole code location, so the run "
                    "reports it loudly and exits 3). Importing runs the module's top-level code and the DAG's own modules it pulls in, so it is off by default; the default run executes nothing")
    ap.add_argument("--no-smoke-import", action="store_true", help="accepted and ignored (the import check is off unless --smoke-import is given)")
    _exec_guard().add_args(ap)
    a = ap.parse_args(argv)
    if a.smoke_import:
        rc = _exec_guard().activate(a, "convert_ir.py --smoke-import", "imports every generated module (its top-level code and the DAG's local modules it pulls in)")
        if rc is not None:
            return rc
    if a.provided_tools:
        SH.set_provided_tools([*os.environ.get("AIRFLOW_MIGRATION_PROVIDED_TOOLS", "").split(","), *a.provided_tools.split(",")])
    global RETURN_ALL, MAP_MODE, AF_MAJOR, DATASET_KEYS, CATCHUP, CAVEATS, OUTPUT, DBT_DIR, GRANULARITY, SERVICE_CALLS, SENSOR_TRIGGERS
    GRANULARITY = a.granularity
    DBT_DIR = a.dbt_dir
    DF.PROJECTS.clear()
    DF.PROJECTS.update(dict(x.split('=', 1) for x in a.dbt_project if '=' in x))
    OUTPUT = a.output
    SERVICE_CALLS = a.service_calls
    SENSOR_TRIGGERS = a.sensor_triggers
    CAVEATS = a.caveats
    RETURN_ALL = a.return_all
    MAP_MODE = a.mapping
    DATASET_KEYS = a.dataset_keys
    CATCHUP = a.catchup
    ir = json.loads(a.ir.read_text(encoding="utf-8"))
    remap = source_remap(ir, a.source_root)
    if remap:
        ir = remap_paths(ir, remap)
        ir["source_files"] = {remap_paths(k, remap): v for k, v in (ir.get("source_files") or {}).items()}       # the embedded texts are keyed by path: keyed by the new paths now
    embedded = materialize_embedded_sources(ir)
    if embedded:
        ir = remap_paths(ir, embedded[1])
        print(f"note: {embedded[0]} source file(s) the IR points at do not exist here; they were rebuilt from the text the IR embeds under {embedded[2]} (no --source-root needed). "
              "Paths in the generated code that name a DAG file (`_AF_DAG_FILE`) point there: set AIRFLOW_DAG_FILE where it matters, or pass --source-root to point at a real checkout instead.", file=sys.stderr)
    missing = missing_sources(ir)
    if missing[1] and missing[0] == missing[1]:
        print(f"ERROR: none of the {missing[1]} source file(s) the IR points at exist here (first: {missing[2][0]}); the IR was extracted on another machine or in a container.\n"
              f"       Pass --source-root OLD=NEW (the IR's recorded roots: {ir.get('source_roots') or 'none recorded'}) so the converter can re-read the sources; "
              "every DAG would otherwise be deferred with FileNotFoundError.", file=sys.stderr)
        return 2
    if missing[0]:
        print(f"WARNING: {missing[0]} of {missing[1]} source file(s) the IR points at do not exist here (e.g. {missing[2][0]}): the DAGs that use them are deferred; --source-root OLD=NEW remaps a moved tree", file=sys.stderr)
    ir["dags"] = sorted(ir["dags"], key=lambda d: (d["dag_id"], str(d.get("file"))))        # the IR's DAG order must not change the output (producer collisions, file layout)
    VENDORED[0] = False
    COPY_LOCAL_PARTIAL[0] = a.copy_local_modules
    LOCAL_EXCLUDED.clear()
    LOCAL_REWRITTEN.clear()
    RUNTIME_MODULE[0] = f"{a.out_dir.parent.name}.runtime"
    PARTITION_START_SET = a.partition_start
    globals()["PARTITION_START"] = PARTITION_START_SET
    build_partition_catalog(ir)
    build_task_catalog(ir)
    build_xdag_targets(ir)
    global ALL_DAG_IDS, TASK_TYPES
    ALL_DAG_IDS = {d["dag_id"] for d in ir["dags"]}
    TASK_TYPES = {(d["dag_id"], t["task_id"]): t["type"] for d in ir["dags"] for t in d["tasks"]}
    _m = re.match(r"(\d+)", str(ir.get("airflow_version") or ""))
    AF_MAJOR = int(_m.group(1)) if _m else 2
    a.out_dir.mkdir(parents=True, exist_ok=True)
    if a.scaffold:
        made = scaffold_project(a.out_dir)
        if made:
            print(f"scaffold: wrote {', '.join(made)}", file=sys.stderr)
    PKG_DIR[0] = a.out_dir.resolve().parent
    TRIGGER_TARGETS.clear()
    TRIGGER_TARGETS.update(str((t.get("args") or {}).get("trigger_dag_id") if t["type"] == "TriggerDagRunOperator" else (t.get("args") or {}).get("external_dag_id"))
                           for d in ir["dags"] for t in d["tasks"] if t["type"] in ("TriggerDagRunOperator", "ExternalTaskSensor"))
    IR_DAGS.clear()
    IR_DAGS.update({d['dag_id']: d for d in ir['dags']})
    SCHEDULED_DAGS.clear()
    SCHEDULED_DAGS.update(d["dag_id"] for d in ir["dags"] if str((d.get("timetable") or {}).get("kind") or "").startswith(("cron", "delta")))
    root_ = next((p for p in [a.out_dir.resolve(), *a.out_dir.resolve().parents] if (p / "pyproject.toml").exists() or (p / "dg.toml").exists()), a.out_dir.resolve().parent)
    rel_ = os.path.relpath(a.out_dir.resolve().parent, root_)
    K.PACKAGE_REL = "" if rel_ == "." else rel_.replace(os.sep, "/")           # the package directory relative to the Dagster project root
    (a.out_dir / "__init__.py").touch()
    _v = re.match(r"(\d+)\.(\d+)", str(ir.get("airflow_version") or ""))
    iso = bool(_v) and (int(_v.group(1)), int(_v.group(2))) < (2, 8)
    (a.out_dir.parent / "runtime.py").write_text(RUNTIME.replace("AF_ISO_DT = False", f"AF_ISO_DT = {iso}", 1).replace("AF_RT_MAJOR = 2", f"AF_RT_MAJOR = {AF_MAJOR}", 1).replace('DATASET_KEYS_MODE = "path"', f'DATASET_KEYS_MODE = "{DATASET_KEYS}"', 1).replace('DBT_DIR = "dbt"', f'DBT_DIR = {DBT_DIR!r}', 1), encoding="utf-8")
    note = ("Schedule semantics: tasks converted here use no date values, so a plain cron schedule is exact for Airflow 3 "
            "(trigger timetable) and Airflow 2 (data-interval timetable).")
    report: dict[str, Any] = {"airflow_version": ir.get("airflow_version"), "dataset_keys": DATASET_KEYS, "dags": {}}
    produced: dict[str, str] = {}
    IS.reset()
    resources: set[str] = set()
    sf_resources: set[str] = set()
    prov_conns: dict[str, str] = {}
    external: set[str] = set()
    ext_writes: dict[str, list[list[str]]] = {}                # external object or table -> the converted assets that write it (lineage only)
    import migration_status as MS
    _st = MS.current().phase("convert", total=len(ir["dags"]), done=0, stubbed=0, deferred=0)
    collisions = name_collisions(ir["dags"])
    for _i, dag in enumerate(ir["dags"]):
        _st.update(done=_i, current=dag["dag_id"])
        name = safe(dag["dag_id"])
        if dag["dag_id"] in collisions:
            report["dags"][dag["dag_id"]] = {"status": "deferred", "reason": collisions[dag["dag_id"]]}
            continue
        try:
            ir_tasks_ = [(t_["task_id"], t_["type"]) for t_ in dag["tasks"]]          # before any fold: every Airflow task is counted in the components report
            dag = fold_databricks_workflows(dag)
            if OUTPUT == "components":
                dag = collapse_for_components(dag, note, produced)
            elif SERVICE_CALLS == "registry":
                dag = collapse_for_python(dag, note, produced)
            if WF_NOTES.get(dag["dag_id"]):                 # said in the report with the lifecycle notes (both routes read COLLAPSE_NOTES)
                COLLAPSE_NOTES[dag["dag_id"]] = [*WF_NOTES[dag["dag_id"]], *COLLAPSE_NOTES.get(dag["dag_id"], [])]
            code, summary = convert_dag(dag, note, produced)
            compile(code, name, "exec")
            for rel, text in (summary.get("cosmos_files") or {}).items():       # dbt components (defs/<dag>_dbt*/defs.yaml) and generated profiles
                dest = under(a.out_dir, rel[len("defs/"):]) if rel.startswith("defs/") else under(a.out_dir.parent, rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text, encoding="utf-8")
            summary = {**summary, "cosmos_files": sorted((summary.get("cosmos_files") or {}))}
            for mod_, src_ in (summary.get("local_module_files") or {}).items():        # the project's own helper modules the copied code imports: vendored so the conversion runs on its own
                vend = a.out_dir.parent / "project_modules"
                vend.mkdir(exist_ok=True)
                if Path(src_).is_dir():
                    shutil.copytree(src_, vend / mod_, dirs_exist_ok=True, ignore=lambda d, names: [n for n in names if n in ("__pycache__",) or n.endswith(".pyc") or str(Path(d) / n) in LOCAL_EXCLUDED])
                    for f_, t_ in LOCAL_REWRITTEN.items():
                        if Path(f_).is_relative_to(Path(src_)):
                            (vend / mod_ / Path(f_).relative_to(Path(src_))).write_text(t_, encoding="utf-8")
                else:
                    shutil.copy2(src_, vend / f"{mod_}.py")
                    if str(src_) in LOCAL_REWRITTEN:
                        (vend / f"{mod_}.py").write_text(LOCAL_REWRITTEN[str(src_)], encoding="utf-8")
                VENDORED[0] = True
            for rel, text in (summary.get("external_files") or {}).items():          # wrapper scripts of tasks run through Pipes (external_python/<dag>__<task>.py), next to runtime.py
                compile(text, rel, "exec")
                dest = under(a.out_dir.parent, rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text, encoding="utf-8")
            summary = {**summary, "external_files": sorted((summary.get("external_files") or {}))}
            comp = component_files(dag, summary, a.out_dir.parent.name, code) if OUTPUT == "components" and not summary.get("cosmos") and not summary.get("cosmos_steps") else None
            if comp:
                files, over = comp
                if files:
                    (a.out_dir / name).mkdir(parents=True, exist_ok=True)
                    (a.out_dir / name / "__init__.py").touch()
                for rel, text in files.items():
                    if rel.endswith(".yaml"):
                        check_yaml_templates(rel, text)
                    dest = under(a.out_dir.parent, rel)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(text, encoding="utf-8")
                    if rel.startswith("callables/"):
                        (dest.parent / "__init__.py").touch()
                ctypes_ = sorted({ln.split('dagster_community_components.')[1] for t_ in files.values() for ln in t_.splitlines() if ln.startswith('type: dagster_community_components.')})
                summary = {"resource_types": [], "registry_resources": [], "registry_resource_env": {}, **summary, **over,
                           "converted_with_component": any(rel.endswith("/components/defs.yaml") for rel in files), "component_types": ctypes_,
                           "files": sorted(rel for rel in files if rel.startswith(f"defs/{name}/"))}
                done_ = set(summary.get("component_tasks") or []) | set(summary.get("python_tasks") or {})
                summary["python_tasks"] = {**(summary.get("python_tasks") or {}), **{t_: "folded into another Python step of this DAG (a Dataproc cluster lifecycle or a Databricks workflow group; see the caveats)"
                                                                                    for t_, ty_ in ir_tasks_ if t_ not in done_ and ty_ not in ELIDED}}
                summary["elided_tasks"] = [t_ for t_, ty_ in ir_tasks_ if ty_ in ELIDED]
            else:
                if OUTPUT == "components":                   # the whole DAG is Python, in its own folder like every other DAG: defs/<dag>/<dag>.py
                    (a.out_dir / name).mkdir(parents=True, exist_ok=True)
                    (a.out_dir / name / "__init__.py").touch()
                    (a.out_dir / name / f"{name}.py").write_text(nest_relative_imports(code), encoding="utf-8")
                else:
                    (a.out_dir / f"{name}.py").write_text(code, encoding="utf-8")
                summary = {**summary, "output": "python", "converted_with_component": False}
                if OUTPUT == "components":
                    summary["output_reason"] = (COMPONENT_REFUSALS.get(dag["dag_id"]) or ("dbt / Cosmos DAG: converted to dbt components and Python" if summary.get("cosmos") or summary.get("cosmos_steps") else "no component form"))
                    summary["component_tasks"] = []
                    summary["python_tasks"] = {t_: "the whole DAG stays Python: " + summary["output_reason"] for t_, ty_ in ir_tasks_ if ty_ not in ELIDED}
                    summary["elided_tasks"] = [t_ for t_, ty_ in ir_tasks_ if ty_ in ELIDED]
                    summary["files"] = [f"defs/{name}/{name}.py"]
                if COLLAPSE_NOTES.get(dag["dag_id"]):      # a Dataproc lifecycle the gate kept (or a fold refused): said in the report
                    summary["caveats"] = [*(summary.get("caveats") or []), *COLLAPSE_NOTES[dag["dag_id"]]]
                ti = summary.pop("test_info", None)
                if ti:                                           # a pytest file per converted DAG (see gen_tests.py)
                    pkg_dir = a.out_dir.resolve().parent
                    tests_root = root_ if root_ != pkg_dir else pkg_dir.parent
                    (tests_root / "tests").mkdir(exist_ok=True)
                    tfile = tests_root / "tests" / f"test_{name}.py"
                    tfile.write_text(G.render({**ti, "module": f"{pkg_dir.name}.{a.out_dir.name}.{name}" + (f".{name}" if OUTPUT == "components" else "")}), encoding="utf-8")
                    summary = {**summary, "generated_tests": {"file": f"tests/{tfile.name}", "functions": 5 if ti["materialize_skip"] is None else 5, "materializes": ti["materialize_skip"] is None,
                                                             "materialize_skip_reason": ti["materialize_skip"], "needs_shell": ti["needs_shell"]}}
            summary.pop("test_info", None)
            report["dags"][dag["dag_id"]] = {"status": "converted", **summary}
            if CAVEATS != "off":                                 # scripts the commands run by path are copied into the package (refusing `..` and links that leave the folder); Jinja statements in template files
                sc_cav, sc_files = SF.copy_scripts(dag, ir.get("source_roots") or [], a.out_dir.parent)
                sc_cav += SF.jinja_statement_caveats(dag)
                if sc_cav:
                    report["dags"][dag["dag_id"]]["caveats"] = [*report["dags"][dag["dag_id"]].get("caveats", []), *sc_cav]
                if sc_files:
                    report["dags"][dag["dag_id"]]["scripts_copied"] = sc_files
            resources |= set(summary["resources"])
            sf_resources |= set(summary["snowflake_resources"])
            for c_, k_ in (summary.get("provider_connections") or {}).items():
                if not (prov_conns.get(c_) in P.RESOURCE_KINDS and k_ not in P.RESOURCE_KINDS):
                    prov_conns[c_] = k_
            external |= set(summary["external"])
            for k_, v_ in (summary.get("external_writes") or {}).items():
                ext_writes.setdefault(k_, []).extend(v_)
        except Defer as e:
            report["dags"][dag["dag_id"]] = {"status": "deferred", "reason": str(e)}
        except SyntaxError as e:
            report["dags"][dag["dag_id"]] = {"status": "deferred", "reason": f"generated code did not compile: {e.msg} (generated line {e.lineno}: {(e.text or '').strip()[:160]})"}
        except Exception as e:                       # a converter bug must show up as a named deferral, never a crash or a silent skip
            report["dags"][dag["dag_id"]] = {"status": "deferred", "reason": f"CONVERTER ERROR {type(e).__name__}: {e}"}
    if REG_RESOURCES:                                # one file for every registry resource, so two DAGs that use one connection do not register its key twice
        d_ = a.out_dir / "registry_resources"
        d_.mkdir(parents=True, exist_ok=True)
        reg_text_ = ("\n---\n".join(f"type: dagster_community_components.{typ_}\nattributes:\n  resource_key: {json.dumps(k_)}\n" + "".join(f"  {ak}: {json.dumps(av)}\n" for ak, av in at_.items())
                                                      for k_, (typ_, at_) in sorted(REG_RESOURCES.items())))
        check_yaml_templates("defs/registry_resources/defs.yaml", reg_text_)
        (d_ / "defs.yaml").write_text(reg_text_, encoding="utf-8")
    owned = {"/".join(k) for v in report["dags"].values() if v["status"] == "converted" for k in [*v["keys"], *v.get("catalog_keys", [])]}
    ext = sorted(e for e in external if e not in owned)
    lib_res = {c: k for c, k in prov_conns.items() if k in P.RESOURCE_KINDS}
    if resources or sf_resources or lib_res:
        lines = ['"""Airflow connections become resources under the same key (credentials from the environment)."""',
                 "import dagster as dg"]
        if resources:
            lines.append("from dagster_aws.s3 import S3Resource")
        if sf_resources:
            lines.append("from dagster_snowflake import SnowflakeResource")
        lines += sorted({P.RESOURCE_KINDS[k]["import"] for k in lib_res.values()})
        by_conn = {**{c: CN.resource_entry("aws", c) for c in resources}, **{c: CN.resource_entry("snowflake", c, len(sf_resources) > 1) for c in sf_resources},
                   **{c: P.RESOURCE_KINDS[k]["ctor"](c) for c, k in lib_res.items()}}
        entries = [f"{c!r}: {ctor}" for c, ctor in sorted(by_conn.items())]
        (a.out_dir / "resources.py").write_text("\n".join(lines) + "\n\n\n@dg.definitions\ndef resources() -> dg.Definitions:\n    return dg.Definitions(resources={" + ", ".join(entries) + "})\n", encoding="utf-8")
    if resources or sf_resources:                   # the S3 and Snowflake connections' variable names, from the same table connections_to_resources.py uses
        report.setdefault("connections", {})
        for kind_, ids_ in (("aws", resources), ("snowflake", sf_resources)):
            for c_ in sorted(ids_):
                report["connections"][c_] = {"kind": kind_, "environment": CN.env_names(kind_, c_, kind_ == "snowflake" and len(sf_resources) > 1), "read_by": "resource in resources.py"}
    for v_ in report["dags"].values():               # registry resources used by Python output (--service-calls registry): what each reads, by name only
        if v_.get("status") == "converted" and v_.get("registry_connections"):
            report.setdefault("connections", {}).update(v_["registry_connections"])
    if prov_conns:                                   # what each provider connection needs, by name only: no value is ever copied
        report.setdefault("connections", {}).update({c: {"kind": k, "environment": (P.RESOURCE_KINDS[k]["env"](c) if k in P.RESOURCE_KINDS else P.ENV_KINDS[k](c)),
                                                         "read_by": "resource in resources.py" if k in P.RESOURCE_KINDS else "the step, when it runs"}
                                                     for c, k in sorted(prov_conns.items()) if k in P.RESOURCE_KINDS or k in P.ENV_KINDS})
    w_ext = {k_: sorted({tuple(x) for x in v_}) for k_, v_ in sorted(ext_writes.items()) if k_ not in owned}      # written by a converted DAG, produced by no converted asset
    if ext or w_ext:
        def _spec(e: str) -> str:
            if e in w_ext:                                   # the converted assets that write it are its upstream: lineage from them to the object or table
                return (f"        dg.AssetSpec(key={e.split('/')!r}, deps=[{', '.join(f'dg.AssetKey({list(d)!r})' for d in w_ext[e])}], "
                        f"description='Written by converted Airflow tasks (named in their arguments); not materialized by Dagster'),\n")
            return f"        dg.AssetSpec(key={e.split('/')!r}),\n"
        (a.out_dir / "sources.py").write_text(
            '"""Assets that converted DAGs read, write or are triggered by but that no converted DAG produces."""\n'
            "import dagster as dg\n\n\n@dg.definitions\ndef sources() -> dg.Definitions:\n    return dg.Definitions(assets=[\n" +
            "".join(_spec(e) for e in sorted(set(ext) | set(w_ext))) + "    ])\n", encoding="utf-8")
    conv = {k: v for k, v in report["dags"].items() if v["status"] == "converted"}
    report["generated"] = {"test_files": sum(1 for v in conv.values() if v.get("generated_tests")), "test_functions": sum(v["generated_tests"]["functions"] for v in conv.values() if v.get("generated_tests")),
                           "materialize_tests": sum(1 for v in conv.values() if (v.get("generated_tests") or {}).get("materializes")),
                           "materialize_skipped": sum(1 for v in conv.values() if v.get("generated_tests") and not v["generated_tests"]["materializes"]),
                           "asset_checks": sum(len(v.get("asset_checks") or []) for v in conv.values())}
    dbt_projects: dict[str, dict[str, Any]] = {}
    for dag_id_, v in conv.items():
        for cl in [*(v.get("cosmos") or []), *(v.get("cosmos_steps") or [])]:
            nm = cl["project"]
            e = dbt_projects.setdefault(nm, {"airflow_path": cl.get("airflow_project_path") or cl.get("project_path"), "expected_path": f"{a.out_dir.parent.name}/{DBT_DIR}/{nm}",
                                             "used_unchanged": True, "converter_changes": [], "used_by": [], "environment": []})
            for gen in cl.get("profiles_generated") or []:
                ch = f"generated {gen} (every connection field read with env_var()); the project's own files are not modified"
                if ch not in e["converter_changes"]:
                    e["converter_changes"].append(ch)
            if cl.get("prefix"):
                ch = f"asset keys are prefixed `{cl['prefix']}/` (the component's key_prefix; no model file changes)"
                if ch not in e["converter_changes"]:
                    e["converter_changes"].append(ch)
            e["used_by"].append(f"{dag_id_}:{cl.get('id') or cl.get('task')}")
            e["environment"] = sorted(set(e["environment"]) | set(cl.get("environment") or cl.get("env") or []))
    if dbt_projects:                                   # names only: the profile fields every generated profiles.yml reads, and where each dbt project must be copied to
        report["dbt"] = {"projects": dbt_projects, "dbt_dir": DBT_DIR}
    limits = {k: v["max_active_runs"] for k, v in conv.items() if v.get("max_active_runs")}
    pools: dict[str, int | None] = {}
    for v in conv.values():
        pools.update(v.get("pools") or {})
    if limits or pools:
        text = ("# Concurrency settings from the Airflow DAGs. They are enforced only when applied to the deployment.\n"
                "# 1) max_active_runs -> run queue tag limits: merge into run_coordinator.config in dagster.yaml (or your deployment's settings).\n"
                "tag_concurrency_limits:\n" + "".join(f"  - key: airflow/dag_id\n    value: {k!r}\n    limit: {n}\n" for k, n in sorted(limits.items())) +
                "# 2) pools (Airflow pools and max_active_tis_per_dag) -> Dagster pools, shared by every run. Apply each with:\n"
                "#      dagster instance concurrency set <pool> <limit>      (or in your deployment's settings)\n"
                "pools:\n" + "".join(f"  {k}: {n if n is not None else 'null  # set to the slot count of this Airflow pool (it lives in the Airflow metadata database)'}\n"
                                       for k, n in sorted(pools.items())))
        (a.out_dir.parent / "concurrency_limits.yaml").write_text(text, encoding="utf-8")
    iso_by_task = {f"{k}.{tk}": v["isolated"][tk]["requirements"] for k, v in report["dags"].items() if v["status"] == "converted" for tk in v.get("isolated") or {} if v["isolated"][tk]["requirements"]}
    dags_of = {lbl: lbl.split(".")[0] for lbl in iso_by_task}
    cross = [m for m in IS.req_conflicts([(lbl, r) for lbl, rs in iso_by_task.items() for r in rs], IS.dagster_requirements())]
    if len({d for d in dags_of.values()}) > 1 and cross:       # the same check over every DAG of the project: pins that clash across DAGs
        report["dependency_conflicts"] = cross
        for k, v in report["dags"].items():
            if v["status"] == "converted" and any(lbl.startswith(k + ".") for lbl in iso_by_task):
                for m in cross:
                    if k + "." in m and not any(m.split(":")[0] in c.get("reason", "") for c in v["caveats"]):
                        v["caveats"].append({"task": "", "kind": "degraded", "reason": f"{m} (across the converted DAGs: one project environment holds every requirement): move one of them to a separate Dagster code location, or run it on a pre-built interpreter with Dagster Pipes"})
    reqs = {r for v in report["dags"].values() if v["status"] == "converted" for r in v["requirements"]}
    if resources or sf_resources or lib_res:          # defs/resources.py is shared by every DAG: the libraries it imports belong to the project, not to one DAG's list
        reqs |= {"dagster-aws"} if resources else set()
        reqs |= {"dagster-snowflake"} if sf_resources else set()
        reqs |= {P.RESOURCE_KINDS[k]["import"].split()[1].split(".")[0].replace("_", "-") for k in lib_res.values()}
    vend_ = a.out_dir.parent / "project_modules"
    if vend_.is_dir():                                # the copied helper modules' own third-party imports (`import cbpro` in a helper the DAG calls)
        own_ = {q.stem if q.is_file() else q.name for q in vend_.iterdir()} | {a.out_dir.parent.name, "dagster"} | {m for v in report["dags"].values() for m in v.get("local_modules") or []}
        reqs |= third_party({q.read_text(encoding="utf-8", errors="replace"): 0 for q in vend_.rglob("*.py")}) - own_
    reqs = sorted(reqs)
    req_file = None
    if reqs:
        lines, pinned, loose = pin_requirements(reqs, ir)
        if ir.get("package_versions"):
            head = [f"# pinned to the versions installed where the IR was extracted ({len(pinned)}): loosen a pin if it conflicts with the Dagster project's own resolution"]
            if loose:
                head.append("# NOT pinned (no version recorded for them there): " + ", ".join(loose))
                head.append("# Check each unpinned name before installing: one the DAGs import may be the project's own module, and a PyPI package of the same name may be unrelated.")
        else:
            head = ["# NOT pinned: this IR records no package versions (it was read statically, or extracted with an older airflow_ir.py); pin by hand.",
                    "# Check each name before installing: a name the DAGs import may be the project's own module, and a PyPI package of the same name may be unrelated."]
        req_file = a.out_dir.parent / "converted_requirements.txt"
        req_file.write_text("\n".join([*head, *lines]) + "\n", encoding="utf-8")
        report["requirements_file"] = {"path": req_file.name, "pinned": pinned, "unpinned": loose, "pins_recorded": bool(ir.get("package_versions"))}
    supported = ELIDED | PY_TASKS | BASH | BASH_DEC | S3_OPS | SNOWFLAKE_OPS | PROV | P.SQL_OPS | set(P.ALIASES)
    ops = Counter(t["type"] for d in ir["dags"] for t in d["tasks"])
    report["operators"] = {ty: {"tasks": n, "mapped_by_converter": ty in supported, **operator_hint(ty, [t for d in ir["dags"] for t in d["tasks"] if t["type"] == ty])} for ty, n in ops.most_common()}
    if VENDORED[0]:
        rt_ = a.out_dir.parent / "runtime.py"
        rt_.write_text(rt_.read_text(encoding="utf-8") + "\n\n# the project's own helper modules (copied unchanged from the Airflow project's dags folder, which Airflow keeps on sys.path)\nimport sys as _sys\nfrom pathlib import Path as _Path\n_PM = str(_Path(__file__).resolve().parent / \"project_modules\")\nif _PM not in _sys.path:\n    _sys.path.insert(0, _PM)\n", encoding="utf-8")
    if USES_KEYMAP[0]:                              # a DAG used a partition mapper over producer-chosen keys (known only after the DAGs are converted)
        rt_ = a.out_dir.parent / "runtime.py"
        rt_.write_text(rt_.read_text(encoding="utf-8") + PK.RUNTIME, encoding="utf-8")
    if ir.get("needs_execution"):                         # static_ir.py: DAGs a literal reading could not decide are not in `dags`; each is named here with its reason, never guessed
        report["needs_execution"] = ir["needs_execution"]
        for n_ in ir["needs_execution"]:
            if n_.get("dag_id") and n_["dag_id"] not in report["dags"]:
                report["dags"][n_["dag_id"]] = {"status": "deferred", "reason": "needs_execution (not read statically): " + "; ".join(n_["reasons"][:3]) + " -- run `airflow_ir.py --execute` for it, in a sandbox, and merge with static_ir.py --merge-runtime"}
        print(f"WARNING: {len(ir['needs_execution'])} item(s) need execution to be read (report `needs_execution`): " + ", ".join(str(n_.get("dag_id") or n_["file"]) for n_ in ir["needs_execution"][:5]), file=sys.stderr)
    failed_imports = IMF.rows(ir)                       # files Airflow could not import: no IR, so nothing converted; a skeleton row each, routed to the spec rewrite
    if failed_imports:
        report["import_failed"] = failed_imports
        print(f"WARNING: {len(failed_imports)} file(s)/DAG(s) did not import in Airflow and are NOT converted (report `import_failed`: static operator list and the error; route {IMF.ROUTE}): " + ", ".join(str(r_["file"] or r_["dag_ids"][0]) for r_ in failed_imports[:5]), file=sys.stderr)
    for r_ in report["dags"].values():               # one 'check it against your systems' line per DAG, not one per task
        if isinstance(r_, dict) and r_.get("caveats"):
            r_["caveats"] = merge_unverified(r_["caveats"])
    broken = smoke_import(a.out_dir, report) if a.smoke_import else []
    if not a.smoke_import:
        report["smoke_import"] = {"ran": False, "reason": "off by default: importing the generated modules runs their top-level code; pass --smoke-import --execute to check that every module imports"}
    a.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    _st.update(done=len(ir["dags"]), current=None, stubbed=sum(1 for r in report["dags"].values() if any(c.get("kind") == "stub" for c in r.get("caveats", []))),
               deferred=sum(1 for r in report["dags"].values() if r.get("status") != "converted"))
    c = Counter(v["status"] for v in report["dags"].values())
    print(f"{c['converted']} converted, {c['deferred']} deferred of {len(report['dags'])} DAGs; resources {sorted(resources | sf_resources)}; external assets {len(ext)}")
    if OUTPUT == "components":
        kept = {d_: v_["output_reason"] for d_, v_ in report["dags"].items() if v_.get("output_reason")}
        conv_ = {d_: v_ for d_, v_ in report["dags"].items() if v_.get("status") == "converted"}
        n_comp = sum(1 for v_ in conv_.values() if v_.get("converted_with_component"))
        n_ct = sum(len(v_.get("component_tasks") or []) for v_ in conv_.values())
        n_pt = sum(len(v_.get("python_tasks") or {}) for v_ in conv_.values())
        report["components_summary"] = {"dags_with_components": n_comp, "dags_all_python": len(conv_) - n_comp, "tasks_as_components": n_ct, "tasks_as_python": n_pt,
                                        "tasks_elided": sum(len(v_.get("elided_tasks") or []) for v_ in conv_.values()),
                                        "schedules_as_components": sum(1 for v_ in conv_.values() if "CronScheduleComponent" in (v_.get("component_types") or []))}
        a.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(f"components: {n_comp} DAG(s) with registry components, {len(conv_) - n_comp} all Python; tasks: {n_ct} as components, {n_pt} as Python, "
              f"{report['components_summary']['tasks_elided']} elided (EmptyOperator and the like) "
              f"(report.json `component_tasks` / `python_tasks` say which and why):")
        for d_, v_ in sorted(conv_.items()):
            ct_, pt_ = v_.get("component_tasks") or [], v_.get("python_tasks") or {}
            sch_ = " + schedule component" if "CronScheduleComponent" in (v_.get("component_types") or []) else ""
            print(f"  {d_}: {len(ct_)} component(s){sch_} {ct_ if ct_ else ''}, {len(pt_)} Python" + (f" -- kept as Python: {kept[d_][:160]}" if d_ in kept else ""))
    if req_file is not None:
        print(f"next: install the converted code's third-party requirements into the Dagster project's environment: pip install -r {req_file}")
    loc = sorted({m for v in report["dags"].values() if v["status"] == "converted" for m in v.get("local_modules") or []})
    if loc:
        vend = sorted({m for v in report["dags"].values() if v["status"] == "converted" for m in (v.get("local_module_files") or {})})
        todo = [m for m in loc if m not in vend]
        print(f"next: the converted code imports the project's own module(s) {loc}: " + (f"{vend} were copied into {a.out_dir.parent / 'project_modules'}" if vend else "none were copied") +
              (f"; COPY these into the Dagster project (they are not pip packages): {todo}" if todo else ""))
    if LOCAL_REWRITTEN:
        report["local_modules_rewritten"] = sorted(LOCAL_REWRITTEN)
        a.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(f"next: {len(LOCAL_REWRITTEN)} copied helper file(s) imported Airflow only for names the generated runtime provides (Variable, BaseHook, ...): they now import them from {RUNTIME_MODULE[0]}: {sorted(Path(x).name for x in LOCAL_REWRITTEN)}")
    if LOCAL_EXCLUDED:
        report["local_modules_left_out"] = sorted(LOCAL_EXCLUDED)
        a.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(f"next: --copy-local-modules left out {len(LOCAL_EXCLUDED)} file(s) of those packages that import Airflow (the converted code does not use them, or a callable that does was inlined): {sorted(Path(x).name for x in LOCAL_EXCLUDED)}")
    if broken:
        return 3
    return 0


if __name__ == "__main__":
    if os.name == "nt" and not sys.flags.utf8_mode:      # Windows: DAG files and generated code are UTF-8, but open() defaults to the ANSI code page
        import subprocess
        raise SystemExit(subprocess.call([sys.executable, "-X", "utf8", *sys.argv]))
    import migration_status as MS                            # MIGRATION_STATUS lines on stderr; status.json when MIGRATION_STATUS_FILE is set
    raise SystemExit(MS.run_main("airflow", main))
