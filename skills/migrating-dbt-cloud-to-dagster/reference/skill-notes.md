# Skill notes: provenance, credits, findings

## Built on dbt-cloud-migration-assistant

This skill starts from Eric Thomas's **[dbt-cloud-migration-assistant](https://github.com/eric-thomas-dagster/dbt-cloud-migration-assistant)**: a CLI that reads a dbt Cloud account over the Admin API and writes a Dagster project with dagster-dbt, plus `profiles.yml`. That project was read in full (2026-12) and nothing was pushed to it.

**Kept** (ideas reused and re-implemented here):

- Admin API v2 access with `Authorization: Token`, and a configurable base URL for multi-tenant, EMEA, AU and cell-based access URLs.
- Building `profiles.yml` from each environment's connection and credentials, with adapter breadth: Snowflake, BigQuery, Postgres, Redshift, Databricks, Spark, Athena, Trino/Starburst, Synapse/Fabric, SQL Server, Teradata and DuckDB. That includes the legacy connection shape (`connection_details.fields.<name>.value`) the assistant already handled.
- A local DuckDB output for trying the project without warehouse credentials (`--local-duckdb`).
- Cloning the project repository when no local checkout is given (`scripts/clone_dbt_projects.sh`).
- A deployment-aware target comment in profiles.yml, and environment variables in an env file.

**Improved** (what the assistant did, and what this skill does instead):

| Area | dbt-cloud-migration-assistant | This skill |
|---|---|---|
| Job selection | `tag:`/`path:` and graph operators fell back to "all assets"; only plain model names were matched | dbt's own selector (`dagster_dbt.utils.select_unique_ids`) against the parsed manifest: every selector method, graph operators, YAML selectors, excludes, indirect test selection; tests become check keys |
| Generated code | Custom generated job, schedule and sensor components in the project | Official `DbtProjectComponent` plus registry components (`asset_job`, `cron_schedule`, `event_automation`, `freshness_check`, `dbt_command_asset`) |
| Per-job flags | Not carried | `--full-refresh`, `--vars`, `--threads` and similar flags carried as run tags, applied by a small documented subclass |
| Environment variables | Not migrated | Project, environment and job scopes, secrets as names only, job overrides per run |
| Job triggers | Completion triggers as a hand-written run-status sensor | Registry `event_automation` with every status (success / error / cancelled), or eager automation |
| Source freshness, docs, CI and merge jobs, deferral, state selection | Ignored | Freshness checks; CI, merge and state-based jobs deferred with reasons; every gap in the report |
| Secrets | Placeholders in profiles.yml | `env_var()` with no default; the loader drops secret fields before anything reads them; tests check that planted values never appear |
| Report | None | MIGRATION.md per job, with every semantic difference, and a unit manifest with `status` |

## Prototype findings (2026-12-14; dagster 1.13.33, dagster-dbt 0.29.33, dbt-core 1.12.8, dbt-duckdb 1.12.0, registry 0.10.231)

- **A JSON list in a run tag gets mangled.** A run tag holding `'["--full-refresh"]'` reached `execute` re-serialized and failed `json.loads`. The `dbt_cloud/cli_args` tag is therefore a shell-style string parsed with `shlex`, and `dbt_cloud/env` is shell-style `NAME=value` pairs.
- **`select_unique_ids` keeps tests whose parent is excluded; dbt drops them.** With `dbt build --exclude tag:weekly`, dbt also excludes the `relationships` test from `orders` to the excluded `customers` model (indirect exclusion), but `dagster_dbt.utils.select_unique_ids` keeps it. On a fresh DuckDB the converted nightly job then failed: `customers` did not exist. `Resolver.unique_ids` now drops tests with an excluded parent, matching `dbt ls`. Found by running the converted jobs (gate 4). Since registry 0.10.234 the jobs that keep `dbt_selection` get this from the registry (gate 4 runs the nightly job on an empty database first); the workaround stays for jobs that list keys.
- **`enriched_dbt_project` was first dismissed, then made the fallback.** The first version said it "wraps its own dbt invocation". It doesn't: `EnrichedDbtProjectComponent` is a `dagster_dbt.DbtProjectComponent` subclass. A class check against `dagster_community_components.EnrichedDbtProjectComponent` showed a plain `Component`, because the package's top-level names are lazy stubs. Subclass it from `dagster_community_components.assets.dbt.enriched_dbt_project.component`. It is the fallback, not the default: the official component stays the base unless the manifest has exposures, metrics or semantic models. It has no Semantic Layer query support (metadata only). It does have `defer_config` for `--state` / `--defer`, so `DEFERRAL` is "changed", not "lost", once the manifest is published.
- **An `asset_job` runs every check of its assets.** Even with the test left out of `asset_check_keys`, the nightly job still ran it: `AssetJobComponent` selects `AssetSelection.assets(...)`, which brings all checks along. The report names these tests (`CHECKS_ADDED`), and the registry ask is wishlist row 9. The e2e test builds every asset once first, as production already has them, before running the jobs.
- **`path:` selectors depend on the working directory.** dbt's selector resolves `path:models/staging` relative to the current directory. Run from elsewhere, it returned nothing, without an error. `Resolver.unique_ids` changes into the project directory. On registry 0.10.234 the `dbt_selection` resolved in the Dagster process, outside the dbt project, so the converter kept resolved keys for a job with a `path:` / `file:` term (found by `test_dbt_selection_resolves_like_the_conversion`, which resolves every `dbt_selection` with the released wheel). Registry 0.10.235 (templates #271) evaluates them against the attached `DbtProject`'s directory, so those jobs keep their selection too; the test now attaches the `DbtProject` and runs from outside the dbt project.
- **protobuf vs grpcio-health-checking.** `grpcio-health-checking` 1.76+ ships gencode that fails at import against protobuf 6.33 (a `VersionError` when importing dagster). The dev extra pins `<1.76`.
- **dbt-core 1.7 and newer protobuf.** dbt-core 1.7.x failed with `MessageToDict() got an unexpected keyword argument 'including_default_value_fields'`. Tests use dbt-core 1.10+.
- **`dagster-dbt` finds `dbt` on PATH.** `DbtCliResource` looks for the `dbt` executable on `PATH`. A venv that is not activated fails at definitions load. `validate` puts the interpreter's scripts directory first on `PATH`.
- **DuckDB has a single writer.** Freshness checks are separate steps and run in parallel with `dbt build`. On a DuckDB file, a check can hit the file lock, or run before the seeds exist. `validate --execute` runs in-process on DuckDB targets. Warehouses are unaffected.
- **A freshness check on a source key loads.** `freshness_check` targeting `jaffle_raw/raw_orders` (a dbt source, not a materializable asset in the code location) loads, runs inside an `asset_job`, and evaluates. In the prototype, the warn check failed with WARN severity and the run still succeeded.
- **Different dbt pins break one project.** Two projects pinned to different dbt minors made the generated `pyproject.toml` unsatisfiable. The converter pins the newest minor and reports `DBT_VERSION_UNIFIED` on the others.

## Fixtures

- `tests/fixtures/admin_api/`: synthetic, written from the field names in dbt's public Admin API reference (v2 and v3). No real account data and no tokens.
- `tests/fixtures/jaffle_shop/`: [dbt-labs/jaffle_shop](https://github.com/dbt-labs/jaffle_shop) (Apache-2.0, LICENSE kept), with one source, two tags and a no-op macro added (listed in its README).
