"""Smoke tests for the CLI — run with `pytest`."""

import json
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
        "  pyarrow  \n", encoding="utf-8"
    )
    assert parse_requirements(tmp_path) == ["dagster", "pandas>=1.5.0", "pyarrow"]


def test_parse_requirements_missing_file(tmp_path: Path):
    assert parse_requirements(tmp_path) == []


# ── project ───────────────────────────────────────────────────────────────────


def test_find_project_root_via_pyproject(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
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
    assert "dagster-component" in (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")


def test_cli_init_skips_existing_without_force(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("existing content", encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(main, ["init", "--target-dir", str(tmp_path)])
    assert result.exit_code == 0
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "existing content"
    assert "exists" in result.output


def test_cli_init_overwrites_with_force(tmp_path: Path):
    (tmp_path / "CLAUDE.md").write_text("existing content", encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(main, ["init", "--target-dir", str(tmp_path), "--force"])
    assert result.exit_code == 0
    assert "existing content" not in (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert "Dagster" in (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")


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
    yaml.write_text("type: foo.Bar\nattributes:\n  x: 1\n", encoding="utf-8")
    component = {
        "id": "x",
        "schema_url": "https://raw.githubusercontent.com/eric/repo/main/path/schema.json",
    }
    _inject_schema_comment(yaml, component)
    text = yaml.read_text(encoding="utf-8")
    assert text.startswith("# yaml-language-server: $schema=")
    assert "main/path/schema.json" in text
    assert "type: foo.Bar" in text  # original preserved


def test_inject_schema_comment_with_ref(tmp_path: Path):
    from dagster_component_cli.cli import _inject_schema_comment
    yaml = tmp_path / "example.yaml"
    yaml.write_text("type: foo.Bar\n", encoding="utf-8")
    component = {
        "id": "x",
        "schema_url": "https://raw.githubusercontent.com/eric/repo/main/path/schema.json",
    }
    _inject_schema_comment(yaml, component, ref="v1.2.0")
    assert "v1.2.0/path/schema.json" in yaml.read_text(encoding="utf-8")


def test_inject_schema_comment_idempotent(tmp_path: Path):
    from dagster_component_cli.cli import _inject_schema_comment
    yaml = tmp_path / "example.yaml"
    yaml.write_text("type: foo.Bar\n", encoding="utf-8")
    component = {
        "id": "x",
        "schema_url": "https://example.com/schema.json",
    }
    _inject_schema_comment(yaml, component)
    first = yaml.read_text(encoding="utf-8")
    _inject_schema_comment(yaml, component)
    assert yaml.read_text(encoding="utf-8") == first  # not double-injected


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


_POSTGRES_AS_PACKAGE_MANIFEST = {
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
            "readme_url": "https://raw.example.com/resources/postgres_resource/README.md",
        }
    ],
}


def test_cli_add_as_package_writes_stub(tmp_path: Path):
    """--as-package should write a stub defs.yaml with the dotted type, no file copy."""
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.package_installed", return_value=True
    ), patch(
        "dagster_component_cli.cli.find_project_root"
    ) as mock_root, patch(
        "dagster_component_cli.cli.fetch_file"
    ) as mock_fetch_file:
        MockReg.return_value = _registry_with(_POSTGRES_AS_PACKAGE_MANIFEST)
        # package_installed is patched to True, so no install is attempted.
        mock_root.return_value = tmp_path
        # schema.json: asset_name IS required for this component, so the
        # legacy placeholder behavior still applies to it specifically.
        mock_fetch_file.return_value = json.dumps(
            {"attributes": {"asset_name": {"type": "string", "required": True}}}
        ).encode()
        result = runner.invoke(
            main,
            ["add", "postgres_resource", "--as-package", "--auto-install"],
        )
    assert result.exit_code == 0, result.output
    stub = tmp_path / "components" / "resource" / "postgres_resource" / "defs.yaml"
    assert stub.exists()
    text = stub.read_text(encoding="utf-8")
    # Type is rewritten to the published-package namespace
    assert "dagster_community_components.PostgresResourceComponent" in text
    # Schema header for autocomplete
    assert "yaml-language-server" in text
    # asset_name IS required per the (mocked) schema, so it's stubbed in.
    assert "asset_name: postgres_resource" in text
    # NO files were copied — only the stub yaml + marker should exist
    assert (stub.parent / ".dg-community.json").exists()
    assert not (stub.parent / "component.py").exists()
    assert not (stub.parent / "README.md").exists()


def test_cli_add_as_package_marker_records_mode(tmp_path: Path):
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.package_installed", return_value=True
    ), patch(
        "dagster_component_cli.cli.find_project_root"
    ) as mock_root, patch(
        "dagster_component_cli.cli.fetch_file"
    ) as mock_fetch_file:
        MockReg.return_value = _registry_with(_POSTGRES_AS_PACKAGE_MANIFEST)
        mock_root.return_value = tmp_path
        mock_fetch_file.return_value = json.dumps({"attributes": {}}).encode()
        result = runner.invoke(
            main, ["add", "postgres_resource", "--as-package", "--auto-install"]
        )
    assert result.exit_code == 0
    marker = tmp_path / "components" / "resource" / "postgres_resource" / ".dg-community.json"
    data = json.loads(marker.read_text(encoding="utf-8"))
    assert data["mode"] == "as_package"
    assert data["component_type"].startswith("dagster_community_components.")


def test_cli_add_as_package_omits_placeholder_when_not_required(tmp_path: Path):
    """Item 1: a component whose schema does NOT require asset_name (e.g. a
    check-only component where asset_name is mutually exclusive with another
    field) should not get a bogus `asset_name: <id>` placeholder."""
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.package_installed", return_value=True
    ), patch(
        "dagster_component_cli.cli.find_project_root"
    ) as mock_root, patch(
        "dagster_component_cli.cli.fetch_file"
    ) as mock_fetch_file:
        MockReg.return_value = _registry_with({
            "version": "1.0.0",
            "components": [
                {
                    "id": "data_contract",
                    "name": "Data Contract",
                    "category": "infrastructure",
                    "component_url": "https://raw.example.com/assets/infrastructure/data_contract/component.py",
                    "schema_url": "https://raw.example.com/assets/infrastructure/data_contract/schema.json",
                    "component_type": "dagster_community_components.DataContractComponent",
                }
            ],
        })
        mock_root.return_value = tmp_path
        mock_fetch_file.return_value = json.dumps(
            {
                "attributes": {
                    "contract": {"type": "object", "required": True},
                    "asset_name": {"type": "string", "required": False},
                    "target_asset_key": {"type": "string", "required": False},
                }
            }
        ).encode()
        result = runner.invoke(
            main, ["add", "data_contract", "--as-package", "--auto-install"]
        )
    assert result.exit_code == 0, result.output
    stub = tmp_path / "components" / "infrastructure" / "data_contract" / "defs.yaml"
    text = stub.read_text(encoding="utf-8")
    assert "asset_name" not in text
    # `contract` IS required per the mocked schema — called out instead of guessed.
    assert "contract" in text
    assert "type: dagster_community_components.DataContractComponent" in text


def test_cli_add_as_package_no_required_fields_omits_attributes_block(tmp_path: Path):
    """When nothing is required, don't emit an `attributes:` block at all —
    no placeholder is safer than a guessed one."""
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.package_installed", return_value=True
    ), patch(
        "dagster_component_cli.cli.find_project_root"
    ) as mock_root, patch(
        "dagster_component_cli.cli.fetch_file"
    ) as mock_fetch_file:
        MockReg.return_value = _registry_with(_POSTGRES_AS_PACKAGE_MANIFEST)
        mock_root.return_value = tmp_path
        mock_fetch_file.return_value = json.dumps({"attributes": {}}).encode()
        result = runner.invoke(
            main, ["add", "postgres_resource", "--as-package", "--auto-install"]
        )
    assert result.exit_code == 0, result.output
    stub = tmp_path / "components" / "resource" / "postgres_resource" / "defs.yaml"
    text = stub.read_text(encoding="utf-8")
    assert "attributes:" not in text
    assert "asset_name" not in text


def test_cli_add_as_package_no_stub_attributes_flag(tmp_path: Path):
    """--no-stub-attributes writes only the bare `type:` line, regardless of
    schema — and doesn't even bother fetching schema.json."""
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.package_installed", return_value=True
    ), patch(
        "dagster_component_cli.cli.find_project_root"
    ) as mock_root, patch(
        "dagster_component_cli.cli.fetch_file"
    ) as mock_fetch_file:
        MockReg.return_value = _registry_with(_POSTGRES_AS_PACKAGE_MANIFEST)
        mock_root.return_value = tmp_path
        result = runner.invoke(
            main,
            [
                "add", "postgres_resource", "--as-package", "--auto-install",
                "--no-stub-attributes",
            ],
        )
    assert result.exit_code == 0, result.output
    stub = tmp_path / "components" / "resource" / "postgres_resource" / "defs.yaml"
    text = stub.read_text(encoding="utf-8")
    assert "attributes:" not in text
    assert "asset_name" not in text
    assert "type: dagster_community_components.PostgresResourceComponent" in text
    mock_fetch_file.assert_not_called()


