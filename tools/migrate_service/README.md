# migrate_service: the runner behind the "Migrate to Dagster" page

`runner.py` is the glue between an upload and the migration skills in `skills/`. It does not change how a skill
converts; it calls each skill's own converter as a person following the skill would:

| Tool | Skill | Converter called |
|---|---|---|
| `airflow` | `migrating-airflow-to-dagster` | `scripts/static_ir.py` (reads DAG files without executing them), then `scripts/convert_ir.py` |
| `adf` | `migrating-adf-to-dagster` | `adf-to-dagster convert` |
| `streamsets` | `migrating-streamsets-to-dagster` | `streamsets-to-dagster convert` |
| `snaplogic` | `migrating-snaplogic-to-dagster` | `snaplogic-to-dagster convert` |
| `runmyjobs` | `migrating-runmyjobs-to-dagster` | `runmyjobs-to-dagster extract` + `convert` |
| `alteryx` | `migrating-alteryx-to-dagster` | `alteryx-to-dagster convert` (the upload is also the `--macro-dir`) |
| `controlm` | `migrating-controlm-to-dagster` | `controlm-to-dagster convert` on every `.json` / `.xml` file in the upload |
| `ssis` | `migrating-ssis-to-dagster` | `ssis-to-dagster convert` on the one `.ispac` / `.dtproj`, else on the folder |
| `dbt_cloud` | `migrating-dbt-cloud-to-dagster` | `dbt-cloud-to-dagster fetch` (only without an uploaded export), then `convert` with `--dbt-project` for each dbt project found in the upload |

**dbt Cloud reads configuration, not code.** Its input is the account's Admin API export (`projects.json`,
`environments.json`, `jobs.json`, ...; `docs/migration-intake.md` in the skill) or a read-only token: the page's
secret field `dbt_cloud_token` reaches the runner as `SKILL_SECRET_DBT_CLOUD_TOKEN` and is given to the `fetch` step
only, against an access URL that must be under `getdbt.com` or `dbt.com`. The dbt project itself needs no conversion:
the skill copies it in unchanged for `DbtProjectComponent`. The runner matches each dbt project folder in the upload
(or the repo URL) to its dbt Cloud project by folder name, project name, repository name or subdirectory, or by the
`dbt_projects` option (`PROJECT_ID=FOLDER`).

**Secrets.** `prepare` takes every `SKILL_SECRET_*` out of its environment before it runs anything, and `check` drops
them before it imports the converted code: converters, package installs and generated code never see them.

**Statuses.** Rows are `converted`, `stubbed` or `failed`, plus the skill's own outcomes where it has them: Control-M
`bridged` (the job stays in Control-M and Dagster orders it) and `removed` (dummy jobs), dbt Cloud `deferred` and
`skipped`. `report.json` carries `status_tones` for the page, and `info` (coverage, registry gaps recorded for the
component wishlist, notes) that goes into the summary and REPORT.md.

Two phases, each writing `WORK/status.json` (`{phase, message, progress, log}`):

```bash
python tools/migrate_service/runner.py prepare --tool airflow --input IN_DIR --work WORK [--pkg my_project]
python tools/migrate_service/runner.py check --work WORK
```

- **`prepare`** unzips the input, refusing paths that escape the folder. Without `--tool` (or with `--tool auto`) it
  detects the tool from the files. It then converts into `WORK/project` and writes `WORK/report.json`: one row per
  pipeline, marked converted, stubbed or failed, with reasons, plus the skill's commit. Finally it installs the
  project's requirements without letting an old pin downgrade Dagster's own requirements.
- **`check`** runs `dg check defs` with every variable the project reads set to an inert placeholder (hosts under
  `.invalid`). It uses the Airflow skill's `safe_validate.validation_env` and removes credentials. It then writes
  `REPORT.md`, `site_report.json` and `.env` (the placeholders) into the project and zips it as `WORK/result.zip`.
  For Airflow, the requirements it installed go into `pyproject.toml`, pinned, so `uv sync && uv run dg check defs`
  passes in the unzipped download.

