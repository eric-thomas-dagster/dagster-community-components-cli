"""Smoke tests for the CLI — run with `pytest`."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from dagster_component_cli.cli import main
from dagster_component_cli.installer import file_url_for, parse_requirements
from dagster_component_cli.project import (
    CATEGORY_DIRS,
    find_project_root,
    resolve_install_dir,
)
from dagster_component_cli.registry import Registry

# ── fixtures ──────────────────────────────────────────────────────────────────


SAMPLE_MANIFEST = {
    "version": "1.0.0",
    "components": [
        {
            "id": "s3_parquet_io_manager",
            "name": "S3 Parquet IO Manager",
            "category": "io_manager",
            "description": "Stores assets as Parquet files on Amazon S3.",
            "tags": ["io_manager", "s3", "parquet"],
            "component_url": "https://raw.example.com/io_managers/s3_parquet_io_manager/component.py",
            "readme_url": "https://raw.example.com/io_managers/s3_parquet_io_manager/README.md",
        },
        {
            "id": "postgres_resource",
            "name": "PostgreSQL Resource",
            "category": "resource",
            "description": "Connect to a PostgreSQL database.",
            "tags": ["resource", "postgres", "database"],
            "component_url": "https://raw.example.com/resources/postgres_resource/component.py",
        },
    ],
}


def _registry_with(manifest):
    """Return a Registry whose .manifest is preset (skips network)."""
    r = Registry(url="https://example.invalid/manifest.json")
    r._manifest = manifest
    return r


# ── registry ──────────────────────────────────────────────────────────────────


def test_registry_get():
    r = _registry_with(SAMPLE_MANIFEST)
    c = r.get("s3_parquet_io_manager")
    assert c is not None
    assert c["category"] == "io_manager"
    assert r.get("does_not_exist") is None


def test_registry_search_by_id():
    r = _registry_with(SAMPLE_MANIFEST)
    matches = r.search("postgres")
    assert len(matches) == 1
    assert matches[0]["id"] == "postgres_resource"


def test_registry_search_by_tag():
    r = _registry_with(SAMPLE_MANIFEST)
    matches = r.search("parquet")
    assert {m["id"] for m in matches} == {"s3_parquet_io_manager"}


def test_registry_search_filter_by_category():
    r = _registry_with(SAMPLE_MANIFEST)
    matches = r.search("", category="resource")
    assert {m["id"] for m in matches} == {"postgres_resource"}


def test_registry_categories():
    r = _registry_with(SAMPLE_MANIFEST)
    cats = dict(r.categories())
    assert cats == {"io_manager": 1, "resource": 1}


# ── search: ranking + multi-term + agent_hints + keywords ────────────────────

SEARCH_MANIFEST = {
    "version": "1.0.0",
    "components": [
        {
            "id": "mssql_resource",
            "name": "MSSQL Resource",
            "category": "resource",
            "description": "Connect to Microsoft SQL Server / Azure SQL databases.",
            "tags": ["resource", "mssql", "database"],
            "keywords": ["sql server", "microsoft sql", "azure sql", "tsql", "sqlserver"],
        },
        {
            "id": "kafka_to_database_asset",
            "name": "Kafka to Database Asset",
            "category": "ingestion",
            "description": "Stream Kafka messages into a database table.",
            "tags": ["kafka", "ingestion", "streaming"],
            "keywords": ["upsert", "stream ingest"],
            "agent_hints": {
                "when_to_use": "Land Kafka topic events into a warehouse table.",
                "example_prompts": ["Ingest Kafka events into Postgres with upsert semantics"],
            },
        },
        {
            "id": "rest_api_fetcher",
            "name": "REST API Fetcher",
            "category": "ingestion",
            "description": "Fetch data from any REST API and materialize as an asset.",
            "tags": ["ingestion", "rest", "api"],
            "agent_hints": {
                "when_to_use": "Any REST endpoint returning JSON — per-partition dispatch supported.",
                "example_prompts": [
                    "Pull freight carrier rate feeds from FedEx and UPS APIs into a warehouse table"
                ],
            },
        },
        {
            "id": "unrelated_component",
            "name": "Unrelated Component",
            "category": "sensor",
            "description": "Some other thing entirely.",
            "tags": ["sensor", "other"],
        },
    ],
}


def test_search_multi_term_and_semantics():
    """All terms must match — a single-term hit is not enough."""
    r = _registry_with(SEARCH_MANIFEST)
    # "kafka" matches kafka_to_database_asset AND unrelated? No — check that
    # "kafka upsert" only returns the one component that has BOTH terms.
    matches = r.search("kafka upsert")
    assert {m["id"] for m in matches} == {"kafka_to_database_asset"}


def test_search_keywords_field():
    """`keywords: [...]` should be searchable and weighted higher than description."""
    r = _registry_with(SEARCH_MANIFEST)
    matches = r.search("sql server")
    assert matches[0]["id"] == "mssql_resource"


def test_search_agent_hints_when_to_use():
    """agent_hints.when_to_use should be searchable — this is the whole point of
    surfacing the intent field to search."""
    r = _registry_with(SEARCH_MANIFEST)
    matches = r.search("freight carrier")
    assert {m["id"] for m in matches} == {"rest_api_fetcher"}


def test_search_ranking_id_beats_description():
    """A hit in `id` outranks a hit only in `description`. Sample: `kafka` hits
    kafka_to_database_asset's id AND unrelated tag/description in the fixture
    if it existed — this test just verifies id-hits float to the top."""
    r = _registry_with(SEARCH_MANIFEST)
    scored = r.search("kafka", with_scores=True)
    # kafka_to_database_asset should score highest because id and name both hit.
    top_id = scored[0][0]["id"]
    assert top_id == "kafka_to_database_asset"


def test_search_with_scores_returns_tuples():
    r = _registry_with(SEARCH_MANIFEST)
    scored = r.search("mssql", with_scores=True)
    assert len(scored) == 1
    entry, score, matched = scored[0]
    assert entry["id"] == "mssql_resource"
    assert score > 0
    # matched should be a dict {field_name: [terms]}.
    assert isinstance(matched, dict)
    assert "id" in matched  # `mssql` hits the id


def test_search_empty_query_returns_all_filtered():
    """Empty query + category filter should still browse."""
    r = _registry_with(SEARCH_MANIFEST)
    matches = r.search("", category="ingestion")
    assert {m["id"] for m in matches} == {"kafka_to_database_asset", "rest_api_fetcher"}


def test_search_no_match_returns_empty():
    r = _registry_with(SEARCH_MANIFEST)
    assert r.search("nonexistent_term_zzz") == []


def test_search_case_insensitive():
    r = _registry_with(SEARCH_MANIFEST)
    matches = r.search("MSSQL")
    assert {m["id"] for m in matches} == {"mssql_resource"}


def test_search_produces_filter_still_works():
    r = _registry_with({
        "components": [
            {**c, "produces": ["asset"]} if c["category"] == "ingestion" else c
            for c in SEARCH_MANIFEST["components"]
        ]
    })
    matches = r.search("", produces="asset")
    assert {m["id"] for m in matches} == {"kafka_to_database_asset", "rest_api_fetcher"}


# ── installer helpers ─────────────────────────────────────────────────────────


def test_file_url_for_swaps_filename():
    component = {
        "id": "x",
        "component_url": "https://raw.example.com/path/to/component.py",
    }
    assert file_url_for(component, "README.md") == "https://raw.example.com/path/to/README.md"
    assert file_url_for(component, "io_manager.py") == "https://raw.example.com/path/to/io_manager.py"


def test_parse_requirements(tmp_path: Path):
    req = tmp_path / "requirements.txt"
    req.write_text(
        "# comment line\n"
        "dagster\n"
        "\n"
        "pandas>=1.5.0\n"
        "  # leading whitespace comment\n"
        "  pyarrow  \n"
    )
    assert parse_requirements(tmp_path) == ["dagster", "pandas>=1.5.0", "pyarrow"]


def test_parse_requirements_missing_file(tmp_path: Path):
    assert parse_requirements(tmp_path) == []


# ── project ───────────────────────────────────────────────────────────────────


def test_find_project_root_via_pyproject(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    assert find_project_root(sub) == tmp_path


def test_find_project_root_via_defs_dir(tmp_path: Path):
    (tmp_path / "defs").mkdir()
    sub = tmp_path / "deeper"
    sub.mkdir()
    assert find_project_root(sub) == tmp_path


def test_find_project_root_returns_none_when_absent(tmp_path: Path):
    assert find_project_root(tmp_path) is None


def test_resolve_install_dir_uses_category_mapping(tmp_path: Path):
    component = {"id": "s3_parquet_io_manager", "category": "io_manager"}
    target = resolve_install_dir(tmp_path, component)
    assert target == tmp_path / "components" / CATEGORY_DIRS["io_manager"] / "s3_parquet_io_manager"


def test_resolve_install_dir_explicit_target_overrides(tmp_path: Path):
    component = {"id": "x", "category": "resource"}
    target = resolve_install_dir(tmp_path, component, target_dir=str(tmp_path / "custom"))
    assert target == tmp_path / "custom"


# ── CLI smoke tests ───────────────────────────────────────────────────────────


def test_cli_version():
    runner = CliRunner()
    result = runner.invoke(main, ["--version"])
    assert result.exit_code == 0
    assert "dagster-component" in result.output


def test_cli_help():
    runner = CliRunner()
    result = runner.invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "Search, install, and manage" in result.output


def test_cli_info_not_found():
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg:
        MockReg.return_value = _registry_with(SAMPLE_MANIFEST)
        result = runner.invoke(main, ["info", "does_not_exist"])
    assert result.exit_code == 1


def test_cli_info_found():
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg:
        MockReg.return_value = _registry_with(SAMPLE_MANIFEST)
        result = runner.invoke(main, ["info", "postgres_resource"])
    assert result.exit_code == 0
    assert "postgres_resource" in result.output
    assert "PostgreSQL Resource" in result.output


def test_cli_search_finds_matches():
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg:
        MockReg.return_value = _registry_with(SAMPLE_MANIFEST)
        result = runner.invoke(main, ["search", "postgres"])
    assert result.exit_code == 0
    assert "postgres_resource" in result.output


def test_cli_search_no_matches():
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg:
        MockReg.return_value = _registry_with(SAMPLE_MANIFEST)
        result = runner.invoke(main, ["search", "completely_unrelated_xyz"])
    assert result.exit_code == 0
    assert "No components match" in result.output


# ── init ──────────────────────────────────────────────────────────────────────


def test_cli_init_writes_three_files(tmp_path: Path):
    runner = CliRunner()
    result = runner.invoke(main, ["init", "--target-dir", str(tmp_path)])
    assert result.exit_code == 0
    assert (tmp_path / "CLAUDE.md").exists()
    assert (tmp_path / ".cursorrules").exists()
    assert (tmp_path / ".github" / "copilot-instructions.md").exists()
    assert "dagster-component" in (tmp_path / "CLAUDE.md").read_text()


def test_cli_init_skips_existing_without_force(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("existing content")
    runner = CliRunner()
    result = runner.invoke(main, ["init", "--target-dir", str(tmp_path)])
    assert result.exit_code == 0
    assert (tmp_path / "CLAUDE.md").read_text() == "existing content"
    assert "exists" in result.output


def test_cli_init_overwrites_with_force(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("existing content")
    runner = CliRunner()
    result = runner.invoke(main, ["init", "--target-dir", str(tmp_path), "--force"])
    assert result.exit_code == 0
    assert "existing content" not in (tmp_path / "CLAUDE.md").read_text()
    assert "Dagster" in (tmp_path / "CLAUDE.md").read_text()


def test_cli_init_skip_flags(tmp_path: Path):
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["init", "--target-dir", str(tmp_path), "--no-cursor", "--no-copilot"],
    )
    assert result.exit_code == 0
    assert (tmp_path / "CLAUDE.md").exists()
    assert not (tmp_path / ".cursorrules").exists()
    assert not (tmp_path / ".github" / "copilot-instructions.md").exists()


# ── id@ref pinning ────────────────────────────────────────────────────────────


def test_parse_component_ref_no_ref():
    from dagster_component_cli.installer import parse_component_ref
    assert parse_component_ref("postgres_resource") == ("postgres_resource", None)


def test_parse_component_ref_with_tag():
    from dagster_component_cli.installer import parse_component_ref
    assert parse_component_ref("s3_parquet_io_manager@v1.2.0") == (
        "s3_parquet_io_manager",
        "v1.2.0",
    )


def test_parse_component_ref_with_sha():
    from dagster_component_cli.installer import parse_component_ref
    assert parse_component_ref("one_hot_encoding@a1b2c3d") == (
        "one_hot_encoding",
        "a1b2c3d",
    )


def test_parse_component_ref_strips_whitespace():
    from dagster_component_cli.installer import parse_component_ref
    assert parse_component_ref("  postgres_resource @ v1.2.0 ") == (
        "postgres_resource",
        "v1.2.0",
    )


def test_file_url_for_no_ref_returns_main():
    component = {
        "id": "x",
        "component_url": "https://raw.githubusercontent.com/eric/repo/main/path/component.py",
    }
    assert file_url_for(component, "schema.json") == (
        "https://raw.githubusercontent.com/eric/repo/main/path/schema.json"
    )


def test_file_url_for_with_ref_swaps_main():
    component = {
        "id": "x",
        "component_url": "https://raw.githubusercontent.com/eric/repo/main/path/component.py",
    }
    assert file_url_for(component, "schema.json", ref="v1.2.0") == (
        "https://raw.githubusercontent.com/eric/repo/v1.2.0/path/schema.json"
    )


def test_file_url_for_only_swaps_first_main():
    """Only the branch segment should be swapped, not literal 'main' in any subpath."""
    component = {
        "id": "x",
        "component_url": "https://raw.githubusercontent.com/eric/repo/main/main_pipeline/component.py",
    }
    out = file_url_for(component, "schema.json", ref="v1.2.0")
    assert out == "https://raw.githubusercontent.com/eric/repo/v1.2.0/main_pipeline/schema.json"


# ── schema subcommand ─────────────────────────────────────────────────────────


def test_cli_schema_pretty():
    runner = CliRunner()
    fake_schema = {
        "name": "Postgres Resource",
        "description": "Connect to PostgreSQL.",
        "attributes": {
            "host": {"type": "string", "required": True, "description": "Database host"},
            "port": {
                "type": "integer",
                "required": False,
                "default": 5432,
                "description": "Port number",
            },
        },
    }
    import json as _json
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.fetch_file"
    ) as mock_fetch:
        MockReg.return_value = _registry_with(SAMPLE_MANIFEST)
        mock_fetch.return_value = _json.dumps(fake_schema).encode("utf-8")
        result = runner.invoke(main, ["schema", "postgres_resource"])
    assert result.exit_code == 0
    assert "Postgres Resource" in result.output
    assert "host" in result.output
    assert "port" in result.output


def test_cli_schema_json_format():
    runner = CliRunner()
    fake_schema = {"name": "X", "attributes": {}}
    import json as _json
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.fetch_file"
    ) as mock_fetch:
        MockReg.return_value = _registry_with(SAMPLE_MANIFEST)
        mock_fetch.return_value = _json.dumps(fake_schema).encode("utf-8")
        result = runner.invoke(main, ["schema", "postgres_resource", "--format", "json"])
    assert result.exit_code == 0
    parsed = _json.loads(result.output)
    assert parsed["name"] == "X"


def test_cli_schema_not_found():
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg:
        MockReg.return_value = _registry_with(SAMPLE_MANIFEST)
        result = runner.invoke(main, ["schema", "does_not_exist"])
    assert result.exit_code == 1


# ── _inject_schema_comment ────────────────────────────────────────────────────


def test_inject_schema_comment_prepends(tmp_path: Path):
    from dagster_component_cli.cli import _inject_schema_comment
    yaml = tmp_path / "example.yaml"
    yaml.write_text("type: foo.Bar\nattributes:\n  x: 1\n")
    component = {
        "id": "x",
        "schema_url": "https://raw.githubusercontent.com/eric/repo/main/path/schema.json",
    }
    _inject_schema_comment(yaml, component)
    text = yaml.read_text()
    assert text.startswith("# yaml-language-server: $schema=")
    assert "main/path/schema.json" in text
    assert "type: foo.Bar" in text  # original preserved


def test_inject_schema_comment_with_ref(tmp_path: Path):
    from dagster_component_cli.cli import _inject_schema_comment
    yaml = tmp_path / "example.yaml"
    yaml.write_text("type: foo.Bar\n")
    component = {
        "id": "x",
        "schema_url": "https://raw.githubusercontent.com/eric/repo/main/path/schema.json",
    }
    _inject_schema_comment(yaml, component, ref="v1.2.0")
    assert "v1.2.0/path/schema.json" in yaml.read_text()


def test_inject_schema_comment_idempotent(tmp_path: Path):
    from dagster_component_cli.cli import _inject_schema_comment
    yaml = tmp_path / "example.yaml"
    yaml.write_text("type: foo.Bar\n")
    component = {
        "id": "x",
        "schema_url": "https://example.com/schema.json",
    }
    _inject_schema_comment(yaml, component)
    first = yaml.read_text()
    _inject_schema_comment(yaml, component)
    assert yaml.read_text() == first  # not double-injected


# ── --as-package flag ─────────────────────────────────────────────────────────


def test_cli_add_prompts_without_yes(tmp_path: Path):
    """Without --yes/--auto-install, `add` asks Continue? and honours 'n'."""
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.fetch_component_files"
    ) as mock_fetch, patch(
        "dagster_component_cli.cli.find_project_root"
    ) as mock_root:
        MockReg.return_value = _registry_with(SAMPLE_MANIFEST)
        mock_fetch.return_value = {"component.py": b"# stub\n"}
        mock_root.return_value = None
        result = runner.invoke(
            main, ["add", "postgres_resource", "--target-dir", str(tmp_path)], input="n\n"
        )
    assert result.exit_code == 1
    assert "Aborted" in result.output
    assert not (tmp_path / "component.py").exists()


def test_cli_add_yes_skips_prompt_without_stdin(tmp_path: Path):
    """--yes proceeds with no input at all (doesn't hang waiting on stdin) and
    doesn't force pip-install behavior the way --auto-install does."""
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.fetch_component_files"
    ) as mock_fetch, patch(
        "dagster_component_cli.cli.find_project_root"
    ) as mock_root:
        MockReg.return_value = _registry_with(SAMPLE_MANIFEST)
        mock_fetch.return_value = {"component.py": b"# stub\n"}
        mock_root.return_value = None
        result = runner.invoke(
            main,
            ["add", "postgres_resource", "--target-dir", str(tmp_path), "--yes", "--no-install"],
        )
    assert result.exit_code == 0, result.output
    assert (tmp_path / "component.py").exists()