def test_cli_add_no_stub_attributes_warns_without_as_package(tmp_path: Path):
    """--no-stub-attributes without --as-package is a no-op (default installs
    copy the real example.yaml, there's no generated stub) — warn, don't crash."""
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
            [
                "add", "postgres_resource", "--target-dir", str(tmp_path),
                "--yes", "--no-install", "--no-stub-attributes",
            ],
        )
    assert result.exit_code == 0, result.output
    assert "only applies to --as-package" in result.output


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


# ── concurrency / races (item 2) ────────────────────────────────────────────
#
# A customer reported that running several `add` commands in parallel
# against one project intermittently left stale/placeholder content in
# place. Reproduced locally: running `add` for the SAME component id twice
# concurrently (no --force) let BOTH invocations pass the
# `.exists()`-then-`mkdir(exist_ok=True)` check before either had created the
# directory, so both silently wrote with no error from either side. These
# tests pin down the fix: the directory/file claim is now atomic, so the
# loser of the race gets a clear error instead of silently racing the winner.


def test_write_files_concurrent_same_target_one_wins_one_errors(tmp_path: Path):
    """Two threads racing `write_files` against the same not-yet-existing
    target_dir: exactly one should succeed and the other should get a clear
    InstallError, never a silent double-write."""
    import threading

    from dagster_component_cli.installer import InstallError, write_files

    target = tmp_path / "components" / "data_contract"
    results: list[object] = []

    def worker():
        try:
            write_files(target, {"component.py": b"# a\n"})
            results.append("ok")
        except InstallError as e:
            results.append(e)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    oks = [r for r in results if r == "ok"]
    errors = [r for r in results if isinstance(r, InstallError)]
    assert len(oks) == 1, f"expected exactly one winner, got {oks!r} / {results!r}"
    assert len(errors) == len(results) - 1
    assert (target / "component.py").read_text(encoding="utf-8") == "# a\n"


