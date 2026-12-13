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
