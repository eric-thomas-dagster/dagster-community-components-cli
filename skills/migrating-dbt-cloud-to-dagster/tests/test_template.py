import importlib.util
import os
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).parent.parent / "src" / "dbt_cloud_to_dagster" / "templates" / "dbt_cloud_project.py"


@pytest.fixture(scope="module")
def tmpl():
    spec = importlib.util.spec_from_file_location("dbt_cloud_project_template", TEMPLATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_tag_allowlist(tmpl):
    assert tmpl.parse_cli_tag("""--full-refresh --vars '{"run_type": "full"}' --threads 4""") == [
        "--full-refresh", "--vars", '{"run_type": "full"}', "--threads", "4"]
    assert tmpl.parse_cli_tag("") == []
    import dagster as dg
    with pytest.raises(dg.Failure):
        tmpl.parse_cli_tag("--profiles-dir /etc")
    with pytest.raises(dg.Failure):
        tmpl.parse_cli_tag("--vars")


def test_env_tag_and_environ(tmpl, monkeypatch):
    assert tmpl.parse_env_tag("A=1 'B=two words'") == {"A": "1", "B": "two words"}
    monkeypatch.setenv("A", "orig")
    with tmpl._environ({"A": "x", "NEW_ONE": "y"}):
        assert os.environ["A"] == "x" and os.environ["NEW_ONE"] == "y"
    assert os.environ["A"] == "orig" and "NEW_ONE" not in os.environ


def test_component_is_a_dbt_project_component(tmpl):
    from dagster_dbt import DbtProjectComponent
    assert issubclass(tmpl.DbtCloudProjectComponent, DbtProjectComponent)
    assert "enriched" not in tmpl.DbtCloudProjectComponent.__mro__[1].__module__   # the default is the official component


def test_enriched_fallback_template_is_separate():
    from pathlib import Path
    src = (Path(__file__).parent.parent / "src" / "dbt_cloud_to_dagster" / "templates" / "dbt_cloud_enriched_project.py").read_text(encoding="utf-8")
    assert "class DbtCloudEnrichedProjectComponent(DbtCloudJobTags, EnrichedDbtProjectComponent)" in src
    # the module path: the package's top-level name is a lazy stub that cannot be subclassed
    assert "from dagster_community_components.assets.dbt.enriched_dbt_project.component import EnrichedDbtProjectComponent" in src