def test_write_files_force_allows_repeated_writes(tmp_path: Path):
    """--force still works for a legitimate, intentional re-install."""
    from dagster_component_cli.installer import write_files

    target = tmp_path / "components" / "data_contract"
    write_files(target, {"component.py": b"# v1\n"})
    write_files(target, {"component.py": b"# v2\n"}, force=True)
    assert (target / "component.py").read_text(encoding="utf-8") == "# v2\n"


def test_locked_serializes_concurrent_critical_sections(tmp_path: Path):
    """`_locked()` (used around the shared components/__init__.py
    read-modify-write) provides real mutual exclusion: one holder's
    enter/exit pair is never split by another holder's enter."""
    import threading
    import time

    from dagster_component_cli.cli import _locked

    lock_path = tmp_path / "x.lock"
    log: list[str] = []

    def worker(name: str) -> None:
        with _locked(lock_path):
            log.append(f"{name}-enter")
            time.sleep(0.05)
            log.append(f"{name}-exit")

    t1 = threading.Thread(target=worker, args=("A",))
    t2 = threading.Thread(target=worker, args=("B",))
    t1.start()
    time.sleep(0.01)
    t2.start()
    t1.join()
    t2.join()

    assert len(log) == 4
    first, second = log[0].split("-")[0], log[1].split("-")[0]
    assert log[0].endswith("enter") and log[1].endswith("exit")
    assert first == second, f"lock didn't serialize: {log!r}"


