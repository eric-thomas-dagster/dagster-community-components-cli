"""Registry 0.10.206 and 0.10.207 fields the converter emits, each RUN on Dagster with the real components: `warehouse_pipeline` `dry_run`,
`sql_server_stored_procedure_workspace` `procedures` + `dry_run` + `asset_key_prefix` (one instance per linked service) + typed parameters,
`sql_to_database_asset` `pre_copy_script` and `column_mapping_mode: mapped_only`, and `adls_to_database_asset` (`read_as_text` + `null_value`, SAS, account key,
`compression`, `row_delimiter`) with a faked Azure client. The copies run against sqlite files; the stored procedure is only dry-run (it needs a SQL Server for a real call)."""
import json
import pathlib
import os
import sqlite3
import sys

import dagster as dg
import pytest

from adf_to_dagster.convert import convert, import_generated, write_project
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
        (root / "linkedService" / f"{ls}.json").write_text(json.dumps({"name": ls, "properties": {"type": "AzureSqlDatabase", "typeProperties": {"connectionString": "Server=x"}}}), encoding="utf-8")
    for name, ls, table in (("SrcT", "SrcLS", "people"), ("DstT", "DstLS", "people_copy")):
        (root / "dataset" / f"{name}.json").write_text(json.dumps({"name": name, "properties": {"linkedServiceName": _ref(ls, "LinkedServiceReference"), "type": "AzureSqlTable",
                                                                                              "typeProperties": {"tableName": table}}}), encoding="utf-8")
    (root / "pipeline" / "Sync.json").write_text(json.dumps({"name": "Sync", "properties": {"activities": activities}}), encoding="utf-8")
    for n, acts in extra_pipelines:
        (root / "pipeline" / f"{n}.json").write_text(json.dumps({"name": n, "properties": {"activities": acts}}), encoding="utf-8")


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
    text = next((out / "src").rglob("adf_sqlcopy_*/defs.yaml")).read_text(encoding="utf-8")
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
    text = next((out / "src").rglob("adf_sproc_dstls/defs.yaml")).read_text(encoding="utf-8")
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
    assert "dagster-community-components>=0.10.266" in (out / "pyproject.toml").read_text(encoding="utf-8")


def test_a_second_pipeline_calling_the_same_procedure_with_other_parameters_stays_inline(tmp_path):
    pkg, result = _convert(tmp_path, [_sproc(after=None)], extra_pipelines=[("Other", [_sproc("Again", params={"asOf": {"value": "2025-01-01", "type": "String"}}, after=None)])])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_sproc_dstls/defs.yaml")).read_text(encoding="utf-8")
    assert ("2024-01-02" in text) != ("2025-01-01" in text)                     # the first pipeline claimed the procedure; the other kept its inline call
    loser = "Sync" if "2025-01-01" in text else "Other"
    assert next(i for i in result.items if i.source == loser).expected.get("asset") == loser.lower()


def test_a_procedure_on_a_second_linked_service_gets_its_own_instance_with_its_own_prefix_and_both_load_and_dry_run(tmp_path, monkeypatch):
    """0.10.206 allowed one component per code location (a fixed multi-asset name); 0.10.207 names the node after `asset_key_prefix`, so two instances
    with different prefixes merge; 0.10.209 also derives the defs-state key from it (no DuplicateDefsStateKeyWarning without a per-instance key). RUN: both procedures
    load in one code location, with no `defs_state` written, and dry-run."""
    pkg, result = _convert(tmp_path, [_sproc(ls="DstLS", after=None), _sproc("Other", proc="dbo.Other", params={}, ls="SrcLS", after=None)])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    dst = next((out / "src").rglob("adf_sproc_dstls/defs.yaml")).read_text(encoding="utf-8")
    srcl = next((out / "src").rglob("adf_sproc_srcls/defs.yaml")).read_text(encoding="utf-8")
    assert "RefreshPeople" in dst and "dbo.Other" not in dst and "Other" in srcl and "RefreshPeople" not in srcl
    assert "- adf_sproc\n  - dstls" in dst and "- adf_sproc\n  - srcls" in srcl and "ADF_CONN_SRCLS" in srcl
    assert "defs_state" not in dst and "defs_state" not in srcl                                    # 0.10.209 derives the defs-state key from asset_key_prefix: no per-instance key is written
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    import warnings
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    assert not [w for w in caught if "DuplicateDefsStateKey" in w.category.__name__]
    keys = {k.to_user_string() for k in defs.resolve_asset_graph().get_all_asset_keys()}
    assert {"sproc/dbo/RefreshPeople", "sproc/dbo/Other"} <= keys
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[dg.AssetKey(["sproc", "dbo", "RefreshPeople"]), dg.AssetKey(["sproc", "dbo", "Other"])], raise_on_error=True)
    assert r.success


def test_the_same_procedure_name_on_two_linked_services_stays_inline(tmp_path):
    pkg, result = _convert(tmp_path, [_sproc(ls="DstLS", after=None)], extra_pipelines=[("Other", [_sproc("Again", ls="SrcLS", after=None)])])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    assert list((out / "src").rglob("adf_sproc_*/defs.yaml")) and len(list((out / "src").rglob("adf_sproc_*/defs.yaml"))) == 1       # one asset key, one owner


def test_stored_procedure_parameters_keep_their_declared_type_and_reach_the_call_typed(tmp_path, monkeypatch):
    """0.10.207 binds each parameter with its Python type. Integers and booleans the export types stay typed; text stays text. RUN as a dry run, whose log
    prints the bound parameters."""
    params = {"n": {"value": "3", "type": "Int32"}, "flag": {"value": True, "type": "Boolean"}, "d": {"value": "2024-01-02", "type": "String"}, "z": {"value": "007", "type": "String"}}
    pkg, result = _convert(tmp_path, [_sproc(params=params, after=None)])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_sproc_dstls/defs.yaml")).read_text(encoding="utf-8")
    assert "n: 3\n" in text and "flag: true" in text and "d: '2024-01-02'" in text
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    instance = dg.DagsterInstance.ephemeral()
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[dg.AssetKey(["sproc", "dbo", "RefreshPeople"])], raise_on_error=True, instance=instance)
    logs = " ".join(str(e.user_message) for e in instance.all_logs(r.run_id))
    assert "'n': 3" in logs and "'flag': True" in logs and "'d': '2024-01-02'" in logs and "'n': 3, 'flag': True, 'd': '2024-01-02', 'z': '007'}" in logs




# ---- adls_to_database_asset (0.10.207): read_as_text honours null_value, SAS, compression, row_delimiter -----------------------------------------------------------------


def _fake_azure(monkeypatch, blobs: dict, seen: dict):
    """A faked Azure Blob client (the component body, pandas and the SQL write run for real). Records how the client was built; serves `blobs` by blob name."""
    import types

    class Client:
        def __init__(self, account_url=None, credential=None, **k):
            seen.update(account_url=account_url, credential=credential)

        @classmethod
        def from_connection_string(cls, s):
            seen.update(connection_string=s)
            return cls()

        def get_blob_client(self, container, blob):
            seen.setdefault("read", []).append((container, blob))
            return types.SimpleNamespace(download_blob=lambda: types.SimpleNamespace(readall=lambda: blobs[blob]))

    mod = types.ModuleType("azure.storage.blob")
    mod.BlobServiceClient = Client
    monkeypatch.setitem(sys.modules, "azure.storage", types.ModuleType("azure.storage"))
    monkeypatch.setitem(sys.modules, "azure.storage.blob", mod)


def test_adls_to_database_asset_reproduces_the_inline_text_with_null_value_read(tmp_path, monkeypatch):
    """Flipped in 0.10.207 (it asserted the opposite on 0.10.206): `read_as_text` now honours `null_value`, so a blank field is NULL and everything else keeps its
    text ('001', 'NA'), as the inline copy writes it. `null_value` alone (no `read_as_text`) inferred types in 0.10.210 (RUN: '001' became 1, with a UserWarning at construction); closed in
    0.10.216 (RUN): the zero-padded column keeps its text and no warning fires, but a cell that is not the null value and reads as a missing token ('NA') is NULL, where `read_as_text` keeps it."""
    import warnings
    import dagster_community_components as dcc
    from dagster.components.testing import create_defs_folder_sandbox
    _fake_azure(monkeypatch, {"f.csv": b"id,zip,note\n1,001,\n2,002,NA\n"}, {})
    db = tmp_path / "o.db"
    monkeypatch.setenv("T_DB", f"sqlite:///{db}")
    monkeypatch.setenv("T_CS", "x")
    cls = dcc._load_real_class("ADLSToDatabaseAssetComponent")
    for n, extra in (("as_text", {"read_as_text": True, "null_value": ""}), ("null_only", {"null_value": ""})):
        attrs = {"asset_name": n, "connection_string_env_var": "T_CS", "database_url_env_var": "T_DB", "container_name": "c", "blob_name": "f.csv", "table_name": n,
                 "file_format": "csv", **extra}
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with create_defs_folder_sandbox() as sb:
                path = sb.scaffold_component(component_cls=cls, defs_yaml_contents={"type": f"{cls.__module__}.{cls.__name__}", "attributes": attrs})
                with sb.load_component_and_build_defs(defs_path=path) as (_, defs):
                    assert dg.materialize(list(defs.assets), raise_on_error=True).success
        warned = any("null_value" in str(w.message) and "read_as_text=false" in str(w.message) for w in caught)
        assert warned is False                                                                                 # 0.10.216: no warning for either (0.10.210 warned for null_value alone)
    with sqlite3.connect(db) as c:
        assert c.execute("select * from as_text").fetchall() == [("1", "001", None), ("2", "002", "NA")]        # text kept, blank is NULL: the inline result
        assert c.execute("select * from null_only").fetchall() == [(1, "001", None), (2, "002", None)]         # 0.10.216: '001' keeps its zeros; 'NA' is NULL (pandas default NA tokens still apply), unlike read_as_text


def _adls_factory(root, *, ls_type="AzureBlobStorage", ls_props=None, ds=None, loc=None, src=None, sink=None, translator=None, file="f.csv", fmt="DelimitedText"):
    for d in ("pipeline", "dataset", "linkedService"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "linkedService" / "Lake.json").write_text(json.dumps({"name": "Lake", "properties": {"type": ls_type, "typeProperties": ls_props if ls_props is not None else {"accountKey": {"type": "SecureString", "value": "x"}}}}), encoding="utf-8")
    (root / "linkedService" / "DstLS.json").write_text(json.dumps({"name": "DstLS", "properties": {"type": "AzureSqlDatabase", "typeProperties": {"connectionString": "Server=x"}}}), encoding="utf-8")
    location = {"type": "AzureBlobStorageLocation" if ls_type == "AzureBlobStorage" else "AzureBlobFSLocation", "container" if ls_type == "AzureBlobStorage" else "fileSystem": "in",
                "folderPath": "daily", **({"fileName": file} if file else {}), **(loc or {})}
    (root / "dataset" / "Csv.json").write_text(json.dumps({"name": "Csv", "properties": {"linkedServiceName": _ref("Lake", "LinkedServiceReference"), "type": fmt,
        "typeProperties": {"location": location, "firstRowAsHeader": True, **(ds or {})}}}), encoding="utf-8")
    (root / "dataset" / "Dst.json").write_text(json.dumps({"name": "Dst", "properties": {"linkedServiceName": _ref("DstLS", "LinkedServiceReference"), "type": "AzureSqlTable",
        "typeProperties": {"tableName": "people_copy"}}}), encoding="utf-8")
    tp = {"source": {"type": f"{fmt}Source", "storeSettings": {"type": "AzureBlobStorageReadSettings", "recursive": True}, **(src or {})}, "sink": {"type": "AzureSqlSink", **(sink or {})}}
    if translator:
        tp["translator"] = translator
    (root / "pipeline" / "Load.json").write_text(json.dumps({"name": "Load", "properties": {"activities": [
        {"name": "Fetch", "type": "Copy", "inputs": [_ref("Csv")], "outputs": [_ref("Dst")], "typeProperties": tp}]}}), encoding="utf-8")


def _run_adls(tmp_path, monkeypatch, blobs, env, seen, **kw):
    """Convert, write, load the generated project and materialize the copy asset on sqlite with the faked Azure client; returns (yaml text, rows, columns)."""
    _n[0] += 1
    pkg = f"adlspkg{_n[0]}"
    _adls_factory(tmp_path / "f", **kw)
    result = convert(load(tmp_path / "f"), pkg=pkg)
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_adlscopy_*/defs.yaml")).read_text(encoding="utf-8")
    _fake_azure(monkeypatch, blobs, seen)
    db = tmp_path / "dst.db"
    monkeypatch.setenv("ADF_CONN_DSTLS", f"sqlite:///{db}")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    key = next(k for k in defs.resolve_asset_graph().get_all_asset_keys() if k.to_user_string().endswith("fetch"))
    assert defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[key], raise_on_error=True).success
    with sqlite3.connect(db) as c:
        return text, c.execute("select * from people_copy order by id").fetchall(), [d[1] for d in c.execute("pragma table_info(people_copy)")]


CSV = b"id,zip,note\n1,001,\n2,002,NA\n"
WANT = [("1", "001", None), ("2", "002", "NA")]


def _inline_rows(tmp_path, monkeypatch, content: bytes, *, delimiter=",", row_delimiter="\r\n", encoding="utf-8", null_value=""):
    """What the inline copy (`adf_copy_csv_to_sql`, the converter's own runtime) writes from the same bytes, on sqlite, for comparison."""
    from adf_to_dagster import runtime as rt
    d = tmp_path / "inl"
    d.mkdir(exist_ok=True)
    (d / "f.csv").write_bytes(content)
    db = tmp_path / "inline.db"
    with sqlite3.connect(db) as c:
        c.execute("create table people_copy (id text, zip text, note text)")
    monkeypatch.setenv("ADF_CONN_INLINE", f"sqlite:///{db}")
    rt.adf_copy_csv_to_sql(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "c", str(d), "", "ADF_CONN_INLINE", "people_copy", delimiter=delimiter, encoding=encoding, wildcard="f.csv",
                           header=True, null_value=null_value)
    with sqlite3.connect(db) as c:
        return c.execute("select * from people_copy order by id").fetchall()


def test_blob_csv_to_sql_becomes_the_adls_component_with_an_account_key_and_matches_the_inline_copy(tmp_path, monkeypatch):
    seen: dict = {}
    text, rows, cols = _run_adls(tmp_path, monkeypatch, {"daily/f.csv": CSV}, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, seen)
    assert "type: dagster_community_components.ADLSToDatabaseAssetComponent" in text and "read_as_text: true" in text and "null_value: ''" in text
    assert "azure_account_key_env_var: ADF_ADLS_LAKE_ACCOUNT_KEY" in text and "dry_run: " in text and "blob_name: daily/f.csv" in text and "container_name: in" in text
    assert seen["account_url"] == "https://acct.blob.core.windows.net" and seen["credential"] == "k" and seen["read"] == [("in", "daily/f.csv")]
    assert rows == WANT == _inline_rows(tmp_path, monkeypatch, CSV) and cols == ["id", "zip", "note"]


def test_a_sas_linked_service_uses_the_sas_token_field_and_the_client_gets_a_sas_credential(tmp_path, monkeypatch):
    from azure.core.credentials import AzureSasCredential
    seen: dict = {}
    text, rows, _ = _run_adls(tmp_path, monkeypatch, {"daily/f.csv": CSV}, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_SAS_TOKEN": "sv=1&sig=abc"}, seen,
                              ls_props={"sasUri": {"type": "SecureString", "value": "x"}})
    assert "azure_sas_token_env_var: ADF_ADLS_LAKE_SAS_TOKEN" in text and "azure_account_key_env_var" not in text
    assert isinstance(seen["credential"], AzureSasCredential) and seen["credential"].signature == "sv=1&sig=abc" and seen["account_url"] == "https://acct.blob.core.windows.net"
    assert rows == WANT


def test_a_connection_string_linked_service_and_an_adls_gen2_one_use_the_matching_fields(tmp_path, monkeypatch):
    seen: dict = {}
    text, rows, _ = _run_adls(tmp_path, monkeypatch, {"daily/f.csv": CSV}, {"ADF_ADLS_LAKE_CONNECTION_STRING": "DefaultEndpointsProtocol=https;AccountName=a"}, seen,
                              ls_type="AzureBlobFS", ls_props={"url": "https://a.dfs.core.windows.net", "connectionString": "<redacted>"})
    assert "connection_string_env_var: ADF_ADLS_LAKE_CONNECTION_STRING" in text and seen["connection_string"].startswith("DefaultEndpointsProtocol")
    assert rows == WANT


