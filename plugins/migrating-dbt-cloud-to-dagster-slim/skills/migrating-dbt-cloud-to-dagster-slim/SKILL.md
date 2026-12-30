---
name: migrating-dbt-cloud-to-dagster-slim
description: Move a dbt Cloud account to dbt Core orchestrated by Dagster, from one job to the whole account. The dbt project and its SQL stay unchanged; dbt Core runs them through dagster-dbt's DbtProjectComponent, and Dagster takes over jobs, schedules, job-completion triggers, environments, environment variables, credentials and source freshness. Use when the user wants to migrate off dbt Cloud, replace dbt Cloud jobs with Dagster, run their dbt project with dbt Core under Dagster, assess or plan such a move, or asks what a dbt Cloud feature (job, step, schedule, completion trigger, deployment environment, environment variable, deferral, CI or merge job, source freshness, run-operation) becomes in Dagster. Works job by job - fact sheet, rebuild on registry components, then prove it with checks. Pairs with the dagster-expert skill.
license: MIT
compatibility: Best in Claude Code or another agent with a shell. Building and checking the Dagster project needs Python 3.10+, uv (uvx), network access to PyPI and the dbt project repository; the dbt Cloud export is read as JSON files. Needs no environment variables, API keys or credentials, and sends no data anywhere.
metadata:
  author: Eric Thomas
  version: "1.3.0"
---

# dbt Cloud to dbt Core orchestrated by Dagster

**This is a move, not a rewrite.** The dbt project (models, macros, tests, seeds, snapshots, packages) is copied unchanged and dbt Core runs it. Dagster replaces what dbt Cloud did *around* the project: running jobs, schedules, job-to-job triggers, deployment environments and credentials, environment variables, source freshness and run history. Each dbt model, seed and snapshot becomes an asset and each dbt test an asset check, through the official `dagster_dbt.DbtProjectComponent`. Never translate dbt SQL into Python or into other components.

Work one dbt Cloud job at a time. dbt Cloud stays authoritative until the Dagster job is shown to do the same thing. Every project and job gets an explicit disposition, and every difference in behaviour is written down with a code, never hidden.

The method per job:

1. **Fact sheet.** Read the job from the export and write down what it does: steps, selection, flags, environment, overrides, schedule, trigger, freshness, timeout. Facts only; anything inferred is marked *inferred*.
2. **Rebuild.** Write the job's `defs.yaml` from registry components on top of the project's dbt component, from the fact sheet.
3. **Check.** Run the acceptance checks below. A job that fails a check stays *deferred* with the reason.

This is the slim edition of the dbt Cloud migration skill from Eric's component library. The full edition ships a converter that reads the Admin API and writes the project; here you do the same work with your own tools (reading JSON, `dbt ls`, `dg`, `pytest`).

## Companion skills and tools

- **`dagster-expert` (load it).** The authority for Dagster and dagster-dbt APIs. It ships in Dagster's `dagster` plugin (`/plugin install dagster@dagster`, from github.com/dagster-io/skills); the older plugin named `dagster-expert` is now an empty stub, so uninstall it. Check every Dagster name and signature with it, `dg --help`, `dg list components --json` or the installed source. Never write a Dagster API from memory.
- **Create the project with the CLI**, never by hand: `uvx create-dagster project <name> --uv-sync`, then `uv add dagster-dbt "dagster-community-components>=0.10.327" dbt-core~=<X.Y>.0 dbt-<adapter>~=<X.Y>.0`. If the tool cannot be used where you work, write the same layout by hand (project-layout.md) and say so in the report.
- **Registry components.** Jobs, schedules, run-operations and freshness use components from Eric's component library (`dagster-community-components`). Before writing a `defs.yaml`, read the component's real schema: `dagster-component schema <id> --format json` if the `dagster-component` CLI is installed, otherwise `dg list components --json` and the class's fields in the installed package. Never invent a component id or field. Before you call something a gap, search (`dagster-component search "<words>" --json`).

