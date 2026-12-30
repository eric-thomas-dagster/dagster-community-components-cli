"""StreamSets pipeline "AWS Marketplace Data - Disbursed", rewritten as Dagster.

Accounting (spec objects):
- AmazonS3_01: replaced by `ss_aws_marketplace_data_disbursed` (S3 objects under AWS_PREFIX matching *.csv, read in LastModified order; the asset continues after the
  last object of its previous materialization, kept in materialization metadata; a CSV with a header becomes one dict per row)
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

Components: no registry component fits the whole pipeline. `s3_to_database_asset` loads objects into one table, but this pipeline derives the table and a date from each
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
        rows = [r for r in csv.DictReader(io.StringIO(body.partition("\n")[2])) if any((v or "").strip() for v in r.values())]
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