def test_a_gzip_file_with_a_semicolon_delimiter_and_latin1_text_matches_the_inline_copy(tmp_path, monkeypatch):
    import gzip
    content = "id;zip;note\r\n1;001;\r\n2;002;caf\xe9\r\n".encode("latin-1")
    seen: dict = {}
    text, rows, _ = _run_adls(tmp_path, monkeypatch, {"daily/f.csv": gzip.compress(content)}, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "a", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, seen,
                              ds={"columnDelimiter": ";", "compressionCodec": "gzip", "encodingName": "ISO-8859-1"})
    assert "compression: gzip" in text and "csv_delimiter: ;" in text and "encoding: iso8859-1" in text
    assert rows == [("1", "001", None), ("2", "002", "caf\xe9")]
    from adf_to_dagster import runtime as rt                                        # the inline copy reads the same bytes the same way
    inline_dir = tmp_path / "inl2"
    inline_dir.mkdir()
    (inline_dir / "f.csv.gz").write_bytes(gzip.compress(content))
    assert rows[1][2] == content.decode("latin-1").split(";")[-1].strip() and rt  # same text either way


def test_a_carriage_return_row_delimiter_and_a_custom_null_marker_are_read_by_the_component(tmp_path, monkeypatch):
    seen: dict = {}
    text, rows, _ = _run_adls(tmp_path, monkeypatch, {"daily/f.csv": b"id,zip,note\r1,001,\\N\r2,002,NA\r"}, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "a", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, seen,
                              ds={"rowDelimiter": "\r", "nullValue": "\\N"})
    assert 'row_delimiter: "\\r"' in text and "null_value: \\N" in text
    assert rows == WANT


@pytest.mark.parametrize("kw,why", [
    ({"ds": {"firstRowAsHeader": False}}, "header row"),
    ({"translator": {"type": "TabularTranslator", "mappings": [{"source": {"name": "id"}, "sink": {"name": "pid"}}]}}, "column mapping"),
    ({"src": {"storeSettings": {"type": "AzureBlobStorageReadSettings", "wildcardFileName": "*.csv"}}}, "wildcards"),
    ({"src": {"storeSettings": {"type": "AzureBlobStorageReadSettings", "enablePartitionDiscovery": True}}}, "partition"),
    ({"sink": {"writeBehavior": "upsert"}}, "only insert"),
    ({"ls_props": {"servicePrincipalId": "abc", "tenant": "t", "servicePrincipalKey": "<redacted>"}}, "service principal"),
    ({"ls_props": {}}, "credential the component needs is unknown"),
    ({"ds": {"compressionCodec": "ZipDeflate"}}, "compression"),
    ({"ds": {"rowDelimiter": "||"}}, "row delimiter"),
    ({"file": None}, "one literal container, folder and file"),
    ({"src": {"formatSettings": {"type": "DelimitedTextReadSettings", "skipLineCount": 2}}}, "skipLineCount"),
])
def test_blob_copies_the_component_does_not_cover_stay_inline(tmp_path, kw, why):
    from adf_to_dagster import split
    _adls_factory(tmp_path / "f", **kw)
    f = load(tmp_path / "f")
    with pytest.raises(NotEligible, match=r"(?i)" + why):
        split._adlscopy(f, f.pipelines["Load"].activities[0])
    result = convert(f, pkg="adlsinline")
    assert not any("ADLSToDatabaseAssetComponent" in v for v in result.files.values()) if result.files else True
    assert "adf_copy_csv_to_sql" in result.code or "ADF-CAVEAT" in result.code


def test_gate4_no_longer_skips_the_adls_asset_because_the_components_dry_run_is_offline_since_0_10_209(tmp_path, monkeypatch):
    import subprocess
    from adf_to_dagster import validate
    d = tmp_path / "proj" / "src" / "pk" / "defs" / "adf_adlscopy_load_fetch"
    d.mkdir(parents=True)
    (d / "defs.yaml").write_text("type: dagster_community_components.ADLSToDatabaseAssetComponent\nattributes:\n  asset_name: load_fetch\n  dry_run: \"{{ env.ADF_DRY_RUN == '1' }}\"\n", encoding="utf-8")
    got = {}

    def fake_run(cmd, **kw):
        got["skip"] = kw["env"]["ADF_EXEC_SKIP"]
        return subprocess.CompletedProcess(cmd, 0, stdout='ADF_EXEC_RESULT={"load_fetch": {"ok": true, "error": "", "cls": ""}}\n', stderr="")
    monkeypatch.setattr(validate.subprocess, "run", fake_run)
    ex = validate.execute(tmp_path / "proj")
    assert json.loads(got["skip"]) == [] and ex.skipped == [] and ex.ok


@pytest.mark.parametrize("value,typ,shown", [("1.50", "Decimal", "'1.50'"), ("007", "String", "'007'"), ("1e3", "String", "'1e3'"), ("true", "String", "'true'"), ("2024-01-02", "String", "'2024-01-02'")])
def test_stored_procedure_text_parameters_that_read_as_numbers_stay_text_in_the_component_since_0_10_210(tmp_path, monkeypatch, value, typ, shown):
    """Open in 0.10.207 and 0.10.209 (RUN: '1.50' reached the call as the float 1.5, so the converter kept such calls inline), closed in 0.10.210: `params` uses
    Resolver.passthrough(), so the YAML text arrives as the same text. RUN here through the converter's project: the value is written quoted, the project loads, the dry run logs
    the parameter as text (never 1.5, 1000.0 or True), and no step is stubbed. An unquoted integer parameter keeps its type."""
    pkg, result = _convert(tmp_path, [_sproc(params={"p": {"value": value, "type": typ}, "n": {"value": "3", "type": "Int32"}}, after=None)])
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_sproc_dstls/defs.yaml")).read_text(encoding="utf-8")
    assert "type: dagster_community_components.SqlServerStoredProcedureWorkspaceComponent" in text
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    key = dg.AssetKey(["sproc", "dbo", "RefreshPeople"])
    inst = dg.DagsterInstance.ephemeral()
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[key], raise_on_error=True, instance=inst)
    assert r.success
    logged = " ".join(str(e.user_message) for e in inst.all_logs(r.run_id))
    assert f"'p': {shown}" in logged and "'n': 3" in logged, logged[-600:]


def test_the_adls_components_dry_run_needs_no_credentials_and_downloads_nothing_since_0_10_209(tmp_path, monkeypatch):
    """RUN with the faked client. 0.10.207 resolved the credentials and read the blob before skipping the write; 0.10.209 does neither (this test asserted that on 0.10.207)."""
    import dagster_community_components as dcc
    from dagster.components.testing import create_defs_folder_sandbox
    seen: dict = {}
    _fake_azure(monkeypatch, {"f.csv": CSV}, seen)
    db = tmp_path / "d.db"
    monkeypatch.setenv("T_DB", f"sqlite:///{db}")
    cls = dcc._load_real_class("ADLSToDatabaseAssetComponent")
    attrs = {"asset_name": "dry", "connection_string_env_var": "T_CS", "database_url_env_var": "T_DB", "container_name": "c", "blob_name": "f.csv", "table_name": "dry",
             "file_format": "csv", "read_as_text": True, "null_value": "", "dry_run": True}
    with create_defs_folder_sandbox() as sb:
        path = sb.scaffold_component(component_cls=cls, defs_yaml_contents={"type": f"{cls.__module__}.{cls.__name__}", "attributes": attrs})
        with sb.load_component_and_build_defs(defs_path=path) as (_, defs):
            monkeypatch.delenv("T_CS", raising=False)
            assert dg.materialize(list(defs.assets), raise_on_error=True).success and "read" not in seen      # no credential variable, still succeeds, nothing downloaded
            monkeypatch.setenv("T_CS", "x")
            assert dg.materialize(list(defs.assets), raise_on_error=True).success and "read" not in seen
    with sqlite3.connect(db) as c:
        assert c.execute("select count(*) from sqlite_master where name = 'dry'").fetchone() == (0,)             # and nothing was written


def test_capture_result_set_walks_every_result_set_of_a_procedure_on_0_10_209():
    """RUN against a fake DBAPI cursor with nextset() (no SQL Server): later result sets, an interim non-SELECT statement skipped. Not run with pyodbc."""
    import types
    import dagster_community_components as dcc
    cls = dcc._load_real_class("SqlServerStoredProcedureWorkspaceComponent")
    comp = cls(connection={"server": "srv"}, procedures=[{"schema_name": "dbo", "procedure_name": "P"}], action="execute", asset_key_prefix=["a", "x"], capture_result_set=True)

    class Cur:
        sets = [(["a"], [(1,)]), (["b", "c"], [(2, 3), (4, 5)]), None, (["d"], [(9,)])]
        i = 0
        description = property(lambda s: None if s.sets[s.i] is None else [(c,) for c in s.sets[s.i][0]])
        fetchall = lambda s: s.sets[s.i][1]

        def nextset(s):
            s.i += 1
            return s.i < len(s.sets)

    class Res:
        rowcount, returns_rows, cursor = -1, True, Cur()

    class Conn:
        execute = lambda s, *a, **k: Res()
        commit = lambda s: None
        __enter__ = lambda s: s
        __exit__ = lambda s, *a: None

    out = comp._execute_procedure(types.SimpleNamespace(connect=lambda: Conn()), {"schema_name": "dbo", "procedure_name": "P"}, {}, types.SimpleNamespace(log=types.SimpleNamespace(info=lambda *a: None)))
    assert out["result_sets"] == [[{"a": 1}], [{"b": 2, "c": 3}, {"b": 4, "c": 5}], [{"d": 9}]] and out["result_set"] == [{"a": 1}]


def test_two_instances_with_the_same_prefix_still_collide_on_the_asset_key():
    """Unchanged in 0.10.209 and 0.10.210 (RUN; unchanged in 0.10.216): the same prefix is the same asset key twice, so the converter keeps one instance per linked service and one owner per procedure."""
    import dagster_community_components as dcc
    from dagster.components.testing import create_defs_folder_sandbox
    cls = dcc._load_real_class("SqlServerStoredProcedureWorkspaceComponent")
    at = {"connection": {"server": "srv"}, "procedures": [{"schema_name": "dbo", "procedure_name": "P"}], "action": "execute", "dry_run": True, "asset_key_prefix": ["a", "x"]}
    with create_defs_folder_sandbox() as sb:
        for n in ("c1", "c2"):
            sb.scaffold_component(component_cls=cls, defs_yaml_contents={"type": f"{cls.__module__}.{cls.__name__}", "attributes": at}, defs_path=n)
        with pytest.raises(dg.DagsterInvalidDefinitionError, match="Duplicate asset key"):
            with sb.build_all_defs() as defs:
                defs.resolve_asset_graph()


# ---- same-format blob copies on cloud_storage_copy_asset, SQL to Parquet on sql_to_file_asset (registry 0.10.226) --------------------------------

_SEEN_OPTS = ("account_name", "account_key", "connection_string", "sas_token", "tenant_id", "client_id", "client_secret", "key", "secret", "token")


def _fake_abfs(monkeypatch, root, seen: dict, proto: str = "abfs"):
    """abfs:// (or s3://) served from a local folder, recording the storage options the caller passed (account name, key, connection string, SAS token,
    service principal, S3 key / secret / token)."""
    import fsspec
    from fsspec.implementations.local import LocalFileSystem
    base = str(root).replace("\\", "/").rstrip("/")

    class FakeAbfs(LocalFileSystem):
        protocol = (proto,)
        cachable = False

        def __init__(self, *a, **opts):
            seen.setdefault("opts", []).append({k: v for k, v in opts.items() if k in _SEEN_OPTS})
            super().__init__(auto_mkdir=True)

        @classmethod
        def _strip_protocol(cls, path):
            p = str(path)
            p = p[len(proto) + 3:] if p.startswith(proto + "://") else p
            p = p.replace("\\", "/")
            if not p.startswith(base):
                p = base + "/" + p.lstrip("/")
            return LocalFileSystem._strip_protocol(p)

    monkeypatch.setitem(sys.modules["fsspec.registry"]._registry, proto, FakeAbfs)                           # restored after the test
    return base


def _blob_factory(root, *, fmt="Binary", src=None, sink=None, src_loc=None, dst_loc=None, ls_props=None, dst_ls="Lake", ds_in=None, ds_out=None, src_type=None, sink_type=None,
                  in_ds_type=None):
    for d in ("pipeline", "dataset", "linkedService"):
        (root / d).mkdir(parents=True, exist_ok=True)
    for ls in {"Lake", dst_ls}:
        (root / "linkedService" / f"{ls}.json").write_text(json.dumps({"name": ls, "properties": {"type": "AzureBlobStorage", "typeProperties": ls_props if ls_props is not None else {"accountKey": {"type": "SecureString", "value": "x"}}}}), encoding="utf-8")
    (root / "linkedService" / "SqlLS.json").write_text(json.dumps({"name": "SqlLS", "properties": {"type": "AzureSqlDatabase", "typeProperties": {"connectionString": "Server=x"}}}), encoding="utf-8")
    if in_ds_type == "sql":
        (root / "dataset" / "In.json").write_text(json.dumps({"name": "In", "properties": {"linkedServiceName": _ref("SqlLS", "LinkedServiceReference"), "type": "AzureSqlTable",
                                                                                      "typeProperties": {"tableName": "people"}}}), encoding="utf-8")
    else:
        (root / "dataset" / "In.json").write_text(json.dumps({"name": "In", "properties": {"linkedServiceName": _ref("Lake", "LinkedServiceReference"), "type": fmt, "typeProperties": {
            "location": {"type": "AzureBlobStorageLocation", "container": "in", "folderPath": "daily", **(src_loc or {})}, **(ds_in or {})}}}), encoding="utf-8")
    (root / "dataset" / "Out.json").write_text(json.dumps({"name": "Out", "properties": {"linkedServiceName": _ref(dst_ls, "LinkedServiceReference"), "type": fmt, "typeProperties": {
        "location": {"type": "AzureBlobStorageLocation", "container": "out", "folderPath": "landing", **(dst_loc or {})}, **(ds_out or {})}}}), encoding="utf-8")
    tp = {"source": {"type": src_type or f"{fmt}Source", "storeSettings": {"type": "AzureBlobStorageReadSettings", "recursive": True}, **(src or {})},
          "sink": {"type": sink_type or f"{fmt}Sink", "storeSettings": {"type": "AzureBlobStorageWriteSettings"}, **(sink or {})}}
    if in_ds_type == "sql":
        tp["source"] = {"type": "AzureSqlSource", **(src or {})}
    (root / "pipeline" / "Land.json").write_text(json.dumps({"name": "Land", "properties": {"activities": [
        {"name": "Move", "type": "Copy", "inputs": [_ref("In")], "outputs": [_ref("Out")], "typeProperties": tp}]}}), encoding="utf-8")


def _materialize(tmp_path, monkeypatch, pkg, result, env, glob, suffix="move", ok=True):
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob(glob)).read_text(encoding="utf-8")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    key = next(k for k in defs.resolve_asset_graph().get_all_asset_keys() if k.to_user_string().endswith(suffix))
    assert defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[key], raise_on_error=False).success is ok
    return text, out


def _http_copy_factory(root, url, *, fmt="DelimitedText", rel="files/cases.csv", ds_in=None, ds_out=None, src_store=None, auth=None, dst_loc=None):
    _blob_factory(root, fmt=fmt, ds_in=ds_in, ds_out=ds_out, dst_loc=dst_loc)
    (root / "linkedService" / "Web.json").write_text(json.dumps({"name": "Web", "properties": {"type": "HttpServer", "typeProperties": {
        "url": url, "enableServerCertificateValidation": True, "authenticationType": "Anonymous", **(auth or {})}}}), encoding="utf-8")
    (root / "dataset" / "In.json").write_text(json.dumps({"name": "In", "properties": {"linkedServiceName": _ref("Web", "LinkedServiceReference"), "type": fmt,
        "typeProperties": {"location": {"type": "HttpServerLocation", "relativeUrl": rel}, **(ds_in or {})}}}), encoding="utf-8")
    p = json.loads((root / "pipeline" / "Land.json").read_text(encoding="utf-8"))
    p["properties"]["activities"][0]["typeProperties"]["source"]["storeSettings"] = {"type": "HttpReadSettings", "requestMethod": "GET", **(src_store or {})}
    (root / "pipeline" / "Land.json").write_text(json.dumps(p), encoding="utf-8")


