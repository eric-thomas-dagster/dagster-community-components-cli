import yaml

from dbt_cloud_to_dagster import convert, profiles
from conftest import PLANTED


def _profiles(export, pid, local=False):
    envs = convert.deployment_envs(export, pid)
    prim = convert.primary_env(export, pid)
    return profiles.build_profiles(export["projects"][pid], envs, {}, prim["id"], "p", local)


def test_one_output_per_deployment_environment(export):
    pf = _profiles(export, 101, local=True)
    d = yaml.safe_load(pf["yaml"])["p"]
    assert set(d["outputs"]) == {"prod", "staging", "local_duckdb"}
    assert d["target"] == "{{ env_var('DBT_TARGET', 'prod') }}" and pf["default_target"] == "prod"
    prod = d["outputs"]["prod"]
    assert prod["type"] == "snowflake" and prod["threads"] == 8 and prod["schema"] == "analytics"
    assert prod["password"] == "{{ env_var('DBT_PRODUCTION_PASSWORD') }}"
    assert d["outputs"]["staging"]["private_key"].startswith("{{ env_var('DBT_STAGING_PRIVATE_KEY'")
    assert d["outputs"]["local_duckdb"]["type"] == "duckdb"


def test_credentials_are_names_only(export):
    for pid in (101, 102):
        pf = _profiles(export, pid)
        for planted in PLANTED:
            assert planted not in pf["yaml"]
        assert all(n.startswith("DBT_") for n in pf["env_names"])


def test_bigquery_output(export):
    d = yaml.safe_load(_profiles(export, 102)["yaml"])["p"]["outputs"]
    (out,) = d.values()
    assert out["type"] == "bigquery" and "keyfile" in out and "env_var(" in out["keyfile"]


def test_dbt_pins():
    pins, note = profiles.dbt_pins("1.9.0-latest", ["dbt-snowflake"])
    assert pins == ["dbt-core~=1.9.0", "dbt-snowflake~=1.9.0"] and "1.9" in note
    pins, note = profiles.dbt_pins("latest", ["dbt-snowflake"])
    # a release track names no version: pinned to the minor that parsed the project, never an open range
    assert pins[0] == f"dbt-core~={profiles.installed_dbt()}.0" and "latest" in note and not any(p.startswith("dbt-core>=") for p in pins)
    pins, note = profiles.dbt_pins("fusion-stable", ["dbt-snowflake"])
    assert pins[0].startswith("dbt-core~=1.") and profiles.is_fusion("fusion-stable") and profiles.is_fusion("2.0.1") and not profiles.is_fusion("1.9.0")


def test_connection_type_strips_adapter_version():
    assert profiles.connection_type({"connection": {"type": "snowflake_v0"}}) == "snowflake"
