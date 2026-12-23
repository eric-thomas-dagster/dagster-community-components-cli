"""Registry 0.10.232 routes: the MySQL Binary Log origin on mysql_cdc_monitor + cdc_events_to_dataframe."""
import sys

import dagster as dg
import pytest
import sqlalchemy as sa
import yaml

from streamsets_to_dagster.convert import convert, write_project
from streamsets_to_dagster.loader import load
from _gen import pipelines  # noqa: F401

CDC = "MySQL CDC to Delta Lake"


@pytest.fixture(autouse=True)
def _cleanup():
    before, path = set(sys.modules), list(sys.path)
    yield
    for m in set(sys.modules) - before:
        if m.startswith("r232_"):
            del sys.modules[m]
    sys.path[:] = path


def _build(tmp_path, fix, pkg, mutate=None):
    est = load(fix)
    est.pipelines = {k: v for k, v in est.pipelines.items() if k == CDC}
    if mutate:
        mutate(est.pipelines[CDC])
    res = convert(est, pkg)
    write_project(res, tmp_path / pkg, pkg)
    return res


def _keys(p):
    p.stage("DatabricksDeltaLake_01").conf["config.data.tableKeyBeans"] = [{"table": "${databricks_database_name}.orders", "keyColumns": ["id"]}]


def _docs(res):
    path = next(k for k in res.files if k.endswith("mysqlbinarylog_01/defs.yaml"))
    return list(yaml.safe_load_all(res.files[path]))


def test_binlog_origin_becomes_the_monitor_sensor_and_the_changes_asset(tmp_path, fix):
    res = _build(tmp_path, fix, "r232_yaml", _keys)
    asset, sensor = _docs(res)
    assert asset["type"].endswith("CdcEventsToDataframeComponent")
    assert asset["attributes"]["metadata_columns"] == ["table", "schema", "log_file", "log_pos"]
    assert asset["attributes"]["metadata_prefix"] == "_sdc_" and asset["attributes"]["on_metadata_collision"] == "fail"
    a = sensor["attributes"]
    assert sensor["type"].endswith("MySQLCDCMonitorSensorComponent")
    assert a["op_name"] == asset["attributes"]["asset_name"] and a["default_status"] == "stopped"
    assert a["job_name"] == "ss_mysql_cdc_to_delta_lake_cdc_job"
    assert a["password_env_var"] == "SDC_SECRET_mysql_userpwd" and "SDC_PARAM_mysql_hostname" in a["host"]
    assert a["ssl_disabled"] is True and a["max_events_per_tick"] == 1000
    unit = next(i for i in res.items if i.kind == "pipeline")
    assert unit.status == "review" and "continuous origin" not in " ".join(unit.notes)
    assert res.meta["pipelines"][CDC]["origin_component"] == asset["attributes"]["asset_name"]
    assert "dagster-community-components>=0.10.234" in (tmp_path / "r232_yaml" / "pyproject.toml").read_text(encoding="utf-8")


def test_include_ignore_tables_and_initial_offset_cross_to_the_sensor(tmp_path, fix):
    def m(p):
        _keys(p)
        c = p.stage("MySQLBinaryLog_01").conf
        c.update({"config.includeTables": "shop.orders,shop.order_%", "config.ignoreTables": "shop.order_tmp", "config.initialOffset": "mysql-bin.000042:1543"})
    a = _docs(_build(tmp_path, fix, "r232_tables", m))[1]["attributes"]
    assert a["databases"] == ["shop"] and a["table_patterns"] == ["shop.orders", "shop.order_%"]
    assert a["ignore_table_patterns"] == ["shop.order_tmp"] and a["initial_offset"] == "mysql-bin.000042:1543"
    assert "database" not in a