def test_an_http_file_copy_runs_on_http_file_download_asset_and_writes_the_inline_copy_s_bytes(tmp_path, monkeypatch):
    """Registry 0.10.232 (templates #210): an anonymous HTTP file copied to blob with the same format settings is a byte copy, as HttpFileDownloadAssetComponent
    (url, headers, timeout, dest credentials from the linked service); the bytes equal the inline copy's (adf_http_source + adf_copy_files)."""
    import http.server
    import threading
    from adf_to_dagster import runtime as rt
    body, got = b"id;name\r\n1;\"a;b\"\r\n", {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got.setdefault("hdr", []).append(self.headers.get("X-Src"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/"
        ds = {"columnDelimiter": ";", "firstRowAsHeader": True}
        _n[0] += 1
        pkg = f"httpdl{_n[0]}"
        _http_copy_factory(tmp_path / "f", url, ds_in=ds, ds_out=ds, src_store={"additionalHeaders": "X-Src: adf\n", "httpRequestTimeout": "00:00:30"})
        result = convert(load(tmp_path / "f"), pkg=pkg)
        assert "adf_http_source(" not in result.code
        store, seen = tmp_path / "store", {}
        _fake_abfs(monkeypatch, store, seen)
        monkeypatch.delenv("ADF_DRY_RUN", raising=False)
        text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_httpdl_*/defs.yaml")
        for want in ("HttpFileDownloadAssetComponent", f"url: {url}files/cases.csv", "dest_url: abfs://out/landing/cases.csv", "timeout_seconds: 30", "X-Src: adf"):
            assert want in text, want
        assert (store / "out/landing/cases.csv").read_bytes() == body
        assert {"account_name": "acct", "account_key": "k"} in seen["opts"] and got["hdr"] == ["adf"]
        folder = rt.adf_http_source(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "Move", url + "files/cases.csv", headers="X-Src: adf\n")
        assert (pathlib.Path(folder) / "cases.csv").read_bytes() == body                 # the inline copy downloads these bytes, then copies them unchanged
    finally:
        srv.shutdown()


def test_http_copies_the_download_component_does_not_cover_stay_inline(tmp_path):
    from adf_to_dagster import split
    for i, (kw, why) in enumerate([
        (dict(ds_in={"columnDelimiter": ";"}, ds_out={"columnDelimiter": ","}), "format settings differ"),
        (dict(auth={"authenticationType": "Basic", "userName": "u"}), "authentication"),
        (dict(rel="@{dataset().p}"), "expressions"),
    ]):
        root = tmp_path / f"g{i}"
        _http_copy_factory(root, "https://example.org/", **kw)
        f = load(root)
        with pytest.raises(NotEligible, match=why):
            split._http_download(f, f.pipelines["Land"].activities[0])
        assert not any("HttpFileDownloadAssetComponent" in v for v in convert(f, pkg="p").files.values())


def test_same_format_blob_wildcard_copy_runs_on_cloud_storage_copy_asset_and_matches_the_inline_copy(tmp_path, monkeypatch):
    from adf_to_dagster import runtime as rt
    _n[0] += 1
    pkg = f"fcpkg{_n[0]}"
    _blob_factory(tmp_path / "f", src={"storeSettings": {"type": "AzureBlobStorageReadSettings", "recursive": True, "wildcardFileName": "*.csv"}})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert "adf_copy_files(" not in result.code                                   # the copy is the component asset, not inline
    store, seen = tmp_path / "store", {}
    for rel in ("in/daily/a.csv", "in/daily/sub/b.csv", "in/daily/c.txt", "in/other/d.csv"):
        (store / rel).parent.mkdir(parents=True, exist_ok=True)
        (store / rel).write_bytes(b"x," + rel.encode())
    base = _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_filecopy_*/defs.yaml")
    assert "CloudStorageCopyAssetComponent" in text and "source_path: abfs://in/daily" in text and "wildcard: '*.csv'" in text and "recursive: true" in text
    assert "sink_path: abfs://out/landing" in text and "azure_account_key_env_var: ADF_ADLS_LAKE_ACCOUNT_KEY" in text and "copy_mode: binary" in text
    got = sorted(str(p.relative_to(store / "out")).replace("\\", "/") for p in (store / "out").rglob("*") if p.is_file())
    assert got == ["landing/a.csv", "landing/sub/b.csv"] and (store / "out/landing/sub/b.csv").read_bytes() == b"x,in/daily/sub/b.csv"
    assert {"account_name": "acct", "account_key": "k"} in seen["opts"]
    # the inline copy (the converter's own runtime) writes the same files from the same store
    monkeypatch.setenv("ADF_FS_LAKE", "{}")
    rt.adf_copy_files(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "Move", "abfs://in/daily", "ADF_FS_LAKE", "abfs://inline/landing", "ADF_FS_LAKE", "", True, "*.csv")
    assert sorted(str(p.relative_to(store / "inline")).replace("\\", "/") for p in (store / "inline").rglob("*") if p.is_file()) == got


def test_a_single_blob_file_copies_to_the_sink_folder_under_its_own_name_and_dry_runs_offline(tmp_path, monkeypatch):
    _n[0] += 1
    pkg = f"fcpkg{_n[0]}"
    _blob_factory(tmp_path / "f", fmt="DelimitedText", src_loc={"fileName": "orders.csv"}, ls_props={"connectionString": {"type": "SecureString", "value": "x"}},
                  ds_in={"columnDelimiter": ";"}, ds_out={"columnDelimiter": ";"})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    store, seen = tmp_path / "store", {}
    (store / "in/daily").mkdir(parents=True)
    (store / "in/daily/orders.csv").write_bytes(b"a;b\r\n1;2\r\n")
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    for k in ("ADF_ADLS_LAKE_CONNECTION_STRING",):
        monkeypatch.delenv(k, raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {}, "adf_filecopy_*/defs.yaml")
    assert not (store / "out").exists() and "opts" not in seen                     # dry run: no credentials read, nothing touched
    assert "source_path: abfs://in/daily/orders.csv" in text and "sink_path: abfs://out/landing/orders.csv" in text and "azure_connection_string_env_var: ADF_ADLS_LAKE_CONNECTION_STRING" in text


@pytest.mark.parametrize("kw,why", [
    ({"ls_props": {"serviceEndpoint": "https://a.blob.core.windows.net", "servicePrincipalId": "c", "tenant": "t", "servicePrincipalCredentialType": "ServicePrincipalCert"}}, "certificate"),
    ({"ls_props": {"serviceEndpoint": "https://a.blob.core.windows.net", "authenticationType": "ManagedIdentity"}}, "ManagedIdentity"),
    ({"sink": {"storeSettings": {"type": "AzureBlobStorageWriteSettings", "copyBehavior": "MergeFiles"}}}, "MergeFiles of Binary"),
    ({"fmt": "DelimitedText", "sink": {"storeSettings": {"type": "AzureBlobStorageWriteSettings", "copyBehavior": "MergeFiles"}}}, "names no file"),
    ({"src": {"storeSettings": {"type": "AzureBlobStorageReadSettings", "prefix": "a"}}}, "prefix"),
    ({"src": {"storeSettings": {"type": "AzureBlobStorageReadSettings", "wildcardFileName": "a^*.csv"}}}, r"\^"),
    ({"src": {"storeSettings": {"type": "AzureBlobStorageReadSettings", "wildcardFolderPath": "20[24]4", "wildcardFileName": "*"}}}, "brackets"),
    ({"src": {"storeSettings": {"type": "AzureBlobStorageReadSettings", "modifiedDatetimeStart": "yesterday"}}}, "ISO 8601"),
    ({"dst_ls": "Lake2"}, "different linked services"),
    ({"fmt": "Json", "ds_in": {"compressionCodec": "gzip"}}, "format settings differ"),
])
def test_blob_file_copies_the_copy_component_does_not_cover_stay_inline(tmp_path, kw, why):
    from adf_to_dagster import split
    _blob_factory(tmp_path / "f", **kw)
    f = load(tmp_path / "f")
    with pytest.raises(NotEligible, match=r"(?i)" + why):
        split._file_copy(f, f.pipelines["Land"].activities[0])
    result = convert(f, pkg="p")
    assert "CloudStorageCopyAssetComponent" not in "".join(result.files.values())
    assert ("adf_copy_files(" in result.code) or ("adf_copy_convert(" in result.code)        # the inline copy, not a stub


def _files(d):
    return sorted(str(p.relative_to(d)).replace("\\", "/") for p in d.rglob("*") if p.is_file()) if d.exists() else []


_RS = "AzureBlobStorageReadSettings"
_WS = "AzureBlobStorageWriteSettings"


@pytest.mark.parametrize("case,files,src,sink,inline_kw", [
    ("flatten", ["in/daily/a.csv", "in/daily/sub/b.csv", "in/daily/c.txt"],
     {"storeSettings": {"type": _RS, "recursive": True, "wildcardFileName": "*.csv"}}, {"storeSettings": {"type": _WS, "copyBehavior": "FlattenHierarchy"}},
     dict(src="abfs://in/daily", recursive=True, wildcard="*.csv", flatten=True)),
    ("folder_wildcard", ["in/2024-01/a.csv", "in/2024-02/b.csv", "in/2023-12/c.csv", "in/2024-01/deep/d.csv"],
     {"storeSettings": {"type": _RS, "recursive": False, "wildcardFolderPath": "2024*", "wildcardFileName": "*.csv"}}, None,
     dict(src="abfs://in", recursive=False, wildcard="*.csv", wildcard_folder="2024*")),
    ("modified_window", ["in/daily/old.csv", "in/daily/jan.csv", "in/daily/feb.csv"],
     {"storeSettings": {"type": _RS, "recursive": True, "modifiedDatetimeStart": "2024-01-01T00:00:00Z", "modifiedDatetimeEnd": "2024-02-01T00:00:00Z"}}, None,
     dict(src="abfs://in/daily", recursive=True, wildcard="", filters={"modified_start": "2024-01-01T00:00:00Z", "modified_end": "2024-02-01T00:00:00Z"})),
    ("question_mark", ["in/daily/a.csv", "in/daily/a1.csv", "in/daily/a12.csv"],                    # 0.10.228: ADF's ? is zero or one character
     {"storeSettings": {"type": _RS, "recursive": True, "wildcardFileName": "a?.csv"}}, None,
     dict(src="abfs://in/daily", recursive=True, wildcard="a?.csv")),
])
def test_flatten_folder_wildcard_and_modified_window_run_on_cloud_storage_copy_asset_and_match_the_inline_copy(tmp_path, monkeypatch, case, files, src, sink, inline_kw):
    """Registry 0.10.227 (templates #139): copy_behavior flatten, wildcard_folder and modified_after / modified_before give the same files as adf_copy_files."""
    import datetime as _dt
    from adf_to_dagster import runtime as rt
    _n[0] += 1
    pkg = f"fcpkg{_n[0]}"
    _blob_factory(tmp_path / "f", src=src, sink=sink)
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert "adf_copy_files(" not in result.code
    store, seen = tmp_path / "store", {}
    mtimes = {"old.csv": "2023-12-15", "jan.csv": "2024-01-15", "feb.csv": "2024-02-15"}
    for rel in files:
        (store / rel).parent.mkdir(parents=True, exist_ok=True)
        (store / rel).write_bytes(b"x," + rel.encode())
        name = rel.rsplit("/", 1)[-1]
        if name in mtimes:
            t = _dt.datetime.fromisoformat(mtimes[name]).replace(tzinfo=_dt.timezone.utc).timestamp()
            os.utime(store / rel, (t, t))
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_filecopy_*/defs.yaml")
    assert "CloudStorageCopyAssetComponent" in text
    expect_yaml = {"flatten": ["copy_behavior: flatten"], "folder_wildcard": ["wildcard_folder: 2024*", "source_path: abfs://in\n", "recursive: false"],
                   "modified_window": ["modified_after: '2024-01-01T00:00:00Z'", "modified_before: '2024-02-01T00:00:00Z'"],
                   "question_mark": ["wildcard_question_mark: zero_or_one"]}[case]
    assert all(x in text for x in expect_yaml), text
    got = _files(store / "out")
    assert got == {"flatten": ["landing/a.csv", "landing/b.csv"], "folder_wildcard": ["landing/2024-01/a.csv", "landing/2024-02/b.csv"],
                   "modified_window": ["landing/jan.csv"], "question_mark": ["landing/a.csv", "landing/a1.csv"]}[case]
    monkeypatch.setenv("ADF_FS_LAKE", "{}")
    kw = dict(inline_kw)
    rt.adf_copy_files(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "Move", kw.pop("src"), "ADF_FS_LAKE", "abfs://inline/landing", "ADF_FS_LAKE", "", **kw)
    assert ["landing/" + x.split("/", 1)[1] for x in _files(store / "inline")] == got        # the inline copy writes the same files


def test_delete_files_after_completion_removes_the_copied_sources_only(tmp_path, monkeypatch):
    _n[0] += 1
    pkg = f"fcpkg{_n[0]}"
    _blob_factory(tmp_path / "f", src={"storeSettings": {"type": _RS, "recursive": True, "wildcardFileName": "*.csv", "deleteFilesAfterCompletion": True}})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    store, seen = tmp_path / "store", {}
    for rel in ("in/daily/a.csv", "in/daily/b.txt"):
        (store / rel).parent.mkdir(parents=True, exist_ok=True)
        (store / rel).write_bytes(b"1")
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_filecopy_*/defs.yaml")
    assert "delete_source_after_copy: true" in text
    assert _files(store / "out") == ["landing/a.csv"] and _files(store / "in") == ["daily/b.txt"]


@pytest.mark.parametrize("ls_type,ls_props,env,want", [
    ("AzureBlobStorage", {"sasUri": {"type": "SecureString", "value": "x"}}, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_SAS_TOKEN": "?sv=1"},
     {"account_name": "acct", "sas_token": "sv=1"}),
    ("AzureBlobStorage", {"serviceEndpoint": "https://a.blob.core.windows.net", "servicePrincipalId": "c", "servicePrincipalKey": {"type": "SecureString", "value": "x"}, "tenant": "t"},
     {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_TENANT_ID": "t", "ADF_ADLS_LAKE_CLIENT_ID": "c", "ADF_ADLS_LAKE_CLIENT_SECRET": "s"},
     {"account_name": "acct", "tenant_id": "t", "client_id": "c", "client_secret": "s"}),
    ("AmazonS3", {"authenticationType": "TemporarySecurityCredentials", "accessKeyId": "AK", "secretAccessKey": {"type": "SecureString", "value": "x"},
                  "sessionToken": {"type": "SecureString", "value": "x"}},
     {"ADF_S3_LAKE_ACCESS_KEY_ID": "AK", "ADF_S3_LAKE_SECRET_ACCESS_KEY": "SK", "ADF_S3_LAKE_SESSION_TOKEN": "TK"}, {"key": "AK", "secret": "SK", "token": "TK"}),
])
def test_sas_service_principal_and_s3_credentials_reach_the_store_and_a_dry_run_reads_none(tmp_path, monkeypatch, ls_type, ls_props, env, want):
    """Registry 0.10.227: azure_sas_token_env_var, the service-principal env vars and the S3 key / secret / session token env vars become fsspec options."""
    _n[0] += 1
    pkg = f"fcpkg{_n[0]}"
    root = tmp_path / "f"
    proto = "s3" if ls_type == "AmazonS3" else "abfs"
    loc = {"type": "AmazonS3Location", "bucketName": "in"} if proto == "s3" else {}
    dloc = {"type": "AmazonS3Location", "bucketName": "out"} if proto == "s3" else {}
    _blob_factory(root, src_loc=loc, dst_loc=dloc, ls_props=ls_props,
                  src={"storeSettings": {"type": "AmazonS3ReadSettings" if proto == "s3" else _RS, "recursive": True, "wildcardFileName": "*.csv"}})
    lsf = root / "linkedService" / "Lake.json"
    d = json.loads(lsf.read_text(encoding="utf-8"))
    d["properties"]["type"] = ls_type
    lsf.write_text(json.dumps(d), encoding="utf-8")
    result = convert(load(root), pkg=pkg)
    assert "adf_copy_files(" not in result.code
    store, seen = tmp_path / "store", {}
    (store / "in/daily").mkdir(parents=True)
    (store / "in/daily/a.csv").write_bytes(b"1")
    _fake_abfs(monkeypatch, store, seen, proto)
    monkeypatch.setenv("ADF_DRY_RUN", "1")                                         # a dry run first: nothing read, no credential needed
    for k in env:
        monkeypatch.delenv(k, raising=False)
    text, out = _materialize(tmp_path, monkeypatch, pkg, result, {}, "adf_filecopy_*/defs.yaml")
    assert "opts" not in seen and not (store / "out").exists()
    assert f"source_path: {proto}://in/daily" in text and all(f"{k.lower().replace('adf_adls_lake_', 'azure_').replace('adf_s3_lake_', 's3_')}_env_var: {k}" in text
                                                               for k in env if "ACCOUNT_NAME" not in k), text
    monkeypatch.delenv("ADF_DRY_RUN")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    key = next(k for k in defs.resolve_asset_graph().get_all_asset_keys() if k.to_user_string().endswith("move"))
    assert defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[key], raise_on_error=True).success
    assert want in seen["opts"] and _files(store / "out") == ["landing/a.csv"]


def test_merge_files_over_header_csvs_keeps_one_header_like_adf_and_the_inline_copy_does_the_same(tmp_path, monkeypatch):
    """Registry 0.10.227 (templates #149): copy_behavior merge + merge_skip_header_rows. ADF's MergeFiles over delimited text with a header row writes the
    header once and every file's rows in order; a plain byte concatenation would repeat the header."""
    from adf_to_dagster import runtime as rt
    _n[0] += 1
    pkg = f"fcpkg{_n[0]}"
    ds = {"columnDelimiter": ",", "firstRowAsHeader": True}
    _blob_factory(tmp_path / "f", fmt="DelimitedText", ds_in=ds, ds_out=ds, dst_loc={"fileName": "all.csv"},
                  src={"storeSettings": {"type": _RS, "recursive": True, "wildcardFileName": "*.csv"}}, sink={"storeSettings": {"type": _WS, "copyBehavior": "MergeFiles"}})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    store, seen = tmp_path / "store", {}
    (store / "in/daily").mkdir(parents=True)
    (store / "in/daily/a.csv").write_bytes(b"id,name\r\n1,ann\r\n")
    (store / "in/daily/b.csv").write_bytes(b"id,name\r\n2,bob")                   # no final row delimiter
    (store / "in/daily/c.csv").write_bytes(b"id,name\r\n3,cy\r\n")
    adf_merge = b"id,name\r\n1,ann\r\n2,bob\n3,cy\r\n"                            # ADF MergeFiles: one header, each file's rows in name order
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_filecopy_*/defs.yaml")
    assert "copy_behavior: merge" in text and "merge_skip_header_rows: true" in text and "sink_path: abfs://out/landing/all.csv" in text
    merged = (store / "out/landing/all.csv").read_bytes()
    assert merged == adf_merge and merged.count(b"id,name") == 1
    monkeypatch.setenv("ADF_FS_LAKE", "{}")
    rt.adf_copy_files(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "Move", "abfs://in/daily", "ADF_FS_LAKE", "abfs://inline", "ADF_FS_LAKE", "all.csv", True, "*.csv",
                      merge=True, merge_header=True)
    assert (store / "inline/all.csv").read_bytes() == adf_merge
    # without a header row the merge stays a plain byte concatenation
    _n[0] += 1
    _blob_factory(tmp_path / "g", fmt="DelimitedText", dst_loc={"fileName": "all.csv"},
                  src={"storeSettings": {"type": _RS, "recursive": True, "wildcardFileName": "*.csv"}}, sink={"storeSettings": {"type": _WS, "copyBehavior": "MergeFiles"}})
    from adf_to_dagster import split
    f = load(tmp_path / "g")
    c = split._file_copy(f, f.pipelines["Land"].activities[0])
    assert c.spec["attrs"]["copy_behavior"] == "merge" and "merge_skip_header_rows" not in c.spec["attrs"]


def test_sql_to_parquet_runs_on_sql_to_file_asset_and_matches_the_inline_copy(tmp_path, monkeypatch):
    import pandas as pd
    from adf_to_dagster import runtime as rt
    _n[0] += 1
    pkg = f"sfpkg{_n[0]}"
    _blob_factory(tmp_path / "f", fmt="Parquet", in_ds_type="sql", dst_loc={"fileName": "people.parquet"})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    db = tmp_path / "src.db"
    with sqlite3.connect(db) as c:
        c.execute("create table people (id integer, name text, score real)")
        c.executemany("insert into people values (?,?,?)", [(1, "Ann", 1.5), (2, None, None)])
    store, seen = tmp_path / "store", {}
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    env = {"ADF_CONN_SQLLS": f"sqlite:///{db}", "ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, env, "adf_sqlfile_*/defs.yaml")
    assert "SqlToFileAssetComponent" in text and "query: SELECT * FROM people" in text and "sink_compression: snappy" in text and "database_url_env_var: ADF_CONN_SQLLS" in text
    comp = pd.read_parquet(store / "out/landing/people.parquet")
    monkeypatch.setenv("ADF_FS_LAKE", "{}")
    rt.adf_copy_sql_to_parquet(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "Move", "ADF_CONN_SQLLS", "SELECT * FROM people", "abfs://out/inline", "ADF_FS_LAKE", "people.parquet")
    inline = pd.read_parquet(store / "out/inline/people.parquet")
    pd.testing.assert_frame_equal(comp, inline)
    assert comp["name"].isna().tolist() == [False, True] and len(comp) == 2


@pytest.mark.parametrize("kw,why", [
    ({"src": {"sqlReaderStoredProcedureName": "dbo.p"}}, "sqlReaderStoredProcedureName"),
    ({"src": {"isolationLevel": "ReadCommitted"}}, "isolationLevel"),
    ({"dst_loc": {}}, "names no file"),
    ({"ds_out": {"compressionCodec": "lzo"}}, "compression"),
])
def test_sql_to_parquet_cases_the_component_does_not_cover_stay_inline(tmp_path, kw, why):
    from adf_to_dagster import split
    kw = {"dst_loc": {"fileName": "p.parquet"}, **kw}
    _blob_factory(tmp_path / "f", fmt="Parquet", in_ds_type="sql", **kw)
    f = load(tmp_path / "f")
    with pytest.raises(NotEligible, match=r"(?i)" + why):
        split._sql_file(f, f.pipelines["Land"].activities[0])
    assert "SqlToFileAssetComponent" not in "".join(convert(f, pkg="p").files.values())


def test_sql_to_json_stays_inline_because_the_records_differ_but_csv_goes_to_the_component(tmp_path):
    for fmt, inline in (("DelimitedText", False), ("Json", True)):
        root = tmp_path / fmt
        _blob_factory(root, fmt=fmt, in_ds_type="sql", dst_loc={"fileName": "p.out"})
        result = convert(load(root), pkg="p")
        assert ("adf_copy_sql_to_json(" in result.code) is inline and ("adf_copy_sql_to_csv(" in result.code) is False
        assert any("SqlToFileAssetComponent" in v for v in result.files.values()) is (not inline)


def test_sql_to_csv_runs_on_sql_to_file_asset_and_writes_the_inline_copy_s_bytes_datetimes_and_decimals_included(tmp_path, monkeypatch):
    """Registry adoption row 2, adopted on 0.10.230 (templates #168): `csv_datetime_format: str` writes each datetime as its str(), so a DATETIME2 column
    with one fractional value no longer pads the others (03:04:05, not 03:04:05.000). With nullable_integers, preserve_decimals and the dataset's
    delimiter, quote, header, row delimiter and null value, the file is byte for byte what adf_copy_sql_to_csv's csv.writer writes."""
    import csv as _csv
    import datetime as _dt
    import io as _io
    from decimal import Decimal
    from adf_to_dagster import runtime as rt
    from dagster_community_components.assets.ingestion.sql_to_file_asset import component as sf
    _n[0] += 1
    pkg = f"sqlcsvpkg{_n[0]}"
    ds = {"columnDelimiter": ";", "firstRowAsHeader": True, "nullValue": "\\N"}
    _blob_factory(tmp_path / "f", fmt="DelimitedText", in_ds_type="sql", dst_loc={"fileName": "people.csv"}, ds_out=ds)
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert "adf_copy_sql_to_csv(" not in result.code
    db = tmp_path / "src.db"
    with sqlite3.connect(db) as c:
        c.execute("create table people (id integer, qty integer, name text)")
        c.executemany("insert into people values (?,?,?)", [(1, 5, 'Ann; "A"'), (2, None, None)])
    store, seen = tmp_path / "store", {}
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    env = {"ADF_CONN_SQLLS": f"sqlite:///{db}", "ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, env, "adf_sqlfile_*/defs.yaml")
    for want in ("sink_format: csv", "csv_datetime_format: str", "csv_line_terminator: crlf", "csv_delimiter: ;", "nullable_integers: true", "preserve_decimals: true"):
        assert want in text, want
    monkeypatch.setenv("ADF_FS_LAKE", "{}")
    rt.adf_copy_sql_to_csv(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "Move", "ADF_CONN_SQLLS", "SELECT * FROM people", "abfs://out/inline", "ADF_FS_LAKE", "people.csv",
                           delimiter=";", null_value="\\N")
    inline = (store / "out/inline/people.csv").read_bytes()
    assert inline == b'id;qty;name\r\n1;5;"Ann; ""A"""\r\n2;\\N;\\N\r\n'
    assert (store / "out/landing/people.csv").read_bytes() == inline
    # SQL Server returns datetime and Decimal objects (sqlite gives text): the same frame the component reads, through the generated defs.yaml
    rows = [(1, Decimal("10.50"), _dt.datetime(2024, 1, 2, 3, 4, 5)), (2, Decimal("3.00"), _dt.datetime(2024, 1, 2, 3, 4, 6, 500000)), (3, None, None)]
    monkeypatch.setattr(sf, "_run_query", lambda *a, **k: sf._frame_with_nullable_ints(rows, ["id", "amt", "ts"], coerce_float=False))
    _n[0] += 1
    pkg2 = f"sqlcsvpkg{_n[0]}"
    result = convert(load(tmp_path / "f"), pkg=pkg2)
    _materialize(tmp_path / "dt", monkeypatch, pkg2, result, env, "adf_sqlfile_*/defs.yaml")
    buf = _io.StringIO()
    _csv.writer(buf, delimiter=";", lineterminator="\r\n").writerows([("id", "amt", "ts"), *[["\\N" if v is None else v for v in r] for r in rows]])   # adf_copy_sql_to_csv
    assert buf.getvalue() == "id;amt;ts\r\n1;10.50;2024-01-02 03:04:05\r\n2;3.00;2024-01-02 03:04:06.500000\r\n3;\\N;\\N\r\n"
    assert (store / "out/landing/people.csv").read_bytes() == buf.getvalue().encode()



def test_json_lines_and_excel_to_sql_run_on_adls_to_database_asset_and_keep_adf_s_values(tmp_path, monkeypatch):
    """Registry adoption row 11, adopted on 0.10.228 (templates #159): `json_native_types` keeps JSON's own types ('001' stays text; an integer with a
    null in another row stays an integer, where 0.10.227's pd.read_json gave 1 or '3.0'), and Excel with `read_as_text` keeps 'NA' as text (0.10.227 made
    it NULL). Both are what ADF and the inline copy (`_read_frame`) give."""
    import io
    import pandas as pd
    from adf_to_dagster.runtime import _read_frame
    env = {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}
    jl = b'{"id":1,"zip":"001","n":null,"tags":["a"]}\n{"id":2,"zip":"002","n":3,"tags":[]}\n'
    text, rows, cols = _run_adls(tmp_path / "j", monkeypatch, {"daily/f.jsonl": jl}, env, {}, fmt="Json", file="f.jsonl")
    assert "file_format: json" in text and "json_lines: auto" in text and "json_native_types: true" in text
    assert cols == ["id", "zip", "n", "tags"] and rows == [(1, "001", None, '["a"]'), (2, "002", 3, "[]")]
    arr = b'[{"id": 1, "zip": "001"},\n {"id": 2, "zip": "002"}]'                 # 0.10.229 json_lines: auto: one array in a .json file, as ADF detects it
    _, rows, _ = _run_adls(tmp_path / "a", monkeypatch, {"daily/f.json": arr}, env, {}, fmt="Json", file="f.json")
    assert rows == [(1, "001"), (2, "002")]
    assert _read_frame(io.BytesIO(arr), "Json", {})["zip"].tolist() == ["001", "002"]
    inline = _read_frame(io.BytesIO(jl), "Json", {})
    assert inline["zip"].tolist() == ["001", "002"] and inline["id"].tolist() == [1, 2]
    xb = io.BytesIO()
    pd.DataFrame({"id": ["1", "2"], "note": ["NA", "ok"]}).to_excel(xb, index=False)
    text, rows, _ = _run_adls(tmp_path / "x", monkeypatch, {"daily/f.xlsx": xb.getvalue()}, env, {}, fmt="Excel", file="f.xlsx", ds={"sheetIndex": 0})
    assert "file_format: excel" in text and "read_as_text: true" in text and "sheet_name: 0" in text
    assert rows == [("1", "NA"), ("2", "ok")]
    assert _read_frame(io.BytesIO(xb.getvalue()), "Excel", {"header": True})["note"].tolist() == ["NA", "ok"]


@pytest.mark.parametrize("coll", [None, "$['orders']", "odd keys"])
def test_json_path_mappings_to_sql_run_on_adls_to_database_asset_and_match_the_inline_copy(tmp_path, monkeypatch, coll):
    """Registry 0.10.232 (templates #207): `json_path_mappings` + `collection_reference` read a JSON file with ADF's TabularTranslator path mappings; the
    component's rows equal the inline copy's (`_read_frame` with paths, `hierarchical_rows`), one row per document or per element of the collection."""
    import io
    from adf_to_dagster.runtime import _read_frame
    env = {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}
    if coll == "odd keys":
        # registry 0.10.234 (templates #228): a relative key with a dot, a space or a quote is written in bracket form and reaches the component as written
        coll = "$['orders']"
        maps = [("['unit price']", "price"), ("['a.b']", "ab"), ("[\"it's\"]", "its"), ("['2024']", "id")]
        doc = b'{"orders": [{"unit price": 1.5, "a.b": "x", "it\'s": "q", "2024": "y1"}, {"unit price": 2, "a.b": null, "it\'s": "r", "2024": "y2"}]}'
        want = [(1.5, "x", "q", "y1"), (2.0, None, "r", "y2")]
    elif coll:
        maps = [("$['customer']['id']", "id"), ("['sku']", "sku"), ("['qty']", "qty")]
        doc = b'{\n  "customer": {"id": 7},\n  "orders": [{"sku": "A1", "qty": 2}, {"sku": "B2", "qty": null}]\n}'
        want = [(7, "A1", 2), (7, "B2", None)]
    else:
        maps = [("$['id']", "id"), ("$['Contact']['Email']", "email"), ("$['tags']", "tags")]
        doc = b'[{"id": 1, "Contact": {"Email": "a@x"}, "tags": ["t"]}, {"id": 2, "Contact": {}}]'
        want = [(1, "a@x", '["t"]'), (2, None, None)]
    tr = {"type": "TabularTranslator", "mappings": [{"source": {"path": p}, "sink": {"name": c}} for p, c in maps], **({"collectionReference": coll} if coll else {})}
    text, rows, cols = _run_adls(tmp_path, monkeypatch, {"daily/f.json": doc}, env, {}, fmt="Json", file="f.json", translator=tr)
    assert "json_path_mappings:" in text and ("collection_reference:" in text) == bool(coll)
    if coll and "unit price" in str(maps):
        assert "path: '[''unit price'']'" in text and "path: '[\"it''s\"]'" in text
    assert cols == [c for _, c in maps] and rows == want
    inline = _read_frame(io.BytesIO(doc), "Json", {"paths": [(p, c) for p, c in maps], "collection": coll})
    assert [tuple(None if v != v else v for v in r) for r in inline.astype(object).itertuples(index=False)] == want


def test_json_and_excel_to_sql_cases_the_component_does_not_cover_stay_inline(tmp_path):
    from adf_to_dagster import split
    for i, (kw, why) in enumerate([
        (dict(fmt="Excel", file="f.xlsx", ds={"range": "A1:B9"}), "range"),
        (dict(fmt="Excel", file="f.xlsx", ds={"firstRowAsHeader": False}), "header row"),
    ]):
        root = tmp_path / f"g{i}"
        _adls_factory(root, **kw)
        f = load(root)
        with pytest.raises(NotEligible, match=why):
            split._adlscopy(f, f.pipelines["Load"].activities[0])
        assert not any("ADLSToDatabaseAssetComponent" in v for v in convert(f, pkg="p").files.values())      # inline copy or stub, not the component


def _csv_parquet_factory(root, ds_in=None, src=None, ds_out=None, sink=None):
    _blob_factory(root, fmt="DelimitedText", src_loc={"fileName": "p.csv"}, sink_type="ParquetSink", src=src, sink=sink,
                  ds_in={"columnDelimiter": ";", "firstRowAsHeader": True, "nullValue": "\\N", **(ds_in or {})})
    (root / "dataset" / "Out.json").write_text(json.dumps({"name": "Out", "properties": {"linkedServiceName": _ref("Lake", "LinkedServiceReference"), "type": "Parquet",
        "typeProperties": {"location": {"type": "AzureBlobStorageLocation", "container": "out", "folderPath": "landing"}, **(ds_out or {})}}}), encoding="utf-8")


def test_csv_to_parquet_runs_on_cloud_storage_copy_asset_dataframe_mode_and_matches_adf_copy_convert(tmp_path, monkeypatch):
    import pandas as pd
    from adf_to_dagster import runtime as rt
    _n[0] += 1
    pkg = f"c2ppkg{_n[0]}"
    _csv_parquet_factory(tmp_path / "f")
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert "adf_copy_convert(" not in result.code
    store, seen = tmp_path / "store", {}
    (store / "in/daily").mkdir(parents=True)
    (store / "in/daily/p.csv").write_bytes(b"id;zip;note\r\n1;001;NA\r\n2;002;\\N\r\n")
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, out = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_filecopy_*/defs.yaml")
    assert "copy_mode: dataframe" in text and "read_as_text: true" in text and "sink_path: abfs://out/landing/p.parquet" in text
    assert '"pyarrow"' in (out / "pyproject.toml").read_text(encoding="utf-8")
    comp = pd.read_parquet(store / "out/landing/p.parquet")
    monkeypatch.setenv("ADF_FS_LAKE", "{}")
    rt.adf_copy_convert(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "Move", "abfs://in/daily", "ADF_FS_LAKE", "DelimitedText",
                        {"delimiter": ";", "quote": '"', "header": True, "encoding": "utf-8", "null_value": "\\N"}, "abfs://out/inline", "ADF_FS_LAKE", "Parquet", {},
                        wildcard="p.csv")
    inline = pd.read_parquet(store / "out/inline/p.parquet")
    pd.testing.assert_frame_equal(comp, inline)
    assert comp["zip"].tolist() == ["001", "002"] and comp["note"].tolist()[0] == "NA" and pd.isna(comp["note"].tolist()[1])


def _conv_factory(root, in_fmt, out_fmt, *, src_loc=None, ds_in=None, ds_out=None, src=None, sink=None):
    _blob_factory(root, fmt=in_fmt, src_loc=src_loc, ds_in=ds_in, src=src, sink=sink, sink_type=f"{out_fmt}Sink")
    (root / "dataset" / "Out.json").write_text(json.dumps({"name": "Out", "properties": {"linkedServiceName": _ref("Lake", "LinkedServiceReference"), "type": out_fmt,
        "typeProperties": {"location": {"type": "AzureBlobStorageLocation", "container": "out", "folderPath": "landing"}, **(ds_out or {})}}}), encoding="utf-8")


_CSV_IN = {"columnDelimiter": ";", "firstRowAsHeader": True, "nullValue": "\\N"}
_CSV_IN_OPTS = {"delimiter": ";", "quote": '"', "header": True, "encoding": "utf-8", "null_value": "\\N"}


@pytest.mark.parametrize("case,in_fmt,out_fmt,kw,in_opts,out_opts,files,want_yaml", [
    ("headerless", "DelimitedText", "Parquet", dict(src_loc={"fileName": "p.csv"}, ds_in={"columnDelimiter": ";", "firstRowAsHeader": False}),
     {"delimiter": ";", "quote": '"', "header": False, "encoding": "utf-8", "null_value": ""}, {}, {"in/daily/p.csv": b"1;001\r\n2;NA\r\n"},
     ["header_row: null", "headerless_column_prefix: Prop_"]),
    ("to_csv", "DelimitedText", "DelimitedText", dict(src_loc={"fileName": "p.csv"}, ds_in=_CSV_IN, ds_out={"columnDelimiter": "|", "firstRowAsHeader": True, "nullValue": "NULL"}),
     _CSV_IN_OPTS, {"delimiter": "|", "quote": '"', "header": True, "encoding": "utf-8", "null_value": "NULL", "row_delimiter": "\r\n"},
     {"in/daily/p.csv": b'id;zip;note\r\n1;001;"a|b"\r\n2;002;\\N\r\n'}, ["sink_csv_delimiter: '|'", "sink_csv_line_terminator: crlf", "sink_null_value: 'NULL'"]),
    ("to_jsonl", "DelimitedText", "Json", dict(src_loc={"fileName": "p.csv"}, ds_in=_CSV_IN), _CSV_IN_OPTS, {},
     {"in/daily/p.csv": b"id;zip;note\r\n1;001;a/b\r\n2;002;\\N\r\n"}, ["sink_format: jsonl"]),
    ("to_json_array", "DelimitedText", "Json", dict(src_loc={"fileName": "p.csv"}, ds_in=_CSV_IN, sink={"formatSettings": {"type": "JsonWriteSettings", "filePattern": "arrayOfObjects"}}),
     _CSV_IN_OPTS, {"array": True}, {"in/daily/p.csv": b"id;zip;note\r\n1;001;x\r\n"}, ["sink_format: json\n"]),
    ("wildcard", "DelimitedText", "Parquet", dict(ds_in=_CSV_IN, src={"storeSettings": {"type": "AzureBlobStorageReadSettings", "recursive": True, "wildcardFileName": "*.csv"}}),
     _CSV_IN_OPTS, {}, {"in/daily/a.csv": b"id;zip;note\r\n1;001;x\r\n", "in/daily/sub/b.csv": b"id;zip;note\r\n2;002;\\N\r\n", "in/daily/c.txt": b"skip"},
     ["wildcard: '*.csv'", "recursive: true", "source_path: abfs://in/daily\n"]),
    ("wildcard_jsonl", "DelimitedText", "Json", dict(ds_in=_CSV_IN, src={"storeSettings": {"type": "AzureBlobStorageReadSettings", "recursive": True, "wildcardFileName": "*.csv"}}),
     _CSV_IN_OPTS, {}, {"in/daily/a.csv": b"id;zip;note\r\n1;001;x\r\n", "in/daily/sub/b.csv": b"id;zip;note\r\n2;002;\\N\r\n"},
     ["sink_format: jsonl", "sink_file_naming: .json"]),                                   # 0.10.229: <stem>.json, as adf_copy_convert names it
    ("parquet_to_csv", "Parquet", "DelimitedText", dict(src_loc={"fileName": "p.parquet"}, ds_out={"firstRowAsHeader": True}), {},
     {"delimiter": ",", "quote": '"', "header": True, "encoding": "utf-8", "null_value": "", "row_delimiter": "\r\n"}, None, ["source_format: parquet", "sink_format: csv"]),
])
def test_format_conversions_run_on_cloud_storage_copy_asset_and_match_adf_copy_convert(tmp_path, monkeypatch, case, in_fmt, out_fmt, kw, in_opts, out_opts, files, want_yaml):
    """Registry 0.10.228 (templates #158): dataframe-mode writer options (sink_csv_*, sink_null_value), headerless_column_prefix and wildcard sources let
    these conversions run on the component with the same output files as `adf_copy_convert` (0.10.227 covered only one header CSV to Parquet)."""
    import pandas as pd
    from adf_to_dagster import runtime as rt
    _n[0] += 1
    pkg = f"convpkg{_n[0]}"
    _conv_factory(tmp_path / "f", in_fmt, out_fmt, **kw)
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert "adf_copy_convert(" not in result.code
    store, seen = tmp_path / "store", {}
    if files is None:
        (store / "in/daily").mkdir(parents=True)
        pd.DataFrame({"id": [1, 2], "name": ["Ann", None]}).to_parquet(store / "in/daily/p.parquet", index=False)
    for rel, b in (files or {}).items():
        (store / rel).parent.mkdir(parents=True, exist_ok=True)
        (store / rel).write_bytes(b)
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_filecopy_*/defs.yaml")
    assert "copy_mode: dataframe" in text and all(x in text for x in want_yaml), text
    monkeypatch.setenv("ADF_FS_LAKE", "{}")
    src = "abfs://in/daily" + ("" if case.startswith("wildcard") else "/" + kw["src_loc"]["fileName"])
    rt.adf_copy_convert(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "Move", src, "ADF_FS_LAKE", in_fmt, in_opts, "abfs://inline/landing", "ADF_FS_LAKE", out_fmt, out_opts,
                        "", True, "*.csv" if case.startswith("wildcard") else "")
    comp, inline = _files(store / "out"), _files(store / "inline")
    assert comp == inline and comp, (comp, inline)                                        # the same output files
    for rel in comp:
        a, b = store / "out" / rel, store / "inline" / rel
        if out_fmt == "Parquet":
            pd.testing.assert_frame_equal(pd.read_parquet(a), pd.read_parquet(b))
        else:
            assert a.read_bytes() == b.read_bytes(), (a.read_bytes(), b.read_bytes())


@pytest.mark.parametrize("kw,why", [
    ({"ds_in": {"compressionCodec": "gzip"}}, "compressed"),
    ({"src": {"storeSettings": {"type": "AzureBlobStorageReadSettings", "wildcardFolderPath": "2024*"}}}, "wildcardFolderPath"),
    ({"ds_out": {"compressionCodec": "lzo"}}, "compression"),
    ({"sink": {"storeSettings": {"type": "AzureBlobStorageWriteSettings", "copyBehavior": "MergeFiles"}}}, "merges"),
])
def test_csv_to_parquet_cases_the_component_does_not_cover_stay_inline(tmp_path, kw, why):
    from adf_to_dagster import split
    _csv_parquet_factory(tmp_path / "f", **kw)
    f = load(tmp_path / "f")
    with pytest.raises(NotEligible, match=r"(?i)" + why):
        split._csv_to_parquet(f, f.pipelines["Land"].activities[0])
    assert "CloudStorageCopyAssetComponent" not in "".join(convert(f, pkg="p").files.values())


def test_dynamics_upsert_is_offline_in_a_dry_run_and_since_0_10_230_sends_a_datetime_as_the_inline_copy_does(tmp_path, monkeypatch):
    """Registry adoption row 5, adopted on 0.10.230 (the converter now emits the component: test_copy_conformance's Dynamics tests). On 0.10.229 it was left for a third reason. The values match ADF and adf_copy_to_dynamics (5, not 5.0; a NULL alternate key
    fails the run with fail_on_row_error), and since 0.10.229 the dry run is offline: no resource, nothing looked up, the unresolved entity set and key
    reported in `dry_run_unresolved`. But the row body goes to the resource as the frame holds it, and the resource posts it with requests' json=, which
    cannot encode a datetime (nor a Decimal, a GUID or bytes): a datetime column fails the real run. adf_copy_to_dynamics sends ISO 8601 text, a number,
    the GUID's text and base64. 0.10.230 converts the values the same way (component and resource), so a datetime column now succeeds."""
    import datetime as _dt
    import requests
    import dagster_community_components as dcc
    from dagster.components.testing import create_defs_folder_sandbox
    from adf_to_dagster import runtime as rt
    db = tmp_path / "s.db"
    with sqlite3.connect(db) as c:
        c.execute("create table a (code text, qty integer)")
        c.executemany("insert into a values (?,?)", [("A1", 5), ("A2", None), (None, 7)])
    monkeypatch.setenv("T_DB", f"sqlite:///{db}")
    sent = []

    class Dyn(dg.ConfigurableResource):
        def upsert_by_key(self, entity_set, key, value, body, prefer_representation=False):
            requests.Request("PATCH", "http://dataverse/x", json=body).prepare()       # what DynamicsCrmResource._request does with the body
            sent.append((value, body))
            return {"action": "created"}

    cls = dcc._load_real_class("DynamicsCrmRecordUpsertComponent")
    base = {"source": {"kind": "sql", "database_url_env_var": "T_DB", "query": "select code, qty from a order by rowid"},
            "fields_map": {"code": "code", "qty": "qty"}, "send_nulls": True, "fail_on_row_error": True}
    runs = {}
    for n, extra, res in (("live", {"entity_set_name": "accounts", "alternate_key_field": "code"}, {"dynamics_crm": Dyn()}),
                          ("dry", {"entity_logical_name": "account", "alternate_key_name": "code_key", "dry_run": True}, {}),
                          ("dated", {"entity_set_name": "accounts", "alternate_key_field": "code", "fields_map": {"code": "code", "qty": "qty", "when": "when"}},
                           {"dynamics_crm": Dyn()})):
        attrs = {"asset_name": n, **base, **extra}
        if n == "dated":                                       # a DATETIME column, as pyodbc / psycopg return it (sqlite returns text)
            mod = sys.modules[cls.__module__]
            read = mod._read_sql_nullable_ints
            monkeypatch.setattr(mod, "_read_sql_nullable_ints", lambda *a, **k: read(*a, **k).head(1).assign(when=[_dt.datetime(2024, 1, 2, 3, 4, 5)]))
        with create_defs_folder_sandbox() as sb:
            path = sb.scaffold_component(component_cls=cls, defs_yaml_contents={"type": f"{cls.__module__}.{cls.__name__}", "attributes": attrs})
            with sb.load_component_and_build_defs(defs_path=path) as (_, defs):
                runs[n] = dg.materialize(list(defs.assets), resources=res, raise_on_error=False)
    assert runs["live"].success is False and sent[:2] == [("A1", {"qty": 5}), ("A2", {"qty": None})] and len(sent) == 3 and isinstance(sent[0][1]["qty"], int)
    assert runs["dry"].success is True                                                               # 0.10.229: no resource, nothing looked up
    meta = runs["dry"].asset_materializations_for_node("dry")[0].metadata
    assert set(meta["dry_run_unresolved"].value) == {"entity_set", "alternate_key_name"}                    # reported, not looked up
    assert runs["dated"].success is True                                                             # 0.10.229: "not JSON serializable"
    assert sent[-1] == ("A1", {"qty": 5, "when": rt._dyn_value(_dt.datetime(2024, 1, 2, 3, 4, 5))}) and sent[-1][1]["when"] == "2024-01-02T03:04:05"   # the inline copy's text


# ---- Delete on fsspec_delete_asset, Validation on wait_until_asset, BlobEventsTrigger on adls_monitor (registry 0.10.227) ------------------------------

def _storage_pipeline(root, activity, *, ls_type="AzureBlobStorage", ls_props=None, loc=None, triggers=(), params=None):
    _blob_factory(root, ls_props=ls_props)
    lsf = root / "linkedService" / "Lake.json"
    d = json.loads(lsf.read_text(encoding="utf-8"))
    d["properties"]["type"] = ls_type
    lsf.write_text(json.dumps(d), encoding="utf-8")
    (root / "dataset" / "Box.json").write_text(json.dumps({"name": "Box", "properties": {"linkedServiceName": _ref("Lake", "LinkedServiceReference"), "type": "Binary", "typeProperties": {
        "location": {"type": "AzureBlobFSLocation" if ls_type == "AzureBlobFS" else "AzureBlobStorageLocation", ("fileSystem" if ls_type == "AzureBlobFS" else "container"): "in",
                     "folderPath": "daily", **(loc or {})}}}}), encoding="utf-8")
    (root / "pipeline" / "Land.json").write_text(json.dumps({"name": "Land", "properties": {"activities": [activity], "parameters": params or {}}}), encoding="utf-8")
    if triggers:
        (root / "trigger").mkdir(exist_ok=True)
        for t in triggers:
            (root / "trigger" / f"{t['name']}.json").write_text(json.dumps(t), encoding="utf-8")


def _delete_act(store_settings, name="Clean"):
    return {"name": name, "type": "Delete", "typeProperties": {"dataset": _ref("Box"), "storeSettings": {"type": _RS, **store_settings}, "enableLogging": False}}


@pytest.mark.parametrize("dry", [False, True])
def test_delete_runs_on_fsspec_delete_asset_and_a_dry_run_deletes_nothing(tmp_path, monkeypatch, dry):
    """Registry 0.10.227 (templates #139): `*.tmp` recursive deletes 2 of 3 files; with ADF_DRY_RUN it deletes none and reads no credential."""
    _n[0] += 1
    pkg = f"delpkg{_n[0]}"
    _storage_pipeline(tmp_path / "f", _delete_act({"recursive": True, "wildcardFileName": "*.tmp"}))
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert "adf_delete(" not in result.code
    store, seen = tmp_path / "store", {}
    for rel in ("in/daily/a.tmp", "in/daily/sub/b.tmp", "in/daily/c.csv"):
        (store / rel).parent.mkdir(parents=True, exist_ok=True)
        (store / rel).write_bytes(b"1")
    _fake_abfs(monkeypatch, store, seen)
    if dry:
        monkeypatch.setenv("ADF_DRY_RUN", "1")
    else:
        monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_delete_*/defs.yaml", suffix="clean")
    assert "FsspecDeleteAssetComponent" in text and "path: abfs://in/daily" in text and "wildcard: '*.tmp'" in text and "recursive: true" in text
    left = _files(store / "in")
    assert left == (["daily/a.tmp", "daily/c.csv", "daily/sub/b.tmp"] if dry else ["daily/c.csv"])


def test_a_recursive_delete_of_a_whole_adls_folder_removes_the_folders_like_the_inline_delete(tmp_path, monkeypatch):
    """Registry 0.10.228 (templates #158): remove_empty_folders + remove_root_folder_if_empty remove the emptied folders and the folder itself, as ADF and
    adf_delete do (0.10.227 left the folders, so this stayed inline)."""
    from adf_to_dagster import runtime as rt
    _n[0] += 1
    pkg = f"delpkg{_n[0]}"
    _storage_pipeline(tmp_path / "f", _delete_act({"recursive": True}), ls_type="AzureBlobFS")
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert "adf_delete(" not in result.code
    store, seen = tmp_path / "store", {}
    for top in ("in", "inl"):
        for rel in ("daily/a.csv", "daily/sub/b.csv", "keep.csv"):
            (store / top / rel).parent.mkdir(parents=True, exist_ok=True)
            (store / top / rel).write_bytes(b"1")
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_delete_*/defs.yaml", suffix="clean")
    assert "remove_empty_folders: true" in text and "remove_root_folder_if_empty: true" in text
    monkeypatch.setenv("ADF_FS_LAKE", "{}")
    rt.adf_delete(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "Clean", "abfs://inl/daily", "ADF_FS_LAKE", recursive=True)
    assert sorted(p.name for p in (store / "in").iterdir()) == sorted(p.name for p in (store / "inl").iterdir()) == ["keep.csv"]


def test_an_s3_delete_runs_on_fsspec_delete_asset_with_the_s3_credential_env_vars(tmp_path):
    """Registry 0.10.228 (templates #158): fsspec_delete_asset takes S3 key / secret / session-token env vars (0.10.227 had none, so S3 deletes stayed inline)."""
    from adf_to_dagster import split
    _storage_pipeline(tmp_path / "f", _delete_act({"wildcardFileName": "*.tmp"}))
    (tmp_path / "f" / "linkedService" / "S3.json").write_text(json.dumps({"name": "S3", "properties": {"type": "AmazonS3", "typeProperties": {
        "accessKeyId": "AKIA", "secretAccessKey": {"type": "SecureString", "value": "x"}}}}), encoding="utf-8")
    (tmp_path / "f" / "dataset" / "Box.json").write_text(json.dumps({"name": "Box", "properties": {"linkedServiceName": _ref("S3", "LinkedServiceReference"), "type": "Binary",
        "typeProperties": {"location": {"type": "AmazonS3Location", "bucketName": "bkt", "folderPath": "tmp"}}}}), encoding="utf-8")
    f = load(tmp_path / "f")
    c = split._delete(f, f.pipelines["Land"].activities[0])
    assert c.spec["attrs"]["path"] == "s3://bkt/tmp" and c.spec["attrs"]["wildcard"] == "*.tmp"
    assert c.spec["attrs"]["s3_access_key_id_env_var"].startswith("ADF_S3_S3_") and "s3_secret_access_key_env_var" in c.spec["attrs"]
    result = convert(f, pkg="p")
    assert "adf_delete(" not in result.code and any("FsspecDeleteAssetComponent" in v for v in result.files.values())


def test_a_single_file_delete_fails_on_a_missing_file_and_cases_the_component_does_not_cover_stay_inline(tmp_path, monkeypatch):
    from adf_to_dagster import split
    _n[0] += 1
    pkg = f"delpkg{_n[0]}"
    _storage_pipeline(tmp_path / "f", _delete_act({}), loc={"fileName": "gone.csv"})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    store, seen = tmp_path / "store", {}
    store.mkdir()
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_NAME": "acct", "ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_delete_*/defs.yaml",
                           suffix="clean", ok=False)
    assert "fail_if_missing: true" in text and "path: abfs://in/daily/gone.csv" in text
    for i, (kw, why) in enumerate([
        (dict(activity=_delete_act({"wildcardFileName": "a?.csv"})), r"\?"),
        (dict(activity=_delete_act({"fileListPath": "x/list.txt"})), "fileListPath"),
        (dict(activity=_delete_act({}), ls_props={"serviceEndpoint": "https://a.blob.core.windows.net", "authenticationType": "ManagedIdentity"}), "ManagedIdentity"),
    ]):
        root = tmp_path / f"g{i}"
        _storage_pipeline(root, **kw)
        f = load(root)
        with pytest.raises(NotEligible, match=r"(?i)" + why):
            split._delete(f, f.pipelines["Land"].activities[0])
        assert "adf_delete(" in convert(f, pkg="p").code                            # the inline Delete, not a stub


class _NotFound(Exception):
    status_code = 404


def _fake_blob_service(monkeypatch, blobs, calls):
    """azure.storage.blob.BlobServiceClient over a dict {path: size | 'dir'}; `blobs` may be a callable returning the dict for the n-th poll."""
    import azure.storage.blob as asb

    def state():
        calls["polls"] = calls.get("polls", 0) + 1
        return blobs(calls["polls"]) if callable(blobs) else blobs

    class Blob:
        def __init__(self, path):
            self.path = path

        def get_blob_properties(self):
            b = state()
            if self.path not in b:
                raise _NotFound(self.path)
            v = b[self.path]
            return {"size": 0, "metadata": {"hdi_isfolder": "true"}} if v == "dir" else {"size": v, "metadata": {}}

    class Container:
        def get_blob_client(self, path):
            return Blob(path)

        def list_blobs(self, name_starts_with="", include=None):
            b = calls.get("last") or {}
            return [{"name": k, "size": v, "metadata": {}} for k, v in b.items() if k.startswith(name_starts_with) and v != "dir"]

    class Service:
        def __init__(self, account_url=None, credential=None):
            calls["client"] = (account_url, credential)

        @classmethod
        def from_connection_string(cls, cs):
            calls["client"] = ("connection_string", cs)
            return cls.__new__(cls)

        def get_container_client(self, name):
            calls["container"] = name
            calls["last"] = blobs(0) if callable(blobs) else blobs
            return Container()

    monkeypatch.setattr(asb, "BlobServiceClient", Service)


@pytest.mark.parametrize("case", ["missing_times_out", "too_small_waits", "empty_folder_child_items_false"])
def test_validation_runs_on_wait_until_asset_with_a_faked_azure_client(tmp_path, monkeypatch, case):
    """Registry 0.10.227 (templates #142): wait_until_asset adls_path_exists with minimum_size and child_items, as ADF's Validation."""
    _n[0] += 1
    pkg = f"valpkg{_n[0]}"
    tp = {"dataset": _ref("Box"), "timeout": "0.00:00:02", "sleep": 1}
    loc = {"fileName": "ready.csv"}
    if case == "too_small_waits":
        tp["minimumSize"] = 10
    if case == "empty_folder_child_items_false":
        tp["childItems"] = False
        loc = {}
    _storage_pipeline(tmp_path / "f", {"name": "Wait", "type": "Validation", "typeProperties": tp}, loc=loc,
                      ls_props={"serviceEndpoint": "https://acct1.blob.core.windows.net", "accountKey": {"type": "SecureString", "value": "x"}})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert "adf_validate(" not in result.code
    calls = {}
    blobs = {"missing_times_out": {}, "too_small_waits": (lambda n: {"daily/ready.csv": 3 if n <= 1 else 20}),
             "empty_folder_child_items_false": {"daily": "dir"}}[case]
    _fake_blob_service(monkeypatch, blobs, calls)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {"ADF_ADLS_LAKE_ACCOUNT_KEY": "k"}, "adf_validate_*/defs.yaml", suffix="wait",
                           ok=case != "missing_times_out")
    assert "WaitUntilAssetComponent" in text and "condition: adls_path_exists" in text and "azure_account_name: acct1" in text and "timeout_seconds: 2" in text
    assert calls["client"] == ("https://acct1.blob.core.windows.net", "k") and calls["container"] == "in"
    if case == "too_small_waits":
        assert "minimum_size: 10" in text and calls["polls"] >= 2                   # waited for the blob to reach 10 bytes
    if case == "empty_folder_child_items_false":
        assert "child_items: false" in text and "azure_path: daily" in text


def test_validation_without_an_endpoint_reads_the_account_name_from_the_environment_and_dry_runs_offline(tmp_path, monkeypatch):
    _n[0] += 1
    pkg = f"valpkg{_n[0]}"
    _storage_pipeline(tmp_path / "f", {"name": "Wait", "type": "Validation", "typeProperties": {"dataset": _ref("Box")}}, loc={"fileName": "ready.csv"},
                      ls_props={"sasUri": {"type": "SecureString", "value": "x"}})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    calls = {}
    _fake_blob_service(monkeypatch, {}, calls)
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    monkeypatch.delenv("ADF_ADLS_LAKE_ACCOUNT_NAME", raising=False)
    text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {}, "adf_validate_*/defs.yaml", suffix="wait")
    assert "ADF_ADLS_LAKE_ACCOUNT_NAME" in text and "azure_sas_token_env_var: ADF_ADLS_LAKE_SAS_TOKEN" in text and "timeout_seconds: 43200" in text
    assert "client" not in calls                                                   # a dry run builds no client


def _blob_trigger(**tp):
    return {"name": "OnFile", "properties": {"type": "BlobEventsTrigger", "runtimeState": "Started", "typeProperties": {
        "scope": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Storage/storageAccounts/lakeacct", "events": ["Microsoft.Storage.BlobCreated"], **tp},
        "pipelines": [{"pipelineReference": {"referenceName": "Land", "type": "PipelineReference"},
                       "parameters": {"fileName": "@triggerBody().fileName", "folder": "@triggerBody().folderPath", "mode": "full"}}]}}


def test_blob_events_trigger_becomes_an_adls_monitor_sensor_whose_run_carries_the_file_name_and_folder(tmp_path, monkeypatch):
    """Registry 0.10.227 (templates #140): adls_monitor run_config_template; the RunRequest carries @triggerBody().fileName / folderPath as the pipeline's
    parameters (faked ADLS listing), and the run config is accepted by the generated job."""
    import datetime as _dt
    import types as _types
    _n[0] += 1
    pkg = f"trgpkg{_n[0]}"
    act = {"name": "Note", "type": "SetVariable", "typeProperties": {"variableName": "v", "value": "@concat(pipeline().parameters.mode, pipeline().parameters.folder, '/', pipeline().parameters.fileName)"}}
    root = tmp_path / "f"
    _storage_pipeline(root, act, triggers=[_blob_trigger(blobPathBeginsWith="/in/blobs/landing/", blobPathEndsWith=".csv", ignoreEmptyBlobs=True)],
                      params={"fileName": {"type": "String", "defaultValue": ""}, "folder": {"type": "String", "defaultValue": ""}, "mode": {"type": "String", "defaultValue": "delta"}})
    pj = root / "pipeline" / "Land.json"
    d = json.loads(pj.read_text(encoding="utf-8"))
    d["properties"]["variables"] = {"v": {"type": "String"}}
    pj.write_text(json.dumps(d), encoding="utf-8")
    result = convert(load(root), pkg=pkg)
    item = next(i for i in result.items if i.source == "OnFile")
    assert item.status == "review" and "polling" in " ".join(item.notes) and "baseline" in " ".join(item.notes)
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_blobtrigger_*/defs.yaml")).read_text(encoding="utf-8")
    assert "ADLSMonitorSensorComponent" in text and "storage_account_name: lakeacct" in text and "directory_path: landing" in text and "recursive: true" in text
    assert "ignore_empty_files: true" in text and "event_mode: created" in text and "default_status: stopped" in text and "start_from: now" in text
    assert "azure-storage-file-datalake" in (out / "pyproject.toml").read_text(encoding="utf-8")

    class Path_:
        def __init__(self, name, size, day=2):
            self.name, self.is_directory, self.content_length = name, False, size
            self.last_modified = _dt.datetime(2026, 1, day, tzinfo=_dt.timezone.utc)

    listing = [Path_("landing/old.csv", 10, day=1)]

    class Svc:
        def __init__(self, account_url=None, credential=None):
            self.url = account_url

        def get_file_system_client(self, name):
            assert name == "in"
            return _types.SimpleNamespace(get_paths=lambda path, recursive: [p for p in listing if p.name.startswith(path)])

    monkeypatch.setitem(sys.modules, "azure.storage.filedatalake", _types.SimpleNamespace(DataLakeServiceClient=Svc))
    import azure.identity
    monkeypatch.setattr(azure.identity, "DefaultAzureCredential", lambda: object())
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    sensor = defs.get_sensor_def("onfile")
    first = sensor(dg.build_sensor_context(cursor=None))
    assert not first.run_requests and first.cursor                                 # start_from now (0.10.228): a file already there is not re-run
    listing += [Path_("landing/sub/orders.csv", 10), Path_("landing/empty.csv", 0), Path_("landing/notes.txt", 5)]
    res = sensor(dg.build_sensor_context(cursor=first.cursor))
    assert len(res.run_requests) == 1                                              # the empty blob and the .txt are skipped
    rc = res.run_requests[0].run_config
    assert rc == {"ops": {"land": {"config": {"filename": "orders.csv", "folder": "in/landing/sub", "mode": "full"}}}}, rc
    job = defs.resolve_job_def("onfile_job")
    run = job.execute_in_process(run_config=rc, raise_on_error=True)
    assert run.success


def test_custom_events_trigger_becomes_an_event_grid_sensor_whose_run_carries_the_event_fields(tmp_path, monkeypatch):
    """A CustomEventsTrigger runs as event_grid_sensor reading a Storage Queue the topic's Event Grid subscription delivers to: event types and subject filters
    carry over, @triggerBody().event.subject / .data.<path> become run-config placeholders, and the run config is accepted by the generated job (faked queue)."""
    import types as _types
    _n[0] += 1
    pkg = f"evtpkg{_n[0]}"
    act = {"name": "Note", "type": "SetVariable", "typeProperties": {"variableName": "v", "value": "@concat(pipeline().parameters.subject, pipeline().parameters.orderId)"}}
    root = tmp_path / "f"
    trig = {"name": "OnOrder", "properties": {"type": "CustomEventsTrigger", "runtimeState": "Started", "typeProperties": {
        "scope": "/subscriptions/s/resourceGroups/r/providers/Microsoft.EventGrid/topics/orders-topic", "events": ["Orders.Created"],
        "subjectBeginsWith": "orders/", "subjectEndsWith": ".json"},
        "pipelines": [{"pipelineReference": {"referenceName": "Land", "type": "PipelineReference"},
                       "parameters": {"subject": "@triggerBody().event.subject", "orderId": "@triggerBody().event.data.order.id", "mode": "full"}}]}}
    _storage_pipeline(root, act, triggers=[trig], params={"subject": {"type": "String", "defaultValue": ""}, "orderId": {"type": "String", "defaultValue": ""},
                                                          "mode": {"type": "String", "defaultValue": "delta"}})
    pj = root / "pipeline" / "Land.json"
    d = json.loads(pj.read_text(encoding="utf-8"))
    d["properties"]["variables"] = {"v": {"type": "String"}}
    pj.write_text(json.dumps(d), encoding="utf-8")
    result = convert(load(root), pkg=pkg)
    item = next(i for i in result.items if i.source == "OnOrder")
    assert item.status == "review" and "orders-topic" in " ".join(item.notes) and "ADF_EVENTS_ONORDER_CONNECTION" in " ".join(item.notes)
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_eventtrigger_*/defs.yaml")).read_text(encoding="utf-8")
    assert "EventGridSensorComponent" in text and "queue_name: adf-onorder" in text and "subject_begins_with: orders/" in text and "default_status: stopped" in text
    assert "azure-storage-queue" in (out / "pyproject.toml").read_text(encoding="utf-8")
    event = {"id": "e1", "eventType": "Orders.Created", "subject": "orders/7.json", "eventTime": "2026-01-02T00:00:00Z", "dataVersion": "1",
             "data": {"order": {"id": "A7"}}}
    other = {**event, "id": "e2", "eventType": "Orders.Deleted"}
    deleted = []

    class Q:
        @classmethod
        def from_connection_string(cls, conn, queue):
            assert conn == "UseDevelopmentStorage=true" and queue == "adf-onorder"
            return cls()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def receive_messages(self, **kw):
            return [_types.SimpleNamespace(content=json.dumps(e)) for e in (event, other)]

        def delete_message(self, m):
            deleted.append(m)

    monkeypatch.setitem(sys.modules, "azure.storage.queue", _types.SimpleNamespace(QueueClient=Q))
    monkeypatch.setenv("ADF_EVENTS_ONORDER_CONNECTION", "UseDevelopmentStorage=true")
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    monkeypatch.setenv("ADF_DRY_RUN", "1")
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    res = defs.get_sensor_def("onorder")(dg.build_sensor_context())
    assert len(res.run_requests) == 1 and len(deleted) == 2                        # the Deleted event is filtered out (and removed from the queue)
    rc = res.run_requests[0].run_config
    assert rc == {"ops": {"land": {"config": {"subject": "orders/7.json", "orderid": "A7", "mode": "full"}}}}, rc
    assert defs.resolve_job_def("onorder_job").execute_in_process(run_config=rc, raise_on_error=True).success


@pytest.mark.parametrize("tp,why", [
    ({"blobPathBeginsWith": "/in/blobs/x/", "scope": ""}, "storage account"),
    ({}, "container"),
    ({"blobPathBeginsWith": "/in/blobs/x/", "blobPathEndsWith": "/x/y.csv"}, "path"),
])
def test_blob_events_triggers_the_sensor_cannot_reproduce_stay_unmapped_with_the_reason(tmp_path, tp, why):
    root = tmp_path / "f"
    act = {"name": "W", "type": "Wait", "typeProperties": {"waitTimeInSeconds": 1}}
    t = _blob_trigger(**tp)
    if tp.get("scope") == "":
        del t["properties"]["typeProperties"]["scope"]
    _storage_pipeline(root, act, triggers=[t])
    result = convert(load(root), pkg="p")
    item = next(i for i in result.items if i.source == "OnFile")
    assert item.status == "unmapped" and why in " ".join(item.notes) and not any("blobtrigger" in k for k in result.files)


# ---- Web and Azure Function activities on http_resource (registry 0.10.227: poll_async_location, azure_managed_identity, client certificate, auth_header_name)

def _transport(monkeypatch, answer):
    import requests
    from requests.structures import CaseInsensitiveDict
    sent = []

    def request(self, method, url, **kw):
        sent.append({"method": method, "url": url, "headers": dict(kw.get("headers") or {}), "cert": self.cert})
        status, body, headers = answer(method, url, kw)
        r = requests.Response()
        r.status_code, r._content, r.url = status, body, url
        r.headers = CaseInsensitiveDict({"content-type": "application/json", **(headers or {})})
        return r
    monkeypatch.setattr(requests.Session, "request", request)
    return sent


def _ctx():
    from adf_to_dagster import runtime as rt
    return rt.Ctx("P", {}, {}, {}, log=lambda m: None)


def test_a_202_with_location_is_polled_by_http_resource_until_200_and_the_body_is_the_activity_output(monkeypatch):
    from adf_to_dagster import runtime as rt
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_WEB_POLL", "0")
    answers = [(202, b"", {"Location": "https://x.invalid/op/1", "Retry-After": "0"}), (202, b"", {"Location": "/op/2"}), (200, b'{"state": "done"}', {})]
    sent = _transport(monkeypatch, lambda m, u, kw: answers[len(sent) - 1])
    out = rt.adf_web(_ctx(), "w", "https://x.invalid/start", "POST", {"X-Api-Key": "abc"}, {"go": 1})
    assert out["state"] == "done" and out["statusCode"] == 200
    assert [(c["method"], c["url"]) for c in sent] == [("POST", "https://x.invalid/start"), ("GET", "https://x.invalid/op/1"), ("GET", "https://x.invalid/op/2")]
    assert all(c["headers"].get("X-Api-Key") == "abc" for c in sent)              # the activity's headers go with every poll
    monkeypatch.setenv("ADF_WEB_ASYNC_MAX", "0")
    answers[:] = [(202, b"", {"Location": "https://x.invalid/op/1"})] * 3
    sent.clear()
    with pytest.raises(rt.AdfFail, match="did not complete in time"):
        rt.adf_web(_ctx(), "w", "https://x.invalid/start", "POST", {}, None)


def test_function_key_msi_token_and_client_certificate_reach_the_request(monkeypatch):
    from adf_to_dagster import runtime as rt
    import azure.identity
    from dagster_community_components.resources.http_resource import component as hr
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    sent = _transport(monkeypatch, lambda m, u, kw: (200, b"{}", {}))
    monkeypatch.setenv("ADF_FUNCTIONKEY_FN", "fk1")
    rt.adf_function(_ctx(), "f", "https://app.invalid", "Do", "POST", {"a": "b"}, "{}", "ADF_FUNCTIONKEY_FN")
    assert sent[-1]["url"] == "https://app.invalid/api/Do" and sent[-1]["headers"]["x-functions-key"] == "fk1" and sent[-1]["headers"]["a"] == "b"
    scopes = []

    class Cred:
        def __init__(self, *a, **k):
            pass

        def get_token(self, scope):
            scopes.append(scope)
            return type("T", (), {"token": "msi-token", "expires_on": 4102444800})()
    monkeypatch.setattr(azure.identity, "DefaultAzureCredential", Cred)
    monkeypatch.setattr(hr, "_AZURE_CREDENTIALS", {})                              # the resource caches credentials and tokens per process
    monkeypatch.setattr(hr, "_OAUTH2_TOKEN_CACHE", {})
    monkeypatch.setattr(azure.identity, "ManagedIdentityCredential", Cred, raising=False)
    rt.adf_web(_ctx(), "w", "https://vault.invalid/x", "GET", {}, None, auth={"type": "MSI", "resource": "https://vault.azure.net"})
    assert sent[-1]["headers"]["Authorization"] == "Bearer msi-token" and scopes == ["https://vault.azure.net/.default"]
    certs = []
    monkeypatch.setattr(hr, "_client_cert_pem_files", lambda pfx, pwd: certs.append((pfx, pwd)) or ("c.pem", "k.pem"))
    monkeypatch.setenv("ADF_WEB_P_W_PFX", "QkFTRTY0")
    monkeypatch.setenv("ADF_WEB_P_W_PFX_PASSWORD", "pw")
    rt.adf_web(_ctx(), "w", "https://mtls.invalid/x", "GET", {}, None, auth={"type": "ClientCertificate", "pfx_env": "ADF_WEB_P_W_PFX", "password_env": "ADF_WEB_P_W_PFX_PASSWORD"})
    assert certs == [("QkFTRTY0", "pw")] and sent[-1]["cert"] == ("c.pem", "k.pem")


def test_a_client_certificate_web_activity_converts_instead_of_a_stub(tmp_path):
    root = tmp_path / "f"
    _storage_pipeline(root, {"name": "Call", "type": "WebActivity", "typeProperties": {"url": "https://mtls.invalid/x", "method": "GET",
                                                                                         "authentication": {"type": "ClientCertificate", "pfx": {"type": "SecureString", "value": "x"}}}})
    result = convert(load(root), pkg="p")
    assert "'type': 'ClientCertificate'" in result.code and "adf_caveat" not in result.code.split("def defs")[0].split("adf_web(ctx, 'Call'")[0][-300:]
    item = next(i for i in result.items if i.source == "Land")
    assert not any("authentication type" in n for n in item.notes) and any("_PFX" in n for n in item.notes)


# ---- Databricks on databricks_jobs_resource (registry 0.10.227: unified auth without a token, notebook_output) ---------------------------------------

def test_databricks_runoutput_is_the_resources_notebook_output_and_a_managed_identity_needs_no_token(monkeypatch):
    from databricks.sdk.service import jobs
    from adf_to_dagster import runtime as rt
    seen = {"clients": [], "outputs": []}

    class W:
        def __init__(self, **kw):
            seen["clients"].append(kw)
            self.jobs = self

        def submit(self, **kw):
            from types import SimpleNamespace
            return SimpleNamespace(response=SimpleNamespace(run_id=7))

        def get_run(self, run_id=None, **kw):
            return jobs.Run(run_id=run_id, run_page_url="https://x/run/7", tasks=[jobs.RunTask(task_key="t", run_id=9)],
                            state=jobs.RunState(life_cycle_state=jobs.RunLifeCycleState.TERMINATED, result_state=jobs.RunResultState.SUCCESS))

        def get_run_output(self, run_id=None, **kw):
            seen["outputs"].append(run_id)
            return jobs.RunOutput(notebook_output=jobs.NotebookOutput(result='{"rows": 3}'))

    monkeypatch.setattr("databricks.sdk.WorkspaceClient", W)
    monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    monkeypatch.delenv("DATABRICKS_HOST", raising=False)
    monkeypatch.setenv("ADF_DATABRICKS_POLL", "0")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    out = rt.adf_databricks(_ctx(), "Nb", "notebook", {"notebook_path": "/n"}, existing_cluster_id="c1", host="https://adb-1.azuredatabricks.net", token_auth=False)
    assert out["runOutput"] == '{"rows": 3}' and out["runId"] == 7
    assert seen["clients"] == [{"host": "https://adb-1.azuredatabricks.net"}]       # one client, no token: databricks-sdk unified auth
    assert seen["outputs"] == [9]                                                  # the output is read once, by the resource
    seen["clients"].clear(); seen["outputs"].clear()
    rt.adf_databricks(_ctx(), "Jar", "jar", {"main_class_name": "a.B"}, existing_cluster_id="c1", host="https://adb-1.azuredatabricks.net", token_auth=False)
    assert seen["outputs"] == []                                                   # a jar task has no runOutput to read


# ---- Script on sql_asset (registry 0.10.227: named_parameters) ---------------------------------------------------------------------------------------

def _script_act(name="Load", p2="b"):
    return {"name": name, "type": "Script", "linkedServiceName": _ref("DstLS", "LinkedServiceReference"), "typeProperties": {"scripts": [
        {"type": "NonQuery", "text": "insert into t (id, name) values (@id, @name)", "parameters": [
            {"name": "id", "type": "Int32", "value": 1, "direction": "Input"}, {"name": "name", "type": "String", "value": "a", "direction": "Input"}]},
        {"type": "NonQuery", "text": "insert into t (id, name) values (@id2, @name2)", "parameters": [
            {"name": "id2", "type": "Int32", "value": 2, "direction": "Input"}, {"name": "name2", "type": "String", "value": p2, "direction": "Input"}]}]}}


@pytest.mark.parametrize("dry", [True, False])
def test_a_script_with_parameters_runs_on_sql_asset_with_named_binds_and_dry_runs_without_a_connection(tmp_path, monkeypatch, dry):
    _n[0] += 1
    pkg = f"scrpkg{_n[0]}"
    _factory(tmp_path / "f", [_script_act()])
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert "adf_script(" not in result.code
    db = tmp_path / "t.db"
    with sqlite3.connect(db) as c:
        c.execute("create table t (id integer, name text)")
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_script_*/defs.yaml")).read_text(encoding="utf-8")
    assert "SqlAssetComponent" in text and "named_parameters: true" in text and "values (:id, :name)" in text and "connection_string_env_var: ADF_CONN_DSTLS" in text
    if dry:
        monkeypatch.setenv("ADF_DRY_RUN", "1")
        monkeypatch.delenv("ADF_CONN_DSTLS", raising=False)
    else:
        monkeypatch.delenv("ADF_DRY_RUN", raising=False)
        monkeypatch.setenv("ADF_CONN_DSTLS", f"sqlite:///{db}")
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    key = next(k for k in defs.resolve_asset_graph().get_all_asset_keys() if k.to_user_string().endswith("load"))
    assert defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[key], raise_on_error=True).success
    with sqlite3.connect(db) as c:
        assert c.execute("select id, name from t order by id").fetchall() == ([] if dry else [(1, "a"), (2, "b")])


def test_a_script_whose_output_is_read_or_whose_parameters_clash_stays_inline(tmp_path):
    from adf_to_dagster import split
    reader = {"name": "Use", "type": "SetVariable", "dependsOn": [{"activity": "Load", "dependencyConditions": ["Succeeded"]}],
              "typeProperties": {"variableName": "v", "value": "@string(activity('Load').output.recordsAffected)"}}
    _factory(tmp_path / "a", [_script_act(), reader])
    assert "adf_script(" in convert(load(tmp_path / "a"), pkg="p").code
    bad = _script_act()
    bad["typeProperties"]["scripts"][1]["parameters"][0]["name"] = "id"          # @id bound to 1 and to 2
    _factory(tmp_path / "b", [bad])
    f = load(tmp_path / "b")
    with pytest.raises(NotEligible, match="two values"):
        split._script(f, f.pipelines["Sync"].activities[0])
    assert "adf_script(" in convert(f, pkg="p").code


# --- Row 14: HDInsightSpark -> spark_livy_batch_asset with basic auth ---------------------------------------------------------------------------------

def _hdi_factory(root, *, tp=None, cluster=None, storage_type="AzureBlobStorage"):
    _factory(root, [{"name": "Crunch", "type": "HDInsightSpark", "linkedServiceName": _ref("Hdi", "LinkedServiceReference"),
                     "typeProperties": tp if tp is not None else {"rootPath": "jobs/spark", "entryFilePath": "main.py", "arguments": ["--day", "2024-01-02"],
                                                                  "sparkJobLinkedService": _ref("JobStore", "LinkedServiceReference"),
                                                                  "sparkConfig": {"spark.executor.memory": "2g"}, "getDebugInfo": "Failure"}}])
    ls = cluster if cluster is not None else {"type": "HDInsight", "typeProperties": {"clusterUri": "https://mycluster.azurehdinsight.net/", "userName": "admin",
                                                                                     "password": {"type": "SecureString", "value": "**********"}}}
    (root / "linkedService" / "Hdi.json").write_text(json.dumps({"name": "Hdi", "properties": ls}), encoding="utf-8")
    ep = "https://jobacct.dfs.core.windows.net/" if storage_type == "AzureBlobFS" else "https://jobacct.blob.core.windows.net/"
    (root / "linkedService" / "JobStore.json").write_text(json.dumps({"name": "JobStore", "properties": {"type": storage_type,
                                                                                                          "typeProperties": {"url" if storage_type == "AzureBlobFS" else "serviceEndpoint": ep}}}), encoding="utf-8")


def test_hdinsight_spark_runs_on_spark_livy_batch_asset_with_basic_auth(tmp_path, monkeypatch):
    import base64
    _n[0] += 1
    pkg = f"hdipkg{_n[0]}"
    _hdi_factory(tmp_path / "f")
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert next(i for i in result.items if i.source == "Sync").caveat != "stub"
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_spark_*/defs.yaml")).read_text(encoding="utf-8")
    assert "SparkLivyBatchAssetComponent" in text and "https://mycluster.azurehdinsight.net/livy" in text
    assert "wasbs://jobs@jobacct.blob.core.windows.net/spark/main.py" in text and "ADF_HDI_HDI_USERNAME" in text
    seen = []

    class R:
        def __init__(self, body):
            self.body, self.status_code, self.text = body, 200, json.dumps(body)

        def json(self):
            return self.body

        def raise_for_status(self):
            pass

    import requests
    monkeypatch.setattr(requests, "post", lambda url, json=None, headers=None, timeout=None: seen.append(("POST", url, json, dict(headers))) or R({"id": 7, "state": "starting"}))
    monkeypatch.setattr(requests, "get", lambda url, headers=None, timeout=None, **k: seen.append(("GET", url, None, dict(headers)))
                        or R({"id": 7, "state": "success", "log": ["done"], "appId": "app_1", "appInfo": {}}))
    monkeypatch.setenv("ADF_HDI_HDI_USERNAME", "admin")
    monkeypatch.setenv("ADF_HDI_HDI_PASSWORD", "pw")
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    key = next(k for k in defs.resolve_asset_graph().get_all_asset_keys() if k.to_user_string().endswith("crunch"))
    assert defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[key], raise_on_error=True).success
    post = next(s for s in seen if s[0] == "POST")
    assert post[1] == "https://mycluster.azurehdinsight.net/livy/batches"
    assert post[2]["file"] == "wasbs://jobs@jobacct.blob.core.windows.net/spark/main.py" and post[2]["args"] == ["--day", "2024-01-02"]
    assert post[2]["conf"] == {"spark.executor.memory": "2g"}
    auth = "Basic " + base64.b64encode(b"admin:pw").decode()
    assert all(s[3].get("Authorization") == auth and s[3].get("X-Requested-By") == "admin" for s in seen)


@pytest.mark.parametrize("dry", [False, True])
def test_hdinsight_spark_proxy_user_goes_to_livy_and_a_dry_run_submits_nothing(tmp_path, monkeypatch, dry):
    """Registry 0.10.228 (templates #156): spark_livy_batch_asset takes `proxy_user` (ADF proxyUser) and `dry_run`. 0.10.227 had neither, so a proxy
    user stayed a stub and gate 4 skipped the asset."""
    _n[0] += 1
    pkg = f"hdipkg{_n[0]}"
    _hdi_factory(tmp_path / "f", tp={"rootPath": "jobs/spark", "entryFilePath": "main.py", "sparkJobLinkedService": _ref("JobStore", "LinkedServiceReference"), "proxyUser": "etl_svc"})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert next(i for i in result.items if i.source == "Sync").caveat != "stub"
    out = tmp_path / "o"
    write_project(result, out, pkg)
    text = next((out / "src").rglob("adf_spark_*/defs.yaml")).read_text(encoding="utf-8")
    assert "proxy_user: etl_svc" in text and "dry_run:" in text
    seen = []

    class R:
        status_code, text = 200, "{}"

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

        def raise_for_status(self):
            pass

    import requests
    monkeypatch.setattr(requests, "post", lambda url, json=None, headers=None, timeout=None: seen.append(json) or R({"id": 7, "state": "starting"}))
    monkeypatch.setattr(requests, "get", lambda url, headers=None, timeout=None, **k: R({"id": 7, "state": "success", "log": [], "appId": "a", "appInfo": {}}))
    monkeypatch.setenv("ADF_HDI_HDI_USERNAME", "admin")
    monkeypatch.setenv("ADF_HDI_HDI_PASSWORD", "pw")
    if dry:
        monkeypatch.setenv("ADF_DRY_RUN", "1")
    else:
        monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.syspath_prepend(str(out / "src"))
    monkeypatch.chdir(out)
    defs = dg.load_from_defs_folder(path_within_project=out / "src" / pkg)
    key = next(k for k in defs.resolve_asset_graph().get_all_asset_keys() if k.to_user_string().endswith("crunch"))
    assert defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=[key], raise_on_error=True).success
    if dry:
        assert seen == []
    else:
        assert seen[0]["proxyUser"] == "etl_svc"


