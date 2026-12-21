"""The suite runs only local fixtures, so it opts in to execution for the subprocess tools it drives (airflow_ir.py, airflow_truth.py, the parity runners). The safety guard itself stays on in
every child (loopback only, credentials removed); tests of the opt-in gate delete this variable explicitly."""
import os

os.environ.setdefault("AF_MIGRATION_EXECUTE", "1")
# The shim tests pin the plain-Python service calls their fixtures were written against; the registry-resource default (`--service-calls registry`) has its own tests,
# which pass the flag explicitly (tests/test_databricks_and_safety.py).
os.environ.setdefault("AIRFLOW_MIGRATION_SERVICE_CALLS", "shims")
# The converter's default output is the components layout (`--output components`: a folder per DAG). The older suites were written against the flat Python output and do not pass
# `--output`, so they pin it here; the components default has its own tests, which pass the flag (or clear this variable) explicitly (tests/test_components_layout.py).
os.environ.setdefault("AIRFLOW_MIGRATION_OUTPUT", "python")


import pytest  # noqa: E402

# AIRFLOW_SKILL_REQUIRE_DEPS=dagster,sqlalchemy,...: a listed module that is missing FAILS its tests instead of skipping them (`importorskip` otherwise hides a broken environment as "skipped").
_REQUIRED = {m.strip() for m in os.environ.get("AIRFLOW_SKILL_REQUIRE_DEPS", "").split(",") if m.strip()}
if _REQUIRED:
    _orig_importorskip = pytest.importorskip

    def _strict_importorskip(modname, *args, **kwargs):
        if modname.split(".")[0] in _REQUIRED:
            import importlib
            return importlib.import_module(modname)
        return _orig_importorskip(modname, *args, **kwargs)

    pytest.importorskip = _strict_importorskip


@pytest.fixture(autouse=True)
def _no_leaked_dagster_defs_state_storage():
    """A schedule/sensor context built without `with` keeps its instance's defs-state storage registered after the temp instance is deleted; the next in-process component load then reads
    the dead sqlite file ("unable to open database file"). Restore the registry after every test so one test's context cannot poison the next."""
    try:
        from dagster._core.storage.defs_state import base as _b
        token = _b._active_storages.get()
    except Exception:
        yield
        return
    yield
    _b._active_storages.set(token)


@pytest.fixture(autouse=True)
def _restore_environment_after_each_test():
    """Several suites set variables with `os.environ[...] = ...` / `os.environ.update(...)` and never put them back (AIRFLOW_CONN_*, WH_URL, PARTNER_API_*); the next suite then sees a connection
    that disagrees with its own. Put the process environment back after every test."""
    import os as _os
    before = dict(_os.environ)
    yield
    for k in set(_os.environ) - set(before):
        _os.environ.pop(k, None)
    for k, v in before.items():
        if _os.environ.get(k) != v:
            _os.environ[k] = v


@pytest.fixture(autouse=True, scope="module")
def _forget_generated_packages_after_each_module(tmp_path_factory):
    """The suites generate packages named `gpkg`, `pkg`, `cupkg`... under temp folders and import them in-process. A package left in sys.modules (or its folder on sys.path) from one file makes the
    next file's `gpkg.defs.<x>` resolve to the wrong folder ("No module named gpkg.defs.gated_ok"). Drop whatever this file imported from a pytest temp folder."""
    import sys as _sys
    mods, paths = set(_sys.modules), list(_sys.path)
    yield
    base = str(tmp_path_factory.getbasetemp().resolve())
    for name in set(_sys.modules) - mods:
        f = getattr(_sys.modules.get(name), "__file__", None) or ""
        spec_paths = list(getattr(getattr(_sys.modules.get(name), "__spec__", None), "submodule_search_locations", None) or [])
        if str(f).startswith(base) or any(str(p).startswith(base) for p in spec_paths) or str(getattr(_sys.modules.get(name), "__path__", "")).find(base) >= 0:
            _sys.modules.pop(name, None)
    _sys.path[:] = [p for p in _sys.path if p in paths or not str(p).startswith(base)]


_CONVERTER_SETTINGS = ("RETURN_ALL", "MAP_MODE", "AF_MAJOR", "DATASET_KEYS", "CATCHUP", "CAVEATS", "OUTPUT", "DBT_DIR", "GRANULARITY", "SERVICE_CALLS", "SENSOR_TRIGGERS")


@pytest.fixture(autouse=True)
def _restore_converter_settings_after_each_test():
    """`convert_ir.main()` called in-process sets module globals from its flags (`--service-calls`, `--output`, ...) and leaves them set; the next test that calls `convert_dag` in-process then
    converts with another test's settings (a Teradata stub became a registry-resource step). Put them back after every test."""
    import sys as _sys
    mod = _sys.modules.get("convert_ir")
    before = {k: getattr(mod, k) for k in _CONVERTER_SETTINGS if mod is not None and hasattr(mod, k)}
    yield
    mod = _sys.modules.get("convert_ir")
    if mod is not None:
        for k, v in before.items():
            setattr(mod, k, v)
