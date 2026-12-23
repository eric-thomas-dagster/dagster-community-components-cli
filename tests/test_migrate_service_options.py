"""tools/migrate_service/runner.py: converter options from the tool page are checked before they reach a command line."""
import importlib.util
from pathlib import Path

import pytest

RUNNER = Path(__file__).resolve().parents[1] / "tools" / "migrate_service" / "runner.py"
spec = importlib.util.spec_from_file_location("migrate_runner", RUNNER)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def test_every_tool_has_an_options_table():
    assert set(runner.OPTIONS) == set(runner.TOOLS)


def test_page_fields_become_flags_on_the_right_step():
    env = {"SKILL_FIELD_MAPPING": "partitions", "SKILL_FIELD_CATCHUP": "partitions", "SKILL_FIELD_PARTITION_START": "2024-06-01",
           "SKILL_FIELD_AIRFLOW_MAJOR": "3", "SKILL_FIELD_EXPAND_FACTORIES": "false", "SKILL_FIELD_RETURN_ALL": "false",
           "SKILL_FIELD_PROVIDED_TOOLS": "psql,aws", "SKILL_FIELD_GRANULARITY": ""}
    opts = runner.collect_options("airflow", [], env)
    assert "granularity" not in opts                   # empty keeps the skill's default
    args = runner.option_args("airflow", opts)
    assert args["reader"] == ["--airflow-major", "3", "--no-expand"]
    conv = args["convert"]
    for pair in (["--mapping", "partitions"], ["--catchup", "partitions"], ["--partition-start", "2024-06-01"],
                 ["--provided-tools", "psql,aws"]):
        i = conv.index(pair[0])
        assert conv[i:i + 2] == pair
    assert "--return-all" not in conv


def test_option_flag_overrides_env():
    opts = runner.collect_options("runmyjobs", ["chains=assets"], {"SKILL_FIELD_CHAINS": "task"})
    assert runner.option_args("runmyjobs", opts) == {"convert": ["--chains", "assets"]}


@pytest.mark.parametrize("tool,name,value", [
    ("airflow", "mapping", "everything"),                # not a choice
    ("airflow", "partition_start", "--out-dir=/etc"),    # never a flag
    ("airflow", "partition_start", "2024-6-1"),
    ("airflow", "dbt_dir", "../../outside"),
    ("airflow", "dbt_dir", "/abs/path"),
    ("airflow", "provided_tools", "psql; rm -rf /"),
    ("airflow", "expand_factories", "maybe"),
    ("runmyjobs", "dbt_model_jobs", "12,abc"),
])
def test_values_that_are_not_allowed_stop_the_run(tool, name, value):
    with pytest.raises(ValueError, match=name):
        runner.option_args(tool, {name: value})


def test_unknown_option_is_refused():
    with pytest.raises(ValueError, match="unknown option"):
        runner.collect_options("adf", ["mapping=graph"], {})


def test_checkbox_flags():
    assert runner.option_args("streamsets", {"dataframe_route": "true"}) == {"convert": ["--dataframe-route"]}
    assert runner.option_args("streamsets", {"dataframe_route": "false"}) == {"convert": []}


def test_every_skill_in_the_repo_is_a_tool():
    skills = {p.name for p in (RUNNER.parents[2] / "skills").glob("migrating-*-to-dagster")}
    assert skills == set(runner.TOOLS.values())
    assert set(runner.LABELS) == set(runner.TOOLS)
    assert set(runner.MODULES) == set(runner.TOOLS) - {"airflow"}


def test_dbt_cloud_url_must_be_dbt_cloud():
    ok = runner.option_args("dbt_cloud", {"dbt_account_id": "12345", "dbt_base_url": "https://ab123.us1.dbt.com"})
    assert ok["fetch"] == ["--account-id", "12345", "--base-url", "https://ab123.us1.dbt.com"]
    for bad in ("http://cloud.getdbt.com", "https://cloud.getdbt.com.evil.example", "https://evil.example/?x=getdbt.com",
                "https://169.254.169.254", "https://getdbt.com@evil.example"):
        with pytest.raises(ValueError):
            runner.option_args("dbt_cloud", {"dbt_base_url": bad})


def test_pairs_become_one_flag_each():
    args = runner.option_args("dbt_cloud", {"dbt_manifest_jobs": "101=2001, 102=2010", "dbt_projects": "101=analytics/dbt"})
    assert args["fetch"] == ["--manifest-from-job", "101=2001", "--manifest-from-job", "102=2010"]
    assert args["map"] == ["--dbt-project", "101=analytics/dbt"]
    for bad in ("101", "101=../etc", "x=1", "101=/abs"):
        with pytest.raises(ValueError):
            runner.option_args("dbt_cloud", {"dbt_projects": bad})


def test_counts_keep_the_three_and_add_the_skills_own_statuses():
    rows = [{"status": s} for s in ("converted", "bridged", "bridged", "removed")]
    c = runner.count_rows(rows)
    assert c == {"converted": 1, "stubbed": 0, "failed": 0, "bridged": 2, "removed": 1}
    assert "2 bridged" in runner.counts_phrase(c)


def test_a_control_m_xml_zip_is_unpacked(tmp_path):
    import zipfile
    with zipfile.ZipFile(tmp_path / "export.zip", "w") as z:
        z.writestr("deftable.xml", "<DEFTABLE/>")
    runner.unpack(tmp_path, "controlm")
    assert (tmp_path / "export" / "deftable.xml").exists()


def test_only_control_m_exports_go_to_the_control_m_converter(tmp_path):
    (tmp_path / "package.json").write_text('{"name": "x", "dependencies": {}}', encoding="utf-8")
    (tmp_path / "pom.xml").write_text("<project/>", encoding="utf-8")
    (tmp_path / "flow.json").write_text('{"FIN": {"Type": "Folder", "J1": {"Type": "Job:Command"}}}', encoding="utf-8")
    (tmp_path / "deftable.xml").write_text("<DEFTABLE><FOLDER/></DEFTABLE>", encoding="utf-8")
    assert sorted(p.name for p in tmp_path.iterdir() if runner._looks_like_controlm(p)) == ["deftable.xml", "flow.json"]
