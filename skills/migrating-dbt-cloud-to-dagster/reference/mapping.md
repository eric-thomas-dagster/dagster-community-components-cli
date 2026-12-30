# dbt Cloud → dbt Core + Dagster mapping

dbt Core runs the dbt project unchanged. This table covers what dbt Cloud did around the project. The "Source" column says where the behavior comes from: **API** means a field in the dbt Cloud Admin API (field names from dbt's public API reference; the fixtures use them), **dbt** means dbt Core's own behavior, and **verified** means a test runs it end to end.

## Account, projects, environments

| dbt Cloud | Field (API) | Dagster / dbt Core | Verified |
|---|---|---|---|
| Account | `account.id`, `name` | One Dagster project (a code location) for the account | report only |
| Project | `projects[].name`, `dbt_project_subdirectory`, `repository.remote_url` | `defs/<project>/dbt/defs.yaml` (`DbtCloudProjectComponent`, a subclass of `dagster_dbt.DbtProjectComponent`; the fallback `DbtCloudEnrichedProjectComponent` on the registry's `EnrichedDbtProjectComponent` when the manifest has exposures, metrics or semantic models); the dbt project copied to `src/<pkg>/dbt_projects/<project>`, or cloned by `scripts/clone_dbt_projects.sh` | e2e (jaffle_shop) |
| Deleted project / environment / job | `state: 2` | Skipped and listed | unit |
| Deployment environment | `type: deployment`, `deployment_type` (production / staging / general) | One profiles.yml output per environment, named by `credentials.target_name`. The production environment is primary and the default of `target: "{{ env_var('DBT_TARGET', '<prod target>') }}"` | unit |
| Development environment | `type: development` | Not converted: developers keep a local profile (`--local-duckdb` adds a DuckDB output) | unit |
| Connection | `connection.type` / `adapter_version`, `details` (or the legacy `connection_details.fields.*.value` shape), `extended_attributes` | The output's connection settings, as literals (account, host, database, warehouse, role, project, location, http_path, …) | unit |
| Credentials | `credentials.user`, `schema` / `dataset`, `threads`, `auth_type`, `target_name` | user / schema / threads; secrets become `{{ env_var('DBT_<ENV>_<FIELD>') }}` with no default. The loader drops password, token and private key fields before anything reads them | unit |
| dbt version | `environment.dbt_version` (`1.9.0-latest`, or a release track `latest` / `compatible` / `extended`) | `dbt-core~=1.9.0` plus the adapter, same minor version; a release track or Fusion becomes the dbt Core minor that parsed the project (`DBT_VERSION`, `FUSION_ENGINE`) | unit |
| Jobs kept as code | `dbtcloud_*` Terraform resources, `terraform show -json`, dbt-jobs-as-code YAML | Read instead of an Admin API export. Jobs have no id there: their address names them. Values not in the files become questions in MIGRATION.md | unit |
| Cross-project refs (dbt Mesh) | `dependencies.yml` `projects:` | `upstream_projects` on the enriched component, one key rule for all projects, `dbt-loom` in the requirements | e2e |
| Custom branch | `use_custom_branch`, `custom_branch` | The branch to check out (clone script, intake) | unit |

## Environment variables (v3)

| dbt Cloud | Dagster / dbt Core | Verified |
|---|---|---|
| Project default, overridden per environment | The value effective in the primary environment, in `.env.example`, set in the Dagster deployment's environment. Another environment's value belongs to that deployment | unit |
| Job override (`job` scope) | The `dbt_cloud/env` run tag (`NAME=value`), applied by `DbtCloudProjectComponent.execute` for that run only | e2e (job 2002) |
| `DBT_ENV_SECRET_*`, credential-looking names | Name only; the value is never exported (dbt Cloud masks it anyway) | unit |
| `DBT_ENV_CUSTOM_ENV_*` | Same as any other variable (dbt Core reads it from the environment) | unit |
| `DBT_CLOUD_*` set per run | The four ids are set in the `dbt_cloud/env` tag when the code reads them. Run-specific values (`RUN_ID`, `PR_ID`, `GIT_SHA`, …) are reported as `DBT_CLOUD_RUNTIME_ENV` | unit |

## Jobs

| dbt Cloud | Field (API) | Dagster / dbt Core | Verified |
|---|---|---|---|
| Steps | `execute_steps[]` | Parsed with shlex. `build/run/test/seed/snapshot` node steps are resolved by dbt's selector (`dagster_dbt.utils.select_unique_ids`, the same selector dbt uses, with eager indirect test selection) into asset keys and check keys. The result is one registry `asset_job` | e2e |
| `--select`, `-s`, `-m`, `--models`, `--exclude`, `--selector`, `--resource-type` | | Resolved at conversion time, including graph operators, tags, paths, `config.`, `test_type:` and YAML selectors | e2e (tag:, path:, +) |
| `--full-refresh`, `--vars`, `--threads`, `--fail-fast`, `--warn-error`, `--empty`, `--store-failures` | | The `dbt_cloud/cli_args` run tag, appended by `DbtCloudProjectComponent.get_cli_args` (allowlist; any other flag fails the run) | e2e (job 2002) |
| `settings.threads` | | `--threads` in `dbt_cloud/cli_args` when it differs from the environment's | unit |
| `settings.target_name` | | Not carried (see `TARGET_NAME`) | unit |
| `dbt run-operation <macro> --args '{...}'` | | Registry `dbt_command_asset` (`command: run-operation`, `macro_args`), in the job's selection, depending on the job's nodes if it ran after them | e2e (job 2007) |
| `dbt source freshness`, `run_generate_sources: true` | | Registry `freshness_check` per source on the source asset (`dagster_dbt` source key), `evaluation: dbt` (`dbt source freshness --select source:<x>` with the project's profiles.yml; registry 0.10.234) | e2e (job 2001: a `loaded_at_field` and a `loaded_at_query` source, both evaluated by dbt) |
| `generate_docs`, `dbt docs generate` | | Not run (`DOCS`) | unit |
| `triggers.schedule` + `schedule.cron` | | Registry `cron_schedule`, `execution_timezone: UTC`, `default_status: STOPPED` | e2e (loads) |
| `job_completion_trigger_condition.condition` {job_id, statuses [10, 20, 30]} | | Registry `event_automation` (run_status SUCCESS / FAILURE / CANCELED → launch_job), STOPPED. With `--chaining eager`, an `automation_condition_applicator` rule (eager, `allow_selection` on the upstream job's assets) | e2e (loads) |
| `job_type: ci`, `triggers.github_webhook` / `git_provider_webhook` | | Deferred; `ci/dbt-slim-ci.yml` template | unit |
| `job_type: merge`, `triggers.on_merge` | | Deferred; the `on_deploy_if_code_changed` snippet in MIGRATION.md | unit |
| `deferring_environment_id` / `deferring_job_definition_id` | | Not carried (`DEFERRAL`); re-created by publishing the deferred-to manifest and setting `defer_config.state_path` on the enriched component | unit |
| `execution.timeout_seconds` | | `dagster/max_runtime` run tag | unit |
| `dbt_version` on the job | | Reported (`JOB_DBT_VERSION`) | unit |
| Run status codes 1/2/3/10/20/30 | | QUEUED / STARTING / RUNNING / SUCCESS / ERROR / CANCELLED; 10/20/30 map to Dagster run statuses SUCCESS / FAILURE / CANCELED | unit |
