"""Behavior of the rewritten "AWS Marketplace Data - Disbursed": S3 CSV objects through the field mappers and expressions into SQLite, with the finished-file UPDATE."""
from datetime import datetime, timedelta, timezone

import dagster as dg
import sqlalchemy as sa

from rwfix.defs.aws_marketplace_data_disbursed import ss_aws_marketplace_data_disbursed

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
