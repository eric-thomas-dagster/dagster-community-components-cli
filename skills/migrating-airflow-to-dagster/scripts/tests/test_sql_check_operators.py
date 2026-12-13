"""SQL check operators (common.sql 1.21.0): each converted check runs the provider's own logic against SQLite (the connection's URL from the environment),
passes when Airflow's would and fails the run when Airflow's would fail the task."""
import sqlite3
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
from test_convert_ir import _convert_and_load  # noqa: E402
from test_provider_ops import ir_of, op  # noqa: E402

dg = pytest.importorskip("dagster")


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "w.db"
    c = sqlite3.connect(path)
    c.executescript("create table t(ds text, n int, amt real);"
                    "insert into t values ('2024-01-08', 10, 100.0), ('2024-01-08', 0, 5.0), ('2024-01-01', 9, 90.0);")
    c.commit()
    monkeypatch.setenv("WH_URL", f"sqlite:///{path}")
    return path


def _run(tmp_path, t, pkg):
    rep, mod = _convert_and_load(tmp_path, ir_of(t), pkg)
    assert rep["status"] == "converted", rep
    assert not [c for c in rep.get("caveats", []) if c.get("kind") == "stub"], rep.get("caveats")
    res = dg.materialize([getattr(mod, "t_" + t["task_id"])], raise_on_error=False, partition_key=None)
    errs = [e.event_specific_data.error.message for e in res.all_events if e.event_type_value == "STEP_FAILURE"]
    return res.success, " ".join(errs)


@pytest.mark.parametrize("sql,ok,why", [
    ("select count(*) from t", True, ""),
    ("select count(*), min(n) from t", False, "Test failed"),                   # one falsy value in the row fails
    ("select n from t where n > 100", False, "returned zero rows"),
])
def test_sql_check_operator_fails_on_a_falsy_value_or_no_row(tmp_path, db, sql, ok, why):
    t = op("chk", "SQLCheckOperator", args={"conn_id": "wh"}, tf={"sql": sql, "conn_id": "wh"})
    success, err = _run(tmp_path, t, f"pkg_sqlchk_{abs(hash(sql)) % 10**6}")
    assert success is ok and why in err


@pytest.mark.parametrize("pv,tol,ok", [(3, None, True), (2, None, False), ("3", 0.1, True), (4, 0.1, False), (4, 0.3, True)])
def test_sql_value_check_compares_with_the_pass_value_and_tolerance(tmp_path, db, pv, tol, ok):
    t = op("val", "SQLValueCheckOperator", args={"conn_id": "wh", "tolerance": tol}, tf={"sql": "select count(*) from t", "pass_value": str(pv), "conn_id": "wh"})
    success, err = _run(tmp_path, t, f"pkg_sqlval_{pv}_{tol}".replace(".", "_"))
    assert success is ok, err


def test_sql_value_check_on_text_compares_strings(tmp_path, db):
    t = op("val", "SQLValueCheckOperator", args={"conn_id": "wh"}, tf={"sql": "select max(ds) from t", "pass_value": "2024-01-08", "conn_id": "wh"})
    assert _run(tmp_path, t, "pkg_sqlvaltxt")[0]


@pytest.mark.parametrize("lo,hi,ok", [(1, 5, True), (4, 9, False), ("select min(n) from t", "select max(n) from t", True)])
def test_sql_threshold_check_takes_numbers_or_queries_as_bounds(tmp_path, db, lo, hi, ok):
    t = op("thr", "SQLThresholdCheckOperator", args={"conn_id": "wh"}, tf={"sql": "select count(*) from t", "min_threshold": lo, "max_threshold": hi, "conn_id": "wh"})
    success, err = _run(tmp_path, t, f"pkg_sqlthr_{abs(hash((lo, hi))) % 10**6}")
    assert success is ok and (ok or "not within thresholds" in err)


@pytest.mark.parametrize("thresholds,ok", [({"sum(amt)": 1.5}, True), ({"sum(amt)": 1.1}, False), ({"sum(amt)": 1.5, "min(n)": 1.01}, True)])
def test_sql_interval_check_compares_today_with_days_back(tmp_path, db, thresholds, ok):
    """ds is 2024-01-08 in the test run: sum(amt) 105 against 90 a week earlier is a ratio of 1.17; min(n) is 0 today, which ignore_zero passes."""
    t = op("ivl", "SQLIntervalCheckOperator", args={"conn_id": "wh", "table": "t", "metrics_thresholds": thresholds, "days_back": 7}, tf={"conn_id": "wh"})
    rep, mod = _convert_and_load(tmp_path, ir_of(t), f"pkg_sqlivl_{len(thresholds)}_{int(ok)}")
    assert rep["status"] == "converted"
    res = dg.materialize([mod.t_ivl], raise_on_error=False, tags={"airflow/logical_date": "2024-01-08T00:00:00+00:00"})
    assert res.success is ok

def test_sql_check_with_a_database_override_is_a_loud_stub(tmp_path):
    t = op("chk", "SQLCheckOperator", args={"conn_id": "wh", "database": "other"}, tf={"sql": "select 1", "conn_id": "wh", "database": "other"})
    rep, _ = _convert_and_load(tmp_path, ir_of(t), "pkg_sqlchk_db")
    assert any("database='other'" in c["reason"] for c in rep["caveats"])


def test_a_passing_sql_check_also_records_an_asset_check_result(tmp_path, db):
    """dagster_idioms.py: the step's asset declares `airflow_sql_check`; a pass is recorded in the Checks tab, a failure still fails the step (and so the run)."""
    t = op("chk", "SQLCheckOperator", args={"conn_id": "wh"}, tf={"sql": "select count(*) from t", "conn_id": "wh"})
    rep, mod = _convert_and_load(tmp_path, ir_of(t), "pkg_sqlchk_assetcheck")
    a = getattr(mod, "t_chk")
    assert [k.name for k in a.check_keys] == ["airflow_sql_check"]
    res = dg.materialize([a])
    evals = [e.event_specific_data for e in res.all_events if e.event_type_value == "ASSET_CHECK_EVALUATION"]
    assert len(evals) == 1 and evals[0].passed and evals[0].check_name == "airflow_sql_check"