def test_sync_components_init_locked_wraps_the_scan_and_rewrite(tmp_path: Path):
    """`_sync_components_init` (what `add` actually calls) must go through
    `_locked()` around its scan-then-rewrite of components/__init__.py —
    that's what serializes two concurrent `add`s for different components so
    neither's entry gets dropped by the other's stale rewrite. Verified by
    patching `_locked` and asserting it was entered with the right path."""
    from dagster_component_cli import cli as cli_module

    components_dir = tmp_path / "components"
    components_dir.mkdir()
    sub = components_dir / "comp_a"
    sub.mkdir()
    (sub / "component.py").write_text(
        "import dagster as dg\n\n\nclass CompAComponent(dg.Component):\n    pass\n", encoding="utf-8"
    )

    calls: list[Path] = []
    real_locked = cli_module._locked

    def spy_locked(path: Path):
        calls.append(path)
        return real_locked(path)

    with patch.object(cli_module, "_locked", side_effect=spy_locked):
        n = cli_module._sync_components_init(components_dir)

    assert n == 1
    assert calls == [components_dir / ".dg-community-init.lock"]
    assert "CompAComponent" in (components_dir / "__init__.py").read_text(encoding="utf-8")


# ── --as-package checks the PROJECT's environment ─────────────────────────────