def test_cli_add_as_package_writes_stub(tmp_path: Path):
    """--as-package should write a stub defs.yaml with the dotted type, no file copy."""
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.importlib"
    ) as mock_importlib, patch(
        "dagster_component_cli.cli.find_project_root"
    ) as mock_root:
        MockReg.return_value = _registry_with({
            "version": "1.0.0",
            "components": [
                {
                    "id": "postgres_resource",
                    "name": "PostgreSQL Resource",
                    "category": "resource",
                    "description": "Connect to PostgreSQL.",
                    "component_url": "https://raw.example.com/resources/postgres_resource/component.py",
                    "schema_url": "https://raw.example.com/resources/postgres_resource/schema.json",
                    "component_type": "dagster_component_templates.PostgresResourceComponent",
                }
            ],
        })
        # Pretend the package IS installed so we skip pip install
        mock_importlib.import_module.return_value = object()
        mock_root.return_value = tmp_path
        result = runner.invoke(
            main,
            ["add", "postgres_resource", "--as-package", "--auto-install"],
        )
    assert result.exit_code == 0, result.output
    stub = tmp_path / "components" / "resource" / "postgres_resource" / "defs.yaml"
    assert stub.exists()
    text = stub.read_text()
    # Type is rewritten to the published-package namespace
    assert "dagster_community_components.PostgresResourceComponent" in text
    # Schema header for autocomplete
    assert "yaml-language-server" in text
    # NO files were copied — only the stub yaml + marker should exist
    assert (stub.parent / ".dg-community.json").exists()
    assert not (stub.parent / "component.py").exists()
    assert not (stub.parent / "README.md").exists()


