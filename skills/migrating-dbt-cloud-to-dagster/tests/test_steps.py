import pytest

from dbt_cloud_to_dagster.steps import parse_step


def test_build_with_selection_and_flags():
    s = parse_step("""dbt build --select tag:weekly+ --full-refresh --vars '{"run_type": "full"}'""")
    assert s.command == "build" and s.select == ["tag:weekly+"]
    assert s.carried == ["--full-refresh", "--vars", '{"run_type": "full"}'] and not s.unknown


def test_short_flags_and_multiple_values():
    s = parse_step("dbt run -s a b --exclude c -x")
    assert s.command == "run" and s.select == ["a", "b"] and s.exclude == ["c"] and "--fail-fast" in s.carried


def test_models_alias_and_selector():
    assert parse_step("dbt test -m stg_orders").select == ["stg_orders"]
    assert parse_step("dbt build --selector nightly").selector == "nightly"


def test_run_operation():
    s = parse_step("dbt run-operation grant_select --args '{role: reporter}'")
    assert s.command == "run-operation" and s.macro == "grant_select" and s.macro_args == "{role: reporter}"


@pytest.mark.parametrize("raw", ["dbt build --select state:modified+", "dbt build -s result:error+", "dbt run --defer --state prod"])
def test_state_usage_is_detected(raw):
    assert parse_step(raw).uses_state


def test_two_word_commands_and_errors():
    assert parse_step("dbt source freshness").command == "source freshness"
    assert parse_step("dbt docs generate").command == "docs generate"
    assert parse_step("dbt build --select 'unbalanced").error
    assert parse_step("dbt build --bogus-flag").unknown == ["--bogus-flag"]


def test_global_flags_before_the_command():
    s = parse_step("dbt --warn-error build --select tag:daily")
    assert s.command == "build" and s.select == ["tag:daily"] and "--warn-error" in s.carried