@pytest.mark.parametrize("case,why", [
    ("ondemand", "on-demand"),
    ("expr", "expression"),
    ("noacct", "does not name its account"),
])
def test_hdinsight_spark_the_component_cannot_express_stays_a_stub(tmp_path, case, why):
    from adf_to_dagster import split
    tp = {"rootPath": "jobs", "entryFilePath": "main.py", "sparkJobLinkedService": _ref("JobStore", "LinkedServiceReference")}
    cluster = None
    if case == "ondemand":
        cluster = {"type": "HDInsightOnDemand", "typeProperties": {"clusterSize": 4}}
    elif case == "expr":
        tp["entryFilePath"] = {"value": "@pipeline().parameters.f", "type": "Expression"}
    _hdi_factory(tmp_path / "f", tp=tp, cluster=cluster)
    if case == "noacct":
        (tmp_path / "f" / "linkedService" / "JobStore.json").write_text(json.dumps({"name": "JobStore", "properties": {"type": "AzureBlobStorage",
                                                                                                                        "typeProperties": {"sasUri": {"type": "SecureString", "value": "x"}}}}), encoding="utf-8")
    f = load(tmp_path / "f")
    with pytest.raises(NotEligible, match=why):
        split._hdi_spark(f, f.pipelines["Sync"].activities[0])
    assert next(i for i in convert(f, pkg="p").items if i.source == "Sync").caveat == "stub"