## Converter options

Each skill's converter has options; `prepare` passes the ones listed below. A tool page field named like the option
reaches the run as `SKILL_FIELD_<NAME>` (set by `skill_run`). From a shell, use `--option NAME=VALUE` (repeatable;
it wins over the env var). An empty value keeps the skill's default. Every value is checked against the choices or the
pattern before it reaches a command line, so a bad value stops the run with a message naming the option. The values
used are recorded in `report.json` (`options`) and in `REPORT.md`.

| Tool | Option | Values (skill default first) | Converter flag |
|---|---|---|---|
| airflow | `airflow_major` | `2`, `3` | `static_ir.py --airflow-major` |
| airflow | `expand_factories` | `true`, `false` (a checkbox) | `static_ir.py --no-expand` when false |
| airflow | `dags_root` | a folder inside the upload | `static_ir.py --pythonpath` |
| airflow | `output` | `components`, `python` | `convert_ir.py --output` |
| airflow | `mapping` | `graph`, `partitions` | `--mapping` |
| airflow | `granularity` | `product`, `task` | `--granularity` |
| airflow | `catchup` | `defer`, `ignore`, `partitions` | `--catchup` |
| airflow | `partition_start` | `YYYY-MM-DD` (default 2025-01-01) | `--partition-start` |
| airflow | `service_calls` | `registry`, `shims` | `--service-calls` |
| airflow | `sensor_triggers` | `auto`, `split`, `off` | `--sensor-triggers` |
| airflow | `dataset_keys` | `path`, `script-orchestrator` | `--dataset-keys` |
| airflow | `caveats` | `raise`, `skip`, `off` | `--caveats` |
| airflow | `dbt_dir` | a relative folder (default `dbt`) | `--dbt-dir` |
| airflow | `provided_tools` | `psql,aws,...` | `--provided-tools` |
| airflow | `return_all` | `false`, `true` | `--return-all` |
| streamsets | `dataframe_route` | `false`, `true` | `--dataframe-route` |
| runmyjobs | `output` | `components` (the runner's default), `python` | `--output` |
| runmyjobs | `chains` | `task`, `assets` | `--chains` |
| runmyjobs | `dbt_model_jobs` | dbt Cloud job ids, `123,456` | `--dbt-model-jobs` |
| controlm | `timezone` | an IANA name (default UTC) | `--timezone` |
| controlm | `new_day` | `HHMM` (default 0000) | `--new-day` |
| controlm | `partition_start` | `YYYY-MM-DD` | `--partition-start` |
| controlm | `run_as` | `none`, `sudo` | `--run-as` |
| dbt_cloud | `dbt_account_id`, `dbt_base_url` | digits; an `https://` URL under `getdbt.com` / `dbt.com` | `fetch --account-id`, `--base-url` |
| dbt_cloud | `dbt_manifest_jobs` | `PROJECT_ID=JOB_ID,...` | `fetch --manifest-from-job` (one per pair) |
| dbt_cloud | `dbt_projects` | `PROJECT_ID=FOLDER,...` (folders in the upload) | `convert --dbt-project` |
| dbt_cloud | `dbt_environments` | `PROJECT_ID=ENVIRONMENT_ID,...` | `convert --environment` |
| dbt_cloud | `chaining` | `sensor`, `eager` | `--chaining` |
| dbt_cloud | `local_duckdb` | `false`, `true` | `--local-duckdb` |

What each option does is in the skill: `skills/migrating-airflow-to-dagster/reference/conversion.md` for Airflow, and
each other skill's `--help`. ADF, SnapLogic, Alteryx and SSIS have no converter options beyond the package name.

The idiomatic **rewrite route** (Claude writes each DAG from a spec, checked by `accept_rewrite.py`) needs a model, so
it is not part of this runner.

It runs inside a Dagster run through the registry's `skill_run` component: one asset per skill, launched by a
static_site `site_type: tool` page. The page uploads the file, the run fetches this repo at its latest commit, and the
page hands back `result.zip`.
