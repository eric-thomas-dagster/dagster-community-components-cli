# Project layout: the files to write

Every file below was loaded with `dg check defs` and its jobs checked with `pytest` and `dg launch` on Dagster 1.13.35, dagster-dbt 0.29.35, dbt-core 1.10 with dbt-duckdb, and `dagster-community-components` 0.10.280 (the `event_automation` completion trigger: its sensors on 0.10.282; `upstream_projects` and the acceptance test's selection part on 0.10.327), using the jaffle_shop project with a synthetic dbt Cloud export, and four real linked projects. The jaffle_shop project sets no `+schema`, so its keys have one part (`orders`); yours probably have two (`marts/orders`, see [Asset and check keys](mapping.md#asset-and-check-keys)). Copy the shapes; check fields with each component's schema for your version.

## Contents

- [The tree](#the-tree)
- [pyproject.toml and definitions.py](#pyprojecttoml-and-definitionspy)
- [The component subclass](#the-component-subclass)
- [The project's dbt component](#the-projects-dbt-component)
- [profiles.yml and .env.example](#profilesyml-and-envexample)
- [A job folder](#a-job-folder)
- [A completion trigger](#a-completion-trigger)
- [Source freshness](#source-freshness)
- [The enriched fallback](#the-enriched-fallback)
- [Refs to other dbt projects](#refs-to-other-dbt-projects)
- [Production state, deferral and docs (optional)](#production-state-deferral-and-docs-optional)
- [The acceptance test](#the-acceptance-test)
- [CI template](#ci-template)

## The tree

```
<project>/
  pyproject.toml
  .env.example                       every credential and variable NAME, no values
  rewrite/job_<id>.md                fact sheets; rewrite/migration-log.md
  src/<pkg>/
    definitions.py
    components/__init__.py
    components/dbt_cloud_project.py  the DbtCloudProjectComponent subclass
    dbt_projects/<project>/          the dbt project, copied unchanged
    dbt_profiles/<project>/profiles.yml
    defs/<project>/dbt/defs.yaml     the project's dbt component
    defs/<project>/jobs/<job_slug>_<id>/defs.yaml
    defs/<project>/triggers/<job_slug>_<id>/defs.yaml   completion triggers (event_automation)
    defs/<project>/freshness/defs.yaml
  tests/test_dbt_cloud_jobs.py
```

`<project>` is the dbt Cloud project name as a slug (`Jaffle Analytics` -> `jaffle_analytics`). `<job_slug>` is the job name the same way.

## pyproject.toml and definitions.py

Create the project with `uvx create-dagster project <name> --uv-sync`. It already has `registry_modules = ["<pkg>.components.*"]` under `[tool.dg.project]` and a `definitions.py` that calls `load_from_defs_folder`; keep both. Then:

```
uv add dagster-dbt "dagster-community-components>=0.10.327" "dbt-core~=1.9.0" "dbt-snowflake~=1.9.0" pyyaml
uv add --dev pytest "dbt-duckdb~=1.9.0"
```

Pin dbt-core and the adapter to the dbt Cloud environment's minor version. Add to `.gitignore`: `*.duckdb`, `.env`, `src/*/dbt_projects/*/target/`, `src/*/dbt_projects/*/dbt_packages/`, `src/*/dbt_projects/*/logs/`, `src/*/dbt_projects/*/state/`, `src/*/defs/**/.local_defs_state/`.

## The component subclass

`src/<pkg>/components/dbt_cloud_project.py`, copied as it is. It is a plain `DbtProjectComponent` subclass using the two documented extension points: `get_cli_args` appends the job's `dbt_cloud/cli_args` tag (allowlisted flags only), and `execute` applies the `dbt_cloud/env` tag around the dbt call.

```python
"""DbtProjectComponent with per-run dbt flags and environment variables, for jobs migrated from dbt Cloud.

dbt Core runs exactly as dagster-dbt runs it (`dbt build` on the selected nodes, tests as asset checks). The only addition:
a dbt Cloud job's own flags and its job-level environment variable overrides travel as tags on the Dagster job that replaced
it, and this component applies them to that run:

    dbt_cloud/cli_args: "--full-refresh --vars '{\"run_type\": \"full\"}'"   (shell syntax, only the flags in the allowlist)
    dbt_cloud/env:      "DBT_SOURCE_DATABASE=RAW_BACKFILL"                   (shell-style NAME=value pairs, non-secret values only)

Remove it (use dagster_dbt.DbtProjectComponent) once no job sets these tags.
"""
import os
import shlex
from collections.abc import Iterator
from contextlib import contextmanager

import dagster as dg
from dagster_dbt import DbtCliResource, DbtProjectComponent

CLI_TAG = "dbt_cloud/cli_args"
ENV_TAG = "dbt_cloud/env"
ALLOWED_VALUE = {"--vars", "--threads", "--warn-error-options", "--indirect-selection", "--event-time-start", "--event-time-end"}
ALLOWED_BOOL = {"--full-refresh", "--fail-fast", "--warn-error", "--empty", "--store-failures", "--no-partial-parse"}


def parse_cli_tag(raw: str) -> list[str]:
    """The tag's flags, refusing anything outside the allowlist (selection stays Dagster's job)."""
    tokens = shlex.split(raw or "")
    out: list[str] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in ALLOWED_BOOL:
            out.append(t)
            i += 1
        elif t in ALLOWED_VALUE and i + 1 < len(tokens):
            out += [t, tokens[i + 1]]
            i += 2
        else:
            raise dg.Failure(f"{CLI_TAG}: flag {t!r} is not allowed (allowed: {sorted(ALLOWED_BOOL | ALLOWED_VALUE)})")
    return out


def parse_env_tag(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in shlex.split(raw or ""):
        name, eq, value = pair.partition("=")
        if not eq or not name.isidentifier():
            raise dg.Failure(f"{ENV_TAG}: expected NAME=value pairs, got {pair!r}")
        out[name] = value
    return out


@contextmanager
def _environ(overrides: dict[str, str]):
    old = {k: os.environ.get(k) for k in overrides}
    os.environ.update(overrides)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class DbtCloudJobTags:
    """Mixin for a DbtProjectComponent subclass: applies the `dbt_cloud/cli_args` and `dbt_cloud/env` run tags."""

    def get_cli_args(self, context: dg.AssetExecutionContext) -> list[str]:
        args = list(super().get_cli_args(context))
        extra = parse_cli_tag(context.run.tags.get(CLI_TAG, ""))
        if extra:
            context.log.info(f"dbt flags from the migrated dbt Cloud job: {extra}")
        return args + extra

    def execute(self, context: dg.AssetExecutionContext, dbt: DbtCliResource) -> Iterator:
        env = parse_env_tag(context.run.tags.get(ENV_TAG, ""))
        if env:
            context.log.info(f"environment overrides from the migrated dbt Cloud job: {sorted(env)}")
        with _environ(env):
            yield from super().execute(context, dbt)


class DbtCloudProjectComponent(DbtCloudJobTags, DbtProjectComponent):
    """A dagster_dbt.DbtProjectComponent that also applies the `dbt_cloud/cli_args` and `dbt_cloud/env` run tags."""
```

`src/<pkg>/components/__init__.py`:

```python
from .dbt_cloud_project import DbtCloudProjectComponent

__all__ = ["DbtCloudProjectComponent"]
```

`--target` is not in the allowlist on purpose: each Dagster deployment picks its output with `DBT_TARGET`. A flag outside the allowlist fails the run with a clear message instead of changing what dbt selects.

## The project's dbt component

`src/<pkg>/defs/<project>/dbt/defs.yaml`:

```yaml
# dbt Cloud project 101 (Jaffle Analytics), run by dbt Core. Models, seeds and snapshots are assets; tests are asset checks.
type: dbtmig.components.dbt_cloud_project.DbtCloudProjectComponent
attributes:
  project:
    project_dir: "{{ project_root }}/src/dbtmig/dbt_projects/jaffle_analytics"
    profiles_dir: "{{ project_root }}/src/dbtmig/dbt_profiles/jaffle_analytics"
    profile: jaffle_shop
  translation:
    group_name: jaffle_analytics
  op:
    name: jaffle_analytics_dbt
```

`profile` is the `profile:` in `dbt_project.yml`. The component prepares the manifest (`dbt parse`) as defs state when definitions load in development; no warehouse connection is needed for that, only the adapter package.

## profiles.yml and .env.example

`src/<pkg>/dbt_profiles/<project>/profiles.yml`, one output per deployment environment plus `local_duckdb`:

```yaml
# dbt Core profiles from the dbt Cloud deployment environments of project 101 (Jaffle Analytics).
# Credentials are env_var() NAMES only (see .env.example). Pick the output per Dagster deployment with DBT_TARGET.
jaffle_shop:
  target: "{{ env_var('DBT_TARGET', 'prod') }}"
  outputs:
    prod:                       # Production (1002), primary
      type: snowflake
      account: example-xy12345
      database: ANALYTICS
      warehouse: TRANSFORMING
      role: TRANSFORMER
      user: "{{ env_var('DBT_PRODUCTION_USER') }}"
      password: "{{ env_var('DBT_PRODUCTION_PASSWORD') }}"
      client_session_keep_alive: false
      schema: analytics
      threads: 8
      query_tag: dbt_cloud_prod          # extended attributes, applied on top
      reuse_connections: true
    staging:                    # Staging (1003): its jobs run from a second Dagster deployment
      type: snowflake
      account: example-xy12345
      database: ANALYTICS_STAGING
      warehouse: TRANSFORMING_XS
      role: TRANSFORMER
      user: "{{ env_var('DBT_STAGING_USER') }}"
      private_key: "{{ env_var('DBT_STAGING_PRIVATE_KEY') }}"
      private_key_passphrase: "{{ env_var('DBT_STAGING_PRIVATE_KEY_PASSPHRASE', '') }}"
      schema: analytics_staging
      threads: 4
    local_duckdb:               # validation only
      type: duckdb
      path: "{{ env_var('DBT_DUCKDB_PATH', 'local_dev.duckdb') }}"
      schema: main
      threads: 4
```

dbt renders only the selected output, so `DBT_TARGET=local_duckdb` needs none of the warehouse variables.

`.env.example` lists names only:

```
# Which profiles.yml output this deployment uses (prod, staging, local_duckdb)
DBT_TARGET=
# Production environment credentials
DBT_PRODUCTION_USER=
DBT_PRODUCTION_PASSWORD=
# dbt Cloud environment variables (effective in Production)
DBT_SOURCE_DATABASE=RAW
DBT_ENV_CUSTOM_ENV_TEAM=analytics
DBT_ENV_SECRET_SNOWFLAKE_PASSWORD=
```

## A job folder

`src/<pkg>/defs/<project>/jobs/<job_slug>_<id>/defs.yaml`. One YAML document per object, `---` between them. The `#` header names every step, the trigger and every difference.

A scheduled job with two steps, source freshness, docs and a timeout (dbt Cloud job 2001: `dbt seed`, `dbt build --exclude tag:weekly`, `run_generate_sources: true`, `generate_docs: true`, `timeout_seconds: 3600`, cron `0 6 * * *`):

```yaml
# dbt Cloud job 2001: Nightly build (scheduled), environment Production (primary).
# dbt seed: replaced by asset_job dbt_cloud_nightly_build
# dbt build --exclude tag:weekly: replaced by asset_job dbt_cloud_nightly_build
# run_generate_sources: replaced by freshness_check jaffle_raw_raw_orders_freshness, jaffle_raw_raw_payments_freshness
# generate_docs: not run: DOCS
# schedule 0 6 * * * (UTC): replaced by cron_schedule dbt_cloud_nightly_build_schedule
# - DBT_SELECTION (same): select fqn:*, exclude tag:weekly, evaluated when definitions load
# - CHECKS_ADDED (same): the relationships test from orders to the excluded customers is left out (indirect exclusion)
# - RUN_AS_BUILD (changed): dbt seed and dbt build run as one dbt build
# - STEPS_MERGED (changed): 2 steps run as one build in dependency order
# - SOURCE_FRESHNESS (same): 2 freshness checks, non-blocking, as the checkbox was
# - DOCS (lost): no hosted docs site
# - TIMEOUT (same): 3600 s as dagster/max_runtime
# - NO_OVERLAP (changed): if_running queue; needs the instance run-queue limit
# - SCHEDULE (same): cron in UTC, STOPPED
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: dbt_cloud_nightly_build
  description: "dbt Cloud job 2001: Nightly build (Production)"
  dbt_selection:
    select: "fqn:*"
    exclude: "tag:weekly"
    project: jaffle_shop
  asset_check_keys:
    - jaffle_raw/raw_orders:jaffle_raw_raw_orders_freshness
    - jaffle_raw/raw_payments:jaffle_raw_raw_payments_freshness
  tags:
    dbt_cloud/job_id: "2001"
    dagster/max_runtime: "3600"
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: dbt_cloud_nightly_build_schedule
  existing_job_name: dbt_cloud_nightly_build
  cron_expression: "0 6 * * *"
  execution_timezone: UTC
  if_running: queue
  default_status: STOPPED
  description: "Schedule of dbt Cloud job 2001 (Nightly build), UTC"
```

Flags and a job-level override (job 2002: `dbt build --select tag:weekly+ --full-refresh --vars '{"run_type": "full"}'`, `settings.threads: 4` against the environment's 8, job override `DBT_SOURCE_DATABASE=RAW_BACKFILL`, and a secret override that is not carried):

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: dbt_cloud_weekly_full_refresh
  description: "dbt Cloud job 2002: Weekly full refresh (Production)"
  dbt_selection:
    select: "tag:weekly+"
    project: jaffle_shop
  tags:
    dbt_cloud/cli_args: "--full-refresh --vars '{\"run_type\": \"full\"}' --threads 4"
    dbt_cloud/env: "DBT_SOURCE_DATABASE=RAW_BACKFILL"
    dbt_cloud/job_id: "2002"
```

A run-operation after the models (job 2007: `dbt build --select stg_customers`, `dbt run-operation grant_select --args '{role: reporter}'`, manual):

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: dbt_cloud_grants_after_staging_refresh
  description: "dbt Cloud job 2007: Grants after staging refresh (Production)"
  dbt_selection:
    select: "stg_customers"
    project: jaffle_shop
  asset_keys:
    - dbt_cloud_grants_after_staging_refresh_grant_select
  tags:
    dbt_cloud/job_id: "2007"
---
type: dagster_community_components.DbtCommandAssetComponent
attributes:
  asset_name: dbt_cloud_grants_after_staging_refresh_grant_select
  command: run-operation
  macro: grant_select
  macro_args: {role: reporter}
  project_dir: "{{ project_root }}/src/dbtmig/dbt_projects/jaffle_analytics"
  profiles_dir: "{{ project_root }}/src/dbtmig/dbt_profiles/jaffle_analytics"
  profile: jaffle_shop
  group_name: jaffle_analytics
  deps: [stg_customers]
  description: "dbt run-operation grant_select from dbt Cloud job 2007"
```

A job whose steps are not one selection lists keys instead of `dbt_selection`:

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: dbt_cloud_mixed_steps
  asset_keys: [stg_orders, orders]
  asset_check_keys: ["orders:unique_orders_order_id", "orders:not_null_orders_order_id"]
  asset_checks: listed          # only the tests dbt selected, not every check of a selected asset
  tags: {dbt_cloud/job_id: "2011"}
```

## A completion trigger

`event_automation` with one `run_status` trigger per status and a `launch_job` action (library 0.10.282 or later). With a `launch_job` action, a run-status trigger builds a plain sensor that targets the job by name, so it launches a job defined by another component (here the `asset_job`). It checks the run history every 30 seconds, ignores runs that finished before it was first turned on, and launches the job at most once per upstream run (run key `<upstream run id>-<job>`). `src/<pkg>/defs/<project>/triggers/<job_slug>_<id>/defs.yaml`, for job 2003 that ran after job 2001 on success or error:

```yaml
# dbt Cloud job 2003 ran when job 2001 finished with success or error: launch its Dagster job after each such run.
type: dagster_community_components.EventAutomationComponent
attributes:
  name: dbt_cloud_finance_marts_after_nightly_after_dbt_cloud_nightly_build
  description: dbt Cloud job 2003 ran when job 2001 finished with success or error
  default_status: STOPPED
  when:                                  # OR: one trigger per dbt Cloud status (10 SUCCESS, 20 FAILURE, 30 CANCELED)
    - type: run_status
      status: SUCCESS
      job_name: dbt_cloud_nightly_build
    - type: run_status
      status: FAILURE
      job_name: dbt_cloud_nightly_build
  then:
    - type: launch_job
      job_name: dbt_cloud_finance_marts_after_nightly
      if_running: queue                  # tag if_running/job: <job>, as the job's schedule queues
```

Upstream job in another code location (projects split into several): add `monitored_jobs` to each trigger, or the sensor sees only its own code location:

```yaml
    - type: run_status
      status: SUCCESS
      job_name: dbt_cloud_nightly_build
      monitored_jobs:
        - {location: jaffle_core, job: dbt_cloud_nightly_build}     # repository defaults to __repository__
```

Each trigger becomes its own sensor, named `<name>__run_status_<i>` (`i` = its position in `when`). The job's own tags (`dbt_cloud/cli_args`, `dbt_cloud/env`) are applied to every run of the job, so the triggered run carries them. The job's `defs.yaml` header says `replaced by event_automation <name> (defs/<project>/triggers/)`.

**Fallback for library < 0.10.282**, where a run-status trigger cannot launch a job defined in YAML by name: a plain sensor in `src/<pkg>/defs/<project>/triggers/<job_slug>_<id>.py` (plus an empty `__init__.py` in `triggers/`; a folder holding a `defs.yaml` does not load Python next to it). Prefer upgrading the library.

```python
"""dbt Cloud job 2003 ran when job 2001 finished with success or error: a sensor that launches its Dagster job by name.

Fallback for dagster-community-components < 0.10.282 (use event_automation from 0.10.282): the sensor reads the
upstream job's finished runs: one run of the job per finished upstream run, keyed by the upstream run id.
"""
import dagster as dg

UPSTREAM = "dbt_cloud_nightly_build"
JOB = "dbt_cloud_finance_marts_after_nightly"
STATUSES = [dg.DagsterRunStatus.SUCCESS, dg.DagsterRunStatus.FAILURE]


@dg.sensor(name=f"{JOB}_after_{UPSTREAM}", job_name=JOB, minimum_interval_seconds=30,
           default_status=dg.DefaultSensorStatus.STOPPED, description="dbt Cloud job 2003 ran when job 2001 finished with success or error")
def finance_marts_after_nightly(context: dg.SensorEvaluationContext):
    records = context.instance.get_run_records(dg.RunsFilter(job_name=UPSTREAM, statuses=STATUSES), limit=50)
    if context.cursor is None:              # first tick: start from now, as a newly enabled dbt Cloud trigger does
        context.update_cursor(str(max((r.update_timestamp.timestamp() for r in records), default=0.0)))
        return dg.SkipReason("cursor initialised")
    after = float(context.cursor)
    new = sorted((r for r in records if r.update_timestamp.timestamp() > after), key=lambda r: r.update_timestamp)
    if not new:
        return dg.SkipReason(f"no newly finished run of {UPSTREAM}")
    context.update_cursor(str(new[-1].update_timestamp.timestamp()))
    return [dg.RunRequest(run_key=r.dagster_run.run_id, tags={"if_running/job": JOB}) for r in new]
```

## Source freshness

`src/<pkg>/defs/<project>/freshness/defs.yaml`, one document per source table, shared by the project's jobs (each job lists the check keys it runs in `asset_check_keys`):

```yaml
# dbt source freshness as asset checks on the source assets (run by the jobs that ran dbt source freshness).
type: dagster_community_components.FreshnessCheckComponent
attributes:
  asset_key: jaffle_raw/raw_orders
  check_name: jaffle_raw_raw_orders_freshness
  evaluation: dbt
  dbt_source: jaffle_raw.raw_orders
  dbt_project_dir: "{{ project_root }}/src/dbtmig/dbt_projects/jaffle_analytics"
  dbt_profiles_dir: "{{ project_root }}/src/dbtmig/dbt_profiles/jaffle_analytics"
  dbt_profile: jaffle_shop
  severity: ERROR
  blocking: false
```

With `evaluation: dbt` the check runs `dbt source freshness --select source:<source>.<table>` with the project's own profiles, so `loaded_at_field`, `loaded_at_query`, the filter and `warn_after` (WARN) / `error_after` (ERROR) are dbt's. A source with no `loaded_at_field` / `loaded_at_query` uses the warehouse's metadata, as in dbt Cloud (`FRESHNESS_METADATA`).

## The enriched fallback

Only for a project with refs to other dbt projects (next section) or whose manifest has exposures, metrics or semantic models (`jq '.exposures, .metrics, .semantic_models | length' target/manifest.json` after `dbt parse`). `src/<pkg>/components/dbt_cloud_enriched_project.py`:

```python
"""The fallback base for a migrated dbt project with exposures, metrics or semantic models (the registry's EnrichedDbtProjectComponent)."""
from dagster_community_components.assets.dbt.enriched_dbt_project.component import EnrichedDbtProjectComponent

from .dbt_cloud_project import DbtCloudJobTags


class DbtCloudEnrichedProjectComponent(DbtCloudJobTags, EnrichedDbtProjectComponent):
    """The registry's EnrichedDbtProjectComponent that also applies the `dbt_cloud/cli_args` and `dbt_cloud/env` run tags."""
```

Import it from its module path, never `dagster_community_components.EnrichedDbtProjectComponent` (a lazy stub that cannot be subclassed); importing the module patches two dagster-dbt internals, which is why it lives in its own file. In the project's `defs.yaml`, set `type: <pkg>.components.dbt_cloud_enriched_project.DbtCloudEnrichedProjectComponent` and turn on only what the manifest has: `include_exposures: true` and `emit_exposures_as_assets: true` for exposures, `include_metrics: true`, `include_semantic_models: true`. It also has `dbt_docs_url`, `derive_freshness_policies`, `emit_contract_checks`, `external_packages` (shows another project's models as external assets; not needed with `upstream_projects`) and `defer_config` (`--state` / `--defer`), off unless the user asks.

## Refs to other dbt projects

For a project whose `dependencies.yml` lists `projects:` (dbt Mesh). dbt Core cannot parse `ref('other_project', 'model')` alone. The enriched component resolves it with dbt-loom: `uv add "dagster-community-components>=0.10.327" dbt-loom`. Nothing is added to the dbt project.

```yaml
# dbt project weather_transport reads models of weather_foundation and weather_climate.
type: <pkg>.components.dbt_cloud_enriched_project.DbtCloudEnrichedProjectComponent
attributes:
  project:
    project_dir: "{{ project_root }}/src/<pkg>/dbt_projects/weather_transport"
    profiles_dir: "{{ project_root }}/src/<pkg>/dbt_profiles/weather_transport"
  upstream_projects:                       # in order: a project after the ones it reads itself
    - name: weather_foundation             # the `name:` in its dbt_project.yml
      project_dir: "{{ project_root }}/src/<pkg>/dbt_projects/weather_foundation"
      profiles_dir: "{{ project_root }}/src/<pkg>/dbt_profiles/weather_foundation"
    - name: weather_climate                # reads weather_foundation, so it comes second
      project_dir: "{{ project_root }}/src/<pkg>/dbt_projects/weather_climate"
      profiles_dir: "{{ project_root }}/src/<pkg>/dbt_profiles/weather_climate"
  translation:
    # the same rule in every linked project, so the keys meet; sources have no alias and keep `source/table`
    key: "{{ (node.source_name ~ '/' ~ node.name) if node.resource_type == 'source' else (node.package_name ~ '/' ~ node.alias) }}"
    group_name: weather_transport
```

- List every project the refs reach, also through another one. An entry can have `manifest_path` (a published `manifest.json`) instead of `project_dir`.
- Each linked project keeps its own component and its own jobs. The upstream models are not built here; this project's models depend on the assets of the project that builds them. `dbt_selection` with `fqn:*` and `project: weather_transport` selects only its own models.
- Use the same `translation.key` in all linked projects, or in none.
- Upstream models are found where their own profile puts them: the same database, or one this project's credentials can read. For a local check, point the linked projects' `local_duckdb` outputs at one file, and run the upstream job first.
- dbt-loom is a dbt Core plugin; Fusion does not load it.
- When you run `dbt ls` yourself for the acceptance test, dbt needs the same upstream manifests: write a dbt-loom config file that lists them and name it in the test's `LOOM`.

## Production state, deferral and docs (optional)

Only when the user names the storage folders (ask; never invent a bucket). Without them, `STATE_SELECTION` jobs stay deferred and `DEFERRAL` / `DOCS` are reported. Use a `__ASK_<NAME>__` token for any value still unknown and list it in the report. These are shared files: the coordinator writes them.

`src/<pkg>/defs/<project>/state/defs.yaml`: publish the production state after the production job, and download it when definitions load:

```yaml
# Production dbt state (manifest.json, run_results.json): what dbt Cloud kept for --defer, state: selection and CI.
type: dagster_community_components.DbtArtifactsStoreComponent
attributes:
  asset_name: jaffle_analytics_dbt_state
  store_url: "__ASK_DBT_STATE_URL__"          # e.g. an s3:// / gs:// / abfs:// folder, one per Dagster deployment
  project_dir: "{{ project_root }}/src/dbtmig/dbt_projects/jaffle_analytics"
  after_asset_keys: [orders, customers]       # the production job's dbt assets: a failed build uploads nothing
  download_at_load: true
  state_path: state                           # relative to project_dir
  storage_options_env_vars: {key: AWS_ACCESS_KEY_ID, secret: AWS_SECRET_ACCESS_KEY}   # names only
  group_name: jaffle_analytics
```

Add `jaffle_analytics_dbt_state` to the production job's `asset_keys`. To defer again (`DEFERRAL`), switch the project's dbt component to the enriched fallback and add `state_path: state` under `project:` and `defer_config: {state_path: "{{ project_root }}/src/dbtmig/dbt_projects/jaffle_analytics/state", defer: true}` (`favor_state: true` for `--favor-state`); it applies to every job of the component. The CI template downloads from the same store. Do not convert a `state:` job on the strength of this alone: check its selection against a dbt Cloud run first.

`src/<pkg>/defs/<project>/docs/defs.yaml`, for a job with `generate_docs` or a `dbt docs generate` step:

```yaml
# dbt docs site: replaces the hosted dbt Cloud docs (not Explorer).
type: dagster_community_components.DbtDocsSiteComponent
attributes:
  asset_name: jaffle_analytics_dbt_docs
  project_dir: "{{ project_root }}/src/dbtmig/dbt_projects/jaffle_analytics"
  profiles_dir: "{{ project_root }}/src/dbtmig/dbt_profiles/jaffle_analytics"
  profile: jaffle_shop
  site_url: "__ASK_DBT_DOCS_SITE_URL__"       # a static-website bucket or folder
  public_url: "__ASK_DBT_DOCS_PUBLIC_URL__"   # what people open; also the enriched component's dbt_docs_url
  deps: [orders, customers]                   # build docs after the models, so catalog.json sees the new tables
  group_name: jaffle_analytics
```

Add `jaffle_analytics_dbt_docs` to that job's `asset_keys`; the job's `DOCS` line becomes changed (docs site kept, Explorer lost). Both components take credentials only as `storage_options_env_vars` names.

## The acceptance test

`tests/test_dbt_cloud_jobs.py`: selection equals `dbt ls` of the steps (check 3), tags and schedules (checks 4 and 5), the completion trigger (check 5). Run it with the project's venv active, `DAGSTER_IS_DEV_CLI=1` (so the dbt projects are prepared) and `DBT_TARGET=local_duckdb`.

```python
"""Acceptance checks 3 to 5 for the migrated dbt Cloud jobs."""
import json
import os
import subprocess
import time
from pathlib import Path

import dagster as dg
import pytest

from dbtmig.definitions import defs

ROOT = Path(__file__).resolve().parents[1] / "src" / "dbtmig"

# job -> (dbt project folder, the dbt ls arguments of each node step (from the fact sheet), what the job adds: run-operation keys, freshness checks)
JOBS = {
    "dbt_cloud_nightly_build": ("jaffle_analytics", [["--resource-type", "seed"], ["--exclude", "tag:weekly"]],
                                {"jaffle_raw_raw_orders_freshness", "jaffle_raw_raw_payments_freshness"}),
    "dbt_cloud_weekly_full_refresh": ("jaffle_analytics", [["--select", "tag:weekly+"]], set()),
    "dbt_cloud_finance_marts_after_nightly": ("jaffle_analytics", [["--select", "tag:finance", "--resource-type", "model"],
                                                                   ["--select", "tag:finance", "--resource-type", "test"]], set()),
    "dbt_cloud_grants_after_staging_refresh": ("jaffle_analytics", [["--select", "stg_customers"]], {"dbt_cloud_grants_after_staging_refresh_grant_select"}),
}
NOT_CHECKS: dict[str, set[str]] = {}    # job -> tests dbt runs in the build that are not checks (TESTS_NOT_CHECKS, from the fact sheet)
LOOM: dict[str, str] = {}               # dbt project -> a dbt-loom config file listing its upstream manifests (only with upstream_projects)


def dbt_ls(project: str, args: list[str]) -> tuple[set[str], set[str]]:
    folder = ROOT / "dbt_projects" / project
    env = {**os.environ, **({"DBT_LOOM_CONFIG": LOOM[project]} if project in LOOM else {})}
    out = subprocess.run(
        ["dbt", "ls", "--project-dir", str(folder), "--profiles-dir", str(ROOT / "dbt_profiles" / project), "--target", "local_duckdb",
         "--target-path", "target/ls", "--output", "json", "--output-keys", "unique_id", "name", "resource_type", *args],
        env=env, capture_output=True, text=True, encoding="utf-8", check=True, cwd=folder).stdout
    rows = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    return ({r["unique_id"] for r in rows if r["resource_type"] in ("model", "seed", "snapshot")},
            {r["name"] for r in rows if r["resource_type"] == "test"})


@pytest.fixture(scope="module")
def d() -> dg.Definitions:
    return defs()


def dbt_id(graph, key: dg.AssetKey) -> str:
    """The asset's dbt unique id, so the comparison does not depend on how assets are named."""
    value = graph.get(key).metadata.get("dagster_dbt/unique_id")
    return getattr(value, "value", value) or key.to_user_string()      # an asset that is not a dbt node keeps its key


@pytest.mark.parametrize("job_name", sorted(JOBS))
def test_selection_equals_dbt_ls(d, job_name):
    project, steps, extra = JOBS[job_name]
    listed = [dbt_ls(project, args) for args in steps]
    nodes, tests = set().union(*(n for n, _ in listed)), set().union(*(t for _, t in listed))
    layer = d.resolve_job_def(job_name).asset_layer
    assert {dbt_id(d.resolve_asset_graph(), k) for k in layer.selected_asset_keys} - extra == nodes
    assert {c.name for c in layer.asset_graph.asset_check_keys} - extra == tests - NOT_CHECKS.get(job_name, set())


def test_tags_and_schedules(d):
    weekly = d.resolve_job_def("dbt_cloud_weekly_full_refresh")
    assert weekly.tags["dbt_cloud/cli_args"] == "--full-refresh --vars '{\"run_type\": \"full\"}' --threads 4"
    assert weekly.tags["dbt_cloud/env"] == "DBT_SOURCE_DATABASE=RAW_BACKFILL"
    assert d.resolve_job_def("dbt_cloud_nightly_build").tags["dagster/max_runtime"] == "3600"
    for name, cron in [("dbt_cloud_nightly_build_schedule", "0 6 * * *"), ("dbt_cloud_weekly_full_refresh_schedule", "0 3 * * 0")]:
        s = d.resolve_schedule_def(name)
        assert (s.cron_schedule, s.execution_timezone, s.default_status) == (cron, "UTC", dg.DefaultScheduleStatus.STOPPED)


def test_completion_trigger_launches_once_per_finished_upstream_run(d):
    name = "dbt_cloud_finance_marts_after_nightly_after_dbt_cloud_nightly_build"
    sensors = [d.resolve_sensor_def(f"{name}__run_status_{i}") for i in (0, 1)]    # SUCCESS, FAILURE
    with dg.instance_for_test() as instance:
        cursors = []
        for sensor in sensors:
            assert sensor.default_status == dg.DefaultSensorStatus.STOPPED
            ctx = dg.build_sensor_context(instance=instance)
            assert isinstance(sensor(ctx), dg.SkipReason)                  # the first tick sets the cursor
            cursors.append(ctx.cursor)
        time.sleep(1.1)                                                    # run timestamps are stored to the second
        for status in (dg.DagsterRunStatus.SUCCESS, dg.DagsterRunStatus.FAILURE, dg.DagsterRunStatus.CANCELED):
            instance.add_run(dg.DagsterRun(job_name="dbt_cloud_nightly_build", run_id=f"up-{status.value.lower()}", status=status))
        keys = []
        for sensor, cursor in zip(sensors, cursors):
            result = sensor(dg.build_sensor_context(instance=instance, cursor=cursor))
            keys += [r.run_key for r in getattr(result, "run_requests", None) or []]
        job = "dbt_cloud_finance_marts_after_nightly"
        assert sorted(keys) == [f"up-failure-{job}", f"up-success-{job}"]   # cancelled does not trigger, as in dbt Cloud
```

`dbt ls` applies dbt's indirect test selection, as `dbt build` does, so the comparison also catches a test the job would add or drop. For a `seed` / `run` / `snapshot` / `test` step, pass `--resource-type seed|model|snapshot|test` with its selection; a step without `--select` passes none.

Check 6 then runs each job on DuckDB: `DAGSTER_HOME=$(mktemp -d) DBT_TARGET=local_duckdb DBT_DUCKDB_PATH=tmp/check.duckdb dg launch --job <job>`. Run a job that builds the seeds first (or `dbt seed` on that file), as production already has them.

## CI template

When the account has CI jobs, write `ci/dbt-slim-ci.yml` as a starting point for the user's git provider (unverified: they adapt and test it). Check first whether it could write to production (`CI_WRITES_PRODUCTION` in differences.md):

```yaml
# Replacement for dbt Cloud CI job 2005 (CI check). UNVERIFIED template: adapt and test it.
# BEFORE USE: if generate_schema_name ignores the target schema for some models, a pull request writes to the production
# schemas. Then use a separate CI database in the `ci` output, or change that macro.
# It runs dbt Core on each pull request into its own schema, deferring unselected parents to production. It needs the
# production manifest.json: publish it from the production run (upload target/manifest.json to object storage after each
# successful production job) and download it here. Secrets come from the CI secret store, by the names in .env.example.
name: dbt slim CI
on:
  pull_request:
jobs:
  dbt-ci:
    runs-on: ubuntu-latest
    env:
      DBT_TARGET: ci            # add a `ci` output to profiles.yml: a copy of production with schema dbt_pr_<number>
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - run: uv sync
      - run: mkdir -p prod-artifacts && echo "download the production manifest.json into prod-artifacts/ here"
      - name: dbt build (changed models and children)
        working-directory: src/<pkg>/dbt_projects/<project>
        run: uv run dbt build --profiles-dir ../../dbt_profiles/<project> --select state:modified+ --defer --state ../../../../prod-artifacts
      # dbt Cloud dropped the PR schema afterwards; add a cleanup step (a run-operation that drops dbt_pr_<number>) on PR close.
```
