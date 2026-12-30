# dbt Cloud to dbt Core + Dagster mapping

dbt Core runs the dbt project unchanged. These tables cover what dbt Cloud did around the project. Field names are those of dbt's public Admin API (v2 jobs, projects, environments, accounts; v3 connections and environment variables). Check every Dagster and component name with `dagster-expert` or the component's schema before relying on it.

## Contents

- [Account, projects, environments](#account-projects-environments)
- [Choosing the dbt version](#choosing-the-dbt-version)
- [Connections and profiles.yml](#connections-and-profilesyml)
- [Environment variables](#environment-variables)
- [Jobs](#jobs)
- [Steps and flags](#steps-and-flags)
- [Asset and check keys](#asset-and-check-keys)
- [Run statuses](#run-statuses)

## Account, projects, environments

| dbt Cloud | Field | Dagster / dbt Core |
|---|---|---|
| Account | `account.id`, `name` | One Dagster project (one code location) for the account |
| Project | `projects[].name`, `dbt_project_subdirectory`, `repository.remote_url` | `defs/<project>/dbt/defs.yaml` (`DbtCloudProjectComponent`); the dbt project copied to `src/<pkg>/dbt_projects/<project>/` |
| Deleted project, environment or job | `state: 2` | Skipped and listed |
| Deployment environment | `type: deployment`, `deployment_type` (production / staging / general) | One `profiles.yml` output per environment, named by `credentials.target_name`. The primary environment (`deployment_type: production`, else the only deployment environment, else the lowest id) is the default of `target: "{{ env_var('DBT_TARGET', '<primary target>') }}"` |
| No deployment environment | only a development environment | The project is deferred: nothing in dbt Cloud runs it on a schedule |
| Development environment | `type: development` | Not converted: developers keep a local profile (the `local_duckdb` output helps) |
| Second deployment environment (staging) | its own jobs | The same code as a second Dagster deployment, `DBT_TARGET=<that output>`; its jobs are deferred in the primary conversion with that instruction |
| dbt version | `environment.dbt_version` (`1.9.0-latest`, or a release track `latest` / `compatible` / `extended`) | `dbt-core~=1.9.0` plus the adapter at the same minor; a release track names no version: choose one (below) and pin it |
| Custom branch | `use_custom_branch`, `custom_branch` | The branch to check out when copying the project |
| Exposures, metrics, semantic models in the manifest | `target/manifest.json` after `dbt parse` | The enriched fallback component with only the matching options on (project-layout.md) |
| Semantic Layer | `projects[].semantic_layer_config_id` set, or the manifest has `semantic_models`, `metrics` or `saved_queries` | `SEMANTIC_LAYER` (lost) on the project |
| dbt Mesh | `dependencies.yml` in the dbt project with a `projects:` list | The enriched component's `upstream_projects`, one entry per project the `ref`s reach, direct or not (project-layout.md): `MESH` (changed). When an upstream project's repository and manifest are both missing: `MESH_UNRESOLVED` (lost) and the project is deferred, because dbt Core cannot parse it |
| Two projects with the same `profile:` in `dbt_project.yml` | | The second profile becomes `<profile>_<project slug>` in its `profiles.yml`, and its dbt component, `dbt_command_asset` (`profile:`) and `freshness_check` (`dbt_profile:`) name it |

## Choosing the dbt version

A release track (`latest`, `compatible`, `extended`, `versionless`, or a Fusion one) says what dbt Cloud installs on the day, not a version. Pick one dbt Core minor, pin it (`dbt-core~=1.X.0`), and record `DBT_VERSION` with the reason:

1. Ask which version a recent run used (the run's log says it). Use that minor when it is a dbt Core one.
2. Otherwise take the newest minor the adapter and dagster-dbt support, and run `dbt parse` on **every** project with it.
3. If a project does not parse, try the minor before it, and say what the older one leaves out. Example: dbt 1.12 reads a `semantic_model:` written on a model and then demands a time spine; dbt 1.10 skips that block with no error, so the project loads but its semantic models are missing. An older minor may also be out of support. Adding what the newer version asks for is a change to the dbt project: propose it, do not make it.

**Fusion** (`latest-fusion`, `fusion-stable`, `fusion-extended`, `fusion-nightly`, or a v2 track): `FUSION_ENGINE` (changed). dbt Core is the default replacement. dagster-dbt can run the Fusion executable instead (it uses `dbtf` when that is on `PATH`, or the project's `dbt_executable`); offer this when the user depends on Fusion, after checking the current dagster-dbt docs. Fusion does not load dbt-loom, so a project with `upstream_projects` needs dbt Core.

## Connections and profiles.yml

The connection comes from `environment.connection` (`type`, `details`; older exports `connection_details.fields.<name>.value`), else from `connections.json` by the environment's `connection_id`, else by the project's `connection_id`. The connection type is `connection.type`, else `credentials.type`, else `adapter_version`, lower-cased with a trailing `_v<N>` removed (`snowflake_v0` -> `snowflake`); the credentials from `environment.credentials` (`user`, `schema` / `dataset`, `threads`, `auth_type`, `target_name`). `extended_attributes` are applied on top, as dbt Cloud does (skip credential keys in them). Connection settings are written as literals; every credential is `{{ env_var('DBT_<ENV>_<FIELD>') }}` with no default, where `<ENV>` is the environment name upper-cased with non-alphanumerics as `_` (Production -> `DBT_PRODUCTION_PASSWORD`). When several dbt Cloud projects have an environment of the same name but not the same credentials, add the project: `DBT_<PROJECT>_<ENV>_<FIELD>`. `threads` defaults to 4.

| `connection.type` | dbt adapter, pip package | Literal settings | Credential env vars |
|---|---|---|---|
| `snowflake` | `snowflake`, `dbt-snowflake` | `account`, `database`, `warehouse`, `role` (credentials' values win), `client_session_keep_alive` when set | `_USER`; `_PASSWORD`, or for `auth_type: keypair` / `key_pair` `_PRIVATE_KEY` (PEM text) and `_PRIVATE_KEY_PASSPHRASE` (default `''`); for `auth_type: oauth` / `sso` / `externalbrowser` write `authenticator: oauth` and `token: _OAUTH_TOKEN`, and note that scheduled runs need a non-interactive login (key pair recommended) |
| `bigquery` | `bigquery`, `dbt-bigquery` | `method: service-account`, `project` (`project_id`), `location`, `priority`, `job_execution_timeout_seconds` (`timeout_seconds`), `job_retries` (`retries`), `maximum_bytes_billed`, `execution_project`, `impersonate_service_account`; `dataset` from the credentials. If `details.type` is not `service_account`, keep `method: service-account` and note that OAuth or ADC needs `method` changed | `_BIGQUERY_KEYFILE` (path to the key file) |
| `postgres`, `alloydb` | `postgres`, `dbt-postgres` | `host` (`hostname`), `port` (5432), `dbname`, `sslmode` | `_USER`, `_PASSWORD` |
| `redshift` | `redshift`, `dbt-redshift` | as Postgres, port 5439 | `_USER`, `_PASSWORD` |
| `databricks` | `databricks`, `dbt-databricks` | `host`, `http_path`, `catalog` | `_TOKEN` |
| `spark`, `apache_spark` | `spark`, `dbt-spark` | `method` (http), `host`, `port` (443), `cluster` | `_TOKEN` |
| `athena` | `athena`, `dbt-athena-community` (not pinned to dbt's minor: it versions on its own) | `s3_staging_dir`, `region_name`, `database`, `work_group`, `s3_data_dir` | `_AWS_ACCESS_KEY_ID`, `_AWS_SECRET_ACCESS_KEY` |
| `trino`, `starburst` | `trino`, `dbt-trino` | `method` (ldap), `host`, `port` (443), `database` (`catalog`) | `_USER`, `_PASSWORD` |
| `synapse` / `azure_synapse`, `fabric` / `microsoft_fabric`, `sqlserver` | `synapse` / `fabric` / `sqlserver` (`dbt-synapse`, `dbt-fabric`, `dbt-sqlserver`) | `driver` (ODBC Driver 18 for SQL Server), `server`, `port` (1433), `database` | `_USER`, `_PASSWORD`; service principal: `authentication: ServicePrincipal`, `_TENANT_ID`, `_CLIENT_ID`, `_CLIENT_SECRET` |
| `teradata` | `teradata`, `dbt-teradata` | `host` | `_USER`, `_PASSWORD` |
| `duckdb` | `duckdb`, `dbt-duckdb` | its non-secret settings | none |
| other | the type as written | its non-secret settings | `_USER`, `_PASSWORD`; mark the output for review |

Before reading the export, drop these keys at any depth (dbt Cloud masks most of them anyway): `password`, `token`, `private_key`, `private_key_passphrase`, `private_key_path`, `keyfile`, `keyfile_json`, `client_secret`, `oauth_client_secret`, `refresh_token`, `access_token`, `auth_token`, `personal_access_token`, `secret`, `api_key`, `aws_secret_access_key`, `client_cert_key`. In `extended_attributes`, skip `password`, `token`, `private_key`, `client_secret` and `keyfile_json` unless the value is itself an `env_var()`.

Two environments with the same `target_name`: the second output becomes `<target>_<env>` and `target.name` renders differently there: note it. A job whose `settings.target_name` differs from its environment's adds no output: in dbt Core `target.name` is the output name (`TARGET_NAME`).

## Environment variables

From `environment_variables/<project_id>.json` (v3: each name maps scopes `project`, `<environment name>`, `job` to `{id, value}`).

| dbt Cloud | Dagster / dbt Core |
|---|---|
| Project default, overridden per environment | The value effective in the primary environment, set in the Dagster deployment's environment; listed in `.env.example` (value only when not secret, else blank) |
| Job override (`job` scope, `job_environment_variables/<job_id>.json`) | The `dbt_cloud/env` run tag (`NAME=value`), applied by the subclass for that run only (`JOB_ENV`) |
| `DBT_ENV_SECRET_*`, credential-looking names, masked values | Name only (`CLEAR_TEXT_SECRET` when a credential-looking name was stored in clear text); a secret job override is `JOB_SECRET_OVERRIDE` (lost) |
| `DBT_ENV_CUSTOM_ENV_*` | Like any other variable |
| `DBT_CLOUD_PROJECT_ID`, `_JOB_ID`, `_ENVIRONMENT_ID`, `_ACCOUNT_ID` read by project code | Set in the job's `dbt_cloud/env` tag |
| `DBT_CLOUD_RUN_ID`, `_RUN_REASON`, `_RUN_REASON_CATEGORY`, `_PR_ID`, `_GIT_SHA`, `_GIT_BRANCH`, `_ENVIRONMENT_TYPE`, `_INVOCATION_CONTEXT` read by project code | Unset under Dagster (`env_var()` falls back to its default or fails): `DBT_CLOUD_RUNTIME_ENV` (lost); list the places |

Credential-looking names (case-insensitive substrings): `pass` (covers `password`, `passwd`, `passphrase`), `pwd`, `secret`, `token`, `api_key`, `apikey`, `access_key`, `private_key`, `credential`, `keyfile`. Look only at the project's own models and macros (not `dbt_packages/`) for `DBT_CLOUD_*` and `target.name` reads.

## Jobs

| dbt Cloud | Field | Dagster / dbt Core |
|---|---|---|
| Steps | `execute_steps[]` | One `asset_job` over the nodes the node steps select (see Steps and flags), run as one `dbt build` |
| Threads | `settings.threads` | `--threads N` in `dbt_cloud/cli_args` when it differs from the environment's |
| Target name | `settings.target_name` | Not carried (`TARGET_NAME`: same when the project never reads `target.name`, changed when it does) |
| Source freshness | `run_generate_sources: true`, or a `dbt source freshness` step | `freshness_check` per source table that has a freshness rule (`warn_after` or `error_after` with both `count` and `period`, on the source or in its `config`), narrowed by the freshness steps' `--select` / `--exclude` (default `source:*`); `evaluation: dbt` |
| Docs | `generate_docs`, `dbt docs generate` | Not run (`DOCS`), unless the user names a site folder: `dbt_docs_site` in that job (project-layout.md) |
| Schedule | `triggers.schedule` + `schedule.cron` | `cron_schedule`, `execution_timezone: UTC`, `if_running: queue`, `default_status: STOPPED` |
| Completion trigger | `job_completion_trigger_condition.condition` {`job_id`, `project_id`, `statuses`} | `event_automation`: one `run_status` trigger per status (`job_name` = the upstream job; `monitored_jobs` when it is in another code location) and a `launch_job` action (`if_running: queue`), one run per upstream run with a matching status, STOPPED (project-layout.md; library 0.10.282+, else the hand-written sensor fallback there). Eager automation instead only on request and only for success-only triggers between jobs that both select dbt assets (`EAGER_CHAIN`) |
| CI job | `job_type: ci`, `triggers.github_webhook` / `git_provider_webhook`, `run_compare_changes` | Deferred (`CI_JOB`, `ADVANCED_CI`); the CI template |
| Merge job | `job_type: merge`, `triggers.on_merge` | Deferred (`MERGE_JOB`); the deploy pipeline |
| Deferral | `deferring_environment_id`, `deferring_job_definition_id` | Not carried (`DEFERRAL`), unless the user names a store: `dbt_artifacts_store` + the enriched component's `defer_config` (project-layout.md) |
| State-aware orchestration | `job_type: adaptive`, `cost_optimization_features` with `state_aware_orchestration` or `dbt_state`, or `force_node_selection: false` (older) | `STATE_AWARE` (changed): every run builds every selected model |
| Both triggers | `triggers.schedule` and a completion trigger | Both: the `cron_schedule` and the `event_automation` (`DOUBLE_TRIGGER`) |
| Timeout | `execution.timeout_seconds` | `dagster/max_runtime` run tag (needs run monitoring) |
| Job dbt version | `dbt_version` on the job | `JOB_DBT_VERSION` (changed) |
| Job name in Dagster | `name` | `dbt_cloud_<slug>`; folder `defs/<project>/jobs/<slug>_<id>/`. When projects share job names ("Production build" in each), use `dbt_cloud_<project>_<slug>` for all of them |

## Steps and flags

Split each step with shell rules (`shlex`); drop a leading `dbt`. The command is the first word; `source freshness`, `source snapshot-freshness` (same) and `docs generate` are two words. An unbalanced quote is `STEP_UNPARSED` (lost).

| Command | Outcome |
|---|---|
| `build`, `run`, `test`, `seed`, `snapshot` | Node step: its nodes join the job's selection |
| `run-operation <macro> [--args '<yaml>']` | `dbt_command_asset` (`macro_args` when `--args` is a YAML mapping, else `extra_args: ["--args", "<text>"]`) |
| `source freshness` | `freshness_check`s (its `--select` / `--exclude` pick the sources) |
| `docs generate` | `DOCS` (lost) |
| `compile`, `ls`, `list`, `parse`, `debug`, `deps`, `clean`, `show`, `clone`, `retry` | Not run (`STEP_NOT_RUN`; the component runs `deps` / `parse` when it prepares the project) |
| anything else | `STEP_UNSUPPORTED` (lost) |

| Flag | Meaning here |
|---|---|
| `--select`, `-s`, `--models`, `-m` (several values up to the next flag, or `--select=x`) | Selection |
| `--exclude` | Selection |
| `--selector <name>` | YAML selector from `selectors.yml` |
| `--resource-type`, `--resource-types` | Restricts the step's nodes. `saved_query` / `semantic_model` / `metric` / `exposure` build nothing on dbt Core: `SEMANTIC_LAYER` |
| `--vars`, `--target`/`-t`, `--threads`, `--warn-error-options`, `--indirect-selection`, `--event-time-start`, `--event-time-end` (take a value) | Carried in `dbt_cloud/cli_args` (`--target` is dropped: `TARGET_FLAG_DROPPED`) |
| `--generate-info-schema`, `--write-catalog`, `--log-*`, `--quiet`, `--debug`, `--no-use-colors` | Change only what dbt prints or writes beside the build (the first two are not dbt Core flags): dropped, said in the header, no code |
| `--full-refresh`/`-f`, `--fail-fast`/`-x`, `--warn-error`, `--empty`, `--store-failures`, `--no-partial-parse` | Carried in `dbt_cloud/cli_args` |
| `--state`, `--defer-state` (value), `--defer`, `--favor-state`, `--no-defer` | State: the job is deferred (`STATE_SELECTION`) |
| a selection method `state:`, `result:`, `source_status:` (also after `+`, `@` or `,`) | State: deferred |
| anything else | `FLAG_UNKNOWN` (lost) |

Carried flags: only those every node step has are kept (as flag-value pairs); the others are `STEP_FLAGS_DROPPED` (lost), because they would apply to the whole merged build.

**One selection or a list of keys.** Build a candidate `dbt_selection` from the node steps, then keep it only if it selects exactly what the steps did:
- one node step: its `--select` (space-separated terms are a union), `--exclude`, `--selector` as written; a `test` step adds `,resource_type:test` to each select term, `run` adds `,resource_type:model`, `seed` adds `,resource_type:seed`, `snapshot` adds `,resource_type:snapshot` (a `build` step adds nothing);
- a step with no `--select` selects everything (`fqn:*`);
- several node steps: the union of their select terms with the one `--exclude` they use (`dbt_selection` has a single exclude) and no `--selector`; drop the resource-type suffix when the steps together cover every type of the same terms: `run --select X` + `test --select X` is `select: X`; `dbt seed` + `dbt build --exclude tag:weekly` is `select: "fqn:*"`, `exclude: tag:weekly` when no seed has the tag.

Accept the candidate when `dbt ls --select <candidate select> --exclude <candidate exclude>` gives the same unique ids as the union of each step's own `dbt ls`. Otherwise (different excludes that do not reduce to one, several `--selector` steps, resource types one selection cannot express) list the resolved keys and record `SELECTION_RESOLVED` with the reason.

## Asset and check keys

The default dagster-dbt key of a model, seed or snapshot depends on the project's configuration:

| Node | Key |
|---|---|
| no custom schema | `<name>` |
| `schema` / `+schema` configured | `<custom schema>/<name>`: `+schema: staging` gives `staging/stg_orders` |
| a versioned model | the alias in place of the name: `dim_station_v1` |

So most real projects have two-part keys, and `asset_keys`, `asset_check_keys` and `deps` must use them. Read the keys from `dg list defs --json`, never guess them. (`dbt_selection` needs no keys.) A source table is `<source_name>/<table_name>`; a test attached to one model is the check `<model key>:<test name>`. Source tests and singular tests on several models have no single asset: dagster-dbt runs them inside the build and reports them as observations (`TESTS_NOT_CHECKS`). Unit tests also run in the build and are not checks. If the project overrides the translator (a subclass or `translation:` in the component), use its keys.

## Run statuses

| dbt Cloud code | Meaning | Dagster run status (`dg.DagsterRunStatus`) |
|---|---|---|
| 1, 2, 3 | queued, starting, running | n/a |
| 10 | success | `SUCCESS` |
| 20 | error | `FAILURE` |
| 30 | cancelled | `CANCELED` |

A completion trigger with no `statuses` means success only.
