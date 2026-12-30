# Migration intake: what to ask the customer for

The aim is dbt Core orchestrated by Dagster. The dbt project stays as it is, so the intake is about dbt Cloud's configuration around it, plus access to the repository.

## 1. The Admin API export

The easiest route is a read-only service token. Ask for permission sets **Account Viewer** and **Job Viewer**. The user exports it as `DBT_CLOUD_API_TOKEN` and runs:

```
dbt-cloud-to-dagster fetch --account-id <id> --base-url <access URL> --out export/
```

Without a token, ask for the JSON body of each call below, saved under the file name shown. Bodies may be raw API responses (`{"status": ..., "data": ...}`) or the bare `data`.

| File | Call |
|---|---|
| `account.json` | `GET /api/v2/accounts/{account_id}/` |
| `projects.json` | `GET /api/v2/accounts/{account_id}/projects/` |
| `environments.json` | `GET /api/v2/accounts/{account_id}/environments/`, ideally each replaced by `GET /api/v3/accounts/{account_id}/projects/{project_id}/environments/{id}/` (credentials, connection, extended attributes) |
| `connections.json` | `GET /api/v3/accounts/{account_id}/connections/` |
| `jobs.json` | `GET /api/v2/accounts/{account_id}/jobs/` |
| `environment_variables/<project_id>.json` | `GET /api/v3/accounts/{account_id}/projects/{project_id}/environment-variables/environment/` |
| `job_environment_variables/<job_id>.json` | `GET /api/v3/accounts/{account_id}/projects/{project_id}/environment-variables/job/?job_definition_id={job_id}` |
| `manifests/<project_id>.json` (optional) | `GET /api/v2/accounts/{account_id}/jobs/{job_id}/artifacts/manifest.json`, for a project whose repository you cannot get |

dbt Cloud masks secret values in these responses, and the converter drops them anyway. Tell the customer not to edit secrets *into* the files.

### Jobs kept as code instead

If the account is managed with Terraform (`dbtcloud_*` resources) or dbt-jobs-as-code YAML, those files can replace the export. Pass the folder or file where the commands take `export/`. Ask for:

- the folder with the `.tf` files and any local modules, plus the `.tfvars` with non-secret values (`--tf-vars`), or the output of `terraform show -json` (it holds every value, so ask for it only if state has no secrets the customer wants kept back);
- for YAML, the variables file too (`--vars-yml`).

Files do not show what the UI added later, the run history, or a schedule's exact minute. MIGRATION.md lists what they leave open under Questions.

## 2. The repositories

For each dbt Cloud project: the git URL, the branch production deploys (environment `custom_branch`, else the default branch) and the subdirectory (`dbt_project_subdirectory`). Clone each one, then pass `--dbt-project <project_id>=<path>`. A project whose `dependencies.yml` lists other dbt projects needs those too (or their `manifest.json`, passed with `--upstream-manifest NAME=PATH`). Private packages in `packages.yml` need git access from wherever Dagster runs.

## 3. Questions the export cannot answer

- **Who calls the manual jobs?** A job with no schedule and no trigger is run from the UI or by an external system through the API (Airflow, a script, a webhook relay). Find the callers. They must call Dagster after cutover.
- **Notifications.** Who gets job emails and Slack messages, and on which events? These are not in the job export. They become Dagster+ alert policies.
- **CI.** Which git provider runs the PR checks, and is a production `manifest.json` published anywhere? The CI template needs one for `state:modified+`.
- **Semantic Layer and Explorer users.** Which BI tools or people query the Semantic Layer APIs, or rely on Explorer? There is no replacement in Dagster: plan for it, or keep that part of dbt Cloud.
- **Secrets.** Where will the warehouse credentials live for Dagster (Dagster+ environment variables, a cloud secret manager, Kubernetes secrets)? The names are in `.env.example`.
- **A scratch target for validation.** A schema the converted jobs may write to during validation, or agreement to validate on DuckDB only.
- **The cutover window.** Who turns dbt Cloud schedules off (a person, in dbt Cloud), and when.