def test_cli_add_as_package_marker_records_mode(tmp_path: Path):
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.importlib"
    ) as mock_importlib, patch(
        "dagster_component_cli.cli.find_project_root"
    ) as mock_root:
        MockReg.return_value = _registry_with({
            "version": "1.0.0",
            "components": [
                {
                    "id": "postgres_resource",
                    "name": "PostgreSQL Resource",
                    "category": "resource",
                    "component_url": "https://raw.example.com/resources/postgres_resource/component.py",
                    "schema_url": "https://raw.example.com/resources/postgres_resource/schema.json",
                    "component_type": "dagster_component_templates.PostgresResourceComponent",
                }
            ],
        })
        mock_importlib.import_module.return_value = object()
        mock_root.return_value = tmp_path
        result = runner.invoke(
            main, ["add", "postgres_resource", "--as-package", "--auto-install"]
        )
    assert result.exit_code == 0
    marker = tmp_path / "components" / "resource" / "postgres_resource" / ".dg-community.json"
    import json as _json
    data = _json.loads(marker.read_text())
    assert data["mode"] == "as_package"
    assert data["component_type"].startswith("dagster_community_components.")


# ── renamed-component aliases ─────────────────────────────────────────────────

_RENAMED_MANIFEST = {
    "version": "1.0.0",
    "components": [
        {
            "id": "rest_api_ingestion",
            "name": "REST API Ingestion",
            "category": "ingestion",
            "description": "Fetch data from REST APIs.",
            "tags": ["ingestion"],
            "component_url": "https://raw.example.com/assets/ingestion/rest_api_ingestion/component.py",
        },
    ],
}


def test_registry_resolve_alias_renamed_id():
    r = _registry_with(_RENAMED_MANIFEST)
    assert r.get("rest_api_fetcher") is None
    assert r.resolve_alias("rest_api_fetcher") == "rest_api_ingestion"
    assert r.resolve_alias("rest_api_ingestion") == "rest_api_ingestion"
    assert r.resolve_alias("unknown_thing") == "unknown_thing"


def test_registry_resolve_alias_prefers_real_id():
    # If the old id exists in the manifest again, it wins over the alias.
    manifest = {"components": _RENAMED_MANIFEST["components"] + [{"id": "rest_api_fetcher"}]}
    r = _registry_with(manifest)
    assert r.resolve_alias("rest_api_fetcher") == "rest_api_fetcher"


def test_info_command_resolves_renamed_id():
    r = _registry_with(_RENAMED_MANIFEST)
    with patch("dagster_component_cli.cli.Registry", return_value=r):
        result = CliRunner().invoke(main, ["info", "rest_api_fetcher"])
    assert result.exit_code == 0, result.output
    assert "rest_api_ingestion" in result.output
    assert "renamed" in result.output