def test_a_monitor_batch_runs_through_the_record_graph_into_the_table(tmp_path, fix, monkeypatch):
    res = _build(tmp_path, fix, "r232_run", _keys)
    sys.path.insert(0, str(tmp_path / "r232_run" / "src"))
    monkeypatch.setenv("SDC_PARAM_mysql_serverid", "7")
    dst = f"sqlite:///{tmp_path / 'd.db'}"
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_DATABRICKSDELTALAKE_01", dst)
    monkeypatch.setenv("SDC_PARAM_databricks_database_name", "main")
    defs = __import__("r232_run.definitions", fromlist=["defs"]).defs()
    job = defs.resolve_job_def("ss_mysql_cdc_to_delta_lake_cdc_job")
    origin = res.meta["pipelines"][CDC]["origin_component"]
    ev = lambda op, **kw: {"_cdc_op": op, "table": "orders", "schema": "shop", "log_file": "mysql-bin.000001", "log_pos": 4, **kw}   # noqa: E731
    events = [ev("insert", after={"id": 1, "status": "new"}), ev("insert", after={"id": 2, "status": "new"}),
              ev("update", before={"id": 1, "status": "new"}, after={"id": 1, "status": "paid"}), ev("delete", before={"id": 2, "status": "new"})]
    r = job.execute_in_process(run_config={"ops": {origin: {"config": {"events": events, "database": "shop"}}}}, instance=dg.DagsterInstance.ephemeral())
    assert r.success
    with sa.create_engine(dst).connect() as c:
        assert [tuple(x) for x in c.execute(sa.text("SELECT id, status FROM orders ORDER BY id"))] == [(1, "paid")]
    sensor = defs.resolve_sensor_def("ss_mysql_cdc_to_delta_lake_binlog_sensor")
    assert sensor.default_status == dg.DefaultSensorStatus.STOPPED and sensor.job_name == "ss_mysql_cdc_to_delta_lake_cdc_job"


HIVE = "Drift Synchronization for Hive"


def _hive(tmp_path, fix, pkg, literal=True):
    est = load(fix)
    est.pipelines = {k: v for k, v in est.pipelines.items() if k == HIVE}
    if literal:
        c = est.pipelines[HIVE].stage("HiveMetadata_01").conf
        c.update({"tableNameEL": "shipping", "partitionList": [{"name": "dt", "valueType": "STRING", "valueEL": "${record:value('/dt')}"}]})
    res = convert(est, pkg)
    write_project(res, tmp_path / pkg, pkg)
    return res