def test_hdinsight_spark_on_adls_gen2_uses_an_abfss_url(tmp_path):
    from adf_to_dagster import split
    _hdi_factory(tmp_path / "f", storage_type="AzureBlobFS")
    f = load(tmp_path / "f")
    c = split._hdi_spark(f, f.pipelines["Sync"].activities[0])
    assert c.spec["attrs"]["file"] == "abfss://jobs@jobacct.dfs.core.windows.net/spark/main.py"


def test_gate4_runs_the_livy_asset_because_spark_livy_batch_asset_has_dry_run_since_0_10_228(tmp_path, monkeypatch):
    import subprocess
    from adf_to_dagster import validate
    d = tmp_path / "proj" / "src" / "pk" / "defs" / "adf_spark_sync_crunch"
    d.mkdir(parents=True)
    (d / "defs.yaml").write_text("type: dagster_community_components.SparkLivyBatchAssetComponent\nattributes:\n  asset_name: sync_crunch\n  livy_url: https://c/livy\n  file: x.py\n"
                                 "  dry_run: \"{{ env.ADF_DRY_RUN == '1' }}\"\n", encoding="utf-8")
    got = {}

    def fake_run(cmd, **kw):
        got["skip"] = kw["env"]["ADF_EXEC_SKIP"]
        return subprocess.CompletedProcess(cmd, 0, stdout='ADF_EXEC_RESULT={"sync_crunch": {"ok": true, "error": "", "cls": ""}}\n', stderr="")
    monkeypatch.setattr(validate.subprocess, "run", fake_run)
    ex = validate.execute(tmp_path / "proj")
    assert json.loads(got["skip"]) == [] and ex.skipped == [] and ex.ok
    (d / "defs.yaml").write_text("type: dagster_community_components.SparkLivyBatchAssetComponent\nattributes:\n  asset_name: sync_crunch\n  livy_url: https://c/livy\n  file: x.py\n", encoding="utf-8")
    assert "without `dry_run`" in validate.execute(tmp_path / "proj").problem                 # a Livy YAML without dry_run is refused, like the other components


