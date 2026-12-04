"""Registry 0.10.206 fields the converter now emits, each RUN on Dagster with the real components: `warehouse_pipeline` `dry_run`,
`sql_server_stored_procedure_workspace` `procedures` + `dry_run`, `sql_to_database_asset` `pre_copy_script` and `column_mapping_mode: mapped_only`.
The copy runs against two sqlite files; the stored procedure is only dry-run (it needs a SQL Server for a real call)."""
import json
import os
import sqlite3
import sys

import dagster as dg
import pytest

from adf_to_dagster.convert import convert, write_project
from adf_to_dagster.loader import load
from adf_to_dagster.split import NotEligible

pytest.importorskip("dagster_community_components")
_n = [0]


def _ref(name, kind="DatasetReference"):
    return {"referenceName": name, "type": kind}


def _factory(root, activities, extra_pipelines=()):
    for d in ("pipeline", "dataset", "linkedService"):
        (root / d).mkdir(parents=True, exist_ok=True)
    for ls in ("SrcLS", "DstLS"):
        (root / "linkedService" / f"{ls}.json").write_text(json.dumps({"name": ls, "properties": {"type": "AzureSqlDatabase", "typeProperties": {"connectionString": "Server=x"}}}))
    for name, ls, table in (("SrcT", "SrcLS", "people"), ("DstT", "DstLS", "people_copy")):
        (root / "dataset" / f"{name}.json").write_text(json.dumps({"name": name, "properties": {"linkedServiceName": _ref(ls, "LinkedServiceReference"), "type": "AzureSqlTable",
                                                                                              "typeProperties": {"tableName": table}}}))
    (root / "pipeline" / "Sync.json").write_text(json.dumps({"name": "Sync", "properties": {"activities": activities}}))
    for n, acts in extra_pipelines:
        (root / "pipeline" / f"{n}.json").write_text(json.dumps({"name": n, "properties": {"activities": acts}}))


def _copy(sink_extra=None, translator=None):
    tp = {"source": {"type": "AzureSqlSource", "sqlReaderQuery": "select id, name, extra from people"},
          "sink": {"type": "AzureSqlSink", "writeBehavior": "insert", **(sink_extra or {})}}
    if translator is not None:
        tp["translator"] = translator
    return {"name": "Move", "type": "Copy", "inputs": [_ref("SrcT")], "outputs": [_ref("DstT")], "typeProperties": tp}


def _sproc(name="Refresh", proc="dbo.RefreshPeople", params=None, after="Move", ls="DstLS"):
    return {"name": name, "type": "SqlServerStoredProcedure", "linkedServiceName": _ref(ls, "LinkedServiceReference"),
            "dependsOn": [{"activity": after, "dependencyConditions": ["Succeeded"]}] if after else [],
            "typeProperties": {"storedProcedureName": proc, "storedProcedureParameters": params if params is not None else {"asOf": {"value": "2024-01-02", "type": "String"}}}}


MAP = {"type": "TabularTranslator", "mappings": [{"source": {"name": "id"}, "sink": {"name": "pid"}}, {"source": {"name": "name"}, "sink": {"name": "full_name"}}]}


def _convert(tmp_path, activities, **kw):
    _n[0] += 1
    pkg = f"adoptpkg{_n[0]}"
    _factory(tmp_path / "f", activities, **kw)
    result = convert(load(tmp_path / "f"), pkg=pkg)
    return pkg, result


def test_pre_copy_script_and_a_column_mapping_run_on_the_registry_copy_component(tmp_path, monkeypatch):
    pkg, result = _convert(tmp_path, [_copy({"preCopyScript": "delete from people_copy"}, MAP)])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_sqlcopy_*/defs.yaml")).read_text()
    assert "pre_copy_script: delete from people_copy" in text and "column_mapping_mode: mapped_only" in text and "pid: " not in text.split("column_mapping:")[0]
    src, dst = tmp_path / "src.db", tmp_path / "dst.db"
    with sqlite3.connect(src) as c:
        c.execute("create table people (id integer, name text, extra text)")
        c.executemany("insert into people values (?,?,?)", [(1, "Ann", "x"), (2, "Bo", "y")])
    with sqlite3.connect(dst) as c:
        c.execute("create table people_copy (pid integer, full_name text)")
        c.execute("insert into people_copy values (99, 'old')")
    monkeypatch.setenv("ADF_CONN_SRCLS", f"sqlite:///{src}")
    monkeypatch.setenv("ADF_CONN_DSTLS", f"sqlite:///{dst}")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    key = next(k for k in defs.resolve_asset_graph().get_all_asset_keys() if k.to_user_string().endswith("move"))
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[key], raise_on_error=True)
    assert r.success
    with sqlite3.connect(dst) as c:
        rows = c.execute("select * from people_copy order by pid").fetchall()
        cols = [d[1] for d in c.execute("pragma table_info(people_copy)")]
    assert rows == [(1, "Ann"), (2, "Bo")] and cols == ["pid", "full_name"]            # old row removed, `extra` (unmapped) not written


@pytest.mark.parametrize("sink,translator,why", [
    ({"preCopyScript": {"value": "@concat('delete from ', pipeline().parameters.t)", "type": "Expression"}}, None, "preCopyScript"),
    (None, {"type": "TabularTranslator", "mappings": [{"source": {"ordinal": 1}, "sink": {"name": "pid"}}]}, "ordinal"),
    (None, {"type": "TabularTranslator", "mappings": [{"source": {"name": "id"}, "sink": {"name": "x"}}, {"source": {"name": "name"}, "sink": {"name": "x"}}]}, "one sink column"),
])
def test_copy_cases_the_component_does_not_cover_stay_inline(tmp_path, sink, translator, why):
    from adf_to_dagster import split
    f = load((_factory(tmp_path / "f", [_copy(sink, translator)]) or tmp_path / "f"))
    act = f.pipelines["Sync"].activities[0]
    with pytest.raises(NotEligible, match=r"(?i)" + why):
        split._sqlcopy(f, act)


