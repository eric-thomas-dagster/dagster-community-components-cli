"""`airflow.settings.engine` in converted code: Airflow's metadata database, built from AIRFLOW__DATABASE__SQL_ALCHEMY_CONN as Airflow builds it."""
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import convert_ir as C  # noqa: E402

pytest.importorskip("dagster")


def _runtime(tmp_path):
    p = tmp_path / "rt_settings.py"
    p.write_text(C.RUNTIME, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("rt_settings", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_engine_without_the_metadata_url_says_which_variable_to_set(tmp_path, monkeypatch):
    for k in ("AIRFLOW__DATABASE__SQL_ALCHEMY_CONN", "AIRFLOW__CORE__SQL_ALCHEMY_CONN"):
        monkeypatch.delenv(k, raising=False)
    rt = _runtime(tmp_path)
    with pytest.raises(NotImplementedError, match="AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"):
        rt.settings.engine
    with pytest.raises(NotImplementedError, match="not mirrored"):
        rt.settings.dags_folder


def test_engine_reaches_the_metadata_database_airflow_uses(tmp_path, monkeypatch):
    db = tmp_path / "airflow.db"
    sqlite3.connect(db).executescript("create table dataset(uri text); insert into dataset values ('s3://b/k');")
    url = f"sqlite:///{db}"
    monkeypatch.setenv("AIRFLOW__DATABASE__SQL_ALCHEMY_CONN", url)
    rt = _runtime(tmp_path)
    assert rt.settings.SQL_ALCHEMY_CONN == url
    assert rt.settings.engine.url.database == str(db)
    with rt.settings.engine.connect() as c:
        assert c.exec_driver_sql("select uri from dataset").fetchall() == [("s3://b/k",)]
    assert rt.settings.engine is rt.settings.engine
