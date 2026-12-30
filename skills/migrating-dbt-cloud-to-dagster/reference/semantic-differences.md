# Semantic differences: every code in the report

Each converted or deferred job in `MIGRATION.md` lists differences with a code and a kind:

- **equivalent** (`same`): stated for the record. The Dagster job does the same thing.
- **behaves differently** (`changed`): it works, but someone who knew the dbt Cloud job would notice the difference.
- **no Dagster equivalent** (`lost`): the feature is gone. The text says what to use instead, if anything.

A job whose differences include a `lost` one is classed JUDG: a person confirms the replacement before the unit is closed.

dbt Core runs the same project in every case. These differences are about what dbt Cloud did around the project.

## Job routing

| Code | Kind | What happens |
|---|---|---|
| `CI_JOB` | lost | dbt Cloud CI jobs ran on pull requests. Each run built the modified models (`state:modified+`) into a temporary schema, deferred to production artifacts, posted a status check and dropped the schema afterwards. Dagster has no such job. Use your git provider's CI running dbt Core (`ci/dbt-slim-ci.yml`, a template), plus Dagster+ branch deployments for the orchestration side. The job is deferred. |
| `ADVANCED_CI` | lost | "Compare changes" (row and column diffs of the PR against production) is a dbt Cloud feature. No equivalent. |
| `MERGE_JOB` | changed | The job ran when a PR merged. In Dagster the merge deploys the new code. To rebuild the models whose SQL changed, add an `automation_condition_applicator` rule with `preset: on_deploy_if_code_changed` (dagster-dbt sets each model's `code_version` from its SQL). This rebuilds the changed models only, not their children. The job is deferred. |
| `STATE_SELECTION` | lost | `state:`, `result:`, `source_status:`, `--defer`, `--state`. dbt Core needs the comparison manifest on disk, and Dagster keeps no dbt artifacts between runs (Serverless runs are ephemeral). dbt Core and dagster-dbt both support state once the manifest is there (`DbtProject(state_path=...)`; the enriched component's `defer_config: {state_path, defer, favor_state}` adds `--state` / `--defer` / `--favor-state`). So publish the production `manifest.json` from the production job and download it before this job, or select statically. The job is deferred. |
| `DEFERRAL` | changed | The job deferred to another environment, so unselected parents resolved to that environment's relations. The converted job builds against its own target only. To defer again, publish the deferred-to environment's `manifest.json` and set `defer_config: {state_path: ...}` on the project's component (switch it to `DbtCloudEnrichedProjectComponent`); it applies to every job of that component. |
| `STATE_AWARE` | changed | The job skipped models whose code and data had not changed. The converted job builds every selected model each time: same result, more warehouse cost and time. To keep it: dbt State with dbt v2 (a separate dbt product) plus the registry's `dbt_state_reuse_patch`, or Dagster declarative automation. "If the environment has it on" means the job follows an environment setting that the export does not show: ask. |
| `NOT_IN_FILES` | lost | Input from Terraform or YAML: a value the job needs is not in the files (a variable with no value, for example). Ask for it, or use an Admin API export. |
| `DOUBLE_TRIGGER` | same | The job has a schedule and a completion trigger, and the Dagster job has both. Often left over: ask whether both are wanted. |
| `SCHEDULE_OFF` | same | The job has a cron but its schedule is off, so no schedule is created. |
| `SCHEDULE_MINUTE` | changed | Terraform gives the hours but no minute (dbt Cloud picks one). The cron uses minute 0: ask for the exact time. |
| `UPSTREAM_NOT_CONVERTED` | lost | The job that triggered this one is not converted (deferred, or in another project), so nothing triggers it. |

## Selection and steps

| Code | Kind | What happens |
|---|---|---|
| `DBT_SELECTION` | same | The job keeps its dbt selection as `asset_job` `dbt_selection: {select, exclude, selector, project}` (registry 0.10.234; `path:` / `file:` terms since 0.10.235, evaluated against the dbt project directory). dbt's selector evaluates it against the project's manifest whenever definitions load (each deploy or code location reload), so a model added later that matches joins the job without converting again; dbt Cloud evaluated it at the start of each run. The converter writes it only when one selection, evaluated the way the registry does, gives exactly the assets and tests the job's steps selected (checked at conversion time); several steps merge into one selection when they can (`dbt run` + `dbt test --select tag:finance` is `select: tag:finance`). The registry also applies dbt's indirect exclusion (a test with an excluded parent is left out). |
| `SELECTION_RESOLVED` | changed | The steps could not be written as one dbt selection, so dbt's selector resolved them at conversion time into a fixed asset list. The reason is in the text: steps with different `--exclude` (the field has one global exclude), per-step resource types that one selection cannot express, or several steps with `--selector`. dbt Cloud evaluated the selection on every run. A model added later that matches is not in the job until you convert again, and `validate` gate 3 fails when the list drifts. |
| `RUN_AS_BUILD` | changed | dagster-dbt runs `dbt build` on the selected nodes. A `dbt run` job therefore also runs the selected models' tests (as asset checks), and a failing test skips that model's children in the same run. |
| `STEPS_MERGED` | changed | Several node steps run as one `dbt build` over the union of their selections, in dependency order. In dbt Cloud they ran step by step: all seeds, then all models, then all tests. |
| `TEST_ONLY` | same | A test-only job runs the selected asset checks without materializing their models. |
| `CHECKS_ADDED` | same | A test dbt Cloud left out of a job (typically because another parent was excluded) would run in Dagster, since a job that selects an asset runs all of its checks. A job with `dbt_selection` leaves it out because the registry applies dbt's indirect exclusion (0.10.234). A job that lists keys (`SELECTION_RESOLVED`) is written with `asset_checks: listed` (registry 0.10.233): the assets run without their own checks, plus exactly the tests dbt selected. The report names the tests left out. |
| `TESTS_NOT_CHECKS` | changed | Source tests, unit tests, and singular tests on several models, have no asset check. dbt runs them inside the build, and Dagster records them as observations, not checks. |
| `EMPTY_SELECTION` | changed | A step selects nothing in the project as it is now. |
| `SELECTION_ERROR` | lost | dbt could not evaluate a step's selection. That step is not converted. |
| `STEP_FLAGS_DROPPED` | lost | A flag that only some steps used would apply to the whole merged build, so it is dropped. |
| `FLAG_UNKNOWN` | lost | A flag the converter does not recognize is not carried. |
| `STEP_UNPARSED` | lost | The step could not be split into words, for example because of unbalanced quotes. |
| `STEP_NOT_RUN` | changed | `compile`, `ls`, `deps`, `parse`, `debug` and similar steps are not node builds. `deps` and `parse` happen anyway when the component prepares the project. |
| `STEP_UNSUPPORTED` | lost | Any other command. |
| `RUN_OPERATION` | same / changed | `run-operation` becomes a `dbt_command_asset` in the same job. If the step came after node steps, the asset depends on those nodes. If it came before them, there is no ordering in Dagster: add `deps` on the macro asset if the models need it first. |
| `DOCS` | lost | "Generate docs" fed dbt Explorer and the hosted docs site. Dagster's catalog shows descriptions, columns, SQL, lineage and test results. For the dbt docs site, run `dbt docs generate` in CI and host `target/` yourself, then set `dbt_docs_url` on the enriched component so each asset links to its docs page. |
| `SOURCE_FRESHNESS` | same / changed | Each source with a freshness rule becomes one `freshness_check` asset check with `evaluation: dbt` (registry 0.10.234): it runs `dbt source freshness --select source:<source>` with the project's own profiles.yml, so dbt applies `loaded_at_field` or `loaded_at_query`, the filter, and `warn_after` (WARN) / `error_after` (ERROR) exactly as in dbt Cloud, through the project's adapter (no second warehouse credential). The check runs with the job and does not block. The checkbox did not stop dbt Cloud jobs either (same). An explicit `dbt source freshness` step did stop them on an error (changed). |
| `FRESHNESS_NONE` | same | Source freshness was on, but no selected source has a freshness rule, so dbt checked nothing. No check is written. |
| `FRESHNESS_METADATA` | same | A source with a freshness rule but no `loaded_at_field` / `loaded_at_query` uses dbt's warehouse-metadata freshness, as in dbt Cloud. On an adapter without it, dbt gives no result and the check fails. |

## Projects

| Code | Kind | What happens |
|---|---|---|
| `MESH` | changed | The project refers to models of another dbt project (`ref('other', 'model')`). dbt Cloud resolved them from the other project's last production run. Here the enriched component's `upstream_projects` resolves them with dbt-loom from that project's files, as of the deploy, and the models depend on the other project's assets. |
| `MESH_UNRESOLVED` | lost | The other project is not available, so dbt Core cannot read this one, and its jobs are deferred. Pass the other project's `--dbt-project`, or its manifest with `--upstream-manifest NAME=PATH`. |
| `FUSION_ENGINE` | changed | Jobs ran on the Fusion engine; dbt Core runs them now. dagster-dbt can run the Fusion executable (`dbtf` on PATH) instead, but not for a project that refers to other dbt projects. |
| `DBT_VERSION` | changed | The environment names a release track or no version. dbt Core is pinned to the minor that parsed the project here. Ask which version a recent run used, and pin that one. |
| `CI_WRITES_PRODUCTION` | changed | The project's `generate_schema_name` gives some models a schema without the target's schema in it. If CI uses the production database, a pull request run writes to production tables. Check it before the first CI run. |

When two projects have a model of the same name, or one reads another's models, **every** project gets the same key rule (`translation.key`): `<dbt project>/<model>`. Sources keep `<source>/<table>`.

## Job settings

| Code | Kind | What happens |
|---|---|---|
| `FULL_REFRESH` | same | `--full-refresh` is applied through the `dbt_cloud/cli_args` run tag. |
| `JOB_ENV` | same | Job-level environment variable overrides go in the `dbt_cloud/env` run tag, which `DbtCloudProjectComponent` applies for that run. Values of `DBT_CLOUD_PROJECT_ID` / `JOB_ID` / `ENVIRONMENT_ID` / `ACCOUNT_ID` are set there too, when the project's code reads them. |
| `JOB_SECRET_OVERRIDE` | lost | A job-level override of a secret is not exported, and every Dagster run shares the deployment's value. |
| `TARGET_NAME` | same / changed | dbt Cloud let a job set its own `target.name`. In dbt Core `target.name` is the profiles.yml output name. This is "same" when the project never reads `target.name`, "changed" when it does (the places are listed). |
| `TARGET_FLAG_DROPPED` | changed | `--target` in a step is not carried. Each Dagster deployment picks the output with `DBT_TARGET`. |
| `TIMEOUT` | same | `dagster/max_runtime` run tag. It needs run monitoring on the Dagster instance. |
| `NO_OVERLAP` | changed | dbt Cloud never ran two runs of one job at once. The schedule and the completion trigger launch with `if_running: queue` (run tag `if_running/job: <job>`); add the instance run-queue limit `run_queue.tag_concurrency_limits: [{key: if_running/job, value: {applyLimitPerUniqueValue: true}, limit: 1}]` once and a new run waits, as in dbt Cloud. |
| `RERUN` | same | "Rerun from failure" becomes Dagster's "Re-execute from failure". |
| `JOB_DBT_VERSION` | changed | A job-level dbt version override. The project runs one dbt Core version. |
| `SCHEDULE` / `SCHEDULE_INVALID` | same / lost | The cron runs in UTC (dbt Cloud schedules are UTC) and is created STOPPED. |
| `COMPLETION_TRIGGER` | same | An `event_automation` run-status sensor launches this job when the upstream Dagster job ends with the same statuses. |
| `EAGER_CHAIN` | changed | With `--chaining eager` the trigger is an asset automation rule. The job runs when the upstream assets update, not once per upstream run, and automation runs carry no job tags. |
| `MANUAL` | changed | The job had no schedule and no trigger, so something called it: the UI, or an external orchestrator through the API. Point that caller at Dagster. |

## Project and account

| Code | Kind | What happens |
|---|---|---|
| `SEMANTIC_LAYER` | lost | The MetricFlow query APIs (JDBC, GraphQL, BI integrations) are a dbt Cloud service. The semantic models stay in the project and `mf` works locally; the enriched fallback attaches metric and semantic-model definitions to the model assets as metadata. Nothing in Dagster answers Semantic Layer queries. |
| `MESH` | lost | Cross-project `ref`s are resolved by dbt Cloud. dbt Core needs the dbt-loom plugin, or the upstream models declared as sources. On the Dagster side, the enriched component's `external_packages` shows another project's models as upstream assets (only when that project is not converted into the same Dagster project, or its keys would collide). |
| `DBT_CLOUD_RUNTIME_ENV` | lost | The code reads `DBT_CLOUD_RUN_ID`, `DBT_CLOUD_PR_ID` and similar variables, which are unset under Dagster. |
| `CLEAR_TEXT_SECRET` | changed | A variable with a credential-looking name was stored in clear text. It is treated as a secret: the name is kept, the value is not. |
| `DBT_VERSION_UNIFIED` | changed | Projects ran different dbt minor versions. The Dagster project pins the newest one. |
| `EXPLORER` | lost | dbt Explorer. Dagster's catalog, lineage and Insights cover part of it; the enriched fallback shows exposures as assets downstream of their models. |
| `IDE` | lost | The dbt Cloud IDE and development environments. Developers run dbt Core locally. |
| `NOTIFICATIONS` | changed | Job notifications are not in the job export. Recreate them as Dagster+ alert policies, or as `event_automation` sensors with `slack` / `email` / `webhook` / `pagerduty` actions on the job's run status. |
| `RUN_HISTORY` | lost | dbt Cloud run history stays in dbt Cloud. |
| `RUN_SLOTS` | changed | Account run slots become Dagster run queue limits. |