def test_stored_procedure_becomes_the_declared_component_and_dry_runs_without_a_server(tmp_path, monkeypatch):
    pkg, result = _convert(tmp_path, [_copy(), _sproc()])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_sproc/defs.yaml")).read_text()
    assert "type: dagster_community_components.SqlServerStoredProcedureWorkspaceComponent" in text and "procedure_name: RefreshPeople" in text
    assert "connection_string_env_var: ADF_CONN_DSTLS" in text and "asOf: '2024-01-02'" in text and "key: sproc/dbo/RefreshPeople" in text and "deps:" in text
    monkeypatch.setenv("ADF_DRY_RUN", "1")                       # the gate's setting: no ADF_CONN_DSTLS exists, and nothing connects
    monkeypatch.delenv("ADF_CONN_DSTLS", raising=False)
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    key = dg.AssetKey(["sproc", "dbo", "RefreshPeople"])
    g = defs.resolve_asset_graph()
    assert {k.to_user_string() for k in g.get(key).parent_keys} == {"sync_move"}
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[key], raise_on_error=True)
    assert r.success
    meta = r.get_asset_materialization_events()[0].materialization.metadata
    assert "dry_run" in str(meta["sqlserver/status"].value)


def test_gate4_and_generated_project_have_no_project_components_module(tmp_path):
    pkg, result = _convert(tmp_path, [_copy(), _sproc()])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    assert not (out / "src" / pkg / "components.py").exists()
    assert "dagster-community-components>=0.10.206" in (out / "pyproject.toml").read_text()


def test_a_second_pipeline_calling_the_same_procedure_with_other_parameters_stays_inline(tmp_path):
    pkg, result = _convert(tmp_path, [_sproc(after=None)], extra_pipelines=[("Other", [_sproc("Again", params={"asOf": {"value": "2025-01-01", "type": "String"}}, after=None)])])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_sproc/defs.yaml")).read_text()
    assert ("2024-01-02" in text) != ("2025-01-01" in text)                     # the first pipeline claimed the procedure; the other kept its inline call
    loser = "Sync" if "2025-01-01" in text else "Other"
    assert next(i for i in result.items if i.source == loser).expected.get("asset") == loser.lower()


def test_a_procedure_on_a_second_linked_service_stays_inline(tmp_path):
    pkg, result = _convert(tmp_path, [_sproc(ls="DstLS", after=None), _sproc("Other", proc="dbo.Other", ls="SrcLS", after=None)])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_sproc/defs.yaml")).read_text()
    assert "RefreshPeople" in text and "dbo.Other" not in text


def test_adls_to_database_asset_still_cannot_reproduce_the_inline_text_with_null_value_read(tmp_path, monkeypatch):
    """NOT adopted, and this pins why: the component reads through pandas, and `read_as_text` ignores `null_value`, so an empty field stays '' where the
    inline copy (text values, only the null value as NULL) writes NULL; `null_value` alone infers types ('001' becomes 1). The Azure client is faked, the
    component body and the pandas/SQL path run for real. When a registry release lets the two combine, this fails: adopt the component then."""
    import sqlite3
    import types

    import dagster_community_components as dcc
    from dagster.components.testing import create_defs_folder_sandbox
    csv = b"id,zip,note\n1,001,\n2,002,NA\n"

    class Client:
        def __init__(self, *a, **k): ...
        @classmethod
        def from_connection_string(cls, s): return cls()
        def get_blob_client(self, container, blob): return types.SimpleNamespace(download_blob=lambda: types.SimpleNamespace(readall=lambda: csv))

    blob = types.ModuleType("azure.storage.blob")
    blob.BlobServiceClient = Client
    for name, mod in (("azure", types.ModuleType("azure")), ("azure.storage", types.ModuleType("azure.storage")), ("azure.storage.blob", blob)):
        monkeypatch.setitem(sys.modules, name, mod)
    db = tmp_path / "o.db"
    monkeypatch.setenv("T_DB", f"sqlite:///{db}")
    monkeypatch.setenv("T_CS", "x")
    cls = dcc._load_real_class("ADLSToDatabaseAssetComponent")
    for n, extra in (("as_text", {"read_as_text": True, "null_value": ""}), ("null_only", {"null_value": ""})):
        attrs = {"asset_name": n, "connection_string_env_var": "T_CS", "database_url_env_var": "T_DB", "container_name": "c", "blob_name": "f.csv", "table_name": n,
                 "file_format": "csv", **extra}
        with create_defs_folder_sandbox() as sb:
            path = sb.scaffold_component(component_cls=cls, defs_yaml_contents={"type": f"{cls.__module__}.{cls.__name__}", "attributes": attrs})
            with sb.load_component_and_build_defs(defs_path=path) as (_, defs):
                assert dg.materialize(list(defs.assets), raise_on_error=True).success
    with sqlite3.connect(db) as c:
        assert c.execute("select * from as_text").fetchall() == [("1", "001", ""), ("2", "002", "NA")]        # text kept, but '' is not NULL
        assert c.execute("select * from null_only").fetchall() == [(1, 1, None), (2, 2, None)]               # '001' lost its zeros, 'NA' became NULL
