# Open gaps for the components (handoff, gaps only)

Re-checked 2026-12-14 against `dagster-community-components` **0.10.233** (released) and templates main (unreleased: #233). Every components-repo row (1 to 9) is now done in the registry. Rows 5, 6 and 9 are adopted by the converter (pin `>=0.10.233`). Rows 1 and 4b wait for the next release. Rows 2, 3, 7 and 8 are not adopted, each for the reason given. The original asks are kept under **Closed** for their evidence.

## Open: components repo

None. What is left is converter adoption:

| # | Registry change | Converter status |
|---|---|---|
| 1 | `asset_job` `dbt_selection` (templates #233, unreleased) | **Adopt with the next release:** write `dbt_selection: {select, exclude, selector, project}` instead of the resolved `asset_keys` / `asset_check_keys`. `SELECTION_RESOLVED` then goes away, and `validate` gate 3 no longer needs to check drift. The resolution runs dagster-dbt's selection against the loaded manifest. A test with an excluded parent is dropped (the registry enforces dbt's indirect exclusion, so U1's workaround moves there). Run on dbt-duckdb in templates #233. |
| 4b | `freshness_check` `evaluation: dbt` (templates #233, unreleased) | **Adopt with the next release:** `evaluation: dbt` with `dbt_source`, `dbt_project_dir` and `dbt_profiles_dir` replaces the `DBT_FRESHNESS_SQLALCHEMY_URL_<PROJECT>` credential. Sources with `loaded_at_query` (`FRESHNESS_QUERY`) can then be checked, and the check runs through dbt's own adapter. |
| 2, 3 | `dbt_artifacts_store`, `dbt_docs_site` (templates #214, in 0.10.233) | **Not adopted.** Both need an object-storage URL (S3 / GCS / ADLS) that the dbt Cloud export does not carry. Writing a placeholder would give a project that fails at run time. The report keeps `STATE_SELECTION` / `DEFERRAL` / `DOCS` and names these components. Jobs with `state:` / `--defer` stay deferred. |
| 7 | `event_automation` `monitor_all_code_locations` / cross-location `monitored_jobs` (templates #211, in 0.10.233) | **Not needed yet.** The converter writes one code location for the whole account, so every trigger is local. Use it once projects are split into code locations. |
| 8 | `asset_job` `tags_from_env` (templates #213, in 0.10.233) | **Not adopted for `JOB_SECRET_OVERRIDE`.** Tag values are visible in the UI, so a secret must never go there. A non-secret job override already goes in the `dbt_cloud/env` tag. The difference stays `lost` for secrets. |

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

| # | Ask | Registry | Converter |
|---|---|---|---|
| 1 | `asset_job` `dbt_selection` resolved at load | templates #233 (unreleased) | adopt with the next release (above) |
| 2 | `dbt_artifacts_store` | templates #214 (0.10.233) | not adopted: no storage URL in the export |
| 3 | `dbt_docs_site` | templates #214 (0.10.233) | not adopted: no storage URL in the export |
| 4a | `freshness_check` `dbt_source` + `dbt_manifest_path` | templates #205 (0.10.233) | superseded by 4b once released |
| 4b | `freshness_check` `evaluation: dbt` (`dbt source freshness`, `sources.json`) | templates #233 (unreleased) | adopt with the next release (above) |
| 5 | `cron_schedule` / `event_automation` `if_running: allow \| skip \| queue` | templates #209, #211 (0.10.233) | **adopted**: the schedule and the trigger's `launch_job` write `if_running: queue`, and `NO_OVERLAP` names the instance limit on `if_running/job` |
| 6 | `dbt_command_asset` `profile` | templates #205 (0.10.233) | **adopted**: run-operations write `profile:` instead of `extra_args: [--profile, ...]` |
| 7 | `event_automation` cross-location `when` | templates #211 (0.10.233) | not needed while there is one code location |
| 8 | `asset_job` `tags_from_env` | templates #213 (0.10.233) | not used for secrets (visible tags) |
| 9 | `asset_job` `asset_checks: all \| listed` | templates #213 (0.10.233) | **adopted**: a job with `CHECKS_ADDED` is written `asset_checks: listed`. The difference is now `same`; the test left out is named |
| U1 | `select_unique_ids` keeps a test with an excluded parent | the registry's `dbt_selection` drops it (templates #233). dagster-dbt 0.29.33 with dbt-core 1.12.8 already dropped it in the #233 test project | `Resolver.unique_ids` keeps its workaround until row 1 is adopted |

### The original asks (for the evidence)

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

