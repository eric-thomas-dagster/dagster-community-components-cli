---
name: migrating-dbt-cloud-to-dagster
description: Guide for moving a dbt Cloud account to dbt Core orchestrated by Dagster (the dbt project and its SQL stay as they are; dbt Core runs them, Dagster schedules and chains them). Converts dbt Cloud jobs, schedules, job-completion triggers, environments, environment variables and source freshness from Admin API JSON, Terraform (`dbtcloud_*`) or dbt-jobs-as-code YAML into a Dagster project built on dagster-dbt's DbtProjectComponent and registry components, with a profiles.yml for dbt Core and a per-job report of every semantic difference. Use when the user mentions migrating off dbt Cloud, replacing dbt Cloud jobs with Dagster, running their dbt project with dbt Core under Dagster, or asks what a dbt Cloud feature becomes in Dagster. Load dagster-expert alongside it for Dagster and dagster-dbt specifics.
---

# dbt Cloud to dbt Core orchestrated by Dagster

**This is a move from dbt Cloud to dbt Core, orchestrated by Dagster. It is not a rewrite into native Dagster.** The dbt project (models, macros, tests, seeds, snapshots, packages) is copied unchanged and dbt Core runs it. Dagster replaces what dbt Cloud did *around* the project: running jobs, schedules, job-to-job triggers, environments and credentials, environment variables, source freshness checks and run history. In Dagster each dbt model, seed and snapshot becomes an asset and each dbt test an asset check, through the official `dagster_dbt.DbtProjectComponent`. Never translate dbt SQL into Python or into other components.

## Install first

```
uv sync --extra dev        # in this skill's directory: click, PyYAML, dagster, dagster-dbt, dbt-core, plus dg, Eric's component library (0.10.328+), dbt-loom, dbt-duckdb for tests
```

