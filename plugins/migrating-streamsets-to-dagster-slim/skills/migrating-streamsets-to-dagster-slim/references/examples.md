# Worked examples

Every file here was loaded with `dg check defs` and its test run with `pytest` on Dagster 1.13.35 and `dagster-community-components` 0.10.321, in a project whose package is `my_pkg` (replace it with yours). The pipelines are public StreamSets sample pipelines except the illustrative registry-sink one.

## Contents

- [Test patterns](#test-patterns)
- [Worked example: S3 CSV to per-file tables](#worked-example-s3-csv-to-per-file-tables)
- [Worked example: every MySQL table to Delta Lake](#worked-example-every-mysql-table-to-delta-lake)
- [A registry sink: Directory to a JDBC table](#a-registry-sink-directory-to-a-jdbc-table)
- [Tier 1: observe StreamSets from Dagster](#tier-1-observe-streamsets-from-dagster)

## Test patterns

- **Stand-ins at the client boundary.** SQLite for any SQL database (a schema-qualified destination: `ATTACH DATABASE '<file>' AS <schema>` in a `connect` event listener); a small fake client class with the methods the code calls (`list_objects_v2`, `get_object`; for Cassandra a session with `prepare` and `execute`) wrapped in a `dg.ConfigurableResource` for S3 or SaaS APIs; `tmp_path` files for directories.
- **Connections replaceable by the test.** Build clients in a resource or a small module-level function (`dest_engine()`), and read URLs from environment variables, so the test sets `monkeypatch.setenv(...)` or replaces the function. Shared fakes in `tests/conftest.py` are imported with `from tests.conftest import ...` (the project template has a `tests/__init__.py`). Never put a real URL in a test.
- **Incremental runs.** Materialize two or three times on one `dg.DagsterInstance.ephemeral()`; the offset lives in the previous materialization's metadata.
- **Runtime parameters.** A `dg.Config` field per non-secret parameter whose default reads `SDC_PARAM_<NAME>` and falls back to the exported default; the test overrides it with `run_config`.
- **Error routing.** Feed one record a stage rejects and assert it went no further on that branch, the per-stage count, and that `no_error_records` did not pass.
- **Registry sinks.** Materialize the pipeline asset and the sink together (`resolve_implicit_global_asset_job_def().execute_in_process(asset_selection=[...])`) with the sink's URL variable pointing at SQLite.

## Worked example: S3 CSV to per-file tables

StreamSets sample "AWS Marketplace Data - Disbursed": an S3 origin (CSV objects under a prefix) -> Field Mapper (column names) -> Expression Evaluator (date and table from the object name) -> Field Mapper (decimals) -> JDBC Producer (table per file); the origin's `finished-file` event -> Expression Evaluator with a `record-count > 0` precondition -> JDBC Query executor (`UPDATE ... SET current = 0 WHERE effective_date < ...`). Retry forever; ToErrorNull error destination.

What it shows: a cursor `(LastModified, key)` in materialization metadata, an event-driven query after its file's rows, a precondition as a condition, per-stage error counts and the check, a STOPPED sensor that requests one run for all new objects and waits while one is running, `RetryPolicy(max_retries=3)` for retry forever, and a module whose `defs = dg.Definitions(...)` holds every object of the module (anything outside it would be ignored).

`src/my_pkg/defs/aws_marketplace_data_disbursed/__init__.py`:

```python
"""StreamSets pipeline "AWS Marketplace Data - Disbursed", rewritten as Dagster.

Accounting (spec objects):
- AmazonS3_01: replaced by `ss_aws_marketplace_data_disbursed` (S3 objects under AWS_PREFIX matching *.csv, read in LastModified order; the asset continues after the
  last object of its previous materialization, kept in materialization metadata; the first line is skipped (Lines to Skip = 1), the next is the header; one dict per row)
- FieldMapper_01: folded into `ss_aws_marketplace_data_disbursed` (column names: lower case, space and dash to underscore, # to number, < to under, > to over, ' . ( ) removed)
- ExpressionEvaluator_01: folded into `ss_aws_marketplace_data_disbursed` (effective_date and the target table taken from the object name; current = "1")
- FieldMapper_02: folded into `ss_aws_marketplace_data_disbursed` (a value that is a decimal number such as 12.50 becomes a float)
- JDBCProducer_01: folded into `ss_aws_marketplace_data_disbursed` (INSERT into the per-file table; fields with no matching column are dropped, as the converter does)
- ExpressionEvaluator_02: folded into `ss_aws_marketplace_data_disbursed` (the finished-file event: kept only when record-count > 0, else discarded as the precondition does)
- JDBCQuery_01: folded into `ss_aws_marketplace_data_disbursed` (runs the stage's UPDATE once per finished file, after that file's rows are inserted)
- error_handling: replaced by `ss_aws_marketplace_data_disbursed` (a row whose insert fails is counted per stage in the `error_records` metadata and the
  `no_error_records` check, and written nowhere, as the ToErrorNull error destination does)
- trigger: replaced by `ss_aws_marketplace_data_disbursed_sensor` (starts a run when an object newer than the cursor appears)
- retry: replaced by `ss_aws_marketplace_data_disbursed` (RetryPolicy max_retries=3: StreamSets retries forever, Dagster needs a number)

Components: no registry component fits the whole pipeline. `object_store_copy_asset` with `dest_table` loads objects into one table, but this pipeline derives the table and a date from each
object name, renames columns with an expression and retires older rows after each file; the converter reports the same gaps. The S3 client is the official
`dagster_aws.s3.S3Resource`; the databases are SQLAlchemy URLs from the converter's environment variable names.

Not preserved or not verified:
- the JDBC Query executor's batch commit: each UPDATE commits on its own (as in the converter);
- Retry forever: three retries;
- not run against real S3 or MySQL, nor compared with a Data Collector run; the behavior test uses an in-memory S3 stand-in and SQLite.
"""
import csv
import io
import os
import re
from datetime import datetime, timezone

import dagster as dg
import sqlalchemy as sa
from dagster_aws.s3 import S3Resource

ASSET = "ss_aws_marketplace_data_disbursed"
SOURCE = dg.AssetKey(["s3", "aws-marketplace-cas-bucket", "aws-marketplace-cas"])
RETIRE_SQL = """UPDATE ${record:value('/table')}
  SET current = 0
  WHERE effective_date < '${record:value('/effective_date')}'"""
DECIMAL = re.compile(r"^\-?\d+\.\d+$")


class DisbursedConfig(dg.Config):
    """The pipeline's runtime parameters (defaults from the export)."""
    aws_bucket: str = "aws-marketplace-cas-bucket"
    aws_prefix: str = "aws-marketplace-cas"
    table_prefix: str = "aws_"


def column_name(name: str) -> str:
    """FieldMapper_01's mapping expression on a field name."""
    n = re.sub(r"[ \-]", "_", name.lower()).replace("#", "number").replace("<", "under").replace(">", "over")
    return re.sub(r"['.()]", "", n)


def from_object_name(key: str, prefix: str, table_prefix: str) -> tuple[str | None, str]:
    """(effective_date, table) from an object name, as ExpressionEvaluator_01 and _02 compute them (str:regExCapture: null when nothing matches, which concat writes as nothing)."""
    d = re.search(re.escape(prefix) + r"/\w*?_(\d{4}-\d{2}-\d{2}).csv", key)
    t = re.search(re.escape(prefix) + r"/(\w*?)_\d{4}-\d{2}-\d{2}.csv", key)
    return (d.group(1) if d else None), table_prefix + (t.group(1) if t else "")


def map_value(v):
    """FieldMapper_02: a value that matches ^-?\\d+\\.\\d+$ becomes 0.0 + value."""
    return 0.0 + float(v) if isinstance(v, str) and DECIMAL.match(v) else v


def new_objects(client, bucket: str, prefix: str, after: tuple[str, str] | None) -> list[dict]:
    """*.csv objects under prefix/, oldest LastModified first, after the (LastModified, key) cursor."""
    out, token = [], None
    while True:
        kw = {"Bucket": bucket, "Prefix": prefix.strip("/") + "/"} | ({"ContinuationToken": token} if token else {})
        page = client.list_objects_v2(**kw)
        out += [o for o in page.get("Contents", []) if o["Key"].endswith(".csv")]
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
    def pos(o):
        lm = o["LastModified"]
        return (lm.astimezone(timezone.utc).isoformat() if isinstance(lm, datetime) else str(lm), o["Key"])
    out.sort(key=pos)
    return [dict(o, _pos=pos(o)) for o in out if after is None or pos(o) > tuple(after)]


def _engine(var: str) -> sa.Engine:
    url = os.environ.get(var)
    if not url:
        raise RuntimeError(f"set {var} to the SQLAlchemy URL of the database")
    return sa.create_engine(url)


@dg.asset(
    name=ASSET,
    group_name="streamsets",
    kinds={"streamsets", "s3", "mysql"},
    deps=[SOURCE],
    retry_policy=dg.RetryPolicy(max_retries=3),
    pool="mysql_database",              # the converter's pool for this connection, so the two routes share one limit
    check_specs=[dg.AssetCheckSpec("no_error_records", asset=ASSET, description="Warns when rows were sent to the error lane (counts per stage)")],
    description="S3 marketplace CSVs into per-file tables; older rows of the same table are retired after each file.",
)
def ss_aws_marketplace_data_disbursed(context: dg.AssetExecutionContext, config: DisbursedConfig, s3: S3Resource):
    prev = context.instance.get_latest_materialization_event(dg.AssetKey(ASSET))
    cursor = None
    if prev and prev.asset_materialization and "s3_cursor" in prev.asset_materialization.metadata:
        cursor = tuple(prev.asset_materialization.metadata["s3_cursor"].value)
    client = s3.get_client()
    objects = new_objects(client, config.aws_bucket, config.aws_prefix, cursor)
    target, query = _engine("SDC_SQLALCHEMY_URL_JDBCPRODUCER_01"), None
    errors = {"JDBCProducer_01": 0, "JDBCQuery_01": 0}
    written = 0
    for o in objects:
        body = client.get_object(Bucket=config.aws_bucket, Key=o["Key"])["Body"].read().decode("utf-8")
        body = "".join(body.splitlines(keepends=True)[1:])  # Lines to Skip is 1: the line before the header
        rows = [r for r in csv.DictReader(io.StringIO(body)) if any((v or "").strip() for v in r.values())]
        effective_date, table = from_object_name(o["Key"], config.aws_prefix, config.table_prefix)
        cols = None
        for r in rows:
            rec = {column_name(k): v for k, v in r.items() if k is not None}
            rec |= {"effective_date": effective_date, "current": "1"}
            rec = {k: map_value(v) for k, v in rec.items()}
            try:
                if cols is None:
                    cols = {c["name"] for c in sa.inspect(target).get_columns(table)}
                keep = {k: v for k, v in rec.items() if k in cols}
                with target.begin() as c:
                    c.execute(sa.text(f"INSERT INTO {table} ({', '.join(keep)}) VALUES ({', '.join(':' + k for k in keep)})"), keep)
                written += 1
            except Exception as e:  # a record error: TO_ERROR, and the error destination discards it
                errors["JDBCProducer_01"] += 1
                context.log.warning(f"JDBCProducer_01: row of {o['Key']} sent to error: {e}")
        if len(rows) > 0:  # the finished-file event passes ExpressionEvaluator_02's preconditions only when record-count > 0
            query = query or _engine("SDC_SQLALCHEMY_URL_JDBCQUERY_01")
            sql = RETIRE_SQL.replace("${record:value('/table')}", table).replace("${record:value('/effective_date')}", effective_date or "")
            try:
                with query.begin() as c:
                    c.execute(sa.text(sql))
            except Exception as e:
                errors["JDBCQuery_01"] += 1
                context.log.warning(f"JDBCQuery_01: the finished-file event of {o['Key']} sent to error: {e}")
    new_cursor = objects[-1]["_pos"] if objects else cursor
    yield dg.MaterializeResult(
        metadata={"objects_read": len(objects), "records_written": written, "error_records": errors,
                  **({"s3_cursor": list(new_cursor)} if new_cursor else {})},
        check_results=[dg.AssetCheckResult(check_name="no_error_records", passed=not sum(errors.values()), severity=dg.AssetCheckSeverity.WARN,
                                           metadata={"error_records": errors})],
    )


source = dg.AssetSpec(SOURCE, group_name="streamsets", kinds={"s3"}, description="S3 prefix the pipeline reads (external)")


@dg.sensor(name=f"{ASSET}_sensor", target=[ss_aws_marketplace_data_disbursed], minimum_interval_seconds=60, default_status=dg.DefaultSensorStatus.STOPPED)
def ss_aws_marketplace_data_disbursed_sensor(context: dg.SensorEvaluationContext, s3: S3Resource):
    busy = [dg.DagsterRunStatus.QUEUED, dg.DagsterRunStatus.NOT_STARTED, dg.DagsterRunStatus.STARTING, dg.DagsterRunStatus.STARTED]
    if context.instance.get_runs(dg.RunsFilter(statuses=busy, tags={"dagster/sensor_name": context.sensor_name}), limit=1):
        return dg.SkipReason("a run is still reading: it has not stored its offset yet")
    cfg = DisbursedConfig()
    after = tuple(context.cursor.split("|", 1)) if context.cursor else None
    objs = new_objects(s3.get_client(), cfg.aws_bucket, cfg.aws_prefix, after)
    if not objs:
        return dg.SkipReason("no new object")
    context.update_cursor("|".join(objs[-1]["_pos"]))
    return dg.RunRequest(run_key="|".join(objs[-1]["_pos"]))


defs = dg.Definitions(
    assets=[source, ss_aws_marketplace_data_disbursed],
    sensors=[ss_aws_marketplace_data_disbursed_sensor],
    resources={"s3": S3Resource(region_name="us-west-2", aws_access_key_id=dg.EnvVar("SDC_SECRET_AMAZONS3_01_KEY"),
                                aws_secret_access_key=dg.EnvVar("SDC_SECRET_AMAZONS3_01_SECRET"), endpoint_url=os.environ.get("SDC_S3_ENDPOINT") or None)},
)
```

`tests/test_aws_marketplace_data_disbursed_behavior.py`:

```python
"""Behavior of the rewritten "AWS Marketplace Data - Disbursed": S3 CSV objects through the field mappers and expressions into SQLite, with the finished-file UPDATE."""
from datetime import datetime, timedelta, timezone

import dagster as dg
import sqlalchemy as sa

from my_pkg.defs.aws_marketplace_data_disbursed import ss_aws_marketplace_data_disbursed

ASSET = "ss_aws_marketplace_data_disbursed"


class FakeClient:
    def __init__(self):
        self.objects = {}

    def put(self, bucket, key, body, minutes):
        self.objects[(bucket, key)] = (body, datetime(2020, 1, 2, tzinfo=timezone.utc) + timedelta(minutes=minutes))

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        return {"Contents": [{"Key": k, "LastModified": lm} for (b, k), (_, lm) in self.objects.items() if b == Bucket and k.startswith(Prefix)], "IsTruncated": False}

    def get_object(self, Bucket, Key):
        import io
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)][0])}


class FakeS3(dg.ConfigurableResource):
    def get_client(self):
        return CLIENT


CLIENT = FakeClient()


def test_rows_land_older_rows_are_retired_errors_are_counted_and_a_second_run_reads_nothing_twice(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 't.db'}"
    eng = sa.create_engine(url)
    with eng.begin() as c:
        c.execute(sa.text("CREATE TABLE aws_sales (line_item_number TEXT, amount REAL, effective_date TEXT, current INTEGER)"))
        c.execute(sa.text("INSERT INTO aws_sales VALUES ('old', 1.5, '2020-01-01', 1)"))
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCPRODUCER_01", url)
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCQUERY_01", url)
    bucket = "aws-marketplace-cas-bucket"
    CLIENT.objects.clear()
    CLIENT.put(bucket, "aws-marketplace-cas/sales_2020-01-02.csv", b"Report\nLine Item #,Amount\nA1,12.50\nA2,7\n", 1)
    CLIENT.put(bucket, "aws-marketplace-cas/empty_2020-01-02.csv", b"Report\nLine Item #,Amount\n", 2)       # record-count 0: the event is discarded, no UPDATE
    CLIENT.put(bucket, "aws-marketplace-cas/nosuch_2020-01-03.csv", b"Report\nLine Item #,Amount\nB1,1.00\n", 3)  # no table aws_nosuch: the row goes to error
    CLIENT.put(bucket, "aws-marketplace-cas/readme.txt", b"not a csv", 4)
    inst = dg.DagsterInstance.ephemeral()

    res = dg.materialize([ss_aws_marketplace_data_disbursed], resources={"s3": FakeS3()}, instance=inst, raise_on_error=False)
    assert res.success
    with eng.connect() as c:
        rows = c.execute(sa.text("SELECT line_item_number, amount, effective_date, current FROM aws_sales ORDER BY line_item_number")).fetchall()
    assert [tuple(r) for r in rows] == [("A1", 12.5, "2020-01-02", 1), ("A2", 7.0, "2020-01-02", 1), ("old", 1.5, "2020-01-01", 0)]
    md = res.asset_materializations_for_node(ASSET)[0].metadata
    assert md["objects_read"].value == 3 and md["records_written"].value == 2
    assert md["error_records"].value == {"JDBCProducer_01": 1, "JDBCQuery_01": 1}    # the insert into aws_nosuch, and its UPDATE
    check = res.get_asset_check_evaluations()[0]
    assert check.check_name == "no_error_records" and not check.passed

    res2 = dg.materialize([ss_aws_marketplace_data_disbursed], resources={"s3": FakeS3()}, instance=inst)
    assert res2.asset_materializations_for_node(ASSET)[0].metadata["objects_read"].value == 0
    with eng.connect() as c:
        assert c.execute(sa.text("SELECT count(*) FROM aws_sales")).scalar() == 3
```

## Worked example: every MySQL table to Delta Lake

StreamSets sample "MySQL Schema replication to Delta Lake": JDBC Multitable Consumer (`tablePattern: %`, offset columns = primary keys, non-incremental tables allowed) -> Databricks Delta Lake (table `${databricks_database_name}.${record:attribute('jdbc.tables')}`, auto-create, data drift); the origin's events -> Stream Selector -> Pipeline Finisher on `no-more-data`, Trash for the rest. No retry.

What it shows: a table pattern with an offset per table, a destination named per record (so no single-table registry sink fits), data drift, a stage-level record error, the finisher folded into "read until exhausted", and a STOPPED daily schedule because the export has no trigger. Its spec's expected-behaviour table became the test.

`src/my_pkg/defs/mysql_schema_replication_to_delta_lake/__init__.py`:

```python
"""StreamSets pipeline "MySQL Schema replication to Delta Lake" (MySQLSche83f3c23b-d288-4491-aeb3-079311d2d3e5), rewritten as Dagster.

Accounting:
- JDBCMultitableConsumer_01: folded into `ss_mysql_schema_replication_to_delta_lake`; every table matching `%`, incremental by primary key (offset per table in
  materialization metadata `sdc_offsets`), tables without a key read in full every run (enableNonIncremental)
- DatabricksDeltaLake_01: folded into `ss_mysql_schema_replication_to_delta_lake`; one table `<databricks_database_name>.<source table>` per source table, created on
  first write, missing columns added (data drift); SQL INSERT instead of S3 staging + COPY INTO
- StreamSelector_01: folded into `ss_mysql_schema_replication_to_delta_lake`; its no-more-data lane is the end of the run, its default lane is Trash_01
- PipelineFinisherExecutor_01: folded into `ss_mysql_schema_replication_to_delta_lake`; the run ends when every table has been read
- Trash_01: dropped: discards the origin's other events (table and schema finished); nothing to build
- error_handling: replaced by `ss_mysql_schema_replication_to_delta_lake:no_error_records`; a row that fails to write is counted per stage and written nowhere
  (ToErrorNull error destination); the check warns, the run succeeds
- trigger: replaced by `ss_mysql_schema_replication_to_delta_lake_schedule`; STOPPED, daily: the export has no Control Hub schedule and the pipeline is a bounded batch

Components: none. The destination table comes from each record (`${record:attribute('jdbc.tables')}`), so `dataframe_to_databricks` (one literal table) does not fit,
and no registry origin reads a table pattern with an offset per table. Connections are SQLAlchemy URLs from the environment.

Not preserved or not verified:
- S3 staging, COPY INTO atomicity, purgeDataFile, nullValue `\\N`, newline replacement (`|`) and trimming of the staging files are not reproduced;
- unknownTypeAction STOP_PIPELINE: a column type SQLAlchemy cannot reflect fails the run (same outcome, different message);
- threads, batch sizes, fetch size and the 10 queries per second limit are not reproduced;
- not run against MySQL or Databricks; the behaviour test uses SQLite for both.
"""
import os
import re
from urllib.parse import quote_plus

import dagster as dg
import sqlalchemy as sa

ASSET = "ss_mysql_schema_replication_to_delta_lake"
SOURCE = dg.AssetKey(["mysql", "mysql_database"])
TABLE_PATTERN = "%"
DEST_TABLE_EXPR = "${databricks_database_name}.${record:attribute('jdbc.tables')}"


class MysqlSchemaReplicationConfig(dg.Config):
    """Runtime parameters (non-secret), defaults from the export; SDC_PARAM_<NAME> overrides the default."""
    mysql_hostname: str = os.environ.get("SDC_PARAM_mysql_hostname", "jdbc:mysql://<host>:<port>")
    mysql_database: str = os.environ.get("SDC_PARAM_mysql_database", "mysql_database_value")
    mysql_username: str = os.environ.get("SDC_PARAM_mysql_username", "mysql_username_value")
    databricks_database_name: str = os.environ.get("SDC_PARAM_databricks_database_name", "databricks_database_name_value")


def like(pattern: str, name: str) -> bool:
    """SQL LIKE as the multitable origin applies tablePattern (% any run, _ one character), case-insensitive as MySQL does."""
    rx = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, name, re.I) is not None


def source_engine(cfg: MysqlSchemaReplicationConfig) -> sa.Engine:
    url = os.environ.get("SDC_SQLALCHEMY_URL_JDBCMULTITABLECONSUMER_01")
    if not url:
        m = re.match(r"jdbc:(mysql|mariadb)://(.+)", cfg.mysql_hostname)
        if not m:
            raise dg.Failure(f"set SDC_SQLALCHEMY_URL_JDBCMULTITABLECONSUMER_01: cannot derive a URL from {cfg.mysql_hostname!r}", allow_retries=False)
        pwd = os.environ.get("SDC_SECRET_mysql_userpwd", "")
        url = f"mysql+pymysql://{quote_plus(cfg.mysql_username)}:{quote_plus(pwd)}@{m.group(2)}/{cfg.mysql_database}"
    return sa.create_engine(url)


def dest_engine() -> sa.Engine:
    url = os.environ.get("SDC_SQLALCHEMY_URL_DATABRICKSDELTALAKE_01")
    if not url:
        raise dg.Failure("set SDC_SQLALCHEMY_URL_DATABRICKSDELTALAKE_01 to the databricks-sqlalchemy URL (token from SDC_SECRET_databricks_personal_access_token)",
                         allow_retries=False)
    return sa.create_engine(url)


def read_table(src: sa.Engine, name: str, after) -> tuple[list[dict], list[str], object]:
    """Rows of one table after the stored offset (primary key order), the key columns, and the new offset (None for a table read in full)."""
    insp = sa.inspect(src)
    pk = insp.get_pk_constraint(name).get("constrained_columns") or []
    t = sa.Table(name, sa.MetaData(), autoload_with=src)
    q = sa.select(t)
    if pk:
        cols = [t.c[c] for c in pk]
        if after is not None:
            q = q.where(sa.tuple_(*cols) > sa.tuple_(*[sa.literal(v) for v in after]))
        q = q.order_by(*cols)
    with src.connect() as c:
        rows = [dict(r._mapping) for r in c.execute(q)]
    new = [rows[-1][k] for k in pk] if (pk and rows) else after if pk else None
    return rows, pk, new


def write_rows(dest: sa.Engine, schema: str, table: str, rows: list[dict]) -> tuple[int, int]:
    """Create the table on first write, add missing columns (data drift), insert; a row that fails is a record error. Returns (written, errors)."""
    if not rows:
        return 0, 0
    insp = sa.inspect(dest)
    cols = list(dict.fromkeys(k for r in rows for k in r))
    with dest.begin() as c:
        if not insp.has_table(table, schema=schema):
            c.execute(sa.text(f"CREATE TABLE {schema}.{table} (" + ", ".join(f"{k} {_sql_type(rows, k)}" for k in cols) + ")"))
        else:
            have = {col["name"] for col in insp.get_columns(table, schema=schema)}
            for k in cols:
                if k not in have:
                    c.execute(sa.text(f"ALTER TABLE {schema}.{table} ADD COLUMN {k} {_sql_type(rows, k)}"))
    written = errors = 0
    for r in rows:
        try:
            with dest.begin() as c:
                c.execute(sa.text(f"INSERT INTO {schema}.{table} ({', '.join(r)}) VALUES ({', '.join(':' + k for k in r)})"), r)
            written += 1
        except sa.exc.DBAPIError:
            errors += 1
    return written, errors


def _sql_type(rows: list[dict], col: str) -> str:
    v = next((r[col] for r in rows if r.get(col) is not None), None)
    return "BIGINT" if isinstance(v, int) and not isinstance(v, bool) else "BOOLEAN" if isinstance(v, bool) else "DOUBLE" if isinstance(v, float) else "STRING"


@dg.asset(
    name=ASSET,
    group_name="streamsets",
    kinds={"streamsets", "mysql", "delta"},
    deps=[SOURCE],
    pool="databricks_delta",
    tags={"streamsets/pipeline_id": "MySQLSche83f3c23b-d288-4491-aeb3-079311d2d3e5"},
    check_specs=[dg.AssetCheckSpec("no_error_records", asset=ASSET, description="Warns when rows were sent to error (counts per stage)")],
    description="Ingest data from all tables and then stops the pipeline.",
)
def ss_mysql_schema_replication_to_delta_lake(context: dg.AssetExecutionContext, config: MysqlSchemaReplicationConfig):
    prev = context.instance.get_latest_materialization_event(dg.AssetKey(ASSET))
    offsets = {}
    if prev and prev.asset_materialization and "sdc_offsets" in prev.asset_materialization.metadata:
        offsets = dict(prev.asset_materialization.metadata["sdc_offsets"].value)
    src, dest = source_engine(config), dest_engine()
    errors = {"JDBCMultitableConsumer_01": 0, "DatabricksDeltaLake_01": 0}
    written, per_table = 0, {}
    for name in sorted(n for n in sa.inspect(src).get_table_names() if like(TABLE_PATTERN, n)):
        rows, pk, new = read_table(src, name, offsets.get(name))
        w, e = write_rows(dest, config.databricks_database_name, name, rows)
        written += w
        errors["DatabricksDeltaLake_01"] += e
        per_table[name] = {"read": len(rows), "written": w, "incremental": bool(pk)}
        if new is not None:
            offsets[name] = new
    # no-more-data: every table read; the Pipeline Finisher ends the run here
    yield dg.MaterializeResult(
        metadata={"dagster/row_count": written, "error_records": errors, "tables": per_table, "sdc_offsets": offsets},
        check_results=[dg.AssetCheckResult(check_name="no_error_records", passed=not sum(errors.values()), severity=dg.AssetCheckSeverity.WARN,
                                           metadata={"error_records": errors})],
    )


mysql_source = dg.AssetSpec(SOURCE, group_name="streamsets", kinds={"mysql"}, description="MySQL database the pipeline reads (external)")

ss_mysql_schema_replication_to_delta_lake_schedule = dg.ScheduleDefinition(
    name=f"{ASSET}_schedule",
    target=dg.AssetSelection.assets(ASSET),
    cron_schedule="0 0 * * *",
    default_status=dg.DefaultScheduleStatus.STOPPED,
)
```

`tests/test_mysql_schema_replication_to_delta_lake_behavior.py`:

```python
"""Behaviour of the rewritten "MySQL Schema replication to Delta Lake": SQLite stands in for MySQL and for Databricks (schema attached as a database)."""
import dagster as dg
import sqlalchemy as sa

from my_pkg.defs.mysql_schema_replication_to_delta_lake import ASSET, ss_mysql_schema_replication_to_delta_lake

SCHEMA = "lake"


def _dest(tmp_path):
    eng = sa.create_engine(f"sqlite:///{tmp_path / 'dest.db'}")

    @sa.event.listens_for(eng, "connect")
    def attach(dbapi_conn, _):
        dbapi_conn.execute(f"ATTACH DATABASE '{tmp_path / 'lake.db'}' AS {SCHEMA}")
    return eng


def _rows(eng, table):
    with eng.connect() as c:
        return [tuple(r) for r in c.execute(sa.text(f"SELECT * FROM {SCHEMA}.{table} ORDER BY 1"))]


def test_tables_replicate_incrementally_with_drift_and_errors(tmp_path, monkeypatch):
    src_url = f"sqlite:///{tmp_path / 'src.db'}"
    src = sa.create_engine(src_url)
    with src.begin() as c:
        c.execute(sa.text("CREATE TABLE orders (id INTEGER PRIMARY KEY, amount REAL)"))
        c.execute(sa.text("INSERT INTO orders VALUES (1, 9.5), (2, 3.0)"))
        c.execute(sa.text("CREATE TABLE notes (body TEXT)"))                                  # no primary key: read in full every run
        c.execute(sa.text("INSERT INTO notes VALUES ('hello')"))
        c.execute(sa.text("CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT)"))
        c.execute(sa.text("INSERT INTO widgets VALUES (1, 'bolt'), (2, NULL)"))
    dest = _dest(tmp_path)
    with dest.begin() as c:                                                                 # an existing Delta table that rejects a null name
        c.execute(sa.text(f"CREATE TABLE {SCHEMA}.widgets (id BIGINT, name TEXT NOT NULL)"))
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCMULTITABLECONSUMER_01", src_url)
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_DATABRICKSDELTALAKE_01", "sqlite://")             # replaced below by the attached engine
    import my_pkg.defs.mysql_schema_replication_to_delta_lake as mod
    monkeypatch.setattr(mod, "dest_engine", lambda: dest)
    cfg = {"ops": {ASSET: {"config": {"databricks_database_name": SCHEMA}}}}
    inst = dg.DagsterInstance.ephemeral()

    r1 = dg.materialize([ss_mysql_schema_replication_to_delta_lake], instance=inst, run_config=cfg)
    assert r1.success
    assert _rows(dest, "orders") == [(1, 9.5), (2, 3.0)]
    assert _rows(dest, "notes") == [("hello",)]
    assert _rows(dest, "widgets") == [(1, "bolt")]                                           # the null row went to error, nowhere else
    md = r1.asset_materializations_for_node(ASSET)[0].metadata
    assert md["error_records"].value == {"JDBCMultitableConsumer_01": 0, "DatabricksDeltaLake_01": 1}
    check = r1.get_asset_check_evaluations()[0]
    assert check.check_name == "no_error_records" and not check.passed

    with src.begin() as c:                                                                  # drift and a new row
        c.execute(sa.text("ALTER TABLE orders ADD COLUMN status TEXT"))
        c.execute(sa.text("INSERT INTO orders VALUES (3, 1.25, 'new')"))
    r2 = dg.materialize([ss_mysql_schema_replication_to_delta_lake], instance=inst, run_config=cfg)
    assert r2.success
    assert _rows(dest, "orders") == [(1, 9.5, None), (2, 3.0, None), (3, 1.25, "new")]
    assert _rows(dest, "notes") == [("hello",), ("hello",)]                                  # non-incremental table read again, as StreamSets does

    r3 = dg.materialize([ss_mysql_schema_replication_to_delta_lake], instance=inst, run_config=cfg)
    assert r3.asset_materializations_for_node(ASSET)[0].metadata["tables"].value["orders"]["read"] == 0
    assert len(_rows(dest, "orders")) == 3
```

## A registry sink: Directory to a JDBC table

An illustrative pipeline whose only destination is a JDBC Producer writing one literal table: the record processing is a Python asset returning a DataFrame, and the registry `dataframe_to_table` writes it. Python and YAML live in sibling folders, because a folder with a `defs.yaml` does not load Python next to it. The sink asset keeps the pipeline's output key `ss_<unit>`.

`src/my_pkg/defs/orders_csv_to_postgres/python/__init__.py`:

```python
"""StreamSets pipeline "Orders CSV to Postgres" (illustrative), rewritten as Dagster.

Accounting:
- Directory_01: folded into `ss_orders_csv_to_postgres_records`; *.csv files in SDC_PARAM_orders_dir present at the start of the run, after the last file of the
  previous run (file name order, offset in materialization metadata)
- ExpressionEvaluator_01: folded into `ss_orders_csv_to_postgres_records`; amount_cents = amount * 100 (math:round half up)
- JDBCProducer_01: replaced by `ss_orders_csv_to_postgres`; registry dataframe_to_table (INSERT into the literal table orders, columns matched by name)
- error_handling: replaced by `ss_orders_csv_to_postgres_records:no_error_records`; a row whose amount is not a number is counted and dropped (ToErrorNull)
- trigger: replaced by `ss_orders_csv_to_postgres_schedule`; STOPPED, every 5 minutes (the origin's polling interval)

Components: dataframe_to_table (table, database_url_env_var SDC_SQLALCHEMY_URL_JDBCPRODUCER_01, if_exists append, match_table_columns true).
Not preserved or not verified: the Directory origin polls forever (here one run per tick); archive post-processing is not performed; dataframe_to_table creates a
missing table where the JDBC Producer would send the records to error.
"""
import math
import os
from pathlib import Path

import dagster as dg
import pandas as pd

RECORDS = "ss_orders_csv_to_postgres_records"


@dg.asset(
    name=RECORDS,
    group_name="streamsets",
    kinds={"streamsets", "pandas"},
    check_specs=[dg.AssetCheckSpec("no_error_records", asset=RECORDS)],
)
def ss_orders_csv_to_postgres_records(context: dg.AssetExecutionContext):
    prev = context.instance.get_latest_materialization_event(dg.AssetKey(RECORDS))
    after = prev.asset_materialization.metadata["sdc_offsets"].value if prev and prev.asset_materialization and "sdc_offsets" in prev.asset_materialization.metadata else ""
    files = sorted(p for p in Path(os.environ.get("SDC_PARAM_orders_dir", "/data/orders")).glob("*.csv") if p.name > after)
    rows, errors = [], 0
    for f in files:
        for r in pd.read_csv(f, dtype=str).to_dict("records"):
            try:
                r["amount_cents"] = math.floor(float(r["amount"]) * 100 + 0.5)
                rows.append(r)
            except (TypeError, ValueError):
                errors += 1
    df = pd.DataFrame(rows, columns=["order_id", "amount", "amount_cents"])
    yield dg.Output(df, metadata={"sdc_offsets": files[-1].name if files else after, "error_records": {"ExpressionEvaluator_01": errors}})
    yield dg.AssetCheckResult(check_name="no_error_records", passed=errors == 0, severity=dg.AssetCheckSeverity.WARN)


ss_orders_csv_to_postgres_schedule = dg.ScheduleDefinition(
    name="ss_orders_csv_to_postgres_schedule",
    target=dg.AssetSelection.assets(RECORDS, "ss_orders_csv_to_postgres"),
    cron_schedule="*/5 * * * *",
    default_status=dg.DefaultScheduleStatus.STOPPED,
)
```

`src/my_pkg/defs/orders_csv_to_postgres/components/defs.yaml`:

```yaml
type: dagster_community_components.DataframeToTableComponent
attributes:
  asset_name: ss_orders_csv_to_postgres
  upstream_asset_key: ss_orders_csv_to_postgres_records
  table: orders
  database_url_env_var: SDC_SQLALCHEMY_URL_JDBCPRODUCER_01
  if_exists: append
  match_table_columns: true
  group_name: streamsets
```

`tests/test_orders_csv_to_postgres_behavior.py`:

```python
import dagster as dg
import sqlalchemy as sa


def test_rows_reach_the_table_errors_are_counted_and_files_are_read_once(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'pg.db'}"
    eng = sa.create_engine(url)
    with eng.begin() as c:
        c.execute(sa.text("CREATE TABLE orders (order_id TEXT, amount_cents INTEGER)"))
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "a.csv").write_text("order_id,amount\no1,2.5\no2,oops\n", encoding="utf-8")
    monkeypatch.setenv("SDC_PARAM_orders_dir", str(tmp_path / "in"))
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCPRODUCER_01", url)
    from my_pkg.definitions import defs
    d = defs()
    job = d.resolve_implicit_global_asset_job_def()
    inst = dg.DagsterInstance.ephemeral()
    sel = [dg.AssetKey("ss_orders_csv_to_postgres_records"), dg.AssetKey("ss_orders_csv_to_postgres")]
    r = job.execute_in_process(instance=inst, asset_selection=sel)
    assert r.success
    with eng.connect() as c:
        assert [tuple(x) for x in c.execute(sa.text("SELECT * FROM orders"))] == [("o1", 250)]   # amount column dropped (no such column); o2 went to error
    ev = [e for e in r.get_asset_check_evaluations() if e.check_name == "no_error_records"][0]
    assert not ev.passed
    r2 = job.execute_in_process(instance=inst, asset_selection=sel)
    with eng.connect() as c:
        assert c.execute(sa.text("SELECT count(*) FROM orders")).scalar() == 1
```

## Tier 1: observe StreamSets from Dagster

For an unbounded pipeline, or the first phase of any estate: Control Hub jobs as assets, declared by id (the job id and pipeline id come from Control Hub; the export holds the pipeline id). `action: noop` observes; `action: start` makes materializing the asset start the job. Credentials come from `STREAMSETS_CONTROL_HUB_URL`, `STREAMSETS_COMPONENT_ID` and `STREAMSETS_AUTH_TOKEN` (the component's defaults; the `*_env_var` fields rename them). `require_active: true` adds a check that the job is active; `polling_sensor: true` adds a status sensor.

`src/my_pkg/defs/streamsets_observe/defs.yaml`:

```yaml
# Tier 1: Control Hub jobs observed from Dagster; StreamSets still runs them.
type: dagster_community_components.StreamSetsWorkspaceComponent
attributes:
  action: noop
  group_name: streamsets_observed
  jobs:
    - job_id: "8f1c2a7e-0000-4000-8000-000000000001:myorg"
      asset_key: ss_mysql_cdc_binary_log_to_deltalake
      pipeline_id: "MySQLCDCB1a2b3c4d-0000-4000-8000-000000000002"
```

Without Control Hub, `dagster_community_components.StreamSetsEngineComponent` does the same against one Data Collector (`pipelines: [{pipeline_id, asset_key}]`, `STREAMSETS_ENGINE_URL`, `STREAMSETS_USERNAME`, `STREAMSETS_PASSWORD`; `action: noop` or `start`).