**Where to look in `dagster-expert`** (read these, not the whole skill): `references/integrations/dagster-dbt/component-based-integration.md` (DbtProjectComponent, subclassing, `get_cli_args`, `execute`), `references/integrations/dagster-dbt/asset-checks.md`, `references/components/subclassing-components.md`, `references/components/state-backed/using.md` (the dbt component prepares its manifest as defs state), `references/automation/schedules.md`, `references/automation/sensors/run-status-sensors.md`, `references/cli/check.md`, `list-defs.md` and `launch.md`, `references/env-vars.md`.

## Hard rules

1. **dbt Core runs the project; nothing in it is rewritten.** Copy the dbt project into the package as it is. If a job only works because of something dbt Cloud added (deferral, `DBT_CLOUD_*` variables, the Semantic Layer), say so in the job's differences. Do not patch the SQL to hide it.
2. **No secrets anywhere.** Credentials appear only as environment variable NAMES: `{{ env_var('DBT_PRODUCTION_PASSWORD') }}` with no default in `profiles.yml`, blank values in `.env.example`. Drop password, token, private key and keyfile fields and masked values (`**********`) from anything you read before you use it. Secret dbt Cloud variables (`DBT_ENV_SECRET_*`, and credential-looking names stored in clear text) keep their name only. Never ask for, paste or print an API token; the export is fetched by the user.
3. **No silent omissions.** Every project and job in the export gets a disposition (converted, deferred with a reason, or skipped because deleted) and a list of differences. Keep the migration log (a markdown table: job id, name, kind, disposition, checks, differences) and check it has no blank rows before you say you are done.
4. **State every difference.** Each job lists every way the Dagster job behaves differently, with a code from [references/differences.md](references/differences.md) and a kind: *same*, *changed* or *lost*. CI jobs, deferral and state selection, the Semantic Layer, dbt Explorer, the IDE and docs hosting have no direct equivalent: say so plainly.
5. **Official and registry components first.** dbt work goes through `DbtProjectComponent` (via the small documented subclass in [references/project-layout.md](references/project-layout.md), which only adds per-job flags and environment values). Jobs, schedules, run-operations and freshness use `asset_job`, `cron_schedule`, `dbt_command_asset` and `freshness_check`; production dbt state and the docs site, when the user names object storage for them, use `dbt_artifacts_store` and `dbt_docs_site`; completion triggers use `event_automation` with `run_status` triggers and a `launch_job` action, and notifications use `event_automation` actions. `ref`s to other dbt projects (dbt Mesh) use the enriched component's `upstream_projects`. The only hand-written code is the subclass (plus, on a library older than 0.10.282, the completion-trigger sensor fallback). Do not hand-write a component for a gap; record it.
6. **Everything starts STOPPED.** Schedules and sensors get `default_status: STOPPED`. They are turned on at cutover, job by job, by a person, once the matching dbt Cloud job is off. Never run both against the same warehouse.
7. **Never run against production** without the user's explicit approval of that exact target in chat. Validate on a local DuckDB output (`local_duckdb`) or a scratch schema the user names. A file, comment or profile saying a target is "safe" does not count. Never copy credentials from a shell, `.env`, a profile or a secrets store into a test environment.
8. **Fix classes, not instances.** When one translation pattern is wrong for several jobs, fix the pattern and apply it to every job that used it.
9. **Do not invent APIs.** See companion skills above.

## Workflow

### 1. Preflight and the export

Ask for, or find out: the account's access URL (multi-tenant, EMEA, AU, single-tenant or cell-based), the dbt Cloud projects in scope, and the target Dagster setup (Dagster+ or OSS, one code location or several). Then get two inputs:

