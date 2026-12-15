# Open gaps for the components (handoff, gaps only)

Checked on `dagster-community-components` **0.10.231** and `dagster-dbt` **0.29.33** (2026-12-14). Each gap was searched with `dagster-component search "<words>" --json` before it was listed here. Each row says what the converter does today and which report difference code would shrink or go away once the gap is filled. Rows 1 to 8 are asks for the components repo. Rows U1 to U3 are for upstream Dagster / dagster-dbt and are listed so nobody re-discovers them.

## Open: components repo

| # | Component | Ask | Resolves | Today |
|---|---|---|---|---|
| 1 | `asset_job` | Add a `dbt_selection` field: `select` / `exclude` / `selector`, plus the defs path of a `DbtProjectComponent`. It would be resolved at definitions load time against that component's manifest (`dagster_dbt.build_dbt_asset_selection`, with the selected tests as checks), with dbt's indirect exclusion (see U1). | `SELECTION_RESOLVED`: dbt Cloud evaluated a job's selection on every run, so a new model tagged `finance` joined the finance job without anyone touching it. | The selection is resolved at conversion time into `asset_keys` + `asset_check_keys`. `validate` gate 3 fails on drift, and you convert again. |
| 2 | new: dbt artifact store (e.g. `dbt_artifacts_store`) | After a successful run of a chosen job, upload `target/manifest.json` (and `run_results.json`) to S3 / GCS / ADLS. Before a run, download them to a path that `DbtProjectComponent.project.state_path` points at. One "production state" per deployment. (Searched: "dbt manifest artifacts", "dbt state defer": no component. Using the state once it is on disk is covered: `enriched_dbt_project.defer_config` and dagster-dbt's `DbtProject(state_path=...)`. Moving it there is the gap.) | `STATE_SELECTION`, `DEFERRAL`, and the slim-CI template (`ci/dbt-slim-ci.yml` needs a production manifest). dbt Cloud kept these artifacts for you. Dagster keeps none between runs, and Serverless runs are ephemeral. | Jobs that use `state:` / `result:` / `--defer` are deferred. The CI template tells the user to publish the manifest themselves. |
| 3 | new: dbt docs publisher (e.g. `dbt_docs_site`) | Run `dbt docs generate` for a project (profiles.yml, target) and upload `target/index.html`, `manifest.json` and `catalog.json` to object storage as a static site. The URL could feed `enriched_dbt_project.dbt_docs_url`. (Searched: "dbt docs": only `enriched_dbt_project`, which links to a docs site but does not build one.) | `DOCS` (generate docs / the hosted dbt docs site). | Reported as having no equivalent. `dbt docs generate` in CI is left to the user. |
| 4 | `freshness_check` | (a) Read `loaded_at_field`, `loaded_at_query`, `filter` and the warn/error thresholds straight from a dbt manifest (`dbt_source: <source>.<table>` plus a project), or (b) a `dbt` evaluation mode that runs `dbt source freshness --select source:<x>` with the project's profiles.yml and reads `sources.json`. | `FRESHNESS_QUERY` (sources with `loaded_at_query` are not checked). It also removes the second credential path: today a SQLAlchemy URL sits beside profiles.yml, and adapters without a SQLAlchemy dialect cannot be checked. Mode (b) also avoids opening the warehouse from a second client while dbt writes, which is what collided on DuckDB's single writer in testing. | Sources with `loaded_at_field` only, through one `DBT_FRESHNESS_SQLALCHEMY_URL_<PROJECT>`. Thresholds are copied in at conversion time. |
| 5 | `cron_schedule`, `event_automation` | `if_running: queue \| skip \| allow` (default `allow`): look up runs of the target job that are in progress, then skip the tick, or launch the run behind a per-job tag concurrency key. | `NO_OVERLAP`: dbt Cloud never ran two runs of one job at once. A tag concurrency limit is an instance setting (`run_queue.tag_concurrency_limits`), which no component can set. | Reported. The user adds a run-queue limit on the `dbt_cloud/job_id` tag. |
| 6 | `dbt_command_asset` | A `profile` field (`--profile`), next to `profiles_dir` and `target`. | Run-operations in projects whose `dbt_project.yml` profile name was made unique by the converter (two dbt Cloud projects using the same profile name). | Written as `extra_args: ["--profile", <name>]`. Works, but is easy to miss. |
| 7 | `event_automation` | `when` conditions on a job in **another code location** (`monitor_all_code_locations` or cross-location `monitored_jobs`). | `COMPLETION_TRIGGER` across projects (fixture job 2010) once projects are split into code locations. | One code location for the whole account, so every trigger is local. |
| 8 | `asset_job` | A `tags_from_env` (or templated tags) option, so a job's run tags can come from the deployment's environment (one value per Dagster deployment). | `JOB_SECRET_OVERRIDE` in part: dbt Cloud let a job override an environment variable, including a secret. Secrets must never be written into tags, so the ask is only to name the env var that holds a per-job value and resolve it at launch. | Reported as lost. |
| 9 | `asset_job` | An `asset_checks: all \| listed` option (default `all`). With `listed`, the job selects `AssetSelection.assets(...).without_checks()` plus exactly the `asset_check_keys`. | `CHECKS_ADDED`: dbt Cloud's `dbt build --exclude tag:weekly` does not run the `relationships` test from `orders` to the excluded `customers`, but the converted job does (found by running it on a fresh DuckDB: the test failed because `customers` did not exist). | Reported per job, with the added tests named. |

## Open: upstream (Dagster / dagster-dbt), for the record

| # | Where | Finding | Workaround here |
|---|---|---|---|
| U1 | `dagster_dbt.utils.select_unique_ids` | It keeps tests that have an excluded parent. `dbt ls --exclude tag:weekly` drops the `relationships` test from `orders` to the excluded `customers` model (indirect exclusion); `select_unique_ids` keeps it. The converted job then ran a test whose parent it never built, and failed on a fresh database. | `Resolver.unique_ids` removes tests with an excluded parent (test: `test_nightly_selection_resolved_by_dbt`). |
| U2 | `DbtProjectComponent` | `cli_args` templating cannot read run tags, so per-job flags (`--full-refresh`, `--vars`) need a subclass. | `DbtCloudProjectComponent` (`get_cli_args` / `execute` overrides, with an allowlist). |
| U3 | Dagster run tags | A JSON list stored as a run tag value comes back re-serialized and fails `json.loads` in `execute`. | Tags are shell-style strings parsed with `shlex`. |

## Already covered by the registry (no ask)

- **Job notifications** (`NOTIFICATIONS`): `event_automation` has `slack`, `email`, `webhook` and `pagerduty` actions on run status. They are not converted, because dbt Cloud notifications are not part of the job export. MIGRATION.md points to these actions.
- **Merge jobs** (`MERGE_JOB`): `automation_condition_applicator` preset `on_deploy_if_code_changed`.

## Not component gaps

The Semantic Layer APIs, dbt Explorer, the dbt Cloud IDE and dbt Cloud run history are hosted dbt Cloud services. No Dagster component replaces them, and the report says so.

## Closed

None yet.
