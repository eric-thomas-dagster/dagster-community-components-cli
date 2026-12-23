"""Registry field released in dagster-community-components 0.10.236 (templates #274) that the converter emits: `reference_files.os: auto` on
azure_batch_task_asset (wishlist row 21). The component reads the pool's node agent SKU from Batch when the task is added, so the generated project no
longer needs ADF_BATCH_<LS>_POOL_OS. Runs the released component against a faked azure-batch client; never a live service."""
import types

import pytest

from test_registry_adoption_0_10_234 import _batch_factory, _defs, _materialize, _project

pytest.importorskip("dagster_community_components")


def _client(seen, pool):
    class Client:
        def __init__(self, creds, batch_url):
            self.job = types.SimpleNamespace(add=lambda p: None, delete=lambda j: None)
            self.task = types.SimpleNamespace(add=lambda job_id, task: seen.append(task),
                                              get=lambda j, t: types.SimpleNamespace(state="completed", execution_info=types.SimpleNamespace(
                                                  exit_code=0, result="success", failure_info=None)))
            self.file = types.SimpleNamespace(get_from_task=lambda j, t, n: [b""])
            self.pool = types.SimpleNamespace(get=lambda p: (seen.append(("pool", p)), pool)[1])
    return Client


def _run(tmp_path, monkeypatch, pool, ok=True):
    import azure.batch
    acts, ls = _batch_factory(extendedProperties={"day": "2026-12-01"})
    result, out, pkg = _project(tmp_path, acts, linked_services=ls)
    assert result.meta["pipelines"]["P"]["stubs"] == []
    seen = []
    monkeypatch.setattr(azure.batch, "BatchServiceClient", _client(seen, pool))
    monkeypatch.setenv("ADF_BATCH_BATCH_ACCESS_KEY", "k")
    monkeypatch.setenv("ADF_BATCH_BLOB_APPS_CONTAINER_URL", "https://x.blob.core.windows.net/apps?sv=1")
    monkeypatch.delenv("ADF_DRY_RUN", raising=False)
    r = _materialize(_defs(monkeypatch, out, pkg), "p_run_exe", ok=ok)
    return result, out, seen, r


def test_row21_reference_files_use_os_auto_and_the_project_asks_for_no_pool_os(tmp_path, monkeypatch):
    linux = types.SimpleNamespace(virtual_machine_configuration=types.SimpleNamespace(node_agent_sku_id="batch.node.ubuntu 22.04"),
                                  cloud_service_configuration=None)
    result, out, seen, r = _run(tmp_path, monkeypatch, linux)
    text = next((out / "src").rglob("adf_batch_*/defs.yaml")).read_text(encoding="utf-8")
    assert "os: auto" in text
    generated = " ".join(p.read_text(encoding="utf-8", errors="ignore") for p in out.rglob("*") if p.is_file())
    assert "POOL_OS" not in generated and "POOL_OS" not in " ".join(result.questions["P"])
    notes = " ".join(next(i for i in result.items if i.source == "P").notes)
    assert "os: auto" in notes and "POOL_OS" not in notes
    assert ("pool", "etl-pool") in seen                                    # the pool named by the linked service is read
    (task,) = [t for t in seen if not isinstance(t, tuple)]
    assert task.command_line.startswith("/bin/sh -c '") and task.command_line.endswith(" && cmd /c run.cmd'")
    (mat,) = r.asset_materializations_for_node("p_run_exe")
    assert mat.metadata["pool_os"].value == "linux"


def test_row21_a_windows_pool_gets_the_powershell_wrapper(tmp_path, monkeypatch):
    win = types.SimpleNamespace(virtual_machine_configuration=types.SimpleNamespace(node_agent_sku_id="batch.node.windows amd64"),
                                cloud_service_configuration=None)
    _, _, seen, r = _run(tmp_path, monkeypatch, win)
    (task,) = [t for t in seen if not isinstance(t, tuple)]
    assert task.command_line.startswith("powershell.exe ")
    (mat,) = r.asset_materializations_for_node("p_run_exe")
    assert mat.metadata["pool_os"].value == "windows"


def test_row21_a_pool_with_no_node_agent_sku_fails_and_asks_for_os(tmp_path, monkeypatch):
    unknown = types.SimpleNamespace(virtual_machine_configuration=None, cloud_service_configuration=None)
    _, _, seen, r = _run(tmp_path, monkeypatch, unknown, ok=False)
    assert [t for t in seen if not isinstance(t, tuple)] == []             # no task is added
    msg = " ".join(str(e.event_specific_data) for e in r.all_events if e.is_failure)
    assert "set reference_files.os to linux or windows" in msg