| Feature | Needs |
|---|---|
| `inventory`, `convert`, `report`, `status` | the base install: dagster-dbt and dbt-core resolve each job's dbt selection with dbt's own selector against the project's manifest |
| `fetch` | `DBT_CLOUD_API_TOKEN` (a read-only service token: Account Viewer + Job Viewer) and the account's access URL |
| dbt projects that refer to each other (dbt Mesh) | the `mesh` extra (`dbt-loom`) |
| `validate` | the `dev` extra (`dg`, `dagster-community-components`); `--execute` also needs the generated project installed in the same environment and a DuckDB target |
| running the generated project | its own `pyproject.toml` (dbt-core and the adapter pinned to the dbt Cloud environment's version) and the credential env var NAMES listed in `.env.example` |

Tests: `uv run --extra dev pytest -q`. The end-to-end tests (`-m e2e`, a few minutes) convert the Admin API fixtures, run `dg check defs`, and materialize jaffle_shop on DuckDB through the converted jobs. On component library 0.10.328, dagster 1.13.35, dagster-dbt 0.29.35, dbt-core 1.10.23, dbt-duckdb 1.10.1 and dbt-loom 0.9.6: all tests pass on Linux in about 12 minutes. If importing dagster fails with a protobuf `VersionError` from `grpc_health`, pin `grpcio-health-checking<1.76` (the dev extra does).

## Hard rules

1. **dbt Core runs the project; nothing in it is rewritten.** The converter copies the dbt project into the package as is. If a job only works because of something dbt Cloud added (deferral, `DBT_CLOUD_*` variables, the Semantic Layer), the report says so. Do not patch the SQL to hide it.
2. **No secrets anywhere.** Credentials appear only as env var NAMES (`{{ env_var('DBT_PRODUCTION_PASSWORD') }}` in profiles.yml, blank lines in `.env.example`). The loader drops password, token and private key fields and masked values before anything reads them. Secret dbt Cloud variables (`DBT_ENV_SECRET_*`, and credential-looking names stored in clear text) keep their name only. Never paste a token into a command line or a file; `fetch` reads `DBT_CLOUD_API_TOKEN` from the environment.
3. **No silent omissions.** Every project and job in the export gets a disposition (converted, deferred with a reason, or skipped because it is deleted) and a list of differences. Every unit in `migration_manifest.json` ends `complete` or `deferred (reason)`; `status summary` exits nonzero otherwise. Run it before you say you are done.
4. **State every difference.** Each job's section in MIGRATION.md lists every way the Dagster job behaves differently from the dbt Cloud job, marked *equivalent*, *behaves differently* or *no Dagster equivalent*. CI jobs, deferral and state selection, the Semantic Layer, dbt Explorer, the IDE and docs hosting have no direct equivalent, and the report says so plainly.
5. **Official and registry components first.** dbt work goes through `DbtProjectComponent` (via a documented subclass that only adds per-job flags and environment values). Jobs, schedules, triggers and freshness use registry components (`asset_job`, `cron_schedule`, `event_automation`, `freshness_check`, `sql_url_resource`, `dbt_command_asset`, `automation_condition_applicator`). Before you claim a gap, run `dagster-component search "<words>" --json`. Record a real gap in `reference/component-wishlist-open.md`; don't hand-write a component for it.
6. **Everything starts STOPPED.** Schedules and sensors are created with `default_status: STOPPED`. They are turned on at cutover, job by job, once the matching dbt Cloud job is off. Never run both at once against the same warehouse.
7. **Never run against production without approval.** `validate --execute` refuses any target that is not DuckDB unless `--allow-target <name>` is given, and that needs the owner's explicit approval. Validate on the `local_duckdb` output (`convert --local-duckdb`) or a scratch schema.
8. **Fix classes, not instances.** If the same conversion is wrong for many jobs, fix the converter and convert again. Never hand-edit the generated job YAML one job at a time (`validate` gate 3 compares a job that lists keys with its selection anyway).

## Workflow

### Phase 0: Get the export

With API access (read-only service token; the user sets the variable, you never see the value):

```
export DBT_CLOUD_API_TOKEN=...     # the user does this
dbt-cloud-to-dagster fetch --account-id 12345 --base-url https://cloud.getdbt.com --out export/
```

Use the account's own access URL (Account settings → Access URLs) for cell-based or single-tenant accounts and for EMEA/AU. `--manifest-from-job PROJECT_ID=JOB_ID` also saves the latest `manifest.json` of a job, for projects whose repository you cannot clone. Without API access, ask for the JSON bodies of the endpoints listed in `docs/migration-intake.md` and lay them out the same way (`tests/fixtures/admin_api/` is an example).

**Jobs kept as code.** If the account is managed with Terraform or dbt-jobs-as-code, pass that folder or file in place of `export/`: a folder with `dbtcloud_*` resources (local modules, `count`, `for_each` and dynamic blocks are followed; add `--tf-vars FILE`), the JSON of `terraform show -json`, or the YAML (`--vars-yml FILE`). Sensitive variables are never read. These files have no ids, so jobs and projects are named by address, and `--dbt-project` takes the project's name (`--dbt-project sales=../sales`). Whatever the files leave open is listed under Questions in MIGRATION.md: ask the user, don't guess.

You also need **the dbt project repository** of each dbt Cloud project, checked out at the branch the production environment deploys (`custom_branch`, else the default branch). The converter parses it (`dbt parse`, no warehouse connection) to resolve job selections, and copies it into the generated package.

### Phase 1: Inventory (read-only)

```
dbt-cloud-to-dagster inventory export/ --dbt-project 101=../analytics-dbt
```

This writes nothing. Per job it prints the kind (scheduled, triggered, manual, ci, merge, deleted), the disposition, and how many assets and checks it selects. Classes: MECH (the conversion is expected to be correct), JUDG (a person must confirm a stated difference), NONE (not converted, with a reason).

### Phase 2: Convert

```
dbt-cloud-to-dagster convert export/ --out-dir migrated/ --dbt-project 101=../analytics-dbt [--local-duckdb] [--chaining sensor|eager]
```

- One Dagster project for the whole account. Each dbt Cloud project gets `defs/<project>/dbt/defs.yaml` (the component), `dbt_profiles/<project>/profiles.yml` and a copy of the dbt project under `dbt_projects/<project>/`.
- Each converted job gets `defs/<project>/jobs/<job>_<id>/defs.yaml`. That file holds an `asset_job` that keeps the job's dbt selection (`dbt_selection`, evaluated by dbt's selector when definitions load) when one selection gives exactly what its steps selected, and otherwise lists the assets and checks resolved at conversion time (`SELECTION_RESOLVED` says why), a `cron_schedule` (UTC, STOPPED) if it ran on a schedule, an `event_automation` run-status sensor (STOPPED) for each job-completion trigger, and a `dbt_command_asset` for each `run-operation` step. Per-job flags (`--full-refresh`, `--vars`, `--threads`) and job-level environment overrides become run tags (`dbt_cloud/cli_args`, `dbt_cloud/env`), which `DbtCloudProjectComponent` applies at run time.
- The project's component is `DbtCloudProjectComponent`, on the official `dagster_dbt.DbtProjectComponent`: the default. A project whose manifest has exposures, metrics or semantic models gets a fallback base instead: `DbtCloudEnrichedProjectComponent`, the same job-tag handling on the registry's `EnrichedDbtProjectComponent` (itself a `DbtProjectComponent` subclass), written to `components/dbt_cloud_enriched_project.py` only when some project needs it. The converter turns on only the options that content needs: exposures as assets downstream of their models, metric and semantic-model definitions as asset metadata. Source freshness is not a reason to fall back (`freshness_check` covers it). The enriched component also has options you can turn on by hand: `dbt_docs_url`, `derive_freshness_policies`, `emit_contract_checks` and `defer_config` (`--state` / `--defer`).
- "Run source freshness" and `dbt source freshness` steps become `freshness_check` asset checks on the source assets (`defs/<project>/freshness/`). Each runs `dbt source freshness --select source:<source>` with the project's profiles.yml (`evaluation: dbt`), so `loaded_at_query`, filters and both thresholds are dbt's own and no second credential is needed.
- **Projects that refer to each other's models** (dbt Mesh): pass every project's `--dbt-project`. They are parsed in order with dbt-loom, and the reading project gets `upstream_projects`. For a project you cannot get, pass its manifest: `--upstream-manifest NAME=PATH`. Without either, that project is deferred (`MESH_UNRESOLVED`).
- When two projects have a model of the same name, or one reads another, asset keys are `<dbt project>/<model>` in every project.
- `--environment PID=EID` converts for a non-production deployment environment. By default the converter uses the production environment, and jobs in other environments are deferred with instructions: the same code runs as another Dagster deployment, with `DBT_TARGET` picking that environment's output.
- `--chaining eager` turns a success-only job-completion trigger into an asset automation rule instead of a sensor. The report states what changes: the downstream job runs when the upstream assets update, not once per upstream run, and the job's tags are not applied.
- Outputs: `MIGRATION.md`, `migration_report.json`, `migration_manifest.json`, `.env.example`, and, if the account has CI jobs, `ci/dbt-slim-ci.yml`.

