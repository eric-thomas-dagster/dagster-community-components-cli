# Difference codes

Each converted or deferred job lists its differences in its fact sheet and its YAML header, as `CODE (kind): detail`. Kinds:

- **same**: stated for the record; the Dagster job does the same thing.
- **changed**: it works, but someone who knew the dbt Cloud job would notice.
- **lost**: the feature is gone; say what to use instead, if anything.

A job with a `lost` difference is JUDG: a person confirms the replacement before the unit is closed. dbt Core runs the same project in every case; these are about what dbt Cloud did around it.

## Contents

- [Job routing](#job-routing)
- [Selection and steps](#selection-and-steps)
- [Job settings](#job-settings)
- [Project and account](#project-and-account)

## Job routing

| Code | Kind | What to write |
|---|---|---|
| `CI_JOB` | lost | CI jobs built `state:modified+` into a temporary schema on each PR, deferring to production, then dropped it. Dagster has no such job: the git provider's CI running dbt Core (the CI template in project-layout.md) plus Dagster+ branch deployments. Deferred. |
| `ADVANCED_CI` | lost | "Compare changes" (row and column diffs against production). No equivalent. |
| `MERGE_JOB` | changed | Ran when a PR merged. In Dagster the merge deploys the code; to rebuild models whose SQL changed, an `automation_condition_applicator` rule with `preset: on_deploy_if_code_changed` (dagster-dbt sets each model's code version from its SQL). Rebuilds the changed models only, not their children. Deferred. |
| `STATE_SELECTION` | lost | `state:`, `result:`, `source_status:`, `--defer`, `--state` need a comparison manifest on disk, and Dagster keeps no dbt artifacts between runs. Publish the production `manifest.json` and download it before the job (`dbt_artifacts_store` with `download_at_load`, then `state_path` on the dbt component), or select statically. Deferred until that store exists and the job is shown to select what dbt Cloud did. |
| `DEFERRAL` | changed | Unselected parents resolved to another environment's relations; the converted job builds against its own target only. To defer again: publish that environment's manifest with `dbt_artifacts_store` (a store URL the user names) and set `defer_config: {state_path, defer: true}` on the enriched component (applies to every job of the project; the state is as of the last upload). |
| `STATE_AWARE` | changed | dbt Cloud skipped models whose code and data had not changed; the converted job builds every selected model each time. The result is the same; warehouse cost and run time go up, so say so and ask. Ways to keep it: dbt State with dbt v2, a separate dbt product, plus the library's `dbt_state_reuse_patch` so reused models count as materialized; or Dagster declarative automation, which runs an asset when its inputs changed. |
| `DOUBLE_TRIGGER` | same | The job had a schedule and a completion trigger, so it ran on both; the Dagster job has both. Often a leftover: ask whether both are wanted. |
| `UPSTREAM_NOT_CONVERTED` | lost | The job that triggered this one is not converted (deferred, deleted, or in a project out of scope), so nothing triggers it. Say which and why. |

## Selection and steps

| Code | Kind | What to write |
|---|---|---|
| `DBT_SELECTION` | same | The job keeps its dbt selection as `asset_job` `dbt_selection` (`select`, `exclude`, `selector`, `project`). dbt's selector evaluates it against the manifest when definitions load (each deploy or reload), so a model added later that matches joins the job; dbt Cloud evaluated it at the start of each run. `path:` and `file:` terms are evaluated against the dbt project directory. dbt's indirect exclusion applies (a test with an excluded parent is left out). |
| `SELECTION_RESOLVED` | changed | The steps could not be one selection, so the keys are listed; give the reason. A model added later is not in the job until someone updates the list (acceptance check 3 fails when it drifts). |
| `RUN_AS_BUILD` | changed | dagster-dbt runs `dbt build`: a `dbt run` job also runs the selected models' tests as asset checks, and a failing test skips that model's children in the same run. |
| `STEPS_MERGED` | changed | Several node steps run as one `dbt build` over the union, in dependency order; dbt Cloud ran them step by step (all seeds, then all models, then all tests). |
| `TEST_ONLY` | same | A test-only job runs the selected checks without materializing their models. |
| `CHECKS_ADDED` | same | A test dbt Cloud left out (an excluded parent) is left out here too with `dbt_selection`; with listed keys use `asset_checks: listed` and list exactly dbt's tests. Name the tests left out. |
| `TESTS_NOT_CHECKS` | changed | Source tests, singular tests on several models, and unit tests have no asset check: dbt runs them inside the build and Dagster records them as observations, not checks. |
| `EMPTY_SELECTION` | changed | A step selects nothing in the project as it is now. |
| `SELECTION_ERROR` | lost | dbt could not evaluate a step's selection; that step is not converted. |
| `STEP_FLAGS_DROPPED` | lost | A flag only some steps had would apply to the whole merged build, so it is dropped. |
| `FLAG_UNKNOWN` | lost | A flag outside the tables in mapping.md is not carried. |
| `STEP_UNPARSED` | lost | The step could not be split into words (unbalanced quotes). |
| `STEP_NOT_RUN` | changed | `compile`, `ls`, `deps`, `parse`, `debug` and similar are not node builds; `deps` and `parse` happen when the component prepares the project. |
| `STEP_UNSUPPORTED` | lost | Any other command. |
| `RUN_OPERATION` | same / changed | `run-operation` is a `dbt_command_asset` in the same job. After node steps: `deps` on those nodes (same). Before them: no ordering in Dagster unless the models get `deps` on the macro asset (changed). |
| `DOCS` | lost | "Generate docs" fed Explorer and the hosted docs site. Dagster's catalog shows descriptions, columns, SQL, lineage and test results; for the docs site, add `dbt_docs_site` to the job (a site folder the user names; then the kind is changed: docs site yes, Explorer no) or run `dbt docs generate` in CI and host `target/`, and set `dbt_docs_url` on the enriched component to its public URL. |
| `SOURCE_FRESHNESS` | same / changed | One `freshness_check` per source table with `evaluation: dbt`: dbt applies `loaded_at_field` / `loaded_at_query`, the filter and `warn_after` / `error_after` through the project's own profile. Non-blocking, as the checkbox was (same). An explicit `dbt source freshness` step stopped the job on an error (changed, unless you set `blocking: true`). |
| `FRESHNESS_NONE` | same | "Run source freshness" was on, but no source has a freshness rule, so dbt checked nothing. No check is written. |
| `FRESHNESS_METADATA` | same | No `loaded_at_field` / `loaded_at_query`: dbt's warehouse-metadata freshness, as in dbt Cloud; on an adapter without it the check fails. |

## Job settings

| Code | Kind | What to write |
|---|---|---|
| `FULL_REFRESH` | same | `--full-refresh` in the `dbt_cloud/cli_args` run tag. |
| `JOB_ENV` | same | Job-level overrides in the `dbt_cloud/env` run tag, applied by the subclass for that run. `DBT_CLOUD_PROJECT_ID` / `_JOB_ID` / `_ENVIRONMENT_ID` / `_ACCOUNT_ID` there too when project code reads them. |
| `JOB_SECRET_OVERRIDE` | lost | A job-level override of a secret is not exported; every run shares the deployment's value. If it must differ, run that job from a separate deployment or code location with its own value. Never put it in a tag. |
| `TARGET_NAME` | same / changed | dbt Cloud let a job set `target.name`; in dbt Core it is the output name. Same when the project never reads `target.name`, changed when it does (list the places: `grep -rnE "target\.name|generate_schema_name_for_env" models macros`; that dbt macro uses `target.name` to decide the schema, so a different output name writes to different schemas). |
| `TARGET_FLAG_DROPPED` | changed | `--target` in a step is not carried; each Dagster deployment picks its output with `DBT_TARGET`. |
| `TIMEOUT` | same | `dagster/max_runtime` run tag (seconds); needs run monitoring on the instance. |
| `NO_OVERLAP` | changed | dbt Cloud never ran two runs of one job at once. Schedules and triggers queue with the `if_running/job: <job>` tag; add once to the instance: `run_queue.tag_concurrency_limits: [{key: if_running/job, value: {applyLimitPerUniqueValue: true}, limit: 1}]`. |
| `RERUN` | same | "Rerun from failure" is Dagster's "Re-execute from failure". |
| `JOB_DBT_VERSION` | changed | A job-level dbt version; the project runs one dbt Core version. |
| `SCHEDULE_MINUTE` | changed | The definition gives hours or an interval but no minute; dbt Cloud chose one. The converted cron uses minute 0. Ask for the exact time, or read it from the job's run history. |
| `SCHEDULE` / `SCHEDULE_INVALID` | same / lost | The cron runs in UTC (dbt Cloud schedules are UTC), created STOPPED. A cron Dagster cannot parse is lost: ask for the intended schedule. |
| `COMPLETION_TRIGGER` | same | The completion trigger (`event_automation`) launches the job once per upstream run that ends with one of the trigger's statuses. |
| `EAGER_CHAIN` | changed | Only on request: an eager automation rule runs the job's assets when the upstream assets update, not once per upstream run; never after a failed upstream run; automation runs carry no job tags. |
| `MANUAL` | changed | No schedule and no trigger: the UI or an external caller through the API ran it. Point that caller at Dagster. |

## Project and account

| Code | Kind | What to write |
|---|---|---|
| `SEMANTIC_LAYER` | lost | The MetricFlow query APIs (JDBC, GraphQL, BI integrations) are a dbt Cloud service. The semantic models stay in the project; the enriched fallback attaches them as metadata. Nothing in Dagster answers Semantic Layer queries. |
| `MESH` | changed | Cross-project `ref`s: dbt Cloud resolved them from the other project's last production run. Here the enriched component's `upstream_projects` resolves them with dbt-loom, from the other project's files (or a published manifest), and the models depend on the other project's assets. The upstream state is as of the deploy, not of the last run. dbt Cloud also limited `ref`s to `access: public` models: check that this still holds. |
| `MESH_UNRESOLVED` | lost | Neither the repository nor a manifest of the other project is available, so dbt Core cannot parse this one. Deferred. Ask for either. |
| `FUSION_ENGINE` | changed | Jobs ran on the Fusion engine; dbt Core runs them now. Slower parsing; anything Fusion-only is named. Alternative: run Fusion through dagster-dbt (mapping.md). |
| `DBT_VERSION` | changed | The environment used a release track; one version is pinned. Say which, why, and what it reads differently. |
| `CI_WRITES_PRODUCTION` | changed | `generate_schema_name` ignores the target schema for some models, and CI uses the production database: a pull request run would write to production tables. Say it at the top of the report and of the CI template. |
| `LOCAL_RUN_PARTIAL` | changed | Some models could not run on the local database; list them. Their first real check is on the scratch target. |
| `DBT_CLOUD_RUNTIME_ENV` | lost | Code reads `DBT_CLOUD_RUN_ID`, `DBT_CLOUD_PR_ID` or similar, unset under Dagster. |
| `CLEAR_TEXT_SECRET` | changed | A credential-looking variable was stored in clear text; it is treated as a secret (name kept, value not). |
| `DBT_VERSION_UNIFIED` | changed | Projects ran different dbt minor versions; the Dagster project pins the newest one. |
| `EXPLORER` | lost | dbt Explorer. Dagster's catalog, lineage and Insights cover part of it; the enriched fallback shows exposures as assets. |
| `IDE` | lost | The dbt Cloud IDE and development environments; developers run dbt Core locally. |
| `NOTIFICATIONS` | changed | Not in the job export. Dagster+ alert policies, or `event_automation` with `slack` / `email` / `teams` / `webhook` / `pagerduty` / `opsgenie` actions on the job's run status (`run_status` `FAILURE` for "on failure", `SUCCESS` for "on success"). |
| `RUN_HISTORY` | lost | Run history stays in dbt Cloud. |
| `RUN_SLOTS` | changed | Account run slots become Dagster run-queue limits. |
