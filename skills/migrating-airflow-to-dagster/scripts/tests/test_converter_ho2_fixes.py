"""Converter fixes from the blind held-out set `ho2`: the runtime pieces they added (a hostless connection URI, the SqliteHook shim, the Variable error class)
and the operator aliases. The runtime is the converter's own RUNTIME string, executed here."""
import sqlite3
import sys
from pathlib import Path

import pytest

SK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SK))
import convert_ir as C  # noqa: E402


def _rt():
    ns: dict = {}
    exec(C.RUNTIME.replace("from __future__ import annotations", ""), ns)
    return ns


def test_a_hostless_connection_uri_has_an_empty_host_like_airflow(monkeypatch):
    monkeypatch.setenv("AIRFLOW_CONN_LOCAL_DB", "sqlite:///some/file.db")
    assert _rt()["Connection"].get("local_db").host == ""


def test_sqlitehook_reads_writes_and_fails_with_sqlite3_errors(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    monkeypatch.setenv("AIRFLOW_CONN_MY_LITE", f"sqlite:///{db}")
    h = _rt()["SqliteHook"](sqlite_conn_id="my_lite")
    h.run("create table t (a integer, b text)")
    h.insert_rows("t", [(1, "x"), (2, "y")])
    assert h.get_records("select a, b from t order by a") == [(1, "x"), (2, "y")]
    assert h.get_first("select b from t where a = 2") == ("y",)
    with pytest.raises(sqlite3.OperationalError):
        h.get_records("select * from missing_table")


def test_sqlitehook_is_loud_when_the_connection_is_not_defined(monkeypatch):
    monkeypatch.delenv("AIRFLOW_CONN_NOPE_LITE", raising=False)
    rt = _rt()
    with pytest.raises(rt["AirflowNotFoundException"], match="AIRFLOW_CONN_NOPE_LITE"):
        rt["SqliteHook"](sqlite_conn_id="nope_lite").get_records("select 1")


def test_the_async_time_sensor_is_an_alias_of_the_time_sensor():
    assert C.ASYNC_SENSOR_ALIASES.get("TimeSensorAsync") == "TimeSensor"
