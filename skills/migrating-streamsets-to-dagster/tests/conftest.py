from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures" / "sdc"
collect_ignore_glob = ["fixtures/*"]     # fixtures/rewrite holds a test file meant for a generated project, not for this suite


@pytest.fixture
def fix():
    return FIX


@pytest.fixture(autouse=True)
def _clean_memory_fs():
    import fsspec
    fs = fsspec.filesystem("memory")
    fs.store.clear()
    yield
    fs.store.clear()