def test_hive_drift_with_a_literal_table_runs_on_hive_table_sync_parquet_and_hive_query(tmp_path, fix, monkeypatch):
    res = _hive(tmp_path, fix, "r232_hive")
    path = next(k for k in res.files if k.endswith("hivemetadata_01/defs.yaml"))
    sync, pq, q = yaml.safe_load_all(res.files[path])
    assert sync["type"].endswith("HiveTableSyncComponent") and pq["type"].endswith("DataframeToParquetComponent") and q["type"].endswith("HiveQueryAssetComponent")
    s = sync["attributes"]
    assert (s["database"], s["table"], s["location"], s["partition_columns"]) == ("default", "shipping", "/user/hive/warehouse/shipping", ["dt"])
    assert s["upstream_asset_key"] == "ss_drift_synchronization_for_hive"
    assert pq["attributes"]["file_path"] == "${SDC_WEBHDFS_URL_HADOOPFS_01}/user/hive/warehouse/shipping/dt={row.dt}/sdc-{run_id}.parquet"
    assert pq["attributes"]["upstream_asset_key"] == s["asset_name"] and q["attributes"]["deps"] == [pq["attributes"]["asset_name"]]
    assert q["attributes"]["hql"] == "INVALIDATE METADATA default.shipping"
    assert not [i for i in res.items if i.status == "unmapped"]
    toml = (tmp_path / "r232_hive" / "pyproject.toml").read_text(encoding="utf-8")
    assert "dagster-community-components>=0.10.234" in toml and "impyla" in toml

    # run it: SQLite source, the Hive DDL as a dry run, WebHDFS replaced by a local directory
    full = tmp_path / "r232_hive" / "src" / "r232_hive" / path
    docs = list(yaml.safe_load_all(full.read_text(encoding="utf-8")))
    docs[2]["attributes"]["dry_run"] = True
    ran = []

    class Cursor:                                   # HiveServer2 with no such table yet: SHOW TABLES returns nothing, DDL is recorded
        def execute(self, sql):
            ran.append(sql)

        def fetchall(self):
            return []

        def close(self):
            pass

    class Conn:
        def __init__(self, **kw):
            assert kw["host"] == "hive.example" and kw["port"] == 10000 and kw["database"] == "default"

        def cursor(self):
            return Cursor()

        def close(self):
            pass
    import types
    hive_mod = types.ModuleType("pyhive.hive")
    hive_mod.Connection = Conn
    monkeypatch.setitem(sys.modules, "pyhive", types.ModuleType("pyhive"))
    monkeypatch.setitem(sys.modules, "pyhive.hive", hive_mod)
    monkeypatch.setenv("SDC_HIVE_HOST_HIVEMETADATA_01", "hive.example")
    full.write_text(yaml.safe_dump_all(docs, sort_keys=False), encoding="utf-8")
    src, out = f"sqlite:///{tmp_path / 's.db'}", tmp_path / "hdfs"
    with sa.create_engine(src).begin() as c:
        c.execute(sa.text("CREATE TABLE shipping (id INTEGER, city TEXT, dt TEXT)"))
        c.execute(sa.text("INSERT INTO shipping VALUES (1,'Oslo','2026-01-01'),(2,'Lima','2026-01-02')"))
    monkeypatch.setenv("SDC_SQLALCHEMY_URL_JDBCMULTITABLECONSUMER_01", src)
    monkeypatch.setenv("SDC_WEBHDFS_URL_HADOOPFS_01", out.as_posix())          # a local directory in place of webhdfs://namenode:9870
    sys.path.insert(0, str(tmp_path / "r232_hive" / "src"))
    defs = __import__("r232_hive.definitions", fromlist=["defs"]).defs()
    keys = [dg.AssetKey(a["attributes"]["asset_name"]) for a in docs] + [dg.AssetKey("ss_drift_synchronization_for_hive")]
    r = defs.resolve_implicit_global_asset_job_def().execute_in_process(asset_selection=keys, instance=dg.DagsterInstance.ephemeral())
    assert r.success
    import pandas as pd
    files = sorted(out.rglob("*.parquet"))
    assert [f.parent.name for f in files] == ["dt=2026-01-01", "dt=2026-01-02"]
    assert {f.name for f in files} == {f"sdc-{r.run_id}.parquet"}                    # {run_id} filled (registry 0.10.234, ask R4)
    assert pd.read_parquet(files[0]).to_dict("records") == [{"id": 1, "city": "Oslo"}]
    ddl = [x for x in ran if not x.startswith("SHOW")]
    assert ddl[0] == ("CREATE EXTERNAL TABLE IF NOT EXISTS `default`.`shipping` (`id` BIGINT, `city` STRING) PARTITIONED BY (`dt` STRING) "
                      "STORED AS PARQUET LOCATION '/user/hive/warehouse/shipping'")
    assert [x.split("PARTITION ")[1] for x in ddl[1:]] == ["(`dt`='2026-01-01') LOCATION '/user/hive/warehouse/shipping/dt=2026-01-01'",
                                                           "(`dt`='2026-01-02') LOCATION '/user/hive/warehouse/shipping/dt=2026-01-02'"]
    r2 = defs.resolve_implicit_global_asset_job_def().execute_in_process(asset_selection=keys, instance=dg.DagsterInstance.ephemeral())
    assert r2.success                                                                   # a second run adds a file per partition, as StreamSets did
    assert sorted(f.name for f in (out / "user/hive/warehouse/shipping/dt=2026-01-01").iterdir()) == sorted([f"sdc-{r.run_id}.parquet", f"sdc-{r2.run_id}.parquet"])


def test_hive_drift_with_a_per_record_table_name_keeps_its_stubs_and_says_why(tmp_path, fix):
    res = _hive(tmp_path, fix, "r232_hive_dyn", literal=False)
    stubs = [i for i in res.items if i.status == "unmapped"]
    assert len(stubs) == 4 and all("hive_table_sync route" in i.notes[0] and "record expression" in i.notes[0] for i in stubs)