def _make_project_with_venv(root: Path, *, with_package: bool) -> Path:
    """A create-dagster-like project whose real `.venv` may hold the package.

    The CLI's own interpreter does NOT have `dagster_community_components`, so
    this reproduces `uvx dagster-component add ... --as-package` run inside a
    project after `uv add dagster-community-components`.
    """
    import subprocess
    import sys

    (root / "pyproject.toml").write_text('[project]\nname = "myproj"\n', encoding="utf-8")
    venv = root / ".venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True
    )
    if with_package:
        py = next(
            p for p in (venv / "Scripts" / "python.exe", venv / "bin" / "python")
            if p.exists()
        )
        purelib = subprocess.run(
            [str(py), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
            check=True, capture_output=True, text=True, encoding="utf-8",
        ).stdout.strip()
        pkg = Path(purelib) / "dagster_community_components"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
    return venv


def test_project_python_prefers_project_venv(tmp_path: Path, monkeypatch):
    from dagster_component_cli.installer import project_python

    venv = _make_project_with_venv(tmp_path, with_package=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    # Not .resolve() on the interpreter: on Linux it's a symlink out of the venv.
    assert Path(project_python(tmp_path)).parent.parent.resolve() == venv.resolve()


def test_cli_add_as_package_sees_package_in_project_venv(tmp_path: Path, monkeypatch):
    """Regression (2026-12-22 benchmark): the package installed in the
    project's .venv must count as installed, with no prompt and no install."""
    import importlib.util

    assert importlib.util.find_spec("dagster_community_components") is None
    _make_project_with_venv(tmp_path, with_package=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.fetch_file"
    ) as mock_fetch_file, patch(
        "dagster_component_cli.cli.install_requirements"
    ) as mock_install:
        MockReg.return_value = _registry_with(_POSTGRES_AS_PACKAGE_MANIFEST)
        mock_fetch_file.return_value = json.dumps({"attributes": {}}).encode()
        result = runner.invoke(main, ["add", "postgres_resource", "--as-package"])
    assert result.exit_code == 0, result.output
    assert "not installed" not in result.output
    mock_install.assert_not_called()
    assert (tmp_path / "components" / "resource" / "postgres_resource" / "defs.yaml").exists()


def test_cli_add_as_package_never_prompts_without_tty(tmp_path: Path, monkeypatch):
    """Package missing and stdin not a terminal: no prompt, no install; the
    stub is still written and the install command is printed."""
    _make_project_with_venv(tmp_path, with_package=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    runner = CliRunner()
    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.fetch_file"
    ) as mock_fetch_file, patch(
        "dagster_component_cli.cli.install_requirements"
    ) as mock_install, patch(
        "dagster_component_cli.cli.click.confirm"
    ) as mock_confirm:
        MockReg.return_value = _registry_with(_POSTGRES_AS_PACKAGE_MANIFEST)
        mock_fetch_file.return_value = json.dumps({"attributes": {}}).encode()
        result = runner.invoke(main, ["add", "postgres_resource", "--as-package"])
    assert result.exit_code == 0, result.output
    mock_confirm.assert_not_called()
    mock_install.assert_not_called()
    assert "uv add dagster-community-components" in result.output
    assert (tmp_path / "components" / "resource" / "postgres_resource" / "defs.yaml").exists()


def test_stdin_is_interactive_false_for_null_device():
    """`< /dev/null` (NUL on Windows, which claims isatty()) is not interactive."""
    import os
    import subprocess
    import sys

    code = (
        "import sys; from dagster_component_cli.cli import _stdin_is_interactive; "
        "sys.exit(1 if _stdin_is_interactive() else 0)"
    )
    with open(os.devnull, encoding="utf-8") as devnull:
        proc = subprocess.run([sys.executable, "-c", code], stdin=devnull, check=False)
    assert proc.returncode == 0


def test_output_glyphs_do_not_crash_on_cp1252_pipe(tmp_path: Path):
    """Windows default for piped output is cp1252, which can't encode ✓.
    The CLI must still exit 0 and emit the glyph (as UTF-8)."""
    import os
    import subprocess
    import sys

    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    env.pop("PYTHONUTF8", None)
    code = (
        "import sys; from dagster_component_cli.cli import console, err; "
        "console.print('[green]\\u2713[/green] ok'); err.print('\\u26a0 warn')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, check=False
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert "✓ ok" in proc.stdout.decode("utf-8")


# ── add --from-plan ────────────────────────────────────────────────────────────

_PLAN_MANIFEST = {
    "version": "1.0.0",
    "components": [
        {
            "id": "polars_pipeline",
            "name": "Polars Pipeline",
            "category": "transformation",
            "component_type": "dagster_community_components.PolarsPipelineComponent",
            "component_url": "https://raw.example.com/assets/polars_pipeline/component.py",
            "schema_url": "https://raw.example.com/assets/polars_pipeline/schema.json",
            "dependencies": {"pip": ["dagster", "polars"]},
        },
        {
            "id": "cron_schedule",
            "name": "CronSchedule",
            "category": "infrastructure",
            "component_type": "dagster_community_components.CronScheduleComponent",
            "component_url": "https://raw.example.com/schedules/cron_schedule/component.py",
            "dependencies": {"pip": ["polars", "croniter>=1.0"]},
        },
    ],
}


def _write_plan(tmp_path: Path, components: list[dict]) -> Path:
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"components": components}), encoding="utf-8")
    return plan