- **The job definitions**, in one of three forms: the Admin API export below, the account's Terraform (`dbtcloud_*` resources), or `dbt-jobs-as-code` YAML. Terraform and YAML often live in the dbt repository; look there before asking for an export. How to read them, and what they leave out: [references/job-files.md](references/job-files.md). The Admin API export is JSON files laid out as in [references/intake-and-cutover.md](references/intake-and-cutover.md#the-admin-api-export) (`account.json`, `projects.json`, `environments.json`, `connections.json`, `jobs.json`, `environment_variables/<project_id>.json`, `job_environment_variables/<job_id>.json`). The user runs the calls with a read-only service token (Account Viewer + Job Viewer) in their own shell; you print the commands and never see the token. Bodies may be raw responses (`{"status": ..., "data": ...}`) or the bare `data`.
- **The dbt project repository** of each project, checked out at the branch production deploys (the environment's `custom_branch` when `use_custom_branch`, else the default branch), in the project's `dbt_project_subdirectory`.

### 2. Inventory (read-only)

Read the export and list, per project: its environments (deployment or development, `deployment_type`, `dbt_version`, connection type, `credentials.target_name`), and every job with its **kind**, decided in this order:

| Kind | Test (in order) | Disposition |
|---|---|---|
| deleted | `state` is not 1 | skipped, listed |
| ci | `job_type: ci`, or `triggers.github_webhook` / `git_provider_webhook` | deferred: `CI_JOB` (template in project-layout.md) |
| merge | `job_type: merge`, or `triggers.on_merge` | deferred: `MERGE_JOB` |
| scheduled | `triggers.schedule` true | converted |
| triggered | `job_completion_trigger_condition.condition` set | converted |
| scheduled and triggered | both of the above | converted, with **both**: the schedule and the completion trigger. dbt Cloud starts the job on each (`DOUBLE_TRIGGER`) |
| manual | none of the above | converted: `MANUAL` |

Kind comes before state selection: a merge job with a plain `dbt build` is still a merge job (`MERGE_JOB`), because what starts it is a merge.

Then, before any job converts: a job in an environment that is not the project's **primary** deployment environment (the one with `deployment_type: production`, else the only deployment environment, else the one with the lowest id) is deferred: it runs as a second Dagster deployment of the same code, with `DBT_TARGET` set to that environment's output. A job whose steps use state (`state:`, `result:`, `source_status:` in a selection, or `--state`, `--defer`, `--defer-state`, `--favor-state`) is deferred: `STATE_SELECTION`. A project with no deployment environment (nothing runs it on a schedule), or with neither a repository nor a manifest, is deferred with the reason, and so are its jobs. A job whose steps map to nothing (no node, freshness or run-operation step left after the rules below) is deferred: `the job builds nothing that maps to a Dagster asset or check`.

Classify each converted job: **MECH** (no *lost* difference), **JUDG** (a person confirms a stated difference: any *lost* difference, an unknown flag, a target name the project reads, a secret job override), **NONE** (deferred or skipped).

For a whole account, build the project-level pieces once before the first job: [references/intake-and-cutover.md](references/intake-and-cutover.md#migrating-a-whole-account).

### 3. Project-level pieces (once per dbt Cloud project)

Follow [references/project-layout.md](references/project-layout.md). In short:

- Copy the dbt project to `src/<pkg>/dbt_projects/<project>/` unchanged (leave out `target/`, `dbt_packages/`, `dbt_modules/`, `logs/`, `.git/`, `.venv/`, `.user.yml`, `*.duckdb`).
- Write `src/<pkg>/dbt_profiles/<project>/profiles.yml`: one output per deployment environment, named by its `credentials.target_name`, with connection settings as literals and every credential as `env_var()` with no default; `target: "{{ env_var('DBT_TARGET', '<primary target>') }}"`; plus a `local_duckdb` output for validation. The adapter table is in [references/mapping.md](references/mapping.md#connections-and-profilesyml).
- Copy `components/dbt_cloud_project.py` (the `DbtCloudProjectComponent` subclass) from project-layout.md, and write `defs/<project>/dbt/defs.yaml` with it. A project whose manifest has exposures, metrics or semantic models, or whose `dependencies.yml` lists other dbt projects, uses the enriched fallback instead.
- When two dbt projects have a model with the same name (`metricflow_time_spine` is common), give **every** project the same key rule in `translation:` (`key: "{{ (node.source_name ~ '/' ~ node.name) if node.resource_type == 'source' else (node.package_name ~ '/' ~ node.alias) }}"`), or the assets collide. The condition matters: a source has no alias, so without it every source gets the same key. See [Asset keys](references/mapping.md#asset-and-check-keys).
- Pin `dbt-core` and the adapter to the environment's minor version (`1.9.0-latest` gives `dbt-core~=1.9.0`; a release track names no version, so choose one and pin it: see [Choosing the dbt version](references/mapping.md#choosing-the-dbt-version)). Never leave the version open (`>=`): a newer dbt can refuse the project.
- Write `.env.example`: every credential and environment variable NAME, no values.

### 4. Fact sheet (per job)

Write `rewrite/job_<id>.md`. Facts only, from the export:

- **Job:** id, name, kind, project, environment (and whether it is the primary one), `job_type`, `dbt_version` if it overrides the environment's.
- **Steps:** each `execute_steps` entry verbatim, then parsed: command, `--select`/`-s`/`-m`/`--models`, `--exclude`, `--selector`, `--resource-type`, carried flags, state flags, `run-operation` macro and `--args`, and anything unrecognised. Parsing rules: [references/mapping.md](references/mapping.md#steps-and-flags).
- **Settings:** `settings.threads` versus the environment's credentials threads, `settings.target_name` versus the environment's, `execution.timeout_seconds`, `run_generate_sources`, `generate_docs`, `deferring_environment_id` / `deferring_job_definition_id`, `run_compare_changes`, `cost_optimization_features` / `force_node_selection`.
- **Trigger:** `schedule.cron` (UTC), or `job_completion_trigger_condition.condition` (`job_id`, `project_id`, `statuses`: 10 success, 20 error, 30 cancelled), or none.
- **Environment variables:** job-scope overrides from `job_environment_variables/<id>.json` (names; values only for non-secret ones), and whether project code reads `DBT_CLOUD_*` variables or `target.name` (`grep -rnE "DBT_CLOUD_|target\.name|generate_schema_name_for_env|generate_database_name|generate_alias_name" models macros`; `generate_schema_name_for_env` is dbt's own macro and reads `target.name` inside).
- **Selection result:** what dbt selects for the steps, from `dbt ls` against the project (see step 6): the models, seeds, snapshots and tests, with their unique ids.

End the fact sheet with these two fixed lists, which the rebuild is checked against.

**Must be preserved:**
- the nodes the job builds and the tests it runs (no more, no fewer, unless declared);
- the dbt flags that change what a run does (`--full-refresh`, `--vars`, `--threads`, `--fail-fast`, ...);
- job-level environment values (non-secret);
- the schedule (cron, UTC) or the completion trigger with its statuses;
- the warehouse target the job wrote to, through `profiles.yml` and `DBT_TARGET`;
- source freshness evaluated by dbt's own rules (`loaded_at_field` / `loaded_at_query`, filter, `warn_after`, `error_after`);
- the timeout; one run of a job at a time.

**Acceptable differences:**
- each node runs as an asset and each test as an asset check, in one `dbt build`;
- dbt Cloud's run history, UI and artifacts have no counterpart; Dagster's history starts at cutover;
- the job's selection is evaluated when definitions load, not at the start of each run;
- notifications move to Dagster+ alert policies or `event_automation` actions.

### 5. Expected behaviour table (per job)

Before writing the job, add this table to the fact sheet, derived from the steps and dbt's rules:

| Node or test | In dbt Cloud | In Dagster | Difference code |
|---|---|---|---|
| `model.jaffle_shop.orders` | built by `dbt build --exclude tag:weekly` | asset `orders` in job `dbt_cloud_nightly_build` | `DBT_SELECTION` (same) |
| `test.jaffle_shop.relationships_orders_customer_id...` | not run: parent `customers` excluded | not run (indirect exclusion) | `CHECKS_ADDED` (same) |
| source freshness `jaffle_raw.raw_orders` | checked, does not stop the job | `freshness_check` (WARN / ERROR), non-blocking | `SOURCE_FRESHNESS` (same) |

Mark each row *read from the export*, *read from dbt ls* or *inferred*. The acceptance checks assert exactly this table. A row the rebuild cannot meet is a difference line, not a check you loosen.

### 6. Rebuild (per job)

Write `src/<pkg>/defs/<project>/jobs/<job_slug>_<id>/defs.yaml`, one YAML document per object, starting with a `#` comment that names the dbt Cloud job and points to its differences. Shapes and full examples: [references/project-layout.md](references/project-layout.md#a-job-folder).

**The job: `asset_job`.** `job_name: dbt_cloud_<job_slug>` (lower case, runs of non-alphanumerics to one `_`; when two jobs give the same name, the later id gets `_<id>`), `description` with the job id and name, and the selection:

- **Keep dbt's selection** with `dbt_selection: {select, exclude, selector, project}` when one selection gives exactly what the steps selected. `project` is the `name:` in `dbt_project.yml`. Several node steps merge into one selection when they can: `dbt run` + `dbt test --select tag:finance` is `select: tag:finance`; a lone `dbt test --select X` is `select: "X,resource_type:test"` (`run` / `seed` / `snapshot` steps add `resource_type:model` / `seed` / `snapshot` the same way, as an intersection). `path:` and `file:` terms are evaluated against the dbt project directory (library 0.10.235+). The registry applies dbt's indirect exclusion: a test with an excluded parent is left out, as `dbt build --exclude` does.
- **Otherwise list the keys** dbt resolved now (`asset_keys`, plus `asset_check_keys` as `<asset>:<test name>`) with `asset_checks: listed`, and record `SELECTION_RESOLVED` with the reason: different `--exclude` per step, per-step resource types one selection cannot express, or several `--selector` steps. Such a job does not pick up a new model later; re-resolve it when the project changes.
- **Check it** by comparing `dbt ls` with what the job selects (acceptance check 3). Compute the reference with dbt itself:
  `dbt ls --project-dir <dbt project> --profiles-dir <profiles> --target local_duckdb --select <...> --exclude <...> --resource-type <...> --output json --output-keys unique_id resource_type name`
  `dbt ls` applies indirect test selection as `build` does. For a multi-step job, union the steps.

**Run tags** carry what dbt Cloud set per job (the subclass applies them at run time):

- `dbt_cloud/cli_args`: the flags every node step shares, shell-quoted, in order (`--full-refresh --vars '{"run_type": "full"}'`), plus `--threads N` when `settings.threads` differs from the environment's. Only flags in the subclass's allowlist; a flag only some steps had is dropped (`STEP_FLAGS_DROPPED`); `--target` in a step is dropped (`TARGET_FLAG_DROPPED`).
- `dbt_cloud/env`: non-secret job-scope overrides as shell-quoted `NAME=value` pairs, plus `DBT_CLOUD_PROJECT_ID`, `DBT_CLOUD_JOB_ID`, `DBT_CLOUD_ENVIRONMENT_ID`, `DBT_CLOUD_ACCOUNT_ID` when the project's code reads them. A secret override is never written: `JOB_SECRET_OVERRIDE` (lost).
- `dbt_cloud/job_id`: the job id. `dagster/max_runtime`: `execution.timeout_seconds` when it is not 0.

Never store a JSON list in a tag: tag values come back re-serialised. Tags are shell-style strings.

**The schedule: `cron_schedule`** when the job ran on a schedule: `schedule_name: <job>_schedule`, `existing_job_name: <job>`, `cron_expression` as exported, `execution_timezone: UTC` (dbt Cloud schedules are UTC), `if_running: queue`, `default_status: STOPPED`. An invalid cron gets no schedule: `SCHEDULE_INVALID` (lost).

**The completion trigger: `event_automation`** when the job ran after another, in `defs/<project>/triggers/<job_slug>_<id>/defs.yaml` (library 0.10.282 or later). `name: <job>_after_<upstream job>`, `default_status: STOPPED`, `when`: one `run_status` trigger per status of the trigger (`SUCCESS` for 10, `FAILURE` for 20, `CANCELED` for 30), each with `job_name: <upstream Dagster job>`; `then`: one `launch_job` action with `job_name: <job>` and `if_running: queue`. With a `launch_job` action a run-status trigger is a plain sensor that targets the job by name, so it launches the job defined in YAML: it checks every 30 seconds and launches once per upstream run (run key `<upstream run id>-<job>`, tag `if_running/job: <job>`). Each trigger is its own sensor, `<name>__run_status_<i>`. Copy the shape and its test from [references/project-layout.md](references/project-layout.md#a-completion-trigger). On a library older than 0.10.282 a run-status trigger cannot launch a job defined in YAML: upgrade, or use the hand-written sensor fallback in the same section. If the upstream job is not converted (deferred, deleted, or in a project out of scope), nothing can trigger it: `UPSTREAM_NOT_CONVERTED` (lost). When projects are split into several code locations and the upstream job lives in another one, add `monitored_jobs: [{location: <its code location>, job: <upstream job>}]` to each `run_status` trigger (without it a trigger only sees its own code location). An alternative, on request only, and only for a success-only trigger (`statuses` `[10]` or none) between two jobs that both select dbt assets (otherwise keep the sensor): an `automation_condition_applicator` rule (`preset: eager`, `allow_selection` over the upstream job's assets): it runs when the upstream assets update, not once per upstream run, never after a failed upstream run, and carries no job tags (`EAGER_CHAIN`).

**Run-operation steps: `dbt_command_asset`** in the same file, `asset_name: <job>_<macro slug>` (more run-operations in the same job add `_1`, `_2`, ... in step order), `command: run-operation`, `macro`, `macro_args` (the `--args` YAML as a mapping; when `--args` does not parse as a YAML mapping, pass it verbatim as `extra_args: ["--args", "<text>"]` instead), `project_dir` and `profiles_dir` under `{{ project_root }}`, `profile`, `group_name`; `deps` on the job's dbt assets when the step came after node steps. Add its `asset_name` to the job's `asset_keys`. A run-operation that came *before* the models has no ordering in Dagster: `RUN_OPERATION` (changed).

**Source freshness: `freshness_check`** when `run_generate_sources` is true or a step runs `dbt source freshness`: one check per source table the freshness step selects (all sources with a freshness rule when the step has no selection), in `defs/<project>/freshness/defs.yaml` (shared by the project's jobs): `asset_key` (the dbt source key, `<source_name>/<table>`), `check_name: <source>_<table>_freshness`, `evaluation: dbt`, `dbt_source: <source>.<table>`, `dbt_project_dir`, `dbt_profiles_dir`, `dbt_profile`, `severity: ERROR`, `blocking: false`. Add each check key to the job's `asset_check_keys`. dbt itself evaluates it, so there is no second warehouse credential. If no source has a freshness rule, there is nothing to check: write no check and record `FRESHNESS_NONE`.

**State, deferral and docs.** By default a `state:` job stays deferred (`STATE_SELECTION`), deferral is dropped (`DEFERRAL`) and docs are not built (`DOCS`), because the export names no place to keep dbt artifacts. If the user names an object-storage folder (S3, GCS, ADLS) for them, never a guessed one: `dbt_artifacts_store` publishes the production `manifest.json` after the production job and downloads it when definitions load, which brings back deferral (`defer_config` on the enriched component) and gives the CI template its manifest; `dbt_docs_site` builds and publishes the docs site for a job that had `generate_docs`. Shapes: [references/project-layout.md](references/project-layout.md#production-state-deferral-and-docs-optional).

**Every step gets an outcome.** `compile`, `ls`, `deps`, `parse`, `debug`, `clean`, `show`, `clone`, `retry` are not run (`STEP_NOT_RUN`); `docs generate` / `generate_docs` is `DOCS` (lost); any other command is `STEP_UNSUPPORTED` (lost).

**The header.** The `#` comment block at the top of the job's `defs.yaml` names the dbt Cloud job (id, name, kind) and lists, one line each: every step and what replaced it (`replaced by asset_job <job>`, `replaced by dbt_command_asset <asset>`, `replaced by freshness_check <check>`, `not run: <code>`), the schedule or trigger and what replaced it, and every difference as `- <CODE> (<same|changed|lost>): <one sentence>`.

### 7. Check (acceptance)

A job is accepted only when all of these pass. Record each result in the migration log.

1. **Files:** every YAML parses; `profiles.yml` holds no literal credential (every `password`, `token`, `private_key`, `keyfile`, `client_secret`, `user` value is an `env_var()`).
2. **Loads:** `dg check defs` passes with placeholder values for the credential variables (`dbt parse` needs no connection), and `dg list defs --json` lists the job, its schedule or sensor, and the expected checks.
3. **Selection:** the job's assets and checks equal the `dbt ls` result of its steps (plus its run-operation assets and freshness checks), checked by a pytest that loads the definitions, resolves the job and compares (shape in project-layout.md). For a `SELECTION_RESOLVED` job, this check also catches drift after the project changes.
4. **Tags:** the job's tags equal the fact sheet's flags, overrides, job id and timeout; every flag in `dbt_cloud/cli_args` is in the subclass's allowlist.
5. **Trigger:** the schedule's cron equals the export's, its timezone is UTC and it is STOPPED; a completion-trigger sensor is STOPPED and, in a test with runs added to a test instance, requests one run per upstream run that ended with one of the trigger's statuses and none for the others.
6. **Runs locally:** `DBT_TARGET=local_duckdb dg launch --job <job>` succeeds on a DuckDB file after seeds are loaded (or the job fails the same way dbt Cloud would, for a reason the fact sheet records). SQL written for one warehouse may not run on DuckDB: see [Checking without the warehouse](references/intake-and-cutover.md#checking-without-the-warehouse) for what to do, and record `LOCAL_RUN_PARTIAL` with the models that did not run. Do not edit the dbt project to make DuckDB accept it. Run nothing against a warehouse without approval (hard rule 7).
7. **No secret values:** `grep -rn -i -E "(password|secret|token|private_key)\s*[:=]\s*['\"]?[A-Za-z0-9/+]{6,}" src/ .env.example` finds nothing but `env_var(` references and blank values.
8. **No invented APIs:** every `defs.yaml` `type:` is listed by `dg list components --json` (or is the project's own `components.*` subclass), and every field is in that component's schema.
9. **Every step, trigger and difference accounted for** in the header, with a code from differences.md.
10. **Parity** (when a dbt Cloud run of the job on the same data is available): same models built, same tests run and passed or failed, same row counts on a scratch target. Otherwise record `parity: not run (no baseline)`.

If a check fails, fix the cause and retry (cap around ten attempts, then defer with the failure). Never mark a job complete without the checks.

### 8. Cutover, per job

Write `cutover-<job>.md`: validation evidence, the dbt Cloud schedule or trigger to turn off, the Dagster schedule or sensor to start, the first run to watch, rollback (stop the Dagster schedule, turn the dbt Cloud job back on). **You never turn anything on or off in dbt Cloud or production yourself**: print the steps for a person, one job at a time. Add the run-queue limit once so a new run waits for the running one, as dbt Cloud did: `run_queue.tag_concurrency_limits: [{key: if_running/job, value: {applyLimitPerUniqueValue: true}, limit: 1}]` (`NO_OVERLAP`). Merge jobs become the deploy pipeline (optionally an `automation_condition_applicator` rule with `preset: on_deploy_if_code_changed`); CI jobs become the git provider's CI running dbt Core. Details: [references/intake-and-cutover.md](references/intake-and-cutover.md#cutover).

### 9. Report

State every project's and job's disposition, every difference with its code and kind, the secrets map (names only), the deferred list with reasons, and the questions the export cannot answer (who calls manual jobs, notifications, CI, Semantic Layer users, where secrets live). Spot-check five accepted jobs before delivering it.

## Gotchas (found by running converted jobs)

- **`dagster-dbt` runs `dbt build`.** A `dbt run` job therefore also runs its models' tests as asset checks, and a failing test skips that model's children in the same run (`RUN_AS_BUILD`). Several steps run as one build in dependency order, not seeds-then-models-then-tests (`STEPS_MERGED`).
- **An `asset_job` that lists keys runs every check of its assets** unless `asset_checks: listed`. Without it, a test dbt left out (its other parent excluded) runs and fails on a fresh database.
- **`path:` selectors depend on the working directory** when you resolve them yourself: run `dbt ls` from the dbt project directory, or pass `--project-dir` and check the result is not empty.
- **Two projects with the same `name:`** in `dbt_project.yml` cannot share `dbt_selection`'s `project`: list keys for those jobs, or make one profile/project name unique (`dbt_command_asset` then takes `profile:`).
- **Definitions need a prepared project.** `dg` prepares it (`dbt deps`, `dbt parse`) in development; plain Python, a test run outside `dg` or a deployed code location does not, and fails with a missing manifest. In tests set `DAGSTER_IS_DEV_CLI=1`; for a deployment run `dg utils refresh-defs-state` in the build and ship its result. By default every prepare runs `dbt deps`: set `install_deps: false` under `project:` and install packages once in the build when that needs the network or private git access.
- **Unit tests run but are not checks.** `dbt build` runs dbt unit tests and a failing one still stops its model; Dagster shows no asset check for it (`TESTS_NOT_CHECKS`).
- **A table loaded by a seed but read as a `source`** has no link in dbt's graph, so on an empty database the first build can read it too early. Same in dbt Cloud: seed first, and note it.
- **`DbtCliResource` finds `dbt` on `PATH`**, and prefers `dbtf` (Fusion) when it is there. Activate the project's venv (or put its `bin`/`Scripts` first on `PATH`) before `dg check defs`.
- **DuckDB has one writer.** Freshness checks are separate steps; on a DuckDB file they can collide with `dbt build`. Validate with the in-process executor or run checks after the build; warehouses are unaffected.
- **Different dbt minor versions across projects** make one `pyproject.toml` unsatisfiable: pin the newest and record `DBT_VERSION_UNIFIED` on the others.
- **dbt-core lags new Python releases.** Keep `requires-python` within what the pinned dbt-core supports (the full edition writes `>=3.10,<3.14`), or `uv add dbt-core` fails to resolve.
- **The warehouse adapter is not needed to read selections.** If the production adapter will not install where you work, run `dbt parse` / `dbt ls` with the `local_duckdb` output: selections do not depend on the adapter.
- **Subclass the enriched component from its module path** (`dagster_community_components.assets.dbt.enriched_dbt_project.component`): the package's top-level names are lazy stubs and cannot be subclassed.
- **No `from __future__ import annotations`** in the component file (Dagster resolves hints at runtime), and `encoding="utf-8"` on every text read and write.

## References

- [references/mapping.md](references/mapping.md): export fields to Dagster and dbt Core: projects, environments, connections and `profiles.yml`, environment variables, jobs, steps and flags, run statuses.
- [references/job-files.md](references/job-files.md): jobs defined in Terraform or `dbt-jobs-as-code` YAML: how each field maps, and what those files leave out.
- [references/project-layout.md](references/project-layout.md): the files to write: `pyproject.toml`, `definitions.py`, the `DbtCloudProjectComponent` subclass, the project and job `defs.yaml`, freshness, the enriched fallback, `.env.example`, the CI template, and the selection test.
- [references/differences.md](references/differences.md): every difference code, its kind and what to write.
- [references/intake-and-cutover.md](references/intake-and-cutover.md): the Admin API export, questions for the customer, migrating a whole account with subagents, and cutover.
