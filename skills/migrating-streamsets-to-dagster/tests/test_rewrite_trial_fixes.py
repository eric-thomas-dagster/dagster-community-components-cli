"""Converter runtime defects the rewrite-route trials found by reading the converter's output as a reference draft (reference/rewrite-route.md, "Five more pipelines")."""
import datetime as dt

import sqlalchemy as sa

import streamsets_to_dagster.runtime as rt
from streamsets_to_dagster.runtime import Record, Run, fx

from fake_s3 import FakeS3


def _collect(run, lane="out"):
    got = []
    run.add(rt.Stage("sink", lambda recs: got.extend(recs) or {}, inputs=[lane]))
    return got


def _feed(run, records, lane="in"):
    run.add(rt.Stage("src", gen=lambda: iter([{lane: records}]), outputs=[lane]))


def test_substring_of_a_missing_field_is_empty_not_the_text_none():
    assert fx.substring(None, 0, 3) == "" and fx.substring("abcdef", 1, 3) == "bc"


def test_a_flattened_name_that_already_exists_sends_the_record_to_error_by_default():
    run = Run(None, "t", {})
    rt.field_flattener(run, "FF_01", ["/m"], ".", "/", True, inputs=["in"], outputs=["out"])
    got = _collect(run)
    _feed(run, [Record({"m": {"a": 1}, "a": "kept"}), Record({"m": {"b": 2}})])
    run.execute()
    assert [r.value for r in got] == [{"b": 2}]          # flattening into the root drops the parent's name
    assert run.counts["errors"].get("FF_01") == 1


def test_collision_action_other_than_to_error_overwrites():
    run = Run(None, "t", {})
    rt.field_flattener(run, "FF_01", ["/m"], ".", "/", True, collision="OVERRIDE", inputs=["in"], outputs=["out"])
    got = _collect(run)
    _feed(run, [Record({"m": {"a": 1}, "a": "old"})])
    run.execute()
    assert got[0].value == {"a": 1}


def test_jdbc_producer_sends_records_for_a_missing_table_to_error_and_writes_the_rest(tmp_path):
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    eng = sa.create_engine(url)
    with eng.begin() as c:
        c.execute(sa.text("CREATE TABLE present (k TEXT)"))
    run = Run(None, "t", {})
    rt.jdbc_target(run, "JDBC_01", lambda: url, lambda r: r.value["t"], "INSERT", inputs=["in"])
    _feed(run, [Record({"t": "present", "k": "a"}), Record({"t": "absent", "k": "b"}), Record({"t": "absent", "k": "c"})])
    run.execute()
    with eng.connect() as c:
        assert c.execute(sa.text("SELECT k FROM present")).scalars().all() == ["a"]
    assert run.counts["errors"].get("JDBC_01") == 2


def test_s3_objects_sharing_a_last_modified_time_are_not_skipped_by_the_next_run(monkeypatch):
    s3 = FakeS3()
    s3.install(monkeypatch)
    t = dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc)
    s3.put("b", "p/a.csv", b"x\n1\n", t)

    def run_once(offsets):
        run = Run(None, "t", {}, offsets)
        rt.s3_origin(run, "S3_01", lambda: "b", lambda: "p", "*.csv", "DELIMITED", header=True, delimiter=",", outputs=["out"], events=[])
        got = _collect(run)
        run.execute()
        return run, [r.value["x"] for r in got]

    r1, got1 = run_once({})
    assert got1 == ["1"]
    s3.put("b", "p/b.csv", b"x\n2\n", t)           # same LastModified as the object already read
    r2, got2 = run_once(r1.offsets_out)
    assert got2 == ["2"]
    _, got3 = run_once(r2.offsets_out)
    assert got3 == []
    _, legacy = run_once({"S3_01": str(t)})         # an offset written before keys were recorded still means "after everything of that time"
    assert legacy == []
