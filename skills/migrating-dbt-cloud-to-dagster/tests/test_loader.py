import json

import pytest

from dbt_cloud_to_dagster import loader
from conftest import EXPORT, PLANTED


def test_loads_directory_form(export):
    assert sorted(export["projects"]) == [101, 102]
    assert {e["name"] for e in export["environments"].values()} >= {"Development", "Production", "Staging"}
    assert len(export["jobs"]) == 10
    assert export["account"]["id"]


def test_secret_fields_are_dropped_at_any_depth(export):
    text = json.dumps(export, default=str)
    for planted in PLANTED[:2]:
        assert planted not in text
    for e in export["environments"].values():
        assert "password" not in e["credentials"] and "private_key" not in e["credentials"]


def test_secret_env_vars_keep_their_name_only(export):
    ev = export["env_vars"][101]
    assert ev["DBT_ENV_SECRET_SNOWFLAKE_PASSWORD"] == {"secret": True, "values": {"project": None}} or ev["DBT_ENV_SECRET_SNOWFLAKE_PASSWORD"]["secret"]
    assert all(v is None for v in ev["DBT_ENV_SECRET_SNOWFLAKE_PASSWORD"]["values"].values())
    # a credential-looking name stored in clear text is treated as a secret too
    assert ev["DBT_PARTNER_API_TOKEN"]["secret"] and all(v is None for v in ev["DBT_PARTNER_API_TOKEN"]["values"].values())
    assert ev["DBT_SOURCE_DATABASE"]["values"]["Production"] == "RAW"
    assert export["job_env_vars"][2002]["DBT_SOURCE_DATABASE"]["values"]["job"] == "RAW_BACKFILL"


def test_bundle_form_and_raw_bodies(tmp_path):
    def body(name):
        return json.loads((EXPORT / name).read_text(encoding="utf-8"))
    bundle = {"account": body("account.json"), "projects": body("projects.json"), "environments": body("environments.json")["data"],
              "jobs": body("jobs.json"), "connections": body("connections.json"),
              "environment_variables": {"101": body("environment_variables/101.json")}}
    f = tmp_path / "bundle.json"
    f.write_text(json.dumps(bundle), encoding="utf-8")
    exp = loader.load(f)
    assert len(exp["jobs"]) == 10 and 101 in exp["env_vars"]


def test_missing_files_are_reported(tmp_path):
    with pytest.raises(loader.ExportError, match="projects.json"):
        loader.load(tmp_path)


@pytest.mark.parametrize("name,secret", [("DBT_ENV_SECRET_X", True), ("SNOWFLAKE_PASSWORD", True), ("MY_API_KEY", True),
                                         ("DBT_SOURCE_DATABASE", False), ("DBT_ENV_CUSTOM_ENV_TEAM", False)])
def test_is_secret_name(name, secret):
    assert loader.is_secret_name(name) is secret