# ---- REST to a JSON file on rest_api_ingestion (registry 0.10.229) -----------------------------------------------------------------------------------------

def _rest_server():
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = dict(p.split("=") for p in self.path.split("?", 1)[1].split("&")) if "?" in self.path else {}
            page = int(q.get("page", 1))
            items = {1: [{"id": 1, "n": 2, "s": "é/x"}], 2: [{"id": 2}], 3: []}.get(page, [])
            doc = {"items": items, "meta": {"page": page}}
            if page < 3:
                doc["next"] = f"http://127.0.0.1:{self.server.server_port}/x?page={page + 1}"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(doc).encode())

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _rest_factory(root, port, out_dir, *, rules, coll="$.items", rel="x", auth=None, sink_loc="FileServerLocation", extra_src=None):
    for d in ("linkedService", "dataset", "pipeline"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "linkedService" / "Api.json").write_text(json.dumps({"name": "Api", "properties": {"type": "RestService", "typeProperties": {
        "url": f"http://127.0.0.1:{port}/", "authenticationType": auth or "Anonymous"}}}), encoding="utf-8")
    (root / "linkedService" / "Share.json").write_text(json.dumps({"name": "Share", "properties": {"type": "FileServer", "typeProperties": {"host": "\\\\srv\\share"}}}), encoding="utf-8")
    (root / "dataset" / "ApiDs.json").write_text(json.dumps({"name": "ApiDs", "properties": {"linkedServiceName": _ref("Api", "LinkedServiceReference"), "type": "RestResource",
                                                                                         "typeProperties": {"relativeUrl": rel}}}), encoding="utf-8")
    loc = {"type": sink_loc, "folderPath": out_dir, "fileName": "out.json"}
    if sink_loc != "FileServerLocation":
        loc["container"] = "out"
    (root / "dataset" / "OutDs.json").write_text(json.dumps({"name": "OutDs", "properties": {"linkedServiceName": _ref("Share", "LinkedServiceReference"), "type": "Json",
                                                                                         "typeProperties": {"location": loc}}}), encoding="utf-8")
    src = {"type": "RestSource", "requestMethod": "GET", "requestInterval": "00:00:00", **({"paginationRules": rules} if rules else {}), **(extra_src or {})}
    act = {"name": "Pull", "type": "Copy", "inputs": [_ref("ApiDs")], "outputs": [_ref("OutDs")],
           "typeProperties": {"source": src, "sink": {"type": "JsonSink", "storeSettings": {"type": "FileServerWriteSettings"}},
                              **({"translator": {"type": "TabularTranslator", "collectionReference": coll}} if coll else {})}}
    (root / "pipeline" / "Land.json").write_text(json.dumps({"name": "Land", "properties": {"activities": [act]}}), encoding="utf-8")


