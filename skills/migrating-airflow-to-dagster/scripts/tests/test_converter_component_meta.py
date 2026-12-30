"""`--output components` carries what the Python output carries (owners, DAG tags, description) on every registry component that has the field, and only there (sixth pass).
The fields come from the registry's own schema.json (0.10.210): a component without a field gets nothing, and the gap is a row in reference/component-wishlist-open.md."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

dg = pytest.importorskip("dagster")
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import convert_ir as C  # noqa: E402
from test_convert_ir import dag, fn, task  # noqa: E402
from test_registry_resources import _convert, _load, _reg207_pkg  # noqa: E402,F401
from test_converter_pass9 import _docs, _reg_env  # noqa: E402

COMPONENT_DIRS = {"ShellCommandAssetComponent": "shell_command_asset", "PythonCallableAssetComponent": "python_callable_asset", "WaitUntilAssetComponent": "wait_until_asset",
                  "K8sJobAssetComponent": "k8s_job_asset", "DockerContainerAssetComponent": "docker_container_asset", "SodaCheckComponent": "soda_check", "CronScheduleComponent": "cron_schedule",
                  "TriggerJobAssetComponent": "trigger_job_asset", "SqlAssetComponent": "sql_asset", "EmailSendAssetComponent": "email_send_asset",
                  "DbtCommandAssetComponent": "dbt_command_asset", "SparkSubmitAssetComponent": "spark_submit_asset", "HiveQueryAssetComponent": "hive_query_asset", "PipesPythonAssetComponent": "pipes_python_asset"}


def _schema_attrs(comp):
    root = _reg207_pkg()
    f = next(root.rglob(f"{COMPONENT_DIRS[comp]}/schema.json"))
    return set(json.loads(f.read_text(encoding="utf-8"))["attributes"])


# `freshness_max_lag_minutes` is declared by more components in the installed registry (0.10.247) than the converter writes it on: the pin is >=0.10.237 and the field is not known to exist
# on those components there. Adopting it on one more component is a wishlist-checked change to the table, not an edit to this test.
NOT_WRITTEN_ANYWHERE_YET = {"freshness_max_lag_minutes"}


def test_the_pinned_field_table_equals_what_each_registry_schema_declares():
    """a component that gains owners / asset_tags / description in a later release shows up here as a failure to update the table (and the wishlist row)."""
    if _reg207_pkg() is None:
        pytest.skip("registry is not installed")
    for comp, fields in C.COMPONENT_META_FIELDS.items():
        declared = _schema_attrs(comp) & {"owners", "asset_tags", "description", "kinds", "freshness_max_lag_minutes"}
        assert fields <= declared, comp                                                                       # never write a field the installed release lacks
        assert declared - fields <= NOT_WRITTEN_ANYWHERE_YET, (comp, declared - fields)                    # a newly declared field must be adopted (table + wishlist row) or listed below
    assert set(C.COMPONENT_META_FIELDS) == set(COMPONENT_DIRS)


def test_component_meta_attrs_emits_only_what_the_component_has():
    d = dag([], kind="once")
    d.update(tags=["finance", "bad tag!"], description="Nightly load")
    t = task("a", "BashOperator", owner="data-eng", template_fields={"bash_command": "true"})
    want = {"owners": ["team:data-eng"], "asset_tags": {"finance": "", "bad_tag": ""}, "description": "Nightly load"}
    lag = {}                                                                                              # an unscheduled (`once`) DAG: no freshness (dagster_idioms.py)
    assert C.component_meta_attrs("ShellCommandAssetComponent", d, t) == {**want, "kinds": ["shell"], **lag}      # kinds and freshness where the schema has the field
    assert C.component_meta_attrs("K8sJobAssetComponent", d, t) == {**want, "kinds": ["kubernetes"], **lag}
    assert C.component_meta_attrs("DockerContainerAssetComponent", d, t) == want                          # 0.10.217: owners, asset_tags and description; no kinds field
    assert C.component_meta_attrs("SodaCheckComponent", d, t) == {"description": "Nightly load"}      # 0.10.217: description only (checks have no owners or tags)
    assert C.component_meta_attrs("CronScheduleComponent", d, None) == {"description": "Nightly load"}    # a schedule has no task: the DAG's description
    assert C.component_meta_attrs("CronScheduleComponent", dag([], kind="once"), None) == {}
    assert C.component_meta_attrs("SomethingElse", d, t) == {}
    assert C.component_meta_attrs("ShellCommandAssetComponent", dag([], kind="once"), task("b", "BashOperator", owner="airflow")) == {"kinds": ["shell"]}     # nothing else to say
    assert C.component_meta_attrs("ShellCommandAssetComponent", dag([]), t)["freshness_max_lag_minutes"] == 2880                                       # a daily cron: one missed run


def _ir():
    d = dag([task("sh", "BashOperator", owner="data-eng,ops@example.com", template_fields={"bash_command": "echo hi"}, doc_md="Say hi"),
             task("py", "PythonOperator", up=["sh"], owner="data-eng", callable=fn("step_a"), op_args=[], op_kwargs={}),
             task("wait", "BashSensor", up=["py"], owner="data-eng", template_fields={"bash_command": "true"}, args={"retry_exit_code": 1},
                  sensor={"poke_interval": 5, "timeout": 60, "mode": "poke", "soft_fail": False, "exponential_backoff": False, "silent_fail": False, "never_fail": False})], kind="once")
    d.update(tags=["finance", "nightly"], description="Nightly load")
    return {"airflow_version": "x", "dags": [d]}


def test_components_output_carries_owners_tags_and_description_and_the_real_loader_accepts_them(tmp_path):
    _reg_env()
    rep = _convert(tmp_path, _ir(), "pkg_meta")["dags"]["d1"]
    assert rep["output"] == "components", rep
    docs = _docs(tmp_path, "pkg_meta")
    by = {d["attributes"].get("asset_name") or d["attributes"].get("asset_key"): d for d in docs if "Schedule" not in d["type"]}
    sh, py, wait = by["d1__sh"], by["d1/py" if "d1/py" in by else "d1__py"], by["d1__wait"]
    assert sh["attributes"]["owners"] == ["team:data-eng", "ops@example.com"] and sh["attributes"]["description"] == "Say hi" and sh["attributes"]["asset_tags"] == {"finance": "", "nightly": ""}
    assert py["attributes"]["owners"] == ["team:data-eng"] and py["attributes"]["description"] == "Nightly load" and py["attributes"]["asset_tags"] == {"finance": "", "nightly": ""}
    assert wait["attributes"]["owners"] == ["team:data-eng"] and wait["attributes"]["description"] == "Nightly load"
    defs = _load(tmp_path, "pkg_meta")                                   # the registry's own component classes validate every attribute (an invented field fails here)
    specs = {a.key.to_user_string(): a for ad in defs.assets for a in ad.specs}
    s = specs["d1__sh"] if "d1__sh" in specs else next(v for k, v in specs.items() if k.endswith("sh"))
    assert set(s.owners) == {"team:data-eng", "ops@example.com"} and s.description == "Say hi" and "finance" in s.tags and "nightly" in s.tags


def test_the_generated_components_project_loads_with_dg_list_defs(tmp_path):
    _reg_env()
    import rewrite_project as RPJ
    proj = tmp_path / "proj"
    shutil.copytree(HERE / "fixtures_component_project" / "rw_comp_demo", proj)
    pkg_dir = proj / "src" / "rw_comp_demo"
    shutil.rmtree(pkg_dir / "defs")
    (pkg_dir / "defs").mkdir()
    (pkg_dir / "defs" / "__init__.py").touch()
    (tmp_path / "ir.json").write_text(json.dumps(_ir()), encoding="utf-8")
    subprocess.run([sys.executable, str(HERE.parent / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(pkg_dir / "defs"), "--report", str(tmp_path / "r.json"), "--output", "components"],
                   check=True, capture_output=True)
    lst = RPJ.dg_list_defs(proj)
    if lst is None:
        pytest.skip("dg is not available here")
    keys = {a["asset_key"]: a for a in lst["assets"]}
    assert set(keys) == {"d1__sh", "d1__py", "d1__wait"}, sorted(keys)
    sh = keys["d1__sh"]                                                       # what `dg list defs --json` reports of the generated component
    assert sh["owners"] == [{"team": "data-eng"}, {"email": "ops@example.com"}] and sh["description"] == "Say hi"
    assert {t["key"] for t in sh["tags"]} == {"finance", "nightly"}


def test_docker_component_and_cron_schedule_carry_owners_tags_and_description_since_0_10_217(tmp_path):
    """the gap rows closed by 0.10.217: the DockerOperator component carries owners, tags and description, the cron schedule the DAG description; the real loader accepts every attribute."""
    _reg_env()
    from test_provider_ops import op, ir_of
    ir = ir_of(op("run", "DockerOperator", args={"image": "busybox:1", "command": "echo hi"}, tf={}))
    d = ir["dags"][0]
    d.update(tags=["finance"], description="Nightly load", schedule="0 3 * * *", schedule_kind="cron")
    d["tasks"][0].update(owner="data-eng", doc_md="Run the image")
    rep = _convert(tmp_path, ir, "pkg_meta2")["dags"]["d1"]
    assert rep["output"] == "components", rep
    by = {x["type"].split(".")[-1]: x["attributes"] for x in _docs(tmp_path, "pkg_meta2")}
    dk = by["DockerContainerAssetComponent"]
    assert dk["owners"] == ["team:data-eng"] and dk["description"] == "Run the image" and dk["asset_tags"] == {"finance": ""}
    assert by["CronScheduleComponent"]["description"] == "Nightly load"
    defs = _load(tmp_path, "pkg_meta2")                                          # the loader's own pydantic models validate the fields
    spec = next(a for ad in defs.assets for a in ad.specs)
    assert set(spec.owners) == {"team:data-eng"} and spec.description == "Run the image" and "finance" in spec.tags