### Phase 3: Validate

```
cd migrated && uv sync          # or install into the same venv
DBT_TARGET=local_duckdb dbt-cloud-to-dagster validate .            # gates 1-3
DBT_TARGET=local_duckdb DBT_DUCKDB_PATH=dev.duckdb dbt-cloud-to-dagster validate . --execute
```

The gates:

1. **Files.** Every YAML parses, and profiles.yml holds no literal credential.
2. **Definitions.** `dg check defs` passes. It is run with placeholder credentials, which is enough for `dbt parse`.
3. **Selection drift.** For each job that lists keys (`SELECTION_RESOLVED`), the dbt selection is evaluated again against the dbt project as it is now and must still give the job's asset list, so a newly added model gets noticed. When it fails, convert again. Jobs written with `dbt_selection` are skipped: the registry evaluates their selection whenever definitions load.
4. **Execution** (`--execute` only). Every converted job runs with `dg launch --job`. The gate refuses to run on a non-DuckDB target unless `--allow-target` is given.

**Which target a check uses.** `dg check defs` and `dg launch` read `DBT_TARGET`, else the primary environment's output. When you validate locally, always set `DBT_TARGET=local_duckdb`. Linked projects must share one absolute `DBT_DUCKDB_PATH`; run the upstream project's job first.

**When DuckDB cannot run the SQL.** A project written for one warehouse often uses functions DuckDB lacks (`dateadd`, `qualify` helpers, stages). Then gate 4 fails on those models only. Do not rewrite the models: say which jobs were checked to gate 3 only, and ask for a scratch schema in the real warehouse to run the rest (rule 7).