def _run_plan(tmp_path: Path, args: list[str], *, missing=None, installed=True):
    """Invoke `add --from-plan` with the registry, project and env stubbed out.

    Returns (result, install_calls)."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "proj"\n', encoding="utf-8")
    runner = CliRunner()
    calls: list = []

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return _Proc()

    with patch("dagster_component_cli.cli.Registry") as MockReg, patch(
        "dagster_component_cli.cli.find_project_root", return_value=tmp_path
    ), patch(
        "dagster_component_cli.cli.package_installed", return_value=installed
    ), patch(
        "dagster_component_cli.cli.project_python", return_value="python"
    ), patch(
        "dagster_component_cli.cli._missing_requirements",
        side_effect=(lambda reqs, py: list(reqs)) if missing is None else (lambda reqs, py: missing),
    ), patch(
        "dagster_component_cli.cli.shutil.which", return_value="/usr/bin/uv"
    ), patch("dagster_component_cli.cli.subprocess.run", side_effect=fake_run):
        MockReg.return_value = _registry_with(_PLAN_MANIFEST)
        result = runner.invoke(main, args)
    return result, calls


def test_add_from_plan_writes_final_defs_and_installs_once(tmp_path: Path):
    plan = _write_plan(tmp_path, [
        {
            "id": "polars_pipeline",
            "target_dir": "src/proj/defs/revenue_by_region",
            "attributes": {
                "asset_name_prefix": "revenue_by_region",
                "source": {"kind": "upstream_asset", "upstream_asset_key": "sales"},
                "steps": [{"group_by": ["region"], "agg": {"revenue": "sum"}}],
                "write_csv": True,
                "note": "Revenue: by region",
            },
        },
        {
            "id": "cron_schedule",
            "target_dir": "src/proj/defs/morning_schedule",
            "attributes": {"cron_schedule": "0 7 * * *", "asset_selection": ["revenue_by_region"]},
        },
    ])
    result, calls = _run_plan(
        tmp_path, ["add", "--from-plan", str(plan), "--auto-install", "--manager", "uv", "--json"]
    )
    assert result.exit_code == 0, result.output

    rev = tmp_path / "src/proj/defs/revenue_by_region/defs.yaml"
    sched = tmp_path / "src/proj/defs/morning_schedule/defs.yaml"
    assert rev.exists() and sched.exists()
    text = rev.read_text(encoding="utf-8")
    assert "type: dagster_community_components.PolarsPipelineComponent" in text
    assert "TODO" not in text  # final config, no stub placeholder
    assert (tmp_path / "src/proj/defs/revenue_by_region/.dg-community.json").exists()
    # Nothing at the component-id folder (no stub that a load could trip over)
    assert not (tmp_path / "src/proj/defs/polars_pipeline").exists()

    yaml = __import__("pytest").importorskip("yaml")
    parsed = yaml.safe_load(text)
    assert parsed["attributes"] == {
        "asset_name_prefix": "revenue_by_region",
        "source": {"kind": "upstream_asset", "upstream_asset_key": "sales"},
        "steps": [{"group_by": ["region"], "agg": {"revenue": "sum"}}],
        "write_csv": True,
        "note": "Revenue: by region",
    }
    assert yaml.safe_load(sched.read_text(encoding="utf-8"))["attributes"]["cron_schedule"] == "0 7 * * *"

    # ONE install call for the union of requirements, recorded with `uv add`.
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd[:2] == ["uv", "add"]
    assert cmd[2:] == ["dagster", "polars", "croniter>=1.0"]
    assert kwargs["cwd"] == str(tmp_path)

    summary = json.loads(result.stdout[result.stdout.index("{"):])
    assert summary["ok"] is True
    assert [c["id"] for c in summary["components"]] == ["polars_pipeline", "cron_schedule"]
    assert summary["install"]["ran"] is True


def test_add_from_plan_skips_install_when_satisfied(tmp_path: Path):
    plan = _write_plan(tmp_path, [{"id": "cron_schedule", "target_dir": "d/s", "attributes": {}}])
    result, calls = _run_plan(tmp_path, ["add", "--from-plan", str(plan), "--auto-install"], missing=[])
    assert result.exit_code == 0, result.output
    assert calls == []
    text = (tmp_path / "d/s/defs.yaml").read_text(encoding="utf-8")
    assert "attributes" not in text


def test_add_from_plan_adds_umbrella_package_when_missing(tmp_path: Path):
    plan = _write_plan(tmp_path, [{"id": "cron_schedule", "target_dir": "d/s"}])
    result, calls = _run_plan(
        tmp_path, ["add", "--from-plan", str(plan), "--auto-install", "--manager", "uv"], installed=False
    )
    assert result.exit_code == 0, result.output
    assert calls[0][0][2] == "dagster-community-components"


def test_add_from_plan_unknown_id_writes_nothing(tmp_path: Path):
    plan = _write_plan(tmp_path, [
        {"id": "cron_schedule", "target_dir": "d/s"},
        {"id": "nope_component", "target_dir": "d/n"},
    ])
    result, calls = _run_plan(tmp_path, ["add", "--from-plan", str(plan), "--auto-install"])
    assert result.exit_code == 1
    assert "nope_component" in result.output
    assert not (tmp_path / "d").exists()
    assert calls == []


def test_add_from_plan_refuses_existing_without_force(tmp_path: Path):
    (tmp_path / "d/s").mkdir(parents=True)
    (tmp_path / "d/s/defs.yaml").write_text("type: x\n", encoding="utf-8")
    plan = _write_plan(tmp_path, [{"id": "cron_schedule", "target_dir": "d/s"}])
    result, _ = _run_plan(tmp_path, ["add", "--from-plan", str(plan), "--auto-install"])
    assert result.exit_code == 1
    assert (tmp_path / "d/s/defs.yaml").read_text(encoding="utf-8") == "type: x\n"
    result, _ = _run_plan(tmp_path, ["add", "--from-plan", str(plan), "--auto-install", "--force"])
    assert result.exit_code == 0, result.output
    assert "CronScheduleComponent" in (tmp_path / "d/s/defs.yaml").read_text(encoding="utf-8")


def test_add_from_plan_same_component_twice(tmp_path: Path):
    plan = _write_plan(tmp_path, [
        {"id": "cron_schedule", "target_dir": "d/a", "attributes": {"cron_schedule": "0 7 * * *"}},
        {"id": "cron_schedule", "target_dir": "d/b", "attributes": {"cron_schedule": "0 8 * * *"}},
    ])
    result, _ = _run_plan(tmp_path, ["add", "--from-plan", str(plan), "--auto-install", "--no-install"])
    assert result.exit_code == 0, result.output
    assert '"0 8 * * *"' in (tmp_path / "d/b/defs.yaml").read_text(encoding="utf-8")


def test_add_from_plan_type_override(tmp_path: Path):
    plan = _write_plan(tmp_path, [
        {"id": "cron_schedule", "target_dir": "d/s", "type": "dagster_community_components.RealName"},
    ])
    result, _ = _run_plan(tmp_path, ["add", "--from-plan", str(plan), "--auto-install"])
    assert result.exit_code == 0, result.output
    assert "type: dagster_community_components.RealName" in (tmp_path / "d/s/defs.yaml").read_text(encoding="utf-8")


def test_add_requires_id_or_plan(tmp_path: Path):
    result = CliRunner().invoke(main, ["add"])
    assert result.exit_code != 0
    assert "COMPONENT_ID" in result.output


def test_add_help_lists_from_plan():
    """Designer feature-detects batch support from this help text."""
    result = CliRunner().invoke(main, ["add", "--help"])
    assert "--from-plan" in result.output


def test_yaml_lines_round_trip():
    yaml = __import__("pytest").importorskip("yaml")
    from dagster_component_cli.cli import _yaml_lines

    data = {
        "a": "plain", "b": "needs: quoting", "c": "yes", "d": None, "e": 3, "f": 1.5,
        "g": [1, "x", {"k": "v", "n": [True, False]}], "h": {}, "i": [], "j": "multi\nline",
        "k": [[1, 2], []], "l": "", "m": "0 7 * * *", "n": "123", "o": "üñí",
    }
    assert yaml.safe_load("\n".join(_yaml_lines(data))) == data


def test_search_leaves_out_replaced_components():
    """A replaced component isn't suggested any more, but its exact id still finds it (for existing projects)."""
    old = {"id": "s3_copy_object_asset", "name": "S3 Copy", "description": "copy s3 files", "category": "infrastructure",
           "deprecated": True, "superseded_by": "object_store_copy_asset"}
    new = {"id": "object_store_copy_asset", "name": "Copy Files", "description": "copy s3 files", "category": "infrastructure"}
    r = _registry_with({"components": [old, new]})
    assert [m["id"] for m in r.search("copy s3")] == ["object_store_copy_asset"]
    assert [m["id"] for m in r.search("")] == ["object_store_copy_asset"]
    assert [m["id"] for m in r.search("s3_copy_object_asset")] == ["s3_copy_object_asset"]
