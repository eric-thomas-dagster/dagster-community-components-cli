import os
from pathlib import Path

import pytest

from dbt_cloud_to_dagster import convert, loader

HERE = Path(__file__).parent
EXPORT = HERE / "fixtures" / "admin_api"
JAFFLE = HERE / "fixtures" / "jaffle_shop"
# values planted in the fixtures that must never reach any output
PLANTED = ("fixture-value-must-not-be-copied", "**********", "fixture-private-key-id")

os.environ.setdefault("DBT_SEND_ANONYMOUS_USAGE_STATS", "false")


@pytest.fixture(scope="session")
def export():
    return loader.load(EXPORT)


@pytest.fixture(scope="session")
def plan(export, tmp_path_factory):
    """The fixtures converted with jaffle_shop as project 101 (parsed on the local_duckdb output)."""
    return convert.plan(export, dbt_projects={101: str(JAFFLE)}, local_duckdb=True, parse_target="local_duckdb",
                        work_dir=tmp_path_factory.mktemp("work"))


@pytest.fixture(scope="session")
def jobs(plan):
    return {j["id"]: j for j in plan["jobs"]}


def codes(job):
    return {d["code"] for d in job["differences"]}