Then compare results with dbt Cloud: row counts of the job's models in the scratch target against the last dbt Cloud run. Record the evidence with `status advance`.

### Phase 4: Cutover, per job

Follow the cutover section of MIGRATION.md:

1. Validate.
2. Turn the dbt Cloud job's schedule or trigger off. Only a person does this, in dbt Cloud.
3. Start the Dagster schedule or sensor.
4. Watch the first run.

Rollback is the reverse. Merge jobs are replaced by the deploy pipeline, with an optional `on_deploy_if_code_changed` applicator rule. CI jobs are replaced by your git provider's CI running dbt Core (the generated template).

### Progress and status

Every command prints `MIGRATION_STATUS {...}` lines on stderr, and writes a status file when `MIGRATION_STATUS_FILE` is set; the format is shared with the other migration skills in `migration_status.py`. Unit commands:

```
dbt-cloud-to-dagster status summary migrated/migration_manifest.json      # nonzero while any unit is open
dbt-cloud-to-dagster status advance migrated/migration_manifest.json job:2001 --evidence "run 7f3c: 7 assets, 19 checks passed; row counts match dbt Cloud run 9912"
dbt-cloud-to-dagster status defer   migrated/migration_manifest.json job:2005 --reason "CI moves to GitHub Actions (ci/dbt-slim-ci.yml), owned by the platform team"
```

## What maps to what

`reference/mapping.md` has the full table, and `reference/semantic-differences.md` explains every difference code in the report. In short:

| dbt Cloud | Dagster + dbt Core |
|---|---|
| Project + repository | the dbt project copied into the package; `DbtCloudProjectComponent` (subclass of `DbtProjectComponent`), or `DbtCloudEnrichedProjectComponent` (registry `EnrichedDbtProjectComponent`) as the fallback for projects with exposures, metrics or semantic models |
| Deployment environment (connection + credentials + dbt version) | one `profiles.yml` output per environment (named by its target name), selected with `DBT_TARGET`; `dbt-core~=X.Y` and the adapter pinned |
| Environment variables (project / environment / job scopes) | the effective value of the primary environment in the deployment's environment (`.env.example`); job overrides go in the `dbt_cloud/env` run tag; secrets are names only |
| Job steps (`dbt build/run/test/seed/snapshot --select ...`) | one `asset_job` with `dbt_selection` (dbt's selector at load), or the nodes it resolved at conversion when the steps are not one selection; run as one `dbt build` |
| Job flags (`--full-refresh`, `--vars`, threads) | `dbt_cloud/cli_args` run tag |
| `run-operation` step | `dbt_command_asset` in the same job |
| Schedule (cron, UTC) | `cron_schedule`, UTC, STOPPED |
| Job completion trigger | `event_automation` run-status sensor (or an eager applicator rule) |
| Run source freshness / `dbt source freshness` | `freshness_check` asset checks on the source assets (`evaluation: dbt`) |
| Timeout | `dagster/max_runtime` run tag |
| CI job, merge job, deferral, state selection, Semantic Layer, Explorer, IDE, docs | no direct equivalent: deferred with a reason, see the report |

## Files

- `src/dbt_cloud_to_dagster/`:
  - `loader.py`: reads and scrubs the export.
  - `asfiles.py`, `hcl.py`: read Terraform and dbt-jobs-as-code files into the same shape.
  - `steps.py`: parses dbt commands.
  - `selection.py`: dbt's selector, dagster-dbt's keys.
  - `profiles.py`: builds profiles.yml.
  - `convert.py`: plans the conversion and writes the project.
  - `report.py`: MIGRATION.md, the manifest and `.env.example`.
  - `validate.py`, `api.py`, `cli.py`.
  - `templates/dbt_cloud_project.py`: the component subclass copied into each project.
- `reference/`:
  - `mapping.md`, `semantic-differences.md`.
  - `component-coverage.md`: which registry or official component covers each construct.
  - `component-wishlist-open.md`: gaps, as asks for the registry.
  - `skill-notes.md`: provenance, credits and findings.
- `docs/migration-intake.md`: what to ask the customer for.
- `tests/`: Admin API fixtures written from dbt's public API docs (no real account data), and jaffle_shop (Apache-2.0) with a source and tags added; `as_files/` has a small Terraform account, a YAML job file and two linked dbt projects.