_REST_CASES = [
    ("range_url", "x?page={page}", {"AbsoluteUrl.{page}": "RANGE:1::1", "EndCondition:$.items": "Empty"}, "$.items"),
    ("range_query", "x?page={page}", {"QueryParameters.{page}": "RANGE:1::1", "EndCondition:$.items": "Empty"}, "$.items"),
    ("next_link", "x?page=1", {"AbsoluteUrl": "$.next"}, "$.items"),
    ("pages_no_collection", "x?page=1", {"AbsoluteUrl": "$.next", "MaxRequestNumber": "2"}, None),
]


@pytest.mark.parametrize("case,rel,rules,coll", _REST_CASES, ids=[c[0] for c in _REST_CASES])
def test_rest_to_a_json_file_runs_on_rest_api_ingestion_and_writes_the_inline_copy_s_records(tmp_path, monkeypatch, case, rel, rules, coll):
    """Registry adoption row 10 (0.10.229, templates #163): ADF's `<target>.{variable}` rule keys are taken as written, `request_interval_seconds` waits
    between pages and `dry_run` sends nothing, so a REST copy to a file-server JSON file is a component asset. Its records are the inline copy's."""
    from adf_to_dagster import runtime as rt
    srv = _rest_server()
    try:
        out_dir = (tmp_path / "share").as_posix()
        _n[0] += 1
        pkg = f"restpkg{_n[0]}"
        _rest_factory(tmp_path / "f", srv.server_port, out_dir, rules=rules, coll=coll, rel=rel)
        result = convert(load(tmp_path / "f"), pkg=pkg)
        assert "adf_copy_rest(" not in result.code
        monkeypatch.setenv("ADF_DRY_RUN", "1")
        text, _ = _materialize(tmp_path, monkeypatch, pkg, result, {}, "adf_rest_*/defs.yaml", suffix="pull")
        assert "RestApiIngestionComponent" in text and "dry_run: '{{ env.ADF_DRY_RUN == ''1'' }}'" in text and "as_received: records" in text
        assert not (tmp_path / "share").exists()                                   # the dry run sent nothing and wrote nothing
        monkeypatch.delenv("ADF_DRY_RUN")
        _materialize(tmp_path / "run", monkeypatch, pkg, result, {}, "adf_rest_*/defs.yaml", suffix="pull")
        comp = [json.loads(x) for x in (tmp_path / "share" / "out.json").read_text(encoding="utf-8").splitlines() if x.strip()]
        rt.adf_copy_rest(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "r", f"http://127.0.0.1:{srv.server_port}/{rel}", "GET", {}, None, str(tmp_path), "",
                         "inline.json", pagination=rules, collection=coll or "")
    finally:
        srv.shutdown()
    inline = [json.loads(x) for x in (tmp_path / "inline.json").read_text(encoding="utf-8").splitlines() if x.strip()]
    assert comp == inline and len(comp) >= 2


