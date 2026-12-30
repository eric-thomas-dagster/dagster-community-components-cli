# Jobs defined in Terraform or YAML

Many accounts keep their dbt Cloud jobs as code, often next to the dbt project. Read these files as you would the Admin API export: the job rules in SKILL.md and mapping.md are the same, only the field names differ. Field names here are those of the `dbt-labs/dbtcloud` Terraform provider and of `dbt-jobs-as-code`; check the provider's docs for a newer version.

## Contents

- [Reading Terraform](#reading-terraform)
- [Reading dbt-jobs-as-code YAML](#reading-dbt-jobs-as-code-yaml)
- [Schedules](#schedules)
- [Job ids and names](#job-ids-and-names)
- [What the files leave out](#what-the-files-leave-out)

## Reading Terraform

Read the files; never run `terraform` against the account. If the user can, ask for `terraform show -json` of the plan or state **with secrets removed**: it has loops and variables worked out, and real ids. State files can hold credentials: do not ask for one as it is.

One `resource` block can be many jobs, and a value can come from elsewhere:

- `count` and `for_each`: one job per item. List them all. `count = var.enabled ? 1 : 0` may be none: resolve the variable.
- `module` blocks: open the module's folder and read its resources once per call, with that call's arguments.
- `locals`, `variable` defaults, `*.tfvars`, `dynamic` blocks: resolve them. A variable with no value in the files is a question, not a guess.
- `dbtcloud_environment.prod.environment_id` and similar references say which environment and project a job belongs to.

| `dbtcloud_job` argument | Admin API field it stands for |
|---|---|
| `execute_steps`, `name`, `description`, `generate_docs`, `run_generate_sources`, `job_type` | the same |
| `triggers {schedule, github_webhook, git_provider_webhook, on_merge}` | `triggers` |
| `schedule_type`, `schedule_hours`, `schedule_interval`, `schedule_days`, `schedule_cron` | `schedule` (see [Schedules](#schedules)); they mean nothing when `triggers.schedule` is false |
| `num_threads`, `target_name` | `settings.threads`, `settings.target_name` |
| `execution { timeout_seconds }`, or `timeout_seconds` (older) | `execution.timeout_seconds` |
| `job_completion_trigger_condition { job_id, project_id, statuses }` | the same; statuses are the words `success`, `error`, `canceled` (10, 20, 30) |
| `deferring_environment_id`, `deferring_job_id`, `self_deferring` | deferral: `DEFERRAL` |
| `run_compare_changes`, `compare_changes_flags`, `run_lint`, `errors_on_lint_failure`, `triggers_on_draft_pr` | CI job settings: note them for the CI template |
| `cost_optimization_features`, `force_node_selection` | state-aware orchestration: `STATE_AWARE` |
| `dbt_version` | the job's own version: `JOB_DBT_VERSION` |
| `is_active = false` | a deleted job: skipped, listed |

Other resources to read: `dbtcloud_project` (`dbt_project_subdirectory`), `dbtcloud_environment` (`type`, `deployment_type`, `dbt_version`, `custom_branch`), `dbtcloud_global_connection` and the `dbtcloud_*_credential` resources (settings only; every credential becomes a name), `dbtcloud_environment_variable` and `dbtcloud_environment_variable_job_override`, `dbtcloud_notification` and `dbtcloud_webhook` (who is told: `NOTIFICATIONS`).

`run_generate_sources` and a written `dbt source freshness` step are not the same: with the setting, stale data does not stop the job; with the step, it does.

## Reading dbt-jobs-as-code YAML

`jobs:` is a mapping: each key is a label for one job, and the job's fields are the Admin API's (`execute_steps`, `settings`, `execution`, `triggers`, `schedule.cron`, `job_completion_trigger_condition`, `job_type`).

- **Anchors** (`&name`, `*name`, `<<: *name`): load the file with a YAML parser that resolves them. A top-level `anchors:` block is not a job.
- **`linked_id`** is the job's id in dbt Cloud. Use it when it is there.
- **`custom_environment_variables`** is a list of one-entry mappings (`- DBT_X: value`): job overrides, `JOB_ENV`. Drop the value of a secret.
- **Jinja** (`{{ project_id }}`): the values are in the file passed as `--vars-yml`, one per environment. Look for `vars*.yml` and use the production one. No such file: ask.
- **A cron with `triggers.schedule: false`** is not a schedule. The value is often left over. The job is manual, or starts on its other trigger. Say so in the header: someone may believe it runs.
- `job_type: other` is a job with no schedule; `scheduled`, `ci` and `merge` are what they say.
- `project_id` and `environment_id` are numbers. The file does not say what those environments are.

## Schedules

| Terraform | Cron (UTC) |
|---|---|
| `every_day` + `schedule_hours = [6, 18]` | `<minute> 6,18 * * *` |
| `days_of_week` + `schedule_days = [1, 3]` + `schedule_hours` | `<minute> <hours> * * 1,3` (0 is Sunday) |
| `interval_cron` or `every_day` with `schedule_interval = 4` | `<minute> */4 * * <days>` |
| `custom_cron` + `schedule_cron` | as written |

- Hours and intervals carry **no minute**: dbt Cloud chose it. Use 0 and record `SCHEDULE_MINUTE`.
- `*/5` hours restarts at midnight, so the last gap of the day is shorter. Compare with the job's run history when the hours do not divide 24.
- `schedule_days = [0,1,2,3,4,5,6]` is every day; write it as given or as `*`.
- One page of the provider's docs calls 7 Saturday, while 0 is Sunday. If a file has a 7, ask.

## Job ids and names

These files often have no job ids. Then:

- Use the resource address (`dbtcloud_job.daily`, `module.finance.dbtcloud_job.daily`) or the YAML key wherever this skill says job id: the log, the header, the `dbt_cloud/job_id` tag. For `count` / `for_each`, include the index.
- The folder is `defs/<project>/jobs/<job_slug>/`, with no id. When two jobs share a name, put the project in every job's name: `dbt_cloud_<project>_<job_slug>`.
- A completion trigger names the upstream job by reference (`dbtcloud_job.daily.id`) or by number. A number that matches no `linked_id` is a question: `UPSTREAM_NOT_CONVERTED` until answered.
- If project code reads `DBT_CLOUD_JOB_ID`, ask for the real number.

## What the files leave out

Ask for these, or for the Admin API export of the same account:

- Jobs, environments or variables made in the UI and never added to the files. Ask whether the files are complete. Do not assume it.
- Whether the files match what runs now (was the last change applied?).
- For YAML: every environment's name, type, dbt version, connection, credentials and threads; variables set on the project or environment.
- The minute of hourly and interval schedules, and the dbt version a release track gave.