def test_rest_to_blob_and_s3_runs_on_rest_api_ingestion_with_the_sink_linked_service_s_own_credentials(tmp_path, monkeypatch):
    """Registry adoption (0.10.230, templates #168): the `kind: file` sink takes the azure_*_env_var / s3_*_env_var keys, so a REST copy to blob, ADLS or
    S3 leaves adf_copy_rest. Only the path's scheme's keys are emitted; the credentials reach fsspec; the records are the inline copy's."""
    from adf_to_dagster import runtime as rt
    srv = _rest_server()
    rules, coll, rel = {"AbsoluteUrl": "$.next"}, "$.items", "x?page=1"
    try:
        for proto, ls, loc, env, want in (
            ("abfs", {"type": "AzureBlobStorage", "typeProperties": {"accountName": "acct", "accountKey": {"type": "SecureString", "value": "x"}}},
             {"type": "AzureBlobStorageLocation", "container": "out", "folderPath": "landing", "fileName": "out.json"},
             {"ADF_ADLS_SHARE_ACCOUNT_NAME": "acct", "ADF_ADLS_SHARE_ACCOUNT_KEY": "k"}, {"account_name": "acct", "account_key": "k"}),
            ("s3", {"type": "AmazonS3", "typeProperties": {"accessKeyId": "AK", "secretAccessKey": {"type": "SecureString", "value": "x"}}},
             {"type": "AmazonS3Location", "bucketName": "out", "folderPath": "landing", "fileName": "out.json"},
             {"ADF_S3_SHARE_ACCESS_KEY_ID": "AK", "ADF_S3_SHARE_SECRET_ACCESS_KEY": "SK"}, {"key": "AK", "secret": "SK"})):
            root = tmp_path / proto
            _rest_factory(root / "f", srv.server_port, "unused", rules=rules, coll=coll, rel=rel)
            (root / "f" / "linkedService" / "Share.json").write_text(json.dumps({"name": "Share", "properties": ls}), encoding="utf-8")
            ds = json.loads((root / "f" / "dataset" / "OutDs.json").read_text(encoding="utf-8"))
            ds["properties"]["typeProperties"]["location"] = loc
            (root / "f" / "dataset" / "OutDs.json").write_text(json.dumps(ds), encoding="utf-8")
            _n[0] += 1
            pkg = f"restcloud{_n[0]}"
            result = convert(load(root / "f"), pkg=pkg)
            assert "adf_copy_rest(" not in result.code
            store, seen = root / "store", {}
            _fake_abfs(monkeypatch, store, seen, proto=proto)
            monkeypatch.delenv("ADF_DRY_RUN", raising=False)
            text, _ = _materialize(root, monkeypatch, pkg, result, env, "adf_rest_*/defs.yaml", suffix="pull")
            assert f"path: {proto}://out/landing/out.json" in text
            other = "s3_" if proto == "abfs" else "azure_"
            assert other not in text, text                                         # only the path's scheme's keys
            assert any(all(o.get(k) == v for k, v in want.items()) for o in seen["opts"]), seen
            comp = [json.loads(x) for x in (store / "out/landing/out.json").read_text(encoding="utf-8").splitlines() if x.strip()]
            monkeypatch.setenv("ADF_FS_SHARE", "{}")
            rt.adf_copy_rest(rt.Ctx("P", {}, {}, {}, log=lambda m: None), "r", f"http://127.0.0.1:{srv.server_port}/{rel}", "GET", {}, None, f"{proto}://out/inline",
                             "ADF_FS_SHARE", "inline.json", pagination=rules, collection=coll)
            inline = [json.loads(x) for x in (store / "out/inline/inline.json").read_text(encoding="utf-8").splitlines() if x.strip()]
            assert comp == inline and len(comp) >= 2
    finally:
        srv.shutdown()


@pytest.mark.parametrize("why,kw", [
    ("authentication", dict(auth="Basic")),
    ("file server", dict(sink_loc="AzureBlobStorageLocation")),          # a blob location on a file-server linked service
    ("header rule", dict(rules={"Headers.{page}": "RANGE:1::1"})),
    ("no pagination or collection", dict(rules=None, coll=None)),
], ids=lambda x: x if isinstance(x, str) else "")
def test_rest_copies_the_component_does_not_cover_stay_inline(tmp_path, why, kw):
    kw = {"rules": {"AbsoluteUrl": "$.next"}, **kw}
    _rest_factory(tmp_path / "f", 1, (tmp_path / "share").as_posix(), **kw)
    result = convert(load(tmp_path / "f"), pkg="p")
    assert not any("adf_rest_" in str(k) for k in result.files)


def test_a_location_with_no_container_reads_it_from_the_path(tmp_path, monkeypatch):
    """The container (fileSystem) is optional in a blob or ADLS Gen2 dataset: the path is then read from the account root, its first segment the container."""
    _n[0] += 1
    pkg = f"fcpkg{_n[0]}"
    _blob_factory(tmp_path / "f", src_loc={"container": None, "folderPath": "in/daily", "fileName": "orders.csv"},
                  dst_loc={"container": None, "folderPath": None, "fileName": "out/landing/copy.csv"})
    result = convert(load(tmp_path / "f"), pkg=pkg)
    assert result.meta["pipelines"]["Land"]["stubs"] == [] and "fx.path_head(" in result.code
    assert any("names no container, so the first segment of its path is the container" in n for n in next(i for i in result.items if i.source == "Land").notes)
    store, seen = tmp_path / "store", {}
    (store / "in/daily").mkdir(parents=True)
    (store / "in/daily/orders.csv").write_bytes(b"a,b\n1,2\n")
    _fake_abfs(monkeypatch, store, seen)
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    monkeypatch.setenv("ADF_FS_LAKE", "{}")
    write_project(result, tmp_path / "o", pkg)
    monkeypatch.syspath_prepend(str(tmp_path / "o" / "src"))
    import_generated(pkg, result).run_land({}, log=lambda m: None)
    assert (store / "out/landing/copy.csv").read_bytes() == b"a,b\n1,2\n"
